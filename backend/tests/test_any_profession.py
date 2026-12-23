"""The board for any profession: each account's own directions, company types, regions, salary unit and followed
companies — a chef in Shanghai and Singapore next to the first account's AI search."""
import json
import sqlite3
from datetime import date

import pytest

from app import db, following
from app.agent import plan, searches
from app.askme import apply_effect, clean_effect, describe_effect, new_settings
from app.auth import create_user
from app.normalize import normalize_city, regions_wanted
from app.pipeline import store_postings, upsert_company
from app.prefs import default_settings, effective_settings, floor_cny_year, post_filter, pre_filter
from app.userprefs import user_settings
from tests.test_pipeline import posting

CHEF = {"directions": {"中餐主厨": 3, "行政总厨": 2, "西餐": 0}, "companyTypes": {"国际酒店集团": 3, "连锁餐饮": 1},
        "cities": {"上海": True, "新加坡": True, "日本": True, "大阪": False}, "homeCountry": "中国", "needVisa": True,
        "salaryFloor": 6000, "salaryUnit": "SGD-month"}


def chef_settings(**extra) -> dict:
    s = effective_settings({**CHEF, **extra})
    s["sources"] = {**s["sources"], "官网": True}
    return s


COMPANY = {"name": "Raffles", "company_type": None, "company_size": None}


def job(city, country, **extra):
    return {"source": "greenhouse", "title": "Chinese Head Chef", "city": city, "country": country, "salary_raw": None,
            "description": "", **extra}


def test_regions_are_cities_or_whole_countries():
    s = chef_settings()
    assert pre_filter(job("上海", "中国"), COMPANY, s) is None
    assert pre_filter(job("北京", "中国"), COMPANY, s) == "不在目标城市"  # 上海 is wanted, not all of 中国
    assert pre_filter(job("东京", "日本"), COMPANY, s) is None  # 日本 is wanted as a whole …
    assert pre_filter(job("大阪", "日本"), COMPANY, s) == "不看大阪"  # … except 大阪
    assert pre_filter(job(None, None, location_raw="Fajara, The Gambia"), COMPANY, s) == "不在目标城市"
    for unsaid in (None, "", "Remote", "Remote / Worldwide", "远程办公"):  # not knowing where never hides a job
        assert pre_filter(job(None, None, location_raw=unsaid), COMPANY, s) is None
    anywhere = chef_settings(cities={})
    assert pre_filter(job(None, None), COMPANY, anywhere) is None  # no regions at all: anywhere


def test_the_salary_floor_is_in_their_own_unit():
    s = chef_settings()
    assert round(floor_cny_year(s)) == 38  # 6000 新币/月 ≈ 38 万元/年
    assert pre_filter(job("新加坡", "新加坡", salary_raw="S$4,000 - 5,000 per month"), COMPANY, s) == "低于薪资下限"
    assert pre_filter(job("新加坡", "新加坡", salary_raw="S$6,500 - 8,000 per month"), COMPANY, s) is None
    assert pre_filter(job("上海", "中国", salary_raw="25-35K·14薪"), COMPANY, s) is None  # ≈ 42–69 万元/年
    assert pre_filter(job("上海", "中国", salary_raw="8-12K"), COMPANY, s) == "低于薪资下限"
    assert pre_filter(job("上海", "中国", salary_raw="面议"), COMPANY, s) is None  # unknown pay stays


def test_visas_matter_outside_the_home_country_and_company_kinds_are_their_own():
    s = chef_settings()
    no_visa = {"directions": ["中餐主厨"], "visa": "no", "best_total": 90}
    assert post_filter(no_visa, job("新加坡", "新加坡"), s) == "不提供签证"
    assert post_filter(no_visa, job("上海", "中国"), s) is None  # home: no visa needed
    assert post_filter({**no_visa, "visa": "yes", "company_type": "连锁餐饮"}, job("新加坡", "新加坡"), s) is None
    assert post_filter({**no_visa, "visa": "yes", "directions": ["西餐"]}, job("新加坡", "新加坡"), s) == "不看的方向"
    s["companyTypes"]["连锁餐饮"] = 0
    assert post_filter({**no_visa, "visa": "yes", "company_type": "连锁餐饮"}, job("新加坡", "新加坡"), s) == "不看这类公司"


def test_the_sites_they_log_in_to_search_their_own_field_and_places():
    s = chef_settings()
    boss = searches("boss", s, date(2026, 12, 18), keywords=["中餐厨师", "Chinese Chef"])
    assert [x["label"] for x in boss] == ["中餐主厨", "行政总厨", "中餐厨师"]
    assert all("city=101020100" in x["url"] for x in boss)  # 上海
    linkedin = searches("linkedin", s, date(2026, 12, 18), keywords=["Chinese Chef", "Executive Chef"])
    assert sorted(x["label"] for x in linkedin) == ["新加坡", "日本"]  # outside mainland China
    assert "Chinese%20Chef" in linkedin[0]["url"] and "location=" in linkedin[0]["url"]
    # Only outside China: nothing to search on BOSS直聘 or 脉脉.
    abroad = chef_settings(cities={"新加坡": True})
    assert plan(abroad, date(2026, 12, 18))["sites"]["boss"]["searches"] == []
    assert plan(abroad, date(2026, 12, 18))["sites"]["maimai"]["searches"] == []


def test_collection_reads_where_anyone_wants_to_work(tmp_path):
    conn = db.connect(tmp_path / "c.db")
    first = create_user(conn, "owner", "owner-password", admin=True)
    chef = create_user(conn, "chef", "chef-password")
    db.save_preferences(conn, default_settings(), "AI", first)
    db.save_preferences(conn, {**default_settings(), **CHEF}, "厨师", chef)
    wanted = db.everyone_regions(conn)
    assert {"上海", "新加坡", "日本", "北京"} <= wanted and "大阪" not in wanted
    with regions_wanted(wanted):
        assert normalize_city("Shanghai, China") == "上海" and normalize_city("Paris") is None
    assert normalize_city("Shanghai, China") is None  # outside a collection: the first account's regions
    # A job in several places is placed where someone wants it.
    company = {"id": upsert_company(conn, {"name": "Raffles", "ats": "manual"}), "name": "Raffles"}
    with regions_wanted(wanted):
        store_postings(conn, company, [posting("1", loc="London; Singapore")])
    row = conn.execute("SELECT city, country FROM jobs").fetchone()
    assert (row["city"], row["country"]) == ("新加坡", "新加坡")


def test_ask_me_edits_their_own_lists(tmp_path):
    conn = db.connect(tmp_path / "a.db")
    uid = create_user(conn, "chef", "chef-password")
    db.save_preferences(conn, {**default_settings(), **CHEF}, "厨师", uid)
    user = {"id": uid, "username": "chef"}
    effect = clean_effect(conn, user, {
        "directions": {"甜品主厨": 2, "x" * 30: 3}, "directionsRemove": ["西餐"],
        "cities": {"Tokyo": True, "火星": True}, "citiesRemove": ["大阪"], "homeCountry": "新加坡",
        "salaryFloor": 7000, "salaryUnit": "SGD-month", "companiesAdd": ["Raffles Hotel", "Marina Bay Sands"]})
    assert effect["directions"] == {"甜品主厨": 2} and effect["directionsRemove"] == ["西餐"]
    assert effect["cities"] == {"东京": True} and effect["citiesRemove"] == ["大阪"] and effect["homeCountry"] == "新加坡"
    rows = describe_effect(conn, user, effect)
    assert ["甜品主厨", "", "可接受"] in rows and ["西餐", "不考虑", "移除"] in rows and ["东京", "", "纳入"] in rows
    assert ["薪资下限", "6,000 新币/月", "7,000 新币/月"] in rows and ["关注", "", "Raffles Hotel"] in rows
    after = new_settings(user_settings(conn, uid), effect)
    assert "西餐" not in after["directions"] and "大阪" not in after["cities"] and after["cities"]["东京"] is True
    result = apply_effect(conn, user, effect)
    assert result["follow"] is True
    assert following.names(conn, uid) == ["Raffles Hotel", "Marina Bay Sands"]
    s = user_settings(conn, uid)
    assert s["directions"]["甜品主厨"] == 2 and s["salaryFloor"] == 7000 and s["homeCountry"] == "新加坡"


class FakeFinder:
    def __init__(self, results=None, board=None):
        self.results, self.board, self.queries = results or {}, board, []

    def web_search(self, query):
        self.queries.append(query)
        return self.results.get(query, [])

    def resolve_board(self, name, careers_url, guess=True):
        self.boards_asked = getattr(self, "boards_asked", []) + [(careers_url, guess)]
        return self.board if (careers_url is None) == guess else None


def test_followed_companies_are_found_and_read(tmp_path):
    conn = db.connect(tmp_path / "f.db")
    a = create_user(conn, "cook-a", "a-password-1")
    b = create_user(conn, "cook-b", "b-password-1")
    upsert_company(conn, {"name": "Sea AI Lab", "careers_url": "https://job-boards.greenhouse.io/sail"})
    following.follow(conn, a, ["sea ai lab", "Raffles Hotel", "Nowhere Bistro", "  ", "Raffles Hotel"])
    following.follow(conn, b, ["Raffles Hotel"])
    finder = FakeFinder(results={"Raffles Hotel careers jobs": [
        {"url": "https://www.raffles.com/singapore/", "title": "Raffles Singapore"},
        {"url": "https://careers.smartrecruiters.com/RafflesHotel", "title": "Careers"}]})
    out = following.resolve(conn, finder)
    assert sorted(out["found"]) == ["Raffles Hotel", "Raffles Hotel", "sea ai lab"] and out["missing"] == ["Nowhere Bistro"]
    assert finder.queries.count("Raffles Hotel careers jobs") == 1  # two people, one look
    mine = {f["name"]: f for f in following.followed(conn, a)}
    assert mine["sea ai lab"]["status"] == "reading" and mine["sea ai lab"]["note"] == ""  # the same name, in other case
    assert mine["Raffles Hotel"]["status"] == "reading" and mine["Nowhere Bistro"]["status"] == "unsupported"
    raffles = conn.execute("SELECT ats, ats_slug, origin, active FROM companies WHERE name = 'Raffles Hotel'").fetchone()
    assert tuple(raffles) == ("smartrecruiters", "RafflesHotel", "followed", 1)
    # Not found: looked for again only after a week.
    assert following.resolve(conn, FakeFinder())["missing"] == []
    following.unfollow(conn, a, "nowhere bistro")
    assert [f["name"] for f in following.followed(conn, a)] == ["sea ai lab", "Raffles Hotel"]


def test_old_jobs_get_their_places_once(tmp_path):
    path = tmp_path / "old.db"
    conn = db.connect(path)
    company = {"id": upsert_company(conn, {"name": "Sakana", "ats": "manual"}), "name": "Sakana"}
    store_postings(conn, company, [posting("1", loc="Tokyo, Japan"), posting("2", loc="Somewhere")])
    conn.execute("UPDATE jobs SET city = '日本', country = NULL WHERE external_id = '1'")  # the old eight-region label
    conn.execute("DELETE FROM meta WHERE key = 'places_v1'")
    conn.commit()
    conn.close()
    conn = db.connect(path)
    rows = {r["external_id"]: (r["city"], r["country"]) for r in conn.execute("SELECT external_id, city, country FROM jobs")}
    assert rows == {"1": ("东京", "日本"), "2": (None, None)}


def test_old_suggestions_become_the_first_accounts(tmp_path):
    path = tmp_path / "s.db"
    raw = sqlite3.connect(path)
    raw.executescript("""CREATE TABLE company_suggestions (id INTEGER PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
        regions TEXT NOT NULL, company_type TEXT, why TEXT, evidence TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0,
        careers_url TEXT, ats TEXT, ats_slug TEXT, source TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new',
        created_at TEXT NOT NULL, decided_at TEXT);
        INSERT INTO company_suggestions (name, name_key, regions, evidence, source, created_at)
        VALUES ('Sakana AI', 'sakanaai', '["日本"]', '[]', 'model', 'x');""")
    raw.commit()
    raw.close()
    conn = db.connect(path)
    row = conn.execute("SELECT name, user_id FROM company_suggestions").fetchone()
    assert (row["name"], row["user_id"]) == ("Sakana AI", 1)
    conn.execute("""INSERT INTO company_suggestions (user_id, name, name_key, regions, evidence, source, created_at)
                    VALUES (2, 'Sakana AI', 'sakanaai', '[]', '[]', 'model', 'x')""")  # someone else may get it too
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("""INSERT INTO company_suggestions (user_id, name, name_key, regions, evidence, source, created_at)
                        VALUES (2, 'Sakana', 'sakanaai', '[]', '[]', 'model', 'x')""")
    assert json.loads(conn.execute("SELECT regions FROM company_suggestions WHERE user_id = 1").fetchone()[0]) == ["日本"]


def test_the_settings_page_saves_only_sound_values():
    from app.prefs import clean_input

    out = clean_input({"directions": {"中餐主厨": 3, "x" * 30: 2, "西餐": 7, "甜品": True}, "cities": {"Tokyo": True, "火星": True},
                       "companyTypes": "酒店", "salaryUnit": "SGD-month", "salaryFloor": 6000.0, "homeCountry": "Shanghai",
                       "smallTeams": "nope", "needVisa": True, "blocked": [" 外包 ", "外包", ""], "minScore": 99, "sources": {}})
    assert out == {"directions": {"中餐主厨": 3}, "cities": {"东京": True}, "salaryUnit": "SGD-month", "salaryFloor": 6000,
                   "homeCountry": "中国", "needVisa": True, "blocked": ["外包"]}
    assert clean_input({"salaryUnit": "BTC-year", "salaryFloor": -1, "homeCountry": "火星"}) == {}


def test_new_names_mean_scoring_again_and_low_scores_get_another_look(tmp_path):
    from app.pipeline import mark_for_rescoring, pending_count, refresh_filters, save_score, score_pending
    from app.prefs import new_names
    from app.userprefs import save_resume
    from tests.test_scoring import FakeLLM, model_output

    conn = db.connect(tmp_path / "r.db")
    uid = create_user(conn, "chef", "chef-password")
    db.save_preferences(conn, {**default_settings(), **CHEF, "salaryFloor": 0}, "厨师", uid)
    save_resume(conn, uid, "Head chef, 15 years of Cantonese cuisine.")
    company = {"id": upsert_company(conn, {"name": "Raffles", "ats": "manual"}), "name": "Raffles"}
    store_postings(conn, company, [posting("1", title="Pastry Chef", loc="Singapore"), posting("2", title="Chef", loc="Paris")])
    rid = f"u{uid}-main"
    low = {rid: {"direction": 40, "skills": 50, "seniority": 60, "reputation": 70, "freedom": 70, "constraints": 80}}
    llm = FakeLLM(model_output(scores=low, bestResume=rid, directions=[]))
    assert score_pending(conn, llm, user_settings(conn, uid), "m", user_id=uid)["scored"] == 1  # Paris isn't theirs
    assert refresh_filters(conn, user_settings(conn, uid), uid).get("低于 80 分") == 1
    assert pending_count(conn, user_settings(conn, uid), uid) == 0
    before = user_settings(conn, uid)
    after = {**before, "directions": {**before["directions"], "甜品主厨": 3}}
    assert new_names(before, after) and not new_names(after, {**after, "directions": {"中餐主厨": 1}})
    mark_for_rescoring(conn, uid)
    assert pending_count(conn, user_settings(conn, uid), uid) == 1  # folded only for its score: scored again
    high = {rid: {"direction": 95, "skills": 90, "seniority": 85, "reputation": 80, "freedom": 80, "constraints": 95}}
    llm = FakeLLM(model_output(scores=high, bestResume=rid, directions=[]))
    assert score_pending(conn, llm, after, "m", user_id=uid)["scored"] == 1
    assert refresh_filters(conn, after, uid).get("保留") == 1


def test_a_followed_company_keeps_what_the_list_says_about_it(tmp_path):
    conn = db.connect(tmp_path / "m.db")
    cid = upsert_company(conn, {"name": "Intel", "company_type": "芯片硬件", "company_size": "1000人或以上", "ats": "unmapped"})
    assert upsert_company(conn, {"name": "Intel", "careers_url": "https://intel.wd1.myworkdayjobs.com/External", "ats": "workday",
                                 "ats_slug": "intel|wd1|External", "origin": "followed"}, merge=True) == cid
    row = conn.execute("SELECT company_type, company_size, origin, ats, ats_slug FROM companies WHERE id = ?", (cid,)).fetchone()
    assert tuple(row) == ("芯片硬件", "1000人或以上", "list", "workday", "intel|wd1|External")
    # A board that can't be read never replaces one that can.
    upsert_company(conn, {"name": "Intel", "ats": "unmapped", "origin": "followed"}, merge=True)
    assert tuple(conn.execute("SELECT ats, ats_slug FROM companies WHERE id = ?", (cid,)).fetchone()) == ("workday", "intel|wd1|External")


def test_the_board_reads_where_its_people_want_to_work_and_nowhere_fixed(tmp_path):
    conn = db.connect(tmp_path / "w.db")
    assert db.everyone_regions(conn) == set()  # nobody yet: nowhere
    chef = create_user(conn, "chef", "chef-password")
    anywhere = create_user(conn, "nomad", "nomad-password")
    off = create_user(conn, "offish", "offish-password")
    db.save_preferences(conn, {**default_settings(), "cities": {"新加坡": True, "巴黎": True, "大阪": False}}, "厨师", chef)
    db.save_preferences(conn, {**default_settings(), "cities": {}, "homeCountry": "英国"}, "哪里都行", anywhere)
    db.save_preferences(conn, {**default_settings(), "cities": {"北京": False}}, "都关了", off)
    assert db.everyone_regions(conn) == {"新加坡", "巴黎", "英国", "中国"}  # 哪里都行: at least home
    conn.execute("UPDATE users SET status = 'pending' WHERE id IN (?, ?)", (anywhere, off))
    assert db.everyone_regions(conn) == {"新加坡", "巴黎"}


def test_job_sites_are_asked_about_the_wanted_places():
    from app.collectors import alibaba, amazon, apple, google, microsoft, morganstanley, smartrecruiters, workday
    from app.normalize import wanted_countries

    with regions_wanted({"上海", "东京", "新加坡", "巴黎"}):
        assert [c.label for c in wanted_countries()] == ["新加坡", "中国", "日本", "法国"]
        assert amazon.country_codes() == apple.country_codes() == ["SGP", "CHN", "JPN", "FRA"]
        assert smartrecruiters.countries() == ["sg", "cn", "jp", "fr"]
        assert google.regions() == ["Singapore", "China", "Japan", "France"]
        assert microsoft.regions() == ["Singapore, Singapore", "Shanghai, China", "Tokyo, Japan", "Paris, France"]
        assert morganstanley.regions() == ["Singapore", "Shanghai", "Tokyo", "Paris"]
        assert alibaba.wanted_keys() == (["上海"], ["Paris"], ["SINGAPORE", "JPN"], False)
        assert workday._holds_wanted("China") and workday._holds_wanted("PRC") and not workday._holds_wanted("Korea, Republic of")
    with regions_wanted({"中国", "香港"}):
        assert alibaba.wanted_keys() == ([], [], ["HKG"], True)
    with regions_wanted(set()):
        assert amazon.country_codes() == [] and google.regions() == []
        assert alibaba.fetch(None, None) == []  # nothing wanted: not a single request


def test_country_codes_place_jobs_only_in_capitals():
    from app.places import locate

    assert locate("SGP") == ("新加坡", "新加坡") and locate("Saitama, JPN") == ("日本", "日本")
    assert locate("Remote, US") == ("美国", "美国") and locate("Contact us") == (None, None)
    assert locate("Can work remotely") == (None, None)


def test_settings_saved_from_the_page_are_checked_and_new_names_rescore(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import api
    from app.auth import Throttle
    from app.userprefs import save_profile, save_resume

    monkeypatch.setenv("APP_DB", str(tmp_path / "p.db"))
    monkeypatch.setattr(api, "throttle", Throttle())
    started = []
    monkeypatch.setattr(api, "start_user_scoring", lambda settings, uid: started.append(uid) or True)
    conn = db.connect(tmp_path / "p.db")
    uid = create_user(conn, "chef", "chef-password")
    db.save_preferences(conn, {**default_settings(), **CHEF}, "厨师", uid)
    save_resume(conn, uid, "Head chef")
    save_profile(conn, uid, summary="厨师", onboarded=True)
    company = {"id": upsert_company(conn, {"name": "Raffles", "ats": "manual"}), "name": "Raffles"}
    store_postings(conn, company, [posting("1", title="Chef", loc="Singapore")])
    client = TestClient(api.app)
    client.post("/api/auth/login", json={"username": "chef", "password": "chef-password"})
    s = client.get("/api/me").json()["settings"]
    res = client.put("/api/preferences", json={"settings": {**s, "directions": {**s["directions"], "甜品主厨": 3},
                                                             "cities": {**s["cities"], "Paris": True, "火星": True}}}).json()
    assert res["renamed"] is True and res["rescore"] is True and started == [uid]
    saved = user_settings(conn, uid)
    assert saved["directions"]["甜品主厨"] == 3 and saved["cities"]["巴黎"] is True and "火星" not in saved["cities"]
    # A weight change alone: nothing to score again (the job is still waiting for its first score, though).
    res = client.put("/api/preferences", json={"settings": {**saved, "directions": {**saved["directions"], "甜品主厨": 1}}}).json()
    assert res["renamed"] is False
