"""#1021: a worker's nested protected checkout is never committed.

The Claude worker stages its repair with `git add --all`. A protected checkout
inside the workspace at `.wow-v17-protected-amrt` would be recorded as a
mode-160000 gitlink (PR #3175's review and QA blocker). The three-job workers
no longer nest that checkout: the delivery job records AMRT from its own
dispatch-SHA checkout, before the candidate bundle is imported. The ignore
rule stays so a nested checkout still cannot be committed. Offline: temporary
repositories only.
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
THREE_JOB_WORKERS = (
    "wow-v17-chatgpt-engineering-worker.yml",
    "wow-v17-claude-engineering-worker.yml",
)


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
    assert f"/{NESTED}/" in rules
    paths = set()
    for workflow in WORKFLOWS.glob("wow-v17-*-engineering-worker.yml"):
        paths.update(re.findall(r"^\s+path: (\.[\w.-]+)\s*$", workflow.read_text(), re.M))
    for path in paths:
        assert f"/{path}/" in rules, path


def test_three_job_workers_record_amrt_on_the_dispatch_checkout():
    # The nested checkout existed because the old single job recorded AMRT
    # after the workspace could already be detached at an untrusted repair
    # head. Delivery now checks out the dispatch SHA and records AMRT before
    # the candidate bundle is imported, so the agent job that still runs
    # `git add --all` must not nest that checkout.
    for name in THREE_JOB_WORKERS:
        text = (WORKFLOWS / name).read_text()
        assert f"path: {NESTED}" not in text, name
        deliver = text.split("\n  deliver:\n", 1)[1]
        checkout = deliver.index("Checkout exact dispatch SHA")
        record = deliver.index("Record lease-fenced AMRT specialist decisions")
        receive = deliver.index("Receive the implementation commit")
        assert checkout < record < receive, name
        assert "ref: ${{ github.sha }}" in deliver[checkout:record], name
