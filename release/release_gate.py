"""Txori Kantua release gate (issue #32).

Checks that ALL conditions to publish a version are met and, only then, prints
the commands to tag and publish. **It never creates the tag or the release**: a
person does that, after reading the report.

    python release/release_gate.py v1.0.0
    python release/release_gate.py v1.0.0 --skip-tests   # only to rehearse the gate

Conditions:

1. The version in ``pyproject.toml`` and in ``txori_kantua.__version__`` matches
   the tag.
2. Branch ``main``, clean tree, ``HEAD`` equal to ``origin/main`` and the tag
   does not exist yet.
3. Every gate in ``release/acceptance.yaml`` is ``passed``, with evidence, a
   date and a reviewer different from the person who executed it.
4. No tracked file is a secret, a database or audio.
5. The release notes exist, have the mandatory sections and the delivery date,
   and have nothing left to fill in.
6. The automated tests pass on that commit.

Exit code: 0 if everything is met; 1 if anything fails.
"""

from __future__ import annotations

import argparse
import fnmatch
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
VERSION_TAG = re.compile(r"^v(?P<version>[0-9]+\.[0-9]+\.[0-9]+)$")
DELIVERY_DATE = "11/12/2026"
REQUIRED_SECTIONS = ("## Installation", "## Changes", "## Evidence", "## Known limitations", "## Privacy")
PLACEHOLDERS = ("_fill in_", "DRAFT", "TODO", "PENDING")

#: Files that cannot be in a release. Matches .gitignore, but it is checked on
#: what is TRACKED: a file added with ``git add -f`` bypasses .gitignore and
#: does not bypass this.
FORBIDDEN = (
    ".env", ".env.*", "*.pem", "*.key", "credentials*.json", "*.passwd",
    "*.sqlite", "*.sqlite3", "*.sqlite3-*", "*.db", "*.db-*",
    "*.wav", "*.flac", "*.mp3", "*.ogg", "*.m4a", "*.opus", "*.aac",
)
ALLOWED = (".env.example", "*.env.example")
SECRET_MARKERS = (re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
                  re.compile(rb"TXORI_MQTT_PASSWORD=[0-9a-f]{16,}"))


@dataclass
class Report:
    checks: list[tuple[str, bool, list[str]]] = field(default_factory=list)

    def add(self, name: str, problems: list[str]) -> None:
        self.checks.append((name, not problems, problems))

    @property
    def ok(self) -> bool:
        return all(passed for _, passed, _ in self.checks)

    def render(self) -> str:
        lines = []
        for name, passed, problems in self.checks:
            lines.append(f"[{'OK' if passed else 'FAIL'}] {name}")
            lines.extend(f"        - {p}" for p in problems)
        return "\n".join(lines)


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


# -- checks (pure functions over a root, so they can be tested) --------------------

def check_version(root: Path, tag: str) -> list[str]:
    match = VERSION_TAG.match(tag)
    if not match:
        return [f"tag {tag!r} does not have the form vX.Y.Z"]
    expected = match.group("version")
    problems = []
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if project != expected:
        problems.append(f"pyproject.toml declares {project!r}; the tag is {expected!r}")
    init = (root / "src" / "txori_kantua" / "__init__.py").read_text(encoding="utf-8")
    found = re.search(r'^__version__ = "([^"]+)"', init, re.MULTILINE)
    if not found or found.group(1) != expected:
        problems.append(f"txori_kantua.__version__ is {found.group(1) if found else None!r}; expected {expected!r}")
    return problems


def check_git(root: Path, tag: str) -> list[str]:
    problems = []
    try:
        branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
        if branch != "main":
            problems.append(f"the current branch is {branch!r}; releases are only published from main")
        if _git(root, "status", "--porcelain"):
            problems.append("there are uncommitted changes in the working tree")
        head = _git(root, "rev-parse", "HEAD")
        try:
            remote = _git(root, "rev-parse", "origin/main")
            if remote != head:
                problems.append("HEAD does not match origin/main: run git fetch and publish only what was merged by PR")
        except RuntimeError:
            problems.append("origin/main does not exist: cannot check that the commit is merged")
        if _git(root, "tag", "--list", tag):
            problems.append(f"tag {tag} already exists; a published version is never re-tagged")
    except RuntimeError as exc:
        problems.append(f"could not query git: {exc}")
    return problems


def check_acceptance(root: Path) -> list[str]:
    path = root / "release" / "acceptance.yaml"
    if not path.is_file():
        return ["release/acceptance.yaml does not exist"]
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    gates = data.get("gates") or []
    if not gates:
        return ["release/acceptance.yaml declares no gate"]
    problems = []
    for gate in gates:
        gid = gate.get("id", "?")
        if gate.get("status") != "passed":
            problems.append(f"{gid}: status {gate.get('status')!r}")
            continue
        if not gate.get("evidence"):
            problems.append(f"{gid}: marked passed without linked evidence")
        executed, reviewed = gate.get("executed_by"), gate.get("reviewed_by")
        if not executed or not reviewed:
            problems.append(f"{gid}: missing who executed it or who reviewed it")
        elif str(executed).lower() == str(reviewed).lower():
            problems.append(f"{gid}: reviewed by the same person who executed it")
        when = gate.get("date")
        try:
            date.fromisoformat(str(when))
        except ValueError:
            problems.append(f"{gid}: missing or invalid date ({when!r})")
    return problems


def check_tracked_files(root: Path) -> list[str]:
    try:
        files = _git(root, "ls-files", "-z").split("\0")
    except RuntimeError as exc:
        return [f"could not list tracked files: {exc}"]
    problems = []
    for name in filter(None, files):
        base = Path(name).name
        if any(fnmatch.fnmatch(base, a) for a in ALLOWED):
            continue
        if any(fnmatch.fnmatch(base, p) for p in FORBIDDEN) or base in ("core",) or base.startswith("core."):
            problems.append(f"forbidden file in the repository: {name}")
            continue
        path = root / name
        if path.is_file() and path.stat().st_size < 2_000_000:
            content = path.read_bytes()
            if any(marker.search(content) for marker in SECRET_MARKERS):
                problems.append(f"possible secret in {name}")
    return problems


def check_notes(root: Path, tag: str) -> list[str]:
    path = root / "release" / f"notes-{tag}.md"
    if not path.is_file():
        return [f"release notes release/notes-{tag}.md do not exist"]
    text = path.read_text(encoding="utf-8")
    problems = [f"missing section {s!r}" for s in REQUIRED_SECTIONS if s not in text]
    if DELIVERY_DATE not in text:
        problems.append(f"delivery date {DELIVERY_DATE} is not stated")
    problems += [f"text still to be completed: {p!r}" for p in PLACEHOLDERS if p in text]
    return problems


def check_tests(root: Path) -> list[str]:
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                            cwd=root, capture_output=True, text=True)
    summary = (result.stdout.strip().splitlines() or ["no output"])[-1]
    return [] if result.returncode == 0 else [f"the tests fail: {summary}"]


def run(root: Path, tag: str, *, skip_tests: bool = False) -> Report:
    report = Report()
    report.add("Version consistent with the tag", check_version(root, tag))
    report.add("Commit merged in main, clean and without a previous tag", check_git(root, tag))
    report.add("Every acceptance gate passed and reviewed", check_acceptance(root))
    report.add("No secrets, databases or audio tracked", check_tracked_files(root))
    report.add("Release notes complete", check_notes(root, tag))
    if skip_tests:
        report.add("Automated tests", ["skipped with --skip-tests: this report does not authorise the release"])
    else:
        report.add("Automated tests", check_tests(root))
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("tag", help="tag to publish, for example v1.0.0")
    parser.add_argument("--skip-tests", action="store_true", help="rehearse the gate without running pytest")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    report = run(args.root, args.tag, skip_tests=args.skip_tests)
    print(f"Release gate for {args.tag}\n")
    print(report.render())
    if not report.ok:
        print(f"\n{args.tag} CANNOT BE PUBLISHED. No tag has been created.")
        return 1
    head = _git(args.root, "rev-parse", "HEAD")
    print(f"\nEvery condition is met for {head[:12]}. This tool does NOT tag.")
    print("If the team confirms, publish with:\n")
    print(f'  git tag -a {args.tag} {head} -m "Txori Kantua {args.tag}"')
    print(f"  git push origin {args.tag}")
    print(f"  gh release create {args.tag} --verify-tag --title \"Txori Kantua {args.tag}\" "
          f"--notes-file release/notes-{args.tag}.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
