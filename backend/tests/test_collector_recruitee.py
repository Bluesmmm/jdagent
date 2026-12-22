import json
from pathlib import Path

from app.collectors import recruitee
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def test_recruitee_parse():
    payload = json.loads((FIXTURES / "recruitee.json").read_text())
    postings = recruitee.parse(payload)
    assert len(postings) == 2
    p = postings[0]
    assert p.source == "recruitee" and p.external_id.isdigit()
    assert p.title == "Senior DevOps Engineer"
    assert normalize_city(p.location_raw) in ("新加坡", "北京", "香港")
    assert "Singapore" in p.location_raw and "Malaysia" in p.location_raw  # multi-location join
    assert "<" not in p.description and "DevOps" in p.description
    assert "Requirements\n" in p.description and "Essential Experience" in p.description
    assert p.posted_at == "2026-10-09T05:31:12+00:00"
    assert p.salary_raw is None  # null min/max must stay empty
    assert p.remote is False


def test_recruitee_salary_and_remote():
    payload = json.loads((FIXTURES / "recruitee.json").read_text())
    payload["offers"][0]["salary"] = {"min": 60000, "max": 90000, "currency": "HKD", "period": "year"}
    payload["offers"][0]["remote"] = True
    payload["offers"][1]["status"] = "closed"  # only published offers survive
    [p] = recruitee.parse(payload)
    assert p.salary_raw == "60,000–90,000 HKD per year"
    assert p.remote is True
