"""Alibaba Group talent site (talent.alibaba.com) 社招/off-campus API:
search:    POST https://talent.alibaba.com/position/search?_csrf={token}
regions:   POST https://talent.alibaba.com/region/search?_csrf={token}
categories POST https://talent.alibaba.com/category/unified/list?_csrf={token}

The portal is an anonymous SPA. A plain GET of a portal page sets the session
cookies and embeds a CSRF token in the HTML (``window.__sysconfig.__token__``);
both are required on the POSTs or the server answers 403. The search body
takes server-side ``regions`` (city codes, comma-joined) and ``categories``
(job-family codes), and every hit already carries its full description and
requirements, so no detail calls are needed. ``channel=group_official_site``
is the experienced-hire (off-campus) board, which keeps campus/intern roles
out. Singapore/Hong Kong postings live on the overseas channel
(``group_overseas_official_site``), which is the same API with English
language codes, so fetch() queries both and de-duplicates by job id.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

import httpx

from ..normalize import wanted_places
from . import Posting

BASE = "https://talent.alibaba.com"
SEARCH_API = BASE + "/position/search"
REGION_API = BASE + "/region/search"
CATEGORY_API = BASE + "/category/unified/list"

CHANNEL = "group_official_site"  # 社招 official site (campus uses another channel)
CHANNEL_OVERSEAS = "group_overseas_official_site"  # en site; overseas roles live here
LANGUAGE = "zh"
# Region codes found by hand (from /region/search, 2026-12), for places whose name the search doesn't resolve. The
# site has no country-level code for KR/MY/AU/NZ, so a country there is its cities. Other places are looked up by
# name: Chinese on the 社招 channel, English on the overseas one.
KNOWN_CODES = {
    "北京": ["110100"], "香港": ["HKG"], "新加坡": ["SINGAPORE"],
    "日本": ["JPN"], "东京": ["JPN"], "大阪": ["JPN"],  # Japan's code covers Tokyo and Osaka
    "韩国": ["KOR11"], "首尔": ["KOR11"],
    "马来西亚": ["MYSKLKLKUL", "MYSPHPHPEN"], "吉隆坡": ["MYSKLKLKUL"], "槟城": ["MYSPHPHPEN"],
    "澳大利亚": ["AUSNSWNSWHBS", "AUSVICVICMEL", "AUSQLDQLDBNE", "AUSACTACTCBR"], "悉尼": ["AUSNSWNSWHBS"],
    "墨尔本": ["AUSVICVICMEL"], "布里斯班": ["AUSQLDQLDBNE"], "堪培拉": ["AUSACTACTCBR"],
    "新西兰": ["NZLAUK", "WELLINGTON"], "奥克兰": ["NZLAUK"], "惠灵顿": ["WELLINGTON"],
}
CATEGORY_NAMES = ["技术类", "数据类"]  # engineering + data/algorithm families
FALLBACK_CATEGORIES = "130,100000120002,538,100000180001,100000200002,100000200003,143,537"
PAGE_SIZE = 100
SLEEP = 0.3

_TOKEN_RE = re.compile(r'__token__\s*:\s*"([0-9a-f-]{36})"')
_HEADERS = {
    "Referer": BASE + "/off-campus/position-list",
    "Content-Type": "application/json",
}


def _iso(ms) -> str | None:
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).isoformat() if ms else None


def parse(payload: dict) -> list[Posting]:
    """Parse one position/search response page."""
    content = payload.get("content") or {}
    postings = []
    for job in content.get("datas") or []:
        parts = [
            (job.get("description") or "").strip(),
            (job.get("requirement") or "").strip(),
        ]
        url = (job.get("positionUrl") or "").strip()
        postings.append(
            Posting(
                source="alibaba",
                external_id=str(job["id"]),
                title=(job.get("name") or "").strip(),
                url=(BASE + url) if url.startswith("/") else (url or None),
                location_raw="; ".join(loc for loc in job.get("workLocations") or [] if loc),
                description="\n\n".join(p for p in parts if p),
                posted_at=_iso(job.get("publishTime") or job.get("modifyTime")),
            )
        )
    return postings


def total(payload: dict) -> int:
    return int((payload.get("content") or {}).get("totalCount") or 0)


def _csrf(http: httpx.Client) -> str:
    """GET the public portal page once; it sets the session cookies and embeds
    the CSRF token the POST endpoints require."""
    resp = http.get(BASE + "/off-campus/position-list", headers={"Referer": BASE + "/"})
    resp.raise_for_status()
    m = _TOKEN_RE.search(resp.text)
    if not m:
        raise RuntimeError("talent.alibaba.com: no __token__ in page source")
    return m.group(1)


def wanted_keys() -> tuple[list[str], list[str], list[str], bool]:
    """For the places someone wants: (Chinese names to look up, English names to look up, codes known already,
    whether all of mainland China is wanted)."""
    zh, en, known, whole_china = [], [], [], False
    for p in wanted_places():
        if p.label == "中国":
            whole_china = True
        elif p.label in KNOWN_CODES:
            known += KNOWN_CODES[p.label]
        elif p.country == "中国":
            zh.append(p.label)
        else:
            en.append(p.en.replace(" SAR", ""))
    return zh, en, list(dict.fromkeys(known)), whole_china


def _region_codes(http: httpx.Client, token: str, keys: list[str], channel: str, language: str) -> list[str]:
    codes = []
    for key in keys:
        code = None
        try:
            resp = http.post(
                REGION_API,
                params={"_csrf": token},
                json={"channel": channel, "language": language, "key": key},
                headers=_HEADERS,
            )
            resp.raise_for_status()
            content = resp.json().get("content") or []
            if content:
                code = str(content[0]["code"])
        except Exception:  # noqa: BLE001 - fall back to known codes
            pass
        if code:
            codes.append(code)
        time.sleep(SLEEP)
    return codes


def _category_codes(http: httpx.Client, token: str) -> str:
    try:
        resp = http.post(
            CATEGORY_API, params={"_csrf": token}, json={"language": LANGUAGE}, headers=_HEADERS
        )
        resp.raise_for_status()
        codes = [
            str(item["code"])
            for item in resp.json().get("content") or []
            if item.get("name") in CATEGORY_NAMES and item.get("code")
        ]
        if codes:
            return ",".join(codes)
    except Exception:  # noqa: BLE001
        pass
    return FALLBACK_CATEGORIES


def _search_channel(
    http: httpx.Client, token: str, channel: str, language: str, regions: list[str], categories: str
) -> list[Posting]:
    body: dict = {
        "channel": channel,
        "language": language,
        "pageIndex": 1,
        "pageSize": PAGE_SIZE,
        "regions": ",".join(regions),
    }
    if categories:
        body["categories"] = categories
    postings: list[Posting] = []
    while True:
        resp = http.post(SEARCH_API, params={"_csrf": token}, json=body, headers=_HEADERS)
        resp.raise_for_status()
        payload = resp.json()
        postings.extend(parse(payload))
        if not postings or len(postings) >= total(payload):
            break
        body["pageIndex"] += 1
        time.sleep(SLEEP)
    return postings


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """Collect off-campus (社招) tech/data postings where someone wants to work, from both the Chinese channel
    (北京, 上海 …) and the overseas English channel (Singapore, Japan …). All of mainland China wanted: the Chinese
    channel with no region filter.

    ``slug`` is ignored: talent.alibaba.com already covers Alibaba Cloud, the
    Qwen/通义 teams and the other groups on one board.
    """
    zh, en, known, whole_china = wanted_keys()
    if not (zh or en or known or whole_china):
        return []
    token = _csrf(http)
    categories = _category_codes(http, token)
    time.sleep(SLEEP)

    postings: list[Posting] = []
    seen: set[str] = set()
    for channel, language, keys in [(CHANNEL, "zh", zh), (CHANNEL_OVERSEAS, "en", en)]:
        regions = list(dict.fromkeys(_region_codes(http, token, keys, channel, language) + known))
        if channel == CHANNEL and whole_china:
            regions = []  # no filter: every 社招 role
        elif not regions:
            continue
        for p in _search_channel(http, token, channel, language, regions, categories):
            if p.external_id not in seen:
                seen.add(p.external_id)
                postings.append(p)
        time.sleep(SLEEP)
    return postings
