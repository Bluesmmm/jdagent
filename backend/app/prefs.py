"""Preferences: the same settings shape as the board's 设置 page, plus the rules that apply them.

Weights: 3 优先 / 2 可接受 / 1 次要 / 0 不考虑. Hard rules fold a job away; weights only nudge its score.

The platform isn't tied to one profession: each account has its own directions, company types and regions (set up by
the interview, changed in 设置 or through Ask Me), its own salary unit and its home country. The defaults below are
the board's first account's; a new account gets its own from the interview.
"""
from __future__ import annotations

import copy
import re

from .names import by_agency
from .places import country_of, region_match, says_where

DIRECTIONS = ["后训练", "自进化 Harness", "强化学习", "大模型算法", "模型评测", "推理与平台", "安全与对齐"]
# Each account's own lists: a saved one replaces the default instead of being merged into it.
OWN_LISTS = ("directions", "companyTypes", "cities")
MAX_OWN = {"directions": 12, "companyTypes": 10, "cities": 16}
MAX_NAME = 20

DEFAULT_SETTINGS: dict = {
    "directions": {"后训练": 3, "自进化 Harness": 3, "强化学习": 2, "大模型算法": 2, "模型评测": 2, "推理与平台": 1, "安全与对齐": 1},
    "companyTypes": {"模型公司": 3, "大厂研究院": 3, "AI 应用": 2, "研究机构": 2, "芯片硬件": 2, "金融量化": 2, "传统企业": 2},
    "cities": {"北京": True, "香港": True, "新加坡": True, "日本": True, "韩国": True, "马来西亚": True, "澳大利亚": True, "新西兰": True},
    "smallTeams": "downrank",  # keep | downrank | hide
    "currentSalary": 0,  # in salaryUnit, 0 = 未填写
    "salaryFloor": 0,  # in salaryUnit (万元/年 by default), 0 = 不限
    "salaryUnit": "CNY-year",
    "homeCountry": "中国",  # where they can work without a visa: needVisa applies elsewhere
    "minScore": 80,  # jobs whose best score is below this are folded away
    "wlbMin": 0,  # 自由度最低分 0-100, 0 = 不限 (legacy: any | mid | good)
    "needVisa": False,
    "sources": {"官网": True, "BOSS直聘": False, "脉脉": False, "LinkedIn": False, "小红书": False, "一亩三分地": False, "X 直招": False},
    "agencyFilter": True,
    "blocked": ["外包派遣", "第三方猎头"],
    "penalty": ["客服机器人", "Prompt 模板维护"],
    "notes": [],
}

# Job source -> its switch on the 数据源 page. Every collector of a company careers site counts as 官网.
# Jobs you add yourself are never filtered.
SOURCE_SWITCH = {"boss": "BOSS直聘", "maimai": "脉脉", "linkedin": "LinkedIn", "xhs": "小红书", "1p3a": "一亩三分地", "x": "X 直招"}
# The first sources shape had one 地区招聘站 switch and LinkedIn on by default. Only its 官网 choice carries over:
# sites you log in to stay off until you connect them on the 数据源 page.
LEGACY_SOURCE_KEYS = {"地区招聘站"}

# Rough rates (人民币 per unit), only to put a salary and the floor on one scale. Not for anything precise.
FX = {"CNY": 1.0, "HKD": 0.92, "MOP": 0.9, "TWD": 0.22, "SGD": 5.3, "MYR": 1.55, "THB": 0.2, "VND": 0.00028,
      "IDR": 0.00045, "PHP": 0.125, "INR": 0.085, "JPY": 0.048, "KRW": 0.0052, "AUD": 4.7, "NZD": 4.3, "USD": 7.2,
      "CAD": 5.2, "GBP": 9.1, "EUR": 7.8, "CHF": 8.1, "SEK": 0.68, "DKK": 1.05, "NOK": 0.66, "PLN": 1.8, "AED": 1.96,
      "SAR": 1.92, "QAR": 1.98, "ILS": 1.95, "MXN": 0.4, "BRL": 1.3}
# The units a salary floor is set in: (currency, per year or month, how many of the currency one shown unit is, label).
SALARY_UNITS = {
    "CNY-year": ("CNY", "year", 10000, "万元/年"), "CNY-month": ("CNY", "month", 1, "元/月"),
    "HKD-month": ("HKD", "month", 1, "港币/月"), "HKD-year": ("HKD", "year", 1, "港币/年"),
    "TWD-month": ("TWD", "month", 1, "新台币/月"), "MOP-month": ("MOP", "month", 1, "澳门元/月"),
    "SGD-month": ("SGD", "month", 1, "新币/月"), "SGD-year": ("SGD", "year", 1, "新币/年"),
    "MYR-month": ("MYR", "month", 1, "马币/月"), "THB-month": ("THB", "month", 1, "泰铢/月"),
    "JPY-year": ("JPY", "year", 10000, "万日元/年"), "KRW-year": ("KRW", "year", 10000, "万韩元/年"),
    "INR-year": ("INR", "year", 100000, "十万卢比/年"),
    "AUD-year": ("AUD", "year", 1, "澳元/年"), "NZD-year": ("NZD", "year", 1, "纽币/年"),
    "USD-year": ("USD", "year", 1, "美元/年"), "CAD-year": ("CAD", "year", 1, "加元/年"),
    "GBP-year": ("GBP", "year", 1, "英镑/年"), "EUR-year": ("EUR", "year", 1, "欧元/年"), "CHF-year": ("CHF", "year", 1, "瑞郎/年"),
    "AED-month": ("AED", "month", 1, "迪拉姆/月"),
}
# The 设置 page's salary slider for each unit: (top of the scale, step). The scale is marked at thirds, so a third of
# the top is a whole number of steps.
SALARY_SLIDER = {
    "CNY-year": (150, 1), "CNY-month": (60000, 1000), "HKD-month": (150000, 5000), "HKD-year": (1800000, 50000),
    "TWD-month": (300000, 5000), "MOP-month": (150000, 5000), "SGD-month": (24000, 500), "SGD-year": (300000, 10000),
    "MYR-month": (30000, 1000), "THB-month": (300000, 5000), "JPY-year": (3000, 50), "KRW-year": (30000, 500),
    "INR-year": (90, 2), "AUD-year": (300000, 10000), "NZD-year": (300000, 10000), "USD-year": (450000, 10000),
    "CAD-year": (300000, 10000), "GBP-year": (300000, 5000), "EUR-year": (300000, 5000), "CHF-year": (300000, 10000),
    "AED-month": (90000, 2000),
}


def salary_units() -> list[dict]:
    """The salary units for the 设置 page: label, 人民币 a year per shown unit (to convert between units and compare
    with pay), and the slider's scale."""
    out = []
    for key, (currency, period, scale, label) in SALARY_UNITS.items():
        top, step = SALARY_SLIDER[key]
        out.append({"key": key, "label": label, "cnyYear": scale * (12 if period == "month" else 1) * FX[currency],
                    "max": top, "step": step})
    return out


# A place's usual pay unit, for the interview's first guess.
UNIT_BY_COUNTRY = {"中国": "CNY-year", "香港": "HKD-month", "台湾": "TWD-month", "澳门": "MOP-month", "新加坡": "SGD-month",
                   "马来西亚": "MYR-month", "泰国": "THB-month", "日本": "JPY-year", "韩国": "KRW-year", "印度": "INR-year",
                   "澳大利亚": "AUD-year", "新西兰": "NZD-year", "美国": "USD-year", "加拿大": "CAD-year", "英国": "GBP-year",
                   "瑞士": "CHF-year", "阿联酋": "AED-month"}
for _c in ("法国", "德国", "荷兰", "爱尔兰", "西班牙", "意大利", "比利时", "奥地利", "葡萄牙", "芬兰", "卢森堡"):
    UNIT_BY_COUNTRY[_c] = "EUR-year"
DIM_KEYS = ["direction", "skills", "seniority", "reputation", "freedom", "constraints"]
DIM_WEIGHTS = {"direction": 0.30, "skills": 0.25, "seniority": 0.15, "reputation": 0.05, "freedom": 0.05, "constraints": 0.20}
LOW_FREEDOM = "自由度低于要求"  # user_jobs.filter_reason: the page still gets these jobs, to say how many it folded away


def freedom_level(score: int | None) -> str | None:
    """自由度 as the settings ask for it: good 良好, mid 中等, warn 偏低; None when nothing is known."""
    return None if score is None else "good" if score >= 75 else "mid" if score >= 60 else "warn"


def dims_of(stored: dict, found: dict | None = None) -> dict:
    """A job's six scores: the model's, except 公司风评 and 自由度 where research.py `found` them out for the company. Until
    2026-12-23 those two were one (companyWlb), which stands for both in a score from before."""
    both = stored.get("companyWlb")
    dims = {k: stored.get(k, both) for k in DIM_KEYS}
    return {**dims, **{k: v for k, v in (found or {}).items() if k in dims and v is not None}}


# What the interview and Ask Me may set, beyond the 偏好 page: how many jobs the daily report shows.
DEFAULT_SETTINGS["dailyCount"] = 8


def default_settings() -> dict:
    return copy.deepcopy(DEFAULT_SETTINGS)


def effective_settings(stored: dict | None) -> dict:
    """Saved preferences on top of the defaults, so options added later (minScore, salaryUnit) always have a value.
    An account's own lists (directions, company types, regions) replace the defaults when saved; the source switches
    are merged key by key."""
    merged = default_settings()
    stored = dict(stored or {})
    sources = stored.get("sources")
    if isinstance(sources, dict) and LEGACY_SOURCE_KEYS & sources.keys():
        stored["sources"] = {"官网": sources.get("官网", True)}
    for key, value in stored.items():
        if key not in DEFAULT_SETTINGS:
            continue
        if isinstance(value, dict) and isinstance(merged[key], dict) and key not in OWN_LISTS:
            merged[key].update(value)
        else:
            merged[key] = value
    if merged.get("salaryUnit") not in SALARY_UNITS:
        merged["salaryUnit"] = "CNY-year"
    merged["wlbMin"] = wlb_min_score(merged.get("wlbMin"))
    return merged


def clean_name(value) -> str | None:
    """A direction or company type someone named: trimmed, one line, at most MAX_NAME characters."""
    name = re.sub(r"\s+", " ", str(value or "")).strip()
    if not name or len(name) > MAX_NAME or any(ord(ch) < 32 for ch in name):
        return None
    return name


SMALL_TEAMS = ("keep", "downrank", "hide")
WLB_LEVELS = ("any", "mid", "good")
WLB_SCORES = {"any": 0, "mid": 60, "good": 75}


def wlb_min_score(value) -> int:
    """Minimum 自由度 score (0-100); accepts legacy any/mid/good values."""
    if isinstance(value, str):
        return WLB_SCORES.get(value, 0)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(0, min(100, round(float(value))))
    return 0


def clean_input(changes: dict) -> dict:
    """Settings sent by the 设置 page, checked: an account's own directions, company types and regions (regions must be
    places the board knows, written as its labels), a known salary unit, a home country. Bad values are dropped."""
    from .places import place_label

    out: dict = {}
    for key in ("directions", "companyTypes"):
        if isinstance(changes.get(key), dict):
            own: dict[str, int] = {}
            for name, weight in changes[key].items():
                name = clean_name(name)
                if name and isinstance(weight, int) and not isinstance(weight, bool) and 0 <= weight <= 3 \
                        and len(own) < MAX_OWN[key]:
                    own[name] = weight
            out[key] = own
    if isinstance(changes.get("cities"), dict):
        regions: dict[str, bool] = {}
        for name, on in changes["cities"].items():
            label = place_label(name)
            if label and isinstance(on, bool) and len(regions) < MAX_OWN["cities"]:
                regions[label] = on
        out["cities"] = regions
    if changes.get("salaryUnit") in SALARY_UNITS:
        out["salaryUnit"] = changes["salaryUnit"]
    cur = changes.get("currentSalary")
    if isinstance(cur, (int, float)) and not isinstance(cur, bool) and 0 <= cur <= 10 ** 9:
        out["currentSalary"] = int(cur) if float(cur).is_integer() else round(float(cur), 1)
    floor = changes.get("salaryFloor")
    if isinstance(floor, (int, float)) and not isinstance(floor, bool) and 0 <= floor <= 10 ** 9:
        out["salaryFloor"] = int(floor) if float(floor).is_integer() else round(float(floor), 1)
    if "currentSalary" in out and "salaryFloor" in out and out["currentSalary"] > 0:
        cap = out["currentSalary"] * 2
        if out["salaryFloor"] > cap:
            out["salaryFloor"] = int(cap) if float(cap).is_integer() else round(float(cap), 1)
    if isinstance(changes.get("homeCountry"), str):
        home = country_of(place_label(changes["homeCountry"]))
        if home:
            out["homeCountry"] = home
    if changes.get("smallTeams") in SMALL_TEAMS:
        out["smallTeams"] = changes["smallTeams"]
    wlb = changes.get("wlbMin")
    if wlb in WLB_LEVELS or (isinstance(wlb, (int, float)) and not isinstance(wlb, bool) and 0 <= wlb <= 100):
        out["wlbMin"] = wlb_min_score(wlb)
    for key in ("needVisa", "agencyFilter"):
        if isinstance(changes.get(key), bool):
            out[key] = changes[key]
    for key, low, high in (("minScore", 50, 95), ("dailyCount", 3, 20)):
        n = changes.get(key)
        if isinstance(n, int) and not isinstance(n, bool) and low <= n <= high:
            out[key] = n
    for key in ("blocked", "penalty", "notes"):
        if isinstance(changes.get(key), list):
            words = [re.sub(r"\s+", " ", str(w)).strip()[:40] for w in changes[key]]
            out[key] = list(dict.fromkeys(w for w in words if w))[:30]
    return out


def new_names(before: dict, after: dict) -> bool:
    """Whether `after` names directions or company types that `before` doesn't. Jobs were scored against the old
    names (the model tags each job with them), so new ones mean scoring the account's jobs again."""
    return any(set(after.get(key) or {}) - set(before.get(key) or {}) for key in ("directions", "companyTypes"))


# ---------- pay ----------
_CURRENCY_MARKS = [  # (pattern, currency); the first that appears decides
    (r"hk\$|hkd|港币|港幣|港元", "HKD"), (r"s\$|sgd|新币|新幣|新加坡元", "SGD"), (r"a\$|aud|澳元|澳币", "AUD"),
    (r"nz\$|nzd|纽币|紐幣", "NZD"), (r"c\$|cad|加元|加币", "CAD"), (r"\brm\s?\d|\bmyr|马币|令吉", "MYR"), (r"nt\$|twd|新台币", "TWD"),
    (r"mop|澳门元|澳門幣", "MOP"), (r"£|gbp|英镑", "GBP"), (r"€|eur\b|欧元", "EUR"), (r"chf|瑞郎", "CHF"), (r"₩|krw|韩元|원", "KRW"),
    (r"円|jpy|日元|日圓", "JPY"), (r"₹|inr|卢比", "INR"), (r"aed|迪拉姆|dirham", "AED"), (r"฿|thb|泰铢", "THB"),
    (r"us\$|usd|美元|\$", "USD"), (r"人民币|rmb|cny|元|¥|￥", "CNY")]
_MONTHLY = re.compile(r"/\s*(?:月|mo|month)|per\s*month|monthly|a\s*month|月薪|每月|月給|月给|/m\b", re.I)
_YEARLY = re.compile(r"/\s*(?:年|yr|year)|per\s*(?:annum|year)|annual|yearly|a\s*year|年薪|年収|年收入|p\.?a\.?\b", re.I)


def pay_range(text: str | None) -> dict | None:
    """A salary string as {lo, hi, currency, period, months}: "15-25K·14薪" → CNY 15000–25000 a month, 14 a year;
    "90–150 万人民币/年" → CNY 900000–1500000 a year; "S$6,000 - 8,000 per month"; "$180,000 - $250,000". None when it
    has no range or amount that can be read."""
    if not text:
        return None
    s = text.split("（")[0].strip()
    s = re.sub(r"[〜～—―‒−–]", "-", s)
    s = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s)  # 1,000万 → 1000万
    s = re.sub(r"(?<![\d.])\d{1,3}(?:\.\d{3})+(?![\d.])", lambda m: m.group(0).replace(".", ""), s)  # €170.000 → €170000
    low = s.lower()
    currency = next((cur for pattern, cur in _CURRENCY_MARKS if re.search(pattern, low)), None)
    boss = re.search(r"(\d+(?:\.\d+)?)\s*[-–~至到]\s*(\d+(?:\.\d+)?)\s*[kK](?:\s*[·•]\s*(\d{2})\s*薪)?", s)
    if boss and (currency in (None, "CNY")) and not re.search(r"[$£€₩]", s):  # BOSS直聘 style: 15-25K·14薪, monthly yuan
        return {"lo": float(boss[1]) * 1000, "hi": float(boss[2]) * 1000, "currency": "CNY", "period": "month",
                "months": int(boss[3]) if boss[3] else 12}
    wan = re.search(r"(\d+(?:\.\d+)?)\s*(?:万)?\s*[-–~至到]\s*(\d+(?:\.\d+)?)\s*万", s)
    if wan:
        period = "month" if _MONTHLY.search(s) else "year"
        return {"lo": float(wan[1]) * 1e4, "hi": float(wan[2]) * 1e4, "currency": currency or "CNY", "period": period,
                "months": 12}
    amounts = []
    for m in re.finditer(r"(\d+(?:[.,]\d{3})*(?:\.\d+)?)\s*([kKmM万])?(?![a-zA-Z0-9])", s):
        value = float(m.group(1).replace(",", ""))
        unit = (m.group(2) or "").lower()
        value *= 1e3 if unit == "k" else 1e6 if unit == "m" else 1e4 if unit == "万" else 1
        if value >= 100:
            amounts.append(value)
    if not amounts or currency is None:
        return None
    lo, hi = (amounts[0], amounts[1]) if len(amounts) >= 2 else (amounts[0], amounts[0])
    if hi < lo:
        lo, hi = hi, lo
    if _MONTHLY.search(s):
        period = "month"
    elif _YEARLY.search(s):
        period = "year"
    else:  # no period written: big amounts are yearly
        period = "year" if hi * FX.get(currency, 1) >= 120000 else "month"
    return {"lo": lo, "hi": hi, "currency": currency, "period": period, "months": 12}


def pay_cny_year(text: str | None) -> tuple[int, int] | None:
    """A salary as an annual range in 万元人民币 (rounded), for comparing against floors and drawing the pay bar."""
    pay = pay_range(text)
    if not pay:
        return None
    per_year = pay["months"] if pay["period"] == "month" else 1
    rate = FX.get(pay["currency"], 1.0)
    return round(pay["lo"] * per_year * rate / 1e4), round(pay["hi"] * per_year * rate / 1e4)


salary_cny_range = pay_cny_year  # older name

# Where a posting says what it pays, in its own text. A number alone isn't pay ("$80 monthly credit"): it takes one of
# these words, and a range right after it.
_PAY_WORDS = re.compile(r"(?:salary|compensation|pay)\s+(?:range|band)s?|(?:annual|base|starting)\s+(?:salary|pay|compensation)|"
                        r"年収|月給|基本給|年俸|薪资范围|薪酬范围|薪资|薪酬|月薪|年薪|연봉", re.I)
_MONEY = r"(?:US\$|HK\$|S\$|A\$|NZ\$|C\$|NT\$|[$€£¥￥₩]|(?:USD|SGD|HKD|AUD|NZD|CAD|GBP|EUR|JPY|CHF|MYR|RM)\s?\$?)?\s?\d[\d,.]*\s?(?:万|[kK]\b)?"
_PAY_SPAN = re.compile(rf"({_MONEY})\s?(?:万?円|元)?\s*(?:[-–—―〜～~]|to|至|到)\s*({_MONEY})\s?(万?円|元|만원|(?:USD|SGD|HKD|AUD|NZD|CAD|GBP|EUR|JPY|CHF|MYR)\b)?")
_MARKS = {"CNY": "¥", "USD": "$", "GBP": "£", "EUR": "€", "SGD": "S$", "HKD": "HK$", "AUD": "A$", "NZD": "NZ$", "CAD": "C$"}


def pay_words(pay: dict) -> str:
    """A pay range the way the board writes it: $300,000–485,000/年, 500–1,000 万日元/年."""
    lo, hi, unit = pay["lo"], pay["hi"], "/月" if pay["period"] == "month" else "/年"
    if pay["currency"] in ("JPY", "KRW"):
        lo, hi, mark, unit = lo / 1e4, hi / 1e4, "", f" 万{'日元' if pay['currency'] == 'JPY' else '韩元'}{unit}"
    else:
        mark = _MARKS.get(pay["currency"], pay["currency"] + " ")
    return f"{mark}{lo:,.0f}{unit}" if lo == hi else f"{mark}{lo:,.0f}–{hi:,.0f}{unit}"


def pay_stated(text: str | None, places: tuple = ()) -> str | None:
    """The pay a posting states in its text, when it does. With several (one per city), the one said for one of
    `places` (names in any language), else the first."""
    names = [p.strip().lower() for p in places if p and len(p.strip()) >= 2]
    found: list[tuple[bool, dict]] = []
    for m in _PAY_WORDS.finditer(text or ""):
        near = text[m.end():m.end() + (420 if names else 160)]
        end = 0
        for span in _PAY_SPAN.finditer(near):
            said, end = near[end:span.start()][-80:].lower(), span.end()
            pay = pay_range(f"{m.group(0)} {span.group(0)}")
            if pay and 2 <= pay["hi"] * (12 if pay["period"] == "month" else 1) * FX.get(pay["currency"], 1) / 1e4 <= 2000:
                found.append((any(n in said for n in names), pay))
        if found:
            break
    best = next((pay for here, pay in found if here), None) or (found[0][1] if found else None)
    return pay_words(best) if best else None


def floor_cny_year(settings: dict) -> float:
    """The account's salary floor as 万元人民币 a year (0 = 不限)."""
    floor = settings.get("salaryFloor") or 0
    if floor <= 0:
        return 0
    currency, period, scale, _ = SALARY_UNITS.get(settings.get("salaryUnit") or "CNY-year", SALARY_UNITS["CNY-year"])
    return floor * scale * (12 if period == "month" else 1) * FX.get(currency, 1.0) / 1e4


def salary_text(settings: dict) -> str:
    floor = settings.get("salaryFloor") or 0
    if floor <= 0:
        return "不限"
    _, _, scale, label = SALARY_UNITS.get(settings.get("salaryUnit") or "CNY-year", SALARY_UNITS["CNY-year"])
    amount = f"{floor:g}" if scale > 1 else f"{floor:,.0f}"
    return f"{amount} {label}"


# Experienced-hire roles only: interns, campus and new-grad programmes are dropped before scoring.
CAMPUS_TITLE = re.compile(
    r"\b(intern|interns|internship|co-?op|graduate programme|graduate program|new grad|campus|apprentice(ship)?|"
    r"working student|trainee)\b|实习|校招|校园招聘|应届|管培|インターン|新卒|인턴|신입",
    re.I,
)


def pre_filter(job: dict, company: dict, settings: dict) -> str | None:
    """Rules that need no model output. Returns why the job is folded away, or None if it stays."""
    if job.get("source") == "manual":
        return None
    if CAMPUS_TITLE.search(job.get("title") or ""):
        return "实习或校招岗位"
    if settings.get("agencyFilter") and by_agency(company.get("name") or ""):
        return "猎头或匿名招聘"
    city = job.get("city")
    country = job.get("country") or country_of(city)
    regions = settings.get("cities") or {}
    if regions and (city or says_where(job.get("location_raw"))):  # no regions means anywhere; no place written hides nothing
        wanted = region_match(regions, city, country) if city else None  # None too: a place the board doesn't know
        if wanted is False:
            return f"不看{city}"
        if wanted is None:
            return "不在目标城市"
    if settings["smallTeams"] == "hide" and company.get("company_size") == "0-20人":
        return "0–20 人团队"
    switch = SOURCE_SWITCH.get(job.get("source", ""), "官网")  # any company careers site counts as 官网
    if settings["sources"].get(switch) is False:
        return f"停用了来源：{switch}"
    if settings["companyTypes"].get(company.get("company_type") or "") == 0:
        return "不看这类公司"
    floor = floor_cny_year(settings)
    pay = pay_cny_year(job.get("salary_raw"))
    if floor > 0 and pay and pay[1] < floor:
        return "低于薪资下限"
    haystack = " ".join([company.get("name") or "", job.get("title") or "", job.get("description") or ""]).lower()
    for word in settings.get("blocked", []):
        if word and word.lower() in haystack:
            return f"屏蔽词：{word}"
    return None


def needs_visa(job: dict, settings: dict) -> bool:
    """Whether the job is outside the account's home country, so it needs a work visa there."""
    country = job.get("country") or country_of(job.get("city"))
    return bool(country) and country != (settings.get("homeCountry") or "中国")


def post_filter(insight: dict, job: dict, settings: dict) -> str | None:
    """Rules that need the model's read of the job: its directions, the kind of company it is for this account, visa
    support and best score."""
    if job.get("source") == "manual":
        return None
    directions = insight.get("directions") or []
    if directions and all(settings["directions"].get(d, 2) == 0 for d in directions):
        return "不看的方向"
    kind = insight.get("company_type")
    if kind and settings["companyTypes"].get(kind) == 0:
        return "不看这类公司"
    if settings.get("needVisa") and needs_visa(job, settings) and insight.get("visa") == "no":
        return "不提供签证"
    floor = settings.get("minScore") or 0
    best = insight.get("best_total")
    if floor and best is not None and best < floor:
        return f"低于 {floor} 分"
    score, wanted = insight.get("freedom"), wlb_min_score(settings.get("wlbMin"))  # last: what is folded for this alone
    if wanted > 0 and score is not None and score < wanted:
        return LOW_FREEDOM
    return None


def total_score(dims: dict, directions: list[str], company_type: str | None, text: str, settings: dict) -> int:
    """The weighted dimensions, nudged by preference weights. Deterministic for the same inputs."""
    base = sum(DIM_WEIGHTS[k] * v for k, v in dims_of(dims).items())
    adjust = 0
    weights = [settings["directions"].get(d, 2) for d in directions]
    if weights:
        if max(weights) == 3:
            adjust += 2
        elif max(weights) <= 1:
            adjust -= 6
    type_weight = settings["companyTypes"].get(company_type or "")
    if type_weight == 3:
        adjust += 2
    elif type_weight == 1:
        adjust -= 6
    return max(0, min(100, round(base + adjust)))


def verdict_for(total: int) -> str:
    return "主投" if total >= 85 else "可试" if total >= 78 else "观望"
