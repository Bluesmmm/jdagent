"""What the job page says beyond the posting: looked up once, each point with its source, nothing made up."""
import io
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from app import db, pay_refs, research, websearch
from app.auth import create_user
from app.board import board_jobs
from app.llm import LLMError
from app.pipeline import refresh_filters, score_pending, store_postings, upsert_company
from app.prefs import LOW_FREEDOM, default_settings
from app.userprefs import save_resume, user_settings
from tests.test_pipeline import posting
from tests.test_scoring import model_output

SEARCH = "https://open.bigmodel.cn/api/paas/v4/web_search"
DAY = (datetime.now(timezone.utc) - timedelta(days=5)).date().isoformat()


def picture(color):
    im = Image.new("RGB", (180, 180), "white")
    im.paste(color, (30, 30, 150, 150))
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


HOME = '<title>远山智能 | Yuanshan AI</title><link rel="apple-touch-icon" href="/icon.png"><a href="/news">新闻动态</a>'
NEWS = (f"<ul><li><span>{DAY}</span><a href='/news/1'>远山新一代模型正式发布</a></li><li><span>{DAY}</span><a href='/news/2'>公司组织公益植树活动</a></li></ul>")
BLIND = ("<title>Yuanshan Company Reviews</title><p>Company Reviews 4.1 230 Reviews 3.9 Career Growth 4.2 Work Life Balance 3.8 Compensation / "
         "Benefits 4.0 Company Culture 3.7 Management</p><p>Sort by : 5 .0 Good place R***** Helpful ( 0 )</p>")
REVIEWS = [{"title": "在远山智能工作是什么体验", "link": "https://www.zhihu.com/question/1", "media": "知乎", "content": "技术氛围好，周末双休。", "publish_date": DAY},
           {"title": "远山智能 招聘", "link": "https://jobs.example/1", "media": "", "content": "高薪诚聘", "publish_date": ""}]
MEETINGS = [{"title": "远山智能算法面经", "link": "https://www.nowcoder.com/discuss/9", "media": "牛客", "content": "三轮技术面，手撕 GRPO。", "publish_date": DAY}]
PAGES = [{"title": "北京大模型岗位薪资", "link": "https://news.example/pay", "media": "某媒体", "content": "示例科技 大模型后训练算法 北京 60-90K·15薪", "publish_date": ""}]


class Web:
    """The company's site, Blind, Singapore's job board and the search; counts what is asked for."""

    def __init__(self, **changes):
        self.pages = {"https://www.yuanshan.example": HOME, "https://www.yuanshan.example/news": NEWS, "https://www.yuanshan.example/icon.png": picture("#3a5bd9"),
                      "https://www.teamblind.com/company/Yuanshan/reviews": BLIND, **changes}
        self.asked, self.searches, self.mcf = [], [], []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url).rstrip("/")
        self.asked.append(url)
        if url == SEARCH:
            query = json.loads(request.content)["search_query"]
            self.searches.append(query)
            found = MEETINGS if "面" in query else PAGES if "薪资" in query else REVIEWS if "评价" in query or "体验" in query else []
            return httpx.Response(200, json={"search_result": found})
        if "mycareersfuture" in url:
            return httpx.Response(200, json={"results": self.mcf})
        body = self.pages.get(url)
        return httpx.Response(200, content=body) if body else httpx.Response(404)

    @property
    def http(self):
        return httpx.Client(transport=httpx.MockTransport(self))


class Model:
    """Answers by what it is asked for; `said` overrides an answer, an exception is raised."""

    user_id = None

    def __init__(self, **said):
        self.said, self.prompts = said, []

    def chat_json(self, *, purpose, model, messages, **kw):
        prompt = messages[-1]["content"]
        self.prompts.append((purpose, prompt))
        answers = {
            "company-site": {"site": "https://www.yuanshan.example", "news": "", "names": ["Yuanshan", "Yuanshan AI"], "linkedin": "yuanshan", "github": "", "blind": "Yuanshan"},
            "company-moves": {"moves": [{"n": 1, "text": "发布新一代 远山模型"}, {"n": 99, "text": "没有这一条"}]},
            "company-reviews": {"reputation": {"score": 81, "summary": "技术氛围好。", "points": [{"text": "技术氛围好", "from": [1, 2]}, {"text": "没有依据", "from": []}]},
                                "freedom": {"score": 84, "summary": "双休。", "points": [{"text": "周末双休", "from": [2]}, {"text": "编的", "from": [77]}]}},
            "job-words": {"zh": ["大模型后训练"], "en": ["LLM post-training"]},
            "job-research": {"pay": [{"n": 1, "why": "同为后训练，规模相近"}], "interview": {"summary": "三轮技术面。", "points": [{"text": "三轮技术面，含手写算法", "from": [1]}]}},
        }
        out = self.said.get(purpose.replace("-", "_"), answers[purpose])
        if isinstance(out, Exception):
            raise out
        return out


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(research, "BLIND_PAUSE", 0)
    monkeypatch.setattr(research, "_blind_rests", 0.0)


@pytest.fixture
def board(tmp_path):
    conn = db.connect(tmp_path / "r.db")
    uid = create_user(conn, "owner", "owner-password", admin=True)
    save_resume(conn, uid, "Post-training research engineer")
    settings = SimpleNamespace(analysis_model="m", analysis_fallback_model="light", glm_api_key="k", db_path=tmp_path / "r.db")
    company = {"id": upsert_company(conn, {"name": "远山智能", "company_type": "模型公司", "company_size": "1000人或以上", "ats": "moka", "ats_slug": "z"}), "name": "远山智能"}
    store_postings(conn, company, [posting("1", title="大模型后训练算法工程师", loc="北京")])
    yield SimpleNamespace(conn=conn, uid=uid, settings=settings, cid=company["id"], jid=conn.execute("SELECT id FROM jobs").fetchone()[0])
    conn.close()


def look(board, web, model, **k):
    return research.Research(board.conn, board.settings, web.http, model, draw=lambda url: None, **k)


def test_a_company_is_looked_up_once_and_every_point_names_its_source(board):
    web, model = Web(), Model()
    look(board, web, model).company(board.cid)
    f = research.facts(board.conn, board.cid)
    assert f["site"] == "https://www.yuanshan.example" and f["logo"] and research.picture(board.conn, board.cid)[1] == "image/png"
    assert f["moves"] == [{"date": DAY, "text": "发布新一代 远山模型", "url": "https://www.yuanshan.example/news/1", "source": "官网"}]
    blind = {"name": "Blind", "url": "https://www.teamblind.com/company/Yuanshan/reviews"}
    assert f["reputation"] == {"score": 81, "summary": "技术氛围好。", "points": [
        {"text": "技术氛围好", "from": [blind, {"name": "知乎", "url": "https://www.zhihu.com/question/1"}]}]}  # what has no source is gone
    assert [p["text"] for p in f["freedom"]["points"]] == ["周末双休"] and f["freedom"]["score"] is None  # one page is too little for a score
    reviews = next(p for purpose, p in model.prompts if purpose == "company-reviews")
    assert "工作与生活平衡 4.2" in reviews and "周末双休" in reviews and "R*****" not in reviews
    # Nothing is due again tomorrow; news is in two weeks.
    assert research.company_due(f) == []
    asked = len(web.asked)
    look(board, web, model).company(board.cid)
    assert len(web.asked) == asked
    board.conn.execute("UPDATE company_facts SET moves_at = '2026-01-01T00:00:00+00:00'")
    assert research.company_due(research.facts(board.conn, board.cid)) == ["moves"]


def test_another_companys_site_is_not_taken_for_this_ones(board):
    web = Web(**{"https://www.yuanshan.example": "<title>一家同名的茶馆</title>"})
    asked = []

    class Doubts(Model):
        def chat_json(self, *, purpose, messages, **kw):
            if "判断它是不是" in messages[-1]["content"]:
                asked.append(1)
                return {"theirs": False}
            return super().chat_json(purpose=purpose, messages=messages, **kw)

    look(board, web, Doubts(company_site={"site": "https://www.yuanshan.example", "names": []})).company(board.cid)
    f = research.facts(board.conn, board.cid)
    assert asked and f["site"] is None and not f["logo"] and f["moves"] == []
    assert research.on_page(board.conn, {"id": board.jid, "company_id": board.cid})["logo"] is None


def test_a_posting_that_wont_say_whose_it_is_is_not_looked_up(board):
    web, model = Web(), Model()
    cid = upsert_company(board.conn, {"name": "某知名上市公司", "ats": "manual"})
    look(board, web, model).company(cid)
    assert web.asked == [] and model.prompts == [] and research.company_due(research.facts(board.conn, cid)) == []


def test_the_same_employer_under_another_name_is_not_looked_up_twice(board):
    web = Web()
    look(board, web, Model()).company(board.cid)
    other = upsert_company(board.conn, {"name": "远山智能（Yuanshan AI）", "ats": "manual"})
    asked = len(web.asked)
    look(board, web, Model()).company(other)
    assert len(web.asked) == asked and research.facts(board.conn, other)["moves"] == research.facts(board.conn, board.cid)["moves"]
    assert research.picture(board.conn, other) == research.picture(board.conn, board.cid)


def test_a_model_that_is_away_leaves_the_part_for_next_time(board):
    look(board, Web(), Model(company_reviews=LLMError("away"))).company(board.cid)
    f = research.facts(board.conn, board.cid)
    assert f["moves"] and f["reputation"] is None and research.company_due(f) == ["reviews"]
    assert research.on_page(board.conn, {"id": board.jid, "company_id": board.cid})["reputation"] is None  # "not looked up", not "nothing found"


def test_blind_is_left_alone_once_it_checks_for_programs(board):
    web = Web(**{"https://www.teamblind.com/company/Yuanshan/reviews": b" "})  # what its check looks like from here: an empty page
    look(board, web, Model()).company(board.cid)
    other = upsert_company(board.conn, {"name": "Acme", "ats": "manual"})
    look(board, web, Model(company_site={"site": "", "names": [], "blind": "Acme"})).company(other)
    assert sum("teamblind" in u for u in web.asked) == 1


def test_a_job_without_pay_gets_comparable_ones_that_state_it(board):
    conn, web = board.conn, Web()
    assert pay_refs.keep_pay(conn, "maimai", [
        {"url": "https://maimai.cn/n/job/geo/abc?uid=12345", "text": "大模型后训练算法专家\n40k-70k·16薪\n北京\n3-5年\n硕士及以上\n\n示例科技\n\n移动互联网\n1万人以上\n\n查看职位"},
        {"url": "https://maimai.cn/n/job/geo/def", "text": "行政专员\n8k-12k\n北京\n1-3年\n\n某公司\n\n查看职位"},
        {"url": "https://maimai.cn/n/job/geo/ghi", "text": "大模型算法专家\n80k以上·15薪\n北京\n5-10年\n\n上海某某人才顾问有限公司\n\n500~1000人\n\n查看职位"},
        {"url": "https://maimai.cn/n/job/geo/xyz", "text": "没有写薪资的岗位\n北京\n3-5年"}]) == 3
    kept = conn.execute("SELECT company, about, city, country, pay, url FROM pay_refs ORDER BY rowid").fetchall()
    assert tuple(kept[0]) == ("示例科技", "3-5年，硕士及以上，移动互联网，1万人以上", "北京", "中国", "40-70K·16薪", "https://maimai.cn/n/job/geo/abc")  # no trace of the login
    assert tuple(kept[2])[:2] == (None, "5-10年，猎头代招")  # an agency's name says nothing about whose job it is
    model = Model()
    look(board, web, model).job(board.jid)
    shown = research.on_page(conn, {"id": board.jid, "company_id": board.cid})
    [ref] = shown["pay"]["refs"]
    assert (ref["company"], ref["pay"], ref["year"], ref["why"], ref["source"]) == ("示例科技", "40-70K·16薪", [64, 112], "同为后训练，规模相近", "脉脉")
    assert shown["pay"]["year"] == [64, 112]
    assert shown["interview"] == {"summary": "三轮技术面。", "points": [{"text": "三轮技术面，含手写算法", "from": [{"name": "牛客", "url": "https://www.nowcoder.com/discuss/9"}]}]}
    prompt = model.prompts[-1][1]
    assert "行政专员" not in prompt and "80K以上·15薪" in prompt
    assert not research.job_due(conn, board.jid)
    conn.execute("UPDATE jobs SET content_hash = 'changed'")
    assert research.job_due(conn, board.jid)


def test_pay_read_on_a_web_page_must_stand_there(board):
    said = lambda pay: {"job_research": {"pay": [{"page": "P1", "company": "示例科技", "title": "大模型后训练算法", "city": "北京", "pay": pay, "why": "同类"}]}}  # noqa: E731
    look(board, Web(), Model(**said("60-90K·15薪"))).job(board.jid)
    page = lambda: research.on_page(board.conn, {"id": board.jid, "company_id": board.cid})  # noqa: E731
    assert [(r["pay"], r["url"]) for r in page()["pay"]["refs"]] == [("60-90K·15薪", "https://news.example/pay")]
    look(board, Web(), Model(**said("80-120K·15薪"))).job(board.jid)  # not what the page says
    assert page()["pay"] == {"refs": [], "year": None}


def test_a_job_that_states_its_pay_needs_no_comparison(board):
    board.conn.execute("UPDATE jobs SET salary_raw = '90-120K·16薪'")
    web, model = Web(), Model()
    look(board, web, model).job(board.jid)
    assert "可比岗位" not in model.prompts[-1][1] and all("薪资" not in q for q in web.searches)
    assert research.on_page(board.conn, {"id": board.jid, "company_id": board.cid})["pay"]["refs"] == []


def test_singapores_job_board_says_what_employers_there_pay(board):
    web = Web()
    web.mcf = [{"title": "Senior AI Engineer (Post-Training)", "postedCompany": {"name": "ACME SINGAPORE PRIVATE LIMITED"}, "minimumYearsExperience": 5,
                "salary": {"minimum": 12000, "maximum": 18000}, "positionLevels": [{"position": "Senior Executive"}],
                "metadata": {"jobDetailsUrl": "https://www.mycareersfuture.gov.sg/job/1"}},
               {"title": "Hidden", "salary": {"minimum": 1, "maximum": 2}, "metadata": {"isHideSalary": True, "jobDetailsUrl": "https://x"}}]
    store_postings(board.conn, {"id": board.cid, "name": "远山智能"}, [posting("2", title="Post-training Engineer", loc="Singapore")])
    jid = board.conn.execute("SELECT id FROM jobs WHERE external_id = '2'").fetchone()[0]
    look(board, web, Model()).job(jid)
    [ref] = research.on_page(board.conn, {"id": jid, "company_id": board.cid})["pay"]["refs"]
    assert (ref["company"], ref["pay"], ref["year"], ref["about"]) == ("Acme Singapore", "S$12,000–18,000/月", [76, 114], "5 年以上经验，Senior Executive")


# ---------- on the board ----------
def on_board(board, **prefs):
    db.save_preferences(board.conn, {**default_settings(), **prefs}, "test", board.uid)
    s = user_settings(board.conn, board.uid)
    rid = f"u{board.uid}-main"
    high = {rid: {"direction": 95, "skills": 92, "seniority": 90, "reputation": 60, "freedom": 60, "constraints": 95}}

    class Scores:
        def chat_json(self, **kw):
            return model_output(scores=high, bestResume=rid, directions=[], companyType="")

    score_pending(board.conn, Scores(), s, "m", user_id=board.uid)
    return s


def test_what_was_found_counts_in_the_score_and_a_low_freedom_folds_the_job_away(board):
    s = on_board(board, wlbMin="good")
    before = board_jobs(board.conn, board.uid)[0]
    rid = f"u{board.uid}-main"
    assert before["wlbLevel"] is None and before["wlbTag"] == "自由度 待核实" and before["scoresByResume"][rid]["total"] == 92
    research._keep(board.conn, "company_facts", board.cid, reputation={"score": 90, "summary": "", "points": []}, freedom={"score": 52, "summary": "", "points": []},
                   reviews_at=db.now_iso())
    refresh_filters(board.conn, s, board.uid)
    assert board_jobs(board.conn, board.uid) == []  # they only want good ones
    [job] = board_jobs(board.conn, board.uid, folded=True)  # the page still gets it, to say how many it folded
    assert job["wlbLevel"] == "warn" and job["wlbTag"] == "自由度 偏低" and not job["dailyCurated"]
    assert job["scoresByResume"][rid]["dims"]["reputation"] == 90 and job["scoresByResume"][rid]["total"] == 93
    assert board.conn.execute("SELECT filter_reason FROM user_jobs").fetchone()[0] == LOW_FREEDOM
    s["wlbMin"] = "any"
    refresh_filters(board.conn, s, board.uid)
    assert len(board_jobs(board.conn, board.uid)) == 1


def test_an_old_score_stands_for_both_until_it_is_made_again(board):
    on_board(board)
    rid = f"u{board.uid}-main"
    board.conn.execute("UPDATE scores SET dims = ?", (json.dumps({"direction": 90, "skills": 90, "seniority": 90, "companyWlb": 70, "constraints": 90}),))
    refresh_filters(board.conn, user_settings(board.conn, board.uid), board.uid)
    got = board_jobs(board.conn, board.uid)[0]["scoresByResume"][rid]
    assert got["dims"]["reputation"] == got["dims"]["freedom"] == 70 and got["total"] == 90


def test_the_rounds_look_into_what_is_on_a_board_and_nothing_else(board, monkeypatch):
    on_board(board)
    away = upsert_company(board.conn, {"name": "无人关注", "ats": "greenhouse", "ats_slug": "x"})
    store_postings(board.conn, {"id": away, "name": "无人关注"}, [posting("9", loc="Paris")])
    assert research.due(board.conn) == ([board.cid], [board.jid])
    web, model = Web(), Model()
    monkeypatch.setattr("app.net.web_client", lambda settings: web.http)
    monkeypatch.setattr(research, "GLMClient", lambda settings, conn: model)
    monkeypatch.setattr(research, "drawn", lambda *a: None)
    report = research.every_round(board.conn, board.settings)
    assert (report["companies"], report["jobs"], report["failed"], report["left"]) == (1, 1, [], 0)
    assert research.due(board.conn) == ([], [])
    assert board_jobs(board.conn, board.uid)[0]["scoresByResume"][f"u{board.uid}-main"]["dims"]["reputation"] == 81  # the board follows at once
    assert board.conn.execute("SELECT COUNT(*) FROM meta WHERE key LIKE 'looking:%'").fetchone()[0] == 0


def test_one_lookup_at_a_time_and_a_dead_ones_claim_runs_out(board):
    assert research._claim(board.conn, "c1") and not research._claim(board.conn, "c1") and research.looking(board.conn, 1, 5)
    board.conn.execute("UPDATE meta SET value = '2026-01-01T00:00:00+00:00' WHERE key = 'looking:c1'")
    assert not research.looking(board.conn, 1, 5) and research._claim(board.conn, "c1")
    research._release(board.conn, "c1")
    assert not research.looking(board.conn, 1, 5)


def test_opening_a_job_looks_it_up_and_shows_its_icon(board, monkeypatch):
    from fastapi.testclient import TestClient

    from app import api
    from app.auth import Throttle

    on_board(board)
    stranger = create_user(board.conn, "stranger", "stranger-password")
    monkeypatch.setenv("APP_DB", str(board.settings.db_path))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    monkeypatch.setattr(api, "throttle", Throttle())
    web, model = Web(), Model()
    monkeypatch.setattr("app.net.web_client", lambda settings: web.http)
    monkeypatch.setattr(research, "GLMClient", lambda settings, conn: model)
    monkeypatch.setattr(research, "drawn", lambda *a: None)
    submitted = []
    monkeypatch.setattr(research, "_pool", SimpleNamespace(submit=lambda work, key: submitted.append((work, key))))
    research._asked.clear()
    client = TestClient(api.app)
    client.post("/api/auth/login", json={"username": "owner", "password": "owner-password"})
    first = client.get(f"/api/jobs/job-{board.jid}/facts").json()
    assert first["looking"] is True and first["logo"] is None and first["analysis"]["moves"] is None
    assert client.get(f"/api/jobs/job-{board.jid}/facts").json()["looking"] is True and len(submitted) == 2  # asked again: not begun again
    for work, key in submitted:
        work(key)
    done = client.get(f"/api/jobs/job-{board.jid}/facts").json()
    assert done["looking"] is False and done["analysis"]["moves"][0]["source"] == "官网" and done["analysis"]["pay"]["refs"] == []
    icon = client.get(done["logo"])
    assert icon.status_code == 200 and icon.headers["content-type"] == "image/png" and "sandbox" in icon.headers["content-security-policy"]
    assert "max-age" in icon.headers["cache-control"] and client.get("/api/logos/999").status_code == 404
    # Someone else's job is nobody's business.
    client.post("/api/auth/login", json={"username": "stranger", "password": "stranger-password"})
    assert stranger and client.get(f"/api/jobs/job-{board.jid}/facts").status_code == 404


# ---------- in someone's own login ----------
def test_a_look_at_maimai_reads_what_people_say_and_has_it_summed_up(board, monkeypatch):
    from app import agent_run, logins
    from tests.test_agent import FakeBrowser

    on_board(board)
    assert research.to_read(board.conn, "maimai", board.uid) == []  # who it is comes first
    look(board, Web(), Model()).company(board.cid)
    [todo] = research.to_read(board.conn, "maimai", board.uid)
    assert todo["name"] == "远山智能" and research.to_read(board.conn, "linkedin", board.uid) == []  # its own site has news
    db.save_preferences(board.conn, default_settings(), "test", board.uid)
    logins.set_switches(board.conn, board.uid, {"脉脉": True})
    logins.save(board.conn, board.uid, "maimai", [{"name": "access_token", "value": "x", "domain": ".maimai.cn", "path": "/"}])
    monkeypatch.setattr(agent_run, "GLMClient", lambda s, c: Model())
    said = {"blocked": None}

    def site(url, listing):
        if "search_center" in url:
            assert "type=gossip" in url and "%E8%BF%9C%E5%B1%B1%E6%99%BA%E8%83%BD" in url
            return {"url": url, "blocked": said["blocked"], "length": 900, "cards": [{"url": url, "text": "远山智能员工\n双休，周三可以早走。\n3天前"}]}
        return {"url": url, "blocked": None, "length": 100, "cards": []}

    monkeypatch.setattr("app.config.Settings.site_proxies", {}, raising=False)
    settings = SimpleNamespace(**{**vars(board.settings), "score_model": "m", "site_proxies": {}})
    look_ = lambda: agent_run.run_site(board.conn, settings, "maimai", board.uid, browser=FakeBrowser(site), sleep=lambda s: None)  # noqa: E731
    result = look_()
    assert result["read"] == 1 and result["status"] == "nothing"
    kept = research.facts(board.conn, board.cid)
    assert kept["heard"]["maimai"]["said"] == ["远山智能员工 双休，周三可以早走。 3天前"] and research.company_due(kept) == ["reviews"]
    model = Model()
    look(board, Web(), model).company(board.cid)
    assert "脉脉职言" in model.prompts[-1][1] and "周三可以早走" in model.prompts[-1][1]
    assert research.to_read(board.conn, "maimai", board.uid) == []  # not again for a month
    board.conn.execute("UPDATE company_facts SET heard = NULL")
    said["blocked"] = "verify"
    assert look_()["status"] == "verify" and agent_run.get_state(board.conn, "maimai", board.uid)["risk"] == "verify"


def test_linkedin_posts_stand_in_for_a_site_without_news(board):
    on_board(board)
    look(board, Web(**{"https://www.yuanshan.example/news": "<p>空</p>"}), Model()).company(board.cid)
    [todo] = research.to_read(board.conn, "linkedin", board.uid)
    assert todo["slug"] == "yuanshan"
    number = int(datetime.now(timezone.utc).timestamp() * 1000) << 22
    posts = research.posts([{"url": f"https://www.linkedin.com/feed/update/urn:li:activity:{number}/",
                             "text": "Yuanshan\n31,234 followers\n1w • Edited\nWe are opening a research office in Singapore.\n123 reactions"},
                            {"url": "https://www.linkedin.com/company/yuanshan/", "text": "Jane Doe & 12 other connections work here"}])
    assert [(p["title"], p["date"]) for p in posts] == [("We are opening a research office in Singapore.", db.now_iso()[:10])]
    research.heard(board.conn, board.cid, "linkedin", posts=posts)
    look(board, Web(**{"https://www.yuanshan.example/news": "<p>空</p>"}), Model()).company(board.cid)
    [move] = research.facts(board.conn, board.cid)["moves"]
    assert move["source"] == "领英" and move["url"].startswith("https://www.linkedin.com/feed/update/")


# ---------- the server's Claude Code does the searching ----------
def answers(monkeypatch, asked=None, **by_purpose):
    """Claude Code, answering by what the question is about: {word in it: (answer, pages it saw, what they said)}."""
    from app import websearch

    def bridge(prompt):
        if asked is not None:
            asked.append(prompt)
        for word, (data, seen, read) in by_purpose.items():
            if word in prompt:
                return {"type": "done", "text": "好的。\n" + json.dumps(data, ensure_ascii=False), "seen": [{"title": "t", "url": u} for u in seen], "read": read}
        raise ValueError("API Error: quota")
    monkeypatch.setattr(websearch, "_bridge", bridge)


def test_claude_code_searches_and_may_only_name_pages_it_saw(board, monkeypatch):
    web, model, asked = Web(), Model(), []
    zhihu, lab = "https://www.zhihu.com/question/7?a=1&b=2", "https://www.1point3acres.com/bbs/thread-1.html"
    said = {"reputation": {"score": 78, "summary": "氛围好。", "points": [
                {"text": "技术氛围好", "from": ["https://www.zhihu.com/question/7?a=1&amp;b=2"]}, {"text": "没见过的网页", "from": ["https://made.up/1"]}]},
            "freedom": {"score": 66, "summary": "", "points": [{"text": "晚上八点后下班较多", "from": ["zhihu.com/question/7", lab, "M1"]}]}}
    answers(monkeypatch, asked, **{"公司风评": (said, [zhihu, lab], "")})
    look(board, web, model).company(board.cid)
    f = research.facts(board.conn, board.cid)
    assert f["reputation"] == {"score": None, "summary": "氛围好。", "points": [{"text": "技术氛围好", "from": [{"name": "知乎", "url": zhihu}]}]}
    assert [s["name"] for s in f["freedom"]["points"][0]["from"]] == ["知乎", "一亩三分地", "Blind"] and f["freedom"]["score"] == 66
    assert web.searches == [] and "company-reviews" not in [purpose for purpose, _ in model.prompts]  # nothing was paid for
    assert "大模型后训练算法工程师" in asked[-1] and "工作与生活平衡 4.2" in asked[-1]  # the team it hires for, and Blind's ratings
    row = board.conn.execute("SELECT model, ok, cost_cny FROM llm_calls WHERE purpose = 'company-reviews'").fetchone()
    assert tuple(row) == ("claude-code", 1, 0)


def test_when_claude_code_is_out_of_quota_the_paid_way_is_taken_for_a_while(board, monkeypatch):
    web, asked = Web(), []
    answers(monkeypatch, asked)
    look(board, web, Model()).company(board.cid)
    assert len(asked) == 1 and web.searches and research.facts(board.conn, board.cid)["reputation"]["score"] == 81
    look(board, web, Model()).job(board.jid)
    assert len(asked) == 1  # not asked again right away
    assert board.conn.execute("SELECT error FROM llm_calls WHERE model = 'claude-code'").fetchone()[0].endswith("quota")


def test_claude_code_finds_interviews_and_pay_that_stands_on_the_page(board, monkeypatch):
    pages = ["https://www.nowcoder.com/discuss/5", "https://www.liepin.com/job/9.shtml"]
    said = lambda pay: {"pay": [{"url": pages[1], "company": "示例科技", "title": "大模型后训练算法", "city": "北京", "pay": pay, "why": "同类"}],  # noqa: E731
                        "interview": {"summary": "四轮。", "points": [{"text": "四轮技术面", "from": [pages[0]]}]}}
    page = lambda: research.on_page(board.conn, {"id": board.jid, "company_id": board.cid})  # noqa: E731
    answers(monkeypatch, None, **{"可比岗位": (said("60-90K·15薪"), pages, "猎聘：大模型后训练算法 示例科技 60-90K·15薪")})
    look(board, Web(), Model()).job(board.jid)
    assert [(r["pay"], r["source"]) for r in page()["pay"]["refs"]] == [("60-90K·15薪", "猎聘")]
    assert page()["interview"]["points"][0]["from"] == [{"name": "牛客", "url": pages[0]}]
    answers(monkeypatch, None, **{"可比岗位": (said("80-120K·15薪"), pages, "猎聘：大模型后训练算法 示例科技 60-90K·15薪")})
    look(board, Web(), Model()).job(board.jid)
    assert page()["pay"]["refs"] == []


def test_news_from_a_search_is_the_companys_own_and_dated(board, monkeypatch):
    mine, manual = "https://www.yuanshan.example/news/2026/launch", "https://support.yuanshan.example/news/how-to"
    linkedin, press = "https://www.linkedin.com/posts/yuanshan_1", "https://paper.example/news/1"
    digest = "https://www.yuanshan.example/blog/2026/12/03/whats-new-in-security-december-2026"
    moves = [{"date": "2026-12-17", "text": "发布新模型", "url": mine}, {"date": "2026-12-18", "text": "使用说明更新", "url": manual},
             {"date": "2026-12-17", "text": "例行月报", "url": digest},
             {"date": "2026-12-10", "text": "设立新加坡研究院", "url": linkedin}, {"date": "2026-12-11", "text": "媒体的报道", "url": press},
             {"date": "2026-11-02", "text": "日期是猜的", "url": mine + "-2"}]
    answers(monkeypatch, None, **{"官方网站（yuanshan.example": ({"moves": moves}, [mine, manual, digest, linkedin, press, mine + "-2"], "December 17, 2026 … 2026年12月10日 … 2026-12-18 … 2026-12-11")})
    look(board, Web(**{"https://www.yuanshan.example/news": "<p>空</p>"}), Model()).company(board.cid)
    assert [(m["date"], m["text"], m["source"]) for m in research.facts(board.conn, board.cid)["moves"]] == [
        ("2026-12-17", "发布新模型", "官网"), ("2026-12-10", "设立新加坡研究院", "领英")]


def test_posts_and_addresses_that_only_lead_on_are_no_source(board):
    """2026-12-23: layoffs were put down to a picture post, and a report to a search engine's redirect."""
    post, leads_on, press = "https://www.instagram.com/p/DY7C", "https://www.google.com/goto?url=CAESYg", "https://www.36kr.com/p/1"
    assert not research.citable(post) and not research.citable(leads_on) and not research.citable("https://www.baidu.com/link?url=x") and not research.citable("")
    assert research.citable(press) and research.citable("https://about.google/news") and research.citable("https://www.google.com/about/careers") and research.citable("https://baike.baidu.com/item/x")
    found = websearch.Found({}, {u: "t" for u in (post, leads_on, press)}, "")
    out = research._review({"score": 70, "summary": "s", "points": [{"text": "只有图片帖", "from": [post]}, {"text": "有报道", "from": [leads_on, press]}]}, [], found)
    assert out["points"] == [{"text": "有报道", "from": [{"name": "36氪", "url": press}]}]
    # What was kept before the rule is shown by it too, under the sites' names as they are now.
    kept = {"score": 74, "summary": "s", "points": [{"text": "裁员", "from": [{"name": "instagram.com", "url": post}]}, {"text": "合约短", "from": [{"name": "github.com", "url": "https://github.com/a/b/issues/1"}]}]}
    research._keep(board.conn, "company_facts", board.cid, reputation=kept, freedom={"score": None, "summary": "s", "points": kept["points"][:1]})
    f = research.facts(board.conn, board.cid)
    assert f["reputation"]["points"] == [{"text": "合约短", "from": [{"name": "GitHub", "url": "https://github.com/a/b/issues/1"}]}] and f["reputation"]["score"] == 74
    assert f["freedom"] is None


def test_posts_on_maimai_are_read_without_their_posters_names(board):
    research.heard(board.conn, board.cid, "maimai", said=["发布者:产品经理·10年+.张小明 今年又裁了一轮", "发布者:远山（中国）员工 组内氛围好，不卷",
                                                          "发布者:山间的小鹿_Ab12 值得加入吗"], url="https://maimai.cn/x")
    assert research.facts(board.conn, board.cid)["heard"]["maimai"]["said"] == ["（产品经理·10年+）今年又裁了一轮", "（远山（中国）员工）组内氛围好，不卷", "值得加入吗"]


def test_an_address_that_leads_nowhere_is_no_site(board):
    """2026-12-23: a guessed address with the company's name in it was taken though no such site exists."""
    look(board, Web(**{"https://www.yuanshan.example": None}), Model()).company(board.cid)
    assert research.facts(board.conn, board.cid)["site"] is None

    class Refuses(Web):
        def __call__(self, request):
            return httpx.Response(403) if "yuanshan.example" in str(request.url) else super().__call__(request)

    board.conn.execute("DELETE FROM company_facts")
    look(board, Refuses(), Model()).company(board.cid)
    assert research.facts(board.conn, board.cid)["site"] == "https://www.yuanshan.example"  # there, but not for programs


def test_the_picture_beside_a_job_stands_in_where_a_company_has_no_icon(board):
    pic = "https://img.jobs.example/company-logo/77.png"
    web = Web(**{"https://www.yuanshan.example": None, pic: picture("#d97757")})
    research.offer_logo(board.conn, board.cid, pic)
    look(board, web, Model(company_site={"site": "", "names": []})).company(board.cid)
    assert research.picture(board.conn, board.cid)
    # One that several companies have is the job site's own: neither keeps it.
    other = upsert_company(board.conn, {"name": "Acme", "ats": "manual"})
    research.offer_logo(board.conn, other, pic)
    assert not research.facts(board.conn, other).get("heard") and not research.facts(board.conn, board.cid)["heard"]
