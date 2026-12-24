"""When things run: company sites every 3 hours; X and the login sites at 09:30 and 15:30 Singapore time."""
import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import db
from app.agent import LOOKS, SCHEDULE, SGT, look_start, sources_overview
from tests.test_agent import agent_env, settings_with  # noqa: F401 - agent_env is a fixture

CRON = Path(__file__).resolve().parents[2] / "deploy" / "jobboard.cron"


def sgt(day: int, hh: int, mm: int) -> datetime:
    return datetime(2026, 12, day, hh, mm, tzinfo=SGT).astimezone(timezone.utc)


def test_each_look_starts_at_0930_or_1530_singapore_time():
    assert look_start(sgt(18, 9, 29)) == (datetime(2026, 12, 17, 15, 30, tzinfo=SGT), 1)
    assert look_start(sgt(18, 9, 30)) == (datetime(2026, 12, 18, 9, 30, tzinfo=SGT), 0)
    assert look_start(sgt(18, 15, 29)) == (datetime(2026, 12, 18, 9, 30, tzinfo=SGT), 0)
    assert look_start(sgt(18, 23, 59)) == (datetime(2026, 12, 18, 15, 30, tzinfo=SGT), 1)


def test_the_cron_file_runs_what_the_pages_say():
    lines = [l for l in CRON.read_text().splitlines() if l and not l.startswith("#") and "=" not in l.split()[0]]
    by_command = {re.search(r"python -m ([\w.]+(?: \w+)?)", l).group(1): l.split()[:5] for l in lines if "python -m" in l}
    assert by_command["app.daily web"] == ["0", "*/3", "*", "*", "*"]
    times = ",".join(str(h) for h, _ in LOOKS)
    minute = {str(m) for _, m in LOOKS}
    assert by_command["app.daily x"] == [*minute, times, "*", "*", "*"]
    assert by_command["app.agent_run"] == [*minute, times, "*", "*", "*"]
    assert "app.daily discover" in by_command
    assert all("flock -n" in l for l in lines if "python -m" in l)  # a slow run is never started twice
    assert SCHEDULE == {"web": "每 3 小时", "x": "每日 9:30、15:30", "login": "每日 9:30、15:30"}


def test_the_sources_page_says_when_each_source_is_read(tmp_path):
    conn = db.connect(tmp_path / "s.db")
    rows = {r["key"]: r for r in sources_overview(conn, settings_with(), x_ready=True)}
    assert rows["web"]["schedule"] == "每 3 小时" and rows["x"]["schedule"] == "每日 9:30、15:30"
    assert rows["boss"]["schedule"] == "每日 9:30、15:30"


def test_the_login_sites_are_looked_at_once_per_look(agent_env, monkeypatch):
    conn, settings, agent_run = agent_env
    ran = []
    monkeypatch.setattr(agent_run, "run_site", lambda c, s, key, uid, **k: ran.append((key, uid)) or {"status": "ok"})

    def looked(at: datetime) -> None:
        conn.execute("DELETE FROM runs")
        conn.execute("INSERT INTO runs (kind, started_at, finished_at, ok, summary) VALUES ('agent:boss@1', ?, ?, 1, ?)",
                     (at.isoformat(), (at + timedelta(minutes=10)).isoformat(), json.dumps({"status": "ok"})))
        conn.commit()

    looked(sgt(18, 9, 30))
    assert agent_run.run_due(conn, settings, now=sgt(18, 15, 30))["boss@1"] == {"status": "ok"}  # the afternoon look
    assert agent_run.run_due(conn, settings, now=sgt(18, 11, 0))["boss@1"] == {"skipped": "本轮已检索"}
    looked(sgt(18, 14, 45))  # by hand, just before 15:30: it counts as the afternoon look
    assert agent_run.run_due(conn, settings, now=sgt(18, 15, 30))["boss@1"] == {"skipped": "本轮已检索"}
    looked(sgt(18, 13, 0))  # by hand, well before
    assert agent_run.run_due(conn, settings, now=sgt(18, 15, 30))["boss@1"] == {"status": "ok"}
    assert ran == [("boss", 1), ("boss", 1)]


def test_each_job_of_the_schedule_does_its_own_part(tmp_path, monkeypatch):
    from app import daily

    monkeypatch.setenv("APP_DB", str(tmp_path / "d.db"))
    monkeypatch.setenv("GLM_API_KEY", "test-key")
    conn = db.connect(tmp_path / "d.db")
    db.save_preferences(conn, settings_with(**{"X 直招": True}), "test")
    from app.auth import create_user
    from app.userprefs import save_resume

    create_user(conn, "owner", "owner-password", admin=True)
    save_resume(conn, 1, "后训练")  # the first account: its suggestions are looked for every day
    conn.close()
    called = []
    monkeypatch.setattr(daily, "feishu_from_settings", lambda settings, http, conn=None: called.append("feishu") and None)
    monkeypatch.setattr(daily, "collect", lambda conn, http: called.append("collect") or {})
    monkeypatch.setattr(daily, "prune_old_jobs", lambda conn, **kw: called.append("prune") or {})
    monkeypatch.setattr(daily, "score_everyone", lambda conn, settings, llm: called.append("score") or {})
    monkeypatch.setattr(daily, "run_x", lambda conn, settings, prefs, http, llm: called.append("x") or {"new": 1})
    monkeypatch.setattr(daily, "Discovery", lambda *a, **k: type("D", (), {"run": lambda self, p, **k: called.append("discover") or {}})())
    daily.run("web")
    assert called == ["feishu", "collect", "prune", "score"]
    called.clear()
    daily.run("x")
    assert called == ["x", "score"]  # X found something new: score it now, not in three hours
    called.clear()
    daily.run("discover")
    assert called == ["discover"]


def test_a_deploy_starts_the_careers_site_run_it_interrupts_again():
    """The run works inside the web container, which a deploy replaces: on 2026-12-22 two deploys cost two rounds."""
    deploy = (CRON.parent / "deploy.sh").read_text(encoding="utf-8")
    steps = ["docker compose build -q", "flock -n /run/jobboard-web.lock true || rerun=1",
             "docker compose up -d --remove-orphans", "for i in $(seq 1 60)", 'setsid sh -c "$run"']
    assert sorted(steps, key=deploy.index) == steps  # looked for once the new image is ready, started once it answers
    program = re.search(r'run=\$\(sed -n "(.+)" /etc/cron\.d/jobboard\)', deploy).group(1)
    run = subprocess.run(["sed", "-n", program, str(CRON)], check=True, capture_output=True, text=True).stdout.strip()
    line = next(l for l in CRON.read_text(encoding="utf-8").splitlines() if "app.daily web" in l)
    assert run == line.split(" root ", 1)[1].replace("flock -n", "flock -w 60", 1)  # waits for the old one to let go
