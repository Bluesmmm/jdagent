"""What an uploaded file says, with the person's details masked before anything keeps or reads it.

- Word, Markdown, text: read here, masked here.
- PDF with a text layer: the details are found in its own text, whited out on the page and replaced by a word such
  as [PHONE], and photos and QR codes are taken off, before the pages go to GLM-OCR (which reads two-column resumes
  and tables in order). The words keep the page looking like a resume: blank or black boxes at the top made the reader
  take the contact lines for a page header and drop them. What comes back gets its 【电话】 marks, and any line of the
  PDF's own (masked) text the reader still left out is put back.
- Photos (JPG, PNG) and scanned PDFs: there is no text to look in before reading, so GLM-OCR reads them first and
  the result is masked straight away.
Then a model pass looks for anything the rules missed, on the already-masked text. Only masked text is kept; the file
itself is never stored. Without a key (tests, local runs) PDFs are read locally and only the rules run.
"""
from __future__ import annotations

import ctypes
import io
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import redact
from .files import MAX_BYTES, MAX_CHARS, FileError, _docx, _plain, kind_of
from .llm import GLMClient, LLMError, for_user

MAX_PAGES = 6
SCALE = 2.0  # 144 dpi: plenty for the reader, small enough to send
PAD = 1.5  # points of white around a masked line
MIN_TOKEN = 5.0  # smallest font size for a [PHONE] word, in points
TOKENS = {"姓名": "NAME", "电话": "PHONE", "邮箱": "EMAIL", "证件号": "ID", "住址": "ADDRESS", "出生日期": "BIRTHDAY",
          "年龄": "AGE", "社交账号": "ACCOUNT", "个人主页": "LINK", "个人情况": "X"}
TOKEN_RE = re.compile(r"\[\s*(%s)\s*\]" % "|".join(sorted(TOKENS.values(), key=len, reverse=True)), re.I)
FROM_TOKEN = {v: k for k, v in TOKENS.items()}
MAX_SIDE = 3000  # photos are scaled down to this before reading
MODEL_PASS_CHARS = 8000

REDACT_PROMPT = """你在帮用户保护隐私。下面这份文件已经初步打码，【姓名】【电话】这类就是打过码的地方。
找出里面还没打码的、关于本人的个人敏感信息，把原文一字不差地摘出来：
- 姓名：本人的中文名、英文名或拼音（论文作者列表里的本人也算）
- 电话、邮箱
- 证件号：身份证、护照、NRIC 等
- 住址：写到街道、小区或门牌的地址（只写了城市的不算）
- 出生日期、年龄
- 社交账号：微信号、QQ 号等
- 个人主页：个人网站、博客、代码主页的链接
- 个人情况：性别、民族、政治面貌、婚育、籍贯、健康、宗教、身高、体重
公司、学校、职位、项目、技能、证书、奖项、城市，以及其他人的名字，都不算。
只输出 JSON：{"items": [{"type": "姓名", "text": "原文"}]}；没有就输出 {"items": []}。"""
MODEL_KINDS = {"姓名", "电话", "邮箱", "证件号", "住址", "出生日期", "年龄", "社交账号", "个人主页", "个人情况"}


@dataclass
class Result:
    kind: str
    text: str
    masked: dict[str, int] = field(default_factory=dict)
    ocr: bool = False


# ---------- PDF: find, paint over, render ----------
def _open_pdf(data: bytes):
    import pypdfium2 as pdfium

    try:
        return pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        if "password" in str(exc).lower():
            raise FileError("这个 PDF 有密码，去掉密码再传") from exc
        raise FileError("这个 PDF 打不开，可能已经损坏") from exc


def _chars(textpage) -> str:
    """The page's text, one character per pdfium character index, so a match maps straight to its boxes."""
    import pypdfium2.raw as raw

    out = []
    for i in range(textpage.count_chars()):
        code = raw.FPDFText_GetUnicode(textpage.raw, i)
        out.append(chr(code) if 0 < code < 0x110000 and not 0xD800 <= code < 0xE000 else " ")
    return "".join(out)


def _line_rects(textpage, text: str, start: int, end: int) -> list[tuple[tuple[float, float, float, float], int]]:
    """The boxes a span of text covers, one per line it sits on, each with the index of its first character."""
    rects: list[list] = []
    for i in range(start, end):
        if text[i].isspace():
            continue
        left, bottom, right, top = textpage.get_charbox(i)
        if right <= left or top <= bottom:
            continue
        for r in rects:
            box = r[0]
            if not (top < box[1] or bottom > box[3]) and left <= box[2] + 14:
                r[0] = [min(box[0], left), min(box[1], bottom), max(box[2], right), max(box[3], top)]
                break
        else:
            rects.append([[left, bottom, right, top], i])
    return [(tuple(box), first) for box, first in rects]


def _white_out(page, rect) -> None:
    import pypdfium2.raw as raw

    left, bottom, right, top = rect
    obj = raw.FPDFPageObj_CreateNewRect(left - PAD, bottom - PAD, (right - left) + 2 * PAD, (top - bottom) + 2 * PAD)
    raw.FPDFPageObj_SetFillColor(obj, 255, 255, 255, 255)
    raw.FPDFPath_SetDrawMode(obj, raw.FPDF_FILLMODE_WINDING, 0)
    raw.FPDFPage_InsertObject(page.raw, obj)


def _room_after(textpage, text: str, end: int, rect, page_width: float) -> float:
    """How far right a word written over `rect` may run: up to the next character on its line, or near the edge."""
    left, bottom, right, top = rect
    for j in range(end, min(end + 200, len(text))):
        if text[j] in "\r\n":
            break
        if text[j].isspace():
            continue
        l, b, r, t = textpage.get_charbox(j)
        if r > l and not (t < bottom or b > top) and l >= right - 0.5:
            return l - 1.0
    return page_width - 18.0


def _write_token(doc, page, font, word: str, x: float, y: float, size: float, max_right: float) -> None:
    """[WORD] in grey Helvetica with its baseline at (x, y), shrunk to end before `max_right`."""
    import pypdfium2.raw as raw

    data = f"[{word}]\x00".encode("utf-16-le")
    wide = (raw.FPDF_WCHAR * (len(data) // 2)).from_buffer_copy(data)
    room = max(max_right - x, 1.0)
    for _ in range(3):
        obj = raw.FPDFPageObj_CreateTextObj(doc.raw, font, ctypes.c_float(size))
        raw.FPDFText_SetText(obj, wide)
        l, b, r, t = (ctypes.c_float() for _ in range(4))
        raw.FPDFPageObj_GetBounds(obj, ctypes.byref(l), ctypes.byref(b), ctypes.byref(r), ctypes.byref(t))
        width = r.value - l.value
        if width <= room or size <= MIN_TOKEN:
            break
        raw.FPDFPageObj_Destroy(obj)
        size = max(size * room / width * 0.97, MIN_TOKEN)
    raw.FPDFPageObj_SetFillColor(obj, 70, 70, 70, 255)
    raw.FPDFPageObj_Transform(obj, 1, 0, 0, 1, x, y)
    raw.FPDFPage_InsertObject(page.raw, obj)


def _mark(doc, page, font, textpage, text: str, found: redact.Found) -> None:
    """White out a found span and write its [WORD] where it started, at the size and baseline of its text."""
    import pypdfium2.raw as raw

    rects = _line_rects(textpage, text, found.start, found.end)
    for rect, _ in rects:
        _white_out(page, rect)
    if not rects:
        return
    (rect, first) = rects[0]
    left, bottom, right, top = rect
    size = float(raw.FPDFText_GetFontSize(textpage.raw, first))
    size = min(max(size, MIN_TOKEN), max((top - bottom) * 2.5, MIN_TOKEN))
    ox, oy = ctypes.c_double(), ctypes.c_double()
    if not raw.FPDFText_GetCharOrigin(textpage.raw, first, ctypes.byref(ox), ctypes.byref(oy)):
        ox.value, oy.value = left, bottom
    width = page.get_size()[0]
    max_right = right + PAD if len(rects) > 1 else _room_after(textpage, text, found.end, rect, width)
    _write_token(doc, page, font, TOKENS.get(found.kind, "X"), left, oy.value, size, max_right)


def _take_off_pictures(page) -> int:
    """Photos, QR codes and logos go; a picture that fills most of the page is the page itself (a scan) and stays."""
    import pypdfium2.raw as raw

    width, height = page.get_size()
    area = max(width * height, 1)
    taken = 0
    for obj in list(page.get_objects(filter=(raw.FPDF_PAGEOBJ_IMAGE,), max_depth=15)):
        try:
            left, bottom, right, top = obj.get_bounds()
        except Exception:  # noqa: BLE001 - odd objects: leave them
            continue
        if (right - left) * (top - bottom) / area >= 0.6:
            continue
        try:
            page.remove_obj(obj)
        except Exception:  # noqa: BLE001 - inside a form: cover it instead
            _white_out(page, (left, bottom, right, top))
        taken += 1
    return taken


def _render(page) -> bytes:
    image = page.render(scale=SCALE).to_pil().convert("RGB")
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=85, optimize=True)
    return buf.getvalue()


def _premask_pdf(data: bytes) -> tuple[list[bytes], str, dict[str, int], list[tuple[str, str]], list[str]]:
    """(masked page images, the PDF's own text masked, counts, masked values, names) — before anyone reads it."""
    import pypdfium2.raw as raw

    doc = _open_pdf(data)
    font = raw.FPDFText_LoadStandardFont(doc.raw, b"Helvetica")
    try:
        pages = [doc[i] for i in range(min(len(doc), MAX_PAGES))]
        textpages = [p.get_textpage() for p in pages]
        texts = [_chars(tp) for tp in textpages]
        whole = "\n".join(texts)
        names = redact.detect_names(whole)
        values: list[tuple[str, str]] = []
        counts: dict[str, int] = {}
        masked_texts = []
        for page, tp, text in zip(pages, textpages, texts):
            found = redact.find(text, names=names)
            for f in found:
                _mark(doc, page, font, tp, text, f)
                counts[f.kind] = counts.get(f.kind, 0) + 1
                values.append((f.kind, text[f.start:f.end]))
            pictures = _take_off_pictures(page)
            if pictures:
                counts["照片"] = counts.get("照片", 0) + pictures
            masked_texts.append(redact.apply(text, found))
        images = [_render(p) for p in pages]
        return images, "\n\n".join(masked_texts), counts, list(dict.fromkeys(values)), names
    finally:
        if font:
            raw.FPDFFont_Close(font)
        doc.close()


# ---------- photos ----------
def _photo(data: bytes) -> tuple[bytes, str]:
    from PIL import Image, UnidentifiedImageError

    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise FileError("这张图片打不开，换一张试试") from exc
    if max(image.size) > MAX_SIDE:
        image.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    image.convert("RGB").save(buf, "JPEG", quality=88, optimize=True)
    return buf.getvalue(), "image/jpeg"


# ---------- reading and the model pass ----------
def _clean_md(md: str) -> str:
    md = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", md)  # picture placeholders
    md = re.sub(r"<img[^>]*>", "", md, flags=re.I)
    md = re.sub(r"</t[dh]>\s*<t[dh][^>]*>", " | ", md, flags=re.I)
    md = re.sub(r"<tr[^>]*>", "\n", md, flags=re.I)
    md = re.sub(r"<br\s*/?>", "\n", md, flags=re.I)
    md = re.sub(r"<[^>]+>", "", md)
    return md


def _untoken(text: str) -> str:
    return TOKEN_RE.sub(lambda m: redact.placeholder(FROM_TOKEN[m.group(1).upper()]), text)


def _key(line: str) -> str:
    line = unicodedata.normalize("NFKC", redact.PLACEHOLDER_RE.sub(" ", line))
    return re.sub(r"[\W_]+", "", line).lower()


def _mostly_in(key: str, hay: str, n: int = 6) -> bool:
    chunks = [key[i:i + n] for i in range(0, len(key) - n + 1, n)] or [key]
    return sum(c in hay for c in chunks) >= 0.7 * len(chunks)


def _segments(line: str) -> list[str]:
    """A line's text between its 【…】 marks: a reader may put each of 手机：【电话】 ｜ 邮箱：【邮箱】 on its own line."""
    return [k for k in (_key(part) for part in redact.PLACEHOLDER_RE.split(line)) if len(k) >= 2]


def _line_kept(line: str, hay: str) -> bool:
    parts = _segments(line)
    found = sum(len(k) for k in parts if k in hay or (len(k) >= 6 and _mostly_in(k, hay)))
    return found >= 0.7 * sum(len(k) for k in parts)


def _restore_dropped(read: str, own: str) -> str:
    """Lines of the PDF's own (masked) text the reader left out, such as a header or footer, put back: those above
    the first line it kept go first, the rest at the end. If most lines look missing, the PDF's own text is what's
    off (odd fonts give garbled text), and the reading stands as it is."""
    hay = _key(read)
    lines = [line.strip() for line in own.splitlines() if sum(len(k) for k in _segments(line)) >= 6]
    head, tail, kept = [], [], False
    for line in lines:
        if _line_kept(line, hay):
            kept = True
        else:
            (tail if kept else head).append(line)
    if not head and not tail or len(head) + len(tail) > 0.4 * len(lines):
        return read
    return "\n\n".join(part for part in ("\n".join(head), read, "\n".join(tail)) if part)


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t　]+\n", "\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _read_pages(llm: GLMClient, images: list[tuple[bytes, str]], user_tag: str) -> str:
    def one(item):
        image, mime = item
        return _untoken(_clean_md(llm.ocr_image(purpose="ocr", image=image, mime=mime, user_tag=user_tag)))

    with ThreadPoolExecutor(max_workers=3) as pool:
        return "\n\n".join(pool.map(one, images))


def _model_pass(llm: GLMClient, model: str, text: str) -> tuple[list[str], list[tuple[str, str]]]:
    """(names, other (kind, value) pairs) the rules missed, checked against the text so nothing is made up."""
    try:
        data = llm.chat_json(purpose="redact", model=model, reasoning_effort="low", max_tokens=1200,
                             messages=[{"role": "system", "content": REDACT_PROMPT},
                                       {"role": "user", "content": text[:MODEL_PASS_CHARS]}])
    except LLMError:
        return [], []  # the rules' masking stands
    names, known = [], []
    for item in (data.get("items") if isinstance(data, dict) else None) or []:
        if not isinstance(item, dict):
            continue
        kind, value = str(item.get("type") or "").strip(), str(item.get("text") or "").strip()
        if kind not in MODEL_KINDS or not 2 <= len(value) <= 80 or "【" in value or value not in text:
            continue
        (names.append(value) if kind == "姓名" else known.append((kind, value)))
    return names, known


def _finish(llm: GLMClient | None, model: str, text: str, counts: dict[str, int],
            names: list[str] | None = None, known: list[tuple[str, str]] | None = None) -> tuple[str, dict[str, int]]:
    text, more, _ = redact.mask(text, names=names, known=known)
    counts = redact.merge_counts(counts, more)
    if llm is not None and text.strip():
        extra_names, extra = _model_pass(llm, model, text)
        if extra_names or extra:
            text, more, _ = redact.mask(text, names=extra_names, known=extra)
            counts = redact.merge_counts(counts, more)
    return text, counts


def _enough(text: str) -> bool:
    return len(re.sub(r"\s|【[^】]*】", "", text)) >= 20


def read_upload(name: str, data: bytes, *, settings, conn, user_id: int | None = None) -> Result:
    """The masked text of an upload. Raises FileError with a message to show when it can't be read."""
    if not data:
        raise FileError("文件是空的")
    if len(data) > MAX_BYTES:
        raise FileError("文件超过 10 MB 了")
    kind = kind_of(name)
    llm = for_user(GLMClient(settings, conn), user_id) if settings.glm_api_key else None
    model = settings.score_model
    user_tag = f"board-u{user_id or 0:06d}"

    if kind in ("docx", "md", "txt"):
        text = _tidy(_docx(data) if kind == "docx" else _plain(data))
        if not _enough(text):
            raise FileError("文件里几乎没有文字")
        text, counts = _finish(llm, model, text, {})
        return Result(kind, text[:MAX_CHARS], counts)

    if kind == "image":
        if llm is None:
            raise FileError("现在读不了图片，换成 PDF 或 Word 再传")
        image = _photo(data)
        try:
            text = _tidy(_read_pages(llm, [image], user_tag))
        except LLMError as exc:
            raise FileError("这张图片没读出来，稍后再试，或者换成 PDF") from exc
        if not _enough(text):
            raise FileError("这张图片里读不到文字")
        text, counts = _finish(llm, model, text, {})
        return Result(kind, text[:MAX_CHARS], counts, ocr=True)

    images, own_text, counts, values, names = _premask_pdf(data)
    has_text = _enough(own_text)
    if llm is not None:
        try:
            text = _tidy(_read_pages(llm, [(i, "image/jpeg") for i in images], user_tag))
        except LLMError:
            text = ""
        if _enough(text):
            if has_text:
                text = _restore_dropped(text, _tidy(own_text))
            text, counts = _finish(llm, model, text, counts, names=names, known=values)
            return Result(kind, text[:MAX_CHARS], counts, ocr=True)
    if not has_text:
        if llm is None:
            raise FileError("这个 PDF 里读不到文字，可能是扫描件或图片。导出成文字版的 PDF，或者把内容粘进来")
        raise FileError("这个 PDF 是扫描件，刚才没读出来，稍后再试")
    text, counts = _finish(llm, model, _tidy(own_text), counts, names=names, known=values)
    return Result(kind, text[:MAX_CHARS], counts)
