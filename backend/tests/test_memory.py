"""隐藏记录: what people hid is kept with its reason, and recommendations, scores, the agent and Ask Me go by it (app/memory.py)."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import db, logins, memory
from app.agent import pick
from app.askme import apply_effect, chat_system, clean_effect, describe_effect, preview
from app.auth import create_user, delete_account
from app.collectors import Posting
from app.discovery import Discovery
from app.names import by_agency, keys_of
from app.pipeline import prune_old_jobs, refresh_filters, score_pending, store_postings, upsert_company
from app.prefs import default_settings
from app.scoring import build_system_prompt
from app.userprefs import save_resume, user_settings
from tests.test_scoring import model_output


class Scorer:
    """Scores every job high for whoever asks; keeps the prompts it was given."""

    def __init__(self):
        self.asked = []

    def chat_json(self, *, purpose, model, messages, **kw):
        self.asked.append(messages[0]["content"] + "\n" + (messages[1]["content"] if len(messages) > 1 else ""))
        rid = messages[0]["content"].split("### 简历 ")[1].split("（")[0]
        high = {"direction": 95, "skills": 92, "seniority": 90, "reputation": 85, "freedom": 85, "constraints": 95}
        return model_output(scores={rid: high}, bestResume=rid, directions=[], companyType="")


class Judge:
    """Answers `hide-reasons`; keeps the prompts."""

    def __init__(self, why=None, avoid=()):
        self.why, self.avoid, self.asked = why or {}, list(avoid), []

    def chat_json(self, *, purpose, model, messages, **kw):
        assert purpose == "hide-reasons"
        self.asked.append(messages[-1]["content"])
        return {"why": self.why, "avoid": self.avoid}


@pytest.fixture
def board(tmp_path, monkeypatch):
    """Two accounts; the member's own board has jobs of several companies, all found through its login on BOSS直聘."""
    monkeypatch.setenv("APP_DB", str(tmp_path / "m.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    monkeypatch.setattr(memory, "start", lambda settings, uid, wait=0: started.append(uid))
    started: list[int] = []
    conn = db.connect(tmp_path / "m.db")
    create_user(conn, "owner", "owner-password", admin=True)
    uid = create_user(conn, "member", "member-password")
    save_resume(conn, uid, "做后训练的研究员")
    db.save_preferences(conn, {**default_settings(), "cities": {"北京": True}, "agencyFilter": False}, "test", uid)
    logins.set_switches(conn, uid, {"BOSS直聘": True})
    conn.execute("INSERT INTO profiles (user_id, summary, onboarded_at) VALUES (?, '做后训练的研究员', 'x')", (uid,))
    for company, titles in {"北京晨曦": ["算法工程师", "资深算法工程师"], "晨曦科技": ["研究员"], "远山智能（Yuanshan AI）": ["后训练工程师", "评测工程师"],
                            "某大型互联网公司": ["后训练专家"], "某知名上市公司": ["基模专家"]}.items():
        cid = upsert_company(conn, {"name": company, "ats": "manual"})
        store_postings(conn, dict(conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone()), [
            Posting(source="boss", external_id=f"{company}-{t}", title=t, url=f"https://www.zhipin.com/job_detail/{cid}{n}.html", location_raw="北京",
                    description="负责大模型后训练", salary_raw="40-70K·15薪") for n, t in enumerate(titles)], owner_id=uid)
    score_pending(conn, Scorer(), user_settings(conn, uid), "m", user_id=uid)
    yield conn, uid, started
    conn.close()
    memory._due.clear()


def jid(conn, title):
    return conn.execute("SELECT id FROM jobs WHERE title = ?", (title,)).fetchone()["id"]


def on_board(conn, uid):
    return {r["title"] for r in conn.execute("SELECT j.title FROM jobs j JOIN user_jobs u ON u.job_id = j.id WHERE u.user_id = ? AND u.filter_reason IS NULL", (uid,))}


def signed_in(name="member"):
    from app import api

    client = TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": name, "password": f"{name}-password"}).status_code == 200
    return client


def test_the_same_employer_under_two_spellings():
    same = lambda a, b: bool(keys_of(a) & keys_of(b))  # noqa: E731
    assert same("上海远山智能科技有限公司", "远山（Yuanshan AI）") and same("北京晨曦", "晨曦科技") and same("腾讯科技（深圳）有限公司", "腾讯")
    assert not same("上海人工智能实验室", "深圳人工智能实验室") and not same("南京大学", "清华大学") and not same("甲科技（深圳）", "乙科技（深圳）")
    assert not keys_of("某大型互联网公司") and not same("某大型互联网公司", "某大型互联网公司")  # may be anyone
    assert by_agency("某大型互联网公司") and by_agency("北京某中型人工智能公司（已完成A+轮融资）") and by_agency("上海某某人才顾问有限公司") and by_agency("Michael Page")
    assert not by_agency("Hudson River Trading") and not by_agency("Recruit Holdings") and not by_agency("南京大学")


def test_a_hidden_job_is_remembered_with_its_reason_when_the_job_is_long_gone(board):
    conn, uid, started = board
    client, job = signed_in(), jid(conn, "算法工程师")
    out = client.post(f"/api/jobs/job-{job}/actions", json={"kind": "hide", "on": True}).json()["hide"]
    assert (out["company"], out["title"], out["whole"], out["why"]) == ("北京晨曦", "算法工程师", False, "") and started == [uid]
    said = client.put(f"/api/hides/{out['id']}", json={"reasons": ["公司信息不明", "编造的理由"], "words": "  规模太小，  查不到资料 "}).json()
    assert said["hide"]["why"] == "公司信息不明；规模太小， 查不到资料" and not said["hide"]["guessed"] and said["board"] is False
    about = conn.execute("SELECT about FROM hides").fetchone()["about"]
    assert "北京" in about and "40-70K·15薪" in about and "匹配评分" in about

    conn.execute("UPDATE jobs SET posted_at = ?, first_seen_at = ?", (*[(datetime.now(timezone.utc) - timedelta(days=40)).isoformat()] * 2,))
    prune_old_jobs(conn)
    assert not conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job,)).fetchone()
    [item] = client.get("/api/hides").json()["items"]
    assert item["company"] == "北京晨曦" and item["title"] == "算法工程师" and item["why"].startswith("公司信息不明")
    page = json.loads(client.get("/data.js").text.split("window.DEMO_HIDES = ", 1)[1].split(";\n", 1)[0])
    assert page["items"] == [item] and "公司信息不明" in page["reasons"]["job"]


def test_a_company_hidden_twice_is_out_altogether_and_can_come_back(board):
    """A company whose job was hidden came back the same evening with another one."""
    conn, uid, _ = board
    client = signed_in()
    hide = lambda title: client.post(f"/api/jobs/job-{jid(conn, title)}/actions", json={"kind": "hide", "on": True}).json()["hide"]  # noqa: E731
    assert not hide("算法工程师")["whole"] and "研究员" in on_board(conn, uid)
    second = hide("资深算法工程师")
    assert second["whole"] and "研究员" not in on_board(conn, uid)  # another spelling of it too
    assert conn.execute("SELECT filter_reason FROM user_jobs WHERE user_id = ? AND job_id = ?", (uid, jid(conn, "研究员"))).fetchone()[0] == memory.OUT
    assert refresh_filters(conn, user_settings(conn, uid), uid)[memory.OUT] == 3
    [item] = client.get("/api/hides").json()["items"]
    assert item["jobs"] == 2 and item["whole"] and item["company"] == "北京晨曦"
    # Bringing one job back brings its company back; the other one stays hidden by itself.
    client.post(f"/api/jobs/job-{jid(conn, '算法工程师')}/actions", json={"kind": "hide", "on": False})
    assert "研究员" in on_board(conn, uid) and [i["jobs"] for i in client.get("/api/hides").json()["items"]] == [1]
    # Said outright, one is enough; and 恢复 in 设置 takes back all of it.
    left = client.get("/api/hides").json()["items"][0]["id"]
    assert client.put(f"/api/hides/{left}", json={"whole": True, "everywhere": True}).json()["board"] is True and "研究员" not in on_board(conn, uid)
    out = client.delete(f"/api/hides/{left}?everywhere=true").json()
    assert out["back"] == [{"kind": "job", "ref": jid(conn, "资深算法工程师")}] and "研究员" in on_board(conn, uid)
    assert not conn.execute("SELECT 1 FROM user_actions WHERE kind = 'hide'").fetchone() and client.get("/api/hides").json()["items"] == []


def test_when_only_the_jobs_were_wrong_the_company_stays(board):
    conn, uid, _ = board
    first = memory.remember(conn, uid, "job", jid(conn, "算法工程师"))
    memory.explain(conn, uid, first["id"], ["薪资不符合预期"], "", False)
    assert memory.for_scoring(conn, uid).startswith("他说明的原因：北京晨曦「算法工程师」（薪资不符合预期：北京，40-70K·15薪，")
    assert not memory.remember(conn, uid, "job", jid(conn, "资深算法工程师"))["whole"]
    # A company on the person's own list stays as well, however many of its jobs they hide.
    conn.execute("INSERT INTO user_companies (user_id, name, created_at) VALUES (?, '远山智能', 'x')", (uid,))
    for title in ("后训练工程师", "评测工程师"):
        assert not memory.remember(conn, uid, "job", jid(conn, title))["whole"]
    # And anonymous postings aren't one company, nor can "it" be ruled out.
    for title in ("后训练专家", "基模专家"):
        kept = memory.remember(conn, uid, "job", jid(conn, title))
        assert not kept["whole"] and kept["nameless"] and not memory.explain(conn, uid, kept["id"], [], "", True)["whole"]
    assert [i["company"] for i in memory.overview(conn, uid)["items"]] == ["某知名上市公司", "某大型互联网公司", "远山智能（Yuanshan AI）", "北京晨曦"]
    assert not memory.out_keys(conn, uid)


def test_recruiters_postings_go_with_the_switch(board):
    """过滤第三方猎头与中介 was shown in 设置 and did nothing."""
    conn, uid, _ = board
    assert {"后训练专家", "基模专家"} <= on_board(conn, uid)
    counts = refresh_filters(conn, {**user_settings(conn, uid), "agencyFilter": True}, uid)
    assert counts["猎头或匿名招聘"] == 2 and not {"后训练专家", "基模专家"} & on_board(conn, uid)


def test_the_model_says_why_where_the_person_did_not(board):
    conn, uid, _ = board
    said = memory.remember(conn, uid, "job", jid(conn, "算法工程师"))
    memory.explain(conn, uid, said["id"], ["公司信息不明"], "", False)
    memory.remember(conn, uid, "job", jid(conn, "后训练专家"))
    applied = memory.remember(conn, uid, "job", jid(conn, "评测工程师"))
    memory.explain(conn, uid, applied["id"], ["已投递或已了解"], "", False)
    judge = Judge({"1": "匿名发布，未注明公司名称。", "2": "不该写的"}, ["公开资料较少的小型公司", "短", "不注明公司名称的匿名招聘"])
    assert memory.understand(conn, judge, "big", "small", uid, "做后训练的研究员")
    [asked] = judge.asked
    assert "[1] 某大型互联网公司（未注明公司名称），岗位「后训练专家」" in asked and asked.count("【请判断】") == 2  # the rule names it once
    assert "他说明的原因：公司信息不明" in asked and "评测工程师" not in asked and "做后训练的研究员" in asked
    items = {i["title"]: i for i in memory.overview(conn, uid)["items"]}
    assert (items["后训练专家"]["why"], items["后训练专家"]["guessed"]) == ("匿名发布，未注明公司名称", True)
    assert (items["算法工程师"]["why"], items["算法工程师"]["guessed"]) == ("公司信息不明", False)
    assert memory.overview(conn, uid)["avoid"] == ["公开资料较少的小型公司", "不注明公司名称的匿名招聘"]
    assert not memory.understand(conn, judge, "big", "small", uid) and len(judge.asked) == 1  # nothing new

    # A conclusion taken out isn't drawn again; "?" is no reason to show.
    memory.refuse(conn, uid, "公开资料较少的小型公司")
    memory.remember(conn, uid, "job", jid(conn, "基模专家"))
    judge = Judge({"1": "?"}, ["公开资料较少的小型公司", "不注明公司名称的匿名招聘"])
    assert memory.understand(conn, judge, "big", "small", uid)
    assert "他已经否定、不要再写的：公开资料较少的小型公司" in judge.asked[0] and "以前归纳的是：不注明公司名称的匿名招聘" in judge.asked[0]
    page = memory.overview(conn, uid)
    assert page["avoid"] == ["不注明公司名称的匿名招聘"] and page["items"][0]["title"] == "基模专家" and page["items"][0]["why"] == ""
    assert not memory.understand(conn, judge, "big", "small", uid)  # asked once, no telling


def test_scores_recommendations_the_agent_and_ask_me_go_by_it(board):
    conn, uid, _ = board
    user = dict(conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone())
    for t in ("算法工程师", "资深算法工程师"):
        kept = memory.remember(conn, uid, "job", jid(conn, t))
    memory.explain(conn, uid, kept["id"], ["公司信息不明"], "规模太小", True)
    memory.remember(conn, uid, "job", jid(conn, "后训练专家"))
    memory.understand(conn, Judge({"1": "匿名发布"}, ["公开资料较少的小型公司"]), "big", "small", uid)

    told = memory.for_scoring(conn, uid)
    assert told == "共同特征：公开资料较少的小型公司（系统归纳）。他说明的原因：北京晨曦「资深算法工程师」（公司信息不明；规模太小）"  # not the guess
    llm = Scorer()
    conn.execute("UPDATE user_jobs SET scored_hash = NULL WHERE user_id = ?", (uid,))
    score_pending(conn, llm, user_settings(conn, uid), "m", user_id=uid)
    assert llm.asked and all(told in p and "扣 5–15 分" in p for p in llm.asked)
    assert "隐藏过的岗位与公司" not in build_system_prompt([{"id": "r", "lang": "中文", "text": "x"}], default_settings())  # nothing hidden, nothing said

    finding = memory.for_finding(conn, uid)
    assert finding.startswith("他不感兴趣的公司（括号里是原因）：某大型互联网公司（匿名发布，推测）、北京晨曦（公司信息不明；规模太小）。它们的共同特征：公开资料较少的小型公司。")
    names = [{"name": n, "regions": ["北京"], "pages": [{"title": "t", "url": "u"}]} for n in ("晨曦科技", "某头部云服务公司", "Randstad", "晨星智能")]
    finder = Discovery(conn, None, None, None, "", "")
    finder.check, finder.fitting = lambda c, regions: {**c, "openings": [], "read": False}, lambda *a: None
    found = finder._find(names, set(), user_settings(conn, uid), ["北京"], ["北京"], ["后训练"], "", None, memory.hidden_keys(conn, uid))
    assert [c["name"] for c in found] == ["晨星智能"]

    cards = [{"url": f"https://www.zhipin.com/job_detail/n{i}.html", "text": f"后训练\n40-70K\n{n}"} for i, n in enumerate(("晨曦科技", "晨星智能"))]
    assert pick(conn, None, "m", user_settings(conn, uid), "boss", cards, 10, user_id=uid)["open"] == ["https://www.zhipin.com/job_detail/n1.html"]

    system = chat_system(conn, user)
    assert "- 北京晨曦（岗位 资深算法工程师、算法工程师）：公司信息不明；规模太小；该公司的岗位均不再显示" in system
    assert "- 某大型互联网公司（岗位 后训练专家）：匿名发布（系统推测）" in system and "共同特征（系统归纳）：公开资料较少的小型公司" in system


def test_ask_me_hides_a_company_and_brings_it_back(board):
    conn, uid, _ = board
    user = dict(conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone())
    effect = clean_effect(conn, user, {"hideCompanies": ["远山智能"], "hideReason": "加班较多", "unhideCompanies": ["没隐藏过的公司"]})
    assert effect == {"hideCompanies": ["远山智能"], "hideReason": "加班较多"}
    assert describe_effect(conn, user, effect) == [["隐藏公司", "", "远山智能"], ["隐藏原因", "", "加班较多"]]
    assert preview(conn, user, effect) == "将隐藏该公司在看板上的 2 个岗位，后续也不再显示"
    apply_effect(conn, user, effect)
    assert not {"后训练工程师", "评测工程师"} & on_board(conn, uid)
    [item] = memory.overview(conn, uid)["items"]
    assert item["whole"] and item["why"] == "加班较多" and not item["jobs"] and not item["suggested"]
    effect = clean_effect(conn, user, {"unhideCompanies": ["远山智能（Yuanshan AI）"]})
    apply_effect(conn, user, effect)
    assert {"后训练工程师", "评测工程师"} <= on_board(conn, uid) and not memory.overview(conn, uid)["items"]
    apply_effect(conn, user, clean_effect(conn, user, {"hideJobs": [f"job-{jid(conn, '评测工程师')}"], "hideReason": "不做评测"}))
    assert memory.overview(conn, uid)["items"][0]["why"] == "不做评测"
    # Followed after all: nothing of it is hidden any more, the job by itself aside.
    from app import following

    following.follow(conn, uid, ["远山智能"])
    assert not memory.overview(conn, uid)["items"]


def test_a_company_turned_down_in_the_recommendations(board, monkeypatch):
    from app import taste

    monkeypatch.setattr(taste, "keep_some", lambda *a: None)
    conn, uid, started = board
    batch = conn.execute("INSERT INTO company_batches (user_id, created_at) VALUES (?, 'x')", (uid,)).lastrowid
    for name in ("晨星智能（Morningstar）", "暮云科技"):
        conn.execute("""INSERT INTO company_suggestions (user_id, name, name_key, regions, company_type, why, evidence, source, created_at, batch)
                        VALUES (?, ?, ?, '["北京"]', 'AI 应用', '主营智能客服', '[]', 'model', 'x', ?)""", (uid, name, name, batch))
    conn.commit()
    client = signed_in()
    ids = {c["name"]: c["id"] for c in client.get("/api/company-suggestions").json()["items"]}
    kept = client.post(f"/api/company-suggestions/{ids['暮云科技']}/dismiss").json()["hide"]
    assert (kept["kind"], kept["company"], kept["whole"]) == ("company", "暮云科技", False) and started == [uid]
    assert conn.execute("SELECT about FROM hides").fetchone()["about"] == "AI 应用，北京，主营智能客服"
    client.delete(f"/api/hides/{kept['id']}?undo=true")  # straight away: back on the page
    assert len(client.get("/api/company-suggestions").json()["items"]) == 2 and not client.get("/api/hides").json()["items"]
    kept = client.post(f"/api/company-suggestions/{ids['暮云科技']}/dismiss").json()["hide"]
    client.delete(f"/api/hides/{kept['id']}")  # later: it may be recommended again
    assert not conn.execute("SELECT 1 FROM company_suggestions WHERE id = ?", (ids["暮云科技"],)).fetchone()
    # Followed after having been hidden: it is wanted after all.
    memory.remember_name(conn, uid, "晨星智能")
    client.post(f"/api/company-suggestions/{ids['晨星智能（Morningstar）']}/accept")
    assert not client.get("/api/hides").json()["items"]


def test_what_was_hidden_before_there_was_a_memory_is_taken_in(board):
    conn, uid, _ = board
    recent_day = (datetime.now(timezone.utc) - timedelta(days=1)).date()
    older_day = recent_day - timedelta(days=1)
    for n, title in enumerate(("算法工程师", "资深算法工程师", "后训练专家")):
        conn.execute("INSERT INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, ?, 'hide', ?)", (uid, jid(conn, title), f"{recent_day.isoformat()}T0{n}:00:00+00:00"))
    conn.execute("""INSERT INTO company_suggestions (user_id, name, name_key, regions, evidence, source, status, created_at, decided_at)
                    VALUES (?, '暮云科技', 'k', '["北京"]', '[]', 'model', 'dismissed', 'x', ?)""", (uid, f"{older_day.isoformat()}T00:00:00+00:00"))
    conn.commit()
    assert memory.gather(conn) == [uid]
    page = memory.overview(conn, uid)
    assert [(i["company"], i["jobs"], i["whole"], i["at"][:10]) for i in page["items"]] == [
        ("某大型互联网公司", 1, False, recent_day.isoformat()), ("北京晨曦", 2, True, recent_day.isoformat()), ("暮云科技", 0, False, older_day.isoformat())]
    memory.understand(conn, Judge(), "big", "small", uid)
    assert memory.gather(conn) == [] and len(memory.overview(conn, uid)["items"]) == 3  # once


def test_as_the_site_starts_the_board_follows_at_once(board):
    from app.config import load_settings

    conn, uid, started = board
    for title in ("算法工程师", "资深算法工程师"):
        conn.execute("INSERT INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, ?, 'hide', 'x')", (uid, jid(conn, title)))
    conn.commit()
    assert "研究员" in on_board(conn, uid)
    memory.catch_up(load_settings(), wait=True)
    assert "研究员" not in on_board(conn, uid) and started == [uid]


def test_guesses_made_by_an_older_prompt_are_made_again_once(board):
    """2026-12-24: a company that names itself was guessed to be an anonymous posting."""
    conn, uid, _ = board
    for t in ("后训练工程师", "后训练专家"):
        memory.remember(conn, uid, "job", jid(conn, t))
    said = memory.remember(conn, uid, "job", jid(conn, "评测工程师"))
    memory.explain(conn, uid, said["id"], ["岗位方向不符"], "", False)
    conn.execute("UPDATE hides SET guess = '匿名发布，公司信息不明' WHERE reasons = '[]'")
    conn.execute("INSERT INTO hide_lessons (user_id, avoid, refused, based_on, version, created_at) VALUES (?, '[\"旧的特征\"]', '[]', 'x', 1, 'x')", (uid,))
    conn.commit()
    assert memory.gather(conn) == [uid]
    judge = Judge({"2": "匿名发布，未注明公司名称", "3": "公开资料较少"}, ["不注明公司名称的匿名招聘"])
    assert memory.understand(conn, judge, "big", "small", uid)
    [asked] = judge.asked
    assert "[2] 某大型互联网公司（未注明公司名称），岗位「后训练专家」" in asked and "[3] 远山智能（Yuanshan AI），岗位「后训练工程师」" in asked
    assert asked.count("【请判断】") == 3 and "只有标明「未注明公司名称」的才是匿名发布" in asked and "以前归纳的是：旧的特征" in asked  # two, and the rule
    assert {i["company"]: i["why"] for i in memory.overview(conn, uid)["items"]} == {"某大型互联网公司": "匿名发布，未注明公司名称", "远山智能（Yuanshan AI）": "岗位方向不符"}
    assert memory.lessons(conn, uid)["version"] == memory.GUESS_VERSION and memory.gather(conn) == []
    assert not memory.understand(conn, judge, "big", "small", uid) and len(judge.asked) == 1  # once


def test_icons_are_fetched_before_anything_is_written(board, monkeypatch):
    """2026-12-24: fetching them held the database for a minute as the site started, and what came after it gave up."""
    import sqlite3

    from app import discovery

    conn, uid, _ = board
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    for n in range(8):
        conn.execute("""INSERT INTO company_suggestions (user_id, name, name_key, regions, evidence, source, created_at)
                        VALUES (?, ?, ?, '[]', '[]', 'model', 'x')""", (uid, f"甲{n}", f"k{n}"))
    conn.commit()
    blocked = []

    def fetch(http, name, *urls):
        other = sqlite3.connect(path, timeout=0.2)
        try:
            other.execute("UPDATE users SET nickname = nickname WHERE id = ?", (uid,))
            other.commit()
        except sqlite3.OperationalError:
            blocked.append(name)
        finally:
            other.close()
        return (None, None)

    monkeypatch.setattr(discovery, "_icon", fetch)
    discovery.draw_waiting(conn, None)
    assert blocked == [] and conn.execute("SELECT COUNT(*) FROM company_suggestions WHERE logo_at IS NOT NULL").fetchone()[0] == 8


def test_a_conclusion_taken_out_while_the_model_thinks_stays_out(board):
    conn, uid, _ = board
    for t in ("算法工程师", "后训练专家"):
        memory.remember(conn, uid, "job", jid(conn, t))
    memory.understand(conn, Judge(avoid=["公开资料较少的小型公司", "不注明公司名称的匿名招聘"]), "big", "small", uid)
    memory.remember(conn, uid, "job", jid(conn, "基模专家"))

    class Slow(Judge):
        def chat_json(self, **kw):
            memory.refuse(conn, uid, "公开资料较少的小型公司")
            return super().chat_json(**kw)

    memory.understand(conn, Slow(avoid=["公开资料较少的小型公司", "不注明公司名称的匿名招聘"]), "big", "small", uid)
    assert memory.lessons(conn, uid)["avoid"] == ["不注明公司名称的匿名招聘"] and memory.lessons(conn, uid)["refused"] == ["公开资料较少的小型公司"]


def test_everyones_own(board):
    conn, uid, _ = board
    kept = memory.remember(conn, uid, "job", jid(conn, "算法工程师"))
    other = signed_in("owner")
    assert other.get("/api/hides").json()["items"] == []
    assert other.put(f"/api/hides/{kept['id']}", json={"whole": True}).status_code == 404
    assert other.delete(f"/api/hides/{kept['id']}").status_code == 404
    memory.understand(conn, Judge(avoid=["一二三四五"]), "big", "small", uid)
    assert delete_account(conn, uid)
    assert not conn.execute("SELECT (SELECT COUNT(*) FROM hides) + (SELECT COUNT(*) FROM hide_lessons)").fetchone()[0]


def test_for_finding_respects_max_chars_budget(board):
    conn, uid, _ = board
    long_words = "排" * memory.MAX_WORDS
    for i in range(25):
        conn.execute(
            """INSERT INTO hides (user_id, kind, ref, company, title, about, reasons, words, whole, created_at)
               VALUES (?, 'name', 0, ?, '', '', '["公司口碑或稳定性"]', ?, 1, ?)""",
            (uid, f"长隐藏公司{i:02d}", long_words, f"2026-12-{25 - i:02d}T00:00:00+00:00"),
        )
    conn.execute(
        """INSERT INTO hide_lessons (user_id, avoid, based_on, version, created_at)
           VALUES (?, ?, 'stamp', ?, '2026-12-25T00:00:00+00:00')""",
        (uid, json.dumps(["共同特征甲乙丙丁戊己庚"], ensure_ascii=False), memory.GUESS_VERSION),
    )
    conn.commit()
    text = memory.for_finding(conn, uid)
    assert len(text) <= memory.MAX_FINDING_CHARS
    assert text.startswith("他不感兴趣的公司（括号里是原因）：长隐藏公司00（")
    assert "长隐藏公司01（" in text
    assert "长隐藏公司24" not in text
    assert "它们的共同特征：共同特征甲乙丙丁戊己庚。" in text
    assert text.endswith("不要推荐这些公司，也不要推荐同样原因会被他排除的公司。")
