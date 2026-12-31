"""Ask Me: the chat on the main page. Answers come from the server's Claude Code through deploy/askme_bridge.py.

The agent knows the account's 求职画像, preferences and today's best jobs. When the user wants something on their board
changed, it proposes the change in a block at the end of its reply; the board shows it as a card and nothing changes
until the user presses 确认修改 (apply_effect).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import socket
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from . import db
from .db import now_iso
from .names import keys_of
from .places import place_label
from .prefs import MAX_OWN, SALARY_UNITS, clean_name, new_names, salary_text, wlb_min_score

log = logging.getLogger("uvicorn.error")

SOCKET = os.environ.get("ASKME_SOCKET", "/askme/askme.sock")
BRIDGE_READ_TIMEOUT = 420
CHAT_SNAPSHOT_OFF = True  # single rollback switch for chat --system-prompt-snapshot off (Level 2 rollback)
WEIGHTS = {3: "优先", 2: "可接受", 1: "次要", 0: "不考虑"}
SMALL = {"keep": "正常", "downrank": "次要", "hide": "不考虑"}
WLB = {"any": "不限", "mid": "中等及以上", "good": "仅限良好"}
LIST_FIELDS = {"blocked": "关键词屏蔽", "keywords": "关键词", "concerns": "关注重点"}


def wlb_text(value) -> str:
    score = wlb_min_score(value)
    return "不限" if score <= 0 else f"不低于 {score} 分"
MEMBER_DAILY_MESSAGES = 80
MEMBER_DAILY_FILES = 20  # every upload is read by GLM-OCR and a model pass
MAX_FILE_CHARS_IN_PROMPT = 30000
MAX_BEFORE_CHARS = 60000  # of what was said before, told to a new session (said_before)


class AskMeError(Exception):
    pass


class SessionGone(AskMeError):
    """Claude Code no longer has the session: it deletes them 30 days after their last use."""


# ---------- the bridge ----------
async def call_bridge(
    system: str,
    prompt: str,
    session_id: str,
    resume: bool,
    on_delta,
    snapshot_off: bool = False,
    on_done: Callable[[dict], None] | None = None,
) -> str:
    """One turn of a Claude Code session. `on_delta(text)` is awaited for each piece of the reply as it is written."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(SOCKET, limit=16 * 1024 * 1024), 5)
    except (OSError, asyncio.TimeoutError) as exc:
        raise AskMeError("助手服务暂不可用，请稍后重试") from exc
    try:
        req = {
            "session_id": session_id,
            "resume": resume,
            "system": system,
            "prompt": prompt,
            "snapshot_off": bool(snapshot_off is True),
        }
        writer.write((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
        await writer.drain()
        while True:
            line = await asyncio.wait_for(reader.readline(), BRIDGE_READ_TIMEOUT)
            if not line:
                raise AskMeError("连接已中断，请重新发送")
            msg = json.loads(line)
            if msg.get("type") == "delta":
                await on_delta(msg.get("text") or "")
            elif msg.get("type") == "done":
                if on_done is not None:
                    try:
                        on_done(msg)
                    except Exception:  # noqa: BLE001 - callback errors must not break the reply or forget the session
                        log.warning("askme on_done callback failed for session %s", session_id[:8], exc_info=True)
                return msg.get("text") or ""
            elif msg.get("type") == "error":
                raise (SessionGone if msg.get("gone") else AskMeError)(msg.get("message") or "助手服务异常，请稍后重试")
    except asyncio.TimeoutError as exc:
        raise AskMeError("助手响应超时，请重新发送") from exc
    finally:
        writer.close()


_cleanup_guard = threading.Lock()
_cleanup_threads: set[threading.Thread] = set()


def _start_cleanup_thread(name: str, target: Callable[[], None]) -> threading.Thread:
    def _runner() -> None:
        try:
            target()
        except Exception:  # noqa: BLE001 - background cleanup must never escape
            log.warning("askme background cleanup %s failed", name, exc_info=True)
        finally:
            with _cleanup_guard:
                _cleanup_threads.discard(threading.current_thread())

    thread = threading.Thread(target=_runner, name=name, daemon=True)
    with _cleanup_guard:
        _cleanup_threads.add(thread)
    thread.start()
    return thread


def wait_cleanup_threads(timeout: float = 5.0) -> bool:
    """Join all registered background cleanup threads (primarily for deterministic test teardown)."""
    deadline = time.monotonic() + timeout
    while True:
        with _cleanup_guard:
            pending = list(_cleanup_threads)
        if not pending:
            return True
        for thread in pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            thread.join(timeout=remaining)


def _mark_old_session_deleted(db_path: Path | str, session_id: str) -> None:
    wconn = db.connect(Path(db_path))
    try:
        wconn.execute(
            "UPDATE conversation_old_sessions SET deleted_at = ? WHERE session_id = ? AND deleted_at IS NULL",
            (now_iso(), session_id),
        )
        wconn.commit()
    finally:
        wconn.close()


def schedule_old_session_cleanup(db_path: Path | str, old_sid: str) -> threading.Thread | None:
    """Asynchronously delete an already-recorded old session file, then mark `deleted_at`."""
    if not old_sid:
        return None

    def _work() -> None:
        try:
            delete_records([old_sid])
        except Exception as exc:  # noqa: BLE001 - leave deleted_at NULL for daily catch-up
            log.warning("failed to delete old session %s: %s", old_sid[:8], type(exc).__name__)
            return
        _mark_old_session_deleted(db_path, old_sid)

    return _start_cleanup_thread(f"old-sid-{old_sid[:8]}", _work)


def schedule_orphan_session_cleanup(
    db_path: Path | str,
    conversation_id: int,
    user_id: int,
    new_sid: str,
) -> threading.Thread | None:
    """Record an orphan rotated session first (R2-I1), then delete its `.jsonl` and mark `deleted_at`."""
    if not new_sid:
        return None

    def _work() -> None:
        wconn = db.connect(Path(db_path))
        try:
            try:
                wconn.execute(
                    """INSERT OR IGNORE INTO conversation_old_sessions
                       (session_id, conversation_id, user_id, created_at, deleted_at)
                       VALUES (?, ?, ?, ?, NULL)""",
                    (new_sid, conversation_id, user_id, now_iso()),
                )
                wconn.commit()
            except sqlite3.IntegrityError:
                wconn.rollback()
                log.warning(
                    "orphan session %s for conversation %s could not be recorded due to IntegrityError",
                    new_sid,
                    conversation_id,
                )
        finally:
            wconn.close()
        try:
            delete_records([new_sid])
        except Exception as exc:  # noqa: BLE001 - recorded row stays deleted_at NULL for daily catch-up
            log.warning("failed to delete orphan session %s: %s", new_sid[:8], type(exc).__name__)
            return
        _mark_old_session_deleted(db_path, new_sid)

    return _start_cleanup_thread(f"orphan-sid-{new_sid[:8]}", _work)


def delete_records(session_ids: list[str]) -> None:
    """Has the bridge delete Claude Code's own record of these sessions, a second copy of everything said in them.
    Raises when it can't, so whoever is deleting them can stop there instead of leaving that copy behind."""
    if not session_ids:
        return
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10)
            s.connect(SOCKET)
            s.sendall((json.dumps({"forget": session_ids}) + "\n").encode("utf-8"))
            reply = json.loads(s.makefile(encoding="utf-8").readline())
    except (OSError, ValueError) as exc:
        raise AskMeError("助手服务暂不可用，请稍后重试") from exc
    if reply.get("type") != "done":
        raise AskMeError("删除失败，请稍后重试")


class Visible:
    """The part of a reply the user sees while it streams: everything before a <<< block. A trailing "<" is held back
    until it's clear it doesn't start one."""

    def __init__(self):
        self.full = ""
        self.sent = 0

    def feed(self, text: str) -> str:
        self.full += text
        shown = self.full.split("<<<", 1)[0]
        if "<<<" not in self.full:
            shown = shown.rstrip("<")
            shown = re.sub(r"\s*\[(?:\[[^\]]*\]?)?$", "", shown)  # a [[job-12]] that isn't all there yet
        shown = JOB_MARK.sub("", shown)
        new = shown[self.sent:]
        self.sent = max(self.sent, len(shown))
        return new


# How the model points at a job on the board: [[job-12]] after its name. The page shows a card for it, never the number.
JOB_MARK = re.compile(r"\s*\[\[\s*job-\d+\s*\]\]")


def without_numbers(conn: sqlite3.Connection, text: str) -> tuple[str, list[int]]:
    """(a reply as the user reads it, the jobs it points at). A number the model wrote out all the same gives way to
    the job's name."""
    jobs = list(dict.fromkeys(int(n) for n in re.findall(r"job[\s_-]?(\d+)", text, re.I)))
    text = JOB_MARK.sub("", text)

    def name(m: re.Match) -> str:
        row = conn.execute("""SELECT j.title, COALESCE(c.short_name, c.name) AS company FROM jobs j JOIN companies c ON c.id = j.company_id
                              WHERE j.id = ?""", (int(m.group(1)),)).fetchone()
        return f"「{row['company']} · {row['title']}」" if row else "该岗位"

    text = re.sub(r"\s*[（(]\s*(?:编号|岗位编号)?[:：\s]*job[\s_-]?\d+\s*[)）]", "", text, flags=re.I)
    return re.sub(r"\bjob[\s_-]?(\d+)\b", name, text, flags=re.I).strip(), jobs


BLOCK_KINDS = {"改动": "change", "需求": "wish", "反馈": "feedback"}


def split_block(text: str) -> tuple[str, str | None, dict | None]:
    """(what to show, the block's kind — change / wish / feedback, or None — and its JSON or None)."""
    shown, data = split_reply(text)
    if data is None:
        return shown, None, None
    word = text.partition("<<<")[2].lstrip()[:4]
    kind = next((k for w, k in BLOCK_KINDS.items() if word.startswith(w)), None)
    if kind is None:  # an unnamed block: tell it by its fields
        kind = "change" if "effect" in data else "wish" if "sites" in data else "feedback" if "feedback" in data else None
    return shown, kind, data


def split_reply(text: str) -> tuple[str, dict | None]:
    """(what to show, the JSON in the <<<…>>> block or None)."""
    head, sep, rest = text.partition("<<<")
    if not sep:
        return text.strip(), None
    body = rest.split(">>>", 1)[0]
    start, end = body.find("{"), body.rfind("}")
    data = None
    if start >= 0 and end > start:
        raw = body[start:end + 1]
        for candidate in (raw, re.sub(r",\s*([}\]])", r"\1", raw)):
            try:
                data = json.loads(candidate)
                break
            except ValueError:
                continue
    return head.strip(), data if isinstance(data, dict) else None


# ---------- conversations ----------
def new_conversation(conn: sqlite3.Connection, user_id: int, kind: str = "chat", title: str | None = None) -> int:
    now = now_iso()
    cur = conn.execute("INSERT INTO conversations (user_id, kind, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                       (user_id, kind, title, now, now))
    conn.commit()
    return cur.lastrowid


def conversation(conn: sqlite3.Connection, user_id: int, cid: int) -> dict | None:
    row = conn.execute("SELECT * FROM conversations WHERE id = ? AND user_id = ? AND deleted_at IS NULL",
                       (cid, user_id)).fetchone()
    return dict(row) if row else None


def delete_conversation(conn: sqlite3.Connection, conv: dict) -> None:
    """Delete a past chat for good: what was said in it, its title, the text of the files sent in it, and Claude
    Code's own record of it (first: when that can't be deleted, nothing is). What stays is that so many messages and
    files were sent, and when: the daily limits and the 平台 page count them."""
    from . import soft_memory

    old_sids = [
        r["session_id"]
        for r in conn.execute(
            "SELECT session_id FROM conversation_old_sessions WHERE conversation_id = ? AND deleted_at IS NULL",
            (conv["id"],),
        )
    ]
    sids = list(dict.fromkeys(sid for sid in (conv["session_id"], *old_sids) if sid))
    delete_records(sids)
    files = [f["id"] for m in messages(conn, conv["id"]) for f in m.get("files") or []]
    with conn:
        conn.executemany("UPDATE user_files SET name = '', text = '' WHERE id = ? AND user_id = ?",
                         [(fid, conv["user_id"]) for fid in files])
        conn.execute("DELETE FROM messages WHERE conversation_id = ? AND role != 'user'", (conv["id"],))
        conn.execute("UPDATE messages SET text = '', extra = NULL WHERE conversation_id = ?", (conv["id"],))
        conn.execute("DELETE FROM conversation_compactions WHERE conversation_id = ?", (conv["id"],))
        conn.execute("DELETE FROM conversation_old_sessions WHERE conversation_id = ?", (conv["id"],))
        conn.execute("DELETE FROM memory_rollouts WHERE conversation_id = ?", (conv["id"],))
        conn.execute("DELETE FROM memory_conflicts WHERE user_id = ? AND source_conversation_id = ?",
                     (conv["user_id"], conv["id"]))
        conn.execute(
            """DELETE FROM user_behavior_events
               WHERE user_id = ? AND event_type = 'ask_job'
                 AND json_extract(meta_json, '$.conversation_id') = ?""",
            (conv["user_id"], conv["id"]),
        )
        conn.execute("UPDATE conversations SET title = NULL, session_id = NULL, deleted_at = ? WHERE id = ?",
                     (now_iso(), conv["id"]))
    soft_memory.cancel_timer(conv["id"])


def add_message(conn: sqlite3.Connection, cid: int, role: str, text: str, extra: dict | None = None) -> dict:
    now = now_iso()
    cur = conn.execute("INSERT INTO messages (conversation_id, role, text, extra, created_at) VALUES (?, ?, ?, ?, ?)",
                       (cid, role, text, json.dumps(extra, ensure_ascii=False) if extra else None, now))
    conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, cid))
    conn.commit()
    return message_dict(conn.execute("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,)).fetchone())


def message_dict(row) -> dict:
    extra = json.loads(row["extra"]) if row["extra"] else {}
    return {"id": row["id"], "role": row["role"], "text": row["text"], "createdAt": row["created_at"], **extra}


def messages(conn: sqlite3.Connection, cid: int) -> list[dict]:
    return [message_dict(r) for r in conn.execute("SELECT * FROM messages WHERE conversation_id = ? ORDER BY id", (cid,))]


def list_conversations(conn: sqlite3.Connection, user_id: int, limit: int = 40) -> list[dict]:
    rows = conn.execute(
        """SELECT c.*, (SELECT text FROM messages m WHERE m.conversation_id = c.id AND m.role = 'user' ORDER BY id LIMIT 1) AS first
           FROM conversations c WHERE c.user_id = ? AND c.kind = 'chat' AND c.deleted_at IS NULL
             AND EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id)
           ORDER BY c.updated_at DESC LIMIT ?""", (user_id, limit)).fetchall()
    return [{"id": r["id"], "title": r["title"] or (r["first"] or "新对话")[:24], "updatedAt": r["updated_at"]} for r in rows]


TITLE_PROMPT = """用一个短标题概括下面这段对话在谈什么，供用户在历史记录里辨认。
要求：6–16 个字；写具体的主题，例如「字节后训练岗位的匹配分析」「把薪资下限调整为 80 万」；用正式的书面语；不加引号、标点和「关于」「咨询」之类的空话；不要出现 job-123 这样的编号。
只输出 JSON：{"title": "…"}"""


def name_conversations(conn: sqlite3.Connection, llm, model: str, user_id: int, limit: int = 40) -> int:
    """Gives chats that have had an answer a title that sums up their first question and its answer. Until then, and when
    the model can't, a chat goes by the start of its first question."""
    from .llm import LLMError

    done = 0
    for c in conn.execute("""SELECT id FROM conversations c WHERE user_id = ? AND kind = 'chat' AND deleted_at IS NULL AND titled = 0
                             AND EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id AND m.role = 'agent')
                             ORDER BY updated_at DESC LIMIT ?""", (user_id, limit)).fetchall():
        said = [next((r["text"] for r in conn.execute("""SELECT text FROM messages WHERE conversation_id = ? AND role = ? AND text != ''
                                                         ORDER BY id LIMIT 1""", (c["id"], role))), "") for role in ("user", "agent")]
        try:
            out = llm.chat_json(purpose="chat-title", model=model, max_tokens=512, messages=[
                {"role": "system", "content": TITLE_PROMPT},
                {"role": "user", "content": f"用户：{said[0][:600] or '（发来一份附件）'}\n\n助手：{said[1][:1200]}"}])
            title = re.sub(r"\s+", " ", str(out.get("title") or "")).strip(" 「」《》\"'。.")
        except LLMError:
            continue
        if title:
            conn.execute("UPDATE conversations SET title = ?, titled = 1 WHERE id = ? AND deleted_at IS NULL", (title[:24], c["id"]))
            conn.commit()
            done += 1
    return done


def session_for(conn: sqlite3.Connection, cid: int) -> tuple[str, bool]:
    """(Claude Code session id, whether it already exists)."""
    row = conn.execute("SELECT session_id FROM conversations WHERE id = ?", (cid,)).fetchone()
    if row and row["session_id"]:
        return row["session_id"], True
    sid = str(uuid.uuid4())
    conn.execute("UPDATE conversations SET session_id = ? WHERE id = ?", (sid, cid))
    conn.commit()
    return sid, False


def sessions_of(conn: sqlite3.Connection, user_id: int) -> list[str]:
    current = [
        r["session_id"]
        for r in conn.execute(
            "SELECT session_id FROM conversations WHERE user_id = ? AND session_id IS NOT NULL",
            (user_id,),
        )
    ]
    old = [
        r["session_id"]
        for r in conn.execute(
            "SELECT session_id FROM conversation_old_sessions WHERE user_id = ? AND deleted_at IS NULL",
            (user_id,),
        )
    ]
    return list(dict.fromkeys(sid for sid in (*current, *old) if sid))


def forget_session(conn: sqlite3.Connection, cid: int) -> None:
    """The next turn starts a new session."""
    conn.execute("UPDATE conversations SET session_id = NULL WHERE id = ?", (cid,))
    conn.commit()


def _conn_db_path(conn: sqlite3.Connection) -> Path | None:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for r in rows:
            if r[1] == "main" and r[2]:
                return Path(r[2])
    except sqlite3.Error:
        return None
    return None


def said_before(conn: sqlite3.Connection, cid: int) -> str:
    """What was said in this conversation before the message being answered, for a session that wasn't there: the
    latest part when it is long, nothing when the user is only starting (问询 opens with lines of its own)."""
    said = messages(conn, cid)
    if said and said[-1]["role"] == "user":
        said.pop()
    if not any(m["role"] == "user" for m in said):
        return ""
    user_id = conn.execute("SELECT user_id FROM conversations WHERE id = ?", (cid,)).fetchone()["user_id"]
    turns, room = [], MAX_BEFORE_CHARS
    while said and room > 0:
        m = said.pop()
        files = user_files(conn, user_id, [f["id"] for f in m.get("files") or []])
        jid = m.get("job_id")
        job_block = ""
        if isinstance(jid, int) and not isinstance(jid, bool) and jid > 0:
            jtext = describe_job(conn, user_id, jid)
            if jtext:
                job_block = f"\n\n（此前讨论的岗位）\n{jtext}"
        turns.append(f"{'用户' if m['role'] == 'user' else '你'}：{m['text']}{files_block(files)}{job_block}"[:room])
        room -= len(turns[-1])
    return ("（这个对话之前聊过下面这些" + ("，更早的省略了" if said else "") + "。接着聊就行，不用复述。）\n\n"
            + "\n\n".join(reversed(turns)) + "\n\n（之前的到这里。用户刚发来：）\n\n")


def _commit_session_rotation(
    conn: sqlite3.Connection,
    db_path: Path | None,
    cid: int,
    user_id: int,
    old_sid: str | None,
    new_sid: str,
    new_rotated_up_to: int,
    old_rot_keys: list[str],
    replaced_doc_keys: list[str],
    *,
    record_old: bool,
) -> bool:
    """Atomically swap session_id and rotation watermarks under BEGIN IMMEDIATE (R2-I4)."""
    from . import compaction

    orig_level = compaction._begin_immediate(conn)
    try:
        cur = conn.execute(
            "UPDATE conversations SET session_id = ? WHERE id = ? AND session_id IS ? AND deleted_at IS NULL",
            (new_sid, cid, old_sid),
        )
        if cur.rowcount != 1:
            compaction._end_tx(conn, orig_level, commit=False)
            if db_path is not None:
                schedule_orphan_session_cleanup(db_path, cid, user_id, new_sid)
            return False
        next_rot_keys = compaction.compute_next_rotated_doc_keys(old_rot_keys, new_rotated_up_to, replaced_doc_keys)
        conn.execute(
            """UPDATE conversation_compactions
               SET rotated_up_to_message_id = ?, rotated_doc_keys = ?, updated_at = ?
               WHERE conversation_id = ?""",
            (int(new_rotated_up_to), json.dumps(next_rot_keys, ensure_ascii=False), compaction.utc_iso(), cid),
        )
        if record_old and old_sid:
            conn.execute(
                """INSERT OR IGNORE INTO conversation_old_sessions
                   (session_id, conversation_id, user_id, created_at, deleted_at)
                   VALUES (?, ?, ?, ?, NULL)""",
                (old_sid, cid, user_id, now_iso()),
            )
        compaction._end_tx(conn, orig_level, commit=True)
    except BaseException:
        compaction._end_tx(conn, orig_level, commit=False)
        raise
    if record_old and old_sid and db_path is not None:
        schedule_old_session_cleanup(db_path, old_sid)
    return True


async def rotate_and_ask(
    conn: sqlite3.Connection,
    db_path: Path | str,
    cid: int,
    user_id: int,
    system: str,
    current_user_msg_id: int | None,
    current_prompt: str,
    rotation: dict,
    on_delta,
    on_done: Callable[[dict], None] | None = None,
    snapshot_off: bool = CHAT_SNAPSHOT_OFF,
) -> str:
    """Silently start a fresh compacted session, swapping DB pointers only after the bridge succeeds."""
    from . import compaction

    row = conn.execute("SELECT session_id FROM conversations WHERE id = ?", (cid,)).fetchone()
    old_sid = row["session_id"] if row else None
    new_sid = str(uuid.uuid4())
    msgs = messages(conn, cid)
    state = rotation["state"]
    new_rotated_up_to = int(rotation["new_rotated_up_to"])
    rotated_prompt, replaced_doc_keys = compaction.build_rotated_prompt(
        conn, user_id, cid, msgs, current_user_msg_id, current_prompt, state, new_rotated_up_to
    )
    reply = await call_bridge(
        system, rotated_prompt, new_sid, False, on_delta, snapshot_off=snapshot_off, on_done=on_done
    )
    _commit_session_rotation(
        conn,
        Path(db_path),
        cid,
        user_id,
        old_sid,
        new_sid,
        new_rotated_up_to,
        state["rotated_doc_keys"],
        replaced_doc_keys,
        record_old=True,
    )
    return reply


async def ask(
    conn: sqlite3.Connection,
    cid: int,
    system: str,
    prompt: str,
    on_delta,
    snapshot_off: bool = False,
    on_done: Callable[[dict], None] | None = None,
    *,
    current_user_msg_id: int | None = None,
) -> str:
    """One turn of a conversation, going on where it was left. When Claude Code no longer has its session, a new one
    starts and is told either the compacted summary (chat with summary) or what was said before."""
    session_id, started = session_for(conn, cid)
    if started:
        try:
            return await call_bridge(system, prompt, session_id, True, on_delta,
                                     snapshot_off=snapshot_off, on_done=on_done)
        except SessionGone:
            from . import compaction, source_config

            conv_row = conn.execute("SELECT kind, user_id FROM conversations WHERE id = ?", (cid,)).fetchone()
            kind = conv_row["kind"] if conv_row else "chat"
            user_id = int(conv_row["user_id"]) if conv_row else 0
            compact_on = kind == "chat" and source_config.chat_compact_config(conn)["chatCompactEnabled"]
            state = compaction.load_state(conn, cid) if compact_on else None
            has_summary = bool(
                state is not None
                and compaction.parse_summary_json(state.get("summary_json")) is not None
                and (state["summarized_up_to_message_id"] > 0 or state["summarized_doc_keys"])
            )
            rebuild_mode = "summary" if has_summary else "said_before"
            log.info(
                "askme session_gone %s",
                json.dumps(
                    {"cid": cid, "kind": kind, "has_summary": has_summary, "rebuild_mode": rebuild_mode},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            )
            if has_summary and state is not None:
                # Argus §5.3 #3: explicitly advance rotated_up_to to summarized_up_to on summary rebuild.
                new_rotated_up_to = int(state["summarized_up_to_message_id"])
                msgs = messages(conn, cid)
                rotated_prompt, replaced_doc_keys = compaction.build_rotated_prompt(
                    conn, user_id, cid, msgs, current_user_msg_id, prompt, state, new_rotated_up_to
                )
                new_sid = str(uuid.uuid4())
                reply = await call_bridge(
                    system, rotated_prompt, new_sid, False, on_delta, snapshot_off=snapshot_off, on_done=on_done
                )
                _commit_session_rotation(
                    conn,
                    _conn_db_path(conn),
                    cid,
                    user_id,
                    session_id,
                    new_sid,
                    new_rotated_up_to,
                    state["rotated_doc_keys"],
                    replaced_doc_keys,
                    record_old=False,
                )
                return reply
            forget_session(conn, cid)
            session_id, _ = session_for(conn, cid)
    try:
        return await call_bridge(system, said_before(conn, cid) + prompt, session_id, False, on_delta,
                                 snapshot_off=snapshot_off, on_done=on_done)
    except AskMeError:
        forget_session(conn, cid)
        raise


def messages_today(conn: sqlite3.Connection, user_id: int) -> int:
    since = now_iso()[:10]
    return conn.execute(
        """SELECT COUNT(*) AS n FROM messages m JOIN conversations c ON c.id = m.conversation_id
           WHERE c.user_id = ? AND m.role = 'user' AND m.created_at >= ?""", (user_id, since)).fetchone()["n"]


# ---------- files ----------
def record_wish(conn: sqlite3.Connection, user: dict, data: dict | None) -> dict | None:
    """A 需求 block: the job sites the user asked for, kept for the admins. Returns what to show under the reply."""
    if not isinstance(data, dict) or not isinstance(data.get("sites"), list):
        return None
    note = str(data.get("note") or "").strip()[:200]
    sites = list(dict.fromkeys(str(s).strip()[:60] for s in data["sites"] if str(s).strip()))[:MAX_WISH_SITES]
    if not sites:
        return None
    now = now_iso()
    conn.executemany("INSERT INTO site_wishes (user_id, site, note, created_at) VALUES (?, ?, ?, ?)",
                     [(user["id"], site, note, now) for site in sites])
    conn.commit()
    return {"sites": sites}


def record_feedback(conn: sqlite3.Connection, user: dict, data: dict | None, context: str = "") -> dict | None:
    """A 反馈 block: what the user said about the platform itself, passed on to the admins."""
    from . import feedback

    if not isinstance(data, dict):
        return None
    text = str(data.get("feedback") or data.get("text") or "").strip()
    try:
        item = feedback.add(conn, user["id"], text, source="askme", context=context)
    except feedback.FeedbackError:
        return None
    return {"id": item["id"]}


def files_today(conn: sqlite3.Connection, user_id: int) -> int:
    since = now_iso()[:10]
    return conn.execute("SELECT COUNT(*) AS n FROM user_files WHERE user_id = ? AND created_at >= ?",
                        (user_id, since)).fetchone()["n"]


def save_file(conn: sqlite3.Connection, user_id: int, name: str, kind: str, size: int, text: str) -> dict:
    cur = conn.execute("INSERT INTO user_files (user_id, name, kind, size, text, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (user_id, name[:120], kind, size, text, now_iso()))
    conn.commit()
    return {"id": cur.lastrowid, "name": name[:120], "kind": kind, "chars": len(text)}


def user_files(conn: sqlite3.Connection, user_id: int, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    return [dict(r) for r in conn.execute(f"SELECT * FROM user_files WHERE user_id = ? AND text != '' AND id IN ({marks})",
                                          [user_id, *ids])]  # a file without text went with the chat it was sent in


def files_block(files: list[dict]) -> str:
    return "".join(f"\n\n（附件 {f['id']}：{f['name']}，个人信息已打码）\n{f['text'][:MAX_FILE_CHARS_IN_PROMPT]}"
                   for f in files)


# ---------- what the agent knows ----------
def describe_settings(s: dict) -> str:
    dirs = "、".join(f"{d}（{WEIGHTS.get(w, w)}）" for d, w in s["directions"].items()) or "（未设置）"
    types = "、".join(f"{t}（{WEIGHTS.get(w, w)}）" for t, w in s["companyTypes"].items()) or "（未设置）"
    cities = "、".join(c for c, on in s["cities"].items() if on) or "不限"
    off = "、".join(c for c, on in s["cities"].items() if not on)
    home = s.get("homeCountry") or "中国"
    return "\n".join([
        f"- 方向：{dirs}", f"- 公司类型：{types}", f"- 地区：{cities}" + (f"（排除：{off}）" if off else ""),
        f"- 0–20 人团队：{SMALL.get(s['smallTeams'], s['smallTeams'])}",
        f"- 薪资下限：{salary_text(s)}（单位 {s.get('salaryUnit') or 'CNY-year'}）"
        + (f"（当前薪资：{s['currentSalary']:g}）" if (s.get("currentSalary") or 0) > 0 else ""),
        f"- 自由度：{wlb_text(s.get('wlbMin'))}", f"- 所在地：{home}；是否提供工签：{'是' if s.get('needVisa') else '否'}",
        f"- 关键词屏蔽：{'、'.join(s.get('blocked') or []) or '无'}",
        f"- 匹配评分低于 {s.get('minScore', 80)} 分的岗位不显示；每日推荐 {s.get('dailyCount', 8)} 个岗位",
    ])


# How the board shows the model's verdict: the top one is 精选, the others carry no label.
VERDICT_SHOWN = {"主投": "精选", "可试": "可考虑", "观望": "匹配度较低"}


def describe_jobs(jobs: list[dict], limit: int = 25) -> str:
    lines = []
    for j in jobs[:limit]:
        best = max((v["total"] for v in j["scoresByResume"].values()), default=0)
        lines.append(f"{j['id']} · {j['companyShort']} · {j['title']} · {j['city']} · {best} 分 · {VERDICT_SHOWN.get(j['verdict'], j['verdict'])}"
                     f"{' · ' + j['oneLine'] if j.get('oneLine') else ''}")
    return "\n".join(lines) or "（暂无已完成评分的岗位）"


def describe_job_parts(conn: sqlite3.Connection, user_id: int, job_id: int) -> dict | None:
    row = conn.execute(
        """SELECT j.*, c.name AS company, i.fit_summary, i.reasons, i.verdict FROM jobs j JOIN companies c ON c.id = j.company_id
           LEFT JOIN insights i ON i.job_id = j.id AND i.user_id = ? WHERE j.id = ?""", (user_id, job_id)).fetchone()
    if not row:
        return None
    from . import research

    reasons = "；".join(json.loads(row["reasons"] or "[]"))
    known = research.for_assistant(research.on_page(conn, row))
    return {
        "header": (
            f"job-{row['id']} · {row['company']} · {row['title']} · {row['city'] or row['location_raw'] or '地点未知'}\n"
            f"判断：{VERDICT_SHOWN.get(row['verdict'], row['verdict']) if row['verdict'] else '尚未评分'}。{row['fit_summary'] or ''} {reasons}\n"
            f"投递链接：{row['apply_url'] or '无'}\n"
        ),
        "research": known or "",
        "description": row["description"] or "",
    }


def describe_job(conn: sqlite3.Connection, user_id: int, job_id: int) -> str:
    parts = describe_job_parts(conn, user_id, job_id)
    if parts is None:
        return ""
    known = parts["research"]
    return (
        parts["header"]
        + (f"公开资料（引用时说明来源）：\n{known}\n" if known else "")
        + f"JD：\n{parts['description'][:30000]}"
    )


MAX_NAME_HINT = "不超过 20 个字"
CHANGE_GUIDE = f"""修改看板的方法：用户希望调整偏好、关键词、关注重点、关注的公司、每日推荐数量，或者希望隐藏、收藏某些岗位时，在回答的最后附上一个改动块。
用户点「确认修改」才会生效，所以先用一句话说明拟作的修改。格式（JSON 只写要改的项）：
<<<改动
{{"title": "一句话说改什么", "effect": {{...}}}}
>>>
effect 可以有：
- "directions": {{"方向": 0-3}}，3 优先、2 可接受、1 次要、0 不考虑；可以是新方向（用他这个行业里的叫法，{MAX_NAME_HINT}）
- "directionsRemove": ["不再要的方向"]
- "companyTypes": {{"类型": 0-3}}，可以是新类型；"companyTypesRemove": ["类型"]
- "cities": {{"地区": true 或 false}}，地区写城市或国家/地区的中文名（如 上海、东京、日本），true 纳入，false 排除；"citiesRemove": ["地区"]
- "homeCountry": 所在地，即他目前所在的国家或地区（其他地区的岗位需要工签）
- "smallTeams": "keep" | "downrank" | "hide"（0–20 人团队：正常、次要、不考虑）
- "salaryFloor": 薪资下限的数字，0 表示不限；"salaryUnit": 单位，只能是 {"、".join(SALARY_UNITS)}（比如 万元/年 写 CNY-year 和 40，月薪 6000 新币写 SGD-month 和 6000）
- "wlbMin": 0–100 的整数，0 表示不限（自由度：工作时间弹性、远程办公、加班强度；暂无数据的岗位都会保留）
- "needVisa": true 或 false
- "companiesAdd" / "companiesRemove": 关注的公司（系统将同步其招聘页面的岗位）
- "minScore": 50–95 的整数，低于该评分的岗位不显示
- "dailyCount": 3–20 的整数，每日推荐的岗位数量
- "blockedAdd" / "blockedRemove"：关键词屏蔽（公司名或岗位关键词）
- "keywordsAdd" / "keywordsRemove"：想找的岗位关键词
- "concernsAdd" / "concernsRemove"：关注重点
- "summary": 新的求职画像，一两句话
- "hideJobs"（隐藏）/ "bookmarkJobs"（收藏）: 岗位编号列表，比如 ["job-12"]
- "hideCompanies": ["公司名"]，该公司的岗位全部不再显示，也不再推荐该公司；"unhideCompanies": ["公司名"]，从隐藏记录中恢复
- "hideReason": 用户隐藏这些岗位或公司的原因，一句话，与 hideJobs、hideCompanies 一起写；用户没有说明时先询问，仍不愿说明就不写
- "resumeFile": 附件编号（用户上传了新简历，并且同意用它替换现在的简历）
一次回答最多一个改动块；用户只是问问题时不要附。"""

WISH_GUIDE = """记下想要的招聘网站：看板现在的岗位来自各公司官网、X 上的招聘帖，以及用户自己登录的 BOSS直聘、脉脉、LinkedIn、小红书、一亩三分地。
用户提到想让看板去看别的招聘网站，或者他的职业在这些来源里很难找到岗位（比如看板上对口的岗位很少）时，礼貌询问他通常使用哪些招聘网站。
他说了以后，告知需求已记录、后续将评估接入（目前暂不支持），并在回答的最后附上需求块：
<<<需求
{"sites": ["网站名"], "note": "一句话：他找什么工作、为什么要这个网站"}
>>>
一个回答最多一个块。"""
MAX_WISH_SITES = 5

FEEDBACK_GUIDE = """把意见转给管理员：用户在评价这个平台本身（某个功能不好用、哪里出错了、希望加什么功能、夸哪里好），而不是在说他自己的求职偏好时，
先致谢，用一句话概述其意见，告知已转交管理员，回复将显示在「设置 → 意见与建议」，并在回答的最后附上反馈块：
<<<反馈
{"feedback": "用用户的口吻写清楚的意见，一到三句话，保留具体的页面、按钮和例子"}
>>>
只是问怎么用、或者在改自己的偏好时，不要附反馈块。一个回答最多一个块。"""


def chat_system(conn: sqlite3.Connection, user: dict, query: str = "") -> str:
    from .board import board_jobs
    from .userprefs import get_profile, user_settings

    uid = user["id"]
    settings = user_settings(conn, uid)
    profile = get_profile(conn, uid)
    hidden = {f"job-{r['job_id']}" for r in conn.execute("SELECT job_id FROM user_actions WHERE user_id = ? AND kind = 'hide'", (uid,))}
    jobs = [j for j in board_jobs(conn, uid, daily_count=settings.get("dailyCount")) if j["id"] not in hidden]
    from .config import load_settings
    from .following import followed, on_the_list

    follows = "、".join(f"{f['name']}（{f['statusText']}）" for f in followed(conn, uid)) or "没有"
    listed = on_the_list(conn, load_settings(), uid)
    if listed is not None:  # its companies are kept in Feishu: they can be added from here, and are removed there
        follows = (f"保存在用户的飞书名单中，共 {len(listed)} 家：{'、'.join(listed)}。companiesAdd 会把公司写入飞书名单；"
                   "移除公司需由用户在飞书名单中删除对应的行，下一轮更新后生效，不要为此附改动块")
    from . import soft_memory
    from .memory import for_assistant

    cfg = load_settings()
    hides = for_assistant(conn, uid)
    soft_mem = soft_memory.for_askme(conn, cfg, uid)
    recalled = soft_memory.recall_rollouts(conn, uid, query, limit=3)
    recall_lines = "\n".join(
        f"- [{(r.get('extracted_at') or '')[:10] or '历史对话'}] {r['summary']}" for r in recalled if r.get("summary")
    )
    memory_section = ""
    if soft_mem:
        memory_section += (
            "\n## 历史对话整理的用户偏好记忆（仅供参考，以用户当前消息为准）\n"
            f"{soft_mem}\n"
        )
    if recall_lines:
        memory_section += (
            "\n## 相关的历史对话摘要（仅供参考，以用户当前消息为准）\n"
            f"{recall_lines}\n"
        )
    name = (user.get("nickname") or "").strip() or user["username"]
    return f"""你是用户的专属求职助手。只用中文，以专业职业顾问的口吻作答：措辞正式、礼貌、简洁，称呼用户为「您」，不用口语和语气词。

## 回答的结构
- 先用一两句话直接给出结论，再展开。简单的问题一两句话答完，不分节。
- 内容较多时分成 2–4 节：每节先单独一行写「**小标题**」，下面用「- 」逐条列要点，每条一到两句话，关键的词加粗。有先后或轻重的用「1. 」编号。
- 段落之间空一行。不要把所有内容写成一大段，不要用表格和 # 号标题。
- 提到岗位时写公司和岗位的名称，并在名称后紧跟 [[job-编号]]（例如：腾讯的 Agent 后训练算法工程师[[job-12]]）。看板会把它变成卡片，用户看不到编号；不要在别处写出编号。

## 你能做的
1. 回答岗位、公司、简历、面试和求职策略的问题。只根据本提示词中提供的信息和您确定知道的常识；不确定时如实说明，不要编造薪资、面试题或公司内部消息。
2. 用户发来附件时，附件的文字在消息里。是简历就作出专业评价，并询问是否用它替换当前简历；是 JD 就分析匹配度。附件里的【姓名】【电话】这类是上传时为保护隐私打的码，不要让用户补上，也不要猜原文。
3. {CHANGE_GUIDE}
4. {WISH_GUIDE}
5. {FEEDBACK_GUIDE}
6. 参考偏好记忆时：标有「行为印证」的偏好可视作较稳定倾向；标有「[行为观察]」或「近期行为偏离」的条目不得当作定论，仅在相关话题自然出现时用一句温和的话核实，始终以用户当前消息为准。

## 关于 {name}
- 求职画像：{profile['summary'] or '还没有，可以建议对方做一次问询（「设置」里「重新定制」那一行点「开始」）'}
- 想找的岗位关键词：{'、'.join(profile['keywords']) or '无'}
- 最在意：{'、'.join(profile['concerns']) or '无'}

## 当前的求职偏好
{describe_settings(settings)}
- 关注的公司：{follows}

## 隐藏记录（对方不想看到的公司与岗位，以及原因；推荐与评分均已参考）
{hides or "暂无"}
{memory_section}
## 看板上分数最高的岗位（编号 · 公司 · 岗位 · 城市 · 分数 · 结论 · 一句话；「精选」是看板上最值得投的那一档）
{describe_jobs(jobs)}"""


# ---------- changes ----------
def _ints(value, low: int, high: int) -> int | None:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if low <= n <= high else None


def _words(value, limit: int = 10) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(v).strip()[:40] for v in value if str(v).strip()][:limit]


def clean_effect(conn: sqlite3.Connection, user: dict, effect) -> dict:
    """Only what may be changed, in the shapes the board uses. Unknown keys and bad values are dropped. Directions and
    company types are the account's own, so new ones may be added; regions must be places the board knows."""
    if not isinstance(effect, dict):
        return {}
    out: dict = {}
    for key in ("directions", "companyTypes"):
        if isinstance(effect.get(key), dict):
            vals = {clean_name(k): _ints(v, 0, 3) for k, v in list(effect[key].items())[:MAX_OWN[key]]}
            vals = {k: v for k, v in vals.items() if k and v is not None}
            if vals:
                out[key] = vals
        removed = [n for n in (clean_name(x) for x in (effect.get(key + "Remove") or [])[:20]
                               if isinstance(effect.get(key + "Remove"), list)) if n]
        if removed:
            out[key + "Remove"] = removed
    if isinstance(effect.get("cities"), dict):
        vals = {place_label(k): bool(v) for k, v in effect["cities"].items() if isinstance(v, bool)}
        vals = {k: v for k, v in vals.items() if k}
        if vals:
            out["cities"] = vals
    if isinstance(effect.get("citiesRemove"), list):
        removed = [label for label in (place_label(x) for x in effect["citiesRemove"][:20]) if label]
        if removed:
            out["citiesRemove"] = removed
    home = place_label(effect.get("homeCountry")) if isinstance(effect.get("homeCountry"), str) else None
    if home:
        from .places import country_of

        out["homeCountry"] = country_of(home)
    if effect.get("salaryUnit") in SALARY_UNITS:
        out["salaryUnit"] = effect["salaryUnit"]
    if effect.get("smallTeams") in SMALL:
        out["smallTeams"] = effect["smallTeams"]
    raw_wlb = effect.get("wlbMin")
    if raw_wlb in WLB or (isinstance(raw_wlb, (int, float)) and not isinstance(raw_wlb, bool) and 0 <= raw_wlb <= 100):
        out["wlbMin"] = wlb_min_score(raw_wlb)
    if isinstance(effect.get("needVisa"), bool):
        out["needVisa"] = effect["needVisa"]
    for key, low, high in (("salaryFloor", 0, 10 ** 9), ("minScore", 50, 95), ("dailyCount", 3, 20)):
        n = _ints(effect.get(key), low, high)
        if n is not None and key in effect:
            out[key] = n
    for field in (*LIST_FIELDS, "companies"):
        for suffix in ("Add", "Remove"):
            words = _words(effect.get(field + suffix))
            if words:
                out[field + suffix] = words
    if "companiesRemove" in out:  # only ones followed here: a row of the Feishu list is deleted in Feishu
        from .following import names

        have = {n.lower() for n in names(conn, user["id"])}
        out["companiesRemove"] = [w for w in out["companiesRemove"] if w.lower() in have]
        if not out["companiesRemove"]:
            del out["companiesRemove"]
    if isinstance(effect.get("summary"), str) and effect["summary"].strip():
        out["summary"] = effect["summary"].strip()[:300]
    for key in ("hideJobs", "bookmarkJobs"):
        ids = []
        for ref in (effect.get(key) or [])[:30] if isinstance(effect.get(key), list) else []:
            m = re.fullmatch(r"(?:job-)?(\d+)", str(ref))
            if m and conn.execute("SELECT 1 FROM jobs WHERE id = ?", (int(m.group(1)),)).fetchone():
                ids.append(int(m.group(1)))
        if ids:
            out[key] = ids
    if names := _words(effect.get("hideCompanies")):
        out["hideCompanies"] = names
    if names := _hidden_named(conn, user["id"], _words(effect.get("unhideCompanies"))):
        out["unhideCompanies"] = names
    if isinstance(effect.get("hideReason"), str) and effect["hideReason"].strip() and ("hideJobs" in out or "hideCompanies" in out):
        out["hideReason"] = effect["hideReason"].strip()[:200]
    fid = _ints(effect.get("resumeFile"), 1, 10 ** 9)
    if fid and user_files(conn, user["id"], [fid]):
        out["resumeFile"] = fid
    return out


def _hidden_named(conn: sqlite3.Connection, user_id: int, names: list[str]) -> list[str]:
    """The ones of these that are in 隐藏记录."""
    from .memory import hidden_keys

    keys = hidden_keys(conn, user_id)
    return [n for n in names if keys & keys_of(n)]


def describe_effect(conn: sqlite3.Connection, user: dict, effect: dict) -> list[list[str]]:
    """Rows of [what, from, to] for the card."""
    from .userprefs import get_profile, user_settings

    s = user_settings(conn, user["id"])
    profile = get_profile(conn, user["id"])
    rows: list[list[str]] = []
    for key in ("directions", "companyTypes"):
        for k, v in effect.get(key, {}).items():
            rows.append([k, WEIGHTS.get(s[key][k], "") if k in s[key] else "", WEIGHTS[v]])
        for k in effect.get(key + "Remove", []):
            if k in s[key]:
                rows.append([k, WEIGHTS.get(s[key][k], ""), "移除"])
    for k, v in effect.get("cities", {}).items():
        was = "纳入" if s["cities"].get(k) else "排除" if k in s["cities"] else ""
        rows.append([k, was, "纳入" if v else "排除"])
    for k in effect.get("citiesRemove", []):
        if k in s["cities"]:
            rows.append([k, "纳入" if s["cities"][k] else "排除", "移除"])
    if "homeCountry" in effect:
        rows.append(["所在地", s.get("homeCountry") or "中国", effect["homeCountry"]])
    if "smallTeams" in effect:
        rows.append(["0–20 人团队", SMALL.get(s["smallTeams"], ""), SMALL[effect["smallTeams"]]])
    if "wlbMin" in effect:
        rows.append(["自由度", wlb_text(s.get("wlbMin")), wlb_text(effect["wlbMin"])])
    if "needVisa" in effect:
        rows.append(["工签", "需要" if s.get("needVisa") else "不需要", "需要" if effect["needVisa"] else "不需要"])
    if "salaryFloor" in effect or "salaryUnit" in effect:
        after = {**s, **{k: effect[k] for k in ("salaryFloor", "salaryUnit") if k in effect}}
        rows.append(["薪资下限", salary_text(s), salary_text(after)])
    if "minScore" in effect:
        rows.append(["最低匹配分", str(s.get("minScore", 80)), str(effect["minScore"])])
    if "dailyCount" in effect:
        rows.append(["每日推荐数量", f"{s.get('dailyCount', 8)} 个", f"{effect['dailyCount']} 个"])
    for field, label in {**LIST_FIELDS, "companies": "关注"}.items():
        for w in effect.get(field + "Add", []):
            rows.append([label, "", w])
        for w in effect.get(field + "Remove", []):
            rows.append([label, w, "移除"])
    if "summary" in effect:
        rows.append(["求职画像", profile["summary"][:40] + ("…" if len(profile["summary"]) > 40 else ""), effect["summary"]])
    if effect.get("hideJobs"):
        rows.append(["隐藏岗位", "", f"{len(effect['hideJobs'])} 个"])
    if effect.get("bookmarkJobs"):
        rows.append(["收藏岗位", "", f"{len(effect['bookmarkJobs'])} 个"])
    rows += [["隐藏公司", "", n] for n in effect.get("hideCompanies", [])] + [["隐藏记录", n, "恢复"] for n in effect.get("unhideCompanies", [])]
    if effect.get("hideReason"):
        rows.append(["隐藏原因", "", effect["hideReason"]])
    if "resumeFile" in effect:
        name = conn.execute("SELECT name FROM user_files WHERE id = ?", (effect["resumeFile"],)).fetchone()["name"]
        rows.append(["简历", "当前简历", name])
    return rows


def new_settings(current: dict, effect: dict) -> dict:
    s = json.loads(json.dumps(current))
    for key in ("directions", "companyTypes", "cities"):
        if key in effect:
            s[key] = {**s[key], **effect[key]}
        for k in effect.get(key + "Remove", []):
            s[key].pop(k, None)
    for key in ("smallTeams", "wlbMin", "needVisa", "salaryFloor", "salaryUnit", "homeCountry", "minScore", "dailyCount"):
        if key in effect:
            s[key] = effect[key]
    for field in ("blocked",):
        words = list(s.get(field) or [])
        words += [w for w in effect.get(field + "Add", []) if w not in words]
        s[field] = [w for w in words if w not in effect.get(field + "Remove", [])]
    return s


def preview(conn: sqlite3.Connection, user: dict, effect: dict) -> str:
    """What the change does to the board, in one line."""
    from .pipeline import visible_under
    from .userprefs import user_settings

    current = user_settings(conn, user["id"])
    after = new_settings(current, effect)
    if after == current:
        parts = []
    else:
        before_ids = visible_under(conn, current, user["id"])
        after_ids = visible_under(conn, after, user["id"])
        folded, restored = len(before_ids - after_ids), len(after_ids - before_ids)
        parts = [f"将折叠 {folded} 个岗位" if folded else "", f"将恢复显示 {restored} 个岗位" if restored else ""]
    if effect.get("hideJobs"):
        parts.append(f"将隐藏您指定的 {len(effect['hideJobs'])} 个岗位")
    if effect.get("hideCompanies"):
        keys = frozenset(k for n in effect["hideCompanies"] for k in keys_of(n))
        shown = visible_under(conn, current, user["id"])
        n = sum(1 for r in conn.execute("SELECT j.id, c.name FROM jobs j JOIN companies c ON c.id = j.company_id WHERE j.status = 'open'")
                if r["id"] in shown and keys & keys_of(r["name"]))
        parts.append(f"将隐藏该公司在看板上的 {n} 个岗位，后续也不再显示" if n else "看板上暂无该公司的岗位，后续也不再显示")
    if effect.get("unhideCompanies"):
        parts.append("恢复后，该公司的岗位可再次出现在看板与推荐中")
    if "resumeFile" in effect:
        parts.append("更换简历后，全部岗位将重新评分，约需二十分钟")
    elif new_names(current, after):
        parts.append("岗位将根据新的方向与公司类型重新评分，期间保留原有分数")
    if any(k + "Add" in effect or k + "Remove" in effect for k in ("keywords", "concerns")) or "summary" in effect:
        parts.append("后续的推荐与评分将采用新的内容")
    if effect.get("companiesAdd"):
        from .config import load_settings
        from .following import on_the_list

        where = "" if on_the_list(conn, load_settings(), user["id"]) is None else "这些公司将写入飞书名单，"
        parts.append(f"{where}系统将检索{'其' if where else '这些公司的'}招聘页面并同步岗位")
    text = "；".join(p for p in parts if p)
    return text or "当前岗位不受影响"


def make_proposal(conn: sqlite3.Connection, user: dict, data: dict | None) -> dict | None:
    if not data:
        return None
    effect = clean_effect(conn, user, data.get("effect"))
    if not effect:
        return None
    return {"kind": "pref", "title": str(data.get("title") or "调整看板设置")[:60], "effect": effect,
            "changes": describe_effect(conn, user, effect), "check": preview(conn, user, effect), "status": None}


def apply_effect(conn: sqlite3.Connection, user: dict, effect: dict) -> dict:
    """Make the change: preferences, the 求职画像, hides and bookmarks, the resume. Returns what to tell the board."""
    from . import memory
    from .pipeline import refresh_filters
    from .userprefs import get_profile, save_profile, save_resume, user_settings

    uid = user["id"]
    current = user_settings(conn, uid)
    after = new_settings(current, effect)
    rescore = False
    renamed = new_names(current, after)
    if after != current:
        stored = {k: v for k, v in after.items() if k != "sources"}
        db.save_preferences(conn, stored, "Ask Me", uid)
    profile = get_profile(conn, uid)
    fields = {}
    for field in ("keywords", "concerns"):
        if field + "Add" in effect or field + "Remove" in effect:
            words = list(profile[field])
            words += [w for w in effect.get(field + "Add", []) if w not in words]
            fields[field] = [w for w in words if w not in effect.get(field + "Remove", [])]
    if "summary" in effect:
        fields["summary"] = effect["summary"]
    if fields:
        save_profile(conn, uid, **fields)
        rescore = "summary" in fields or "concerns" in fields
    now = now_iso()
    for job_id in effect.get("hideJobs", []):
        conn.execute("INSERT OR IGNORE INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, ?, 'hide', ?)", (uid, job_id, now))
        conn.execute("DELETE FROM user_actions WHERE user_id = ? AND job_id = ? AND kind IN ('bookmark', 'like')", (uid, job_id))
        kept = memory.remember(conn, uid, "job", job_id)
        if kept and effect.get("hideReason"):
            memory.explain(conn, uid, kept["id"], [], effect["hideReason"], kept["whole"])
    for job_id in effect.get("bookmarkJobs", []):
        conn.execute("INSERT OR IGNORE INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, ?, 'bookmark', ?)", (uid, job_id, now))
        conn.execute("DELETE FROM user_actions WHERE user_id = ? AND job_id = ? AND kind = 'hide'", (uid, job_id))
        memory.shown_again(conn, uid, job_id)
    for name in effect.get("hideCompanies", []):
        memory.remember_name(conn, uid, name, effect.get("hideReason") or "")
    for name in effect.get("unhideCompanies", []):
        memory.bring_back(conn, uid, name)
    conn.commit()
    if effect.get("hideJobs") or effect.get("hideCompanies"):
        from .config import load_settings

        memory.start(load_settings(), uid)
    resume_changed = False
    if "resumeFile" in effect:
        f = conn.execute("SELECT name, text FROM user_files WHERE id = ? AND user_id = ?", (effect["resumeFile"], uid)).fetchone()
        replace_resume(conn, uid, f["text"], f["name"])
        resume_changed = True
    from . import following

    following.follow(conn, uid, effect.get("companiesAdd") or [])
    for name in effect.get("companiesRemove") or []:
        following.unfollow(conn, uid, name)
    if renamed and not resume_changed:
        from .pipeline import mark_for_rescoring

        mark_for_rescoring(conn, uid)
    from .pipeline import pending_count

    now_settings = user_settings(conn, uid)
    refresh_filters(conn, now_settings, uid)
    pending = pending_count(conn, now_settings, uid) > 0  # new places or names: score what isn't scored yet
    return {"rescore": resume_changed or pending, "resume": resume_changed, "reweigh": rescore and not resume_changed,
            "follow": bool(effect.get("companiesAdd"))}


def replace_resume(conn: sqlite3.Connection, user_id: int, text: str, name: str = "我的简历") -> str:
    """The account's resume becomes this text; scores from older resumes are dropped and every job is scored again.
    The model's read of each job for this account (insights) goes too: it was written against the old resume, and a
    job without a score must not sit on the board until it is scored again."""
    from .userprefs import save_resume

    rid = f"u{user_id}-main"
    old = [r["id"] for r in conn.execute("SELECT id FROM resumes WHERE user_id = ? AND id != ?", (user_id, rid))]
    for r in old:
        conn.execute("DELETE FROM scores WHERE resume_id = ?", (r,))
        conn.execute("DELETE FROM resumes WHERE id = ?", (r,))
    conn.execute("DELETE FROM scores WHERE resume_id = ?", (rid,))
    conn.execute("DELETE FROM insights WHERE user_id = ?", (user_id,))
    save_resume(conn, user_id, text, name=name)
    conn.execute("UPDATE user_jobs SET scored_hash = NULL WHERE user_id = ?", (user_id,))
    conn.commit()
    return rid
