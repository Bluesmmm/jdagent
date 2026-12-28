"""The daily pipeline: collect → store and de-duplicate → filter by preferences → score."""
from __future__ import annotations

import json
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import httpx

from .collectors import SLUGLESS, Posting, detect_ats, get_collector, known_postings
from .db import OWNER_ID, now_iso
from .llm import GLMClient, LLMError
from .names import keys_of
from .normalize import content_hash, dedupe_key, parse_time, regions_wanted, wanted_regions
from .places import country_of, locate, place
from .prefs import dims_of, pay_stated, post_filter, pre_filter, total_score, verdict_for
from .scoring import RUBRIC_VERSION, score_job


# ---------- runs ----------
def start_run(conn: sqlite3.Connection, kind: str) -> int:
    cur = conn.execute("INSERT INTO runs (kind, started_at) VALUES (?, ?)", (kind, now_iso()))
    conn.commit()
    return cur.lastrowid


def finish_run(conn: sqlite3.Connection, run_id: int, ok: bool, summary: dict) -> None:
    conn.execute(
        "UPDATE runs SET finished_at = ?, ok = ?, summary = ? WHERE id = ?",
        (now_iso(), int(ok), json.dumps(summary, ensure_ascii=False), run_id),
    )
    conn.commit()


# ---------- companies ----------
def upsert_company(conn: sqlite3.Connection, item: dict, merge: bool = False) -> int:
    """Add or update a company by name. `merge`: a company found for someone (关注, 推荐新公司) — an existing row only
    gets its careers site and is read again; what the list says about it (type, size, origin) stays."""
    ats, slug = item.get("ats"), item.get("ats_slug")
    if not ats:
        ats, slug = detect_ats(item.get("careers_url"))
    fields = (item.get("short_name") or item["name"], item.get("company_type"), item.get("company_size"),
              item.get("careers_url"), ats, slug, item.get("origin", "list"))
    row = conn.execute("SELECT id, ats FROM companies WHERE name = ?", (item["name"],)).fetchone()
    if row and merge:
        unread = (None, "unmapped", "generic", "unsupported")
        if ats in unread and row["ats"] not in unread:  # a board it is already read from stays
            ats, slug = row["ats"], None
        conn.execute("""UPDATE companies SET careers_url = COALESCE(?, careers_url), ats = ?,
                               ats_slug = CASE WHEN ? IS NULL AND ats = ? THEN ats_slug ELSE ? END, active = 1,
                               company_type = COALESCE(company_type, ?),
                               origin = CASE WHEN ? = 'list' THEN 'list' ELSE origin END
                        WHERE id = ?""",
                     (item.get("careers_url"), ats, slug, ats, slug, item.get("company_type"), item.get("origin"), row["id"]))
        conn.commit()
        return row["id"]
    if row:
        conn.execute(
            """UPDATE companies SET short_name=?, company_type=?, company_size=?, careers_url=?, ats=?, ats_slug=?, origin=?
               WHERE id=?""",
            (*fields, row["id"]),
        )
        conn.commit()
        return row["id"]
    cur = conn.execute(
        """INSERT INTO companies (name, short_name, company_type, company_size, careers_url, ats, ats_slug, origin, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (item["name"], *fields, now_iso()),
    )
    conn.commit()
    return cur.lastrowid


# ---------- collect ----------
from .collectors import MAX_AGE_DAYS  # jobs older than three weeks are deleted and not collected again  # noqa: E402


def job_age_start(posted_at: str | None, first_seen_at: str | None) -> datetime | None:
    """A job's age runs from the site's posting date, or from when we first saw it when the site gives none."""
    return parse_time(posted_at) or parse_time(first_seen_at)


def _expired(conn: sqlite3.Connection, p: Posting, cutoff: datetime) -> bool:
    """A new posting is skipped when the site dates it over three weeks back, or when we deleted it before and the
    site still gives no date. A posting re-published with a fresh date comes back."""
    posted = parse_time(p.posted_at)
    if posted and posted < cutoff:
        return True
    gone = conn.execute("SELECT 1 FROM expired_jobs WHERE source = ? AND external_id = ?", (p.source, p.external_id)).fetchone()
    if gone and not posted:
        return True
    if gone:
        conn.execute("DELETE FROM expired_jobs WHERE source = ? AND external_id = ?", (p.source, p.external_id))
    return False


def _pay_in_text(description: str | None, city: str | None, country: str | None) -> str | None:
    """Pay a posting states only in its text. Not part of its content hash: reading it there changes nothing about the
    posting, so nothing is scored again for it."""
    here = [p for p in (place(city), place(country)) if p]
    return pay_stated(description, (*(p.label for p in here), *(p.en.split(",")[0] for p in here)))


def store_postings(conn: sqlite3.Connection, company: dict, postings: list[Posting], owner_id: int | None = None
                   ) -> tuple[dict, set[int]]:
    """Upsert postings into jobs. Returns counts and the ids of every job seen in this batch.

    With `owner_id` (what the agent found through an account's own login) a new job is that account's alone. A
    posting the board already has from a public source is that job, so it isn't listed twice."""
    now = now_iso()
    cutoff = datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)
    counts = {"new": 0, "updated": 0, "unchanged": 0, "duplicate": 0, "old": 0}
    seen: set[int] = set()
    wanted = wanted_regions()
    for p in postings:
        row = conn.execute("SELECT id, content_hash FROM jobs WHERE source = ? AND external_id = ?",
                           (p.source, p.external_id)).fetchone()
        if p.description is None:  # a job the collector didn't read again: still there, as it was
            if row:
                seen.add(row["id"])
                conn.execute("UPDATE jobs SET last_seen_at=?, status='open' WHERE id=?", (now, row["id"]))
                counts["unchanged"] += 1
            continue
        city, country = locate(p.location_raw, wanted)  # several places named: the one someone wants
        chash = content_hash(p.title, p.location_raw, p.description, p.salary_raw)
        if not row and _expired(conn, p, cutoff):
            counts["old"] += 1
            continue
        salary = p.salary_raw or _pay_in_text(p.description, city, country)
        conn.execute(
            """INSERT OR IGNORE INTO postings (company_id, source, external_id, url, title, location_raw, description,
                                               salary_raw, posted_at, fetched_at, content_hash)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (company["id"], p.source, p.external_id, p.url, p.title, p.location_raw, p.description,
             p.salary_raw, p.posted_at, now, chash),
        )
        if row:
            seen.add(row["id"])
            if row["content_hash"] != chash:
                conn.execute(
                    """UPDATE jobs SET title=?, city=?, country=?, location_raw=?, remote=?, apply_url=?, description=?,
                                      salary_raw=?, posted_at=?, content_hash=?, last_seen_at=?, status='open' WHERE id=?""",
                    (p.title, city, country, p.location_raw, int(p.remote), p.url, p.description, salary,
                     p.posted_at, chash, now, row["id"]),
                )
                counts["updated"] += 1
            else:
                conn.execute("UPDATE jobs SET last_seen_at=?, status='open' WHERE id=?", (now, row["id"]))
                counts["unchanged"] += 1
            continue
        key = dedupe_key(company["name"], p.title, city, p.location_raw)
        if owner_id is None:
            dup = conn.execute("SELECT id FROM jobs WHERE dedupe_key = ?", (key,)).fetchone()
        else:
            dup = conn.execute("SELECT id FROM jobs WHERE dedupe_key = ? AND owner_id IS NULL AND source != 'manual'",
                               (key,)).fetchone()
            if not dup:
                key = f"{key}@{owner_id}"
                dup = conn.execute("SELECT id FROM jobs WHERE dedupe_key = ?", (key,)).fetchone()
        if dup:
            seen.add(dup["id"])
            conn.execute("UPDATE jobs SET last_seen_at=?, status='open' WHERE id=?", (now, dup["id"]))
            counts["duplicate"] += 1
            continue
        cur = conn.execute(
            """INSERT INTO jobs (dedupe_key, company_id, source, external_id, title, city, country, location_raw, remote,
                                 apply_url, description, salary_raw, posted_at, first_seen_at, last_seen_at, content_hash,
                                 owner_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (key, company["id"], p.source, p.external_id, p.title, city, country, p.location_raw, int(p.remote), p.url,
             p.description, salary, p.posted_at, now, now, chash, owner_id),
        )
        seen.add(cur.lastrowid)
        counts["new"] += 1
    conn.commit()
    return counts, seen


def close_missing(conn: sqlite3.Connection, company_id: int, source: str, seen: set[int]) -> int:
    rows = conn.execute("SELECT id FROM jobs WHERE company_id=? AND source=? AND status='open'", (company_id, source)).fetchall()
    gone = [r["id"] for r in rows if r["id"] not in seen]
    conn.executemany("UPDATE jobs SET status='closed' WHERE id=?", [(i,) for i in gone])
    conn.commit()
    return len(gone)


def prune_old_jobs(conn: sqlite3.Connection, *, days: int = MAX_AGE_DAYS, now: datetime | None = None,
                   dry_run: bool = False) -> dict:
    """Delete jobs older than `days`, with their scores and analysis, and remember them so collection skips them.
    Kept: jobs someone added by hand, and jobs anyone bookmarked, liked or pushed to Feishu."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    rows = conn.execute(
        """SELECT j.id, j.source, j.external_id, j.posted_at, j.first_seen_at,
                  EXISTS (SELECT 1 FROM insights i JOIN user_jobs u ON u.job_id = i.job_id AND u.user_id = i.user_id
                          WHERE i.job_id = j.id AND u.filter_reason IS NULL) AS on_board
           FROM jobs j
           WHERE j.source != 'manual'
             AND NOT EXISTS (SELECT 1 FROM user_actions a WHERE a.job_id = j.id AND a.kind IN ('bookmark', 'like', 'pushed'))"""
    ).fetchall()
    old = [r for r in rows if (job_age_start(r["posted_at"], r["first_seen_at"]) or now) < cutoff]
    summary = {"deleted": len(old), "were_on_board": sum(1 for r in old if r["on_board"])}
    if dry_run or not old:
        return {**summary, "dry_run": dry_run}
    stamp = now_iso()
    conn.executemany(
        "INSERT OR REPLACE INTO expired_jobs (source, external_id, posted_at, deleted_at) VALUES (?, ?, ?, ?)",
        [(r["source"], r["external_id"], r["posted_at"], stamp) for r in old if r["external_id"]],
    )
    ids = [r["id"] for r in old]
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        marks = ",".join("?" * len(chunk))
        for table in ("actions", "scores", "job_insights", "user_actions", "insights", "user_jobs", "job_facts"):
            conn.execute(f"DELETE FROM {table} WHERE job_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM jobs WHERE id IN ({marks})", chunk)
    conn.executemany("DELETE FROM postings WHERE source = ? AND external_id = ?",
                     [(r["source"], r["external_id"]) for r in old])
    half_year_ago = (now - timedelta(days=180)).replace(microsecond=0).isoformat()
    conn.execute("DELETE FROM expired_jobs WHERE deleted_at < ?", (half_year_ago,))
    conn.commit()
    if len(ids) >= 200:
        conn.execute("VACUUM")  # give the space back after a big clean-up
    return {**summary, "dry_run": False}


def collect(conn: sqlite3.Connection, http: httpx.Client, only: str | None = None) -> dict:
    """Read every company's careers site. Collectors fetch the details of postings only where someone on the board
    wants to work (everyone's regions together)."""
    from .db import everyone_regions

    with regions_wanted(everyone_regions(conn)):
        return _collect(conn, http, only)


def _collect(conn: sqlite3.Connection, http: httpx.Client, only: str | None) -> dict:
    from .following import refresh_active

    refresh_active(conn)  # companies found for people are read while someone follows them
    run_id = start_run(conn, "collect")
    summary: dict = {}
    ok = True
    for row in conn.execute("SELECT * FROM companies WHERE active = 1 ORDER BY id").fetchall():
        company = dict(row)
        names = {company["name"].lower(), (company["short_name"] or "").lower()}
        if only and only.lower() not in names:
            continue
        if company["ats"] == "manual":
            continue  # companies created by 添加 have no board to collect
        module = get_collector(company["ats"] or "")
        if not module or (company["ats"] not in SLUGLESS and not company["ats_slug"]):
            summary[company["name"]] = {"skipped": f"暂不支持这个招聘页：{company['careers_url']}"}
            continue
        try:
            # Several boards for one company are separated by ";" (e.g. Sony's global and Japan boards).
            postings = []
            known = {r["external_id"] for r in conn.execute("SELECT external_id FROM jobs WHERE company_id = ? AND source = ?",
                                                            (company["id"], company["ats"]))}
            with known_postings(known):
                for slug in (company["ats_slug"] or "").split(";") if company["ats_slug"] else [None]:
                    postings += module.fetch(http, slug.strip() if slug else None)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            summary[company["name"]] = {"error": str(exc)[:300]}
            ok = False
            continue
        counts, seen = store_postings(conn, company, postings)
        # An empty board is more likely an outage than every job closing at once, so keep jobs open then.
        counts["closed"] = close_missing(conn, company["id"], company["ats"], seen) if postings else 0
        counts["fetched"] = len(postings)
        summary[company["name"]] = counts
    finish_run(conn, run_id, ok, summary)
    return summary


def add_manual(conn: sqlite3.Connection, *, company: str, title: str, city: str | None, url: str | None,
               description: str, location_raw: str | None = None, salary_raw: str | None = None,
               owner_id: int = OWNER_ID) -> int:
    """A job you add by hand. Only you see it, and preferences never fold it away."""
    company_id = conn.execute("SELECT id FROM companies WHERE name = ?", (company,)).fetchone()
    company_id = company_id["id"] if company_id else upsert_company(conn, {"name": company, "origin": "manual", "ats": "manual"})
    now = now_iso()
    location_raw = location_raw or city
    chash = content_hash(title, location_raw, description, salary_raw)
    cur = conn.execute(
        """INSERT INTO jobs (dedupe_key, company_id, source, external_id, title, city, country, location_raw, apply_url,
                             description, salary_raw, first_seen_at, last_seen_at, content_hash, owner_id)
           VALUES (?, ?, 'manual', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (f"manual|{uuid.uuid4().hex}", company_id, uuid.uuid4().hex, title, city, country_of(city), location_raw, url,
         description, salary_raw, now, now, chash, owner_id),
    )
    conn.commit()
    return cur.lastrowid


# ---------- filter ----------
def _company_of(row) -> dict:
    return {"name": row["company_name"], "company_type": row["company_type"], "company_size": row["company_size"]}


def _not_yours(row, user_id: int) -> str | None:
    """A job someone else added by hand, or that the agent found through their own login, stays on their board only."""
    owner = row["owner_id"] or (OWNER_ID if row["source"] == "manual" else None)
    if owner is not None and owner != user_id:
        return "别人的岗位"
    return None


BLOGGER_KIND = "博主推荐"  # jobs.direct_kind of a job an X blogger recommended (jobs.via is the blogger)
NOT_CAREERS = {"manual", "x", "boss", "maimai", "linkedin", "xhs", "1p3a"}  # sources that aren't a company's careers site


def your_lists(conn: sqlite3.Connection, user_id: int) -> tuple[set[int], set[str], frozenset[str]]:
    """This account's companies (their careers-site jobs count for it), the X bloggers it follows, and what the companies
    it is done with are recognised by."""
    from .following import my_company_ids
    from .memory import out_keys

    bloggers = {r["username"] for r in conn.execute("SELECT username FROM user_bloggers WHERE user_id = ?", (user_id,))}
    return my_company_ids(conn, user_id), bloggers, out_keys(conn, user_id)


def _excluded(row, user_id: int, lists: tuple[set[int], set[str], frozenset[str]]) -> str | None:
    """Not on this account's board whatever its preferences: someone else's job, a job at a company it hid altogether
    (memory.py), a careers-site job of a company that isn't on its list, a blogger's pick from a blogger it doesn't follow."""
    from .memory import OUT

    reason = _not_yours(row, user_id)
    if reason:
        return reason
    companies, bloggers, out = lists
    if out and row["source"] != "manual" and out & keys_of(row["company_name"]):
        return OUT
    if row["source"] == "x" and row["direct_kind"] == BLOGGER_KIND:
        return None if (row["via"] or "") in bloggers else "不是你关注的博主"
    if row["source"] in NOT_CAREERS or row["source"].startswith("custom:"):
        return None
    return None if row["company_id"] in companies else "不在你的公司名单"


def recompute_totals(conn: sqlite3.Connection, settings: dict, user_id: int = OWNER_ID) -> None:
    """Totals come from the stored scores, what research.py found out about the company, and the preference weights, so a
    change in any of them re-ranks every scored job at once without calling the model again."""
    from .research import scores as found_out

    found = found_out(conn)
    rows = conn.execute(
        """SELECT j.id, j.company_id, j.title, j.description, COALESCE(i.company_type, c.company_type) AS company_type, i.directions
           FROM jobs j JOIN companies c ON c.id = j.company_id
           JOIN insights i ON i.job_id = j.id AND i.user_id = ?""", (user_id,)
    ).fetchall()
    for r in rows:
        directions = json.loads(r["directions"])
        text = f"{r['title']}\n{r['description'] or ''}"
        totals = {}
        for sc in conn.execute("""SELECT s.resume_id, s.dims FROM scores s JOIN resumes rs ON rs.id = s.resume_id
                                  WHERE s.job_id = ? AND rs.user_id = ?""", (r["id"], user_id)).fetchall():
            totals[sc["resume_id"]] = total_score(dims_of(json.loads(sc["dims"]), found.get(r["company_id"])), directions,
                                                  r["company_type"], text, settings)
            conn.execute("UPDATE scores SET total = ? WHERE job_id = ? AND resume_id = ?", (totals[sc["resume_id"]], r["id"], sc["resume_id"]))
        if totals:
            best = max(totals, key=totals.get)
            conn.execute("UPDATE insights SET best_resume_id = ?, verdict = ? WHERE job_id = ? AND user_id = ?",
                         (best, verdict_for(totals[best]), r["id"], user_id))
    conn.commit()


def refresh_filters(conn: sqlite3.Connection, settings: dict, user_id: int = OWNER_ID) -> dict:
    """Recompute one account's totals and why each open job is folded away for them, e.g. after preferences change."""
    from .research import scores as found_out

    recompute_totals(conn, settings, user_id)
    found = found_out(conn)
    rows = conn.execute(
        """SELECT j.*, c.name AS company_name, c.company_type, c.company_size,
                  i.directions AS insight_directions, i.visa AS insight_visa, i.company_type AS insight_type,
                  (SELECT MAX(s.total) FROM scores s JOIN resumes rs ON rs.id = s.resume_id
                   WHERE s.job_id = j.id AND rs.user_id = ?) AS best_total
           FROM jobs j JOIN companies c ON c.id = j.company_id
           LEFT JOIN insights i ON i.job_id = j.id AND i.user_id = ?
           WHERE j.status = 'open'""", (user_id, user_id)
    ).fetchall()
    counts: dict[str, int] = {}
    lists = your_lists(conn, user_id)
    for r in rows:
        job = dict(r)
        reason = _excluded(r, user_id, lists) or pre_filter(job, _company_of(r), settings)
        if reason is None and r["insight_directions"] is not None:
            insight = {"directions": json.loads(r["insight_directions"]), "visa": r["insight_visa"], "best_total": r["best_total"],
                       "company_type": r["insight_type"], "freedom": (found.get(r["company_id"]) or {}).get("freedom")}
            reason = post_filter(insight, job, settings)
        conn.execute("""INSERT INTO user_jobs (user_id, job_id, filter_reason) VALUES (?, ?, ?)
                        ON CONFLICT (user_id, job_id) DO UPDATE SET filter_reason = excluded.filter_reason""",
                     (user_id, r["id"], reason))
        counts[reason or "保留"] = counts.get(reason or "保留", 0) + 1
    conn.commit()
    return counts


def visible_under(conn: sqlite3.Connection, settings: dict, user_id: int = OWNER_ID) -> set[int]:
    """Scored open jobs that would be on the account's board under these settings. Nothing is written: used to show
    what a change would do before it is made."""
    from .research import scores as found_out

    found = found_out(conn)
    rows = conn.execute(
        """SELECT j.*, c.name AS company_name, c.company_type, c.company_size,
                  i.directions AS insight_directions, i.visa AS insight_visa, i.company_type AS insight_type
           FROM jobs j JOIN companies c ON c.id = j.company_id
           JOIN insights i ON i.job_id = j.id AND i.user_id = ?
           WHERE j.status = 'open'""", (user_id,)).fetchall()
    dims_by_job: dict[int, list[dict]] = {}
    for sc in conn.execute("""SELECT s.job_id, s.dims FROM scores s JOIN resumes rs ON rs.id = s.resume_id
                              WHERE rs.user_id = ?""", (user_id,)):
        dims_by_job.setdefault(sc["job_id"], []).append(json.loads(sc["dims"]))
    visible = set()
    lists = your_lists(conn, user_id)
    for r in rows:
        job = dict(r)
        if _excluded(r, user_id, lists) or pre_filter(job, _company_of(r), settings):
            continue
        directions = json.loads(r["insight_directions"])
        text = f"{r['title']}\n{r['description'] or ''}"
        kind = r["insight_type"] or r["company_type"]
        known = found.get(r["company_id"])
        totals = [total_score(dims_of(d, known), directions, kind, text, settings) for d in dims_by_job.get(r["id"], [])]
        insight = {"directions": directions, "visa": r["insight_visa"], "best_total": max(totals) if totals else None,
                   "company_type": r["insight_type"], "freedom": (known or {}).get("freedom")}
        if post_filter(insight, job, settings) is None:
            visible.add(r["id"])
    return visible


def place_again(conn: sqlite3.Connection) -> int:
    """Open jobs named in several places ("London/Seoul/Paris") are put where people want them now: what they want
    changes, and jobs from X and the login sites were put at the first one until 2026-12-23."""
    from .db import everyone_regions

    wanted, moved = everyone_regions(conn), 0
    for r in conn.execute("""SELECT id, city, country, location_raw FROM jobs WHERE status = 'open' AND source != 'manual'
                             AND location_raw IS NOT NULL AND location_raw != ''""").fetchall():
        if r["city"] in wanted or r["country"] in wanted:
            continue
        city, country = locate(r["location_raw"], wanted)
        if (city in wanted or country in wanted) and (city, country) != (r["city"], r["country"]):
            conn.execute("UPDATE jobs SET city = ?, country = ? WHERE id = ?", (city, country, r["id"]))
            moved += 1
    conn.commit()
    return moved


def pay_again(conn: sqlite3.Connection) -> int:
    """Open jobs whose text states the pay but that were stored without it (before 2026-12-23 only the site's own pay
    field was read)."""
    found = [(pay, r["id"]) for r in conn.execute("""SELECT id, city, country, description FROM jobs
                 WHERE status = 'open' AND COALESCE(salary_raw, '') = '' AND description IS NOT NULL""")
             if (pay := _pay_in_text(r["description"], r["city"], r["country"]))]
    conn.executemany("UPDATE jobs SET salary_raw = ? WHERE id = ?", found)
    conn.commit()
    return len(found)


# ---------- score ----------
NEAR_MISS = 10  # points under the floor


def to_score(conn: sqlite3.Connection, settings: dict, user_id: int, ignore_filters: bool = False,
             job_ids: list[int] | None = None) -> list[sqlite3.Row]:
    """The jobs waiting for a score, newest first: new or changed since their last one (or marked); and once the prompt
    has changed (RUBRIC_VERSION), the ones on the board and the near misses. A new score moves a job either way:
    scoring only the board's again would only ever take jobs off it (4 of 10 on 2026-12-23). The rest keep theirs."""
    sql = """SELECT j.*, c.name AS company_name, c.company_type, c.company_size
             FROM jobs j JOIN companies c ON c.id = j.company_id
             JOIN user_jobs u ON u.job_id = j.id AND u.user_id = ?
             WHERE j.status = 'open' AND (u.scored_hash IS NULL OR u.scored_hash != j.content_hash OR EXISTS (
                 SELECT 1 FROM scores old JOIN resumes rs ON rs.id = old.resume_id
                 WHERE old.job_id = j.id AND rs.user_id = u.user_id AND old.rubric_version != ?
                   AND (u.filter_reason IS NULL OR old.total >= ?)))"""
    params: list = [user_id, RUBRIC_VERSION, (settings.get("minScore") or 0) - NEAR_MISS]
    if job_ids:
        sql += f" AND j.id IN ({','.join('?' * len(job_ids))})"
        params += job_ids
    rows = conn.execute(sql + " ORDER BY j.first_seen_at DESC, j.id DESC", params).fetchall()
    if ignore_filters:
        return rows
    lists = your_lists(conn, user_id)
    return [r for r in rows if not (_excluded(r, user_id, lists) or pre_filter(dict(r), _company_of(r), settings))]


def load_resumes(conn: sqlite3.Connection, user_id: int = OWNER_ID) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, name, lang, text, placeholder FROM resumes WHERE user_id = ? ORDER BY id", (user_id,))]


def save_score(conn: sqlite3.Connection, job_id: int, out: dict, model: str, user_id: int = OWNER_ID) -> None:
    now = now_iso()
    for rid, dims in out["scores"].items():
        conn.execute(
            """INSERT INTO scores (job_id, resume_id, dims, total, model, rubric_version, scored_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (job_id, resume_id) DO UPDATE SET dims=excluded.dims, total=excluded.total,
                 model=excluded.model, rubric_version=excluded.rubric_version, scored_at=excluded.scored_at""",
            (job_id, rid, json.dumps(dims), out["totals"][rid], model, RUBRIC_VERSION, now),
        )
    conn.execute(
        """INSERT INTO insights (job_id, user_id, directions, level, visa, one_line, fit_summary, reasons, best_resume_id,
                                 verdict, model, scored_at, company_type)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (job_id, user_id) DO UPDATE SET directions=excluded.directions, level=excluded.level,
             visa=excluded.visa, one_line=excluded.one_line, fit_summary=excluded.fit_summary, reasons=excluded.reasons,
             best_resume_id=excluded.best_resume_id, verdict=excluded.verdict, model=excluded.model,
             scored_at=excluded.scored_at, company_type=excluded.company_type""",
        (job_id, user_id, json.dumps(out["directions"], ensure_ascii=False), out["level"], out["visa"], out["oneLine"],
         out["fitSummary"], json.dumps(out["reasons"], ensure_ascii=False), out["best"], out["verdict"], model, now,
         out.get("company_type")),
    )


def score_pending(conn: sqlite3.Connection, llm: GLMClient, settings: dict, model: str, limit: int | None = None,
                  ignore_filters: bool = False, job_ids: list[int] | None = None, workers: int = 1,
                  user_id: int = OWNER_ID, progress=None) -> dict:
    """Score, for one account, the open jobs that wait for it (to_score). Jobs their preferences fold away before
    scoring (place, pay, blocked words …) are skipped unless asked; a job folded away only for its last score is
    scored again. `progress(done, total)` is called as scores come in."""
    from . import soft_memory
    from .memory import for_scoring
    from .research import scores as found_out
    from .userprefs import get_profile

    llm.user_id = user_id  # the 平台 page counts these calls as this account's
    resumes = load_resumes(conn, user_id)
    if not resumes:
        raise RuntimeError("还没有简历：先运行 init，或导入简历")
    profile = get_profile(conn, user_id)
    refresh_filters(conn, settings, user_id)
    rows = to_score(conn, settings, user_id, ignore_filters, job_ids)
    if limit:
        rows = rows[:limit]
    lists, found, hidden = your_lists(conn, user_id), found_out(conn), for_scoring(conn, user_id)
    soft_mem = soft_memory.for_scoring(conn, user_id=user_id)
    run_id = start_run(conn, "score")
    scored, failed = 0, []

    def attempt(r):
        try:
            return score_job(llm, job=dict(r), company=_company_of(r), resumes=resumes, settings=settings, model=model,
                             profile=profile, found=found.get(r["company_id"]), hidden=hidden, soft_memory=soft_mem), None
        except (LLMError, ValueError) as exc:
            return None, exc

    # Model calls run in parallel threads; every database write stays on this thread.
    if workers > 1:
        pool = ThreadPoolExecutor(max_workers=workers)
        results = ((futures[f], f.result()) for futures in [{pool.submit(attempt, r): r for r in rows}] for f in as_completed(futures))
    else:
        pool = None
        results = ((r, attempt(r)) for r in rows)
    try:
        for r, (out, error) in results:
            job, company = dict(r), _company_of(r)
            if error is not None:
                failed.append({"job_id": job["id"], "title": job["title"], "error": str(error)[:200]})
                if progress:
                    progress(scored + len(failed), len(rows))
                continue
            save_score(conn, job["id"], out, model, user_id)
            insight = {**out, "best_total": out["totals"][out["best"]], "freedom": (found.get(r["company_id"]) or {}).get("freedom")}
            reason = _excluded(r, user_id, lists) or pre_filter(job, company, settings) or post_filter(insight, job, settings)
            conn.execute("UPDATE user_jobs SET scored_hash = ?, filter_reason = ? WHERE user_id = ? AND job_id = ?",
                         (job["content_hash"], reason, user_id, job["id"]))
            conn.commit()
            scored += 1
            if progress:
                progress(scored + len(failed), len(rows))
    finally:
        if pool:
            pool.shutdown(wait=True)
    summary = {"candidates": len(rows), "scored": scored, "failed": failed}
    finish_run(conn, run_id, not failed, {**summary, "user_id": user_id})
    return summary


def mark_for_rescoring(conn: sqlite3.Connection, user_id: int) -> None:
    """Every job of this account is scored again at its next scoring (new directions or company types to judge by);
    the old scores stay on the board until then."""
    conn.execute("UPDATE user_jobs SET scored_hash = NULL WHERE user_id = ?", (user_id,))
    conn.commit()


def pending_count(conn: sqlite3.Connection, settings: dict, user_id: int) -> int:
    """How many of this account's jobs are waiting to be scored."""
    return len(to_score(conn, settings, user_id))


def scoring_users(conn: sqlite3.Connection) -> list[int]:
    """Accounts whose jobs get scored: active, with a resume, and either the board's first account or done with the
    interview."""
    return [r["id"] for r in conn.execute(
        """SELECT u.id FROM users u
           WHERE u.status = 'active' AND EXISTS (SELECT 1 FROM resumes r WHERE r.user_id = u.id)
             AND (u.id = ? OR EXISTS (SELECT 1 FROM profiles p WHERE p.user_id = u.id AND p.onboarded_at IS NOT NULL))
           ORDER BY u.id""", (OWNER_ID,))]
