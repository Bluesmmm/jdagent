import json
from pathlib import Path

from app.collectors import sea
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def _list_payload():
    return json.loads((FIXTURES / "sea_list.json").read_text())


def test_parse_locations():
    meta = json.loads((FIXTURES / "sea_meta.json").read_text())
    locations = sea.parse_locations(meta)
    assert locations[25] == "Singapore, Singapore"
    assert locations[15] == "Tokyo, Japan"
    assert locations[27] == "Seoul, South Korea"
    assert locations[17] == "Kuala Lumpur, Malaysia"
    assert normalize_city(locations[25]) == "新加坡"
    assert normalize_city(locations[2]) is None  # São Paulo is outside the target regions


def _locations():
    return sea.parse_locations(json.loads((FIXTURES / "sea_meta.json").read_text()))


def test_parse_default_board():
    postings = sea.parse(_list_payload(), _locations())
    assert len(postings) == 3  # the "(2027 Graduate)" title is campus and dropped
    p = postings[0]
    assert p.source == "sea"
    assert p.external_id == "J02134406"
    assert p.title == "AI Researcher - Content Video Generation (Pre-training)"
    assert p.url == "https://career.sea.com/position/J02134406"
    assert p.location_raw == "Singapore, Singapore"
    assert normalize_city(p.location_raw) == "新加坡"
    assert "<" not in p.description and "AI department" in p.description
    assert "Requirements" in p.description or "Master" in p.description  # duties + requirements joined
    assert p.salary_raw is None and p.posted_at is None  # not exposed by this API
    assert normalize_city(postings[1].location_raw) == "日本"   # Tokyo
    assert normalize_city(postings[2].location_raw) == "韩国"   # Seoul


def test_parse_shopee_board_urls():
    postings = sea.parse(_list_payload(), _locations(), board="shopee")
    assert postings[0].url == "https://careers.shopee.sg/job-detail/133305/"


def test_parse_without_locations():
    postings = sea.parse(_list_payload(), _locations())
    assert all(p.location_raw for p in postings)  # with the map every city resolves
    bare = sea.parse({"data": {"job_list": _list_payload()["data"]["job_list"][:1]}})
    assert bare[0].location_raw == ""  # API alone only carries numeric city ids


def test_total_count():
    assert sea.total_count(_list_payload()) == 646
