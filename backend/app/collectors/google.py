"""Google careers board (careers.google.com -> www.google.com/about/careers/applications).

The search results page is server-rendered and public (no bot wall observed for
plain GETs with a browser User-Agent):
    GET https://www.google.com/about/careers/applications/jobs/results/
        ?location=Singapore&target_page=1&page=2
``location`` is the server-side region filter; paging uses ``page`` (20 per
page). Job rows live in the ``AF_initDataCallback({key: 'ds:1', data: ...})``
script embedded in the HTML: ``data[0]`` is a list of entries whose positions
are [0]=id, [1]=title, [3]=responsibilities HTML, [4]=minimum qualifications
HTML, [9]=locations, [10]=about-the-job HTML, [12]=[unix_secs, nanos] posted
date, [19]=preferred qualifications HTML. No detail requests are needed.

Public job URL: https://www.google.com/about/careers/applications/jobs/results/{id}-{slug(title)}.

Careers-site URL regex: ``(?:www\\.)?google\\.com/about/careers|careers\\.google\\.com``.
``slug`` is ignored: Google runs a single global board.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone

import httpx

from ..normalize import html_to_text, normalize_city, wanted_countries
from . import Posting

SEARCH_URL = "https://www.google.com/about/careers/applications/jobs/results/"
JOB_URL = "https://www.google.com/about/careers/applications/jobs/results/{}-{}"
PAGE_SIZE = 20
MAX_PAGES = 5  # per region; target-region result sets are 1-3 pages
SLEEP = 0.3
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
}

_CAMPUS = re.compile(
    r"\bintern(?:ship)?s?\b|\bcampuss?\b|\bstudents?\b|\bapprentices?\b|early careers?|"
    r"new grads?|\bMBA\b|实习|校招|应届|신입|新卒|学生", re.I
)
_DS1 = re.compile(r"AF_initDataCallback\(\{key: 'ds:1', hash: '[^']*', data:(.*?)\}\);", re.S)


def extract_jobs(html: str) -> list:
    """The ds:1 job-entry lists from a results page (usually one)."""
    entries: list = []
    for m in _DS1.finditer(html or ""):
        try:
            data, _ = json.JSONDecoder().raw_decode(m.group(1))
        except ValueError:
            continue
        if isinstance(data, list) and isinstance(data[0], list):
            entries.extend(row for row in data[0] if isinstance(row, list) and len(row) > 19)
    return entries


def _slug(title: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", (title or "").lower())).strip("-")


def _text(entry: list, index: int) -> str:
    field = entry[index] if len(entry) > index else None
    if isinstance(field, list) and len(field) > 1 and isinstance(field[1], str):
        return html_to_text(field[1])
    return ""


def _iso_posted(entry: list) -> str | None:
    field = entry[12] if len(entry) > 12 else None
    if isinstance(field, list) and field and isinstance(field[0], int):
        return datetime.fromtimestamp(field[0], tz=timezone.utc).isoformat()
    return None


def parse(payload: str) -> list[Posting]:
    """One results-page HTML -> postings (description included, no detail call)."""
    postings = []
    for entry in extract_jobs(payload):
        title = (entry[1] or "").strip() if len(entry) > 1 else ""
        if not title or _CAMPUS.search(title):
            continue
        locations = entry[9] if len(entry) > 9 else []
        names = []
        for loc in locations or []:
            if isinstance(loc, list) and loc and isinstance(loc[0], str):
                names.append(loc[0].strip())
        sections = [
            _text(entry, 10),  # about the job / team
            _text(entry, 3),   # responsibilities
            _text(entry, 4),  # minimum qualifications (heading included in HTML)
            _text(entry, 19),  # preferred qualifications
        ]
        postings.append(
            Posting(
                source="google",
                external_id=str(entry[0]),
                title=title,
                url=JOB_URL.format(entry[0], _slug(title)),
                location_raw="; ".join(n for n in names if n),
                description="\n\n".join(s for s in sections if s),
                posted_at=_iso_posted(entry),
                remote=False,
            )
        )
    return postings


def regions() -> list[str]:
    """Server-side location filters: the countries holding a place someone wants. Google fuzzy-matches, so fetch()
    keeps only postings whose location is a wanted place (normalize_city)."""
    return [c.en.replace(" SAR", "") for c in wanted_countries()]


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """Collect postings in the target regions.

    ``slug`` is ignored: Google runs a single global board. Google's location
    match is fuzzy (e.g. location=China also returns Shanghai/Shenzhen rows),
    so postings are kept only when normalize_city() maps them into a target
    region.
    """
    postings: list[Posting] = []
    seen: set[str] = set()
    for region in regions():
        for page in range(1, MAX_PAGES + 1):
            resp = http.get(
                SEARCH_URL,
                params={"location": region, "target_page": 1, "page": page},
                headers=HEADERS,
            )
            resp.raise_for_status()
            page_postings = parse(resp.text)
            if not page_postings:
                break
            fresh = False
            for p in page_postings:
                if p.external_id in seen:
                    continue
                seen.add(p.external_id)
                fresh = True
                if normalize_city(p.location_raw):
                    postings.append(p)
            if not fresh:
                break
            time.sleep(SLEEP)
        time.sleep(SLEEP)
    return postings
