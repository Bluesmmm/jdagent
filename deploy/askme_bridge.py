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
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading

ALLOWED_UIDS = {10001, 0}  # the web container's user, and root for checks
MAX_RUNNING = 3
WAIT_FOR_SLOT = 90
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
                self.forget(req["forget"])
                return
            session_id, system, prompt = req["session_id"], req["system"], req["prompt"]
            search = req.get("search") is True
            resume = bool(req.get("resume")) and not search
            if not (isinstance(session_id, str) and UUID.match(session_id) and isinstance(system, str)
                    and isinstance(prompt, str) and prompt.strip()):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            self.send({"type": "error", "message": "请求格式有误"})
            return
        line, patience = (search_slots, WAIT_FOR_SEARCH) if search else (slots, WAIT_FOR_SLOT)
        if not line.acquire(timeout=patience):
            self.send({"type": "error", "message": "助手服务繁忙，请稍后重试"})
            return
        try:
            self.run(session_id, resume, system, prompt, search)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the board went away; the process was stopped below
        finally:
            line.release()
            if search:
                delete_records([session_id])

    def forget(self, session_ids) -> None:
        if not (isinstance(session_ids, list) and all(isinstance(s, str) and UUID.fullmatch(s) for s in session_ids)):
            raise ValueError
        try:
            delete_records(session_ids)
        except OSError as exc:
            self.send({"type": "error", "message": f"删除失败：{exc.strerror}"})
            return
        self.send({"type": "done"})

    def run(self, session_id: str, resume: bool, system: str, prompt: str, search: bool = False) -> None:
        if resume and not still_has(session_id):
            self.send({"type": "error", "gone": True, "message": "该对话记录已不存在"})
            return
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as f:
            f.write(system)
            system_file = f.name
        args = [self.server.claude, *FLAGS, *(SEARCH if search else CHAT), "--system-prompt-file", system_file,
                "--resume" if resume else "--session-id", session_id]
        proc = subprocess.Popen(args, cwd=self.server.workdir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
        timer = threading.Timer(TIMEOUT, proc.kill)
        timer.start()
        final, failed, err_tail = None, False, []
        seen, read = {}, ""
        stderr_reader = threading.Thread(target=lambda: err_tail.extend(proc.stderr.read().splitlines()[-5:]), daemon=True)
        stderr_reader.start()
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
            for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("type") == "stream_event":
                    event = msg.get("event") or {}
                    delta = event.get("delta") or {}
                    if event.get("type") == "content_block_delta" and delta.get("type") == "text_delta" and delta.get("text"):
                        self.send({"type": "delta", "text": delta["text"]})
                elif msg.get("type") == "user" and search:
                    pages, said = searched(msg)
                    seen.update({p["url"]: p for p in pages})
                    read = (read + "\n" + said)[:MAX_READ]
                elif msg.get("type") == "result":
                    final = msg.get("result")
                    failed = bool(msg.get("is_error"))
            proc.wait()
        except (BrokenPipeError, ConnectionResetError):
            proc.kill()
            raise
        finally:
            timer.cancel()
            try:
                os.unlink(system_file)
            except OSError:
                pass
        stderr_reader.join(timeout=2)
        if final is None or failed or proc.returncode not in (0, None):
            detail = (final if isinstance(final, str) and failed else "") or " ".join(err_tail)[-300:] or f"退出码 {proc.returncode}"
            print(f"a turn failed: {detail}", file=sys.stderr, flush=True)  # journalctl -u askme-bridge
            self.send({"type": "error", "message": "助手服务异常，请稍后重试", "detail": detail})
            if not resume:  # the board starts again with a new session, so nobody will come back to this one
                delete_records([session_id])
            return
        self.send({"type": "done", "text": final, **({"seen": list(seen.values()), "read": read} if search else {})})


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
