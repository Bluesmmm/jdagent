"""Signing in with 邮箱 (a six-digit code sent by mail) or GitHub, besides 账号密码 (auth.py).

The first time an address or a GitHub account signs in, no account has it yet: a sign-up ticket is made, and with a
昵称 it becomes an account that waits for an admin, like 创建账号 on the login page. A signed-in account can bind an
address or a GitHub account to itself (设置 → 账号) and sign in with it from then on.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx

from .config import Settings
from .db import now_iso
from .mailer import code_mail, send_mail

CODE_MINUTES = 10
RESEND_SECONDS = 60
MAX_TRIES = 5  # wrong codes before the code is used up
TICKET_MINUTES = 30
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s.]{2,}$")

GITHUB_AUTHORIZE = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN = "https://github.com/login/oauth/access_token"
GITHUB_API = "https://api.github.com"


class SignInError(Exception):
    pass


class TooSoon(SignInError):
    def __init__(self, seconds: int):
        super().__init__(f"请在 {seconds} 秒后重新获取")
        self.seconds = seconds


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(t: datetime) -> str:
    return t.isoformat()


def _hash(*parts: str) -> str:
    return hashlib.sha256(":".join(parts).encode("utf-8")).hexdigest()


def normalize_email(raw: str) -> str:
    email = str(raw or "").strip().lower()
    if not EMAIL.match(email):
        raise SignInError("邮箱格式有误")
    return email


# ---------- 邮箱验证码 ----------
def send_code(conn: sqlite3.Connection, settings: Settings, email: str, *, mailer=None) -> None:
    """Mail a fresh code to the address. Raises TooSoon within a minute of the last one."""
    mailer = mailer or send_mail
    row = conn.execute("SELECT sent_at FROM login_codes WHERE email = ?", (email,)).fetchone()
    now = _now()
    if row:
        waited = (now - datetime.fromisoformat(row["sent_at"])).total_seconds()
        if waited < RESEND_SECONDS:
            raise TooSoon(int(RESEND_SECONDS - waited) + 1)
    code = f"{secrets.randbelow(10 ** 6):06d}"
    subject, text, html = code_mail(code)
    mailer(settings, email, subject, text, html)  # before saving: a code that never went out isn't kept
    conn.execute("""INSERT INTO login_codes (email, code_hash, sent_at, expires_at, attempts) VALUES (?, ?, ?, ?, 0)
                    ON CONFLICT (email) DO UPDATE SET code_hash = excluded.code_hash, sent_at = excluded.sent_at,
                                                      expires_at = excluded.expires_at, attempts = 0""",
                 (email, _hash(email, code), _iso(now), _iso(now + timedelta(minutes=CODE_MINUTES))))
    conn.commit()


def check_code(conn: sqlite3.Connection, email: str, code: str) -> bool:
    """True once for the right code within its 10 minutes; five wrong tries use the code up."""
    code = re.sub(r"\s", "", str(code or ""))
    row = conn.execute("SELECT * FROM login_codes WHERE email = ?", (email,)).fetchone()
    if not row or datetime.fromisoformat(row["expires_at"]) < _now() or row["attempts"] >= MAX_TRIES:
        return False
    if hmac.compare_digest(row["code_hash"], _hash(email, code)):
        conn.execute("DELETE FROM login_codes WHERE email = ?", (email,))
        conn.commit()
        return True
    conn.execute("UPDATE login_codes SET attempts = attempts + 1 WHERE email = ?", (email,))
    conn.commit()
    return False


# ---------- sign-up tickets ----------
def make_ticket(conn: sqlite3.Connection, kind: str, *, email: str | None = None, github_id: str | None = None,
                github_login: str | None = None, name: str | None = None, link_user_id: int | None = None) -> str:
    token = secrets.token_urlsafe(24)
    conn.execute("DELETE FROM signup_tickets WHERE expires_at < ?", (now_iso(),))
    conn.execute("""INSERT INTO signup_tickets (token_hash, kind, email, github_id, github_login, name, link_user_id, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                 (_hash(token), kind, email, github_id, github_login, (name or "")[:40], link_user_id,
                  _iso(_now() + timedelta(minutes=TICKET_MINUTES))))
    conn.commit()
    return token


def take_ticket(conn: sqlite3.Connection, token: str) -> dict | None:
    """The ticket's fields, once; None when it is unknown or older than half an hour."""
    if not token or len(token) > 100:
        return None
    row = conn.execute("SELECT * FROM signup_tickets WHERE token_hash = ?", (_hash(token),)).fetchone()
    if not row:
        return None
    conn.execute("DELETE FROM signup_tickets WHERE token_hash = ?", (_hash(token),))
    conn.commit()
    if datetime.fromisoformat(row["expires_at"]) < _now():
        return None
    return dict(row)


# ---------- GitHub ----------
def github_ready(settings: Settings) -> bool:
    return bool(settings.github_client_id and settings.github_client_secret)


def github_authorize_url(settings: Settings, state: str, redirect_uri: str, *, select_account: bool = False) -> str:
    params = {"client_id": settings.github_client_id, "redirect_uri": redirect_uri,
              "scope": "read:user user:email", "state": state, "allow_signup": "true"}
    if select_account:
        params["prompt"] = "select_account"
    return GITHUB_AUTHORIZE + "?" + urlencode(params)


def github_identity(settings: Settings, code: str, redirect_uri: str, http: httpx.Client | None = None) -> dict:
    """Trade the code GitHub sent back for who signed in: {id, login, name, email}."""
    own = http is None
    http = http or httpx.Client(timeout=15)
    try:
        token = http.post(GITHUB_TOKEN, headers={"Accept": "application/json"}, data={
            "client_id": settings.github_client_id, "client_secret": settings.github_client_secret,
            "code": code, "redirect_uri": redirect_uri}).json().get("access_token")
        if not token:
            raise SignInError("GitHub 未授权本次登录")
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        user = http.get(f"{GITHUB_API}/user", headers=headers).json()
        if not user.get("id"):
            raise SignInError("未能获取 GitHub 账号信息")
        email = user.get("email")
        if not email:
            try:
                emails = http.get(f"{GITHUB_API}/user/emails", headers=headers).json()
                email = next((e["email"] for e in emails if isinstance(e, dict) and e.get("primary") and e.get("verified")), None)
            except (httpx.HTTPError, ValueError, KeyError):
                email = None
        return {"id": str(user["id"]), "login": str(user.get("login") or ""), "name": str(user.get("name") or ""),
                "email": (email or "").lower() or None}
    except (httpx.HTTPError, ValueError) as exc:
        raise SignInError("无法连接 GitHub，请稍后重试") from exc
    finally:
        if own:
            http.close()
