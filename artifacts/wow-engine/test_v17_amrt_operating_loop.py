"""AMRT operating loop: admission, durable continuation, stall bounds, closure.

The central case is ``test_unattended_cycle_walks_an_incident_to_independent_
closure``: one incident is advanced from un-admitted to independently verified
production closure using only evidence, never in-memory authority. It is
parametrized over two incidents so a second, unattended cycle must succeed with
its own identity and lease and no shared state.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from v17.amrt_closure_gate import TEAM
from v17.amrt_operating_loop import (
    ADMISSION_FIELDS,
    bounded_cycle,
    cycle_evidence_from_ledger,
    latest_ledger_receipts,
    ledger_role_receipt,
    next_cycle,
    production_proof,
    stall_assessment,
    writer_claim,
)
from v17.amrt_operational_lanes import release_verification
from v17.engineering_dispatch_queue import _validate_manifest

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "artifacts/wow-engine/v17/engineering_dispatch_manifest.json"
OWNER = "gregoryharper84-ship-it"
NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
EXPIRES = (NOW + timedelta(hours=1)).isoformat()
HEAD = "a" * 40
MERGE = "c" * 40
FULL_PRODUCTION_KEYS = (
    "focused_tests_pass", "regression_tests_pass", "ci_green",
    "security_authorized", "independent_review_approved",
    "independent_qa_approved", "release_authorized",
    "production_db_identity_verified", "action_acceptance_pass",
    "persistence_readback_pass", "reconciliation_pass",
    "terminal_states_concordant",
)


def entry(**overrides):
    row = {
        "issue_number": 1021,
        "severity": "P0",
        "priority_rank": 1,
        "execution_lane": "RAPID",
        "rapid_stream": "AUTONOMY_RESTORE",
        "lease_group": "P0_ENGINEERING_AUTONOMY",
        "conflict_keys": ["ENGINEERING_AUTONOMY", "WORKER_ADMISSION"],
        "amrt_owned": True,
        "change_class": "B",
        "can_execute": False,
        "amrt_accountable_owner": OWNER,
    }
    row.update(overrides)
    return row


def issue(**overrides):
    row = {
        "number": 1021,
        "state": "open",
        "assignees": [{"login": OWNER}, {"login": "Copilot"}],
    }
    row.update(overrides)
    return row


def lease(**overrides):
    row = {
        "work_item_id": "1021",
        "worker_id": "github-actions:9001:1",
        "lease_epoch": 4,
        "expires_at": EXPIRES,
        "authority": "EXISTING_AUTHENTICATED_ENGINEERING_WORKER",
    }
    row.update(overrides)
    return row


def evidence(**overrides):
    base = {
        "incident_id": "1021",
        "now": NOW,
        "issue": issue(),
        "manifest_entry": entry(),
        "lease": lease(),
        "branch": None,
        "pr": None,
        "qa": None,
        "release": None,
        "production": None,
        "implementation_actor": "wow-engineering[bot]",
        "change_class": "B",
        "root_cause_ref": "github:1021#reproduction",
        "receipts": [],
    }
    base.update(overrides)
    return base


def green_pr(**overrides):
    row = {
        "number": 2127,
        "state": "open",
        "head_sha": HEAD,
        "ci_state": "success",
        "review_decision": "APPROVED",
    }
    row.update(overrides)
    return row


def passing_qa(**overrides):
    row = {
        "actor": "independent-qa-agent",
        "head_sha": HEAD,
        "decision": "PASS",
        "negative_regression_pass": True,
        "receipt_ref": "qa:exact-head",
    }
    row.update(overrides)
    return row


def authorized_release(**overrides):
    row = {
        "actor": "release-authority",
        "authorized": True,
        "merge_sha": MERGE,
        "receipt_ref": "release:authorized",
    }
    row.update(overrides)
    return row


def complete_production(**overrides):
    row = {key: True for key in FULL_PRODUCTION_KEYS}
    row.update({
        "reviewed_head_sha": HEAD,
        "ci_sha": HEAD,
        "review_sha": HEAD,
        "authorized_merge_sha": MERGE,
        "deployed_sha": MERGE,
        "action_sha": MERGE,
        "action_run_id": "run-42",
        "persistence_run_id": "run-42",
        "reconciliation_run_id": "run-42",
        "review_actor": "independent-reviewer",
        "qa_actor": "independent-qa-agent",
        "root_cause_evidence": "github:1021#reproduction",
        "release_receipt_ref": "release:authorized",
    })
    row.update(overrides)
    return row


# --------------------------------------------------------------------------
# Admission: a missing or partial manifest row is repairable, never invisible
# --------------------------------------------------------------------------

def test_missing_manifest_entry_is_a_repairable_admission_gap():
    decision = next_cycle(evidence(manifest_entry=None))
    assert decision.stage == "ADMIT"
    assert decision.role == "BLOCKER_SENTINEL"
    assert decision.action == "REPAIR_ADMISSION"
    assert decision.reasons == ("AMRT_MANIFEST_ADMISSION_MISSING",)
    assert decision.required_evidence == ADMISSION_FIELDS
    assert decision.requires_owner_action is True
    assert decision.can_execute is False


def test_partial_manifest_entry_names_every_blocked_field():
    decision = next_cycle(evidence(manifest_entry=entry(
        amrt_owned=False, severity="P1", change_class="C",
        amrt_accountable_owner="", can_execute=True,
    )))
    assert decision.action == "REPAIR_ADMISSION"
    for code in (
        "AMRT_OWNERSHIP_NOT_DECLARED",
        "AMRT_SEVERITY_NOT_P0",
        "AMRT_CHANGE_CLASS_NOT_ADMITTED",
        "AMRT_ACCOUNTABLE_OWNER_MISSING",
        "AMRT_EXECUTION_INVARIANT_INVALID",
    ):
        assert code in decision.reasons


def test_unassigned_accountable_owner_is_not_silently_admitted():
    decision = next_cycle(evidence(issue=issue(assignees=[{"login": "Copilot"}])))
    assert decision.action == "REPAIR_ADMISSION"
    assert "AMRT_ACCOUNTABLE_OWNER_NOT_ASSIGNED" in decision.reasons


def test_closed_incident_has_no_next_action():
    decision = next_cycle(evidence(issue=issue(state="closed")))
    assert decision.stage == "CLOSED"
    assert decision.action == "NONE_TERMINAL"
    assert decision.can_execute is False


# --------------------------------------------------------------------------
# Writer admission: refuse precisely, never self-acquire a lease
# --------------------------------------------------------------------------

def test_missing_lease_is_refused_with_conductor_ownership():
    decision = next_cycle(evidence(lease=None))
    assert decision.action == "REPAIR_WRITER_IDENTITY"
    assert decision.next_owner == "ECOSYSTEM_CONDUCTOR"
    assert "AMRT_WRITER_LEASE_MISSING" in decision.reasons


def test_expired_lease_requests_atomic_reclaim_not_self_acquisition():
    decision = next_cycle(evidence(lease=lease(
        expires_at=(NOW - timedelta(minutes=1)).isoformat(),
    )))
    assert decision.action == "REQUEST_ATOMIC_RECLAIM"
    assert decision.next_owner == "ECOSYSTEM_CONDUCTOR"
    assert "AMRT_LEASE_EXPIRED_ATOMIC_RECLAIM_REQUIRED" in decision.reasons


def test_foreign_writer_authority_is_refused():
    decision = next_cycle(evidence(lease=lease(authority="SELF_ASSERTED")))
    assert "AMRT_WRITER_AUTHORITY_UNVERIFIED" in decision.reasons


def test_duplicate_active_writer_awaits_the_existing_lease():
    decision = next_cycle(evidence(duplicate_writer=True))
    assert decision.action == "AWAIT_LEASE_RELEASE"
    assert decision.next_owner == "ECOSYSTEM_CONDUCTOR"
    assert "AMRT_DUPLICATE_ACTIVE_WRITER" in decision.reasons


def test_claim_reports_the_verified_epoch_only():
    claim = writer_claim(lease(), incident_id="1021", now=NOW)
    assert claim.admitted is True
    assert claim.lease_epoch == 4
    assert claim.can_execute is False


def test_admitted_writer_is_the_only_path_to_implementation_dispatch():
    decision = next_cycle(evidence())
    assert decision.stage == "REPAIR"
    assert decision.action == "DISPATCH_IMPLEMENTATION"
    assert decision.next_owner == "CODE_CI_ENGINEER"
    assert decision.can_execute is False


# --------------------------------------------------------------------------
# Delivery: no invented CI PASS, no work on a stale branch
# --------------------------------------------------------------------------

def test_exact_head_without_review_is_an_explicit_delivery_step():
    decision = next_cycle(evidence(branch={"head_sha": HEAD}))
    assert decision.action == "OPEN_EXACT_HEAD_PULL_REQUEST"


def test_malformed_head_identity_is_not_repaired_blindly():
    decision = next_cycle(evidence(branch={"head_sha": "abc"}))
    assert decision.action == "REPAIR_EXACT_HEAD_IDENTITY"


def test_stale_branch_refreshes_before_any_review():
    decision = next_cycle(evidence(
        branch={"head_sha": HEAD, "base_is_current": False},
        pr=green_pr(),
    ))
    assert decision.action == "REFRESH_STALE_BRANCH"
    assert "AMRT_BRANCH_BEHIND_PROTECTED_BASE" in decision.reasons


def test_unread_checks_ask_for_evidence_instead_of_assuming_green():
    decision = next_cycle(evidence(
        branch={"head_sha": HEAD}, pr=green_pr(ci_state=None),
    ))
    assert decision.action == "COLLECT_STAGE_EVIDENCE"
    assert "exact_head_required_checks" in decision.required_evidence
    assert "independent_review_decision" in decision.required_evidence


def test_pending_checks_and_failures_stay_fail_closed():
    pending = next_cycle(evidence(
        branch={"head_sha": HEAD}, pr=green_pr(ci_state="pending"),
    ))
    assert pending.action == "AWAIT_EXACT_HEAD_CI"
    failed = next_cycle(evidence(
        branch={"head_sha": HEAD}, pr=green_pr(ci_state="failure"),
    ))
    assert failed.action == "REPAIR_CI_FAILURE"


def test_diverged_pr_head_must_be_resynced():
    decision = next_cycle(evidence(
        branch={"head_sha": HEAD}, pr=green_pr(head_sha="b" * 40),
    ))
    assert decision.action == "RESYNC_BRANCH_EVIDENCE"


def test_requested_changes_force_exact_head_rework():
    decision = next_cycle(evidence(
        branch={"head_sha": HEAD}, pr=green_pr(review_decision="CHANGES_REQUESTED"),
    ))
    assert decision.action == "REWORK_EXACT_HEAD"


# --------------------------------------------------------------------------
# Independent review: exact head, separate actor, negative regressions
# --------------------------------------------------------------------------

def reviewed(**overrides):
    return evidence(branch={"head_sha": HEAD}, pr=green_pr(), **overrides)


def test_review_is_requested_before_any_receipt_exists():
    decision = next_cycle(reviewed())
    assert decision.stage == "REVIEW"
    assert decision.action == "REQUEST_INDEPENDENT_QA"


def test_qa_at_a_different_head_requires_replay():
    decision = next_cycle(reviewed(qa=passing_qa(head_sha="d" * 40)))
    assert decision.action == "REQUEST_EXACT_HEAD_QA_REPLAY"
    assert "AMRT_QA_HEAD_MISMATCH" in decision.reasons


def test_implementer_cannot_review_its_own_head():
    decision = next_cycle(reviewed(qa=passing_qa(actor="wow-engineering[bot]")))
    assert decision.action == "REQUEST_INDEPENDENT_QA"
    assert "AMRT_SELF_REVIEW_FORBIDDEN" in decision.reasons


def test_qa_rejection_reworks_the_exact_head():
    decision = next_cycle(reviewed(qa=passing_qa(decision="REJECT")))
    assert decision.action == "REWORK_EXACT_HEAD"
    assert "AMRT_INDEPENDENT_QA_REJECTED" in decision.reasons


def test_negative_regression_is_a_separate_proof():
    decision = next_cycle(reviewed(qa=passing_qa(negative_regression_pass=False)))
    assert decision.action == "COMPLETE_NEGATIVE_REGRESSION"


# --------------------------------------------------------------------------
# Release + production proof
# --------------------------------------------------------------------------

def released(**overrides):
    return reviewed(qa=passing_qa(), **overrides)


def test_merge_is_never_self_authorized():
    decision = next_cycle(released())
    assert decision.stage == "RELEASE"
    assert decision.action == "AWAIT_AUTHORIZED_RELEASE"
    assert decision.next_owner == "RELEASE_AUTHORITY"
    assert decision.can_execute is False


def test_missing_production_evidence_names_the_exact_live_reads():
    decision = next_cycle(released(release=authorized_release(), production={}))
    assert decision.stage == "PRODUCTION_VERIFY"
    assert decision.action == "COMPLETE_PRODUCTION_PROOF"
    assert "invoke the user-facing Action and record its run id" in decision.required_evidence
    assert "read the persisted row for that exact run id" in decision.required_evidence
    assert "FRESH_OR_INVENTED" not in " ".join(decision.required_evidence)


def test_action_sha_must_equal_the_authorized_merge():
    decision = next_cycle(released(
        release=authorized_release(),
        production=complete_production(action_sha="e" * 40),
    ))
    assert decision.action == "COMPLETE_PRODUCTION_PROOF"
    assert "EXACT_SHA_MISMATCH" in decision.reasons


def test_actor_separation_is_enforced_at_closure():
    proof = production_proof(released(
        release=authorized_release(),
        production=complete_production(review_actor="wow-engineering[bot]"),
    ))
    assert proof.status != "FIXED_AND_VERIFIED"
    assert "INDEPENDENT_ACTOR_SEPARATION_UNPROVEN" in proof.blockers


def test_complete_evidence_is_closable_without_self_approval():
    closed = released(
        release=authorized_release(),
        production=complete_production(),
    )
    decision = next_cycle(closed)
    assert decision.stage == "CLOSURE"
    assert decision.action == "CLOSE_WITH_INDEPENDENT_PROOF"
    assert decision.next_owner == "INDEPENDENT_VERIFICATION"
    assert decision.can_execute is False
    # Both public verdicts agree in the safe direction for the same packet.
    assert production_proof(closed).blockers == ()


def test_single_open_source_pr_is_adopted_by_the_worker():
    decision = next_cycle(evidence(source_pr_numbers=[2845]))
    assert decision.action == "ADOPT_EXISTING_SOURCE_PR"
    assert decision.requires_owner_action is False
    assert decision.next_owner == "CODE_CI_ENGINEER"
    assert decision.evidence_refs == ("pr:2845",)
    assert "AMRT_SINGLE_SOURCE_PR_BINDS_EXISTING_REPAIR_TARGET" in decision.reasons


def test_unread_bound_target_evidence_is_a_hold_not_an_adoption():
    """An unread check/review state must never reach a dispatching action.

    Falling through to ADOPT_EXISTING_SOURCE_PR here would let fresh callers
    read an unread (or red) CI state as authorization to repair.
    """
    decision = next_cycle(evidence(
        source_pr_numbers=[2845], bindable_source_prs=[2845],
        stage_evidence_hold="AMRT_REPAIR_HEAD_SHA_INVALID",
    ))
    assert decision.action == "COLLECT_STAGE_EVIDENCE"
    assert decision.stage == "REGRESSION"
    assert decision.requires_owner_action is False
    assert decision.reasons[0] == "AMRT_REPAIR_HEAD_SHA_INVALID"
    assert "AMRT_BOUND_TARGET_EVIDENCE_UNREAD" in decision.reasons
    assert "exact_head_required_checks" in decision.required_evidence
    # The PR is named as the target whose evidence is missing, not as adopted.
    assert decision.evidence_refs == ("pr:2845",)


def test_an_evidence_hold_cannot_override_admission():
    decision = next_cycle(evidence(
        manifest_entry=entry(amrt_owned=False),
        source_pr_numbers=[2845], bindable_source_prs=[2845],
        stage_evidence_hold="AMRT_REPAIR_HEAD_SHA_INVALID",
    ))
    assert decision.action == "REPAIR_ADMISSION"
    assert "AMRT_OWNERSHIP_NOT_DECLARED" in decision.reasons


def test_an_untyped_evidence_hold_code_is_refused():
    with pytest.raises(ValueError, match="AMRT_EVIDENCE_HOLD_CODE_INVALID"):
        next_cycle(evidence(
            source_pr_numbers=[2845], bindable_source_prs=[2845],
            stage_evidence_hold="bash: python: command not found",
        ))


def test_a_repeated_evidence_hold_escalates_to_the_owner():
    rows = [
        {
            "receipt_id": f"r{index}",
            "recorded_at": (NOW - timedelta(minutes=5 * index)).isoformat(),
            "tests": [{
                "amrt_role": "CODE_CI_ENGINEER",
                "amrt_state": "HELD",
                "reason_codes": ["AMRT_REPAIR_HEAD_SHA_INVALID"],
            }],
        }
        for index in range(3)
    ]
    decision = bounded_cycle(evidence(
        source_pr_numbers=[2845], bindable_source_prs=[2845],
        stage_evidence_hold="AMRT_REPAIR_HEAD_SHA_INVALID",
        receipts=rows,
    ))
    assert decision.action == "ESCALATE_OWNER_TRIAGE"
    assert decision.requires_owner_action is True
    assert "AMRT_STALL_ESCALATED" in decision.reasons


def test_a_single_but_unrepairable_source_pr_is_not_announced_as_adopted():
    # The only App-authored PR for #1021 touches .github/workflows, which the
    # worker's repair-diff policy refuses. Do not claim an adoption it must hold.
    decision = next_cycle(evidence(source_pr_numbers=[2940], bindable_source_prs=[]))
    assert decision.action == "SELECT_EXISTING_SOURCE_PR"
    assert decision.requires_owner_action is True
    assert "AMRT_OPEN_SOURCE_PRS_NOT_REPAIRABLE" in decision.reasons


def test_one_bindable_pr_among_several_references_is_adopted():
    decision = next_cycle(evidence(
        source_pr_numbers=[2940, 2941, 2222], bindable_source_prs=[2940],
    ))
    assert decision.action == "ADOPT_EXISTING_SOURCE_PR"
    assert decision.evidence_refs == ("pr:2940",)


def test_several_bindable_prs_require_owner_selection():
    decision = next_cycle(evidence(
        source_pr_numbers=[2940, 2941], bindable_source_prs=[2940, 2941],
    ))
    assert decision.action == "SELECT_EXISTING_SOURCE_PR"
    assert decision.requires_owner_action is True


def test_many_open_source_prs_require_owner_selection():
    decision = next_cycle(evidence(source_pr_numbers=[2845, 2222, 2940]))
    assert decision.action == "SELECT_EXISTING_SOURCE_PR"
    assert decision.requires_owner_action is True
    assert decision.next_owner == OWNER
    assert "OPEN_SOURCE_PR_COUNT:3" in decision.reasons
    assert "pr:2845" in decision.evidence_refs


def test_typed_failure_without_reproduction_routes_to_investigation():
    decision = next_cycle(evidence(
        typed_failure="STAGE_PROOF_NOT_EMITTED",
        root_cause_ref="github:1021#root-cause",
    ))
    assert decision.stage == "INVESTIGATE"
    assert decision.action == "COMPLETE_REPRODUCTION"
    assert decision.next_owner == "ROOT_CAUSE_INVESTIGATOR"


def test_qa_without_a_durable_receipt_cannot_proceed():
    decision = next_cycle(reviewed(qa=passing_qa(receipt_ref=None)))
    assert decision.stage == "REVIEW"
    assert decision.action == "REQUEST_INDEPENDENT_QA"
    assert "QA_RECEIPT_NOT_DURABLE" in decision.reasons


def test_qa_hold_returns_to_independent_qa_not_production():
    decision = next_cycle(reviewed(qa=passing_qa(decision="HOLD")))
    assert decision.action == "REQUEST_EXACT_HEAD_QA_REPLAY"
    assert "AMRT_INDEPENDENT_QA_HELD" in decision.reasons


def test_release_requires_a_durable_receipt_not_just_a_boolean():
    decision = next_cycle(released(
        release=authorized_release(receipt_ref=None),
        production=complete_production(),
    ))
    assert decision.action == "COMPLETE_PRODUCTION_PROOF"
    assert "RELEASE_RECEIPT_NOT_DURABLE" in decision.reasons


def test_closure_cannot_verify_one_head_and_deploy_another():
    decision = next_cycle(released(
        release=authorized_release(),
        production=complete_production(reviewed_head_sha="e" * 40),
    ))
    assert decision.action == "COMPLETE_PRODUCTION_PROOF"
    assert "AMRT_QA_HEAD_NOT_BOUND_TO_CLOSURE" in decision.reasons


def test_closure_cannot_close_an_internally_consistent_but_unsigned_head():
    """Every chain SHA agrees, but none of them is the head QA signed."""
    other = "e" * 40
    decision = next_cycle(released(
        release=authorized_release(),
        production=complete_production(
            reviewed_head_sha=other, ci_sha=other, review_sha=other,
        ),
    ))
    assert decision.action == "COMPLETE_PRODUCTION_PROOF"
    assert "AMRT_QA_HEAD_NOT_BOUND_TO_CLOSURE" in decision.reasons


def test_production_proof_cannot_certify_without_release_evidence():
    base = {
        "incident_id": "1021",
        "implementation_actor": "wow-engineering[bot]",
        "change_class": "B",
        "root_cause_ref": "github:1021#reproduction",
        "production": complete_production(),
        "qa": passing_qa(),
    }
    absent = production_proof(base)
    assert absent.status != "FIXED_AND_VERIFIED"
    assert "AUTHORIZED_RELEASE_EVIDENCE_MISSING" in absent.blockers
    assert absent.receipt["release_authorized"] is False

    unsigned = production_proof({
        **base,
        "release": {"authorized": True, "merge_sha": MERGE},
    })
    assert unsigned.status != "FIXED_AND_VERIFIED"
    assert "RELEASE_RECEIPT_NOT_DURABLE" in unsigned.blockers


def test_production_proof_cannot_certify_without_qa_evidence():
    proof = production_proof({
        "incident_id": "1021",
        "implementation_actor": "wow-engineering[bot]",
        "change_class": "B",
        "root_cause_ref": "github:1021#reproduction",
        "release": authorized_release(),
        "production": complete_production(),
    })
    assert proof.status != "FIXED_AND_VERIFIED"
    assert "INDEPENDENT_QA_RECEIPT_MISSING" in proof.blockers
    assert proof.receipt["independent_qa_approved"] is False


def test_governance_flags_cannot_be_supplied_by_a_caller():
    proof = production_proof(released(
        release=authorized_release(),
        production=complete_production(can_execute=True, terminal_authority="SELF"),
    ))
    assert proof.receipt["can_execute"] is False
    assert proof.receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"


# --------------------------------------------------------------------------
# Durable continuation: persisted state replaces in-memory authority
# --------------------------------------------------------------------------

def ledger_row(*, role, state, reason="AMRT_INDEPENDENT_QA_NOT_YET_SIGNED",
               recorded_at=NOW, head_sha=HEAD, receipt_id="r-1"):
    return {
        "receipt_id": receipt_id,
        "recorded_at": recorded_at.isoformat(),
        "incident_id": "1021",
        "head_sha": head_sha,
        "tests": [{
            "amrt_role": role,
            "amrt_state": state,
            "next_owner": "RELEASE_VERIFICATION",
            "reason_codes": [reason],
            "evidence_refs": ["qa:exact-head"],
            "can_execute": False,
        }],
    }


def test_persisted_receipt_rebuilds_a_release_handoff_in_a_new_process():
    row = ledger_row(role="INDEPENDENT_QA", state="ROUTED")
    receipt = ledger_role_receipt(row)
    assert receipt.role == "INDEPENDENT_QA"
    assert receipt.state == "ROUTED"
    assert receipt.incident_id == "1021"
    assert receipt.evidence_refs == ("qa:exact-head",)

    verified = release_verification(
        {"incident_id": "1021"},
        production_receipt={
            **complete_production(), "incident_id": "1021",
            "implementation_actor": "wow-engineering[bot]",
            "change_class": "B", "root_cause_evidence": "github:1021#reproduction",
            "can_execute": False, "terminal_authority": "V17_TERMINAL_REDUCER",
        },
        qa_receipt=receipt,
    )
    assert verified.state == "FIXED_AND_VERIFIED"


def published_row(*, role, kind, block, recorded_at=NOW, receipt_id="p-1"):
    row = ledger_row(role=role, state="ROUTED", recorded_at=recorded_at,
                     receipt_id=receipt_id)
    row["tests"][0]["amrt_evidence"] = {kind: block}
    return row


def test_ledger_publishes_the_evidence_a_new_process_needs_to_close():
    rows = [
        published_row(role="INDEPENDENT_QA", kind="qa", block=passing_qa()),
        published_row(role="RELEASE_VERIFICATION", kind="release",
                      block=authorized_release(), receipt_id="p-2"),
        published_row(role="RELEASE_VERIFICATION", kind="production",
                      block=complete_production(), receipt_id="p-3"),
    ]
    assembled = cycle_evidence_from_ledger(
        incident_id="1021", now=NOW, issue=issue(), manifest_entry=entry(),
        lease=lease(), receipts=rows, branch={"head_sha": HEAD},
        pr=green_pr(), implementation_actor="wow-engineering[bot]",
    )
    assert assembled["qa"] == passing_qa()
    assert assembled["release"] == authorized_release()
    decision = bounded_cycle(assembled)
    assert decision.action == "CLOSE_WITH_INDEPENDENT_PROOF"


def test_evidence_published_under_the_wrong_role_is_ignored():
    rows = [published_row(role="CODE_CI_ENGINEER", kind="qa", block=passing_qa())]
    assembled = cycle_evidence_from_ledger(
        incident_id="1021", now=NOW, issue=issue(), manifest_entry=entry(),
        lease=lease(), receipts=rows,
    )
    assert assembled["qa"] is None


def test_absence_of_published_evidence_is_not_an_approval():
    assembled = cycle_evidence_from_ledger(
        incident_id="1021", now=NOW, issue=issue(), manifest_entry=entry(),
        lease=lease(), receipts=[ledger_row(role="INDEPENDENT_QA", state="HELD")],
    )
    assert assembled["qa"] is None
    assert assembled["release"] is None
    assert assembled["production"] is None


def test_non_amrt_receipts_are_ignored_and_malformed_ones_rejected():
    plain = {"receipt_id": "x", "recorded_at": NOW.isoformat(),
             "incident_id": "1021", "tests": [{"role": "conductor"}]}
    assert latest_ledger_receipts([plain]) == ()
    broken = ledger_row(role="NOT_A_ROLE", state="ROUTED")
    with pytest.raises(ValueError, match="AMRT_LEDGER_RECEIPT_INVALID"):
        ledger_role_receipt(broken)


# --------------------------------------------------------------------------
# Stall bound: an unchanged blocker cannot repeat forever
# --------------------------------------------------------------------------

def test_repeated_identical_blocker_escalates_to_the_accountable_owner():
    receipts = [
        ledger_row(role="INDEPENDENT_QA", state="HELD", receipt_id="r-%d" % index,
                   recorded_at=NOW - timedelta(minutes=10 * (3 - index)))
        for index in range(3)
    ]
    open_review = reviewed()
    open_review["receipts"] = receipts

    normal = next_cycle(open_review)
    assert normal.action == "REQUEST_INDEPENDENT_QA"

    bounded = bounded_cycle(open_review)
    assert bounded.action == "ESCALATE_OWNER_TRIAGE"
    assert bounded.next_owner == OWNER
    assert bounded.requires_owner_action is True
    assert bounded.stall_count == 3
    assert "AMRT_STALL_ESCALATED" in bounded.reasons
    assert bounded.can_execute is False


def test_stall_bound_never_blocks_independent_closure():
    closed = released(release=authorized_release(), production=complete_production())
    closed["receipts"] = [
        ledger_row(role="RELEASE_VERIFICATION", state="HELD",
                   reason="AMRT_COMPLETE_PRODUCTION_PROOF_CONJUNCTION")
        for _ in range(5)
    ]
    decision = bounded_cycle(closed)
    assert decision.action == "CLOSE_WITH_INDEPENDENT_PROOF"


def test_stall_assessment_ignores_a_changed_head():
    receipts = [ledger_row(role="INDEPENDENT_QA", state="HELD", head_sha="d" * 40)]
    assessment = stall_assessment(
        receipts, role="INDEPENDENT_QA",
        reason="AMRT_INDEPENDENT_QA_NOT_YET_SIGNED", now=NOW, head_sha=HEAD,
    )
    assert assessment.stalled is False


def test_stale_blocker_escalates_on_age_alone():
    old = ledger_row(role="INDEPENDENT_QA", state="HELD",
                     recorded_at=NOW - timedelta(hours=7))
    assessment = stall_assessment(
        [old], role="INDEPENDENT_QA",
        reason="AMRT_INDEPENDENT_QA_NOT_YET_SIGNED", now=NOW, head_sha=HEAD,
    )
    assert assessment.stalled is True
    assert assessment.count == 1
    assert assessment.age_seconds >= 6 * 3600


# --------------------------------------------------------------------------
# The acceptance test: two unattended cycles to independent closure
# --------------------------------------------------------------------------

@pytest.mark.parametrize("incident,sha,merge,epoch", [
    ("1021", "a" * 40, "c" * 40, 4),
    ("2136", "b" * 40, "d" * 40, 9),
])
def test_unattended_cycle_walks_an_incident_to_independent_closure(
    incident, sha, merge, epoch,
):
    """Detect -> admit -> dispatch -> deliver -> review -> release -> prove."""

    def step(**overrides):
        base = evidence(
            incident_id=incident,
            issue=issue(number=int(incident)),
            manifest_entry=entry(issue_number=int(incident)),
            lease=lease(work_item_id=incident, lease_epoch=epoch),
            implementation_actor="wow-engineering[bot]",
        )
        base.update(overrides)
        return bounded_cycle(base)

    assert step(manifest_entry=None).action == "REPAIR_ADMISSION"
    assert step(lease=None).action == "REPAIR_WRITER_IDENTITY"
    assert step().action == "DISPATCH_IMPLEMENTATION"
    assert step(branch={"head_sha": sha}).action == "OPEN_EXACT_HEAD_PULL_REQUEST"
    assert step(branch={"head_sha": sha},
                pr=green_pr(head_sha=sha, ci_state=None)).action == "COLLECT_STAGE_EVIDENCE"
    assert step(branch={"head_sha": sha},
                pr=green_pr(head_sha=sha, ci_state="pending")).action == "AWAIT_EXACT_HEAD_CI"
    assert step(branch={"head_sha": sha},
                pr=green_pr(head_sha=sha)).action == "REQUEST_INDEPENDENT_QA"
    assert step(branch={"head_sha": sha}, pr=green_pr(head_sha=sha),
                qa=passing_qa(head_sha=sha)).action == "AWAIT_AUTHORIZED_RELEASE"

    production_gap = step(
        branch={"head_sha": sha}, pr=green_pr(head_sha=sha),
        qa=passing_qa(head_sha=sha),
        release=authorized_release(merge_sha=merge),
        production={},
    )
    assert production_gap.action == "COMPLETE_PRODUCTION_PROOF"
    assert production_gap.required_evidence

    closed = step(
        branch={"head_sha": sha}, pr=green_pr(head_sha=sha),
        qa=passing_qa(head_sha=sha),
        release=authorized_release(merge_sha=merge),
        production=complete_production(
            reviewed_head_sha=sha, ci_sha=sha, review_sha=sha,
            authorized_merge_sha=merge, deployed_sha=merge, action_sha=merge,
        ),
    )
    assert closed.stage == "CLOSURE"
    assert closed.action == "CLOSE_WITH_INDEPENDENT_PROOF"
    assert closed.next_owner == "INDEPENDENT_VERIFICATION"
    assert closed.can_execute is False
    assert closed.incident_id == incident


# --------------------------------------------------------------------------
# Manifest admission for the autonomy and trust-root gateways
# --------------------------------------------------------------------------

def manifest():
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def manifest_order_rank(item):
    return ({"P0": 0, "P1": 1, "P2": 2, "P3": 3, "P4": 4}[item["severity"].upper()],
            int(item["priority_rank"]))


def test_manifest_is_valid_and_admits_the_gateway_incidents_first():
    payload = manifest()
    _validate_manifest(payload)
    ordered = sorted(payload["restoration"], key=manifest_order_rank)
    assert [row["issue_number"] for row in ordered[:2]] == [1021, 2136]
    for number, group in ((1021, "P0_ENGINEERING_AUTONOMY"), (2136, "P0_TRUST_ROOT")):
        row, = [item for item in payload["restoration"] if item["issue_number"] == number]
        assert row["amrt_owned"] is True
        assert row["can_execute"] is False
        assert row["severity"] == "P0"
        assert row["execution_lane"] == "RAPID"
        assert row["change_class"] == "B"
        assert row["lease_group"] == group
        assert row["amrt_accountable_owner"] == OWNER
        assert row["conflict_keys"]


def test_every_amrt_owned_row_has_an_accountable_owner_and_lease():
    for row in manifest()["restoration"]:
        if row.get("amrt_owned") is not True:
            continue
        assert row.get("amrt_accountable_owner"), row["issue_number"]
        assert str(row.get("lease_group", "")).startswith("P0_"), row["issue_number"]
        assert row.get("conflict_keys"), row["issue_number"]


def test_every_role_is_still_represented_in_the_operating_loop():
    assert len(TEAM) == 7


def test_registry_records_a_wired_but_unproven_operating_loop():
    spec = json.loads(
        (ROOT / "artifacts/wow-engine/v17/amrt_team_registry.json").read_text()
    )
    loop = spec["operating_loop"]
    assert loop["module"] == "v17.amrt_operating_loop"
    assert loop["status"] == "WIRED_INTO_EXISTING_PROTECTED_WORKER_PENDING_LIVE_RUN"
    assert loop["self_approval_forbidden"] is True
    assert loop["closure_authority"] == "INDEPENDENT_VERIFICATION"
    assert loop["admitted_gateway_incidents"] == [1021, 2136]
    assert loop["stall_limit"] >= 2
    assert "CLOSURE" in loop["stages"]
    # Status must not claim live proof; that is earned by a real run.
    assert spec["status"] == "SOURCE_CANDIDATE_NOT_DEPLOYED"
