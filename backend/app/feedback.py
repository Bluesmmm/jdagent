"""意见与建议: what people tell the admins, from 设置 or through Ask Me, and the admins' replies.

People see their own notes and the replies in 设置 (a dot on 设置 marks a reply they haven't read); admins see all of
them on the 平台 page (a dot on 平台 marks new ones), reply, and mark them 已处理.
"""
from __future__ import annotations

import sqlite3

from .db import log_event, now_iso
from .normalize import ago

MAX_TEXT = 2000
STATUSES = ("new", "read", "done")


class FeedbackError(ValueError):
    pass


def add(conn: sqlite3.Connection, user_id: int, text: str, *, source: str = "form", context: str = "") -> dict:
    text = str(text or "").strip()
    if len(text) < 2:
        raise FeedbackError("请输入更详细的内容")
    if len(text) > MAX_TEXT:
        raise FeedbackError(f"内容不得超过 {MAX_TEXT} 个字")
    cur = conn.execute("INSERT INTO feedback (user_id, text, source, context, created_at) VALUES (?, ?, ?, ?, ?)",
                       (user_id, text, source if source in ("form", "askme") else "form", (context or "")[:80], now_iso()))
    conn.commit()
    log_event(conn, user_id, "feedback", text[:60])
    return item(conn, cur.lastrowid)


def _dict(row) -> dict:
    return {"id": row["id"], "text": row["text"], "source": row["source"], "context": row["context"] or "",
            "status": row["status"], "reply": row["reply"] or "", "repliedAgo": ago(row["replied_at"])[0] if row["replied_at"] else "",
            "replySeen": bool(row["reply_seen"]), "ago": ago(row["created_at"])[0], "createdAt": row["created_at"]}


def item(conn: sqlite3.Connection, fid: int) -> dict:
    return _dict(conn.execute("SELECT * FROM feedback WHERE id = ?", (fid,)).fetchone())


def mine(conn: sqlite3.Connection, user_id: int, limit: int = 20) -> list[dict]:
    return [_dict(r) for r in conn.execute("SELECT * FROM feedback WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                                           (user_id, limit))]


def unseen_replies(conn: sqlite3.Connection, user_id: int) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM feedback WHERE user_id = ? AND reply IS NOT NULL AND reply_seen = 0",
                        (user_id,)).fetchone()["n"]


def mark_replies_seen(conn: sqlite3.Connection, user_id: int) -> None:
    conn.execute("UPDATE feedback SET reply_seen = 1 WHERE user_id = ? AND reply IS NOT NULL", (user_id,))
    conn.commit()


def new_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM feedback WHERE status = 'new'").fetchone()["n"]


def everyone(conn: sqlite3.Connection, limit: int = 60) -> list[dict]:
    """For the 平台 page: open ones first, newest first, with who wrote them."""
    rows = conn.execute(
        """SELECT f.*, u.username, u.nickname FROM feedback f LEFT JOIN users u ON u.id = f.user_id
           ORDER BY f.status = 'done', f.id DESC LIMIT ?""", (limit,)).fetchall()
    return [{**_dict(r), "user": (r["nickname"] or r["username"] or "已移除的账号")} for r in rows]


def mark_read(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE feedback SET status = 'read' WHERE status = 'new'")
    conn.commit()


def reply(conn: sqlite3.Connection, fid: int, admin_id: int, text: str) -> dict:
    text = str(text or "").strip()
    if not text:
        raise FeedbackError("回复内容不能为空")
    if len(text) > MAX_TEXT:
        raise FeedbackError(f"内容不得超过 {MAX_TEXT} 个字")
    if not conn.execute("UPDATE feedback SET reply = ?, replied_at = ?, reply_seen = 0, status = CASE status WHEN 'new' THEN 'read' ELSE status END WHERE id = ?",
                        (text, now_iso(), fid)).rowcount:
        raise FeedbackError("该意见不存在")
    conn.commit()
    log_event(conn, admin_id, "feedback-reply", text[:60])
    return item(conn, fid)


def set_status(conn: sqlite3.Connection, fid: int, status: str) -> dict:
    if status not in STATUSES:
        raise FeedbackError("状态无效")
    if not conn.execute("UPDATE feedback SET status = ? WHERE id = ?", (status, fid)).rowcount:
        raise FeedbackError("该意见不存在")
    conn.commit()
    return item(conn, fid)
