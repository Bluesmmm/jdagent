"""The 平台 page, for admins: what the platform did and spent, account by account and run by run.

All numbers are read from what the board already records: llm_calls (every model call and its cost), runs (each
collection, X search, look at a login site, scoring), messages (Ask Me and 问询), events (sign-ups, sign-ins,
approvals, uploads, pushes, feedback), feedback and site_wishes.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime, time, timedelta, timezone

from .agent import SGT, SITES
from .board import site_wishes
from .feedback import everyone as all_feedback, new_count
from .normalize import ago

DAYS = 14
PURPOSES = {  # llm_calls.purpose → what it was for
    "score": "匹配评分", "score-retry": "匹配评分",
    "extract": "岗位解析", "extract-retry": "岗位解析", "extract-probe": "岗位解析", "agent-pick": "岗位解析",
    "x-classify": "X 招聘帖",
    "discover-search": "公司推荐", "discover-model": "公司推荐", "web_search": "公司推荐", "company-taste": "公司推荐",
    "discover-titles": "公司推荐", "careers-url": "公司推荐",
    "company-site": "公司与薪资调研", "company-moves": "公司与薪资调研", "company-reviews": "公司与薪资调研",
    "job-words": "公司与薪资调研", "job-research": "公司与薪资调研", "research-search": "公司与薪资调研",
    "hide-reasons": "偏好归纳",
    "memory-extract": "对话记忆提炼",
    "memory-behavior-sync": "行为记忆对齐",
    "jd-translate": "岗位翻译",
    "chat-title": "Ask Me 标题",
    "chat-compact": "对话压缩",
    "ocr": "简历解析", "redact": "简历解析",
}
EVENT_LABELS = {
    "signup": "创建账号", "login": "登录", "approve": "审核通过账号", "remove": "移除账号", "role": "变更账号身份",
    "upload": "上传文件", "feishu": "推送至飞书", "feedback": "提交意见", "feedback-reply": "回复意见",
    "agent-run": "手动检索招聘网站", "x-run": "手动检索 X", "bind": "绑定登录方式", "nickname": "修改昵称",
}


def _day_start_utc(day) -> str:
    return datetime.combine(day, time(0), SGT).astimezone(timezone.utc).isoformat()


def _sgt_day(column: str) -> str:
    return f"substr(datetime({column}, '+8 hours'), 1, 10)"


def _names(conn: sqlite3.Connection) -> dict[int, str]:
    return {r["id"]: (r["nickname"] or r["username"]) for r in conn.execute("SELECT id, username, nickname FROM users")}


def _run_line(kind: str, summary: dict, names: dict[int, str]) -> tuple[str, str]:
    """(what ran, what it did) for one row of 采集流水."""
    if kind == "collect":
        read = [v for v in summary.values() if isinstance(v, dict) and "fetched" in v]
        failed = sum(1 for v in summary.values() if isinstance(v, dict) and "error" in v)
        new = sum(v.get("new", 0) for v in read)
        return "公司官网", f"更新 {len(read)} 家，新增岗位 {new} 个" + (f"，{failed} 家失败" if failed else "")
    if kind == "x":
        if summary.get("error"):
            return "X 直招", "检索失败"
        return "X 直招", f"检索 {summary.get('fetched', 0)} 条，其中 {summary.get('jobs', 0)} 条为招聘信息"
    if kind.startswith("agent:"):
        site, _, uid = kind[6:].partition("@")
        who = names.get(int(uid), "已移除的账号") if uid.isdigit() else ""
        label = f"{SITES.get(site, {}).get('name', site)}" + (f" · {who}" if who else "")
        status = summary.get("status")
        said = {"ok": f"浏览 {summary.get('opened', 0)} 个，收录 {summary.get('kept', 0)} 个", "nothing": summary.get("note") or "暂无检索内容",
                "login": "需重新登录", "verify": "需完成安全验证", "stopped": "已中止", "error": "检索异常"}.get(status, "")
        return label, said + (f"，查阅 {summary['read']} 家公司" if summary.get("read") else "")
    if kind == "score":
        who = names.get(summary.get("user_id"), "")
        return "匹配评分" + (f" · {who}" if who else ""), f"评分 {summary.get('scored', 0)} 个" + (
            f"，{len(summary.get('failed') or [])} 个失败" if summary.get("failed") else "")
    if kind == "research":
        return "公司与薪资调研", f"查阅 {summary.get('companies', 0)} 家公司、{summary.get('jobs', 0)} 个岗位" + (
            f"，{len(summary['failed'])} 项失败" if summary.get("failed") else "")
    return kind, ""


def _run_row(r: sqlite3.Row, names: dict[int, str], now: datetime) -> dict:
    summary = json.loads(r["summary"] or "{}")
    label, detail = _run_line(r["kind"], summary, names)
    status = summary.get("status") if r["kind"].startswith("agent:") else ("ok" if r["ok"] else "error")
    if r["kind"] == "collect" and not r["ok"]:
        status = "warn"  # some boards failed; the rest were read
    return {"id": r["id"], "label": label, "detail": detail, "status": status or "ok",
            "ago": ago(r["finished_at"], now)[0], "minutes": _minutes(r["started_at"], r["finished_at"])}


def list_runs(conn: sqlite3.Connection, names: dict[int, str] | None = None, before_id: int | None = None,
              limit: int = 30, now: datetime | None = None) -> dict:
    """Finished non-score runs, newest first, with cursor pagination by row id."""
    now = now or datetime.now(timezone.utc)
    names = names if names is not None else _names(conn)
    size = max(1, min(100, int(limit)))
    total = conn.execute("SELECT COUNT(*) AS n FROM runs WHERE kind != 'score' AND finished_at IS NOT NULL").fetchone()["n"]
    if before_id is None:
        rows = conn.execute("""SELECT * FROM runs WHERE kind != 'score' AND finished_at IS NOT NULL
                               ORDER BY id DESC LIMIT ?""", (size + 1,)).fetchall()
    else:
        rows = conn.execute("""SELECT * FROM runs WHERE kind != 'score' AND finished_at IS NOT NULL AND id < ?
                               ORDER BY id DESC LIMIT ?""", (before_id, size + 1)).fetchall()
    has_more = len(rows) > size
    page = rows[:size]
    return {
        "items": [_run_row(r, names, now) for r in page],
        "total": total,
        "hasMore": has_more,
        "nextBeforeId": page[-1]["id"] if has_more and page else None,
    }


def list_events(conn: sqlite3.Connection, names: dict[int, str] | None = None, before_id: int | None = None,
                limit: int = 40, now: datetime | None = None) -> dict:
    """Activity log with consecutive identical rows collapsed; scans in batches so pages never split a run."""
    now = now or datetime.now(timezone.utc)
    names = names if names is not None else _names(conn)
    size = max(1, min(100, int(limit)))
    total = conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
    batch_size = max(100, size * 4)
    cursor = before_id
    items: list[dict] = []
    pending_id: int | None = None
    has_more = False
    next_before_id: int | None = None

    while True:
        if cursor is None:
            rows = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (batch_size,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM events WHERE id < ? ORDER BY id DESC LIMIT ?",
                                (cursor, batch_size)).fetchall()
        if not rows:
            break
        for r in rows:
            line = {"who": names.get(r["user_id"], "已移除的账号"),
                    "what": EVENT_LABELS.get(r["kind"], r["kind"]),
                    "detail": r["detail"] or "",
                    "ago": ago(r["created_at"], now)[0]}
            last = items[-1] if items else None
            if last and (last["who"], last["what"], last["detail"]) == (line["who"], line["what"], line["detail"]):
                last["times"] = last.get("times", 1) + 1
                pending_id = r["id"]
                continue
            if len(items) == size:
                has_more = True
                next_before_id = pending_id
                break
            items.append(line)
            pending_id = r["id"]
        if has_more or len(rows) < batch_size:
            break
        cursor = rows[-1]["id"]

    return {
        "items": items,
        "total": total,
        "hasMore": has_more,
        "nextBeforeId": next_before_id,
    }


def overview(conn: sqlite3.Connection, me: int, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(SGT).date()
    days = [today - timedelta(days=DAYS - 1 - i) for i in range(DAYS)]
    keys = [d.isoformat() for d in days]
    since = _day_start_utc(days[0])
    today_start = _day_start_utc(today)
    month_start = _day_start_utc(today.replace(day=1))
    names = _names(conn)

    # ---- model spend ----
    spend = dict.fromkeys(keys, 0.0)
    calls = dict.fromkeys(keys, 0)
    by_purpose: Counter = Counter()
    by_user: Counter = Counter()
    failed_today = 0
    for r in conn.execute(
            f"""SELECT {_sgt_day('created_at')} AS day, purpose, user_id, COUNT(*) AS n, SUM(ok = 0) AS bad,
                       SUM(COALESCE(cost_cny, 0)) AS cny
                FROM llm_calls WHERE created_at >= ? GROUP BY day, purpose, user_id""", (since,)):
        if r["day"] in spend:
            spend[r["day"]] += r["cny"] or 0
            calls[r["day"]] += r["n"]
        by_purpose[PURPOSES.get(r["purpose"], "其他")] += r["cny"] or 0
        if r["user_id"]:
            by_user[r["user_id"]] += r["cny"] or 0
        if r["day"] == keys[-1]:
            failed_today += r["bad"] or 0
    month = conn.execute("SELECT SUM(COALESCE(cost_cny, 0)) AS cny FROM llm_calls WHERE created_at >= ?",
                         (month_start,)).fetchone()["cny"] or 0

    # ---- Ask Me and 问询: messages people sent ----
    asks = dict.fromkeys(keys, 0)
    asks_by_user: Counter = Counter()
    for r in conn.execute(
            f"""SELECT {_sgt_day('m.created_at')} AS day, c.user_id, COUNT(*) AS n
                FROM messages m JOIN conversations c ON c.id = m.conversation_id
                WHERE m.role = 'user' AND m.created_at >= ? GROUP BY day, c.user_id""", (since,)):
        if r["day"] in asks:
            asks[r["day"]] += r["n"]
        asks_by_user[r["user_id"]] += r["n"]

    # ---- jobs ----
    open_jobs = conn.execute("SELECT COUNT(*) AS n FROM jobs WHERE status = 'open'").fetchone()["n"]
    new_jobs = dict.fromkeys(keys, 0)
    for r in conn.execute(f"""SELECT {_sgt_day('first_seen_at')} AS day, COUNT(*) AS n FROM jobs
                              WHERE first_seen_at >= ? GROUP BY day""", (since,)):
        if r["day"] in new_jobs:
            new_jobs[r["day"]] = r["n"]
    on_board = {r["user_id"]: r["n"] for r in conn.execute(
        """SELECT u.user_id, COUNT(*) AS n FROM user_jobs u JOIN jobs j ON j.id = u.job_id
           WHERE j.status = 'open' AND u.filter_reason IS NULL
             AND EXISTS (SELECT 1 FROM insights i WHERE i.job_id = u.job_id AND i.user_id = u.user_id)
           GROUP BY u.user_id""")}

    # ---- accounts ----
    accounts = []
    for r in conn.execute("SELECT * FROM users ORDER BY status = 'pending' DESC, id"):
        ways = [w for w, on in (("账号密码", r["password_hash"] != "!"), ("邮箱", r["email"]), ("GitHub", r["github_id"])) if on]
        accounts.append({
            "id": r["id"], "username": r["username"], "nickname": r["nickname"] or "", "admin": r["role"] == "admin",
            "pending": r["status"] == "pending", "self": r["id"] == me, "ways": ways,
            "createdAgo": ago(r["created_at"], now)[0],
            "lastLoginAgo": ago(r["last_login_at"], now)[0] if r["last_login_at"] else "",
            "onBoard": on_board.get(r["id"], 0), "spend": round(by_user.get(r["id"], 0), 2),
            "asks": asks_by_user.get(r["id"], 0),
        })
    # Sessions last 30 days, so "active today" is anyone who signed in, asked, or did something today.
    active = {r["id"] for r in conn.execute("SELECT id FROM users WHERE status = 'active' AND last_login_at >= ?", (today_start,))}
    active |= {r["user_id"] for r in conn.execute(
        """SELECT DISTINCT c.user_id FROM messages m JOIN conversations c ON c.id = m.conversation_id
           WHERE m.role = 'user' AND m.created_at >= ?""", (today_start,))}
    active |= {r["user_id"] for r in conn.execute(
        "SELECT DISTINCT user_id FROM user_actions WHERE created_at >= ?", (today_start,))}
    active |= {r["user_id"] for r in conn.execute(
        "SELECT DISTINCT user_id FROM events WHERE created_at >= ? AND user_id IS NOT NULL", (today_start,))}
    active_today = len(active & {a["id"] for a in accounts if not a["pending"]})

    # ---- runs ----
    runs_page = list_runs(conn, names=names, limit=24, now=now)
    scored = dict.fromkeys(keys, 0)
    for r in conn.execute(f"""SELECT {_sgt_day('started_at')} AS day, summary FROM runs
                              WHERE kind = 'score' AND started_at >= ?""", (since,)):
        if r["day"] in scored:
            scored[r["day"]] += json.loads(r["summary"] or "{}").get("scored", 0)

    # ---- the activity log: the same thing done again right after shows once, with how many times. Everything in it is
    # done by an account; one without is an account removed since (auth.delete_account keeps its lines, nameless). ----
    events_page = list_events(conn, names=names, limit=40, now=now)

    return {
        "today": {"spend": round(spend[keys[-1]], 2), "calls": calls[keys[-1]], "failedCalls": failed_today,
                  "asks": asks[keys[-1]], "newJobs": new_jobs[keys[-1]], "scored": scored[keys[-1]],
                  "activeAccounts": active_today},
        "month": {"spend": round(month, 2)},
        "accountsCount": {"active": sum(1 for a in accounts if not a["pending"]),
                          "pending": sum(1 for a in accounts if a["pending"]),
                          "admins": sum(1 for a in accounts if a["admin"] and not a["pending"])},
        "openJobs": open_jobs,
        "days": [f"{d.month}/{d.day}" for d in days],
        "spendByDay": [round(spend[k], 3) for k in keys],
        "callsByDay": [calls[k] for k in keys],
        "asksByDay": [asks[k] for k in keys],
        "newJobsByDay": [new_jobs[k] for k in keys],
        "scoredByDay": [scored[k] for k in keys],
        "spendByPurpose": [{"label": k, "cny": round(v, 2)} for k, v in by_purpose.most_common() if round(v, 2) > 0],
        "accounts": accounts,
        "runs": runs_page["items"],
        "runsTotal": runs_page["total"],
        "runsHasMore": runs_page["hasMore"],
        "runsNextBeforeId": runs_page["nextBeforeId"],
        "events": events_page["items"],
        "eventsTotal": events_page["total"],
        "eventsHasMore": events_page["hasMore"],
        "eventsNextBeforeId": events_page["nextBeforeId"],
        "feedback": all_feedback(conn),
        "newFeedback": new_count(conn),
        "siteWishes": site_wishes(conn),
    }


def _minutes(start: str | None, end: str | None) -> int | None:
    try:
        return max(0, round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 60))
    except (TypeError, ValueError):
        return None
