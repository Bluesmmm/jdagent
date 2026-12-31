"""Runtime configuration for existing sources (shared and per-account), company careers list CRUD,
and admin-only platform settings (Feishu Bitable, X API, schedules, retention)."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from .config import Settings
from .db import now_iso
from .normalize import parse_time

SHARED_USER_ID = 0
SHARED_SOURCES = ("web", "x")
LOGIN_SOURCES = ("boss", "maimai", "linkedin", "xhs", "1p3a")
PLATFORM_KEY = "platform_config"
_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

DEFAULT_PLATFORM: dict = {
    "feishuApp": "",
    "feishuTable": "",
    "xMaxPerQuery": 100,
    "xIntervalHours": 6,
    "careersIntervalHours": 3,
    "agentTimes": ["09:30", "15:30"],
    "agentDefaultMaxOpen": 10,
    "hideRetentionDays": 3,
    "jobMaxAgeDays": 21,
    "memoryEnabled": True,
    "memoryMaxLines": 200,
    "memoryMaxBytes": 25600,
    "memoryIdleSeconds": 300,
    "memoryTtlDays": 45,
    "memoryScoringMaxChars": 800,
    "memoryDiscoveryMaxChars": 800,
    "memoryBehaviorEnabled": True,
    "memoryBehaviorSemanticEnabled": True,
    "chatCompactEnabled": True,
    "chatCompactKeepTurns": 4,
    "chatCompactSoftChars": 18000,
    "chatCompactSwitchChars": 32000,
    "chatCompactHardChars": 50000,
    "chatCompactLargeDocChars": 10000,
    "chatCompactSummaryMaxChars": 1500,
}

CHAT_COMPACT_ORDER_ERROR = "上下文压缩阈值须满足：后台预压字符数 <= 静默切换字符数 <= 强制补压字符数"

CHAT_COMPACT_INT_BOUNDS = (
    ("chatCompactKeepTurns", 2, 10),
    ("chatCompactSoftChars", 6000, 60000),
    ("chatCompactSwitchChars", 10000, 90000),
    ("chatCompactHardChars", 15000, 120000),
    ("chatCompactLargeDocChars", 4000, 30000),
    ("chatCompactSummaryMaxChars", 500, 4000),
)

SECRET_FIELDS = ("feishuToken", "xBearerToken")


def _clamp_int(val, default: int, lo: int, hi: int) -> int:
    if isinstance(val, bool):
        return default
    try:
        num = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


def _parse_int_strict(key: str, val) -> int:
    if isinstance(val, bool):
        raise ValueError(f"{key} 须为整数，不能为布尔值")
    if isinstance(val, float) and not val.is_integer():
        raise ValueError(f"{key} 须为整数")
    try:
        return int(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} 须为整数") from exc


def _clean_str_list(raw, *, max_items: int = 20, max_len: int = 120) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[,，\n;；]+", raw)
    elif isinstance(raw, list):
        parts = [str(x or "") for x in raw]
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        s = p.strip()[:max_len]
        if s and s.lower() not in seen:
            out.append(s)
            seen.add(s.lower())
        if len(out) >= max_items:
            break
    return out


def _read_raw_platform(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (PLATFORM_KEY,)).fetchone()
    if not row or not row["value"]:
        return {}
    try:
        data = json.loads(row["value"])
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _write_raw_platform(conn: sqlite3.Connection, data: dict) -> None:
    conn.execute(
        """INSERT INTO meta (key, value) VALUES (?, ?)
           ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
        (PLATFORM_KEY, json.dumps(data, ensure_ascii=False)),
    )
    conn.commit()


def _mask_secret(db_val: str | None, env_val: str | None) -> dict:
    if db_val:
        val, src = db_val, "db"
    elif env_val:
        val, src = env_val, "env"
    else:
        return {"configured": False, "source": "none", "masked": ""}
    masked = ("••••" + val[-4:]) if len(val) > 4 else "••••"
    return {"configured": True, "source": src, "masked": masked}


def _clean_times(raw, default: list[str]) -> list[str]:
    items = _clean_str_list(raw, max_items=4, max_len=5)
    valid = [t for t in items if _TIME_RE.match(t)]
    return sorted(set(valid)) or list(default)


def get_platform_config(conn: sqlite3.Connection, settings: Settings) -> dict:
    """Admin view of platform configuration. Secrets are NEVER returned in plaintext."""
    raw = _read_raw_platform(conn)
    db_app = str(raw.get("feishuApp") or "").strip()
    db_table = str(raw.get("feishuTable") or "").strip()
    env_app = str(settings.feishu_app or "").strip()
    env_table = str(settings.feishu_table or "").strip()
    return {
        "feishuApp": db_app or env_app,
        "feishuAppSource": "db" if db_app else ("env" if env_app else "none"),
        "feishuTable": db_table or env_table,
        "feishuTableSource": "db" if db_table else ("env" if env_table else "none"),
        "xMaxPerQuery": _clamp_int(raw.get("xMaxPerQuery"), DEFAULT_PLATFORM["xMaxPerQuery"], 10, 100),
        "xIntervalHours": _clamp_int(raw.get("xIntervalHours"), DEFAULT_PLATFORM["xIntervalHours"], 1, 72),
        "careersIntervalHours": _clamp_int(raw.get("careersIntervalHours"), DEFAULT_PLATFORM["careersIntervalHours"], 1, 72),
        "agentTimes": _clean_times(raw.get("agentTimes"), DEFAULT_PLATFORM["agentTimes"]),
        "agentDefaultMaxOpen": _clamp_int(raw.get("agentDefaultMaxOpen"), DEFAULT_PLATFORM["agentDefaultMaxOpen"], 1, 30),
        "hideRetentionDays": _clamp_int(raw.get("hideRetentionDays"), DEFAULT_PLATFORM["hideRetentionDays"], 1, 90),
        "jobMaxAgeDays": _clamp_int(raw.get("jobMaxAgeDays"), DEFAULT_PLATFORM["jobMaxAgeDays"], 7, 90),
        **memory_config(conn, raw),
        **memory_behavior_config(conn, raw),
        **chat_compact_config(conn, raw),
        "secrets": {
            "feishuToken": _mask_secret(raw.get("feishuToken") or None, settings.feishu_token),
            "xBearerToken": _mask_secret(raw.get("xBearerToken") or None, settings.x_bearer_token),
        },
        "cronNote": "后台任务由外部 cron 按固定周期唤醒（官网每 3 小时、X 与登录站点每日 09:30 / 15:30 SGT）；"
                    "间隔配置用于节流或跳过未到期的唤醒，不会缩短 cron 本身的触发周期。",
    }


def save_platform_config(conn: sqlite3.Connection, settings: Settings, payload: dict) -> dict:
    """Persist platform settings. Empty secret strings keep the existing DB value unless explicit clear flags are set."""
    raw = _read_raw_platform(conn)
    if "feishuApp" in payload and payload["feishuApp"] is not None:
        raw["feishuApp"] = str(payload.get("feishuApp") or "").strip()[:160]
    if "feishuTable" in payload and payload["feishuTable"] is not None:
        raw["feishuTable"] = str(payload.get("feishuTable") or "").strip()[:160]
    for key, lo, hi in (
        ("xMaxPerQuery", 10, 100),
        ("xIntervalHours", 1, 72),
        ("careersIntervalHours", 1, 72),
        ("agentDefaultMaxOpen", 1, 30),
        ("hideRetentionDays", 1, 90),
        ("jobMaxAgeDays", 7, 90),
    ):
        if key in payload and payload[key] is not None:
            raw[key] = max(lo, min(hi, _parse_int_strict(key, payload[key])))
    if "agentTimes" in payload and payload["agentTimes"] is not None:
        raw["agentTimes"] = _clean_times(payload.get("agentTimes"), DEFAULT_PLATFORM["agentTimes"])
    if "memoryEnabled" in payload and payload["memoryEnabled"] is not None and isinstance(payload.get("memoryEnabled"), bool):
        raw["memoryEnabled"] = payload["memoryEnabled"]
    for key in ("memoryBehaviorEnabled", "memoryBehaviorSemanticEnabled"):
        if key in payload and payload[key] is not None and isinstance(payload[key], bool):
            raw[key] = payload[key]
    for key, lo, hi in (
        ("memoryMaxLines", 50, 200),
        ("memoryMaxBytes", 4096, 25600),
        ("memoryIdleSeconds", 60, 3600),
        ("memoryTtlDays", 7, 180),
        ("memoryScoringMaxChars", 200, 4000),
        ("memoryDiscoveryMaxChars", 200, 4000),
    ):
        if key in payload and payload[key] is not None:
            raw[key] = max(lo, min(hi, _parse_int_strict(key, payload[key])))

    # Parse compaction integers (rejecting bools) and validate cross-field order BEFORE single-field clamping.
    if "chatCompactEnabled" in payload and payload["chatCompactEnabled"] is not None and isinstance(payload["chatCompactEnabled"], bool):
        raw["chatCompactEnabled"] = payload["chatCompactEnabled"]
    parsed_compact: dict[str, int] = {}
    for key, _lo, _hi in CHAT_COMPACT_INT_BOUNDS:
        if key in payload and payload[key] is not None:
            parsed_compact[key] = _parse_int_strict(key, payload[key])
    if parsed_compact:
        cur_compact = chat_compact_config(conn, raw)
        raw_soft = parsed_compact.get("chatCompactSoftChars", cur_compact["chatCompactSoftChars"])
        raw_switch = parsed_compact.get("chatCompactSwitchChars", cur_compact["chatCompactSwitchChars"])
        raw_hard = parsed_compact.get("chatCompactHardChars", cur_compact["chatCompactHardChars"])
        if not (raw_soft <= raw_switch <= raw_hard):
            raise ValueError(CHAT_COMPACT_ORDER_ERROR)
        for key, lo, hi in CHAT_COMPACT_INT_BOUNDS:
            if key in parsed_compact:
                raw[key] = max(lo, min(hi, parsed_compact[key]))

    if payload.get("clearFeishuToken") is True:
        raw.pop("feishuToken", None)
    elif isinstance(payload.get("feishuToken"), str) and payload["feishuToken"].strip():
        raw["feishuToken"] = payload["feishuToken"].strip()[:512]

    if payload.get("clearXBearerToken") is True:
        raw.pop("xBearerToken", None)
    elif isinstance(payload.get("xBearerToken"), str) and payload["xBearerToken"].strip():
        raw["xBearerToken"] = payload["xBearerToken"].strip()[:512]

    _write_raw_platform(conn, raw)
    return get_platform_config(conn, settings)


def effective_x_token(conn: sqlite3.Connection | None, settings: Settings) -> str | None:
    if conn is not None:
        token = str(_read_raw_platform(conn).get("xBearerToken") or "").strip()
        if token:
            return token
    return (settings.x_bearer_token or "").strip() or None


def effective_feishu(conn: sqlite3.Connection | None, settings: Settings) -> tuple[str, str, str] | None:
    """Return (app_token, base_token, table_id) preferring DB overrides, or None if incomplete."""
    raw = _read_raw_platform(conn) if conn is not None else {}
    app = str(raw.get("feishuApp") or "").strip() or (settings.feishu_app or "").strip()
    token = str(raw.get("feishuToken") or "").strip() or (settings.feishu_token or "").strip()
    table = str(raw.get("feishuTable") or "").strip() or (settings.feishu_table or "").strip()
    if not (app and token and table):
        return None
    return app, token, table


def hide_retention_days(conn: sqlite3.Connection) -> int:
    raw = _read_raw_platform(conn)
    return _clamp_int(raw.get("hideRetentionDays"), DEFAULT_PLATFORM["hideRetentionDays"], 1, 90)


def job_max_age_days(conn: sqlite3.Connection) -> int:
    raw = _read_raw_platform(conn)
    return _clamp_int(raw.get("jobMaxAgeDays"), DEFAULT_PLATFORM["jobMaxAgeDays"], 7, 90)


def agent_default_max_open(conn: sqlite3.Connection) -> int:
    raw = _read_raw_platform(conn)
    return _clamp_int(raw.get("agentDefaultMaxOpen"), DEFAULT_PLATFORM["agentDefaultMaxOpen"], 1, 30)


def memory_config(conn: sqlite3.Connection, raw: dict | None = None) -> dict:
    """Platform-level soft memory settings with safe defaults and range clamping."""
    data = _read_raw_platform(conn) if raw is None else raw
    enabled = data.get("memoryEnabled")
    return {
        "memoryEnabled": bool(enabled) if isinstance(enabled, bool) else DEFAULT_PLATFORM["memoryEnabled"],
        "memoryMaxLines": _clamp_int(data.get("memoryMaxLines"), DEFAULT_PLATFORM["memoryMaxLines"], 50, 200),
        "memoryMaxBytes": _clamp_int(data.get("memoryMaxBytes"), DEFAULT_PLATFORM["memoryMaxBytes"], 4096, 25600),
        "memoryIdleSeconds": _clamp_int(data.get("memoryIdleSeconds"), DEFAULT_PLATFORM["memoryIdleSeconds"], 60, 3600),
        "memoryTtlDays": _clamp_int(data.get("memoryTtlDays"), DEFAULT_PLATFORM["memoryTtlDays"], 7, 180),
        "memoryScoringMaxChars": _clamp_int(data.get("memoryScoringMaxChars"), DEFAULT_PLATFORM["memoryScoringMaxChars"], 200, 4000),
        "memoryDiscoveryMaxChars": _clamp_int(data.get("memoryDiscoveryMaxChars"), DEFAULT_PLATFORM["memoryDiscoveryMaxChars"], 200, 4000),
    }


def memory_behavior_config(conn: sqlite3.Connection, raw: dict | None = None) -> dict[str, bool]:
    """Platform-level Phase 2 behavior memory switches with strict boolean checks and True defaults."""
    data = _read_raw_platform(conn) if raw is None else raw
    beh = data.get("memoryBehaviorEnabled")
    sem = data.get("memoryBehaviorSemanticEnabled")
    return {
        "memoryBehaviorEnabled": bool(beh) if isinstance(beh, bool) else DEFAULT_PLATFORM["memoryBehaviorEnabled"],
        "memoryBehaviorSemanticEnabled": bool(sem) if isinstance(sem, bool) else DEFAULT_PLATFORM["memoryBehaviorSemanticEnabled"],
    }


def chat_compact_config(conn: sqlite3.Connection, raw: dict | None = None) -> dict:
    """Platform-level Ask Me context compaction settings with safe defaults and range clamping."""
    data = _read_raw_platform(conn) if raw is None else raw
    enabled = data.get("chatCompactEnabled")
    return {
        "chatCompactEnabled": bool(enabled) if isinstance(enabled, bool) else DEFAULT_PLATFORM["chatCompactEnabled"],
        **{
            key: _clamp_int(data.get(key), DEFAULT_PLATFORM[key], lo, hi)
            for key, lo, hi in CHAT_COMPACT_INT_BOUNDS
        },
    }


def agent_times_label(conn: sqlite3.Connection | None) -> str:
    if conn is None:
        return "9:30、15:30"
    raw = _read_raw_platform(conn)
    times = _clean_times(raw.get("agentTimes"), DEFAULT_PLATFORM["agentTimes"])
    return "、".join(f"{int(t.split(':')[0])}:{t.split(':')[1]}" for t in times)


# ---------- per-source config (source_configs) ----------
def _read_source_row(conn: sqlite3.Connection, user_id: int, source_key: str) -> dict:
    row = conn.execute(
        "SELECT config_json FROM source_configs WHERE user_id = ? AND source_key = ?",
        (user_id, source_key),
    ).fetchone()
    if not row or not row["config_json"]:
        return {}
    try:
        data = json.loads(row["config_json"])
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _write_source_row(conn: sqlite3.Connection, user_id: int, source_key: str, data: dict) -> None:
    conn.execute(
        """INSERT INTO source_configs (user_id, source_key, config_json, updated_at)
           VALUES (?, ?, ?, ?)
           ON CONFLICT (user_id, source_key)
           DO UPDATE SET config_json = excluded.config_json, updated_at = excluded.updated_at""",
        (user_id, source_key, json.dumps(data, ensure_ascii=False), now_iso()),
    )
    conn.commit()


def get_source_config(conn: sqlite3.Connection, user_id: int, source_key: str, settings: Settings | None = None) -> dict:
    """Normalized configuration for one source. Use user_id = 0 for shared sources ('web', 'x')."""
    if source_key == "web":
        raw = _read_source_row(conn, SHARED_USER_ID, "web")
        plat = _read_raw_platform(conn)
        default_interval = _clamp_int(plat.get("careersIntervalHours"), DEFAULT_PLATFORM["careersIntervalHours"], 1, 72)
        default_age = _clamp_int(plat.get("jobMaxAgeDays"), DEFAULT_PLATFORM["jobMaxAgeDays"], 7, 90)
        return {
            "key": "web",
            "intervalHours": _clamp_int(raw.get("intervalHours"), default_interval, 1, 72),
            "jobMaxAgeDays": _clamp_int(raw.get("jobMaxAgeDays"), default_age, 7, 90),
            "timeoutSeconds": _clamp_int(raw.get("timeoutSeconds"), 30, 10, 60),
        }
    if source_key == "x":
        raw = _read_source_row(conn, SHARED_USER_ID, "x")
        plat = _read_raw_platform(conn)
        default_max = _clamp_int(plat.get("xMaxPerQuery"), DEFAULT_PLATFORM["xMaxPerQuery"], 10, 100)
        default_interval = _clamp_int(plat.get("xIntervalHours"), DEFAULT_PLATFORM["xIntervalHours"], 1, 72)
        return {
            "key": "x",
            "maxPerQuery": _clamp_int(raw.get("maxPerQuery"), default_max, 10, 100),
            "intervalHours": _clamp_int(raw.get("intervalHours"), default_interval, 1, 72),
            "includeHiringEn": raw.get("includeHiringEn", True) is not False,
            "includeHiringCn": raw.get("includeHiringCn", True) is not False,
            "extraQueries": _clean_str_list(raw.get("extraQueries"), max_items=10, max_len=240),
            "tokenConfigured": bool(effective_x_token(conn, settings)) if settings else False,
        }
    if source_key in LOGIN_SOURCES:
        from .agent import LINKEDIN_PER_LOOK, MAIMAI_PAGES, SITES

        site = SITES[source_key]
        raw = _read_source_row(conn, user_id, source_key)
        default_open = agent_default_max_open(conn)
        out = {
            "key": source_key,
            "keywords": _clean_str_list(raw.get("keywords"), max_items=12, max_len=40),
            "cities": _clean_str_list(raw.get("cities"), max_items=15, max_len=40),
            "maxOpen": _clamp_int(raw.get("maxOpen"), default_open if default_open else site["max_open"], 1, 30),
            "pauseSeconds": _clamp_int(raw.get("pauseSeconds"), site["pause"], 10, 180),
        }
        if source_key == "maimai":
            out["maimaiPages"] = _clamp_int(raw.get("maimaiPages"), MAIMAI_PAGES, 1, 20)
        if source_key == "linkedin":
            out["linkedinPerLook"] = _clamp_int(raw.get("linkedinPerLook"), LINKEDIN_PER_LOOK, 1, 10)
        return out
    raise ValueError(f"unsupported source key: {source_key}")


def save_source_config(conn: sqlite3.Connection, user_id: int, source_key: str, payload: dict,
                       settings: Settings | None = None) -> dict:
    if source_key == "web":
        cur = get_source_config(conn, SHARED_USER_ID, "web", settings)
        data = {
            "intervalHours": _clamp_int(payload.get("intervalHours"), cur["intervalHours"], 1, 72),
            "jobMaxAgeDays": _clamp_int(payload.get("jobMaxAgeDays"), cur["jobMaxAgeDays"], 7, 90),
            "timeoutSeconds": _clamp_int(payload.get("timeoutSeconds"), cur["timeoutSeconds"], 10, 60),
        }
        _write_source_row(conn, SHARED_USER_ID, "web", data)
        return get_source_config(conn, SHARED_USER_ID, "web", settings)
    if source_key == "x":
        cur = get_source_config(conn, SHARED_USER_ID, "x", settings)
        data = {
            "maxPerQuery": _clamp_int(payload.get("maxPerQuery"), cur["maxPerQuery"], 10, 100),
            "intervalHours": _clamp_int(payload.get("intervalHours"), cur["intervalHours"], 1, 72),
            "includeHiringEn": bool(payload.get("includeHiringEn", cur["includeHiringEn"])),
            "includeHiringCn": bool(payload.get("includeHiringCn", cur["includeHiringCn"])),
            "extraQueries": _clean_str_list(payload.get("extraQueries", cur["extraQueries"]), max_items=10, max_len=240),
        }
        _write_source_row(conn, SHARED_USER_ID, "x", data)
        return get_source_config(conn, SHARED_USER_ID, "x", settings)
    if source_key in LOGIN_SOURCES:
        cur = get_source_config(conn, user_id, source_key, settings)
        data = {
            "keywords": _clean_str_list(payload.get("keywords", cur["keywords"]), max_items=12, max_len=40),
            "cities": _clean_str_list(payload.get("cities", cur["cities"]), max_items=15, max_len=40),
            "maxOpen": _clamp_int(payload.get("maxOpen"), cur["maxOpen"], 1, 30),
            "pauseSeconds": _clamp_int(payload.get("pauseSeconds"), cur["pauseSeconds"], 10, 180),
        }
        if source_key == "maimai":
            data["maimaiPages"] = _clamp_int(payload.get("maimaiPages"), cur["maimaiPages"], 1, 20)
        if source_key == "linkedin":
            data["linkedinPerLook"] = _clamp_int(payload.get("linkedinPerLook"), cur["linkedinPerLook"], 1, 10)
        _write_source_row(conn, user_id, source_key, data)
        return get_source_config(conn, user_id, source_key, settings)
    raise ValueError(f"unsupported source key: {source_key}")


def effective_web_config(conn: sqlite3.Connection, settings: Settings | None = None) -> dict:
    return get_source_config(conn, SHARED_USER_ID, "web", settings)


def effective_x_config(conn: sqlite3.Connection, settings: Settings | None = None) -> dict:
    return get_source_config(conn, SHARED_USER_ID, "x", settings)


def login_override(conn: sqlite3.Connection | None, user_id: int | None, source_key: str) -> dict:
    """Raw saved override dict for a personal login site (empty dict if none)."""
    if conn is None or not user_id or source_key not in LOGIN_SOURCES:
        return {}
    return _read_source_row(conn, user_id, source_key)


# ---------- schedule interval gating ----------
def is_due(conn: sqlite3.Connection, key: str, interval_hours: int, now: datetime | None = None) -> bool:
    """True when `key` has not run within `interval_hours` (with a 5-minute tolerance for cron drift)."""
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (f"source_last_run:{key}",)).fetchone()
    if not row or not row["value"]:
        return True
    last = parse_time(row["value"])
    if last is None:
        return True
    cur = now or datetime.now(timezone.utc)
    wait = timedelta(seconds=max(0, max(1, int(interval_hours)) * 3600 - 300))
    return (cur - last) >= wait


def mark_ran(conn: sqlite3.Connection, key: str, at: str | None = None) -> None:
    conn.execute(
        """INSERT INTO meta (key, value) VALUES (?, ?)
           ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
        (f"source_last_run:{key}", at or now_iso()),
    )
    conn.commit()


# ---------- company careers list CRUD (admin) ----------
def _clean_careers_url(raw: str | None) -> str | None:
    url = str(raw or "").strip()
    if not url:
        return None
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host or host in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("招聘页面链接须为有效的 http(s) 公网地址")
    return url[:500]


def list_companies(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """SELECT id, name, short_name, company_type, company_size, careers_url, ats, ats_slug, origin, active, created_at
           FROM companies ORDER BY active DESC, CASE WHEN origin = 'list' THEN 0 ELSE 1 END, id"""
    ).fetchall()
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "shortName": r["short_name"] or "",
            "companyType": r["company_type"] or "",
            "companySize": r["company_size"] or "",
            "careersUrl": r["careers_url"] or "",
            "ats": r["ats"] or "",
            "origin": r["origin"] or "list",
            "active": bool(r["active"]),
        }
        for r in rows
    ]


def add_company(conn: sqlite3.Connection, payload: dict) -> dict:
    from .collectors import detect_ats

    name = str(payload.get("name") or "").strip()[:120]
    if not name:
        raise ValueError("公司名称不能为空")
    careers_url = _clean_careers_url(payload.get("careersUrl"))
    ats, slug = detect_ats(careers_url) if careers_url else ("unmapped", None)
    short_name = str(payload.get("shortName") or "").strip()[:80] or name
    company_type = str(payload.get("companyType") or "").strip()[:60] or None
    company_size = str(payload.get("companySize") or "").strip()[:60] or None
    exists = conn.execute("SELECT id FROM companies WHERE name = ?", (name,)).fetchone()
    if exists:
        raise ValueError("该公司已存在")
    cur = conn.execute(
        """INSERT INTO companies (name, short_name, company_type, company_size, careers_url, ats, ats_slug, origin, active, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'list', 1, ?)""",
        (name, short_name, company_type, company_size, careers_url, ats, slug, now_iso()),
    )
    conn.commit()
    return next(c for c in list_companies(conn) if c["id"] == cur.lastrowid)


def update_company(conn: sqlite3.Connection, cid: int, payload: dict) -> dict | None:
    from .collectors import detect_ats

    row = conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone()
    if not row:
        return None
    name = str(payload.get("name") if "name" in payload else row["name"] or "").strip()[:120]
    if not name:
        raise ValueError("公司名称不能为空")
    if name != row["name"]:
        dup = conn.execute("SELECT id FROM companies WHERE name = ? AND id != ?", (name, cid)).fetchone()
        if dup:
            raise ValueError("该公司名称已被占用")
    careers_url = _clean_careers_url(payload.get("careersUrl")) if "careersUrl" in payload else row["careers_url"]
    if "careersUrl" in payload:
        ats, slug = detect_ats(careers_url) if careers_url else ("unmapped", None)
    else:
        ats, slug = row["ats"], row["ats_slug"]
    short_name = str(payload.get("shortName") if "shortName" in payload else (row["short_name"] or name)).strip()[:80] or name
    company_type = (str(payload.get("companyType") or "").strip()[:60] or None) if "companyType" in payload else row["company_type"]
    company_size = (str(payload.get("companySize") or "").strip()[:60] or None) if "companySize" in payload else row["company_size"]
    active = int(bool(payload["active"])) if "active" in payload else row["active"]
    conn.execute(
        """UPDATE companies SET name = ?, short_name = ?, company_type = ?, company_size = ?,
                                careers_url = ?, ats = ?, ats_slug = ?, active = ?
           WHERE id = ?""",
        (name, short_name, company_type, company_size, careers_url, ats, slug, active, cid),
    )
    conn.commit()
    return next((c for c in list_companies(conn) if c["id"] == cid), None)


def delete_company(conn: sqlite3.Connection, cid: int) -> dict | None:
    row = conn.execute("SELECT id FROM companies WHERE id = ?", (cid,)).fetchone()
    if not row:
        return None
    refs = conn.execute(
        "SELECT (SELECT COUNT(*) FROM jobs WHERE company_id = ?) + (SELECT COUNT(*) FROM postings WHERE company_id = ?)",
        (cid, cid),
    ).fetchone()[0]
    if refs > 0:
        conn.execute("UPDATE companies SET active = 0 WHERE id = ?", (cid,))
        conn.commit()
        return {"deleted": False, "deactivated": True, "message": "该公司已有历史岗位，已改为停用"}
    conn.execute("DELETE FROM companies WHERE id = ?", (cid,))
    conn.commit()
    return {"deleted": True, "deactivated": False}
