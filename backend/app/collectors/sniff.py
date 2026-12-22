"""Which hiring system a careers page runs on, from the page itself: where it redirects, the hiring-system addresses
it links to, and the marks a few systems leave in their pages.

  sniff(http, "https://jobs.hilton.com")  -> ("oracle", "efet.fa.us2.oraclecloud.com|CX_1")
  sniff(http, "https://careers.ey.com")   -> ("successfactors", "rmk|careers.ey.com")
  sniff(http, "https://careers.dhl.com")  -> ("phenom", "careers.dhl.com|global|en_global")
"""
from __future__ import annotations

import re
from html import unescape
from urllib.parse import urlparse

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
