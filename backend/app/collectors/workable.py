"""Workable public board APIs used by apply.workable.com career pages.

List:   https://apply.workable.com/api/v1/widget/accounts/{slug}
Detail: https://apply.workable.com/api/v2/accounts/{slug}/jobs/{shortcode}
The widget list has no description, so fetch() narrows to target-city postings
before spending one detail request per job.
"""
from __future__ import annotations

import time

import httpx

from ..normalize import html_to_text, normalize_city
from . import Posting, only_listing

LIST_API = "https://apply.workable.com/api/v1/widget/accounts/{slug}"
DETAIL_API = "https://apply.workable.com/api/v2/accounts/{slug}/jobs/{shortcode}"
DETAIL_SLEEP = 0.3


def _location(job: dict) -> str:
    """Per location "city, region, country"; Sakana-style boards put street addresses in city."""
    parts: list[str] = []
    for loc in [job, *(job.get("locations") or [])]:
        if loc is not job and loc.get("hidden"):
            continue
        bits: list[str] = []
        for key in ("city", "region", "state", "country"):
            value = (loc.get(key) or "").strip()
            if value and value not in bits:
                bits.append(value)
        name = ", ".join(bits)
        if name and name not in parts:
            parts.append(name)
    return "; ".join(parts)


def _salary(salary: dict | None) -> str | None:
    if not salary or salary.get("min") is None or salary.get("max") is None:
        return None
    currency = (salary.get("currency") or "").strip()
    period = (salary.get("period") or "").strip()
    if period.endswith("ly"):  # monthly -> month, yearly -> year
        period = period[:-2]
    text = f"{salary['min']:,.0f}–{salary['max']:,.0f}"
    if currency:
        text = f"{currency} {text}"
    if period:
        text = f"{text} per {period}"
    return text


def parse(payload: dict) -> list[Posting]:
    """Widget payload -> postings without descriptions (parse_detail fills them)."""
    postings = []
    for job in payload.get("jobs") or []:
        postings.append(
            Posting(
                source="workable",
                external_id=job.get("shortcode") or str(job.get("code") or ""),
                title=(job.get("title") or "").strip(),
                url=job.get("shortlink") or job.get("url") or job.get("application_url"),
                location_raw=_location(job),
                description="",
                posted_at=job.get("published_on") or job.get("created_at"),
                remote=bool(job.get("telecommuting")),
            )
        )
    return postings


def parse_detail(payload: dict, base: Posting | None = None) -> Posting:
    parts = [html_to_text(payload.get("description"))]
    requirements = html_to_text(payload.get("requirements"))
    if requirements:
        parts.append(f"Requirements\n{requirements}")
    parts.append(html_to_text(payload.get("benefits")))
    workplace = (payload.get("workplace") or "").lower()
    return Posting(
        source="workable",
        external_id=str(base.external_id if base else payload.get("shortcode") or payload.get("id")),
        title=(base.title if base else payload.get("title") or "").strip(),
        url=base.url if base else None,
        location_raw=_location({
            "locations": payload.get("locations"),
            "city": (payload.get("location") or {}).get("city"),
            "region": (payload.get("location") or {}).get("region"),
            "country": (payload.get("location") or {}).get("country"),
        }),
        description="\n\n".join(p for p in parts if p),
        salary_raw=_salary(payload.get("salary")),
        posted_at=payload.get("published") or (base.posted_at if base else None),
        remote=(payload.get("remote") is True) or workplace == "remote",
    )


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    resp = http.get(LIST_API.format(slug=slug))
    resp.raise_for_status()
    postings = []
    for stub in parse(resp.json()):
        if not normalize_city(stub.location_raw):
            continue
        if only_listing():
            postings.append(stub)
            continue
        detail = http.get(DETAIL_API.format(slug=slug, shortcode=stub.external_id))
        detail.raise_for_status()
        postings.append(parse_detail(detail.json(), stub))
        time.sleep(DETAIL_SLEEP)
    return postings
