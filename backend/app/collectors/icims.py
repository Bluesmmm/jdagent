"""iCIMS career-site JSON API (Nimbus boards such as careers.amd.com): https://{host}/api/jobs

One response carries everything per job (description included); `city=<term>` narrows
server-side using the city facet terms from the first, unfiltered request. Pages hold
10 jobs and are stepped with `page=`.
"""
from __future__ import annotations

import time
from datetime import datetime

import httpx

from ..normalize import html_to_text, normalize_city
from . import Posting

API = "https://{host}/api/jobs"
PAGE_SLEEP = 0.3
MAX_PAGES_PER_CITY = 30  # 10 jobs per page = 300 postings per city, far beyond AMD-scale cities


def _iso(value: str | None) -> str | None:
    """iCIMS stamps read "2026-12-17T04:28:00+0000" -> "+00:00" offsets."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").isoformat()
    except ValueError:
        return value


def _salary(data: dict) -> str | None:
    lo, hi = data.get("salary_min_value"), data.get("salary_max_value")
    currency = data.get("salary_currency") or data.get("currency")
    if not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)) or lo <= 0 or hi <= 0 or hi < lo:
        return None
    text = f"{lo:,.0f}–{hi:,.0f}"
    return f"{currency} {text}" if currency else text


def _location(data: dict) -> str:
    parts = [(data.get("full_location") or "").strip()]
    if data.get("multipleLocations"):
        for loc in data.get("multipleLocations") or []:
            name = (loc if isinstance(loc, str) else loc.get("name") or loc.get("full_location") or "").strip()
            if name and name not in parts:
                parts.append(name)
    return "; ".join(p for p in parts if p)


def parse(payload: dict, host: str | None = None) -> list[Posting]:
    postings = []
    for job in payload.get("jobs") or []:
        data = job.get("data") or {}
        description = "\n\n".join(
            p for p in (
                html_to_text(data.get("description")),
                html_to_text(data.get("responsibilities")),
                html_to_text(data.get("qualifications")),
            ) if p
        )
        slug = str(data.get("slug") or data.get("req_id") or "")
        location = _location(data)
        postings.append(
            Posting(
                source="icims",
                external_id=slug,
                title=(data.get("title") or "").strip(),
                url=f"https://{host}/careers-home/jobs/{slug}" if host else data.get("apply_url"),
                location_raw=location,
                description=description,
                salary_raw=_salary(data),
                posted_at=_iso(data.get("posted_date") or data.get("create_date")),
                remote="remote" in location.lower(),
            )
        )
    return postings


def city_facets(payload: dict) -> list[str]:
    """City facet terms from an unfiltered first page."""
    facets = ((payload.get("filter") or {}).get("facetList") or {}).get("city") or []
    return [t.get("term") for t in facets if t.get("term")]


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    first = http.get(API.format(host=slug), headers={"Accept": "application/json"})
    first.raise_for_status()
    first_payload = first.json()
    cities = [c for c in city_facets(first_payload) if normalize_city(c)]
    postings: dict[str, Posting] = {}
    for city in cities:
        for page in range(1, MAX_PAGES_PER_CITY + 1):
            resp = http.get(
                API.format(host=slug),
                params={"city": city, "page": page},
                headers={"Accept": "application/json"},
            )
            resp.raise_for_status()
            payload = resp.json()
            jobs = payload.get("jobs") or []
            if not jobs:
                break
            for posting in parse(payload, slug):
                if normalize_city(posting.location_raw):
                    postings.setdefault(posting.external_id, posting)
            total = payload.get("totalCount") or 0
            time.sleep(PAGE_SLEEP)
            if page * 10 >= total:
                break
    return list(postings.values())
