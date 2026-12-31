import json
from datetime import date

import httpx

from app import db
from app.discovery import Discovery, name_key, slug_candidates, todays_regions
from app.prefs import default_settings

RESULTS = {"search_result": [
    {"title": "Sakana AI is hiring post-training researchers in Tokyo", "link": "https://news.example/1", "content": "…", "publish_date": "2026-12-10"},
]}
ASHBY_SAKANA = {"jobs": [
    {"id": "a1", "title": "Research Engineer, Post-training", "location": "Tokyo, Japan", "isListed": True, "jobUrl": "https://jobs.ashbyhq.com/sakana/a1", "descriptionPlain": "RL"},
    {"id": "a2", "title": "Office Manager", "location": "Tokyo, Japan", "isListed": True, "jobUrl": "https://jobs.ashbyhq.com/sakana/a2", "descriptionPlain": "ops"},
    {"id": "a3", "title": "Research Scientist", "location": "San Francisco", "isListed": True, "jobUrl": "https://jobs.ashbyhq.com/sakana/a3", "descriptionPlain": "x"},
]}


class FakeLLM:
    def __init__(self):
        self.purposes = []

    def chat_json(self, *, purpose, model, messages, **kw):
        self.purposes.append(purpose)
        if purpose == "discover-search":
            return {"companies": [
                {"name": "Sakana AI", "regions": ["日本"], "company_type": "模型公司", "why": "东京的前沿模型实验室",
                 "evidence_url": "https://news.example/1", "careers_url": "https://jobs.ashbyhq.com/sakana"},
                {"name": "OpenAI", "regions": ["日本"], "evidence_url": "https://news.example/1"},  # already in your list
                {"name": "Ghost Co", "regions": ["日本"], "evidence_url": "https://made-up.example"},  # page we never saw
            ]}
        return {"companies": [{"name": "Tokyo Imaginary Labs", "regions": ["日本"], "careers_url": ""}]}


def handler(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if url.startswith("https://open.bigmodel.cn/api/paas/v4/web_search"):
        return httpx.Response(200, json=RESULTS)
    if url.startswith("https://api.ashbyhq.com/posting-api/job-board/sakana"):
        return httpx.Response(200, json=ASHBY_SAKANA)
    return httpx.Response(404, json={})


def test_helpers():
    assert name_key("Sakana AI, Inc.") == "sakanaai"
    assert name_key("株式会社 JAPAN AI") == name_key("JAPAN AI株式会社")
    assert slug_candidates("Sakana AI")[:2] == ["sakanaai", "sakana-ai"] and "sakana" in slug_candidates("Sakana AI")
    regions = ["北京", "香港", "新加坡", "日本", "韩国", "马来西亚", "澳大利亚", "新西兰"]
    days = [todays_regions(regions, date(2026, 12, d)) for d in range(1, 4)]
    assert all(len(d) == 3 for d in days) and len({r for d in days for r in d}) == 8  # all regions within 3 days


def test_a_guessed_board_must_carry_the_companys_name():
    """The guess for a company called Japan AI was the board "japan": another company's Japanese office."""
    own = {"/v1/boards/japan": "Acme - Japan", "/v1/boards/binance": "Binance"}

    def handle(request):
        host, path = request.url.host, request.url.path
        if host == "boards-api.greenhouse.io":
            if path.endswith("/jobs"):
                return httpx.Response(200, json={"jobs": [{"id": 1}] if path[:-5] in own else []})
            return httpx.Response(200, json={"name": own.get(path, "")})
        if host == "api.ashbyhq.com" and path.endswith("/liquid-ai"):
            return httpx.Response(200, json={"jobs": [{"id": 1}]})
        if host == "jobs.ashbyhq.com" and path == "/liquid-ai":
            return httpx.Response(200, text="<html><head><title>Liquid AI Jobs</title></head></html>")
        return httpx.Response(404, json={})

    d = Discovery(None, httpx.Client(transport=httpx.MockTransport(handle)), None, None, "", "")
    assert d.guess_board("Japan AI") == ("greenhouse", "japan")  # good enough where the model then reads what is open there
    assert d.resolve_board("Japan AI", None) is None
    assert d.resolve_board("Binance", None) == ("greenhouse", "binance")
    assert d.resolve_board("Liquid AI", None) == ("ashby", "liquid-ai")
    assert slug_candidates("某某（AI Lab）") == []  # nothing there names the company


def test_whose_board_it_is_is_told_from_what_is_open_there(tmp_path):
    from app.llm import LLMError

    class Says:
        def __init__(self, *answers):
            self.answers, self.asked = list(answers), []

        def chat_json(self, *, messages, **kw):
            self.asked.append(messages[-1]["content"])
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=ASHBY_SAKANA)))
    ask = lambda llm, board=("ashby", "sakana"): Discovery(db.connect(tmp_path / "w.db"), http, llm, None, "a", "b").is_theirs(  # noqa: E731
        "Sakana AI", board, "https://sakana.ai/careers")
    llm = Says({"theirs": True})
    assert ask(llm) and "「Sakana AI」" in llm.asked[0] and "标识：sakana" in llm.asked[0]
    assert "- Research Engineer, Post-training（Tokyo, Japan）" in llm.asked[0]
    assert not ask(Says({"theirs": False})) and not ask(Says({}, {"theirs": "yes"}))
    assert ask(Says(LLMError("busy"), {"theirs": True})) and not ask(Says(LLMError("busy"), LLMError("busy")))  # in doubt, no
    assert ask(Says(), board=("tencent", None))  # one company's own system: nothing to ask


def test_discovery_keeps_only_checked_companies(tmp_path):
    conn = db.connect(tmp_path / "d.db")
    conn.execute("INSERT INTO companies (name, origin, ats, active, created_at) VALUES ('OpenAI', 'list', 'ashby', 1, 'x')")
    conn.commit()
    llm = FakeLLM()
    http = httpx.Client(transport=httpx.MockTransport(handler))
    summary = Discovery(conn, http, llm, "key", "glm-5.4", "glm-5.3-flash").run(default_settings(), today=date(2026, 12, 18))
    assert summary["saved"] == ["Sakana AI"]
    row = conn.execute("SELECT * FROM company_suggestions").fetchone()
    assert row["verified"] == 1 and row["ats"] == "ashby" and row["ats_slug"] == "sakana"
    assert json.loads(row["regions"]) == ["日本"]
    assert [e["title"] for e in json.loads(row["evidence"])] == ["Research Engineer, Post-training"]
    # Each region gets a search in Chinese, and outside mainland China one in English too (北京 and two others
    # today), logged with their cost.
    assert summary["regions"][0] == "北京" and len(summary["regions"]) == 3
    searches = conn.execute("SELECT COUNT(*) AS n, SUM(cost_cny) AS c FROM llm_calls WHERE purpose = 'web_search'").fetchone()
    assert searches["n"] == 5 and round(searches["c"], 2) == 0.15
    # Running again doesn't suggest the same company twice.
    assert Discovery(conn, http, FakeLLM(), "key", "glm-5.4", "glm-5.3-flash").run(default_settings(), today=date(2026, 12, 18))["saved"] == []


def test_discovery_skips_boards_with_nothing_relevant(tmp_path):
    conn = db.connect(tmp_path / "d.db")

    def only_office_jobs(request):
        if "ashbyhq" in str(request.url):
            return httpx.Response(200, json={"jobs": [ASHBY_SAKANA["jobs"][1]]})
        return handler(request)

    http = httpx.Client(transport=httpx.MockTransport(only_office_jobs))
    summary = Discovery(conn, http, FakeLLM(), "key", "glm-5.4", "glm-5.3-flash").run(default_settings(), today=date(2026, 12, 18))
    assert summary["saved"] == []


def test_discovery_is_for_one_account_and_its_own_field(tmp_path):
    """A chef in Singapore gets restaurants, searched for with their own words, kept apart from others' suggestions."""
    conn = db.connect(tmp_path / "d.db")
    asked = []

    class ChefLLM(FakeLLM):
        def chat_json(self, *, purpose, model, messages, **kw):
            asked.append(messages[-1]["content"])
            return {"companies": [{"name": "Marina Bay Sands", "regions": ["新加坡"], "company_type": "国际酒店集团",
                                   "why": "大型酒店，中餐厅多", "evidence_url": RESULTS["search_result"][0]["link"]}]}

    chef = default_settings()
    chef.update(directions={"中餐主厨": 3}, companyTypes={"国际酒店集团": 3}, cities={"新加坡": True})
    searched = []

    def track(request):
        if "web_search" in str(request.url):
            searched.append(json.loads(request.content)["search_query"])
        return handler(request)

    http = httpx.Client(transport=httpx.MockTransport(track))
    out = Discovery(conn, http, ChefLLM(), "key", "glm-5.4", "glm-5.3-flash").run(
        chef, today=date(2026, 12, 18), user_id=7, profile={"keywords": ["Chinese Chef", "中餐厨师"]})
    assert out["regions"] == ["新加坡"] and out["saved"] == ["Marina Bay Sands"]
    assert searched == ["新加坡 中餐主厨 招聘", "Singapore Chinese Chef hiring"]
    assert "中餐主厨" in asked[0] and "AI" not in asked[-1]
    row = conn.execute("SELECT user_id, company_type FROM company_suggestions").fetchone()
    assert (row["user_id"], row["company_type"]) == (7, "国际酒店集团")
    # Someone else may be suggested the same company; the chef isn't, twice.
    assert Discovery(conn, http, ChefLLM(), "key", "glm-5.4", "glm-5.3-flash").run(
        chef, today=date(2026, 12, 18), user_id=7, profile={"keywords": ["Chinese Chef"]})["saved"] == []
    assert Discovery(conn, http, ChefLLM(), "key", "glm-5.4", "glm-5.3-flash").run(
        chef, today=date(2026, 12, 18), user_id=8, profile={"keywords": ["Chinese Chef"]})["saved"] == ["Marina Bay Sands"]
    # Nothing to go on yet: no searches at all.
    assert Discovery(conn, http, ChefLLM(), "key", "glm-5.4", "glm-5.3-flash").run(
        {**chef, "cities": {}}, user_id=9)["skipped"]


def test_claude_code_searches_for_companies_and_must_name_a_page_it_saw(tmp_path, monkeypatch):
    from app import websearch

    page = "https://jobs.ashbyhq.com/sakana"
    named = {"companies": [{"name": "Sakana AI", "regions": ["日本"], "why": "在招", "evidence_url": page},
                           {"name": "Nobody", "regions": ["日本"], "why": "编的", "evidence_url": "https://made.up/1"}]}
    asked = []

    def bridge(prompt):
        asked.append(prompt)
        return {"type": "done", "text": json.dumps(named, ensure_ascii=False), "seen": [{"title": "Sakana AI Jobs", "url": page}], "read": ""}
    monkeypatch.setattr(websearch, "_bridge", bridge)
    conn = db.connect(tmp_path / "d.db")
    finder = Discovery(conn, httpx.Client(transport=httpx.MockTransport(handler)), FakeLLM(), "key", "glm-5.4", "glm-5.3-flash")
    found = finder._searched(["日本"], "后训练", ["RLHF"], ["后训练"], ["OpenAI"], ["模型公司"], None, [])
    assert [(c["name"], c["pages"], c["source"]) for c in found] == [("Sakana AI", [{"title": "Sakana AI Jobs", "url": page}], "web_search")]
    assert len(asked) == 1 and "日本" in asked[0] and "OpenAI" in asked[0]
    assert finder.web_search("Sakana AI careers jobs") == [{"title": "Sakana AI Jobs", "url": page, "site": "", "snippet": "", "date": ""}]
    assert conn.execute("SELECT COALESCE(SUM(cost_cny), 0) FROM llm_calls").fetchone()[0] == 0


def test_discovery_ask_params_dedup_and_error_fallback_rules(tmp_path):
    from app.llm import LLMError, LLMFormatError

    class RecordingLLM:
        def __init__(self, *outcomes):
            self.outcomes = list(outcomes)
            self.calls = []

        def chat_json(self, **kw):
            self.calls.append(kw)
            item = self.outcomes.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    # 1. Deduplicates identical model/fallback_model and passes bounded parameters.
    llm = RecordingLLM(LLMError("timeout: ReadTimeout", retryable=True))
    d = Discovery(None, None, llm, None, "glm-5.3-flash", "glm-5.3-flash")
    assert d._ask("discover-model", "prompt") == []
    assert len(llm.calls) == 1
    assert llm.calls[0]["reasoning_effort"] == "low"
    assert llm.calls[0]["max_tokens"] == 4096
    assert llm.calls[0]["attempts"] == 2
    assert llm.calls[0]["timeout"] == 90.0

    # 2. Content refusal (1301) and non-retryable client 4xx abort immediately without fallback.
    for exc in (
        LLMError("HTTP 400: code=1301", status_code=400, error_code="1301", retryable=False),
        LLMError("HTTP 400: code=1210", status_code=400, error_code="1210", retryable=False),
        LLMError("HTTP 401: api_error", status_code=401, retryable=False),
        LLMError("HTTP 403: api_error", status_code=403, retryable=False),
        LLMError("HTTP 422: api_error", status_code=422, retryable=False),
    ):
        llm = RecordingLLM(exc, {"companies": [{"name": "Should Not Run"}]})
        d = Discovery(None, None, llm, None, "glm-5.4", "glm-5.3-flash")
        assert d._ask("discover-model", "prompt") == []
        assert len(llm.calls) == 1 and llm.calls[0]["model"] == "glm-5.4"

    # 3. Retryable timeout and LLMFormatError still fall back to the distinct secondary model.
    for exc in (
        LLMError("重试 2 次仍失败：timeout: ReadTimeout", retryable=True),
        LLMFormatError("输出被截断", "{"),
    ):
        llm = RecordingLLM(exc, {"companies": [{"name": "Fallback Co"}]})
        d = Discovery(None, None, llm, None, "glm-5.4", "glm-5.3-flash")
        assert [c["name"] for c in d._ask("discover-model", "prompt")] == ["Fallback Co"]
        assert [c["model"] for c in llm.calls] == ["glm-5.4", "glm-5.3-flash"]


def test_discovery_caps_listed_names_at_max_listed(tmp_path):
    from app import taste

    conn = db.connect(tmp_path / "cap.db")
    conn.executemany(
        "INSERT INTO companies (name, origin, ats, active, created_at) VALUES (?, 'list', 'unmapped', 1, 'x')",
        [(f"ListCo{i:03d}",) for i in range(taste.MAX_LISTED + 35)],
    )
    conn.commit()
    asked = []

    class CaptureLLM:
        def chat_json(self, *, purpose, model, messages, **kw):
            asked.append((purpose, messages[-1]["content"]))
            return {"companies": []}

    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"search_result": []})))
    Discovery(conn, http, CaptureLLM(), "key", "glm-5.4", "glm-5.3-flash").run(default_settings(), today=date(2026, 12, 18))
    prompt = next(text for p, text in asked if p == "discover-model")
    assert "ListCo000" not in prompt and "ListCo034" not in prompt
    assert "ListCo035" in prompt and f"ListCo{taste.MAX_LISTED + 34:03d}" in prompt


def test_daily_run_discover_closes_glm_client(tmp_path, monkeypatch):
    from app import daily
    from app.auth import create_user
    from app.config import load_settings
    from app.userprefs import save_resume

    db_path = tmp_path / "daily.db"
    monkeypatch.setenv("APP_DB", str(db_path))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    conn = db.connect(db_path)
    create_user(conn, "owner", "owner-password", admin=True)
    save_resume(conn, 1, "后训练")
    db.save_preferences(conn, default_settings(), "test")

    closed = []

    class TrackingClient:
        def __init__(self, settings, conn):
            self.user_id = None

        def close(self):
            closed.append(self.user_id)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            self.close()

    monkeypatch.setattr(daily, "GLMClient", TrackingClient)
    monkeypatch.setattr(daily, "Discovery", lambda *a, **k: type("D", (), {"run": lambda self, p, **kw: {"saved": []}})())
    try:
        daily.run_discover(conn, load_settings())
    finally:
        conn.close()
    assert closed == [1]
