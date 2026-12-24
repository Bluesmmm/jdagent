"""Your Feishu base is the source of truth for which companies to watch, and where pushed jobs go.

- Rows without 岗位名称 list target companies. How to collect each one comes from seed/mapping_*.json, else its careers
  site is looked for (following.py). 关注 on the board adds a row.
- 推送飞书 adds one row per job (公司名称, 岗位名称, 投递链接, 国家地区, 公司规模, 行业, 岗位要求) and never
  touches 当前状态, which you maintain yourself.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .config import BACKEND_DIR
from .db import now_iso
from .feishu import FeishuBase, cell_text
from .pipeline import upsert_company

SEED_DIR = BACKEND_DIR / "seed"
SIZE_OPTIONS = {"0-20人", "21-99人", "100-499人", "500-999人", "1000人或以上"}
REGION_OPTIONS = {"北京", "香港", "新加坡", "日本", "韩国", "马来西亚", "澳大利亚", "新西兰"}
INDUSTRY_BY_TYPE = {"金融量化": "金融", "芯片硬件": "制造业", "传统企业": "制造业"}  # everything else: 互联网
REQUIREMENTS_MAX = 1500


def load_mappings(seed_dir: Path = SEED_DIR) -> dict[str, dict]:
    """Company name -> how to collect it, merged from every seed/mapping_*.json (later files win)."""
    merged: dict[str, dict] = {}
    for path in sorted(seed_dir.glob("mapping_*.json")):
        for entry in json.loads(path.read_text(encoding="utf-8")):
            merged[entry["name"].strip().lower()] = entry
    return merged


def feishu_companies(base: FeishuBase, table_id: str) -> list[dict]:
    """Unique companies in the table, with whatever 行业 / 公司规模 you filled in."""
    seen: dict[str, dict] = {}
    for record in base.records(table_id):
        fields = record.get("fields") or {}
        name = cell_text(fields.get("公司名称")).strip()
        if not name:
            continue
        entry = seen.setdefault(name.lower(), {"name": name, "industry": "", "size": ""})
        entry["industry"] = entry["industry"] or cell_text(fields.get("行业"))
        entry["size"] = entry["size"] or cell_text(fields.get("公司规模"))
    return list(seen.values())


def sync_companies(conn: sqlite3.Connection, base: FeishuBase, table_id: str, mappings: dict[str, dict] | None = None) -> dict:
    from .following import drop_copies, move_to_feishu

    move_to_feishu(conn, base, table_id)  # what was followed on the board while Feishu couldn't be reached
    mappings = load_mappings() if mappings is None else mappings
    listed = feishu_companies(base, table_id)
    names = set()
    unmapped = []
    for company in listed:
        m = mappings.get(company["name"].lower())
        names.add(company["name"])
        if not m or m.get("ats") in (None, "unsupported"):
            existing = conn.execute("SELECT ats FROM companies WHERE name = ?", (company["name"],)).fetchone()
            if existing and existing["ats"] not in (None, "unmapped", "generic"):
                continue  # set up another way (e.g. accepted from 推荐新公司); keep it
            unmapped.append(company["name"])
            upsert_company(conn, {"name": company["name"], "careers_url": (m or {}).get("careers_url"),
                                  "ats": "unmapped", "origin": "list",
                                  "company_size": company["size"] if company["size"] in SIZE_OPTIONS else None})
            continue
        upsert_company(conn, {
            "name": company["name"],
            "short_name": m.get("short_name") or company["name"],
            "careers_url": m.get("careers_url"),
            "ats": m["ats"],
            "ats_slug": m.get("slug"),
            "company_type": m.get("company_type"),
            "company_size": company["size"] if company["size"] in SIZE_OPTIONS else m.get("company_size"),
            "origin": "list",
        })
    # Companies you removed from the table stop being collected, and their jobs leave your board.
    active = 0
    for row in conn.execute("SELECT id, name FROM companies WHERE origin = 'list'").fetchall():
        keep = row["name"] in names
        conn.execute("UPDATE companies SET active = ? WHERE id = ?", (int(keep), row["id"]))
        active += keep
    conn.commit()
    drop_copies(conn)
    return {"listed": len(listed), "active": active, "unmapped": unmapped}


def add_companies(base: FeishuBase, table_id: str, names: list[str], industry: str = "互联网", size: str = "1000人或以上") -> int:
    existing = {c["name"].lower() for c in feishu_companies(base, table_id)}
    rows = []
    for n in names:
        if n.lower() in existing:
            continue
        row = {"公司名称": n}
        if industry in ("互联网", "金融", "制造业"):
            row["行业"] = industry
        if size in SIZE_OPTIONS:
            row["公司规模"] = size
        rows.append(row)
    if rows:
        base.create_records(table_id, rows)
    return len(rows)


def job_row(job: sqlite3.Row) -> dict:
    """One Feishu row for a job. Only fills select columns with values the table already offers."""
    row = {"公司名称": job["company_name"], "岗位名称": job["title"], "投递链接": job["apply_url"] or ""}
    keys = job.keys()
    region = next((r for r in (job["city"], job["country"] if "country" in keys else None) if r in REGION_OPTIONS), None)
    if region:  # 东京 is filed under the table's 日本
        row["国家地区"] = region
    if job["company_size"] in SIZE_OPTIONS:
        row["公司规模"] = job["company_size"]
    row["行业"] = INDUSTRY_BY_TYPE.get(job["company_type"] or "", "互联网")
    summary = (job["fit_summary"] or "").strip()
    jd = (job["description"] or "").strip()
    text = (f"【匹配判断】{summary}\n\n" if summary else "") + jd
    row["岗位要求"] = text[:REQUIREMENTS_MAX] + ("……" if len(text) > REQUIREMENTS_MAX else "")
    return row


def push_jobs(conn: sqlite3.Connection, base: FeishuBase, table_id: str, job_ids: list[int], user_id: int = 1) -> dict:
    """Write jobs that aren't in the table yet; mark them pushed (for the account pushing). Never edits existing rows."""
    if not job_ids:
        return {"created": 0, "skipped": 0}
    rows = conn.execute(
        f"""SELECT j.*, c.name AS company_name, c.company_type, c.company_size, i.fit_summary
            FROM jobs j JOIN companies c ON c.id = j.company_id LEFT JOIN insights i ON i.job_id = j.id AND i.user_id = ?
            WHERE j.id IN ({','.join('?' * len(job_ids))})""",
        [user_id, *job_ids],
    ).fetchall()
    pushed = {r["job_id"] for r in conn.execute("SELECT job_id FROM user_actions WHERE user_id = ? AND kind = 'pushed'", (user_id,))}
    in_table = set()
    for record in base.records(table_id):
        fields = record.get("fields") or {}
        link = cell_text(fields.get("投递链接")).strip()
        if link:
            in_table.add(link)
    fresh = [r for r in rows if r["id"] not in pushed and (r["apply_url"] or "") not in in_table]
    if fresh:
        base.create_records(table_id, [job_row(r) for r in fresh])
    now = now_iso()
    conn.executemany("INSERT OR IGNORE INTO user_actions (user_id, job_id, kind, created_at) VALUES (?, ?, 'pushed', ?)",
                     [(user_id, r["id"], now) for r in rows])
    conn.commit()
    return {"created": len(fresh), "skipped": len(rows) - len(fresh)}


def feishu_from_settings(settings, http, conn: sqlite3.Connection | None = None) -> tuple[FeishuBase, str] | None:
    """The configured base and table, preferring platform_config overrides when `conn` is given."""
    from .source_config import effective_feishu

    target = effective_feishu(conn, settings)
    if not target:
        return None
    app, token, table = target
    return FeishuBase(http, app, token), table
