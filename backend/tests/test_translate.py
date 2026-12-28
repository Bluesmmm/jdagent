"""Tests for on-demand non-Chinese JD detection, translation, caching, and API visibility."""
from __future__ import annotations

import time

from fastapi.testclient import TestClient

from app import api, db, translate
from app.auth import Throttle, create_user
from app.config import load_settings
from app.llm import LLMError
from app.prefs import default_settings


def _seed_job(conn, title: str, description: str, user_id: int, owner_id: int | None = None,
              company: str = "Acme", key: str = "") -> int:
    conn.execute("INSERT OR IGNORE INTO companies (name, created_at) VALUES (?, ?)",
                 (company, db.now_iso()))
    cid = conn.execute("SELECT id FROM companies WHERE name = ?", (company,)).fetchone()["id"]
    now = db.now_iso()
    dedupe = key or f"{company}-{title}-{owner_id}"
    cur = conn.execute(
        """INSERT INTO jobs (dedupe_key, company_id, source, title, location_raw, description,
                             first_seen_at, last_seen_at, content_hash, owner_id)
           VALUES (?, ?, 'greenhouse', ?, 'Singapore', ?, ?, ?, 'h1', ?)""",
        (dedupe, cid, title, description, now, now, owner_id),
    )
    job_id = cur.lastrowid
    conn.execute(
        """INSERT INTO insights (job_id, user_id, directions, level, visa, one_line, fit_summary, reasons,
                                 verdict, model, scored_at)
           VALUES (?, ?, '[]', '资深', 'yes', '测试', '测试', '[]', '主投', 'm', ?)""",
        (job_id, user_id, now),
    )
    conn.commit()
    return job_id


def test_detect_lang_handles_chinese_mixed_terms_and_foreign_scripts():
    assert translate.detect_lang("") == "zh"
    assert translate.detect_lang("负责 LLM Agent 架构设计，熟练使用 Python、PyTorch、Kubernetes、PostgreSQL。") == "zh"
    assert translate.detect_lang("AI 算法工程师（熟悉 FastAPI / React / Docker / AWS / SQL / RLHF）") == "zh"
    assert translate.detect_lang(
        "We are looking for a Senior ML Engineer to join our team in Singapore. "
        "Responsibilities: build and design distributed systems with Python."
    ) == "en"
    assert translate.detect_lang(
        "応募要件：Pythonおよび機械学習フレームワークを用いた大規模モデルの設計・開発経験（3年以上）"
    ) == "ja"
    assert translate.detect_lang(
        "주요 업무: Python과 PyTorch를 활용한 대규모 언어 모델 학습 및 서비스 최적화"
    ) == "ko"
    assert translate.detect_lang("Nous recherchons un ingénieur logiciel expérimenté pour concevoir notre architecture.") == "other"


def test_jd_endpoint_translates_caches_invalidates_and_retries(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    monkeypatch.setattr(api, "throttle", Throttle())
    translate._looking.clear()
    translate._errors.clear()

    conn = db.connect(tmp_path / "t.db")
    alice = create_user(conn, "alice", "alice-password")
    bob = create_user(conn, "bob", "bob-password")
    db.save_preferences(conn, default_settings(), "ML", alice)
    db.save_preferences(conn, default_settings(), "ML", bob)

    zh_id = _seed_job(conn, "算法工程师", "负责大模型训练与推理优化，熟悉 Python、PyTorch、CUDA。", alice, key="zh-1")
    en_desc = (
        "About the role\nWe are looking for a Senior ML Engineer to build evaluation pipelines and train models "
        "with our research team in Singapore."
    )
    en_id = _seed_job(conn, "Senior ML Engineer", en_desc, alice, key="en-1")
    priv_id = _seed_job(conn, "Private Role", en_desc, bob, owner_id=bob, company="SecretCo", key="priv-1")

    calls = []

    def fake_translate(llm, settings, text, src_lang):
        calls.append((src_lang, text))
        return "职位简介\n我们正在新加坡招募高级机器学习工程师，与研究团队共同构建评测流水线并训练模型。", "glm-5.4"

    monkeypatch.setattr(translate, "translate_text", fake_translate)

    client = TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": "alice", "password": "alice-password"}).status_code == 200

    # Other account's private job returns 404.
    assert client.get(f"/api/jobs/{priv_id}/jd").status_code == 404

    # Chinese JD with English tech terms skips translation.
    zh = client.get(f"/api/jobs/{zh_id}/jd").json()
    assert zh["lang"] == "zh" and zh["needsTranslation"] is False and zh["translated"] == ""
    assert calls == []

    # Non-Chinese JD does NOT auto-translate on plain GET; requires explicit start=1.
    idle = client.get(f"/api/jobs/{en_id}/jd").json()
    assert idle["needsTranslation"] is True and idle["lang"] == "en"
    assert idle["translated"] == "" and idle["looking"] is False and idle["error"] == ""
    assert calls == []

    # Clicking 翻译 triggers start=1 background translation and caches the result.
    first = client.get(f"/api/jobs/{en_id}/jd?start=1").json()
    assert first["needsTranslation"] is True and first["lang"] == "en"
    for _ in range(50):
        st = client.get(f"/api/jobs/{en_id}/jd").json()
        if st["translated"]:
            break
        time.sleep(0.05)
    assert st["translated"].startswith("职位简介") and st["looking"] is False and st["error"] == ""
    assert len(calls) == 1

    # Second read hits SQLite cache without invoking the model again.
    again = client.get(f"/api/jobs/job-{en_id}/jd").json()
    assert again["translated"] == st["translated"] and len(calls) == 1

    # Changing description invalidates cache via content hash; plain GET stays untranslated until start=1.
    new_desc = en_desc + "\nRequirements: 5+ years experience with Python and distributed systems."
    conn.execute("UPDATE jobs SET description = ? WHERE id = ?", (new_desc, en_id))
    conn.commit()
    stale = client.get(f"/api/jobs/{en_id}/jd").json()
    assert stale["translated"] == "" and stale["looking"] is False and len(calls) == 1
    client.get(f"/api/jobs/{en_id}/jd?start=1")
    for _ in range(50):
        st2 = client.get(f"/api/jobs/{en_id}/jd").json()
        if st2["looking"] is False and len(calls) == 2:
            break
        time.sleep(0.05)
    assert len(calls) == 2 and st2["translated"].startswith("职位简介")

    # Failure records error and stops auto-retrying until retry=1 is passed.
    ja_id = _seed_job(conn, "機械学習エンジニア", "応募要件：Pythonおよび大規模言語モデルの開発経験がある方。", alice, key="ja-1")

    def fail_translate(llm, settings, text, src_lang):
        raise LLMError("boom")

    monkeypatch.setattr(translate, "translate_text", fail_translate)
    client.get(f"/api/jobs/{ja_id}/jd?start=1")
    for _ in range(50):
        st_err = client.get(f"/api/jobs/{ja_id}/jd").json()
        if st_err["error"]:
            break
        time.sleep(0.05)
    assert st_err["error"] and st_err["looking"] is False

    monkeypatch.setattr(translate, "translate_text", fake_translate)
    retried = client.get(f"/api/jobs/{ja_id}/jd?retry=1").json()
    assert retried["error"] == ""
    for _ in range(50):
        st_ok = client.get(f"/api/jobs/{ja_id}/jd").json()
        if st_ok["translated"]:
            break
        time.sleep(0.05)
    assert st_ok["translated"].startswith("职位简介") and st_ok["lang"] == "ja"

    # Unconfigured platform key returns a clear error instead of hanging when start=1.
    ko_id = _seed_job(conn, "ML Engineer", "주요 업무: Python과 PyTorch를 활용한 모델 학습 및 최적화", alice, key="ko-1")
    monkeypatch.delenv("GLM_API_KEY", raising=False)
    monkeypatch.delenv("GLM_API_KEY_FILE", raising=False)
    st_nokey = client.get(f"/api/jobs/{ko_id}/jd?start=1").json()
    assert st_nokey["looking"] is False and "未配置" in st_nokey["error"]

    # Deleting owning account removes its job_translations rows.
    from app.auth import delete_account
    assert translate.start(load_settings(), priv_id, en_desc) is False  # unconfigured key
    conn.execute(
        "INSERT INTO job_translations (job_id, content_hash, src_lang, text_zh, model, translated_at) VALUES (?, 'h', 'en', '译文', 'm', ?)",
        (priv_id, db.now_iso()),
    )
    conn.commit()
    assert delete_account(conn, bob) is True
    assert conn.execute("SELECT 1 FROM job_translations WHERE job_id = ?", (priv_id,)).fetchone() is None
    conn.close()


def test_translate_text_chunks_long_jds_without_truncation(monkeypatch):
    monkeypatch.delenv("GLM_API_KEY", raising=False)
    settings = load_settings()

    paras = [f"Paragraph {i}: " + ("We build reliable distributed ML systems. " * 40) for i in range(15)]
    single_huge = "HugeBlock: " + ("Evaluate frontier models thoroughly. " * 140)
    tail_marker = "TAIL_BENEFITS_MARKER_2026"
    long_text = "\n\n".join(paras + [single_huge, f"Benefits: {tail_marker}"])
    assert len(long_text) > 25000

    seen: list[tuple[int, str]] = []

    class ChunkLLM:
        def chat_json(self, *, purpose, model, messages, reasoning_effort="low", max_tokens=4096):
            user_msg = messages[-1]["content"]
            seen.append((max_tokens, user_msg))
            body = user_msg.split("：\n\n", 1)[1]
            return {"translation": f"[ZH]{body}"}

    out, model = translate.translate_text(ChunkLLM(), settings, long_text, "en")
    assert model == settings.analysis_model
    assert len(seen) > 1
    assert all(tok == 8192 for tok, _ in seen)
    assert "已截断" not in out
    assert "Paragraph 0:" in out
    assert "HugeBlock:" in out
    assert tail_marker in out
    # Confirm chunking did not drop any paragraph boundary or content.
    assert out.count("Paragraph ") == 15
    assert "第 1/" in seen[0][1] and f"第 {len(seen)}/{len(seen)}" in seen[-1][1]
