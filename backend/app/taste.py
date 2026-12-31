"""推荐新公司, a batch at a time, from the companies someone already picked.

Someone's list — for the board's first account the Feishu table, for everyone the companies they follow — says more
about what they want than any setting. The model reads the whole list once and says what its companies have in common
(traits) and which kinds of companies it holds (groups). Each batch then looks for new companies of one kind, the next
batch for the next kind (discovery.py finds and checks them). A batch is seen once: 换一批 puts what is left of it
aside, and nothing is recommended twice.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from .db import OWNER_ID, now_iso
from .llm import GLMClient, LLMError

MIN_LISTED = 3  # with fewer companies there is nothing in common to speak of
MAX_LISTED = 120  # names sent to the model
MEMBER_DAILY_BATCHES = 6
ADMIN_DAILY_BATCHES = 30
READY_BATCHES = 2  # the daily run keeps this many waiting, so 换一批 shows the next one at once
LOOK_TIMEOUT_SECONDS = 780  # company discovery commonly takes 5-10 min; expire a truly stuck look
NOTE_TTL_SECONDS = 600  # expire transient failure/timeout notes so they never linger forever
TIMEOUT_NOTE = "获取超时，暂未获取到推荐结果，请稍后重试"

PROMPT = """下面是一位求职者自己挑的公司名单，共 {n} 家。先想清楚这些公司为什么会出现在同一个人的名单上，再总结。

{about}名单：{names}

只输出 JSON：
{{"traits": ["共同点，每条 6–16 个字"], "groups": [{{"name": "这一类公司的正式名称，4–10 个字", "members": ["名单里属于这一类的公司，最典型的在前，最多 6 家"], "alike": "再找这一类的新公司时看什么，30 字以内"}}]}}
要求：
- traits 3–5 条，写名单里大多数公司共有的特点，最突出的在前。只写公司的特点，不写求职者自己的要求。要具体，能用来判断一家新公司像不像，比如「有自己的模型或研究团队」「在新加坡或东京有工程团队」「小型团队，专注开发者工具」；不要写「都是科技公司」这种放之四海皆准的话。用正式的书面语。
- groups 3–6 类，公司多的在前。每家公司最多归一类，members 只能用名单里的原名。"""


def listed(conn: sqlite3.Connection, user_id: int, *, after: datetime | None = None) -> list[dict]:
    """The companies on this account's list: {name, type, size}. When `after` is set, keep only rows created after it."""
    from . import soft_memory

    rows = conn.execute("""SELECT f.name, c.company_type, c.company_size, f.created_at FROM user_companies f
                           LEFT JOIN companies c ON c.id = f.company_id WHERE f.user_id = ? ORDER BY f.created_at, f.rowid""",
                        (user_id,)).fetchall()
    if user_id == OWNER_ID:
        rows = conn.execute("""SELECT name, company_type, company_size, created_at FROM companies WHERE origin = 'list' AND active = 1
                               ORDER BY id""").fetchall() + rows
    seen: dict[str, dict] = {}
    for r in rows:
        if after is not None:
            dt = soft_memory._parse_iso_utc(r["created_at"])
            if dt is None or dt <= after:
                continue
        seen.setdefault(r["name"].lower(), {"name": r["name"], "type": r["company_type"] or "", "size": r["company_size"] or ""})
    return list(seen.values())


def saved(conn: sqlite3.Connection, user_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM company_tastes WHERE user_id = ?", (user_id,)).fetchone()
    return row and {"traits": json.loads(row["traits"]), "groups": json.loads(row["groups"]),
                    "based_on": json.loads(row["based_on"])}


def clean(out: dict, names: list[str]) -> dict | None:
    """The model's answer, kept to what can be shown and used; None when there is nothing to use."""
    real = {n.lower(): n for n in names}
    traits = [t.strip()[:24] for t in out.get("traits") or [] if isinstance(t, str) and t.strip()][:5]
    groups, taken = [], set()
    for g in out.get("groups") or []:
        if not isinstance(g, dict) or not str(g.get("name") or "").strip():
            continue
        members = [real[m.strip().lower()] for m in g.get("members") or [] if isinstance(m, str) and m.strip().lower() in real]
        members = [m for m in dict.fromkeys(members) if m not in taken][:6]
        if members:
            taken.update(members)
            groups.append({"name": str(g["name"]).strip()[:14], "members": members, "alike": str(g.get("alike") or "").strip()[:60]})
    return {"traits": traits, "groups": groups[:6]} if traits and groups else None


def understand(conn: sqlite3.Connection, llm: GLMClient, model: str, fallback_model: str, user_id: int, about: str = "") -> dict | None:
    """What the companies on the list have in common, worked out again once the list has changed by a tenth (three
    companies at least). None when the list is too short, or the model gave nothing to use."""
    from . import soft_memory

    if not soft_memory.generate_enabled(conn, user_id):
        return saved(conn, user_id) if soft_memory.use_enabled(conn, user_id) else None
    cutoff = soft_memory.cleared_before_at(conn, user_id)
    companies = listed(conn, user_id, after=cutoff)
    if len(companies) < MIN_LISTED:
        return None
    names = [c["name"] for c in companies]
    known = saved(conn, user_id)
    if known and len(set(names) ^ set(known["based_on"])) < max(3, len(names) // 10):
        return known
    detail = lambda c: "，".join(x for x in (c["type"], c["size"]) if x)  # noqa: E731
    prompt = PROMPT.format(n=len(names), about=f"求职者：{about}\n" if about else "",
                           names="、".join(c["name"] + (f"（{detail(c)}）" if detail(c) else "") for c in companies[-MAX_LISTED:]))
    primary = (model or "").strip()
    if not primary:
        from .config import load_settings

        primary = (load_settings().memory_model or "").strip()
    models = tuple(m for m in dict.fromkeys((primary, (fallback_model or "").strip())) if m)
    for m in models:
        try:
            found = clean(llm.chat_json(purpose="company-taste", model=m, reasoning_effort="low", max_tokens=8192,
                                        messages=[{"role": "user", "content": prompt}]), names)
        except LLMError as exc:
            if exc.is_content_refusal or exc.status_code in (400, 401, 403, 422):
                break
            continue
        if found:
            conn.execute("""INSERT INTO company_tastes (user_id, traits, groups, based_on, created_at) VALUES (?, ?, ?, ?, ?)
                            ON CONFLICT (user_id) DO UPDATE SET traits = excluded.traits, groups = excluded.groups,
                              based_on = excluded.based_on, created_at = excluded.created_at""",
                         (user_id, json.dumps(found["traits"], ensure_ascii=False), json.dumps(found["groups"], ensure_ascii=False),
                          json.dumps(names, ensure_ascii=False), now_iso()))
            conn.commit()
            return saved(conn, user_id)
    return known


def group_for(conn: sqlite3.Connection, user_id: int, taste: dict) -> dict:
    """The kind of company the next batch is about: the one with the fewest batches so far, the biggest kind first. A
    look that was cut off isn't one, so its kind keeps its turn."""
    had = Counter(r["theme"] for r in conn.execute(
        """SELECT COALESCE(b.theme, (SELECT s.theme FROM company_suggestions s WHERE s.batch = b.id LIMIT 1)) AS theme
           FROM company_batches b WHERE b.user_id = ?""", (user_id,)))
    return min(taste["groups"], key=lambda g: had[g["name"]])


def looked_for(conn: sqlite3.Connection, batch: int, group: dict) -> None:
    """This batch's look for that kind is over, whether it brought anything or not."""
    conn.execute("UPDATE company_batches SET theme = ? WHERE id = ?", (group["name"], batch))
    conn.commit()


# ---------- batches ----------
def waiting(conn: sqlite3.Connection, user_id: int) -> list[int]:
    """Batches with companies not decided on yet, the one on the page first."""
    return [r["batch"] for r in conn.execute("""SELECT DISTINCT COALESCE(batch, 0) AS batch FROM company_suggestions
                                                WHERE user_id = ? AND status = 'new' ORDER BY 1""", (user_id,))]


def put_aside(conn: sqlite3.Connection, user_id: int, before: int) -> None:
    """换一批: what is left of the batches before this one has been seen, without a yes or a no."""
    conn.execute("""UPDATE company_suggestions SET status = 'passed', decided_at = ?
                    WHERE user_id = ? AND status = 'new' AND COALESCE(batch, 0) < ?""", (now_iso(), user_id, before))
    conn.commit()


def overview(conn: sqlite3.Connection, user_id: int) -> dict:
    """推荐新公司 on the page: what the list has in common, the batch to look at, and whether another is being found."""
    from . import soft_memory
    from .board import company_suggestions

    _expire_stale(user_id)
    count = len(listed(conn, user_id))
    taste = saved(conn, user_id) if (count >= MIN_LISTED and soft_memory.use_enabled(conn, user_id)) else None
    with _lock:
        looking = _looking.get(user_id, "")
        note = _notes.get(user_id, "")
    out = {"items": [], "theme": "", "alike": [], "listed": count, "traits": taste["traits"] if taste else [],
           "looking": looking, "note": note}
    batches = waiting(conn, user_id)
    if batches:
        out["items"] = company_suggestions(conn, user_id, batches[0])
        about = conn.execute("SELECT theme, alike FROM company_suggestions WHERE user_id = ? AND batch = ? AND theme IS NOT NULL",
                             (user_id, batches[0])).fetchone()
        if about:
            out.update(theme=about["theme"], alike=json.loads(about["alike"] or "[]"))
    return out


def batches_today(conn: sqlite3.Connection, user_id: int) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM company_batches WHERE user_id = ? AND created_at >= ?",
                        (user_id, now_iso()[:10])).fetchone()["n"]


def may_look(conn: sqlite3.Connection, user: dict) -> bool:
    """Whether the account may have another batch looked for today."""
    return batches_today(conn, user["id"]) < (ADMIN_DAILY_BATCHES if user["role"] == "admin" else MEMBER_DAILY_BATCHES)


def keep_some(conn: sqlite3.Connection, settings, user: dict) -> None:
    """After a decision: when none is left to look at, the next batch is looked for without being asked."""
    if not waiting(conn, user["id"]) and len(listed(conn, user["id"])) >= MIN_LISTED and may_look(conn, user):
        start(settings, user["id"])


_lock = threading.Lock()
_looking: dict[int, str] = {}  # accounts a batch is being found for, and how far it is (as the page says it)
_started: dict[int, float] = {}  # monotonic start time for each look started via start()
_runs: dict[int, object] = {}  # run token per account so a timed-out thread cannot clobber a newer run
_threads: dict[int, threading.Thread] = {}  # active worker thread per account for step()
_running = 0  # workers currently holding _two_at_a_time
_notes: dict[int, str] = {}  # what came of the last look, when it wasn't companies
_note_at: dict[int, float] = {}  # monotonic timestamp when _notes[user_id] was set
_two_at_a_time = threading.BoundedSemaphore(2)


def _set_note(user_id: int, text: str) -> None:
    _notes[user_id] = text
    _note_at[user_id] = time.monotonic()


def _clear_note(user_id: int) -> None:
    _notes.pop(user_id, None)
    _note_at.pop(user_id, None)


def _expire_stale(user_id: int) -> None:
    """Clear a look past LOOK_TIMEOUT_SECONDS and expire old transient notes."""
    now = time.monotonic()
    with _lock:
        started = _started.get(user_id)
        if user_id in _looking and started is not None and now - started >= LOOK_TIMEOUT_SECONDS:
            _looking.pop(user_id, None)
            _started.pop(user_id, None)
            _runs.pop(user_id, None)
            _threads.pop(user_id, None)
            _set_note(user_id, TIMEOUT_NOTE)
        note_at = _note_at.get(user_id)
        if user_id in _notes and note_at is not None and now - note_at >= NOTE_TTL_SECONDS:
            _clear_note(user_id)


def step(user_id: int, text: str) -> None:
    with _lock:
        if user_id not in _looking:
            return
        owner_thread = _threads.get(user_id)
        if owner_thread is None or owner_thread is threading.current_thread():
            _looking[user_id] = text


def resume(settings) -> list[int]:
    """As the site starts: looks that were cut off begin again (a deploy replaces the container they run in). One that
    is hours old, that a later one followed, or that had already brought its companies is let go."""
    from . import db

    conn = db.connect(settings.db_path)
    try:
        since = (datetime.now(timezone.utc) - timedelta(hours=3)).replace(microsecond=0).isoformat()
        cut_off = [r["user_id"] for r in conn.execute(
            """SELECT b.user_id FROM company_batches b WHERE b.finished_at IS NULL AND b.created_at >= ?
                 AND NOT EXISTS (SELECT 1 FROM company_batches n WHERE n.user_id = b.user_id AND n.id > b.id)
                 AND NOT EXISTS (SELECT 1 FROM company_suggestions s WHERE s.batch = b.id)""", (since,))]
        conn.execute("UPDATE company_batches SET finished_at = ? WHERE finished_at IS NULL", (now_iso(),))  # tried again once
        conn.commit()
    finally:
        conn.close()
    return [uid for uid in cut_off if start(settings, uid)]


def draw(settings) -> None:
    """As the site starts: companies already waiting on a page get their icons, in the background."""
    def work() -> None:
        from . import db
        from .discovery import draw_waiting
        from .net import web_client

        conn = db.connect(settings.db_path)
        try:
            with web_client(settings) as http:
                draw_waiting(conn, http)
        except Exception:  # noqa: BLE001 - they show their first letter instead
            logging.getLogger("uvicorn.error").exception("company icons")
        finally:
            conn.close()

    threading.Thread(target=work, name="company-icons", daemon=True).start()


def start(settings, user_id: int) -> bool:
    """Find this account's next batch in the background; it takes the place of the one on the page once it is there.
    False when that is already going on."""
    _expire_stale(user_id)
    token = object()
    with _lock:
        if user_id in _looking:
            return False
        _looking[user_id] = "正在分析公司名单" if _running < 2 else "排队等待中"
        _started[user_id] = time.monotonic()
        _runs[user_id] = token
        _clear_note(user_id)

    def work() -> None:
        global _running
        from . import db
        from .discovery import Discovery
        from .llm import for_user
        from .net import web_client
        from .userprefs import get_profile, user_settings

        try:
            with _two_at_a_time:
                with _lock:
                    if _runs.get(user_id) is not token:
                        return
                    _running += 1
                    _looking[user_id] = "正在分析公司名单"
                try:
                    with web_client(settings) as http:
                        conn = db.connect(settings.db_path)
                        try:
                            out = Discovery(conn, http, for_user(GLMClient(settings, conn), user_id), settings.glm_api_key,
                                            settings.analysis_model, settings.analysis_fallback_model).run(
                                user_settings(conn, user_id), user_id=user_id, profile=get_profile(conn, user_id))
                            with _lock:
                                still_current = _runs.get(user_id) is token
                            if still_current and out.get("saved"):
                                put_aside(conn, user_id, out["batch"])
                            elif not still_current and out.get("saved"):
                                with _lock:
                                    if _runs.get(user_id) is None and _notes.get(user_id) == TIMEOUT_NOTE:
                                        _clear_note(user_id)
                        finally:
                            conn.close()
                finally:
                    with _lock:
                        _running -= 1
            with _lock:
                if _runs.get(user_id) is token:
                    if out.get("skipped"):
                        _set_note(user_id, "请先在设置中选择求职方向与地区")
                    elif not out["saved"]:
                        _set_note(user_id, "暂未找到匹配的公司，请稍后重试")
        except Exception:  # noqa: BLE001 - say so on the page; never take the site down
            with _lock:
                if _runs.get(user_id) is token:
                    _set_note(user_id, "获取失败，请稍后重试")
        finally:
            with _lock:
                if _runs.get(user_id) is token:
                    _looking.pop(user_id, None)
                    _started.pop(user_id, None)
                    _runs.pop(user_id, None)
                    _threads.pop(user_id, None)

    worker = threading.Thread(target=work, name=f"companies-{user_id}", daemon=True)
    with _lock:
        if _runs.get(user_id) is token:
            _threads[user_id] = worker
    worker.start()
    return True
