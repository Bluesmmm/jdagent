"""Collectors turn a company's job board into Posting records. Each module exposes parse() and fetch()."""
from __future__ import annotations

import importlib
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class Posting:
    source: str
    external_id: str
    title: str
    url: str | None
    location_raw: str
    description: str | None  # None: a job the board already has, not read again (its stored description stays)
    salary_raw: str | None = None
    posted_at: str | None = None  # ISO 8601
    remote: bool = False


# Careers-page URL patterns -> (ats, slug). The slug is the captured groups joined with "|"
# (e.g. Workday "nvidia|wd5|NVIDIAExternalCareerSite"), or None for one-board-per-company sites.
# Anything unmatched is "generic" (headless browser + model, later).
_ATS_PATTERNS = [
    ("greenhouse", r"(?:boards|job-boards)\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?(?!embed\b)([\w-]+)"),
    ("greenhouse", r"boards-api\.greenhouse\.io/v1/boards/([\w-]+)"),
    ("lever", r"jobs\.lever\.co/([\w.-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([\w.%-]+)"),
    ("workday", r"([\w-]+)\.(?:(wd\d+)\.)?myworkdayjobs\.com/(?:[a-z]{2}-[A-Za-z]{2}/)?([\w-]+)"),
    ("smartrecruiters", r"(?:careers|jobs)\.smartrecruiters\.com/([\w-]+)"),
    ("workable", r"apply\.workable\.com/(?!j/|api/)([\w-]+)"),
    ("workable", r"(?<![\w.-])(?!apply\.|www\.)([\w-]+)\.workable\.com"),
    ("recruitee", r"(?<![\w.-])([\w-]+)\.recruitee\.com"),
    ("moka", r"app\.mokahr\.com/(?:apply|social-recruitment|campus-recruitment)/([\w-]+)/(\d+)"),
    ("feishu", r"(?<![\w.-])([\w-]+\.jobs\.feishu\.cn)"),
    ("feishu", r"(jobs\.bytedance\.com)"),
    ("beisen", r"(?<![\w.-])([\w-]+)\.zhiye\.com"),
    ("herp", r"herp\.careers/v1/([\w-]+)"),
    ("oracle", r"([\w-]+\.fa\.[\w-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/[a-z]{2}(?:[-_][A-Za-z]{2})?/sites/([\w-]+)"),
    ("successfactors", r"(career\d*\.(?:successfactors\.(?:com|eu)|sapsf\.(?:com|eu|cn)))/career\?(?:[^\"'\s<>]*?&(?:amp;)?)?company=([\w-]+)"),
    # Big companies with their own career sites: one board per company, no slug.
    ("sea", r"careers\.(shopee)\.[a-z.]+"),
    ("sea", r"career\.(sea)\.com"),
    ("sea", r"(sea)\.com/careers"),
    ("apple", r"jobs\.apple\.com"),
    ("amazon", r"amazon\.jobs"),
    ("google", r"(?:www\.)?google\.com/about/careers|careers\.google\.com"),
    ("toyota", r"toyota\.co\.nz/careers|toyota\.qjumpersjobs\.co"),
    ("kakao", r"careers\.kakao\.com"),
    ("singtel", r"groupcareers\.singtel\.com"),
    ("morganstanley", r"morganstanley\.eightfold\.ai"),
    ("janestreet", r"janestreet\.com/join-jane-street"),
    ("microsoft", r"careers\.microsoft\.com"),
    ("tencent", r"careers\.tencent\.com"),
    ("alibaba", r"talent\.alibaba\.com"),
]

# iCIMS boards live on custom domains, so they're set up from the mapping files (slug = careers host).
# Collectors that search a whole company's site and need no slug.
SLUGLESS = {"microsoft", "tencent", "alibaba", "apple", "amazon", "google", "toyota", "kakao", "singtel",
            "morganstanley", "janestreet"}
_MODULES = {"greenhouse", "lever", "ashby", "workday", "smartrecruiters", "workable", "recruitee",
            "moka", "feishu", "beisen", "herp", "icims", "sea", "microsoft", "tencent", "alibaba",
            "apple", "amazon", "google", "toyota", "kakao", "singtel", "morganstanley", "janestreet",
            "oracle", "successfactors", "phenom"}
# Hiring systems many employers share: a link to one of these on a careers page tells where its jobs are.
SHARED = {"greenhouse", "lever", "ashby", "workday", "smartrecruiters", "workable", "recruitee", "moka", "feishu",
          "beisen", "herp", "oracle", "successfactors"}


# Jobs the board already has from the company being collected (external ids). Collectors that need one request per
# job for its description skip those, so only new jobs cost a request.
_known: ContextVar[frozenset] = ContextVar("known_postings", default=frozenset())


@contextmanager
def known_postings(ids):
    token = _known.set(frozenset(ids or ()))
    try:
        yield
    finally:
        _known.reset(token)


# Set while someone only wants to see what a company hires for (推荐新公司): jobs are listed, none is opened.
_listing: ContextVar[bool] = ContextVar("listing_only", default=False)


@contextmanager
def listing_only():
    token = _listing.set(True)
    try:
        yield
    finally:
        _listing.reset(token)


def only_listing() -> bool:
    return _listing.get()


def is_known(external_id: str) -> bool:
    return only_listing() or external_id in _known.get()


MAX_AGE_DAYS = 21  # the board keeps jobs three weeks (pipeline.MAX_AGE_DAYS); older ones aren't worth a request


def too_old(posted_at: str | None) -> bool:
    """Posted more than three weeks ago by the site's own date: the board would delete it straight away."""
    from datetime import datetime, timedelta, timezone

    from ..normalize import parse_time

    posted = parse_time(posted_at)
    return bool(posted) and posted < datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)


def detect_ats(url: str | None) -> tuple[str, str | None]:
    for ats, pattern in _ATS_PATTERNS:
        m = re.search(pattern, url or "", flags=re.I)
        if m:
            return ats, ("|".join(m.groups("")) if m.groups() else None)
    return "generic", None


def get_collector(ats: str):
    if ats not in _MODULES:
        return None
    return importlib.import_module(f"{__name__}.{ats}")
