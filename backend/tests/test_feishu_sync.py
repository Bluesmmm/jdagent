import json

import pytest

from app import db
from app.feishu_sync import job_row, load_mappings, push_jobs, sync_companies
from app.pipeline import store_postings
from tests.test_pipeline import posting
from tests.test_scoring import FakeLLM, model_output


class FakeBase:
    def __init__(self, rows):
        self.rows = [{"record_id": f"r{i}", "fields": f} for i, f in enumerate(rows)]
        self.created = []

    def records(self, table_id):
        return list(self.rows)

    def create_records(self, table_id, rows):
        self.created += rows
        self.rows += [{"record_id": "new", "fields": r} for r in rows]
        return rows


MAPPINGS = {
    "openai": {"name": "OpenAI", "careers_url": "https://jobs.ashbyhq.com/openai", "ats": "ashby", "slug": "openai",
               "company_type": "模型公司", "company_size": "1000人或以上"},
    "sakana ai": {"name": "Sakana AI", "ats": "unsupported", "notes": "plain HTML page"},
}


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "f.db")
    yield c
    c.close()


def test_load_mappings_merges_seed_files(tmp_path):
    (tmp_path / "mapping_a.json").write_text(json.dumps([{"name": "OpenAI", "ats": "ashby", "slug": "x"}]), encoding="utf-8")
    (tmp_path / "mapping_b.json").write_text(json.dumps([{"name": "openai", "ats": "ashby", "slug": "openai"}]), encoding="utf-8")
    assert load_mappings(tmp_path)["openai"]["slug"] == "openai"


def test_sync_companies_uses_the_table_as_source_of_truth(conn):
    base = FakeBase([
        {"公司名称": [{"type": "text", "text": "OpenAI"}]},
        {"公司名称": "Sakana AI", "公司规模": "100-499人"},
        {"公司名称": "OpenAI", "岗位名称": "Applied AI Engineer"},  # an application row, same company
    ])
    conn.execute("INSERT INTO companies (name, origin, ats, active, created_at) VALUES ('Old Co', 'list', 'lever', 1, 'x')")
    conn.commit()
    result = sync_companies(conn, base, "tbl", MAPPINGS)
    assert result == {"listed": 2, "active": 2, "unmapped": ["Sakana AI"]}
    rows = {r["name"]: dict(r) for r in conn.execute("SELECT * FROM companies")}
    assert rows["OpenAI"]["ats"] == "ashby" and rows["OpenAI"]["ats_slug"] == "openai"
    assert rows["Sakana AI"]["ats"] == "unmapped" and rows["Sakana AI"]["company_size"] == "100-499人"
    assert rows["Old Co"]["active"] == 0


def test_push_jobs_writes_new_rows_once(conn):
    base = FakeBase([{"公司名称": "OpenAI"}])
    sync_companies(conn, base, "tbl", MAPPINGS)
    company = dict(conn.execute("SELECT * FROM companies WHERE name = 'OpenAI'").fetchone())
    conn.execute("INSERT INTO resumes (id, name, lang, text, placeholder, updated_at) VALUES ('cn','a','中文','x',1,'x'), ('en','b','EN','y',1,'x')")
    conn.commit()
    store_postings(conn, company, [posting("1", title="Applied AI Engineer", loc="Tokyo, Japan")])
    from app.pipeline import score_pending
    from app.prefs import default_settings

    score_pending(conn, FakeLLM(model_output()), default_settings(), "glm-5.3-flash")
    job_id = conn.execute("SELECT id FROM jobs").fetchone()["id"]

    assert push_jobs(conn, base, "tbl", [job_id]) == {"created": 1, "skipped": 0}
    row = base.created[0]
    assert row["公司名称"] == "OpenAI" and row["岗位名称"] == "Applied AI Engineer"
    assert row["国家地区"] == "日本" and row["公司规模"] == "1000人或以上" and row["行业"] == "互联网"
    assert row["投递链接"] == "https://x/1" and row["岗位要求"].startswith("【匹配判断】")
    assert "当前状态" not in row
    # Pushing again doesn't duplicate.
    assert push_jobs(conn, base, "tbl", [job_id]) == {"created": 0, "skipped": 1}


def test_job_row_leaves_out_values_the_table_does_not_offer(conn):
    fake = {"company_name": "X", "title": "T", "apply_url": None, "city": None, "company_size": "规模待核实",
            "company_type": "金融量化", "fit_summary": "", "description": "y" * 3000}
    row = job_row(fake)
    assert "国家地区" not in row and "公司规模" not in row and row["行业"] == "金融"
    assert len(row["岗位要求"]) <= 1502
