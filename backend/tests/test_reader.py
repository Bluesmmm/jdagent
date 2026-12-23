"""Reading uploads: personal details are masked before a model reads a page, and again on what comes back."""
import dataclasses
import io
import sqlite3
import zipfile

import pytest
from PIL import Image

from app import reader
from app.config import load_settings
from app.files import MAX_BYTES, FileError
from app.llm import LLMError


def pdf_bytes(lines=(), photo=False, scan=False):
    """A one-page PDF: Helvetica lines from the top, a small picture at the top right, or a full-page picture (a scan)."""
    esc = lambda s: s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content = ("BT /F1 14 Tf 72 740 Td 20 TL " + " ".join(f"({esc(l)}) Tj T*" for l in lines) + " ET") if lines else ""
    if photo:
        content += " q 90 0 0 110 470 650 cm /Im1 Do Q"
    if scan:
        content += " q 612 0 0 792 0 0 cm /Im1 Do Q"
    content_b = content.encode("latin-1")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> /XObject << /Im1 6 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(content_b) + content_b + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceGray /BitsPerComponent 8 /Length 4 >>"
            b"\nstream\n\x40\x40\x40\x40\nendstream"]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out


def docx_bytes(paragraphs):
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = ('<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
           f'wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (400, 300), "white").save(buf, "PNG")
    return buf.getvalue()


LINES = ["Jane Doe", "Phone: +65 9123 4567", "Built ranking systems at Acme for five years."]


class FakeGLM:
    """Stands in for GLM-OCR and the model pass; keeps the page images it was shown."""

    pages: list = []
    ocr_text = ""
    items: list = []
    ocr_error = False

    def __init__(self, settings, conn):
        pass

    def ocr_image(self, *, purpose, image, mime, user_tag=None):
        FakeGLM.pages.append((Image.open(io.BytesIO(image)).convert("L"), mime, user_tag))
        if FakeGLM.ocr_error:
            raise LLMError("busy", "")
        return FakeGLM.ocr_text

    def chat_json(self, **kwargs):
        return {"items": FakeGLM.items}


@pytest.fixture
def read(monkeypatch):
    FakeGLM.pages, FakeGLM.ocr_text, FakeGLM.items, FakeGLM.ocr_error = [], "", [], False
    monkeypatch.setattr(reader, "GLMClient", FakeGLM)
    conn = sqlite3.connect(":memory:")

    def run(name, data, key=True):
        settings = dataclasses.replace(load_settings(), glm_api_key="test-key" if key else None)
        return reader.read_upload(name, data, settings=settings, conn=conn, user_id=7)

    return run


def char_box(data, needle):
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(data)
    try:
        tp = doc[0].get_textpage()
        text = reader._chars(tp)
        return tp.get_charbox(text.index(needle))
    finally:
        doc.close()


def test_a_pdf_is_read_locally_and_masked_when_there_is_no_key(read):
    result = read("cv.pdf", pdf_bytes(LINES, photo=True), key=False)
    assert result.kind == "pdf" and not result.ocr and FakeGLM.pages == []
    assert result.text.splitlines()[:2] == ["【姓名】", "Phone: 【电话】"]
    assert "Built ranking systems at Acme" in result.text
    assert result.masked == {"姓名": 1, "电话": 1, "照片": 1}


def render(data):
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(data)
    try:
        return doc[0].render(scale=reader.SCALE).to_pil().convert("L")
    finally:
        doc.close()


def region(image, box):
    """Pixel values inside a PDF-space box (left, bottom, right, top) of a page rendered at reader.SCALE."""
    left, bottom, right, top = box
    k = reader.SCALE
    crop = image.crop((int(left * k), int(image.height - top * k), int(right * k) + 1, int(image.height - bottom * k) + 1))
    return list(crop.tobytes())  # one byte per pixel for a grey image


def test_pdf_pages_are_whited_out_and_marked_before_the_reader_sees_them(read):
    data = pdf_bytes(LINES, photo=True)
    FakeGLM.ocr_text = ("<div>[NAME]</div>\n\nPhone: [ PHONE ]\n\nBuilt ranking systems at Acme for five years.\n\n"
                        "Contact jane@acme.io · WeChat jd_acme88\n\n![](page=0,bbox=[1, 2, 3, 4])")
    FakeGLM.items = [{"type": "社交账号", "text": "jd_acme88"}, {"type": "姓名", "text": "Not In The Text"}]
    result = read("cv.pdf", data)
    assert result.ocr
    [(page, mime, tag)] = FakeGLM.pages
    assert mime == "image/jpeg" and tag == "board-u000007"
    before = render(data)
    for needle in ("+65 9123 4567", "Jane Doe"):  # black text before; only the grey [WORD] after
        first, last = char_box(data, needle[0]), char_box(data, needle[-1])
        box = (first[0], min(first[1], last[1]), last[2], max(first[3], last[3]))
        assert sum(v < 40 for v in region(before, box)) > 50, needle
        assert sum(v < 40 for v in region(page, box)) == 0, needle
        assert sum(45 <= v <= 150 for v in region(page, box)) > 20, needle
    assert sum(v < 40 for v in region(page, char_box(data, "B"))) > 0  # the rest of the resume is untouched
    assert min(region(page, (472, 652, 558, 758))) > 245  # the photo is gone
    # The [WORD]s become marks, what came back is masked again, and the model pass caught what the rules missed
    # (and nothing it made up).
    assert result.text.startswith("【姓名】\n\nPhone: 【电话】\n\nBuilt ranking systems")
    assert "Contact 【邮箱】 · WeChat 【社交账号】" in result.text and "bbox" not in result.text
    assert result.masked == {"姓名": 1, "电话": 1, "邮箱": 1, "社交账号": 1, "照片": 1}


LONG = ["Jane Doe", "Machine Learning Engineer | +65 9123 4567",
        "Built ranking systems at Acme for five years.", "Led the move to learned retrieval in 2023.",
        "Owned the feature store and the offline evaluation.", "Mentored four engineers and ran the hiring loop.",
        "Shipped a fraud model that cut chargebacks by half.", "National University of Singapore, Computer Science.",
        "References available on request."]


def test_lines_the_reader_drops_are_put_back_from_the_pdf_text(read):
    body = LONG[2:8]
    FakeGLM.ocr_text = "\n\n".join(line.replace(" in 2023", " in  2023") for line in body)
    result = read("cv.pdf", pdf_bytes(LONG))
    lines = result.text.split("\n\n")
    assert lines[0] == "Machine Learning Engineer | 【电话】"  # a header the reader took for page furniture
    assert lines[-1] == "References available on request."
    assert result.text.count("Built ranking systems") == 1 and "+65" not in result.text
    # When most of the PDF's own text seems missing, it is the text layer that's off, and the reading stands.
    FakeGLM.ocr_text = "Some other words entirely, read off a page that has a broken text layer."
    assert read("cv.pdf", pdf_bytes(LONG)).text == FakeGLM.ocr_text


def test_when_the_reader_fails_a_pdf_falls_back_to_its_own_masked_text(read):
    FakeGLM.ocr_error = True
    result = read("cv.pdf", pdf_bytes(LINES))
    assert not result.ocr and result.text.startswith("【姓名】\nPhone: 【电话】")
    with pytest.raises(FileError, match="扫描件"):
        read("scan.pdf", pdf_bytes(scan=True))


def test_scans_and_photos_are_read_first_then_masked(read):
    with pytest.raises(FileError, match="扫描件"):
        read("scan.pdf", pdf_bytes(scan=True), key=False)
    with pytest.raises(FileError, match="暂不支持图片解析"):
        read("cv.png", png_bytes(), key=False)
    FakeGLM.ocr_text = "# 李雷\n\n电话：13912345678\n\n2019 年至今在美团做推荐算法，负责召回和排序。"
    for name, data in (("scan.pdf", pdf_bytes(scan=True)), ("cv.png", png_bytes())):
        result = read(name, data)
        assert result.ocr and result.text.startswith("# 【姓名】\n\n电话：【电话】")
        assert "美团做推荐算法" in result.text and result.masked == {"姓名": 1, "电话": 1}
    assert FakeGLM.pages[0][0].getpixel((10, 10)) < 100  # a scan is the page itself, so it stays


def test_word_markdown_and_text_are_masked_too(read):
    result = read("简历.docx", docx_bytes(["王小明", "邮箱：xm@example.com", "五年强化学习经验，做过 RLHF 和模型评测。"]))
    assert result.kind == "docx" and result.text == "【姓名】\n邮箱：【邮箱】\n五年强化学习经验，做过 RLHF 和模型评测。"
    md = read("a.md", "# 标题\n\n做过很多大模型后训练的项目，熟悉 PyTorch。".encode("gb18030"), key=False)
    assert md.kind == "md" and md.text.startswith("# 标题") and md.masked == {}
    assert read("a.txt", "做过很多大模型后训练的项目，熟悉 PyTorch 和 JAX。".encode(), key=False).kind == "txt"


def test_what_cannot_be_read_says_why(read):
    for name, data, message in (("a.doc", b"x", "暂不支持 .doc"), ("a.exe", b"MZ", "仅支持"), ("a.txt", b"", "内容为空"),
                                ("big.pdf", b"x" * (MAX_BYTES + 1), "10 MB"), ("bad.docx", b"not a zip", "无法打开"),
                                ("bad.pdf", b"%PDF-1.4 broken", "无法打开"), ("short.md", "就几个字".encode(), "未检测到有效文字"),
                                ("bad.png", b"not a picture", "无法打开")):
        with pytest.raises(FileError, match=message):
            read(name, data)
