"""Release gate (issue #32).

Central criterion: **no tag or release is created until every MVP criterion is
met**. Tested on temporary git repositories: one that meets everything and
variants that each miss exactly one thing.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("release_gate", ROOT / "release" / "release_gate.py")
gate = importlib.util.module_from_spec(spec)
sys.modules["release_gate"] = gate  # dataclasses needs the module registered
spec.loader.exec_module(gate)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="requires git")

TAG = "v1.0.0"
GATES = "Every acceptance gate passed and reviewed"
GIT = "Commit merged in main, clean and without a previous tag"
FILES = "No secrets, databases or audio tracked"
NOTES = "Release notes complete"
VERSION = "Version consistent with the tag"
COMPLETE_NOTES = """# Txori Kantua v1.0.0

- **Delivery date:** 11/12/2026

## Installation
See docs/operations.md.
## Changes
MVP.
## Evidence
release/acceptance.yaml
## Known limitations
None omitted.
## Privacy
No audio.
"""


def git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def passed_gates():
    data = yaml.safe_load((ROOT / "release" / "acceptance.yaml").read_text(encoding="utf-8"))
    for g in data["gates"]:
        g.update(status="passed", evidence=["docs/evidence/x.md"], executed_by="ana",
                 reviewed_by="bea", date="2026-12-10")
    return data


@pytest.fixture
def repo(tmp_path):
    """Repository that meets every condition, with origin/main up to date."""
    root = tmp_path / "repo"
    (root / "src" / "txori_kantua").mkdir(parents=True)
    (root / "release").mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "1.0.0"\n', encoding="utf-8")
    (root / "src" / "txori_kantua" / "__init__.py").write_text('__version__ = "1.0.0"\n', encoding="utf-8")
    (root / "release" / "acceptance.yaml").write_text(yaml.safe_dump(passed_gates()), encoding="utf-8")
    (root / "release" / "notes-v1.0.0.md").write_text(COMPLETE_NOTES, encoding="utf-8")
    (root / "txori.env.example").write_text("TXORI_STATION_ID=station-01\n", encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "user.name", "test")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "mvp")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return root


def commit(root, message="change"):
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")


def failures(root):
    report = gate.run(root, TAG, skip_tests=True)
    return {name: problems for name, passed, problems in report.checks if not passed}


def tags(root):
    return subprocess.run(["git", "tag"], cwd=root, capture_output=True, text=True).stdout.split()


# -- the real state of the repository today ---------------------------------------

def test_today_the_repository_cannot_publish_v1():
    report = gate.run(ROOT, TAG, skip_tests=True)
    failed = {name for name, passed, _ in report.checks if not passed}
    assert not report.ok
    assert {GATES, NOTES, VERSION} <= failed


def test_today_no_gate_has_passed():
    data = yaml.safe_load((ROOT / "release" / "acceptance.yaml").read_text(encoding="utf-8"))
    assert len(data["gates"]) == 8
    assert {g["status"] for g in data["gates"]} == {"pending"}


def test_today_no_secrets_or_audio_are_tracked():
    assert gate.check_tracked_files(ROOT) == []


# -- the case that meets everything ---------------------------------------------------

def test_complete_repository_passes_every_check_except_skipped_tests(repo):
    assert set(failures(repo)) == {"Automated tests"}, "skipping tests never authorises"


def test_main_never_creates_the_tag(repo, monkeypatch, capsys):
    monkeypatch.setattr(gate, "check_tests", lambda root: [])
    assert gate.main([TAG, "--root", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "does NOT tag" in out and f"git tag -a {TAG}" in out
    assert tags(repo) == [], "the tool only prints the commands"


def test_if_anything_fails_no_publishing_commands_are_printed(repo, capsys):
    assert gate.main([TAG, "--root", str(repo), "--skip-tests"]) == 1
    out = capsys.readouterr().out
    assert "CANNOT BE PUBLISHED" in out and "git tag -a" not in out
    assert tags(repo) == []


# -- one failure is enough to block ----------------------------------------------------

def edit_gates(repo, **changes):
    data = yaml.safe_load((repo / "release" / "acceptance.yaml").read_text(encoding="utf-8"))
    data["gates"][2].update(changes)
    (repo / "release" / "acceptance.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    commit(repo)


@pytest.mark.parametrize("changes, expected", [
    ({"status": "pending"}, "status 'pending'"),
    ({"status": "failed"}, "status 'failed'"),
    ({"evidence": []}, "without linked evidence"),
    ({"reviewed_by": None}, "who reviewed it"),
    ({"reviewed_by": "ANA"}, "same person"),
    ({"date": "yesterday"}, "date"),
])
def test_a_single_incomplete_gate_blocks(repo, changes, expected):
    edit_gates(repo, **changes)
    problems = failures(repo)[GATES]
    assert len(problems) == 1 and expected in problems[0] and problems[0].startswith("pipeline")


def test_without_gates_there_is_no_release(repo):
    (repo / "release" / "acceptance.yaml").write_text("gates: []\n", encoding="utf-8")
    commit(repo)
    assert GATES in failures(repo)


@pytest.mark.parametrize("version", ["0.9.0", "1.0.0.dev0"])
def test_version_different_from_the_tag(repo, version):
    (repo / "pyproject.toml").write_text(f'[project]\nname = "x"\nversion = "{version}"\n', encoding="utf-8")
    commit(repo)
    assert VERSION in failures(repo)


def test_malformed_tag(repo):
    assert gate.check_version(repo, "1.0.0") and gate.check_version(repo, "v1.0")


def test_outside_main(repo):
    git(repo, "checkout", "-q", "-b", "feature/x")
    assert any("branch" in p for p in failures(repo)[GIT])


def test_dirty_tree(repo):
    (repo / "new.txt").write_text("x", encoding="utf-8")
    assert any("uncommitted" in p for p in failures(repo)[GIT])


def test_commit_not_merged_in_origin(repo):
    (repo / "new.txt").write_text("x", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "local")
    assert any("origin/main" in p for p in failures(repo)[GIT])


def test_tag_already_exists(repo):
    git(repo, "tag", TAG)
    assert any("already exists" in p for p in failures(repo)[GIT])


@pytest.mark.parametrize("name", [".env", "config/.env.production", "data/txori.sqlite3", "txori.sqlite3-wal",
                                  "fixtures/blackbird.wav", "audio/x.flac", "certs/server.key",
                                  "credentials-prod.json", "mosquitto/txori-kantua.passwd", "core"])
def test_forbidden_file_tracked_even_if_forced(repo, name):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    git(repo, "add", "-f", name)
    commit(repo)
    assert any(name in p for p in failures(repo)[FILES])


# The marker is split so that this file does not trigger the very check it tests.
@pytest.mark.parametrize("content", [b"-----BEGIN RSA PRIVATE " + b"KEY-----\nabc",
                                     b"TXORI_MQTT_PASSWORD=" + b"a1" * 16])
def test_secret_inside_a_file(repo, content):
    (repo / "notes.txt").write_bytes(content)
    commit(repo)
    assert FILES in failures(repo)


@pytest.mark.parametrize("mutation, expected", [
    (lambda t: t.replace("## Known limitations", "## Other"), "Known limitations"),
    (lambda t: t.replace("11/12/2026", "12/12/2026"), "delivery date"),
    (lambda t: t + "\n_fill in_\n", "_fill in_"),
])
def test_incomplete_notes(repo, mutation, expected):
    path = repo / "release" / "notes-v1.0.0.md"
    path.write_text(mutation(path.read_text(encoding="utf-8")), encoding="utf-8")
    commit(repo)
    assert any(expected in p for p in failures(repo)[NOTES])


def test_the_current_draft_notes_are_rejected():
    problems = gate.check_notes(ROOT, TAG)
    assert any("_fill in_" in p for p in problems)
    assert not any("missing section" in p for p in problems), "the draft already has the structure"


def test_without_notes(repo):
    (repo / "release" / "notes-v1.0.0.md").unlink()
    commit(repo)
    assert NOTES in failures(repo)


def test_failing_tests_block(repo, monkeypatch):
    monkeypatch.setattr(gate, "check_tests", lambda root: ["the tests fail: 1 failed"])
    report = gate.run(repo, TAG)
    assert not report.ok
