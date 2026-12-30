"""Batch 5 regression tests: admin modal compaction controls, bounds alignment, i18n EXACT parity, and API errors."""
from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import api, db, source_config
from app.auth import Throttle, create_user

ROOT = Path(__file__).resolve().parents[2]
APP_JS = ROOT / "prototype_web_demo" / "app.js"
I18N_JS = ROOT / "prototype_web_demo" / "i18n.js"


def _extract_exact_dict_entries(src: str) -> list[tuple[str, str]]:
    m = re.search(r"const EXACT = \{(.*?)\n  \};", src, re.S)
    assert m is not None, "EXACT dict not found in i18n.js"
    entries: list[tuple[str, str]] = []
    for km in re.finditer(r'^\s*("(?:\\.|[^"\\])*")\s*:\s*("(?:\\.|[^"\\])*")', m.group(1), re.M):
        entries.append((json.loads(km.group(1)), json.loads(km.group(2))))
    return entries


def test_i18n_exact_has_no_duplicates_and_matches_backend_order_error():
    src = I18N_JS.read_text(encoding="utf-8")
    entries = _extract_exact_dict_entries(src)
    seen: set[str] = set()
    dups: list[str] = []
    exact: dict[str, str] = {}
    for k, v in entries:
        if k in seen:
            dups.append(k)
        seen.add(k)
        exact[k] = v
    assert dups == [], f"duplicate keys in i18n.js EXACT: {dups}"

    order_err = source_config.CHAT_COMPACT_ORDER_ERROR
    assert order_err in exact
    translated = exact[order_err]
    assert translated.strip() != ""
    assert re.search(r"[\u4e00-\u9fff]", translated) is None

    required_keys = [
        "Ask Me 对话压缩",
        "仅对普通对话生效（访谈不受影响）；后台预压后在下一轮静默切换，点击下方「保存平台配置」后即时生效。",
        "启用 Ask Me 对话压缩",
        "关闭后不再触发预压与静默轮换；点击下方「保存平台配置」后即时生效",
        "保留最近原文轮数",
        "后台预压字符数",
        "静默切换字符数",
        "强制补压字符数",
        "大文档摘录阈值（字）",
        "摘要长度软上限（字）",
    ]
    for key in required_keys:
        assert key in exact, f"missing i18n key: {key}"
        assert exact[key].strip() != ""
        assert re.search(r"[\u4e00-\u9fff]", exact[key]) is None


def test_app_js_admin_modal_controls_bounds_and_toggle_isolation():
    src = APP_JS.read_text(encoding="utf-8")

    # Independent state flag and direct toggle action (never reusing memoryConfirm)
    assert "chatCompactEnabled: true" in src
    m_case = re.search(r'case "plat-compact-toggle":(.*?)break;', src, re.S)
    assert m_case is not None
    assert "memoryConfirm" not in m_case.group(1)
    assert "chatCompactEnabled" in m_case.group(1)
    assert 'data-action="plat-compact-toggle"' in src

    # seedPlatformDrafts populates all 7 keys
    m_seed = re.search(r"function seedPlatformDrafts\(cfg\) \{(.*?)\n  \}", src, re.S)
    assert m_seed is not None
    seed_body = m_seed.group(1)
    for id_key in (
        "plat-compact-keep-turns",
        "plat-compact-soft-chars",
        "plat-compact-switch-chars",
        "plat-compact-hard-chars",
        "plat-compact-large-doc-chars",
        "plat-compact-summary-chars",
        "chatCompactEnabled",
    ):
        assert id_key in seed_body

    # Blank fallbacks aligned to source_config.DEFAULT_PLATFORM
    assert 'num("plat-x-max", 100)' in src
    assert 'num("plat-x-interval", 6)' in src

    # Compaction inputs strictly match v3 Table 8 min/max
    expected_inputs = {
        "plat-compact-keep-turns": (2, 10),
        "plat-compact-soft-chars": (6000, 60000),
        "plat-compact-switch-chars": (10000, 90000),
        "plat-compact-hard-chars": (15000, 120000),
        "plat-compact-large-doc-chars": (4000, 30000),
        "plat-compact-summary-chars": (500, 4000),
        # Soft-memory bounds aligned to source_config.py
        "plat-mem-lines": (50, 200),
        "plat-mem-bytes": (4096, 25600),
        "plat-mem-idle": (60, 3600),
    }
    for el_id, (lo, hi) in expected_inputs.items():
        pat = rf'id="{re.escape(el_id)}"[^>]*min="{lo}"[^>]*max="{hi}"'
        assert re.search(pat, src) is not None, f"bounds mismatch for {el_id}: expected {lo}-{hi}"


def test_admin_platform_config_api_roundtrip_and_order_error(tmp_path, monkeypatch):
    db_path = tmp_path / "b5.db"
    monkeypatch.setenv("APP_DB", str(db_path))
    monkeypatch.setattr(api, "throttle", Throttle())
    conn = db.connect(db_path)
    create_user(conn, "admin", "admin-password", admin=True)
    conn.close()

    client = TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"}).status_code == 200
    bad = client.put(
        "/api/admin/platform-config",
        json={"chatCompactSoftChars": 40000, "chatCompactSwitchChars": 32000, "chatCompactHardChars": 50000},
    )
    assert bad.status_code == 400
    assert bad.json()["detail"] == source_config.CHAT_COMPACT_ORDER_ERROR

    good = client.put(
        "/api/admin/platform-config",
        json={
            "chatCompactEnabled": False,
            "chatCompactKeepTurns": 6,
            "chatCompactSoftChars": 16000,
            "chatCompactSwitchChars": 30000,
            "chatCompactHardChars": 48000,
            "chatCompactLargeDocChars": 9000,
            "chatCompactSummaryMaxChars": 1800,
        },
    )
    assert good.status_code == 200
    data = good.json()
    assert data["chatCompactEnabled"] is False
    assert data["chatCompactKeepTurns"] == 6
    assert data["chatCompactSoftChars"] == 16000
    assert data["chatCompactSwitchChars"] == 30000
    assert data["chatCompactHardChars"] == 48000
    assert data["chatCompactLargeDocChars"] == 9000
    assert data["chatCompactSummaryMaxChars"] == 1800
