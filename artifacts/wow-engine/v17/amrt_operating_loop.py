"""AMRT operating loop -- one governed, durable-evidence step per invocation.

``v17.amrt_operational_lanes`` answers one question: *may this role act, given
complete evidence?* It deliberately does not answer the question that actually
stops the team from running: *which role acts next, given what really
persisted?*

Without that answer a fresh worker process could not continue a partially
completed recovery (the release lane demanded an in-memory prior QA receipt, so
every new run restarted at HELD), and a repeated blocker had no bound (the same
HELD receipt could be re-emitted forever). Both are admission deadlocks rather
than missing evidence.

This module closes that seam. It reconstructs recovery state from durable
evidence -- the canonical append-only ledger, GitHub issue/PR truth and the
existing single-writer lease -- and returns exactly one typed next action.

Boundaries are unchanged and non-negotiable:

* no I/O beyond reading its own ``--evidence`` file in ``main()``;
* no dispatch, branch write, merge, deploy, Action call or provider call;
* no probability, approval or release authority;
* ``FIXED_AND_VERIFIED`` still requires ``closure_gate`` plus independent QA and
  Release receipts supplied by their own actors -- a routing decision is never
  a closure.

``can_execute=false``. ``V17_TERMINAL_REDUCER`` remains authoritative.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

from v17.amrt_closure_gate import (
    TEAM,
    TERMINAL_AUTHORITY,
    closure_gate,
    lease_reentry,
)
from v17.amrt_operational_lanes import (
    RoleReceipt,
    dispatch_preflight,
    independent_qa,
    investigate_root_cause,
    release_verification,
)

CAN_EXECUTE = False
STALL_LIMIT = 3
MAX_STALL_SECONDS = 6 * 60 * 60
# A caller-reported evidence hold is a typed code, never free text: it reaches
# the published cycle payload and the step summary.
HOLD_CODE = re.compile(r"AMRT_[A-Z0-9_]{1,80}")

STAGES = (
    "ADMIT",
    "INVESTIGATE",
    "REPAIR",
    "REGRESSION",
    "REVIEW",
    "RELEASE",
    "PRODUCTION_VERIFY",
    "CLOSURE",
    "CLOSED",
)
TERMINAL_STAGES = frozenset({"CLOSED"})

ACTIONS = frozenset({
    # terminal / ownership
    "NONE_TERMINAL",
    "REPAIR_ADMISSION",
    "REQUEST_ATOMIC_RECLAIM",
    "REPAIR_WRITER_IDENTITY",
    "AWAIT_LEASE_RELEASE",
    "ESCALATE_OWNER_TRIAGE",
    # investigation
    "COMPLETE_REPRODUCTION",
    # repair
    "DISPATCH_IMPLEMENTATION",
    "REPAIR_EXACT_HEAD_IDENTITY",
    "REFRESH_STALE_BRANCH",
    "RESYNC_BRANCH_EVIDENCE",
    "OPEN_EXACT_HEAD_PULL_REQUEST",
    "ADOPT_EXISTING_SOURCE_PR",
    "SELECT_EXISTING_SOURCE_PR",
    "AWAIT_EXACT_HEAD_CI",
    "REPAIR_CI_FAILURE",
    "REWORK_EXACT_HEAD",
    # evidence completeness / review
    "COLLECT_STAGE_EVIDENCE",
    "REQUEST_INDEPENDENT_QA",
    "REQUEST_EXACT_HEAD_QA_REPLAY",
    "COMPLETE_NEGATIVE_REGRESSION",
    # release
    "AWAIT_AUTHORIZED_RELEASE",
    # production proof + closure
    "COMPLETE_PRODUCTION_PROOF",
    "CLOSE_WITH_INDEPENDENT_PROOF",
})

ADMISSION_FIELDS = (
    "issue_number",
    "severity",
    "priority_rank",
    "execution_lane",
    "rapid_stream",
    "lease_group",
    "conflict_keys",
    "amrt_owned",
    "change_class",
    "can_execute",
    "amrt_accountable_owner",
)

_REPAIR_MAP = {
    "V17_GOVERNANCE_INVALID": "reassert can_execute=false and V17_TERMINAL_REDUCER",
    "INCIDENT_OR_IMPLEMENTER_MISSING": "read the implementer identity from the exact-head PR author",
    "CHANGE_CLASS_UNKNOWN": "declare the governed change class on the incident",
    "ROOT_CAUSE_UNPROVEN": "attach the durable root-cause reference",
    "FOCUSED_TESTS_PASS_MISSING_OR_FAILED": "run the focused reproduction on the exact head",
    "REGRESSION_TESTS_PASS_MISSING_OR_FAILED": "run the adjacent-sport regression set",
    "CI_GREEN_MISSING_OR_FAILED": "wait for required checks on the exact head",
    "SECURITY_AUTHORIZED_MISSING_OR_FAILED": "obtain security review evidence",
    "INDEPENDENT_REVIEW_APPROVED_MISSING_OR_FAILED": "obtain independent exact-head review",
    "INDEPENDENT_QA_APPROVED_MISSING_OR_FAILED": "obtain the independent QA PASS receipt",
    "RELEASE_AUTHORIZED_MISSING_OR_FAILED": "obtain release authority authorization",
    "PRODUCTION_DB_IDENTITY_VERIFIED_MISSING_OR_FAILED": "read the production database identity",
    "ACTION_ACCEPTANCE_PASS_MISSING_OR_FAILED": "invoke the user-facing Action and record its run id",
    "PERSISTENCE_READBACK_PASS_MISSING_OR_FAILED": "read the persisted row for that exact run id",
    "RECONCILIATION_PASS_MISSING_OR_FAILED": "reconcile rows_in = completed + held + rejected",
    "TERMINAL_STATES_CONCORDANT_MISSING_OR_FAILED": "compare reducer terminal states for the same run",
    "COMPLETE_EXACT_SHA_CHAIN_MISSING": "capture reviewed, CI, review, merge, deployed and Action SHAs",
    "EXACT_SHA_MISMATCH": "compare deployed/Action SHAs to the authorized merge SHA",
    "INDEPENDENT_ACTOR_SEPARATION_UNPROVEN": "record distinct implementer, reviewer and QA actors",
    "PRODUCTION_RUN_RECONCILIATION_UNPROVEN": "bind Action, persistence and reconciliation to one run id",
    "CLASS_C_CERTIFICATION_MISSING": "obtain model-owner certification and governed Class C approval",
    "AMRT_QA_HEAD_NOT_BOUND_TO_CLOSURE": "bind the reviewed, CI and review SHAs to the QA-signed head",
    "RELEASE_RECEIPT_NOT_DURABLE": "obtain the durable release authority receipt",
    "QA_RECEIPT_NOT_DURABLE": "obtain the durable independent QA receipt",
    "AUTHORIZED_RELEASE_EVIDENCE_MISSING": "obtain durable release authorization evidence",
    "AMRT_OPEN_SOURCE_PRS_NOT_REPAIRABLE": (
        "review and merge the existing PR; this worker cannot repair it"
    ),
    "INDEPENDENT_QA_RECEIPT_MISSING": "obtain the independent QA routed receipt",
}


@dataclass(frozen=True)
class AdmissionDecision:
    admitted: bool
    state: str
    incident_id: str
    reasons: tuple[str, ...] = ()
    required_fields: tuple[str, ...] = ()
    lease_group: str = ""
    change_class: str = ""
    accountable_owner: str = ""
    can_execute: bool = CAN_EXECUTE
    terminal_authority: str = TERMINAL_AUTHORITY


@dataclass(frozen=True)
class WriterClaim:
    admitted: bool
    state: str
    incident_id: str
    worker_id: str
    next_owner: str
    lease_epoch: int | None = None
    reasons: tuple[str, ...] = ()
    can_execute: bool = CAN_EXECUTE
    terminal_authority: str = TERMINAL_AUTHORITY


@dataclass(frozen=True)
class StallAssessment:
    stalled: bool
    count: int
    age_seconds: int | None
    latest_receipt_ref: str = ""


@dataclass(frozen=True)
class ProductionProof:
    status: str
    blockers: tuple[str, ...]
    verification_plan: tuple[str, ...]
    receipt: Mapping[str, Any]
    can_execute: bool = CAN_EXECUTE
    terminal_authority: str = TERMINAL_AUTHORITY


@dataclass(frozen=True)
class CycleDecision:
    incident_id: str
    stage: str
    role: str
    action: str
    next_owner: str
    reasons: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    required_evidence: tuple[str, ...] = ()
    requires_owner_action: bool = False
    stall_count: int = 0
    can_execute: bool = CAN_EXECUTE
    terminal_authority: str = TERMINAL_AUTHORITY

    def as_dict(self) -> dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "stage": self.stage,
            "role": self.role,
            "action": self.action,
            "next_owner": self.next_owner,
            "reasons": list(self.reasons),
            "evidence_refs": list(self.evidence_refs),
            "required_evidence": list(self.required_evidence),
            "requires_owner_action": self.requires_owner_action,
            "stall_count": self.stall_count,
            "can_execute": self.can_execute,
            "terminal_authority": self.terminal_authority,
        }

    def summary_line(self) -> str:
        reason = self.reasons[0] if self.reasons else "NONE"
        return ":".join((
            "AMRT_CYCLE", self.incident_id, self.stage,
            self.action, self.next_owner, reason,
        ))


def _dedupe(values: Sequence[str]) -> tuple[str, ...]:
    out: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in out:
            out.append(text)
    return tuple(out)


def _ref(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 1024


def _pr_numbers(value: Any) -> tuple[int, ...]:
    """Sorted unique positive PR numbers; anything else contributes nothing."""
    if not isinstance(value, (list, tuple, set, frozenset)):
        return ()
    return tuple(sorted({
        number for number in value
        if isinstance(number, int) and not isinstance(number, bool) and number > 0
    }))


def _sha(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 40
        and all(character in "0123456789abcdef" for character in value.lower())
    )


def _aware(value: Any, code: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(code) from None
    else:
        raise ValueError(code)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(code)
    return parsed.astimezone(timezone.utc)


def _row_meta(row: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return this row's single AMRT claim, or None for non-AMRT evidence.

    A row that claims an AMRT role the team registry does not define is
    corrupt evidence, not something to skip quietly: ignoring it would make a
    forged or drifted receipt indistinguishable from no receipt at all.
    """
    tests = row.get("tests")
    if not isinstance(tests, list):
        return None
    claimed = [
        item for item in tests
        if isinstance(item, Mapping) and "amrt_role" in item
    ]
    if not claimed:
        return None
    if len(claimed) != 1:
        raise ValueError("AMRT_LEDGER_RECEIPT_INVALID")
    if claimed[0].get("amrt_role") not in TEAM:
        raise ValueError("AMRT_LEDGER_RECEIPT_INVALID")
    return claimed[0]


def _recorded_at(row: Mapping[str, Any]) -> datetime:
    return _aware(row.get("recorded_at"), "AMRT_LEDGER_TIMESTAMP_INVALID")


def _cycle(
    incident: str,
    stage: str,
    role: str,
    action: str,
    next_owner: str,
    reasons: Sequence[str] = (),
    evidence_refs: Sequence[str] = (),
    required_evidence: Sequence[str] = (),
    *,
    requires_owner_action: bool = False,
    stall_count: int = 0,
) -> CycleDecision:
    if stage not in STAGES:
        raise ValueError("AMRT_UNKNOWN_STAGE")
    if role not in TEAM:
        raise ValueError("AMRT_UNKNOWN_ROLE")
    if action not in ACTIONS:
        raise ValueError("AMRT_UNKNOWN_ACTION")
    return CycleDecision(
        incident_id=incident,
        stage=stage,
        role=role,
        action=action,
        next_owner=next_owner,
        reasons=_dedupe(reasons),
        evidence_refs=_dedupe(evidence_refs),
        required_evidence=_dedupe(required_evidence),
        requires_owner_action=requires_owner_action,
        stall_count=stall_count,
    )


def _admission_repairs(entry: Mapping[str, Any]) -> tuple[str, ...]:
    """Name every field that blocks admission instead of one opaque refusal."""
    reasons: list[str] = []
    if entry.get("amrt_owned") is not True:
        reasons.append("AMRT_OWNERSHIP_NOT_DECLARED")
    if str(entry.get("severity") or "").upper() != "P0":
        reasons.append("AMRT_SEVERITY_NOT_P0")
    if str(entry.get("execution_lane") or "").upper() != "RAPID":
        reasons.append("AMRT_LANE_NOT_RAPID")
    if not str(entry.get("lease_group") or "").startswith("P0_"):
        reasons.append("AMRT_LEASE_GROUP_NOT_P0_SCOPED")
    if str(entry.get("change_class") or "").upper() not in ("A", "B"):
        reasons.append("AMRT_CHANGE_CLASS_NOT_ADMITTED")
    if entry.get("can_execute") is not False:
        reasons.append("AMRT_EXECUTION_INVARIANT_INVALID")
    keys = entry.get("conflict_keys")
    if not isinstance(keys, list) or not [key for key in keys if str(key).strip()]:
        reasons.append("AMRT_CONFLICT_KEYS_MISSING")
    if not str(entry.get("amrt_accountable_owner") or "").strip():
        reasons.append("AMRT_ACCOUNTABLE_OWNER_MISSING")
    return _dedupe(reasons)


def admission(
    entry: Mapping[str, Any] | None,
    issue: Mapping[str, Any],
    *,
    incident_id: str,
) -> AdmissionDecision:
    """Decide whether the existing dispatcher may claim this incident at all.

    A missing or partial manifest entry is reported as an exact, repairable
    admission gap. It is never silently skipped, because a silently skipped
    incident looks identical to "no work available" -- which is precisely how
    the autonomy blocker stayed invisible.
    """
    if not isinstance(entry, Mapping):
        return AdmissionDecision(
            admitted=False,
            state="HELD",
            incident_id=incident_id,
            reasons=("AMRT_MANIFEST_ADMISSION_MISSING",),
            required_fields=ADMISSION_FIELDS,
        )

    reasons: list[str] = []
    if issue.get("state") != "open":
        reasons.append("AMRT_INCIDENT_NOT_OPEN")
    if issue.get("pull_request") is not None:
        reasons.append("AMRT_INCIDENT_IS_PULL_REQUEST")

    candidate = dict(entry)
    candidate["issue_number"] = entry.get("issue_number", incident_id)
    preflight = dispatch_preflight(candidate)
    if preflight.state != "READY":
        reasons.extend(_admission_repairs(entry))
        if not reasons:
            reasons.append("AMRT_DISPATCH_CONTRACT_INVALID")

    owner = str(entry.get("amrt_accountable_owner") or "").strip()
    if not owner:
        reasons.append("AMRT_ACCOUNTABLE_OWNER_MISSING")
    else:
        assignees = issue.get("assignees")
        if isinstance(assignees, list):
            logins = {
                str(person.get("login"))
                for person in assignees
                if isinstance(person, Mapping)
            }
            if owner not in logins:
                reasons.append("AMRT_ACCOUNTABLE_OWNER_NOT_ASSIGNED")

    blocked = _dedupe(reasons)
    return AdmissionDecision(
        admitted=not blocked,
        state="READY" if not blocked else "HELD",
        incident_id=incident_id,
        reasons=blocked,
        lease_group=str(entry.get("lease_group") or ""),
        change_class=str(entry.get("change_class") or ""),
        accountable_owner=owner,
    )


def writer_claim(
    lease: Mapping[str, Any] | None,
    *,
    incident_id: str,
    now: datetime,
    duplicate_writer: bool = False,
) -> WriterClaim:
    """Prove this process may mutate *this* incident right now.

    An expired lease routes to the Conductor for atomic reclaim; it is never
    authority to self-acquire a writer lease.
    """
    def denied(*codes: str) -> WriterClaim:
        return WriterClaim(
            admitted=False, state="HELD", incident_id=incident_id,
            worker_id="", next_owner="ECOSYSTEM_CONDUCTOR",
            reasons=_dedupe(codes),
        )

    if duplicate_writer:
        return denied("AMRT_DUPLICATE_ACTIVE_WRITER", "AWAIT_EXISTING_WRITER_OR_RECLAIM")

    if not isinstance(lease, Mapping):
        return denied("AMRT_WRITER_LEASE_MISSING")
    worker_id = str(lease.get("worker_id") or "").strip()
    authority = str(
        lease.get("authority") or lease.get("lease_authority") or ""
    ).strip()
    if not worker_id:
        return denied("AMRT_WRITER_IDENTITY_MISSING")
    if authority != "EXISTING_AUTHENTICATED_ENGINEERING_WORKER":
        return denied("AMRT_WRITER_AUTHORITY_UNVERIFIED")
    if str(lease.get("work_item_id") or "") != incident_id:
        return denied("AMRT_LEASE_TICKET_MISMATCH")

    decision = lease_reentry(
        {
            "incident_id": incident_id,
            "owner_id": worker_id,
            "lease_epoch": lease.get("lease_epoch"),
            "lease_expires_at": lease.get("expires_at"),
        },
        now=now,
    )
    if decision.status == "REENTRY_REQUIRED":
        return denied("AMRT_LEASE_EXPIRED_ATOMIC_RECLAIM_REQUIRED")
    if decision.status != "OWNED":
        return denied(*decision.blockers)

    epoch = lease.get("lease_epoch")
    return WriterClaim(
        admitted=True,
        state="OWNED",
        incident_id=incident_id,
        worker_id=worker_id,
        next_owner="CODE_CI_ENGINEER",
        lease_epoch=epoch if isinstance(epoch, int) and not isinstance(epoch, bool) else None,
    )


def ledger_role_receipt(row: Mapping[str, Any]) -> RoleReceipt | None:
    """Rebuild a role receipt from a persisted ledger row.

    This is what lets a *new* process continue a recovery: the release lane no
    longer needs an in-memory object from the run that produced the QA verdict.
    """
    meta = _row_meta(row)
    if meta is None:
        return None
    role = str(meta.get("amrt_role") or "")
    state = str(meta.get("amrt_state") or "")
    if role not in TEAM or state not in {
        "READY", "ROUTED", "HELD", "PR_REVIEW", "REENTRY_REQUIRED",
    }:
        raise ValueError("AMRT_LEDGER_RECEIPT_INVALID")
    incident = row.get("incident_id")
    if not isinstance(incident, str) or not incident.strip():
        raise ValueError("AMRT_LEDGER_RECEIPT_INVALID")
    refs = meta.get("evidence_refs")
    reasons = meta.get("reason_codes")
    return RoleReceipt(
        role=role,
        state=state,
        incident_id=incident.strip(),
        next_owner=str(meta.get("next_owner") or ""),
        reasons=tuple(str(item) for item in reasons) if isinstance(reasons, list) else (),
        evidence_refs=tuple(str(item) for item in refs) if isinstance(refs, list) else (),
    )


def latest_ledger_receipts(
    rows: Sequence[Mapping[str, Any]],
    *,
    role: str | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Return AMRT ledger rows oldest-first, optionally for one role."""
    selected = []
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("AMRT_LEDGER_ROW_INVALID")
        meta = _row_meta(row)
        if meta is None:
            continue
        if role is not None and meta.get("amrt_role") != role:
            continue
        selected.append(row)
    selected.sort(key=lambda row: (_recorded_at(row), str(row.get("receipt_id") or "")))
    return tuple(selected)


def stall_assessment(
    rows: Sequence[Mapping[str, Any]],
    *,
    role: str,
    reason: str,
    now: datetime,
    head_sha: str | None = None,
    limit: int = STALL_LIMIT,
    max_age_seconds: int = MAX_STALL_SECONDS,
) -> StallAssessment:
    """Detect a repeated identical blocker that is not converging.

    Repeating a HELD receipt indefinitely is an admission deadlock, not
    diligence. Count and age are both bounded so a silent stall becomes an
    explicit owner decision.
    """
    matching = []
    for row in latest_ledger_receipts(rows, role=role):
        meta = _row_meta(row) or {}
        codes = meta.get("reason_codes")
        if not isinstance(codes, list) or reason not in codes:
            continue
        if head_sha is not None and row.get("head_sha") != head_sha:
            continue
        matching.append(row)
    if not matching:
        return StallAssessment(False, 0, None)
    newest = matching[-1]
    age = int((now - _recorded_at(newest)).total_seconds())
    return StallAssessment(
        stalled=len(matching) >= limit or age >= max_age_seconds,
        count=len(matching),
        age_seconds=max(age, 0),
        latest_receipt_ref=str(newest.get("receipt_id") or ""),
    )


EVIDENCE_ROLES = {
    "qa": "INDEPENDENT_QA",
    "release": "RELEASE_VERIFICATION",
    "production": "RELEASE_VERIFICATION",
}


def published_source(
    receipts: Sequence[Mapping[str, Any]], kind: str,
) -> tuple[dict[str, Any], Mapping[str, Any]] | None:
    """The newest ``kind`` block and the row that published it under its role.

    A block only counts for the role that owns it, so a diagnostic receipt can
    never be read as an approval, and absence stays absence. Producer, consumer
    and delivery resume share this one rule instead of three that could drift.
    """
    found: tuple[dict[str, Any], Mapping[str, Any]] | None = None
    for row in latest_ledger_receipts(receipts):
        meta = _row_meta(row) or {}
        block = meta.get("amrt_evidence")
        if not isinstance(block, Mapping):
            continue
        value = block.get(kind)
        if (isinstance(value, Mapping)
                and meta.get("amrt_role") == EVIDENCE_ROLES.get(kind)):
            found = (dict(value), row)
    return found


def published_evidence(receipts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The newest ``amrt_evidence`` block per kind, published under its own role."""
    published: dict[str, Any] = {}
    for kind in EVIDENCE_ROLES:
        source = published_source(receipts, kind)
        published[kind] = None if source is None else source[0]
    return published


def cycle_evidence_from_ledger(
    *,
    incident_id: str,
    now: datetime,
    issue: Mapping[str, Any],
    manifest_entry: Mapping[str, Any] | None,
    lease: Mapping[str, Any] | None,
    receipts: Sequence[Mapping[str, Any]],
    branch: Mapping[str, Any] | None = None,
    pr: Mapping[str, Any] | None = None,
    implementation_actor: str = "",
    stage_evidence_hold: str = "",
) -> dict[str, Any]:
    """Assemble loop evidence from rows that explicitly publish it.

    Evidence is never *inferred* from the existence of a row: a QA or Release
    producer must publish an ``amrt_evidence`` block under its own role. That
    keeps a diagnostic receipt from being mistaken for an approval, and it lets
    any later process rebuild the exact state the previous one saw.
    """
    published = published_evidence(receipts)
    return {
        "incident_id": incident_id,
        "now": now,
        "issue": issue,
        "manifest_entry": manifest_entry,
        "lease": lease,
        "branch": branch,
        "pr": pr,
        "implementation_actor": implementation_actor,
        # Set only when a bound repair target's stage evidence could not be
        # read. The loop turns this into a hold, never into an adoption.
        "stage_evidence_hold": stage_evidence_hold,
        # Governed routing metadata, not an evidence claim: the admitted
        # manifest row supplies the change class for the closure conjunction.
        "change_class": (
            str(manifest_entry.get("change_class") or "")
            if isinstance(manifest_entry, Mapping) else ""
        ),
        "receipts": list(receipts),
        **published,
    }


def _repair_hints(blockers: Sequence[str]) -> tuple[str, ...]:
    """Operating instruction per blocker; an unknown blocker stays actionable."""
    return tuple(
        _REPAIR_MAP.get(blocker, "obtain durable evidence for " + blocker)
        for blocker in blockers
    )


def production_proof(evidence: Mapping[str, Any]) -> ProductionProof:
    """Judge the closure conjunction and name the exact missing live reads."""
    production = evidence.get("production")
    receipt: dict[str, Any] = dict(production) if isinstance(production, Mapping) else {}
    receipt["incident_id"] = str(evidence.get("incident_id") or "")
    if evidence.get("implementation_actor") is not None:
        receipt.setdefault("implementation_actor", evidence.get("implementation_actor"))
    if evidence.get("change_class") is not None:
        receipt.setdefault("change_class", evidence.get("change_class"))
    if evidence.get("root_cause_ref") is not None:
        receipt.setdefault("root_cause_evidence", evidence.get("root_cause_ref"))

    # Independent QA and Release evidence outranks a candidate closure receipt:
    # a production block cannot assert an approval its own QA verdict denies.
    unbound: list[str] = []
    qa = evidence.get("qa")
    if isinstance(qa, Mapping):
        receipt["qa_actor"] = qa.get("actor")
        receipt["independent_qa_approved"] = (
            qa.get("decision") == "PASS"
            and qa.get("negative_regression_pass") is True
        )
        if not _ref(qa.get("receipt_ref")):
            unbound.append("QA_RECEIPT_NOT_DURABLE")
    else:
        # A candidate closure receipt can never supply its own QA approval.
        receipt["independent_qa_approved"] = False
        unbound.append("INDEPENDENT_QA_RECEIPT_MISSING")
    release = evidence.get("release")
    if isinstance(release, Mapping):
        receipt["release_authorized"] = release.get("authorized") is True
        receipt["release_receipt_ref"] = release.get("receipt_ref")
        receipt["authorized_merge_sha"] = release.get("merge_sha")
        if not _ref(release.get("receipt_ref")):
            unbound.append("RELEASE_RECEIPT_NOT_DURABLE")
        if release.get("authorized") is not True or not _sha(release.get("merge_sha")):
            receipt["release_authorized"] = False
            unbound.append("AUTHORIZED_RELEASE_EVIDENCE_MISSING")
    else:
        # Release authority is never a candidate receipt's own assertion.
        receipt["release_authorized"] = False
        unbound.append("AUTHORIZED_RELEASE_EVIDENCE_MISSING")

    # Governance invariants are not caller options.
    receipt["can_execute"] = False
    receipt["terminal_authority"] = TERMINAL_AUTHORITY

    # The exact SHA chain must start at the head independent QA signed. A
    # candidate receipt that verifies one commit and closes another is blocked
    # even though every individual SHA is internally consistent.
    qa_head = qa.get("head_sha") if isinstance(qa, Mapping) else None
    if _sha(qa_head):
        for key in ("reviewed_head_sha", "ci_sha", "review_sha"):
            observed = receipt.get(key)
            if observed is not None and str(observed) != str(qa_head):
                unbound.append("AMRT_QA_HEAD_NOT_BOUND_TO_CLOSURE")
                break

    proof = closure_gate(receipt)
    blockers = _dedupe(list(proof.blockers) + unbound)
    return ProductionProof(
        status="FIXED_AND_VERIFIED" if not blockers else "BLOCKED_WITH_EXACT_REASON",
        blockers=blockers,
        verification_plan=_dedupe(_repair_hints(blockers)),
        receipt=receipt,
    )


def _owner_select(
    incident: str, owner: str, reason: str, numbers: Sequence[int],
) -> CycleDecision:
    """Hold for the accountable owner to choose; the worker never picks."""
    return _cycle(
        incident, "ADMIT", "BLOCKER_SENTINEL", "SELECT_EXISTING_SOURCE_PR", owner,
        (reason, "OPEN_SOURCE_PR_COUNT:%d" % len(numbers)),
        evidence_refs=tuple("pr:%d" % number for number in numbers[:25]),
        requires_owner_action=True,
    )


def next_cycle(evidence: Mapping[str, Any]) -> CycleDecision:
    """Return exactly one governed next action for this incident.

    Precedence is deliberate: terminal truth, then admission, then writer
    authority, then delivery, then independent QA, then release, then live
    production proof. A later stage can never be reached while an earlier one
    is unproven.
    """
    incident = str(evidence.get("incident_id") or "").strip()
    if not incident:
        raise ValueError("AMRT_INCIDENT_ID_MISSING")
    now = _aware(evidence.get("now"), "AMRT_NOW_INVALID")

    issue = evidence.get("issue")
    if not isinstance(issue, Mapping):
        raise ValueError("AMRT_ISSUE_EVIDENCE_MISSING")
    receipts = evidence.get("receipts") or ()
    if not isinstance(receipts, Sequence) or isinstance(receipts, (str, bytes)):
        raise ValueError("AMRT_LEDGER_EVIDENCE_INVALID")

    if issue.get("state") != "open" or issue.get("pull_request") is not None:
        return _cycle(
            incident, "CLOSED", "RELEASE_VERIFICATION",
            "NONE_TERMINAL", "INDEPENDENT_VERIFICATION",
            ("AMRT_INCIDENT_NOT_OPEN",),
        )

    admitted = admission(evidence.get("manifest_entry"), issue, incident_id=incident)
    if not admitted.admitted:
        owner = admitted.accountable_owner or "ACCOUNTABLE_OWNER"
        return _cycle(
            incident, "ADMIT", "BLOCKER_SENTINEL", "REPAIR_ADMISSION", owner,
            admitted.reasons,
            required_evidence=admitted.required_fields,
            requires_owner_action=True,
        )

    # ---- investigation ----------------------------------------------------
    typed_failure = str(evidence.get("typed_failure") or "").strip()
    if typed_failure:
        root = investigate_root_cause({
            "incident_id": incident,
            "reproduction_ref": evidence.get("reproduction_ref"),
            "root_cause_ref": evidence.get("root_cause_ref"),
            "typed_failure": typed_failure,
        })
        if root.state != "ROUTED":
            return _cycle(
                incident, "INVESTIGATE", "ROOT_CAUSE_INVESTIGATOR",
                "COMPLETE_REPRODUCTION", root.next_owner, root.reasons,
            )

    # ---- unread stage evidence --------------------------------------------
    # A bound repair target whose exact head, required checks or review decision
    # could not be read is a hold, never an adoption. Falling through to
    # ADOPT_EXISTING_SOURCE_PR here would let an unread (or red) CI state
    # authorize a repair, which is the leap this loop exists to prevent.
    hold = str(evidence.get("stage_evidence_hold") or "").strip()
    if hold:
        if not HOLD_CODE.fullmatch(hold):
            raise ValueError("AMRT_EVIDENCE_HOLD_CODE_INVALID")
        return _cycle(
            incident, "REGRESSION", "CODE_CI_ENGINEER",
            "COLLECT_STAGE_EVIDENCE", "CODE_CI_ENGINEER",
            (hold, "AMRT_BOUND_TARGET_EVIDENCE_UNREAD"),
            evidence_refs=tuple(
                "pr:%d" % number
                for number in _pr_numbers(evidence.get("source_pr_numbers"))[:25]
            ),
            required_evidence=(
                "exact_head_required_checks", "independent_review_decision",
            ),
        )

    branch = evidence.get("branch") if isinstance(evidence.get("branch"), Mapping) else {}
    pull = evidence.get("pr") if isinstance(evidence.get("pr"), Mapping) else {}
    head = str(branch.get("head_sha") or pull.get("head_sha") or "").strip()
    implementer = str(evidence.get("implementation_actor") or "").strip()

    # ---- writer admission -------------------------------------------------
    if not head:
        # A source PR already bound to the incident is the delivery vehicle;
        # promoting a fresh writer would duplicate it. With several open
        # candidates only the accountable owner may choose, because any
        # automatic pick would silently discard the others' evidence.
        numbers = _pr_numbers(evidence.get("source_pr_numbers"))
        bindable_raw = evidence.get("bindable_source_prs")
        bindable = None if bindable_raw is None else _pr_numbers(bindable_raw)
        if numbers and bindable is not None and not bindable:
            # Every open PR for this incident is one this worker may not repair
            # (owner-authored, draft, or touching a governance trust root). Say
            # so instead of announcing an adoption that would immediately hold.
            return _owner_select(
                incident, admitted.accountable_owner,
                "AMRT_OPEN_SOURCE_PRS_NOT_REPAIRABLE", numbers,
            )
        targets = numbers if bindable is None else bindable
        if len(targets) == 1:
            # The worker re-resolves this PR from the same read-only inventory
            # and binds it through its existing repair_pr input, so the repair
            # runs on the original branch, not a duplicate.
            return _cycle(
                incident, "REPAIR", "CODE_CI_ENGINEER",
                "ADOPT_EXISTING_SOURCE_PR", "CODE_CI_ENGINEER",
                ("AMRT_SINGLE_SOURCE_PR_BINDS_EXISTING_REPAIR_TARGET",),
                evidence_refs=("pr:%d" % targets[0],),
            )
        if targets:
            return _owner_select(
                incident, admitted.accountable_owner,
                "AMRT_MULTIPLE_OPEN_SOURCE_PRS_REQUIRE_BINDING", targets,
            )
        claim = writer_claim(
            evidence.get("lease"),
            incident_id=incident,
            now=now,
            duplicate_writer=evidence.get("duplicate_writer") is True,
        )
        if not claim.admitted:
            if "AMRT_DUPLICATE_ACTIVE_WRITER" in claim.reasons:
                action = "AWAIT_LEASE_RELEASE"
            elif "AMRT_LEASE_EXPIRED_ATOMIC_RECLAIM_REQUIRED" in claim.reasons:
                action = "REQUEST_ATOMIC_RECLAIM"
            else:
                action = "REPAIR_WRITER_IDENTITY"
            return _cycle(
                incident, "REPAIR", "CODE_CI_ENGINEER", action,
                claim.next_owner, claim.reasons,
            )
        return _cycle(
            incident, "REPAIR", "CODE_CI_ENGINEER",
            "DISPATCH_IMPLEMENTATION", "CODE_CI_ENGINEER",
            ("AUTHORIZED_WRITER_OWNS_EXISTING_LEASE",),
            evidence_refs=(claim.worker_id,),
        )

    if not _sha(head):
        return _cycle(
            incident, "REPAIR", "CODE_CI_ENGINEER",
            "REPAIR_EXACT_HEAD_IDENTITY", "CODE_CI_ENGINEER",
            ("AMRT_EXACT_HEAD_SHA_INVALID",),
        )

    if branch.get("base_is_current") is False:
        return _cycle(
            incident, "REPAIR", "CODE_CI_ENGINEER",
            "REFRESH_STALE_BRANCH", "CODE_CI_ENGINEER",
            ("AMRT_BRANCH_BEHIND_PROTECTED_BASE",),
            evidence_refs=(head,),
        )

    if not pull:
        return _cycle(
            incident, "REPAIR", "CODE_CI_ENGINEER",
            "OPEN_EXACT_HEAD_PULL_REQUEST", "CODE_CI_ENGINEER",
            ("AMRT_EXACT_HEAD_NOT_IN_REVIEW",),
            evidence_refs=(head,),
        )

    pr_head = str(pull.get("head_sha") or "").strip()
    if pr_head != head:
        return _cycle(
            incident, "REPAIR", "CODE_CI_ENGINEER",
            "RESYNC_BRANCH_EVIDENCE", "CODE_CI_ENGINEER",
            ("AMRT_PR_HEAD_DIVERGED_FROM_OBSERVED_HEAD",),
            evidence_refs=(head, pr_head),
        )

    pr_state = str(pull.get("state") or "").lower()
    if pr_state not in ("open", "merged"):
        return _cycle(
            incident, "REPAIR", "CODE_CI_ENGINEER",
            "OPEN_EXACT_HEAD_PULL_REQUEST", "CODE_CI_ENGINEER",
            ("AMRT_PULL_REQUEST_CLOSED_UNMERGED",),
            evidence_refs=(head,),
        )

    ci_state = str(pull.get("ci_state") or "").lower()
    if not ci_state:
        # Exact-head checks were never read. Do not guess PASS, and do not emit
        # a blocker that no evidence can clear: name the missing sources.
        return _cycle(
            incident, "REGRESSION", "CODE_CI_ENGINEER",
            "COLLECT_STAGE_EVIDENCE", "CODE_CI_ENGINEER",
            ("AMRT_STAGE_EVIDENCE_UNREAD",),
            evidence_refs=(head,),
            required_evidence=("exact_head_required_checks", "independent_review_decision"),
        )
    if ci_state in ("pending", "queued", "in_progress"):
        return _cycle(
            incident, "REGRESSION", "CODE_CI_ENGINEER",
            "AWAIT_EXACT_HEAD_CI", "CODE_CI_ENGINEER",
            ("AMRT_REQUIRED_CHECKS_PENDING",),
            evidence_refs=(head,),
        )
    if ci_state in ("failure", "error", "timed_out", "cancelled"):
        return _cycle(
            incident, "REPAIR", "CODE_CI_ENGINEER",
            "REPAIR_CI_FAILURE", "CODE_CI_ENGINEER",
            ("AMRT_REQUIRED_CHECKS_FAILED",),
            evidence_refs=(head,),
        )

    review_decision = str(pull.get("review_decision") or "").upper()
    if review_decision == "CHANGES_REQUESTED":
        return _cycle(
            incident, "REPAIR", "CODE_CI_ENGINEER",
            "REWORK_EXACT_HEAD", "CODE_CI_ENGINEER",
            ("AMRT_REVIEW_REQUESTED_CHANGES",),
            evidence_refs=(head,),
        )

    # ---- independent review ----------------------------------------------
    qa = evidence.get("qa") if isinstance(evidence.get("qa"), Mapping) else None
    if qa is None:
        return _cycle(
            incident, "REVIEW", "INDEPENDENT_QA",
            "REQUEST_INDEPENDENT_QA", "INDEPENDENT_QA",
            ("AMRT_INDEPENDENT_QA_NOT_YET_SIGNED",),
            evidence_refs=(head,),
        )
    qa_head = str(qa.get("head_sha") or "").strip()
    qa_actor = str(qa.get("actor") or "").strip()
    if qa_head != head:
        return _cycle(
            incident, "REVIEW", "INDEPENDENT_QA",
            "REQUEST_EXACT_HEAD_QA_REPLAY", "INDEPENDENT_QA",
            ("AMRT_QA_HEAD_MISMATCH", "REVIEWED:" + qa_head, "CURRENT:" + head),
            evidence_refs=(head,),
        )
    if not qa_actor or not implementer or qa_actor == implementer:
        return _cycle(
            incident, "REVIEW", "INDEPENDENT_QA",
            "REQUEST_INDEPENDENT_QA", "INDEPENDENT_QA",
            ("AMRT_SELF_REVIEW_FORBIDDEN",),
            evidence_refs=(head,),
        )
    qa_decision = str(qa.get("decision") or "").upper()
    if qa_decision == "REJECT":
        return _cycle(
            incident, "REPAIR", "CODE_CI_ENGINEER",
            "REWORK_EXACT_HEAD", "CODE_CI_ENGINEER",
            ("AMRT_INDEPENDENT_QA_REJECTED",),
            evidence_refs=(head,),
        )
    if qa_decision == "HOLD":
        # A HOLD is not a production-evidence gap; it returns to QA.
        return _cycle(
            incident, "REVIEW", "INDEPENDENT_QA",
            "REQUEST_EXACT_HEAD_QA_REPLAY", "INDEPENDENT_QA",
            ("AMRT_INDEPENDENT_QA_HELD",),
            evidence_refs=(head,),
        )
    if qa.get("negative_regression_pass") is not True:
        return _cycle(
            incident, "REVIEW", "INDEPENDENT_QA",
            "COMPLETE_NEGATIVE_REGRESSION", "INDEPENDENT_QA",
            ("AMRT_NEGATIVE_REGRESSION_UNPROVEN",),
            evidence_refs=(head,),
        )
    # Delegate the durable-receipt and actor rules to the canonical lane so
    # this orchestrator cannot drift from the gate it claims to preserve.
    qa_receipt = independent_qa(
        {
            "incident_id": incident,
            "implementation_actor": implementer,
            "head_sha": head,
        },
        qa,
    )
    if qa_receipt.state != "ROUTED":
        return _cycle(
            incident, "REVIEW", "INDEPENDENT_QA",
            "REQUEST_INDEPENDENT_QA", qa_receipt.next_owner,
            qa_receipt.reasons, evidence_refs=(head,),
        )

    # ---- authorized release ----------------------------------------------
    release = evidence.get("release") if isinstance(evidence.get("release"), Mapping) else None
    merge_sha = str((release or {}).get("merge_sha") or "").strip()
    if release is None or release.get("authorized") is not True or not _sha(merge_sha):
        return _cycle(
            incident, "RELEASE", "RELEASE_VERIFICATION",
            "AWAIT_AUTHORIZED_RELEASE", "RELEASE_AUTHORITY",
            ("AMRT_AUTHORIZED_RELEASE_EVIDENCE_MISSING",),
            evidence_refs=(head,),
        )

    # ---- live production proof -------------------------------------------
    proof = production_proof({**dict(evidence), "qa": qa, "release": release})
    verified = release_verification(
        {"incident_id": incident},
        production_receipt=proof.receipt,
        qa_receipt=qa_receipt,
    )
    # One verdict. The lane's status and this module's own blockers are both
    # required: a closure may not be reached on a verified lane alone while a
    # head-binding or durable-evidence blocker is outstanding.
    blockers = _dedupe(list(verified.reasons) + list(proof.blockers))
    if verified.state == "FIXED_AND_VERIFIED" and not blockers:
        return _cycle(
            incident, "CLOSURE", "RELEASE_VERIFICATION",
            "CLOSE_WITH_INDEPENDENT_PROOF", "INDEPENDENT_VERIFICATION",
            ("AMRT_COMPLETE_PRODUCTION_PROOF_CONJUNCTION",),
            evidence_refs=(head, merge_sha),
        )
    return _cycle(
        incident, "PRODUCTION_VERIFY", "RELEASE_VERIFICATION",
        "COMPLETE_PRODUCTION_PROOF", verified.next_owner, blockers,
        evidence_refs=(head, merge_sha),
        required_evidence=_dedupe(_repair_hints(blockers)),
    )


def bounded_cycle(evidence: Mapping[str, Any]) -> CycleDecision:
    """``next_cycle`` with a stall bound: no blocker may repeat forever.

    Escalation is a request for an accountable owner decision. It never
    approves, merges or deploys anything, and it never relaxes the gate that
    produced the blocker.
    """
    decision = next_cycle(evidence)
    if decision.stage in TERMINAL_STAGES or decision.action in (
        "CLOSE_WITH_INDEPENDENT_PROOF", "REPAIR_ADMISSION", "ESCALATE_OWNER_TRIAGE",
    ):
        return decision

    now = _aware(evidence.get("now"), "AMRT_NOW_INVALID")
    reason = decision.reasons[0] if decision.reasons else decision.action
    receipts = evidence.get("receipts") or ()
    branch = evidence.get("branch")
    head_sha = (
        str(branch.get("head_sha") or "").strip()
        if isinstance(branch, Mapping) else ""
    )
    stall = stall_assessment(
        receipts,
        role=decision.role,
        reason=reason,
        now=now,
        head_sha=head_sha or None,
    )
    if not stall.stalled:
        return decision

    entry = evidence.get("manifest_entry")
    owner = ""
    if isinstance(entry, Mapping):
        owner = str(entry.get("amrt_accountable_owner") or "").strip()
    return _cycle(
        decision.incident_id,
        decision.stage,
        decision.role,
        "ESCALATE_OWNER_TRIAGE",
        owner or "ACCOUNTABLE_OWNER",
        (reason, "AMRT_STALL_ESCALATED"),
        evidence_refs=decision.evidence_refs + (stall.latest_receipt_ref,),
        requires_owner_action=True,
        stall_count=stall.count,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compute one governed AMRT next action from durable evidence",
    )
    parser.add_argument("--evidence", required=True)
    args = parser.parse_args(argv)
    try:
        payload = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
        if not isinstance(payload, Mapping):
            raise ValueError("AMRT_EVIDENCE_NOT_OBJECT")
        decision = bounded_cycle(payload)
    except (OSError, ValueError, TypeError):
        print("AMRT_CYCLE_INVALID", file=sys.stderr)
        return 2
    print(json.dumps(decision.as_dict(), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
