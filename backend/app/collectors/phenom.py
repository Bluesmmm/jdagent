"""Phenom careers sites (careers.dhl.com, join.disneycareers.com and many other big employers). Slug:
"{host}|{country}|{locale}" from the site's own settings, e.g. "careers.dhl.com|global|en_global".

Public JSON, no login:
  POST https://{host}/widgets  {"ddoKey": "refineSearch", "selected_fields": {"country": [...]}, "from": n, "size": 50, …}
  POST https://{host}/widgets  {"ddoKey": "jobDetail", "jobSeqNo": "…"}   one job's description
The site's own country names come from the search's counts; the ones holding a wanted place are searched. Only new
jobs get the details request; jobs the board already has come back without a description and keep the stored one.
"""
from __future__ import annotations

import time

import httpx

from ..normalize import html_to_text, normalize_city, wanted_countries
from ..places import mentions
from . import Posting, is_known, too_old

WIDGETS = "https://{host}/widgets"
PAGE_SIZE = 50
MAX_PAGES = 10  # 500 jobs per country and run
MAX_DETAILS = 60  # new jobs read per run; the rest come in the next runs
SLEEP = 0.3
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")


def _parts(slug: str) -> tuple[str, str, str]:
    parts = (slug or "").split("|")
    if len(parts) != 3 or not all(parts):
        raise ValueError(f"phenom slug must be host|country|locale, got {slug!r}")
    return parts[0], parts[1], parts[2]


def _search_body(country: str, locale: str, start: int, size: int, countries: list[str]) -> dict:
    return {"lang": locale, "deviceType": "desktop", "country": country, "pageName": "search-results",
            "ddoKey": "refineSearch", "sortBy": "Most recent", "subsearch": "", "from": start, "jobs": True,
            "counts": True, "all_fields": ["country", "city"], "size": size, "clearAll": False, "jdsource": "facets",
            "isSliderEnable": False, "pageId": "page20", "siteType": "external", "keywords": "", "global": True,
            "selected_fields": {"country": countries} if countries else {}, "locationData": {}}


def _post(http: httpx.Client, host: str, body: dict) -> dict:
    resp = http.post(WIDGETS.format(host=host), json=body, headers={"User-Agent": UA, "Content-Type": "application/json"})
    resp.raise_for_status()
    return resp.json()


def job_url(host: str, country: str, locale: str, seq: str) -> str:
    return f"https://{host}/{country}/{locale.split('_')[0]}/job/{seq}"


def parse(payload: dict, slug: str) -> tuple[list[Posting], int | None]:
    """One search page -> (postings without descriptions, how many jobs match in all)."""
    host, country, locale = _parts(slug)
    search = payload.get("refineSearch") or {}
    postings = []
    for job in (search.get("data") or {}).get("jobs") or []:
        seq = job.get("jobSeqNo")
        if not seq:
            continue
        location = job.get("location") or job.get("cityStateCountry") or ", ".join(
            x for x in (job.get("city"), job.get("country")) if x)
        postings.append(Posting(source="phenom", external_id=str(seq), title=(job.get("title") or "").strip(),
                                url=job_url(host, country, locale, seq), location_raw=(location or "").strip(),
                                description=None, posted_at=job.get("postedDate") or job.get("dateCreated")))
    hits = search.get("totalHits")
    return postings, int(hits) if isinstance(hits, (int, float)) else None


def site_countries(payload: dict) -> list[str]:
    """The site's own names for the countries it has jobs in ("Singapore", "Korea, Republic of" …)."""
    for agg in ((payload.get("refineSearch") or {}).get("data") or {}).get("aggregations") or []:
        if agg.get("field") == "country" and isinstance(agg.get("value"), dict):
            return list(agg["value"])
    return []


def parse_detail(payload: dict, stub: Posting) -> Posting:
    job = ((payload.get("jobDetail") or {}).get("data") or {}).get("job") or {}
    return Posting(source=stub.source, external_id=stub.external_id, title=(job.get("title") or stub.title).strip(),
                   url=stub.url, location_raw=stub.location_raw, description=html_to_text(job.get("description")),
                   posted_at=job.get("postedDate") or stub.posted_at)


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    host, country, locale = _parts(slug)
    wanted = {c.label for c in wanted_countries()}
    if not wanted:
        return []
    names = site_countries(_post(http, host, _search_body(country, locale, 0, 1, [])))
    mine = [n for n in names if any(p.country in wanted for p in mentions(n)[:1])]
    stubs: dict[str, Posting] = {}
    for name in mine:
        start = 0
        for _ in range(MAX_PAGES):
            page, total = parse(_post(http, host, _search_body(country, locale, start, PAGE_SIZE, [name])), slug)
            fresh = [p for p in page if p.external_id not in stubs]
            for p in fresh:
                if normalize_city(p.location_raw):
                    stubs[p.external_id] = p
            start += len(page)
            if not fresh or total is None or start >= total:
                break  # done (or the site sent the same page again)
            time.sleep(SLEEP)
        time.sleep(SLEEP)
    postings, read = [], 0
    for stub in stubs.values():
        if is_known(stub.external_id):
            postings.append(stub)
            continue
        if read >= MAX_DETAILS or too_old(stub.posted_at):
            continue  # next run; or too old to keep
        detail = _post(http, host, {"lang": locale, "deviceType": "desktop", "country": country, "pageName": "job",
                                    "ddoKey": "jobDetail", "jobSeqNo": stub.external_id})
        postings.append(parse_detail(detail, stub))
        read += 1
        time.sleep(SLEEP)
    return postings
