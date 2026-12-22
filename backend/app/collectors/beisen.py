"""Beisen (北森) career sites on ``*.zhiye.com``, e.g. Moore Threads
(mthreads.zhiye.com), Laiye (laiye.zhiye.com).

The portal SPA calls a same-origin, unauthenticated JSON API:

- POST /api/Jobad/GetJobAdPageList  -> paged job list with the full JD inline
  (``Duty`` + ``Require``), locations (``LocNames``) and the recruitment
  category per item (``社会招聘`` vs ``校园招聘``).

The API honours no reliable location filter (LocIds params are ignored by at
least some tenants), so fetch() pages through the whole 社招 list and city
narrowing happens in the parser/pipeline. Page size is kept at 10: tenants
served by older server builds return short pages for larger sizes.

fetch() slug: the subdomain, e.g. "mthreads" from https://mthreads.zhiye.com/social/jobs.
"""
from __future__ import annotations

import time

import httpx

from ..normalize import html_to_text
from . import Posting

PAGE_SIZE = 10
MAX_PAGES = 60
SLEEP = 0.3

LIST_BODY = {
    "PageIndex": 0,
    "PageSize": PAGE_SIZE,
    "Category": ["1"],  # social-recruitment board (campus pages post ["2"])
    "KeyWords": "",
    "SpecialType": 0,
    "PortalId": "",
    "DisplayFields": ["Category", "Kind", "LocId", "Org", "PostDate", "Degree"],
}

_SOCIAL_CATEGORY = "社会招聘"


def parse(payload: dict, host: str = "") -> list[Posting]:
    """Parse a GetJobAdPageList response. host is the full zhiye.com host for URLs."""
    postings: list[Posting] = []
    for job in payload.get("Data") or []:
        if (job.get("Category") or "").strip() != _SOCIAL_CATEGORY:
            continue  # campus / intern boards on mixed portals
        salary = None
        if not job.get("HideCash"):
            salary = (job.get("Salary") or job.get("CashText") or "").strip() or None
        description = "\n\n".join(
            part
            for part in (html_to_text(job.get("Duty")), html_to_text(job.get("Require")))
            if part
        )
        job_ad_id = job.get("JobAdId")
        postings.append(
            Posting(
                source="beisen",
                external_id=str(job.get("Id") or job_ad_id),
                title=(job.get("JobAdName") or "").strip(),
                url=f"https://{host}/socialxq?i={job_ad_id}" if host and job_ad_id else None,
                location_raw="; ".join(loc for loc in job.get("LocNames") or [] if loc),
                description=description,
                salary_raw=salary,
                posted_at=job.get("PostDate"),
                remote=False,
            )
        )
    return postings


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    host = f"{slug}.zhiye.com"
    postings: list[Posting] = []
    for page in range(MAX_PAGES):
        resp = http.post(
            f"https://{host}/api/Jobad/GetJobAdPageList", json={**LIST_BODY, "PageIndex": page}
        )
        resp.raise_for_status()
        payload = resp.json()
        items = payload.get("Data") or []
        postings.extend(parse(payload, host=host))
        if len(items) < PAGE_SIZE:
            break
        time.sleep(SLEEP)
    return postings
