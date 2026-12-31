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


def test_memory_rollouts_new_columns_and_legacy_migration(tmp_path):
    fresh = db.connect(tmp_path / "fresh.db")
    try:
        cols = {r[1]: r for r in fresh.execute("PRAGMA table_info(memory_rollouts)")}
        assert {"fail_count", "next_retry_at", "failed_msg_id"} <= set(cols)
        assert cols["fail_count"][4] == "0"
    finally:
        fresh.close()

    legacy_path = tmp_path / "legacy_mem.db"
    raw = sqlite3.connect(legacy_path)
    raw.executescript(
        """
        CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
                                    title TEXT, session_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE memory_rollouts (
          conversation_id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
          last_message_id INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL DEFAULT '',
          candidates TEXT NOT NULL DEFAULT '[]', contains_external INTEGER NOT NULL DEFAULT 0,
          status TEXT NOT NULL DEFAULT 'pending', lease_until TEXT, error_note TEXT,
          extracted_at TEXT, consolidated_at TEXT
        );
        INSERT INTO conversations VALUES (1, 1, 'interview', 't', NULL, '2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00');
        INSERT INTO memory_rollouts VALUES (1, 1, 'interview', 0, '', '[]', 0, 'failed', NULL, 'old err', NULL, NULL);
        """
    )
    raw.commit()
    raw.close()

    c1 = db.connect(legacy_path)
    c1.close()
    c2 = db.connect(legacy_path)
    try:
        row = c2.execute("SELECT status, fail_count, next_retry_at, failed_msg_id FROM memory_rollouts WHERE conversation_id = 1").fetchone()
        assert (row["status"], row["fail_count"], row["next_retry_at"], row["failed_msg_id"]) == ("failed", 0, None, None)
    finally:
        c2.close()


def test_extract_1301_blocks_without_fallback_and_recovers_on_new_message(env, monkeypatch):
    from dataclasses import replace
    from app.llm import LLMError

    conn, cfg, _, alice_id, _ = env
    cfg_two = replace(cfg, memory_model="glm-5.3-flash", analysis_fallback_model="glm-5.3-flashx")
    base_dt = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)
    cid = _new_conv(conn, alice_id, kind="interview")
    m1 = _add_msg(conn, cid, "user", "触发拦截的旧文本SECRET_BODY", created_at=(base_dt - timedelta(days=3)).isoformat())

    refused = LLMError("HTTP 400: code=1301", status_code=400, error_code="1301", retryable=False)
    llm = FakeMemoryLLM(refused)
    assert soft_memory.extract_conversation(conn, cfg_two, llm, alice_id, cid, now=base_dt) == "blocked"
    assert len(llm.calls) == 1 and llm.calls[0]["model"] == "glm-5.3-flash"
    row = conn.execute("SELECT * FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert row["status"] == "blocked"
    assert row["last_message_id"] == m1
    assert row["error_note"] == "LLMError:http_400:code_1301"
    assert "SECRET_BODY" not in row["error_note"]
    assert row["fail_count"] == 0 and row["next_retry_at"] is None and row["failed_msg_id"] is None

    # Repeated daily catch_up_pending calls make zero LLM calls.
    no_call_llm = FakeMemoryLLM()
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: no_call_llm)
    assert soft_memory.catch_up_pending(conn, cfg_two, now=base_dt + timedelta(days=1)) == {"extracted": 0, "consolidatedUsers": 0}
    assert soft_memory.catch_up_pending(conn, cfg_two, now=base_dt + timedelta(days=2)) == {"extracted": 0, "consolidatedUsers": 0}
    assert no_call_llm.calls == []

    # Adding a new message unblocks extraction and sends ONLY the new message (not m1).
    m2 = _add_msg(conn, cid, "user", "希望优先去新加坡研究团队", created_at=(base_dt + timedelta(days=2, minutes=1)).isoformat())
    assert soft_memory.mark_and_schedule(conn, cfg_two, alice_id, cid, delay_seconds=3600) is True
    soft_memory._cancel_user_timers(alice_id)
    ok_llm = FakeMemoryLLM({"summary": "偏好新加坡", "candidates": [{"section": "长期偏好", "content": "优先去新加坡研究团队", "life": "long", "strength": 2}], "conflicts": []})
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: ok_llm)
    res = soft_memory.catch_up_pending(conn, cfg_two, now=base_dt + timedelta(days=3))
    assert res == {"extracted": 1, "consolidatedUsers": 1}
    assert len(ok_llm.calls) == 1
    sent = ok_llm.calls[0]["messages"][0]["content"]
    assert "SECRET_BODY" not in sent and "新加坡研究团队" in sent
    row2 = conn.execute("SELECT status, last_message_id, error_note, fail_count, next_retry_at, failed_msg_id FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert row2["status"] == "consolidated" and row2["last_message_id"] == m2
    assert row2["error_note"] is None and row2["fail_count"] == 0 and row2["next_retry_at"] is None and row2["failed_msg_id"] is None


@pytest.mark.parametrize("status_code", [400, 422])
def test_extract_non_1301_client_error_pauses_at_msg_id_without_advancing_watermark(env, monkeypatch, status_code):
    from dataclasses import replace
    from app.llm import LLMError

    conn, cfg, _, alice_id, _ = env
    cfg_two = replace(cfg, memory_model="glm-5.3-flash", analysis_fallback_model="glm-5.3-flashx")
    base_dt = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)
    cid = _new_conv(conn, alice_id)
    m1 = _add_msg(conn, cid, "user", "测试非法参数文本", created_at=(base_dt - timedelta(hours=1)).isoformat())

    exc = LLMError(f"HTTP {status_code}: code=1210", status_code=status_code, error_code="1210", retryable=False)
    llm = FakeMemoryLLM(exc)
    assert soft_memory.extract_conversation(conn, cfg_two, llm, alice_id, cid, now=base_dt) == "failed"
    assert len(llm.calls) == 1
    row = conn.execute("SELECT status, last_message_id, failed_msg_id, next_retry_at, error_note FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert row["status"] == "failed" and row["last_message_id"] == 0 and row["failed_msg_id"] == m1
    assert row["next_retry_at"] is None and row["error_note"] == f"LLMError:http_{status_code}"

    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: FakeMemoryLLM())
    assert soft_memory.catch_up_pending(conn, cfg_two, now=base_dt + timedelta(days=5)) == {"extracted": 0, "consolidatedUsers": 0}

    _add_msg(conn, cid, "user", "新增一条正常偏好", created_at=(base_dt + timedelta(days=5, minutes=1)).isoformat())
    ok_llm = FakeMemoryLLM({"summary": "ok", "candidates": [], "conflicts": []})
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: ok_llm)
    assert soft_memory.catch_up_pending(conn, cfg_two, now=base_dt + timedelta(days=6)) == {"extracted": 1, "consolidatedUsers": 1}


@pytest.mark.parametrize("status_code", [401, 403])
def test_extract_auth_error_cools_down_without_locking_msg_id(env, monkeypatch, status_code):
    from dataclasses import replace
    from app.llm import LLMError

    conn, cfg, _, alice_id, _ = env
    cfg_two = replace(cfg, memory_model="glm-5.3-flash", analysis_fallback_model="glm-5.3-flashx")
    base_dt = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)
    cid = _new_conv(conn, alice_id)
    _add_msg(conn, cid, "user", "需要保留水位的消息", created_at=(base_dt - timedelta(hours=1)).isoformat())

    exc = LLMError(f"HTTP {status_code}: api_error", status_code=status_code, retryable=False)
    llm = FakeMemoryLLM(exc)
    assert soft_memory.extract_conversation(conn, cfg_two, llm, alice_id, cid, now=base_dt) == "failed"
    assert len(llm.calls) == 1
    row = conn.execute("SELECT status, last_message_id, failed_msg_id, next_retry_at, error_note FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert row["status"] == "failed" and row["last_message_id"] == 0 and row["failed_msg_id"] is None
    assert row["error_note"] == f"LLMError:http_{status_code}"
    assert row["next_retry_at"] is not None

    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: FakeMemoryLLM())
    assert soft_memory.catch_up_pending(conn, cfg_two, now=base_dt + timedelta(minutes=30)) == {"extracted": 0, "consolidatedUsers": 0}

    ok_llm = FakeMemoryLLM({"summary": "恢复", "candidates": [], "conflicts": []})
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: ok_llm)
    assert soft_memory.catch_up_pending(conn, cfg_two, now=base_dt + timedelta(hours=1, seconds=1)) == {"extracted": 1, "consolidatedUsers": 1}


def test_extract_transient_errors_backoff_cap_and_reset_on_new_message(env, monkeypatch):
    from dataclasses import replace
    from app.llm import LLMError, LLMFormatError

    conn, cfg, _, alice_id, _ = env
    cfg_two = replace(cfg, memory_model="glm-5.3-flash", analysis_fallback_model="glm-5.3-flashx")
    base_dt = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)
    cid = _new_conv(conn, alice_id)
    m1 = _add_msg(conn, cid, "user", "瞬时错误重试消息", created_at=(base_dt - timedelta(hours=1)).isoformat())

    # Attempt 1 (timeout -> fallback 429): both models tried, fail_count=1, +1h
    e_timeout = LLMError("重试 3 次仍失败：timeout: ReadTimeout", retryable=True)
    e_429 = LLMError("重试 3 次仍失败：HTTP 429: code=1302", status_code=429, error_code="1302", retryable=True)
    llm1 = FakeMemoryLLM(e_timeout, e_429)
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: llm1)
    assert soft_memory.catch_up_pending(conn, cfg_two, now=base_dt) == {"extracted": 0, "consolidatedUsers": 0}
    assert len(llm1.calls) == 2
    r1 = conn.execute("SELECT fail_count, failed_msg_id, next_retry_at, error_note FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert r1["fail_count"] == 1 and r1["failed_msg_id"] is None and r1["error_note"] == "LLMError:http_429"
    assert r1["next_retry_at"] == soft_memory._utc_iso(base_dt + timedelta(hours=1))

    # Before +1h: skipped
    assert soft_memory.catch_up_pending(conn, cfg_two, now=base_dt + timedelta(minutes=59)) == {"extracted": 0, "consolidatedUsers": 0}

    # Attempt 2 at +1h (503 + LLMFormatError): fail_count=2, +6h
    t2 = base_dt + timedelta(hours=1)
    llm2 = FakeMemoryLLM(LLMError("HTTP 503: api_error", status_code=503, retryable=True), LLMFormatError("bad json", "RAW_MODEL_TEXT"))
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: llm2)
    assert soft_memory.catch_up_pending(conn, cfg_two, now=t2) == {"extracted": 0, "consolidatedUsers": 0}
    r2 = conn.execute("SELECT fail_count, failed_msg_id, next_retry_at, error_note FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert r2["fail_count"] == 2 and r2["failed_msg_id"] is None and r2["error_note"] == "LLMFormatError:format_error"
    assert "RAW_MODEL_TEXT" not in r2["error_note"]
    assert r2["next_retry_at"] == soft_memory._utc_iso(t2 + timedelta(hours=6))

    # Attempt 3 at +7h (500 + timeout): fail_count=3, +24h and paused at failed_msg_id=m1
    t3 = t2 + timedelta(hours=6)
    llm3 = FakeMemoryLLM(LLMError("HTTP 500: api_error", status_code=500, retryable=True), e_timeout)
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: llm3)
    assert soft_memory.catch_up_pending(conn, cfg_two, now=t3) == {"extracted": 0, "consolidatedUsers": 0}
    r3 = conn.execute("SELECT fail_count, failed_msg_id, next_retry_at, error_note FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert r3["fail_count"] == 3 and r3["failed_msg_id"] == m1 and r3["error_note"] == "LLMError:timeout"
    assert r3["next_retry_at"] == soft_memory._utc_iso(t3 + timedelta(hours=24))

    # Even after +24h, paused at m1 -> 0 LLM calls.
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: FakeMemoryLLM())
    assert soft_memory.catch_up_pending(conn, cfg_two, now=t3 + timedelta(days=3)) == {"extracted": 0, "consolidatedUsers": 0}

    # New message resets count and succeeds (or if failing, restarts fail_count at 1).
    _add_msg(conn, cid, "user", "新消息解除暂停", created_at=(t3 + timedelta(days=3, minutes=1)).isoformat())
    llm4 = FakeMemoryLLM(e_timeout, e_timeout)
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: llm4)
    assert soft_memory.catch_up_pending(conn, cfg_two, now=t3 + timedelta(days=4)) == {"extracted": 0, "consolidatedUsers": 0}
    r4 = conn.execute("SELECT fail_count, failed_msg_id FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert r4["fail_count"] == 1 and r4["failed_msg_id"] is None


def test_catch_up_isolates_unexpected_error_and_closes_client(env, monkeypatch):
    conn, cfg, _, alice_id, _ = env
    base_dt = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)
    cid_bad = _new_conv(conn, alice_id, title="bad")
    cid_ok = _new_conv(conn, alice_id, title="ok")
    _add_msg(conn, cid_bad, "user", "会话一异常", created_at=(base_dt - timedelta(hours=1)).isoformat())
    _add_msg(conn, cid_ok, "user", "会话二正常", created_at=(base_dt - timedelta(hours=1)).isoformat())

    closed = []

    class TrackingLLM:
        def __init__(self, settings, c):
            self.user_id = None

        def close(self):
            closed.append(1)

    orig_extract = soft_memory.extract_conversation

    def flaky_extract(c, s, llm, uid, cid, **kw):
        if cid == cid_bad:
            raise RuntimeError("unexpected db glitch")
        return orig_extract(c, s, llm, uid, cid, **kw)

    monkeypatch.setattr(soft_memory, "GLMClient", TrackingLLM)
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: FakeMemoryLLM({"summary": "ok", "candidates": [], "conflicts": []}))
    monkeypatch.setattr(soft_memory, "extract_conversation", flaky_extract)

    res = soft_memory.catch_up_pending(conn, cfg, now=base_dt)
    assert res == {"extracted": 1, "consolidatedUsers": 1}
    assert len(closed) == 2


def test_extract_1301_guards_concurrent_soft_delete(env):
    from app.llm import LLMError
    from tests.test_compaction_db_cleanup import InterceptingConn

    conn, cfg, _, alice_id, _ = env
    db_path = cfg.db_path
    cid = _new_conv(conn, alice_id)
    _add_msg(conn, cid, "user", "并发软删时的1301消息")
    conn.execute(
        """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status)
           VALUES (?, ?, 'chat', 0, '', '[]', 'pending')""",
        (cid, alice_id),
    )
    conn.commit()

    def soft_delete():
        other = sqlite3.connect(db_path)
        try:
            other.execute("UPDATE conversations SET deleted_at = ? WHERE id = ?", (db.now_iso(), cid))
            other.commit()
        finally:
            other.close()

    proxy = InterceptingConn(conn, "SET last_message_id = ?, status = 'blocked'", soft_delete)
    refused = LLMError("HTTP 400: code=1301", status_code=400, error_code="1301", retryable=False)
    assert soft_memory.extract_conversation(proxy, cfg, FakeMemoryLLM(refused), alice_id, cid) == "noop"
    row = conn.execute("SELECT status, last_message_id, error_note FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert row["status"] == "pending" and row["last_message_id"] == 0 and row["error_note"] is None
    assert not conn.in_transaction


def test_mark_and_schedule_guards_blocked_failed_and_cooldown_states(env):
    from app.llm import LLMError

    conn, cfg, _, alice_id, _ = env
    base_dt = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)

    # 1. Orphan user hit 400/1210 -> late agent reply must NOT breach failed_msg_id.
    c1 = _new_conv(conn, alice_id)
    m1 = _add_msg(conn, c1, "user", "非法参数消息", created_at=base_dt.isoformat())
    e400 = LLMError("HTTP 400: code=1210", status_code=400, error_code="1210", retryable=False)
    assert soft_memory.extract_conversation(conn, cfg, FakeMemoryLLM(e400), alice_id, c1, now=base_dt) == "failed"
    _add_msg(conn, c1, "agent", "迟到的回复", created_at=(base_dt + timedelta(seconds=5)).isoformat())
    assert soft_memory.mark_and_schedule(conn, cfg, alice_id, c1, delay_seconds=3600, now=base_dt + timedelta(seconds=10)) is False
    r1 = conn.execute("SELECT status, failed_msg_id FROM memory_rollouts WHERE conversation_id = ?", (c1,)).fetchone()
    assert r1["status"] == "failed" and r1["failed_msg_id"] == m1 and c1 not in soft_memory._timers

    # 2. Orphan user hit 1301 -> late agent reply returns False and never overwrites 'blocked'.
    c2 = _new_conv(conn, alice_id)
    m2 = _add_msg(conn, c2, "user", "敏感孤行消息", created_at=base_dt.isoformat())
    e1301 = LLMError("HTTP 400: code=1301", status_code=400, error_code="1301", retryable=False)
    assert soft_memory.extract_conversation(conn, cfg, FakeMemoryLLM(e1301), alice_id, c2, now=base_dt) == "blocked"
    _add_msg(conn, c2, "agent", "复述敏感回复", created_at=(base_dt + timedelta(seconds=5)).isoformat())
    assert soft_memory.mark_and_schedule(conn, cfg, alice_id, c2, delay_seconds=3600, now=base_dt + timedelta(seconds=10)) is False
    r2 = conn.execute("SELECT status, last_message_id FROM memory_rollouts WHERE conversation_id = ?", (c2,)).fetchone()
    assert r2["status"] == "blocked" and r2["last_message_id"] == m2 and c2 not in soft_memory._timers

    # 3. Transient backoff (fail_count=1, next_retry_at=+1h) -> late agent reply returns False and preserves state.
    c3 = _new_conv(conn, alice_id)
    _add_msg(conn, c3, "user", "瞬态失败消息", created_at=base_dt.isoformat())
    e500 = LLMError("HTTP 500: api_error", status_code=500, retryable=True)
    assert soft_memory.extract_conversation(conn, cfg, FakeMemoryLLM(e500), alice_id, c3, now=base_dt) == "failed"
    retry_before = conn.execute("SELECT next_retry_at, fail_count FROM memory_rollouts WHERE conversation_id = ?", (c3,)).fetchone()
    _add_msg(conn, c3, "agent", "迟到的助手消息", created_at=(base_dt + timedelta(minutes=1)).isoformat())
    assert soft_memory.mark_and_schedule(conn, cfg, alice_id, c3, delay_seconds=3600, now=base_dt + timedelta(minutes=2)) is False
    retry_after = conn.execute("SELECT next_retry_at, fail_count, status FROM memory_rollouts WHERE conversation_id = ?", (c3,)).fetchone()
    assert retry_after["status"] == "failed"
    assert retry_after["next_retry_at"] == retry_before["next_retry_at"]
    assert retry_after["fail_count"] == retry_before["fail_count"] == 1

    # 4. 401/403 cooldown -> even a new user message during 1h cooldown cannot pierce cooldown.
    c4 = _new_conv(conn, alice_id)
    _add_msg(conn, c4, "user", "鉴权失败首条", created_at=base_dt.isoformat())
    e401 = LLMError("HTTP 401: api_error", status_code=401, retryable=False)
    assert soft_memory.extract_conversation(conn, cfg, FakeMemoryLLM(e401), alice_id, c4, now=base_dt) == "failed"
    auth_before = conn.execute("SELECT next_retry_at FROM memory_rollouts WHERE conversation_id = ?", (c4,)).fetchone()["next_retry_at"]
    _add_msg(conn, c4, "user", "冷却期内的新消息", created_at=(base_dt + timedelta(minutes=10)).isoformat())
    assert soft_memory.mark_and_schedule(conn, cfg, alice_id, c4, delay_seconds=3600, now=base_dt + timedelta(minutes=15)) is False
    auth_after = conn.execute("SELECT next_retry_at, status FROM memory_rollouts WHERE conversation_id = ?", (c4,)).fetchone()
    assert auth_after["status"] == "failed" and auth_after["next_retry_at"] == auth_before
    # Once cooldown expires, mark_and_schedule re-enters pending and preserves fail_count.
    assert soft_memory.mark_and_schedule(conn, cfg, alice_id, c4, delay_seconds=3600, now=base_dt + timedelta(hours=1, seconds=1)) is True
    soft_memory._cancel_user_timers(alice_id)
    auth_done = conn.execute("SELECT status, next_retry_at FROM memory_rollouts WHERE conversation_id = ?", (c4,)).fetchone()
    assert auth_done["status"] == "pending" and auth_done["next_retry_at"] is None


@pytest.mark.parametrize("via_mark", [True, False])
def test_blocked_recovery_omits_prev_agent_and_late_agent_echo(env, monkeypatch, via_mark):
    from app.llm import LLMError

    conn, cfg, _, alice_id, _ = env
    base_dt = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)
    cid = _new_conv(conn, alice_id, kind="interview")
    _add_msg(conn, cid, "agent", "PREV_BLOCKED_AGENT", created_at=(base_dt - timedelta(days=3)).isoformat())
    _add_msg(conn, cid, "user", "BLOCKED_USER_TEXT", created_at=(base_dt - timedelta(days=2)).isoformat())
    e1301 = LLMError("HTTP 400: code=1301", status_code=400, error_code="1301", retryable=False)
    assert soft_memory.extract_conversation(conn, cfg, FakeMemoryLLM(e1301), alice_id, cid, now=base_dt) == "blocked"
    # Late agent reply echoing the blocked turn + earlier agent text before last_id.
    _add_msg(conn, cid, "agent", "BLOCKED_AGENT_ECHO", created_at=(base_dt - timedelta(days=1)).isoformat())
    _add_msg(conn, cid, "user", "希望关注东京模型公司", created_at=(base_dt + timedelta(minutes=1)).isoformat())

    if via_mark:
        assert soft_memory.mark_and_schedule(conn, cfg, alice_id, cid, delay_seconds=3600, now=base_dt + timedelta(minutes=2)) is True
        soft_memory._cancel_user_timers(alice_id)
        # Status MUST remain 'blocked' until extract_conversation completes.
        assert conn.execute("SELECT status FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()["status"] == "blocked"

    ok_llm = FakeMemoryLLM({"summary": "偏好东京", "candidates": [], "conflicts": []})
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: ok_llm)
    res = soft_memory.catch_up_pending(conn, cfg, now=base_dt + timedelta(hours=1))
    assert res == {"extracted": 1, "consolidatedUsers": 1}
    assert len(ok_llm.calls) == 1
    sent = ok_llm.calls[0]["messages"][0]["content"]
    assert "PREV_BLOCKED_AGENT" not in sent
    assert "BLOCKED_USER_TEXT" not in sent
    assert "BLOCKED_AGENT_ECHO" not in sent
    assert "东京模型公司" in sent
    assert conn.execute("SELECT status FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()["status"] == "consolidated"


def test_s4_safe_error_note_soft_delete_insert_and_consolidate_isolation(env, monkeypatch):
    from app.llm import LLMError
    from tests.test_compaction_db_cleanup import InterceptingConn

    conn, cfg, _, alice_id, bob_id = env
    base_dt = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)

    # 1. _safe_error_note preserves real status_code on 1301 (e.g. HTTP 200 with code=1301)
    assert soft_memory._safe_error_note(LLMError("HTTP 200: code=1301", status_code=200, error_code="1301")) == "LLMError:http_200:code_1301"
    assert soft_memory._safe_error_note(LLMError("code=1301", status_code=None, error_code="1301")) == "LLMError:http_400:code_1301"

    # 2. mark_and_schedule concurrent soft-delete on INSERT OR IGNORE inserts no orphan row
    cid_del = _new_conv(conn, alice_id)
    _add_msg(conn, cid_del, "user", "并发软删首条消息", created_at=base_dt.isoformat())

    def soft_delete():
        other = sqlite3.connect(cfg.db_path)
        try:
            other.execute("UPDATE conversations SET deleted_at = ? WHERE id = ?", (db.now_iso(), cid_del))
            other.commit()
        finally:
            other.close()

    proxy = InterceptingConn(conn, "INSERT OR IGNORE INTO memory_rollouts", soft_delete)
    assert soft_memory.mark_and_schedule(proxy, cfg, alice_id, cid_del, delay_seconds=3600) is False
    assert conn.execute("SELECT 1 FROM memory_rollouts WHERE conversation_id = ?", (cid_del,)).fetchone() is None
    assert not conn.in_transaction

    # 3. catch_up_pending isolates consolidate_user exceptions per user
    c_alice = _new_conv(conn, alice_id)
    c_bob = _new_conv(conn, bob_id)
    for c in (c_alice, c_bob):
        conn.execute(
            """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status, extracted_at)
               VALUES (?, ?, 'chat', 1, 'sum', '[]', 'extracted', ?)""",
            (c, alice_id if c == c_alice else bob_id, base_dt.isoformat()),
        )
    conn.commit()
    seen_uids = []

    def flaky_consolidate(c, s, uid, now=None):
        seen_uids.append(uid)
        if uid == alice_id:
            raise RuntimeError("alice disk error")
        return {"merged": 0, "conflicts": 0, "dropped": 0}

    monkeypatch.setattr(soft_memory, "consolidate_user", flaky_consolidate)
    out = soft_memory.catch_up_pending(conn, cfg, now=base_dt + timedelta(hours=1))
    assert seen_uids == sorted([alice_id, bob_id])
    assert out == {"extracted": 0, "consolidatedUsers": 1}


def test_n1_transaction_rollback_on_consolidate_and_catch_up_errors(env, monkeypatch):
    conn, cfg, _, alice_id, bob_id = env
    base_dt = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)

    # 1. consolidate_user rolls back pending memory_conflicts when _atomic_write_text fails, then releases lease.
    cid = _new_conv(conn, alice_id)
    conflict_cands = [{
        "kind": "conflict",
        "setting_key": "salaryFloor",
        "target_name": "",
        "suggested_value": 88,
        "summary": "调整薪资底线",
        "quote": "88 万",
    }]
    conn.execute(
        """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status, extracted_at)
           VALUES (?, ?, 'chat', 1, 'sum', ?, 'extracted', ?)""",
        (cid, alice_id, json.dumps(conflict_cands, ensure_ascii=False), base_dt.isoformat()),
    )
    conn.commit()

    orig_write = soft_memory._atomic_write_text

    def boom_write(path, text):
        raise OSError("disk full")

    monkeypatch.setattr(soft_memory, "_atomic_write_text", boom_write)
    with pytest.raises(OSError, match="disk full"):
        soft_memory.consolidate_user(conn, cfg, alice_id, now=base_dt)
    assert conn.execute("SELECT COUNT(*) FROM memory_conflicts").fetchone()[0] == 0
    row = conn.execute("SELECT status, lease_until FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()
    assert row["status"] == "extracted" and row["lease_until"] is None
    assert not conn.in_transaction
    monkeypatch.setattr(soft_memory, "_atomic_write_text", orig_write)

    # 2. _acquire_leases rolls back earlier lease update if a later execute fails.
    cid2 = _new_conv(conn, alice_id)
    conn.execute(
        """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status)
           VALUES (?, ?, 'chat', 1, 'sum', '[]', 'extracted')""",
        (cid2, alice_id),
    )
    conn.commit()
    class SecondFailConn:
        def __init__(self, real):
            self._real = real
            self._n = 0

        def execute(self, sql, *args, **kwargs):
            if "UPDATE memory_rollouts SET lease_until = ?" in sql:
                self._n += 1
                if self._n == 2:
                    raise sqlite3.OperationalError("simulated lock error")
            return self._real.execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._real, name)

    proxy = SecondFailConn(conn)
    with pytest.raises(sqlite3.OperationalError, match="simulated lock error"):
        soft_memory._acquire_leases(proxy, [cid, cid2], base_dt)
    assert not conn.in_transaction
    assert conn.execute("SELECT lease_until FROM memory_rollouts WHERE conversation_id = ?", (cid,)).fetchone()["lease_until"] is None
    assert conn.execute("SELECT lease_until FROM memory_rollouts WHERE conversation_id = ?", (cid2,)).fetchone()["lease_until"] is None

    # 3. catch_up_pending rolls back dirty uncommitted writes in both extract and consolidate error branches.
    c_dirty_ext = _new_conv(conn, alice_id, title="dirty-ext")
    c_clean_ext = _new_conv(conn, bob_id, title="clean-ext")
    _add_msg(conn, c_dirty_ext, "user", "脏事务提取一", created_at=(base_dt - timedelta(hours=1)).isoformat())
    _add_msg(conn, c_clean_ext, "user", "正常提取二", created_at=(base_dt - timedelta(hours=1)).isoformat())
    conn.execute("UPDATE memory_rollouts SET status = 'consolidated' WHERE conversation_id IN (?, ?)", (cid, cid2))
    conn.commit()

    def dirty_extract(c, s, llm, uid, conv_id, **kw):
        if conv_id == c_dirty_ext:
            c.execute(
                """INSERT INTO memory_conflicts
                   (user_id, fingerprint, setting_key, target_name, current_value, suggested_value, summary, status, created_at)
                   VALUES (?, 'fp-dirty-ext', 'salaryFloor', '', '0', '99', 'dirty', 'pending', ?)""",
                (uid, base_dt.isoformat()),
            )
            raise RuntimeError("extract exploded mid-tx")
        assert c.in_transaction is False
        c.commit()
        return "extracted"

    def dirty_consolidate(c, s, uid, now=None):
        if uid == alice_id:
            c.execute(
                """INSERT INTO memory_conflicts
                   (user_id, fingerprint, setting_key, target_name, current_value, suggested_value, summary, status, created_at)
                   VALUES (?, 'fp-dirty-cons', 'salaryFloor', '', '0', '77', 'dirty', 'pending', ?)""",
                (uid, base_dt.isoformat()),
            )
            raise RuntimeError("consolidate exploded mid-tx")
        assert c.in_transaction is False
        c.commit()
        return {"merged": 0, "conflicts": 0, "dropped": 0}

    c_alice_cons = _new_conv(conn, alice_id, title="alice-cons")
    conn.execute(
        """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status, extracted_at)
           VALUES (?, ?, 'chat', 1, 'sum', '[]', 'extracted', ?)""",
        (c_alice_cons, alice_id, base_dt.isoformat()),
    )
    conn.commit()

    monkeypatch.setattr(soft_memory, "extract_conversation", dirty_extract)
    monkeypatch.setattr(soft_memory, "consolidate_user", dirty_consolidate)
    monkeypatch.setattr(soft_memory, "for_user", lambda client, uid: FakeMemoryLLM())

    out = soft_memory.catch_up_pending(conn, cfg, now=base_dt + timedelta(hours=1))
    assert out == {"extracted": 1, "consolidatedUsers": 1}
    assert conn.execute(
        "SELECT COUNT(*) FROM memory_conflicts WHERE fingerprint IN ('fp-dirty-ext', 'fp-dirty-cons')"
    ).fetchone()[0] == 0
    assert not conn.in_transaction
