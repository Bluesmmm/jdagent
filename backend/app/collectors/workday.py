"""Workday cxs JSON API behind *.myworkdayjobs.com career sites.

List:   POST https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
Detail: GET  https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{external_path}

Slug: "{tenant}|{wd}|{site}", e.g. nvidia|wd5|NVIDIAExternalCareerSite for
https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite
Legacy hosts without a wd-mark (e.g. nxp.myworkdayjobs.com/careers) use an
empty middle segment: "nxp||careers".

Boards can hold thousands of jobs and the list response has no description, so
fetch() picks target-city location facets from the first response, pages only
those, and spends one detail request per matching job. Workday also throttles
hard (HTML 429 pages after ~15-20 requests per couple of minutes), so fetch()
paces requests and caps the number of detail calls per run.
"""
from __future__ import annotations

import re
import time

import httpx

from ..normalize import html_to_text, normalize_city, wanted_countries
from ..places import mentions
from . import Posting, only_listing

PAGE_SIZE = 20  # the cxs API clamps to 20 no matter what limit is sent
MAX_PAGES = 25  # 500 rows; target-city facets usually stay far below this
MAX_DETAILS = 40  # per run: Workday throttles to ~15-20 requests per ~2 minutes
LIST_SLEEP = 1.5
DETAIL_SLEEP = 1.5
RATE_LIMIT_SLEEP = 45.0
_COUNTRY_FACET_PARAMS = ("locations", "locationHierarchy1", "locationCountry")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parts(slug: str) -> tuple[str, str]:
    tenant, wd, site = slug.split("|")
    base = f"https://{tenant}.{wd + '.' if wd else ''}myworkdayjobs.com"
    return base, f"{base}/wday/cxs/{tenant}/{site}"


def job_url(slug: str, external_path: str) -> str:
    tenant, wd, site = slug.split("|")
    return f"https://{tenant}.{wd + '.' if wd else ''}myworkdayjobs.com/en-US/{site}{external_path}"


def _iter_facet_groups(groups: list | None):
    """Workday nests location facet groups inside a locationMainGroup "values" list."""
    for group in groups or []:
        if isinstance(group, dict):
            yield group
            yield from _iter_facet_groups(group.get("values"))


def select_location_facets(payload: dict) -> tuple[str, list[str]] | None:
    """(facetParameter, ids) narrowing the board to target-city locations, or None.

    Prefers the site-level facet ("China, Beijing"); falls back to country values
    (China/Singapore/Hong Kong).
    """
    for param in _COUNTRY_FACET_PARAMS:
        ids = []
        for group in _iter_facet_groups(payload.get("facets")):
            if group.get("facetParameter") != param:
                continue
            for value in group.get("values") or []:
                descriptor = (value.get("descriptor") or "").strip()
                if value.get("id") and (normalize_city(descriptor) or _holds_wanted(descriptor)):
                    ids.append(value["id"])
        if ids:
            return param, ids
    return None


def _holds_wanted(descriptor: str) -> bool:
    """A country facet ("China", "Korea, Republic of") that holds a place someone wants: a wanted 北京 needs "China"."""
    found = mentions(descriptor)
    return bool(found) and found[0].is_country and found[0].label in {c.label for c in wanted_countries()}


def parse(payload: dict, slug: str | None = None) -> list[Posting]:
    """List payload -> postings without descriptions (parse_detail fills them)."""
    postings = []
    for job in payload.get("jobPostings") or []:
        external_path = job.get("externalPath") or ""
        postings.append(
            Posting(
                source="workday",
                external_id=external_path,
                title=(job.get("title") or "").strip(),
                url=job_url(slug, external_path) if slug else None,
                location_raw=(job.get("locationsText") or "").strip(),
                description="",
                posted_at=_iso_date(job.get("startDate")) or None,
                remote="remote" in (job.get("locationsText") or "").lower(),
            )
        )
    return postings


def _iso_date(value: str | None) -> str | None:
    return value if isinstance(value, str) and _DATE.match(value) else None


def parse_detail(payload: dict, base: Posting | None = None) -> Posting:
    info = payload.get("jobPostingInfo") or {}
    start_date = _iso_date(info.get("startDate"))
    location = (
        info.get("location")
        or (info.get("jobRequisitionLocation") or {}).get("descriptor")
        or (base.location_raw if base else "")
    )
    return Posting(
        source="workday",
        external_id=base.external_id if base else (info.get("externalUrl") or ""),
        title=(info.get("title") or (base.title if base else "")).strip(),
        url=info.get("externalUrl") or (base.url if base else None),
        location_raw=location,
        description=html_to_text(info.get("jobDescription")),
        posted_at=start_date or (base.posted_at if base else None),
        remote="remote" in location.lower(),
    )


def _post_jobs(http: httpx.Client, cxs: str, applied: dict, offset: int) -> dict | None:
    """One page of jobs, retrying once on Workday's HTML 429 pages; None if blocked twice."""
    for _ in range(2):
        resp = http.post(
            f"{cxs}/jobs",
            json={"appliedFacets": applied, "limit": PAGE_SIZE, "offset": offset, "searchText": ""},
            headers={"Accept": "application/json", "Referer": f"{cxs.rsplit('/wday/', 1)[0]}/"},
        )
        if resp.status_code != 429:
            resp.raise_for_status()
            return resp.json()
        time.sleep(RATE_LIMIT_SLEEP)
    return None


def _get_detail(http: httpx.Client, cxs: str, stub: Posting) -> httpx.Response | None:
    """One retry after a backoff on Workday's HTML 429 pages, else give up."""
    for _ in range(2):
        resp = http.get(f"{cxs}{stub.external_id}", headers={"Accept": "application/json"})
        if resp.status_code != 429:
            resp.raise_for_status()
            return resp
        time.sleep(RATE_LIMIT_SLEEP)
    return None


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    _, cxs = _parts(slug)
    first = _post_jobs(http, cxs, {}, 0)
    if first is None:
        return []
    facets = select_location_facets(first)
    applied = {facets[0]: facets[1]} if facets else None
    stubs: list[Posting] = []
    offset = 0
    max_offset = MAX_PAGES * PAGE_SIZE
    while offset < max_offset:
        data = first if offset == 0 and applied is None else _post_jobs(http, cxs, applied or {}, offset)
        if data is None:  # blocked mid-pagination: work with the pages we have
            break
        jobs = data.get("jobPostings") or []
        if not jobs:
            break
        stubs.extend(parse(data, slug))
        offset += len(jobs)
        time.sleep(LIST_SLEEP)
    named = [s for s in stubs if normalize_city(s.location_raw)]
    if only_listing():
        return named
    other = [s for s in stubs if not normalize_city(s.location_raw)]  # "3 Locations" rows
    postings: list[Posting] = []
    for stub in (named + other)[:MAX_DETAILS]:
        detail = _get_detail(http, cxs, stub)
        if detail is None:  # rate-limited twice: keep what this run managed to get
            break
        posting = parse_detail(detail.json(), stub)
        if normalize_city(posting.location_raw):  # multi-location rows resolve here
            postings.append(posting)
        time.sleep(DETAIL_SLEEP)
    return postings
