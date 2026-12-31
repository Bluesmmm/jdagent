"""Batch 4 tests: Ask Me context compaction, silent rotation, prefix reorder, job_id persistence, and SessionGone."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socketserver
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import api, askme, compaction, db, source_config
from app.auth import Throttle, create_user
from app.config import load_settings
from app.llm import LLMError, LLMFormatError


VALID_SUMMARY = {
    "decisions": ["优先关注新加坡后训练岗位"],
    "jobs": ["job-1 · Acme · ML"],
    "constraints": ["暂不考虑外包"],
    "proposals": ["调高薪资下限（状态：pending）"],
    "notes": ["已审阅附件简历"],
}


class ScriptedBridge:
    def __init__(self):
        self.replies: list[str] = []
        self.requests: list[dict] = []
        self.forgotten: list[str] = []
        self.sessions: set[str] = set()
        d = tempfile.mkdtemp(dir="/tmp")
        self.path = os.path.join(d, "compact.sock")
        bridge = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                req = json.loads(self.rfile.readline())
                if "forget" in req:
                    bridge.forgotten += req["forget"]
                    self.wfile.write(b'{"type": "done"}\n')
                    return
                bridge.requests.append(req)
                if req["resume"] and req["session_id"] not in bridge.sessions:
                    self.wfile.write(b'{"type": "error", "gone": true, "message": "gone"}\n')
                    return
                reply = bridge.replies.pop(0) if bridge.replies else "好的，已收到。"
                if reply.startswith("ERROR:"):
                    self.wfile.write((json.dumps({"type": "error", "message": reply[6:]}) + "\n").encode())
                    return
                bridge.sessions.add(req["session_id"])
                self.wfile.write((json.dumps({"type": "delta", "text": reply}, ensure_ascii=False) + "\n").encode())
                self.wfile.write((json.dumps({"type": "done", "text": reply}, ensure_ascii=False) + "\n").encode())

        self.server = socketserver.ThreadingUnixStreamServer(self.path, Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class FakeCompactLLM:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls: list[dict] = []
        self.closed = False

    def chat_json(self, **kw):
        self.calls.append(kw)
        if not self.outputs:
            return dict(VALID_SUMMARY)
        item = self.outputs.pop(0)
        if callable(item):
            item = item(kw)
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        self.closed = True


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "c.db"
    monkeypatch.setenv("APP_DB", str(db_path))
    monkeypatch.setenv("GLM_API_KEY", "test-glm-key")
    bridge = ScriptedBridge()
    monkeypatch.setattr(askme, "SOCKET", bridge.path)
    monkeypatch.setattr(api, "throttle", Throttle())
    monkeypatch.setattr(api, "start_user_scoring", lambda *_a, **_k: True)
    conn = db.connect(db_path)
    uid = create_user(conn, "admin", "admin-password", admin=True, nickname="林工")
    conn.execute("INSERT INTO companies (id, name, short_name, created_at) VALUES (1, 'Acme AI', 'Acme', ?)", (db.now_iso(),))
    conn.commit()
    cfg = load_settings()
    yield conn, cfg, db_path, uid, bridge
    compaction.wait_compaction_threads(5.0)
    askme.wait_cleanup_threads(5.0)
    bridge.server.shutdown()
    conn.close()


def _seed_job(conn: sqlite3.Connection, job_id: int, title: str, description: str, *, company_id: int = 1) -> int:
    now = db.now_iso()
    conn.execute(
        """INSERT INTO jobs (id, dedupe_key, company_id, source, external_id, title, city, apply_url, description,
                             first_seen_at, last_seen_at, status, content_hash)
           VALUES (?, ?, ?, 'greenhouse', ?, ?, '新加坡', 'https://example.com/j', ?, ?, ?, 'open', ?)""",
        (job_id, f"dk-{job_id}", company_id, f"ext-{job_id}", title, description, now, now, f"h-{job_id}"),
    )
    conn.commit()
    return job_id


def _add_file(conn: sqlite3.Connection, uid: int, name: str, text: str) -> dict:
    return askme.save_file(conn, uid, name, "txt", len(text), text)


def _add_turns(conn: sqlite3.Connection, cid: int, n_turns: int, *, user_chars: int = 10, agent_chars: int = 10) -> list[int]:
    ids = []
    for i in range(n_turns):
        um = askme.add_message(conn, cid, "user", f"u{i}-" + "字" * user_chars)
        am = askme.add_message(conn, cid, "agent", f"a{i}-" + "答" * agent_chars)
        ids.extend([um["id"], am["id"]])
    return ids


def _login(client: TestClient) -> None:
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"}).status_code == 200


def _send_ndjson(client: TestClient, cid: int, text: str, file_ids=(), job_id=None) -> list[dict]:
    resp = client.post("/api/chat/send", json={"conversation_id": cid, "text": text, "file_ids": list(file_ids), "job_id": job_id})
    assert resp.status_code == 200, resp.text
    return [json.loads(line) for line in resp.text.splitlines() if line]


def test_8_1_1_interview_isolated_from_compaction_and_snapshot_off(env, monkeypatch):
    conn, cfg, _db_path, uid, bridge = env
    called_compact = []
    monkeypatch.setattr(compaction, "maybe_schedule_compaction", lambda *a, **k: called_compact.append("bg"))
    monkeypatch.setattr(compaction, "run_sync_compaction", lambda *a, **k: called_compact.append("sync"))

    client = TestClient(api.app)
    _login(client)
    start = client.post("/api/interview/start", json={}).json()
    cid = start["id"]
    # Inflate interview history well past hard threshold (50,000 chars)
    _add_turns(conn, cid, 12, user_chars=3000, agent_chars=3000)
    bridge.replies.append('收到。<<<结果 {"done": true, "fields": {}}>>>')
    events = _send_ndjson(client, cid, "继续访谈")
    assert events[-1]["type"] == "done"
    assert called_compact == []
    assert bridge.requests[-1]["snapshot_off"] is False
    assert conn.execute("SELECT 1 FROM conversation_compactions WHERE conversation_id = ?", (cid,)).fetchone() is None


def test_8_1_2_regular_precompaction_clipping_caps_and_desensitized_logs(env, monkeypatch, caplog):
    conn, cfg, _db_path, uid, _bridge = env
    assert compaction.calc_max_tokens(500) == 4096
    assert compaction.calc_max_tokens(1500) == 4096
    assert compaction.calc_max_tokens(4000) == 8192

    # group_turns excludes current_user_msg_id and handles lone user message
    cid = askme.new_conversation(conn, uid, "chat")
    u1 = askme.add_message(conn, cid, "user", "第一轮失败孤行")
    _add_turns(conn, cid, 8, user_chars=20, agent_chars=20)
    cur_u = askme.add_message(conn, cid, "user", "当轮消息")
    msgs = askme.messages(conn, cid)
    turns, _ks, kb = compaction.compute_boundaries(msgs, 4, current_user_msg_id=cur_u["id"])
    assert len(turns) == 9
    assert turns[0] == [u1]
    assert all(m["id"] != cur_u["id"] for t in turns for m in t)
    assert kb > 0

    # Clipping: attachment > 30k clipped first to [:30000], then head 12k + tail 2k (beyond 30k never visible)
    hidden_tail = "BEYOND_30K_SECRET"
    visible_tail = "VISIBLE_TAIL_29990"
    big_text = "A" * 29970 + visible_tail + "B" * 12 + hidden_tail
    clipped = compaction.clip_doc_text(big_text)
    assert len(clipped) <= 14000
    assert visible_tail in clipped
    assert hidden_tail not in clipped

    # Research[:4000] and description[:30000] separated so long research never squeezes out JD tail (Argus §5.3 #3)
    cid_job = askme.new_conversation(conn, uid, "chat")
    jd_tail = "JD_VISIBLE_TAIL_XYZ"
    long_jd = "J" * 29970 + jd_tail + "K" * 10 + "JD_BEYOND_30K"
    _seed_job(conn, 10, "Researcher", long_jd)
    monkeypatch.setattr(
        askme,
        "describe_job_parts",
        lambda _c, _u, _j: {"header": "job-10 · Acme · Researcher\n", "research": "R" * 12000, "description": long_jd},
    )
    f1 = _add_file(conn, uid, "f1.txt", "X" * 25000)
    f2 = _add_file(conn, uid, "f2.txt", "Y" * 25000)
    f3 = _add_file(conn, uid, "f3.txt", "Z" * 25000)
    m_doc = askme.add_message(conn, cid_job, "user", "看看这些", {"files": [{"id": f1["id"], "name": "f1.txt"}, {"id": f2["id"], "name": "f2.txt"}, {"id": f3["id"], "name": "f3.txt"}], "job_id": 10, "job_chars": 30000})
    askme.add_message(conn, cid_job, "agent", "好的")
    _add_turns(conn, cid_job, 5, user_chars=10, agent_chars=10)
    plan_job = compaction.plan_compaction(conn, uid, askme.messages(conn, cid_job), compaction.load_state(conn, cid_job), source_config.chat_compact_config(conn))
    assert plan_job is not None and plan_job["path"] == "regular"
    # Pre-mark f1 as already summarized to verify no double-counting in source_chars
    f1_key = compaction.file_doc_key(f1["id"], m_doc["id"])
    state_with_f1 = {**compaction.default_state(cid_job), "summarized_doc_keys": [f1_key]}
    llm_msgs, _applied, delta, input_chars = compaction._build_summary_messages(conn, uid, state_with_f1, plan_job, 1500)
    assert input_chars <= compaction.MAX_SUMMARY_INPUT_CHARS
    assert len(llm_msgs[1]["content"]) <= compaction.MAX_SUMMARY_INPUT_CHARS
    assert "R" * 4001 not in llm_msgs[1]["content"]
    assert "JD_BEYOND_30K" not in llm_msgs[1]["content"]
    assert jd_tail in llm_msgs[1]["content"]
    assert compaction.doc_placeholder("f1.txt") in llm_msgs[1]["content"]
    # Verify f1 is excluded from delta_chars
    plan_no_f1 = compaction.plan_compaction(conn, uid, askme.messages(conn, cid_job), state_with_f1, source_config.chat_compact_config(conn))
    assert f1_key not in plan_no_f1["doc_keys"]

    # Proposal status=None maps to "pending", valid oversized summary accepted with warning, schema mismatch fails cleanly
    cid_p = askme.new_conversation(conn, uid, "chat")
    _add_turns(conn, cid_p, 1, user_chars=5, agent_chars=5)
    askme.add_message(conn, cid_p, "agent", "建议修改", {"proposal": {"title": "改薪资", "effect": {}, "status": None}})
    _add_turns(conn, cid_p, 12, user_chars=5, agent_chars=5)
    fake_llm = FakeCompactLLM(lambda kw: (assert_in("状态：pending", kw["messages"][1]["content"]), {**VALID_SUMMARY, "notes": ["长" * 2000]})[1])
    monkeypatch.setattr(compaction, "_make_llm", lambda *_a: fake_llm)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        res = compaction._execute_compaction(cfg, uid, cid_p, mode_label=None, timeout=25.0)
    assert res == "ok"
    assert fake_llm.calls[-1]["max_tokens"] == 4096
    assert fake_llm.calls[-1]["purpose"] == "chat-compact"
    assert fake_llm.calls[-1]["attempts"] == 1
    assert fake_llm.closed is True
    assert any("chat-compact" in r.message and '"reason_code":"ok"' in r.message for r in caplog.records)

    # Error note whitelist (Argus §5.3 #4): never contains str(exc), content, resp.text, or user text
    cid_err = askme.new_conversation(conn, uid, "chat")
    _add_turns(conn, cid_err, 12, user_chars=10, agent_chars=10)
    secret_content = "SUPER_SECRET_USER_AND_SUMMARY_999"
    bad_llm = FakeCompactLLM(LLMFormatError(f"bad {secret_content}", secret_content))
    monkeypatch.setattr(compaction, "_make_llm", lambda *_a: bad_llm)
    res_err = compaction._execute_compaction(cfg, uid, cid_err, mode_label=None, timeout=25.0)
    assert res_err == "json_invalid"
    row_err = conn.execute("SELECT error_note FROM conversation_compactions WHERE conversation_id = ?", (cid_err,)).fetchone()
    assert row_err["error_note"] == "LLMFormatError:json_invalid"
    assert secret_content not in row_err["error_note"]

    # Missing glm_api_key skips cleanly
    no_key_cfg = type(cfg)(**{**cfg.__dict__, "glm_api_key": None})
    assert compaction._execute_compaction(no_key_cfg, uid, cid_err, mode_label=None, timeout=25.0) == "missing_key"


def assert_in(needle: str, haystack: str) -> None:
    assert needle in haystack


def test_8_1_3_early_large_docs_small_jd_retention_and_no_repeat_rotation(env, monkeypatch):
    conn, cfg, db_path, uid, bridge = env
    _seed_job(conn, 20, "SmallRole", "短JD内容_KEEP_ME")
    f_a = _add_file(conn, uid, "bigA.txt", "甲" * 12000)
    f_b = _add_file(conn, uid, "bigB.txt", "乙" * 12000)

    client = TestClient(api.app)
    _login(client)
    cid = client.post("/api/chat/conversations").json()["id"]

    # Nonexistent job_id writes NO job_id/job_chars to messages.extra
    _send_ndjson(client, cid, "查不存在的岗", job_id="job-99999")
    m0 = askme.messages(conn, cid)[0]
    assert "job_id" not in m0 and "job_chars" not in m0

    # New chat: turn 1 attaches 2 large files + small JD (total <= 4 turns)
    cid2 = client.post("/api/chat/conversations").json()["id"]
    _send_ndjson(client, cid2, "看下两份大附件和这个小岗位", file_ids=[f_a["id"], f_b["id"]], job_id="job-20")
    first_msg = askme.messages(conn, cid2)[0]
    assert isinstance(first_msg["job_id"], int) and not isinstance(first_msg["job_id"], bool)
    assert first_msg["job_id"] == 20 and first_msg["job_chars"] > 0
    assert "短JD内容_KEEP_ME" in bridge.requests[-1]["prompt"]

    # Verify volume estimation uses extra.job_chars without re-querying describe_job
    with monkeypatch.context() as mp:
        mp.setattr(askme, "describe_job", lambda *_a: (_ for _ in ()).throw(AssertionError("volume estimate must not call describe_job")))
        vol, _ = compaction.estimate_session_volume(conn, uid, askme.messages(conn, cid2), compaction.load_state(conn, cid2))
    assert vol >= 24000 + first_msg["job_chars"]

    fake_llm = FakeCompactLLM(dict(VALID_SUMMARY))
    monkeypatch.setattr(compaction, "_make_llm", lambda *_a: fake_llm)
    # Turn 2: only 1 turn aged out -> no large_doc compaction yet
    _send_ndjson(client, cid2, "第二轮")
    compaction.wait_compaction_threads(5.0)
    assert len(fake_llm.calls) == 0

    # Turn 3: 2 completed turns after turn 1 -> single batch large_doc call summarizes both large files
    _send_ndjson(client, cid2, "第三轮")
    compaction.wait_compaction_threads(5.0)
    assert len(fake_llm.calls) == 1
    st = compaction.load_state(conn, cid2)
    assert st["summarized_up_to_message_id"] == 0  # large_doc MUST NOT advance summarized_up_to_message_id
    assert st["summarized_doc_keys"] == sorted([
        compaction.file_doc_key(f_a["id"], first_msg["id"]),
        compaction.file_doc_key(f_b["id"], first_msg["id"]),
    ])

    # Turn 4: accelerated rotation replaces both large files with placeholders AND re-injects small JD!
    req_before = len(bridge.requests)
    _send_ndjson(client, cid2, "第四轮")
    askme.wait_cleanup_threads(5.0)
    rot_req = bridge.requests[req_before]
    assert rot_req["resume"] is False and rot_req["snapshot_off"] is True
    assert compaction.doc_placeholder("bigA.txt") in rot_req["prompt"]
    assert compaction.doc_placeholder("bigB.txt") in rot_req["prompt"]
    assert "短JD内容_KEEP_ME" in rot_req["prompt"]
    st4 = compaction.load_state(conn, cid2)
    assert st4["rotated_doc_keys"] == st["summarized_doc_keys"]

    # Turn 5: NO repeat rotation because both keys are already in rotated_doc_keys
    req_before5 = len(bridge.requests)
    _send_ndjson(client, cid2, "第五轮")
    assert bridge.requests[req_before5]["resume"] is True

    # Async large_doc read of deleted job skips cleanly without error
    cid3 = askme.new_conversation(conn, uid, "chat")
    askme.add_message(conn, cid3, "user", "看删除岗", {"job_id": 88888, "job_chars": 15000})
    askme.add_message(conn, cid3, "agent", "好")
    _add_turns(conn, cid3, 2)
    fake_llm3 = FakeCompactLLM()
    monkeypatch.setattr(compaction, "_make_llm", lambda *_a: fake_llm3)
    assert compaction._execute_compaction(cfg, uid, cid3, mode_label=None, timeout=25.0) == "noop"
    assert fake_llm3.calls == []


def test_8_1_4_dual_watermarks_keep_turns_increase_hard_fallback_and_live_proposals(env):
    conn, _cfg, _db_path, uid, _bridge = env
    cid = askme.new_conversation(conn, uid, "chat")
    # 10 completed turns; turn 1 has a proposal initially pending
    u1 = askme.add_message(conn, cid, "user", "m1" + "文" * 3500)
    a1 = askme.add_message(conn, cid, "agent", "r1" + "答" * 3500, {"proposal": {"title": "调薪资", "effect": {}, "status": None}})
    _add_turns(conn, cid, 9, user_chars=3500, agent_chars=3500)
    msgs = askme.messages(conn, cid)
    # Pre-compacted up to turn 6 (msg 12), rotated up to 0
    sum_up_to = msgs[11]["id"]
    stale_key = compaction.file_doc_key(999, msgs[1]["id"])
    future_key = compaction.file_doc_key(888, msgs[-1]["id"])
    conn.execute(
        """INSERT INTO conversation_compactions
           (conversation_id, summary_json, summarized_up_to_message_id, rotated_up_to_message_id,
            summarized_doc_keys, rotated_doc_keys, updated_at)
           VALUES (?, ?, ?, 0, ?, ?, ?)""",
        (cid, json.dumps(VALID_SUMMARY, ensure_ascii=False), sum_up_to, json.dumps([stale_key]), json.dumps([stale_key, future_key]), compaction.utc_iso()),
    )
    conn.commit()
    state = compaction.load_state(conn, cid)

    # Admin raises keepTurns 4 -> 8 (keep_boundary_id = msg 4 < sum_up_to = 12): regular switch defers, hard fallback advances once
    cfg8 = {**source_config.chat_compact_config(conn), "chatCompactKeepTurns": 8}
    rot8 = compaction.evaluate_rotation(conn, uid, msgs, state, cfg8)
    assert rot8 is not None and rot8["mode"] == "hard_fallback"
    assert rot8["new_rotated_up_to"] == msgs[3]["id"]
    # Below hard threshold, raising keepTurns 4 -> 8 defers cleanly (no oscillation!)
    cfg8_high_hard = {**cfg8, "chatCompactHardChars": 200000}
    assert compaction.evaluate_rotation(conn, uid, msgs, state, cfg8_high_hard) is None
    # Raising keepTurns 4 -> 10 gives keep_boundary_id = 0 -> no rotation
    cfg10 = {**cfg8, "chatCompactKeepTurns": 10}
    assert compaction.evaluate_rotation(conn, uid, msgs, state, cfg10) is None

    # Old rotated_doc_keys <= new_rotated_up_to cleared while keys > new_rotated_up_to kept
    next_keys = compaction.compute_next_rotated_doc_keys([stale_key, future_key], msgs[3]["id"], [])
    assert next_keys == [future_key]

    # Live proposal status updated to 'applied' shows up in rotated prompt
    conn.execute(
        "UPDATE messages SET extra = ? WHERE id = ?",
        (json.dumps({"proposal": {"title": "调薪资", "effect": {}, "status": "applied"}}, ensure_ascii=False), a1["id"]),
    )
    conn.commit()
    prompt, _ = compaction.build_rotated_prompt(conn, uid, cid, askme.messages(conn, cid), None, "新问题", state, msgs[3]["id"])
    assert "调薪资（状态：applied）" in prompt
    assert u1["id"] <= msgs[3]["id"]


def test_8_1_5_lease_cas_r2_i4_cooldown_shared_signature_and_lifespan_recovery(env):
    conn, _cfg, db_path, uid, _bridge = env
    cid = askme.new_conversation(conn, uid, "chat")
    sig_bg = compaction.make_failed_signature("large_doc", 99, ["job:2:5", "file:1:3"])
    sig_sync = compaction.make_failed_signature("large_doc", 0, ["file:1:3", "job:2:5"])
    assert sig_bg == sig_sync and sig_bg.startswith("large_doc:0:")

    # Concurrent BEGIN IMMEDIATE lease acquire: only 1 wins
    w1, w2 = db.connect(db_path), db.connect(db_path)
    try:
        now = compaction.utc_now()
        t1 = compaction._acquire_lease(w1, cid, "regular:10:abc", now)
        t2 = compaction._acquire_lease(w2, cid, "regular:10:abc", now)
        assert (t1 is not None) != (t2 is not None)
        winner = t1 or t2

        # Stale lease_token rejected after takeover
        future_now = now + timedelta(seconds=compaction.LEASE_SECONDS + 5)
        t3 = compaction._acquire_lease(w2, cid, "regular:10:abc", future_now)
        assert t3 is not None and t3 != winner
        assert compaction._write_success(
            w1, cid, winner, {"path": "regular", "target_msg_id": 10}, json.dumps(VALID_SUMMARY), [], 100, "glm-5.3-flash"
        ) is False

        # Failure records 60s cooldown + signature; same signature blocked, changed target allowed
        assert compaction._write_failure(w2, cid, t3, "regular:10:abc", "LLMError:api_error", future_now) is True
        assert compaction._acquire_lease(w1, cid, "regular:10:abc", future_now + timedelta(seconds=10)) is None
        t4 = compaction._acquire_lease(w1, cid, "regular:12:def", future_now + timedelta(seconds=10))
        assert t4 is not None

        # R2-I4: _release_lease rolls back an already-open transaction before BEGIN IMMEDIATE
        w1.execute("BEGIN")
        assert w1.in_transaction
        compaction._release_lease(w1, cid, t4)
        assert not w1.in_transaction
        assert compaction.load_state(conn, cid)["status"] == "idle"

        # Soft-deleted conversation race prevents lease insert
        del_cid = askme.new_conversation(conn, uid, "chat")
        conn.execute("UPDATE conversations SET deleted_at = ? WHERE id = ?", (db.now_iso(), del_cid))
        conn.commit()
        assert compaction._acquire_lease(w1, del_cid, "regular:4:000", future_now) is None
        assert conn.execute("SELECT 1 FROM conversation_compactions WHERE conversation_id = ?", (del_cid,)).fetchone() is None

        # Startup reset_running_leases resets running -> idle while KEEPING cooldown_until & failed_signature
        cool_until = compaction.utc_iso(compaction.utc_now() + timedelta(seconds=60))
        conn.execute(
            """UPDATE conversation_compactions
               SET status = 'running', lease_token = 'tok', lease_until = ?, cooldown_until = ?, failed_signature = 'regular:12:def'
               WHERE conversation_id = ?""",
            (cool_until, cool_until, cid),
        )
        conn.commit()
        assert compaction.reset_running_leases(db_path) == 1
        after = compaction.load_state(conn, cid)
        assert after["status"] == "idle" and after["lease_token"] is None and after["lease_until"] is None
        assert after["cooldown_until"] == cool_until and after["failed_signature"] == "regular:12:def"
    finally:
        w1.close()
        w2.close()


def test_8_1_6_silent_rotation_atomic_swap_r2_i1_and_async_old_cleanup(env, monkeypatch):
    conn, _cfg, db_path, uid, bridge = env
    cid = askme.new_conversation(conn, uid, "chat")
    conn.execute("UPDATE conversations SET session_id = 'old-sid-1' WHERE id = ?", (cid,))
    _add_turns(conn, cid, 12, user_chars=2000, agent_chars=2000)
    msgs = askme.messages(conn, cid)
    sum_up_to = msgs[15]["id"]
    conn.execute(
        """INSERT INTO conversation_compactions
           (conversation_id, summary_json, summarized_up_to_message_id, rotated_up_to_message_id, updated_at)
           VALUES (?, ?, ?, 0, ?)""",
        (cid, json.dumps(VALID_SUMMARY, ensure_ascii=False), sum_up_to, compaction.utc_iso()),
    )
    conn.commit()

    # 1. Rotation failure keeps old_sid, watermarks, and summary intact
    client = TestClient(api.app)
    _login(client)
    bridge.replies.append("ERROR:bridge down")
    ev_fail = _send_ndjson(client, cid, "触发切换但桥接失败")
    assert all(e["type"] != "status" for e in ev_fail)
    assert any(e["type"] == "error" for e in ev_fail)
    assert conn.execute("SELECT session_id FROM conversations WHERE id = ?", (cid,)).fetchone()["session_id"] == "old-sid-1"
    assert compaction.load_state(conn, cid)["rotated_up_to_message_id"] == 0

    # 2. Successful silent rotation emits no status, swaps atomically, records & asynchronously cleans old_sid
    ev_ok = _send_ndjson(client, cid, "再次触发切换")
    assert all(e["type"] != "status" for e in ev_ok)
    askme.wait_cleanup_threads(5.0)
    new_sid = conn.execute("SELECT session_id FROM conversations WHERE id = ?", (cid,)).fetchone()["session_id"]
    assert new_sid != "old-sid-1"
    assert compaction.load_state(conn, cid)["rotated_up_to_message_id"] == sum_up_to
    assert "old-sid-1" in bridge.forgotten
    assert conn.execute("SELECT deleted_at FROM conversation_old_sessions WHERE session_id = 'old-sid-1'").fetchone()["deleted_at"] is not None

    # 3. Concurrent soft-delete race (rowcount == 0): rollback + R2-I1 register-before-delete + IntegrityError log
    cid2 = askme.new_conversation(conn, uid, "chat")
    conn.execute("UPDATE conversations SET session_id = 'old-sid-2' WHERE id = ?", (cid2,))
    _add_turns(conn, cid2, 6, user_chars=10, agent_chars=10)
    conn.execute(
        """INSERT INTO conversation_compactions
           (conversation_id, summary_json, summarized_up_to_message_id, rotated_up_to_message_id, updated_at)
           VALUES (?, ?, ?, 0, ?)""",
        (cid2, json.dumps(VALID_SUMMARY, ensure_ascii=False), askme.messages(conn, cid2)[3]["id"], compaction.utc_iso()),
    )
    conn.commit()
    order: list[str] = []

    def spy_delete(sids):
        chk = sqlite3.connect(db_path)
        try:
            row = chk.execute("SELECT deleted_at FROM conversation_old_sessions WHERE session_id = ?", (sids[0],)).fetchone()
            assert row is not None and row[0] is None
        finally:
            chk.close()
        order.append(sids[0])

    monkeypatch.setattr(askme, "delete_records", spy_delete)
    swapped = askme._commit_session_rotation(
        conn, db_path, cid2, uid, "different-old-sid", "orphan-new-sid", 4, [], [], record_old=True
    )
    assert swapped is False
    askme.wait_cleanup_threads(5.0)
    assert order == ["orphan-new-sid"]
    assert conn.execute("SELECT session_id FROM conversations WHERE id = ?", (cid2,)).fetchone()["session_id"] == "old-sid-2"
    assert conn.execute("SELECT deleted_at FROM conversation_old_sessions WHERE session_id = 'orphan-new-sid'").fetchone()["deleted_at"] is not None

    # 4. Slow delete_records in schedule_old_session_cleanup must return immediately without blocking (S6 #3)
    cid3 = askme.new_conversation(conn, uid, "chat")
    slow_sid = "slow-old-sid"
    conn.execute(
        "INSERT INTO conversation_old_sessions (session_id, conversation_id, user_id, created_at, deleted_at) VALUES (?, ?, ?, ?, NULL)",
        (slow_sid, cid3, uid, db.now_iso()),
    )
    conn.commit()
    monkeypatch.setattr(askme, "delete_records", lambda _sids: time.sleep(0.4))
    t0 = time.monotonic()
    askme.schedule_old_session_cleanup(db_path, slow_sid)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.15
    assert askme.wait_cleanup_threads(5.0)
    assert conn.execute("SELECT deleted_at FROM conversation_old_sessions WHERE session_id = ?", (slow_sid,)).fetchone()["deleted_at"] is not None


def test_8_1_7_hard_threshold_sync_compaction_guards_and_wait_loop(env, monkeypatch):
    conn, cfg, _db_path, uid, bridge = env
    client = TestClient(api.app)
    _login(client)

    # 1. Turn 1 with 3 x 30,000-char files (90,000 chars), default keepTurns=4 -> insufficient candidate -> skip sync compaction
    f1 = _add_file(conn, uid, "a.txt", "a" * 30000)
    f2 = _add_file(conn, uid, "b.txt", "b" * 30000)
    f3 = _add_file(conn, uid, "c.txt", "c" * 30000)
    cid = client.post("/api/chat/conversations").json()["id"]
    sync_calls = []
    monkeypatch.setattr(compaction, "run_sync_compaction", lambda *a, **k: sync_calls.append(1) or "ok")
    _send_ndjson(client, cid, "三份大文件", file_ids=[f1["id"], f2["id"], f3["id"]])
    assert sync_calls == []

    # 2. Active running lease triggers non-blocking asyncio.sleep(0.25) wait without duplicate LLM call
    cid2 = askme.new_conversation(conn, uid, "chat")
    _add_turns(conn, cid2, 9, user_chars=3500, agent_chars=3500)
    lease_until = compaction.utc_iso(compaction.utc_now() + timedelta(seconds=30))
    conn.execute(
        """INSERT INTO conversation_compactions (conversation_id, status, lease_token, lease_until, updated_at)
           VALUES (?, 'running', 't1', ?, ?)""",
        (cid2, lease_until, compaction.utc_iso()),
    )
    conn.commit()
    sleeps = []
    real_sleep = asyncio.sleep

    async def fast_sleep(dt):
        sleeps.append(dt)
        conn.execute("UPDATE conversation_compactions SET status = 'idle', lease_token = NULL, lease_until = NULL WHERE conversation_id = ?", (cid2,))
        conn.commit()
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    _send_ndjson(client, cid2, "等待在途预压")
    assert 0.25 in sleeps
    assert sync_calls == []

    # 3. Sync timeout/failure does not block reply and preserves old_sid
    monkeypatch.setattr(asyncio, "sleep", real_sleep)
    conn.execute("UPDATE conversations SET session_id = 'keep-me-sid' WHERE id = ?", (cid2,))
    conn.commit()
    bridge.sessions.add("keep-me-sid")
    monkeypatch.setattr(compaction, "run_sync_compaction", lambda *a, **k: (_ for _ in ()).throw(httpx.ReadTimeout("timeout")))
    ev = _send_ndjson(client, cid2, "硬阈值超时降级")
    assert ev[-1]["type"] == "done"
    assert conn.execute("SELECT session_id FROM conversations WHERE id = ?", (cid2,)).fetchone()["session_id"] == "keep-me-sid"


def test_8_1_8_session_gone_summary_rebuild_and_said_before_job_id(env, caplog):
    conn, _cfg, _db_path, uid, bridge = env
    _seed_job(conn, 30, "Infra", "JD_INFRA_REBUILD_TOKEN")

    # 1. chat WITH summary: rebuilds from summary, sets new_rotated_up_to = summarized_up_to_message_id, does not forget old missing sid
    cid = askme.new_conversation(conn, uid, "chat")
    conn.execute("UPDATE conversations SET session_id = 'missing-old-sid' WHERE id = ?", (cid,))
    _add_turns(conn, cid, 6, user_chars=20, agent_chars=20)
    msgs = askme.messages(conn, cid)
    sum_up_to = msgs[7]["id"]
    conn.execute(
        """INSERT INTO conversation_compactions
           (conversation_id, summary_json, summarized_up_to_message_id, rotated_up_to_message_id, updated_at)
           VALUES (?, ?, ?, 0, ?)""",
        (cid, json.dumps(VALID_SUMMARY, ensure_ascii=False), sum_up_to, compaction.utc_iso()),
    )
    conn.commit()
    cur_u = askme.add_message(conn, cid, "user", "继续聊")
    caplog.clear()

    async def _noop(_t):
        pass

    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        reply = asyncio.run(askme.ask(conn, cid, "sys", "继续聊", _noop, snapshot_off=True, current_user_msg_id=cur_u["id"]))
    assert reply
    assert compaction.load_state(conn, cid)["rotated_up_to_message_id"] == sum_up_to
    assert "优先关注新加坡后训练岗位" in bridge.requests[-1]["prompt"]
    assert "missing-old-sid" not in bridge.forgotten
    assert any("askme session_gone" in r.message and '"rebuild_mode":"summary"' in r.message for r in caplog.records)

    # 2. chat WITHOUT summary: said_before includes extra.job_id (strict int, ignoring bool)
    cid2 = askme.new_conversation(conn, uid, "chat")
    askme.add_message(conn, cid2, "user", "分析这个岗", {"job_id": 30, "job_chars": 22})
    askme.add_message(conn, cid2, "agent", "好的")
    askme.add_message(conn, cid2, "user", "再问个 bool 脏值", {"job_id": True})
    askme.add_message(conn, cid2, "agent", "嗯")
    askme.add_message(conn, cid2, "user", "当前问题")
    told = askme.said_before(conn, cid2)
    assert "JD_INFRA_REBUILD_TOKEN" in told
    assert "job-30" in told


def test_8_1_11_chat_system_prefix_reorder_and_dedup_jsonl_usage(env):
    conn, _cfg, _db_path, uid, _bridge = env
    user = {"id": uid, "username": "admin", "nickname": "独一无二昵称ZXQ"}
    sys_prompt = askme.chat_system(conn, user, query="你好")
    idx_guide = sys_prompt.index("## 你能做的")
    idx_about = sys_prompt.index("## 关于 独一无二昵称ZXQ")
    idx_prefs = sys_prompt.index("## 当前的求职偏好")
    idx_hides = sys_prompt.index("## 隐藏记录")
    idx_jobs = sys_prompt.index("## 看板上分数最高的岗位")
    assert sys_prompt.index("## 回答的结构") < idx_guide < idx_about < idx_prefs < idx_hides < idx_jobs
    assert "独一无二昵称ZXQ" not in sys_prompt[:idx_about]
    assert "对方正在问的岗位" not in sys_prompt
    assert "只根据本提示词中提供的信息和您确定知道的常识" in sys_prompt
    assert "只根据上面的信息和你确定知道的常识" not in sys_prompt

    # dedup_jsonl_usage deduplicates duplicate message.id entries per session
    records = [
        {"type": "assistant", "sessionId": "s1", "message": {"id": "m1", "usage": {"input_tokens": 100, "cache_read_input_tokens": 20, "cache_creation_input_tokens": 0, "output_tokens": 30}}},
        {"type": "assistant", "sessionId": "s1", "message": {"id": "m1", "usage": {"input_tokens": 100, "cache_read_input_tokens": 20, "cache_creation_input_tokens": 0, "output_tokens": 30}}},
        {"type": "assistant", "sessionId": "s2", "message": {"id": "m1", "usage": {"input_tokens": 50, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 10, "output_tokens": 5}}},
        {"type": "user", "sessionId": "s1", "message": {"id": "u1", "usage": {"input_tokens": 999}}},
    ]
    assert compaction.dedup_jsonl_usage(records) == {
        "input_tokens": 150,
        "cache_read_input_tokens": 20,
        "cache_creation_input_tokens": 10,
        "output_tokens": 35,
    }


def test_r2_i1_stale_plan_dedup_and_lease_release_on_write_false(env, monkeypatch):
    conn, cfg, db_path, uid, _bridge = env

    # 1. large_doc concurrent dedup: after acquiring lease, doc is already in summarized_doc_keys -> noop, no LLM, no double count, lease idle
    cid_ld = askme.new_conversation(conn, uid, "chat")
    big = _add_file(conn, uid, "dup.txt", "D" * 12000)
    m_doc = askme.add_message(conn, cid_ld, "user", "看大文件", {"files": [{"id": big["id"], "name": "dup.txt"}]})
    askme.add_message(conn, cid_ld, "agent", "好")
    _add_turns(conn, cid_ld, 2)
    doc_key = compaction.file_doc_key(big["id"], m_doc["id"])
    orig_acquire = compaction._acquire_lease
    llm_ld = FakeCompactLLM()
    monkeypatch.setattr(compaction, "_make_llm", lambda *_a: llm_ld)

    def acquire_after_other_summarized(wconn, cid, sig, now_dt):
        tok = orig_acquire(wconn, cid, sig, now_dt)
        other = db.connect(db_path)
        try:
            other.execute(
                "UPDATE conversation_compactions SET summarized_doc_keys = ?, source_chars = 12000 WHERE conversation_id = ?",
                (json.dumps([doc_key]), cid),
            )
            other.commit()
        finally:
            other.close()
        return tok

    monkeypatch.setattr(compaction, "_acquire_lease", acquire_after_other_summarized)
    assert compaction._execute_compaction(cfg, uid, cid_ld, mode_label=None, timeout=25.0) == "noop"
    assert llm_ld.calls == []
    st_ld = compaction.load_state(conn, cid_ld)
    assert st_ld["status"] == "idle" and st_ld["lease_token"] is None and st_ld["source_chars"] == 12000

    # 2. regular stale plan: watermark advances before lease acquired -> noop, no LLM, lease released idle
    cid_reg = askme.new_conversation(conn, uid, "chat")
    _add_turns(conn, cid_reg, 12, user_chars=20, agent_chars=20)
    llm_reg = FakeCompactLLM()
    monkeypatch.setattr(compaction, "_make_llm", lambda *_a: llm_reg)
    reg_acquire_hits: list[int] = []

    def acquire_after_watermark_moved(wconn, cid, sig, now_dt):
        reg_acquire_hits.append(cid)
        tok = orig_acquire(wconn, cid, sig, now_dt)
        other = db.connect(db_path)
        try:
            other.execute(
                "UPDATE conversation_compactions SET summarized_up_to_message_id = 999999 WHERE conversation_id = ?",
                (cid,),
            )
            other.commit()
        finally:
            other.close()
        return tok

    monkeypatch.setattr(compaction, "_acquire_lease", acquire_after_watermark_moved)
    assert compaction._execute_compaction(cfg, uid, cid_reg, mode_label=None, timeout=25.0) == "noop"
    assert reg_acquire_hits == [cid_reg]
    assert llm_reg.calls == []
    st_reg = compaction.load_state(conn, cid_reg)
    assert st_reg["status"] == "idle" and st_reg["lease_token"] is None

    # 3. _write_success returns False while OUR lease_token is still active -> finally releases OUR lease immediately (no 60s zombie)
    monkeypatch.setattr(compaction, "_acquire_lease", orig_acquire)
    cid_ws = askme.new_conversation(conn, uid, "chat")
    _add_turns(conn, cid_ws, 12, user_chars=20, agent_chars=20)

    def advance_watermark_keep_token(_kw):
        other = db.connect(db_path)
        try:
            other.execute(
                "UPDATE conversation_compactions SET summarized_up_to_message_id = 999999 WHERE conversation_id = ?",
                (cid_ws,),
            )
            other.commit()
        finally:
            other.close()
        return dict(VALID_SUMMARY)

    monkeypatch.setattr(compaction, "_make_llm", lambda *_a: FakeCompactLLM(advance_watermark_keep_token))
    assert compaction._execute_compaction(cfg, uid, cid_ws, mode_label=None, timeout=25.0) == "stale_lease"
    st_ws = compaction.load_state(conn, cid_ws)
    assert st_ws["status"] == "idle" and st_ws["lease_token"] is None and st_ws["lease_until"] is None

    # 4. _write_success returns False after ANOTHER worker took over -> NEVER clears the other worker's lease
    cid_take = askme.new_conversation(conn, uid, "chat")
    _add_turns(conn, cid_take, 12, user_chars=20, agent_chars=20)

    def takeover_other_token(_kw):
        other = db.connect(db_path)
        try:
            other.execute(
                "UPDATE conversation_compactions SET status = 'running', lease_token = 'other-worker-tok' WHERE conversation_id = ?",
                (cid_take,),
            )
            other.commit()
        finally:
            other.close()
        return dict(VALID_SUMMARY)

    monkeypatch.setattr(compaction, "_make_llm", lambda *_a: FakeCompactLLM(takeover_other_token))
    assert compaction._execute_compaction(cfg, uid, cid_take, mode_label=None, timeout=25.0) == "stale_lease"
    st_take = compaction.load_state(conn, cid_take)
    assert st_take["status"] == "running" and st_take["lease_token"] == "other-worker-tok"

    # 5. _write_failure returns False after takeover -> NEVER clears the other worker's lease
    cid_wf = askme.new_conversation(conn, uid, "chat")
    _add_turns(conn, cid_wf, 12, user_chars=20, agent_chars=20)

    def fail_after_takeover(_kw):
        other = db.connect(db_path)
        try:
            other.execute(
                "UPDATE conversation_compactions SET status = 'running', lease_token = 'other-fail-tok' WHERE conversation_id = ?",
                (cid_wf,),
            )
            other.commit()
        finally:
            other.close()
        raise LLMError("boom")

    monkeypatch.setattr(compaction, "_make_llm", lambda *_a: FakeCompactLLM(fail_after_takeover))
    assert compaction._execute_compaction(cfg, uid, cid_wf, mode_label=None, timeout=25.0) == "api_error"
    st_wf = compaction.load_state(conn, cid_wf)
    assert st_wf["status"] == "running" and st_wf["lease_token"] == "other-fail-tok"


def test_r2_i2_begin_immediate_restores_isolation_level_on_lock_error(tmp_path):
    db_path = tmp_path / "lock.db"
    c1 = db.connect(db_path)
    c2 = sqlite3.connect(db_path, timeout=0)
    try:
        orig_level = c2.isolation_level
        c1.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            compaction._begin_immediate(c2)
        assert c2.isolation_level == orig_level
    finally:
        if c1.in_transaction:
            c1.execute("ROLLBACK")
        c1.close()
        c2.close()


def test_r2_i3_chat_snapshot_off_single_flag_and_session_gone_disabled(env, monkeypatch, caplog):
    conn, cfg, db_path, uid, bridge = env
    cid = askme.new_conversation(conn, uid, "chat")
    conn.execute("UPDATE conversations SET session_id = 'gone-disabled-sid' WHERE id = ?", (cid,))
    _add_turns(conn, cid, 6, user_chars=20, agent_chars=20)
    msgs = askme.messages(conn, cid)
    sum_up_to = msgs[7]["id"]
    conn.execute(
        """INSERT INTO conversation_compactions
           (conversation_id, summary_json, summarized_up_to_message_id, rotated_up_to_message_id, updated_at)
           VALUES (?, ?, ?, 0, ?)""",
        (cid, json.dumps(VALID_SUMMARY, ensure_ascii=False), sum_up_to, compaction.utc_iso()),
    )
    conn.commit()
    cur_u = askme.add_message(conn, cid, "user", "停用后的续聊")

    # 1. Level-1 rollback (chatCompactEnabled=False): SessionGone falls back to said_before and omits old summary
    source_config.save_platform_config(conn, cfg, {"chatCompactEnabled": False})

    async def _noop(_t):
        pass

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        reply = asyncio.run(askme.ask(conn, cid, "sys", "停用后的续聊", _noop, snapshot_off=True, current_user_msg_id=cur_u["id"]))
    assert reply
    assert "优先关注新加坡后训练岗位" not in bridge.requests[-1]["prompt"]
    assert "这个对话之前聊过下面这些" in bridge.requests[-1]["prompt"]
    assert any("askme session_gone" in r.message and '"rebuild_mode":"said_before"' in r.message for r in caplog.records)

    # 2. Level-2 rollback (askme.CHAT_SNAPSHOT_OFF=False): regular chat, rotate_and_ask, and SessionGone summary rebuild all pass snapshot_off=False
    source_config.save_platform_config(conn, cfg, {"chatCompactEnabled": True})
    monkeypatch.setattr(askme, "CHAT_SNAPSHOT_OFF", False)
    client = TestClient(api.app)
    _login(client)
    # 2a. Regular chat turn via api.py
    cid_reg = askme.new_conversation(conn, uid, "chat")
    _send_ndjson(client, cid_reg, "常规消息")
    assert bridge.requests[-1]["snapshot_off"] is False
    # 2b. rotate_and_ask direct call with module default (CHAT_SNAPSHOT_OFF=False)
    cid_rot = askme.new_conversation(conn, uid, "chat")
    conn.execute("UPDATE conversations SET session_id = 'old-rot-sid' WHERE id = ?", (cid_rot,))
    _add_turns(conn, cid_rot, 6, user_chars=20, agent_chars=20)
    r_msgs = askme.messages(conn, cid_rot)
    conn.execute(
        """INSERT INTO conversation_compactions
           (conversation_id, summary_json, summarized_up_to_message_id, rotated_up_to_message_id, updated_at)
           VALUES (?, ?, ?, 0, ?)""",
        (cid_rot, json.dumps(VALID_SUMMARY, ensure_ascii=False), r_msgs[3]["id"], compaction.utc_iso()),
    )
    conn.commit()
    st_rot = compaction.load_state(conn, cid_rot)
    asyncio.run(
        askme.rotate_and_ask(
            conn, db_path, cid_rot, uid, "sys", None, "轮换测试",
            {"state": st_rot, "new_rotated_up_to": r_msgs[3]["id"]},
            _noop,
            snapshot_off=askme.CHAT_SNAPSHOT_OFF,
        )
    )
    askme.wait_cleanup_threads(5.0)
    assert bridge.requests[-1]["snapshot_off"] is False
    # 2c. SessionGone summary rebuild forwards snapshot_off=False
    conn.execute("UPDATE conversations SET session_id = 'missing-summary-sid' WHERE id = ?", (cid_rot,))
    conn.commit()
    asyncio.run(askme.ask(conn, cid_rot, "sys", "续聊", _noop, snapshot_off=False))
    assert bridge.requests[-1]["snapshot_off"] is False
    assert "优先关注新加坡后训练岗位" in bridge.requests[-1]["prompt"]


def test_r2_s3_and_s7_budget_exhausted_doc_not_recorded_and_empty_status_pending(env, monkeypatch):
    conn, _cfg, _db_path, uid, _bridge = env
    cid = askme.new_conversation(conn, uid, "chat")
    f1 = _add_file(conn, uid, "big.txt", "X" * 15000)
    m1 = askme.add_message(conn, cid, "user", "发来大文件", {"files": [{"id": f1["id"], "name": "big.txt"}]})
    m2 = askme.add_message(conn, cid, "agent", "建议", {"proposal": {"title": "空状态卡", "effect": {}, "status": ""}})
    _add_turns(conn, cid, 4, user_chars=10, agent_chars=10)
    msgs = askme.messages(conn, cid)
    # S7: empty string proposal status maps to "pending" in live lines and summary prompt
    lines = compaction._live_proposal_lines(conn, cid, m2["id"])
    assert lines == ["- 空状态卡（状态：pending）"]

    # S3: force remaining_for_docs == 0 via huge prev_summary -> big.txt NOT added to applied_doc_keys or applied_delta
    huge_prev = json.dumps({**VALID_SUMMARY, "notes": ["摘" * compaction.MAX_SUMMARY_INPUT_CHARS]}, ensure_ascii=False)
    state_huge = {**compaction.default_state(cid), "summary_json": huge_prev}
    plan = {
        "path": "large_doc",
        "target_msg_id": 0,
        "messages": [],
        "docs": [{"kind": "file", "id": f1["id"], "msg_id": m1["id"], "key": compaction.file_doc_key(f1["id"], m1["id"]), "label": "big.txt", "visible_chars": 15000}],
    }
    _llm_msgs, applied_keys, applied_delta, input_chars = compaction._build_summary_messages(conn, uid, state_huge, plan, 1500)
    assert input_chars <= compaction.MAX_SUMMARY_INPUT_CHARS
    assert applied_keys == []
    assert applied_delta == 0
    assert msgs[0]["id"] == m1["id"]

    # S7 in regular _build_summary_messages
    reg_plan = {"path": "regular", "target_msg_id": m2["id"], "messages": [m1, m2], "docs": []}
    reg_msgs, _, _, _ = compaction._build_summary_messages(conn, uid, compaction.default_state(cid), reg_plan, 1500)
    assert "（改动卡：空状态卡，状态：pending）" in reg_msgs[1]["content"]


def test_soft_turns_unsummarized_count_and_min_advance_guard(env):
    conn, _cfg, _db_path, uid, _bridge = env
    base_cfg = source_config.chat_compact_config(conn)

    # 1. Default keepTurns=4 with short messages: turn 7 no, turn 8 compacts 1-4, turns 9-11 no, turn 12 compacts 5-8, turn 16 compacts 9-12.
    cid4 = askme.new_conversation(conn, uid, "chat")
    state4 = compaction.default_state(cid4)
    ids4: list[int] = []
    for turn in range(1, 17):
        ids4.extend(_add_turns(conn, cid4, 1, user_chars=10, agent_chars=10))
        msgs4 = askme.messages(conn, cid4)
        plan = compaction.plan_compaction(conn, uid, msgs4, state4, {**base_cfg, "chatCompactKeepTurns": 4})
        if turn == 8:
            assert plan is not None and plan["path"] == "regular"
            assert plan["target_msg_id"] == ids4[4 * 2 - 1]
            state4 = {**state4, "summarized_up_to_message_id": plan["target_msg_id"]}
        elif turn == 12:
            assert plan is not None and plan["path"] == "regular"
            assert plan["target_msg_id"] == ids4[8 * 2 - 1]
            state4 = {**state4, "summarized_up_to_message_id": plan["target_msg_id"]}
        elif turn == 16:
            assert plan is not None and plan["path"] == "regular"
            assert plan["target_msg_id"] == ids4[12 * 2 - 1]
        else:
            assert plan is None, f"keepTurns=4 unexpectedly triggered at turn {turn}"

    # 2. keepTurns=2 and keepTurns=3 both first trigger at turn 8 (compacting 1-6 and 1-5).
    for keep_turns, expected_target_turn in ((2, 6), (3, 5)):
        cid_k = askme.new_conversation(conn, uid, "chat")
        ids_k = _add_turns(conn, cid_k, 7, user_chars=10, agent_chars=10)
        assert compaction.plan_compaction(
            conn, uid, askme.messages(conn, cid_k), compaction.default_state(cid_k),
            {**base_cfg, "chatCompactKeepTurns": keep_turns},
        ) is None
        ids_k.extend(_add_turns(conn, cid_k, 1, user_chars=10, agent_chars=10))
        plan_k = compaction.plan_compaction(
            conn, uid, askme.messages(conn, cid_k), compaction.default_state(cid_k),
            {**base_cfg, "chatCompactKeepTurns": keep_turns},
        )
        assert plan_k is not None and plan_k["path"] == "regular"
        assert plan_k["target_msg_id"] == ids_k[expected_target_turn * 2 - 1]

    # 3. Higher keepTurns (7, 8, 10) defer until at least 4 turns can roll out (no 1-3 turn thrashing).
    for keep_turns, trigger_turn in ((7, 11), (8, 12), (10, 14)):
        cid_hi = askme.new_conversation(conn, uid, "chat")
        ids_hi: list[int] = []
        for turn in range(1, trigger_turn + 1):
            ids_hi.extend(_add_turns(conn, cid_hi, 1, user_chars=10, agent_chars=10))
            plan_hi = compaction.plan_compaction(
                conn, uid, askme.messages(conn, cid_hi), compaction.default_state(cid_hi),
                {**base_cfg, "chatCompactKeepTurns": keep_turns},
            )
            if turn < trigger_turn:
                assert plan_hi is None, f"keepTurns={keep_turns} unexpectedly triggered at turn {turn}"
            else:
                assert plan_hi is not None and plan_hi["path"] == "regular"
                assert plan_hi["target_msg_id"] == ids_hi[4 * 2 - 1]

    # 4. Character threshold (chatCompactSoftChars) still triggers even with only 1 candidate turn.
    cid_chars = askme.new_conversation(conn, uid, "chat")
    big_ids = _add_turns(conn, cid_chars, 1, user_chars=19000, agent_chars=10)
    _add_turns(conn, cid_chars, 8, user_chars=10, agent_chars=10)
    plan_chars = compaction.plan_compaction(
        conn, uid, askme.messages(conn, cid_chars), compaction.default_state(cid_chars),
        {**base_cfg, "chatCompactKeepTurns": 8},
    )
    assert plan_chars is not None and plan_chars["path"] == "regular"
    assert plan_chars["target_msg_id"] == big_ids[1]

    # 5. for_hard_threshold keeps its existing 4-turn / half-softChars behavior.
    cid_hard = askme.new_conversation(conn, uid, "chat")
    hard_ids = _add_turns(conn, cid_hard, 6, user_chars=10, agent_chars=10)
    plan_hard = compaction.plan_compaction(
        conn, uid, askme.messages(conn, cid_hard), compaction.default_state(cid_hard),
        {**base_cfg, "chatCompactKeepTurns": 2},
        for_hard_threshold=True,
    )
    assert plan_hard is not None and plan_hard["path"] == "regular"
    assert plan_hard["target_msg_id"] == hard_ids[4 * 2 - 1]

