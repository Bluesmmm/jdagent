"""X 博主: accounts on X that often share job openings in someone's field (people and media accounts, not the hiring
companies themselves, which 「X 直招」 already covers).

- Suggested per account: recent X posts with its own field's words and job words, grouped by author; the model picks
  the authors that keep sharing openings in that field (not the companies, their recruiters, job seekers or ads).
  Suggestions appear on the 数据源 page; 关注 adds the blogger, 不感兴趣 drops it for good.
- Read when X is: the new posts of every followed blogger (one read per blogger, however many follow it). The model
  takes out each specific opening a post recommends (company + role); they become jobs from source "x" marked
  博主推荐, and only the blogger's followers see them.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time

import httpx

from .collectors import Posting
from .config import Settings
from .db import now_iso
from .llm import GLMClient, LLMError, LLMFormatError

USER_URL = "https://api.x.com/2/users/by/username/{}"
TWEETS_URL = "https://api.x.com/2/users/{}/tweets"
MAX_FOLLOWED = 30
SUGGEST_AT_MOST = 6
SUGGEST_PER_KIND = 4
BATCH = 10
MEMBER_DAILY_BATCHES = 6
ADMIN_DAILY_BATCHES = 30
LOOK_TIMEOUT_SECONDS = 300  # expire a stuck background look so the page stops showing a skeleton forever
NOTE_TTL_SECONDS = 600  # expire transient failure/timeout notes so they never linger forever
TIMEOUT_NOTE = "获取超时，暂未获取到推荐结果，请稍后重试"
KIND_CURATOR = "curator"
KIND_HIRING = "hiring"
VALID_KINDS = (KIND_CURATOR, KIND_HIRING)
KIND_LABELS = {
    KIND_CURATOR: "行业汇总博主",
    KIND_HIRING: "活跃招聘的团队负责人 / Staff",
}
JOB_WORDS_EN = '(jobs OR hiring OR openings OR "job alert" OR roles OR vacancy OR vacancies)'
JOB_WORDS_CN = "(岗位 OR 招聘 OR 内推 OR 职位 OR 机会 OR 急招)"
_HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")

READ_PROMPT = """你在帮一个找工作的人读他关注的 X 博主的帖子，把里面推荐或分享的具体岗位拿出来。下面每条是一条帖子，带帖子里的链接。
一条帖子可能推荐好几个岗位，也可能一个都没有。只要「某家公司的一个具体职位」（公司 + 职位），博主不必是这家公司的人。
这些不算：泛泛谈行业和求职、课程和广告、找工作的人发的、只说某公司在扩张却没有具体职位的。
只输出 JSON：{"posts": [{"i": 序号, "jobs": [{"company": "公司名", "title": "职位名", "city": "工作地点，看不出就留空", "apply_url": "帖子里这个职位的链接，没有就留空"}]}]}
每条帖子都要有一项；没有岗位时 jobs 是空列表。"""

PICK_CURATOR_PROMPT = """你在帮一个找工作的人找值得关注的「行业汇总博主」：经常在 X 上收集、汇总并分享他这个领域多家公司岗位和招聘信息的个人、媒体或社区账号。
这个人：{about}
下面是最近发过相关帖子的账号，每个带简介、粉丝数和最近的几条帖子。挑出值得推荐给他的，最多 {n} 个，最值得的在前。
这些不要：只发自家公司岗位的官方账号、只偶尔提到一次的、找工作的人、卖课和广告、和他的领域无关的。
只输出 JSON：{{"pick": [{{"username": "账号，不带 @", "why": "20 字以内，书面语：推荐关注的理由"}}]}}；一个都不值得就输出 {{"pick": []}}。"""

PICK_HIRING_PROMPT = """你在帮一个找工作的人找值得关注的「活跃招聘的团队负责人 / Staff」（公司 HR / 招聘专员也可以考虑）：近期在 X 上直接发自己团队或本公司具体岗位招聘帖子的团队负责人、Staff/Principal 工程师、研究者，或者活跃的公司 HR / 招聘专员。
这个人：{about}
下面是最近发过招聘帖子的账号，每个带简介、粉丝数和最近的几条帖子。挑出值得推荐给他的，最多 {n} 个，最值得的在前。
这些不要：找工作的人、卖课和广告、不具名猎头和中介、只泛泛谈行业却没有具体招聘意图的、和他的领域无关的。
只输出 JSON：{{"pick": [{{"username": "账号，不带 @", "why": "20 字以内，书面语：推荐关注的理由"}}]}}；一个都不值得就输出 {{"pick": []}}。"""

PICK_PROMPT = PICK_CURATOR_PROMPT


def _clean_kind(raw) -> str:
    val = str(raw or "").strip().lower()
    return val if val in VALID_KINDS else KIND_CURATOR


class BloggerError(Exception):
    pass


def clean_handle(raw) -> str | None:
    """An X account as people write it — @name, name, x.com/name — in lower case, or None."""
    text = str(raw or "").strip()
    m = re.search(r"(?:x|twitter)\.com/(@?[A-Za-z0-9_]{1,15})", text)
    handle = (m.group(1) if m else text).lstrip("@").strip()
    return handle.lower() if _HANDLE.match(handle) else None


def _get(http: httpx.Client, bearer: str, url: str, params: dict) -> dict:
    resp = http.get(url, params=params, headers={"Authorization": f"Bearer {bearer}"}, timeout=30)
    if resp.status_code == 429:
        raise BloggerError("X 请求次数已达上限，请稍后重试")
    if resp.status_code == 404:
        return {}
    if resp.status_code != 200:
        raise BloggerError(f"X 返回 {resp.status_code}：{resp.text[:200]}")
    return resp.json()


def lookup(http: httpx.Client, bearer: str, handle: str) -> dict | None:
    """An X account by its handle: {id, username, name, description, followers}, or None when there is none."""
    body = _get(http, bearer, USER_URL.format(handle), {"user.fields": "name,username,description,public_metrics"})
    user = body.get("data")
    if not user:
        return None
    return {"id": user["id"], "username": user["username"].lower(), "name": user.get("name") or "",
            "description": user.get("description") or "",
            "followers": (user.get("public_metrics") or {}).get("followers_count")}


# ---------- each account's bloggers ----------
def follow(conn: sqlite3.Connection, user_id: int, info: dict) -> bool:
    """Follow an account looked up on X; False when already followed or when the list is full."""
    have = conn.execute("SELECT COUNT(*) FROM user_bloggers WHERE user_id = ?", (user_id,)).fetchone()[0]
    if have >= MAX_FOLLOWED:
        return False
    kind = _clean_kind(info.get("kind"))
    cur = conn.execute("""INSERT OR IGNORE INTO user_bloggers (user_id, username, x_user_id, name, description, kind, created_at)
                          VALUES (?, ?, ?, ?, ?, ?, ?)""",
                       (user_id, info["username"].lower(), info["id"], info.get("name") or "",
                        (info.get("description") or "")[:300], kind, now_iso()))
    conn.execute("UPDATE blogger_suggestions SET status = 'followed', decided_at = ? WHERE user_id = ? AND username = ?",
                 (now_iso(), user_id, info["username"].lower()))
    conn.commit()
    return cur.rowcount > 0


def unfollow(conn: sqlite3.Connection, user_id: int, handle: str) -> bool:
    cur = conn.execute("DELETE FROM user_bloggers WHERE user_id = ? AND username = ?", (user_id, (handle or "").lower()))
    conn.commit()
    return cur.rowcount > 0


def followed(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """The bloggers this account follows, with how many openings each recommended in the last 30 days."""
    rows = conn.execute(
        """SELECT b.*, (SELECT COUNT(*) FROM jobs j WHERE j.via = b.username
                         AND j.first_seen_at >= datetime('now', '-30 days')) AS jobs
           FROM user_bloggers b WHERE b.user_id = ? ORDER BY b.created_at, b.rowid""", (user_id,)).fetchall()
    return [{"username": r["username"], "name": r["name"] or "", "description": r["description"] or "",
             "kind": _clean_kind(r["kind"]), "jobs": r["jobs"] or 0} for r in rows]


def waiting(conn: sqlite3.Connection, user_id: int) -> list[int]:
    """Batches with blogger suggestions not decided on yet, the one on the page first."""
    return [r["batch"] for r in conn.execute("""SELECT DISTINCT COALESCE(batch, 0) AS batch FROM blogger_suggestions
                                                WHERE user_id = ? AND status = 'new' ORDER BY 1""", (user_id,))]


def put_aside(conn: sqlite3.Connection, user_id: int, before: int) -> None:
    """换一批: what is left of the batches before this one has been seen, without a yes or a no."""
    conn.execute("""UPDATE blogger_suggestions SET status = 'passed', decided_at = ?
                    WHERE user_id = ? AND status = 'new' AND COALESCE(batch, 0) < ?""", (now_iso(), user_id, before))
    conn.commit()


def suggestions(conn: sqlite3.Connection, user_id: int, batch: int | None = None) -> list[dict]:
    if batch is None:
        rows = conn.execute("""SELECT * FROM blogger_suggestions WHERE user_id = ? AND status = 'new'
                               ORDER BY id LIMIT 16""", (user_id,)).fetchall()
    else:
        rows = conn.execute("""SELECT * FROM blogger_suggestions WHERE user_id = ? AND status = 'new'
                               AND COALESCE(batch, 0) = ? ORDER BY id LIMIT 16""", (user_id, batch)).fetchall()
    return [{"id": r["id"], "username": r["username"], "name": r["name"] or "", "description": r["description"] or "",
             "followers": r["followers"], "why": r["why"] or "", "sampleUrl": r["sample_url"] or "",
             "kind": _clean_kind(r["kind"])} for r in rows]


def overview(conn: sqlite3.Connection, user_id: int, x_ready: bool | None = None, x_enabled: bool | None = None) -> dict:
    """推荐 X 博主 on the page: the current batch, how many are followed, and whether another batch is being found."""
    _expire_stale(user_id)
    with _lock:
        looking = _looking.get(user_id, "")
        note = _notes.get(user_id, "")
    batches = waiting(conn, user_id)
    out = {"items": suggestions(conn, user_id, batches[0]) if batches else [],
           "followed": len(followed(conn, user_id)), "looking": looking, "note": note}
    if x_ready is not None:
        out["xReady"] = bool(x_ready)
    if x_enabled is not None:
        out["xEnabled"] = bool(x_enabled)
    return out


def batches_today(conn: sqlite3.Connection, user_id: int) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM blogger_batches WHERE user_id = ? AND created_at >= ?",
                        (user_id, now_iso()[:10])).fetchone()["n"]


def may_look(conn: sqlite3.Connection, user: dict) -> bool:
    """Whether the account may have another blogger batch looked for today."""
    return batches_today(conn, user["id"]) < (ADMIN_DAILY_BATCHES if user["role"] == "admin" else MEMBER_DAILY_BATCHES)


def keep_some(conn: sqlite3.Connection, settings: Settings, user: dict) -> None:
    """After a decision: when none is left to look at, the next batch is looked for without being asked."""
    from .source_config import effective_x_token

    if not waiting(conn, user["id"]) and effective_x_token(conn, settings) and may_look(conn, user):
        start(settings, user["id"])


def decide(conn: sqlite3.Connection, user_id: int, sid: int, accept: bool) -> dict | None:
    """关注 or 不感兴趣 on a suggestion of this account's; None when there is no such suggestion."""
    row = conn.execute("SELECT * FROM blogger_suggestions WHERE id = ? AND user_id = ?", (sid, user_id)).fetchone()
    if not row:
        return None
    if row["status"] == "new":
        if accept:
            follow(conn, user_id, {"id": row["x_user_id"], "username": row["username"], "name": row["name"],
                                   "description": row["description"], "kind": _clean_kind(row["kind"])})
        else:
            conn.execute("UPDATE blogger_suggestions SET status = 'dismissed', decided_at = ? WHERE id = ?",
                         (now_iso(), sid))
            conn.commit()
    return {"status": "followed" if accept else "dismissed"}


# ---------- suggesting bloggers ----------
def search_queries_by_kind(settings: dict, keywords) -> dict[str, list[str]]:
    """Separate English/Chinese searches for industry curators and active hiring team leads / Staff / HR."""
    from .agent import words_cn, words_en
    from .x_source import HIRING_CN, HIRING_EN

    en, cn = words_en(settings, keywords), words_cn(settings, keywords)
    curator: list[str] = []
    hiring: list[str] = []
    if en:
        curator.append(f"({' OR '.join(en)}) {JOB_WORDS_EN} -is:retweet -is:reply")
        hiring.append(f"{HIRING_EN} ({' OR '.join(en)}) -is:retweet -is:reply")
    if cn:
        curator.append(f"({' OR '.join(cn)}) {JOB_WORDS_CN} -is:retweet -is:reply")
        hiring.append(f"{HIRING_CN} ({' OR '.join(cn)}) -is:retweet -is:reply")
    return {KIND_CURATOR: curator, KIND_HIRING: hiring}


def search_queries(settings: dict, keywords) -> list[str]:
    """Searches for posts that share openings in this account's field, in English and in Chinese."""
    grouped = search_queries_by_kind(settings, keywords)
    return grouped[KIND_CURATOR]


def candidates(posts: list[dict], users: dict, skip: set[str], limit: int = 15) -> list[dict]:
    """Authors of the posts, those who posted most first (then the most followed), with a few of their posts."""
    from .x_source import post_text

    by_author: dict[str, dict] = {}
    for post in posts:
        user = users.get(post.get("author_id"))
        if not user or user["username"].lower() in skip:
            continue
        entry = by_author.setdefault(user["id"], {"user": user, "posts": []})
        entry["posts"].append(post)
    ranked = sorted(by_author.values(), key=lambda e: (-len(e["posts"]),
                                                       -((e["user"].get("public_metrics") or {}).get("followers_count") or 0)))
    out = []
    for e in ranked[:limit]:
        u = e["user"]
        out.append({"id": u["id"], "username": u["username"].lower(), "name": u.get("name") or "",
                    "description": (u.get("description") or "")[:200],
                    "followers": (u.get("public_metrics") or {}).get("followers_count"),
                    "posts": [post_text(p)[:240] for p in e["posts"][:3]],
                    "sample_url": f"https://x.com/{u['username']}/status/{e['posts'][0]['id']}"})
    return out


def pick(llm: GLMClient, model: str, about: str, found: list[dict], n: int = SUGGEST_AT_MOST,
         kind: str = KIND_CURATOR) -> list[tuple[dict, str]]:
    """The model's choice among the candidates: (candidate, why), best first. Only accounts it was shown."""
    if not found:
        return []
    prompt = PICK_HIRING_PROMPT if _clean_kind(kind) == KIND_HIRING else PICK_CURATOR_PROMPT
    lines = []
    for i, c in enumerate(found, 1):
        posts = "\n".join(f"  - {t}" for t in c["posts"])
        lines.append(f"{i}. @{c['username']}（{c['name']}，粉丝 {c['followers'] if c['followers'] is not None else '未知'}）"
                     f"简介：{c['description'] or '无'}\n{posts}")
    try:
        out = llm.chat_json(purpose=f"x-bloggers-{_clean_kind(kind)}", model=model, messages=[
            {"role": "system", "content": prompt.format(about=about or "（没有写）", n=n)},
            {"role": "user", "content": "\n\n".join(lines)}])
    except (LLMFormatError, LLMError):
        return []
    by_handle = {c["username"]: c for c in found}
    chosen = []
    for item in out.get("pick") or []:
        handle = clean_handle(item.get("username") if isinstance(item, dict) else None)
        if handle in by_handle and all(handle != c["username"] for c, _ in chosen):
            chosen.append((by_handle[handle], str(item.get("why") or "").strip()[:60]))
    return chosen[:n]


def suggest(conn: sqlite3.Connection, settings: Settings, http: httpx.Client, llm: GLMClient, user_id: int) -> dict:
    """New blogger suggestions in two categories (industry curators and active hiring team leads / Staff / HR)."""
    from .source_config import effective_x_token
    from .userprefs import get_profile, user_settings
    from .x_source import search

    token = effective_x_token(conn, settings)
    if not token:
        return {"skipped": "X 尚未接入，暂无法推荐博主", "saved": 0}
    cur = conn.execute("INSERT INTO blogger_batches (user_id, created_at) VALUES (?, ?)", (user_id, now_iso()))
    batch_id = cur.lastrowid
    conn.commit()
    try:
        prefs, profile = user_settings(conn, user_id), get_profile(conn, user_id)
        grouped = search_queries_by_kind(prefs, profile["keywords"])
        if not grouped[KIND_CURATOR] and not grouped[KIND_HIRING]:
            return {"posts": 0, "suggested": [], "saved": 0, "batch": batch_id, "no_queries": True}
        skip = {r["username"] for r in conn.execute("SELECT username FROM user_bloggers WHERE user_id = ?", (user_id,))}
        skip |= {r["username"] for r in conn.execute("SELECT username FROM blogger_suggestions WHERE user_id = ?", (user_id,))}
        about = profile["summary"] or "、".join(list(prefs.get("directions") or {})[:5])
        total_posts = 0
        saved = 0
        suggested_handles: list[str] = []
        picked_seen: set[str] = set()
        for kind in VALID_KINDS:
            posts: list[dict] = []
            users: dict[str, dict] = {}
            label = "行业汇总博主" if kind == KIND_CURATOR else "活跃招聘负责人 / Staff"
            step(user_id, f"正在检索{label}")
            for query in grouped[kind]:
                data, found_users, _ = search(http, token, query, None,
                                              user_fields="name,username,description,public_metrics")
                posts += data
                users.update(found_users)
            total_posts += len(posts)
            step(user_id, f"正在筛选{label}")
            pool = candidates(posts, users, skip | picked_seen)
            chosen = pick(llm, settings.score_model, about, pool, n=SUGGEST_PER_KIND, kind=kind)
            for c, why in chosen:
                ins = conn.execute(
                    """INSERT OR IGNORE INTO blogger_suggestions
                       (user_id, username, x_user_id, name, description, followers, why, sample_url, batch, kind, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (user_id, c["username"], c["id"], c["name"], c["description"], c["followers"], why, c["sample_url"],
                     batch_id, kind, now_iso()),
                )
                if ins.rowcount > 0:
                    saved += 1
                    picked_seen.add(c["username"])
                    suggested_handles.append(c["username"])
        conn.commit()
        return {"posts": total_posts, "suggested": suggested_handles, "saved": saved, "batch": batch_id}
    finally:
        conn.execute("UPDATE blogger_batches SET finished_at = ? WHERE id = ?", (now_iso(), batch_id))
        conn.commit()


# ---------- reading followed bloggers ----------
def _read_batch(llm: GLMClient, model: str, batch: list[dict]) -> list[tuple[dict, list[dict]]]:
    from .x_source import _sensitive, post_links, post_text

    lines = [f"{i}. 帖子：{post_text(p)[:1500]}\n链接：{'、'.join(post_links(p)[:5]) or '无'}" for i, p in enumerate(batch, 1)]
    try:
        out = llm.chat_json(purpose="x-blogger-read", model=model, messages=[
            {"role": "system", "content": READ_PROMPT}, {"role": "user", "content": "\n\n".join(lines)}])
    except LLMFormatError:
        return []
    except LLMError as exc:
        if not _sensitive(exc):
            raise
        if len(batch) == 1:
            return []  # the one post GLM won't read
        half = len(batch) // 2  # find the post it refuses by splitting the batch
        return _read_batch(llm, model, batch[:half]) + _read_batch(llm, model, batch[half:])
    found = []
    for item in out.get("posts") or []:
        try:
            post = batch[int(item.get("i")) - 1]
        except (TypeError, ValueError, IndexError):
            continue
        jobs = []
        for job in (item.get("jobs") or [])[:8]:
            if not isinstance(job, dict):
                continue
            company, title = str(job.get("company") or "").strip(), str(job.get("title") or "").strip()
            if company and title:
                link = str(job.get("apply_url") or "").strip()
                jobs.append({"company": company[:200], "title": title[:300], "city": str(job.get("city") or "").strip()[:60],
                             "apply_url": link if link in post_links(post) else ""})
        if jobs:
            found.append((post, jobs))
    return found


def read(conn: sqlite3.Connection, settings: Settings, http: httpx.Client, llm: GLMClient) -> dict:
    """New posts of every blogger anyone active follows; the openings they recommend become jobs for their followers."""
    from .source_config import effective_x_token

    token = effective_x_token(conn, settings)
    if not token:
        return {"skipped": "没有配置 X 的密钥"}
    summary = {"bloggers": 0, "posts": 0, "jobs": 0, "new": 0}
    rows = conn.execute("""SELECT DISTINCT b.x_user_id, b.username, b.name FROM user_bloggers b
                           JOIN users u ON u.id = b.user_id AND u.status = 'active'""").fetchall()
    for row in rows:
        try:
            _read_one(conn, settings, http, llm, row, summary, token=token)
        except BloggerError as exc:  # X's limit for now: the rest wait for the next look
            summary["error"] = str(exc)[:200]
            break
        except (httpx.HTTPError, ValueError) as exc:  # this blogger now; the others still
            summary["error"] = f"@{row['username']}：{exc}"[:200]
    return summary


def _read_one(conn: sqlite3.Connection, settings: Settings, http: httpx.Client, llm: GLMClient, row, summary: dict,
              *, token: str | None = None) -> None:
    """One blogger's new posts: the first time only the latest few."""
    from .importer import find_company
    from .pipeline import BLOGGER_KIND, store_postings
    from .source_config import effective_x_token
    from .x_source import _remember, _since, post_text

    bearer = token or effective_x_token(conn, settings)
    if not bearer:
        return
    label = f"blogger:{row['x_user_id']}"
    params = {"max_results": 100, "exclude": "retweets,replies",
              "tweet.fields": "created_at,author_id,entities,lang,note_tweet"}
    since = _since(conn, label)
    if since:
        params["since_id"] = since
    else:
        params["max_results"] = 20  # first look: the latest few, not the whole history
    body = _get(http, bearer, TWEETS_URL.format(row["x_user_id"]), params)
    posts = body.get("data") or []
    summary["bloggers"] += 1
    summary["posts"] += len(posts)
    known = {r["external_id"].split("-")[0] for r in conn.execute(
        "SELECT external_id FROM jobs WHERE source = 'x' AND via = ?", (row["username"],))}
    fresh = [p for p in posts if p["id"] not in known]
    for start in range(0, len(fresh), BATCH):
        for post, jobs in _read_batch(llm, settings.score_model, fresh[start:start + BATCH]):
            post_url = f"https://x.com/{row['username']}/status/{post['id']}"
            for k, fields in enumerate(jobs):
                external_id = post["id"] if len(jobs) == 1 else f"{post['id']}-{k + 1}"
                company = find_company(conn, fields["company"])
                description = f"{post_text(post)}\n\n— {row['name'] or ''}（@{row['username']}）推荐"
                counts, _ = store_postings(conn, company, [Posting(
                    source="x", external_id=external_id, title=fields["title"], url=fields["apply_url"] or post_url,
                    location_raw=fields["city"], description=description, posted_at=post.get("created_at"))])
                conn.execute("UPDATE jobs SET direct_url = ?, direct_kind = ?, via = ? WHERE source = 'x' AND external_id = ?",
                             (post_url, BLOGGER_KIND, row["username"], external_id))
                conn.commit()
                summary["jobs"] += 1
                summary["new"] += counts["new"]
    newest = (body.get("meta") or {}).get("newest_id")
    if newest:  # only after its posts were read, so a failed read is tried again next time
        _remember(conn, label, newest)


_lock = threading.Lock()
_looking: dict[int, str] = {}
_started: dict[int, float] = {}
_runs: dict[int, object] = {}
_threads: dict[int, threading.Thread] = {}
_running = 0
_notes: dict[int, str] = {}
_note_at: dict[int, float] = {}
_two_at_a_time = threading.BoundedSemaphore(2)


def _set_note(user_id: int, text: str) -> None:
    """Caller must hold _lock."""
    _notes[user_id] = text
    _note_at[user_id] = time.monotonic()


def _clear_note(user_id: int) -> None:
    """Caller must hold _lock."""
    _notes.pop(user_id, None)
    _note_at.pop(user_id, None)


def _expire_stale(user_id: int) -> None:
    """Clear a look past LOOK_TIMEOUT_SECONDS and expire stale notes after NOTE_TTL_SECONDS."""
    now = time.monotonic()
    with _lock:
        started = _started.get(user_id)
        if user_id in _looking and started is not None and now - started >= LOOK_TIMEOUT_SECONDS:
            _looking.pop(user_id, None)
            _started.pop(user_id, None)
            _runs.pop(user_id, None)
            _threads.pop(user_id, None)
            _notes[user_id] = TIMEOUT_NOTE
            _note_at[user_id] = now
        noted_at = _note_at.get(user_id)
        if user_id in _notes and noted_at is not None and now - noted_at >= NOTE_TTL_SECONDS:
            _clear_note(user_id)


def step(user_id: int, text: str) -> None:
    with _lock:
        if user_id not in _looking:
            return
        owner_thread = _threads.get(user_id)
        if owner_thread is None or owner_thread is threading.current_thread():
            _looking[user_id] = text


def start(settings: Settings, user_id: int) -> bool:
    """Find this account's next blogger batch in the background; replaces the batch on the page once ready."""
    _expire_stale(user_id)
    token = object()
    with _lock:
        if user_id in _looking:
            return False
        _looking[user_id] = "正在检索 X 帖子" if _running < 2 else "排队等待中"
        _started[user_id] = time.monotonic()
        _runs[user_id] = token
        _notes.pop(user_id, None)
        _note_at.pop(user_id, None)

    def work() -> None:
        global _running
        from . import db
        from .llm import for_user

        try:
            with _two_at_a_time:
                with _lock:
                    if _runs.get(user_id) is not token:
                        return
                    _running += 1
                    _looking[user_id] = "正在检索 X 帖子"
                try:
                    conn = db.connect(settings.db_path)
                    try:
                        with httpx.Client(timeout=settings.http_timeout, follow_redirects=True) as http:
                            out = suggest(conn, settings, http, for_user(GLMClient(settings, conn), user_id), user_id)
                        with _lock:
                            still_current = _runs.get(user_id) is token
                        if still_current and out.get("saved"):
                            put_aside(conn, user_id, out["batch"])
                        elif not still_current and out.get("saved"):
                            with _lock:
                                if _runs.get(user_id) is None and _notes.get(user_id) == TIMEOUT_NOTE:
                                    _clear_note(user_id)
                    finally:
                        conn.close()
                finally:
                    with _lock:
                        _running -= 1
            with _lock:
                if _runs.get(user_id) is token:
                    if out.get("no_queries"):
                        _set_note(user_id, "请先在设置中选择求职方向或完善求职画像")
                    elif out.get("skipped"):
                        _set_note(user_id, out["skipped"])
                    elif not out.get("saved"):
                        _set_note(user_id, "暂未找到合适的 X 博主，请稍后重试")
        except BloggerError as exc:
            with _lock:
                if _runs.get(user_id) is token:
                    _set_note(user_id, str(exc)[:100])
        except Exception:  # noqa: BLE001 - say so on the page; never take the site down
            with _lock:
                if _runs.get(user_id) is token:
                    _set_note(user_id, "获取失败，请稍后重试")
        finally:
            with _lock:
                if _runs.get(user_id) is token:
                    _looking.pop(user_id, None)
                    _started.pop(user_id, None)
                    _runs.pop(user_id, None)
                    _threads.pop(user_id, None)

    worker = threading.Thread(target=work, name=f"bloggers-{user_id}", daemon=True)
    with _lock:
        if _runs.get(user_id) is token:
            _threads[user_id] = worker
    worker.start()
    return True


def start_suggesting_in_background(settings: Settings, user_id: int, conn: sqlite3.Connection | None = None) -> None:
    """Right after the interview: the first blogger suggestions for this account, using the shared batch runner."""
    from .source_config import effective_x_token

    if effective_x_token(conn, settings):
        start(settings, user_id)
