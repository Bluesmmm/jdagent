"""Against a real Chromium: the agent reads pages through DevTools in a context holding one account's login, the
live login view streams, takes input and saves the login for that account alone, and contexts keep logins apart.

Skipped unless JOBBOARD_TEST_CDP points at a Chromium started with --remote-debugging-port, for example:
    chromium --headless=new --remote-debugging-port=9335 --user-data-dir=/tmp/cdp-test about:blank
    JOBBOARD_TEST_CDP=127.0.0.1:9335 pytest tests/test_browser_live.py
A small fake job site is served from this process.
"""
import base64
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient

from app import db
from tests.test_scoring import FakeLLM, model_output

CDP = os.environ.get("JOBBOARD_TEST_CDP")
pytestmark = pytest.mark.skipif(not CDP, reason="needs a real Chromium: set JOBBOARD_TEST_CDP=host:port")

JD = "岗位职责：负责大模型后训练（SFT、RLHF、GRPO）的研究与落地，搭建评测体系。" * 8


def page(body, title="页面"):
    return f"<!doctype html><html><head><meta charset='utf-8'><title>{title}</title></head><body>{body}</body></html>"


class Site(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_html(self, html, headers=None, code=200):
        data = html.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/login":
            return self.send_html(page(
                "<form action='/login-done'><input name='phone' autofocus "
                "style='position:fixed;top:0;left:0;width:100%;height:240px;font-size:48px'></form>", "登录"))
        if path == "/login-done":
            self.send_response(302)
            self.send_header("Set-Cookie", "wt2=signed-in; Path=/")
            self.send_header("Location", "/home")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/home":
            return self.send_html(page("<h1>首页</h1>", "首页"))
        if path == "/search":
            if "wt2=signed-in" not in (self.headers.get("Cookie") or ""):  # the list is for logged-in visitors
                self.send_response(302)
                self.send_header("Location", "/login")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return self.send_html(page("""
              <div id="list">
                <div><a href="/job_detail/aaa1.html?securityId=s1">大模型后训练工程师</a><p>智谱 · 北京</p></div>
                <div><a href="/job_detail/bbb2.html">强化学习研究员</a><p>月之暗面 · 北京</p></div>
                <div><a href="/job_detail/ccc3.html">大模型算法实习生</a><p>某公司</p></div>
              </div>
              <script>setTimeout(() => document.getElementById('list').insertAdjacentHTML('beforeend',
                '<div><a href="/job_detail/ddd4.html">Agent 工程师</a><p>DeepSeek · 北京</p></div>'), 1000);</script>""", "搜索"),
                {"Set-Cookie": "seen=1; Path=/"})
        if path.startswith("/job_detail/"):
            return self.send_html(page(f"<h1>{path}</h1><p>北京</p><div>{JD}</div>", "岗位"))
        return self.send_html(page("not found"), code=404)


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://localhost:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture
def env(tmp_path, monkeypatch, site):
    from app import agent

    monkeypatch.setenv("BROWSER_CDP", CDP)
    monkeypatch.setenv("APP_DB", str(tmp_path / "live.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    boss = {**agent.SITES["boss"], "domain": "localhost", "cookie_url": site + "/", "login": site + "/login",
            "home": site + "/home", "pause": 1, "job": r"localhost:\d+/job_detail/([\w~-]+)\.html",
            "login_page": r"localhost:\d+/login$"}
    monkeypatch.setitem(agent.SITES, "boss", boss)
    monkeypatch.setattr(agent, "searches", lambda key, settings, today, look=0, keywords=(): [{"label": "后训练", "url": site + "/search?q=1"}] if key == "boss" else [])
    conn = db.connect(tmp_path / "live.db")
    conn.execute("""INSERT INTO resumes (id, name, lang, text, placeholder, updated_at)
                    VALUES ('cn', '中文简历', '中文', '后训练', 1, 'x'), ('en', 'EN resume', 'EN', 'harness', 1, 'x')""")
    from app.prefs import default_settings

    from app import logins
    from app.auth import create_user

    create_user(conn, "admin", "admin-password", admin=True)
    db.save_preferences(conn, default_settings(), "test")
    logins.set_switches(conn, 1, {"BOSS直聘": True})
    yield conn, site
    conn.close()


def test_the_live_view_streams_the_page_and_sees_the_login(env):
    from app import api, logins
    from app.browser import browser_call, devtools_url
    from app.config import load_settings

    conn, site = env
    base = devtools_url(load_settings())
    before = set(browser_call(base, "Target.getBrowserContexts").get("browserContextIds", []))
    client = TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"}).status_code == 200
    with client.websocket_connect("/api/browser/boss/live?mode=login") as ws:
        frame = ws.receive_json()
        assert frame["type"] == "frame" and base64.b64decode(frame["data"])[:2] == b"\xff\xd8"  # a JPEG of the page
        ws.send_json({"type": "click", "x": 0.5, "y": 0.03})
        ws.send_json({"type": "text", "text": "13800000000"})
        ws.send_json({"type": "key", "key": "Enter"})  # the fake site logs you in on submit
        deadline = time.monotonic() + 20
        got = None
        while time.monotonic() < deadline:
            msg = ws.receive_json()
            if msg["type"] == "loggedIn":
                got = msg
                break
        assert got, "the login was not seen"
    from app.agent import get_state

    assert get_state(conn, "boss", 1)["logged_in_at"]
    # The login is saved for this account, and only there: not in the browser's own profile, and the context the
    # view used is gone.
    assert "wt2" in {c["name"] for c in logins.cookies(conn, 1, "boss")}
    assert "wt2" not in {c["name"] for c in browser_call(base, "Storage.getCookies").get("cookies", [])}
    for _ in range(20):
        if set(browser_call(base, "Target.getBrowserContexts").get("browserContextIds", [])) <= before:
            break
        time.sleep(0.25)
    assert set(browser_call(base, "Target.getBrowserContexts").get("browserContextIds", [])) <= before


def test_contexts_keep_logins_apart(env):
    from app.browser import Context, devtools_url
    from app.config import load_settings

    conn, site = env
    base = devtools_url(load_settings())
    mine = Context(base, [{"name": "wt2", "value": "signed-in", "domain": "localhost", "path": "/"}])
    theirs = Context(base)
    try:
        a, b = mine.page(), theirs.page()
        try:
            a.navigate(site + "/search?q=1")
            b.navigate(site + "/search?q=1")
            assert "/search" in a.evaluate("location.href") and "/login" in b.evaluate("location.href")
        finally:
            a.close()
            b.close()
        assert {"wt2", "seen"} <= {c["name"] for c in mine.cookies()} and "wt2" not in {c["name"] for c in theirs.cookies()}
    finally:
        mine.close()
        theirs.close()


def test_the_agent_reads_real_pages(env, monkeypatch):
    from app import agent_run
    from app.config import load_settings
    from tests.test_importer import EXTRACTED

    from app import logins

    conn, site = env
    settings = load_settings()
    logins.save(conn, 1, "boss", [{"name": "wt2", "value": "signed-in", "domain": "localhost", "path": "/"}])
    outputs = []
    for title in ("大模型后训练工程师", "强化学习研究员", "Agent 工程师"):
        outputs += [{**EXTRACTED, "title": title}, model_output()]
    monkeypatch.setattr(agent_run, "GLMClient", lambda s, c: FakeLLM(*outputs))
    result = agent_run.run_site(conn, settings, "boss", 1, sleep=time.sleep)  # real waits: the list keeps loading
    assert result["status"] == "ok", result
    assert (result["searched"], result["found"], result["opened"], result["imported"]) == (1, 4, 3, 3)  # intern left out
    titles = {r["title"] for r in conn.execute("SELECT title FROM jobs WHERE source = 'boss'")}
    assert titles == {"大模型后训练工程师", "强化学习研究员", "Agent 工程师"}
    # The search only answers with the account's login cookie in the context; what it set is kept for the account.
    assert {"wt2", "seen"} <= {c["name"] for c in logins.cookies(conn, 1, "boss")}


class Proxy(BaseHTTPRequestHandler):
    """A forward proxy that is also the site behind it: a request reaching it for http://maimai.test/… went through
    the proxy (nothing else can reach that name), and is answered here."""
    seen: list = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        Proxy.seen.append(self.path)
        if not self.path.startswith("http://maimai.test"):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = page("<h1>经代理打开</h1>", "脉脉").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def test_a_context_with_a_proxy_goes_out_through_it_and_others_do_not(env):
    """What SITE_PROXY_MAIMAI does in the real browser: Target.createBrowserContext's proxyServer sends that context's
    pages through the proxy, which also looks the site's name up; a context without it doesn't use it."""
    from app.browser import BrowserError, Context, devtools_url
    from app.config import load_settings

    server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Proxy.seen = []
    base = devtools_url(load_settings())
    through = Context(base, proxy=f"http://127.0.0.1:{server.server_address[1]}")
    straight = Context(base)
    try:
        a, b = through.page(), straight.page()
        try:
            a.navigate("http://maimai.test/platform/login")
            assert a.evaluate("document.title") == "脉脉" and "经代理打开" in a.evaluate("document.body.innerText")
            with pytest.raises(BrowserError):  # nothing outside the proxy knows that name
                b.navigate("http://maimai.test/platform/login")
        finally:
            a.close()
            b.close()
        assert Proxy.seen and all(p.startswith("http://maimai.test") for p in Proxy.seen)
        assert sum("/platform/login" in p for p in Proxy.seen) == 1  # the proxied context's, not the other one's
    finally:
        through.close()
        straight.close()
        server.shutdown()


def test_a_redraw_touches_only_what_differs():
    """The page redraws itself every few seconds while a site is being read; until 2026-12-23 all of it was replaced each
    time, which showed as flicker."""
    from app.browser import Context
    from tests.test_page_rules import APP_JS, js_function

    entrances = next(line for line in APP_JS.splitlines() if "const ENTRANCES" in line)
    functions = "\n".join([entrances, *map(js_function, ("keyOf", "stillMoving", "patchNode", "patchChildren"))])
    context = Context(f"http://{CDP}")
    tab = context.page()
    try:
        out = tab.evaluate("(() => {" + functions + """
          document.body.innerHTML = '<div id="app"></div>';
          const app = document.getElementById("app");
          const draw = (html, calm) => { const t = document.createElement("template"); t.innerHTML = html; patchChildren(app, t.content, calm); };
          const list = (names, done) => `<ul>${names.map(n => `<li data-flip="${n}">${n}</li>`).join("")}</ul><p class="bar" style="width:${done}%">${done}</p><input id="f" value="">`;
          draw(list(["a", "b", "c"], 10));
          const li = n => app.querySelector(`[data-flip="${n}"]`), [a, b, c, bar, field] = [li("a"), li("b"), li("c"), app.querySelector(".bar"), app.querySelector("input")];
          bar.style.color = "red";
          field.focus(); field.value = "typing";
          draw(list(["c", "a", "d"], 40), true);
          const calm = [li("c") === c, li("a") === a, b.isConnected, [...app.querySelectorAll("li")].map(x => x.textContent).join(""),
                        app.querySelector(".bar") === bar, bar.style.width, field.value, document.activeElement === field];
          draw(list(["c", "a", "d"], 40));
          return [...calm, field.value];  // drawn for something the person did: the field shows what the page says
        })()""")
    finally:
        tab.close()
        context.close()
    assert out == [True, True, False, "cad", True, "40%", "typing", True, ""]
