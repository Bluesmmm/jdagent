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
