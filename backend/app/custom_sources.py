"""User-defined custom job sources: careers page URL, RSS/Atom feed, or JSON API.

Each source is strictly isolated to its owner (`user_id`), and jobs it imports carry
`source = "custom:<id>"` and `owner_id = user_id`. All outbound fetches validate
public http(s) URLs with DNS checks and re-validate every redirect target (SSRF protection).
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import sqlite3
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from .collectors import Posting
from .db import now_iso
from .normalize import parse_time

VALID_KINDS = ("url", "rss", "api")
MAX_BYTES = 2_000_000
MAX_REDIRECTS = 5
MAX_ITEMS = 50
_TAG_RE = re.compile(r"<[^>]+>")
_JOB_HINT_RE = re.compile(r"job|career|position|role|opening|vacancy|apply|招聘|岗位|职位|内推", re.I)
_REDIRECT_CODES = {301, 302, 303, 307, 308}


class CustomSourceError(Exception):
    pass


# ---------- SSRF-safe URL validation & fetch ----------
def _is_forbidden_ip(ip_text: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_text)
    except ValueError:
        return True
    if addr.is_loopback or addr.is_private or addr.is_link_local or addr.is_multicast or addr.is_reserved or addr.is_unspecified:
        return True
    return not addr.is_global


def validate_public_url(url: str, *, resolve_dns: bool = True) -> str:
    """Allow only public http(s) URLs. Blocks localhost, local domains, and non-global IPs (including via DNS)."""
    cleaned = str(url or "").strip()
    if not cleaned:
        raise CustomSourceError("URL 不能为空")
    parts = urlsplit(cleaned)
    if parts.scheme.lower() not in ("http", "https"):
        raise CustomSourceError("仅支持 http 或 https 协议")
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise CustomSourceError("URL 缺少有效域名")
    if host in ("localhost", "ip6-localhost", "ip6-loopback") or host.endswith((".localhost", ".local", ".internal")):
        raise CustomSourceError("不允许访问本地或内网地址")
    # Direct IP literal check
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if _is_forbidden_ip(host):
            raise CustomSourceError("不允许访问内网、回环或保留 IP 地址")
        return cleaned

    if resolve_dns:
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise CustomSourceError(f"域名解析失败：{host}") from exc
        if not infos:
            raise CustomSourceError(f"域名无有效解析记录：{host}")
        for info in infos:
            ip = info[4][0]
            if _is_forbidden_ip(ip):
                raise CustomSourceError("目标域名解析到内网或保留地址，已拦截")
    return cleaned


def fetch_safe(http: httpx.Client, url: str, *, max_bytes: int = MAX_BYTES, max_redirects: int = MAX_REDIRECTS,
               resolve_dns: bool = True) -> tuple[str, str]:
    """GET a public URL with manual redirect checks so every hop passes SSRF validation."""
    current = validate_public_url(url, resolve_dns=resolve_dns)
    headers = {"User-Agent": "jdagent-custom-source/1.0"}
    for _ in range(max_redirects + 1):
        resp = http.get(current, headers=headers, follow_redirects=False, timeout=25)
        if resp.status_code in _REDIRECT_CODES:
            loc = resp.headers.get("location")
            if not loc:
                raise CustomSourceError("重定向缺少目标地址")
            current = validate_public_url(urljoin(current, loc), resolve_dns=resolve_dns)
            continue
        if resp.status_code >= 400:
            raise CustomSourceError(f"请求返回 HTTP {resp.status_code}")
        raw = resp.content
        if len(raw) > max_bytes:
            raw = raw[:max_bytes]
        encoding = resp.encoding or "utf-8"
        try:
            text = raw.decode(encoding, errors="replace")
        except LookupError:
            text = raw.decode("utf-8", errors="replace")
        return text, current
    raise CustomSourceError("重定向次数过多")


# ---------- text / mapping helpers ----------
def _strip_html(raw: str | None) -> str:
    if not raw:
        return ""
    text = re.sub(r"<(?:br|p|div|li|tr)[^>]*>", "\n", str(raw), flags=re.I)
    text = unescape(_TAG_RE.sub(" ", text))
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)[:12000]


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _dot_get(obj, path: str):
    if not path:
        return obj
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if 0 <= idx < len(cur) else None
        else:
            return None
    return cur


def _posting(source: str, user_id: int, url: str, company: str, title: str, city: str = "",
             description: str = "", salary: str = "", posted_at: str | None = None,
             raw_id: str | None = None) -> tuple[str, Posting]:
    from .importer import external_id

    eid = (raw_id.strip()[:80] if raw_id and raw_id.strip() else external_id(source, url, company, title))
    return (
        company,
        Posting(
            source=source,
            external_id=f"{eid}@{user_id}",
            title=title[:300],
            url=url[:500] if url else None,
            location_raw=city[:120],
            description=description[:12000],
            salary_raw=salary[:120] or None,
            posted_at=posted_at or None,
        ),
    )


# ---------- parsers ----------
def parse_rss(xml_text: str, *, base_url: str, default_company: str, default_city: str,
              source: str, user_id: int) -> list[tuple[str, Posting]]:
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError as exc:
        raise CustomSourceError(f"RSS/Atom XML 解析失败：{exc}") from exc
    out: list[tuple[str, Posting]] = []
    root_name = _local_tag(root.tag)
    if root_name == "feed":  # Atom
        entries = [el for el in root if _local_tag(el.tag) == "entry"]
        for entry in entries[:MAX_ITEMS]:
            title = link = desc = posted = raw_id = ""
            for child in entry:
                tag = _local_tag(child.tag)
                if tag == "title" and not title:
                    title = (child.text or "").strip()
                elif tag == "link":
                    href = (child.attrib.get("href") or child.text or "").strip()
                    rel = (child.attrib.get("rel") or "alternate").lower()
                    if href and (not link or rel == "alternate"):
                        link = urljoin(base_url, href)
                elif tag in ("content", "summary") and not desc:
                    desc = _strip_html(child.text or "")
                elif tag in ("published", "updated") and not posted:
                    posted = (child.text or "").strip()
                elif tag == "id" and not raw_id:
                    raw_id = (child.text or "").strip()
            if not title:
                continue
            comp, clean_title = _split_company_title(title, default_company)
            out.append(_posting(source, user_id, link or base_url, comp, clean_title, default_city, desc, "", posted, raw_id))
        return out

    # RSS 2.0 / 1.0
    items = [el for el in root.iter() if _local_tag(el.tag) == "item"]
    for item in items[:MAX_ITEMS]:
        title = link = desc = posted = raw_id = ""
        for child in item:
            tag = _local_tag(child.tag)
            if tag == "title" and not title:
                title = (child.text or "").strip()
            elif tag == "link" and not link:
                href = (child.text or "").strip()
                if href:
                    link = urljoin(base_url, href)
            elif tag in ("description", "encoded") and not desc:
                desc = _strip_html(child.text or "")
            elif tag in ("pubdate", "date", "published") and not posted:
                posted = (child.text or "").strip()
            elif tag == "guid" and not raw_id:
                raw_id = (child.text or "").strip()
        if not title:
            continue
        comp, clean_title = _split_company_title(title, default_company)
        out.append(_posting(source, user_id, link or base_url, comp, clean_title, default_city, desc, "", posted, raw_id))
    return out


def _split_company_title(title: str, default_company: str) -> tuple[str, str]:
    if default_company:
        return default_company, title
    for sep in (" - ", " | ", "：", ": "):
        if sep in title:
            left, right = title.split(sep, 1)
            if 1 < len(left.strip()) <= 50 and len(right.strip()) >= 2:
                return left.strip(), right.strip()
    return "未知公司", title


def parse_api(json_text: str, config: dict, *, base_url: str, default_company: str, default_city: str,
              source: str, user_id: int) -> list[tuple[str, Posting]]:
    try:
        data = json.loads(json_text)
    except ValueError as exc:
        raise CustomSourceError(f"JSON API 响应解析失败：{exc}") from exc
    items_path = str(config.get("itemsPath") or "").strip()
    items = _dot_get(data, items_path) if items_path else data
    if not isinstance(items, list):
        raise CustomSourceError("JSON 数据未找到岗位列表（请检查 itemsPath）")
    title_f = str(config.get("titleField") or "title").strip()
    comp_f = str(config.get("companyField") or "company").strip()
    url_f = str(config.get("urlField") or "url").strip()
    city_f = str(config.get("cityField") or "city").strip()
    desc_f = str(config.get("descriptionField") or "description").strip()
    sal_f = str(config.get("salaryField") or "salary").strip()
    date_f = str(config.get("postedAtField") or "posted_at").strip()
    id_f = str(config.get("idField") or "id").strip()

    out: list[tuple[str, Posting]] = []
    for item in items[:MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        title = str(_dot_get(item, title_f) or "").strip()
        if not title:
            continue
        company = str(_dot_get(item, comp_f) or default_company or "未知公司").strip()
        raw_url = str(_dot_get(item, url_f) or "").strip()
        url = urljoin(base_url, raw_url) if raw_url else base_url
        city = str(_dot_get(item, city_f) or default_city or "").strip()
        desc = _strip_html(str(_dot_get(item, desc_f) or ""))
        salary = str(_dot_get(item, sal_f) or "").strip()
        posted = str(_dot_get(item, date_f) or "").strip() or None
        raw_id = str(_dot_get(item, id_f) or "").strip() or None
        out.append(_posting(source, user_id, url, company, title, city, desc, salary, posted, raw_id))
    return out


class _JobLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self._in_script = False
        self._script_is_ld = False
        self._script_buf: list[str] = []
        self.ld_blocks: list[str] = []
        self._in_a = False
        self._href = ""
        self._a_buf: list[str] = []
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag, attrs):
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag.lower() == "script":
            self._in_script = True
            self._script_is_ld = "ld+json" in attr_map.get("type", "").lower()
            self._script_buf = []
        elif tag.lower() == "a":
            self._in_a = True
            self._href = attr_map.get("href", "").strip()
            self._a_buf = []

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._in_script:
            if self._script_is_ld:
                self.ld_blocks.append("".join(self._script_buf))
            self._in_script = False
            self._script_is_ld = False
            self._script_buf = []
        elif tag.lower() == "a" and self._in_a:
            text = re.sub(r"\s+", " ", "".join(self._a_buf)).strip()
            if self._href and text:
                self.links.append((self._href, text))
            self._in_a = False
            self._href = ""
            self._a_buf = []

    def handle_data(self, data):
        if self._in_script and self._script_is_ld:
            self._script_buf.append(data)
        elif self._in_a:
            self._a_buf.append(data)


def _walk_job_postings(obj) -> list[dict]:
    found: list[dict] = []
    if isinstance(obj, list):
        for item in obj:
            found.extend(_walk_job_postings(item))
    elif isinstance(obj, dict):
        t = obj.get("@type")
        if t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t):
            found.append(obj)
        elif "@graph" in obj:
            found.extend(_walk_job_postings(obj["@graph"]))
    return found


def _ld_city(node: dict, fallback: str) -> str:
    loc = node.get("jobLocation")
    if isinstance(loc, list) and loc:
        loc = loc[0]
    if isinstance(loc, dict):
        addr = loc.get("address")
        if isinstance(addr, dict):
            return str(addr.get("addressLocality") or addr.get("addressRegion") or fallback or "").strip()
    return fallback


def parse_html(html_text: str, *, base_url: str, default_company: str, default_city: str,
               source: str, user_id: int) -> list[tuple[str, Posting]]:
    parser = _JobLinkParser()
    parser.feed(html_text)

    out: list[tuple[str, Posting]] = []
    for block in parser.ld_blocks:
        try:
            obj = json.loads(block)
        except ValueError:
            continue
        for node in _walk_job_postings(obj):
            title = str(node.get("title") or "").strip()
            if not title:
                continue
            org = node.get("hiringOrganization")
            company = str((org.get("name") if isinstance(org, dict) else org) or default_company or "未知公司").strip()
            raw_url = str(node.get("url") or "").strip()
            url = urljoin(base_url, raw_url) if raw_url else base_url
            city = _ld_city(node, default_city)
            desc = _strip_html(str(node.get("description") or ""))
            posted = str(node.get("datePosted") or "").strip() or None
            out.append(_posting(source, user_id, url, company, title, city, desc, "", posted))
            if len(out) >= MAX_ITEMS:
                return out
    if out:
        return out

    # Fallback: job-like anchor links
    seen_urls: set[str] = set()
    for href, text in parser.links:
        if href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        abs_url = urljoin(base_url, href)
        if abs_url in seen_urls:
            continue
        if len(text) < 4 or len(text) > 120:
            continue
        if not (_JOB_HINT_RE.search(abs_url) or _JOB_HINT_RE.search(text)):
            continue
        seen_urls.add(abs_url)
        comp, title = _split_company_title(text, default_company)
        out.append(_posting(source, user_id, abs_url, comp, title, default_city, text))
        if len(out) >= MAX_ITEMS:
            break
    return out


# ---------- CRUD ----------
def _serialize_row(r: sqlite3.Row) -> dict:
    try:
        cfg = json.loads(r["config_json"] or "{}")
        if not isinstance(cfg, dict):
            cfg = {}
    except (TypeError, ValueError):
        cfg = {}
    return {
        "id": r["id"],
        "name": r["name"],
        "kind": r["kind"],
        "url": r["url"],
        "companyName": r["company_name"] or "",
        "city": r["city"] or "",
        "config": cfg,
        "intervalHours": r["interval_hours"],
        "enabled": bool(r["enabled"]),
        "lastRunAt": r["last_run_at"],
        "lastStatus": r["last_status"],
        "lastError": r["last_error"],
        "lastCount": r["last_count"] or 0,
    }


def list_custom_sources(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM custom_sources WHERE user_id = ? ORDER BY id DESC",
        (user_id,),
    ).fetchall()
    return [_serialize_row(r) for r in rows]


def get_custom_source_row(conn: sqlite3.Connection, user_id: int, cid: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM custom_sources WHERE id = ? AND user_id = ?", (cid, user_id)).fetchone()


def _clean_config(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    allowed = ("itemsPath", "titleField", "companyField", "urlField", "cityField", "descriptionField",
               "salaryField", "postedAtField", "idField")
    return {k: str(raw[k] or "").strip()[:80] for k in allowed if k in raw and str(raw[k] or "").strip()}


def create_custom_source(conn: sqlite3.Connection, user_id: int, payload: dict, *, resolve_dns: bool = True) -> dict:
    name = str(payload.get("name") or "").strip()[:80]
    kind = str(payload.get("kind") or "").strip().lower()
    if not name:
        raise CustomSourceError("请填写数据源名称")
    if kind not in VALID_KINDS:
        raise CustomSourceError("数据源类型须为 url、rss 或 api")
    url = validate_public_url(payload.get("url") or "", resolve_dns=resolve_dns)
    company_name = str(payload.get("companyName") or "").strip()[:120]
    city = str(payload.get("city") or "").strip()[:60]
    cfg = _clean_config(payload.get("config"))
    try:
        interval = max(1, min(72, int(payload.get("intervalHours") or 6)))
    except (TypeError, ValueError):
        interval = 6
    enabled = 1 if payload.get("enabled", True) is not False else 0
    stamp = now_iso()
    cur = conn.execute(
        """INSERT INTO custom_sources (user_id, name, kind, url, company_name, city, config_json, interval_hours,
                                       enabled, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (user_id, name, kind, url, company_name, city, json.dumps(cfg, ensure_ascii=False), interval, enabled, stamp, stamp),
    )
    conn.commit()
    row = get_custom_source_row(conn, user_id, cur.lastrowid)
    return _serialize_row(row)


def update_custom_source(conn: sqlite3.Connection, user_id: int, cid: int, payload: dict,
                         *, resolve_dns: bool = True) -> dict | None:
    row = get_custom_source_row(conn, user_id, cid)
    if not row:
        return None
    name = str(payload.get("name") if "name" in payload else row["name"]).strip()[:80]
    if not name:
        raise CustomSourceError("数据源名称不能为空")
    kind = str(payload.get("kind") if "kind" in payload else row["kind"]).strip().lower()
    if kind not in VALID_KINDS:
        raise CustomSourceError("数据源类型须为 url、rss 或 api")
    url = validate_public_url(payload.get("url") or "", resolve_dns=resolve_dns) if "url" in payload else row["url"]
    company_name = str(payload.get("companyName") if "companyName" in payload else row["company_name"]).strip()[:120]
    city = str(payload.get("city") if "city" in payload else row["city"]).strip()[:60]
    cfg = _clean_config(payload.get("config")) if "config" in payload else json.loads(row["config_json"] or "{}")
    try:
        interval = max(1, min(72, int(payload.get("intervalHours") if "intervalHours" in payload else row["interval_hours"])))
    except (TypeError, ValueError):
        interval = row["interval_hours"]
    enabled = int(bool(payload["enabled"])) if "enabled" in payload else row["enabled"]
    conn.execute(
        """UPDATE custom_sources
           SET name = ?, kind = ?, url = ?, company_name = ?, city = ?, config_json = ?,
               interval_hours = ?, enabled = ?, updated_at = ?
           WHERE id = ? AND user_id = ?""",
        (name, kind, url, company_name, city, json.dumps(cfg, ensure_ascii=False), interval, enabled, now_iso(), cid, user_id),
    )
    conn.commit()
    return _serialize_row(get_custom_source_row(conn, user_id, cid))


def delete_custom_source(conn: sqlite3.Connection, user_id: int, cid: int) -> bool:
    cur = conn.execute("DELETE FROM custom_sources WHERE id = ? AND user_id = ?", (cid, user_id))
    conn.commit()
    return cur.rowcount > 0


# ---------- execution ----------
def run_custom_source(conn: sqlite3.Connection, row: sqlite3.Row, http: httpx.Client,
                      *, resolve_dns: bool = True) -> dict:
    from .importer import find_company
    from .pipeline import store_postings

    source = f"custom:{row['id']}"
    user_id = row["user_id"]
    stamp = now_iso()
    try:
        text, final_url = fetch_safe(http, row["url"], resolve_dns=resolve_dns)
        cfg = json.loads(row["config_json"] or "{}")
        if row["kind"] == "rss":
            parsed = parse_rss(text, base_url=final_url, default_company=row["company_name"] or "",
                               default_city=row["city"] or "", source=source, user_id=user_id)
        elif row["kind"] == "api":
            parsed = parse_api(text, cfg, base_url=final_url, default_company=row["company_name"] or "",
                               default_city=row["city"] or "", source=source, user_id=user_id)
        else:
            parsed = parse_html(text, base_url=final_url, default_company=row["company_name"] or "",
                                default_city=row["city"] or "", source=source, user_id=user_id)
        new_count = 0
        for comp_name, posting in parsed:
            company = find_company(conn, comp_name)
            counts, _ = store_postings(conn, company, [posting], owner_id=user_id)
            new_count += counts["new"]
        conn.execute(
            """UPDATE custom_sources SET last_run_at = ?, last_status = 'ok', last_error = NULL,
                                         last_count = ?, updated_at = ?
               WHERE id = ?""",
            (stamp, new_count, stamp, row["id"]),
        )
        conn.commit()
        return {"id": row["id"], "name": row["name"], "status": "ok", "parsed": len(parsed), "new": new_count}
    except (CustomSourceError, httpx.HTTPError, ValueError) as exc:
        err = str(exc)[:300]
        conn.execute(
            """UPDATE custom_sources SET last_run_at = ?, last_status = 'error', last_error = ?,
                                         updated_at = ?
               WHERE id = ?""",
            (stamp, err, stamp, row["id"]),
        )
        conn.commit()
        return {"id": row["id"], "name": row["name"], "status": "error", "error": err}


def run_due_custom_sources(conn: sqlite3.Connection, http: httpx.Client,
                           *, now: datetime | None = None, resolve_dns: bool = True) -> dict:
    cur = now or datetime.now(timezone.utc)
    rows = conn.execute("SELECT * FROM custom_sources WHERE enabled = 1 ORDER BY id").fetchall()
    ran: list[dict] = []
    skipped = 0
    for row in rows:
        last = parse_time(row["last_run_at"]) if row["last_run_at"] else None
        wait = timedelta(seconds=max(0, max(1, int(row["interval_hours"] or 6)) * 3600 - 300))
        if last is not None and (cur - last) < wait:
            skipped += 1
            continue
        ran.append(run_custom_source(conn, row, http, resolve_dns=resolve_dns))
    return {"ran": ran, "skipped": skipped, "new": sum(r.get("new", 0) for r in ran)}
