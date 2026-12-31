"""Batch 4 tests for behavior memory consumers: Ask Me static prefix, scoring caps/staticness, discovery exploration."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app import askme, behavior_memory, db, discovery, scoring, soft_memory
from app.auth import create_user
from app.collectors import Posting
from app.config import load_settings
from app.pipeline import store_postings, upsert_company
from app.prefs import default_settings
from app.userprefs import save_resume, user_settings


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "consumers.db"
    monkeypatch.setenv("APP_DB", str(db_path))
    monkeypatch.setenv("GLM_API_KEY", "test-glm-key")
    conn = db.connect(db_path)
    cfg = load_settings()
    alice_id = create_user(conn, "alice", "alice-password")
    bob_id = create_user(conn, "bob", "bob-password")
    db.save_preferences(conn, {**default_settings(), "cities": {"北京": True, "新加坡": True}}, "test", alice_id)
    db.save_preferences(conn, {**default_settings(), "cities": {"北京": True, "新加坡": True}}, "test", bob_id)
    save_resume(conn, alice_id, "RL researcher")
    save_resume(conn, bob_id, "RL researcher")
    yield conn, cfg, alice_id, bob_id
    behavior_memory.cancel_user_timer(alice_id)
    soft_memory._cancel_user_timers(alice_id)
    conn.close()


def test_for_scoring_filters_diverged_orders_by_priority_and_caps_800(env):
    conn, cfg, alice_id, _ = env
    today = datetime.now(timezone.utc).date().isoformat()
    md = "\n".join([
        "## 公司偏好",
        f"- 偏离条目不应出现（确认 5 次，近期行为偏离，{today}）",
        f"- [行为观察] 隐性观察偏好甲（观察 8 次，{today}）",
        f"- 普通口头偏好（确认 1 次，{today}）",
        f"- 口头高频偏好（确认 4 次，{today}）",
        f"- 行为印证偏好（确认 2 次，行为印证，{today}）",
        "## 岗位与工作方式",
        *[f"- 普通补充条目{i:02d}，关注技术深度与工程质量以及清晰目标（确认 1 次，{today}）" for i in range(40)],
    ])
    soft_memory.save_file_text(conn, cfg, alice_id, md)

    out = soft_memory.for_scoring(conn, cfg, alice_id)
    assert len(out) <= 800
    assert "偏离条目不应出现" not in out
    assert out.index("行为印证偏好") < out.index("口头高频偏好") < out.index("普通口头偏好")


def test_scoring_system_prompt_is_static_and_behavior_sync_never_rescores(env, monkeypatch):
    conn, cfg, alice_id, bob_id = env
    today = datetime.now(timezone.utc).date().isoformat()
    resumes = [{"id": "r1", "name": "主简历", "lang": "中文", "text": "后训练经验"}]
    prefs = user_settings(conn, alice_id)

    sys_before = scoring.build_system_prompt(resumes, prefs, None)
    soft_memory.save_file_text(conn, cfg, alice_id, f"## 公司偏好\n- [行为观察] 倾向开源团队（观察 6 次，{today}）\n")
    sys_after_mem = scoring.build_system_prompt(resumes, prefs, None)
    soft_memory.set_settings(conn, alice_id, enabled=False)
    sys_off = scoring.build_system_prompt(resumes, prefs, None)

    assert sys_before == sys_after_mem == sys_off
    assert "+1–3" in sys_before
    assert "+1–4" in sys_before
    assert "绝不突破硬性条件" in sys_before

    # Seed scored job for alice; running behavior_memory.sync_user MUST keep scored_hash intact (no rescore!).
    soft_memory.set_settings(conn, alice_id, enabled=True)
    comp_id = upsert_company(conn, {"name": "KeepHashCo", "ats": "manual", "company_type": "开源公司"})
    comp = dict(conn.execute("SELECT * FROM companies WHERE id = ?", (comp_id,)).fetchone())
    store_postings(conn, comp, [Posting(source="web", external_id="kh-1", title="RL", url="https://example.com/1", location_raw="新加坡", description="d")])
    jid = int(conn.execute("SELECT id FROM jobs WHERE external_id = 'kh-1'").fetchone()["id"])
    conn.execute("INSERT INTO user_jobs (user_id, job_id, filter_reason, scored_hash) VALUES (?, ?, NULL, 'kept-hash')", (alice_id, jid))
    conn.commit()

    monkeypatch.setattr(behavior_memory, "GLMClient", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no llm")))
    now_dt = datetime.now(timezone.utc)
    for i in range(6):
        conn.execute(
            """INSERT INTO company_suggestions (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["新加坡"]', '开源公司', 'w', '[]', 1, 'model', 'added', ?, ?, ?, ?)""",
            (alice_id, f"O{i}", f"o{i}", (now_dt - timedelta(days=2)).isoformat(), (now_dt - timedelta(days=2)).isoformat(), 1 + (i % 2), f"T{i % 2}"),
        )
    conn.commit()
    behavior_memory.sync_user(conn, cfg, alice_id, now=now_dt)
    assert conn.execute("SELECT scored_hash FROM user_jobs WHERE user_id = ? AND job_id = ?", (alice_id, jid)).fetchone()["scored_hash"] == "kept-hash"
    assert bob_id != alice_id


def test_for_discovery_filters_diverged_limits_implicit_to_2_and_prompts_have_exploration(env):
    conn, cfg, alice_id, _ = env
    today = datetime.now(timezone.utc).date().isoformat()
    md = "\n".join([
        "## 公司偏好",
        f"- 偏离公司偏好（确认 3 次，近期行为偏离，{today}）",
        f"- 已印证研究氛围（确认 2 次，行为印证，{today}）",
        f"- [行为观察] 观察项一（观察 6 次，{today}）",
        f"- [行为观察] 观察项二（观察 5 次，{today}）",
        f"- [行为观察] 观察项三（观察 4 次，{today}）",
        f"- [行为观察] 观察项四（观察 3 次，{today}）",
        "## 岗位与工作方式",
        f"- 仅岗位偏好不应进公司发现（确认 5 次，{today}）",
    ])
    soft_memory.save_file_text(conn, cfg, alice_id, md)

    out = soft_memory.for_discovery(conn, cfg, alice_id)
    assert len(out) <= 800
    assert "偏离公司偏好" not in out
    assert "仅岗位偏好不应进公司发现" not in out
    assert out.count("[行为观察]") == 2
    assert out.index("已印证研究氛围") < out.index("[行为观察]")

    # Verify both brainstorm() and alike() prompts include 20%–30% exploration quota and omit diverged entries.
    prompts: list[str] = []

    class CaptureLLM:
        def chat_json(self, *, purpose, model, messages, **kw):
            prompts.append(messages[-1]["content"])
            return {"companies": []}

    finder = discovery.Discovery(conn, None, CaptureLLM(), None, "m", "fb")
    avoid = f"求职者偏好记忆（参考）：\n{out}"
    finder.brainstorm(["新加坡"], ["后训练"], ["Known"], ["模型公司"], "RL", avoid=avoid)
    finder.alike({"name": "前沿模型", "alike": "做基础模型", "members": ["A"]}, ["研究型"], ["新加坡"], ["后训练"], ["Known"], ["模型公司"], "RL", avoid=avoid)
    assert len(prompts) == 2
    for p in prompts:
        assert "20%–30%" in p
        assert "70%–80%" in p
        assert "探索名额" in p
        assert "偏离公司偏好" not in p


def test_askme_chat_system_static_prefix_guides_behavior_tags_without_dynamic_name(env):
    conn, cfg, alice_id, _ = env
    user = {"id": alice_id, "username": "alice", "nickname": "UNIQUE_NAME_XYZ"}
    sys_prompt = askme.chat_system(conn, user, query="你好")
    idx_about = sys_prompt.index("## 关于 UNIQUE_NAME_XYZ")
    static_prefix = sys_prompt[:idx_about]
    assert "UNIQUE_NAME_XYZ" not in static_prefix
    assert "行为印证" in static_prefix
    assert "[行为观察]" in static_prefix
    assert "近期行为偏离" in static_prefix
    assert "核实" in static_prefix
    assert "以用户当前消息为准" in static_prefix
