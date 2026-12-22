import json

import httpx
import pytest

from app import db
from app.config import Settings
from app.llm import GLMClient, LLMError, LLMFormatError, cost_cny

USAGE = {"prompt_tokens": 1000, "prompt_tokens_details": {"cached_tokens": 400},
         "completion_tokens": 200, "completion_tokens_details": {"reasoning_tokens": 50}}


def make_settings(tmp_path, key="test-key"):
    return Settings(db_path=tmp_path / "t.db", glm_api_key=key, glm_base_url="https://glm.test/api/paas/v4",
                    score_model="glm-5.3-flash", analysis_model="glm-5.4", analysis_fallback_model="glm-5.3-flash",
                    http_timeout=5, llm_timeout=5, score_workers=1,
                    feishu_token=None, feishu_app=None, feishu_table=None)


def make_client(tmp_path, monkeypatch, handler):
    conn = db.connect(tmp_path / "t.db")
    monkeypatch.setattr(GLMClient, "_backoff", staticmethod(lambda attempt: None))
    client = GLMClient(make_settings(tmp_path), conn, http=httpx.Client(transport=httpx.MockTransport(handler)))
    return client, conn


def reply(content, finish="stop"):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": finish}], "usage": USAGE})


def test_cost_cny():
    # (600 uncached × 0.8 + 400 cached × 0.23 + 200 output × 2.8) / 1e6
    assert cost_cny("glm-5.3-flash", 1000, 400, 200) == 0.001132
    assert cost_cny("some-unknown-model", 1000, 0, 0) is None


def test_chat_json_sends_json_mode_and_logs_cost(tmp_path, monkeypatch):
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return reply('```json\n{"a": 1}\n```')

    client, conn = make_client(tmp_path, monkeypatch, handler)
    out = client.chat_json(purpose="score", model="glm-5.3-flash", messages=[{"role": "user", "content": "hi"}])
    assert out == {"a": 1}
    assert seen["auth"] == "Bearer test-key"
    assert seen["url"] == "https://glm.test/api/paas/v4/chat/completions"
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert seen["body"]["reasoning_effort"] == "low"
    row = conn.execute("SELECT * FROM llm_calls").fetchone()
    assert row["ok"] == 1 and row["purpose"] == "score"
    assert row["prompt_tokens"] == 1000 and row["cached_tokens"] == 400 and row["reasoning_tokens"] == 50
    assert row["cost_cny"] == pytest.approx(0.001132)


def test_retries_rate_limit_then_succeeds(tmp_path, monkeypatch):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": {"code": "1302", "message": "rate limited"}})
        return reply('{"ok": true}')

    client, conn = make_client(tmp_path, monkeypatch, handler)
    assert client.chat_json(purpose="score", model="glm-5.3-flash", messages=[]) == {"ok": True}
    oks = [r["ok"] for r in conn.execute("SELECT ok FROM llm_calls ORDER BY id")]
    assert oks == [0, 1]


def test_gives_up_after_repeated_rate_limits(tmp_path, monkeypatch):
    client, conn = make_client(tmp_path, monkeypatch, lambda request: httpx.Response(429, json={"error": {"code": "1113"}}))
    with pytest.raises(LLMError, match="重试 3 次"):
        client.chat_json(purpose="score", model="glm-5.3-flash", messages=[])
    assert conn.execute("SELECT COUNT(*) AS n FROM llm_calls").fetchone()["n"] == 3


def test_client_errors_are_not_retried(tmp_path, monkeypatch):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(400, json={"error": {"code": "1211", "message": "model not found"}})

    client, _ = make_client(tmp_path, monkeypatch, handler)
    with pytest.raises(LLMError, match="1211"):
        client.chat_json(purpose="score", model="nope", messages=[])
    assert calls["n"] == 1


def test_bad_json_raises_format_error(tmp_path, monkeypatch):
    client, conn = make_client(tmp_path, monkeypatch, lambda request: reply("not json at all"))
    with pytest.raises(LLMFormatError):
        client.chat_json(purpose="score", model="glm-5.3-flash", messages=[])
    assert conn.execute("SELECT ok FROM llm_calls").fetchone()["ok"] == 1  # the call itself succeeded and was billed


def test_truncated_output_raises_format_error(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path, monkeypatch, lambda request: reply('{"a": ', finish="length"))
    with pytest.raises(LLMFormatError, match="截断"):
        client.chat_json(purpose="score", model="glm-5.3-flash", messages=[])


def test_missing_key_is_a_clear_error(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    with pytest.raises(LLMError, match="GLM key"):
        GLMClient(make_settings(tmp_path, key=None), conn)


def test_usage_is_logged_from_worker_threads(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    client, conn = make_client(tmp_path, monkeypatch, lambda request: reply('{"ok": true}'))
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda i: client.chat_json(purpose="score", model="glm-5.3-flash", messages=[]), range(8)))
    assert results == [{"ok": True}] * 8
    assert conn.execute("SELECT COUNT(*) AS n FROM llm_calls WHERE ok = 1").fetchone()["n"] == 8


def test_calls_are_counted_as_the_account_they_were_for(tmp_path, monkeypatch):
    from app.llm import for_user

    client, conn = make_client(tmp_path, monkeypatch, lambda request: reply('{"a": 1}'))
    client.chat_json(purpose="extract", model="glm-5.3-flash", messages=[])  # the board's own work
    for_user(client, 7).chat_json(purpose="score", model="glm-5.3-flash", messages=[])
    rows = [(r["purpose"], r["user_id"]) for r in conn.execute("SELECT purpose, user_id FROM llm_calls ORDER BY id")]
    assert rows == [("extract", None), ("score", 7)]
