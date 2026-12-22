"""关注的公司: companies people name in the interview, in 设置 or to Ask Me.

For each one the board looks for its careers site: a company it already reads, a web search for the company's careers
page, or the usual places small companies post (Greenhouse, Ashby, Lever). When it finds a site it can read, the
company joins the others read every 3 hours, and its jobs reach everyone whose preferences they fit. When it can't,
the 数据源 page says so, and the company is looked for again a week later.
"""
from __future__ import annotations

import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import httpx

from .db import OWNER_ID, now_iso

MAX_FOLLOWED = 30
RECHECK_DAYS = 7
STATUS_TEXT = {"new": "正在找它的招聘页", "reading": "已经在读", "unsupported": "暂时读不了"}
_lock = threading.Lock()


def clean_company(name) -> str | None:
    name = re.sub(r"\s+", " ", str(name or "")).strip()
    return name[:60] if len(name) >= 2 and not any(ord(c) < 32 for c in name) else None


def follow(conn: sqlite3.Connection, user_id: int, names) -> list[str]:
    """Start following these companies; returns the names that are new to this account."""
    have = {r["name"].lower() for r in conn.execute("SELECT name FROM user_companies WHERE user_id = ?", (user_id,))}
    added = []
    for raw in names or []:
        name = clean_company(raw)
        if not name or name.lower() in have or len(have) >= MAX_FOLLOWED:
            continue
        conn.execute("INSERT OR IGNORE INTO user_companies (user_id, name, created_at) VALUES (?, ?, ?)",
                     (user_id, name, now_iso()))
        have.add(name.lower())
        added.append(name)
    conn.commit()
    return added


def unfollow(conn: sqlite3.Connection, user_id: int, name: str) -> bool:
    cur = conn.execute("DELETE FROM user_companies WHERE user_id = ? AND lower(name) = lower(?)", (user_id, name.strip()))
    conn.commit()
    return cur.rowcount > 0


def followed(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT f.*, c.name AS company, (SELECT COUNT(*) FROM jobs j WHERE j.company_id = f.company_id
                                           AND j.status = 'open') AS open_jobs
           FROM user_companies f LEFT JOIN companies c ON c.id = f.company_id
           WHERE f.user_id = ? ORDER BY f.created_at, f.rowid""", (user_id,)).fetchall()
    return [{"name": r["name"], "status": r["status"], "statusText": STATUS_TEXT.get(r["status"], ""),
             "note": r["note"] or "", "openJobs": r["open_jobs"] or 0} for r in rows]


def names(conn: sqlite3.Connection, user_id: int) -> list[str]:
    return [r["name"] for r in conn.execute("SELECT name FROM user_companies WHERE user_id = ? ORDER BY created_at, rowid", (user_id,))]


def my_company_ids(conn: sqlite3.Connection, user_id: int) -> set[int]:
    """The companies whose careers-site jobs count for this account: the ones it follows (named in the interview or
    設置, picked from recommendations) and, for the board's first account, the Feishu list it keeps."""
    ids = {r["company_id"] for r in conn.execute(
        "SELECT company_id FROM user_companies WHERE user_id = ? AND company_id IS NOT NULL", (user_id,))}
    if user_id == OWNER_ID:
        ids |= {r["id"] for r in conn.execute("SELECT id FROM companies WHERE origin = 'list'")}
    return ids


def refresh_active(conn: sqlite3.Connection) -> None:
    """A company found for someone is read while an active account follows it (the Feishu list keeps its own)."""
    conn.execute("""UPDATE companies SET active = CASE WHEN EXISTS (
                        SELECT 1 FROM user_companies f JOIN users u ON u.id = f.user_id AND u.status = 'active'
                        WHERE f.company_id = companies.id) THEN 1 ELSE 0 END
                    WHERE origin = 'followed'""")
    conn.commit()


def _due(conn: sqlite3.Connection, user_id: int | None) -> list[sqlite3.Row]:
    """Followed companies to look for now: new ones, and ones not found a week ago."""
    week_ago = (datetime.now(timezone.utc) - timedelta(days=RECHECK_DAYS)).replace(microsecond=0).isoformat()
    sql = """SELECT * FROM user_companies WHERE (status = 'new' OR (status = 'unsupported' AND
                                                 (checked_at IS NULL OR checked_at < ?)))"""
    params: list = [week_ago]
    if user_id is not None:
        sql += " AND user_id = ?"
        params.append(user_id)
    return conn.execute(sql + " ORDER BY created_at", params).fetchall()


def resolve(conn: sqlite3.Connection, finder, user_id: int | None = None, limit: int = 8) -> dict:
    """Look for the careers sites of followed companies that are due. `finder` is a discovery.Discovery (its web
    search and board checks). The same company followed by several people is looked up once."""
    from .collectors import _MODULES
    from .discovery import name_key
    from .pipeline import upsert_company

    found, missing, done = [], [], {}
    for row in _due(conn, user_id)[:limit * 3]:
        key = name_key(row["name"])
        if key not in done:
            if len(done) >= limit:
                break
            done[key] = _find(conn, finder, row["name"], key, _MODULES, upsert_company)
        company_id, note = done[key]
        status = "reading" if company_id else "unsupported"
        conn.execute("UPDATE user_companies SET status = ?, company_id = ?, note = ?, checked_at = ? WHERE user_id = ? AND name = ?",
                     (status, company_id, note, now_iso(), row["user_id"], row["name"]))
        (found if company_id else missing).append(row["name"])
    conn.commit()
    return {"found": found, "missing": missing}


def _find(conn, finder, name: str, key: str, readable: set, upsert_company) -> tuple[int | None, str]:
    from .collectors import detect_ats
    from .discovery import name_key

    for r in conn.execute("SELECT id, name, short_name, ats, careers_url FROM companies"):
        if key and key in (name_key(r["name"]), name_key(r["short_name"] or "")):
            if r["ats"] in readable:
                conn.execute("UPDATE companies SET active = 1 WHERE id = ?", (r["id"],))
                return r["id"], "" if r["name"].lower() == name.lower() else f"就是「{r['name']}」"
            name = r["name"]  # known but not read yet: what is found is filed under it
            break
    # First the careers site the model knows (big employers'), read to see which hiring system it runs on.
    ask = getattr(finder, "careers_urls", None)
    known_urls = [u for u in (ask(name) if ask else []) if not JOB_BOARDS.search(_host(u))]
    for url in known_urls:
        ats, slug = detect_ats(url)
        board = (ats, slug) if ats in readable else finder.resolve_board(name, url, guess=False)
        if board and board[0] in readable:
            ats, slug = board
            return upsert_company(conn, {"name": name, "careers_url": url, "ats": ats, "ats_slug": slug,
                                         "origin": "followed"}, merge=True), f"招聘页：{_host(url)}"
    # Then a web search (small companies' boards often show up there directly).
    candidates: list[str] = []  # careers pages from the search, one per site, job boards left out
    for query in (f"{name} careers jobs", f"{name} 招聘 官网"):
        for result in finder.web_search(query):
            url = result.get("url") or ""
            ats, slug = detect_ats(url)
            if ats in readable:
                return upsert_company(conn, {"name": name, "careers_url": url, "ats": ats, "ats_slug": slug,
                                             "origin": "followed"}, merge=True), f"招聘页：{_host(url)}"
            host = _host(url).lower()
            if (re.search(r"career|jobs|join|招聘|加入我们", url + (result.get("title") or ""), re.I)
                    and not JOB_BOARDS.search(host) and all(_host(c).lower() != host for c in candidates)):
                candidates.append(url)
    # The page itself tells which hiring system it runs on (Oracle, SuccessFactors, Phenom, a Workday link …).
    for url in candidates[:3]:
        board = finder.resolve_board(name, url, guess=False)
        if board and board[0] in readable:
            ats, slug = board
            return upsert_company(conn, {"name": name, "careers_url": url, "ats": ats, "ats_slug": slug,
                                         "origin": "followed"}, merge=True), f"招聘页：{_host(url)}"
    board = finder.resolve_board(name, None)  # small companies' usual boards, by name
    if board and board[0] in readable:
        ats, slug = board
        careers = candidates[0] if candidates else None
        return upsert_company(conn, {"name": name, "careers_url": careers, "ats": ats, "ats_slug": slug,
                                     "origin": "followed"}, merge=True), f"招聘页：{ats}"
    careers = (known_urls or candidates or [None])[0]
    return None, f"它的招聘页在 {_host(careers)}，下周再试" if careers else "没找到招聘页，下周再找"


# Job boards and other sites that list a company's jobs but aren't its careers site.
_BOARD_NAMES = ("linkedin indeed glassdoor jobstreet jobsdb mycareersfuture seek zhipin liepin 51job zhaopin lagou maimai "
                "kanzhun wikipedia baike zhihu facebook instagram twitter x youtube monster careerbuilder ziprecruiter "
                "simplyhired jooble talent efinancialcareers hosco caterer hcareers hospitalityonline weixin qq sohu 163 "
                "sina toutiao baidu 138job veryeast jobui chinahr yingjiesheng dajie douyin bilibili xiaohongshu").split()
# A host that is one of these sites (sg.linkedin.com, mp.weixin.qq.com), not one that merely contains the name.
JOB_BOARDS = re.compile(r"(?:^|\.)(?:" + "|".join(map(re.escape, _BOARD_NAMES)) + r")\.[a-z.]+(?::\d+)?$", re.I)


def _host(url: str | None) -> str:
    m = re.match(r"https?://([^/]+)", url or "")
    return m.group(1) if m else ""


def start_in_background(settings, user_id: int) -> bool:
    """Right after someone names companies: look for their careers sites, read the ones found, and score what came
    in for this account. False when a look is already running."""
    if not _lock.acquire(blocking=False):
        return False

    def work() -> None:
        from . import db
        from .discovery import Discovery
        from .llm import GLMClient, for_user
        from .pipeline import collect, score_pending
        from .userprefs import user_settings

        conn = db.connect(settings.db_path)
        try:
            with httpx.Client(timeout=settings.http_timeout, follow_redirects=True,
                              headers={"User-Agent": "job-board-collector/0.1"}) as http:
                llm = for_user(GLMClient(settings, conn), user_id)
                finder = Discovery(conn, http, llm, settings.glm_api_key, settings.analysis_model,
                                   settings.analysis_fallback_model)
                result = resolve(conn, finder, user_id, limit=20)  # after the interview: all its companies at once
                for name in result["found"]:
                    collect(conn, http, only=name)
            if result["found"]:
                score_pending(conn, llm, user_settings(conn, user_id), settings.score_model,
                              workers=settings.score_workers, user_id=user_id)
        except Exception:  # noqa: BLE001 - recorded on the rows it reached; never take the API down
            pass
        finally:
            conn.close()
            _lock.release()

    threading.Thread(target=work, name=f"follow-{user_id}", daemon=True).start()
    return True
