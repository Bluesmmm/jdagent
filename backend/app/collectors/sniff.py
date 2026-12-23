"""Which hiring system a careers page runs on, from the page itself: where it redirects, the hiring-system addresses
it links to, and the marks a few systems leave in their pages.

  sniff(http, "https://jobs.hilton.com")  -> ("oracle", "efet.fa.us2.oraclecloud.com|CX_1")
  sniff(http, "https://careers.ey.com")   -> ("successfactors", "rmk|careers.ey.com")
  sniff(http, "https://careers.dhl.com")  -> ("phenom", "careers.dhl.com|global|en_global")
  from_site(http, "https://friendli.ai")  -> (("ashby", "friendliai"), "https://friendli.ai/careers")
"""
from __future__ import annotations

import re
from html import unescape
from urllib.parse import urljoin, urlparse

import httpx

from . import _MODULES, SHARED, detect_ats

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
_URLS = re.compile(r"""https?://[^\s"'<>\\)]+|(?:href|src|action|data-url)\s*=\s*["']([^"']+)["']""", re.I)
_RMK = ("rmkcdn.successfactors.com", "jobs2web.com", "/platform/js/jquery/jquery.ui")
_PHENOM = re.compile(r"phenompeople|phApp\.ddo|cdn\.phenompeople", re.I)


def from_html(html: str, final_url: str) -> tuple[str, str] | None:
    """The hiring system behind a careers page's HTML (and the address it ended up at)."""
    host = urlparse(final_url).netloc.lower()
    ats, slug = detect_ats(final_url)
    if ats in _MODULES and (slug or ats not in SHARED):
        return ats, slug
    text = unescape(html or "")
    # Links to a shared hiring system: an Oracle site, a SuccessFactors career section, Greenhouse, Workday …
    for m in _URLS.finditer(text):
        link = m.group(1) or m.group(0)
        ats, slug = detect_ats(link)
        if ats in SHARED and slug:
            return ats, slug
    low = text.lower()
    if looks_like_rmk(low) and re.search(r"/search/\?|locationsearch", low):
        return "successfactors", f"rmk|{host}"
    if "atsx-throne/hire-fe-prod/portal" in low:  # 飞书招聘 under the company's own domain (jobs.kunlun.com)
        return "feishu", host
    if _PHENOM.search(text):
        # A Phenom site has a version per region and language ("en_global", "tw_apac" …): the English global one if
        # it has it, else any English one. The country part of the address is the locale's second half.
        locales = list(dict.fromkeys(m.group(1).lower() for m in re.finditer(r'"locale"\s*:\s*"([a-z]{2}_[a-z]{2,10})"', text, re.I)))
        if locales:
            locale = "en_global" if "en_global" in locales else next((x for x in locales if x.startswith("en_")), locales[0])
            return "phenom", f"{host}|{locale.split('_', 1)[1]}|{locale}"
    return None


def looks_like_rmk(html_lower: str) -> bool:
    return any(mark in html_lower for mark in _RMK)


def sniff(http: httpx.Client, url: str | None) -> tuple[str, str] | None:
    """Fetch a careers page and tell which hiring system it runs on; None when it isn't one the board can read."""
    if not url or not url.startswith("http"):
        return None
    try:
        resp = http.get(url, headers={"User-Agent": UA, "Accept": "text/html,*/*"}, follow_redirects=True, timeout=20)
    except httpx.HTTPError:
        return None
    if resp.status_code >= 400:
        return None
    found = from_html(resp.text[:3_000_000], str(resp.url))
    if found or not looks_like_rmk(resp.text[:3_000_000].lower()):
        return found
    # A SuccessFactors career site whose home page has no search box: its search page tells.
    host = urlparse(str(resp.url)).netloc.lower()
    try:
        search = http.get(f"https://{host}/search/", params={"q": "", "locationsearch": ""},
                          headers={"User-Agent": UA}, follow_redirects=True, timeout=20)
    except httpx.HTTPError:
        return None
    if search.status_code < 400 and re.search(r'class="data-row|id="searchresults"|paginationLabel', search.text):
        return "successfactors", f"rmk|{host}"
    return None


# Where a company's site says it hires, in the languages of the sites the board reads.
_CAREERS_LINK = re.compile(r"career|\bjobs?\b|join[-_ ]?us|/join\b|recruit|hiring|work[-_ ]with[-_ ]us|vacanc|加入|招聘|招贤|诚聘|人才|採用|求人|募集|채용|인재", re.I)
# Pages about working there, not where it hires.
_NOT_OPENINGS = re.compile(r"privacy|policy|cookie|terms|blog|news|press|stories|story|event|culture|benefit|diversity|alumni|podcast|/faq", re.I)
_ANCHOR = re.compile(r"<a\b[^>]*?href\s*=\s*[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
MAX_LINKS = 4


def careers_links(html: str, base: str) -> list[str]:
    """The links on a page that lead to where the company hires, by their text or address; the likeliest first."""
    found: dict[str, int] = {}
    for href, inner in _ANCHOR.findall(html):
        url = urljoin(base, unescape(href.strip()))
        text = re.sub(r"<[^>]+>|\s+", " ", inner).strip()
        if not url.startswith("http") or re.search(r"\.(?:pdf|docx?|zip|png|jpe?g)(?:$|\?)", url, re.I):
            continue
        path = url.split("://", 1)[1]
        if _NOT_OPENINGS.search(path):
            continue
        score = 2 * bool(len(text) <= 40 and _CAREERS_LINK.search(text)) + bool(_CAREERS_LINK.search(path))
        if score:
            found[url] = max(score, found.get(url, 0))
    return sorted(found, key=lambda u: (-found[u], len(u)))[:MAX_LINKS]


def from_site(http: httpx.Client, url: str | None) -> tuple[tuple[str, str] | None, str | None]:
    """From a company's own site (its home or careers page) to its hiring system, by the links it puts there itself:
    ((ats, slug) or None, its careers page as far as it was found). (None, None) when the site doesn't answer. A page
    that is the careers page already stays that: its links lead to subsidiaries' pages and the like."""
    page = _page(http, url)
    if not page:
        return None, None
    found = from_html(*page)
    if found:
        return found, page[1]
    if looks_like_rmk(page[0].lower()):
        return sniff(http, url), page[1]
    links = careers_links(*page)
    for link in links:
        ats, slug = detect_ats(link)
        found = (ats, slug) if ats in SHARED else sniff(http, link)
        if found:
            return found, link
    return None, page[1] if not links or _CAREERS_LINK.search(page[1].split("://", 1)[-1]) else links[0]


def _page(http: httpx.Client, url: str | None) -> tuple[str, str] | None:
    if not url or not url.startswith("http"):
        return None
    try:
        resp = http.get(url, headers={"User-Agent": UA, "Accept": "text/html,*/*"}, follow_redirects=True, timeout=20)
    except httpx.HTTPError:
        return None
    return (resp.text[:3_000_000], str(resp.url)) if resp.status_code < 400 else None
