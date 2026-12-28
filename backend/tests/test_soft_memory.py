"""Phase 1 user preference soft memory tests (app/soft_memory.py, memory/taste/scoring integration, /api/memory*)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import askme, db, memory, soft_memory, source_config, taste
from app.auth import Throttle, create_user, delete_account
from app.collectors import Posting
from app.config import load_settings
from app.pipeline import store_postings, upsert_company
from app.prefs import default_settings
from app.scoring import build_system_prompt, build_user_prompt
from app.userprefs import save_resume, user_settings


class FakeMemoryLLM:
    """Stub LLM that records calls and returns queued JSON dicts."""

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
    db_path = tmp_path / "mem.db"
    monkeypatch.setenv("APP_DB", str(db_path))
    monkeypatch.setenv("GLM_API_KEY", "test-glm-key")
    conn = db.connect(db_path)
    cfg = load_settings()
    admin_id = create_user(conn, "admin", "admin-password", admin=True)
    alice_id = create_user(conn, "alice", "alice-password")
    bob_id = create_user(conn, "Bob", "bob-password")
    db.save_preferences(conn, {**default_settings(), "cities": {"北京": True, "新加坡": True}}, "test", alice_id)
    db.save_preferences(conn, {**default_settings(), "cities": {"上海": True}}, "test", bob_id)
    save_resume(conn, alice_id, "5 years RL and post-training.")
    save_resume(conn, bob_id, "Backend engineer.")
    yield conn, cfg, admin_id, alice_id, bob_id
    for uid in (admin_id, alice_id, bob_id):
        soft_memory._cancel_user_timers(uid)
    conn.close()


def _new_conv(conn: sqlite3.Connection, user_id: int, kind: str = "ask", title: str = "偏好沟通") -> int:
    ts = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        "INSERT INTO conversations (user_id, kind, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (user_id, kind, title, ts, ts),
    )
    conn.commit()
    return int(cur.lastrowid)


def _add_msg(
    conn: sqlite3.Connection,
    conv_id: int,
    role: str,
    content: str,
    *,
    extra: dict | None = None,
    created_at: str | None = None,
) -> int:
    ts = created_at or datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        "INSERT INTO messages (conversation_id, role, text, extra, created_at) VALUES (?, ?, ?, ?, ?)",
        (conv_id, role, content, json.dumps(extra, ensure_ascii=False) if extra else None, ts),
    )
    conn.commit()
    return int(cur.lastrowid)


def _login(monkeypatch, name: str, password: str) -> TestClient:
    from app import api

    monkeypatch.setattr(api, "throttle", Throttle())
    client = TestClient(api.app)
    res = client.post("/api/auth/login", json={"username": name, "password": password})
    assert res.status_code == 200
    return client


def test_filename_safety_and_collision_fallback(env):
    conn, cfg, _, alice_id, _ = env
    base = soft_memory.memories_dir(conn, cfg)
    assert base is not None
    for bad in ("../evil.md", "a/b.md", "a\\b.md", ".secret.md", "notes.txt", "a\x00b.md", ""):
        with pytest.raises(ValueError):
            soft_memory.validate_memory_filename(bad, base)
    assert soft_memory.validate_memory_filename("alice_memory.md", base) == "alice_memory.md"

    alice_path = soft_memory.user_memory_path(conn, cfg, alice_id)
    assert alice_path is not None and alice_path.name == "alice_memory.md"

    # Case-insensitive collision: "Alice" vs "alice" falls back to <stem>_<uid>_memory.md.
    alice_upper_id = create_user(conn, "Alice2", "alice2-password")
    conn.execute("UPDATE users SET username = 'Alice' WHERE id = ?", (alice_upper_id,))
    conn.commit()
    other_path = soft_memory.user_memory_path(conn, cfg, alice_upper_id)
    assert other_path is not None
    assert other_path.name == f"Alice_{alice_upper_id}_memory.md"
    assert other_path.resolve() != alice_path.resolve()


def test_caps_and_utf8_safe_truncation(env):
    conn, cfg, _, alice_id, _ = env
    today = datetime(2026, 12, 28, tzinfo=timezone.utc).date()

    # Multibyte Chinese trimming never splits a UTF-8 codepoint.
    trimmed = soft_memory._utf8_trim("你好世界机器学习后训练研究", 10)
    assert len(trimmed.encode("utf-8")) <= 10
    assert trimmed == trimmed.encode("utf-8").decode("utf-8")

    items = []
    for i in range(60):
        sec = "短期状态" if i < 20 else ("公司偏好" if i < 40 else "长期偏好")
        items.append({
            "norm_key": soft_memory.item_norm_key(sec, f"偏好条目编号{i}，希望团队重视技术深度和开放讨论氛围"),
            "section": sec,
            "content": f"偏好条目编号{i}，希望团队重视技术深度和开放讨论氛围",
            "count": 1 if i < 40 else 2,
            "updated_at": (today - timedelta(days=60 - i)).isoformat(),
            "expires_at": (today + timedelta(days=7)).isoformat() if sec == "短期状态" else None,
        })
    kept, text, dropped = soft_memory.enforce_caps(items, max_lines=30, max_bytes=1800, ttl_days=45, today=today)
    assert dropped > 0
    assert len(text.splitlines()) <= 30
    assert len(text.encode("utf-8")) <= 1800
    assert all(it["section"] == "长期偏好" for it in kept)

    # save_file_text enforces configured line/byte caps.
    too_many_lines = "## 长期偏好\n" + "\n".join(f"- 偏好内容第 {i} 条" for i in range(210))
    with pytest.raises(ValueError, match="行数"):
        soft_memory.save_file_text(conn, cfg, alice_id, too_many_lines)

    too_big = "## 长期偏好\n- " + ("中" * 9000)
    with pytest.raises(ValueError, match="体积"):
        soft_memory.save_file_text(conn, cfg, alice_id, too_big)


def test_switches_gate_soft_memory_hide_memory_and_taste_but_keep_hard_lists(env):
    conn, cfg, _, alice_id, _ = env
    # Seed soft memory file
    soft_memory.save_file_text(conn, cfg, alice_id, "## 长期偏好\n- 偏好开源技术栈和扁平团队（确认 2 次，2026-12-28）\n")
    # Seed hide memory row + learned lesson + taste list + saved taste
    conn.execute(
        """INSERT INTO hides (user_id, kind, ref, company, company_id, title, about, reasons, words, whole, created_at)
           VALUES (?, 'name', 0, '不想看公司', NULL, '', '', '["工作强度较大"]', '', 1, ?)""",
        (alice_id, datetime.now(timezone.utc).isoformat()),
    )
    conn.execute(
        """INSERT INTO hide_lessons (user_id, avoid, based_on, created_at) VALUES (?, ?, 'stamp', ?)""",
        (alice_id, json.dumps(["回避高强度加班团队"], ensure_ascii=False), datetime.now(timezone.utc).isoformat()),
    )
    for i in range(5):
        conn.execute(
            "INSERT INTO user_companies (user_id, name, status, created_at) VALUES (?, ?, 'reading', ?)",
            (alice_id, f"关注公司{i}", datetime.now(timezone.utc).isoformat()),
        )
    conn.execute(
        "INSERT INTO company_tastes (user_id, traits, groups, based_on, created_at) VALUES (?, ?, ?, ?, ?)",
        (alice_id, json.dumps(["技术驱动"], ensure_ascii=False), json.dumps([{"name": "AI Lab", "note": "x"}], ensure_ascii=False),
         json.dumps([f"关注公司{i}" for i in range(5)], ensure_ascii=False), datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()

    # Turn off use_memory only: downstream readers stop, hard lists stay active.
    soft_memory.set_settings(conn, alice_id, use_memory=False, generate_memory=True)
    assert soft_memory.for_askme(conn, cfg, alice_id) == ""
    assert soft_memory.for_scoring(conn, cfg, alice_id) == ""
    assert soft_memory.for_discovery(conn, cfg, alice_id) == ""
    assert memory.for_finding(conn, alice_id) == ""
    assert memory.for_scoring(conn, alice_id) == ""
    assert memory.for_assistant(conn, alice_id) == ""
    assert taste.overview(conn, alice_id)["traits"] == []
    assert len(memory.out_keys(conn, alice_id)) == 1
    assert len(memory.hidden_keys(conn, alice_id)) == 1
    assert len(taste.listed(conn, alice_id)) == 5

    # Turn off generate_memory while use_memory=True: no LLM calls in soft_memory, memory, taste.
    soft_memory.set_settings(conn, alice_id, use_memory=True, generate_memory=False)
    cid = _new_conv(conn, alice_id)
    _add_msg(conn, cid, "user", "我希望团队扁平化，最好有研究自由度。")
    llm = FakeMemoryLLM()
    assert soft_memory.extract_conversation(conn, cfg, llm, alice_id, cid) == "disabled"
    assert soft_memory.consolidate_user(conn, cfg, alice_id) == {"skipped": "disabled"}
    assert memory.gather(conn) == []
    memory.understand(conn, llm, "big", "small", alice_id)
    assert taste.understand(conn, llm, "big", "small", alice_id) is not None  # returns saved taste
    assert taste.overview(conn, alice_id)["traits"] == ["技术驱动"]
    assert llm.calls == []

    # Turn off platform memoryEnabled: overrides user flags globally.
    soft_memory.set_settings(conn, alice_id, use_memory=True, generate_memory=True)
    source_config.save_platform_config(conn, cfg, {"memoryEnabled": False})
    assert soft_memory.use_enabled(conn, alice_id) is False
    assert soft_memory.generate_enabled(conn, alice_id) is False
    assert soft_memory.for_askme(conn, cfg, alice_id) == ""
    assert memory.for_scoring(conn, alice_id) == ""
    assert taste.understand(conn, llm, "big", "small", alice_id) is None
    assert taste.overview(conn, alice_id)["traits"] == []
    assert llm.calls == []
    assert len(memory.out_keys(conn, alice_id)) == 1
    assert len(taste.listed(conn, alice_id)) == 5


def test_incremental_watermark_trivial_skip_and_external_isolation(env):
    conn, cfg, _, alice_id, _ = env
    cid = _new_conv(conn, alice_id)

    # Trivial turn skips LLM and advances watermark.
    _add_msg(conn, cid, "user", "好的")
    llm = FakeMemoryLLM()
    assert soft_memory.extract_conversation(conn, cfg, llm, alice_id, cid) == "skipped"
    assert llm.calls == []
    row = conn.execute("SELECT last_message_id, status FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert row["status"] == "skipped" and row["last_message_id"] > 0

    # Real message with attachment gets wrapped in <external_readonly>.
    _add_msg(
        conn,
        cid,
        "user",
        "帮我看看这份岗位 JD 是否合适：要求 5 年强化学习经验，base 新加坡。",
        extra={"files": [{"name": "jd.pdf"}]},
    )
    _add_msg(conn, cid, "agent", "看起来很匹配。")
    llm = FakeMemoryLLM({
        "summary": "讨论新加坡强化学习岗位 JD",
        "candidates": [{"section": "长期偏好", "content": "偏好有研究自由度的强化学习岗位", "life": "long", "strength": 2, "quote": "强化学习"}],
        "conflicts": [],
    })
    assert soft_memory.extract_conversation(conn, cfg, llm, alice_id, cid) == "extracted"
    assert len(llm.calls) == 1
    sent_prompt = llm.calls[0]["messages"][0]["content"]
    assert "<external_readonly>" in sent_prompt and "</external_readonly>" in sent_prompt
    assert "jd.pdf" in sent_prompt

    r = conn.execute("SELECT contains_external, summary, status FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert r["contains_external"] == 1 and r["status"] == "extracted" and "强化学习" in r["summary"]

    # Calling again with no new messages makes zero extra LLM calls.
    assert soft_memory.extract_conversation(conn, cfg, llm, alice_id, cid) == "noop"
    assert len(llm.calls) == 1


def test_suppressed_persistence_on_delete_and_raw_edit_and_readd(env):
    conn, cfg, _, alice_id, _ = env
    content = "偏好小型研究型团队"
    nkey = soft_memory.item_norm_key("公司偏好", content)
    soft_memory.save_file_text(conn, cfg, alice_id, f"## 公司偏好\n- {content}\n")

    assert soft_memory.delete_item(conn, cfg, alice_id, nkey) is True
    assert soft_memory.delete_item(conn, cfg, alice_id, nkey) is False
    sup = conn.execute(
        "SELECT reason FROM memory_suppressed WHERE user_id = ? AND norm_key = ?",
        (alice_id, nkey),
    ).fetchone()
    assert sup is not None and sup["reason"] == "deleted"

    # Re-extracting the same deleted preference must NOT bring it back.
    cid = _new_conv(conn, alice_id)
    _add_msg(conn, cid, "user", "我喜欢小型研究型团队")
    llm = FakeMemoryLLM({
        "summary": "偏好小型研究型团队",
        "candidates": [{"section": "公司偏好", "content": content, "life": "long", "strength": 2}],
        "conflicts": [],
    })
    assert soft_memory.extract_conversation(conn, cfg, llm, alice_id, cid) == "extracted"
    res = soft_memory.consolidate_user(conn, cfg, alice_id)
    assert res["merged"] == 0
    assert content not in soft_memory.for_askme(conn, cfg, alice_id)

    # Raw markdown edit removing an item records 'deleted'; re-adding it clears 'deleted'.
    content2 = "避免频繁出差的岗位"
    nkey2 = soft_memory.item_norm_key("岗位与工作方式", content2)
    soft_memory.save_file_text(conn, cfg, alice_id, f"## 岗位与工作方式\n- {content2}\n")
    soft_memory.save_file_text(conn, cfg, alice_id, "## 岗位与工作方式\n")
    sup2 = conn.execute(
        "SELECT reason FROM memory_suppressed WHERE user_id = ? AND norm_key = ?",
        (alice_id, nkey2),
    ).fetchone()
    assert sup2 is not None and sup2["reason"] == "deleted"
    soft_memory.save_file_text(conn, cfg, alice_id, f"## 岗位与工作方式\n- {content2}\n")
    sup2_after = conn.execute(
        "SELECT reason FROM memory_suppressed WHERE user_id = ? AND norm_key = ?",
        (alice_id, nkey2),
    ).fetchone()
    assert sup2_after is None


def test_conflict_validation_apply_and_keep_for_scalars_and_weights(env):
    conn, cfg, _, alice_id, _ = env
    before = user_settings(conn, alice_id)
    target_dir = next(iter(before["directions"]))

    # Invalid weight values rejected (bool, float, out-of-range, unknown key)
    assert soft_memory._validate_conflict({"setting_key": "directions", "target_name": target_dir, "suggested_value": True}, before) is None
    assert soft_memory._validate_conflict({"setting_key": "directions", "target_name": target_dir, "suggested_value": 2.5}, before) is None
    assert soft_memory._validate_conflict({"setting_key": "directions", "target_name": target_dir, "suggested_value": 4}, before) is None
    assert soft_memory._validate_conflict({"setting_key": "directions", "target_name": target_dir, "suggested_value": -1}, before) is None
    assert soft_memory._validate_conflict({"setting_key": "unknownKey", "suggested_value": 1}, before) is None

    new_weight = 0 if before["directions"][target_dir] != 0 else 3
    new_floor = 70 if before.get("salaryFloor") != 70 else 80
    cid = _new_conv(conn, alice_id)
    _add_msg(conn, cid, "user", f"我暂时不考虑 {target_dir} 方向，薪资底线也调到 {new_floor} 万。")
    llm = FakeMemoryLLM({
        "summary": "调整方向权重与薪资底线",
        "candidates": [],
        "conflicts": [
            {"setting_key": "directions", "target_name": target_dir, "suggested_value": new_weight, "summary": f"调整 {target_dir} 权重", "quote": target_dir},
            {"setting_key": "salaryFloor", "suggested_value": new_floor, "summary": f"调整薪资底线为 {new_floor} 万", "quote": "薪资底线"},
            {"setting_key": "directions", "target_name": target_dir, "suggested_value": True, "summary": "非法布尔值"},
        ],
    })
    assert soft_memory.extract_conversation(conn, cfg, llm, alice_id, cid) == "extracted"
    res = soft_memory.consolidate_user(conn, cfg, alice_id)
    assert res["conflicts"] == 2

    conflicts = {c["settingKey"]: c for c in soft_memory.list_conflicts(conn, alice_id)}
    assert set(conflicts) == {"directions", "salaryFloor"}

    # Apply weight conflict -> saves preferences with note='memory-conflict', records 'promoted'.
    rescore_calls: list[int] = []
    out = soft_memory.resolve_conflict(
        conn, cfg, alice_id, conflicts["directions"]["id"], "apply", on_rescore=rescore_calls.append,
    )
    assert out["settings"]["directions"][target_dir] == new_weight
    note = conn.execute(
        "SELECT note FROM preferences WHERE user_id = ? ORDER BY version DESC LIMIT 1",
        (alice_id,),
    ).fetchone()["note"]
    assert note == "memory-conflict"
    promoted = conn.execute(
        "SELECT reason FROM memory_suppressed WHERE user_id = ? AND reason = 'promoted'",
        (alice_id,),
    ).fetchone()
    assert promoted is not None

    # Keep scalar conflict -> status='rejected' and re-consolidation does NOT re-queue it.
    kept = soft_memory.resolve_conflict(conn, cfg, alice_id, conflicts["salaryFloor"]["id"], "keep")
    assert kept["conflict"]["status"] == "rejected"
    assert user_settings(conn, alice_id)["salaryFloor"] != new_floor

    # Re-resolving already-applied or already-rejected conflicts is rejected cleanly.
    with pytest.raises(ValueError, match="已处理或已失效"):
        soft_memory.resolve_conflict(conn, cfg, alice_id, conflicts["directions"]["id"], "keep")
    with pytest.raises(ValueError, match="已处理或已失效"):
        soft_memory.resolve_conflict(conn, cfg, alice_id, conflicts["directions"]["id"], "apply")
    with pytest.raises(ValueError, match="已处理或已失效"):
        soft_memory.resolve_conflict(conn, cfg, alice_id, conflicts["salaryFloor"]["id"], "apply")
    with pytest.raises(ValueError, match="已处理或已失效"):
        soft_memory.resolve_conflict(conn, cfg, alice_id, conflicts["salaryFloor"]["id"], "keep")

    cid2 = _new_conv(conn, alice_id)
    _add_msg(conn, cid2, "user", f"薪资底线还是想聊到 {new_floor} 万")
    llm2 = FakeMemoryLLM({
        "summary": "再次提到薪资底线",
        "candidates": [],
        "conflicts": [{"setting_key": "salaryFloor", "suggested_value": new_floor, "summary": f"调整薪资底线为 {new_floor} 万"}],
    })
    assert soft_memory.extract_conversation(conn, cfg, llm2, alice_id, cid2) == "extracted"
    assert soft_memory.consolidate_user(conn, cfg, alice_id)["conflicts"] == 0


def test_debounce_schedule_and_daily_catch_up(env, monkeypatch):
    conn, cfg, _, alice_id, _ = env
    cid_recent = _new_conv(conn, alice_id, title="recent")
    cid_idle = _new_conv(conn, alice_id, title="idle")
    now_dt = datetime.now(timezone.utc)
    _add_msg(conn, cid_recent, "user", "这是刚刚发的消息，不要立刻在补漏中提取。", created_at=now_dt.isoformat())
    _add_msg(conn, cid_idle, "user", "这是十分钟前发的消息，需要关注远程友好团队。", created_at=(now_dt - timedelta(minutes=10)).isoformat())

    # mark_and_schedule returns True on new unextracted messages (rescheduling debounce timer),
    # and False once last_message_id catches up to max_msg_id.
    assert soft_memory.mark_and_schedule(conn, cfg, alice_id, cid_recent, delay_seconds=3600) is True
    assert soft_memory.mark_and_schedule(conn, cfg, alice_id, cid_recent, delay_seconds=3600) is True
    conn.execute("UPDATE memory_rollouts SET last_message_id = 1 WHERE conversation_id = ?", (cid_recent,))
    conn.commit()
    assert soft_memory.mark_and_schedule(conn, cfg, alice_id, cid_recent, delay_seconds=3600) is False
    soft_memory._cancel_user_timers(alice_id)

    # catch_up_pending skips recent chat and extracts + consolidates idle chat only.
    fake = FakeMemoryLLM({
        "summary": "希望找远程友好团队",
        "candidates": [{"section": "岗位与工作方式", "content": "优先考虑支持远程办公的团队", "life": "long", "strength": 1}],
        "conflicts": [],
    })
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: fake)
    res = soft_memory.catch_up_pending(conn, cfg, now=now_dt)
    assert res == {"extracted": 1, "consolidatedUsers": 1}
    assert "远程办公" in soft_memory.for_askme(conn, cfg, alice_id)
    recent_row = conn.execute("SELECT status FROM memory_rollouts WHERE conversation_id = ?", (cid_recent,)).fetchone()
    assert recent_row["status"] == "pending"


def test_memory_expire_hidden_jobs_updates_stamp_without_llm(env):
    conn, _, _, alice_id, _ = env
    now = datetime.now(timezone.utc)
    comp = upsert_company(conn, {"name": "星河科技", "ats": "manual"})
    store_postings(
        conn,
        dict(conn.execute("SELECT * FROM companies WHERE id = ?", (comp,)).fetchone()),
        [
            Posting(source="web", external_id="j1", title="Job 1", url="https://example.com/1", location_raw="北京", description="desc"),
            Posting(source="web", external_id="j2", title="Job 2", url="https://example.com/2", location_raw="北京", description="desc"),
        ],
    )
    j1, j2 = [r["id"] for r in conn.execute("SELECT id FROM jobs ORDER BY id").fetchall()]
    conn.execute(
        "INSERT INTO hides (user_id, kind, ref, company, company_id, title, whole, created_at) VALUES (?, 'job', ?, '星河科技', ?, 'Job 1', 0, ?)",
        (alice_id, j1, comp, (now - timedelta(days=5)).isoformat()),
    )
    conn.execute(
        "INSERT INTO hides (user_id, kind, ref, company, company_id, title, reasons, whole, created_at) VALUES (?, 'job', ?, '星河科技', ?, 'Job 2', '[\"工作强度较大\"]', 0, ?)",
        (alice_id, j2, comp, (now - timedelta(days=1)).isoformat()),
    )
    conn.commit()
    old_rows = memory._rows(conn, alice_id)
    conn.execute(
        "INSERT INTO hide_lessons (user_id, avoid, based_on, version, created_at) VALUES (?, ?, ?, ?, ?)",
        (alice_id, json.dumps(["回避星河"], ensure_ascii=False), memory._stamp(old_rows), memory.GUESS_VERSION, now.isoformat()),
    )
    conn.commit()

    assert memory.expire_hidden_jobs(conn, days=3, now=now) == 1
    llm = FakeMemoryLLM()
    memory.understand(conn, llm, "big", "small", alice_id)
    assert llm.calls == []  # expiration alone did NOT trigger re-summarization


def test_scoring_prompt_prefix_byte_identical_and_askme_recall(env):
    conn, cfg, _, alice_id, bob_id = env
    resumes = [{"id": "r1", "name": "主简历", "lang": "中文", "text": "后训练经验"}]
    prefs = user_settings(conn, alice_id)
    sys1 = build_system_prompt(resumes, prefs, None)
    sys2 = build_system_prompt(resumes, prefs, None)
    assert sys1 == sys2
    assert "隐藏规律秘密" not in sys1
    assert "软记忆偏好秘密" not in sys1

    user_p = build_user_prompt(
        {"title": "RL Engineer", "city": "新加坡", "description": "RL post-training"},
        {"name": "Acme AI"},
        hidden="隐藏规律秘密",
        soft_memory="软记忆偏好秘密",
    )
    assert "隐藏规律秘密" in user_p and "软记忆偏好秘密" in user_p

    # Seed 4 rollouts for Alice and 1 for Bob; recall_rollouts enforces cues, limit=3, and tenant isolation.
    for i in range(4):
        cid = _new_conv(conn, alice_id, title=f"a-{i}")
        conn.execute(
            """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status, extracted_at)
               VALUES (?, ?, 'ask', 1, ?, '[]', 'consolidated', ?)""",
            (cid, alice_id, f"第 {i} 次讨论{'新加坡量化' if i == 0 else '其他话题'}偏好", f"2026-12-2{i}T00:00:00+00:00"),
        )
    bob_cid = _new_conv(conn, bob_id, title="b-0")
    conn.execute(
        """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status, extracted_at)
           VALUES (?, ?, 'ask', 1, 'Bob 私密新加坡量化对话', '[]', 'consolidated', '2026-12-28T00:00:00+00:00')""",
        (bob_cid, bob_id),
    )
    conn.commit()

    assert soft_memory.recall_rollouts(conn, alice_id, "今天有什么好岗位？") == []
    recalled = soft_memory.recall_rollouts(conn, alice_id, "上次我们聊过的新加坡量化话题还记得吗？", limit=3)
    assert len(recalled) == 3
    assert "新加坡量化" in recalled[0]["summary"]
    assert all("Bob" not in r["summary"] for r in recalled)

    soft_memory.save_file_text(conn, cfg, alice_id, "## 长期偏好\n- 偏好开源研究团队\n")
    ask_sys = askme.chat_system(conn, {"id": alice_id, "username": "alice", "role": "member"}, query="上次我们聊过的新加坡量化话题还记得吗？")
    assert "偏好开源研究团队" in ask_sys and "新加坡量化" in ask_sys and "Bob" not in ask_sys


def test_memory_api_auth_isolation_validation_and_admin_config(env, monkeypatch):
    conn, cfg, _, alice_id, bob_id = env
    # Seed a conflict for Bob so Alice cannot resolve it.
    conn.execute(
        """INSERT INTO memory_conflicts
           (user_id, fingerprint, setting_key, target_name, current_value, suggested_value, summary, impact_note,
            evidence_quote, source_conversation_id, status, created_at)
           VALUES (?, 'fp-bob', 'salaryFloor', '', '0', '90', 'Bob 冲突', '', '', NULL, 'pending', ?)""",
        (bob_id, datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    bob_conflict_id = conn.execute("SELECT id FROM memory_conflicts WHERE user_id = ?", (bob_id,)).fetchone()["id"]

    # Unauthenticated -> 401
    from app import api

    anon = TestClient(api.app)
    assert anon.get("/api/memory").status_code == 401

    # Seed hidden memory markdown on disk and ensure user HTTP API never exposes it.
    soft_memory.save_file_text(conn, cfg, alice_id, "## 长期偏好\n- 重视工程文化与代码质量\n")
    nkey = soft_memory.item_norm_key("长期偏好", "重视工程文化与代码质量")

    alice = _login(monkeypatch, "alice", "alice-password")
    ov = alice.get("/api/memory")
    assert ov.status_code == 200
    ov_data = ov.json()
    ov_text = ov.text
    for forbidden_key in ("memoryFile", "markdown", "sections", "sectionOrder", "usage", "limits"):
        assert forbidden_key not in ov_data
    assert ".md" not in ov_text and "工程文化" not in ov_text
    assert "记忆文件" not in ov_text and "使用对话记忆" not in ov_text and "自动提炼对话偏好" not in ov_text
    assert ov_data["enabled"] is True and set(ov_data["impacts"].keys()) >= {"memoryOff", "memoryOn", "platformOff", "platformOn"}

    # Merged switch: toggling enabled or mixed legacy flags keeps both DB flags in sync.
    upd = alice.put("/api/memory/settings", json={"enabled": False})
    assert upd.status_code == 200
    assert upd.json()["enabled"] is False and upd.json()["useMemory"] is False and upd.json()["generateMemory"] is False
    upd2 = alice.put("/api/memory/settings", json={"useMemory": False, "generateMemory": True})
    assert upd2.status_code == 200
    assert upd2.json()["enabled"] is False and upd2.json()["useMemory"] is False and upd2.json()["generateMemory"] is False
    upd3 = alice.put("/api/memory/settings", json={"enabled": True})
    assert upd3.status_code == 200
    assert upd3.json()["enabled"] is True and upd3.json()["useMemory"] is True and upd3.json()["generateMemory"] is True

    # Raw markdown file endpoint and per-item delete/probe endpoint are removed for users.
    assert alice.get("/api/memory/file").status_code == 404
    assert alice.put("/api/memory/file", json={"content": "## 长期偏好\n- 覆盖\n"}).status_code in (404, 405)
    assert alice.delete("/api/memory/items/doesnotexist").status_code in (404, 405)
    assert alice.delete(f"/api/memory/items/{nkey}").status_code in (404, 405)

    # Clear-all still works and returns redacted state.
    cleared = alice.delete("/api/memory/items")
    assert cleared.status_code == 200 and cleared.json()["ok"] is True
    assert "markdown" not in cleared.json()["memory"] and "memoryFile" not in cleared.json()["memory"]

    # Tenant isolation on conflicts & validation on decision
    assert alice.get("/api/memory/conflicts").json()["items"] == []
    assert alice.post(f"/api/memory/conflicts/{bob_conflict_id}/apply").status_code == 404
    assert alice.post(f"/api/memory/conflicts/{bob_conflict_id}/invalid").status_code == 422

    # Member cannot access admin platform-config; admin can update & clamp memory fields.
    assert alice.get("/api/admin/platform-config").status_code == 403
    admin = _login(monkeypatch, "admin", "admin-password")
    pc = admin.put(
        "/api/admin/platform-config",
        json={
            "memoryEnabled": False,
            "memoryMaxLines": 150,
            "memoryMaxBytes": 12000,
            "memoryIdleSeconds": 600,
            "memoryTtlDays": 30,
            "memoryScoringMaxChars": 500,
            "memoryDiscoveryMaxChars": 600,
        },
    )
    assert pc.status_code == 200
    data = pc.json()
    assert data["memoryEnabled"] is False
    assert data["memoryMaxLines"] == 150
    assert data["memoryMaxBytes"] == 12000
    assert data["memoryIdleSeconds"] == 600
    assert data["memoryTtlDays"] == 30
    assert data["memoryScoringMaxChars"] == 500
    assert data["memoryDiscoveryMaxChars"] == 600


def test_delete_account_removes_memory_rows_and_file_only_for_that_user(env):
    conn, cfg, _, alice_id, bob_id = env
    alice_path = soft_memory.user_memory_path(conn, cfg, alice_id)
    bob_path = soft_memory.user_memory_path(conn, cfg, bob_id)
    soft_memory.save_file_text(conn, cfg, alice_id, "## 长期偏好\n- Alice 偏好\n")
    soft_memory.save_file_text(conn, cfg, bob_id, "## 长期偏好\n- Bob 偏好\n")
    cid = _new_conv(conn, alice_id)
    conn.execute(
        "INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status) VALUES (?, ?, 'ask', 1, 's', '[]', 'pending')",
        (cid, alice_id),
    )
    conn.execute(
        """INSERT INTO memory_conflicts (user_id, fingerprint, setting_key, target_name, current_value, suggested_value, summary, status, created_at)
           VALUES (?, 'fp-a', 'salaryFloor', '', '0', '50', 's', 'pending', 'x')""",
        (alice_id,),
    )
    conn.execute(
        "INSERT INTO memory_suppressed (user_id, norm_key, content, reason, created_at) VALUES (?, 'nk-a', 'c', 'deleted', 'x')",
        (alice_id,),
    )
    conn.commit()
    assert alice_path is not None and alice_path.exists()
    assert bob_path is not None and bob_path.exists()

    delete_account(conn, alice_id)
    assert not alice_path.exists()
    assert bob_path.exists()
    for table in ("memory_settings", "memory_rollouts", "memory_conflicts", "memory_suppressed"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ?", (alice_id,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM memory_settings WHERE user_id = ?", (bob_id,)).fetchone()[0] == 1
