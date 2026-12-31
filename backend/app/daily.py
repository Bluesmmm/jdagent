"""Scheduled work, run by cron on the server (deploy/jobboard.cron). Singapore time:

- `python -m app.daily web`: every 3 hours. Sync the company list from Feishu, read every company's careers site,
  delete jobs older than three weeks, then refresh filters and score what's new for every account, and look into the
  companies and pay behind what is on people's boards (research.py).
- `python -m app.daily x`: 09:30 and 15:30. Search X for direct-hire posts, then score what came in.
- `python -m app.daily discover`: once a day. Look for companies outside the list (日报「推荐新公司」).
- `python -m app.daily` (or `all`): all of the above, one after another, for a run by hand.

The sites people log in to (BOSS直聘, 脉脉, LinkedIn) are looked at by `python -m app.agent_run`, also at 09:30
and 15:30.
"""
from __future__ import annotations

import json
import logging
import sys

from . import db
from . import research
from .config import Settings, load_settings
from .discovery import Discovery
from .feishu import FeishuError
from .feishu_sync import feishu_from_settings, sync_companies
from .following import resolve as resolve_following
from .llm import GLMClient
from .net import web_client
from .pipeline import collect, pay_again, place_again, prune_old_jobs, refresh_filters, score_pending, scoring_users
from .userprefs import user_settings as _settings
from .x_source import run_x

log = logging.getLogger(__name__)


def _is_bridge_unavailable(exc: BaseException) -> bool:
    cur: BaseException | None = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        if isinstance(cur, (ConnectionRefusedError, FileNotFoundError)):
            return True
        seen.add(id(cur))
        cur = cur.__cause__
    return False


def _cleanup_old_sessions(conn) -> dict:
    from . import askme

    rows = conn.execute(
        "SELECT session_id FROM conversation_old_sessions WHERE deleted_at IS NULL ORDER BY created_at ASC, session_id ASC"
    ).fetchall()
    deleted = 0
    failed = 0
    skipped = 0
    for idx, row in enumerate(rows):
        sid = row["session_id"]
        try:
            askme.delete_records([sid])
        except Exception as exc:  # noqa: BLE001 - best-effort cleanup; never block scheduled web run
            if _is_bridge_unavailable(exc):
                skipped = len(rows) - idx
                log.warning("askme bridge unavailable while cleaning old sessions; skipping %d remaining", skipped)
                break
            failed += 1
            log.warning("failed to delete old session %s: %s", sid[:8], type(exc).__name__)
            continue
        conn.execute(
            "UPDATE conversation_old_sessions SET deleted_at = ? WHERE session_id = ? AND deleted_at IS NULL",
            (db.now_iso(), sid),
        )
        conn.commit()
        deleted += 1
    return {"deleted": deleted, "failed": failed, "skipped": skipped}


def score_everyone(conn, settings: Settings, llm: GLMClient) -> dict:
    """Refresh each account's filters and score its new or changed jobs."""
    out = {}
    for uid in scoring_users(conn):
        mine = _settings(conn, uid)
        refresh_filters(conn, mine, uid)
        out[uid] = score_pending(conn, llm, mine, settings.score_model, workers=settings.score_workers, user_id=uid)
    llm.user_id = None
    return out


def run_web(conn, settings: Settings) -> dict:
    from . import behavior_events, custom_sources, memory
    from .source_config import effective_web_config, is_due, mark_ran

    report: dict = {"expiredHides": memory.expire_hidden_jobs(conn)}
    try:
        report["prunedBehaviorEvents"] = behavior_events.prune_old_events(conn, days=90)
    except Exception as exc:  # noqa: BLE001 - best-effort retention cleanup; never block scheduled web run
        conn.rollback()
        log.warning("pruning old behavior events failed: %s", type(exc).__name__)
        report["prunedBehaviorEvents"] = {"error": type(exc).__name__}
    prefs = _settings(conn)
    web_on = prefs["sources"].get("官网") is not False  # 公司官网 can be switched off on the 数据源 page
    web_cfg = effective_web_config(conn, settings)
    web_due = is_due(conn, "web", web_cfg["intervalHours"])
    with web_client(settings) as http:
        if web_due:
            target = feishu_from_settings(settings, http, conn)
            if target:
                try:
                    report["companies"] = sync_companies(conn, *target)
                except FeishuError as exc:  # keep going with the last list
                    report["companies"] = {"error": str(exc)}
            if web_on:  # companies people follow: find the careers sites not found yet, then read them with the rest
                finder = Discovery(conn, http, GLMClient(settings, conn), settings.glm_api_key, settings.analysis_model,
                                   settings.analysis_fallback_model)
                report["following"] = resolve_following(conn, finder)
            report["collect"] = collect(conn, http) if web_on else {"skipped": "公司官网已关闭"}
            mark_ran(conn, "web")
        else:
            report["collect"] = {"skipped": f"未到配置间隔（每 {web_cfg['intervalHours']} 小时）"}
        report["custom"] = custom_sources.run_due_custom_sources(conn, http)
    if web_due or report["custom"].get("new"):
        report["placed"], report["paid"] = place_again(conn), pay_again(conn)
    if web_due:
        report["prune"] = prune_old_jobs(conn, days=web_cfg["jobMaxAgeDays"])
    if web_due or report["custom"].get("new"):
        report["score"] = score_everyone(conn, settings, GLMClient(settings, conn))
    if web_due:
        report["research"] = research.every_round(conn, settings)
    report["oldSessions"] = _cleanup_old_sessions(conn)
    return report


def run_x_search(conn, settings: Settings) -> dict:
    from .source_config import effective_x_config, is_due

    x_cfg = effective_x_config(conn, settings)
    if not is_due(conn, "x", x_cfg["intervalHours"]):
        return {"x": {"skipped": f"未到配置间隔（每 {x_cfg['intervalHours']} 小时）"}}
    prefs = _settings(conn)
    llm = GLMClient(settings, conn)
    with web_client(settings) as http:
        report = {"x": run_x(conn, settings, prefs, http, llm)}
    if report["x"].get("new"):
        report["score"] = score_everyone(conn, settings, llm)
    return report


BLOGGERS_ENOUGH = 10  # an account following this many X 博主 gets no more suggestions
PENDING_ENOUGH = 6  # nor while this many are still waiting for its answer


def run_discover(conn, settings: Settings) -> dict:
    """推荐新公司 for every account that hasn't enough batches waiting (taste.py); and X 博主 in its field while X is on and
    it hasn't enough."""
    from . import behavior_memory, bloggers, memory, soft_memory, taste
    from .llm import for_user
    from .userprefs import get_profile

    board = _settings(conn)["sources"]
    out: dict = {}
    for uid in memory.gather(conn):  # why things were hidden, where that hasn't been worked out yet
        with GLMClient(settings, conn) as llm:
            memory.understand(conn, for_user(llm, uid), settings.memory_model, settings.analysis_fallback_model, uid,
                              memory.about(conn, uid))
    try:
        out["memory"] = soft_memory.catch_up_pending(conn, settings)
    except Exception as exc:  # noqa: BLE001 - catch-up is best-effort; never block daily discovery
        out["memory"] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
    try:
        out["behaviorMemory"] = behavior_memory.run_daily(conn, settings)
    except Exception as exc:  # noqa: BLE001 - behavior sync is best-effort; never block daily discovery
        conn.rollback()
        out["behaviorMemory"] = {"error": type(exc).__name__}
    with web_client(settings) as http:
        for uid in scoring_users(conn):
            with GLMClient(settings, conn) as llm:
                for_user(llm, uid)
                report: dict = {}
                if board.get("官网") is not False and len(taste.waiting(conn, uid)) < taste.READY_BATCHES:
                    try:
                        report["companies"] = Discovery(conn, http, llm, settings.glm_api_key, settings.analysis_model,
                                                        settings.analysis_fallback_model).run(
                            _settings(conn, uid), user_id=uid, profile=get_profile(conn, uid))
                    except Exception as exc:  # discovery is a bonus; never fail the run over it
                        report["companies"] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
                followed = conn.execute("SELECT COUNT(*) FROM user_bloggers WHERE user_id = ?", (uid,)).fetchone()[0]
                pending = conn.execute("SELECT COUNT(*) FROM blogger_suggestions WHERE user_id = ? AND status = 'new'",
                                       (uid,)).fetchone()[0]
                from .source_config import effective_x_token

                if board.get("X 直招") is True and effective_x_token(conn, settings) and followed < BLOGGERS_ENOUGH and pending < PENDING_ENOUGH:
                    try:
                        report["bloggers"] = bloggers.suggest(conn, settings, http, llm, uid)
                    except Exception as exc:  # noqa: BLE001 - a bonus too
                        report["bloggers"] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
                out[uid] = report
    return {"discover": out}


JOBS = {"web": run_web, "x": run_x_search, "discover": run_discover}


def run(which: str = "all") -> dict:
    settings = load_settings()
    conn = db.connect(settings.db_path)
    try:
        if which == "all":
            report: dict = {}
            for job in ("web", "x", "discover"):
                report.update(JOBS[job](conn, settings))
            return report
        return JOBS[which](conn, settings)
    finally:
        conn.close()


def run_daily() -> dict:
    """Everything once (the old single daily run)."""
    return run("all")


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    if which not in (*JOBS, "all"):
        raise SystemExit(f"用法：python -m app.daily [{'|'.join(JOBS)}|all]")
    print(json.dumps(run(which), ensure_ascii=False, indent=2))
