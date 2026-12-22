"""Kakao careers public JSON API behind careers.kakao.com (SPA, "카카오 영입").

Careers URL: https://careers.kakao.com/jobs
List API:   https://careers.kakao.com/public/api/job-list?page=N&part=TECHNOLOGY
(The SPA's bundle calls this same-origin endpoint unauthenticated; it returns
the full JD inline -- workContentDesc = duties, qualification = requirements --
so no per-job detail request is needed.)

Server-side narrowing: ``part=TECHNOLOGY`` limits the fetch to the tech job
family (the API also accepts skillSet/company/keyword/employeeType filters,
but no location filter, and employeeType only takes a single code, so there is
no "exclude intern" query). Intern exclusion is therefore client-side: drop
the 인턴/Intern employee type and titles that are intern/campus only.
``신입/경력`` ("new grad or experienced") titles are kept: those postings are
정규직 roles that experienced hires can apply to.

The board itself is Korea-only (Pangyo / Seoul offices), so region restriction
is client-side: fetch() keeps only postings whose location maps into the 8
target regions via normalize_city().

``slug`` is ignored: Kakao runs a single board on careers.kakao.com.
"""
from __future__ import annotations

import re
import time

import httpx

from ..normalize import html_to_text, normalize_city
from . import Posting

API = "https://careers.kakao.com/public/api/job-list"
JOB_URL = "https://careers.kakao.com/jobs/{real_id}"
PART = "TECHNOLOGY"  # tech/research job family, applied server-side
SLEEP = 0.3

# Titles that are intern/campus programs only (신입 alone, not "신입/경력").
_INTERN_TITLE = re.compile(r"인턴|intern|新卒|实习|校招|campus", re.I)
_FRESH_ONLY = re.compile(r"신입")


def is_experienced(title: str, employee_type_en: str | None) -> bool:
    """False for intern/campus-only postings. Mixed 신입/경력 posts count as
    experienced-track (Kakao lists them as 정규직 full-time roles)."""
    if (employee_type_en or "").strip().lower() == "intern":
        return False
    if _INTERN_TITLE.search(title or ""):
        return False
    if _FRESH_ONLY.search(title or "") and "경력" not in (title or ""):
        return False
    return True


def parse_job(job: dict) -> Posting | None:
    real_id = (job.get("realId") or "").strip()
    if not real_id:
        return None
    location = (job.get("locationNameEn") or job.get("locationName") or "").strip()
    duties = html_to_text(job.get("workContentDesc"))
    requirements = html_to_text(job.get("qualification"))
    description = "\n\n".join(part for part in (duties, requirements) if part)
    work_type = f"{job.get('workTypeName') or ''} {job.get('workTypeNameEn') or ''}"
    return Posting(
        source="kakao",
        external_id=real_id,
        title=(job.get("jobOfferTitle") or "").strip(),
        url=JOB_URL.format(real_id=real_id),
        location_raw=location,
        description=description,
        posted_at=(job.get("regDate") or "").strip() or None,
        remote=bool(re.search(r"remote|재택|원격", work_type, re.I)),
    )


def parse(payload: dict) -> list[Posting]:
    return [p for job in payload.get("jobList") or [] if (p := parse_job(job))]


def total_pages(payload: dict) -> int:
    try:
        return max(1, int(payload.get("totalPage") or 1))
    except (TypeError, ValueError):
        return 1


def fetch(http: httpx.Client, slug: str | None) -> list[Posting]:
    """Collect experienced tech-family postings on Kakao's board.

    ``slug`` is ignored (single board per company, see module docstring).
    """
    postings: list[Posting] = []
    page = 1
    pages = 1
    while page <= pages:
        resp = http.get(API, params={"page": page, "part": PART})
        resp.raise_for_status()
        payload = resp.json()
        for job in payload.get("jobList") or []:
            posting = parse_job(job)
            if posting is None:
                continue
            if not is_experienced(posting.title, job.get("employeeTypeNameEn")):
                continue
            if normalize_city(posting.location_raw):  # keep only the 8 target regions
                postings.append(posting)
        pages = total_pages(payload)
        page += 1
        time.sleep(SLEEP)
    return postings
