"""Tencent careers (社招/experienced hires) public JSON API:
search:  https://careers.tencent.com/tencentcareer/api/post/Query
detail:  https://careers.tencent.com/tencentcareer/api/post/ByPostId
filters: https://careers.tencent.com/tencentcareer/api/data/GetMultiDictionary

All three endpoints are plain unauthenticated GETs. The Query endpoint accepts
server-side ``cityId`` (WorkPlace dictionary Code), ``attrId`` (PostAttr Code,
1 = 社招 which keeps campus/intern roles out) and ``categoryId`` (OuterType
Code, 40001001 = 技术研发类). pageSize goes up to 100.
"""
from __future__ import annotations

import re
import time
from dataclasses import replace

import httpx

from . import Posting

QUERY_API = "https://careers.tencent.com/tencentcareer/api/post/Query"
DETAIL_API = "https://careers.tencent.com/tencentcareer/api/post/ByPostId"
DICT_API = "https://careers.tencent.com/tencentcareer/api/data/GetMultiDictionary"

# WorkPlace dictionary names for the 8 target regions. Tencent's dictionary
# has no Melbourne/Brisbane/Penang/Wellington entries (checked 2026-12).
CITY_NAMES = ["北京", "中国香港", "新加坡", "东京", "大阪", "首尔", "吉隆坡", "悉尼", "堪培拉", "奥克兰", "新西兰-远程"]
FALLBACK_CITY_CODES = {
    "北京": "2",
    "中国香港": "37",
    "新加坡": "1301",
    "东京": "801",
    "大阪": "263",
    "首尔": "701",
    "吉隆坡": "1201",
    "悉尼": "1802",
    "堪培拉": "1801",
    "奥克兰": "3003",
    "新西兰-远程": "106",
}
SOCIAL_ATTR_NAME = "社招"
FALLBACK_SOCIAL_ATTR = "1"
TECH_CATEGORY_NAME = "技术研发类"
FALLBACK_TECH_CATEGORY = "40001001"
PAGE_SIZE = 100
SLEEP = 0.3

_CN_DATE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")


def _iso_date(value: str | None) -> str | None:
    if not value:
        return None
    m = _CN_DATE.search(value)
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else None


def _location(job: dict) -> str:
    country = (job.get("CountryName") or "").strip()
    city = (job.get("LocationName") or "").strip()
    return f"{country}, {city}" if country and city else (city or country)


def parse(payload: dict) -> list[Posting]:
    """Parse one Query response page. The list payload carries the duties
    (Responsibility) but not the requirements, so fetch() fills the final
    description from ByPostId via apply_detail()."""
    postings = []
    for job in ((payload.get("Data") or {}).get("Posts")) or []:
        postings.append(
            Posting(
                source="tencent",
                external_id=str(job["PostId"]),
                title=(job.get("RecruitPostName") or "").strip(),
                url=(job.get("PostURL") or "").strip() or None,
                location_raw=_location(job),
                description="",
                posted_at=_iso_date(job.get("LastUpdateTime")),
            )
        )
    return postings


def total(payload: dict) -> int:
    return int((payload.get("Data") or {}).get("Count") or 0)


def apply_detail(posting: Posting, payload: dict) -> Posting:
    """Build the final description (duties + requirements, plain text) from a
    ByPostId response."""
    job = payload.get("Data") or {}
    parts = [
        (job.get("Responsibility") or "").strip(),
        (job.get("Requirement") or "").strip(),
    ]
    description = "\n\n".join(p for p in parts if p)
    posted_at = _iso_date(job.get("LastUpdateTime")) or posting.posted_at
    return replace(posting, description=description, posted_at=posted_at)


def _codes(http: httpx.Client) -> tuple[dict[str, str], str, str]:
    """Resolve city/attr/category codes from the public dictionary, with
    hardcoded fallbacks if the dictionary call fails."""
    cities = dict(FALLBACK_CITY_CODES)
    attr = FALLBACK_SOCIAL_ATTR
    category = FALLBACK_TECH_CATEGORY
    try:
        resp = http.get(
            DICT_API,
            params={
                "language": "zh-cn",
                "type": "Nationality,WorkPlace,OuterType,BG,PostAttr",
            },
            headers={"Referer": "https://careers.tencent.com/"},
        )
        resp.raise_for_status()
        data = resp.json().get("Data") or {}
        by_name = {item.get("Name"): str(item.get("Code") or "") for item in data.get("WorkPlace") or []}
        for name in CITY_NAMES:
            if by_name.get(name):
                cities[name] = by_name[name]
        for item in data.get("PostAttr") or []:
            if item.get("Name") == SOCIAL_ATTR_NAME and item.get("Code"):
                attr = str(item["Code"])
        for item in data.get("OuterType") or []:
            if item.get("Name") == TECH_CATEGORY_NAME and item.get("Code"):
                category = str(item["Code"])
    except Exception:  # noqa: BLE001 - dictionary is an optimization, not critical
        pass
    return cities, attr, category


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """Collect 社招 (experienced-hire) tech postings in the target cities.

    ``slug`` is ignored: careers.tencent.com is one global board; the optional
    BG (business group) filter is not wired up.
    """
    cities, attr, category = _codes(http)
    headers = {"Referer": "https://careers.tencent.com/"}
    postings: list[Posting] = []
    for name in CITY_NAMES:
        page_index = 1
        fetched = 0
        while True:
            resp = http.get(
                QUERY_API,
                params={
                    "timestamp": "0",
                    "countryId": "",
                    "cityId": cities[name],
                    "bgIds": "",
                    "productId": "",
                    "categoryId": category,
                    "parentCategoryId": "",
                    "attrId": attr,
                    "keyword": "",
                    "pageIndex": page_index,
                    "pageSize": PAGE_SIZE,
                    "language": "zh-cn",
                    "area": "cn",
                },
                headers=headers,
            )
            resp.raise_for_status()
            payload = resp.json()
            page = parse(payload)
            postings.extend(page)
            fetched += len(page)
            if not page or fetched >= total(payload):
                break
            page_index += 1
            time.sleep(SLEEP)
        time.sleep(SLEEP)

    detailed: list[Posting] = []
    for p in postings:
        resp = http.get(
            DETAIL_API,
            params={"timestamp": "0", "postId": p.external_id, "language": "zh-cn"},
            headers=headers,
        )
        resp.raise_for_status()
        detailed.append(apply_detail(p, resp.json()))
        time.sleep(SLEEP)
    return detailed
