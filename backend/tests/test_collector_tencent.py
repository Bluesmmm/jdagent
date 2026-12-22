import json
from pathlib import Path

from app.collectors import tencent
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def test_tencent_parse_search_page():
    payload = json.loads((FIXTURES / "tencent.json").read_text())
    postings = tencent.parse(payload)
    assert len(postings) == 2
    p = postings[0]
    assert p.source == "tencent" and p.external_id == "2110680848117448704"
    assert p.title == "腾讯云市场营销经理"
    assert p.location_raw == "中国, 北京"
    assert normalize_city(p.location_raw) == "北京"
    assert p.url == "http://careers.tencent.com/jobdesc.html?postId=2110680848117448704"
    assert p.posted_at == "2026-12-17"  # parsed from "2026年12月17日"
    assert p.description == ""  # list hits carry duties only; apply_detail fills it
    assert tencent.total(payload) == 177


def test_tencent_apply_detail():
    payload = json.loads((FIXTURES / "tencent.json").read_text())
    stub = tencent.parse(payload)[0]
    detail = json.loads((FIXTURES / "tencent_detail.json").read_text())
    p = tencent.apply_detail(stub, detail)
    assert p.external_id == stub.external_id
    assert p.title == stub.title and p.url == stub.url
    assert "制定市场策略" in p.description  # Responsibility (duties)
    assert "海外学习和实习经历" in p.description  # Requirement block appended
    assert p.description.index("制定市场策略") < p.description.index("海外学习和实习经历")
    assert p.posted_at == "2026-12-17"


def test_tencent_iso_date_variants():
    assert tencent._iso_date("2026年1月5日") == "2026-01-05"
    assert tencent._iso_date("") is None
    assert tencent._iso_date("not a date") is None
