"""Singtel Group careers (SAP SuccessFactors "Career Site Builder"):
https://groupcareers.singtel.com/ — covers Singtel, NCS, Optus and Nxera roles.

The site renders its listing server-side (/search/, /go/Jobs-at-Singtel/4567910/)
but also publishes a Google-Jobs RSS feed with the whole board, full HTML
descriptions included, in a single unauthenticated GET:
https://groupcareers.singtel.com/sitemap.xml  (same bytes as /jobs.xml)

Feed items carry no posted date (only a g:expiration_date), so posted_at is
left empty. Region restriction is applied client-side from g:location — in
practice the whole board sits in Singapore / Malaysia / Australia.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import httpx

from ..normalize import html_to_text, normalize_city
from . import Posting

FEED_URL = "https://groupcareers.singtel.com/sitemap.xml"
G_NS = {"g": "http://base.google.com/ns/1.0"}
CAMPUS_RE = re.compile(r"\bintern(ship)?s?\b|\bcampus\b|\bgraduate\b|实习|校招", re.I)


def _clean(text: str | None) -> str:
    return re.sub(r"[​‍﻿]", "", text or "").strip()


def _squash_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _strip_location_suffix(title: str, location: str) -> str:
    """The feed appends the location to the title: "... (Singapore,  Singapore)".
    Drop only that trailing parenthetical; inner parens like "(IT Managed
    Services)" are part of the real title."""
    m = re.search(r"\s*\(([^()]*)\)\s*$", title)
    if m and _squash_spaces(m.group(1)).casefold() == _squash_spaces(location).casefold():
        return title[: m.start()].strip()
    return title


def _find(item: ET.Element, tag: str) -> str:
    return _clean(item.findtext(tag, namespaces=G_NS) if ":" in tag else item.findtext(tag))


def parse(xml_text: str) -> list[Posting]:
    """The sitemap.xml feed body -> postings (descriptions included)."""
    postings: list[Posting] = []
    for item in ET.fromstring(xml_text).findall(".//item"):
        location = _squash_spaces(_find(item, "g:location"))
        title = _strip_location_suffix(_find(item, "title"), location)
        if not title or CAMPUS_RE.search(title):
            continue
        url = _find(item, "link")
        postings.append(
            Posting(
                source="singtel",
                external_id=_find(item, "g:id") or _find(item, "guid"),
                title=title,
                url=url or None,
                location_raw=location,
                description=html_to_text(_find(item, "description")),
            )
        )
    return postings


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """Collect postings in the target regions from the Singtel Group feed.

    ``slug`` is ignored: Singtel runs one group-wide board on
    groupcareers.singtel.com (Singtel + NCS + Optus + Nxera), so there is no
    board slug to select.
    """
    resp = http.get(FEED_URL)
    resp.raise_for_status()
    return [p for p in parse(resp.text) if normalize_city(p.location_raw)]
