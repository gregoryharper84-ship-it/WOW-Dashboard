"""Phase C of #1550: deterministic Independent QA and Release Authority decisions.

The QA and Release workflows run from protected ``main`` only, never execute PR
code, gather exact-head evidence with a read-only token, decide here, and publish
one check run each with their *own* GitHub App's checks-only token. The ruleset
pins ``WOW Independent QA exact-head`` to the QA App and ``WOW Release Authority
exact-head`` to the Release App, so neither principal can satisfy the other's check.

A passing check is evidence for the ruleset, never merge, deployment or probability
authority. Every non-pass is a typed finding. ``can_execute`` is always false.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[3]   # protected main checkout in the workflows
sys.path.insert(0, str(Path(__file__).resolve().parent))
from engineering_incident_identity import exact_incident_id  # noqa: E402
from agent_identity_policy import (  # noqa: E402
    QA_CHECK, RELEASE_CHECK, REQUIRED_REGRESSION_CHECKS, gh_fetch, governance_trust_roots, is_trust_root,
)

GOVERNANCE_CLASS_A_SCRIPT = REPO_ROOT / ".github/scripts/verify_existing_pr_governance_receipt.py"
_class_a_spec = importlib.util.spec_from_file_location("_existing_pr_class_a_policy", GOVERNANCE_CLASS_A_SCRIPT)
assert _class_a_spec and _class_a_spec.loader
_class_a_policy = importlib.util.module_from_spec(_class_a_spec)
_class_a_spec.loader.exec_module(_class_a_policy)
# One canonical exact allowlist; QA never invents a broader R-class classifier.
CLASS_A_EXACT_PATHS = _class_a_policy.CLASS_A_EXACT_PATHS

SOURCE_REVIEW_SCRIPT = REPO_ROOT / ".github/scripts/independent_source_review_receipt.py"
_source_review_spec = importlib.util.spec_from_file_location(
    "_independent_source_review_receipt", SOURCE_REVIEW_SCRIPT
)
_source_review_module = importlib.util.module_from_spec(_source_review_spec)
assert _source_review_spec and _source_review_spec.loader
_source_review_spec.loader.exec_module(_source_review_module)

GITHUB_ACTIONS_APP_ID = 15368  # only source trusted for workflow evidence checks
CHANGE_IMPACT_CHECK = "WOW V17 change impact gate"
TRUSTED_GOVERNANCE_CHECK = "Trusted exact-head engineering governance"
QA_EVIDENCE_CHECKS = (*REQUIRED_REGRESSION_CHECKS, CHANGE_IMPACT_CHECK)
QA_CHECK_POLICY_VERSION = "wow-v17-qa-policy-v2"
# Permanent provider-advisory path: external Gemini/inference is optional evidence.
# Deterministic exact-head verification may PASS without a review artifact; a
# genuine semantic REJECT still HOLDs. Do not collapse this into zero_credit.
QA_REVIEW_POLICY_MODES = frozenset({
    "legacy", "independent", "canary", "zero_credit", "provider_advisory",
})
MANDATORY_SOURCE_REVIEW_MODES = frozenset({"independent", "canary"})
# provider_advisory may omit inference entirely. Only verified zero-result
# inventory (or authenticated transport/token unavailability before a review
# exists) may collapse to advisory absence. Duplicate inventory, download
# failures against a known receipt, inventory-cap errors, provenance/digest
# failures, and any other SourceReviewError remain blocking evidence errors.
ADVISORY_ABSENT_SOURCE_REVIEW_REASONS = frozenset({
    "SOURCE_REVIEW_ARTIFACT_MISSING",
    "SOURCE_REVIEW_GITHUB_API_UNAVAILABLE",
    "SOURCE_REVIEW_GITHUB_TOKEN_MISSING",
})
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_PAGES = 10
PER_PAGE = 100
NATIVE_REGRESSION_WORKFLOW_ID = 338954264
NATIVE_REGRESSION_WORKFLOW_PATH = ".github/workflows/wow-verify.yml"
# The governed-backend aggregate check is published by a needs-gated job in a
# *different* workflow. GitHub creates that job (and its check run) only after all
# five dependencies finish, so for the first minutes of a fresh head there is no
# check run to observe. An authentic active run of this workflow at the exact head
# is then the only evidence that the required context is still coming.
NATIVE_ENGINE_VERIFY_WORKFLOW_ID = 343452862
NATIVE_ENGINE_VERIFY_WORKFLOW_PATH = ".github/workflows/wow-engine-verify.yml"
GOVERNED_PROBABILITY_CHECK = "WOW governed probability backend"
assert GOVERNED_PROBABILITY_CHECK in REQUIRED_REGRESSION_CHECKS
NATIVE_WORKFLOW_IDENTITIES = (
    (NATIVE_REGRESSION_WORKFLOW_ID, NATIVE_REGRESSION_WORKFLOW_PATH),
    (NATIVE_ENGINE_VERIFY_WORKFLOW_ID, NATIVE_ENGINE_VERIFY_WORKFLOW_PATH),
)
MAX_NATIVE_RUN_AGE = timedelta(hours=2)
ACTIVE_WORK_STATUSES = frozenset({"queued", "in_progress", "pending", "waiting"})

Fetch = Callable[[str], tuple[int, Any]]
QA_WORKFLOW_NAME = "wow-v17-independent-qa-check"
QA_WORKFLOW_PATH = ".github/workflows/wow-v17-independent-qa-check.yml"
# Stable id of that workflow in this repository. GitHub's run `name` is the
# workflow run-name. Today that is the dynamic shape below. A later change
# may set it to exactly QA_WORKFLOW_NAME. Neither string is principal evidence.
QA_WORKFLOW_ID = 380562324
QA_RUN_NAME_RE = re.compile(
    r"^wow-v17-independent-qa-check event=(workflow_run|workflow_dispatch) "
    r"pr=(?:[1-9][0-9]*|AUTO) head=(?:[0-9a-f]{40}|AUTO)$"
)


class UpstreamQaError(Exception):
    """Typed refusal while classifying the upstream QA run. No check is published."""


# ----------------------------------------------------------------------- evidence

def _paged(fetch: Fetch, path: str, key: str | None, errors: list[str], label: str) -> list[dict]:
    items: list[dict] = []
    sep = "&" if "?" in path else "?"
    for page in range(1, MAX_PAGES + 1):
        status, body = fetch(f"{path}{sep}per_page={PER_PAGE}&page={page}")
        rows = body.get(key) if key and isinstance(body, dict) else body
        if status != 200 or not isinstance(rows, list):
            errors.append(f"{label}_UNREADABLE:{status}")
            return items
        items.extend(rows)
        if len(rows) < PER_PAGE:
            if key and isinstance(body, dict) and int(body.get("total_count") or 0) > len(items):
                errors.append(f"{label}_TRUNCATED")
            return items
    errors.append(f"{label}_TRUNCATED")
    return items


def _paged_exact(
    fetch: Fetch, path: str, key: str, errors: list[str], label: str,
) -> list[dict]:
    """Read a bounded GitHub inventory and require its declared total to match."""
    items: list[dict] = []
    sep = "&" if "?" in path else "?"
    for page in range(1, MAX_PAGES + 1):
        status, body = fetch(f"{path}{sep}per_page={PER_PAGE}&page={page}")
        rows = body.get(key) if isinstance(body, dict) else None
        total = body.get("total_count") if isinstance(body, dict) else None
        if (
            status != 200
            or not isinstance(rows, list)
            or not isinstance(total, int)
            or isinstance(total, bool)
            or total < 0
        ):
            errors.append(f"{label}_UNREADABLE:{status}")
            return []
        items.extend(rows)
        if len(items) > total:
            errors.append(f"{label}_COUNT_INVALID")
            return []
        if len(rows) < PER_PAGE:
            if len(items) != total:
                errors.append(f"{label}_TRUNCATED")
                return []
            return items
    errors.append(f"{label}_TRUNCATED")
    return []


def _native_workflow_run_matches(
    run: dict, *, repo: str, pr_number: int, head: str, head_ref: str,
    workflow_id: int = NATIVE_REGRESSION_WORKFLOW_ID,
    workflow_path: str = NATIVE_REGRESSION_WORKFLOW_PATH,
) -> bool:
    repository = run.get("repository")
    head_repository = run.get("head_repository")
    prs = run.get("pull_requests")
    if not isinstance(repository, dict) or not isinstance(head_repository, dict) or not isinstance(prs, list):
        return False
    return (
        isinstance(run.get("id"), int)
        and not isinstance(run.get("id"), bool)
        and run["id"] > 0
        and isinstance(run.get("run_attempt"), int)
        and not isinstance(run.get("run_attempt"), bool)
        and run["run_attempt"] > 0
        and run.get("workflow_id") == workflow_id
        and run.get("path") == workflow_path
        and run.get("event") == "pull_request"
        and run.get("head_sha") == head
        and run.get("head_branch") == head_ref
        and repository.get("full_name") == repo
        and head_repository.get("full_name") == repo
        and any(
            isinstance(item, dict)
            and item.get("number") == pr_number
            and isinstance(item.get("head"), dict)
            and item["head"].get("sha") == head
            and item["head"].get("ref") == head_ref
            for item in prs
        )
    )


def _native_workflow_evidence(
    repo: str, pr: dict, head: str, *, fetch: Fetch, errors: list[str],
) -> list[dict]:
    if not SHA_RE.fullmatch(head):
        return []
    runs = _paged_exact(
        fetch,
        f"repos/{repo}/actions/runs?head_sha={head}&event=pull_request",
        "workflow_runs",
        errors,
        "NATIVE_WORKFLOW_RUNS",
    )
    evidence: list[dict] = []
    for workflow_id, workflow_path in NATIVE_WORKFLOW_IDENTITIES:
        matching = [
            run for run in runs
            if isinstance(run, dict)
            and _native_workflow_run_matches(
                run,
                repo=repo,
                pr_number=int(pr.get("number") or 0),
                head=head,
                head_ref=str(pr.get("head_ref") or ""),
                workflow_id=workflow_id,
                workflow_path=workflow_path,
            )
        ]
        latest = max(matching, key=lambda run: run["id"], default=None)
        if latest is None or latest.get("status") not in ACTIVE_WORK_STATUSES:
            continue

        jobs = _paged_exact(
            fetch,
            f"repos/{repo}/actions/runs/{latest['id']}/attempts/{latest['run_attempt']}/jobs",
            "jobs",
            errors,
            "NATIVE_WORKFLOW_JOBS",
        )
        evidence.append({
            key: latest.get(key)
            for key in (
                "id", "run_attempt", "workflow_id", "path", "event", "head_sha",
                "head_branch", "created_at", "status", "repository",
                "head_repository", "pull_requests",
            )
        } | {
            "jobs": [
                {"name": job.get("name"), "status": job.get("status")}
                for job in jobs if isinstance(job, dict)
            ],
        })
    return evidence


def _recent_active_timestamp(value: Any, *, now: datetime | None = None) -> bool:
    if not isinstance(value, str):
        return False
    try:
        created = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    if created.tzinfo is None:
        return False
    age = (now or datetime.now(timezone.utc)) - created
    return timedelta(0) <= age < MAX_NATIVE_RUN_AGE


def gather(
    repo: str,
    pr_number: int,
    expected_head: str,
    *,
    fetch: Fetch = gh_fetch,
    source_review_resolver: Callable[..., dict[str, Any]] | None = None,
    source_review_data: dict[str, Any] | None = None,
    qa_review_policy: dict[str, Any] | None = None,
    current_review_active: bool = False,
    independent_review_active: bool = True,
    zero_credit_enabled: bool = False,
    source_review_producer_context: bool = False,
    source_review_run_id: int | None = None,
    source_review_run_attempt: int | None = None,
) -> dict[str, Any]:
    """Read-only exact-head evidence. Unreadable or truncated inputs are typed."""
    errors: list[str] = []
    ev: dict[str, Any] = {"repository": repo, "pr_number": pr_number,
                          "expected_head_sha": expected_head, "evidence_errors": errors}
    status, meta = fetch(f"repos/{repo}")
    ev["owner_login"] = (meta or {}).get("owner", {}).get("login") if status == 200 and isinstance(meta, dict) else None
    if not ev["owner_login"]:
        errors.append(f"REPOSITORY_UNREADABLE:{status}")
    status, pr = fetch(f"repos/{repo}/pulls/{pr_number}")
    if status != 200 or not isinstance(pr, dict) or not (pr.get("head") or {}).get("sha"):
        errors.append(f"PULL_REQUEST_UNREADABLE:{status}")
        pr = {}
    base = pr.get("base") if isinstance(pr.get("base"), dict) else {}
    ev["pr"] = {
        "number": pr.get("number"),
        "body": pr.get("body"),
        "state": pr.get("state"), "draft": pr.get("draft"), "merged": pr.get("merged"),
        "head_sha": (pr.get("head") or {}).get("sha"),
        "head_ref": (pr.get("head") or {}).get("ref"),
        "head_repo": ((pr.get("head") or {}).get("repo") or {}).get("full_name"),
        "base_ref": base.get("ref"),
        "base_sha": base.get("sha"),
        "author": (pr.get("user") or {}).get("login"),
        "author_id": (pr.get("user") or {}).get("id"),
        "changed_files": pr.get("changed_files"),
    }
    files = _paged(fetch, f"repos/{repo}/pulls/{pr_number}/files", None, errors, "FILES")
    # Both ends of a rename are security-relevant. A protected source path
    # renamed outside its protected prefix must still require owner approval.
    # Track the number of PR file records separately: including rename origins
    # must not disguise an incomplete paginated file inventory.
    ev["files"] = []
    ev["source_review_paths"] = []
    ev["zero_credit_disallowed_file_operations"] = []
    diff_rows: list[dict[str, Any]] = []
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("filename"), str) or not entry["filename"]:
            errors.append("FILES_PATH_INVALID")
            continue
        ev["files"].append(entry["filename"])
        ev["source_review_paths"].append(entry["filename"])
        if entry.get("status") not in {"added", "modified", "changed"} or entry.get("previous_filename") is not None:
            ev["zero_credit_disallowed_file_operations"].append(entry["filename"])
        if entry.get("status") == "renamed" or "previous_filename" in entry:
            origin = entry.get("previous_filename")
            if isinstance(origin, str) and origin:
                ev["files"].append(origin)
            else:
                errors.append("FILES_RENAME_ORIGIN_MISSING")
        if isinstance(entry.get("patch"), str):
            diff_rows.append({
                "filename": entry["filename"],
                "previous_filename": entry.get("previous_filename"),
                "status": entry.get("status"),
                "patch": entry.get("patch"),
                "additions": entry.get("additions"),
                "deletions": entry.get("deletions"),
            })
    if isinstance(ev["pr"]["changed_files"], int) and len(files) < ev["pr"]["changed_files"]:
        errors.append("FILES_TRUNCATED")
    head = ev["pr"]["head_sha"] or expected_head
    runs = _paged(fetch, f"repos/{repo}/commits/{head}/check-runs", "check_runs", errors, "CHECK_RUNS")
    ev["check_runs"] = [{"id": r.get("id"), "name": r.get("name"), "head_sha": r.get("head_sha"),
                         "status": r.get("status"), "conclusion": r.get("conclusion"),
                         "app_id": (r.get("app") or {}).get("id"),
                         "completed_at": r.get("completed_at"),
                         "created_at": r.get("created_at"), "started_at": r.get("started_at")}
                        for r in runs]
    ev["native_workflow_runs"] = _native_workflow_evidence(
        repo, ev["pr"], head, fetch=fetch, errors=errors,
    )
    reviews = _paged(fetch, f"repos/{repo}/pulls/{pr_number}/reviews", None, errors, "REVIEWS")
    ev["reviews"] = [{"user": (r.get("user") or {}).get("login"), "state": r.get("state"),
                      "commit_id": r.get("commit_id"), "submitted_at": r.get("submitted_at")} for r in reviews]

    # #2136: staged risk-tier evidence uses the existing protected-main reader,
    # not a new controller or a PR-supplied policy. Only the narrow allowlist
    # incurs object-type reads; unknown paths escalate. Existing QA behavior is
    # unchanged until the independently reviewed policy is activated.
    ev["risk_policy_files"] = files
    ev["risk_policy_content_types"] = {}
    ev["risk_policy_inventory_complete"] = False
    try:
        import hashlib
        from risk_tier_release_policy import TIER1_EXACT_PATHS, ordinary_scope
        allowed = CLASS_A_EXACT_PATHS | TIER1_EXACT_PATHS
        if (not errors and type(ev["pr"]["changed_files"]) is int and
                0 < len(files) == ev["pr"]["changed_files"] <= 100):
            _, ev["risk_policy_source_diff_sha256"] = _source_review_module.canonical_diff(
                diff_rows, expected_count=ev["pr"]["changed_files"])
            ev["risk_policy_diff_verified"] = True
            manifest = REPO_ROOT / ".github/morning-green-protected-paths.txt"
            guard = REPO_ROOT / "artifacts/wow-engine/v17/ordinary_merge_guard.py"
            ev["risk_policy_ordinary_guard_sha256"] = hashlib.sha256(
                manifest.read_bytes() + b"\x00" + guard.read_bytes()).hexdigest()
            ev["risk_policy_ordinary_scope"] = ordinary_scope(files, repo_root=REPO_ROOT, head=head)
            if (ev["risk_policy_ordinary_scope"] or
                    all(isinstance(row, dict) and row.get("filename") in allowed for row in files)):
                # Contents API may dereference a symlink: verify exact Git tree
                # object mode and blob identity with a bounded shared traversal.
                cache = {}
                st, commit = fetch(f"repos/{repo}/git/commits/{head}")
                root = (commit.get("tree") or {}).get("sha") if st == 200 and isinstance(commit,dict) else None
                for row in files:
                    tree = root
                    parts = row["filename"].split("/")
                    for idx, part in enumerate(parts):
                        if not isinstance(tree,str) or not SHA_RE.fullmatch(tree):
                            raise ValueError("RISK_POLICY_TREE_UNREADABLE")
                        if tree not in cache:
                            st, obj = fetch(f"repos/{repo}/git/trees/{tree}")
                            if st != 200 or not isinstance(obj,dict) or obj.get("truncated") is not False or not isinstance(obj.get("tree"),list):
                                raise ValueError("RISK_POLICY_TREE_UNREADABLE")
                            cache[tree] = obj["tree"]
                        matches = [x for x in cache[tree] if isinstance(x,dict) and x.get("path")==part]
                        if len(matches)!=1:
                            raise ValueError("RISK_POLICY_TREE_PATH_INVALID")
                        entry=matches[0]
                        if idx==len(parts)-1:
                            if entry.get("sha") != row.get("sha"):
                                raise ValueError("RISK_POLICY_BLOB_MISMATCH")
                            ev["risk_policy_content_types"][row["filename"]] = (
                                "file" if entry.get("type")=="blob" and entry.get("mode")=="100644" else "nonregular")
                        else:
                            if entry.get("type")!="tree" or entry.get("mode")!="040000":
                                raise ValueError("RISK_POLICY_TREE_PATH_INVALID")
                            tree=entry.get("sha")
            st, live = fetch(f"repos/{repo}/pulls/{pr_number}")
            if st == 200 and isinstance(live,dict):
                ev["risk_policy_final_head"]=(live.get("head") or {}).get("sha")
                ev["risk_policy_final_base"]=(live.get("base") or {}).get("sha")
                ev["risk_policy_inventory_complete"] = (
                    live.get("number")==pr_number and live.get("state")=="open" and
                    live.get("draft") is False and live.get("changed_files")==len(files))
    except Exception:
        # Staged observer cannot break existing QA. Active mode separately
        # fails closed on the typed incomplete inventory.
        ev["risk_policy_inventory_complete"] = False
    try:
        import hashlib
        raw = os.environ.get("TRUSTED_REVIEWERS_JSON", "")
        if raw and raw != "null":
            allowed_humans = _class_a_policy._reviewer_allowlist(json.loads(raw))
            ev["risk_policy_reviewer_allowlist_sha256"] = hashlib.sha256(
                json.dumps(allowed_humans,sort_keys=True,separators=(",",":")).encode()).hexdigest()
            ev["risk_policy_independent_human_approval"] = _class_a_policy._independent_approval(
                reviews, author_login=str(ev["pr"].get("author") or ""),
                author_id=ev["pr"].get("author_id"), head_sha=head, allowlist=allowed_humans)
    except Exception:
        # No reviewer may be inferred from an unreadable/invalid registry.
        ev["risk_policy_independent_human_approval"] = None
    try:
        owner_approval = _class_a_policy._owner_approval(reviews, head_sha=head)
        ev["risk_policy_owner_approval_exact_head"] = (
            owner_approval["reviewer"]["id"] != ev["pr"].get("author_id"))
    except Exception:
        ev["risk_policy_owner_approval_exact_head"] = False

    ev["qa_review_policy"] = qa_review_policy
    ev["current_review_active"] = current_review_active
    ev["zero_credit_enabled"] = zero_credit_enabled
    mode = None
    decision_producer_run_id: int | None = None
    decision_producer_run_attempt: int | None = None
    if qa_review_policy is not None:
        mode = qa_review_policy.get("mode") if isinstance(qa_review_policy, dict) else None
        if mode not in QA_REVIEW_POLICY_MODES:
            errors.append("QA_REVIEW_POLICY_MODE_INVALID")
        else:
            # Mandatory semantic review only for independent/canary. provider_advisory
            # keeps independent_review_active=False so missing inference is not a HOLD.
            independent_review_active = mode in MANDATORY_SOURCE_REVIEW_MODES
            # Current QA policy authenticates the *decision* producer only.
            # Do not substitute that run/attempt for the semantic source-review
            # producer; same-evidence discovery binds those separately.
            source = qa_review_policy.get("source") or {}
            try:
                decision_producer_run_id = int(source.get("run_id"))
                decision_producer_run_attempt = int(source.get("run_attempt"))
            except (TypeError, ValueError):
                errors.append("QA_REVIEW_POLICY_RUN_ID_INVALID")
    ev["qa_decision_producer"] = {
        "run_id": decision_producer_run_id,
        "run_attempt": decision_producer_run_attempt,
    }
    ev["independent_review_active"] = independent_review_active
    # Attach source-review evidence for mandatory modes and for provider_advisory.
    # provider_advisory is selected from qa_review_policy.mode above; it is not an
    # elif of `qa_review_policy is not None` and remains reachable whenever that
    # policy mode is present. Absence is tolerated only in advisory mode.
    attach_source_review = independent_review_active or mode == "provider_advisory"
    if not attach_source_review:
        ev["source_review"] = None
        return ev
    if source_review_data is not None:
        ev["source_review"] = {
            **source_review_data,
            "producer_context": source_review_producer_context,
        }
        return ev
    try:
        if source_review_resolver is not None:
            ev["source_review"] = source_review_resolver(
                repository=repo,
                pr_number=pr_number,
                head_sha=str(ev["pr"]["head_sha"] or ""),
                head_ref=str(ev["pr"]["head_ref"] or ""),
                token=os.environ.get("GH_TOKEN", ""),
                expected_file_paths=ev["source_review_paths"],
                expected_workflow_run_id=source_review_run_id,
                expected_workflow_run_attempt=source_review_run_attempt,
            )
        elif source_review_run_id is not None:
            # Explicit semantic-producer pin (tests / recovery). Never forged
            # from the current decision-policy run id alone.
            ev["source_review"] = _source_review_module.resolve_current_source_review(
                repository=repo,
                pr_number=pr_number,
                head_sha=str(ev["pr"]["head_sha"] or ""),
                head_ref=str(ev["pr"]["head_ref"] or ""),
                token=os.environ.get("GH_TOKEN", ""),
                expected_file_paths=ev["source_review_paths"],
                expected_workflow_run_id=source_review_run_id,
                expected_workflow_run_attempt=source_review_run_attempt,
            )
        else:
            # Release/remote path: discover authenticated same-evidence prior
            # semantic producers via QA runs + policy receipts + exact-name
            # artifact verification. Current decision producer stays separate.
            base_sha = str(ev["pr"].get("base_sha") or "")
            head_ref = str(ev["pr"].get("head_ref") or "")
            if not SHA_RE.match(base_sha):
                raise _source_review_module.SourceReviewError("SOURCE_REVIEW_BASE_SHA_INVALID")
            if mode is None:
                raise _source_review_module.SourceReviewError(
                    "SOURCE_REVIEW_POLICY_MODE_REQUIRED"
                )
            try:
                _, diff_sha256 = _source_review_module.canonical_diff(
                    diff_rows, expected_count=ev["pr"].get("changed_files"),
                )
            except _source_review_module.SourceReviewError as diff_exc:
                raise _source_review_module.SourceReviewError(
                    f"SOURCE_REVIEW_DIFF_UNAVAILABLE:{diff_exc}"
                ) from diff_exc
            discovered = _source_review_module.discover_same_evidence_source_review(
                repository=repo,
                pr_number=pr_number,
                head_sha=str(ev["pr"]["head_sha"] or ""),
                head_ref=head_ref,
                base_sha=base_sha,
                diff_sha256=diff_sha256,
                policy_mode=str(mode),
                token=os.environ.get("GH_TOKEN", ""),
                current_run_id=decision_producer_run_id,
                expected_file_paths=ev["source_review_paths"],
            )
            disposition = discovered.get("disposition")
            if disposition == "reuse":
                ev["source_review"] = {
                    "artifact_id": discovered["artifact_id"],
                    "artifact": discovered["artifact"],
                    "run": discovered["run"],
                    "producer_context": False,
                    "semantic_producer": discovered.get("semantic_producer"),
                    "evidence_identity": discovered.get("evidence_identity"),
                    "reused": True,
                }
            elif disposition == "absent":
                raise _source_review_module.SourceReviewError(
                    str(discovered.get("reason") or "SOURCE_REVIEW_ARTIFACT_MISSING")
                )
            else:
                raise _source_review_module.SourceReviewError(
                    str(discovered.get("reason") or "SOURCE_REVIEW_ARTIFACT_CONFLICT")
                )
    except _source_review_module.SourceReviewError as exc:
        ev["source_review"] = None
        reason = str(exc)
        if independent_review_active or reason not in ADVISORY_ABSENT_SOURCE_REVIEW_REASONS:
            # Mandatory modes always record unavailability. Advisory mode also
            # records invalid checksum/provenance/diff inventory — only true
            # absence collapses to a silent omit.
            errors.append(f"SOURCE_REVIEW_UNAVAILABLE:{exc}")
    return ev


MAX_TARGETS = 20


def _pr_read_failure_detail(status: int, payload: object) -> str:
    """Only classify a verified HTTP response; never log untrusted API text.

    A workflow_run can have exact PR metadata but must not bypass the live
    GitHub read. This diagnostic distinguishes rate-pressure from missing
    permissions while preserving TARGET_PR_UNREADABLE fail-closed behavior.
    """
    if status not in (403, 429) or not isinstance(payload, dict):
        return str(status)
    raw = payload.get("message")
    if not isinstance(raw, str):
        return str(status)
    message = raw.lower()
    if "secondary rate limit" in message or "abuse detection" in message:
        return f"{status}:SECONDARY_RATE_LIMIT"
    if "rate limit" in message:
        return f"{status}:RATE_LIMIT"
    if "resource not accessible by integration" in message:
        return f"{status}:APP_PERMISSION_DENIED"
    if "bad credentials" in message:
        return f"{status}:CREDENTIAL_REJECTED"
    return str(status)


def _neutral(reason: str) -> dict[str, Any]:
    """Resolution-time neutral: no target, no check, and no failed main commit."""
    return {"targets": [], "errors": [], "disposition": "neutral", "reason": reason}


def _has_exact_qa_pass(
    repo: str, head: str, app_id: int | str, *, fetch: Fetch,
) -> bool:
    """Return true only for this QA App's completed PASS on the exact event head."""
    app_id_text = str(app_id or "")
    if not SHA_RE.fullmatch(str(head or "")) or not app_id_text.isdigit() or int(app_id_text) <= 0:
        return False
    errors: list[str] = []
    checks = _paged_exact(
        fetch,
        f"repos/{repo}/commits/{head}/check-runs",
        "check_runs",
        errors,
        "EXISTING_QA_CHECKS",
    )
    if errors:
        return False
    return any(
        isinstance(check, dict)
        and check.get("name") == QA_CHECK
        and check.get("head_sha") == head
        and check.get("status") == "completed"
        and check.get("conclusion") == "success"
        and check.get("external_id") == QA_CHECK_POLICY_VERSION
        and isinstance(check.get("app"), dict)
        and str(check["app"].get("id")) == app_id_text
        for check in checks
    )


def _same_origin_pr(repo: str, number: int, live: object) -> bool:
    """Prove a fresh PR read is the canonical same-repository PR on a main base."""
    if not isinstance(live, dict) or live.get("number") != number:
        return False
    head = live.get("head") if isinstance(live.get("head"), dict) else {}
    base = live.get("base") if isinstance(live.get("base"), dict) else {}
    head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
    base_repo = base.get("repo") if isinstance(base.get("repo"), dict) else {}
    return (
        head_repo.get("full_name") == repo
        and base.get("ref") == "main"
        and base_repo.get("full_name") == repo
        and SHA_RE.match(str(head.get("sha") or "")) is not None
    )


def publish_gate(repo: str, *, pr: int, head: str, live: object) -> dict[str, Any]:
    """Re-check live PR state immediately before the QA check POST.

    Resolution runs before a multi-minute semantic review, so a target that was
    an open exact head when it was resolved can merge, close, become a draft or
    move while inference runs. A verdict posted on that dead head is not
    evidence -- absence already blocks every live head -- so the caller resolves
    neutral (no check published) instead of stamping a HOLD (observed
    2026-12-04: ``QA_REVIEW_EXECUTION_FAILED:recheck`` on merged #2837 at
    a8ebd771).

    Only a proved same-origin, main-based PR whose reviewed head is no longer a
    live open head is neutralized. Foreign, off-base, malformed or unreadable
    identity stays strict so the caller still publishes its fail-closed
    decision. This gate can only withhold a dead-head check; it can never turn
    anything into a PASS.
    """
    if not _positive_int(pr) or SHA_RE.fullmatch(str(head or "")) is None:
        return {"disposition": "publish"}
    if not isinstance(live, dict) or not _same_origin_pr(repo, int(pr), live):
        return {"disposition": "publish"}
    if live.get("state") == "closed":
        return {"disposition": "neutral", "reason": "QA_SOURCE_PR_CLOSED"}
    if live.get("draft") is True and not live.get("merged_at"):
        return {"disposition": "neutral", "reason": "QA_SOURCE_PR_DRAFT"}
    if (live.get("head") or {}).get("sha") != head:
        return {"disposition": "neutral", "reason": "QA_SOURCE_PR_HEAD_SUPERSEDED"}
    return {"disposition": "publish"}


def targets(repo: str, *, pr: str | None = None,
            workflow_run_prs: list[dict] | None = None,
            neutral_superseded: bool = False, qa_app_id: int | str | None = None,
            fetch: Fetch = gh_fetch) -> dict[str, Any]:
    """Resolve (PR, exact head) pairs to evaluate. Bounded; never trusts untyped input.

    ``neutral_superseded`` state-gates every entry point: a proved same-origin PR
    that is closed, or an open draft at the exact head, is a neutral non-target, so
    no dead-head check is created. State read *after* resolution stays a
    decision-time finding (``QA_PR_NOT_OPEN`` / ``QA_PR_DRAFT``), so a PR closing
    during evaluation still fails closed.
    """
    errors: list[str] = []
    out: list[dict] = []
    if workflow_run_prs is not None:
        # Each PR's own head SHA: for pull_request_target-triggered upstream runs,
        # workflow_run.head_sha is the BASE branch SHA, never the PR head.
        for item in workflow_run_prs[:MAX_TARGETS]:
            number, sha = item.get("number"), (item.get("head") or {}).get("sha")
            if not isinstance(number, int) or (item.get("base") or {}).get("ref") != "main":
                continue
            if not SHA_RE.match(str(sha or "")):
                errors.append(f"TARGET_HEAD_INVALID:{number}")
                continue
            event_head = item.get("head") if isinstance(item.get("head"), dict) else {}
            event_base = item.get("base") if isinstance(item.get("base"), dict) else {}
            event_head_repo = event_head.get("repo") if isinstance(event_head.get("repo"), dict) else {}
            event_base_repo = event_base.get("repo") if isinstance(event_base.get("repo"), dict) else {}
            if (
                neutral_superseded
                and len(workflow_run_prs) == 1
                and event_head_repo.get("full_name") == repo
                and event_base_repo.get("full_name") == repo
                and _has_exact_qa_pass(repo, str(sha), qa_app_id or "", fetch=fetch)
            ):
                # The exact immutable SHA already has its own QA App PASS.
                # A duplicate workflow_run callback needs no fresh PR/source reads.
                return _neutral("QA_SOURCE_EXACT_HEAD_ALREADY_PASSED")
            status, live = fetch(f"repos/{repo}/pulls/{number}")
            if status != 200 or not isinstance(live, dict):
                errors.append(f"TARGET_PR_UNREADABLE:{number}:{_pr_read_failure_detail(status, live)}")
                continue
            head = live.get("head") or {}
            # A single proved same-origin source that moved or closed since the
            # event is no longer a target; ambiguous/foreign/malformed stays strict.
            same_origin = _same_origin_pr(repo, number, live)
            gated = neutral_superseded and len(workflow_run_prs) == 1 and same_origin
            current_sha = head.get("sha")
            if gated and live.get("state") == "closed":
                return _neutral("QA_SOURCE_PR_HEAD_SUPERSEDED")
            # A draft cannot merge, so only a draft still at the exact event head
            # qualifies; a moved draft keeps the strict identity mismatch below.
            if (gated and live.get("state") == "open" and live.get("draft") is True
                    and not live.get("merged_at") and current_sha == sha):
                return _neutral("QA_SOURCE_PR_DRAFT")
            if (gated and live.get("state") == "open" and live.get("draft") is False
                    and not live.get("merged_at") and current_sha != sha):
                return _neutral("QA_SOURCE_PR_HEAD_SUPERSEDED")
            if same_origin and current_sha == sha:
                out.append({"pr": number, "head": sha, "head_ref": head.get("ref")})
            else:
                errors.append(f"TARGET_PR_IDENTITY_MISMATCH:{number}")
    elif pr is not None:
        if not str(pr).isdigit():
            errors.append("TARGET_PR_INVALID")
        else:
            status, body = fetch(f"repos/{repo}/pulls/{int(pr)}")
            live = body if isinstance(body, dict) else {}
            sha = (live.get("head") or {}).get("sha")
            if status != 200 or not SHA_RE.match(str(sha or "")):
                errors.append(f"TARGET_PR_UNREADABLE:{_pr_read_failure_detail(status, body)}")
            elif not _same_origin_pr(repo, int(pr), live):
                # Foreign, off-base, renamed or malformed identity is never gated.
                errors.append("TARGET_PR_IDENTITY_MISMATCH")
            elif neutral_superseded and live.get("state") == "closed":
                # A closed (merged or not) head can never pass: a check there is a
                # dead-head verdict, not evidence, and absence already blocks.
                return _neutral("QA_SOURCE_PR_CLOSED")
            elif neutral_superseded and live.get("draft") is True and not live.get("merged_at"):
                return _neutral("QA_SOURCE_PR_DRAFT")
            else:
                out.append({"pr": int(pr), "head": sha, "head_ref": (live.get("head") or {}).get("ref")})
    else:
        status, body = fetch(f"repos/{repo}/pulls?state=open&base=main&per_page={PER_PAGE}")
        if status != 200 or not isinstance(body, list):
            errors.append(f"TARGET_SWEEP_UNREADABLE:{status}")
        else:
            for item in body:
                if item.get("draft") or ((item.get("head") or {}).get("repo") or {}).get("full_name") != repo:
                    continue
                sha = (item.get("head") or {}).get("sha")
                if SHA_RE.match(str(sha or "")):
                    out.append({"pr": item.get("number"), "head": sha,
                                "head_ref": ((item.get("head") or {}).get("ref"))})
            out = out[:MAX_TARGETS]
    return {"targets": out, "errors": errors}


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _qa_run_name_matches(name: Any, event: Any) -> bool:
    """True for the current dynamic run-name or the exact static workflow name.

    A matching name does not authenticate the run. Callers still require
    workflow id 380562324, the workflow path, repository, head, attempt, and
    the single completed ``qa`` job. Any other name is rejected.
    """
    if not isinstance(name, str) or not isinstance(event, str):
        return False
    if name == QA_WORKFLOW_NAME:
        return True
    return (
        QA_RUN_NAME_RE.fullmatch(name) is not None
        and name.startswith(f"{QA_WORKFLOW_NAME} event={event} ")
    )


def classify_upstream_qa(
    repo: str, *, run_id: int, run_attempt: int, fetch: Fetch = gh_fetch,
) -> dict[str, str]:
    """Classify a completed QA workflow before Release reads its policy.

    A skipped run, or a completed run whose ``qa`` job was skipped, is neutral:
    no policy lookup and no Release check. A success or failure job is applicable,
    and a missing or forged policy on that run still fails closed downstream.
    Cancelled, foreign, truncated, or mismatched provenance is untrusted.
    """
    if not _positive_int(run_id) or not _positive_int(run_attempt):
        raise UpstreamQaError("RELEASE_UPSTREAM_QA_UNTRUSTED")
    status, run = fetch(f"repos/{repo}/actions/runs/{run_id}")
    if status != 200 or not isinstance(run, dict):
        raise UpstreamQaError("RELEASE_UPSTREAM_QA_UNREADABLE")
    repository = run.get("repository") if isinstance(run.get("repository"), dict) else {}
    head_repository = run.get("head_repository") if isinstance(run.get("head_repository"), dict) else {}
    event = run.get("event")
    name = run.get("name")
    # Workflow id and path authenticate the workflow. `name` may be the
    # current dynamic run-name or exactly "wow-v17-independent-qa-check".
    name_matches = _qa_run_name_matches(name, event)
    trusted = (
        run.get("id") == run_id
        and run.get("run_attempt") == run_attempt
        and run.get("workflow_id") == QA_WORKFLOW_ID
        and run.get("path") == QA_WORKFLOW_PATH
        and name_matches
        and run.get("head_branch") == "main"
        and SHA_RE.fullmatch(str(run.get("head_sha") or "")) is not None
        and event in {"workflow_run", "workflow_dispatch"}
        and repository.get("full_name") == repo
        and head_repository.get("full_name") == repo
        and run.get("status") == "completed"
    )
    if not trusted:
        raise UpstreamQaError("RELEASE_UPSTREAM_QA_UNTRUSTED")
    conclusion = run.get("conclusion")
    if conclusion == "skipped":
        return {"disposition": "neutral", "reason": "RELEASE_UPSTREAM_QA_SKIPPED"}
    if conclusion not in {"success", "failure"}:
        raise UpstreamQaError("RELEASE_UPSTREAM_QA_UNTRUSTED")
    job_status, jobs_body = fetch(
        f"repos/{repo}/actions/runs/{run_id}/attempts/{run_attempt}/jobs"
    )
    jobs = jobs_body.get("jobs") if isinstance(jobs_body, dict) else None
    total = jobs_body.get("total_count") if isinstance(jobs_body, dict) else None
    if (
        job_status != 200
        or not isinstance(jobs, list)
        or not isinstance(total, int)
        or isinstance(total, bool)
        or total != len(jobs)
    ):
        raise UpstreamQaError("RELEASE_UPSTREAM_QA_UNREADABLE")
    named = [job for job in jobs if isinstance(job, dict) and job.get("name") == "qa"]
    if len(named) != 1:
        raise UpstreamQaError("RELEASE_UPSTREAM_QA_UNTRUSTED")
    if named[0].get("status") != "completed":
        raise UpstreamQaError("RELEASE_UPSTREAM_QA_JOB_INCOMPLETE")
    job_conclusion = named[0].get("conclusion")
    if job_conclusion == "skipped":
        return {"disposition": "neutral", "reason": "RELEASE_UPSTREAM_QA_NO_TARGET"}
    if job_conclusion not in {"success", "failure"}:
        raise UpstreamQaError("RELEASE_UPSTREAM_QA_JOB_INCOMPLETE")
    steps = named[0].get("steps")
    # A failed run/job remains applicable even when its terminal artifact step
    # was skipped: it must never be mistaken for a deliberate QA deferral.
    if conclusion == "success" and job_conclusion == "success" and isinstance(steps, list) and any(
        isinstance(step, dict)
        and step.get("name") == "Upload terminal QA outcome"
        and step.get("conclusion") == "skipped"
        for step in steps
    ):
        return {"disposition": "neutral", "reason": "RELEASE_UPSTREAM_QA_NO_TARGET"}
    return {"disposition": "applicable", "reason": "RELEASE_UPSTREAM_QA_APPLICABLE"}


# ----------------------------------------------------------------------- decisions

def _latest(runs: list[dict], name: str, head: str, app_id: int | str) -> dict | None:
    """Latest completed run of ``name`` at ``head`` from exactly ``app_id``."""
    matches = [r for r in runs if r.get("name") == name and r.get("head_sha") == head
               and str(r.get("app_id")) == str(app_id) and r.get("status") == "completed"]
    return max(matches, key=lambda r: (str(r.get("completed_at") or ""), int(r.get("id") or 0)), default=None)


def pending_required_regressions(ev: dict) -> list[str]:
    """Return required checks proven active by official exact-head check or workflow evidence."""
    pr = ev.get("pr") or {}
    head = ev.get("expected_head_sha")
    if (
        ev.get("evidence_errors")
        or not isinstance(head, str)
        or not SHA_RE.fullmatch(head)
        or pr.get("head_sha") != head
        or pr.get("state") != "open"
        or pr.get("merged") is not False
        or pr.get("base_ref") != "main"
        or pr.get("head_repo") != ev.get("repository")
    ):
        return []

    runs = ev.get("check_runs")
    if not isinstance(runs, list):
        return []
    pending: list[str] = []
    for name in REQUIRED_REGRESSION_CHECKS:
        matches = [
            run for run in runs
            if isinstance(run, dict)
            and run.get("name") == name
            and run.get("head_sha") == head
            and str(run.get("app_id")) == str(GITHUB_ACTIONS_APP_ID)
            and isinstance(run.get("id"), int)
            and not isinstance(run.get("id"), bool)
        ]
        latest = max(matches, key=lambda run: run["id"], default=None)
        if (
            latest
            and latest.get("status") in {"queued", "in_progress"}
            and _recent_active_timestamp(
                latest.get("started_at") or latest.get("created_at")
            )
        ):
            pending.append(name)

    native_runs = ev.get("native_workflow_runs")
    if not isinstance(native_runs, list):
        return pending
    # Once the governed-backend aggregate has published a completed run, whatever
    # its conclusion, that run is the evidence: the surrounding workflow still
    # being active must not keep deferring a verdict that already exists.
    governed_published = any(
        run.get("name") == GOVERNED_PROBABILITY_CHECK
        and run.get("head_sha") == head
        and str(run.get("app_id")) == str(GITHUB_ACTIONS_APP_ID)
        and run.get("status") == "completed"
        for run in runs if isinstance(run, dict)
    )
    for run in native_runs:
        if not isinstance(run, dict) or run.get("status") not in ACTIVE_WORK_STATUSES:
            continue
        if not _recent_active_timestamp(run.get("created_at")):
            continue
        identity = next(
            (
                (workflow_id, workflow_path)
                for workflow_id, workflow_path in NATIVE_WORKFLOW_IDENTITIES
                if _native_workflow_run_matches(
                    run,
                    repo=str(ev.get("repository") or ""),
                    pr_number=int(pr.get("number") or 0),
                    head=head,
                    head_ref=str(pr.get("head_ref") or ""),
                    workflow_id=workflow_id,
                    workflow_path=workflow_path,
                )
            ),
            None,
        )
        if identity is None:
            continue
        jobs = run.get("jobs")
        if not isinstance(jobs, list):
            continue
        if identity[0] == NATIVE_ENGINE_VERIFY_WORKFLOW_ID:
            # The needs-gated aggregate has no job or check run yet; the active
            # authentic run at this exact head is the pending evidence.
            if not governed_published:
                pending.append(GOVERNED_PROBABILITY_CHECK)
            continue
        active_jobs = {
            str(job.get("name"))
            for job in jobs
            if isinstance(job, dict) and job.get("status") in ACTIVE_WORK_STATUSES
        }
        if (
            "WOW required-three regression" in active_jobs
            or "WOW required-three collection contract" in active_jobs
            or any(name.startswith("WOW required-three shard / ") for name in active_jobs)
        ):
            pending.append("WOW required-three regression")
        if (
            "WOW additional required regression" in active_jobs
            or any(name.startswith("WOW additional shard / ") for name in active_jobs)
        ):
            pending.append("WOW additional required regression")
    return list(dict.fromkeys(pending))


def _canonical_incident_present(body: object) -> bool:
    """Match the existing certifier's canonical incident identity contract.

    Both required QA and independent Release fail closed on the same parser
    that the protected existing-PR governance certifier actually uses.
    """
    try:
        exact_incident_id(body)
    except ValueError:
        return False
    return True

def _owner_approved_at_head(ev: dict, head: str) -> bool:
    owner = ev.get("owner_login")
    mine = [r for r in ev.get("reviews") or [] if r.get("user") == owner and r.get("state") in
            ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")]
    if not mine:
        return False
    last = max(mine, key=lambda r: str(r.get("submitted_at") or ""))
    return last.get("state") == "APPROVED" and last.get("commit_id") == head


def qa_findings(ev: dict, *, governance_files: frozenset[str] | None = None) -> list[str]:
    findings = [f"QA_EVIDENCE_INCOMPLETE:{e}" for e in ev.get("evidence_errors") or []]
    if governance_files is None:
        governance_files = frozenset(governance_trust_roots(REPO_ROOT))
    pr = ev.get("pr") or {}
    head = str(pr.get("head_sha") or "")
    expected = str(ev.get("expected_head_sha") or "")
    if not SHA_RE.match(head) or not SHA_RE.match(expected):
        findings.append("QA_HEAD_INVALID")
    elif head != expected:
        findings.append("QA_HEAD_STALE")
    if pr.get("state") != "open" or pr.get("merged"):
        findings.append("QA_PR_NOT_OPEN")
    if pr.get("draft"):
        findings.append("QA_PR_DRAFT")
    if pr.get("base_ref") != "main":
        findings.append("QA_PR_BASE_NOT_MAIN")
    if pr.get("head_repo") != ev.get("repository"):
        findings.append("QA_PR_HEAD_REPOSITORY_MISMATCH")
    # Required native QA and distinct Release both reject metadata missing
    # from the existing trusted-governance certifier's canonical PR contract.
    # Release already recomputes qa_findings() independently.
    if not _canonical_incident_present(pr.get("body")):
        findings.append("QA_CANONICAL_INCIDENT_MISSING_OR_AMBIGUOUS")
    review_active = ev.get("independent_review_active", True)
    if not isinstance(review_active, bool):
        findings.append("QA_REVIEW_POLICY_INVALID")
    source_review = ev.get("source_review")
    policy = ev.get("qa_review_policy")
    policy_mode = policy.get("mode") if isinstance(policy, dict) else None
    # Mandatory modes require a review artifact. provider_advisory may omit it,
    # but when an artifact is present it is still validated and REJECT still HOLDs.
    require_source_review = review_active is True
    validate_source_review = require_source_review or (
        policy_mode == "provider_advisory" and isinstance(source_review, dict)
    )
    if require_source_review and not isinstance(source_review, dict):
        findings.append("QA_INDEPENDENT_SOURCE_REVIEW_MISSING")
    elif validate_source_review and isinstance(source_review, dict):
        try:
            if not isinstance(source_review.get("artifact_id"), int) or isinstance(
                source_review.get("artifact_id"), bool
            ):
                raise _source_review_module.SourceReviewError("SOURCE_REVIEW_ARTIFACT_ID_INVALID")
            artifact = source_review.get("artifact")
            target = artifact.get("target") if isinstance(artifact, dict) else None
            diff = artifact.get("diff") if isinstance(artifact, dict) else None
            author = target.get("author") if isinstance(target, dict) else None
            artifact_files = diff.get("file_paths") if isinstance(diff, dict) else None
            if (
                not isinstance(target, dict)
                or target.get("pr_number") != ev.get("pr_number")
                or not isinstance(author, dict)
                or author.get("login") != (pr.get("author") or "")
                or author.get("id") != pr.get("author_id")
                or artifact_files != sorted(ev.get("source_review_paths") or [])
            ):
                raise _source_review_module.SourceReviewError("SOURCE_REVIEW_TARGET_OR_DIFF_MISMATCH")
            _source_review_module.verify_artifact(
                artifact,
                run=source_review.get("run") or {},
                expected_repository=str(ev.get("repository") or ""),
                expected_pr_number=int(ev.get("pr_number") or 0),
                expected_head_sha=head,
                expected_head_ref=str(pr.get("head_ref") or ""),
                producer_context=source_review.get("producer_context") is True,
            )
            review = artifact.get("review") if isinstance(artifact, dict) else None
            if isinstance(review, dict) and review.get("decision") == "REJECT":
                findings.append("QA_INDEPENDENT_SOURCE_REVIEW_REJECTED")
        except _source_review_module.SourceReviewError as exc:
            findings.append(f"QA_INDEPENDENT_SOURCE_REVIEW_INVALID:{exc}")
    files = ev.get("files") or []
    if not files:
        findings.append("QA_FILES_EMPTY")
    if policy is not None:
        mode = policy.get("mode") if isinstance(policy, dict) else None
        target = policy.get("target") if isinstance(policy, dict) else None
        scope = policy.get("canary_scope") if isinstance(policy, dict) else None
        if mode not in QA_REVIEW_POLICY_MODES:
            findings.append("QA_REVIEW_POLICY_MODE_INVALID")
        elif mode == "zero_credit":
            # The protected-main certifier owns the narrow R-class allowlist.
            # Deterministic-only QA cannot pass P/C or unknown source.
            # Renamed origin paths are already included in ev["files"].
            if not files or ev.get("zero_credit_disallowed_file_operations") or any(
                not isinstance(path, str) or path not in CLASS_A_EXACT_PATHS
                for path in files
            ):
                findings.append("QA_INDEPENDENT_SOURCE_REVIEW_MISSING")
            # Reduced-assurance evidence checks only: not adversarial source review.
            if ev.get("zero_credit_enabled") is not True:
                findings.append("QA_ZERO_CREDIT_POLICY_NOT_ENABLED")
            if ev.get("current_review_active") is True or ev.get("independent_review_active") is not False:
                findings.append("QA_ZERO_CREDIT_POLICY_CONFLICT")
            if ev.get("source_review") is not None:
                findings.append("QA_ZERO_CREDIT_SOURCE_REVIEW_UNEXPECTED")
            if not isinstance(target, dict) or (target.get("pr_number") != ev.get("pr_number")
                    or target.get("head_sha") != head
                    or target.get("head_ref") != (pr.get("head_ref") or "")):
                findings.append("QA_ZERO_CREDIT_POLICY_TARGET_MISMATCH")
        elif mode == "legacy":
            if ev.get("independent_review_active") is not False:
                findings.append("QA_REVIEW_POLICY_MODE_CONFLICT")
            if ev.get("current_review_active") is True:
                findings.append("QA_REVIEW_POLICY_LEGACY_AFTER_ACTIVATION")
        elif mode == "provider_advisory":
            # External inference is advisory: mandatory review flag must stay false.
            if ev.get("independent_review_active") is not False:
                findings.append("QA_REVIEW_POLICY_MODE_CONFLICT")
            if not isinstance(target, dict) or (
                target.get("pr_number") != ev.get("pr_number")
                or target.get("head_sha") != head
                or target.get("head_ref") != (pr.get("head_ref") or "")
            ):
                findings.append("QA_REVIEW_POLICY_TARGET_MISMATCH")
        else:
            if ev.get("independent_review_active") is not True:
                findings.append("QA_REVIEW_POLICY_MODE_CONFLICT")
            if not isinstance(target, dict) or (
                target.get("pr_number") != ev.get("pr_number")
                or target.get("head_sha") != head
                or target.get("head_ref") != (pr.get("head_ref") or "")
            ):
                findings.append("QA_REVIEW_POLICY_TARGET_MISMATCH")
            if mode == "canary":
                if scope != {"pr_number": ev.get("pr_number"), "head_sha": head}:
                    findings.append("QA_REVIEW_CANARY_SCOPE_MISMATCH")
                if pr.get("author") == ev.get("owner_login"):
                    findings.append("QA_REVIEW_CANARY_OWNER_AUTHORED")
                if any(is_trust_root(str(path), governance_files) for path in files):
                    findings.append("QA_REVIEW_CANARY_TRUST_ROOT")
    runs = ev.get("check_runs") or []
    expected_checks = QA_EVIDENCE_CHECKS
    trust_root_change = any(is_trust_root(str(f), governance_files) for f in files)
    # V4: retired trusted-governance check is not a QA admission prerequisite.
    # All active regression, change-impact, review-policy and owner checks remain.
    for name in expected_checks:
        run = _latest(runs, name, head, GITHUB_ACTIONS_APP_ID)
        if run is None:
            findings.append(f"QA_EVIDENCE_MISSING:{name}")
        elif run.get("conclusion") != "success":
            findings.append(f"QA_EVIDENCE_FAILED:{name}")
    if trust_root_change:
        # V3 single-owner policy: the authenticated repository owner can author a
        # protected change. GitHub's required CI and the subsequent authorized
        # merge are still separate gates; QA does NOT claim independent review.
        # Non-owner-authored changes still require the owner's exact-head
        # APPROVED review, preserving an attributable human authorization.
        if pr.get("author") != ev.get("owner_login") and not _owner_approved_at_head(ev, head):
            findings.append("QA_TRUST_ROOT_OWNER_APPROVAL_MISSING")
    return sorted(set(findings))


def release_findings(ev: dict, *, qa_app_id: str, release_app_id: str,
                     governance_files: frozenset[str] | None = None) -> list[str]:
    findings: list[str] = []
    if not str(qa_app_id).isdigit() or not str(release_app_id).isdigit():
        findings.append("RELEASE_APP_IDENTITY_UNBOUND")
    elif str(qa_app_id) == str(release_app_id):
        findings.append("RELEASE_IDENTITY_NOT_DISTINCT")
    # Defence in depth: Release independently re-derives every QA condition.
    findings += [f"RELEASE_{f}" for f in qa_findings(ev, governance_files=governance_files)]
    policy = ev.get("qa_review_policy")
    if not isinstance(policy, dict):
        findings.append("RELEASE_QA_REVIEW_POLICY_MISSING")
    elif policy.get("mode") not in QA_REVIEW_POLICY_MODES:
        findings.append("RELEASE_QA_REVIEW_POLICY_INVALID")
    head = str((ev.get("pr") or {}).get("head_sha") or "")
    runs = ev.get("check_runs") or []
    qa = _latest(runs, QA_CHECK, head, qa_app_id) if str(qa_app_id).isdigit() else None
    if qa is None:
        if any(r.get("name") == QA_CHECK and r.get("head_sha") == head for r in runs):
            findings.append("RELEASE_QA_FOREIGN_SOURCE")
        findings.append("RELEASE_QA_MISSING")
    elif qa.get("conclusion") != "success":
        findings.append("RELEASE_QA_FAILED")
    return sorted(set(findings))


def _pass_summary(ev: dict) -> str:
    """Honest PASS text: never claim semantic review when the artifact is absent."""
    mode = (ev.get("qa_review_policy") or {}).get("mode")
    if mode == "zero_credit":
        return (
            "ZERO-CREDIT DETERMINISTIC QA ONLY; no semantic/adversarial source review "
            "performed. Exact-head evidence satisfied. No merge/deploy authority. "
            "can_execute=false."
        )
    if mode == "provider_advisory":
        source_review = ev.get("source_review")
        artifact = source_review.get("artifact") if isinstance(source_review, dict) else None
        review = artifact.get("review") if isinstance(artifact, dict) else None
        if isinstance(review, dict) and review.get("decision") == "PASS":
            return (
                "PROVIDER-ADVISORY QA: deterministic exact-head evidence satisfied; "
                "advisory source-review PASS present (not merge/deploy authority; "
                "not an independent semantic-review authority). can_execute=false."
            )
        return (
            "PROVIDER-ADVISORY DETERMINISTIC QA; external inference advisory/absent; "
            "no semantic review claimed. Exact-head evidence satisfied. "
            "No merge/deploy authority. can_execute=false."
        )
    return (
        "All exact-head conditions satisfied. Evidence only: not merge, deployment or "
        "probability authority. can_execute=false."
    )


def decision(kind: str, findings: list[str], ev: dict) -> dict[str, Any]:
    # Always published at the SHA that was evaluated. A stale trigger therefore marks
    # only the superseded commit and can never overwrite the current head's check.
    head = ev.get("expected_head_sha")
    from risk_tier_release_policy import observe, enforcement_findings
    try:
        governance = frozenset(governance_trust_roots(REPO_ROOT))
        risk_policy = observe(ev, class_a_paths=CLASS_A_EXACT_PATHS,
                              trust_roots=governance,
                              trust_root_fn=lambda p: is_trust_root(p, governance),
                              qa_findings=findings,
                              required_checks=tuple((n,GITHUB_ACTIONS_APP_ID) for n in QA_EVIDENCE_CHECKS))
    except Exception:
        risk_policy = dict(mode="OBSERVATION_FAILED",tier=2,readiness="HOLD",
                           reasons=["RISK_POLICY_OBSERVATION_FAILED"],can_execute=False,
                           merge_authorized=False,publication_authorized=False)
    findings = list(findings) + enforcement_findings(risk_policy)
    passed = not findings
    return {
        "risk_tier_policy": risk_policy,
        "check_name": QA_CHECK if kind == "qa" else RELEASE_CHECK,
        "head_sha": head,
        "conclusion": "success" if passed else "failure",
        "findings": findings,
        "title": ("PASS" if passed else f"HOLD: {len(findings)} finding(s)") + f" at {str(head)[:12]}",
        "summary": (_pass_summary(ev) if passed else
                    "Typed findings:\n" + "\n".join(f"- `{f}`" for f in findings) +
                    "\n\nFail-closed. can_execute=false."),
        "merge_or_release_authorized": False,
        "can_execute": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("targets")
    t.add_argument("--repo", required=True)
    t.add_argument("--pr")
    t.add_argument("--workflow-run-prs", help="JSON array from github.event.workflow_run.pull_requests")
    t.add_argument("--neutral-superseded", action="store_true")
    t.add_argument("--qa-app-id")
    gate = sub.add_parser("publish-gate")
    gate.add_argument("--repo", required=True)
    gate.add_argument("--pr", required=True, type=int)
    gate.add_argument("--head", required=True)
    gate.add_argument("--live-json", required=True, type=Path)
    g = sub.add_parser("gather")
    g.add_argument("--repo", required=True)
    g.add_argument("--pr", required=True, type=int)
    g.add_argument("--expected-head", required=True)
    g.add_argument("--legacy-review-policy", action="store_true")
    g.add_argument("--zero-credit-policy-enabled", action="store_true")
    g.add_argument("--source-review-json", type=Path)
    g.add_argument("--source-review-run-json", type=Path)
    g.add_argument("--source-review-artifact-id", type=int)
    g.add_argument("--source-review-run-id", type=int)
    g.add_argument("--source-review-run-attempt", type=int)
    g.add_argument("--source-review-producer-context", action="store_true")
    g.add_argument("--qa-policy-json", type=Path)
    g.add_argument("--current-review-active", action="store_true")
    policy = sub.add_parser("resolve-qa-policy")
    policy.add_argument("--repo", required=True)
    policy.add_argument("--run-id", required=True, type=int)
    policy.add_argument("--run-attempt", required=True, type=int)
    policy.add_argument("--pr", type=int)
    policy.add_argument("--neutral-if-superseded", action="store_true")
    policy.add_argument("--neutral-if-draft-target", action="store_true")
    classify = sub.add_parser("classify-upstream-qa")
    classify.add_argument("--repo", required=True)
    classify.add_argument("--run-id", required=True, type=int)
    classify.add_argument("--run-attempt", required=True, type=int)
    readiness = sub.add_parser("classify-release-readiness")
    readiness.add_argument("--evidence", required=True)
    for name in ("decide-qa", "decide-release"):
        d = sub.add_parser(name)
        d.add_argument("--evidence", required=True)
        if name == "decide-release":
            d.add_argument("--qa-app-id", required=True)
            d.add_argument("--release-app-id", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "targets":
        prs = json.loads(args.workflow_run_prs) if args.workflow_run_prs else None
        print(json.dumps(targets(args.repo, pr=args.pr, workflow_run_prs=prs,
                                 neutral_superseded=args.neutral_superseded,
                                 qa_app_id=args.qa_app_id)))
        return 0
    if args.cmd == "publish-gate":
        live = json.loads(Path(args.live_json).read_text())
        print(json.dumps(publish_gate(args.repo, pr=args.pr, head=args.head, live=live), sort_keys=True))
        return 0
    if args.cmd == "resolve-qa-policy":
        try:
            resolved = _source_review_module.resolve_qa_review_policy(
                repository=args.repo,
                run_id=args.run_id,
                run_attempt=args.run_attempt,
                expected_pr_number=args.pr,
                token=os.environ.get("GH_TOKEN", ""),
                allow_superseded_target=args.neutral_if_superseded,
                neutralize_draft_target=args.neutral_if_draft_target,
            )
        except _source_review_module.SourceReviewError as exc:
            raise SystemExit(str(exc)) from exc
        print(json.dumps(resolved, sort_keys=True))
        return 0
    if args.cmd == "classify-upstream-qa":
        try:
            classified = classify_upstream_qa(
                args.repo, run_id=args.run_id, run_attempt=args.run_attempt,
            )
        except UpstreamQaError as exc:
            raise SystemExit(str(exc)) from exc
        print(json.dumps(classified, sort_keys=True))
        return 0
    if args.cmd == "classify-release-readiness":
        ev = json.loads(Path(args.evidence).read_text())
        pending = pending_required_regressions(ev)
        print(json.dumps({
            "disposition": "pending" if pending else "ready",
            "pending_checks": pending,
        }, sort_keys=True))
        return 0
    if args.cmd == "gather":
        review_args = (
            args.source_review_json,
            args.source_review_run_json,
            args.source_review_artifact_id,
        )
        source_review_data = None
        qa_review_policy = None
        if args.qa_policy_json is not None:
            qa_review_policy = json.loads(args.qa_policy_json.read_text(encoding="utf-8"))
        if any(value is not None for value in review_args):
            if not all(value is not None for value in review_args):
                raise SystemExit("SOURCE_REVIEW_EVIDENCE_ARGUMENTS_INCOMPLETE")
            source_review_data = {
                "artifact_id": args.source_review_artifact_id,
                "artifact": json.loads(args.source_review_json.read_text(encoding="utf-8")),
                "run": json.loads(args.source_review_run_json.read_text(encoding="utf-8")),
            }
        print(json.dumps(gather(
            args.repo,
            args.pr,
            args.expected_head,
            source_review_data=source_review_data,
            qa_review_policy=qa_review_policy,
            current_review_active=args.current_review_active,
            independent_review_active=not args.legacy_review_policy,
            zero_credit_enabled=args.zero_credit_policy_enabled,
            source_review_producer_context=args.source_review_producer_context,
            source_review_run_id=args.source_review_run_id,
            source_review_run_attempt=args.source_review_run_attempt,
        ), indent=2))
        return 0
    ev = json.loads(Path(args.evidence).read_text())
    if args.cmd == "decide-qa":
        out = decision("qa", qa_findings(ev), ev)
    else:
        out = decision("release", release_findings(ev, qa_app_id=args.qa_app_id,
                                                   release_app_id=args.release_app_id), ev)
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
