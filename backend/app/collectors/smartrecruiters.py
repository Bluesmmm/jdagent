"""SmartRecruiters public postings API: https://api.smartrecruiters.com/v1/companies/{slug}/postings

The list response has no description, so fetch() narrows to target-city postings
(countries sg/hk/cn + normalize_city) before spending one detail request per job:
https://api.smartrecruiters.com/v1/companies/{slug}/postings/{id}
"""
from __future__ import annotations

import time

import httpx

from ..normalize import html_to_text, normalize_city, wanted_countries
from . import Posting, only_listing

LIST_API = "https://api.smartrecruiters.com/v1/companies/{slug}/postings"
DETAIL_API = "https://api.smartrecruiters.com/v1/companies/{slug}/postings/{id}"
PAGE_SIZE = 100
MAX_PAGES = 20  # 2,000 postings per country is far beyond any board we track
DETAIL_SLEEP = 0.3

_SECTION_ORDER = ("companyDescription", "jobDescription", "qualifications", "additionalInformation")


def _clean_location(location: dict | None) -> str:
    parts = [p.strip() for p in ((location or {}).get("fullLocation") or "").split(",")]
    return ", ".join(p for p in parts if p)


def parse(payload: dict) -> list[Posting]:
    """List payload -> postings without descriptions (parse_detail fills them)."""
    postings = []
    for item in payload.get("content") or []:
        location = item.get("location") or {}
        postings.append(
            Posting(
                source="smartrecruiters",
                external_id=str(item["id"]),
                title=(item.get("name") or "").strip(),
                url=None,
                location_raw=_clean_location(location),
                description="",
                posted_at=item.get("releasedDate"),
                remote=bool(location.get("remote")),
            )
        )
    return postings


def parse_detail(payload: dict) -> Posting:
    info = payload.get("jobAd") or {}
    sections = info.get("sections") or {}
    parts = []
    for key in _SECTION_ORDER:
        block = sections.get(key) or {}
        text = html_to_text(block.get("text"))
        if text:
            parts.append(text)
    for key, block in sections.items():  # any custom sections after the standard ones
        if key not in _SECTION_ORDER and (text := html_to_text((block or {}).get("text"))):
            parts.append(text)
    location = payload.get("location") or {}
    return Posting(
        source="smartrecruiters",
        external_id=str(payload["id"]),
        title=(payload.get("name") or "").strip(),
        url=payload.get("postingUrl"),
        location_raw=_clean_location(location),
        description="\n\n".join(p for p in parts if p),
        posted_at=payload.get("releasedDate"),
        remote=bool(location.get("remote")),
    )


def countries() -> list[str]:
    """The countries holding a place someone wants (sg, cn …); postings are narrowed to the places afterwards."""
    return [c.iso2.lower() for c in wanted_countries() if c.iso2]


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    postings: list[Posting] = []
    for country in countries():
        for page in range(MAX_PAGES):
            resp = http.get(
                LIST_API.format(slug=slug),
                params={"country": country, "limit": PAGE_SIZE, "offset": page * PAGE_SIZE},
            )
            resp.raise_for_status()
            content = resp.json().get("content") or []
            if not content:
                break
            for stub in parse(resp.json()):
                if not normalize_city(stub.location_raw):
                    continue
                if only_listing():
                    postings.append(stub)
                    continue
                detail = http.get(DETAIL_API.format(slug=slug, id=stub.external_id))
                detail.raise_for_status()
                postings.append(parse_detail(detail.json()))
                time.sleep(DETAIL_SLEEP)
    return postings
