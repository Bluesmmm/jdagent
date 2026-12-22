"""Text clean-up, city matching, and the keys used to de-duplicate jobs."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser

from .places import COUNTRIES, Place, mentions, place

_BLOCK_TAGS = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):  # noqa: ARG002 - HTMLParser signature
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag):
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(html: str | None) -> str:
    """Plain text with paragraph breaks. Greenhouse returns HTML that is itself HTML-escaped."""
    if not html:
        return ""
    if "&lt;" in html and "<" not in html:
        html = unescape(html)
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\r\f\v ]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# Where the board reads jobs is wherever its people want to work: no fixed list. A collection sets the places
# (db.everyone_regions: everyone's own regions) for its collectors; outside one, nothing is wanted.
_wanted: ContextVar[frozenset] = ContextVar("wanted_places", default=frozenset())  # per thread: collections may overlap


@contextmanager
def regions_wanted(labels):
    """Within the block, collectors read postings in these places (labels from places.py: cities or whole countries)."""
    token = _wanted.set(frozenset(labels or ()))
    try:
        yield
    finally:
        _wanted.reset(token)


def wanted_regions() -> set[str]:
    return set(_wanted.get())


def wanted_places() -> list[Place]:
    """The wanted places, countries first, in a steady order (job sites are asked about them one by one)."""
    found = [p for p in (place(label) for label in _wanted.get()) if p]
    return sorted(found, key=lambda p: (not p.is_country, p.country, p.label))


def wanted_countries() -> list[Place]:
    """The countries that hold a wanted place, for job sites that filter by country (a wanted 上海 counts 中国)."""
    out: dict[str, Place] = {}
    for p in wanted_places():
        if p.country in COUNTRIES:
            out.setdefault(p.country, COUNTRIES[p.country])
    return list(out.values())


def normalize_city(location: str | None) -> str | None:
    """The wanted place a location falls in (its city when that is wanted, else its country), or None. Collectors use
    it to skip postings nobody on the board would see. Where a job is, whoever wants it, is places.locate()."""
    wanted = _wanted.get()
    for p in mentions(location):  # several places named: the first that someone wants
        if p.label in wanted:
            return p.label
        if p.country in wanted:
            return p.country
    return None


def _norm(value: str | None) -> str:
    value = unicodedata.normalize("NFKC", value or "").lower()
    value = re.sub(r"[\s\-–—_/|,，·()（）\[\]【】:：]+", " ", value)
    return value.strip()


def dedupe_key(company: str, title: str, city: str | None, location_raw: str | None) -> str:
    """Same company, same title, same city counts as the same job across sources."""
    return "|".join([_norm(company), _norm(title), city or _norm(location_raw)])


def content_hash(*parts: str | None) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update((part or "").encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()[:16]


def parse_time(value: str | None) -> datetime | None:
    """ISO 8601 date or datetime as the sites give it ("2026-12-08", "2025-06-17T04:52:03.182Z", with or without offset),
    as an aware UTC-based datetime. None when missing or unreadable."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def ago(iso: str | None, now: datetime | None = None) -> tuple[str, float]:
    dt = parse_time(iso)
    if not dt:
        return "时间未知", 99999.0
    now = now or datetime.now(timezone.utc)
    hours = max(0.0, (now - dt).total_seconds() / 3600)
    if hours < 1:
        label = "刚刚"
    elif hours < 24:
        label = f"{int(hours)} 小时前"
    elif hours < 24 * 30:
        label = f"{int(hours // 24)} 天前"
    else:
        label = f"{int(hours // (24 * 30))} 个月前"
    return label, round(hours, 1)
