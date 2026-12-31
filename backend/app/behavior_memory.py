"""Phase 2 dual-track behavior cross-validation engine (C1 pure rules + C2 optional Flash semantic sync).

Track A (company-level) runs immediately on company suggestions, hides, followed companies, and blogger cues;
it only ever acts on company dimensions (`companyTypes`, `cities`, `directions`, `wlbMin`, soft company prefs)
and never derives salary, seniority, or visa rules. Track B (job-level) stays silent until a user accumulates
at least 5 strong job signals in 60 days. All statistics, priors (`r0`), job pools, cooldowns, and files are
strictly isolated per `user_id`.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import prefs, soft_memory, source_config
from .config import Settings
from .db import now_iso
from .llm import GLMClient, LLMError, for_user
from .names import keys_of
from .normalize import parse_time

log = logging.getLogger("uvicorn.error")

STRONG_HALF_LIFE_DAYS = 30.0
STRONG_WINDOW_DAYS = 60
TRUNCATE_DAYS = 90
WEAK_HALF_LIFE_DAYS = 14.0
WEAK_WINDOW_DAYS = 30
PRIOR_STRENGTH = 5.0
LAPLACE_ALPHA = 0.05
PER_JOB_POS_CAP = 3.5

COMPANY_COLD_START = 10
JOB_COLD_START = 5
SETTING_RECENT_HOURS = 48
SETTING_CHURN_DAYS = 7
SETTING_CHURN_COUNT = 3
MUTE_COOLDOWN_DAYS = 90

DEBOUNCE_SECONDS = 600
MIN_RULE_INTERVAL_HOURS = 6
MIN_RULE_NEW_STRONG = 3
MIN_LLM_INTERVAL_DAYS = 7
MIN_LLM_NEW_STRONG = 5
MAX_LLM_OBSERVATIONS = 2
MAX_OBSERVATIONS = 15

NO_DISLIKE_COMPANY = "已了解，无需推荐"
NO_DISLIKE_APPLIED = "已投递或已了解"

_COMPANY_REASON_DIMS = {
    "工作地点不合适": ("cities",),
    "公司类型或规模不合适": ("companyTypes",),
    "业务方向不符": ("directions",),
    "工作强度较大": ("wlbMin",),
    "公司口碑或稳定性": ("reputation",),
    "公司信息不明": ("company_info",),
}
_JOB_REASON_DIMS = {
    "岗位方向不符": ("directions",),
    "业务方向不符": ("directions",),
    "工作地点不合适": ("cities",),
    "公司类型或规模不合适": ("companyTypes",),
    "工作强度较大": ("wlbMin",),
    "级别或要求不符": ("level",),
    "薪资不符合预期": ("salaryFloor",),
}
_NEGATION_RE = re.compile(r"(不想|不考虑|排除|回避|避免|不看|不喜欢|反感|讨厌|拒绝|不去)")
_HARD_COMPANY_KEYS = ("companyTypes", "cities", "directions", "wlbMin")
_MAP_KEYS = ("cities", "directions", "companyTypes")
_SCALAR_KEYS = ("wlbMin", "salaryFloor", "needVisa", "smallTeams", "agencyFilter", "blocked")

_SEMANTIC_PROMPT = """你是求职偏好交叉印证助手。请对照用户的自由文本软记忆与近期行为摘要，输出 JSON 映射。

安全规则：
1. 只能依据下面的摘要做温和对齐，严禁编造事实，严禁建议修改薪资底线、签证或职级硬设置。
2. 严禁产出与「已拒绝清单」相同或语义等价的条目。
3. 隐性偏好 observations 最多 2 条，每条 8–40 字，书面语陈述事实，不含「您」「他」。
4. 只输出一个合法 JSON 对象，不要输出其他文字。

当前自由文本软记忆（索引从 0 开始）：
{memories}

近期正向行为摘要（至多 12 条）：
{positives}

近期负向行为摘要（至多 8 条）：
{negatives}

用户手写隐藏补充（仅供参考）：
{hide_words}

已拒绝或已屏蔽清单（严禁重提）：
{refused}

输出格式：
{{
  "corroborated_indices": [0],
  "diverged_indices": [],
  "observations": [
    {{"section": "公司偏好 | 岗位与工作方式 | 长期偏好", "content": "简洁事实陈述"}}
  ]
}}"""

_timer_lock = threading.Lock()
_behavior_timers: dict[int, threading.Timer] = {}


def _utc_now(now: datetime | None = None) -> datetime:
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _utc_iso(dt: datetime | None = None) -> str:
    return _utc_now(dt).isoformat(timespec="microseconds")


def _parse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    dt = parse_time(raw)
    if dt is None:
        return None
    return _utc_now(dt)


def _safe_json(raw: str | None, fallback):
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


def _decay(weight: float, event_dt: datetime, now_dt: datetime, half_life_days: float) -> float:
    age_days = max(0.0, (now_dt - event_dt).total_seconds() / 86400.0)
    return weight * (0.5 ** (age_days / half_life_days))


def _company_norm_key(name: str | None) -> str:
    raw = (name or "").strip()
    if not raw:
        return ""
    keys = keys_of(raw)
    return sorted(keys)[0] if keys else raw.lower()


def has_real_resume(conn: sqlite3.Connection, user_id: int) -> bool:
    """True only when this user has at least one non-placeholder resume."""
    row = conn.execute(
        "SELECT 1 FROM resumes WHERE user_id = ? AND placeholder = 0 LIMIT 1",
        (user_id,),
    ).fetchone()
    return row is not None


def _load_state(conn: sqlite3.Connection, user_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM memory_behavior_state WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        return {
            "last_event_id": 0,
            "last_rule_run_at": None,
            "last_llm_run_at": None,
            "cleared_before_at": None,
            "cleared_max_message_id": 0,
            "stats": {},
            "cooldowns": {},
        }
    stats = _safe_json(row["stats_json"], {})
    cooldowns = _safe_json(row["cooldowns_json"], {})
    return {
        "last_event_id": int(row["last_event_id"] or 0),
        "last_rule_run_at": row["last_rule_run_at"],
        "last_llm_run_at": row["last_llm_run_at"],
        "cleared_before_at": row["cleared_before_at"],
        "cleared_max_message_id": int(row["cleared_max_message_id"] or 0),
        "stats": stats if isinstance(stats, dict) else {},
        "cooldowns": cooldowns if isinstance(cooldowns, dict) else {},
    }


def _save_state(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    last_event_id: int,
    last_rule_run_at: str | None,
    last_llm_run_at: str | None,
    stats: dict,
    now_str: str,
    commit: bool = True,
) -> None:
    """Persist rule/LLM cursors & merged `stats_json` without clobbering `cooldowns_json` or pacing keys."""
    own_tx = not soft_memory._tx_conn(conn).in_transaction
    orig_level = soft_memory._begin_immediate(conn) if own_tx else None
    try:
        existing_row = conn.execute(
            "SELECT stats_json FROM memory_behavior_state WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        merged_stats = _safe_json(existing_row["stats_json"], {}) if existing_row else {}
        if not isinstance(merged_stats, dict):
            merged_stats = {}
        merged_stats.update(stats)
        conn.execute(
            """INSERT INTO memory_behavior_state
               (user_id, last_event_id, last_rule_run_at, last_llm_run_at,
                cleared_before_at, cleared_max_message_id, stats_json, cooldowns_json, updated_at)
               VALUES (?, ?, ?, ?, NULL, 0, ?, '{}', ?)
               ON CONFLICT(user_id) DO UPDATE SET
                 last_event_id = excluded.last_event_id,
                 last_rule_run_at = excluded.last_rule_run_at,
                 last_llm_run_at = excluded.last_llm_run_at,
                 stats_json = excluded.stats_json,
                 updated_at = excluded.updated_at""",
            (
                user_id,
                int(last_event_id),
                last_rule_run_at,
                last_llm_run_at,
                json.dumps(merged_stats, ensure_ascii=False),
                now_str,
            ),
        )
        if own_tx:
            soft_memory._end_tx(conn, orig_level, commit=True)
        elif commit:
            conn.commit()
    except BaseException:
        if own_tx:
            soft_memory._end_tx(conn, orig_level, commit=False)
        elif commit:
            conn.rollback()
        raise


_EXT_READONLY_TAG_RE = re.compile(r"<\s*/?\s*external_readonly\b[^>]*>", re.I)


def _strip_external_readonly_tags(raw: object) -> str:
    s = str(raw or "")
    while True:
        nxt = _EXT_READONLY_TAG_RE.sub("", s)
        if nxt == s:
            return s.strip()
        s = nxt


def _field_id(setting_key: str, target_name: str = "") -> str:
    return f"{setting_key}:{target_name}" if target_name else setting_key


def _analyze_pref_history(conn: sqlite3.Connection, user_id: int, now_dt: datetime) -> dict[str, dict]:
    """Compute per-field `t_pref` and cooldown status from this user's `preferences` version history."""
    rows = conn.execute(
        "SELECT version, settings, created_at FROM preferences WHERE user_id = ? ORDER BY version ASC",
        (user_id,),
    ).fetchall()
    recent_cutoff = now_dt - timedelta(hours=SETTING_RECENT_HOURS)
    churn_cutoff = now_dt - timedelta(days=SETTING_CHURN_DAYS)
    prev_snapshot: dict[str, object] = {}
    info: dict[str, dict] = {}

    def _record(fid: str, dt: datetime, is_initial: bool) -> None:
        rec = info.setdefault(fid, {"t_pref": dt, "changes_7d": 0, "recent_48h": False})
        rec["t_pref"] = dt
        if dt >= recent_cutoff:
            rec["recent_48h"] = True
        if not is_initial and dt >= churn_cutoff:
            rec["changes_7d"] += 1

    for idx, r in enumerate(rows):
        dt = _parse_dt(r["created_at"]) or now_dt
        settings = _safe_json(r["settings"], {})
        if not isinstance(settings, dict):
            continue
        cur_snapshot: dict[str, object] = {}
        for mkey in _MAP_KEYS:
            val_map = settings.get(mkey)
            if isinstance(val_map, dict):
                for name, val in val_map.items():
                    cur_snapshot[_field_id(mkey, str(name))] = val
        for skey in _SCALAR_KEYS:
            if skey in settings:
                cur_snapshot[skey] = (
                    prefs.wlb_min_score(settings.get(skey)) if skey == "wlbMin" else settings.get(skey)
                )
        is_initial = idx == 0
        for fid, val in cur_snapshot.items():
            if is_initial or fid not in prev_snapshot or prev_snapshot[fid] != val:
                _record(fid, dt, is_initial)
        for fid in set(prev_snapshot) - set(cur_snapshot):
            _record(fid, dt, False)
        prev_snapshot = cur_snapshot

    for rec in info.values():
        rec["cooling_down"] = bool(rec["recent_48h"] or rec["changes_7d"] >= SETTING_CHURN_COUNT)
    return info


def _is_muted(
    setting_key: str,
    target_name: str,
    fp: str,
    now_dt: datetime,
    t_pref: datetime | None,
    cooldowns: dict,
    suppressed_muted: set[str],
    refused_phrases: list[str],
) -> bool:
    """Rule-based divergence mute is governed solely by `cooldowns_json` (90d expiry or `t_pref > muted_at`) plus `hide_lessons.refused`."""
    del fp, suppressed_muted  # memory_suppressed(behavior_muted) only suppresses free-text observations
    fid = _field_id(setting_key, target_name)
    cd = cooldowns.get(fid)
    if isinstance(cd, dict):
        until = _parse_dt(cd.get("until"))
        muted_at = _parse_dt(cd.get("muted_at"))
        if until is not None and now_dt < until:
            if t_pref is None or muted_at is None or t_pref <= muted_at:
                return True
    if target_name:
        low_t = target_name.lower()
        for phrase in refused_phrases:
            if phrase and low_t in phrase.lower():
                return True
    return False


def _is_blacklisted_phrase(text: str, refused_phrases: list[str], muted_contents: list[str]) -> bool:
    norm = re.sub(r"\s+", "", (text or "").lower())
    if not norm:
        return True
    for bad in (*refused_phrases, *muted_contents):
        bn = re.sub(r"\s+", "", (bad or "").lower())
        if bn and (bn in norm or norm in bn):
            return True
    return False


def _load_company_data(
    conn: sqlite3.Connection,
    user_id: int,
    now_dt: datetime,
    cleared_dt: datetime | None,
) -> dict:
    """Gather deduplicated Track A company signals strictly for `user_id`."""
    strong_cutoff = now_dt - timedelta(days=STRONG_WINDOW_DAYS)
    weak_cutoff = now_dt - timedelta(days=WEAK_WINDOW_DAYS)
    truncate_cutoff = now_dt - timedelta(days=TRUNCATE_DAYS)

    def _allowed(dt: datetime | None, cutoff: datetime) -> bool:
        if dt is None or dt < truncate_cutoff or dt < cutoff:
            return False
        if cleared_dt is not None and dt <= cleared_dt:
            return False
        return True

    # Lookup hide rows linked by suggestion_id and standalone company/name hides.
    hide_rows = conn.execute(
        "SELECT * FROM hides WHERE user_id = ? AND kind IN ('company', 'name') ORDER BY created_at DESC, id DESC",
        (user_id,),
    ).fetchall()
    hides_by_suggestion: dict[int, list[sqlite3.Row]] = {}
    standalone_hides: list[sqlite3.Row] = []
    for hr in hide_rows:
        if hr["kind"] == "company" and hr["ref"]:
            hides_by_suggestion.setdefault(int(hr["ref"]), []).append(hr)
        else:
            standalone_hides.append(hr)

    # Latest hide_reason_update reasons from behavior events (survives deletions/edits).
    ev_rows = conn.execute(
        """SELECT * FROM user_behavior_events
           WHERE user_id = ? AND entity_kind IN ('company', 'blogger')
           ORDER BY created_at ASC, id ASC""",
        (user_id,),
    ).fetchall()
    latest_reasons_by_hide: dict[int, list[str]] = {}
    latest_reasons_by_sugg: dict[int, list[str]] = {}
    for ev in ev_rows:
        if ev["event_type"] not in ("hide_reason_update", "hide_company"):
            continue
        meta = _safe_json(ev["meta_json"], {})
        reasons = meta.get("reasons") if isinstance(meta.get("reasons"), list) else []
        if meta.get("hide_id"):
            latest_reasons_by_hide[int(meta["hide_id"])] = [str(x) for x in reasons if x]
        if meta.get("suggestion_id"):
            latest_reasons_by_sugg[int(meta["suggestion_id"])] = [str(x) for x in reasons if x]

    # Map company name -> companies row + freedom score (when available).
    comp_meta: dict[str, dict] = {}
    for cr in conn.execute(
        """SELECT c.id, c.name, c.short_name, c.company_type, cf.freedom
           FROM companies c LEFT JOIN company_facts cf ON cf.company_id = c.id"""
    ).fetchall():
        freedom_obj = _safe_json(cr["freedom"], {})
        f_score = freedom_obj.get("score") if isinstance(freedom_obj, dict) else None
        payload = {
            "id": int(cr["id"]),
            "name": cr["name"],
            "company_type": cr["company_type"] or "",
            "freedom_score": float(f_score) if isinstance(f_score, (int, float)) and not isinstance(f_score, bool) else None,
        }
        comp_meta[cr["name"].lower()] = payload
        if cr["short_name"]:
            comp_meta[cr["short_name"].lower()] = payload

    decisions: list[dict] = []
    seen_sugg_ids: set[int] = set()
    added_ckeys: set[str] = set()
    n_added_all = 0
    n_dismissed_all = 0
    strong_event_dts: list[datetime] = []

    sugg_rows = conn.execute(
        """SELECT * FROM company_suggestions
           WHERE user_id = ? AND status IN ('added', 'dismissed')
           ORDER BY COALESCE(decided_at, created_at) ASC, id ASC""",
        (user_id,),
    ).fetchall()
    for sr in sugg_rows:
        sid = int(sr["id"])
        seen_sugg_ids.add(sid)
        dt = _parse_dt(sr["decided_at"] or sr["created_at"])
        regions = _safe_json(sr["regions"], [])
        if not isinstance(regions, list):
            regions = []
        regions = [str(x).strip() for x in regions if str(x).strip()]
        ckey = _company_norm_key(sr["name"])
        cm = comp_meta.get(sr["name"].lower(), {})
        ctype = (sr["company_type"] or cm.get("company_type") or "").strip()
        theme = (sr["theme"] or "").strip()
        batch = int(sr["batch"]) if sr["batch"] is not None else 0
        if sr["status"] == "added":
            if not _allowed(dt, strong_cutoff):
                continue
            verified = bool(sr["verified"])
            w0 = 2.0 if verified else 1.2
            decisions.append({
                "kind": "added",
                "ckey": ckey,
                "name": sr["name"],
                "dt": dt,
                "day": dt.date().isoformat(),
                "batch": batch,
                "theme": theme,
                "company_type": ctype,
                "regions": regions,
                "freedom_score": cm.get("freedom_score"),
                "reasons": [],
                "w0": w0,
                "w_eff": _decay(w0, dt, now_dt, STRONG_HALF_LIFE_DAYS),
                "strong": True,
                "counts_denom": True,
            })
            added_ckeys.add(ckey)
            n_added_all += 1
            strong_event_dts.append(dt)
        else:
            linked_hides = hides_by_suggestion.get(sid, [])
            reasons: list[str] = []
            whole = False
            for hr in linked_hides:
                if hr["whole"]:
                    whole = True
                h_rs = latest_reasons_by_hide.get(int(hr["id"]))
                if h_rs is None:
                    h_rs = _safe_json(hr["reasons"], [])
                reasons.extend(str(x) for x in h_rs if x)
            if not reasons and sid in latest_reasons_by_sugg:
                reasons.extend(latest_reasons_by_sugg[sid])
            reasons = list(dict.fromkeys(reasons))
            if reasons and all(r == NO_DISLIKE_COMPANY for r in reasons):
                continue  # neutral N0: excluded from negative counts and denominator
            is_strong = bool(whole or reasons)
            cutoff = strong_cutoff if is_strong else weak_cutoff
            if not _allowed(dt, cutoff):
                continue
            w0 = -3.0 if whole else (-2.2 if reasons else -0.9)
            hl = STRONG_HALF_LIFE_DAYS if is_strong else WEAK_HALF_LIFE_DAYS
            decisions.append({
                "kind": "dismissed",
                "ckey": ckey,
                "name": sr["name"],
                "dt": dt,
                "day": dt.date().isoformat(),
                "batch": batch,
                "theme": theme,
                "company_type": ctype,
                "regions": regions,
                "freedom_score": cm.get("freedom_score"),
                "reasons": [r for r in reasons if r != NO_DISLIKE_COMPANY],
                "w0": w0,
                "w_eff": _decay(w0, dt, now_dt, hl),
                "strong": is_strong,
                "counts_denom": True,
            })
            n_dismissed_all += 1
            if is_strong:
                strong_event_dts.append(dt)

    # Followed companies not already counted via accepted company_suggestions (C3 +2.0).
    for fc in conn.execute(
        "SELECT name, company_id, created_at FROM user_companies WHERE user_id = ?",
        (user_id,),
    ).fetchall():
        ckey = _company_norm_key(fc["name"])
        if ckey in added_ckeys:
            continue
        dt = _parse_dt(fc["created_at"])
        if not _allowed(dt, strong_cutoff):
            continue
        cm = comp_meta.get(fc["name"].lower(), {})
        decisions.append({
            "kind": "added",
            "ckey": ckey,
            "name": fc["name"],
            "dt": dt,
            "day": dt.date().isoformat(),
            "batch": -1,
            "theme": "",
            "company_type": cm.get("company_type") or "",
            "regions": [],
            "freedom_score": cm.get("freedom_score"),
            "reasons": [],
            "w0": 2.0,
            "w_eff": _decay(2.0, dt, now_dt, STRONG_HALF_LIFE_DAYS),
            "strong": True,
            "counts_denom": False,
        })
        added_ckeys.add(ckey)
        strong_event_dts.append(dt)

    # Standalone company/name hides not linked to company_suggestions.
    seen_hide_ids: set[int] = set()
    for hr in standalone_hides:
        hid = int(hr["id"])
        seen_hide_ids.add(hid)
        h_rs = latest_reasons_by_hide.get(hid)
        if h_rs is None:
            h_rs = _safe_json(hr["reasons"], [])
        reasons = [str(x) for x in h_rs if x]
        if reasons and all(r == NO_DISLIKE_COMPANY for r in reasons):
            continue
        whole = bool(hr["whole"])
        is_strong = bool(whole or reasons)
        dt = _parse_dt(hr["created_at"])
        if not _allowed(dt, strong_cutoff if is_strong else weak_cutoff):
            continue
        cm = comp_meta.get(hr["company"].lower(), {})
        w0 = -3.0 if whole else (-2.2 if reasons else -0.9)
        hl = STRONG_HALF_LIFE_DAYS if is_strong else WEAK_HALF_LIFE_DAYS
        decisions.append({
            "kind": "dismissed",
            "ckey": _company_norm_key(hr["company"]),
            "name": hr["company"],
            "dt": dt,
            "day": dt.date().isoformat(),
            "batch": -2,
            "theme": "",
            "company_type": cm.get("company_type") or "",
            "regions": [],
            "freedom_score": cm.get("freedom_score"),
            "reasons": [r for r in reasons if r != NO_DISLIKE_COMPANY],
            "w0": w0,
            "w_eff": _decay(w0, dt, now_dt, hl),
            "strong": is_strong,
            "counts_denom": False,
        })
        if is_strong:
            strong_event_dts.append(dt)

    # Auxiliary blogger cues (C1 +0.6, never count toward denominators/divergence/observations).
    blogger_cues = 0
    for br in conn.execute(
        "SELECT decided_at, created_at FROM blogger_suggestions WHERE user_id = ? AND status = 'followed'",
        (user_id,),
    ).fetchall():
        dt = _parse_dt(br["decided_at"] or br["created_at"])
        if _allowed(dt, weak_cutoff):
            blogger_cues += 1

    # Free-text hides.words after cleared_before_at for C2 semantic layer only.
    hide_words: list[str] = []
    for hr in conn.execute(
        "SELECT company, words, created_at FROM hides WHERE user_id = ? AND words != '' ORDER BY created_at DESC LIMIT 20",
        (user_id,),
    ).fetchall():
        dt = _parse_dt(hr["created_at"])
        if dt is None or (cleared_dt is not None and dt <= cleared_dt) or dt < strong_cutoff:
            continue
        snippet = re.sub(r"\s+", " ", f"{hr['company']}：{hr['words']}").strip()[:80]
        if snippet:
            hide_words.append(snippet)

    n_total_all = n_added_all + n_dismissed_all
    r0 = (n_added_all / n_total_all) if n_total_all > 0 else 0.5
    return {
        "decisions": decisions,
        "n_added_all": n_added_all,
        "n_dismissed_all": n_dismissed_all,
        "n_total_all": n_total_all,
        "r0": r0,
        "blogger_cues": blogger_cues,
        "strong_event_dts": strong_event_dts,
        "hide_words": hide_words[:10],
    }


def _load_job_data(
    conn: sqlite3.Connection,
    user_id: int,
    now_dt: datetime,
    cleared_dt: datetime | None,
) -> dict:
    """Gather deduplicated Track B job signals with Per-Job Cap = 3.5 and personal pool Lift stats."""
    strong_cutoff = now_dt - timedelta(days=STRONG_WINDOW_DAYS)
    weak_cutoff = now_dt - timedelta(days=WEAK_WINDOW_DAYS)
    truncate_cutoff = now_dt - timedelta(days=TRUNCATE_DAYS)

    def _allowed(dt: datetime | None, cutoff: datetime) -> bool:
        if dt is None or dt < truncate_cutoff or dt < cutoff:
            return False
        if cleared_dt is not None and dt <= cleared_dt:
            return False
        return True

    ev_rows = conn.execute(
        """SELECT * FROM user_behavior_events
           WHERE user_id = ? AND job_id IS NOT NULL
           ORDER BY created_at ASC, id ASC""",
        (user_id,),
    ).fetchall()

    # Track per-(job_id, action) latest state so undo/unlike/unbookmark/unhide cancel properly.
    bookmark_state: dict[int, tuple[bool, datetime, dict]] = {}
    like_state: dict[int, tuple[bool, datetime, dict]] = {}
    hide_state: dict[int, tuple[bool, datetime, dict, list[str]]] = {}
    hide_times_by_job: dict[int, list[datetime]] = {}
    raw_signals: list[dict] = []
    strong_event_dts: list[datetime] = []

    for ev in ev_rows:
        jid = int(ev["job_id"])
        etype = ev["event_type"]
        dt = _parse_dt(ev["created_at"])
        if dt is None or dt < truncate_cutoff or (cleared_dt is not None and dt <= cleared_dt):
            continue
        meta = _safe_json(ev["meta_json"], {})
        if not isinstance(meta, dict):
            meta = {}
        base = {
            "job_id": jid,
            "company_id": ev["company_id"],
            "company_name": ev["company_name"] or "",
            "title": ev["title"] or "",
            "meta": meta,
            "dt": dt,
            "day": dt.date().isoformat(),
        }
        if etype == "job_bookmark":
            bookmark_state[jid] = (True, dt, base)
        elif etype == "job_unbookmark":
            bookmark_state[jid] = (False, dt, base)
        elif etype == "job_like":
            like_state[jid] = (True, dt, base)
        elif etype == "job_unlike":
            like_state[jid] = (False, dt, base)
        elif etype in ("job_hide", "hide_job", "hide_reason_update"):
            reasons = [str(x) for x in (meta.get("reasons") or []) if x] if isinstance(meta.get("reasons"), list) else []
            prev = hide_state.get(jid)
            if etype == "hide_reason_update" and prev is not None and prev[0]:
                hide_state[jid] = (True, dt, {**prev[2], "meta": {**prev[2]["meta"], **meta}}, reasons)
            elif etype == "hide_job":
                hide_state[jid] = (True, dt, base, reasons or (prev[3] if (prev and prev[0]) else []))
            else:
                # job_hide: only overwrite if not already holding richer hide_job/reason data at same turn
                hide_state[jid] = (True, dt, base, prev[3] if (prev and prev[0] and not reasons) else reasons)
            hide_times_by_job.setdefault(jid, []).append(dt)
        elif etype == "job_unhide":
            hide_state[jid] = (False, dt, base, [])
        elif etype == "job_manual_add":
            if _allowed(dt, strong_cutoff):
                raw_signals.append({**base, "kind": "pos", "w0": 3.0, "strong": True, "reasons": []})
                strong_event_dts.append(dt)
        elif etype in ("apply_click", "direct_click"):
            if _allowed(dt, strong_cutoff):
                raw_signals.append({**base, "kind": "pos", "w0": 2.2, "strong": True, "reasons": []})
                strong_event_dts.append(dt)
        elif etype == "ask_job":
            if _allowed(dt, weak_cutoff):
                neg_cue = bool(meta.get("negative_cue"))
                hidden_within_48h = any(timedelta(0) <= (hdt - dt) <= timedelta(hours=48) for hdt in hide_times_by_job.get(jid, []))
                if not neg_cue and not hidden_within_48h:
                    raw_signals.append({**base, "kind": "pos", "w0": 0.8, "strong": False, "reasons": []})

    # Re-check ask_job against hide events that may have been processed later (already sorted ASC, kept safe).
    raw_signals = [
        sig for sig in raw_signals
        if not (
            sig.get("w0") == 0.8
            and any(timedelta(0) <= (hdt - sig["dt"]) <= timedelta(hours=48) for hdt in hide_times_by_job.get(sig["job_id"], []))
        )
    ]

    # Incorporate active bookmarks/likes/pushed from user_actions when absent from event log.
    for ua in conn.execute(
        "SELECT job_id, kind, created_at FROM user_actions WHERE user_id = ? AND kind IN ('bookmark', 'like', 'pushed')",
        (user_id,),
    ).fetchall():
        jid = int(ua["job_id"])
        dt = _parse_dt(ua["created_at"])
        if not _allowed(dt, strong_cutoff):
            continue
        if ua["kind"] == "bookmark" and jid not in bookmark_state:
            bookmark_state[jid] = (True, dt, {"job_id": jid, "company_id": None, "company_name": "", "title": "", "meta": {}, "dt": dt, "day": dt.date().isoformat()})
        elif ua["kind"] == "like" and jid not in like_state:
            like_state[jid] = (True, dt, {"job_id": jid, "company_id": None, "company_name": "", "title": "", "meta": {}, "dt": dt, "day": dt.date().isoformat()})
        elif ua["kind"] == "pushed":
            raw_signals.append({"job_id": jid, "company_id": None, "company_name": "", "title": "", "meta": {}, "dt": dt, "day": dt.date().isoformat(), "kind": "pos", "w0": 2.0, "strong": True, "reasons": []})
            strong_event_dts.append(dt)

    for jid, (active, dt, base) in bookmark_state.items():
        if active and _allowed(dt, strong_cutoff):
            raw_signals.append({**base, "kind": "pos", "w0": 2.0, "strong": True, "reasons": []})
            strong_event_dts.append(dt)
    for jid, (active, dt, base) in like_state.items():
        if active and _allowed(dt, strong_cutoff):
            raw_signals.append({**base, "kind": "pos", "w0": 2.5, "strong": True, "reasons": []})
            strong_event_dts.append(dt)
    for jid, (active, dt, base, reasons) in hide_state.items():
        if not active:
            continue
        if reasons and all(r == NO_DISLIKE_APPLIED for r in reasons):
            if _allowed(dt, strong_cutoff):
                raw_signals.append({**base, "kind": "pos", "w0": 2.5, "strong": True, "reasons": []})
                strong_event_dts.append(dt)
        elif reasons:
            if _allowed(dt, strong_cutoff):
                raw_signals.append({**base, "kind": "neg", "w0": -2.2, "strong": True, "reasons": [r for r in reasons if r != NO_DISLIKE_APPLIED]})
                strong_event_dts.append(dt)
        else:
            if _allowed(dt, weak_cutoff):
                raw_signals.append({**base, "kind": "neg", "w0": -1.0, "strong": False, "reasons": []})

    # Enrich missing company/meta from jobs + insights (NO `scores` reads!).
    need_ids = sorted({s["job_id"] for s in raw_signals})
    job_info: dict[int, dict] = {}
    if need_ids:
        marks = ",".join("?" * len(need_ids))
        for jr in conn.execute(
            f"""SELECT j.id, j.company_id, COALESCE(c.short_name, c.name) AS company_name,
                       c.company_type AS base_ctype, j.title, j.city,
                       i.directions, i.company_type AS insight_ctype, i.level
                FROM jobs j JOIN companies c ON c.id = j.company_id
                LEFT JOIN insights i ON i.job_id = j.id AND i.user_id = ?
                WHERE j.id IN ({marks}) AND (j.owner_id IS NULL OR j.owner_id = ?)""",
            [user_id, *need_ids, user_id],
        ).fetchall():
            dirs = _safe_json(jr["directions"], [])
            job_info[int(jr["id"])] = {
                "company_id": jr["company_id"],
                "company_name": jr["company_name"] or "",
                "title": jr["title"] or "",
                "city": jr["city"] or "",
                "company_type": jr["insight_ctype"] or jr["base_ctype"] or "",
                "directions": [str(x) for x in dirs if x] if isinstance(dirs, list) else [],
                "level": jr["level"] or "",
            }

    for s in raw_signals:
        ji = job_info.get(s["job_id"], {})
        meta = s["meta"]
        s["company_name"] = s["company_name"] or ji.get("company_name") or ""
        s["company_key"] = _company_norm_key(s["company_name"]) or f"job:{s['job_id']}"
        s["title"] = s["title"] or ji.get("title") or ""
        s["city"] = (meta.get("city") or ji.get("city") or "").strip()
        s["company_type"] = (meta.get("company_type") or ji.get("company_type") or "").strip()
        dirs = meta.get("directions") if isinstance(meta.get("directions"), list) and meta.get("directions") else ji.get("directions") or []
        s["directions"] = [str(x).strip() for x in dirs if str(x).strip()]
        s["level"] = (meta.get("level") or ji.get("level") or "").strip()
        hl = STRONG_HALF_LIFE_DAYS if s["strong"] else WEAK_HALF_LIFE_DAYS
        s["w_eff"] = _decay(s["w0"], s["dt"], now_dt, hl)

    # Apply Per-Job Cap = 3.5 to positive signals per job_id.
    pos_by_job: dict[int, list[dict]] = {}
    for s in raw_signals:
        if s["kind"] == "pos":
            pos_by_job.setdefault(s["job_id"], []).append(s)
    for jid, sigs in pos_by_job.items():
        total_w = sum(x["w_eff"] for x in sigs)
        if total_w > PER_JOB_POS_CAP:
            scale = PER_JOB_POS_CAP / total_w
            for x in sigs:
                x["w_eff"] *= scale

    strong_count = sum(1 for s in raw_signals if s["strong"])
    total_strong_pos_weight = sum(s["w_eff"] for s in raw_signals if s["kind"] == "pos" and s["strong"])
    total_strong_pos_jobs = len({s["job_id"] for s in raw_signals if s["kind"] == "pos" and s["strong"]})

    # Build personal visible unhidden job pool for Laplace-smoothed Lift (strictly per user).
    pool_rows = conn.execute(
        """SELECT j.id, j.city, COALESCE(i.company_type, c.company_type) AS ctype, i.directions, i.level
           FROM jobs j
           JOIN companies c ON c.id = j.company_id
           JOIN user_jobs uj ON uj.job_id = j.id AND uj.user_id = ?
           LEFT JOIN insights i ON i.job_id = j.id AND i.user_id = ?
           WHERE j.status = 'open'
             AND uj.filter_reason IS NULL
             AND NOT EXISTS (SELECT 1 FROM user_actions ua WHERE ua.user_id = ? AND ua.job_id = j.id AND ua.kind = 'hide')""",
        (user_id, user_id, user_id),
    ).fetchall()
    if not pool_rows:
        pool_rows = conn.execute(
            """SELECT j.id, j.city, COALESCE(i.company_type, c.company_type) AS ctype, i.directions, i.level
               FROM jobs j
               JOIN companies c ON c.id = j.company_id
               LEFT JOIN insights i ON i.job_id = j.id AND i.user_id = ?
               WHERE j.status = 'open'
                 AND (j.owner_id IS NULL OR j.owner_id = ?)
                 AND NOT EXISTS (SELECT 1 FROM user_actions ua WHERE ua.user_id = ? AND ua.job_id = j.id AND ua.kind = 'hide')""",
            (user_id, user_id, user_id),
        ).fetchall()

    pool_size = len(pool_rows)
    pool_feat_counts: dict[tuple[str, str], int] = {}
    for pr in pool_rows:
        feats: set[tuple[str, str]] = set()
        if pr["city"]:
            feats.add(("cities", str(pr["city"]).strip()))
        if pr["ctype"]:
            feats.add(("companyTypes", str(pr["ctype"]).strip()))
        if pr["level"]:
            feats.add(("level", str(pr["level"]).strip()))
        dirs = _safe_json(pr["directions"], [])
        if isinstance(dirs, list):
            for d in dirs:
                if str(d).strip():
                    feats.add(("directions", str(d).strip()))
        for f in feats:
            pool_feat_counts[f] = pool_feat_counts.get(f, 0) + 1

    return {
        "signals": raw_signals,
        "strong_count": strong_count,
        "total_strong_pos_weight": total_strong_pos_weight,
        "total_strong_pos_jobs": total_strong_pos_jobs,
        "pool_size": pool_size,
        "pool_feat_counts": pool_feat_counts,
        "strong_event_dts": strong_event_dts,
    }


def _evaluate_track_a(
    company_data: dict,
    current_prefs: dict,
    pref_history: dict[str, dict],
    now_dt: datetime,
    cooldowns: dict,
    suppressed_fps: set[str],
    suppressed_muted: set[str],
    refused_phrases: list[str],
    muted_contents: list[str],
) -> dict:
    decisions = company_data["decisions"]
    n_total_all = company_data["n_total_all"]
    r0 = company_data["r0"]
    cold = n_total_all < COMPANY_COLD_START

    # Aggregate feature stats across company dimensions (never salary/level/visa!).
    feat_decisions: dict[tuple[str, str], list[dict]] = {}
    for d in decisions:
        feats: set[tuple[str, str]] = set()
        if d["company_type"]:
            feats.add(("companyTypes", d["company_type"]))
        for region in d["regions"]:
            feats.add(("cities", region))
        theme = d["theme"]
        if theme:
            if theme in (current_prefs.get("directions") or {}):
                feats.add(("directions", theme))
            elif theme in (current_prefs.get("companyTypes") or {}):
                feats.add(("companyTypes", theme))
        # Explicit WLB tracking when freedom score exists or reason explicitly mentions work intensity.
        wlb_min = prefs.wlb_min_score(current_prefs.get("wlbMin"))
        if wlb_min >= 60 and d["kind"] == "added" and d["freedom_score"] is not None and d["freedom_score"] < wlb_min:
            feats.add(("wlbMin", ""))
        elif d["kind"] == "dismissed" and "工作强度较大" in d["reasons"]:
            feats.add(("wlbMin", ""))
        for f in feats:
            feat_decisions.setdefault(f, []).append(d)

    reinforced: set[tuple[str, str]] = set()
    diverged_soft: set[tuple[str, str]] = set()
    conflicts: list[dict] = []
    observations: list[dict] = []

    for (skey, name), items in feat_decisions.items():
        if skey not in _HARD_COMPANY_KEYS:
            continue
        added = [d for d in items if d["kind"] == "added"]
        dismissed = [d for d in items if d["kind"] == "dismissed"]
        n_add = len(added)
        n_dis = len(dismissed)
        n_all = n_add + n_dis
        ckeys_all = {d["ckey"] for d in items if d["ckey"]}
        batches_all = {d["batch"] for d in items if d["batch"] > 0}
        r_hat = (n_add + PRIOR_STRENGTH * r0) / (n_all + PRIOR_STRENGTH)

        targeted_hides = {
            d["ckey"]
            for d in dismissed
            if any(skey in _COMPANY_REASON_DIMS.get(r, ()) for r in d["reasons"])
        }

        # 1. Consistent reinforcement (行为印证)
        if (
            len(ckeys_all) >= 4
            and len(batches_all) >= 2
            and r_hat >= max(0.65, r0 + 0.10)
            and len(targeted_hides) == 0
        ):
            reinforced.add((skey, name))

        if cold:
            continue

        fid = _field_id(skey, name)
        hist = pref_history.get(fid)
        t_pref = hist["t_pref"] if hist else None
        cooling = bool(hist["cooling_down"]) if hist else False

        def _after_pref(d_list: list[dict]) -> list[dict]:
            return [d for d in d_list if t_pref is None or d["dt"] > t_pref]

        # 2. Positive divergence (口头排斥/低优但行为正向)
        is_excluded = (
            (skey == "cities" and (current_prefs.get("cities") or {}).get(name) is False)
            or (skey in ("companyTypes", "directions") and (current_prefs.get(skey) or {}).get(name) in (0, 1))
            or (skey == "wlbMin" and prefs.wlb_min_score(current_prefs.get("wlbMin")) >= 60)
        )
        if is_excluded and not cooling:
            post = _after_pref(items)
            post_add = [d for d in post if d["kind"] == "added"]
            post_dis = [d for d in post if d["kind"] == "dismissed"]
            post_all = len(post_add) + len(post_dis)
            if post_all > 0:
                post_r_hat = (len(post_add) + PRIOR_STRENGTH * r0) / (post_all + PRIOR_STRENGTH)
                post_rej_rate = len(post_dis) / post_all
                p_ckeys = {d["ckey"] for d in post_add if d["ckey"]}
                p_batches = {d["batch"] for d in post_add if d["batch"] > 0}
                p_days = {d["day"] for d in post_add}
                if (
                    len(p_ckeys) >= 5
                    and len(p_batches) >= 2
                    and len(p_days) >= 2
                    and post_r_hat >= max(0.70, r0 + 0.15)
                    and post_rej_rate < 0.20
                ):
                    suggested = {name: True} if skey == "cities" else (
                        max(0, prefs.wlb_min_score(current_prefs.get("wlbMin")) - 20) if skey == "wlbMin" else 2
                    )
                    fp = soft_memory._conflict_fingerprint(skey, "" if skey != "companyTypes" and skey != "directions" else name, suggested)
                    if not _is_muted(skey, name, fp, now_dt, t_pref, cooldowns, suppressed_muted, refused_phrases):
                        label = f"「{name}」" if name else "自由度门槛"
                        conflicts.append({
                            "setting_key": skey,
                            "target_name": name if skey in ("companyTypes", "directions") else "",
                            "suggested_value": suggested,
                            "summary": f"近期行为显示您持续接受{label}相关公司，可考虑放宽对应设置",
                            "evidence_meta": {
                                "track": "company",
                                "direction": "positive",
                                "distinct_companies": len(p_ckeys),
                                "distinct_batches": len(p_batches),
                                "distinct_days": len(p_days),
                                "r_hat": round(post_r_hat, 3),
                                "r0": round(r0, 3),
                                "samples": list(dict.fromkeys(d["name"] for d in post_add))[:5],
                            },
                        })
                        diverged_soft.add((skey, name))

        # 3. Rejection divergence (口头高优但行为持续拒斥)
        is_preferred = (
            (skey == "cities" and (current_prefs.get("cities") or {}).get(name) is True)
            or (skey in ("companyTypes", "directions") and (current_prefs.get(skey) or {}).get(name, 0) >= 3)
            or (skey == "wlbMin" and prefs.wlb_min_score(current_prefs.get("wlbMin")) <= 0)
        )
        if is_preferred and not cooling:
            post = _after_pref(items)
            post_add = [d for d in post if d["kind"] == "added"]
            post_dis = [d for d in post if d["kind"] == "dismissed"]
            post_all = len(post_add) + len(post_dis)
            if post_all > 0:
                post_r_hat = (len(post_add) + PRIOR_STRENGTH * r0) / (post_all + PRIOR_STRENGTH)
                p_ckeys = {d["ckey"] for d in post if d["ckey"]}
                p_batches = {d["batch"] for d in post if d["batch"] > 0}
                p_days = {d["day"] for d in post_dis}
                p_targeted = {
                    d["ckey"]
                    for d in post_dis
                    if any(skey in _COMPANY_REASON_DIMS.get(r, ()) for r in d["reasons"])
                }
                if (
                    len(p_ckeys) >= 5
                    and len(p_batches) >= 2
                    and len(p_days) >= 2
                    and post_r_hat <= min(0.25, r0 - 0.25)
                    and len(p_targeted) >= 3
                ):
                    suggested = {name: False} if skey == "cities" else (60 if skey == "wlbMin" else 1)
                    fp = soft_memory._conflict_fingerprint(skey, "" if skey != "companyTypes" and skey != "directions" else name, suggested)
                    if not _is_muted(skey, name, fp, now_dt, t_pref, cooldowns, suppressed_muted, refused_phrases):
                        label = f"「{name}」" if name else "工作强度"
                        conflicts.append({
                            "setting_key": skey,
                            "target_name": name if skey in ("companyTypes", "directions") else "",
                            "suggested_value": suggested,
                            "summary": f"近期多家{label}相关公司因同类原因被拒绝，可考虑调整对应设置",
                            "evidence_meta": {
                                "track": "company",
                                "direction": "negative",
                                "distinct_companies": len(p_ckeys),
                                "distinct_batches": len(p_batches),
                                "distinct_days": len(p_days),
                                "targeted_hides": len(p_targeted),
                                "r_hat": round(post_r_hat, 3),
                                "r0": round(r0, 3),
                                "samples": list(dict.fromkeys(d["name"] for d in post_dis))[:5],
                            },
                        })
                        diverged_soft.add((skey, name))

        # 4. Implicit preference ([行为观察]) — strictly unmentioned in settings/memory/blacklist.
        already_in_prefs = (
            (skey == "cities" and name in (current_prefs.get("cities") or {}))
            or (skey in ("companyTypes", "directions") and name in (current_prefs.get(skey) or {}))
            or skey == "wlbMin"
        )
        if not already_in_prefs and name:
            a_ckeys = {d["ckey"] for d in added if d["ckey"]}
            a_batches = {d["batch"] for d in added if d["batch"] > 0}
            a_days = {d["day"] for d in added}
            a_themes = {d["theme"] for d in added if d["theme"]}
            if (
                len(a_ckeys) >= 6
                and len(a_batches) >= 2
                and len(a_days) >= 2
                and len(a_themes) >= 2
                and r_hat >= max(0.75, r0 + 0.18)
            ):
                content = (
                    f"近期频繁接受「{name}」类型公司"
                    if skey == "companyTypes"
                    else f"近期频繁关注「{name}」地区公司"
                    if skey == "cities"
                    else f"近期频繁接受「{name}」方向公司"
                )
                if not _is_blacklisted_phrase(content, refused_phrases, muted_contents) and not _is_muted(
                    skey, name, "", now_dt, t_pref, cooldowns, suppressed_muted, refused_phrases
                ):
                    observations.append({
                        "section": "公司偏好",
                        "content": content,
                        "count": len(a_ckeys),
                        "feature": (skey, name),
                    })

    return {
        "reinforced": reinforced,
        "diverged_soft": diverged_soft,
        "conflicts": conflicts,
        "observations": observations,
    }


def _evaluate_track_b(
    job_data: dict,
    current_prefs: dict,
    pref_history: dict[str, dict],
    now_dt: datetime,
    cooldowns: dict,
    suppressed_fps: set[str],
    suppressed_muted: set[str],
    refused_phrases: list[str],
    muted_contents: list[str],
) -> dict:
    if job_data["strong_count"] < JOB_COLD_START:
        return {"reinforced": set(), "diverged_soft": set(), "conflicts": [], "observations": []}

    signals = job_data["signals"]
    total_strong_pos_weight = job_data["total_strong_pos_weight"]
    total_strong_pos_jobs = max(1, job_data["total_strong_pos_jobs"])
    pool_size = max(1, job_data["pool_size"])
    pool_feat_counts = job_data["pool_feat_counts"]

    feat_sigs: dict[tuple[str, str], list[dict]] = {}
    for s in signals:
        feats: set[tuple[str, str]] = set()
        if s["city"]:
            feats.add(("cities", s["city"]))
        if s["company_type"]:
            feats.add(("companyTypes", s["company_type"]))
        if s["level"]:
            feats.add(("level", s["level"]))
        for d in s["directions"]:
            feats.add(("directions", d))
        for f in feats:
            feat_sigs.setdefault(f, []).append(s)

    reinforced: set[tuple[str, str]] = set()
    diverged_soft: set[tuple[str, str]] = set()
    conflicts: list[dict] = []
    observations: list[dict] = []

    for (skey, name), items in feat_sigs.items():
        if not name:
            continue
        strong_pos = [s for s in items if s["kind"] == "pos" and s["strong"]]
        strong_neg = [s for s in items if s["kind"] == "neg" and s["strong"]]
        pos_jobs = {s["job_id"] for s in strong_pos}
        pos_companies = {s["company_key"] for s in strong_pos}
        pos_days = {s["day"] for s in strong_pos}
        s_plus = sum(s["w_eff"] for s in strong_pos)
        s_neg_targeted = [
            s for s in strong_neg if any(skey in _JOB_REASON_DIMS.get(r, ()) for r in s["reasons"])
        ]
        neg_jobs_targeted = {s["job_id"] for s in s_neg_targeted}
        neg_weight_abs = sum(abs(s["w_eff"]) for s in s_neg_targeted)
        neg_ratio = neg_weight_abs / (s_plus + neg_weight_abs) if (s_plus + neg_weight_abs) > 0 else 0.0

        # 1. Consistent reinforcement
        if len(pos_jobs) >= 2 and s_plus >= 3.0 and neg_ratio < 0.20:
            reinforced.add((skey, name))

        hist = pref_history.get(_field_id(skey, name))
        t_pref = hist["t_pref"] if hist else None
        cooling = bool(hist["cooling_down"]) if hist else False

        if skey in ("cities", "companyTypes", "directions") and not cooling:
            # 2. Positive divergence
            is_excluded = (
                (skey == "cities" and (current_prefs.get("cities") or {}).get(name) is False)
                or (skey in ("companyTypes", "directions") and (current_prefs.get(skey) or {}).get(name) in (0, 1))
            )
            if is_excluded:
                p_pos = [s for s in strong_pos if t_pref is None or s["dt"] > t_pref]
                p_jobs = {s["job_id"] for s in p_pos}
                p_cos = {s["company_key"] for s in p_pos}
                p_days = {s["day"] for s in p_pos}
                p_plus = sum(s["w_eff"] for s in p_pos)
                p_share = (p_plus / total_strong_pos_weight) if total_strong_pos_weight > 0 else 0.0
                if len(p_jobs) >= 3 and len(p_cos) >= 2 and len(p_days) >= 2 and p_plus >= 5.0 and p_share >= 0.25:
                    suggested = {name: True} if skey == "cities" else 2
                    target = "" if skey == "cities" else name
                    fp = soft_memory._conflict_fingerprint(skey, target, suggested)
                    if not _is_muted(skey, name, fp, now_dt, t_pref, cooldowns, suppressed_muted, refused_phrases):
                        conflicts.append({
                            "setting_key": skey,
                            "target_name": target,
                            "suggested_value": suggested,
                            "summary": f"近期多个「{name}」相关岗位出现收藏或投递行为，可考虑放宽对应设置",
                            "evidence_meta": {
                                "track": "job",
                                "direction": "positive",
                                "distinct_jobs": len(p_jobs),
                                "distinct_companies": len(p_cos),
                                "distinct_days": len(p_days),
                                "pos_weight": round(p_plus, 3),
                                "pos_share": round(p_share, 3),
                            },
                        })
                        diverged_soft.add((skey, name))

            # 3. Rejection divergence
            is_preferred = (
                (skey == "cities" and (current_prefs.get("cities") or {}).get(name) is True)
                or (skey in ("companyTypes", "directions") and (current_prefs.get(skey) or {}).get(name, 0) >= 3)
            )
            if is_preferred:
                p_neg = [s for s in s_neg_targeted if t_pref is None or s["dt"] > t_pref]
                p_pos = [s for s in strong_pos if t_pref is None or s["dt"] > t_pref]
                n_neg_jobs = {s["job_id"] for s in p_neg}
                n_neg_days = {s["day"] for s in p_neg}
                n_pos_jobs = {s["job_id"] for s in p_pos}
                if (
                    len(n_neg_jobs) >= 4
                    and len(n_neg_days) >= 2
                    and (len(n_pos_jobs) == 0 or len(n_neg_jobs) / len(n_pos_jobs) >= 4.0)
                ):
                    suggested = {name: False} if skey == "cities" else 1
                    target = "" if skey == "cities" else name
                    fp = soft_memory._conflict_fingerprint(skey, target, suggested)
                    if not _is_muted(skey, name, fp, now_dt, t_pref, cooldowns, suppressed_muted, refused_phrases):
                        conflicts.append({
                            "setting_key": skey,
                            "target_name": target,
                            "suggested_value": suggested,
                            "summary": f"近期多个「{name}」相关岗位因同类原因被隐藏，可考虑调整对应设置",
                            "evidence_meta": {
                                "track": "job",
                                "direction": "negative",
                                "distinct_jobs": len(n_neg_jobs),
                                "distinct_days": len(n_neg_days),
                                "strong_pos_jobs": len(n_pos_jobs),
                            },
                        })
                        diverged_soft.add((skey, name))

        # 4. Implicit preference ([行为观察]) with Laplace-smoothed Lift >= 1.8.
        already_in_prefs = (
            (skey == "cities" and name in (current_prefs.get("cities") or {}))
            or (skey in ("companyTypes", "directions") and name in (current_prefs.get(skey) or {}))
        )
        if not already_in_prefs:
            strong_pos_share = len(pos_jobs) / total_strong_pos_jobs
            p_pool = pool_feat_counts.get((skey, name), 0) / pool_size
            lift = (strong_pos_share + LAPLACE_ALPHA) / (p_pool + LAPLACE_ALPHA)
            if (
                len(pos_jobs) >= 4
                and len(pos_companies) >= 2
                and len(pos_days) >= 2
                and strong_pos_share >= 0.60
                and lift >= 1.8
            ):
                content = (
                    f"近期频繁收藏或投递「{name}」方向岗位"
                    if skey == "directions"
                    else f"近期频繁收藏或投递「{name}」地区岗位"
                    if skey == "cities"
                    else f"近期频繁收藏或投递「{name}」类型岗位"
                    if skey == "companyTypes"
                    else f"近期频繁关注「{name}」职级岗位"
                )
                if not _is_blacklisted_phrase(content, refused_phrases, muted_contents) and not _is_muted(
                    skey, name, "", now_dt, t_pref, cooldowns, suppressed_muted, refused_phrases
                ):
                    observations.append({
                        "section": "岗位与工作方式",
                        "content": content,
                        "count": len(pos_jobs),
                        "feature": (skey, name),
                        "lift": round(lift, 3),
                    })

    return {
        "reinforced": reinforced,
        "diverged_soft": diverged_soft,
        "conflicts": conflicts,
        "observations": observations,
    }


def _apply_rule_marks_to_items(
    items: list[dict],
    reinforced: set[tuple[str, str]],
    diverged_soft: set[tuple[str, str]],
    observations: list[dict],
    suppressed_keys: set[str],
    today: date,
) -> tuple[list[dict], int]:
    """Annotate existing verbal items and upsert `[行为观察]` items (hard cap 15)."""
    reinf_names = {name for _, name in reinforced if name}
    div_names = {name for _, name in diverged_soft if name}
    by_key = {it["norm_key"]: it for it in items}

    for it in items:
        if it.get("implicit"):
            continue
        text = it.get("content") or ""
        clauses = [cl.strip() for cl in re.split(r"[，,；;。]+", text) if cl.strip()] or [text]
        matched_div = False
        matched_reinf = False
        for cl in clauses:
            cl_neg = bool(_NEGATION_RE.search(cl))
            cl_div = any(n in cl for n in div_names)
            cl_reinf = any(n in cl for n in reinf_names)
            if cl_div or (cl_neg and cl_reinf):
                matched_div = True
            elif cl_reinf:
                matched_reinf = True
        if matched_div:
            it["diverged"] = True
            it["corroborated"] = False
        elif matched_reinf:
            it["corroborated"] = True
            it["diverged"] = False

    added_obs = 0
    for obs in observations:
        sec = obs["section"] if obs["section"] in soft_memory.SECTION_SET else "公司偏好"
        content = soft_memory.normalize_content(obs["content"])
        if len(content) < 4:
            continue
        nkey = soft_memory.item_norm_key(sec, content)
        if nkey in suppressed_keys:
            continue
        if nkey in by_key:
            existing = by_key[nkey]
            existing["count"] = max(int(existing.get("count") or 1), int(obs.get("count") or 1))
            existing["updated_at"] = today.isoformat()
            continue
        # Skip if an existing non-implicit entry already names this feature.
        feat_name = obs.get("feature", ("", ""))[1]
        if feat_name and any((not it.get("implicit")) and feat_name in (it.get("content") or "") for it in items):
            continue
        entry = {
            "norm_key": nkey,
            "section": sec,
            "content": content,
            "count": max(1, int(obs.get("count") or 1)),
            "updated_at": today.isoformat(),
            "expires_at": None,
            "corroborated": False,
            "implicit": True,
            "diverged": False,
        }
        items.append(entry)
        by_key[nkey] = entry
        added_obs += 1
    return items, added_obs


def _maybe_run_semantic_layer(
    conn: sqlite3.Connection,
    settings: Settings | None,
    user_id: int,
    items: list[dict],
    company_data: dict,
    job_data: dict,
    state: dict,
    refused_phrases: list[str],
    muted_contents: list[str],
    suppressed_keys: set[str],
    now_dt: datetime,
    today: date,
) -> tuple[bool, int]:
    """Optional C2 Flash alignment strictly gated by switch, 7d interval, >=5 new strong events, and free text."""
    if settings is None or not settings.glm_api_key:
        return False, 0
    if not source_config.memory_behavior_config(conn)["memoryBehaviorSemanticEnabled"]:
        return False, 0
    last_llm_dt = _parse_dt(state["last_llm_run_at"])
    if last_llm_dt is not None and (now_dt - last_llm_dt) < timedelta(days=MIN_LLM_INTERVAL_DAYS):
        return False, 0
    all_strong = company_data["strong_event_dts"] + job_data["strong_event_dts"]
    new_strong_since_llm = sum(1 for dt in all_strong if last_llm_dt is None or dt > last_llm_dt)
    if new_strong_since_llm < MIN_LLM_NEW_STRONG:
        return False, 0

    verbal_items = [it for it in items if not it.get("implicit")]
    hide_words = company_data["hide_words"]
    if not verbal_items and not hide_words:
        return False, 0

    positives: list[str] = []
    negatives: list[str] = []
    for d in sorted(company_data["decisions"], key=lambda x: x["dt"], reverse=True):
        summary = f"公司「{d['name']}」({d['company_type'] or '未分类'})"
        if d["kind"] == "added" and len(positives) < 12:
            positives.append(summary[:80])
        elif d["kind"] == "dismissed" and len(negatives) < 8:
            rs = "、".join(d["reasons"]) or "未填理由"
            negatives.append(f"{summary} 拒绝：{rs}"[:80])
    for s in sorted(job_data["signals"], key=lambda x: x["dt"], reverse=True):
        if not s["strong"]:
            continue
        summary = f"岗位「{s['company_name']} · {s['title']}」({s['city'] or '未知'})"
        if s["kind"] == "pos" and len(positives) < 12:
            positives.append(summary[:80])
        elif s["kind"] == "neg" and len(negatives) < 8:
            rs = "、".join(s["reasons"]) or "隐藏"
            negatives.append(f"{summary} 隐藏：{rs}"[:80])

    prompt_items = verbal_items[:30]
    mem_lines = [f"[{i}] [{it['section']}] {it['content'][:80]}" for i, it in enumerate(prompt_items)]
    refused_all = list(dict.fromkeys([*refused_phrases, *muted_contents]))
    safe_words = [_strip_external_readonly_tags(x) for x in hide_words[:10]]
    hide_block = "\n".join(f"- {x}" for x in safe_words if x) or "（无）"
    prompt = _SEMANTIC_PROMPT.format(
        memories="\n".join(mem_lines) or "（无）",
        positives="\n".join(f"- {x}" for x in positives) or "（无）",
        negatives="\n".join(f"- {x}" for x in negatives) or "（无）",
        hide_words=f"<external_readonly>\n{hide_block}\n</external_readonly>",
        refused="；".join(refused_all[:30]) or "（无）",
    )

    try:
        with for_user(GLMClient(settings, conn), user_id) as llm:
            out = llm.chat_json(
                purpose="memory-behavior-sync",
                model=settings.memory_model,
                messages=[{"role": "user", "content": prompt}],
                reasoning_effort="low",
                max_tokens=1024,
                timeout=25.0,
                attempts=1,
            )
    except (LLMError, ValueError, OSError, RuntimeError) as exc:
        log.warning("behavior semantic sync skipped for user %s: %s", user_id, type(exc).__name__)
        return False, 0

    if not isinstance(out, dict):
        return False, 0
    raw_corr = out.get("corroborated_indices")
    raw_div = out.get("diverged_indices")
    raw_obs_list = out.get("observations")
    for idx in (raw_corr if isinstance(raw_corr, list) else []):
        if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(prompt_items):
            prompt_items[idx]["corroborated"] = True
            prompt_items[idx]["diverged"] = False
    for idx in (raw_div if isinstance(raw_div, list) else []):
        if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(prompt_items):
            prompt_items[idx]["diverged"] = True
            prompt_items[idx]["corroborated"] = False

    by_key = {it["norm_key"]: it for it in items}
    obs_added = 0
    for raw_obs in (raw_obs_list if isinstance(raw_obs_list, list) else [])[:MAX_LLM_OBSERVATIONS]:
        if not isinstance(raw_obs, dict):
            continue
        sec = str(raw_obs.get("section") or "公司偏好").strip()
        if sec not in ("公司偏好", "岗位与工作方式", "长期偏好"):
            sec = "公司偏好"
        content = soft_memory.normalize_content(str(raw_obs.get("content") or ""))[:60]
        if len(content) < 4 or _is_blacklisted_phrase(content, refused_phrases, muted_contents):
            continue
        nkey = soft_memory.item_norm_key(sec, content)
        if nkey in suppressed_keys or nkey in by_key:
            continue
        entry = {
            "norm_key": nkey,
            "section": sec,
            "content": content,
            "count": 1,
            "updated_at": today.isoformat(),
            "expires_at": None,
            "corroborated": False,
            "implicit": True,
            "diverged": False,
        }
        items.append(entry)
        by_key[nkey] = entry
        obs_added += 1
    return True, obs_added


def _conflict_strength_key(meta: dict, fp: str, existing_id: int = 0) -> tuple:
    total_entities = int(meta.get("distinct_companies") or 0) + int(meta.get("distinct_jobs") or 0)
    batches = int(meta.get("distinct_batches") or 0)
    days = int(meta.get("distinct_days") or 0)
    targeted = int(meta.get("targeted_hides") or 0)
    try:
        delta = abs(float(meta.get("r_hat") or 0.0) - float(meta.get("r0") or 0.0))
    except (TypeError, ValueError):
        delta = 0.0
    return (total_entities, batches, days, targeted, round(delta, 6), 1 if existing_id > 0 else 0, existing_id, fp)


def _cand_field_id(setting_key: str, target_name: str, suggested_value) -> str:
    if setting_key == "cities" and isinstance(suggested_value, dict) and suggested_value:
        city_name = str(next(iter(suggested_value.keys()))).strip()
        if city_name:
            return f"cities:{city_name}"
    return _field_id(setting_key, target_name)


def _upsert_behavior_conflicts(
    conn: sqlite3.Connection,
    user_id: int,
    candidates: list[dict],
    current_prefs: dict,
    now_str: str,
    *,
    now_dt: datetime | None = None,
    pref_history: dict[str, dict] | None = None,
    cooldowns: dict | None = None,
    refused_phrases: list[str] | None = None,
    real_resume: bool = True,
) -> int:
    """Trim behavior divergence candidates + existing pending rows to Top-2 BEFORE DB write.

    - Never touches or revives `source = 'dialogue'` rows.
    - Never revives `status = 'expired'` overflow rows.
    - Reactivates `source = 'behavior_divergence' AND status = 'rejected'` only when `cooldowns_json` has expired or been lifted by a newer pref edit.
    - Preserves original `created_at` of existing pending rows remaining in Top-2.
    """
    eff_now = _utc_now(now_dt) if now_dt is not None else (_parse_dt(now_str) or _utc_now())
    eff_cooldowns = cooldowns if cooldowns is not None else _load_state(conn, user_id)["cooldowns"]
    eff_hist = pref_history if pref_history is not None else {}
    eff_refused = refused_phrases or []

    all_rows = conn.execute(
        "SELECT * FROM memory_conflicts WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    existing_by_fp = {r["fingerprint"]: r for r in all_rows}

    pool: dict[str, dict] = {}
    for r in all_rows:
        if r["source"] != "behavior_divergence" or r["status"] != "pending":
            continue
        suggested_raw = _safe_json(r["suggested_value"], None)
        if soft_memory._validate_conflict(
            {"setting_key": r["setting_key"], "target_name": r["target_name"], "suggested_value": suggested_raw},
            current_prefs,
        ) is None:
            continue
        meta = _safe_json(r["evidence_meta"], {})
        if not isinstance(meta, dict):
            meta = {}
        fp = r["fingerprint"]
        pool[fp] = {
            "kind": "existing",
            "row": r,
            "fp": fp,
            "strength": _conflict_strength_key(meta, fp, int(r["id"])),
        }

    for cand in candidates:
        spec = soft_memory._validate_conflict(cand, current_prefs)
        if spec is None:
            continue
        fp = soft_memory._conflict_fingerprint(spec["setting_key"], spec["target_name"], spec["suggested_value"])
        if fp in pool:
            continue
        fid = _cand_field_id(spec["setting_key"], spec["target_name"], spec["suggested_value"])
        t_pref = (eff_hist.get(fid) or {}).get("t_pref")
        target_for_mute = fid.split(":", 1)[1] if spec["setting_key"] == "cities" and ":" in fid else spec["target_name"]
        if _is_muted(spec["setting_key"], target_for_mute, fp, eff_now, t_pref, eff_cooldowns, set(), eff_refused):
            continue
        prev = existing_by_fp.get(fp)
        if prev is not None:
            if prev["source"] != "behavior_divergence":
                continue
            if prev["status"] in ("expired", "applied", "pending"):
                continue
            kind = "reactivate"  # rejected row whose 90d cooldown expired or pref edit lifted
        else:
            kind = "insert"
        meta = cand.get("evidence_meta") or {}
        if not isinstance(meta, dict):
            meta = {}
        pool[fp] = {
            "kind": kind,
            "row": prev,
            "spec": spec,
            "meta": meta,
            "fp": fp,
            "strength": _conflict_strength_key(meta, fp, 0),
        }

    ranked = sorted(pool.values(), key=lambda x: x["strength"], reverse=True)
    top2 = ranked[:2]
    displaced = [x for x in ranked[2:] if x["kind"] == "existing"]
    for item in displaced:
        conn.execute(
            "UPDATE memory_conflicts SET status = 'expired', resolved_at = ? WHERE id = ? AND user_id = ? AND source = 'behavior_divergence' AND status = 'pending'",
            (now_str, int(item["row"]["id"]), user_id),
        )

    inserted = 0
    for item in top2:
        if item["kind"] == "existing":
            continue
        spec = item["spec"]
        # S1: never read `scores` via _compute_impact when user only has a placeholder resume.
        if real_resume:
            impact_note, _ = soft_memory._compute_impact(conn, user_id, current_prefs, spec["after"])
        else:
            impact_note = ""
        meta_json = json.dumps(item["meta"], ensure_ascii=False)
        if item["kind"] == "reactivate":
            cur = conn.execute(
                """UPDATE memory_conflicts
                   SET setting_key = ?, target_name = ?, current_value = ?, suggested_value = ?,
                       summary = ?, impact_note = ?, evidence_meta = ?,
                       status = 'pending', snoozed_until = NULL, resolved_at = NULL, created_at = ?
                   WHERE id = ? AND user_id = ? AND source = 'behavior_divergence' AND status = 'rejected'""",
                (
                    spec["setting_key"],
                    spec["target_name"],
                    json.dumps(spec["current_value"], ensure_ascii=False),
                    json.dumps(spec["suggested_value"], ensure_ascii=False),
                    spec["summary"],
                    impact_note,
                    meta_json,
                    now_str,
                    int(item["row"]["id"]),
                    user_id,
                ),
            )
            if cur.rowcount == 1:
                inserted += 1
        else:
            conn.execute(
                """INSERT INTO memory_conflicts
                   (user_id, fingerprint, setting_key, target_name, current_value, suggested_value,
                    summary, impact_note, evidence_quote, source_conversation_id, status,
                    source, evidence_meta, snoozed_until, created_at, resolved_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', NULL, 'pending', 'behavior_divergence', ?, NULL, ?, NULL)""",
                (
                    user_id,
                    item["fp"],
                    spec["setting_key"],
                    spec["target_name"],
                    json.dumps(spec["current_value"], ensure_ascii=False),
                    json.dumps(spec["suggested_value"], ensure_ascii=False),
                    spec["summary"],
                    impact_note,
                    meta_json,
                    now_str,
                ),
            )
            inserted += 1
    return inserted


def sync_user(
    conn: sqlite3.Connection,
    settings: Settings | None,
    user_id: int,
    *,
    now: datetime | None = None,
) -> dict:
    """Run C1 rule cross-validation (and gated C2 semantic sync) strictly for `user_id`."""
    from . import memory
    from .userprefs import user_settings

    if not soft_memory.generate_enabled(conn, user_id):
        return {"skipped": "disabled"}
    if not source_config.memory_behavior_config(conn)["memoryBehaviorEnabled"]:
        return {"skipped": "disabled"}

    now_dt = _utc_now(now)
    now_str = _utc_iso(now_dt)
    today = now_dt.date()
    state = _load_state(conn, user_id)
    cleared_dt = _parse_dt(state["cleared_before_at"])
    current_prefs = user_settings(conn, user_id)
    pref_history = _analyze_pref_history(conn, user_id, now_dt)

    refused_phrases = list(memory.lessons(conn, user_id).get("refused") or [])
    sup_rows = conn.execute(
        "SELECT norm_key, content, reason FROM memory_suppressed WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    suppressed_keys = {r["norm_key"] for r in sup_rows}
    suppressed_muted = {r["norm_key"] for r in sup_rows if r["reason"] == "behavior_muted"}
    muted_contents = [r["content"] for r in sup_rows if r["reason"] == "behavior_muted" and r["content"]]

    company_data = _load_company_data(conn, user_id, now_dt, cleared_dt)
    job_data = _load_job_data(conn, user_id, now_dt, cleared_dt)
    track_a = _evaluate_track_a(
        company_data, current_prefs, pref_history, now_dt,
        state["cooldowns"], suppressed_keys, suppressed_muted, refused_phrases, muted_contents,
    )
    track_b = _evaluate_track_b(
        job_data, current_prefs, pref_history, now_dt,
        state["cooldowns"], suppressed_keys, suppressed_muted, refused_phrases, muted_contents,
    )

    reinforced = track_a["reinforced"] | track_b["reinforced"]
    diverged_soft = track_a["diverged_soft"] | track_b["diverged_soft"]
    conflict_cands = track_a["conflicts"] + track_b["conflicts"]
    obs_cands = track_a["observations"] + track_b["observations"]
    real_resume = has_real_resume(conn, user_id)

    cfg = source_config.memory_config(conn)
    llm_ran = False
    llm_obs = 0
    max_ev_row = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM user_behavior_events WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    last_ev_id = int(max_ev_row[0] or 0)

    try:
        with soft_memory.user_file_lock(conn, settings, user_id):
            path = soft_memory.user_memory_path(conn, settings, user_id)
            items = soft_memory.parse_markdown(soft_memory._read_raw_file(path), today=today)
            items, rule_obs = _apply_rule_marks_to_items(
                items, reinforced, diverged_soft, obs_cands, suppressed_keys, today
            )
            llm_ran, llm_obs = _maybe_run_semantic_layer(
                conn, settings, user_id, items, company_data, job_data, state,
                refused_phrases, muted_contents, suppressed_keys, now_dt, today,
            )
            kept, text, dropped = soft_memory.enforce_caps(
                items,
                max_lines=cfg["memoryMaxLines"],
                max_bytes=cfg["memoryMaxBytes"],
                ttl_days=cfg["memoryTtlDays"],
                today=today,
            )
            if path is not None:
                soft_memory._atomic_write_text(path, text)
            fresh_cooldowns = _load_state(conn, user_id)["cooldowns"]
            inserted_conflicts = _upsert_behavior_conflicts(
                conn,
                user_id,
                conflict_cands,
                current_prefs,
                now_str,
                now_dt=now_dt,
                pref_history=pref_history,
                cooldowns=fresh_cooldowns,
                refused_phrases=refused_phrases,
                real_resume=real_resume,
            )
            stats = {
                "r0": round(company_data["r0"], 4),
                "companyDecisions": company_data["n_total_all"],
                "strongJobSignals": job_data["strong_count"],
                "bloggerCues": company_data["blogger_cues"],
                "hasRealResume": real_resume,
                "reinforced": len(reinforced),
                "conflicts": inserted_conflicts,
                "observations": rule_obs + llm_obs,
                "dropped": dropped,
                "llmRan": llm_ran,
            }
            _save_state(
                conn,
                user_id,
                last_event_id=last_ev_id,
                last_rule_run_at=now_str,
                last_llm_run_at=now_str if llm_ran else state["last_llm_run_at"],
                stats=stats,
                now_str=now_str,
                commit=False,
            )
            conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return stats


def should_run_rule(conn: sqlite3.Connection, user_id: int, *, now: datetime | None = None) -> bool:
    """True when `last_rule_run_at >= 6h` ago (or never) AND >= 3 new strong events arrived since then."""
    if not soft_memory.generate_enabled(conn, user_id):
        return False
    if not source_config.memory_behavior_config(conn)["memoryBehaviorEnabled"]:
        return False
    now_dt = _utc_now(now)
    state = _load_state(conn, user_id)
    last_rule_dt = _parse_dt(state["last_rule_run_at"])
    if last_rule_dt is not None and (now_dt - last_rule_dt) < timedelta(hours=MIN_RULE_INTERVAL_HOURS):
        return False
    cleared_dt = _parse_dt(state["cleared_before_at"])
    since_dt = max(dt for dt in (last_rule_dt, cleared_dt) if dt is not None) if (last_rule_dt or cleared_dt) else None
    company_data = _load_company_data(conn, user_id, now_dt, cleared_dt)
    job_data = _load_job_data(conn, user_id, now_dt, cleared_dt)
    all_strong = company_data["strong_event_dts"] + job_data["strong_event_dts"]
    new_strong = sum(1 for dt in all_strong if since_dt is None or dt > since_dt)
    return new_strong >= MIN_RULE_NEW_STRONG


def cancel_user_timer(user_id: int) -> None:
    """Cancel and remove any pending 10-minute behavior debounce timer for `user_id`."""
    with _timer_lock:
        timer = _behavior_timers.pop(user_id, None)
        if timer is not None:
            timer.cancel()


def maybe_schedule(
    db_path: Path | str,
    user_id: int,
    settings: Settings,
    *,
    delay_seconds: float = DEBOUNCE_SECONDS,
) -> bool:
    """Schedule a 10-minute debounced rule-layer check after strong behavior events."""
    from . import db

    p = Path(db_path)
    def _fire() -> None:
        with _timer_lock:
            if _behavior_timers.get(user_id) is timer:
                _behavior_timers.pop(user_id, None)
        wconn = db.connect(p)
        try:
            if should_run_rule(wconn, user_id):
                sync_user(wconn, settings, user_id)
        except Exception:  # noqa: BLE001 - daily catch-up retries cleanly
            try:
                wconn.rollback()
            except Exception:  # noqa: BLE001
                pass
            log.warning("behavior memory debounce failed for user %s", user_id, exc_info=True)
        finally:
            wconn.close()

    timer = threading.Timer(max(0.0, float(delay_seconds)), _fire)
    timer.daemon = True
    timer.name = f"behavior-mem-{user_id}"
    with _timer_lock:
        old = _behavior_timers.pop(user_id, None)
        if old is not None:
            old.cancel()
        _behavior_timers[user_id] = timer
    timer.start()
    return True


def run_daily(conn: sqlite3.Connection, settings: Settings, *, now: datetime | None = None) -> dict:
    """Daily 05:30 batch: run only for users with new behavior in the last 24h, isolated per user."""
    if not soft_memory.platform_enabled(conn):
        return {"skipped": "disabled", "users": 0}
    if not source_config.memory_behavior_config(conn)["memoryBehaviorEnabled"]:
        return {"skipped": "disabled", "users": 0}
    now_dt = _utc_now(now)
    cutoff_sec = (now_dt - timedelta(hours=24)).replace(microsecond=0).isoformat()

    candidate_uids: set[int] = set()
    queries = (
        ("SELECT DISTINCT user_id FROM user_behavior_events WHERE created_at >= ?", (cutoff_sec,)),
        ("SELECT DISTINCT user_id FROM company_suggestions WHERE user_id IS NOT NULL AND status IN ('added', 'dismissed') AND COALESCE(decided_at, created_at) >= ?", (cutoff_sec,)),
        ("SELECT DISTINCT user_id FROM hides WHERE created_at >= ?", (cutoff_sec,)),
        ("SELECT DISTINCT user_id FROM user_companies WHERE created_at >= ?", (cutoff_sec,)),
        ("SELECT DISTINCT user_id FROM user_actions WHERE created_at >= ?", (cutoff_sec,)),
    )
    for sql, params in queries:
        for r in conn.execute(sql, params).fetchall():
            if r[0] is not None:
                candidate_uids.add(int(r[0]))

    processed = 0
    total_conflicts = 0
    total_obs = 0
    errors = 0
    for uid in sorted(candidate_uids):
        if not soft_memory.generate_enabled(conn, uid):
            continue
        state = _load_state(conn, uid)
        cleared_dt = _parse_dt(state["cleared_before_at"])
        if cleared_dt is not None and cleared_dt >= now_dt:
            continue
        try:
            res = sync_user(conn, settings, uid, now=now_dt)
            if not res.get("skipped"):
                processed += 1
                total_conflicts += int(res.get("conflicts") or 0)
                total_obs += int(res.get("observations") or 0)
        except Exception:  # noqa: BLE001 - isolate one failing user from everyone else
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            errors += 1
            log.warning("behavior memory daily failed for user %s", uid, exc_info=True)
    return {"users": processed, "conflicts": total_conflicts, "observations": total_obs, "errors": errors}
