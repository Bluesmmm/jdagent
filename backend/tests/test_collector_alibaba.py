import json
from pathlib import Path

from app.collectors import alibaba
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def test_alibaba_parse_search_page():
    payload = json.loads((FIXTURES / "alibaba.json").read_text())
    postings = alibaba.parse(payload)
    assert len(postings) == 2
    p = postings[0]
    assert p.source == "alibaba" and p.external_id == "100065480002"
    assert p.title == "阿里控股-高级安全工程师-办公安全"
    assert p.location_raw == "北京; 杭州"
    assert normalize_city(p.location_raw) == "北京"
    assert p.url.startswith("https://talent.alibaba.com/off-campus/position-detail?positionId=100065480002")
    assert p.posted_at == "2026-12-17T12:07:52+00:00"  # publishTime (ms) to ISO
    assert p.salary_raw is None
    assert alibaba.total(payload) == 546


def test_alibaba_description_joins_duties_and_requirements():
    payload = json.loads((FIXTURES / "alibaba.json").read_text())
    p = alibaba.parse(payload)[1]  # Token Foundry 大模型平台研发工程师 (Agent Platform方向)
    assert "Agent Platform" in p.title
    assert p.description  # duties + requirements are both in the search payload
    assert p.location_raw == "北京; 杭州"
    assert normalize_city(p.location_raw) == "北京"
