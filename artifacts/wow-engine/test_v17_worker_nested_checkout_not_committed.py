"""#1021: a worker's nested protected checkout is never committed.

The Claude worker stages its repair with `git add --all`. The protected AMRT
source is checked out inside the workspace at `.wow-v17-protected-amrt`, so
without an ignore rule git records it as a mode-160000 gitlink (PR #3175's
review and QA blocker). Offline: temporary repositories only.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NESTED = ".wow-v17-protected-amrt"
WORKFLOWS = ROOT / ".github" / "workflows"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


def staged_after_add_all(tmp_path: Path, gitignore: str) -> str:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text(gitignore)
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-q", "-m", "base")
    nested = repo / NESTED
    nested.mkdir()
    git(nested, "init", "-q")
    git(nested, "config", "user.email", "t@example.invalid")
    git(nested, "config", "user.name", "t")
    (nested / "file.py").write_text("x = 1\n")
    git(nested, "add", "file.py")
    git(nested, "commit", "-q", "-m", "nested")
    (repo / "change.py").write_text("y = 2\n")  # the worker's real repair
    git(repo, "add", "--all")
    return git(repo, "ls-files", "--stage")


@pytest.mark.skipif(shutil.which("git") is None, reason="git required")
def test_repository_gitignore_keeps_the_nested_checkout_out(tmp_path):
    staged = staged_after_add_all(tmp_path, (ROOT / ".gitignore").read_text())
    assert "change.py" in staged
    assert NESTED not in staged
    assert not re.search(r"^160000 ", staged, re.M)


@pytest.mark.skipif(shutil.which("git") is None, reason="git required")
def test_without_the_rule_the_checkout_becomes_a_gitlink(tmp_path):
    # Negative control: proves the test above detects the defect.
    staged = staged_after_add_all(tmp_path, "")
    assert re.search(rf"^160000 [0-9a-f]{{40}} 0\t{re.escape(NESTED)}$", staged, re.M)


def test_every_worker_checkout_path_is_ignored():
    rules = (ROOT / ".gitignore").read_text().splitlines()
    paths = set()
    for workflow in WORKFLOWS.glob("wow-v17-*-engineering-worker.yml"):
        paths.update(re.findall(r"^\s+path: (\.[\w.-]+)\s*$", workflow.read_text(), re.M))
    assert NESTED in paths
    for path in paths:
        assert f"/{path}/" in rules, path
