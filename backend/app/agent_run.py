"""The agent's daily look at the sites people log in to, in the server's own browser, for each account in turn.

For each site an account switched on: open a context of its own filled with that account's saved login, open its
searches, read the result cards, let the model pick the ones worth opening, open those one at a time with a long pause
between pages, and add each to that account's board (read and scored like any other job, seen by nobody else). The
cookies the site set meanwhile are saved back. A login wall or a verification page stops the run; the site then waits
until the account deals with it on the 数据源 page. Runs from cron (`python -m app.agent_run`, once a day) or when
you press 现在看一次. One run at a time: there is one browser.
"""
from __future__ import annotations

import fcntl
import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

from . import db, logins
from .agent import (SITES, get_state, logged_in, look_start, pick, plan, read_page_expression, record_run,
                    running_now, set_state)
from .userprefs import user_settings as _settings
from .browser import BrowserError, Context, devtools_url
from .config import Settings, load_settings
from .db import now_iso
from .importer import import_items
from .llm import GLMClient, LLMError, for_user
from .normalize import parse_time

MANUAL_COOLDOWN = timedelta(hours=1)  # a site you ran by hand rests an hour before the next run


class Stop(Exception):
    """You asked the agent to stop."""


class Busy(Exception):
    """Another run holds the agent."""


class ServerBrowser:
    """The `browser` container, as the agent uses it: a context per look, with the account's login in it, going out
    through the site's proxy when it has one (脉脉: the Hong Kong relay)."""

    def __init__(self, settings: Settings):
        self.base = devtools_url(settings)
        self.proxies = settings.site_proxies

    def context(self, cookies: list[dict], site: str | None = None) -> Context:
        return Context(self.base, cookies, proxy=self.proxies.get(site or ""))


def _lock(settings: Settings):
    """One run at a time, across the API process and cron."""
    handle = open(settings.db_path.parent / "agent.lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise Busy("其他网站正在检索，请稍候") from exc
    return handle


def _stop_asked(conn: sqlite3.Connection, site: str, user_id: int) -> bool:
    return bool(get_state(conn, site, user_id)["stop"])


def _wait(conn: sqlite3.Connection, site: str, user_id: int, seconds: float, sleep) -> None:
    """The pause between two pages, a second at a time so a stop is noticed quickly."""
    for _ in range(max(0, round(seconds))):
        if _stop_asked(conn, site, user_id):
            raise Stop
        sleep(1)
    if _stop_asked(conn, site, user_id):
        raise Stop


def read(page, url: str, site: dict, listing: bool, sleep) -> dict:
    """Open a page and read it once it has filled in. Result lists are read twice, since they keep loading."""
    page.navigate(url)
    expression = read_page_expression(site, listing)
    got: dict = {}
    for _ in range(8):
        try:
            got = page.evaluate(expression) or {}
        except BrowserError:
            got = {}
        if got.get("blocked") or (got.get("cards") if listing else got.get("length", 0) > 600):
            break
        sleep(2)
    if listing and got.get("cards") and not got.get("blocked"):
        sleep(2)
        try:
            again = page.evaluate(expression) or {}
        except BrowserError:
            again = {}
        if again.get("blocked") or len(again.get("cards") or []) > len(got["cards"]):
            got = again
    return got


def _visit(conn: sqlite3.Connection, settings: Settings, key: str, user_id: int, browser, sleep) -> dict:
    prefs = _settings(conn, user_id)
    from .userprefs import get_profile

    conf = plan(prefs, keywords=get_profile(conn, user_id)["keywords"])["sites"][key]
    if not conf["enabled"]:
        return {"status": "off"}
    if not conf["searches"]:
        return {"status": "nothing", "note": "暂无检索内容"}
    cookies = logins.cookies(conn, user_id, key)
    if not cookies or logged_in(key, cookies, get_state(conn, key, user_id)) is False:
        return {"status": "login"}
    try:
        context = browser.context(cookies, key)
    except BrowserError:
        return {"status": "error", "note": "浏览服务暂无响应，请稍后重试"}
    try:
        result = _look(conn, settings, key, user_id, prefs, conf, context, sleep)
    finally:
        try:
            fresh = context.cookies()
            if logged_in(key, fresh, get_state(conn, key, user_id)) is not False:
                logins.save(conn, user_id, key, fresh)  # the site may have renewed the session meanwhile
        except (BrowserError, logins.LoginError):
            pass
        context.close()
    return result


def _look(conn: sqlite3.Connection, settings: Settings, key: str, user_id: int, prefs: dict, conf: dict, context,
          sleep) -> dict:
    site = SITES[key]
    llm = for_user(GLMClient(settings, conn), user_id)
    counts = {"searched": 0, "found": 0, "opened": 0, "imported": 0, "kept": 0}
    total = len(conf["searches"]) + conf["maxOpen"]
    first = True

    def step(phase: str, done: int) -> None:
        nonlocal first
        if not first:
            _wait(conn, key, user_id, conf["pauseSeconds"], sleep)
        first = False
        if _stop_asked(conn, key, user_id):
            raise Stop
        set_state(conn, key, user_id=user_id, phase=phase, done=done, total=total)

    page = context.page()
    try:
        cards: list[dict] = []
        debug: list[dict] = []
        for i, search in enumerate(conf["searches"]):
            step(f"检索「{search['label']}」", i)
            got = read(page, search["url"], site, True, sleep)
            counts["searched"] += 1
            if got.get("blocked"):
                return {**counts, "status": got["blocked"], "url": got.get("url")}
            cards += got.get("cards") or []
            if not got.get("cards") and len(debug) < 3:
                debug.append({k: got.get(k) for k in ("url", "title", "head", "links")})
        if not cards:
            return {**counts, "status": "nothing", "note": "未能识别检索结果", "debug": debug}

        chosen = pick(conn, llm, settings.score_model, prefs, key, cards, conf["maxOpen"], user_id=user_id)
        counts["found"] = chosen["found"]
        total = counts["searched"] + len(chosen["open"])
        set_state(conn, key, user_id=user_id, total=total)
        if not chosen["open"]:
            return {**counts, "status": "ok", "note": "暂无新岗位"}

        unsaved = 0
        for j, url in enumerate(chosen["open"]):
            step("解析岗位", counts["searched"] + j)
            got = read(page, url, site, False, sleep)
            if got.get("blocked"):
                return {**counts, "status": got["blocked"], "url": got.get("url")}
            counts["opened"] += 1
            text = got.get("text") or ""
            if len(text) < 200:
                continue
            try:
                out = import_items(conn, llm, [{"source": key, "url": got.get("url") or url, "text": text}],
                                   model=settings.score_model, user_ids=[user_id], owner_id=user_id)
            except (LLMError, RuntimeError):
                unsaved += 1
                continue
            unsaved += len(out["failed"])
            counts["imported"] += out["new"]
            if out["job_ids"]:
                marks = ",".join("?" * len(out["job_ids"]))
                counts["kept"] += conn.execute(
                    f"""SELECT COUNT(DISTINCT job_id) AS n FROM user_jobs
                        WHERE user_id = ? AND job_id IN ({marks}) AND filter_reason IS NULL""",
                    [user_id, *out["job_ids"]]).fetchone()["n"]
        set_state(conn, key, user_id=user_id, done=total)
        return {**counts, "status": "ok", "note": f"{unsaved} 个岗位保存失败" if unsaved else ""}
    finally:
        page.close()


def run_site(conn: sqlite3.Connection, settings: Settings, key: str, user_id: int, *, browser=None,
             sleep=time.sleep) -> dict:
    """One look at one site for one account. Raises Busy when another run holds the agent."""
    handle = _lock(settings)
    started = now_iso()
    try:
        set_state(conn, key, user_id=user_id, running=1, stop=0, phase="准备中", done=0, total=0)
        try:
            result = _visit(conn, settings, key, user_id, browser or ServerBrowser(settings), sleep)
        except Stop:
            result = {"status": "stopped"}
        except (BrowserError, LLMError) as exc:
            result = {"status": "error", "note": str(exc)[:200]}
    finally:
        set_state(conn, key, user_id=user_id, running=0, stop=0, phase=None)
        handle.close()
    if result["status"] in ("login", "verify"):
        set_state(conn, key, user_id=user_id, risk=result["status"], risk_url=result.get("url"))
    if result["status"] != "off":
        record_run(conn, key, {"startedAt": started, **result}, user_id=user_id)
    return result


def last_run(conn: sqlite3.Connection, key: str, user_id: int) -> dict | None:
    row = conn.execute("SELECT started_at, finished_at, summary FROM runs WHERE kind = ? ORDER BY id DESC LIMIT 1",
                       (f"agent:{key}@{user_id}",)).fetchone()
    if not row:
        return None
    return {"started_at": row["started_at"], "finished_at": row["finished_at"], **json.loads(row["summary"] or "{}")}


def why_not_now(conn: sqlite3.Connection, key: str, user_id: int) -> str | None:
    """Why a look by hand can't start right now, or None when it can."""
    busy = running_now(conn)
    if busy:
        return f"正在检索{busy}，请稍候"
    prev = last_run(conn, key, user_id)
    finished = parse_time(prev["finished_at"]) if prev else None
    if prev and prev.get("status") in ("ok", "nothing") and finished and datetime.now(timezone.utc) - finished < MANUAL_COOLDOWN:
        return "近期已检索，请一小时后重试"
    return None


def start_in_background(settings: Settings, key: str, user_id: int) -> None:
    """现在看一次: run in a thread of the API process; progress shows on the 数据源 page."""
    def work() -> None:
        conn = db.connect(settings.db_path)
        try:
            run_site(conn, settings, key, user_id)
        except Busy:
            set_state(conn, key, user_id=user_id, running=0, phase=None)
        finally:
            conn.close()
    threading.Thread(target=work, name=f"agent-{key}-{user_id}", daemon=True).start()


def run_due(conn: sqlite3.Connection, settings: Settings, *, browser=None, sleep=time.sleep,
            now: datetime | None = None) -> dict:
    """The look at 09:30 and 15:30: for every account, each site it switched on, logged in to and isn't waiting on it
    for, once per look. A look by hand in the hour before counts as this one. Report keys are "boss@3"."""
    report: dict = {}
    since = look_start(now)[0] - MANUAL_COOLDOWN
    for key in SITES:
        for uid in logins.switched_on(conn, key):
            name = f"{key}@{uid}"
            if get_state(conn, key, uid)["risk"]:
                report[name] = {"skipped": "待用户处理"}
                continue
            prev = last_run(conn, key, uid)
            started = parse_time(prev["started_at"]) if prev else None
            if started and started >= since:
                report[name] = {"skipped": "本轮已检索"}
                continue
            try:
                report[name] = run_site(conn, settings, key, uid, browser=browser, sleep=sleep)
            except Busy as exc:
                report[name] = {"skipped": str(exc)}
    return report


if __name__ == "__main__":
    settings = load_settings()
    conn = db.connect(settings.db_path)
    try:
        print(json.dumps(run_due(conn, settings), ensure_ascii=False, indent=2))
    finally:
        conn.close()
