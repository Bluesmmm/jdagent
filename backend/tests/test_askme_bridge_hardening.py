"""Batch 2 hardening tests for deploy/askme_bridge.py and backend/app/askme.py."""
from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import os
import signal
import socket
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from pathlib import Path

import pytest

from app import askme, db
from app.auth import create_user

BRIDGE_PATH = Path(__file__).resolve().parents[2] / "deploy" / "askme_bridge.py"


def _load_bridge_module():
    spec = importlib.util.spec_from_file_location("askme_bridge_test_mod", BRIDGE_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


HARDENING_FAKE_CLAUDE = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, subprocess, sys, time
    args = sys.argv[1:]
    prompt = sys.stdin.read()
    sid = args[args.index("--resume" if "--resume" in args else "--session-id") + 1]
    record = os.path.expanduser(f"~/.claude/projects/-work/{sid}.jsonl")
    if "--resume" in args and not os.path.exists(record):
        print(f"No conversation found with session ID: {sid}", file=sys.stderr)
        sys.exit(1)
    os.makedirs(os.path.dirname(record), exist_ok=True)
    with open(record, "a", encoding="utf-8") as f:
        f.write("turn\\n")
    has_snap_off = False
    for i in range(len(args) - 1):
        if args[i] == "--system-prompt-snapshot" and args[i + 1] == "off":
            has_snap_off = True
    def out(obj): print(json.dumps(obj, ensure_ascii=False), flush=True)
    if "SPAWN_SLEEP" in prompt:
        pid_file = prompt.split("SPAWN_SLEEP:", 1)[1].strip()
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        with open(pid_file, "w", encoding="utf-8") as f:
            f.write(f"{os.getpid()} {child.pid} {os.getpgrp()}")
        out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "part1"}}})
        for _ in range(300):
            time.sleep(0.1)
            out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "tick"}}})
        sys.exit(0)
    if "BAD_USAGE_TYPES" in prompt:
        out({"type": "result", "is_error": False, "result": "ok",
             "usage": "not-a-dict", "modelUsage": 123,
             "duration_ms": 42, "num_turns": True, "total_cost_usd": 0.12})
        sys.exit(0)
    if "BOOL_USAGE" in prompt:
        out({"type": "result", "is_error": False, "result": "ok",
             "usage": {"input_tokens": 11, "output_tokens": 5, "cache_read_input_tokens": 2, "bad_bool": True},
             "modelUsage": {"glm-5.4": {"inputTokens": 11}},
             "duration_ms": True, "num_turns": 3, "total_cost_usd": False})
        sys.exit(0)
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}}})
    out({"type": "result", "is_error": False, "result": f"snap_off={has_snap_off}"})
''')


def _send_bridge(sock: Path, req: dict) -> list[dict]:
    s = socket.socket(socket.AF_UNIX)
    s.connect(str(sock))
    s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
    data = b""
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
    s.close()
    return [json.loads(line) for line in data.decode("utf-8").splitlines() if line]


@pytest.fixture
def hardening_bridge():
    home = Path(tempfile.mkdtemp(dir="/tmp"))
    claude = home / "claude"
    claude.write_text(HARDENING_FAKE_CLAUDE, encoding="utf-8")
    claude.chmod(0o755)
    sock = home / "h.sock"
    stderr_path = home / "bridge.stderr"
    stderr_f = open(stderr_path, "w+", encoding="utf-8")
    proc = subprocess.Popen(
        [
            sys.executable,
            str(BRIDGE_PATH),
            "--socket",
            str(sock),
            "--claude",
            str(claude),
            "--workdir",
            str(home / "work"),
            "--allow-uid",
            str(os.getuid()),
        ],
        env={**os.environ, "HOME": str(home)},
        stderr=stderr_f,
        stdout=subprocess.DEVNULL,
    )
    for _ in range(100):
        if sock.exists():
            break
        time.sleep(0.05)
    yield sock, home, stderr_path
    proc.terminate()
    proc.wait(timeout=5)
    stderr_f.close()


SID_A = "11111111-1111-4111-8111-111111111111"
SID_B = "22222222-2222-4222-8222-222222222222"


def _make_handler(mod, request_sock, *, claude="/bin/false", workdir="/tmp", send_fn=None):
    handler = mod.Handler.__new__(mod.Handler)
    handler.request = request_sock
    handler.rfile = None  # Poisoned: _peer_closed must use self.request, never self.rfile
    handler.wfile = io.BytesIO()
    handler.server = type("Srv", (), {"claude": claude, "workdir": workdir, "allowed_uids": {os.getuid()}})()
    if send_fn is not None:
        handler.send = send_fn
    return handler


def test_snapshot_off_only_for_strict_true_non_search(hardening_bridge):
    sock, _home, _stderr = hardening_bridge
    assert _send_bridge(sock, {"session_id": SID_A, "resume": False, "snapshot_off": True, "system": "s", "prompt": "p"})[-1]["text"] == "snap_off=True"
    for val in (False, None, 1, "true", ["yes"]):
        req = {"session_id": SID_A, "resume": True, "system": "s", "prompt": "p"}
        if val is not None:
            req["snapshot_off"] = val
        assert _send_bridge(sock, req)[-1]["text"] == "snap_off=False"
    # search=True must never pass --system-prompt-snapshot off
    assert _send_bridge(sock, {"session_id": SID_B, "search": True, "snapshot_off": True, "system": "s", "prompt": "p"})[-1]["text"] == "snap_off=False"


def test_session_lock_before_slots_shared_budget_and_refcount_cleanup(monkeypatch):
    mod = _load_bridge_module()
    monkeypatch.setattr(mod, "WAIT_FOR_SLOT", 0.35)
    events: list[str] = []

    class RecordingSlots:
        def __init__(self):
            self.timeouts: list[float] = []

        def acquire(self, timeout=None):
            events.append("slot_acquire")
            self.timeouts.append(timeout)
            return True

        def release(self):
            events.append("slot_release")

    rec_slots = RecordingSlots()
    monkeypatch.setattr(mod, "slots", rec_slots)

    def fake_run(self, session_id, resume, system, prompt, search=False, snapshot_off=False, lock_wait_ms=0, slot_wait_ms=0):
        events.append(f"run:{session_id[:4]}:{search}:{lock_wait_ms}:{slot_wait_ms}")
        if not search:
            # Session lock must still be held while run() executes
            assert session_id in mod._session_locks
        time.sleep(0.15)
        self.send({"type": "done", "text": "ok"})

    monkeypatch.setattr(mod.Handler, "run", fake_run)
    monkeypatch.setattr(mod, "peer_uid", lambda _sock: os.getuid())

    def invoke(req):
        h = _make_handler(mod, object())
        h.rfile = io.BytesIO((json.dumps(req) + "\n").encode("utf-8"))
        h.handle()
        return h.wfile.getvalue().decode("utf-8")

    # Two concurrent non-search requests on same SID: second waits for session_lock and gets remaining shared budget (< 0.35)
    t1 = threading.Thread(target=invoke, args=({"session_id": SID_A, "resume": False, "system": "s", "prompt": "1"},))
    t2 = threading.Thread(target=invoke, args=({"session_id": SID_A, "resume": False, "system": "s", "prompt": "2"},))
    t1.start()
    time.sleep(0.03)
    t2.start()
    t1.join(timeout=2)
    t2.join(timeout=2)
    assert len(rec_slots.timeouts) == 2
    assert rec_slots.timeouts[1] < 0.25  # strictly consumed from shared deadline, not reset to 0.35
    assert mod._session_locks == {}

    # search=True bypasses _session_locks even while SID_A is locked
    holder, _ = mod._acquire_session_lock(SID_A, time.monotonic() + 1.0)
    assert holder is not None
    try:
        out = invoke({"session_id": SID_A, "search": True, "system": "s", "prompt": "q"})
        assert '"type": "done"' in out
    finally:
        mod._release_session_lock(SID_A, holder)
    assert mod._session_locks == {}

    # Lock timeout decrements refcount cleanly and logs lock_timeout
    holder2, _ = mod._acquire_session_lock(SID_A, time.monotonic() + 1.0)
    assert holder2 is not None
    logged: list[dict] = []
    monkeypatch.setattr(mod, "_log_event", lambda **kw: logged.append(kw))
    monkeypatch.setattr(mod, "WAIT_FOR_SLOT", 0.05)
    try:
        out = invoke({"session_id": SID_A, "resume": False, "system": "s", "prompt": "blocked"})
        assert "繁忙" in out
        assert mod._session_locks[SID_A][1] == 1  # only holder2 remains
        assert any(e["event"] == "lock_timeout" and e["session_id"] == SID_A[:8] for e in logged)
    finally:
        mod._release_session_lock(SID_A, holder2)
    assert mod._session_locks == {}

    # Verify _release_session_lock releases lock BEFORE taking _locks_guard
    class CheckingLock:
        def __init__(self):
            self.released = False

        def acquire(self, timeout=None):
            return True

        def release(self):
            assert not mod._locks_guard.locked()
            self.released = True

    cl = CheckingLock()
    with mod._locks_guard:
        mod._session_locks[SID_B] = [cl, 1]
    mod._release_session_lock(SID_B, cl)
    assert cl.released and SID_B not in mod._session_locks


def test_dead_connection_probe_on_request_socket(monkeypatch):
    mod = _load_bridge_module()
    logged: list[dict] = []
    monkeypatch.setattr(mod, "_log_event", lambda **kw: logged.append(kw))
    popen_calls: list[list[str]] = []

    def fake_popen(*args, **kwargs):
        popen_calls.append(list(args[0]))
        raise RuntimeError("reached_popen")

    monkeypatch.setattr(mod.subprocess, "Popen", fake_popen)

    class FakeSock:
        def __init__(self, behavior):
            self.behavior = behavior
            self.calls = []

        def recv(self, n, flags):
            self.calls.append((n, flags))
            if isinstance(self.behavior, Exception):
                raise self.behavior
            return self.behavior

    # BlockingIOError means alive -> proceeds to Popen
    alive_sock = FakeSock(BlockingIOError())
    h_alive = _make_handler(mod, alive_sock)
    with pytest.raises(RuntimeError, match="reached_popen"):
        h_alive.run(SID_A, False, "sys", "hi", lock_wait_ms=7, slot_wait_ms=9)
    assert alive_sock.calls == [(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)]
    assert len(popen_calls) == 1

    # b"" and ConnectionResetError mean dead -> abort before Popen and log structured event
    for behavior in (b"", ConnectionResetError("reset")):
        logged.clear()
        popen_calls.clear()
        dead_sock = FakeSock(behavior)
        h_dead = _make_handler(mod, dead_sock)
        h_dead.run(SID_A, False, "sys", "hi", lock_wait_ms=12, slot_wait_ms=34)
        assert popen_calls == []
        assert dead_sock.calls == [(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)]
        assert logged == [{
            "event": "dead_connection",
            "session_id": SID_A[:8],
            "resume": False,
            "snapshot_off": False,
            "lock_wait_ms": 12,
            "slot_wait_ms": 34,
        }]


def test_forget_dedup_sorted_shared_deadline_and_no_partial_unlink(monkeypatch):
    mod = _load_bridge_module()
    order: list[str] = []
    orig_acquire = mod._acquire_session_lock
    orig_delete = mod.delete_records
    unlinked: list[list[str]] = []

    def spy_acquire(sid, deadline):
        order.append(sid)
        return orig_acquire(sid, deadline)

    monkeypatch.setattr(mod, "_acquire_session_lock", spy_acquire)
    monkeypatch.setattr(mod, "delete_records", lambda sids: unlinked.append(list(sids)))

    h = _make_handler(mod, object())
    h.forget([SID_B, SID_A, SID_B])
    assert order == [SID_A, SID_B]
    assert unlinked == [[SID_A, SID_B]]
    assert json.loads(h.wfile.getvalue()) == {"type": "done"}
    assert mod._session_locks == {}

    # When SID_B is held past FORGET_WAIT, forget releases SID_A and never unlinks any file
    unlinked.clear()
    order.clear()
    monkeypatch.setattr(mod, "FORGET_WAIT", 0.08)
    holder, _ = orig_acquire(SID_B, time.monotonic() + 1.0)
    assert holder is not None
    try:
        h2 = _make_handler(mod, object())
        h2.forget([SID_B, SID_A, SID_B])
        assert order == [SID_A, SID_B]
        assert unlinked == []
        assert "繁忙" in json.loads(h2.wfile.getvalue())["message"]
        assert SID_A not in mod._session_locks
        assert mod._session_locks[SID_B][1] == 1
    finally:
        mod._release_session_lock(SID_B, holder)
    assert mod._session_locks == {}
    monkeypatch.setattr(mod, "delete_records", orig_delete)


def test_killpg_start_new_session_kill_lock_no_wait_and_popen_failure_cleanup(hardening_bridge, monkeypatch):
    sock, home, _stderr = hardening_bridge
    pid_file = home / "pids.txt"
    s = socket.socket(socket.AF_UNIX)
    s.connect(str(sock))
    s.sendall((json.dumps({"session_id": SID_A, "resume": False, "system": "s", "prompt": f"SPAWN_SLEEP:{pid_file}"}) + "\n").encode())
    first = json.loads(s.recv(4096).decode().splitlines()[0])
    assert first == {"type": "delta", "text": "part1"}
    parent_pid, child_pid, pgid = (int(x) for x in pid_file.read_text().split())
    assert parent_pid == pgid  # start_new_session=True put fake claude in its own process group
    s.close()

    # Wait briefly for bridge to kill the whole process group and reap
    for _ in range(40):
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)
    # Orphan .jsonl of failed/disconnected first turn must be deleted
    assert list((home / ".claude" / "projects").rglob("*.jsonl")) == []

    # Verify kill_lock is not held during proc.wait() and Popen failure cleans system_file
    mod = _load_bridge_module()
    created_files: list[str] = []
    orig_ntf = mod.tempfile.NamedTemporaryFile

    def spy_ntf(*args, **kwargs):
        f = orig_ntf(*args, **kwargs)
        created_files.append(f.name)
        return f

    monkeypatch.setattr(mod.tempfile, "NamedTemporaryFile", spy_ntf)
    monkeypatch.setattr(mod, "_peer_closed", lambda _sock: False)
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError("exec failed")))
    h = _make_handler(mod, object())
    with pytest.raises(OSError, match="exec failed"):
        h.run(SID_A, False, "sys", "hi")
    assert len(created_files) == 1
    assert not os.path.exists(created_files[0])

    # Confirm kill_lock is released before proc.wait()
    lock_free_during_wait = []
    orig_lock = mod.threading.Lock
    created_locks: list = []

    def spy_lock():
        lk = orig_lock()
        created_locks.append(lk)
        return lk

    class QuickProc:
        pid = 999999
        returncode = 0

        def __init__(self, *a, **k):
            self.stdin = io.StringIO()
            self.stdout = io.StringIO(json.dumps({"type": "result", "is_error": False, "result": "ok"}) + "\n")
            self.stderr = io.StringIO("")

        def wait(self):
            # The kill_lock created inside run() must be acquirable during proc.wait()
            kill_lk = created_locks[-1]
            got = kill_lk.acquire(blocking=False)
            lock_free_during_wait.append(got)
            if got:
                kill_lk.release()
            return 0

    monkeypatch.setattr(mod.threading, "Lock", spy_lock)
    monkeypatch.setattr(mod.subprocess, "Popen", QuickProc)
    h2 = _make_handler(mod, object())
    h2.run(SID_B, False, "sys", "hi")
    assert lock_free_during_wait == [True]


def test_stdin_write_broken_pipe_drains_stdout_errors_and_cleans_new_session(monkeypatch, tmp_path):
    mod = _load_bridge_module()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(mod, "_peer_closed", lambda _sock: False)
    logged: list[dict] = []
    monkeypatch.setattr(mod, "_log_event", lambda **kw: logged.append(kw))
    call_order: list[str] = []

    def make_record(sid):
        p = tmp_path / ".claude" / "projects" / "-work" / f"{sid}.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
        return p

    class BrokenStdin:
        def __init__(self):
            self.closed = False

        def write(self, _data):
            raise BrokenPipeError("early exit")

        def close(self):
            self.closed = True
            call_order.append("stdin_close")

    class EarlyExitProc:
        pid = 123456
        returncode = 2

        def __init__(self, *a, **k):
            assert k.get("start_new_session") is True
            self.stdin = BrokenStdin()
            self.stdout = io.StringIO(json.dumps({"type": "result", "is_error": True, "result": "CLI bad option"}) + "\n")
            self.stderr = io.StringIO("bad flag detail\n")

        def wait(self):
            call_order.append("wait")
            return 2

    monkeypatch.setattr(mod.subprocess, "Popen", EarlyExitProc)
    monkeypatch.setattr(mod, "_kill_proc_group", lambda *a: call_order.append("killpg"))

    # resume=False: drains stdout JSON error, kills before wait, sends error, deletes .jsonl
    rec_new = make_record(SID_A)
    sent: list[dict] = []
    h = _make_handler(mod, object(), send_fn=lambda obj: sent.append(obj))
    h.run(SID_A, False, "sys", "secret-prompt")
    assert call_order == ["stdin_close", "killpg", "wait"]
    assert sent == [{"type": "error", "message": "助手服务异常，请稍后重试", "detail": "CLI bad option"}]
    assert not rec_new.exists()
    assert any(e["event"] == "turn_error" and e["stdin_failed"] is True for e in logged)

    # resume=True: keeps existing .jsonl
    rec_resume = make_record(SID_B)
    call_order.clear()
    sent.clear()
    h2 = _make_handler(mod, object(), send_fn=lambda obj: sent.append(obj))
    h2.run(SID_B, True, "sys", "secret-prompt")
    assert rec_resume.exists()


def test_client_disconnect_phases_and_delivered_semantics(monkeypatch, tmp_path):
    mod = _load_bridge_module()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(mod, "_peer_closed", lambda _sock: False)
    logged: list[dict] = []
    monkeypatch.setattr(mod, "_log_event", lambda **kw: logged.append(kw))
    monkeypatch.setattr(mod, "_kill_proc_group", lambda *a: None)

    def make_record(sid):
        p = tmp_path / ".claude" / "projects" / "-work" / f"{sid}.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
        return p

    def make_proc(lines):
        class StubProc:
            pid = 888888
            returncode = 0

            def __init__(self, *a, **k):
                self.stdin = io.StringIO()
                self.stdout = io.StringIO("".join(json.dumps(x) + "\n" for x in lines))
                self.stderr = io.StringIO("")

            def wait(self):
                return 0

        return StubProc

    delta_and_done = [
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "d1"}}},
        {"type": "result", "is_error": False, "result": "final"},
    ]
    error_result = [{"type": "result", "is_error": True, "result": "err"}]

    # 1. Disconnect during delta (ConnectionAbortedError), resume=False -> deletes .jsonl
    rec = make_record(SID_A)
    monkeypatch.setattr(mod.subprocess, "Popen", make_proc(delta_and_done))
    h = _make_handler(mod, object(), send_fn=lambda obj: (_ for _ in ()).throw(ConnectionAbortedError()))
    h.run(SID_A, False, "sys", "p")
    assert not rec.exists()
    assert logged[-1]["event"] == "client_disconnected" and logged[-1]["phase"] == "delta"

    # 2. Disconnect during send(error) (BrokenPipeError), resume=False -> deletes .jsonl
    rec = make_record(SID_A)
    monkeypatch.setattr(mod.subprocess, "Popen", make_proc(error_result))
    h = _make_handler(mod, object(), send_fn=lambda obj: (_ for _ in ()).throw(BrokenPipeError()))
    h.run(SID_A, False, "sys", "p")
    assert not rec.exists()
    assert logged[-1]["event"] == "client_disconnected" and logged[-1]["phase"] == "error"

    # 3. Disconnect during send(done) (ConnectionResetError), resume=False -> delivered stays False, deletes .jsonl
    rec = make_record(SID_A)
    monkeypatch.setattr(mod.subprocess, "Popen", make_proc(delta_and_done))

    def fail_done(obj):
        if obj["type"] == "done":
            raise ConnectionResetError()

    h = _make_handler(mod, object(), send_fn=fail_done)
    h.run(SID_A, False, "sys", "p")
    assert not rec.exists()
    assert logged[-1]["event"] == "client_disconnected" and logged[-1]["phase"] == "done"

    # 4. Same disconnect on resume=True -> NEVER deletes .jsonl
    rec = make_record(SID_B)
    monkeypatch.setattr(mod.subprocess, "Popen", make_proc(delta_and_done))
    h = _make_handler(mod, object(), send_fn=fail_done)
    h.run(SID_B, True, "sys", "p")
    assert rec.exists()

    # 5. Successful send(done), resume=False -> delivered=True, keeps .jsonl
    rec = make_record(SID_A)
    monkeypatch.setattr(mod.subprocess, "Popen", make_proc(delta_and_done))
    h = _make_handler(mod, object(), send_fn=lambda obj: None)
    h.run(SID_A, False, "sys", "p")
    assert rec.exists()


def test_usage_telemetry_filters_bool_and_structured_logs_omit_secrets(hardening_bridge, monkeypatch):
    sock, _home, stderr_path = hardening_bridge
    secret_prompt = "BOOL_USAGE SECRET_USER_TEXT_12345"
    secret_sys = "SECRET_SYSTEM_PROMPT_67890"
    events = _send_bridge(sock, {"session_id": SID_A, "resume": False, "snapshot_off": True, "system": secret_sys, "prompt": secret_prompt})
    done = events[-1]
    assert done["type"] == "done"
    assert done["usage"]["input_tokens"] == 11
    assert done["modelUsage"] == {"glm-5.4": {"inputTokens": 11}}
    assert done["num_turns"] == 3
    assert "duration_ms" not in done  # bool excluded
    assert "total_cost_usd" not in done  # bool excluded

    events2 = _send_bridge(sock, {"session_id": SID_A, "resume": True, "system": secret_sys, "prompt": "BAD_USAGE_TYPES"})
    done2 = events2[-1]
    assert done2["duration_ms"] == 42
    assert done2["total_cost_usd"] == 0.12
    assert "usage" not in done2  # non-dict excluded
    assert "modelUsage" not in done2  # non-dict excluded
    assert "num_turns" not in done2  # bool excluded

    # Missing session produces session_gone structured log
    gone_events = _send_bridge(sock, {"session_id": SID_B, "resume": True, "system": secret_sys, "prompt": "hello"})
    assert gone_events[-1]["gone"] is True

    time.sleep(0.1)
    log_text = stderr_path.read_text(encoding="utf-8")
    assert "SECRET_USER_TEXT_12345" not in log_text
    assert "SECRET_SYSTEM_PROMPT_67890" not in log_text
    parsed = [json.loads(line) for line in log_text.splitlines() if line.strip().startswith("{")]
    done_logs = [e for e in parsed if e["event"] == "turn_done"]
    assert len(done_logs) == 2
    assert done_logs[0]["session_id"] == SID_A[:8]
    assert done_logs[0]["snapshot_off"] is True
    assert "lock_wait_ms" in done_logs[0] and "slot_wait_ms" in done_logs[0]
    assert done_logs[0]["prompt_chars"] == len(secret_prompt)
    assert done_logs[0]["system_chars"] == len(secret_sys)
    assert "bad_bool" not in done_logs[0]["usage"]
    assert any(e["event"] == "session_gone" and e["session_id"] == SID_B[:8] and "lock_wait_ms" in e for e in parsed)


def test_askme_timeout_on_done_isolation_and_async_cleanup_helpers(tmp_path, monkeypatch, caplog):
    assert askme.BRIDGE_READ_TIMEOUT == 420

    # Local stand-in bridge to verify snapshot_off + on_done exception isolation
    seen_reqs: list[dict] = []
    d = tempfile.mkdtemp(dir="/tmp")
    sock_path = os.path.join(d, "askme.sock")

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            req = json.loads(self.rfile.readline())
            seen_reqs.append(req)
            self.wfile.write(b'{"type":"delta","text":"hello"}\n')
            self.wfile.write(b'{"type":"done","text":"hello world","duration_ms":17}\n')

    server = socketserver.ThreadingUnixStreamServer(sock_path, Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(askme, "SOCKET", sock_path)
    try:
        db_path = tmp_path / "askme.db"
        conn = db.connect(db_path)
        uid = create_user(conn, "alice", "alice-password")
        cid = askme.new_conversation(conn, uid, "chat")
        on_done_msgs: list[dict] = []

        def boom_on_done(msg):
            on_done_msgs.append(msg)
            raise RuntimeError("on_done failed")

        async def _run():
            deltas = []
            reply = await askme.ask(conn, cid, "sys", "hi", lambda t: _append(deltas, t), snapshot_off=True, on_done=boom_on_done)
            return reply, "".join(deltas)

        async def _append(buf, t):
            buf.append(t)

        reply, streamed = asyncio.run(_run())
        assert reply == "hello world"
        assert streamed == "hello"
        assert seen_reqs[-1]["snapshot_off"] is True
        assert on_done_msgs[-1]["duration_ms"] == 17
        # on_done failure must NOT trigger forget_session
        assert conn.execute("SELECT session_id FROM conversations WHERE id = ?", (cid,)).fetchone()["session_id"] is not None

        # Verify schedule_old_session_cleanup: delete_records BEFORE marking deleted_at
        old_sid = "33333333-3333-4333-8333-333333333333"
        conn.execute(
            "INSERT INTO conversation_old_sessions (session_id, conversation_id, user_id, created_at, deleted_at) VALUES (?, ?, ?, ?, NULL)",
            (old_sid, cid, uid, db.now_iso()),
        )
        conn.commit()
        order: list[str] = []
        orig_mark = askme._mark_old_session_deleted

        def spy_del_ok(sids):
            order.append(f"delete:{sids[0]}")

        def spy_mark(path, sid):
            order.append(f"mark:{sid}")
            orig_mark(path, sid)

        monkeypatch.setattr(askme, "delete_records", spy_del_ok)
        monkeypatch.setattr(askme, "_mark_old_session_deleted", spy_mark)
        askme.schedule_old_session_cleanup(db_path, old_sid)
        assert askme.wait_cleanup_threads(5.0)
        assert order == [f"delete:{old_sid}", f"mark:{old_sid}"]
        assert conn.execute("SELECT deleted_at FROM conversation_old_sessions WHERE session_id = ?", (old_sid,)).fetchone()["deleted_at"] is not None

        # Failure keeps deleted_at NULL
        old_sid_fail = "44444444-4444-4444-8444-444444444444"
        conn.execute(
            "INSERT INTO conversation_old_sessions (session_id, conversation_id, user_id, created_at, deleted_at) VALUES (?, ?, ?, ?, NULL)",
            (old_sid_fail, cid, uid, db.now_iso()),
        )
        conn.commit()
        monkeypatch.setattr(askme, "delete_records", lambda _sids: (_ for _ in ()).throw(askme.AskMeError("down")))
        askme.schedule_old_session_cleanup(db_path, old_sid_fail)
        assert askme.wait_cleanup_threads(5.0)
        assert conn.execute("SELECT deleted_at FROM conversation_old_sessions WHERE session_id = ?", (old_sid_fail,)).fetchone()["deleted_at"] is None

        # Verify schedule_orphan_session_cleanup (R2-I1): INSERT deleted_at=NULL FIRST, THEN delete_records, THEN mark deleted_at
        orphan_sid = "55555555-5555-4555-8555-555555555555"
        r2_order: list[str] = []

        def spy_del_r2(sids):
            chk = sqlite3.connect(db_path)
            try:
                row = chk.execute("SELECT deleted_at FROM conversation_old_sessions WHERE session_id = ?", (sids[0],)).fetchone()
                assert row is not None and row[0] is None  # MUST already be persisted before delete_records!
            finally:
                chk.close()
            r2_order.append("delete_records")

        def spy_mark_r2(path, sid):
            r2_order.append("mark_deleted")
            orig_mark(path, sid)

        monkeypatch.setattr(askme, "delete_records", spy_del_r2)
        monkeypatch.setattr(askme, "_mark_old_session_deleted", spy_mark_r2)
        askme.schedule_orphan_session_cleanup(db_path, cid, uid, orphan_sid)
        assert askme.wait_cleanup_threads(5.0)
        assert r2_order == ["delete_records", "mark_deleted"]
        assert conn.execute("SELECT deleted_at FROM conversation_old_sessions WHERE session_id = ?", (orphan_sid,)).fetchone()["deleted_at"] is not None

        # R2-I1 failure case: delete_records fails -> registered row remains deleted_at=NULL
        orphan_fail = "66666666-6666-4666-8666-666666666666"
        monkeypatch.setattr(askme, "delete_records", lambda _sids: (_ for _ in ()).throw(askme.AskMeError("down")))
        askme.schedule_orphan_session_cleanup(db_path, cid, uid, orphan_fail)
        assert askme.wait_cleanup_threads(5.0)
        row_fail = conn.execute("SELECT deleted_at FROM conversation_old_sessions WHERE session_id = ?", (orphan_fail,)).fetchone()
        assert row_fail is not None and row_fail["deleted_at"] is None

        # R2-I1 IntegrityError case: physically deleted conversation logs new_sid and cid, still attempts delete_records
        orphan_gone_conv = "77777777-7777-4777-8777-777777777777"
        attempted: list[list[str]] = []
        monkeypatch.setattr(askme, "delete_records", lambda sids: attempted.append(list(sids)))
        caplog.clear()
        askme.schedule_orphan_session_cleanup(db_path, 99999, uid, orphan_gone_conv)
        assert askme.wait_cleanup_threads(5.0)
        assert attempted == [[orphan_gone_conv]]
        assert any(orphan_gone_conv in rec.message and "99999" in rec.message for rec in caplog.records)
        conn.close()
    finally:
        server.shutdown()
