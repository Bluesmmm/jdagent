import json
from pathlib import Path

from app.collectors import workday
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"
SLUG = "nvidia|wd5|NVIDIAExternalCareerSite"


def _list_payload():
    return json.loads((FIXTURES / "workday_list.json").read_text())


def test_workday_parse_list():
    postings = workday.parse(_list_payload(), SLUG)
    assert len(postings) == 4
    p = postings[0]
    assert p.source == "workday"
    assert p.external_id == "/job/Hong-Kong-STP/Sales-Operation-Specialist_JR2031252"
    assert p.url == (
        "https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite"
        "/job/Hong-Kong-STP/Sales-Operation-Specialist_JR2031252"
    )
    assert p.title == "Sales Operation Specialist"
    assert p.location_raw == "Hong Kong, STP" and normalize_city(p.location_raw) == "香港"
    assert p.description == ""  # the list response carries no description
    assert workday.parse(_list_payload())[0].url is None  # slug is optional


def test_workday_select_location_facets():
    param, ids = workday.select_location_facets(_list_payload())
    # nested inside locationMainGroup; site-level "locations" facet wins over countries
    assert param == "locations"
    assert 2 <= len(ids) <= 5
    assert workday.select_location_facets({}) is None
    assert workday.select_location_facets({"facets": [{"facetParameter": "jobFamilyGroup"}]}) is None


def test_workday_facets_cover_all_target_regions():
    sites = [{"facetParameter": "locations", "values": [
        {"descriptor": d, "id": d.replace(" ", "_")} for d in (
            "US, CA, Santa Clara", "China, Beijing", "Singapore, Singapore-Suntec Tower",
            "Japan, Tokyo", "Korea, Seoul", "Malaysia, Penang", "Australia, Sydney",
            "New Zealand, Auckland", "Taiwan, Taipei",
        )]}]
    param, ids = workday.select_location_facets({"facets": sites})
    assert param == "locations"
    assert sorted(ids) == sorted(["China,_Beijing", "Singapore,_Singapore-Suntec_Tower", "Japan,_Tokyo",
                                  "Korea,_Seoul", "Malaysia,_Penang", "Australia,_Sydney", "New_Zealand,_Auckland"])


def test_workday_parse_detail():
    stubs = {p.location_raw: p for p in workday.parse(_list_payload(), SLUG)}
    details = json.loads((FIXTURES / "workday_detail.json").read_text())

    bj = workday.parse_detail(details["Beijing"], stubs["China, Beijing"])
    assert bj.title == "Software Engineer Intern - NVEX, 2027"
    assert bj.location_raw == "China, Beijing" and normalize_city(bj.location_raw) == "北京"
    assert "<" not in bj.description and "NVIDIA" in bj.description
    assert bj.posted_at == "2026-10-23"  # startDate is the only ISO date Workday gives
    assert bj.url.startswith("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/China-Beijing/")
    assert bj.remote is False

    sg = workday.parse_detail(details["Singapore"], stubs["Singapore, Pasir Panjang"])
    assert normalize_city(sg.location_raw) == "新加坡"
    assert sg.posted_at == "2026-12-09"
    assert sg.external_id == stubs["Singapore, Pasir Panjang"].external_id
