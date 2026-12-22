"""Discovery for the daily report's 「推荐新公司」 section: companies outside the board's list that are hiring for
one account's directions in its regions right now. Each account gets its own (any profession, any region).

1. Find candidates: GLM web search (best for Chinese-language sources) plus GLM's own knowledge of the field.
2. Check them: resolve each candidate's job board and fetch it; keep the relevant open roles in your regions.
3. Save up to a handful per day with evidence. Unverified candidates are kept only with a source link.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import date

import httpx

from .collectors import detect_ats, get_collector
from .db import now_iso
from .llm import GLMClient, LLMError
from .normalize import regions_wanted
from .places import locate, place

SEARCH_URL = "https://open.bigmodel.cn/api/paas/v4/web_search"
SEARCH_ENGINE = "search_pro"
SEARCH_COST_CNY = 0.03
REGIONS_PER_DAY = 3
MAX_CANDIDATES = 12
MAX_NEW_PER_DAY = 6
MAX_UNVERIFIED_PER_DAY = 2  # leads we couldn't check against a job board
# Boards cheap enough to fetch while checking a candidate.
VERIFY_ATS = {"greenhouse", "lever", "ashby", "recruitee", "workable"}
# The first account's field: titles that count as relevant when an account has no words of its own.
AI_TITLE = (r"research|scientist|machine learning|\bml\b|\bai\b|llm|deep learning|reinforcement|\brl\b|post-?training|"
            r"alignment|agent|inference|evaluation|\bevals?\b|算法|研究|大模型|强化学习|后训练|智能体|机器学习")


def relevant_title(words: list[str]) -> re.Pattern:
    """Titles that fit an account: any of its directions or keywords (split into words); the AI field's English
    titles too when its directions are the AI ones (or it has none)."""
    from .prefs import DIRECTIONS

    parts = []
    for w in words:
        for piece in re.split(r"[\s/、,，]+", w.lower()):
            if len(piece) < 2:
                continue
            if piece.isascii():  # an English word starts a word in the title ("chef" in "Chefs", not "ai" in "Chair")
                parts.append(r"\b" + re.escape(piece) + (r"\b" if len(piece) <= 3 else ""))
            else:
                parts.append(re.escape(piece))
    if not parts or set(words) & set(DIRECTIONS):
        parts.append(AI_TITLE)
    return re.compile("|".join(dict.fromkeys(parts)), re.I)


def name_key(name: str) -> str:
    key = re.sub(r"[\s\-_.,()（）]+", "", (name or "").lower())
    key = re.sub(r"^(株式会社|有限会社)", "", key)
    return re.sub(r"(inc|ltd|limited|corp|corporation|株式会社|有限会社|有限公司)$", "", key)


def todays_regions(regions: list[str], today: date | None = None) -> list[str]:
    """Rotate through the regions a few at a time so every region comes up every few days."""
    if len(regions) <= REGIONS_PER_DAY:
        return list(regions)
    start = ((today or date.today()).toordinal() * REGIONS_PER_DAY) % len(regions)
    return [regions[(start + i) % len(regions)] for i in range(REGIONS_PER_DAY)]


def slug_candidates(name: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", name.lower())
    if not words:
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
        if not self.search_key:
            return []
        started = time.monotonic()
        try:
            resp = self.http.post(SEARCH_URL, headers={"Authorization": f"Bearer {self.search_key}"}, timeout=60, json={
                "search_engine": SEARCH_ENGINE, "search_query": query, "count": 10,
                "search_recency_filter": "oneMonth", "content_size": "medium"})
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            self._log_search(started, str(exc))
            return []
        if resp.status_code != 200 or data.get("error"):
            self._log_search(started, f"HTTP {resp.status_code}: {data.get('error')}")
            return []
        self._log_search(started, None)
        return [{"title": r.get("title") or "", "url": r.get("link") or "", "snippet": (r.get("content") or "")[:400],
                 "date": r.get("publish_date") or ""} for r in data.get("search_result") or [] if r.get("link")]

    def _log_search(self, started: float, error: str | None) -> None:
        self.conn.execute(
            """INSERT INTO llm_calls (purpose, model, ok, error, cost_cny, latency_ms, created_at)
               VALUES ('web_search', ?, ?, ?, ?, ?, ?)""",
            (SEARCH_ENGINE, 0 if error else 1, error, None if error else SEARCH_COST_CNY,
             int((time.monotonic() - started) * 1000), now_iso()))
        self.conn.commit()

    def _ask(self, purpose: str, prompt: str) -> list[dict]:
        messages = [{"role": "user", "content": prompt}]
        for model in (self.model, self.fallback_model):
            try:
                out = self.llm.chat_json(purpose=purpose, model=model, messages=messages, reasoning_effort="high", max_tokens=8192)
                return [c for c in (out.get("companies") or []) if isinstance(c, dict) and c.get("name")]
            except LLMError:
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

    def propose(self, regions: list[str], directions: list[str], known: list[str], results: list[dict],
                types: list[str] | None = None) -> list[dict]:
        schema = {"companies": [{"name": "公司名", "regions": regions[:1], "company_type": "|".join(types or ["公司类型"]),
                                 "why": "40 字以内：为什么值得看", "evidence_url": "必须是下面某条结果的链接",
                                 "careers_url": "结果里出现的官方招聘页，没有就留空"}]}
        lines = "\n".join(f"[{i}] {r['title']} | {r['url']} | {r['date']}\n{r['snippet']}" for i, r in enumerate(results))
        return self._ask("discover-search", f"""下面是网页搜索结果。找出正在 {"、".join(regions)} 招聘以下方向岗位的公司或研究机构：{"、".join(directions)}。
要求：
- 只要真实存在、确实在这些地区招人的雇主；不要猎头、外包、招聘平台、媒体。
- 不要已经在名单里的：{"、".join(known)}
- 最多 8 家。regions 只能从这些里选：{"、".join(regions)}。
只输出 JSON：{json.dumps(schema, ensure_ascii=False)}

搜索结果：
{lines}""")

    def brainstorm(self, regions: list[str], directions: list[str], known: list[str], types: list[str] | None = None,
                   field: str = "") -> list[dict]:
        schema = {"companies": [{"name": "公司名（用官方英文名或中文名）", "regions": regions[:1],
                                 "company_type": "|".join(types or ["公司类型"]), "why": "40 字以内：做什么、为什么适合",
                                 "careers_url": "官方招聘页 URL（不确定就留空，不要编造）"}]}
        about = f"求职者：{field}\n" if field else ""
        return self._ask("discover-model", f"""{about}推荐在 {"、".join(regions)} 可能在招以下方向岗位的雇主：{"、".join(directions)}。
大公司、中小公司都可以，优先近一两年活跃招人的。不要猎头、外包和招聘平台。
不要已经在名单里的：{"、".join(known)}
最多 8 家。regions 只能从这些里选：{"、".join(regions)}。
只输出 JSON：{json.dumps(schema, ensure_ascii=False)}""")

    # ---------- checking ----------
    def resolve_board(self, name: str, careers_url: str | None, guess: bool = True) -> tuple[str, str | None] | None:
        """The hiring system behind a company's careers page: from its address, from the page itself (Oracle,
        SuccessFactors, Phenom, links to Greenhouse or Workday …), else (with `guess`) a guess at small companies'
        usual boards."""
        from .collectors.sniff import sniff

        ats, slug = detect_ats(careers_url)
        if ats != "generic":
            return ats, slug
        found = sniff(self.http, careers_url)
        if found:
            return found
        if not guess:
            return None
        for guess_ats in ("greenhouse", "ashby", "lever"):
            for slug in slug_candidates(name):
                if self._board_exists(guess_ats, slug):
                    return guess_ats, slug
        return None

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

    def relevant_openings(self, ats: str, slug: str | None, regions: list[str], title: re.Pattern | None = None
                          ) -> list[dict]:
        module = get_collector(ats)
        if ats not in VERIFY_ATS or not module:
            return []
        try:
            with regions_wanted(regions):  # the board reads where this account wants to work
                postings = module.fetch(self.http, slug)
        except (httpx.HTTPError, ValueError, KeyError):
            return []
        wanted = set(regions)
        title = title or relevant_title([])
        out = []
        for p in postings:
            city, country = locate(p.location_raw, wanted)
            region = city if city in wanted else country if country in wanted else None
            if region and title.search(p.title):
                out.append({"title": p.title, "url": p.url, "region": region})
        return out

    # ---------- run ----------
    def known_keys(self, user_id: int) -> set[str]:
        keys = {name_key(r["name"]) for r in self.conn.execute("SELECT name FROM companies")}
        keys |= {name_key(r["short_name"]) for r in self.conn.execute("SELECT short_name FROM companies WHERE short_name IS NOT NULL")}
        keys |= {r["name_key"] for r in self.conn.execute("SELECT name_key FROM company_suggestions WHERE user_id = ?", (user_id,))}
        return keys

    def run(self, prefs: dict, today: date | None = None, user_id: int = 1, profile: dict | None = None) -> dict:
        """Today's suggestions for one account, from its own regions, directions and keywords."""
        profile = profile or {}
        enabled = [label for label, on in (prefs.get("cities") or {}).items() if on and place(label)]
        regions = todays_regions(enabled, today)
        directions = [d for d, w in prefs["directions"].items() if w >= 3] or list(prefs["directions"])[:3]
        keywords = list(profile.get("keywords") or [])
        if not regions or not (directions or keywords):
            return {"skipped": "还没有地区或方向"}
        types = list(prefs.get("companyTypes") or {})
        english = [k for k in keywords if k.isascii()][:2]
        title = relevant_title(directions + keywords)
        known_names = [r["name"] for r in self.conn.execute("SELECT name FROM companies WHERE active = 1")]
        known = self.known_keys(user_id)

        candidates: list[tuple[dict, str, list[dict]]] = []
        for region in regions:
            p = place(region)
            words = " ".join((directions or keywords)[:2])
            results = self.web_search(f"{p.label} {words} 招聘")
            if english or p.country != "中国":
                results += self.web_search(f"{p.en} {' '.join(english) or words} hiring")
            urls = {r["url"] for r in results}
            for c in self.propose([region], directions or keywords, known_names, results, types) if results else []:
                if c.get("evidence_url") in urls:  # the model must point at a page we actually saw
                    candidates.append((c, "web_search", [r for r in results if r["url"] == c["evidence_url"]]))
        for c in self.brainstorm(regions, directions or keywords, known_names, types, profile.get("summary") or ""):
            candidates.append((c, "model", []))

        saved, checked, unverified = [], 0, 0
        for c, source, pages in candidates:
            key = name_key(c["name"])
            if not key or key in known or checked >= MAX_CANDIDATES or len(saved) >= MAX_NEW_PER_DAY:
                continue
            known.add(key)
            checked += 1
            c_regions = [r for r in (c.get("regions") or []) if r in enabled] or regions
            board = self.resolve_board(c["name"], c.get("careers_url"))
            openings = self.relevant_openings(*board, c_regions, title) if board else []
            if board and board[0] in VERIFY_ATS and not openings:
                continue  # its board has nothing relevant in your regions right now
            evidence = [{"title": o["title"], "url": o["url"]} for o in openings[:5]] or \
                [{"title": p["title"], "url": p["url"]} for p in pages[:1]]
            if not evidence and not board:
                continue  # nothing to back it up
            if not openings:
                if unverified >= MAX_UNVERIFIED_PER_DAY:
                    continue
                unverified += 1
            regions_found = sorted({o["region"] for o in openings}) or c_regions
            self.conn.execute(
                """INSERT OR IGNORE INTO company_suggestions (name, name_key, regions, company_type, why, evidence, verified,
                       careers_url, ats, ats_slug, source, created_at, user_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (c["name"].strip(), key, json.dumps(regions_found, ensure_ascii=False),
                 c.get("company_type") if c.get("company_type") in types else None,
                 (c.get("why") or "").strip()[:120], json.dumps(evidence, ensure_ascii=False), int(bool(openings)),
                 c.get("careers_url") or None, board[0] if board else None, board[1] if board else None, source, now_iso(),
                 user_id))
            saved.append(c["name"])
        self.conn.commit()
        return {"regions": regions, "candidates": len(candidates), "checked": checked, "saved": saved}
