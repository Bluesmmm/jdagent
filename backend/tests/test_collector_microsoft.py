import json
from pathlib import Path

from app.collectors import microsoft
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def test_microsoft_parse_search_page():
    payload = json.loads((FIXTURES / "microsoft.json").read_text())
    postings = microsoft.parse(payload)
    assert len(postings) == 2
    p = postings[0]
    assert p.source == "microsoft" and p.external_id == "1970393557107250"
    assert p.title == "Software Engineer 2 - Voice Agent"
    assert p.location_raw == "China, Beijing, Beijing"
    assert normalize_city(p.location_raw) == "北京"
    assert p.url == "https://apply.careers.microsoft.com/careers/job/1970393557107250"
    assert p.posted_at == "2026-12-06T16:00:00+00:00"
    assert p.description == ""  # search hits carry no JD; apply_detail fills it
    assert p.remote is False
    assert microsoft.count(payload) == 20


def test_microsoft_apply_detail():
    payload = json.loads((FIXTURES / "microsoft.json").read_text())
    stub = microsoft.parse(payload)[0]
    detail = json.loads((FIXTURES / "microsoft_detail.json").read_text())
    p = microsoft.apply_detail(stub, detail)
    assert p.external_id == stub.external_id
    assert "<" not in p.description and "Overview" in p.description
    assert p.url == "https://apply.careers.microsoft.com/careers/job/1970393557074949"
    assert p.location_raw  # detail locations kept verbatim
    # a detail response with no JD leaves the stub untouched
    bare = microsoft.apply_detail(stub, {"data": {}})
    assert bare.description == "" and bare.url == stub.url
