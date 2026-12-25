"""Command line for running the pipeline by hand: python -m app.cli <command>"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import db
from .config import BACKEND_DIR, load_settings
from .llm import GLMClient
from .net import web_client
from .pipeline import MAX_AGE_DAYS, add_manual, collect, prune_old_jobs, refresh_filters, score_pending, upsert_company
from .prefs import default_settings, effective_settings  # noqa: F401
from .userprefs import user_settings

SEED_DIR = BACKEND_DIR / "seed"


def cmd_init(conn, args, settings) -> None:
    companies = json.loads(Path(args.companies).read_text(encoding="utf-8"))
    for item in companies:
        upsert_company(conn, item)
    resumes = json.loads((SEED_DIR / "resumes.placeholder.json").read_text(encoding="utf-8"))
    for r in resumes:
        exists = conn.execute("SELECT 1 FROM resumes WHERE id = ?", (r["id"],)).fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO resumes (id, name, lang, text, placeholder, updated_at) VALUES (?, ?, ?, ?, 1, ?)",
                (r["id"], r["name"], r["lang"], r["text"], db.now_iso()),
            )
    conn.commit()
    if db.latest_preferences(conn) is None:
        db.save_preferences(conn, default_settings(), "初始偏好")
    print(f"companies: {len(companies)} · resumes: {len(resumes)} (placeholder) · preferences: v1")


def cmd_collect(conn, args, settings) -> None:
    with web_client(settings) as http:
        summary = collect(conn, http, only=args.company)
    for name, counts in summary.items():
        print(f"{name:<14} {counts}")
    print("filters:", refresh_filters(conn, user_settings(conn)))


def cmd_score(conn, args, settings) -> None:
    prefs = user_settings(conn)
    llm = GLMClient(settings, conn)
    summary = score_pending(conn, llm, prefs, settings.score_model, limit=args.limit, ignore_filters=args.ignore_filters,
                            workers=settings.score_workers)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def cmd_show(conn, args, settings) -> None:
    where = "j.status = 'open'" + ("" if args.all else " AND u.filter_reason IS NULL")
    rows = conn.execute(
        f"""SELECT j.id, c.short_name AS company, j.title, j.city, u.filter_reason, i.verdict, i.directions, i.fit_summary,
                   (SELECT MAX(total) FROM scores s WHERE s.job_id = j.id) AS best
            FROM jobs j JOIN companies c ON c.id = j.company_id
            LEFT JOIN insights i ON i.job_id = j.id AND i.user_id = 1
            LEFT JOIN user_jobs u ON u.job_id = j.id AND u.user_id = 1
            WHERE {where}
            ORDER BY best IS NULL, best DESC, j.first_seen_at DESC LIMIT ?""",
        (args.limit,),
    ).fetchall()
    for r in rows:
        score = f"{r['best']:>3}" if r["best"] is not None else "  -"
        dirs = ",".join(json.loads(r["directions"])) if r["directions"] else ""
        hidden = f"  [收起：{r['filter_reason']}]" if r["filter_reason"] else ""
        print(f"{score} {r['verdict'] or '未打分':<3} {r['company'] or '':<10} {r['city'] or '其他':<4} {r['title'][:60]}{hidden}")
        if r["fit_summary"]:
            print(f"      {dirs} · {r['fit_summary']}")
    total = conn.execute("SELECT COUNT(*) AS n FROM jobs WHERE status = 'open'").fetchone()["n"]
    visible = conn.execute("""SELECT COUNT(*) AS n FROM jobs j JOIN user_jobs u ON u.job_id = j.id AND u.user_id = 1
                              WHERE j.status = 'open' AND u.filter_reason IS NULL""").fetchone()["n"]
    print(f"\nopen jobs: {total} · visible after preferences: {visible}")


def cmd_cost(conn, args, settings) -> None:
    rows = conn.execute(
        """SELECT purpose, model, COUNT(*) AS calls, SUM(ok) AS ok, SUM(prompt_tokens) AS prompt, SUM(cached_tokens) AS cached,
                  SUM(completion_tokens) AS completion, SUM(reasoning_tokens) AS reasoning, ROUND(SUM(cost_cny), 4) AS cost,
                  ROUND(AVG(latency_ms)) AS avg_ms
           FROM llm_calls GROUP BY purpose, model ORDER BY purpose"""
    ).fetchall()
    for r in rows:
        print(dict(r))


def cmd_add(conn, args, settings) -> None:
    job_id = add_manual(conn, company=args.company, title=args.title, city=args.city, url=args.url,
                        description=Path(args.jd_file).read_text(encoding="utf-8") if args.jd_file else "")
    print(f"added job {job_id}")


def _feishu(settings, http, conn=None):
    from .feishu_sync import feishu_from_settings

    target = feishu_from_settings(settings, http, conn)
    if not target:
        raise SystemExit("飞书没配置：需要 FEISHU_BASE_TOKEN（或 FEISHU_TOKEN_FILE）、FEISHU_APP_TOKEN、FEISHU_TABLE_ID")
    return target


def cmd_sync_companies(conn, args, settings) -> None:
    from .feishu_sync import sync_companies

    with web_client(settings) as http:
        print(json.dumps(sync_companies(conn, *_feishu(settings, http, conn)), ensure_ascii=False, indent=2))


def cmd_add_companies(conn, args, settings) -> None:
    from .feishu_sync import add_companies

    names = [n.strip() for n in args.names.split(",") if n.strip()]
    with web_client(settings) as http:
        base, table = _feishu(settings, http, conn)
        print(f"added {add_companies(base, table, names, industry=args.industry, size=args.size)} row(s) to Feishu")


def _read_password(args) -> str:
    import getpass

    if args.password_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("密码：")
    if getpass.getpass("再输一次：") != first:
        raise SystemExit("两次输入不一样")
    return first


def cmd_add_user(conn, args, settings) -> None:
    from .auth import AuthError, create_user

    try:
        create_user(conn, args.username, _read_password(args), admin=args.admin)
    except AuthError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"已添加{'管理员' if args.admin else '账号'} {args.username}")


def cmd_reset_password(conn, args, settings) -> None:
    from .auth import AuthError, set_password

    row = conn.execute("SELECT id FROM users WHERE username = ? COLLATE NOCASE", (args.username,)).fetchone()
    if not row:
        raise SystemExit(f"没有账号 {args.username}")
    try:
        set_password(conn, row["id"], _read_password(args))
    except AuthError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"已重设 {args.username} 的密码，其他登录都已退出")


def cmd_make_admin(conn, args, settings) -> None:
    """Let an account in as an admin, e.g. one you created yourself on the login page (no password involved)."""
    cur = conn.execute("UPDATE users SET role = 'admin', status = 'active' WHERE username = ? COLLATE NOCASE", (args.username,))
    conn.commit()
    if not cur.rowcount:
        raise SystemExit(f"没有账号 {args.username}：先在登录页创建它")
    print(f"{args.username} 现在是管理员，可以登录了")


def cmd_prune(conn, args, settings) -> None:
    out = prune_old_jobs(conn, days=args.days, dry_run=args.dry_run)
    verb = "会删掉" if args.dry_run else "删掉了"
    print(f"超过 {args.days} 天的岗位{verb} {out['deleted']} 个，其中 {out['were_on_board']} 个在看板上")


def cmd_enrich_x(conn, args, settings) -> None:
    from .pipeline import scoring_users
    from .x_enrich import enrich_x_jobs

    with web_client(settings) as http:
        out = enrich_x_jobs(conn, http, limit=args.limit, force=args.force)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.score and out["updated_ids"]:
        llm = GLMClient(settings, conn)
        for uid in scoring_users(conn):
            scored = score_pending(conn, llm, user_settings(conn, uid), settings.score_model,
                                   job_ids=out["updated_ids"], workers=settings.score_workers, user_id=uid)
            print(f"user {uid} score:", json.dumps(scored, ensure_ascii=False))


def cmd_import_jobs(conn, args, settings) -> None:
    from .importer import import_items

    raw = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
    data = json.loads(raw)
    items = data.get("items", []) if isinstance(data, dict) else data
    summary = import_items(conn, GLMClient(settings, conn), items, settings=user_settings(conn),
                           model=settings.score_model, workers=settings.score_workers)
    score = summary["score"] or {}
    print(f"收到 {summary['received']} 个，新增 {summary['new']} 个，已有 {summary['existing']} 个，"
          f"失败 {len(summary['failed'])} 个；打分 {score.get('scored', 0)} 个")
    for f in summary["failed"]:
        print(f"  失败：{f['url']} · {f['error']}")
    shown = conn.execute(
        f"""SELECT j.title, c.name AS company, j.city, u.filter_reason, (SELECT MAX(total) FROM scores s WHERE s.job_id = j.id) AS best
            FROM jobs j JOIN companies c ON c.id = j.company_id LEFT JOIN user_jobs u ON u.job_id = j.id AND u.user_id = 1
            WHERE j.id IN ({",".join("?" * len(summary["job_ids"])) or "NULL"})
            ORDER BY best DESC""", summary["job_ids"]).fetchall()
    for r in shown:
        state = f"收起（{r['filter_reason']}）" if r["filter_reason"] else "上看板"
        print(f"  {r['best'] if r['best'] is not None else '-':>3}  {r['company']} · {r['title']} · {r['city'] or '城市未知'} · {state}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init", help="create tables and load seed data")
    p.add_argument("--companies", default=str(SEED_DIR / "companies.sample.json"))
    p = sub.add_parser("collect", help="fetch job boards")
    p.add_argument("--company")
    p = sub.add_parser("score", help="score new or changed jobs")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--ignore-filters", action="store_true", help="also score jobs that preferences fold away")
    p = sub.add_parser("show", help="list jobs by score")
    p.add_argument("--limit", type=int, default=15)
    p.add_argument("--all", action="store_true", help="include jobs folded away by preferences")
    sub.add_parser("cost", help="model usage and cost so far")
    p = sub.add_parser("add", help="add a job by hand")
    p.add_argument("--company", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--city")
    p.add_argument("--url")
    p.add_argument("--jd-file")
    p = sub.add_parser("make-admin", help="make an existing account an admin and let it in")
    p.add_argument("username")
    for name, help_text in (("add-user", "add an account that may open the board"),
                            ("reset-password", "set a new password for an account")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("username")
        p.add_argument("--password-stdin", action="store_true", help="read the password from standard input")
        if name == "add-user":
            p.add_argument("--admin", action="store_true", help="may change things and use the API keys")
    p = sub.add_parser("prune", help="delete jobs older than three weeks")
    p.add_argument("--days", type=int, default=MAX_AGE_DAYS)
    p.add_argument("--dry-run", action="store_true", help="only count")
    p = sub.add_parser("enrich-x", help="fetch external JD links for X jobs and optionally re-score them")
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--force", action="store_true", help="re-fetch even if already attempted or enriched")
    p.add_argument("--score", action="store_true", help="re-score enriched jobs for all active accounts")
    p = sub.add_parser("import-jobs", help="import jobs gathered by the browser agent (JSON list)")
    p.add_argument("--file", required=True, help="path to a JSON file, or - for stdin")
    sub.add_parser("sync-companies", help="read the target company list from Feishu")
    p = sub.add_parser("add-companies", help="add company rows to the Feishu table")
    p.add_argument("--names", required=True, help="comma separated")
    p.add_argument("--industry", default="互联网")
    p.add_argument("--size", default="1000人或以上")
    args = parser.parse_args(argv)

    settings = load_settings()
    conn = db.connect(settings.db_path)
    try:
        {"init": cmd_init, "collect": cmd_collect, "score": cmd_score, "show": cmd_show, "cost": cmd_cost,
         "add": cmd_add, "sync-companies": cmd_sync_companies, "import-jobs": cmd_import_jobs, "prune": cmd_prune,
         "enrich-x": cmd_enrich_x, "add-user": cmd_add_user, "reset-password": cmd_reset_password,
         "make-admin": cmd_make_admin, "add-companies": cmd_add_companies}[args.cmd](conn, args, settings)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
