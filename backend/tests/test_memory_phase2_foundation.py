"""Batch 1 tests for Phase 2 memory foundation: schema, privacy cleanup, clear watermark, leases, conflicts, flash model."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from app import agent, askme, db, memory, soft_memory, taste
from app.auth import create_user, delete_account
from app.collectors import Posting
from app.config import load_settings
from app.pipeline import store_postings, upsert_company
from app.prefs import default_settings
from app.userprefs import save_resume, user_settings


class FakeLLM:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls: list[dict] = []

    def chat_json(self, *, purpose, model, messages, **kw):
        self.calls.append({"purpose": purpose, "model": model, "messages": messages, **kw})
        if not self.outputs:
            raise AssertionError(f"Unexpected LLM call for {purpose}")
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "phase2_b1.db"
    monkeypatch.setenv("APP_DB", str(db_path))
    monkeypatch.setenv("GLM_API_KEY", "test-glm-key")
    conn = db.connect(db_path)
    cfg = load_settings()
    admin_id = create_user(conn, "admin", "admin-password", admin=True)
    alice_id = create_user(conn, "alice", "alice-password")
    bob_id = create_user(conn, "bob", "bob-password")
    db.save_preferences(conn, {**default_settings(), "cities": {"北京": True, "新加坡": True}}, "test", alice_id)
    db.save_preferences(conn, {**default_settings(), "cities": {"上海": True}}, "test", bob_id)
    save_resume(conn, alice_id, "5 years post-training and RL.")
    save_resume(conn, bob_id, "Backend engineer.")
    yield conn, cfg, admin_id, alice_id, bob_id
    for uid in (admin_id, alice_id, bob_id):
        soft_memory._cancel_user_timers(uid)
        memory.cancel_user_timer(uid)
    conn.close()


def _new_conv(conn: sqlite3.Connection, user_id: int, kind: str = "chat", title: str = "t") -> int:
    now = soft_memory._utc_iso()
    cur = conn.execute(
        "INSERT INTO conversations (user_id, kind, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (user_id, kind, title, now, now),
    )
    conn.commit()
    return int(cur.lastrowid)


def _add_msg(
    conn: sqlite3.Connection,
    cid: int,
    role: str,
    text: str,
    *,
    created_at: str | None = None,
) -> int:
    ts = created_at or soft_memory._utc_iso()
    cur = conn.execute(
        "INSERT INTO messages (conversation_id, role, text, extra, created_at) VALUES (?, ?, ?, NULL, ?)",
        (cid, role, text, ts),
    )
    conn.commit()
    return int(cur.lastrowid)


def test_schema_behavior_tables_indexes_and_legacy_conflict_migration(tmp_path):
    fresh = db.connect(tmp_path / "fresh.db")
    try:
        ev_cols = {r[1] for r in fresh.execute("PRAGMA table_info(user_behavior_events)")}
        assert ev_cols == {
            "id",
            "user_id",
            "event_type",
            "entity_kind",
            "job_id",
            "company_id",
            "company_name",
            "title",
            "meta_json",
            "created_at",
        }
        idx_names = {r[1] for r in fresh.execute("PRAGMA index_list(user_behavior_events)")}
        assert {
            "user_behavior_events_user_created",
            "user_behavior_events_user_type_created",
            "user_behavior_events_user_job",
        } <= idx_names

        bs_cols = {r[1] for r in fresh.execute("PRAGMA table_info(memory_behavior_state)")}
        assert bs_cols == {
            "user_id",
            "last_event_id",
            "last_rule_run_at",
            "last_llm_run_at",
            "cleared_before_at",
            "cleared_max_message_id",
            "stats_json",
            "cooldowns_json",
            "updated_at",
        }

        mc_cols = {r[1]: r for r in fresh.execute("PRAGMA table_info(memory_conflicts)")}
        assert {"source", "evidence_meta", "snoozed_until"} <= set(mc_cols)
        assert mc_cols["source"][4] == "'dialogue'"
        assert mc_cols["evidence_meta"][4] == "'{}'"

        mr_cols = {r[1] for r in fresh.execute("PRAGMA table_info(memory_rollouts)")}
        assert {"fail_count", "next_retry_at", "failed_msg_id"} <= mr_cols
    finally:
        fresh.close()

    # Legacy DB without the 3 new memory_conflicts columns or behavior tables migrates idempotently.
    legacy_path = tmp_path / "legacy.db"
    raw = sqlite3.connect(legacy_path)
    raw.executescript(
        """
        CREATE TABLE memory_conflicts (
          id                     INTEGER PRIMARY KEY,
          user_id                INTEGER NOT NULL,
          fingerprint            TEXT NOT NULL,
          setting_key            TEXT NOT NULL,
          target_name            TEXT NOT NULL DEFAULT '',
          current_value          TEXT NOT NULL,
          suggested_value        TEXT NOT NULL,
          summary                TEXT NOT NULL,
          impact_note            TEXT NOT NULL DEFAULT '',
          evidence_quote         TEXT NOT NULL DEFAULT '',
          source_conversation_id INTEGER,
          status                 TEXT NOT NULL DEFAULT 'pending',
          created_at             TEXT NOT NULL,
          resolved_at            TEXT,
          UNIQUE (user_id, fingerprint)
        );
        INSERT INTO memory_conflicts
          VALUES (1, 1, 'fp1', 'salaryFloor', '', '0', '60', 's', '', '', NULL, 'pending', '2026-12-01T00:00:00+00:00', NULL);
        """
    )
    raw.commit()
    raw.close()

    c1 = db.connect(legacy_path)
    c1.close()
    c2 = db.connect(legacy_path)
    try:
        row = c2.execute("SELECT source, evidence_meta, snoozed_until FROM memory_conflicts WHERE id = 1").fetchone()
        assert (row["source"], row["evidence_meta"], row["snoozed_until"]) == ("dialogue", "{}", None)
        assert c2.execute("SELECT COUNT(*) FROM user_behavior_events").fetchone()[0] == 0
        assert c2.execute("SELECT COUNT(*) FROM memory_behavior_state").fetchone()[0] == 0
    finally:
        c2.close()


def test_clear_all_preserves_disabled_switch_clears_six_tables_files_timers_and_watermark(env):
    conn, cfg, _, alice_id, bob_id = env
    alice_path = soft_memory.user_memory_path(conn, cfg, alice_id)
    bob_path = soft_memory.user_memory_path(conn, cfg, bob_id)
    soft_memory.save_file_text(conn, cfg, alice_id, "## 长期偏好\n- Alice 偏好\n")
    soft_memory.save_file_text(conn, cfg, bob_id, "## 长期偏好\n- Bob 偏好\n")

    cid_a = _new_conv(conn, alice_id)
    m_a = _add_msg(conn, cid_a, "user", "我喜欢远程办公")
    cid_b = _new_conv(conn, bob_id)
    _add_msg(conn, cid_b, "user", "Bob 对话")

    now_s = soft_memory._utc_iso()
    for uid, cid in ((alice_id, cid_a), (bob_id, cid_b)):
        conn.execute(
            "INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status) VALUES (?, ?, 'chat', 0, '', '[]', 'pending')",
            (cid, uid),
        )
        conn.execute(
            """INSERT INTO memory_conflicts (user_id, fingerprint, setting_key, target_name, current_value, suggested_value, summary, status, created_at)
               VALUES (?, ?, 'salaryFloor', '', '0', '80', 's', 'pending', ?)""",
            (uid, f"fp-{uid}", now_s),
        )
        conn.execute(
            "INSERT INTO memory_suppressed (user_id, norm_key, content, reason, created_at) VALUES (?, ?, 'c', 'deleted', ?)",
            (uid, f"nk-{uid}", now_s),
        )
        conn.execute(
            "INSERT INTO user_behavior_events (user_id, event_type, entity_kind, company_name, meta_json, created_at) VALUES (?, 'company_accept', 'company', 'Acme', '{}', ?)",
            (uid, now_s),
        )
        conn.execute(
            "INSERT INTO hide_lessons (user_id, avoid, refused, based_on, version, created_at) VALUES (?, '[\"高强度\"]', '[]', 'st', 2, ?)",
            (uid, now_s),
        )
        conn.execute(
            "INSERT INTO company_tastes (user_id, traits, groups, based_on, created_at) VALUES (?, '[\"研究型\"]', '[]', '[]', ?)",
            (uid, now_s),
        )
    conn.execute(
        "INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, '保留屏蔽公司', 1, ?)",
        (alice_id, now_s),
    )
    conn.commit()

    # Disable memory first, plant pending timers for both soft_memory and memory._due, then clear_all.
    soft_memory.set_settings(conn, alice_id, enabled=False)
    t = threading.Timer(3600, lambda: None)
    t.daemon = True
    soft_memory._timers[cid_a] = (alice_id, t)
    memory._due[alice_id] = time.monotonic() + 3600
    memory._due[bob_id] = time.monotonic() + 3600

    soft_memory.clear_all(conn, cfg, alice_id)

    # Disabled switch MUST remain False even after get_user_overview().
    ov = soft_memory.get_user_overview(conn, alice_id)
    assert ov["enabled"] is False and ov["useMemory"] is False and ov["generateMemory"] is False
    assert alice_path is not None and not alice_path.exists()
    assert bob_path is not None and bob_path.exists()
    assert cid_a not in soft_memory._timers
    assert alice_id not in memory._due
    assert bob_id in memory._due

    for table in (
        "memory_rollouts",
        "memory_conflicts",
        "memory_suppressed",
        "user_behavior_events",
        "hide_lessons",
        "company_tastes",
    ):
        assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ?", (alice_id,)).fetchone()[0] == 0
        assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ?", (bob_id,)).fetchone()[0] == 1

    # Hard hide list stays intact.
    assert conn.execute("SELECT COUNT(*) FROM hides WHERE user_id = ?", (alice_id,)).fetchone()[0] == 1

    state = conn.execute("SELECT * FROM memory_behavior_state WHERE user_id = ?", (alice_id,)).fetchone()
    assert state is not None
    assert state["cleared_before_at"] is not None
    assert state["cleared_max_message_id"] == m_a
    assert state["last_event_id"] == 0
    assert state["stats_json"] == "{}" and state["cooldowns_json"] == "{}"


def test_clear_watermark_prevents_resurrection_and_excludes_old_prev_agent(env, monkeypatch):
    conn, cfg, _, alice_id, _ = env
    base_dt = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)
    cid = _new_conv(conn, alice_id)
    _add_msg(conn, cid, "user", "OLD_USER_SECRET", created_at=(base_dt - timedelta(days=2)).isoformat())
    m_old_agent = _add_msg(conn, cid, "agent", "OLD_AGENT_ECHO", created_at=(base_dt - timedelta(days=2, seconds=-5)).isoformat())

    # Clear memory while keeping memory enabled (so next-day catch_up_pending WILL run for alice).
    soft_memory.clear_all(conn, cfg, alice_id)
    assert soft_memory.cleared_max_message_id(conn, alice_id) == m_old_agent

    no_llm = FakeLLM()
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: no_llm)
    assert soft_memory.mark_and_schedule(conn, cfg, alice_id, cid, delay_seconds=3600) is False
    assert soft_memory.extract_conversation(conn, cfg, no_llm, alice_id, cid, now=base_dt) == "noop"
    assert soft_memory.catch_up_pending(conn, cfg, now=base_dt + timedelta(days=1)) == {"extracted": 0, "consolidatedUsers": 0}
    assert no_llm.calls == []
    assert conn.execute("SELECT COUNT(*) FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()[0] == 0

    # A new user message after clear_all extracts normally WITHOUT carrying OLD_AGENT_ECHO or OLD_USER_SECRET.
    m_new = _add_msg(conn, cid, "user", "希望关注东京强化学习团队", created_at=(base_dt + timedelta(days=1, minutes=1)).isoformat())
    assert soft_memory.mark_and_schedule(conn, cfg, alice_id, cid, delay_seconds=3600) is True
    soft_memory._cancel_user_timers(alice_id)

    ok_llm = FakeLLM({
        "summary": "偏好东京 RL",
        "candidates": [{"section": "长期偏好", "content": "关注东京强化学习团队", "life": "long", "strength": 2}],
        "conflicts": [],
    })
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: ok_llm)
    res = soft_memory.catch_up_pending(conn, cfg, now=base_dt + timedelta(days=2))
    assert res == {"extracted": 1, "consolidatedUsers": 1}
    assert len(ok_llm.calls) == 1
    sent = ok_llm.calls[0]["messages"][0]["content"]
    assert "OLD_USER_SECRET" not in sent
    assert "OLD_AGENT_ECHO" not in sent
    assert "东京强化学习团队" in sent
    row = conn.execute("SELECT last_message_id, status FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert row["last_message_id"] == m_new and row["status"] == "consolidated"


def test_extract_conversation_lease_blocks_concurrent_call_and_releases_on_error(env):
    conn, cfg, _, alice_id, _ = env
    base_dt = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)
    cid = _new_conv(conn, alice_id)
    _add_msg(conn, cid, "user", "偏好小型技术驱动团队", created_at=(base_dt - timedelta(minutes=10)).isoformat())

    # Active unexpired lease returns 'busy' without calling LLM or disturbing the holder's lease.
    holder_lease = soft_memory._utc_iso(base_dt + timedelta(seconds=90))
    conn.execute(
        """INSERT INTO memory_rollouts
           (conversation_id, user_id, kind, last_message_id, summary, candidates, status, lease_until)
           VALUES (?, ?, 'chat', 0, '', '[]', 'pending', ?)""",
        (cid, alice_id, holder_lease),
    )
    conn.commit()
    no_llm = FakeLLM()
    assert soft_memory.extract_conversation(conn, cfg, no_llm, alice_id, cid, now=base_dt) == "busy"
    assert no_llm.calls == []
    assert conn.execute("SELECT lease_until FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()["lease_until"] == holder_lease

    # Expired lease can be taken over; if an unexpected exception occurs, lease is cleanly released in finally.
    expired_lease = soft_memory._utc_iso(base_dt - timedelta(seconds=1))
    conn.execute("UPDATE memory_rollouts SET lease_until = ? WHERE conversation_id = ?", (expired_lease, cid))
    conn.commit()

    class BoomLLM:
        def chat_json(self, **kw):
            # While LLM runs, the lease MUST be held in DB so a concurrent caller sees 'busy'.
            other = sqlite3.connect(cfg.db_path)
            try:
                other.row_factory = sqlite3.Row
                assert soft_memory.extract_conversation(other, cfg, FakeLLM(), alice_id, cid, now=base_dt + timedelta(seconds=1)) == "busy"
            finally:
                other.close()
            raise RuntimeError("unexpected boom")

    with pytest.raises(RuntimeError, match="unexpected boom"):
        soft_memory.extract_conversation(conn, cfg, BoomLLM(), alice_id, cid, now=base_dt)
    assert conn.execute("SELECT lease_until FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()["lease_until"] is None
    assert not conn.in_transaction


def test_memory_conflicts_blocked_merge_no_penalty_expired_regen_and_atomic_resolve(env, monkeypatch):
    conn, cfg, _, alice_id, _ = env
    base_dt = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)
    db.save_preferences(conn, {**user_settings(conn, alice_id), "blocked": ["外包", "驻场"]}, "seed", alice_id)

    # 1. penalty is rejected both in extraction cleaning and direct validation.
    _, packed = soft_memory._clean_extracted_candidates({
        "summary": "s",
        "candidates": [],
        "conflicts": [{"setting_key": "penalty", "suggested_value": ["客服"], "summary": "扣分"}],
    })
    assert packed == []
    assert soft_memory._validate_conflict({"setting_key": "penalty", "suggested_value": ["客服"]}, user_settings(conn, alice_id)) is None
    assert "penalty" not in soft_memory.CONFLICT_KEYS

    # 2. blocked incrementally merges with existing words instead of overwriting them.
    spec = soft_memory._validate_conflict(
        {"setting_key": "blocked", "suggested_value": ["驻场", "劳务派遣"]},
        user_settings(conn, alice_id),
    )
    assert spec is not None
    assert spec["suggested_value"] == ["劳务派遣"]
    assert spec["after"]["blocked"] == ["外包", "驻场", "劳务派遣"]

    cid = _new_conv(conn, alice_id)
    _add_msg(conn, cid, "user", "把劳务派遣加入屏蔽，并且以后也别看薪资低于 90 万的。", created_at=base_dt.isoformat())
    llm = FakeLLM({
        "summary": "屏蔽劳务派遣和调高薪资",
        "candidates": [],
        "conflicts": [
            {"setting_key": "blocked", "suggested_value": ["劳务派遣"], "summary": "新增排除词"},
            {"setting_key": "salaryFloor", "suggested_value": 90, "summary": "薪资底线 90 万"},
        ],
    })
    assert soft_memory.extract_conversation(conn, cfg, llm, alice_id, cid, now=base_dt) == "extracted"
    assert soft_memory.consolidate_user(conn, cfg, alice_id, now=base_dt)["conflicts"] == 2
    conflicts = {c["settingKey"]: c for c in soft_memory.list_conflicts(conn, alice_id)}

    # Add another manual blocked word BEFORE applying; apply must preserve BOTH existing words.
    db.save_preferences(conn, {**user_settings(conn, alice_id), "blocked": ["外包", "驻场", "猎头"]}, "manual", alice_id)
    out = soft_memory.resolve_conflict(conn, cfg, alice_id, conflicts["blocked"]["id"], "apply")
    assert out["settings"]["blocked"] == ["外包", "驻场", "猎头", "劳务派遣"]

    # 3. expired conflict fingerprint does NOT block regenerating the same conflict later.
    salary_cid = conflicts["salaryFloor"]["id"]
    fp = conn.execute("SELECT fingerprint FROM memory_conflicts WHERE id = ?", (salary_cid,)).fetchone()["fingerprint"]
    conn.execute("UPDATE memory_conflicts SET status = 'expired', resolved_at = ? WHERE id = ?", (base_dt.isoformat(), salary_cid))
    conn.commit()
    cid2 = _new_conv(conn, alice_id)
    _add_msg(conn, cid2, "user", "再次希望薪资底线调到 90 万", created_at=(base_dt + timedelta(days=1)).isoformat())
    llm2 = FakeLLM({
        "summary": "再次调高薪资",
        "candidates": [],
        "conflicts": [{"setting_key": "salaryFloor", "suggested_value": 90, "summary": "薪资底线 90 万（重新建议）"}],
    })
    assert soft_memory.extract_conversation(conn, cfg, llm2, alice_id, cid2, now=base_dt + timedelta(days=1)) == "extracted"
    assert soft_memory.consolidate_user(conn, cfg, alice_id, now=base_dt + timedelta(days=1))["conflicts"] == 1
    reactivated = conn.execute("SELECT id, status, summary, resolved_at FROM memory_conflicts WHERE user_id = ? AND fingerprint = ?", (alice_id, fp)).fetchone()
    assert reactivated["status"] == "pending" and "重新建议" in reactivated["summary"] and reactivated["resolved_at"] is None

    # 4. resolve_conflict() rolls back completely (no half-commit) when refresh_filters raises mid-apply.
    from app import pipeline

    pref_count_before = conn.execute("SELECT COUNT(*) FROM preferences WHERE user_id = ?", (alice_id,)).fetchone()[0]
    def boom_refresh(*args, **kwargs):
        raise RuntimeError("refresh failed")
    monkeypatch.setattr(pipeline, "refresh_filters", boom_refresh)
    with pytest.raises(RuntimeError, match="refresh failed"):
        soft_memory.resolve_conflict(conn, cfg, alice_id, reactivated["id"], "apply")
    assert conn.execute("SELECT status FROM memory_conflicts WHERE id = ?", (reactivated["id"],)).fetchone()["status"] == "pending"
    assert conn.execute("SELECT COUNT(*) FROM preferences WHERE user_id = ?", (alice_id,)).fetchone()[0] == pref_count_before
    assert conn.execute("SELECT COUNT(*) FROM memory_suppressed WHERE user_id = ? AND norm_key = ?", (alice_id, fp)).fetchone()[0] == 0
    assert not conn.in_transaction


def test_set_settings_disabled_cancels_memory_due_and_agent_gates_avoid(env):
    conn, cfg, _, alice_id, _ = env
    memory._due[alice_id] = time.monotonic() + 3600
    cid = _new_conv(conn, alice_id)
    t = threading.Timer(3600, lambda: None)
    t.daemon = True
    soft_memory._timers[cid] = (alice_id, t)

    conn.execute(
        "INSERT INTO hide_lessons (user_id, avoid, refused, based_on, version, created_at) VALUES (?, ?, '[]', 'st', 2, ?)",
        (alice_id, json.dumps(["回避高强度外包"], ensure_ascii=False), soft_memory._utc_iso()),
    )
    conn.commit()

    res = soft_memory.set_settings(conn, alice_id, enabled=False)
    assert res["useMemory"] is False and res["generateMemory"] is False
    assert alice_id not in memory._due
    assert cid not in soft_memory._timers

    cards = [
        {"url": "https://www.zhipin.com/job_detail/111.html", "text": "后训练\n40-60K\n甲公司"},
        {"url": "https://www.zhipin.com/job_detail/222.html", "text": "后训练\n40-60K\n乙公司"},
    ]
    llm_off = FakeLLM({"pick": [1]})
    agent.pick(conn, llm_off, "glm-5.3-flash", user_settings(conn, alice_id), "boss", cards, 1, user_id=alice_id)
    assert len(llm_off.calls) == 1
    assert "回避高强度外包" not in llm_off.calls[0]["messages"][1]["content"]

    soft_memory.set_settings(conn, alice_id, enabled=True)
    llm_on = FakeLLM({"pick": [1]})
    agent.pick(conn, llm_on, "glm-5.3-flash", user_settings(conn, alice_id), "boss", cards, 1, user_id=alice_id)
    assert "回避高强度外包" in llm_on.calls[0]["messages"][1]["content"]


def test_askme_delete_conversation_cleans_conflicts_and_ask_job_events(env, monkeypatch):
    conn, _, _, alice_id, bob_id = env
    monkeypatch.setattr(askme, "delete_records", lambda sids: None)
    cid1 = _new_conv(conn, alice_id)
    cid2 = _new_conv(conn, alice_id)
    _add_msg(conn, cid1, "user", "聊聊某岗位")
    now_s = soft_memory._utc_iso()

    conn.execute(
        """INSERT INTO memory_conflicts (user_id, fingerprint, setting_key, target_name, current_value, suggested_value, summary, source_conversation_id, status, created_at)
           VALUES (?, 'fp-c1', 'salaryFloor', '', '0', '80', 'c1', ?, 'pending', ?)""",
        (alice_id, cid1, now_s),
    )
    conn.execute(
        """INSERT INTO memory_conflicts (user_id, fingerprint, setting_key, target_name, current_value, suggested_value, summary, source_conversation_id, status, created_at)
           VALUES (?, 'fp-c2', 'salaryFloor', '', '0', '90', 'c2', ?, 'pending', ?)""",
        (alice_id, cid2, now_s),
    )
    conn.execute(
        "INSERT INTO user_behavior_events (user_id, event_type, entity_kind, job_id, meta_json, created_at) VALUES (?, 'ask_job', 'job', 101, ?, ?)",
        (alice_id, json.dumps({"conversation_id": cid1}), now_s),
    )
    conn.execute(
        "INSERT INTO user_behavior_events (user_id, event_type, entity_kind, job_id, meta_json, created_at) VALUES (?, 'ask_job', 'job', 102, ?, ?)",
        (alice_id, json.dumps({"conversation_id": cid2}), now_s),
    )
    conn.execute(
        "INSERT INTO user_behavior_events (user_id, event_type, entity_kind, job_id, meta_json, created_at) VALUES (?, 'bookmark', 'job', 101, ?, ?)",
        (alice_id, json.dumps({"conversation_id": cid1}), now_s),
    )
    conn.execute(
        "INSERT INTO user_behavior_events (user_id, event_type, entity_kind, job_id, meta_json, created_at) VALUES (?, 'ask_job', 'job', 101, ?, ?)",
        (bob_id, json.dumps({"conversation_id": cid1}), now_s),
    )
    conn.commit()

    conv = askme.conversation(conn, alice_id, cid1)
    assert conv is not None
    askme.delete_conversation(conn, conv)

    assert conn.execute("SELECT COUNT(*) FROM memory_conflicts WHERE user_id = ? AND source_conversation_id = ?", (alice_id, cid1)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM memory_conflicts WHERE user_id = ? AND source_conversation_id = ?", (alice_id, cid2)).fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM user_behavior_events WHERE user_id = ? AND event_type = 'ask_job' AND json_extract(meta_json, '$.conversation_id') = ?",
        (alice_id, cid1),
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM user_behavior_events WHERE user_id = ? AND event_type = 'ask_job' AND json_extract(meta_json, '$.conversation_id') = ?",
        (alice_id, cid2),
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM user_behavior_events WHERE user_id = ? AND event_type = 'bookmark'",
        (alice_id,),
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM user_behavior_events WHERE user_id = ? AND event_type = 'ask_job'",
        (bob_id,),
    ).fetchone()[0] == 1


def test_delete_account_cleans_behavior_custom_sources_configs_job_facts_postings_and_timer(env):
    conn, _, _, alice_id, bob_id = env
    now_s = soft_memory._utc_iso()
    comp_id = upsert_company(conn, {"name": "PrivCo", "ats": "manual"})
    comp = dict(conn.execute("SELECT * FROM companies WHERE id = ?", (comp_id,)).fetchone())
    store_postings(
        conn,
        comp,
        [Posting(source="boss", external_id=f"p1@{alice_id}", title="Alice Priv", url="https://example.com/a", location_raw="北京", description="d")],
        owner_id=alice_id,
    )
    store_postings(
        conn,
        comp,
        [Posting(source="boss", external_id=f"p2@{bob_id}", title="Bob Priv", url="https://example.com/b", location_raw="上海", description="d")],
        owner_id=bob_id,
    )
    alice_job = conn.execute("SELECT id, source, external_id FROM jobs WHERE owner_id = ?", (alice_id,)).fetchone()
    bob_job = conn.execute("SELECT id, source, external_id FROM jobs WHERE owner_id = ?", (bob_id,)).fetchone()

    conn.execute("INSERT INTO job_facts (job_id, content_hash, pay, interview, checked_at) VALUES (?, 'h', '[]', '{}', ?)", (alice_job["id"], now_s))
    conn.execute("INSERT INTO job_facts (job_id, content_hash, pay, interview, checked_at) VALUES (?, 'h', '[]', '{}', ?)", (bob_job["id"], now_s))
    conn.execute(
        "INSERT INTO postings (company_id, source, external_id, title, fetched_at, content_hash) VALUES (?, ?, ?, 'Alice Priv', ?, 'h')",
        (comp_id, alice_job["source"], alice_job["external_id"], now_s),
    )
    conn.execute(
        "INSERT INTO postings (company_id, source, external_id, title, fetched_at, content_hash) VALUES (?, ?, ?, 'Bob Priv', ?, 'h')",
        (comp_id, bob_job["source"], bob_job["external_id"], now_s),
    )
    conn.execute(
        "INSERT INTO user_behavior_events (user_id, event_type, entity_kind, job_id, created_at) VALUES (?, 'hide', 'job', ?, ?)",
        (alice_id, alice_job["id"], now_s),
    )
    conn.execute(
        "INSERT INTO user_behavior_events (user_id, event_type, entity_kind, job_id, created_at) VALUES (?, 'hide', 'job', ?, ?)",
        (bob_id, bob_job["id"], now_s),
    )
    conn.execute(
        "INSERT INTO memory_behavior_state (user_id, cleared_max_message_id, updated_at) VALUES (?, 5, ?)",
        (alice_id, now_s),
    )
    conn.execute(
        "INSERT INTO memory_behavior_state (user_id, cleared_max_message_id, updated_at) VALUES (?, 3, ?)",
        (bob_id, now_s),
    )
    conn.execute(
        "INSERT INTO custom_sources (user_id, name, kind, url, created_at, updated_at) VALUES (?, 'src-a', 'rss', 'https://a.example/rss', ?, ?)",
        (alice_id, now_s, now_s),
    )
    conn.execute(
        "INSERT INTO custom_sources (user_id, name, kind, url, created_at, updated_at) VALUES (?, 'src-b', 'rss', 'https://b.example/rss', ?, ?)",
        (bob_id, now_s, now_s),
    )
    conn.execute(
        "INSERT INTO source_configs (user_id, source_key, config_json, updated_at) VALUES (?, 'boss', '{}', ?)",
        (alice_id, now_s),
    )
    conn.execute(
        "INSERT INTO source_configs (user_id, source_key, config_json, updated_at) VALUES (0, 'web', '{}', ?)",
        (now_s,),
    )
    conn.execute(
        "INSERT INTO source_configs (user_id, source_key, config_json, updated_at) VALUES (?, 'boss', '{}', ?)",
        (bob_id, now_s),
    )
    conn.commit()

    bob_postings_before = conn.execute(
        "SELECT COUNT(*) FROM postings WHERE source = ? AND external_id = ?",
        (bob_job["source"], bob_job["external_id"]),
    ).fetchone()[0]
    assert bob_postings_before >= 1
    memory._due[alice_id] = time.monotonic() + 3600
    memory._due[bob_id] = time.monotonic() + 3600

    assert delete_account(conn, alice_id) is True
    assert alice_id not in memory._due
    assert bob_id in memory._due
    for table in ("user_behavior_events", "memory_behavior_state", "custom_sources", "source_configs"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ?", (alice_id,)).fetchone()[0] == 0
        assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ?", (bob_id,)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM source_configs WHERE user_id = 0").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM job_facts WHERE job_id = ?", (alice_job["id"],)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM job_facts WHERE job_id = ?", (bob_job["id"],)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM postings WHERE source = ? AND external_id = ?", (alice_job["source"], alice_job["external_id"])).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM postings WHERE source = ? AND external_id = ?", (bob_job["source"], bob_job["external_id"])).fetchone()[0] == bob_postings_before


def test_memory_and_taste_prefer_flash_model_and_low_reasoning(env):
    from app.llm import LLMError

    conn, cfg, _, alice_id, _ = env
    now_s = soft_memory._utc_iso()
    conn.execute(
        "INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, '甲公司', 1, ?)",
        (alice_id, now_s),
    )
    conn.execute(
        "INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, '乙公司', 1, ?)",
        (alice_id, now_s),
    )
    for name in ("OpenAI", "Anthropic", "Mistral"):
        conn.execute(
            "INSERT INTO user_companies (user_id, name, status, created_at) VALUES (?, ?, 'reading', ?)",
            (alice_id, name, now_s),
        )
    conn.commit()

    # Empty model defaults to settings.memory_model (glm-5.3-flash) with low reasoning.
    hide_llm = FakeLLM({"why": {"1": "规模不明", "2": "加班较多"}, "avoid": ["高强度公司"]})
    assert memory.understand(conn, hide_llm, "", "", alice_id) is True
    assert len(hide_llm.calls) == 1
    assert hide_llm.calls[0]["purpose"] == "hide-reasons"
    assert hide_llm.calls[0]["model"] == cfg.memory_model
    assert hide_llm.calls[0]["reasoning_effort"] == "low"

    taste_llm = FakeLLM({
        "traits": ["前沿模型研究"],
        "groups": [{"name": "模型实验室", "members": ["OpenAI", "Anthropic"], "alike": "训练基础模型"}],
    })
    out = taste.understand(conn, taste_llm, "", "", alice_id)
    assert out is not None
    assert len(taste_llm.calls) == 1
    assert taste_llm.calls[0]["purpose"] == "company-taste"
    assert taste_llm.calls[0]["model"] == cfg.memory_model
    assert taste_llm.calls[0]["reasoning_effort"] == "low"

    # Explicit custom model argument is respected rather than overwritten.
    conn.execute("INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, '丙公司', 1, ?)", (alice_id, now_s))
    conn.commit()
    custom_hide = FakeLLM({"why": {"1": "文化不合"}, "avoid": ["高强度公司"]})
    assert memory.understand(conn, custom_hide, "custom-hide-model", "fallback-m", alice_id) is True
    assert [c["model"] for c in custom_hide.calls] == ["custom-hide-model"]

    conn.execute("DELETE FROM company_tastes WHERE user_id = ?", (alice_id,))
    conn.commit()
    custom_taste = FakeLLM({
        "traits": ["开发者工具"],
        "groups": [{"name": "基础设施", "members": ["OpenAI", "Anthropic"], "alike": "工程驱动"}],
    })
    assert taste.understand(conn, custom_taste, "custom-taste-model", "fallback-m", alice_id) is not None
    assert [c["model"] for c in custom_taste.calls] == ["custom-taste-model"]

    # Content refusal (1301) and 400/401/403/422 never fall back to a second model.
    for exc in (
        LLMError("HTTP 400 1301", status_code=400, error_code="1301"),
        LLMError("HTTP 400", status_code=400),
        LLMError("HTTP 401", status_code=401),
        LLMError("HTTP 403", status_code=403),
        LLMError("HTTP 422", status_code=422),
    ):
        conn.execute("INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, ?, 1, ?)", (alice_id, f"拒-{exc.status_code}-{exc.is_content_refusal}", now_s))
        conn.commit()
        f_hide = FakeLLM(exc)
        assert memory.understand(conn, f_hide, "glm-5.3-flash", "glm-5.4", alice_id) is False
        assert [c["model"] for c in f_hide.calls] == ["glm-5.3-flash"]

        conn.execute("DELETE FROM company_tastes WHERE user_id = ?", (alice_id,))
        conn.commit()
        f_taste = FakeLLM(exc)
        assert taste.understand(conn, f_taste, "glm-5.3-flash", "glm-5.4", alice_id) is None
        assert [c["model"] for c in f_taste.calls] == ["glm-5.3-flash"]

    # Transient 503 still falls back when fallback model is distinct and non-empty.
    conn.execute("INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, '重试公司', 1, ?)", (alice_id, now_s))
    conn.commit()
    fb_hide = FakeLLM(
        LLMError("HTTP 503", status_code=503, retryable=True),
        {"why": {"1": "规模不明"}, "avoid": ["高强度公司"]},
    )
    assert memory.understand(conn, fb_hide, "glm-5.3-flash", "glm-5.4", alice_id) is True
    assert [c["model"] for c in fb_hide.calls] == ["glm-5.3-flash", "glm-5.4"]


def test_clear_all_prevents_regeneration_of_hide_lessons_and_company_tastes(env):
    from datetime import timedelta

    conn, cfg, _, alice_id, _ = env
    before_ts = (datetime.now(timezone.utc) - timedelta(seconds=5)).replace(microsecond=0).isoformat()
    old_co_id = upsert_company(conn, {"name": "OldCo", "ats": "manual"})
    old_co = dict(conn.execute("SELECT * FROM companies WHERE id = ?", (old_co_id,)).fetchone())
    store_postings(
        conn, old_co,
        [Posting(source="web", external_id="old-1", url="https://old.example/1", title="Old Role", location_raw="北京", description="d", salary_raw="30-50万")],
    )
    job_id = conn.execute("SELECT id FROM jobs WHERE external_id = 'old-1'").fetchone()[0]
    conn.execute("INSERT INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, ?, 'hide', ?)", (alice_id, job_id, before_ts))
    conn.execute(
        "INSERT INTO company_suggestions (user_id, name, name_key, regions, source, status, evidence, created_at, decided_at) VALUES (?, 'OldSug', 'oldsug', '[\"北京\"]', 'model', 'dismissed', '[]', ?, ?)",
        (alice_id, before_ts, before_ts),
    )
    conn.execute("INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, '旧甲公司', 1, ?)", (alice_id, before_ts))
    conn.execute("INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, '旧乙公司', 1, ?)", (alice_id, before_ts))
    for name in ("OldA", "OldB", "OldC"):
        conn.execute("INSERT INTO user_companies (user_id, name, status, created_at) VALUES (?, ?, 'reading', ?)", (alice_id, name, before_ts))
    conn.commit()

    # Keep memory enabled and clear all.
    soft_memory.clear_all(conn, cfg, alice_id)
    assert soft_memory.generate_enabled(conn, alice_id) is True

    no_llm = FakeLLM()
    assert memory.gather(conn) == []
    assert memory.understand(conn, no_llm, "", "", alice_id) is False
    assert taste.understand(conn, no_llm, "", "", alice_id) is None
    assert no_llm.calls == []
    assert conn.execute("SELECT COUNT(*) FROM hide_lessons WHERE user_id = ?", (alice_id,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM company_tastes WHERE user_id = ?", (alice_id,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM hides WHERE user_id = ?", (alice_id,)).fetchone()[0] == 2

    # Post-clear records continue to work normally.
    after_ts = soft_memory._utc_iso(datetime.now(timezone.utc) + timedelta(seconds=5))
    conn.execute("INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, '新甲公司', 1, ?)", (alice_id, after_ts))
    conn.execute("INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, '新乙公司', 1, ?)", (alice_id, after_ts))
    for name in ("NewA", "NewB", "NewC"):
        conn.execute("INSERT INTO user_companies (user_id, name, status, created_at) VALUES (?, ?, 'reading', ?)", (alice_id, name, after_ts))
    conn.commit()

    assert alice_id in memory.gather(conn)
    h_llm = FakeLLM({"why": {"1": "规模太小", "2": "薪资偏低"}, "avoid": ["早期团队"]})
    assert memory.understand(conn, h_llm, "", "", alice_id) is True
    assert len(h_llm.calls) == 1
    assert conn.execute("SELECT COUNT(*) FROM hide_lessons WHERE user_id = ?", (alice_id,)).fetchone()[0] == 1

    t_llm = FakeLLM({"traits": ["AI 基础设施"], "groups": [{"name": "基础架构", "members": ["NewA", "NewB"], "alike": "云原生"}]})
    assert taste.understand(conn, t_llm, "", "", alice_id) is not None
    assert len(t_llm.calls) == 1
    assert conn.execute("SELECT COUNT(*) FROM company_tastes WHERE user_id = ?", (alice_id,)).fetchone()[0] == 1


def test_memory_start_and_daily_discover_close_glm_client(env, monkeypatch):
    import threading
    from app import daily

    conn, cfg, _, alice_id, _ = env
    conn.execute(
        "INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, '甲公司', 1, ?)",
        (alice_id, soft_memory._utc_iso()),
    )
    conn.execute(
        "INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, '乙公司', 1, ?)",
        (alice_id, soft_memory._utc_iso()),
    )
    conn.commit()

    closed = []
    seen_models = []

    class TrackingGLM:
        def __init__(self, settings, conn):
            self.closed = False
            self.conn = conn

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

        def close(self):
            self.closed = True
            closed.append(True)

        def chat_json(self, *, model, **kw):
            seen_models.append(model)
            return {"why": {"1": "规模不明", "2": "加班多"}, "avoid": ["高强度公司"]}

    monkeypatch.setattr(memory, "GLMClient", TrackingGLM)
    monkeypatch.setattr(daily, "GLMClient", TrackingGLM)
    monkeypatch.setattr(daily, "scoring_users", lambda c: [])
    monkeypatch.setattr(soft_memory, "catch_up_pending", lambda c, s: {"extracted": 0, "consolidatedUsers": 0})
    monkeypatch.setattr(daily, "_settings", lambda c, uid=None: {"sources": {"官网": False, "X 直招": False}})

    # daily.run_discover closes GLMClient, passes memory_model, and leaves outer conn open.
    daily.run_discover(conn, cfg)
    assert len(closed) == 1
    assert seen_models == [cfg.memory_model]
    assert conn.execute("SELECT 1").fetchone()[0] == 1

    # memory.start() also closes GLMClient cleanly.
    conn.execute(
        "INSERT INTO hides (user_id, kind, ref, company, whole, created_at) VALUES (?, 'name', 0, '丙公司', 1, ?)",
        (alice_id, soft_memory._utc_iso()),
    )
    conn.commit()
    memory.start(cfg, alice_id, wait=0.05)
    for t in threading.enumerate():
        if t.name == f"hides-{alice_id}":
            t.join(timeout=5)
    assert len(closed) == 2
    assert seen_models == [cfg.memory_model, cfg.memory_model]


def test_clear_all_removes_markdown_but_preserves_lock_file(env):
    conn, cfg, _, alice_id, _ = env
    soft_memory.save_file_text(conn, cfg, alice_id, "## 长期偏好\n- 喜欢远程\n")
    md_path = soft_memory.user_memory_path(conn, cfg, alice_id)
    lock_path = soft_memory.memories_dir(conn, cfg) / ".locks" / f"mem_{alice_id}.lock"
    assert md_path is not None and md_path.exists()
    assert lock_path.exists()
    ino_before = lock_path.stat().st_ino

    soft_memory.clear_all(conn, cfg, alice_id)
    assert not md_path.exists()
    assert lock_path.exists()
    assert lock_path.stat().st_ino == ino_before
