"""HTTP layer: serves the board (prototype_web_demo/) with live data and a small JSON API.

Run: uvicorn app.api:app --host 127.0.0.1 --port 8080
The server only listens on localhost; the public reaches it through Caddy (https://example.com). Everything except
the login page and the ways of signing in needs a signed-in session (auth.py, signin.py).
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlparse

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import admin as admin_page
from . import behavior_events
from . import behavior_memory
from . import bloggers
from . import compaction
from . import custom_sources
from . import db
from . import feedback
from . import following
from . import logins
from . import memory
from . import research
from . import signin
from . import soft_memory
from . import source_config
from . import taste
from . import translate
from .agent import SITES, get_state, set_state, sources_overview
from .agent_run import start_in_background, why_not_now
from .x_source import start_x_in_background
from .auth import (COOKIE, NO_PASSWORD, SESSION_DAYS, AuthError, Throttle, check_login, clean_nickname, create_user,
                   delete_account, display_name, end_session, free_username, has_password, new_session, session_user,
                   set_nickname, set_password, verify_password)
from .db import OWNER_ID, log_event
from .mailer import MailError, mail_ready
from .browser import (BrowserError, LiveSession, abrowser_call, browser_call, context_cookies, context_params,
                      devtools_url, plain_error, settable)
from .board import board_data, board_jobs, site_wishes
from .userprefs import get_profile, onboarded, set_own_sources, set_sources, user_settings as _settings
from . import askme, interview as interview_flow
from .background import scoring_progress, start_user_scoring
from .files import MAX_BYTES, FileError
from .reader import read_upload
from .config import BACKEND_DIR, load_settings
from .feishu import FeishuError
from .feishu_sync import feishu_from_settings, push_jobs
from .llm import GLMClient, LLMError, for_user
from .net import web_client
from .importer import extract_fields, import_items
from .normalize import ago
from .places import locate
from .pipeline import (add_manual, load_resumes, mark_for_rescoring, pending_count, refresh_filters, score_pending,
                       scoring_users, upsert_company)
from .prefs import clean_input, new_names

FRONTEND_DIR = Path(os.environ.get("FRONTEND_DIR", BACKEND_DIR.parent / "prototype_web_demo"))
PUBLIC_PATHS = {"/login", "/i18n.js", "/api/auth/login", "/api/auth/signup", "/api/auth/methods", "/api/auth/address",
                "/api/auth/email/code",
                "/api/auth/email/verify", "/api/auth/github/start", "/api/auth/github/callback", "/api/auth/finish",
                "/favicon.svg", "/favicon.ico", "/apple-touch-icon.png"}
# Only admins: what spends the board's keys on everyone's behalf or changes what everyone gets.
ADMIN_PREFIXES = ("/api/x/", "/api/feishu/", "/api/accounts", "/api/jobs/import", "/api/admin/")
throttle = Throttle()
signups = Throttle(max_fails=5, window=3600)  # new accounts per address per hour
mail_codes = Throttle(max_fails=10, window=3600)  # 验证码 mails per address per hour
GITHUB_STATE = "gh_state"
SCORED_LATER = "岗位已保存，评分暂未完成，系统将在下次更新时自动重试"
log = logging.getLogger("uvicorn.error")  # the container's log: pages only say that something went wrong, why is here

@asynccontextmanager
async def lifespan(_: FastAPI):
    for step in (_tidy_following, _reset_compaction_leases, taste.resume, taste.draw, memory.catch_up, research.catch_up):  # resume: looks that the last restart cut off
        try:
            await run_in_threadpool(step, load_settings())
        except Exception:  # noqa: BLE001 - the site starts either way
            log.exception("at start")
    yield


def _reset_compaction_leases(settings) -> None:
    compaction.reset_running_leases(settings.db_path)


def _tidy_following(settings) -> None:
    conn = db.connect(settings.db_path)
    try:
        if following.on_the_list(conn, settings, OWNER_ID) is not None:
            following.drop_copies(conn)
    finally:
        conn.close()


app = FastAPI(title="专属求职助手", docs_url="/api/docs", openapi_url="/api/openapi.json", lifespan=lifespan)


@app.middleware("http")
async def revalidate_static(request, call_next):
    """Browsers must re-check the board's files on every load, so a deploy is never hidden behind a stale cache."""
    response = await call_next(request)
    response.headers.setdefault("Cache-Control", "no-cache")
    return response


def _user_for(token: str | None) -> dict | None:
    if not token:
        return None
    conn = sqlite3.connect(load_settings().db_path)
    conn.row_factory = sqlite3.Row
    try:
        return session_user(conn, token)
    except sqlite3.Error:  # no tables yet: nobody is signed in
        return None
    finally:
        conn.close()


def _same_origin(headers) -> bool:
    origin = headers.get("origin")
    return not origin or urlparse(origin).netloc == headers.get("host")


@app.middleware("http")
async def require_login(request: Request, call_next):
    """The board is private. Without a session, pages go to the login page and API calls get 401. Changes must
    come from the board's own pages. Everyone changes their own things; only admins change the board's."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and not _same_origin(request.headers):
        return JSONResponse({"detail": "请求来源无效"}, status_code=403)
    if request.url.path in PUBLIC_PATHS:
        return await call_next(request)
    user = await run_in_threadpool(_user_for, request.cookies.get(COOKIE))
    if user is None:
        if request.url.path.startswith("/api/") or request.url.path == "/data.js":
            return JSONResponse({"detail": "请先登录"}, status_code=401)
        return RedirectResponse("/login", status_code=303)
    if request.url.path.startswith(ADMIN_PREFIXES) and user["role"] != "admin":
        return JSONResponse({"detail": "仅限管理员操作"}, status_code=403)
    request.state.user = user
    return await call_next(request)


def get_conn() -> Iterator:
    conn = db.connect(load_settings().db_path)
    try:
        yield conn
    finally:
        conn.close()


_SURFACE_RE = re.compile(r"^[a-z0-9_-]{1,32}$")


_MAX_INT64 = 9223372036854775807


class BehaviorEventIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: Literal["apply_click", "direct_click"]
    job_id: int
    surface: str | None = None

    @field_validator("job_id", mode="before")
    @classmethod
    def _strict_positive_int(cls, v):
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0 or v > _MAX_INT64:
            raise ValueError("job_id 必须为正整数")
        return v

    @field_validator("surface")
    @classmethod
    def _check_surface(cls, v):
        if v is None or v == "":
            return None
        if not _SURFACE_RE.fullmatch(v):
            raise ValueError("非法的 surface 标识")
        return v


def _mirror_behavior(conn: sqlite3.Connection, user_id: int, event_type: str, entity_kind: str, **kwargs) -> None:
    try:
        ev_id = behavior_events.record_event(conn, user_id, event_type, entity_kind, **kwargs)
        if ev_id is not None and event_type in (
            "company_accept",
            "company_dismiss",
            "company_follow",
            "hide_company",
            "hide_job",
            "hide_reason_update",
            "job_bookmark",
            "job_like",
            "job_hide",
            "job_manual_add",
            "apply_click",
            "direct_click",
        ):
            if source_config.memory_behavior_config(conn)["memoryBehaviorEnabled"]:
                cfg = load_settings()
                behavior_memory.maybe_schedule(cfg.db_path, user_id, cfg)
    except Exception:  # noqa: BLE001 - behavior mirroring must never fail primary user actions
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        log.warning("mirroring behavior event %s failed for user %s", event_type, user_id, exc_info=True)


def _mirror_suggestion_event(
    conn: sqlite3.Connection,
    user_id: int,
    event_type: str,
    row: sqlite3.Row,
    *,
    company_id: int | None = None,
) -> None:
    if company_id is None:
        comp = conn.execute("SELECT id FROM companies WHERE lower(name) = lower(?)", (row["name"],)).fetchone()
        company_id = int(comp["id"]) if comp else None
    _mirror_behavior(
        conn,
        user_id,
        event_type,
        "company",
        company_id=company_id,
        company_name=row["name"],
        meta=behavior_events.suggestion_meta(row),
    )


def _job_id(ref: str) -> int:
    m = re.fullmatch(r"(?:job-)?(\d+)", ref)
    if not m:
        raise HTTPException(404, "该岗位不存在")
    return int(m.group(1))


# ---------- sign-in ----------
@app.get("/login")
def login_page(request: Request, step: str = "", conn=Depends(get_conn)) -> Response:
    user = _user_for(request.cookies.get(COOKIE))
    if user and not (step == "nickname" and _nameless(conn, user["id"])):  # signed in just now, with a 昵称 still to pick
        return RedirectResponse("/", status_code=303)
    return FileResponse(FRONTEND_DIR / "login.html", headers={"Cache-Control": "no-cache"})


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=1, max_length=200)


class SignupIn(Credentials):
    nickname: str = Field(min_length=1, max_length=40)


def _address(request: Request) -> str:
    return request.client.host if request.client else "?"


def _session_cookie(resp: Response, conn, user_id: int, request: Request) -> Response:
    resp.set_cookie(COOKIE, new_session(conn, user_id), max_age=SESSION_DAYS * 86400, path="/", httponly=True,
                    samesite="lax", secure=request.url.scheme == "https")
    return resp


def _signed_in(conn, user_id: int, request: Request, how: str = "账号密码") -> JSONResponse:
    log_event(conn, user_id, "login", how)
    return _session_cookie(JSONResponse({"ok": True, "pickNickname": _nameless(conn, user_id)}), conn, user_id, request)


def _nameless(conn, user_id: int) -> bool:
    """Accounts made before there were 昵称, or on the server, pick one as they sign in."""
    row = conn.execute("SELECT nickname FROM users WHERE id = ?", (user_id,)).fetchone()
    return not (row and (row["nickname"] or "").strip())


@app.post("/api/auth/login")
def auth_login(body: Credentials, request: Request, conn=Depends(get_conn)) -> JSONResponse:
    key = body.username.strip().lower()
    wait = throttle.wait_seconds(key)
    if wait:
        raise HTTPException(429, f"尝试次数过多，请在 {max(1, -(-wait // 60))} 分钟后重试")
    user = check_login(conn, body.username, body.password)
    if not user:
        throttle.failed(key)
        raise HTTPException(401, "账号或密码有误")
    throttle.clear(key)
    if user["status"] != "active":
        raise HTTPException(403, "账号正在等待管理员审核")
    return _signed_in(conn, user["id"], request)


@app.post("/api/auth/signup")
def auth_signup(body: SignupIn, request: Request, conn=Depends(get_conn)) -> dict:
    """创建账号 on the login page, with a 昵称: the account can sign in once an admin lets it in."""
    address = _address(request)
    if signups.wait_seconds(address):
        raise HTTPException(429, "创建过于频繁，请稍后重试")
    try:
        uid = create_user(conn, body.username, body.password, pending=True, nickname=body.nickname)
    except AuthError as exc:
        raise HTTPException(422, str(exc)) from exc
    signups.failed(address)
    log_event(conn, uid, "signup", "账号密码")
    return {"ok": True, "pending": True}


@app.get("/api/auth/address")
def auth_address(request: Request) -> dict:
    """The address the board sees for this request: what the per-address limits (sign-ups, 验证码 mails) count. For
    checking the Hong Kong relay (deploy/hk-relay/relay_probe.py): through it, this must be the visitor's own address,
    never the relay's and never one the visitor wrote into a header."""
    return {"address": _address(request)}


@app.get("/api/auth/methods")
def auth_methods() -> dict:
    """Which ways of signing in the login page offers: 邮箱 and GitHub once they are set up on the server."""
    settings = load_settings()
    return {"email": mail_ready(settings), "github": signin.github_ready(settings), "password": True}


class EmailIn(BaseModel):
    email: str = Field(min_length=3, max_length=200)


class EmailCodeIn(EmailIn):
    code: str = Field(min_length=4, max_length=12)


def _email(raw: str) -> str:
    try:
        return signin.normalize_email(raw)
    except signin.SignInError as exc:
        raise HTTPException(422, str(exc)) from exc


def _mail_code(conn, request: Request, email: str) -> dict:
    settings = load_settings()
    if not mail_ready(settings):
        raise HTTPException(503, "邮箱登录尚未开放")
    address = _address(request)
    if mail_codes.wait_seconds(address):
        raise HTTPException(429, "验证码发送过于频繁，请稍后重试")
    try:
        signin.send_code(conn, settings, email)
    except signin.TooSoon as exc:
        raise HTTPException(429, str(exc)) from exc
    except MailError as exc:
        raise HTTPException(502, "验证码发送失败，请稍后重试") from exc
    mail_codes.failed(address)
    return {"ok": True, "resendIn": signin.RESEND_SECONDS}


def _check_mail_code(conn, email: str, code: str) -> None:
    key = f"email:{email}"
    wait = throttle.wait_seconds(key)
    if wait:
        raise HTTPException(429, f"尝试次数过多，请在 {max(1, -(-wait // 60))} 分钟后重试")
    if not signin.check_code(conn, email, code):
        throttle.failed(key)
        raise HTTPException(401, "验证码有误或已过期")
    throttle.clear(key)


@app.post("/api/auth/email/code")
def email_code(body: EmailIn, request: Request, conn=Depends(get_conn)) -> dict:
    """邮箱登录, step one: a six-digit code goes to the address (one a minute at most)."""
    return _mail_code(conn, request, _email(body.email))


@app.post("/api/auth/email/verify")
def email_verify(body: EmailCodeIn, request: Request, conn=Depends(get_conn)) -> Response:
    """Step two: the right code signs you in; an address no account has yet gets a ticket to pick a 昵称 with."""
    email = _email(body.email)
    _check_mail_code(conn, email, body.code)
    row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if row:
        if row["status"] != "active":
            raise HTTPException(403, "账号正在等待管理员审核")
        return _signed_in(conn, row["id"], request, "邮箱")
    name = email.split("@")[0]
    return JSONResponse({"needNickname": True, "name": name[:20],
                         "ticket": signin.make_ticket(conn, "email", email=email, name=name)})


def _public_base(request: Request) -> str:
    return load_settings().public_url or str(request.base_url).rstrip("/")


def _to_login(reason: str) -> RedirectResponse:
    resp = RedirectResponse(f"/login?from=github&result={reason}", status_code=303)
    resp.delete_cookie(GITHUB_STATE, path="/api/auth/github")
    return resp


@app.get("/api/auth/github/start")
def github_start(request: Request, link: int = 0) -> Response:
    """GitHub 登录 (or, signed in with link=1, binding your GitHub account): off to GitHub's own page to agree."""
    settings = load_settings()
    if not signin.github_ready(settings):
        return _to_login("off")
    if link and not _user_for(request.cookies.get(COOKIE)):
        return _to_login("signed-out")
    state = secrets.token_urlsafe(24)
    url = signin.github_authorize_url(settings, state, _public_base(request) + "/api/auth/github/callback",
                                      select_account=bool(link))
    resp = RedirectResponse(url, status_code=303)
    resp.set_cookie(GITHUB_STATE, f"{state}:{'link' if link else 'in'}", max_age=600, path="/api/auth/github",
                    httponly=True, samesite="lax", secure=request.url.scheme == "https")
    return resp


@app.get("/api/auth/github/callback")
def github_callback(request: Request, code: str = "", state: str = "", conn=Depends(get_conn)) -> Response:
    expected, _, mode = (request.cookies.get(GITHUB_STATE) or "").partition(":")
    if not code or not state or not expected or not hmac.compare_digest(state, expected):
        return _to_login("expired")
    settings = load_settings()
    try:
        who = signin.github_identity(settings, code, _public_base(request) + "/api/auth/github/callback")
    except signin.SignInError:
        return _to_login("failed")
    if mode == "link":
        me = _user_for(request.cookies.get(COOKIE))
        if not me:
            return _to_login("signed-out")
        taken = conn.execute("SELECT id FROM users WHERE github_id = ? AND id != ?", (who["id"], me["id"])).fetchone()
        resp = RedirectResponse("/?bound=" + ("github-taken" if taken else "github"), status_code=303)
        if not taken:
            conn.execute("UPDATE users SET github_id = ?, github_login = ? WHERE id = ?", (who["id"], who["login"], me["id"]))
            conn.commit()
            log_event(conn, me["id"], "bind", "GitHub")
        resp.delete_cookie(GITHUB_STATE, path="/api/auth/github")
        return resp
    row = conn.execute("SELECT * FROM users WHERE github_id = ?", (who["id"],)).fetchone()
    if row:
        if row["status"] != "active":
            return _to_login("pending")
        if row["github_login"] != who["login"]:
            conn.execute("UPDATE users SET github_login = ? WHERE id = ?", (who["login"], row["id"]))
            conn.commit()
        log_event(conn, row["id"], "login", "GitHub")
        then = "/login?step=nickname" if _nameless(conn, row["id"]) else "/"
        resp = _session_cookie(RedirectResponse(then, status_code=303), conn, row["id"], request)
        resp.delete_cookie(GITHUB_STATE, path="/api/auth/github")
        return resp
    name = who["name"] or who["login"]
    ticket = signin.make_ticket(conn, "github", github_id=who["id"], github_login=who["login"], name=name,
                                email=who["email"])
    # The ticket rides in the fragment, which browsers never send to a server.
    resp = RedirectResponse(f"/login#ticket={ticket}&name={quote(name[:20])}", status_code=303)
    resp.delete_cookie(GITHUB_STATE, path="/api/auth/github")
    return resp


class FinishIn(BaseModel):
    ticket: str = Field(min_length=10, max_length=100)
    nickname: str = Field(min_length=1, max_length=40)


@app.post("/api/auth/finish")
def auth_finish(body: FinishIn, request: Request, conn=Depends(get_conn)) -> dict:
    """The 昵称 step of a first 邮箱 or GitHub sign-in: the account is made and waits for an admin."""
    try:
        nickname = clean_nickname(body.nickname)
    except AuthError as exc:
        raise HTTPException(422, str(exc)) from exc
    address = _address(request)
    if signups.wait_seconds(address):
        raise HTTPException(429, "创建过于频繁，请稍后重试")
    ticket = signin.take_ticket(conn, body.ticket)
    if not ticket or ticket["link_user_id"]:
        raise HTTPException(410, "操作已过期，请重新登录")
    email = ticket["email"] if ticket["kind"] == "email" or not conn.execute(
        "SELECT 1 FROM users WHERE email = ?", (ticket["email"],)).fetchone() else None
    base = ticket["github_login"] if ticket["kind"] == "github" else (ticket["email"] or "").split("@")[0]
    try:
        uid = create_user(conn, free_username(conn, base), None, pending=True, nickname=nickname, email=email,
                          github_id=ticket["github_id"], github_login=ticket["github_login"])
    except AuthError as exc:
        raise HTTPException(409, str(exc)) from exc
    signups.failed(address)
    log_event(conn, uid, "signup", "邮箱" if ticket["kind"] == "email" else "GitHub")
    return {"ok": True, "pending": True}


@app.post("/api/auth/logout")
def auth_logout(request: Request, conn=Depends(get_conn)) -> JSONResponse:
    end_session(conn, request.cookies.get(COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path="/")
    return resp


@app.get("/api/auth/me")
def auth_me(request: Request) -> dict:
    user = request.state.user
    return {"username": user["username"], "nickname": display_name(user), "admin": user["role"] == "admin"}


class PasswordIn(BaseModel):
    old: str = Field(default="", max_length=200)
    new: str = Field(min_length=1, max_length=200)


@app.post("/api/auth/password")
def auth_password(body: PasswordIn, request: Request, conn=Depends(get_conn)) -> dict:
    """修改密码; an account made with 邮箱 or GitHub sets its first one without an old one."""
    user = request.state.user
    row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()
    if not row or (row["password_hash"] != NO_PASSWORD and not verify_password(body.old, row["password_hash"])):
        raise HTTPException(403, "原密码有误")
    try:
        set_password(conn, user["id"], body.new, keep_token=request.cookies.get(COOKIE))
    except AuthError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ok": True}


# ---------- accounts (admins) ----------
def _admin_only(request: Request) -> None:
    if request.state.user["role"] != "admin":
        raise HTTPException(403, "仅限管理员操作")


@app.get("/api/accounts")
def list_accounts(request: Request, conn=Depends(get_conn)) -> list[dict]:
    _admin_only(request)
    me = request.state.user["id"]
    return [{"id": r["id"], "username": r["username"], "admin": r["role"] == "admin", "pending": r["status"] == "pending",
             "createdAgo": ago(r["created_at"])[0], "lastLoginAgo": ago(r["last_login_at"])[0] if r["last_login_at"] else "",
             "self": r["id"] == me}
            for r in conn.execute("SELECT * FROM users ORDER BY status = 'pending' DESC, id")]


def _name_of(conn, user_id: int) -> str:
    row = conn.execute("SELECT username, nickname FROM users WHERE id = ?", (user_id,)).fetchone()
    return (row["nickname"] or row["username"]) if row else ""


@app.post("/api/accounts/{user_id}/approve")
def approve_account(user_id: int, request: Request, conn=Depends(get_conn)) -> dict:
    if not conn.execute("UPDATE users SET status = 'active' WHERE id = ? AND status = 'pending'", (user_id,)).rowcount:
        raise HTTPException(404, "该待审核账号不存在")
    conn.commit()
    log_event(conn, request.state.user["id"], "approve", _name_of(conn, user_id))
    return {"ok": True}


@app.post("/api/accounts/{user_id}/remove")
def remove_account(user_id: int, request: Request, conn=Depends(get_conn)) -> dict:
    if user_id == request.state.user["id"]:
        raise HTTPException(409, "无法移除当前账号")
    name = _name_of(conn, user_id)
    try:
        askme.delete_records(askme.sessions_of(conn, user_id))
    except askme.AskMeError as exc:
        raise HTTPException(503, str(exc)) from exc
    if not delete_account(conn, user_id):
        raise HTTPException(404, "该账号不存在")
    log_event(conn, request.state.user["id"], "remove", name)
    return {"ok": True}


class RoleIn(BaseModel):
    admin: bool


@app.post("/api/accounts/{user_id}/role")
def set_role(user_id: int, body: RoleIn, request: Request, conn=Depends(get_conn)) -> dict:
    """设为管理员 / 改回成员. Nobody changes their own role, so the board always keeps an admin."""
    if user_id == request.state.user["id"]:
        raise HTTPException(409, "无法修改当前账号的身份")
    if not conn.execute("UPDATE users SET role = ? WHERE id = ? AND status = 'active'",
                        ("admin" if body.admin else "member", user_id)).rowcount:
        raise HTTPException(404, "该账号不存在")
    conn.commit()
    log_event(conn, request.state.user["id"], "role", f"{_name_of(conn, user_id)} → {'管理员' if body.admin else '成员'}")
    return {"ok": True}


# ---------- you ----------
def _account(conn, user: dict) -> dict:
    """What 设置 → 账号 shows about you, and the dots on 设置 and 平台."""
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    admin = user["role"] == "admin"
    listed = following.on_the_list(conn, load_settings(), user["id"])
    return {"username": user["username"], "nickname": display_name(dict(row)), "admin": admin,
            "email": row["email"] or "", "github": row["github_login"] or "", "hasPassword": row["password_hash"] != NO_PASSWORD,
            "pendingAccounts": conn.execute("SELECT COUNT(*) AS n FROM users WHERE status = 'pending'").fetchone()["n"] if admin else 0,
            "newFeedback": feedback.new_count(conn) if admin else 0,
            "feedbackReplies": feedback.unseen_replies(conn, user["id"]),
            "tourSeen": bool(row["tour_seen"]),
            # How many companies its Feishu list has; None when the companies it follows are kept here.
            "feishuList": None if listed is None else len(listed)}


class MeIn(BaseModel):
    nickname: str = Field(min_length=1, max_length=40)


class TourIn(BaseModel):
    seen: bool = True


@app.post("/api/me/tour")
def post_me_tour(body: TourIn, request: Request, conn=Depends(get_conn)) -> dict:
    """Record whether this account has completed or skipped the first-time tutorial."""
    uid = request.state.user["id"]
    conn.execute("UPDATE users SET tour_seen = ? WHERE id = ?", (1 if body.seen else 0, uid))
    conn.commit()
    return {"ok": True, "tourSeen": body.seen}


@app.put("/api/me")
def put_me(body: MeIn, request: Request, conn=Depends(get_conn)) -> dict:
    """改昵称."""
    try:
        nickname = set_nickname(conn, request.state.user["id"], body.nickname)
    except AuthError as exc:
        raise HTTPException(422, str(exc)) from exc
    log_event(conn, request.state.user["id"], "nickname", nickname)
    return {"ok": True, "nickname": nickname}


@app.post("/api/me/email/code")
def bind_email_code(body: EmailIn, request: Request, conn=Depends(get_conn)) -> dict:
    """绑定邮箱, step one: a code to the new address."""
    email = _email(body.email)
    if conn.execute("SELECT 1 FROM users WHERE email = ? AND id != ?", (email, request.state.user["id"])).fetchone():
        raise HTTPException(409, "该邮箱已绑定其他账号")
    return _mail_code(conn, request, email)


@app.post("/api/me/email/verify")
def bind_email_verify(body: EmailCodeIn, request: Request, conn=Depends(get_conn)) -> dict:
    email = _email(body.email)
    _check_mail_code(conn, email, body.code)
    uid = request.state.user["id"]
    if conn.execute("SELECT 1 FROM users WHERE email = ? AND id != ?", (email, uid)).fetchone():
        raise HTTPException(409, "该邮箱已绑定其他账号")
    conn.execute("UPDATE users SET email = ? WHERE id = ?", (email, uid))
    conn.commit()
    log_event(conn, uid, "bind", "邮箱")
    return {"ok": True, "email": email}


def _sign_in_count(row) -> int:
    return int(bool(row["email"])) + int(bool(row["github_id"])) + int(row["password_hash"] != NO_PASSWORD)


@app.delete("/api/me/email")
def unbind_email(request: Request, conn=Depends(get_conn)) -> dict:
    uid = request.state.user["id"]
    row = conn.execute("SELECT email, github_id, password_hash FROM users WHERE id = ?", (uid,)).fetchone()
    if not row or not row["email"]:
        return {"ok": True}
    if _sign_in_count(row) <= 1:
        raise HTTPException(409, "请先绑定其他登录方式或设置密码，再解绑当前方式")
    conn.execute("UPDATE users SET email = NULL WHERE id = ?", (uid,))
    conn.commit()
    log_event(conn, uid, "unbind", "邮箱")
    return {"ok": True}


@app.delete("/api/me/github")
def unbind_github(request: Request, conn=Depends(get_conn)) -> dict:
    uid = request.state.user["id"]
    row = conn.execute("SELECT email, github_id, password_hash FROM users WHERE id = ?", (uid,)).fetchone()
    if not row or not row["github_id"]:
        return {"ok": True}
    if _sign_in_count(row) <= 1:
        raise HTTPException(409, "请先绑定其他登录方式或设置密码，再解绑当前方式")
    conn.execute("UPDATE users SET github_id = NULL, github_login = NULL WHERE id = ?", (uid,))
    conn.commit()
    log_event(conn, uid, "unbind", "GitHub")
    return {"ok": True}


@app.get("/api/me")
def me(request: Request, conn=Depends(get_conn)) -> dict:
    user = request.state.user
    uid = user["id"]
    profile = get_profile(conn, uid)
    iv = profile.pop("interview")
    running = iv if iv and not iv.get("confirmed") else None
    tour_row = conn.execute("SELECT tour_seen FROM users WHERE id = ?", (uid,)).fetchone()
    return {"username": user["username"], "nickname": display_name(user), "admin": user["role"] == "admin",
            "onboarded": onboarded(conn, user),
            "tourSeen": bool(tour_row["tour_seen"]) if tour_row else False,
            "profile": profile, "settings": _settings(conn, uid), "scoring": scoring_progress(conn, uid),
            "following": following.followed(conn, uid), "bloggers": bloggers.followed(conn, uid),
            "interview": {"conversationId": running["conversation_id"], "step": running["step"],
                          "total": len(interview_flow.STEPS)} if running else None}


# ---------- the chat (Ask Me) and the interview ----------
_in_flight: set[int] = set()  # conversations with a reply being written
_in_flight_users: set[int] = set()  # accounts with a reply being written: one at a time, in any conversation


@app.get("/api/chat/conversations")
def chat_conversations(request: Request, conn=Depends(get_conn)) -> list[dict]:
    _name_chats(request.state.user["id"])  # ones from before titles were summaries
    return askme.list_conversations(conn, request.state.user["id"])


@app.post("/api/chat/conversations")
def chat_new(request: Request, conn=Depends(get_conn)) -> dict:
    return {"id": askme.new_conversation(conn, request.state.user["id"])}


@app.get("/api/chat/conversations/{cid}")
def chat_messages(cid: int, request: Request, conn=Depends(get_conn)) -> dict:
    conv = askme.conversation(conn, request.state.user["id"], cid)
    if not conv:
        raise HTTPException(404, "该对话不存在")
    return {"id": cid, "kind": conv["kind"], "title": conv["title"], "messages": askme.messages(conn, cid)}


@app.delete("/api/chat/conversations/{cid}")
def chat_delete(cid: int, request: Request, conn=Depends(get_conn)) -> dict:
    conv = askme.conversation(conn, request.state.user["id"], cid)
    if not conv or conv["kind"] != "chat":
        raise HTTPException(404, "该对话不存在")
    if cid in _in_flight:
        raise HTTPException(409, "该对话正在回复，请稍后再删除")
    try:
        askme.delete_conversation(conn, conv)
    except askme.AskMeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"ok": True}


@app.post("/api/chat/upload")
async def chat_upload(request: Request, name: str) -> dict:
    """A file for the chat, sent as the raw request body. Personal details are masked before its text is read by a
    model or kept; the file itself is not stored. Answers with how many details were masked, by kind."""
    user = request.state.user
    size = int(request.headers.get("content-length") or 0)
    if size > MAX_BYTES:
        raise HTTPException(413, "文件大小不能超过 10 MB")
    settings = load_settings()
    conn = db.connect(settings.db_path)
    try:
        if user["role"] != "admin" and askme.files_today(conn, user["id"]) >= askme.MEMBER_DAILY_FILES:
            raise HTTPException(429, "今日上传次数已达上限，请明日再试")
    finally:
        conn.close()
    data = await request.body()

    def read_and_keep() -> dict:
        conn = db.connect(settings.db_path)
        try:
            result = read_upload(name, data, settings=settings, conn=conn, user_id=user["id"])
            saved = askme.save_file(conn, user["id"], name, result.kind, len(data), result.text)
            masked = sum(result.masked.values())
            log_event(conn, user["id"], "upload", f"{result.kind.upper()} · 脱敏 {masked} 处")
            return {**saved, "masked": masked, "maskedKinds": result.masked}
        finally:
            conn.close()

    try:
        return await run_in_threadpool(read_and_keep)
    except FileError as exc:
        raise HTTPException(422, str(exc)) from exc


class SendIn(BaseModel):
    conversation_id: int
    text: str = Field(default="", max_length=4000)
    file_ids: list[int] = Field(default_factory=list, max_length=3)
    job_id: str | None = Field(default=None, max_length=20)


_naming: set[int] = set()


def _name_chats(user_id: int) -> None:
    """In the background: titles for this account's chats that have none of their own yet."""
    settings = load_settings()
    if user_id in _naming or not settings.glm_api_key:
        return
    _naming.add(user_id)

    def work() -> None:
        conn = db.connect(settings.db_path)
        try:
            askme.name_conversations(conn, for_user(GLMClient(settings, conn), user_id), settings.score_model, user_id)
        except Exception:  # noqa: BLE001 - they keep going by their first words
            log.exception("naming chats")
        finally:
            conn.close()
            _naming.discard(user_id)

    threading.Thread(target=work, name=f"titles-{user_id}", daemon=True).start()


async def _chat_turn(
    conn,
    user: dict,
    cid: int,
    text: str,
    files: list[dict],
    job_id: int | None,
    emit,
    *,
    job_text: str = "",
    current_user_msg_id: int | None = None,
) -> None:
    settings = load_settings()
    compact_cfg = source_config.chat_compact_config(conn)
    system = askme.chat_system(conn, user, query=text)
    prompt = (
        (text or "（用户上传了附件，请查阅）")
        + askme.files_block(files)
        + (f"\n\n（用户正在询问的岗位）\n{job_text}" if job_text else "")
    )
    visible = askme.Visible()

    async def on_delta(piece: str) -> None:
        new = visible.feed(piece)
        if new:
            await emit({"type": "delta", "text": new})

    reply: str
    if compact_cfg["chatCompactEnabled"]:
        msgs = askme.messages(conn, cid)
        state = compaction.load_state(conn, cid)
        volume, _turns_since_rot = compaction.estimate_session_volume(
            conn, user["id"], msgs, state, current_user_msg_id=current_user_msg_id
        )
        rotation = compaction.evaluate_rotation(
            conn, user["id"], msgs, state, compact_cfg, current_user_msg_id=current_user_msg_id
        )
        if rotation is None and volume >= compact_cfg["chatCompactHardChars"]:
            plan = compaction.plan_compaction(
                conn,
                user["id"],
                msgs,
                state,
                compact_cfg,
                current_user_msg_id=current_user_msg_id,
                for_hard_threshold=True,
            )
            if (
                plan is not None
                and settings.glm_api_key
                and not compaction.in_cooldown(state, plan["signature"])
            ):
                if compaction.is_lease_active(state):
                    wait_deadline = asyncio.get_running_loop().time() + compaction.SYNC_TIMEOUT_SECONDS
                    while asyncio.get_running_loop().time() < wait_deadline:
                        await asyncio.sleep(0.25)
                        state = compaction.load_state(conn, cid)
                        if not compaction.is_lease_active(state):
                            break
                else:
                    try:
                        await run_in_threadpool(
                            compaction.run_sync_compaction,
                            settings,
                            user["id"],
                            cid,
                            current_user_msg_id,
                        )
                    except Exception:  # noqa: BLE001 - hard-threshold sync compaction must never block chat
                        log.warning("hard-threshold compaction failed for chat %s", cid, exc_info=True)
                state = compaction.load_state(conn, cid)
                rotation = compaction.evaluate_rotation(
                    conn, user["id"], msgs, state, compact_cfg, current_user_msg_id=current_user_msg_id
                )
        if rotation is not None:
            reply = await askme.rotate_and_ask(
                conn,
                settings.db_path,
                cid,
                user["id"],
                system,
                current_user_msg_id,
                prompt,
                rotation,
                on_delta,
                snapshot_off=askme.CHAT_SNAPSHOT_OFF,
            )
        else:
            reply = await askme.ask(
                conn,
                cid,
                system,
                prompt,
                on_delta,
                snapshot_off=askme.CHAT_SNAPSHOT_OFF,
                current_user_msg_id=current_user_msg_id,
            )
    else:
        reply = await askme.ask(
            conn,
            cid,
            system,
            prompt,
            on_delta,
            snapshot_off=askme.CHAT_SNAPSHOT_OFF,
            current_user_msg_id=current_user_msg_id,
        )

    shown, kind, data = askme.split_block(reply)
    extra = {}
    if kind == "change":
        proposal = askme.make_proposal(conn, user, data)
        if proposal:
            extra["proposal"] = proposal
    elif kind == "wish":
        wish = askme.record_wish(conn, user, data)
        if wish:
            extra["wish"] = wish
    elif kind == "feedback":
        conv = askme.conversation(conn, user["id"], cid) or {}
        noted = askme.record_feedback(conn, user, data, context=f"Ask Me · {conv.get('title') or ''}".rstrip(" ·"))
        if noted:
            extra["feedback"] = noted
    shown, refs = askme.without_numbers(conn, shown)
    if refs:
        extra["jobRefs"] = [f"job-{r}" for r in refs[:6]]
    await emit({"type": "message", "message": askme.add_message(conn, cid, "agent", shown or "（暂无回复）", extra or None)})
    try:
        soft_memory.mark_and_schedule(conn, settings, user["id"], cid)
    except Exception:  # noqa: BLE001 - memory scheduling must not break chat replies
        log.exception("scheduling soft memory for chat %s", cid)
    if compact_cfg["chatCompactEnabled"]:
        try:
            compaction.maybe_schedule_compaction(conn, settings, user["id"], cid)
        except Exception:  # noqa: BLE001 - compaction scheduling must not break chat replies
            log.exception("scheduling compaction for chat %s", cid)
    _name_chats(user["id"])


@app.post("/api/chat/send")
async def chat_send(body: SendIn, request: Request) -> StreamingResponse:
    """Your message, then the agent's reply as it is written: lines of JSON ({"type": "delta" | "message" | "status" |
    "error" | "done", ...})."""
    user = request.state.user
    conn = db.connect(load_settings().db_path)
    try:
        conv = askme.conversation(conn, user["id"], body.conversation_id)
        if not conv:
            raise HTTPException(404, "该对话不存在")
        if user["role"] != "admin" and askme.messages_today(conn, user["id"]) >= askme.MEMBER_DAILY_MESSAGES:
            raise HTTPException(429, "今日对话次数已达上限，请明日再试")
        files = askme.user_files(conn, user["id"], body.file_ids)
        if not body.text.strip() and not files:
            raise HTTPException(422, "请输入内容或上传文件")
        if body.conversation_id in _in_flight or user["id"] in _in_flight_users:
            raise HTTPException(409, "上一条消息正在回复，请稍候")
        job_id = int(body.job_id[4:]) if body.job_id and re.fullmatch(r"job-\d+", body.job_id) else None
    finally:
        conn.close()
    _in_flight.add(body.conversation_id)
    _in_flight_users.add(user["id"])
    cid = body.conversation_id

    async def events():
        conn = db.connect(load_settings().db_path)
        queue: asyncio.Queue = asyncio.Queue()

        async def emit(event: dict) -> None:
            await queue.put(event)

        async def run() -> None:
            try:
                extra: dict = {}
                if files:
                    extra["files"] = [{"id": f["id"], "name": f["name"]} for f in files]
                job_text = ""
                if conv["kind"] == "chat" and job_id is not None:
                    job_text = askme.describe_job(conn, user["id"], job_id)
                    if job_text:
                        extra["job_id"] = int(job_id)
                        extra["job_chars"] = len(job_text)
                user_msg = askme.add_message(conn, cid, "user", body.text.strip(), extra or None)
                if extra.get("job_id"):
                    vis = conn.execute(
                        f"SELECT 1 FROM jobs j WHERE j.id = ? AND {behavior_events.visible_job_sql('j')}",
                        (int(job_id), user["id"], user["id"], user["id"]),
                    ).fetchone()
                    if vis:
                        snap = behavior_events.job_snapshot(conn, user["id"], int(job_id))
                        _mirror_behavior(
                            conn,
                            user["id"],
                            "ask_job",
                            "job",
                            job_id=int(job_id),
                            company_id=snap["company_id"],
                            company_name=snap["company_name"],
                            title=snap["title"],
                            meta={
                                **snap["meta"],
                                "conversation_id": int(cid),
                                "negative_cue": behavior_events.has_negative_cue(body.text),
                            },
                        )
                await emit({"type": "message", "message": user_msg})
                if conv["kind"] == "interview":
                    await interview_flow.turn(conn, user, cid, body.text.strip(), files, emit)
                    try:
                        soft_memory.mark_and_schedule(conn, load_settings(), user["id"], cid)
                    except Exception:  # noqa: BLE001 - memory scheduling must not break interview replies
                        log.exception("scheduling soft memory for interview %s", cid)
                else:
                    if not conv["title"]:
                        conn.execute("UPDATE conversations SET title = ? WHERE id = ?", ((body.text.strip() or files[0]["name"])[:24], cid))
                        conn.commit()
                    await _chat_turn(
                        conn,
                        user,
                        cid,
                        body.text.strip(),
                        files,
                        job_id,
                        emit,
                        job_text=job_text,
                        current_user_msg_id=user_msg["id"],
                    )
            except askme.AskMeError as exc:
                await emit({"type": "error", "message": str(exc)})
            except Exception:  # noqa: BLE001 - tell the board instead of cutting the stream
                log.exception("a chat turn failed")
                await emit({"type": "error", "message": "系统异常，请稍后重试"})
            finally:
                await queue.put(None)

        task = asyncio.create_task(run())
        try:
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield json.dumps(event, ensure_ascii=False) + "\n"
            yield json.dumps({"type": "done"}) + "\n"
        finally:
            if not task.done():
                task.cancel()
            _in_flight.discard(cid)
            _in_flight_users.discard(user["id"])
            conn.close()

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


@app.post("/api/chat/messages/{mid}/{decision}")
def chat_decide(mid: int, decision: Literal["apply", "dismiss"], request: Request, conn=Depends(get_conn)) -> dict:
    """确认修改 or 取消 on a change the agent proposed."""
    user = request.state.user
    row = conn.execute("""SELECT m.* FROM messages m JOIN conversations c ON c.id = m.conversation_id
                          WHERE m.id = ? AND c.user_id = ?""", (mid, user["id"])).fetchone()
    extra = json.loads(row["extra"]) if row and row["extra"] else {}
    proposal = extra.get("proposal")
    if not proposal:
        raise HTTPException(404, "该修改不存在")
    if proposal.get("status"):
        raise HTTPException(409, "该修改已处理")
    result = {}
    if decision == "apply":
        effect = askme.clean_effect(conn, user, proposal["effect"])  # checked again: files or jobs may be gone
        result = askme.apply_effect(conn, user, effect)
        if result.get("rescore"):
            start_user_scoring(load_settings(), user["id"])
        if result.pop("follow", False):
            following.added(conn, load_settings(), user["id"])
    proposal["status"] = "applied" if decision == "apply" else "dismissed"
    conn.execute("UPDATE messages SET extra = ? WHERE id = ?", (json.dumps(extra, ensure_ascii=False), mid))
    conn.commit()
    return {"ok": True, **result}


class InterviewStart(BaseModel):
    again: bool = False


@app.post("/api/interview/start")
def interview_start(body: InterviewStart, request: Request, conn=Depends(get_conn)) -> dict:
    cid = interview_flow.start(conn, request.state.user, again=body.again)
    return {"id": cid, "kind": "interview", "messages": askme.messages(conn, cid)}


class InterviewConfirm(BaseModel):
    picked: list[str] | None = None  # the recommended companies left ticked on the card; None = all of them


@app.post("/api/interview/confirm")
def interview_confirm(request: Request, body: InterviewConfirm | None = None, conn=Depends(get_conn)) -> dict:
    """确认并开始匹配: the draft becomes the account's setup. Its companies' careers sites are looked for, its jobs scored, and
    X bloggers in its field looked for."""
    user = request.state.user
    try:
        filters = interview_flow.confirm(conn, user, picked=body.picked if body else None)
    except askme.AskMeError as exc:
        raise HTTPException(409, str(exc)) from exc
    settings = load_settings()
    start_user_scoring(settings, user["id"])
    if following.names(conn, user["id"]):
        following.added(conn, settings, user["id"])
    if source_config.effective_x_token(conn, settings):
        bloggers.start_suggesting_in_background(settings, user["id"], conn)
    return {"ok": True, "filters": filters}


# ---------- the board ----------
@app.get("/data.js")
def data_js(request: Request, conn=Depends(get_conn)) -> Response:
    settings = load_settings()
    user = request.state.user
    data = board_data(conn, user, x_ready=bool(source_config.effective_x_token(conn, settings)))
    data["DEMO_USER"] = _account(conn, user)
    data["DEMO_SIGNIN"] = {"email": mail_ready(settings), "github": signin.github_ready(settings)}
    body = "\n".join(f"window.{k} = {json.dumps(v, ensure_ascii=False)};" for k, v in data.items())
    return Response(body, media_type="application/javascript; charset=utf-8", headers={"Cache-Control": "no-store"})


@app.get("/api/jobs")
def list_jobs(request: Request, conn=Depends(get_conn)) -> list[dict]:
    uid = request.state.user["id"]
    return board_jobs(conn, uid, daily_count=_settings(conn, uid).get("dailyCount"))


@app.get("/api/jobs/{ref}/facts")
def job_facts(ref: str, request: Request, conn=Depends(get_conn)) -> dict:
    """The parts of one of your jobs that research.py looks up: the company's icon, news and reviews, comparable pay,
    interviews. What is missing or old is looked up from now on: `looking` says so, and the page asks again."""
    job_id = _job_id(ref)
    mine = board_jobs(conn, request.state.user["id"], job_ids=[job_id])
    if not mine:
        raise HTTPException(404, "该岗位不存在")
    looking = research.start(conn, load_settings(), job_id)
    return {"looking": looking, **{k: mine[0][k] for k in ("logo", "wlbTag", "wlbLevel", "scoresByResume", "analysis")}}


@app.get("/api/jobs/{ref}/jd")
def job_jd(ref: str, request: Request, start: bool = False, retry: bool = False, conn=Depends(get_conn)) -> dict:
    """The posting's original JD and, for non-Chinese postings, its cached Chinese translation (started on button click)."""
    job_id = _job_id(ref)
    uid = request.state.user["id"]
    mine = board_jobs(conn, uid, job_ids=[job_id])
    if not mine:
        raise HTTPException(404, "该岗位不存在")
    row = conn.execute("SELECT description FROM jobs WHERE id = ?", (job_id,)).fetchone()
    text = (row["description"] if row else "") or ""
    st = translate.status(conn, job_id, text)
    if st["needsTranslation"] and not st["translated"] and (start or retry):
        translate.start(load_settings(), job_id, text, user_id=uid, retry=retry)
        st = translate.status(conn, job_id, text)
    return st


@app.get("/api/logos/{company_id}")
def company_logo(company_id: int, conn=Depends(get_conn)) -> Response:
    """A company's icon. Its address changes when the icon does, so browsers may keep it. It comes from elsewhere:
    opened by itself, it may do nothing but draw."""
    return _icon_response(research.picture(conn, company_id))


def _icon_response(found: tuple[bytes, str] | None) -> Response:
    if not found:
        raise HTTPException(404, "暂无图标")
    return Response(found[0], media_type=found[1], headers={
        "Cache-Control": "private, max-age=2592000", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"})


class ActionIn(BaseModel):
    kind: Literal["bookmark", "hide", "like", "pushed"]
    on: bool


@app.post("/api/events/behavior")
def post_behavior_event(body: BehaviorEventIn, request: Request, conn=Depends(get_conn)) -> dict:
    uid = request.state.user["id"]
    row = conn.execute(
        f"""SELECT j.id, j.company_id, COALESCE(c.short_name, c.name) AS company_name, j.title
           FROM jobs j JOIN companies c ON c.id = j.company_id
           WHERE j.id = ? AND {behavior_events.visible_job_sql('j')}""",
        (body.job_id, uid, uid, uid),
    ).fetchone()
    if not row:
        raise HTTPException(404, "该岗位不存在")
    snap = behavior_events.job_snapshot(conn, uid, int(row["id"]))
    meta = dict(snap["meta"])
    if body.surface:
        meta["surface"] = body.surface
    try:
        ev_id = behavior_events.record_event(
            conn,
            uid,
            body.event_type,
            "job",
            job_id=int(row["id"]),
            company_id=snap["company_id"] if snap["company_id"] is not None else row["company_id"],
            company_name=snap["company_name"] or row["company_name"],
            title=snap["title"] or row["title"],
            meta=meta,
        )
    except Exception:  # noqa: BLE001 - click telemetry must never return HTTP 500
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        log.warning("behavior event %s failed for user %s", body.event_type, uid)
        return {"ok": False}
    if ev_id is not None and source_config.memory_behavior_config(conn)["memoryBehaviorEnabled"]:
        cfg = load_settings()
        behavior_memory.maybe_schedule(cfg.db_path, uid, cfg)
    return {"ok": True}


@app.post("/api/jobs/{ref}/actions")
def set_action(ref: str, body: ActionIn, request: Request, conn=Depends(get_conn)) -> dict:
    uid = request.state.user["id"]
    job_id = _job_id(ref)
    if not conn.execute(
        f"SELECT 1 FROM jobs j WHERE j.id = ? AND {behavior_events.visible_job_sql('j')}",
        (job_id, uid, uid, uid),
    ).fetchone():
        raise HTTPException(404, "该岗位不存在")
    if body.on:
        conn.execute("INSERT OR IGNORE INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, ?, ?, ?)",
                     (uid, job_id, body.kind, db.now_iso()))
        # Same rules as the board: hiding clears bookmark and like; bookmarking or liking un-hides.
        if body.kind == "hide":
            conn.execute("DELETE FROM user_actions WHERE user_id = ? AND job_id = ? AND kind IN ('bookmark', 'like')", (uid, job_id))
        elif body.kind in ("bookmark", "like"):
            conn.execute("DELETE FROM user_actions WHERE user_id = ? AND job_id = ? AND kind = 'hide'", (uid, job_id))
    else:
        conn.execute("DELETE FROM user_actions WHERE user_id = ? AND job_id = ? AND kind = ?", (uid, job_id, body.kind))
    conn.commit()
    action_event = {
        ("bookmark", True): "job_bookmark",
        ("bookmark", False): "job_unbookmark",
        ("like", True): "job_like",
        ("like", False): "job_unlike",
        ("hide", True): "job_hide",
        ("hide", False): "job_unhide",
    }.get((body.kind, bool(body.on)))
    snap = behavior_events.job_snapshot(conn, uid, job_id) if action_event else None
    if action_event and snap is not None:
        _mirror_behavior(
            conn,
            uid,
            action_event,
            "job",
            job_id=job_id,
            company_id=snap["company_id"],
            company_name=snap["company_name"],
            title=snap["title"],
            meta=snap["meta"],
        )
    if body.kind == "hide" and body.on:
        kept = memory.remember(conn, uid, "job", job_id)
        if kept:
            if kept["whole"]:  # the second one of that company: the others go too
                refresh_filters(conn, _settings(conn, uid), uid)
            if snap is not None and snap["company_id"] is not None:
                _mirror_behavior(
                    conn,
                    uid,
                    "hide_company" if kept["whole"] else "hide_job",
                    "company" if kept["whole"] else "job",
                    job_id=job_id,
                    company_id=snap["company_id"],
                    company_name=snap["company_name"],
                    title=snap["title"],
                    meta={
                        **snap["meta"],
                        "hide_id": int(kept["id"]),
                        "whole": bool(kept["whole"]),
                        "reasons": list(kept["reasons"]),
                    },
                )
            memory.start(load_settings(), uid)
        return {"ok": True, "hide": kept}
    if (body.kind == "hide" or body.on and body.kind in ("bookmark", "like")) and memory.shown_again(conn, uid, job_id):
        refresh_filters(conn, _settings(conn, uid), uid)
    return {"ok": True}


# ---------- 隐藏记录 (memory.py) ----------
@app.get("/api/hides")
def hides(request: Request, conn=Depends(get_conn)) -> dict:
    return memory.overview(conn, request.state.user["id"])


class WhyIn(BaseModel):
    reasons: list[str] = Field(default=[], max_length=12)
    words: str = Field(default="", max_length=400)
    whole: bool = False
    everywhere: bool = False  # for everything hidden of that company, as 设置 shows it


@app.put("/api/hides/{hide_id}")
def say_why(hide_id: int, body: WhyIn, request: Request, conn=Depends(get_conn)) -> dict:
    """Why something was hidden, and whether its company is out altogether."""
    uid = request.state.user["id"]
    before = memory.out_keys(conn, uid)
    kept = memory.explain(conn, uid, hide_id, body.reasons, body.words, body.whole, body.everywhere)
    if not kept:
        raise HTTPException(404, "该记录不存在")
    hide_meta = {
        "hide_id": int(kept["id"]),
        "whole": bool(kept["whole"]),
        "reasons": list(kept["reasons"]),
        "kind": kept["kind"],
    }
    if kept["kind"] == "job" and kept.get("ref"):
        snap = behavior_events.job_snapshot(conn, uid, int(kept["ref"]))
        _mirror_behavior(
            conn,
            uid,
            "hide_reason_update",
            "job",
            job_id=int(kept["ref"]),
            company_id=snap["company_id"],
            company_name=snap["company_name"] or kept["company"],
            title=snap["title"] or kept.get("title"),
            meta={**snap["meta"], **hide_meta},
        )
    else:
        hrow = conn.execute("SELECT company_id FROM hides WHERE id = ? AND user_id = ?", (hide_id, uid)).fetchone()
        _mirror_behavior(
            conn,
            uid,
            "hide_reason_update",
            "company",
            company_id=int(hrow["company_id"]) if (hrow and hrow["company_id"] is not None) else None,
            company_name=kept["company"],
            meta=hide_meta,
        )
    changed = memory.out_keys(conn, uid) != before
    if changed:
        refresh_filters(conn, _settings(conn, uid), uid)
    memory.start(load_settings(), uid)
    return {"ok": True, "hide": kept, "board": changed}


@app.delete("/api/hides/{hide_id}")
def take_back(hide_id: int, request: Request, undo: bool = False, everywhere: bool = False, conn=Depends(get_conn)) -> dict:
    """撤销 straight after hiding, or 恢复 later."""
    uid = request.state.user["id"]
    before = memory.out_keys(conn, uid)
    back = memory.take_back(conn, uid, hide_id, undo, everywhere)
    if not back:
        raise HTTPException(404, "该记录不存在")
    for item in back:
        if item.get("kind") == "job" and item.get("ref"):
            snap = behavior_events.job_snapshot(conn, uid, int(item["ref"]))
            _mirror_behavior(
                conn,
                uid,
                "job_unhide",
                "job",
                job_id=int(item["ref"]),
                company_id=snap["company_id"],
                company_name=snap["company_name"],
                title=snap["title"],
                meta=snap["meta"],
            )
    changed = memory.out_keys(conn, uid) != before
    if changed:
        refresh_filters(conn, _settings(conn, uid), uid)
    memory.start(load_settings(), uid)
    return {"ok": True, "back": back, "board": changed}


class TraitIn(BaseModel):
    trait: str = Field(max_length=60)


@app.post("/api/hides/refuse")
def refuse_trait(body: TraitIn, request: Request, conn=Depends(get_conn)) -> dict:
    """One of the 共同特征 isn't so: taken out, and not concluded again."""
    memory.refuse(conn, request.state.user["id"], body.trait)
    return memory.overview(conn, request.state.user["id"])


# ---------- 偏好记忆 (soft_memory.py) ----------
class MemorySettingsIn(BaseModel):
    enabled: bool | None = None
    useMemory: bool | None = None
    generateMemory: bool | None = None


@app.get("/api/memory")
def get_memory(request: Request, conn=Depends(get_conn)) -> dict:
    return soft_memory.get_user_overview(conn, request.state.user["id"])


@app.put("/api/memory/settings")
def put_memory_settings(body: MemorySettingsIn, request: Request, conn=Depends(get_conn)) -> dict:
    uid = request.state.user["id"]
    if body.enabled is not None:
        target = bool(body.enabled)
    elif body.useMemory is not None and body.generateMemory is not None:
        target = bool(body.useMemory and body.generateMemory)
    elif body.useMemory is not None:
        target = bool(body.useMemory)
    elif body.generateMemory is not None:
        target = bool(body.generateMemory)
    else:
        target = None
    if target is not None:
        soft_memory.set_settings(conn, uid, use_memory=target, generate_memory=target)
    return soft_memory.get_user_overview(conn, uid)


@app.delete("/api/memory/items")
def clear_memory_items(request: Request, conn=Depends(get_conn)) -> dict:
    uid = request.state.user["id"]
    soft_memory.clear_all(conn, load_settings(), uid)
    return {"ok": True, "memory": soft_memory.get_user_overview(conn, uid)}


@app.get("/api/memory/conflicts")
def get_memory_conflicts(request: Request, conn=Depends(get_conn)) -> dict:
    return {"items": soft_memory.list_conflicts(conn, request.state.user["id"])}


@app.post("/api/memory/conflicts/{conflict_id}/{decision}")
def resolve_memory_conflict(conflict_id: int, decision: str, request: Request, conn=Depends(get_conn)) -> dict:
    if decision not in ("apply", "keep", "snooze", "reject_and_mute"):
        raise HTTPException(422, "不支持的处理动作")
    uid = request.state.user["id"]
    cfg = load_settings()
    try:
        return soft_memory.resolve_conflict(
            conn,
            cfg,
            uid,
            conflict_id,
            decision,
            on_rescore=lambda u: start_user_scoring(cfg, u),
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class PrefsIn(BaseModel):
    settings: dict


@app.put("/api/preferences")
def put_preferences(body: PrefsIn, request: Request, conn=Depends(get_conn)) -> dict:
    """Your preferences. The BOSS直聘 / 脉脉 / LinkedIn switches in them are your own; 官网 and X 直招 are the
    board's, so only an admin's change to those counts. New directions or company types mean your jobs are scored
    again; jobs a change brings onto your board that were never scored for you are scored now."""
    user = request.state.user
    sources = body.settings.get("sources")
    if isinstance(sources, dict):
        set_own_sources(conn, user["id"], sources)
        if user["role"] == "admin":
            set_sources(conn, sources)
    before = _settings(conn, user["id"])
    merged = {**before, **clean_input(body.settings)}
    version = db.save_preferences(conn, merged, "看板里保存", user["id"])
    renamed = new_names(before, merged)
    if renamed:
        mark_for_rescoring(conn, user["id"])
    after = _settings(conn, user["id"])
    filters = refresh_filters(conn, after, user["id"])
    rescore = bool(load_resumes(conn, user["id"])) and pending_count(conn, after, user["id"]) > 0
    if rescore:
        start_user_scoring(load_settings(), user["id"])
    return {"version": version, "filters": filters, "rescore": rescore, "renamed": renamed}


class JobIn(BaseModel):
    company: str = Field(default="", max_length=200)
    title: str = Field(default="", max_length=300)
    city: str | None = None
    url: str | None = None
    jd: str = Field(default="", max_length=60000)


@app.post("/api/jobs")
def create_job(body: JobIn, request: Request, conn=Depends(get_conn)) -> dict:
    """添加: either company + title (+ JD), or just a link and the whole page pasted in; the model reads the rest."""
    if request.state.user["role"] != "admin":
        added = conn.execute("SELECT COUNT(*) AS n FROM jobs WHERE owner_id = ? AND first_seen_at >= ?",
                             (request.state.user["id"], db.now_iso()[:10])).fetchone()["n"]
        if added >= 30:
            raise HTTPException(429, "今日添加次数已达上限，请明日再试")
    settings = load_settings()
    company, title, jd = body.company.strip(), body.title.strip(), body.jd.strip()
    url = (body.url or "").strip() or None
    location_raw, salary = body.city, None
    if not (company and title) and len(jd) < 30:
        raise HTTPException(422, "请填写公司与岗位，或粘贴岗位页面内容")
    if not (company and title and body.city) and len(jd) >= 30:
        found = None
        try:
            found = extract_fields(for_user(GLMClient(settings, conn), request.state.user["id"]), settings.score_model, url, jd)
        except (LLMError, ValueError, RuntimeError) as exc:
            if not (company and title):
                raise HTTPException(502, "未能识别公司与岗位，请手动填写") from exc
        if found:  # what you typed wins over what the model read
            company, title = company or found["company"], title or found["title"]
            location_raw = body.city or found["city"] or None
            salary, jd = found["salary"] or None, found["description"]
    wanted = {k for k, on in _settings(conn, request.state.user["id"]).get("cities", {}).items() if on}
    city = locate(location_raw, wanted)[0] if location_raw else None
    uid = request.state.user["id"]
    job_id = add_manual(conn, company=company, title=title, city=city or (body.city or None), url=url, description=jd,
                        location_raw=location_raw, salary_raw=salary, owner_id=uid)
    snap = behavior_events.job_snapshot(conn, uid, job_id)
    _mirror_behavior(
        conn,
        uid,
        "job_manual_add",
        "job",
        job_id=job_id,
        company_id=snap["company_id"],
        company_name=snap["company_name"] or company,
        title=snap["title"] or title,
        meta=snap["meta"],
    )
    try:
        llm = for_user(GLMClient(settings, conn), uid)
        summary = score_pending(conn, llm, _settings(conn, uid), settings.score_model, ignore_filters=True, job_ids=[job_id],
                                user_id=uid)
    except (LLMError, RuntimeError) as exc:
        raise HTTPException(502, SCORED_LATER) from exc
    if summary["failed"]:  # why is in llm_calls, like every model error
        raise HTTPException(502, SCORED_LATER)
    return board_jobs(conn, uid, job_ids=[job_id])[0]


class ImportItem(BaseModel):
    source: str = Field(default="", max_length=20)
    url: str | None = Field(default=None, max_length=2000)
    text: str = Field(default="", max_length=60000)
    company: str = Field(default="", max_length=200)
    title: str = Field(default="", max_length=300)
    city: str = Field(default="", max_length=100)
    salary: str = Field(default="", max_length=120)


class ImportIn(BaseModel):
    items: list[ImportItem] = Field(min_length=1, max_length=100)


@app.post("/api/jobs/import")
def import_jobs(body: ImportIn, request: Request, conn=Depends(get_conn)) -> dict:
    """Jobs the browser agent read on BOSS直聘 / 脉脉 / LinkedIn. Stored, de-duplicated and scored like collected jobs,
    so preferences fold them the same way."""
    settings = load_settings()
    try:
        llm = GLMClient(settings, conn)
        summary = import_items(conn, llm, [i.model_dump() for i in body.items], model=settings.score_model,
                               workers=settings.score_workers, user_ids=scoring_users(conn) or [request.state.user["id"]])
    except (LLMError, RuntimeError) as exc:
        raise HTTPException(502, f"导入失败：{exc}") from exc
    uid = request.state.user["id"]
    ids = summary["job_ids"]
    kept = [r["job_id"] for r in conn.execute(
        f"""SELECT job_id FROM user_jobs WHERE user_id = ? AND filter_reason IS NULL
            AND job_id IN ({','.join('?' * len(ids))})""", [uid, *ids])] if ids else []
    return {"received": summary["received"], "new": summary["new"], "existing": summary["existing"],
            "expired": summary["expired"], "failed": summary["failed"],
            "jobs": board_jobs(conn, uid, job_ids=kept) if kept else []}


# ---------- 数据源 and the agent ----------
@app.get("/api/sources")
def get_sources(request: Request, conn=Depends(get_conn)) -> list[dict]:
    """The 数据源 page as you see it: your own logins, and for an admin the board's sources too."""
    settings = load_settings()
    user = request.state.user
    return sources_overview(conn, _settings(conn, user["id"]),
                            x_ready=bool(source_config.effective_x_token(conn, settings)), user_id=user["id"],
                            admin=user["role"] == "admin", keywords=get_profile(conn, user["id"])["keywords"])


@app.get("/api/site-wishes")
def get_site_wishes(request: Request, conn=Depends(get_conn)) -> list[dict]:
    """Job sites people asked Ask Me for (admins)."""
    _admin_only(request)
    return site_wishes(conn)


@app.post("/api/x/run")
def x_run_now(request: Request, conn=Depends(get_conn)) -> dict:
    """现在搜一次 X: runs in the background; the 数据源 page shows when it's done."""
    settings = load_settings()
    if not source_config.effective_x_token(conn, settings):
        raise HTTPException(409, "X 尚未完成配置")
    prefs = _settings(conn)
    if prefs["sources"].get("X 直招") is not True:
        raise HTTPException(409, "请先启用 X 直招")
    if get_state(conn, "x")["running"]:
        raise HTTPException(409, "检索正在进行，请稍候")
    set_state(conn, "x", running=1, stop=0, phase="检索中")
    start_x_in_background(settings)
    log_event(conn, request.state.user["id"], "x-run", "")
    return {"started": True}


@app.post("/api/x/stop")
def x_stop(request: Request, conn=Depends(get_conn)) -> dict:
    """Stop an in-progress X run after its current step."""
    _admin_only(request)
    set_state(conn, "x", stop=1)
    log_event(conn, request.state.user["id"], "x-stop", "")
    return {"ok": True}


class SourceConfigIn(BaseModel):
    keywords: list[str] | str | None = None
    cities: list[str] | str | None = None
    maxOpen: int | None = None
    pauseSeconds: int | None = None
    maimaiPages: int | None = None
    linkedinPerLook: int | None = None
    intervalHours: int | None = None
    jobMaxAgeDays: int | None = None
    timeoutSeconds: int | None = None
    maxPerQuery: int | None = None
    includeHiringEn: bool | None = None
    includeHiringCn: bool | None = None
    extraQueries: list[str] | str | None = None


@app.get("/api/sources/{key}/config")
def get_login_source_config(key: str, request: Request, conn=Depends(get_conn)) -> dict:
    if key not in source_config.LOGIN_SOURCES:
        raise HTTPException(404, "不支持配置该数据源")
    return source_config.get_source_config(conn, request.state.user["id"], key, load_settings())


@app.put("/api/sources/{key}/config")
def save_login_source_config(key: str, body: SourceConfigIn, request: Request, conn=Depends(get_conn)) -> dict:
    if key not in source_config.LOGIN_SOURCES:
        raise HTTPException(404, "不支持配置该数据源")
    uid = request.state.user["id"]
    out = source_config.save_source_config(conn, uid, key, body.model_dump(exclude_unset=True), load_settings())
    log_event(conn, uid, "source-config", key)
    return out


class CustomSourceIn(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    kind: Literal["url", "rss", "api"] | None = None
    url: str | None = Field(default=None, max_length=600)
    companyName: str | None = Field(default=None, max_length=120)
    city: str | None = Field(default=None, max_length=60)
    config: dict | None = None
    intervalHours: int | None = None
    enabled: bool | None = None


@app.get("/api/custom-sources")
def list_user_custom_sources(request: Request, conn=Depends(get_conn)) -> list[dict]:
    return custom_sources.list_custom_sources(conn, request.state.user["id"])


@app.post("/api/custom-sources")
def create_user_custom_source(body: CustomSourceIn, request: Request, conn=Depends(get_conn)) -> dict:
    uid = request.state.user["id"]
    try:
        out = custom_sources.create_custom_source(conn, uid, body.model_dump(exclude_unset=True))
    except custom_sources.CustomSourceError as exc:
        raise HTTPException(422, str(exc)) from exc
    log_event(conn, uid, "custom-source-add", out["name"])
    return out


@app.put("/api/custom-sources/{cid}")
def update_user_custom_source(cid: int, body: CustomSourceIn, request: Request, conn=Depends(get_conn)) -> dict:
    uid = request.state.user["id"]
    try:
        out = custom_sources.update_custom_source(conn, uid, cid, body.model_dump(exclude_unset=True))
    except custom_sources.CustomSourceError as exc:
        raise HTTPException(422, str(exc)) from exc
    if out is None:
        raise HTTPException(404, "该自定义数据源不存在")
    log_event(conn, uid, "custom-source-edit", out["name"])
    return out


@app.delete("/api/custom-sources/{cid}")
def delete_user_custom_source(cid: int, request: Request, conn=Depends(get_conn)) -> dict:
    uid = request.state.user["id"]
    if not custom_sources.delete_custom_source(conn, uid, cid):
        raise HTTPException(404, "该自定义数据源不存在")
    log_event(conn, uid, "custom-source-del", str(cid))
    return {"deleted": True}


@app.post("/api/custom-sources/{cid}/run")
def run_user_custom_source(cid: int, request: Request, conn=Depends(get_conn)) -> dict:
    uid = request.state.user["id"]
    row = custom_sources.get_custom_source_row(conn, uid, cid)
    if not row:
        raise HTTPException(404, "该自定义数据源不存在")
    with web_client(load_settings()) as http:
        result = custom_sources.run_custom_source(conn, row, http)
    if result.get("new") and load_resumes(conn, uid):
        try:
            start_user_scoring(load_settings(), uid)
        except Exception:  # noqa: BLE001 - new jobs stay saved and are scored on the next run
            log.exception("starting scoring after custom source run")
    log_event(conn, uid, "custom-source-run", f"{cid}:{result.get('status')}")
    return result


def _site(site: str) -> str:
    if site not in SITES:
        raise HTTPException(404, "不支持该网站")
    return site


@app.post("/api/agent/{site}/run")
def agent_run_now(site: str, request: Request, conn=Depends(get_conn)) -> dict:
    """现在看一次 with your own login: the agent starts in the background; the 数据源 page shows its progress."""
    uid = request.state.user["id"]
    _site(site)
    if _settings(conn, uid)["sources"].get(SITES[site]["name"]) is not True:
        raise HTTPException(409, "请先启用该数据源")
    if not logins.cookies(conn, uid, site):
        raise HTTPException(409, "请先登录该网站")
    reason = why_not_now(conn, site, uid)
    if reason:
        raise HTTPException(409, reason)
    set_state(conn, site, user_id=uid, running=1, stop=0, phase="准备中", done=0, total=0)
    start_in_background(load_settings(), site, uid)
    log_event(conn, uid, "agent-run", SITES[site]["name"])
    return {"started": True}


@app.post("/api/agent/{site}/stop")
def agent_stop(site: str, request: Request, conn=Depends(get_conn)) -> dict:
    set_state(conn, _site(site), user_id=request.state.user["id"], stop=1)
    return {"ok": True}


@app.post("/api/agent/{site}/clear")
def agent_clear(site: str, request: Request, conn=Depends(get_conn)) -> dict:
    """You dealt with the verification yourself: the agent may go back tomorrow."""
    set_state(conn, _site(site), user_id=request.state.user["id"], risk=None, risk_url=None)
    return {"ok": True}


@app.post("/api/agent/{site}/loggedin")
def agent_logged_in(site: str, request: Request, conn=Depends(get_conn)) -> dict:
    """登录好了, for a site whose login the browser can't see by itself."""
    set_state(conn, _site(site), user_id=request.state.user["id"], logged_in_at=db.now_iso(), risk=None, risk_url=None)
    return {"ok": True}


@app.post("/api/agent/{site}/logout")
def agent_logout(site: str, request: Request, conn=Depends(get_conn)) -> dict:
    """退出登录: your saved login for the site is deleted and its switch turned off."""
    uid = request.state.user["id"]
    logins.forget(conn, uid, _site(site))
    set_state(conn, site, user_id=uid, logged_in_at=None, risk=None, risk_url=None)
    return {"ok": True}


@app.websocket("/api/browser/{site}/live")
async def browser_live(ws: WebSocket, site: str, mode: str = "login") -> None:
    """The site's page shown live on the board while you log in with your own account (mode=login) or deal with a
    verification (mode=check): frames go out as JPEG, your clicks, scrolling and typing come back in. It runs in a
    browser context of your own holding your saved login; what the site leaves in it is saved for you alone."""
    user = await run_in_threadpool(_user_for, ws.cookies.get(COOKIE))
    if site not in SITES or not _same_origin(ws.headers) or not user:
        await ws.close(code=4401)
        return
    await ws.accept()
    uid = user["id"]
    conf = SITES[site]
    settings = load_settings()
    conn = db.connect(settings.db_path)
    state = get_state(conn, site, uid)
    start = conf["login"] if mode == "login" else (state["risk_url"] or conf["home"])
    base, context = None, None
    try:
        base = devtools_url(settings)
        # Domestic sites go out through the Hong Kong relay (config.site_proxies); overseas sites straight from Singapore.
        context = (await abrowser_call(base, "Target.createBrowserContext",
                                       context_params(settings.site_proxies.get(site))))["browserContextId"]
        saved = logins.cookies(conn, uid, site)
        if saved:
            await abrowser_call(base, "Storage.setCookies", {"cookies": [settable(c) for c in saved], "browserContextId": context})
        session = await LiveSession.open(base, start, context)
    except BrowserError as exc:
        log.warning("live view of %s: %s", site, exc)
        await ws.send_json({"type": "error", "message": plain_error(exc)})
        await ws.close()
        if context:
            await _drop_context(base, context)
        conn.close()
        return
    login_page_rx = re.compile(conf["login_page"], re.I)
    seen = {"login": False}

    def keep() -> list[dict]:
        """Save what the site left in the context, if it is about this site at all; returns it."""
        cookies = context_cookies(base, context)
        if any(str(c.get("domain", "")).lstrip(".").endswith(conf["domain"]) for c in cookies):
            logins.save(conn, uid, site, cookies)
        return cookies

    async def on_event(msg: dict) -> None:
        if msg["method"] == "Page.screencastFrame":
            await ws.send_json({"type": "frame", "data": msg["params"]["data"]})
        elif msg["method"] == "Page.frameNavigated" and not msg["params"]["frame"].get("parentId"):
            address = msg["params"]["frame"].get("url", "").split("?")[0].split("#")[0]
            if login_page_rx.search(address):
                seen["login"] = True

    async def pump() -> None:
        try:
            await session.pump(on_event)
        except Exception:  # noqa: BLE001 - the page went away; tell the board
            pass
        try:
            await ws.send_json({"type": "error", "message": "页面连接已中断，请重新打开"})
        except Exception:  # noqa: BLE001 - the board left first
            pass

    async def watch_login() -> None:
        while True:
            await asyncio.sleep(1.5)
            names = await session.cookie_names(conf["cookie_url"])
            address = session.url.split("?")[0].split("#")[0]
            left_login = seen["login"] and conf["domain"] in address and not login_page_rx.search(address)
            if any(n in names for n in conf["login_cookies"]) or (not conf["cookies_certain"] and left_login):
                await run_in_threadpool(keep)
                set_state(conn, site, user_id=uid, logged_in_at=db.now_iso(), risk=None, risk_url=None)
                await ws.send_json({"type": "loggedIn"})
                return

    tasks = [asyncio.create_task(pump())]
    try:
        await session.start_screencast()
        if mode == "login":
            tasks.append(asyncio.create_task(watch_login()))
        while True:
            msg = await ws.receive_json()
            if isinstance(msg, dict):
                await session.input(msg)
    except (WebSocketDisconnect, BrowserError, asyncio.TimeoutError, ValueError, RuntimeError):
        pass
    finally:
        for task in tasks:
            task.cancel()
        # Saving what the site left (a verification you passed, or a login the page couldn't tell) and dropping the
        # context run on a thread of their own, so they happen even if this handler is cancelled as the connection goes.
        threading.Thread(target=_wrap_up_live, args=(base, context, keep, conn), daemon=True).start()
        await session.close()


def _wrap_up_live(base: str, context: str, keep, conn: sqlite3.Connection) -> None:
    try:
        keep()
    except (BrowserError, logins.LoginError):
        pass
    finally:
        try:
            browser_call(base, "Target.disposeBrowserContext", {"browserContextId": context})
        except BrowserError:
            pass
        conn.close()


async def _drop_context(base: str | None, context: str) -> None:
    try:
        await abrowser_call(base, "Target.disposeBrowserContext", {"browserContextId": context})
    except BrowserError:
        pass


class PushIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=200)


@app.post("/api/feishu/push")
def feishu_push(body: PushIn, request: Request, conn=Depends(get_conn)) -> dict:
    settings = load_settings()
    with httpx.Client() as http:
        target = feishu_from_settings(settings, http, conn)
        if not target:
            raise HTTPException(503, "飞书尚未完成配置")
        base, table = target
        try:
            result = push_jobs(conn, base, table, [_job_id(ref) for ref in body.ids], user_id=request.state.user["id"])
        except FeishuError as exc:
            raise HTTPException(502, f"写入飞书失败：{exc}") from exc
    log_event(conn, request.state.user["id"], "feishu", f"{result.get('created', 0)} 个岗位")
    return result


@app.get("/api/company-suggestions")
def new_companies(request: Request, conn=Depends(get_conn)) -> dict:
    return taste.overview(conn, request.state.user["id"])


@app.post("/api/company-suggestions/next")
def next_companies(request: Request, conn=Depends(get_conn)) -> dict:
    """换一批: the next batch when one is waiting; otherwise one is looked for, and the page keeps the old one until then."""
    user = request.state.user
    waiting = taste.waiting(conn, user["id"])
    if len(waiting) > 1:
        passing = conn.execute(
            """SELECT * FROM company_suggestions
               WHERE user_id = ? AND status = 'new' AND COALESCE(batch, 0) < ?""",
            (user["id"], waiting[1]),
        ).fetchall()
        taste.put_aside(conn, user["id"], before=waiting[1])
        for srow in passing:
            _mirror_suggestion_event(conn, user["id"], "company_pass", srow)
    elif not taste.may_look(conn, user):
        raise HTTPException(429, "今日推荐次数已达上限，请明日再试")
    else:
        taste.start(load_settings(), user["id"])
    return taste.overview(conn, user["id"])


@app.get("/api/company-suggestions/{sid}/logo")
def suggested_logo(sid: int, request: Request, conn=Depends(get_conn)) -> Response:
    row = conn.execute("SELECT logo, logo_type FROM company_suggestions WHERE id = ? AND user_id = ? AND logo IS NOT NULL",
                       (sid, request.state.user["id"])).fetchone()
    return _icon_response(row and (row["logo"], row["logo_type"]))


@app.post("/api/company-suggestions/{sid}/{decision}")
def decide_company(sid: int, decision: Literal["accept", "dismiss"], request: Request, conn=Depends(get_conn)) -> dict:
    """推荐新公司: 关注 (the company is read from then on) or 不感兴趣. Your own suggestions only. The first account's 关注
    puts the company on its Feishu list, everyone else's in 关注的公司."""
    user = request.state.user
    row = conn.execute("SELECT * FROM company_suggestions WHERE id = ? AND user_id = ?", (sid, user["id"])).fetchone()
    if not row:
        raise HTTPException(404, "该推荐不存在")
    if row["status"] != "new":
        return {"ok": True, "status": row["status"]}
    target = None
    upserted_company_id = None
    if decision == "accept":
        from .collectors import _MODULES
        from .feishu_sync import INDUSTRY_BY_TYPE, add_companies

        settings = load_settings()
        owner = user["id"] == OWNER_ID
        supported = (row["ats"] or "") in _MODULES
        company = {"name": row["name"], "careers_url": row["careers_url"], "ats": row["ats"] if supported else "unmapped",
                   "ats_slug": row["ats_slug"], "company_type": row["company_type"] if owner else None}
        with httpx.Client() as http:
            target = feishu_from_settings(settings, http, conn) if owner else None
            if target:
                try:
                    add_companies(*target, [row["name"]], industry=INDUSTRY_BY_TYPE.get(row["company_type"] or "", "互联网"), size="")
                except FeishuError as exc:
                    raise HTTPException(502, f"写入飞书失败：{exc}") from exc
        if target:  # that list is where its companies are kept
            upserted_company_id = upsert_company(conn, {**company, "origin": "list"}, merge=True)
        else:
            if not following.follow(conn, user["id"], [row["name"]]) and row["name"] not in following.names(conn, user["id"]):
                raise HTTPException(409, f"关注数量已达上限（{following.MAX_FOLLOWED} 家），请先在设置中移除部分公司")
            upserted_company_id = upsert_company(conn, {**company, "origin": "followed"}, merge=True)
            conn.execute("""UPDATE user_companies SET company_id = ?, status = ?, note = ?, checked_at = ?
                            WHERE user_id = ? AND name = ?""",
                         (upserted_company_id, "reading" if supported else "new",
                          "来自推荐" if supported else None, db.now_iso(), user["id"], row["name"]))
            conn.commit()
        if not supported:
            following.start_in_background(settings, user["id"])
        else:  # already read: its jobs join your board now
            prefs = _settings(conn, user["id"])
            refresh_filters(conn, prefs, user["id"])
            if load_resumes(conn, user["id"]) and pending_count(conn, prefs, user["id"]):
                start_user_scoring(settings, user["id"])
    conn.execute("UPDATE company_suggestions SET status = ?, decided_at = ? WHERE id = ?",
                 ("added" if decision == "accept" else "dismissed", db.now_iso(), sid))
    conn.commit()
    _mirror_suggestion_event(
        conn,
        user["id"],
        "company_accept" if decision == "accept" else "company_dismiss",
        row,
        company_id=upserted_company_id,
    )
    kept = None
    if decision == "accept":
        memory.bring_back(conn, user["id"], row["name"])  # hidden once, wanted after all
    else:
        kept = memory.remember(conn, user["id"], "company", sid)
        _mirror_behavior(
            conn,
            user["id"],
            "hide_company",
            "company",
            company_name=kept["company"],
            meta={
                "hide_id": int(kept["id"]),
                "whole": bool(kept["whole"]),
                "reasons": list(kept["reasons"]),
                "suggestion_id": int(sid),
            },
        )
        if kept["whole"]:
            refresh_filters(conn, _settings(conn, user["id"]), user["id"])
        memory.start(load_settings(), user["id"])
    taste.keep_some(conn, load_settings(), user)
    return {"ok": True, "status": "added" if decision == "accept" else "dismissed", "feishu": bool(target), "hide": kept}


# ---------- 关注的公司 ----------
class FollowIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)


@app.get("/api/following")
def get_following(request: Request, conn=Depends(get_conn)) -> list[dict]:
    return following.followed(conn, request.state.user["id"])


@app.post("/api/following")
def add_following(body: FollowIn, request: Request, conn=Depends(get_conn)) -> list[dict]:
    """关注一家公司: its careers site is looked for in the background. The first account's goes onto its Feishu list, and so
    isn't among the companies that come back."""
    uid = request.state.user["id"]
    added_names = following.follow(conn, uid, [body.name])
    if not added_names:
        raise HTTPException(409, "该公司已关注，或关注数量已达上限")
    _mirror_behavior(conn, uid, "company_follow", "company", company_name=added_names[0])
    following.added(conn, load_settings(), uid)
    return following.followed(conn, uid)


@app.delete("/api/following/{name:path}")  # :path, because a company's name may have a "/" in it
def remove_following(name: str, request: Request, conn=Depends(get_conn)) -> list[dict]:
    uid = request.state.user["id"]
    if following.unfollow(conn, uid, name):
        _mirror_behavior(conn, uid, "company_unfollow", "company", company_name=name.strip())
    refresh_filters(conn, _settings(conn, uid), uid)  # its careers-site jobs leave your board
    return following.followed(conn, uid)


# ---------- X 博主 ----------
class BloggerIn(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    kind: Literal["curator", "hiring"] = "curator"


@app.get("/api/bloggers")
def get_bloggers(request: Request, conn=Depends(get_conn)) -> dict:
    uid = request.state.user["id"]
    pick = bloggers.overview(conn, uid, x_ready=bool(source_config.effective_x_token(conn, load_settings())),
                             x_enabled=_settings(conn, uid)["sources"].get("X 直招") is True)
    return {"followed": bloggers.followed(conn, uid), "suggestions": pick["items"], "pick": pick}


@app.post("/api/blogger-suggestions/next")
def next_bloggers(request: Request, conn=Depends(get_conn)) -> dict:
    """换一批: the next waiting batch, or look for a new batch in the background (keeping the old one until ready)."""
    user = request.state.user
    settings = load_settings()
    x_token = source_config.effective_x_token(conn, settings)
    waiting = bloggers.waiting(conn, user["id"])
    if len(waiting) > 1:
        bloggers.put_aside(conn, user["id"], before=waiting[1])
    elif not x_token:
        raise HTTPException(503, "X 尚未接入，暂无法推荐博主")
    elif not bloggers.may_look(conn, user):
        raise HTTPException(429, "今日推荐次数已达上限，请明日再试")
    else:
        bloggers.start(settings, user["id"])
    return bloggers.overview(conn, user["id"], x_ready=bool(x_token),
                             x_enabled=_settings(conn, user["id"])["sources"].get("X 直招") is True)


@app.post("/api/bloggers")
def add_blogger(body: BloggerIn, request: Request, conn=Depends(get_conn)) -> list[dict]:
    """关注一个 X 博主 by its account (@name or a link to it); its new posts are read from the next look on."""
    uid = request.state.user["id"]
    handle = bloggers.clean_handle(body.username)
    if not handle:
        raise HTTPException(422, "X 账号仅可包含字母、数字和下划线，例如 @ai_jobs")
    settings = load_settings()
    x_token = source_config.effective_x_token(conn, settings)
    if not x_token:
        raise HTTPException(503, "X 尚未接入，暂无法关注博主")
    with httpx.Client(timeout=settings.http_timeout) as http:
        try:
            info = bloggers.lookup(http, x_token, handle)
        except (bloggers.BloggerError, httpx.HTTPError) as exc:
            log.warning("looking up @%s on X: %s", handle, exc)
            raise HTTPException(502, "查询失败，请稍后重试") from exc
    if not info:
        raise HTTPException(404, f"X 平台不存在账号 @{handle}")
    info["kind"] = body.kind
    if not bloggers.follow(conn, uid, info) and not any(b["username"] == info["username"] for b in bloggers.followed(conn, uid)):
        raise HTTPException(409, f"最多关注 {bloggers.MAX_FOLLOWED} 个博主")
    return bloggers.followed(conn, uid)


@app.delete("/api/bloggers/{username}")
def remove_blogger(username: str, request: Request, conn=Depends(get_conn)) -> list[dict]:
    uid = request.state.user["id"]
    bloggers.unfollow(conn, uid, bloggers.clean_handle(username) or "")
    refresh_filters(conn, _settings(conn, uid), uid)
    return bloggers.followed(conn, uid)


@app.post("/api/blogger-suggestions/{sid}/{decision}")
def decide_blogger(sid: int, decision: Literal["accept", "dismiss"], request: Request, conn=Depends(get_conn)) -> dict:
    """推荐的博主: 关注 or 不感兴趣 (your own suggestions only)."""
    user = request.state.user
    srow = conn.execute("SELECT * FROM blogger_suggestions WHERE id = ? AND user_id = ?", (sid, user["id"])).fetchone()
    result = bloggers.decide(conn, user["id"], sid, decision == "accept")
    if result is None:
        raise HTTPException(404, "该推荐不存在")
    if srow and srow["status"] == "new":
        _mirror_behavior(
            conn,
            user["id"],
            "blogger_accept" if decision == "accept" else "blogger_dismiss",
            "blogger",
            title=srow["name"] or srow["username"],
            meta={
                "suggestion_id": int(sid),
                "username": srow["username"],
                "kind": srow["kind"],
            },
        )
    bloggers.keep_some(conn, load_settings(), user)
    return {"ok": True, **result}


# ---------- 意见与建议 ----------
class FeedbackIn(BaseModel):
    text: str = Field(min_length=1, max_length=feedback.MAX_TEXT)
    context: str = Field(default="", max_length=80)


@app.post("/api/feedback")
def post_feedback(body: FeedbackIn, request: Request, conn=Depends(get_conn)) -> dict:
    uid = request.state.user["id"]
    if request.state.user["role"] != "admin":
        today = conn.execute("SELECT COUNT(*) AS n FROM feedback WHERE user_id = ? AND created_at >= ?",
                             (uid, db.now_iso()[:10])).fetchone()["n"]
        if today >= 20:
            raise HTTPException(429, "今日提交次数已达上限，请明日再试")
    try:
        return feedback.add(conn, uid, body.text, source="form", context=body.context)
    except feedback.FeedbackError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/feedback")
def my_feedback(request: Request, conn=Depends(get_conn)) -> list[dict]:
    """Your notes and the replies to them, newest first. Reading them clears the dot on 设置."""
    uid = request.state.user["id"]
    items = feedback.mine(conn, uid)
    feedback.mark_replies_seen(conn, uid)
    return items


# ---------- 平台 (admins) ----------
@app.get("/api/admin/overview")
def admin_overview(request: Request, conn=Depends(get_conn)) -> dict:
    return admin_page.overview(conn, request.state.user["id"])


@app.get("/api/admin/runs")
def admin_runs(before_id: int | None = None, limit: int = 30, conn=Depends(get_conn)) -> dict:
    return admin_page.list_runs(conn, before_id=before_id, limit=limit)


@app.get("/api/admin/events")
def admin_events(before_id: int | None = None, limit: int = 40, conn=Depends(get_conn)) -> dict:
    return admin_page.list_events(conn, before_id=before_id, limit=limit)


@app.post("/api/admin/feedback/seen")
def admin_feedback_seen(conn=Depends(get_conn)) -> dict:
    """The admin looked at the list: new notes become read, and the dot on 平台 goes."""
    feedback.mark_read(conn)
    return {"ok": True}


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=feedback.MAX_TEXT)


@app.post("/api/admin/feedback/{fid}/reply")
def admin_feedback_reply(fid: int, body: ReplyIn, request: Request, conn=Depends(get_conn)) -> dict:
    try:
        return feedback.reply(conn, fid, request.state.user["id"], body.text)
    except feedback.FeedbackError as exc:
        raise HTTPException(404 if "不存在" in str(exc) else 422, str(exc)) from exc


class StatusIn(BaseModel):
    status: Literal["new", "read", "done"]


@app.post("/api/admin/feedback/{fid}/status")
def admin_feedback_status(fid: int, body: StatusIn, conn=Depends(get_conn)) -> dict:
    try:
        return feedback.set_status(conn, fid, body.status)
    except feedback.FeedbackError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/api/admin/sources/{key}/config")
def admin_get_source_config(key: str, conn=Depends(get_conn)) -> dict:
    if key not in source_config.SHARED_SOURCES:
        raise HTTPException(404, "不支持配置该共享数据源")
    return source_config.get_source_config(conn, source_config.SHARED_USER_ID, key, load_settings())


@app.put("/api/admin/sources/{key}/config")
def admin_save_source_config(key: str, body: SourceConfigIn, request: Request, conn=Depends(get_conn)) -> dict:
    if key not in source_config.SHARED_SOURCES:
        raise HTTPException(404, "不支持配置该共享数据源")
    out = source_config.save_source_config(
        conn, source_config.SHARED_USER_ID, key, body.model_dump(exclude_unset=True), load_settings()
    )
    log_event(conn, request.state.user["id"], "admin-source-config", key)
    return out


class CompanyIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    shortName: str | None = Field(default=None, max_length=80)
    companyType: str | None = Field(default=None, max_length=60)
    companySize: str | None = Field(default=None, max_length=60)
    careersUrl: str | None = Field(default=None, max_length=500)
    active: bool | None = None


@app.get("/api/admin/companies")
def admin_list_companies(conn=Depends(get_conn)) -> list[dict]:
    return source_config.list_companies(conn)


@app.post("/api/admin/companies")
def admin_add_company(body: CompanyIn, request: Request, conn=Depends(get_conn)) -> dict:
    try:
        out = source_config.add_company(conn, body.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    log_event(conn, request.state.user["id"], "admin-company-add", out["name"])
    return out


@app.patch("/api/admin/companies/{cid}")
def admin_update_company(cid: int, body: CompanyIn, request: Request, conn=Depends(get_conn)) -> dict:
    try:
        out = source_config.update_company(conn, cid, body.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if out is None:
        raise HTTPException(404, "该公司不存在")
    log_event(conn, request.state.user["id"], "admin-company-edit", out["name"])
    return out


@app.delete("/api/admin/companies/{cid}")
def admin_delete_company(cid: int, request: Request, conn=Depends(get_conn)) -> dict:
    out = source_config.delete_company(conn, cid)
    if out is None:
        raise HTTPException(404, "该公司不存在")
    log_event(conn, request.state.user["id"], "admin-company-del", str(cid))
    return out


class PlatformConfigIn(BaseModel):
    feishuApp: str | None = Field(default=None, max_length=160)
    feishuTable: str | None = Field(default=None, max_length=160)
    feishuToken: str | None = Field(default=None, max_length=512)
    clearFeishuToken: bool | None = None
    xBearerToken: str | None = Field(default=None, max_length=512)
    clearXBearerToken: bool | None = None
    xMaxPerQuery: int | None = None
    xIntervalHours: int | None = None
    careersIntervalHours: int | None = None
    agentTimes: list[str] | str | None = None
    agentDefaultMaxOpen: int | None = None
    hideRetentionDays: int | None = None
    jobMaxAgeDays: int | None = None
    memoryEnabled: bool | None = None
    memoryMaxLines: int | None = None
    memoryMaxBytes: int | None = None
    memoryIdleSeconds: int | None = None
    memoryTtlDays: int | None = None
    memoryScoringMaxChars: int | None = None
    memoryDiscoveryMaxChars: int | None = None
    memoryBehaviorEnabled: bool | None = None
    memoryBehaviorSemanticEnabled: bool | None = None
    chatCompactEnabled: bool | None = None
    chatCompactKeepTurns: int | None = None
    chatCompactSoftChars: int | None = None
    chatCompactSwitchChars: int | None = None
    chatCompactHardChars: int | None = None
    chatCompactLargeDocChars: int | None = None
    chatCompactSummaryMaxChars: int | None = None

    @field_validator(
        "xMaxPerQuery", "xIntervalHours", "careersIntervalHours", "agentDefaultMaxOpen",
        "hideRetentionDays", "jobMaxAgeDays", "memoryMaxLines", "memoryMaxBytes",
        "memoryIdleSeconds", "memoryTtlDays", "memoryScoringMaxChars", "memoryDiscoveryMaxChars",
        "chatCompactKeepTurns", "chatCompactSoftChars", "chatCompactSwitchChars",
        "chatCompactHardChars", "chatCompactLargeDocChars", "chatCompactSummaryMaxChars",
        mode="before",
    )
    @classmethod
    def _reject_bool_for_int(cls, v):
        if isinstance(v, bool):
            raise ValueError("整型配置不能为布尔值")
        return v


@app.get("/api/admin/platform-config")
def admin_get_platform_config(conn=Depends(get_conn)) -> dict:
    return source_config.get_platform_config(conn, load_settings())


@app.put("/api/admin/platform-config")
def admin_save_platform_config(body: PlatformConfigIn, request: Request, conn=Depends(get_conn)) -> dict:
    patch = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    try:
        out = source_config.save_platform_config(conn, load_settings(), patch)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    log_event(conn, request.state.user["id"], "admin-platform-config", "")
    return out


@app.get("/api/status")
def status(conn=Depends(get_conn)) -> dict:
    runs = [dict(r) | {"summary": json.loads(r["summary"] or "{}")} for r in
            conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 10")]
    cost = [dict(r) for r in conn.execute(
        """SELECT substr(created_at, 1, 10) AS day, model, COUNT(*) AS calls, ROUND(SUM(cost_cny), 4) AS cost_cny
           FROM llm_calls GROUP BY day, model ORDER BY day DESC LIMIT 30""")]
    counts = dict(conn.execute(
        """SELECT COUNT(*) AS open_jobs,
                  (SELECT COUNT(*) FROM user_jobs u JOIN jobs j ON j.id = u.job_id
                   WHERE j.status = 'open' AND u.user_id = 1 AND u.filter_reason IS NULL) AS visible,
                  (SELECT COUNT(*) FROM user_jobs u JOIN jobs j ON j.id = u.job_id
                   WHERE j.status = 'open' AND u.user_id = 1 AND u.scored_hash IS NOT NULL) AS scored
           FROM jobs WHERE status = 'open'""").fetchone())
    return {"jobs": counts, "runs": runs, "cost": cost}


@app.get("/favicon.ico")
def favicon() -> FileResponse:
    """Browsers that ignore the page's <link rel="icon"> ask for this; give them the same picture."""
    return FileResponse(FRONTEND_DIR / "favicon.svg", media_type="image/svg+xml",
                        headers={"Cache-Control": "public, max-age=86400"})


# The board itself. Registered last so /data.js and /api/* above take precedence.
@app.get("/sources", include_in_schema=False)
@app.get("/settings", include_in_schema=False)
@app.get("/platform", include_in_schema=False)
def pages() -> FileResponse:
    """数据源, 设置 and 平台 are pages of the board's own script, each at its own address (app.js PAGES)."""
    return FileResponse(FRONTEND_DIR / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="board")
