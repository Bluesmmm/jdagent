"""Each account's own logins on BOSS直聘, 脉脉, LinkedIn, 小红书 and 一亩三分地.

A login is the site's cookies after you logged in, kept per account and encrypted with AES-GCM. The key is COOKIE_KEY
in /root/app.env, so a copy of the database or a backup alone gives nobody a session. The server has one browser, and
it gives every account a context of its own (like a private window), filled with that account's cookies only while
it is in use (browser.Context), so logins never mix.

The 数据源 switch for these sites is per account too; the 官网 and X 直招 switches stay the board's (userprefs).
"""
from __future__ import annotations

import base64
import json
import os
import sqlite3

from .db import now_iso

KEY_ENV = "COOKIE_KEY"
NAMES = {"boss": "BOSS直聘", "maimai": "脉脉", "linkedin": "LinkedIn", "xhs": "小红书", "1p3a": "一亩三分地"}  # site key -> its 数据源 switch


class LoginError(Exception):
    pass


def _box():
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    raw = os.environ.get(KEY_ENV)
    if not raw:
        raise LoginError("登录信息加密服务尚未配置")
    try:
        key = base64.b64decode(raw, validate=True)
    except ValueError as exc:
        raise LoginError("登录信息加密密钥格式有误") from exc
    if len(key) != 32:
        raise LoginError("登录信息加密密钥格式有误")
    return AESGCM(key)


def _aad(user_id: int, site: str) -> bytes:
    """Bound into the encryption, so a saved login can't be moved to another account or site."""
    return f"login:{user_id}:{site}".encode()


def seal(data: bytes, user_id: int, site: str) -> str:
    nonce = os.urandom(12)
    return base64.b64encode(nonce + _box().encrypt(nonce, data, _aad(user_id, site))).decode("ascii")


def unseal(token: str, user_id: int, site: str) -> bytes:
    from cryptography.exceptions import InvalidTag

    try:
        blob = base64.b64decode(token, validate=True)
        return _box().decrypt(blob[:12], blob[12:], _aad(user_id, site))
    except (ValueError, InvalidTag) as exc:
        raise LoginError("登录信息已失效，请重新登录") from exc


def cookies(conn: sqlite3.Connection, user_id: int, site: str) -> list[dict] | None:
    """The account's saved cookies for a site, or None when there is no login to use."""
    row = conn.execute("SELECT cookies FROM site_logins WHERE user_id = ? AND site = ?", (user_id, site)).fetchone()
    if not row or not row["cookies"]:
        return None
    try:
        value = json.loads(unseal(row["cookies"], user_id, site))
    except (LoginError, ValueError):
        return None
    return value if isinstance(value, list) else None


def save(conn: sqlite3.Connection, user_id: int, site: str, cookies: list[dict]) -> None:
    sealed = seal(json.dumps(cookies, ensure_ascii=False).encode(), user_id, site)
    conn.execute("""INSERT INTO site_logins (user_id, site, cookies, saved_at) VALUES (?, ?, ?, ?)
                    ON CONFLICT (user_id, site) DO UPDATE SET cookies = excluded.cookies, saved_at = excluded.saved_at""",
                 (user_id, site, sealed, now_iso()))
    conn.commit()


def forget(conn: sqlite3.Connection, user_id: int, site: str) -> None:
    """退出登录: the saved cookies go; the switch is turned off with them."""
    conn.execute("UPDATE site_logins SET cookies = NULL, saved_at = NULL, enabled = 0 WHERE user_id = ? AND site = ?",
                 (user_id, site))
    conn.commit()


def switches(conn: sqlite3.Connection, user_id: int) -> dict[str, bool]:
    """{switch name: on} for the account, for every site."""
    on = {r["site"]: bool(r["enabled"]) for r in conn.execute(
        "SELECT site, enabled FROM site_logins WHERE user_id = ?", (user_id,))}
    return {name: on.get(site, False) for site, name in NAMES.items()}


def set_switches(conn: sqlite3.Connection, user_id: int, sources: dict) -> None:
    """Saves the account's switches for these sites, given as {switch name: on}; other names are ignored."""
    for site, name in NAMES.items():
        if name in sources:
            conn.execute("""INSERT INTO site_logins (user_id, site, enabled) VALUES (?, ?, ?)
                            ON CONFLICT (user_id, site) DO UPDATE SET enabled = excluded.enabled""",
                         (user_id, site, int(bool(sources[name]))))
    conn.commit()


def switched_on(conn: sqlite3.Connection, site: str) -> list[int]:
    """Accounts that have the site switched on, for the daily look."""
    return [r["user_id"] for r in conn.execute(
        """SELECT l.user_id FROM site_logins l JOIN users u ON u.id = l.user_id
           WHERE l.site = ? AND l.enabled = 1 AND u.status = 'active' ORDER BY l.user_id""", (site,))]
