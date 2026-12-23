"""The server's own Chromium (the `browser` container), driven over the Chrome DevTools protocol.

Sites people log in to (BOSS直聘, 脉脉, LinkedIn) are opened in this browser. Each account gets a context of its own
(Context: like a private window, with its own cookies), filled with that account's saved login while it is in use and
closed afterwards, so one browser serves everyone and logins never mix. While you log in, the board shows the page live
and passes your clicks and typing through (LiveSession); afterwards the agent reads pages with it (Page).
"""
from __future__ import annotations

import asyncio
import json
import re
import socket
import time
from collections.abc import Awaitable, Callable
from urllib.parse import quote

import httpx
from websockets.asyncio.client import connect as async_connect
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect as sync_connect

from .config import Settings

MAX_MESSAGE = 64 * 1024 * 1024
URL_SAFE = ":/?&=%#~+@,;!$*'()"
DOWN = "浏览服务暂无响应，请稍后重试"


class BrowserError(Exception):
    pass


def plain_error(exc: BrowserError) -> str:
    """What a page says about it. The browser's own words (method names, net::ERR_…) are for the log."""
    text = str(exc)
    return DOWN if re.search(r"[A-Za-z]{2}", text) else text


def devtools_url(settings: Settings) -> str:
    """http://<ip>:<port>. DevTools only answers requests addressed to an IP address or localhost."""
    host, _, port = settings.browser_cdp.partition(":")
    try:
        ip = socket.gethostbyname(host)
    except OSError as exc:
        raise BrowserError("浏览服务未启动") from exc
    return f"http://{ip}:{port or '9223'}"


def _browser_ws(base: str, timeout: float) -> str:
    return httpx.get(f"{base}/json/version", timeout=timeout).json()["webSocketDebuggerUrl"]


def browser_call(base: str, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
    """One command to the browser itself rather than a tab: contexts, and the cookies in them."""
    try:
        with sync_connect(_browser_ws(base, timeout), max_size=MAX_MESSAGE, open_timeout=timeout) as ws:
            ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
            deadline = time.monotonic() + timeout
            while True:
                msg = json.loads(ws.recv(timeout=max(0.1, deadline - time.monotonic())))
                if msg.get("id") == 1:
                    if "error" in msg:
                        raise BrowserError(f"{method}: {msg['error'].get('message', '')}")
                    return msg.get("result") or {}
    except (httpx.HTTPError, OSError, TimeoutError, ValueError, KeyError, WebSocketException) as exc:
        raise BrowserError(DOWN) from exc


async def abrowser_call(base: str, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
    """browser_call for the live view, which runs in the API's event loop."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as http:
            ws_url = (await http.get(f"{base}/json/version")).json()["webSocketDebuggerUrl"]
        async with async_connect(ws_url, max_size=MAX_MESSAGE, open_timeout=timeout) as ws:
            await ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
            async with asyncio.timeout(timeout):
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("id") == 1:
                        if "error" in msg:
                            raise BrowserError(f"{method}: {msg['error'].get('message', '')}")
                        return msg.get("result") or {}
    except (httpx.HTTPError, OSError, TimeoutError, ValueError, KeyError, WebSocketException) as exc:
        raise BrowserError(DOWN) from exc
    raise BrowserError(DOWN)


# What Storage.setCookies takes back of what Storage.getCookies gives.
COOKIE_FIELDS = ("name", "value", "domain", "path", "secure", "httpOnly", "sameSite", "priority", "sourceScheme",
                 "sourcePort")


def settable(cookie: dict) -> dict:
    out = {k: cookie[k] for k in COOKIE_FIELDS if k in cookie}
    if not cookie.get("session") and isinstance(cookie.get("expires"), (int, float)) and cookie["expires"] > 0:
        out["expires"] = cookie["expires"]
    return out


def context_cookies(base: str, context: str) -> list[dict]:
    return browser_call(base, "Storage.getCookies", {"browserContextId": context}).get("cookies", [])


def _tab(base: str, target_id: str) -> dict:
    host = base.split("://", 1)[-1]
    return {"id": target_id, "webSocketDebuggerUrl": f"ws://{host}/devtools/page/{target_id}"}


def open_tab(base: str, url: str = "about:blank", context: str | None = None) -> dict:
    """A new tab, in `context` when given (a Context's id), else in the browser's own profile."""
    if context:
        return _tab(base, browser_call(base, "Target.createTarget", {"url": url, "browserContextId": context})["targetId"])
    try:
        resp = httpx.put(f"{base}/json/new?{quote(url, safe=URL_SAFE)}", timeout=10)
        resp.raise_for_status()
        return resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise BrowserError(DOWN) from exc


def context_params(proxy: str | None = None) -> dict:
    """Target.createBrowserContext's parameters. With `proxy`, everything the context loads goes out through it (the
    site's own name is resolved there too); other contexts are untouched."""
    params: dict = {"disposeOnDetach": False}
    if proxy:
        params["proxyServer"] = proxy
    return params


class Context:
    """A context of one account's own in the server's browser: its cookies are the account's saved login and nobody
    else's. Close it when done; the cookies the site set meanwhile are read back with cookies(). With `proxy`, its
    pages go out through that proxy (config.site_proxies)."""

    def __init__(self, base: str, cookies: list[dict] | None = None, proxy: str | None = None):
        self.base = base
        self.id = browser_call(base, "Target.createBrowserContext", context_params(proxy))["browserContextId"]
        if cookies:
            try:
                browser_call(base, "Storage.setCookies", {"cookies": [settable(c) for c in cookies], "browserContextId": self.id})
            except BrowserError:
                self.close()
                raise

    def cookies(self) -> list[dict]:
        return context_cookies(self.base, self.id)

    def page(self, url: str = "about:blank") -> Page:
        return Page(self.base, url, context=self.id)

    def close(self) -> None:
        try:
            browser_call(self.base, "Target.disposeBrowserContext", {"browserContextId": self.id})
        except BrowserError:
            pass


def close_tab(base: str, target_id: str) -> None:
    try:
        httpx.get(f"{base}/json/close/{target_id}", timeout=5)
    except httpx.HTTPError:
        pass


class Page:
    """One tab for one thread: each command waits for its answer; page events are kept to wait for loads."""

    def __init__(self, base: str, url: str = "about:blank", context: str | None = None):
        self.base = base
        self.target = open_tab(base, url, context)
        try:
            # Entered by hand rather than in a `with` block: the connection lives as long as this Page.
            self.ws = sync_connect(self.target["webSocketDebuggerUrl"], max_size=MAX_MESSAGE, open_timeout=10).__enter__()
        except (OSError, TimeoutError, KeyError, WebSocketException) as exc:
            close_tab(base, self.target.get("id", ""))
            raise BrowserError(DOWN) from exc
        self.seq = 0
        self.events: list[dict] = []
        self.send("Page.enable")

    def _recv(self, deadline: float, what: str) -> dict:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(what)
        try:
            return json.loads(self.ws.recv(timeout=left))
        except WebSocketException as exc:
            raise BrowserError("页面连接已中断") from exc

    def send(self, method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
        self.seq += 1
        mid = self.seq
        try:
            self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        except WebSocketException as exc:
            raise BrowserError("页面连接已中断") from exc
        deadline = time.monotonic() + timeout
        while True:
            try:
                msg = self._recv(deadline, method)
            except TimeoutError as exc:
                raise BrowserError(f"浏览服务响应超时（{method}）") from exc
            if msg.get("id") == mid:
                if "error" in msg:
                    raise BrowserError(f"{method}: {msg['error'].get('message', '')}")
                return msg.get("result") or {}
            if "method" in msg:
                self.events.append(msg)

    def navigate(self, url: str, timeout: float = 40.0) -> None:
        """Open a page and wait for it to load. A page still loading after `timeout` is read as far as it got."""
        self.events.clear()
        result = self.send("Page.navigate", {"url": url}, timeout)
        if result.get("errorText"):
            raise BrowserError(f"页面无法打开：{result['errorText']}")
        deadline = time.monotonic() + timeout
        while not any(e.get("method") == "Page.loadEventFired" for e in self.events):
            try:
                msg = self._recv(deadline, "页面加载")
            except TimeoutError:
                return
            if "method" in msg:
                self.events.append(msg)

    def evaluate(self, expression: str, timeout: float = 30.0):
        result = self.send("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True}, timeout)
        if result.get("exceptionDetails"):
            raise BrowserError("页面脚本出错")
        return (result.get("result") or {}).get("value")

    def close(self) -> None:
        try:
            self.ws.close()
        except (OSError, WebSocketException):
            pass
        close_tab(self.base, self.target.get("id", ""))


# Keys passed through from the board while you type into a page.
KEYS = {"Enter": 13, "Backspace": 8, "Tab": 9, "Escape": 27, "Delete": 46,
        "ArrowLeft": 37, "ArrowUp": 38, "ArrowRight": 39, "ArrowDown": 40}


class LiveSession:
    """A tab shown live on the board: frames go out, your clicks, scrolling and typing come in."""

    def __init__(self, base: str, target: dict, cdp):
        self.base = base
        self.target = target
        self.cdp = cdp
        self.seq = 0
        self.pending: dict[int, asyncio.Future] = {}
        self.size = (1280.0, 800.0)  # the page's viewport in CSS pixels, from the latest frame
        self.url = ""

    @classmethod
    async def open(cls, base: str, url: str, context: str | None = None) -> LiveSession:
        """A tab on `url`, in `context` when given (the account's own; see Context)."""
        try:
            if context:
                made = await abrowser_call(base, "Target.createTarget", {"url": url, "browserContextId": context})
                target = _tab(base, made["targetId"])
            else:
                async with httpx.AsyncClient(timeout=10) as http:
                    resp = await http.put(f"{base}/json/new?{quote(url, safe=URL_SAFE)}")
                    resp.raise_for_status()
                    target = resp.json()
            cdp = await async_connect(target["webSocketDebuggerUrl"], max_size=MAX_MESSAGE, open_timeout=10)
        except (httpx.HTTPError, OSError, TimeoutError, ValueError, KeyError, WebSocketException) as exc:
            raise BrowserError(DOWN) from exc
        return cls(base, target, cdp)

    async def notify(self, method: str, params: dict | None = None) -> None:
        """A command whose answer nobody waits for."""
        self.seq += 1
        await self.cdp.send(json.dumps({"id": self.seq, "method": method, "params": params or {}}))

    async def call(self, method: str, params: dict | None = None, timeout: float = 15.0) -> dict:
        self.seq += 1
        mid = self.seq
        future = asyncio.get_running_loop().create_future()
        self.pending[mid] = future
        await self.cdp.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        try:
            return await asyncio.wait_for(future, timeout)
        finally:
            self.pending.pop(mid, None)

    async def pump(self, on_event: Callable[[dict], Awaitable[None]]) -> None:
        """Read the tab's messages until it closes: answers resolve calls, events go to `on_event`."""
        async for raw in self.cdp:
            msg = json.loads(raw)
            if "id" in msg:
                future = self.pending.get(msg["id"])
                if future and not future.done():
                    if "error" in msg:
                        future.set_exception(BrowserError(msg["error"].get("message", "")))
                    else:
                        future.set_result(msg.get("result") or {})
            elif msg.get("method") == "Page.screencastFrame":
                meta = msg["params"].get("metadata") or {}
                self.size = (float(meta.get("deviceWidth") or self.size[0]), float(meta.get("deviceHeight") or self.size[1]))
                await self.notify("Page.screencastFrameAck", {"sessionId": msg["params"]["sessionId"]})
                await on_event(msg)
            elif "method" in msg:
                if msg["method"] == "Page.frameNavigated" and not msg["params"]["frame"].get("parentId"):
                    self.url = msg["params"]["frame"].get("url", "")
                await on_event(msg)

    async def start_screencast(self) -> None:
        await self.call("Page.enable")
        await self.call("Page.startScreencast", {"format": "jpeg", "quality": 70, "maxWidth": 1280, "maxHeight": 900})

    async def cookie_names(self, url: str) -> set[str]:
        result = await self.call("Network.getCookies", {"urls": [url]})
        return {c.get("name") for c in result.get("cookies", [])}

    async def input(self, msg: dict) -> None:
        """Your click, scroll or typing on the board, done on the page."""
        kind = msg.get("type")
        if kind in ("click", "wheel"):
            try:
                x = max(0.0, min(1.0, float(msg.get("x", 0)))) * self.size[0]
                y = max(0.0, min(1.0, float(msg.get("y", 0)))) * self.size[1]
            except (TypeError, ValueError):
                return
            if kind == "click":
                for step in ("mousePressed", "mouseReleased"):
                    await self.call("Input.dispatchMouseEvent", {"type": step, "x": x, "y": y, "button": "left", "clickCount": 1})
            else:
                try:
                    dy = max(-3000.0, min(3000.0, float(msg.get("dy", 0))))
                except (TypeError, ValueError):
                    return
                await self.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": dy})
        elif kind == "text":
            text = str(msg.get("text", ""))[:500]
            if text:
                await self.call("Input.insertText", {"text": text})
        elif kind == "key":
            key = msg.get("key")
            code = KEYS.get(key) if isinstance(key, str) else None
            if code is None:
                return
            base = {"key": key, "code": key, "windowsVirtualKeyCode": code, "nativeVirtualKeyCode": code}
            await self.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", **base})
            if key == "Enter":
                await self.call("Input.dispatchKeyEvent", {"type": "char", "text": "\r", **base})
            await self.call("Input.dispatchKeyEvent", {"type": "keyUp", **base})
        elif kind == "back":
            await self.call("Runtime.evaluate", {"expression": "history.back()"})

    async def close(self) -> None:
        try:
            await self.cdp.close()
        except (OSError, WebSocketException):
            pass
        try:
            async with httpx.AsyncClient(timeout=5) as http:
                await http.get(f"{self.base}/json/close/{self.target.get('id', '')}")
        except httpx.HTTPError:
            pass
