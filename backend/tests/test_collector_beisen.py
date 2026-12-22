import json
from pathlib import Path

from app.collectors import beisen

FIX = Path(__file__).parent / "fixtures"


def _load(name):
    return json.loads((FIX / name).read_text())


def test_parse_beisen_jobs():
    payload = _load("beisen_jobs.json")
    postings = beisen.parse(payload, host="mthreads.zhiye.com")
    assert len(postings) == 3
    p = postings[0]
    assert p.source == "beisen"
    assert p.external_id == "639bae00-c5e3-41eb-ac86-86e9209b2e20"
    assert p.title == "定制电路设计工程师（上海/北京/西安）(J11102)"
    assert p.location_raw == "上海市; 北京市; 陕西省·西安市; 四川省·成都市"
    assert p.url == "https://mthreads.zhiye.com/socialxq?i=311203252"
    assert p.posted_at == "2026-11-18T13:15:48"
    assert "Foundation IP" in p.description and "微电子" in p.description
    assert p.salary_raw is None  # Moore Threads hides salary


def test_parse_beisen_skips_campus():
    payload = _load("beisen_jobs.json")
    payload["Data"][2]["Category"] = "校园招聘"
    postings = beisen.parse(payload, host="mthreads.zhiye.com")
    assert len(postings) == 2


def test_parse_beisen_salary():
    payload = _load("beisen_jobs.json")
    payload["Data"][1]["Salary"] = "15K-25K·14薪"
    payload["Data"][2]["Salary"] = "20K-30K"
    payload["Data"][2]["HideCash"] = True  # hidden salary must stay None
    postings = beisen.parse(payload)
    by_title = {p.title.split("(")[0]: p for p in postings}
    assert by_title["物控与仓管"].salary_raw == "15K-25K·14薪"
    assert by_title["CPU 架构工程师"].salary_raw is None
