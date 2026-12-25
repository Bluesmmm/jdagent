"""Pay to compare with, for a job that doesn't say its own (research.py): other postings that do.

- the board's own jobs, and the postings seen in the lists of 脉脉, BOSS直聘 and LinkedIn during people's looks (pay_refs,
  kept 60 days, without a trace of whose login saw them);
- MyCareersFuture, Singapore's public job board, where employers have to state their pay.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx

from .db import now_iso
from .discovery import telling_words
from .importer import external_id
from .places import locate
from .prefs import pay_cny_year

PAY_REFS_DAYS = 60


def _line(value, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def year_of(pay: str | None) -> list[int | None] | None:
    """A salary as 万元人民币 a year, [low, high]; no high for "60K以上·16薪"."""
    known = pay_cny_year(pay)
    if known:
        return list(known)
    open_ended = re.search(r"(\d+(?:\.\d+)?)\s*[kK]\s*以上(?:\s*[·•]\s*(\d{2})\s*薪)?", pay or "")
    return [round(float(open_ended[1]) * int(open_ended[2] or 12) / 10), None] if open_ended else None


def _grams(text: str) -> set[str]:
    """What a title is about, to compare titles: its telling words, and pairs of Chinese characters."""
    han = re.findall(r"[一-鿿]{2,}", text or "")
    return {w for w in telling_words([re.sub(r"[^a-z0-9+#]+", " ", (text or "").lower())]) if w.isascii()} | {
        h[i:i + 2] for h in han for i in range(len(h) - 1)}


SOURCES = {"boss": "BOSS直聘", "maimai": "脉脉", "linkedin": "领英", "xhs": "小红书", "1p3a": "一亩三分地", "x": "X"}
# Agencies post other companies' jobs: their name says nothing about whose job it is.
AGENCY = re.compile(r"人力|人才(?:顾问|服务|科技|咨询|招聘)|猎头|猎聘|猎诚|高管招聘|管理(?:咨询|顾问)|科锐|翰德|外包|\b(?:recruit\w*|personnel|staffing|talent|"
                    r"headhunt\w*|executive search|manpower|employment|consultants?)\b|consultants", re.I)
AGENCY_SAID = "猎头代招"


def comparable(conn: sqlite3.Connection, job, words: list[str], limit: int = 50) -> list[dict]:
    """Jobs in the same country that say what they pay, the ones that sound most alike first: jobs on the board, and
    the ones seen in the lists of 脉脉 and the like. Jobs people added by hand are their own."""
    since = (datetime.now(timezone.utc) - timedelta(days=PAY_REFS_DAYS)).replace(microsecond=0).isoformat()
    rows = [dict(r) for r in conn.execute(
        """SELECT j.title, c.name AS company, j.city, j.salary_raw AS pay, COALESCE(c.company_size, '') AS about, j.apply_url AS url, j.source
           FROM jobs j JOIN companies c ON c.id = j.company_id
           WHERE j.id != ? AND j.source != 'manual' AND COALESCE(j.salary_raw, '') != '' AND j.country IS ?""", (job["id"], job["country"]))]
    rows += [dict(r) for r in conn.execute("""SELECT title, COALESCE(company, '') AS company, city, pay, COALESCE(about, '') AS about, url, source
                                              FROM pay_refs WHERE country IS ? AND seen_at >= ?""", (job["country"], since))]
    mine, out = _grams(" ".join([job["title"], *words])), {}
    for r in rows:
        theirs = _grams(r["title"])
        r["alike"] = len(mine & theirs) / (len(theirs) ** 0.5 or 1) + 0.3 * (r["city"] == job["city"]) + 0.5 * bool(r["company"])
        if mine & theirs and year_of(r["pay"]):
            out.setdefault((r["title"], r["company"], r["pay"]), {**r, "url": bare(r["url"]), "source": SOURCES.get(r["source"], "公司官网")})
    best = sorted(out.values(), key=lambda r: -r["alike"])[:limit]
    return [{k: v for k, v in r.items() if k != "alike"} for r in best]


def line_of(r: dict) -> str:
    return "｜".join(filter(None, [r["title"], r["company"] or "公司未注明", r["city"], r["pay"], r["about"]]))


def _plain(company: str) -> str:
    """A registered name as people write it: ACME SINGAPORE PRIVATE LIMITED → Acme Singapore."""
    name = re.sub(r"[\s,.]*\b(?:PTE|PRIVATE|LTD|LIMITED|LLP|INC)\b\.?", "", company, flags=re.I).strip(" ,.()")
    return re.sub("Bytedance", "ByteDance", re.sub("Tiktok", "TikTok", name.title())) if name.isupper() else name


def bare(url: str | None) -> str:
    """A posting's address without what follows the "?": those parts can tell whose login it was found with."""
    head, _, query = (url or "").partition("?")
    keep = [p for p in query.split("&") if re.match(r"(?:e?jid|gh_jid|currentJobId|id|job_?id|jobDetailId|postId)=", p, re.I)]
    return head + ("?" + "&".join(keep) if keep else "")


def singapore(http: httpx.Client, queries: list[str]) -> list[dict]:
    """Singapore's public job board (MyCareersFuture): employers there have to say what they pay."""
    out: dict[str, dict] = {}
    for q in dict.fromkeys(q for q in queries if q):
        try:
            resp = http.post("https://api.mycareersfuture.gov.sg/v2/search?limit=15&page=0", json={"search": q}, timeout=20)
            results = resp.json().get("results") if resp.status_code == 200 else []
        except (httpx.HTTPError, ValueError, AttributeError):
            continue
        for r in results or []:
            pay, meta = r.get("salary") or {}, r.get("metadata") or {}
            url, lo, hi = meta.get("jobDetailsUrl"), pay.get("minimum"), pay.get("maximum")
            if not url or not lo or not hi or meta.get("isHideSalary"):
                continue
            years, levels = r.get("minimumYearsExperience"), [p.get("position") for p in r.get("positionLevels") or [] if p.get("position")]
            company = _line((r.get("postedCompany") or {}).get("name"), 60)
            agency = AGENCY.search(company)
            out.setdefault(url, {
                "title": _line(r.get("title"), 120), "company": "" if agency else _plain(company), "city": "新加坡",
                "pay": f"S${lo:,}–{hi:,}/月", "url": url, "source": "MyCareersFuture",
                "about": "，".join(filter(None, [f"{years} 年以上经验" if years else "", "/".join(levels), AGENCY_SAID if agency else ""]))})
        if len(out) >= 40:
            break
    return list(out.values())[:40]


def keep_pay(conn: sqlite3.Connection, source: str, cards: list[dict]) -> int:
    """Remembers the postings on a list page that say what they pay, as pay to compare with. Their text is the site's:
    title, pay, place, experience, degree, company, field, size, a line each."""
    from .agent_run import pay_in

    kept = 0
    for card in cards:
        lines = [x.strip() for x in (card.get("text") or "").split("\n") if x.strip() and x.strip() not in ("查看职位", "立即沟通")]
        pay = next((p for x in lines[:5] if (p := pay_in(x) or (x if len(x) < 40 and pay_cny_year(x) else ""))), "")
        if len(lines) < 3 or not year_of(pay):
            continue
        city = country = company = None
        rest = []
        for x in (x for x in lines[1:] if x not in ("某", "某公司")):
            here = locate(x) if len(x) <= 30 and not country else (None, None)
            if here[1]:
                city, country = here
            elif pay_in(x) or x == pay or re.fullmatch(r"[\d,.]+\s*[kK]?.*薪", x):
                continue
            elif re.search(r"经验|\d\s*年|本科|硕士|博士|大专|专科|学历|不限|\d+\s*人|人以上", x):
                rest.append(x)
            elif company is None and len(x) <= 40:
                company = x
            else:
                rest.append(x)
        if not country:
            continue
        if AGENCY.search(f"{company} {rest}"):
            company, rest = None, [*(x for x in rest if not AGENCY.search(x) and not re.search(r"\d\s*人|人以上", x)), AGENCY_SAID]
        url = bare(card["url"])
        conn.execute("""INSERT INTO pay_refs (source, external_id, title, company, about, city, country, pay, url, seen_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (source, external_id) DO UPDATE SET
                          pay = excluded.pay, seen_at = excluded.seen_at""",
                     (source, external_id(source, card["url"], "", ""), lines[0][:120], company, "，".join(rest)[:120], city, country, pay,
                      url, now_iso()))
        kept += 1
    old = (datetime.now(timezone.utc) - timedelta(days=PAY_REFS_DAYS)).replace(microsecond=0).isoformat()
    conn.execute("DELETE FROM pay_refs WHERE seen_at < ?", (old,))
    conn.commit()
    return kept
