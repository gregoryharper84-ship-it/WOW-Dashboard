"""Offline regression of the real protected workflow Bash (not API mutations)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
ADOPTION = yaml.safe_load((WORKFLOWS / "wow-v17-engineering-auto-repair.yml").read_text())
SHA = "a" * 40
SOURCE = ADOPTION["jobs"]["adoption-readonly-preflight"]["steps"][-1]["run"]
WRITER = next(s["run"] for s in ADOPTION["jobs"]["adopt-reviewed-owner-source"]["steps"]
              if s.get("id") == "integrate")
OUTCOME = ADOPTION["jobs"]["adoption-outcome"]["steps"][0]
DEFAULTS = dict(
    TARGET_SOURCE_PR="3368", TARGET_SOURCE_SHA=SHA,
    PREFLIGHT_RESULT="success", SOURCE_STATUS="", SOURCE_REASON="",
    SOURCE_PR="", SOURCE_SHA="", WRITER_RESULT="skipped",
    WRITER_INTEGRATED="", WRITER_REASON="", GITHUB_RUN_ID="52589280148",
    GITHUB_RUN_ATTEMPT="1", GITHUB_EVENT_NAME="workflow_dispatch",
    GITHUB_REF="refs/heads/main", GITHUB_ACTOR="gregoryharper84-ship-it",
    GITHUB_REPOSITORY="gregoryharper84-ship-it/WOW-Dashboard",
)


def run_shell(script, tmp_path, *, prefix="", **updates):
    summary = tmp_path / "summary"
    output = tmp_path / "outputs"
    result = subprocess.run(
        ["bash", "-c", prefix + "\n" + script],
        env={**os.environ, **DEFAULTS, **updates, "GITHUB_OUTPUT": str(output),
             "GITHUB_STEP_SUMMARY": str(summary), "RUNNER_TEMP": str(tmp_path)},
        capture_output=True, text=True, check=False, timeout=10,
    )
    return result, output.read_text() if output.exists() else "", (
        summary.read_text() if summary.exists() else "")


def test_exact_red_source_denied_before_writer(tmp_path):
    stub = r"""
python() {
  if [[ "$1" == *engineering_targeted_adoption_guard.py ]]; then
    printf '{"status":"TARGET_ADMISSION_PASS","can_execute":false}\n'; return 0
  fi
  printf '%s\n' 'Traceback (most recent call last):' 'AdoptionHold: SOURCE_REQUIRED_REGRESSION_RED_HOLD' >&2
  return 1
}
"""
    result, output, summary = run_shell(SOURCE, tmp_path, prefix=stub)
    assert result.returncode == 1
    assert "reason=SOURCE_REQUIRED_REGRESSION_RED_HOLD" in output
    assert "status=SOURCE_READY" not in output
    assert "ADMISSION_DENIED:SOURCE_REQUIRED_REGRESSION_RED_HOLD" in summary
    result, _, summary = run_shell(OUTCOME["run"], tmp_path,
                                   SOURCE_REASON="SOURCE_REQUIRED_REGRESSION_RED_HOLD")
    assert result.returncode == 1
    assert "ADMISSION_DENIED:SOURCE_REQUIRED_REGRESSION_RED_HOLD" in result.stdout
    receipt = json.loads((tmp_path / "wow-adoption-outcome.json").read_text())
    assert receipt == {
        "status": "ADMISSION_DENIED", "reason": "SOURCE_REQUIRED_REGRESSION_RED_HOLD",
        "source_pr": "3368", "source_sha": SHA, "run_id": "52589280148",
        "run_attempt": "1", "can_execute": False,
    }


def test_unknown_stderr_does_not_leak_to_receipt(tmp_path):
    stub = r"""
python() { printf '%s\n' 'bad API response secret' >&2; return 1; }
"""
    result, output, summary = run_shell(SOURCE, tmp_path, prefix=stub)
    assert result.returncode == 1
    assert "TARGET_ADMISSION_UNCLASSIFIED_HOLD" in output
    assert "bad API response secret" not in summary + result.stdout + result.stderr


@pytest.mark.parametrize("updates,status,reason,code", [
    ({"TARGET_SOURCE_PR": "", "TARGET_SOURCE_SHA": "", "SOURCE_STATUS": "NO_ELIGIBLE_SOURCE"},
     "NO_ELIGIBLE_SOURCE", "NONE", 0),
    ({"SOURCE_STATUS": "NO_ELIGIBLE_SOURCE"}, "ADMISSION_DENIED", "TARGET_SOURCE_NOT_READY_HOLD", 1),
    ({"PREFLIGHT_RESULT": "failure"}, "ADMISSION_DENIED", "SOURCE_PREFLIGHT_INCOMPLETE_HOLD", 1),
    ({}, "ADMISSION_DENIED", "SOURCE_PREFLIGHT_INCOMPLETE_HOLD", 1),
    ({"SOURCE_STATUS": "SOURCE_READY"}, "ADMISSION_DENIED", "SOURCE_ADMISSION_IDENTITY_INVALID_HOLD", 1),
    ({"SOURCE_STATUS": "SOURCE_READY", "SOURCE_PR": "3368", "SOURCE_SHA": "b" * 40},
     "ADMISSION_DENIED", "SOURCE_ADMISSION_IDENTITY_MISMATCH_HOLD", 1),
    ({"SOURCE_STATUS": "SOURCE_READY", "SOURCE_PR": "3368", "SOURCE_SHA": SHA},
     "ADMISSION_DENIED", "ADOPTION_WRITER_SKIPPED_OR_INCOMPLETE_HOLD", 1),
    ({"SOURCE_STATUS": "SOURCE_READY", "SOURCE_PR": "3368", "SOURCE_SHA": SHA,
      "WRITER_RESULT": "success"}, "ADMISSION_DENIED", "ADOPTION_WRITER_SKIPPED_OR_INCOMPLETE_HOLD", 1),
    ({"SOURCE_STATUS": "SOURCE_READY", "SOURCE_PR": "3368", "SOURCE_SHA": SHA,
      "WRITER_RESULT": "success", "WRITER_REASON": "MAIN_MOVED_BEFORE_PUSH_HOLD"},
     "ADMISSION_DENIED", "MAIN_MOVED_BEFORE_PUSH_HOLD", 1),
    ({"SOURCE_STATUS": "SOURCE_READY", "SOURCE_PR": "3368", "SOURCE_SHA": SHA,
      "WRITER_RESULT": "success", "WRITER_INTEGRATED": "true"},
     "PR_CREATED_PENDING_INDEPENDENT_REVIEW", "NONE", 0),
])
def test_final_outcome_distinguishes_noop_denial_and_receipted_integration(tmp_path, updates, status, reason, code):
    result, _, summary = run_shell(OUTCOME["run"], tmp_path, **updates)
    assert result.returncode == code, result.stderr
    receipt = json.loads((tmp_path / "wow-adoption-outcome.json").read_text())
    assert receipt["status"] == status
    assert receipt["reason"] == reason
    assert receipt["can_execute"] is False
    assert status in summary


def test_writer_receipt_must_bind_exact_source(tmp_path):
    stub = r"""
python() {
  if [[ "$1" == *engineering_targeted_adoption_guard.py ]]; then
    printf '{"status":"TARGET_ADMISSION_PASS","can_execute":false}\n'; return 0
  fi
  printf '%s\n' '{"status":"PR_CREATED_PENDING_INDEPENDENT_REVIEW","source_sha":"WRONG","bootstrap_status":"OWNER_EXACT_HEAD_APPROVAL_REQUIRED","source_review_status":"REQUIRED_PENDING","source_review_workflow":"wow-v17-independent-qa-check","source_review_head_sha":"integrated","sha":"integrated","independent_source_review_complete":false,"required_owner_approval_head":"integrated","can_execute":false}'
}
"""
    result, output, _ = run_shell(WRITER, tmp_path, prefix=stub, SOURCE_PR="3368", SOURCE_SHA=SHA)
    assert result.returncode == 1
    assert "reason=ADOPTION_INTEGRATION_RECEIPT_INVALID_HOLD" in output
    assert "integrated=true" not in output


def test_final_job_fail_closed_without_credentials_and_always_persists():
    final = ADOPTION["jobs"]["adoption-outcome"]
    assert final["needs"] == ["adoption-readonly-preflight", "adopt-reviewed-owner-source"]
    assert "always()" in final["if"] and "inputs.source_pr != ''" in final["if"]
    assert "continue-on-error" not in OUTCOME
    assert final["permissions"] == {}
    assert "environment" not in final
    assert final["steps"][1]["if"] == "always()"
    assert final["steps"][1]["with"]["if-no-files-found"] == "error"
    for script in (SOURCE, WRITER, OUTCOME["run"]):
        assert subprocess.run(["bash", "-n"], input=script, text=True).returncode == 0
