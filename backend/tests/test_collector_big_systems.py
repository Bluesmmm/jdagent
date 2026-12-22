"""Hiring systems many big employers run on: Oracle Recruiting Cloud (Hilton, Marriott), SuccessFactors (classic feeds
like The Peninsula's, career-site-builder sites like Singapore Airlines' and EY's), Phenom (DHL, Disney). Fixtures are
real responses, trimmed."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.collectors import detect_ats, known_postings, oracle, phenom, successfactors
from app.collectors.sniff import from_html
from app.normalize import regions_wanted

FIX = Path(__file__).parent / "fixtures"
HILTON = "efet.fa.us2.oraclecloud.com|CX_1"
TODAY = datetime.now(timezone.utc).date().isoformat()


def fresh(payload: dict) -> dict:
    """The fixture with today's posting dates: jobs over three weeks old aren't read at all."""
    text = json.dumps(payload)
    text = re.sub(r'"(PostedDate|postedDate)": "\d{4}-\d{2}-\d{2}', lambda m: f'"{m.group(1)}": "{TODAY}', text)
    return json.loads(text)


def test_detect_the_shared_systems_from_their_addresses():
    assert detect_ats("https://efet.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/jobs") == ("oracle", HILTON)
    assert detect_ats("https://career10.successfactors.com/career?company=hshmanagem&site=&lang=en_GB") == \
        ("successfactors", "career10.successfactors.com|hshmanagem")
    assert detect_ats("https://boards.greenhouse.io/embed/job_board/js?for=mandarinoriental") == ("greenhouse", "mandarinoriental")


def test_oracle_lists_jobs_then_reads_new_ones():
    stubs = oracle.parse(json.loads((FIX / "oracle_list.json").read_text()), HILTON)
    first = stubs[0]
    assert first.title.startswith("Director of Operations - DoubleTree by Hilton Singapore")
    assert first.location_raw == "Singapore" and first.description is None and first.posted_at == "2026-12-18"
    assert first.url == "https://efet.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/235933"
    assert oracle.total(json.loads((FIX / "oracle_list.json").read_text())) == 117
    full = oracle.parse_detail(json.loads((FIX / "oracle_detail.json").read_text()), first)
    assert "Robertson Quay" in full.description and len(full.description) > 1000 and "<" not in full.description


def oracle_site(requests):
    listing = fresh(json.loads((FIX / "oracle_list.json").read_text()))
    detail = json.loads((FIX / "oracle_detail.json").read_text())

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/recruitingCEJobRequisitionDetails"):
            return httpx.Response(200, json=detail)
        finder = request.url.params["finder"]
        if 'location="Singapore"' in finder and "offset=0" in finder:
            return httpx.Response(200, json={"items": [{**listing["items"][0], "TotalJobsCount": 3}]})
        everywhere = {"items": [{"TotalJobsCount": 4308, "requisitionList": [
            {"Id": "9", "Title": "Cook", "PrimaryLocation": "Guanacaste, Costa Rica", "PostedDate": "2026-12-19"}]}]}
        return httpx.Response(200, json=everywhere)  # a country the site doesn't know: the whole board
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_oracle_asks_about_wanted_countries_and_reads_only_new_jobs(monkeypatch):
    monkeypatch.setattr(oracle, "SLEEP", 0)
    requests = []
    with regions_wanted({"新加坡", "东京"}), known_postings({"235933"}):
        found = oracle.fetch(oracle_site(requests), HILTON)
    asked = [r.url.params["finder"] for r in requests if "finder" in r.url.params and "findReqs" in r.url.params["finder"]]
    assert any('location="Singapore"' in f for f in asked) and any('location="Japan"' in f for f in asked)
    assert all("Costa Rica" not in p.location_raw for p in found)  # Japan wasn't known to the site: nothing taken
    known = [p for p in found if p.external_id == "235933"]
    assert known and known[0].description is None  # already on the board: not read again
    details = [r for r in requests if r.url.path.endswith("Details")]
    assert len(details) == len(found) - 1


def test_successfactors_classic_feed_finds_places_in_the_text():
    jobs = successfactors.parse_feed((FIX / "sf_classic.xml").read_text(), "career10.successfactors.com|hshmanagem")
    by_title = {p.title: p for p in jobs}
    paris = by_title["Assistant  Guest Relations Manager"]
    assert paris.location_raw == "Paris, France" and paris.posted_at == "2026-08-12"
    assert paris.external_id == "hshmanagem:" + paris.url.rsplit("=", 1)[1]
    assert "career_ns=job_listing&career_job_req_id=" in paris.url
    assert by_title["Accounts Payable Analyst"].location_raw == "Manila, Philippines"
    assert all(p.description and "<" not in p.description for p in jobs)


def test_successfactors_career_sites_list_pages_and_job_pages():
    rows, total = successfactors.parse_results((FIX / "rmk_sia_search.html").read_text(), "careers.singaporeair.com")
    assert total == 87 and len(rows) == 10
    first = rows[0]
    assert first.external_id == "careers.singaporeair.com:55877944" and first.location_raw == "Singapore"
    assert first.posted_at == "2026-12-01" and first.url.startswith("https://careers.singaporeair.com/sia/job/")
    job = successfactors.parse_job((FIX / "rmk_sia_job.html").read_text(), first)
    assert job.description.startswith("Job Description") and job.description.endswith("travel at short notice.")
    ey, ey_total = successfactors.parse_results((FIX / "rmk_ey_search.html").read_text(), "careers.ey.com")
    assert ey_total == 191 and len(ey) == 25 and ey[0].location_raw == "Singapore"  # "SG, 048583"
    ey_job = successfactors.parse_job((FIX / "rmk_ey_job.html").read_text(), ey[0])
    assert ey_job.posted_at.startswith("2026-12-05") and "EY" in ey_job.description and len(ey_job.description) > 2000


def test_phenom_searches_the_sites_own_country_names_and_reads_new_jobs(monkeypatch):
    monkeypatch.setattr(phenom, "SLEEP", 0)
    search = fresh(json.loads((FIX / "phenom_search.json").read_text()))
    detail = json.loads((FIX / "phenom_detail.json").read_text())
    stubs, total = phenom.parse(search, "careers.dhl.com|global|en_global")
    assert total == 64 and stubs[0].location_raw == "Singapore" and stubs[0].description is None
    assert stubs[0].url == f"https://careers.dhl.com/global/en/job/{stubs[0].external_id}"
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if body["ddoKey"] == "jobDetail":
            return httpx.Response(200, json=detail)
        if body["size"] == 1:
            return httpx.Response(200, json={"refineSearch": {"totalHits": 7805, "data": {"jobs": [], "aggregations": [
                {"field": "country", "value": {"Singapore": 64, "Korea, Republic of": 3, "Germany": 900}}]}}})
        return httpx.Response(200, json=search if body["selected_fields"]["country"] == ["Singapore"] else
                              {"refineSearch": {"totalHits": 0, "data": {"jobs": []}}})
    with regions_wanted({"新加坡", "首尔"}):
        found = phenom.fetch(httpx.Client(transport=httpx.MockTransport(handler)), "careers.dhl.com|global|en_global")
    asked = [b["selected_fields"].get("country") for b in bodies if b["ddoKey"] == "refineSearch" and b["size"] > 1]
    assert {tuple(a) for a in asked} == {("Singapore",), ("Korea, Republic of",)}  # the site's names; not Germany
    assert len(asked) == 3  # Singapore's second page brought nothing new: no third
    assert len(found) == 3 and all(p.description for p in found)
    assert "DHL" in found[0].description


def test_a_careers_page_tells_which_system_it_runs_on():
    hilton = '<a href="https://efet.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/jobs">Jobs</a>'
    assert from_html(hilton, "https://jobs.hilton.com/") == ("oracle", HILTON)
    peninsula = 'href="https://career10.successfactors.com/career?company=hshmanagem&amp;site=&amp;lang=en_GB"'
    assert from_html(peninsula, "https://www.hshgroup.com/en/careers") == ("successfactors", "career10.successfactors.com|hshmanagem")
    ey = '<script src="https://rmkcdn.successfactors.com/x.js"></script><form action="/search/?q="></form>'
    assert from_html(ey, "https://careers.ey.com/") == ("successfactors", "rmk|careers.ey.com")
    dhl = '<script>phApp.ddo = {"siteConfig": {"country":"global","locale":"en_global","refNum":"DPDHGLOBAL"}};</script>'
    assert from_html(dhl, "https://careers.dhl.com/global/en") == ("phenom", "careers.dhl.com|global|en_global")
    taiwan = '<script>phApp.ddo = {"country":"apac","locale":"tw_apac","locales":[{"locale":"en_global"}]};</script>'
    assert from_html(taiwan, "https://careers.dhl.com/apac/tw") == ("phenom", "careers.dhl.com|global|en_global")
    uob = '<a href="https://uobgroup.wd3.myworkdayjobs.com/UOB_Careers">Openings</a>'
    assert from_html(uob, "https://www.uob.com.sg/careers/index.page") == ("workday", "uobgroup|wd3|UOB_Careers")
    mo = '<script src="https://boards.greenhouse.io/embed/job_board/js?for=mandarinoriental"></script>'
    assert from_html(mo, "https://careers.mandarinoriental.com/jobs/search") == ("greenhouse", "mandarinoriental")
    # A company's own big site isn't read off someone else's page; a plain page tells nothing.
    assert from_html('<a href="https://jobs.apple.com/en-sg/search">Apple</a>', "https://example.com/careers") is None
    assert from_html("<p>Send your CV to us</p>", "https://smallbistro.example/careers") is None


def test_known_jobs_stay_on_the_board_without_being_read_again(tmp_path):
    from app import db
    from app.collectors import Posting
    from app.pipeline import store_postings, upsert_company

    conn = db.connect(tmp_path / "k.db")
    cid = upsert_company(conn, {"name": "Hilton", "ats": "oracle", "ats_slug": HILTON})
    company = {"id": cid, "name": "Hilton"}
    full = Posting(source="oracle", external_id="1", title="Chef", url="u", location_raw="Singapore", description="Cook well")
    with regions_wanted({"新加坡"}):
        store_postings(conn, company, [full])
        conn.execute("UPDATE jobs SET status = 'closed'")
        counts, seen = store_postings(conn, company, [Posting(source="oracle", external_id="1", title="Chef", url="u",
                                                              location_raw="Singapore", description=None),
                                                      Posting(source="oracle", external_id="2", title="New", url="u",
                                                              location_raw="Singapore", description=None)])
    row = conn.execute("SELECT status, description FROM jobs WHERE external_id = '1'").fetchone()
    assert counts["unchanged"] == 1 and len(seen) == 1 and tuple(row) == ("open", "Cook well")
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1  # a job never read isn't stored


def test_following_a_big_employer_finds_its_hiring_system(tmp_path):
    """关注 Hilton: the search finds its careers page among job boards; the page tells it runs on Oracle."""
    from app import db, following
    from app.auth import create_user

    class Finder:
        def __init__(self):
            self.asked = []

        def web_search(self, query):
            return [{"url": "https://www.linkedin.com/company/hilton/jobs", "title": "Hilton Jobs | LinkedIn"},
                    {"url": "https://www.hilton.com/en/corporate/", "title": "Hilton corporate"},
                    {"url": "https://jobs.hilton.com/us/en", "title": "Hilton Careers"}]

        def resolve_board(self, name, careers_url, guess=True):
            self.asked.append((careers_url, guess))
            return ("oracle", HILTON) if careers_url == "https://jobs.hilton.com/us/en" else None

    conn = db.connect(tmp_path / "h.db")
    uid = create_user(conn, "chef", "chef-password")
    following.follow(conn, uid, ["Hilton"])
    finder = Finder()
    assert following.resolve(conn, finder)["found"] == ["Hilton"]
    assert finder.asked == [("https://jobs.hilton.com/us/en", False)]  # LinkedIn skipped; the corporate page isn't a careers page
    row = conn.execute("SELECT ats, ats_slug, origin, active FROM companies WHERE name = 'Hilton'").fetchone()
    assert tuple(row) == ("oracle", HILTON, "followed", 1)
    assert following.followed(conn, uid)[0]["status"] == "reading"
