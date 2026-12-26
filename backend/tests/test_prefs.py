from app.prefs import default_settings, post_filter, pre_filter, salary_cny_range, total_score, verdict_for

COMPANY = {"name": "Sea AI Lab", "company_type": "模型公司", "company_size": "100-499人"}


def job(**kw):
    base = {"source": "greenhouse", "city": "新加坡", "title": "Research Engineer", "description": "Post-training", "salary_raw": None}
    base.update(kw)
    return base


def test_salary_ranges_convert_to_cny_wan():
    assert salary_cny_range("90–150 万人民币/年（含期权）") == (90, 150)
    assert salary_cny_range("S$150k–210k/年") == (80, 111)
    assert salary_cny_range("HK$1.4M–2.1M/年") == (129, 193)
    assert salary_cny_range("$180,000 - $250,000 USD") == (130, 180)
    assert salary_cny_range("暂无公开薪资") is None
    assert salary_cny_range(None) is None


def test_pre_filter_keeps_target_city_jobs():
    assert pre_filter(job(), COMPANY, default_settings()) is None


def test_pre_filter_folds_other_cities_and_switched_off_cities():
    s = default_settings()
    assert pre_filter(job(city=None, location_raw="Boise"), COMPANY, s) == "不在目标城市"
    s["cities"]["新加坡"] = False
    assert pre_filter(job(), COMPANY, s) == "不看新加坡"


def test_pre_filter_small_teams_sources_company_types():
    s = default_settings()
    s["smallTeams"] = "hide"
    assert pre_filter(job(), {**COMPANY, "company_size": "0-20人"}, s) == "0–20 人团队"
    s = default_settings()
    s["sources"]["官网"] = False
    assert pre_filter(job(), COMPANY, s) == "停用了来源：官网"
    s = default_settings()
    s["companyTypes"]["模型公司"] = 0
    assert pre_filter(job(), COMPANY, s) == "不看这类公司"


def test_pre_filter_salary_floor_and_blocked_words():
    s = default_settings()
    s["salaryFloor"] = 100
    assert pre_filter(job(salary_raw="S$150k–210k"), COMPANY, s) is None
    assert pre_filter(job(salary_raw="S$100k–150k"), COMPANY, s) == "低于薪资下限"
    assert pre_filter(job(salary_raw=None), COMPANY, s) is None  # unknown pay stays
    s = default_settings()
    assert pre_filter(job(description="本岗位为外包派遣"), COMPANY, s) == "屏蔽词：外包派遣"


def test_manual_jobs_are_never_filtered():
    s = default_settings()
    assert pre_filter(job(source="manual", city=None), COMPANY, s) is None


def test_intern_and_campus_roles_are_dropped():
    s = default_settings()
    for title in ["Software Engineer Intern", "Research Internship 2027", "2027 Campus - ML Engineer", "Graduate Program, AI",
                  "大模型算法实习生", "2027 届校招 - 后训练", "機械学習エンジニア（インターン）", "AI 연구 인턴"]:
        assert pre_filter(job(title=title), COMPANY, s) == "实习或校招岗位", title
    for title in ["Senior Research Engineer", "International Partnerships Lead", "Internal Tools Engineer", "Staff ML Engineer"]:
        assert pre_filter(job(title=title), COMPANY, s) is None, title
    assert pre_filter(job(source="manual", title="Research Intern"), COMPANY, s) is None


def test_post_filter_directions_and_visa():
    s = default_settings()
    s["directions"]["推理与平台"] = 0
    assert post_filter({"directions": ["推理与平台"]}, job(), s) == "不看的方向"
    assert post_filter({"directions": ["推理与平台", "后训练"]}, job(), s) is None
    s = default_settings()
    s["needVisa"] = True
    assert post_filter({"directions": [], "visa": "no"}, job(), s) == "不提供签证"
    assert post_filter({"directions": [], "visa": "no"}, job(city="北京"), s) is None


def test_effective_settings_fills_settings_added_later():
    from app.prefs import effective_settings

    old = default_settings()
    del old["minScore"]  # saved before minScore existed
    old["salaryFloor"] = 60
    old["somethingRemoved"] = True
    merged = effective_settings(old)
    assert merged["minScore"] == 80 and merged["salaryFloor"] == 60 and "somethingRemoved" not in merged
    assert effective_settings(None) == default_settings()
    # An account's own lists stay as saved: nobody gets the first account's regions or directions added to theirs.
    merged = effective_settings({"cities": {"上海": True, "新加坡": True}, "directions": {"中餐主厨": 3}})
    assert merged["cities"] == {"上海": True, "新加坡": True} and merged["directions"] == {"中餐主厨": 3}
    assert merged["companyTypes"] == default_settings()["companyTypes"]  # not saved yet: the defaults
    # The source switches still merge key by key, and a salary unit nobody knows falls back to 万元/年.
    assert effective_settings({"sources": {"LinkedIn": True}})["sources"]["官网"] is True
    assert effective_settings({"salaryUnit": "XYZ"})["salaryUnit"] == "CNY-year"


def test_post_filter_minimum_score():
    s = default_settings()
    assert s["minScore"] == 80
    assert post_filter({"directions": [], "best_total": 79}, job(), s) == "低于 80 分"
    assert post_filter({"directions": [], "best_total": 80}, job(), s) is None
    assert post_filter({"directions": []}, job(), s) is None  # not scored yet
    s["minScore"] = 0
    assert post_filter({"directions": [], "best_total": 10}, job(), s) is None


def test_post_filter_never_folds_manual_jobs():
    s = default_settings()
    s["directions"]["推理与平台"] = 0
    assert post_filter({"directions": ["推理与平台"], "best_total": 20}, job(source="manual"), s) is None


def test_total_score_weights_and_preference_nudges():
    s = default_settings()
    dims = {"direction": 90, "skills": 90, "seniority": 90, "reputation": 90, "freedom": 90, "constraints": 90}
    assert total_score(dims, ["后训练"], "模型公司", "", s) == 94  # 90 + 2 (优先方向) + 2 (优先公司类型)
    assert total_score(dims, ["推理与平台"], "AI 应用", "", s) == 84  # 90 - 6 (次要的方向)
    assert total_score(dims, [], "AI 应用", "负责客服机器人和 Prompt 模板维护", s) == 90  # penalty words no longer deduct


def test_wlb_min_score_and_current_salary_clamp():
    from app.prefs import clean_input, wlb_min_score

    assert wlb_min_score("any") == 0 and wlb_min_score("mid") == 60 and wlb_min_score("good") == 75
    assert wlb_min_score(0) == 0 and wlb_min_score(72) == 72 and wlb_min_score(100) == 100
    assert clean_input({"currentSalary": 100, "salaryFloor": 120}) == {"currentSalary": 100, "salaryFloor": 120}
    assert clean_input({"currentSalary": 100, "salaryFloor": 250}) == {"currentSalary": 100, "salaryFloor": 200}
    assert clean_input({"currentSalary": 80.5, "salaryFloor": 40}) == {"currentSalary": 80.5, "salaryFloor": 40}
    assert clean_input({"currentSalary": 80.5, "salaryFloor": 200}) == {"currentSalary": 80.5, "salaryFloor": 161}
    assert clean_input({"wlbMin": 72}) == {"wlbMin": 72}
    assert clean_input({"wlbMin": "good"}) == {"wlbMin": 75}
    assert clean_input({"wlbMin": 120}) == {}


def test_verdict_thresholds():
    assert verdict_for(85) == "主投"
    assert verdict_for(84) == "可试"
    assert verdict_for(78) == "可试"
    assert verdict_for(77) == "观望"


def test_pay_is_read_however_it_is_written():
    from app.prefs import pay_cny_year

    assert pay_cny_year("500万〜1,000万円") == pay_cny_year("年収 500万円～1,000万円") == (24, 48)
    assert pay_cny_year("€170.000—€190.000 EUR") == (133, 148) and pay_cny_year("£195,000—£280,000 GBP") == (177, 255)
    assert pay_cny_year("15-25K·14薪") == (21, 35) and pay_cny_year("1.5–2.5 万元/月") == (18, 30)


def test_pay_stated_only_in_a_postings_text_is_found():
    from app.prefs import pay_stated

    assert pay_stated("About us … The annual compensation range for this role is listed below. Annual Salary: $320,000—$485,000 USD Logistics") == "$320,000–485,000/年"
    assert pay_stated("想定年収は500万〜1,000万円程度（応相談）で、勤務地は東京") == "500–1,000 万日元/年"
    bands = ("our base salary bands are: - San Francisco (and other major US cities): $130,000 - $225,000 - Singapore: USD $100,000 - $170,000 "
             "- Rest of world: USD $90,000 - $160,000")
    assert pay_stated(bands, ("新加坡", "Singapore")) == "$100,000–170,000/年" and pay_stated(bands) == "$130,000–225,000/年"
    for no in ("Competitive remuneration and $80 monthly credit, 25% off products", "We raised a $100M - $200M round last year", "薪资面议", "", None):
        assert pay_stated(no) is None


def test_the_two_company_scores():
    from app.prefs import DIM_WEIGHTS, dims_of, freedom_level

    assert abs(sum(DIM_WEIGHTS.values()) - 1) < 1e-9
    old = {"direction": 90, "skills": 80, "seniority": 70, "companyWlb": 60, "constraints": 50}
    assert dims_of(old) == {"direction": 90, "skills": 80, "seniority": 70, "reputation": 60, "freedom": 60, "constraints": 50}
    assert dims_of(old, {"reputation": 85, "freedom": None})["reputation"] == 85 and dims_of(old, {"freedom": None})["freedom"] == 60
    assert [freedom_level(n) for n in (None, 40, 59, 60, 74, 75, 95)] == [None, "warn", "warn", "mid", "mid", "good", "good"]
