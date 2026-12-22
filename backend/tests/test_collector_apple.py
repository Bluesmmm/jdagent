import json
from pathlib import Path

from app.collectors import apple
from app.collectors.apple import extract_state
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def test_apple_parse_list():
    payload = json.loads((FIXTURES / "apple_search.json").read_text())
    postings = apple.parse(payload)
    assert len(postings) == 3  # fixture has 3 jobs, none campus
    p = postings[1]
    assert p.source == "apple"
    assert p.external_id == "200699162-3278"
    assert p.title == "Contingent Workforce Service Delivery Partner, APAC"
    assert p.url == (
        "https://jobs.apple.com/en-us/details/200699162-3278/"
        "contingent-workforce-service-delivery-partner-apac"
    )
    assert p.location_raw == "Singapore"
    assert normalize_city(p.location_raw) == "新加坡"
    assert p.posted_at == "2026-12-16T10:53:49.231Z"
    assert p.description.startswith("Apple’s Contingent Workforce Team")
    assert p.remote is False
    assert apple.count(payload) == 127


def test_apple_parse_skips_campus_roles():
    payload = json.loads((FIXTURES / "apple_search.json").read_text())
    payload["res"]["searchResults"][0]["postingTitle"] = "Software Engineer (Early Careers)"
    assert len(apple.parse(payload)) == 2
    payload["res"]["searchResults"][0]["postingTitle"] = "SG - Specialist"
    assert len(apple.parse(payload)) == 3


def test_apple_apply_detail():
    base = apple.parse(json.loads((FIXTURES / "apple_search.json").read_text()))[1]
    payload = json.loads((FIXTURES / "apple_detail.json").read_text())
    p = apple.apply_detail(base, payload)
    assert p.external_id == base.external_id and p.url == base.url
    assert "Contingent Workforce Team" in p.description  # overview section
    assert "manage day-to-day operational" in p.description  # duties
    assert "Minimum qualifications:" in p.description
    assert "Preferred qualifications:" in p.description
    assert "<" not in p.description
    assert p.posted_at == "2026-12-16T10:53:49.231+00:00"
    assert len(p.description) > len(base.description) or "Minimum" in p.description


def test_apple_extract_state_roundtrip():
    jobs = json.loads((FIXTURES / "apple_detail.json").read_text())["jobsData"]
    lit = json.dumps(json.dumps({"loaderData": {"jobDetails": {"jobsData": jobs}}}))[1:-1]
    html = f'<script>window.__staticRouterHydrationData = JSON.parse("{lit}");</script>'
    state = extract_state(html)
    assert state["loaderData"]["jobDetails"]["jobsData"]["jobNumber"] == jobs["jobNumber"]
    assert extract_state("<html>no state here</html>") == {}
