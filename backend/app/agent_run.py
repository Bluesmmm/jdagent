"""The agent's daily look at the sites people log in to, in the server's own browser, for each account in turn.

For each site an account switched on: open a context of its own filled with that account's saved login, open its
searches, read the result cards, let the model pick the ones worth opening, open those one at a time with a long pause
between pages, and add each to that account's board (read and scored like any other job, seen by nobody else). 脉脉's
job list is leafed through a few pages at a time instead of searched. Postings in the lists that say what they pay are
remembered to compare with, and at the end what 脉脉 or LinkedIn says about a few companies on the board is read
(research.py). The cookies the site set meanwhile are saved back. A login wall or a verification page stops the run; the site then waits
until the account deals with it on the 数据源 page. Runs from cron (`python -m app.agent_run`, once a day) or when
you press 现在看一次. One run at a time: there is one browser.
"""
from __future__ import annotations

import fcntl
import json
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from . import db, logins, pay_refs, research
from .agent import (SITES, TALK, TALK_COMPANIES, get_state, logged_in, look_start, may_fit, pages, pick, plan, read_page_expression, record_run,
                    running_now, set_state)
from .userprefs import user_settings as _settings
from .browser import BrowserError, Context, devtools_url
from .config import Settings, load_settings
from .db import now_iso
from .importer import import_items
from .llm import GLMClient, LLMError, for_user
from .normalize import parse_time
from .prefs import floor_cny_year, pay_cny_year

MANUAL_COOLDOWN = timedelta(hours=1)  # a site you ran by hand rests an hour before the next run


class Stop(Exception):
    """You asked the agent to stop."""


class Busy(Exception):
    """Another run holds the agent."""


class ServerBrowser:
    """The `browser` container, as the agent uses it: a context per look, with the account's login in it, going out
    through the site's proxy when it has one (domestic sites: the Hong Kong relay; overseas sites: Singapore direct)."""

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
        if site.get("scroll") and not got.get("blocked"):
            _scroll(page, expression, got, sleep)
    return got


# Moves the page, and any list inside it, down by most of a screen. True while there is more to see.
SCROLL_JS = """(() => {
  let moved = false;
  for (const el of new Set([document.scrollingElement, ...document.querySelectorAll("div, ul, main, section")])) {
    if (!el || el.scrollHeight < el.clientHeight + 200 || el.clientHeight < 200) continue;
    if (el !== document.scrollingElement && !/auto|scroll/.test(getComputedStyle(el).overflowY)) continue;
    const at = el.scrollTop;
    el.scrollTop = at + el.clientHeight * 0.8;
    moved = moved || el.scrollTop > at + 1;
  }
  return moved;
})()"""


def _scroll(page, expression: str, got: dict, sleep) -> None:
    """Adds the cards that only show further down the list to `got`."""
    seen = {c["url"] for c in got["cards"]}
    for _ in range(8):
        try:
            if not page.evaluate(SCROLL_JS):
                return
            sleep(2)
            more = (page.evaluate(expression) or {}).get("cards") or []
        except BrowserError:
            return
        got["cards"] += [c for c in more if c["url"] not in seen]
        seen |= {c["url"] for c in more}


def _visit(conn: sqlite3.Connection, settings: Settings, key: str, user_id: int, browser, sleep) -> dict:
    prefs = _settings(conn, user_id)
    from .source_config import agent_default_max_open, login_override
    from .userprefs import get_profile

    overrides = {k: login_override(conn, user_id, k) for k in SITES}
    conf = plan(prefs, keywords=get_profile(conn, user_id)["keywords"], overrides=overrides,
                default_max_open=agent_default_max_open(conn))["sites"][key]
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
        if key in TALK and result["status"] in ("ok", "nothing"):
            try:
                result = {**result, **_talk(conn, key, user_id, conf["pauseSeconds"], context, sleep)}
            except (BrowserError, Stop):  # the jobs are in: the look was a good one
                pass
    finally:
        try:
            fresh = context.cookies()
            if logged_in(key, fresh, get_state(conn, key, user_id)) is not False:
                logins.save(conn, user_id, key, fresh)  # the site may have renewed the session meanwhile
        except (BrowserError, logins.LoginError):
            pass
        context.close()
    return result


PAY = re.compile(r"\d+[kK]?\s*[-–]\s*\d+[kK](?:·\d+薪)?|\d+[kK](?:以上|以下)(?:·\d+薪)?")


def pay_in(text: str) -> str:
    """A salary as 脉脉 writes it, the way the board reads it: 40k-70k·16薪 → 40-70K·16薪."""
    pay = PAY.search(text)
    return re.sub(r"[kK]\s*([-–])", r"\1", pay.group(0)).replace("k", "K") if pay else ""


def fits(card: dict, title: re.Pattern, floor: float) -> bool:
    """Whether a job in a list of everything may be for this person: its title (the card's first line) and its pay."""
    pay = pay_cny_year(pay_in(card["text"])) if floor else None
    return bool(title.search(card["text"].strip().split("\n", 1)[0])) and not (pay and pay[1] < floor)


def as_item(source: str, url: str, got: dict) -> dict:
    """A job page as importer.import_items takes it. What a page says about itself (schema.org) needs no model."""
    about, text = got.get("about") or {}, got.get("text") or ""
    if not (about.get("title") and about.get("company") and len(about.get("description") or "") >= 200):
        return {"source": source, "url": url, "text": text}
    return {"source": source, "url": url, "text": about["description"], "title": about["title"], "company": about["company"],
            "city": (about.get("city") or "").replace("· 全部", "").strip(" ·"), "posted_at": about.get("posted"),
            "salary": pay_in(text[:600])}


def _look(conn: sqlite3.Connection, settings: Settings, key: str, user_id: int, prefs: dict, conf: dict, context,
          sleep) -> dict:
    from .userprefs import get_profile

    site = SITES[key]
    llm = for_user(GLMClient(settings, conn), user_id)
    counts = {"searched": 0, "found": 0, "opened": 0, "imported": 0, "kept": 0}
    start = get_state(conn, key, user_id)["page"] or 1
    todo = pages(conf["searches"], start)
    total = len(todo) + conf["maxOpen"]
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
        ended: set[str] = set()  # lists that were leafed through to the end
        for i, search in enumerate(todo):
            if search["label"] in ended:
                continue
            step(f"检索「{search['label']}」", i)
            got = read(page, search["url"], site, True, sleep)
            counts["searched"] += 1
            if got.get("blocked"):
                return {**counts, "status": got["blocked"], "url": got.get("url")}
            here = got.get("cards") or []
            cards += here
            if not here and (search["page"] or 1) > 1:
                ended.add(search["label"])
            elif len(here) < 5 and len(debug) < 3:  # the site may have changed: what its page looks like now
                debug.append({k: got.get(k) for k in ("url", "title", "head", "hints", "links")})
        leafed = [s["pages"] for s in conf["searches"] if s.get("pages")]
        if leafed:  # the next look goes on from here, or from the front once every list has ended
            set_state(conn, key, user_id=user_id, page=1 if len(ended) == len(conf["searches"]) else start + max(leafed))
        seen = {"debug": debug} if debug else {}
        pay_refs.keep_pay(conn, key, cards)
        if not cards:
            return {**counts, "status": "nothing", "note": "暂无新岗位" if ended else "未能识别检索结果", **seen}

        if leafed:  # a list of everything: only what may fit is worth the model's time
            title = may_fit(prefs, get_profile(conn, user_id)["keywords"])
            cards = [c for c in cards if fits(c, title, floor_cny_year(prefs))]
        chosen = pick(conn, llm, settings.score_model, prefs, key, cards, conf["maxOpen"], user_id=user_id)
        counts["found"] = chosen["found"]
        total = counts["searched"] + len(chosen["open"])
        set_state(conn, key, user_id=user_id, total=total)
        if not chosen["open"]:
            return {**counts, "status": "ok", "note": "暂无新岗位", **seen}

        unsaved = 0
        for j, url in enumerate(chosen["open"]):
            step("解析岗位", counts["searched"] + j)
            got = read(page, url, site, False, sleep)
            if got.get("blocked"):
                return {**counts, "status": got["blocked"], "url": got.get("url")}
            counts["opened"] += 1
            item = as_item(key, got.get("url") or url, got)
            if len(item["text"]) < 200:
                continue
            try:
                out = import_items(conn, llm, [item], model=settings.score_model, user_ids=[user_id], owner_id=user_id)
            except (LLMError, RuntimeError):
                unsaved += 1
                continue
            unsaved += len(out["failed"])
            counts["imported"] += out["new"]
            for jid in out["job_ids"] if got.get("logo") else ():
                row = conn.execute("SELECT company_id FROM jobs WHERE id = ?", (jid,)).fetchone()
                research.offer_logo(conn, row["company_id"], str(got["logo"])[:600])
            if out["job_ids"]:
                marks = ",".join("?" * len(out["job_ids"]))
                counts["kept"] += conn.execute(
                    f"""SELECT COUNT(DISTINCT job_id) AS n FROM user_jobs
                        WHERE user_id = ? AND job_id IN ({marks}) AND filter_reason IS NULL""",
                    [user_id, *out["job_ids"]]).fetchone()["n"]
        set_state(conn, key, user_id=user_id, done=total)
        return {**counts, "status": "ok", "note": f"{unsaved} 个岗位保存失败" if unsaved else "", **seen}
    finally:
        page.close()


def _talk(conn: sqlite3.Connection, key: str, user_id: int, pause: float, context, sleep) -> dict:
    """What the site says about a few companies on this account's board, kept for research.py to sum up. Returns what it
    adds to the look's report: how many were read, or that the site wants something from the person now."""
    talk, read_about, debug = TALK[key], 0, []
    todo = research.to_read(conn, key, user_id, TALK_COMPANIES)
    if not todo:
        return {}
    page = context.page()
    try:
        for c in todo:
            _wait(conn, key, user_id, pause, sleep)
            set_state(conn, key, user_id=user_id, phase=talk["phase"])
            url = talk["url"].format(name=quote(c["name"]), slug=quote(c["slug"]))
            got = read(page, url, {**SITES[key], **talk, "names": c["names"]}, True, sleep)
            if got.get("blocked"):
                return {"status": got["blocked"], "url": got.get("url"), "read": read_about}
            cards = got.get("cards") or []
            if key == "linkedin":
                research.heard(conn, c["id"], key, posts=research.posts(cards))
            else:
                research.heard(conn, c["id"], key, said=[re.sub(r"\s+", " ", x["text"])[:900] for x in cards[:25]], url=url)
            read_about += bool(cards)
            if not cards and not debug:  # nobody talks about it, or the site has changed: what its page looks like
                debug.append({k: got.get(k) for k in ("url", "title", "head", "hints", "links")})
        return {"read": read_about, **({"debug": debug} if debug else {})}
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
