"""Microsoft careers public search API (Eightfold "PCSX" backend):
https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com&...
Job detail (HTML JD): https://apply.careers.microsoft.com/api/pcsx/position_details?position_id=...

The search endpoint pages 10 hits at a time (page size is fixed by the API) and
supports server-side filters: free-text ``location`` (a ~160 km radius match),
``filter_employment_type`` and ``filter_profession``. No cookies or tokens are
needed for anonymous reads.
"""
from __future__ import annotations

import time
from dataclasses import replace
from datetime import datetime, timezone

import httpx

from ..normalize import html_to_text, wanted_places
from . import Posting

SEARCH_API = "https://apply.careers.microsoft.com/api/pcsx/search"
DETAIL_API = "https://apply.careers.microsoft.com/api/pcsx/position_details"
SITE = "https://apply.careers.microsoft.com"
DOMAIN = "microsoft.com"

# Experienced-hire, technical/research professions only (server-side filter).
PROFESSIONS = ["software engineering", "research, applied, & data sciences"]
EMPLOYMENT_TYPE = "full-time"  # excludes intern / post-doc / part-time
CITY_STATES = {"新加坡", "香港", "澳门"}  # written "Singapore, Singapore" on the location filter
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
                source="microsoft",
                external_id=str(job["id"]),
                title=(job.get("name") or "").strip(),
                url=url or None,
                location_raw=_location(job),
                description="",
                posted_at=_iso(job.get("postedTs") or job.get("creationTs")),
                remote="remote" in (job.get("workLocationOption") or "").lower(),
            )
        )
    return postings


def count(payload: dict) -> int:
    return int((payload.get("data") or {}).get("count") or 0)


def apply_detail(posting: Posting, payload: dict) -> Posting:
    """Fill the description (HTML -> text) and canonical URL from a
    position_details response for one job."""
    job = payload.get("data") or {}
    description = html_to_text(job.get("jobDescription"))
    updates: dict = {}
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


def _search_params(region: str, start: int) -> dict:
    return {
        "domain": DOMAIN,
        "query": "",
        "location": region,
        "start": start,
        "filter_employment_type": EMPLOYMENT_TYPE,
        "filter_profession": PROFESSIONS,  # repeated query param
    }


def _get(http: httpx.Client, url: str, params: dict) -> httpx.Response:
    """GET with up to three tries: the endpoint 429s on bursts."""
    for attempt in range(3):
        resp = http.get(url, params=params)
        if resp.status_code != 429:
            return resp
        time.sleep(5 * (attempt + 1))
    return resp


def regions() -> list[str]:
    """The places someone wants, as the location filter takes them: a country covers all its cities in one query
    ("Japan"), a city goes with its country ("Beijing, China")."""
    out = []
    for p in wanted_places():
        name = p.en.replace(" SAR", "")
        out.append(f"{name}, {name}" if p.label in CITY_STATES else name if p.is_country else p.linkedin)
    return out


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """Collect full-time engineering/research postings in the target regions.

    ``slug`` is ignored: Microsoft runs a single global board on
    careers.microsoft.com, so there is no board slug to select.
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
            page = parse(payload)
            for p in page:
                if p.external_id not in seen:
                    seen.add(p.external_id)
                    postings.append(p)
            total = count(payload) if total is None else total
            start += len(page)
            if not page or start >= total:
                break
            time.sleep(SLEEP)
        time.sleep(SLEEP)

    detailed: list[Posting] = []
    for p in postings:
        resp = _get(
            http,
            DETAIL_API,
            {"position_id": p.external_id, "domain": DOMAIN, "hl": "en"},
        )
        resp.raise_for_status()
        detailed.append(apply_detail(p, resp.json()))
        time.sleep(SLEEP)
    return detailed
