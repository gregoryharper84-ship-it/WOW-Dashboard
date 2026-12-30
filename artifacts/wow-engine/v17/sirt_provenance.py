"""Read-only SIRT provenance verifier for runtime code and persisted receipts.

This module verifies two independent claims without writing anything:

1. Runtime provenance: an approved deployment record, a GitHub workflow run,
   Render service/deploy readback and a commit-bound source snapshot all agree
   on the exact production commit, service and code digest.
2. Receipt provenance: submitted SIRT rows exactly match a read-only persisted
   readback, including query evidence, row set, snapshot hash, server-owned
   lock proof and chronology.

The verifier never accepts a caller-supplied expected digest as proof and never
substitutes submitted fields for missing persisted fields. Missing, stale,
malformed or unreadable provenance fails closed with a typed status. Provenance
does not certify a model, change probability publication or grant terminal
authority.

``RuntimeTrustPolicy`` must come from the owner-approved trust anchor pinned in
protected configuration. It must not be derived from the deployment record,
submitted rows or any other caller-controlled input.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
CERTIFICATION_RECOMMENDATION = "NOT_ISSUED"
POLICY_VERSION = "WOW_SIRT_PROVENANCE_V1"
RUNTIME_DIGEST_RULE = "WOW_RUNTIME_CODE_DIGEST_V1"
RECEIPT_READBACK_QUERY_VERSION = "WOW_SIRT_RECEIPT_READBACK_V1"
LOCK_ENFORCEMENT_POLICY_VERSION = "WOW_SERVER_ASSIGNED_LOCK_V1"
PROP_LEDGER_SOURCE = "wow_predictions"
PROP_LEDGER_JOINED_SOURCE = "wow_predictions+wow_outcomes"
NCAAB_FORWARD_JOINED_SOURCE = (
    "wow_v17_forward_evidence_captures+registrations+settlements"
)
RUNTIME_SOURCE_ROOT = "artifacts/wow-engine"
RUNTIME_DIGEST_PREFIX = b"WOW_RUNTIME_CODE_DIGEST_V1\n"
PREDICTION_RECEIPT_REF_RULE = "WOW_PREDICTION_RECEIPT_REF_V1"

RUNTIME_PROVENANCE_VERIFIED = "RUNTIME_PROVENANCE_VERIFIED"
RUNTIME_PROVENANCE_UNVERIFIED = "RUNTIME_PROVENANCE_UNVERIFIED"
RUNTIME_DEPLOYMENT_MISMATCH = "RUNTIME_DEPLOYMENT_MISMATCH"
RUNTIME_DIGEST_MISMATCH = "RUNTIME_DIGEST_MISMATCH"
RUNTIME_ATTESTATION_INVALID = "RUNTIME_ATTESTATION_INVALID"

RECEIPT_PROVENANCE_VERIFIED = "RECEIPT_PROVENANCE_VERIFIED"
RECEIPT_PROVENANCE_UNVERIFIED = "RECEIPT_PROVENANCE_UNVERIFIED"
EVIDENCE_UNAVAILABLE = "EVIDENCE_UNAVAILABLE"
RECEIPT_MISMATCH = "RECEIPT_MISMATCH"
RECEIPT_LOCK_UNPROVEN = "RECEIPT_LOCK_UNPROVEN"
NOT_CHECKED = "NOT_CHECKED"

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
RUN_ID_RE = re.compile(r"^[1-9][0-9]*$")

# Canonical evaluator row fields from PR #3381's SIRT-Stats contract.
EVALUATOR_RECEIPT_FIELDS = (
    "prediction_id",
    "official_event_id",
    "sport",
    "league",
    "participant",
    "opponent",
    "market_family",
    "market_identity",
    "period",
    "selection_side",
    "line_or_threshold",
    "settlement_identity",
    "model_family",
    "model_version",
    "artifact_sha256",
    "calibrator_sha256",
    "dataset_sha256",
    "source_manifest_sha256",
    "prediction_timestamp",
    "model_timestamp",
    "feature_as_of",
    "locked_at",
    "event_start_time",
    "event_end_time",
    "settled_at",
    "outcome",
    "calibrated_probability",
    "calibrated_lower_bound",
    "prediction_receipt_ref",
    "settlement_source_ref",
)

_TIMESTAMP_FIELDS = frozenset(
    {
        "prediction_timestamp",
        "model_timestamp",
        "feature_as_of",
        "locked_at",
        "event_start_time",
        "event_end_time",
        "settled_at",
    }
)
_PROBABILITY_FIELDS = frozenset({"calibrated_probability", "calibrated_lower_bound"})
_HASH_FIELDS = frozenset(
    {
        "artifact_sha256",
        "calibrator_sha256",
        "dataset_sha256",
        "source_manifest_sha256",
    }
)
_RUNTIME_RECORD_REQUIRED = (
    "repository",
    "ref",
    "commit_sha",
    "service_name",
    "render_service_id",
    "render_deploy_id",
    "runtime_code_sha256",
    "digest_rule",
    "provenance_policy_version",
    "workflow_run_id",
    "workflow_path",
    "issued_at",
    "expires_at",
    "deployment_status",
)
_LOCK_ENFORCEMENT_REQUIRED = (
    "policy_version",
    "server_assigned_at_insert",
    "caller_value_rejected",
    "update_blocked",
    "delete_blocked",
)


@dataclass(frozen=True)
class TrackedEntry:
    """One Git-tracked entry under ``artifacts/wow-engine/``.

    ``mode`` must be a regular-file mode (``100644`` or ``100755``) or a
    symlink mode (``120000``). For a symlink, ``content`` is the UTF-8 link
    target bytes as stored in the Git blob. Submodules and trees are rejected.
    """

    mode: str
    path: str
    content: bytes


@dataclass(frozen=True)
class CommitSnapshot:
    """Tracked entries read from one exact Git commit."""

    commit_sha: str
    entries: tuple[TrackedEntry, ...]


@dataclass(frozen=True)
class RuntimeTrustPolicy:
    """Owner-approved trust anchor for one production service.

    Values must come from protected configuration on ``main``. Do not build
    this object from a deployment receipt, submitted row or API response.
    """

    repository: str
    allowed_refs: tuple[str, ...]
    workflow_paths: tuple[str, ...]
    service_name: str
    render_service_id: str
    allowed_workflow_events: tuple[str, ...] = ("push", "workflow_dispatch", "schedule")
    expected_auto_deploy_trigger: str | None = None
    max_record_lifetime_seconds: int = 3600


@dataclass(frozen=True)
class ReceiptReadbackPolicy:
    """Owner-approved allowlists for a read-only receipt readback.

    Values must come from protected configuration on ``main``. A readback is
    not trusted merely because its own fields claim a source or principal.
    """

    allowed_sources: tuple[str, ...]
    allowed_principals: tuple[str, ...]
    allowed_lock_evidence_sources: tuple[str, ...]
    max_query_age_seconds: int = 300


class ProvenanceDigestError(ValueError):
    """Typed input failure while building the runtime code digest."""


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(SHA256_RE.fullmatch(value))


def _is_sha1(value: Any) -> bool:
    return isinstance(value, str) and bool(SHA1_RE.fullmatch(value))


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=str,
    ).encode("utf-8")


def _parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _reference_time(now: datetime | str | None) -> datetime | None:
    if now is None:
        return datetime.now(timezone.utc)
    return _parse_time(now)


def _bounded_result(
    *,
    runtime_status: str,
    receipt_status: str,
    blockers: Iterable[str],
    runtime_verified: bool = False,
    receipt_verified: bool = False,
    evidence: Mapping[str, Any] | None = None,
    rows_checked: int | None = None,
    rows_verified: int | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "runtime_provenance_status": runtime_status,
        "receipt_provenance_status": receipt_status,
        "runtime_provenance_verified": bool(runtime_verified),
        "receipt_provenance_verified": bool(receipt_verified),
        "provenance_policy_version": POLICY_VERSION,
        "blockers": sorted(set(blockers)),
        "can_execute": CAN_EXECUTE,
        "probability_publishable": PROBABILITY_PUBLISHABLE,
        "certification_recommendation": CERTIFICATION_RECOMMENDATION,
        "terminal_authority": TERMINAL_AUTHORITY,
        "read_only": True,
    }
    if evidence is not None:
        result["evidence"] = dict(evidence)
    if rows_checked is not None:
        result["rows_checked"] = rows_checked
    if rows_verified is not None:
        result["rows_verified"] = rows_verified
    return result


# ---------------------------------------------------------------------------
# Runtime code digest: WOW_RUNTIME_CODE_DIGEST_V1
# ---------------------------------------------------------------------------


def _validate_tracked_path(path: Any) -> bytes:
    if not isinstance(path, str) or not path:
        raise ProvenanceDigestError("RUNTIME_DIGEST_PATH_INVALID")
    if "\n" in path or "\r" in path or "\x00" in path:
        raise ProvenanceDigestError("RUNTIME_DIGEST_PATH_LINE_BREAK")
    if path.startswith("/") or "\\" in path:
        raise ProvenanceDigestError("RUNTIME_DIGEST_PATH_NOT_RELATIVE")
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ProvenanceDigestError("RUNTIME_DIGEST_PATH_TRAVERSAL")
    if not path.startswith(RUNTIME_SOURCE_ROOT + "/"):
        raise ProvenanceDigestError("RUNTIME_DIGEST_PATH_OUTSIDE_ROOT")
    try:
        return path.encode("utf-8", "strict")
    except UnicodeEncodeError as exc:
        raise ProvenanceDigestError("RUNTIME_DIGEST_PATH_NOT_UTF8") from exc


def compute_runtime_code_digest(entries: Iterable[TrackedEntry]) -> str:
    """Compute the frozen WOW_RUNTIME_CODE_DIGEST_V1 digest.

    Entries are sorted by UTF-8 path bytes. Regular files and symlinks are
    hashed as bytes (for symlinks those bytes are the link target). Submodule
    or tree modes are rejected. No timestamps, environment values or untracked
    files participate.
    """

    normalized: list[tuple[bytes, str, str, bytes]] = []
    seen: set[bytes] = set()
    for entry in entries:
        if not isinstance(entry, TrackedEntry):
            raise ProvenanceDigestError("RUNTIME_DIGEST_ENTRY_TYPE_INVALID")
        path_bytes = _validate_tracked_path(entry.path)
        if path_bytes in seen:
            raise ProvenanceDigestError("RUNTIME_DIGEST_DUPLICATE_PATH")
        seen.add(path_bytes)
        if entry.mode not in {"100644", "100755", "120000"}:
            if entry.mode == "160000":
                raise ProvenanceDigestError("RUNTIME_DIGEST_SUBMODULE_REJECTED")
            raise ProvenanceDigestError("RUNTIME_DIGEST_ENTRY_MODE_UNSUPPORTED")
        if not isinstance(entry.content, (bytes, bytearray)):
            raise ProvenanceDigestError("RUNTIME_DIGEST_ENTRY_CONTENT_INVALID")
        digest = sha256(bytes(entry.content)).hexdigest()
        normalized.append((path_bytes, entry.mode, digest, bytes(entry.content)))
    if not normalized:
        raise ProvenanceDigestError("RUNTIME_DIGEST_ENTRIES_EMPTY")
    normalized.sort(key=lambda item: item[0])
    lines = [
        f"{mode} {digest} {path_bytes.decode('utf-8')}\n".encode("utf-8")
        for path_bytes, mode, digest, _content in normalized
    ]
    return sha256(RUNTIME_DIGEST_PREFIX + b"".join(lines)).hexdigest()


def read_git_commit_snapshot(
    repo_root: Path | str, commit_sha: str
) -> CommitSnapshot:
    """Read tracked entries under the runtime root from one exact commit.

    This helper is GET-only: it uses ``git ls-tree`` and ``git cat-file`` and
    never tests, checks out or writes the repository. A caller that needs a
    remote commit must first materialize/read that exact commit in a trusted
    read-only way; the verifier never accepts a bare digest.
    """

    if not _is_sha1(commit_sha):
        raise ProvenanceDigestError("RUNTIME_DIGEST_COMMIT_INVALID")
    root = Path(repo_root)
    listing = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "ls-tree",
            "-r",
            "-z",
            commit_sha,
            "--",
            RUNTIME_SOURCE_ROOT,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if listing.returncode != 0:
        raise ProvenanceDigestError("RUNTIME_DIGEST_GIT_LS_TREE_FAILED")
    entries: list[TrackedEntry] = []
    for raw_record in listing.stdout.split(b"\x00"):
        if not raw_record:
            continue
        try:
            metadata, raw_path = raw_record.split(b"\t", 1)
            mode_b, type_b, object_b = metadata.split(b" ", 2)
            mode = mode_b.decode("ascii")
            object_type = type_b.decode("ascii")
            object_id = object_b.decode("ascii")
        except (ValueError, UnicodeDecodeError) as exc:
            raise ProvenanceDigestError("RUNTIME_DIGEST_GIT_ENTRY_INVALID") from exc
        if mode == "160000" or object_type == "commit":
            raise ProvenanceDigestError("RUNTIME_DIGEST_SUBMODULE_REJECTED")
        if object_type != "blob":
            raise ProvenanceDigestError("RUNTIME_DIGEST_ENTRY_TYPE_UNSUPPORTED")
        try:
            path = raw_path.decode("utf-8", "strict")
        except UnicodeDecodeError as exc:
            raise ProvenanceDigestError("RUNTIME_DIGEST_PATH_NOT_UTF8") from exc
        if not re.fullmatch(r"[0-9a-f]{40}", object_id):
            raise ProvenanceDigestError("RUNTIME_DIGEST_GIT_OBJECT_INVALID")
        blob = subprocess.run(
            ["git", "-C", str(root), "cat-file", "blob", object_id],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if blob.returncode != 0:
            raise ProvenanceDigestError("RUNTIME_DIGEST_GIT_BLOB_FAILED")
        entries.append(TrackedEntry(mode=mode, path=path, content=blob.stdout))
    if not entries:
        raise ProvenanceDigestError("RUNTIME_DIGEST_ENTRIES_EMPTY")
    # Validate deterministically before returning the snapshot.
    compute_runtime_code_digest(entries)
    entries.sort(key=lambda entry: entry.path.encode("utf-8"))
    return CommitSnapshot(commit_sha=commit_sha, entries=tuple(entries))


def compute_git_runtime_code_digest(repo_root: Path | str, commit_sha: str) -> str:
    """Read one exact commit and return its WOW_RUNTIME_CODE_DIGEST_V1 digest."""

    return compute_runtime_code_digest(read_git_commit_snapshot(repo_root, commit_sha).entries)


# ---------------------------------------------------------------------------
# Runtime provenance verification
# ---------------------------------------------------------------------------


def _runtime_evidence(
    record: Mapping[str, Any],
    policy: RuntimeTrustPolicy,
    workflow_run: Mapping[str, Any] | None,
    render_deploy: Mapping[str, Any] | None,
    recomputed_digest: str | None,
) -> dict[str, Any]:
    return {
        "repository": policy.repository,
        "commit_sha": record.get("commit_sha"),
        "service_name": record.get("service_name"),
        "render_service_id": record.get("render_service_id"),
        "render_deploy_id": record.get("render_deploy_id"),
        "runtime_code_sha256": record.get("runtime_code_sha256"),
        "recomputed_runtime_code_sha256": recomputed_digest,
        "digest_rule": record.get("digest_rule"),
        "workflow_run_id": str((workflow_run or {}).get("id") or record.get("workflow_run_id") or ""),
        "workflow_path": record.get("workflow_path"),
        "issued_at": record.get("issued_at"),
        "expires_at": record.get("expires_at"),
        "deployment_status": (render_deploy or {}).get("status") or record.get("deployment_status"),
        "ref": record.get("ref"),
    }


def _policy_is_valid(policy: Any) -> bool:
    if not isinstance(policy, RuntimeTrustPolicy):
        return False
    if not _text(policy.repository):
        return False
    if not policy.allowed_refs or any(not _text(ref) for ref in policy.allowed_refs):
        return False
    if not policy.workflow_paths or any(not _text(path) for path in policy.workflow_paths):
        return False
    if not _text(policy.service_name) or not _text(policy.render_service_id):
        return False
    if not policy.allowed_workflow_events or any(
        not _text(event) for event in policy.allowed_workflow_events
    ):
        return False
    if (
        isinstance(policy.max_record_lifetime_seconds, bool)
        or not isinstance(policy.max_record_lifetime_seconds, int)
        or policy.max_record_lifetime_seconds <= 0
    ):
        return False
    return True


def verify_runtime_provenance(
    *,
    deployment_record: Mapping[str, Any] | None,
    workflow_run: Mapping[str, Any] | None,
    render_service: Mapping[str, Any] | None,
    render_deploys: Any,
    approved_main_sha: str | None,
    commit_snapshot: CommitSnapshot | None,
    policy: RuntimeTrustPolicy,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Verify runtime code provenance from an approved deployment bundle.

    The caller must not pass a digest. The digest is recomputed from
    ``commit_snapshot``, which must be bound to the deployment's exact commit.
    All readback inputs must come from approved read-only sources; this pure
    function verifies their consistency and fails closed on absent evidence.
    """

    def unverified(blockers: list[str], evidence: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return _bounded_result(
            runtime_status=RUNTIME_PROVENANCE_UNVERIFIED,
            receipt_status=NOT_CHECKED,
            blockers=blockers,
            evidence=evidence,
        )

    if not _policy_is_valid(policy):
        return _bounded_result(
            runtime_status=RUNTIME_ATTESTATION_INVALID,
            receipt_status=NOT_CHECKED,
            blockers=["RUNTIME_TRUST_POLICY_INVALID"],
            evidence={"policy_present": isinstance(policy, RuntimeTrustPolicy)},
        )
    if not isinstance(deployment_record, Mapping) or not deployment_record:
        return unverified(["RUNTIME_DEPLOYMENT_RECORD_MISSING"], {"policy": policy.repository})
    if not isinstance(workflow_run, Mapping) or not workflow_run:
        return unverified(["RUNTIME_WORKFLOW_RUN_UNAVAILABLE"], {"policy": policy.repository})
    if not isinstance(render_service, Mapping) or not render_service:
        return unverified(["RENDER_SERVICE_READBACK_UNAVAILABLE"], {"policy": policy.repository})
    if render_deploys is None:
        return unverified(["RENDER_DEPLOY_READBACK_UNAVAILABLE"], {"policy": policy.repository})
    if not isinstance(approved_main_sha, str) or not _is_sha1(approved_main_sha):
        return unverified(
            ["APPROVED_MAIN_SHA_MISSING"] if not approved_main_sha else ["APPROVED_MAIN_SHA_INVALID"],
            {"policy": policy.repository},
        )
    if commit_snapshot is None:
        return unverified(["RUNTIME_COMMIT_SNAPSHOT_UNAVAILABLE"], {"policy": policy.repository})
    if not isinstance(commit_snapshot, CommitSnapshot):
        return unverified(["RUNTIME_COMMIT_SNAPSHOT_INVALID"], {"policy": policy.repository})

    record = deployment_record
    record_sha = record.get("commit_sha")
    blockers_attestation: list[str] = []
    blockers_deployment: list[str] = []
    blockers_digest: list[str] = []

    if not isinstance(record, Mapping):
        blockers_attestation.append("RUNTIME_DEPLOYMENT_RECORD_INVALID")
        record = {}

    for field in _RUNTIME_RECORD_REQUIRED:
        value = record.get(field)
        if not isinstance(value, str) or not value.strip():
            blockers_attestation.append(f"RUNTIME_RECORD_FIELD_MISSING:{field}")

    if record.get("can_execute") is not False and "can_execute" in record:
        blockers_attestation.append("RUNTIME_RECORD_CAN_EXECUTE_FORBIDDEN")
    if record.get("probability_publishable") is not False and "probability_publishable" in record:
        blockers_attestation.append("RUNTIME_RECORD_PUBLICATION_FORBIDDEN")

    if isinstance(record_sha, str) and record_sha and not _is_sha1(record_sha):
        blockers_attestation.append("RUNTIME_COMMIT_SHA_INVALID")
    runtime_digest = record.get("runtime_code_sha256")
    if isinstance(runtime_digest, str) and runtime_digest and not _is_sha256(runtime_digest):
        blockers_attestation.append("RUNTIME_CODE_SHA_INVALID")
    if record.get("digest_rule") and record.get("digest_rule") != RUNTIME_DIGEST_RULE:
        blockers_attestation.append("RUNTIME_DIGEST_RULE_INVALID")
    if record.get("provenance_policy_version") and record.get("provenance_policy_version") != POLICY_VERSION:
        blockers_attestation.append("RUNTIME_POLICY_VERSION_MISMATCH")
    if record.get("workflow_run_id") and not RUN_ID_RE.fullmatch(str(record.get("workflow_run_id"))):
        blockers_attestation.append("RUNTIME_WORKFLOW_RUN_ID_INVALID")

    reference_time = _reference_time(now)
    issued_at = _parse_time(record.get("issued_at"))
    expires_at = _parse_time(record.get("expires_at"))
    if reference_time is None:
        blockers_attestation.append("RUNTIME_REFERENCE_TIME_INVALID")
    if issued_at is None or expires_at is None:
        blockers_attestation.append("RUNTIME_TIME_WINDOW_INVALID")
    else:
        lifetime = (expires_at - issued_at).total_seconds()
        if lifetime <= 0:
            blockers_attestation.append("RUNTIME_TIME_WINDOW_INVALID")
        elif lifetime > policy.max_record_lifetime_seconds:
            blockers_attestation.append("RUNTIME_RECORD_LIFETIME_EXCEEDS_POLICY")
        if reference_time is not None:
            if issued_at > reference_time:
                blockers_attestation.append("RUNTIME_RECORD_NOT_YET_VALID")
            elif expires_at <= reference_time:
                blockers_attestation.append("RUNTIME_RECORD_EXPIRED")

    # Workflow claim verification. A wrong repository, workflow path, run ID,
    # ref, commit, event or unsuccessful conclusion is a bad identity claim.
    run = workflow_run
    run_repo = run.get("repository")
    run_head_repo = run.get("head_repository")
    run_repo_name = (
        run_repo.get("full_name") if isinstance(run_repo, Mapping) else None
    )
    run_head_repo_name = (
        run_head_repo.get("full_name") if isinstance(run_head_repo, Mapping) else None
    )
    record_run_id = str(record.get("workflow_run_id") or "")
    if str(run.get("id") or "") != record_run_id:
        blockers_attestation.append("RUNTIME_WORKFLOW_RUN_ID_MISMATCH")
    record_workflow_path = str(record.get("workflow_path") or "")
    if record_workflow_path not in policy.workflow_paths:
        blockers_attestation.append("RUNTIME_WORKFLOW_PATH_NOT_APPROVED")
    if str(run.get("path") or "") != record_workflow_path:
        blockers_attestation.append("RUNTIME_WORKFLOW_PATH_MISMATCH")
    if run_repo_name != policy.repository or run_head_repo_name != policy.repository:
        blockers_attestation.append("RUNTIME_WORKFLOW_REPOSITORY_MISMATCH")
    record_ref = str(record.get("ref") or "")
    if record_ref not in policy.allowed_refs:
        blockers_attestation.append("RUNTIME_REF_NOT_APPROVED")
    if str(run.get("head_branch") or "") != record_ref:
        blockers_attestation.append("RUNTIME_WORKFLOW_REF_MISMATCH")
    if record_sha and str(run.get("head_sha") or "") != record_sha:
        blockers_attestation.append("RUNTIME_WORKFLOW_SHA_MISMATCH")
    if str(run.get("status") or "") != "completed" or str(run.get("conclusion") or "") != "success":
        blockers_attestation.append("RUNTIME_WORKFLOW_NOT_SUCCESSFUL")
    if str(run.get("event") or "") not in policy.allowed_workflow_events:
        blockers_attestation.append("RUNTIME_WORKFLOW_EVENT_NOT_ALLOWED")

    # Repository/ref/commit and service/deploy binding.
    if str(record.get("repository") or "") != policy.repository:
        blockers_attestation.append("RUNTIME_REPOSITORY_MISMATCH")
    if record_sha and record_sha != approved_main_sha:
        blockers_deployment.append("RUNTIME_TARGET_NOT_CURRENT_MAIN")
    if str(record.get("service_name") or "") != policy.service_name:
        blockers_deployment.append("RENDER_SERVICE_NAME_MISMATCH")
    if str(record.get("render_service_id") or "") != policy.render_service_id:
        blockers_deployment.append("RENDER_SERVICE_ID_MISMATCH")
    if str(record.get("deployment_status") or "").lower() != "live":
        blockers_deployment.append("RUNTIME_DEPLOYMENT_NOT_LIVE")
    if str(render_service.get("id") or "") != policy.render_service_id:
        blockers_deployment.append("RENDER_SERVICE_READBACK_ID_MISMATCH")
    if str(render_service.get("name") or "") != policy.service_name:
        blockers_deployment.append("RENDER_SERVICE_READBACK_NAME_MISMATCH")
    expected_repo_url = "https://github.com/" + policy.repository
    if str(render_service.get("repo") or "") != expected_repo_url:
        blockers_deployment.append("RENDER_SERVICE_REPOSITORY_MISMATCH")
    if str(render_service.get("branch") or "") != record_ref:
        blockers_deployment.append("RENDER_SERVICE_BRANCH_MISMATCH")
    if policy.expected_auto_deploy_trigger is not None:
        if str(render_service.get("autoDeployTrigger") or "") != policy.expected_auto_deploy_trigger:
            blockers_deployment.append("RENDER_SERVICE_AUTO_DEPLOY_TRIGGER_MISMATCH")

    deploy_items: list[Mapping[str, Any]] = []
    if isinstance(render_deploys, Mapping) and isinstance(render_deploys.get("deploys"), list):
        raw_deploys = render_deploys["deploys"]
    elif isinstance(render_deploys, list):
        raw_deploys = render_deploys
    else:
        raw_deploys = None
    if raw_deploys is None:
        blockers_attestation.append("RENDER_DEPLOY_READBACK_MALFORMED")
    else:
        for item in raw_deploys:
            if not isinstance(item, Mapping):
                blockers_attestation.append("RENDER_DEPLOY_READBACK_MALFORMED")
                break
            if "deploy" in item:
                if not isinstance(item.get("deploy"), Mapping):
                    blockers_attestation.append("RENDER_DEPLOY_READBACK_MALFORMED")
                    break
                normalized = item["deploy"]
            else:
                normalized = item
            deploy_items.append(normalized)

    live_deploys = [item for item in deploy_items if str(item.get("status") or "") == "live"]
    live_deploy: Mapping[str, Any] | None = None
    if len(live_deploys) == 0:
        blockers_deployment.append("RENDER_LIVE_DEPLOY_MISSING")
    elif len(live_deploys) > 1:
        blockers_deployment.append("RENDER_LIVE_DEPLOY_NOT_UNIQUE")
    else:
        live_deploy = live_deploys[0]
        live_deploy_id = str(live_deploy.get("id") or "")
        live_commit_obj = live_deploy.get("commit")
        live_commit = (
            str(live_commit_obj.get("id") or "")
            if isinstance(live_commit_obj, Mapping)
            else ""
        )
        if live_deploy_id != str(record.get("render_deploy_id") or ""):
            blockers_deployment.append("RENDER_DEPLOY_ID_MISMATCH")
        if live_commit != record_sha:
            blockers_deployment.append("RENDER_LIVE_COMMIT_MISMATCH")
    if commit_snapshot.commit_sha != record_sha:
        blockers_deployment.append("RUNTIME_COMMIT_SNAPSHOT_MISMATCH")

    recomputed_digest: str | None = None
    if isinstance(commit_snapshot, CommitSnapshot):
        try:
            recomputed_digest = compute_runtime_code_digest(commit_snapshot.entries)
        except ProvenanceDigestError as exc:
            blockers_attestation.append(f"RUNTIME_DIGEST_INPUT_INVALID:{exc}")
        else:
            if isinstance(runtime_digest, str) and _is_sha256(runtime_digest):
                if recomputed_digest != runtime_digest:
                    blockers_digest.append("RUNTIME_DIGEST_MISMATCH")

    evidence = _runtime_evidence(record, policy, workflow_run, live_deploy, recomputed_digest)
    if blockers_attestation:
        return _bounded_result(
            runtime_status=RUNTIME_ATTESTATION_INVALID,
            receipt_status=NOT_CHECKED,
            blockers=[*blockers_attestation, *blockers_deployment, *blockers_digest],
            evidence=evidence,
        )
    if blockers_deployment:
        return _bounded_result(
            runtime_status=RUNTIME_DEPLOYMENT_MISMATCH,
            receipt_status=NOT_CHECKED,
            blockers=[*blockers_deployment, *blockers_digest],
            evidence=evidence,
        )
    if blockers_digest:
        return _bounded_result(
            runtime_status=RUNTIME_DIGEST_MISMATCH,
            receipt_status=NOT_CHECKED,
            blockers=blockers_digest,
            evidence=evidence,
        )
    return _bounded_result(
        runtime_status=RUNTIME_PROVENANCE_VERIFIED,
        receipt_status=NOT_CHECKED,
        blockers=[],
        runtime_verified=True,
        evidence=evidence,
    )


# ---------------------------------------------------------------------------
# Receipt provenance verification
# ---------------------------------------------------------------------------


def prediction_receipt_ref(
    *, prediction_id: str, source_snapshot_id: str, query_snapshot_hash: str
) -> str:
    """Generate a reference bound to the persisted key and query snapshot."""

    prediction_text = _text(prediction_id)
    snapshot_text = _text(source_snapshot_id)
    query_hash = _text(query_snapshot_hash)
    if not prediction_text or not snapshot_text or not _is_sha256(query_hash):
        raise ValueError("PREDICTION_RECEIPT_REF_INPUT_INVALID")
    payload = {
        "prediction_id": prediction_text,
        "source_snapshot_id": snapshot_text,
        "query_snapshot_hash": query_hash,
    }
    material = PREDICTION_RECEIPT_REF_RULE + "\n" + _canonical_json_bytes(payload).decode("utf-8")
    return sha256(material.encode("utf-8")).hexdigest()


def receipt_readback_snapshot_hash(readback: Mapping[str, Any]) -> str:
    """Hash a readback envelope, excluding its own ``snapshot_hash`` field.

    The hash covers every other field in the readback object, including query
    identity, row count, rows, lock enforcement evidence and result flags.
    """

    if not isinstance(readback, Mapping):
        raise ValueError("RECEIPT_READBACK_INVALID")
    payload = {key: value for key, value in readback.items() if key != "snapshot_hash"}
    return sha256(_canonical_json_bytes(payload)).hexdigest()


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def _normalize_outcome(value: Any) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int) and value in (0, 1):
        return value
    if isinstance(value, str) and value.strip() in {"0", "1"}:
        return int(value.strip())
    return None


def _values_equal(field: str, submitted: Any, persisted: Any) -> bool:
    if field in _TIMESTAMP_FIELDS:
        submitted_time = _parse_time(submitted)
        persisted_time = _parse_time(persisted)
        if submitted_time is not None and persisted_time is not None:
            return submitted_time == persisted_time
        return str(submitted).strip() == str(persisted).strip()
    if field in _PROBABILITY_FIELDS:
        submitted_number = _decimal(submitted)
        persisted_number = _decimal(persisted)
        return (
            submitted_number is not None
            and persisted_number is not None
            and submitted_number == persisted_number
        )
    if field == "line_or_threshold":
        submitted_number = _decimal(submitted)
        persisted_number = _decimal(persisted)
        if submitted_number is not None and persisted_number is not None:
            return submitted_number == persisted_number
        return str(submitted).strip() == str(persisted).strip()
    if field == "outcome":
        submitted_outcome = _normalize_outcome(submitted)
        persisted_outcome = _normalize_outcome(persisted)
        return (
            submitted_outcome is not None
            and persisted_outcome is not None
            and submitted_outcome == persisted_outcome
        )
    if field in _HASH_FIELDS:
        return isinstance(submitted, str) and isinstance(persisted, str) and submitted == persisted
    return submitted == persisted


def _receipt_evidence(readback: Mapping[str, Any]) -> dict[str, Any]:
    rows = readback.get("rows")
    evidence_rows: list[dict[str, Any]] = []
    if isinstance(rows, list):
        for item in rows:
            if not isinstance(item, Mapping):
                evidence_rows.append({"invalid": True})
                continue
            persisted = item.get("persisted_fields")
            evidence_rows.append(
                {
                    "source": item.get("source"),
                    "row_key": dict(item.get("row_key") or {})
                    if isinstance(item.get("row_key"), Mapping)
                    else item.get("row_key"),
                    "persisted_fields": dict(persisted)
                    if isinstance(persisted, Mapping)
                    else persisted,
                }
            )
    return {
        "query_version": readback.get("query_version"),
        "authenticated_principal": readback.get("authenticated_principal"),
        "server_query_time": readback.get("server_query_time"),
        "row_count": readback.get("row_count"),
        "snapshot_hash": readback.get("snapshot_hash"),
        "lock_enforcement": dict(readback.get("lock_enforcement") or {})
        if isinstance(readback.get("lock_enforcement"), Mapping)
        else readback.get("lock_enforcement"),
        "rows": evidence_rows,
    }


def _receipt_result(
    *,
    status: str,
    blockers: Iterable[str],
    readback: Mapping[str, Any] | None = None,
    rows_checked: int = 0,
    rows_verified: int = 0,
) -> dict[str, Any]:
    return _bounded_result(
        runtime_status=NOT_CHECKED,
        receipt_status=status,
        blockers=blockers,
        receipt_verified=status == RECEIPT_PROVENANCE_VERIFIED,
        evidence=_receipt_evidence(readback) if isinstance(readback, Mapping) else None,
        rows_checked=rows_checked,
        rows_verified=rows_verified,
    )


def _copy_present(
    target: dict[str, Any], row: Mapping[str, Any] | None, target_field: str, source_field: str
) -> None:
    if isinstance(row, Mapping) and source_field in row:
        target[target_field] = row[source_field]


def prop_ledger_persisted_fields(
    prediction_row: Mapping[str, Any], outcome_row: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Map only real ``wow_predictions``/``wow_outcomes`` columns to SIRT fields.

    Fields with no authoritative persisted column are omitted, not inferred.
    The verifier will return EVIDENCE_UNAVAILABLE for each omitted field.
    """

    fields: dict[str, Any] = {}
    for target, source in (
        ("prediction_id", "prediction_id"),
        ("official_event_id", "event_id"),
        ("sport", "sport"),
        ("participant", "player"),
        ("opponent", "opponent"),
        ("market_family", "market_family"),
        ("selection_side", "direction"),
        ("line_or_threshold", "line"),
        ("model_family", "model_family"),
        ("model_version", "model_artifact_version"),
        ("artifact_sha256", "model_artifact_checksum"),
        ("dataset_sha256", "training_dataset_hash"),
        ("prediction_timestamp", "created_at"),
        ("model_timestamp", "model_timestamp"),
        ("locked_at", "locked_at"),
        ("event_start_time", "event_start_time"),
        ("calibrated_probability", "calibrated_probability"),
        ("calibrated_lower_bound", "calibrated_probability_lower_bound"),
        ("source_snapshot_id", "source_snapshot_id"),
    ):
        _copy_present(fields, prediction_row, target, source)
    if isinstance(outcome_row, Mapping):
        _copy_present(fields, outcome_row, "settled_at", "settlement_timestamp")
        _copy_present(fields, outcome_row, "settlement_source_ref", "outcome_id")
        push = outcome_row.get("push")
        void = outcome_row.get("void")
        hit = outcome_row.get("hit")
        if push is not True and void is not True and isinstance(hit, bool):
            fields["outcome"] = int(hit)
    return fields


def prop_ledger_receipt_record(
    prediction_row: Mapping[str, Any], outcome_row: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Build one read-only readback record from raw prop-ledger persisted rows."""

    fields = prop_ledger_persisted_fields(prediction_row, outcome_row)
    row_key: dict[str, Any] = {"prediction_id": prediction_row.get("prediction_id")}
    if isinstance(outcome_row, Mapping) and not _blank(outcome_row.get("outcome_id")):
        row_key["outcome_id"] = outcome_row.get("outcome_id")
    return {
        "source": PROP_LEDGER_JOINED_SOURCE if isinstance(outcome_row, Mapping) else PROP_LEDGER_SOURCE,
        "row_key": row_key,
        "persisted_fields": fields,
    }


def ncaab_forward_persisted_fields(
    registration_row: Mapping[str, Any] | None,
    capture_row: Mapping[str, Any],
    settlement_row: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Map only real NCAAB forward-evidence columns to SIRT fields.

    Draw, void, unselected, absent and unbound values are omitted rather than
    inferred. The verifier returns EVIDENCE_UNAVAILABLE for each omitted field.
    """

    fields: dict[str, Any] = {}
    for target, source in (
        ("prediction_id", "capture_id"),
        ("official_event_id", "official_event_id"),
        ("sport", "sport"),
        ("league", "league"),
        ("model_version", "model_artifact_version"),
        ("artifact_sha256", "artifact_checksum"),
        ("prediction_timestamp", "created_at"),
        ("event_start_time", "event_start_time_utc"),
        ("selection_side", "selected_outcome"),
        ("calibrated_lower_bound", "calibrated_lower_bound"),
    ):
        _copy_present(fields, capture_row, target, source)
    if isinstance(registration_row, Mapping):
        _copy_present(fields, registration_row, "market_family", "market_family")
        _copy_present(fields, registration_row, "model_family", "model_family")
        _copy_present(fields, registration_row, "dataset_sha256", "training_dataset_hash")
    selected = capture_row.get("selected_outcome")
    probabilities = capture_row.get("probabilities")
    if selected in {"HOME", "AWAY", "DRAW"} and isinstance(probabilities, Mapping):
        value = probabilities.get(selected)
        if not isinstance(value, bool) and isinstance(value, (int, float)):
            fields["calibrated_probability"] = value
    if selected == "HOME":
        _copy_present(fields, capture_row, "participant", "home_participant")
        _copy_present(fields, capture_row, "opponent", "away_participant")
    elif selected == "AWAY":
        _copy_present(fields, capture_row, "participant", "away_participant")
        _copy_present(fields, capture_row, "opponent", "home_participant")
    if isinstance(settlement_row, Mapping):
        _copy_present(fields, settlement_row, "settlement_source_ref", "settlement_id")
        outcome = settlement_row.get("outcome")
        if selected in {"HOME", "AWAY"} and outcome in {"HOME", "AWAY"}:
            fields["outcome"] = 1 if selected == outcome else 0
    return fields


def ncaab_forward_receipt_record(
    registration_row: Mapping[str, Any] | None,
    capture_row: Mapping[str, Any],
    settlement_row: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one read-only readback record from raw NCAAB forward-evidence rows."""

    fields = ncaab_forward_persisted_fields(registration_row, capture_row, settlement_row)
    row_key: dict[str, Any] = {"capture_id": capture_row.get("capture_id")}
    if isinstance(registration_row, Mapping) and not _blank(registration_row.get("registration_id")):
        row_key["registration_id"] = registration_row.get("registration_id")
    if isinstance(settlement_row, Mapping) and not _blank(settlement_row.get("settlement_id")):
        row_key["settlement_id"] = settlement_row.get("settlement_id")
    return {
        "source": NCAAB_FORWARD_JOINED_SOURCE,
        "row_key": row_key,
        "persisted_fields": fields,
    }


def _validate_readback_envelope(
    readback: Mapping[str, Any], now: datetime | str | None, policy: ReceiptReadbackPolicy
) -> tuple[list[str], list[str]]:
    """Return (unverified blockers, mismatch blockers) for the envelope."""

    unverified: list[str] = []
    mismatch: list[str] = []
    if readback.get("query_version") != RECEIPT_READBACK_QUERY_VERSION:
        unverified.append("RECEIPT_READBACK_QUERY_VERSION_INVALID")
    if readback.get("read_only") is not True:
        unverified.append("RECEIPT_READBACK_NOT_READ_ONLY")
    if readback.get("can_execute") is not False:
        unverified.append("RECEIPT_READBACK_CAN_EXECUTE_NOT_FALSE")
    principal = readback.get("authenticated_principal")
    if not isinstance(principal, str) or not principal.strip():
        unverified.append("RECEIPT_PRINCIPAL_MISSING")
    elif principal not in policy.allowed_principals:
        unverified.append("RECEIPT_PRINCIPAL_NOT_APPROVED")
    query_time = _parse_time(readback.get("server_query_time"))
    reference = _reference_time(now)
    if query_time is None:
        unverified.append("RECEIPT_QUERY_TIME_INVALID")
    elif reference is not None:
        if query_time > reference:
            unverified.append("RECEIPT_QUERY_TIME_IN_FUTURE")
        elif (reference - query_time).total_seconds() > policy.max_query_age_seconds:
            unverified.append("RECEIPT_QUERY_TIME_STALE")
    if not _is_sha256(readback.get("snapshot_hash")):
        unverified.append("RECEIPT_SNAPSHOT_HASH_MISSING_OR_INVALID")
    rows = readback.get("rows")
    if not isinstance(rows, list):
        mismatch.append("RECEIPT_ROWS_INVALID")
        return unverified, mismatch
    row_count = readback.get("row_count")
    if isinstance(row_count, bool) or not isinstance(row_count, int) or row_count != len(rows):
        mismatch.append("RECEIPT_ROW_COUNT_MISMATCH")
    try:
        computed_snapshot = receipt_readback_snapshot_hash(readback)
    except (TypeError, ValueError):
        mismatch.append("RECEIPT_SNAPSHOT_HASH_UNCOMPUTABLE")
    else:
        if readback.get("snapshot_hash") != computed_snapshot:
            mismatch.append("QUERY_SNAPSHOT_MISMATCH")
    return unverified, mismatch


def _receipt_policy_is_valid(policy: Any) -> bool:
    if not isinstance(policy, ReceiptReadbackPolicy):
        return False
    for values in (
        policy.allowed_sources,
        policy.allowed_principals,
        policy.allowed_lock_evidence_sources,
    ):
        if not values or any(not isinstance(value, str) or not value.strip() for value in values):
            return False
    if (
        isinstance(policy.max_query_age_seconds, bool)
        or not isinstance(policy.max_query_age_seconds, int)
        or policy.max_query_age_seconds <= 0
    ):
        return False
    return True


def _lock_enforcement_blockers(
    readback: Mapping[str, Any], policy: ReceiptReadbackPolicy
) -> list[str]:
    proof = readback.get("lock_enforcement")
    if not isinstance(proof, Mapping):
        return ["LOCK_ENFORCEMENT_UNPROVEN"]
    blockers: list[str] = []
    source = proof.get("source")
    if not isinstance(source, str) or not source.strip():
        blockers.append("LOCK_ENFORCEMENT_SOURCE_MISSING")
    elif source not in policy.allowed_lock_evidence_sources:
        blockers.append("LOCK_EVIDENCE_SOURCE_NOT_APPROVED")
    if not isinstance(proof.get("table"), str) or not proof.get("table", "").strip():
        blockers.append("LOCK_ENFORCEMENT_TABLE_MISSING")
    if proof.get("column") != "locked_at":
        blockers.append("LOCK_ENFORCEMENT_COLUMN_MISMATCH")
    if proof.get("policy_version") != LOCK_ENFORCEMENT_POLICY_VERSION:
        blockers.append("LOCK_ENFORCEMENT_POLICY_MISMATCH")
    for field in _LOCK_ENFORCEMENT_REQUIRED[1:]:
        if proof.get(field) is not True:
            blockers.append("LOCK_ENFORCEMENT_UNPROVEN")
            break
    return sorted(set(blockers))


def verify_receipt_provenance(
    submitted_rows: Sequence[Mapping[str, Any]] | None,
    readback: Mapping[str, Any] | None,
    *,
    policy: ReceiptReadbackPolicy | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Verify submitted SIRT rows against a read-only persisted readback.

    ``policy`` is the owner-approved allowlist from protected configuration.
    It names the permitted readback sources, authenticated read-only
    principals, lock-evidence sources and maximum query age.

    ``readback`` must contain::

        {
          "query_version": RECEIPT_READBACK_QUERY_VERSION,
          "read_only": True,
          "can_execute": False,
          "authenticated_principal": "...",
          "server_query_time": "<aware ISO-8601>",
          "row_count": N,
          "snapshot_hash": "<sha256 of this object without snapshot_hash>",
          "lock_enforcement": {
             "source": "approved schema evidence source",
             "table": "...",
             "column": "locked_at",
             "policy_version": LOCK_ENFORCEMENT_POLICY_VERSION,
             "server_assigned_at_insert": True,
             "caller_value_rejected": True,
             "update_blocked": True,
             "delete_blocked": True
          },
          "rows": [
             {
               "source": "approved table or record name",
               "row_key": {... exact persisted row keys ...},
               "persisted_fields": {
                  ... canonical evaluator fields plus source_snapshot_id ...
               }
             }
          ]
        }

    Missing persisted fields return EVIDENCE_UNAVAILABLE for the exact field.
    Submitted values never fill a missing persisted value. Unapproved sources,
    principals, stale queries or policy failures return
    RECEIPT_PROVENANCE_UNVERIFIED. Missing, extra or changed rows and bad
    snapshot hashes return RECEIPT_MISMATCH. Missing server-owned lock proof or
    failing lock chronology returns RECEIPT_LOCK_UNPROVEN.
    """

    rows_checked = len(submitted_rows) if isinstance(submitted_rows, Sequence) and not isinstance(submitted_rows, (str, bytes)) else 0
    if not _receipt_policy_is_valid(policy):
        return _receipt_result(
            status=RECEIPT_PROVENANCE_UNVERIFIED,
            blockers=["RECEIPT_READBACK_POLICY_INVALID"],
            rows_checked=rows_checked,
        )
    if not isinstance(readback, Mapping):
        return _receipt_result(
            status=RECEIPT_PROVENANCE_UNVERIFIED,
            blockers=["RECEIPT_READBACK_MISSING"],
            rows_checked=rows_checked,
        )
    unverified, mismatch = _validate_readback_envelope(readback, now, policy)
    if unverified:
        return _receipt_result(
            status=RECEIPT_PROVENANCE_UNVERIFIED,
            blockers=unverified + mismatch,
            readback=readback,
            rows_checked=rows_checked,
        )
    if mismatch:
        return _receipt_result(
            status=RECEIPT_MISMATCH,
            blockers=mismatch,
            readback=readback,
            rows_checked=rows_checked,
        )
    if not isinstance(submitted_rows, Sequence) or isinstance(submitted_rows, (str, bytes)):
        return _receipt_result(
            status=RECEIPT_MISMATCH,
            blockers=["SUBMITTED_ROWS_INVALID"],
            readback=readback,
            rows_checked=rows_checked,
        )
    if not submitted_rows:
        return _receipt_result(
            status=RECEIPT_MISMATCH,
            blockers=["SUBMITTED_ROWS_MISSING"],
            readback=readback,
            rows_checked=0,
        )

    unavailable: list[str] = []
    mismatch = []
    lock_blockers: list[str] = []
    lock_blockers.extend(_lock_enforcement_blockers(readback, policy))

    raw_rows = readback.get("rows")
    assert isinstance(raw_rows, list)
    persisted_by_id: dict[str, dict[str, Any]] = {}
    persisted_row_keys: set[str] = set()
    for index, item in enumerate(raw_rows):
        if not isinstance(item, Mapping):
            mismatch.append(f"RECEIPT_ROW_INVALID:{index}")
            continue
        source = item.get("source")
        row_key = item.get("row_key")
        fields = item.get("persisted_fields")
        if not isinstance(source, str) or not source.strip():
            mismatch.append(f"RECEIPT_SOURCE_MISSING:{index}")
        elif source not in policy.allowed_sources:
            unverified.append(f"RECEIPT_SOURCE_NOT_APPROVED:{index}")
        if not isinstance(row_key, Mapping) or not row_key:
            mismatch.append(f"RECEIPT_ROW_KEY_MISSING:{index}")
        else:
            try:
                row_key_text = _canonical_json_bytes(row_key).decode("utf-8")
            except (TypeError, ValueError):
                row_key_text = ""
            if not row_key_text:
                mismatch.append(f"RECEIPT_ROW_KEY_INVALID:{index}")
            elif row_key_text in persisted_row_keys:
                mismatch.append(f"RECEIPT_ROW_DUPLICATE:{index}")
            else:
                persisted_row_keys.add(row_key_text)
        if not isinstance(fields, Mapping):
            mismatch.append(f"RECEIPT_ROW_FIELDS_MISSING:{index}")
            continue
        prediction_id = fields.get("prediction_id")
        if _blank(prediction_id):
            mismatch.append(f"RECEIPT_ROW_IDENTITY_MISSING:{index}")
            continue
        prediction_text = str(prediction_id)
        if prediction_text in persisted_by_id:
            mismatch.append(f"RECEIPT_ROW_DUPLICATE_PREDICTION:{prediction_text}")
            continue
        persisted_by_id[prediction_text] = {
            "source": source,
            "row_key": dict(row_key) if isinstance(row_key, Mapping) else row_key,
            "fields": dict(fields),
        }
        if isinstance(row_key, Mapping) and "prediction_id" in row_key:
            if str(row_key.get("prediction_id")) != prediction_text:
                mismatch.append(f"RECEIPT_ROW_KEY_MISMATCH:{prediction_text}")

    submitted_by_id: dict[str, Mapping[str, Any]] = {}
    submitted_order: list[str] = []
    for index, raw in enumerate(submitted_rows):
        if not isinstance(raw, Mapping):
            mismatch.append(f"SUBMITTED_ROW_INVALID:{index}")
            continue
        prediction_value = raw.get("prediction_id")
        if _blank(prediction_value):
            mismatch.append(f"RECEIPT_FIELD_MISMATCH:prediction_id")
            continue
        prediction_text = str(prediction_value)
        if prediction_text in submitted_by_id:
            mismatch.append(f"SUBMITTED_ROW_DUPLICATE:{prediction_text}")
            continue
        submitted_by_id[prediction_text] = raw
        submitted_order.append(prediction_text)

    for prediction_text in submitted_order:
        if prediction_text not in persisted_by_id:
            mismatch.append(f"RECEIPT_ROW_MISSING:{prediction_text}")
    for prediction_text in persisted_by_id:
        if prediction_text not in submitted_by_id:
            mismatch.append(f"RECEIPT_ROW_EXTRA:{prediction_text}")

    rows_verified = 0
    for prediction_text in submitted_order:
        persisted_record = persisted_by_id.get(prediction_text)
        if persisted_record is None:
            continue
        submitted = submitted_by_id[prediction_text]
        fields = persisted_record["fields"]
        row_clean = True
        for field in EVALUATOR_RECEIPT_FIELDS:
            if field == "prediction_receipt_ref":
                source_snapshot_id = fields.get("source_snapshot_id")
                if _blank(source_snapshot_id):
                    unavailable.append("EVIDENCE_UNAVAILABLE:source_snapshot_id")
                    unavailable.append("EVIDENCE_UNAVAILABLE:prediction_receipt_ref")
                    row_clean = False
                    continue
                try:
                    expected_ref = prediction_receipt_ref(
                        prediction_id=prediction_text,
                        source_snapshot_id=str(source_snapshot_id),
                        query_snapshot_hash=str(readback["snapshot_hash"]),
                    )
                except ValueError:
                    unavailable.append("EVIDENCE_UNAVAILABLE:prediction_receipt_ref")
                    row_clean = False
                    continue
                submitted_ref = submitted.get(field)
                if _blank(submitted_ref):
                    mismatch.append(f"RECEIPT_FIELD_MISMATCH:{field}")
                    row_clean = False
                elif submitted_ref != expected_ref:
                    mismatch.append(f"RECEIPT_FIELD_MISMATCH:{field}")
                    row_clean = False
                continue

            if field not in fields:
                unavailable.append(f"EVIDENCE_UNAVAILABLE:{field}")
                row_clean = False
                continue
            persisted_value = fields[field]
            submitted_value = submitted.get(field)
            if _blank(persisted_value):
                if _blank(submitted_value):
                    unavailable.append(f"EVIDENCE_UNAVAILABLE:{field}")
                else:
                    mismatch.append(f"RECEIPT_FIELD_MISMATCH:{field}")
                row_clean = False
                continue
            if field not in submitted or not _values_equal(field, submitted_value, persisted_value):
                mismatch.append(f"RECEIPT_FIELD_MISMATCH:{field}")
                row_clean = False
        if row_clean:
            rows_verified += 1

        def present(field: str) -> bool:
            return field in fields and not _blank(fields.get(field))

        parsed_times = {
            field: _parse_time(fields.get(field))
            for field in _TIMESTAMP_FIELDS
            if present(field)
        }
        invalid_times = sorted(
            field for field, value in parsed_times.items() if value is None
        )
        for field in invalid_times:
            if field in {"locked_at", "event_start_time"}:
                lock_blockers.append(
                    f"RECEIPT_LOCK_CHRONOLOGY_UNPROVEN:{prediction_text}"
                )
            else:
                mismatch.append(
                    f"RECEIPT_CHRONOLOGY_INVALID:invalid_timestamp:{field}:{prediction_text}"
                )
        lock_time = parsed_times.get("locked_at")
        event_start = parsed_times.get("event_start_time")
        if lock_time is not None and event_start is not None:
            if lock_time >= event_start:
                lock_blockers.append(f"LOCK_AT_OR_AFTER_EVENT_START:{prediction_text}")
            model_time = parsed_times.get("model_timestamp")
            prediction_time = parsed_times.get("prediction_timestamp")
            if model_time is not None and model_time > lock_time:
                lock_blockers.append(f"MODEL_INVOCATION_AFTER_IMMUTABLE_LOCK:{prediction_text}")
            if prediction_time is not None and prediction_time > lock_time:
                lock_blockers.append(f"PREDICTION_AFTER_IMMUTABLE_LOCK:{prediction_text}")
        feature_time = parsed_times.get("feature_as_of")
        model_time = parsed_times.get("model_timestamp")
        prediction_time = parsed_times.get("prediction_timestamp")
        event_end = parsed_times.get("event_end_time")
        settled_time = parsed_times.get("settled_at")
        if feature_time is not None and model_time is not None and feature_time > model_time:
            mismatch.append(f"FEATURE_AFTER_MODEL_INVOCATION:{prediction_text}")
        if model_time is not None and prediction_time is not None and model_time > prediction_time:
            mismatch.append(f"MODEL_INVOCATION_AFTER_PREDICTION:{prediction_text}")
        if event_end is not None and event_start is not None:
            if event_end < event_start:
                mismatch.append(f"EVENT_END_PRECEDES_START:{prediction_text}")
            if settled_time is not None and settled_time < event_end:
                mismatch.append(f"SETTLEMENT_PRECEDES_EVENT_END:{prediction_text}")

    if unverified:
        status = RECEIPT_PROVENANCE_UNVERIFIED
    elif mismatch:
        status = RECEIPT_MISMATCH
    elif unavailable:
        status = EVIDENCE_UNAVAILABLE
    elif lock_blockers:
        status = RECEIPT_LOCK_UNPROVEN
    else:
        status = RECEIPT_PROVENANCE_VERIFIED
    blockers = [
        *unverified,
        *mismatch,
        *unavailable,
        *lock_blockers,
    ]
    return _receipt_result(
        status=status,
        blockers=blockers,
        readback=readback,
        rows_checked=len(submitted_rows),
        rows_verified=rows_verified if status == RECEIPT_PROVENANCE_VERIFIED else 0,
    )


def verify_receipt_provenance_from_reader(
    submitted_rows: Sequence[Mapping[str, Any]] | None,
    readback_reader: Any,
    *,
    policy: ReceiptReadbackPolicy | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Call a read-only readback provider and fail closed if access fails.

    The provider must be an approved read-only callable. Any exception is a
    typed unavailable-source failure; submitted rows are never used as a
    fallback.
    """

    rows_checked = len(submitted_rows) if isinstance(submitted_rows, Sequence) and not isinstance(submitted_rows, (str, bytes)) else 0
    if not _receipt_policy_is_valid(policy):
        return _receipt_result(
            status=RECEIPT_PROVENANCE_UNVERIFIED,
            blockers=["RECEIPT_READBACK_POLICY_INVALID"],
            rows_checked=rows_checked,
        )
    if not callable(readback_reader):
        return _receipt_result(
            status=RECEIPT_PROVENANCE_UNVERIFIED,
            blockers=["RECEIPT_READBACK_READER_INVALID"],
            rows_checked=rows_checked,
        )
    try:
        readback = readback_reader()
    except Exception as exc:  # never expose exception text or inputs
        return _receipt_result(
            status=RECEIPT_PROVENANCE_UNVERIFIED,
            blockers=[f"RECEIPT_READBACK_SOURCE_UNAVAILABLE:{type(exc).__name__}"],
            rows_checked=rows_checked,
        )
    return verify_receipt_provenance(submitted_rows, readback, policy=policy, now=now)


__all__ = [
    "CAN_EXECUTE",
    "CERTIFICATION_RECOMMENDATION",
    "CommitSnapshot",
    "EVALUATOR_RECEIPT_FIELDS",
    "EVIDENCE_UNAVAILABLE",
    "LOCK_ENFORCEMENT_POLICY_VERSION",
    "NOT_CHECKED",
    "POLICY_VERSION",
    "PREDICTION_RECEIPT_REF_RULE",
    "PROBABILITY_PUBLISHABLE",
    "ProvenanceDigestError",
    "RECEIPT_MISMATCH",
    "RECEIPT_LOCK_UNPROVEN",
    "RECEIPT_PROVENANCE_UNVERIFIED",
    "RECEIPT_PROVENANCE_VERIFIED",
    "RECEIPT_READBACK_QUERY_VERSION",
    "RUNTIME_ATTESTATION_INVALID",
    "RUNTIME_DEPLOYMENT_MISMATCH",
    "RUNTIME_DIGEST_MISMATCH",
    "RUNTIME_DIGEST_RULE",
    "RUNTIME_PROVENANCE_UNVERIFIED",
    "RUNTIME_PROVENANCE_VERIFIED",
    "RUNTIME_SOURCE_ROOT",
    "NCAAB_FORWARD_JOINED_SOURCE",
    "PROP_LEDGER_JOINED_SOURCE",
    "PROP_LEDGER_SOURCE",
    "ReceiptReadbackPolicy",
    "RuntimeTrustPolicy",
    "TERMINAL_AUTHORITY",
    "TrackedEntry",
    "compute_git_runtime_code_digest",
    "compute_runtime_code_digest",
    "prediction_receipt_ref",
    "ncaab_forward_persisted_fields",
    "ncaab_forward_receipt_record",
    "prop_ledger_persisted_fields",
    "prop_ledger_receipt_record",
    "read_git_commit_snapshot",
    "receipt_readback_snapshot_hash",
    "verify_receipt_provenance",
    "verify_receipt_provenance_from_reader",
    "verify_runtime_provenance",
]
