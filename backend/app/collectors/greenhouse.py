"""Greenhouse public job board API: https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"""
from __future__ import annotations

import httpx

from ..normalize import html_to_text
from . import Posting

API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"


def parse(payload: dict) -> list[Posting]:
    postings = []
    for job in payload.get("jobs") or []:
        location = ((job.get("location") or {}).get("name") or "").strip()
        offices = [o.get("name", "").strip() for o in job.get("offices") or [] if o.get("name")]
        extra = [o for o in offices if o and o.lower() not in location.lower()]
        if extra:
            location = "; ".join([location, *extra]) if location else "; ".join(extra)
        postings.append(
            Posting(
                source="greenhouse",
                external_id=str(job["id"]),
                title=(job.get("title") or "").strip(),
                url=job.get("absolute_url"),
                location_raw=location,
                description=html_to_text(job.get("content")),
                posted_at=job.get("first_published") or job.get("updated_at"),
                remote="remote" in location.lower(),
            )
        )
    return postings


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    resp = http.get(API.format(slug=slug))
    resp.raise_for_status()
    return parse(resp.json())
