"""What is each account's own: preferences, the 求职画像 from the interview, resumes, and the switches for the sites it
logs in to itself (logins.py). Plus the board's own source switches, 官网 and X 直招, which everyone shares (only
admins change them)."""
from __future__ import annotations

import json
import sqlite3

from . import db, logins
from .db import OWNER_ID, now_iso
from .prefs import DEFAULT_SETTINGS, effective_settings


BOARD_SOURCES = ("官网", "X 直招")  # the board's switches; the rest belong to each account


def get_sources(conn: sqlite3.Connection) -> dict:
    """The board's source switches (数据源 page). Before they had their own place, they were in the first account's
    preferences. The login sites' entries here are only defaults; user_settings puts each account's own in."""
    row = conn.execute("SELECT value FROM meta WHERE key = 'sources'").fetchone()
    stored = json.loads(row["value"]) if row else (db.latest_preferences(conn, OWNER_ID) or {}).get("sources") or {}
    return effective_settings({"sources": stored})["sources"]


def set_sources(conn: sqlite3.Connection, sources: dict) -> dict:
    """Saves the board's switches (官网, X 直招); the login sites' are each account's, set with set_own_sources."""
    merged = {**get_sources(conn), **{k: bool(v) for k, v in sources.items() if k in BOARD_SOURCES}}
    conn.execute("INSERT INTO meta (key, value) VALUES ('sources', ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                 (json.dumps(merged, ensure_ascii=False),))
    conn.commit()
    return merged


def set_own_sources(conn: sqlite3.Connection, user_id: int, sources: dict) -> None:
    """The account's own switches for BOSS直聘, 脉脉 and LinkedIn."""
    logins.set_switches(conn, user_id, sources)


def user_settings(conn: sqlite3.Connection, user_id: int = OWNER_ID) -> dict:
    """One account's preferences over the defaults, with the board's source switches and its own login-site ones."""
    settings = effective_settings(db.latest_preferences(conn, user_id))
    settings["sources"] = {**get_sources(conn), **logins.switches(conn, user_id)}
    return settings


def get_profile(conn: sqlite3.Connection, user_id: int) -> dict:
    row = conn.execute("SELECT * FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
    if not row:
        return {"summary": "", "keywords": [], "concerns": [], "onboarded": False, "interview": None}
    return {"summary": row["summary"] or "", "keywords": json.loads(row["keywords"] or "[]"),
            "concerns": json.loads(row["concerns"] or "[]"), "onboarded": bool(row["onboarded_at"]),
            "interview": json.loads(row["interview"]) if row["interview"] else None}


def save_profile(conn: sqlite3.Connection, user_id: int, **fields) -> dict:
    """Update the given profile fields (summary, keywords, concerns, interview, onboarded)."""
    current = get_profile(conn, user_id)
    summary = fields.get("summary", current["summary"])
    keywords = fields.get("keywords", current["keywords"])
    concerns = fields.get("concerns", current["concerns"])
    interview = fields.get("interview", current["interview"])
    row = conn.execute("SELECT onboarded_at FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
    onboarded_at = row["onboarded_at"] if row else None
    if "onboarded" in fields:
        onboarded_at = (onboarded_at or now_iso()) if fields["onboarded"] else None
    conn.execute(
        """INSERT INTO profiles (user_id, summary, keywords, concerns, interview, onboarded_at) VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT (user_id) DO UPDATE SET summary = excluded.summary, keywords = excluded.keywords,
             concerns = excluded.concerns, interview = excluded.interview, onboarded_at = excluded.onboarded_at""",
        (user_id, summary, json.dumps(keywords, ensure_ascii=False), json.dumps(concerns, ensure_ascii=False),
         json.dumps(interview, ensure_ascii=False) if interview is not None else None, onboarded_at))
    conn.commit()
    return get_profile(conn, user_id)


def onboarded(conn: sqlite3.Connection, user: dict) -> bool:
    """The board's first account set things up before there was an interview; everyone else does the interview."""
    if user["id"] == OWNER_ID and conn.execute("SELECT 1 FROM resumes WHERE user_id = ?", (OWNER_ID,)).fetchone():
        return True
    return get_profile(conn, user["id"])["onboarded"]


def save_resume(conn: sqlite3.Connection, user_id: int, text: str, *, name: str = "我的简历", placeholder: bool = False) -> str:
    """The account's main resume (one per account from the interview; the first account keeps its own two)."""
    rid = f"u{user_id}-main"
    lang = "EN" if sum(ch.isascii() for ch in text[:2000]) > 0.8 * max(1, len(text[:2000])) else "中文"
    conn.execute(
        """INSERT INTO resumes (id, user_id, name, lang, text, placeholder, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (id) DO UPDATE SET name = excluded.name, lang = excluded.lang, text = excluded.text,
             placeholder = excluded.placeholder, updated_at = excluded.updated_at""",
        (rid, user_id, name, lang, text.strip(), int(placeholder), now_iso()))
    conn.commit()
    return rid
