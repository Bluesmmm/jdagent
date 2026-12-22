"""Sign-in settings for deploy.sh: 邮箱 (apikey-smtp.md) and GitHub (apikey-github.md) from the repo root.

Each file is read on its own, so a file whose last line has no line break is never run into the next one. A line may be
written KEY=VALUE, KEY = VALUE, KEY: VALUE, with `export`, quotes or backticks around it. Only these keys are taken:
SMTP_HOST SMTP_PORT SMTP_USER SMTP_PASSWORD MAIL_FROM GITHUB_CLIENT_ID GITHUB_CLIENT_SECRET.

stdout: the settings as KEY=VALUE lines (deploy.sh sends them to the server over ssh; they are never shown).
stderr: which keys were found and what looks wrong — key names only, never a value.

Usage: python3 -I deploy/signin_settings.py apikey-smtp.md apikey-github.md
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

MAIL_KEYS = ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM")
GITHUB_KEYS = ("GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET")
KEYS = MAIL_KEYS + GITHUB_KEYS
_LINE = re.compile(r"^(?:export\s+)?(" + "|".join(KEYS) + r")\s*[=:：]\s*(.*)$")
_GLUED = re.compile(r"(?:" + "|".join(KEYS) + r")\s*[=:：]")


def _unwrap(value: str) -> str:
    value = value.strip().strip("`").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1].strip()
    return value


def parse(text: str) -> tuple[dict[str, str], list[str]]:
    """The settings in one file's text, and what looks wrong (no values in it)."""
    found: dict[str, str] = {}
    problems: list[str] = []
    text = re.sub("[\ufeff\u200b\u200c\u200d\u2060]", "", text)  # a BOM, or zero-width marks copied from a web page
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip().strip("`").strip()
        m = _LINE.match(line)
        if not m:
            continue
        key, value = m.group(1), _unwrap(m.group(2))
        if not value:
            problems.append(f"{key} 是空的")
            continue
        if _GLUED.search(value):
            problems.append(f"{key} 那一行里还有别的设置，每项要单独一行")
            continue
        if "$" in value:  # docker compose would read "$…" as a variable and change the value
            problems.append(f"{key} 里有 $ 符号，服务器会读错，请换一个不含 $ 的")
            continue
        if key == "SMTP_PORT" and not value.isdigit():
            problems.append("SMTP_PORT 应该是数字，比如 465")
            continue
        if key in ("SMTP_USER", "MAIL_FROM") and "@" not in value:
            problems.append(f"{key} 里应该有一个邮箱地址")
            continue
        if key in found:
            problems.append(f"{key} 写了不止一次，用的是最后一次")
        found[key] = value
    return found, problems


def collect(paths: list[str]) -> tuple[dict[str, str], list[str]]:
    settings: dict[str, str] = {}
    problems: list[str] = []
    for path in paths:
        p = Path(path)
        if not p.is_file():
            continue
        found, wrong = parse(p.read_text(encoding="utf-8-sig", errors="replace"))
        settings.update(found)
        problems += [f"{p.name}：{w}" for w in wrong]
    for name, keys in (("邮箱", MAIL_KEYS[:4]), ("GitHub", GITHUB_KEYS)):
        have = [k for k in keys if k in settings]
        if have and len(have) < len(keys):
            missing = " ".join(k for k in keys if k not in settings)
            problems.append(f"{name}登录还缺 {missing}")
    return settings, problems


def main(argv: list[str]) -> int:
    settings, problems = collect(argv)
    for key in KEYS:  # a steady order
        if key in settings:
            sys.stdout.write(f"{key}={settings[key]}\n")
    mail = [k for k in MAIL_KEYS if k in settings]
    github = [k for k in GITHUB_KEYS if k in settings]
    if mail or github:
        sys.stderr.write("sign-in settings found: " + " ".join(mail + github) + "\n")
    for problem in problems:
        sys.stderr.write(f"  ! {problem}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
