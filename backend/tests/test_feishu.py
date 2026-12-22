import json

import httpx
import pytest

from app.feishu import FeishuBase, FeishuError, app_token_from_url, cell_text, cell_url


def test_app_token_from_url():
    url = "https://example.feishu.cn/base/BascnExampleAppToken000000?table=tblAbc&view=vewX"
    assert app_token_from_url(url) == "BascnExampleAppToken000000"
    assert app_token_from_url("https://example.com") is None


def test_cell_text_and_url_flatten_bitable_values():
    assert cell_text([{"type": "text", "text": "月之暗面 "}, {"type": "text", "text": "Moonshot"}]) == "月之暗面 Moonshot"
    assert cell_text({"link": "https://x.com", "text": "招聘页"}) == "招聘页"
    assert cell_text(["模型公司", "大厂研究院"]) == "模型公司、大厂研究院"
    assert cell_text(None) == "" and cell_text(42) == "42"
    assert cell_url({"link": "https://jobs.ashbyhq.com/openai", "text": "OpenAI"}) == "https://jobs.ashbyhq.com/openai"
    assert cell_url([{"type": "text", "text": "见 https://job-boards.greenhouse.io/anthropic 这里"}]) == "https://job-boards.greenhouse.io/anthropic"
    assert cell_url("没有链接") == ""


def test_records_are_paged_and_sent_with_the_personal_token():
    pages = [
        {"code": 0, "data": {"items": [{"record_id": "r1", "fields": {"公司": "A"}}], "has_more": True, "page_token": "p2"}},
        {"code": 0, "data": {"items": [{"record_id": "r2", "fields": {"公司": "B"}}], "has_more": False}},
    ]
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=pages[len(seen) - 1])

    base = FeishuBase(httpx.Client(transport=httpx.MockTransport(handler)), "AppTok", "pt-secret")
    records = base.records("tbl1")
    assert [r["record_id"] for r in records] == ["r1", "r2"]
    assert seen[0].headers["authorization"] == "Bearer pt-secret"
    assert seen[0].url.host == "base-api.feishu.cn"
    assert seen[0].url.path == "/open-apis/bitable/v1/apps/AppTok/tables/tbl1/records"
    assert seen[1].url.params["page_token"] == "p2"


def test_api_errors_are_raised_with_feishu_code():
    base = FeishuBase(httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"code": 91403, "msg": "Forbidden"}))), "AppTok", "pt-x")
    with pytest.raises(FeishuError, match="91403"):
        base.tables()


def test_create_records_batches_by_500():
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(len(body["records"]))
        return httpx.Response(200, json={"code": 0, "data": {"records": [{"record_id": "x"}] * len(body["records"])}})

    base = FeishuBase(httpx.Client(transport=httpx.MockTransport(handler)), "AppTok", "pt-x")
    created = base.create_records("tbl1", [{"岗位": str(i)} for i in range(1200)])
    assert calls == [500, 500, 200] and len(created) == 1200
