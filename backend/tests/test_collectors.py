from app.collectors import ashby, detect_ats, greenhouse, lever


def test_detect_ats():
    assert detect_ats("https://job-boards.greenhouse.io/anthropic") == ("greenhouse", "anthropic")
    assert detect_ats("https://boards.greenhouse.io/embed/job_board?for=deepmind") == ("greenhouse", "deepmind")
    assert detect_ats("https://jobs.lever.co/mistral/abc-123") == ("lever", "mistral")
    assert detect_ats("https://jobs.ashbyhq.com/openai") == ("ashby", "openai")
    assert detect_ats("https://careers.example.com/jobs") == ("generic", None)
    assert detect_ats(None) == ("generic", None)


def test_detect_big_company_sites():
    assert detect_ats("https://jobs.careers.microsoft.com/global/en/search?lc=Beijing") == ("microsoft", None)
    assert detect_ats("https://apply.careers.microsoft.com/careers?domain=microsoft.com") == ("microsoft", None)
    assert detect_ats("https://careers.tencent.com/search.html") == ("tencent", None)
    assert detect_ats("https://talent.alibaba.com/off-campus/position-list") == ("alibaba", None)


def test_detect_more_hiring_systems():
    assert detect_ats("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite") == ("workday", "nvidia|wd5|NVIDIAExternalCareerSite")
    assert detect_ats("https://intel.wd1.myworkdayjobs.com/External") == ("workday", "intel|wd1|External")
    assert detect_ats("https://nxp.myworkdayjobs.com/careers") == ("workday", "nxp||careers")
    assert detect_ats("https://careers.smartrecruiters.com/BoschGroup") == ("smartrecruiters", "BoschGroup")
    assert detect_ats("https://apply.workable.com/qcp-group/") == ("workable", "qcp-group")
    assert detect_ats("https://apply.workable.com/j/ABC123") == ("generic", None)
    assert detect_ats("https://csa-sg.workable.com") == ("workable", "csa-sg")
    assert detect_ats("https://nodeworthy.recruitee.com/o/ml-engineer") == ("recruitee", "nodeworthy")
    assert detect_ats("https://app.mokahr.com/social-recruitment/moonshot/148506#/jobs") == ("moka", "moonshot|148506")
    assert detect_ats("https://vrfi1sk8a0.jobs.feishu.cn/index") == ("feishu", "vrfi1sk8a0.jobs.feishu.cn")
    assert detect_ats("https://jobs.bytedance.com/experienced/position") == ("feishu", "jobs.bytedance.com")
    assert detect_ats("https://mthreads.zhiye.com/social/jobs") == ("beisen", "mthreads")
    assert detect_ats("https://herp.careers/v1/recho") == ("herp", "recho")


def test_detect_company_sites_added_later():
    assert detect_ats("https://careers.shopee.sg/jobs") == ("sea", "shopee")
    assert detect_ats("https://career.sea.com/positions") == ("sea", "sea")
    assert detect_ats("https://jobs.apple.com/en-sg/search") == ("apple", None)
    assert detect_ats("https://www.amazon.jobs/en/search") == ("amazon", None)
    assert detect_ats("https://www.google.com/about/careers/applications/jobs/results") == ("google", None)
    assert detect_ats("https://careers.kakao.com/jobs") == ("kakao", None)
    assert detect_ats("https://www.janestreet.com/join-jane-street/open-roles/") == ("janestreet", None)


def test_every_registered_collector_imports():
    from app.collectors import _MODULES, get_collector

    for name in _MODULES:
        module = get_collector(name)
        assert callable(module.parse) and callable(module.fetch), name
    assert get_collector("nope") is None


def test_greenhouse_parse():
    payload = {"jobs": [{
        "id": 4012345,
        "title": " Research Engineer, Post-Training ",
        "absolute_url": "https://job-boards.greenhouse.io/x/jobs/4012345",
        "location": {"name": "Singapore"},
        "offices": [{"name": "Singapore"}, {"name": "Tokyo"}],
        "content": "&lt;p&gt;Build RL pipelines&lt;/p&gt;",
        "first_published": "2026-12-10T08:00:00-05:00",
        "updated_at": "2026-12-15T08:00:00-05:00",
    }]}
    [p] = greenhouse.parse(payload)
    assert p.source == "greenhouse" and p.external_id == "4012345"
    assert p.title == "Research Engineer, Post-Training"
    assert p.location_raw == "Singapore; Tokyo"
    assert p.description == "Build RL pipelines"
    assert p.posted_at == "2026-12-10T08:00:00-05:00"
    assert p.remote is False


def test_lever_parse():
    payload = [{
        "id": "abc-123",
        "text": "Applied Scientist",
        "categories": {"location": "Singapore", "allLocations": ["Singapore", "Paris"]},
        "descriptionPlain": "We train models.",
        "lists": [{"text": "Requirements", "content": "<li>RL</li><li>PyTorch</li>"}],
        "additionalPlain": "Visa sponsorship available.",
        "hostedUrl": "https://jobs.lever.co/x/abc-123",
        "createdAt": 1765843200000,
        "workplaceType": "onsite",
        "salaryRange": {"currency": "SGD", "interval": "per-year-salary", "min": 150000, "max": 210000},
    }]
    [p] = lever.parse(payload)
    assert p.external_id == "abc-123" and p.title == "Applied Scientist"
    assert p.location_raw == "Singapore; Paris"
    assert "Requirements" in p.description and "PyTorch" in p.description and "Visa sponsorship" in p.description
    assert p.salary_raw == "S$150,000–S$210,000/年"
    assert p.posted_at.startswith("2025-12-16T")


def test_lever_ignores_non_annual_salary():
    payload = [{"id": "h1", "text": "Intern", "categories": {}, "salaryRange": {"currency": "SGD", "interval": "per-hour-wage", "min": 30, "max": 40}}]
    [p] = lever.parse(payload)
    assert p.salary_raw is None


def test_ashby_parse_skips_unlisted():
    payload = {"jobs": [
        {"id": "u1", "title": "Member of Technical Staff", "location": "Singapore",
         "secondaryLocations": [{"location": "Hong Kong"}], "isListed": True, "isRemote": False,
         "jobUrl": "https://jobs.ashbyhq.com/x/u1", "descriptionPlain": "Agents and evals.",
         "publishedAt": "2026-12-01T00:00:00Z",
         "compensation": {"scrapeableCompensationSalarySummary": "S$200K – S$300K"}},
        {"id": "u2", "title": "Hidden role", "isListed": False, "location": "Singapore"},
    ]}
    [p] = ashby.parse(payload)
    assert p.external_id == "u1"
    assert p.location_raw == "Singapore; Hong Kong"
    assert p.salary_raw == "S$200K – S$300K"
    assert p.description == "Agents and evals."
