import pytest

from app import db
from app.importer import external_id, find_company, import_items
from app.pipeline import upsert_company
from app.prefs import default_settings
from tests.test_scoring import FakeLLM, model_output

PAGE = """首页 职位 公司 APP
大模型后训练算法工程师 40-70K·16薪 北京·海淀区 3-5年 博士
职位描述
岗位职责：1. 负责大模型的 SFT、RLHF、GRPO 等后训练方法研究与落地；2. 搭建评测体系。
任职要求：熟悉 PyTorch 与分布式训练，有顶会论文优先。
北京智谱华章科技有限公司
看过该职位的人还看了：前端开发工程师 15-25K"""

EXTRACTED = {"company": "北京智谱华章科技有限公司", "title": "大模型后训练算法工程师", "city": "北京·海淀区",
             "salary": "40-70K·16薪", "jd_start": "岗位职责：1. 负责大模型", "jd_end": "有顶会论文优先。"}
URL = "https://www.zhipin.com/job_detail/7c8a1b2c3dXB92t.html?lid=abc&securityId=xyz"


def boss_on():
    settings = default_settings()
    settings["sources"]["BOSS直聘"] = True
    return settings


def linkedin_on():
    settings = default_settings()
    settings["sources"]["LinkedIn"] = True
    return settings


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "app.db")
    upsert_company(c, {"name": "智谱 AI", "short_name": "智谱", "company_type": "模型公司", "ats": "moka", "ats_slug": "zhipu"})
    c.execute("""INSERT INTO resumes (id, name, lang, text, placeholder, updated_at)
                 VALUES ('cn', '中文简历', '中文', '后训练', 1, 'x'), ('en', 'EN resume', 'EN', 'harness', 1, 'x')""")
    c.commit()
    yield c
    c.close()


def test_a_whole_pasted_page_becomes_a_scored_job_under_the_company_you_track(conn):
    llm = FakeLLM(EXTRACTED, model_output())
    out = import_items(conn, llm, [{"source": "boss", "url": URL, "text": PAGE}], settings=boss_on(),
                       model="glm-5.3-flash")
    assert (out["new"], out["failed"], out["score"]["scored"]) == (1, [], 1)
    job = conn.execute("SELECT j.*, c.short_name FROM jobs j JOIN companies c ON c.id = j.company_id").fetchone()
    assert (job["short_name"], job["source"], job["city"], job["salary_raw"]) == ("智谱", "boss", "北京", "40-70K·16薪")
    assert job["description"].startswith("岗位职责") and job["description"].endswith("有顶会论文优先。")
    assert "前端开发" not in job["description"]  # recommended jobs further down the page are cut off
    assert job["filter_reason"] is None

    # The same job read again (another tracking link) is recognised, not added twice, and not re-scored.
    again = import_items(conn, FakeLLM(EXTRACTED), [{"source": "boss", "url": URL.split("?")[0] + "?ka=search", "text": PAGE}],
                         settings=boss_on(), model="glm-5.3-flash")
    assert (again["new"], again["existing"], again["score"]["scored"]) == (0, 1, 0)


def test_items_that_already_name_company_and_title_skip_the_reading_step(conn):
    llm = FakeLLM(model_output())
    out = import_items(conn, llm, [{"source": "linkedin", "url": "https://www.linkedin.com/jobs/view/4012345678/",
                                    "company": "Sakana AI", "title": "Research Engineer", "city": "Tokyo",
                                    "text": "Post-training research for LLMs."}],
                       settings=linkedin_on(), model="glm-5.3-flash")
    assert out["new"] == 1 and len(llm.calls) == 1 and llm.calls[0]["purpose"] != "extract"
    row = conn.execute("SELECT j.city, j.country, c.origin FROM jobs j JOIN companies c ON c.id = j.company_id").fetchone()
    assert (row["city"], row["origin"]) == ("东京", "discovered")  # a company outside your list shows as 新发现
    assert row["country"] == "日本"


def test_pages_the_model_cannot_read_are_reported_not_stored(conn):
    llm = FakeLLM({"company": "", "title": ""})
    out = import_items(conn, llm, [{"source": "maimai", "url": "https://maimai.cn/job/detail?jid=1", "text": "登录后查看"},
                                   {"source": "maimai", "text": ""}],
                       settings=default_settings(), model="glm-5.3-flash")
    assert out["new"] == 0 and len(out["failed"]) == 2 and out["score"] is None
    assert conn.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0


def test_job_ids_from_links_ignore_tracking_but_keep_the_job():
    same = [external_id("boss", URL, "c", "t"), external_id("boss", URL.split("?")[0], "c", "t")]
    assert same[0] == same[1]
    assert external_id("maimai", "https://maimai.cn/job/detail?jid=1&from=feed", "c", "t") != \
        external_id("maimai", "https://maimai.cn/job/detail?jid=2", "c", "t")
    assert external_id("linkedin", "https://www.linkedin.com/jobs/view/research-engineer-at-x-4012345678/", "c", "t") == \
        external_id("linkedin", "https://www.linkedin.com/jobs/search/?currentJobId=4012345678&keywords=llm", "c", "t")


def test_company_names_match_either_way_round(conn):
    assert find_company(conn, "智谱")["short_name"] == "智谱"
    assert find_company(conn, "北京智谱华章科技有限公司")["short_name"] == "智谱"
    assert find_company(conn, "AI Lab")["origin"] == "discovered"  # short Latin names must match whole


def test_the_description_is_found_even_when_the_model_copies_whitespace_or_punctuation_differently():
    from app.importer import _jd_slice

    page = "导航 首页\n职位描述\n岗位职责：\n1. 负责大模型的 SFT、RLHF 研究；\n任职要求：熟悉 PyTorch，有顶会论文优先。\n看过该职位的人还看了 前端"
    cut = _jd_slice(page, "岗位职责: 1.负责大模型的 S", "有顶会论文优先.")
    assert cut.startswith("岗位职责") and cut.endswith("优先。") and "前端" not in cut
    assert _jd_slice(page, "完全不存在的开头文字", "优先。") == page  # nothing matches: keep the whole page


def test_long_pasted_jd_over_15000_chars_is_preserved(conn):
    tail = "IMPORTER_LONG_TAIL_2026"
    body = "岗位职责：负责大模型训练、评测与推理优化。\n" + ("详细要求与职责说明。Build scalable ML systems. " * 600) + tail
    long_page = f"导航\n{body}\n看过该职位的人还看了：前端开发"
    assert 20000 < len(long_page) < 60000
    extracted = {
        "company": "北京智谱华章科技有限公司",
        "title": "长 JD 测试岗位",
        "city": "北京",
        "salary": "",
        "jd_start": "岗位职责：负责大模型训练、评测",
        "jd_end": tail,
    }
    out = import_items(conn, FakeLLM(extracted, model_output()),
                       [{"source": "boss", "url": "https://www.zhipin.com/job_detail/longjd123.html", "text": long_page}],
                       settings=boss_on(), model="glm-5.3-flash")
    assert out["new"] == 1 and out["failed"] == []
    desc = conn.execute("SELECT description FROM jobs WHERE title = '长 JD 测试岗位'").fetchone()["description"]
    assert len(desc) > 20000 and desc.endswith(tail) and "前端开发" not in desc
