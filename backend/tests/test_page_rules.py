"""The page filters the jobs it gets once more in the browser (app.js prefVisibleWith, so 设置 can show at once what a
change would do). It must never hide a job the server kept: on 2026-12-22 every job of an account with WLB 只看好的
was hidden there, because "not looked up yet" was sent as a middling WLB. This runs the page's own functions in node."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app import db
from app.auth import create_user
from app.board import board_jobs
from app.pipeline import score_pending, store_postings, upsert_company
from app.places import PLACES
from app.prefs import default_settings, salary_units
from app.userprefs import save_resume, user_settings
from tests.test_pipeline import posting
from tests.test_scoring import model_output

APP_JS = (Path(__file__).resolve().parents[2] / "prototype_web_demo" / "app.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="needs node to run the page's functions")


def js_function(name):
    start = APP_JS.index(f"function {name}(")
    depth = 0
    for i in range(APP_JS.index("{", start), len(APP_JS)):
        depth += {"{": 1, "}": -1}.get(APP_JS[i], 0)
        if depth == 0:
            return APP_JS[start:i + 1]
    raise AssertionError(name)


def shown_on_page(jobs, settings):
    """The titles the page would show, from its own code."""
    names = [n for n in ("countryOf", "regionMatch", "needsVisa", "visaNo", "salaryCny", "unitOf", "floorCny", "wlbScoreOf", "prefVisibleWith")
             if f"function {n}(" in APP_JS]
    source_key = re.search(r"const SOURCE_KEY = \{.*?\};", APP_JS, re.S).group(0)
    wlb_scores = re.search(r"const WLB_SCORES = \{.*?\};", APP_JS, re.S).group(0)
    data = {"places": [{"label": p.label, "country": p.country, "en": p.en} for p in PLACES.values()],
            "units": salary_units(), "jobs": jobs, "settings": settings}
    script = ("const API = true; const D = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
              "const PLACES = D.places, UNITS = D.units;\n" + source_key + "\n" + wlb_scores + "\n" + "\n".join(map(js_function, names)) +
              "\nconsole.log(JSON.stringify(D.jobs.filter(j => prefVisibleWith(j, D.settings)).map(j => j.title)));")
    out = subprocess.run([NODE, "-e", script], input=json.dumps(data), capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[-600:]
    return set(json.loads(out.stdout))


class Model:
    """Scores every job high; what it says about visas is in the title."""

    def chat_json(self, *, purpose, model, messages, **kw):
        visa = re.search(r"visa-(\w+)", messages[1]["content"]).group(1)
        rid = re.search(r"### 简历 (\S+?)（", messages[0]["content"]).group(1)
        high = {"direction": 95, "skills": 92, "seniority": 90, "reputation": 85, "freedom": 85, "constraints": 95}
        return model_output(scores={rid: high}, bestResume=rid, visa=visa, directions=[], companyType="")


@pytest.mark.parametrize("change", [{}, {"wlbMin": "good"}, {"wlbMin": "mid"}, {"needVisa": True},
                                    {"wlbMin": "good", "needVisa": True, "smallTeams": "hide", "salaryFloor": 58}])
def test_the_page_shows_every_job_the_server_kept(tmp_path, change):
    conn = db.connect(tmp_path / "p.db")
    uid = create_user(conn, "owner", "owner-password", admin=True)
    save_resume(conn, uid, "Post-training research engineer")
    db.save_preferences(conn, {**default_settings(), **change}, "test", uid)
    company = {"id": upsert_company(conn, {"name": "Sea AI Lab", "ats": "greenhouse", "ats_slug": "sail"}), "name": "Sea AI Lab"}
    store_postings(conn, company, [
        posting("1", title="A visa-yes", loc="Singapore"), posting("2", title="B visa-no", loc="Singapore"),
        posting("3", title="C visa-unknown", loc="Tokyo, Japan"), posting("4", title="D visa-unknown", loc="Beijing"),
        posting("5", title="E visa-yes", loc="Paris"), posting("6", title="F visa-yes", loc="")])
    settings = user_settings(conn, uid)
    score_pending(conn, Model(), settings, "m", user_id=uid)
    kept = board_jobs(conn, uid)
    titles = {j["title"] for j in kept}
    # The server: Paris isn't wanted; "no visa" goes only for someone who needs one. Not knowing never hides a job, nor
    # does a posting that doesn't say where it is.
    assert next(j["city"] for j in kept if j["title"] == "F visa-yes") == "地点未注明"
    assert titles == {"A visa-yes", "C visa-unknown", "D visa-unknown", "F visa-yes"} | (set() if change.get("needVisa") else {"B visa-no"})
    assert shown_on_page(kept, settings) == titles


def test_what_is_too_busy_for_its_person_is_folded_on_the_page_which_says_how_many(tmp_path):
    """The server leaves these jobs in what the page gets, so the page can count them (另有 N 个岗位与您的偏好不符)."""
    from app.pipeline import refresh_filters
    from app.research import _keep

    conn = db.connect(tmp_path / "f.db")
    uid = create_user(conn, "owner", "owner-password", admin=True)
    save_resume(conn, uid, "Post-training research engineer")
    for n, (name, score) in enumerate({"Calm": 78, "Fair": 66, "Busy": 52, "Unknown": None}.items()):
        company = {"id": upsert_company(conn, {"name": name, "ats": "greenhouse", "ats_slug": name.lower()}), "name": name}
        store_postings(conn, company, [posting(str(n), title=f"{name} visa-yes", loc="Singapore")])
        if score:
            _keep(conn, "company_facts", company["id"], freedom={"score": score, "summary": "", "points": []}, reviews_at="2026-12-23T00:00:00+00:00")
    everyone = {"Calm visa-yes", "Fair visa-yes", "Busy visa-yes", "Unknown visa-yes"}
    db.save_preferences(conn, {**default_settings(), "wlbMin": "any"}, "test", uid)
    score_pending(conn, Model(), user_settings(conn, uid), "m", user_id=uid)
    for wanted, shown in (("any", everyone), ("mid", everyone - {"Busy visa-yes"}), ("good", {"Calm visa-yes", "Unknown visa-yes"}),
                          (0, everyone), (60, everyone - {"Busy visa-yes"}), (70, {"Calm visa-yes", "Unknown visa-yes"}),
                          (80, {"Unknown visa-yes"})):
        db.save_preferences(conn, {**default_settings(), "wlbMin": wanted}, "test", uid)
        settings = user_settings(conn, uid)
        refresh_filters(conn, settings, uid)
        sent = board_jobs(conn, uid, folded=True)
        assert {j["title"] for j in sent} == everyone and shown_on_page(sent, settings) == shown
        assert {j["title"] for j in board_jobs(conn, uid)} == shown  # Ask Me and the rest only know what is on the board


def test_what_the_server_could_not_delete_comes_back_on_the_page_and_says_so():
    """Until 2026-12-22 a followed company the server refused to delete just reappeared, without a word."""
    script = ("const state = {following: [{name: 'A / B'}, {name: 'C'}]}, seen = [];\n"
              "const render = () => seen.push(state.following.map(f => f.name)), toast = m => seen.push(m);\n"
              "const api = (method, path) => { seen.push(`${method} ${path}`); return Promise.reject(new Error('没删掉')); };\n"
              + js_function("deleteFrom") +
              "\ndeleteFrom('following', f => f.name === 'A / B', `/api/following/${encodeURIComponent('A / B')}`, () => {});\n"
              "setTimeout(() => console.log(JSON.stringify(seen)), 20);")
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[-600:]
    assert json.loads(out.stdout) == [["C"], "DELETE /api/following/A%20%2F%20B", ["A / B", "C"], "没删掉"]


def test_the_report_counts_what_is_new_today_by_the_readers_clock():
    """The board's times are UTC: at 7 in the morning in Beijing, a job first seen at 23:30 UTC the day before is today's."""
    jobs = [{"foundAt": "2026-12-22T23:30:00+00:00", "city": "北京"}, {"foundAt": "2026-12-22T15:30:00+00:00", "city": "新加坡"},
            {"foundAt": "2026-12-23T00:10:00+00:00", "city": "北京"}, {"postedHours": 1, "city": "东京"}, {"postedHours": 30, "city": "首尔", "nowhere": False},
            {"foundAt": "2026-12-01T00:00:00+00:00", "city": "地点未注明", "nowhere": True}]
    script = ("const J = JSON.parse(require('fs').readFileSync(0, 'utf8')); const NOW = new Date('2026-12-23T09:00:00+08:00');\n"
              + js_function("isNewToday") + "\n" + js_function("placesOf") +
              "\nconsole.log(JSON.stringify([J.map(isNewToday), placesOf(J), placesOf(J.slice(0, 3)), placesOf([])]));")
    out = subprocess.run([NODE, "-e", script], input=json.dumps(jobs), capture_output=True, text=True, env={"TZ": "Asia/Shanghai", "PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr[-600:]
    assert json.loads(out.stdout) == [[True, False, True, True, False, False], "北京、新加坡、东京等 4 地", "北京、新加坡", ""]
