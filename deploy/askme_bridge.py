#!/usr/bin/env python3
"""Ask Me on the server: runs this machine's Claude Code (as the `dev` user, with its own settings) for the board.

It listens on a Unix socket that only the board's web container reaches (and only its user, uid 10001, may use it).
Each connection sends one JSON line:
    {"session_id": "<uuid>", "resume": false, "system": "<system prompt>", "prompt": "<the user's turn>"}
and gets JSON lines back: {"type": "delta", "text": "..."} while the reply is written, then
{"type": "done", "text": "<the whole reply>"} or {"type": "error", "message": "..."}. The message is what the user sees;
why Claude Code failed is in "detail" and in the service's log. An error has "gone": true when "resume" names a session
Claude Code no longer has (it deletes them 30 days after their last use).
Or it sends {"forget": ["<uuid>", ...]}: Claude Code's own record of those sessions is deleted ({"type": "done"}).
With "search": true the turn may search the web (the board looking into companies and jobs, app/websearch.py): "done" then
also carries "seen", the pages its searches brought ([{"title", "url"}]), and "read", what they said. Nothing of it is
kept, and it waits in a line of its own, so chats never wait for it.

Claude Code runs with no tools at all, or with WebSearch alone: it reads what it is given and writes text, nothing else.
Run by systemd (deploy/askme-bridge.service). Standard library only.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import signal
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time

ALLOWED_UIDS = {10001, 0}  # the web container's user, and root for checks
MAX_RUNNING = 3
WAIT_FOR_SLOT = 90
FORGET_WAIT = 5.0
TIMEOUT = 300
SEARCHING = 2  # turns that search the web, at once
WAIT_FOR_SEARCH = 600
MAX_READ = 60_000
MAX_LINE = 4_000_000
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
FLAGS = ["-p", "--disable-slash-commands", "--strict-mcp-config", "--setting-sources", "user", "--output-format",
         "stream-json", "--verbose"]
CHAT = ["--tools", "", "--include-partial-messages"]
SEARCH = ["--tools", "WebSearch", "--allowedTools", "WebSearch"]

slots = threading.BoundedSemaphore(MAX_RUNNING)
search_slots = threading.BoundedSemaphore(SEARCHING)
_locks_guard = threading.Lock()
_session_locks: dict[str, list] = {}  # session_id -> [threading.Lock, refcount]


def _log_event(**fields) -> None:
    print(json.dumps(fields, ensure_ascii=False, separators=(",", ":")), file=sys.stderr, flush=True)


def _acquire_session_lock(session_id: str, deadline: float) -> tuple[threading.Lock | None, int]:
    t0 = time.monotonic()
    with _locks_guard:
        entry = _session_locks.get(session_id)
        if entry is None:
            entry = [threading.Lock(), 0]
            _session_locks[session_id] = entry
        entry[1] += 1
        lock = entry[0]
    try:
        remaining = deadline - time.monotonic()
        got = remaining > 0 and lock.acquire(timeout=remaining)
    except BaseException:
        with _locks_guard:
            entry[1] -= 1
            if entry[1] <= 0 and _session_locks.get(session_id) is entry:
                _session_locks.pop(session_id, None)
        raise
    wait_ms = int((time.monotonic() - t0) * 1000)
    if not got:
        with _locks_guard:
            entry[1] -= 1
            if entry[1] <= 0 and _session_locks.get(session_id) is entry:
                _session_locks.pop(session_id, None)
        return None, wait_ms
    return lock, wait_ms


def _release_session_lock(session_id: str, lock: threading.Lock) -> None:
    lock.release()
    with _locks_guard:
        entry = _session_locks.get(session_id)
        if entry is not None and entry[0] is lock:
            entry[1] -= 1
            if entry[1] <= 0:
                _session_locks.pop(session_id, None)


def _peer_closed(sock: socket.socket) -> bool:
    try:
        peek = sock.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
    except BlockingIOError:
        return False
    except (ConnectionError, OSError):
        return True
    return peek == b""


def _kill_proc_group(proc: subprocess.Popen, kill_lock: threading.Lock, state: dict) -> None:
    with kill_lock:
        if state["reaped"]:
            return
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
            pass


def _extract_usage_fields(msg: dict) -> dict:
    out: dict = {}
    for key in ("usage", "modelUsage"):
        val = msg.get(key)
        if isinstance(val, dict):
            out[key] = val
    for key in ("duration_ms", "num_turns", "total_cost_usd"):
        val = msg.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            out[key] = val
    return out


def records(session_id: str) -> list[str]:
    """Claude Code keeps everything said in a session in ~/.claude/projects/<project>/<session id>.jsonl."""
    projects = os.path.expanduser("~/.claude/projects")
    return glob.glob(os.path.join(glob.escape(projects), "*", f"{session_id}.jsonl"))


def delete_records(session_ids: list[str]) -> None:
    for sid in session_ids:  # one that is already gone is fine
        for path in records(sid):
            os.unlink(path)


def still_has(session_id: str) -> bool:
    """Whether Claude Code still has this session. If so it counts as used from now: as it starts, Claude Code deletes
    the records whose files are over 30 days old, and must not take the one it is about to continue."""
    kept = records(session_id)
    for path in kept:
        os.utime(path)
    return bool(kept)


def searched(msg: dict) -> tuple[list[dict], str]:
    """What a web search brought: the pages, and the text it gave the model about them."""
    result = msg.get("tool_use_result")
    parts = result.get("results") if isinstance(result, dict) else None
    pages = [{"title": str(p.get("title") or "")[:300], "url": str(p["url"])[:1000]} for part in parts or [] if isinstance(part, dict)
             for p in part.get("content") or [] if isinstance(p, dict) and p.get("url")]
    said = []
    content = (msg.get("message") or {}).get("content")
    for block in content if isinstance(content, list) else []:
        if isinstance(block, dict) and block.get("type") == "tool_result":
            text = block.get("content")
            said.append(text if isinstance(text, str) else "\n".join(str(t.get("text") or "") for t in text or [] if isinstance(t, dict)))
    return pages, "\n".join(said)


def peer_uid(sock: socket.socket) -> int:
    """The user id of the process on the other end of the socket (Linux SO_PEERCRED; macOS LOCAL_PEERCRED for tests)."""
    if hasattr(socket, "SO_PEERCRED"):
        _, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        return uid
    raw = sock.getsockopt(getattr(socket, "SOL_LOCAL", 0), getattr(socket, "LOCAL_PEERCRED", 1), 76)  # struct xucred
    return struct.unpack_from("II", raw)[1]


class Handler(socketserver.StreamRequestHandler):
    server: "Bridge"

    def send(self, obj: dict) -> None:
        self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        self.wfile.flush()

    def handle(self) -> None:
        if peer_uid(self.request) not in self.server.allowed_uids:
            self.send({"type": "error", "message": "not allowed"})
            return
        try:
            req = json.loads(self.rfile.readline(MAX_LINE))
            if "forget" in req:
                try:
                    self.forget(req["forget"])
                except ConnectionError:
                    pass
                return
            session_id, system, prompt = req["session_id"], req["system"], req["prompt"]
            search = req.get("search") is True
            resume = bool(req.get("resume")) and not search
            snapshot_off = (not search) and (req.get("snapshot_off") is True)
            if not (isinstance(session_id, str) and UUID.match(session_id) and isinstance(system, str)
                    and isinstance(prompt, str) and prompt.strip()):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            try:
                self.send({"type": "error", "message": "请求格式有误"})
            except ConnectionError:
                pass
            return
        if search:
            t_slot = time.monotonic()
            got_slot = search_slots.acquire(timeout=WAIT_FOR_SEARCH)
            slot_wait_ms = int((time.monotonic() - t_slot) * 1000)
            if not got_slot:
                _log_event(event="slot_timeout", session_id=session_id[:8], search=True,
                           lock_wait_ms=0, slot_wait_ms=slot_wait_ms)
                try:
                    self.send({"type": "error", "message": "助手服务繁忙，请稍后重试"})
                except ConnectionError:
                    pass
                return
            try:
                self.run(session_id, False, system, prompt, search=True, snapshot_off=False,
                         lock_wait_ms=0, slot_wait_ms=slot_wait_ms)
            except ConnectionError:
                pass
            finally:
                search_slots.release()
                try:
                    delete_records([session_id])
                except OSError as exc:
                    _log_event(event="cleanup_error", session_id=session_id[:8], error=type(exc).__name__)
            return

        deadline = time.monotonic() + WAIT_FOR_SLOT
        session_lock, lock_wait_ms = _acquire_session_lock(session_id, deadline)
        if session_lock is None:
            _log_event(event="lock_timeout", session_id=session_id[:8], resume=resume,
                       snapshot_off=snapshot_off, lock_wait_ms=lock_wait_ms, slot_wait_ms=0)
            try:
                self.send({"type": "error", "message": "助手服务繁忙，请稍后重试"})
            except ConnectionError:
                pass
            return
        got_slot = False
        try:
            t_slot = time.monotonic()
            remaining = deadline - t_slot
            got_slot = remaining > 0 and slots.acquire(timeout=remaining)
            slot_wait_ms = int((time.monotonic() - t_slot) * 1000)
            if not got_slot:
                _log_event(event="slot_timeout", session_id=session_id[:8], resume=resume,
                           snapshot_off=snapshot_off, lock_wait_ms=lock_wait_ms, slot_wait_ms=slot_wait_ms)
                try:
                    self.send({"type": "error", "message": "助手服务繁忙，请稍后重试"})
                except ConnectionError:
                    pass
                return
            self.run(session_id, resume, system, prompt, search=False, snapshot_off=snapshot_off,
                     lock_wait_ms=lock_wait_ms, slot_wait_ms=slot_wait_ms)
        except ConnectionError:
            pass
        finally:
            if got_slot:
                slots.release()
            _release_session_lock(session_id, session_lock)

    def forget(self, session_ids) -> None:
        if not (isinstance(session_ids, list) and all(isinstance(s, str) and UUID.fullmatch(s) for s in session_ids)):
            raise ValueError
        ordered = sorted(set(session_ids))
        deadline = time.monotonic() + FORGET_WAIT
        acquired: list[tuple[str, threading.Lock]] = []
        try:
            for sid in ordered:
                lock, wait_ms = _acquire_session_lock(sid, deadline)
                if lock is None:
                    _log_event(event="forget_lock_timeout", session_id=sid[:8], lock_wait_ms=wait_ms,
                               pending=len(ordered))
                    self.send({"type": "error", "message": "助手服务繁忙，请稍后重试"})
                    return
                acquired.append((sid, lock))
            try:
                delete_records(ordered)
            except OSError as exc:
                _log_event(event="forget_error", count=len(ordered), error=type(exc).__name__)
                self.send({"type": "error", "message": f"删除失败：{exc.strerror}"})
                return
            self.send({"type": "done"})
        finally:
            for sid, lock in reversed(acquired):
                _release_session_lock(sid, lock)

    def run(
        self,
        session_id: str,
        resume: bool,
        system: str,
        prompt: str,
        search: bool = False,
        snapshot_off: bool = False,
        lock_wait_ms: int = 0,
        slot_wait_ms: int = 0,
    ) -> None:
        started = time.monotonic()
        if _peer_closed(self.request):
            _log_event(event="dead_connection", session_id=session_id[:8], resume=resume,
                       snapshot_off=snapshot_off, lock_wait_ms=lock_wait_ms, slot_wait_ms=slot_wait_ms)
            return
        if resume and not still_has(session_id):
            _log_event(event="session_gone", session_id=session_id[:8], resume=resume,
                       snapshot_off=snapshot_off, lock_wait_ms=lock_wait_ms, slot_wait_ms=slot_wait_ms)
            self.send({"type": "error", "gone": True, "message": "该对话记录已不存在"})
            return
        delivered = False
        system_file: str | None = None
        proc: subprocess.Popen | None = None
        timer: threading.Timer | None = None
        stderr_reader: threading.Thread | None = None
        kill_lock = threading.Lock()
        state = {"done": False, "reaped": False, "timed_out": False}
        final, failed, err_tail = None, False, []
        seen, read = {}, ""
        telemetry: dict = {}
        disconnected = False
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as f:
                f.write(system)
                system_file = f.name
            args = [
                self.server.claude,
                *FLAGS,
                *(SEARCH if search else CHAT),
                *(["--system-prompt-snapshot", "off"] if (not search and snapshot_off is True) else []),
                "--system-prompt-file",
                system_file,
                "--resume" if resume else "--session-id",
                session_id,
            ]
            proc = subprocess.Popen(
                args,
                cwd=self.server.workdir,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                bufsize=1,
                start_new_session=True,
            )

            def _on_timeout() -> None:
                with kill_lock:
                    if state["done"] or state["reaped"]:
                        return
                    state["timed_out"] = True
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, OSError):
                        pass

            timer = threading.Timer(TIMEOUT, _on_timeout)
            timer.daemon = True
            timer.start()
            stderr_reader = threading.Thread(
                target=lambda: err_tail.extend(proc.stderr.read().splitlines()[-5:]),
                daemon=True,
            )
            stderr_reader.start()

            stdin_failed = False
            try:
                proc.stdin.write(prompt)
            except (BrokenPipeError, OSError):
                stdin_failed = True
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

            for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("type") == "stream_event":
                    event = msg.get("event") or {}
                    delta = event.get("delta") or {}
                    if event.get("type") == "content_block_delta" and delta.get("type") == "text_delta" and delta.get("text"):
                        try:
                            self.send({"type": "delta", "text": delta["text"]})
                        except ConnectionError:
                            disconnected = True
                            break
                elif msg.get("type") == "user" and search:
                    pages, said = searched(msg)
                    seen.update({p["url"]: p for p in pages})
                    read = (read + "\n" + said)[:MAX_READ]
                elif msg.get("type") == "result":
                    final = msg.get("result")
                    failed = bool(msg.get("is_error"))
                    telemetry = _extract_usage_fields(msg)

            if disconnected or stdin_failed:
                _kill_proc_group(proc, kill_lock, state)
            proc.wait()
            with kill_lock:
                state["done"] = True
                state["reaped"] = True
            if timer is not None:
                timer.cancel()
            if stderr_reader is not None:
                stderr_reader.join(timeout=2)

            if disconnected:
                _log_event(event="client_disconnected", session_id=session_id[:8], resume=resume,
                           snapshot_off=snapshot_off, lock_wait_ms=lock_wait_ms, slot_wait_ms=slot_wait_ms,
                           phase="delta")
                return

            if state["timed_out"]:
                _log_event(event="cli_timeout", session_id=session_id[:8], resume=resume,
                           snapshot_off=snapshot_off, lock_wait_ms=lock_wait_ms, slot_wait_ms=slot_wait_ms,
                           elapsed_ms=int((time.monotonic() - started) * 1000))

            if stdin_failed or final is None or failed or proc.returncode not in (0, None):
                detail = (
                    (final if isinstance(final, str) and failed else "")
                    or " ".join(err_tail)[-300:]
                    or f"退出码 {proc.returncode}"
                )
                _log_event(event="turn_error", session_id=session_id[:8], resume=resume,
                           snapshot_off=snapshot_off, lock_wait_ms=lock_wait_ms, slot_wait_ms=slot_wait_ms,
                           returncode=proc.returncode, stdin_failed=stdin_failed,
                           timed_out=state["timed_out"], detail=detail[:200])
                try:
                    self.send({"type": "error", "message": "助手服务异常，请稍后重试", "detail": detail})
                except ConnectionError:
                    disconnected = True
                    _log_event(event="client_disconnected", session_id=session_id[:8], resume=resume,
                               snapshot_off=snapshot_off, lock_wait_ms=lock_wait_ms, slot_wait_ms=slot_wait_ms,
                               phase="error")
                return

            done_msg = {
                "type": "done",
                "text": final,
                **({"seen": list(seen.values()), "read": read} if search else {}),
                **telemetry,
            }
            try:
                self.send(done_msg)
                delivered = True
            except ConnectionError:
                disconnected = True
                _log_event(event="client_disconnected", session_id=session_id[:8], resume=resume,
                           snapshot_off=snapshot_off, lock_wait_ms=lock_wait_ms, slot_wait_ms=slot_wait_ms,
                           phase="done")
                return
            usage_summary = (
                {k: v for k, v in telemetry["usage"].items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
                if "usage" in telemetry
                else None
            )
            _log_event(
                event="turn_done",
                session_id=session_id[:8],
                resume=resume,
                snapshot_off=snapshot_off,
                lock_wait_ms=lock_wait_ms,
                slot_wait_ms=slot_wait_ms,
                duration_ms=telemetry.get("duration_ms", int((time.monotonic() - started) * 1000)),
                prompt_chars=len(prompt),
                system_chars=len(system),
                usage=usage_summary,
            )
        finally:
            if timer is not None:
                timer.cancel()
            if proc is not None:
                with kill_lock:
                    already_reaped = state["reaped"]
                if not already_reaped:
                    _kill_proc_group(proc, kill_lock, state)
                    proc.wait()
                    with kill_lock:
                        state["done"] = True
                        state["reaped"] = True
                if proc.stdout is not None:
                    try:
                        proc.stdout.close()
                    except OSError:
                        pass
            if stderr_reader is not None and stderr_reader.is_alive():
                stderr_reader.join(timeout=2)
            if proc is not None and proc.stderr is not None and (stderr_reader is None or not stderr_reader.is_alive()):
                try:
                    proc.stderr.close()
                except OSError:
                    pass
            if system_file is not None:
                try:
                    os.unlink(system_file)
                except OSError:
                    pass
            if proc is not None and not search and not resume and not delivered:
                try:
                    delete_records([session_id])
                except OSError as exc:
                    _log_event(event="cleanup_error", session_id=session_id[:8], error=type(exc).__name__)


class Bridge(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path: str, claude: str, workdir: str, allowed_uids: set[int]):
        if os.path.exists(path):
            os.unlink(path)
        super().__init__(path, Handler)
        os.chmod(path, 0o666)  # who may use it is checked per connection (SO_PEERCRED)
        self.claude, self.workdir, self.allowed_uids = claude, workdir, allowed_uids


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--socket", default="/srv/askme/askme.sock")
    parser.add_argument("--claude", default=shutil.which("claude") or os.path.expanduser("~/.local/bin/claude"))
    parser.add_argument("--workdir", default=os.path.expanduser("~/askme-empty"))
    parser.add_argument("--allow-uid", type=int, action="append", default=[])
    args = parser.parse_args()
    os.makedirs(args.workdir, exist_ok=True)
    Bridge(args.socket, args.claude, args.workdir, ALLOWED_UIDS | set(args.allow_uid)).serve_forever()


if __name__ == "__main__":
    main()
