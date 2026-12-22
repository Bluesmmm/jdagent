"""Work the board starts and leaves running: scoring one account's jobs (after the interview, or a new resume)."""
from __future__ import annotations

import json
import threading

from . import db
from .config import Settings
from .db import now_iso

_running: set[int] = set()
_lock = threading.Lock()


def scoring_progress(conn, user_id: int) -> dict | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (f"scoring:{user_id}",)).fetchone()
    return json.loads(row["value"]) if row else None


def _set_progress(conn, user_id: int, value: dict) -> None:
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                 (f"scoring:{user_id}", json.dumps(value)))
    conn.commit()


def start_user_scoring(settings: Settings, user_id: int) -> bool:
    """Score everything on one account's board in a background thread. False when it is already running."""
    with _lock:
        if user_id in _running:
            return False
        _running.add(user_id)

    def work() -> None:
        from .llm import GLMClient
        from .pipeline import score_pending
        from .userprefs import user_settings

        conn = db.connect(settings.db_path)
        started = now_iso()
        state = {"running": True, "done": 0, "total": 0, "startedAt": started}
        try:
            _set_progress(conn, user_id, state)

            def progress(done: int, total: int) -> None:
                state.update(done=done, total=total)
                if done == total or done % 5 == 0:
                    _set_progress(conn, user_id, state)

            summary = score_pending(conn, GLMClient(settings, conn), user_settings(conn, user_id), settings.score_model,
                                    workers=settings.score_workers, user_id=user_id, progress=progress)
            state.update(done=summary["scored"], total=summary["candidates"], failed=len(summary["failed"]))
        except Exception as exc:  # noqa: BLE001 - recorded for the board; never take the API down
            state["error"] = str(exc)[:200]
        finally:
            state.update(running=False, finishedAt=now_iso())
            _set_progress(conn, user_id, state)
            conn.close()
            with _lock:
                _running.discard(user_id)

    threading.Thread(target=work, name=f"score-{user_id}", daemon=True).start()
    return True
