"""Scoring prompt, output validation, and the final score. The model rates six dimensions per resume; the total and the
verdict are computed in code so they stay stable and explainable. 公司风评 and 自由度 are the model's guess only until the
company has been looked into (research.py): what was found then counts instead."""
from __future__ import annotations

import json

from .llm import GLMClient, LLMFormatError
from .prefs import DIM_KEYS, dims_of, total_score, verdict_for

# Raise it when the prompt changes what people read: jobs on a board, and near misses, with an older one are scored again
# at the next scoring (pipeline.to_score). v2, 2026-12-23: the reasons are written in formal Chinese. v3, the same day:
# 公司/WLB became 公司风评 and 自由度.
RUBRIC_VERSION = "v3"
LEVELS = ["初级", "中级", "高级", "专家", "不确定"]
VISA_VALUES = ["yes", "no", "unknown"]
WEIGHT_LABEL = {3: "优先", 2: "可接受", 1: "次要", 0: "不考虑"}
MAX_JD_CHARS = 30000


def own_lists(settings: dict) -> tuple[list[str], list[str]]:
    """The account's own directions and company types (不考虑 ones too: named, they can be told apart)."""
    return list(settings.get("directions") or {}), list(settings.get("companyTypes") or {})


def build_system_prompt(resumes: list[dict], settings: dict, profile: dict | None = None) -> str:
    """Everything that is the same for every job, so the provider can cache it. The candidate's own directions,
    company types and regions come from their settings: the board isn't tied to one profession."""
    cities = "、".join(c for c, on in settings["cities"].items() if on) or "不限"
    dirs, types = own_lists(settings)
    directions = "、".join(f"{d}（{WEIGHT_LABEL.get(settings['directions'][d], '可接受')}）" for d in dirs) or "（没有写，按求职画像判断）"
    kinds = "、".join(f"{t}（{WEIGHT_LABEL.get(settings['companyTypes'][t], '可接受')}）" for t in types) or "（没有写）"
    home = settings.get("homeCountry") or "中国"
    visa = f"在{home}以外工作需要公司担保工作签证" if settings.get("needVisa") else "不需要签证担保"
    resume_blocks = "\n\n".join(f"### 简历 {r['id']}（{r['lang']}）\n{r['text'].strip()}" for r in resumes)
    about = ""
    if profile and (profile.get("summary") or profile.get("concerns") or profile.get("keywords")):
        lines = []
        if profile.get("summary"):
            lines.append(f"- 求职画像：{profile['summary']}")
        if profile.get("keywords"):
            lines.append(f"- 想找的岗位关键词：{'、'.join(profile['keywords'])}")
        if profile.get("concerns"):
            lines.append(f"- 最在意：{'、'.join(profile['concerns'])}（打 reputation、freedom 和 constraints 时考虑进去）")
        about = "\n## 候选人自己说的\n" + "\n".join(lines) + "\n"
    schema = {
        "directions": ["从目标方向里选 1–3 个"] if dirs else [],
        "companyType": "这家公司属于候选人在意的哪一类公司，只能从公司类型里选一个，都不像就填空字符串",
        "level": "|".join(LEVELS),
        "visa": "yes|no|unknown（岗位是否提供工作签证担保）",
        "oneLine": "一句话概括这个岗位做什么，30 字以内",
        "scores": {r["id"]: {k: "0-100 的整数" for k in DIM_KEYS} for r in resumes},
        "bestResume": resumes[0]["id"],
        "fitSummary": "针对最匹配的那份简历，一句话说明是否建议投递及理由，60 字以内",
        "reasons": ["最多 3 条关键理由，每条 40 字以内"],
    }
    return f"""你是资深的招聘顾问，熟悉候选人所在行业，负责评估岗位和候选人简历的匹配度。只输出一个 JSON 对象，不要输出任何其他文字。

## 候选人的硬性条件
- 目标地区：{cities}
- 签证：{visa}

## 目标方向（括号里是偏好权重）
{directions}

## 在意的公司类型（括号里是偏好权重）
{kinds}
{about}
## 候选人的简历
{resume_blocks}

## 评分标准
对每份简历分别打六个维度的分，都是 0–100 的整数：
- direction 方向：岗位方向和候选人目标方向的一致程度，「优先」的方向更重要
- skills 技能：JD 要求的能力在简历里有多少直接证据
- seniority 职级：按候选人的资历拿到这个级别的把握
- reputation 公司风评：公司实力、管理与团队氛围的公开评价；不了解这家公司就给 70
- freedom 自由度：工作强度、作息弹性与远程办公的公开评价；不了解就给 70
- constraints 硬性条件：地区、签证、语言、坐班要求能否满足
参考尺度：90 以上非常匹配；80–89 匹配；70–79 有明显短板；60–69 勉强；60 以下不匹配。
不要因为不确定就压低分数，也不要假设简历里没写的经历。
若用户消息附带偏好记忆或行为观察：口头偏好与「行为印证」条目仅作既有幅度（3–8 分）保守微调；公司级 [行为观察] 正向加分收紧至 +1–3 分，岗位级 [行为观察] 收紧至 +1–4 分；任何软记忆与行为观察均绝不突破硬性条件（薪资/签证/WLB/屏蔽词）与简历硬伤。
oneLine、fitSummary、reasons 都用正式、专业的书面语，不用口语；提到候选人时称「您」。

## 输出格式
{json.dumps(schema, ensure_ascii=False)}
directions 只能取这些值：{"、".join(dirs) or "（留空）"}。companyType 只能取这些值：{"、".join(types) or "（留空）"}。"""


def build_user_prompt(job: dict, company: dict, hidden: str = "", soft_memory: str = "") -> str:
    """Per-job prompt. `hidden` (memory.for_scoring) and `soft_memory` (soft_memory.for_scoring) live here so the
    system prompt stays stable for prefix caching."""
    jd = (job.get("description") or "").strip()
    if len(jd) > MAX_JD_CHARS:
        jd = jd[:MAX_JD_CHARS] + "\n……（JD 过长，已截断）"
    lines = [f"公司：{company['name']}"]
    if company.get("company_type"):
        lines.append(f"公司类型：{company['company_type']}")
    if company.get("company_size"):
        lines.append(f"公司规模：{company['company_size']}")
    lines += [f"岗位：{job['title']}", f"地点：{job.get('location_raw') or '未写明'}"]
    if job.get("salary_raw"):
        lines.append(f"薪资：{job['salary_raw']}")
    lines += ["", "JD：", jd or "（没有正文）"]
    if hidden:
        lines += [
            "",
            "## 候选人隐藏过的岗位与公司",
            hidden,
            "新岗位确实符合其中某一条时，按所涉及的维度扣 5–15 分（方向扣 direction，级别扣 seniority，公司、薪资与地点扣 constraints），并在 reasons 里写明；仅仅相似不扣分。",
        ]
    if soft_memory:
        lines += [
            "",
            "## 候选人偏好记忆（参考）",
            soft_memory,
            "仅当岗位信息明确涉及上述偏好时，可在相关维度保守微调：口头偏好与「行为印证」3–8 分，公司级 [行为观察] +1–3 分，岗位级 [行为观察] +1–4 分，并在 reasons 中说明；不要仅因字面相似扣分，绝不突破硬性条件与简历证据。",
        ]
    return "\n".join(lines)


def _score_value(value, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{where} 不是数字")
    try:
        number = float(value)
    except ValueError as exc:
        raise ValueError(f"{where} 不是数字") from exc
    return max(0, min(100, round(number)))


def validate_output(data, resume_ids: list[str], directions: list[str] | None = None,
                    company_types: list[str] | None = None) -> dict:
    """Check the model's JSON and coerce it into the shape the pipeline stores. Raises ValueError if unusable.
    Directions and the company type must be among the account's own."""
    if not isinstance(data, dict):
        raise ValueError("输出不是 JSON 对象")
    raw_scores = data.get("scores")
    if not isinstance(raw_scores, dict):
        raise ValueError("缺少 scores")
    scores = {}
    for rid in resume_ids:
        dims = raw_scores.get(rid)
        if not isinstance(dims, dict):
            raise ValueError(f"缺少简历 {rid} 的分数")
        scores[rid] = {k: _score_value(dims.get(k), f"{rid}.{k}") for k in DIM_KEYS}
    allowed = set(directions or [])
    picked = [d for d in data.get("directions") or [] if isinstance(d, str) and d in allowed][:3]
    kind = data.get("companyType")
    return {
        "scores": scores,
        "directions": picked,
        "company_type": kind if isinstance(kind, str) and kind in set(company_types or []) else None,
        "level": data.get("level") if data.get("level") in LEVELS else "不确定",
        "visa": data.get("visa") if data.get("visa") in VISA_VALUES else "unknown",
        "oneLine": str(data.get("oneLine") or "").strip()[:80],
        "fitSummary": str(data.get("fitSummary") or "").strip()[:200],
        "reasons": [str(r).strip()[:120] for r in data.get("reasons") or [] if str(r).strip()][:3],
    }


def score_job(llm: GLMClient, *, job: dict, company: dict, resumes: list[dict], settings: dict, model: str,
              profile: dict | None = None, found: dict | None = None, hidden: str = "", soft_memory: str = "") -> dict:
    """`found`: the company's 公司风评 and 自由度 as looked up, for the total. `hidden` and `soft_memory`: see build_user_prompt."""
    messages = [
        {"role": "system", "content": build_system_prompt(resumes, settings, profile)},
        {"role": "user", "content": build_user_prompt(job, company, hidden=hidden, soft_memory=soft_memory)},
    ]
    ids = [r["id"] for r in resumes]
    dirs, types = own_lists(settings)
    try:
        out = validate_output(llm.chat_json(purpose="score", model=model, messages=messages), ids, dirs, types)
    except (LLMFormatError, ValueError) as first_error:
        retry = messages + [{"role": "user", "content": f"上一次的输出不符合要求（{first_error}）。请严格按输出格式，只输出 JSON。"}]
        out = validate_output(llm.chat_json(purpose="score-retry", model=model, messages=retry), ids, dirs, types)
    text = f"{job['title']}\n{job.get('description') or ''}"
    kind = out["company_type"] or company.get("company_type")
    totals = {rid: total_score(dims_of(out["scores"][rid], found), out["directions"], kind, text, settings) for rid in ids}
    best = max(ids, key=lambda rid: totals[rid])
    out.update(totals=totals, best=best, verdict=verdict_for(totals[best]))
    return out
