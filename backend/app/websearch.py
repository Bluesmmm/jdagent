"""Web search (GLM's), counted in the ledger like every other paid call. It knows Chinese-language sources best."""
from __future__ import annotations

import sqlite3
import time
from urllib.parse import urlparse

import httpx

from .db import now_iso

SEARCH_URL = "https://open.bigmodel.cn/api/paas/v4/web_search"
SEARCH_ENGINE = "search_pro"
SEARCH_COST_CNY = 0.03


def search(conn: sqlite3.Connection, http: httpx.Client, key: str | None, query: str, *, recency: str = "oneMonth",
           domain: str | None = None, long: bool = False, purpose: str = "web_search", user_id: int | None = None) -> list[dict]:
    """[{title, url, site, snippet, date}]; [] when it fails or no key is set up. `domain`: only pages of one site.
    `long`: as much of each page as the search gives, rather than a few lines."""
    if not key:
        return []
    body = {"search_engine": SEARCH_ENGINE, "search_query": query, "count": 10, "search_recency_filter": recency,
            "content_size": "high" if long else "medium"}
    if domain:
        body["search_domain_filter"] = domain
    started = time.monotonic()

    def log(error: str | None) -> None:
        conn.execute("""INSERT INTO llm_calls (purpose, model, ok, error, cost_cny, latency_ms, created_at, user_id)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                     (purpose, SEARCH_ENGINE, 0 if error else 1, error, None if error else SEARCH_COST_CNY,
                      int((time.monotonic() - started) * 1000), now_iso(), user_id))
        conn.commit()

    try:
        resp = http.post(SEARCH_URL, headers={"Authorization": f"Bearer {key}"}, timeout=60, json=body)
        data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log(str(exc))
        return []
    if resp.status_code != 200 or data.get("error"):
        log(f"HTTP {resp.status_code}: {data.get('error')}")
        return []
    log(None)
    found = [{"title": r.get("title") or "", "url": r.get("link") or "", "site": r.get("media") or "",
              "snippet": (r.get("content") or "")[:1500 if long else 400], "date": r.get("publish_date") or ""}
             for r in data.get("search_result") or [] if r.get("link")]
    if domain:
        found = [f for f in found if (urlparse(f["url"]).hostname or "").endswith(domain)]
    return found
