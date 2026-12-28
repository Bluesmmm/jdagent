import json

import httpx
import pytest

from app import db
from app.config import load_settings
from app.llm import LLMFormatError
from app.prefs import default_settings
from app.x_source import classify, post_links, queries, run_x
from tests.test_scoring import FakeLLM

POSTS = [
    {"id": "1001", "author_id": "u1", "created_at": "2026-12-17T08:00:00.000Z",
     "text": "We're hiring a post-training research engineer in Singapore! Apply: https://t.co/a",
     "entities": {"urls": [{"expanded_url": "https://jobs.example.com/post-training-re"}]}},
    {"id": "1002", "author_id": "u2", "created_at": "2026-12-17T09:00:00.000Z",
     "text": "Top 50 AI jobs this week, link in bio", "entities": {}},
    {"id": "1003", "author_id": "u3", "created_at": "2026-12-17T10:00:00.000Z",
     "note_tweet": {"text": "我们组在招强化学习方向的同学，北京，欢迎私信内推。很长的帖子……"}, "text": "我们组在招…"},
]
USERS = [
    {"id": "u1", "name": "Alice", "username": "alice_ai", "description": "Post-training @ SeaAI"},
    {"id": "u2", "name": "AI Jobs Daily", "username": "aijobs", "description": "Job board"},
    {"id": "u3", "name": "王工", "username": "wang", "description": "月之暗面 RL"},
]
VERDICTS = {"posts": [
    {"i": 1, "job": True, "company": "Sea AI Lab", "title": "Post-Training Research Engineer", "city": "Singapore",
     "author": "team", "apply_url": "https://jobs.example.com/post-training-re"},
    {"i": 2, "job": False},
    {"i": 3, "job": True, "company": "月之暗面", "title": "强化学习研究员", "city": "北京", "author": "recruiter",
     "apply_url": "https://made-up.example.com/not-in-post"},
]}


def x_api(requests, external=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host != "api.x.com":
            if external is not None:
                return external(request)
            return httpx.Response(404, text="not found")
        requests.append(dict(request.url.params))
        assert request.headers["authorization"] == "Bearer test-x"
        label_en = "hiring" in request.url.params["query"]
        data = POSTS if label_en else []
        return httpx.Response(200, json={"data": data, "includes": {"users": USERS},
                                         "meta": {"newest_id": "1003" if label_en else "999", "result_count": len(data)}})
    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "x.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    monkeypatch.setenv("X_BEARER_TOKEN", "test-x")
    conn = db.connect(tmp_path / "x.db")
    from app.auth import create_user
    from app.userprefs import save_resume

    owner = create_user(conn, "owner", "owner-password", admin=True)  # X is searched for the accounts that are scored
    save_resume(conn, owner, "Post-training research engineer")
    yield conn, load_settings()
    conn.close()


def x_on():
    prefs = default_settings()
    prefs["sources"]["X 直招"] = True
    return prefs


def test_queries_follow_your_directions_and_skip_reposts():
    qs = queries(default_settings())
    assert len(qs) == 3 and all(q["label"].startswith("q:") for q in qs)
    # The third is for the places they want, with looser words: what is posted there is lost among everything else.
    assert "Singapore" in qs[2]["query"] and '"Hong Kong"' in qs[2]["query"] and "Tokyo" in qs[2]["query"]
    assert '"post-training"' in qs[0]["query"] and "-is:retweet -is:reply" in qs[0]["query"]
    assert "后训练" in qs[1]["query"] and "招聘" in qs[1]["query"]
    assert all(len(q["query"]) <= 512 for q in qs)
    # Anyone's own field: a chef's words, the same search labelled the same way for everyone.
    chef = {**default_settings(), "directions": {"中餐主厨": 3, "行政总厨": 2}}
    cq = queries(chef, ["Chinese Chef", "粤菜"])
    assert '"Chinese Chef"' in cq[0]["query"] and "中餐主厨" in cq[1]["query"] and "粤菜" in cq[1]["query"]
    assert queries(chef, ["Chinese Chef", "粤菜"]) == cq


def test_only_real_openings_from_inside_the_company_become_jobs(env):
    conn, settings = env
    requests = []
    llm = FakeLLM(VERDICTS)
    summary = run_x(conn, settings, x_on(), x_api(requests), llm)
    assert {k: summary[k] for k in ("fetched", "jobs", "new", "existing")} == {"fetched": 3, "jobs": 2, "new": 2, "existing": 0}
    rows = {r["external_id"]: r for r in conn.execute("SELECT * FROM jobs WHERE source = 'x'")}
    sea, kimi = rows["1001"], rows["1003"]
    assert sea["apply_url"] == "https://jobs.example.com/post-training-re" and sea["city"] == "新加坡"
    assert sea["direct_url"] == "https://x.com/alice_ai/status/1001" and sea["direct_kind"] == "团队直招"
    assert kimi["direct_kind"] == "招聘专员" and kimi["apply_url"] == "https://x.com/wang/status/1003"  # made-up link dropped
    assert "很长的帖子" in kimi["description"] and "月之暗面 RL" in kimi["description"]
    assert kimi["posted_at"] == "2026-12-17T10:00:00.000Z"

    # The next day only newer posts are fetched, and known posts aren't read again.
    requests.clear()
    summary = run_x(conn, settings, x_on(), x_api(requests), FakeLLM({"posts": []}))
    assert {r.get("since_id") for r in requests} == {"1003", "999"}
    assert summary["fetched"] == 3 and summary["jobs"] == 0


def test_a_post_is_put_where_someone_wants_to_work_and_kept_when_it_does_not_say(env):
    from app.pipeline import place_again, refresh_filters
    from app.userprefs import user_settings

    conn, settings = env
    db.save_preferences(conn, default_settings(), "test", 1)
    verdicts = {"posts": [{**VERDICTS["posts"][0], "city": "London/Seoul/Paris"}, {"i": 2, "job": False}, {**VERDICTS["posts"][2], "city": ""}]}
    run_x(conn, settings, x_on(), x_api([]), FakeLLM(verdicts))
    rows = {r["title"]: (r["city"], r["country"]) for r in conn.execute("SELECT * FROM jobs")}
    assert rows == {"Post-Training Research Engineer": ("首尔", "韩国"), "强化学习研究员": (None, None)}
    prefs = {**user_settings(conn, 1), "sources": {**x_on()["sources"]}}
    assert refresh_filters(conn, prefs, 1) == {"保留": 2}
    # One stored before that is put right too.
    conn.execute("UPDATE jobs SET city = '伦敦', country = '英国' WHERE city = '首尔'")
    assert place_again(conn) == 1 and conn.execute("SELECT COUNT(*) FROM jobs WHERE city = '首尔'").fetchone()[0] == 1


def test_nothing_runs_without_a_key_or_with_x_off(env, monkeypatch):
    conn, settings = env
    assert run_x(conn, settings, default_settings(), x_api([]), FakeLLM())["skipped"] == "X 直招没有打开"
    monkeypatch.delenv("X_BEARER_TOKEN")
    assert run_x(conn, load_settings(), x_on(), x_api([]), FakeLLM())["skipped"] == "没有配置 X 的密钥"


def test_x_errors_are_recorded_and_the_day_is_fetched_again(env):
    conn, settings = env
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(429, json={})))
    summary = run_x(conn, settings, x_on(), client, FakeLLM())
    assert "请求次数" in summary["error"]
    run = conn.execute("SELECT ok FROM runs WHERE kind = 'x'").fetchone()
    assert run["ok"] == 0 and conn.execute("SELECT COUNT(*) AS n FROM x_state").fetchone()["n"] == 0


def test_a_garbled_batch_is_skipped_not_guessed():
    llm = FakeLLM(LLMFormatError("bad", "{"))
    assert classify(llm, "m", POSTS, {u["id"]: u for u in USERS}) == []
    assert post_links({"entities": {"urls": [{"expanded_url": "https://x.com/a/status/1"}, {"expanded_url": "https://a.io/j"}]}}) == ["https://a.io/j"]


def test_x_jobs_show_as_direct_posts_on_the_board(tmp_path, monkeypatch):
    from tests.test_api import make_app
    from tests.test_scoring import model_output

    client, api = make_app(tmp_path, monkeypatch)
    conn = db.connect(tmp_path / "api.db")
    client.put("/api/preferences", json={"settings": {"sources": {"官网": True, "X 直招": True}}})
    monkeypatch.setenv("X_BEARER_TOKEN", "test-x")
    run_x(conn, load_settings(), x_on(), x_api([]), FakeLLM(VERDICTS))
    from app.pipeline import score_pending

    score_pending(conn, FakeLLM(model_output(), model_output()), x_on(), "m")
    conn.close()
    jobs = {j["title"]: j for j in client.get("/api/jobs").json()}
    sea = jobs["Post-Training Research Engineer"]
    assert sea["sourceType"] == "X 团队直招" and sea["directKind"] == "团队直招" and sea["directUrl"].endswith("/status/1001")
    x_row = next(s for s in client.get("/api/sources").json() if s["key"] == "x")
    assert x_row["kind"] == "auto" and x_row["enabled"] is True and x_row["lastRun"]["jobs"] == 2


def test_a_post_glm_refuses_is_left_out_and_the_rest_are_read():
    from app.llm import LLMError

    refused = LLMError("HTTP 400: {'code': '1301', 'message': '可能包含不安全或敏感内容'}")
    one = {"posts": [{"i": 1, "job": True, "company": "Sea AI Lab", "title": "RE", "city": "", "author": "team", "apply_url": ""}]}
    # 3 posts: the batch is refused, then [post 1] is fine, [posts 2, 3] refused, post 2 refused, post 3 fine.
    llm = FakeLLM(refused, one, refused, refused, {"posts": [{"i": 1, "job": True, "company": "月之暗面", "title": "RL", "city": "", "author": "team", "apply_url": ""}]})
    found = classify(llm, "m", POSTS, {u["id"]: u for u in USERS})
    assert [f["company"] for _, f in found] == ["Sea AI Lab", "月之暗面"]
    with pytest.raises(LLMError):
        classify(FakeLLM(LLMError("network down")), "m", POSTS, {})


def test_x_stop_marks_run_stopped_and_skips_cursor(tmp_path, monkeypatch):
    from app.agent import get_state, set_state
    from tests.test_api import make_app

    client, _ = make_app(tmp_path, monkeypatch)
    conn = db.connect(tmp_path / "api.db")
    monkeypatch.setenv("X_BEARER_TOKEN", "test-x")
    set_state(conn, "x", stop=1)
    summary = run_x(conn, load_settings(), x_on(), x_api([]), FakeLLM(VERDICTS))
    assert summary["stopped"] is True
    assert conn.execute("SELECT COUNT(*) AS n FROM x_state").fetchone()["n"] == 0
    set_state(conn, "x", stop=0)
    assert client.post("/api/x/stop").json() == {"ok": True}
    assert get_state(conn, "x")["stop"] == 1
    x_row = next(s for s in client.get("/api/sources").json() if s["key"] == "x")
    assert x_row["lastRun"]["status"] == "stopped"
    conn.close()


def _fake_public_dns(monkeypatch, ip="93.184.216.34"):
    import socket

    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))])


def test_x_enrich_jsonld_updates_jd_city_remote_and_triggers_rescore(env, monkeypatch):
    from app.pipeline import refresh_filters, to_score
    from app.userprefs import user_settings
    from app.x_enrich import MARKER, enrich_x_jobs

    conn, _ = env
    _fake_public_dns(monkeypatch)
    jd_body = (
        "We are building frontier post-training systems and RLHF pipelines in Tokyo. "
        "Responsibilities include designing scalable evaluation suites, collaborating with research scientists, "
        "and improving reasoning accuracy across multilingual benchmarks. Competitive compensation and flexible hours."
    )
    ld = json.dumps({
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": "Post-Training Engineer",
        "description": f"<p>{jd_body}</p>",
        "jobLocationType": "TELECOMMUTE",
        "jobLocation": {"@type": "Place", "address": {"addressLocality": "Tokyo", "addressCountry": "JP"}},
        "baseSalary": {"currency": "JPY", "value": {"minValue": 12000000, "maxValue": 18000000, "unitText": "YEAR"}},
    })
    html = f"<html><head><script type='application/ld+json'>{ld}</script></head><body>short</body></html>"
    conn.execute("INSERT INTO companies (id, name, short_name, created_at) VALUES (1, 'Acme', 'Acme', '2026-12-20T00:00:00Z')")
    conn.execute(
        """INSERT INTO jobs (dedupe_key, company_id, source, external_id, title, city, country, location_raw, remote,
                             apply_url, description, posted_at, first_seen_at, last_seen_at, content_hash)
           VALUES ('k1', 1, 'x', 'x1', 'Post-Training Engineer', NULL, NULL, '', 0,
                   'https://careers.acme.example/jobs/42', 'We are hiring! Apply via link.',
                   '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'oldhash')"""
    )
    conn.execute("INSERT INTO user_jobs (user_id, job_id, scored_hash, filter_reason) VALUES (1, 1, 'oldhash', '低于 80 分')")
    conn.commit()

    calls = []
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=html)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        out = enrich_x_jobs(conn, http)
        assert out["updated"] == 1 and out["city_filled"] == 1 and len(calls) == 1
        row = conn.execute("SELECT * FROM jobs WHERE id = 1").fetchone()
        assert MARKER in row["description"] and "RLHF pipelines" in row["description"]
        assert "We are hiring! Apply via link." in row["description"]
        assert row["city"] == "东京" and row["country"] == "日本" and row["remote"] == 1
        assert row["salary_raw"] == "JPY 12000000-18000000 YEAR"
        assert row["content_hash"] != "oldhash"

        prefs = {**user_settings(conn, 1), "sources": {**x_on()["sources"]}}
        refresh_filters(conn, prefs, 1)
        assert [r["id"] for r in to_score(conn, prefs, 1)] == [1]

        # Second call skips already-enriched job without fetching again
        out2 = enrich_x_jobs(conn, http)
        assert out2["checked"] == 0 and len(calls) == 1


def test_x_enrich_greenhouse_and_html_fallback_and_skips(env, monkeypatch):
    from app.x_enrich import extract_jd_from_url

    _fake_public_dns(monkeypatch)
    gh_desc = "<p>" + ("Design and ship distributed inference infrastructure for frontier models. " * 6) + "</p>"
    main_desc = "Lead applied AI evaluation workflows across Tokyo and Singapore offices. " * 6

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.url.host == "boards-api.greenhouse.io":
            return httpx.Response(200, json={"content": gh_desc, "location": {"name": "Tokyo, Japan"},
                                             "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/123"})
        if request.url.host == "plain.example":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  text=f"<html><body><nav>Home</nav><main><p>{main_desc}</p></main><footer>Copyright</footer></body></html>")
        if request.url.host == "cf.example":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  text="<html><title>Just a moment...</title><body>Verify you are human</body></html>")
        if request.url.host == "denied.example":
            return httpx.Response(403, text="Forbidden")
        if request.url.host == "short.example":
            return httpx.Response(200, headers={"content-type": "text/html"}, text="<html><body><p>Apply now</p></body></html>")
        if request.url.host == "redir.example":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/secret"})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        gh, reason = extract_jd_from_url(http, "https://job-boards.greenhouse.io/acme/jobs/123")
        assert reason == "" and gh is not None and gh.location_raw == "Tokyo, Japan" and "distributed inference" in gh.description

        plain, reason = extract_jd_from_url(http, "https://plain.example/roles/1")
        assert reason == "" and plain is not None and "applied AI evaluation" in plain.description and "Copyright" not in plain.description

        assert extract_jd_from_url(http, "https://x.com/alice/status/1") == (None, "not_external")
        assert extract_jd_from_url(http, "https://it.linkedin.com/jobs/view/123") == (None, "login_wall")
        assert extract_jd_from_url(http, "https://cf.example/job") == (None, "blocked")
        assert extract_jd_from_url(http, "https://denied.example/job") == (None, "http_403")
        assert extract_jd_from_url(http, "https://short.example/job") == (None, "short")
        with pytest.raises(Exception, match="内网|本地|保留"):
            extract_jd_from_url(http, "https://redir.example/job")


def test_run_x_enriches_external_apply_link(env, monkeypatch):
    from app.x_enrich import MARKER

    conn, settings = env
    _fake_public_dns(monkeypatch)
    jd_text = "Own post-training data pipelines, RL evaluations, and model alignment experiments with our Singapore team. " * 4

    def external(request: httpx.Request) -> httpx.Response:
        if request.url.host == "jobs.example.com":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  text=f"<html><body><article><p>{jd_text}</p></article></body></html>")
        return httpx.Response(404)

    summary = run_x(conn, settings, x_on(), x_api([], external=external), FakeLLM(VERDICTS))
    assert summary["enriched"] == 1
    row = conn.execute("SELECT description FROM jobs WHERE source = 'x' AND external_id = '1001'").fetchone()
    assert MARKER in row["description"] and "model alignment experiments" in row["description"]


def test_x_enrich_preserves_long_linked_jd_over_8000_chars(env, monkeypatch):
    from app.x_enrich import MARKER, enrich_x_jobs

    conn, _ = env
    _fake_public_dns(monkeypatch)
    long_tail = "LONG_JD_TAIL_9988"
    long_body = ("Build scalable distributed inference and evaluation infrastructure. " * 220) + long_tail
    assert len(long_body) > 14000
    ld = json.dumps({
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": "Systems Engineer",
        "description": f"<p>{long_body}</p>",
        "jobLocation": {"@type": "Place", "address": {"addressLocality": "Singapore", "addressCountry": "SG"}},
    })
    html = f"<html><head><script type='application/ld+json'>{ld}</script></head><body>short</body></html>"
    conn.execute("INSERT INTO companies (id, name, short_name, created_at) VALUES (1, 'Acme', 'Acme', '2026-12-20T00:00:00Z')")
    conn.execute(
        """INSERT INTO jobs (dedupe_key, company_id, source, external_id, title, city, country, location_raw, remote,
                             apply_url, description, posted_at, first_seen_at, last_seen_at, content_hash)
           VALUES ('k-long', 1, 'x', 'x-long', 'Systems Engineer', '新加坡', '新加坡', 'Singapore', 0,
                   'https://careers.acme.example/jobs/long', 'Hiring now!',
                   '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'oldhash')"""
    )
    conn.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=html)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        out = enrich_x_jobs(conn, http)
    assert out["updated"] == 1
    desc = conn.execute("SELECT description FROM jobs WHERE external_id = 'x-long'").fetchone()["description"]
    assert MARKER in desc and len(desc) > 14000 and long_tail in desc
