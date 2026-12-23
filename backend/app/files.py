"""What can be uploaded, and the local readers for Word (.docx), Markdown and plain text.

reader.read_upload is the entry point: it also reads PDFs and photos (GLM-OCR) and masks personal details. Only
masked text is kept (in user_files); the file itself is not stored.
"""
from __future__ import annotations

import io
import zipfile
from xml.etree import ElementTree

MAX_BYTES = 10 * 1024 * 1024
MAX_CHARS = 60000
KINDS = {".pdf": "pdf", ".docx": "docx", ".md": "md", ".markdown": "md", ".txt": "txt",
         ".png": "image", ".jpg": "image", ".jpeg": "image"}
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class FileError(ValueError):
    pass


def kind_of(name: str) -> str:
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    if ext == ".doc":
        raise FileError("暂不支持 .doc 格式，请另存为 .docx 或 PDF 后上传")
    if ext not in KINDS:
        raise FileError("仅支持 PDF、Word（.docx）、Markdown、TXT 及图片（JPG、PNG）格式")
    return KINDS[ext]


def _plain(data: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _docx(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = z.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError) as exc:
        raise FileError("该 Word 文件无法打开，可能已损坏") from exc
    root = ElementTree.fromstring(xml)
    lines = []
    for para in root.iter(f"{W}p"):
        parts = []
        for node in para.iter():
            if node.tag == f"{W}t" and node.text:
                parts.append(node.text)
            elif node.tag == f"{W}tab":
                parts.append("\t")
            elif node.tag in (f"{W}br", f"{W}cr"):
                parts.append("\n")
        lines.append("".join(parts))
    return "\n".join(lines)
