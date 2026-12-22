"""Jane Street public careers JSON: https://www.janestreet.com/jobs/main.json

The open-roles page (https://www.janestreet.com/join-jane-street/open-roles/) is
a static page whose data comes from one JSON document that lists every position
worldwide with its full HTML description, so a single unauthenticated GET is
enough. There is no server-side filtering, but the whole board is only ~200
roles, so fetch() filters client-side: experienced hires only (internships and
new-grad programs are dropped in parse()), tech/quant categories only, and then
the target regions via normalize_city (only HKG/SGP map in today).

``slug`` is ignored: Jane Street runs a single global listing with no board slug.

Salaries (min_salary/max_salary, USD figures as shown on the site) appear on
some roles; salary_raw is only set when both ends of the range are present.
"""
from __future__ import annotations

import httpx

from ..normalize import html_to_text, normalize_city
from . import Posting

API = "https://www.janestreet.com/jobs/main.json"
POSITION_URL = "https://www.janestreet.com/join-jane-street/position/{id}/"

# Office codes used by the listing -> readable city names.
CITY_NAMES = {
    "NYC": "New York",
    "LDN": "London",
    "HKG": "Hong Kong",
    "SGP": "Singapore",
    "OKL": "Oklahoma City",
    "CHI": "Chicago",
    "ATX": "Austin",
}

EXPERIENCED = "Full-Time: Experienced"

# Tech / quant / ML job families (the listing's own category values).
CATEGORIES = {
    "Technology",
    "Cybersecurity",
    "Trading, Research, and Machine Learning",
}


def in_scope(job: dict) -> bool:
    """True when the raw listing entry is in a tech/quant/ML category."""
    return (job.get("category") or "").strip() in CATEGORIES


def _salary(job: dict) -> str | None:
    lo = (job.get("min_salary") or "").strip()
    hi = (job.get("max_salary") or "").strip()
    return f"USD {lo}–{hi}" if lo and hi else None


def parse(payload: list) -> list[Posting]:
    """Parse the main.json document. Experienced hires only: entries whose
    availability is a Summer Internship or Full-Time: New Grad program are
    dropped."""
    postings = []
    for job in payload:
        if (job.get("availability") or "").strip() != EXPERIENCED:
            continue
        city = (job.get("city") or "").strip()
        postings.append(
            Posting(
                source="janestreet",
                external_id=str(job["id"]),
                title=(job.get("position") or "").strip(),
                url=POSITION_URL.format(id=job["id"]),
                location_raw=CITY_NAMES.get(city, city),
                description=html_to_text(job.get("overview")),
                salary_raw=_salary(job),
                posted_at=None,  # the listing carries no dates
                remote=False,  # Jane Street roles are office-based
            )
        )
    return postings


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """Collect experienced tech/quant postings in the target regions.

    ``slug`` is ignored (single global board).
    """
    resp = http.get(API)
    resp.raise_for_status()
    jobs = [j for j in resp.json() if in_scope(j)]
    return [p for p in parse(jobs) if normalize_city(p.location_raw) is not None]
