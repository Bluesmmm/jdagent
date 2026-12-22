import json
from pathlib import Path

from app.collectors import herp

FIX = Path(__file__).parent / "fixtures"


def _load(name):
    return json.loads((FIX / name).read_text())


def test_parse_herp_jobs():
    payload = _load("herp_jobs.json")
    postings = herp.parse(payload, company="recho")
    assert len(postings) == 3
    p = postings[0]
    assert p.source == "herp"
    assert p.title == "Forward Deployed Engineer（AI Agent）"
    assert p.external_id == "18e209fc-5d0e-4b61-94ce-e73ec974de2c"
    assert p.url == "https://herp.careers/v1/recho/4YBvb04Yvhp0"
    assert "半蔵門" in p.location_raw and "出社推奨" not in p.location_raw
    assert "音声AI Agent" in p.description
    assert p.salary_raw is None and p.posted_at is None


def test_parse_herp_english_and_remote():
    payload = _load("herp_jobs.json")
    [p] = [p for p in herp.parse(payload, company="recho") if p.external_id.startswith("2b7c009f")]
    assert "Tokyo" in p.location_raw
    assert p.remote is False  # "mostly in the office" hybrid is not remote


def test_parse_herp_skips_intern():
    payload = _load("herp_jobs.json")
    payload["requisitionList"][1]["formOfEmployment"] = "インターン"
    postings = herp.parse(payload, company="recho")
    assert len(postings) == 2
