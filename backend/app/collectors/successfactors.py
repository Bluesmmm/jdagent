"""SAP SuccessFactors careers sites, two kinds.

Classic career section, slug "{host}|{company}" (e.g. "career10.successfactors.com|hshmanagem", The Peninsula):
  GET https://{host}/career?company={company}&career_ns=job_listing_summary&resultType=XML&rcm_site_locale={locale}
  One XML feed holds every job with its description. The feed is only loosely XML (some elements have no name), so it
  is read with patterns. It often has no location: then the place is read from the title and the start of the
  description ("The Peninsula Paris …").

Career site builder ("RMK"), slug "rmk|{host}" (e.g. "rmk|careers.singaporeair.com", "rmk|careers.ey.com"):
  GET https://{host}/search/?q=&locationsearch={place}&startrow={n}   result pages: title, link, location, date
  GET https://{host}{job link}                                         the job's page: its description
  Searched for each place someone wants; locations like "SG" or "SG, 048583" are country codes. Only new jobs' pages
  are read; jobs the board already has come back without a description and keep the stored one.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from html import unescape

import httpx

from ..normalize import html_to_text, normalize_city, wanted_places
from ..places import COUNTRIES, country_by_code, mentions
from . import Posting, is_known, too_old

FEED = "https://{host}/career"
LOCALES = ("en_US", "en_GB")  # the feed answers only in a locale the site has
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
MAX_PAGES = 20  # result pages per place and run
MAX_DETAILS = 60  # new jobs read per run; the rest come in the next runs
SLEEP = 0.4
_LOCATION_LABEL = re.compile(r"location|city|country|地点|城市|国家|地區|地区", re.I)


# ---------- classic feed ----------
def _field(block: str, tag: str) -> str:
    m = re.search(rf"<{tag}>\s*(?:<!\[CDATA\[(.*?)\]\]>|([^<]*))\s*</{tag}>", block, re.S)
    return ((m.group(1) if m.group(1) is not None else m.group(2)) or "").strip() if m else ""


def _us_date(text: str) -> str | None:
    try:
        return datetime.strptime(text.strip(), "%m/%d/%Y").date().isoformat()
    except ValueError:
        return None


def _place_from_text(title: str, description: str) -> str:
    """Where a job is when the feed doesn't say: the first city (else country) its title or opening lines name."""
    found = mentions(f"{title}\n{description[:1500]}")
    city = next((p for p in found if not p.is_country), None)
    chosen = city or (found[0] if found else None)
    if not chosen:
        return ""
    country = COUNTRIES[chosen.country].en.replace(" SAR", "")
    return country if chosen.is_country else f"{chosen.en}, {country}"


def parse_feed(xml: str, slug: str) -> list[Posting]:
    host, company = slug.split("|", 1)
    postings = []
    for block in re.findall(r"<Job>(.*?)</Job>", xml, re.S):
        req_id = _field(block, "ReqId")
        title = unescape(_field(block, "JobTitle"))
        if not req_id or not title:
            continue
        description = html_to_text(_field(block, "Job-Description"))
        filters = re.findall(r"<label>\s*([^<]*?)\s*</label>\s*<value>\s*(?:<!\[CDATA\[(.*?)\]\]>|([^<]*))\s*</value>", block, re.S)
        location = "; ".join(v1 or v2 for label, v1, v2 in filters if _LOCATION_LABEL.search(label) and (v1 or v2))
        postings.append(Posting(
            source="successfactors", external_id=f"{company}:{req_id}", title=title,
            url=f"https://{host}/career?company={company}&career_ns=job_listing&career_job_req_id={req_id}",
            location_raw=location.strip() or _place_from_text(title, description), description=description,
            posted_at=_us_date(_field(block, "Posted-Date"))))
    return postings


def _fetch_feed(http: httpx.Client, slug: str) -> list[Posting]:
    host, company = slug.split("|", 1)
    best: list[Posting] = []
    for locale in LOCALES:
        resp = http.get(FEED.format(host=host), params={"company": company, "career_ns": "job_listing_summary",
                                                        "resultType": "XML", "rcm_site_locale": locale},
                        headers={"User-Agent": UA})
        resp.raise_for_status()
        found = parse_feed(resp.text, slug)
        if len(found) > len(best):
            best = found
        time.sleep(SLEEP)
    return [p for p in best if normalize_city(p.location_raw)]


# ---------- career site builder ----------
def _location_text(raw: str) -> str:
    """ "SG" or "SG, 048583" (a country code, maybe a postcode) -> "Singapore"; anything else as it is."""
    text = re.sub(r"\s+", " ", unescape(raw or "")).strip()
    m = re.match(r"^([A-Z]{2,3})(?:\s*,\s*[\w -]+)?$", text)
    country = country_by_code(m.group(1)) if m else None
    return country.en.replace(" SAR", "") if country else text


def _first(pattern: str, text: str) -> str:
    m = re.search(pattern, text, re.S)
    return re.sub(r"\s+", " ", unescape(m.group(1))).strip() if m else ""


def _row_date(text: str) -> str | None:
    for fmt in ("%d %b %Y", "%b %d, %Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_results(html: str, host: str) -> tuple[list[Posting], int | None]:
    """One result page -> (postings without descriptions, how many results there are in all)."""
    postings, seen = [], set()
    for row in re.findall(r'<tr class="data-row[^"]*">(.*?)</tr>', html, re.S):
        link = re.search(r'<a[^>]*class="jobTitle-link[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', row, re.S) or \
            re.search(r'<a[^>]*href="([^"]+)"[^>]*class="jobTitle-link[^"]*"[^>]*>(.*?)</a>', row, re.S)
        if not link:
            continue
        href = unescape(link.group(1))
        job_id = (re.search(r"/(\d+)/?(?:\?.*)?$", href) or re.search(r"(\d{5,})", href))
        if not job_id or job_id.group(1) in seen:
            continue
        seen.add(job_id.group(1))
        url = href if href.startswith("http") else f"https://{host}{href}"
        postings.append(Posting(
            source="successfactors", external_id=f"{host}:{job_id.group(1)}",
            title=re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", link.group(2)))).strip(), url=url,
            location_raw=_location_text(_first(r'<span class="jobLocation">\s*(.*?)\s*</span>', row)),
            description=None, posted_at=_row_date(_first(r'<span class="jobDate">\s*(.*?)\s*</span>', row))))
    total = re.search(r"of\s*<b>\s*([\d,]+)\s*</b>", html)
    return postings, int(total.group(1).replace(",", "")) if total else None


def _description_html(page: str) -> str:
    """The job description's HTML: the jobdescription span, to its own closing tag."""
    start = page.find('class="jobdescription"')
    if start < 0:
        return ""
    start = page.find(">", start) + 1
    depth, pos = 1, start
    for m in re.finditer(r"<span\b|</span\s*>", page[start:], re.I):
        depth += 1 if m.group(0).lower().startswith("<span") else -1
        if depth == 0:
            return page[start:start + m.start()]
        pos = start + m.end()
    return page[start:pos]


def _posted(page: str) -> str | None:
    raw = _first(r'itemprop="datePosted"[^>]*content="([^"]+)"', page)
    try:
        return datetime.strptime(raw, "%a %b %d %H:%M:%S %Z %Y").replace(tzinfo=timezone.utc).isoformat()
    except ValueError:
        return None


def parse_job(page: str, stub: Posting) -> Posting:
    title = _first(r'itemprop="title"[^>]*>(.*?)</span>', page) or stub.title
    return Posting(source=stub.source, external_id=stub.external_id, title=re.sub(r"<[^>]+>", "", title).strip(),
                   url=stub.url, location_raw=stub.location_raw, description=html_to_text(_description_html(page)),
                   posted_at=_posted(page) or stub.posted_at)


def _fetch_rmk(http: httpx.Client, host: str) -> list[Posting]:
    stubs: dict[str, Posting] = {}
    for place in wanted_places():
        startrow = 0
        for _ in range(MAX_PAGES):
            resp = http.get(f"https://{host}/search/", params={"q": "", "locationsearch": place.en.replace(" SAR", ""),
                                                              "startrow": startrow}, headers={"User-Agent": UA})
            resp.raise_for_status()
            page, total = parse_results(resp.text, host)
            fresh = [p for p in page if p.external_id not in stubs]
            for p in fresh:
                if normalize_city(p.location_raw):
                    stubs[p.external_id] = p
            startrow += len(page)
            if not fresh or total is None or startrow >= total:
                break  # done (or the site sent the same page again)
            time.sleep(SLEEP)
        time.sleep(SLEEP)
    postings, read = [], 0
    for stub in stubs.values():
        if is_known(stub.external_id):
            postings.append(stub)
            continue
        if read >= MAX_DETAILS or too_old(stub.posted_at):
            continue  # next run; or too old to keep
        resp = http.get(stub.url, headers={"User-Agent": UA})
        resp.raise_for_status()
        postings.append(parse_job(resp.text, stub))
        read += 1
        time.sleep(SLEEP)
    return postings


def parse(text: str, slug: str) -> list[Posting]:
    """A classic feed (slug host|company), or one RMK result page (slug rmk|host)."""
    kind, _, rest = (slug or "").partition("|")
    return parse_results(text, rest)[0] if kind == "rmk" else parse_feed(text, slug)


def fetch(http: httpx.Client, slug: str) -> list[Posting]:
    kind, _, rest = (slug or "").partition("|")
    if not rest:
        raise ValueError(f"successfactors slug must be host|company or rmk|host, got {slug!r}")
    return _fetch_rmk(http, rest) if kind == "rmk" else _fetch_feed(http, slug)
