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
BATCH = 10
MEMBER_DAILY_BATCHES = 6
ADMIN_DAILY_BATCHES = 30
LOOK_TIMEOUT_SECONDS = 300  # expire a stuck background look so the page stops showing a skeleton forever
JOB_WORDS_EN = '(jobs OR hiring OR openings OR "job alert" OR roles OR vacancy OR vacancies)'
JOB_WORDS_CN = "(岗位 OR 招聘 OR 内推 OR 职位 OR 机会 OR 急招)"
_HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")

READ_PROMPT = """你在帮一个找工作的人读他关注的 X 博主的帖子，把里面推荐或分享的具体岗位拿出来。下面每条是一条帖子，带帖子里的链接。
一条帖子可能推荐好几个岗位，也可能一个都没有。只要「某家公司的一个具体职位」（公司 + 职位），博主不必是这家公司的人。
这些不算：泛泛谈行业和求职、课程和广告、找工作的人发的、只说某公司在扩张却没有具体职位的。
只输出 JSON：{"posts": [{"i": 序号, "jobs": [{"company": "公司名", "title": "职位名", "city": "工作地点，看不出就留空", "apply_url": "帖子里这个职位的链接，没有就留空"}]}]}
每条帖子都要有一项；没有岗位时 jobs 是空列表。"""

PICK_PROMPT = """你在帮一个找工作的人找值得关注的 X 博主：经常在 X 上分享、推荐他这个领域岗位和招聘信息的人或账号。
这个人：{about}
下面是最近发过相关帖子的账号，每个带简介、粉丝数和最近的几条帖子。挑出值得推荐给他的，最多 {n} 个，最值得的在前。
这些不要：公司官方账号和公司自己的招聘专员（他们只发自己公司的岗位，另有渠道）、找工作的人、卖课和广告、只偶尔提到一次的、和他的领域无关的。
只输出 JSON：{{"pick": [{{"username": "账号，不带 @", "why": "20 字以内，书面语：推荐关注的理由"}}]}}；一个都不值得就输出 {{"pick": []}}。"""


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
    cur = conn.execute("""INSERT OR IGNORE INTO user_bloggers (user_id, username, x_user_id, name, description, created_at)
                          VALUES (?, ?, ?, ?, ?, ?)""",
                       (user_id, info["username"].lower(), info["id"], info.get("name") or "",
                        (info.get("description") or "")[:300], now_iso()))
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
             "jobs": r["jobs"] or 0} for r in rows]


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
                               ORDER BY id LIMIT 12""", (user_id,)).fetchall()
    else:
        rows = conn.execute("""SELECT * FROM blogger_suggestions WHERE user_id = ? AND status = 'new'
                               AND COALESCE(batch, 0) = ? ORDER BY id LIMIT 12""", (user_id, batch)).fetchall()
    return [{"id": r["id"], "username": r["username"], "name": r["name"] or "", "description": r["description"] or "",
             "followers": r["followers"], "why": r["why"] or "", "sampleUrl": r["sample_url"] or ""} for r in rows]


def overview(conn: sqlite3.Connection, user_id: int, x_ready: bool | None = None) -> dict:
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
    return out


def batches_today(conn: sqlite3.Connection, user_id: int) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM blogger_batches WHERE user_id = ? AND created_at >= ?",
                        (user_id, now_iso()[:10])).fetchone()["n"]


def may_look(conn: sqlite3.Connection, user: dict) -> bool:
    """Whether the account may have another blogger batch looked for today."""
    return batches_today(conn, user["id"]) < (ADMIN_DAILY_BATCHES if user["role"] == "admin" else MEMBER_DAILY_BATCHES)


def keep_some(conn: sqlite3.Connection, settings: Settings, user: dict) -> None:
    """After a decision: when none is left to look at, the next batch is looked for without being asked."""
    if not waiting(conn, user["id"]) and settings.x_bearer_token and may_look(conn, user):
        start(settings, user["id"])


def decide(conn: sqlite3.Connection, user_id: int, sid: int, accept: bool) -> dict | None:
    """关注 or 不感兴趣 on a suggestion of this account's; None when there is no such suggestion."""
    row = conn.execute("SELECT * FROM blogger_suggestions WHERE id = ? AND user_id = ?", (sid, user_id)).fetchone()
    if not row:
        return None
    if row["status"] == "new":
        if accept:
            follow(conn, user_id, {"id": row["x_user_id"], "username": row["username"], "name": row["name"],
                                   "description": row["description"]})
        else:
            conn.execute("UPDATE blogger_suggestions SET status = 'dismissed', decided_at = ? WHERE id = ?",
                         (now_iso(), sid))
            conn.commit()
    return {"status": "followed" if accept else "dismissed"}


# ---------- suggesting bloggers ----------
def search_queries(settings: dict, keywords) -> list[str]:
    """Searches for posts that share openings in this account's field, in English and in Chinese."""
    from .agent import words_cn, words_en

    out = []
    en, cn = words_en(settings, keywords), words_cn(settings, keywords)
    if en:
        out.append(f"({' OR '.join(en)}) {JOB_WORDS_EN} -is:retweet -is:reply")
    if cn:
        out.append(f"({' OR '.join(cn)}) {JOB_WORDS_CN} -is:retweet -is:reply")
    return out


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


def pick(llm: GLMClient, model: str, about: str, found: list[dict], n: int = SUGGEST_AT_MOST) -> list[tuple[dict, str]]:
    """The model's choice among the candidates: (candidate, why), best first. Only accounts it was shown."""
    if not found:
        return []
    lines = []
    for i, c in enumerate(found, 1):
        posts = "\n".join(f"  - {t}" for t in c["posts"])
        lines.append(f"{i}. @{c['username']}（{c['name']}，粉丝 {c['followers'] if c['followers'] is not None else '未知'}）"
                     f"简介：{c['description'] or '无'}\n{posts}")
    try:
        out = llm.chat_json(purpose="x-bloggers", model=model, messages=[
            {"role": "system", "content": PICK_PROMPT.format(about=about or "（没有写）", n=n)},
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
    """New blogger suggestions for one account, from its own field. Accounts it follows or turned down are skipped."""
    from .userprefs import get_profile, user_settings
    from .x_source import search

    if not settings.x_bearer_token:
        return {"skipped": "X 尚未接入，暂无法推荐博主", "saved": 0}
    cur = conn.execute("INSERT INTO blogger_batches (user_id, created_at) VALUES (?, ?)", (user_id, now_iso()))
    batch_id = cur.lastrowid
    conn.commit()
    try:
        prefs, profile = user_settings(conn, user_id), get_profile(conn, user_id)
        queries = search_queries(prefs, profile["keywords"])
        if not queries:
            return {"posts": 0, "suggested": [], "saved": 0, "batch": batch_id, "no_queries": True}
        skip = {r["username"] for r in conn.execute("SELECT username FROM user_bloggers WHERE user_id = ?", (user_id,))}
        skip |= {r["username"] for r in conn.execute("SELECT username FROM blogger_suggestions WHERE user_id = ?", (user_id,))}
        posts: list[dict] = []
        users: dict[str, dict] = {}
        step(user_id, "正在检索 X 帖子")
        for query in queries:
            data, found_users, _ = search(http, settings.x_bearer_token, query, None,
                                          user_fields="name,username,description,public_metrics")
            posts += data
            users.update(found_users)
        about = profile["summary"] or "、".join(list(prefs.get("directions") or {})[:5])
        step(user_id, "正在筛选合适博主")
        chosen = pick(llm, settings.score_model, about, candidates(posts, users, skip))
        saved = 0
        for c, why in chosen:
            ins = conn.execute("""INSERT OR IGNORE INTO blogger_suggestions (user_id, username, x_user_id, name, description,
                                      followers, why, sample_url, batch, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                               (user_id, c["username"], c["id"], c["name"], c["description"], c["followers"], why, c["sample_url"],
                                batch_id, now_iso()))
            if ins.rowcount > 0:
                saved += 1
        conn.commit()
        return {"posts": len(posts), "suggested": [c["username"] for c, _ in chosen], "saved": saved, "batch": batch_id}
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
    if not settings.x_bearer_token:
        return {"skipped": "没有配置 X 的密钥"}
    summary = {"bloggers": 0, "posts": 0, "jobs": 0, "new": 0}
    rows = conn.execute("""SELECT DISTINCT b.x_user_id, b.username, b.name FROM user_bloggers b
                           JOIN users u ON u.id = b.user_id AND u.status = 'active'""").fetchall()
    for row in rows:
        try:
            _read_one(conn, settings, http, llm, row, summary)
        except BloggerError as exc:  # X's limit for now: the rest wait for the next look
            summary["error"] = str(exc)[:200]
            break
        except (httpx.HTTPError, ValueError) as exc:  # this blogger now; the others still
            summary["error"] = f"@{row['username']}：{exc}"[:200]
    return summary


def _read_one(conn: sqlite3.Connection, settings: Settings, http: httpx.Client, llm: GLMClient, row, summary: dict) -> None:
    """One blogger's new posts: the first time only the latest few."""
    from .importer import find_company
    from .pipeline import BLOGGER_KIND, store_postings
    from .x_source import _remember, _since, post_text

    label = f"blogger:{row['x_user_id']}"
    params = {"max_results": 100, "exclude": "retweets,replies",
              "tweet.fields": "created_at,author_id,entities,lang,note_tweet"}
    since = _since(conn, label)
    if since:
        params["since_id"] = since
    else:
        params["max_results"] = 20  # first look: the latest few, not the whole history
    body = _get(http, settings.x_bearer_token, TWEETS_URL.format(row["x_user_id"]), params)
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
_two_at_a_time = threading.BoundedSemaphore(2)


def _expire_stale(user_id: int) -> None:
    """Clear a look that ran past LOOK_TIMEOUT_SECONDS so overview() never spins indefinitely."""
    with _lock:
        started = _started.get(user_id)
        if user_id in _looking and started is not None and time.monotonic() - started >= LOOK_TIMEOUT_SECONDS:
            _looking.pop(user_id, None)
            _started.pop(user_id, None)
            _runs.pop(user_id, None)
            _threads.pop(user_id, None)
            _notes[user_id] = "获取超时，暂未获取到推荐结果，请稍后重试"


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
                    finally:
                        conn.close()
                finally:
                    with _lock:
                        _running -= 1
            with _lock:
                if _runs.get(user_id) is token:
                    if out.get("no_queries"):
                        _notes[user_id] = "请先在设置中选择求职方向或完善求职画像"
                    elif out.get("skipped"):
                        _notes[user_id] = out["skipped"]
                    elif not out.get("saved"):
                        _notes[user_id] = "暂未找到合适的 X 博主，请稍后重试"
        except BloggerError as exc:
            with _lock:
                if _runs.get(user_id) is token:
                    _notes[user_id] = str(exc)[:100]
        except Exception:  # noqa: BLE001 - say so on the page; never take the site down
            with _lock:
                if _runs.get(user_id) is token:
                    _notes[user_id] = "获取失败，请稍后重试"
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


def start_suggesting_in_background(settings: Settings, user_id: int) -> None:
    """Right after the interview: the first blogger suggestions for this account, using the shared batch runner."""
    if settings.x_bearer_token:
        start(settings, user_id)
