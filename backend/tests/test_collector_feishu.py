import json
from pathlib import Path

from app.collectors import feishu

FIX = Path(__file__).parent / "fixtures"


def _load(name):
    return json.loads((FIX / name).read_text())


def test_parse_feishu_jobs():
    payload = _load("feishu_jobs.json")
    postings = feishu.parse(payload, host="cq6qe6bvfr6.jobs.feishu.cn")
    assert len(postings) == 3
    p = postings[0]
    assert p.source == "feishu"
    assert p.external_id == "7713923254356691251"
    assert p.title == "AI 医疗售前解决方案经理"
    assert p.location_raw == "北京"
    assert p.url == "https://cq6qe6bvfr6.jobs.feishu.cn/position/detail/7713923254356691251"
    assert p.posted_at is not None and p.posted_at.startswith("2026-")
    assert "当医院提出" in p.description and "有医疗信息化" in p.description


def test_parse_feishu_skips_campus():
    payload = _load("feishu_jobs.json")
    payload["data"]["job_post_list"][1]["recruit_type"] = {
        "id": "201",
        "name": "校园",
        "parent": {"id": "2", "name": "校招"},
    }
    postings = feishu.parse(payload, host="x.jobs.feishu.cn")
    assert len(postings) == 2


def test_parse_feishu_salary():
    payload = _load("feishu_jobs.json")
    payload["data"]["job_post_list"][0]["job_post_info"] = {
        "min_salary": 150000,
        "max_salary": 210000,
        "currency": "SGD",
    }
    [p] = [p for p in feishu.parse(payload) if p.external_id == "7713923254356691251"]
    assert p.salary_raw == "S$150,000–S$210,000/年"


def test_city_codes_and_recruit_ids():
    filters = _load("feishu_filters.json")
    assert feishu.city_codes(filters) == [  # 北京, 新加坡, 东京, 中国香港, 吉隆坡, 首尔, 悉尼
        "CT_11", "CT_163", "CT_34", "CT_159", "CT_65", "CT_134", "CT_244"
    ]
    assert feishu.social_recruit_ids(filters) == ["1"]  # 社招 / Experienced
