from pathlib import Path

from app.collectors import toyota

FIXTURES = Path(__file__).parent / "fixtures"


def test_toyota_parse_list():
    html = (FIXTURES / "toyota_list.html").read_text()
    postings = toyota.parse(html)
    assert len(postings) == 4  # fixture cards; mobile/desktop links dedupe by id
    p = postings[0]
    assert p.source == "toyota"
    assert p.external_id == "1107690"
    assert p.title == "SERVICE ADVISOR | Great People. Exciting Future."
    assert p.url == "https://toyota.qjumpersjobs.co/jobs/details/1107690"
    assert p.location_raw == "Timaru - Canterbury"
    assert p.description.startswith("Join South Canterbury Toyota")
    assert p.posted_at is None  # the board only shows a closing date
    assert p.remote is False


def test_toyota_parse_skips_campus_roles():
    html = (FIXTURES / "toyota_list.html").read_text()
    doctored = html.replace(
        "SERVICE ADVISOR | Great People. Exciting Future.",
        "Automotive Apprentice | Great People.",
    )
    assert len(toyota.parse(doctored)) == 3


def test_toyota_apply_detail():
    base = toyota.parse((FIXTURES / "toyota_list.html").read_text())[0]
    payload = (FIXTURES / "toyota_detail.html").read_text()
    p = toyota.apply_detail(base, payload)
    assert p.title == "Automotive Technician - Ashburton Toyota"
    assert p.location_raw == "Canterbury - Ashburton"
    assert "qualified Automotive Technician" in p.description
    assert "<" not in p.description and "pdf" not in p.description
    assert len(p.description) > len(base.description)
    assert p.url == base.url and p.external_id == base.external_id
