from copy import deepcopy
from hashlib import sha256
import subprocess

import pytest

from v17.sirt_provenance import (
    CERTIFICATION_RECOMMENDATION,
    NOT_CHECKED,
    POLICY_VERSION,
    PROBABILITY_PUBLISHABLE,
    ProvenanceDigestError,
    RUNTIME_ATTESTATION_INVALID,
    RUNTIME_DEPLOYMENT_MISMATCH,
    RUNTIME_DIGEST_MISMATCH,
    RUNTIME_DIGEST_RULE,
    RUNTIME_PROVENANCE_UNVERIFIED,
    RUNTIME_PROVENANCE_VERIFIED,
    RUNTIME_SOURCE_ROOT,
    TERMINAL_AUTHORITY,
    CommitSnapshot,
    RuntimeTrustPolicy,
    TrackedEntry,
    compute_git_runtime_code_digest,
    compute_runtime_code_digest,
    read_git_commit_snapshot,
    verify_runtime_provenance,
)

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
MAIN_SHA = "ea640b1b549600453184745aeaac77275617f694"
OLD_SHA = "a" * 40
SERVICE_ID = "srv-test-production-web"
SERVICE_NAME = "wow-governed-probability-engine"
WORKFLOW_PATH = ".github/workflows/wow-v17-render-production-deploy.yml"
NOW = "2026-12-27T12:30:00Z"
ISSUED = "2026-12-27T12:00:00Z"
EXPIRES = "2026-12-27T13:00:00Z"
ENTRIES = (
    TrackedEntry("100644", f"{RUNTIME_SOURCE_ROOT}/v17/a.py", b"print('a')\n"),
    TrackedEntry("100755", f"{RUNTIME_SOURCE_ROOT}/run.sh", b"#!/bin/sh\n"),
    TrackedEntry("120000", f"{RUNTIME_SOURCE_ROOT}/link", b"v17/a.py"),
)


def policy(**overrides):
    values = {
        "repository": REPO,
        "allowed_refs": ("main",),
        "workflow_paths": (WORKFLOW_PATH,),
        "service_name": SERVICE_NAME,
        "render_service_id": SERVICE_ID,
        "allowed_workflow_events": ("push", "workflow_dispatch", "schedule"),
        "expected_auto_deploy_trigger": "off",
        "max_record_lifetime_seconds": 3600,
    }
    values.update(overrides)
    return RuntimeTrustPolicy(**values)


def snapshot(commit_sha=MAIN_SHA, entries=ENTRIES):
    return CommitSnapshot(commit_sha=commit_sha, entries=tuple(entries))


def record(**overrides):
    values = {
        "repository": REPO,
        "ref": "main",
        "commit_sha": MAIN_SHA,
        "service_name": SERVICE_NAME,
        "render_service_id": SERVICE_ID,
        "render_deploy_id": "dep-live-1",
        "runtime_code_sha256": compute_runtime_code_digest(ENTRIES),
        "digest_rule": RUNTIME_DIGEST_RULE,
        "provenance_policy_version": POLICY_VERSION,
        "workflow_run_id": "52062663582",
        "workflow_path": WORKFLOW_PATH,
        "issued_at": ISSUED,
        "expires_at": EXPIRES,
        "deployment_status": "live",
        "can_execute": False,
        "probability_publishable": False,
    }
    values.update(overrides)
    return values


def workflow_run(**overrides):
    values = {
        "id": 52062663582,
        "path": WORKFLOW_PATH,
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "head_branch": "main",
        "head_sha": MAIN_SHA,
        "status": "completed",
        "conclusion": "success",
        "event": "workflow_dispatch",
    }
    values.update(overrides)
    return values


def render_service(**overrides):
    values = {
        "id": SERVICE_ID,
        "name": SERVICE_NAME,
        "repo": "https://github.com/" + REPO,
        "branch": "main",
        "autoDeployTrigger": "off",
    }
    values.update(overrides)
    return values


def deploys(live_id="dep-live-1", sha=MAIN_SHA, statuses=("live",)):
    result = []
    for index, status in enumerate(statuses):
        result.append(
            {
                "deploy": {
                    "id": live_id if index == 0 else f"dep-other-{index}",
                    "status": status,
                    "commit": {"id": sha if index == 0 else OLD_SHA},
                }
            }
        )
    return result


def verify(**overrides):
    values = {
        "deployment_record": record(),
        "workflow_run": workflow_run(),
        "render_service": render_service(),
        "render_deploys": deploys(),
        "approved_main_sha": MAIN_SHA,
        "commit_snapshot": snapshot(),
        "policy": policy(),
        "now": NOW,
    }
    values.update(overrides)
    return verify_runtime_provenance(**values)


def test_frozen_runtime_digest_rule_vector_and_order_independence():
    manifest = b"".join(
        [
            b"120000 " + sha256(b"v17/a.py").hexdigest().encode() + b" artifacts/wow-engine/link\n",
            b"100755 " + sha256(b"#!/bin/sh\n").hexdigest().encode() + b" artifacts/wow-engine/run.sh\n",
            b"100644 " + sha256(b"print('a')\n").hexdigest().encode() + b" artifacts/wow-engine/v17/a.py\n",
        ]
    )
    expected = sha256(b"WOW_RUNTIME_CODE_DIGEST_V1\n" + manifest).hexdigest()
    assert compute_runtime_code_digest(ENTRIES) == expected
    assert compute_runtime_code_digest(reversed(ENTRIES)) == expected
    assert len(expected) == 64


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        (TrackedEntry("160000", f"{RUNTIME_SOURCE_ROOT}/submodule", b""), "RUNTIME_DIGEST_SUBMODULE_REJECTED"),
        (TrackedEntry("040000", f"{RUNTIME_SOURCE_ROOT}/dir", b""), "RUNTIME_DIGEST_ENTRY_MODE_UNSUPPORTED"),
        (TrackedEntry("100644", "other/a.py", b"x"), "RUNTIME_DIGEST_PATH_OUTSIDE_ROOT"),
        (TrackedEntry("100644", f"{RUNTIME_SOURCE_ROOT}/../x", b"x"), "RUNTIME_DIGEST_PATH_TRAVERSAL"),
        (TrackedEntry("100644", f"{RUNTIME_SOURCE_ROOT}/a\nb", b"x"), "RUNTIME_DIGEST_PATH_LINE_BREAK"),
        (TrackedEntry("100644", f"{RUNTIME_SOURCE_ROOT}/\ud800", b"x"), "RUNTIME_DIGEST_PATH_NOT_UTF8"),
    ],
)
def test_runtime_digest_rejects_submodules_bad_paths_and_extra_modes(entry, reason):
    with pytest.raises(ProvenanceDigestError, match=reason):
        compute_runtime_code_digest([entry])


def test_runtime_digest_rejects_empty_and_duplicate_entries():
    with pytest.raises(ProvenanceDigestError, match="RUNTIME_DIGEST_ENTRIES_EMPTY"):
        compute_runtime_code_digest([])
    with pytest.raises(ProvenanceDigestError, match="RUNTIME_DIGEST_DUPLICATE_PATH"):
        compute_runtime_code_digest([ENTRIES[0], ENTRIES[0]])


def test_read_git_commit_snapshot_reads_only_tracked_files(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Test"], check=True)
    target = tmp_path / "artifacts" / "wow-engine" / "v17" / "a.py"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"print('a')\n")
    untracked = tmp_path / "artifacts" / "wow-engine" / "untracked.txt"
    untracked.write_text("untracked", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "artifacts/wow-engine/v17/a.py"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", "test"], check=True)
    commit = subprocess.run(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    snap = read_git_commit_snapshot(tmp_path, commit)
    assert snap.commit_sha == commit
    assert [entry.path for entry in snap.entries] == [f"{RUNTIME_SOURCE_ROOT}/v17/a.py"]
    assert snap.entries[0].content == b"print('a')\n"
    assert compute_git_runtime_code_digest(tmp_path, commit) == compute_runtime_code_digest(snap.entries)


def test_valid_runtime_bundle_is_verified_without_certifying_or_executing():
    inputs = {
        "deployment_record": record(),
        "workflow_run": workflow_run(),
        "render_service": render_service(),
        "render_deploys": deploys(),
        "commit_snapshot": snapshot(),
    }
    originals = deepcopy(inputs)
    result = verify()
    assert result["runtime_provenance_status"] == RUNTIME_PROVENANCE_VERIFIED
    assert result["runtime_provenance_verified"] is True
    assert result["receipt_provenance_status"] == NOT_CHECKED
    assert result["receipt_provenance_verified"] is False
    assert result["provenance_policy_version"] == POLICY_VERSION
    assert result["blockers"] == []
    assert result["can_execute"] is False
    assert result["probability_publishable"] is False
    assert result["certification_recommendation"] == CERTIFICATION_RECOMMENDATION == "NOT_ISSUED"
    assert result["terminal_authority"] == TERMINAL_AUTHORITY == "V17_TERMINAL_REDUCER"
    assert result["read_only"] is True
    evidence = result["evidence"]
    assert evidence["commit_sha"] == MAIN_SHA
    assert evidence["render_deploy_id"] == "dep-live-1"
    assert evidence["render_service_id"] == SERVICE_ID
    assert evidence["runtime_code_sha256"] == compute_runtime_code_digest(ENTRIES)
    assert evidence["recomputed_runtime_code_sha256"] == evidence["runtime_code_sha256"]
    assert evidence["digest_rule"] == RUNTIME_DIGEST_RULE
    assert evidence["workflow_run_id"] == "52062663582"
    assert evidence["deployment_status"] == "live"
    assert inputs == originals


@pytest.mark.parametrize(
    ("overrides", "blocker"),
    [
        ({"deployment_record": None}, "RUNTIME_DEPLOYMENT_RECORD_MISSING"),
        ({"deployment_record": {}}, "RUNTIME_DEPLOYMENT_RECORD_MISSING"),
        ({"workflow_run": None}, "RUNTIME_WORKFLOW_RUN_UNAVAILABLE"),
        ({"render_service": None}, "RENDER_SERVICE_READBACK_UNAVAILABLE"),
        ({"render_deploys": None}, "RENDER_DEPLOY_READBACK_UNAVAILABLE"),
        ({"approved_main_sha": ""}, "APPROVED_MAIN_SHA_MISSING"),
        ({"approved_main_sha": "not-a-sha"}, "APPROVED_MAIN_SHA_INVALID"),
        ({"commit_snapshot": None}, "RUNTIME_COMMIT_SNAPSHOT_UNAVAILABLE"),
    ],
)
def test_missing_trusted_runtime_inputs_are_unverified(overrides, blocker):
    result = verify(**overrides)
    assert result["runtime_provenance_status"] == RUNTIME_PROVENANCE_UNVERIFIED
    assert result["runtime_provenance_verified"] is False
    assert blocker in result["blockers"]
    assert result["can_execute"] is False


def test_invalid_trust_policy_is_attestation_invalid():
    result = verify(policy=policy(workflow_paths=()))
    assert result["runtime_provenance_status"] == RUNTIME_ATTESTATION_INVALID
    assert "RUNTIME_TRUST_POLICY_INVALID" in result["blockers"]
    assert result["can_execute"] is False


def test_forged_runtime_digest_is_rejected_and_recomputed_digest_is_returned():
    forged = "0" * 64
    result = verify(deployment_record=record(runtime_code_sha256=forged))
    assert result["runtime_provenance_status"] == RUNTIME_DIGEST_MISMATCH
    assert result["runtime_provenance_verified"] is False
    assert "RUNTIME_DIGEST_MISMATCH" in result["blockers"]
    assert result["evidence"]["runtime_code_sha256"] == forged
    assert result["evidence"]["recomputed_runtime_code_sha256"] == compute_runtime_code_digest(ENTRIES)


def test_snapshot_entries_cannot_be_swapped_under_same_record_commit():
    tampered_entries = (
        TrackedEntry("100644", f"{RUNTIME_SOURCE_ROOT}/v17/a.py", b"print('tampered')\n"),
    )
    result = verify(commit_snapshot=snapshot(entries=tampered_entries))
    assert result["runtime_provenance_status"] == RUNTIME_DIGEST_MISMATCH
    assert "RUNTIME_DIGEST_MISMATCH" in result["blockers"]


def test_snapshot_must_match_record_commit():
    result = verify(commit_snapshot=snapshot(commit_sha=OLD_SHA))
    assert result["runtime_provenance_status"] == RUNTIME_DEPLOYMENT_MISMATCH
    assert "RUNTIME_COMMIT_SNAPSHOT_MISMATCH" in result["blockers"]


def test_missing_record_fields_and_bad_digest_rule_are_attestation_invalid():
    missing = record()
    del missing["issued_at"]
    result = verify(deployment_record=missing)
    assert result["runtime_provenance_status"] == RUNTIME_ATTESTATION_INVALID
    assert "RUNTIME_RECORD_FIELD_MISSING:issued_at" in result["blockers"]

    result = verify(deployment_record=record(digest_rule="OTHER_RULE"))
    assert result["runtime_provenance_status"] == RUNTIME_ATTESTATION_INVALID
    assert "RUNTIME_DIGEST_RULE_INVALID" in result["blockers"]

    result = verify(deployment_record=record(provenance_policy_version="OTHER_POLICY"))
    assert result["runtime_provenance_status"] == RUNTIME_ATTESTATION_INVALID
    assert "RUNTIME_POLICY_VERSION_MISMATCH" in result["blockers"]

    result = verify(deployment_record=record(runtime_code_sha256="not-a-digest"))
    assert result["runtime_provenance_status"] == RUNTIME_ATTESTATION_INVALID
    assert "RUNTIME_CODE_SHA_INVALID" in result["blockers"]

    result = verify(deployment_record=record(can_execute=True))
    assert result["runtime_provenance_status"] == RUNTIME_ATTESTATION_INVALID
    assert "RUNTIME_RECORD_CAN_EXECUTE_FORBIDDEN" in result["blockers"]


@pytest.mark.parametrize(
    ("overrides", "blocker"),
    [
        ({"deployment_record": record(repository="foreign/repo")}, "RUNTIME_REPOSITORY_MISMATCH"),
        ({"deployment_record": record(workflow_path=".github/workflows/other.yml")}, "RUNTIME_WORKFLOW_PATH_NOT_APPROVED"),
        ({"deployment_record": record(workflow_run_id="not-a-run")}, "RUNTIME_WORKFLOW_RUN_ID_INVALID"),
        ({"workflow_run": workflow_run(id=1)}, "RUNTIME_WORKFLOW_RUN_ID_MISMATCH"),
        ({"workflow_run": workflow_run(path=".github/workflows/other.yml")}, "RUNTIME_WORKFLOW_PATH_MISMATCH"),
        ({"workflow_run": workflow_run(repository={"full_name": "foreign/repo"})}, "RUNTIME_WORKFLOW_REPOSITORY_MISMATCH"),
        ({"workflow_run": workflow_run(head_repository={"full_name": "foreign/repo"})}, "RUNTIME_WORKFLOW_REPOSITORY_MISMATCH"),
        ({"workflow_run": workflow_run(head_branch="feature")}, "RUNTIME_WORKFLOW_REF_MISMATCH"),
        ({"workflow_run": workflow_run(head_sha=OLD_SHA)}, "RUNTIME_WORKFLOW_SHA_MISMATCH"),
        ({"workflow_run": workflow_run(status="in_progress")}, "RUNTIME_WORKFLOW_NOT_SUCCESSFUL"),
        ({"workflow_run": workflow_run(conclusion="failure")}, "RUNTIME_WORKFLOW_NOT_SUCCESSFUL"),
        ({"workflow_run": workflow_run(event="pull_request")}, "RUNTIME_WORKFLOW_EVENT_NOT_ALLOWED"),
        ({"deployment_record": record(ref="feature")}, "RUNTIME_REF_NOT_APPROVED"),
    ],
)
def test_bad_workflow_or_repository_identity_is_attestation_invalid(overrides, blocker):
    result = verify(**overrides)
    assert result["runtime_provenance_status"] == RUNTIME_ATTESTATION_INVALID
    assert result["runtime_provenance_verified"] is False
    assert blocker in result["blockers"]
    assert result["can_execute"] is False


@pytest.mark.parametrize(
    ("overrides", "blocker"),
    [
        ({"deployment_record": record(service_name="other-service")}, "RENDER_SERVICE_NAME_MISMATCH"),
        ({"deployment_record": record(render_service_id="srv-other")}, "RENDER_SERVICE_ID_MISMATCH"),
        ({"render_service": render_service(id="srv-other")}, "RENDER_SERVICE_READBACK_ID_MISMATCH"),
        ({"render_service": render_service(name="other-service")}, "RENDER_SERVICE_READBACK_NAME_MISMATCH"),
        ({"render_service": render_service(repo="https://github.com/foreign/repo")}, "RENDER_SERVICE_REPOSITORY_MISMATCH"),
        ({"render_service": render_service(branch="feature")}, "RENDER_SERVICE_BRANCH_MISMATCH"),
        ({"render_service": render_service(autoDeployTrigger="checksPass")}, "RENDER_SERVICE_AUTO_DEPLOY_TRIGGER_MISMATCH"),
        ({"deployment_record": record(render_deploy_id="dep-other")}, "RENDER_DEPLOY_ID_MISMATCH"),
        ({"deployment_record": record(deployment_status="build_in_progress")}, "RUNTIME_DEPLOYMENT_NOT_LIVE"),
        ({"approved_main_sha": OLD_SHA}, "RUNTIME_TARGET_NOT_CURRENT_MAIN"),
        ({"render_deploys": deploys(sha=OLD_SHA)}, "RENDER_LIVE_COMMIT_MISMATCH"),
        ({"render_deploys": deploys(live_id="dep-other")}, "RENDER_DEPLOY_ID_MISMATCH"),
    ],
)
def test_service_deploy_or_commit_mismatch_is_deployment_mismatch(overrides, blocker):
    result = verify(**overrides)
    assert result["runtime_provenance_status"] == RUNTIME_DEPLOYMENT_MISMATCH
    assert result["runtime_provenance_verified"] is False
    assert blocker in result["blockers"]
    assert result["can_execute"] is False


def test_replayed_old_deployment_is_rejected():
    old_record = record(commit_sha=OLD_SHA)
    old_snapshot = snapshot(commit_sha=OLD_SHA)
    # Production has moved on to MAIN_SHA; the old record is replayed.
    result = verify(
        deployment_record=old_record,
        commit_snapshot=old_snapshot,
        workflow_run=workflow_run(head_sha=OLD_SHA),
        render_deploys=deploys(sha=MAIN_SHA),
        approved_main_sha=MAIN_SHA,
    )
    assert result["runtime_provenance_status"] == RUNTIME_DEPLOYMENT_MISMATCH
    assert "RUNTIME_TARGET_NOT_CURRENT_MAIN" in result["blockers"]
    assert "RENDER_LIVE_COMMIT_MISMATCH" in result["blockers"]


def test_missing_or_multiple_live_deploys_are_deployment_mismatch():
    result = verify(render_deploys=deploys(statuses=("build_in_progress",)))
    assert result["runtime_provenance_status"] == RUNTIME_DEPLOYMENT_MISMATCH
    assert "RENDER_LIVE_DEPLOY_MISSING" in result["blockers"]

    result = verify(render_deploys=deploys(statuses=("live", "live")))
    assert result["runtime_provenance_status"] == RUNTIME_DEPLOYMENT_MISMATCH
    assert "RENDER_LIVE_DEPLOY_NOT_UNIQUE" in result["blockers"]


@pytest.mark.parametrize(
    ("overrides", "blocker"),
    [
        ({"now": "2026-12-27T13:00:00Z"}, "RUNTIME_RECORD_EXPIRED"),
        ({"now": "2026-12-27T11:59:59Z"}, "RUNTIME_RECORD_NOT_YET_VALID"),
        ({"deployment_record": record(issued_at="2026-12-27T10:00:00Z")}, "RUNTIME_RECORD_LIFETIME_EXCEEDS_POLICY"),
        ({"deployment_record": record(expires_at="2026-12-27T12:00:00Z")}, "RUNTIME_TIME_WINDOW_INVALID"),
        ({"deployment_record": record(issued_at="not-a-time")}, "RUNTIME_TIME_WINDOW_INVALID"),
        ({"deployment_record": record(issued_at="2026-12-27T12:00:00")}, "RUNTIME_TIME_WINDOW_INVALID"),
        ({"now": "2026-12-27T12:30:00"}, "RUNTIME_REFERENCE_TIME_INVALID"),
    ],
)
def test_stale_malformed_or_excessive_time_windows_are_attestation_invalid(overrides, blocker):
    result = verify(**overrides)
    assert result["runtime_provenance_status"] == RUNTIME_ATTESTATION_INVALID
    assert result["runtime_provenance_verified"] is False
    assert blocker in result["blockers"]
    assert result["can_execute"] is False


def test_malformed_render_deploy_readback_is_attestation_invalid():
    result = verify(render_deploys={"not": "a deploy list"})
    assert result["runtime_provenance_status"] == RUNTIME_ATTESTATION_INVALID
    assert "RENDER_DEPLOY_READBACK_MALFORMED" in result["blockers"]
    result = verify(render_deploys=[{"deploy": "not-a-mapping"}])
    assert result["runtime_provenance_status"] == RUNTIME_ATTESTATION_INVALID
    assert "RENDER_DEPLOY_READBACK_MALFORMED" in result["blockers"]
