from pathlib import Path

from app.collectors import google
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def test_google_parse():
    html = (FIXTURES / "google_search.html").read_text()
    postings = google.parse(html)
    assert len(postings) == 3
    p = postings[0]
    assert p.source == "google"
    assert p.external_id == "130095458440618694"
    assert p.title == "Software Engineering Manager, Auto-SDLC and AI Foundation"
    assert p.url == (
        "https://www.google.com/about/careers/applications/jobs/results/"
        "130095458440618694-software-engineering-manager-auto-sdlc-and-ai-foundation"
    )
    assert p.location_raw == "Singapore"
    assert normalize_city(p.location_raw) == "新加坡"
    assert p.posted_at == "2026-12-16T20:39:00+00:00"
    assert "Minimum qualifications:" in p.description
    assert "engineering manager" in p.description and "<" not in p.description
    assert p.description.count("\n\n") >= 2  # about + responsibilities + quals


def test_google_parse_skips_campus_roles():
    html = (FIXTURES / "google_search.html").read_text()
    postings = google.parse(html)
    titles = [p.title for p in postings]
    html_doctored = html.replace(
        titles[1], "Software Engineer, Early Career (Mandarin, English)"
    )
    assert len(google.parse(html_doctored)) == 2
    assert google.parse("<html>AF_initDataCallback({key: 'ds:9', data:[]});</html>") == []
