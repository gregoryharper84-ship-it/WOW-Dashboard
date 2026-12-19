"""Fail-closed checks for the reconciled WOW V17 restoration ledger."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from v17 import restoration_ledger as ledger


def _doc():
    return ledger.load_ledger()


def _report(document=None):
    return ledger.reconcile_ledger(_doc() if document is None else document)


def _milestone(document, milestone_id):
    return next(row for row in document["milestones"] if row["milestone_id"] == milestone_id)


def _gate(document, gate_id):
    return next(
        gate
        for milestone in document["milestones"]
        for gate in milestone["gates"]
        if gate["gate_id"] == gate_id
    )


def test_frozen_ledger_reconciles_to_the_measured_status() -> None:
    document = _doc()
    assert document["ledger_version"] == ledger.LEDGER_VERSION
    assert ledger.ledger_digest(document) == ledger.EXPECTED_LEDGER_DIGEST
    assert ledger.verify_ledger_freeze(document) == ledger.EXPECTED_LEDGER_DIGEST

    report = ledger.build_ledger()
    assert report["can_execute"] is False
    assert report["dry_run_only"] is True
    assert report["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert report["overall_status"] == "WORKING_NOT_COMPLETE"
    assert report["restored"] is False
    assert report["completion_metric"] == "EQUAL_WEIGHT_MILESTONE_GATE_COMPLETION"
    assert report["completion_percentage"] == 30.8
    assert report["independently_verified_production_coverage_percentage"] == 0.0
    assert report["verified_route_count"] == 0
    assert report["inventory_route_count"] == 132
    assert report["gate_summary"] == {
        "verified": 10,
        "in_progress": 13,
        "blocked": 4,
        "total": 27,
    }
    assert report["scorecard_cross_check"]["engineering_restoration_progress_percentage"] == 3.97
    assert report["scorecard_cross_check"]["independently_verified_production_coverage_percentage"] == 0.0
    assert report["publication_readback"] == {
        "probability_publishable": False,
        "required_for_restored": True,
    }
    assert report["reported_owner_estimate"]["percentage"] == 69
    assert report["reported_owner_estimate"]["reconciled"] is False
    assert report["reported_owner_estimate"]["used_in_completion"] is False
    assert report["reported_owner_estimate"]["difference_from_completion_percentage_points"] == 38.2
    assert "FROZEN_SCORECARD_PRODUCTION_COVERAGE_INCOMPLETE" in report["overall_blockers"]
    assert "PRODUCTION_PUBLICATION_READBACK_INCOMPLETE" in report["overall_blockers"]
    assert "UNVERIFIED_RESTORATION_GATES" in report["overall_blockers"]

    assert [row["milestone_id"] for row in report["milestones"]] == list(ledger.MILESTONE_IDS)
    expected_completion = {
        "BACKEND": 50.0,
        "DATA": 33.3,
        "SPECIALISTS": 50.0,
        "SCORING": 0.0,
        "CERTIFICATION": 33.3,
        "PUBLICATION": 0.0,
        "GPT_INTEGRATION": 0.0,
        "RELIABILITY": 80.0,
    }
    assert {
        row["milestone_id"]: row["completion_percentage"] for row in report["milestones"]
    } == expected_completion
    assert {
        row["milestone_id"]: (row["verified_gates"], row["total_gates"])
        for row in report["milestones"]
    } == {
        "BACKEND": (2, 4),
        "DATA": (1, 3),
        "SPECIALISTS": (2, 4),
        "SCORING": (0, 3),
        "CERTIFICATION": (1, 3),
        "PUBLICATION": (0, 2),
        "GPT_INTEGRATION": (0, 3),
        "RELIABILITY": (4, 5),
    }


def test_every_milestone_has_owner_pr_sha_evidence_blocker_and_completion() -> None:
    report = _report()
    for milestone in report["milestones"]:
        assert milestone["owner"]
        assert 0.0 <= milestone["completion_percentage"] < 100.0
        if milestone["verified_gates"]:
            assert milestone["acceptance_evidence"]
        else:
            assert milestone["acceptance_evidence"] == []
        assert milestone["blockers"]
        assert milestone["pr_references"]
        assert milestone["work_items"]
        for reference in milestone["pr_references"]:
            assert reference["pr"] > 0
            assert len(reference["sha"]) == 40
        for gate in milestone["gates"]:
            assert gate["evidence_refs"] or gate["work_item_refs"]
    for item in report["work_items"]:
        assert len(item["sha"]) == 40
        if item["kind"] == "pull_request":
            assert len(item["head_sha"]) == 40
            if item["state"] == "merged":
                assert len(item["merge_sha"]) == 40
            else:
                assert item["merge_sha"] is None


def test_verified_gate_cannot_cite_an_open_or_draft_work_item() -> None:
    document = _doc()
    gate = _gate(document, "RELIABILITY_PROVIDER_ADMISSION_AND_QUOTA_REPAIRED")
    gate["work_item_refs"].append("pr:3260")
    with pytest.raises(ValueError, match="must name at least one blocker"):
        _report(document)

    document = _doc()
    gate = _gate(document, "RELIABILITY_PROVIDER_ADMISSION_AND_QUOTA_REPAIRED")
    gate["work_item_refs"].append("pr:3260")
    gate["blockers"] = ["OPEN_WORK_ITEM"]
    report = _report(document)
    resolved = next(
        gate
        for milestone in report["milestones"]
        for gate in milestone["gates"]
        if gate["gate_id"] == "RELIABILITY_PROVIDER_ADMISSION_AND_QUOTA_REPAIRED"
    )
    assert resolved["status"] == "IN_PROGRESS"
    assert resolved["credited"] is False


def test_gate_status_is_derived_and_cannot_be_declared() -> None:
    document = _doc()
    _gate(document, "BACKEND_V17_RUNTIME_LIVE")["status"] = "VERIFIED"
    with pytest.raises(ValueError, match="must not declare status"):
        _report(document)

    report = _report()
    for gate_id in (
        "BACKEND_WORKER_LIVE_AT_DEPLOYED_SHA",
        "GPT_MCP_CANDIDATE_SERVICE_LIVE",
    ):
        resolved = next(
            gate
            for milestone in report["milestones"]
            for gate in milestone["gates"]
            if gate["gate_id"] == gate_id
        )
        assert resolved["status"] == "IN_PROGRESS"
        assert resolved["credited"] is False
        assert resolved["derivation_detail"]["independent_evidence_refs"] == []


def test_verified_and_unverified_gate_blocker_rules() -> None:
    document = _doc()
    _gate(document, "BACKEND_V17_RUNTIME_LIVE")["blockers"] = ["STALE_BLOCKER"]
    with pytest.raises(ValueError, match="cannot carry blockers"):
        _report(document)

    document = _doc()
    _gate(document, "SCORING_TEAM_EVENT_RECEIPT_VERIFIED")["blockers"] = []
    with pytest.raises(ValueError, match="must name at least one blocker"):
        _report(document)


def test_verified_gate_needs_independent_evidence() -> None:
    document = _doc()
    gate = _gate(document, "BACKEND_V17_RUNTIME_LIVE")
    gate["evidence_refs"] = []
    gate["work_item_refs"] = []
    with pytest.raises(ValueError, match="must name at least one blocker"):
        _report(document)

    document = _doc()
    gate = _gate(document, "BACKEND_V17_RUNTIME_LIVE")
    gate["evidence_refs"] = ["owner_status_report_20261219"]
    gate["blockers"] = ["OWNER_REPORTED_ONLY"]
    report = _report(document)
    resolved = next(
        gate
        for milestone in report["milestones"]
        for gate in milestone["gates"]
        if gate["gate_id"] == "BACKEND_V17_RUNTIME_LIVE"
    )
    assert resolved["status"] == "IN_PROGRESS"
    assert resolved["credited"] is False


def test_owner_and_exact_sha_are_required() -> None:
    document = _doc()
    _milestone(document, "BACKEND")["owner"] = "   "
    with pytest.raises(ValueError, match="needs an owner"):
        _report(document)

    document = _doc()
    item = next(row for row in document["work_items"] if row["id"] == "pr:3259")
    item["head_sha"] = item["head_sha"][:12]
    with pytest.raises(ValueError, match="40-character lowercase hex SHA"):
        _report(document)

    document = _doc()
    item = next(row for row in document["work_items"] if row["id"] == "pr:3259")
    item["head_sha"] = item["head_sha"].upper()
    with pytest.raises(ValueError, match="40-character lowercase hex SHA"):
        _report(document)


def test_milestones_must_cover_the_declared_eight_once_each() -> None:
    document = _doc()
    document["milestones"].pop()
    with pytest.raises(ValueError, match="must cover exactly these eight ids"):
        _report(document)

    document = _doc()
    duplicate = copy.deepcopy(document["milestones"][0])
    duplicate["gates"] = copy.deepcopy(duplicate["gates"])
    for gate in duplicate["gates"]:
        gate["gate_id"] = gate["gate_id"] + "_COPY"
    document["milestones"].append(duplicate)
    with pytest.raises(ValueError, match="duplicate milestone id"):
        _report(document)

    document = _doc()
    document["milestones"][0]["milestone_id"] = "UNKNOWN"
    with pytest.raises(ValueError, match="unknown milestone id"):
        _report(document)

    document = _doc()
    _gate(document, "DATA_CERTIFIED_BASELINE_INPUTS_VERIFIED")["gate_id"] = "BACKEND_V17_RUNTIME_LIVE"
    with pytest.raises(ValueError, match="duplicate gate id"):
        _report(document)


def test_merged_open_and_deployment_work_item_consistency() -> None:
    document = _doc()
    item = next(row for row in document["work_items"] if row["id"] == "pr:3259")
    item["merge_sha"] = None
    with pytest.raises(ValueError, match="needs merge_sha"):
        _report(document)

    document = _doc()
    item = next(row for row in document["work_items"] if row["id"] == "pr:3259")
    item["draft"] = True
    with pytest.raises(ValueError, match="cannot be draft"):
        _report(document)

    document = _doc()
    item = next(row for row in document["work_items"] if row["id"] == "pr:3260")
    item["merge_sha"] = "1" * 40
    with pytest.raises(ValueError, match="cannot carry merge_sha"):
        _report(document)

    document = _doc()
    deployment = next(row for row in document["work_items"] if row["id"] == "deploy:render-backend-20261219")
    deployment["source_pr"] = 3260
    with pytest.raises(ValueError, match="source PR #3260 is not merged"):
        _report(document)

    document = _doc()
    deployment = next(row for row in document["work_items"] if row["id"] == "deploy:render-backend-20261219")
    deployment["deployed_sha"] = "2" * 40
    with pytest.raises(ValueError, match="does not equal source PR #3259 merge_sha"):
        _report(document)


def test_unknown_evidence_and_work_item_references_fail() -> None:
    document = _doc()
    _gate(document, "BACKEND_V17_RUNTIME_LIVE")["evidence_refs"].append("invented_evidence")
    with pytest.raises(ValueError, match="unknown evidence ref"):
        _report(document)

    document = _doc()
    _gate(document, "BACKEND_V17_RUNTIME_LIVE")["work_item_refs"].append("pr:9999")
    with pytest.raises(ValueError, match="unknown work item ref"):
        _report(document)


def test_execution_authority_is_forbidden_everywhere() -> None:
    document = _doc()
    document["can_execute"] = True
    with pytest.raises(ValueError, match="can_execute must be false"):
        _report(document)

    document = _doc()
    document["work_items"][0]["can_execute"] = True
    with pytest.raises(ValueError, match="execution authority forbidden"):
        _report(document)

    document = _doc()
    _gate(document, "BACKEND_V17_RUNTIME_LIVE")["can_execute"] = True
    with pytest.raises(ValueError, match="execution authority forbidden"):
        _report(document)


def test_reported_estimate_is_never_a_completion_input() -> None:
    document = _doc()
    document["reported_owner_estimate"]["percentage"] = 100
    report = _report(document)
    assert report["completion_percentage"] == 30.8
    assert report["reported_owner_estimate"]["percentage"] == 100
    assert report["reported_owner_estimate"]["used_in_completion"] is False

    document = _doc()
    document["reported_owner_estimate"]["reconciled"] = True
    with pytest.raises(ValueError, match="must stay unreconciled"):
        _report(document)

    document = _doc()
    document["reported_owner_estimate"]["percentage"] = 101
    with pytest.raises(ValueError, match="must be between"):
        _report(document)


def _fully_verified(document):
    for milestone in document["milestones"]:
        for gate in milestone["gates"]:
            gate["derivation"] = {"type": "OBSERVATION_TRUE", "key": "runtime_v17_live"}
            gate["blockers"] = []
            gate["evidence_refs"] = ["render_health_20261219"]
            gate["work_item_refs"] = ["deploy:render-backend-20261219"]


def test_100_percent_is_refused_while_coverage_or_publication_is_incomplete() -> None:
    document = _doc()
    _fully_verified(document)
    with pytest.raises(ValueError, match="cannot claim 100% restoration"):
        _report(document)

    scorecard = document["observations"]["frozen_scorecard"]
    scorecard["independently_verified_production_coverage"] = 1.0
    scorecard["verified_route_count"] = scorecard["inventory_route_count"]
    scorecard["overall_status"] = "COMPLETE"
    scorecard["verdict_blockers"] = []
    with pytest.raises(ValueError, match="cannot claim 100% restoration"):
        _report(document)

    document["observations"]["render_governance"]["probability_publishable"] = True
    report = _report(document)
    assert report["completion_percentage"] == 100.0
    assert report["overall_status"] == "COMPLETE"
    assert report["restored"] is True
    assert report["can_execute"] is False
    assert report["overall_blockers"] == []


def test_observation_reconciliation_rules() -> None:
    document = _doc()
    document["observations"]["render_health"]["runtime_generation"] = "V16"
    with pytest.raises(ValueError, match="runtime_generation must be V17_ACTIVE"):
        _report(document)

    document = _doc()
    document["observations"]["render_health"]["deployed_sha"] = "3" * 40
    with pytest.raises(ValueError, match="does not match any deployment work item"):
        _report(document)

    document = _doc()
    document["observations"]["render_governance"]["deployed_sha"] = "4" * 40
    with pytest.raises(ValueError, match="must match render_health"):
        _report(document)

    document = _doc()
    document["observations"]["mcp_candidate"]["revision_parity"] = True
    with pytest.raises(ValueError, match="revision_parity does not match"):
        _report(document)

    document = _doc()
    document["observations"]["frozen_scorecard"]["verified_route_count"] = 133
    with pytest.raises(ValueError, match="between 0 and inventory_route_count"):
        _report(document)

    document = _doc()
    document["observations"]["frozen_scorecard"]["verified_route_count"] = 1
    with pytest.raises(ValueError, match="does not match verified_route_count"):
        _report(document)

    document = _doc()
    document["observations"]["acceptance_facts"]["runtime_v17_live"] = False
    with pytest.raises(ValueError, match="contradicts the recorded observations"):
        _report(document)

    document = _doc()
    document["observations"]["acceptance_facts"]["nba_independent_certification_accepted"] = True
    with pytest.raises(ValueError, match="requires acceptance_facts"):
        _report(document)


def test_contradictory_sha_match_and_parity_do_not_earn_credit() -> None:
    document = _doc()
    document["observations"]["github_snapshot"]["main_sha"] = "9" * 40
    with pytest.raises(ValueError, match="must name at least one blocker"):
        _report(document)

    document = _doc()
    document["observations"]["github_snapshot"]["main_sha"] = "9" * 40
    _gate(document, "BACKEND_RENDER_REVISION_MATCHES_MAIN")["blockers"] = ["MAIN_MISMATCH"]
    report = _report(document)
    resolved = next(
        gate
        for milestone in report["milestones"]
        for gate in milestone["gates"]
        if gate["gate_id"] == "BACKEND_RENDER_REVISION_MATCHES_MAIN"
    )
    assert resolved["status"] == "BLOCKED"
    assert resolved["credited"] is False
    assert resolved["derivation_detail"]["condition_met"] is False

    report = _report()
    parity = next(
        gate
        for milestone in report["milestones"]
        for gate in milestone["gates"]
        if gate["gate_id"] == "GPT_REVISION_PARITY_WITH_PRODUCTION"
    )
    assert parity["status"] == "BLOCKED"
    assert parity["credited"] is False
    assert parity["derivation_detail"]["condition_met"] is False


def test_markdown_is_generated_from_the_frozen_report() -> None:
    report = ledger.build_ledger()
    markdown = ledger.render_markdown(report)
    assert markdown == Path(ledger.DEFAULT_MARKDOWN).read_text(encoding="utf-8")
    assert "**Milestone gate completion:** `30.8%`" in markdown
    assert "`69%` owner estimate is **unreconciled**" in markdown
    assert "`WORKING_NOT_COMPLETE`" in markdown
    assert "**can_execute:** `false`" in markdown
    assert "**Frozen scorecard engineering progress:** `3.97%`" in markdown
    assert "**Publication readback:** `probability_publishable=false`" in markdown


def test_freeze_rejects_a_changed_ledger(tmp_path) -> None:
    document = _doc()
    document["as_of"] = "2026-12-20T00:00:00Z"
    with pytest.raises(ValueError, match="ledger digest mismatch"):
        ledger.verify_ledger_freeze(document)
    changed = tmp_path / "changed-ledger.json"
    changed.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="ledger digest mismatch"):
        ledger.build_ledger(changed, expected_digest=ledger.EXPECTED_LEDGER_DIGEST)


def test_cli_summary_and_freeze(capsys) -> None:
    ledger.main(["--verify-freeze"])
    assert capsys.readouterr().out.strip() == ledger.EXPECTED_LEDGER_DIGEST

    ledger.main([])
    payload = json.loads(capsys.readouterr().out)
    assert payload["overall_status"] == "WORKING_NOT_COMPLETE"
    assert payload["restored"] is False
    assert payload["completion_percentage"] == 30.8
    assert payload["can_execute"] is False
    assert payload["terminal_authority"] == "V17_TERMINAL_REDUCER"
