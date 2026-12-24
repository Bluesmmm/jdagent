"""Telling employers apart by their names: the same one under two spellings, and postings that won't say whose they are."""
from __future__ import annotations

import re
from functools import lru_cache

HAN = re.compile(r"[一-鿿]")
_CITIES = "北京|上海|深圳|广州|杭州|南京|苏州|成都|武汉|西安|天津|重庆|合肥|厦门|青岛|香港|国内|中国"
# "某知名上市公司", "北京某中型人工智能公司": a posting that won't say whose it is.
_NAMELESS = re.compile(rf"^(?:(?:{_CITIES})市?)?(?:某|一家|知名|头部|大型)|匿名|保密|未公开|^猎头")
# A line of a job site's result card that is such a name, and nothing else: a title is never one.
ANON_LINE = re.compile(rf"(?:(?:{_CITIES})市?)?某\S{{2,30}}")
# Recruiters who post for others.
_AGENCY = re.compile(
    r"猎头|人力资源(?:服务|顾问|咨询|管理|开发|外包|集团|股份|有限)|人才(?:服务|顾问|咨询)|劳务|外企德科|科锐国际|锐仕方达|任仕达|万宝盛华|"
    r"\b(?:staffing|headhunt\w*|executive search|employment agency|recruit(?:ment|ing|ers?) (?:agency|agencies|consult\w*|services?|firm|"
    r"partners?|solutions|group)|randstad|adecco|manpower\w*|experis|robert walters|michael page|page (?:executive|personnel)|robert half|"
    r"morgan mckinley|jac recruitment|kelly services|persol\w*|selby jennings|glocomms|phaidon|hays|en world|spring professional|argyll scott|"
    r"kerry consulting|recruit express|ethos beathchapman|hudson rpo|pasona)\b", re.I)
GENERIC = {"ai", "lab", "labs", "ailab", "ailabs", "airesearch", "research", "group", "inc", "china", "中国", "招聘", "总部"}

_CITY = re.compile(r"^(?:北京|上海|深圳|广州|杭州|南京|苏州|成都|武汉|西安|天津|重庆|合肥|厦门|青岛|香港|中国)市?")
_LEGAL = re.compile(r"(?:股份|责任)?(?:有限)?(?:责任)?公司$|(?:集团|控股|股份)(?:公司)?$")
_TRADE = re.compile(r"(?:人工智能|智能|信息|网络|数字|软件|数据|电子|生物|医药|教育|文化|互动)?(?:科技|技术)$")
# What is left of a name must still name someone: 大学, 人工智能实验室 and 银行 don't.
_ANYONE = re.compile(r"(?:人工智能|智能|科技|技术|大模型|数据|信息|软件|网络)*(?:研究院|研究所|实验室|大学|学院|中心|银行|证券|医院|公司|集团)?")


def name_key(name: str) -> str:
    key = re.sub(r"[\s\-_.,()（）]+", "", (name or "").lower())
    key = re.sub(r"^(株式会社|有限会社)", "", key)
    return re.sub(r"(inc|ltd|limited|corp|corporation|株式会社|有限会社|有限公司)$", "", key)


def nameless(name: str) -> bool:
    return bool(_NAMELESS.search(name or ""))


def by_agency(name: str) -> bool:
    """Posted by a recruiter for someone else. A posting for 某大型互联网公司 is: the company itself would say who it is."""
    return nameless(name) or bool(_AGENCY.search(name or ""))


def names_of(*names: str | None) -> list[str]:
    """What a company goes by: 远山智能（Yuanshan AI） → 远山智能, Yuanshan AI."""
    out: list[str] = []
    for part in (x.strip() for n in names for x in re.split(r"[（()）、，]|\s/\s", n or "")):
        key = name_key(part)
        if (len(key) >= 3 or len(key) == 2 and (HAN.search(key) or key.isalpha())) and key not in GENERIC \
                and key not in {name_key(o) for o in out}:
            out.append(part)
    return out


@lru_cache(maxsize=8192)
def keys_of(*names: str | None) -> frozenset[str]:
    """What an employer is recognised by under any of its spellings: 上海远山智能科技 and 远山（Yuanshan AI） share 远山. Two
    names are one employer's when these overlap. Empty when a posting won't say whose it is."""
    keys = set()
    for name in names_of(*names):
        if nameless(name) or _CITY.fullmatch(name) or _LEGAL.fullmatch(name):
            continue
        core = name
        if HAN.search(name):
            for cut in (_LEGAL, _TRADE, _CITY):
                shorter = cut.sub("", core).strip()
                if len(name_key(shorter)) >= 2 and not _ANYONE.fullmatch(shorter):
                    core = shorter
        keys.add(name_key(core))
    return frozenset(keys)
