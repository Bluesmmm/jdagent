import json
from pathlib import Path

from app.collectors import janestreet
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def test_janestreet_parse_experienced_only():
    payload = json.loads((FIXTURES / "janestreet_jobs.json").read_text())
    postings = janestreet.parse(payload)
    # fixture: 2 experienced + 1 summer internship + 1 new grad + 1 NYC experienced
    assert len(postings) == 3
    assert all(p.source == "janestreet" for p in postings)
    assert "Internship" not in " ".join(p.title for p in postings)


def test_janestreet_fields():
    payload = json.loads((FIXTURES / "janestreet_jobs.json").read_text())
    p = janestreet.parse(payload)[0]
    assert p.title == "Machine Learning Research Engineer"
    assert p.location_raw == "Hong Kong"
    assert normalize_city(p.location_raw) == "香港"
    assert p.url == f"https://www.janestreet.com/join-jane-street/position/{p.external_id}/"
    assert "<" not in p.description and "machine learning" in p.description.lower()
    assert p.salary_raw is None  # this role lists no range
    assert p.posted_at is None  # the listing carries no dates
    assert p.remote is False


def test_janestreet_salary_only_with_real_range():
    payload = json.loads((FIXTURES / "janestreet_jobs.json").read_text())
    nyc = [p for p in janestreet.parse(payload) if p.location_raw == "New York"][0]
    assert nyc.salary_raw == "USD 225,000–300,000"


def test_janestreet_in_scope_categories():
    assert janestreet.in_scope({"category": "Technology"})
    assert janestreet.in_scope({"category": "Trading, Research, and Machine Learning"})
    assert not janestreet.in_scope({"category": "Legal and Compliance"})
    assert not janestreet.in_scope({"category": None})


def test_janestreet_region_filter_as_fetch_does():
    payload = json.loads((FIXTURES / "janestreet_jobs.json").read_text())
    jobs = [j for j in payload if janestreet.in_scope(j)]
    in_region = [p for p in janestreet.parse(jobs) if normalize_city(p.location_raw) is not None]
    # the NYC posting is filtered out, HK + Singapore stay
    assert [normalize_city(p.location_raw) for p in in_region] == ["香港", "新加坡"]
