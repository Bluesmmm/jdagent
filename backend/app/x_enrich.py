"""Fetch full JD text from external apply/detail links on X jobs so scoring reads the real role, not just a tweet."""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit

import httpx

from .collectors import ashby as ashby_collector
from .collectors.sniff import UA
from .custom_sources import CustomSourceError, _JobLinkParser, _walk_job_postings, validate_public_url
from .db import everyone_regions, now_iso
from .normalize import content_hash, html_to_text, parse_time, wanted_regions
from .pipeline import _pay_in_text
from .places import locate

MARKER = "--- 链接 JD（"
MAX_BYTES = 1_000_000
MAX_ASHBY_BYTES = 4_000_000
MAX_REDIRECTS = 5
TIMEOUT_SECONDS = 15
MIN_JD_CHARS = 200
MAX_JD_CHARS = 60000
RETRY_DAYS = 7
DEFAULT_LIMIT = 50
_REDIRECT_CODES = {301, 302, 303, 307, 308}
_ALLOWED_CT = ("text/html", "application/xhtml+xml", "text/plain", "application/json")
_X_HOSTS = ("x.com", "twitter.com", "t.co")
_LOGIN_HOSTS = ("linkedin.com",)
_GREENHOUSE_RE = re.compile(r"^/([^/]+)/jobs/(\d+)(?:/|$)")
_ASHBY_RE = re.compile(r"^/([^/]+)/([0-9a-fA-F]{8}-[0-9a-fA-F-]{27,})(?:/|$)")
_NOISE_RE = re.compile(
    r"<!--.*?-->|<(script|style|noscript|svg|template|header|footer|nav|aside|form)\b[^>]*>.*?</\1>",
    re.I | re.S,
)
_MAIN_RE = re.compile(r"<main\b[^>]*>(.*?)</main>", re.I | re.S)
_ARTICLE_RE = re.compile(r"<article\b[^>]*>(.*?)</article>", re.I | re.S)
_TITLE_RE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.I | re.S)
_HARD_BLOCK_RE = re.compile(
    r"just a moment|attention required!\s*\|\s*cloudflare|verify you are human|"
    r"checking your browser before accessing|cf-challenge|challenge-platform|ddos-guard",
    re.I,
)
_SOFT_BLOCK_RE = re.compile(
    r"captcha|turnstile|recaptcha|hcaptcha|sign in to continue|log in to apply|"
    r"please sign in|enable javascript to run|you need to enable javascript",
    re.I,
)


@dataclass
class ExtractedJD:
    description: str
    location_raw: str = ""
    remote: bool = False
    salary_raw: str | None = None
    source_url: str = ""


def _host_matches(host: str, suffixes: tuple[str, ...]) -> bool:
    h = (host or "").lower().rstrip(".")
    return any(h == s or h.endswith("." + s) for s in suffixes)


def is_external_job_url(url: str | None) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    parts = urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return False
    return not _host_matches(parts.hostname, _X_HOSTS)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _meta_key(job_id: int) -> str:
    return f"x_enrich:{job_id}"


def _read_state(conn: sqlite3.Connection, job_id: int) -> dict | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (_meta_key(job_id),)).fetchone()
    if not row or not row["value"]:
        return None
    try:
        data = json.loads(row["value"])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _write_state(conn: sqlite3.Connection, job_id: int, url: str, status: str, reason: str = "") -> None:
    payload = json.dumps({"url": url, "status": status, "reason": reason, "at": now_iso()}, ensure_ascii=False)
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_meta_key(job_id), payload),
    )


def _should_skip_cached(state: dict | None, url: str, *, now: datetime, force: bool) -> bool:
    if force or not state or state.get("url") != url:
        return False
    if state.get("status") == "ok":
        return True
    attempted = parse_time(state.get("at"))
    return bool(attempted and now - attempted < timedelta(days=RETRY_DAYS))


def _fetch_url(
    http: httpx.Client,
    url: str,
    *,
    max_bytes: int = MAX_BYTES,
    resolve_dns: bool = True,
    accept: str = "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
) -> tuple[str | None, str, str, str]:
    """GET a public URL with SSRF checks on every redirect hop. Returns (body, content_type, final_url, skip_reason)."""
    current = validate_public_url(url, resolve_dns=resolve_dns)
    headers = {"User-Agent": UA, "Accept": accept}
    for _ in range(MAX_REDIRECTS + 1):
        resp = http.get(current, headers=headers, follow_redirects=False, timeout=TIMEOUT_SECONDS)
        if resp.status_code in _REDIRECT_CODES:
            loc = resp.headers.get("location")
            if not loc:
                return None, "", current, "bad_redirect"
            current = validate_public_url(urljoin(current, loc), resolve_dns=resolve_dns)
            if _host_matches(urlsplit(current).hostname or "", _LOGIN_HOSTS):
                return None, "", current, "login_wall"
            continue
        if resp.status_code >= 400:
            return None, "", current, f"http_{resp.status_code}"
        ct = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if ct and not any(ct == allowed or ct.endswith("+json") for allowed in _ALLOWED_CT):
            return None, ct, current, "unsupported_type"
        raw = resp.content[:max_bytes]
        encoding = resp.encoding or "utf-8"
        try:
            body = raw.decode(encoding, errors="replace")
        except LookupError:
            body = raw.decode("utf-8", errors="replace")
        return body, ct, current, ""
    return None, "", current, "too_many_redirects"


def _greenhouse_api_url(url: str) -> str | None:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host not in ("job-boards.greenhouse.io", "boards.greenhouse.io", "job-boards.eu.greenhouse.io"):
        return None
    m = _GREENHOUSE_RE.match(parts.path)
    if not m:
        return None
    return f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}"


def _ashby_target(url: str) -> tuple[str, str] | None:
    parts = urlsplit(url)
    if (parts.hostname or "").lower() != "jobs.ashbyhq.com":
        return None
    m = _ASHBY_RE.match(parts.path)
    if not m:
        return None
    return m.group(1), m.group(2).lower()


def _fetch_greenhouse_jd(http: httpx.Client, url: str, *, resolve_dns: bool) -> ExtractedJD | None:
    api_url = _greenhouse_api_url(url)
    if not api_url:
        return None
    body, _, final_url, skip = _fetch_url(http, api_url, resolve_dns=resolve_dns, accept="application/json")
    if skip or not body:
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    desc = html_to_text(data.get("content"))
    if len(desc) < MIN_JD_CHARS:
        return None
    loc = ((data.get("location") or {}).get("name") or "").strip()
    return ExtractedJD(description=desc, location_raw=loc, remote="remote" in loc.lower(), source_url=data.get("absolute_url") or url or final_url)


def _fetch_ashby_jd(http: httpx.Client, url: str, *, resolve_dns: bool) -> ExtractedJD | None:
    target = _ashby_target(url)
    if not target:
        return None
    slug, job_id = target
    api_url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
    body, _, _, skip = _fetch_url(http, api_url, max_bytes=MAX_ASHBY_BYTES, resolve_dns=resolve_dns, accept="application/json")
    if skip or not body:
        return None
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    for posting in ashby_collector.parse(payload):
        if posting.external_id.lower() == job_id or job_id in (posting.url or "").lower():
            desc = (posting.description or "").strip()
            if len(desc) < MIN_JD_CHARS:
                return None
            return ExtractedJD(
                description=desc,
                location_raw=posting.location_raw or "",
                remote=bool(posting.remote),
                salary_raw=posting.salary_raw,
                source_url=posting.url or url,
            )
    return None


def _ld_location(node: dict) -> tuple[str, bool]:
    remote = str(node.get("jobLocationType") or "").upper() == "TELECOMMUTE"
    locs = node.get("jobLocation")
    if isinstance(locs, dict):
        locs = [locs]
    parts: list[str] = []
    if isinstance(locs, list):
        for loc in locs:
            if not isinstance(loc, dict):
                continue
            addr = loc.get("address")
            if isinstance(addr, dict):
                city = str(addr.get("addressLocality") or "").strip()
                region = str(addr.get("addressRegion") or "").strip()
                country = addr.get("addressCountry")
                if isinstance(country, dict):
                    country = country.get("name")
                country_str = str(country or "").strip()
                chunk = ", ".join(dict.fromkeys(x for x in (city, region, country_str) if x))
                if chunk and chunk not in parts:
                    parts.append(chunk)
    raw = "; ".join(parts)
    if not remote and "remote" in raw.lower():
        remote = True
    return raw, remote


def _ld_salary(node: dict) -> str | None:
    sal = node.get("baseSalary")
    if not isinstance(sal, dict):
        return None
    currency = str(sal.get("currency") or "").strip()
    val = sal.get("value")
    if isinstance(val, dict):
        lo = val.get("minValue")
        hi = val.get("maxValue")
        unit = str(val.get("unitText") or "").strip()
        if lo is not None and hi is not None:
            return f"{currency} {lo}-{hi} {unit}".strip()
        if lo is not None:
            return f"{currency} {lo} {unit}".strip()
        if val.get("value") is not None:
            return f"{currency} {val['value']} {unit}".strip()
    return None


def _extract_jsonld(html_text: str, page_url: str) -> ExtractedJD | None:
    parser = _JobLinkParser()
    parser.feed(html_text)
    target_path = (urlsplit(page_url).path or "").rstrip("/")
    candidates: list[tuple[int, int, ExtractedJD]] = []
    for block in parser.ld_blocks:
        try:
            obj = json.loads(block)
        except ValueError:
            continue
        for node in _walk_job_postings(obj):
            desc = html_to_text(str(node.get("description") or ""))
            if len(desc) < MIN_JD_CHARS:
                continue
            node_url = str(node.get("url") or "").strip()
            exact = 1 if (target_path and len(target_path) > 4 and target_path in node_url) else 0
            loc_raw, remote = _ld_location(node)
            candidates.append((exact, len(desc), ExtractedJD(
                description=desc, location_raw=loc_raw, remote=remote, salary_raw=_ld_salary(node), source_url=node_url or page_url,
            )))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0][2]


def _extract_body_text(html_text: str) -> str:
    cleaned = _NOISE_RE.sub(" ", html_text)
    for pattern in (_MAIN_RE, _ARTICLE_RE):
        match = pattern.search(cleaned)
        if match:
            text = html_to_text(match.group(1))
            if len(text) >= MIN_JD_CHARS:
                return text
    return html_to_text(cleaned)


def _extract_from_html(html_text: str, page_url: str) -> tuple[ExtractedJD | None, str]:
    title_match = _TITLE_RE.search(html_text)
    title_text = html_to_text(title_match.group(1)) if title_match else ""
    jd = _extract_jsonld(html_text, page_url)
    if jd:
        return jd, ""
    text = _extract_body_text(html_text)
    probe = f"{title_text}\n{text[:1500]}"
    if len(text) < 600 and (_HARD_BLOCK_RE.search(title_text) or _HARD_BLOCK_RE.search(html_text[:4000])):
        return None, "blocked"
    if len(text) < 600 and _SOFT_BLOCK_RE.search(probe):
        return None, "blocked"
    if len(text) < MIN_JD_CHARS:
        return None, "short"
    return ExtractedJD(description=text, source_url=page_url), ""


def extract_jd_from_url(
    http: httpx.Client,
    url: str,
    *,
    resolve_dns: bool = True,
) -> tuple[ExtractedJD | None, str]:
    """Fetch an external job URL safely and return (ExtractedJD, skip_reason)."""
    if not is_external_job_url(url):
        return None, "not_external"
    if _host_matches(urlsplit(url).hostname or "", _LOGIN_HOSTS):
        return None, "login_wall"
    # Fast paths for structured ATS APIs
    if _greenhouse_api_url(url):
        jd = _fetch_greenhouse_jd(http, url, resolve_dns=resolve_dns)
        if jd:
            return jd, ""
    if _ashby_target(url):
        jd = _fetch_ashby_jd(http, url, resolve_dns=resolve_dns)
        if jd:
            return jd, ""

    body, ct, final_url, skip = _fetch_url(http, url, resolve_dns=resolve_dns)
    if skip:
        return None, skip
    if not body:
        return None, "empty"
    if final_url != url:
        if _greenhouse_api_url(final_url):
            jd = _fetch_greenhouse_jd(http, final_url, resolve_dns=resolve_dns)
            if jd:
                return jd, ""
        if _ashby_target(final_url):
            jd = _fetch_ashby_jd(http, final_url, resolve_dns=resolve_dns)
            if jd:
                return jd, ""
    if ct == "application/json" or ct.endswith("+json"):
        return None, "unsupported_type"
    if ct == "text/plain":
        text = body.strip()
        return (ExtractedJD(description=text, source_url=final_url), "") if len(text) >= MIN_JD_CHARS else (None, "short")
    return _extract_from_html(body, final_url)


def enrich_x_jobs(
    conn: sqlite3.Connection,
    http: httpx.Client,
    *,
    limit: int = DEFAULT_LIMIT,
    force: bool = False,
    resolve_dns: bool = True,
    job_ids: list[int] | None = None,
) -> dict:
    """Enrich open source='x' jobs that link to external pages, recomputing content_hash so score_pending re-scores them."""
    sql = """SELECT id, title, city, country, location_raw, remote, apply_url, description, salary_raw
             FROM jobs WHERE source = 'x' AND status = 'open' AND apply_url IS NOT NULL AND apply_url != ''"""
    params: list = []
    if job_ids:
        sql += f" AND id IN ({','.join('?' * len(job_ids))})"
        params.extend(job_ids)
    sql += " ORDER BY first_seen_at DESC, id DESC"
    rows = conn.execute(sql, params).fetchall()

    now = datetime.now(timezone.utc)
    wanted = wanted_regions() or everyone_regions(conn)
    summary = {"checked": 0, "updated": 0, "city_filled": 0, "skipped": 0, "reasons": {}, "updated_ids": []}

    def bump(reason: str) -> None:
        summary["skipped"] += 1
        summary["reasons"][reason] = summary["reasons"].get(reason, 0) + 1

    for row in rows:
        if limit and summary["checked"] >= limit:
            break
        url = (row["apply_url"] or "").strip()
        if not is_external_job_url(url):
            continue
        existing_desc = row["description"] or ""
        if not force and MARKER in existing_desc:
            continue
        state = _read_state(conn, row["id"])
        if _should_skip_cached(state, url, now=now, force=force):
            continue
        summary["checked"] += 1
        try:
            jd, skip_reason = extract_jd_from_url(http, url, resolve_dns=resolve_dns)
        except CustomSourceError as exc:
            msg = str(exc)
            reason = "ssrf_blocked" if ("内网" in msg or "本地" in msg or "协议" in msg or "保留" in msg) else "bad_url"
            _write_state(conn, row["id"], url, "error", reason)
            conn.commit()
            bump(reason)
            continue
        except (httpx.HTTPError, ValueError):
            _write_state(conn, row["id"], url, "error", "fetch_error")
            conn.commit()
            bump("fetch_error")
            continue

        if skip_reason or not jd:
            _write_state(conn, row["id"], url, "skip", skip_reason or "empty")
            conn.commit()
            bump(skip_reason or "empty")
            continue

        jd_text = jd.description.strip()[:MAX_JD_CHARS]
        if len(jd_text) < MIN_JD_CHARS:
            _write_state(conn, row["id"], url, "skip", "short")
            conn.commit()
            bump("short")
            continue
        base_desc = existing_desc.split(f"\n\n{MARKER}", 1)[0].rstrip() if force and MARKER in existing_desc else existing_desc.rstrip()
        if _norm_ws(jd_text[:200]) and _norm_ws(jd_text[:200]) in _norm_ws(base_desc):
            _write_state(conn, row["id"], url, "skip", "redundant")
            conn.commit()
            bump("redundant")
            continue

        domain = (urlsplit(jd.source_url or url).hostname or urlsplit(url).hostname or "").lower().removeprefix("www.")
        new_desc = f"{base_desc}\n\n{MARKER}{domain}）---\n{jd_text}" if base_desc else f"{MARKER}{domain}）---\n{jd_text}"

        new_city, new_country, new_loc = row["city"], row["country"], row["location_raw"]
        city_filled = False
        if not new_city and jd.location_raw:
            cand_city, cand_country = locate(jd.location_raw, wanted)
            if cand_city:
                new_city, new_country, new_loc = cand_city, cand_country, jd.location_raw[:200]
                city_filled = True
            elif not new_loc:
                new_loc = jd.location_raw[:200]
        new_remote = int(bool(row["remote"]) or bool(jd.remote))
        new_salary = row["salary_raw"] or jd.salary_raw or _pay_in_text(new_desc, new_city, new_country)
        new_hash = content_hash(row["title"], new_loc, new_desc, new_salary)

        conn.execute(
            """UPDATE jobs SET description = ?, location_raw = ?, city = ?, country = ?, remote = ?,
                               salary_raw = ?, content_hash = ? WHERE id = ?""",
            (new_desc, new_loc, new_city, new_country, new_remote, new_salary, new_hash, row["id"]),
        )
        _write_state(conn, row["id"], url, "ok", domain)
        conn.commit()
        summary["updated"] += 1
        summary["updated_ids"].append(row["id"])
        if city_filled:
            summary["city_filled"] += 1

    return summary
