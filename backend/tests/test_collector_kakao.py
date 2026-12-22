import json
from pathlib import Path

from app.collectors import kakao
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def _payload() -> dict:
    return json.loads((FIXTURES / "kakao_list.json").read_text())


def test_kakao_parse_maps_all_jobs():
    postings = kakao.parse(_payload())
    assert len(postings) == 3  # parse() maps everything; filtering is fetch()'s job
    by_id = {p.external_id: p for p in postings}
    p = by_id["P-14616"]
    assert p.source == "kakao"
    assert p.title == "서비스보안 담당자 (경력)"
    assert p.url == "https://careers.kakao.com/jobs/P-14616"
    assert p.location_raw == "Pangyo"
    assert normalize_city(p.location_raw) == "韩国"
    assert p.posted_at == "2026-12-16T14:27:28"
    assert p.remote is False
    assert p.salary_raw is None


def test_kakao_description_is_plain_text_duties_and_requirements():
    p = {x.external_id: x for x in kakao.parse(_payload())}["P-14616"]
    assert "<" not in p.description and "br" not in p.description
    assert "보안 진단 자동화" in p.description          # duties (workContentDesc)
    assert "보안 취약점 진단 경력 3년 이상" in p.description  # requirements (qualification)
    assert "서류전형" not in p.description               # process text is not included


def test_kakao_experienced_filter():
    payload = _payload()
    types = {j["realId"]: j["employeeTypeNameEn"] for j in payload["jobList"]}
    titles = {j["realId"]: j["jobOfferTitle"] for j in payload["jobList"]}
    assert kakao.is_experienced(titles["P-14616"], types["P-14616"]) is True   # (경력)
    assert kakao.is_experienced(titles["P-14581"], types["P-14581"]) is True   # (신입/경력) mixed post
    assert kakao.is_experienced(titles["P-14593"], types["P-14593"]) is False  # Intern + _인턴
    assert kakao.is_experienced("Research Engineer (신입)", "Full Time") is False  # campus-only
    assert kakao.is_experienced("Software Engineer (경력)", None) is True


def test_kakao_pagination_metadata():
    payload = _payload()
    assert kakao.total_pages(payload) == 1
    assert kakao.total_pages({"totalPage": "4"}) == 4
    assert kakao.total_pages({}) == 1
