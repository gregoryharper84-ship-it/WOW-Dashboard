"""Publish the durable ``amrt_evidence`` QA/Release blocks the loop consumes.

``amrt_operating_loop.cycle_evidence_from_ledger`` rebuilds QA and Release
evidence only from rows that publish an ``amrt_evidence`` block under their own
role. Nothing in the repository wrote one, so the loop could name the next
stage but never reach it. This module is that producer, and it decides nothing.

It republishes a verdict that an independent actor already published at an
exact head:

* ``qa``      -- the independent QA App's own successful check run at that head,
                 plus every ruleset-required regression green at that head.
* ``release`` -- an actual merge of that same head into protected ``main``,
                 after that head's Release Authority check passed.

A merge is the only thing that authorizes a release here. The Release check
itself publishes ``merge_or_release_authorized: false`` by design, so its pass
can never be republished as release authority; the block names the merge commit
that really exists instead. A merge of a head independent QA did not sign is
refused, because it is not an authorized release of tested code.

The Release check must also have completed no later than the merge. The
check-runs read returns only the *latest* run at a head, so a re-run started
after the merge would otherwise be republished as the authority that gated it.
The ruleset proves the check was required, not that the run we read is the one
that was required.

What is not a pass is not published. Every refusal is a typed
``EvidencePublishHold`` and writes nothing: absence stays absence, which the
loop already reads as "not yet signed". ``can_execute=false``;
``V17_TERMINAL_REDUCER``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re
from typing import Any, Callable, Mapping, Sequence

from v17.agent_identity_policy import (
    QA_CHECK, RELEASE_CHECK,
)
# One extraction rule for producer and consumer: the producer must never be
# able to publish a block the loop would read differently.
from v17.amrt_operating_loop import published_evidence
from v17.engineering_receipts import build_receipt
from v17.required_checks_deploy import required_checks_state

CAN_EXECUTE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
QA_ROLE = "INDEPENDENT_QA"
RELEASE_ROLE = "RELEASE_VERIFICATION"
ROLE_FOR_KIND = {"qa": QA_ROLE, "release": RELEASE_ROLE}
SHA = re.compile(r"[0-9a-f]{40}")


class EvidencePublishHold(ValueError):
    """A typed refusal. Nothing is written, so nothing can be claimed."""


@dataclass(frozen=True)
class PublishResult:
    rows: tuple[dict[str, Any], ...] = ()
    holds: tuple[str, ...] = ()
    can_execute: bool = CAN_EXECUTE
    terminal_authority: str = TERMINAL_AUTHORITY


def _hold(code: str) -> None:
    raise EvidencePublishHold(code)


def _sha(value: Any) -> bool:
    return isinstance(value, str) and bool(SHA.fullmatch(value.lower()))


def _app_id(value: Any, code: str) -> int:
    """A configured App identity, never inferred from the check itself."""
    text = str(value or "").strip()
    if not text.isdigit() or int(text) <= 0:
        _hold(code)
    return int(text)


def _run_id(row: Mapping[str, Any], prefix: str) -> int:
    """A real run identity: it is the durable ref a block can point at."""
    value = row.get("id")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        _hold(prefix + "_RUN_ID_INVALID")
    return value


def _timestamp(value: Any, code: str) -> datetime:
    """A GitHub instant, or a typed hold. Never a default or a guess."""
    if not isinstance(value, str) or not value.strip():
        _hold(code)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        _hold(code)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _hold(code)
    return parsed


def _check_run(
    check_runs: Any, *, name: str, head_sha: str, app_id: int, prefix: str,
) -> Mapping[str, Any]:
    """The one authentic, complete, passing check run for ``name`` at ``head_sha``.

    The App identity is pinned, so a same-named run published by any other
    integration can never be read as this role's verdict.
    """
    if not isinstance(check_runs, list):
        _hold(prefix + "_INVENTORY_INVALID")
    rows = [
        row for row in check_runs
        if isinstance(row, Mapping) and row.get("name") == name
    ]
    if not rows:
        _hold(prefix + "_MISSING")
    authentic = [
        row for row in rows
        if isinstance(row.get("app"), Mapping) and row["app"].get("id") == app_id
    ]
    if not authentic:
        _hold(prefix + "_FOREIGN_SOURCE")
    # ``_run_id`` refuses a run the block could not durably point at.
    latest = max(authentic, key=lambda row: _run_id(row, prefix))
    if latest.get("head_sha") != head_sha:
        _hold(prefix + "_HEAD_MISMATCH")
    if latest.get("status") != "completed":
        _hold(prefix + "_PENDING")
    if latest.get("conclusion") != "success":
        _hold(prefix + "_NOT_PASS")
    return latest


def qa_block(
    *, head_sha: str, qa_app_id: Any, qa_check_runs: Any,
    regression_check_runs: Any,
) -> dict[str, Any]:
    """The QA block for one exact head, or a typed hold. Never a partial pass."""
    if not _sha(head_sha):
        _hold("AMRT_QA_EVIDENCE_HEAD_INVALID")
    app = _app_id(qa_app_id, "AMRT_QA_EVIDENCE_APP_IDENTITY_UNBOUND")
    run = _check_run(
        qa_check_runs, name=QA_CHECK, head_sha=head_sha, app_id=app,
        prefix="AMRT_QA_EVIDENCE",
    )
    # The same classifier the loop and the deploy gate use: three ruleset
    # checks, GitHub Actions App, latest run at this exact SHA.
    if required_checks_state(regression_check_runs, head_sha) != "success":
        _hold("AMRT_QA_EVIDENCE_REGRESSION_NOT_GREEN")
    return {
        "actor": f"github-app:{app}",
        "head_sha": head_sha,
        "decision": "PASS",
        "negative_regression_pass": True,
        "receipt_ref": f"github:check-run:{_run_id(run, 'AMRT_QA_EVIDENCE')}@{head_sha}",
    }


def release_block(
    *, head_sha: str, release_app_id: Any, release_check_runs: Any,
    pull: Any, qa: Any,
) -> dict[str, Any]:
    """The Release block for one exact head, or a typed hold.

    ``authorized`` is asserted only for a merge that really exists, and only
    for the head independent QA signed, and only when the Release check that
    passed completed no later than that merge. A passing Release check alone
    is evidence, never merge authority.
    """
    if not _sha(head_sha):
        _hold("AMRT_RELEASE_EVIDENCE_HEAD_INVALID")
    app = _app_id(release_app_id, "AMRT_RELEASE_EVIDENCE_APP_IDENTITY_UNBOUND")
    if (not isinstance(qa, Mapping) or qa.get("decision") != "PASS"
            or qa.get("head_sha") != head_sha):
        _hold("AMRT_RELEASE_EVIDENCE_REQUIRES_QA")
    if qa.get("actor") == f"github-app:{app}":
        # The Release Authority must not be the actor whose QA it confirms.
        _hold("AMRT_RELEASE_EVIDENCE_ACTOR_NOT_INDEPENDENT")
    if not isinstance(pull, Mapping):
        _hold("AMRT_RELEASE_EVIDENCE_PULL_INVALID")
    base = pull.get("base")
    if not isinstance(base, Mapping) or base.get("ref") != "main":
        _hold("AMRT_RELEASE_EVIDENCE_BASE_NOT_MAIN")
    merged_sha = pull.get("merge_commit_sha")
    head = pull.get("head")
    if pull.get("merged") is not True or not _sha(merged_sha):
        _hold("AMRT_RELEASE_NOT_MERGED")
    if not isinstance(head, Mapping) or head.get("sha") != head_sha:
        _hold("AMRT_RELEASE_EVIDENCE_HEAD_MISMATCH")
    run = _check_run(
        release_check_runs, name=RELEASE_CHECK, head_sha=head_sha, app_id=app,
        prefix="AMRT_RELEASE_EVIDENCE",
    )
    completed_at = _timestamp(
        run.get("completed_at"), "AMRT_RELEASE_EVIDENCE_CHECK_TIME_INVALID",
    )
    merged_at = _timestamp(
        pull.get("merged_at"), "AMRT_RELEASE_EVIDENCE_MERGE_TIME_INVALID",
    )
    if completed_at > merged_at:
        # ``_check_run`` reads the latest run at this head. A re-run after the
        # merge is not the authority that gated it, so it cannot be republished
        # as one. Equal instants are the boundary the ruleset allows.
        _hold("AMRT_RELEASE_EVIDENCE_CHECK_AFTER_MERGE")
    return {
        "actor": f"github-app:{app}",
        "authorized": True,
        "merge_sha": merged_sha,
        "check_run_ref": (
            f"github:check-run:{_run_id(run, 'AMRT_RELEASE_EVIDENCE')}@{head_sha}"
        ),
        "receipt_ref": "github:merge:" + str(merged_sha),
    }


def evidence_row(
    *, incident_id: str, kind: str, block: Mapping[str, Any], pr_number: int,
    head_sha: str, worker_run_id: str, priority: str, change_class: str,
) -> dict[str, Any]:
    """One append-only receipt carrying exactly one published block."""
    if kind not in ROLE_FOR_KIND:
        _hold("AMRT_EVIDENCE_KIND_INVALID")
    if not _sha(head_sha):
        _hold("AMRT_EVIDENCE_HEAD_INVALID")
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number < 1:
        _hold("AMRT_EVIDENCE_PR_INVALID")
    ref = str(block.get("receipt_ref") or "")
    if not ref:
        _hold("AMRT_EVIDENCE_RECEIPT_REF_MISSING")
    return build_receipt(
        incident_id=incident_id,
        provider="automation",
        role="conductor",
        worker_run_id=worker_run_id,
        priority=priority,
        change_class=change_class,
        # Published evidence is never a closure: only the release verifier that
        # consumes it may reach FIXED_AND_VERIFIED.
        disposition="IN_PROGRESS",
        pr_number=pr_number,
        head_sha=head_sha,
        tests=[{
            "amrt_role": ROLE_FOR_KIND[kind],
            "amrt_state": "ROUTED",
            # Both blocks hand off to the release verifier: it consumes the QA
            # signature, then the merge it authorized, then owes production proof.
            "next_owner": RELEASE_ROLE,
            "reason_codes": [],
            "evidence_refs": [ref],
            "amrt_evidence": {kind: dict(block)},
            "can_execute": False,
        }],
    )


def publish_missing(
    *, receipts: Sequence[Mapping[str, Any]], incident_id: str,
    pr_number: int, head_sha: str, pull: Mapping[str, Any],
    qa_app_id: Any, release_app_id: Any,
    qa_check_runs: Any, regression_check_runs: Any, release_check_runs: Any,
    worker_run_id: str, priority: str, change_class: str,
    write: Callable[[dict[str, Any]], Any],
) -> PublishResult:
    """Publish only the blocks this exact head does not already have.

    Each kind is attempted independently, so a missing QA check does not stop a
    merged head's Release evidence and a refused Release never blocks QA. A
    refusal records its typed code and publishes nothing.
    """
    published = published_evidence(receipts)
    rows: list[dict[str, Any]] = []
    holds: list[str] = []
    merged_sha = pull.get("merge_commit_sha")

    def publish(kind: str, block: Mapping[str, Any]) -> bool:
        """Append one block; a refusal or a failed write publishes nothing."""
        try:
            row = evidence_row(
                incident_id=incident_id, kind=kind, block=block,
                pr_number=pr_number, head_sha=head_sha,
                worker_run_id=worker_run_id, priority=priority,
                change_class=change_class,
            )
        except EvidencePublishHold as exc:
            holds.append(str(exc))
            return False
        except Exception:
            # A receipt-validation refusal is a typed code; the upstream
            # message can carry identifiers, so it is never surfaced.
            holds.append("AMRT_EVIDENCE_ROW_INVALID")
            return False
        try:
            write(row)
        except Exception:
            # Persistence is reported as a typed code only; one refused kind
            # must not silently take the other kind's evidence with it.
            holds.append("AMRT_EVIDENCE_PERSISTENCE_FAILED")
            return False
        rows.append(row)
        return True

    qa = published.get("qa")
    if not (isinstance(qa, Mapping) and qa.get("decision") == "PASS"
            and qa.get("head_sha") == head_sha):
        try:
            candidate = qa_block(
                head_sha=head_sha, qa_app_id=qa_app_id,
                qa_check_runs=qa_check_runs,
                regression_check_runs=regression_check_runs,
            )
        except EvidencePublishHold as exc:
            holds.append(str(exc))
        else:
            if publish("qa", candidate):
                qa = candidate

    release = published.get("release")
    if not (isinstance(release, Mapping) and release.get("authorized") is True
            and merged_sha and release.get("merge_sha") == merged_sha):
        try:
            candidate = release_block(
                head_sha=head_sha, release_app_id=release_app_id,
                release_check_runs=release_check_runs, pull=pull, qa=qa,
            )
        except EvidencePublishHold as exc:
            holds.append(str(exc))
        else:
            publish("release", candidate)

    return PublishResult(rows=tuple(rows), holds=tuple(holds))
