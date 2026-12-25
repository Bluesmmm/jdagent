import json
from datetime import date, datetime, timedelta, timezone

import pytest

from app import db
from app.agent import pick, plan, record_run, sources_overview
from app.collectors import Posting
from app.llm import LLMError
from app.pipeline import store_postings, upsert_company
from app.prefs import default_settings, effective_settings
from tests.test_scoring import FakeLLM


def settings_with(**sources):
    s = default_settings()
    s["sources"].update(sources)
    return s


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "app.db")
    yield c
    c.close()


def test_the_plan_searches_your_top_directions_in_your_regions():
    s = settings_with(**{"BOSS直聘": True})
    p = plan(s, date(2026, 12, 18))["sites"]
    assert p["boss"]["enabled"] is True and p["maimai"]["enabled"] is False
    assert [x["label"] for x in p["boss"]["searches"]] == ["后训练", "Agent", "强化学习"]
    assert p["boss"]["searches"][0]["url"] == "https://www.zhipin.com/web/geek/job?query=%E5%90%8E%E8%AE%AD%E7%BB%83&city=101010100"
    assert p["boss"]["pauseSeconds"] >= 30  # BOSS直聘 flags faster browsing as unusual
    # 脉脉 has a list to leaf through, by kind of work and city.
    assert p["maimai"]["searches"] == [{"label": "人工智能 · 北京", "pages": 8,
                                        "url": "https://maimai.cn/n/platform/job-list?direction=ai&city=%E5%8C%97%E4%BA%AC"}]

    # LinkedIn takes three of your overseas regions a look (two looks a day), in turn: all seven within three looks.
    looks = [[x["label"] for x in plan(s, date(2026, 12, 18) + timedelta(days=i // 2), look=i % 2)["sites"]["linkedin"]["searches"]]
             for i in range(3)]
    assert all(len(d) == 3 for d in looks) and len({c for d in looks for c in d}) == 7

    # No 北京: nothing to search on the Chinese sites.
    s["cities"]["北京"] = False
    p = plan(s, date(2026, 12, 18))["sites"]
    assert p["boss"]["searches"] == [] and p["maimai"]["searches"] == []


def test_the_first_sources_shape_keeps_only_its_careers_site_choice():
    stored = {"sources": {"X 直招": True, "官网": False, "地区招聘站": True, "LinkedIn": True}}
    s = effective_settings(stored)
    assert s["sources"] == {"官网": False, "BOSS直聘": False, "脉脉": False, "LinkedIn": False, "小红书": False, "一亩三分地": False, "X 直招": False}
    # The new shape is kept as saved.
    assert effective_settings({"sources": {"官网": True, "LinkedIn": True}})["sources"]["LinkedIn"] is True


def test_pick_opens_only_new_relevant_results(conn):
    company = dict(conn.execute("SELECT * FROM companies WHERE id = ?",
                                (upsert_company(conn, {"name": "智谱", "ats": "manual"}),)).fetchone())
    store_postings(conn, company, [Posting(source="boss", external_id=__import__("app.importer", fromlist=["x"]).external_id(
        "boss", "https://www.zhipin.com/job_detail/known1.html", "", ""), title="后训练", url=None, location_raw="北京", description="x")])
    cards = [
        {"url": "https://www.zhipin.com/job_detail/known1.html?lid=1&securityId=a", "text": "大模型后训练工程师\n智谱"},
        {"url": "https://www.zhipin.com/job_detail/new1.html?securityId=b", "text": "强化学习研究员\n远山智能"},
        {"url": "https://www.zhipin.com/job_detail/new1.html?securityId=c", "text": "强化学习研究员\n远山智能"},  # same job again
        {"url": "https://www.zhipin.com/job_detail/intern.html", "text": "大模型算法实习生\n远山智能"},
        {"url": "https://www.zhipin.com/job_detail/secret.html", "text": "后训练专家\n某大型互联网公司"},  # a recruiter's
        {"url": "https://www.zhipin.com/job_detail/secret2.html", "text": "后训练专家\n北京某中型人工智能公司（已完成A+轮融资）"},
        {"url": "javascript:void(0)", "text": "不是岗位"},
    ]
    out = pick(conn, None, "glm-5.3-flash", default_settings(), "boss", cards, 10)
    assert out == {"open": ["https://www.zhipin.com/job_detail/new1.html?securityId=b"], "found": 5, "known": 1, "skipped": 1}
    out = pick(conn, None, "glm-5.3-flash", {**default_settings(), "agencyFilter": False}, "boss", cards, 10)
    assert [u.rsplit("/", 1)[1] for u in out["open"]] == ["new1.html?securityId=b", "secret.html", "secret2.html"]


def test_pick_asks_the_model_only_when_there_are_too_many(conn):
    cards = [{"url": f"https://www.linkedin.com/jobs/view/40000000{i}/", "text": f"Role {i}\nCompany"} for i in range(5)]
    llm = FakeLLM({"pick": [3, "5", 99, 3]})
    out = pick(conn, llm, "glm-5.3-flash", default_settings(), "linkedin", cards, 2)
    assert out["open"] == [cards[2]["url"], cards[4]["url"]]
    assert llm.calls[0]["purpose"] == "agent-pick" and "最多 2 个" in llm.calls[0]["messages"][0]["content"]

    # The model saying none is worth opening is an answer too; a broken answer falls back to the site's order.
    assert pick(conn, FakeLLM({"pick": []}), "m", default_settings(), "linkedin", cards, 2)["open"] == []
    assert pick(conn, FakeLLM(LLMError("down")), "m", default_settings(), "linkedin", cards, 2)["open"] == [c["url"] for c in cards[:2]]
    assert pick(conn, FakeLLM({}), "m", default_settings(), "linkedin", cards[:2], 2)["open"] == [c["url"] for c in cards[:2]]


def test_reports_and_counts_show_on_the_sources_page(conn):
    now = datetime(2026, 12, 18, 4, 0, tzinfo=timezone.utc)  # 12:00 in Singapore
    company = dict(conn.execute("SELECT * FROM companies WHERE id = ?",
                                (upsert_company(conn, {"name": "Sea AI Lab", "careers_url": "https://job-boards.greenhouse.io/sail"}),)).fetchone())
    posts = [Posting(source="greenhouse", external_id="g1", title="RE 1", url=None, location_raw="Singapore", description="x"),
             Posting(source="boss", external_id="b1", title="RE 2", url=None, location_raw="北京", description="x"),
             Posting(source="manual", external_id="m1", title="RE 3", url=None, location_raw="北京", description="x")]
    store_postings(conn, company, posts)
    for jid in (r["id"] for r in conn.execute("SELECT id FROM jobs")):
        conn.execute("""INSERT INTO insights (job_id, user_id, directions, level, visa, one_line, fit_summary, reasons, best_resume_id,
                        verdict, model, scored_at) VALUES (?, 1, '[]', '高级', 'yes', '', '', '[]', 'cn', '主投', 'm', 'x')""", (jid,))
        conn.execute("INSERT INTO user_jobs (user_id, job_id, filter_reason) VALUES (1, ?, NULL)", (jid,))
    # g1 was first seen two days ago, b1 today (Singapore time).
    conn.execute("UPDATE jobs SET first_seen_at = ? WHERE external_id = 'g1'", ((now - timedelta(days=2)).isoformat(),))
    conn.execute("UPDATE jobs SET first_seen_at = ? WHERE external_id IN ('b1', 'm1')", ((now - timedelta(hours=1)).isoformat(),))
    conn.execute("""INSERT INTO runs (kind, started_at, finished_at, ok, summary) VALUES ('collect', 'x', ?, 1, ?)""",
                 ((now - timedelta(hours=3)).isoformat(), json.dumps({"Sea AI Lab": {"new": 1}, "Bad Co": {"error": "timed out"}})))
    conn.commit()
    record_run(conn, "boss", {"status": "ok", "searched": 3, "found": 40, "opened": 10, "imported": 8, "kept": 2,
                              "debug": [{"url": "x"}], "note": "", "bogus": 1}, user_id=1)
    record_run(conn, "maimai", {"status": "weird", "opened": -1}, user_id=1)
    record_run(conn, "linkedin", {"status": "ok", "opened": 3}, user_id=2)  # someone else's look

    rows = {r["key"]: r for r in sources_overview(conn, settings_with(**{"BOSS直聘": True}), now)}
    assert list(rows) == ["web", "boss", "maimai", "linkedin", "xhs", "1p3a"]
    assert rows["web"]["onBoard"] == 1 and rows["web"]["week"] == [0, 0, 0, 0, 1, 0, 0]
    assert rows["web"]["lastRun"] == {"ago": "3 小时前", "failed": 1} and rows["web"]["companies"] == 1
    assert rows["boss"]["enabled"] is True and rows["boss"]["onBoard"] == 1 and rows["boss"]["week"][-1] == 1
    assert rows["boss"]["lastRun"]["status"] == "ok" and rows["boss"]["lastRun"]["kept"] == 2 and "debug" not in rows["boss"]["lastRun"]
    assert rows["maimai"]["lastRun"]["status"] == "error" and "opened" not in rows["maimai"]["lastRun"]
    assert rows["web"]["days"][-1] == "12/18"
    assert rows["linkedin"]["lastRun"] is None and rows["boss"]["state"]["loggedIn"] is False  # no login saved yet
    with_x = {r["key"]: r for r in sources_overview(conn, settings_with(**{"X 直招": True}), now, x_ready=True)}
    assert list(with_x) == ["web", "boss", "maimai", "linkedin", "xhs", "1p3a", "x"]
    assert with_x["x"]["kind"] == "auto" and with_x["x"]["enabled"] is True
    member = sources_overview(conn, settings_with(), now, x_ready=True, user_id=2, admin=False)
    assert [r["key"] for r in member] == ["boss", "maimai", "linkedin", "xhs", "1p3a"] and member[2]["lastRun"]["opened"] == 3
    stored = json.loads(conn.execute("SELECT summary FROM runs WHERE kind = 'agent:boss@1'").fetchone()["summary"])
    assert "bogus" not in stored and json.loads(stored["debug"]) == [{"url": "x"}]
    from app import importer
    from app.agent import searches
    from app.source_config import LOGIN_SOURCES

    assert {"xhs", "1p3a"}.issubset(LOGIN_SOURCES) and {"xhs", "1p3a"}.issubset(importer.SOURCES)
    assert searches("xhs", settings_with(), now.date(), {}, ["LLM"])
    assert searches("1p3a", settings_with(), now.date(), {}, ["LLM"])


def test_daily_skips_careers_sites_when_switched_off(tmp_path, monkeypatch):
    from app import daily

    monkeypatch.setenv("APP_DB", str(tmp_path / "d.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    conn = db.connect(tmp_path / "d.db")
    db.save_preferences(conn, settings_with(**{"官网": False}), "test")
    conn.close()
    called = []
    monkeypatch.setattr(daily, "feishu_from_settings", lambda settings, http, conn=None: None)
    monkeypatch.setattr(daily, "collect", lambda conn, http: called.append("collect") or {})
    monkeypatch.setattr(daily, "score_pending", lambda *a, **k: {"scored": 0})
    monkeypatch.setattr(daily, "Discovery", lambda *a, **k: called.append("discover"))
    report = daily.run_daily()
    assert called == [] and report["collect"] == {"skipped": "公司官网已关闭"}  # no careers sites read, no companies looked for


def test_sources_page_endpoints(tmp_path, monkeypatch):
    from app import agent_run, logins
    from tests.test_api import make_app

    client, api = make_app(tmp_path, monkeypatch)
    started = []
    monkeypatch.setattr(api, "start_in_background", lambda settings, site, uid: started.append((site, uid)))
    conn = db.connect(tmp_path / "api.db")

    # Off: nothing to run. On but not logged in: nothing either.
    assert client.post("/api/agent/boss/run").status_code == 409
    client.put("/api/preferences", json={"settings": {"sources": {"官网": True, "BOSS直聘": True}}})
    assert "先登录" in client.post("/api/agent/boss/run").json()["detail"]
    logins.save(conn, 1, "boss", [{"name": "wt2", "value": "signed-in", "domain": ".zhipin.com", "path": "/"}])
    resp = client.post("/api/agent/boss/run")
    assert resp.status_code == 200 and started == [("boss", 1)]
    boss = next(s for s in client.get("/api/sources").json() if s["key"] == "boss")
    assert boss["enabled"] is True and boss["state"]["running"] is True and boss["state"]["loggedIn"] is True
    # While it runs, a second look is refused.
    assert "正在检索" in client.post("/api/agent/boss/run").json()["detail"]

    assert client.post("/api/agent/boss/stop").status_code == 200
    assert client.post("/api/agent/nope/stop").status_code == 404
    agent_run.set_state(conn, "boss", user_id=1, running=0, risk="verify", risk_url="https://www.zhipin.com/web/passport/verify")
    boss = next(s for s in client.get("/api/sources").json() if s["key"] == "boss")
    assert boss["state"]["risk"] == "verify"
    client.post("/api/agent/boss/clear")
    boss = next(s for s in client.get("/api/sources").json() if s["key"] == "boss")
    assert boss["state"]["risk"] is None

    # 脉脉's login can't be seen from its cookies: you say so, and it counts.
    logins.save(conn, 1, "maimai", [{"name": "session", "value": "x", "domain": ".maimai.cn", "path": "/"}])
    maimai = next(s for s in client.get("/api/sources").json() if s["key"] == "maimai")
    assert maimai["state"]["loggedIn"] is None
    client.post("/api/agent/maimai/loggedin")
    maimai = next(s for s in client.get("/api/sources").json() if s["key"] == "maimai")
    assert maimai["state"]["loggedIn"] is True

    # 退出登录: the saved login goes and the switch goes off.
    assert client.post("/api/agent/boss/logout").status_code == 200
    boss = next(s for s in client.get("/api/sources").json() if s["key"] == "boss")
    assert boss["state"]["loggedIn"] is False and boss["enabled"] is False and logins.cookies(conn, 1, "boss") is None
    conn.close()


def test_logins_are_each_accounts_own_and_sealed(tmp_path, monkeypatch):
    from app import logins
    from app.auth import create_user
    from tests.conftest import TEST_COOKIE_KEY
    from tests.test_api import make_app

    client, api = make_app(tmp_path, monkeypatch)
    conn = db.connect(tmp_path / "api.db")
    member = create_user(conn, "member", "member-password")
    logins.save(conn, 1, "boss", [{"name": "wt2", "value": "signed-in", "domain": ".zhipin.com", "path": "/"}])
    raw = conn.execute("SELECT cookies FROM site_logins WHERE user_id = 1 AND site = 'boss'").fetchone()["cookies"]
    assert "signed-in" not in raw and "wt2" not in raw  # only the sealed form is stored
    # A sealed login can't be moved to another account or site.
    conn.execute("INSERT INTO site_logins (user_id, site, cookies) VALUES (?, 'boss', ?)", (member, raw))
    conn.execute("UPDATE site_logins SET cookies = ? WHERE user_id = 1 AND site = 'linkedin'", (raw,))
    conn.commit()
    assert logins.cookies(conn, member, "boss") is None and logins.cookies(conn, 1, "boss")[0]["value"] == "signed-in"
    monkeypatch.setenv("COOKIE_KEY", "")
    with pytest.raises(logins.LoginError):
        logins.save(conn, 1, "boss", [])
    monkeypatch.setenv("COOKIE_KEY", TEST_COOKIE_KEY)

    # A member sees only the login sites, with their own state, and switches them for themselves.
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": "member", "password": "member-password"}).status_code == 200
    rows = client.get("/api/sources").json()
    assert [r["key"] for r in rows] == ["boss", "maimai", "linkedin", "xhs", "1p3a"] and rows[0]["state"]["loggedIn"] is False
    client.put("/api/preferences", json={"settings": {"sources": {"BOSS直聘": True, "官网": False}}})
    assert logins.switches(conn, member)["BOSS直聘"] is True and logins.switches(conn, 1)["BOSS直聘"] is False
    from app.userprefs import get_sources

    assert get_sources(conn)["官网"] is True  # a member can't switch the board's own sources
    conn.close()


class FakePage:
    """Pages of a fake site: a search page with cards, job pages, or a verification page."""

    def __init__(self, pages):
        self.pages = pages
        self.url = None
        self.visited = []
        self.closed = False

    def navigate(self, url):
        self.url = url
        self.visited.append(url)

    def evaluate(self, expression):
        return self.pages(self.url, '", true, ' in expression)

    def close(self):
        self.closed = True


class FakeContext:
    def __init__(self, browser, cookies):
        self.browser, self.jar, self.closed = browser, list(cookies), False

    def cookies(self):
        return self.jar + self.browser.set_by_site

    def page(self):
        return self.browser.page_obj

    def close(self):
        self.closed = True


class FakeBrowser:
    """Hands out contexts holding the cookies they were given; `set_by_site` is what the site adds meanwhile."""

    def __init__(self, pages, set_by_site=None):
        self.page_obj = FakePage(pages)
        self.set_by_site = set_by_site or []
        self.contexts = []

    def context(self, cookies, site=None):
        ctx = FakeContext(self, cookies)
        ctx.site = site
        self.contexts.append(ctx)
        return ctx


def fake_site(blocked_at=None):
    def pages(url, listing):
        if blocked_at and blocked_at in url:
            return {"url": url, "blocked": "verify", "cards": [], "length": 30}
        if listing:
            return {"url": url, "blocked": None, "length": 5000, "cards": [
                {"url": "https://www.zhipin.com/job_detail/a1.html?securityId=x", "text": "大模型后训练工程师\n智谱 · 北京"},
                {"url": "https://www.zhipin.com/job_detail/b2.html", "text": "强化学习研究员\n月之暗面 · 北京"},
                {"url": "https://www.zhipin.com/job_detail/c3.html", "text": "大模型算法实习生\n远山智能"}]}
        return {"url": url, "blocked": None, "length": 2000, "text": "岗位职责：负责大模型后训练。" * 40}
    return pages


@pytest.fixture
def agent_env(tmp_path, monkeypatch):
    from app import agent_run
    from app.config import load_settings

    monkeypatch.setenv("APP_DB", str(tmp_path / "a.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    conn = db.connect(tmp_path / "a.db")
    conn.execute("""INSERT INTO resumes (id, name, lang, text, placeholder, updated_at)
                    VALUES ('cn', '中文简历', '中文', '后训练', 1, 'x'), ('en', 'EN resume', 'EN', 'harness', 1, 'x')""")
    from app.auth import create_user

    from app import logins

    create_user(conn, "owner", "owner-password", admin=True)
    db.save_preferences(conn, settings_with(), "test")
    logins.set_switches(conn, 1, {"BOSS直聘": True})
    logins.save(conn, 1, "boss", [{"name": "wt2", "value": "signed-in", "domain": ".zhipin.com", "path": "/"}])
    yield conn, load_settings(), agent_run
    conn.close()


def test_a_look_reads_searches_opens_new_jobs_and_reports(agent_env, monkeypatch):
    from tests.test_importer import EXTRACTED
    from tests.test_scoring import model_output

    conn, settings, agent_run = agent_env
    # Model answers: read job 1, score it, read job 2, score it (only two cards are new and not interns).
    fake_llm = FakeLLM({**EXTRACTED, "title": "大模型后训练工程师"}, model_output(), {**EXTRACTED, "title": "强化学习研究员"}, model_output())
    monkeypatch.setattr(agent_run, "GLMClient", lambda s, c: fake_llm)
    from app import logins

    browser = FakeBrowser(fake_site(), set_by_site=[{"name": "__zp_stoken__", "value": "renewed", "domain": ".zhipin.com"}])
    result = agent_run.run_site(conn, settings, "boss", 1, browser=browser, sleep=lambda s: None)
    assert result["status"] == "ok" and (result["searched"], result["found"], result["opened"], result["imported"]) == (3, 3, 2, 2)
    assert result["kept"] == 2
    visited = browser.page_obj.visited
    assert sum("job_detail" in u for u in visited) == 2 and not any("c3" in u for u in visited) and browser.page_obj.closed
    # The look ran in a context holding the owner's login, closed afterwards; what the site renewed is kept.
    [ctx] = browser.contexts
    assert ctx.closed and ctx.jar[0]["value"] == "signed-in"
    assert ctx.site == "boss"  # the site's own context: 脉脉's goes out through its proxy (test_site_proxy.py)
    assert {c["name"] for c in logins.cookies(conn, 1, "boss")} == {"wt2", "__zp_stoken__"}
    # What it found is the owner's alone.
    owners = {r["owner_id"] for r in conn.execute("SELECT owner_id FROM jobs WHERE source = 'boss'")}
    assert owners == {1}
    state = agent_run.get_state(conn, "boss", 1)
    assert state["running"] == 0 and state["risk"] is None
    run = agent_run.last_run(conn, "boss", 1)
    assert run["status"] == "ok" and run["kept"] == 2
    # Right after a look, another by hand waits an hour; the 09:30 / 15:30 look skips a site this look already saw.
    assert agent_run.why_not_now(conn, "boss", 1) == "近期已检索，请一小时后重试"
    assert agent_run.run_due(conn, settings, browser=browser, sleep=lambda s: None)["boss@1"] == {"skipped": "本轮已检索"}


def test_maimais_list_is_leafed_through_from_where_the_last_look_stopped(agent_env, monkeypatch):
    """Its site has no keyword search any more (2026-12-23: three looks in a row found nothing)."""
    from app import logins
    from tests.test_scoring import model_output

    conn, settings, agent_run = agent_env
    db.save_preferences(conn, {**settings_with(), "salaryFloor": 60}, "test")
    logins.set_switches(conn, 1, {"BOSS直聘": False, "脉脉": True})
    logins.save(conn, 1, "maimai", [{"name": "access_token", "value": "in", "domain": ".maimai.cn", "path": "/"}])
    last = 11
    jobs = {2: ("后训练算法工程师", "50k-80k·16薪"), 3: ("行政专员", "50k-80k"), 4: ("大模型算法工程师", "10k-15k"), 9: ("强化学习研究员", "60k以上·15薪")}

    def site(url, listing):
        if not listing:
            return {"url": url, "length": 900, "text": "后训练算法工程师\n50k-80k·16薪\n北京 · 全部\n职位描述……", "about": {
                "title": "后训练算法工程师" if "p2" in url else "强化学习研究员", "company": "远山智能", "city": "北京 · 全部",
                "posted": f"{db.now_iso()[:10]}T09:07:24+08:00", "description": "岗位职责：负责大模型后训练。" * 30}}
        n = int(url.rsplit("=", 1)[1])
        title, pay = jobs.get(n, ("会计", "10k-15k"))
        return {"url": url, "cards": [] if n > last else [
            {"url": f"https://maimai.cn/n/job/geo/p{n}", "text": f"{title}\n{pay}\n北京\n5-10年\n远山智能"},
            *({"url": f"https://maimai.cn/n/job/geo/p{n}x{i}", "text": "会计\n10k-15k"} for i in range(5))]}

    llm = FakeLLM(model_output(), model_output())
    monkeypatch.setattr(agent_run, "GLMClient", lambda s, c: llm)
    look = lambda: agent_run.run_site(conn, settings, "maimai", 1, browser=browser, sleep=lambda s: None)  # noqa: E731
    browser = FakeBrowser(site)
    assert look()["opened"] == 1  # not the clerk, nor the one paid too little for the floor
    pages = [int(u.rsplit("=", 1)[1]) for u in browser.page_obj.visited if "job-list" in u]
    assert pages == list(range(1, 9)) and agent_run.get_state(conn, "maimai", 1)["page"] == 9
    job = conn.execute("SELECT title, city, salary_raw, posted_at, source, owner_id FROM jobs").fetchone()
    assert tuple(job)[:3] == ("后训练算法工程师", "北京", "50-80K·16薪") and job["posted_at"].startswith(db.now_iso()[:10])
    assert [c["purpose"] for c in llm.calls] == ["score"]  # the page itself says whose job it is: no model reads it
    browser = FakeBrowser(site)
    assert look()["opened"] == 1
    pages = [int(u.rsplit("=", 1)[1]) for u in browser.page_obj.visited if "job-list" in u]
    assert pages == [9, 10, 11, 12] and agent_run.get_state(conn, "maimai", 1)["page"] == 1  # the end: from the front again


def test_a_kind_of_work_is_found_for_anyone():
    from app.agent import may_fit, searches

    def for_(directions, cities, keywords=()):
        s = {**default_settings(), "directions": dict.fromkeys(directions, 3), "cities": dict.fromkeys(cities, True)}
        return [(x["label"], x["pages"]) for x in searches("maimai", s, date(2026, 12, 18), 0, keywords)], may_fit(s, keywords)

    found, title = for_(["用户运营", "内容运营"], ["上海", "杭州"])
    assert found == [("运营 · 上海", 4), ("运营 · 杭州", 4)] and title.search("高级运营经理") and not title.search("Java 工程师")
    assert for_(["中餐主厨"], ["新加坡", "北京"])[0] == [("全部职位 · 北京", 8)]
    assert for_(["Java 后端开发"], ["中国"])[0] == [("研发技术", 8)]  # the whole country: its list for every city
    assert for_(["Java 后端开发"], ["新加坡"])[0] == []


def test_a_verification_stops_the_look_until_you_deal_with_it(agent_env, monkeypatch):
    conn, settings, agent_run = agent_env
    monkeypatch.setattr(agent_run, "GLMClient", lambda s, c: FakeLLM())
    browser = FakeBrowser(fake_site(blocked_at="query="))
    result = agent_run.run_site(conn, settings, "boss", 1, browser=browser, sleep=lambda s: None)
    assert result["status"] == "verify" and result["searched"] == 1
    assert sum("job_detail" in u for u in browser.page_obj.visited) == 0
    state = agent_run.get_state(conn, "boss", 1)
    assert state["risk"] == "verify" and "query=" in state["risk_url"]
    conn.execute("DELETE FROM runs")
    conn.commit()
    assert agent_run.run_due(conn, settings, browser=browser, sleep=lambda s: None)["boss@1"] == {"skipped": "待用户处理"}


def test_a_look_needs_a_login_and_can_be_stopped(agent_env, monkeypatch):
    conn, settings, agent_run = agent_env
    monkeypatch.setattr(agent_run, "GLMClient", lambda s, c: FakeLLM())
    from app import logins

    # Not logged in (a saved login without the site's login cookie, or none at all): nothing is opened.
    logins.save(conn, 1, "boss", [{"name": "lastCity", "value": "101010100", "domain": ".zhipin.com"}])
    browser = FakeBrowser(fake_site())
    assert agent_run.run_site(conn, settings, "boss", 1, browser=browser, sleep=lambda s: None)["status"] == "login"
    assert browser.page_obj.visited == [] and browser.contexts == [] and agent_run.get_state(conn, "boss", 1)["risk"] == "login"

    # Stop asked during the pause between pages.
    logins.save(conn, 1, "boss", [{"name": "wt2", "value": "signed-in", "domain": ".zhipin.com", "path": "/"}])
    agent_run.set_state(conn, "boss", user_id=1, risk=None)
    browser = FakeBrowser(fake_site())

    def sleep(seconds):
        agent_run.set_state(conn, "boss", user_id=1, stop=1)

    assert agent_run.run_site(conn, settings, "boss", 1, browser=browser, sleep=sleep)["status"] == "stopped"
    assert len(browser.page_obj.visited) == 1 and agent_run.get_state(conn, "boss", 1)["stop"] == 0
    assert browser.contexts[0].closed


def test_one_look_at_a_time(agent_env):
    conn, settings, agent_run = agent_env
    handle = agent_run._lock(settings)
    try:
        with pytest.raises(agent_run.Busy):
            agent_run.run_site(conn, settings, "boss", 1, browser=FakeBrowser(fake_site()), sleep=lambda s: None)
    finally:
        handle.close()
    # Anyone's look holds the one browser: another account's look by hand waits.
    agent_run.set_state(conn, "boss", user_id=1, running=1)
    assert agent_run.why_not_now(conn, "linkedin", 2) == "正在检索BOSS直聘，请稍候"
    # A run whose process died stops counting as running after a while.
    conn.execute("UPDATE agent_state SET updated_at = '2026-01-01T00:00:00+00:00' WHERE site = 'boss@1'")
    conn.commit()
    assert agent_run.get_state(conn, "boss", 1)["running"] == 0 and agent_run.why_not_now(conn, "linkedin", 2) is None


def test_each_account_looks_with_its_own_login_and_keeps_what_it_finds(agent_env, monkeypatch):
    from app import logins
    from app.auth import create_user
    from app.board import board_jobs
    from app.userprefs import save_resume
    from tests.test_importer import EXTRACTED
    from tests.test_scoring import model_output

    conn, settings, agent_run = agent_env
    member = create_user(conn, "member", "member-password")
    save_resume(conn, member, "Research engineer, 5 years of RL.")
    logins.set_switches(conn, member, {"BOSS直聘": True})
    logins.save(conn, member, "boss", [{"name": "wt2", "value": "member-session", "domain": ".zhipin.com", "path": "/"}])
    theirs = {"scores": {f"u{member}-main": {"direction": 90, "skills": 85, "seniority": 85, "reputation": 80, "freedom": 80,
                                             "constraints": 95}}, "bestResume": f"u{member}-main"}
    outputs = []
    for scored in ({}, theirs):  # the owner's look, then the member's, each scoring for its own resumes
        for title in ("大模型后训练工程师", "强化学习研究员"):
            outputs += [{**EXTRACTED, "title": title}, model_output(**scored)]
    fake_llm = FakeLLM(*outputs)
    monkeypatch.setattr(agent_run, "GLMClient", lambda s, c: fake_llm)
    browser = FakeBrowser(fake_site())
    report = agent_run.run_due(conn, settings, browser=browser, sleep=lambda s: None)
    assert report["boss@1"]["status"] == "ok" and report["boss@2"]["status"] == "ok"
    # Each look used that account's own login, in a context of its own.
    assert [c.jar[0]["value"] for c in browser.contexts] == ["signed-in", "member-session"]
    # The same two jobs were found by both: each account has its own copy, on its own board only.
    rows = conn.execute("SELECT id, owner_id FROM jobs WHERE source = 'boss' ORDER BY id").fetchall()
    assert sorted(r["owner_id"] for r in rows) == [1, 1, member, member]
    mine = {j["id"] for j in board_jobs(conn, 1)}
    theirs = {j["id"] for j in board_jobs(conn, member)}
    assert mine and theirs and not mine & theirs
