"""Publishes a scrubbed copy of this project to its public GitHub repository.

The working copy keeps the real deployment values (the servers' addresses, the site's domain) because deploy/deploy.sh
deploys from it. The public repository gets a copy with each of those values replaced, as listed in
tools/public_replacements.local.json, which git ignores and which is never published:

    {"replace": {"<real value>": "<placeholder>", ...}}

The files copied are the ones git would track (.gitignore applies), so apikey*.md, *.env, local databases and caches
never leave this machine; the project's own notes (EXCLUDE below) stay here too. Before anything is committed the
copy is checked: none of the real values is left anywhere in it, in text or binary files, and none of the usual secret
shapes (tokens, private keys) appears.

    python3 -I tools/publish_public.py --message MSG [--only FILE ...]   copy, check, commit in DIR (no push)
    python3 -I tools/publish_public.py --message MSG --push              ... and push DIR to its origin

One commit is one change, and its message a standard one (Conventional Commits): "type(scope): what it does", then a
blank line and the details. --only commits these files and leaves the rest of what is new for the next commit.

DIR defaults to ../jdagent-public next to this project, a git repository of its own.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPLACEMENTS = ROOT / "tools" / "public_replacements.local.json"
EXCLUDE = ("docs/", "TODO.md")  # design notes and the to-do list: about running this site, not published
TYPES = "feat fix docs style refactor perf test build ci chore revert".split()
SUBJECT = re.compile(rf"(?:{'|'.join(TYPES)})(?:\([a-z0-9-]+\))?!?: \S.{{0,71}}")
SECRET_SHAPES = {
    "Feishu personal token": r"\bpt-[A-Za-z0-9]{20,}",
    "sk- key": r"\bsk-[A-Za-z0-9]{20,}",
    "GitHub token": r"\b(?:ghp|gho|ghs|ghu)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}",
    "Alibaba Cloud AccessKey": r"\bLTAI[0-9A-Za-z]{12,}",
    "AWS access key": r"\bAKIA[0-9A-Z]{16}\b",
    "X bearer token": r"AAAAAAAAAAAAAAAAAAAA[A-Za-z0-9%]{20,}",
    "Zhipu API key": r"\b[0-9a-f]{32}\.[A-Za-z0-9]{16}\b",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
}


def tracked_files() -> list[str]:
    """What git would track in the working copy: every file .gitignore (and the global excludes) doesn't leave out."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", "--bare", tmp], check=True)
        out = subprocess.run(["git", f"--git-dir={tmp}", f"--work-tree={ROOT}", "ls-files", "-o", "--exclude-standard", "-z"],
                             check=True, capture_output=True).stdout
    files = sorted(f for f in out.decode().split("\0") if f)
    return [f for f in files if Path(f).name != REPLACEMENTS.name and not excluded(f)]


def excluded(name: str) -> bool:
    return any(name == e or (e.endswith("/") and name.startswith(e)) for e in EXCLUDE)


def load_replacements() -> dict[str, str]:
    if not REPLACEMENTS.is_file():
        sys.exit(f"missing {REPLACEMENTS.relative_to(ROOT)}: {{\"replace\": {{\"<real value>\": \"<placeholder>\"}}}}")
    pairs = json.loads(REPLACEMENTS.read_text(encoding="utf-8"))["replace"]
    if not pairs or any(not k or not isinstance(v, str) or k.lower() in v.lower() for k, v in pairs.items()):
        sys.exit("each replacement needs a real value and a placeholder that doesn't contain it")
    return dict(sorted(pairs.items(), key=lambda kv: -len(kv[0])))  # longer values first


def export(out: Path, files: list[str], pairs: dict[str, str]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for child in out.iterdir():  # a fresh copy each time, so files removed here disappear there
        if child.name == ".git":
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    for name in files:
        src, dst = ROOT / name, out / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        data = src.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            dst.write_bytes(data)  # binary (the site icon): checked below like everything else
        else:
            for real, placeholder in pairs.items():
                text = text.replace(real, placeholder)
            dst.write_text(text, encoding="utf-8")
        shutil.copymode(src, dst)


def check(out: Path, pairs: dict[str, str]) -> list[str]:
    """What must not be published, found in the copy: (file, what) — never the value itself."""
    problems = []
    reals = [real.lower().encode() for real in pairs]
    shapes = {name: re.compile(pat) for name, pat in SECRET_SHAPES.items()}
    for path in sorted(out.rglob("*")):
        if ".git" in path.relative_to(out).parts or not path.is_file():
            continue
        data = path.read_bytes()
        low = data.lower()
        rel = str(path.relative_to(out))
        if excluded(rel):
            problems.append(f"{rel}: one of the files kept out of the public copy")
        problems += [f"{rel}: a real deployment value ({i + 1})" for i, real in enumerate(reals) if real in low]
        text = data.decode("utf-8", errors="ignore")
        problems += [f"{rel}: looks like a {name}" for name, rx in shapes.items() if rx.search(text)]
        if path.name.startswith("apikey") or path.suffix in (".env", ".db", ".sqlite", ".pem", ".key"):
            problems.append(f"{rel}: a key, secret or database file")
    return problems


def not_standard(message: str) -> str | None:
    """What keeps a commit message from being a standard one, or None."""
    subject, *rest = message.strip().split("\n")
    if not SUBJECT.fullmatch(subject):
        return f"the first line must read like \"feat(web): …\" (types: {', '.join(TYPES)}; 72 characters at most after them)"
    if rest and rest[0].strip():
        return "leave a blank line between the first line and the details"
    return None


def git(out: Path, *args: str, capture: bool = False) -> str:
    result = subprocess.run(["git", "-C", str(out), *args], check=True, text=True, capture_output=capture)
    return result.stdout if capture else ""


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Publish a scrubbed copy of this project.")
    parser.add_argument("--out", type=Path, default=ROOT.parent / "jdagent-public")
    parser.add_argument("--message", required=True)
    parser.add_argument("--only", nargs="+", default=[], metavar="FILE")
    parser.add_argument("--push", action="store_true")
    args = parser.parse_args(argv)
    if problem := not_standard(args.message):
        sys.exit(f"not a standard commit message: {problem}")
    out = args.out.resolve()
    if out == ROOT or ROOT in out.parents:
        sys.exit("the public copy must live outside this project")

    pairs = load_replacements()
    files = tracked_files()
    export(out, files, pairs)
    problems = check(out, pairs)
    if problems:
        print("not published, the copy has:", *problems, sep="\n  ", file=sys.stderr)
        return 1
    print(f"copied {len(files)} files to {out}; no real deployment values or secrets left in them")

    if not (out / ".git").exists():
        git(out, "init", "-q", "-b", "main")
    for key in ("user.name", "user.email"):  # who the commits say wrote them: set on purpose, not git's guess
        if not _config(out, key):
            sys.exit(f"set {key} for {out} first (git -C {out} config {key} …)")
    git(out, "add", "-A", *(["--", *args.only] if args.only else []))
    if not git(out, "diff", "--cached", "--name-only", capture=True).strip():
        print("nothing changed since the last commit")
    else:
        git(out, "commit", "-q", "-m", args.message)
        print(git(out, "log", "-1", "--stat", "--format=%h %s", capture=True).splitlines()[0])
    if args.push:
        git(out, "push", "-u", "origin", "main")
    return 0


def _config(out: Path, key: str) -> str:
    result = subprocess.run(["git", "-C", str(out), "config", "--get", key], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ""


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
