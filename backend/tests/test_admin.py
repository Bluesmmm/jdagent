"""The 平台 page: spend per day, purpose and account; runs and the activity log; accounts and their roles."""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import admin, db
from app.auth import Throttle, create_user
from app.pipeline import finish_run, start_run

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)  # 17:00 in Singapore


def call(conn, when, purpose, cny, user_id=None, ok=1):
    conn.execute("""INSERT INTO llm_calls (purpose, model, ok, cost_cny, latency_ms, created_at, user_id)
                    VALUES (?, 'glm-5.3-flash', ?, ?, 10, ?, ?)""", (purpose, ok, cny, when, user_id))
    conn.commit()


@pytest.fixture
def board(tmp_path):
    conn = db.connect(tmp_path / "a.db")
    boss = create_user(conn, "Boss", "admin-password-1", admin=True, nickname="老板")
    member = create_user(conn, "mia", "member-password-1", nickname="米娅")
    create_user(conn, "late", "member-password-2", pending=True, nickname="新人", email="late@x.co")
    yield conn, boss, member
    conn.close()


def test_spend_is_counted_per_singapore_day_purpose_and_account(board):
    conn, boss, member = board
    call(conn, "2026-12-18T08:00:00+00:00", "score", 0.30, member)  # today 16:00 SGT
    call(conn, "2026-12-17T17:00:00+00:00", "ocr", 0.05, member)    # today 01:00 SGT, though 17 Dec in UTC
    call(conn, "2026-12-17T15:00:00+00:00", "x-classify", 0.10)     # yesterday 23:00 SGT: the board's own
    call(conn, "2026-12-18T08:30:00+00:00", "score", 0, member, ok=0)  # a failed call costs nothing
    call(conn, "2026-11-30T08:00:00+00:00", "score", 9.99, member)  # last month, outside the 14 days
    out = admin.overview(conn, boss, now=NOW)
    assert out["days"][-1] == "12/18" and len(out["spendByDay"]) == 14
    assert out["spendByDay"][-1] == 0.35 and out["spendByDay"][-2] == 0.1
    assert out["today"] == {"spend": 0.35, "calls": 3, "failedCalls": 1, "asks": 0, "newJobs": 0, "scored": 0,
                            "activeAccounts": out["today"]["activeAccounts"]}
    assert out["month"]["spend"] == 0.45
    assert out["spendByPurpose"] == [{"label": "匹配评分", "cny": 0.3}, {"label": "X 招聘帖", "cny": 0.1},
                                     {"label": "简历解析", "cny": 0.05}]
    accounts = {a["username"]: a for a in out["accounts"]}
    assert accounts["mia"]["spend"] == 0.35 and accounts["Boss"]["spend"] == 0
    assert accounts["late"]["pending"] and accounts["late"]["ways"] == ["账号密码", "邮箱"]
    assert out["accounts"][0]["username"] == "late"  # waiting ones first
    assert out["accountsCount"] == {"active": 2, "pending": 1, "admins": 1}


def test_runs_and_the_activity_log_read_as_plain_lines(board):
    conn, boss, member = board
    rid = start_run(conn, "collect")
    finish_run(conn, rid, False, {"Sea": {"new": 3, "fetched": 40}, "Mistral": {"new": 1, "fetched": 9},
                                  "Binance": {"error": "403"}, "Intel": {"skipped": "暂不支持"}})
    rid = start_run(conn, "x")
    finish_run(conn, rid, True, {"fetched": 120, "jobs": 4, "new": 2})
    conn.execute("INSERT INTO runs (kind, started_at, finished_at, ok, summary) VALUES (?, ?, ?, 1, ?)",
                 (f"agent:boss@{member}", "2026-12-18T01:30:00+00:00", "2026-12-18T01:41:00+00:00",
                  '{"status": "ok", "opened": 6, "kept": 2}'))
    rid = start_run(conn, "score")  # scoring isn't a row of its own: it shows in the daily numbers
    finish_run(conn, rid, True, {"scored": 7, "failed": [], "user_id": member})
    conn.commit()
    db.log_event(conn, member, "upload", "PDF · 打码 5 处")
    db.log_event(conn, None, "login", "x")
    out = admin.overview(conn, boss)
    runs = [(r["label"], r["detail"], r["status"]) for r in out["runs"]]
    assert runs == [("BOSS直聘 · 米娅", "浏览 6 个，收录 2 个", "ok"),
                    ("X 直招", "检索 120 条，其中 4 条为招聘信息", "ok"),
                    ("公司官网", "更新 2 家，新增岗位 4 个，1 家失败", "warn")]
    assert next(r for r in out["runs"] if r["label"].startswith("BOSS"))["minutes"] == 11
    assert out["scoredByDay"][-1] == 7
    assert out["events"][0]["who"] == "已移除的账号" and out["events"][1] == {"who": "米娅", "what": "上传文件", "detail": "PDF · 打码 5 处",
                                                                    "ago": out["events"][1]["ago"]}


def test_admins_change_roles_but_never_their_own(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "r.db"))
    from app import api

    monkeypatch.setattr(api, "throttle", Throttle())
    conn = db.connect(tmp_path / "r.db")
    boss = create_user(conn, "Boss", "admin-password-1", admin=True)
    member = create_user(conn, "mia", "member-password-1")
    client = TestClient(api.app)
    client.post("/api/auth/login", json={"username": "Boss", "password": "admin-password-1"})
    assert client.post(f"/api/accounts/{boss}/role", json={"admin": False}).status_code == 409
    assert client.post(f"/api/accounts/{member}/role", json={"admin": True}).status_code == 200
    assert conn.execute("SELECT role FROM users WHERE id = ?", (member,)).fetchone()["role"] == "admin"
    assert client.post("/api/accounts/999/role", json={"admin": True}).status_code == 404
    detail = conn.execute("SELECT detail FROM events WHERE kind = 'role'").fetchone()["detail"]
    assert detail == "mia → 管理员"
    other = TestClient(api.app)
    other.post("/api/auth/login", json={"username": "mia", "password": "member-password-1"})
    assert other.get("/api/admin/overview").status_code == 200  # an admin now


def test_the_same_thing_done_again_right_after_shows_once(board):
    conn, boss, member = board
    for _ in range(3):
        db.log_event(conn, member, "login", "账号密码")
    db.log_event(conn, member, "upload", "PDF")
    db.log_event(conn, member, "login", "账号密码")
    events = admin.overview(conn, boss)["events"]
    assert [(e["what"], e.get("times")) for e in events] == [("登录", None), ("上传文件", None), ("登录", 3)]
    call(conn, "2026-12-18T08:00:00+00:00", "ocr", 0.0004, member)  # rounds to ¥0.00: not a row of 钱花在哪
    assert admin.overview(conn, boss, now=NOW)["spendByPurpose"] == []


def test_runs_and_events_paginate_past_the_initial_page(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "p.db"))
    from app import api

    monkeypatch.setattr(api, "throttle", Throttle())
    conn = db.connect(tmp_path / "p.db")
    boss = create_user(conn, "Boss", "admin-password-1", admin=True)
    member = create_user(conn, "mia", "member-password-1", nickname="米娅")

    # 30 finished non-score runs + 1 score run (excluded from list & total) + 1 unfinished run (excluded)
    for i in range(30):
        rid = start_run(conn, "x")
        finish_run(conn, rid, True, {"fetched": i, "jobs": 1, "new": 0})
    sid = start_run(conn, "score")
    finish_run(conn, sid, True, {"scored": 2, "failed": [], "user_id": member})
    start_run(conn, "collect")

    # 250 raw events collapsing across >100-row batch boundary and >40 collapsed rows
    # Oldest: 2 uploads, then 220 consecutive identical logins (exceeds old LIMIT 200), then 42 distinct uploads
    db.log_event(conn, member, "upload", "oldest-a")
    db.log_event(conn, member, "upload", "oldest-b")
    for _ in range(220):
        db.log_event(conn, member, "login", "账号密码")
    for i in range(42):
        db.log_event(conn, member, "upload", f"file-{i}")

    client = TestClient(api.app)
    client.post("/api/auth/login", json={"username": "mia", "password": "member-password-1"})
    assert client.get("/api/admin/runs").status_code == 403
    assert client.get("/api/admin/events").status_code == 403

    adm = TestClient(api.app)
    adm.post("/api/auth/login", json={"username": "Boss", "password": "admin-password-1"})
    ov = adm.get("/api/admin/overview").json()

    # Runs: page 1 has 24, total 30, page 2 has remaining 6 with zero overlap
    assert len(ov["runs"]) == 24 and ov["runsTotal"] == 30 and ov["runsHasMore"] is True
    r2 = adm.get(f"/api/admin/runs?before_id={ov['runsNextBeforeId']}&limit=30").json()
    assert len(r2["items"]) == 6 and r2["hasMore"] is False and r2["nextBeforeId"] is None
    all_run_ids = [r["id"] for r in ov["runs"]] + [r["id"] for r in r2["items"]]
    assert len(all_run_ids) == 30 and len(set(all_run_ids)) == 30
    assert "检索 29 条" in ov["runs"][0]["detail"] and "检索 0 条" in r2["items"][-1]["detail"]

    # Limit clamping
    assert len(adm.get("/api/admin/runs?limit=500").json()["items"]) == 30
    assert len(adm.get("/api/admin/runs?limit=0").json()["items"]) == 1

    # Events: 2 login events + 42 uploads + 220 identical logins + 2 oldest uploads = 266 total.
    # Page 1 has 40 collapsed items (Boss login, mia login, file-41 .. file-4);
    # Page 2 keeps the remaining uploads and the 220-login streak intact.
    assert len(ov["events"]) == 40 and ov["eventsTotal"] == 266 and ov["eventsHasMore"] is True
    assert ov["events"][0]["what"] == "登录" and ov["events"][2]["detail"] == "file-41" and ov["events"][-1]["detail"] == "file-4"
    e2 = adm.get(f"/api/admin/events?before_id={ov['eventsNextBeforeId']}&limit=40").json()
    assert e2["hasMore"] is False and e2["nextBeforeId"] is None
    assert [(e["what"], e["detail"], e.get("times")) for e in e2["items"]] == [
        ("上传文件", "file-3", None),
        ("上传文件", "file-2", None),
        ("上传文件", "file-1", None),
        ("上传文件", "file-0", None),
        ("登录", "账号密码", 220),
        ("上传文件", "oldest-b", None),
        ("上传文件", "oldest-a", None),
    ]
    assert sum(e.get("times", 1) for e in ov["events"] + e2["items"]) == ov["eventsTotal"]
    conn.close()


def test_events_pagination_never_splits_a_streak_at_page_boundary(board):
    conn, boss, member = board
    for _ in range(3):
        db.log_event(conn, member, "login", "A")
    for _ in range(2):
        db.log_event(conn, member, "upload", "B")
    db.log_event(conn, member, "login", "C")

    p1 = admin.list_events(conn, limit=1)
    assert [(e["detail"], e.get("times")) for e in p1["items"]] == [("C", None)] and p1["hasMore"] is True
    p2 = admin.list_events(conn, before_id=p1["nextBeforeId"], limit=1)
    assert [(e["detail"], e.get("times")) for e in p2["items"]] == [("B", 2)] and p2["hasMore"] is True
    p3 = admin.list_events(conn, before_id=p2["nextBeforeId"], limit=1)
    assert [(e["detail"], e.get("times")) for e in p3["items"]] == [("A", 3)] and p3["hasMore"] is False
    assert p3["nextBeforeId"] is None
