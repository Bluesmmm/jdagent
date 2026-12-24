"""Each account's own sources: its own list of companies (whose careers sites count for it), and the X bloggers it
follows (whose recommended openings only its board gets)."""
import json
from urllib.parse import quote

import httpx
import pytest
from fastapi.testclient import TestClient

from app import bloggers, db, following, interview
from app.auth import create_user
from app.config import load_settings
from app.pipeline import BLOGGER_KIND, refresh_filters, store_postings, upsert_company
from app.prefs import default_settings
from app.userprefs import save_resume, user_settings
from tests.test_pipeline import posting
from tests.test_scoring import FakeLLM

RealClient = httpx.Client  # the endpoint test swaps httpx.Client for the fake X below


def test_a_companys_own_careers_host_is_no_job_board():
    """talent.example.com is that company's, not talent.com; and what runs a platform hires on it too."""
    for url in ("https://www.linkedin.com/jobs", "https://sg.linkedin.com/company/x", "https://mp.weixin.qq.com/s/1", "https://jobs.zhaopin.com/1",
                "https://www.seek.com.au/job/1", "https://x.com/lab", "https://www.talent.com/view", "https://jobs.51job.com/1"):
        assert following.is_job_board(url), url
    for url in ("https://talent.yuanshan.example/", "https://x.yuanshan.example", "https://talent.baidu.com/", "https://hr.163.com/job", "https://monster-ai.example", None, ""):
        assert not following.is_job_board(url), url


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "o.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    monkeypatch.setenv("X_BEARER_TOKEN", "test-x")
    conn = db.connect(tmp_path / "o.db")
    owner = create_user(conn, "owner", "owner-password", admin=True)
    chef = create_user(conn, "chef", "chef-password")
    for uid in (owner, chef):
        save_resume(conn, uid, "resume")
        db.save_preferences(conn, {**default_settings(), "cities": {"新加坡": True}}, "test", uid)
    yield conn, owner, chef
    conn.close()


def visible(conn, uid):
    refresh_filters(conn, user_settings(conn, uid), uid)
    return {r["title"]: r["filter_reason"] for r in conn.execute(
        "SELECT j.title, u.filter_reason FROM user_jobs u JOIN jobs j ON j.id = u.job_id WHERE u.user_id = ?", (uid,))}


def test_careers_site_jobs_count_only_for_accounts_with_the_company_on_their_list(board):
    conn, owner, chef = board
    sail = upsert_company(conn, {"name": "Sea AI Lab", "ats": "greenhouse", "ats_slug": "sail"})  # the Feishu list
    raffles = upsert_company(conn, {"name": "Raffles Hotel", "ats": "smartrecruiters", "ats_slug": "Raffles",
                                    "origin": "followed"})
    store_postings(conn, {"id": sail, "name": "Sea AI Lab"}, [posting("a", title="RL Engineer", loc="Singapore")])
    store_postings(conn, {"id": raffles, "name": "Raffles Hotel"}, [posting("c", title="Chinese Head Chef", loc="Singapore")])
    conn.execute("INSERT INTO user_companies (user_id, name, company_id, status, created_at) VALUES (?, 'Raffles Hotel', ?, 'reading', 'x')",
                 (chef, raffles))
    assert visible(conn, owner) == {"RL Engineer": None, "Chinese Head Chef": "不在你的公司名单"}  # the list is the owner's
    assert visible(conn, chef) == {"RL Engineer": "不在你的公司名单", "Chinese Head Chef": None}
    # Nobody follows Raffles any more: it's no longer read. The Feishu list keeps its own switch.
    following.unfollow(conn, chef, "Raffles Hotel")
    following.refresh_active(conn)
    active = dict(conn.execute("SELECT name, active FROM companies").fetchall())
    assert active == {"Sea AI Lab": 1, "Raffles Hotel": 0}


def test_a_company_can_be_taken_off_the_list_whatever_is_in_its_name(board):
    """The page puts the name in the address. "/" arrives there as a plain slash, and until 2026-12-22 that matched no
    route: a lab named "… / …", picked from the recommendations, couldn't be removed."""
    from app import api

    conn, owner, chef = board
    names = ["示例大学研究中心（甲课题组 / 乙课题组）", "A/B Kitchen", "50% Off & Co?", "#1 Noodles", "/slash/"]
    assert following.follow(conn, chef, names) == names
    following.follow(conn, owner, names)
    client = TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": "chef", "password": "chef-password"}).status_code == 200
    for i, name in enumerate(names, 1):
        resp = client.delete(f"/api/following/{quote(name, safe='')}")  # what the page's encodeURIComponent makes of it
        assert resp.status_code == 200, name
        assert [f["name"] for f in resp.json()] == names[i:]
    assert following.names(conn, owner) == names  # everyone has a list of their own


def test_the_interview_recommends_companies_and_follows_the_ticked_ones(board):
    conn, owner, chef = board
    user = dict(conn.execute("SELECT * FROM users WHERE id = ?", (chef,)).fetchone())
    cid = interview.start(conn, user)
    st = interview.state(conn, chef)
    raw = {"summary": "厨师", "keywords": ["中餐主厨"], "concerns": [], "companies": ["Raffles Hotel"],
           "recommend": ["Marina Bay Sands", "raffles hotel", "Shangri-La Singapore", "Mandarin Oriental"],
           "settings": {"directions": {"中餐主厨": 3}, "cities": {"新加坡": True}}, "resume": "厨师"}
    draft = interview.clean_draft(raw, st)
    assert draft["companies"] == ["Raffles Hotel"]
    assert draft["recommended"] == ["Marina Bay Sands", "Shangri-La Singapore", "Mandarin Oriental"]  # named ones aren't again
    assert interview.draft_card(draft)["draft"]["recommended"] == draft["recommended"]
    st.update(step=len(interview.STEPS), draft=draft, conversation_id=cid)
    interview.save_state(conn, chef, st)
    interview.confirm(conn, user, picked=["Marina Bay Sands", "Mandarin Oriental", "Made Up Co"])
    assert following.names(conn, chef) == ["Raffles Hotel", "Marina Bay Sands", "Mandarin Oriental"]


# ---------- X 博主 ----------
POSTS = [
    {"id": "501", "author_id": "b1", "created_at": "2026-12-19T01:00:00.000Z",
     "text": "本周新加坡中餐岗位：Raffles Hotel 中餐主厨 https://t.co/1 ；Marina Bay Sands 点心师傅",
     "entities": {"urls": [{"expanded_url": "https://careers.raffles.com/chef-123"}]}},
    {"id": "502", "author_id": "b1", "created_at": "2026-12-19T02:00:00.000Z", "text": "今天的早茶真不错", "entities": {}},
]


def x_api(seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, dict(request.url.params)))
        path = request.url.path
        if path.startswith("/2/users/by/username/"):
            handle = path.rsplit("/", 1)[1]
            if handle == "nobody":
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"data": {"id": "b1", "username": "SGChefJobs", "name": "新加坡厨师招聘",
                                                      "description": "每天分享新加坡餐饮岗位", "public_metrics": {"followers_count": 3200}}})
        if path == "/2/users/b1/tweets":
            return httpx.Response(200, json={"data": POSTS, "meta": {"newest_id": "502"}})
        if path == "/2/tweets/search/recent":
            users = [{"id": "b1", "username": "SGChefJobs", "name": "新加坡厨师招聘", "description": "每天分享新加坡餐饮岗位",
                      "public_metrics": {"followers_count": 3200}},
                     {"id": "c1", "username": "RafflesCareers", "name": "Raffles Careers", "description": "Official",
                      "public_metrics": {"followers_count": 900}}]
            data = [{"id": "601", "author_id": "b1", "text": "中餐主厨 招聘：Raffles"}, {"id": "602", "author_id": "b1", "text": "点心 岗位"},
                    {"id": "603", "author_id": "c1", "text": "We're hiring chefs"}]
            return httpx.Response(200, json={"data": data, "includes": {"users": users}, "meta": {"newest_id": "603"}})
        return httpx.Response(404, json={})
    return RealClient(transport=httpx.MockTransport(handler))


def test_handles_are_read_the_way_people_write_them():
    assert bloggers.clean_handle("@SGChefJobs") == "sgchefjobs"
    assert bloggers.clean_handle("https://x.com/SGChefJobs/status/1") == "sgchefjobs"
    assert bloggers.clean_handle("not a handle!") is None and bloggers.clean_handle("") is None


def test_followed_bloggers_are_read_and_their_picks_reach_only_their_followers(board):
    conn, owner, chef = board
    from app.userprefs import set_sources

    set_sources(conn, {"X 直招": True})
    settings = load_settings()
    seen = []
    info = bloggers.lookup(x_api(seen), "test-x", "sgchefjobs")
    assert info["username"] == "sgchefjobs" and info["id"] == "b1"
    assert bloggers.lookup(x_api(seen), "test-x", "nobody") is None
    assert bloggers.follow(conn, chef, info) and not bloggers.follow(conn, chef, info)
    llm = FakeLLM({"posts": [
        {"i": 1, "jobs": [{"company": "Raffles Hotel", "title": "中餐主厨", "city": "新加坡", "apply_url": "https://careers.raffles.com/chef-123"},
                          {"company": "Marina Bay Sands", "title": "点心师傅", "city": "新加坡", "apply_url": "https://made-up.example.com"}]},
        {"i": 2, "jobs": []}]})
    summary = bloggers.read(conn, settings, x_api(seen), llm)
    assert summary["bloggers"] == 1 and summary["jobs"] == 2 and summary["new"] == 2
    rows = {r["external_id"]: r for r in conn.execute("SELECT * FROM jobs WHERE source = 'x'")}
    assert set(rows) == {"501-1", "501-2"}
    chef_job = rows["501-1"]
    assert chef_job["direct_kind"] == BLOGGER_KIND and chef_job["via"] == "sgchefjobs" and chef_job["city"] == "新加坡"
    assert chef_job["apply_url"] == "https://careers.raffles.com/chef-123" and rows["501-2"]["apply_url"].endswith("/status/501")
    assert visible(conn, chef)["中餐主厨"] is None and visible(conn, owner)["中餐主厨"] == "不是你关注的博主"
    # The next look starts after the newest post seen, and known posts aren't read again.
    seen.clear()
    bloggers.read(conn, settings, x_api(seen), FakeLLM({"posts": []}))
    assert [p for path, p in seen if path.endswith("/tweets")][0]["since_id"] == "502"
    assert bloggers.followed(conn, chef)[0]["jobs"] == 2
    bloggers.unfollow(conn, chef, "SGChefJobs")
    assert visible(conn, chef)["中餐主厨"] == "不是你关注的博主"


def test_bloggers_are_suggested_from_the_accounts_own_field(board):
    conn, owner, chef = board
    db.save_preferences(conn, {**default_settings(), "directions": {"中餐主厨": 3}, "cities": {"新加坡": True}}, "厨师", chef)
    llm = FakeLLM({"pick": [{"username": "@SGChefJobs", "why": "天天发新加坡餐饮岗位"}, {"username": "made_up", "why": "?"}]}, {"pick": []})
    seen = []
    out = bloggers.suggest(conn, load_settings(), x_api(seen), llm, chef)
    assert out["suggested"] == ["sgchefjobs"]
    queries = [p["query"] for path, p in seen if path.endswith("/search/recent")]
    assert any("中餐主厨" in q and "招聘" in q for q in queries)
    shown = llm.calls[0]["messages"][1]["content"]
    assert shown.index("@sgchefjobs") < shown.index("@rafflescareers")  # most posts first
    sug = bloggers.suggestions(conn, chef)
    assert [(s["username"], s["why"]) for s in sug] == [("sgchefjobs", "天天发新加坡餐饮岗位")]
    assert sug[0]["sampleUrl"] == "https://x.com/SGChefJobs/status/601"
    # Suggested once: not again, and 关注 makes it followed.
    assert bloggers.suggest(conn, load_settings(), x_api([]), FakeLLM({"pick": []}, {"pick": []}), chef)["suggested"] == []
    assert bloggers.decide(conn, chef, sug[0]["id"], True) == {"status": "followed"}
    assert [b["username"] for b in bloggers.followed(conn, chef)] == ["sgchefjobs"] and bloggers.suggestions(conn, chef) == []
    assert bloggers.decide(conn, owner, sug[0]["id"], True) is None  # someone else's suggestion


def test_blogger_endpoints(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import api
    from app.auth import Throttle

    monkeypatch.setenv("APP_DB", str(tmp_path / "e.db"))
    monkeypatch.setenv("X_BEARER_TOKEN", "test-x")
    monkeypatch.setattr(api, "throttle", Throttle())
    conn = db.connect(tmp_path / "e.db")
    create_user(conn, "chef", "chef-password")
    client = TestClient(api.app)
    client.post("/api/auth/login", json={"username": "chef", "password": "chef-password"})
    monkeypatch.setattr(httpx, "Client", lambda **kw: x_api([]))  # the endpoint's own look-up goes to the fake X
    assert client.post("/api/bloggers", json={"username": "bad handle!"}).status_code == 422
    assert client.post("/api/bloggers", json={"username": "@nobody"}).status_code == 404
    out = client.post("/api/bloggers", json={"username": "https://x.com/SGChefJobs"}).json()
    assert [b["username"] for b in out] == ["sgchefjobs"]
    assert client.get("/api/bloggers").json()["followed"][0]["name"] == "新加坡厨师招聘"
    assert client.delete("/api/bloggers/SGChefJobs").json() == []
    assert client.post("/api/blogger-suggestions/99/accept").status_code == 404


def test_blogger_batches_limits_timeout_and_next_endpoint(tmp_path, monkeypatch):
    import time
    from app import api
    from app.auth import Throttle

    monkeypatch.setenv("APP_DB", str(tmp_path / "b.db"))
    monkeypatch.setenv("X_BEARER_TOKEN", "test-x")
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    monkeypatch.setattr(api, "throttle", Throttle())
    conn = db.connect(tmp_path / "b.db")
    chef = create_user(conn, "chef", "chef-password")
    db.save_preferences(conn, {**default_settings(), "directions": {"中餐主厨": 3}, "cities": {"新加坡": True}}, "厨师", chef)
    # Two pre-seeded waiting batches: next switches to batch 2 and marks batch 1 as passed.
    for batch_id, username in ((1, "first_b"), (2, "second_b")):
        conn.execute("INSERT INTO blogger_batches (id, user_id, created_at, finished_at) VALUES (?, ?, ?, ?)",
                     (batch_id, chef, db.now_iso(), db.now_iso()))
        conn.execute("""INSERT INTO blogger_suggestions (user_id, username, x_user_id, name, description, followers, why,
                        sample_url, batch, created_at) VALUES (?, ?, ?, ?, 'desc', 1200, 'why', 'https://x.com/a/status/1', ?, ?)""",
                     (chef, username, f"u{batch_id}", username, batch_id, db.now_iso()))
    conn.commit()
    client = TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": "chef", "password": "chef-password"}).status_code == 200
    data = client.get("/api/bloggers").json()
    assert [b["username"] for b in data["suggestions"]] == ["first_b"]
    assert [b["username"] for b in data["pick"]["items"]] == ["first_b"]
    assert data["pick"]["xReady"] is True

    nxt = client.post("/api/blogger-suggestions/next").json()
    assert [b["username"] for b in nxt["items"]] == ["second_b"]
    status1 = conn.execute("SELECT status FROM blogger_suggestions WHERE username = 'first_b'").fetchone()["status"]
    assert status1 == "passed"

    # Daily limit blocks starting a new look when no waiting batch remains.
    conn.execute("UPDATE blogger_suggestions SET status = 'dismissed' WHERE username = 'second_b'")
    for _ in range(bloggers.MEMBER_DAILY_BATCHES):
        conn.execute("INSERT INTO blogger_batches (user_id, created_at, finished_at) VALUES (?, ?, ?)",
                     (chef, db.now_iso(), db.now_iso()))
    conn.commit()
    assert client.post("/api/blogger-suggestions/next").status_code == 429

    # Timeout clears stale looking state and exposes retry note.
    with bloggers._lock:
        bloggers._looking[chef] = "正在检索 X 帖子"
        bloggers._started[chef] = time.monotonic() - bloggers.LOOK_TIMEOUT_SECONDS - 1
    ov = bloggers.overview(conn, chef)
    assert ov["looking"] == "" and "超时" in ov["note"]

    # Emptying the last suggestion triggers keep_some when allowed.
    conn.execute("DELETE FROM blogger_batches WHERE user_id = ?", (chef,))
    conn.execute("INSERT INTO blogger_suggestions (user_id, username, x_user_id, name, status, batch, created_at) VALUES (?, 'last_b', 'ulast', 'Last', 'new', 10, ?)",
                 (chef, db.now_iso()))
    conn.commit()
    sid = conn.execute("SELECT id FROM blogger_suggestions WHERE username = 'last_b'").fetchone()["id"]
    started = []
    monkeypatch.setattr(bloggers, "start", lambda settings, uid: started.append(uid) or True)
    assert client.post(f"/api/blogger-suggestions/{sid}/dismiss").status_code == 200
    assert started == [chef]

    # Unconfigured X returns 503 on next.
    monkeypatch.delenv("X_BEARER_TOKEN", raising=False)
    assert client.post("/api/blogger-suggestions/next").status_code == 503
    conn.close()
