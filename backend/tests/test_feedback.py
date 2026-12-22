"""意见与建议: written in 设置 or told to Ask Me, read and answered on the 平台 page, replies shown back in 设置."""
import json

from fastapi.testclient import TestClient

from app import askme, db
from tests.test_chat import agent_messages, env, login, send  # noqa: F401 - env is a fixture


def user_bits(client) -> dict:
    line = next(l for l in client.get("/data.js").text.splitlines() if l.startswith("window.DEMO_USER = "))
    return json.loads(line[len("window.DEMO_USER = "):-1])


def test_feedback_reaches_the_admins_and_their_reply_comes_back(env):
    client, bridge, scored, member, path = env
    login(client, "小王", "member-password")
    assert client.post("/api/feedback", json={"text": " "}).status_code == 422
    note = client.post("/api/feedback", json={"text": "筛选里能不能按薪资排序？", "context": "设置"}).json()
    assert note["status"] == "new" and note["source"] == "form"
    assert client.get("/api/admin/overview").status_code == 403  # members don't see the 平台 page

    boss = TestClient(client.app)
    login(boss, "owner", "owner-password")
    assert user_bits(boss)["newFeedback"] == 1
    listed = boss.get("/api/admin/overview").json()
    assert listed["newFeedback"] == 1 and listed["feedback"][0]["user"] == "小王"
    assert boss.post("/api/admin/feedback/seen").json() == {"ok": True}
    assert user_bits(boss)["newFeedback"] == 0

    assert boss.post(f"/api/admin/feedback/{note['id']}/reply", json={"text": "好主意，下周加上"}).status_code == 200
    assert boss.post("/api/admin/feedback/999/reply", json={"text": "x"}).status_code == 404
    assert user_bits(client)["feedbackReplies"] == 1  # the dot on 设置
    mine = client.get("/api/feedback").json()
    assert mine[0]["reply"] == "好主意，下周加上" and mine[0]["replySeen"] is False  # shown as new this once
    assert user_bits(client)["feedbackReplies"] == 0 and client.get("/api/feedback").json()[0]["replySeen"] is True

    assert boss.post(f"/api/admin/feedback/{note['id']}/status", json={"status": "done"}).json()["status"] == "done"
    assert boss.post(f"/api/admin/feedback/{note['id']}/status", json={"status": "bogus"}).status_code == 422


def test_ask_me_passes_what_you_say_about_the_platform_on(env):
    client, bridge, scored, member, path = env
    login(client, "owner", "owner-password")
    cid = client.post("/api/chat/conversations").json()["id"]
    bridge.replies = ['谢谢，这个我转给管理员了：日报希望按城市分组。<<<反馈 {"feedback": "日报里的岗位希望按城市分组显示"}>>>']
    msg = agent_messages(send(client, cid, "日报能不能按城市分组？"))[0]
    assert msg["text"].startswith("谢谢") and "<<<" not in msg["text"] and msg["feedback"]["id"]
    assert "反馈" in bridge.requests[0]["system"]
    row = db.connect(path).execute("SELECT * FROM feedback").fetchone()
    assert (row["text"], row["source"]) == ("日报里的岗位希望按城市分组显示", "askme")
    assert row["context"].startswith("Ask Me")

    bridge.replies = ['记下了，之后会考虑接进来。<<<需求 {"sites": ["智联招聘", "智联招聘", " "], "note": "找运营岗"}>>>']
    msg = agent_messages(send(client, cid, "能看智联招聘吗"))[0]
    assert msg["wish"] == {"sites": ["智联招聘"]}
    assert client.get("/api/admin/overview").json()["siteWishes"][0]["site"] == "智联招聘"


def test_one_reply_at_a_time_per_account(env):
    """The same message sent many times while the first is still being answered goes out once."""
    client, bridge, scored, member, path = env
    from app import api

    login(client, "owner", "owner-password")
    first = client.post("/api/chat/conversations").json()["id"]
    second = client.post("/api/chat/conversations").json()["id"]
    api._in_flight_users.add(1)
    try:
        resp = client.post("/api/chat/send", json={"conversation_id": second, "text": "这简历如何？"})
        assert resp.status_code == 409 and "还在回答" in resp.json()["detail"]
    finally:
        api._in_flight_users.discard(1)
    bridge.replies = ["好的"]
    send(client, first, "这简历如何？")
    assert not api._in_flight_users and not api._in_flight


def test_the_confirm_card_says_what_happens_in_plain_words(tmp_path):
    from app.auth import create_user

    conn = db.connect(tmp_path / "c.db")
    uid = create_user(conn, "u1", "password-123")
    f = askme.save_file(conn, uid, "简历.pdf", "pdf", 10, "后训练")
    user = {"id": uid, "username": "u1"}
    note = askme.preview(conn, user, {"resumeFile": f["id"], "keywordsAdd": ["Agent"]})
    assert note == "换简历后所有岗位要重新打一遍分，大约二十分钟；日报和以后的打分会按新的说法来"
    assert askme.preview(conn, user, {}) == "看板上现在的岗位不受影响"
