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


def test_llm_error_structured_fields_and_format_error_defaults():
    plain = LLMError("boom")
    assert plain.status_code is None and plain.error_code is None and plain.retryable is False
    assert plain.is_content_refusal is False

    multi = LLMError("busy", "")
    assert multi.args == ("busy", "")
    assert multi.status_code is None and multi.error_code is None and multi.retryable is False
    assert multi.is_content_refusal is False

    refused_int = LLMError("HTTP 400: code=1301", status_code=400, error_code=1301, retryable=False)
    refused_str = LLMError("HTTP 400: code=1301", status_code=400, error_code="1301", retryable=False)
    assert refused_int.error_code == "1301" and refused_int.is_content_refusal is True
    assert refused_str.status_code == 400 and refused_str.is_content_refusal is True

    fmt = LLMFormatError("bad json", "{oops")
    assert fmt.status_code is None and fmt.error_code is None and fmt.retryable is False
    assert fmt.is_content_refusal is False


@pytest.mark.parametrize("raw_code", [1301, "1301"])
def test_content_refusal_400_scrubs_error_and_does_not_retry(tmp_path, monkeypatch, raw_code):
    calls = {"n": 0}
    secret = "敏感原文与长提示信息SECRET_TEXT"

    def handler(request):
        calls["n"] += 1
        return httpx.Response(400, json={"error": {"code": raw_code, "message": secret}})

    client, conn = make_client(tmp_path, monkeypatch, handler)
    with pytest.raises(LLMError) as exc_info:
        client.chat_json(purpose="memory-extract", model="glm-5.3-flash", messages=[])
    exc = exc_info.value
    assert calls["n"] == 1
    assert str(exc) == "HTTP 400: code=1301"
    assert secret not in str(exc)
    assert exc.status_code == 400 and exc.error_code == "1301"
    assert exc.retryable is False and exc.is_content_refusal is True
    row = conn.execute("SELECT ok, error FROM llm_calls").fetchone()
    assert row["ok"] == 0 and row["error"] == "HTTP 400: code=1301"
    assert secret not in row["error"]


@pytest.mark.parametrize("status,body,expected_code", [
    (429, {"error": {"code": "1302", "message": "sensitive rate body"}}, "1302"),
    (503, {"error": "raw upstream text should be scrubbed"}, None),
])
def test_retryable_http_errors_scrub_and_skip_last_sleep(tmp_path, monkeypatch, status, body, expected_code):
    import app.llm as llm_mod

    sleeps: list[float] = []
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(status, json=body)

    conn = db.connect(tmp_path / "t.db")
    monkeypatch.setattr(llm_mod.time, "sleep", sleeps.append)
    client = GLMClient(make_settings(tmp_path), conn, http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(LLMError) as exc_info:
        client.chat_json(purpose="score", model="glm-5.3-flash", messages=[], attempts=3)
    exc = exc_info.value
    assert calls["n"] == 3
    assert sleeps == [2, 4]
    assert exc.retryable is True and exc.status_code == status and exc.error_code == expected_code
    expected_msg = f"HTTP {status}: code={expected_code}" if expected_code else f"HTTP {status}: api_error"
    assert expected_msg in str(exc)
    assert "sensitive" not in str(exc) and "raw upstream" not in str(exc)
    errs = [r["error"] for r in conn.execute("SELECT error FROM llm_calls ORDER BY id")]
    assert errs == [expected_msg] * 3


def test_timeout_error_is_retryable_scrubbed_and_skips_last_sleep(tmp_path, monkeypatch):
    import app.llm as llm_mod

    sleeps: list[float] = []
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        raise httpx.ReadTimeout("timed out with internal url secret", request=request)

    conn = db.connect(tmp_path / "t.db")
    monkeypatch.setattr(llm_mod.time, "sleep", sleeps.append)
    client = GLMClient(make_settings(tmp_path), conn, http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(LLMError) as exc_info:
        client.chat_json(purpose="discover-model", model="glm-5.3-flash", messages=[], attempts=3)
    exc = exc_info.value
    assert calls["n"] == 3
    assert sleeps == [2, 4]
    assert exc.retryable is True and exc.status_code is None and exc.error_code is None
    assert isinstance(exc.__cause__, httpx.ReadTimeout)
    assert str(exc) == "重试 3 次仍失败：timeout: ReadTimeout"
    assert "internal url secret" not in str(exc)
    errs = [r["error"] for r in conn.execute("SELECT error FROM llm_calls ORDER BY id")]
    assert errs == ["timeout: ReadTimeout"] * 3


def test_non_json_http_error_and_string_error_are_scrubbed(tmp_path, monkeypatch):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(400, text="<html>secret backend stacktrace</html>")
        return httpx.Response(400, json={"error": "secret message without code"})

    client, conn = make_client(tmp_path, monkeypatch, handler)
    with pytest.raises(LLMError) as e1:
        client.chat_json(purpose="score", model="glm-5.3-flash", messages=[])
    assert str(e1.value) == "HTTP 400: not JSON" and e1.value.status_code == 400 and e1.value.retryable is False
    with pytest.raises(LLMError) as e2:
        client.chat_json(purpose="score", model="glm-5.3-flash", messages=[])
    assert str(e2.value) == "HTTP 400: api_error" and e2.value.status_code == 400 and e2.value.error_code is None
    errs = [r["error"] for r in conn.execute("SELECT error FROM llm_calls ORDER BY id")]
    assert errs == ["HTTP 400: not JSON", "HTTP 400: api_error"]


@pytest.mark.parametrize("bad_code", [
    True,
    False,
    {"pii": "secret@example.com"},
    ["1301"],
    "A" * 33,
    "1301 bad",
    "1301\nsecret",
    "",
    "   ",
])
def test_error_code_allowlist_rejects_invalid_values(tmp_path, monkeypatch, bad_code):
    direct = LLMError("x", error_code=bad_code)
    assert direct.error_code is None and direct.is_content_refusal is False

    client, conn = make_client(
        tmp_path,
        monkeypatch,
        lambda request: httpx.Response(400, json={"error": {"code": bad_code, "message": "raw secret"}}),
    )
    with pytest.raises(LLMError) as exc_info:
        client.chat_json(purpose="score", model="glm-5.3-flash", messages=[])
    exc = exc_info.value
    assert exc.error_code is None and exc.status_code == 400 and exc.retryable is False
    assert str(exc) == "HTTP 400: api_error"
    assert "secret" not in str(exc) and "pii" not in str(exc) and ("A" * 33) not in str(exc)
    row = conn.execute("SELECT ok, error FROM llm_calls").fetchone()
    assert row["ok"] == 0 and row["error"] == "HTTP 400: api_error"


@pytest.mark.parametrize("raw_body", ["[1, 2]", "null"])
def test_chat_json_http_200_non_dict_json_logs_and_raises_llm_error(tmp_path, monkeypatch, raw_body):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(200, text=raw_body, headers={"content-type": "application/json"})

    client, conn = make_client(tmp_path, monkeypatch, handler)
    with pytest.raises(LLMError) as exc_info:
        client.chat_json(purpose="score", model="glm-5.3-flash", messages=[])
    exc = exc_info.value
    assert calls["n"] == 1
    assert str(exc) == "HTTP 200: invalid JSON"
    assert exc.status_code == 200 and exc.error_code is None and exc.retryable is False
    row = conn.execute("SELECT ok, error FROM llm_calls").fetchone()
    assert row["ok"] == 0 and row["error"] == "HTTP 200: invalid JSON"


def test_ocr_image_error_handling_scrubbing_and_skip_last_sleep(tmp_path, monkeypatch):
    import app.llm as llm_mod

    # 1. 400/1301: scrubbed, no retry, is_content_refusal
    calls = {"n": 0}

    def refuse_handler(request):
        calls["n"] += 1
        return httpx.Response(400, json={"error": {"code": "1301", "message": "OCR_SECRET_BODY"}})

    conn = db.connect(tmp_path / "t.db")
    client = GLMClient(make_settings(tmp_path), conn, http=httpx.Client(transport=httpx.MockTransport(refuse_handler)))
    with pytest.raises(LLMError) as e_ref:
        client.ocr_image(purpose="ocr", image=b"img", mime="image/jpeg")
    assert calls["n"] == 1 and str(e_ref.value) == "HTTP 400: code=1301"
    assert e_ref.value.status_code == 400 and e_ref.value.error_code == "1301"
    assert e_ref.value.retryable is False and e_ref.value.is_content_refusal is True
    assert "OCR_SECRET_BODY" not in str(e_ref.value)
    assert conn.execute("SELECT error FROM llm_calls ORDER BY id DESC LIMIT 1").fetchone()["error"] == "HTTP 400: code=1301"

    # 2. 429 and 500: retries attempts=3, retryable=True, sleeps [2, 4]
    for status, body, expected_msg, expected_code in (
        (429, {"error": {"code": "1302", "message": "rate secret"}}, "HTTP 429: code=1302", "1302"),
        (500, {"error": "server secret"}, "HTTP 500: api_error", None),
    ):
        sleeps: list[float] = []
        hits = {"n": 0}

        def http_err_handler(request, _status=status, _body=body):
            hits["n"] += 1
            return httpx.Response(_status, json=_body)

        c2 = GLMClient(make_settings(tmp_path), conn, http=httpx.Client(transport=httpx.MockTransport(http_err_handler)))
        monkeypatch.setattr(llm_mod.time, "sleep", sleeps.append)
        with pytest.raises(LLMError) as e_http:
            c2.ocr_image(purpose="ocr", image=b"img", mime="image/jpeg", attempts=3)
        assert hits["n"] == 3 and sleeps == [2, 4]
        assert e_http.value.retryable is True and e_http.value.status_code == status and e_http.value.error_code == expected_code
        assert expected_msg in str(e_http.value) and "secret" not in str(e_http.value)

    # 3. ReadTimeout and ConnectError: scrubbed, retryable=True, __cause__ preserved, sleeps [2, 4]
    for exc_cls, expected_kind in ((httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "network")):
        sleeps = []
        hits = {"n": 0}

        def net_handler(request, _cls=exc_cls):
            hits["n"] += 1
            raise _cls("secret endpoint info", request=request)

        c3 = GLMClient(make_settings(tmp_path), conn, http=httpx.Client(transport=httpx.MockTransport(net_handler)))
        monkeypatch.setattr(llm_mod.time, "sleep", sleeps.append)
        with pytest.raises(LLMError) as e_net:
            c3.ocr_image(purpose="ocr", image=b"img", mime="image/jpeg", attempts=3)
        assert hits["n"] == 3 and sleeps == [2, 4]
        assert e_net.value.retryable is True and e_net.value.status_code is None and e_net.value.error_code is None
        assert isinstance(e_net.value.__cause__, exc_cls)
        assert str(e_net.value) == f"重试 3 次仍失败：{expected_kind}: {exc_cls.__name__}"
        assert "secret endpoint info" not in str(e_net.value)

    # 4. Non-JSON responses (200 and 400)
    for status in (200, 400):
        c4 = GLMClient(
            make_settings(tmp_path),
            conn,
            http=httpx.Client(transport=httpx.MockTransport(lambda r, _s=status: httpx.Response(_s, text="<html>secret</html>"))),
        )
        with pytest.raises(LLMError) as e_nj:
            c4.ocr_image(purpose="ocr", image=b"img", mime="image/jpeg")
        assert str(e_nj.value) == f"HTTP {status}: not JSON"
        assert e_nj.value.status_code == status and e_nj.value.retryable is False

    # 5. HTTP 200 non-dict JSON ([1, 2] and null)
    for raw_body in ("[1, 2]", "null"):
        c5 = GLMClient(
            make_settings(tmp_path),
            conn,
            http=httpx.Client(
                transport=httpx.MockTransport(
                    lambda r, _b=raw_body: httpx.Response(200, text=_b, headers={"content-type": "application/json"})
                )
            ),
        )
        with pytest.raises(LLMError) as e_nd:
            c5.ocr_image(purpose="ocr", image=b"img", mime="image/jpeg")
        assert str(e_nd.value) == "HTTP 200: invalid JSON"
        assert e_nd.value.status_code == 200 and e_nd.value.retryable is False
        last = conn.execute("SELECT ok, error FROM llm_calls ORDER BY id DESC LIMIT 1").fetchone()
        assert last["ok"] == 0 and last["error"] == "HTTP 200: invalid JSON"
