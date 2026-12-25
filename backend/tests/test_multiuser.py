"""Each account has its own preferences, resume, scores and actions over the same jobs."""
import json

import pytest
from fastapi.testclient import TestClient

from app import db
from app.auth import Throttle, create_user
from app.board import board_data, board_jobs
from app.pipeline import score_pending, store_postings, upsert_company
from app.prefs import default_settings
from app.userprefs import save_profile, save_resume, set_sources, user_settings
from tests.test_pipeline import posting
from tests.test_scoring import FakeLLM, model_output


@pytest.fixture
def two(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "m.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    conn = db.connect(tmp_path / "m.db")
    admin = create_user(conn, "admin", "admin-password", admin=True)
    member = create_user(conn, "member", "member-password")
    conn.execute("""INSERT INTO resumes (id, user_id, name, lang, text, placeholder, updated_at)
                    VALUES ('cn', 1, '中文简历', '中文', '后训练', 1, 'x')""")
    save_resume(conn, member, "Research engineer, 5 years of RL and evaluation.")
    member_prefs = default_settings()
    member_prefs["cities"] = {c: c == "新加坡" for c in member_prefs["cities"]}
    db.save_preferences(conn, member_prefs, "test", member)
    save_profile(conn, member, summary="想在新加坡做 RL", keywords=["强化学习"], concerns=["团队氛围"], onboarded=True)
    cid = upsert_company(conn, {"name": "Sea AI Lab", "company_type": "模型公司", "careers_url": "https://job-boards.greenhouse.io/sail"})
    # The Feishu list is the first account's; the member has the company on its own list.
    conn.execute("INSERT INTO user_companies (user_id, name, company_id, status, created_at) VALUES (?, 'Sea AI Lab', ?, 'reading', 'x')",
                 (member, cid))
    company = dict(conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone())
    store_postings(conn, company, [posting("sg", title="RL Engineer", loc="Singapore"), posting("bj", title="后训练工程师", loc="Beijing")])
    yield conn, admin, member
    conn.close()


def test_scores_and_boards_are_per_account(two):
    conn, admin, member = two
    for uid in (admin, member):
        resumes = ["cn"] if uid == admin else [f"u{member}-main"]
        outputs = [model_output(scores={r: {"direction": 95, "skills": 90, "seniority": 85, "reputation": 80, "freedom": 80, "constraints": 95}
                                        for r in resumes}, bestResume=resumes[0]) for _ in range(2)]
        llm = FakeLLM(*outputs)
        score_pending(conn, llm, user_settings(conn, uid), "m", user_id=uid)
        if uid == member:
            prompt = llm.calls[0]["messages"][0]["content"]
            assert "想在新加坡做 RL" in prompt and "团队氛围" in prompt  # the member's own words go into their scoring
    assert {j["title"] for j in board_jobs(conn, admin)} == {"RL Engineer", "后训练工程师"}
    assert {j["title"] for j in board_jobs(conn, member)} == {"RL Engineer"}  # Beijing isn't one of their places
    mine = board_jobs(conn, member)[0]
    assert list(mine["scoresByResume"]) == [f"u{member}-main"]


def test_sources_are_the_boards_and_actions_are_yours(two, monkeypatch):
    conn, admin, member = two
    set_sources(conn, {"X 直招": True})
    assert user_settings(conn, member)["sources"]["X 直招"] is True  # everyone sees the board's switches
    from app import api

    monkeypatch.setattr(api, "throttle", Throttle())
    a, m = TestClient(api.app), TestClient(api.app)
    a.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
    m.post("/api/auth/login", json={"username": "member", "password": "member-password"})
    job_id = conn.execute("SELECT id FROM jobs WHERE external_id = 'sg'").fetchone()["id"]
    assert m.post(f"/api/jobs/job-{job_id}/actions", json={"kind": "bookmark", "on": True}).status_code == 200

    def state(client):
        line = next(l for l in client.get("/data.js").text.splitlines() if l.startswith("window.DEMO_STATE = "))
        return json.loads(line[len("window.DEMO_STATE = "):-1])

    assert state(m)["bookmarked"] == [f"job-{job_id}"] and state(a)["bookmarked"] == []
    member_data = board_data(conn, {"id": member, "role": "member"})
    assert [r["key"] for r in member_data["DEMO_SOURCES"]] == ["boss", "maimai", "linkedin", "xhs", "1p3a"]  # only their own logins
    assert member_data["DEMO_SITE_WISHES"] == [] and member_data["DEMO_PROFILE"]["onboarded"] is True
    assert member_data["DEMO_PREFS"]["settings"]["cities"]["北京"] is False
    assert [r["id"] for r in member_data["DEMO_RESUMES"]] == [f"u{member}-main"]


def test_removing_an_account_takes_its_data_with_it(two):
    conn, admin, member = two
    from app import askme
    from app.auth import delete_account, new_session
    from app.pipeline import add_manual

    new_session(conn, member)
    cid = askme.new_conversation(conn, member, kind="chat", title="hi")
    askme.add_message(conn, cid, "user", "你好")
    askme.save_file(conn, member, "cv.pdf", "pdf", 10, "【姓名】 RL engineer")
    job = conn.execute("SELECT id FROM jobs LIMIT 1").fetchone()["id"]
    conn.execute("INSERT INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, ?, 'bookmark', 'x')", (member, job))
    conn.execute("INSERT INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, ?, 'bookmark', 'x')", (admin, job))
    conn.execute("""INSERT INTO company_suggestions (user_id, name, name_key, regions, evidence, source, created_at)
                    VALUES (?, 'Raffles', 'raffles', '[]', '[]', 'model', 'x')""", (member,))
    conn.execute("INSERT INTO user_companies (user_id, name, created_at) VALUES (?, 'Raffles Hotel', 'x')", (member,))
    mine = add_manual(conn, company="小公司", title="私人添加", city="新加坡", url="https://example.com/jobs/1",
                      description="只给自己看的岗位", owner_id=member)
    conn.commit()
    assert delete_account(conn, member) and not delete_account(conn, member)
    for table in ("users", "sessions", "conversations", "user_files", "profiles", "preferences", "resumes", "user_actions",
                  "company_suggestions", "user_companies"):
        column = "id" if table == "users" else "user_id"
        assert not conn.execute(f"SELECT 1 FROM {table} WHERE {column} = ?", (member,)).fetchone(), table
    assert not conn.execute("SELECT 1 FROM messages WHERE conversation_id = ?", (cid,)).fetchone()
    assert not conn.execute("SELECT 1 FROM jobs WHERE id = ?", (mine,)).fetchone()
    # The other account and the shared jobs are untouched.
    assert conn.execute("SELECT 1 FROM user_actions WHERE user_id = ? AND job_id = ?", (admin, job)).fetchone()
    assert conn.execute("SELECT 1 FROM resumes WHERE user_id = ?", (admin,)).fetchone()
    assert conn.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] >= 2


def test_a_new_resume_empties_the_board_until_its_jobs_are_scored_again(two):
    """After 换简历 (or a new interview) nothing scored against the old resume stays on the board."""
    from app.askme import replace_resume

    conn, admin, member = two
    score_pending(conn, FakeLLM(model_output(scores={"u2-main": model_output()["scores"]["cn"]}),
                                model_output(scores={"u2-main": model_output()["scores"]["cn"]})),
                  user_settings(conn, member), "glm-5.3-flash", user_id=member)
    assert [j["title"] for j in board_jobs(conn, member)] == ["RL Engineer"]
    replace_resume(conn, member, "新的简历：做 Agent 的工程师")
    assert board_jobs(conn, member) == []
    assert conn.execute("SELECT COUNT(*) FROM insights WHERE user_id = ?", (member,)).fetchone()[0] == 0


def test_reads_left_without_a_score_are_cleared_once(two, tmp_path):
    conn, admin, member = two
    score_pending(conn, FakeLLM(model_output(), model_output()), user_settings(conn, admin), "glm-5.3-flash", user_id=admin)
    kept = conn.execute("SELECT COUNT(*) FROM insights WHERE user_id = ?", (admin,)).fetchone()[0]
    job = conn.execute("SELECT id FROM jobs LIMIT 1").fetchone()[0]
    conn.execute("""INSERT INTO insights (job_id, user_id, directions, level, visa, one_line, fit_summary, reasons,
                                          best_resume_id, verdict, model, scored_at)
                    VALUES (?, ?, '[]', '高级', 'yes', '', '', '[]', 'u2-main', '可试', 'm', 'x')""", (job, member))
    conn.execute("DELETE FROM meta WHERE key = 'insights_scored_v1'")
    conn.commit()
    again = db.connect(tmp_path / "m.db")
    assert again.execute("SELECT COUNT(*) FROM insights WHERE user_id = ?", (member,)).fetchone()[0] == 0  # no score: gone
    assert again.execute("SELECT COUNT(*) FROM insights WHERE user_id = ?", (admin,)).fetchone()[0] == kept == 2
