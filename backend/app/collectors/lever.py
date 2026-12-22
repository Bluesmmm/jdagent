"""Lever public postings API: https://api.lever.co/v0/postings/{slug}?mode=json"""
from __future__ import annotations

from datetime import datetime, timezone

import httpx

from ..normalize import html_to_text
from . import Posting

API = "https://api.lever.co/v0/postings/{slug}?mode=json"
_CURRENCY = {"USD": "$", "SGD": "S$", "HKD": "HK$"}


def _salary(rng: dict | None) -> str | None:
    if not rng or rng.get("min") is None or rng.get("max") is None:
        return None
    currency = (rng.get("currency") or "").upper()
    interval = (rng.get("interval") or "").lower()
    if "year" not in interval and interval:
        return None  # only annual ranges are comparable to the salary floor
    if currency == "CNY":
        return f"{rng['min'] / 1e4:.0f}–{rng['max'] / 1e4:.0f} 万人民币/年"
    symbol = _CURRENCY.get(currency)
    if not symbol:
        return f"{currency} {rng['min']:,}–{rng['max']:,}/年"
    return f"{symbol}{rng['min']:,}–{symbol}{rng['max']:,}/年"


def parse(payload: list) -> list[Posting]:
    postings = []
    for item in payload or []:
        cats = item.get("categories") or {}
        locations = cats.get("allLocations") or ([cats.get("location")] if cats.get("location") else [])
        location = "; ".join(loc for loc in locations if loc)
        parts = [item.get("descriptionPlain") or html_to_text(item.get("description"))]
        for block in item.get("lists") or []:
            parts.append(f"{block.get('text', '').strip()}\n{html_to_text(block.get('content'))}")
        parts.append(item.get("additionalPlain") or html_to_text(item.get("additional")))
        created = item.get("createdAt")
        posted_at = datetime.fromtimestamp(created / 1000, tz=timezone.utc).isoformat() if created else None
        postings.append(
            Posting(
                source="lever",
                external_id=str(item["id"]),
                title=(item.get("text") or "").strip(),
                url=item.get("hostedUrl") or item.get("applyUrl"),
                location_raw=location,
                description="\n\n".join(p.strip() for p in parts if p and p.strip()),
                salary_raw=_salary(item.get("salaryRange")),
                posted_at=posted_at,
                remote=(item.get("workplaceType") or "").lower() == "remote" or "remote" in location.lower(),
            )
        )
    return postings


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    resp = http.get(API.format(slug=slug))
    resp.raise_for_status()
    return parse(resp.json())
