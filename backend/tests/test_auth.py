import pytest
from fastapi.testclient import TestClient

from app import db
from app.auth import Throttle, create_user, hash_password, verify_password


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "auth.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    from app import api

    monkeypatch.setattr(api, "throttle", Throttle())
    monkeypatch.setattr(api, "signups", Throttle(max_fails=5, window=3600))
    conn = db.connect(tmp_path / "auth.db")
    create_user(conn, "Boss", "admin-password-1", admin=True)
    create_user(conn, "viewer", "member-password-1")
    conn.close()
    return TestClient(api.app)


def login(client, username, password):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def test_nothing_opens_without_signing_in(board):
    for path in ("/api/jobs", "/data.js", "/api/sources", "/api/docs", "/api/auth/me"):
        assert board.get(path).status_code == 401, path
    resp = board.get("/", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/login"
    assert board.get("/app.js", follow_redirects=False).status_code == 303
    page = board.get("/login")
    assert page.status_code == 200 and "<form" in page.text


def test_sign_in_look_around_and_sign_out(board):
    assert login(board, "boss", "wrong-password").status_code == 401
    resp = login(board, "boss", "admin-password-1")  # account names ignore case
    assert resp.status_code == 200
    cookie = resp.headers["set-cookie"]
    assert "board_session=" in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    assert "max-age=86400" in cookie.lower()
    assert board.get("/api/auth/me").json() == {"username": "Boss", "nickname": "Boss", "admin": True}
    assert board.get("/api/jobs").status_code == 200
    assert "window.DEMO_USER = " in board.get("/data.js").text
    assert board.get("/login", follow_redirects=False).status_code == 303  # already signed in
    board.post("/api/auth/logout")
    assert board.get("/api/jobs").status_code == 401


def test_members_change_their_own_board_but_not_the_boards_sources(board):
    login(board, "viewer", "member-password-1")
    assert board.get("/api/jobs").status_code == 200
    assert board.put("/api/preferences", json={"settings": {"minScore": 70}}).status_code == 200
    # Their own BOSS直聘 switch is theirs to turn; the board's 官网 switch stays as it was.
    resp = board.put("/api/preferences", json={"settings": {"sources": {"BOSS直聘": True, "官网": False}}})
    assert resp.status_code == 200
    rows = {r["key"]: r for r in board.get("/api/sources").json()}
    assert list(rows) == ["boss", "maimai", "linkedin", "xhs", "1p3a"] and rows["boss"]["enabled"] is True
    assert "先登录" in board.post("/api/agent/boss/run").json()["detail"]  # their own login, not the admin's
    for method, path, body in (("post", "/api/feishu/push", {"ids": ["job-1"]}), ("post", "/api/x/run", None),
                               ("get", "/api/site-wishes", None), ("get", "/api/accounts", None),
                               ("post", "/api/jobs/import", {"items": [{"text": "x"}]})):
        resp = getattr(board, method)(path, json=body) if body is not None else getattr(board, method)(path)
        assert resp.status_code == 403 and resp.json()["detail"] == "仅限管理员操作", path
    with board.websocket_connect("/api/browser/boss/live") as live:  # their own login view, in a context of their own
        assert live.receive_json()["type"] == "error"  # tests have no browser
    assert board.post("/api/auth/password", json={"old": "member-password-1", "new": "member-password-2"}).status_code == 200


def test_wrong_passwords_lock_the_account_for_a_while(board):
    for _ in range(5):
        assert login(board, "Boss", "nope-nope").status_code == 401
    resp = login(board, "Boss", "admin-password-1")
    assert resp.status_code == 429 and "分钟后重试" in resp.json()["detail"]
    # Another account is not affected.
    assert login(board, "viewer", "member-password-1").status_code == 200


def test_changing_the_password_signs_out_other_sessions(board, tmp_path):
    from app import api

    other = TestClient(api.app)
    login(board, "Boss", "admin-password-1")
    login(other, "Boss", "admin-password-1")
    assert board.post("/api/auth/password", json={"old": "bad", "new": "new-password-1"}).status_code == 403
    assert board.post("/api/auth/password", json={"old": "admin-password-1", "new": "short"}).status_code == 422
    assert board.post("/api/auth/password", json={"old": "admin-password-1", "new": "new-password-1"}).status_code == 200
    assert board.get("/api/jobs").status_code == 200  # this session stays
    assert other.get("/api/jobs").status_code == 401  # the other one is signed out
    board.post("/api/auth/logout")
    assert login(board, "Boss", "admin-password-1").status_code == 401
    assert login(board, "Boss", "new-password-1").status_code == 200


def test_changes_from_other_sites_are_refused(board):
    login(board, "Boss", "admin-password-1")
    resp = board.put("/api/preferences", json={"settings": {}}, headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403
    assert board.put("/api/preferences", json={"settings": {}}, headers={"Origin": "http://testserver"}).status_code == 200


def test_passwords_are_hashed_and_accounts_need_a_real_password(tmp_path):
    stored = hash_password("correct horse battery")
    assert stored.startswith("scrypt$") and "correct" not in stored
    assert verify_password("correct horse battery", stored) and not verify_password("Correct horse battery", stored)
    conn = db.connect(tmp_path / "u.db")
    from app.auth import AuthError

    with pytest.raises(AuthError):
        create_user(conn, "a", "long-enough-pass")  # name too short
    with pytest.raises(AuthError):
        create_user(conn, "someone", "short")
    create_user(conn, "someone", "long-enough-pass")
    with pytest.raises(AuthError):
        create_user(conn, "SOMEONE", "long-enough-pass")  # names ignore case


def test_cli_adds_an_admin_from_standard_input(tmp_path, monkeypatch, capsys):
    import io

    from app import cli

    monkeypatch.setenv("APP_DB", str(tmp_path / "c.db"))
    monkeypatch.setattr("sys.stdin", io.StringIO("pass-with-dots...\n"))
    cli.main(["add-user", "blues", "--admin", "--password-stdin"])
    assert "已添加管理员 blues" in capsys.readouterr().out
    conn = db.connect(tmp_path / "c.db")
    row = conn.execute("SELECT role, password_hash FROM users WHERE username = 'blues'").fetchone()
    assert row["role"] == "admin" and verify_password("pass-with-dots...", row["password_hash"])


def test_new_accounts_wait_for_an_admin(board):
    from app import api

    # A 昵称 is part of signing up.
    assert board.post("/api/auth/signup", json={"username": "newcomer", "password": "new-password-1"}).status_code == 422
    resp = board.post("/api/auth/signup", json={"username": "newcomer", "password": "new-password-1", "nickname": " 新 来的 "})
    assert resp.status_code == 200 and resp.json()["pending"] is True
    assert board.post("/api/auth/signup", json={"username": "NEWCOMER", "password": "x" * 9, "nickname": "又一个"}).status_code == 422
    resp = login(board, "newcomer", "new-password-1")
    assert resp.status_code == 403 and "等待管理员审核" in resp.json()["detail"]
    assert login(board, "newcomer", "wrong-password").status_code == 401  # pending shows only with the right password

    admin = TestClient(api.app)
    login(admin, "Boss", "admin-password-1")
    accounts = admin.get("/api/accounts").json()
    pending = next(a for a in accounts if a["username"] == "newcomer")
    assert accounts[0]["username"] == "newcomer" and pending["pending"] is True
    overview = admin.get("/api/admin/overview").json()
    assert next(a for a in overview["accounts"] if a["username"] == "newcomer")["nickname"] == "新 来的"
    assert admin.post(f"/api/accounts/{pending['id']}/approve").status_code == 200
    assert login(board, "newcomer", "new-password-1").status_code == 200
    assert board.get("/api/accounts").status_code == 403  # members don't see the account list

    me = next(a for a in admin.get("/api/accounts").json() if a["self"])
    assert admin.post(f"/api/accounts/{me['id']}/remove").status_code == 409
    assert admin.post(f"/api/accounts/{pending['id']}/remove").status_code == 200
    assert board.get("/api/jobs").status_code == 401  # removed: signed out


def test_sign_ups_are_rate_limited(board):
    for i in range(5):
        assert board.post("/api/auth/signup", json={"username": f"user{i}", "password": "password-123", "nickname": f"u{i}"}).status_code == 200
    assert board.post("/api/auth/signup", json={"username": "user9", "password": "password-123", "nickname": "u9"}).status_code == 429


def test_cli_makes_a_signed_up_account_an_admin(tmp_path, monkeypatch, capsys):
    from app import cli

    monkeypatch.setenv("APP_DB", str(tmp_path / "m.db"))
    conn = db.connect(tmp_path / "m.db")
    create_user(conn, "Blues", "own-password-1", pending=True)
    cli.main(["make-admin", "blues"])
    assert "现在是管理员" in capsys.readouterr().out
    row = conn.execute("SELECT role, status FROM users WHERE username = 'Blues'").fetchone()
    assert (row["role"], row["status"]) == ("admin", "active")
    with pytest.raises(SystemExit):
        cli.main(["make-admin", "nobody"])


def test_an_account_without_a_nickname_picks_one_as_it_signs_in(board, tmp_path):
    from app import api

    assert board.post("/api/auth/login", json={"username": "Boss", "password": "admin-password-1"}).json()["pickNickname"] is True
    assert "昵称" in board.get("/login?step=nickname", follow_redirects=False).text  # signed in, with that one step to go
    assert board.put("/api/me", json={"nickname": "小林"}).status_code == 200
    assert board.get("/login?step=nickname", follow_redirects=False).headers["location"] == "/"
    again = TestClient(api.app).post("/api/auth/login", json={"username": "Boss", "password": "admin-password-1"})
    assert again.json()["pickNickname"] is False


def test_unbind_email_and_github_guard_last_sign_in_method(board, tmp_path):
    from app.auth import NO_PASSWORD

    conn = db.connect(tmp_path / "auth.db")
    conn.execute("UPDATE users SET email = 'u@example.com', github_id = '12345', github_login = 'octo' WHERE username = 'viewer'")
    conn.commit()
    conn.close()

    login(board, "viewer", "member-password-1")
    # Password + email + GitHub -> unbinding email and GitHub succeeds.
    assert board.delete("/api/me/email").status_code == 200
    assert board.delete("/api/me/email").json() == {"ok": True}  # idempotent when already unbound
    assert board.delete("/api/me/github").status_code == 200
    conn = db.connect(tmp_path / "auth.db")
    row = conn.execute("SELECT email, github_id, github_login FROM users WHERE username = 'viewer'").fetchone()
    conn.close()
    assert (row["email"], row["github_id"], row["github_login"]) == (None, None, None)

    # Only email left -> HTTP 409 prevents lockout.
    conn = db.connect(tmp_path / "auth.db")
    conn.execute("UPDATE users SET email = 'only@example.com', password_hash = ? WHERE username = 'viewer'", (NO_PASSWORD,))
    conn.commit()
    conn.close()
    resp = board.delete("/api/me/email")
    assert resp.status_code == 409 and "请先绑定其他登录方式" in resp.json()["detail"]

    # Only GitHub left -> HTTP 409 prevents lockout.
    conn = db.connect(tmp_path / "auth.db")
    conn.execute("UPDATE users SET email = NULL, github_id = '67890', github_login = 'octo2' WHERE username = 'viewer'")
    conn.commit()
    conn.close()
    resp = board.delete("/api/me/github")
    assert resp.status_code == 409 and "请先绑定其他登录方式" in resp.json()["detail"]


def test_sessions_expire_after_24_hours(tmp_path):
    from datetime import datetime, timedelta, timezone

    from app.auth import new_session, session_user

    conn = db.connect(tmp_path / "s.db")
    uid = create_user(conn, "tester", "password-123")
    token = new_session(conn, uid)
    row = conn.execute("SELECT created_at, expires_at FROM sessions").fetchone()
    created = datetime.fromisoformat(row["created_at"])
    expires = datetime.fromisoformat(row["expires_at"])
    assert expires - created == timedelta(hours=24)
    assert session_user(conn, token)["username"] == "tester"

    now = datetime.now(timezone.utc).replace(microsecond=0)
    # A session created 23h55m ago stays valid.
    conn.execute("UPDATE sessions SET created_at = ?, expires_at = ?",
                 ((now - timedelta(hours=23, minutes=55)).isoformat(), (now + timedelta(days=29)).isoformat()))
    conn.commit()
    assert session_user(conn, token) is not None

    # A legacy 30-day session created 24h01m ago is rejected even if expires_at is still ahead.
    conn.execute("UPDATE sessions SET created_at = ?, expires_at = ?",
                 ((now - timedelta(hours=24, minutes=1)).isoformat(), (now + timedelta(days=29)).isoformat()))
    conn.commit()
    assert session_user(conn, token) is None
    conn.close()
