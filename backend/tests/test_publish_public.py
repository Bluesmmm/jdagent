"""tools/publish_public.py: what may leave this machine for the public repository. Made-up values only."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("publish_public", Path(__file__).resolve().parents[2] / "tools" / "publish_public.py")
pub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pub)

REAL = {"198.51.100.7": "192.0.2.10", "real-site.test": "example.com", "真名": "示例"}


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    for name, text in {".gitignore": "apikey*\n*.env\n*.local.json\n", "apikey.md": "secret", "app.env": "KEY=1",
                       "code.py": "HOST = '198.51.100.7'  # Real-Site.test\n", "docs/design.md": "notes", "TODO.md": "todo",
                       "docsify.py": "x = 1\n", "conf/site.yml": "url: https://real-site.test  # 真名\n",
                       "tools/public_replacements.local.json": json.dumps({"replace": REAL})}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(pub, "ROOT", root)
    monkeypatch.setattr(pub, "REPLACEMENTS", root / "tools" / "public_replacements.local.json")
    return root


def test_only_trackable_files_are_copied_and_the_notes_stay_here(project):
    assert pub.tracked_files() == [".gitignore", "code.py", "conf/site.yml", "docsify.py"]


def test_real_values_are_replaced_and_one_that_is_missed_stops_the_copy(project, tmp_path):
    out = tmp_path / "public"
    pairs = pub.load_replacements()
    pub.export(out, pub.tracked_files(), pairs)
    assert (out / "conf/site.yml").read_text(encoding="utf-8") == "url: https://example.com  # 示例\n"
    assert "192.0.2.10" in (out / "code.py").read_text(encoding="utf-8")
    # "Real-Site.test" is written differently, so it wasn't replaced: the check still finds it, without repeating it.
    [problem] = pub.check(out, pairs)
    assert problem.startswith("code.py: a real deployment value") and "real-site" not in problem.lower()


def test_secrets_key_files_and_excluded_files_are_refused(project, tmp_path):
    out = tmp_path / "public"
    (out / "docs").mkdir(parents=True)
    (out / "docs/design.md").write_text("notes")
    (out / "token.py").write_text("T = '" + "gh" + "p_" + "a1B2" * 7 + "'")  # put together here: not a token itself
    (out / "server.pem").write_text("-----BEGIN " + "PRIVATE KEY-----")
    said = "\n".join(pub.check(out, REAL))
    assert "docs/design.md: one of the files kept out" in said
    assert "token.py: looks like a GitHub token" in said and "a1B2" not in said
    assert "server.pem: looks like a private key" in said and "server.pem: a key, secret or database file" in said


def test_a_new_copy_drops_files_that_are_gone_but_keeps_its_git_history(project, tmp_path):
    out = tmp_path / "public"
    (out / ".git").mkdir(parents=True)
    (out / ".git/HEAD").write_text("ref")
    (out / "old.py").write_text("gone here")
    pub.export(out, pub.tracked_files(), pub.load_replacements())
    assert not (out / "old.py").exists() and (out / ".git/HEAD").read_text() == "ref"


@pytest.mark.parametrize("message, ok", [
    ("feat(web): 数据源页可以直接删除关注的公司", True), ("fix: 修好了", True), ("feat(api)!: 换掉旧接口\n\n旧的不再支持。", True),
    ("同步代码", False), ("feat:没有空格", False), ("feature(web): 不是标准的类型", False), ("Feat(web): 大写", False),
    ("fix(web): 正文\n紧跟着标题", False), ("fix(web): " + "长" * 73, False), ("", False)])
def test_commit_messages_are_standard_ones(message, ok):
    assert (pub.not_standard(message) is None) == ok


def test_one_change_is_one_commit(project, tmp_path):
    out = tmp_path / "public"
    (project / "code.py").write_text("HOST = '198.51.100.7'\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main", str(out)], check=True)
    for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
        subprocess.run(["git", "-C", str(out), "config", key, value], check=True)
    log = lambda: subprocess.run(["git", "-C", str(out), "log", "--format=%s", "--name-only", "--reverse"],  # noqa: E731
                                 capture_output=True, text=True, check=True).stdout.split("\n\n")
    with pytest.raises(SystemExit, match="not a standard commit message"):
        pub.main(["--out", str(out), "--message", "更新"])
    assert pub.main(["--out", str(out), "--message", "feat(conf): 加上配置", "--only", "conf/site.yml"]) == 0
    assert pub.main(["--out", str(out), "--message", "feat: 其余的"]) == 0
    assert " ".join(log()).split() == ["feat(conf):", "加上配置", "conf/site.yml", "feat:", "其余的", ".gitignore", "code.py", "docsify.py"]
