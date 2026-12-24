"""What the job page says beyond the posting, looked up on the public web once and kept for everyone (company_facts,
job_facts):

- the company's icon and its recent news (公司动态), from its official site; its LinkedIn posts where the site has none;
- what people who work there say of it: 公司风评 and 自由度, a score and a few points each. From web pages, Blind's
  ratings and 脉脉职言;
- for a job that doesn't say what it pays, comparable jobs that do; and how its interviews go.

Every point names the page it comes from; one that can't is dropped, and with too little to go on there is no score and
the page says so. The searching and summing up is the server's Claude Code's (websearch.look_up), whose answers may only
name pages it saw; when it is away, GLM's search and model do it, which costs. LinkedIn and 脉脉 are only read in
someone's own login, a few companies a look (agent_run.py).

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

from . import research_prompts as ask
from .collectors import detect_ats
from .company_site import (SOCIAL, Page, Picture, articles, as_png, describe, domain_of, favicon, fetch, github_icon, home, icon, is_news,
                           names_itself, news_links, readable, text_of, turns_away, updates)
from .db import now_iso
from .llm import GLMClient, LLMError
from .names import GENERIC, HAN, name_key, nameless, names_of
from .normalize import parse_time
from .pay_refs import comparable, line_of, singapore, year_of
from .prefs import LOW_FREEDOM
from .websearch import Found, look_up, search

DAYS = {"site": 180, "logo": 90, "moves": 14, "reviews": 30, "job": 30}  # looked up again after
AGAIN_DAYS = 7  # an icon that wasn't found, comparable pay that wasn't there
# What was found about companies before this is looked up again: until then paid searches brought many poor pages, and
# manuals passed for news.
COMPANIES_SINCE = "2026-12-23T10:00:00+00:00"
COMPANIES_A_ROUND = 12
JOBS_A_ROUND = 15
A_DAY = 80  # companies and jobs looked into in a day, whoever opens them
AT_ONCE = 3
PAGES_DRAWN = 3  # in the server's browser, for one company's news
SHOWN_REFS = 5
POINTS = 4
CLAIM_MINUTES = 30  # a lookup may stand in line for the searching (askme_bridge.py)
# Blind checks for programs, some networks' at once: its pages are read one by one with a pause, and when it checks, it is
# left alone for some hours.
BLIND_PAUSE = 6
BLIND_RESTS_HOURS = 6
_blind_turn = threading.Lock()
_blind_last = _blind_rests = 0.0

SITE_NAMES = {
    "zhihu.com": "知乎", "nowcoder.com": "牛客", "maimai.cn": "脉脉", "xiaohongshu.com": "小红书", "v2ex.com": "V2EX",
    "glassdoor": "Glassdoor", "indeed": "Indeed", "teamblind.com": "Blind", "openwork.jp": "OpenWork", "vorkers.com": "OpenWork",
    "jobplanet.co.kr": "JobPlanet", "kanzhun.com": "看准网", "zhipin.com": "BOSS直聘", "liepin.com": "猎聘", "sohu.com": "搜狐",
    "36kr.com": "36氪", "weixin.qq.com": "微信公众号", "qq.com": "腾讯网", "163.com": "网易", "baidu.com": "百度", "csdn.net": "CSDN",
    "bilibili.com": "哔哩哔哩", "douban.com": "豆瓣", "weibo.com": "微博", "sina.com.cn": "新浪", "toutiao.com": "今日头条",
    "reddit.com": "Reddit", "levels.fyi": "Levels.fyi", "linkedin.com": "领英", "juejin.cn": "掘金", "huxiu.com": "虎嗅",
    "mycareersfuture.gov.sg": "MyCareersFuture", "comparably.com": "Comparably", "ambitionbox.com": "AmbitionBox",
    "en-hyouban.com": "エン カイシャの評判", "jobtalk.jp": "転職会議", "thepaper.cn": "澎湃新闻", "1point3acres.com": "一亩三分地",
    "eastmoney.com": "东方财富网", "xueqiu.com": "雪球", "hupu.com": "虎扑", "51cto.com": "51CTO", "cnblogs.com": "博客园", "jianshu.com": "简书",
    "jiemian.com": "界面新闻", "yicai.com": "第一财经", "caixin.com": "财新", "latepost.com": "晚点 LatePost", "geekpark.net": "极客公园", "ithome.com": "IT之家",
    "sina.cn": "新浪", "ifeng.com": "凤凰网", "stcn.com": "证券时报", "cls.cn": "财联社", "infoq.cn": "InfoQ", "x.com": "X", "medium.com": "Medium",
    "github.com": "GitHub", "51.ca": "加国无忧", "businessinsider.com": "Business Insider", "informationweek.com": "InformationWeek",
    "openmoney.jp": "OpenMoney", "careerconnection.jp": "キャリコネ", "ycombinator.com": "Hacker News", "wikipedia.org": "维基百科", "bloomberg.com": "彭博社", "reuters.com": "路透社", "techcrunch.com": "TechCrunch",
}


def site_name(url: str, said: str = "") -> str:
    host = (urlparse(url).hostname or "").lower()
    known = lambda part: host == part or host.endswith("." + part) or "." not in part and part in host  # noqa: E731
    return next((label for part, label in SITE_NAMES.items() if known(part)), None) or said.strip()[:16] or domain_of(url)


# No sources for what is said about a company: posts on picture and video sites, and addresses that only lead elsewhere.
_POSTS = {"instagram.com", "facebook.com", "threads.net", "tiktok.com", "pinterest.com", "youtube.com", "youtu.be"}
_LEADS_ON = re.compile(r"//(?:[\w-]+\.)*(?:google\.[a-z.]+/(?:goto|url|search|amp|rss)|bing\.com/(?:ck|search)|baidu\.com/(?:link|s)\b|t\.co/)", re.I)


def citable(url: str | None) -> bool:
    return bool(url) and domain_of(url) not in _POSTS and not _LEADS_ON.search(url)


def _cited(review: dict | None) -> dict | None:
    """What was found, as it may be shown: points with a source one can go by, and None when that leaves none. Rules made
    later hold for what is kept already."""
    if not review or not review.get("points"):
        return review
    points = [{**p, "from": [{**s, "name": site_name(s["url"], s["name"])} for s in p["from"] if citable(s["url"])]} for p in review["points"]]
    points = [p for p in points if p["from"]]
    return {**review, "points": points} if points else None


def _named(names: list[str], page: Page) -> bool:
    """Whether a page calls itself by one of these names, in its title or its address."""
    said = name_key(names_itself(page) + " " + domain_of(page.url))
    return any(name_key(n) in said for n in names if len(name_key(n)) >= (2 if HAN.search(n) else 4))


# ---------- what is kept ----------
_JSON = ("about", "moves", "reputation", "freedom", "heard")


def facts(conn: sqlite3.Connection, company_id: int) -> dict:
    """What is kept about a company; `logo` only says whether there is one (picture())."""
    row = conn.execute("""SELECT company_id, site, about, site_at, logo IS NOT NULL AS logo, logo_at, moves, moves_at, reputation,
                                 freedom, reviews_at, heard FROM company_facts WHERE company_id = ?""", (company_id,)).fetchone()
    f = {k: (json.loads(row[k]) if row[k] else None) if k in _JSON else row[k] for k in row.keys()} if row else {}
    return {**f, "reputation": _cited(f["reputation"]), "freedom": _cited(f["freedom"])} if f else f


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
        out[r["company_id"]] = {k: (_cited(json.loads(r[k])) or {}).get("score") if r[k] else None for k in ("reputation", "freedom")}
    return out


def _old(at: str | None, days: float) -> bool:
    seen = parse_time(at)
    return not seen or datetime.now(timezone.utc) - seen > timedelta(days=days)


def company_due(f: dict) -> list[str]:
    """The parts of a company's facts to look up now."""
    due = [part for part in ("site", "logo", "moves", "reviews")
           if _old(f.get(f"{part}_at"), DAYS[part]) or f[f"{part}_at"] < COMPANIES_SINCE]
    if "logo" not in due and not f.get("logo") and _old(f.get("logo_at"), AGAIN_DAYS):
        due.append("logo")
    return due


def job_due(conn: sqlite3.Connection, job_id: int) -> bool:
    r = conn.execute("""SELECT j.content_hash AS now, j.salary_raw, f.* FROM jobs j LEFT JOIN job_facts f ON f.job_id = j.id
                        WHERE j.id = ?""", (job_id,)).fetchone()
    if not r:
        return False
    no_pay_yet = not year_of(r["salary_raw"]) and not json.loads(r["pay"] or "[]")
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
        self.pages: dict[str, Page | None] = {}  # read once: some sites turn away whoever asks again and again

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

    def _look_up(self, purpose: str, prompt: str) -> Found | None:
        return look_up(prompt, conn=self.conn, purpose=purpose)

    def _page(self, url: str | None) -> Page | None:
        if url and url not in self.pages:
            page = self.pages[url] = home(self.http, url)
            if page:
                self.pages.setdefault(page.url, page)
        return self.pages.get(url)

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
        out = self._ask("company-site", ask.SITE.format(name=c["name"], known=known, how=""))
        if out is None:
            return  # tried again next time
        own = [*map(_own_site, [c["careers_url"], *(j["apply_url"] for j in jobs)])]
        about = _about(c, out)
        site = self._first_of_theirs(c["name"], about["names"], known, [_address(out.get("site")), *own])
        if not site:  # one the model doesn't know by heart
            found = self._look_up("company-site", ask.SITE.format(name=c["name"], known=known, how=ask.SITE_SEARCHES))
            if found:
                about = _about(c, {**out, **{k: v for k, v in found.data.items() if v}})
                others = [_address(found.data.get("site"))]
            else:
                others = [_own_site(p["url"]) for p in self._search(f"{about['names'][0] if about['names'] else c['name']} 公司 官网", recency="noLimit")]
            site = self._first_of_theirs(c["name"], about["names"], known, list(dict.fromkeys(filter(None, others)))[:4])
        _keep(self.conn, "company_facts", c["id"], site=site, about=about, site_at=now_iso())

    def _first_of_theirs(self, name: str, names: list[str], known: str, urls: list[str | None]) -> str | None:
        for url in dict.fromkeys(filter(None, urls)):
            page = self._page(url)
            if page and self._theirs(name, names, page, known):
                return page.url.split("?")[0]
            # A site that is there but not for programs is still theirs when its address is their name.
            if not page and any(name_key(n) in name_key(domain_of(url)) for n in names if n.isascii() and len(name_key(n)) >= 4) \
                    and turns_away(self.http, url):
                return url
        return None

    def _theirs(self, name: str, names: list[str], page: Page, known: str = "") -> bool:
        if _named(names, page):
            return True
        out = self._ask("company-site", ask.THEIRS.format(name=name, known=f"（{known}）" if known else "", url=page.url,
                                                             title=names_itself(page), text=text_of(page.html)[:600]), light=True)
        return bool(out) and out.get("theirs") is True

    def _logo(self, c, f: dict) -> None:
        """The largest icon of its own: the site's; Google's copy of it; its GitHub avatar; the one beside its jobs."""
        about, found = f.get("about") or {}, []
        page = self._page(f.get("site"))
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
        beside = (f.get("heard") or {}).get("logo")  # on a job page of BOSS直聘 or 脉脉 (offer_logo)
        if beside and max((p.size for p in found), default=0) < 32:
            resp = fetch(self.http, beside, "image/*")
            found += filter(None, [as_png(resp.content) if resp else None])
        # The largest; of equals the later one: Google keeps the clearest picture of those in a site's .ico.
        best = max(enumerate(found), key=lambda p: (min(p[1].size, 128), p[0]), default=(0, None))[1]
        _keep(self.conn, "company_facts", c["id"], logo_at=now_iso(), **({"logo": best.data, "logo_type": best.kind} if best else {}))

    def _moves(self, c, f: dict) -> None:
        """公司动态: from its site as programs get it, else as a browser draws it, else what a web search knows of the
        site; and its LinkedIn posts, when someone's look has read them."""
        about, site = f.get("about") or {}, f.get("site")
        page, news = self._page(site), about.get("news")
        if news and domain_of(news) != domain_of(site or ""):  # blog.google: another address, but theirs?
            there = self._page(news)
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
        posts = ((f.get("heard") or {}).get("linkedin") or {}).get("posts") or []
        if site and len(items) + len(posts) < 2:
            found = self._look_up("company-moves", ask.MOVES_SEARCHES.format(name=c["name"], domain=domain_of(site), today=now_iso()[:10]))
            seen = _moves_seen(found, domain_of(site)) if found else []
            if found and not items and not posts:  # summed up already
                _keep(self.conn, "company_facts", c["id"], moves=seen, moves_at=now_iso())
                return
            items += [{"title": m["text"], "url": m["url"], "date": m["date"], "about": "", "source": m["source"]} for m in seen]
            for r in [] if found else self._search(f"{c['name']} 新闻 动态 发布", domain=domain_of(site)):
                day = str(r["date"])[:10]
                if re.fullmatch(r"20\d\d-\d\d-\d\d", day) and is_news(r["url"]) and all(r["url"] != i["url"] for i in items):
                    items.append({"title": r["title"][:160], "url": r["url"], "date": day, "about": r["snippet"][:160], "source": "官网"})
        items = sorted(items + [{**p, "source": "领英"} for p in posts], key=lambda i: i["date"], reverse=True)[:24]
        items = describe(self.http, items)
        moves: list[dict] = []
        if items:
            rows = "\n".join(f"{n}. {i['date']} {i['title']}" + (f"｜{i['about']}" if i.get("about") else "") for n, i in enumerate(items, 1))
            out = self._ask("company-moves", ask.MOVES.format(name=c["name"], items=rows))
            if out is None:
                return
            for m in out.get("moves") or []:
                i = _at(items, m.get("n") if isinstance(m, dict) else None)
                if i and (said := _line(m.get("text"), 90)):
                    moves.append({"date": i["date"], "text": said, "url": i["url"], "source": i["source"]})
        moves.sort(key=lambda m: m["date"], reverse=True)
        _keep(self.conn, "company_facts", c["id"], moves=moves[:4], moves_at=now_iso())

    def _reviews(self, c, f: dict) -> None:
        """公司风评 and 自由度: searched and summed up by the server's Claude Code, from what people wrote; or by GLM's
        model from two paid searches. Blind's ratings and 脉脉职言 go in either way, where there are any."""
        about, heard = f.get("about") or {}, (f.get("heard") or {}).get("maimai") or {}
        names = names_of(c["name"], c["short_name"], *(about.get("names") or []))
        rated = self._blind(about.get("blind"), names)
        given = [rated] if rated else []
        if heard.get("said"):
            given.append({"name": "脉脉职言", "url": heard.get("url") or "https://maimai.cn", "date": str(heard.get("at"))[:10],
                          "text": "\n".join(f"- {unsigned(s)}" for s in heard["said"])[:5000]})
        jobs = self.conn.execute("SELECT title, country FROM jobs WHERE company_id = ? AND status = 'open' ORDER BY id DESC LIMIT 40", (c["id"],)).fetchall()
        country = next(iter(Counter(j["country"] for j in jobs if j["country"]).most_common(1)), (None,))[0]
        said = {"name": c["name"], "points": POINTS, "today": now_iso()[:10],
                "known": f"（又称 {'、'.join(names[1:5])}）" if len(names) > 1 else ""}
        abroad = country and country not in ("中国", "香港", "台湾", "澳门")
        found = self._look_up("company-reviews", ask.REVIEWS.format(
            **said, given="搜索结果和给出的材料" if given else "搜索结果", cite=ask.ADDRESS + ("，或材料编号 M1、M2" if given else ""),
            example='"https://……"', materials=_material_rows(given, "M"), how=ask.REVIEWS_SEARCHES.format(
                teams=f"，以及招聘岗位所在的部门（正在招聘：{'；'.join(dict.fromkeys(j['title'][:40] for j in jobs[:3]))}）" if jobs else "",
                language=f"它主要在{country}招聘，请同时用当地语言或英文搜索。" if abroad else "")))
        if found:
            data, rows = found.data, given
        else:
            pages = [p for query in self._review_queries(c, names, country) for p in self._search(query)]
            rows = given + [{"name": site_name(p["url"], p["site"]), "url": p["url"], "date": str(p["date"])[:10],
                             "text": f"{p['title']}：{p['snippet'][:700]}"} for p in list({p["url"]: p for p in pages if p["snippet"]}.values())[:16]]
            data = self._ask("company-reviews", ask.REVIEWS.format(
                **said, how="下面是网上关于它的公开材料，每份有编号与来源。", given="材料", cite=ask.NUMBER, example="1, 3",
                materials=_material_rows(rows)), effort="high", max_tokens=8192) if rows else {}
            if data is None:
                return
        _keep(self.conn, "company_facts", c["id"], reviews_at=now_iso(),
              **{k: _review(data.get(k), rows, found) for k in ("reputation", "freedom")})

    def _review_queries(self, c, names: list[str], country: str | None) -> list[str]:
        """Two searches: in the language of where it hires, and in the other one its people write in."""
        zh = next((n for n in names if HAN.search(n)), names[0] if names else c["name"])
        en = next((n for n in names if n.isascii()), zh)
        chinese, other = f"{zh} 员工评价 工作氛围 加班 作息", f"{en} employee reviews culture work life balance"
        if country in ("中国", "香港", "台湾", "澳门") or not country:
            return [chinese, f"{zh} 工作体验 管理 晋升 裁员"] if HAN.search(c["name"]) else [chinese, other]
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
        words = self._ask("job-words", ask.WORDS.format(title=j["title"], jd=jd[:900] or "（未提供）"), light=True) or {}
        zh, en = ([w.strip() for w in words.get(k) or [] if isinstance(w, str) and w.strip()][:4] for k in ("zh", "en"))
        name = next((n for n in names_of(j["company"], *(about.get("names") or [])) if HAN.search(n)), j["company"])
        unpaid, met = not year_of(j["salary_raw"]), not nameless(j["company"])
        refs = comparable(self.conn, j, [*zh, *en]) if unpaid else []
        if unpaid and j["country"] == "新加坡":
            refs = singapore(self.http, [f"{_latin(j['company'], about)} {en[0] if en else ''}".strip(), *en]) + refs
        size = "，".join(filter(None, [j["company_type"], j["company_size"]]))
        said = {"title": j["title"], "company": j["company"] + (f"（{size}）" if size else ""), "city": j["city"] or j["location_raw"] or "未注明",
                "jd": jd[:2500] or "（未提供）", "tasks": "两件事" if unpaid and met else "一件事"}
        pay = ask.PAY.format(n=SHOWN_REFS, rows="\n".join(f"{n}. {line_of(r)}" for n, r in enumerate(refs, 1)) or "（没有）") if unpaid else ""
        copied = {"company": "……", "title": "……", "city": "……", "pay": "……", "why": "……"}
        shape = lambda where, source: json.dumps({  # noqa: E731
            **({"pay": [{"n": "岗位编号", "why": "……"}, {where: "……", **copied}]} if unpaid else {}),
            **({"interview": {"summary": "……", "points": [{"text": "……", "from": [source]}]}} if met else {})}, ensure_ascii=False)
        data, web, pages, found = {}, [], [], None
        if unpaid or met:
            found = self._look_up("job-research", ask.JOB.format(
                **said, pay=pay + (ask.PAY_SEARCHES if unpaid else ""), schema=shape("url", "https://……"),
                interview=ask.INTERVIEW_SEARCHES.format(name=name, points=POINTS, cite=ask.ADDRESS) if met else ""))
            data = found.data if found else None
        if data is None:
            web = self._search(f"{j['city'] or j['country'] or ''} {(zh or [j['title']])[0]} 招聘 薪资 月薪 年薪") if unpaid and len(refs) < 8 else []
            pages = self._search(f"{name} {(zh or [j['title']])[0]} 面试 流程 面经") if met else []
            data = self._ask("job-research", ask.JOB.format(
                **said, pay=pay + (ask.PAY_GIVEN.format(rows=_page_rows(web, "P", 700)) if web else ""), schema=shape("page", "1"),
                interview=ask.INTERVIEW_GIVEN.format(points=POINTS, cite=ask.NUMBER, rows=_page_rows(pages, "", 900)) if pages else ""),
                effort="high", max_tokens=8192) if refs or web or pages else {}
            if data is None:
                return
        _keep(self.conn, "job_facts", job_id, content_hash=j["content_hash"], pay=_picked(data.get("pay"), refs, web, found) if unpaid else [],
              interview=_review(data.get("interview"), [{"name": site_name(p["url"], p["site"]), "url": p["url"]} for p in pages], found, scored=False),
              checked_at=now_iso())


# ---------- reading the model's answers ----------
def _line(value, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _at(items: list, n):
    """Item n of a list numbered from 1 (or P1, M1)."""
    try:
        i = int(str(n).strip().lstrip("PpMm"))
    except ValueError:
        return None
    return items[i - 1] if 1 <= i <= len(items) else None


def _address(value) -> str | None:
    value = str(value or "").strip()
    return value if re.fullmatch(r"https?://\S{4,200}", value) else None


def _about(c, out: dict) -> dict:
    """The model's answer about who a company is, kept to what can be used."""
    text = lambda k, rx: v if re.fullmatch(rx, v := str(out.get(k) or "").strip()) else ""  # noqa: E731
    names = names_of(c["name"], c["short_name"])
    for n in out.get("names") or []:  # as the model writes them: 甲乙（杭州）信息技术有限公司 is one name
        if isinstance(n, str) and 2 <= len(name_key(n)) <= 40 and name_key(n) not in {name_key(x) for x in names} | GENERIC:
            names.append(n.strip())
    return {"names": names[:8], "news": _address(out.get("news")) or "", "linkedin": text("linkedin", r"[\w%.-]{2,80}").strip("/"),
            "github": text("github", r"[\w-]{1,39}"), "blind": text("blind", r"[\w%.&-]{2,60}")}


def _review(out, rows: list[dict], found: Found | None = None, scored: bool = True) -> dict | None:
    """A score, a summary and points with the pages they come from (one of `rows` by its number, or one that `found`
    really saw); None without a point that has one."""
    points = []
    for p in (out.get("points") if isinstance(out, dict) else None) or []:
        if not isinstance(p, dict):
            continue
        named = {}
        for n in p.get("from") if isinstance(p.get("from"), list) else [p.get("from")]:
            url = found.page(n) if found else None
            row = {"name": site_name(url), "url": url} if url else _at(rows, n)
            if row and citable(row["url"]):
                named[row["url"]] = {"name": row["name"], "url": row["url"]}
        text = _line(p.get("text"), 100)
        if text and named:
            points.append({"text": text, "from": list(named.values())[:3]})
    if not points:
        return None
    kept = {"summary": _line(out.get("summary"), 140), "points": points[:POINTS]}
    if not scored:
        return kept
    score = out.get("score")
    fine = isinstance(score, (int, float)) and not isinstance(score, bool) and 0 <= score <= 100
    several = len({s["url"] for p in points for s in p["from"]}) >= 2 or any(s["name"] == "Blind" for p in points for s in p["from"])
    return {"score": round(score) if fine and several else None, **kept}


def _picked(out, refs: list[dict], web: list[dict], found: Found | None = None) -> list[dict]:
    """The comparable jobs the model chose. One it read on a web page must stand there: the numbers of its pay do."""
    kept: list[dict] = []
    for p in out if isinstance(out, list) else []:
        if not isinstance(p, dict):
            continue
        ref = _at(refs, p.get("n")) if p.get("n") else None
        page = _at(web, p.get("page")) if p.get("page") else None
        url = page["url"] if page else found.page(p.get("url")) if found and p.get("url") else None
        if not ref and url:
            pay, text = _line(p.get("pay"), 40), f"{page['title']} {page['snippet']}" if page else found.read
            numbers = re.findall(r"\d+(?:[.,]\d+)*", pay)
            if not numbers or not year_of(pay) or not all(n in text for n in numbers) or not _line(p.get("title"), 60):
                continue
            ref = {"company": _line(p.get("company"), 40), "title": _line(p.get("title"), 60), "city": _line(p.get("city"), 20), "pay": pay,
                   "about": "", "url": url, "source": site_name(url, page["site"] if page else "")}
        if ref and all(ref["url"] != k["url"] for k in kept):
            kept.append({**ref, "year": year_of(ref["pay"]), "why": _line(p.get("why"), 70)})
    return sorted(kept[:SHOWN_REFS], key=lambda k: not k["company"])  # named employers first: their size can be compared


def _moves_seen(found: Found, domain: str) -> list[dict]:
    """News a search brought: only from the company's own site or LinkedIn, dated as the search says."""
    moves = []
    for m in found.data.get("moves") or []:
        url, day = (found.page(m.get("url")), str(m.get("date") or "")) if isinstance(m, dict) else (None, "")
        text = _line(m.get("text"), 90) if url else ""
        if text and re.fullmatch(r"20\d\d-\d\d-\d\d", day) and _dated(day, f"{url} {found.read}") and (
                domain_of(url) == domain and is_news(url) or "linkedin.com/" in url):
            moves.append({"date": day, "text": text, "url": url, "source": "领英" if "linkedin.com/" in url else "官网"})
    return sorted(moves, key=lambda m: m["date"], reverse=True)[:4]


def _dated(day: str, text: str) -> bool:
    """Whether a text gives this day, in one of the usual ways."""
    y, m, d = day.split("-")
    month = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[int(m) - 1] if 1 <= int(m) <= 12 else "?"
    return bool(re.search(rf"{y}\s*[-/.年]?\s*0?{int(m)}\s*[-/.月]?\s*0?{int(d)}(?!\d)|{month}[a-z]*\.?\s+0?{int(d)}(?:st|nd|rd|th)?,?\s+{y}|"
                          rf"0?{int(d)}\s+{month}[a-z]*\.?,?\s+{y}", text, re.I))


def _material_rows(rows: list[dict], mark: str = "") -> str:
    return "\n\n".join(f"[{mark}{n}] {r['name']}{'，' + r['date'] if r.get('date') else ''}\n{r['text']}" for n, r in enumerate(rows, 1))


def _page_rows(pages: list[dict], mark: str, limit: int) -> str:
    return "\n\n".join(f"[{mark}{n}] {site_name(p['url'], p['site'])}{'，' + str(p['date'])[:10] if p['date'] else ''}｜{p['title']}\n"
                       f"{p['snippet'][:limit]}" for n, p in enumerate(pages, 1))


def _front(url: str | None) -> str | None:
    """The home page of the site an address is on."""
    host = urlparse(url or "").hostname or ""
    return f"https://{'www.' if host.count('.') > 1 or host.startswith('www.') else ''}{domain_of(url)}" if host else None


def _own_site(url: str | None) -> str | None:
    """The home page of the site an address is on, when that is a company's own rather than a hiring system's."""
    from .following import is_job_board

    return None if detect_ats(url)[0] != "generic" or domain_of(url or "") in SOCIAL or is_job_board(url) else _front(url)


def icon_of(http: httpx.Client, name: str, *urls: str | None) -> Picture | None:
    """The icon of a company that isn't read yet (推荐新公司), from its own site: one that calls itself by the company's
    name. Someone else's icon is worse than none."""
    from .following import is_job_board

    names = names_of(name, *re.findall(r"[一-鿿]{2,}|[A-Za-z0-9][\w.&' -]+", name))
    sites: dict[str, list[str]] = {}
    for url in filter(None, urls):
        if (front := _front(url)) and domain_of(url) not in SOCIAL and not is_job_board(url):
            # Its page on a hiring system bears its name too, and says nothing about whose site that is.
            sites.setdefault(front, []).extend([url] if detect_ats(url)[0] == "generic" else [])
    for front, others in sites.items():
        pages = [p for p in (home(http, u) for u in dict.fromkeys([front, *others])) if p]
        labels = {part for p in pages for part in (urlparse(p.url).hostname or "").split(".")}
        if not any(_named(names, p) for p in pages) and not labels & {name_key(n) for n in names}:
            continue
        found = [icon(http, pages[0])]
        if not found[0] or found[0].size < 64:
            found.append(favicon(http, urlparse(pages[0].url).hostname or ""))
        if best := max(filter(None, found), key=lambda p: p.size, default=None):
            return best
    return None


def _latin(company: str, about: dict) -> str:
    return next((n for n in names_of(company, *(about.get("names") or [])) if n.isascii()), "")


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
        if site == "maimai" and not any(HAN.search(n) for n in names):
            continue
        out.append({"id": c["id"], "name": next((n for n in names if HAN.search(n)), c["name"]), "names": names,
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


def offer_logo(conn: sqlite3.Connection, company_id: int, url: str | None) -> None:
    """A picture beside the company's name on a page of one of its jobs: its icon, where nothing better is found. One
    that several companies have is the site's own."""
    if not re.match(r"https://", url or ""):
        return
    others = conn.execute("SELECT company_id, heard FROM company_facts WHERE company_id != ? AND heard LIKE '%\"logo\"%'", (company_id,)).fetchall()
    same = [r for r in others if json.loads(r["heard"]).get("logo") == url]
    for r in same:
        _keep(conn, "company_facts", r["company_id"], heard={k: v for k, v in json.loads(r["heard"]).items() if k != "logo"} or None)
    f = facts(conn, company_id)
    kept = f.get("heard") or {}
    if same or kept.get("logo") == url:
        return
    _keep(conn, "company_facts", company_id, heard={**kept, "logo": url}, **({} if f.get("logo") else {"logo_at": None}))


_POSTER = re.compile(r"^\s*发布者[:：]\s*(\S+)\s*")


def unsigned(said: str) -> str:
    """A post on 脉脉 as the model may read it: 「发布者:产品经理·10年+.某某」 → （产品经理·10年+）. A company's employee
    badge stays; a person's name or nickname goes."""
    m = _POSTER.match(said or "")
    if not m:
        return said
    who = m.group(1)
    kept = who if who.endswith("员工") else who.split(".", 1)[0] if "·" in who.split(".", 1)[0] and "." in who else ""
    return (f"（{kept}）" if kept else "") + said[m.end():]


def heard(conn: sqlite3.Connection, company_id: int, site: str, **found) -> None:
    """Keeps what a site says about a company, and has the summary it belongs to drawn again."""
    if found.get("said"):
        found = {**found, "said": [unsigned(s) for s in found["said"]]}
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
             AND NOT EXISTS (SELECT 1 FROM user_actions a WHERE a.user_id = u.user_id AND a.job_id = j.id AND a.kind = 'hide')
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
            conn.execute("DELETE FROM meta WHERE key LIKE 'looking:%'")  # whatever was under way ended with the last start
            conn.commit()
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

