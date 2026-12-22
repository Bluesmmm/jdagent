"""Sea Limited shared ATS ("workatsea"): one backend serves both career boards.

- Shopee careers (careers.shopee.sg / careers.shopee.com) -> board "shopee"
- Sea / Sea AI Lab careers (career.sea.com, sea.com/careers) -> board "sea"

Public JSON API (no auth; the SPA on careers.shopee.sg calls it directly):
- job list:  GET https://ats.workatsea.com/ats/api/v1/user/job/list/
    params: limit, offset, post_type (1 = Sea board, 2 = Shopee board),
            city_ids (repeatable), employment_ids (repeatable), search_content
- meta:      GET https://ats.workatsea.com/ats/api/v1/user/meta/slice/?flags=48
    -> flat_locations: city_id -> city/region names (flags=48 = AllRegions|FlatLocations)

The job list already carries full HTML descriptions, so no detail requests are
needed. posted_at and salary are not exposed by the API.
"""
from __future__ import annotations

import re
import time

import httpx

from ..normalize import html_to_text, normalize_city
from . import Posting

API = "https://ats.workatsea.com/ats/api/v1"
LIST_API = API + "/user/job/list/"
META_API = API + "/user/meta/slice/"
META_FLAGS = 48  # AllRegions(32) | FlatLocations(16)

# Boards on the shared ATS, selected server-side via the post_type param.
BOARDS: dict[str, dict] = {
    "shopee": {"post_type": 2, "site": "https://careers.shopee.sg"},
    "sea": {"post_type": 1, "site": "https://career.sea.com"},
}
DEFAULT_BOARD = "sea"

# Employment levels on this ATS: 1 entry level, 2 experienced (IC),
# 3 experienced (team lead), 4 internship. Campus/intern programmes also leak
# in as "(2027 Graduate)" titles, hence the client-side title backstop.
EXPERIENCED_IDS = (1, 2, 3)
CAMPUS_RE = re.compile(r"\bintern(ship)?s?\b|\bcampus\b|\bgraduate\b|实习|校招", re.I)

PAGE_SIZE = 1000  # the site's own export uses 1000; both boards fit in one page
SLEEP = 0.3


def parse_locations(meta_payload: dict) -> dict[int, str]:
    """meta/slice (flags=48) response -> {city_id: "City, Region"}."""
    locations: dict[int, str] = {}
    for loc in ((meta_payload.get("data") or {}).get("flat_locations") or []):
        city = (loc.get("city_name") or "").strip()
        region = (loc.get("region_name") or "").strip()
        if loc.get("city_id") is None or not city:
            continue
        locations[loc["city_id"]] = f"{city}, {region}" if region else city
    return locations


def _job_url(site: str, job: dict) -> str | None:
    job_id = job.get("job_id")
    if not job_id:
        return None
    if "shopee" in site:
        return f"{site}/job-detail/{job.get('id')}/"
    return f"{site}/position/{job_id}"


def parse(payload: dict, locations: dict[int, str] | None = None, board: str = DEFAULT_BOARD) -> list[Posting]:
    """One user/job/list response page -> postings (descriptions included).

    ``locations`` maps city_id -> "City, Region" (see parse_locations); without
    it the API only gives numeric city ids, so location_raw comes out empty.
    ``board`` ("sea" | "shopee") only picks the job-detail URL format.
    Campus/intern titles are dropped (the internship employment level is
    already filtered out server-side by fetch()).
    """
    cfg = BOARDS.get(board, BOARDS[DEFAULT_BOARD])
    postings: list[Posting] = []
    for job in (payload.get("data") or {}).get("job_list") or []:
        title = re.sub(r"[​‍﻿]", "", (job.get("job_name") or "")).strip()
        if not title or CAMPUS_RE.search(title):
            continue
        parts = [html_to_text(job.get(key)) for key in ("job_description", "requirements")]
        postings.append(
            Posting(
                source="sea",
                external_id=str(job.get("job_id") or job.get("id") or ""),
                title=title,
                url=_job_url(cfg["site"], job),
                location_raw=(locations or {}).get(job.get("city_id"), ""),
                description="\n\n".join(p for p in parts if p),
            )
        )
    return postings


def total_count(payload: dict) -> int:
    return int((payload.get("data") or {}).get("total_count") or 0)


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """Collect experienced postings in the target regions from the shared board.

    ``slug`` selects the board: "shopee" (careers.shopee.sg) or "sea"
    (career.sea.com). None fetches both boards.
    """
    boards = [slug] if slug in BOARDS else sorted(BOARDS)

    resp = http.get(META_API, params={"flags": META_FLAGS, "from_career": "true"})
    resp.raise_for_status()
    locations = parse_locations(resp.json())
    # Server-side region restriction: only cities whose names map into a
    # target region are sent as city_ids. An empty list would drop the filter
    # and page the global catalogue, so bail out instead.
    target_cities = sorted(cid for cid, name in locations.items() if normalize_city(name))
    if not target_cities:
        return []
    time.sleep(SLEEP)

    postings: list[Posting] = []
    for board in boards:
        offset = 0
        total: int | None = None
        while True:
            resp = http.get(
                LIST_API,
                params={
                    "limit": PAGE_SIZE,
                    "offset": offset,
                    "post_type": BOARDS[board]["post_type"],
                    "city_ids": target_cities,
                    "employment_ids": list(EXPERIENCED_IDS),
                },
            )
            resp.raise_for_status()
            payload = resp.json()
            postings.extend(parse(payload, locations, board=board))
            raw = len((payload.get("data") or {}).get("job_list") or [])
            if total is None:
                total = total_count(payload)
            offset += raw
            if not raw or offset >= (total or 0):
                break
            time.sleep(SLEEP)
        time.sleep(SLEEP)
    return postings
