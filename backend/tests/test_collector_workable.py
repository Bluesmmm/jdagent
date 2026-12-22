import json
from pathlib import Path

from app.collectors import workable
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def test_workable_parse_list():
    payload = json.loads((FIXTURES / "workable_list.json").read_text())
    postings = workable.parse(payload)
    assert len(postings) == 3
    p = postings[0]
    assert p.source == "workable" and len(p.external_id) == 10  # shortcode
    assert p.title == "AVP, Sales"
    assert p.location_raw == "Singapore"
    assert normalize_city(p.location_raw) == "新加坡"
    assert p.url and p.url.startswith("https://apply.workable.com/j/")
    assert p.posted_at == "2026-08-17"
    assert p.description == ""  # widget list carries no description
    assert p.remote is False


def test_workable_parse_detail():
    base = workable.parse(json.loads((FIXTURES / "workable_list.json").read_text()))[0]
    payload = json.loads((FIXTURES / "workable_detail.json").read_text())
    p = workable.parse_detail(payload, base)
    assert p.external_id == base.external_id and p.url == base.url
    assert p.title == "AVP, Sales"
    assert "<" not in p.description and "QCP" in p.description
    assert "Requirements" in p.description and "real-time client-facing" in p.description
    assert "Environment We Offer" in p.description  # benefits block appended
    assert p.posted_at == "2026-08-17T00:00:00.000Z"
    assert p.salary_raw is None  # no salary block on this board
    assert p.remote is False


def test_workable_location_joins_city_region_country():
    # Sakana-style board: street address in city, region and country carry the city
    payload = {"jobs": [{
        "title": "Research Scientist", "shortcode": "SAKANA1", "city": "1-2-1 Sengoku, Bunkyo-ku",
        "country": "Japan", "state": "Tokyo", "telecommuting": False,
        "locations": [{"city": "1-2-1 Sengoku, Bunkyo-ku", "region": "Tokyo", "country": "Japan", "countryCode": "JP", "hidden": False}],
    }]}
    [p] = workable.parse(payload)
    assert p.location_raw == "1-2-1 Sengoku, Bunkyo-ku, Tokyo, Japan"
    assert normalize_city(p.location_raw) == "日本"


def test_workable_salary_only_with_real_range():
    payload = json.loads((FIXTURES / "workable_detail.json").read_text())
    payload["salary"] = {"min": 80000, "max": 120000, "currency": "SGD", "period": "yearly"}
    p = workable.parse_detail(payload)
    assert p.salary_raw == "SGD 80,000–120,000 per year"
    payload["salary"] = {"min": None, "max": 120000}
    assert workable.parse_detail(payload).salary_raw is None
