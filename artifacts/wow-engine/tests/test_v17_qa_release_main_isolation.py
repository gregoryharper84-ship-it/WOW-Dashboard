"""Advisory QA/Release callbacks must not fail the protected-main commit.

GitHub attaches workflow_run jobs to the ``main`` tip. On 2026-11-20 the QA and
Release callbacks left 27 + 3 failing jobs on ``e9d7b057`` and 112 + 29 on
``ddb91e1c`` even though each already published its typed HOLD (or nothing) on
the PR head. These pins keep the fix honest:

* only automatic (workflow_run) runs are isolated; manual dispatch still fails;
* step-level continue-on-error (job-level does not keep the check green);
* every later non-always step carries the fail-fast guard, so a failed step
  still skips everything after it exactly as before;
* the terminal decision still reads step ``outcome`` and publishes the HOLD;
* a failed check publish is never isolated.
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
QA = ROOT / ".github/workflows/wow-v17-independent-qa-check.yml"
REL = ROOT / ".github/workflows/wow-v17-release-authority-check.yml"
AUTO = "${{ github.event_name == 'workflow_run' }}"
# Optional provider_advisory inference may fail without failing Decide; still
# keep workflow_run isolation for protected-main commit health.
ADVISORY_OR_AUTO = (
    "${{ steps.policy.outputs.advisory_review == 'true' || "
    "github.event_name == 'workflow_run' }}"
)
GUARD = "!contains(steps.*.outcome, 'failure')"
EVALUATION = ("policy", "policy_receipt", "policy_artifact", "readiness", "reuse", "review_credential",
              "preflight", "capture", "review", "recheck", "source_review", "source_review_artifact",
              "reviewer_app", "reviewer_attest", "reviewer_verify", "decide")
HARD_EVALUATION = ("policy", "policy_receipt", "policy_artifact", "readiness", "decide")
ADVISORY_OPTIONAL = tuple(sid for sid in EVALUATION if sid not in HARD_EVALUATION)


def _steps(path: Path, job: str) -> list[dict]:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)["jobs"][job]["steps"]


def test_only_automatic_qa_runs_are_isolated_and_only_at_step_level():
    workflow = yaml.load(QA.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert "continue-on-error" not in workflow["jobs"]["qa"]
    by_id = {s["id"]: s for s in workflow["jobs"]["qa"]["steps"] if "id" in s}
    for sid in ("target", *HARD_EVALUATION):
        assert by_id[sid].get("continue-on-error") == AUTO, sid
    for sid in ADVISORY_OPTIONAL:
        assert by_id[sid].get("continue-on-error") == ADVISORY_OR_AUTO, sid


def test_every_later_non_always_qa_step_keeps_fail_fast():
    steps = _steps(QA, "qa")
    start = next(i for i, s in enumerate(steps) if s.get("id") == "target")
    for step in steps[start + 1:]:
        condition = step.get("if", "")
        if "always()" in condition:
            continue
        assert GUARD in condition, step["name"]


def test_identity_contract_and_publish_failures_are_never_isolated():
    by_name = {s["name"]: s for s in _steps(QA, "qa")}
    for name in ("Check Gemini review bridge contract", "Require this role's App identity",
                 "Mint checks-only App token", "Publish exact-head check"):
        assert "continue-on-error" not in by_name[name], name
    publish = by_name["Publish exact-head check"]
    assert "exit 1" in publish["run"] and "QA_CHECK_PUBLISH_FAILED" in publish["run"]


def test_terminal_decision_reads_pre_isolation_outcomes_and_still_holds():
    terminal = next(s for s in _steps(QA, "qa") if s.get("id") == "terminal_decision")
    assert terminal["if"].startswith("always()")
    env = terminal["env"]
    for key in ("POLICY_OUTCOME", "REUSE_OUTCOME", "REVIEW_CREDENTIAL_OUTCOME", "PREFLIGHT_OUTCOME",
                "CAPTURE_OUTCOME", "REVIEW_OUTCOME", "RECHECK_OUTCOME", "SOURCE_REVIEW_OUTCOME",
                "REVIEWER_APP_OUTCOME", "REVIEWER_ATTEST_OUTCOME", "REVIEWER_VERIFY_OUTCOME",
                "DECIDE_OUTCOME"):
        assert env[key].endswith(".outcome }}"), key  # .conclusion would read the isolated success
    assert "QA_REVIEW_EXECUTION_FAILED" in terminal["run"]
    loop = next(line for line in terminal["run"].splitlines() if line.strip().startswith("for step in"))
    named = set(loop.split(" in ", 1)[1].split(";", 1)[0].split())
    # policy_receipt / policy_artifact / source_review_artifact are named just below the loop.
    assert named == set(EVALUATION) - {"policy_receipt", "policy_artifact", "source_review_artifact"}


def test_qa_draft_and_unresolved_target_are_explicit_not_silent():
    by_name = {s["name"]: s for s in _steps(QA, "qa")}
    resolve = by_name["Resolve one exact-head QA target"]["run"]
    assert "QA_SOURCE_PR_DRAFT" in resolve and "--neutral-superseded" in resolve
    warn = by_name["Preserve automatic QA target resolution HOLD"]
    assert warn["if"] == ("always() && github.event_name == 'workflow_run' && "
                          "steps.target.outcome == 'failure'")
    assert "QA_AUTOMATIC_TARGET_HOLD" in warn["run"] and "can_execute=false" in warn["run"]


def test_release_admission_isolated_only_for_automatic_runs_and_never_admits():
    workflow = yaml.load(REL.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    admit = workflow["jobs"]["admit-release"]
    assert "continue-on-error" not in admit
    target = next(s for s in admit["steps"] if s.get("id") == "target")
    assert target["continue-on-error"] == AUTO
    # applicable=false is written before any refusal can exit.
    first = [line for line in target["run"].splitlines() if line.strip()][1]
    assert first.strip() == 'echo "applicable=false" >> "$GITHUB_OUTPUT"'
    lines = [line.strip() for line in target["run"].splitlines() if line.strip()]
    assert lines[-1] == 'echo "applicable=true" >> "$GITHUB_OUTPUT"'
    gate = workflow["jobs"]["release"]["if"]
    assert "needs.admit-release.result == 'success'" in gate
    assert "needs.admit-release.outputs.applicable == 'true'" in gate
    warn = next(s for s in admit["steps"] if s["name"] == "Preserve automatic Release target admission HOLD")
    assert "steps.target.outcome == 'failure'" in warn["if"]
    assert "RELEASE_AUTOMATIC_TARGET_HOLD" in warn["run"]


def test_release_publishing_job_is_not_isolated():
    workflow = yaml.load(REL.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    release = workflow["jobs"]["release"]
    assert "continue-on-error" not in release
    assert all("continue-on-error" not in json.dumps(s) for s in release["steps"])



def test_qa_read_token_is_minted_before_target_resolution_with_minimal_permissions():
    steps = _steps(QA, "qa")
    by_id = {s.get("id"): s for s in steps if "id" in s}
    read = by_id["qa_read"]
    target = by_id["target"]
    assert steps.index(read) < steps.index(target)
    assert read["continue-on-error"] == AUTO
    assert read["uses"].startswith("actions/create-github-app-token@")
    assert read["with"]["app-id"] == "${{ vars.WOW_QA_APP_ID }}"
    assert read["with"]["private-key"] == "${{ secrets.WOW_QA_APP_PRIVATE_KEY }}"
    permissions = {k: v for k, v in read["with"].items() if k.startswith("permission-")}
    assert permissions == {
        "permission-actions": "read",
        "permission-checks": "read",
        "permission-contents": "read",
        "permission-pull-requests": "read",
    }
    assert target["if"] == "${{ !contains(steps.*.outcome, 'failure') }}"
    warn = next(s for s in steps if s["name"] == "Preserve automatic QA read-token mint HOLD")
    assert warn["if"] == (
        "always() && github.event_name == 'workflow_run' && steps.qa_read.outcome == 'failure'"
    )
    assert "QA_READ_TOKEN_MINT_HOLD" in warn["run"] and "can_execute=false" in warn["run"]


def test_all_qa_evidence_reads_use_the_dedicated_read_token():
    steps = _steps(QA, "qa")
    by_id = {s.get("id"): s for s in steps if "id" in s}
    for step_id, env_name in (
        ("target", "GH_TOKEN"),
        ("readiness", "GH_TOKEN"),
        ("reuse", "GITHUB_TOKEN"),
        ("capture", "GITHUB_TOKEN"),
        ("recheck", "GITHUB_TOKEN"),
        ("reviewer_attest", "GITHUB_TOKEN"),
        ("reviewer_verify", "GITHUB_TOKEN"),
        ("decide", "GH_TOKEN"),
    ):
        assert by_id[step_id]["env"][env_name] == "${{ steps.qa_read.outputs.token }}", step_id
    publish = next(s for s in steps if s["name"] == "Publish exact-head check")
    assert publish["env"]["PR_READ_TOKEN"] == "${{ steps.qa_read.outputs.token }}"
    assert publish["env"]["GH_TOKEN"] == "${{ steps.app_token.outputs.token }}"



def test_source_review_reuse_preserves_typed_hold_reason_on_nonzero_exit():
    reuse = next(s for s in _steps(QA, "qa") if s.get("id") == "reuse")
    run = reuse["run"]
    assert "if summary=$(python .github/scripts/independent_source_review_receipt.py" in run
    assert "reuse_exit=$?" in run
    assert "SOURCE_REVIEW_REUSE_SUMMARY_MISSING" in run
    assert "SOURCE_REVIEW_REUSE_REASON_MISSING" in run
    assert '2>"$err"' in run
    assert "grep -Eo '(SOURCE_REVIEW|QA_WORKFLOW)_[A-Z0-9_]+'" in run
    assert "|| true)" in run
    assert '.reason // "SOURCE_REVIEW_REUSE_REASON_MISSING"' in run
    assert "SOURCE_REVIEW_REUSE_EXIT_STATUS_INVALID" in run
    assert 'echo "reason=$reason" >> "$GITHUB_OUTPUT"' in run
    assert "SOURCE_REVIEW_RECEIPT_REUSE_HOLD:$reason" in run
    assert "disposition=hold" in run


def test_publish_step_rechecks_live_state_immediately_before_the_post():
    """#2837: resolved open at 02:30:08, merged at 02:31:01, and the publish step
    stamped QA_REVIEW_EXECUTION_FAILED:recheck on the merged commit at 02:32:34.
    The step must re-prove live state after the deferral check and before the
    POST, and must stay fail-closed when that read is unavailable."""
    publish = next(s for s in _steps(QA, "qa") if s["name"] == "Publish exact-head check")
    assert publish["if"] == "always() && steps.target.outputs.pr_number != ''"
    assert "continue-on-error" not in publish
    env = publish["env"]
    assert env["PR_NUMBER"] == "${{ steps.target.outputs.pr_number }}"
    assert env["HEAD_SHA"] == "${{ steps.target.outputs.head_sha }}"
    run = publish["run"]
    # Live PR recheck uses the dedicated read-only QA App token, not the
    # checks-only publisher token or the rate-limited shared Actions token.
    assert env["GH_TOKEN"] == "${{ steps.app_token.outputs.token }}"
    assert env["PR_READ_TOKEN"] == "${{ steps.qa_read.outputs.token }}"
    assert 'GH_TOKEN="${PR_READ_TOKEN:-}" gh api' in run
    mint = next(s for s in _steps(QA, "qa") if s["name"] == "Mint checks-only App token")
    assert mint["with"]["permission-checks"] == "write"
    assert "permission-pull-requests" not in mint["with"]
    assert run.index("publish-gate") > run.index("QA deferred until exact-head")
    assert run.index("publish-gate") < run.index("check-runs")
    assert run.index("disposition // empty") < run.index("check-runs")
    # Neutral skips the POST and records the reason; an unreadable gate still
    # publishes the fail-closed decision rather than silently withholding it.
    assert "no QA check published" in run
    assert "QA_PUBLISH_GATE_UNAVAILABLE" in run
