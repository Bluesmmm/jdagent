from pathlib import Path

from app.collectors import singtel
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def _feed():
    return (FIXTURES / "singtel.xml").read_text(encoding="utf-8")


def test_singtel_parse():
    postings = singtel.parse(_feed())
    assert len(postings) == 3  # "AP Intern" is campus and dropped
    p = postings[0]
    assert p.source == "singtel"
    assert p.external_id == "1371794066"
    assert p.title == "Senior AI Data Engineer #AIDA"  # zero-width chars + "(location)" suffix stripped
    assert p.url == "https://groupcareers.singtel.com/job/%E2%80%8B%E2%80%8BSenior-AI-Data-Engineer%E2%80%8B-AIDA-Sing/1371794066/"
    assert p.location_raw == "Singapore, Singapore"  # double space squashed
    assert normalize_city(p.location_raw) == "新加坡"
    assert "<" not in p.description and p.description.strip()
    assert p.salary_raw is None and p.posted_at is None  # feed carries no dates/salary
    # inner parentheses survive; only the trailing location parenthetical is cut
    assert postings[1].title == "Lead Business Development Manager (IT Managed Services)"
    assert normalize_city(postings[1].location_raw) == "新加坡"
    # Optus (Australia) postings count too — Singtel Group board
    assert postings[2].title == "Assistant Store Manager, Tweed City"
    assert normalize_city(postings[2].location_raw) == "澳大利亚"


def test_singtel_parse_plain_description():
    for p in singtel.parse(_feed()):
        assert "<" not in p.description and "&lt;" not in p.description
        assert p.description.strip()
