"""Shapes database rows into the objects the board (prototype_web_demo/app.js) renders, for one account:
window.DEMO_JOBS, DEMO_RESUMES, DEMO_PREFS, DEMO_SYNC, DEMO_STATE (your bookmarks, hides, likes) and DEMO_PROFILE.
Jobs are shared; scores, insights, preferences and actions are each account's own."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from . import bloggers, db, following, memory, research, taste
from .agent import sources_overview
from .normalize import ago, parse_time as _parse_time
from .places import COUNTRIES, all_labels, says_where
from .prefs import DEFAULT_SETTINGS, LOW_FREEDOM, dims_of, freedom_level, pay_cny_year, salary_units
from .userprefs import get_profile, get_sources, onboarded, set_sources, user_settings  # noqa: F401

SOURCE_LABELS = {
    "greenhouse": ("官网直采", "Greenhouse"),
    "lever": ("官网直采", "Lever"),
    "ashby": ("官网直采", "Ashby"),
    "microsoft": ("官网直采", "微软招聘"),
    "tencent": ("官网直采", "腾讯招聘"),
    "alibaba": ("官网直采", "阿里招聘"),
    "boss": ("BOSS直聘", "BOSS直聘"),
    "maimai": ("脉脉", "脉脉"),
    "linkedin": ("LinkedIn", "LinkedIn"),
    "xhs": ("小红书", "小红书"),
    "1p3a": ("一亩三分地", "一亩三分地"),
    "x": ("X 团队直招", "X"),
    "manual": ("手动添加", "手动添加"),
}
CURATED_DAYS = 3


def logo_for(name: str) -> str:
    name = (name or "?").strip()
    if re.match(r"[一-鿿]", name):
        return name[:2]
    words = re.findall(r"[A-Za-z0-9]+", name)
    if len(words) >= 2:
        return (words[0][0] + words[1][0]).upper()
    return (words[0][:2] if words else name[:2]).upper()


_settings = user_settings  # older name, still used around the code


def _job(row: sqlite3.Row, scores: dict, curated: set[int], facts: dict, custom_names: dict[str, str] | None = None) -> dict:
    if row["source"].startswith("custom:"):
        source_type, source_detail = "自定义数据源", (custom_names or {}).get(row["source"]) or "自定义数据源"
    else:
        source_type, source_detail = SOURCE_LABELS.get(row["source"], ("官网直采", row["source"].title()))
    posted_label, posted_hours = ago(row["posted_at"] or row["first_seen_at"])
    reasons = json.loads(row["reasons"] or "[]")
    nowhere = not row["city"] and not says_where(row["location_raw"])  # a post on X may not say where the job is
    city = row["city"] or (row["location_raw"] if not nowhere else "远程" if (row["location_raw"] or "").strip() else "地点未注明")
    short = row["short_name"] or row["company_name"]
    level = freedom_level((facts["freedom"] or {}).get("score"))
    return {
        "id": f"job-{row['id']}",
        "company": row["company_name"],
        "companyShort": short,
        "companyLogo": logo_for(short),
        "logo": facts["logo"],  # its icon's address, when there is one
        "companyType": row["insight_type"] or row["company_type"] or "未分类",  # the kind this account cares about
        "companySize": row["company_size"] or "规模待核实",
        "companyDiscovery": "新发现" if row["origin"] == "discovered" else "已追踪",
        "title": row["title"],
        "city": city,
        "country": row["country"] or "",
        "nowhere": nowhere,
        "remote": "可远程" if row["remote"] else city if nowhere else f"{city}线下",
        "visa": row["visa"] == "yes",
        "visaNo": row["visa"] == "no",  # says it won't sponsor one; neither of the two: the posting doesn't say
        "level": row["level"] or "不确定",
        "directions": json.loads(row["directions"] or "[]"),
        "sourceType": source_type,
        "sourceDetail": source_detail,
        "directKind": row["direct_kind"],
        "directUrl": row["direct_url"] or "",
        "applyUrl": row["apply_url"] or "",
        "postedAgo": posted_label,
        "postedHours": posted_hours,
        "foundAt": row["first_seen_at"],  # when the board first had it
        "dailyCurated": row["id"] in curated,
        "verdict": row["verdict"] or "观望",
        "wlbTag": f"自由度 {research.LEVEL_TEXT.get(level, '待核实')}",
        "wlbLevel": level,  # good | mid | warn once people's reviews were looked up; not knowing never hides a job
        "salaryHint": row["salary_raw"] or "暂无公开薪资数据",
        "payCny": list(pay) if (pay := pay_cny_year(row["salary_raw"])) else None,  # 万元人民币 a year, roughly
        "oneLine": row["one_line"] or "",
        "scoresByResume": scores,
        "analysis": {
            "jd": reasons,
            "fitSummary": row["fit_summary"] or "",
            **{k: facts[k] for k in ("moves", "reputation", "freedom", "pay", "interview", "at")},
        },
        "rewritesByResume": {rid: {"strategy": "", "items": [], "gaps": []} for rid in scores},
    }


def board_jobs(conn: sqlite3.Connection, user_id: int = db.OWNER_ID, job_ids: list[int] | None = None,
               daily_count: int | None = None, folded: bool = False) -> list[dict]:
    """One account's board: scored open jobs their preferences keep, plus jobs they hid (for the 已隐藏 tab) and
    jobs they added. `folded`: also those folded away for their 自由度 alone, which the page folds itself and counts."""
    memory.expire_hidden_jobs(conn)
    custom_names = {f"custom:{r['id']}": r["name"]
                    for r in conn.execute("SELECT id, name FROM custom_sources WHERE user_id = ?", (user_id,))}
    where = """j.status = 'open'
               AND (u.filter_reason IS NULL OR u.filter_reason = :low OR (j.source = 'manual' AND COALESCE(j.owner_id, 1) = :uid)
                    OR EXISTS (SELECT 1 FROM user_actions a WHERE a.user_id = :uid AND a.job_id = j.id AND a.kind = 'hide'))"""
    params: dict = {"uid": user_id, "low": LOW_FREEDOM if folded else ""}
    if job_ids:
        marks = ",".join(f":j{i}" for i in range(len(job_ids)))
        where = f"j.id IN ({marks})"
        params.update({f"j{i}": v for i, v in enumerate(job_ids)})
    rows = conn.execute(
        f"""SELECT j.*, c.name AS company_name, c.short_name, c.company_type, c.company_size, c.origin,
                   i.directions, i.level, i.visa, i.one_line, i.fit_summary, i.reasons, i.verdict,
                   i.company_type AS insight_type, u.filter_reason AS folded_for,
                   (SELECT MAX(s.total) FROM scores s JOIN resumes r ON r.id = s.resume_id
                    WHERE s.job_id = j.id AND r.user_id = :uid) AS best_total
            FROM jobs j JOIN companies c ON c.id = j.company_id
            JOIN insights i ON i.job_id = j.id AND i.user_id = :uid
            LEFT JOIN user_jobs u ON u.job_id = j.id AND u.user_id = :uid
            WHERE {where}
            ORDER BY best_total DESC""",
        params,
    ).fetchall()
    hidden = {r["job_id"] for r in conn.execute("SELECT job_id FROM user_actions WHERE user_id = ? AND kind = 'hide'", (user_id,))}
    since = datetime.now(timezone.utc) - timedelta(days=CURATED_DAYS)
    fresh = [r for r in rows if r["id"] not in hidden and not r["folded_for"] and r["verdict"] in ("主投", "可试")
             and (_parse_time(r["first_seen_at"]) or since) >= since]
    count = daily_count or DEFAULT_SETTINGS["dailyCount"]
    curated = {r["id"] for r in fresh[:count]}
    jobs, companies, found = [], {}, research.scores(conn)
    for r in rows:
        cid = r["company_id"]
        if cid not in companies:
            companies[cid] = research.facts(conn, cid)
        scores = {s["resume_id"]: {"total": s["total"], "dims": dims_of(json.loads(s["dims"]), found.get(cid))}
                  for s in conn.execute("""SELECT s.resume_id, s.total, s.dims FROM scores s JOIN resumes r ON r.id = s.resume_id
                                           WHERE s.job_id = ? AND r.user_id = ?""", (r["id"], user_id))}
        jobs.append(_job(r, scores, curated, research.on_page(conn, r, companies[cid]), custom_names))
    return jobs


def company_suggestions(conn: sqlite3.Connection, user_id: int, batch: int) -> list[dict]:
    """What is still to decide on in one batch of 推荐新公司 (taste.py)."""
    from .collectors import _MODULES
    from .discovery import VERIFY_ATS

    return [
        {"id": r["id"], "name": r["name"], "regions": json.loads(r["regions"]), "companyType": r["company_type"] or "",
         # what was found on its board: fitting openings, none now, or a board that can't be read here
         "state": "fits" if r["verified"] else "none" if r["ats"] in VERIFY_ATS else "unread",
         "why": r["why"] or "", "evidence": json.loads(r["evidence"]), "verified": bool(r["verified"]),
         "logo": f"/api/company-suggestions/{r['id']}/logo?v={re.sub(r'\D', '', r['logo_at'])}" if r["drawn"] else None,
         "careersUrl": r["careers_url"] or "", "supported": (r["ats"] or "") in _MODULES}
        for r in conn.execute("""SELECT id, name, regions, company_type, why, evidence, verified, careers_url, ats, logo_at,
                                        logo IS NOT NULL AS drawn
                                 FROM company_suggestions WHERE status = 'new' AND user_id = ? AND COALESCE(batch, 0) = ?
                                 ORDER BY verified DESC, id""", (user_id, batch))
    ]


def site_wishes(conn: sqlite3.Connection) -> list[dict]:
    """Job sites people asked Ask Me for, most asked first: {site, people, note, ago}."""
    rows = conn.execute(
        """SELECT site, COUNT(DISTINCT user_id) AS people, MAX(created_at) AS last_at,
                  (SELECT note FROM site_wishes w2 WHERE w2.site = w.site AND w2.note != '' ORDER BY w2.id DESC LIMIT 1) AS note
           FROM site_wishes w GROUP BY site ORDER BY people DESC, last_at DESC LIMIT 30""").fetchall()
    return [{"site": r["site"], "people": r["people"], "note": r["note"] or "", "ago": ago(r["last_at"])[0]} for r in rows]


def board_data(conn: sqlite3.Connection, user: dict | None = None, x_ready: bool = False) -> dict:
    user = user or {"id": db.OWNER_ID, "role": "admin"}
    uid = user["id"]
    memory.expire_hidden_jobs(conn)
    settings = _settings(conn, uid)
    resumes = [
        {"id": r["id"], "name": r["name"], "lang": r["lang"], "focus": "临时简历" if r["placeholder"] else "",
         "pages": 1, "evidenceCount": 0, "updatedAt": (r["updated_at"] or "")[:10], "summary": r["text"][:200]}
        for r in conn.execute("SELECT * FROM resumes WHERE user_id = ? ORDER BY id", (uid,))
    ]
    last = conn.execute("SELECT finished_at FROM runs WHERE kind = 'collect' AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    state: dict[str, list[str]] = {"bookmarked": [], "hidden": [], "liked": [], "pushed": []}
    kind_to_key = {"bookmark": "bookmarked", "hide": "hidden", "like": "liked", "pushed": "pushed"}
    for a in conn.execute("SELECT job_id, kind FROM user_actions WHERE user_id = ?", (uid,)):
        state[kind_to_key[a["kind"]]].append(f"job-{a['job_id']}")
    return {
        "DEMO_API": True,
        "DEMO_RESUMES": resumes,
        "DEMO_JOBS": board_jobs(conn, uid, daily_count=settings.get("dailyCount"), folded=True),
        "DEMO_SYNC": {
            "syncedAgo": ago(last["finished_at"])[0] if last else "尚未",
            "repaired": [],
            "trackedCompanies": conn.execute("SELECT COUNT(*) AS n FROM companies WHERE active = 1 AND ats != 'manual'").fetchone()["n"],
        },
        "DEMO_PREFS": {"settings": settings, "suggestions": []},
        "DEMO_STATE": state,
        "DEMO_PROFILE": {**{k: v for k, v in get_profile(conn, uid).items() if k != "interview"},
                         "onboarded": onboarded(conn, user) if "username" in user else True},
        "DEMO_NEW_COMPANIES": taste.overview(conn, uid),
        "DEMO_SOURCES": sources_overview(conn, settings, x_ready=x_ready, user_id=uid, admin=user.get("role") == "admin",
                                         keywords=get_profile(conn, uid)["keywords"]),
        "DEMO_SITE_WISHES": site_wishes(conn) if user.get("role") == "admin" else [],
        "DEMO_FOLLOWING": following.followed(conn, uid),
        "DEMO_HIDES": memory.overview(conn, uid),
        "DEMO_BLOGGERS": bloggers.followed(conn, uid),
        "DEMO_BLOGGER_SUGGESTIONS": bloggers.suggestions(conn, uid),
        "DEMO_BLOGGER_PICK": bloggers.overview(conn, uid, x_ready=x_ready, x_enabled=settings["sources"].get("X 直招") is True),
        "DEMO_PLACES": all_labels(),
        "DEMO_COUNTRIES": list(COUNTRIES),
        "DEMO_UNITS": salary_units(),
    }
