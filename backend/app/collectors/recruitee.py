"""Recruitee public offers API: https://{slug}.recruitee.com/api/offers/"""
from __future__ import annotations

from datetime import datetime, timezone

import httpx

from ..normalize import html_to_text
from . import Posting

API = "https://{slug}.recruitee.com/api/offers/"


def _iso(value: str | None) -> str | None:
    """Recruitee stamps read "2026-10-09 05:31:12 UTC" -> ISO 8601."""
    if not value:
        return None
    try:
        dt = datetime.strptime(value, "%Y-%m-%d %H:%M:%S %Z").replace(tzinfo=timezone.utc)
        return dt.isoformat()
    except ValueError:
        return None


def _location(offer: dict) -> str:
    parts: list[str] = []
    for loc in offer.get("locations") or []:
        city, country = (loc.get("city") or "").strip(), (loc.get("country") or "").strip()
        name = f"{city}, {country}" if city and country else city or country
        if name and name not in parts:
            parts.append(name)
    if not parts:
        city, country = (offer.get("city") or "").strip(), (offer.get("country") or "").strip()
        if city and country and city.lower() != country.lower():
            return f"{city}, {country}"
        return city or country
    return "; ".join(parts)


def _salary(salary: dict | None) -> str | None:
    if not salary or salary.get("min") is None or salary.get("max") is None:
        return None
    currency = (salary.get("currency") or "").strip()
    period = (salary.get("period") or "").strip()
    parts = [f"{salary['min']:,.0f}–{salary['max']:,.0f}"]
    if currency:
        parts.append(currency)
    if period:
        parts.append(f"per {period}")
    return " ".join(parts)


def parse(payload: dict) -> list[Posting]:
    postings = []
    for offer in payload.get("offers") or []:
        if offer.get("status") and offer.get("status") != "published":
            continue
        parts = [html_to_text(offer.get("description"))]
        requirements = html_to_text(offer.get("requirements"))
        if requirements:
            parts.append(f"Requirements\n{requirements}")
        postings.append(
            Posting(
                source="recruitee",
                external_id=str(offer["id"]),
                title=(offer.get("title") or "").strip(),
                url=offer.get("careers_url") or offer.get("careers_apply_url"),
                location_raw=_location(offer),
                description="\n\n".join(p for p in parts if p),
                salary_raw=_salary(offer.get("salary")),
                posted_at=_iso(offer.get("published_at") or offer.get("created_at")),
                remote=bool(offer.get("remote")),
            )
        )
    return postings


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    resp = http.get(API.format(slug=slug))
    resp.raise_for_status()
    return parse(resp.json())
