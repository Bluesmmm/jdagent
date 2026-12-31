"""Accounts for the board. Everything (the board, its data, the live browser view) needs a signed-in session.

You sign in with 邮箱 (a code by mail), GitHub, or 账号密码 (signin.py has the first two). Passwords are kept as
scrypt hashes; an account made with 邮箱 or GitHub has none until it sets one. A session is a random token in an
HttpOnly cookie; the server keeps only its SHA-256. Anyone who can reach the login page may create an account (with
a 昵称), but it waits for an admin to let it in; the admin account itself is added on the server
(`python -m app.cli add-user NAME --admin`). Members change their own board; admins also run the board's sources,
the accounts and the 平台 page. Wrong passwords lock an account for a while.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone

from .db import now_iso

COOKIE = "board_session"
SESSION_DAYS = 1  # 24-hour sign-in lifetime
MIN_PASSWORD = 8
MAX_FAILS = 5
LOCK_SECONDS = 15 * 60
USERNAME = re.compile(r"^[\w.@-]{2,40}$")  # letters (any script), digits, _ . @ -
NO_PASSWORD = "!"  # accounts made with 邮箱 or GitHub, until they set a password; never matches one
MAX_NICKNAME = 20

_DUMMY_HASH = None  # spent on unknown usernames so they take as long as known ones


class AuthError(ValueError):
    pass


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        expected = base64.b64decode(digest)
        got = hashlib.scrypt(password.encode("utf-8"), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected)


def check_new_password(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"密码不得少于 {MIN_PASSWORD} 位")
    if len(password) > 200:
        raise AuthError("密码长度超出限制")


def clean_nickname(name: str) -> str:
    """昵称: what the board calls you. Spaces are squeezed; control characters aren't allowed."""
    name = re.sub(r"\s+", " ", str(name or "")).strip()
    if not name:
        raise AuthError("请输入昵称")
    if len(name) > MAX_NICKNAME:
        raise AuthError(f"昵称不得超过 {MAX_NICKNAME} 个字符")
    if any(unicodedata.category(ch)[0] == "C" for ch in name):
        raise AuthError("昵称包含不支持的字符")
    return name


def display_name(user: dict) -> str:
    return (user.get("nickname") or "").strip() or user.get("username") or ""


def free_username(conn: sqlite3.Connection, base: str) -> str:
    """An account name nobody has, made from an email's first part or a GitHub login (for 账号密码 later)."""
    stem = re.sub(r"[^\w.@-]", "", base or "")[:32].strip(".-") or "user"
    if len(stem) < 2:
        stem = f"{stem}_1"
    name, n = stem, 1
    while conn.execute("SELECT 1 FROM users WHERE username = ? COLLATE NOCASE", (name,)).fetchone():
        n += 1
        name = f"{stem}{n}"
    return name


def has_users(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def create_user(conn: sqlite3.Connection, username: str, password: str | None, *, admin: bool = False,
                pending: bool = False, nickname: str | None = None, email: str | None = None,
                github_id: str | None = None, github_login: str | None = None) -> int:
    """A new account. `password` None: one made with 邮箱 or GitHub, which signs in that way until it sets one."""
    username = username.strip()
    if not USERNAME.match(username):
        raise AuthError("账号须为 2–40 个字符，可包含字母、数字、中文及 _ . @ -")
    if password is not None:
        check_new_password(password)
    nickname = clean_nickname(nickname) if nickname is not None else None
    if conn.execute("SELECT 1 FROM users WHERE username = ? COLLATE NOCASE", (username,)).fetchone():
        raise AuthError("该账号已存在")
    if email and conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
        raise AuthError("该邮箱已注册")
    if github_id and conn.execute("SELECT 1 FROM users WHERE github_id = ?", (github_id,)).fetchone():
        raise AuthError("该 GitHub 账号已注册")
    cur = conn.execute(
        """INSERT INTO users (username, password_hash, role, status, created_at, nickname, email, github_id, github_login)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (username, hash_password(password) if password is not None else NO_PASSWORD, "admin" if admin else "member",
         "pending" if pending else "active", now_iso(), nickname, email, github_id, github_login))
    conn.commit()
    return cur.lastrowid


def has_password(conn: sqlite3.Connection, user_id: int) -> bool:
    row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
    return bool(row) and row["password_hash"] != NO_PASSWORD


def set_nickname(conn: sqlite3.Connection, user_id: int, nickname: str) -> str:
    nickname = clean_nickname(nickname)
    conn.execute("UPDATE users SET nickname = ? WHERE id = ?", (nickname, user_id))
    conn.commit()
    return nickname


def set_password(conn: sqlite3.Connection, user_id: int, password: str, *, keep_token: str | None = None) -> None:
    """New password; every other session of the account is signed out."""
    check_new_password(password)
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), user_id))
    keep = _token_hash(keep_token) if keep_token else ""
    conn.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (user_id, keep))
    conn.commit()


def check_login(conn: sqlite3.Connection, username: str, password: str) -> dict | None:
    global _DUMMY_HASH
    row = conn.execute("SELECT * FROM users WHERE username = ? COLLATE NOCASE", (username.strip(),)).fetchone()
    if row is None or row["password_hash"] == NO_PASSWORD:
        _DUMMY_HASH = _DUMMY_HASH or hash_password(secrets.token_hex(8))
        verify_password(password, _DUMMY_HASH)
        return None
    return dict(row) if verify_password(password, row["password_hash"]) else None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


JOB_TABLES = ("actions", "scores", "job_insights", "user_actions", "insights", "user_jobs", "job_facts", "job_translations")  # rows that point at a job


def delete_account(conn: sqlite3.Connection, user_id: int) -> bool:
    """Take an account away with everything it kept: sessions, preferences and 求职画像, resumes and their scores, the
    model's notes and its marks on jobs, conversations, the text of uploaded files, its logins on BOSS直聘 and the like,
    and the jobs only it could see (added by hand or found through its logins). False when there is no such account."""
    if not conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone():
        return False
    own_jobs = conn.execute("SELECT id, source, external_id FROM jobs WHERE owner_id = ?", (user_id,)).fetchall()
    mem_row = conn.execute("SELECT memory_file FROM memory_settings WHERE user_id = ?", (user_id,)).fetchone()
    mem_file = mem_row["memory_file"] if mem_row else None
    with conn:
        conn.execute("DELETE FROM scores WHERE resume_id IN (SELECT id FROM resumes WHERE user_id = ?)", (user_id,))
        conn.execute("DELETE FROM messages WHERE conversation_id IN (SELECT id FROM conversations WHERE user_id = ?)",
                     (user_id,))
        conn.execute(
            "DELETE FROM conversation_compactions WHERE conversation_id IN (SELECT id FROM conversations WHERE user_id = ?)",
            (user_id,),
        )
        conn.execute("DELETE FROM conversation_old_sessions WHERE user_id = ?", (user_id,))
        for table in ("insights", "user_jobs", "user_actions", "profiles", "user_files", "conversations", "preferences",
                      "resumes", "site_logins", "site_wishes", "feedback", "user_companies", "company_suggestions",
                      "user_bloggers", "blogger_suggestions", "blogger_batches", "company_tastes", "company_batches", "hides", "hide_lessons",
                      "memory_settings", "memory_rollouts", "memory_conflicts", "memory_suppressed",
                      "user_behavior_events", "memory_behavior_state",
                      "custom_sources", "source_configs",
                      "sessions"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM agent_state WHERE site LIKE ?", (f"%@{user_id}",))  # its looks at those sites
        conn.execute("DELETE FROM runs WHERE kind LIKE ?", (f"agent:%@{user_id}",))
        conn.execute("DELETE FROM signup_tickets WHERE link_user_id = ?", (user_id,))
        conn.execute("UPDATE events SET user_id = NULL WHERE user_id = ?", (user_id,))  # the 流水 stays, nameless
        conn.execute("UPDATE llm_calls SET user_id = NULL WHERE user_id = ?", (user_id,))
        for job in own_jobs:
            job_id = job["id"]
            for table in JOB_TABLES:
                conn.execute(f"DELETE FROM {table} WHERE job_id = ?", (job_id,))
            if job["external_id"]:
                conn.execute(
                    "DELETE FROM postings WHERE source = ? AND external_id = ?",
                    (job["source"], job["external_id"]),
                )
            conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    from . import memory, soft_memory

    soft_memory._cancel_user_timers(user_id)
    memory.cancel_user_timer(user_id)
    soft_memory.unlink_user_files(conn, mem_file, user_id)
    return True


def new_session(conn: sqlite3.Connection, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    cutoff = (now - timedelta(days=SESSION_DAYS)).isoformat()
    now_str = now.isoformat()
    conn.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                 (_token_hash(token), user_id, now_str, (now + timedelta(days=SESSION_DAYS)).isoformat()))
    conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_str, user_id))
    conn.execute("DELETE FROM sessions WHERE expires_at <= ? OR created_at <= ?", (now_str, cutoff))
    conn.commit()
    return token


def session_user(conn: sqlite3.Connection, token: str | None) -> dict | None:
    if not token or len(token) > 100:
        return None
    now = datetime.now(timezone.utc).replace(microsecond=0)
    cutoff = (now - timedelta(days=SESSION_DAYS)).isoformat()
    row = conn.execute(
        """SELECT u.id, u.username, u.role, u.nickname FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token_hash = ? AND s.expires_at > ? AND s.created_at > ? AND u.status = 'active'""",
        (_token_hash(token), now.isoformat(), cutoff)).fetchone()
    return dict(row) if row else None


def end_session(conn: sqlite3.Connection, token: str | None) -> None:
    if token:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))
        conn.commit()


class Throttle:
    """Counts wrong passwords per account (in memory): MAX_FAILS within LOCK_SECONDS locks the account that long."""

    def __init__(self, max_fails: int = MAX_FAILS, window: float = LOCK_SECONDS, clock=time.monotonic):
        self.max_fails = max_fails
        self.window = window
        self.clock = clock
        self.fails: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def _recent(self, key: str) -> list[float]:
        now = self.clock()
        recent = [t for t in self.fails.get(key, []) if now - t < self.window]
        self.fails[key] = recent
        return recent

    def wait_seconds(self, key: str) -> int:
        with self.lock:
            recent = self._recent(key)
            if len(recent) < self.max_fails:
                return 0
            return max(1, int(self.window - (self.clock() - recent[0])))

    def failed(self, key: str) -> None:
        with self.lock:
            self._recent(key).append(self.clock())

    def clear(self, key: str) -> None:
        with self.lock:
            self.fails.pop(key, None)
