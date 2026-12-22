"""Apple jobs.apple.com public search API + server-rendered job detail pages.

Search (anonymous JSON POST, no CSRF/cookie needed):
    POST https://jobs.apple.com/api/v1/search
    body: {"query": "", "filters": {"locations": ["postLocation-SGP"]}, "page": 1,
           "locale": "en-us", "sort": "newest", "format": {"longDate": "MMMM D, YYYY",
           "mediumDate": "MMM D, YYYY"}}
Country-level postLocation IDs (postLocation-CHN/-HKG/-SGP/-JPN/-KOR/-MYS/-AUS/-NZL)
act as a server-side region filter and include their city-level children.

Search hits only carry a ``jobSummary``, so fetch() additionally loads the
server-rendered detail page
    https://jobs.apple.com/en-us/details/{jobNumber}/{transformedPostingTitle}
for the newest postings and applies the full JD (overview, responsibilities,
minimum/preferred qualifications) from the ``window.__staticRouterHydrationData``
JSON embedded in that page (``loaderData.jobDetails.jobsData``).

Careers-site URL regex: ``jobs\\.apple\\.com``. ``slug`` is ignored: Apple runs a
single global board, so there is no board slug.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import replace

import httpx

from ..normalize import html_to_text, wanted_countries
from . import Posting

SEARCH_API = "https://jobs.apple.com/api/v1/search"
SITE = "https://jobs.apple.com"
PAGE_SIZE = 20
MAX_PAGES = 10  # per country; the largest region (Singapore) needs ~7
MAX_DETAILS = 40  # detail pages per run, newest first (keeps request volume modest)
SLEEP = 0.3
BODY_FORMAT = {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}

_CAMPUS = re.compile(
    r"\bintern(?:ship)?s?\b|\bcampuss?\b|\bstudents?\b|\bapprentices?\b|early careers?|"
    r"new grads?|\bMBA\b|实习|校招|应届|신입|新卒|学生", re.I
)


def _is_campus(title: str) -> bool:
    return bool(_CAMPUS.search(title or ""))


def _detail_url(job: dict) -> str:
    number = job.get("jobNumber") or job.get("id") or ""
    slug = (job.get("transformedPostingTitle") or "").strip("-")
    return f"{SITE}/en-us/details/{number}/{slug}"


def _location(job: dict) -> str:
    return "; ".join(
        (loc.get("name") or "").strip() for loc in job.get("locations") or [] if loc.get("name")
    )


def parse(payload: dict) -> list[Posting]:
    """One search response page -> postings (description is the jobSummary;
    apply_detail() replaces it with the full JD when a detail page is fetched)."""
    postings = []
    for job in (payload.get("res") or {}).get("searchResults") or []:
        if not job.get("id") or _is_campus(job.get("postingTitle") or ""):
            continue
        postings.append(
            Posting(
                source="apple",
                external_id=str(job["id"]),
                title=(job.get("postingTitle") or "").strip(),
                url=_detail_url(job),
                location_raw=_location(job),
                description=(job.get("jobSummary") or "").strip(),
                posted_at=(job.get("postDateInGMT") or None),
                remote=bool(job.get("homeOffice")),
            )
        )
    return postings


def count(payload: dict) -> int:
    return int((payload.get("res") or {}).get("totalRecords") or 0)


def extract_state(html: str) -> dict:
    """Decode the window.__staticRouterHydrationData JSON embedded in an
    Apple SSR page (the value of its JSON.parse("...") call)."""
    m = re.search(r'window\.__staticRouterHydrationData\s*=\s*JSON\.parse\("', html or "")
    if not m:
        return {}
    i = m.end()
    lit: list[str] = []
    while i < len(html):
        c = html[i]
        if c == "\\":
            lit.append(html[i : i + 2])
            i += 2
            continue
        if c == '"':
            break
        lit.append(c)
        i += 1
    try:
        return json.loads(json.loads('"' + "".join(lit) + '"'))
    except ValueError:
        return {}


def apply_detail(posting: Posting, payload: dict) -> Posting:
    """Fill the description from a jobsData dict (loaderData.jobDetails.jobsData
    of the detail page). Parts: overview, duties, minimum/preferred quals."""
    job = payload.get("jobsData") or payload
    sections = []
    for key in ("jobSummary", "description", "responsibilities"):
        text = html_to_text(job.get(key))
        if text:
            sections.append(text)
    for key, label in (
        ("minimumQualifications", "Minimum qualifications"),
        ("preferredQualifications", "Preferred qualifications"),
    ):
        text = html_to_text(job.get(key))
        if text:
            sections.append(f"{label}:\n{text}")
    updates: dict = {}
    if sections:
        updates["description"] = "\n\n".join(sections)
    if job.get("postDateInGMT"):
        updates["posted_at"] = job["postDateInGMT"]
    if not posting.url and job.get("jobNumber") and job.get("transformedPostingTitle"):
        updates["url"] = f"{SITE}/en-us/details/{job['jobNumber']}/{job['transformedPostingTitle']}"
    return replace(posting, **updates) if updates else posting


def country_codes() -> list[str]:
    """The countries holding a place someone wants, as Apple postLocation country IDs (server-side filter)."""
    return [c.iso3 for c in wanted_countries() if c.iso3]


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """Collect postings in the target regions.

    ``slug`` is ignored: Apple runs a single global board on jobs.apple.com.
    """
    headers = {"Accept": "application/json", "Referer": f"{SITE}/en-us/search"}
    postings: list[Posting] = []
    seen: set[str] = set()
    for code in country_codes():
        page = 1
        while page <= MAX_PAGES:
            body = {
                "query": "",
                "filters": {"locations": [f"postLocation-{code}"]},
                "page": page,
                "locale": "en-us",
                "sort": "newest",
                "format": BODY_FORMAT,
            }
            resp = http.post(SEARCH_API, json=body, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
            page_postings = parse(payload)
            for p in page_postings:
                if p.external_id not in seen:
                    seen.add(p.external_id)
                    postings.append(p)
            total = count(payload)
            if page * PAGE_SIZE >= total:
                break
            page += 1
            time.sleep(SLEEP)
        time.sleep(SLEEP)

    # newest first, so the detail-page budget goes to the freshest postings
    postings.sort(key=lambda p: p.posted_at or "", reverse=True)
    detailed: list[Posting] = []
    for p in postings[:MAX_DETAILS]:
        try:
            resp = http.get(p.url, headers={"Accept": "text/html", "Referer": f"{SITE}/en-us/search"})
            resp.raise_for_status()
            state = extract_state(resp.text)
            jobs_data = ((state.get("loaderData") or {}).get("jobDetails") or {}).get("jobsData") or {}
            detailed.append(apply_detail(p, jobs_data) if jobs_data else p)
        except httpx.HTTPError:
            detailed.append(p)  # keep the jobSummary-only posting
        time.sleep(SLEEP)
    detailed.extend(postings[MAX_DETAILS:])
    return detailed
