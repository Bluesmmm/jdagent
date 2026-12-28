"""On-demand Chinese translation for non-Chinese job descriptions, cached by job and content hash."""
from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
import time

from .config import Settings
from .db import now_iso
from .llm import GLMClient, LLMError, LLMFormatError, for_user

LOOK_TIMEOUT_SECONDS = 300
CHUNK_CHARS = 3500
LONG_THRESHOLD = 1500
LANG_LABELS = {"zh": "中文", "en": "英文", "ja": "日文", "ko": "韩文", "other": "外文"}

_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z\u00c0-\u024f]+(?:'[A-Za-z]+)?")
_LATIN_EXT_RE = re.compile(r"[\u00c0-\u024f]")

_EN_STOPWORDS = frozenset({
    "the", "and", "to", "of", "in", "for", "with", "on", "is", "are", "be", "will", "you", "your", "our", "we",
    "have", "has", "that", "this", "from", "as", "at", "by", "an", "or", "who", "experience", "years", "team",
    "role", "work", "build", "design", "responsibilities", "requirements", "qualifications", "about", "benefits",
    "including", "using", "strong", "ability", "skills", "preferred", "plus", "join", "looking",
})

_SYSTEM_PROMPT = (
    "你是一名专业的技术与商业招聘翻译专家，负责将非中文职位描述（JD）完整、准确、自然地翻译为简体中文。\n"
    "要求：\n"
    "1. 完整忠实翻译全部段落与列表，不得删减、不得概括、不得遗漏职责、任职要求、加分项、薪酬福利或投递说明。\n"
    "2. 保留原有结构与换行（小标题、项目符号「- 」、编号列表、段落空行），便于求职者对照阅读。\n"
    "3. 专有名词、公司名、产品名、技术栈、缩写、编程语言、框架、URL、邮箱、数字与币种按业界习惯保留原样"
    "（如 PyTorch、Kubernetes、LLM、RLHF、Staff、L5、RSU、401(k)、USD、SGD 等）；"
    "必要时可用简洁中文括号辅助说明，避免生硬直译和翻译腔。\n"
    "4. 若原文中已夹杂中文，保留该中文内容并保持整体语气一致。\n"
    '5. 仅输出 JSON 对象 {"translation": "完整中文译文"}，不要输出任何额外说明或 Markdown 代码块。'
)

_lock = threading.Lock()
_looking: dict[tuple[int, str], float] = {}
_errors: dict[tuple[int, str], str] = {}
_two_at_a_time = threading.BoundedSemaphore(2)


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def detect_lang(text: str) -> str:
    """Detect whether a JD is Chinese (`zh`) or needs translation (`en` / `ja` / `ko` / `other`)."""
    body = (text or "").strip()
    if not body:
        return "zh"
    kana = len(_KANA_RE.findall(body))
    hangul = len(_HANGUL_RE.findall(body))
    han = len(_HAN_RE.findall(body))
    words = _LATIN_WORD_RE.findall(body)
    latin_words = len(words)
    latin_ext = len(_LATIN_EXT_RE.findall(body))
    other_alpha = sum(
        1 for ch in body
        if ch.isalpha() and not ("\u3040" <= ch <= "\u30ff" or "\uac00" <= ch <= "\ud7af"
                                or "\u1100" <= ch <= "\u11ff" or "\u3130" <= ch <= "\u318f"
                                or "\u4e00" <= ch <= "\u9fff" or ch.isascii() or "\u00c0" <= ch <= "\u024f")
    )

    if kana >= 3 or (kana >= 1 and kana >= max(1, han // 12)):
        return "ja"
    if hangul >= 3 or (hangul >= 1 and hangul >= han):
        return "ko"
    if other_alpha >= 10 and other_alpha > han:
        return "other"

    en_hits = sum(1 for w in words if w.lower() in _EN_STOPWORDS)
    if han == 0:
        if latin_words == 0:
            return "other" if other_alpha >= 1 else "zh"
        if latin_ext >= 3 and en_hits < 2:
            return "other"
        return "en"

    # Chinese JDs routinely embed English tech terms (Python, PyTorch, LLM, AWS) with no English prose grammar.
    if en_hits >= 3 and latin_words >= max(15, int(han * 1.1)):
        return "en"
    if other_alpha >= 5 and other_alpha >= han:
        return "other"
    return "zh"


def _split_long_block(block: str, limit: int) -> list[str]:
    """Split a single paragraph that exceeds `limit` on newlines, sentence breaks, or whitespace."""
    parts: list[str] = []
    remaining = block.strip()
    while len(remaining) > limit:
        cut = -1
        for sep in ("\n", "。", "！", "？", ". ", "! ", "? ", "; ", "；", " "):
            pos = remaining.rfind(sep, limit // 2, limit)
            if pos >= 0:
                cut = pos + len(sep)
                break
        if cut <= 0:
            cut = limit
        piece = remaining[:cut].strip()
        if piece:
            parts.append(piece)
        remaining = remaining[cut:].strip()
    if remaining:
        parts.append(remaining)
    return parts


def _split_chunks(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """Split a JD along paragraph boundaries so long descriptions are translated completely without truncation."""
    cleaned = re.sub(r"\n{3,}", "\n\n", text.strip())
    if not cleaned:
        return []
    if len(cleaned) <= limit:
        return [cleaned]
    units: list[str] = []
    for para in cleaned.split("\n\n"):
        para = para.strip()
        if not para:
            continue
        if len(para) <= limit:
            units.append(para)
        else:
            units.extend(_split_long_block(para, limit))
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for unit in units:
        add_len = len(unit) + (2 if cur else 0)
        if cur and cur_len + add_len > limit:
            chunks.append("\n\n".join(cur))
            cur = [unit]
            cur_len = len(unit)
        else:
            cur.append(unit)
            cur_len += add_len
    if cur:
        chunks.append("\n\n".join(cur))
    return chunks


def _translate_chunk(llm: GLMClient, models: list[str], chunk: str, lang_label: str,
                     part_hint: str = "") -> tuple[str, str]:
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": f"源语言：{lang_label}\n\n请将以下职位描述完整翻译为简体中文{part_hint}：\n\n{chunk}"},
    ]
    max_tokens = 8192 if len(chunk) > LONG_THRESHOLD else 4096
    last_exc: Exception | None = None
    for model in models:
        try:
            data = llm.chat_json(
                purpose="jd-translate",
                model=model,
                messages=messages,
                reasoning_effort="low",
                max_tokens=max_tokens,
            )
            translated = data.get("translation") if isinstance(data, dict) else None
            if not isinstance(translated, str) or not translated.strip():
                raise LLMFormatError("模型未返回有效的中文译文", str(data)[:200])
            return translated.strip(), model
        except LLMError as exc:
            last_exc = exc
    raise last_exc or LLMError("模型翻译失败")


def translate_text(llm: GLMClient, settings: Settings, text: str, src_lang: str) -> tuple[str, str]:
    """Translate `text` into Simplified Chinese using the platform model. Returns (translated, model)."""
    chunks = _split_chunks(text)
    if not chunks:
        return "", settings.analysis_model
    lang_label = LANG_LABELS.get(src_lang, "外文")
    models = [settings.analysis_model]
    if settings.analysis_fallback_model and settings.analysis_fallback_model != settings.analysis_model:
        models.append(settings.analysis_fallback_model)

    total = len(chunks)
    if total == 1:
        return _translate_chunk(llm, models, chunks[0], lang_label)
    parts: list[str] = []
    used_model = models[0]
    for idx, chunk in enumerate(chunks, 1):
        hint = f"（第 {idx}/{total} 段，请仅翻译本段内容并保留原有结构）"
        out, used_model = _translate_chunk(llm, models, chunk, lang_label, part_hint=hint)
        parts.append(out)
    return "\n\n".join(parts), used_model


def _expire_stale(key: tuple[int, str]) -> None:
    with _lock:
        started = _looking.get(key)
        if started is not None and time.monotonic() - started >= LOOK_TIMEOUT_SECONDS:
            _looking.pop(key, None)
            _errors[key] = "翻译超时，请点击重试"


def _cached(conn: sqlite3.Connection, job_id: int, h: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT src_lang, text_zh, model FROM job_translations WHERE job_id = ? AND content_hash = ?",
        (job_id, h),
    ).fetchone()


def status(conn: sqlite3.Connection, job_id: int, description: str | None) -> dict:
    """Current translation state for one job's description."""
    text = (description or "").strip()
    if not text:
        return {"lang": "zh", "langLabel": "中文", "needsTranslation": False, "original": "",
                "translated": "", "looking": False, "error": "", "model": ""}
    lang = detect_lang(text)
    if lang == "zh":
        return {"lang": "zh", "langLabel": "中文", "needsTranslation": False, "original": text,
                "translated": "", "looking": False, "error": "", "model": ""}
    h = content_hash(text)
    key = (job_id, h)
    row = _cached(conn, job_id, h)
    if row is not None:
        with _lock:
            _errors.pop(key, None)
        src = row["src_lang"] or lang
        return {"lang": src, "langLabel": LANG_LABELS.get(src, "外文"), "needsTranslation": True,
                "original": text, "translated": row["text_zh"], "looking": False, "error": "", "model": row["model"] or ""}
    _expire_stale(key)
    with _lock:
        looking = key in _looking
        error = _errors.get(key, "")
    return {"lang": lang, "langLabel": LANG_LABELS.get(lang, "外文"), "needsTranslation": True,
            "original": text, "translated": "", "looking": looking, "error": error, "model": ""}


def start(settings: Settings, job_id: int, description: str | None, user_id: int | None = None,
          retry: bool = False) -> bool:
    """Start translating a non-Chinese JD in the background. Returns True if running or newly started."""
    text = (description or "").strip()
    if not text:
        return False
    lang = detect_lang(text)
    if lang == "zh":
        return False
    h = content_hash(text)
    key = (job_id, h)
    if not settings.glm_api_key:
        with _lock:
            _errors[key] = "平台模型未配置，暂无法翻译"
        return False
    _expire_stale(key)
    with _lock:
        if retry:
            _errors.pop(key, None)
        if key in _looking:
            return True
        if key in _errors:
            return False
        _looking[key] = time.monotonic()

    def work() -> None:
        from . import db

        try:
            with _two_at_a_time:
                conn = db.connect(settings.db_path)
                try:
                    if _cached(conn, job_id, h) is not None:
                        return
                    client = for_user(GLMClient(settings, conn), user_id)
                    translated, model = translate_text(client, settings, text, lang)
                    conn.execute(
                        """INSERT OR REPLACE INTO job_translations (job_id, content_hash, src_lang, text_zh, model, translated_at)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (job_id, h, lang, translated, model, now_iso()),
                    )
                    conn.commit()
                    with _lock:
                        _errors.pop(key, None)
                finally:
                    conn.close()
        except Exception:  # noqa: BLE001 - keep the API up and show a retry button on the drawer
            with _lock:
                _errors[key] = "模型翻译失败，请点击重试"
        finally:
            with _lock:
                _looking.pop(key, None)

    threading.Thread(target=work, name=f"jd-translate-{job_id}", daemon=True).start()
    return True
