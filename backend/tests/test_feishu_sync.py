import json

import pytest

from app import db
from app.feishu_sync import job_row, load_mappings, push_jobs, sync_companies
from app.pipeline import store_postings
from tests.test_pipeline import posting
from tests.test_scoring import FakeLLM, model_output


class FakeBase:
    def __init__(self, rows):
        self.rows = [{"record_id": f"r{i}", "fields": f} for i, f in enumerate(rows)]
        self.created = []

    def records(self, table_id):
        return list(self.rows)

    def create_records(self, table_id, rows):
        self.created += rows
        self.rows += [{"record_id": "new", "fields": r} for r in rows]
        return rows


MAPPINGS = {
    "openai": {"name": "OpenAI", "careers_url": "https://jobs.ashbyhq.com/openai", "ats": "ashby", "slug": "openai",
               "company_type": "模型公司", "company_size": "1000人或以上"},
    "sakana ai": {"name": "Sakana AI", "ats": "unsupported", "notes": "plain HTML page"},
}


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "f.db")
    yield c
    c.close()


def test_load_mappings_merges_seed_files(tmp_path):
    (tmp_path / "mapping_a.json").write_text(json.dumps([{"name": "OpenAI", "ats": "ashby", "slug": "x"}]), encoding="utf-8")
    (tmp_path / "mapping_b.json").write_text(json.dumps([{"name": "openai", "ats": "ashby", "slug": "openai"}]), encoding="utf-8")
    assert load_mappings(tmp_path)["openai"]["slug"] == "openai"


def test_sync_companies_uses_the_table_as_source_of_truth(conn):
    base = FakeBase([
        {"公司名称": [{"type": "text", "text": "OpenAI"}]},
        {"公司名称": "Sakana AI", "公司规模": "100-499人"},
        {"公司名称": "OpenAI", "岗位名称": "Applied AI Engineer"},  # an application row, same company
    ])
    conn.execute("INSERT INTO companies (name, origin, ats, active, created_at) VALUES ('Old Co', 'list', 'lever', 1, 'x')")
    conn.commit()
    result = sync_companies(conn, base, "tbl", MAPPINGS)
    assert result == {"listed": 2, "active": 2, "unmapped": ["Sakana AI"]}
    rows = {r["name"]: dict(r) for r in conn.execute("SELECT * FROM companies")}
    assert rows["OpenAI"]["ats"] == "ashby" and rows["OpenAI"]["ats_slug"] == "openai"
    assert rows["Sakana AI"]["ats"] == "unmapped" and rows["Sakana AI"]["company_size"] == "100-499人"
    assert rows["Old Co"]["active"] == 0


def test_push_jobs_writes_new_rows_once(conn):
    base = FakeBase([{"公司名称": "OpenAI"}])
    sync_companies(conn, base, "tbl", MAPPINGS)
    company = dict(conn.execute("SELECT * FROM companies WHERE name = 'OpenAI'").fetchone())
    conn.execute("INSERT INTO resumes (id, name, lang, text, placeholder, updated_at) VALUES ('cn','a','中文','x',1,'x'), ('en','b','EN','y',1,'x')")
    conn.commit()
    store_postings(conn, company, [posting("1", title="Applied AI Engineer", loc="Tokyo, Japan")])
    from app.pipeline import score_pending
    from app.prefs import default_settings

    score_pending(conn, FakeLLM(model_output()), default_settings(), "glm-5.3-flash")
    job_id = conn.execute("SELECT id FROM jobs").fetchone()["id"]

    assert push_jobs(conn, base, "tbl", [job_id]) == {"created": 1, "skipped": 0}
    row = base.created[0]
    assert row["公司名称"] == "OpenAI" and row["岗位名称"] == "Applied AI Engineer"
    assert row["国家地区"] == "日本" and row["公司规模"] == "1000人或以上" and row["行业"] == "互联网"
    assert row["投递链接"] == "https://x/1" and row["岗位要求"].startswith("【匹配判断】")
    assert "当前状态" not in row
    # Pushing again doesn't duplicate.
    assert push_jobs(conn, base, "tbl", [job_id]) == {"created": 0, "skipped": 1}


def test_job_row_leaves_out_values_the_table_does_not_offer(conn):
    fake = {"company_name": "X", "title": "T", "apply_url": None, "city": None, "company_size": "规模待核实",
            "company_type": "金融量化", "fit_summary": "", "description": "y" * 3000}
    row = job_row(fake)
    assert "国家地区" not in row and "公司规模" not in row and row["行业"] == "金融"
    assert len(row["岗位要求"]) <= 1502


# ---------- 关注: the first account's companies are kept in Feishu, and only there ----------
class Finder:
    """Knows the careers site of some companies; the ones in `partners` lead to someone else's."""

    def __init__(self, sites, partners=()):
        self.sites, self.partners, self.asked = sites, partners, []

    def is_theirs(self, name, board, page):
        return name not in self.partners

    def careers_urls(self, name):
        self.asked.append(name)
        return [self.sites[name]] if name in self.sites else []

    def web_search(self, query):
        return []

    def resolve_board(self, name, careers_url, guess=True):
        return None


@pytest.fixture
def people(tmp_path, monkeypatch):
    """The first account, a second admin, a member and the first one's Feishu table."""
    from fastapi.testclient import TestClient

    from app import api, following
    from app.auth import create_user

    for key, value in {"APP_DB": tmp_path / "p.db", "FEISHU_BASE_TOKEN": "t", "FEISHU_APP_TOKEN": "a", "FEISHU_TABLE_ID": "tbl"}.items():
        monkeypatch.setenv(key, str(value))
    conn = db.connect(tmp_path / "p.db")
    for name, admin in (("owner", True), ("second", True), ("member", False)):
        create_user(conn, name, name + "-password", admin=admin)
    base = FakeBase([{"公司名称": "OpenAI"}])
    sync_companies(conn, base, "tbl", MAPPINGS)
    for module in (api, following):
        monkeypatch.setattr(module, "feishu_from_settings", lambda settings, http, conn=None: (base, "tbl"))
    monkeypatch.setattr(following, "start_in_background", lambda settings, uid: True)

    def as_(name):
        client = TestClient(api.app)
        assert client.post("/api/auth/login", json={"username": name, "password": name + "-password"}).status_code == 200
        return client
    yield conn, base, as_
    conn.close()


def suggest(conn, uid, name, ats=None, slug=None):
    return conn.execute("""INSERT INTO company_suggestions (user_id, name, name_key, regions, company_type, evidence, ats, ats_slug, source, created_at)
                           VALUES (?, ?, ?, '[]', '金融量化', '[]', ?, ?, 'model', 'x')""", (uid, name, name.lower(), ats, slug)).lastrowid


def test_following_a_recommendation_puts_it_on_the_feishu_list_and_keeps_no_copy(people):
    conn, base, as_ = people
    owner = as_("owner")
    ids = [suggest(conn, 1, "Alpha", "ashby", "alpha"), suggest(conn, 1, "Beta")]
    conn.commit()
    assert [owner.post(f"/api/company-suggestions/{i}/accept").json()["feishu"] for i in ids] == [True, True]
    assert base.created == [{"公司名称": "Alpha", "行业": "金融"}, {"公司名称": "Beta", "行业": "金融"}]
    assert owner.get("/api/following").json() == []
    rows = {r["name"]: (r["origin"], r["ats"], r["active"]) for r in conn.execute("SELECT * FROM companies")}
    assert rows["Alpha"] == ("list", "ashby", 1) and rows["Beta"] == ("list", "unmapped", 1)
    assert json.loads(owner.get("/data.js").text.split("window.DEMO_USER = ", 1)[1].split(";\n", 1)[0])["feishuList"] == 3

    for name, uid in (("second", 2), ("member", 3)):  # that list is the first account's alone
        sid = suggest(conn, uid, "Gamma")
        conn.commit()
        assert as_(name).post(f"/api/company-suggestions/{sid}/accept").json()["feishu"] is False
        assert [f["name"] for f in as_(name).get("/api/following").json()] == ["Gamma"]
    assert len(base.created) == 2
    assert '"feishuList": null' in as_("member").get("/data.js").text


def test_companies_named_in_settings_go_to_feishu_and_wait_when_it_is_away(people, monkeypatch):
    from app import following
    from app.feishu import FeishuError

    conn, base, as_ = people
    owner = as_("owner")
    assert owner.post("/api/following", json={"name": "Alpha"}).json() == []
    assert base.created == [{"公司名称": "Alpha"}]  # nothing made up about its industry or size
    assert owner.post("/api/following", json={"name": "openai"}).json() == [] and len(base.created) == 1  # on it already

    def away(*args, **kw):
        raise FeishuError("expired")

    monkeypatch.setattr(following, "add_companies", away)
    assert [f["name"] for f in owner.post("/api/following", json={"name": "Beta"}).json()] == ["Beta"]  # kept, not lost
    monkeypatch.undo()
    sync_companies(conn, base, "tbl", MAPPINGS)
    assert base.created[-1] == {"公司名称": "Beta"} and following.names(conn, 1) == []


def test_a_row_deleted_in_feishu_takes_the_company_off_the_board(people):
    from app import following

    conn, base, _ = people
    cid = conn.execute("SELECT id FROM companies WHERE name = 'OpenAI'").fetchone()["id"]
    assert following.my_company_ids(conn, 1) == {cid}
    base.rows.clear()
    sync_companies(conn, base, "tbl", MAPPINGS)
    assert following.my_company_ids(conn, 1) == set()


def test_companies_followed_before_are_not_kept_twice_once_the_site_starts(people):
    from fastapi.testclient import TestClient

    from app import api, following

    conn, _, _ = people
    following.follow(conn, 1, ["openai", "Not On It", "Nowhere Ltd"])
    following.follow(conn, 3, ["OpenAI"])
    conn.execute("INSERT INTO companies (name, origin, ats, active, created_at) VALUES ('Nowhere Ltd', 'list', 'unmapped', 1, 'x')")
    looked = db.now_iso()
    conn.execute("UPDATE user_companies SET status = 'unsupported', checked_at = ? WHERE name = 'Nowhere Ltd'", (looked,))
    conn.commit()
    with TestClient(api.app):
        pass
    assert following.names(conn, 1) == ["Not On It"] and following.names(conn, 3) == ["OpenAI"]
    assert conn.execute("SELECT checked_at FROM companies WHERE name = 'Nowhere Ltd'").fetchone()["checked_at"] == looked  # not again at once


def test_a_company_typed_into_feishu_by_hand_is_looked_for(people):
    from app import following

    conn, base, _ = people
    base.rows += [{"record_id": "x", "fields": {"公司名称": n}} for n in ("Hand Typed", "Nowhere Ltd")]
    sync_companies(conn, base, "tbl", MAPPINGS)
    finder = Finder({"Hand Typed": "https://jobs.lever.co/handtyped"})
    assert following.resolve(conn, finder) == {"found": ["Hand Typed"], "missing": ["Nowhere Ltd"]}
    row = conn.execute("SELECT origin, ats, ats_slug FROM companies WHERE name = 'Hand Typed'").fetchone()
    assert tuple(row) == ("list", "lever", "handtyped")
    sync_companies(conn, base, "tbl", MAPPINGS)  # the next round keeps what was found
    assert conn.execute("SELECT ats FROM companies WHERE name = 'Hand Typed'").fetchone()["ats"] == "lever"
    assert following.resolve(conn, finder) == {"found": [], "missing": []}  # and doesn't ask about the other for a month
    conn.execute("UPDATE companies SET checked_at = '2026-01-01T00:00:00+00:00' WHERE name = 'Nowhere Ltd'")
    assert following.resolve(conn, finder)["missing"] == ["Nowhere Ltd"]
    assert following.resolve(conn, Finder({}), user_id=3) == {"found": [], "missing": []}  # not a member's business


def test_ask_me_adds_to_the_feishu_list_and_sends_people_there_to_remove(people):
    from app import askme

    conn, _, _ = people
    owner, member = (dict(conn.execute("SELECT * FROM users WHERE id = ?", (i,)).fetchone()) for i in (1, 3))
    told = askme.chat_system(conn, owner)
    assert "保存在用户的飞书名单中，共 1 家：OpenAI" in told and "在飞书名单中删除对应的行" in told
    assert "飞书名单" not in askme.chat_system(conn, member)
    assert askme.clean_effect(conn, owner, {"companiesRemove": ["OpenAI"]}) == {}  # a card for it would change nothing
    assert askme.preview(conn, owner, {"companiesAdd": ["Alpha"]}) == "这些公司将写入飞书名单，系统将检索其招聘页面并同步岗位"
    assert askme.preview(conn, member, {"companiesAdd": ["Alpha"]}) == "系统将检索这些公司的招聘页面并同步岗位"


def test_a_careers_page_that_leads_to_someone_elses_jobs_is_left_alone(people):
    """On 2026-12-23 a try gave an institute the jobs of the university its page links to."""
    from app import following

    conn, base, _ = people
    base.rows += [{"record_id": "x", "fields": {"公司名称": "Some Institute"}}]
    sync_companies(conn, base, "tbl", MAPPINGS)
    finder = Finder({"Some Institute": "https://uni.wd3.myworkdayjobs.com/Careers"}, partners=("Some Institute",))
    assert "Some Institute" in following.resolve(conn, finder)["missing"]
    assert conn.execute("SELECT ats FROM companies WHERE name = 'Some Institute'").fetchone()["ats"] == "unmapped"
