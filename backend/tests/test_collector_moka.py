import json
from pathlib import Path

from app.collectors import moka

FIX = Path(__file__).parent / "fixtures"


def _load(name):
    return json.loads((FIX / name).read_text())


def test_parse_moka_jobs():
    payload = _load("moka_jobs.json")
    postings = moka.parse(payload, base_url="https://app.mokahr.com/apply/moonshot/148506")
    assert len(postings) == 3
    p = postings[0]
    assert p.source == "moka"
    assert p.external_id == "e68dfcba-b80c-42bc-bfe5-94fbd01d59d8"
    assert p.title == "IDC 机房商务经理（算力方向）"
    assert p.location_raw == "北京市"
    assert p.url == "https://app.mokahr.com/apply/moonshot/148506#/job/e68dfcba-b80c-42bc-bfe5-94fbd01d59d8"
    assert p.posted_at == "2026-12-14T22:14:39"
    assert "<p>" not in p.description and "IDC 机房资源寻源" in p.description
    assert p.salary_raw is None


def test_parse_moka_skips_campus():
    payload = _load("moka_jobs.json")
    payload["data"]["jobs"][1]["showIsCampus"] = True
    postings = moka.parse(payload)
    assert len(postings) == 2
    assert postings[0].external_id != payload["data"]["jobs"][1]["id"]


def test_decode_encrypted_response():
    body = _load("moka_encrypted.json")
    assert "necromancer" in body
    payload = moka.decode_response(body, iv="de7c21ed8d6f50fe")
    assert payload["code"] == 0
    assert payload["data"]["jobStats"]["total"] == 117
    assert payload["data"]["jobs"][0]["title"] == "IDC 机房商务经理（算力方向）"


def test_target_location_ids():
    payload = _load("moka_filters.json")
    assert moka.target_location_ids(payload) == [610836, 630593]  # 北京市, 新加坡
