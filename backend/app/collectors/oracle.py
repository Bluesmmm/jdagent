"""Oracle Recruiting Cloud ("Candidate Experience" careers sites): https://{host}/hcmUI/CandidateExperience/en/sites/{site}
— Hilton, Marriott and other big employers. Slug: "{host}|{site}", e.g. "efet.fa.us2.oraclecloud.com|CX_1".

Public REST, no login:
  GET https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions
      ?onlyData=true&expand=requisitionList.secondaryLocations
      &finder=findReqs;siteNumber={site},limit=25,offset={n},location="{country}",sortBy=POSTING_DATES_DESC
  GET https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails
      ?expand=all&onlyData=true&finder=ById;Id="{id}",siteNumber={site}
The location finder takes a country name ("Singapore", "Japan"); a name it doesn't know is ignored and the whole
board comes back, so every page is also checked against the wanted places, and a page with none of them ends the
search for that country. Only new jobs get the details request; jobs the board already has come back without a
description and keep the stored one.
"""
from __future__ import annotations

import time

import httpx

from ..normalize import html_to_text, normalize_city, wanted_countries
from . import Posting, is_known, too_old

LIST = "https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
DETAIL = "https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
JOB_URL = "https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{id}"
PAGE_SIZE = 25
MAX_PAGES = 12  # 300 jobs per country and run
MAX_DETAILS = 60  # new jobs read per run; the rest come in the next runs
SLEEP = 0.3
_TEXT_FIELDS = ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr")


def _parts(slug: str) -> tuple[str, str]:
    host, _, site = (slug or "").partition("|")
    if not host or not site:
        raise ValueError(f"oracle slug must be host|site, got {slug!r}")
    return host, site


def _location(req: dict) -> str:
    names = [req.get("PrimaryLocation") or ""]
    for loc in req.get("secondaryLocations") or []:
        if isinstance(loc, dict):
            names.append(loc.get("Name") or loc.get("LocationName") or "")
    return "; ".join(dict.fromkeys(n.strip() for n in names if n and n.strip()))


def parse(payload: dict, slug: str) -> list[Posting]:
    """One page of requisitions -> postings without descriptions (parse_detail adds them)."""
    host, site = _parts(slug)
    items = payload.get("items") or [{}]
    postings = []
    for req in items[0].get("requisitionList") or []:
        if not req.get("Id"):
            continue
        postings.append(Posting(
            source="oracle", external_id=str(req["Id"]), title=(req.get("Title") or "").strip(),
            url=JOB_URL.format(host=host, site=site, id=req["Id"]), location_raw=_location(req),
            description=None, posted_at=req.get("PostedDate"),
            remote=(req.get("WorkplaceType") or "").lower() == "remote"))
    return postings


def total(payload: dict) -> int | None:
    items = payload.get("items") or [{}]
    n = items[0].get("TotalJobsCount")
    return int(n) if isinstance(n, (int, float)) else None


def parse_detail(payload: dict, stub: Posting) -> Posting:
    item = (payload.get("items") or [{}])[0]
    parts = [html_to_text(item.get(f)) for f in _TEXT_FIELDS if item.get(f)]
    return Posting(source=stub.source, external_id=stub.external_id, title=(item.get("Title") or stub.title).strip(),
                   url=stub.url, location_raw=stub.location_raw, description="\n\n".join(p for p in parts if p),
                   posted_at=item.get("ExternalPostedStartDate") or stub.posted_at, remote=stub.remote)


def _list(http: httpx.Client, host: str, site: str, offset: int, country: str) -> dict:
    finder = (f'findReqs;siteNumber={site},limit={PAGE_SIZE},offset={offset},location="{country}",'
              "sortBy=POSTING_DATES_DESC")
    resp = http.get(LIST.format(host=host), params={"onlyData": "true", "expand": "requisitionList.secondaryLocations",
                                                    "finder": finder})
    resp.raise_for_status()
    return resp.json()


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    host, site = _parts(slug)
    stubs: dict[str, Posting] = {}
    for country in wanted_countries():
        offset = 0
        for _ in range(MAX_PAGES):
            data = _list(http, host, site, offset, country.en.replace(" SAR", ""))
            page = [p for p in parse(data, slug) if p.external_id not in stubs]
            wanted = [p for p in page if normalize_city(p.location_raw)]
            for p in wanted:
                stubs[p.external_id] = p
            offset += len(page)
            n = total(data)
            if not page or not wanted or n is None or offset >= n:
                break  # done, the same page again, or the site didn't know the country and sent everything
            time.sleep(SLEEP)
        time.sleep(SLEEP)
    postings, read = [], 0
    for stub in stubs.values():
        if is_known(stub.external_id):
            postings.append(stub)  # already on the board: not read again
            continue
        if read >= MAX_DETAILS or too_old(stub.posted_at):
            continue  # next run; or too old to keep  # next run
        resp = http.get(DETAIL.format(host=host), params={
            "expand": "all", "onlyData": "true", "finder": f'ById;Id="{stub.external_id}",siteNumber={site}'})
        resp.raise_for_status()
        postings.append(parse_detail(resp.json(), stub))
        read += 1
        time.sleep(SLEEP)
    return postings
