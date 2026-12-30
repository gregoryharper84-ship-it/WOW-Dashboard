"""Negative security and selector contracts for the #1021 consolidation."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
ENGINE = Path(__file__).resolve().parents[1]
V17 = ENGINE / "v17"
sys.path.insert(0, str(V17))
import engineering_24x7_selector as selector  # noqa: E402
from engineering_fenced_mutation_cli import _git_inert  # noqa: E402
from engineering_fenced_writer import FencingHold, GitHubAppWriter  # noqa: E402

SHA = "a" * 40
REPO = "gregoryharper84-ship-it/WOW-Dashboard"


def _copy_cli(tmp_path: Path, name: str) -> Path:
    trusted = tmp_path / "trusted"
    trusted.mkdir(exist_ok=True)
    for filename in (
        name,
        "engineering_fenced_writer.py",
        "engineering_writer_admission.py",
        "engineering_incident_identity.py",
        "engineering_trusted_delivery.py",
    ):
        shutil.copy(V17 / filename, trusted / filename)
    return trusted / name


def test_trusted_clis_run_under_python_isolated_mode_without_candidate_shadowing(tmp_path):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "engineering_fenced_writer.py").write_text(
        "raise RuntimeError('CANDIDATE_MODULE_IMPORTED')\n")
    for name, args in (
        ("engineering_trusted_delivery.py", ["answers"]),
        ("engineering_fenced_mutation_cli.py", ["--help"]),
        ("engineering_writer_admission.py", ["--help"]),
    ):
        script = _copy_cli(tmp_path, name)
        env = {**os.environ, "AGENT_ANSWERS": "{}", "GITHUB_OUTPUT": str(tmp_path / "out")}
        proc = subprocess.run(
            [sys.executable, "-I", str(script), *args],
            cwd=candidate, env=env, capture_output=True, text=True)
        assert "CANDIDATE_MODULE_IMPORTED" not in proc.stdout + proc.stderr
        assert "ModuleNotFoundError" not in proc.stderr
        assert proc.returncode == 0, proc.stdout + proc.stderr


def test_fenced_mutation_cli_requires_repo_dir_and_rejects_candidate_cwd(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    script = V17 / "engineering_fenced_mutation_cli.py"
    missing = subprocess.run(
        [sys.executable, "-I", str(script), "--receipt", "x", "--operation", "PUSH_REF",
         "--branch", "b", "--sha", SHA],
        capture_output=True, text=True)
    assert missing.returncode != 0
    assert "FENCED_MUTATION_REPO_DIR_REQUIRED" in missing.stdout + missing.stderr
    with pytest.raises(RuntimeError, match="PRIVILEGED_CLI_CANDIDATE_CWD_FORBIDDEN"):
        previous = Path.cwd()
        try:
            os.chdir(repo)
            _git_inert(repo, "rev-parse", "HEAD")
        finally:
            os.chdir(previous)
    writer = GitHubAppWriter("token", repo_dir=repo)
    previous = Path.cwd()
    try:
        os.chdir(repo)
        with pytest.raises(FencingHold, match="PRIVILEGED_CLI_CANDIDATE_CWD_FORBIDDEN"):
            writer._assert_local_push_target(type("I", (), {"sha": SHA})())
    finally:
        os.chdir(previous)
    trusted = tmp_path / "trusted-cwd"
    trusted.mkdir()
    previous = Path.cwd()
    try:
        os.chdir(trusted)
        # An empty repository has no HEAD yet; the inert runner must still
        # invoke git -C with hooks disabled rather than inheriting cwd.
        failed = subprocess.run(
            ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null",
             "-c", "protocol.ext.allow=never", "status"],
            capture_output=True, text=True)
        assert failed.returncode == 0
    finally:
        os.chdir(previous)


def _issue(number, *tags):
    return {"number": number, "state": "open", "labels": [{"name": tag} for tag in tags],
            "title": f"issue {number}", "updated_at": "2026-12-28T00:00:00Z"}


def _pr(number, login, *, draft=False, behind=True):
    return {
        "number": number, "state": "open", "draft": draft,
        "body": f"Incident: #{number}",
        "user": {"login": login},
        "mergeable_state": "behind" if behind else "clean",
        "base": {"ref": "main", "repo": {"full_name": REPO}},
        "head": {"sha": SHA, "ref": f"branch-{number}", "repo": {"full_name": REPO}},
    }


def test_selector_idle_emits_typed_exhaustion_receipt_and_forbids_3411_owner_sync():
    issues = [
        _issue(2749),
        _issue(1388, "p0"),
        _issue(718, "p0"),
    ]
    prs = [
        _pr(3120, "wow-engineering[bot]"),
        _pr(3411, "gregoryharper84-ship-it", draft=True),
        _pr(3001, "gregoryharper84-ship-it"),
    ]
    runs = [{
        "displayTitle": "wow-v17-chatgpt-engineering-worker incident=1388",
        "status": "completed", "conclusion": "failure",
        "databaseId": 555, "attempt_number": 2,
        "createdAt": "2026-12-29T00:00:00Z", "updatedAt": "2026-12-29T01:00:00Z",
    }]
    result = selector.plan_with_resume_evidence(
        issues, prs, lambda pr: {"actionable": False, "decision": "HOLD",
                                 "reentry_trigger": "new head"},
        runs=runs, allowed_incidents={2749, 1388})
    assert result["action"] == "IDLE"
    assert result["can_execute"] is False
    for key in ("action", "incident", "pr", "head_sha", "priority", "reason",
                "can_execute", "resume_held"):
        assert key in result
    receipt = result["queue_exhaustion_receipt"]
    assert receipt["advanceable_build_count"] == 0
    assert receipt["advanceable_resume_pr_count"] == 0
    assert receipt["disposition"] == "QUEUE_EXHAUSTED_RECOVERY_REQUIRED"
    assert receipt["ineligible_manifest_exclusions"] == [718, 1391]
    accounting = result["productive_cycle_accounting"]
    assert accounting["cycle_outcome"] == "IDLE"
    assert accounting["restoration_credit_earned"] is False
    assert accounting["can_execute"] is False
    handoffs = {row["target"]: row for row in receipt["handoffs"]}
    assert handoffs[3120]["inputs"] == {"pr_number": "3120"}
    assert "expected_head_sha" not in handoffs[3120]["inputs"]
    assert handoffs[2749]["code"] == "MISSING_ISSUE_PRIORITY_LABEL"
    assert handoffs[2749]["handoff"] == "GITHUB_ISSUE_PRIORITY_LABEL"
    assert handoffs[3411]["code"] == "SECURITY_HOLD_NO_SYNC"
    assert handoffs[3411]["handoff"] == "CANONICAL_WRITER_RECONCILIATION"
    assert handoffs[3411]["inputs"] == {}
    assert handoffs[3001]["inputs"] == {"pr_number": "3001", "expected_head_sha": SHA}
    assert handoffs[1388]["failed_run_id"] == 555
    assert handoffs[1388]["attempt_number"] == 2
    assert 3411 in receipt["blocked_targets"]


@pytest.mark.parametrize("workflow", [
    "wow-v17-claude-engineering-worker.yml",
    "wow-v17-chatgpt-engineering-worker.yml",
])
def test_both_worker_workflows_enforce_trusted_delivery_and_python_isolated_mode(workflow):
    path = ROOT / ".github/workflows" / workflow
    flow = yaml.safe_load(path.read_text())
    assert list(flow["jobs"]) == ["admit", "multi-agent-engineering", "deliver"]
    deliver = flow["jobs"]["deliver"]
    text = path.read_text()
    assert "ref: ${{ github.sha }}" in text
    push = next(step["run"] for step in deliver["steps"]
                if step["name"] == "Deliver the exact implementation commit")
    assert "git checkout" not in push
    assert "--repo-dir" in push
    assert "python -I" in push
    assert "--source \"$GITHUB_WORKSPACE\"" in push
    assert "--bundle \"$RUNNER_TEMP/wow-delivery/source.bundle\"" in push
    assert "--dest \"$RUNNER_TEMP/wow-delivery-repository\"" in push
    assert "--head-sha \"$HEAD_SHA\"" in push
    assert "--base-sha \"$base\"" in push
    assert "--message" in push
