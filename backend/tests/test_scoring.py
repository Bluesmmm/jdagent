import pytest

from app.llm import LLMFormatError
from app.prefs import DIRECTIONS, default_settings
from app.scoring import MAX_JD_CHARS, build_system_prompt, build_user_prompt, score_job, validate_output

RESUMES = [{"id": "cn", "lang": "中文", "text": "后训练、GRPO、推理数据合成"},
           {"id": "en", "lang": "EN", "text": "Agent harness, sandboxed evals"}]
COMPANY = {"name": "Sea AI Lab", "company_type": "模型公司", "company_size": "100-499人"}
JOB = {"title": "Post-Training Research Engineer", "location_raw": "Singapore", "description": "RLVR, GRPO", "salary_raw": None}


def model_output(**overrides):
    out = {
        "directions": ["后训练", "强化学习"],
        "level": "高级",
        "visa": "yes",
        "oneLine": "做推理模型的后训练",
        "scores": {
            "cn": {"direction": 95, "skills": 90, "seniority": 85, "reputation": 80, "freedom": 80, "constraints": 95},
            "en": {"direction": 80, "skills": 75, "seniority": 85, "reputation": 80, "freedom": 80, "constraints": 95},
        },
        "bestResume": "cn",
        "fitSummary": "方向和经历都对口，建议主投",
        "reasons": ["GRPO 经验直接命中", "新加坡可办 EP"],
    }
    out.update(overrides)
    return out


class FakeLLM:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls = []

    def chat_json(self, *, purpose, model, messages, **kw):
        self.calls.append({"purpose": purpose, "model": model, "messages": messages})
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def test_system_prompt_holds_everything_shared_across_jobs():
    s = default_settings()
    prompt = build_system_prompt(RESUMES, s)
    assert "GRPO" in prompt and "Agent harness" in prompt
    assert "后训练（优先）" in prompt and "推理与平台（次要）" in prompt
    assert JOB["title"] not in prompt  # job-specific text goes in the user message, so the prefix stays cacheable
    assert prompt == build_system_prompt(RESUMES, s)


def test_user_prompt_truncates_very_long_jds():
    long_job = {**JOB, "description": "x" * (MAX_JD_CHARS + 500)}
    prompt = build_user_prompt(long_job, COMPANY)
    assert "已截断" in prompt
    assert len(prompt) < MAX_JD_CHARS + 400


def test_validate_output_clamps_and_cleans():
    raw = model_output(
        directions=["后训练", "不存在的方向", "强化学习"],
        level="宇宙级",
        visa="maybe",
        scores={"cn": {"direction": 105, "skills": "88", "seniority": 85.6, "reputation": -3, "freedom": -3, "constraints": 95},
                "en": {"direction": 80, "skills": 75, "seniority": 85, "reputation": 80, "freedom": 80, "constraints": 95}},
    )
    out = validate_output({**raw, "companyType": "模型公司"}, ["cn", "en"], DIRECTIONS, ["模型公司", "大厂研究院"])
    assert out["scores"]["cn"] == {"direction": 100, "skills": 88, "seniority": 86, "reputation": 0, "freedom": 0, "constraints": 95}
    assert out["directions"] == ["后训练", "强化学习"] and out["company_type"] == "模型公司"
    assert out["level"] == "不确定" and out["visa"] == "unknown"
    # Directions and company types are the account's own: anything else is dropped.
    other = validate_output({**raw, "companyType": "火箭公司"}, ["cn", "en"], ["中餐主厨"], ["高端酒店"])
    assert other["directions"] == [] and other["company_type"] is None


def test_the_prompt_is_about_the_candidates_own_field():
    chef = default_settings()
    chef.update(directions={"中餐主厨": 3, "行政总厨": 2, "西餐": 0}, companyTypes={"高端酒店": 3, "连锁餐饮": 1},
                cities={"新加坡": True}, needVisa=True, homeCountry="中国")
    prompt = build_system_prompt(RESUMES, chef)
    assert "中餐主厨（优先）" in prompt and "西餐（不考虑）" in prompt and "高端酒店（优先）" in prompt
    assert "后训练（" not in prompt and "AI 研究" not in prompt  # the AI directions aren't offered (the resume may say it)
    assert "在中国以外工作需要公司担保工作签证" in prompt and "目标地区：新加坡" in prompt
    assert "directions 只能取这些值：中餐主厨、行政总厨、西餐" in prompt


@pytest.mark.parametrize("broken", [
    "not a dict",
    {"directions": []},
    model_output(scores={"cn": {"direction": 90}}),
    model_output(scores={"cn": {"direction": True, "skills": 1, "seniority": 1, "reputation": 1, "freedom": 1, "constraints": 1},
                         "en": {"direction": 1, "skills": 1, "seniority": 1, "reputation": 1, "freedom": 1, "constraints": 1}}),
])
def test_validate_output_rejects_unusable_output(broken):
    with pytest.raises(ValueError):
        validate_output(broken, ["cn", "en"])


def test_score_job_computes_totals_and_verdict_in_code():
    llm = FakeLLM(model_output())
    out = score_job(llm, job=JOB, company=COMPANY, resumes=RESUMES, settings=default_settings(), model="glm-5.3-flash")
    # cn: 0.3×95 + 0.25×90 + 0.15×85 + 0.1×80 + 0.2×95 = 90.75, +2 优先方向, +2 优先公司类型 → 95
    assert out["totals"] == {"cn": 95, "en": 86}
    assert out["best"] == "cn" and out["verdict"] == "主投"
    assert llm.calls[0]["model"] == "glm-5.3-flash" and llm.calls[0]["purpose"] == "score"


def test_score_job_retries_once_with_the_error_in_the_prompt():
    llm = FakeLLM({"scores": {}}, model_output())
    out = score_job(llm, job=JOB, company=COMPANY, resumes=RESUMES, settings=default_settings(), model="glm-5.3-flash")
    assert out["verdict"] == "主投"
    assert llm.calls[1]["purpose"] == "score-retry"
    assert "不符合要求" in llm.calls[1]["messages"][-1]["content"]


def test_score_job_retries_after_bad_json_then_gives_up():
    llm = FakeLLM(LLMFormatError("bad", "{"), LLMFormatError("bad again", "{"))
    with pytest.raises(LLMFormatError):
        score_job(llm, job=JOB, company=COMPANY, resumes=RESUMES, settings=default_settings(), model="glm-5.3-flash")
    assert len(llm.calls) == 2
