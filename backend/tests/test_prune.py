from datetime import datetime, timedelta, timezone

import pytest

from app import db
from app.collectors import Posting
from app.pipeline import prune_old_jobs, store_postings, upsert_company

NOW = datetime.now(timezone.utc)


def days_ago(n: int) -> str:
    return (NOW - timedelta(days=n)).replace(microsecond=0).isoformat()


def posting(ext, posted_at=None, title=None):
    return Posting(source="greenhouse", external_id=ext, title=title or f"Research Engineer {ext}", url=f"https://x/{ext}",
                   location_raw="Singapore", description="RL", posted_at=posted_at)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "app.db")
    yield c
    c.close()


@pytest.fixture
def company(conn):
    cid = upsert_company(conn, {"name": "Sea AI Lab", "careers_url": "https://job-boards.greenhouse.io/sail"})
    conn.execute("INSERT INTO resumes (id, name, lang, text, placeholder, updated_at) VALUES ('cn', '中文简历', '中文', 'x', 1, 'x')")
    conn.commit()
    return dict(conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone())


def ids(conn):
    return {r["external_id"] for r in conn.execute("SELECT external_id FROM jobs")}


def test_postings_dated_over_three_weeks_back_are_not_collected(conn, company):
    counts, seen = store_postings(conn, company, [posting("fresh", days_ago(5)), posting("old", days_ago(40))])
    assert (counts["new"], counts["old"]) == (1, 1) and len(seen) == 1
    assert ids(conn) == {"fresh"}
    assert conn.execute("SELECT COUNT(*) AS n FROM postings").fetchone()["n"] == 1


def test_prune_deletes_old_jobs_but_keeps_what_you_saved(conn, company):
    store_postings(conn, company, [posting("a", days_ago(10)), posting("b", days_ago(2)), posting("c"),
                                   posting("d", days_ago(15)), posting("e", days_ago(12))])
    jid = {r["external_id"]: r["id"] for r in conn.execute("SELECT id, external_id FROM jobs")}
    # Time passes: a, d and e are now over three weeks old by their posting date, c (no date) by when we first saw it.
    conn.execute("UPDATE jobs SET posted_at = ? WHERE external_id = 'a'", (days_ago(30),))
    conn.execute("UPDATE jobs SET posted_at = ? WHERE external_id IN ('d', 'e')", (days_ago(25),))
    conn.execute("UPDATE jobs SET first_seen_at = ? WHERE external_id = 'c'", (days_ago(22),))
    conn.execute("INSERT INTO scores (job_id, resume_id, dims, total, rubric_version, model, scored_at) "
                 "VALUES (?, 'cn', '{}', 90, 'v', 'm', 'x')", (jid["a"],))
    conn.execute("INSERT INTO insights (job_id, user_id, directions, level, visa, one_line, fit_summary, reasons, best_resume_id, verdict, model, scored_at) "
                 "VALUES (?, 1, '[]', '高级', 'yes', '', '', '[]', 'cn', '主投', 'm', 'x')", (jid["a"],))
    conn.execute("INSERT INTO user_jobs (user_id, job_id, filter_reason) VALUES (1, ?, NULL)", (jid["a"],))
    conn.execute("INSERT INTO user_actions (user_id, job_id, kind, created_at) VALUES (1, ?, 'hide', 'x')", (jid["a"],))
    conn.execute("INSERT INTO user_actions (user_id, job_id, kind, created_at) VALUES (2, ?, 'bookmark', 'x')", (jid["d"],))
    conn.execute("UPDATE jobs SET source = 'manual' WHERE external_id = 'e'")
    conn.commit()

    assert prune_old_jobs(conn, dry_run=True) == {"deleted": 2, "were_on_board": 1, "dry_run": True}
    assert len(ids(conn)) == 5

    assert prune_old_jobs(conn)["deleted"] == 2
    assert ids(conn) == {"b", "d", "e"}  # d is bookmarked (by another account), e was added by hand
    for table in ("scores", "insights", "user_jobs", "user_actions"):
        assert conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE job_id = ?", (jid["a"],)).fetchone()["n"] == 0
    assert {r["external_id"] for r in conn.execute("SELECT external_id FROM expired_jobs")} == {"a", "c"}
    assert conn.execute("SELECT COUNT(*) AS n FROM postings WHERE external_id IN ('a', 'c')").fetchone()["n"] == 0


def test_deleted_jobs_stay_deleted_unless_the_site_republishes_them(conn, company):
    store_postings(conn, company, [posting("a", days_ago(1)), posting("c")])
    conn.execute("UPDATE jobs SET posted_at = ? WHERE external_id = 'a'", (days_ago(30),))
    conn.execute("UPDATE jobs SET first_seen_at = ? WHERE external_id = 'c'", (days_ago(30),))
    conn.commit()
    prune_old_jobs(conn)

    # Next day the site still lists both: the undated one stays gone, the old-dated one too.
    counts, _ = store_postings(conn, company, [posting("a", days_ago(31)), posting("c")])
    assert (counts["new"], counts["old"]) == (0, 2) and ids(conn) == set()

    # The site re-publishes "a" with a fresh date: it comes back, and is no longer remembered as deleted.
    counts, _ = store_postings(conn, company, [posting("a", days_ago(0))])
    assert counts["new"] == 1 and ids(conn) == {"a"}
    assert conn.execute("SELECT COUNT(*) AS n FROM expired_jobs WHERE external_id = 'a'").fetchone()["n"] == 0
