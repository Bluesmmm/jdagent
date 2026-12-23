"""What the job page says beyond the posting, looked up on the public web once and kept for everyone (company_facts,
job_facts):

- the company's icon and its recent news (公司动态), from its official site; its LinkedIn posts where the site has none;
- what people who work there say of it: 公司风评 and 自由度, a score and a few points each. From web pages, Blind's
  ratings and 脉脉职言;
- for a job that doesn't say what it pays, comparable jobs that do; and how its interviews go.

Every point names the page it comes from; one that can't is dropped, and with too little to go on there is no score and
the page says so. LinkedIn and 脉脉 are only read in someone's own login, a few companies a look (agent_run.py).

The rounds look into what is on people's boards ahead of time (run_due). A job opened before that is looked into then
(start), and the page asks again until it is there.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from statistics import median
from urllib.parse import urlparse

import httpx

from .collectors import detect_ats
from .company_site import (SOCIAL, Page, articles, describe, domain_of, favicon, github_icon, home, icon, names_itself, news_links, readable,
                           text_of, updates)
from .db import now_iso
from .discovery import name_key, telling_words
from .importer import external_id
from .llm import GLMClient, LLMError
from .normalize import parse_time
from .places import locate
from .prefs import LOW_FREEDOM, pay_cny_year
from .websearch import search

DAYS = {"site": 180, "logo": 90, "moves": 14, "reviews": 30, "job": 30}  # looked up again after
AGAIN_DAYS = 7  # an icon that wasn't found, comparable pay that wasn't there
COMPANIES_A_ROUND = 12
JOBS_A_ROUND = 15
A_DAY = 80  # companies and jobs looked into in a day, whoever opens them
AT_ONCE = 3
PAGES_DRAWN = 3  # in the server's browser, for one company's news
PAY_REFS_DAYS = 60
SHOWN_REFS = 5
POINTS = 4
CLAIM_MINUTES = 10
# Blind checks for programs after a few pages in a row: its pages are read one by one with a pause, and when it checks,
# it is left alone for some hours; the reviews it is missing from are drawn up again a day later.
BLIND_PAUSE = 6
BLIND_RESTS_HOURS = 6
_blind_turn = threading.Lock()
_blind_last = _blind_rests = 0.0

# "某知名上市公司": a posting that won't say whose it is.
NAMELESS = re.compile(r"^(?:某|一家|知名|头部|大型)|匿名|保密|未公开|^猎头")
_GENERIC = {"ai", "lab", "labs", "ailab", "ailabs", "airesearch", "research", "group", "inc", "china", "中国", "招聘", "总部"}
_HAN = re.compile(r"[一-鿿]")
SITE_NAMES = {
    "zhihu.com": "知乎", "nowcoder.com": "牛客", "maimai.cn": "脉脉", "xiaohongshu.com": "小红书", "v2ex.com": "V2EX",
    "glassdoor": "Glassdoor", "indeed": "Indeed", "teamblind.com": "Blind", "openwork.jp": "OpenWork", "vorkers.com": "OpenWork",
    "jobplanet.co.kr": "JobPlanet", "kanzhun.com": "看准网", "zhipin.com": "BOSS直聘", "liepin.com": "猎聘", "sohu.com": "搜狐",
    "36kr.com": "36氪", "weixin.qq.com": "微信公众号", "qq.com": "腾讯网", "163.com": "网易", "baidu.com": "百度", "csdn.net": "CSDN",
    "bilibili.com": "哔哩哔哩", "douban.com": "豆瓣", "weibo.com": "微博", "sina.com.cn": "新浪", "toutiao.com": "今日头条",
    "reddit.com": "Reddit", "levels.fyi": "Levels.fyi", "linkedin.com": "领英", "juejin.cn": "掘金", "huxiu.com": "虎嗅",
    "mycareersfuture.gov.sg": "MyCareersFuture", "comparably.com": "Comparably", "ambitionbox.com": "AmbitionBox",
    "en-hyouban.com": "エン カイシャの評判", "jobtalk.jp": "転職会議", "thepaper.cn": "澎湃新闻",
}


def site_name(url: str, said: str = "") -> str:
    host = (urlparse(url).hostname or "").lower()
    return next((label for part, label in SITE_NAMES.items() if part in host), None) or said.strip()[:16] or domain_of(url)


def _named(names: list[str], page: Page) -> bool:
    """Whether a page calls itself by one of these names, in its title or its address."""
    said = name_key(names_itself(page) + " " + domain_of(page.url))
    return any(name_key(n) in said for n in names if len(name_key(n)) >= (2 if _HAN.search(n) else 4))


def nameless(name: str) -> bool:
    return bool(NAMELESS.search(name or ""))


def names_of(*names: str | None) -> list[str]:
    """What a company goes by: 远山智能（Yuanshan AI） → 远山智能, Yuanshan AI."""
    out: list[str] = []
    for part in (x.strip() for n in names for x in re.split(r"[（()）、，]|\s/\s", n or "")):
        key = name_key(part)
        if (len(key) >= 3 or len(key) == 2 and (_HAN.search(key) or key.isalpha())) and key not in _GENERIC \
                and key not in {name_key(o) for o in out}:
            out.append(part)
    return out


# ---------- what is kept ----------
_JSON = ("about", "moves", "reputation", "freedom", "heard")


def facts(conn: sqlite3.Connection, company_id: int) -> dict:
    """What is kept about a company; `logo` only says whether there is one (picture())."""
    row = conn.execute("""SELECT company_id, site, about, site_at, logo IS NOT NULL AS logo, logo_at, moves, moves_at, reputation,
                                 freedom, reviews_at, heard FROM company_facts WHERE company_id = ?""", (company_id,)).fetchone()
    return {k: (json.loads(row[k]) if row[k] else None) if k in _JSON else row[k] for k in row.keys()} if row else {}


def _keep(conn: sqlite3.Connection, table: str, key: int, **fields) -> None:
    fields = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in fields.items()}
    column = {"company_facts": "company_id", "job_facts": "job_id"}[table]
    conn.execute(f"""INSERT INTO {table} ({column}, {', '.join(fields)}) VALUES (?, {', '.join('?' * len(fields))})
                     ON CONFLICT ({column}) DO UPDATE SET {', '.join(f'{k} = excluded.{k}' for k in fields)}""", (key, *fields.values()))
    conn.commit()


def picture(conn: sqlite3.Connection, company_id: int) -> tuple[bytes, str] | None:
    row = conn.execute("SELECT logo, logo_type FROM company_facts WHERE company_id = ? AND logo IS NOT NULL", (company_id,)).fetchone()
    return (row["logo"], row["logo_type"]) if row else None


def scores(conn: sqlite3.Connection) -> dict[int, dict]:
    """公司风评 and 自由度 of every company with one: {company_id: {reputation, freedom}}, for the jobs' scores."""
    out = {}
    for r in conn.execute("SELECT company_id, reputation, freedom FROM company_facts WHERE reputation IS NOT NULL OR freedom IS NOT NULL"):
        out[r["company_id"]] = {k: json.loads(r[k])["score"] if r[k] else None for k in ("reputation", "freedom")}
    return out


def _old(at: str | None, days: float) -> bool:
    seen = parse_time(at)
    return not seen or datetime.now(timezone.utc) - seen > timedelta(days=days)


def company_due(f: dict) -> list[str]:
    """The parts of a company's facts to look up now."""
    due = [part for part in ("site", "logo", "moves", "reviews") if _old(f.get(f"{part}_at"), DAYS[part])]
    if "logo" not in due and not f.get("logo") and _old(f.get("logo_at"), AGAIN_DAYS):
        due.append("logo")
    if "reviews" not in due and (f.get("heard") or {}).get("blind") == "missed" and _old(f.get("reviews_at"), 1):
        due.append("reviews")
    return due


def job_due(conn: sqlite3.Connection, job_id: int) -> bool:
    r = conn.execute("""SELECT j.content_hash AS now, j.salary_raw, f.* FROM jobs j LEFT JOIN job_facts f ON f.job_id = j.id
                        WHERE j.id = ?""", (job_id,)).fetchone()
    if not r:
        return False
    no_pay_yet = not _year(r["salary_raw"]) and not json.loads(r["pay"] or "[]")
    return r["content_hash"] != r["now"] or _old(r["checked_at"], AGAIN_DAYS if no_pay_yet else DAYS["job"])


# ---------- one lookup at a time for each, whichever process it runs in ----------
def _claim(conn: sqlite3.Connection, key: str) -> bool:
    void = (datetime.now(timezone.utc) - timedelta(minutes=CLAIM_MINUTES)).replace(microsecond=0).isoformat()
    cur = conn.execute("""INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value
                          WHERE meta.value < ?""", (f"looking:{key}", now_iso(), void))
    conn.commit()
    return cur.rowcount == 1


def _release(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM meta WHERE key = ?", (f"looking:{key}",))
    conn.commit()


def looking(conn: sqlite3.Connection, company_id: int, job_id: int) -> bool:
    return any(not _old(r["value"], CLAIM_MINUTES / 1440) for r in conn.execute(
        "SELECT value FROM meta WHERE key IN (?, ?)", (f"looking:c{company_id}", f"looking:j{job_id}")))


# ---------- prompts ----------
SITE_PROMPT = """下面是一家雇主在求职平台上的名称与已知信息。请写出它的官方网址与常用名称，系统核对后将从中读取图标与新闻。官网指介绍公司自身的网站，优先于它的产品、商城或招聘网站。
名称：{name}
{known}
要求：只写您确定属于这家雇主的，不确定的填空字符串，不要编造。有多家同名公司时，以已知的岗位与地点为准。
只输出 JSON：{{"site": "官网首页的完整网址", "news": "官网新闻或博客栏目的完整网址", "names": ["其他常用名称，中文名与英文名都写，最多 4 个"], "linkedin": "领英公司页 linkedin.com/company/ 之后的部分", "github": "GitHub 组织名", "blind": "Blind 公司页 teamblind.com/company/ 之后的部分"}}"""

THEIRS_PROMPT = """求职平台上有一家雇主「{name}」{known}。下面是一个网站的首页，请判断它是不是这家雇主自己的官方网站（母公司或所属集团的官网也算；同名的其他公司、媒体、招聘平台不算）。
网址：{url}
首页自称：{title}
首页文字：{text}
只输出 JSON：{{"theirs": true 或 false}}"""

MOVES_PROMPT = """下面是「{name}」在官方网站或领英主页上发布的内容，每条有编号、日期与标题。请为正在考虑加入这家公司的求职者挑出最能反映其近期动向的内容，最多 4 条：产品或技术发布、研究成果、融资与业绩、业务扩张或收缩、组织与人事调整、重要合作。
要求：
- 越近的越好；同一件事只选一条。客户案例、使用教程、节日活动、公益捐赠与招聘宣传不选。没有合适的就返回空列表。
- text 用一句正式的中文书面语概括，50 字以内。只依据给出的标题与摘要，不补充其中没有的信息；产品名等专有名词保留原文。
只输出 JSON：{{"moves": [{{"n": 编号, "text": "……"}}]}}

{items}"""

REVIEWS_PROMPT = """您是资深的职业顾问。下面是网上关于「{name}」的公开材料，每份有编号与来源。请据此为求职者整理两个方面：
- reputation 公司风评：员工对管理、团队氛围、成长空间、薪酬兑现与稳定性（裁员、组织调整）的评价。
- freedom 自由度：工作强度与加班、作息与考勤、弹性与远程办公、休假。
要求：
- 只使用材料中的信息，不使用您自己的了解，也不推测。同名的其他公司、招聘广告、公司自己的宣传不作依据。
- 正反两面都写。不同地区或部门的情况不同时如实写明。今天是 {today}，三年以前的情况不采用。
- 每个要点 45 字以内，写明所依据材料的编号；最多 {points} 个，最有价值的在前。summary 用一两句话概括，60 字以内。
- score 是 0–100 的整数：90 以上非常好，80–89 良好，70–79 中等，60–69 偏低，60 以下很低。材料不足以判断时填 null，不要给出中间分。
- 材料中有员工社区的评分时，以它折算成百分制的分数为起点（4.1/5 记 82），公司风评看总体、文化与管理，自由度看工作与生活平衡；其他来源可上下调整，不超过 10 分。同一社区的近期评价已计入它的评分，不再重复加减。
- 用正式、客观的书面语：不用「卷」「躺平」等口语，不引用辱骂性的原话，不出现个人姓名。
只输出 JSON：{{"reputation": {{"score": 分数或 null, "summary": "……", "points": [{{"text": "……", "from": [1, 3]}}]}}, "freedom": {{"score": 分数或 null, "summary": "……", "points": [{{"text": "……", "from": [2]}}]}}}}

{materials}"""

WORDS_PROMPT = """求职平台上有下面这个岗位。请给出在招聘网站上搜索同类岗位时使用的词组，越能体现工作内容越好。
岗位：{title}
职位描述：{jd}
只输出 JSON：{{"zh": ["中文词组 2–4 个，每个 2–8 个字，如「大模型后训练」"], "en": ["英文词组 2–4 个，每个 1–3 个单词，如 machine learning"]}}"""

JOB_PROMPT = """您是熟悉薪酬与招聘的职业顾问。求职者正在查看下面的岗位，请完成{tasks}。

## 岗位
{title}
公司：{company}
地点：{city}
职位描述：
{jd}

{pay}{interview}只输出 JSON：{schema}"""

PAY_TASK = """## 可比岗位的薪资
该岗位没有公开薪资。下面是同一地区写明薪资的其他岗位。请挑出客观条件都相近、薪资可供参考的，最多 {n} 个，最可比的在前：工作内容高度相似，公司规模与性质相近，职级、经验与学历要求相当。同一家公司的同一岗位最有参考价值。
宁缺毋滥：内容不同的岗位不选；公司未注明的岗位无从比较公司规模，只有写明公司的可比岗位不足 3 个时才用来补足；没有真正可比的就返回空列表。
why 说明可比之处与差别（工作内容、公司规模、职级或经验），正式的书面语，40 字以内。
{rows}

"""
PAGES_TASK = """下面的网页也可能写有同类岗位的薪资。引用时填写 page（网页编号），并从原文抄写 company、title、city 与 pay，不要改动数字；网页说的不是具体岗位或公司的薪资时不要引用。
{rows}

"""
INTERVIEW_TASK = """## 面试
下面是网页搜索的结果。请整理这家公司（优先同类岗位）的面试流程与考察重点：轮次与形式、常见问题方向、周期。只使用其中的信息，写明依据的网页编号；说的是其他公司，或没有可靠信息时，points 返回空列表。summary 用一句话概括，50 字以内；要点最多 {points} 个，每个 45 字以内。用正式的书面语。
{rows}

"""


# ---------- looking things up ----------
def drawn(settings, url: str, enough=lambda page: False) -> Page | None:
    """A page as the server's browser draws it, for sites that only fill in their lists there. A window of its own,
    with nobody's login in it."""
    from .browser import BrowserError, Context, devtools_url

    if not readable(url):
        return None
    try:
        context = Context(devtools_url(settings))
    except BrowserError:
        return None
    page, got = None, None
    try:
        page = context.page()
        page.navigate(url, timeout=25)
        for _ in range(4):
            time.sleep(1.5)
            now = page.evaluate("({html: document.documentElement.outerHTML.slice(0, 3000000), url: location.href})")
            got = Page(now["html"], now["url"])
            if enough(got):
                break
    except (BrowserError, KeyError, TypeError):
        pass
    finally:
        if page:
            page.close()
        context.close()
    return got


class Research:
    def __init__(self, conn: sqlite3.Connection, settings, http: httpx.Client, llm: GLMClient, draw=None):
        self.conn, self.settings, self.http, self.llm = conn, settings, http, llm
        self.draw = draw or (lambda url: drawn(settings, url, lambda page: len(articles(page)) >= 3))

    def _ask(self, purpose: str, prompt: str, *, effort: str = "low", light: bool = False, max_tokens: int = 4096) -> dict | None:
        models = [self.settings.analysis_model, self.settings.analysis_fallback_model]
        for model in reversed(models) if light else models:
            try:
                out = self.llm.chat_json(purpose=purpose, model=model, reasoning_effort=effort, max_tokens=max_tokens,
                                         messages=[{"role": "user", "content": prompt}])
            except LLMError:
                continue
            if isinstance(out, dict):
                return out
        return None

    def _search(self, query: str, *, domain: str | None = None, recency: str = "oneYear") -> list[dict]:
        return search(self.conn, self.http, self.settings.glm_api_key, query, recency=recency, domain=domain, long=True,
                      purpose="research-search")

    # ---------- a company ----------
    def company(self, company_id: int) -> None:
        """Looks up what is due for a company, saving part by part: the page shows each as it comes."""
        c = self.conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
        if not c:
            return
        f = facts(self.conn, company_id)
        due = company_due(f)
        if nameless(c["name"]):  # nothing to look up
            now = now_iso()
            _keep(self.conn, "company_facts", company_id, site_at=now, logo_at=now, moves_at=now, reviews_at=now)
            return
        known = self._same_company(c)
        if known:  # the same employer under another name: 远山智能 and 远山智能（Yuanshan AI）
            _keep(self.conn, "company_facts", company_id, **{k: known[k] for k in known.keys() if k != "company_id"})
            return
        for part in due:
            getattr(self, f"_{part}")(c, facts(self.conn, company_id))

    def _same_company(self, c) -> sqlite3.Row | None:
        """What was looked up lately for the same employer's other row, if it has one."""
        keys = {name_key(n) for n in names_of(c["name"], c["short_name"])}
        for r in self.conn.execute("SELECT id, name, short_name FROM companies WHERE id != ?", (c["id"],)).fetchall():
            if keys & {name_key(n) for n in names_of(r["name"], r["short_name"])}:
                f = self.conn.execute("SELECT * FROM company_facts WHERE company_id = ?", (r["id"],)).fetchone()
                if f and not company_due(facts(self.conn, r["id"])):
                    return f
        return None

    def _site(self, c, f: dict) -> None:
        jobs = self.conn.execute("""SELECT title, city, apply_url FROM jobs WHERE company_id = ? AND source != 'manual'
                                    ORDER BY status = 'open' DESC, id DESC LIMIT 5""", (c["id"],)).fetchall()
        known = [f"类型：{c['company_type']}" if c["company_type"] else "", f"规模：{c['company_size']}" if c["company_size"] else "",
                 f"招聘页：{c['careers_url']}" if c["careers_url"] else "",
                 f"正在招聘：{'；'.join(j['title'] + (f'（{j['city']}）' if j['city'] else '') for j in jobs)}" if jobs else ""]
        known = "\n".join(filter(None, known))
        out = self._ask("company-site", SITE_PROMPT.format(name=c["name"], known=known))
        if out is None:
            return  # tried again next time
        text = lambda k, rx: v if re.fullmatch(rx, v := str(out.get(k) or "").strip()) else ""  # noqa: E731
        names = names_of(c["name"], c["short_name"])
        for n in out.get("names") or []:  # as the model writes them: 支付宝（杭州）信息技术有限公司 is one name
            if isinstance(n, str) and 2 <= len(name_key(n)) <= 40 and name_key(n) not in {name_key(x) for x in names} | _GENERIC:
                names.append(n.strip())
        names = names[:8]
        about = {"names": names, "news": text("news", r"https?://\S{4,200}"), "linkedin": text("linkedin", r"[\w%.-]{2,80}").strip("/"),
                 "github": text("github", r"[\w-]{1,39}"), "blind": text("blind", r"[\w%.&-]{2,60}")}
        site = self._first_of_theirs(c["name"], names, known, [text("site", r"https?://\S{4,200}"),
                                     *map(_own_site, [c["careers_url"], *(j["apply_url"] for j in jobs)])])
        if not site:  # one the model doesn't know
            found = [_own_site(p["url"]) for p in self._search(f"{names[0] if names else c['name']} 公司 官网", recency="noLimit")]
            site = self._first_of_theirs(c["name"], names, known, list(dict.fromkeys(filter(None, found)))[:4])
        _keep(self.conn, "company_facts", c["id"], site=site, about=about, site_at=now_iso())

    def _first_of_theirs(self, name: str, names: list[str], known: str, urls: list[str | None]) -> str | None:
        for url in dict.fromkeys(filter(None, urls)):
            page = home(self.http, url)
            # A site that refuses programs is still theirs when its address is their name.
            if page and self._theirs(name, names, page, known) or not page and any(
                    name_key(n) in name_key(domain_of(url)) for n in names if n.isascii() and len(name_key(n)) >= 4):
                return page.url.split("?")[0] if page else url
        return None

    def _theirs(self, name: str, names: list[str], page: Page, known: str = "") -> bool:
        if _named(names, page):
            return True
        out = self._ask("company-site", THEIRS_PROMPT.format(name=name, known=f"（{known}）" if known else "", url=page.url,
                                                             title=names_itself(page), text=text_of(page.html)[:600]), light=True)
        return bool(out) and out.get("theirs") is True

    def _logo(self, c, f: dict) -> None:
        """The largest icon of its own: the site's; Google's copy of it; its GitHub avatar."""
        about, found = f.get("about") or {}, []
        page = home(self.http, f["site"]) if f.get("site") else None
        sharp = lambda: any(p.size >= 64 for p in found)  # noqa: E731
        if page:
            found.append(icon(self.http, page) or ((there := self.draw(page.url)) and icon(self.http, there)))  # put in by a script
        found = [p for p in found if p]
        if f.get("site") and not sharp():
            host = urlparse(f["site"]).hostname or ""
            found += filter(None, [favicon(self.http, host)])
        if about.get("github") and max((p.size for p in found), default=0) < 48:
            names = {name_key(n) for n in about.get("names") or []}
            its = lambda title, link: name_key(title) in names or bool(  # noqa: E731
                link and f.get("site") and domain_of(link) == domain_of(f["site"]))
            found += filter(None, [github_icon(self.http, about["github"], its)])
        # The largest; of equals the later one: Google keeps the clearest picture of those in a site's .ico.
        best = max(enumerate(found), key=lambda p: (min(p[1].size, 128), p[0]), default=(0, None))[1]
        _keep(self.conn, "company_facts", c["id"], logo_at=now_iso(), **({"logo": best.data, "logo_type": best.kind} if best else {}))

    def _moves(self, c, f: dict) -> None:
        """公司动态: from its site as programs get it, else as a browser draws it, else what the search knows of the site;
        and its LinkedIn posts, when someone's look has read them."""
        about, site = f.get("about") or {}, f.get("site")
        page, news = home(self.http, site) if site else None, about.get("news")
        if news and domain_of(news) != domain_of(site or ""):  # blog.google: another address, but theirs?
            there = home(self.http, news)
            news = news if there and _named(names_of(c["name"], *(about.get("names") or [])), there) else None
        items = [{**i, "source": "官网"} for i in updates(self.http, page, news)] if page else []
        todo = list(dict.fromkeys(filter(None, [news, *news_links(page), page.url]))) if page else []
        for n in range(PAGES_DRAWN):
            if len(items) >= 2 or n >= len(todo):
                break
            there = self.draw(todo[n])
            found = articles(there) if there else []
            if len(found) > len(items):
                items = [{**i, "source": "官网"} for i in found]
            if there and len(items) < 2:  # its menu may only be there now, too
                todo[n + 1:n + 1] = [u for u in news_links(there) if u not in todo]
        if site and len(items) < 2:
            seen = {i["url"] for i in items}
            for r in self._search(f"{c['name']} 新闻 动态 发布", domain=domain_of(site)):
                if (day := str(r["date"])[:10]) and re.fullmatch(r"20\d\d-\d\d-\d\d", day) and r["url"] not in seen:
                    items.append({"title": r["title"][:160], "url": r["url"], "date": day, "about": r["snippet"][:160], "source": "官网"})
        posts = ((f.get("heard") or {}).get("linkedin") or {}).get("posts") or []
        items = sorted(items + [{**p, "source": "领英"} for p in posts], key=lambda i: i["date"], reverse=True)[:24]
        items = describe(self.http, items)
        moves: list[dict] = []
        if items:
            rows = "\n".join(f"{n}. {i['date']} {i['title']}" + (f"｜{i['about']}" if i.get("about") else "") for n, i in enumerate(items, 1))
            out = self._ask("company-moves", MOVES_PROMPT.format(name=c["name"], items=rows))
            if out is None:
                return
            for m in out.get("moves") or []:
                i = _at(items, m.get("n") if isinstance(m, dict) else None)
                if i and (said := _line(m.get("text"), 90)):
                    moves.append({"date": i["date"], "text": said, "url": i["url"], "source": i["source"]})
        moves.sort(key=lambda m: m["date"], reverse=True)
        _keep(self.conn, "company_facts", c["id"], moves=moves[:4], moves_at=now_iso())

    def _reviews(self, c, f: dict) -> None:
        about, heard = f.get("about") or {}, (f.get("heard") or {}).get("maimai") or {}
        names = names_of(c["name"], c["short_name"], *(about.get("names") or []))
        pages = []
        for query in self._review_queries(c, names):
            pages += self._search(query)
        pages = list({p["url"]: p for p in pages if p["snippet"]}.values())
        rows = [{"name": site_name(p["url"], p["site"]), "url": p["url"], "date": str(p["date"])[:10],
                 "text": f"{p['title']}：{p['snippet'][:700]}"} for p in pages[:16]]
        rated = self._blind(about.get("blind"), names)
        rows = ([rated] if rated else []) + rows
        kept = {k: v for k, v in (f.get("heard") or {}).items() if k != "blind"}
        if not rated and time.monotonic() < _blind_rests:
            kept["blind"] = "missed"
        if heard.get("said"):
            rows.append({"name": "脉脉职言", "url": heard.get("url") or "https://maimai.cn", "date": str(heard.get("at"))[:10],
                         "text": "\n".join(f"- {s}" for s in heard["said"])[:5000]})
        reputation = freedom = None
        if rows:
            text = "\n\n".join(f"[{n}] {r['name']}{'，' + r['date'] if r['date'] else ''}\n{r['text']}" for n, r in enumerate(rows, 1))
            out = self._ask("company-reviews", REVIEWS_PROMPT.format(name=c["name"], points=POINTS, materials=text, today=now_iso()[:10]), effort="high",
                            max_tokens=8192)
            if out is None:
                return
            reputation, freedom = (_review(out.get(k), rows) for k in ("reputation", "freedom"))
        _keep(self.conn, "company_facts", c["id"], reputation=reputation, freedom=freedom, heard=kept or None, reviews_at=now_iso())

    def _review_queries(self, c, names: list[str]) -> list[str]:
        """Two searches: in the language of where it hires, and in the other one its people write in."""
        where = Counter(r["country"] for r in self.conn.execute(
            "SELECT country FROM jobs WHERE company_id = ? AND status = 'open' AND country IS NOT NULL", (c["id"],))).most_common(1)
        zh = next((n for n in names if _HAN.search(n)), names[0] if names else c["name"])
        en = next((n for n in names if n.isascii()), zh)
        chinese, other = f"{zh} 员工评价 工作氛围 加班 作息", f"{en} employee reviews culture work life balance"
        country = where[0][0] if where else None
        if country in ("中国", "香港", "台湾", "澳门") or not country:
            return [chinese, f"{zh} 工作体验 管理 晋升 裁员"] if _HAN.search(c["name"]) else [chinese, other]
        first = {"日本": f"{en} 社員 口コミ 評判 残業 働き方", "韩国": f"{en} 직원 후기 기업문화 워라밸 야근"}.get(country, other)
        return [first, chinese if first == other else other]

    def _blind(self, slug: str | None, names: list[str]) -> dict | None:
        """Blind's ratings of a company, and its latest reviews there."""
        global _blind_last, _blind_rests
        latin = sorted((n for n in names if re.fullmatch(r"[A-Za-z0-9&. -]{3,40}", n)), key=len)
        page, text, url = None, "", ""
        for slug in list(dict.fromkeys(filter(None, [slug, *("-".join(n.split()) for n in latin)])))[:2]:
            url = f"https://www.teamblind.com/company/{slug}/reviews"
            with _blind_turn:
                if time.monotonic() < _blind_rests:
                    return None
                time.sleep(max(0.0, _blind_last + BLIND_PAUSE - time.monotonic()))
                page, _blind_last = home(self.http, url, ua=None), time.monotonic()
                text = text_of(page.html) if page else ""
                if page and not text:
                    _blind_rests = time.monotonic() + BLIND_RESTS_HOURS * 3600
            if "Company Reviews" in text:
                break
        m = re.search(r"Company Reviews ([\d.]+) ([\d,]+) Reviews ([\d.]+) Career Growth ([\d.]+) Work Life Balance ([\d.]+) "
                      r"Compensation / Benefits ([\d.]+) Company Culture ([\d.]+) Management", text)
        if not m or not any(name_key(n) in name_key(names_itself(page)) for n in names):
            return None
        said = re.sub(r"Sponsored|Helpful \( \d+ \)|\S+\*{3,}", " ", text[m.end():].split("Sort by", 1)[-1])
        return {"name": "Blind", "url": url, "date": "", "text":
                f"员工匿名社区的评分（满分 5 分，共 {m[2]} 条）：总体 {m[1]}，职业发展 {m[3]}，工作与生活平衡 {m[4]}，薪酬福利 {m[5]}，"
                f"公司文化 {m[6]}，管理 {m[7]}。近期评价：{re.sub(r'\s+', ' ', said)[:2600]}"}

    # ---------- a job ----------
    def job(self, job_id: int) -> None:
        """薪资与面试: comparable pay when the job doesn't state its own, and what is known of the interviews."""
        j = self.conn.execute("""SELECT j.*, c.name AS company, c.short_name, c.company_type, c.company_size FROM jobs j
                                 JOIN companies c ON c.id = j.company_id WHERE j.id = ?""", (job_id,)).fetchone()
        if not j:
            return
        about = facts(self.conn, j["company_id"]).get("about") or {}
        jd = re.sub(r"\s+", " ", j["description"] or "").strip()
        words = self._ask("job-words", WORDS_PROMPT.format(title=j["title"], jd=jd[:900] or "（未提供）"), light=True) or {}
        zh, en = ([w.strip() for w in words.get(k) or [] if isinstance(w, str) and w.strip()][:4] for k in ("zh", "en"))
        refs, web, ask, schema = [], [], {"pay": "", "interview": ""}, {}
        if not _year(j["salary_raw"]):
            refs = comparable(self.conn, j, [*zh, *en])
            if j["country"] == "新加坡":
                refs = _mcf(self.http, [f"{_latin(j['company'], about)} {en[0] if en else ''}".strip(), *en]) + refs
            if len(refs) < 8:
                web = self._search(f"{j['city'] or j['country'] or ''} {(zh or [j['title']])[0]} 招聘 薪资 月薪 年薪")
            rows = "\n".join(f"{n}. {_ref_line(r)}" for n, r in enumerate(refs, 1)) or "（没有）"
            if refs or web:
                ask["pay"] = PAY_TASK.format(n=SHOWN_REFS, rows=rows)
                if web:
                    ask["pay"] += PAGES_TASK.format(rows=_page_rows(web, "P", 700))
                schema["pay"] = [{"n": "岗位编号", "why": "……"}] + ([{"page": "P1", "company": "……", "title": "……", "city": "……",
                                                                      "pay": "……", "why": "……"}] if web else [])
        name = next((n for n in names_of(j["company"], *(about.get("names") or [])) if _HAN.search(n)), j["company"])
        met = [] if nameless(j["company"]) else self._search(f"{name} {(zh or [j['title']])[0]} 面试 流程 面经")
        if met:
            ask["interview"] = INTERVIEW_TASK.format(points=POINTS, rows=_page_rows(met, "", 900))
            schema["interview"] = {"summary": "……", "points": [{"text": "……", "from": [1]}]}
        pay, interview = [], None
        if schema:
            size = "，".join(filter(None, [j["company_type"], j["company_size"]]))
            out = self._ask("job-research", JOB_PROMPT.format(
                tasks="两件事" if len(schema) == 2 else "一件事", title=j["title"], company=j["company"] + (f"（{size}）" if size else ""),
                city=j["city"] or j["location_raw"] or "未注明", jd=jd[:2500] or "（未提供）", schema=json.dumps(schema, ensure_ascii=False),
                **ask), effort="high", max_tokens=8192)
            if out is None:
                return
            pay = _picked(out.get("pay"), refs, web)
            interview = _review(out.get("interview"), [{"name": site_name(p["url"], p["site"]), "url": p["url"]} for p in met], scored=False)
        _keep(self.conn, "job_facts", job_id, content_hash=j["content_hash"], pay=pay, interview=interview, checked_at=now_iso())


# ---------- reading the model's answers ----------
def _line(value, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _at(items: list, n):
    """Item n of a list numbered from 1."""
    try:
        i = int(str(n).strip().lstrip("Pp"))
    except ValueError:
        return None
    return items[i - 1] if 1 <= i <= len(items) else None


def _review(out, rows: list[dict], scored: bool = True) -> dict | None:
    """A score, a summary and points with the pages they come from; None without a point that has one."""
    points = []
    for p in (out.get("points") if isinstance(out, dict) else None) or []:
        if not isinstance(p, dict):
            continue
        named = [r for r in (_at(rows, n) for n in (p.get("from") if isinstance(p.get("from"), list) else [p.get("from")])) if r]
        text = _line(p.get("text"), 100)
        if text and named:
            points.append({"text": text, "from": list({r["url"]: {"name": r["name"], "url": r["url"]} for r in named}.values())[:3]})
    if not points:
        return None
    kept = {"summary": _line(out.get("summary"), 140), "points": points[:POINTS]}
    if not scored:
        return kept
    score = out.get("score")
    fine = isinstance(score, (int, float)) and not isinstance(score, bool) and 0 <= score <= 100
    several = len({s["url"] for p in points for s in p["from"]}) >= 2 or any(s["name"] == "Blind" for p in points for s in p["from"])
    return {"score": round(score) if fine and several else None, **kept}


def _picked(out, refs: list[dict], web: list[dict]) -> list[dict]:
    """The comparable jobs the model chose. One it read on a web page must stand there: the numbers of its pay do."""
    found: list[dict] = []
    for p in out if isinstance(out, list) else []:
        if not isinstance(p, dict):
            continue
        ref = _at(refs, p.get("n")) if p.get("n") else None
        page = _at(web, p.get("page")) if not ref and p.get("page") else None
        if page:
            pay, text = _line(p.get("pay"), 40), f"{page['title']} {page['snippet']}"
            numbers = re.findall(r"\d+(?:[.,]\d+)*", pay)
            if not numbers or not _year(pay) or not all(n in text for n in numbers) or not _line(p.get("title"), 60):
                continue
            ref = {"company": _line(p.get("company"), 40), "title": _line(p.get("title"), 60), "city": _line(p.get("city"), 20), "pay": pay,
                   "about": "", "url": page["url"], "source": site_name(page["url"], page["site"])}
        if ref and all(ref["url"] != f["url"] for f in found):
            found.append({**ref, "year": _year(ref["pay"]), "why": _line(p.get("why"), 70)})
    return sorted(found[:SHOWN_REFS], key=lambda f: not f["company"])  # named employers first: their size can be compared


def _page_rows(pages: list[dict], mark: str, limit: int) -> str:
    return "\n\n".join(f"[{mark}{n}] {site_name(p['url'], p['site'])}{'，' + str(p['date'])[:10] if p['date'] else ''}｜{p['title']}\n"
                       f"{p['snippet'][:limit]}" for n, p in enumerate(pages, 1))


def _own_site(url: str | None) -> str | None:
    """The home page of the site an address is on, when that is a company's own rather than a hiring system's."""
    from .following import JOB_BOARDS

    host = urlparse(url or "").hostname or ""
    if not host or detect_ats(url)[0] != "generic" or domain_of(url) in SOCIAL or JOB_BOARDS.search(host):
        return None
    return f"https://{'www.' if host.count('.') > 1 or host.startswith('www.') else ''}{domain_of(url)}"


def _latin(company: str, about: dict) -> str:
    return next((n for n in names_of(company, *(about.get("names") or [])) if n.isascii()), "")


# ---------- comparable pay ----------
def _year(pay: str | None) -> list[int | None] | None:
    """A salary as 万元人民币 a year, [low, high]; no high for "60K以上·16薪"."""
    known = pay_cny_year(pay)
    if known:
        return list(known)
    open_ended = re.search(r"(\d+(?:\.\d+)?)\s*[kK]\s*以上(?:\s*[·•]\s*(\d{2})\s*薪)?", pay or "")
    return [round(float(open_ended[1]) * int(open_ended[2] or 12) / 10), None] if open_ended else None


def _grams(text: str) -> set[str]:
    """What a title is about, to compare titles: its telling words, and pairs of Chinese characters."""
    han = re.findall(r"[一-鿿]{2,}", text or "")
    return {w for w in telling_words([re.sub(r"[^a-z0-9+#]+", " ", (text or "").lower())]) if w.isascii()} | {
        h[i:i + 2] for h in han for i in range(len(h) - 1)}


SOURCES = {"boss": "BOSS直聘", "maimai": "脉脉", "linkedin": "领英", "x": "X"}
# Agencies post other companies' jobs: their name says nothing about whose job it is.
AGENCY = re.compile(r"人力|人才(?:顾问|服务|科技|咨询|招聘)|猎头|猎聘|猎诚|高管招聘|管理(?:咨询|顾问)|科锐|翰德|外包|\b(?:recruit\w*|personnel|staffing|talent|"
                    r"headhunt\w*|executive search|manpower|employment|consultants?)\b|consultants", re.I)
AGENCY_SAID = "猎头代招"


def comparable(conn: sqlite3.Connection, job, words: list[str], limit: int = 50) -> list[dict]:
    """Jobs in the same country that say what they pay, the ones that sound most alike first: jobs on the board, and
    the ones seen in the lists of 脉脉 and the like. Jobs people added by hand are their own."""
    since = (datetime.now(timezone.utc) - timedelta(days=PAY_REFS_DAYS)).replace(microsecond=0).isoformat()
    rows = [dict(r) for r in conn.execute(
        """SELECT j.title, c.name AS company, j.city, j.salary_raw AS pay, COALESCE(c.company_size, '') AS about, j.apply_url AS url, j.source
           FROM jobs j JOIN companies c ON c.id = j.company_id
           WHERE j.id != ? AND j.source != 'manual' AND COALESCE(j.salary_raw, '') != '' AND j.country IS ?""", (job["id"], job["country"]))]
    rows += [dict(r) for r in conn.execute("""SELECT title, COALESCE(company, '') AS company, city, pay, COALESCE(about, '') AS about, url, source
                                              FROM pay_refs WHERE country IS ? AND seen_at >= ?""", (job["country"], since))]
    mine, out = _grams(" ".join([job["title"], *words])), {}
    for r in rows:
        theirs = _grams(r["title"])
        r["alike"] = len(mine & theirs) / (len(theirs) ** 0.5 or 1) + 0.3 * (r["city"] == job["city"]) + 0.5 * bool(r["company"])
        if mine & theirs and _year(r["pay"]):
            out.setdefault((r["title"], r["company"], r["pay"]), {**r, "url": _bare(r["url"]), "source": SOURCES.get(r["source"], "公司官网")})
    best = sorted(out.values(), key=lambda r: -r["alike"])[:limit]
    return [{k: v for k, v in r.items() if k != "alike"} for r in best]


def _ref_line(r: dict) -> str:
    return "｜".join(filter(None, [r["title"], r["company"] or "公司未注明", r["city"], r["pay"], r["about"]]))


def _plain(company: str) -> str:
    """A registered name as people write it: ACME SINGAPORE PRIVATE LIMITED → Acme Singapore."""
    name = re.sub(r"[\s,.]*\b(?:PTE|PRIVATE|LTD|LIMITED|LLP|INC)\b\.?", "", company, flags=re.I).strip(" ,.()")
    return re.sub("Bytedance", "ByteDance", re.sub("Tiktok", "TikTok", name.title())) if name.isupper() else name


def _bare(url: str | None) -> str:
    """A posting's address without what follows the "?": those parts can tell whose login it was found with."""
    head, _, query = (url or "").partition("?")
    keep = [p for p in query.split("&") if re.match(r"(?:e?jid|gh_jid|currentJobId|id|job_?id|jobDetailId|postId)=", p, re.I)]
    return head + ("?" + "&".join(keep) if keep else "")


def _mcf(http: httpx.Client, queries: list[str]) -> list[dict]:
    """Singapore's public job board (MyCareersFuture): employers there have to say what they pay."""
    out: dict[str, dict] = {}
    for q in dict.fromkeys(q for q in queries if q):
        try:
            resp = http.post("https://api.mycareersfuture.gov.sg/v2/search?limit=15&page=0", json={"search": q}, timeout=20)
            results = resp.json().get("results") if resp.status_code == 200 else []
        except (httpx.HTTPError, ValueError, AttributeError):
            continue
        for r in results or []:
            pay, meta = r.get("salary") or {}, r.get("metadata") or {}
            url, lo, hi = meta.get("jobDetailsUrl"), pay.get("minimum"), pay.get("maximum")
            if not url or not lo or not hi or meta.get("isHideSalary"):
                continue
            years, levels = r.get("minimumYearsExperience"), [p.get("position") for p in r.get("positionLevels") or [] if p.get("position")]
            company = _line((r.get("postedCompany") or {}).get("name"), 60)
            agency = AGENCY.search(company)
            out.setdefault(url, {
                "title": _line(r.get("title"), 120), "company": "" if agency else _plain(company), "city": "新加坡",
                "pay": f"S${lo:,}–{hi:,}/月", "url": url, "source": "MyCareersFuture",
                "about": "，".join(filter(None, [f"{years} 年以上经验" if years else "", "/".join(levels), AGENCY_SAID if agency else ""]))})
        if len(out) >= 40:
            break
    return list(out.values())[:40]


def keep_pay(conn: sqlite3.Connection, source: str, cards: list[dict]) -> int:
    """Remembers the postings on a list page that say what they pay, as pay to compare with. Their text is the site's:
    title, pay, place, experience, degree, company, field, size, a line each."""
    from .agent_run import pay_in

    kept = 0
    for card in cards:
        lines = [x.strip() for x in (card.get("text") or "").split("\n") if x.strip() and x.strip() not in ("查看职位", "立即沟通")]
        pay = next((p for x in lines[:5] if (p := pay_in(x) or (x if len(x) < 40 and pay_cny_year(x) else ""))), "")
        if len(lines) < 3 or not _year(pay):
            continue
        city = country = company = None
        rest = []
        for x in (x for x in lines[1:] if x not in ("某", "某公司")):
            here = locate(x) if len(x) <= 30 and not country else (None, None)
            if here[1]:
                city, country = here
            elif pay_in(x) or x == pay or re.fullmatch(r"[\d,.]+\s*[kK]?.*薪", x):
                continue
            elif re.search(r"经验|\d\s*年|本科|硕士|博士|大专|专科|学历|不限|\d+\s*人|人以上", x):
                rest.append(x)
            elif company is None and len(x) <= 40:
                company = x
            else:
                rest.append(x)
        if not country:
            continue
        if AGENCY.search(f"{company} {rest}"):
            company, rest = None, [*(x for x in rest if not AGENCY.search(x) and not re.search(r"\d\s*人|人以上", x)), AGENCY_SAID]
        url = _bare(card["url"])
        conn.execute("""INSERT INTO pay_refs (source, external_id, title, company, about, city, country, pay, url, seen_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (source, external_id) DO UPDATE SET
                          pay = excluded.pay, seen_at = excluded.seen_at""",
                     (source, external_id(source, card["url"], "", ""), lines[0][:120], company, "，".join(rest)[:120], city, country, pay,
                      url, now_iso()))
        kept += 1
    old = (datetime.now(timezone.utc) - timedelta(days=PAY_REFS_DAYS)).replace(microsecond=0).isoformat()
    conn.execute("DELETE FROM pay_refs WHERE seen_at < ?", (old,))
    conn.commit()
    return kept


# ---------- what someone's own login reads: 脉脉职言, LinkedIn posts ----------
def to_read(conn: sqlite3.Connection, site: str, user_id: int, limit: int = 3) -> list[dict]:
    """The companies on this account's board to read about on a site it is logged in to: {id, names, slug}. On LinkedIn,
    only ones whose own site has no news."""
    out = []
    for c in _on_boards(conn, user_id):
        f = facts(conn, c["id"])
        about = f.get("about") or {}
        if not f.get("site_at") or nameless(c["name"]) or not _old(((f.get("heard") or {}).get(site) or {}).get("at"), DAYS["reviews"]):
            continue
        names = names_of(c["name"], c["short_name"], *(about.get("names") or []))
        if site == "linkedin" and (f.get("moves") or not f.get("moves_at") or not about.get("linkedin")):
            continue
        if site == "maimai" and not any(_HAN.search(n) for n in names):
            continue
        out.append({"id": c["id"], "name": next((n for n in names if _HAN.search(n)), c["name"]), "names": names,
                    "slug": about.get("linkedin") or ""})
        if len(out) == limit:
            break
    return out


def posts(cards: list[dict]) -> list[dict]:
    """A company's posts on LinkedIn, as items for 公司动态. When each was written is in its number."""
    out = []
    for c in cards:
        number = re.search(r"\d{15,20}", c.get("url") or "")
        lines = [x.strip() for x in (c.get("text") or "").split("\n") if len(x.strip()) >= 20 and not re.search(
            r"\d\s*(?:followers|位关注者|reactions?|comments?|reposts?)|关注者", x)]  # what was written, not what is around it
        day = datetime.fromtimestamp((int(number[0]) >> 22) / 1000, timezone.utc).date() if number else None
        if lines and day and 2015 <= day.year <= datetime.now().year:
            out.append({"title": lines[0][:200], "url": c["url"], "date": day.isoformat(), "about": " ".join(lines[1:3])[:160]})
    return sorted(out, key=lambda p: p["date"], reverse=True)[:12]


def heard(conn: sqlite3.Connection, company_id: int, site: str, **found) -> None:
    """Keeps what a site says about a company, and has the summary it belongs to drawn again."""
    kept = facts(conn, company_id).get("heard") or {}
    kept[site] = {"at": now_iso(), **found}
    new = bool(found.get("said") or found.get("posts"))
    _keep(conn, "company_facts", company_id, heard=kept, **({{"maimai": "reviews_at", "linkedin": "moves_at"}[site]: None} if new else {}))


# ---------- when ----------
def _on_boards(conn: sqlite3.Connection, user_id: int | None = None) -> list[sqlite3.Row]:
    """The companies with a job on someone's board (or on this account's), by how well their best job fits."""
    return conn.execute(
        """SELECT c.*, MAX(s.total) AS best FROM user_jobs u JOIN jobs j ON j.id = u.job_id AND j.status = 'open'
           JOIN companies c ON c.id = j.company_id JOIN resumes r ON r.user_id = u.user_id
           JOIN scores s ON s.job_id = j.id AND s.resume_id = r.id
           WHERE (u.filter_reason IS NULL OR u.filter_reason = ?) AND (? IS NULL OR u.user_id = ?)
           GROUP BY c.id ORDER BY best DESC""", (LOW_FREEDOM, user_id, user_id)).fetchall()


def due(conn: sqlite3.Connection) -> tuple[list[int], list[int]]:
    """The companies and jobs on people's boards that something is to be looked up for."""
    companies = [c["id"] for c in _on_boards(conn) if company_due(facts(conn, c["id"]))]
    jobs = [r["id"] for r in conn.execute(
        """SELECT j.id, MAX(s.total) AS best FROM user_jobs u JOIN jobs j ON j.id = u.job_id AND j.status = 'open'
           JOIN resumes r ON r.user_id = u.user_id JOIN scores s ON s.job_id = j.id AND s.resume_id = r.id
           WHERE u.filter_reason IS NULL OR u.filter_reason = ? GROUP BY j.id ORDER BY best DESC""", (LOW_FREEDOM,)).fetchall()
            if job_due(conn, r["id"])]
    return companies, jobs


def _today(conn: sqlite3.Connection) -> int:
    day = now_iso()[:10]
    return conn.execute("""SELECT (SELECT COUNT(*) FROM company_facts WHERE reviews_at >= ?) + (SELECT COUNT(*) FROM job_facts
                           WHERE checked_at >= ?)""", (day, day)).fetchone()[0]


def look_into(settings, key: str) -> bool:
    """One lookup, "c12" (a company) or "j34" (a job), with a connection of its own. False when it is under way already."""
    from . import db
    from .net import web_client

    conn = db.connect(settings.db_path)
    try:
        if not _claim(conn, key):
            return False
        try:
            with web_client(settings) as http:
                work = Research(conn, settings, http, GLMClient(settings, conn))
                (work.company if key[0] == "c" else work.job)(int(key[1:]))
        finally:
            _release(conn, key)
        return True
    finally:
        conn.close()


def run_due(conn: sqlite3.Connection, settings) -> dict:
    """The rounds' share: what is on people's boards, a few at a time. The companies first: a job's lookup uses the names
    theirs finds, and their 公司风评 and 自由度 go into the scores."""
    companies, jobs = due(conn)
    report: dict = {"companies": 0, "jobs": 0, "failed": []}
    for name, keys in (("companies", [f"c{i}" for i in companies[:COMPANIES_A_ROUND]]), ("jobs", [f"j{i}" for i in jobs[:JOBS_A_ROUND]])):
        with ThreadPoolExecutor(AT_ONCE) as pool:
            for key, future in [(k, pool.submit(look_into, settings, k)) for k in keys]:
                try:
                    report[name] += bool(future.result())
                except Exception as exc:  # noqa: BLE001 - one that fails is tried again next time; the others go on
                    report["failed"].append(f"{key}: {type(exc).__name__}: {str(exc)[:120]}")
    report["left"] = len(companies[COMPANIES_A_ROUND:]) + len(jobs[JOBS_A_ROUND:])
    return report


def every_round(conn: sqlite3.Connection, settings) -> dict:
    """run_due, and then everyone's totals and folded jobs follow what was found about their companies."""
    from .pipeline import finish_run, start_run

    if not settings.glm_api_key or not any(due(conn)):
        return {"companies": 0, "jobs": 0}
    run_id = start_run(conn, "research")
    report = run_due(conn, settings)
    finish_run(conn, run_id, not report["failed"], report)
    if report["companies"]:
        _follow(conn)
    return report


def _follow(conn: sqlite3.Connection) -> None:
    from .pipeline import refresh_filters, scoring_users
    from .userprefs import user_settings

    for uid in scoring_users(conn):
        refresh_filters(conn, user_settings(conn, uid), uid)


def catch_up(settings) -> None:
    """As the site starts: what is due for people's boards is looked into in the background, not only at the next round."""
    from . import db

    def work() -> None:
        conn = db.connect(settings.db_path)
        try:
            every_round(conn, settings)
        except Exception:  # noqa: BLE001 - the next round does it
            pass
        finally:
            conn.close()

    if settings.glm_api_key:
        threading.Thread(target=work, name="research-catch-up", daemon=True).start()


_pool = ThreadPoolExecutor(AT_ONCE, thread_name_prefix="research")
_failed: dict[str, float] = {}  # a lookup that broke isn't begun again at every visit
_lock = threading.Lock()


def start(conn: sqlite3.Connection, settings, job_id: int) -> bool:
    """Someone opened this job: what is due for it and its company is looked up in the background. True while anything
    is being looked up."""
    row = conn.execute("SELECT company_id FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        return False
    if not settings.glm_api_key:
        return looking(conn, row["company_id"], job_id)
    keys = [k for k, is_due in ((f"c{row['company_id']}", bool(company_due(facts(conn, row["company_id"])))),
                                (f"j{job_id}", job_due(conn, job_id))) if is_due]
    if keys and _today(conn) >= A_DAY:
        return looking(conn, row["company_id"], job_id)

    def work(key: str) -> None:
        from . import db

        try:
            if look_into(settings, key) and key[0] == "c":
                mine = db.connect(settings.db_path)
                try:
                    _follow(mine)
                finally:
                    mine.close()
        except Exception:  # noqa: BLE001 - the page says it couldn't be read; the next round tries again
            _failed[key] = time.monotonic()
        finally:
            with _lock:
                _asked.discard(key)

    begun = False
    for key in keys:
        with _lock:
            if key in _asked or time.monotonic() - _failed.get(key, -1e9) < CLAIM_MINUTES * 60:
                begun = begun or key in _asked
                continue
            _asked.add(key)
        _pool.submit(work, key)
        begun = True
    return begun or looking(conn, row["company_id"], job_id)


_asked: set[str] = set()  # waiting in this process, or being looked up


# ---------- for the page ----------
LEVEL_TEXT = {"good": "良好", "mid": "中等", "warn": "偏低"}


def on_page(conn: sqlite3.Connection, job, f: dict | None = None) -> dict:
    """What the job page shows of all this for one job (a jobs row with company_id): `logo`, `moves`, `reputation`,
    `freedom`, `pay`, `interview`; None for a part not looked up yet, empty when there was nothing to find."""
    f = facts(conn, job["company_id"]) if f is None else f
    j = conn.execute("SELECT pay, interview, checked_at FROM job_facts WHERE job_id = ?", (job["id"],)).fetchone()
    pays = json.loads(j["pay"] or "[]") if j else []
    low, high = ([y[i] for p in pays if (y := p.get("year")) and y[i]] for i in (0, 1))
    return {
        "logo": f"/api/logos/{job['company_id']}?v={re.sub(r'\D', '', f['logo_at'])}" if f.get("logo") else None,
        "moves": (f.get("moves") or []) if f.get("moves_at") or f.get("moves") else None,
        "reputation": (f.get("reputation") or {}) if f.get("reviews_at") or f.get("reputation") else None,
        "freedom": (f.get("freedom") or {}) if f.get("reviews_at") or f.get("freedom") else None,
        # What most of them pay: the middle of the lows and of the highs, so one outlier doesn't stretch it.
        "pay": {"refs": pays, "year": [round(median(low)), round(median(high)) if high else None] if low else None}
        if j and j["checked_at"] else None,
        "interview": (json.loads(j["interview"]) if j["interview"] else {}) if j and j["checked_at"] else None,
        "at": f.get("reviews_at"),
    }


def for_assistant(facts_on_page: dict) -> str:
    """The same for Ask Me, as text."""
    lines = []
    for key, label in (("reputation", "公司风评"), ("freedom", "自由度")):
        part = facts_on_page.get(key)
        if part and part.get("points"):
            score = f"（{part['score']} 分）" if part.get("score") is not None else ""
            lines.append(f"{label}{score}：{part.get('summary') or ''} " + "；".join(
                f"{p['text']}（来源：{'、'.join(s['name'] for s in p['from'])}）" for p in part["points"]))
    if facts_on_page.get("moves"):
        lines.append("公司动态：" + "；".join(f"{m['date']} {m['text']}" for m in facts_on_page["moves"]))
    if (facts_on_page.get("pay") or {}).get("refs"):
        lines.append("该岗位未公开薪资，可比岗位：" + "；".join(f"{r['company'] or '公司未注明'} {r['title']} {r['pay']}" for r in facts_on_page["pay"]["refs"]))
    if (facts_on_page.get("interview") or {}).get("points"):
        lines.append("面试：" + "；".join(p["text"] for p in facts_on_page["interview"]["points"]))
    return "\n".join(lines)

