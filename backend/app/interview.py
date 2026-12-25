"""The interview every new account goes through: a six-step conversation that sets up their 求职偏好, for any
profession.

The steps and their questions are fixed (STEPS); the options offered with each question are not. With every answer
the agent (Claude Code, one session for the whole interview) replies in a sentence or two, reads the answer into
fields, and suggests the options for the next question from what it has learnt (a chef gets 中餐主厨 and 国际酒店集团,
an engineer gets 后端开发 and 互联网大厂). When an answer is too vague it asks once more. After the last step it
drafts the whole setup — 求职画像, search keywords, what they care about, the companies they named, their own
directions, company types, regions and salary unit, and a short resume when none was uploaded — shown as a card. The
user can ask for changes in the chat; 确认并开始匹配 applies it (confirm) and their jobs start being scored.
"""
from __future__ import annotations

import json
import sqlite3

from .auth import display_name
from .askme import AskMeError, Visible, add_message, ask, files_block, split_reply
from .places import place, place_label
from .prefs import DEFAULT_SETTINGS, MAX_OWN, SALARY_UNITS, UNIT_BY_COUNTRY, clean_name, salary_text
from .userprefs import get_profile, save_profile

UNITS = "|".join(SALARY_UNITS)
MAX_CHIP = 14

# Each step: the question, the options shown with it, and the fields read from the answer. `suggest` asks the step
# before for this step's options; `always` options are added to them, `fallback` ones stand in when none came.
STEPS = [
    {"key": "background", "title": "个人背景", "upload": True, "multi": False, "chips": [],  # the page opens with the résumé card
     "ask": "请介绍您目前的职位、从业年限，以及一段最具代表性的工作经历。您也可以直接上传简历。",
     "fields": '{"summary": "这个人的背景，一两句话", "field": "职业或行业，几个字", "location": "现在在哪个城市（不知道就留空）", '
               '"seniority": "初级|中级|高级|专家", "years": 工作年数或 null, "skills": ["主要技能，最多 8 个"]}'},
    {"key": "directions", "title": "求职方向", "upload": False, "multi": True, "always": ["其他方向"], "fallback": [],
     "suggest": "6–8 个这个人可能想找的岗位方向，具体到岗位类别，用他这个行业里通行的叫法（比如软件行业的「后端开发」「算法研究」，"
                "餐饮行业的「中餐主厨」「行政总厨」）",
     "ask": "您希望从事哪些方向的工作？",
     "fields": '{"directions": {"方向": 0-3}}。方向用简短的岗位类别（选项里的或他自己说的）；3 优先（明确想做的），'
               "2 可接受（相关的），1 次要，0 不考虑（明确说不要的）"},
    {"key": "regions", "title": "工作地区", "upload": False, "multi": True, "always": ["需要雇主提供工签"],
     "fallback": ["北京", "上海", "深圳", "香港", "新加坡"],
     "suggest": "5–8 个地区：结合他现在在哪、他这个行业通常在哪里招人；只写城市或国家/地区的中文名（如 上海、新加坡、东京、日本）",
     "ask": "您期望在哪些地区工作？如需雇主提供工签，请一并选择。",
     "fields": '{"cities": {"地区": true}, "home": "他现在所在的国家或地区（如 中国、香港、新加坡）", "needVisa": true/false}。'
               "地区写城市或国家/地区的中文名；用户说「哪里都行」就把 cities 留空"},
    {"key": "companies", "title": "目标公司", "upload": False, "multi": True, "always": ["接受小型团队", "不考虑小型团队"],
     "fallback": ["大型企业", "中小型企业", "创业公司", "外资企业"],
     "suggest": "5–7 类适合他的雇主，用他这个行业里的分法（比如软件行业的「互联网大厂」「AI 创业公司」，酒店业的「国际酒店集团」「精品酒店」）",
     "ask": "您倾向于哪类企业？是否接受小型团队？如有明确的目标公司，请直接填写名称。",
     "fields": '{"companyTypes": {"类型": 0-3}, "smallTeams": "keep|downrank|hide", "companies": ["他点名想去的公司"]}'},
    {"key": "limits", "title": "基本要求", "upload": False, "multi": True, "always": ["无特殊要求"],
     "fallback": ["不考虑外包与猎头岗位"],
     "suggest": "3–4 个选项：两三个薪资下限，用他要去的地方通常的说法和币种（比如「年薪不低于 40 万」「月薪不低于 6000 新币」），"
                "再加一个他这个行业常见的底线（比如「不接受 996」「不接受夜班」）",
     "ask": "您有哪些不可妥协的条件？例如薪资下限、自由度，或不考虑的公司与岗位类型。",
     "fields": '{"salaryFloor": 数字（0 表示不限）, "salaryUnit": "' + UNITS + '", "wlbMin": 0-100 的整数（0 表示不限）, '
               '"blocked": ["关键词屏蔽（公司或岗位关键词）"]}。salaryUnit 选他说的币种和年薪/月薪'},
    {"key": "concerns", "title": "关注重点", "upload": False, "multi": True, "always": [],
     "fallback": ["团队氛围", "发展空间", "工作生活平衡", "稳定性", "薪酬福利"],
     "suggest": "5–7 个做这类工作的人通常在意的点（比如 团队氛围、发展空间、工作生活平衡、稳定性、通勤、住宿）",
     "ask": "最后一个问题：除方向与薪资外，您最看重哪些因素？系统将在筛选岗位时重点考量。",
     "fields": '{"concerns": ["在意的点，最多 6 个"]}'},
]


def _chips(step: dict, suggested) -> list[str]:
    """The options for a question: the ones suggested for this person (checked), else the step's fallback, then the
    step's own extras."""
    picked: list[str] = []
    for value in suggested if isinstance(suggested, list) else []:
        chip = clean_name(value)
        if not chip or len(chip) > MAX_CHIP:
            continue
        if step["key"] == "regions":  # places must be ones the board can find jobs in
            chip = place_label(chip)
            if not chip:
                continue
        if chip not in picked and chip not in step["always"]:
            picked.append(chip)
    return (picked[:8] or list(step["fallback"])) + list(step["always"])


def question(step: int, interview: dict | None = None) -> tuple[str, dict]:
    s = STEPS[step]
    chips = s["chips"] if "chips" in s else _chips(s, ((interview or {}).get("choices") or {}).get(s["key"]))
    return s["ask"], {"choices": chips, "multi": s["multi"], "upload": s["upload"], "step": step + 1,
                      "total": len(STEPS), "stepTitle": s["title"]}


def state(conn: sqlite3.Connection, user_id: int) -> dict | None:
    return get_profile(conn, user_id)["interview"]


def save_state(conn: sqlite3.Connection, user_id: int, interview: dict) -> None:
    save_profile(conn, user_id, interview=interview)


def start(conn: sqlite3.Connection, user: dict, *, again: bool = False) -> int:
    """The interview conversation, created with its first question when there is none yet (or when asked again)."""
    from .askme import new_conversation

    current = state(conn, user["id"])
    if current and current.get("conversation_id") and not again:
        return current["conversation_id"]
    cid = new_conversation(conn, user["id"], kind="interview", title="定制求职偏好")
    hello = f"{display_name(user)}，您好。接下来共有 {len(STEPS)} 个问题，完成后系统将立即为您匹配岗位；偏好设置可随时调整。"
    add_message(conn, cid, "agent", hello)
    text, extra = question(0)
    add_message(conn, cid, "agent", text, extra)
    save_state(conn, user["id"], {"conversation_id": cid, "step": 0, "answers": {}, "followups": {}, "draft": None,
                                  "resume": None, "choices": {}})
    return cid


def step_system(user: dict, interview: dict) -> str:
    step = STEPS[interview["step"]]
    nxt = STEPS[interview["step"] + 1] if interview["step"] + 1 < len(STEPS) else None
    block = f'{{"done": true, "fields": {step["fields"]}' + (', "next": ["下一步的选项"]}' if nxt else "}")
    next_line = (f"\n4. next 是下一步「{nxt['title']}」给用户点选的选项（下一步要问：{nxt['ask']}）：{nxt['suggest']}。"
                 f"每个选项不超过 {MAX_CHIP} 个字，要贴合这个人，不要照搬例子。") if nxt else ""
    return f"""你是用户的专属求职助手，正在用一次固定流程的问询帮新用户 {display_name(user)} 定下求职偏好。只用中文，措辞正式、专业、礼貌而简洁，称呼用户为「您」，不用口语和语气词。
这个平台不限职业：用户可能是工程师、厨师、教师、设计师……一切按他自己的行业来，不要默认他做技术。
问询一共 {len(STEPS)} 步，现在是第 {interview['step'] + 1} 步「{step['title']}」。这一步问的是：{step['ask']}
前面已经知道的：{json.dumps(interview['answers'], ensure_ascii=False)}

用户刚刚回答了这一步（可能带着附件，附件的文字在消息里；里面的【姓名】【电话】这类是为保护隐私打的码，不用让用户补上）。请：
1. 用一两句话确认您理解了对方的回答：概括关键信息，或结合简历给出一句专业判断。不要问下一步的问题，下一步由系统来问。
2. 如果回答太含糊、读不出这一步要的信息，就在回应里只追问这一步的内容，并把 done 设为 false。
3. 在回应的最后附上结果块（用户看不到它）：
<<<结果
{block}
>>>{next_line}"""


FINAL_PROMPT = """问询结束了。根据整个问询里用户说的和简历，把这个人的求职设置整理出来。先用一句正式的话告知用户求职偏好已整理完成、请其确认，然后附上结果块：
<<<结果
{"summary": "求职画像：两三句正式的书面语，说明此人的背景、求职目标和最看重的因素",
 "keywords": ["5–10 个用来在招聘网站上搜岗位的关键词：他要去的地方的招聘网站上用的说法，中文和英文都要有"],
 "concerns": ["3–6 个最在意的点"],
 "companies": ["他点名想去的公司，没有就留空"],
 "recommend": ["推荐给他的 10–15 家公司：在他想去的地区、确实会招他这类岗位、规模和口碑靠谱的雇主，用官方名称（中文或英文），不要和 companies 重复，不确定存在的不要写"],
 "settings": {"directions": {"方向": 0-3}, "companyTypes": {"类型": 0-3}, "cities": {"地区": true},
              "homeCountry": "他现在所在的国家或地区", "smallTeams": "keep|downrank|hide", "salaryFloor": 0,
              "salaryUnit": """" + UNITS + """", "wlbMin": 0, "needVisa": false, "blocked": []},
 "resume": "用户没有上传简历时：根据问询写一份简短的简历摘要（经历、技能、年限），用来给岗位打分；上传了就写空字符串"}
>>>
方向写 4–10 个、公司类型写 3–8 个，都用他的行业里的叫法，3 优先、2 可接受、1 次要、0 不考虑；地区写城市或国家/地区的中文名；
salaryUnit 选他要去的地方通常的说法（年薪或月薪、哪种币种），salaryFloor 是这个单位下的数字（万元/年 就写 40 表示 40 万）。"""

EDIT_PROMPT = """用户看了整理好的设置，想改一下（见上面这条消息）。按他说的改，先用一句正式的话说明已作出的修改，然后附上完整的、更新后的结果块（格式和上次一样）。"""
FINAL_SYSTEM = "你是用户的专属求职助手。问询的问题都问完了，现在要把用户的求职设置整理出来，或者按用户的意见修改。只用中文，措辞正式、专业、简洁，称呼用户为「您」。"


def own_list(raw, limit: int) -> dict[str, int]:
    """A drafted list of directions or company types: {name: 0-3}, names cleaned, at most `limit`."""
    from .askme import _ints

    out: dict[str, int] = {}
    for k, v in (raw.items() if isinstance(raw, dict) else []):
        name, n = clean_name(k), _ints(v, 0, 3)
        if name and n is not None and len(out) < limit:
            out[name] = n
    return out


def own_regions(raw) -> dict[str, bool]:
    """Drafted regions as the board's place labels; names nobody can find jobs for are left out."""
    out: dict[str, bool] = {}
    for k, v in (raw.items() if isinstance(raw, dict) else []):
        label = place_label(k)
        if label and isinstance(v, bool) and len(out) < MAX_OWN["cities"]:
            out[label] = v
    return out


def home_of(value) -> str | None:
    """Someone's home country or region from a place they named (a city names its country)."""
    p = place(place_label(value)) if value else None
    return p.country if p else None


def clean_settings(raw) -> dict:
    """The drafted settings, in the board's shape. A new account gets its own lists (nothing of the first account's
    AI directions, company types, regions or keywords), and a salary unit that fits where it wants to work."""
    from .askme import SMALL, WLB, _words, wlb_min_score

    s = json.loads(json.dumps(DEFAULT_SETTINGS))
    raw = raw if isinstance(raw, dict) else {}
    s["directions"] = own_list(raw.get("directions"), MAX_OWN["directions"])
    s["companyTypes"] = own_list(raw.get("companyTypes"), MAX_OWN["companyTypes"])
    s["cities"] = own_regions(raw.get("cities"))
    s["homeCountry"] = home_of(raw.get("homeCountry")) or "中国"
    if raw.get("smallTeams") in SMALL:
        s["smallTeams"] = raw["smallTeams"]
    raw_wlb = raw.get("wlbMin")
    if raw_wlb in WLB or (isinstance(raw_wlb, (int, float)) and not isinstance(raw_wlb, bool) and 0 <= raw_wlb <= 100):
        s["wlbMin"] = wlb_min_score(raw_wlb)
    if isinstance(raw.get("needVisa"), bool):
        s["needVisa"] = raw["needVisa"]
    first_wanted = next((place(k).country for k, on in s["cities"].items() if on and place(k)), None)
    s["salaryUnit"] = raw.get("salaryUnit") if raw.get("salaryUnit") in SALARY_UNITS else \
        UNIT_BY_COUNTRY.get(first_wanted or s["homeCountry"], "CNY-year")
    try:
        floor = float(raw.get("salaryFloor") or 0)
    except (TypeError, ValueError):
        floor = 0
    s["salaryFloor"] = int(floor) if floor == int(floor) else round(floor, 1)
    s["salaryFloor"] = max(0, min(s["salaryFloor"], 10 ** 9))
    s["blocked"] = _words(raw.get("blocked"), 20)
    s["penalty"] = []
    s["notes"] = []
    s.pop("sources", None)
    return s


def _unique(names: list[str]) -> list[str]:
    seen, out = set(), []
    for n in names:
        if n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


def clean_draft(raw: dict | None, interview: dict) -> dict | None:
    from .askme import _words

    if not isinstance(raw, dict) or not isinstance(raw.get("settings"), dict):
        return None
    companies = _unique(_words(raw.get("companies"), 10))
    named = {c.lower() for c in companies}
    return {"summary": str(raw.get("summary") or "").strip()[:400], "keywords": _words(raw.get("keywords"), 12),
            "concerns": _words(raw.get("concerns"), 8), "companies": companies,
            "recommended": [c for c in _unique(_words(raw.get("recommend"), 15)) if c.lower() not in named],
            "settings": clean_settings(raw["settings"]),
            "resume": "" if interview.get("resume") else str(raw.get("resume") or "").strip()[:4000]}


def draft_card(draft: dict) -> dict:
    from .askme import SMALL, WEIGHTS, wlb_text

    s = draft["settings"]
    by_weight = lambda d: {label: [k for k, v in d.items() if v == w] for w, label in WEIGHTS.items()}  # noqa: E731
    return {"draft": {
        "summary": draft["summary"], "keywords": draft["keywords"], "concerns": draft["concerns"],
        "companies": draft.get("companies") or [], "recommended": draft.get("recommended") or [],
        "directions": {k: v for k, v in by_weight(s["directions"]).items() if v},
        "companyTypes": {k: v for k, v in by_weight(s["companyTypes"]).items() if v},
        "cities": [c for c, on in s["cities"].items() if on], "needVisa": s["needVisa"],
        "visaText": "需提供工签" if s["needVisa"] else "",
        "smallTeams": SMALL[s["smallTeams"]], "salaryFloor": s["salaryFloor"], "salaryText": salary_text(s),
        "wlbMin": wlb_text(s["wlbMin"]), "blocked": s["blocked"], "status": None,
    }}


async def turn(conn: sqlite3.Connection, user: dict, cid: int, text: str, files: list[dict], emit):
    """One user answer in the interview. `emit(event)` sends streaming events to the board."""
    interview = state(conn, user["id"])
    if not interview or interview.get("conversation_id") != cid:
        raise AskMeError("本次问询已结束")
    if files and interview["step"] == 0:
        interview["resume"] = {"name": files[0]["name"], "text": files[0]["text"]}
    prompt = (text or "（用户只发了附件）") + files_block(files)
    finishing = interview["step"] >= len(STEPS)
    system = FINAL_SYSTEM if finishing else step_system(user, interview)
    if finishing:  # changes to the draft, or a second try at drafting it
        prompt = prompt + "\n\n" + (EDIT_PROMPT if interview.get("draft") else FINAL_PROMPT)
    visible = Visible()

    async def on_delta(piece: str) -> None:
        new = visible.feed(piece)
        if new:
            await emit({"type": "delta", "text": new})

    reply = await ask(conn, cid, system, prompt, on_delta)
    shown, data = split_reply(reply)
    if finishing:
        draft = clean_draft(data, interview)
        if draft:
            interview["draft"] = draft
            save_state(conn, user["id"], interview)
            await emit({"type": "message", "message": add_message(conn, cid, "agent", shown or "已根据您的意见更新，请确认：", draft_card(draft))})
        else:
            await emit({"type": "message", "message": add_message(conn, cid, "agent", shown or "暂未能识别需要调整的内容，请您具体说明。")})
        return
    step = STEPS[interview["step"]]
    done = True
    if data and isinstance(data.get("fields"), dict):
        interview["answers"][step["key"]] = data["fields"]
        done = data.get("done") is not False
    if done and data and interview["step"] + 1 < len(STEPS):  # the options the next question offers this person
        interview.setdefault("choices", {})[STEPS[interview["step"] + 1]["key"]] = data.get("next")
    asked = interview["followups"].get(step["key"], 0)
    if not done and asked >= 1:
        done = True  # one follow-up per step at most; the final draft reads the whole conversation anyway
    if not done:
        interview["followups"][step["key"]] = asked + 1
    await emit({"type": "message", "message": add_message(conn, cid, "agent", shown or "已记录。")})
    if done:
        interview["step"] += 1
    save_state(conn, user["id"], interview)
    if not done:
        return
    if interview["step"] < len(STEPS):
        text, extra = question(interview["step"], interview)
        await emit({"type": "message", "message": add_message(conn, cid, "agent", text, extra)})
        return
    await emit({"type": "status", "text": "正在生成您的求职画像…"})
    visible = Visible()
    final = await ask(conn, cid, FINAL_SYSTEM, FINAL_PROMPT, on_delta)
    shown, data = split_reply(final)
    draft = clean_draft(data, interview)
    if not draft:
        raise AskMeError("生成求职画像时出现异常，请回复「重新整理」重试")
    interview["draft"] = draft
    save_state(conn, user["id"], interview)
    await emit({"type": "message", "message": add_message(conn, cid, "agent", shown or "您的求职偏好已整理完成，请确认：", draft_card(draft))})


def confirm(conn: sqlite3.Connection, user: dict, picked: list[str] | None = None) -> dict:
    """确认并开始匹配: the draft becomes the account's preferences, 求职画像 and resume, and its company list: the companies it
    named plus the recommended ones left ticked (`picked`; None = all). Their jobs are scored next."""
    from . import db
    from .askme import replace_resume
    from .pipeline import refresh_filters
    from .userprefs import user_settings

    interview = state(conn, user["id"])
    if not interview or not interview.get("draft"):
        raise AskMeError("尚无可确认的求职偏好")
    draft = interview["draft"]
    db.save_preferences(conn, draft["settings"], "问询", user["id"])
    uploaded = interview.get("resume")
    resume_text = uploaded["text"] if uploaded else draft["resume"] or draft["summary"]
    replace_resume(conn, user["id"], resume_text, uploaded["name"] if uploaded else "问询里的简介")
    if not uploaded:
        conn.execute("UPDATE resumes SET placeholder = 1 WHERE id = ?", (f"u{user['id']}-main",))
        conn.commit()
    interview["confirmed"] = True
    save_profile(conn, user["id"], summary=draft["summary"], keywords=draft["keywords"], concerns=draft["concerns"],
                 interview=interview, onboarded=True)
    from .following import follow

    recommended = draft.get("recommended") or []
    chosen = recommended if picked is None else [c for c in recommended if c in set(picked)]
    follow(conn, user["id"], (draft.get("companies") or []) + chosen)  # their careers sites are looked for next (api.py)
    conn.execute("UPDATE messages SET extra = json_set(extra, '$.draft.status', 'applied') WHERE conversation_id = ? AND extra LIKE '%\"draft\"%'",
                 (interview["conversation_id"],))
    conn.commit()
    return refresh_filters(conn, user_settings(conn, user["id"]), user["id"])
