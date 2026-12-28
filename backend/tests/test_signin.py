"""Signing in with 邮箱 (a code by mail) and GitHub, 昵称, and binding either to an account in 设置."""
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app import db, signin
from app.auth import Throttle, create_user


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "s.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    for k, v in {"SMTP_HOST": "smtp.test", "SMTP_USER": "noreply@mail.test", "SMTP_PASSWORD": "pw",
                 "MAIL_FROM": "求职助手 <noreply@mail.test>", "GITHUB_CLIENT_ID": "gh-id", "GITHUB_CLIENT_SECRET": "gh-secret"}.items():
        monkeypatch.setenv(k, v)
    from app import api

    for name in ("throttle", "mail_codes"):
        monkeypatch.setattr(api, name, Throttle())
    monkeypatch.setattr(api, "signups", Throttle(max_fails=5, window=3600))
    sent = []
    monkeypatch.setattr(signin, "send_mail", lambda settings, to, subject, text, html=None: sent.append((to, subject, text)))
    conn = db.connect(tmp_path / "s.db")
    create_user(conn, "Boss", "admin-password-1", admin=True, nickname="老板")
    conn.close()
    return TestClient(api.app), sent, tmp_path / "s.db"


def code_in(sent) -> str:
    return re.search(r"\d{6}", sent[-1][1]).group(0)


def admin(client_factory=None):
    from app import api

    c = TestClient(api.app)
    assert c.post("/api/auth/login", json={"username": "Boss", "password": "admin-password-1"}).status_code == 200
    return c


def test_the_login_page_offers_email_and_github_only_once_set_up(site, monkeypatch):
    client, _, _ = site
    assert client.get("/api/auth/methods").json() == {"email": True, "github": True, "password": True}
    for k in ("SMTP_HOST", "GITHUB_CLIENT_ID"):
        monkeypatch.delenv(k)
    assert client.get("/api/auth/methods").json() == {"email": False, "github": False, "password": True}
    assert client.post("/api/auth/email/code", json={"email": "a@b.co"}).status_code == 503
    resp = client.get("/api/auth/github/start", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/login?from=github&result=off"


def test_an_email_code_signs_up_with_a_nickname_then_signs_in_once_approved(site):
    client, sent, path = site
    assert client.post("/api/auth/email/code", json={"email": "not-an-email"}).status_code == 422
    resp = client.post("/api/auth/email/code", json={"email": "  New.Person@Example.COM "})
    assert resp.status_code == 200 and resp.json()["resendIn"] == 60
    to, subject, text = sent[-1]
    assert to == "new.person@example.com" and "10 分钟" in text
    code = code_in(sent)
    # Another code within the minute is refused; the one sent stays good.
    again = client.post("/api/auth/email/code", json={"email": "new.person@example.com"})
    assert again.status_code == 429 and "秒后重新获取" in again.json()["detail"] and len(sent) == 1

    wrong = "000000" if code != "000000" else "111111"
    assert client.post("/api/auth/email/verify", json={"email": "new.person@example.com", "code": wrong}).status_code == 401
    out = client.post("/api/auth/email/verify", json={"email": "new.person@example.com", "code": code}).json()
    assert out["needNickname"] is True and out["name"] == "new.person"
    # The code is used up, and a ticket works once.
    assert client.post("/api/auth/email/verify", json={"email": "new.person@example.com", "code": code}).status_code == 401
    assert client.post("/api/auth/finish", json={"ticket": out["ticket"], "nickname": "  "}).status_code == 422
    assert client.post("/api/auth/finish", json={"ticket": out["ticket"], "nickname": "小新"}).json()["pending"] is True
    assert client.post("/api/auth/finish", json={"ticket": out["ticket"], "nickname": "小新"}).status_code == 410

    conn = db.connect(path)
    row = conn.execute("SELECT * FROM users WHERE email = 'new.person@example.com'").fetchone()
    assert row["nickname"] == "小新" and row["status"] == "pending" and row["username"] == "new.person"
    assert row["password_hash"] == "!"  # no password until they set one

    # Waiting for an admin: the right code says so instead of signing in.
    conn.execute("DELETE FROM login_codes")
    conn.commit()
    client.post("/api/auth/email/code", json={"email": "new.person@example.com"})
    resp = client.post("/api/auth/email/verify", json={"email": "new.person@example.com", "code": code_in(sent)})
    assert resp.status_code == 403 and "等待管理员审核" in resp.json()["detail"]

    boss = admin()
    assert boss.post(f"/api/accounts/{row['id']}/approve").status_code == 200
    conn.execute("DELETE FROM login_codes")
    conn.commit()
    client.post("/api/auth/email/code", json={"email": "new.person@example.com"})
    resp = client.post("/api/auth/email/verify", json={"email": "new.person@example.com", "code": code_in(sent)})
    assert resp.status_code == 200 and "board_session=" in resp.headers["set-cookie"]
    assert client.get("/api/auth/me").json() == {"username": "new.person", "nickname": "小新", "admin": False}
    # Signed in with 邮箱, they set a first password without an old one; then 账号密码 works too.
    assert client.post("/api/auth/password", json={"new": "fresh-password-1"}).status_code == 200
    assert TestClient(client.app).post("/api/auth/login", json={"username": "new.person", "password": "fresh-password-1"}).status_code == 200
    events = [(r["kind"], r["detail"]) for r in conn.execute("SELECT kind, detail FROM events ORDER BY id")]
    assert events[0] == ("signup", "邮箱") and ("approve", "小新") in events and ("login", "邮箱") in events


def test_wrong_codes_use_a_code_up_and_codes_run_out(site, monkeypatch):
    client, sent, path = site
    client.post("/api/auth/email/code", json={"email": "a@b.co"})
    code = code_in(sent)
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(signin.MAX_TRIES):
        client.post("/api/auth/email/verify", json={"email": "a@b.co", "code": wrong})
    # Five wrong tries: even the right code no longer works (and the address is locked for a while).
    assert client.post("/api/auth/email/verify", json={"email": "a@b.co", "code": code}).status_code in (401, 429)

    conn = db.connect(path)
    conn.execute("DELETE FROM login_codes")
    conn.commit()
    from app import api

    monkeypatch.setattr(api, "throttle", Throttle())
    client.post("/api/auth/email/code", json={"email": "c@d.co"})
    code = code_in(sent)
    later = datetime.now(timezone.utc) + timedelta(minutes=signin.CODE_MINUTES + 1)
    monkeypatch.setattr(signin, "_now", lambda: later.replace(microsecond=0))
    assert client.post("/api/auth/email/verify", json={"email": "c@d.co", "code": code}).status_code == 401


def test_codes_are_rate_limited_per_address(site, monkeypatch):
    client, sent, _ = site
    from app import api

    monkeypatch.setattr(api, "mail_codes", Throttle(max_fails=2, window=3600))
    assert client.post("/api/auth/email/code", json={"email": "one@b.co"}).status_code == 200
    assert client.post("/api/auth/email/code", json={"email": "two@b.co"}).status_code == 200
    assert client.post("/api/auth/email/code", json={"email": "three@b.co"}).status_code == 429


def test_a_mail_that_cannot_be_sent_keeps_no_code(site, monkeypatch):
    client, sent, path = site
    from app.mailer import MailError

    def broken(*a, **k):
        raise MailError("down")

    monkeypatch.setattr(signin, "send_mail", broken)
    assert client.post("/api/auth/email/code", json={"email": "x@y.co"}).status_code == 502
    assert db.connect(path).execute("SELECT COUNT(*) AS n FROM login_codes").fetchone()["n"] == 0


def github_round(client, monkeypatch, who, link=False):
    start = client.get("/api/auth/github/start" + ("?link=1" if link else ""), follow_redirects=False)
    assert start.status_code == 303
    url = urlparse(start.headers["location"])
    q = parse_qs(url.query)
    assert url.netloc == "github.com" and q["client_id"] == ["gh-id"] and q["scope"] == ["read:user user:email"]
    assert q["redirect_uri"][0].endswith("/api/auth/github/callback")
    monkeypatch.setattr(signin, "github_identity", lambda settings, code, redirect_uri, http=None: who)
    return client.get(f"/api/auth/github/callback?code=abc&state={q['state'][0]}", follow_redirects=False)


def test_github_signs_up_with_a_nickname_then_signs_in(site, monkeypatch):
    client, _, path = site
    who = {"id": "4242", "login": "octo-cat", "name": "Octo Cat", "email": "octo@example.com"}
    resp = github_round(client, monkeypatch, who)
    assert resp.status_code == 303
    ticket = re.search(r"#ticket=([^&]+)&name=(.*)$", resp.headers["location"])
    assert resp.headers["location"].startswith("/login#") and ticket.group(2) == "Octo%20Cat"
    assert client.post("/api/auth/finish", json={"ticket": ticket.group(1), "nickname": "八爪"}).status_code == 200
    conn = db.connect(path)
    row = conn.execute("SELECT * FROM users WHERE github_id = '4242'").fetchone()
    assert (row["username"], row["nickname"], row["email"], row["status"]) == ("octo-cat", "八爪", "octo@example.com", "pending")

    resp = github_round(client, monkeypatch, who)
    assert resp.headers["location"] == "/login?from=github&result=pending"
    admin().post(f"/api/accounts/{row['id']}/approve")
    resp = github_round(client, monkeypatch, {**who, "login": "octo-renamed"})
    assert resp.headers["location"] == "/" and "board_session=" in resp.headers["set-cookie"]
    assert client.get("/api/auth/me").json()["nickname"] == "八爪"
    assert conn.execute("SELECT github_login FROM users WHERE id = ?", (row["id"],)).fetchone()[0] == "octo-renamed"


def test_github_callbacks_need_the_state_this_browser_was_given(site, monkeypatch):
    client, _, _ = site
    client.get("/api/auth/github/start", follow_redirects=False)
    monkeypatch.setattr(signin, "github_identity", lambda *a, **k: {"id": "1", "login": "x", "name": "", "email": None})
    resp = client.get("/api/auth/github/callback?code=abc&state=forged", follow_redirects=False)
    assert resp.headers["location"] == "/login?from=github&result=expired"
    other = TestClient(client.app)  # never started: no state cookie at all
    assert other.get("/api/auth/github/callback?code=abc&state=x", follow_redirects=False).headers["location"].endswith("expired")


def test_signed_in_you_bind_an_email_and_a_github_account(site, monkeypatch):
    client, sent, path = site
    boss = admin()
    resp = boss.post("/api/me/email/code", json={"email": "boss@corp.co"})
    assert resp.status_code == 200
    assert boss.post("/api/me/email/verify", json={"email": "boss@corp.co", "code": code_in(sent)}).json()["email"] == "boss@corp.co"
    resp = github_round(boss, monkeypatch, {"id": "77", "login": "boss-gh", "name": "", "email": None}, link=True)
    assert resp.headers["location"] == "/?bound=github"
    me = TestClient(client.app)
    me.cookies = boss.cookies
    user = boss.get("/data.js").text
    assert '"email": "boss@corp.co"' in user and '"github": "boss-gh"' in user and '"hasPassword": true' in user
    # Both now sign the same account in.
    conn = db.connect(path)
    conn.execute("DELETE FROM login_codes")
    conn.commit()
    fresh = TestClient(client.app)
    fresh.post("/api/auth/email/code", json={"email": "boss@corp.co"})
    assert fresh.post("/api/auth/email/verify", json={"email": "boss@corp.co", "code": code_in(sent)}).status_code == 200
    assert fresh.get("/api/auth/me").json()["username"] == "Boss"
    # Someone else's address can't be bound.
    create_user(conn, "other", "other-password-1", email="taken@corp.co")
    assert boss.post("/api/me/email/code", json={"email": "taken@corp.co"}).status_code == 409


def test_binding_github_needs_you_signed_in(site):
    client, _, _ = site
    resp = client.get("/api/auth/github/start?link=1", follow_redirects=False)
    assert resp.headers["location"] == "/login?from=github&result=signed-out"


def test_replacing_github_account_prompts_picker_and_checks_conflict(site, monkeypatch):
    client, _, path = site
    boss = admin()
    conn = db.connect(path)
    create_user(conn, "other", "other-password-1", github_id="99", github_login="taken-gh")
    # Plain sign-in does not force account picker; linking/replacing does.
    plain_q = parse_qs(urlparse(client.get("/api/auth/github/start", follow_redirects=False).headers["location"]).query)
    assert "prompt" not in plain_q
    link_q = parse_qs(urlparse(boss.get("/api/auth/github/start?link=1", follow_redirects=False).headers["location"]).query)
    assert link_q.get("prompt") == ["select_account"]
    # Initial bind, then replace with a different account, then conflict rejected.
    resp = github_round(boss, monkeypatch, {"id": "77", "login": "boss-gh", "name": "", "email": None}, link=True)
    assert resp.headers["location"] == "/?bound=github"
    resp = github_round(boss, monkeypatch, {"id": "88", "login": "boss-gh-2", "name": "", "email": None}, link=True)
    assert resp.headers["location"] == "/?bound=github"
    assert '"github": "boss-gh-2"' in boss.get("/data.js").text
    resp = github_round(boss, monkeypatch, {"id": "99", "login": "taken-gh", "name": "", "email": None}, link=True)
    assert resp.headers["location"] == "/?bound=github-taken"
    assert '"github": "boss-gh-2"' in boss.get("/data.js").text


def test_nicknames_are_checked_and_can_be_changed(site):
    client, _, path = site
    boss = admin()
    assert boss.put("/api/me", json={"nickname": "  新的  名字 "}).json()["nickname"] == "新的 名字"
    assert boss.put("/api/me", json={"nickname": "x" * 21}).status_code == 422
    assert boss.put("/api/me", json={"nickname": "a\u0007b"}).status_code == 422
    assert '"nickname": "新的 名字"' in boss.get("/data.js").text


def test_accounts_without_a_password_never_sign_in_with_one(tmp_path):
    from app.auth import check_login, free_username

    conn = db.connect(tmp_path / "p.db")
    create_user(conn, "mailonly", None, email="m@x.co")
    assert check_login(conn, "mailonly", "!") is None and check_login(conn, "mailonly", "") is None
    assert free_username(conn, "mailonly") == "mailonly2" and free_username(conn, "a") == "a_1"
    assert free_username(conn, "中文 名") == "中文名"
