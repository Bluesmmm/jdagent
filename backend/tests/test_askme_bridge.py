"""The bridge between the board and the server's Claude Code (deploy/askme_bridge.py), with a stand-in `claude`."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import pytest

BRIDGE = Path(__file__).resolve().parents[2] / "deploy" / "askme_bridge.py"

FAKE_CLAUDE = textwrap.dedent('''\
    #!/usr/bin/env python3
    import glob, json, os, sys, time
    args = sys.argv[1:]
    prompt = sys.stdin.read()
    for old in glob.glob(os.path.expanduser("~/.claude/projects/*/*.jsonl")):  # the clean-up the real one starts with
        if os.path.getmtime(old) < time.time() - 30 * 86400:
            os.unlink(old)
    sid = args[args.index("--resume" if "--resume" in args else "--session-id") + 1]
    record = os.path.expanduser(f"~/.claude/projects/-work/{sid}.jsonl")  # where the real one keeps a session
    if "--resume" in args and not os.path.exists(record):
        print(f"No conversation found with session ID: {sid}", file=sys.stderr)
        sys.exit(1)
    os.makedirs(os.path.dirname(record), exist_ok=True)
    with open(record, "a", encoding="utf-8") as f:
        f.write(prompt)
    system = open(args[args.index("--system-prompt-file") + 1], encoding="utf-8").read()
    mode = "resume" if "--resume" in args else "new"
    tools = args[args.index("--tools") + 1]
    assert tools == "" and "--allowedTools" not in args or tools == args[args.index("--allowedTools") + 1] == "WebSearch"
    if "FAIL" in prompt:
        print(json.dumps({"type": "result", "is_error": True, "result": "API Error: quota"}))
        sys.exit(1)
    def out(obj): print(json.dumps(obj, ensure_ascii=False), flush=True)
    out({"type": "system", "subtype": "init", "tools": []})
    if tools:  # two searches, as the real one reports them
        for n in (1, 2):
            page = {"title": f"网页 {n}", "url": f"https://site.example/{n}"}
            out({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": f"搜到的内容 {n}"}]},
                 "tool_use_result": {"query": "q", "results": [{"tool_use_id": "t", "content": [page, {"title": "同一页", "url": "https://site.example/0"}]}, "一段文字"]}})
    for piece in ["收到：", prompt[:6], "。"]:
        out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": piece}}})
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hmm"}}})
    out({"type": "result", "is_error": False, "result": f"收到：{prompt[:6]}。|{mode}|{system}"})
''')


@pytest.fixture
def bridge():
    home = Path(tempfile.mkdtemp(dir="/tmp"))
    claude = home / "claude"
    claude.write_text(FAKE_CLAUDE, encoding="utf-8")
    claude.chmod(0o755)
    sock = home / "b.sock"
    # A home of its own: the bridge deletes records in ~/.claude, which must never be this machine's.
    proc = subprocess.Popen([sys.executable, str(BRIDGE), "--socket", str(sock), "--claude", str(claude),
                             "--workdir", str(home / "work"), "--allow-uid", str(os.getuid())],
                            env={**os.environ, "HOME": str(home)})
    for _ in range(100):
        if sock.exists():
            break
        time.sleep(0.05)
    yield sock
    proc.terminate()
    proc.wait(timeout=5)


def ask(sock, request: dict) -> list[dict]:
    s = socket.socket(socket.AF_UNIX)
    s.connect(str(sock))
    s.sendall((json.dumps(request, ensure_ascii=False) + "\n").encode())
    data = b""
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
    s.close()
    return [json.loads(line) for line in data.decode().splitlines() if line]


SID = "06b51fd8-a12e-4bee-a194-85160566c3dc"


def test_a_turn_streams_the_reply_and_passes_the_system_prompt_by_file(bridge):
    events = ask(bridge, {"session_id": SID, "resume": False, "system": "你是求职助手", "prompt": "后训练是什么呀"})
    assert [e["type"] for e in events] == ["delta", "delta", "delta", "done"]  # thinking is not passed on
    assert "".join(e["text"] for e in events[:3]) == "收到：后训练是什么。"  # the stand-in echoes 6 characters
    assert events[-1]["text"] == "收到：后训练是什么。|new|你是求职助手"
    again = ask(bridge, {"session_id": SID, "resume": True, "system": "s", "prompt": "继续"})
    assert again[-1]["text"].endswith("|resume|s")


def test_a_searching_turn_says_what_it_saw_and_is_not_kept(bridge):
    [done] = [e for e in ask(bridge, {"session_id": SID, "search": True, "resume": True, "system": "s", "prompt": "查一下"}) if e["type"] == "done"]
    assert done["text"].endswith("|new|s")  # always a turn of its own
    assert [p["url"] for p in done["seen"]] == ["https://site.example/1", "https://site.example/0", "https://site.example/2"]
    assert "搜到的内容 1" in done["read"] and "搜到的内容 2" in done["read"]
    assert list((bridge.parent / ".claude" / "projects").rglob("*.jsonl")) == []
    assert "seen" not in ask(bridge, {"session_id": SID, "resume": False, "system": "s", "prompt": "你好"})[-1]  # a chat can't search


def test_errors_and_bad_requests_come_back_as_errors(bridge):
    assert ask(bridge, {"session_id": SID, "resume": False, "system": "s", "prompt": "FAIL please"})[-1] == \
        {"type": "error", "message": "助手服务异常，请稍后重试", "detail": "API Error: quota"}  # why is for the log
    assert ask(bridge, {"session_id": "not-a-uuid", "system": "s", "prompt": "x"})[-1]["message"] == "请求格式有误"
    assert ask(bridge, {"session_id": SID, "system": "s", "prompt": "   "})[-1]["message"] == "请求格式有误"


def test_a_deleted_chat_leaves_no_record_behind(bridge):
    other = "7d5c4f0e-2f0b-4c0e-9d57-0d3f6a1b2c3d"
    records = bridge.parent / ".claude" / "projects"
    kept = lambda: sorted(p.stem for p in records.rglob("*.jsonl"))  # noqa: E731
    for sid in (SID, other):
        ask(bridge, {"session_id": sid, "resume": False, "system": "s", "prompt": "你好"})
    assert kept() == [SID, other]
    for bad in (["../" + SID], ["*"], [SID, "x"], SID, None):
        assert ask(bridge, {"forget": bad}) == [{"type": "error", "message": "请求格式有误"}]
    assert kept() == [SID, other]
    assert ask(bridge, {"forget": [SID]}) == [{"type": "done"}]
    assert kept() == [other]
    assert ask(bridge, {"forget": [SID]}) == [{"type": "done"}]  # already gone is fine


def test_a_first_turn_that_fails_leaves_no_record(bridge):
    records = bridge.parent / ".claude" / "projects" / "-work"
    ask(bridge, {"session_id": SID, "resume": False, "system": "s", "prompt": "FAIL please"})
    assert list(records.iterdir()) == []  # the board starts again with a new session
    ask(bridge, {"session_id": SID, "resume": False, "system": "s", "prompt": "你好"})
    ask(bridge, {"session_id": SID, "resume": True, "system": "s", "prompt": "FAIL please"})
    assert [p.stem for p in records.iterdir()] == [SID]  # a later turn that fails keeps what was said before


def test_a_session_claude_code_has_deleted_is_reported_as_gone(bridge):
    records = bridge.parent / ".claude" / "projects" / "-work"
    assert ask(bridge, {"session_id": SID, "resume": True, "system": "s", "prompt": "还在吗"}) == \
        [{"type": "error", "gone": True, "message": "该对话记录已不存在"}]
    assert not records.exists()  # Claude Code wasn't even started
    # One that is a day past its month but still there goes on: it counts as used before Claude Code cleans up.
    ask(bridge, {"session_id": SID, "resume": False, "system": "s", "prompt": "你好"})
    month_old = time.time() - 31 * 86400
    os.utime(records / f"{SID}.jsonl", (month_old, month_old))
    assert ask(bridge, {"session_id": SID, "resume": True, "system": "s", "prompt": "还在吗"})[-1]["text"].endswith("|resume|s")


def test_only_allowed_users_may_use_it(tmp_path):
    home = Path(tempfile.mkdtemp(dir="/tmp"))
    sock = home / "c.sock"
    proc = subprocess.Popen([sys.executable, str(BRIDGE), "--socket", str(sock), "--claude", "/bin/false",
                             "--workdir", str(home / "w")])  # this test's user is not allowed (unless it runs as root)
    try:
        for _ in range(100):
            if sock.exists():
                break
            time.sleep(0.05)
        if os.getuid() in (0, 10001):
            pytest.skip("runs as an allowed user")
        assert ask(sock, {"session_id": SID, "system": "s", "prompt": "x"}) == [{"type": "error", "message": "not allowed"}]
        assert oct(sock.stat().st_mode & 0o777) == "0o666"
    finally:
        proc.terminate()
        proc.wait(timeout=5)
