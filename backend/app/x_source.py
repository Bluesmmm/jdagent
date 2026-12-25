"""X: hiring posts written by people at the hiring company (team members, their recruiters, the company's account).

Twice a day, each account's own recent-search queries (English and Chinese, from its directions and keywords; the same
query is run once), fetching only posts newer than last time. The model reads each post and keeps the real openings,
naming the company, role, city and where to apply. They become jobs from source "x" (the 「X 直招」 switch on the 数据源
page), scored like any other job and shown with a link to the post. The same run reads the X 博主 people follow
(bloggers.py).
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading

import httpx

from .agent import words_cn, words_en
from .collectors import Posting
from .config import Settings
from .db import everyone_regions, now_iso
from .importer import find_company
from .llm import GLMClient, LLMError, LLMFormatError
from .normalize import regions_wanted
from .pipeline import finish_run, start_run, store_postings
from .places import PLACES, place

SEARCH_URL = "https://api.x.com/2/tweets/search/recent"
MAX_PER_QUERY = 100
MAX_QUERY = 512  # characters
BATCH = 12
HIRING_EN = ('("we\'re hiring" OR "we are hiring" OR "is hiring" OR "join our team" OR "join us" OR "open roles" '
             'OR "open role" OR "now hiring" OR "come work with")')
HIRING_CN = "(招聘 OR 招人 OR 内推 OR 急招 OR 在招 OR 招募 OR 加入我们)"

CLASSIFY_PROMPT = """你在帮一个找工作的人从 X 上挑招聘信息。下面每条是一条帖子，带作者的名字、账号、简介和帖子里的链接。
判断每条是不是「某家公司有具体的职位在招人」，而且是公司内部的人发的：团队成员、招聘专员，或者公司官方账号。
这些都不算：招聘网站或职位汇总账号发的、猎头和中介、课程和广告、找工作的人发的、只说"我们在扩张"却没有职位的。
只输出 JSON：{"posts": [{"i": 序号, "job": true 或 false, "company": "公司名", "title": "职位名，没写具体职位就写团队加方向，比如 后训练研究员", "city": "工作地点，看不出就留空", "author": "team、recruiter 或 company", "apply_url": "帖子里投递或职位详情的链接，没有就留空"}]}
每条帖子都要有一项；job 为 false 时其他字段可以留空。"""


class XError(Exception):
    pass


def queries(settings: dict, keywords=(), *, include_en: bool = True, include_cn: bool = True,
            extra_queries=()) -> list[dict]:
    """One account's English and Chinese searches: hiring words plus its strongest directions and its own keywords; no
    reposts or replies. A query is labelled by its words, so the same search for two people is one search."""
    found: list[str] = []
    if include_en and words_en(settings, keywords):
        found.append(f"{HIRING_EN} ({' OR '.join(words_en(settings, keywords))}) -is:retweet -is:reply")
    if include_cn and words_cn(settings, keywords):
        found.append(f"{HIRING_CN} ({' OR '.join(words_cn(settings, keywords))}) -is:retweet -is:reply")
    if include_en:
        found += filter(None, [where_they_want(settings, keywords)])
    for raw in extra_queries or ():
        q = str(raw or "").strip()[:MAX_QUERY]
        if q:
            found.append(q)
    return [{"label": "q:" + hashlib.sha1(q.encode()).hexdigest()[:12], "query": q} for q in found]


def where_they_want(settings: dict, keywords=()) -> str | None:
    """A third search, for the places the account wants. Most hiring posts are from the US, and of the 29 openings the
    other two found by 2026-12-23 none was in a wanted place. With the place named, looser words will do: the ones that
    say what the job is about ("LLM Algorithm Engineer" → LLM, algorithm)."""
    from .discovery import telling_words

    words = telling_words([w.strip('"') for w in words_en(settings, keywords)] + [k for k in keywords if k.isascii()])[:8]
    names: list[str] = []
    for label in (k for k, on in (settings.get("cities") or {}).items() if on and place(k)):
        p = place(label)
        cities = [c for c in PLACES.values() if p.is_country and c.country == p.label and not c.is_country][:2]
        names += [re.sub(r" SAR$", "", c.en) for c in (p, *cities)]
    if not words or not names:
        return None
    quoted = lambda items: " OR ".join(f'"{x}"' if re.search(r"[^\w]", x) else x for x in items)  # noqa: E731
    names = list(dict.fromkeys(names))
    while names:  # as many places as X's query length allows
        query = f"{HIRING_EN} ({quoted(words)}) ({quoted(names)}) -is:retweet -is:reply"
        if len(query) <= MAX_QUERY:
            return query
        names.pop()
    return None


def everyones_queries(conn: sqlite3.Connection, *, x_cfg: dict | None = None) -> list[dict]:
    """The searches of every account whose jobs are scored, each distinct search once."""
    from .pipeline import scoring_users
    from .source_config import effective_x_config
    from .userprefs import get_profile, user_settings

    cfg = x_cfg or effective_x_config(conn)
    out: dict[str, dict] = {}
    for uid in scoring_users(conn):
        for q in queries(user_settings(conn, uid), get_profile(conn, uid)["keywords"],
                         include_en=cfg["includeHiringEn"], include_cn=cfg["includeHiringCn"]):
            out.setdefault(q["label"], q)
    for raw in cfg.get("extraQueries") or ():
        q = str(raw or "").strip()[:MAX_QUERY]
        if q:
            lbl = "q:" + hashlib.sha1(q.encode()).hexdigest()[:12]
            out.setdefault(lbl, {"label": lbl, "query": q})
    return list(out.values())


def search(http: httpx.Client, bearer: str, query: str, since_id: str | None = None,
           user_fields: str = "name,username,description,verified",
           max_results: int = MAX_PER_QUERY) -> tuple[list[dict], dict, str | None]:
    params = {"query": query, "max_results": max(10, min(100, int(max_results))), "expansions": "author_id",
              "tweet.fields": "created_at,author_id,entities,lang,note_tweet", "user.fields": user_fields}
    if since_id:
        params["since_id"] = since_id
    resp = http.get(SEARCH_URL, params=params, headers={"Authorization": f"Bearer {bearer}"}, timeout=30)
    if resp.status_code == 429:
        raise XError("X 请求次数已达上限，请稍后重试")
    if resp.status_code != 200:
        raise XError(f"X 返回 {resp.status_code}：{resp.text[:200]}")
    body = resp.json()
    users = {u["id"]: u for u in (body.get("includes") or {}).get("users", [])}
    return body.get("data") or [], users, (body.get("meta") or {}).get("newest_id")


def post_text(post: dict) -> str:
    return ((post.get("note_tweet") or {}).get("text") or post.get("text") or "").strip()


def post_links(post: dict) -> list[str]:
    links = []
    for u in ((post.get("entities") or {}).get("urls") or []):
        link = u.get("unwound_url") or u.get("expanded_url") or ""
        if link.startswith("http") and not re.match(r"https?://(x|twitter)\.com/", link):
            links.append(link)
    return list(dict.fromkeys(links))


def _sensitive(exc: LLMError) -> bool:
    """GLM refuses input it finds sensitive (code 1301). X has posts on every topic, so this happens."""
    return "1301" in str(exc)


def _classify_batch(llm: GLMClient, model: str, batch: list[dict], users: dict) -> list[tuple[dict, dict]]:
    lines = []
    for i, post in enumerate(batch, 1):
        author = users.get(post.get("author_id"), {})
        lines.append(f"{i}. 作者：{author.get('name', '')}（@{author.get('username', '')}），简介：{(author.get('description') or '')[:160]}\n"
                     f"帖子：{post_text(post)[:1200]}\n链接：{'、'.join(post_links(post)[:3]) or '无'}")
    messages = [{"role": "system", "content": CLASSIFY_PROMPT}, {"role": "user", "content": "\n\n".join(lines)}]
    try:
        out = llm.chat_json(purpose="x-classify", model=model, messages=messages)
    except LLMFormatError:
        return []  # a batch the model garbled is skipped, not guessed
    except LLMError as exc:
        if not _sensitive(exc):
            raise
        if len(batch) == 1:
            return []  # this post is the one GLM won't read
        half = len(batch) // 2  # find the post it refuses by splitting the batch
        return _classify_batch(llm, model, batch[:half], users) + _classify_batch(llm, model, batch[half:], users)
    found = []
    for item in out.get("posts") or []:
        try:
            post = batch[int(item.get("i")) - 1]
        except (TypeError, ValueError, IndexError):
            continue
        company = str(item.get("company") or "").strip()
        title = str(item.get("title") or "").strip()
        if item.get("job") is not True or not company or not title:
            continue
        apply_url = str(item.get("apply_url") or "").strip()
        found.append((post, {
            "company": company[:200], "title": title[:300], "city": str(item.get("city") or "").strip()[:60],
            "author": item.get("author") if item.get("author") in ("team", "recruiter", "company") else "team",
            "apply_url": apply_url if apply_url in post_links(post) else "",  # only a link the post really has
        }))
    return found


def classify(llm: GLMClient, model: str, posts: list[dict], users: dict) -> list[tuple[dict, dict]]:
    """The posts that are real openings posted from inside the company, with what the model read from them."""
    found = []
    for start in range(0, len(posts), BATCH):
        found += _classify_batch(llm, model, posts[start:start + BATCH], users)
    return found


def _since(conn: sqlite3.Connection, label: str) -> str | None:
    row = conn.execute("SELECT newest_id FROM x_state WHERE label = ?", (label,)).fetchone()
    return row["newest_id"] if row else None


def _remember(conn: sqlite3.Connection, label: str, newest_id: str) -> None:
    conn.execute("""INSERT INTO x_state (label, newest_id, updated_at) VALUES (?, ?, ?)
                    ON CONFLICT(label) DO UPDATE SET newest_id = excluded.newest_id, updated_at = excluded.updated_at""",
                 (label, newest_id, now_iso()))
    conn.commit()


def run_x(conn: sqlite3.Connection, settings: Settings, prefs: dict, http: httpx.Client, llm: GLMClient) -> dict:
    """One look at X: everyone's searches, then the bloggers people follow. Jobs it finds are stored; scoring happens
    with everything else. `prefs` gives the board's switches."""
    from .source_config import effective_x_token

    token = effective_x_token(conn, settings)
    if not token:
        return {"skipped": "没有配置 X 的密钥"}
    if prefs["sources"].get("X 直招") is not True:
        return {"skipped": "X 直招没有打开"}
    run_id = start_run(conn, "x")
    with regions_wanted(everyone_regions(conn)):  # a post naming several cities is put where someone wants to work
        return _run_x(conn, settings, http, llm, run_id, token=token)


def _run_x(conn: sqlite3.Connection, settings: Settings, http: httpx.Client, llm: GLMClient, run_id: int,
           *, token: str | None = None) -> dict:
    from .agent import get_state
    from .source_config import effective_x_config, effective_x_token, mark_ran

    bearer = token or effective_x_token(conn, settings) or ""
    x_cfg = effective_x_config(conn, settings)
    summary = {"fetched": 0, "jobs": 0, "new": 0, "existing": 0}
    stopped = lambda: bool(get_state(conn, "x")["stop"])  # noqa: E731
    try:
        posts: dict[str, dict] = {}
        users: dict[str, dict] = {}
        newest: dict[str, str] = {}
        for q in everyones_queries(conn, x_cfg=x_cfg):
            if stopped():
                summary["stopped"] = True
                finish_run(conn, run_id, True, summary)
                return summary
            data, found_users, newest_id = search(http, bearer, q["query"], _since(conn, q["label"]),
                                                  max_results=x_cfg["maxPerQuery"])
            for post in data:
                posts.setdefault(post["id"], post)
            users.update(found_users)
            if newest_id:
                newest[q["label"]] = newest_id
        if stopped():
            summary["stopped"] = True
            finish_run(conn, run_id, True, summary)
            return summary
        summary["fetched"] = len(posts)
        known = {r["external_id"] for r in conn.execute("SELECT external_id FROM jobs WHERE source = 'x'")}
        known |= {r["external_id"] for r in conn.execute("SELECT external_id FROM expired_jobs WHERE source = 'x'")}
        fresh = [p for p in posts.values() if p["id"] not in known]
        found = classify(llm, settings.score_model, fresh, users)
        summary["jobs"] = len(found)
        for post, fields in found:
            author = users.get(post.get("author_id"), {})
            post_url = f"https://x.com/{author.get('username') or 'i'}/status/{post['id']}"
            company = find_company(conn, fields["company"])
            description = f"{post_text(post)}\n\n— {author.get('name', '')}（@{author.get('username', '')}）：{author.get('description') or ''}"
            counts, _ = store_postings(conn, company, [Posting(
                source="x", external_id=post["id"], title=fields["title"], url=fields["apply_url"] or post_url,
                location_raw=fields["city"], description=description, posted_at=post.get("created_at"))])
            conn.execute("UPDATE jobs SET direct_url = ?, direct_kind = ? WHERE source = 'x' AND external_id = ?",
                         (post_url, "招聘专员" if fields["author"] == "recruiter" else "团队直招", post["id"]))
            conn.commit()
            summary["new"] += counts["new"]
            summary["existing"] += counts["updated"] + counts["unchanged"] + counts["duplicate"]
        if stopped():
            summary["stopped"] = True
            finish_run(conn, run_id, True, summary)
            return summary
        for label, newest_id in newest.items():  # only after everything was stored, so a failed day is fetched again
            _remember(conn, label, newest_id)
        from .bloggers import read as read_bloggers
        from .x_enrich import enrich_x_jobs

        summary["bloggers"] = read_bloggers(conn, settings, http, llm)
        summary["new"] += summary["bloggers"].get("new", 0)
        if not stopped():
            enriched = enrich_x_jobs(conn, http)
            summary["enriched"] = enriched["updated"]
            summary["enrich"] = {k: v for k, v in enriched.items() if k != "updated_ids"}
        mark_ran(conn, "x")
        finish_run(conn, run_id, True, summary)
    except (XError, httpx.HTTPError, LLMError, ValueError) as exc:
        summary["error"] = str(exc)[:300]
        finish_run(conn, run_id, False, summary)
    return summary


def start_x_in_background(settings: Settings) -> None:
    """现在搜一次: search, store, then score what came in, in a thread of the API process."""
    from . import db
    from .agent import get_state, set_state
    from .pipeline import score_pending, scoring_users
    from .userprefs import user_settings

    def work() -> None:
        conn = db.connect(settings.db_path)
        try:
            prefs = user_settings(conn)
            with httpx.Client(timeout=settings.http_timeout, follow_redirects=True) as http:
                llm = GLMClient(settings, conn)
                summary = run_x(conn, settings, prefs, http, llm)
                if summary.get("stopped") or get_state(conn, "x")["stop"]:
                    return
                set_state(conn, "x", phase="评分中")
                for uid in scoring_users(conn):
                    score_pending(conn, llm, user_settings(conn, uid), settings.score_model,
                                  workers=settings.score_workers, user_id=uid)
        except Exception:  # noqa: BLE001 - the run is recorded by run_x; never take the API down
            pass
        finally:
            set_state(conn, "x", running=0, stop=0, phase=None)
            conn.close()

    threading.Thread(target=work, name="x-run", daemon=True).start()
