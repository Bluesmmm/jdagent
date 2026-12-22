"""Moka (app.mokahr.com) career sites, e.g. Moonshot AI, Zhipu, StepFun.

Careers URL: https://app.mokahr.com/{apply|social-recruitment}/{orgId}/{siteId}
(campus portals use /campus-recruitment/ and are a different siteId).

The public site is a SPA that calls POST /api/outer/ats-apply/website/* JSON
endpoints on the same origin. Most responses arrive as
{"data": <base64 AES-128-CBC ciphertext>, "necromancer": <16-char key>} where
the IV is published in the careers-page HTML itself (``aesIv`` in the bootstrap
JSON), so a plain page GET plus the response body is all that is needed to
decode them -- exactly what the browser does.

fetch() slug: "orgId|siteId", e.g. "moonshot|148506" from
https://app.mokahr.com/apply/moonshot/148506
"""
from __future__ import annotations

import base64
import json
import re
import time

import httpx

from ..normalize import html_to_text, normalize_city
from . import Posting
from ._aes import aes_cbc_decrypt

BASE = "https://app.mokahr.com"
JOBS_API = BASE + "/api/outer/ats-apply/website/jobs/v2"
FILTERS_API = BASE + "/api/outer/ats-apply/website/jobs/v2/filterFieldsAggregations"

PAGE_SIZE = 40
MAX_PAGES = 30
SLEEP = 0.3

_IV_RE = re.compile(r'aesIv(?:&quot;|"):(&quot;|")?([0-9a-f]{16})')


def _portal_iv(html: str) -> str | None:
    m = _IV_RE.search(html)
    return m.group(2) if m else None


def decode_response(body: dict, iv: str) -> dict:
    """Return plain JSON whether Moka encrypted the response or not."""
    if isinstance(body, dict) and body.get("necromancer") and isinstance(body.get("data"), str):
        plain = aes_cbc_decrypt(
            base64.b64decode(body["data"]), body["necromancer"].encode("utf-8"), iv.encode("utf-8")
        )
        return json.loads(plain)
    return body


def parse(payload: dict, base_url: str = "") -> list[Posting]:
    """Parse a decoded /jobs/v2 response ({"data": {"jobs": [...], "jobStats": ...}})."""
    postings: list[Posting] = []
    for job in (payload.get("data") or {}).get("jobs") or []:
        if job.get("status") not in (None, "open"):
            continue
        if job.get("showIsCampus"):
            continue  # campus roles ride along on some portals
        locations = []
        for loc in job.get("locations") or []:
            name = loc.get("provinceName") or loc.get("cityName") or loc.get("country") or ""
            if name and name not in locations:
                locations.append(name)
        job_id = str(job.get("id") or "")
        postings.append(
            Posting(
                source="moka",
                external_id=job_id,
                title=(job.get("title") or "").strip(),
                url=f"{base_url}#/job/{job_id}" if base_url and job_id else None,
                location_raw="; ".join(locations),
                description=html_to_text(job.get("jobDescription")),
                salary_raw=job.get("salaryDesc") or job.get("salary"),
                posted_at=job.get("publishedAt") or job.get("openedAt") or job.get("createdAt"),
                remote=False,
            )
        )
    return postings


def target_location_ids(payload: dict) -> list[int]:
    """Location row ids from a filterFieldsAggregations response inside a target region."""
    ids: list[int] = []
    agg = (payload.get("data") or {}).get("systemFieldsAggregations") or {}
    for loc in agg.get("locationAggregation", {}).get("locationList") or []:
        label = str(loc.get("label") or loc.get("id") or "")
        if not normalize_city(label):  # city or country name of a target region, e.g. 北京市 / 新加坡 / 东京
            continue
        for row in loc.get("locationRows") or []:
            if row.get("id") is not None:
                ids.append(row["id"])
    return ids


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    org, _, site = slug.partition("|")
    if not site:
        raise ValueError(f"moka slug must be 'orgId|siteId', got {slug!r}")
    site_id = int(site) if site.isdigit() else site

    # 1. Load the public careers page: sets the session cookies and publishes the AES IV.
    iv = None
    base_url = ""
    for path in (f"/apply/{org}/{site}", f"/social-recruitment/{org}/{site}"):
        resp = http.get(BASE + path)
        if resp.status_code == 200:
            iv = _portal_iv(resp.text)
            if iv:
                base_url = BASE + path
                break
    if not iv:
        raise ValueError(f"could not find aesIv on Moka portal for {slug!r}")

    # 2. Location filter ids for the target cities (plain JSON, no encryption).
    resp = http.post(FILTERS_API, json={"orgId": org, "siteId": site_id, "locale": "zh-CN"})
    resp.raise_for_status()
    location_ids = target_location_ids(resp.json())
    if not location_ids:
        return []

    # 3. Paginate the job list with the location filter applied server-side.
    postings: list[Posting] = []
    for page in range(MAX_PAGES):
        resp = http.post(
            JOBS_API,
            json={
                "orgId": org,
                "siteId": site_id,
                "locationIds": location_ids,
                "limit": PAGE_SIZE,
                "offset": page * PAGE_SIZE,
                "needStat": True,
                "locale": "zh-CN",
            },
        )
        resp.raise_for_status()
        payload = decode_response(resp.json(), iv)
        jobs = (payload.get("data") or {}).get("jobs") or []
        postings.extend(parse(payload, base_url=base_url))
        if len(jobs) < PAGE_SIZE:
            break
        time.sleep(SLEEP)
    return postings
