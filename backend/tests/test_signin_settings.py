"""deploy/signin_settings.py: the 邮箱 and GitHub sign-in settings deploy.sh sends to the server. Fake values only."""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("signin_settings", ROOT / "deploy" / "signin_settings.py")
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)

SMTP_NO_FINAL_BREAK = ("SMTP_HOST=smtpdm-ap-southeast-1.aliyun.com\nSMTP_PORT=465\nSMTP_USER=noreply@mail.example.com\n"
                       "SMTP_PASSWORD=FakePass123\nMAIL_FROM=您的专属求职助手 <noreply@mail.example.com>")
GITHUB = "GITHUB_CLIENT_ID=FakeClientId42\nGITHUB_CLIENT_SECRET=fakesecret0123456789\n"


def files(tmp_path, smtp=None, github=None):
    paths = []
    for name, text in (("apikey-smtp.md", smtp), ("apikey-github.md", github)):
        if text is not None:
            (tmp_path / name).write_text(text, encoding="utf-8")
        paths.append(str(tmp_path / name))
    return paths


def test_a_file_without_a_final_line_break_is_not_run_into_the_next(tmp_path):
    settings, problems = ss.collect(files(tmp_path, SMTP_NO_FINAL_BREAK, GITHUB))
    assert settings["MAIL_FROM"] == "您的专属求职助手 <noreply@mail.example.com>"
    assert settings["GITHUB_CLIENT_ID"] == "FakeClientId42" and settings["GITHUB_CLIENT_SECRET"] == "fakesecret0123456789"
    assert problems == []


def test_the_ways_people_write_a_setting():
    text = ("这是 GitHub 的设置\r\n```\r\n"
            "GITHUB_CLIENT_ID = FakeClientId42\r\n"
            "export GITHUB_CLIENT_SECRET='fakesecret0123456789'\r\n"
            "```\r\n"
            "`SMTP_HOST=smtp.example.com`\n"
            "SMTP_PORT：465\n"
            'SMTP_USER: "noreply@mail.example.com"\n'
            "OTHER_KEY=ignored\n")
    settings, problems = ss.parse(text)
    assert settings == {"GITHUB_CLIENT_ID": "FakeClientId42", "GITHUB_CLIENT_SECRET": "fakesecret0123456789",
                        "SMTP_HOST": "smtp.example.com", "SMTP_PORT": "465", "SMTP_USER": "noreply@mail.example.com"}
    assert problems == []
    with_bom, _ = ss.parse("﻿GITHUB_CLIENT_ID=FakeClientId42")
    assert with_bom == {"GITHUB_CLIENT_ID": "FakeClientId42"}


def test_what_looks_wrong_is_said_without_values(tmp_path):
    glued = "MAIL_FROM=名字 <noreply@mail.example.com>GITHUB_CLIENT_ID=FakeClientId42\n"
    settings, problems = ss.collect(files(tmp_path, glued + "SMTP_PASSWORD=Fake$Pass1\nSMTP_PORT=abc\n",
                                          "GITHUB_CLIENT_SECRET=\nGITHUB_CLIENT_SECRET=fakesecret0123456789\n"))
    assert "MAIL_FROM" not in settings and "SMTP_PASSWORD" not in settings and "SMTP_PORT" not in settings
    said = "\n".join(problems)
    assert "MAIL_FROM 那一行里还有别的设置" in said and "SMTP_PASSWORD 里有 $" in said and "SMTP_PORT 应该是数字" in said
    assert "GITHUB_CLIENT_SECRET 是空的" in said and "GitHub登录还缺 GITHUB_CLIENT_ID" in said
    assert "FakeClientId42" not in said and "Fake$Pass1" not in said


def test_the_output_has_values_on_stdout_and_only_key_names_on_stderr(tmp_path):
    paths = files(tmp_path, SMTP_NO_FINAL_BREAK, GITHUB)
    run = subprocess.run([sys.executable, "-I", str(ROOT / "deploy" / "signin_settings.py"), *paths],
                         capture_output=True, text=True, check=True)
    lines = run.stdout.splitlines()
    assert [l.split("=", 1)[0] for l in lines] == list(ss.KEYS)
    assert "GITHUB_CLIENT_ID=FakeClientId42" in lines
    assert run.stderr.startswith("sign-in settings found: SMTP_HOST SMTP_PORT SMTP_USER SMTP_PASSWORD MAIL_FROM GITHUB_CLIENT_ID")
    for secret in ("FakePass123", "fakesecret0123456789", "FakeClientId42", "noreply@"):
        assert secret not in run.stderr
    none = subprocess.run([sys.executable, "-I", str(ROOT / "deploy" / "signin_settings.py"),
                           str(tmp_path / "missing-a.md"), str(tmp_path / "missing-b.md")],
                          capture_output=True, text=True, check=True)
    assert none.stdout == "" and none.stderr == ""


def test_the_server_side_merge_ends_with_every_setting_once(tmp_path):
    """deploy.sh's merge into /root/app.env, run here on a fake env file: old values replaced, others kept."""
    deploy = (ROOT / "deploy" / "deploy.sh").read_text(encoding="utf-8")
    start = deploy.index("print -r -- \"$settings\" | ssh aliyun-sg '") + len("print -r -- \"$settings\" | ssh aliyun-sg '")
    remote = deploy[start:deploy.index("'\nfi\n", start)].replace("/root/app.env", str(tmp_path / "app.env")) \
        .replace("/root/.app-env-changed", str(tmp_path / "changed"))
    env = tmp_path / "app.env"
    env.write_text("GLM_API_KEY=keep\nMAIL_FROM=名字 <noreply@mail.example.com>GITHUB_CLIENT_ID=FakeClientId42\n"
                   "GITHUB_CLIENT_SECRET=old\n", encoding="utf-8")
    out = subprocess.run([sys.executable, "-I", str(ROOT / "deploy" / "signin_settings.py"),
                          *files(tmp_path, SMTP_NO_FINAL_BREAK, GITHUB)], capture_output=True, text=True, check=True).stdout
    merged = subprocess.run(["bash", "-c", remote], input=out, capture_output=True, text=True)
    assert merged.returncode == 0, merged.stderr
    lines = env.read_text(encoding="utf-8").splitlines()
    keys = [l.split("=", 1)[0] for l in lines]
    assert sorted(keys) == sorted(["GLM_API_KEY", *ss.KEYS]) and len(keys) == len(set(keys))
    assert "MAIL_FROM=您的专属求职助手 <noreply@mail.example.com>" in lines and "GITHUB_CLIENT_ID=FakeClientId42" in lines
    assert (tmp_path / "changed").exists() and "sign-in settings updated" in merged.stdout
