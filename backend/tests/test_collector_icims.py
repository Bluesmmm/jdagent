import json
from pathlib import Path

from app.collectors import icims
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"
HOST = "careers.amd.com"


def _payload():
    return json.loads((FIXTURES / "icims.json").read_text())


def test_icims_parse():
    postings = icims.parse(_payload(), HOST)
    assert len(postings) == 3
    p = postings[0]
    assert p.source == "icims" and p.external_id.isdigit()
    assert p.title == "Senior LLM Optimization Eng."
    assert p.location_raw == "Beijing, China" and normalize_city(p.location_raw) == "北京"
    assert p.url == f"https://{HOST}/careers-home/jobs/{p.external_id}"
    assert "<" not in p.description and "ADVANCE YOUR CAREER" in p.description
    assert "THE ROLE" in p.description and p.description.count("\n\n") >= 2  # responsibilities + qualifications joined
    assert p.posted_at == "2026-12-17T04:28:00+00:00"  # +0000 normalized to +00:00
    assert p.salary_raw is None  # zeroed salary values must stay empty
    assert p.remote is False
    assert icims.parse(_payload())[0].url.endswith(".icims.com/jobs/" + postings[0].external_id + "/login")


def test_icims_salary_with_real_range():
    payload = _payload()
    payload["jobs"][0]["data"]["salary_min_value"] = 450000
    payload["jobs"][0]["data"]["salary_max_value"] = 650000
    p = icims.parse(payload)[0]
    assert p.salary_raw == "450,000–650,000"


def test_icims_city_facets():
    cities = icims.city_facets(json.loads((FIXTURES / "icims_facets.json").read_text()))
    assert cities == ["Beijing", "Penang", "Seoul", "Singapore", "Tokyo"]
    assert all(normalize_city(c) for c in cities)  # every facet term fetch() would query is a target city
    assert icims.city_facets({}) == []
