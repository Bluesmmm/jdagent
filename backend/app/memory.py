"""隐藏记录: what an account doesn't want to see, and why. Jobs it hid on the board (不感兴趣), companies it turned down in
推荐新公司, and companies it named to Ask Me.

Each is kept with the company's name and what was known of it then, since the job itself is deleted after three weeks.
People can say why with a tap (REASONS). Where they don't, the model works out what it most likely was, by what else
they hid and what they follow, and what the hidden ones have in common (`avoid`). 推荐新公司 (discovery.py), the scores
(scoring.py), what the agent opens (agent.py) and Ask Me (askme.py) go by both. 设置 → 隐藏记录 shows all of it: every
reason can be corrected, a wrong conclusion taken out, a company brought back.

A company is out altogether (`whole`: none of its jobs show) when the person says so, or when it is hidden a second time
without anything named that was only about the job; never by itself when it is on their own list.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

from .db import now_iso
from .llm import GLMClient, LLMError
from .names import keys_of, nameless
from .normalize import parse_time

HIDE_JOB_DAYS = 3
OUT = "已隐藏该公司"  # why a job of such a company is folded away
REASONS = {
    "job": ["公司信息不明", "公司口碑或稳定性", "工作强度较大", "岗位方向不符", "级别或要求不符", "薪资不符合预期", "工作地点不合适", "已投递或已了解"],
    "company": ["业务方向不符", "公司类型或规模不合适", "公司口碑或稳定性", "工作强度较大", "工作地点不合适", "已了解，无需推荐"],
}
REASONS["name"] = REASONS["company"]
_ABOUT_THE_JOB = {"岗位方向不符", "级别或要求不符", "薪资不符合预期", "工作地点不合适"}
_NO_DISLIKE = {"已投递或已了解", "已了解，无需推荐"}  # hidden, but nothing against it
UNKNOWN = "?"
GUESS_VERSION = 2  # raise when PROMPT changes what a guess says: the guesses are made again once
MAX_WORDS = 200
MAX_FINDING_CHARS = 1500
MAX_TOLD = 40  # hidden things the model is told of at once
WAIT = 20  # seconds after the last one, before the reasons are worked out: people hide several in a row
log = logging.getLogger("uvicorn.error")  # the container's log


# ---------- keeping ----------
def _retention_days(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT value FROM meta WHERE key = 'platform_config'").fetchone()
    if not row:
        return HIDE_JOB_DAYS
    try:
        val = int((json.loads(row["value"]) or {}).get("hideRetentionDays", HIDE_JOB_DAYS))
        return max(1, min(90, val))
    except (TypeError, ValueError):
        return HIDE_JOB_DAYS


def expire_hidden_jobs(conn: sqlite3.Connection, days: int | None = None, now: datetime | None = None) -> int:
    """Drop single-job hides older than `days` (default: platform_config.hideRetentionDays or 3 days).
    Whole-company hides (whole = 1 and kind IN ('company', 'name')) stay until restored. Returns deleted hides count."""
    keep_days = _retention_days(conn) if days is None else max(1, int(days))
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=keep_days)
    expired_hide_rows = [
        (r["id"], r["user_id"]) for r in conn.execute("SELECT id, user_id, created_at FROM hides WHERE kind = 'job' AND whole = 0").fetchall()
        if (ts := parse_time(r["created_at"])) is not None and ts < cutoff
    ]
    expired_hides = [rid for rid, _ in expired_hide_rows]
    affected_users = sorted({uid for _, uid in expired_hide_rows})
    prev_rows = {uid: _rows(conn, uid) for uid in affected_users}
    prev_lessons = {uid: lessons(conn, uid) for uid in affected_users}
    if expired_hides:
        marks = ",".join("?" * len(expired_hides))
        conn.execute(f"DELETE FROM hides WHERE id IN ({marks})", expired_hides)
    whole_jobs = {
        (r["user_id"], r["ref"])
        for r in conn.execute("SELECT user_id, ref FROM hides WHERE kind = 'job' AND whole = 1").fetchall()
    }
    expired_actions = [
        (r["user_id"], r["job_id"])
        for r in conn.execute("SELECT user_id, job_id, created_at FROM user_actions WHERE kind = 'hide'").fetchall()
        if (r["user_id"], r["job_id"]) not in whole_jobs
        and (ts := parse_time(r["created_at"])) is not None and ts < cutoff
    ]
    for uid, jid in expired_actions:
        conn.execute("DELETE FROM user_actions WHERE user_id = ? AND job_id = ? AND kind = 'hide'", (uid, jid))
    for uid in affected_users:
        old_known = prev_lessons[uid]
        if old_known["based_on"] and old_known["based_on"] == _stamp(prev_rows[uid]):
            new_rows = _rows(conn, uid)
            _learn(conn, uid, {**old_known, "avoid": old_known["avoid"] if new_rows else [], "based_on": _stamp(new_rows)})
    if expired_hides or expired_actions:
        conn.commit()
    return len(expired_hides)


def remember(conn: sqlite3.Connection, user_id: int, kind: str, ref: int, at: str | None = None) -> dict | None:
    """Keeps something just hidden. Returns it as the page shows it; None when there is no such job or suggestion."""
    what = (_job if kind == "job" else _suggested)(conn, user_id, ref)
    return _keep(conn, user_id, kind, ref, what, at) if what else None


def remember_name(conn: sqlite3.Connection, user_id: int, company: str, words: str = "") -> dict:
    """A company the person told Ask Me not to show any more: out altogether."""
    row = _keep(conn, user_id, "name", 0, {"company": company.strip()[:60]}, None)
    return explain(conn, user_id, row["id"], [], words, True) or row


def _after_clear(ts: str | None, cutoff: datetime | None) -> bool:
    if cutoff is None:
        return True
    from . import soft_memory

    dt = soft_memory._parse_iso_utc(ts)
    return dt is not None and dt > cutoff


def _keep(conn: sqlite3.Connection, user_id: int, kind: str, ref: int, what: dict, at: str | None) -> dict:
    from . import soft_memory

    created = at if at is not None else soft_memory._utc_iso()
    conn.execute("""INSERT INTO hides (user_id, kind, ref, company, company_id, title, about, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (user_id, kind, ref, company) DO UPDATE SET title = excluded.title, about = excluded.about""",
                 (user_id, kind, ref, what["company"], what.get("company_id"), what.get("title") or "", what.get("about") or "", created))
    row = conn.execute("SELECT * FROM hides WHERE user_id = ? AND kind = ? AND ref = ? AND company = ?", (user_id, kind, ref, what["company"])).fetchone()
    if not row["whole"] and _enough(conn, user_id, row):
        _whole(conn, user_id, row, True)
    conn.commit()
    return _shown(conn.execute("SELECT * FROM hides WHERE id = ?", (row["id"],)).fetchone())


def _enough(conn: sqlite3.Connection, user_id: int, row) -> bool:
    """Whether the whole company goes with this one: it was out already, or this is the second thing of it to be hidden,
    and nothing said it was only the job, or nothing at all. A company on the person's own list stays."""
    from . import taste

    theirs = [r for r in _of_company(conn, user_id, row) if r["id"] != row["id"]]
    if any(r["whole"] for r in theirs):
        return True
    if not theirs or any((_ABOUT_THE_JOB | _NO_DISLIKE) & set(json.loads(r["reasons"])) for r in theirs):
        return False
    return not any(keys_of(row["company"]) & keys_of(c["name"]) for c in taste.listed(conn, user_id))


def _of_company(conn: sqlite3.Connection, user_id: int, row) -> list[sqlite3.Row]:
    """Everything hidden of this one's company, itself included. A posting that won't say whose it is stands alone."""
    keys = keys_of(row["company"])
    return [r for r in conn.execute("SELECT * FROM hides WHERE user_id = ? ORDER BY created_at DESC, id DESC", (user_id,))
            if r["id"] == row["id"] or keys & keys_of(r["company"])]


def _whole(conn: sqlite3.Connection, user_id: int, row, on: bool) -> None:
    ids = [r["id"] for r in _of_company(conn, user_id, row)]
    conn.execute(f"UPDATE hides SET whole = ? WHERE id IN ({','.join('?' * len(ids))})", (int(on), *ids))


def _job(conn: sqlite3.Connection, user_id: int, job_id: int) -> dict | None:
    from .db import OWNER_ID

    r = conn.execute(f"""SELECT j.title, j.city, j.location_raw, j.salary_raw, c.id AS company_id, c.name, c.short_name, c.company_type,
                               c.company_size, i.one_line, i.company_type AS kind,
                               (SELECT MAX(s.total) FROM scores s JOIN resumes rs ON rs.id = s.resume_id
                                WHERE s.job_id = j.id AND rs.user_id = ?) AS best
                        FROM jobs j JOIN companies c ON c.id = j.company_id
                        LEFT JOIN insights i ON i.job_id = j.id AND i.user_id = ?
                        WHERE j.id = ?
                          AND ((j.owner_id IS NULL AND j.source != 'manual') OR j.owner_id = ?
                               OR (j.source = 'manual' AND j.owner_id IS NULL AND ? = {OWNER_ID}))
                          AND (j.via IS NULL OR j.via = ''
                               OR EXISTS (SELECT 1 FROM user_bloggers ub
                                          WHERE ub.user_id = ? AND ub.username = LOWER(j.via)))""",
                     (user_id, user_id, job_id, user_id, user_id, user_id)).fetchone()
    if not r:
        return None
    facts = conn.execute("SELECT reputation, freedom FROM company_facts WHERE company_id = ?", (r["company_id"],)).fetchone()
    found = [f"{label}：{said}" for label, k in (("风评", "reputation"), ("自由度", "freedom"))
             if facts and facts[k] and (said := (json.loads(facts[k]) or {}).get("summary"))]
    about = [r["kind"] or r["company_type"], r["company_size"], r["city"] or r["location_raw"], r["salary_raw"], r["one_line"],
             f"匹配评分 {r['best']}" if r["best"] is not None else "", *found]
    return {"company": r["short_name"] or r["name"], "company_id": r["company_id"], "title": r["title"], "about": _line(about)}


def _suggested(conn: sqlite3.Connection, user_id: int, sid: int) -> dict | None:
    r = conn.execute("SELECT name, company_type, regions, why FROM company_suggestions WHERE id = ? AND user_id = ?", (sid, user_id)).fetchone()
    return r and {"company": r["name"], "about": _line([r["company_type"], "、".join(json.loads(r["regions"])), r["why"]])}


def _line(parts: list) -> str:
    return "，".join(re.sub(r"\s+", " ", str(p)).strip() for p in parts if p)[:400]


# ---------- saying why, and taking back ----------
def explain(conn: sqlite3.Connection, user_id: int, hide_id: int, reasons: list[str], words: str, whole: bool,
            everywhere: bool = False) -> dict | None:
    """What the person says it was. `everywhere`: for all of that company's (设置 shows them as one)."""
    row = conn.execute("SELECT * FROM hides WHERE id = ? AND user_id = ?", (hide_id, user_id)).fetchone()
    if not row:
        return None
    reasons = [r for r in dict.fromkeys(reasons) if r in REASONS["job"] + REASONS["company"]]
    words = re.sub(r"\s+", " ", words or "").strip()[:MAX_WORDS]
    whole = whole and not nameless(row["company"])  # 某大型互联网公司 may be anyone
    ids = [r["id"] for r in _of_company(conn, user_id, row)] if everywhere else [hide_id]
    conn.execute(f"UPDATE hides SET reasons = ?, words = ? WHERE id IN ({','.join('?' * len(ids))})",
                 (json.dumps(reasons, ensure_ascii=False), words, *ids))
    _whole(conn, user_id, row, whole)
    conn.commit()
    return _shown(conn.execute("SELECT * FROM hides WHERE id = ?", (hide_id,)).fetchone())


def take_back(conn: sqlite3.Connection, user_id: int, hide_id: int, undo: bool = False, everywhere: bool = False) -> list[dict]:
    """恢复: shown again, and nothing is concluded from it any more. `undo`: straight after hiding it, so a recommended
    company goes back to where it was; later, it may be recommended again some day. Returns what came back."""
    row = conn.execute("SELECT * FROM hides WHERE id = ? AND user_id = ?", (hide_id, user_id)).fetchone()
    if not row:
        return []
    back = _of_company(conn, user_id, row) if everywhere else [row]
    _whole(conn, user_id, row, False)
    for r in back:
        conn.execute("DELETE FROM hides WHERE id = ?", (r["id"],))
        if r["kind"] == "job":
            conn.execute("DELETE FROM user_actions WHERE user_id = ? AND job_id = ? AND kind = 'hide'", (user_id, r["ref"]))
        elif r["kind"] == "company" and undo:
            conn.execute("UPDATE company_suggestions SET status = 'new', decided_at = NULL WHERE id = ? AND user_id = ? AND status = 'dismissed'", (r["ref"], user_id))
        elif r["kind"] == "company":
            conn.execute("DELETE FROM company_suggestions WHERE id = ? AND user_id = ? AND status = 'dismissed'", (r["ref"], user_id))
    conn.commit()
    return [{"kind": r["kind"], "ref": r["ref"]} for r in back]


def bring_back(conn: sqlite3.Connection, user_id: int, company: str) -> None:
    """The same for a company by its name (told to Ask Me)."""
    for r in _rows(conn, user_id):
        if keys_of(company) & keys_of(r["company"]):
            take_back(conn, user_id, r["id"], everywhere=True)
            return


def shown_again(conn: sqlite3.Connection, user_id: int, job_id: int) -> bool:
    """The person brought a job back on the board, bookmarked or liked it. True when its whole company comes back too."""
    row = conn.execute("SELECT * FROM hides WHERE user_id = ? AND kind = 'job' AND ref = ?", (user_id, job_id)).fetchone()
    if row:
        take_back(conn, user_id, row["id"])
    return bool(row and row["whole"])


# ---------- what the page shows ----------
def _why(row) -> tuple[str, bool]:
    """(why, whether that is only a guess)."""
    said = "；".join(filter(None, ["、".join(json.loads(row["reasons"])), row["words"]]))
    return (said, False) if said else (row["guess"].replace(UNKNOWN, ""), True)


def _shown(row) -> dict:
    why, guessed = _why(row)
    return {"id": row["id"], "kind": row["kind"], "ref": row["ref"], "company": row["company"], "title": row["title"], "whole": bool(row["whole"]),
            "reasons": json.loads(row["reasons"]), "words": row["words"], "why": why, "guessed": guessed, "nameless": nameless(row["company"])}


def _rows(conn: sqlite3.Connection, user_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM hides WHERE user_id = ? ORDER BY created_at DESC, id DESC", (user_id,)).fetchall()


def _by_company(rows: list[sqlite3.Row]) -> list[list[sqlite3.Row]]:
    groups: list[tuple[set, list]] = []
    for r in rows:
        keys = keys_of(r["company"])
        for known, group in groups:
            if keys & known:
                known |= keys
                group.append(r)
                break
        else:
            groups.append((set(keys), [r]))
    return [g for _, g in groups]


def lessons(conn: sqlite3.Connection, user_id: int) -> dict:
    row = conn.execute("SELECT * FROM hide_lessons WHERE user_id = ?", (user_id,)).fetchone()
    return {"avoid": json.loads(row["avoid"]), "refused": json.loads(row["refused"]), "based_on": row["based_on"], "version": row["version"]} if row \
        else {"avoid": [], "refused": [], "based_on": "", "version": GUESS_VERSION}


def overview(conn: sqlite3.Connection, user_id: int) -> dict:
    """设置 → 隐藏记录: a line per company, the latest first, and what they have in common."""
    days = _retention_days(conn)
    expire_hidden_jobs(conn, days=days)
    items = []
    icons = {r["company_id"]: re.sub(r"\D", "", r["logo_at"]) for r in conn.execute("SELECT company_id, logo_at FROM company_facts WHERE logo IS NOT NULL")}
    drawn = {r["id"]: re.sub(r"\D", "", r["logo_at"]) for r in conn.execute(
        "SELECT id, logo_at FROM company_suggestions WHERE user_id = ? AND logo IS NOT NULL", (user_id,))}
    for group in _by_company(_rows(conn, user_id)):
        first = _shown(group[0])
        reasons = list(dict.fromkeys(x for r in group for x in json.loads(r["reasons"])))
        words = next((r["words"] for r in group if r["words"]), "")
        why, guessed = _why({**dict(group[0]), "reasons": json.dumps(reasons, ensure_ascii=False), "words": words,
                             "guess": next((r["guess"] for r in group if r["guess"].strip(UNKNOWN)), "")})
        jobs = [r for r in group if r["kind"] == "job"]
        logo = next((f"/api/logos/{r['company_id']}?v={icons[r['company_id']]}" for r in group if r["company_id"] in icons), None) or \
            next((f"/api/company-suggestions/{r['ref']}/logo?v={drawn[r['ref']]}" for r in group if r["kind"] == "company" and r["ref"] in drawn), None)
        items.append({**first, "reasons": reasons, "words": words, "why": why, "guessed": guessed, "whole": any(r["whole"] for r in group),
                      "title": jobs[0]["title"] if jobs else "", "jobs": len(jobs), "suggested": any(r["kind"] == "company" for r in group), "logo": logo,
                      "at": group[0]["created_at"]})
    return {"items": items, "avoid": lessons(conn, user_id)["avoid"], "reasons": REASONS, "thinking": user_id in _due,
            "retentionDays": days}


# ---------- what goes by it ----------
def out_keys(conn: sqlite3.Connection, user_id: int) -> frozenset[str]:
    """What the companies that are out altogether are recognised by (names.keys_of)."""
    return frozenset(k for r in conn.execute("SELECT company FROM hides WHERE user_id = ? AND whole = 1", (user_id,)) for k in keys_of(r["company"]))


def hidden_keys(conn: sqlite3.Connection, user_id: int) -> frozenset[str]:
    """And all the companies hidden for whatever reason: none of them is recommended as a new one."""
    return frozenset(k for r in conn.execute("SELECT company FROM hides WHERE user_id = ?", (user_id,)) for k in keys_of(r["company"]))


def _against(conn: sqlite3.Connection, user_id: int) -> list[list[sqlite3.Row]]:
    """The hidden companies something speaks against, the latest first."""
    return [g for g in _by_company(_rows(conn, user_id)) if not all(_NO_DISLIKE & set(json.loads(r["reasons"])) for r in g)]


def _told(group: list[sqlite3.Row]) -> str:
    why, guessed = next((w for w in map(_why, group) if w[0]), ("", True))
    return group[0]["company"] + (f"（{why}{'，推测' if guessed else ''}）" if why else "")


def for_finding(conn: sqlite3.Connection, user_id: int) -> str:
    """For the prompts that look for new companies: what to keep away from."""
    from . import soft_memory

    if not soft_memory.use_enabled(conn, user_id):
        return ""
    groups, avoid = _against(conn, user_id), lessons(conn, user_id)["avoid"]
    if not groups:
        return ""
    prefix = "他不感兴趣的公司（括号里是原因）："
    tail = "。" + (f"它们的共同特征：{'；'.join(avoid)}。" if avoid else "") + "不要推荐这些公司，也不要推荐同样原因会被他排除的公司。"
    budget = max(0, MAX_FINDING_CHARS - len(prefix) - len(tail))
    parts: list[str] = []
    used = 0
    for g in groups[:25]:
        entry = _told(g)
        need = len(entry) + (1 if parts else 0)
        if used + need <= budget:
            parts.append(entry)
            used += need
        elif not parts and budget > 0:
            parts.append(entry[:budget])
            break
        else:
            break
    return prefix + "、".join(parts) + tail


def for_scoring(conn: sqlite3.Connection, user_id: int) -> str:
    """For the scoring prompt: what they hid and said why, and what it has in common. Guesses about single ones stay out."""
    from . import soft_memory

    if not soft_memory.use_enabled(conn, user_id):
        return ""
    avoid, said = lessons(conn, user_id)["avoid"], []
    for g in _against(conn, user_id):
        row = next((r for r in g if not _why(r)[1]), None)
        if row and len(said) < 12:  # a wrong place or pay means little without the place or the pay
            what = f"：{row['about'][:60]}" if _ABOUT_THE_JOB & set(json.loads(row["reasons"])) and row["about"] else ""
            said.append(f"{row['company']}{f'「{row['title']}」' if row['title'] else ''}（{_why(row)[0]}{what}）")
    return "。".join(filter(None, [f"共同特征：{'；'.join(avoid)}（系统归纳）" if avoid else "", f"他说明的原因：{'、'.join(said)}" if said else ""]))


def for_assistant(conn: sqlite3.Connection, user_id: int, limit: int = 30) -> str:
    """For Ask Me: each hidden company with its reason."""
    from . import soft_memory

    if not soft_memory.use_enabled(conn, user_id):
        return ""
    lines = []
    for g in _by_company(_rows(conn, user_id))[:limit]:
        why, guessed = next((w for w in map(_why, g) if w[0]), ("", True))
        what = "、".join(filter(None, ["岗位 " + "、".join(r["title"] for r in g if r["title"]) if any(r["title"] for r in g) else "",
                                       "推荐的公司" if any(r["kind"] == "company" for r in g) else ""]))
        lines.append(f"- {g[0]['company']}{f'（{what}）' if what else ''}：{why or '他没有说明原因'}{'（系统推测）' if why and guessed else ''}"
                     f"{'；该公司的岗位均不再显示' if any(r['whole'] for r in g) else ''}")
    avoid = lessons(conn, user_id)["avoid"]
    return "\n".join(([f"共同特征（系统归纳）：{'；'.join(avoid)}"] if avoid else []) + lines)


# ---------- working out why ----------
PROMPT = """下面是一位求职者隐藏过、或者看过后表示不感兴趣的公司与岗位。请判断他为什么不想看到它们。

{about}他关注或收藏的公司，用来对比：{liked}

他隐藏的（最近的在前）：
{lines}

只输出 JSON：
{{"why": {{"编号": "原因"}}, "avoid": ["共同特征"]}}
要求：
- why：只写标了【请判断】的那几条，编号照抄。每条 6–20 个字，写最可能的那一个原因。先对比他关注的公司，看隐藏的这家多了什么、少了什么；可以依据您确定知道的公开事实（主营业务、规模、发展阶段、工作强度）。只有标明「未注明公司名称」的才是匿名发布，写了公司名的不要说它匿名。看不出原因就写「{unknown}」，不要编造。
- 原因写成关于公司或岗位的事实，比如「工作强度较高」「公开资料较少」「已在设置中屏蔽」；不写求职者的心理（「担心」「顾虑」），不用「其」「他」指代求职者。
- avoid：这些被隐藏的公司或岗位的共同特征，0–4 条，最突出的在前，每条 6–18 个字。每条至少要有两家支持，而且不能同样适用于他关注的公司。要具体，能用来判断一家没见过的公司像不像，比如「加班强度较高的国内互联网企业」「不注明公司名称的匿名招聘」「公开资料较少的小型公司」；没有规律就给空列表。{kept}{refused}
- 用正式的书面语陈述事实，不评价求职者，不贬低公司。"""


def _stamp(rows: list[sqlite3.Row]) -> str:
    return hashlib.sha1(json.dumps([[r["id"], r["reasons"], r["words"], r["whole"]] for r in rows], ensure_ascii=False).encode()).hexdigest()


def _liked(conn: sqlite3.Connection, user_id: int) -> list[str]:
    from . import taste

    names = [c["name"] for c in taste.listed(conn, user_id)] + [r["name"] for r in conn.execute(
        """SELECT DISTINCT c.name FROM user_actions a JOIN jobs j ON j.id = a.job_id JOIN companies c ON c.id = j.company_id
           WHERE a.user_id = ? AND a.kind IN ('bookmark', 'like', 'pushed')""", (user_id,))]
    return list(dict.fromkeys(names))[-80:]


def understand(conn: sqlite3.Connection, llm: GLMClient, model: str, fallback_model: str, user_id: int, about: str = "") -> bool:
    """Works out why things were hidden where the person didn't say, and what they have in common. True when that changed."""
    from . import soft_memory

    with soft_memory.user_file_lock(conn, None, user_id, lock_name=f"hide_{user_id}"):
        if not soft_memory.generate_enabled(conn, user_id):
            return False
        cutoff = soft_memory.cleared_before_at(conn, user_id)
        rows = [r for r in _rows(conn, user_id) if _after_clear(r["created_at"], cutoff)]
        known = lessons(conn, user_id)
        if known["version"] < GUESS_VERSION and rows:  # guessed by an older prompt: guessed again
            ids = [r["id"] for r in rows]
            marks = ",".join("?" * len(ids))
            conn.execute(f"UPDATE hides SET guess = '' WHERE id IN ({marks}) AND reasons = '[]' AND words = ''", ids)
            rows = [r for r in _rows(conn, user_id) if _after_clear(r["created_at"], cutoff)]
            known = {**known, "based_on": ""}
        stamp = _stamp(rows)
        if not rows or stamp == known["based_on"] and not any(not r["guess"] and _why(r)[1] for r in rows[:MAX_TOLD]):
            if known["avoid"] and not rows:
                _learn(conn, user_id, {**known, "avoid": [], "based_on": stamp})
            return False
        told = [r for r in rows if not _NO_DISLIKE & set(json.loads(r["reasons"]))][:MAX_TOLD]
        if not told:  # nothing against any of them
            _learn(conn, user_id, {**known, "avoid": [], "based_on": stamp})
            return True
        lines = []
        for n, r in enumerate(told, 1):
            why, guessed = _why(r)
            what = f"岗位「{r['title']}」" if r["title"] else "推荐给他的公司" if r["kind"] == "company" else "他点名不看"
            lines.append(f"[{n}] {r['company']}{'（未注明公司名称）' if nameless(r['company']) else ''}，{what}" + (f"：{r['about']}" if r["about"] else "") +
                         (f"。他说明的原因：{why}" if why and not guessed else f"。以前的判断：{why}" if why else "" if r["guess"] else "【请判断】"))
        prompt = PROMPT.format(about=f"求职者：{about}\n" if about else "", liked="、".join(_liked(conn, user_id)) or "（还没有）", lines="\n".join(lines), unknown=UNKNOWN,
                               kept=f"以前归纳的是：{'；'.join(known['avoid'])}。仍然成立的保留原文。" if known["avoid"] else "",
                               refused=f"他已经否定、不要再写的：{'；'.join(known['refused'])}。" if known["refused"] else "")
        primary = (model or "").strip()
        if not primary:
            from .config import load_settings

            primary = (load_settings().memory_model or "").strip()
        models = tuple(m for m in dict.fromkeys((primary, (fallback_model or "").strip())) if m)
        for m in models:
            try:
                out = llm.chat_json(purpose="hide-reasons", model=m, reasoning_effort="low", max_tokens=4096, messages=[{"role": "user", "content": prompt}])
                why, avoid = dict(out.get("why") or {}), list(out.get("avoid") or [])
            except LLMError as exc:
                if exc.is_content_refusal or exc.status_code in (400, 401, 403, 422):
                    break
                continue
            except (AttributeError, TypeError, ValueError):
                continue
            for n, r in enumerate(told, 1):
                if r["guess"] or not _why(r)[1]:
                    continue
                said = re.sub(r"\s+", " ", str(why.get(str(n)) or "")).strip("。 ")[:40]
                conn.execute("UPDATE hides SET guess = ? WHERE id = ?", (said or UNKNOWN, r["id"]))
            now = lessons(conn, user_id)  # the person may have taken one out meanwhile
            avoid = [a.strip("。 ")[:30] for a in avoid if isinstance(a, str) and len(a.strip()) >= 4]
            avoid = [a for a in dict.fromkeys(avoid) if a not in now["refused"]][:4]
            _learn(conn, user_id, {**now, "avoid": avoid if len(_by_company(told)) > 1 else [], "based_on": stamp})
            return True
        return False


def _learn(conn: sqlite3.Connection, user_id: int, now: dict) -> None:
    conn.execute("""INSERT INTO hide_lessons (user_id, avoid, refused, based_on, version, created_at) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (user_id) DO UPDATE SET avoid = excluded.avoid, refused = excluded.refused, based_on = excluded.based_on,
                      version = excluded.version, created_at = excluded.created_at""",
                 (user_id, json.dumps(now["avoid"], ensure_ascii=False), json.dumps(now["refused"], ensure_ascii=False), now["based_on"],
                  GUESS_VERSION if now["based_on"] else now.get("version", GUESS_VERSION), now_iso()))
    conn.commit()


def refuse(conn: sqlite3.Connection, user_id: int, trait: str) -> None:
    """The person took a conclusion out: it isn't drawn again."""
    known = lessons(conn, user_id)
    if trait in known["avoid"]:
        _learn(conn, user_id, {**known, "avoid": [a for a in known["avoid"] if a != trait], "refused": (known["refused"] + [trait])[-20:]})


_due: dict[int, float] = {}  # accounts whose reasons are being worked out, and from when
_due_tokens: dict[int, object] = {}
_lock = threading.Lock()


def cancel_user_timer(user_id: int) -> None:
    """Cancel and drop any pending hide-reasons timer for `user_id`."""
    with _lock:
        _due.pop(user_id, None)
        _due_tokens.pop(user_id, None)


def about(conn: sqlite3.Connection, user_id: int) -> str:
    """The person, for the prompt: what they look for, and what they ruled out in 设置."""
    from .prefs import wlb_min_score
    from .userprefs import get_profile, user_settings

    prefs = user_settings(conn, user_id)
    min_wlb = wlb_min_score(prefs.get("wlbMin"))
    free = f"自由度不低于 {min_wlb} 分" if min_wlb > 0 else ""
    blocked = "、".join(prefs.get("blocked") or [])
    return "。".join(filter(None, [get_profile(conn, user_id)["summary"], "想做" + "、".join(d for d, w in prefs["directions"].items() if w >= 2) if prefs["directions"] else "",
                                  free, f"关键词屏蔽：{blocked}" if blocked else ""]))


def start(settings, user_id: int, wait: float = WAIT) -> None:
    """Works the reasons out in the background, once nothing more has been hidden for a moment."""
    if not settings.glm_api_key:
        return
    token = object()
    with _lock:
        going = user_id in _due
        _due[user_id] = time.monotonic() + wait
        if going:  # the one at work waits a little longer
            return
        _due_tokens[user_id] = token

    def work() -> None:
        from . import db
        from .llm import for_user

        try:
            while True:
                with _lock:
                    if _due_tokens.get(user_id) is not token or user_id not in _due:
                        return
                    left = _due[user_id] - time.monotonic()
                if left <= 0:
                    break
                time.sleep(left)
            conn = db.connect(settings.db_path)
            try:
                from . import soft_memory

                if not soft_memory.generate_enabled(conn, user_id):
                    return
                with _lock:
                    if _due_tokens.get(user_id) is not token:
                        return
                with GLMClient(settings, conn) as llm:
                    understand(conn, for_user(llm, user_id), settings.memory_model, settings.analysis_fallback_model,
                               user_id, about(conn, user_id))
            finally:
                conn.close()
        except Exception:  # noqa: BLE001 - tried again with the next one hidden, and at the daily run
            log.exception("hide reasons")
        finally:
            with _lock:
                if _due_tokens.get(user_id) is token:
                    _due.pop(user_id, None)
                    _due_tokens.pop(user_id, None)

    threading.Thread(target=work, name=f"hides-{user_id}", daemon=True).start()


def gather(conn: sqlite3.Connection) -> list[int]:
    """Takes in what was hidden before there was a memory, oldest first. Returns the accounts with something to work out."""
    from . import soft_memory

    expire_hidden_jobs(conn)
    cutoffs: dict[int, datetime | None] = {}

    def _cutoff(uid: int) -> datetime | None:
        if uid not in cutoffs:
            cutoffs[uid] = soft_memory.cleared_before_at(conn, uid)
        return cutoffs[uid]

    for r in conn.execute("""SELECT a.user_id, a.job_id, a.created_at FROM user_actions a WHERE a.kind = 'hide' AND NOT EXISTS (
                                 SELECT 1 FROM hides h WHERE h.user_id = a.user_id AND h.kind = 'job' AND h.ref = a.job_id) ORDER BY a.created_at""").fetchall():
        if not _after_clear(r["created_at"], _cutoff(r["user_id"])):
            continue
        remember(conn, r["user_id"], "job", r["job_id"], r["created_at"])
    for r in conn.execute("""SELECT s.user_id, s.id, s.decided_at FROM company_suggestions s WHERE s.status = 'dismissed' AND NOT EXISTS (
                                 SELECT 1 FROM hides h WHERE h.user_id = s.user_id AND h.kind = 'company' AND h.ref = s.id) ORDER BY s.decided_at""").fetchall():
        if not _after_clear(r["decided_at"], _cutoff(r["user_id"])):
            continue
        remember(conn, r["user_id"], "company", r["id"], r["decided_at"])

    out = []
    for r in conn.execute("SELECT DISTINCT user_id FROM hides").fetchall():
        uid = r["user_id"]
        if not soft_memory.generate_enabled(conn, uid):
            continue
        rows = [x for x in _rows(conn, uid) if _after_clear(x["created_at"], _cutoff(uid))]
        if not rows:
            continue
        known = lessons(conn, uid)
        if _stamp(rows) != known["based_on"] or known["version"] < GUESS_VERSION:
            out.append(uid)
    return out


def catch_up(settings, wait: bool = False) -> None:
    """As the site starts, in the background: what was hidden before there was a memory, and what a restart cut off."""
    from . import db
    from .pipeline import refresh_filters
    from .userprefs import user_settings

    def work() -> None:
        conn = db.connect(settings.db_path)
        try:
            waiting = gather(conn)
            for user_id in waiting:  # a company hidden twice is out from now on
                refresh_filters(conn, user_settings(conn, user_id), user_id)
        except Exception:  # noqa: BLE001 - the next start, or the daily run, does it
            log.exception("hides at start")
            return
        finally:
            conn.close()
        for user_id in waiting:
            start(settings, user_id, wait=1)

    if wait:
        work()
    else:
        threading.Thread(target=work, name="hides-at-start", daemon=True).start()
