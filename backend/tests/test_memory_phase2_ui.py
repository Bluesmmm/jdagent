"""Phase 2 Batch 5 tests: non-blocking divergence pacing, snooze/mute APIs, UI & i18n checks."""
from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import behavior_memory, db, soft_memory
from app.auth import Throttle, create_user
from app.config import load_settings
from app.prefs import default_settings
from app.userprefs import save_resume

ROOT = Path(__file__).resolve().parents[2]
APP_JS = ROOT / "prototype_web_demo" / "app.js"
I18N_JS = ROOT / "prototype_web_demo" / "i18n.js"


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "ui.db"
    monkeypatch.setenv("APP_DB", str(db_path))
    monkeypatch.setenv("GLM_API_KEY", "")
    conn = db.connect(db_path)
    cfg = load_settings()
    alice_id = create_user(conn, "alice", "alice-password")
    bob_id = create_user(conn, "bob", "bob-password")
    base_prefs = {
        **default_settings(),
        "cities": {"北京": True, "新加坡": False},
        "companyTypes": {"外包": 3, "AI实验室": 3},
        "directions": {"后端": 3},
    }
    db.save_preferences(conn, base_prefs, "test", alice_id)
    db.save_preferences(conn, {**default_settings(), "cities": {"上海": True}}, "test", bob_id)
    save_resume(conn, alice_id, "Backend engineer with 5 years experience.")
    save_resume(conn, bob_id, "ML engineer.")
    yield conn, cfg, alice_id, bob_id
    for uid in (alice_id, bob_id):
        soft_memory._cancel_user_timers(uid)
        behavior_memory.cancel_user_timer(uid)
    conn.close()


def _login(monkeypatch, name: str, password: str) -> TestClient:
    from app import api

    monkeypatch.setattr(api, "throttle", Throttle())
    client = TestClient(api.app)
    res = client.post("/api/auth/login", json={"username": name, "password": password})
    assert res.status_code == 200
    return client


def _insert_conflict(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    setting_key: str,
    target_name: str,
    current_value,
    suggested_value,
    summary: str,
    source: str = "dialogue",
    evidence_meta: dict | None = None,
    created_at: str | None = None,
    snoozed_until: str | None = None,
) -> int:
    fp = soft_memory._conflict_fingerprint(setting_key, target_name, suggested_value)
    ts = created_at or soft_memory._utc_iso()
    cur = conn.execute(
        """INSERT INTO memory_conflicts
           (user_id, fingerprint, setting_key, target_name, current_value, suggested_value,
            summary, impact_note, evidence_quote, source_conversation_id, status,
            source, evidence_meta, snoozed_until, created_at, resolved_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'pending', ?, ?, ?, ?, NULL)""",
        (
            user_id,
            fp,
            setting_key,
            target_name,
            json.dumps(current_value, ensure_ascii=False),
            json.dumps(suggested_value, ensure_ascii=False),
            summary,
            "重算总分",
            "对话原话" if source == "dialogue" else "",
            source,
            json.dumps(evidence_meta or {}, ensure_ascii=False),
            snoozed_until,
            ts,
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def test_behavior_divergence_queue_cap_and_14_day_pacing(env):
    conn, cfg, alice_id, _ = env
    day1 = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)

    # Insert 3 behavior_divergence conflicts with distinct evidence strengths.
    c_mid = _insert_conflict(
        conn, alice_id,
        setting_key="cities", target_name="",
        current_value={"新加坡": False}, suggested_value={"新加坡": True},
        summary="新加坡建议",
        source="behavior_divergence",
        evidence_meta={
            "distinct_companies": 6, "distinct_batches": 2, "distinct_days": 2,
            "r_hat": 0.78, "r0": 0.50, "samples": ["Sea", "Grab"],
        },
        created_at=soft_memory._utc_iso(day1 - timedelta(hours=3)),
    )
    c_strong = _insert_conflict(
        conn, alice_id,
        setting_key="companyTypes", target_name="外包",
        current_value=3, suggested_value=1,
        summary="外包建议",
        source="behavior_divergence",
        evidence_meta={
            "distinct_companies": 9, "distinct_batches": 3, "distinct_days": 4,
            "targeted_hides": 5, "r_hat": 0.15, "r0": 0.60, "samples": ["Acme", "Beta"],
        },
        created_at=soft_memory._utc_iso(day1 - timedelta(hours=2)),
    )
    c_weak = _insert_conflict(
        conn, alice_id,
        setting_key="directions", target_name="后端",
        current_value=3, suggested_value=1,
        summary="后端建议",
        source="behavior_divergence",
        evidence_meta={
            "distinct_companies": 5, "distinct_batches": 2, "distinct_days": 2,
            "r_hat": 0.24, "r0": 0.55, "samples": ["Gamma"],
        },
        created_at=soft_memory._utc_iso(day1 - timedelta(hours=1)),
    )

    # Day 1: weakest 3rd item is expired (queue cap 2), only strongest #1 is returned.
    first = soft_memory.list_conflicts(conn, alice_id, now=day1)
    assert [c["id"] for c in first] == [c_strong]
    assert first[0]["source"] == "behavior_divergence"
    assert first[0]["evidence_meta"]["distinct_companies"] == 9
    assert first[0]["evidence_meta"]["samples"] == ["Acme", "Beta"]
    assert first[0]["snoozed_until"] is None
    assert conn.execute("SELECT status FROM memory_conflicts WHERE id = ?", (c_weak,)).fetchone()[0] == "expired"
    assert conn.execute("SELECT status FROM memory_conflicts WHERE id = ?", (c_mid,)).fetchone()[0] == "pending"

    # Refresh on same day keeps returning the same shown #1 item, never #2.
    same_day = soft_memory.list_conflicts(conn, alice_id, now=day1 + timedelta(hours=4))
    assert [c["id"] for c in same_day] == [c_strong]

    # Resolve/snooze #1 on day 1 -> 0 behavior_divergence items until 14 days elapse.
    soft_memory.resolve_conflict(conn, cfg, alice_id, c_strong, "snooze", now=day1 + timedelta(hours=5))
    assert soft_memory.list_conflicts(conn, alice_id, now=day1 + timedelta(hours=6)) == []
    assert soft_memory.list_conflicts(conn, alice_id, now=day1 + timedelta(days=13, hours=23)) == []

    # At day 14, #2 is released cleanly.
    day14 = soft_memory.list_conflicts(conn, alice_id, now=day1 + timedelta(days=14))
    assert [c["id"] for c in day14] == [c_mid]


def test_snooze_30_days_for_behavior_and_dialogue_conflicts(env, monkeypatch):
    conn, cfg, alice_id, _ = env
    t0 = datetime(2026, 5, 10, 9, 0, tzinfo=timezone.utc)
    cid_dlg = _insert_conflict(
        conn, alice_id,
        setting_key="directions", target_name="后端",
        current_value=3, suggested_value=2,
        summary="对话里想降低后端权重",
        source="dialogue",
        created_at=soft_memory._utc_iso(t0),
    )
    cid_beh = _insert_conflict(
        conn, alice_id,
        setting_key="cities", target_name="",
        current_value={"新加坡": False}, suggested_value={"新加坡": True},
        summary="行为偏向新加坡",
        source="behavior_divergence",
        evidence_meta={"distinct_companies": 6, "distinct_batches": 2, "distinct_days": 2},
        created_at=soft_memory._utc_iso(t0),
    )

    alice = _login(monkeypatch, "alice", "alice-password")
    # Snooze dialogue via HTTP (fixes Phase 1 "稍后处理" refresh re-pop).
    r_dlg = alice.post(f"/api/memory/conflicts/{cid_dlg}/snooze")
    assert r_dlg.status_code == 200
    assert r_dlg.json()["snoozed_until"] is not None
    assert conn.execute("SELECT status FROM memory_conflicts WHERE id = ?", (cid_dlg,)).fetchone()[0] == "pending"
    assert [c["id"] for c in alice.get("/api/memory/conflicts").json()["items"]] == [cid_beh]

    # Deterministic 30-day boundary check for both dialogue & behavior_divergence.
    soft_memory.resolve_conflict(conn, cfg, alice_id, cid_dlg, "snooze", now=t0)
    soft_memory.resolve_conflict(conn, cfg, alice_id, cid_beh, "snooze", now=t0)
    assert soft_memory.list_conflicts(conn, alice_id, now=t0 + timedelta(days=1)) == []
    assert soft_memory.list_conflicts(conn, alice_id, now=t0 + timedelta(days=29, hours=23)) == []
    assert conn.execute("SELECT COUNT(*) FROM memory_conflicts WHERE user_id = ? AND status = 'pending'", (alice_id,)).fetchone()[0] == 2

    # After 30 days both reappear.
    resumed = soft_memory.list_conflicts(conn, alice_id, now=t0 + timedelta(days=30, minutes=1))
    assert {c["id"] for c in resumed} == {cid_dlg, cid_beh}


def test_reject_and_mute_90_days_integrates_with_behavior_memory_and_refused(env, monkeypatch):
    conn, cfg, alice_id, _ = env
    monkeypatch.setattr(
        behavior_memory,
        "GLMClient",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("LLM must not be called")),
    )
    t0 = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
    # Seed older pref timestamp so we can verify setting-edit lifts cooldown.
    conn.execute("UPDATE preferences SET created_at = ? WHERE user_id = ?", (soft_memory._utc_iso(t0 - timedelta(days=40)), alice_id))
    # Seed cleared_before_at so we verify reject_and_mute preserves it.
    cleared_ts = soft_memory._utc_iso(t0 - timedelta(days=35))
    conn.execute(
        """INSERT INTO memory_behavior_state
           (user_id, last_event_id, cleared_before_at, cleared_max_message_id, stats_json, cooldowns_json, updated_at)
           VALUES (?, 0, ?, 42, '{"keep": 1}', '{}', ?)""",
        (alice_id, cleared_ts, cleared_ts),
    )
    conn.commit()

    cid_beh = _insert_conflict(
        conn, alice_id,
        setting_key="companyTypes", target_name="外包",
        current_value=3, suggested_value=1,
        summary="近期多家「外包」相关公司因同类原因被拒绝",
        source="behavior_divergence",
        evidence_meta={"distinct_companies": 6, "distinct_batches": 2, "distinct_days": 2, "targeted_hides": 4},
        created_at=soft_memory._utc_iso(t0 - timedelta(hours=1)),
    )

    # Also seed hide_lessons.refused for a separate company type.
    conn.execute(
        "INSERT INTO hide_lessons (user_id, avoid, refused, based_on, version, created_at) VALUES (?, '[]', ?, 'seed', 1, ?)",
        (alice_id, json.dumps(["外包"], ensure_ascii=False), soft_memory._utc_iso(t0)),
    )
    conn.commit()

    # Reject and mute for 90 days.
    out = soft_memory.resolve_conflict(conn, cfg, alice_id, cid_beh, "reject_and_mute", now=t0)
    assert out["muted_field"] == "companyTypes:外包"
    row = conn.execute("SELECT status, resolved_at FROM memory_conflicts WHERE id = ?", (cid_beh,)).fetchone()
    assert row["status"] == "rejected" and row["resolved_at"] is not None

    sup = conn.execute(
        "SELECT norm_key, reason FROM memory_suppressed WHERE user_id = ? AND reason = 'behavior_muted'",
        (alice_id,),
    ).fetchall()
    assert len(sup) == 1
    assert sup[0]["norm_key"] == soft_memory._conflict_fingerprint("companyTypes", "外包", 1)

    st = conn.execute("SELECT cleared_before_at, cleared_max_message_id, stats_json, cooldowns_json FROM memory_behavior_state WHERE user_id = ?", (alice_id,)).fetchone()
    assert st["cleared_before_at"] == cleared_ts
    assert st["cleared_max_message_id"] == 42
    assert json.loads(st["stats_json"]) == {"keep": 1}
    cooldowns = json.loads(st["cooldowns_json"])
    assert "companyTypes:外包" in cooldowns
    assert soft_memory._parse_iso_utc(cooldowns["companyTypes:外包"]["until"]) == t0 + timedelta(days=90)

    # Seed repeated company rejections for 外包 to confirm behavior_memory respects mute + refused.
    for i in range(6):
        dt_str = soft_memory._utc_iso(t0 + timedelta(days=1 + (i % 3)))
        conn.execute(
            """INSERT INTO company_suggestions
               (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["北京"]', '外包', 'test', '[]', 1, 'model', 'dismissed', ?, ?, ?, 'theme-a')""",
            (alice_id, f"OutsourcingCo{i}", f"outsourcingco{i}", dt_str, dt_str, 1 + (i % 2)),
        )
    conn.commit()

    # Within 90 days with unchanged setting: cooldown blocks & sync_user produces 0 new conflicts.
    assert behavior_memory._is_muted(
        "companyTypes", "外包", sup[0]["norm_key"], t0 + timedelta(days=10),
        t0 - timedelta(days=40), cooldowns, {sup[0]["norm_key"]}, [],
    ) is True
    assert behavior_memory._is_muted(
        "companyTypes", "外包", "other-fp", t0 + timedelta(days=10),
        t0 - timedelta(days=40), cooldowns, set(), [],
    ) is True
    assert behavior_memory._is_muted(
        "companyTypes", "外包", "other-fp", t0 + timedelta(days=10),
        t0 - timedelta(days=40), {}, set(), ["外包"],
    ) is True
    behavior_memory.sync_user(conn, cfg, alice_id, now=t0 + timedelta(days=10))
    pending_cnt = conn.execute(
        "SELECT COUNT(*) FROM memory_conflicts WHERE user_id = ? AND status = 'pending' AND source = 'behavior_divergence'",
        (alice_id,),
    ).fetchone()[0]
    assert pending_cnt == 0

    # After 90 days OR when user actively updates the setting (t_pref > muted_at), cooldown lifts automatically.
    assert behavior_memory._is_muted(
        "companyTypes", "外包", "other-fp", t0 + timedelta(days=10),
        t0 + timedelta(days=2), cooldowns, set(), [],
    ) is False
    assert behavior_memory._is_muted(
        "companyTypes", "外包", "other-fp", t0 + timedelta(days=91),
        t0 - timedelta(days=40), cooldowns, set(), [],
    ) is False


def test_tenant_isolation_and_no_markdown_exposure_on_memory_endpoints(env, monkeypatch):
    conn, cfg, alice_id, bob_id = env
    soft_memory.save_file_text(conn, cfg, alice_id, "## 长期偏好\n- 极度重视工程质量\n")
    bob_cid = _insert_conflict(
        conn, bob_id,
        setting_key="cities", target_name="",
        current_value={"上海": True}, suggested_value={"上海": False},
        summary="Bob 私有冲突",
        source="behavior_divergence",
        evidence_meta={"distinct_companies": 6, "distinct_batches": 2, "distinct_days": 2},
    )

    alice = _login(monkeypatch, "alice", "alice-password")
    ov = alice.get("/api/memory")
    assert ov.status_code == 200
    data = ov.json()
    assert "pendingBehaviorConflicts" in data
    assert ".md" not in ov.text and "工程质量" not in ov.text and "markdown" not in data

    # Alice cannot see or mutate Bob's conflict across all actions.
    assert alice.get("/api/memory/conflicts").json()["items"] == []
    for action in ("apply", "keep", "snooze", "reject_and_mute"):
        assert alice.post(f"/api/memory/conflicts/{bob_cid}/{action}").status_code == 404
    assert alice.post(f"/api/memory/conflicts/{bob_cid}/bogus").status_code == 422


def test_frontend_non_blocking_banner_three_state_and_i18n_zero_duplicates():
    app_text = APP_JS.read_text(encoding="utf-8")
    i18n_text = I18N_JS.read_text(encoding="utf-8")

    # Non-blocking banner & strict separation from startup modal auto-open.
    assert 'id="behavior-divergence-banner"' in app_text
    assert 'const dialogue = items.filter(c => c.source !== "behavior_divergence");' in app_text
    assert 'const behavior = items.filter(c => c.source === "behavior_divergence");' in app_text
    assert 'if (autoOpen && dialogue.length && state.view !== "interview")' in app_text

    # Formal pronoun 您, three-state actions, Phase 1 "稍后处理" calls snooze, no .md exposed.
    assert "我们留意到您近期的操作与当前偏好设置略有不同，是否查看调整建议？" in app_text
    assert "系统不会自动改写您的设置，您可以决定是否采纳" in app_text
    assert "暂不调整（30 天）" in app_text
    assert "保持原设置，不再提醒此类" in app_text
    assert 'resolveMemoryConflict("snooze", "dialogue")' in app_text
    assert 'resolveMemoryConflict("snooze", "behavior")' in app_text
    assert 'resolveMemoryConflict("reject_and_mute", "behavior")' in app_text
    assert 'resolveMemoryConflict("apply", "behavior")' in app_text
    assert "memory_file" not in app_text
    beh_block = app_text[app_text.index("function renderBehaviorDivergenceBanner()"):app_text.index("function renderHides()")]
    assert ".md" not in beh_block and "markdown" not in beh_block

    # Settings keeps single switch (no extra toggle, no raw markdown).
    acct_block = app_text[app_text.index("const mem = state.memory;"):app_text.index('return setGroup("账号", rows);')]
    assert acct_block.count('data-action="mem-switch"') == 1
    assert acct_block.count('data-action="mem-clear-open"') == 1
    assert "markdown" not in acct_block and ".md" not in acct_block

    # Node syntax checks + zero duplicate keys across i18n.js EXACT & literal dicts + translation coverage.
    for path in (APP_JS, I18N_JS):
        proc = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr

    js_check = r"""
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync(process.argv[1], "utf8");

// Check duplicate keys in every object literal inside EXACT (and top-level dict blocks).
const exactStart = src.indexOf("const EXACT = {");
const exactEnd = src.indexOf("\n  };", exactStart);
if (exactStart < 0 || exactEnd < 0) throw new Error("EXACT block not found");
const exactBody = src.slice(exactStart, exactEnd + 5);
const keyRe = /^\s*(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)')\s*:/gm;
const seen = new Set();
const dups = [];
let m;
while ((m = keyRe.exec(exactBody)) !== null) {
  const k = m[1] !== undefined ? m[1] : m[2];
  if (seen.has(k)) dups.push(k);
  seen.add(k);
}
if (dups.length) {
  console.error("DUPLICATES:" + JSON.stringify(dups));
  process.exit(1);
}

// Verify Batch 5 strings translate to English with no leftover CJK.
const ctx = {
  window: {},
  document: { documentElement: { dataset: {}, lang: "", setAttribute: () => {} }, body: null, querySelectorAll: () => [], addEventListener: () => {} },
  localStorage: { getItem: () => "en", setItem: () => {} },
  navigator: { language: "en" },
  MutationObserver: function() { this.observe = () => {}; this.disconnect = () => {}; },
  Node: { ELEMENT_NODE: 1, TEXT_NODE: 3 },
  console,
  setTimeout,
  clearTimeout,
};
vm.runInNewContext(src, ctx);
const tr = ctx.window.I18N.t;
const phrases = [
  "我们留意到您近期的操作与当前偏好设置略有不同，是否查看调整建议？",
  "暂不调整",
  "查看建议",
  "偏好调整建议",
  "系统不会自动改写您的设置，您可以决定是否采纳",
  "代表记录：",
  "保持原设置，不再提醒此类",
  "暂不调整（30 天）",
  "已暂缓该建议，30 天内不再提醒",
  "已保持原设置，90 天内不再提醒此类",
  "有 2 条调整建议",
  "调整建议 1",
  "涉及 6 家公司",
  "涉及 4 个岗位",
  "跨 2 批次",
  "跨 3 天",
  "其中 4 家因同类原因被隐藏",
];
const missing = [];
const cjkRe = /[\u4e00-\u9fff]/;
for (const p of phrases) {
  const out = tr(p);
  if (!out || out === p || cjkRe.test(out)) missing.push({ p, out });
}
if (missing.length) {
  console.error("MISSING_I18N:" + JSON.stringify(missing));
  process.exit(2);
}
console.log("OK:" + seen.size);
"""
    res = subprocess.run(["node", "-e", js_check, str(I18N_JS)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr + res.stdout


def test_i10_e2e_pacing_and_concurrent_reject_and_mute_survive_sync(env, monkeypatch):
    from app import source_config

    conn, cfg, alice_id, _ = env
    t0 = datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)
    # Seed 2 behavior divergence conflicts.
    c1 = _insert_conflict(
        conn, alice_id,
        setting_key="companyTypes", target_name="外包",
        current_value=3, suggested_value=1,
        summary="外包建议",
        source="behavior_divergence",
        evidence_meta={"distinct_companies": 8, "distinct_batches": 3, "distinct_days": 3},
        created_at=soft_memory._utc_iso(t0 - timedelta(hours=2)),
    )
    c2 = _insert_conflict(
        conn, alice_id,
        setting_key="cities", target_name="",
        current_value={"新加坡": False}, suggested_value={"新加坡": True},
        summary="新加坡建议",
        source="behavior_divergence",
        evidence_meta={"distinct_companies": 6, "distinct_batches": 2, "distinct_days": 2},
        created_at=soft_memory._utc_iso(t0 - timedelta(hours=1)),
    )

    # Show c1, run sync_user (with concurrent reject_and_mute on c1 during C2!), snooze c2 test.
    shown = soft_memory.list_conflicts(conn, alice_id, now=t0)
    assert [x["id"] for x in shown] == [c1]

    from dataclasses import replace

    # Set pref timestamp old enough and seed qualifying 外包 rejection divergence so fresh_cooldowns path is truly exercised.
    conn.execute("UPDATE preferences SET created_at = ? WHERE user_id = ?", (soft_memory._utc_iso(t0 - timedelta(days=40)), alice_id))
    source_config.save_platform_config(conn, cfg, {"memoryBehaviorSemanticEnabled": True})
    cfg_llm = replace(cfg, glm_api_key="test-glm-key")
    soft_memory.save_file_text(conn, cfg, alice_id, "## 长期偏好\n- 看重工程文化\n")
    for i in range(10):
        dt_s = soft_memory._utc_iso(t0 - timedelta(days=2 + (i % 3)))
        conn.execute(
            """INSERT INTO company_suggestions
               (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["北京"]', 'AI实验室', 'w', '[]', 1, 'model', 'added', ?, ?, ?, 't0')""",
            (alice_id, f"ConcCo{i}", f"concco{i}", dt_s, dt_s, 1 + (i % 2)),
        )
    for i in range(8):
        dt_s = soft_memory._utc_iso(t0 - timedelta(days=2 + (i % 3)))
        cur_s = conn.execute(
            """INSERT INTO company_suggestions
               (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["北京"]', '外包', 'w', '[]', 1, 'model', 'dismissed', ?, ?, ?, 't1')""",
            (alice_id, f"ConcOut{i}", f"concout{i}", dt_s, dt_s, 1 + (i % 2)),
        )
        conn.execute(
            """INSERT INTO hides (user_id, kind, ref, company, reasons, whole, created_at)
               VALUES (?, 'company', ?, ?, ?, 1, ?)""",
            (alice_id, int(cur_s.lastrowid), f"ConcOut{i}", json.dumps(["公司类型或规模不合适"], ensure_ascii=False), dt_s),
        )
    conn.commit()

    # Spy on _upsert_behavior_conflicts to confirm 外包 candidate was truly computed before fresh_cooldowns blocked it.
    upsert_seen = []
    orig_upsert = behavior_memory._upsert_behavior_conflicts

    def spy_upsert(c, uid, cands, prefs, now_s, **kw):
        res_u = orig_upsert(c, uid, cands, prefs, now_s, **kw)
        upsert_seen.append(([cand.get("target_name") for cand in cands], res_u, "companyTypes:外包" in (kw.get("cooldowns") or {})))
        return res_u

    monkeypatch.setattr(behavior_memory, "_upsert_behavior_conflicts", spy_upsert)

    class ConcurrentMuteLLM:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def chat_json(self, **kwargs):
            # Simulate user clicking reject_and_mute on a separate connection while C2 is in flight.
            other = db.connect(cfg.db_path)
            try:
                soft_memory.resolve_conflict(other, cfg, alice_id, c1, "reject_and_mute", now=t0 + timedelta(minutes=1))
            finally:
                other.close()
            return {"corroborated_indices": [], "diverged_indices": [], "observations": []}

    monkeypatch.setattr(behavior_memory, "GLMClient", lambda s, c: ConcurrentMuteLLM())
    res = behavior_memory.sync_user(conn, cfg_llm, alice_id, now=t0 + timedelta(minutes=2))
    assert res["llmRan"] is True
    assert upsert_seen and "外包" in upsert_seen[0][0]
    assert upsert_seen[0][2] is True  # fresh_cooldowns saw the concurrent reject_and_mute
    assert conn.execute("SELECT status FROM memory_conflicts WHERE id = ?", (c1,)).fetchone()[0] == "rejected"

    # Pacing keys & 90-day mute in cooldowns_json must BOTH survive sync_user untouched.
    st = conn.execute("SELECT stats_json, cooldowns_json FROM memory_behavior_state WHERE user_id = ?", (alice_id,)).fetchone()
    stats = json.loads(st["stats_json"])
    cooldowns = json.loads(st["cooldowns_json"])
    assert stats["last_divergence_shown_id"] == c1
    assert "companyTypes:外包" in cooldowns
    assert soft_memory._parse_iso_utc(cooldowns["companyTypes:外包"]["until"]) == t0 + timedelta(minutes=1, days=90)

    # Within 14 days, c2 is still held back (c1 was muted).
    assert soft_memory.list_conflicts(conn, alice_id, now=t0 + timedelta(days=5)) == []
    # Also ensure snoozing c2 after it shows stays respected.
    day14 = soft_memory.list_conflicts(conn, alice_id, now=t0 + timedelta(days=14))
    assert [x["id"] for x in day14] == [c2]
    soft_memory.resolve_conflict(conn, cfg, alice_id, c2, "snooze", now=t0 + timedelta(days=14, hours=1))
    assert soft_memory.list_conflicts(conn, alice_id, now=t0 + timedelta(days=15)) == []


def test_i11_e2e_90d_expiry_and_pref_edit_lift_mute(env, monkeypatch):
    conn, cfg, alice_id, _ = env
    monkeypatch.setattr(
        behavior_memory,
        "GLMClient",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("LLM must not be called")),
    )
    t0 = datetime(2026, 8, 1, 10, 0, tzinfo=timezone.utc)
    base_prefs = {
        **default_settings(),
        "cities": {"北京": True},
        "companyTypes": {"AI实验室": 0, "外包": 3},
        "directions": {"后端": 3},
    }
    conn.execute("DELETE FROM preferences WHERE user_id = ?", (alice_id,))
    next_v1 = int(conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM preferences").fetchone()[0])
    conn.execute(
        "INSERT INTO preferences (version, user_id, settings, note, created_at) VALUES (?, ?, ?, 'init', ?)",
        (next_v1, alice_id, json.dumps(base_prefs, ensure_ascii=False), soft_memory._utc_iso(t0 - timedelta(days=40))),
    )
    conn.commit()

    # Seed baseline company decisions (r0 around 0.5) + strong AI实验室 acceptances (6 added, 0 dismissed).
    for i in range(6):
        dt_s = soft_memory._utc_iso(t0 - timedelta(days=5 + (i % 3)))
        conn.execute(
            """INSERT INTO company_suggestions
               (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["北京"]', 'AI实验室', 'w', '[]', 1, 'model', 'added', ?, ?, ?, 't0')""",
            (alice_id, f"AILab{i}", f"ailab{i}", dt_s, dt_s, 1 + (i % 2)),
        )
    for i in range(6):
        dt_s = soft_memory._utc_iso(t0 - timedelta(days=5 + (i % 3)))
        conn.execute(
            """INSERT INTO company_suggestions
               (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["北京"]', '传统外企', 'w', '[]', 1, 'model', 'dismissed', ?, ?, ?, 't1')""",
            (alice_id, f"Trad{i}", f"trad{i}", dt_s, dt_s, 1 + (i % 2)),
        )
    conn.commit()

    behavior_memory.sync_user(conn, cfg, alice_id, now=t0)
    rows = conn.execute("SELECT id, status FROM memory_conflicts WHERE user_id = ? AND target_name = 'AI实验室'", (alice_id,)).fetchall()
    assert len(rows) == 1 and rows[0]["status"] == "pending"
    cid = int(rows[0]["id"])

    # Mute at Day 0. Day 5 stays muted.
    soft_memory.resolve_conflict(conn, cfg, alice_id, cid, "reject_and_mute", now=t0)
    behavior_memory.sync_user(conn, cfg, alice_id, now=t0 + timedelta(days=5))
    assert conn.execute("SELECT status FROM memory_conflicts WHERE id = ?", (cid,)).fetchone()[0] == "rejected"

    # Case A: Day 91 (past 90-day expiry) with fresh qualifying evidence reactivates as pending.
    t91 = t0 + timedelta(days=91)
    for i in range(6):
        dt_s = soft_memory._utc_iso(t91 - timedelta(days=2 + (i % 2)))
        conn.execute(
            """INSERT INTO company_suggestions
               (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["北京"]', 'AI实验室', 'w', '[]', 1, 'model', 'added', ?, ?, ?, 't2')""",
            (alice_id, f"AILabLate{i}", f"ailablate{i}", dt_s, dt_s, 3 + (i % 2)),
        )
        conn.execute(
            """INSERT INTO company_suggestions
               (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["北京"]', '传统外企', 'w', '[]', 1, 'model', 'dismissed', ?, ?, ?, 't3')""",
            (alice_id, f"TradLate{i}", f"tradlate{i}", dt_s, dt_s, 3 + (i % 2)),
        )
    conn.commit()
    behavior_memory.sync_user(conn, cfg, alice_id, now=t91)
    assert conn.execute("SELECT status FROM memory_conflicts WHERE id = ?", (cid,)).fetchone()[0] == "pending"

    # Case B: Re-mute at t91, then actively edit AI实验室 pref at t91+3d (1 -> 0) and add fresh evidence at t91+6d (outside 48h churn window).
    soft_memory.resolve_conflict(conn, cfg, alice_id, cid, "reject_and_mute", now=t91)
    t_edit = t91 + timedelta(days=3)
    edited_prefs = {**base_prefs, "companyTypes": {"AI实验室": 1, "外包": 3}}
    next_v2 = int(conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM preferences").fetchone()[0])
    conn.execute(
        "INSERT INTO preferences (version, user_id, settings, note, created_at) VALUES (?, ?, ?, 'edit', ?)",
        (next_v2, alice_id, json.dumps(edited_prefs, ensure_ascii=False), soft_memory._utc_iso(t_edit)),
    )
    t_after = t91 + timedelta(days=6)
    for i in range(6):
        dt_s = soft_memory._utc_iso(t_after - timedelta(hours=6 + (i % 2) * 25))
        conn.execute(
            """INSERT INTO company_suggestions
               (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["北京"]', 'AI实验室', 'w', '[]', 1, 'model', 'added', ?, ?, ?, 't4')""",
            (alice_id, f"AILabEdit{i}", f"ailabedit{i}", dt_s, dt_s, 5 + (i % 2)),
        )
        conn.execute(
            """INSERT INTO company_suggestions
               (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["北京"]', '传统外企', 'w', '[]', 1, 'model', 'dismissed', ?, ?, ?, 't5')""",
            (alice_id, f"TradEdit{i}", f"tradedit{i}", dt_s, dt_s, 5 + (i % 2)),
        )
    conn.commit()
    behavior_memory.sync_user(conn, cfg, alice_id, now=t_after)
    assert conn.execute("SELECT status FROM memory_conflicts WHERE id = ?", (cid,)).fetchone()[0] == "pending"


def test_i12_e2e_4_divergences_sync_and_list_never_revive_overflow(env, monkeypatch):
    conn, cfg, alice_id, _ = env
    monkeypatch.setattr(
        behavior_memory,
        "GLMClient",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("LLM must not be called")),
    )
    t0 = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)
    base_prefs = {
        **default_settings(),
        "cities": {"北京": True},
        "companyTypes": {"TypeA": 0, "TypeB": 0, "TypeC": 0, "TypeD": 0},
    }
    conn.execute("DELETE FROM preferences WHERE user_id = ?", (alice_id,))
    next_v1 = int(conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM preferences").fetchone()[0])
    conn.execute(
        "INSERT INTO preferences (version, user_id, settings, note, created_at) VALUES (?, ?, ?, 'init', ?)",
        (next_v1, alice_id, json.dumps(base_prefs, ensure_ascii=False), soft_memory._utc_iso(t0 - timedelta(days=40))),
    )
    # 4 excluded company types with distinct company counts: A=9, B=7, C=6, D=5 plus baseline dismissals.
    for tname, n_add in (("TypeA", 9), ("TypeB", 7), ("TypeC", 6), ("TypeD", 5)):
        for i in range(n_add):
            dt_s = soft_memory._utc_iso(t0 - timedelta(days=3 + (i % 3)))
            conn.execute(
                """INSERT INTO company_suggestions
                   (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
                   VALUES (?, ?, ?, '["北京"]', ?, 'w', '[]', 1, 'model', 'added', ?, ?, ?, 't0')""",
                (alice_id, f"{tname}_{i}", f"{tname.lower()}_{i}", tname, dt_s, dt_s, 1 + (i % 2)),
            )
    for i in range(25):
        dt_s = soft_memory._utc_iso(t0 - timedelta(days=3 + (i % 3)))
        conn.execute(
            """INSERT INTO company_suggestions
               (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["北京"]', 'Other', 'w', '[]', 1, 'model', 'dismissed', ?, ?, ?, 't1')""",
            (alice_id, f"Dis_{i}", f"dis_{i}", dt_s, dt_s, 1 + (i % 2)),
        )
    conn.commit()

    behavior_memory.sync_user(conn, cfg, alice_id, now=t0)
    top = conn.execute("SELECT target_name, status, created_at FROM memory_conflicts WHERE user_id = ? ORDER BY target_name", (alice_id,)).fetchall()
    assert [(r["target_name"], r["status"]) for r in top] == [("TypeA", "pending"), ("TypeB", "pending")]
    orig_ts = {r["target_name"]: r["created_at"] for r in top}

    shown = soft_memory.list_conflicts(conn, alice_id, now=t0)
    assert [c["targetName"] for c in shown] == ["TypeA"]

    # Re-run sync_user later: Top-2 stay untouched with original created_at; TypeC/TypeD are never created/revived.
    behavior_memory.sync_user(conn, cfg, alice_id, now=t0 + timedelta(days=1))
    after = conn.execute("SELECT target_name, status, created_at FROM memory_conflicts WHERE user_id = ? ORDER BY target_name", (alice_id,)).fetchall()
    assert [(r["target_name"], r["status"]) for r in after] == [("TypeA", "pending"), ("TypeB", "pending")]
    assert {r["target_name"]: r["created_at"] for r in after} == orig_ts


def test_r2_n1_behavior_muted_does_not_block_explicit_dialogue_conflict(env):
    conn, cfg, alice_id, _ = env
    t0 = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
    # Give Alice cities={"北京": True, "东京": False} so {"东京": True} is a valid conflict.
    next_v = int(conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM preferences").fetchone()[0])
    conn.execute(
        "INSERT INTO preferences (version, user_id, settings, note, created_at) VALUES (?, ?, ?, 'tokyo', ?)",
        (next_v, alice_id, json.dumps({**default_settings(), "cities": {"北京": True, "东京": False}}, ensure_ascii=False), soft_memory._utc_iso(t0 - timedelta(days=10))),
    )
    conn.commit()
    cid = _insert_conflict(
        conn, alice_id,
        setting_key="cities", target_name="",
        current_value={"东京": False}, suggested_value={"东京": True},
        summary="行为偏向东京",
        source="behavior_divergence",
        evidence_meta={"distinct_companies": 6, "distinct_batches": 2, "distinct_days": 2},
        created_at=soft_memory._utc_iso(t0 - timedelta(hours=1)),
    )
    soft_memory.resolve_conflict(conn, cfg, alice_id, cid, "reject_and_mute", now=t0)
    assert conn.execute("SELECT reason FROM memory_suppressed WHERE user_id = ?", (alice_id,)).fetchone()[0] == "behavior_muted"

    # Now user explicitly requests 东京 in Ask Me -> consolidate_user MUST surface dialogue conflict.
    cur_c = conn.execute(
        "INSERT INTO conversations (user_id, kind, title, created_at, updated_at) VALUES (?, 'chat', 'tokyo', ?, ?)",
        (alice_id, soft_memory._utc_iso(t0 + timedelta(hours=1)), soft_memory._utc_iso(t0 + timedelta(hours=1))),
    )
    conv_id = int(cur_c.lastrowid)
    cand = [{
        "kind": "conflict",
        "setting_key": "cities",
        "target_name": "",
        "suggested_value": {"东京": True},
        "summary": "明确想考虑东京",
        "quote": "我想去东京工作",
    }]
    conn.execute(
        """INSERT INTO memory_rollouts (conversation_id, user_id, kind, last_message_id, summary, candidates, status, extracted_at)
           VALUES (?, ?, 'chat', 1, '想去东京', ?, 'extracted', ?)""",
        (conv_id, alice_id, json.dumps(cand, ensure_ascii=False), soft_memory._utc_iso(t0 + timedelta(hours=1))),
    )
    conn.commit()
    res = soft_memory.consolidate_user(conn, cfg, alice_id, now=t0 + timedelta(hours=2))
    assert res["conflicts"] == 1
    row = conn.execute("SELECT source, status, evidence_quote, source_conversation_id FROM memory_conflicts WHERE id = ?", (cid,)).fetchone()
    assert row["source"] == "dialogue"
    assert row["status"] == "pending"
    assert row["evidence_quote"] == "我想去东京工作"
    assert row["source_conversation_id"] == conv_id


def test_r2_n2_keep_on_behavior_divergence_applies_90d_mute(env, monkeypatch):
    conn, cfg, alice_id, _ = env
    monkeypatch.setattr(
        behavior_memory,
        "GLMClient",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("LLM must not be called")),
    )
    t0 = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)
    conn.execute("UPDATE preferences SET created_at = ? WHERE user_id = ?", (soft_memory._utc_iso(t0 - timedelta(days=40)), alice_id))
    conn.commit()
    cid = _insert_conflict(
        conn, alice_id,
        setting_key="companyTypes", target_name="外包",
        current_value=3, suggested_value=1,
        summary="外包背离",
        source="behavior_divergence",
        evidence_meta={"distinct_companies": 6, "distinct_batches": 2, "distinct_days": 2, "targeted_hides": 4},
        created_at=soft_memory._utc_iso(t0 - timedelta(hours=1)),
    )
    out = soft_memory.resolve_conflict(conn, cfg, alice_id, cid, "keep", now=t0)
    assert out["muted_field"] == "companyTypes:外包"
    assert conn.execute("SELECT status FROM memory_conflicts WHERE id = ?", (cid,)).fetchone()[0] == "rejected"
    cd = json.loads(conn.execute("SELECT cooldowns_json FROM memory_behavior_state WHERE user_id = ?", (alice_id,)).fetchone()[0])
    assert soft_memory._parse_iso_utc(cd["companyTypes:外包"]["until"]) == t0 + timedelta(days=90)

    # Next day sync_user with qualifying evidence must NOT reopen it.
    for i in range(10):
        dt_s = soft_memory._utc_iso(t0 - timedelta(days=2 + (i % 3)))
        conn.execute(
            """INSERT INTO company_suggestions
               (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["北京"]', 'AI实验室', 'w', '[]', 1, 'model', 'added', ?, ?, ?, 't0')""",
            (alice_id, f"KeepAdd{i}", f"keepadd{i}", dt_s, dt_s, 1 + (i % 2)),
        )
    for i in range(8):
        dt_s = soft_memory._utc_iso(t0 - timedelta(days=2 + (i % 3)))
        cur_s = conn.execute(
            """INSERT INTO company_suggestions
               (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, decided_at, batch, theme)
               VALUES (?, ?, ?, '["北京"]', '外包', 'w', '[]', 1, 'model', 'dismissed', ?, ?, ?, 't1')""",
            (alice_id, f"KeepOut{i}", f"keepout{i}", dt_s, dt_s, 1 + (i % 2)),
        )
        conn.execute(
            """INSERT INTO hides (user_id, kind, ref, company, reasons, whole, created_at)
               VALUES (?, 'company', ?, ?, ?, 1, ?)""",
            (alice_id, int(cur_s.lastrowid), f"KeepOut{i}", json.dumps(["公司类型或规模不合适"], ensure_ascii=False), dt_s),
        )
    conn.commit()
    behavior_memory.sync_user(conn, cfg, alice_id, now=t0 + timedelta(days=1))
    assert conn.execute("SELECT status FROM memory_conflicts WHERE id = ?", (cid,)).fetchone()[0] == "rejected"
