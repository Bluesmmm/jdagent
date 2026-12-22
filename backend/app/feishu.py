"""Feishu Bitable (多维表格) client using a base authorization code (PersonalBaseToken, starts with "pt-").

The code is generated inside one base, so it only reaches that base. Same REST paths as the open platform,
on base-api.feishu.cn (this is what Feishu's official @lark-base-open/node-sdk does).
"""
from __future__ import annotations

import re
import time

import httpx

BASE_URL = "https://base-api.feishu.cn/open-apis/bitable/v1/apps/{app}"


class FeishuError(Exception):
    pass


def app_token_from_url(url: str) -> str | None:
    """`https://xxx.feishu.cn/base/Bascn...?table=tbl...` -> `Bascn...`"""
    m = re.search(r"/base/([A-Za-z0-9]+)", url or "")
    return m.group(1) if m else None


def cell_text(value) -> str:
    """Flatten a Bitable cell (text runs, links, options, people) to plain text."""
    if value is None:
        return ""
    if isinstance(value, (str, int, float)):
        return str(value)
    if isinstance(value, dict):
        for key in ("text", "link", "name", "value"):
            if value.get(key):
                return cell_text(value[key])
        return ""
    if isinstance(value, list):
        return "".join(cell_text(v) for v in value) if all(isinstance(v, dict) and "text" in v for v in value) \
            else "、".join(t for t in (cell_text(v) for v in value) if t)
    return str(value)


def cell_url(value) -> str:
    if isinstance(value, dict) and value.get("link"):
        return value["link"]
    if isinstance(value, list):
        for v in value:
            url = cell_url(v)
            if url:
                return url
    text = cell_text(value)
    m = re.search(r"https?://\S+", text)
    return m.group(0) if m else ""


class FeishuBase:
    def __init__(self, http: httpx.Client, app_token: str, personal_token: str):
        self.http = http
        self.base = BASE_URL.format(app=app_token)
        self.headers = {"Authorization": f"Bearer {personal_token}", "Content-Type": "application/json; charset=utf-8"}

    def _call(self, method: str, path: str, **kw) -> dict:
        for attempt in range(3):
            resp = self.http.request(method, f"{self.base}{path}", headers=self.headers, timeout=30, **kw)
            if resp.status_code == 429 or resp.status_code >= 500:
                time.sleep(1 + attempt * 2)
                continue
            data = resp.json()
            if data.get("code") != 0:
                raise FeishuError(f"{data.get('code')}: {data.get('msg')}")
            return data.get("data") or {}
        raise FeishuError(f"HTTP {resp.status_code}")

    def _paged(self, path: str, params: dict | None = None) -> list[dict]:
        items, token = [], None
        while True:
            query = dict(params or {}, page_size=500 if "records" in path else 100)
            if token:
                query["page_token"] = token
            data = self._call("GET", path, params=query)
            items += data.get("items") or []
            if not data.get("has_more"):
                return items
            token = data.get("page_token")

    def tables(self) -> list[dict]:
        return self._paged("/tables")

    def fields(self, table_id: str) -> list[dict]:
        return self._paged(f"/tables/{table_id}/fields")

    def records(self, table_id: str) -> list[dict]:
        return self._paged(f"/tables/{table_id}/records")

    def create_field(self, table_id: str, name: str, field_type: int = 1) -> dict:
        """field_type: 1 text, 2 number, 3 single select, 5 date, 15 url."""
        return self._call("POST", f"/tables/{table_id}/fields", json={"field_name": name, "type": field_type})

    def create_records(self, table_id: str, rows: list[dict]) -> list[dict]:
        created = []
        for i in range(0, len(rows), 500):
            data = self._call("POST", f"/tables/{table_id}/records/batch_create",
                              json={"records": [{"fields": r} for r in rows[i:i + 500]]})
            created += data.get("records") or []
        return created
