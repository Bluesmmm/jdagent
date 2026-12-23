"""From a company's own site to its hiring system (app/collectors/sniff.py), and a first look at what is open there
without opening every job (collectors.listing_only)."""
import json
from pathlib import Path

import httpx
import pytest

from app.collectors import feishu, listing_only, smartrecruiters, workable, workday
from app.collectors.sniff import careers_links, from_html, from_site
from app.normalize import regions_wanted

FIXTURES = Path(__file__).parent / "fixtures"
FEISHU_PAGE = '<html><script src="https://lf-package-cn.feishucdn.com/obj/atsx-throne/hire-fe-prod/portal/saas-career/a.js"></script></html>'


def site(pages, seen=None):
    def handle(request):
        url = str(request.url)
        if seen is not None:
            seen.append(url)
        page = pages.get(url.rstrip("/"))
        return httpx.Response(200, text=page) if page is not None else httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handle))


@pytest.mark.parametrize("home, inner, found, careers", [
    # 加入我们 leads to the company's own domain, which is 飞书招聘 underneath
    ('<a href="/about">关于</a><a href="https://jobs.acme.cn/index"><span>加入我们</span></a>', {"https://jobs.acme.cn/index": FEISHU_PAGE},
     ("feishu", "jobs.acme.cn"), "https://jobs.acme.cn/index"),
    # the address of a hiring system is enough
    ('<a href="https://jobs.ashbyhq.com/acme">We are hiring</a>', {}, ("ashby", "acme"), "https://acme.ai"),
    # one page further
    ('<a href="/careers">Careers</a>', {"https://acme.ai/careers": '<a href="https://jobs.lever.co/acme">See openings</a>'},
     ("lever", "acme"), "https://acme.ai/careers"),
    # a careers page the board can't read is still the page to show
    ('<a href="/news/careers-day.pdf">x</a><a href="/recruit">採用情報</a>', {"https://acme.ai/recruit": "<p>募集職種</p>"}, None, "https://acme.ai/recruit"),
    ("<p>Nothing about jobs</p>", {}, None, "https://acme.ai"),
])
def test_a_companys_own_site_leads_to_its_hiring_system(home, inner, found, careers):
    assert from_site(site({"https://acme.ai": home, **inner}), "https://acme.ai") == (found, careers)


def test_a_site_that_does_not_answer_leads_nowhere():
    assert from_site(site({}), "https://acme.ai") == (None, None) == from_site(site({}), None)


def test_the_likeliest_careers_link_comes_first_and_only_a_few_are_followed():
    html = "".join(f'<a href="/join/{i}">{i}</a>' for i in range(9)) + '<a href="/people/careers">Careers</a><a href="mailto:jobs@acme.ai">jobs</a>'
    links = careers_links(html, "https://acme.ai/")
    assert links[0] == "https://acme.ai/people/careers" and len(links) == 4


def test_feishu_on_a_companys_own_domain_is_recognised():
    assert from_html(FEISHU_PAGE, "https://jobs.kunlun.com/index") == ("feishu", "jobs.kunlun.com")


def test_feishu_is_asked_as_a_browser_and_a_first_look_stops_early():
    """Its job search answers 405 to anything that isn't a browser."""
    filters = json.loads((FIXTURES / "feishu_filters.json").read_text())
    job = json.loads((FIXTURES / "feishu_jobs.json").read_text())["data"]["job_post_list"][0]
    asked = []

    def handle(request):
        if "Mozilla" not in request.headers["user-agent"]:
            return httpx.Response(405)
        if request.method == "GET":
            return httpx.Response(200, json=filters)
        asked.append(json.loads(request.content)["offset"])
        return httpx.Response(200, json={"data": {"job_post_list": [job] * feishu.PAGE_SIZE}})

    http = httpx.Client(transport=httpx.MockTransport(handle), headers={"User-Agent": "job-board-collector/0.1"})
    feishu.SLEEP, before = 0, feishu.SLEEP
    try:
        with regions_wanted(["北京"]), listing_only():
            assert len(feishu.fetch(http, "jobs.acme.cn")) == feishu.LISTING_PAGES * feishu.PAGE_SIZE
    finally:
        feishu.SLEEP = before
    assert len(asked) == feishu.LISTING_PAGES


def test_a_first_look_lists_jobs_without_opening_them(monkeypatch):
    for module in (workday, workable, smartrecruiters):
        for name in ("DETAIL_SLEEP", "LIST_SLEEP"):
            monkeypatch.setattr(module, name, 0, raising=False)
    seen = []

    def handle(request):
        url = str(request.url)
        seen.append(url)
        if "smartrecruiters" in url:
            return httpx.Response(200, json=json.loads((FIXTURES / "smartrecruiters_list.json").read_text()) if "offset=0" in url else {"content": []})
        if "workable" in url:
            return httpx.Response(200, json=json.loads((FIXTURES / "workable_list.json").read_text()))
        body = json.loads(request.content)
        return httpx.Response(200, json=json.loads((FIXTURES / "workday_list.json").read_text()) if not body["offset"] else {"jobPostings": []})

    http = httpx.Client(transport=httpx.MockTransport(handle))
    with regions_wanted(["新加坡", "日本", "北京", "香港", "韩国", "澳大利亚", "马来西亚", "新西兰"]), listing_only():
        for module, slug in ((smartrecruiters, "DeliveryHero"), (workable, "acme"), (workday, "nvidia|wd5|NVIDIAExternalCareerSite")):
            before = len(seen)
            postings = module.fetch(http, slug)
            assert all(p.title for p in postings)
            assert not [u for u in seen[before:] if any(p.external_id and u.rstrip("/").endswith(p.external_id) for p in postings)], module.__name__


def test_a_careers_page_stays_the_careers_page():
    """On 2026-12-23 「招聘页面」 opened a privacy notice, two blogs and a subsidiary's page."""
    pages = {"/": '<a href="/blog/careers/">Careers blog</a><a href="/jobs/privacy-notice">Job application privacy</a><a href="/careers">Careers</a>',
             "/careers": '<a href="https://sub.example/recruit/">Our subsidiary is recruiting</a><a href="/careers/blog">Careers</a>'}
    http = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, text=pages[r.url.path]) if r.url.host == "big.example" and r.url.path in pages else httpx.Response(404)))
    assert from_site(http, "https://big.example/") == (None, "https://big.example/careers")
    assert from_site(http, "https://big.example/careers") == (None, "https://big.example/careers")
