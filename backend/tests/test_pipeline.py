import json

import pytest

from app import db
from app.collectors import Posting
from app.pipeline import add_manual, close_missing, refresh_filters, score_pending, store_postings, upsert_company
from app.prefs import default_settings
from tests.test_scoring import FakeLLM, model_output


@pytest.fixture
def setup(tmp_path):
    conn = db.connect(tmp_path / "app.db")
    cid = upsert_company(conn, {"name": "Sea AI Lab", "company_type": "模型公司", "company_size": "100-499人",
                                "careers_url": "https://job-boards.greenhouse.io/sail"})
    company = dict(conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone())
    conn.execute("""INSERT INTO resumes (id, name, lang, text, placeholder, updated_at)
                    VALUES ('cn', '中文简历', '中文', '后训练', 1, 'x'), ('en', 'EN resume', 'EN', 'harness', 1, 'x')""")
    conn.commit()
    yield conn, company
    conn.close()


def posting(ext, title="Research Engineer", loc="Singapore", desc="RL"):
    return Posting(source="greenhouse", external_id=ext, title=title, url=f"https://x/{ext}", location_raw=loc, description=desc)


def job_row(conn, ext, user_id=1):
    """A job with one account's view of it (why it's folded away, what was scored)."""
    return conn.execute(
        """SELECT j.id, j.title, j.city, j.country, j.status, j.source, j.description, j.external_id, j.content_hash, j.owner_id,
                  u.filter_reason, u.scored_hash
           FROM jobs j LEFT JOIN user_jobs u ON u.job_id = j.id AND u.user_id = ? WHERE j.external_id = ?""",
        (user_id, ext)).fetchone()


def test_upsert_company_detects_the_ats(setup):
    conn, company = setup
    assert (company["ats"], company["ats_slug"]) == ("greenhouse", "sail")


def test_store_postings_new_updated_unchanged_duplicate_closed(setup):
    conn, company = setup
    counts, _ = store_postings(conn, company, [posting("1"), posting("2", title="Infra Engineer", loc="San Francisco")])
    assert counts["new"] == 2
    # Every job is placed, wanted or not: the city when one is named, and its country.
    assert (job_row(conn, "1")["city"], job_row(conn, "1")["country"]) == ("新加坡", "新加坡")
    assert (job_row(conn, "2")["city"], job_row(conn, "2")["country"]) == ("旧金山湾区", "美国")

    counts, _ = store_postings(conn, company, [posting("1", desc="RL v2"), posting("2", title="Infra Engineer", loc="San Francisco")])
    assert (counts["updated"], counts["unchanged"]) == (1, 1)
    assert job_row(conn, "1")["description"] == "RL v2"

    # Same title and city under a new id is the same job, and job 2 has disappeared from the board.
    counts, seen = store_postings(conn, company, [posting("3")])
    assert counts["duplicate"] == 1
    assert close_missing(conn, company["id"], "greenhouse", seen) == 1
    assert job_row(conn, "2")["status"] == "closed" and job_row(conn, "1")["status"] == "open"
    assert job_row(conn, "3") is None
    # Each distinct content version is kept as a raw snapshot.
    assert conn.execute("SELECT COUNT(*) AS n FROM postings").fetchone()["n"] == 4


def test_refresh_filters_folds_jobs_outside_target_cities(setup):
    conn, company = setup
    store_postings(conn, company, [posting("1"), posting("2", title="Infra Engineer", loc="San Francisco")])
    counts = refresh_filters(conn, default_settings())
    assert counts == {"保留": 1, "不在目标城市": 1}
    assert job_row(conn, "2")["filter_reason"] == "不在目标城市"


def test_score_pending_scores_visible_jobs_once(setup):
    conn, company = setup
    store_postings(conn, company, [posting("1"), posting("2", title="Infra Engineer", loc="San Francisco")])
    llm = FakeLLM(model_output(scores={
        "cn": {"direction": 95, "skills": 90, "seniority": 85, "reputation": 80, "freedom": 80, "constraints": 95},
        "en": {"direction": 80, "skills": 75, "seniority": 85, "reputation": 80, "freedom": 80, "constraints": 95},
    }))
    summary = score_pending(conn, llm, default_settings(), "glm-5.3-flash")
    assert summary == {"candidates": 1, "scored": 1, "failed": []}
    job = job_row(conn, "1")
    totals = {r["resume_id"]: r["total"] for r in conn.execute("SELECT * FROM scores WHERE job_id = ?", (job["id"],))}
    assert totals == {"cn": 95, "en": 86}
    insight = conn.execute("SELECT * FROM insights WHERE job_id = ? AND user_id = 1", (job["id"],)).fetchone()
    assert insight["verdict"] == "主投" and insight["best_resume_id"] == "cn"
    assert json.loads(insight["directions"]) == ["后训练", "强化学习"]

    # Nothing changed, so nothing is scored again.
    assert score_pending(conn, FakeLLM(), default_settings(), "glm-5.3-flash")["candidates"] == 0

    # A changed JD is scored again.
    store_postings(conn, company, [posting("1", desc="RL, now with evals")])
    assert score_pending(conn, FakeLLM(model_output()), default_settings(), "glm-5.3-flash")["scored"] == 1


def test_scoring_can_fold_away_a_job_by_direction(setup):
    conn, company = setup
    store_postings(conn, company, [posting("1")])
    settings = default_settings()
    settings["directions"]["推理与平台"] = 0
    score_pending(conn, FakeLLM(model_output(directions=["推理与平台"])), settings, "glm-5.3-flash")
    assert job_row(conn, "1")["filter_reason"] == "不看的方向"
    # Preferences change back: the job reappears without being scored again.
    assert refresh_filters(conn, default_settings()) == {"保留": 1}


def test_failed_scores_are_reported_and_retried_next_time(setup):
    conn, company = setup
    store_postings(conn, company, [posting("1")])
    summary = score_pending(conn, FakeLLM({"broken": True}, {"still": "broken"}), default_settings(), "glm-5.3-flash")
    assert summary["scored"] == 0 and len(summary["failed"]) == 1
    assert job_row(conn, "1")["scored_hash"] is None
    assert score_pending(conn, FakeLLM(model_output()), default_settings(), "glm-5.3-flash")["scored"] == 1


def test_when_the_prompt_changes_the_board_and_the_near_misses_are_scored_again(setup, monkeypatch):
    """Scoring only the board's again took 4 of 10 jobs off it on 2026-12-23, and could never have added one."""
    from app import pipeline

    conn, company = setup
    dims = lambda n: {k: {"direction": n, "skills": n, "seniority": n, "reputation": n, "freedom": n, "constraints": n} for k in ("cn", "en")}  # noqa: E731
    said = {"1": 90, "2": 70, "3": 40}  # on the board; just under 80; far from it
    for ext, n in said.items():
        store_postings(conn, company, [posting(ext, title=f"Researcher {ext}")])
        score_pending(conn, FakeLLM(model_output(scores=dims(n), fitSummary="可以投，挺对口")), default_settings(), "m")
    assert [job_row(conn, e)["filter_reason"] for e in said] == [None, "低于 80 分", "低于 80 分"]
    pending = lambda s=default_settings(): pipeline.pending_count(conn, s, 1)  # noqa: E731
    assert pending() == 0
    monkeypatch.setattr(pipeline, "RUBRIC_VERSION", "next")
    assert pending() == 2
    better = model_output(scores=dims(88), fitSummary="建议投递：岗位方向与您的经历高度契合")
    llm = FakeLLM(better, better)
    assert score_pending(conn, llm, default_settings(), "m")["scored"] == 2 and len(llm.calls) == 2
    assert [job_row(conn, e)["filter_reason"] for e in said] == [None, None, "低于 80 分"]  # one more than before
    words = [r["fit_summary"] for r in conn.execute("SELECT fit_summary FROM insights ORDER BY job_id")]
    assert words == ["建议投递：岗位方向与您的经历高度契合"] * 2 + ["可以投，挺对口"]
    assert pending() == 0  # once
    lower = {**default_settings(), "minScore": 50}
    refresh_filters(conn, lower)
    assert pending(lower) == 1  # it is a near miss now


def test_jobs_below_the_minimum_score_are_folded_away(setup):
    conn, company = setup
    store_postings(conn, company, [posting("1")])
    weak = {"direction": 60, "skills": 60, "seniority": 70, "reputation": 80, "freedom": 80, "constraints": 90}
    score_pending(conn, FakeLLM(model_output(scores={"cn": weak, "en": weak})), default_settings(), "glm-5.3-flash")
    assert job_row(conn, "1")["filter_reason"] == "低于 80 分"
    # Lowering the bar brings it back without calling the model again.
    settings = default_settings()
    settings["minScore"] = 60
    assert refresh_filters(conn, settings) == {"保留": 1}


def test_preference_weights_rerank_without_rescoring(setup):
    conn, company = setup
    store_postings(conn, company, [posting("1")])
    score_pending(conn, FakeLLM(model_output()), default_settings(), "glm-5.3-flash")
    job_id = job_row(conn, "1")["id"]
    assert conn.execute("SELECT total FROM scores WHERE job_id=? AND resume_id='cn'", (job_id,)).fetchone()["total"] == 95
    settings = default_settings()
    settings["directions"]["后训练"] = 1  # 优先 → 次要
    settings["directions"]["强化学习"] = 1
    settings["companyTypes"]["模型公司"] = 2
    refresh_filters(conn, settings)
    # 90.75 base, -6 because every direction is now 次要, no company-type bonus → 85 (still 主投 under >= 85)
    assert conn.execute("SELECT total FROM scores WHERE job_id=? AND resume_id='cn'", (job_id,)).fetchone()["total"] == 85
    assert conn.execute("SELECT verdict FROM insights WHERE job_id=? AND user_id = 1", (job_id,)).fetchone()["verdict"] == "主投"


def test_manual_jobs_are_kept_whatever_the_preferences(setup):
    conn, _ = setup
    job_id = add_manual(conn, company="DeepSeek", title="Post-Training Engineer", city=None, url=None, description="RL")
    settings = default_settings()
    settings["cities"] = {"北京": False, "新加坡": False, "香港": False}
    refresh_filters(conn, settings)
    row = conn.execute("""SELECT j.source, u.filter_reason FROM jobs j JOIN user_jobs u ON u.job_id = j.id AND u.user_id = 1
                          WHERE j.id = ?""", (job_id,)).fetchone()
    assert row["filter_reason"] is None and row["source"] == "manual"
    # Someone else's board doesn't show it.
    refresh_filters(conn, default_settings(), user_id=2)
    other = conn.execute("SELECT filter_reason FROM user_jobs WHERE user_id = 2 AND job_id = ?", (job_id,)).fetchone()
    assert other["filter_reason"] == "别人的岗位"


def test_parallel_scoring_saves_every_job(setup):
    import threading

    conn, company = setup
    store_postings(conn, company, [posting(str(i), title=f"Research Engineer {i}") for i in range(10)])

    class ThreadSafeLLM:
        def __init__(self):
            self.lock, self.threads, self.calls = threading.Lock(), set(), 0

        def chat_json(self, **kw):
            import time

            with self.lock:
                self.threads.add(threading.get_ident())
                self.calls += 1
            time.sleep(0.01)  # like a real call, so the work spreads over several threads
            return model_output()

    llm = ThreadSafeLLM()
    summary = score_pending(conn, llm, default_settings(), "glm-5.3-flash", workers=4)
    assert summary == {"candidates": 10, "scored": 10, "failed": []}
    assert conn.execute("SELECT COUNT(*) AS n FROM insights WHERE user_id = 1").fetchone()["n"] == 10
    assert len(llm.threads) > 1 and threading.get_ident() not in llm.threads


def test_a_company_can_have_several_boards(tmp_path, monkeypatch):
    import httpx

    from app import collectors
    from app.pipeline import collect

    conn = db.connect(tmp_path / "multi.db")
    upsert_company(conn, {"name": "Sony", "careers_url": "", "ats": "greenhouse",
                          "ats_slug": "sonyglobal|wd1|SonyGlobalCareers;sonyglobal|wd1|SonyJapanCareers"})
    asked = []

    class FakeModule:
        @staticmethod
        def fetch(http, slug):
            asked.append(slug)
            return [posting(f"{slug}-1", title=f"Engineer {slug}", loc="Tokyo, Japan")]

    monkeypatch.setattr("app.pipeline.get_collector", lambda ats: FakeModule)
    summary = collect(conn, httpx.Client())
    assert asked == ["sonyglobal|wd1|SonyGlobalCareers", "sonyglobal|wd1|SonyJapanCareers"]
    assert summary["Sony"]["new"] == 2


def test_pay_stated_in_the_text_is_kept_with_the_job_and_scores_nothing_again(setup):
    from app.pipeline import pay_again

    conn, company = setup
    jobs = [posting("1", desc="RL research. Annual Salary: $320,000 — $485,000 USD"), posting("2", title="Other", desc="RL research")]
    kept = lambda: [tuple(r) for r in conn.execute("SELECT salary_raw, content_hash FROM jobs ORDER BY external_id")]  # noqa: E731
    store_postings(conn, company, jobs)
    first = kept()
    assert [pay for pay, _ in first] == ["$320,000–485,000/年", None]
    conn.execute("UPDATE jobs SET salary_raw = NULL")  # stored before the text was read
    assert pay_again(conn) == 1 and pay_again(conn) == 0 and kept() == first
    assert store_postings(conn, company, jobs)[0]["unchanged"] == 2
