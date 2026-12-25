from __future__ import annotations

import json
import socket
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import agent, bloggers, board, custom_sources, db, memory, places, source_config, x_source
from app.auth import create_user
from app.config import load_settings
from app.prefs import default_settings


def _make_multiuser_app(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "app.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-glm-key")
    monkeypatch.setenv("X_BEARER_TOKEN", "env-x-secret-9999")
    monkeypatch.setenv("FEISHU_APP", "env-app-id")
    monkeypatch.setenv("FEISHU_BASE_TOKEN", "env-feishu-secret-8888")
    monkeypatch.setenv("FEISHU_TABLE", "env-table-id")
    from app import api

    conn = db.connect(tmp_path / "app.db")
    admin = create_user(conn, "adminuser", "a-long-admin-pass", admin=True)
    member = create_user(conn, "memberuser", "a-long-member-pass", admin=False)
    conn.close()

    admin_client = TestClient(api.app)
    assert admin_client.post("/api/auth/login", json={"username": "adminuser", "password": "a-long-admin-pass"}).status_code == 200
    member_client = TestClient(api.app)
    assert member_client.post("/api/auth/login", json={"username": "memberuser", "password": "a-long-member-pass"}).status_code == 200
    return admin_client, member_client, admin, member, tmp_path / "app.db", api


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


# ---------- 1. Verdict threshold > 85 migration ----------
def test_recompute_verdicts_v2_migration_and_idempotency(tmp_path):
    conn = db.connect(tmp_path / "v.db")
    user = create_user(conn, "u1", "a-long-password", admin=True)
    conn.execute("INSERT INTO companies (name, short_name, created_at) VALUES ('Acme', 'Acme', ?)", (_iso(datetime.now(timezone.utc)),))
    cid = conn.execute("SELECT id FROM companies WHERE name = 'Acme'").fetchone()["id"]
    now = _iso(datetime.now(timezone.utc))
    conn.execute(
        """INSERT INTO resumes (id, user_id, name, lang, text, placeholder, updated_at)
           VALUES ('r1', ?, '简历', '中文', 'AI', 0, ?)""",
        (user, now),
    )
    for jid, total, old_verdict in [(1, 85, "可试"), (2, 84, "主投"), (3, 78, "观望")]:
        conn.execute(
            """INSERT INTO jobs (id, dedupe_key, company_id, source, external_id, title, status, first_seen_at, last_seen_at, content_hash)
               VALUES (?, ?, ?, 'web', ?, ?, 'open', ?, ?, ?)""",
            (jid, f"dk-v-{jid}", cid, f"ext-{jid}", f"Role {jid}", now, now, f"ch-v-{jid}"),
        )
        conn.execute(
            """INSERT INTO scores (job_id, resume_id, dims, total, model, rubric_version, scored_at)
               VALUES (?, 'r1', '{}', ?, 'm', 'v1', ?)""",
            (jid, total, now),
        )
        conn.execute(
            """INSERT INTO insights (job_id, user_id, directions, verdict, model, scored_at)
               VALUES (?, ?, '[]', ?, 'm', ?)""",
            (jid, user, old_verdict, now),
        )
    # Remove meta marker to simulate pre-migration DB and run migration twice.
    conn.execute("DELETE FROM meta WHERE key = 'verdict_ge85_v1'")
    conn.commit()
    db._recompute_verdicts_v2(conn)
    verdicts = {r["job_id"]: r["verdict"] for r in conn.execute("SELECT job_id, verdict FROM insights ORDER BY job_id")}
    assert verdicts == {1: "主投", 2: "可试", 3: "可试"}

    # Mutate one row manually; second call must be a no-op because verdict_ge85_v1 is recorded.
    conn.execute("UPDATE insights SET verdict = '观望' WHERE job_id = 1")
    conn.commit()
    db._recompute_verdicts_v2(conn)
    assert conn.execute("SELECT verdict FROM insights WHERE job_id = 1").fetchone()["verdict"] == "观望"
    conn.close()


# ---------- 2. Hide retention (default 3 days, whole-company preserved) ----------
def test_expire_hidden_jobs_and_gather_and_retention_config(tmp_path):
    conn = db.connect(tmp_path / "h.db")
    user = create_user(conn, "u1", "a-long-password", admin=True)
    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
    conn.execute("INSERT INTO companies (name, short_name, created_at) VALUES ('CompA', 'CompA', ?)", (_iso(now),))
    cid = conn.execute("SELECT id FROM companies WHERE name = 'CompA'").fetchone()["id"]
    for jid in (1, 2, 3):
        conn.execute(
            """INSERT INTO jobs (id, dedupe_key, company_id, source, external_id, title, status, first_seen_at, last_seen_at, content_hash)
               VALUES (?, ?, ?, 'web', ?, ?, 'open', ?, ?, ?)""",
            (jid, f"dk-h-{jid}", cid, f"j-{jid}", f"Job {jid}", _iso(now), _iso(now), f"ch-h-{jid}"),
        )

    old_4d = _iso(now - timedelta(days=4))
    recent_2d = _iso(now - timedelta(days=2))
    old_10d = _iso(now - timedelta(days=10))

    # Single job hide (4d old -> expire), single job hide (2d old -> keep), whole job hide (10d old -> keep)
    conn.execute("INSERT INTO hides (user_id, kind, ref, company, company_id, title, created_at, whole) VALUES (?, 'job', 1, 'CompA', ?, 'Job 1', ?, 0)", (user, cid, old_4d))
    conn.execute("INSERT INTO hides (user_id, kind, ref, company, company_id, title, created_at, whole) VALUES (?, 'job', 2, 'CompA', ?, 'Job 2', ?, 0)", (user, cid, recent_2d))
    conn.execute("INSERT INTO hides (user_id, kind, ref, company, company_id, title, created_at, whole) VALUES (?, 'job', 3, 'CompA', ?, 'Job 3', ?, 1)", (user, cid, old_10d))
    # Company and name hides (10d old -> keep)
    conn.execute("INSERT INTO hides (user_id, kind, ref, company, title, created_at, whole) VALUES (?, 'company', 99, 'CompB', '', ?, 0)", (user, old_10d))
    conn.execute("INSERT INTO hides (user_id, kind, ref, company, title, created_at, whole) VALUES (?, 'name', 0, 'CompC', '', ?, 1)", (user, old_10d))
    # Matching user_actions
    conn.execute("INSERT INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, 1, 'hide', ?)", (user, old_4d))
    conn.execute("INSERT INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, 2, 'hide', ?)", (user, recent_2d))
    conn.execute("INSERT INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, 3, 'hide', ?)", (user, old_10d))
    conn.commit()

    deleted = memory.expire_hidden_jobs(conn, now=now)
    assert deleted == 1
    kept_hides = {(r["kind"], r["ref"]) for r in conn.execute("SELECT kind, ref FROM hides")}
    assert kept_hides == {("job", 2), ("job", 3), ("company", 99), ("name", 0)}
    kept_actions = {r["job_id"] for r in conn.execute("SELECT job_id FROM user_actions WHERE kind = 'hide'")}
    assert kept_actions == {2, 3}

    # Add an old raw user_action without a hides row; gather() must NOT re-import it.
    conn.execute("INSERT INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, 1, 'hide', ?)", (user, old_4d))
    conn.commit()
    memory.gather(conn)
    assert conn.execute("SELECT 1 FROM hides WHERE kind = 'job' AND ref = 1").fetchone() is None
    assert conn.execute("SELECT 1 FROM user_actions WHERE job_id = 1 AND kind = 'hide'").fetchone() is None

    # Respect platform_config.hideRetentionDays = 1 -> expires the 2-day hide too.
    conn.execute(
        "INSERT INTO meta (key, value) VALUES ('platform_config', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (json.dumps({"hideRetentionDays": 1}),),
    )
    conn.commit()
    assert memory.expire_hidden_jobs(conn, now=now) == 1
    assert conn.execute("SELECT 1 FROM hides WHERE kind = 'job' AND ref = 2").fetchone() is None
    assert conn.execute("SELECT 1 FROM hides WHERE kind = 'job' AND ref = 3").fetchone() is not None
    assert memory.overview(conn, user)["retentionDays"] == 1
    conn.close()


# ---------- 3. Dual-category X blogger suggestions ----------
class _FakeBloggerLLM:
    def __init__(self):
        self.calls = []

    def chat_json(self, purpose, model, messages):
        self.calls.append((purpose, messages[0]["content"]))
        if purpose == "x-bloggers-curator":
            return {"pick": [
                {"username": "ai_digest", "why": "定期汇总多家 AI 岗位"},
                {"username": "shared_handle", "why": "经常汇总岗位"},
            ]}
        if purpose == "x-bloggers-hiring":
            return {"pick": [
                {"username": "staff_lead", "why": "Staff 工程师直接招人"},
                {"username": "company_hr", "why": "公司 HR 活跃发布岗位"},
            ]}
        return {"pick": []}


def test_bloggers_dual_category_suggest_follow_and_decide(tmp_path, monkeypatch):
    conn = db.connect(tmp_path / "b.db")
    user = create_user(conn, "u1", "a-long-password", admin=True)
    db.save_preferences(conn, default_settings(), "init", user_id=user)
    monkeypatch.setenv("X_BEARER_TOKEN", "test-x-token")
    settings = load_settings()

    def fake_search(http, token, query, since_id, user_fields="", max_results=100):
        if "job alert" in query or "岗位 OR 招聘" in query:
            posts = [
                {"id": "101", "author_id": "u1", "text": "Weekly AI jobs digest"},
                {"id": "102", "author_id": "u2", "text": "Curated ML openings"},
            ]
            users = {
                "u1": {"id": "u1", "username": "ai_digest", "name": "AI Digest", "description": "Jobs", "public_metrics": {"followers_count": 5000}},
                "u2": {"id": "u2", "username": "shared_handle", "name": "Shared", "description": "Curator", "public_metrics": {"followers_count": 2000}},
            }
            return posts, users, "102"
        posts = [
            {"id": "201", "author_id": "u3", "text": "We're hiring for my post-training team"},
            {"id": "202", "author_id": "u4", "text": "Our company is hiring RL engineers"},
            {"id": "203", "author_id": "u2", "text": "Also hiring"},
        ]
        users = {
            "u3": {"id": "u3", "username": "staff_lead", "name": "Staff Lead", "description": "Staff ML", "public_metrics": {"followers_count": 1200}},
            "u4": {"id": "u4", "username": "company_hr", "name": "HR", "description": "Recruiting", "public_metrics": {"followers_count": 800}},
            "u2": {"id": "u2", "username": "shared_handle", "name": "Shared", "description": "Curator", "public_metrics": {"followers_count": 2000}},
        }
        return posts, users, "203"

    monkeypatch.setattr(x_source, "search", fake_search)
    llm = _FakeBloggerLLM()
    with httpx.Client() as http:
        res = bloggers.suggest(conn, settings, http, llm, user)

    assert res["saved"] == 4
    purposes = [c[0] for c in llm.calls]
    assert "x-bloggers-curator" in purposes and "x-bloggers-hiring" in purposes
    assert "行业汇总博主" in llm.calls[0][1]
    assert "活跃招聘的团队负责人 / Staff" in llm.calls[1][1] and "公司 HR" in llm.calls[1][1]

    items = bloggers.suggestions(conn, user, res["batch"])
    kinds = {it["username"]: it["kind"] for it in items}
    assert kinds == {
        "ai_digest": "curator",
        "shared_handle": "curator",
        "staff_lead": "hiring",
        "company_hr": "hiring",
    }

    # decide(accept=True) must preserve kind into user_bloggers
    staff_id = next(it["id"] for it in items if it["username"] == "staff_lead")
    curator_id = next(it["id"] for it in items if it["username"] == "ai_digest")
    assert bloggers.decide(conn, user, staff_id, True) == {"status": "followed"}
    assert bloggers.decide(conn, user, curator_id, True) == {"status": "followed"}

    # direct follow() preserves kind too
    assert bloggers.follow(conn, user, {"id": "u99", "username": "hr_manual", "name": "Manual HR", "description": "HR", "kind": "hiring"}) is True
    followed_kinds = {b["username"]: b["kind"] for b in bloggers.followed(conn, user)}
    assert followed_kinds == {"staff_lead": "hiring", "ai_digest": "curator", "hr_manual": "hiring"}
    conn.close()


# ---------- 4. Source config, platform config, companies CRUD & RBAC ----------
def test_source_config_platform_config_and_companies_api(tmp_path, monkeypatch):
    admin_c, member_c, admin, member, db_path, _api = _make_multiuser_app(tmp_path, monkeypatch)

    # GET /api/sources must remain a list[dict] and carry new metadata fields
    srcs = member_c.get("/api/sources").json()
    assert isinstance(srcs, list) and len(srcs) > 0
    assert all("schedule" in s and "pauseSeconds" in s and "configured" in s for s in srcs)

    # RBAC: member gets 403 on all /api/admin/* endpoints
    for method, path, body in [
        ("GET", "/api/admin/sources/web/config", None),
        ("PUT", "/api/admin/sources/x/config", {"maxPerQuery": 20}),
        ("GET", "/api/admin/companies", None),
        ("POST", "/api/admin/companies", {"name": "Blocked Co"}),
        ("GET", "/api/admin/platform-config", None),
        ("PUT", "/api/admin/platform-config", {"hideRetentionDays": 5}),
    ]:
        resp = member_c.request(method, path, json=body)
        assert resp.status_code == 403, (method, path, resp.status_code)

    # Wrong source keys return 404 on user vs admin routes
    assert member_c.get("/api/sources/web/config").status_code == 404
    assert member_c.put("/api/sources/x/config", json={"maxPerQuery": 50}).status_code == 404
    assert admin_c.get("/api/admin/sources/boss/config").status_code == 404
    assert admin_c.put("/api/admin/sources/maimai/config", json={"maimaiPages": 3}).status_code == 404

    # Per-user login source config affects agent.plan()
    r = member_c.put("/api/sources/boss/config", json={
        "keywords": ["大模型", "Agent"],
        "cities": ["上海"],
        "maxOpen": 6,
        "pauseSeconds": 60,
    })
    assert r.status_code == 200
    assert r.json()["maxOpen"] == 6 and r.json()["pauseSeconds"] == 60
    conn = db.connect(db_path)
    ov = {"boss": source_config.login_override(conn, member, "boss")}
    s = default_settings()
    s["sources"]["BOSS直聘"] = True
    planned = agent.plan(s, overrides=ov)
    assert planned["sites"]["boss"]["maxOpen"] == 6
    assert planned["sites"]["boss"]["pauseSeconds"] == 60
    # Other user is unaffected
    assert source_config.login_override(conn, admin, "boss") == {}

    # Shared X config affects everyones_queries()
    assert admin_c.put("/api/admin/sources/x/config", json={
        "maxPerQuery": 25,
        "intervalHours": 12,
        "includeHiringEn": False,
        "includeHiringCn": True,
        "extraQueries": ['"post-training" hiring -is:retweet'],
    }).status_code == 200
    x_cfg = source_config.effective_x_config(conn, load_settings())
    assert x_cfg["maxPerQuery"] == 25 and x_cfg["includeHiringEn"] is False
    qs = x_source.everyones_queries(conn, x_cfg=x_cfg)
    assert any('"post-training" hiring -is:retweet' == q["query"] for q in qs)

    # Platform config: secrets masked, never plaintext, empty keeps DB, clear reverts to env
    pc = admin_c.get("/api/admin/platform-config").json()
    assert "env-x-secret-9999" not in json.dumps(pc)
    assert "env-feishu-secret-8888" not in json.dumps(pc)
    assert pc["secrets"]["xBearerToken"] == {"configured": True, "source": "env", "masked": "••••9999"}
    assert pc["secrets"]["feishuToken"] == {"configured": True, "source": "env", "masked": "••••8888"}

    pc2 = admin_c.put("/api/admin/platform-config", json={
        "feishuApp": "db-app",
        "feishuTable": "db-table",
        "feishuToken": "db-feishu-secret-1234",
        "xBearerToken": "db-x-secret-5678",
        "hideRetentionDays": 5,
        "jobMaxAgeDays": 14,
    }).json()
    assert "db-feishu-secret-1234" not in json.dumps(pc2)
    assert "db-x-secret-5678" not in json.dumps(pc2)
    assert pc2["secrets"]["feishuToken"] == {"configured": True, "source": "db", "masked": "••••1234"}
    assert pc2["secrets"]["xBearerToken"] == {"configured": True, "source": "db", "masked": "••••5678"}
    assert source_config.effective_feishu(conn, load_settings()) == ("db-app", "db-feishu-secret-1234", "db-table")
    assert source_config.effective_x_token(conn, load_settings()) == "db-x-secret-5678"

    # Empty string MUST preserve existing DB secret
    pc3 = admin_c.put("/api/admin/platform-config", json={"feishuToken": "", "xBearerToken": ""}).json()
    assert pc3["secrets"]["feishuToken"]["masked"] == "••••1234"
    assert pc3["secrets"]["xBearerToken"]["masked"] == "••••5678"

    # Explicit clear reverts to env fallback
    pc4 = admin_c.put("/api/admin/platform-config", json={"clearFeishuToken": True, "clearXBearerToken": True}).json()
    assert pc4["secrets"]["feishuToken"] == {"configured": True, "source": "env", "masked": "••••8888"}
    assert pc4["secrets"]["xBearerToken"] == {"configured": True, "source": "env", "masked": "••••9999"}
    assert source_config.effective_x_token(conn, load_settings()) == "env-x-secret-9999"

    # Companies CRUD + delete-deactivates-when-referenced
    c1 = admin_c.post("/api/admin/companies", json={
        "name": "Example Lab",
        "shortName": "Example",
        "companyType": "模型公司",
        "careersUrl": "https://job-boards.greenhouse.io/examplelab",
    })
    assert c1.status_code == 200 and c1.json()["ats"] == "greenhouse"
    c1_id = c1.json()["id"]
    assert admin_c.post("/api/admin/companies", json={"name": "BadLocal", "careersUrl": "http://127.0.0.1/jobs"}).status_code == 422
    patched = admin_c.patch(f"/api/admin/companies/{c1_id}", json={"shortName": "ExLab"})
    assert patched.status_code == 200 and patched.json()["shortName"] == "ExLab"
    # Unreferenced -> actually deleted
    assert admin_c.delete(f"/api/admin/companies/{c1_id}").json()["deleted"] is True

    # Referenced by a job -> deactivated instead of deleted
    c2_id = admin_c.post("/api/admin/companies", json={"name": "Ref Co", "careersUrl": "https://example.com/careers"}).json()["id"]
    conn.execute(
        "INSERT INTO jobs (dedupe_key, company_id, source, external_id, title, status, first_seen_at, last_seen_at, content_hash) VALUES ('dk-r1', ?, 'web', 'r1', 'ML Eng', 'open', ?, ?, 'ch-r1')",
        (c2_id, _iso(datetime.now(timezone.utc)), _iso(datetime.now(timezone.utc))),
    )
    conn.commit()
    d = admin_c.delete(f"/api/admin/companies/{c2_id}").json()
    assert d["deleted"] is False and d["deactivated"] is True
    assert conn.execute("SELECT active FROM companies WHERE id = ?", (c2_id,)).fetchone()["active"] == 0
    conn.close()


# ---------- 5. Custom sources: SSRF, parsers, owner isolation ----------
@pytest.mark.parametrize("bad_url", [
    "http://127.0.0.1/jobs",
    "http://localhost:8000/jobs",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.1/internal",
    "http://192.168.1.10/api",
    "file:///etc/passwd",
    "ftp://example.com/feed.xml",
])
def test_custom_source_ssrf_blocks_bad_urls(bad_url):
    with pytest.raises(custom_sources.CustomSourceError):
        custom_sources.validate_public_url(bad_url, resolve_dns=False)


def test_custom_source_ssrf_blocks_private_dns_and_redirect(monkeypatch):
    def fake_getaddrinfo(host, port, type=0):
        if host == "evil.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(custom_sources.CustomSourceError):
        custom_sources.validate_public_url("https://evil.example.com/feed", resolve_dns=True)

    # Redirect hop to metadata IP must be blocked
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example.com":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, text="should-not-reach")

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(custom_sources.CustomSourceError):
            custom_sources.fetch_safe(http, "https://public.example.com/jobs", resolve_dns=True)


def test_custom_source_parsers_rss_atom_api_html():
    rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Jobs</title>
      <item>
        <title>Acme AI - Post-Training Engineer</title>
        <link>https://example.com/jobs/1</link>
        <description>&lt;p&gt;Work on RL&lt;/p&gt;</description>
        <guid>rss-1</guid>
      </item>
    </channel></rss>"""
    r_items = custom_sources.parse_rss(rss, base_url="https://example.com/feed", default_company="", default_city="新加坡", source="custom:1", user_id=2)
    assert len(r_items) == 1
    assert r_items[0][0] == "Acme AI" and r_items[0][1].title == "Post-Training Engineer" and r_items[0][1].external_id == "rss-1@2"

    atom = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>atom-1</id>
        <title>Staff Research Engineer</title>
        <link rel="alternate" href="/jobs/2" />
        <summary>Build evals</summary>
      </entry>
    </feed>"""
    a_items = custom_sources.parse_rss(atom, base_url="https://example.com/atom", default_company="Beta Lab", default_city="北京", source="custom:2", user_id=2)
    assert len(a_items) == 1
    assert a_items[0][0] == "Beta Lab" and a_items[0][1].url == "https://example.com/jobs/2"

    api_json = json.dumps({"data": {"items": [
        {"id": "k1", "role": "LLM Scientist", "org": {"name": "Gamma"}, "meta": {"url": "/r/k1", "city": "香港"}, "jd": "<b>RLHF</b>", "pay": "$200k"},
    ]}})
    cfg = {
        "itemsPath": "data.items",
        "titleField": "role",
        "companyField": "org.name",
        "urlField": "meta.url",
        "cityField": "meta.city",
        "descriptionField": "jd",
        "salaryField": "pay",
        "idField": "id",
    }
    j_items = custom_sources.parse_api(api_json, cfg, base_url="https://example.com/api", default_company="", default_city="", source="custom:3", user_id=2)
    assert len(j_items) == 1
    assert j_items[0][0] == "Gamma" and j_items[0][1].title == "LLM Scientist" and j_items[0][1].location_raw == "香港" and j_items[0][1].salary_raw == "$200k"

    html_ld = """<html><head><script type="application/ld+json">{
      "@context": "https://schema.org",
      "@type": "JobPosting",
      "title": "Agent Engineer",
      "hiringOrganization": {"name": "Delta AI"},
      "url": "/careers/agent",
      "jobLocation": {"address": {"addressLocality": "Singapore"}},
      "description": "<p>Build agents</p>"
    }</script></head><body></body></html>"""
    h_items = custom_sources.parse_html(html_ld, base_url="https://delta.example.com/careers", default_company="", default_city="", source="custom:4", user_id=2)
    assert len(h_items) == 1
    assert h_items[0][0] == "Delta AI" and h_items[0][1].title == "Agent Engineer" and h_items[0][1].location_raw == "Singapore"


def test_custom_sources_crud_owner_isolation_and_run(tmp_path, monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )
    admin_c, member_c, admin, member, db_path, _api = _make_multiuser_app(tmp_path, monkeypatch)

    # Admin creates a custom source
    created = admin_c.post("/api/custom-sources", json={
        "name": "Acme RSS",
        "kind": "rss",
        "url": "https://example.com/jobs.xml",
        "companyName": "Acme",
        "city": "新加坡",
        "intervalHours": 6,
    })
    assert created.status_code == 200, created.text
    cid = created.json()["id"]

    # Member cannot list, edit, delete, or run admin's source
    assert member_c.get("/api/custom-sources").json() == []
    assert member_c.put(f"/api/custom-sources/{cid}", json={"name": "Hijack"}).status_code == 404
    assert member_c.delete(f"/api/custom-sources/{cid}").status_code == 404
    assert member_c.post(f"/api/custom-sources/{cid}/run").status_code == 404

    # SSRF rejected via API
    assert member_c.post("/api/custom-sources", json={"name": "Local", "kind": "url", "url": "http://127.0.0.1/x"}).status_code == 422

    # Run custom source imports jobs scoped to owner_id with source="custom:<id>"
    rss_xml = """<rss version="2.0"><channel><item>
      <title>Research Scientist</title>
      <link>https://example.com/job/9</link>
      <description>RL training</description>
      <guid>g-9</guid>
    </item></channel></rss>"""
    conn = db.connect(db_path)
    row = custom_sources.get_custom_source_row(conn, admin, cid)
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, text=rss_xml))) as http:
        res = custom_sources.run_custom_source(conn, row, http, resolve_dns=True)
    assert res["status"] == "ok" and res["new"] == 1
    job = conn.execute("SELECT source, owner_id, title FROM jobs WHERE source = ?", (f"custom:{cid}",)).fetchone()
    assert job is not None and job["owner_id"] == admin and job["title"] == "Research Scientist"
    conn.close()

    # Manual API run uses web_client so domestic custom sources go via Hong Kong and foreign ones go direct.
    used_web_client = []

    def fake_web_client(_settings):
        used_web_client.append(True)
        return httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, text=rss_xml)))

    monkeypatch.setattr(_api, "web_client", fake_web_client)
    manual = admin_c.post(f"/api/custom-sources/{cid}/run")
    assert manual.status_code == 200 and manual.json()["status"] == "ok"
    assert used_web_client == [True]


# ---------- 5. Places interleaving & DEMO_PLACES payload ----------
def test_places_all_labels_and_board_demo_places_interleaved(tmp_path):
    labels = places.all_labels()
    assert len(labels) == len(places.COUNTRIES) + len(places.CITIES)
    assert all({"label", "country", "en", "isCountry"} <= set(item) for item in labels)

    # Every country with cities must be followed immediately by its cities (not grouped after all countries).
    cn_idx = next(i for i, item in enumerate(labels) if item["label"] == "中国")
    assert labels[cn_idx]["isCountry"] is True
    assert labels[cn_idx + 1]["isCountry"] is False
    assert labels[cn_idx + 1]["country"] == "中国"

    # Each city appears right under its own country block.
    current_country = None
    seen_countries = set()
    for item in labels:
        if item["isCountry"]:
            assert item["label"] not in seen_countries
            current_country = item["label"]
            seen_countries.add(current_country)
        else:
            assert item["country"] == current_country

    conn = db.connect(tmp_path / "places.db")
    try:
        user = create_user(conn, "u1", "a-long-password", admin=True)
        payload = board.board_data(conn, user={"id": user, "role": "admin"})
        assert payload["DEMO_PLACES"] == labels
    finally:
        conn.close()
