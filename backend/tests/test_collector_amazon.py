import json
from pathlib import Path

from app.collectors import amazon
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def test_amazon_parse():
    payload = json.loads((FIXTURES / "amazon_search.json").read_text())
    postings = amazon.parse(payload)
    assert len(postings) == 3
    p = postings[0]
    assert p.source == "amazon"
    assert p.external_id == "aa471f5b-0480-4531-a90b-d30a3c32ab4f"
    assert p.title == "Enterprise Account Manager - FSI, AWS NZ FSI"
    assert p.url == "https://www.amazon.jobs/en/jobs/10629068/enterprise-account-manager-fsi-aws-nz-fsi"
    assert p.location_raw == "Auckland, Auckland, NZL"
    assert normalize_city(p.location_raw) == "新西兰"
    assert p.posted_at == "2026-12-15"
    assert "Enterprise Account Manager" in p.description
    assert "Basic qualifications:" in p.description and "Preferred qualifications:" in p.description
    assert "<" not in p.description
    assert p.remote is False
    assert amazon.count(payload) == 6


def test_amazon_parse_skips_campus_roles():
    payload = json.loads((FIXTURES / "amazon_search.json").read_text())
    payload["jobs"][1]["is_intern"] = True
    payload["jobs"][2]["university_job"] = True
    assert [p.title for p in amazon.parse(payload)] == [payload["jobs"][0]["title"]]
    payload["jobs"][1]["is_intern"] = None
    payload["jobs"][2]["university_job"] = None
    payload["jobs"][0]["title"] = "SDE Intern 2027"
    assert len(amazon.parse(payload)) == 2
