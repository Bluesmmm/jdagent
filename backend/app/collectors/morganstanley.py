"""Morgan Stanley careers search runs on Eightfold AI ("PCSX" backend):
https://morganstanley.eightfold.ai/careers (linked from
https://www.morganstanley.com/careers/career-opportunities-search).

Search (10 hits/page, page size is fixed by the API):
  GET https://morganstanley.eightfold.ai/api/pcsx/search
      ?domain=morganstanley.com&query=&location=<region>&start=<n>
      &filter_employmenttype=full%20time
      &filter_businessarea=technology&filter_businessarea=research&filter_businessarea=sales%20and%20trading
Job detail (HTML JD):
  GET https://morganstanley.eightfold.ai/api/pcsx/position_details
      ?domain=morganstanley.com&position_id=<id>

No cookies or tokens are needed for anonymous reads. Server-side narrowing:
location per target region/country, employment type "full time" (drops intern
and part-time programs), and business areas — technology plus research, plus
"sales and trading" because that is where the Strats (quant) departments sit.
A client-side keyword pass on the title then keeps only engineering/quant/ML
roles, since "sales and trading" also contains non-technical jobs.
"""
from __future__ import annotations

import re
import time
from dataclasses import replace
from datetime import datetime, timezone

import httpx

from ..normalize import html_to_text, wanted_places
from . import Posting

SEARCH_API = "https://morganstanley.eightfold.ai/api/pcsx/search"
DETAIL_API = "https://morganstanley.eightfold.ai/api/pcsx/position_details"
SITE = "https://morganstanley.eightfold.ai"
DOMAIN = "morganstanley.com"


EMPLOYMENT_TYPE = "full time"
BUSINESS_AREAS = ["technology", "research", "sales and trading"]

# Title must match one of these to count as an engineering/quant/ML role.
TITLE_RE = re.compile(
    r"engineer|software|developer|quant|\bstrat|machine learning|deep learning"
    r"|\bai\b|\bml\b|data scien|data engineer|data analyst|platform"
    r"|infrastructure|devops|site reliability|reliability|cybersecurity"
    r"|cloud|technologist|sre\b",
    flags=re.I,
)
# Explicit student programs (plain "Analyst" is an experienced bank title, keep it).
EXCLUDE_RE = re.compile(r"\bintern\b|internship|campus|graduate program|analyst program|summer", flags=re.I)

PAGE_SIZE = 10  # fixed by the API
SLEEP = 0.3


def _iso(ts) -> str | None:
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat() if ts else None


def _location(job: dict) -> str:
    return "; ".join(loc.strip() for loc in job.get("locations") or [] if loc.strip())


def parse(payload: dict) -> list[Posting]:
    """Parse one search response page. Search hits carry no description, so
    fetch() fills it in afterwards from position_details via apply_detail()."""
    data = payload.get("data") or {}
    postings = []
    for job in data.get("positions") or []:
        url = (job.get("positionUrl") or "").strip()
        if url and not url.startswith("http"):
            url = SITE + url
        postings.append(
            Posting(
                source="morganstanley",
                external_id=str(job["id"]),
                title=(job.get("name") or "").strip(),
                url=url or None,
                location_raw=_location(job),
                description="",
                posted_at=_iso(job.get("postedTs") or job.get("creationTs")),
                remote=(job.get("workLocationOption") or "").lower() == "remote",
            )
        )
    return postings


def count(payload: dict) -> int:
    return int((payload.get("data") or {}).get("count") or 0)


def keep(posting: Posting) -> bool:
    """Client-side tech/quant pass plus the student-program guard."""
    return bool(TITLE_RE.search(posting.title)) and not EXCLUDE_RE.search(posting.title)


def apply_detail(posting: Posting, payload: dict) -> Posting:
    """Fill the description (HTML -> text) and canonical URL from a
    position_details response for one job."""
    job = payload.get("data") or {}
    updates: dict = {}
    description = html_to_text(job.get("jobDescription"))
    if description:
        updates["description"] = description
    url = (job.get("publicUrl") or "").strip()
    if url:
        updates["url"] = url
    if job.get("locations"):
        updates["location_raw"] = _location(job)
    if not posting.posted_at:
        updates["posted_at"] = _iso(job.get("postedTs"))
    return replace(posting, **updates) if updates else posting


def _search_params(region: str, start: int) -> list[tuple[str, str]]:
    params = [
        ("domain", DOMAIN),
        ("query", ""),
        ("location", region),
        ("start", str(start)),
    ]
    params += [("filter_employmenttype", EMPLOYMENT_TYPE)]
    params += [("filter_businessarea", area) for area in BUSINESS_AREAS]
    return params


def _get(http: httpx.Client, url: str, params) -> httpx.Response:
    """GET with up to three tries: the endpoint 429s on bursts."""
    for attempt in range(3):
        resp = http.get(url, params=params)
        if resp.status_code != 429:
            return resp
        time.sleep(5 * (attempt + 1))
    return resp


def regions() -> list[str]:
    """The places someone wants, as the location filter radius-matches them: a country ("Japan") or a city
    ("Beijing")."""
    return [p.en.replace(" SAR", "") for p in wanted_places()]


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """Collect full-time engineering/quant postings in the target regions.

    ``slug`` is ignored: Morgan Stanley runs a single global board on
    morganstanley.eightfold.ai, so there is no board slug to select.
    """
    postings: list[Posting] = []
    seen: set[str] = set()
    for region in regions():
        start = 0
        total = None
        while True:
            resp = _get(http, SEARCH_API, _search_params(region, start))
            resp.raise_for_status()
            payload = resp.json()
            raw = parse(payload)
            for p in raw:
                if keep(p) and p.external_id not in seen:
                    seen.add(p.external_id)
                    postings.append(p)
            total = count(payload) if total is None else total
            start += len(raw)
            if not raw or start >= total:
                break
            time.sleep(SLEEP)
        time.sleep(SLEEP)

    detailed: list[Posting] = []
    for p in postings:
        resp = _get(
            http,
            DETAIL_API,
            {"domain": DOMAIN, "position_id": p.external_id},
        )
        resp.raise_for_status()
        detailed.append(apply_detail(p, resp.json()))
        time.sleep(SLEEP)
    return detailed
