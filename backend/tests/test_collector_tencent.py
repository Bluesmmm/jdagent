import json
from datetime import date, timedelta
from pathlib import Path

import httpx

from app.collectors import known_postings, tencent
from app.normalize import normalize_city, regions_wanted
from app.places import locate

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


def job(pid, title, country, city, days_ago=1):
    day = date.today() - timedelta(days=days_ago)
    return {"PostId": pid, "RecruitPostName": title, "CountryName": country, "LocationName": city, "Responsibility": "做什么",
            "LastUpdateTime": f"{day.year}年{day.month:02d}月{day.day:02d}日", "PostURL": f"http://careers.tencent.com/jobdesc.html?postId={pid}"}


def test_tencent_is_asked_for_the_places_people_want_and_for_every_kind_of_job():
    """Until 2026-12-22 it read eight fixed places and 技术研发类 only, which leaves out 「AI、算法与大数据」."""
    asked, details = [], []
    jobs = [job("1", "混元后训练算法工程师", "中国", "北京"), job("2", "财务经理", "中国", "中国香港"),
            job("3", "游戏策划", "日本", "大阪"), job("4", "Solutions Architect", "美国", "纽约"),
            job("5", "很久以前的岗位", "中国", "北京", days_ago=40)]

    def site(request):
        path, q = request.url.path, request.url.params
        if path.endswith("GetMultiDictionary"):
            return httpx.Response(200, json={"Data": {
                "Nationality": [{"Name": n, "Code": c} for n, c in (("中国", "1"), ("美国", "2"), ("日本", "6"))],
                "WorkPlace": [{"Name": n, "Code": c} for n, c in (("北京", "2"), ("中国香港", "37"), ("大阪", "263"))]}})
        if path.endswith("ByPostId"):
            details.append(q["postId"])
            return httpx.Response(200, json={"Data": {**next(j for j in jobs if j["PostId"] == q["postId"]), "Requirement": "要什么"}})
        asked.append(dict(q))
        page = jobs[(int(q["pageIndex"]) - 1) * 2:int(q["pageIndex"]) * 2]  # this stand-in sends two at a time
        return httpx.Response(200, json={"Data": {"Count": len(jobs), "Posts": page}})

    http = httpx.Client(transport=httpx.MockTransport(site))
    with regions_wanted(["北京", "香港", "日本", "旧金山湾区"]), known_postings({"2"}):
        got = {p.external_id: p for p in tencent.fetch(http, None)}
    # 旧金山湾区 isn't one of 腾讯's places: its country is asked for, and only what lies there would be kept.
    assert [(q["countryId"], q["cityId"], q["categoryId"], q["attrId"]) for q in asked] == [("6,2", "37,2", "", "1")] * 3
    assert set(got) == {"1", "2", "3"} and details == ["1", "3"]  # known ones aren't read again
    assert got["1"].description == "做什么\n\n要什么" and got["2"].description is None
    assert [locate(got[i].location_raw) for i in "123"] == [("北京", "中国"), ("香港", "香港"), ("大阪", "日本")]
    with regions_wanted([]):
        assert tencent.fetch(http, None) == [] and len(asked) == 3
