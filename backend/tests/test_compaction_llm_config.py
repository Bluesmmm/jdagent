"""Batch 3 tests: GLMClient timeout/dict/close, source_config compaction rules, API validation, and PURPOSES."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import admin, api, db, source_config
from app.auth import Throttle, create_user
from app.config import Settings, load_settings
from app.llm import GLMClient, LLMFormatError, for_user


def _make_settings(tmp_path) -> Settings:
    return Settings(
        db_path=tmp_path / "b3.db",
        glm_api_key="test-key",
        glm_base_url="https://glm.test/api/paas/v4",
        score_model="glm-5.3-flash",
        analysis_model="glm-5.4",
        analysis_fallback_model="glm-5.3-flash",
        http_timeout=5,
        llm_timeout=120,
        score_workers=1,
        feishu_token=None,
        feishu_app=None,
        feishu_table=None,
    )


def _reply(content: str, finish: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        },
    )


def test_glm_client_per_call_timeout_and_dict_validation(tmp_path, monkeypatch):
    conn = db.connect(tmp_path / "llm.db")
    settings = _make_settings(tmp_path)
    monkeypatch.setattr(GLMClient, "_backoff", staticmethod(lambda _a: None))
    seen_timeouts: list[float | None] = []

    class SpyHTTP:
        def __init__(self):
            self.timeout = "shared-default"
            self.closed = False

        def post(self, url, *, json, headers, timeout):
            seen_timeouts.append(timeout)
            return _reply('{"ok": true}')

        def close(self):
            self.closed = True

    spy = SpyHTTP()
    client = GLMClient(settings, conn, http=spy)
    assert client.chat_json(purpose="chat-compact", model="glm-5.3-flash", messages=[], timeout=15.0) == {"ok": True}
    assert client.chat_json(purpose="chat-compact", model="glm-5.3-flash", messages=[]) == {"ok": True}
    assert seen_timeouts == [15.0, 120]
    assert client.timeout == 120
    assert spy.timeout == "shared-default"

    # Reject every non-dict JSON value with LLMFormatError
    for bad in ("[]", '"hello"', "123", "null", "true", "false"):
        bad_http = httpx.Client(transport=httpx.MockTransport(lambda _req, b=bad: _reply(b)))
        c = GLMClient(settings, conn, http=bad_http)
        try:
            with pytest.raises(LLMFormatError):
                c.chat_json(purpose="chat-compact", model="glm-5.3-flash", messages=[], attempts=1)
        finally:
            c.close()
    conn.close()


def test_glm_client_close_context_manager_log_conn_pragmas_and_for_user(tmp_path):
    db_path = tmp_path / "close.db"
    conn = db.connect(db_path)
    settings = _make_settings(tmp_path)
    settings = Settings(**{**settings.__dict__, "db_path": db_path})

    class SpyHTTP:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    # Owner-thread close via context manager closes http without closing caller-owned conn
    spy_owner = SpyHTTP()
    with GLMClient(settings, conn, http=spy_owner) as client:
        assert client._log_conn() is conn
    assert spy_owner.closed is True
    assert conn.execute("SELECT 1").fetchone()[0] == 1  # caller conn MUST stay open

    # Worker-thread _log_conn sets WAL and foreign_keys=ON, and close() closes worker log conn without closing self.conn
    spy_worker = SpyHTTP()
    c_multi = GLMClient(settings, conn, http=spy_worker)
    worker_state: dict = {}

    def worker():
        wlog = c_multi._log_conn()
        worker_state["same_as_owner"] = wlog is conn
        worker_state["journal_mode"] = wlog.execute("PRAGMA journal_mode").fetchone()[0].lower()
        worker_state["foreign_keys"] = wlog.execute("PRAGMA foreign_keys").fetchone()[0]
        c_multi.close()
        worker_state["local_cleared"] = getattr(c_multi._local, "conn", None) is None
        try:
            wlog.execute("SELECT 1")
            worker_state["wlog_closed"] = False
        except sqlite3.ProgrammingError:
            worker_state["wlog_closed"] = True

    t = threading.Thread(target=worker)
    t.start()
    t.join(timeout=5)
    assert worker_state == {
        "same_as_owner": False,
        "journal_mode": "wal",
        "foreign_keys": 1,
        "local_cleared": True,
        "wlog_closed": True,
    }
    assert spy_worker.closed is True
    assert conn.execute("SELECT 1").fetchone()[0] == 1

    # Separate GLMClient instances wrapped with for_user do not cross-contaminate user_id
    c1 = for_user(GLMClient(settings, conn, http=SpyHTTP()), 101)
    c2 = for_user(GLMClient(settings, conn, http=SpyHTTP()), 202)
    assert c1.user_id == 101 and c2.user_id == 202
    c1.close()
    c2.close()
    conn.close()


def test_source_config_compaction_defaults_clamping_null_bool_and_preclamp_order(tmp_path):
    conn = db.connect(tmp_path / "cfg.db")
    settings = _make_settings(tmp_path)
    try:
        # No platform_config row -> defaults
        defaults = source_config.chat_compact_config(conn)
        assert defaults == {
            "chatCompactEnabled": True,
            "chatCompactKeepTurns": 4,
            "chatCompactSoftChars": 18000,
            "chatCompactSwitchChars": 32000,
            "chatCompactHardChars": 50000,
            "chatCompactLargeDocChars": 10000,
            "chatCompactSummaryMaxChars": 1500,
        }

        # Valid out-of-range single-field clamping (keeping valid pre-clamp order)
        saved = source_config.save_platform_config(
            conn,
            settings,
            {
                "chatCompactEnabled": False,
                "chatCompactKeepTurns": 99,
                "chatCompactSoftChars": 70000,
                "chatCompactSwitchChars": 80000,
                "chatCompactHardChars": 200000,
                "chatCompactLargeDocChars": 100,
                "chatCompactSummaryMaxChars": 9999,
            },
        )
        assert saved["chatCompactEnabled"] is False
        assert saved["chatCompactKeepTurns"] == 10
        assert saved["chatCompactSoftChars"] == 60000
        assert saved["chatCompactSwitchChars"] == 80000
        assert saved["chatCompactHardChars"] == 120000
        assert saved["chatCompactLargeDocChars"] == 4000
        assert saved["chatCompactSummaryMaxChars"] == 4000

        # Explicit None keys MUST NOT overwrite saved values
        kept = source_config.save_platform_config(
            conn,
            settings,
            {
                "chatCompactEnabled": None,
                "chatCompactKeepTurns": None,
                "chatCompactSoftChars": None,
                "chatCompactSwitchChars": None,
                "chatCompactHardChars": None,
                "xMaxPerQuery": None,
            },
        )
        assert kept["chatCompactEnabled"] is False
        assert kept["chatCompactKeepTurns"] == 10
        assert kept["chatCompactSoftChars"] == 60000
        assert kept["chatCompactSwitchChars"] == 80000
        assert kept["chatCompactHardChars"] == 120000

        # Bool values rejected for integer fields (never silently coerced to 1/0)
        for bad_bool in (True, False):
            with pytest.raises(ValueError):
                source_config.save_platform_config(conn, settings, {"chatCompactKeepTurns": bad_bool})
            with pytest.raises(ValueError):
                source_config.save_platform_config(conn, settings, {"xMaxPerQuery": bad_bool})

        # Historical corrupt bool stored in meta falls back safely on read
        corrupt = {"chatCompactKeepTurns": True, "chatCompactSoftChars": False}
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('platform_config', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (json.dumps(corrupt),),
        )
        conn.commit()
        read_back = source_config.chat_compact_config(conn)
        assert read_back["chatCompactKeepTurns"] == 4
        assert read_back["chatCompactSoftChars"] == 18000

        # Pre-clamp cross-field check: 70000 > 65000 MUST fail even though 70000 would clamp to 60000 <= 65000
        with pytest.raises(ValueError) as exc_info:
            source_config.save_platform_config(
                conn,
                settings,
                {
                    "chatCompactSoftChars": 70000,
                    "chatCompactSwitchChars": 65000,
                    "chatCompactHardChars": 80000,
                },
            )
        assert str(exc_info.value) == source_config.CHAT_COMPACT_ORDER_ERROR
        assert source_config.chat_compact_config(conn)["chatCompactSoftChars"] == 18000

        # Partial update violating order against stored defaults (switch=32000) MUST fail without writing DB
        with pytest.raises(ValueError) as exc_info2:
            source_config.save_platform_config(conn, settings, {"chatCompactSoftChars": 40000})
        assert str(exc_info2.value) == source_config.CHAT_COMPACT_ORDER_ERROR
        assert source_config.chat_compact_config(conn)["chatCompactSoftChars"] == 18000
    finally:
        conn.close()


def test_platform_config_api_validation_and_null_safety(tmp_path, monkeypatch):
    db_path = tmp_path / "api_cfg.db"
    monkeypatch.setenv("APP_DB", str(db_path))
    monkeypatch.setattr(api, "throttle", Throttle())
    conn = db.connect(db_path)
    create_user(conn, "admin", "admin-password", admin=True)
    conn.close()

    client = TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"}).status_code == 200

    # GET includes all 7 chatCompact* keys with defaults
    got = client.get("/api/admin/platform-config")
    assert got.status_code == 200
    data = got.json()
    assert data["chatCompactEnabled"] is True
    assert data["chatCompactKeepTurns"] == 4
    assert data["chatCompactSoftChars"] == 18000
    assert data["chatCompactSwitchChars"] == 32000
    assert data["chatCompactHardChars"] == 50000
    assert data["chatCompactLargeDocChars"] == 10000
    assert data["chatCompactSummaryMaxChars"] == 1500

    # Valid save + partial update with explicit JSON null preserves saved values
    r1 = client.put(
        "/api/admin/platform-config",
        json={
            "chatCompactEnabled": False,
            "chatCompactKeepTurns": 6,
            "chatCompactSoftChars": 15000,
            "chatCompactSwitchChars": 30000,
            "chatCompactHardChars": 45000,
        },
    )
    assert r1.status_code == 200
    r2 = client.put(
        "/api/admin/platform-config",
        json={"chatCompactEnabled": None, "chatCompactSoftChars": None, "chatCompactKeepTurns": 5},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["chatCompactEnabled"] is False
    assert d2["chatCompactSoftChars"] == 15000
    assert d2["chatCompactKeepTurns"] == 5

    # JSON bool for integer field is rejected (never coerced to 1/0) and does not overwrite DB
    r_bool = client.put("/api/admin/platform-config", json={"chatCompactKeepTurns": True})
    assert r_bool.status_code in (400, 422)
    assert client.get("/api/admin/platform-config").json()["chatCompactKeepTurns"] == 5

    # Cross-field order violation returns HTTP 400 with exact CHAT_COMPACT_ORDER_ERROR detail and keeps DB unchanged
    r_order = client.put(
        "/api/admin/platform-config",
        json={
            "chatCompactSoftChars": 70000,
            "chatCompactSwitchChars": 65000,
            "chatCompactHardChars": 80000,
        },
    )
    assert r_order.status_code == 400
    assert r_order.json()["detail"] == source_config.CHAT_COMPACT_ORDER_ERROR
    after = client.get("/api/admin/platform-config").json()
    assert (after["chatCompactSoftChars"], after["chatCompactSwitchChars"], after["chatCompactHardChars"]) == (15000, 30000, 45000)


def test_admin_purposes_classify_chat_compact_memory_and_translate(tmp_path):
    conn = db.connect(tmp_path / "admin.db")
    try:
        boss = create_user(conn, "boss", "admin-password-1", admin=True)
        now = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
        when = "2026-12-18T08:00:00+00:00"
        for purpose, cny in (("chat-compact", 0.2), ("memory-extract", 0.1), ("jd-translate", 0.05)):
            conn.execute(
                """INSERT INTO llm_calls (purpose, model, ok, cost_cny, latency_ms, created_at, user_id)
                   VALUES (?, 'glm-5.3-flash', 1, ?, 10, ?, ?)""",
                (purpose, cny, when, boss),
            )
        conn.commit()
        assert admin.PURPOSES["chat-compact"] == "对话压缩"
        assert "memory-extract" in admin.PURPOSES
        assert "jd-translate" in admin.PURPOSES
        out = admin.overview(conn, boss, now=now)
        labels = {row["label"]: row["cny"] for row in out["spendByPurpose"]}
        assert "其他" not in labels
        assert labels["对话压缩"] == 0.2
        assert labels[admin.PURPOSES["memory-extract"]] == 0.1
        assert labels[admin.PURPOSES["jd-translate"]] == 0.05
    finally:
        conn.close()
