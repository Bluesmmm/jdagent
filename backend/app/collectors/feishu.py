"""Feishu Hire (飞书招聘) career sites: ``*.jobs.feishu.cn`` subdomains and
ByteDance's jobs.bytedance.com, which runs the same portal.

The SPA is served from the site root and talks to same-origin, unauthenticated
JSON endpoints:

- GET  /api/v1/config/job/filters/1      -> filter options (city codes, recruit types)
- POST /api/v1/search/job/posts          -> job list with full descriptions

The search answers browsers only (405 for anything else, seen 2026-12), so requests carry a browser's User-Agent.

fetch() slug: the full portal host, e.g. "cq6qe6bvfr6.jobs.feishu.cn" from
https://cq6qe6bvfr6.jobs.feishu.cn/ or "jobs.bytedance.com", or a company's own domain for the same portal
("jobs.kunlun.com"; sniff.py recognises those).
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import httpx

from ..normalize import normalize_city
from . import Posting, only_listing

PAGE_SIZE = 100
MAX_PAGES = 100
LISTING_PAGES = 10  # a first look at a company (listing_only): ByteDance has thousands of openings in one city
SLEEP = 0.3
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/131.0.0.0 Safari/537.36"}

_SOCIAL_NAMES = {"社招", "experienced"}


def _salary(info: dict | None) -> str | None:
    if not info:
        return None
    lo, hi = info.get("min_salary"), info.get("max_salary")
    if lo is None or hi is None:
        return None
    currency = (info.get("currency") or "").upper()
    unit = {"CNY": "万人民币/年", "SGD": "S$", "HKD": "HK$", "USD": "$"}.get(currency, currency)
    if currency == "CNY":
        return f"{lo / 1e4:.1f}–{hi / 1e4:.1f} 万人民币/年"
    return f"{unit}{lo:,}–{unit}{hi:,}/年"


def parse(payload: dict, host: str = "") -> list[Posting]:
    """Parse a /api/v1/search/job/posts response. host builds the detail URLs."""
    postings: list[Posting] = []
    for job in payload.get("data", {}).get("job_post_list") or []:
        recruit = job.get("recruit_type") or {}
        parent = (recruit.get("parent") or {}).get("name") or ""
        if "校" in parent or (recruit.get("en_name") or "").lower() in ("campus", "intern"):
            continue  # campus / intern roles
        cities = []
        for city in job.get("city_list") or []:
            for key in ("name", "i18n_name", "en_name"):
                if city.get(key) and city[key] not in cities:
                    cities.append(city[key])
                    break
        created = job.get("publish_time")
        posted_at = (
            datetime.fromtimestamp(created / 1000, tz=timezone.utc).isoformat() if created else None
        )
        job_id = str(job.get("id") or "")
        parts = [job.get("description") or "", job.get("requirement") or ""]
        postings.append(
            Posting(
                source="feishu",
                external_id=job_id,
                title=(job.get("title") or "").strip(),
                url=f"https://{host}/position/detail/{job_id}" if host and job_id else None,
                location_raw="; ".join(cities),
                description="\n\n".join(p.strip() for p in parts if p.strip()),
                salary_raw=_salary(job.get("job_post_info")),
                posted_at=posted_at,
                remote=False,
            )
        )
    return postings


def city_codes(payload: dict) -> list[str]:
    """Target-region city codes from a /config/job/filters/1 response."""
    codes = []
    for city in payload.get("data", {}).get("city_list") or []:
        label = f"{city.get('name') or ''};{city.get('en_name') or ''}"
        if city.get("code") and normalize_city(label):
            codes.append(city["code"])
    return codes


def social_recruit_ids(payload: dict) -> list[str]:
    """Recruitment-type ids that mean experienced hires (社招)."""
    ids = []
    for item in payload.get("data", {}).get("recruitment_type_list") or []:
        name = f"{item.get('name') or ''} {item.get('en_name') or ''}".strip().lower()
        if name in _SOCIAL_NAMES or "社招" in name or "experienced" in name:
            if item.get("id") is not None:
                ids.append(str(item["id"]))
    return ids


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    base = f"https://{slug}"

    resp = http.get(base + "/api/v1/config/job/filters/1", headers=HEADERS)
    resp.raise_for_status()
    filters = resp.json()
    codes = city_codes(filters)
    if not codes:
        return []
    recruit_ids = social_recruit_ids(filters)

    postings: list[Posting] = []
    for page in range(LISTING_PAGES if only_listing() else MAX_PAGES):
        body: dict = {
            "limit": PAGE_SIZE,
            "offset": page * PAGE_SIZE,
            "portal_type": 1,
            "location_code_list": codes,
        }
        if recruit_ids:
            body["recruitment_id_list"] = recruit_ids
        resp = http.post(base + "/api/v1/search/job/posts", json=body, headers=HEADERS)
        resp.raise_for_status()
        payload = resp.json()
        jobs = payload.get("data", {}).get("job_post_list") or []
        postings.extend(parse(payload, host=slug))
        if not jobs or len(jobs) < PAGE_SIZE:
            break
        time.sleep(SLEEP)
    return postings
