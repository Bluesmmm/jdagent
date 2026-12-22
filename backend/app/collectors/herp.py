"""HERP (herp.careers) career pages, common among Japanese startups.

Careers URL: https://herp.careers/v1/{company}
JSON API (the endpoint the career page itself renders from):
    GET https://herp.careers/api/v1/{company}  ->  {"requisitionList": [...]}
One request returns every requisition with its full JD in ``summary``
(markdown-ish plain text), so no per-job detail requests are needed.

fetch() slug: the company code from the URL, e.g. "recho".
"""
from __future__ import annotations

import re

import httpx

from . import Posting

API = "https://herp.careers/api/v1/{company}"

# formOfEmployment values that are not experienced-hire roles.
_NON_SOCIAL_FORMS = ("インターン", "アルバイト", "パートタイム", "intern", "part-time")
_FULLY_REMOTE = re.compile(r"フルリモート|完全リモート|fully remote|remote-first", re.I)


def parse(payload: dict, company: str = "") -> list[Posting]:
    """Parse a /api/v1/{company} response. company builds the detail URLs."""
    postings: list[Posting] = []
    for req in payload.get("requisitionList") or []:
        form = req.get("formOfEmployment") or ""
        if any(word in form for word in _NON_SOCIAL_FORMS):
            continue  # intern / part-time roles
        title = (req.get("name") or req.get("title") or "").strip()
        location = (req.get("location") or "").strip()
        # the field is "<address>\n<work policy>"; keep the address as location
        address = location.splitlines()[0].strip() if location else ""
        req_id = req.get("careerPageId") or req.get("id")
        postings.append(
            Posting(
                source="herp",
                external_id=str(req.get("id") or req_id),
                title=title,
                url=f"https://herp.careers/v1/{company}/{req_id}" if company and req_id else None,
                location_raw=address,
                description=(req.get("summary") or "").strip(),
                salary_raw=None,  # HERP exposes no structured salary; it may appear in summary
                posted_at=None,
                remote=bool(_FULLY_REMOTE.search(location)),
            )
        )
    return postings


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    resp = http.get(API.format(company=slug))
    resp.raise_for_status()
    return parse(resp.json(), company=slug)
