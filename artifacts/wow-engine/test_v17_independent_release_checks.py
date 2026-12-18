"""Regression for #1550 Phase C: Independent QA and Release Authority exact-head checks.

Decision logic is exercised directly; the workflows' real Bash is executed against a
fake ``gh`` on PATH, so target resolution, evidence gathering, decision and the
check-run payload are tested end to end without any GitHub access.
"""
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from textwrap import dedent

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "artifacts/wow-engine/v17/independent_release_checks.py"
SOURCE_REVIEW_MODULE = ROOT / ".github/scripts/independent_source_review_receipt.py"
QA_WF = ROOT / ".github/workflows/wow-v17-independent-qa-check.yml"
REL_WF = ROOT / ".github/workflows/wow-v17-release-authority-check.yml"
HEALTH_WF = ROOT / ".github/workflows/wow-v17-engineering-auditor-code-health.yml"
REPO = "gregoryharper84-ship-it/WOW-Dashboard"
OWNER = "gregoryharper84-ship-it"
HEAD = "a" * 40
OLD = "b" * 40
QA_APP, REL_APP, GHA = "1002", "1003", 15368

spec = importlib.util.spec_from_file_location("independent_release_checks", MODULE)
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)
source_spec = importlib.util.spec_from_file_location("independent_source_review_receipt_for_qa", SOURCE_REVIEW_MODULE)
source_review = importlib.util.module_from_spec(source_spec)
assert source_spec and source_spec.loader
sys.modules[source_spec.name] = source_review
source_spec.loader.exec_module(source_review)


def source_review_evidence(
    files,
    *,
    author="wow-engineering[bot]",
    pr_number=7,
    producer_context=False,
    review_result=None,
):
    file_paths = sorted(files or ["artifacts/wow-engine/v17/fixture.py"])
    diff = [
        {
            "filename": path,
            "previous_filename": None,
            "status": "modified",
            "patch": "@@ -1 +1 @@\n-old\n+new",
            "additions": 1,
            "deletions": 1,
        }
        for path in file_paths
    ]
    diff_sha = source_review.canonical_diff(diff, expected_count=len(diff))[1]
    author_id = 285088163 if author == OWNER else 9001
    run = {
        "id": 12345,
        "run_attempt": 1,
        "name": source_review.WORKFLOW_NAME,
        "workflow_id": source_review.WORKFLOW_ID,
        "path": source_review.WORKFLOW_PATH,
        "event": "workflow_run",
        "head_branch": "main",
        "repository": REPO,
        "head_sha": OLD,
    }
    receipt = source_review.build_artifact(
        repository=REPO,
        pr={
            "number": pr_number,
            "state": "open",
            "draft": False,
            "merged_at": None,
            "changed_files": len(diff),
            "user": {"id": author_id, "login": author},
            "head": {"sha": HEAD, "ref": "fix/issue-1830", "repo": {"full_name": REPO}},
            "base": {"ref": "main", "sha": OLD, "repo": {"full_name": REPO}},
        },
        files=diff,
        commit={
            "sha": HEAD,
            "commit": {"tree": {"sha": "d" * 40}, "message": "Fixture review"},
            "parents": [{"sha": "e" * 40}],
            "author": {"login": "copilot-swe-agent"},
            "committer": {"login": "copilot-swe-agent"},
        },
        review_result=review_result or {
            "decision": "PASS",
            "summary": "Reviewed all changed files.",
            "reviewed_head_sha": HEAD,
            "reviewed_diff_sha256": diff_sha,
            "reviewed_files": file_paths,
            "assessment": {
                "source_review": "PASS",
                "security_review": "PASS",
                "probability_integrity_review": "PASS",
            },
            "findings": [],
        },
        run=run,
        now=datetime.now(timezone.utc),
    )
    source_run = run if producer_context else {
        **run,
        "workflow_id": source_review.WORKFLOW_ID,
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "status": "completed",
        "conclusion": "success",
    }
    return {"artifact_id": 99, "artifact": receipt, "run": source_run}


def run_(name, conclusion="success", head=HEAD, app=GHA, at="2026-10-09T03:00:00Z", rid=1):
    return {"id": rid, "name": name, "head_sha": head, "status": "completed", "conclusion": conclusion,
            "app_id": app, "completed_at": at}


def evidence(files=("artifacts/wow-engine/v17/x.py",), author="wow-engineering[bot]", **over):
    ev = {
        "repository": REPO, "pr_number": 7, "expected_head_sha": HEAD, "evidence_errors": [],
        "owner_login": OWNER,
        "pr": {"number": 7, "body": "Incident: #2136", "state": "open", "draft": False, "merged": False, "head_sha": HEAD, "head_repo": REPO,
               "head_ref": "fix/issue-1830", "base_ref": "main", "author": author,
               "author_id": 285088163 if author == OWNER else 9001, "changed_files": len(files),
               "body": "Incident: #2136\nParent: #1688"},
        "files": list(files),
        "file_changes": [{"filename": path, "status": "modified", "additions": 3, "deletions": 0}
                         for path in files],
        "source_review_paths": list(files),
        "source_review": source_review_evidence(files, author=author),
        "qa_review_policy": {
            "mode": "independent",
            "target": {"pr_number": 7, "head_sha": HEAD, "head_ref": "fix/issue-1830"},
            "canary_scope": None,
            "source": {"run_id": "12345", "run_attempt": 1},
        },
        "independent_review_active": True,
        "current_review_active": False,
        "check_runs": [run_(n, rid=i) for i, n in enumerate(m.QA_EVIDENCE_CHECKS)],
        "reviews": [],
    }
    for key, value in over.items():
        if key in ev["pr"]:
            ev["pr"][key] = value
        else:
            ev[key] = value
    return ev


# A trust-root change must carry a changed test file, so the fixture pair is the
# protected workflow plus the negative test that covers it.
NEGATIVE_TEST_FILE = "artifacts/wow-engine/v17/test_trust_root_negative_contract.py"
TRUST_ROOT_FILES = (
    ".github/workflows/wow-v17-claude-engineering-worker.yml",
    NEGATIVE_TEST_FILE,
)


# --- QA decisions --------------------------------------------------------------------


def test_canonical_incident_required_by_native_qa_and_release():
    ev = evidence()
    assert m.qa_findings(ev) == []
    ev["pr"]["body"] = "Parent: #1688\nReference #2136"
    assert "QA_CANONICAL_INCIDENT_MISSING_OR_AMBIGUOUS" in m.qa_findings(ev)
    ev["pr"]["body"] = "Incident: #2136\nIncident: #2162"
    assert "QA_CANONICAL_INCIDENT_MISSING_OR_AMBIGUOUS" in m.qa_findings(ev)
    ev["pr"]["body"] = "Incident: #2136"
    assert m.qa_findings(ev) == []


def test_canonical_incident_exact_field_parser():
    assert m._canonical_incident_present("Incident: #2136\nParent: #1688")
    assert m._canonical_incident_present("Incident: 2136  ")
    for body in (None, "", "See #2136", "Parent: #2136",
                 "Incident: #0", "Incident: #2136\nIncident: #2136",
                 "prefix Incident: #2136", "  Incident: 2136  "):
        assert not m._canonical_incident_present(body)


def test_ordinary_pr_with_complete_exact_head_evidence_passes():
    assert m.qa_findings(evidence()) == []


def test_v4_legacy_qa_does_not_require_retired_trusted_gate():
    ev = evidence(independent_review_active=False, source_review=None)
    ev["qa_review_policy"]["mode"] = "legacy"
    ev["check_runs"] = [r for r in ev["check_runs"] if r["name"] != m.TRUSTED_GOVERNANCE_CHECK]
    assert m.qa_findings(ev) == []
    with_qa(ev)
    assert m.release_findings(ev, qa_app_id=QA_APP, release_app_id=REL_APP) == []


def test_inactive_legacy_trust_root_bootstrap_does_not_wait_for_its_own_receipt():
    ev = evidence(
        files=TRUST_ROOT_FILES,
        independent_review_active=False,
        source_review=None,
    )
    ev["qa_review_policy"]["mode"] = "legacy"
    ev["reviews"] = [{
        "user": OWNER,
        "state": "APPROVED",
        "commit_id": HEAD,
        "submitted_at": "2026-10-09T02:00:00Z",
    }]
    ev["check_runs"] = [r for r in ev["check_runs"] if r["name"] != m.TRUSTED_GOVERNANCE_CHECK]
    assert m.qa_findings(ev) == []


def test_capture_build_producer_context_reaches_local_qa_decision():
    review = source_review_evidence(
        ["artifacts/wow-engine/v17/x.py"],
        producer_context=True,
    )
    ev = evidence(source_review=review)
    ev["source_review"]["producer_context"] = True

    assert m.qa_findings(ev) == []

    ev["source_review"].pop("producer_context")
    assert any(
        finding.startswith("QA_INDEPENDENT_SOURCE_REVIEW_INVALID:SOURCE_REVIEW_WORKFLOW_RUN_UNTRUSTED")
        for finding in m.qa_findings(ev)
    )


def test_rejected_review_receipt_supersedes_prior_pass_for_same_head():
    files = ["artifacts/wow-engine/v17/x.py"]
    diff_sha = source_review.canonical_diff([{
        "filename": files[0],
        "previous_filename": None,
        "status": "modified",
        "patch": "@@ -1 +1 @@\n-old\n+new",
        "additions": 1,
        "deletions": 1,
    }], expected_count=1)[1]
    rejected = source_review_evidence(
        files,
        producer_context=True,
        review_result={
            "decision": "REJECT",
            "summary": "A blocking security defect is present.",
            "reviewed_head_sha": HEAD,
            "reviewed_diff_sha256": diff_sha,
            "reviewed_files": files,
            "assessment": {
                "source_review": "FAIL",
                "security_review": "FAIL",
                "probability_integrity_review": "PASS",
            },
            "findings": [{
                "severity": "high",
                "file": files[0],
                "detail": "Unsafe trust boundary.",
                "evidence": "The handler accepts untrusted authority.",
            }],
        },
    )
    ev = evidence(source_review=rejected)
    ev["source_review"]["producer_context"] = True

    assert "QA_INDEPENDENT_SOURCE_REVIEW_REJECTED" in m.qa_findings(ev)


def test_release_rejects_legacy_qa_after_global_activation_changes():
    ev = evidence(
        independent_review_active=False,
        source_review=None,
        current_review_active=True,
    )
    ev["qa_review_policy"]["mode"] = "legacy"
    ev["check_runs"].append(run_(m.TRUSTED_GOVERNANCE_CHECK, rid=901))
    with_qa(ev)
    findings = m.release_findings(ev, qa_app_id=QA_APP, release_app_id=REL_APP)
    assert "RELEASE_QA_REVIEW_POLICY_LEGACY_AFTER_ACTIVATION" in findings


def test_release_preserves_independent_qa_mode_after_global_activation_turns_off():
    ev = evidence(independent_review_active=True, current_review_active=False)
    ev["check_runs"].append(run_(m.TRUSTED_GOVERNANCE_CHECK, rid=902))
    with_qa(ev)
    assert "RELEASE_QA_INDEPENDENT_SOURCE_REVIEW_MISSING" not in m.release_findings(
        ev, qa_app_id=QA_APP, release_app_id=REL_APP,
    )
    ev["source_review"] = None
    findings = m.release_findings(ev, qa_app_id=QA_APP, release_app_id=REL_APP)
    assert "RELEASE_QA_INDEPENDENT_SOURCE_REVIEW_MISSING" in findings


def test_canary_policy_is_single_sha_scoped_and_rejects_trust_roots():
    ev = evidence()
    ev["qa_review_policy"].update(
        mode="canary",
        canary_scope={"pr_number": 7, "head_sha": HEAD},
    )
    assert m.qa_findings(ev) == []
    ev["qa_review_policy"]["canary_scope"]["head_sha"] = OLD
    assert "QA_REVIEW_CANARY_SCOPE_MISMATCH" in m.qa_findings(ev)
    ev = evidence(files=TRUST_ROOT_FILES)
    ev["qa_review_policy"].update(
        mode="canary",
        canary_scope={"pr_number": 7, "head_sha": HEAD},
    )
    assert "QA_REVIEW_CANARY_TRUST_ROOT" in m.qa_findings(ev)


@pytest.mark.parametrize("name", m.QA_EVIDENCE_CHECKS)
def test_each_missing_or_failed_evidence_check_holds(name):
    ev = evidence()
    ev["check_runs"] = [r for r in ev["check_runs"] if r["name"] != name]
    assert f"QA_EVIDENCE_MISSING:{name}" in m.qa_findings(ev)
    ev["check_runs"].append(run_(name, "failure", rid=99))
    assert f"QA_EVIDENCE_FAILED:{name}" in m.qa_findings(ev)


def test_same_named_check_from_another_app_is_ignored():
    ev = evidence()
    name = m.TRUSTED_GOVERNANCE_CHECK
    ev["check_runs"].append(run_(name, app=424242, rid=50))
    assert m.qa_findings(ev) == []


def test_evidence_at_another_commit_does_not_count():
    ev = evidence()
    ev["check_runs"] = [dict(r, head_sha=OLD) for r in ev["check_runs"]]
    assert all(f"QA_EVIDENCE_MISSING:{n}" in m.qa_findings(ev) for n in m.QA_EVIDENCE_CHECKS)


def test_latest_run_wins_for_reruns():
    name = "WOW governed probability backend"
    ev = evidence()
    ev["check_runs"].append(run_(name, "failure", at="2026-10-09T04:00:00Z", rid=200))
    assert f"QA_EVIDENCE_FAILED:{name}" in m.qa_findings(ev)


@pytest.mark.parametrize("over, code", [
    ({"head_sha": OLD}, "QA_HEAD_STALE"),
    ({"expected_head_sha": "not-a-sha"}, "QA_HEAD_INVALID"),
    ({"state": "closed"}, "QA_PR_NOT_OPEN"),
    ({"merged": True}, "QA_PR_NOT_OPEN"),
    ({"draft": True}, "QA_PR_DRAFT"),
    ({"base_ref": "dev"}, "QA_PR_BASE_NOT_MAIN"),
    ({"head_repo": "someone/fork"}, "QA_PR_HEAD_REPOSITORY_MISMATCH"),
    ({"files": []}, "QA_FILES_EMPTY"),
    ({"evidence_errors": ["CHECK_RUNS_UNREADABLE:403"]}, "QA_EVIDENCE_INCOMPLETE:CHECK_RUNS_UNREADABLE:403"),
])
def test_ineligible_or_unreadable_pr_holds(over, code):
    assert code in m.qa_findings(evidence(**over))


def test_trust_root_pr_needs_owner_approval_of_this_exact_head():
    ev = evidence(files=TRUST_ROOT_FILES)
    ev["check_runs"] = [r for r in ev["check_runs"] if r["name"] != m.TRUSTED_GOVERNANCE_CHECK]
    assert "QA_TRUST_ROOT_OWNER_APPROVAL_MISSING" in m.qa_findings(ev)
    ev["reviews"] = [{"user": OWNER, "state": "APPROVED", "commit_id": OLD, "submitted_at": "2026-10-09T01:00:00Z"}]
    assert "QA_TRUST_ROOT_OWNER_APPROVAL_MISSING" in m.qa_findings(ev)
    ev["reviews"].append({"user": OWNER, "state": "APPROVED", "commit_id": HEAD, "submitted_at": "2026-10-09T02:00:00Z"})
    assert m.qa_findings(ev) == []  # trust-root QA uses owner approval, not the governance receipt


def test_app_reproposal_of_owner_source_requires_independent_exact_head_review():
    ev = evidence(files=TRUST_ROOT_FILES, author="wow-engineering[bot]", reviews=[
        {"user": OWNER, "state": "APPROVED", "commit_id": HEAD,
         "submitted_at": "2026-10-09T02:00:00Z"},
    ])
    ev["source_review"] = None
    assert "QA_INDEPENDENT_SOURCE_REVIEW_MISSING" in m.qa_findings(ev)

    ev["source_review"] = source_review_evidence(
        TRUST_ROOT_FILES, author="wow-engineering[bot]")
    assert m.qa_findings(ev) == []


def test_later_owner_change_request_revokes_approval():
    ev = evidence(files=TRUST_ROOT_FILES, reviews=[
        {"user": OWNER, "state": "APPROVED", "commit_id": HEAD, "submitted_at": "2026-10-09T02:00:00Z"},
        {"user": OWNER, "state": "CHANGES_REQUESTED", "commit_id": HEAD, "submitted_at": "2026-10-09T03:00:00Z"}])
    assert "QA_TRUST_ROOT_OWNER_APPROVAL_MISSING" in m.qa_findings(ev)


def test_non_owner_approval_does_not_count_for_trust_roots():
    ev = evidence(files=TRUST_ROOT_FILES, reviews=[
        {"user": "wow-independent-qa[bot]", "state": "APPROVED", "commit_id": HEAD, "submitted_at": "2026-10-09T02:00:00Z"}])
    assert "QA_TRUST_ROOT_OWNER_APPROVAL_MISSING" in m.qa_findings(ev)


@pytest.mark.parametrize("path", [
    "artifacts/wow-engine/v17/independent_release_checks.py",   # QA cannot be weakened by an ordinary PR
    "artifacts/wow-engine/v17/agent_identity_policy.py",
    "artifacts/wow-engine/v17/engineering_provider_failover.py",
    "artifacts/wow-engine/v17/persistent_worker_safety.py",      # loaded via inline `from v17.` import
    ".agents/skills/wow-engineering-independent-review-agent/SKILL.md",
    ".agents/skills/brand-new-skill/SKILL.md",
    "artifacts/wow-engine/requirements.txt",
])
def test_governance_files_outside_github_are_trust_roots(path):
    ev = evidence(files=(path,))
    assert "QA_TRUST_ROOT_OWNER_APPROVAL_MISSING" in m.qa_findings(ev)


def test_ordinary_engine_code_stays_autonomous():
    ev = evidence(files=("artifacts/wow-engine/v17/nfl_ml_challenger_v2.py", "docs/wow/engineering/notes.md"))
    assert m.qa_findings(ev) == []


def test_owner_authored_trust_root_is_not_rejected_for_authorship():
    # No fake independent review: source-review validation remains separately active.
    ev = evidence(files=TRUST_ROOT_FILES, author=OWNER, reviews=[])
    assert "QA_TRUST_ROOT_OWNER_AUTHORED" not in m.qa_findings(ev)
    assert "QA_TRUST_ROOT_OWNER_APPROVAL_MISSING" not in m.qa_findings(ev)
    ev["expected_head_sha"] = OLD
    assert "QA_HEAD_STALE" in m.qa_findings(ev)


def test_non_owner_trust_root_still_needs_exact_head_owner_approval():
    ev = evidence(files=TRUST_ROOT_FILES, author="wow-engineering[bot]", reviews=[])
    assert "QA_TRUST_ROOT_OWNER_APPROVAL_MISSING" in m.qa_findings(ev)
    ev["reviews"] = [{"user": OWNER, "state": "APPROVED", "commit_id": OLD,
                      "submitted_at": "2026-10-09T02:00:00Z"}]
    assert "QA_TRUST_ROOT_OWNER_APPROVAL_MISSING" in m.qa_findings(ev)


# --- trust-root negative test -------------------------------------------------------


def test_trust_root_change_without_a_changed_test_file_holds():
    ev = evidence(files=(TRUST_ROOT_FILES[0],), author=OWNER, reviews=[])
    assert "QA_TRUST_ROOT_NEGATIVE_TEST_MISSING" in m.qa_findings(ev)
    # Adding the covering test is what satisfies it; ownership is not a substitute.
    assert m.qa_findings(evidence(files=TRUST_ROOT_FILES, author=OWNER, reviews=[])) == []


def test_trust_root_negative_test_must_add_a_line_and_not_be_removed():
    def file_changes(test_status="modified", test_additions=1):
        return [
            {"filename": TRUST_ROOT_FILES[0], "status": "modified", "additions": 4, "deletions": 1},
            {"filename": NEGATIVE_TEST_FILE, "status": test_status,
             "additions": test_additions, "deletions": 0 if test_additions else 5},
        ]

    assert m.qa_findings(evidence(files=TRUST_ROOT_FILES, author=OWNER, reviews=[],
                                  file_changes=file_changes())) == []
    # The removed case keeps a nonzero count so the status clause, not the
    # addition count, is what the assertion exercises.
    for changes in (file_changes(test_additions=0), file_changes(test_status="removed", test_additions=3)):
        ev = evidence(files=TRUST_ROOT_FILES, author=OWNER, reviews=[], file_changes=changes)
        assert "QA_TRUST_ROOT_NEGATIVE_TEST_INVALID" in m.qa_findings(ev)
        assert "QA_TRUST_ROOT_NEGATIVE_TEST_MISSING" not in m.qa_findings(ev)


def test_plural_tests_suffix_satisfies_the_negative_test_requirement():
    # deployment_gate_tests.py is collected via pyproject.toml python_files and
    # wow_rapid.py PYTEST_PATTERNS, so it is a real test file for this gate.
    plural = "artifacts/wow-engine/deployment_gate_tests.py"
    assert m.is_test_path(plural)
    ev = evidence(
        files=(TRUST_ROOT_FILES[0], plural), author=OWNER, reviews=[],
        file_changes=[
            {"filename": TRUST_ROOT_FILES[0], "status": "modified", "additions": 4, "deletions": 1},
            {"filename": plural, "status": "added", "additions": 5, "deletions": 0},
        ],
    )
    assert m.qa_findings(ev) == []


@pytest.mark.parametrize("status", [None, "", "queued"])
def test_trust_root_negative_test_requires_a_recognized_change_status(status):
    # An absent or unrecognized status cannot prove the test change is still a
    # non-removed change, so nonzero additions are not enough on their own.
    ev = evidence(
        files=TRUST_ROOT_FILES, author=OWNER, reviews=[],
        file_changes=[
            {"filename": TRUST_ROOT_FILES[0], "status": "modified", "additions": 4, "deletions": 1},
            {"filename": NEGATIVE_TEST_FILE, "status": status, "additions": 3, "deletions": 0},
        ],
    )
    findings = m.qa_findings(ev)
    assert "QA_TRUST_ROOT_NEGATIVE_TEST_INVALID" in findings
    assert "QA_TRUST_ROOT_NEGATIVE_TEST_MISSING" not in findings


def test_trust_root_negative_test_evidence_is_never_assumed():
    ev = evidence(files=TRUST_ROOT_FILES, author=OWNER, reviews=[])
    ev.pop("file_changes")
    assert "QA_TRUST_ROOT_NEGATIVE_TEST_INVALID" in m.qa_findings(ev)
    ev["file_changes"] = [{"filename": NEGATIVE_TEST_FILE, "status": "modified",
                           "additions": "3", "deletions": 0}]
    assert "QA_TRUST_ROOT_NEGATIVE_TEST_INVALID" in m.qa_findings(ev)


def test_ordinary_code_needs_no_negative_test():
    assert m.qa_findings(evidence(files=("artifacts/wow-engine/v17/nfl_ml_challenger_v2.py",))) == []


@pytest.mark.parametrize("path", [
    "artifacts/wow-engine/test_v17_x.py",
    "artifacts/wow-engine/v17/trust_root_test.py",
    # Plural _tests.py is collected by this repository's configured python_files.
    "artifacts/wow-engine/deployment_gate_tests.py",
    "artifacts/wow-engine/ncaaf_trust_tests.py",
    "web/src/panel.test.tsx",
    "web/src/panel.spec.js",
    ".github/scripts/tests/test_reviewer.py",
])
def test_test_file_convention_accepts_real_test_paths(path):
    assert m.is_test_path(path)


@pytest.mark.parametrize("path", [
    "artifacts/wow-engine/v17/contest.py",
    "artifacts/wow-engine/v17/testimony.py",
    # A test directory alone is support code, not a test case.
    "artifacts/wow-engine/tests/conftest.py",
    "artifacts/wow-engine/tests/helpers.py",
    "artifacts/wow-engine/v17/tests/fixtures.py",
    # A test_ prefix alone is not enough: the file must be test code.
    "artifacts/wow-engine/test_data.json",
    "artifacts/wow-engine/tests/fixtures.json",
    ".github/scripts/independent_source_review_receipt.py",
    "",
])
def test_test_file_convention_rejects_non_tests(path):
    assert not m.is_test_path(path)


def test_a_test_helper_or_conftest_does_not_satisfy_the_negative_test_requirement():
    # tests/conftest.py is support code, not a test case: added lines there never count.
    helper = "artifacts/wow-engine/tests/conftest.py"
    ev = evidence(
        files=(TRUST_ROOT_FILES[0], helper), author=OWNER, reviews=[],
        file_changes=[
            {"filename": TRUST_ROOT_FILES[0], "status": "modified", "additions": 4, "deletions": 1},
            {"filename": helper, "status": "added", "additions": 12, "deletions": 0},
        ],
    )
    assert "QA_TRUST_ROOT_NEGATIVE_TEST_MISSING" in m.qa_findings(ev)
    assert "QA_TRUST_ROOT_NEGATIVE_TEST_INVALID" not in m.qa_findings(ev)


def test_release_re_derives_the_trust_root_negative_test_requirement():
    ev = evidence(files=(TRUST_ROOT_FILES[0],), author=OWNER, reviews=[])
    with_qa(ev)
    findings = m.release_findings(ev, qa_app_id=QA_APP, release_app_id=REL_APP)
    assert "RELEASE_QA_TRUST_ROOT_NEGATIVE_TEST_MISSING" in findings
    assert m.decision("release", findings, ev)["conclusion"] == "failure"


# --- Release decisions --------------------------------------------------------------


def with_qa(ev, conclusion="success", app=QA_APP):
    ev["check_runs"].append(run_(m.QA_CHECK, conclusion, app=app, rid=300))
    return ev


def test_green_ci_and_trusted_gate_without_source_review_hold_qa_and_release():
    ev = evidence()
    ev["check_runs"].append(run_(m.TRUSTED_GOVERNANCE_CHECK, rid=400))
    ev["source_review"] = None
    assert "QA_INDEPENDENT_SOURCE_REVIEW_MISSING" in m.qa_findings(ev)

    with_qa(ev)
    findings = m.release_findings(ev, qa_app_id=QA_APP, release_app_id=REL_APP)
    assert "RELEASE_QA_INDEPENDENT_SOURCE_REVIEW_MISSING" in findings
    assert m.decision("release", findings, ev)["conclusion"] == "failure"


@pytest.mark.parametrize("mutation, expected", [
    (lambda proof: proof["artifact"]["target"].update(head_sha=OLD), "HEAD_MISMATCH"),
    (lambda proof: proof["artifact"]["review"].update(decision="REJECT"),
     "SOURCE_REVIEW_REJECTION_EVIDENCE_MISSING"),
    (lambda proof: proof["run"].update(event="pull_request_target"), "WORKFLOW_RUN_UNTRUSTED"),
])
def test_rejected_stale_or_untrusted_source_review_holds_release_even_with_qa_success(mutation, expected):
    ev = evidence()
    mutation(ev["source_review"])
    assert any(expected in finding for finding in m.qa_findings(ev))

    with_qa(ev)
    findings = m.release_findings(ev, qa_app_id=QA_APP, release_app_id=REL_APP)
    assert any("INDEPENDENT_SOURCE_REVIEW" in finding for finding in findings)
    assert m.decision("release", findings, ev)["conclusion"] == "failure"


def test_release_passes_only_on_qa_app_success_at_exact_head():
    assert m.release_findings(with_qa(evidence()), qa_app_id=QA_APP, release_app_id=REL_APP) == []


def test_pending_required_regression_is_only_classified_for_latest_trusted_exact_head_run():
    ev = evidence()
    active = run_(m.REQUIRED_REGRESSION_CHECKS[0], app=GHA, rid=900)
    active.update(status="in_progress", conclusion=None, created_at=datetime.now(timezone.utc).isoformat())
    ev["check_runs"].append(active)

    assert m.pending_required_regressions(ev) == [m.REQUIRED_REGRESSION_CHECKS[0]]

    completed = dict(active, id=901, status="completed", conclusion="success")
    ev["check_runs"].append(completed)
    assert m.pending_required_regressions(ev) == []

    foreign = dict(active, id=902, app_id=REL_APP)
    ev["check_runs"].append(foreign)
    assert m.pending_required_regressions(ev) == []

    stale = dict(active, id=903, head_sha=OLD)
    ev["check_runs"].append(stale)
    assert m.pending_required_regressions(ev) == []

    expired = dict(
        active,
        id=904,
        created_at=(datetime.now(timezone.utc) - m.MAX_NATIVE_RUN_AGE).isoformat(),
    )
    ev["check_runs"].append(expired)
    assert m.pending_required_regressions(ev) == []


@pytest.mark.parametrize("pr_changes", [
    {"head_sha": OLD},
    {"state": "closed"},
    {"merged": True},
    {"base_ref": "release"},
    {"head_repo": "fork/WOW-Dashboard"},
])
def test_pending_required_regression_never_defers_stale_or_closed_pr(pr_changes):
    ev = evidence()
    active = run_(m.REQUIRED_REGRESSION_CHECKS[0], app=GHA, rid=900)
    active.update(status="queued", conclusion=None)
    ev["check_runs"].append(active)
    ev["pr"].update(pr_changes)

    assert m.pending_required_regressions(ev) == []


def _native_verify_run(**overrides):
    run = {
        "id": 7001,
        "run_attempt": 1,
        "workflow_id": m.NATIVE_REGRESSION_WORKFLOW_ID,
        "path": m.NATIVE_REGRESSION_WORKFLOW_PATH,
        "event": "pull_request",
        "head_sha": HEAD,
        "head_branch": "fix/issue-1830",
        "status": "in_progress",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "pull_requests": [{
            "number": 7,
            "head": {"sha": HEAD, "ref": "fix/issue-1830"},
        }],
        "jobs": [{"name": "WOW required-three regression", "status": "queued"}],
    }
    run.update(overrides)
    return run


def test_missing_aggregate_defers_only_for_authentic_active_native_job():
    ev = evidence()
    ev["check_runs"] = [
        check for check in ev["check_runs"]
        if check["name"] != m.REQUIRED_REGRESSION_CHECKS[2]
    ]
    ev["native_workflow_runs"] = [_native_verify_run()]

    assert m.pending_required_regressions(ev) == ["WOW required-three regression"]


@pytest.mark.parametrize("run_changes", [
    {"workflow_id": 1},
    {"path": ".github/workflows/other.yml"},
    {"event": "workflow_dispatch"},
    {"head_sha": OLD},
    {"head_branch": "stale-branch"},
    {"repository": {"full_name": "fork/WOW-Dashboard"}},
    {"head_repository": {"full_name": "fork/WOW-Dashboard"}},
    {"pull_requests": [{"number": 8, "head": {"sha": HEAD, "ref": "fix/issue-1830"}}]},
    {"status": "completed"},
    {"created_at": "invalid"},
    {"jobs": [{"name": "unrelated job", "status": "in_progress"}]},
])
def test_missing_aggregate_does_not_defer_for_untrusted_or_unrelated_native_run(run_changes):
    ev = evidence()
    ev["check_runs"] = [
        check for check in ev["check_runs"]
        if check["name"] != m.REQUIRED_REGRESSION_CHECKS[2]
    ]
    ev["native_workflow_runs"] = [_native_verify_run(**run_changes)]

    assert m.pending_required_regressions(ev) == []


def test_missing_aggregate_does_not_defer_after_native_run_exceeds_pending_bound():
    ev = evidence()
    ev["check_runs"] = [
        check for check in ev["check_runs"]
        if check["name"] != m.REQUIRED_REGRESSION_CHECKS[2]
    ]
    expired = (datetime.now(timezone.utc) - m.MAX_NATIVE_RUN_AGE).isoformat()
    ev["native_workflow_runs"] = [_native_verify_run(created_at=expired)]

    assert m.pending_required_regressions(ev) == []


def _native_engine_verify_run(**overrides):
    """An authentic active ``wow-engine-verify`` run whose governed job is not
    created yet: GitHub only materializes the needs-gated aggregate afterwards."""
    run = {
        "id": 8001,
        "run_attempt": 1,
        "workflow_id": m.NATIVE_ENGINE_VERIFY_WORKFLOW_ID,
        "path": m.NATIVE_ENGINE_VERIFY_WORKFLOW_PATH,
        "event": "pull_request",
        "head_sha": HEAD,
        "head_branch": "fix/issue-1830",
        "status": "in_progress",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "pull_requests": [{
            "number": 7,
            "head": {"sha": HEAD, "ref": "fix/issue-1830"},
        }],
        "jobs": [
            {"name": "WOW governed backend shard / 0", "status": "in_progress"},
            {"name": "WOW Render and Action release contracts", "status": "queued"},
        ],
    }
    run.update(overrides)
    return run


def _evidence_without_governed_backend():
    ev = evidence()
    ev["check_runs"] = [
        check for check in ev["check_runs"]
        if check["name"] != m.GOVERNED_PROBABILITY_CHECK
    ]
    return ev


def test_fresh_head_defers_while_governed_backend_job_does_not_exist_yet():
    ev = _evidence_without_governed_backend()
    ev["native_workflow_runs"] = [_native_engine_verify_run()]

    # The absent check would otherwise be published as a visible HOLD finding...
    assert f"QA_EVIDENCE_MISSING:{m.GOVERNED_PROBABILITY_CHECK}" in m.qa_findings(ev)
    # ...but the active authentic workflow run proves that evidence is still coming,
    # so QA and Release defer silently at this head instead.
    assert m.pending_required_regressions(ev) == [m.GOVERNED_PROBABILITY_CHECK]


def test_governed_backend_deferral_ends_once_its_own_check_is_published():
    ev = evidence()   # includes a completed governed-backend check run
    ev["native_workflow_runs"] = [_native_engine_verify_run()]

    assert m.pending_required_regressions(ev) == []


def test_failed_governed_backend_is_never_deferred_as_pending():
    ev = _evidence_without_governed_backend()
    ev["check_runs"].append(run_(m.GOVERNED_PROBABILITY_CHECK, "failure", rid=950))
    ev["native_workflow_runs"] = [_native_engine_verify_run()]

    assert m.pending_required_regressions(ev) == []
    assert f"QA_EVIDENCE_FAILED:{m.GOVERNED_PROBABILITY_CHECK}" in m.qa_findings(ev)


@pytest.mark.parametrize("run_changes", [
    {"workflow_id": m.NATIVE_REGRESSION_WORKFLOW_ID},
    {"path": ".github/workflows/wow-verify.yml"},
    {"event": "workflow_dispatch"},
    {"head_sha": OLD},
    {"head_branch": "stale-branch"},
    {"repository": {"full_name": "fork/WOW-Dashboard"}},
    {"head_repository": {"full_name": "fork/WOW-Dashboard"}},
    {"pull_requests": [{"number": 8, "head": {"sha": HEAD, "ref": "fix/issue-1830"}}]},
    {"status": "completed"},
    {"created_at": "invalid"},
    {"created_at": (datetime.now(timezone.utc) - m.MAX_NATIVE_RUN_AGE).isoformat()},
])
def test_governed_backend_deferral_requires_an_authentic_recent_engine_verify_run(run_changes):
    ev = _evidence_without_governed_backend()
    ev["native_workflow_runs"] = [_native_engine_verify_run(**run_changes)]

    assert m.pending_required_regressions(ev) == []


def test_governed_backend_job_identity_is_pinned_to_the_engine_verify_workflow():
    assert m.GOVERNED_PROBABILITY_CHECK in m.REQUIRED_REGRESSION_CHECKS
    text = (ROOT / ".github/workflows/wow-engine-verify.yml").read_text()
    assert m.NATIVE_ENGINE_VERIFY_WORKFLOW_PATH == ".github/workflows/wow-engine-verify.yml"
    assert "governed-probability-backend:" in text
    assert f"name: {m.GOVERNED_PROBABILITY_CHECK}" in text


def test_native_evidence_collects_active_engine_verify_run_from_one_inventory_read():
    calls = []

    def fetch(path):
        calls.append(path)
        if "/jobs" in path:
            return 200, {"total_count": 1, "jobs": [
                {"name": "WOW governed backend shard / 0", "status": "in_progress"},
            ]}
        return 200, {"total_count": 2, "workflow_runs": [
            _native_verify_run(id=7001, status="completed"),
            _native_engine_verify_run(),
        ]}

    errors = []
    evidence_runs = m._native_workflow_evidence(
        REPO, {"number": 7, "head_ref": "fix/issue-1830"}, HEAD, fetch=fetch, errors=errors,
    )

    assert errors == []
    assert [run["id"] for run in evidence_runs] == [8001]
    assert sum("/actions/runs?" in path for path in calls) == 1


def test_qa_check_published_by_another_app_is_a_foreign_source():
    findings = m.release_findings(with_qa(evidence(), app=REL_APP), qa_app_id=QA_APP, release_app_id=REL_APP)
    assert "RELEASE_QA_FOREIGN_SOURCE" in findings and "RELEASE_QA_MISSING" in findings


def test_failed_qa_blocks_release():
    assert "RELEASE_QA_FAILED" in m.release_findings(with_qa(evidence(), "failure"), qa_app_id=QA_APP,
                                                     release_app_id=REL_APP)


@pytest.mark.parametrize("qa_id, rel_id, code", [
    (QA_APP, QA_APP, "RELEASE_IDENTITY_NOT_DISTINCT"),
    ("", REL_APP, "RELEASE_APP_IDENTITY_UNBOUND"),
    (QA_APP, "x", "RELEASE_APP_IDENTITY_UNBOUND"),
])
def test_release_identity_must_be_bound_and_distinct(qa_id, rel_id, code):
    assert code in m.release_findings(with_qa(evidence()), qa_app_id=qa_id, release_app_id=rel_id)


def test_release_independently_rederives_qa_conditions():
    ev = with_qa(evidence(head_sha=OLD))
    assert "RELEASE_QA_HEAD_STALE" in m.release_findings(ev, qa_app_id=QA_APP, release_app_id=REL_APP)


def test_decision_is_published_at_the_evaluated_sha_and_never_authorizes():
    ev = evidence(head_sha=OLD)   # PR moved on after the trigger
    out = m.decision("qa", m.qa_findings(ev), ev)
    assert out["head_sha"] == HEAD and out["conclusion"] == "failure"
    assert out["merge_or_release_authorized"] is False and out["can_execute"] is False
    ok = m.decision("release", [], evidence())
    assert ok["check_name"] == m.RELEASE_CHECK and ok["conclusion"] == "success" and "can_execute=false" in ok["summary"]


def _provider_advisory_evidence(*, source_review=None, author="wow-engineering[bot]"):
    ev = evidence(
        independent_review_active=False,
        source_review=source_review,
        author=author,
    )
    ev["qa_review_policy"]["mode"] = "provider_advisory"
    return ev


def test_provider_advisory_passes_without_source_review_artifact():
    ev = _provider_advisory_evidence(source_review=None)
    assert m.qa_findings(ev) == []
    with_qa(ev)
    assert m.release_findings(ev, qa_app_id=QA_APP, release_app_id=REL_APP) == []
    summary = m.decision("qa", [], ev)["summary"]
    assert "PROVIDER-ADVISORY DETERMINISTIC QA" in summary
    assert "no semantic review claimed" in summary


def test_provider_advisory_rejects_when_source_review_decision_is_reject():
    files = ["artifacts/wow-engine/v17/x.py"]
    diff_sha = source_review.canonical_diff([{
        "filename": files[0],
        "previous_filename": None,
        "status": "modified",
        "patch": "@@ -1 +1 @@\n-old\n+new",
        "additions": 1,
        "deletions": 1,
    }], expected_count=1)[1]
    rejected = source_review_evidence(
        files,
        author="wow-engineering[bot]",
        producer_context=True,
        review_result={
            "decision": "REJECT",
            "summary": "A blocking security defect is present.",
            "reviewed_head_sha": HEAD,
            "reviewed_diff_sha256": diff_sha,
            "reviewed_files": files,
            "assessment": {
                "source_review": "FAIL",
                "security_review": "FAIL",
                "probability_integrity_review": "PASS",
            },
            "findings": [{
                "severity": "high",
                "file": files[0],
                "detail": "Unsafe trust boundary.",
                "evidence": "The handler accepts untrusted authority.",
            }],
        },
    )
    ev = _provider_advisory_evidence(source_review=rejected)
    ev["source_review"]["producer_context"] = True
    assert "QA_INDEPENDENT_SOURCE_REVIEW_REJECTED" in m.qa_findings(ev)
    with_qa(ev)
    assert "RELEASE_QA_INDEPENDENT_SOURCE_REVIEW_REJECTED" in m.release_findings(
        ev, qa_app_id=QA_APP, release_app_id=REL_APP,
    )


def test_provider_advisory_pass_artifact_is_advisory_not_authority():
    review = source_review_evidence(
        ["artifacts/wow-engine/v17/x.py"],
        author="wow-engineering[bot]",
        producer_context=True,
    )
    ev = _provider_advisory_evidence(source_review=review)
    ev["source_review"]["producer_context"] = True
    assert m.qa_findings(ev) == []
    summary = m.decision("qa", [], ev)["summary"]
    assert "PROVIDER-ADVISORY QA" in summary
    assert "advisory source-review PASS" in summary
    assert "not an independent semantic-review authority" in summary
    out = m.decision("qa", [], ev)
    assert out["can_execute"] is False and out["merge_or_release_authorized"] is False


def test_provider_advisory_mode_conflict_when_mandatory_flag_true():
    ev = _provider_advisory_evidence(source_review=None)
    ev["independent_review_active"] = True
    assert "QA_REVIEW_POLICY_MODE_CONFLICT" in m.qa_findings(ev)


def test_provider_advisory_allowed_in_release_policy_set():
    assert "provider_advisory" in m.QA_REVIEW_POLICY_MODES
    ev = _provider_advisory_evidence(source_review=None)
    with_qa(ev)
    assert "RELEASE_QA_REVIEW_POLICY_INVALID" not in m.release_findings(
        ev, qa_app_id=QA_APP, release_app_id=REL_APP,
    )
    ev["qa_review_policy"]["mode"] = "not_a_mode"
    assert "RELEASE_QA_REVIEW_POLICY_INVALID" in m.release_findings(
        ev, qa_app_id=QA_APP, release_app_id=REL_APP,
    )


# --- target resolution and evidence gathering ---------------------------------------


class Fake:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, path):
        self.calls.append(path)
        return self.routes.get(path, (404, {"message": "Not Found"}))


def test_workflow_run_targets_use_each_prs_own_head_not_the_base():
    live = {
        "number": 7,
        "head": {"sha": HEAD, "ref": "fix/issue-1830", "repo": {"full_name": REPO}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
    }
    routes = {f"repos/{REPO}/pulls/7": (200, live)}
    prs = [
        {"number": 7, "head": {"sha": HEAD, "repo": {"id": 1, "name": "WOW-Dashboard",
             "url": "https://api.github.com/repos/" + REPO}},
         "base": {"ref": "main", "repo": {"id": 1, "name": "WOW-Dashboard",
             "url": "https://api.github.com/repos/" + REPO}}},
        {"number": 8, "head": {"sha": OLD}, "base": {"ref": "release"}},
        {"number": 9, "head": {"sha": "zz"}, "base": {"ref": "main"}},
    ]
    out = m.targets(REPO, workflow_run_prs=prs, fetch=Fake(routes))
    assert out["targets"] == [{"pr": 7, "head": HEAD, "head_ref": "fix/issue-1830"}]
    assert out["errors"] == ["TARGET_HEAD_INVALID:9"]



def test_duplicate_workflow_run_reuses_exact_head_qa_pass_without_live_pr_read():
    event_pr = [{
        "number": 7,
        "head": {"sha": HEAD, "repo": {"full_name": REPO}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
    }]
    check_path = f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"
    qa_pass = {
        "name": m.QA_CHECK,
        "head_sha": HEAD,
        "status": "completed",
        "conclusion": "success",
        "external_id": m.QA_CHECK_POLICY_VERSION,
        "app": {"id": int(QA_APP)},
    }
    routes = Fake({
        check_path: (200, {"total_count": 1, "check_runs": [qa_pass]}),
    })

    out = m.targets(
        REPO,
        workflow_run_prs=event_pr,
        neutral_superseded=True,
        qa_app_id=QA_APP,
        fetch=routes,
    )

    assert out == {
        "targets": [],
        "errors": [],
        "disposition": "neutral",
        "reason": "QA_SOURCE_EXACT_HEAD_ALREADY_PASSED",
    }
    assert routes.calls == [check_path]


def test_duplicate_workflow_run_does_not_reuse_another_apps_qa_named_check():
    event_pr = [{
        "number": 7,
        "head": {"sha": HEAD, "repo": {"full_name": REPO}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
    }]
    check_path = f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"
    pr_path = f"repos/{REPO}/pulls/7"
    wrong_app = {
        "name": m.QA_CHECK,
        "head_sha": HEAD,
        "status": "completed",
        "conclusion": "success",
        "app": {"id": int(REL_APP)},
    }
    live = {
        "number": 7,
        "head": {"sha": HEAD, "ref": "fix/issue-1830", "repo": {"full_name": REPO}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
    }
    routes = Fake({
        check_path: (200, {"total_count": 1, "check_runs": [wrong_app]}),
        pr_path: (200, live),
    })

    out = m.targets(
        REPO,
        workflow_run_prs=event_pr,
        neutral_superseded=True,
        qa_app_id=QA_APP,
        fetch=routes,
    )

    assert out["targets"] == [{"pr": 7, "head": HEAD, "head_ref": "fix/issue-1830"}]
    assert routes.calls == [check_path, pr_path]


def test_duplicate_workflow_run_does_not_reuse_legacy_qa_pass_without_policy_marker():
    event_pr = [{
        "number": 7,
        "head": {"sha": HEAD, "repo": {"full_name": REPO}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
    }]
    check_path = f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"
    pr_path = f"repos/{REPO}/pulls/7"
    legacy_pass = {
        "name": m.QA_CHECK,
        "head_sha": HEAD,
        "status": "completed",
        "conclusion": "success",
        "app": {"id": int(QA_APP)},
    }
    live = {
        "number": 7,
        "head": {"sha": HEAD, "ref": "fix/issue-1830", "repo": {"full_name": REPO}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
    }
    routes = Fake({
        check_path: (200, {"total_count": 1, "check_runs": [legacy_pass]}),
        pr_path: (200, live),
    })

    out = m.targets(
        REPO,
        workflow_run_prs=event_pr,
        neutral_superseded=True,
        qa_app_id=QA_APP,
        fetch=routes,
    )

    assert out["targets"] == [{"pr": 7, "head": HEAD, "head_ref": "fix/issue-1830"}]
    assert routes.calls == [check_path, pr_path]

def test_workflow_run_target_holds_when_live_pr_is_stale_or_foreign():
    event_pr = [{"number": 7, "head": {"sha": HEAD}, "base": {"ref": "main"}}]
    stale = {"number": 7, "head": {"sha": OLD, "repo": {"full_name": REPO}},
             "base": {"ref": "main", "repo": {"full_name": REPO}}}
    assert m.targets(
        REPO, workflow_run_prs=event_pr,
        fetch=Fake({f"repos/{REPO}/pulls/7": (200, stale)}),
    )["errors"] == ["TARGET_PR_IDENTITY_MISMATCH:7"]
    foreign = {"number": 7, "head": {"sha": HEAD, "repo": {"full_name": "fork/WOW-Dashboard"}},
               "base": {"ref": "main", "repo": {"full_name": REPO}}}
    assert m.targets(
        REPO, workflow_run_prs=event_pr,
        fetch=Fake({f"repos/{REPO}/pulls/7": (200, foreign)}),
    )["errors"] == ["TARGET_PR_IDENTITY_MISMATCH:7"]


@pytest.mark.parametrize(("state", "current_head"), [
    ("open", OLD),   # Real #2426 callback: SHA advanced between event and QA.
    ("closed", HEAD),
])
def test_qa_source_superseded_is_neutral_only_for_verified_workflow_run(state, current_head):
    event_pr = [{"number": 7, "head": {"sha": HEAD}, "base": {"ref": "main"}}]
    live = {"number": 7, "state": state, "draft": False, "merged_at": None,
            "head": {"sha": current_head, "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}}}
    routes = Fake({f"repos/{REPO}/pulls/7": (200, live)})
    strict = m.targets(REPO, workflow_run_prs=event_pr, fetch=routes)
    if current_head != HEAD:
        assert strict["errors"] == ["TARGET_PR_IDENTITY_MISMATCH:7"]
    neutral = m.targets(
        REPO, workflow_run_prs=event_pr, neutral_superseded=True, fetch=routes,
    )
    assert neutral == {
        "targets": [], "errors": [], "disposition": "neutral",
        "reason": "QA_SOURCE_PR_HEAD_SUPERSEDED",
    }


def test_qa_draft_at_exact_event_head_is_neutral_only_for_verified_workflow_run():
    """Mirrors Release --neutral-if-draft-target (2026-11-20: draft #2738 caused
    21 of 27 failing qa jobs on main e9d7b057, which then blocked Render's
    native checksPass auto-deploy, itself retired 2026-11-25)."""
    event_pr = [{"number": 7, "head": {"sha": HEAD}, "base": {"ref": "main"}}]
    live = {"number": 7, "state": "open", "draft": True, "merged_at": None,
            "head": {"sha": HEAD, "ref": "draft/x", "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}}}
    routes = Fake({f"repos/{REPO}/pulls/7": (200, live)})
    assert m.targets(REPO, workflow_run_prs=event_pr, neutral_superseded=True, fetch=routes) == {
        "targets": [], "errors": [], "disposition": "neutral", "reason": "QA_SOURCE_PR_DRAFT",
    }
    # Without the automatic-callback flag the draft is still evaluated (QA_PR_DRAFT HOLD).
    strict = m.targets(REPO, workflow_run_prs=event_pr, fetch=routes)
    assert strict["targets"] == [{"pr": 7, "head": HEAD, "head_ref": "draft/x"}]
    # Manual dispatch is state-gated once the caller opts in.
    assert m.targets(REPO, pr="7", neutral_superseded=True, fetch=routes) == {
        "targets": [], "errors": [], "disposition": "neutral", "reason": "QA_SOURCE_PR_DRAFT",
    }
    # The strict library default is unchanged.
    assert m.targets(REPO, pr="7", fetch=routes)["targets"] == [
        {"pr": 7, "head": HEAD, "head_ref": "draft/x"}]
    # Multi-PR events stay strict.
    two = event_pr + [{"number": 8, "head": {"sha": OLD}, "base": {"ref": "main"}}]
    multi = m.targets(REPO, workflow_run_prs=two, neutral_superseded=True,
                      fetch=Fake({f"repos/{REPO}/pulls/7": (200, live),
                                  f"repos/{REPO}/pulls/8": (404, {})}))
    assert multi.get("disposition") != "neutral"


@pytest.mark.parametrize("merged_at", [None, "2026-11-22T22:46:39Z"])
def test_closed_dispatch_target_is_neutral_and_never_a_dead_head_check(merged_at):
    """#2535: a closed/merged exact head can never pass, so the dispatch path must
    resolve it as a neutral non-target (no check published), exactly as the
    automatic callback does. QA_PR_NOT_OPEN remains the decision-time finding for
    a PR that closes after resolution."""
    live = {"number": 7, "state": "closed", "draft": False, "merged_at": merged_at,
            "head": {"sha": HEAD, "ref": "fix/issue-1830", "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}}}
    routes = Fake({f"repos/{REPO}/pulls/7": (200, live)})
    assert m.targets(REPO, pr="7", neutral_superseded=True, fetch=routes) == {
        "targets": [], "errors": [], "disposition": "neutral", "reason": "QA_SOURCE_PR_CLOSED",
    }
    # The strict default still resolves the same PR, and decision-time evidence
    # for a close after resolution is untouched.
    assert m.targets(REPO, pr="7", fetch=routes)["targets"] == [
        {"pr": 7, "head": HEAD, "head_ref": "fix/issue-1830"}]
    assert "QA_PR_NOT_OPEN" in m.qa_findings(evidence(state="closed"))


@pytest.mark.parametrize("change", [
    {"head": {"sha": HEAD, "repo": {"full_name": "foreign/WOW-Dashboard"}}},
    {"base": {"ref": "release", "repo": {"full_name": REPO}}},
])
def test_dispatch_state_gate_never_masks_foreign_or_off_base_identity(change):
    live = {"number": 7, "state": "closed", "draft": True, "merged_at": None,
            "head": {"sha": HEAD, "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}}, **change}
    out = m.targets(REPO, pr="7", neutral_superseded=True,
                    fetch=Fake({f"repos/{REPO}/pulls/7": (200, live)}))
    assert out.get("disposition") != "neutral"
    assert out["errors"] == ["TARGET_PR_IDENTITY_MISMATCH"]


def _gate_live(*, state="open", draft=False, merged_at=None, sha=HEAD,
               repo_full_name=REPO, base_ref="main", number=7):
    return {"number": number, "state": state, "draft": draft, "merged_at": merged_at,
            "head": {"sha": sha, "ref": "fix/qa-state-gate", "repo": {"full_name": repo_full_name}},
            "base": {"ref": base_ref, "repo": {"full_name": REPO}}}


@pytest.mark.parametrize(("live", "reason"), [
    # Merged during the review window (#2837 at 02:31:01, published at 02:32:34).
    (_gate_live(state="closed", merged_at="2026-12-04T02:31:01Z"), "QA_SOURCE_PR_CLOSED"),
    (_gate_live(state="closed"), "QA_SOURCE_PR_CLOSED"),
    (_gate_live(draft=True), "QA_SOURCE_PR_DRAFT"),
    (_gate_live(sha=OLD), "QA_SOURCE_PR_HEAD_SUPERSEDED"),
])
def test_publish_gate_neutralizes_a_target_that_stopped_being_live(live, reason):
    """A target resolved while open can stop being a live head before the POST.
    The pre-POST gate resolves neutral so no HOLD (and no
    QA_REVIEW_EXECUTION_FAILED:recheck) is stamped on the dead head."""
    out = m.publish_gate(REPO, pr=7, head=HEAD, live=live)
    assert out == {"disposition": "neutral", "reason": reason}


def test_publish_gate_publishes_for_the_live_exact_head():
    out = m.publish_gate(REPO, pr=7, head=HEAD, live=_gate_live())
    assert out == {"disposition": "publish"}


@pytest.mark.parametrize("change", [
    {"repo_full_name": "foreign/WOW-Dashboard"},
    {"base_ref": "release"},
    {"number": 8},
])
def test_publish_gate_never_neutralizes_unproved_identity(change):
    """Foreign, off-base or renumbered identity is never a neutral shortcut: the
    fail-closed decision is still published."""
    out = m.publish_gate(REPO, pr=7, head=HEAD, live=_gate_live(**change))
    assert out == {"disposition": "publish"}


@pytest.mark.parametrize("live", [
    None,
    ["unexpected"],
    {"number": 7},
    {"number": 7, "state": "closed", "head": {"sha": "malformed"}},
])
def test_publish_gate_publishes_when_live_state_is_unproved(live):
    """Unreadable or unprovable state must never withhold the fail-closed HOLD."""
    assert m.publish_gate(REPO, pr=7, head=HEAD, live=live) == {"disposition": "publish"}


@pytest.mark.parametrize(("pr", "head"), [(0, HEAD), (-1, HEAD), (7, "abc"), (7, "Z" * 40)])
def test_publish_gate_ignores_malformed_input(pr, head):
    # A closed same-origin PR would neutralize, so this also pins validation order.
    live = _gate_live(state="closed")
    assert m.publish_gate(REPO, pr=pr, head=head, live=live) == {"disposition": "publish"}


def test_publish_step_withholds_the_check_when_the_pr_merged_during_review(fake_gh):
    """#2837 end to end: resolved open at 02:30:08, merged at 02:31:01, recheck
    relabelled as QA_REVIEW_EXECUTION_FAILED:recheck at 02:32:33. The publish
    step must re-prove live state, resolve neutral and post nothing."""
    runner = fake_gh / "runner"
    (runner / "decisions").mkdir(parents=True)
    live = {"number": 7, "state": "closed", "draft": False,
            "merged_at": "2026-12-04T02:31:01Z",
            "head": {"sha": HEAD, "ref": "fix/qa-state-gate", "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}}}
    (fake_gh / "routes.json").write_text(json.dumps({f"repos/{REPO}/pulls/7": [200, live]}))
    (runner / "wow-v17-qa-terminal-decision.json").write_text(json.dumps(
        m.decision("qa", ["QA_REVIEW_EXECUTION_FAILED:recheck"], evidence())))
    env = dict(os.environ, PATH=f"{fake_gh / 'bin'}:{os.environ['PATH']}",
               FAKE_GH_ROUTES=str(fake_gh / "routes.json"), FAKE_GH_LOG=str(fake_gh / "gh.log"),
               FAKE_GH_JSON_ONLY="1", FAKE_GH_GET_LOG=str(fake_gh / "get.log"),
               GITHUB_REPOSITORY=REPO, RUNNER_TEMP=str(runner),
               GITHUB_STEP_SUMMARY=str(fake_gh / "summary"), GH_TOKEN="qa-app-token",
               PR_READ_TOKEN="workflow-read-token",
               PR_NUMBER="7", HEAD_SHA=HEAD, DECIDE_OUTCOME="skipped", DECIDE_COUNT="")
    proc = subprocess.run(["bash", "-c", _step_script(QA_WF, "Publish exact-head check")],
                          cwd=ROOT, env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "::notice::QA_SOURCE_PR_CLOSED: no QA check published." in proc.stdout
    assert not (fake_gh / "gh.log").exists()
    reads = [json.loads(line) for line in (fake_gh / "get.log").read_text().splitlines()]
    assert [read["path"] for read in reads] == [f"repos/{REPO}/pulls/7"]
    assert reads[0]["token"] == "workflow-read-token"  # never the checks-only App token


def test_publish_step_still_publishes_for_a_live_exact_head(fake_gh):
    """The control for the gate above: nothing about an open exact head changes."""
    runner = fake_gh / "runner"
    (runner / "decisions").mkdir(parents=True)
    live = {"number": 7, "state": "open", "draft": False, "merged_at": None,
            "head": {"sha": HEAD, "ref": "fix/qa-state-gate", "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}}}
    (fake_gh / "routes.json").write_text(json.dumps({f"repos/{REPO}/pulls/7": [200, live]}))
    (runner / "wow-v17-qa-terminal-decision.json").write_text(json.dumps(
        m.decision("qa", ["QA_REVIEW_EXECUTION_FAILED:recheck"], evidence())))
    env = dict(os.environ, PATH=f"{fake_gh / 'bin'}:{os.environ['PATH']}",
               FAKE_GH_ROUTES=str(fake_gh / "routes.json"), FAKE_GH_LOG=str(fake_gh / "gh.log"),
               FAKE_GH_JSON_ONLY="1", FAKE_GH_GET_LOG=str(fake_gh / "get.log"),
               GITHUB_REPOSITORY=REPO, RUNNER_TEMP=str(runner),
               GITHUB_STEP_SUMMARY=str(fake_gh / "summary"), GH_TOKEN="qa-app-token",
               PR_READ_TOKEN="workflow-read-token",
               PR_NUMBER="7", HEAD_SHA=HEAD, DECIDE_OUTCOME="skipped", DECIDE_COUNT="")
    proc = subprocess.run(["bash", "-c", _step_script(QA_WF, "Publish exact-head check")],
                          cwd=ROOT, env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    posted = [json.loads(line) for line in (fake_gh / "gh.log").read_text().splitlines()]
    assert len(posted) == 1
    assert posted[0]["payload"]["conclusion"] == "failure"
    assert posted[0]["payload"]["external_id"] == m.QA_CHECK_POLICY_VERSION
    reads = [json.loads(line) for line in (fake_gh / "get.log").read_text().splitlines()]
    assert reads[0]["path"] == f"repos/{REPO}/pulls/7"
    assert reads[0]["token"] == "workflow-read-token"


@pytest.mark.parametrize("change", [
    {"head": {"sha": HEAD, "repo": {"full_name": "foreign/WOW-Dashboard"}}},
    {"base": {"ref": "development", "repo": {"full_name": REPO}}},
    {"merged_at": "2026-11-20T00:00:00Z"},
])
def test_qa_draft_rule_never_masks_foreign_or_invalid_identity(change):
    event_pr = [{"number": 7, "head": {"sha": HEAD}, "base": {"ref": "main"}}]
    live = {"number": 7, "state": "open", "draft": True, "merged_at": None,
            "head": {"sha": HEAD, "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}}, **change}
    out = m.targets(REPO, workflow_run_prs=event_pr, neutral_superseded=True,
                    fetch=Fake({f"repos/{REPO}/pulls/7": (200, live)}))
    assert out.get("reason") != "QA_SOURCE_PR_DRAFT"


@pytest.mark.parametrize(("field", "value"), [
    ("head.repo", {"full_name": "foreign/WOW-Dashboard"}),
    ("base.ref", "development"),
    ("head.sha", "malformed"),
    ("draft", True),
])
def test_qa_superseded_classifier_never_masks_invalid_current_identity(field, value):
    event_pr = [{"number": 7, "head": {"sha": HEAD}, "base": {"ref": "main"}}]
    live = {"number": 7, "state": "open", "draft": False, "merged_at": None,
            "head": {"sha": OLD, "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}}}
    if field == "draft":
        live["draft"] = value
    elif field.startswith("head."):
        live["head"][field.split(".")[1]] = value
    else:
        live["base"]["ref"] = value
    out = m.targets(REPO, workflow_run_prs=event_pr,
                    neutral_superseded=True,
                    fetch=Fake({f"repos/{REPO}/pulls/7": (200, live)}))
    assert out["errors"] == ["TARGET_PR_IDENTITY_MISMATCH:7"]
    assert out.get("disposition") != "neutral"


def test_qa_workflow_superseded_admission_skips_every_unconditional_downstream_step():
    workflow = yaml.load(QA_WF.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    steps = {step["name"]: step for step in workflow["jobs"]["qa"]["steps"]}
    assert "--neutral-superseded" in steps["Resolve one exact-head QA target"]["run"]
    assert "QA_SOURCE_PR_HEAD_SUPERSEDED" in steps["Resolve one exact-head QA target"]["run"]
    assert "--qa-app-id \"${QA_APP_ID:-}\"" in steps["Resolve one exact-head QA target"]["run"]
    assert steps["Mint least-privilege QA read token"]["id"] == "read_app"
    assert steps["Mint least-privilege QA read token"]["with"]["permission-actions"] == "read"
    assert steps["Resolve one exact-head QA target"]["env"]["GH_TOKEN"] == "${{ steps.read_app.outputs.token }}"
    assert steps["Enforce lifecycle change-class boundary on protected main"]["env"]["GH_TOKEN"] == "${{ steps.read_app.outputs.token }}"
    lifecycle = steps["Enforce lifecycle change-class boundary on protected main"]["run"]
    assert "github_pr_read_with_backoff.py" in lifecycle
    assert "pulls/$PR_NUMBER/files?per_page=100" in lifecycle
    assert "lifecycle-classify" in lifecycle
    assert "steps.lifecycle.outcome != 'failure'" in steps["Decide at exact head (read-only)"]["if"]
    assert "LIFECYCLE_OUTCOME" in steps["Preserve terminal QA decision for every resolved target"]["env"]
    for name in (
        "Select exact-head review policy",
        "Build immutable QA review-policy receipt",
        "Upload immutable QA review-policy receipt",
    ):
        # The empty-pr_number skip is unchanged; the added conjunct only makes
        # the step run less often (fail-fast under step-level isolation).
        assert steps[name]["if"] == (
            "steps.target.outputs.pr_number != '' && !contains(steps.*.outcome, 'failure')")
    # provider_advisory Decide must still run when optional inference steps fail,
    # so it uses an explicit hard-gate list instead of blanket step-failure contain.
    decide_if = " ".join(str(steps["Decide at exact head (read-only)"]["if"]).split())
    assert "steps.target.outputs.pr_number != ''" in decide_if
    assert "steps.policy.outputs.mode == 'provider_advisory'" in decide_if
    assert "!contains(steps.*.outcome, 'failure')" in decide_if
    readiness_if = " ".join(str(steps["Defer inference until exact-head regression evidence is ready"]["if"]).split())
    assert "steps.policy.outputs.review_active == 'true'" in readiness_if
    assert "steps.policy.outputs.advisory_review == 'true'" in readiness_if
    decide_run = steps["Decide at exact head (read-only)"]["run"]
    assert "QA_PROVIDER_ADVISORY_SOURCE_REVIEW_EVIDENCE_INCOMPLETE" in decide_run
    assert "local_receipt_without_artifact_id" in decide_run
    assert "post_inference_receipt_missing" in decide_run
    assert "SOURCE_REVIEW_RECEIPT_REUSE_HOLD" in decide_run
    assert "GITHUB_RUN_ID" not in decide_run.split("provider_advisory", 1)[1]
    assert "wow-v17-independent-source-review.json" in decide_run
    reuse = steps["Discover verified same-evidence prior source-review receipt"]
    reuse_if = " ".join(str(reuse["if"]).split())
    assert "steps.readiness.outputs.ready == 'true'" in reuse_if
    assert "--discover-reuse" in reuse["run"]
    assert "SOURCE_REVIEW_RECEIPT_REUSED" in reuse["run"]
    # Advisory inference requires successful preflight and capture before Gemini,
    # and only after same-evidence reuse discovery reports absence.
    capture_if = " ".join(str(steps["Capture complete exact-head source evidence"]["if"]).split())
    assert "steps.preflight.outcome == 'success'" in capture_if
    assert "steps.reuse.outputs.disposition == 'absent'" in capture_if
    review_if = " ".join(str(steps["Run isolated read-only Gemini semantic review"]["if"]).split())
    assert "steps.preflight.outcome == 'success'" in review_if
    assert "steps.capture.outcome == 'success'" in review_if
    assert "steps.reuse.outputs.disposition == 'absent'" in review_if
    upload_if = " ".join(str(steps["Upload short-lived exact-head review receipt"]["if"]).split())
    assert "steps.source_review.outcome == 'success'" in upload_if
    assert "steps.reuse.outputs.disposition == 'absent'" in upload_if
    terminal_run = steps["Preserve terminal QA decision for every resolved target"]["run"]
    assert "QA_PROVIDER_ADVISORY_DECIDE_OUTPUT_MISSING" in terminal_run
    assert "exit 1" not in terminal_run.split("QA_PROVIDER_ADVISORY_DECIDE_OUTPUT_MISSING", 1)[1].split(
        "QA_REVIEW_EXECUTION_FAILED", 1
    )[0]
    assert "reuse" in terminal_run
    # The original Release classifier already neutralizes a successful QA
    # job whose terminal outcome upload is deliberately skipped.
    assert steps["Upload terminal QA outcome"]["if"].startswith(
        "always() && steps.target.outputs.pr_number != ''"
    )



def test_qa_dispatch_is_state_gated_before_any_check_publish():
    workflow = yaml.load(QA_WF.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    steps = {step["name"]: step for step in workflow["jobs"]["qa"]["steps"]}
    run = steps["Resolve one exact-head QA target"]["run"]
    # One state-gated resolution serves both events, so no event path can
    # reach the tool without the gate.
    calls = [line for line in run.splitlines() if "targets --repo" in line]
    assert len(calls) == 1 and "--neutral-superseded" in calls[0]
    assert "${selector[@]}" in calls[0]
    # The neutral exit is event-independent and precedes the pinned-head match.
    assert 'if [ "$EVENT" = "workflow_run" ] && [ "$(jq -r' not in run
    assert run.index("disposition // empty") < run.index("QA_INPUT_HEAD_SHA_STALE")
    assert "QA_SOURCE_PR_CLOSED" in run


@pytest.mark.parametrize(("status", "body", "suffix"), [
    (403, {"message": "You have exceeded a secondary rate limit"}, "403:SECONDARY_RATE_LIMIT"),
    (403, {"message": "API rate limit exceeded"}, "403:RATE_LIMIT"),
    (403, {"message": "Resource not accessible by integration"}, "403:APP_PERMISSION_DENIED"),
    (403, {"message": "Bad credentials"}, "403:CREDENTIAL_REJECTED"),
    (403, {"message": "unclassified 403 secret=private-value"}, "403"),
    (429, {"message": "Rate limit reached"}, "429:RATE_LIMIT"),
    (404, {"message": "Not Found"}, "404"),
])
def test_qa_pr_unreadable_fails_closed_with_safe_http_classification(status, body, suffix):
    event_pr = [{"number": 7, "head": {"sha": HEAD}, "base": {"ref": "main"}}]
    routes = Fake({f"repos/{REPO}/pulls/7": (status, body)})
    out = m.targets(REPO, workflow_run_prs=event_pr,
                    neutral_superseded=True, fetch=routes)
    assert out == {"targets": [], "errors": [f"TARGET_PR_UNREADABLE:7:{suffix}"]}
    assert "private-value" not in str(out)
    dispatch = m.targets(REPO, pr="7", fetch=routes)
    assert dispatch == {"targets": [], "errors": [f"TARGET_PR_UNREADABLE:{suffix}"]}


def test_non_object_pr_read_fails_closed_instead_of_raising():
    """The read guard now precedes head/base extraction, so a 200 with a
    non-object body is unreadable rather than an AttributeError, and the state
    gate does not swallow that failure as a neutral non-target."""
    event_pr = [{"number": 7, "head": {"sha": HEAD}, "base": {"ref": "main"}}]
    routes = Fake({f"repos/{REPO}/pulls/7": (200, ["unexpected"])})
    assert m.targets(REPO, workflow_run_prs=event_pr, neutral_superseded=True,
                     fetch=routes) == {
        "targets": [], "errors": ["TARGET_PR_UNREADABLE:7:200"]}


def test_dispatch_target_is_validated_and_resolved():
    assert m.targets(REPO, pr="7;rm", fetch=Fake({}))["errors"] == ["TARGET_PR_INVALID"]
    live = {"number": 7, "head": {"sha": HEAD, "ref": "fix/issue-1830", "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}}}
    out = m.targets(REPO, pr="7", fetch=Fake({f"repos/{REPO}/pulls/7": (200, live)}))
    assert out == {"targets": [{"pr": 7, "head": HEAD, "head_ref": "fix/issue-1830"}], "errors": []}
    assert m.targets(REPO, pr="7", fetch=Fake({}))["errors"] == ["TARGET_PR_UNREADABLE:404"]


def test_sweep_skips_drafts_and_forks_and_is_bounded():
    pulls = [{"number": n, "draft": n == 2, "head": {"sha": HEAD, "repo": {"full_name": "x/fork" if n == 3 else REPO}}}
             for n in range(1, 40)]
    out = m.targets(REPO, fetch=Fake({f"repos/{REPO}/pulls?state=open&base=main&per_page=100": (200, pulls)}))
    numbers = [t["pr"] for t in out["targets"]]
    assert 2 not in numbers and 3 not in numbers and len(numbers) == m.MAX_TARGETS


def _gather_routes(files=None, runs=None, changed=None):
    files = files if files is not None else [{
        "filename": "artifacts/x.py",
        "status": "modified",
        "patch": "@@ -1 +1 @@\n-old\n+new",
        "additions": 1,
        "deletions": 1,
    }]
    runs = runs if runs is not None else [{"id": 1, "name": "n", "head_sha": HEAD, "status": "completed",
                                          "conclusion": "success", "app": {"id": GHA}}]
    return {
        f"repos/{REPO}": (200, {"owner": {"login": OWNER}}),
        f"repos/{REPO}/pulls/7": (200, {"number": 7, "body": "Incident: #2136", "state": "open", "draft": False, "merged": False, "head": {"sha": HEAD, "ref": "fix/issue-1830", "repo": {"full_name": REPO}},
                                        "base": {"ref": "main", "sha": OLD, "repo": {"full_name": REPO}}, "user": {"id": 9001, "login": "bot"},
                                        "changed_files": changed if changed is not None else len(files)}),
        f"repos/{REPO}/pulls/7/files?per_page=100&page=1": (200, files),
        f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1": (200, {"total_count": len(runs), "check_runs": runs}),
        f"repos/{REPO}/pulls/7/reviews?per_page=100&page=1": (200, []),
        f"repos/{REPO}/actions/runs?head_sha={HEAD}&event=pull_request&per_page=100&page=1":
            (200, {"total_count": 0, "workflow_runs": []}),
    }


def _source_review_resolver(**kwargs):
    return source_review_evidence(
        kwargs["expected_file_paths"],
        author="bot",
        pr_number=kwargs["pr_number"],
    )


@pytest.mark.parametrize(("operation", "previous", "must_hold"), [
    ("added", None, False),
    ("modified", None, False),
    ("changed", None, False),
    ("removed", None, True),
    ("renamed", "artifacts/wow-engine/learning/AGENT_TRAINING.md", True),
    ("copied", None, True),
    ("unchanged", None, True),
    ("modified", "artifacts/wow-engine/learning/AGENT_TRAINING.md", True),
])
def test_zero_credit_gather_rejects_disallowed_file_operations(operation, previous, must_hold):
    item = {"filename": "artifacts/wow-engine/learning/README.md", "status": operation}
    if previous is not None:
        item["previous_filename"] = previous
    qa_policy = {"mode": "zero_credit", "target": {
        "pr_number": 7, "head_sha": HEAD, "head_ref": "fix/issue-1830",
    }}
    ev = m.gather(
        REPO, 7, HEAD, fetch=Fake(_gather_routes(files=[item])),
        qa_review_policy=qa_policy, independent_review_active=False,
        zero_credit_enabled=True,
    )
    findings = m.qa_findings(ev)
    if must_hold:
        assert ev["zero_credit_disallowed_file_operations"]
        assert "QA_INDEPENDENT_SOURCE_REVIEW_MISSING" in findings
    else:
        assert ev["zero_credit_disallowed_file_operations"] == []
        assert "QA_INDEPENDENT_SOURCE_REVIEW_MISSING" not in findings


def test_provider_advisory_gather_tolerates_missing_source_review():
    def unavailable(**_kwargs):
        raise m._source_review_module.SourceReviewError(
            "SOURCE_REVIEW_ARTIFACT_MISSING"
        )

    qa_policy = {
        "mode": "provider_advisory",
        "target": {"pr_number": 7, "head_sha": HEAD, "head_ref": "fix/issue-1830"},
        "source": {"run_id": "12345", "run_attempt": 1},
    }
    ev = m.gather(
        REPO, 7, HEAD, fetch=Fake(_gather_routes()),
        qa_review_policy=qa_policy,
        independent_review_active=True,  # overridden by policy mode
        source_review_resolver=unavailable,
    )
    assert ev["independent_review_active"] is False
    assert ev["source_review"] is None
    assert not any(err.startswith("SOURCE_REVIEW_UNAVAILABLE:") for err in ev["evidence_errors"])
    assert "QA_INDEPENDENT_SOURCE_REVIEW_MISSING" not in m.qa_findings(ev)


def test_provider_advisory_gather_attaches_reject_when_policy_present():
    """Regression for a false Gemini REJECT on #3038: provider_advisory must
    still attach source_review when qa_review_policy is present so REJECT vetoes."""
    files = ["artifacts/x.py"]
    diff_sha = source_review.canonical_diff([{
        "filename": files[0],
        "previous_filename": None,
        "status": "modified",
        "patch": "@@ -1 +1 @@\n-old\n+new",
        "additions": 1,
        "deletions": 1,
    }], expected_count=1)[1]
    rejected = source_review_evidence(
        files,
        author="bot",
        producer_context=True,
        review_result={
            "decision": "REJECT",
            "summary": "A blocking security defect is present.",
            "reviewed_head_sha": HEAD,
            "reviewed_diff_sha256": diff_sha,
            "reviewed_files": files,
            "assessment": {
                "source_review": "FAIL",
                "security_review": "FAIL",
                "probability_integrity_review": "PASS",
            },
            "findings": [{
                "severity": "high",
                "file": files[0],
                "detail": "Unsafe trust boundary.",
                "evidence": "The handler accepts untrusted authority.",
            }],
        },
    )
    qa_policy = {
        "mode": "provider_advisory",
        "target": {"pr_number": 7, "head_sha": HEAD, "head_ref": "fix/issue-1830"},
        "source": {"run_id": "12345", "run_attempt": 1},
    }
    ev = m.gather(
        REPO, 7, HEAD, fetch=Fake(_gather_routes()),
        qa_review_policy=qa_policy,
        independent_review_active=True,
        source_review_data=rejected,
        source_review_producer_context=True,
    )
    assert ev["independent_review_active"] is False
    assert isinstance(ev["source_review"], dict)
    assert ev["source_review"]["artifact"]["review"]["decision"] == "REJECT"
    assert "QA_INDEPENDENT_SOURCE_REVIEW_REJECTED" in m.qa_findings(ev)


@pytest.mark.parametrize("reason", [
    "SOURCE_REVIEW_GITHUB_API_UNAVAILABLE",
    "SOURCE_REVIEW_GITHUB_TOKEN_MISSING",
])
def test_provider_advisory_gather_tolerates_unavailable_remote_resolve(reason):
    def unavailable(**_kwargs):
        raise m._source_review_module.SourceReviewError(reason)

    qa_policy = {
        "mode": "provider_advisory",
        "target": {"pr_number": 7, "head_sha": HEAD, "head_ref": "fix/issue-1830"},
        "source": {"run_id": "12345", "run_attempt": 1},
    }
    ev = m.gather(
        REPO, 7, HEAD, fetch=Fake(_gather_routes()),
        qa_review_policy=qa_policy,
        independent_review_active=True,
        source_review_resolver=unavailable,
    )
    assert ev["source_review"] is None
    assert not any(err.startswith("SOURCE_REVIEW_UNAVAILABLE:") for err in ev["evidence_errors"])
    assert "QA_INDEPENDENT_SOURCE_REVIEW_MISSING" not in m.qa_findings(ev)


@pytest.mark.parametrize("reason", [
    "SOURCE_REVIEW_ARTIFACT_DUPLICATE",
    "SOURCE_REVIEW_ARTIFACT_INVENTORY_LIMIT_EXCEEDED",
    "SOURCE_REVIEW_ARTIFACT_DOWNLOAD_FAILED",
    "SOURCE_REVIEW_ARTIFACT_CHECKSUM_MISMATCH",
    "SOURCE_REVIEW_ARTIFACT_PROVENANCE_MISMATCH",
    "SOURCE_REVIEW_DIFF_INVENTORY_MISMATCH",
])
def test_provider_advisory_gather_blocks_invalid_source_review_evidence(reason):
    def corrupt(**_kwargs):
        raise m._source_review_module.SourceReviewError(reason)

    qa_policy = {
        "mode": "provider_advisory",
        "target": {"pr_number": 7, "head_sha": HEAD, "head_ref": "fix/issue-1830"},
        "source": {"run_id": "12345", "run_attempt": 1},
    }
    ev = m.gather(
        REPO, 7, HEAD, fetch=Fake(_gather_routes()),
        qa_review_policy=qa_policy,
        independent_review_active=True,
        source_review_resolver=corrupt,
    )
    assert ev["independent_review_active"] is False
    assert ev["source_review"] is None
    assert f"SOURCE_REVIEW_UNAVAILABLE:{reason}" in ev["evidence_errors"]
    findings = m.qa_findings(ev)
    assert f"QA_EVIDENCE_INCOMPLETE:SOURCE_REVIEW_UNAVAILABLE:{reason}" in findings


def test_provider_advisory_duplicate_conflict_holds_through_qa_and_release():
    """Two live exact-head matches must HOLD even under provider_advisory."""
    def duplicate(**_kwargs):
        raise m._source_review_module.SourceReviewError("SOURCE_REVIEW_ARTIFACT_DUPLICATE")

    qa_policy = {
        "mode": "provider_advisory",
        "target": {"pr_number": 7, "head_sha": HEAD, "head_ref": "fix/issue-1830"},
        "source": {"run_id": "12345", "run_attempt": 1},
    }
    ev = m.gather(
        REPO, 7, HEAD, fetch=Fake(_gather_routes()),
        qa_review_policy=qa_policy,
        independent_review_active=True,
        source_review_resolver=duplicate,
    )
    assert "SOURCE_REVIEW_UNAVAILABLE:SOURCE_REVIEW_ARTIFACT_DUPLICATE" in ev["evidence_errors"]
    assert "QA_EVIDENCE_INCOMPLETE:SOURCE_REVIEW_UNAVAILABLE:SOURCE_REVIEW_ARTIFACT_DUPLICATE" in m.qa_findings(ev)
    with_qa(ev)
    assert (
        "RELEASE_QA_EVIDENCE_INCOMPLETE:SOURCE_REVIEW_UNAVAILABLE:SOURCE_REVIEW_ARTIFACT_DUPLICATE"
        in m.release_findings(ev, qa_app_id=QA_APP, release_app_id=REL_APP)
    )



def test_gather_reuses_prior_semantic_producer_not_current_decision_policy_run():
    """Release/gather must bind the original semantic producer, not the current QA run."""
    prior = source_review_evidence(["artifacts/x.py"], author="bot", producer_context=False)
    prior["run"] = {**prior["run"], "id": 47525625104, "run_attempt": 1}
    prior["artifact_id"] = 15935098370
    prior["artifact"]["source"]["run_id"] = "47525625104"

    def discover(**kwargs):
        assert kwargs.get("current_run_id") == 47525646373
        assert kwargs.get("base_sha") == OLD
        return {
            "disposition": "reuse",
            "reason": "SOURCE_REVIEW_RECEIPT_REUSED",
            "artifact_id": prior["artifact_id"],
            "artifact": prior["artifact"],
            "run": prior["run"],
            "semantic_producer": {
                "run_id": 47525625104,
                "run_attempt": 1,
                "source_artifact_id": 15935098370,
            },
            "evidence_identity": {"base_sha": OLD},
            "decision": "PASS",
            "matches": [],
        }

    qa_policy = {
        "mode": "provider_advisory",
        "target": {"pr_number": 7, "head_sha": HEAD, "head_ref": "fix/issue-1830"},
        "source": {"run_id": "47525646373", "run_attempt": 1},
    }
    # Monkeypatch discover onto the gather-loaded module.
    original = m._source_review_module.discover_same_evidence_source_review
    m._source_review_module.discover_same_evidence_source_review = discover
    try:
        ev = m.gather(
            REPO, 7, HEAD, fetch=Fake(_gather_routes()),
            qa_review_policy=qa_policy,
            independent_review_active=True,
        )
    finally:
        m._source_review_module.discover_same_evidence_source_review = original
    assert ev["qa_decision_producer"]["run_id"] == 47525646373
    assert ev["source_review"]["reused"] is True
    assert ev["source_review"]["artifact_id"] == 15935098370
    assert ev["source_review"]["semantic_producer"]["run_id"] == 47525625104
    assert ev["source_review"]["producer_context"] is False
    assert "QA_INDEPENDENT_SOURCE_REVIEW_MISSING" not in m.qa_findings(ev)


def test_advisory_absent_reasons_exclude_duplicate_and_download_failures():
    assert "SOURCE_REVIEW_ARTIFACT_MISSING" in m.ADVISORY_ABSENT_SOURCE_REVIEW_REASONS
    assert "SOURCE_REVIEW_ARTIFACT_DUPLICATE" not in m.ADVISORY_ABSENT_SOURCE_REVIEW_REASONS
    assert "SOURCE_REVIEW_ARTIFACT_DUPLICATE_OR_MISSING" not in m.ADVISORY_ABSENT_SOURCE_REVIEW_REASONS
    assert "SOURCE_REVIEW_ARTIFACT_DOWNLOAD_FAILED" not in m.ADVISORY_ABSENT_SOURCE_REVIEW_REASONS
    assert "SOURCE_REVIEW_ARTIFACT_INVENTORY_LIMIT_EXCEEDED" not in m.ADVISORY_ABSENT_SOURCE_REVIEW_REASONS


def test_gather_collects_exact_head_evidence():
    ev = m.gather(
        REPO,
        7,
        HEAD,
        fetch=Fake(_gather_routes()),
        source_review_resolver=_source_review_resolver,
    )
    assert ev["evidence_errors"] == [] and ev["files"] == ["artifacts/x.py"]
    assert ev["check_runs"][0]["app_id"] == GHA and ev["owner_login"] == OWNER


def test_gather_records_per_file_change_shape_for_the_negative_test_requirement():
    files = [
        {"filename": ".github/workflows/wow-verify.yml", "status": "modified",
         "additions": 1, "deletions": 1},
        {"filename": "artifacts/wow-engine/test_wow_verify.py", "status": "added",
         "additions": 42, "deletions": 0},
    ]
    ev = m.gather(
        REPO,
        7,
        HEAD,
        fetch=Fake(_gather_routes(files=files)),
        source_review_resolver=_source_review_resolver,
    )
    assert ev["file_changes"] == [
        {"filename": ".github/workflows/wow-verify.yml", "status": "modified",
         "additions": 1, "deletions": 1},
        {"filename": "artifacts/wow-engine/test_wow_verify.py", "status": "added",
         "additions": 42, "deletions": 0},
    ]


def test_gather_never_invents_change_counts():
    files = [{"filename": ".github/workflows/wow-verify.yml", "status": "modified"}]
    ev = m.gather(
        REPO,
        7,
        HEAD,
        fetch=Fake(_gather_routes(files=files)),
        source_review_resolver=_source_review_resolver,
    )
    assert ev["file_changes"] == [
        {"filename": ".github/workflows/wow-verify.yml", "status": "modified",
         "additions": None, "deletions": None},
    ]


@pytest.mark.parametrize("mutate, error", [
    (lambda r: r.pop(f"repos/{REPO}/pulls/7"), "PULL_REQUEST_UNREADABLE:404"),
    (lambda r: r.update({f"repos/{REPO}/pulls/7/files?per_page=100&page=1": (403, {})}), "FILES_UNREADABLE:403"),
    (lambda r: r.update({f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1": (200, {"total_count": 5, "check_runs": []})}),
     "CHECK_RUNS_TRUNCATED"),
    (lambda r: r.update({f"repos/{REPO}": (500, None)}), "REPOSITORY_UNREADABLE:500"),
])
def test_gather_types_unreadable_and_truncated_inputs(mutate, error):
    routes = _gather_routes()
    mutate(routes)
    ev = m.gather(REPO, 7, HEAD, fetch=Fake(routes), source_review_resolver=_source_review_resolver)
    assert error in ev["evidence_errors"]


def test_gather_detects_file_list_shorter_than_changed_files():
    ev = m.gather(
        REPO,
        7,
        HEAD,
        fetch=Fake(_gather_routes(changed=3)),
        source_review_resolver=_source_review_resolver,
    )
    assert "FILES_TRUNCATED" in ev["evidence_errors"]


# --- workflows: structure -------------------------------------------------------------


@pytest.mark.parametrize("wf, mine, other", [
    (QA_WF, ("WOW_QA_APP_ID", "WOW_QA_APP_PRIVATE_KEY"), ("WOW_RELEASE_APP_PRIVATE_KEY",)),
    (REL_WF, ("WOW_RELEASE_APP_ID", "WOW_RELEASE_APP_PRIVATE_KEY"), ("WOW_QA_APP_PRIVATE_KEY",)),
])
def test_workflow_isolation_and_least_privilege(wf, mine, other):
    text = wf.read_text()
    for name in mine:
        assert name in text
    for name in other:
        assert name not in text, f"{wf.name} must never hold the other role's key"
    on = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert not re.search(r"^\s+pull_request(_target|_review)?\s*:", on, re.M), "never run PR-context triggers"
    perms = text.split("\npermissions:\n", 1)[1].split("\n\n", 1)[0]
    assert "write" not in perms, "workflow token stays read-only"
    expected_checkout = "ref: ${{ github.sha }}"
    assert expected_checkout in text and "persist-credentials: false" in text
    assert "github.event.pull_request" not in text
    for use in re.findall(r"uses:\s*(\S+)", text):
        assert use.startswith("./") or re.search(r"@[0-9a-f]{40}$", use), f"unpinned action {use}"
    assert "permission-checks: write" in text
    # Parse individual YAML steps. String splitting at step headers can
    # accidentally include the next job's concurrency expression, falsely
    # treating safe job metadata as shell interpolation.
    workflow = yaml.load(text, Loader=yaml.BaseLoader)
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            script = step.get("run")
            if isinstance(script, str):
                assert "${{" not in script, "no expression interpolation inside run scripts"
            if "steps.app_token.outputs.token" in str(step):
                assert step.get("name") == "Publish exact-head check", (
                    "App token only reaches the publish step"
                )
    if wf == QA_WF:
        concurrency = workflow["concurrency"]
        assert concurrency["group"] == (
            wf.stem + "-${{ inputs.pr_number || "
            "github.event.workflow_run.pull_requests[0].number || github.run_id }}"
        )
    else:
        assert "concurrency" not in workflow, "no global Release AUTO queue"
        assert "concurrency" not in workflow["jobs"]["admit-release"]
        concurrency = workflow["jobs"]["release"]["concurrency"]
        assert concurrency["group"] == (
            "wow-v17-release-authority-check-pr-"
            "${{ needs.admit-release.outputs.pr_number }}"
        )
    assert concurrency["cancel-in-progress"] == "false"
    assert concurrency["queue"] == "max"


@pytest.mark.parametrize("wf, upstream", [
    (QA_WF, [
        "wow-verify", "wow-engine-verify", "wow-v17-rapid-repair",
        # Do not restore the governance completion event: QA -> certifier -> trusted gate -> QA.
        "wow-v17-change-impact-gate",
    ]),
    (REL_WF, ["wow-v17-independent-qa-check"]),
])
def test_workflow_keeps_event_and_manual_reentry_without_polling(wf, upstream):
    triggers = yaml.load(wf.read_text(), Loader=yaml.BaseLoader)["on"]

    assert set(triggers) == {"workflow_run", "workflow_dispatch"}
    assert triggers["workflow_run"]["types"] == ["completed"]
    assert triggers["workflow_run"]["workflows"] == upstream
    assert triggers["workflow_dispatch"]["inputs"]["pr_number"]["required"] == "true"
    if wf == QA_WF:
        workflow = yaml.load(wf.read_text(), Loader=yaml.BaseLoader)
        assert "WOW_QA_INDEPENDENT_REVIEW_ACTIVE != 'true'" in workflow["jobs"]["qa"]["if"]
    if wf == REL_WF:
        assert triggers["workflow_dispatch"]["inputs"]["qa_run_id"]["required"] == "true"
        assert triggers["workflow_dispatch"]["inputs"]["qa_run_attempt"]["required"] == "true"


def _workflow_on(path):
    loaded = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    return loaded["on"] if "on" in loaded else loaded[True]


def test_prless_workflow_run_skips_qa_before_target_resolution():
    job_if = yaml.load(QA_WF.read_text(), Loader=yaml.BaseLoader)["jobs"]["qa"]["if"]
    assert "github.event_name != 'workflow_run' || github.event.workflow_run.pull_requests[0]" in job_if
    assert "WOW_QA_INDEPENDENT_REVIEW_ACTIVE != 'true'" in job_if
    script = _step_script(QA_WF, "Resolve one exact-head QA target")
    assert "QA_TARGETS_UNRESOLVED: workflow_run PR identity is missing" in script


def test_release_skips_policy_resolution_until_upstream_qa_is_applicable():
    workflow = yaml.load(REL_WF.read_text(), Loader=yaml.BaseLoader)
    admission = workflow["jobs"]["admit-release"]
    job = workflow["jobs"]["release"]
    assert job["needs"] == "admit-release"
    assert "github.event.workflow_run.conclusion != 'skipped'" in job["if"]
    assert "needs.admit-release.outputs.applicable == 'true'" in job["if"]
    assert "github.event.workflow_run.conclusion != 'skipped'" in admission["if"]
    assert admission["outputs"]["pr_number"] == "${{ steps.target.outputs.pr_number }}"
    assert admission["outputs"]["head_sha"] == "${{ steps.target.outputs.head_sha }}"
    assert admission["outputs"]["applicable"] == "${{ steps.target.outputs.applicable }}"
    assert admission["environment"] == "wow-release"
    read_only = {step["name"]: step for step in admission["steps"]}
    assert read_only["Mint least-privilege Release read token"]["id"] == "read_app"
    assert read_only["Mint least-privilege Release read token"]["with"]["permission-checks"] == "read"
    assert read_only["Resolve authenticated exact-PR release lane"]["env"]["GH_TOKEN"] == "${{ steps.read_app.outputs.token }}"
    assert all("APP_TOKEN" not in str(step) for step in read_only.values())
    script = read_only["Resolve authenticated exact-PR release lane"]["run"]
    assert "classify-upstream-qa" in script
    assert "resolve-qa-policy" in script
    assert "--neutral-if-superseded" in script
    assert script.index("classify-upstream-qa") < script.index("resolve-qa-policy")
    assert script.index("--neutral-if-superseded") < script.index('bundle=$(python "$tool"')
    assert "RELEASE_QA_SOURCE_PR_SUPERSEDED" in (
        ROOT / ".github/scripts/independent_source_review_receipt.py"
    ).read_text(encoding="utf-8")
    assert "RELEASE_NEUTRAL_BEFORE_PR_LOCK" in script
    assert "RELEASE_POLICY_TARGET_STALE" in script
    assert "applicable=true" in script
    assert "permission-checks: write" not in str(admission)
    steps = {step["name"]: step for step in job["steps"]}
    assert steps["Mint least-privilege Release read token"]["id"] == "read_app"
    assert steps["Classify upstream QA applicability"]["env"]["GH_TOKEN"] == "${{ steps.read_app.outputs.token }}"
    assert steps["Decide at exact head (read-only)"]["env"]["GH_TOKEN"] == "${{ steps.read_app.outputs.token }}"
    assert steps["Classify upstream QA applicability"]["if"] == "success() && github.event_name == 'workflow_run'"
    assert steps["Decide at exact head (read-only)"]["if"] == (
        "success() && (github.event_name != 'workflow_run' || steps.upstream.outputs.applicable == 'true')"
    )
    assert steps["Publish exact-head check"]["if"] == "steps.decide.outputs.count == '1'"
    assert steps["Mint checks-only App token"]["if"] == "steps.decide.outputs.count == '1'"
    script = _step_script(REL_WF, "Classify upstream QA applicability")
    assert "resolve-qa-policy" not in script
    assert "check-runs" not in script
    assert "classify-upstream-qa" in script
    decide_script = _step_script(REL_WF, "Decide at exact head (read-only)")
    assert "policy_args+=(--neutral-if-superseded --neutral-if-draft-target)" in decide_script
    assert "RELEASE_NEUTRAL_AT_DECIDE" in decide_script
    assert decide_script.index("RELEASE_NEUTRAL_AT_DECIDE") < decide_script.index("gather_args=(gather")
    assert 'echo "count=0" >> "$GITHUB_OUTPUT"' in decide_script


def test_source_qa_release_certifier_dag_has_no_cycle():
    qa = _workflow_on(QA_WF)["workflow_run"]["workflows"]
    release = _workflow_on(REL_WF)["workflow_run"]["workflows"]
    certifier = _workflow_on(ROOT / ".github/workflows/wow-v17-existing-pr-governance-review.yml")
    gate = _workflow_on(ROOT / ".github/workflows/wow-v17-trusted-governance-gate.yml")
    assert release == ["wow-v17-independent-qa-check"]
    assert "wow-v17-release-authority-check" not in qa
    assert "wow-v17-existing-pr-governance-review" not in qa
    assert "workflow_run" not in certifier
    assert "workflow_run" not in gate
    assert "workflow_dispatch" in certifier
    assert "workflow_dispatch" in gate
    qa_if = yaml.load(QA_WF.read_text(), Loader=yaml.BaseLoader)["jobs"]["qa"]["if"]
    assert "wow-v17-trusted-governance-gate" in qa_if
    assert "WOW_QA_INDEPENDENT_REVIEW_ACTIVE != 'true'" in qa_if
    assert "github.event.workflow_run.pull_requests[0]" in qa_if


# Copied from GET /repos/gregoryharper84-ship-it/WOW-Dashboard/actions/runs/40107281706.
# `name` is the workflow run-name, not the workflow's static name.
REAL_QA_RUN_40107281706 = {
    "id": 40107281706,
    "name": "wow-v17-independent-qa-check event=workflow_run pr=AUTO head=AUTO",
    "workflow_id": 380562324,
    "path": ".github/workflows/wow-v17-independent-qa-check.yml",
    "head_branch": "main",
    "head_sha": "00f3bc37aeed8007e062b993112221623b19acd3",
    "event": "workflow_run",
    "run_attempt": 1,
    "status": "completed",
    "conclusion": "failure",
    "repository": {"full_name": REPO},
    "head_repository": {"full_name": REPO},
}
# Copied from run 40104744926, the successful QA execution for PR 1977, attempt 2.
REAL_QA_RUN_40104744926 = {
    "id": 40104744926,
    "name": "wow-v17-independent-qa-check event=workflow_run pr=AUTO head=AUTO",
    "workflow_id": 380562324,
    "path": ".github/workflows/wow-v17-independent-qa-check.yml",
    "head_branch": "main",
    "head_sha": "1c4ef99ab3ea8cbd8c9a07cdd3e500257f055acc",
    "event": "workflow_run",
    "run_attempt": 2,
    "status": "completed",
    "conclusion": "success",
    "repository": {"full_name": REPO},
    "head_repository": {"full_name": REPO},
}


def _qa_run(**overrides):
    body = dict(REAL_QA_RUN_40107281706)
    body["conclusion"] = "success"
    body.update(overrides)
    return body


def _qa_jobs(conclusion="success", *, status="completed", steps=None, extra=()):
    job = {"name": "qa", "status": status, "conclusion": conclusion}
    if steps is not None:
        job["steps"] = steps
    jobs = [job, *extra]
    return {"total_count": len(jobs), "jobs": jobs}


def _classify_fetch(run, jobs=None, *, run_status=200, jobs_status=200):
    def fetch(path):
        if path.endswith("/jobs"):
            return jobs_status, jobs
        return run_status, run
    return fetch


def test_pull_request_associated_qa_run_is_applicable_before_release_policy():
    for conclusion in ("success", "failure"):
        classified = m.classify_upstream_qa(
            REPO, run_id=40107281706, run_attempt=1,
            fetch=_classify_fetch(_qa_run(conclusion=conclusion), _qa_jobs(conclusion)),
        )
        assert classified == {
            "disposition": "applicable", "reason": "RELEASE_UPSTREAM_QA_APPLICABLE",
        }
        assert "can_execute" not in classified


@pytest.mark.parametrize("run_over, jobs, reason", [
    ({"conclusion": "skipped"}, _qa_jobs("skipped"), "RELEASE_UPSTREAM_QA_SKIPPED"),
    ({}, _qa_jobs("skipped"), "RELEASE_UPSTREAM_QA_NO_TARGET"),
    (
        {},
        _qa_jobs(
            "success",
            steps=[{"name": "Upload terminal QA outcome", "status": "completed", "conclusion": "skipped"}],
        ),
        "RELEASE_UPSTREAM_QA_NO_TARGET",
    ),
])
def test_prless_or_skipped_upstream_qa_is_neutral(run_over, jobs, reason):
    classified = m.classify_upstream_qa(
        REPO, run_id=40107281706, run_attempt=1,
        fetch=_classify_fetch(_qa_run(**run_over), jobs),
    )
    assert classified == {"disposition": "neutral", "reason": reason}


@pytest.mark.parametrize("run_conclusion,job_conclusion", [
    ("failure", "failure"),
    ("failure", "success"),
    ("success", "failure"),
])
def test_failed_qa_with_skipped_upload_must_still_reach_release_hold(
    run_conclusion, job_conclusion,
):
    """A skipped artifact step cannot erase a failed QA workflow or job."""
    classified = m.classify_upstream_qa(
        REPO, run_id=40107281706, run_attempt=1,
        fetch=_classify_fetch(
            _qa_run(conclusion=run_conclusion),
            _qa_jobs(
                job_conclusion,
                steps=[{"name": "Upload terminal QA outcome",
                        "status": "completed", "conclusion": "skipped"}],
            ),
        ),
    )
    assert classified == {
        "disposition": "applicable", "reason": "RELEASE_UPSTREAM_QA_APPLICABLE",
    }


@pytest.mark.parametrize("run_over, jobs, jobs_body_status, code", [
    ({"head_repository": {"full_name": "other/WOW-Dashboard"}}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"repository": {"full_name": "other/WOW-Dashboard"}}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"path": ".github/workflows/other.yml"}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"workflow_id": 380562325}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"workflow_id": "380562324"}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "wow-v17-independent-qa-check", "workflow_id": 1}, None, 200,
     "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "wow-v17-independent-qa-check", "path": ".github/workflows/other.yml"}, None, 200,
     "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "wow-v17-independent-qa-check", "head_sha": "not-a-sha"}, None, 200,
     "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "wow-v17-independent-qa-check", "run_attempt": 2}, None, 200,
     "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "wow-v17-independent-qa-check",
      "repository": {"full_name": "other/WOW-Dashboard"}}, None, 200,
     "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "wow-v17-independent-qa-check",
      "head_repository": {"full_name": "other/WOW-Dashboard"}}, None, 200,
     "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "wow-v17-independent-qa-check "}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "wow-v17-independent-qa-check extra"}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "wow-v17-independent-qa-check event=push pr=AUTO head=AUTO"}, None, 200,
     "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "other-workflow"}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "wow-v17-independent-qa-check event=workflow_run pr=AUTO head=AUTO extra"}, None, 200,
     "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "wow-v17-independent-qa-check event=workflow_dispatch pr=AUTO head=AUTO"}, None, 200,
     "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"name": "wow-v17-independent-qa-check event=workflow_run pr=AUTO head=AUTO",
      "workflow_id": 1}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"head_sha": "not-a-sha"}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"head_sha": "A" * 40}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"head_branch": "feature"}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"run_attempt": 2}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"event": "schedule"}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"conclusion": "cancelled"}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({"id": 1}, None, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({}, _qa_jobs("success", extra=({"name": "qa", "status": "completed", "conclusion": "success"},)), 200,
     "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({}, {"total_count": 0, "jobs": []}, 200, "RELEASE_UPSTREAM_QA_UNTRUSTED"),
    ({}, _qa_jobs("cancelled"), 200, "RELEASE_UPSTREAM_QA_JOB_INCOMPLETE"),
    ({}, _qa_jobs("success", status="in_progress"), 200, "RELEASE_UPSTREAM_QA_JOB_INCOMPLETE"),
    ({}, {"jobs": [{"name": "qa", "status": "completed", "conclusion": "success"}]}, 200,
     "RELEASE_UPSTREAM_QA_UNREADABLE"),
    ({}, None, 500, "RELEASE_UPSTREAM_QA_UNREADABLE"),
])
def test_malformed_foreign_or_incomplete_upstream_qa_fails_closed(run_over, jobs, jobs_body_status, code):
    with pytest.raises(m.UpstreamQaError, match=f"^{code}$"):
        m.classify_upstream_qa(
            REPO, run_id=40107281706, run_attempt=1,
            fetch=_classify_fetch(_qa_run(**run_over), jobs, jobs_status=jobs_body_status, run_status=200),
        )


def test_unreadable_upstream_qa_run_fails_closed():
    with pytest.raises(m.UpstreamQaError, match="^RELEASE_UPSTREAM_QA_UNREADABLE$"):
        m.classify_upstream_qa(
            REPO, run_id=40107281706, run_attempt=1,
            fetch=_classify_fetch(None, None, run_status=404),
        )


def test_non_integer_upstream_identity_fails_closed():
    with pytest.raises(m.UpstreamQaError, match="^RELEASE_UPSTREAM_QA_UNTRUSTED$"):
        m.classify_upstream_qa(REPO, run_id=True, run_attempt=1, fetch=_classify_fetch(_qa_run(), _qa_jobs()))


def test_static_qa_run_name_is_applicable_with_pinned_workflow_identity():
    assert m.QA_WORKFLOW_ID == 380562324
    assert m.QA_WORKFLOW_PATH == ".github/workflows/wow-v17-independent-qa-check.yml"
    for conclusion in ("success", "failure"):
        run = _qa_run(
            name=m.QA_WORKFLOW_NAME,
            workflow_id=m.QA_WORKFLOW_ID,
            path=m.QA_WORKFLOW_PATH,
            conclusion=conclusion,
        )
        classified = m.classify_upstream_qa(
            REPO, run_id=40107281706, run_attempt=1,
            fetch=_classify_fetch(run, _qa_jobs(conclusion)),
        )
        assert classified == {
            "disposition": "applicable", "reason": "RELEASE_UPSTREAM_QA_APPLICABLE",
        }
        assert "can_execute" not in classified


def test_real_successful_qa_run_with_dynamic_name_is_applicable():
    classified = m.classify_upstream_qa(
        REPO, run_id=40104744926, run_attempt=2,
        fetch=_classify_fetch(dict(REAL_QA_RUN_40104744926), _qa_jobs("success")),
    )
    assert classified == {"disposition": "applicable", "reason": "RELEASE_UPSTREAM_QA_APPLICABLE"}
    assert "can_execute" not in classified


def test_real_failed_qa_run_is_not_rejected_for_its_dynamic_name():
    classified = m.classify_upstream_qa(
        REPO, run_id=40107281706, run_attempt=1,
        fetch=_classify_fetch(dict(REAL_QA_RUN_40107281706), _qa_jobs("failure")),
    )
    assert classified == {"disposition": "applicable", "reason": "RELEASE_UPSTREAM_QA_APPLICABLE"}


def test_real_qa_run_with_skipped_job_stays_neutral():
    classified = m.classify_upstream_qa(
        REPO, run_id=40107281706, run_attempt=1,
        fetch=_classify_fetch(dict(REAL_QA_RUN_40107281706, conclusion="success"), _qa_jobs("skipped")),
    )
    assert classified == {"disposition": "neutral", "reason": "RELEASE_UPSTREAM_QA_NO_TARGET"}


def test_dispatch_run_name_shape_is_trusted_only_with_the_workflow_id():
    dispatched = _qa_run(
        event="workflow_dispatch",
        name="wow-v17-independent-qa-check event=workflow_dispatch pr=1977 head=" + ("a" * 40),
    )
    classified = m.classify_upstream_qa(
        REPO, run_id=40107281706, run_attempt=1,
        fetch=_classify_fetch(dispatched, _qa_jobs("success")),
    )
    assert classified["disposition"] == "applicable"
    spoofed = dict(dispatched, workflow_id=1)
    with pytest.raises(m.UpstreamQaError, match="^RELEASE_UPSTREAM_QA_UNTRUSTED$"):
        m.classify_upstream_qa(
            REPO, run_id=40107281706, run_attempt=1,
            fetch=_classify_fetch(spoofed, _qa_jobs("success")),
        )


# --- workflows: execute the real Bash against a fake gh ------------------------------


def _step_script(wf, name):
    body = wf.read_text().split(f"      - name: {name}\n", 1)[1]
    lines = []
    for line in body.splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= 6:
            break
        lines.append(line)
    return dedent("\n".join(lines).split("        run: |\n", 1)[1]) + "\n"


FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
log = os.environ["FAKE_GH_LOG"]
if "--method" in args:
    payload = sys.stdin.read()
    with open(log, "a") as fh:
        fh.write(json.dumps({"args": args, "payload": json.loads(payload)}) + "\n")
    sys.exit(int(os.environ.get("FAKE_GH_POST_RC", "0")))
path = args[-1]
routes = json.load(open(os.environ["FAKE_GH_ROUTES"]))
status, body = routes.get(path, [404, {"message": "Not Found"}])
if os.environ.get("FAKE_GH_GET_LOG"):
    with open(os.environ["FAKE_GH_GET_LOG"], "a") as fh:
        fh.write(json.dumps({"path": path, "token": os.environ.get("GH_TOKEN")}) + "\n")
if os.environ.get("FAKE_GH_JSON_ONLY") == "1":
    print(json.dumps(body))
else:
    print(f"HTTP/2.0 {status} OK\r\n\r\n" + json.dumps(body))
'''


@pytest.fixture
def fake_gh(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "sitecustomize.py").write_text(dedent("""
        import importlib.util
        import json
        import os
        _module_from_spec = importlib.util.module_from_spec
        def _patched_module_from_spec(spec):
            module = _module_from_spec(spec)
            if spec.name == "_independent_source_review_receipt":
                loader = spec.loader
                original_exec = loader.exec_module
                def _exec_module(target):
                    original_exec(target)
                    def _resolve(**kwargs):
                        if os.environ.get("FAKE_SOURCE_REVIEW_MODE") == "missing":
                            raise target.SourceReviewError("SOURCE_REVIEW_ARTIFACT_MISSING")
                        return json.loads(os.environ["FAKE_SOURCE_REVIEW"])
                    target.resolve_current_source_review = _resolve
                    def _discover(**kwargs):
                        if os.environ.get("FAKE_SOURCE_REVIEW_MODE") == "missing":
                            return {
                                "disposition": "absent",
                                "reason": "SOURCE_REVIEW_ARTIFACT_MISSING",
                                "evidence_identity": {},
                                "matches": [],
                            }
                        source = json.loads(os.environ["FAKE_SOURCE_REVIEW"])
                        return {
                            "disposition": "reuse",
                            "reason": "SOURCE_REVIEW_RECEIPT_REUSED",
                            "artifact_id": source["artifact_id"],
                            "artifact": source["artifact"],
                            "run": source["run"],
                            "policy": (json.loads(os.environ.get("FAKE_QA_POLICY", "{}")) or {}).get("policy"),
                            "semantic_producer": {
                                "run_id": (source.get("run") or {}).get("id"),
                                "run_attempt": (source.get("run") or {}).get("run_attempt", 1),
                                "source_artifact_id": source["artifact_id"],
                            },
                            "evidence_identity": {},
                            "decision": ((source.get("artifact") or {}).get("review") or {}).get("decision"),
                            "matches": [],
                        }
                    target.discover_same_evidence_source_review = _discover
                    def _resolve_policy(**kwargs):
                        if os.environ.get("FAKE_QA_POLICY_MODE") == "missing":
                            raise target.SourceReviewError("QA_POLICY_ARTIFACT_DUPLICATE_OR_MISSING")
                        return json.loads(os.environ["FAKE_QA_POLICY"])
                    target.resolve_qa_review_policy = _resolve_policy
                loader.exec_module = _exec_module
            return module
        importlib.util.module_from_spec = _patched_module_from_spec
    """))
    return tmp_path


def _routes_for_pr(runs):
    routes = _gather_routes(runs=runs)
    routes[f"repos/{REPO}/pulls/7"][1]["user"] = {"id": 9001, "login": "wow-engineering[bot]"}
    return {k: list(v) for k, v in routes.items()}


def _run_decide(tmp, wf, routes, env_extra):
    (tmp / "routes.json").write_text(json.dumps(routes))
    runner = tmp / "runner"
    runner.mkdir(exist_ok=True)
    source = source_review_evidence(["artifacts/x.py"], author="wow-engineering[bot]")
    (runner / "wow-v17-independent-source-review.json").write_text(json.dumps(source["artifact"]))
    (runner / "source-review-run.json").write_text(json.dumps(source["run"]))
    qa_policy = {
        "artifact_id": 88,
        "policy": {
            "mode": "independent",
            "target": {"pr_number": 7, "head_sha": HEAD, "head_ref": "fix/issue-1830"},
            "canary_scope": None,
            "source": {"run_id": "12345", "run_attempt": 1},
        },
        "run": {"id": 12345, "run_attempt": 1, "conclusion": "success"},
    }
    review_active = env_extra.get("REVIEW_ACTIVE", "true") == "true"
    review_mode = env_extra.get("REVIEW_MODE", "independent" if review_active else "legacy")
    qa_policy["policy"].update(mode=review_mode)
    qa_policy["policy"]["canary_scope"] = (
        {"pr_number": 7, "head_sha": HEAD} if review_mode == "canary" else None
    )
    (runner / "wow-v17-qa-review-policy.json").write_text(json.dumps(qa_policy["policy"]))
    env = dict(os.environ, PATH=f"{tmp / 'bin'}:{os.environ['PATH']}", FAKE_GH_ROUTES=str(tmp / "routes.json"),
               FAKE_GH_LOG=str(tmp / "gh.log"), GITHUB_REPOSITORY=REPO, RUNNER_TEMP=str(runner),
               GITHUB_OUTPUT=str(tmp / "out.txt"), GITHUB_STEP_SUMMARY=str(tmp / "summary.md"), GH_TOKEN="read-only",
               PR_NUMBER="7", HEAD_SHA=HEAD,
               REVIEW_ACTIVE=("true" if review_active else "false"),
               REVIEW_MODE=review_mode, REVIEW_ACTIVATION="false",
               SOURCE_REVIEW_ARTIFACT_ID="99", SOURCE_QA_RUN_ID="12345", SOURCE_QA_RUN_ATTEMPT="1",
               PYTHONPATH=f"{tmp}{os.pathsep}{os.environ.get('PYTHONPATH', '')}",
               FAKE_SOURCE_REVIEW=json.dumps(source), FAKE_QA_POLICY=json.dumps(qa_policy))
    env.update(env_extra)
    # Keep REVIEW_MODE aligned with any REVIEW_ACTIVE override from env_extra.
    if "REVIEW_MODE" not in env_extra and "REVIEW_ACTIVE" in env_extra:
        env["REVIEW_MODE"] = (
            "independent" if env.get("REVIEW_ACTIVE") == "true" else env.get("REVIEW_MODE", "legacy")
        )
    proc = subprocess.run(["bash", "-c", _step_script(wf, "Decide at exact head (read-only)")],
                          cwd=ROOT, env=env, capture_output=True, text=True)
    return proc, runner, env


def _evidence_runs(extra=()):
    runs = [{"id": i, "name": n, "head_sha": HEAD, "status": "completed", "conclusion": "success",
             "app": {"id": GHA}, "completed_at": "2026-10-09T03:00:00Z"}
            for i, n in enumerate(m.QA_EVIDENCE_CHECKS)]
    return runs + list(extra)


@pytest.mark.parametrize("event", ["workflow_run", "workflow_dispatch"])
def test_qa_workflow_end_to_end_publishes_success_with_its_own_token(fake_gh, event):
    prs = json.dumps([{"number": 7, "head": {"sha": HEAD}, "base": {"ref": "main"}}])
    proc, runner, env = _run_decide(fake_gh, QA_WF, _routes_for_pr(_evidence_runs()),
                                    {"EVENT": event, "WR_PRS": prs if event == "workflow_run" else "null",
                                     "INPUT_PR": "7" if event == "workflow_dispatch" else ""})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    decision = json.loads((runner / "decisions" / "decision-7.json").read_text())
    assert decision["conclusion"] == "success" and decision["check_name"] == m.QA_CHECK
    env.update({
        "PR_NUMBER": "7",
        "HEAD_SHA": HEAD,
        "POLICY_OUTCOME": "success",
        "POLICY_RECEIPT_OUTCOME": "success",
        "POLICY_ARTIFACT_OUTCOME": "success",
        "CAPTURE_OUTCOME": "success",
        "REVIEW_OUTCOME": "success",
        "RECHECK_OUTCOME": "success",
        "SOURCE_REVIEW_OUTCOME": "success",
        "SOURCE_REVIEW_ARTIFACT_OUTCOME": "success",
        "DECIDE_OUTCOME": "success",
    })
    terminal = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Preserve terminal QA decision for every resolved target")],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    assert terminal.returncode == 0, terminal.stdout + terminal.stderr
    env["GH_TOKEN"] = "qa-app-token"
    pub = subprocess.run(["bash", "-c", _step_script(QA_WF, "Publish exact-head check")], cwd=ROOT, env=env,
                         capture_output=True, text=True)
    assert pub.returncode == 0, pub.stdout + pub.stderr
    posted = [json.loads(line) for line in (fake_gh / "gh.log").read_text().splitlines()]
    assert len(posted) == 1
    assert posted[0]["args"][:3] == ["api", "--method", "POST"] and posted[0]["args"][3] == f"repos/{REPO}/check-runs"
    assert posted[0]["payload"] == {"name": m.QA_CHECK, "head_sha": HEAD, "external_id": m.QA_CHECK_POLICY_VERSION,
                                    "status": "completed", "conclusion": "success",
                                    "output": {"title": decision["title"], "summary": decision["summary"]}}


def test_qa_workflow_publishes_failure_when_evidence_is_missing(fake_gh):
    proc, runner, _ = _run_decide(
        fake_gh,
        QA_WF,
        _routes_for_pr(_evidence_runs()[1:]),
        {
            "EVENT": "workflow_dispatch",
            "INPUT_PR": "7",
            "WR_PRS": "null",
            "REVIEW_ACTIVE": "false",
        },
    )
    assert proc.returncode == 0, proc.stderr
    decision = json.loads((runner / "decisions" / "decision-7.json").read_text())
    assert decision["conclusion"] == "failure"
    assert f"QA_EVIDENCE_MISSING:{m.QA_EVIDENCE_CHECKS[0]}" in decision["findings"]


def test_invalid_dispatch_target_fails_without_publishing(fake_gh):
    proc = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Resolve one exact-head QA target")],
        cwd=ROOT,
        env=dict(os.environ, PATH=f"{fake_gh / 'bin'}:{os.environ['PATH']}",
                 FAKE_GH_ROUTES=str(fake_gh / "routes.json"),
                 GITHUB_REPOSITORY=REPO, GITHUB_OUTPUT=str(fake_gh / "out"),
                 GH_TOKEN="read-only", EVENT="workflow_dispatch", INPUT_PR="7;id", WR_PRS="null"),
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "::error::QA_TARGETS_UNRESOLVED" in proc.stdout


def _live_dispatch_pr(sha=HEAD, repo=REPO, number=7):
    return {
        "number": number,
        "head": {"sha": sha, "ref": "fix/issue-1830", "repo": {"full_name": repo}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
    }


def _qa_target_output_enables_publish(pr_number):
    """Publish uses always(), so a failed resolver still reaches that if.

    An empty pr_number leaves the condition false, so no App token is minted
    and no check run is posted.
    """
    workflow = yaml.load(QA_WF.read_text(), Loader=yaml.BaseLoader)
    steps = {step["name"]: step for step in workflow["jobs"]["qa"]["steps"]}
    assert steps["Mint checks-only App token"]["if"] == (
        "steps.target.outputs.pr_number != '' && !contains(steps.*.outcome, 'failure')")
    assert steps["Publish exact-head check"]["if"] == "always() && steps.target.outputs.pr_number != ''"
    assert steps["Publish exact-head check"]["env"]["QA_CHECK_POLICY_VERSION"] == "wow-v17-qa-policy-v2"
    assert "external_id: $policy_version" in steps["Publish exact-head check"]["run"]
    assert "${QA_CHECK_POLICY_VERSION:-wow-v17-qa-policy-v2}" in steps["Publish exact-head check"]["run"]
    return pr_number != ""


def _run_qa_target(fake_gh, *, input_pr="7", input_head="", wr_prs="null", live=None):
    pr = live if live is not None else _live_dispatch_pr()
    routes = {f"repos/{REPO}/pulls/7": [200, pr]}
    (fake_gh / "routes.json").write_text(json.dumps(routes))
    out = fake_gh / "resolved.txt"
    env = dict(
        os.environ,
        PATH=f"{fake_gh / 'bin'}:{os.environ['PATH']}",
        FAKE_GH_ROUTES=str(fake_gh / "routes.json"),
        FAKE_GH_LOG=str(fake_gh / "gh.log"),
        GITHUB_REPOSITORY=REPO,
        GITHUB_OUTPUT=str(out),
        GH_TOKEN="read-only",
        EVENT="workflow_dispatch",
        INPUT_PR=input_pr,
        INPUT_HEAD_SHA=input_head,
        WR_PRS=wr_prs,
    )
    proc = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Resolve one exact-head QA target")],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    return proc, out.read_text() if out.exists() else ""


def test_dispatch_matching_head_resolves_that_pr_and_posts_no_check(fake_gh):
    other_pr = json.dumps([{"number": 8, "head": {"sha": OLD}, "base": {"ref": "main"}}])
    proc, outputs = _run_qa_target(fake_gh, input_head=HEAD, wr_prs=other_pr)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert outputs.splitlines() == [
        "pr_number=7",
        f"head_sha={HEAD}",
        "head_ref=fix/issue-1830",
    ]
    assert _qa_target_output_enables_publish("7") is True
    assert not (fake_gh / "gh.log").exists()


@pytest.mark.parametrize("head, code", [
    ("not-a-sha", "QA_INPUT_HEAD_SHA_INVALID"),
    ("A" * 40, "QA_INPUT_HEAD_SHA_INVALID"),
    (OLD, "QA_INPUT_HEAD_SHA_STALE"),
    ("c" * 40, "QA_INPUT_HEAD_SHA_STALE"),
])
def test_dispatch_stale_or_malformed_head_publishes_no_qa_check(fake_gh, head, code):
    proc, outputs = _run_qa_target(fake_gh, input_head=head)
    assert proc.returncode != 0
    assert f"::error::{code}" in proc.stdout
    assert "pr_number=" not in outputs
    assert _qa_target_output_enables_publish("") is False
    assert not (fake_gh / "gh.log").exists()


def test_dispatch_foreign_repository_head_publishes_no_qa_check(fake_gh):
    proc, outputs = _run_qa_target(
        fake_gh, input_head=HEAD, live=_live_dispatch_pr(repo="fork/WOW-Dashboard"),
    )
    assert proc.returncode != 0
    assert "::error::QA_INPUT_HEAD_SHA_STALE" in proc.stdout
    assert "pr_number=" not in outputs
    assert not (fake_gh / "gh.log").exists()


def test_release_dispatch_matching_head_writes_one_decision(fake_gh):
    qa_run = {"id": 900, "name": m.QA_CHECK, "head_sha": HEAD, "status": "completed",
              "conclusion": "success", "app": {"id": int(QA_APP)},
              "completed_at": "2026-10-09T03:30:00Z"}
    proc, runner, _ = _run_decide(
        fake_gh, REL_WF, _routes_for_pr(_evidence_runs([qa_run])),
        {"EVENT": "workflow_dispatch", "INPUT_PR": "7", "INPUT_HEAD_SHA": HEAD, "WR_PRS": "null",
         "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "count=1" in (fake_gh / "out.txt").read_text()
    decision = json.loads((runner / "decisions" / "decision-7.json").read_text())
    assert decision["conclusion"] == "success", decision.get("findings")
    assert decision["can_execute"] is False
    assert _release_count_enables_token_and_publish("1") is True


@pytest.mark.parametrize("head, code", [
    ("not-a-sha", "RELEASE_INPUT_HEAD_SHA_INVALID"),
    ("A" * 40, "RELEASE_INPUT_HEAD_SHA_INVALID"),
    (OLD, "RELEASE_INPUT_HEAD_SHA_STALE"),
    ("c" * 40, "RELEASE_INPUT_HEAD_SHA_STALE"),
])
def test_release_dispatch_stale_or_malformed_head_publishes_nothing(fake_gh, head, code):
    proc, runner, _ = _run_decide(
        fake_gh, REL_WF, _routes_for_pr(_evidence_runs()),
        {"EVENT": "workflow_dispatch", "INPUT_PR": "7", "INPUT_HEAD_SHA": head, "WR_PRS": "null",
         "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP},
    )
    assert proc.returncode != 0
    assert f"::error::{code}" in proc.stdout
    assert not (runner / "decisions" / "decision-7.json").exists()
    written = (fake_gh / "out.txt").read_text() if (fake_gh / "out.txt").exists() else ""
    assert "count=1" not in written
    assert _release_count_enables_token_and_publish("") is False
    assert not (fake_gh / "gh.log").exists()


def test_empty_workflow_run_pr_array_still_fails_closed_inside_the_resolver(fake_gh):
    proc = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Resolve one exact-head QA target")],
        cwd=ROOT,
        env=dict(os.environ, PATH=f"{fake_gh / 'bin'}:{os.environ['PATH']}",
                 FAKE_GH_ROUTES=str(fake_gh / "routes.json"),
                 GITHUB_REPOSITORY=REPO, GITHUB_OUTPUT=str(fake_gh / "out"),
                 GH_TOKEN="read-only", EVENT="workflow_run", INPUT_PR="", WR_PRS="[]"),
        capture_output=True, text=True,
    )
    assert proc.returncode != 0
    assert "QA_TARGETS_UNRESOLVED: workflow_run PR identity is missing" in proc.stdout
    assert not (fake_gh / "gh.log").exists()


def _run_classify(fake_gh, routes, run_id="40107281706"):
    (fake_gh / "routes.json").write_text(json.dumps(routes))
    runner = fake_gh / "runner"
    runner.mkdir()
    out = fake_gh / "out"
    env = dict(
        os.environ,
        PATH=f"{fake_gh / 'bin'}:{os.environ['PATH']}",
        FAKE_GH_ROUTES=str(fake_gh / "routes.json"),
        FAKE_GH_LOG=str(fake_gh / "gh.log"),
        GITHUB_REPOSITORY=REPO,
        GITHUB_OUTPUT=str(out),
        GITHUB_STEP_SUMMARY=str(fake_gh / "summary.md"),
        GH_TOKEN="read-only",
        SOURCE_QA_RUN_ID=run_id,
        SOURCE_QA_RUN_ATTEMPT="1",
        RUNNER_TEMP=str(runner),
    )
    proc = subprocess.run(
        ["bash", "-c", _step_script(REL_WF, "Classify upstream QA applicability")],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    return proc, out.read_text() if out.exists() else ""


def test_release_classify_step_treats_skipped_qa_job_as_neutral(fake_gh):
    run_id = "40107281706"
    routes = {
        f"repos/{REPO}/actions/runs/{run_id}": [200, _qa_run(id=int(run_id))],
        f"repos/{REPO}/actions/runs/{run_id}/attempts/1/jobs": [200, _qa_jobs("skipped")],
    }
    proc, outputs = _run_classify(fake_gh, routes, run_id)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "applicable=false" in outputs
    assert "reason=RELEASE_UPSTREAM_QA_NO_TARGET" in outputs
    assert "no check published" in proc.stdout
    assert not (fake_gh / "gh.log").exists()


def _release_count_enables_token_and_publish(count):
    """A skipped Decide step leaves count as GitHub's empty string.

    Empty != '0' is true, which would mint the Release App token and run the
    publisher with no decision file. Only count == '1' may continue.
    """
    workflow = yaml.load(REL_WF.read_text(), Loader=yaml.BaseLoader)
    steps = {step["name"]: step for step in workflow["jobs"]["release"]["steps"]}
    for name in ("Mint checks-only App token", "Publish exact-head check"):
        assert steps[name]["if"] == "steps.decide.outputs.count == '1'"
    return count == "1"


def test_neutral_release_skips_token_and_publishes_nothing(fake_gh):
    run_id = "40107281706"
    routes = {
        f"repos/{REPO}/actions/runs/{run_id}": [200, _qa_run(id=int(run_id))],
        f"repos/{REPO}/actions/runs/{run_id}/attempts/1/jobs": [200, _qa_jobs("skipped")],
    }
    proc, outputs = _run_classify(fake_gh, routes, run_id)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "applicable=false" in outputs
    # The old inequality treats this empty output as permission to publish.
    assert ("" != "0") is True
    assert _release_count_enables_token_and_publish("") is False
    assert _release_count_enables_token_and_publish("0") is False
    assert _release_count_enables_token_and_publish("1") is True
    assert not (fake_gh / "gh.log").exists()


def test_release_classify_step_rejects_a_foreign_upstream_run(fake_gh):
    run_id = "40107281706"
    foreign = _qa_run(id=int(run_id), head_repository={"full_name": "other/WOW-Dashboard"})
    routes = {f"repos/{REPO}/actions/runs/{run_id}": [200, foreign]}
    proc, outputs = _run_classify(fake_gh, routes, run_id)
    assert proc.returncode != 0
    assert "RELEASE_UPSTREAM_QA_UNTRUSTED" in proc.stdout
    assert "applicable=true" not in outputs
    assert not (fake_gh / "gh.log").exists()


def test_provider_failure_publishes_exact_head_qa_app_failure_after_prior_pass(fake_gh):
    runner = fake_gh / "runner"
    runner.mkdir()
    (fake_gh / "routes.json").write_text(json.dumps(_routes_for_pr(_evidence_runs([
        run_(m.QA_CHECK, app=QA_APP, rid=900),
    ]))))
    env = dict(
        os.environ,
        PATH=f"{fake_gh / 'bin'}:{os.environ['PATH']}",
        FAKE_GH_ROUTES=str(fake_gh / "routes.json"),
        FAKE_GH_LOG=str(fake_gh / "gh.log"),
        GITHUB_REPOSITORY=REPO,
        RUNNER_TEMP=str(runner),
        GITHUB_OUTPUT=str(fake_gh / "out"),
        GITHUB_STEP_SUMMARY=str(fake_gh / "summary"),
        GH_TOKEN="qa-app-token",
        PR_NUMBER="7",
        HEAD_SHA=HEAD,
        POLICY_OUTCOME="success",
        POLICY_RECEIPT_OUTCOME="success",
        POLICY_ARTIFACT_OUTCOME="success",
        CAPTURE_OUTCOME="success",
        REVIEW_OUTCOME="failure",
        RECHECK_OUTCOME="skipped",
        SOURCE_REVIEW_OUTCOME="skipped",
        SOURCE_REVIEW_ARTIFACT_OUTCOME="skipped",
        DECIDE_OUTCOME="skipped",
    )
    terminal = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Preserve terminal QA decision for every resolved target")],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    assert terminal.returncode == 0, terminal.stdout + terminal.stderr
    result = json.loads((runner / "wow-v17-qa-terminal-decision.json").read_text())
    assert result["head_sha"] == HEAD and result["conclusion"] == "failure"
    assert "QA_REVIEW_EXECUTION_FAILED:review" in result["findings"]

    publish = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Publish exact-head check")],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    assert publish.returncode == 0, publish.stdout + publish.stderr
    posted = [json.loads(line) for line in (fake_gh / "gh.log").read_text().splitlines()]
    assert len(posted) == 1
    assert posted[0]["payload"]["head_sha"] == HEAD
    assert posted[0]["payload"]["conclusion"] == "failure"
    assert posted[0]["payload"]["external_id"] == m.QA_CHECK_POLICY_VERSION


def test_qa_workflow_resolves_minimal_workflow_run_repositories_against_live_pr(fake_gh):
    minimal_pr = {
        "number": 7,
        "head": {"sha": HEAD, "repo": {"id": 1, "name": "WOW-Dashboard",
                  "url": f"https://api.github.com/repos/{REPO}"}},
        "base": {"ref": "main", "repo": {"id": 1, "name": "WOW-Dashboard",
                  "url": f"https://api.github.com/repos/{REPO}"}},
    }
    live_pr = {
        "number": 7,
        "head": {"sha": HEAD, "ref": "fix/issue-1830", "repo": {"full_name": REPO}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
    }
    routes = {f"repos/{REPO}/pulls/7": [200, live_pr]}
    (fake_gh / "routes.json").write_text(json.dumps(routes))
    env = dict(os.environ, PATH=f"{fake_gh / 'bin'}:{os.environ['PATH']}",
               FAKE_GH_ROUTES=str(fake_gh / "routes.json"), GITHUB_REPOSITORY=REPO,
               FAKE_GH_LOG=str(fake_gh / "gh.log"),
               GITHUB_OUTPUT=str(fake_gh / "resolved.txt"), GH_TOKEN="read-only",
               EVENT="workflow_run", INPUT_PR="", WR_PRS=json.dumps([minimal_pr]))

    proc = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Resolve one exact-head QA target")],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "pr_number=7" in (fake_gh / "resolved.txt").read_text()
    assert f"head_sha={HEAD}" in (fake_gh / "resolved.txt").read_text()
    assert "head_ref=fix/issue-1830" in (fake_gh / "resolved.txt").read_text()
    routes[f"repos/{REPO}/pulls/7"][1]["head"]["sha"] = OLD
    (fake_gh / "routes.json").write_text(json.dumps(routes))
    proc = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Resolve one exact-head QA target")],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    assert proc.returncode != 0
    assert "TARGET_PR_IDENTITY_MISMATCH:7" in proc.stdout


def test_release_workflow_end_to_end_requires_qa_from_qa_app(fake_gh):
    qa_run = {"id": 900, "name": m.QA_CHECK, "head_sha": HEAD, "status": "completed", "conclusion": "success",
              "app": {"id": int(QA_APP)}, "completed_at": "2026-10-09T03:30:00Z"}
    routes = _routes_for_pr(_evidence_runs([qa_run]))
    routes[f"repos/{REPO}/pulls?state=open&base=main&per_page=100"] = [200, [
        {"number": 7, "draft": False, "head": {"sha": HEAD, "repo": {"full_name": REPO}}}]]
    proc, runner, _ = _run_decide(fake_gh, REL_WF, routes, {"EVENT": "workflow_dispatch", "INPUT_PR": "7", "WR_PRS": "null",
                                                           "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads((runner / "decisions" / "decision-7.json").read_text())["conclusion"] == "success"
    # Same evidence, but the QA check came from the Release App itself: must fail.
    routes[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"][1]["check_runs"][-1]["app"]["id"] = int(REL_APP)
    proc, runner, _ = _run_decide(fake_gh, REL_WF, routes, {"EVENT": "workflow_dispatch", "INPUT_PR": "7", "WR_PRS": "null",
                                                           "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP})
    decision = json.loads((runner / "decisions" / "decision-7.json").read_text())
    assert decision["conclusion"] == "failure" and "RELEASE_QA_FOREIGN_SOURCE" in decision["findings"]


def test_release_defers_without_publishing_while_exact_head_regression_is_running_then_rechecks(fake_gh):
    qa_run = {"id": 900, "name": m.QA_CHECK, "head_sha": HEAD, "status": "completed",
              "conclusion": "success", "app": {"id": int(QA_APP)},
              "completed_at": "2026-10-09T03:30:00Z"}
    routes = _routes_for_pr(_evidence_runs([qa_run]))
    checks = routes[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"][1]["check_runs"]
    routes[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"][1]["check_runs"] = [
        check for check in checks
        if check["name"] != m.REQUIRED_REGRESSION_CHECKS[2]
    ]
    routes[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"][1]["total_count"] -= 1
    native_run = _native_verify_run()
    native_run.update({
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "pull_requests": [{"number": 7, "head": {"sha": HEAD, "ref": "fix/issue-1830"}}],
    })
    # The Actions API run record carries provenance; its separate jobs endpoint
    # proves the exact required aggregate is queued before GitHub creates a check run.
    del native_run["jobs"]
    routes[f"repos/{REPO}/actions/runs?head_sha={HEAD}&event=pull_request&per_page=100&page=1"] = [
        200, {"total_count": 1, "workflow_runs": [native_run]},
    ]
    routes[f"repos/{REPO}/actions/runs/{native_run['id']}/attempts/1/jobs?per_page=100&page=1"] = [
        200, {"total_count": 1, "jobs": [{"name": "WOW required-three regression", "status": "queued"}]},
    ]

    proc, runner, env = _run_decide(
        fake_gh, REL_WF, routes,
        {"EVENT": "workflow_dispatch", "INPUT_PR": "7", "WR_PRS": "null",
         "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "count=0" in Path(env["GITHUB_OUTPUT"]).read_text()
    assert "RELEASE_QA_EVIDENCE_PENDING" in proc.stdout
    assert not list((runner / "decisions").glob("decision-*.json"))
    assert _release_count_enables_token_and_publish("0") is False
    assert not (fake_gh / "gh.log").exists()

    aggregate = run_(m.REQUIRED_REGRESSION_CHECKS[2], app=GHA, rid=903)
    routes = _routes_for_pr(_evidence_runs([qa_run, aggregate]))
    proc, runner, env = _run_decide(
        fake_gh, REL_WF, routes,
        {"EVENT": "workflow_dispatch", "INPUT_PR": "7", "WR_PRS": "null",
         "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "count=1" in Path(env["GITHUB_OUTPUT"]).read_text()
    decision = json.loads((runner / "decisions" / "decision-7.json").read_text())
    assert decision["conclusion"] == "success"
    assert decision["head_sha"] == HEAD and decision["can_execute"] is False
    env["GH_TOKEN"] = "release-app-token"
    published = subprocess.run(
        ["bash", "-c", _step_script(REL_WF, "Publish exact-head check")],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    assert published.returncode == 0, published.stdout + published.stderr
    posted = [json.loads(line) for line in (fake_gh / "gh.log").read_text().splitlines()]
    assert len(posted) == 1
    assert posted[0]["payload"]["name"] == m.RELEASE_CHECK
    assert posted[0]["payload"]["head_sha"] == HEAD
    assert posted[0]["payload"]["conclusion"] == "success"


def test_qa_defers_without_publishing_while_exact_head_regression_is_running_then_rechecks(fake_gh):
    routes = _routes_for_pr(_evidence_runs())
    checks = routes[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"][1]["check_runs"]
    routes[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"][1]["check_runs"] = [
        check for check in checks
        if check["name"] != m.REQUIRED_REGRESSION_CHECKS[2]
    ]
    routes[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"][1]["total_count"] -= 1
    native_run = _native_verify_run()
    native_run.update({
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "pull_requests": [{"number": 7, "head": {"sha": HEAD, "ref": "fix/issue-1830"}}],
    })
    del native_run["jobs"]
    routes[f"repos/{REPO}/actions/runs?head_sha={HEAD}&event=pull_request&per_page=100&page=1"] = [
        200, {"total_count": 1, "workflow_runs": [native_run]},
    ]
    routes[f"repos/{REPO}/actions/runs/{native_run['id']}/attempts/1/jobs?per_page=100&page=1"] = [
        200, {"total_count": 1, "jobs": [{"name": "WOW required-three regression", "status": "queued"}]},
    ]

    proc, runner, env = _run_decide(
        fake_gh, QA_WF, routes,
        {"EVENT": "workflow_run", "INPUT_PR": ""},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "count=0" in Path(env["GITHUB_OUTPUT"]).read_text()
    assert "RELEASE_QA_EVIDENCE_PENDING" in proc.stdout
    assert not list((runner / "decisions").glob("decision-*.json"))

    env.update({
        "DECIDE_COUNT": "0",
        "DECIDE_OUTCOME": "success",
        "GH_TOKEN": "qa-app-token",
    })
    terminal = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Preserve terminal QA decision for every resolved target")],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    assert terminal.returncode == 0, terminal.stdout + terminal.stderr
    assert not (runner / "wow-v17-qa-terminal-decision.json").exists()

    published = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Publish exact-head check")],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    assert published.returncode == 0, published.stdout + published.stderr
    assert not (fake_gh / "gh.log").exists()

    aggregate = run_(m.REQUIRED_REGRESSION_CHECKS[2], app=GHA, rid=903)
    routes = _routes_for_pr(_evidence_runs([aggregate]))
    proc, runner, env = _run_decide(
        fake_gh, QA_WF, routes,
        {"EVENT": "workflow_run", "INPUT_PR": ""},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "count=1" in Path(env["GITHUB_OUTPUT"]).read_text()
    decision = json.loads((runner / "decisions" / "decision-7.json").read_text())
    assert decision["conclusion"] == "success"
    assert decision["check_name"] == m.QA_CHECK
    assert decision["head_sha"] == HEAD and decision["can_execute"] is False


def test_missing_aggregate_without_matching_active_native_work_is_terminal_hold(fake_gh):
    qa_run = {"id": 900, "name": m.QA_CHECK, "head_sha": HEAD, "status": "completed",
              "conclusion": "success", "app": {"id": int(QA_APP)},
              "completed_at": "2026-10-09T03:30:00Z"}
    routes = _routes_for_pr(_evidence_runs([qa_run]))
    check_path = f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"
    routes[check_path][1]["check_runs"] = [
        check for check in routes[check_path][1]["check_runs"]
        if check["name"] != m.REQUIRED_REGRESSION_CHECKS[2]
    ]
    routes[check_path][1]["total_count"] -= 1

    proc, runner, env = _run_decide(
        fake_gh, REL_WF, routes,
        {"EVENT": "workflow_dispatch", "INPUT_PR": "7", "WR_PRS": "null",
         "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "count=1" in Path(env["GITHUB_OUTPUT"]).read_text()
    decision = json.loads((runner / "decisions" / "decision-7.json").read_text())
    assert decision["conclusion"] == "failure"
    assert f"RELEASE_QA_EVIDENCE_MISSING:{m.REQUIRED_REGRESSION_CHECKS[2]}" in decision["findings"]
    assert "RELEASE_QA_EVIDENCE_PENDING" not in proc.stdout
    assert decision["can_execute"] is False


def test_missing_aggregate_with_completed_native_failure_is_terminal_hold(fake_gh):
    qa_run = {"id": 900, "name": m.QA_CHECK, "head_sha": HEAD, "status": "completed",
              "conclusion": "success", "app": {"id": int(QA_APP)},
              "completed_at": "2026-10-09T03:30:00Z"}
    routes = _routes_for_pr(_evidence_runs([qa_run]))
    check_path = f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"
    routes[check_path][1]["check_runs"] = [
        check for check in routes[check_path][1]["check_runs"]
        if check["name"] != m.REQUIRED_REGRESSION_CHECKS[2]
    ]
    routes[check_path][1]["total_count"] -= 1
    failed = _native_verify_run(status="completed", conclusion="failure")
    routes[f"repos/{REPO}/actions/runs?head_sha={HEAD}&event=pull_request&per_page=100&page=1"] = [
        200, {"total_count": 1, "workflow_runs": [failed]},
    ]

    proc, runner, env = _run_decide(
        fake_gh, REL_WF, routes,
        {"EVENT": "workflow_dispatch", "INPUT_PR": "7", "WR_PRS": "null",
         "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "count=1" in Path(env["GITHUB_OUTPUT"]).read_text()
    decision = json.loads((runner / "decisions" / "decision-7.json").read_text())
    assert decision["conclusion"] == "failure"
    assert f"RELEASE_QA_EVIDENCE_MISSING:{m.REQUIRED_REGRESSION_CHECKS[2]}" in decision["findings"]
    assert "RELEASE_QA_EVIDENCE_PENDING" not in proc.stdout
    assert decision["can_execute"] is False


def test_completed_required_regression_failure_is_terminal_not_pending(fake_gh):
    qa_run = {"id": 900, "name": m.QA_CHECK, "head_sha": HEAD, "status": "completed",
              "conclusion": "success", "app": {"id": int(QA_APP)},
              "completed_at": "2026-10-09T03:30:00Z"}
    failed = {"id": 901, "name": m.REQUIRED_REGRESSION_CHECKS[0], "head_sha": HEAD,
              "status": "completed", "conclusion": "failure", "app": {"id": GHA},
              "completed_at": "2026-10-09T03:40:00Z"}
    routes = _routes_for_pr(_evidence_runs([qa_run, failed]))

    proc, runner, env = _run_decide(
        fake_gh, REL_WF, routes,
        {"EVENT": "workflow_dispatch", "INPUT_PR": "7", "WR_PRS": "null",
         "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "count=1" in Path(env["GITHUB_OUTPUT"]).read_text()
    decision = json.loads((runner / "decisions" / "decision-7.json").read_text())
    assert decision["conclusion"] == "failure"
    assert f"RELEASE_QA_EVIDENCE_FAILED:{m.REQUIRED_REGRESSION_CHECKS[0]}" in decision["findings"]
    assert decision["can_execute"] is False


def test_automatic_release_uses_only_the_authenticated_qa_run_target(fake_gh):
    routes = _routes_for_pr(_evidence_runs([run_(m.QA_CHECK, app=QA_APP)]))
    routes[f"repos/{REPO}/pulls?state=open&base=main&per_page=100"] = [200, [
        {"number": 7, "draft": False, "head": {"sha": HEAD, "repo": {"full_name": REPO}}},
        {"number": 8, "draft": False, "head": {"sha": OLD, "repo": {"full_name": REPO}}},
    ]]

    proc, runner, env = _run_decide(
        fake_gh,
        REL_WF,
        routes,
        {
            "EVENT": "workflow_run",
            "INPUT_PR": "",
            "WR_PRS": "null",
            "SOURCE_QA_RUN_ID": "12345",
            "SOURCE_QA_RUN_ATTEMPT": "1",
            "QA_APP_ID": QA_APP,
            "RELEASE_APP_ID": REL_APP,
        },
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "count=1" in Path(env["GITHUB_OUTPUT"]).read_text()
    decisions = sorted(path.name for path in (runner / "decisions").glob("decision-*.json"))
    assert decisions == ["decision-7.json"]
    assert json.loads((runner / "decisions" / "decision-7.json").read_text())["head_sha"] == HEAD
    assert json.loads((runner / "decisions" / "decision-7.json").read_text())["can_execute"] is False


def test_applicable_release_still_fails_closed_when_qa_policy_is_missing(fake_gh):
    proc, runner, _ = _run_decide(
        fake_gh, REL_WF, _routes_for_pr(_evidence_runs()),
        {"EVENT": "workflow_run", "FAKE_QA_POLICY_MODE": "missing",
         "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP},
    )
    assert proc.returncode != 0
    assert "QA_POLICY_ARTIFACT_DUPLICATE_OR_MISSING" in proc.stderr
    assert list((runner / "decisions").glob("decision-*.json")) == []


def test_release_binds_mode_to_qa_run_across_activation_changes(fake_gh):
    legacy = {
        "artifact_id": 88,
        "policy": {
            "mode": "legacy",
            "target": {"pr_number": 7, "head_sha": HEAD, "head_ref": "fix/issue-1830"},
            "canary_scope": None,
            "source": {"run_id": "12345", "run_attempt": 1},
        },
        "run": {"id": 12345, "run_attempt": 1, "conclusion": "success"},
    }
    routes = _routes_for_pr(_evidence_runs([run_(m.QA_CHECK, app=QA_APP)]))
    routes[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page=1"][1]["check_runs"].append(
        run_(m.TRUSTED_GOVERNANCE_CHECK, rid=90)
    )

    # OFF -> ON: a genuine legacy QA pass cannot satisfy the now-active policy.
    proc, runner, _ = _run_decide(
        fake_gh, REL_WF, routes,
        {"EVENT": "workflow_dispatch", "INPUT_PR": "7", "REVIEW_ACTIVATION": "true",
         "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP, "FAKE_QA_POLICY": json.dumps(legacy)},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    decision = json.loads((runner / "decisions" / "decision-7.json").read_text())
    assert decision["conclusion"] == "failure"
    assert "RELEASE_QA_REVIEW_POLICY_LEGACY_AFTER_ACTIVATION" in decision["findings"]

    # ON -> OFF: a later flag change cannot downgrade the producing QA run.
    proc, runner, _ = _run_decide(
        fake_gh, REL_WF, routes,
        {"EVENT": "workflow_dispatch", "INPUT_PR": "7", "REVIEW_ACTIVATION": "false",
         "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP, "FAKE_SOURCE_REVIEW_MODE": "missing"},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    decision = json.loads((runner / "decisions" / "decision-7.json").read_text())
    assert decision["conclusion"] == "failure"
    assert any("SOURCE_REVIEW" in finding for finding in decision["findings"])


@pytest.mark.parametrize("wf, code", [(QA_WF, "QA_APP_CREDENTIAL_MISSING"), (REL_WF, "RELEASE_APP_CREDENTIAL_MISSING")])
@pytest.mark.parametrize("app_id, present", [("", "true"), ("1002", "false"), ("12;x", "true")])
def test_missing_app_identity_fails_closed_and_publishes_nothing(wf, code, app_id, present):
    proc = subprocess.run(["bash", "-c", _step_script(wf, "Require this role's App identity")],
                          env=dict(os.environ, APP_ID=app_id, KEY_PRESENT=present), capture_output=True, text=True)
    assert proc.returncode != 0 and f"::error::{code}:" in proc.stdout


def test_activated_qa_review_requires_its_separate_provider_credential():
    proc = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Require isolated adversarial-review credential")],
        env=dict(os.environ, KEY_PRESENT="false"),
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "::error::QA_REVIEW_PROVIDER_CREDENTIAL_MISSING" in proc.stdout


@pytest.mark.parametrize(
    ("global_active", "canary_requested", "canary_pr", "canary_sha", "event", "expected"),
    [
        # expected: (mode, review_active, advisory_review)
        ("false", "false", "", "", "workflow_dispatch", ("legacy", "false", "false")),
        ("false", "true", "7", HEAD, "workflow_dispatch", ("canary", "true", "false")),
        # WOW_QA_INDEPENDENT_REVIEW_ACTIVE permanently selects provider_advisory.
        ("true", "false", "", "", "workflow_run", ("provider_advisory", "false", "true")),
        ("true", "true", "7", HEAD, "workflow_dispatch", ("provider_advisory", "false", "true")),
    ],
)
def test_qa_review_policy_selector_is_scoped_and_staged(
    tmp_path, global_active, canary_requested, canary_pr, canary_sha, event, expected,
):
    output = tmp_path / "outputs"
    proc = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Select exact-head review policy")],
        env=dict(
            os.environ,
            REVIEW_ACTIVATION=global_active,
            ZERO_CREDIT_ACTIVATION="false",
            CANARY_REQUESTED=canary_requested,
            CANARY_PR=canary_pr,
            CANARY_SHA=canary_sha,
            EVENT=event,
            PR_NUMBER="7",
            HEAD_SHA=HEAD,
            GITHUB_OUTPUT=str(output),
        ),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert (
        values["mode"],
        values["review_active"],
        values["advisory_review"],
    ) == expected


@pytest.mark.parametrize(("event", "pr", "sha"), [
    ("workflow_run", "7", HEAD),
    ("workflow_dispatch", "8", HEAD),
    ("workflow_dispatch", "7", OLD),
    ("workflow_dispatch", "7", "not-a-sha"),
])
def test_qa_canary_policy_selector_rejects_unapproved_target(tmp_path, event, pr, sha):
    proc = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Select exact-head review policy")],
        env=dict(
            os.environ,
            REVIEW_ACTIVATION="false",
            CANARY_REQUESTED="true",
            CANARY_PR="7",
            CANARY_SHA=HEAD,
            EVENT=event,
            PR_NUMBER=pr,
            HEAD_SHA=sha,
            GITHUB_OUTPUT=str(tmp_path / "outputs"),
        ),
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "::error::QA_REVIEW_CANARY_NOT_AUTHORIZED_FOR_EXACT_HEAD" in proc.stdout \
        or "::error::QA_REVIEW_CANARY_REQUIRES_DISPATCH" in proc.stdout


@pytest.mark.parametrize("activation", ["True", "enabled", "false "])
def test_qa_review_policy_selector_rejects_unknown_global_activation(tmp_path, activation):
    proc = subprocess.run(
        ["bash", "-c", _step_script(QA_WF, "Select exact-head review policy")],
        env=dict(
            os.environ,
            REVIEW_ACTIVATION=activation,
            CANARY_REQUESTED="false",
            EVENT="workflow_dispatch",
            PR_NUMBER="7",
            HEAD_SHA=HEAD,
            GITHUB_OUTPUT=str(tmp_path / "outputs"),
        ),
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0 and "::error::QA_REVIEW_POLICY_INVALID" in proc.stdout


def test_release_review_policy_selector_rejects_unknown_activation(fake_gh):
    proc, runner, _ = _run_decide(
        fake_gh, REL_WF, _routes_for_pr(_evidence_runs()),
        {"EVENT": "workflow_dispatch", "INPUT_PR": "7", "REVIEW_ACTIVATION": "enabled",
         "QA_APP_ID": QA_APP, "RELEASE_APP_ID": REL_APP},
    )
    assert proc.returncode != 0
    assert "::error::QA_REVIEW_POLICY_INVALID" in proc.stdout
    assert not (runner / "decisions" / "decision-7.json").exists()


def test_publish_refuses_a_decision_that_claims_authority(fake_gh):
    decisions = fake_gh / "runner" / "decisions"
    decisions.mkdir(parents=True)
    (decisions / "decision-7.json").write_text(json.dumps({**m.decision("qa", [], evidence()), "can_execute": True}))
    env = dict(os.environ, PATH=f"{fake_gh / 'bin'}:{os.environ['PATH']}", FAKE_GH_LOG=str(fake_gh / "gh.log"),
               GITHUB_REPOSITORY=REPO, RUNNER_TEMP=str(fake_gh / "runner"), GITHUB_STEP_SUMMARY=str(fake_gh / "s.md"))
    proc = subprocess.run(["bash", "-c", _step_script(QA_WF, "Publish exact-head check")], env=env,
                          capture_output=True, text=True)
    assert proc.returncode != 0 and "::error::QA_DECISION_INVARIANT_VIOLATED" in proc.stdout
    assert not (fake_gh / "gh.log").exists()


def test_publish_failure_is_typed(fake_gh):
    decisions = fake_gh / "runner" / "decisions"
    decisions.mkdir(parents=True)
    (decisions / "decision-7.json").write_text(json.dumps(m.decision("release", [], evidence())))
    env = dict(os.environ, PATH=f"{fake_gh / 'bin'}:{os.environ['PATH']}", FAKE_GH_LOG=str(fake_gh / "gh.log"),
               FAKE_GH_POST_RC="1", GITHUB_REPOSITORY=REPO, RUNNER_TEMP=str(fake_gh / "runner"),
               GITHUB_STEP_SUMMARY=str(fake_gh / "s.md"))
    proc = subprocess.run(["bash", "-c", _step_script(REL_WF, "Publish exact-head check")], env=env,
                          capture_output=True, text=True)
    assert proc.returncode != 0 and "::error::RELEASE_CHECK_PUBLISH_FAILED" in proc.stdout


# --- registry -----------------------------------------------------------------------


def test_every_phase_c_code_is_registered():
    # CI retrigger: Phase-C registry scrape stays RELEASE_QA_* only for policy_resolver.
    emitted = set(re.findall(r'"((?:QA|RELEASE|TARGET)_[A-Z_]+)', MODULE.read_text()))
    emitted |= set(re.findall(r'f"((?:QA|RELEASE|TARGET)_[A-Z_]+)[:"]', MODULE.read_text()))
    # Release's authenticated QA-policy resolver is a separate protected
    # source module. Its typed RELEASE_QA_* dispositions must appear in the
    # canonical registry, just like codes emitted by the Release workflow.
    policy_resolver = (
        ROOT / ".github/scripts/independent_source_review_receipt.py"
    ).read_text(encoding="utf-8")
    emitted |= set(re.findall(r'"(RELEASE_QA_[A-Z_]+)"', policy_resolver))
    for wf in (QA_WF, REL_WF):
        text = wf.read_text()
        emitted |= set(re.findall(r"::error::((?:QA|RELEASE)_[A-Z_]+)", text))
        emitted |= set(re.findall(r"::notice::(RELEASE_QA_EVIDENCE_PENDING)", text))
    # RELEASE_ prefixes a re-derived QA finding; register the prefix rule, not each product.
    emitted = {c for c in emitted if c not in {"QA_EVIDENCE_CHECKS"}}
    registry = (ROOT / "artifacts/wow-engine/docs/failure_codes.md").read_text()
    section = registry.split("## Independent QA and Release Authority check codes", 1)[1].split("\n## ", 1)[0]
    registered = set(re.findall(r"^\| `([A-Z_]+)` \|", section, re.M))
    assert emitted == registered, (emitted - registered, registered - emitted)


# Credential isolation regression: GitHub Environments must be owner-configured
# to allow only main. The workflow binds the job to that environment; the
# environment's actual branch restriction is verified separately in GitHub.
def test_each_app_secret_is_isolated_by_main_only_environment():
    for workflow, environment, app_id, secret in (
        (QA_WF, "wow-qa", "WOW_QA_APP_ID", "WOW_QA_APP_PRIVATE_KEY"),
        (REL_WF, "wow-release", "WOW_RELEASE_APP_ID", "WOW_RELEASE_APP_PRIVATE_KEY"),
    ):
        source = workflow.read_text()
        assert ("    environment: " + environment) in source
        assert "ref: ${{ github.sha }}" in source
        assert "vars." + app_id in source
        assert "secrets." + secret in source
        other_secret = "WOW_RELEASE_APP_PRIVATE_KEY" if environment == "wow-qa" else "WOW_QA_APP_PRIVATE_KEY"
        assert "secrets." + other_secret not in source



def test_code_health_does_not_request_qa_app_secret_for_untrusted_pr_code():
    workflow = yaml.load(HEALTH_WF.read_text(), Loader=yaml.BaseLoader)
    job = workflow["jobs"]["code-health"]
    assert "environment" not in job
    steps = {step["name"]: step for step in job["steps"]}
    checkout = steps["Checkout"]["with"]
    assert checkout["ref"] == "${{ github.sha }}"
    assert checkout["persist-credentials"] == "false"
    assert "Mint least-privilege PR-read App token" not in steps
    assert "Enforce lifecycle change-class boundary" not in steps
    assert "Defer lifecycle change-class gate to protected Independent QA" in steps
    source = HEALTH_WF.read_text(encoding="utf-8")
    assert "WOW_QA_APP_PRIVATE_KEY" not in source
    assert steps["Report live release truth without gating this PR"]["env"]["GH_TOKEN"] == "${{ github.token }}"

@pytest.mark.parametrize("wf, var", [(QA_WF, "WOW_QA_APP_ID"), (REL_WF, "WOW_RELEASE_APP_ID")])
def test_unactivated_role_is_skipped_not_red(wf, var):
    job_if = re.search(r"^    if: (.+)$", wf.read_text(), re.M).group(1)
    assert f"vars.{var} != ''" in job_if and "github.repository ==" in job_if


# Adversarial governance: the *source* path of a rename is also a changed path.
# A rename out of a trust root cannot turn a protected mutation into an
# ordinary (autonomously approvable) PR.
@pytest.mark.parametrize("source", [
    ".github/workflows/wow-v17-independent-qa-check.yml",
    ".agents/skills/wow-engineering-independent-review-agent/SKILL.md",
    "artifacts/wow-engine/v17/independent_release_checks.py",
    "artifacts/wow-engine/v17/agent_identity_policy.py",
])
def test_rename_out_of_trust_root_holds_both_qa_and_release(source):
    renamed = [{"filename": "docs/relocated-unprotected-file.md",
                "status": "renamed", "previous_filename": source}]
    ev = m.gather(
        REPO,
        7,
        HEAD,
        fetch=Fake(_gather_routes(files=renamed, changed=1)),
        source_review_resolver=_source_review_resolver,
    )
    assert ev["evidence_errors"] == []
    assert ev["files"] == ["docs/relocated-unprotected-file.md", source]
    ev["check_runs"] = evidence()["check_runs"]
    assert m.qa_findings(evidence(files=("docs/relocated-unprotected-file.md",))) == []
    assert "QA_TRUST_ROOT_OWNER_APPROVAL_MISSING" in m.qa_findings(ev)
    with_qa(ev)
    findings = m.release_findings(ev, qa_app_id=QA_APP, release_app_id=REL_APP)
    assert "RELEASE_QA_TRUST_ROOT_OWNER_APPROVAL_MISSING" in findings


def test_rename_origin_missing_or_invalid_fails_closed():
    for origin in (None, "", 24):
        files = [{"filename": "docs/unprotected.md", "status": "renamed",
                  "previous_filename": origin}]
        ev = m.gather(REPO, 7, HEAD, fetch=Fake(_gather_routes(files=files)))
        assert "FILES_RENAME_ORIGIN_MISSING" in ev["evidence_errors"]
        ev["check_runs"] = evidence()["check_runs"]
        assert "QA_EVIDENCE_INCOMPLETE:FILES_RENAME_ORIGIN_MISSING" in m.qa_findings(ev)
        with_qa(ev)
        assert "RELEASE_QA_EVIDENCE_INCOMPLETE:FILES_RENAME_ORIGIN_MISSING" in m.release_findings(
            ev, qa_app_id=QA_APP, release_app_id=REL_APP)


def test_rename_origin_does_not_hide_truncated_file_listing():
    files = [{"filename": "docs/outside.md", "status": "renamed",
              "previous_filename": ".github/workflows/secure.yml"}]
    ev = m.gather(REPO, 7, HEAD, fetch=Fake(_gather_routes(files=files, changed=2)))
    assert len(ev["files"]) == 2
    assert "FILES_TRUNCATED" in ev["evidence_errors"]
    assert "QA_EVIDENCE_INCOMPLETE:FILES_TRUNCATED" in m.qa_findings(ev)


def test_malformed_file_record_fails_closed():
    ev = m.gather(REPO, 7, HEAD, fetch=Fake(_gather_routes(files=[{"status": "modified"}])))
    assert "FILES_PATH_INVALID" in ev["evidence_errors"]
    assert "QA_EVIDENCE_INCOMPLETE:FILES_PATH_INVALID" in m.qa_findings(ev)


@pytest.mark.parametrize("body", [
    "Incident: #2136", "Incident: 2136",
    "Parent: #1688\nIncident: #2136",
    "Incident: `2136`", "Incident:\t#2136\t",
])
def test_required_qa_canonical_incident_accepts_single_exact_identity(body):
    assert m._canonical_incident_present(body) is True
    assert "QA_CANONICAL_INCIDENT_MISSING_OR_AMBIGUOUS" not in m.qa_findings(
        evidence(body=body)
    )


@pytest.mark.parametrize("body", [
    None, "", "Parent: #2136",
    "Fixes #2136", "Discussion of Incident: #2136",
    "Incident: #0", "Incident: #abc",
    "Incident: #2136\nIncident: #2136",
    "Incident: #2136\nIncident: #2076",
    "Incident: #2136 extra",
    "  Incident: #2136", "\tIncident:\t#2136\t",
    {"body": "Incident: #2136"},
])
def test_missing_or_ambiguous_incident_blocks_required_qa_and_release(body):
    ev = evidence(body=body)
    assert m._canonical_incident_present(body) is False
    assert "QA_CANONICAL_INCIDENT_MISSING_OR_AMBIGUOUS" in m.qa_findings(ev)
    # Release is an independent principal and recomputes QA predicates.
    findings = m.release_findings(ev, qa_app_id=QA_APP, release_app_id=REL_APP)
    assert "RELEASE_QA_CANONICAL_INCIDENT_MISSING_OR_AMBIGUOUS" in findings


def test_real_gather_includes_pr_body_for_required_incident_gate():
    routes = _gather_routes()
    ev = m.gather(REPO, 7, HEAD, fetch=Fake(routes), source_review_resolver=_source_review_resolver)
    assert ev["pr"]["body"] == "Incident: #2136"
    routes[f"repos/{REPO}/pulls/7"][1]["body"] = "Parent: #1688"
    bad = m.gather(REPO, 7, HEAD, fetch=Fake(routes), source_review_resolver=_source_review_resolver)
    assert "QA_CANONICAL_INCIDENT_MISSING_OR_AMBIGUOUS" in m.qa_findings(bad)
