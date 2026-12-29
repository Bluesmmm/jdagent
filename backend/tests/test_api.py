from fastapi.testclient import TestClient

from app import db
from tests.test_pipeline import posting
from tests.test_scoring import FakeLLM, model_output


def make_app(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "api.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    from app import api, pipeline

    conn = db.connect(tmp_path / "api.db")
    cid = pipeline.upsert_company(conn, {"name": "Sea AI Lab", "short_name": "Sea AI Lab", "company_type": "模型公司",
                                         "careers_url": "https://job-boards.greenhouse.io/sail"})
    company = dict(conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone())
    conn.execute("""INSERT INTO resumes (id, name, lang, text, placeholder, updated_at)
                    VALUES ('cn', '中文简历', '中文', '后训练', 1, 'x'), ('en', 'EN resume', 'EN', 'harness', 1, 'x')""")
    conn.commit()
    pipeline.store_postings(conn, company, [posting("1"), posting("2", title="Sales Lead")])
    from app.prefs import default_settings

    weak = {"direction": 40, "skills": 40, "seniority": 60, "reputation": 80, "freedom": 80, "constraints": 90}
    # Newest first: job 2 (Sales Lead) is scored before job 1.
    llm = FakeLLM(model_output(scores={"cn": weak, "en": weak}), model_output())
    pipeline.score_pending(conn, llm, default_settings(), "glm-5.3-flash")
    from app.auth import create_user

    create_user(conn, "tester", "a-long-password", admin=True)
    conn.close()
    client = TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": "tester", "password": "a-long-password"}).status_code == 200
    return client, api


def test_data_js_serves_only_jobs_that_pass_preferences(tmp_path, monkeypatch):
    client, _ = make_app(tmp_path, monkeypatch)
    resp = client.get("/data.js")
    assert resp.status_code == 200 and resp.headers["cache-control"] == "no-store"
    body = resp.text
    assert "window.DEMO_API = true;" in body
    jobs = client.get("/api/jobs").json()
    assert [j["title"] for j in jobs] == ["Research Engineer"]  # the low-scoring sales job is folded away
    job = jobs[0]
    assert job["verdict"] == "主投" and job["dailyCurated"] is True
    assert job["foundAt"].endswith("+00:00")  # the page counts 今日新增 by the reader's own clock
    assert job["scoresByResume"]["cn"]["total"] == 95
    assert job["city"] == "新加坡" and job["companyLogo"] == "SA"


def test_actions_persist_and_follow_board_rules(tmp_path, monkeypatch):
    client, _ = make_app(tmp_path, monkeypatch)
    job_id = client.get("/api/jobs").json()[0]["id"]
    assert client.post(f"/api/jobs/{job_id}/actions", json={"kind": "bookmark", "on": True}).json() == {"ok": True}
    assert job_id in _state(client)["bookmarked"]
    client.post(f"/api/jobs/{job_id}/actions", json={"kind": "hide", "on": True})
    state = _state(client)
    assert job_id in state["hidden"] and job_id not in state["bookmarked"]
    # Hidden jobs are still sent so the 已隐藏 tab can show them.
    assert [j["id"] for j in client.get("/api/jobs").json()] == [job_id]
    assert client.post("/api/jobs/job-999/actions", json={"kind": "hide", "on": True}).status_code == 404
    assert client.post(f"/api/jobs/{job_id}/actions", json={"kind": "nonsense", "on": True}).status_code == 422


def test_saving_preferences_refolds_jobs(tmp_path, monkeypatch):
    client, _ = make_app(tmp_path, monkeypatch)
    resp = client.put("/api/preferences", json={"settings": {"minScore": 50, "unknownKey": 1}})
    assert resp.status_code == 200
    assert resp.json()["filters"] == {"保留": 2}
    assert len(client.get("/api/jobs").json()) == 2


def test_add_job_scores_it_immediately(tmp_path, monkeypatch):
    client, api = make_app(tmp_path, monkeypatch)
    fake = FakeLLM(model_output())
    monkeypatch.setattr(api, "GLMClient", lambda settings, conn: fake)
    resp = client.post("/api/jobs", json={"company": "DeepSeek", "title": "Post-Training Engineer", "city": "北京", "jd": "RL"})
    assert resp.status_code == 200, resp.text
    job = resp.json()
    assert job["sourceType"] == "手动添加" and job["scoresByResume"]["cn"]["total"] > 0
    assert len(fake.calls) == 1


def test_board_page_is_served(tmp_path, monkeypatch):
    client, _ = make_app(tmp_path, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200 and "<title>" in resp.text


def _state(client):
    body = client.get("/data.js").text
    line = next(line for line in body.splitlines() if line.startswith("window.DEMO_STATE = "))
    import json

    return json.loads(line[len("window.DEMO_STATE = "):-1])


def test_each_page_has_an_address_of_its_own(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    client, api = make_app(tmp_path, monkeypatch)
    home = client.get("/").text
    assert '<script src="app.js">' in home  # found from any of them
    assert '<script src="i18n.js">' in home
    assert TestClient(api.app).get("/i18n.js").status_code == 200
    for path in ("/sources", "/settings", "/platform"):
        assert client.get(path).text == home, path
        away = TestClient(api.app).get(path, follow_redirects=False)
        assert away.status_code == 303 and away.headers["location"] == "/login"


def test_add_reads_company_title_and_city_from_a_pasted_page(tmp_path, monkeypatch):
    from tests.test_importer import EXTRACTED, PAGE, URL

    client, api = make_app(tmp_path, monkeypatch)
    fake = FakeLLM(EXTRACTED, model_output())
    monkeypatch.setattr(api, "GLMClient", lambda settings, conn: fake)
    resp = client.post("/api/jobs", json={"url": URL, "jd": PAGE})
    assert resp.status_code == 200, resp.text
    job = resp.json()
    assert (job["company"], job["title"], job["city"]) == ("北京智谱华章科技有限公司", "大模型后训练算法工程师", "北京")
    assert job["sourceType"] == "手动添加" and job["salaryHint"] == "40-70K·16薪"
    assert [c["purpose"] for c in fake.calls][0] == "extract"

    # Nothing to read and nothing typed: ask for one or the other.
    resp = client.post("/api/jobs", json={"url": URL, "jd": "短"})
    assert resp.status_code == 422 and "岗位页面内容" in resp.json()["detail"]


def test_import_endpoint_follows_the_source_switch_and_the_score_floor(tmp_path, monkeypatch):
    from tests.test_importer import EXTRACTED, PAGE, URL

    client, api = make_app(tmp_path, monkeypatch)
    weak = {"direction": 40, "skills": 40, "seniority": 60, "reputation": 80, "freedom": 80, "constraints": 90}
    other_job = {**EXTRACTED, "title": "大模型强化学习研究员"}
    # Model answers in call order: read the page, (off: no scoring), read again, weak score, read another, strong score.
    fake = FakeLLM(EXTRACTED, EXTRACTED, model_output(scores={"cn": weak, "en": weak}), other_job, model_output())
    monkeypatch.setattr(api, "GLMClient", lambda settings, conn: fake)

    # BOSS直聘 is off until you switch it on: the job is stored, but not scored or shown.
    resp = client.post("/api/jobs/import", json={"items": [{"source": "boss", "url": URL, "text": PAGE}]})
    assert resp.status_code == 200, resp.text
    assert (resp.json()["new"], resp.json()["jobs"]) == (1, [])
    assert [c["purpose"] for c in fake.calls] == ["extract"]

    sources = client.get("/api/sources").json()
    boss = next(s for s in sources if s["key"] == "boss")
    assert (boss["enabled"], boss["onBoard"], boss["kind"]) == (False, 0, "login")

    # Switched on: the same job is scored now; a weak score still folds it away.
    resp = client.put("/api/preferences", json={"settings": {"sources": {"官网": True, "BOSS直聘": True}}})
    assert resp.status_code == 200
    resp = client.post("/api/jobs/import", json={"items": [{"source": "boss", "url": URL, "text": PAGE}]})
    assert (resp.json()["new"], resp.json()["existing"], resp.json()["jobs"]) == (0, 1, [])

    # A strong one shows up, and the 数据源 page counts it under BOSS直聘.
    other = URL.replace("7c8a1b2c3dXB92t", "9f9f9f9f9fXB92t")
    resp = client.post("/api/jobs/import", json={"items": [{"source": "boss", "url": other, "text": PAGE}]})
    assert len(resp.json()["jobs"]) == 1, resp.json()
    boss = next(s for s in client.get("/api/sources").json() if s["key"] == "boss")
    assert boss["enabled"] is True and boss["onBoard"] == 1 and boss["week"][-1] == 1


def test_a_request_connection_can_be_closed_on_another_thread(tmp_path):
    # FastAPI may run a dependency's setup and teardown on different worker threads.
    import threading

    conn = db.connect(tmp_path / "t.db")
    errors = []

    def close():
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001 - the test reports whatever was raised
            errors.append(exc)

    t = threading.Thread(target=close)
    t.start()
    t.join()
    assert errors == []
