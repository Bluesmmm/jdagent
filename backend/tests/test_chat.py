"""Ask Me and the interview, against a stand-in bridge that replies with scripted text."""
import io
import json
import os
import socketserver
import tempfile
import threading
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db
from app.auth import Throttle, create_user


class FakeBridge:
    """Replies with the next scripted text, in two pieces, and remembers what it was asked (and asked to forget)."""

    def __init__(self):
        self.replies: list[str] = []
        self.requests: list[dict] = []
        self.forgotten: list[str] = []
        self.sessions: set[str] = set()  # the ones Claude Code still has
        d = tempfile.mkdtemp(dir="/tmp")
        self.path = os.path.join(d, "askme.sock")
        bridge = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                req = json.loads(self.rfile.readline())
                if "forget" in req:
                    bridge.forgotten += req["forget"]
                    self.wfile.write(b'{"type": "done"}\n')
                    return
                bridge.requests.append(req)
                if req["resume"] and req["session_id"] not in bridge.sessions:
                    self.wfile.write(b'{"type": "error", "gone": true, "message": "gone"}\n')
                    return
                reply = bridge.replies.pop(0) if bridge.replies else "（没有准备回答）"
                if reply.startswith("ERROR:"):
                    self.wfile.write((json.dumps({"type": "error", "message": reply[6:]}) + "\n").encode())
                    return
                bridge.sessions.add(req["session_id"])
                half = len(reply) // 2
                for piece in (reply[:half], reply[half:]):
                    self.wfile.write((json.dumps({"type": "delta", "text": piece}, ensure_ascii=False) + "\n").encode())
                self.wfile.write((json.dumps({"type": "done", "text": reply}, ensure_ascii=False) + "\n").encode())

        self.server = socketserver.ThreadingUnixStreamServer(self.path, Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "chat.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    from app import api, askme

    bridge = FakeBridge()
    monkeypatch.setattr(askme, "SOCKET", bridge.path)
    monkeypatch.setattr(api, "throttle", Throttle())
    scored = []
    monkeypatch.setattr(api, "start_user_scoring", lambda settings, uid: scored.append(uid) or True)
    from app import reader

    class NoNetworkGLM:
        def __init__(self, settings, conn):
            pass

        def ocr_image(self, **kwargs):
            raise AssertionError("text files are not sent to OCR")

        def chat_json(self, **kwargs):
            return {"items": []}

    monkeypatch.setattr(reader, "GLMClient", NoNetworkGLM)
    conn = db.connect(tmp_path / "chat.db")
    create_user(conn, "owner", "owner-password", admin=True)
    conn.execute("""INSERT INTO resumes (id, user_id, name, lang, text, placeholder, updated_at)
                    VALUES ('cn', 1, '中文简历', '中文', '后训练', 1, 'x')""")
    conn.commit()
    member = create_user(conn, "小王", "member-password")
    conn.close()
    client = TestClient(api.app)
    yield client, bridge, scored, member, tmp_path / "chat.db"
    bridge.server.shutdown()


def login(client, name, password):
    assert client.post("/api/auth/login", json={"username": name, "password": password}).status_code == 200


def send(client, cid, text="", file_ids=(), job_id=None):
    resp = client.post("/api/chat/send", json={"conversation_id": cid, "text": text, "file_ids": list(file_ids), "job_id": job_id})
    assert resp.status_code == 200, resp.text
    return [json.loads(line) for line in resp.text.splitlines() if line]


def agent_messages(events):
    return [e["message"] for e in events if e["type"] == "message" and e["message"]["role"] == "agent"]


ANSWERS = [
    '看了你的简历，你做了 5 年强化学习和评测。<<<结果 {"done": true, "fields": {"summary": "RL 工程师", "seniority": "高级", "years": 5, "skills": ["RL"]}, '
    '"next": ["后训练", "强化学习", "模型评测", "推理与平台", "安全与对齐", "一个超过十四个字的方向名字不该出现在选项里"]}>>>',
    '后训练和强化学习优先。<<<结果 {"done": true, "fields": {"directions": {"后训练": 3, "强化学习": 3}}, "next": ["新加坡", "香港", "火星", "Tokyo"]}>>>',
    '你说的"亚洲"有点宽，具体哪几个地方？<<<结果 {"done": false, "fields": {}}>>>',
    '新加坡和香港，明白。<<<结果 {"done": true, "fields": {"cities": {"新加坡": true, "香港": true}, "needVisa": true}, "next": ["模型公司", "大厂研究院"]}>>>',
    '模型公司优先。<<<结果 {"done": true, "fields": {"companyTypes": {"模型公司": 3}, "smallTeams": "downrank", "companies": ["Sea AI Lab"]}}>>>',
    '年薪 80 万以上。<<<结果 {"done": true, "fields": {"salaryFloor": 80, "wlbMin": "mid", "blocked": ["外包"], "penalty": []}, "next": ["团队氛围", "成长空间"]}>>>',
    '团队氛围和成长空间。<<<结果 {"done": true, "fields": {"concerns": ["团队氛围", "成长空间"]}}>>>',
]
DRAFT = {"summary": "5 年 RL 经验的高级工程师，想在新加坡、香港做后训练。", "keywords": ["后训练", "RLHF", "post-training"],
         "concerns": ["团队氛围", "成长空间"], "companies": ["Sea AI Lab", "Sea AI Lab "],
         "settings": {"directions": {"后训练": 3, "强化学习": 3, "模型评测": 2, "推理与平台": 1, "安全与对齐": 0},
                      "companyTypes": {"模型公司": 3, "传统企业": 1}, "cities": {"北京": False, "香港": True, "新加坡": True, "日本": False},
                      "homeCountry": "北京", "smallTeams": "downrank", "salaryFloor": 80, "salaryUnit": "CNY-year", "wlbMin": "mid",
                      "needVisa": True, "blocked": ["外包"], "penalty": []},
         "resume": "写的简历摘要（上传了简历时不该用）"}


def test_the_interview_asks_its_six_steps_then_drafts_and_applies_the_setup(env):
    client, bridge, scored, member, path = env
    conn = db.connect(path)
    conn.execute("UPDATE users SET status = 'active' WHERE id = ?", (member,))
    conn.commit()
    login(client, "小王", "member-password")
    me = client.get("/api/me").json()
    assert me["onboarded"] is False and me["interview"] is None
    started = client.post("/api/interview/start", json={}).json()
    cid = started["id"]
    first = started["messages"]
    assert len(first) == 2 and first[1]["upload"] is True and first[1]["step"] == 1 and first[1]["total"] == 6
    assert client.post("/api/interview/start", json={}).json()["id"] == cid  # the same interview, not a new one

    up = client.post("/api/chat/upload?name=简历.md", content="# 小王\n5 年强化学习、模型评测经验，做过 RLHF。".encode())
    assert up.status_code == 200, up.text
    bridge.replies = ANSWERS + [f"整理好了，看看对不对：<<<结果 {json.dumps(DRAFT, ensure_ascii=False)}>>>"]

    events = send(client, cid, "这是我的简历", [up.json()["id"]])
    deltas = "".join(e["text"] for e in events if e["type"] == "delta")
    assert "<<<" not in deltas and deltas.startswith("看了你的简历")
    said = agent_messages(events)
    assert said[0]["text"] == "看了你的简历，你做了 5 年强化学习和评测。" and said[1]["step"] == 2
    assert "强化学习、模型评测经验" in bridge.requests[0]["prompt"] and bridge.requests[0]["resume"] is False
    assert "第 1 步「个人背景」" in bridge.requests[0]["system"] and "不限职业" in bridge.requests[0]["system"]
    # The options come from what the agent learnt (too-long ones left out), plus 其他方向.
    assert said[1]["choices"] == ["后训练", "强化学习", "模型评测", "推理与平台", "安全与对齐", "其他方向"]
    assert "下一步「求职方向」" in bridge.requests[0]["system"]

    events = send(client, cid, "后训练、强化学习")
    # Regions offered are places the board knows (火星 isn't; Tokyo is 东京).
    assert agent_messages(events)[-1]["choices"] == ["新加坡", "香港", "东京", "需要雇主提供工签"]
    events = send(client, cid, "亚洲吧")  # too vague: asked once more, same step
    assert [m.get("step") for m in agent_messages(events)] == [None]
    events = send(client, cid, "新加坡、香港，要办签证")
    assert agent_messages(events)[-1]["step"] == 4
    send(client, cid, "模型公司")
    send(client, cid, "年薪 80 万以上，不要外包")
    events = send(client, cid, "团队氛围、成长空间")
    assert any(e["type"] == "status" for e in events)
    card = agent_messages(events)[-1]["draft"]
    assert card["cities"] == ["香港", "新加坡"] and card["directions"]["优先"] == ["后训练", "强化学习"]
    assert card["salaryText"] == "80 万元/年" and card["visaText"] == "中国以外的岗位须由雇主提供工签"
    assert card["companies"] == ["Sea AI Lab"]
    assert all(r["resume"] is True for r in bridge.requests[1:])  # one Claude Code session for the whole interview

    bridge.replies = [f'改好了：不看推理。<<<结果 {json.dumps({**DRAFT, "settings": {**DRAFT["settings"], "directions": {**DRAFT["settings"]["directions"], "推理与平台": 0}}}, ensure_ascii=False)}>>>']
    events = send(client, cid, "推理方向不看")
    assert agent_messages(events)[-1]["draft"]["directions"]["不考虑"] == ["推理与平台", "安全与对齐"]

    assert client.post("/api/interview/confirm").status_code == 200
    assert scored == [member]
    me = client.get("/api/me").json()
    assert me["onboarded"] is True and me["profile"]["keywords"] == ["后训练", "RLHF", "post-training"]
    assert me["settings"]["cities"]["北京"] is False and me["settings"]["salaryFloor"] == 80
    assert [f["name"] for f in client.get("/api/following").json()] == ["Sea AI Lab"]  # the company they named
    assert me["settings"]["directions"] == {"后训练": 3, "强化学习": 3, "模型评测": 2, "推理与平台": 0, "安全与对齐": 0}
    assert me["settings"]["blocked"] == ["外包"] and me["settings"]["penalty"] == []  # nothing of the first account's
    resume = conn.execute("SELECT * FROM resumes WHERE user_id = ?", (member,)).fetchone()
    assert "强化学习、模型评测经验" in resume["text"] and resume["placeholder"] == 0  # the uploaded one, not the summary
    kept = client.get(f"/api/chat/conversations/{cid}").json()["messages"]
    assert [m for m in kept if m.get("draft")][-1]["draft"]["status"] == "applied"


def test_ask_me_answers_and_proposes_changes_that_apply_only_when_accepted(env):
    client, bridge, scored, member, path = env
    login(client, "owner", "owner-password")
    assert client.get("/api/me").json()["onboarded"] is True  # the first account set things up before interviews
    cid = client.post("/api/chat/conversations").json()["id"]
    bridge.replies = ['好，以后不推 0–20 人的团队，也不看外包。<<<改动 {"title": "不看小团队", '
                      '"effect": {"smallTeams": "hide", "blockedAdd": ["外包"], "bogus": 1, "cities": {"火星": true}}}>>>']
    events = send(client, cid, "以后别推 0-20 人的团队")
    msg = agent_messages(events)[0]
    proposal = msg["proposal"]
    assert proposal["effect"] == {"smallTeams": "hide", "blockedAdd": ["外包"]}
    assert ["0–20 人团队", "次要", "不考虑"] in proposal["changes"] and proposal["status"] is None
    assert "当前的求职偏好" in bridge.requests[0]["system"] and "改动" in bridge.requests[0]["system"]
    assert client.get("/api/me").json()["settings"]["smallTeams"] == "downrank"  # nothing changes before 确认修改

    assert client.post(f"/api/chat/messages/{msg['id']}/apply").status_code == 200
    settings = client.get("/api/me").json()["settings"]
    assert settings["smallTeams"] == "hide" and "外包" in settings["blocked"]
    assert client.post(f"/api/chat/messages/{msg['id']}/apply").status_code == 409
    convs = client.get("/api/chat/conversations").json()
    assert convs[0]["id"] == cid and convs[0]["title"].startswith("以后别推")


def test_deleting_a_past_chat_removes_everything_said_and_sent_in_it(env):
    client, bridge, scored, member, path = env
    from app import askme

    login(client, "小王", "member-password")
    keep, cid = (client.post("/api/chat/conversations").json()["id"] for _ in range(2))
    bridge.replies = ["记下了。", "你带过三个人的小组。<<<改动 {\"title\": \"不看外包\", \"effect\": {\"blockedAdd\": [\"外包\"]}}>>>"]
    send(client, keep, "留着的这条")
    file = client.post("/api/chat/upload?name=my-cv.txt", content="五年量化交易经验，带过三个人的小组，在苏黎世工作。".encode()).json()
    proposal = agent_messages(send(client, cid, "看看我的简历怎么样", file_ids=[file["id"]]))[0]
    session = bridge.requests[-1]["session_id"]

    other = TestClient(client.app)
    login(other, "owner", "owner-password")
    assert other.delete(f"/api/chat/conversations/{cid}").status_code == 404  # someone else's
    assert bridge.forgotten == []
    assert client.delete(f"/api/chat/conversations/{cid}").json() == {"ok": True}
    assert bridge.forgotten == [session]  # Claude Code's own record of it goes too

    assert [c["id"] for c in client.get("/api/chat/conversations").json()] == [keep]
    assert client.get(f"/api/chat/conversations/{cid}").status_code == 404
    assert client.delete(f"/api/chat/conversations/{cid}").status_code == 404
    assert client.post("/api/chat/send", json={"conversation_id": cid, "text": "还在吗"}).status_code == 404
    assert client.post(f"/api/chat/messages/{proposal['id']}/apply").status_code == 404
    conn = db.connect(path)
    left = "\n".join(conn.iterdump())
    assert "留着的这条" in left
    for gone in ("看看我的简历", "三个人的小组", "苏黎世", "my-cv", "不看外包", session):
        assert gone not in left, gone
    # A file that's gone can't become the resume, and the day's limits still count what was sent.
    user = dict(conn.execute("SELECT * FROM users WHERE id = ?", (member,)).fetchone())
    assert askme.clean_effect(conn, user, {"resumeFile": file["id"]}) == {}
    assert askme.messages_today(conn, member) == 2 and askme.files_today(conn, member) == 1
    conn.close()


def test_a_chat_stays_whole_when_it_cannot_be_deleted_everywhere(env, monkeypatch):
    client, bridge, scored, member, path = env
    from app import api, askme

    login(client, "owner", "owner-password")
    cid = client.post("/api/chat/conversations").json()["id"]
    bridge.replies = ["好"]
    send(client, cid, "你好")
    monkeypatch.setattr(api, "_in_flight", {cid})
    busy = client.delete(f"/api/chat/conversations/{cid}")
    assert busy.status_code == 409 and "请稍后再删除" in busy.json()["detail"]
    monkeypatch.setattr(api, "_in_flight", set())
    monkeypatch.setattr(askme, "SOCKET", bridge.path + ".away")
    away = client.delete(f"/api/chat/conversations/{cid}")
    assert away.status_code == 503 and away.json()["detail"] == "助手服务暂不可用，请稍后重试"
    assert [m["text"] for m in client.get(f"/api/chat/conversations/{cid}").json()["messages"]] == ["你好", "好"]

    failed = client.post("/api/chat/conversations").json()["id"]
    send(client, failed, "没人回答")  # the assistant never had this one, so it isn't needed to delete it
    assert client.delete(f"/api/chat/conversations/{failed}").status_code == 200
    asked = client.post("/api/interview/start", json={"again": True}).json()["id"]
    assert client.delete(f"/api/chat/conversations/{asked}").status_code == 404  # 问询 isn't one of the past chats


def test_removing_an_account_takes_the_assistants_records_of_it_too(env, monkeypatch):
    client, bridge, scored, member, path = env
    from app import askme

    login(client, "小王", "member-password")
    cid = client.post("/api/chat/conversations").json()["id"]
    bridge.replies = ["好"]
    send(client, cid, "你好")
    owner = TestClient(client.app)
    login(owner, "owner", "owner-password")
    monkeypatch.setattr(askme, "SOCKET", bridge.path + ".away")
    assert owner.post(f"/api/accounts/{member}/remove").status_code == 503
    assert client.get("/api/me").status_code == 200  # not half removed
    monkeypatch.setattr(askme, "SOCKET", bridge.path)
    assert owner.post(f"/api/accounts/{member}/remove").status_code == 200
    assert bridge.forgotten == [bridge.requests[-1]["session_id"]]
    assert client.get("/api/me").status_code == 401


def test_a_chat_left_for_a_month_goes_on_where_it_was(env):
    """Claude Code deletes a session 30 days after its last use. The board still has what was said, and tells it again."""
    client, bridge, scored, member, path = env
    login(client, "owner", "owner-password")
    cid = client.post("/api/chat/conversations").json()["id"]
    file = client.post("/api/chat/upload?name=cv.txt", content="五年量化交易经验，带过三个人的小组，在苏黎世工作。".encode()).json()
    bridge.replies = ["你在苏黎世带过小组。", "三个人。", "不客气。"]
    send(client, cid, "看看我的简历", file_ids=[file["id"]])
    first = bridge.requests[-1]
    assert first["prompt"].startswith("看看我的简历")  # nothing was said before: only what the user sent

    bridge.sessions.clear()  # a month later
    assert agent_messages(send(client, cid, "我带过几个人来着"))[0]["text"] == "三个人。"
    tried, again = bridge.requests[-2:]
    assert (tried["resume"], again["resume"]) == (True, False) and again["session_id"] != first["session_id"]
    before, now = again["prompt"].split("用户刚发来")
    assert before.index("用户：看看我的简历") < before.index("五年量化交易经验") < before.index("你：你在苏黎世带过小组。")
    assert now.endswith("我带过几个人来着") and "我带过几个人来着" not in before
    send(client, cid, "谢谢")
    assert bridge.requests[-1] == {**again, "resume": True, "prompt": "谢谢"}  # and from there on as usual

    bridge.sessions.clear()
    bridge.replies = ["ERROR:助手出错了：quota", "在。"]
    assert send(client, cid, "还在吗")[-2] == {"type": "error", "message": "助手出错了：quota"}
    send(client, cid, "还在吗")
    assert "你在苏黎世带过小组。" in bridge.requests[-1]["prompt"]  # a failed start doesn't lose what was said either


def test_what_a_new_session_is_told_stays_within_bounds(env):
    client, bridge, scored, member, path = env
    from app import askme

    conn = db.connect(path)
    cid = askme.new_conversation(conn, 1)
    assert askme.said_before(conn, cid) == ""
    askme.add_message(conn, cid, "user", "第一句")
    assert askme.said_before(conn, cid) == ""  # that is the one being answered
    askme.add_message(conn, cid, "agent", "答" * askme.MAX_BEFORE_CHARS)
    askme.add_message(conn, cid, "user", "倒数第二句")
    askme.add_message(conn, cid, "agent", "最后一答")
    told = askme.said_before(conn, cid)
    assert "用户：倒数第二句" in told and "你：最后一答" in told and "更早的省略了" in told and "第一句" not in told
    assert len(told) < askme.MAX_BEFORE_CHARS + 200
    conn.close()


def test_an_interview_left_for_a_month_goes_on_too(env):
    client, bridge, scored, member, path = env
    login(client, "小王", "member-password")
    cid = client.post("/api/interview/start", json={}).json()["id"]
    bridge.replies = [ANSWERS[0], *ANSWERS[1:2], *ANSWERS[3:], "整理好了。<<<结果 " + json.dumps(DRAFT, ensure_ascii=False) + ">>>"]
    send(client, cid, "五年强化学习经验")
    for i, answer in enumerate(["后训练优先", "新加坡和香港", "模型公司", "80 万以上", "团队氛围"]):
        if i in (1, 4):
            bridge.sessions.clear()
        events = send(client, cid, answer)
        assert not [e for e in events if e["type"] == "error"], events
    assert [m for m in agent_messages(events) if m.get("draft")]  # the draft is made from the whole conversation
    told = [r for r in bridge.requests if "用户刚发来" in r["prompt"]]
    assert len(told) == 2 and "用户：五年强化学习经验" in told[1]["prompt"] and "用户：80 万以上" in told[1]["prompt"]
    assert bridge.requests[-1]["session_id"] == told[1]["session_id"] and bridge.requests[-1]["resume"] is True


def test_bridge_errors_are_shown_and_the_first_turn_can_be_retried(env):
    client, bridge, scored, member, path = env
    login(client, "owner", "owner-password")
    cid = client.post("/api/chat/conversations").json()["id"]
    bridge.replies = ["ERROR:助手出错了：quota"]
    events = send(client, cid, "你好")
    assert events[-2] == {"type": "error", "message": "助手出错了：quota"} and events[-1] == {"type": "done"}
    bridge.replies = ["你好！"]
    send(client, cid, "你好")
    assert bridge.requests[-1]["resume"] is False  # the failed first turn didn't leave a half-made session


def test_members_wait_for_approval_and_have_a_daily_limit(env, monkeypatch):
    client, bridge, scored, member, path = env
    resp = client.post("/api/auth/login", json={"username": "小王", "password": "member-password"})
    assert resp.status_code == 200  # created by the admin: already active
    from app import askme

    monkeypatch.setattr(askme, "MEMBER_DAILY_MESSAGES", 1)
    cid = client.post("/api/chat/conversations").json()["id"]
    bridge.replies = ["好"]
    send(client, cid, "第一条")
    assert client.post("/api/chat/send", json={"conversation_id": cid, "text": "第二条"}).status_code == 429
    other = TestClient(client.app)
    login(other, "owner", "owner-password")
    assert other.get(f"/api/chat/conversations/{cid}").status_code == 404  # someone else's conversation


def docx_bytes(paragraphs):
    body = "".join(f'<w:p><w:r><w:t>{p}</w:t></w:r></w:p>' for p in paragraphs)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def test_uploads_are_checked(env):
    client, bridge, scored, member, path = env
    login(client, "owner", "owner-password")
    assert client.post("/api/chat/upload?name=a.exe", content=b"MZ").json()["detail"].startswith("仅支持")
    ok = client.post("/api/chat/upload?name=cv.docx", content=docx_bytes(["王小明 | 13812345678",
                                                                           "五年强化学习经验，做过 RLHF 和模型评测，带过三个人的小组。"]))
    assert ok.status_code == 200 and ok.json()["kind"] == "docx"
    assert ok.json()["masked"] == 2 and ok.json()["maskedKinds"] == {"姓名": 1, "电话": 1}
    conn = db.connect(path)
    kept = conn.execute("SELECT text FROM user_files WHERE id = ?", (ok.json()["id"],)).fetchone()["text"]
    assert kept.startswith("【姓名】 | 【电话】") and "王小明" not in kept and "13812345678" not in kept
    conn.close()
    assert client.post("/api/chat/upload?name=a.doc", content=b"x").json()["detail"].startswith("暂不支持 .doc")


def test_members_have_a_daily_upload_cap(env, monkeypatch):
    client, bridge, scored, member, path = env
    from app import askme

    monkeypatch.setattr(askme, "MEMBER_DAILY_FILES", 1)
    login(client, "小王", "member-password")
    text = "五年强化学习经验，做过 RLHF 和模型评测，带过三个人的小组。".encode()
    assert client.post("/api/chat/upload?name=a.txt", content=text).status_code == 200
    capped = client.post("/api/chat/upload?name=b.txt", content=text)
    assert capped.status_code == 429 and "请明日再试" in capped.json()["detail"]


def test_replies_name_jobs_without_their_numbers(env):
    from app import askme
    from app.pipeline import add_manual

    client, bridge, scored, member, path = env
    conn = db.connect(path)
    jid = add_manual(conn, company="Sea AI Lab", title="Research Engineer", city="新加坡", url=None, description="RL")
    say = lambda t: askme.without_numbers(conn, t)  # noqa: E731
    assert say(f"建议优先投递 Sea AI Lab 的 Research Engineer[[job-{jid}]]。") == ("建议优先投递 Sea AI Lab 的 Research Engineer。", [jid])
    assert say(f"该岗位（job-{jid}）值得投递") == ("该岗位值得投递", [jid])
    assert say(f"job-{jid} 的要求较高，JOB {jid} 需要论文") == ("「Sea AI Lab · Research Engineer」 的要求较高，「Sea AI Lab · Research Engineer」 需要论文", [jid])
    assert say("job-99999 已下线")[0] == "该岗位 已下线"
    # Nor while it is being written: a mark that isn't all there yet is held back.
    seen = askme.Visible()
    pieces = ["推荐 Sea 的岗位", "[", "[job", f"-{jid}", "]", "]，理由如下"]
    assert "".join(seen.feed(p) for p in pieces) == "推荐 Sea 的岗位，理由如下"

    login(client, "owner", "owner-password")
    cid = client.post("/api/chat/conversations").json()["id"]
    bridge.replies = [f"**结论**\n建议投递 Sea AI Lab 的岗位[[job-{jid}]]。"]
    events = send(client, cid, "这个岗位怎么样")
    assert "job-" not in "".join(e.get("text", "") for e in events if e["type"] == "delta")
    said = agent_messages(events)[-1]
    assert said["text"] == "**结论**\n建议投递 Sea AI Lab 的岗位。" and said["jobRefs"] == [f"job-{jid}"]
    assert "[[job-编号]]" in bridge.requests[-1]["system"] and "**小标题**" in bridge.requests[-1]["system"]


def test_a_chat_is_named_after_its_first_question_and_answer(env):
    from app import askme
    from app.llm import LLMError

    client, bridge, scored, member, path = env
    login(client, "owner", "owner-password")
    first, second, silent = (client.post("/api/chat/conversations").json()["id"] for _ in range(3))
    bridge.replies = ["建议把下限调到 80 万。", "可以。"]
    send(client, first, "薪资下限设多少合适？我现在六十万")
    send(client, second, "换个话题")
    conn = db.connect(path)

    class Titles:
        def __init__(self): self.asked = []

        def chat_json(self, *, messages, **kw):
            self.asked.append(messages[-1]["content"])
            if "换个话题" in messages[-1]["content"]:
                raise LLMError("busy")
            return {"title": "「薪资下限的设定建议」。"}

    llm = Titles()
    assert askme.name_conversations(conn, llm, "m", 1) == 1
    assert any("用户：薪资下限设多少合适？我现在六十万\n\n助手：建议把下限调到 80 万。" == a for a in llm.asked)
    titles = {c["id"]: c["title"] for c in client.get("/api/chat/conversations").json()}
    assert titles[first] == "薪资下限的设定建议" and titles[second] == "换个话题" and silent not in titles
    llm.asked.clear()
    askme.name_conversations(conn, llm, "m", 1)
    assert len(llm.asked) == 1  # only the one that has none yet
