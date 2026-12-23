"""What a company's own site shows about it: its icon, and its news with their dates (research.py uses both).

  page = home(http, "https://www.example.com")     -> its home page
  icon(http, page)                                  -> a Picture, as large as the site offers it
  updates(http, page, "https://…/news")             -> [{title, url, date, about}], newest first

Where the site has only a tiny icon, or none, favicon() (Google's copy) and github_icon() (its GitHub avatar) stand in.
"""
from __future__ import annotations

import io
import ipaddress
import json
import re
import socket
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx

from .collectors.sniff import UA

MAX_PAGE = 3_000_000
MAX_ICON = 1_500_000
ICON_SIZE = 128  # pixels; it is shown at 40, on screens with up to three pixels a point
SHARP = 96  # an icon this large needs no further look
REACTS_OWN = {5347, 9664}  # logo192.png and logo512.png of the React template, left in by some sites
MAX_AGE = timedelta(days=365)  # older news says little about a company


@dataclass
class Page:
    html: str
    url: str


@dataclass
class Picture:
    size: int  # how large the original was, in pixels; a drawing (SVG) is sharp at any size
    data: bytes
    kind: str = "image/png"


_FAKE_DNS = ipaddress.ip_network("198.18.0.0/15")  # what a proxy on a developer's machine answers for every name
_CARRIER = ipaddress.ip_network("100.64.0.0/10")  # cloud providers keep their machines' own services in here


@lru_cache(maxsize=1024)
def _inside(host: str) -> bool:
    """Whether a name leads into the server's own network. The addresses read here come from models and web pages."""
    if "." not in host and ":" not in host:
        return True
    try:
        found = {ipaddress.ip_address(a[4][0]) for a in socket.getaddrinfo(host, None)}
    except (OSError, ValueError, UnicodeError):
        return False  # no such name here: the request fails by itself
    return any(ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or
               ip.version == 4 and ip in _CARRIER or ip.is_private and not (ip.version == 4 and ip in _FAKE_DNS) for ip in found)


def readable(url: str | None) -> bool:
    try:
        parts = urlparse(url or "")
        return parts.scheme in ("http", "https") and bool(parts.hostname) and not _inside(parts.hostname)
    except ValueError:
        return False


def fetch(http: httpx.Client, url: str | None, accept: str = "text/html,*/*", ua: str | None = UA,
          refused: bool = False) -> httpx.Response | None:
    """A page, or None when it isn't there or isn't for programs (`refused`: its refusal instead). `ua` None: as the
    board's own collector."""
    headers = {"Accept": accept, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8", **({"User-Agent": ua} if ua else {})}
    for _ in range(6):
        if not readable(url):
            return None
        try:
            resp = http.get(url, headers=headers, follow_redirects=False, timeout=12)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return None
        if not resp.is_redirect:
            return resp if resp.status_code < 400 or refused else None
        url = urljoin(str(resp.url), resp.headers.get("location") or "")
    return None


def home(http: httpx.Client, url: str | None, ua: str | None = UA) -> Page | None:
    resp = fetch(http, url, ua=ua)
    return Page(resp.text[:MAX_PAGE], str(resp.url)) if resp else None


def turns_away(http: httpx.Client, url: str) -> bool:
    """Whether a site is there but not for programs."""
    resp = fetch(http, url, refused=True)
    return bool(resp) and resp.status_code in (401, 403, 405, 406, 429, 503)


def text_of(html: str) -> str:
    html = re.sub(r"<(script|style|noscript|svg|template)\b.*?</\1\s*>|<!--.*?-->", " ", html, flags=re.S | re.I)
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html))).strip()


def names_itself(page: Page) -> str:
    """What a page calls itself: its title, the site's name and its description."""
    said = [m.group(1) for m in re.finditer(r"<title[^>]*>([^<]*)", page.html, re.I)][:1]
    for tag in _tags("meta", page.html):
        if (tag.get("property") or tag.get("name") or "").lower() in ("og:site_name", "og:title", "application-name", "description"):
            said.append(tag.get("content") or "")
    return re.sub(r"\s+", " ", " · ".join(filter(None, said)))[:600]


_ATTR = re.compile(r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")


def _tags(name: str, html: str) -> list[dict]:
    return [{k.lower(): unescape(a or b or c) for k, a, b, c in _ATTR.findall(m.group(0))}
            for m in re.finditer(rf"<{name}\b[^>]*>", html, re.I)]


# ---------- icon ----------
def _size(sizes: str | None) -> int:
    found = [int(n) for n in re.findall(r"(\d+)[xX]\d+", sizes or "")]
    return max(found, default=0)


def _icon_links(http: httpx.Client, page: Page) -> list[str]:
    """Where a site keeps its icon, the likely largest first: the one for phones' home screens, the app's, the tab's."""
    found: list[tuple[int, str]] = []
    for tag in _tags("link", page.html):
        rel, href = (tag.get("rel") or "").lower(), tag.get("href")
        if not href or href.startswith("data:"):
            continue
        url = urljoin(page.url, href.strip())
        if "apple-touch-icon" in rel:
            found.append((_size(tag.get("sizes")) or 180, url))
        elif "icon" in rel.split() or rel == "fluid-icon":
            found.append((_size(tag.get("sizes")) or (40 if re.search(r"\.ico\b", url) else 64), url))
        elif rel == "manifest":
            resp = fetch(http, url, "application/manifest+json,*/*")
            try:
                icons = (json.loads(resp.text) if resp else {}).get("icons") or []
                found += [(_size(i.get("sizes")) or 96, urljoin(url, i["src"])) for i in icons
                          if isinstance(i, dict) and i.get("src") and "monochrome" not in (i.get("purpose") or "")]
            except (ValueError, AttributeError):
                pass
    # A very large one is heavy and no better here; the usual addresses are tried last.
    found.sort(key=lambda f: -min(f[0], 256) + (f[0] > 600))
    return list(dict.fromkeys([u for _, u in found] + [urljoin(page.url, "/apple-touch-icon.png"), urljoin(page.url, "/favicon.ico")]))


def icon(http: httpx.Client, page: Page) -> Picture | None:
    """The site's icon as a PNG (or the SVG, where that is sharper); None when it has none that can be shown."""
    best = drawing = None
    for url in _icon_links(http, page)[:8]:
        resp = fetch(http, url, "image/*,*/*;q=0.5")
        if not resp or not 60 < len(resp.content) <= MAX_ICON or len(resp.content) in REACTS_OWN and "logo" in url:
            continue
        if looks_like_svg(resp.content):
            drawn = safe_svg(resp.content)
            drawing = drawing or (Picture(SHARP, drawn, "image/svg+xml") if drawn else None)
            continue
        got = as_png(resp.content)
        if got and (best is None or got.size > best.size):
            best = got
        if best and best.size >= SHARP:
            break
    return drawing if drawing and (best is None or best.size < 64) else best


def favicon(http: httpx.Client, host: str) -> Picture | None:
    """Google's copy of a site's icon: for sites that refuse programs, and ones whose own is hard to find."""
    resp = fetch(http, f"https://www.google.com/s2/favicons?domain={host}&sz=128", "image/*", ua=None)  # 404 with a globe: it has none
    return as_png(resp.content) if resp else None


def github_icon(http: httpx.Client, org: str, is_its) -> Picture | None:
    """The avatar of a company's GitHub organisation, when `is_its(what the page calls itself, the site it links to)`."""
    page = home(http, f"https://github.com/{org}", ua=None) if re.fullmatch(r"[\w-]{1,39}", org or "") else None
    if not page:
        return None
    title = (re.search(r"<title>([^<]*?)\s*·\s*GitHub", page.html) or ["", ""])[1]
    link = next((t.get("href") for t in _tags("a", page.html) if t.get("itemprop") == "url"), None)
    if not is_its(unescape(title), link):
        return None
    resp = fetch(http, f"https://github.com/{org}.png?size=200", "image/*", ua=None)
    if not resp:
        return None
    from PIL import Image

    with Image.open(io.BytesIO(resp.content)) as avatar:  # the pattern GitHub draws for those without a picture
        if avatar.size == (420, 420) and len(avatar.convert("RGB").getcolors(16) or range(99)) <= 3:
            return None
    return as_png(resp.content)


def as_png(raw: bytes) -> Picture | None:
    """A picture as a PNG of ICON_SIZE at most; None for no picture, or an empty one."""
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.width * image.height > 16_000_000:
                return None
            if image.format == "ICO":  # holds several sizes: the largest
                image.size = max(image.info.get("sizes") or {image.size})
            image = image.convert("RGBA")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
    seen = image.getchannel("A").getbbox()
    if not seen or max(image.width, image.height) > 3 * min(image.width, image.height):  # empty, or a banner
        return None
    flat = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image).convert("RGB")
    if all(lo == hi for lo, hi in flat.getextrema()) and image.getchannel("A").getextrema()[0] == 255:  # one colour
        return None
    size = max(image.size)
    image.thumbnail((ICON_SIZE, ICON_SIZE), Image.LANCZOS)
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return Picture(size, out.getvalue())


def looks_like_svg(raw: bytes) -> bool:
    return b"<svg" in raw[:2000].lower() and not raw.startswith((b"\x89PNG", b"\xff\xd8", b"GIF8", b"RIFF"))


def safe_svg(raw: bytes) -> bytes | None:
    """An SVG that only draws: with scripts, or anything fetched from elsewhere, it is not taken."""
    if len(raw) > 200_000:
        return None
    low = raw.decode("utf-8", "replace").lower()
    if re.search(r"<script|<foreignobject|<iframe|<!entity|javascript:|\son\w+\s*=|@import|(?:href|src)\s*=\s*[\"']\s*(?!#|data:image/)", low):
        return None
    return raw


# ---------- news ----------
_NEWS = re.compile(r"\bnews\b|newsroom|\bpress\b|media[-_ ]?(?:cent|room|release)|\bblogs?\b|\bstories\b|\bupdates?\b|announcement|"
                   r"what'?s[-_ ]new|\binsights?\b|动态|新闻|资讯|公告|博客|新着|ニュース|お知らせ|プレスリリース|뉴스|보도|소식|블로그", re.I)
_NOT_NEWS = re.compile(r"privacy|policy|cookie|terms|login|signin|sign-in|subscribe|career|\bjobs?\b|contact|investor|careers|unsubscribe|"
                       r"\.(?:pdf|zip|png|jpe?g|mp4)(?:$|\?)", re.I)
_LISTS = re.compile(r"/(?:authors?|tags?|categor(?:y|ies)|topics?|people|by)/", re.I)  # beside an article: who wrote it, what about
_ANCHOR = re.compile(r"<a\b([^>]*)>(.*?)</a\s*>", re.I | re.S)
SOCIAL = {"x.com", "twitter.com", "linkedin.com", "facebook.com", "instagram.com", "youtube.com", "youtu.be", "tiktok.com",
          "weibo.com", "threads.net", "bsky.app", "discord.gg", "discord.com"}
_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DATES = [
    re.compile(r"(20\d\d)\s*[-/.年년]\s*(1[0-2]|0?[1-9])\s*[-/.月월]\s*(3[01]|[12]\d|0?[1-9])(?!\d)", re.I),
    re.compile(rf"\b{_MONTH}\s+(3[01]|[12]\d|0?[1-9])(?:st|nd|rd|th)?,?\s+(20\d\d)\b", re.I),
    re.compile(rf"\b(3[01]|[12]\d|0?[1-9])(?:st|nd|rd|th)?\s+{_MONTH},?\s+(20\d\d)\b", re.I),
]


def day_in(text: str, today: date | None = None) -> str | None:
    """The first date written in a text, as 2026-12-18; None when there is none, or it is still to come."""
    found = []
    for i, pattern in enumerate(_DATES):
        for m in pattern.finditer(text or ""):
            a, b, c = m.groups()
            y, mo, d = (a, b, c) if i == 0 else (c, _MONTHS[a[:3].lower()], b) if i == 1 else (c, _MONTHS[b[:3].lower()], a)
            try:
                day = date(int(y), int(mo), int(d))
            except ValueError:
                continue
            if day <= (today or date.today()) + timedelta(days=1):
                found.append((m.start(), day.isoformat()))
                break
    return min(found)[1] if found else None


def domain_of(url: str) -> str:
    """The part of an address a company owns: blog.example.co.jp → example.co.jp."""
    parts = (urlparse(url).hostname or "").lower().split(".")
    second = len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "net", "edu", "gov", "ac", "or", "ne", "go")
    return ".".join(parts[-3:] if second else parts[-2:])


def news_links(page: Page) -> list[str]:
    """The pages a site keeps its news on, by what the links to them say; the likeliest first."""
    found: dict[str, int] = {}
    for attrs, inner in _ANCHOR.findall(page.html):
        href = {k.lower(): unescape(a or b or c) for k, a, b, c in _ATTR.findall(attrs)}.get("href")
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        url, text = urljoin(page.url, href.strip()).split("#")[0], text_of(inner)
        path = url.split("://", 1)[-1].partition("/")[2]
        host = urlparse(url).hostname or ""
        if not url.startswith("http") or _NOT_NEWS.search(path) or not (domain_of(url) == domain_of(page.url) or _NEWS.search(host)):
            continue
        # "News" itself, not one of its articles: a short text, a short path.
        score = 3 * bool(len(text) <= 20 and _NEWS.search(text)) + 2 * bool(_NEWS.search(path) and path.strip("/").count("/") <= 1) \
            + bool(_NEWS.search(host))
        if score >= 2:
            found[url] = max(found.get(url, 0), score)
    return sorted(found, key=lambda u: (-found[u], len(u)))[:4]


def _is_label(text: str) -> bool:
    """A link that names a category beside an article (Announcements, 公司新闻) rather than the article."""
    return not re.search(r"\d", text) and (len(text) <= 6 if re.search(r"[\u3040-\u9fff\uac00-\ud7af]", text) else len(text.split()) <= 2)


class _Node:
    __slots__ = ("tag", "parent", "texts", "links", "heads", "before", "after")

    def __init__(self, tag: str, parent: _Node | None):
        self.tag, self.parent = tag, parent
        self.texts: list[str] = []  # its words, piece by piece, with everything inside it
        self.links: set[str] = set()  # the articles linked in it
        self.heads: list[str] = []
        self.before: _Node | None = None  # its neighbours
        self.after: _Node | None = None


class _Tree(HTMLParser):
    """A page as nested blocks: enough of it to tell which date stands with which link."""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
    INLINE = {"em", "strong", "b", "i", "u", "sup", "sub", "br", "wbr", "font", "mark"}  # inside a sentence
    ONE_AT_A_TIME = {"li": {"ul", "ol"}, "dt": {"dl"}, "dd": {"dl"}, "p": {"div", "section", "article", "td", "li"}, "tr": {"table", "tbody"}}

    def __init__(self, base: str, labels: set[tuple[str, str]]):
        super().__init__(convert_charrefs=True)
        self.base, self.labels = base, labels
        self.at = self.root = _Node("", None)
        self.last: dict[int, _Node] = {}  # the latest child of a block
        self.links: list[tuple[str, _Node]] = []
        self.open_link: tuple[str, _Node, str] | None = None
        self.silent = 0
        self.glue = False

    def _up(self, node: _Node | None):
        while node:
            yield node
            node = node.parent

    def handle_starttag(self, tag, attrs):
        attrs = {k: v or "" for k, v in attrs}
        if tag in ("script", "style", "noscript", "svg", "template"):
            self.silent += 1
            return
        if tag in self.INLINE:
            self.glue = True
            return
        self.glue = False
        if tag == "time" and re.match(r"20\d\d-\d\d-\d\d", attrs.get("datetime", "")):
            self._say(attrs["datetime"][:10])  # easier to read than "last week"
        if tag in self.VOID:
            return
        if tag in self.ONE_AT_A_TIME:  # a list's items are often left open: the next one closes the last
            for node in self._up(self.at):
                if node.tag in self.ONE_AT_A_TIME[tag]:
                    break
                if node.tag == tag or {node.tag, tag} == {"dt", "dd"}:
                    self.at = node.parent
                    break
        node = _Node(tag, self.at)
        node.before = self.last.get(id(self.at))
        if node.before:
            node.before.after = node
        self.last[id(self.at)] = node
        self.at = node
        if tag == "a" and attrs.get("href"):
            self.open_link = (urljoin(self.base, attrs["href"].strip()).split("#")[0], node, attrs.get("title") or attrs.get("aria-label") or "")

    def handle_startendtag(self, tag, attrs):
        if tag in self.VOID or tag in self.INLINE:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg", "template"):
            self.silent = max(0, self.silent - 1)
            return
        if tag in self.INLINE:
            self.glue = True
            return
        node = next((n for n in self._up(self.at) if n.tag == tag), None)
        if not node or not node.parent:
            return
        self.glue = False
        if re.fullmatch(r"h[1-6]", tag) and node.texts:
            for up in self._up(node):
                up.heads.append(" ".join(node.texts))
        if self.open_link and self.open_link[1] is node:
            url, _, said = self.open_link
            words = " ".join(node.texts) or said
            if words and url.startswith("http") and (url, words) not in self.labels and not _LISTS.search(url) and (
                    node.heads or not _is_label(words)):
                node.texts = node.texts or [said]
                self.links.append((url, node))
                for up in self._up(node):
                    up.links.add(url)
            self.open_link = None
        self.at = node.parent

    def handle_data(self, data):
        data = re.sub(r"\s+", " ", data)
        if not self.silent and data.strip():
            self._say(data, self.glue)
        self.glue = False

    def _say(self, words: str, on: bool = False):
        for node in self._up(self.at):
            if on and node.texts:
                node.texts[-1] = (node.texts[-1] + words)
            else:
                node.texts.append(words.strip())


def articles(page: Page, today: date | None = None) -> list[dict]:
    """The dated articles a page links to: {title, url, date, about}. An article's block is the largest around its link
    that holds no other article; its date is in there, or in the block right before or after it."""
    seen = Counter((urljoin(page.url, h.strip()).split("#")[0], text_of(t)) for h, t in re.findall(
        r"<a\b[^>]*?href\s*=\s*[\"']([^\"']+)[\"'][^>]*>(.*?)</a\s*>", page.html, re.I | re.S))
    tree = _Tree(page.url, {k for k, n in seen.items() if n >= 3 and k[1]})  # the same words again and again: a category
    try:
        tree.feed(page.html)
        tree.close()
    except (AssertionError, ValueError):  # markup the parser can't take
        pass
    here, cards = page.url.split("#")[0].rstrip("/"), []
    for url, node in tree.links:
        if url.rstrip("/") == here or _NOT_NEWS.search(url.split("://", 1)[1]) or domain_of(url) in SOCIAL:
            continue
        card = node
        while card.parent and card.parent.parent and len(card.parent.links) <= 1 and sum(map(len, card.parent.texts)) < 1500:
            card = card.parent
        # A line of its own says when it was published; a date inside a sentence may be about something else (a quarter).
        near = [card.texts] + [n.texts for n in (card.before, card.after) if n and not n.links]
        alone = [t for texts in near for t in texts if len(t) <= 40]
        day = next((d for d in (day_in(t, today) for t in [*alone, *(" ".join(texts) for texts in near)]) if d), None)
        if day:
            cards.append((url, day, [t for t in map(_without_date, node.heads or card.heads or node.texts) if len(t) >= 6],
                          [t for t in map(_without_date, card.texts) if len(t) >= 6]))
    where: dict[str, set[str]] = {}
    for url, _, *said in cards:
        for t in (t for pieces in said for t in pieces):
            where.setdefault(t, set()).add(url)
    again = {t: len(urls) for t, urls in where.items()}  # プレスリリース, on every card
    out: dict[str, dict] = {}
    for url, day, title, words in cards:
        fine = [t for t in [*title, *(w for w in words if len(w) >= 8)] if again[t] < 3 and not re.match(r"https?:|/", t)]
        title = next((t for t in fine if not _is_label(t)), None) or (fine or [None])[0]
        if not title:
            continue
        about = max((t for t in words if again[t] < 3 and title not in t and t not in title), key=len, default="")
        title = title[:160]
        if url not in out or len(title) > len(out[url]["title"]) and len(out[url]["title"]) < 12:
            out[url] = {"title": title, "url": url, "date": day, "about": about[:160] if len(about) >= 20 else ""}
    return _recent(list(out.values()), today)


def _without_date(title: str) -> str:
    """A title without the date it was printed next to; one inside the sentence stays."""
    for pattern in _DATES:
        for m in list(pattern.finditer(title))[::-1]:
            if not title[:m.start()].strip(" ·|-–—,，([（") or not title[m.end():].strip(" ·|-–—,，)]）日"):
                title = f"{title[:m.start()]} {title[m.end():]}"
    title = re.sub(r"^\s*(?:read (?:the )?(?:full )?(?:article|story|post|more)|learn more|阅读全文|查看详情)\s*[:：]\s*", "", title, flags=re.I)
    return re.sub(r"\s+", " ", title).strip(" ·|-–—,，")


def feed(http: httpx.Client, page: Page, today: date | None = None) -> list[dict]:
    """What a site's RSS or Atom feed says, when it names one."""
    out: list[dict] = []
    links = [urljoin(page.url, t["href"]) for t in _tags("link", page.html)
             if re.search(r"application/(?:rss|atom)\+xml", t.get("type") or "") and t.get("href") and "comment" not in t["href"]]
    for url in links[:2]:
        resp = fetch(http, url, "application/rss+xml,application/atom+xml,*/*")
        for m in re.finditer(r"<(item|entry)\b.*?</\1>", resp.text[:MAX_PAGE] if resp else "", re.S):
            entry = m.group(0)
            field = lambda *names: next((text_of(text_of(re.sub(r"<!\[CDATA\[|\]\]>", "", x.group(1)))) for n in names  # noqa: E731
                                         if (x := re.search(rf"<{n}\b[^>]*>(.*?)</{n}>", entry, re.S))), "")
            link = field("link") or next((t.get("href") or "" for t in _tags("link", entry)), "")
            day = _feed_day(field("pubDate", "published", "updated", "dc:date"))
            if day and link and field("title") and not field("title").startswith("By: "):  # a feed of comments
                out.append({"title": field("title")[:160], "url": urljoin(url, link), "date": day, "about": field("description", "summary")[:160]})
        if out:
            break
    return _recent(out, today)


def _feed_day(text: str) -> str | None:
    from email.utils import parsedate_to_datetime

    try:
        return parsedate_to_datetime(text).date().isoformat()
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return day_in(text)


def describe(http: httpx.Client, items: list[dict], n: int = 8) -> list[dict]:
    """The same news, the first n with what their own pages say they are about, where the list didn't: a title alone is
    easily misread."""
    def about(item: dict) -> dict:
        page = None if item.get("about") else home(http, item["url"])
        said = next((t.get("content") or "" for name in ("og:description", "description") for t in _tags("meta", page.html)
                     if (t.get("property") or t.get("name") or "").lower() == name), "") if page else ""
        return {**item, "about": re.sub(r"\s+", " ", said).strip()[:220]} if said else item

    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(about, items[:n])) + items[n:]


def is_news(url: str) -> bool:
    """Whether an address looks like a company's news rather than its manuals, its shop or a digest of the month."""
    host, path = (urlparse(url).hostname or "").lower(), url.split("://", 1)[-1].partition("/")[2]
    return not re.match(r"(?:support|docs?|help|learn|developers?|community|forum|store|shop|answers|status)\b", host) and \
        not re.search(r"/(?:docs?|support|help|developer)/|whats-new-in|release-notes|changelog|(?:monthly|weekly)-(?:update|digest|roundup|report)", "/" + path, re.I) and bool(
            _NEWS.search(host + "/" + path) or re.search(r"/20\d\d/\d|document-\d|/article", path))


def _recent(items: list[dict], today: date | None = None) -> list[dict]:
    since = ((today or date.today()) - MAX_AGE).isoformat()
    return sorted((i for i in items if i["date"] >= since), key=lambda i: i["date"], reverse=True)[:30]


def updates(http: httpx.Client, page: Page, news: str | None = None, today: date | None = None) -> list[dict]:
    """A site's news, newest first, from the page that dates most of it: its news page, its blog, or the home page."""
    best = max((feed(http, page, today), articles(page, today)), key=len)
    for url in dict.fromkeys(filter(None, [news, *news_links(page)])):
        there = home(http, url)
        if not there:
            continue
        found = max((articles(there, today), feed(http, there, today)), key=len)
        if len(found) > len(best):
            best = found
        if len(best) >= 6:
            break
    return best
