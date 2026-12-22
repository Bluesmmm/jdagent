import json
from pathlib import Path

from app.collectors import morganstanley
from app.collectors.morganstanley import keep
from app.normalize import normalize_city

FIXTURES = Path(__file__).parent / "fixtures"


def test_morganstanley_parse_list():
    payload = json.loads((FIXTURES / "morganstanley_list.json").read_text())
    postings = morganstanley.parse(payload)
    assert len(postings) == 3
    p = postings[0]
    assert p.source == "morganstanley" and p.external_id == "549801463463"
    assert p.title == "Applied AI Lead, Executive Director, Enterprise Technology Services"
    assert p.url == "https://morganstanley.eightfold.ai/careers/job/549801463463"
    assert p.location_raw == "Hong Kong, Hong Kong"
    assert normalize_city(p.location_raw) == "香港"
    assert p.posted_at == "2026-12-01T00:00:00+00:00"
    assert p.description == ""  # search hits carry no description
    assert p.remote is False  # workLocationOption == "onsite"


def test_morganstanley_count():
    payload = json.loads((FIXTURES / "morganstanley_list.json").read_text())
    assert morganstanley.count(payload) == 5


def test_morganstanley_keep_title_pass():
    assert keep(morganstanley.Posting(source="morganstanley", external_id="1",
                                      title="Senior KDB+/q Developer - Equities E-Trading Platform",
                                      url=None, location_raw="", description=""))
    assert keep(morganstanley.Posting(source="morganstanley", external_id="1",
                                      title="FX Option Quantitative Strategist, Associate / Vice President",
                                      url=None, location_raw="", description=""))
    # plain "Analyst" is an experienced bank title, but student programs are out
    assert keep(morganstanley.Posting(source="morganstanley", external_id="1",
                                      title="Research Division - Analyst/Associate, Equity Research Analyst",
                                      url=None, location_raw="", description="")) is False  # no tech keyword
    assert keep(morganstanley.Posting(source="morganstanley", external_id="1",
                                      title="Summer Technology Internship",
                                      url=None, location_raw="", description="")) is False
    assert keep(morganstanley.Posting(source="morganstanley", external_id="1",
                                      title="Institutional Equity Division - Administrative Assistant (Tokyo)",
                                      url=None, location_raw="", description="")) is False


def test_morganstanley_apply_detail():
    base = morganstanley.parse(
        json.loads((FIXTURES / "morganstanley_list.json").read_text()))[1]
    payload = json.loads((FIXTURES / "morganstanley_detail.json").read_text())
    p = morganstanley.apply_detail(base, payload)
    assert "<" not in p.description and "Desk Quant Strategist" in p.description
    assert "quantitative models" in p.description
    assert p.url == "https://morganstanley.eightfold.ai/careers/job/549800804080"
    assert p.location_raw == "Tokyo, Japan; Hong Kong, Hong Kong"
    assert normalize_city(p.location_raw) == "日本"  # first match wins
    assert p.external_id == base.external_id  # untouched fields survive
