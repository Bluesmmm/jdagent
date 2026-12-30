"""Batch 1 tests: compaction tables, indexes, soft-delete cleanup, and soft_memory guards."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import api, askme, auth, daily, db, soft_memory
from app.auth import Throttle, create_user
from app.config import load_settings
from app.llm import LLMError
from app.prefs import default_settings
from app.source_config import is_due, mark_ran
from app.userprefs import save_resume


EXPECTED_COMPACTION_COLUMNS = {
    "conversation_id",
    "summary_json",
    "summarized_up_to_message_id",
    "rotated_up_to_message_id",
    "summarized_doc_keys",
    "rotated_doc_keys",
    "source_chars",
    "model",
    "version",
    "status",
    "lease_token",
    "lease_until",
    "cooldown_until",
    "failed_signature",
    "updated_at",
    "error_note",
}

EXPECTED_OLD_SESSION_COLUMNS = {
    "session_id",
    "conversation_id",
    "user_id",
    "created_at",
    "deleted_at",
}

EXPECTED_INDEXES = {
    "messages_conv_id": "messages",
    "conversations_user_updated": "conversations",
    "user_files_user": "user_files",
    "old_sessions_conv": "conversation_old_sessions",
    "old_sessions_user": "conversation_old_sessions",
    "old_sessions_pending": "conversation_old_sessions",
}


class FakeLLM:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls: list[dict] = []

    def chat_json(self, *, purpose, model, messages, **kw):
        self.calls.append({"purpose": purpose, "model": model, "messages": messages, **kw})
        if not self.outputs:
            raise AssertionError(f"Unexpected LLM call for {purpose}")
        out = self.outputs.pop(0)
        if callable(out):
            out = out()
        if isinstance(out, Exception):
            raise out
        return out


class InterceptingConn:
    """Thin proxy around sqlite3.Connection to inject a concurrent write right before a target SQL."""

    def __init__(self, real: sqlite3.Connection, trigger_substr: str, hook):
        self._real = real
        self._trigger = trigger_substr
        self._hook = hook
        self._fired = False

    def execute(self, sql, params=()):
        if not self._fired and self._trigger in sql:
            self._fired = True
            self._hook()
        return self._real.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "batch1.db"
    monkeypatch.setenv("APP_DB", str(db_path))
    monkeypatch.setenv("GLM_API_KEY", "test-glm-key")
    monkeypatch.setattr(soft_memory, "_timers", {})
    conn = db.connect(db_path)
    cfg = load_settings()
    admin_id = create_user(conn, "admin", "admin-password", admin=True)
    alice_id = create_user(conn, "alice", "alice-password")
    bob_id = create_user(conn, "bob", "bob-password")
    db.save_preferences(conn, default_settings(), "test", alice_id)
    db.save_preferences(conn, default_settings(), "test", bob_id)
    save_resume(conn, alice_id, "RL engineer.")
    save_resume(conn, bob_id, "Backend engineer.")
    yield conn, cfg, db_path, admin_id, alice_id, bob_id
    for uid in (admin_id, alice_id, bob_id):
        soft_memory._cancel_user_timers(uid)
    conn.close()


def _new_conv(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    kind: str = "chat",
    session_id: str | None = None,
    deleted_at: str | None = None,
) -> int:
    now = db.now_iso()
    cur = conn.execute(
        """INSERT INTO conversations (user_id, kind, title, session_id, created_at, updated_at, deleted_at)
           VALUES (?, ?, 'test chat', ?, ?, ?, ?)""",
        (user_id, kind, session_id, now, now, deleted_at),
    )
    conn.commit()
    return int(cur.lastrowid)


def _add_msg(conn: sqlite3.Connection, cid: int, role: str, text: str, *, extra: dict | None = None, created_at: str | None = None) -> int:
    ts = created_at or db.now_iso()
    cur = conn.execute(
        "INSERT INTO messages (conversation_id, role, text, extra, created_at) VALUES (?, ?, ?, ?, ?)",
        (cid, role, text, json.dumps(extra, ensure_ascii=False) if extra else None, ts),
    )
    conn.commit()
    return int(cur.lastrowid)


def _add_old_session(conn: sqlite3.Connection, sid: str, cid: int, user_id: int, *, deleted_at: str | None = None) -> None:
    conn.execute(
        """INSERT INTO conversation_old_sessions (session_id, conversation_id, user_id, created_at, deleted_at)
           VALUES (?, ?, ?, ?, ?)""",
        (sid, cid, user_id, db.now_iso(), deleted_at),
    )
    conn.commit()


def _add_compaction(conn: sqlite3.Connection, cid: int, summary: str = '{"decisions":["ok"]}') -> None:
    conn.execute(
        "INSERT INTO conversation_compactions (conversation_id, summary_json, updated_at) VALUES (?, ?, ?)",
        (cid, summary, db.now_iso()),
    )
    conn.commit()


def _register_dummy_timer(cid: int, user_id: int) -> threading.Timer:
    timer = threading.Timer(600.0, lambda: None)
    timer.daemon = True
    with soft_memory._timer_guard:
        soft_memory._timers[cid] = (user_id, timer)
    timer.start()
    return timer


def test_schema_tables_indexes_and_legacy_migration_idempotent(tmp_path):
    # Fresh DB
    fresh_path = tmp_path / "fresh.db"
    conn = db.connect(fresh_path)
    try:
        comp_cols = {r[1] for r in conn.execute("PRAGMA table_info(conversation_compactions)")}
        old_cols = {r[1] for r in conn.execute("PRAGMA table_info(conversation_old_sessions)")}
        assert comp_cols == EXPECTED_COMPACTION_COLUMNS
        assert len(comp_cols) == 16
        assert old_cols == EXPECTED_OLD_SESSION_COLUMNS
        assert len(old_cols) == 5

        indexes = {
            r[1]: (r[2], r[4] or "")
            for r in conn.execute("SELECT type, name, tbl_name, rootpage, sql FROM sqlite_master WHERE type = 'index'")
        }
        for name, tbl in EXPECTED_INDEXES.items():
            assert name in indexes, f"missing index {name}"
            assert indexes[name][0] == tbl
        assert "WHERE deleted_at IS NULL" in indexes["old_sessions_pending"][1].upper().replace("WHERE DELETED_AT IS NULL", "WHERE deleted_at IS NULL")
    finally:
        conn.close()

    # Simulated legacy DB missing the two new tables and six indexes, with a historical soft-deleted skipped rollout
    legacy_path = tmp_path / "legacy.db"
    raw = sqlite3.connect(legacy_path)
    raw.executescript(db.SCHEMA)
    for idx in EXPECTED_INDEXES:
        raw.execute(f"DROP INDEX IF EXISTS {idx}")
    raw.execute("DROP TABLE IF EXISTS conversation_compactions")
    raw.execute("DROP TABLE IF EXISTS conversation_old_sessions")
    raw.execute("PRAGMA foreign_keys=ON")
    now = db.now_iso()
    raw.execute(
        "INSERT INTO conversations (id, user_id, kind, title, created_at, updated_at) VALUES (1, 1, 'chat', NULL, ?, ?)",
        (now, now),
    )
    raw.commit()
    raw.close()

    # First migration via db.connect adds deleted_at, tables, indexes
    c1 = db.connect(legacy_path)
    c1.execute("UPDATE conversations SET deleted_at = ? WHERE id = 1", (now,))
    c1.execute(
        """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status)
           VALUES (1, 1, 'chat', 0, '', '[]', 'skipped')"""
    )
    c1.commit()
    c1.close()

    # Second migration is idempotent and preserves historical soft-deleted skipped rollout
    c2 = db.connect(legacy_path)
    try:
        comp_cols = {r[1] for r in c2.execute("PRAGMA table_info(conversation_compactions)")}
        old_cols = {r[1] for r in c2.execute("PRAGMA table_info(conversation_old_sessions)")}
        assert comp_cols == EXPECTED_COMPACTION_COLUMNS
        assert old_cols == EXPECTED_OLD_SESSION_COLUMNS
        for idx in EXPECTED_INDEXES:
            row = c2.execute("SELECT name FROM sqlite_master WHERE type='index' AND name=?", (idx,)).fetchone()
            assert row is not None, f"missing index {idx} after re-migration"
        legacy_rollout = c2.execute("SELECT status FROM memory_rollouts WHERE conversation_id = 1").fetchone()
        assert legacy_rollout is not None and legacy_rollout["status"] == "skipped"
    finally:
        c2.close()


def test_soft_memory_five_entries_filter_soft_deleted(env, monkeypatch):
    conn, cfg, _db_path, _admin_id, alice_id, _bob_id = env
    past_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    now = db.now_iso()

    # 1. mark_and_schedule filters deleted_at IS NULL
    deleted_cid = _new_conv(conn, alice_id, deleted_at=now)
    _add_msg(conn, deleted_cid, "user", "我想优先考虑新加坡后训练岗位", created_at=past_ts)
    assert soft_memory.mark_and_schedule(conn, cfg, alice_id, deleted_cid, delay_seconds=60.0) is False
    assert conn.execute("SELECT 1 FROM memory_rollouts WHERE conversation_id = ?", (deleted_cid,)).fetchone() is None
    assert deleted_cid not in soft_memory._timers

    # 2. extract_conversation filters deleted_at IS NULL
    llm = FakeLLM({"summary": "should not run", "candidates": [], "conflicts": []})
    assert soft_memory.extract_conversation(conn, cfg, llm, alice_id, deleted_cid) == "noop"
    assert llm.calls == []
    assert conn.execute("SELECT 1 FROM memory_rollouts WHERE conversation_id = ?", (deleted_cid,)).fetchone() is None

    # 3. consolidate_user skips soft-deleted extracted rollout while consolidating live rollout
    del_extracted = _new_conv(conn, alice_id, deleted_at=now)
    live_extracted = _new_conv(conn, alice_id)
    for cid, text in ((del_extracted, "偏好远程纯异步办公"), (live_extracted, "偏好关注大模型推理工程")):
        conn.execute(
            """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status, extracted_at)
               VALUES (?, ?, 'chat', 1, 'sum', ?, 'extracted', ?)""",
            (
                cid,
                alice_id,
                json.dumps([{"kind": "preference", "section": "长期偏好", "content": text, "life": "long", "strength": 2, "quote": text}], ensure_ascii=False),
                past_ts,
            ),
        )
    conn.commit()
    res = soft_memory.consolidate_user(conn, cfg, alice_id)
    assert res["merged"] == 1
    assert conn.execute("SELECT status FROM memory_rollouts WHERE conversation_id = ?", (del_extracted,)).fetchone()["status"] == "extracted"
    assert conn.execute("SELECT status FROM memory_rollouts WHERE conversation_id = ?", (live_extracted,)).fetchone()["status"] == "consolidated"
    mem_text = soft_memory.for_askme(conn, cfg, alice_id)
    assert "大模型推理工程" in mem_text
    assert "远程纯异步办公" not in mem_text

    # 4. catch_up_pending skips soft-deleted rows across all OR branches (pending, extracted, EXISTS new user msg)
    del_pending = _new_conv(conn, alice_id, deleted_at=now)
    conn.execute(
        """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status)
           VALUES (?, ?, 'chat', 0, '', '[]', 'pending')""",
        (del_pending, alice_id),
    )
    _add_msg(conn, del_pending, "user", "软删 pending 不该被补提炼", created_at=past_ts)

    del_new_msg = _new_conv(conn, alice_id, deleted_at=now)
    _add_msg(conn, del_new_msg, "user", "软删 无 rollout 不该被补提炼", created_at=past_ts)

    live_new_msg = _new_conv(conn, alice_id)
    _add_msg(conn, live_new_msg, "user", "我更偏好东京的算法研究团队", created_at=past_ts)
    conn.commit()

    extracted_cids: list[int] = []
    consolidated_uids: list[int] = []

    def fake_extract(_conn, _settings, _llm, _uid, cid):
        extracted_cids.append(cid)
        return "extracted"

    def fake_consolidate(_conn, _settings, uid, now=None):
        consolidated_uids.append(uid)
        return {"merged": 0}

    monkeypatch.setattr(soft_memory, "extract_conversation", fake_extract)
    monkeypatch.setattr(soft_memory, "consolidate_user", fake_consolidate)
    monkeypatch.setattr(soft_memory, "GLMClient", lambda *a, **k: object())
    monkeypatch.setattr(soft_memory, "for_user", lambda c, uid: c)
    # Reset live_extracted so only deleted extracted row remains from branch 2
    conn.execute("UPDATE memory_rollouts SET status = 'consolidated' WHERE conversation_id = ?", (live_extracted,))
    conn.commit()

    catch = soft_memory.catch_up_pending(conn, cfg)
    assert extracted_cids == [live_new_msg]
    assert del_pending not in extracted_cids
    assert del_new_msg not in extracted_cids
    assert del_extracted not in extracted_cids
    assert catch["extracted"] == 1
    assert consolidated_uids == [alice_id]

    # 5. recall_rollouts filters deleted_at IS NULL
    del_recall = _new_conv(conn, alice_id, deleted_at=now)
    live_recall = _new_conv(conn, alice_id)
    for cid, summary in ((del_recall, "上次讨论新加坡薪资和签证"), (live_recall, "上次讨论新加坡模型公司")):
        conn.execute(
            """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status, extracted_at)
               VALUES (?, ?, 'chat', 1, ?, '[]', 'consolidated', ?)""",
            (cid, alice_id, summary, past_ts),
        )
    conn.commit()
    recalled = soft_memory.recall_rollouts(conn, alice_id, "还记得我们上次聊过新加坡吗", limit=5)
    recalled_ids = [r["conversation_id"] for r in recalled]
    assert live_recall in recalled_ids
    assert recalled_ids[0] == live_recall
    assert set(recalled_ids).isdisjoint({deleted_cid, del_extracted, del_pending, del_new_msg, del_recall})


def test_extract_conversation_guards_concurrent_soft_delete(env):
    conn, cfg, db_path, _admin_id, alice_id, _bob_id = env

    def soft_delete_from_other_conn(cid: int) -> None:
        other = sqlite3.connect(db_path)
        try:
            other.execute("UPDATE conversations SET deleted_at = ? WHERE id = ?", (db.now_iso(), cid))
            other.commit()
        finally:
            other.close()

    # Case A: soft-deleted right after SELECT conversations and before INSERT OR IGNORE ... SELECT
    cid_insert = _new_conv(conn, alice_id)
    _add_msg(conn, cid_insert, "user", "我希望去新加坡做强化学习研究")
    llm_insert = FakeLLM({"summary": "nope", "candidates": [], "conflicts": []})
    proxy = InterceptingConn(
        conn,
        "INSERT OR IGNORE INTO memory_rollouts",
        lambda: soft_delete_from_other_conn(cid_insert),
    )
    assert soft_memory.extract_conversation(proxy, cfg, llm_insert, alice_id, cid_insert) == "noop"
    assert llm_insert.calls == []
    assert conn.execute("SELECT 1 FROM memory_rollouts WHERE conversation_id = ?", (cid_insert,)).fetchone() is None
    assert not conn.in_transaction

    # Case B: trivial turn UPDATE ... AND EXISTS sees rowcount == 0 when soft-deleted right before UPDATE
    cid_trivial = _new_conv(conn, alice_id)
    _add_msg(conn, cid_trivial, "user", "谢谢")
    conn.execute(
        """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status)
           VALUES (?, ?, 'chat', 0, '', '[]', 'pending')""",
        (cid_trivial, alice_id),
    )
    conn.commit()
    proxy_trivial = InterceptingConn(
        conn,
        "SET last_message_id = ?, contains_external",
        lambda: soft_delete_from_other_conn(cid_trivial),
    )
    assert soft_memory.extract_conversation(proxy_trivial, cfg, FakeLLM(), alice_id, cid_trivial) == "noop"
    row_t = conn.execute("SELECT status, last_message_id FROM memory_rollouts WHERE conversation_id = ?", (cid_trivial,)).fetchone()
    assert row_t["status"] == "pending" and row_t["last_message_id"] == 0
    assert not conn.in_transaction

    # Case C: extracted success UPDATE ... AND EXISTS sees rowcount == 0 when soft-deleted during LLM call
    cid_extract = _new_conv(conn, alice_id)
    _add_msg(conn, cid_extract, "user", "我想重点看做强化学习的公司，新加坡优先")
    conn.execute(
        """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status)
           VALUES (?, ?, 'chat', 0, '', '[]', 'pending')""",
        (cid_extract, alice_id),
    )
    conn.commit()
    llm_extract = FakeLLM(
        lambda: (soft_delete_from_other_conn(cid_extract), {"summary": "新加坡 RL", "candidates": [], "conflicts": []})[1]
    )
    assert soft_memory.extract_conversation(conn, cfg, llm_extract, alice_id, cid_extract) == "noop"
    assert len(llm_extract.calls) == 1
    row_e = conn.execute("SELECT status, summary, last_message_id FROM memory_rollouts WHERE conversation_id = ?", (cid_extract,)).fetchone()
    assert row_e["status"] == "pending" and row_e["summary"] == "" and row_e["last_message_id"] == 0
    assert not conn.in_transaction

    # Case D: failed UPDATE ... AND EXISTS sees rowcount == 0 when soft-deleted during failing LLM call
    cid_fail = _new_conv(conn, alice_id)
    _add_msg(conn, cid_fail, "user", "我更偏好做多模态和后训练的大厂研究院")
    conn.execute(
        """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status)
           VALUES (?, ?, 'chat', 0, '', '[]', 'pending')""",
        (cid_fail, alice_id),
    )
    conn.commit()

    def fail_after_delete():
        soft_delete_from_other_conn(cid_fail)
        raise LLMError("boom")

    llm_fail = FakeLLM(fail_after_delete, fail_after_delete)
    assert soft_memory.extract_conversation(conn, cfg, llm_fail, alice_id, cid_fail) == "noop"
    row_f = conn.execute("SELECT status, error_note FROM memory_rollouts WHERE conversation_id = ?", (cid_fail,)).fetchone()
    assert row_f["status"] == "pending" and row_f["error_note"] is None
    assert not conn.in_transaction


def test_delete_conversation_and_sessions_of_cleanup_and_timer_guards(env, monkeypatch):
    conn, _cfg, _db_path, _admin_id, alice_id, bob_id = env
    cid = _new_conv(conn, alice_id, session_id="sid-current")
    other_cid = _new_conv(conn, bob_id, session_id="sid-bob")
    _add_msg(conn, cid, "user", "hello")
    _add_msg(conn, cid, "agent", "world")
    _add_old_session(conn, "sid-old-pending-1", cid, alice_id, deleted_at=None)
    _add_old_session(conn, "sid-current", cid, alice_id, deleted_at=None)  # duplicate of current to test dedup
    _add_old_session(conn, "sid-old-done", cid, alice_id, deleted_at=db.now_iso())
    _add_old_session(conn, "sid-bob-old", other_cid, bob_id, deleted_at=None)
    _add_compaction(conn, cid)
    conn.execute(
        """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status)
           VALUES (?, ?, 'chat', 1, 'sum', '[]', 'pending')""",
        (cid, alice_id),
    )
    conn.commit()

    # sessions_of combines current + pending old, deduplicated, scoped to user_id
    assert askme.sessions_of(conn, alice_id) == ["sid-current", "sid-old-pending-1"]
    assert askme.sessions_of(conn, bob_id) == ["sid-bob", "sid-bob-old"]

    timer = _register_dummy_timer(cid, alice_id)
    calls: list[list[str]] = []

    # 1. File deletion failure: raises AskMeError, leaves DB and timer untouched
    def fail_delete(sids):
        calls.append(list(sids))
        raise askme.AskMeError("助手服务暂不可用，请稍后重试")

    monkeypatch.setattr(askme, "delete_records", fail_delete)
    conv = askme.conversation(conn, alice_id, cid)
    with pytest.raises(askme.AskMeError):
        askme.delete_conversation(conn, conv)
    assert calls == [["sid-current", "sid-old-pending-1"]]
    assert askme.conversation(conn, alice_id, cid) is not None
    assert conn.execute("SELECT 1 FROM conversation_compactions WHERE conversation_id = ?", (cid,)).fetchone() is not None
    assert conn.execute("SELECT COUNT(*) FROM conversation_old_sessions WHERE conversation_id = ?", (cid,)).fetchone()[0] == 3
    assert conn.execute("SELECT 1 FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone() is not None
    assert cid in soft_memory._timers and timer.is_alive()

    # 2. DB transaction rollback: does NOT cancel timer and rolls back deletions
    calls.clear()
    cancel_calls: list[int] = []
    orig_cancel = soft_memory.cancel_timer
    monkeypatch.setattr(askme, "delete_records", lambda sids: calls.append(list(sids)))
    monkeypatch.setattr(soft_memory, "cancel_timer", lambda c: cancel_calls.append(c) or orig_cancel(c))
    conn.execute(
        """CREATE TRIGGER fail_conv_soft_delete BEFORE UPDATE ON conversations
           BEGIN SELECT RAISE(ABORT, 'simulated failure'); END"""
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError, match="simulated failure"):
        askme.delete_conversation(conn, conv)
    assert cancel_calls == []
    assert cid in soft_memory._timers and timer.is_alive()
    assert conn.execute("SELECT 1 FROM conversation_compactions WHERE conversation_id = ?", (cid,)).fetchone() is not None
    assert conn.execute("SELECT COUNT(*) FROM conversation_old_sessions WHERE conversation_id = ?", (cid,)).fetchone()[0] == 3
    assert conn.execute("SELECT 1 FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone() is not None

    # 3. Success: cleans all tables in same transaction and cancels timer after commit
    conn.execute("DROP TRIGGER fail_conv_soft_delete")
    conn.commit()
    calls.clear()
    askme.delete_conversation(conn, conv)
    assert calls == [["sid-current", "sid-old-pending-1"]]
    assert askme.conversation(conn, alice_id, cid) is None
    assert conn.execute("SELECT 1 FROM conversation_compactions WHERE conversation_id = ?", (cid,)).fetchone() is None
    assert conn.execute("SELECT COUNT(*) FROM conversation_old_sessions WHERE conversation_id = ?", (cid,)).fetchone()[0] == 0
    assert conn.execute("SELECT 1 FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone() is None
    assert cancel_calls == [cid]
    assert cid not in soft_memory._timers
    assert timer.finished.is_set()
    # Bob's data is untouched
    assert conn.execute("SELECT 1 FROM conversation_old_sessions WHERE session_id = 'sid-bob-old'").fetchone() is not None


def test_remove_account_and_delete_account_cleanup_and_timers(env, monkeypatch):
    conn, _cfg, db_path, _admin_id, alice_id, bob_id = env
    monkeypatch.setattr(api, "throttle", Throttle())
    a_cid = _new_conv(conn, alice_id, session_id="alice-cur")
    b_cid = _new_conv(conn, bob_id, session_id="bob-cur")
    _add_old_session(conn, "alice-old-1", a_cid, alice_id, deleted_at=None)
    _add_old_session(conn, "alice-cur", a_cid, alice_id, deleted_at=None)
    _add_old_session(conn, "alice-old-done", a_cid, alice_id, deleted_at=db.now_iso())
    _add_old_session(conn, "bob-old-1", b_cid, bob_id, deleted_at=None)
    _add_compaction(conn, a_cid)
    _add_compaction(conn, b_cid)

    a_timer = _register_dummy_timer(a_cid, alice_id)
    b_timer = _register_dummy_timer(b_cid, bob_id)

    client = TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"}).status_code == 200

    # 1. File deletion failure returns 503 and preserves user + rows + timer
    deleted_batches: list[list[str]] = []

    def fail_delete(sids):
        deleted_batches.append(list(sids))
        raise askme.AskMeError("助手服务暂不可用，请稍后重试")

    monkeypatch.setattr(askme, "delete_records", fail_delete)
    resp = client.post(f"/api/accounts/{alice_id}/remove")
    assert resp.status_code == 503
    assert deleted_batches == [["alice-cur", "alice-old-1"]]
    assert conn.execute("SELECT 1 FROM users WHERE id = ?", (alice_id,)).fetchone() is not None
    assert conn.execute("SELECT 1 FROM conversation_compactions WHERE conversation_id = ?", (a_cid,)).fetchone() is not None
    assert conn.execute("SELECT 1 FROM conversation_old_sessions WHERE session_id = 'alice-old-1'").fetchone() is not None
    assert a_cid in soft_memory._timers and a_timer.is_alive()

    # 2. Rollback inside auth.delete_account does NOT call _cancel_user_timers
    cancel_users: list[int] = []
    orig_cancel_user = soft_memory._cancel_user_timers
    monkeypatch.setattr(soft_memory, "_cancel_user_timers", lambda uid: cancel_users.append(uid) or orig_cancel_user(uid))
    conn.execute(
        """CREATE TRIGGER fail_user_delete BEFORE DELETE ON users
           BEGIN SELECT RAISE(ABORT, 'simulated user delete failure'); END"""
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError, match="simulated user delete failure"):
        auth.delete_account(conn, alice_id)
    assert cancel_users == []
    assert a_cid in soft_memory._timers and a_timer.is_alive()
    assert conn.execute("SELECT 1 FROM conversation_compactions WHERE conversation_id = ?", (a_cid,)).fetchone() is not None
    assert conn.execute("SELECT 1 FROM conversation_old_sessions WHERE user_id = ?", (alice_id,)).fetchone() is not None
    conn.execute("DROP TRIGGER fail_user_delete")
    conn.commit()

    # 3. Successful remove_account deletes compactions, old_sessions, user, and cancels only alice's timers
    deleted_batches.clear()
    monkeypatch.setattr(askme, "delete_records", lambda sids: deleted_batches.append(list(sids)))
    resp = client.post(f"/api/accounts/{alice_id}/remove")
    assert resp.status_code == 200
    assert deleted_batches == [["alice-cur", "alice-old-1"]]
    assert conn.execute("SELECT 1 FROM users WHERE id = ?", (alice_id,)).fetchone() is None
    assert conn.execute("SELECT 1 FROM conversation_compactions WHERE conversation_id = ?", (a_cid,)).fetchone() is None
    assert conn.execute("SELECT COUNT(*) FROM conversation_old_sessions WHERE user_id = ?", (alice_id,)).fetchone()[0] == 0
    assert cancel_users == [alice_id]
    assert a_cid not in soft_memory._timers and a_timer.finished.is_set()
    # Bob remains intact
    assert conn.execute("SELECT 1 FROM conversation_compactions WHERE conversation_id = ?", (b_cid,)).fetchone() is not None
    assert conn.execute("SELECT 1 FROM conversation_old_sessions WHERE session_id = 'bob-old-1'").fetchone() is not None
    assert b_cid in soft_memory._timers and b_timer.is_alive()


def test_daily_run_web_cleans_old_sessions_when_not_due_and_skips_on_bridge_down(env, monkeypatch, tmp_path):
    conn, cfg, _db_path, _admin_id, alice_id, _bob_id = env
    mark_ran(conn, "web")
    assert is_due(conn, "web", 3) is False

    # Stub web-unrelated calls so run_web never touches network
    from app import custom_sources

    monkeypatch.setattr(custom_sources, "run_due_custom_sources", lambda c, h: {"ran": 0, "new": 0})
    monkeypatch.setattr(daily, "collect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("collect should not run when web_due=False")))

    cid = _new_conv(conn, alice_id)
    _add_old_session(conn, "old-ok-1", cid, alice_id, deleted_at=None)
    _add_old_session(conn, "old-ok-2", cid, alice_id, deleted_at=None)
    _add_old_session(conn, "old-already-done", cid, alice_id, deleted_at=db.now_iso())

    called: list[list[str]] = []
    real_delete = askme.delete_records
    monkeypatch.setattr(askme, "delete_records", lambda sids: called.append(list(sids)))
    report = daily.run_web(conn, cfg)
    assert report["oldSessions"] == {"deleted": 2, "failed": 0, "skipped": 0}
    assert called == [["old-ok-1"], ["old-ok-2"]]
    assert conn.execute("SELECT COUNT(*) FROM conversation_old_sessions WHERE deleted_at IS NULL").fetchone()[0] == 0

    # Non-connection AskMeError logs failure and continues to next row
    _add_old_session(conn, "old-err-1", cid, alice_id, deleted_at=None)
    _add_old_session(conn, "old-err-2", cid, alice_id, deleted_at=None)
    called.clear()

    def fail_first_only(sids):
        called.append(list(sids))
        if sids == ["old-err-1"]:
            raise askme.AskMeError("删除失败，请稍后重试")

    monkeypatch.setattr(askme, "delete_records", fail_first_only)
    report2 = daily.run_web(conn, cfg)
    assert report2["oldSessions"] == {"deleted": 1, "failed": 1, "skipped": 0}
    assert called == [["old-err-1"], ["old-err-2"]]
    assert conn.execute("SELECT deleted_at FROM conversation_old_sessions WHERE session_id = 'old-err-1'").fetchone()["deleted_at"] is None
    assert conn.execute("SELECT deleted_at FROM conversation_old_sessions WHERE session_id = 'old-err-2'").fetchone()["deleted_at"] is not None

    # Wrapped ConnectionRefusedError via __cause__ stops immediately after 1 call
    _add_old_session(conn, "old-refused-2", cid, alice_id, deleted_at=None)
    called.clear()

    def raise_wrapped_refused(sids):
        called.append(list(sids))
        try:
            raise ConnectionRefusedError("refused")
        except ConnectionRefusedError as exc:
            raise askme.AskMeError("助手服务暂不可用，请稍后重试") from exc

    monkeypatch.setattr(askme, "delete_records", raise_wrapped_refused)
    report3 = daily.run_web(conn, cfg)
    assert called == [["old-err-1"]]
    assert report3["oldSessions"] == {"deleted": 0, "failed": 0, "skipped": 2}

    # Direct FileNotFoundError stops immediately after 1 call
    called.clear()

    def raise_fnf(sids):
        called.append(list(sids))
        raise FileNotFoundError("no socket")

    monkeypatch.setattr(askme, "delete_records", raise_fnf)
    report4 = daily.run_web(conn, cfg)
    assert called == [["old-err-1"]]
    assert report4["oldSessions"] == {"deleted": 0, "failed": 0, "skipped": 2}

    # Real askme.delete_records against nonexistent socket preserves FileNotFoundError in __cause__ and skips remaining
    called.clear()
    with tempfile.TemporaryDirectory(dir="/tmp") as short_dir:
        monkeypatch.setattr(askme, "SOCKET", os.path.join(short_dir, "missing.sock"))

        def spy_delete(sids):
            called.append(list(sids))
            return real_delete(sids)

        monkeypatch.setattr(askme, "delete_records", spy_delete)
        report5 = daily.run_web(conn, cfg)
    assert called == [["old-err-1"]]
    assert report5["oldSessions"] == {"deleted": 0, "failed": 0, "skipped": 2}
