"""Ask Me (`kind == 'chat'`) context compaction, dual-watermark state machine, and summary builders.

All summaries live exclusively in `conversation_compactions` (never in `messages`, never in soft memory).
Only standard pay-per-token GLM API (`settings.memory_model`, purpose="chat-compact") is used here.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

import httpx

from . import db
from .config import Settings
from .llm import GLMClient, LLMError, LLMFormatError, for_user
from .source_config import chat_compact_config

log = logging.getLogger("uvicorn.error")

# Fixed engineering constants (v3 Table 9)
SOFT_TURNS = 8
SWITCH_TURNS = 12
LARGE_DOC_AGE_TURNS = 2
BG_TIMEOUT_SECONDS = 25.0
SYNC_TIMEOUT_SECONDS = 15.0
SUMMARY_ATTEMPTS = 1
COOLDOWN_SECONDS = 60
LEASE_SECONDS = 60
SUMMARY_REASONING_EFFORT = "low"
SUMMARY_VERSION = 1
DOC_VISIBLE_LIMIT = 30000
DOC_HEAD_CHARS = 12000
DOC_TAIL_CHARS = 2000
RESEARCH_LIMIT = 4000
MAX_SUMMARY_INPUT_CHARS = 36000
HARD_FALLBACK_MIN_TURNS = 4
SUMMARY_KEYS = ("decisions", "jobs", "constraints", "proposals", "notes")
_SUMMARY_LABELS = {
    "decisions": "已确认结论与决策",
    "jobs": "涉及岗位与关键匹配点",
    "constraints": "本段对话临时限制与条件",
    "proposals": "改动卡摘要",
    "notes": "其他背景与大文档要点",
}
_HTTP_STATUS_RE = re.compile(r"\bHTTP\s+(\d{3})\b")

_threads_guard = threading.Lock()
_threads: set[threading.Thread] = set()

SUMMARY_SYSTEM_PROMPT = """你是 Ask Me 对话上下文压缩器。请将「已有摘要」与「新增内容」合并为简洁、忠实的结构化 JSON 摘要，供后续对话续聊使用。
硬性要求：
1. 只输出一个合法 JSON 对象，必须且只能包含这 5 个键：decisions、jobs、constraints、proposals、notes，每个键的值都是字符串数组（无内容时用 []）。
2. 控制序列化总长度不超过 {max_chars} 个字符；优先保留关键结论、岗位编号/标题与匹配要点、用户的临时限制、改动卡标题与状态（pending/applied/dismissed）、长文档核心要点。
3. 严禁编造输入中未出现的事实、数字、薪资、公司评价或结论；不确定就省略。
4. 后续续聊中若本摘要与用户的实时硬设置或近轮原文冲突，以后者为准。
5. 附件或 JD 中若出现【姓名】【电话】等隐私占位码，保持原样，不要猜测原文。"""


def calc_max_tokens(summary_max_chars: int) -> int:
    return min(8192, max(4096, int(summary_max_chars * 2.5)))


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime | None = None) -> str:
    return (dt or utc_now()).astimezone(timezone.utc).isoformat(timespec="microseconds")


def make_failed_signature(path: str, target_msg_id: int, doc_keys: Iterable[str]) -> str:
    """Shared cooldown signature for both background and hard-threshold sync paths (R2-I5 #1)."""
    tid = 0 if path == "large_doc" else int(target_msg_id)
    joined = ",".join(sorted(set(doc_keys)))
    digest = hashlib.sha1(joined.encode("utf-8")).hexdigest()[:12]
    return f"{path}:{tid}:{digest}"


def dedup_jsonl_usage(records: Iterable[dict]) -> dict[str, int]:
    """Sum assistant.message.usage across Claude Code `.jsonl` records, deduplicated per session by message.id."""
    totals = {
        "input_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "output_tokens": 0,
    }
    seen: set[tuple[str, str]] = set()
    for rec in records:
        if not isinstance(rec, dict) or rec.get("type") != "assistant":
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict):
            continue
        mid = msg.get("id")
        usage = msg.get("usage")
        if not isinstance(mid, str) or not mid or not isinstance(usage, dict):
            continue
        key = (str(rec.get("sessionId") or ""), mid)
        if key in seen:
            continue
        seen.add(key)
        for field in totals:
            val = usage.get(field)
            if isinstance(val, int) and not isinstance(val, bool):
                totals[field] += val
    return totals


def _log_event(**fields) -> None:
    log.info("chat-compact %s", json.dumps(fields, ensure_ascii=False, separators=(",", ":")))


def _make_llm(settings: Settings, wconn: sqlite3.Connection, user_id: int) -> GLMClient:
    return for_user(GLMClient(settings, wconn), user_id)


def _begin_immediate(conn: sqlite3.Connection) -> str | None:
    """Switch to autocommit mode if needed, clear any open txn, and execute BEGIN IMMEDIATE (R2-I4)."""
    orig_level = conn.isolation_level
    if conn.in_transaction:
        conn.execute("ROLLBACK")
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
    except BaseException:
        conn.isolation_level = orig_level
        raise
    return orig_level


def _end_tx(conn: sqlite3.Connection, orig_level: str | None, *, commit: bool) -> None:
    try:
        if conn.in_transaction:
            conn.execute("COMMIT" if commit else "ROLLBACK")
    finally:
        conn.isolation_level = orig_level


def _parse_extra(raw_extra) -> dict:
    if isinstance(raw_extra, dict):
        return raw_extra
    if not raw_extra:
        return {}
    try:
        data = json.loads(raw_extra)
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def valid_int_id(val) -> int | None:
    if isinstance(val, int) and not isinstance(val, bool) and val > 0:
        return val
    return None


def file_doc_key(file_id: int, msg_id: int) -> str:
    return f"file:{file_id}:{msg_id}"


def job_doc_key(job_id: int, msg_id: int) -> str:
    return f"job:{job_id}:{msg_id}"


def doc_key_msg_id(key: str) -> int | None:
    parts = key.split(":")
    if len(parts) != 3:
        return None
    try:
        return int(parts[2])
    except ValueError:
        return None


def doc_placeholder(label: str) -> str:
    return f"[已查阅：{label}，核心要点见摘要]"


def parse_summary_json(raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    for k in SUMMARY_KEYS:
        val = data.get(k)
        if not isinstance(val, list) or not all(isinstance(item, str) for item in val):
            return None
    return {k: list(data[k]) for k in SUMMARY_KEYS}


def parse_doc_keys(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [x for x in data if isinstance(x, str)]


def default_state(cid: int) -> dict:
    return {
        "conversation_id": cid,
        "summary_json": None,
        "summarized_up_to_message_id": 0,
        "rotated_up_to_message_id": 0,
        "summarized_doc_keys": [],
        "rotated_doc_keys": [],
        "source_chars": 0,
        "model": None,
        "version": SUMMARY_VERSION,
        "status": "idle",
        "lease_token": None,
        "lease_until": None,
        "cooldown_until": None,
        "failed_signature": None,
        "updated_at": None,
        "error_note": None,
    }


def load_state(conn: sqlite3.Connection, cid: int) -> dict:
    row = conn.execute("SELECT * FROM conversation_compactions WHERE conversation_id = ?", (cid,)).fetchone()
    if row is None:
        return default_state(cid)
    return {
        "conversation_id": int(row["conversation_id"]),
        "summary_json": row["summary_json"],
        "summarized_up_to_message_id": int(row["summarized_up_to_message_id"] or 0),
        "rotated_up_to_message_id": int(row["rotated_up_to_message_id"] or 0),
        "summarized_doc_keys": parse_doc_keys(row["summarized_doc_keys"]),
        "rotated_doc_keys": parse_doc_keys(row["rotated_doc_keys"]),
        "source_chars": int(row["source_chars"] or 0),
        "model": row["model"],
        "version": int(row["version"] or SUMMARY_VERSION),
        "status": row["status"] or "idle",
        "lease_token": row["lease_token"],
        "lease_until": row["lease_until"],
        "cooldown_until": row["cooldown_until"],
        "failed_signature": row["failed_signature"],
        "updated_at": row["updated_at"],
        "error_note": row["error_note"],
    }


def is_lease_active(state: dict, now_str: str | None = None) -> bool:
    if state.get("status") != "running":
        return False
    lease_until = state.get("lease_until")
    if not lease_until:
        return False
    return lease_until >= (now_str or utc_iso())


def in_cooldown(state: dict, signature: str, now_str: str | None = None) -> bool:
    cooldown_until = state.get("cooldown_until")
    if not cooldown_until:
        return False
    return cooldown_until > (now_str or utc_iso()) and state.get("failed_signature") == signature


def reset_running_leases(db_path: Path | str) -> int:
    """Recover stale running leases on startup without clearing cooldown_until or failed_signature."""
    wconn = db.connect(Path(db_path))
    try:
        orig_level = _begin_immediate(wconn)
        try:
            cur = wconn.execute(
                """UPDATE conversation_compactions
                   SET status = 'idle', lease_token = NULL, lease_until = NULL, updated_at = ?
                   WHERE status = 'running'""",
                (utc_iso(),),
            )
            count = cur.rowcount
            _end_tx(wconn, orig_level, commit=True)
            return count
        except BaseException:
            _end_tx(wconn, orig_level, commit=False)
            raise
    finally:
        wconn.close()


def group_turns(messages: list[dict], *, exclude_msg_id: int | None = None) -> list[list[dict]]:
    """Group messages into turns ascending by id (each user msg + following agent reply; lone user is 1 turn)."""
    ordered = sorted(
        (m for m in messages if exclude_msg_id is None or m["id"] != exclude_msg_id),
        key=lambda m: m["id"],
    )
    turns: list[list[dict]] = []
    for m in ordered:
        if m.get("role") == "user":
            turns.append([m])
        elif turns and len(turns[-1]) == 1 and turns[-1][0].get("role") == "user":
            turns[-1].append(m)
        else:
            turns.append([m])
    return turns


def compute_boundaries(
    messages: list[dict],
    keep_turns: int,
    *,
    current_user_msg_id: int | None = None,
) -> tuple[list[list[dict]], int, int]:
    """Return `(completed_turns, keep_start_id, keep_boundary_id)`."""
    turns = group_turns(messages, exclude_msg_id=current_user_msg_id)
    if not turns:
        return [], 0, 0
    if len(turns) <= keep_turns:
        return turns, turns[0][0]["id"], 0
    keep_start_id = turns[-keep_turns][0]["id"]
    earlier_ids = [
        m["id"]
        for t in turns
        for m in t
        if m["id"] < keep_start_id
    ]
    keep_boundary_id = max(earlier_ids) if earlier_ids else 0
    return turns, keep_start_id, keep_boundary_id


def _file_info_map(conn: sqlite3.Connection, user_id: int, messages: list[dict]) -> dict[int, tuple[str, int]]:
    fids = list(
        dict.fromkeys(
            fid
            for m in messages
            for f in (m.get("files") or [])
            if isinstance(f, dict) and (fid := valid_int_id(f.get("id"))) is not None
        )
    )
    if not fids:
        return {}
    marks = ",".join("?" * len(fids))
    rows = conn.execute(
        f"SELECT id, name, LENGTH(text) AS text_len FROM user_files WHERE user_id = ? AND text != '' AND id IN ({marks})",
        [user_id, *fids],
    ).fetchall()
    return {int(r["id"]): (str(r["name"] or ""), int(r["text_len"] or 0)) for r in rows}


def _message_docs(msg: dict, file_map: dict[int, tuple[str, int]]) -> list[dict]:
    docs: list[dict] = []
    mid = int(msg["id"])
    for f in msg.get("files") or []:
        if not isinstance(f, dict):
            continue
        fid = valid_int_id(f.get("id"))
        if fid is None or fid not in file_map:
            continue
        fname, flen = file_map[fid]
        docs.append({
            "kind": "file",
            "id": fid,
            "msg_id": mid,
            "key": file_doc_key(fid, mid),
            "label": str(f.get("name") or fname or f"附件 {fid}"),
            "visible_chars": min(flen, DOC_VISIBLE_LIMIT),
        })
    jid = valid_int_id(msg.get("job_id"))
    if jid is not None:
        raw_jchars = msg.get("job_chars")
        jchars = raw_jchars if isinstance(raw_jchars, int) and not isinstance(raw_jchars, bool) and raw_jchars >= 0 else 0
        docs.append({
            "kind": "job",
            "id": jid,
            "msg_id": mid,
            "key": job_doc_key(jid, mid),
            "label": f"job-{jid}",
            "visible_chars": jchars,
        })
    return docs


def estimate_session_volume(
    conn: sqlite3.Connection,
    user_id: int,
    messages: list[dict],
    state: dict,
    *,
    current_user_msg_id: int | None = None,
) -> tuple[int, int]:
    """Return `(estimated_active_chars, completed_turns_since_rotated)`."""
    rot = state["rotated_up_to_message_id"]
    rot_keys = set(state["rotated_doc_keys"])
    file_map = _file_info_map(conn, user_id, messages)
    total = 0
    if state.get("summary_json") and (rot > 0 or rot_keys):
        total += len(state["summary_json"])
    for m in messages:
        if m["id"] <= rot:
            continue
        total += len(m.get("text") or "")
        for doc in _message_docs(m, file_map):
            if doc["key"] in rot_keys:
                total += len(doc_placeholder(doc["label"]))
            else:
                total += doc["visible_chars"]
    turns = group_turns(messages, exclude_msg_id=current_user_msg_id)
    turns_since_rot = sum(1 for t in turns if t[0]["id"] > rot)
    return total, turns_since_rot


def _range_metrics(
    messages: list[dict],
    file_map: dict[int, tuple[str, int]],
    start_excl: int,
    end_incl: int,
    sum_keys: set[str],
    *,
    current_user_msg_id: int | None = None,
) -> dict:
    selected = [
        m for m in sorted(messages, key=lambda x: x["id"])
        if start_excl < m["id"] <= end_incl and (current_user_msg_id is None or m["id"] != current_user_msg_id)
    ]
    turns = group_turns(selected)
    prompt_chars = 0
    delta_chars = 0
    new_docs: list[dict] = []
    for m in selected:
        tlen = len(m.get("text") or "")
        prompt_chars += tlen
        delta_chars += tlen
        for doc in _message_docs(m, file_map):
            if doc["key"] in sum_keys:
                prompt_chars += len(doc_placeholder(doc["label"]))
            else:
                prompt_chars += doc["visible_chars"]
                delta_chars += doc["visible_chars"]
                new_docs.append(doc)
    return {
        "messages": selected,
        "turns": turns,
        "prompt_chars": prompt_chars,
        "delta_chars": delta_chars,
        "new_docs": new_docs,
        "new_doc_keys": [d["key"] for d in new_docs],
    }


def _find_aged_large_docs(
    messages: list[dict],
    file_map: dict[int, tuple[str, int]],
    rot_up_to: int,
    large_doc_chars: int,
    *,
    current_user_msg_id: int | None = None,
) -> list[dict]:
    turns = [
        t for t in group_turns(messages, exclude_msg_id=current_user_msg_id)
        if t[0]["id"] > rot_up_to
    ]
    found: list[dict] = []
    n = len(turns)
    for idx, turn in enumerate(turns):
        if (n - 1 - idx) < LARGE_DOC_AGE_TURNS:
            continue
        for m in turn:
            for doc in _message_docs(m, file_map):
                if doc["visible_chars"] >= large_doc_chars:
                    found.append(doc)
    return found


def plan_compaction(
    conn: sqlite3.Connection,
    user_id: int,
    messages: list[dict],
    state: dict,
    cfg: dict,
    *,
    current_user_msg_id: int | None = None,
    for_hard_threshold: bool = False,
) -> dict | None:
    """Select either `regular` or `large_doc` compaction task, sharing signatures across bg and sync paths."""
    file_map = _file_info_map(conn, user_id, messages)
    sum_up_to = state["summarized_up_to_message_id"]
    rot_up_to = state["rotated_up_to_message_id"]
    sum_keys = set(state["summarized_doc_keys"])
    completed_turns, _keep_start, keep_boundary_id = compute_boundaries(
        messages,
        cfg["chatCompactKeepTurns"],
        current_user_msg_id=current_user_msg_id,
    )
    unsummarized_turns = sum(1 for t in completed_turns if t[0]["id"] > sum_up_to)

    if keep_boundary_id > sum_up_to:
        metrics = _range_metrics(
            messages,
            file_map,
            sum_up_to,
            keep_boundary_id,
            sum_keys,
            current_user_msg_id=current_user_msg_id,
        )
        if metrics["messages"]:
            if for_hard_threshold:
                hit = (
                    len(metrics["turns"]) >= HARD_FALLBACK_MIN_TURNS
                    or metrics["prompt_chars"] >= cfg["chatCompactSoftChars"] // 2
                )
            else:
                hit = (
                    metrics["prompt_chars"] >= cfg["chatCompactSoftChars"]
                    or (
                        unsummarized_turns >= SOFT_TURNS
                        and len(metrics["turns"]) >= HARD_FALLBACK_MIN_TURNS
                    )
                )
            if hit:
                sig = make_failed_signature("regular", keep_boundary_id, metrics["new_doc_keys"])
                return {
                    "path": "regular",
                    "target_msg_id": keep_boundary_id,
                    "signature": sig,
                    "messages": metrics["messages"],
                    "docs": metrics["new_docs"],
                    "doc_keys": metrics["new_doc_keys"],
                    "delta_chars": metrics["delta_chars"],
                }

    aged_docs = [
        d for d in _find_aged_large_docs(
            messages,
            file_map,
            rot_up_to,
            cfg["chatCompactLargeDocChars"],
            current_user_msg_id=current_user_msg_id,
        )
        if d["key"] not in sum_keys
    ]
    if aged_docs:
        keys = sorted({d["key"] for d in aged_docs})
        sig = make_failed_signature("large_doc", 0, keys)
        return {
            "path": "large_doc",
            "target_msg_id": 0,
            "signature": sig,
            "messages": [],
            "docs": aged_docs,
            "doc_keys": keys,
            "delta_chars": sum(d["visible_chars"] for d in aged_docs),
        }
    return None


def evaluate_rotation(
    conn: sqlite3.Connection,
    user_id: int,
    messages: list[dict],
    state: dict,
    cfg: dict,
    *,
    current_user_msg_id: int | None = None,
) -> dict | None:
    """Evaluate regular, large_doc, or hard_fallback silent rotation readiness."""
    volume, turns_since_rot = estimate_session_volume(
        conn, user_id, messages, state, current_user_msg_id=current_user_msg_id
    )
    parsed = parse_summary_json(state.get("summary_json"))
    if parsed is None:
        return None
    sum_up_to = state["summarized_up_to_message_id"]
    rot_up_to = state["rotated_up_to_message_id"]
    sum_keys = set(state["summarized_doc_keys"])
    rot_keys = set(state["rotated_doc_keys"])
    _turns, _keep_start, keep_boundary_id = compute_boundaries(
        messages, cfg["chatCompactKeepTurns"], current_user_msg_id=current_user_msg_id
    )

    # 1. Regular silent switch
    if (
        (volume >= cfg["chatCompactSwitchChars"] or turns_since_rot >= SWITCH_TURNS)
        and keep_boundary_id >= sum_up_to
        and sum_up_to > rot_up_to
    ):
        return {
            "mode": "regular",
            "new_rotated_up_to": sum_up_to,
            "state": state,
            "volume": volume,
            "turns_since_rotated": turns_since_rot,
        }

    # 2. Large doc accelerated rotation
    file_map = _file_info_map(conn, user_id, messages)
    aged_ready = [
        d for d in _find_aged_large_docs(
            messages,
            file_map,
            rot_up_to,
            cfg["chatCompactLargeDocChars"],
            current_user_msg_id=current_user_msg_id,
        )
        if d["key"] in sum_keys and d["key"] not in rot_keys
    ]
    if aged_ready:
        return {
            "mode": "large_doc",
            "new_rotated_up_to": rot_up_to,
            "state": state,
            "volume": volume,
            "turns_since_rotated": turns_since_rot,
        }

    # 3. Hard-threshold fallback when admin increased keepTurns (R2-I5 #3)
    if (
        volume >= cfg["chatCompactHardChars"]
        and keep_boundary_id < sum_up_to
        and keep_boundary_id > rot_up_to
    ):
        interval = _range_metrics(
            messages,
            file_map,
            rot_up_to,
            keep_boundary_id,
            rot_keys,
            current_user_msg_id=current_user_msg_id,
        )
        if (
            len(interval["turns"]) >= HARD_FALLBACK_MIN_TURNS
            or interval["prompt_chars"] >= cfg["chatCompactSoftChars"] // 2
        ):
            return {
                "mode": "hard_fallback",
                "new_rotated_up_to": keep_boundary_id,
                "state": state,
                "volume": volume,
                "turns_since_rotated": turns_since_rot,
            }
    return None


def clip_doc_text(text: str, max_chars: int = DOC_HEAD_CHARS + DOC_TAIL_CHARS) -> str:
    """Clip first to main-chat visible limit (30,000), then keep head 12k + tail 2k within `max_chars`."""
    visible = (text or "")[:DOC_VISIBLE_LIMIT]
    if len(visible) <= max_chars:
        return visible
    if max_chars <= 0:
        return ""
    if max_chars <= 40:
        return visible[:max_chars]
    head = min(DOC_HEAD_CHARS, int(max_chars * DOC_HEAD_CHARS / (DOC_HEAD_CHARS + DOC_TAIL_CHARS)))
    tail = min(DOC_TAIL_CHARS, max_chars - head)
    marker = "\n…[已截断]…\n"
    if head + tail + len(marker) > max_chars:
        trim = head + tail + len(marker) - max_chars
        head = max(0, head - trim)
    return visible[:head] + marker + (visible[-tail:] if tail > 0 else "")


def _format_summary_block(summary: dict) -> str:
    lines = ["（历史上下文摘要；若与当前求职硬设置或下方近轮原文冲突，以后者为准。）"]
    for key in SUMMARY_KEYS:
        items = summary.get(key) or []
        if items:
            lines.append(f"- {_SUMMARY_LABELS[key]}：" + "；".join(items))
    return "\n".join(lines)


def _live_proposal_lines(conn: sqlite3.Connection, cid: int, up_to_msg_id: int) -> list[str]:
    if up_to_msg_id <= 0:
        return []
    rows = conn.execute(
        "SELECT id, extra FROM messages WHERE conversation_id = ? AND id <= ? AND extra IS NOT NULL ORDER BY id",
        (cid, up_to_msg_id),
    ).fetchall()
    lines: list[str] = []
    for r in rows:
        extra = _parse_extra(r["extra"])
        proposal = extra.get("proposal")
        if not isinstance(proposal, dict):
            continue
        title = str(proposal.get("title") or "未命名改动").strip()
        status = proposal.get("status")
        status_str = "pending" if not status else str(status)
        lines.append(f"- {title}（状态：{status_str}）")
    return lines


def compute_next_rotated_doc_keys(
    old_rot_keys: Iterable[str],
    new_rotated_up_to: int,
    replaced_doc_keys: Iterable[str],
) -> list[str]:
    kept = set()
    for k in (*old_rot_keys, *replaced_doc_keys):
        mid = doc_key_msg_id(k)
        if mid is not None and mid > new_rotated_up_to:
            kept.add(k)
    return sorted(kept)


def build_rotated_prompt(
    conn: sqlite3.Connection,
    user_id: int,
    cid: int,
    messages: list[dict],
    current_user_msg_id: int | None,
    current_prompt: str,
    state: dict,
    new_rotated_up_to: int,
) -> tuple[str, list[str]]:
    """Build compacted rebuild prompt + list of doc keys replaced by placeholders above `new_rotated_up_to`."""
    from . import askme

    summary = parse_summary_json(state.get("summary_json"))
    sum_keys = set(state["summarized_doc_keys"])
    file_map = _file_info_map(conn, user_id, messages)
    sections: list[str] = []
    if summary is not None:
        sections.append(_format_summary_block(summary))
    prop_lines = _live_proposal_lines(conn, cid, new_rotated_up_to)
    if prop_lines:
        sections.append("（已压缩轮次改动卡最新状态：）\n" + "\n".join(prop_lines))

    replaced_keys: list[str] = []
    tail_turns: list[str] = []
    for m in sorted(messages, key=lambda x: x["id"]):
        if m["id"] <= new_rotated_up_to:
            continue
        if current_user_msg_id is not None and m["id"] == current_user_msg_id:
            continue
        role_label = "用户" if m.get("role") == "user" else "你"
        parts = [f"{role_label}：{m.get('text') or ''}"]
        for doc in _message_docs(m, file_map):
            if doc["key"] in sum_keys:
                parts.append("\n" + doc_placeholder(doc["label"]))
                replaced_keys.append(doc["key"])
            elif doc["kind"] == "file":
                loaded = askme.user_files(conn, user_id, [doc["id"]])
                if loaded:
                    parts.append(askme.files_block(loaded))
            elif doc["kind"] == "job":
                jtext = askme.describe_job(conn, user_id, doc["id"])
                if jtext:
                    parts.append(f"\n\n（此前讨论的岗位）\n{jtext}")
        tail_turns.append("".join(parts))

    if tail_turns:
        sections.append("（近期原文，与摘要冲突时以这里为准：）\n\n" + "\n\n".join(tail_turns))
    sections.append("（以上为历史上下文。用户刚发来：）\n\n" + current_prompt)
    return "\n\n".join(sections), sorted(set(replaced_keys))


def _load_doc_entry(conn: sqlite3.Connection, user_id: int, doc: dict) -> dict | None:
    """Load raw document components for summarization, separating research and JD (Argus §5.3 #3)."""
    from . import askme

    if doc["kind"] == "file":
        rows = askme.user_files(conn, user_id, [doc["id"]])
        if not rows:
            return None
        f = rows[0]
        header = f"[附件 {doc['id']}：{doc['label']}，msg={doc['msg_id']}]\n"
        body = (f.get("text") or "")[:DOC_VISIBLE_LIMIT]
        return {
            "doc": doc,
            "kind": "file",
            "header": header,
            "research": "",
            "body": body,
            "natural_len": len(header) + min(len(body), DOC_HEAD_CHARS + DOC_TAIL_CHARS),
        }
    parts = askme.describe_job_parts(conn, user_id, doc["id"])
    if parts is None:
        return None
    research_text = (parts["research"] or "")[:RESEARCH_LIMIT]
    research_block = f"公开资料（最多 {RESEARCH_LIMIT} 字）：\n{research_text}\n" if research_text else ""
    header = f"[岗位 {doc['label']}，msg={doc['msg_id']}]\n{parts['header']}{research_block}JD：\n"
    body = (parts["description"] or "")[:DOC_VISIBLE_LIMIT]
    return {
        "doc": doc,
        "kind": "job",
        "header": header,
        "research": research_text,
        "body": body,
        "natural_len": len(header) + min(len(body), DOC_HEAD_CHARS + DOC_TAIL_CHARS),
    }


def _build_summary_messages(
    conn: sqlite3.Connection,
    user_id: int,
    state: dict,
    plan: dict,
    summary_max_chars: int,
) -> tuple[list[dict], list[str], int, int]:
    """Construct summarization messages bounded by 36,000 chars. Returns `(messages, applied_doc_keys, applied_delta, input_chars)`."""
    sum_keys = set(state["summarized_doc_keys"])
    prev_summary = parse_summary_json(state.get("summary_json"))
    prev_block = (
        "【已有摘要】\n" + json.dumps(prev_summary, ensure_ascii=False)
        if prev_summary is not None
        else "【已有摘要】\n无"
    )

    msg_lines: list[str] = []
    if plan["path"] == "regular":
        file_map = _file_info_map(conn, user_id, plan["messages"])
        for m in plan["messages"]:
            role_label = "用户" if m.get("role") == "user" else "助手"
            line = f"{role_label}：{m.get('text') or ''}"
            for doc in _message_docs(m, file_map):
                if doc["key"] in sum_keys:
                    line += f"\n{doc_placeholder(doc['label'])}"
            proposal = m.get("proposal")
            if isinstance(proposal, dict):
                title = str(proposal.get("title") or "未命名改动").strip()
                status = proposal.get("status")
                status_str = "pending" if not status else str(status)
                line += f"\n（改动卡：{title}，状态：{status_str}）"
            msg_lines.append(line)

    # Load actual document contents (skipping deleted jobs and concurrently summarized keys)
    doc_entries: list[dict] = []
    seen_keys: set[str] = set()
    for doc in plan["docs"]:
        if doc["key"] in seen_keys or doc["key"] in sum_keys:
            continue
        seen_keys.add(doc["key"])
        entry = _load_doc_entry(conn, user_id, doc)
        if entry is not None:
            doc_entries.append(entry)

    msgs_block = ("【新增对话】\n" + "\n\n".join(msg_lines)) if msg_lines else "【新增对话】\n无（本次仅摘录早轮大文档）"
    doc_title = "【待摘录大文档】\n"
    fixed_len = len(prev_block) + 2 + len(msgs_block) + 2 + len(doc_title)
    if fixed_len > MAX_SUMMARY_INPUT_CHARS - 200 and msg_lines:
        keep_msg_budget = max(200, MAX_SUMMARY_INPUT_CHARS - len(prev_block) - len(doc_title) - 204)
        msgs_block = msgs_block[:keep_msg_budget]
        fixed_len = len(prev_block) + 2 + len(msgs_block) + 2 + len(doc_title)

    remaining_for_docs = max(0, MAX_SUMMARY_INPUT_CHARS - fixed_len)
    doc_blocks: list[str] = []
    included_entries: list[dict] = []
    if doc_entries and remaining_for_docs > 0:
        sep_overhead = max(0, len(doc_entries) - 1) * 2
        avail = max(0, remaining_for_docs - sep_overhead)
        total_nat = sum(e["natural_len"] for e in doc_entries) or 1
        for e in doc_entries:
            quota = (
                min(e["natural_len"], avail)
                if total_nat <= avail
                else max(0, int(avail * e["natural_len"] / total_nat))
            )
            hdr = e["header"]
            if quota <= len(hdr):
                continue
            body_budget = min(DOC_HEAD_CHARS + DOC_TAIL_CHARS, quota - len(hdr))
            if body_budget <= 0:
                continue
            clipped_body = clip_doc_text(e["body"], body_budget)
            if e["body"] and not clipped_body:
                continue
            doc_blocks.append(hdr + clipped_body)
            included_entries.append(e)

    # Record only documents whose body actually made it into doc_blocks (S3).
    applied_doc_keys = [e["doc"]["key"] for e in included_entries]
    if plan["path"] == "regular":
        applied_delta = sum(len(m.get("text") or "") for m in plan["messages"]) + sum(
            e["doc"]["visible_chars"] for e in included_entries
        )
    else:
        applied_delta = sum(e["doc"]["visible_chars"] for e in included_entries)

    user_content = prev_block + "\n\n" + msgs_block + "\n\n" + doc_title + "\n\n".join(doc_blocks)
    if len(user_content) > MAX_SUMMARY_INPUT_CHARS:
        user_content = user_content[:MAX_SUMMARY_INPUT_CHARS]

    sys_content = SUMMARY_SYSTEM_PROMPT.format(max_chars=summary_max_chars)
    llm_messages = [
        {"role": "system", "content": sys_content},
        {"role": "user", "content": user_content},
    ]
    return llm_messages, applied_doc_keys, applied_delta, len(user_content)


def _classify_error(exc: Exception) -> tuple[str, str]:
    """Return `(reason_code, whitelisted_error_note)`. NEVER includes str(exc), content, or resp.text (Argus §5.3 #4)."""
    exc_name = type(exc).__name__
    if isinstance(exc, LLMFormatError):
        msg = exc.args[0] if exc.args and isinstance(exc.args[0], str) else ""
        if "截断" in msg:
            code = "length_truncated"
        elif "JSON 对象" in msg:
            code = "schema_mismatch"
        else:
            code = "json_invalid"
        return code, f"{exc_name}:{code}"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "timeout", f"{exc_name}:timeout"
    if isinstance(exc, LLMError):
        msg = exc.args[0] if exc.args and isinstance(exc.args[0], str) else ""
        m = _HTTP_STATUS_RE.search(msg)
        if m:
            status = m.group(1)
            code = "http_400" if status == "400" else "api_error"
            return code, f"{exc_name}:http_{status}:{code}"
        if "timeout" in msg.lower() or "timed out" in msg.lower():
            return "timeout", f"{exc_name}:timeout"
        return "api_error", f"{exc_name}:api_error"
    return "api_error", f"{exc_name}:api_error"


def _acquire_lease(
    wconn: sqlite3.Connection,
    cid: int,
    signature: str,
    now_dt: datetime,
) -> str | None:
    """Atomically acquire lease with explicit BEGIN IMMEDIATE and soft-delete guard (R2-I4)."""
    now_str = utc_iso(now_dt)
    lease_until = utc_iso(now_dt + timedelta(seconds=LEASE_SECONDS))
    token = str(uuid.uuid4())
    orig_level = _begin_immediate(wconn)
    try:
        wconn.execute(
            """INSERT OR IGNORE INTO conversation_compactions (conversation_id, updated_at)
               SELECT id, ? FROM conversations WHERE id = ? AND deleted_at IS NULL""",
            (now_str, cid),
        )
        cur = wconn.execute(
            """UPDATE conversation_compactions
               SET status = 'running', lease_token = ?, lease_until = ?, updated_at = ?
               WHERE conversation_id = ?
                 AND (status != 'running' OR lease_until IS NULL OR lease_until < ?)
                 AND (cooldown_until IS NULL OR cooldown_until <= ? OR failed_signature IS NOT ?)
                 AND EXISTS (SELECT 1 FROM conversations WHERE id = ? AND deleted_at IS NULL)""",
            (token, lease_until, now_str, cid, now_str, now_str, signature, cid),
        )
        if cur.rowcount != 1:
            _end_tx(wconn, orig_level, commit=False)
            return None
        _end_tx(wconn, orig_level, commit=True)
        return token
    except BaseException:
        _end_tx(wconn, orig_level, commit=False)
        raise


def _release_lease(wconn: sqlite3.Connection, cid: int, token: str) -> None:
    """Safely release an unfinalized lease, rolling back any stray open txn before BEGIN IMMEDIATE (R2-I4)."""
    if wconn.in_transaction:
        wconn.execute("ROLLBACK")
    orig_level = _begin_immediate(wconn)
    try:
        wconn.execute(
            """UPDATE conversation_compactions
               SET status = 'idle', lease_token = NULL, lease_until = NULL, updated_at = ?
               WHERE conversation_id = ? AND status = 'running' AND lease_token = ?""",
            (utc_iso(), cid, token),
        )
        _end_tx(wconn, orig_level, commit=True)
    except BaseException:
        _end_tx(wconn, orig_level, commit=False)
        raise


def _write_success(
    wconn: sqlite3.Connection,
    cid: int,
    token: str,
    plan: dict,
    summary_json: str,
    applied_doc_keys: list[str],
    applied_delta: int,
    model: str,
) -> bool:
    orig_level = _begin_immediate(wconn)
    try:
        row = wconn.execute(
            "SELECT summarized_doc_keys FROM conversation_compactions WHERE conversation_id = ?",
            (cid,),
        ).fetchone()
        merged_keys = sorted(set(parse_doc_keys(row["summarized_doc_keys"] if row else None)) | set(applied_doc_keys))
        now_str = utc_iso()
        if plan["path"] == "regular":
            cur = wconn.execute(
                """UPDATE conversation_compactions
                   SET summary_json = ?,
                       summarized_up_to_message_id = ?,
                       summarized_doc_keys = ?,
                       source_chars = source_chars + ?,
                       model = ?,
                       version = ?,
                       status = 'idle',
                       lease_token = NULL,
                       lease_until = NULL,
                       cooldown_until = NULL,
                       failed_signature = NULL,
                       error_note = NULL,
                       updated_at = ?
                   WHERE conversation_id = ?
                     AND status = 'running'
                     AND lease_token = ?
                     AND summarized_up_to_message_id < ?
                     AND EXISTS (SELECT 1 FROM conversations WHERE id = ? AND deleted_at IS NULL)""",
                (
                    summary_json,
                    int(plan["target_msg_id"]),
                    json.dumps(merged_keys, ensure_ascii=False),
                    int(applied_delta),
                    model,
                    SUMMARY_VERSION,
                    now_str,
                    cid,
                    token,
                    int(plan["target_msg_id"]),
                    cid,
                ),
            )
        else:
            cur = wconn.execute(
                """UPDATE conversation_compactions
                   SET summary_json = ?,
                       summarized_doc_keys = ?,
                       source_chars = source_chars + ?,
                       model = ?,
                       version = ?,
                       status = 'idle',
                       lease_token = NULL,
                       lease_until = NULL,
                       cooldown_until = NULL,
                       failed_signature = NULL,
                       error_note = NULL,
                       updated_at = ?
                   WHERE conversation_id = ?
                     AND status = 'running'
                     AND lease_token = ?
                     AND EXISTS (SELECT 1 FROM conversations WHERE id = ? AND deleted_at IS NULL)""",
                (
                    summary_json,
                    json.dumps(merged_keys, ensure_ascii=False),
                    int(applied_delta),
                    model,
                    SUMMARY_VERSION,
                    now_str,
                    cid,
                    token,
                    cid,
                ),
            )
        ok = cur.rowcount == 1
        _end_tx(wconn, orig_level, commit=ok)
        return ok
    except BaseException:
        _end_tx(wconn, orig_level, commit=False)
        raise


def _write_failure(
    wconn: sqlite3.Connection,
    cid: int,
    token: str,
    signature: str,
    safe_note: str,
    now_dt: datetime,
) -> bool:
    cooldown_until = utc_iso(now_dt + timedelta(seconds=COOLDOWN_SECONDS))
    now_str = utc_iso(now_dt)
    orig_level = _begin_immediate(wconn)
    try:
        cur = wconn.execute(
            """UPDATE conversation_compactions
               SET status = 'failed',
                   lease_token = NULL,
                   lease_until = NULL,
                   cooldown_until = ?,
                   failed_signature = ?,
                   error_note = ?,
                   updated_at = ?
               WHERE conversation_id = ?
                 AND status = 'running'
                 AND lease_token = ?
                 AND EXISTS (SELECT 1 FROM conversations WHERE id = ? AND deleted_at IS NULL)""",
            (cooldown_until, signature, safe_note, now_str, cid, token, cid),
        )
        ok = cur.rowcount == 1
        _end_tx(wconn, orig_level, commit=ok)
        return ok
    except BaseException:
        _end_tx(wconn, orig_level, commit=False)
        raise


def _execute_compaction(
    settings: Settings,
    user_id: int,
    cid: int,
    *,
    mode_label: str | None,
    timeout: float,
    current_user_msg_id: int | None = None,
    for_hard_threshold: bool = False,
) -> str:
    if not settings.glm_api_key:
        _log_event(cid=cid, mode=mode_label or "regular", ok=False, reason_code="missing_key",
                   latency_ms=0, input_chars=0, output_chars=0)
        return "missing_key"

    wconn = db.connect(settings.db_path)
    llm: GLMClient | None = None
    token: str | None = None
    finalized = False
    started = time.monotonic()
    input_chars = 0
    output_chars = 0
    log_mode = mode_label or "regular"
    try:
        from . import askme

        conv = askme.conversation(wconn, user_id, cid)
        if conv is None or conv.get("kind") != "chat":
            return "noop"
        cfg = chat_compact_config(wconn)
        if not cfg["chatCompactEnabled"]:
            return "disabled"
        state = load_state(wconn, cid)
        msgs = askme.messages(wconn, cid)
        plan = plan_compaction(
            wconn,
            user_id,
            msgs,
            state,
            cfg,
            current_user_msg_id=current_user_msg_id,
            for_hard_threshold=for_hard_threshold,
        )
        if plan is None:
            return "noop"
        log_mode = mode_label or plan["path"]
        now_dt = utc_now()
        if in_cooldown(state, plan["signature"], utc_iso(now_dt)):
            _log_event(cid=cid, mode=log_mode, ok=False, reason_code="cooldown",
                       latency_ms=0, input_chars=0, output_chars=0)
            return "cooldown"

        token = _acquire_lease(wconn, cid, plan["signature"], now_dt)
        if token is None:
            return "busy"

        fresh_state = load_state(wconn, cid)
        if plan["path"] == "regular" and int(plan["target_msg_id"]) <= int(fresh_state["summarized_up_to_message_id"]):
            # Watermark already advanced by a concurrent worker before we acquired the lease (I1).
            return "noop"
        llm_messages, applied_doc_keys, applied_delta, input_chars = _build_summary_messages(
            wconn, user_id, fresh_state, plan, cfg["chatCompactSummaryMaxChars"]
        )
        if plan["path"] == "large_doc" and not applied_doc_keys:
            # All aged jobs were deleted or concurrently summarized before read: release lease in finally.
            return "noop"

        llm = _make_llm(settings, wconn, user_id)
        try:
            raw = llm.chat_json(
                purpose="chat-compact",
                model=settings.memory_model,
                messages=llm_messages,
                reasoning_effort=SUMMARY_REASONING_EFFORT,
                max_tokens=calc_max_tokens(cfg["chatCompactSummaryMaxChars"]),
                attempts=SUMMARY_ATTEMPTS,
                timeout=timeout,
            )
            if not isinstance(raw, dict):
                raise LLMFormatError("输出不是 JSON 对象", "")
            for k in SUMMARY_KEYS:
                if k not in raw or not isinstance(raw[k], list) or not all(isinstance(x, str) for x in raw[k]):
                    raise LLMFormatError("输出不是合法的 5 分栏 JSON 对象", "")
            clean = {k: list(raw[k]) for k in SUMMARY_KEYS}
            summary_json = json.dumps(clean, ensure_ascii=False)
            output_chars = len(summary_json)
            if output_chars > cfg["chatCompactSummaryMaxChars"]:
                log.warning(
                    "chat-compact summary for cid=%s exceeded soft max (%d > %d), accepting valid JSON",
                    cid, output_chars, cfg["chatCompactSummaryMaxChars"],
                )
        except Exception as exc:  # noqa: BLE001 - never block chat; record sanitized failure and cooldown
            code, safe_note = _classify_error(exc)
            latency_ms = int((time.monotonic() - started) * 1000)
            finalized = _write_failure(wconn, cid, token, plan["signature"], safe_note, utc_now())
            _log_event(cid=cid, mode=log_mode, ok=False, reason_code=code,
                       latency_ms=latency_ms, input_chars=input_chars, output_chars=output_chars)
            return code

        wrote = _write_success(
            wconn, cid, token, plan, summary_json, applied_doc_keys, applied_delta, settings.memory_model
        )
        finalized = wrote
        latency_ms = int((time.monotonic() - started) * 1000)
        _log_event(cid=cid, mode=log_mode, ok=wrote, reason_code="ok" if wrote else "stale_lease",
                   latency_ms=latency_ms, input_chars=input_chars, output_chars=output_chars)
        return "ok" if wrote else "stale_lease"
    finally:
        if token is not None and not finalized:
            try:
                _release_lease(wconn, cid, token)
            except Exception:  # noqa: BLE001 - ensure client and wconn still close cleanly
                log.warning("chat-compact failed to release lease for cid=%s", cid, exc_info=True)
        if llm is not None:
            try:
                llm.close()
            except Exception:  # noqa: BLE001
                log.warning("chat-compact failed to close GLMClient for cid=%s", cid, exc_info=True)
        wconn.close()


def run_sync_compaction(
    settings: Settings,
    user_id: int,
    cid: int,
    current_user_msg_id: int | None = None,
) -> str:
    """Run one bounded 15s hard-threshold compaction attempt in a worker thread."""
    return _execute_compaction(
        settings,
        user_id,
        cid,
        mode_label="sync_hard",
        timeout=SYNC_TIMEOUT_SECONDS,
        current_user_msg_id=current_user_msg_id,
        for_hard_threshold=True,
    )


def maybe_schedule_compaction(
    conn: sqlite3.Connection,
    settings: Settings,
    user_id: int,
    cid: int,
) -> threading.Thread | None:
    """Check background pre-compaction eligibility after an agent reply and launch a daemon thread if due."""
    if not settings.glm_api_key:
        return None
    from . import askme

    conv = askme.conversation(conn, user_id, cid)
    if conv is None or conv.get("kind") != "chat":
        return None
    cfg = chat_compact_config(conn)
    if not cfg["chatCompactEnabled"]:
        return None
    state = load_state(conn, cid)
    msgs = askme.messages(conn, cid)
    plan = plan_compaction(conn, user_id, msgs, state, cfg, current_user_msg_id=None, for_hard_threshold=False)
    if plan is None:
        return None
    now_str = utc_iso()
    if is_lease_active(state, now_str):
        return None
    if in_cooldown(state, plan["signature"], now_str):
        _log_event(cid=cid, mode=plan["path"], ok=False, reason_code="cooldown",
                   latency_ms=0, input_chars=0, output_chars=0)
        return None

    def _runner() -> None:
        try:
            _execute_compaction(
                settings,
                user_id,
                cid,
                mode_label=None,
                timeout=BG_TIMEOUT_SECONDS,
                current_user_msg_id=None,
                for_hard_threshold=False,
            )
        except Exception:  # noqa: BLE001 - background thread must never crash
            log.exception("chat-compact background thread crashed for cid=%s", cid)
        finally:
            with _threads_guard:
                _threads.discard(threading.current_thread())

    thread = threading.Thread(target=_runner, name=f"compact-{cid}", daemon=True)
    with _threads_guard:
        _threads.add(thread)
    thread.start()
    return thread


def wait_compaction_threads(timeout: float = 5.0) -> bool:
    """Wait for registered background compaction threads (for deterministic test teardown, Argus §5.3 #2)."""
    deadline = time.monotonic() + timeout
    while True:
        with _threads_guard:
            pending = list(_threads)
        if not pending:
            return True
        for thread in pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            thread.join(timeout=remaining)
