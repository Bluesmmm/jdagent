"""Tencent careers (社招/experienced hires) public JSON API:
search:  https://careers.tencent.com/tencentcareer/api/post/Query
detail:  https://careers.tencent.com/tencentcareer/api/post/ByPostId
filters: https://careers.tencent.com/tencentcareer/api/data/GetMultiDictionary

All three endpoints are plain unauthenticated GETs. The Query endpoint takes comma-joined ``countryId`` (Nationality
codes) and ``cityId`` (WorkPlace codes) and sends the postings in any of them; ``attrId`` 1 = 社招 keeps campus and
intern roles out; pageSize goes up to 100. Every kind of job is read: the people here have any profession, and Tencent
moves its own categories around (「AI、算法与大数据」 stands beside 技术研发类 since 2026). About 1,800 postings in all.

The site only stands in mainland China: the Singapore server reads it by Hong Kong (app/net.py).
"""
from __future__ import annotations

import re
import time
from dataclasses import replace

import httpx

from ..normalize import normalize_city, wanted_places
from . import Posting, is_known, too_old

QUERY_API = "https://careers.tencent.com/tencentcareer/api/post/Query"
DETAIL_API = "https://careers.tencent.com/tencentcareer/api/post/ByPostId"
DICT_API = "https://careers.tencent.com/tencentcareer/api/data/GetMultiDictionary"
HEADERS = {"Referer": "https://careers.tencent.com/"}

# Places the board counts as countries or names differently, among Tencent's cities.
CITY_NAMES = {"香港": "中国香港", "澳门": "中国澳门", "台湾": "中国台北", "台北": "中国台北"}
SOCIAL = "1"  # 社招
PAGE_SIZE = 100
MAX_PAGES = 30
MAX_DETAILS = 200  # new jobs read per run; the rest come in the next runs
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
    if city in CITY_NAMES.values():  # 中国, 中国香港: Hong Kong, not a city of the mainland
        return city.removeprefix("中国")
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


def _place_ids(http: httpx.Client) -> tuple[str, str]:
    """Tencent's codes for the places someone wants, comma-joined: (countries, cities). A city it doesn't list is
    looked for in its country."""
    resp = http.get(DICT_API, params={"language": "zh-cn", "type": "Nationality,WorkPlace"}, headers=HEADERS)
    resp.raise_for_status()
    data = resp.json().get("Data") or {}
    country_ids, city_ids = ({i.get("Name"): str(i["Code"]) for i in data.get(key) or [] if i.get("Code")}
                             for key in ("Nationality", "WorkPlace"))
    countries, cities = {}, {}
    for p in wanted_places():
        city = None if p.is_country and p.label not in CITY_NAMES else city_ids.get(CITY_NAMES.get(p.label, p.label))
        if city:
            cities[city] = True
        elif p.country in country_ids:
            countries[country_ids[p.country]] = True
    return ",".join(countries), ",".join(cities)


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """社招 postings where someone wants to work. ``slug`` is ignored: careers.tencent.com is one global board."""
    if not wanted_places():
        return []
    countries, cities = _place_ids(http)
    if not (countries or cities):
        return []
    stubs: dict[str, Posting] = {}
    read = 0
    for page_index in range(1, MAX_PAGES + 1):
        resp = http.get(QUERY_API, headers=HEADERS, params={
            "timestamp": "0", "countryId": countries, "cityId": cities, "bgIds": "", "productId": "", "categoryId": "",
            "parentCategoryId": "", "attrId": SOCIAL, "keyword": "", "pageIndex": page_index, "pageSize": PAGE_SIZE,
            "language": "zh-cn", "area": "cn"})
        resp.raise_for_status()
        payload = resp.json()
        page = parse(payload)
        read += len(page)
        stubs.update({p.external_id: p for p in page if normalize_city(p.location_raw)})
        if not page or read >= total(payload):
            break
        time.sleep(SLEEP)

    postings, details = [], 0
    for stub in sorted(stubs.values(), key=lambda p: p.posted_at or "", reverse=True):
        if is_known(stub.external_id):
            postings.append(replace(stub, description=None))  # already on the board: not read again
            continue
        if details >= MAX_DETAILS or too_old(stub.posted_at):
            continue  # next run; or too old to keep
        resp = http.get(DETAIL_API, headers=HEADERS,
                        params={"timestamp": "0", "postId": stub.external_id, "language": "zh-cn"})
        resp.raise_for_status()
        postings.append(apply_detail(stub, resp.json()))
        details += 1
        time.sleep(SLEEP)
    return postings
