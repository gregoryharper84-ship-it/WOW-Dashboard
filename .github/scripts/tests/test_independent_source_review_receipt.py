from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote
import importlib.util
import json
from pathlib import Path
import sys
from urllib.error import URLError
from urllib.request import Request
from io import BytesIO
from zipfile import ZipFile

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "independent_source_review_receipt.py"
WORKFLOW = Path(__file__).resolve().parents[2] / "workflows" / "wow-v17-independent-qa-check.yml"
spec = importlib.util.spec_from_file_location("independent_source_review_receipt", SCRIPT)
review = importlib.util.module_from_spec(spec)
assert spec and spec.loader
sys.modules[spec.name] = review
spec.loader.exec_module(review)

NOW = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
HEAD = "a" * 40
MAIN = "b" * 40
DIFF = [{
    "filename": "src/fix.py", "previous_filename": None, "status": "modified",
    "patch": "@@ -1 +1 @@\n-a\n+b", "additions": 1, "deletions": 1,
}]
COMMIT_METADATA = {
    "sha": HEAD,
    "commit": {"tree": {"sha": "d" * 40}, "message": "Fix the narrow source issue"},
    "parents": [{"sha": "e" * 40}],
    "author": {"login": "copilot-swe-agent"},
    "committer": {"login": "copilot-swe-agent"},
}
RESULT = {
    "decision": "PASS",
    "summary": "Reviewed the complete diff and found no blocking issue.",
    "reviewed_head_sha": HEAD,
    "reviewed_diff_sha256": review.canonical_diff(DIFF, expected_count=1)[1],
    "reviewed_files": ["src/fix.py"],
    "assessment": {
        "source_review": "PASS",
        "security_review": "PASS",
        "probability_integrity_review": "PASS",
    },
    "findings": [],
}
PRODUCER_RUN = {
    "id": 12345,
    "run_attempt": 1,
    "name": review.WORKFLOW_NAME,
    "workflow_id": review.WORKFLOW_ID,
    "path": review.WORKFLOW_PATH,
    "event": "workflow_dispatch",
    "head_branch": "main",
    "repository": review.CANONICAL_REPOSITORY,
    "head_sha": MAIN,
}
CONSUMER_RUN = {
    **PRODUCER_RUN,
    "name": f"{review.WORKFLOW_NAME} event=workflow_dispatch pr=1822",
    "workflow_id": review.WORKFLOW_ID,
    "repository": {"full_name": review.CANONICAL_REPOSITORY},
    "head_repository": {"full_name": review.CANONICAL_REPOSITORY},
    "status": "completed",
    "conclusion": "success",
}


def pr():
    return {
        "number": 1822,
        "state": "open",
        "draft": False,
        "merged_at": None,
        "changed_files": 1,
        "user": {"id": 123, "login": "copilot-swe-agent"},
        "head": {
            "sha": HEAD,
            "ref": "copilot/fix",
            "repo": {"full_name": review.CANONICAL_REPOSITORY},
        },
        "base": {
            "ref": "main",
            "sha": MAIN,
            "repo": {"full_name": review.CANONICAL_REPOSITORY},
        },
    }


def artifact(*, now=NOW, **overrides):
    value = review.build_artifact(
        repository=review.CANONICAL_REPOSITORY,
        pr=pr(),
        files=DIFF,
        commit=COMMIT_METADATA,
        review_result=RESULT,
        run=PRODUCER_RUN,
        now=now,
    )
    value.update(overrides)
    return value


@pytest.mark.parametrize(
    ("patch", "additions", "deletions", "reason"),
    [
        ("@@ -1,2 +1,2 @@\n-old\n+new", 1, 1, "PATCH_HUNK_INCOMPLETE"),
        ("@@ -1 +1 @@\n-old\n+new\n+omitted", 2, 1, "PATCH_HUNK_OVERFLOW"),
        ("@@ -1 +1 @@\n-old\n+new", 2, 1, "PATCH_COUNTS_MISMATCH"),
        ("@@ -1 +1 @@\n-old", 0, 1, "PATCH_HUNK_INCOMPLETE"),
        ("@@ -1 +1 @@\n-old\n+new\n", 1, 0, "PATCH_COUNTS_MISMATCH"),
        ("diff --git a/src/fix.py b/src/fix.py\n@@ -1 +1 @@\n-old\n+new", 1, 1, "PATCH_HUNK_INVALID"),
    ],
)
def test_patch_hunks_must_match_complete_api_change_counts(patch, additions, deletions, reason):
    file = {**DIFF[0], "patch": patch, "additions": additions, "deletions": deletions}
    with pytest.raises(review.SourceReviewError, match=reason):
        review.canonical_diff([file], expected_count=1)


def test_capture_normalized_commit_metadata_is_accepted_by_build_cli(tmp_path):
    captured = {
        "pr": pr(),
        "files": DIFF,
        "commit": review._commit_metadata(COMMIT_METADATA, expected_head_sha=HEAD),
        "diff_sha256": review.canonical_diff(DIFF, expected_count=1)[1],
    }
    input_path = tmp_path / "captured.json"
    result_path = tmp_path / "result.json"
    run_path = tmp_path / "run.json"
    output_path = tmp_path / "receipt.json"
    input_path.write_text(json.dumps(captured), encoding="utf-8")
    result_path.write_text(json.dumps(RESULT), encoding="utf-8")
    run_path.write_text(json.dumps(PRODUCER_RUN), encoding="utf-8")

    assert review.main([
        "--build", "--input", str(input_path), "--result", str(result_path),
        "--run", str(run_path), "--output", str(output_path),
        "--repository", review.CANONICAL_REPOSITORY, "--pr-number", "1822",
        "--head-sha", HEAD, "--head-ref", "copilot/fix",
    ]) == 0
    receipt = json.loads(output_path.read_text(encoding="utf-8"))
    assert receipt["commit"]["tree_sha"] == "d" * 40
    assert receipt["review"]["decision"] == "PASS"


def test_capture_build_and_local_qa_decision_use_live_producer_context(monkeypatch, tmp_path):
    responses = [
        pr(),
        [{"filename": "src/fix.py", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b",
          "additions": 1, "deletions": 1}],
        COMMIT_METADATA,
        pr(),
    ]

    class Response:
        def __init__(self, payload):
            self.payload = json.dumps(payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, _limit):
            return self.payload

    monkeypatch.setattr(review, "urlopen", lambda *_args, **_kwargs: Response(responses.pop(0)))
    captured = review.capture_pr_evidence(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822,
        expected_head_sha=HEAD,
        token="test-read-only-token",
    )
    input_path = tmp_path / "captured.json"
    result_path = tmp_path / "review.json"
    run_path = tmp_path / "producer-run.json"
    receipt_path = tmp_path / "receipt.json"
    input_path.write_text(json.dumps(captured), encoding="utf-8")
    result_path.write_text(json.dumps({
        **RESULT,
        "reviewed_diff_sha256": captured["diff_sha256"],
        "reviewed_files": ["src/fix.py"],
    }), encoding="utf-8")
    run_path.write_text(json.dumps(PRODUCER_RUN), encoding="utf-8")

    assert review.main([
        "--build", "--input", str(input_path), "--result", str(result_path),
        "--run", str(run_path), "--output", str(receipt_path),
        "--repository", review.CANONICAL_REPOSITORY, "--pr-number", "1822",
        "--head-sha", HEAD, "--head-ref", "copilot/fix",
    ]) == 0
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))

    qa_path = SCRIPT.parents[2] / "artifacts" / "wow-engine" / "v17" / "independent_release_checks.py"
    qa_spec = importlib.util.spec_from_file_location("independent_release_checks_capture_test", qa_path)
    qa = importlib.util.module_from_spec(qa_spec)
    assert qa_spec and qa_spec.loader
    qa_spec.loader.exec_module(qa)
    evidence = {
        "repository": review.CANONICAL_REPOSITORY,
        "pr_number": 1822,
        "expected_head_sha": HEAD,
        "evidence_errors": [],
        "owner_login": "repository-owner",
        "pr": {
            "state": "open", "draft": False, "merged": False, "head_sha": HEAD,
            "body": "Incident: #2136",
            "head_ref": "copilot/fix", "head_repo": review.CANONICAL_REPOSITORY,
            "base_ref": "main", "author": "copilot-swe-agent", "author_id": 123,
        },
        "files": ["src/fix.py"],
        "source_review_paths": ["src/fix.py"],
        "source_review": {
            "artifact_id": 77, "artifact": receipt, "run": PRODUCER_RUN,
            "producer_context": True,
        },
        "qa_review_policy": {
            "mode": "independent",
            "target": {"pr_number": 1822, "head_sha": HEAD, "head_ref": "copilot/fix"},
            "canary_scope": None,
        },
        "independent_review_active": True,
        "current_review_active": False,
        "check_runs": [
            {"id": index, "name": name, "head_sha": HEAD, "status": "completed",
             "conclusion": "success", "app_id": 15368, "completed_at": "2026-10-20T12:00:00Z"}
            for index, name in enumerate(qa.QA_EVIDENCE_CHECKS, start=1)
        ],
        "reviews": [],
    }

    assert qa.decision("qa", qa.qa_findings(evidence), evidence)["conclusion"] == "success"
    evidence["pr"].pop("body")
    missing_incident_findings = qa.qa_findings(evidence)
    assert "QA_CANONICAL_INCIDENT_MISSING_OR_AMBIGUOUS" in missing_incident_findings
    assert qa.decision("qa", missing_incident_findings, evidence)["conclusion"] == "failure"
    evidence["pr"]["body"] = "Incident: #2136"
    evidence["source_review"].pop("producer_context")
    assert any(
        finding.startswith("QA_INDEPENDENT_SOURCE_REVIEW_INVALID:")
        for finding in qa.qa_findings(evidence)
    )


def verify(value, *, run=None, now=NOW, head=HEAD, attempt=1):
    return review.verify_artifact(
        value,
        run=CONSUMER_RUN if run is None else run,
        expected_repository=review.CANONICAL_REPOSITORY,
        expected_pr_number=1822,
        expected_head_sha=head,
        expected_head_ref="copilot/fix",
        expected_attempt=attempt,
        now=now,
    )


def test_source_review_artifact_binds_exact_head_complete_diff_and_trusted_run():
    receipt = artifact()

    verify(receipt)

    assert receipt["schema_version"] == 1
    assert receipt["review"]["decision"] == "PASS"
    assert receipt["diff"]["sha256"] == RESULT["reviewed_diff_sha256"]
    assert receipt["source"]["provider_identity"] == "gemini-generative-api"
    assert receipt["source"]["credential_scope"] == "WOW_QA_REVIEW_GEMINI_API_KEY"


def test_workflow_run_triggered_review_keeps_protected_main_provenance():
    workflow_run = {**PRODUCER_RUN, "event": "workflow_run"}
    receipt = review.build_artifact(
        repository=review.CANONICAL_REPOSITORY,
        pr=pr(),
        files=DIFF,
        commit=COMMIT_METADATA,
        review_result=RESULT,
        run=workflow_run,
        now=NOW,
    )

    verify(receipt, run={
        **CONSUMER_RUN,
        "name": f"{review.WORKFLOW_NAME} event=workflow_run pr=AUTO",
        "event": "workflow_run",
    })

    with pytest.raises(review.SourceReviewError, match="PROVENANCE_MISMATCH|WORKFLOW_RUN_UNTRUSTED"):
        verify(receipt, run={**CONSUMER_RUN, "event": "pull_request"})


def test_current_producer_context_is_validated_without_weakening_completed_run_authentication():
    receipt = artifact()
    review.verify_artifact(
        receipt,
        run=PRODUCER_RUN,
        expected_repository=review.CANONICAL_REPOSITORY,
        expected_pr_number=1822,
        expected_head_sha=HEAD,
        expected_head_ref="copilot/fix",
        producer_context=True,
        now=NOW,
    )
    with pytest.raises(review.SourceReviewError, match="SOURCE_REVIEW_WORKFLOW_RUN_UNTRUSTED"):
        verify(receipt, run=PRODUCER_RUN)


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        (lambda value: value["target"].update(head_sha="c" * 40), "HEAD_MISMATCH"),
        (lambda value: value["target"].update(head_ref="other"), "HEAD_REF_MISMATCH"),
        (lambda value: value["target"].update(pr_number=999), "PR_NUMBER_MISMATCH"),
        (lambda value: value["source"].update(run_id="999"), "RUN_ID_MISMATCH"),
        (lambda value: value["source"].update(run_attempt=2), "RUN_ATTEMPT_MISMATCH"),
        (lambda value: value["source"].update(provider_identity="owner-claim"), "PROVENANCE_MISMATCH"),
        (lambda value: value["source"].update(workflow_path=".github/workflows/other.yml"), "PROVENANCE_MISMATCH"),
        (lambda value: value["review"].update(decision="REJECT"), "REJECTION_EVIDENCE_MISSING"),
        (lambda value: value["diff"].update(sha256="not-a-digest"), "DIGEST_INVALID"),
        (lambda value: value["review"].update(reviewed_files=[]), "FILE_COVERAGE_INCOMPLETE"),
    ],
)
def test_source_review_artifact_mismatches_hold(mutation, reason):
    receipt = artifact()
    mutation(receipt)

    with pytest.raises(review.SourceReviewError, match=reason):
        verify(receipt)


def test_foreign_or_failed_workflow_run_holds():
    for field, value in [
        ("event", "pull_request_target"),
        ("head_branch", "attacker"),
        ("path", ".github/workflows/untrusted.yml"),
        ("workflow_id", review.WORKFLOW_ID + 1),
        ("workflow_id", None),
        ("workflow_id", True),
        ("status", "in_progress"),
        ("conclusion", "failure"),
    ]:
        run = dict(CONSUMER_RUN)
        run[field] = value
        with pytest.raises(review.SourceReviewError):
            verify(artifact(), run=run)

    run = {**CONSUMER_RUN, "head_repository": {"full_name": "fork/WOW-Dashboard"}}
    with pytest.raises(review.SourceReviewError, match="WORKFLOW_RUN_UNTRUSTED"):
        verify(artifact(), run=run)


def test_protected_main_source_checkout_drift_cannot_match_receipt():
    receipt = artifact()
    changed_main = {**CONSUMER_RUN, "head_sha": "c" * 40}
    with pytest.raises(review.SourceReviewError, match="PROVENANCE_MISMATCH"):
        verify(receipt, run=changed_main)


def test_expired_and_future_source_reviews_hold():
    with pytest.raises(review.SourceReviewError, match="EXPIRED_OR_FUTURE"):
        verify(artifact(), now=NOW + timedelta(minutes=30))
    with pytest.raises(review.SourceReviewError, match="EXPIRED_OR_FUTURE"):
        verify(artifact(), now=NOW - timedelta(seconds=1))


def test_replayed_or_duplicate_artifact_inventory_holds():
    name = f"wow-v17-independent-source-review-1822-{HEAD}-12345-1"
    single = [{"id": 77, "name": name, "expired": False, "created_at": NOW.isoformat()}]
    review.verify_unique_artifact_inventory(
        single, prefix=f"wow-v17-independent-source-review-1822-{HEAD}-", expected_artifact_id=77, now=NOW
    )
    with pytest.raises(review.SourceReviewError, match="ARTIFACT_DUPLICATE"):
        review.verify_unique_artifact_inventory(
            single + [{**single[0], "id": 78}],
            prefix=f"wow-v17-independent-source-review-1822-{HEAD}-",
            expected_artifact_id=77,
            now=NOW,
        )
    with pytest.raises(review.SourceReviewError, match="ARTIFACT_REPLAYED"):
        review.verify_unique_artifact_inventory(
            single, prefix=f"wow-v17-independent-source-review-1822-{HEAD}-",
            expected_artifact_id=78, now=NOW,
        )
    with pytest.raises(review.SourceReviewError, match="ARTIFACT_MISSING"):
        review.verify_unique_artifact_inventory(
            [{"id": 77, "name": name, "expired": True, "created_at": NOW.isoformat()}],
            prefix=f"wow-v17-independent-source-review-1822-{HEAD}-",
            expected_artifact_id=77,
            now=NOW,
        )
    review.verify_unique_artifact_inventory(
        single + [{"id": 78, "name": name + "-old", "expired": False,
                   "created_at": (NOW - timedelta(minutes=30)).isoformat()}],
        prefix=f"wow-v17-independent-source-review-1822-{HEAD}-",
        expected_artifact_id=77,
        now=NOW,
    )


def test_current_review_resolution_verifies_zip_run_and_unique_fresh_artifact():
    receipt = artifact(now=NOW)
    artifact_bytes = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()
    checksum = review.hashlib.sha256(artifact_bytes).hexdigest()
    archive = BytesIO()
    with ZipFile(archive, "w") as zip_file:
        zip_file.writestr("wow-v17-independent-source-review.json", artifact_bytes)
        zip_file.writestr("wow-v17-independent-source-review.json.sha256", checksum + "\n")
    name = f"wow-v17-independent-source-review-1822-{HEAD}-12345-1"
    record = {"id": 77, "name": name, "expired": False, "created_at": NOW.isoformat()}
    metadata = {
        "id": 77,
        "name": name,
        "expired": False,
        "workflow_run": {"id": 12345},
    }
    exact = f"/actions/artifacts?name={name}&per_page=100&page=1"
    routes = {
        "/actions/artifacts?per_page=100&page=1": {"artifacts": [record]},
        exact: {"artifacts": [record]},
        "/actions/artifacts/77": metadata,
        "/actions/runs/12345": CONSUMER_RUN,
    }

    resolved = review.resolve_current_source_review(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822,
        head_sha=HEAD,
        head_ref="copilot/fix",
        token="read-only",
        now=NOW,
        get_json=_index_aware_fetch(routes),
        download_artifact=lambda artifact_id: archive.getvalue() if artifact_id == 77 else b"",
    )
    assert resolved["artifact_id"] == 77
    assert resolved["artifact"] == receipt
    assert resolved["run"] == CONSUMER_RUN

    routes["/actions/artifacts?per_page=100&page=1"] = {
        "artifacts": [record, {**record, "id": 78}]
    }
    routes[exact] = {"artifacts": [record, {**record, "id": 78}]}
    with pytest.raises(review.SourceReviewError, match="ARTIFACT_DUPLICATE"):
        review.resolve_current_source_review(
            repository=review.CANONICAL_REPOSITORY,
            pr_number=1822,
            head_sha=HEAD,
            head_ref="copilot/fix",
            token="read-only",
            now=NOW,
            get_json=_index_aware_fetch(routes),
            download_artifact=lambda artifact_id: archive.getvalue(),
        )


def test_resolve_current_source_review_zero_matches_is_typed_missing():
    routes = {"/actions/artifacts?per_page=100&page=1": {"artifacts": []}}
    with pytest.raises(review.SourceReviewError, match="ARTIFACT_MISSING"):
        review.resolve_current_source_review(
            repository=review.CANONICAL_REPOSITORY,
            pr_number=1822,
            head_sha=HEAD,
            head_ref="copilot/fix",
            token="read-only",
            now=NOW,
            get_json=_index_aware_fetch(routes),
            download_artifact=lambda _artifact_id: b"",
        )


def test_resolve_current_source_review_download_failure_holds_after_unique_match():
    receipt = artifact(now=NOW)
    name = f"wow-v17-independent-source-review-1822-{HEAD}-12345-1"
    record = {"id": 77, "name": name, "expired": False, "created_at": NOW.isoformat()}
    metadata = {
        "id": 77,
        "name": name,
        "expired": False,
        "workflow_run": {"id": 12345},
    }
    routes = {
        "/actions/artifacts?per_page=100&page=1": {"artifacts": [record]},
        f"/actions/artifacts?name={name}&per_page=100&page=1": {"artifacts": [record]},
        "/actions/artifacts/77": metadata,
    }

    def boom(_artifact_id):
        raise review.SourceReviewError("SOURCE_REVIEW_ARTIFACT_DOWNLOAD_FAILED")

    with pytest.raises(review.SourceReviewError, match="ARTIFACT_DOWNLOAD_FAILED"):
        review.resolve_current_source_review(
            repository=review.CANONICAL_REPOSITORY,
            pr_number=1822,
            head_sha=HEAD,
            head_ref="copilot/fix",
            token="read-only",
            now=NOW,
            get_json=_index_aware_fetch(routes),
            download_artifact=boom,
        )
    assert receipt["review"]["decision"] in {"PASS", "REJECT"}


def test_review_resolution_ignores_prior_distinct_run_artifacts():
    latest = review.build_artifact(
        repository=review.CANONICAL_REPOSITORY,
        pr=pr(),
        files=DIFF,
        commit=COMMIT_METADATA,
        review_result=RESULT,
        run={**PRODUCER_RUN, "id": 12346},
        now=NOW,
    )
    payload = (json.dumps(latest, sort_keys=True, indent=2) + "\n").encode()
    archive = BytesIO()
    with ZipFile(archive, "w") as zip_file:
        zip_file.writestr("wow-v17-independent-source-review.json", payload)
        zip_file.writestr(
            "wow-v17-independent-source-review.json.sha256",
            review.hashlib.sha256(payload).hexdigest() + "\n",
        )
    records = [
        {"id": 77, "name": f"wow-v17-independent-source-review-1822-{HEAD}-12345-1",
         "expired": False, "created_at": (NOW - timedelta(minutes=2)).isoformat()},
        {"id": 78, "name": f"wow-v17-independent-source-review-1822-{HEAD}-12346-1",
         "expired": False, "created_at": NOW.isoformat()},
    ]
    run = {**CONSUMER_RUN, "id": 12346}
    latest_name = records[1]["name"]
    routes = {
        "/actions/artifacts?per_page=100&page=1": {"artifacts": records},
        f"/actions/artifacts?name={latest_name}&per_page=100&page=1": {
            "artifacts": [records[1]],
        },
        "/actions/artifacts/78": {
            "id": 78, "name": latest_name, "expired": False,
            "workflow_run": {"id": 12346},
        },
        "/actions/runs/12346": run,
    }

    resolved = review.resolve_current_source_review(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822,
        head_sha=HEAD,
        head_ref="copilot/fix",
        token="read-only",
        now=NOW,
        get_json=_index_aware_fetch(routes),
        download_artifact=lambda artifact_id: archive.getvalue() if artifact_id == 78 else b"",
    )

    assert resolved["artifact_id"] == 78
    assert resolved["artifact"] == latest


def test_review_requires_complete_untruncated_diff_and_exact_file_coverage():
    with pytest.raises(review.SourceReviewError, match="PATCH_MISSING"):
        review.canonical_diff(
            [{
                "filename": "src/fix.py", "previous_filename": None, "status": "modified",
                "patch": None, "additions": 1, "deletions": 1,
            }],
            expected_count=1,
        )
    with pytest.raises(review.SourceReviewError, match="DIFF_INCOMPLETE"):
        review.canonical_diff([], expected_count=1)
    with pytest.raises(review.SourceReviewError, match="DIFF_LIMIT_EXCEEDED"):
        review.canonical_diff(DIFF, expected_count=review.MAX_DIFF_FILES + 1)
    bad_result = {**RESULT, "reviewed_files": ["not-the-reviewed-file"]}
    with pytest.raises(review.SourceReviewError, match="FILE_COVERAGE_INCOMPLETE"):
        review.build_artifact(
            repository=review.CANONICAL_REPOSITORY,
            pr=pr(),
            files=DIFF,
            commit=COMMIT_METADATA,
            review_result=bad_result,
            run=PRODUCER_RUN,
            now=NOW,
        )


def test_critical_finding_requires_reject():
    result = {
        **RESULT,
        "findings": [{
            "severity": "high", "file": "src/fix.py",
            "detail": "Potential blocker.", "evidence": "Observed in diff.",
        }],
    }
    with pytest.raises(review.SourceReviewError, match="HIGH_FINDING_NOT_REJECTED"):
        review.build_artifact(
            repository=review.CANONICAL_REPOSITORY,
            pr=pr(),
            files=DIFF,
            commit=COMMIT_METADATA,
            review_result=result,
            run=PRODUCER_RUN,
            now=NOW,
        )


def test_authenticated_rejection_receipt_remains_verifiable_for_downstream_failure():
    rejected = {
        **RESULT,
        "decision": "REJECT",
        "summary": "The security assessment found a blocker.",
        "assessment": {
            "source_review": "PASS",
            "security_review": "FAIL",
            "probability_integrity_review": "PASS",
        },
        "findings": [{
            "severity": "high", "file": "src/fix.py",
            "detail": "Security invariant weakened.", "evidence": "The patch disables a check.",
        }],
    }
    result = review.build_artifact(
        repository=review.CANONICAL_REPOSITORY,
        pr=pr(),
        files=DIFF,
        commit=COMMIT_METADATA,
        review_result=rejected,
        run=PRODUCER_RUN,
        now=NOW,
    )
    assert result["review"]["decision"] == "REJECT"
    verify(result)


def test_artifact_checksum_is_verified_by_cli(tmp_path):
    decision = artifact(now=datetime.now(timezone.utc))
    path = tmp_path / "decision.json"
    review.write_artifact(decision, path)
    run_path = tmp_path / "run.json"
    run_path.write_text(json.dumps(CONSUMER_RUN), encoding="utf-8")

    result = review.main([
        "--verify", "--artifact", str(path), "--run", str(run_path),
        "--repository", review.CANONICAL_REPOSITORY, "--pr-number", "1822",
        "--head-sha", HEAD, "--head-ref", "copilot/fix", "--attempt", "1",
    ])
    assert result == 0

    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    result = review.main([
        "--verify", "--artifact", str(path), "--run", str(run_path),
        "--repository", review.CANONICAL_REPOSITORY, "--pr-number", "1822",
        "--head-sha", HEAD, "--head-ref", "copilot/fix", "--attempt", "1",
    ])
    assert result == 1


def test_provider_advisory_policy_mode_is_accepted_and_verified():
    policy = review.build_qa_review_policy(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822,
        head_sha=HEAD,
        head_ref="copilot/fix",
        mode="provider_advisory",
        run=PRODUCER_RUN,
        now=NOW,
    )
    assert policy["mode"] == "provider_advisory"
    assert policy["canary_scope"] is None
    review.verify_qa_review_policy(
        policy,
        run=CONSUMER_RUN,
        expected_repository=review.CANONICAL_REPOSITORY,
        expected_pr_number=1822,
        expected_head_sha=HEAD,
        expected_attempt=1,
        now=NOW,
    )


def qa_policy(mode="independent", *, now=NOW, event=None):
    run = PRODUCER_RUN if event is None else {**PRODUCER_RUN, "event": event}
    return review.build_qa_review_policy(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822,
        head_sha=HEAD,
        head_ref="copilot/fix",
        mode=mode,
        run=run,
        now=now,
    )


def qa_policy_archive(policy):
    archive = BytesIO()
    payload = (json.dumps(policy, sort_keys=True, indent=2) + "\n").encode()
    with ZipFile(archive, "w") as bundle:
        bundle.writestr(review.QA_POLICY_ARTIFACT_NAME, payload)
        bundle.writestr(
            review.QA_POLICY_ARTIFACT_NAME + ".sha256",
            __import__("hashlib").sha256(payload).hexdigest() + "\n",
        )
    return archive.getvalue()


def qa_policy_routes(policy=None):
    policy = policy or qa_policy(now=datetime.now(timezone.utc) - timedelta(minutes=1))
    created = policy["created_at_utc"]
    artifact_id = 778
    name = f"wow-v17-qa-policy-{PRODUCER_RUN['id']}-{PRODUCER_RUN['run_attempt']}"
    api_run = {
        **CONSUMER_RUN,
        "id": PRODUCER_RUN["id"],
        "run_attempt": PRODUCER_RUN["run_attempt"],
    }
    metadata = {
        "id": artifact_id,
        "name": name,
        "expired": False,
        "created_at": created,
        "workflow_run": {"id": PRODUCER_RUN["id"]},
    }
    return {
        f"/actions/runs/{PRODUCER_RUN['id']}": api_run,
        f"/actions/runs/{PRODUCER_RUN['id']}/artifacts?per_page=100&page=1": {
            "artifacts": [metadata],
        },
        f"/actions/artifacts/{artifact_id}": metadata,
        "/pulls/1822": pr(),
    }, qa_policy_archive(policy)


def test_qa_policy_artifact_authenticates_exact_run_mode_target_and_freshness():
    routes, archive = qa_policy_routes()
    resolved = review.resolve_qa_review_policy(
        repository=review.CANONICAL_REPOSITORY,
        run_id=PRODUCER_RUN["id"],
        run_attempt=1,
        token="read-only",
        expected_pr_number=1822,
        now=datetime.now(timezone.utc),
        get_json=_index_aware_fetch(routes),
        download_artifact=lambda artifact_id: archive if artifact_id == 778 else b"",
    )
    assert resolved["artifact_id"] == 778
    assert resolved["policy"]["mode"] == "independent"
    assert resolved["policy"]["target"] == {
        "pr_number": 1822, "head_sha": HEAD, "head_ref": "copilot/fix",
    }


@pytest.mark.parametrize(("state", "head", "merged_at"), [
    ("open", MAIN, None),  # Observed #2426: source head advanced after QA.
    ("closed", HEAD, "2026-11-04T16:41:00Z"),
    ("closed", MAIN, None),
])
def test_release_only_superseded_qa_is_neutral_after_authentic_policy(state, head, merged_at):
    routes, archive = qa_policy_routes()
    target = pr()
    target["state"] = state
    target["head"]["sha"] = head
    target["merged_at"] = merged_at
    routes["/pulls/1822"] = target
    kwargs = dict(
        repository=review.CANONICAL_REPOSITORY,
        run_id=PRODUCER_RUN["id"], run_attempt=1, token="read-only",
        now=datetime.now(timezone.utc), get_json=_index_aware_fetch(routes),
        download_artifact=lambda artifact_id: archive,
    )
    # The strict verifier remains fail-closed for every stale source.
    with pytest.raises(review.SourceReviewError, match="QA_POLICY_TARGET_NO_LONGER_CURRENT"):
        review.resolve_qa_review_policy(**kwargs)
    neutral = review.resolve_qa_review_policy(
        **kwargs, allow_superseded_target=True,
    )
    assert neutral["disposition"] == "neutral"
    assert neutral["reason"] == "RELEASE_QA_SOURCE_PR_SUPERSEDED"
    assert neutral["policy"]["target"]["head_sha"] == HEAD


@pytest.mark.parametrize(("change", "value"), [
    ("head.repo", {"full_name": "foreign/repository"}),
    ("base.ref", "development"),
    ("head.sha", "not-a-sha"),
])
def test_release_superseded_qa_never_neutralizes_foreign_or_invalid_target(change, value):
    routes, archive = qa_policy_routes()
    target = pr()
    target["head"]["sha"] = MAIN
    if change == "head.repo":
        target["head"]["repo"] = value
    elif change == "base.ref":
        target["base"]["ref"] = value
    else:
        target["head"]["sha"] = value
    routes["/pulls/1822"] = target
    with pytest.raises(review.SourceReviewError, match="QA_POLICY_TARGET_NO_LONGER_CURRENT"):
        review.resolve_qa_review_policy(
            repository=review.CANONICAL_REPOSITORY,
            run_id=PRODUCER_RUN["id"], run_attempt=1, token="read-only",
            now=datetime.now(timezone.utc), get_json=_index_aware_fetch(routes),
            download_artifact=lambda artifact_id: archive,
            allow_superseded_target=True,
        )


def test_release_superseded_mode_does_not_neutralize_current_exact_head():
    routes, archive = qa_policy_routes()
    current = review.resolve_qa_review_policy(
        repository=review.CANONICAL_REPOSITORY,
        run_id=PRODUCER_RUN["id"], run_attempt=1, token="read-only",
        now=datetime.now(timezone.utc), get_json=_index_aware_fetch(routes),
        download_artifact=lambda artifact_id: archive,
        allow_superseded_target=True,
    )
    assert current["policy"]["target"]["head_sha"] == HEAD
    assert "disposition" not in current


def test_qa_policy_cli_writes_bounded_exact_target_receipt_and_checksum(tmp_path):
    policy = qa_policy("canary")
    run_path = tmp_path / "run.json"
    run_path.write_text(json.dumps(PRODUCER_RUN), encoding="utf-8")
    output = tmp_path / review.QA_POLICY_ARTIFACT_NAME
    result = review.main([
        "--write-policy", "--run", str(run_path), "--output", str(output),
        "--repository", review.CANONICAL_REPOSITORY, "--pr-number", "1822",
        "--head-sha", HEAD, "--head-ref", "copilot/fix", "--attempt", "1",
        "--policy-mode", "canary",
    ])
    assert result == 0
    written = json.loads(output.read_text(encoding="utf-8"))
    assert written["mode"] == "canary" and written["canary_scope"] == policy["canary_scope"]
    assert output.with_suffix(output.suffix + ".sha256").read_text().strip()


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("workflow_id", 1, "QA_POLICY_RUN_PROVENANCE_MISMATCH"),
    ("workflow_id", None, "QA_POLICY_RUN_PROVENANCE_MISMATCH"),
    ("workflow_id", True, "QA_POLICY_RUN_PROVENANCE_MISMATCH"),
    ("path", ".github/workflows/other.yml", "QA_POLICY_RUN_PROVENANCE_MISMATCH"),
    ("event", "pull_request_target", "QA_POLICY_RUN_PROVENANCE_MISMATCH"),
    ("head_sha", "c" * 40, "QA_POLICY_RUN_PROVENANCE_MISMATCH"),
    ("repository", {"full_name": "fork/WOW-Dashboard"}, "QA_POLICY_RUN_PROVENANCE_MISMATCH"),
    ("head_repository", {"full_name": "fork/WOW-Dashboard"}, "QA_POLICY_RUN_PROVENANCE_MISMATCH"),
    ("head_branch", "feature", "QA_POLICY_RUN_PROVENANCE_MISMATCH"),
    ("conclusion", "cancelled", "QA_POLICY_RUN_PROVENANCE_MISMATCH"),
    ("run_attempt", 2, "QA_POLICY_RUN_ATTEMPT_MISMATCH"),
])
def test_qa_policy_rejects_foreign_failed_or_replayed_producer_run(field, value, reason):
    routes, archive = qa_policy_routes()
    routes[f"/actions/runs/{PRODUCER_RUN['id']}"][field] = value
    with pytest.raises(review.SourceReviewError, match=reason):
        review.resolve_qa_review_policy(
            repository=review.CANONICAL_REPOSITORY,
            run_id=PRODUCER_RUN["id"],
            run_attempt=1,
            token="read-only",
            now=datetime.now(timezone.utc),
            get_json=_index_aware_fetch(routes),
            download_artifact=lambda artifact_id: archive,
        )


@pytest.mark.parametrize(
    ("event", "display_name"),
    [
        ("workflow_dispatch", f"{review.WORKFLOW_NAME} event=workflow_dispatch pr=1963"),
        ("workflow_run", f"{review.WORKFLOW_NAME} event=workflow_run pr=AUTO"),
    ],
)
def test_qa_policy_accepts_dynamic_run_name_for_trusted_workflow(event, display_name):
    routes, archive = qa_policy_routes(
        qa_policy(now=datetime.now(timezone.utc) - timedelta(minutes=1), event=event)
    )
    run = routes[f"/actions/runs/{PRODUCER_RUN['id']}"]
    run["name"] = display_name
    run["event"] = event
    resolved = review.resolve_qa_review_policy(
        repository=review.CANONICAL_REPOSITORY,
        run_id=PRODUCER_RUN["id"],
        run_attempt=1,
        token="read-only",
        expected_pr_number=1822,
        now=datetime.now(timezone.utc),
        get_json=_index_aware_fetch(routes),
        download_artifact=lambda artifact_id: archive,
    )
    assert resolved["run"]["name"] == display_name
    assert resolved["policy"]["source"]["head_sha"] == MAIN


@pytest.mark.parametrize(("field", "value"), [
    ("workflow_name", "foreign-workflow"),
    ("workflow_path", ".github/workflows/other.yml"),
    ("event", "pull_request_target"),
    ("head_sha", "c" * 40),
    ("repository", "fork/WOW-Dashboard"),
    ("run_id", "99999"),
])
def test_qa_policy_rejects_fabricated_source_provenance(field, value):
    policy = qa_policy(now=datetime.now(timezone.utc) - timedelta(minutes=1))
    policy["source"][field] = value
    routes, archive = qa_policy_routes(policy)
    with pytest.raises(review.SourceReviewError, match="QA_POLICY_RUN_PROVENANCE_MISMATCH"):
        review.resolve_qa_review_policy(
            repository=review.CANONICAL_REPOSITORY,
            run_id=PRODUCER_RUN["id"],
            run_attempt=1,
            token="read-only",
            now=datetime.now(timezone.utc),
            get_json=_index_aware_fetch(routes),
            download_artifact=lambda artifact_id: archive,
        )


def test_qa_policy_can_be_resolved_from_completed_failed_run_to_report_qa_failure():
    routes, archive = qa_policy_routes()
    routes[f"/actions/runs/{PRODUCER_RUN['id']}"]["conclusion"] = "failure"

    resolved = review.resolve_qa_review_policy(
        repository=review.CANONICAL_REPOSITORY,
        run_id=PRODUCER_RUN["id"],
        run_attempt=1,
        token="read-only",
        expected_pr_number=1822,
        now=datetime.now(timezone.utc),
        get_json=_index_aware_fetch(routes),
        download_artifact=lambda artifact_id: archive if artifact_id == 778 else b"",
    )

    assert resolved["policy"]["mode"] == "independent"
    assert resolved["run"]["conclusion"] == "failure"


@pytest.mark.parametrize(("mutation", "reason"), [
    (lambda routes, record: routes.update({
        f"/actions/runs/{PRODUCER_RUN['id']}/artifacts?per_page=100&page=1": {"artifacts": []},
    }), "QA_POLICY_ARTIFACT_DUPLICATE_OR_MISSING"),
    (lambda routes, record: routes.update({
        f"/actions/runs/{PRODUCER_RUN['id']}/artifacts?per_page=100&page=1": {"artifacts": [record, record]},
    }), "QA_POLICY_ARTIFACT_DUPLICATE_OR_MISSING"),
    (lambda routes, record: record.update(expired=True), "QA_POLICY_ARTIFACT_EXPIRED"),
])
def test_qa_policy_rejects_missing_duplicate_or_expired_artifacts(mutation, reason):
    routes, archive = qa_policy_routes()
    key = f"/actions/runs/{PRODUCER_RUN['id']}/artifacts?per_page=100&page=1"
    record = routes[key]["artifacts"][0]
    mutation(routes, record)
    with pytest.raises(review.SourceReviewError, match=reason):
        review.resolve_qa_review_policy(
            repository=review.CANONICAL_REPOSITORY,
            run_id=PRODUCER_RUN["id"],
            run_attempt=1,
            token="read-only",
            now=datetime.now(timezone.utc),
            get_json=_index_aware_fetch(routes),
            download_artifact=lambda artifact_id: archive,
        )


@pytest.mark.parametrize("conclusion", ["success", "failure"])
def test_main_scoped_admission_neutralizes_absent_qa_policy_artifact(conclusion):
    """Automatic workflow_run admission must not add a red main-tip check.

    Until 2026-11-25 (when Render's ``checksPass`` auto-deploy was retired)
    such a check blocked deploys of the protected-main commit; the spurious
    failure is unwanted regardless. Observed on main tip e82af6a (2026-11-10):
    upstream QA failed before uploading wow-v17-qa-policy-{run}-{attempt}
    (TARGET_PR_IDENTITY_MISMATCH on draft/retargeted #2559). Strict resolve
    still fails closed; only the opt-in main-scoped callback may exit neutral
    with no Release check.
    """
    routes, archive = qa_policy_routes()
    # Both successful and failed authenticated QA producers may have no policy;
    # neither outcome must create a main-scoped Release failure or approval.
    routes[f"/actions/runs/{PRODUCER_RUN['id']}"]["conclusion"] = conclusion
    routes[f"/actions/runs/{PRODUCER_RUN['id']}/artifacts?per_page=100&page=1"] = {
        "artifacts": [],
    }
    kwargs = dict(
        repository=review.CANONICAL_REPOSITORY,
        run_id=PRODUCER_RUN["id"],
        run_attempt=1,
        token="read-only",
        now=datetime.now(timezone.utc),
        get_json=_index_aware_fetch(routes),
        download_artifact=lambda artifact_id: archive,
    )
    with pytest.raises(
        review.SourceReviewError, match="QA_POLICY_ARTIFACT_DUPLICATE_OR_MISSING",
    ):
        review.resolve_qa_review_policy(**kwargs)
    neutral = review.resolve_qa_review_policy(
        **kwargs, allow_superseded_target=True,
    )
    assert neutral == {
        "disposition": "neutral",
        "reason": "RELEASE_QA_POLICY_ARTIFACT_ABSENT",
    }
    # Duplicate inventory remains fail-closed even for the main-scoped opt-in.
    routes[f"/actions/runs/{PRODUCER_RUN['id']}/artifacts?per_page=100&page=1"] = {
        "artifacts": [
            {"id": 778, "name": f"wow-v17-qa-policy-{PRODUCER_RUN['id']}-1", "expired": False,
             "created_at": "2026-11-04T16:40:00Z"},
            {"id": 779, "name": f"wow-v17-qa-policy-{PRODUCER_RUN['id']}-1", "expired": False,
             "created_at": "2026-11-04T16:40:01Z"},
        ],
    }
    with pytest.raises(
        review.SourceReviewError, match="QA_POLICY_ARTIFACT_DUPLICATE_OR_MISSING",
    ):
        review.resolve_qa_review_policy(**kwargs, allow_superseded_target=True)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("workflow_id", 1),
        ("path", ".github/workflows/foreign.yml"),
        ("event", "pull_request_target"),
        ("head_branch", "feature/foreign"),
        ("head_sha", "not-a-sha"),
        ("repository", {"full_name": "foreign/WOW-Dashboard"}),
        ("head_repository", {"full_name": "foreign/WOW-Dashboard"}),
        ("status", "in_progress"),
        ("conclusion", "cancelled"),
    ],
)
def test_missing_policy_neutral_requires_authenticated_qa_run(field, value):
    """Foreign or unfinished producer evidence can never become neutral."""
    routes, archive = qa_policy_routes()
    run_id = PRODUCER_RUN["id"]
    routes[f"/actions/runs/{run_id}/artifacts?per_page=100&page=1"] = {
        "artifacts": [],
    }
    routes[f"/actions/runs/{run_id}"][field] = value
    with pytest.raises(
        review.SourceReviewError, match="QA_POLICY_RUN_PROVENANCE_MISMATCH",
    ):
        review.resolve_qa_review_policy(
            repository=review.CANONICAL_REPOSITORY,
            run_id=run_id,
            run_attempt=1,
            token="read-only",
            now=datetime.now(timezone.utc),
            get_json=_index_aware_fetch(routes),
            download_artifact=lambda artifact_id: archive,
            allow_superseded_target=True,
        )


def test_qa_policy_rejects_pr_movement_checksum_and_canary_scope_replay():
    routes, archive = qa_policy_routes()
    moved_pr = pr()
    moved_pr["head"]["sha"] = MAIN
    routes["/pulls/1822"] = moved_pr
    with pytest.raises(review.SourceReviewError, match="QA_POLICY_TARGET_NO_LONGER_CURRENT"):
        review.resolve_qa_review_policy(
            repository=review.CANONICAL_REPOSITORY,
            run_id=PRODUCER_RUN["id"],
            run_attempt=1,
            token="read-only",
            now=datetime.now(timezone.utc),
            get_json=_index_aware_fetch(routes),
            download_artifact=lambda artifact_id: archive,
        )

    canary = qa_policy("canary")
    canary["canary_scope"]["head_sha"] = MAIN
    with pytest.raises(review.SourceReviewError, match="QA_POLICY_CANARY_SCOPE_MISMATCH"):
        review.verify_qa_review_policy(
            canary,
            run=CONSUMER_RUN,
            expected_repository=review.CANONICAL_REPOSITORY,
            expected_pr_number=1822,
            expected_head_sha=HEAD,
            expected_attempt=1,
            now=NOW,
        )


def test_workflow_integrates_read_only_review_in_protected_qa_boundary():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    parsed = __import__("yaml").load(workflow, Loader=__import__("yaml").BaseLoader)
    steps = parsed["jobs"]["qa"]["steps"]
    recheck = next(step for step in steps
                   if step.get("name") == "Recheck PR head and diff after review")
    review_step = next(step for step in steps
                       if step.get("name") == "Run isolated read-only Gemini semantic review")
    publisher_step = next(step for step in steps
                          if step.get("name") == "Mint checks-only App token")
    dedicated_app_step = next(step for step in steps
                              if step.get("name") == "Mint dedicated semantic reviewer App token")

    assert "github.ref == 'refs/heads/main'" in workflow
    # Preserve the four bounded native regression admission triggers;
    # trusted governance gate was deliberately removed to prevent QA loops.
    assert parsed["on"]["workflow_run"]["workflows"] == [
        "wow-verify", "wow-engine-verify", "wow-v17-rapid-repair",
        "wow-v17-change-impact-gate",
    ]
    assert parsed["on"]["workflow_run"]["types"] == ["completed"]
    assert "actions: read" in workflow
    assert "environment: wow-qa" in workflow
    assert "WOW_QA_REVIEW_GEMINI_API_KEY" in workflow
    assert "WOW_QA_GEMINI_FREE_TIER_CONFIRMED" in workflow
    assert "QA_REVIEW_PROVIDER_CREDENTIAL_MISSING" in workflow
    assert "ref: ${{ github.sha }}" in workflow
    assert '--arg repository "$GITHUB_REPOSITORY" --arg head_sha "$GITHUB_SHA"' in workflow
    assert "WOW_QA_INDEPENDENT_REVIEW_ACTIVE" in workflow
    assert "WOW_QA_INDEPENDENT_REVIEW_CANARY_PR" in workflow
    assert "WOW_QA_INDEPENDENT_REVIEW_CANARY_SHA" in workflow
    assert "mode=provider_advisory" in workflow
    assert "advisory_review=" in workflow
    assert "QA_PROVIDER_ADVISORY_INFERENCE_ABSENT" in workflow
    assert "Select exact-head review policy" in workflow
    assert "wow-v17-qa-policy-${{ github.run_id }}-${{ github.run_attempt }}" in workflow
    assert "independent_review_canary" in workflow
    assert "wow_v28_gemini_qa_bridge.py review" in review_step["run"]
    assert review_step["env"]["WOW_QA_REVIEW_GEMINI_API_KEY"] == (
        "${{ secrets.WOW_QA_REVIEW_GEMINI_API_KEY }}"
    )
    assert "WOW_QA_APP_PRIVATE_KEY" not in str(review_step)
    assert publisher_step["with"]["permission-checks"] == "write"
    assert dedicated_app_step["with"]["permission-pull-requests"] == "write"
    assert "permission-checks" not in dedicated_app_step["with"]
    assert "wow_v28_gemini_qa_bridge.py attest" in workflow
    assert "wow_v28_gemini_qa_bridge.py verify" in workflow
    assert "WOW_QA_REVIEW_OPENAI_API_KEY" not in workflow
    assert "uses: ./.github/actions/wow-chatgpt-agent" not in workflow
    assert "write" not in parsed["permissions"].values()
    assert "write" not in (parsed["jobs"]["qa"].get("permissions") or {}).values()
    assert "checkout.*inputs" not in workflow
    assert "retention-days: 1" in workflow
    assert "github.run_id" in workflow and "github.run_attempt" in workflow
    assert recheck["env"]["PR_NUMBER"] == "${{ steps.target.outputs.pr_number }}"
    assert recheck["env"]["EXPECTED_HEAD_SHA"] == "${{ steps.target.outputs.head_sha }}"


def test_capture_uses_read_only_api_and_rejects_head_movement(monkeypatch):
    responses = [
        {
            "number": 1822, "state": "open", "draft": False, "merged_at": None,
            "changed_files": 1, "user": {"id": 123, "login": "copilot-swe-agent"},
            "head": {"sha": HEAD, "ref": "copilot/fix", "repo": {"full_name": review.CANONICAL_REPOSITORY}},
            "base": {"ref": "main", "sha": MAIN, "repo": {"full_name": review.CANONICAL_REPOSITORY}},
        },
        [{
            "filename": "src/fix.py", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b",
            "additions": 1, "deletions": 1,
            "sha": "not-used", "blob_url": "https://example.invalid",
        }],
        {
            "sha": HEAD, "commit": {"tree": {"sha": "d" * 40}, "message": "Fix"},
            "parents": [{"sha": "e" * 40}], "author": {"login": "copilot-swe-agent"},
            "committer": {"login": "copilot-swe-agent"},
        },
        {
            "number": 1822, "state": "open", "draft": False, "merged_at": None,
            "changed_files": 1, "user": {"id": 123, "login": "copilot-swe-agent"},
            "head": {"sha": HEAD, "ref": "copilot/fix", "repo": {"full_name": review.CANONICAL_REPOSITORY}},
            "base": {"ref": "main", "sha": MAIN, "repo": {"full_name": review.CANONICAL_REPOSITORY}},
        },
    ]
    stable_pr = responses[0]
    requests = []

    class Response:
        def __init__(self, payload):
            self.payload = json.dumps(payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, _limit):
            return self.payload

    def fake_urlopen(request, timeout):
        requests.append(request)
        assert timeout == 30
        assert request.get_method() == "GET"
        assert request.headers["Authorization"] == "token test-read-only-token"
        return Response(responses.pop(0))

    monkeypatch.setattr(review, "urlopen", fake_urlopen)
    captured = review.capture_pr_evidence(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822,
        expected_head_sha=HEAD,
        token="test-read-only-token",
    )
    assert len(requests) == 4
    assert requests[2].full_url.endswith(f"/commits/{HEAD}")
    assert captured["files"][0]["previous_filename"] is None

    moved = {
        "number": 1822, "state": "open", "draft": False, "merged_at": None,
        "changed_files": 1, "user": {"id": 123, "login": "copilot-swe-agent"},
        "head": {"sha": "c" * 40, "ref": "copilot/fix", "repo": {"full_name": review.CANONICAL_REPOSITORY}},
        "base": {"ref": "main", "sha": MAIN, "repo": {"full_name": review.CANONICAL_REPOSITORY}},
    }
    responses.extend([stable_pr, [{
        "filename": "src/fix.py", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b",
        "additions": 1, "deletions": 1,
    }], COMMIT_METADATA, moved])
    with pytest.raises(review.SourceReviewError, match="PR_IDENTITY_MISMATCH"):
        review.capture_pr_evidence(
            repository=review.CANONICAL_REPOSITORY,
            pr_number=1822,
            expected_head_sha=HEAD,
            token="test-read-only-token",
        )


def test_capture_api_unavailability_is_typed_and_does_not_echo_credentials(monkeypatch, capsys):
    def unavailable(_request, timeout):
        raise URLError("test failure")

    monkeypatch.setattr(review, "urlopen", unavailable)
    with pytest.raises(review.SourceReviewError, match="GITHUB_API_UNAVAILABLE"):
        review.capture_pr_evidence(
            repository=review.CANONICAL_REPOSITORY,
            pr_number=1822,
            expected_head_sha=HEAD,
            token="must-not-be-logged",
        )
    assert "must-not-be-logged" not in capsys.readouterr().out


def test_all_receipt_consumers_can_rederive_source_run_and_artifact_provenance(monkeypatch):
    source_artifact = artifact()
    artifact_id = 77
    artifact_name = f"wow-v17-independent-source-review-1822-{HEAD}-12345-1"
    requested = []
    responses = [
        CONSUMER_RUN,
        {
            "id": artifact_id,
            "expired": False,
            "name": artifact_name,
            "workflow_run": {"id": 12345},
        },
        {
            "artifacts": [{
                "id": artifact_id,
                "expired": False,
                "name": artifact_name,
                "created_at": NOW.isoformat(),
            }],
        },
    ]

    class Response:
        def __init__(self, payload):
            self.payload = json.dumps(payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, _limit):
            return self.payload

    def fake_urlopen(request, timeout):
        assert request.headers["Authorization"] == "token scoped-read-only"
        assert timeout == 30
        requested.append(request.full_url)
        return Response(responses.pop(0))

    monkeypatch.setattr(review, "urlopen", fake_urlopen)
    result = review.resolve_source_review_run(
        source_artifact,
        artifact_id=artifact_id,
        repository=review.CANONICAL_REPOSITORY,
        token="scoped-read-only",
        now=NOW,
    )
    assert result == CONSUMER_RUN
    assert not responses
    # #3038 Release HOLD: must not crawl the repository-wide artifact list.
    inventory_urls = [url for url in requested if "/actions/artifacts?" in url]
    assert len(inventory_urls) == 1
    assert f"name={artifact_name}" in inventory_urls[0]
    assert "name=" in inventory_urls[0]


def test_source_run_resolution_never_crawls_unbounded_repo_inventory(monkeypatch):
    """Regression for Release Authority INVENTORY_LIMIT_EXCEEDED on #3038."""
    source_artifact = artifact()
    artifact_id = 77
    artifact_name = f"wow-v17-independent-source-review-1822-{HEAD}-12345-1"
    overflow = [{
        "id": i,
        "expired": False,
        "name": f"unrelated-{i}",
        "created_at": NOW.isoformat(),
    } for i in range(review.MAX_ARTIFACT_INVENTORY + 1)]

    def get_json(path):
        if path == "/actions/runs/12345":
            return CONSUMER_RUN
        if path == f"/actions/artifacts/{artifact_id}":
            return {
                "id": artifact_id,
                "expired": False,
                "name": artifact_name,
                "workflow_run": {"id": 12345},
            }
        if path.startswith(f"/actions/artifacts?name={artifact_name}&"):
            return {"artifacts": [{
                "id": artifact_id,
                "expired": False,
                "name": artifact_name,
                "created_at": NOW.isoformat(),
            }]}
        if path.startswith("/actions/artifacts?"):
            raise AssertionError(f"unbounded inventory crawl forbidden: {path}")
        raise AssertionError(path)

    result = review.resolve_source_review_run(
        source_artifact,
        artifact_id=artifact_id,
        repository=review.CANONICAL_REPOSITORY,
        token="scoped-read-only",
        now=NOW,
        get_json=get_json,
    )
    assert result == CONSUMER_RUN
    # Prove the overflow fixture would trip the old unbounded crawl.
    assert len(overflow) > review.MAX_ARTIFACT_INVENTORY


def test_source_run_resolution_holds_on_foreign_or_duplicate_artifact(monkeypatch):
    source_artifact = artifact()
    artifact_id = 77
    artifact_name = f"wow-v17-independent-source-review-1822-{HEAD}-12345-1"
    responses = [
        CONSUMER_RUN,
        {
            "id": artifact_id,
            "expired": False,
            "name": artifact_name,
            "workflow_run": {"id": 99999},
        },
    ]

    class Response:
        def __init__(self, payload):
            self.payload = json.dumps(payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, _limit):
            return self.payload

    monkeypatch.setattr(review, "urlopen", lambda *_args, **_kwargs: Response(responses.pop(0)))
    with pytest.raises(review.SourceReviewError, match="ARTIFACT_PROVENANCE_MISMATCH"):
        review.resolve_source_review_run(
            source_artifact,
            artifact_id=artifact_id,
            repository=review.CANONICAL_REPOSITORY,
            token="scoped-read-only",
            now=NOW,
        )


@pytest.mark.parametrize("display_name", [
    review.WORKFLOW_NAME,
    f"{review.WORKFLOW_NAME} event=workflow_run pr=AUTO head=AUTO",
    "human-facing title changed but authenticated ID stays pinned",
])
def test_qa_producer_identity_is_independent_of_mutable_display_name(display_name):
    producer = {**PRODUCER_RUN, "name": display_name}
    policy = review.build_qa_review_policy(
        repository=review.CANONICAL_REPOSITORY, pr_number=1822,
        head_sha=HEAD, head_ref="copilot/fix", mode="independent",
        run=producer, now=NOW,
    )
    assert policy["source"]["workflow_name"] == review.WORKFLOW_NAME
    artifact = review.build_artifact(
        repository=review.CANONICAL_REPOSITORY, pr=pr(), files=DIFF,
        commit=COMMIT_METADATA, review_result=RESULT,
        run=producer, now=NOW,
    )
    review.verify_artifact(
        artifact, run=producer, producer_context=True,
        expected_repository=review.CANONICAL_REPOSITORY,
        expected_pr_number=1822, expected_head_sha=HEAD,
        expected_head_ref="copilot/fix", now=NOW,
    )


@pytest.mark.parametrize("field,value", [
    ("workflow_id", review.WORKFLOW_ID + 1),
    ("workflow_id", None),
    ("workflow_id", True),
    ("path", ".github/workflows/untrusted.yml"),
])
def test_qa_producer_fails_closed_on_wrong_workflow_identity(field, value):
    producer = {**PRODUCER_RUN, field: value}
    with pytest.raises(review.SourceReviewError, match="QA_POLICY_RUN_IDENTITY_INVALID"):
        review.build_qa_review_policy(
            repository=review.CANONICAL_REPOSITORY, pr_number=1822,
            head_sha=HEAD, head_ref="copilot/fix", mode="independent",
            run=producer, now=NOW,
        )
    with pytest.raises(review.SourceReviewError, match="SOURCE_REVIEW_WORKFLOW_IDENTITY_MISMATCH"):
        review.build_artifact(
            repository=review.CANONICAL_REPOSITORY, pr=pr(), files=DIFF,
            commit=COMMIT_METADATA, review_result=RESULT,
            run=producer, now=NOW,
        )


def test_both_qa_producer_payloads_use_pinned_workflow_id():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert source.count("--argjson workflow_id 380562324") == 2
    assert source.count("workflow_id:$workflow_id") == 2
    script = SCRIPT.read_text(encoding="utf-8")
    assert 'run.get("name") == WORKFLOW_NAME' not in script
    assert 'and workflow_id == WORKFLOW_ID' in script
    assert 'run.get("path") == WORKFLOW_PATH' in script


def _release_kwargs(routes, archive):
    return dict(
        repository=review.CANONICAL_REPOSITORY,
        run_id=PRODUCER_RUN["id"], run_attempt=1, token="read-only",
        now=datetime.now(timezone.utc), get_json=_index_aware_fetch(routes),
        download_artifact=lambda artifact_id: archive,
    )


def test_release_draft_pr_with_moved_head_is_neutral_but_strict_mode_still_fails():
    routes, archive = qa_policy_routes()
    target = pr()
    target["draft"] = True
    target["head"]["sha"] = MAIN
    routes["/pulls/1822"] = target
    kwargs = _release_kwargs(routes, archive)
    with pytest.raises(review.SourceReviewError, match="QA_POLICY_TARGET_NO_LONGER_CURRENT"):
        review.resolve_qa_review_policy(**kwargs)
    neutral = review.resolve_qa_review_policy(**kwargs, allow_superseded_target=True)
    assert neutral["disposition"] == "neutral"
    assert neutral["reason"] == "RELEASE_QA_SOURCE_PR_SUPERSEDED"


def test_release_draft_pr_at_same_head_is_never_neutral():
    routes, archive = qa_policy_routes()
    target = pr()
    target["draft"] = True
    routes["/pulls/1822"] = target
    with pytest.raises(review.SourceReviewError, match="QA_POLICY_TARGET_NO_LONGER_CURRENT"):
        review.resolve_qa_review_policy(
            **_release_kwargs(routes, archive), allow_superseded_target=True,
        )


def test_release_draft_target_at_policy_head_is_neutral_only_when_explicitly_enabled():
    """A draft can never merge, so it can never be a Release target.

    The strict default is unchanged: only the automatic workflow_run admission
    opts in, and it publishes no Release check either way.
    """
    routes, archive = qa_policy_routes()
    target = pr()
    target["draft"] = True
    routes["/pulls/1822"] = target
    kwargs = _release_kwargs(routes, archive)
    with pytest.raises(review.SourceReviewError, match="QA_POLICY_TARGET_NO_LONGER_CURRENT"):
        review.resolve_qa_review_policy(**kwargs, allow_superseded_target=True)
    neutral = review.resolve_qa_review_policy(
        **kwargs, allow_superseded_target=True, neutralize_draft_target=True,
    )
    assert neutral["disposition"] == "neutral"
    assert neutral["reason"] == "RELEASE_QA_DRAFT_TARGET_NOT_RELEASABLE"


def test_release_draft_pr_with_moved_head_from_foreign_repo_is_never_neutral():
    routes, archive = qa_policy_routes()
    target = pr()
    target["draft"] = True
    target["head"]["sha"] = MAIN
    target["head"]["repo"] = {"full_name": "foreign/repository"}
    routes["/pulls/1822"] = target
    with pytest.raises(review.SourceReviewError, match="QA_POLICY_TARGET_NO_LONGER_CURRENT"):
        review.resolve_qa_review_policy(
            **_release_kwargs(routes, archive), allow_superseded_target=True,
        )


def _forty_nine_paths():
    return [f"src/module_{index:02d}.py" for index in range(1, 50)]


def _forty_nine_diff(paths):
    return [
        {
            "filename": path,
            "previous_filename": None,
            "status": "modified",
            "patch": "@@ -1 +1 @@\n-old\n+new",
            "additions": 1,
            "deletions": 1,
        }
        for path in paths
    ]


def _forty_nine_result(paths, *, decision="PASS", reviewed_files=None, findings=None, assessment=None, head=HEAD, digest=None):
    files = _forty_nine_diff(paths)
    digest = digest or review.canonical_diff(files, expected_count=len(files))[1]
    return {
        "decision": decision,
        "summary": "Reviewed the complete 49-path diff.",
        "reviewed_head_sha": head,
        "reviewed_diff_sha256": digest,
        "reviewed_files": list(paths if reviewed_files is None else reviewed_files),
        "assessment": assessment or {
            "source_review": "PASS" if decision == "PASS" else "FAIL",
            "security_review": "PASS" if decision == "PASS" else "FAIL",
            "probability_integrity_review": "PASS",
        },
        "findings": [] if findings is None else findings,
    }


def test_forty_nine_path_complete_and_reordered_pass():
    paths = _forty_nine_paths()
    files = _forty_nine_diff(paths)
    digest = review.canonical_diff(files, expected_count=49)[1]
    complete = review._validate_review_result(
        _forty_nine_result(paths, digest=digest),
        head_sha=HEAD, diff_sha256=digest, file_paths=paths,
    )
    assert complete["decision"] == "PASS"
    assert complete["reviewed_files"] == paths
    reordered = list(reversed(paths))
    ok = review._validate_review_result(
        _forty_nine_result(paths, reviewed_files=reordered, digest=digest),
        head_sha=HEAD, diff_sha256=digest, file_paths=paths,
    )
    assert ok["decision"] == "PASS"


@pytest.mark.parametrize(
    ("mutate", "expected_diag"),
    [
        (lambda paths: paths[:-1], {"missing_count": 1, "extra_count": 0, "duplicate_count": 0}),
        (lambda paths: paths[:-1] + [paths[0]], {"missing_count": 1, "extra_count": 0, "duplicate_count": 1}),
        (lambda paths: paths[:-1] + ["src/unknown_extra.py"], {"missing_count": 1, "extra_count": 1, "duplicate_count": 0}),
        (lambda paths: paths + ["src/unknown_extra.py"], {"missing_count": 0, "extra_count": 1, "duplicate_count": 0}),
    ],
)
def test_forty_nine_path_incomplete_coverage_diagnostics(mutate, expected_diag):
    paths = _forty_nine_paths()
    files = _forty_nine_diff(paths)
    digest = review.canonical_diff(files, expected_count=49)[1]
    reviewed = mutate(paths)
    with pytest.raises(review.SourceReviewError, match="MODEL_REVIEW_FILE_COVERAGE_INCOMPLETE") as caught:
        review._validate_review_result(
            _forty_nine_result(paths, reviewed_files=reviewed, digest=digest),
            head_sha=HEAD, diff_sha256=digest, file_paths=paths,
        )
    assert caught.value.diagnostics["expected_count"] == 49
    for key, value in expected_diag.items():
        assert caught.value.diagnostics[key] == value


def test_forty_nine_path_incomplete_coverage_reject_still_fails_incomplete():
    paths = _forty_nine_paths()
    files = _forty_nine_diff(paths)
    digest = review.canonical_diff(files, expected_count=49)[1]
    result = _forty_nine_result(
        paths,
        decision="REJECT",
        reviewed_files=paths[:-1],
        digest=digest,
        findings=[{
            "severity": "high", "file": paths[0],
            "detail": "Blocker.", "evidence": "Observed in diff.",
        }],
    )
    with pytest.raises(review.SourceReviewError, match="MODEL_REVIEW_FILE_COVERAGE_INCOMPLETE"):
        review._validate_review_result(result, head_sha=HEAD, diff_sha256=digest, file_paths=paths)


def test_forty_nine_path_genuine_reject_with_exact_coverage_preserved():
    paths = _forty_nine_paths()
    files = _forty_nine_diff(paths)
    digest = review.canonical_diff(files, expected_count=49)[1]
    result = _forty_nine_result(
        paths,
        decision="REJECT",
        digest=digest,
        findings=[{
            "severity": "high", "file": paths[0],
            "detail": "Security invariant weakened.", "evidence": "Exact path evidence.",
        }],
    )
    verified = review._validate_review_result(
        result, head_sha=HEAD, diff_sha256=digest, file_paths=paths,
    )
    assert verified["decision"] == "REJECT"
    assert verified["reviewed_files"] == paths
    built = review.build_artifact(
        repository=review.CANONICAL_REPOSITORY,
        pr={**pr(), "changed_files": 49},
        files=files,
        commit=COMMIT_METADATA,
        review_result=result,
        run=PRODUCER_RUN,
        now=NOW,
    )
    assert built["review"]["decision"] == "REJECT"
    assert built["target"]["base_sha"] == MAIN


def test_forty_nine_path_stale_head_wrong_digest_and_false_pass_rejected():
    paths = _forty_nine_paths()
    files = _forty_nine_diff(paths)
    digest = review.canonical_diff(files, expected_count=49)[1]
    with pytest.raises(review.SourceReviewError, match="MODEL_REVIEW_HEAD_MISMATCH"):
        review._validate_review_result(
            _forty_nine_result(paths, head="c" * 40, digest=digest),
            head_sha=HEAD, diff_sha256=digest, file_paths=paths,
        )
    with pytest.raises(review.SourceReviewError, match="MODEL_REVIEW_DIFF_MISMATCH"):
        review._validate_review_result(
            _forty_nine_result(paths, digest="f" * 64),
            head_sha=HEAD, diff_sha256=digest, file_paths=paths,
        )
    false_pass = _forty_nine_result(
        paths,
        decision="PASS",
        digest=digest,
        findings=[{
            "severity": "high", "file": paths[0],
            "detail": "Should reject.", "evidence": "High finding present.",
        }],
    )
    with pytest.raises(review.SourceReviewError, match="MODEL_REVIEW_HIGH_FINDING_NOT_REJECTED"):
        review._validate_review_result(false_pass, head_sha=HEAD, diff_sha256=digest, file_paths=paths)
    unsubstantiated = _forty_nine_result(
        paths,
        decision="REJECT",
        digest=digest,
        assessment={
            "source_review": "PASS",
            "security_review": "PASS",
            "probability_integrity_review": "PASS",
        },
        findings=[],
    )
    with pytest.raises(review.SourceReviewError, match="MODEL_REVIEW_REJECTION_EVIDENCE_MISSING"):
        review._validate_review_result(
            unsubstantiated, head_sha=HEAD, diff_sha256=digest, file_paths=paths,
        )



def _runs_response(rows):
    return {"workflow_runs": list(rows), "total_count": len(rows)}


def _index_aware_fetch(routes):
    def fetch(path):
        if path.startswith(
            f"/actions/artifacts?name={review.SOURCE_REVIEW_INDEX_PREFIX}-"
        ):
            return {"artifacts": [], "total_count": 0}
        return routes[path]
    return fetch


def _prior_runs_path(page: int = 1) -> str:
    """Route key for QA producers, which run on protected main (not the PR head)."""
    created = quote(
        ">=" + (NOW - review.MAX_REVIEW_AGE - review.PRIOR_QA_RUN_START_MARGIN).strftime("%Y-%m-%dT%H:%M:%SZ"),
        safe="",
    )
    return (
        f"/actions/workflows/{review.WORKFLOW_ID}/runs?branch=main&status=completed"
        f"&created={created}&per_page=100&page={page}"
    )

def _zip_named(payload_name, payload, checksum=None):
    archive = BytesIO()
    body = payload if isinstance(payload, (bytes, bytearray)) else (
        json.dumps(payload, sort_keys=True, indent=2) + "\n"
    ).encode()
    digest = checksum or (review.hashlib.sha256(body).hexdigest() + "\n")
    with ZipFile(archive, "w") as zip_file:
        zip_file.writestr(payload_name, body)
        zip_file.writestr(payload_name + ".sha256", digest if digest.endswith("\n") else digest + "\n")
    return archive.getvalue()


def test_same_evidence_reuse_historical_producer_shape_and_duplicate_callback():
    """Historical shape: producer has one artifact; later callback has zero."""
    producer_run_id = 47525625104
    duplicate_run_id = 47525646373
    artifact_id = 15935098370
    policy_artifact_id = 15935098000
    head = "d8c6a77" + ("a" * 33)
    head = head[:40]
    base_sha = MAIN
    files = DIFF
    digest = review.canonical_diff(files, expected_count=1)[1]
    producer = {
        **CONSUMER_RUN,
        "id": producer_run_id,
        "run_attempt": 1,
        "event": "workflow_run",
        "head_sha": MAIN,
        "conclusion": "success",
    }
    duplicate = {
        **CONSUMER_RUN,
        "id": duplicate_run_id,
        "run_attempt": 1,
        "event": "workflow_run",
        "head_sha": MAIN,
        "conclusion": "failure",
    }
    target_pr = {**pr(), "head": {**pr()["head"], "sha": head}}
    receipt = review.build_artifact(
        repository=review.CANONICAL_REPOSITORY,
        pr=target_pr,
        files=files,
        commit={**COMMIT_METADATA, "sha": head},
        review_result={**RESULT, "reviewed_head_sha": head, "reviewed_diff_sha256": digest},
        run={**PRODUCER_RUN, "id": producer_run_id, "event": "workflow_run"},
        now=NOW,
    )
    policy = review.build_qa_review_policy(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822,
        head_sha=head,
        head_ref="copilot/fix",
        mode="provider_advisory",
        run={**PRODUCER_RUN, "id": producer_run_id, "event": "workflow_run"},
        now=NOW,
    )
    source_name = f"wow-v17-independent-source-review-1822-{head}-{producer_run_id}-1"
    policy_name = f"wow-v17-qa-policy-{producer_run_id}-1"
    routes = {
        _prior_runs_path(): _runs_response([producer, duplicate]),
        f"/actions/artifacts?name={policy_name}&per_page=100&page=1": {
            "artifacts": [{
                "id": policy_artifact_id, "name": policy_name, "expired": False,
                "created_at": NOW.isoformat(),
            }],
        },
        f"/actions/artifacts/{policy_artifact_id}": {
            "id": policy_artifact_id, "name": policy_name, "expired": False,
            "workflow_run": {"id": producer_run_id},
        },
        f"/actions/artifacts?name={source_name}&per_page=100&page=1": {
            "artifacts": [{
                "id": artifact_id, "name": source_name, "expired": False,
                "created_at": NOW.isoformat(),
            }],
        },
        f"/actions/artifacts/{artifact_id}": {
            "id": artifact_id, "name": source_name, "expired": False,
            "workflow_run": {"id": producer_run_id},
        },
        f"/actions/artifacts?name=wow-v17-qa-policy-{duplicate_run_id}-1&per_page=100&page=1": {
            "artifacts": [],
        },
        f"/actions/artifacts?name=wow-v17-independent-source-review-1822-{head}-{duplicate_run_id}-1&per_page=100&page=1": {
            "artifacts": [],
        },
    }
    archives = {
        policy_artifact_id: _zip_named(review.QA_POLICY_ARTIFACT_NAME, policy),
        artifact_id: _zip_named(review.SOURCE_REVIEW_ARTIFACT_NAME, receipt),
    }
    discovered = review.discover_same_evidence_source_review(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822,
        head_sha=head,
        head_ref="copilot/fix",
        base_sha=base_sha,
        diff_sha256=digest,
        policy_mode="provider_advisory",
        token="read-only",
        current_run_id=duplicate_run_id,
        now=NOW,
        get_json=_index_aware_fetch(routes),
        download_artifact=archives.__getitem__,
    )
    assert discovered["disposition"] == "reuse"
    assert discovered["artifact_id"] == artifact_id
    assert discovered["semantic_producer"]["run_id"] == producer_run_id
    assert discovered["semantic_producer"]["source_artifact_id"] == artifact_id
    assert discovered["decision"] == "PASS"
    # Current decision producer remains distinct from semantic producer.
    assert discovered["semantic_producer"]["run_id"] != duplicate_run_id


def test_same_evidence_reject_is_reused_and_legacy_base_ref_not_reused():
    producer_run_id = 1001
    files = DIFF
    digest = review.canonical_diff(files, expected_count=1)[1]
    producer = {**CONSUMER_RUN, "id": producer_run_id, "event": "workflow_run"}
    rejected = review.build_artifact(
        repository=review.CANONICAL_REPOSITORY,
        pr=pr(),
        files=files,
        commit=COMMIT_METADATA,
        review_result={
            **RESULT,
            "decision": "REJECT",
            "summary": "Blocking defect.",
            "assessment": {
                "source_review": "FAIL",
                "security_review": "FAIL",
                "probability_integrity_review": "PASS",
            },
            "findings": [{
                "severity": "high", "file": "src/fix.py",
                "detail": "Unsafe change.", "evidence": "Diff evidence.",
            }],
        },
        run={**PRODUCER_RUN, "id": producer_run_id, "event": "workflow_run"},
        now=NOW,
    )
    policy = review.build_qa_review_policy(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822, head_sha=HEAD, head_ref="copilot/fix",
        mode="provider_advisory",
        run={**PRODUCER_RUN, "id": producer_run_id, "event": "workflow_run"},
        now=NOW,
    )
    source_name = f"wow-v17-independent-source-review-1822-{HEAD}-{producer_run_id}-1"
    policy_name = f"wow-v17-qa-policy-{producer_run_id}-1"
    routes = {
        _prior_runs_path(): _runs_response([producer]),
        f"/actions/artifacts?name={policy_name}&per_page=100&page=1": {
            "artifacts": [{"id": 11, "name": policy_name, "expired": False, "created_at": NOW.isoformat()}],
        },
        "/actions/artifacts/11": {
            "id": 11, "name": policy_name, "expired": False, "workflow_run": {"id": producer_run_id},
        },
        f"/actions/artifacts?name={source_name}&per_page=100&page=1": {
            "artifacts": [{"id": 22, "name": source_name, "expired": False, "created_at": NOW.isoformat()}],
        },
        "/actions/artifacts/22": {
            "id": 22, "name": source_name, "expired": False, "workflow_run": {"id": producer_run_id},
        },
    }
    archives = {
        11: _zip_named(review.QA_POLICY_ARTIFACT_NAME, policy),
        22: _zip_named(review.SOURCE_REVIEW_ARTIFACT_NAME, rejected),
    }
    discovered = review.discover_same_evidence_source_review(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822, head_sha=HEAD, head_ref="copilot/fix",
        base_sha=MAIN, diff_sha256=digest, policy_mode="provider_advisory",
        token="read-only", current_run_id=9999, now=NOW,
        get_json=_index_aware_fetch(routes), download_artifact=archives.__getitem__,
    )
    assert discovered["disposition"] == "reuse"
    assert discovered["decision"] == "REJECT"

    legacy = dict(rejected)
    legacy_target = dict(legacy["target"])
    legacy_target.pop("base_sha")
    legacy["target"] = legacy_target
    archives[22] = _zip_named(review.SOURCE_REVIEW_ARTIFACT_NAME, legacy)
    skipped = review.discover_same_evidence_source_review(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822, head_sha=HEAD, head_ref="copilot/fix",
        base_sha=MAIN, diff_sha256=digest, policy_mode="provider_advisory",
        token="read-only", current_run_id=9999, now=NOW,
        get_json=_index_aware_fetch(routes), download_artifact=archives.__getitem__,
    )
    assert skipped["disposition"] == "absent"


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        ("changed_head", "absent"),
        ("changed_base", "absent"),
        ("changed_diff", "absent"),
        ("changed_policy", "absent"),
        ("conflict", "SOURCE_REVIEW_ARTIFACT_CONFLICT"),
        ("bad_checksum", "SOURCE_REVIEW_ARTIFACT_CHECKSUM_MISMATCH"),
        ("expired", "absent"),
        ("wrong_app_run", "SOURCE_REVIEW_PROVENANCE_MISMATCH"),
    ],
)
def test_same_evidence_reuse_decision_contract_permutations(mutation, reason):
    producer_run_id = 2001
    other_run_id = 2002
    files = DIFF
    digest = review.canonical_diff(files, expected_count=1)[1]
    producer = {**CONSUMER_RUN, "id": producer_run_id, "event": "workflow_run"}
    other = {**CONSUMER_RUN, "id": other_run_id, "event": "workflow_run"}
    created = NOW - timedelta(minutes=31) if mutation == "expired" else NOW
    receipt = review.build_artifact(
        repository=review.CANONICAL_REPOSITORY,
        pr=pr(),
        files=files,
        commit=COMMIT_METADATA,
        review_result=RESULT,
        run={**PRODUCER_RUN, "id": producer_run_id, "event": "workflow_run"},
        now=created,
    )
    if mutation == "wrong_app_run":
        receipt = dict(receipt)
        source = dict(receipt["source"])
        source["provider_identity"] = "foreign-provider"
        receipt["source"] = source
    reject = review.build_artifact(
        repository=review.CANONICAL_REPOSITORY,
        pr=pr(),
        files=files,
        commit=COMMIT_METADATA,
        review_result={
            **RESULT,
            "decision": "REJECT",
            "summary": "Late reject.",
            "assessment": {
                "source_review": "FAIL",
                "security_review": "FAIL",
                "probability_integrity_review": "PASS",
            },
            "findings": [{
                "severity": "high", "file": "src/fix.py",
                "detail": "Late.", "evidence": "Evidence.",
            }],
        },
        run={**PRODUCER_RUN, "id": other_run_id, "event": "workflow_run"},
        now=NOW,
    )
    policy = review.build_qa_review_policy(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822, head_sha=HEAD, head_ref="copilot/fix",
        mode="provider_advisory",
        run={**PRODUCER_RUN, "id": producer_run_id, "event": "workflow_run"},
        now=created,
    )
    other_policy = review.build_qa_review_policy(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822, head_sha=HEAD, head_ref="copilot/fix",
        mode="provider_advisory",
        run={**PRODUCER_RUN, "id": other_run_id, "event": "workflow_run"},
        now=NOW,
    )
    if mutation == "changed_policy":
        policy["mode"] = "independent"
    source_name = f"wow-v17-independent-source-review-1822-{HEAD}-{producer_run_id}-1"
    other_name = f"wow-v17-independent-source-review-1822-{HEAD}-{other_run_id}-1"
    policy_name = f"wow-v17-qa-policy-{producer_run_id}-1"
    other_policy_name = f"wow-v17-qa-policy-{other_run_id}-1"
    head_query = HEAD if mutation != "changed_head" else ("c" * 40)
    base_sha = MAIN if mutation != "changed_base" else ("d" * 40)
    diff_sha = digest if mutation != "changed_diff" else ("e" * 64)
    policy_mode = "provider_advisory"
    runs = [producer]
    if mutation == "conflict":
        runs = [producer, other]
    routes = {
        _prior_runs_path(): _runs_response(runs if mutation != "changed_head" else []),
        f"/actions/artifacts?name={policy_name}&per_page=100&page=1": {
            "artifacts": [{"id": 11, "name": policy_name, "expired": False, "created_at": created.isoformat()}],
        },
        "/actions/artifacts/11": {
            "id": 11, "name": policy_name, "expired": False, "workflow_run": {"id": producer_run_id},
        },
        f"/actions/artifacts?name={source_name}&per_page=100&page=1": {
            "artifacts": [{"id": 22, "name": source_name, "expired": False, "created_at": created.isoformat()}],
        },
        "/actions/artifacts/22": {
            "id": 22, "name": source_name, "expired": False, "workflow_run": {"id": producer_run_id},
        },
        f"/actions/artifacts?name={other_policy_name}&per_page=100&page=1": {
            "artifacts": [{"id": 33, "name": other_policy_name, "expired": False, "created_at": NOW.isoformat()}],
        },
        "/actions/artifacts/33": {
            "id": 33, "name": other_policy_name, "expired": False, "workflow_run": {"id": other_run_id},
        },
        f"/actions/artifacts?name={other_name}&per_page=100&page=1": {
            "artifacts": [{"id": 44, "name": other_name, "expired": False, "created_at": NOW.isoformat()}],
        },
        "/actions/artifacts/44": {
            "id": 44, "name": other_name, "expired": False, "workflow_run": {"id": other_run_id},
        },
    }
    good_zip = _zip_named(review.SOURCE_REVIEW_ARTIFACT_NAME, receipt)
    if mutation == "bad_checksum":
        good_zip = _zip_named(review.SOURCE_REVIEW_ARTIFACT_NAME, receipt, checksum=("0" * 64) + "\n")
    archives = {
        11: _zip_named(review.QA_POLICY_ARTIFACT_NAME, policy),
        22: good_zip,
        33: _zip_named(review.QA_POLICY_ARTIFACT_NAME, other_policy),
        44: _zip_named(review.SOURCE_REVIEW_ARTIFACT_NAME, reject),
    }
    discovered = review.discover_same_evidence_source_review(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822, head_sha=head_query, head_ref="copilot/fix",
        base_sha=base_sha, diff_sha256=diff_sha, policy_mode=policy_mode,
        token="read-only", current_run_id=9999, now=NOW,
        get_json=_index_aware_fetch(routes), download_artifact=archives.__getitem__,
    )
    if reason == "absent":
        assert discovered["disposition"] == "absent"
    else:
        assert discovered["disposition"] == "hold"
        assert discovered["reason"] == reason


def test_workflow_retains_four_completion_triggers_and_reuse_gate():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "workflows: [wow-verify, wow-engine-verify, wow-v17-rapid-repair, wow-v17-change-impact-gate]" in text
    assert "Discover verified same-evidence prior source-review receipt" in text
    assert "steps.reuse.outputs.disposition == 'absent'" in text
    assert "SOURCE_REVIEW_RECEIPT_REUSED" in text


def test_prior_run_discovery_queries_main_not_pr_head_and_skips_unrelated_runs():
    head = "e" * 40
    requested: list[str] = []
    unrelated = {
        **CONSUMER_RUN,
        "id": 9101,
        "run_attempt": 1,
        "event": "workflow_run",
        "head_sha": MAIN,
        "conclusion": "success",
    }
    routes = {
        _prior_runs_path(): _runs_response([unrelated]),
        f"/actions/artifacts?name=wow-v17-independent-source-review-1822-{head}-9101-1&per_page=100&page=1": {
            "artifacts": [],
        },
    }

    def get_json(path):
        requested.append(path)
        return _index_aware_fetch(routes)(path)

    discovered = review.discover_same_evidence_source_review(
        repository=review.CANONICAL_REPOSITORY,
        pr_number=1822,
        head_sha=head,
        head_ref="copilot/fix",
        base_sha="b" * 40,
        diff_sha256="d" * 64,
        policy_mode="provider_advisory",
        token="read-only",
        now=NOW,
        get_json=get_json,
        download_artifact=lambda _artifact_id: pytest.fail("unrelated run must not be downloaded"),
    )
    # Another PR's producer on main is skipped by exact source-artifact name before
    # its policy is touched: it can neither HOLD nor be reused for this PR.
    assert discovered["disposition"] == "absent"
    assert discovered["reason"] == "SOURCE_REVIEW_ARTIFACT_MISSING"
    assert not any("head_sha=" in path for path in requested)
    assert not any("wow-v17-qa-policy-" in path for path in requested)


def _reject_scenario(*, run_id=3001, attempt=1, policy="live", extra_routes=None):
    """One authenticated same-evidence REJECT producer plus its exact-name routes."""
    digest = review.canonical_diff(DIFF, expected_count=1)[1]
    producer_run = {**PRODUCER_RUN, "id": run_id, "run_attempt": attempt, "event": "workflow_run"}
    rejected = review.build_artifact(
        repository=review.CANONICAL_REPOSITORY, pr=pr(), files=DIFF, commit=COMMIT_METADATA,
        review_result={
            **RESULT, "decision": "REJECT", "summary": "Blocking defect.",
            "assessment": {
                "source_review": "FAIL", "security_review": "FAIL",
                "probability_integrity_review": "PASS",
            },
            "findings": [{"severity": "high", "file": "src/fix.py",
                          "detail": "Unsafe change.", "evidence": "Diff evidence."}],
        },
        run=producer_run, now=NOW,
    )
    built = review.build_qa_review_policy(
        repository=review.CANONICAL_REPOSITORY, pr_number=1822, head_sha=HEAD,
        head_ref="copilot/fix", mode="provider_advisory", run=producer_run, now=NOW,
    )
    source_name = f"wow-v17-independent-source-review-1822-{HEAD}-{run_id}-{attempt}"
    policy_name = f"wow-v17-qa-policy-{run_id}-{attempt}"
    policy_created = NOW - timedelta(minutes=31) if policy == "stale" else NOW
    routes = {
        f"/actions/artifacts?name={source_name}&per_page=100&page=1": {
            "artifacts": [{"id": 22, "name": source_name, "expired": False, "created_at": NOW.isoformat()}],
        },
        "/actions/artifacts/22": {
            "id": 22, "name": source_name, "expired": False, "workflow_run": {"id": run_id},
        },
        f"/actions/artifacts?name={policy_name}&per_page=100&page=1": {
            "artifacts": [] if policy == "missing" else [{
                "id": 11, "name": policy_name, "expired": False, "created_at": policy_created.isoformat(),
            }],
        },
        "/actions/artifacts/11": {
            "id": 11, "name": policy_name, "expired": False, "workflow_run": {"id": run_id},
        },
    }
    routes.update(extra_routes or {})
    archives = {
        11: _zip_named(review.QA_POLICY_ARTIFACT_NAME, built),
        22: _zip_named(review.SOURCE_REVIEW_ARTIFACT_NAME, rejected),
    }
    return digest, routes, archives


def _discover(routes, archives, digest):
    return review.discover_same_evidence_source_review(
        repository=review.CANONICAL_REPOSITORY, pr_number=1822, head_sha=HEAD,
        head_ref="copilot/fix", base_sha=MAIN, diff_sha256=digest,
        policy_mode="provider_advisory", token="read-only", current_run_id=9999, now=NOW,
        get_json=_index_aware_fetch(routes), download_artifact=archives.__getitem__,
    )


def _unrelated_runs(count, start=5000):
    return [
        {**CONSUMER_RUN, "id": start + i, "run_attempt": 1, "event": "workflow_run"}
        for i in range(count)
    ]


def _unrelated_routes(runs, head=HEAD):
    return {
        f"/actions/artifacts?name=wow-v17-independent-source-review-1822-{head}-{run['id']}-1&per_page=100&page=1": {
            "artifacts": [],
        }
        for run in runs
    }


def test_live_reject_at_index_31_is_found_not_truncated():
    producer = {**CONSUMER_RUN, "id": 3001, "run_attempt": 1, "event": "workflow_run"}
    others = _unrelated_runs(30)
    digest, routes, archives = _reject_scenario(run_id=3001)
    routes[_prior_runs_path()] = _runs_response(others + [producer])
    routes.update(_unrelated_routes(others))
    discovered = _discover(routes, archives, digest)
    assert discovered["disposition"] == "reuse"
    assert discovered["decision"] == "REJECT"


def test_inventory_beyond_scan_bound_is_typed_hold_never_absent():
    # The bound is enforced on the reported total from the first page, so no
    # later page is routed: paginating past the bound would raise KeyError here.
    others = _unrelated_runs(review.MAX_PRIOR_QA_RUNS_SCANNED + 1)
    digest, routes, archives = _reject_scenario()
    routes[_prior_runs_path()] = {"workflow_runs": others[:100], "total_count": len(others)}
    discovered = _discover(routes, archives, digest)
    assert discovered["disposition"] == "hold"
    assert discovered["reason"] == "QA_WORKFLOW_INVENTORY_INCOMPLETE"


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        ("total_count_gap", "QA_WORKFLOW_INVENTORY_INCOMPLETE"),
        ("total_count_missing", "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID"),
        ("non_mapping_row", "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID"),
        ("missing_id", "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID"),
        ("missing_attempt", "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID"),
        ("duplicate_id", "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_DUPLICATE"),
        ("not_a_list", "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID"),
        ("repository_wrong_type", "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID"),
        ("head_repository_wrong_type", "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID"),
        ("repository_without_full_name", "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID"),
    ],
)
def test_malformed_gapped_or_duplicate_run_inventory_holds(mutate, reason):
    producer = {**CONSUMER_RUN, "id": 3001, "run_attempt": 1, "event": "workflow_run"}
    digest, routes, archives = _reject_scenario(run_id=3001)
    response = _runs_response([producer])
    if mutate == "total_count_gap":
        response = {"workflow_runs": [producer], "total_count": 2}
    elif mutate == "total_count_missing":
        response = {"workflow_runs": [producer]}
    elif mutate == "non_mapping_row":
        response = {"workflow_runs": [producer, "junk"], "total_count": 2}
    elif mutate == "missing_id":
        response = _runs_response([{**producer, "id": None}])
    elif mutate == "missing_attempt":
        response = _runs_response([{k: v for k, v in producer.items() if k != "run_attempt"}])
    elif mutate == "duplicate_id":
        response = _runs_response([producer, producer])
    elif mutate == "not_a_list":
        response = {"workflow_runs": {"0": producer}, "total_count": 1}
    elif mutate == "repository_wrong_type":
        response = _runs_response([{**producer, "repository": 42}])
    elif mutate == "head_repository_wrong_type":
        response = _runs_response([{**producer, "head_repository": ["WRONG"]}])
    elif mutate == "repository_without_full_name":
        response = _runs_response([{**producer, "repository": {}}])
    routes[_prior_runs_path()] = response
    discovered = _discover(routes, archives, digest)
    assert discovered["disposition"] == "hold"
    assert discovered["reason"] == reason


@pytest.mark.parametrize("policy", ["missing", "stale"])
def test_live_source_with_missing_or_stale_policy_holds_until_authenticated(policy):
    producer = {**CONSUMER_RUN, "id": 3001, "run_attempt": 1, "event": "workflow_run"}
    digest, routes, archives = _reject_scenario(run_id=3001, policy=policy)
    routes[_prior_runs_path()] = _runs_response([producer])
    discovered = _discover(routes, archives, digest)
    assert discovered["disposition"] == "hold"
    assert discovered["reason"] in {
        "QA_POLICY_ARTIFACT_DUPLICATE_OR_MISSING",
        "QA_POLICY_EXPIRED_OR_FUTURE",
        "QA_POLICY_ARTIFACT_STALE_OR_FUTURE",
    }


def test_live_evidence_from_an_earlier_attempt_is_discovered():
    latest = {**CONSUMER_RUN, "id": 3001, "run_attempt": 2, "event": "workflow_run"}
    earlier = {**CONSUMER_RUN, "id": 3001, "run_attempt": 1, "event": "workflow_run"}
    digest, routes, archives = _reject_scenario(run_id=3001, attempt=1)
    routes[_prior_runs_path()] = _runs_response([latest])
    routes["/actions/runs/3001/attempts/1"] = earlier
    routes[
        f"/actions/artifacts?name=wow-v17-independent-source-review-1822-{HEAD}-3001-2&per_page=100&page=1"
    ] = {"artifacts": []}
    discovered = _discover(routes, archives, digest)
    assert discovered["disposition"] == "reuse"
    assert discovered["decision"] == "REJECT"
    assert discovered["semantic_producer"]["run_attempt"] == 1


def test_earlier_attempt_with_foreign_identity_holds():
    latest = {**CONSUMER_RUN, "id": 3001, "run_attempt": 2, "event": "workflow_run"}
    digest, routes, archives = _reject_scenario(run_id=3001, attempt=1)
    routes[_prior_runs_path()] = _runs_response([latest])
    routes["/actions/runs/3001/attempts/1"] = {**latest, "id": 777, "run_attempt": 1}
    discovered = _discover(routes, archives, digest)
    assert discovered["disposition"] == "hold"
    assert discovered["reason"] == "SOURCE_REVIEW_PRIOR_RUN_INVENTORY_INVALID"


def test_older_created_run_with_fresh_review_is_inside_the_lookback_window():
    # created_at is the original run creation: a re-run or long-queued producer of a
    # still-live review is far older than the 30-minute review lifetime.
    path = _prior_runs_path()
    created_at = NOW - timedelta(hours=5)
    producer = {
        **CONSUMER_RUN, "id": 3001, "run_attempt": 1, "event": "workflow_run",
        "created_at": created_at.isoformat(),
    }
    digest, routes, archives = _reject_scenario(run_id=3001)
    routes[path] = _runs_response([producer])

    def get_json(requested):
        if requested == path:
            window_start = datetime.fromisoformat(
                parse_qs(requested.split("?", 1)[1])["created"][0]
                .removeprefix(">=")
                .replace("Z", "+00:00")
            )
            # The listing window must reach back past the original run creation,
            # not merely the review receipt lifetime.
            assert window_start <= created_at
        return _index_aware_fetch(routes)(requested)

    discovered = review.discover_same_evidence_source_review(
        repository=review.CANONICAL_REPOSITORY, pr_number=1822, head_sha=HEAD,
        head_ref="copilot/fix", base_sha=MAIN, diff_sha256=digest,
        policy_mode="provider_advisory", token="read-only", current_run_id=9999, now=NOW,
        get_json=get_json, download_artifact=archives.__getitem__,
    )
    assert discovered["disposition"] == "reuse"
    assert discovered["decision"] == "REJECT"


def test_attempt_count_beyond_bound_is_typed_hold():
    latest = {
        **CONSUMER_RUN, "id": 3001, "event": "workflow_run",
        "run_attempt": review.MAX_PRIOR_QA_RUN_ATTEMPTS + 1,
    }
    digest, routes, archives = _reject_scenario(run_id=3001)
    routes[_prior_runs_path()] = _runs_response([latest])
    discovered = _discover(routes, archives, digest)
    assert discovered["disposition"] == "hold"
    assert discovered["reason"] == "QA_WORKFLOW_INVENTORY_INCOMPLETE"


def test_cancelled_latest_attempt_still_finds_earlier_live_reject():
    # A cancelled re-run must not hide a still-live review from an earlier attempt.
    latest = {
        **CONSUMER_RUN, "id": 3001, "run_attempt": 2, "event": "workflow_run",
        "status": "completed", "conclusion": "cancelled",
    }
    earlier = {**CONSUMER_RUN, "id": 3001, "run_attempt": 1, "event": "workflow_run"}
    digest, routes, archives = _reject_scenario(run_id=3001, attempt=1)
    routes[_prior_runs_path()] = _runs_response([latest])
    routes["/actions/runs/3001/attempts/1"] = earlier
    routes[
        f"/actions/artifacts?name=wow-v17-independent-source-review-1822-{HEAD}-3001-2&per_page=100&page=1"
    ] = {"artifacts": []}
    discovered = _discover(routes, archives, digest)
    assert discovered["disposition"] == "reuse"
    assert discovered["decision"] == "REJECT"
    assert discovered["semantic_producer"]["run_attempt"] == 1


@pytest.mark.parametrize(
    "listing",
    [
        {"artifacts": [
            {"id": 22, "name": "wow-v17-independent-source-review.json", "expired": False,
             "created_at": NOW.isoformat()},
            "junk",
        ]},
        {"artifacts": [], "total_count": 1},
    ],
    ids=["malformed_row", "count_mismatch"],
)
def test_malformed_exact_name_artifact_inventory_holds(listing):
    producer = {**CONSUMER_RUN, "id": 3001, "run_attempt": 1, "event": "workflow_run"}
    digest, routes, archives = _reject_scenario(run_id=3001)
    routes[_prior_runs_path()] = _runs_response([producer])
    source_name = f"wow-v17-independent-source-review-1822-{HEAD}-3001-1"
    routes[f"/actions/artifacts?name={source_name}&per_page=100&page=1"] = listing
    discovered = _discover(routes, archives, digest)
    assert discovered["disposition"] == "hold"
    assert discovered["reason"] == "SOURCE_REVIEW_ARTIFACT_INVENTORY_INVALID"


def test_artifact_redirect_allows_trusted_https_host_without_forwarding_credentials():
    handler = review._TrustedArtifactRedirect()
    request = Request(
        "https://api.github.com/repos/example/repo/actions/artifacts/1/zip",
        headers={
            "Authorization": "token secret",
            "Cookie": "session=secret",
            "User-Agent": "test-agent",
        },
    )
    redirected = handler.redirect_request(
        request, None, 302, "Found", {},
        "https://storage.blob.core.windows.net/container/artifact?sig=opaque",
    )
    assert redirected is not None
    assert redirected.full_url.startswith("https://storage.blob.core.windows.net/")
    assert redirected.get_header("Authorization") is None
    assert redirected.get_header("Cookie") is None
    assert redirected.get_header("User-agent") == "wow-v17-source-review"


@pytest.mark.parametrize(
    "location",
    [
        "http://storage.blob.core.windows.net/container/artifact",
        "https://evil.example/container/artifact",
        "https://user:password@storage.blob.core.windows.net/container/artifact",
        "https://storage.blob.core.windows.net:8443/container/artifact",
        "https://storage.blob.core.windows.net:not-a-port/container/artifact",
    ],
)
def test_artifact_redirect_rejects_untrusted_url_shapes(location):
    handler = review._TrustedArtifactRedirect()
    request = Request("https://api.github.com/repos/example/repo/actions/artifacts/1/zip")
    with pytest.raises(review.SourceReviewError, match="SOURCE_REVIEW_ARTIFACT_REDIRECT_UNTRUSTED"):
        handler.redirect_request(request, None, 302, "Found", {}, location)
