"""Per-account behavior event ledger (`user_behavior_events`) and 90-day retention cleanup.

All reads and writes are strictly scoped by `user_id` and respect `soft_memory.generate_enabled`.
Free-form chat transcripts and user-typed hide notes are never persisted here.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from . import soft_memory
from .db import OWNER_ID
from .normalize import parse_time


def visible_job_sql(alias: str = "j") -> str:
    """SQL visibility predicate matching `pipeline._not_yours` plus X-blogger (`jobs.via`) follow gating."""
    return (
        f"((({alias}.owner_id IS NULL AND {alias}.source != 'manual')"
        f" OR {alias}.owner_id = ?"
        f" OR ({alias}.source = 'manual' AND {alias}.owner_id IS NULL AND ? = {OWNER_ID}))"
        f" AND ({alias}.via IS NULL OR {alias}.via = ''"
        f" OR EXISTS (SELECT 1 FROM user_bloggers ub WHERE ub.user_id = ? AND ub.username = LOWER({alias}.via))))"
    )

EVENT_TYPES = frozenset({
    "company_accept",
    "company_dismiss",
    "company_pass",
    "company_follow",
    "company_unfollow",
    "hide_company",
    "hide_job",
    "hide_reason_update",
    "job_bookmark",
    "job_unbookmark",
    "job_like",
    "job_unlike",
    "job_hide",
    "job_unhide",
    "job_manual_add",
    "blogger_accept",
    "blogger_dismiss",
    "ask_job",
    "apply_click",
    "direct_click",
})
ENTITY_KINDS = frozenset({"company", "job", "blogger"})
DEDUP_EVENT_TYPES = frozenset({"apply_click", "direct_click"})
DEFAULT_RETENTION_DAYS = 90

_NEGATIVE_CUE_RE = re.compile(
    r"(太低|薪资低|加班|外包|驻场|劝退|不想去|不考虑|为什么推|不合适|风评差|裁员|压榨|避雷|很累|太卷|血汗)"
)


def _utc_now(now: datetime | None = None) -> datetime:
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _utc_iso(dt: datetime | None = None) -> str:
    return _utc_now(dt).isoformat(timespec="microseconds")


def _coerce_opt_int(value: object, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer or None")
    return int(value)


def has_negative_cue(text: str | None) -> bool:
    """Return True when an Ask Me job question expresses skepticism or dislike (boolean only; text is never stored)."""
    return bool(_NEGATIVE_CUE_RE.search(text or ""))


def _safe_json_loads(raw: str | None, fallback):
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


def job_snapshot(conn: sqlite3.Connection, user_id: int, job_id: int) -> dict:
    """Read compact structured job metadata and per-user insight dimensions for durable event snapshots."""
    row = conn.execute(
        f"""SELECT j.id, j.company_id, COALESCE(c.short_name, c.name) AS company_name,
                  c.company_type AS base_company_type, j.title, j.city, j.country,
                  j.salary_raw, j.source, j.direct_kind,
                  i.directions, i.company_type AS insight_company_type, i.level, i.visa
           FROM jobs j
           JOIN companies c ON c.id = j.company_id
           LEFT JOIN insights i ON i.job_id = j.id AND i.user_id = ?
           WHERE j.id = ? AND {visible_job_sql('j')}""",
        (user_id, job_id, user_id, user_id, user_id),
    ).fetchone()
    if not row:
        return {"company_id": None, "company_name": None, "title": None, "meta": {}}
    directions = _safe_json_loads(row["directions"], [])
    if not isinstance(directions, list):
        directions = []
    meta = {
        "city": row["city"] or "",
        "country": row["country"] or "",
        "company_type": row["insight_company_type"] or row["base_company_type"] or "",
        "directions": directions,
        "salary_raw": row["salary_raw"] or "",
        "level": row["level"] or "",
        "visa": row["visa"] or "",
        "source": row["source"] or "",
        "direct_kind": row["direct_kind"] or "",
    }
    return {
        "company_id": row["company_id"],
        "company_name": row["company_name"],
        "title": row["title"],
        "meta": meta,
    }


def suggestion_meta(row: sqlite3.Row) -> dict:
    regions = _safe_json_loads(row["regions"], [])
    if not isinstance(regions, list):
        regions = []
    return {
        "suggestion_id": int(row["id"]),
        "batch": row["batch"],
        "theme": row["theme"] or "",
        "company_type": row["company_type"] or "",
        "regions": regions,
        "verified": bool(row["verified"]),
        "source": row["source"] or "",
    }


def record_event(
    conn: sqlite3.Connection,
    user_id: int,
    event_type: str,
    entity_kind: str,
    *,
    job_id: int | None = None,
    company_id: int | None = None,
    company_name: str | None = None,
    title: str | None = None,
    meta: dict | None = None,
    created_at: str | datetime | None = None,
    commit: bool = True,
) -> int | None:
    """Append one behavior event for `user_id`, returning its row id or None when memory generation is disabled."""
    if not soft_memory.generate_enabled(conn, user_id):
        return None
    if event_type not in EVENT_TYPES:
        raise ValueError(f"Unsupported event_type: {event_type}")
    if entity_kind not in ENTITY_KINDS:
        raise ValueError(f"Unsupported entity_kind: {entity_kind}")
    jid = _coerce_opt_int(job_id, "job_id")
    cid = _coerce_opt_int(company_id, "company_id")
    safe_company = str(company_name)[:200] if company_name is not None else None
    safe_title = str(title)[:300] if title is not None else None
    meta_json = json.dumps(meta if isinstance(meta, dict) else {}, ensure_ascii=False)

    if isinstance(created_at, datetime):
        ts_dt = _utc_now(created_at)
    elif isinstance(created_at, str) and created_at.strip():
        parsed = parse_time(created_at)
        ts_dt = _utc_now(parsed) if parsed is not None else _utc_now()
    else:
        ts_dt = _utc_now()
    ts = _utc_iso(ts_dt)

    if event_type in DEDUP_EVENT_TYPES and jid is not None:
        cutoff = _utc_iso(ts_dt - timedelta(hours=24))
        existing = conn.execute(
            """SELECT id FROM user_behavior_events
               WHERE user_id = ? AND job_id = ? AND event_type = ?
                 AND created_at >= ? AND created_at <= ?
               ORDER BY id DESC LIMIT 1""",
            (user_id, jid, event_type, cutoff, ts),
        ).fetchone()
        if existing is not None:
            return int(existing["id"])

    try:
        cur = conn.execute(
            """INSERT INTO user_behavior_events
               (user_id, event_type, entity_kind, job_id, company_id, company_name, title, meta_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (user_id, event_type, entity_kind, jid, cid, safe_company, safe_title, meta_json, ts),
        )
        if commit:
            conn.commit()
        return int(cur.lastrowid)
    except BaseException:
        if commit:
            conn.rollback()
        raise


def prune_old_events(
    conn: sqlite3.Connection,
    *,
    days: int = DEFAULT_RETENTION_DAYS,
    now: datetime | None = None,
    commit: bool = True,
) -> int:
    """Delete behavior events older than `days` (default 90) and return the number of removed rows."""
    keep_days = max(1, int(days))
    cutoff = _utc_iso(_utc_now(now) - timedelta(days=keep_days))
    try:
        cur = conn.execute("DELETE FROM user_behavior_events WHERE created_at < ?", (cutoff,))
        if commit:
            conn.commit()
        return int(cur.rowcount)
    except BaseException:
        if commit:
            conn.rollback()
        raise
