import json
from pathlib import Path

from app.collectors import smartrecruiters
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def test_smartrecruiters_parse_list():
    payload = json.loads((FIXTURES / "smartrecruiters_list.json").read_text())
    postings = smartrecruiters.parse(payload)
    assert len(postings) == 3
    p = postings[0]
    assert p.source == "smartrecruiters" and p.external_id.isdigit()
    assert p.title == "Head of Marketplace Experience"
    assert p.location_raw == "Singapore, Singapore"  # empty region segment dropped
    assert normalize_city(p.location_raw) == "新加坡"
    assert p.posted_at == "2026-12-15T05:47:34.031Z"
    assert p.description == ""  # list response carries no description
    assert p.url is None


def test_smartrecruiters_parse_detail():
    payload = json.loads((FIXTURES / "smartrecruiters_detail.json").read_text())
    p = smartrecruiters.parse_detail(payload)
    assert p.external_id == "744000167088490"
    assert p.url == "https://jobs.smartrecruiters.com/DeliveryHero/744000167088490-head-of-marketplace-experience-"
    assert p.posted_at == "2026-12-15T05:47:34.031Z"
    assert normalize_city(p.location_raw) == "新加坡"
    assert "<" not in p.description
    assert "Strategic Matrix Leadership" in p.description
    assert p.remote is False
