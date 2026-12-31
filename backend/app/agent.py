"""The agent on sites you log in to (BOSS直聘, 脉脉, LinkedIn, 小红书, 一亩三分地), and the 数据源 page.

Every account logs in with its own account on those sites, once, on the board, in the server's browser (browser.py);
the login is kept for that account alone (logins.py). The agent then uses it, slowly, to search and read jobs for that
account (agent_run.py). This module decides what it searches (from the account's preferences), how to read those
sites, which results are worth opening, keeps each account's state and reports, and summarises the sources for the
数据源 page.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from . import logins
from .db import now_iso
from .importer import external_id
from .llm import GLMClient, LLMError
from .names import ANON_LINE, keys_of
from .normalize import ago, parse_time
from .places import place
from .prefs import CAMPUS_TITLE

SGT = timezone(timedelta(hours=8))

# Sites you log in to yourself. `pause` is the wait between two page loads. A community test on real BOSS直聘 accounts
# hit "您的环境存在异常" with 15 s between searches and passed at 30 s, so the helper waits 45 s there.
# How each site is read. Address patterns are tested without the query string, so ids such as securityId never match.
# login_cookies: a cookie the site sets once you are logged in (not confirmed for 脉脉, where the login page is
# watched instead).
SITES = {
    "boss": {
        "name": "BOSS直聘", "max_open": 10, "pause": 45,
        "login": "https://www.zhipin.com/web/user/?ka=header-login", "home": "https://www.zhipin.com/web/geek/job",
        "domain": "zhipin.com", "cookie_url": "https://www.zhipin.com/", "login_cookies": ["wt2"], "cookies_certain": True,
        "job": r"zhipin\.com/job_detail/([\w~-]+)\.html", "canonical": None,
        "login_page": r"zhipin\.com/web/user/?$|zhipin\.com/web/user/login",
        "verify_page": r"zhipin\.com/web/(?:passport|common/security|user/safe)|/(?:verify|captcha)(?:[/.]|$)",
        "verify_text": "环境存在异常|安全验证|请完成验证|异常访问|访问异常|操作过于频繁|操作频繁",
    },
    "maimai": {
        "name": "脉脉", "max_open": 10, "pause": 30,
        "login": "https://maimai.cn/platform/login?to=https%3A%2F%2Fmaimai.cn%2Fn%2Fplatform%2Fjob-list",
        "home": "https://maimai.cn/n/platform/job-list",
        "domain": "maimai.cn", "cookie_url": "https://maimai.cn/", "login_cookies": ["access_token"], "cookies_certain": False,
        "job": r"maimai\.cn/(?:n/job/(?:geo|detail)/([\w-]+)|[^#]*[?&]e?jid=([\w-]+)|[^?#]*job[_/-]?detail[^?#]*)",
        "canonical": None,
        "login_page": r"maimai\.cn/(?:platform/)?login",
        "verify_page": r"maimai\.cn/.*(?:verify|captcha)",
        "verify_text": "安全验证|请完成验证|操作过于频繁|访问过于频繁|异常访问",
    },
    "linkedin": {
        "name": "LinkedIn", "max_open": 10, "pause": 20,
        "login": "https://www.linkedin.com/login", "home": "https://www.linkedin.com/jobs/",
        "domain": "linkedin.com", "cookie_url": "https://www.linkedin.com/", "login_cookies": ["li_at"], "cookies_certain": True,
        "job": r"linkedin\.com/(?:jobs/view/(?:[\w%-]*-)?(\d{6,})|[^#]*[?&]currentJobId=(\d{6,}))",
        "canonical": "https://www.linkedin.com/jobs/view/{id}/",
        "ids": r"(?<!\d)([34]\d{9})(?!\d)",  # its lists may be drawn without links: the job's number is in the card's attributes
        "scroll": True,  # and only the cards in view are filled in
        "login_page": r"linkedin\.com/(?:login|uas/login|authwall|signup)",
        "verify_page": r"linkedin\.com/checkpoint",
        "verify_text": "security verification|quick security check|安全验证",
    },
    "xhs": {
        "name": "小红书", "max_open": 8, "pause": 45,
        "login": "https://www.xiaohongshu.com/explore", "home": "https://www.xiaohongshu.com/explore",
        "domain": "xiaohongshu.com", "cookie_url": "https://www.xiaohongshu.com/",
        "login_cookies": ["web_session"], "cookies_certain": False,
        "job": r"xiaohongshu\.com/(?:explore|discovery/item|search_result)/([\da-f]+)",
        "canonical": "https://www.xiaohongshu.com/explore/{id}",
        "scroll": True,
        "login_page": r"xiaohongshu\.com/login",
        "verify_page": r"xiaohongshu\.com/website-login/(?:error|captcha)|/(?:captcha|verify)(?:[/.]|$)",
        "verify_text": "安全验证|请完成验证|访问频繁|操作过于频繁|异常访问|滑块验证",
    },
    "1p3a": {
        "name": "一亩三分地", "max_open": 10, "pause": 35,
        "login": "https://www.1point3acres.com/bbs/member.php?mod=logging&action=login",
        "home": "https://www.1point3acres.com/bbs/",
        "domain": "1point3acres.com", "cookie_url": "https://www.1point3acres.com/",
        "login_cookies": [], "cookies_certain": False,
        "job": r"1point3acres\.com/bbs/thread-(\d+)-\d+-\d+\.html",
        "canonical": "https://www.1point3acres.com/bbs/thread-{id}-1-1.html",
        "login_page": r"1point3acres\.com/bbs/member\.php\?mod=logging",
        "verify_page": r"1point3acres\.com/.*(?:cf_chl|challenge|captcha)",
        "verify_text": "Just a moment|安全验证|请完成验证|人机验证|Verify you are human",
    },
}
RUN_STATUSES = {"ok", "nothing", "login", "verify", "stopped", "error"}

# What these sites say about a company (research.py), a few companies after a look's jobs: 脉脉's anonymous posts (职言)
# that name it, and its own posts on LinkedIn. Read like a list of jobs, with these patterns instead.
TALK = {
    "maimai": {"phase": "查阅公司评价", "url": "https://maimai.cn/web/search_center?type=gossip&query={name}&highlight=true",
               "job": r"maimai\.cn/[^?#]*gossip_detail[^#]*?[?&](?:e?gid|gossip_id)=([\w-]+)", "canonical": None,
               "around": "实名动态|职言交流|违法不良信息|举报电话"},  # the page's own tabs and footer, which repeat the search word
    "linkedin": {"phase": "查阅公司动态", "url": "https://www.linkedin.com/company/{slug}/posts/?feedView=all",
                 "job": r"linkedin\.com/feed/update/urn:li:(?:activity|share|ugcPost):(\d{15,20})",
                 "canonical": "https://www.linkedin.com/feed/update/urn:li:activity:{id}/",
                 "ids": r"urn:li:(?:activity|share|ugcPost):(\d{15,20})"},
}
TALK_COMPANIES = 3  # a look

# Search words for the board's first account's AI directions; anyone else's directions and keywords are searched as
# they are written.
KW_CN = {"后训练": "后训练", "自进化 Harness": "Agent", "强化学习": "强化学习", "大模型算法": "大模型算法",
         "模型评测": "大模型评测", "推理与平台": "大模型推理", "安全与对齐": "大模型安全"}
KW_EN = {"后训练": '"post-training"', "自进化 Harness": '"AI agent"', "强化学习": '"reinforcement learning"',
         "大模型算法": "LLM", "模型评测": '"LLM evaluation"', "推理与平台": '"LLM inference"', "安全与对齐": '"AI safety"'}
LINKEDIN_PER_LOOK = 3  # regions searched per look, in rotation
# 脉脉's site has a job list to leaf through (kind of work, city) and no keyword search: since late 2026 its search page
# only finds posts and people. The list is in no useful order, so each look goes on where the last one stopped.
MAIMAI_PAGES = 8  # list pages per look, 50 jobs each
MAIMAI_KINDS = [  # its kinds of work, by words in someone's directions and keywords
    ("ai", "人工智能", r"算法|大模型|机器学习|深度学习|人工智能|强化学习|多模态|后训练|预训练|推理|\bai\b|\bml\b|\brl\b|llm|agent|nlp|视觉"),
    ("semiconductor", "芯片", r"芯片|半导体|集成电路|\bic\b|\bsoc\b|流片|封装"),
    ("biomedicine", "生物医药", r"医药|药物|生物|临床|医学|制药"),
    ("product", "产品", r"产品|product manager"),
    ("operations", "运营", r"运营|operations"),
    ("design", "设计策划", r"设计|策划|\bux\b|\bui\b|美术|designer"),
    ("marketing", "市场销售", r"市场|销售|商务|品牌|营销|\bbd\b|marketing|sales"),
    ("manufacturing", "智能制造", r"制造|工艺|机械|生产|供应链|质量"),
    ("development", "研发技术", r"开发|工程师|研发|前端|后端|测试|运维|架构|程序|developer|engineer"),
]
MAIMAI_CITIES = ("北京", "上海", "深圳", "杭州", "广州", "成都", "苏州", "厦门", "武汉", "南京", "青岛")
LOOKS = ((9, 30), (15, 30))  # Singapore time: the agent (and X) look twice a day; deploy/jobboard.cron agrees
WEB_EVERY_HOURS = 3  # company careers sites are read this often
_TIMES = "、".join(f"{h}:{m:02d}" for h, m in LOOKS)
SCHEDULE = {"web": f"每 {WEB_EVERY_HOURS} 小时", "x": f"每日 {_TIMES}", "login": f"每日 {_TIMES}"}  # for the 数据源 page


# Runs inside a page, called with the site's patterns. Reads, never clicks or types.
READ_PAGE_JS = r"""
function (jobSrc, canonical, loginSrc, verifySrc, verifyTextSrc, list, idSrc, names, aroundSrc) {
  const address = location.origin + location.pathname;
  const text = document.body ? document.body.innerText : "";
  const out = { url: location.href, title: document.title, length: text.length, blocked: null };
  if (new RegExp(loginSrc, "i").test(address)) out.blocked = "login";
  else if (new RegExp(verifySrc, "i").test(address)) out.blocked = "verify";
  else {
    // Only a verification box you could actually see counts; hidden containers are left alone.
    const boxes = document.querySelectorAll('iframe[src*="captcha" i], [class*="captcha" i], [id*="captcha" i], [class*="geetest" i], [class*="nc_wrapper" i]');
    if ([...boxes].some(el => { const r = el.getBoundingClientRect(); return r.width * r.height > 3000; })) out.blocked = "verify";
  }
  const verifyText = new RegExp(verifyTextSrc, "i");
  if (!list) {
    if (!out.blocked && text.length < 1500 && verifyText.test(text)) out.blocked = "verify";
    out.text = text.slice(0, 60000);
    // What the page tells search engines about its job (schema.org JobPosting), when it does.
    for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
      try {
        const data = JSON.parse(s.textContent);
        const p = [].concat(data["@graph"] || data).find(x => x && x["@type"] === "JobPosting");
        if (!p) continue;
        const at = [].concat(p.jobLocation || [])[0], a = at && at.address;
        out.about = { title: p.title, company: p.hiringOrganization && p.hiringOrganization.name, posted: p.datePosted,
          logo: typeof (p.hiringOrganization && p.hiringOrganization.logo) === "string" ? p.hiringOrganization.logo : "",
          city: typeof a === "string" ? a : a ? [a.addressLocality, a.addressRegion, a.addressCountry].filter(x => typeof x === "string").join(", ") : "",
          description: String(p.description || "").slice(0, 60000) };
      } catch (e) { /* not JSON */ }
    }
    // The company's picture beside the job: square, small, and in a block that says it is about the company. People's
    // portraits and the site's own logo are not.
    const pic = [...document.images].find(i => /^https:/.test(i.src) && i.naturalWidth >= 40 && i.naturalWidth <= 800 && Math.abs(i.naturalWidth - i.naturalHeight) <= i.naturalWidth * 0.3
      && !i.closest("header, nav, footer") && (/company[-_]?logo/i.test(i.src) || i.closest("[class*=company i], [ka*=company i], [class*=brand i]")) && !/avatar|portrait|head(?:img|pic)|photo/i.test(i.src + " " + i.className));
    out.logo = (out.about && out.about.logo) || (pic ? pic.src : "");
    return out;
  }
  const job = new RegExp(jobSrc, "i");
  const keyOf = href => { const m = job.exec(href); return m ? (m.slice(1).find(Boolean) || href.split(/[?#]/)[0]) : null; };
  const seen = new Set();
  const cards = [];
  for (const a of document.querySelectorAll("a[href]")) {
    const key = keyOf(a.href);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    // The card is the largest block around the link that holds no other job's link.
    let card = a;
    for (let el = a.parentElement, i = 0; el && el !== document.body && i < 6; el = el.parentElement, i += 1) {
      if ([...el.querySelectorAll("a[href]")].some(x => { const k = keyOf(x.href); return k && k !== key; })) break;
      card = el;
    }
    const url = canonical && /^\d+$/.test(key) ? canonical.replace("{id}", key) : a.href;
    cards.push({ url, text: (card.innerText || "").trim().slice(0, 400) });
    if (cards.length >= 80) break;
  }
  if (idSrc && canonical) {
    // A list without links: each card is the element with one job's number in its attributes and a card's worth of text.
    const ids = new RegExp(idSrc, "g"), best = new Map();
    for (const el of [...document.querySelectorAll("body *")].slice(0, 20000)) {
      const found = new Set();
      for (const a of el.attributes) if (!/^(class|style|d|src|srcset)$/.test(a.name) && a.value.length < 2000) for (const m of a.value.matchAll(ids)) found.add(m[1]);
      if (found.size !== 1) continue;
      const id = [...found][0], words = (el.innerText || "").trim();
      if (seen.has(id) || words.length < 15 || words.length > 900) continue;
      if (words.length > (best.get(id) || "").length) best.set(id, words);
    }
    for (const [id, words] of best) if (cards.length < 80) cards.push({ url: canonical.replace("{id}", id), text: words.slice(0, 400) });
  }
  if (names && !cards.length) {
    // Posts without links: the largest blocks of a post's length that name the company. What is around the posts (menus,
    // the account's own card) is left alone.
    const taken = [], around = aroundSrc ? new RegExp(aroundSrc) : null;
    for (const el of (document.querySelector("main") || document.body).querySelectorAll("div, li, article, section")) {
      if ((el.textContent || "").length > 3000 || taken.some(t => t.contains(el)) || el.closest("header, nav, aside, footer, form")) continue;
      const words = (el.innerText || "").trim();
      if (words.length < 20 || words.length > 900 || !names.some(n => words.includes(n)) || around && around.test(words)) continue;
      taken.push(el);
      cards.push({ url: location.href, text: words });
      if (cards.length >= 40) break;
    }
  }
  out.cards = cards;
  if (cards.length < 5) {
    if (!cards.length && !out.blocked && verifyText.test(text.slice(0, 5000))) out.blocked = "verify";
    out.url = address;
    // Which attributes hold long numbers here: how a page that changed can be read again.
    out.hints = [...new Set([...document.querySelectorAll("body *")].slice(0, 20000).flatMap(el => [...el.attributes]
      .filter(a => a.name !== "class" && a.name !== "style" && a.value.length < 300 && /\d{9,}/.test(a.value)).map(a => `${el.tagName} ${a.name}=${a.value.slice(0, 90)}`)))].slice(0, 25);
    out.head = text.slice(0, 300);
    out.links = [...new Set([...document.querySelectorAll("a[href]")].map(a => a.href.split(/[?#]/)[0]).filter(h => /^https?:/.test(h)))].slice(0, 60);
  }
  return out;
}
"""


def read_page_expression(site: dict, listing: bool) -> str:
    args = [site["job"], site["canonical"], site["login_page"], site["verify_page"], site["verify_text"], listing, site.get("ids"),
            site.get("names"), site.get("around")]
    return f"({READ_PAGE_JS})({', '.join(json.dumps(a, ensure_ascii=False) for a in args)})"


# ---------- state ----------
STATE_DEFAULTS = {"logged_in_at": None, "risk": None, "risk_url": None, "running": 0, "stop": 0, "phase": None,
                  "done": 0, "total": 0, "updated_at": None, "page": None}  # page: where the next look goes on in a list
STALE_RUN_SECONDS = 15 * 60  # a run that stopped reporting this long ago died with its process


def state_key(site: str, user_id: int | None) -> str:
    """agent_state row of a site: one per account for the login sites ("boss@3"), one for the board for X ("x")."""
    return site if user_id is None else f"{site}@{user_id}"


def get_state(conn: sqlite3.Connection, site: str, user_id: int | None = None) -> dict:
    key = state_key(site, user_id)
    row = conn.execute("SELECT * FROM agent_state WHERE site = ?", (key,)).fetchone()
    state = {**STATE_DEFAULTS, **(dict(row) if row else {}), "site": site}
    if state["running"]:
        updated = parse_time(state["updated_at"])
        if not updated or (datetime.now(timezone.utc) - updated).total_seconds() > STALE_RUN_SECONDS:
            state["running"] = 0
    return state


def set_state(conn: sqlite3.Connection, site: str, *, user_id: int | None = None, **fields) -> None:
    site = state_key(site, user_id)
    fields = {k: v for k, v in fields.items() if k in STATE_DEFAULTS and k != "updated_at"}
    fields["updated_at"] = now_iso()
    names = ", ".join(fields)
    marks = ", ".join("?" * len(fields))
    updates = ", ".join(f"{k} = excluded.{k}" for k in fields)
    conn.execute(f"INSERT INTO agent_state (site, {names}) VALUES (?, {marks}) ON CONFLICT(site) DO UPDATE SET {updates}",
                 (site, *fields.values()))
    conn.commit()


def running_now(conn: sqlite3.Connection) -> str | None:
    """The login site the agent is looking at right now, for anyone (there is one browser): its name, or None."""
    for row in conn.execute("SELECT site FROM agent_state WHERE running = 1 AND site LIKE '%@%'"):
        site, _, uid = row["site"].partition("@")
        if site in SITES and uid.isdigit() and get_state(conn, site, int(uid))["running"]:
            return SITES[site]["name"]
    return None


def logged_in(site: str, cookies: list[dict] | None, state: dict) -> bool | None:
    """True / False, or None when it can't be told (the site's cookie isn't known). `cookies` are the account's
    saved login, None when it has none."""
    conf = SITES[site]
    if cookies is None:
        return False
    names = {c.get("name") for c in cookies if str(c.get("domain", "")).lstrip(".").endswith(conf["domain"])}
    if any(n in names for n in conf["login_cookies"]):
        return True
    if conf["cookies_certain"]:
        return False
    return True if state.get("logged_in_at") and state.get("risk") != "login" else None


def top_directions(settings: dict, n: int) -> list[str]:
    """Directions you weight 可以 or higher, strongest first (ties keep the page's order)."""
    ranked = sorted(((w, i, d) for i, (d, w) in enumerate(settings["directions"].items()) if w >= 2),
                    key=lambda t: (-t[0], t[1]))
    return [d for _, _, d in ranked[:n]]


def _ascii(word: str) -> bool:
    return all(ord(ch) < 128 for ch in word)


def words_cn(settings: dict, keywords=()) -> list[str]:
    """What to search Chinese sites for: the strongest directions (the AI ones as those sites word them), then the
    account's own Chinese keywords."""
    words = [KW_CN.get(d, d) for d in top_directions(settings, 3)] + [k for k in keywords if k and not _ascii(k)]
    return list(dict.fromkeys(w for w in words if w))[:3]


def words_en(settings: dict, keywords=()) -> list[str]:
    """What to search LinkedIn for: English words for the directions, then the account's English keywords; failing
    those, the directions as written."""
    words = [KW_EN[d] for d in top_directions(settings, 4) if d in KW_EN]
    words += [f'"{k}"' if " " in k else k for k in keywords if k and _ascii(k)]
    return list(dict.fromkeys(words))[:4] or top_directions(settings, 3)


def maimai_kinds(settings: dict, keywords=()) -> list[tuple[str, str]]:
    """脉脉's kinds of work closest to someone's directions and keywords, two at most; all of them when none is."""
    words = top_directions(settings, 4) + list(keywords)[:8]
    hits = Counter()
    for w in words:
        kind = next(((k, name) for k, name, rx in MAIMAI_KINDS if re.search(rx, w, re.I)), None)
        if kind:
            hits[kind] += 1
    return [k for k, n in hits.most_common(2) if n * 3 >= hits.most_common(1)[0][1]] or [("", "全部职位")]


def may_fit(settings: dict, keywords=()) -> re.Pattern:
    """Titles in a list of everything that may be for this person; the model picks among those."""
    from .discovery import relevant_title

    kinds = {kind for kind, _ in maimai_kinds(settings, keywords)}
    words = top_directions(settings, 6) + list(keywords)
    return re.compile("|".join([rx for kind, _, rx in MAIMAI_KINDS if kind in kinds] + [relevant_title(words).pattern]), re.I)


def pages(found: list[dict], start: int) -> list[dict]:
    """The pages one look opens for these searches; a list to leaf through is opened from page `start` on."""
    return [{**s, "page": p, "url": s["url"] + (f"&page={p}" if p else "")}
            for s in found for p in (range(start, start + s["pages"]) if s.get("pages") else (None,))]


def _wanted(settings: dict) -> list[str]:
    return [label for label, on in (settings.get("cities") or {}).items() if on and place(label)]


def china_places(settings: dict) -> list:
    """Wanted places in mainland China that BOSS直聘 can search: cities, or the whole country."""
    return [place(label) for label in _wanted(settings) if place(label).country == "中国" and place(label).boss]


def _rotate(items: list, today: date, look: int, n: int) -> list:
    """A new set of n each look (`look` is 0 in the morning, 1 in the afternoon), so all come round within days."""
    if len(items) <= n:
        return list(items)
    start = (today.toordinal() * len(LOOKS) + look) * n % len(items)
    return (items * 2)[start:start + n]


def linkedin_places(settings: dict, today: date, look: int = 0) -> list[str]:
    """The regions one look searches on LinkedIn: wanted places outside mainland China, three a look."""
    return _rotate([label for label in _wanted(settings) if place(label).country != "中国"], today, look, LINKEDIN_PER_LOOK)


def _override_settings(settings: dict, override: dict | None) -> dict:
    cities = (override or {}).get("cities")
    if not cities:
        return settings
    valid = {c: True for c in cities if place(c)}
    return {**settings, "cities": valid} if valid else settings


def _override_words(override: dict | None, *, ascii_only: bool) -> list[str]:
    kws = (override or {}).get("keywords") or []
    if not kws:
        return []
    if ascii_only:
        return [f'"{k}"' if " " in k and not k.startswith('"') else k for k in kws[:6]]
    return [str(k) for k in kws[:6]]


def searches(site: str, settings: dict, today: date, look: int = 0, keywords=(), override: dict | None = None) -> list[dict]:
    """The search pages the helper opens for a site in one look, from the account's own directions, keywords and
    regions (with optional per-source overrides)."""
    ov = override or {}
    eff = _override_settings(settings, ov)
    if site == "boss":
        cities = _rotate(china_places(eff), today, look, 1)  # one city a look; every city in turn
        words = _override_words(ov, ascii_only=False) or words_cn(eff, keywords)
        return [{"label": w, "url": f"https://www.zhipin.com/web/geek/job?query={quote(w)}&city={cities[0].boss}"}
                for w in words] if cities else []
    if site == "maimai":
        cities = [p.label for p in china_places(eff)]
        if not cities:
            return []
        cities = cities if all(c in MAIMAI_CITIES for c in cities) else [""]  # a city its list doesn't offer: all of them
        mm_pages = max(1, min(20, int(ov["maimaiPages"]))) if ov.get("maimaiPages") else MAIMAI_PAGES
        if ov.get("keywords"):
            kinds = maimai_kinds({**eff, "directions": {}}, ov["keywords"])
        else:
            kinds = maimai_kinds(eff, keywords)
        lists = [(kind, name, city) for kind, name in kinds for city in cities][:max(1, mm_pages // 2)]
        return [{"label": " · ".join(filter(None, (name, city))), "pages": max(1, mm_pages // len(lists)),
                 "url": f"https://maimai.cn/n/platform/job-list?direction={kind}&city={quote(city)}"} for kind, name, city in lists]
    if site == "linkedin":
        words = " OR ".join(_override_words(ov, ascii_only=True) or words_en(eff, keywords))
        if not words:
            return []
        per_look = max(1, min(10, int(ov["linkedinPerLook"]))) if ov.get("linkedinPerLook") else LINKEDIN_PER_LOOK
        places = _rotate([label for label in _wanted(eff) if place(label).country != "中国"], today, look, per_look)
        return [{"label": c, "url": f"https://www.linkedin.com/jobs/search/?keywords={quote(words)}"
                                    f"&location={quote(place(c).linkedin)}&f_TPR=r1814400"}
                for c in places]
    if site == "xhs":
        words = _override_words(ov, ascii_only=False) or words_cn(eff, keywords)
        return [{"label": w, "url": f"https://www.xiaohongshu.com/search_result?keyword={quote(w + ' 招聘')}&type=51"}
                for w in words[:4]]
    if site == "1p3a":
        words = _override_words(ov, ascii_only=False) or words_cn(eff, keywords) or words_en(eff, keywords)
        return [{"label": w, "url": f"https://www.1point3acres.com/bbs/search.php?mod=forum&srchtxt={quote(w)}&searchsubmit=yes"}
                for w in words[:4]]
    return []


def sgt_today(now: datetime | None = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(SGT).date()


def look_start(now: datetime | None = None) -> tuple[datetime, int]:
    """When the current look began, and which of the day's looks it is: today's 15:30 (1) or 09:30 (0) Singapore
    time, or yesterday's 15:30 before 09:30."""
    local = (now or datetime.now(timezone.utc)).astimezone(SGT)
    for i in range(len(LOOKS) - 1, -1, -1):
        at = local.replace(hour=LOOKS[i][0], minute=LOOKS[i][1], second=0, microsecond=0)
        if local >= at:
            return at, i
    h, m = LOOKS[-1]
    return (local - timedelta(days=1)).replace(hour=h, minute=m, second=0, microsecond=0), len(LOOKS) - 1


def plan(settings: dict, today: date | None = None, look: int | None = None, keywords=(),
         overrides: dict | None = None, default_max_open: int | None = None) -> dict:
    """What the helper should do: which sites are on, their searches, how many results to open, how long to pause."""
    if today is None:
        start, current = look_start()
        today = start.date()
        look = current if look is None else look
    look = look or 0
    out = {}
    for key, s in SITES.items():
        ov = (overrides or {}).get(key) or {}
        base_open = int(default_max_open) if default_max_open else s["max_open"]
        max_open = max(1, min(30, int(ov["maxOpen"]))) if ov.get("maxOpen") else max(1, min(30, base_open))
        pause = max(10, min(180, int(ov["pauseSeconds"]))) if ov.get("pauseSeconds") else s["pause"]
        out[key] = {
            "name": s["name"], "enabled": settings["sources"].get(s["name"]) is True,
            "searches": searches(key, settings, today, look, keywords, override=ov),
            "maxOpen": max_open, "pauseSeconds": pause,
        }
    return {"sites": out}


# ---------- picking which results to open ----------
PICK_PROMPT = """你在帮一个找工作的人挑岗位。下面是招聘网站搜索结果里的岗位卡片，每张前面有序号。
挑出最值得点开看详情的岗位：方向对口最重要，其次是地区合适。和他想看的方向明显无关的不要，实习、校招也不要。
只输出 JSON：{"pick": [序号, ...]}，按值得程度从高到低排，最多 N 个；一个都不值得就输出 {"pick": []}。"""


def own_id(source: str, url: str, user_id: int | None) -> str:
    """The id a job found through an account's own login is kept under: that account's copy."""
    return external_id(source, url, "", "") + (f"@{user_id}" if user_id is not None else "")


def _known(conn: sqlite3.Connection, source: str, ids: list[str]) -> set[str]:
    """Ids already stored, or deleted for being old: no need to open those again."""
    if not ids:
        return set()
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"""SELECT external_id FROM jobs WHERE source = ? AND external_id IN ({marks})
            UNION SELECT external_id FROM expired_jobs WHERE source = ? AND external_id IN ({marks})""",
        [source, *ids, source, *ids]).fetchall()
    return {r["external_id"] for r in rows}


def _rank(llm: GLMClient, model: str, settings: dict, cards: list[dict], n: int, avoid: list[str] = ()) -> list[dict]:
    wanted = "、".join(top_directions(settings, 4)) or "（没写方向，按岗位卡片判断）"
    regions = "、".join(c for c, on in settings["cities"].items() if on is not False)
    lines = [f"{i + 1}. {re.sub(r'\s+', ' ', c['text'])[:200]}" for i, c in enumerate(cards)]
    out = llm.chat_json(purpose="agent-pick", model=model, messages=[
        {"role": "system", "content": PICK_PROMPT.replace("N 个", f"{n} 个")},
        {"role": "user", "content": f"想看的方向：{wanted}\n想去的地区：{regions}\n" + (f"不想看的：{'；'.join(avoid)}\n" if avoid else "") + "\n" + "\n".join(lines)},
    ])
    picks = out.get("pick")
    if not isinstance(picks, list):
        raise ValueError("模型没有给出 pick 列表")
    chosen, used = [], set()
    for p in picks:
        try:
            i = int(p) - 1
        except (TypeError, ValueError):
            continue
        if 0 <= i < len(cards) and i not in used:
            used.add(i)
            chosen.append(cards[i])
    return chosen[:n]


def _unwanted(card: str, out: frozenset[str], agencies: bool) -> bool:
    """Whether a card's company is one the person is done with, or (with 猎头 filtered) one that won't say its name."""
    lines = [x.strip() for x in card.split("\n")[:12]]
    return bool(out) and any(out & keys_of(x) for x in lines) or agencies and any(ANON_LINE.fullmatch(x) for x in lines)


def pick(conn: sqlite3.Connection, llm: GLMClient | None, model: str, settings: dict, source: str, cards: list[dict],
         max_open: int, user_id: int | None = None) -> dict:
    """From the result cards the helper saw, the links worth opening: new ones only, no interns or campus roles, none at
    a company the person hid altogether (memory.py), and when there are more than it may open, the ones the model thinks
    fit your directions best."""
    from . import memory, soft_memory

    out = memory.out_keys(conn, user_id) if user_id else frozenset()
    seen: set[str] = set()
    fresh = []
    for card in cards:
        url = str(card.get("url") or "").strip()
        if not url.startswith(("https://", "http://")):
            continue
        eid = own_id(source, url, user_id)
        if eid in seen:
            continue
        seen.add(eid)
        fresh.append({"url": url, "text": str(card.get("text") or "")[:400], "eid": eid})
    known = _known(conn, source, [c["eid"] for c in fresh])
    fresh = [c for c in fresh if c["eid"] not in known]
    campus = {c["eid"] for c in fresh if CAMPUS_TITLE.search(c["text"].strip().split("\n", 1)[0][:80])}
    fresh = [c for c in fresh if c["eid"] not in campus and not _unwanted(c["text"], out, bool(settings.get("agencyFilter")))]
    chosen = fresh[:max_open]
    if len(fresh) > max_open and llm is not None:
        try:
            avoid = memory.lessons(conn, user_id)["avoid"] if (user_id and soft_memory.use_enabled(conn, user_id)) else ()
            chosen = _rank(llm, model, settings, fresh, max_open, avoid)
        except (LLMError, ValueError):
            pass  # keep the site's own order
    return {"open": [c["url"] for c in chosen], "found": len(seen), "known": len(known), "skipped": len(campus)}


# ---------- run reports ----------
def record_run(conn: sqlite3.Connection, source: str, report: dict, user_id: int | None = None) -> int:
    status = report.get("status") if report.get("status") in RUN_STATUSES else "error"
    summary: dict = {"status": status}
    for key in ("searched", "found", "opened", "imported", "kept", "read"):
        value = report.get(key)
        if isinstance(value, int) and value >= 0:
            summary[key] = value
    if report.get("note"):
        summary["note"] = str(report["note"])[:300]
    if report.get("debug"):  # what the pages looked like when no job links were found, to fix the reading later
        summary["debug"] = json.dumps(report["debug"], ensure_ascii=False)[:6000]
    started = report.get("startedAt") if parse_time(report.get("startedAt")) else now_iso()
    cur = conn.execute("INSERT INTO runs (kind, started_at, finished_at, ok, summary) VALUES (?, ?, ?, ?, ?)",
                       (f"agent:{state_key(source, user_id)}", started, now_iso(), int(status in ("ok", "nothing")),
                        json.dumps(summary, ensure_ascii=False)))
    conn.commit()
    return cur.lastrowid


# ---------- the 数据源 page ----------
def family(source: str) -> str | None:
    """Which row of the 数据源 page a job's source belongs to. Jobs you added yourself or from custom sources belong to none."""
    if source == "manual" or source.startswith("custom:"):
        return None
    return source if source in SITES or source == "x" else "web"


def _last_runs(conn: sqlite3.Connection) -> dict:
    rows = conn.execute(
        """SELECT kind, finished_at, ok, summary FROM runs WHERE id IN (
               SELECT MAX(id) FROM runs WHERE finished_at IS NOT NULL
                 AND (kind IN ('collect', 'x') OR kind LIKE 'agent:%') GROUP BY kind)""").fetchall()
    return {r["kind"]: r for r in rows}


def sources_overview(conn: sqlite3.Connection, settings: dict, now: datetime | None = None,
                     x_ready: bool = False, user_id: int = 1, admin: bool = True, keywords=()) -> list[dict]:
    """The sources for the 数据源 page, as one account sees them: the login sites with its own login, and for an admin
    also the board's own (官网, X 直招). `x_ready` says whether the X key is set up."""
    from .collectors import _MODULES
    from .source_config import agent_default_max_open, agent_times_label, effective_web_config, effective_x_config, login_override

    now = now or datetime.now(timezone.utc)
    today = sgt_today(now)
    look_day, look = look_start(now)
    days = [today - timedelta(days=6 - i) for i in range(7)]
    on_board: Counter = Counter()
    week: dict[str, list[int]] = defaultdict(lambda: [0] * 7)
    for r in conn.execute(
            """SELECT j.source, j.first_seen_at FROM jobs j
               JOIN user_jobs u ON u.job_id = j.id AND u.user_id = :uid
               WHERE j.status = 'open' AND u.filter_reason IS NULL
                 AND EXISTS (SELECT 1 FROM insights i WHERE i.job_id = j.id AND i.user_id = :uid)
                 AND NOT EXISTS (SELECT 1 FROM user_actions a WHERE a.user_id = :uid AND a.job_id = j.id AND a.kind = 'hide')""",
            {"uid": user_id}):
        fam = family(r["source"])
        if fam is None:
            continue
        on_board[fam] += 1
        seen = parse_time(r["first_seen_at"])
        day = seen.astimezone(SGT).date() if seen else None
        if day and days[0] <= day <= today:
            week[fam][(day - days[0]).days] += 1
    last = _last_runs(conn)
    companies = conn.execute("SELECT ats FROM companies WHERE active = 1 AND ats != 'manual'").fetchall()
    day_labels = [f"{d.month}/{d.day}" for d in days]
    web_cfg = effective_web_config(conn)
    x_cfg = effective_x_config(conn)
    times_label = agent_times_label(conn)
    default_open = agent_default_max_open(conn)

    collect = last.get("collect")
    web_last = None
    if collect:
        summary = json.loads(collect["summary"] or "{}")
        web_last = {"ago": ago(collect["finished_at"], now)[0],
                    "failed": sum(1 for v in summary.values() if isinstance(v, dict) and "error" in v)}
    rows = [{
        "key": "web", "name": "公司官网", "kind": "auto", "enabled": settings["sources"].get("官网") is not False,
        "companies": len(companies), "auto": sum(1 for c in companies if c["ats"] in _MODULES),
        "schedule": f"每 {web_cfg['intervalHours']} 小时",
        "onBoard": on_board["web"], "week": week["web"], "days": day_labels, "lastRun": web_last,
    }] if admin else []
    for key, site in SITES.items():
        run = last.get(f"agent:{state_key(key, user_id)}")
        run_info = None
        if run:
            summary = json.loads(run["summary"] or "{}")
            run_info = {"ago": ago(run["finished_at"], now)[0], **{k: v for k, v in summary.items() if k != "debug"}}
        state = get_state(conn, key, user_id)
        ov = login_override(conn, user_id, key)
        eff = _override_settings(settings, ov)
        max_open = max(1, min(30, int(ov["maxOpen"]))) if ov.get("maxOpen") else default_open
        pause = max(10, min(180, int(ov["pauseSeconds"]))) if ov.get("pauseSeconds") else site["pause"]
        rows.append({
            "key": key, "name": site["name"], "kind": "login", "enabled": settings["sources"].get(site["name"]) is True,
            "state": {"loggedIn": logged_in(key, logins.cookies(conn, user_id, key), state), "risk": state["risk"],
                      "running": bool(state["running"]), "phase": state["phase"], "done": state["done"], "total": state["total"]},
            "searches": searches(key, settings, look_day.date(), look, keywords, override=ov), "maxOpen": max_open,
            "pauseSeconds": pause, "schedule": f"每日 {times_label}", "configured": bool(ov),
            "places": [c for c in _wanted(eff) if place(c).country != "中国"] if key == "linkedin" else [],
            "where": "、".join(p.label for p in china_places(eff)) if key == "boss" else "",
            "login": site["login"], "home": site["home"], "loginByCookie": site["cookies_certain"],
            "onBoard": on_board[key], "week": week[key], "days": day_labels, "lastRun": run_info,
        })
    if not admin or not x_ready:
        return rows
    x_run = last.get("x")
    x_last = None
    if x_run:
        summary = json.loads(x_run["summary"] or "{}")
        x_last = {"ago": ago(x_run["finished_at"], now)[0],
                  "status": "stopped" if summary.get("stopped") else ("ok" if x_run["ok"] else "error"),
                  "jobs": summary.get("jobs", 0), "new": summary.get("new", 0), "fetched": summary.get("fetched", 0)}
    x_state = get_state(conn, "x")
    rows.append({"key": "x", "name": "X 直招", "kind": "auto",
                 "enabled": settings["sources"].get("X 直招") is True,
                 "onBoard": on_board["x"], "week": week["x"], "days": day_labels, "lastRun": x_last,
                 "schedule": f"每日 {times_label}", "intervalHours": x_cfg["intervalHours"],
                 "state": {"running": bool(x_state["running"]), "phase": x_state["phase"]}})
    return rows
