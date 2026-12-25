"""Jobs gathered outside the collectors: BOSS直聘 / 脉脉 pages read by the browser agent on your Mac,
or a JD you paste into 添加.

Each item: {"source": "boss" | "maimai" | "linkedin" | "manual", "url": "...", "text": "<page text>",
            optional "company", "title", "city", "salary"}
When company or title is missing, glm-5.3-flash reads them from the page text. The job is then stored,
de-duplicated and scored like any other. Manual jobs are never folded away by preferences; the others are.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .collectors import Posting
from .llm import GLMClient, LLMError, LLMFormatError
from .db import OWNER_ID
from .normalize import regions_wanted
from .pipeline import score_pending, store_postings, upsert_company

SOURCES = {"boss", "maimai", "linkedin", "xhs", "1p3a", "manual"}
MAX_TEXT = 15000
EXTRACT_PROMPT = """你从招聘网站的页面文字里认出一个岗位。页面里可能混着导航、推荐的其他岗位和广告，只认页面主体的那个岗位。
只输出 JSON：{"company": "公司名称", "title": "岗位名称", "city": "工作城市，例如 北京、新加坡、东京，看不出就留空", "salary": "页面上的薪资原文，没有就留空", "jd_start": "岗位描述（职责、要求）开头的前 15 个字，从原文一字不差地复制", "jd_end": "岗位描述结尾的最后 15 个字，从原文一字不差地复制"}"""


_SAME_PUNCT = {":": "[:：]", "：": "[:：]", ",": "[,，]", "，": "[,，]", ";": "[;；]", "；": "[;；]", "(": "[(（]",
               "（": "[(（]", ")": "[)）]", "）": "[)）]", ".": "[.。]", "。": "[.。]", "!": "[!！]", "！": "[!！]"}


def _locate(text: str, marker: str, start: int = 0, *, head: bool) -> re.Match | None:
    """Find a snippet the model copied from the page, ignoring whitespace and full/half-width punctuation.
    Falls back to the first (head) or last 8 characters of the snippet."""
    chars = [ch for ch in marker if not ch.isspace()]
    for part in (chars, chars[:8] if head else chars[-8:]):
        if len(part) < 4:
            continue
        m = re.compile(r"\s*".join(_SAME_PUNCT.get(ch, re.escape(ch)) for ch in part)).search(text, start)
        if m:
            return m
    return None


def _jd_slice(text: str, start: str, end: str) -> str:
    """The job description cut out of the whole page by the snippets the model copied; the whole page if they don't match."""
    a = _locate(text, start, head=True) if start else None
    b = _locate(text, end, a.start() if a else 0, head=False) if (a and end) else None
    if a and b and b.end() - a.start() >= 50:
        return text[a.start():b.end()]
    return text


def extract_fields(llm: GLMClient, model: str, url: str | None, text: str) -> dict:
    """Company, title, city, salary and the job description from a whole pasted page. The model only names where the
    description starts and ends, so long pages never hit the output limit."""
    text = text[:MAX_TEXT]
    messages = [
        {"role": "system", "content": EXTRACT_PROMPT},
        {"role": "user", "content": f"链接：{url or '无'}\n\n页面文字：\n{text}"},
    ]
    try:
        out = llm.chat_json(purpose="extract", model=model, messages=messages)
    except LLMFormatError:
        out = llm.chat_json(purpose="extract-retry", model=model,
                            messages=messages + [{"role": "user", "content": "上一次不是合法的 JSON。请只输出 JSON。"}])
    company = str(out.get("company") or "").strip()
    title = str(out.get("title") or "").strip()
    if not company or not title:
        raise ValueError("未能从页面内容中识别公司与岗位")
    return {
        "company": company[:200],
        "title": title[:300],
        "city": str(out.get("city") or "").strip()[:60],
        "salary": str(out.get("salary") or "").strip()[:120],
        "description": _jd_slice(text, str(out.get("jd_start") or "").strip(), str(out.get("jd_end") or "").strip()),
    }


# The site's own job id, wherever it sits in the link.
_URL_IDS = [
    r"zhipin\.com/job_detail/([\w~-]+)",
    r"maimai\.cn/n/job/(?:geo|detail)/([\w-]+)",
    r"linkedin\.com/jobs/view/(?:[\w%-]*?-)?(\d{6,})",
    r"xiaohongshu\.com/(?:explore|discovery/item|search_result)/([\da-f]+)",
    r"1point3acres\.com/bbs/thread-(\d+)-\d+-\d+\.html",
    r"[?&]currentJobId=(\d+)",
    r"[?&](?:jid|ejid|job_id|jobId|positionId)=([\w-]+)",
]
_TRACKING = re.compile(r"^(utm_\w+|lid|securityId|ka|sessionId|trackingId|refId|from|src|spm|share\w*)$", re.I)


def external_id(source: str, url: str | None, company: str, title: str) -> str:
    """Stable id per posting: the site's job id when the link has one, else the link without tracking parameters,
    else company + title."""
    key = None
    if url:
        for pattern in _URL_IDS:
            m = re.search(pattern, url)
            if m:
                key = m.group(1)
                break
        else:
            parts = urlsplit(url.strip())
            query = sorted((k, v) for k, v in parse_qsl(parts.query) if not _TRACKING.match(k))
            key = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), urlencode(query), ""))
    return hashlib.sha1(f"{source}|{key or company + '|' + title}".encode()).hexdigest()[:20]


def _names_match(tracked: str, seen: str) -> bool:
    """"智谱" matches "北京智谱华章科技有限公司" either way round; short Latin names must match whole."""
    a, b = tracked.strip().lower(), seen.strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    shorter = min(a, b, key=len)
    long_enough = len(shorter) >= 4 or (len(shorter) >= 2 and re.match(r"[\u4e00-\u9fff]", shorter))
    return bool(long_enough) and (a in b or b in a)


def find_company(conn: sqlite3.Connection, name: str) -> dict:
    """Match a site's company name to one you track, else add it as newly found."""
    rows = conn.execute("SELECT * FROM companies ORDER BY active DESC, id").fetchall()
    low = name.strip().lower()
    for r in rows:
        if r["name"].lower() == low or (r["short_name"] or "").lower() == low:
            return dict(r)
    for r in rows:
        if any(_names_match(candidate or "", name) for candidate in (r["name"], r["short_name"])):
            return dict(r)
    cid = upsert_company(conn, {"name": name.strip(), "origin": "discovered", "ats": "manual"})
    return dict(conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone())


def _read(llm: GLMClient, model: str, item: dict) -> dict:
    """One item ready to store: what it says about itself, plus what the model read from the page. No database access,
    so items can be read in parallel."""
    source = str(item.get("source") or "manual").strip().lower()
    out = {
        "source": source if source in SOURCES else "manual",
        "url": str(item.get("url") or "").strip() or None,
        "fields": {k: str(item.get(k) or "").strip() for k in ("company", "title", "city", "salary")},
        "description": str(item.get("text") or "").strip(),
        "error": None,
    }
    fields = out["fields"]
    try:
        if not (fields["company"] and fields["title"]):
            if not out["description"]:
                raise ValueError("缺少公司、岗位及页面内容")
            found = extract_fields(llm, model, out["url"], out["description"])
            out["fields"] = {k: fields[k] or found[k] for k in ("company", "title", "city", "salary")}
            out["description"] = found["description"]
        out["posted_at"] = str(item.get("posted_at") or "").strip() or None
    except (LLMError, ValueError) as exc:
        out["error"] = str(exc)[:200]
    return out


def import_items(conn: sqlite3.Connection, llm: GLMClient, items: list[dict], *, model: str, settings: dict | None = None,
                 workers: int = 1, user_ids: list[int] | None = None, owner_id: int | None = None) -> dict:
    """Store the items as jobs, then score them for each account in `user_ids` (with their own preferences), or for
    the first account with `settings`. With `owner_id`, new jobs are that account's alone (found through its login)."""
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        ready = list(pool.map(lambda item: _read(llm, model, item), items))
    from .db import everyone_regions
    from .userprefs import user_settings

    new, existing, expired, failed, job_ids = 0, 0, 0, [], []
    wanted = everyone_regions(conn) if owner_id is None else {
        label for label, on in (user_settings(conn, owner_id).get("cities") or {}).items() if on}
    for r in ready:  # every database write stays on this thread
        if r["error"]:
            failed.append({"url": r["url"], "error": r["error"]})
            continue
        fields = r["fields"]
        company = find_company(conn, fields["company"])
        posting = Posting(
            source=r["source"],
            external_id=external_id(r["source"], r["url"], fields["company"], fields["title"])
            + (f"@{owner_id}" if owner_id is not None else ""),
            title=fields["title"],
            url=r["url"],
            location_raw=fields["city"],
            description=r["description"][:MAX_TEXT],
            salary_raw=fields["salary"] or None,
            posted_at=r["posted_at"],
        )
        with regions_wanted(wanted):  # a job in several places is put where someone wants it
            counts, seen = store_postings(conn, company, [posting], owner_id=owner_id)
        new += counts["new"]
        existing += counts["updated"] + counts["unchanged"] + counts["duplicate"]
        expired += counts["old"]
        job_ids += sorted(seen)
    targets = ([(uid, user_settings(conn, uid)) for uid in user_ids] if user_ids is not None
               else [(OWNER_ID, settings or user_settings(conn, OWNER_ID))])
    scores: dict = {}
    for uid, prefs in targets:
        if not job_ids:
            break
        try:
            scores[uid] = score_pending(conn, llm, prefs, model, job_ids=job_ids, workers=workers, user_id=uid)
        except RuntimeError:  # an account without a resume yet
            continue
    first = next(iter(scores.values()), None)
    return {"received": len(items), "new": new, "existing": existing, "expired": expired, "failed": failed,
            "job_ids": job_ids, "score": first, "scores": scores}
