"""Amazon jobs board public JSON API: https://www.amazon.jobs/en/search.json

GET https://www.amazon.jobs/en/search.json?normalized_country_code[]=SGP
    &result_limit=100&result_page=1&sort=recent
The list response already carries the description plus basic/preferred
qualifications, so no detail requests are needed. ``normalized_country_code[]``
(three-letter codes) is the server-side region filter; the per-job
``is_intern`` / ``university_job`` flags and a title screen drop campus roles.

Careers-site URL regex: ``(?:www\\.)?amazon\\.jobs`` (jobs.amazon.com redirects
here). ``slug`` is ignored: Amazon runs a single global board.
"""
from __future__ import annotations

import re
import time
from datetime import datetime

import httpx

from ..normalize import html_to_text, wanted_countries
from . import Posting

SEARCH_API = "https://www.amazon.jobs/en/search.json"
SITE = "https://www.amazon.jobs"
PAGE_SIZE = 100  # the API accepts up to 100 (200 returns nothing)
MAX_PAGES = 10  # per country; the largest region (Japan, ~700) needs 8
SLEEP = 0.3
_CAMPUS = re.compile(
    r"\bintern(?:ship)?s?\b|\bcampuss?\b|\bstudents?\b|\buniversity\b|\bapprentices?\b|"
    r"early careers?|new grads?|\bMBA\b|实习|校招|应届|신입|新卒|学生", re.I
)
_DATE_FORMATS = ("%B %d, %Y", "%b %d, %Y")


def _is_campus(job: dict) -> bool:
    if job.get("is_intern") or job.get("university_job"):
        return True
    return bool(_CAMPUS.search(job.get("title") or ""))


def _iso_date(value: str | None) -> str | None:
    if not value:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(value.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _description(job: dict) -> str:
    parts = []
    for key, label in (
        ("description", None),
        ("basic_qualifications", "Basic qualifications"),
        ("preferred_qualifications", "Preferred qualifications"),
    ):
        text = html_to_text(job.get(key))
        if text:
            parts.append(f"{label}:\n{text}" if label else text)
    return "\n\n".join(parts)


def parse(payload: dict) -> list[Posting]:
    postings = []
    for job in payload.get("jobs") or []:
        if _is_campus(job):
            continue
        path = job.get("job_path") or ""
        location = (job.get("normalized_location") or job.get("location") or "").strip()
        postings.append(
            Posting(
                source="amazon",
                external_id=str(job.get("id") or ""),
                title=(job.get("title") or "").strip(),
                url=(SITE + path) if path else None,
                location_raw=location,
                description=_description(job),
                posted_at=_iso_date(job.get("posted_date")),
                remote="virtual" in location.lower(),
            )
        )
    return postings


def count(payload: dict) -> int:
    return int(payload.get("hits") or 0)


def country_codes() -> list[str]:
    """The countries holding a place someone wants, as amazon.jobs normalized country codes (CHN, JPN …)."""
    return [c.iso3 for c in wanted_countries() if c.iso3]


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """Collect postings in the target regions, paging each country.

    ``slug`` is ignored: Amazon runs a single global board on amazon.jobs.
    """
    postings: list[Posting] = []
    seen: set[str] = set()
    for code in country_codes():
        page = 1
        while page <= MAX_PAGES:
            resp = http.get(
                SEARCH_API,
                params={
                    "normalized_country_code[]": code,
                    "result_limit": PAGE_SIZE,
                    "result_page": page,
                    "sort": "recent",
                },
            )
            resp.raise_for_status()
            payload = resp.json()
            page_postings = parse(payload)
            for p in page_postings:
                if p.external_id not in seen:
                    seen.add(p.external_id)
                    postings.append(p)
            if page * PAGE_SIZE >= count(payload):
                break
            page += 1
            time.sleep(SLEEP)
        time.sleep(SLEEP)
    return postings
