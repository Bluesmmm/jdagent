"""Batch 2 tests: behavior_events ledger, API mirroring, /api/events/behavior, retention pruning, and app.js tracking."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import api, askme, behavior_events, daily, db, memory, soft_memory, taste
from app.auth import Throttle, create_user
from app.collectors import Posting
from app.pipeline import store_postings, upsert_company
from app.prefs import default_settings
from app.userprefs import save_resume


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "behavior.db"
    monkeypatch.setenv("APP_DB", str(db_path))
    monkeypatch.setenv("GLM_API_KEY", "test-glm-key")
    monkeypatch.setattr(api, "throttle", Throttle())
    monkeypatch.setattr(memory, "start", lambda *a, **kw: None)
    monkeypatch.setattr(taste, "start", lambda *a, **kw: None)
    monkeypatch.setattr(taste, "keep_some", lambda *a, **kw: None)
    conn = db.connect(db_path)
    admin_id = create_user(conn, "admin", "admin-password", admin=True)
    alice_id = create_user(conn, "alice", "alice-password")
    bob_id = create_user(conn, "bob", "bob-password")
    db.save_preferences(conn, {**default_settings(), "cities": {"北京": True, "新加坡": True}}, "test", alice_id)
    db.save_preferences(conn, {**default_settings(), "cities": {"上海": True}}, "test", bob_id)
    save_resume(conn, alice_id, "RL researcher")
    save_resume(conn, bob_id, "Backend engineer")
    comp_id = upsert_company(conn, {"name": "星河智能", "ats": "manual", "company_type": "模型公司"})
    comp = dict(conn.execute("SELECT * FROM companies WHERE id = ?", (comp_id,)).fetchone())
    store_postings(
        conn,
        comp,
        [
            Posting(source="web", external_id="pub-1", title="RL Engineer", url="https://example.com/1", location_raw="北京", description="desc", salary_raw="60-80W"),
            Posting(source="web", external_id="pub-2", title="Infra Engineer", url="https://example.com/2", location_raw="新加坡", description="desc", salary_raw="80-100W"),
        ],
    )
    store_postings(
        conn,
        comp,
        [Posting(source="boss", external_id=f"priv@{bob_id}", title="Bob Secret Job", url="https://example.com/bob", location_raw="上海", description="desc")],
        owner_id=bob_id,
    )
    j1 = int(conn.execute("SELECT id FROM jobs WHERE external_id = 'pub-1'").fetchone()["id"])
    j2 = int(conn.execute("SELECT id FROM jobs WHERE external_id = 'pub-2'").fetchone()["id"])
    jbob = int(conn.execute("SELECT id FROM jobs WHERE owner_id = ?", (bob_id,)).fetchone()["id"])
    conn.execute(
        """INSERT INTO insights (job_id, user_id, directions, level, visa, one_line, fit_summary, reasons, best_resume_id, verdict, model, scored_at, company_type)
           VALUES (?, ?, '["后训练", "强化学习"]', 'Senior', 'yes', 'good', 'fit', '[]', 'r1', '主投', 'm', ?, 'AI Lab')""",
        (j1, alice_id, soft_memory._utc_iso()),
    )
    conn.commit()
    yield conn, admin_id, alice_id, bob_id, comp_id, j1, j2, jbob
    soft_memory._cancel_user_timers(alice_id)
    memory.cancel_user_timer(alice_id)
    conn.close()


def _login(username: str, password: str) -> TestClient:
    client = TestClient(api.app)
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return client


def test_all_existing_write_endpoints_mirror_behavior_events_and_soft_delete_cleans_ask_job(env, monkeypatch):
    from app import bloggers, following

    conn, _, alice_id, bob_id, _, j1, j2, _ = env
    monkeypatch.setattr(following, "added", lambda *a, **kw: None)
    monkeypatch.setattr(following, "start_in_background", lambda *a, **kw: None)
    monkeypatch.setattr(bloggers, "keep_some", lambda *a, **kw: None)
    monkeypatch.setattr(api, "start_user_scoring", lambda *a, **kw: None)
    def fake_score_pending(c, llm, prefs, model, ignore_filters=False, job_ids=None, user_id=None, **kw):
        for jid in job_ids or []:
            rid = c.execute("SELECT id FROM resumes WHERE user_id = ? LIMIT 1", (user_id,)).fetchone()["id"]
            c.execute(
                """INSERT OR REPLACE INTO scores (job_id, resume_id, dims, total, model, rubric_version, scored_at)
                   VALUES (?, ?, '{}', 85, 'm', 'v3', ?)""",
                (jid, rid, soft_memory._utc_iso()),
            )
            c.execute(
                """INSERT OR REPLACE INTO insights (job_id, user_id, directions, level, visa, one_line, fit_summary, reasons, best_resume_id, verdict, model, scored_at)
                   VALUES (?, ?, '[]', 'Senior', 'yes', 'ok', 'fit', '[]', ?, '主投', 'm', ?)""",
                (jid, user_id, rid, soft_memory._utc_iso()),
            )
        c.commit()
        return {"scored": len(job_ids or []), "failed": 0}

    monkeypatch.setattr(api, "score_pending", fake_score_pending)
    monkeypatch.setattr(askme, "delete_records", lambda sids: None)

    now_s = soft_memory._utc_iso()
    b1 = conn.execute("INSERT INTO company_batches (user_id, created_at) VALUES (?, ?)", (alice_id, now_s)).lastrowid
    b2 = conn.execute("INSERT INTO company_batches (user_id, created_at) VALUES (?, ?)", (alice_id, now_s)).lastrowid
    s_acc = conn.execute(
        """INSERT INTO company_suggestions (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, batch, theme)
           VALUES (?, 'AlphaLab', 'alphalab', '["新加坡"]', '模型公司', 'w', '[]', 1, 'web_search', 'new', ?, ?, '前沿模型')""",
        (alice_id, now_s, b1),
    ).lastrowid
    s_dis = conn.execute(
        """INSERT INTO company_suggestions (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, batch, theme)
           VALUES (?, 'BetaCorp', 'betacorp', '["北京"]', 'AI 应用', 'w', '[]', 0, 'model', 'new', ?, ?, '前沿模型')""",
        (alice_id, now_s, b1),
    ).lastrowid
    s_pass = conn.execute(
        """INSERT INTO company_suggestions (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, batch, theme)
           VALUES (?, 'GammaCo', 'gammaco', '["东京"]', '模型公司', 'w', '[]', 0, 'model', 'new', ?, ?, '前沿模型')""",
        (alice_id, now_s, b1),
    ).lastrowid
    conn.execute(
        """INSERT INTO company_suggestions (user_id, name, name_key, regions, company_type, why, evidence, verified, source, status, created_at, batch, theme)
           VALUES (?, 'DeltaNext', 'deltanext', '["北京"]', '模型公司', 'w', '[]', 1, 'model', 'new', ?, ?, '量化')""",
        (alice_id, now_s, b2),
    )
    bs_acc = conn.execute(
        """INSERT INTO blogger_suggestions (user_id, username, x_user_id, name, status, created_at, kind)
           VALUES (?, 'ai_curator', '11', 'AI Curator', 'new', ?, 'curator')""",
        (alice_id, now_s),
    ).lastrowid
    bs_dis = conn.execute(
        """INSERT INTO blogger_suggestions (user_id, username, x_user_id, name, status, created_at, kind)
           VALUES (?, 'noisy_hr', '22', 'Noisy HR', 'new', ?, 'hiring')""",
        (alice_id, now_s),
    ).lastrowid
    conn.commit()

    alice = _login("alice", "alice-password")

    # company_suggestions accept / dismiss / pass (plus 404 produces no phantom event)
    assert alice.post("/api/company-suggestions/999999/accept").status_code == 404
    assert alice.post(f"/api/company-suggestions/{s_acc}/accept").status_code == 200
    assert alice.post(f"/api/company-suggestions/{s_dis}/dismiss").status_code == 200
    assert alice.post("/api/company-suggestions/next").status_code == 200

    # Duplicate accept on already-decided suggestion does not write another event.
    assert alice.post(f"/api/company-suggestions/{s_acc}/accept").status_code == 200

    # user_companies follow / unfollow (409 on duplicate follow writes no phantom event)
    assert alice.post("/api/following", json={"name": "DeepMind"}).status_code == 200
    assert alice.post("/api/following", json={"name": "DeepMind"}).status_code == 409
    assert alice.delete("/api/following/DeepMind").status_code == 200
    assert alice.delete("/api/following/NeverFollowed").status_code == 200

    # user_actions bookmark / like / hide / unhide + hide reason update (404 writes no phantom)
    assert alice.post("/api/jobs/job-999999/actions", json={"kind": "bookmark", "on": True}).status_code == 404
    assert alice.post(f"/api/jobs/job-{j1}/actions", json={"kind": "bookmark", "on": True}).status_code == 200
    assert alice.post(f"/api/jobs/job-{j1}/actions", json={"kind": "bookmark", "on": False}).status_code == 200
    assert alice.post(f"/api/jobs/job-{j1}/actions", json={"kind": "like", "on": True}).status_code == 200
    assert alice.post(f"/api/jobs/job-{j1}/actions", json={"kind": "like", "on": False}).status_code == 200
    hide_resp = alice.post(f"/api/jobs/job-{j1}/actions", json={"kind": "hide", "on": True})
    assert hide_resp.status_code == 200
    hide_id = hide_resp.json()["hide"]["id"]
    assert alice.put(f"/api/hides/{hide_id}", json={"reasons": ["工作强度较大"], "words": "SECRET_WORDS_DO_NOT_STORE", "whole": False}).status_code == 200
    assert alice.post(f"/api/jobs/job-{j1}/actions", json={"kind": "hide", "on": False}).status_code == 200
    # Second job hide then DELETE /api/hides/{id} undo
    hide2_resp = alice.post(f"/api/jobs/job-{j2}/actions", json={"kind": "hide", "on": True})
    assert hide2_resp.status_code == 200
    assert alice.delete(f"/api/hides/{hide2_resp.json()['hide']['id']}").status_code == 200

    # Manual job add
    add_resp = alice.post("/api/jobs", json={"company": "ManualCo", "title": "Researcher", "city": "新加坡", "jd": "Short"})
    assert add_resp.status_code == 200

    # blogger_suggestions accept / dismiss (repeat does not double-write)
    assert alice.post(f"/api/blogger-suggestions/{bs_acc}/accept").status_code == 200
    assert alice.post(f"/api/blogger-suggestions/{bs_acc}/accept").status_code == 200
    assert alice.post(f"/api/blogger-suggestions/{bs_dis}/dismiss").status_code == 200

    # Ask Me chat send with job_id writes ask_job (no raw text) and soft-delete cleans it up.
    async def fake_turn(c, user, cid, text, files, emit, job_text="", current_user_msg_id=None):
        await emit({"type": "delta", "text": "ok"})

    monkeypatch.setattr(api, "_chat_turn", fake_turn)
    cid = askme.new_conversation(conn, alice_id, kind="chat")
    chat_resp = alice.post("/api/chat/send", json={"conversation_id": cid, "text": "这家是不是加班很累CHAT_SECRET", "job_id": f"job-{j1}"})
    assert chat_resp.status_code == 200

    rows = conn.execute("SELECT * FROM user_behavior_events WHERE user_id = ? ORDER BY id", (alice_id,)).fetchall()
    types = [r["event_type"] for r in rows]
    for expected in (
        "company_accept",
        "company_dismiss",
        "company_pass",
        "hide_company",
        "company_follow",
        "company_unfollow",
        "job_bookmark",
        "job_unbookmark",
        "job_like",
        "job_unlike",
        "job_hide",
        "job_unhide",
        "hide_job",
        "hide_reason_update",
        "job_manual_add",
        "blogger_accept",
        "blogger_dismiss",
        "ask_job",
    ):
        assert expected in types, f"missing {expected} in {types}"
    assert types.count("company_accept") == 1
    assert types.count("company_follow") == 1
    assert types.count("company_unfollow") == 1
    assert types.count("blogger_accept") == 1
    # Check no phantom events for Bob and no raw text leaks.
    assert conn.execute("SELECT COUNT(*) FROM user_behavior_events WHERE user_id = ?", (bob_id,)).fetchone()[0] == 0
    all_meta = "\n".join(r["meta_json"] for r in rows)
    assert "SECRET_WORDS_DO_NOT_STORE" not in all_meta
    assert "CHAT_SECRET" not in all_meta

    ask_row = next(r for r in rows if r["event_type"] == "ask_job")
    ask_meta = json.loads(ask_row["meta_json"])
    assert ask_meta["conversation_id"] == cid and isinstance(ask_meta["conversation_id"], int)
    assert ask_meta["negative_cue"] is True

    pass_row = next(r for r in rows if r["event_type"] == "company_pass")
    pass_meta = json.loads(pass_row["meta_json"])
    assert pass_meta["suggestion_id"] == s_pass and pass_meta["theme"] == "前沿模型"

    # Soft-deleting the conversation removes the ask_job event via Batch 1 cleanup.
    askme.delete_conversation(conn, askme.conversation(conn, alice_id, cid))
    assert conn.execute("SELECT COUNT(*) FROM user_behavior_events WHERE user_id = ? AND event_type = 'ask_job'", (alice_id,)).fetchone()[0] == 0


def test_disabled_memory_writes_zero_behavior_events(env, monkeypatch):
    from app import following

    conn, _, alice_id, _, _, j1, _, _ = env
    monkeypatch.setattr(following, "added", lambda *a, **kw: None)
    soft_memory.set_settings(conn, alice_id, enabled=False)

    alice = _login("alice", "alice-password")
    assert alice.post(f"/api/jobs/job-{j1}/actions", json={"kind": "bookmark", "on": True}).status_code == 200
    assert alice.post(f"/api/jobs/job-{j1}/actions", json={"kind": "hide", "on": True}).status_code == 200
    assert alice.post("/api/following", json={"name": "ZeroCo"}).status_code == 200
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": j1, "surface": "drawer"}).status_code == 200
    assert behavior_events.record_event(conn, alice_id, "apply_click", "job", job_id=j1) is None

    assert conn.execute("SELECT COUNT(*) FROM user_behavior_events WHERE user_id = ?", (alice_id,)).fetchone()[0] == 0


def test_single_job_hide_event_survives_3_day_expire_hidden_jobs(env):
    conn, _, alice_id, _, _, j1, _, _ = env
    alice = _login("alice", "alice-password")
    resp = alice.post(f"/api/jobs/job-{j1}/actions", json={"kind": "hide", "on": True})
    assert resp.status_code == 200
    hide_id = resp.json()["hide"]["id"]
    assert alice.put(f"/api/hides/{hide_id}", json={"reasons": ["工作强度较大", "薪资不符合预期"], "words": "太累", "whole": False}).status_code == 200

    old_ts = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    conn.execute("UPDATE hides SET created_at = ? WHERE id = ?", (old_ts, hide_id))
    conn.execute("UPDATE user_actions SET created_at = ? WHERE user_id = ? AND job_id = ? AND kind = 'hide'", (old_ts, alice_id, j1))
    conn.commit()

    assert memory.expire_hidden_jobs(conn, days=3) == 1
    assert conn.execute("SELECT COUNT(*) FROM hides WHERE id = ?", (hide_id,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM user_actions WHERE user_id = ? AND job_id = ? AND kind = 'hide'", (alice_id, j1)).fetchone()[0] == 0

    ev = conn.execute(
        "SELECT * FROM user_behavior_events WHERE user_id = ? AND event_type = 'hide_reason_update' AND job_id = ?",
        (alice_id, j1),
    ).fetchone()
    assert ev is not None
    meta = json.loads(ev["meta_json"])
    assert meta["reasons"] == ["工作强度较大", "薪资不符合预期"]
    assert meta["city"] == "北京"
    assert meta["directions"] == ["后训练", "强化学习"]
    assert meta["company_type"] == "AI Lab"
    assert meta["salary_raw"] == "60-80W"
    assert meta["level"] == "Senior"
    assert meta["visa"] == "yes"
    assert "太累" not in ev["meta_json"]


def test_behavior_endpoint_validation_dedup_and_tenant_isolation(env):
    conn, _, alice_id, bob_id, _, j1, _, jbob = env
    anon = TestClient(api.app)
    assert anon.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": j1}).status_code == 401

    alice = _login("alice", "alice-password")
    # Invalid event types, bool/non-positive job_id, bad surface rejected.
    assert alice.post("/api/events/behavior", json={"event_type": "job_bookmark", "job_id": j1}).status_code == 422
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": True}).status_code == 422
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": 0}).status_code == 422
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": -3}).status_code == 422
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": j1, "surface": "bad surface!"}).status_code == 422
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": j1, "surface": "a" * 33}).status_code == 422

    # Cross-tenant private job and nonexistent job return 404.
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": jbob}).status_code == 404
    assert alice.post("/api/events/behavior", json={"event_type": "direct_click", "job_id": 999999}).status_code == 404

    # Valid apply_click + 24h dedup; direct_click is tracked separately.
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": j1, "surface": "drawer"}).status_code == 200
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": j1, "surface": "spotlight"}).status_code == 200
    assert alice.post("/api/events/behavior", json={"event_type": "direct_click", "job_id": j1, "surface": "drawer_direct"}).status_code == 200
    rows = conn.execute("SELECT event_type, company_name, title FROM user_behavior_events WHERE user_id = ? ORDER BY id", (alice_id,)).fetchall()
    assert [(r["event_type"], r["company_name"], r["title"]) for r in rows] == [
        ("apply_click", "星河智能", "RL Engineer"),
        ("direct_click", "星河智能", "RL Engineer"),
    ]

    # Over 24h later, apply_click records a new row.
    t0 = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
    id1 = behavior_events.record_event(conn, bob_id, "apply_click", "job", job_id=jbob, created_at=t0)
    id2 = behavior_events.record_event(conn, bob_id, "apply_click", "job", job_id=jbob, created_at=t0 + timedelta(hours=23, minutes=59))
    id3 = behavior_events.record_event(conn, bob_id, "apply_click", "job", job_id=jbob, created_at=t0 + timedelta(hours=24, seconds=1))
    assert id1 is not None and id2 == id1 and id3 is not None and id3 != id1


def test_prune_old_events_and_daily_run_web_integration(env, monkeypatch):
    conn, _, alice_id, _, _, j1, _, _ = env
    now = datetime(2026, 12, 31, 4, 0, tzinfo=timezone.utc)
    behavior_events.record_event(conn, alice_id, "job_bookmark", "job", job_id=j1, created_at=now - timedelta(days=91))
    behavior_events.record_event(conn, alice_id, "job_like", "job", job_id=j1, created_at=now - timedelta(days=89))
    assert behavior_events.prune_old_events(conn, days=90, now=now) == 1
    left = [r["event_type"] for r in conn.execute("SELECT event_type FROM user_behavior_events WHERE user_id = ?", (alice_id,))]
    assert left == ["job_like"]

    # Insert another >90-day event and confirm daily.run_web() prunes it and records report field.
    behavior_events.record_event(conn, alice_id, "job_bookmark", "job", job_id=j1, created_at=datetime.now(timezone.utc) - timedelta(days=100))
    from contextlib import nullcontext
    from app import custom_sources, source_config
    from app.config import load_settings

    monkeypatch.setattr(source_config, "is_due", lambda *a, **kw: False)
    monkeypatch.setattr(daily, "web_client", lambda s: nullcontext(None))
    monkeypatch.setattr(custom_sources, "run_due_custom_sources", lambda *a, **kw: {"new": 0})
    monkeypatch.setattr(daily, "_cleanup_old_sessions", lambda c: {"deleted": 0, "failed": 0, "skipped": 0})
    report = daily.run_web(conn, load_settings())
    assert report["prunedBehaviorEvents"] == 1
    assert conn.execute("SELECT COUNT(*) FROM user_behavior_events WHERE user_id = ?", (alice_id,)).fetchone()[0] == 1


def test_app_js_external_links_tracking_and_syntax():
    app_js = Path(__file__).resolve().parents[2] / "prototype_web_demo" / "app.js"
    text = app_js.read_text(encoding="utf-8")
    assert text.count('data-behavior-event="apply_click"') == 3
    assert text.count('data-behavior-event="direct_click"') == 2
    assert text.count("data-behavior-job-id=") == 5
    assert text.count("function reportBehaviorClick(") == 1
    assert "navigator.sendBeacon(" in text
    assert "keepalive: true" in text
    assert 'document.addEventListener("auxclick", onBehaviorLinkClick)' in text
    # S4-⑤: sendBeacon is wrapped in its own try/catch so thrown exceptions fall back to fetch.
    fn_block = text[text.index("function reportBehaviorClick("):text.index("function onBehaviorLinkClick(")]
    assert "try {\n          sent = navigator.sendBeacon(" in fn_block
    assert "catch (_)" in fn_block and "if (sent) return;" in fn_block
    res = subprocess.run(["node", "--check", str(app_js)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_b1_set_action_blocks_cross_user_private_job(env):
    conn, _, alice_id, bob_id, _, _, _, jbob = env
    alice = _login("alice", "alice-password")
    for kind in ("hide", "bookmark", "like"):
        r = alice.post(f"/api/jobs/job-{jbob}/actions", json={"kind": kind, "on": True})
        assert r.status_code == 404
    assert conn.execute("SELECT COUNT(*) FROM hides WHERE user_id = ?", (alice_id,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM user_behavior_events WHERE user_id = ?", (alice_id,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM user_actions WHERE user_id = ? AND job_id = ?", (alice_id, jbob)).fetchone()[0] == 0
    # Bob can still act on his own private job.
    bob = _login("bob", "bob-password")
    assert bob.post(f"/api/jobs/job-{jbob}/actions", json={"kind": "bookmark", "on": True}).status_code == 200


def test_i4_i5_i6_i7_behavior_event_hardening(env, monkeypatch):
    import sqlite3
    from app import api

    conn, _, alice_id, _, comp_id, j1, _, _ = env
    # j1 already has user insights from fixture; set country and add an X-blogger job via @curated_x.
    conn.execute("UPDATE jobs SET city = '北京', country = '新加坡' WHERE id = ?", (j1,))
    cur = conn.execute(
        """INSERT INTO jobs (dedupe_key, company_id, source, external_id, title, city, location_raw, salary_raw, via, direct_kind, first_seen_at, last_seen_at, status, content_hash)
           VALUES ('x:blogger-1', ?, 'x', 'blogger-1', 'Curated Role', '北京', '北京', '50万', 'curated_x', '博主推荐', ?, ?, 'open', 'hb1')""",
        (comp_id, behavior_events._utc_iso(), behavior_events._utc_iso()),
    )
    jvia = int(cur.lastrowid)
    conn.commit()

    alice = _login("alice", "alice-password")
    # I4: extra fields and >int64 job_id return 422.
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": j1, "extra": "x"}).status_code == 422
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": 10**20}).status_code == 422

    # I7: unfollowed X blogger job returns 404 on both /api/events/behavior and /api/jobs/{ref}/actions.
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": jvia}).status_code == 404
    assert alice.post(f"/api/jobs/job-{jvia}/actions", json={"kind": "bookmark", "on": True}).status_code == 404
    assert alice.post(f"/api/jobs/job-{jvia}/actions", json={"kind": "hide", "on": True}).status_code == 404
    # Follow the blogger -> both endpoints return 200.
    conn.execute(
        "INSERT INTO user_bloggers (user_id, username, x_user_id, name, created_at) VALUES (?, 'curated_x', '999', 'Curated X', ?)",
        (alice_id, behavior_events._utc_iso()),
    )
    conn.commit()
    assert alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": jvia}).status_code == 200
    assert alice.post(f"/api/jobs/job-{jvia}/actions", json={"kind": "bookmark", "on": True}).status_code == 200

    # I5: snapshot persists dimensions + surface even after job row is deleted.
    assert alice.post("/api/events/behavior", json={"event_type": "direct_click", "job_id": j1, "surface": "drawer_direct"}).status_code == 200
    conn.execute("DELETE FROM insights WHERE job_id = ?", (j1,))
    conn.execute("DELETE FROM jobs WHERE id = ?", (j1,))
    conn.commit()
    raw_meta = conn.execute(
        "SELECT meta_json FROM user_behavior_events WHERE user_id = ? AND job_id = ? AND event_type = 'direct_click'",
        (alice_id, j1),
    ).fetchone()[0]
    meta = json.loads(raw_meta)
    assert meta["surface"] == "drawer_direct"
    assert meta["city"] == "北京"
    assert meta["country"] == "新加坡"
    assert meta["company_type"] == "AI Lab"
    assert meta["directions"] == ["后训练", "强化学习"]
    assert meta["salary_raw"] == "60-80W"
    assert meta["level"] == "Senior"
    assert meta["visa"] == "yes"

    # I6: DB OperationalError in record_event does not raise HTTP 500 and calls rollback.
    rollback_called = []
    orig_connect = api.db.connect

    class BoomConn:
        def __init__(self, real):
            self._real = real

        def execute(self, *a, **kw):
            return self._real.execute(*a, **kw)

        def commit(self):
            return self._real.commit()

        def rollback(self):
            rollback_called.append(True)
            return self._real.rollback()

        def close(self):
            return self._real.close()

    monkeypatch.setattr(api.db, "connect", lambda path: BoomConn(orig_connect(path)))
    monkeypatch.setattr(
        behavior_events,
        "record_event",
        lambda *a, **kw: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")),
    )
    res = alice.post("/api/events/behavior", json={"event_type": "apply_click", "job_id": jvia})
    assert res.status_code == 200
    assert res.json() == {"ok": False}
    assert len(rollback_called) >= 1
