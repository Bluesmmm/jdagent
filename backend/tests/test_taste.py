"""推荐新公司 from what the companies on someone's list have in common, a batch at a time (app/taste.py)."""
import json
import re
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db, following, memory, taste
from app.auth import create_user, delete_account
from app.discovery import Discovery
from app.prefs import default_settings
from app.userprefs import save_resume, user_settings

LIST = ["Anthropic", "Sakana AI", "Mistral AI", "Citadel", "Jane Street", "Canva"]
TASTE = {"traits": ["有自己的模型或研究团队", "在东京或新加坡有团队", " "],
         "groups": [{"name": "前沿模型公司", "members": ["Anthropic", "sakana ai", "Made Up"], "alike": "自己训练大模型"},
                    {"name": "量化基金", "members": ["Citadel", "Jane Street", "Anthropic"], "alike": "用机器学习做交易"},
                    {"name": "没有成员的一类", "members": ["Nobody"]}]}


def jobs(*titles, where="Tokyo, Japan"):
    return {"jobs": [{"id": t, "title": t, "location": where, "isListed": True, "jobUrl": f"https://jobs.ashbyhq.com/x/{t}",
                      "descriptionPlain": "x"} for t in titles]}


class Model:
    """Answers with TASTE, then with the next prepared batch of names, and finds research jobs fitting; keeps what it
    was asked. Companies in `namesakes` have someone else's board."""

    def __init__(self, *batches, namesakes=()):
        self.asked, self.batches, self.namesakes, self.user_id = [], list(batches), namesakes, None

    def chat_json(self, *, purpose, model, messages, **kw):
        self.asked.append((purpose, messages[-1]["content"]))
        if purpose == "company-taste":
            return TASTE
        if purpose == "hide-reasons":
            return {"why": {}, "avoid": []}
        if purpose == "discover-titles":
            companies = re.findall(r"^\[(\d+)\] (.+?)：.*\n((?:\d+\. .*\n?)+)", messages[-1]["content"], re.M)
            return {"fit": {i: [int(line.split(".")[0]) for line in titles.splitlines() if "Research" in line] for i, _, titles in companies},
                    "other": [int(i) for i, name, _ in companies if name in self.namesakes]}
        names = self.batches.pop(0) if self.batches else []
        return {"companies": [{"name": n, "regions": ["日本"], "company_type": "模型公司", "why": f"像 Sakana AI：{n}",
                               "careers_url": f"https://jobs.ashbyhq.com/{n.lower()}"} for n in names]}

    def prompts(self, purpose):
        return [text for p, text in self.asked if p == purpose]


def web(boards):
    """Ashby boards by company, no search results, nothing else anywhere."""
    def handle(request):
        if request.url.host == "api.ashbyhq.com":
            board = boards.get(request.url.path.rsplit("/", 1)[-1])
            return httpx.Response(200, json=board) if board else httpx.Response(404, json={})
        return httpx.Response(200 if "web_search" in str(request.url) else 404, json={"search_result": []})
    return httpx.Client(transport=httpx.MockTransport(handle))


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    conn = db.connect(tmp_path / "t.db")
    owner = create_user(conn, "owner", "owner-password", admin=True)
    member = create_user(conn, "member", "member-password")
    for uid in (owner, member):
        save_resume(conn, uid, "resume")
        db.save_preferences(conn, {**default_settings(), "cities": {"日本": True}}, "test", uid)
    conn.executemany("INSERT INTO companies (name, company_type, origin, ats, active, created_at) VALUES (?, '模型公司', 'list', 'unmapped', 1, 'x')",
                     [(n,) for n in LIST])
    conn.commit()
    yield conn, owner, member
    taste._looking.clear(), taste._notes.clear()
    conn.close()


def find(conn, uid, model, http):
    return Discovery(conn, http, model, None, "glm-5.4", "glm-5.3-flash").run(user_settings(conn, uid), user_id=uid,
                                                                             profile={"summary": "做后训练的研究员", "keywords": []})


def test_each_batch_looks_for_one_kind_of_company_on_the_list_and_nothing_comes_twice(board):
    conn, owner, _ = board
    model = Model(["Alpha", "Ghost", "Dull"], ["Beta", "Alpha"], ["Gamma"])
    http = web({"alpha": jobs("Research Engineer, Post-training"), "beta": jobs("ML Researcher"), "gamma": jobs("Research Scientist"),
                "dull": jobs("Office Manager", "Sales Lead")})
    first = find(conn, owner, model, http)
    assert first["saved"] == ["Alpha", "Dull"] and first["theme"] == "前沿模型公司"  # nothing answers for Ghost; Dull comes
    rows = {r["name"]: (r["verified"], len(json.loads(r["evidence"]))) for r in conn.execute("SELECT * FROM company_suggestions")}
    assert rows == {"Alpha": (1, 1), "Dull": (0, 0)}  # last, and the page says it has nothing for them now
    summed = model.prompts("company-taste")
    assert len(summed) == 1 and all(n in summed[0] for n in LIST) and "做后训练的研究员" in summed[0]
    assert taste.saved(conn, owner)["traits"] == ["有自己的模型或研究团队", "在东京或新加坡有团队"]
    assert [g["members"] for g in taste.saved(conn, owner)["groups"]] == [["Anthropic", "Sakana AI"], ["Citadel", "Jane Street"]]

    alpha = conn.execute("SELECT id FROM company_suggestions WHERE name = 'Alpha'").fetchone()["id"]
    conn.execute("UPDATE company_suggestions SET status = 'dismissed', decided_at = 'x' WHERE id = ?", (alpha,))
    kept = memory.remember(conn, owner, "company", alpha)
    memory.explain(conn, owner, kept["id"], ["工作强度较大"], "周末也要上班", False)
    second = find(conn, owner, model, http)
    assert second["saved"] == ["Beta"] and second["theme"] == "量化基金"
    asked = model.prompts("discover-model")[1]
    assert "「量化基金」（用机器学习做交易）" in asked and "例子：Citadel、Jane Street" in asked
    assert "不感兴趣的公司（括号里是原因）：Alpha（工作强度较大；周末也要上班）" in asked and "有自己的模型或研究团队" in asked
    assert find(conn, owner, model, http)["theme"] == "前沿模型公司"  # and round again
    assert len(model.prompts("company-taste")) == 1  # the list is read again only once it has changed
    following.follow(conn, owner, ["New One", "New Two", "New Three"])
    find(conn, owner, model, http)
    assert "New Three" in model.prompts("company-taste")[1]


def test_a_find_of_twelve_makes_two_batches_and_the_page_says_what_was_found(board):
    conn, owner, _ = board
    names = [f"Lab{i}" for i in range(14)]
    boards = {n.lower(): jobs("Research Scientist") for n in names[:4]} | {n.lower(): jobs("Sales Lead") for n in names[4:14]}
    out = find(conn, owner, Model(names), web(boards))
    assert len(out["saved"]) == 12 and out["fitting"] == 4
    first, second = taste.waiting(conn, owner)
    page = taste.overview(conn, owner)
    assert [c["name"] for c in page["items"]] == names[:6] and [c["state"] for c in page["items"]] == ["fits"] * 4 + ["none"] * 2
    taste.put_aside(conn, owner, before=second)
    page = taste.overview(conn, owner)
    assert [c["name"] for c in page["items"]] == names[6:12] and page["theme"] == "前沿模型公司"
    assert taste.batches_today(conn, owner) == 2


def test_each_new_company_brings_its_own_icon(board):
    """From the site that calls itself by the company's name: never from a namesake's, nor from the hiring system's."""
    from app import api
    from app.discovery import draw_waiting
    from tests.test_company_site import picture

    conn, owner, _ = board
    sites = {"远山智能 Alpha": "https://alpha.example", "Beta": "https://careers.beta.example/jobs", "Gamma": "https://taken.example", "Delta": None}
    icon, seen = picture(96), []
    pages = {"www.alpha.example": "", "alpha.example": "<title>远山智能 - 首页</title>", "www.beta.example": "<title>Beta | Home</title>",
             "taken.example": "<title>Someone Else</title>", "jobs.ashbyhq.com": "<title>Delta Jobs</title>", "www.ashbyhq.com": "<title>Ashby</title>"}

    class Knows(Model):
        def chat_json(self, *, purpose, **kw):
            out = super().chat_json(purpose=purpose, **kw)
            for c in out.get("companies") or []:
                c.update({"site": sites[c["name"]]} if sites[c["name"]] else {}, careers_url=f"https://jobs.ashbyhq.com/{c['name'][-5:].strip().lower()}")
            return out

    def handle(request):
        host, path = request.url.host, request.url.path
        seen.append(host)
        if host == "api.ashbyhq.com":
            return httpx.Response(200, json=jobs("Research Scientist"))
        if pages.get(host) and path.endswith("icon.png"):
            return httpx.Response(200, content=icon, headers={"content-type": "image/png"})
        if pages.get(host):
            return httpx.Response(200, text=f'<link rel="apple-touch-icon" href="/icon.png">{pages[host]}')
        return httpx.Response(404, json={})

    http = httpx.Client(transport=httpx.MockTransport(handle))
    find(conn, owner, Knows(list(sites)), http)
    items = {c["name"]: c for c in taste.overview(conn, owner)["items"]}
    assert {n: bool(c["logo"]) for n, c in items.items()} == {"远山智能 Alpha": True, "Beta": True, "Gamma": False, "Delta": False}

    client, other = TestClient(api.app), TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": "owner", "password": "owner-password"}).status_code == 200
    assert other.post("/api/auth/login", json={"username": "member", "password": "member-password"}).status_code == 200
    drawn = client.get(items["Beta"]["logo"])
    assert drawn.status_code == 200 and drawn.content.startswith(b"\x89PNG") and "sandbox" in drawn.headers["content-security-policy"]
    assert other.get(items["Beta"]["logo"]).status_code == 404  # what is recommended to someone is theirs to know
    assert client.get(f"/api/company-suggestions/{items['Gamma']['id']}/logo").status_code == 404

    # The ones from before there were icons get theirs as the site starts, and are asked for once.
    conn.execute("UPDATE company_suggestions SET logo = NULL, logo_type = NULL, logo_at = NULL")
    conn.execute("UPDATE company_suggestions SET careers_url = 'https://careers.beta.example/jobs' WHERE name = 'Beta'")
    assert draw_waiting(conn, http) == 1 and seen
    seen.clear()
    assert draw_waiting(conn, http) == 1 and not seen


def test_a_namesakes_board_is_not_taken_for_the_companys(board):
    """Guessed by name, 月之暗面 (Moonshot AI) had the openings of a Moonshot that hires assembly technicians."""
    conn, owner, _ = board

    def handle(request):
        host, path = request.url.host, request.url.path
        if host == "api.ashbyhq.com" and path.endswith("/moonshotai"):
            return httpx.Response(200, json=jobs("Research Assembly Technician"))
        if host == "www.moonshot.example":
            return httpx.Response(200, text='<a href="/join-us">加入我们</a>' if path == "/" else "<p>我们在招人</p>")
        return httpx.Response(404, json={})

    class Named(Model):
        def chat_json(self, *, purpose, **kw):
            out = super().chat_json(purpose=purpose, **kw)
            for c in out.get("companies", []):
                c.update(careers_url="", site="https://www.moonshot.example")
            return out

    find(conn, owner, Named(["Moonshot AI"], namesakes=("Moonshot AI",)), httpx.Client(transport=httpx.MockTransport(handle)))
    [c] = taste.overview(conn, owner)["items"]
    assert c["state"] == "unread" and c["evidence"] == [] and c["careersUrl"] == "https://www.moonshot.example/join-us"


def test_when_one_kind_brings_nothing_the_batch_turns_to_the_next(board):
    conn, owner, _ = board
    out = find(conn, owner, Model([], ["Beta"]), web({"beta": jobs("Research Scientist")}))
    assert out["saved"] == ["Beta"] and out["theme"] == "量化基金"
    looks = [(r["theme"], bool(r["finished_at"])) for r in conn.execute("SELECT * FROM company_batches ORDER BY id")]
    assert looks == [("前沿模型公司", True), ("量化基金", True)]  # both are over, so neither is tried again first


def test_what_someone_ruled_out_in_settings_is_not_recommended(board):
    conn, owner, _ = board
    kinds = {"Alpha": "大厂", "Beta": "模型公司", "Shop": "电商", "Blocked": "模型公司"}

    class Typed(Model):
        def chat_json(self, *, purpose, **kw):
            out = super().chat_json(purpose=purpose, **kw)
            for c in out.get("companies", []):
                c["company_type"] = kinds[c["name"]]
            return out

    db.save_preferences(conn, {**user_settings(conn, owner), "companyTypes": {"模型公司": 3, "大厂": 1, "电商": 0},
                               "blocked": ["blocked"], "smallTeams": "hide"}, "test", owner)
    model = Typed(list(kinds))
    out = find(conn, owner, model, web({n.lower(): jobs("Research Scientist") for n in kinds}))
    assert out["saved"] == ["Beta", "Alpha"]  # the kind they put first comes first, 次要 after it
    assert "明确不考虑以下类型，不要推荐：电商、0–20 人的小型团队。" in model.prompts("discover-model")[0]


def test_everyone_gets_batches_from_their_own_list(board):
    conn, owner, member = board
    model = Model(["Anthropic", "Beta"])
    http = web({"anthropic": jobs("Research Scientist"), "beta": jobs("Research Scientist")})
    assert [c["name"] for c in taste.listed(conn, member)] == [] and len(taste.listed(conn, owner)) == len(LIST)
    out = find(conn, member, model, http)
    assert not model.prompts("company-taste") and out["theme"] is None  # nothing on the list yet: by field and region
    assert set(out["saved"]) == {"Anthropic", "Beta"}  # the owner's list isn't theirs
    following.follow(conn, member, ["Hilton", "Marriott", "Hyatt"])
    find(conn, member, model, http)
    assert "Hilton、Marriott、Hyatt" in model.prompts("company-taste")[0] and "Anthropic" not in model.prompts("company-taste")[0]
    assert delete_account(conn, member) and not conn.execute("SELECT 1 FROM company_tastes WHERE user_id = ?", (member,)).fetchone()


def test_a_company_already_read_for_someone_else_is_checked_without_asking_its_site(board):
    conn, owner, member = board
    cid = conn.execute("INSERT INTO companies (name, origin, ats, ats_slug, active, created_at) VALUES ('Sony', 'followed', 'workday', 's|wd1|S', 1, 'x')").lastrowid
    conn.execute("""INSERT INTO jobs (dedupe_key, company_id, source, external_id, title, city, country, apply_url, description, first_seen_at, last_seen_at, content_hash)
                    VALUES ('k', ?, 'workday', '1', 'Research Scientist', '东京', '日本', 'https://sony.example/1', 'd', 'x', 'x', 'h')""", (cid,))
    conn.commit()
    assert find(conn, owner, Model(["Sony"]), web({}))["saved"] == ["Sony"]
    row = conn.execute("SELECT * FROM company_suggestions").fetchone()
    assert (row["ats"], row["verified"]) == ("workday", 1) and json.loads(row["evidence"]) == [{"title": "Research Scientist", "url": "https://sony.example/1"}]


def test_the_page_goes_from_batch_to_batch(board, monkeypatch):
    from app import api

    conn, owner, _ = board
    http = web({n: jobs("Research Scientist") for n in ("alpha", "beta", "gamma")})
    model = Model(["Alpha", "Beta"], ["Gamma"])
    find(conn, owner, model, http), find(conn, owner, model, http)
    started = []
    monkeypatch.setattr(taste, "start", lambda settings, uid: started.append(uid) or taste._looking.update({uid: "正在分析公司名单"}))
    client = TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": "owner", "password": "owner-password"}).status_code == 200
    page = client.get("/api/company-suggestions").json()
    assert [c["name"] for c in page["items"]] == ["Alpha", "Beta"] and page["theme"] == "前沿模型公司" and page["alike"] == ["Anthropic", "Sakana AI"]
    assert page["listed"] == len(LIST) and page["traits"][0] == "有自己的模型或研究团队" and page["looking"] == ""
    assert json.loads(client.get("/data.js").text.split("window.DEMO_NEW_COMPANIES = ", 1)[1].split(";\n", 1)[0]) == page

    page = client.post("/api/company-suggestions/next").json()  # one is waiting: there at once
    assert [c["name"] for c in page["items"]] == ["Gamma"] and page["theme"] == "量化基金" and not started
    assert dict(conn.execute("SELECT name, status FROM company_suggestions").fetchall()) == {"Alpha": "passed", "Beta": "passed", "Gamma": "new"}
    page = client.post("/api/company-suggestions/next").json()  # none is: the old one stays while one is found
    assert [c["name"] for c in page["items"]] == ["Gamma"] and page["looking"] == "正在分析公司名单" and started == [owner]
    taste._looking.clear()
    monkeypatch.setattr(taste, "ADMIN_DAILY_BATCHES", 2)
    assert client.post("/api/company-suggestions/next").status_code == 429


def test_a_batch_found_in_the_background_takes_the_old_ones_place(board, monkeypatch):
    from app import llm, net
    from app.config import load_settings

    conn, owner, _ = board
    sites = {n: jobs("Research Scientist") for n in ("alpha", "beta")}
    model = Model(["Alpha"], ["Beta"])  # and nothing after that
    find(conn, owner, model, web(sites))
    go = threading.Event()
    monkeypatch.setattr(net, "web_client", lambda settings: go.wait(10) and web(sites))
    monkeypatch.setattr(llm, "for_user", lambda made, uid: model)

    def look():
        go.clear()
        assert taste.start(load_settings(), owner)
        assert not taste.start(load_settings(), owner)  # one at a time
        assert [c["name"] for c in taste.overview(conn, owner)["items"]] and taste.overview(conn, owner)["looking"]
        worker = next(t for t in threading.enumerate() if t.name == f"companies-{owner}")
        go.set()
        worker.join(10)
        page = taste.overview(conn, owner)
        return [c["name"] for c in page["items"]], page["note"], page["looking"]

    assert look() == (["Beta"], "", "")
    assert look() == (["Beta"], "暂未找到匹配的公司，请稍后重试", "")  # what was there stays, and the page says why


def test_a_look_that_a_restart_cut_off_begins_again_with_the_same_kind(board, monkeypatch):
    """On 2026-12-23 the first real one was lost to a deploy a minute before it would have been there."""
    from fastapi.testclient import TestClient as Client

    from app import api

    conn, owner, member = board
    http = web({"alpha": jobs("Research Scientist")})
    steps = []
    monkeypatch.setattr(taste, "step", lambda uid, text: steps.append(text))

    class Cut(Exception):
        """The container goes away while the careers pages are being checked."""

    monkeypatch.setattr(Discovery, "_find", lambda *a: (_ for _ in ()).throw(Cut()))
    with pytest.raises(Cut):
        find(conn, owner, Model(["Alpha"]), http)
    assert steps == ["正在检索与Anthropic、Sakana AI同类的公司", "正在核验招聘信息"]
    assert taste.group_for(conn, owner, taste.saved(conn, owner))["name"] == "前沿模型公司"  # that kind still has its turn
    old = "2026-01-01T00:00:00+00:00"
    conn.execute("INSERT INTO company_batches (user_id, created_at) VALUES (?, ?)", (member, old))  # long forgotten
    conn.commit()
    started = []
    monkeypatch.setattr(taste, "start", lambda settings, uid: started.append(uid) or True)
    with Client(api.app):
        assert started == [owner]
    with Client(api.app):
        assert started == [owner]  # tried again once, not at every restart
    monkeypatch.undo()
    assert find(conn, owner, Model(["Alpha"]), http)["theme"] == "前沿模型公司"
    assert not conn.execute("SELECT 1 FROM company_batches WHERE finished_at IS NULL").fetchone()


def test_a_look_that_had_brought_its_companies_is_not_made_again(board, monkeypatch):
    """Looks from before finished_at was kept have none, though their companies are there: another would cost again."""
    from app.config import load_settings

    conn, owner, member = board
    http = web({"alpha": jobs("Research Scientist")})
    assert find(conn, owner, Model(["Alpha"]), http)["saved"] == ["Alpha"]
    conn.execute("UPDATE company_batches SET finished_at = NULL, theme = NULL")
    assert taste.group_for(conn, owner, taste.saved(conn, owner))["name"] == "量化基金"  # its companies tell what it was about
    conn.execute("INSERT INTO company_batches (user_id, created_at) VALUES (?, ?)", (member, db.now_iso()))  # nothing yet
    conn.commit()
    started = []
    monkeypatch.setattr(taste, "start", lambda settings, uid: started.append(uid) or True)
    assert taste.resume(load_settings()) == [member] == started


def test_the_next_batch_is_looked_for_once_all_are_decided(board, monkeypatch):
    """User, 2026-12-23: 推荐新公司 stood empty above 岗位详情 after the last one was decided."""
    from app import api

    conn, owner, _ = board
    find(conn, owner, Model(["Alpha", "Beta"]), web({n: jobs("Research Scientist") for n in ("alpha", "beta")}))
    started = []
    monkeypatch.setattr(taste, "start", lambda settings, uid: started.append(uid) or True)
    client = TestClient(api.app)
    client.post("/api/auth/login", json={"username": "owner", "password": "owner-password"})
    ids = [c["id"] for c in client.get("/api/company-suggestions").json()["items"]]
    client.post(f"/api/company-suggestions/{ids[0]}/dismiss")
    assert started == []
    client.post(f"/api/company-suggestions/{ids[1]}/dismiss")
    assert started == [owner]
    monkeypatch.setattr(taste, "ADMIN_DAILY_BATCHES", 1)
    taste.keep_some(conn, None, {"id": owner, "role": "admin"})
    assert started == [owner]  # not past the day's limit


def test_a_stuck_look_expires_without_clobbering_a_newer_run(board, monkeypatch):
    from app import llm, net
    from app.config import load_settings

    conn, owner, _ = board
    now = [100.0]
    monkeypatch.setattr(taste.time, "monotonic", lambda: now[0])
    release = threading.Event()
    entered = threading.Event()
    calls = [0]

    def fake_client(settings):
        calls[0] += 1
        if calls[0] == 1:
            entered.set()
            release.wait(10)
            raise RuntimeError("late failure")
        return web({"beta": jobs("Research Scientist")})

    monkeypatch.setattr(net, "web_client", fake_client)
    monkeypatch.setattr(llm, "for_user", lambda made, uid: Model(["Beta"]))

    assert taste.start(load_settings(), owner)
    old_worker = next(t for t in threading.enumerate() if t.name == f"companies-{owner}")
    assert entered.wait(5)
    now[0] += taste.LOOK_TIMEOUT_SECONDS + 1
    page = taste.overview(conn, owner)
    assert page["looking"] == ""
    assert page["note"] == "获取超时，暂未获取到推荐结果，请稍后重试"

    # A new look starts cleanly while the timed-out worker is still exiting.
    assert taste.start(load_settings(), owner)
    new_worker = [t for t in threading.enumerate() if t.name == f"companies-{owner}" and t is not old_worker][0]
    release.set()
    old_worker.join(5)
    new_worker.join(5)
    page = taste.overview(conn, owner)
    assert [c["name"] for c in page["items"]] == ["Beta"]
    assert page["looking"] == "" and page["note"] == ""
