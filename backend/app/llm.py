"""GLM chat calls with JSON output, retries, and a cost ledger (llm_calls)."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time

import httpx

from .config import Settings
from .db import now_iso

# 元 / 百万 tokens: (input, output, cache hit). From docs.bigmodel.cn pricing, 2026-12-17.
PRICES = {
    "glm-5.4": (8.0, 28.0, 2.0),
    "glm-5.3": (8.0, 28.0, 2.0),
    "glm-5.3-flash": (0.8, 2.8, 0.23),
    "glm-5.3-flashx": (2.0, 7.0, 0.57),
    "glm-ocr": (0.2, 0.2, 0.2),  # docs.bigmodel.cn/cn/guide/models/vlm/glm-ocr, 2026-12-18
}
OCR_MODEL = "glm-ocr"


class LLMError(Exception):
    pass


class LLMFormatError(LLMError):
    """The call succeeded but the reply wasn't the JSON we asked for."""

    def __init__(self, message: str, content: str):
        super().__init__(message)
        self.content = content


def cost_cny(model: str, prompt: int, cached: int, completion: int) -> float | None:
    price = PRICES.get(model)
    if not price:
        return None
    p_in, p_out, p_cache = price
    return round(((prompt - cached) * p_in + cached * p_cache + completion * p_out) / 1e6, 6)


def _strip_fences(text: str) -> str:
    m = re.search(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.S)
    return m.group(1) if m else text.strip()


def for_user(client, user_id: int | None):
    """The same client, with its calls counted as `user_id`'s on the 平台 page."""
    client.user_id = user_id
    return client


class GLMClient:
    """Thread-safe: chat_json may be called from worker threads. Usage rows are written through a
    per-thread SQLite connection to the same database file (the creating thread reuses `conn`).

    `user_id` is whose work the calls are for (the 平台 page sums each account's cost); None is the board's own,
    such as collection and X. Code that works for several accounts in turn sets it before each."""

    def __init__(self, settings: Settings, conn: sqlite3.Connection, http: httpx.Client | None = None,
                 user_id: int | None = None):
        if not settings.glm_api_key:
            raise LLMError("没有配置 GLM key：设置 GLM_API_KEY，或用 GLM_API_KEY_FILE 指向 key 文件")
        self.conn = conn
        self.db_path = settings.db_path
        self._owner = threading.get_ident()
        self._local = threading.local()
        self.base_url = settings.glm_base_url
        self.timeout = settings.llm_timeout
        self.http = http or httpx.Client()
        self.user_id = user_id
        self._headers = {"Authorization": f"Bearer {settings.glm_api_key}", "Content-Type": "application/json"}

    def _log_conn(self) -> sqlite3.Connection:
        if threading.get_ident() == self._owner:
            return self.conn
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.db_path, timeout=30)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    def close(self) -> None:
        local_conn = getattr(self._local, "conn", None)
        if local_conn is not None and local_conn is not self.conn:
            try:
                local_conn.close()
            finally:
                self._local.conn = None
        if self.http is not None:
            self.http.close()

    def __enter__(self) -> "GLMClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def chat_json(self, *, purpose: str, model: str, messages: list[dict], reasoning_effort: str = "low",
                  max_tokens: int = 4096, attempts: int = 3, timeout: float | None = None) -> dict:
        body = {
            "model": model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "reasoning_effort": reasoning_effort,
            "max_tokens": max_tokens,
        }
        req_timeout = self.timeout if timeout is None else timeout
        last_error = "unknown"
        for attempt in range(attempts):
            started = time.monotonic()
            try:
                resp = self.http.post(f"{self.base_url}/chat/completions", json=body, headers=self._headers, timeout=req_timeout)
            except httpx.HTTPError as exc:
                last_error = f"network error: {exc}"
                self._log(purpose, model, started, error=last_error)
                self._backoff(attempt)
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}: {resp.text[:300]}"
                self._log(purpose, model, started, error=last_error)
                self._backoff(attempt)
                continue
            try:
                data = resp.json()
            except ValueError:
                last_error = f"HTTP {resp.status_code}: not JSON"
                self._log(purpose, model, started, error=last_error)
                raise LLMError(last_error)
            if resp.status_code != 200 or data.get("error"):
                last_error = f"HTTP {resp.status_code}: {data.get('error')}"
                self._log(purpose, model, started, error=last_error)
                raise LLMError(last_error)
            self._log(purpose, model, started, usage=data.get("usage") or {})
            choice = (data.get("choices") or [{}])[0]
            content = (choice.get("message") or {}).get("content") or ""
            if choice.get("finish_reason") == "length":
                raise LLMFormatError("输出被截断（max_tokens 不够）", content)
            try:
                parsed = json.loads(_strip_fences(content))
            except json.JSONDecodeError as exc:
                raise LLMFormatError(f"不是合法的 JSON：{exc}", content) from exc
            if not isinstance(parsed, dict):
                raise LLMFormatError("输出不是 JSON 对象", content)
            return parsed
        raise LLMError(f"重试 {attempts} 次仍失败：{last_error}")

    def ocr_image(self, *, purpose: str, image: bytes, mime: str, user_tag: str | None = None, attempts: int = 3) -> str:
        """GLM-OCR (layout_parsing) on one page image: its text as Markdown, image placeholders left in."""
        import base64

        body = {"model": OCR_MODEL, "file": f"data:{mime};base64," + base64.b64encode(image).decode("ascii")}
        if user_tag:
            body["user_id"] = user_tag
        last_error = "unknown"
        for attempt in range(attempts):
            started = time.monotonic()
            try:
                resp = self.http.post(f"{self.base_url}/layout_parsing", json=body, headers=self._headers,
                                      timeout=max(self.timeout, 120))
            except httpx.HTTPError as exc:
                last_error = f"network error: {exc}"
                self._log(purpose, OCR_MODEL, started, error=last_error)
                self._backoff(attempt)
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}: {resp.text[:300]}"
                self._log(purpose, OCR_MODEL, started, error=last_error)
                self._backoff(attempt)
                continue
            try:
                data = resp.json()
            except ValueError:
                last_error = f"HTTP {resp.status_code}: not JSON"
                self._log(purpose, OCR_MODEL, started, error=last_error)
                raise LLMError(last_error)
            if resp.status_code != 200 or data.get("error"):
                last_error = f"HTTP {resp.status_code}: {data.get('error')}"
                self._log(purpose, OCR_MODEL, started, error=last_error)
                raise LLMError(last_error)
            self._log(purpose, OCR_MODEL, started, usage=data.get("usage") or {})
            return data.get("md_results") or ""
        raise LLMError(f"重试 {attempts} 次仍失败：{last_error}")

    @staticmethod
    def _backoff(attempt: int) -> None:
        time.sleep(min(2 ** attempt * 2, 20))

    def _log(self, purpose: str, model: str, started: float, usage: dict | None = None, error: str | None = None) -> None:
        usage = usage or {}
        prompt = usage.get("prompt_tokens") or 0
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        completion = usage.get("completion_tokens") or 0
        reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
        conn = self._log_conn()
        conn.execute(
            """INSERT INTO llm_calls (purpose, model, ok, error, prompt_tokens, cached_tokens, completion_tokens,
                                      reasoning_tokens, cost_cny, latency_ms, created_at, user_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (purpose, model, 0 if error else 1, error, prompt, cached, completion, reasoning,
             None if error else cost_cny(model, prompt, cached, completion),
             int((time.monotonic() - started) * 1000), now_iso(), self.user_id),
        )
        conn.commit()
