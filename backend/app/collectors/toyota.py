"""Toyota New Zealand careers (the only public Toyota board in the target regions).

Toyota's boards are regionally fragmented: careers.toyota.com is US-only,
toyota.com.au sits behind Cloudflare, and Japan/SEA postings run on separate
systems, so this collector targets the official Toyota NZ careers page
    https://www.toyota.co.nz/careers/
which server-renders its job cards and links to detail pages on their
Qjumpers ATS tenant:
    https://toyota.qjumpersjobs.co/jobs/details/{id}
Both pages are plain HTML, so parse()/apply_detail() take HTML strings.
This board only lists New Zealand roles (region 新西兰); every posting is in
scope and no region filter is needed.

Careers-site URL regex: ``toyota\\.co\\.nz/careers|toyota\\.qjumpersjobs\\.co``.
``slug`` is ignored.
"""
from __future__ import annotations

import re
import time
from dataclasses import replace
from html import unescape

import httpx

from ..normalize import html_to_text
from . import Posting

LIST_URL = "https://www.toyota.co.nz/careers/"
MAX_DETAILS = 40
SLEEP = 0.3
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html",
}

_CARD = re.compile(
    r'<div class="row grid__row">\s*<div class="col-sm grid__col text-red-6 '
    r'font-weight-bold py-small">\s*([^<]+)', re.S
)
_ID = re.compile(r"qjumpersjobs\.co/jobs/details/(\d+)")
_TEASER = re.compile(r'<span class="d-flex">([^<]+)</span>')
_LOC = re.compile(r"location_on</i>\s*([^<]+?)\s*</span>", re.S)
_H1 = re.compile(r"<h1[^>]*>\s*([^<]+?)\s*</h1>", re.S)
_SUMMARY_ITEMS = re.compile(
    r'<li class="qjicon default-icon">\s*<strong[^>]*>(.*?)</strong>', re.S
)
_DOC_LINKS = re.compile(r'<a[^>]*class="[^"]*doc-btn[^"]*"[^>]*>.*?</a>', re.S)

_CAMPUS = re.compile(
    r"\bintern(?:ship)?s?\b|\bcampuss?\b|\bstudents?\b|\bapprentices?\b|early careers?|"
    r"new grads?|\bMBA\b|实习|校招|应届|신입|新卒|学生", re.I
)


def parse(payload: str) -> list[Posting]:
    """The careers page HTML -> postings (description is the card teaser;
    apply_detail() replaces it with the full JD from the detail page)."""
    html = payload or ""
    postings: list[Posting] = []
    seen: set[str] = set()
    for m in _CARD.finditer(html):
        title = unescape((m.group(1) or "").strip()).strip()
        if not title or _CAMPUS.search(title):
            continue
        # the card block runs from this title row to the next one (or the end)
        nxt = _CARD.search(html, m.end())
        block = html[m.start() : nxt.start() if nxt else len(html)]
        id_m = _ID.search(block)
        if not id_m or id_m.group(1) in seen:
            continue
        seen.add(id_m.group(1))
        teaser_m = _TEASER.search(block)
        loc_m = _LOC.search(block)
        location = unescape(loc_m.group(1)).strip() if loc_m else ""
        postings.append(
            Posting(
                source="toyota",
                external_id=id_m.group(1),
                title=title,
                url=f"https://toyota.qjumpersjobs.co/jobs/details/{id_m.group(1)}",
                location_raw=location,
                description=unescape(teaser_m.group(1)).strip() if teaser_m else "",
                posted_at=None,  # the board shows a closing date, not a posted date
                remote=False,
            )
        )
    return postings


def apply_detail(posting: Posting, payload: str) -> Posting:
    """Fill title/location/description from a Qjumpers detail page."""
    html = payload or ""
    updates: dict = {}
    h1 = _H1.search(html)
    if h1 and h1.group(1).strip():
        updates["title"] = unescape(h1.group(1)).strip()
    items = [unescape(re.sub(r"\s+", " ", item)).strip() for item in _SUMMARY_ITEMS.findall(html)]
    # summary list order: employment type, closing date, location, category
    if len(items) >= 3 and items[2] and not items[2].lower().startswith("application"):
        updates["location_raw"] = items[2]
    main = html.split("job-detail--sidebar")[0]
    desc_html = main.rsplit("</script>", 1)[-1]
    desc_html = _DOC_LINKS.sub("", desc_html)
    description = html_to_text(desc_html)
    if description:
        updates["description"] = description
    return replace(posting, **updates) if updates else posting


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """Collect Toyota NZ postings (list page + one detail page per job).

    ``slug`` is ignored: this collector is hard-wired to the Toyota NZ board,
    the only public Toyota board inside the target regions.
    """
    resp = http.get(LIST_URL, headers=HEADERS)
    resp.raise_for_status()
    postings = parse(resp.text)
    detailed: list[Posting] = []
    for p in postings[:MAX_DETAILS]:
        try:
            detail = http.get(p.url, headers=HEADERS)
            detail.raise_for_status()
            detailed.append(apply_detail(p, detail.text))
        except httpx.HTTPError:
            detailed.append(p)  # keep the teaser-only posting
        time.sleep(SLEEP)
    detailed.extend(postings[MAX_DETAILS:])
    return detailed
