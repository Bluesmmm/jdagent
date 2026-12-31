"""Discovery for 「推荐新公司」: companies outside one account's list that are hiring for its directions in its regions
right now. Each account gets its own (any profession, any region), a batch at a time (taste.py).

1. Find candidates: a web search (by the server's Claude Code, else GLM's: websearch.py) plus GLM's own knowledge. Once
   the account's list has a few companies, both look for companies like one kind of them; before that, for its field.
2. Check them: from each company's own site to its hiring system, and what it has open in the account's regions. The
   model then picks the openings that fit the person; it also knows a namesake's board when it sees one.
3. Save what stands: companies with fitting openings first, then the ones whose site is there. More than a batch
   makes the next batch too.
"""
from __future__ import annotations

import html
import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import httpx

from . import memory, soft_memory, taste
from .collectors import _MODULES, detect_ats, get_collector, listing_only
from .db import everyone_regions, now_iso
from .llm import GLMClient, LLMError
from .names import by_agency, keys_of, name_key
from .normalize import regions_wanted
from .places import locate, place
from .websearch import look_up, search

REGIONS_PER_DAY = 3
MAX_CANDIDATES = 18
BATCH_SIZE = 6
MIN_BATCH = 3  # what is left over after a batch makes another when it is this many
CHECKED_AT_ONCE = 6
TITLES_READ = 50  # openings per company shown to the model
TITLES_CHECKED = 15  # and when it only has to tell whose they are
# Hiring systems that can list a candidate's jobs in a few requests (listing_only).
VERIFY_ATS = {"greenhouse", "lever", "ashby", "recruitee", "workable", "workday", "smartrecruiters", "oracle", "phenom",
              "successfactors", "feishu", "moka", "beisen", "herp"}
# The first account's field: titles that count as relevant when an account has no words of its own.
AI_TITLE = (r"research|scientist|machine learning|\bml\b|\bai\b|llm|deep learning|reinforcement|\brl\b|post-?training|"
            r"alignment|agent|inference|evaluation|\bevals?\b|算法|研究|大模型|强化学习|后训练|智能体|机器学习")


# Words in half of all job titles: "LLM Algorithm Engineer" is about llm and algorithm, not about being an engineer.
_ANY_JOB = set("engineer engineering developer manager member technical staff senior junior lead head principal of and the "
               "for in specialist officer associate assistant executive intern director team".split())


def telling_words(phrases: list[str]) -> list[str]:
    """The words in phrases like job titles that say what the job is about, lower case, each once."""
    pieces = [x for w in phrases for x in re.split(r"[\s/、,，]+", w.lower()) if len(x) >= 2]
    return list(dict.fromkeys(x for x in pieces if x not in _ANY_JOB))


def relevant_title(words: list[str]) -> re.Pattern:
    """Titles that may fit an account: any of its directions or keywords, by the words that say what the job is about
    (a phrase without any, like Member of Technical Staff, as a whole); the AI field's English titles too when its
    directions are the AI ones (or it has none)."""
    from .prefs import DIRECTIONS

    parts = []
    for w in words:
        pieces = [x for x in re.split(r"[\s/、,，]+", w.lower()) if len(x) >= 2]
        telling = [x for x in pieces if x not in _ANY_JOB]
        if pieces and not telling:
            parts.append(r"\W+".join(map(re.escape, pieces)))
        for piece in telling:
            if piece.isascii():  # an English word starts a word in the title ("chef" in "Chefs", not "ai" in "Chair")
                parts.append(r"\b" + re.escape(piece) + (r"\b" if len(piece) <= 3 else ""))
            else:
                parts.append(re.escape(piece))
    if not parts or set(words) & set(DIRECTIONS):
        parts.append(AI_TITLE)
    return re.compile("|".join(dict.fromkeys(parts)), re.I)


def todays_regions(regions: list[str], today: date | None = None) -> list[str]:
    """Rotate through the regions a few at a time so every region comes up every few days."""
    if len(regions) <= REGIONS_PER_DAY:
        return list(regions)
    start = ((today or date.today()).toordinal() * REGIONS_PER_DAY) % len(regions)
    return [regions[(start + i) % len(regions)] for i in range(REGIONS_PER_DAY)]


def ruled_out(prefs: dict) -> list[str]:
    """Kinds of companies the person set to 不考虑, as the prompts name them."""
    return [t for t, w in (prefs.get("companyTypes") or {}).items() if w == 0] + (
        ["0–20 人的小型团队"] if prefs.get("smallTeams") == "hide" else [])


def without(kinds: list[str], hidden: str = "") -> str:
    """What not to recommend: kinds set to 不考虑, and what the companies they turned down have in common (memory.py)."""
    return (f"求职者明确不考虑以下类型，不要推荐：{'、'.join(kinds)}。" if kinds else "") + hidden


def latin_name(name: str) -> str:
    """The Latin part of a name, to compare with what a board calls itself: 月之暗面 Moonshot AI → moonshotai."""
    return name_key(" ".join(re.findall(r"[a-z0-9]+", (name or "").lower())))


def slug_candidates(name: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", name.lower())
    if not set(words) - {"ai", "lab", "labs", "inc", "group", "research"}:  # 某某（AI Lab）: nothing there names the company
        return []
    joined, dashed = "".join(words), "-".join(words)
    out = [joined, dashed, words[0]]
    if words[-1] in ("ai", "labs", "lab", "inc"):
        out += ["".join(words[:-1]), "-".join(words[:-1])]
    seen, result = set(), []
    for s in out:
        if s and s not in seen:
            seen.add(s)
            result.append(s)
    return result


class Discovery:
    def __init__(self, conn: sqlite3.Connection, http: httpx.Client, llm: GLMClient, search_key: str | None,
                 model: str, fallback_model: str):
        self.conn, self.http, self.llm = conn, http, llm
        self.search_key, self.model, self.fallback_model = search_key, model, fallback_model

    # ---------- candidates ----------
    def web_search(self, query: str) -> list[dict]:
        """The pages a query brings, by address and title."""
        found = look_up(f"请用 WebSearch 搜索「{query}」，只搜索 1 次，然后输出 {{\"done\": true}}。", conn=self.conn, purpose="web_search",
                        user_id=getattr(self.llm, "user_id", None))
        if found and found.seen:
            return [{"title": title, "url": url, "site": "", "snippet": "", "date": ""} for url, title in found.seen.items()]
        return search(self.conn, self.http, self.search_key, query)

    def _ask(self, purpose: str, prompt: str) -> list[dict]:
        messages = [{"role": "user", "content": prompt}]
        models = tuple(m for m in dict.fromkeys((self.model, self.fallback_model)) if m)
        for model in models:
            try:
                out = self.llm.chat_json(
                    purpose=purpose,
                    model=model,
                    messages=messages,
                    reasoning_effort="low",
                    max_tokens=4096,
                    attempts=2,
                    timeout=90.0,
                )
                return [c for c in (out.get("companies") or []) if isinstance(c, dict) and c.get("name")]
            except LLMError as exc:
                if exc.is_content_refusal or exc.status_code in (400, 401, 403, 422):
                    break
                continue
        return []

    def careers_urls(self, name: str) -> list[str]:
        """The company's own careers site(s), from what the model knows: big employers' are well known (jobs.hilton.com,
        careers.dhl.com). Unchecked: the caller reads each page to see what it is."""
        prompt = (f"给出这家公司官方招聘网站的网址：{name}\n"
                  "只要公司自己的招聘网站或招聘页（比如 jobs.hilton.com、careers.marriott.com），不要领英、Indeed、"
                  "招聘平台、新闻或公众号文章。不确定就少写，不要编。最多 3 个，最可能的在前。\n"
                  '只输出 JSON：{"urls": ["https://…"]}')
        try:
            out = self.llm.chat_json(purpose="careers-url", model=self.model, reasoning_effort="low", max_tokens=1024,
                                     messages=[{"role": "user", "content": prompt}])
        except LLMError:
            return []
        urls = []
        for url in out.get("urls") or []:
            url = str(url or "").strip()
            if url and not url.startswith("http"):
                url = "https://" + url
            if re.match(r"https?://[\w.-]+\.[a-z]{2,}", url) and url not in urls:
                urls.append(url)
        return urls[:3]

    def propose(self, regions: list[str], directions: list[str], known: list[str], results: list[dict] | None,
                types: list[str] | None = None, group: dict | None = None, avoid: str = "") -> list[dict] | None:
        """Companies hiring there now, each with the page that says so: from these search results, or (`results` None)
        from the searches Claude Code makes itself; None when it can't."""
        schema = {"companies": [{"name": "公司名", "regions": regions[:1], "company_type": "|".join(types or ["公司类型"]),
                                 "why": "40 字以内，正式的书面语：推荐理由", "evidence_url": "必须是搜索结果中的网址，完全一致",
                                 "site": "公司官网首页", "careers_url": "结果里出现的官方招聘页，没有就留空"}]}
        lines = "\n".join(f"[{i}] {r['title']} | {r['url']} | {r['date']}\n{r['snippet']}" for i, r in enumerate(results or []))
        head = "下面是网页搜索结果。找出正在" if results is not None else "请用 WebSearch 搜索 2–4 次（中英文关键词都试），找出近一个月正在"
        prompt = f"""{head} {"、".join(regions)} 招聘以下方向岗位的公司或研究机构：{"、".join(directions)}。
要求：
- 只要真实存在、确实在这些地区招人的雇主；不要猎头、外包、招聘平台、媒体。{avoid}
- 不要已经在名单里的：{"、".join(known)}
- 最多 8 家{like(group)}。regions 只能从这些里选：{"、".join(regions)}。
只输出 JSON：{json.dumps(schema, ensure_ascii=False)}
"""
        if results is not None:
            pages = {r["url"]: r for r in results}
            return [{**c, "pages": [pages[c["evidence_url"]]]} for c in self._ask("discover-search", f"{prompt}\n搜索结果：\n{lines}")
                    if c.get("evidence_url") in pages]  # the model must point at a page we actually saw
        found = look_up(prompt, conn=self.conn, purpose="discover-search", user_id=getattr(self.llm, "user_id", None))
        named = [c for c in found.data.get("companies") or [] if isinstance(c, dict) and c.get("name")] if found else []
        return [{**c, "pages": [{"title": found.seen[url], "url": url}]} for c in named if (url := found.page(c.get("evidence_url")))] if found else None

    def brainstorm(self, regions: list[str], directions: list[str], known: list[str], types: list[str] | None = None,
                   field: str = "", avoid: str = "") -> list[dict]:
        schema = {"companies": [{"name": "公司名（用官方英文名或中文名）", "regions": regions[:1],
                                 "company_type": "|".join(types or ["公司类型"]), "why": "40 字以内，正式的书面语：主营业务与推荐理由",
                                 "site": "公司官网首页", "careers_url": "官方招聘页 URL（不确定就留空，不要编造）"}]}
        about = f"求职者：{field}\n" if field else ""
        return self._ask("discover-model", f"""{about}推荐在 {"、".join(regions)} 可能在招以下方向岗位的雇主：{"、".join(directions)}。
大公司、中小公司都可以，优先近一两年活跃招人的。推荐列表中约 70%–80% 可参考已确认或观察到的偏好，同时强制保留 20%–30% 探索名额严格按基础硬设置与个人履历召回（不受 [行为观察] 收窄）。不要猎头、外包和招聘平台。{avoid}
不要已经在名单里的：{"、".join(known)}
最多 8 家。regions 只能从这些里选：{"、".join(regions)}。
只输出 JSON：{json.dumps(schema, ensure_ascii=False)}""")

    def alike(self, group: dict, traits: list[str], regions: list[str], directions: list[str], known: list[str],
              types: list[str] | None = None, field: str = "", added: list[str] = (), avoid: str = "") -> list[dict]:
        """New companies like one kind of those on the account's list (taste.py)."""
        schema = {"companies": [{"name": "公司的正式名称", "regions": regions[:1], "company_type": "|".join(types or ["公司类型"]),
                                 "why": "40 字以内，正式的书面语：主营业务，与名单中哪家公司相近、相近之处",
                                 "site": "公司官网首页", "careers_url": "官方招聘页（不确定就留空，不要编造）"}]}
        said = f"\n他从以前的推荐里关注了：{'、'.join(added)}" if added else ""
        return self._ask("discover-model", f"""一位求职者自己挑了一份公司名单，请照着它推荐名单以外的公司。这一批只找其中一类：「{group["name"]}」（{group["alike"]}），名单里的例子：{"、".join(group["members"])}。

{f"求职者：{field}" if field else ""}
想做的方向：{"、".join(directions)}
想去的地方：{"、".join(regions)}
整张名单的共同点：{"；".join(traits)}{said}

要求：
- 推荐 {MAX_CANDIDATES - 4} 家，最像的在前。都要真实存在、还在运营，在上面这些地方有团队，会招这些方向的人。
- 名气大的和不太有名但很合适的都要有，不要只列人人都知道的。
- 推荐列表中约 70%–80% 可参考已确认与行为偏好，同时强制保留 20%–30% 探索名额严格按基础硬设置与求职者履历召回（不受 [行为观察] 收窄）。
- 不要猎头、外包和招聘平台。{avoid}不要这些他已经看过的：{"、".join(known)}
- regions 只能从上面「想去的地方」里选，只写确实有团队的。
只输出 JSON：{json.dumps(schema, ensure_ascii=False)}""")

    # ---------- checking ----------
    def resolve_board(self, name: str, careers_url: str | None, guess: bool = True) -> tuple[str, str | None] | None:
        """The hiring system behind a company's careers page or home page: from its address, from the page itself
        (Oracle, SuccessFactors, Phenom, links to Greenhouse or Workday …), from the pages it calls 加入我们 or Careers,
        else (with `guess`) a guess at small companies' usual boards, taken only when the board carries its name."""
        from .collectors.sniff import from_site

        ats, slug = detect_ats(careers_url)
        if ats != "generic":
            return ats, slug
        found, _ = from_site(self.http, careers_url)
        return found or (self.guess_board(name, same_name=True) if guess else None)

    def guess_board(self, name: str, same_name: bool = False) -> tuple[str, str] | None:
        """A board at a small company's usual address. With `same_name` it must also call itself what the company is
        called: a guess by one word of the name led to another company's Japanese office."""
        for ats in ("greenhouse", "ashby", "lever"):
            for slug in slug_candidates(name):
                if self._board_exists(ats, slug) and (not same_name or latin_name(self._board_name(ats, slug)) == latin_name(name)):
                    return ats, slug
        return None

    def _board_name(self, ats: str, slug: str) -> str:
        """What a board calls itself; "" when it doesn't say."""
        url = {"greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{slug}", "ashby": f"https://jobs.ashbyhq.com/{slug}",
               "lever": f"https://jobs.lever.co/{slug}"}[ats]
        try:
            resp = self.http.get(url, timeout=15)
            if ats == "greenhouse":
                return str(resp.json().get("name") or "")
        except (httpx.HTTPError, ValueError, AttributeError):
            return ""
        title = re.search(r"<title[^>]*>([^<]*)", resp.text) if resp.status_code == 200 else None
        return re.sub(r"\s+Jobs$", "", html.unescape(title.group(1)).strip()) if title else ""

    def _board_exists(self, ats: str, slug: str) -> bool:
        url = {"greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
               "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
               "lever": f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=1"}[ats]
        try:
            resp = self.http.get(url, timeout=15)
        except httpx.HTTPError:
            return False
        if resp.status_code != 200:
            return False
        try:
            data = resp.json()
        except ValueError:
            return False
        jobs = data if isinstance(data, list) else data.get("jobs")
        return bool(jobs)

    def is_theirs(self, name: str, board: tuple[str, str | None], page: str | None) -> bool:
        """Whether a hiring system found for a company is its own. A careers page may link to partners' (an institute's to
        its university's), and names are shared; what is open there tells. When in doubt, no: someone else's jobs under
        a company's name are worse than none."""
        if board[0] not in VERIFY_ATS:  # one company's own system
            return True
        try:
            with regions_wanted(everyone_regions(self.conn)), listing_only():
                jobs = get_collector(board[0]).fetch(self.http, board[1])[:TITLES_CHECKED]
        except (httpx.HTTPError, ValueError, KeyError, RuntimeError):
            jobs = []
        lines = "\n".join(f"- {j.title}（{j.location_raw or '地点未写'}）" for j in jobs)
        prompt = f"""求职者的公司名单里有「{name}」。系统为它找到一个招聘页，请判断这个招聘页是不是它自己的。
招聘页：{page or "（按名字找到，没有网址）"}
招聘系统：{board[0]}，标识：{board[1]}
上面正在招的部分岗位：
{lines or "（没有列出）"}

算它自己的：这家公司或机构自己的招聘页，或者它的母公司、所属集团统一的招聘页。
不算：同名的另一家公司；它的页面链接到的合作机构、高校、被投企业或招聘平台。
只输出 JSON：{{"theirs": true 或 false}}"""
        for model in (self.model, self.fallback_model):
            try:
                return self.llm.chat_json(purpose="careers-url", model=model, reasoning_effort="low", max_tokens=1024,
                                          messages=[{"role": "user", "content": prompt}])["theirs"] is True
            except (LLMError, KeyError, TypeError):
                continue
        return False

    def openings(self, board: tuple[str, str | None], regions: list[str]) -> list[dict] | None:
        """What a board has open in these regions: {title, url, region}. None when it can't be listed."""
        if board[0] not in VERIFY_ATS:
            return None
        try:
            with regions_wanted(regions), listing_only():
                postings = get_collector(board[0]).fetch(self.http, board[1])
        except (httpx.HTTPError, ValueError, KeyError, RuntimeError):
            return None
        wanted, out = set(regions), []
        for p in postings:
            city, country = locate(p.location_raw, wanted)
            region = city if city in wanted else country if country in wanted else None
            if region:
                out.append({"title": p.title, "url": p.url, "region": region})
        return out

    def check(self, c: dict, regions: list[str]) -> dict | None:
        """A candidate with its board, what it has open there (`read`: the board was listed) and its careers page; None
        when not even its site answers. Several run at once: no database and no model in here."""
        from .collectors.sniff import from_site

        if c.get("board"):  # read for someone else already
            return c
        careers = None
        for url in filter(None, (c.get("careers_url"), c.get("site"))):
            board, page = (detect_ats(url), url) if detect_ats(url)[0] != "generic" else from_site(self.http, url)
            listed = self.openings(board, regions) if board else None
            if listed is not None or board and board[0] in _MODULES - VERIFY_ATS:
                return {**c, "board": board, "openings": listed or [], "read": listed is not None, "careers_url": page}
            careers = careers or (None if board else page)  # an address of a hiring system that leads nowhere is no page
        guess = self.guess_board(c["name"])  # a namesake's as easily as its own: only for the openings it brings
        listed = self.openings(guess, regions) if guess else None
        if listed:
            return {**c, "board": guess, "openings": listed, "read": True, "careers_url": careers}
        return {**c, "openings": [], "read": False, "careers_url": careers} if careers or c["pages"] else None

    def fitting(self, found: list[dict], words: list[str], field: str, title: re.Pattern) -> None:
        """Leaves in each company's `openings` the ones that fit the person, best first; a board that is a namesake's
        is dropped. Without the model, titles with their words in them count."""
        asked = [c for c in found if c["openings"]]
        for c in asked:
            c["openings"].sort(key=lambda o: not title.search(o["title"]))  # when there are many, the likely ones are shown
        lines = "\n\n".join(f"[{i}] {c['name']}：{c.get('why') or ''}\n" + "\n".join(
            f"{n}. {o['title']}（{o['region']}）" for n, o in enumerate(c["openings"][:TITLES_READ], 1)) for i, c in enumerate(asked, 1))
        prompt = f"""{f"求职者：{field}" if field else ""}
想做的方向：{"、".join(words)}

下面是几家公司在他想去的地方正在招的岗位。挑出他可能愿意投的：做的事和他的方向、背景对得上。不要实习和校招，也不要明显不对口的职能。
每家最多 5 个，最合适的在前；没有就给空列表。如果一家的岗位明显不是这家公司的，而是同名的另一家公司或者它的合作机构的，把它的编号写进 other。
只输出 JSON：{{"fit": {{"1": [3, 1], "2": []}}, "other": []}}

{lines}"""
        for model in (self.fallback_model, self.model) if asked else ():  # the light model first: this is easy
            try:
                out = self.llm.chat_json(purpose="discover-titles", model=model, reasoning_effort="low", max_tokens=4096,
                                         messages=[{"role": "user", "content": prompt}])
                fit, other = out["fit"], {int(i) for i in out.get("other") or []}
                picked = {i: [asked[i - 1]["openings"][n - 1] for n in map(int, fit.get(str(i)) or [])
                              if 1 <= n <= min(len(asked[i - 1]["openings"]), TITLES_READ)][:5] for i in range(1, len(asked) + 1)}
            except (LLMError, KeyError, TypeError, ValueError, AttributeError):
                continue
            for i, c in enumerate(asked, 1):
                c["openings"] = picked[i]
                if i in other:
                    c.update(openings=[], board=None, read=False)
            return
        for c in asked:
            c["openings"] = [o for o in c["openings"] if title.search(o["title"])][:5]

    def on_the_board(self, key: str, regions: list[str]) -> dict:
        """A company the board already reads for someone else: its hiring system and what it has open."""
        row = next((r for r in self.conn.execute(
            "SELECT id, name, short_name, ats, ats_slug, careers_url FROM companies WHERE active = 1 AND ats != 'manual'")
            if key in (name_key(r["name"]), name_key(r["short_name"] or "")) and r["ats"] in _MODULES), None)
        if not row:
            return {}
        openings = []
        for j in self.conn.execute("SELECT title, apply_url, city, country FROM jobs WHERE company_id = ? AND status = 'open'",
                                   (row["id"],)):
            region = next((r for r in (j["city"], j["country"]) if r in regions), None)
            if region:
                openings.append({"title": j["title"], "url": j["apply_url"], "region": region})
        return {"board": (row["ats"], row["ats_slug"]), "openings": openings, "careers_url": row["careers_url"], "read": True}

    # ---------- run ----------
    def known_keys(self, user_id: int) -> set[str]:
        """Companies not to recommend: the ones on this account's list, and the ones it was recommended before."""
        keys = {name_key(c["name"]) for c in taste.listed(self.conn, user_id)}
        keys |= {name_key(r["short_name"]) for r in self.conn.execute(
            """SELECT short_name FROM companies WHERE short_name IS NOT NULL AND (id IN (SELECT company_id FROM user_companies WHERE user_id = ?)
                 OR (origin = 'list' AND ? = 1))""", (user_id, user_id))}
        keys |= {r["name_key"] for r in self.conn.execute("SELECT name_key FROM company_suggestions WHERE user_id = ?", (user_id,))}
        return keys

    def _searched(self, regions: list[str], words: str, english: list[str], directions: list[str], known: list[str],
                  types: list[str], group: dict | None, avoid: str) -> list[dict]:
        """Candidates from this month's web pages, each with the page that names it."""
        out = []
        for region in regions:
            companies = self.propose([region], directions, known, None, types, group, avoid)
            if companies is None:
                p = place(region)
                results = search(self.conn, self.http, self.search_key, f"{p.label} {words} 招聘")
                if english or p.country != "中国":
                    results += search(self.conn, self.http, self.search_key, f"{p.en} {' '.join(english) or words} hiring")
                companies = self.propose([region], directions, known, results, types, group, avoid) if results else []
            out += [{**c, "source": "web_search"} for c in companies]
        return out

    def _find(self, c_all: list[dict], known: set[str], prefs: dict, enabled: list[str], regions: list[str], words: list[str],
              field: str, title: re.Pattern, hidden: frozenset[str] = frozenset()) -> list[dict]:
        """The candidates that hold up: with fitting openings first, then the ones whose openings can't be listed, then
        the ones with nothing fitting now; among equals, by how much the person wants that kind of company, then in the
        order they came. Kinds set to 不考虑, 屏蔽 names and companies they hid are left out, whatever the model made of
        the prompt."""
        kinds, blocked = prefs.get("companyTypes") or {}, [w.lower() for w in prefs.get("blocked") or [] if w]
        todo = []
        for c in c_all:
            key = name_key(c["name"])
            if not key or key in known or len(todo) >= MAX_CANDIDATES:
                continue
            if kinds.get(c.get("company_type")) == 0 or any(w in c["name"].lower() for w in blocked) \
                    or hidden & keys_of(c["name"]) or by_agency(c["name"]):
                continue
            known.add(key)
            where = [r for r in c.get("regions") or [] if r in enabled] or regions
            todo.append(({**c, "key": key, "regions": where, **self.on_the_board(key, where)}, where))
        with ThreadPoolExecutor(CHECKED_AT_ONCE) as pool:
            found = [c for c in pool.map(lambda t: self.check(*t), todo) if c]
        self.fitting(found, words, field, title)
        return sorted(found, key=lambda c: (0 if c["openings"] else 2 if c["read"] else 1,
                                            -kinds.get(c.get("company_type"), 2)))[:2 * BATCH_SIZE]

    def _save(self, found: list[dict], user_id: int, batch: int, types: list[str], group: dict | None) -> None:
        """A batch, and what is left over as the next one, each company with its icon."""
        with ThreadPoolExecutor(CHECKED_AT_ONCE) as pool:
            icons = dict(zip((c["key"] for c in found), pool.map(lambda c: _icon(self.http, c["name"], c.get("site"), c.get("careers_url")), found)))
        for start in (0, BATCH_SIZE):
            part = found[start:start + BATCH_SIZE]
            if not part or start and len(part) < MIN_BATCH:
                break
            if start:
                batch = self.new_batch(user_id)
            for c in part:
                fits = c["openings"]
                evidence = [{"title": o["title"], "url": o["url"]} for o in fits] or \
                    [{"title": p["title"], "url": p["url"]} for p in c["pages"][:1]]
                self.conn.execute(
                    """INSERT OR IGNORE INTO company_suggestions (name, name_key, regions, company_type, why, evidence, verified,
                           careers_url, ats, ats_slug, source, created_at, user_id, batch, theme, alike, logo, logo_type, logo_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (c["name"].strip(), c["key"], json.dumps(sorted({o["region"] for o in fits}) or c["regions"], ensure_ascii=False),
                     c.get("company_type") if c.get("company_type") in types else None, (c.get("why") or "").strip()[:120],
                     json.dumps(evidence, ensure_ascii=False), int(bool(fits)), c.get("careers_url") or None,
                     *(c.get("board") or (None, None)), c["source"], now_iso(), user_id, batch, group["name"] if group else None,
                     json.dumps(group["members"][:3], ensure_ascii=False) if group else None, *icons[c["key"]], now_iso()))
        self.conn.commit()

    def new_batch(self, user_id: int) -> int:
        batch = self.conn.execute("INSERT INTO company_batches (user_id, created_at) VALUES (?, ?)", (user_id, now_iso())).lastrowid
        self.conn.commit()
        return batch

    def run(self, prefs: dict, today: date | None = None, user_id: int = 1, profile: dict | None = None) -> dict:
        """One batch of suggestions for one account: companies like one kind of those on its list, or, while the list
        is short, companies in its field."""
        profile = profile or {}
        enabled = [label for label, on in (prefs.get("cities") or {}).items() if on and place(label)]
        directions = [d for d, w in prefs["directions"].items() if w >= 3] or list(prefs["directions"])[:3]
        keywords = list(profile.get("keywords") or [])
        if not enabled or not (directions or keywords):
            return {"skipped": "还没有地区或方向"}
        first = batch = self.new_batch(user_id)
        types = list(prefs.get("companyTypes") or {})
        words, english = directions or keywords, [k for k in keywords if k.isascii()][:2]
        title = relevant_title(directions + keywords)
        field = profile.get("summary") or ""
        from .config import load_settings

        mem_model = load_settings().memory_model
        mine = taste.understand(self.conn, self.llm, mem_model, self.fallback_model, user_id,
                                field or "想做" + "、".join(words))
        if not soft_memory.use_enabled(self.conn, user_id):
            mine = None
        memory.understand(self.conn, self.llm, mem_model, self.fallback_model, user_id, memory.about(self.conn, user_id))
        soft_note = soft_memory.for_discovery(self.conn, user_id=user_id)
        avoid_parts = "\n".join(filter(None, [memory.for_finding(self.conn, user_id), f"求职者偏好记忆（参考）：\n{soft_note}" if soft_note else ""]))
        avoid, hidden = without(ruled_out(prefs), avoid_parts), memory.hidden_keys(self.conn, user_id)
        known = self.known_keys(user_id)
        listed_names = [c["name"] for c in taste.listed(self.conn, user_id)][-taste.MAX_LISTED:]
        names = listed_names + [r["name"] for r in self.conn.execute(
            "SELECT name FROM company_suggestions WHERE user_id = ? ORDER BY id DESC LIMIT 150", (user_id,))]
        names = list(dict.fromkeys(names))

        found, group, candidates, regions = [], None, [], []
        for again in range(2 if mine else 1):  # another kind when nothing came of the first
            if again:
                batch = self.new_batch(user_id)
            if mine:
                group = taste.group_for(self.conn, user_id, mine)
                taste.step(user_id, f"正在检索与{'、'.join(group['members'][:2])}同类的公司")
                added = [r["name"] for r in self.conn.execute(
                    "SELECT name FROM company_suggestions WHERE user_id = ? AND status = 'added' ORDER BY decided_at DESC LIMIT 12", (user_id,))]
                regions = [enabled[batch % len(enabled)]]  # searched on the web; the model is asked about all of them
                candidates = [{**c, "source": "model", "pages": []}
                              for c in self.alike(group, mine["traits"], enabled, words, names, types, field, added, avoid)]
                candidates += self._searched(regions, f"{group['name']} {words[0]}", english, words, names, types, group, avoid)
                taste.step(user_id, "正在核验招聘信息")
                found = self._find(candidates, known, prefs, enabled, enabled, words, field, title, hidden)
                taste.looked_for(self.conn, batch, group)
            else:
                taste.step(user_id, "正在检索相关招聘企业")
                regions = todays_regions(enabled, today)
                candidates = self._searched(regions, " ".join(words[:2]), english, words, names, types, None, avoid)
                candidates += [{**c, "source": "model", "pages": []}
                               for c in self.brainstorm(regions, words, names, types, field, avoid)]
                found = [c for c in self._find(candidates, known, prefs, enabled, regions, words, field, title, hidden)
                         if c["openings"] or not c["read"]]  # by field alone, one with nothing to apply for isn't worth a look
            if found:
                break
        self._save(found, user_id, batch, types, group)
        self.conn.execute("UPDATE company_batches SET finished_at = ? WHERE user_id = ? AND id >= ?", (now_iso(), user_id, first))
        self.conn.commit()
        return {"regions": regions, "theme": group["name"] if group else None, "candidates": len(candidates),
                "saved": [c["name"] for c in found], "fitting": sum(bool(c["openings"]) for c in found), "batch": batch}


def _icon(http: httpx.Client, name: str, *urls: str | None) -> tuple[bytes | None, str | None]:
    """(picture, its type) of a suggested company, or two Nones. It only dresses the page: nothing here may break a look."""
    from .research import icon_of

    try:
        found = icon_of(http, name, *urls)
    except Exception:  # noqa: BLE001 - whatever a stranger's site answers
        found = None
    return (found.data, found.kind) if found else (None, None)


def draw_waiting(conn: sqlite3.Connection, http: httpx.Client) -> int:
    """Icons for companies on someone's page without one: still recommended, or in 隐藏记录. Each is looked for once.
    Returns how many have one now."""
    rows = conn.execute("SELECT id, name, careers_url FROM company_suggestions WHERE status IN ('new', 'dismissed') AND logo_at IS NULL").fetchall()
    with ThreadPoolExecutor(CHECKED_AT_ONCE) as pool:  # all fetched first: a write waits for nobody's network
        found = list(pool.map(lambda r: _icon(http, r["name"], r["careers_url"]), rows))
    for r, (data, kind) in zip(rows, found):
        conn.execute("UPDATE company_suggestions SET logo = ?, logo_type = ?, logo_at = ? WHERE id = ?", (data, kind, now_iso(), r["id"]))
    conn.commit()
    return conn.execute("SELECT COUNT(*) AS n FROM company_suggestions WHERE status IN ('new', 'dismissed') AND logo IS NOT NULL").fetchone()["n"]


def like(group: dict | None) -> str:
    return f"，优先「{group['name']}」（像 {'、'.join(group['members'][:3])}）" if group else ""
