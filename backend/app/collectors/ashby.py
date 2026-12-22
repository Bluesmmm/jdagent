"""Ashby public job board API: https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"""
from __future__ import annotations

import httpx

from ..normalize import html_to_text
from . import Posting

API = "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"


def parse(payload: dict) -> list[Posting]:
    postings = []
    for job in payload.get("jobs") or []:
        if job.get("isListed") is False:
            continue
        locations = [job.get("location")] + [s.get("location") for s in job.get("secondaryLocations") or []]
        location = "; ".join(loc for loc in locations if loc)
        comp = job.get("compensation") or {}
        salary = comp.get("scrapeableCompensationSalarySummary") or comp.get("compensationTierSummary")
        postings.append(
            Posting(
                source="ashby",
                external_id=str(job.get("id") or job.get("jobUrl")),
                title=(job.get("title") or "").strip(),
                url=job.get("jobUrl") or job.get("applyUrl"),
                location_raw=location,
                description=job.get("descriptionPlain") or html_to_text(job.get("descriptionHtml")),
                salary_raw=salary,
                posted_at=job.get("publishedAt"),
                remote=bool(job.get("isRemote")) or (job.get("workplaceType") or "").lower() == "remote",
            )
        )
    return postings


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    resp = http.get(API.format(slug=slug))
    resp.raise_for_status()
    return parse(resp.json())
