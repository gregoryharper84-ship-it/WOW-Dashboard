"""#1021: a worker's nested protected checkout is never committed.

The Claude worker stages its repair with `git add --all`. A protected checkout
inside the workspace would be recorded as a mode-160000 gitlink (PR #3175).
The three-job workers no longer nest `.wow-v17-protected-amrt`. Delivery
checks out the pinned dispatch SHA, imports the candidate bundle under
`RUNNER_TEMP`, and runs privileged CLIs from the trusted admission directory.
Any nested checkout path a worker still declares must be gitignored. Offline:
temporary repositories only.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
NESTED = ".wow-v17-protected-amrt"
WORKFLOWS = ROOT / ".github" / "workflows"
THREE_JOB_WORKERS = (
    "wow-v17-chatgpt-engineering-worker.yml",
    "wow-v17-claude-engineering-worker.yml",
)
NESTED_PATH = re.compile(r"^\s+path: (\.[\w.-]+)\s*$", re.M)
RUNNER_TEMP_DESTINATIONS = (
    '--bundle "$RUNNER_TEMP/wow-delivery/source.bundle"',
    '--dest "$RUNNER_TEMP/wow-delivery-repository"',
    '--repo-dir "$RUNNER_TEMP/wow-delivery-repository"',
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


def nested_checkout_paths(texts: list[str]) -> set[str]:
    paths: set[str] = set()
    for text in texts:
        paths.update(NESTED_PATH.findall(text))
    return paths


def assert_nested_paths_ignored(paths: set[str], rules: list[str]) -> None:
    for path in paths:
        assert f"/{path}/" in rules, path


def _worker_texts() -> list[str]:
    return [path.read_text() for path in sorted(WORKFLOWS.glob("wow-v17-*-engineering-worker.yml"))]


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
    assert_nested_paths_ignored(nested_checkout_paths(_worker_texts()), rules)


def test_newly_introduced_unignored_checkout_path_is_rejected():
    # Negative control: a new nested checkout path must fail closed until the
    # repository ignore rule covers it. An empty discovered set is allowed.
    rules = (ROOT / ".gitignore").read_text().splitlines()
    introduced = ".wow-v17-unignored-checkout"
    assert f"/{introduced}/" not in rules
    discovered = nested_checkout_paths([f"        path: {introduced}\n"])
    assert discovered == {introduced}
    with pytest.raises(AssertionError, match=re.escape(introduced)):
        assert_nested_paths_ignored(discovered, rules)


@pytest.mark.parametrize("workflow", THREE_JOB_WORKERS)
def test_three_job_delivery_keeps_the_candidate_tree_out_of_privileged_cwd(workflow):
    path = WORKFLOWS / workflow
    text = path.read_text()
    assert f"path: {NESTED}" not in text
    flow = yaml.safe_load(text)
    assert list(flow["jobs"]) == ["admit", "multi-agent-engineering", "deliver"]
    for job in flow["jobs"].values():
        for step in job["steps"]:
            if step.get("uses") == "actions/checkout@v6":
                assert step["with"]["ref"] == "${{ github.sha }}"
                assert step["with"]["persist-credentials"] is False
                assert "path" not in step.get("with", {})

    deliver = flow["jobs"]["deliver"]
    names = [step.get("name") for step in deliver["steps"]]
    assert names.index("Checkout exact dispatch SHA (no persisted credential)") < names.index(
        "Record lease-fenced AMRT specialist decisions")
    assert names.index("Record lease-fenced AMRT specialist decisions") < names.index(
        "Receive the implementation commit")

    push = next(step["run"] for step in deliver["steps"]
                if step.get("name") == "Deliver the exact implementation commit")
    assert 'cd "$admission"' in push
    assert "python -I" in push
    assert "git checkout" not in push
    for destination in RUNNER_TEMP_DESTINATIONS:
        assert destination in push
    assert "wow-delivery-repository" not in "".join(
        line for line in push.splitlines() if line.strip().startswith("cd "))

    for step in deliver["steps"]:
        run = step.get("run") or ""
        invokes_cli = "python" in run and any(
            name in run
            for name in (
                "engineering_fenced_mutation_cli.py",
                "engineering_trusted_delivery.py",
                "engineering_writer_admission.py",
            )
        )
        if invokes_cli:
            assert (
                'cd "$admission"' in run
                or 'cd "$RUNNER_TEMP/wow-writer-admission"' in run
            )
            assert 'cd "$RUNNER_TEMP/wow-delivery-repository"' not in run
            assert 'cd "$GITHUB_WORKSPACE"' not in run
            assert "git checkout" not in run
            for line in run.splitlines():
                if "python" in line and any(
                    name in line
                    for name in (
                        "engineering_fenced_mutation_cli.py",
                        "engineering_trusted_delivery.py",
                        "engineering_writer_admission.py",
                    )
                ):
                    assert "python -I" in line, line
