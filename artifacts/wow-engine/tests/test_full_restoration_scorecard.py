"""Guard the frozen restoration denominator and the two-track score."""
from __future__ import annotations

from typing import get_args

import pytest

import v17.full_restoration_scorecard as scorecard
from v17.cross_sport_certification_inventory import CERTIFICATION_SPORTS, CertificationStatus
from v17.full_restoration_scorecard import (
    CAPABILITIES,
    CAPABILITY_BY_NAME,
    INVENTORY_DIGEST,
    INVENTORY_VERSION,
    PROP,
    ROUTES,
    STAGE_LABELS,
    TEAM_EVENT,
    TEAM_EVENT_STATUS_STAGE,
    TERMINAL_AUTHORITY,
    inventory_digest,
    score_restoration,
    target_scope_gaps,
    verify_inventory_freeze,
)
from v17.prop_capability_manifest import DECLARED_PROP_LANES
from v17.team_event_capability_manifest import EXPECTED_TEAM_EVENT_SPORTS
from v17.universal_sport_market_audit import MARKET_APPLICABILITY

SECTION_13_WEIGHTS = {
    "ALL_SPORT_PLAYER_PROP_MODELS": 0.35,
    "ALL_SPORT_TEAM_EVENT_MODELS": 0.25,
    "ENGINEERING_AND_BACKEND_RELIABILITY": 0.10,
    "DATA_AND_CONTEXTUAL_INTELLIGENCE": 0.10,
    "CALIBRATION_AND_INDEPENDENT_CERTIFICATION": 0.08,
    "SCOUT_AND_EXTERNAL_INTELLIGENCE": 0.04,
    "POSTMORTEM_AND_CONTINUOUS_LEARNING": 0.04,
    "SLIP_OPTIMIZATION_AND_EXPOSURE_INTELLIGENCE": 0.02,
    "PLATFORM_INTEGRATION_AND_USER_DELIVERY": 0.02,
}
TRUTHFUL_STATUSES = {"COMPLETE", "WORKING_NOT_COMPLETE", "BLOCKED", "FAILED", "SAFE_HOLD", "UNSUPPORTED"}
PROP_ROUTES = [row for row in ROUTES if row.surface == PROP]
TEAM_ROUTES = [row for row in ROUTES if row.surface == TEAM_EVENT]


def _verified_props() -> dict[str, dict[str, object]]:
    return {
        row.route_id: {
            "status": "PRODUCTION_REGISTERED",
            "production_verified": True,
            "verification_reference": f"readback:{row.route_id}",
        }
        for row in PROP_ROUTES
    }


def _verified_team_events() -> dict[str, dict[str, object]]:
    return {
        row.route_id: {
            "status": "CERTIFIED_ROUTE",
            "production_verified": True,
            "verification_reference": f"readback:{row.route_id}",
        }
        for row in TEAM_ROUTES
    }


def _all_capability_evidence() -> dict[str, list[str]]:
    return {
        capability.name: [*capability.milestones, *capability.acceptance]
        for capability in CAPABILITIES
        if capability.kind == "OPERATIONAL"
    }


def _row(report, route_id):
    return next(row for row in report["routes"] if row["route_id"] == route_id)


def _capability(report, name):
    return next(row for row in report["capabilities"] if row["capability"] == name)


def test_inventory_digest_weights_and_rules_are_frozen() -> None:
    verify_inventory_freeze()
    assert inventory_digest() == INVENTORY_DIGEST
    assert INVENTORY_VERSION == "WOW_V17_FULL_RESTORATION_INVENTORY_V7"
    assert {c.name: c.weight for c in CAPABILITIES} == SECTION_13_WEIGHTS
    assert round(sum(c.weight for c in CAPABILITIES), 10) == 1.0
    report = score_restoration()
    assert report["measurement_rules"]["weights"] == SECTION_13_WEIGHTS
    assert report["measurement_rules"]["stage_ladder"] == list(STAGE_LABELS)
    assert report["measurement_rules"]["evidence_provenance"] == (
        "CALLER_SUPPLIED_NOT_INDEPENDENTLY_VERIFIED"
    )
    assert report["inventory"]["inventory_digest"] == INVENTORY_DIGEST
    with pytest.raises(ValueError, match="digest mismatch"):
        verify_inventory_freeze("0" * 64)


def test_denominator_covers_every_declared_route_without_double_credit() -> None:
    assert len(EXPECTED_TEAM_EVENT_SPORTS) == 13 == len(CERTIFICATION_SPORTS)
    assert len(ROUTES) == len(DECLARED_PROP_LANES) + 13 * 3
    assert len({row.route_id for row in ROUTES}) == len(ROUTES)
    prop_ids = {row.route_id for row in PROP_ROUTES}
    team_ids = {row.route_id for row in TEAM_ROUTES}
    assert not prop_ids & team_ids
    assert {row.sport for row in ROUTES} == set(EXPECTED_TEAM_EVENT_SPORTS)
    for (sport, stat_type) in DECLARED_PROP_LANES:
        assert f"{PROP}:{sport}:{stat_type}" in prop_ids
    for sport in EXPECTED_TEAM_EVENT_SPORTS:
        assert {"WINNER", "HANDICAP", "TOTAL"} <= set(MARKET_APPLICABILITY[sport])
        assert {
            f"{TEAM_EVENT}:{sport}:{family}" for family in ("WINNER", "HANDICAP", "TOTAL")
        } <= team_ids
    # The generic PLAYER_PROP family is owned by the exact prop lanes.
    assert not any(
        row.market_family == "PLAYER_PROP" and row.surface == TEAM_EVENT for row in ROUTES
    )


def test_declarations_are_capped_and_never_earn_verified_production() -> None:
    report = score_restoration()
    assert report["verified_route_count"] == 0
    assert report["independently_verified_production_coverage"] == 0.0
    assert report["overall_status"] == "WORKING_NOT_COMPLETE"
    assert report["overall_status"] in TRUTHFUL_STATUSES
    assert report["can_execute"] is False
    assert report["dry_run_only"] is True
    assert report["terminal_authority"] == TERMINAL_AUTHORITY
    assert all(row["production_verified"] is False for row in report["routes"])
    assert all(row["can_execute"] is False for row in report["routes"])
    assert sum(report["route_stage_counts"].values()) == len(ROUTES)
    # A manifest declaration is engineering evidence, but it is capped below
    # certified: no prop lane starts above CALIBRATION_EVIDENCE_REQUIRED.
    assert max(row["stage"] for row in report["routes"] if row["surface"] == PROP) == 3
    assert report["engineering_restoration_progress"] > 0.0
    assert report["engineering_restoration_progress"] < 1.0
    assert set(report["verdict_blockers"]) == {
        "UNVERIFIED_PRODUCTION_ROUTES", "UNCOVERED_TARGET_SCOPE",
    }


def test_uncovered_declared_target_scope_is_reported_and_caps_the_verdict() -> None:
    gaps = target_scope_gaps()
    assert "NBA" not in gaps["prop_target_scope_gaps"]
    assert "WNBA" not in gaps["prop_target_scope_gaps"]
    assert "MLB" not in gaps["prop_target_scope_gaps"]
    assert "TARGETS" not in gaps["prop_target_scope_gaps"]["NFL"]
    assert "BLOCKED_SHOTS" not in gaps["prop_target_scope_gaps"]["NHL"]
    assert "CLEARANCES" not in gaps["prop_target_scope_gaps"]["SOCCER"]
    assert "TACKLES" not in gaps["prop_target_scope_gaps"]["SOCCER"]
    assert "INTERCEPTIONS" not in gaps["prop_target_scope_gaps"]["SOCCER"]
    assert gaps["total_gap_count"] == 22
    assert "TEAM_TOTAL" in gaps["team_event_target_scope_gaps"]
    assert gaps["sports_without_declared_route"] == ["LPGA"]
    assert gaps["total_gap_count"] == (
        gaps["prop_gap_count"] + gaps["team_event_gap_count"] + 1
    )
    # Reported gaps never inflate the scored inventory with invented routes.
    assert len(ROUTES) == len(DECLARED_PROP_LANES) + 13 * 3
    clean_full = score_restoration(
        prop_evidence=_verified_props(),
        team_event_evidence=_verified_team_events(),
        capability_evidence=_all_capability_evidence(),
    )
    assert clean_full["independently_verified_production_coverage"] == 1.0
    assert clean_full["overall_status"] == "WORKING_NOT_COMPLETE"
    assert "UNCOVERED_TARGET_SCOPE" in clean_full["verdict_blockers"]


def test_production_credit_needs_stage_six_and_an_auditable_reference() -> None:
    route = f"{PROP}:MLB:PITCHER_STRIKEOUTS"
    prop_count = len(PROP_ROUTES)
    flag_only = score_restoration(
        prop_evidence={route: {"status": "PRODUCTION_REGISTERED", "production_verified": True}}
    )
    assert flag_only["verified_route_count"] == 0
    assert flag_only["invalid_evidence"] == [{
        "route_id": route,
        "reason": "PRODUCTION_VERIFICATION_REFERENCE_REQUIRED",
        "status": "PRODUCTION_REGISTERED",
    }]

    early_stage = score_restoration(prop_evidence={
        route: {
            "status": "CALIBRATION_EVIDENCE_REQUIRED",
            "production_verified": True,
            "verification_reference": "readback:1",
        },
    })
    assert early_stage["verified_route_count"] == 0
    assert early_stage["invalid_evidence"] == [{
        "route_id": route,
        "reason": "PRODUCTION_VERIFICATION_REQUIRES_STAGE_6",
        "status": "CALIBRATION_EVIDENCE_REQUIRED",
    }]

    accepted = score_restoration(prop_evidence={
        route: {
            "status": "PRODUCTION_REGISTERED",
            "production_verified": True,
            "verification_reference": "readback:mlb-strikeouts-1",
        },
    })
    assert accepted["verified_route_count"] == 1
    # The reported coverage is weighted (0.35), not the raw bucket fraction.
    assert accepted["independently_verified_production_coverage"] == round(0.35 / prop_count, 4)
    assert _row(accepted, route)["verification_reference"] == "readback:mlb-strikeouts-1"
    assert accepted["overall_status"] == "WORKING_NOT_COMPLETE"


@pytest.mark.parametrize(
    "reference",
    [True, False, 1, {}, [], "", "   ", None],
    ids=["true", "false", "int", "dict", "list", "empty", "blank", "none"],
)
def test_non_string_verification_reference_never_earns_credit(reference) -> None:
    route = f"{PROP}:MLB:PITCHER_STRIKEOUTS"
    report = score_restoration(prop_evidence={
        route: {
            "status": "PRODUCTION_REGISTERED",
            "production_verified": True,
            "verification_reference": reference,
        },
    })
    assert report["verified_route_count"] == 0
    assert _row(report, route)["production_verified"] is False
    assert _row(report, route)["verification_reference"] is None
    assert report["invalid_evidence"] == [{
        "route_id": route,
        "reason": "PRODUCTION_VERIFICATION_REFERENCE_REQUIRED",
        "status": "PRODUCTION_REGISTERED",
    }]


def test_supplied_status_supersedes_the_declared_baseline_both_ways() -> None:
    route = f"{PROP}:NFL:PASSING_YARDS"
    declared = _row(score_restoration(), route)
    assert declared["baseline_stage"] == 3
    assert declared["stage"] == 3

    revoked = score_restoration(prop_evidence={route: "MODEL_BUILD_REQUIRED"})
    assert _row(revoked, route)["stage"] == 1
    assert _row(revoked, route)["production_verified"] is False

    raised = score_restoration(prop_evidence={
        route: {
            "status": "PRODUCTION_REGISTERED",
            "production_verified": True,
            "verification_reference": "readback:nfl-passing-1",
        },
    })
    assert _row(raised, route)["stage"] == 6
    assert _row(raised, route)["production_verified"] is True


def test_unknown_route_and_malformed_value_are_reported_not_promoted() -> None:
    report = score_restoration(
        prop_evidence={"PLAYER_PROP:NOPE:POINTS": "CANDIDATE_ONLY"},
        team_event_evidence={f"{TEAM_EVENT}:NBA:TOTAL": 3.5},
        capability_evidence={
            "NOT_A_CAPABILITY": ["anything"],
            "PLATFORM_INTEGRATION_AND_USER_DELIVERY": ["invented_item"],
        },
    )
    assert {"source": "prop_evidence", "key": "PLAYER_PROP:NOPE:POINTS"} in (
        report["unregistered_evidence"]
    )
    # A known route with an unusable value is invalid evidence, not a new route.
    assert report["invalid_evidence"] == [{
        "route_id": f"{TEAM_EVENT}:NBA:TOTAL",
        "reason": "UNSUPPORTED_EVIDENCE_SHAPE",
    }]
    assert {"source": "capability_evidence", "key": "NOT_A_CAPABILITY"} in (
        report["unregistered_evidence"]
    )
    assert {
        "source": "capability_evidence:PLATFORM_INTEGRATION_AND_USER_DELIVERY",
        "key": "invented_item",
    } in report["unregistered_evidence"]
    assert report["overall_status"] == "WORKING_NOT_COMPLETE"
    assert {"UNREGISTERED_EVIDENCE", "INVALID_EVIDENCE"} <= set(report["verdict_blockers"])

    mismatched = score_restoration(team_event_evidence={f"{PROP}:NBA:POINTS": "CANDIDATE_ONLY"})
    assert mismatched["unregistered_evidence"] == [{
        "source": "team_event_evidence", "key": f"{PROP}:NBA:POINTS",
    }]


def test_dirty_evidence_caps_an_otherwise_complete_score(monkeypatch) -> None:
    monkeypatch_targets(monkeypatch)
    report = score_restoration(
        prop_evidence=_verified_props(),
        team_event_evidence=_verified_team_events(),
        capability_evidence={**_all_capability_evidence(), "UNKNOWN_CAP": ["x"]},
    )
    assert report["independently_verified_production_coverage"] == 1.0
    assert report["overall_status"] == "WORKING_NOT_COMPLETE"
    assert "UNREGISTERED_EVIDENCE" in report["verdict_blockers"]


def test_complete_requires_clean_evidence_and_no_declared_scope_gap(monkeypatch) -> None:
    monkeypatch_targets(monkeypatch)
    partial_props = _verified_props()
    held_route = f"{PROP}:NBA:THREE_POINT_ATTEMPTS"
    partial_props[held_route] = "MODEL_BUILD_REQUIRED"
    partial = score_restoration(
        prop_evidence=partial_props,
        team_event_evidence=_verified_team_events(),
        capability_evidence=_all_capability_evidence(),
    )
    assert partial["verified_route_count"] == len(ROUTES) - 1
    assert partial["independently_verified_production_coverage"] < 1.0
    assert partial["overall_status"] == "WORKING_NOT_COMPLETE"

    full = score_restoration(
        prop_evidence=_verified_props(),
        team_event_evidence=_verified_team_events(),
        capability_evidence=_all_capability_evidence(),
    )
    assert full["verified_route_count"] == len(ROUTES)
    assert full["independently_verified_production_coverage"] == 1.0
    assert full["engineering_restoration_progress"] == 1.0
    assert full["overall_status"] == "COMPLETE"
    assert full["verdict_blockers"] == []
    assert full["can_execute"] is False


def test_scope_change_entries_are_validated_and_cap_the_verdict() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        score_restoration(scope_changes=["removed 40 blocked routes", " "])
    report = score_restoration(scope_changes=["removed 40 blocked routes"])
    assert report["inventory"]["scope_changes"] == ["removed 40 blocked routes"]
    assert "SCOPE_CHANGES_PENDING_REVIEW" in report["verdict_blockers"]


def test_team_event_certification_vocabulary_cannot_drift() -> None:
    assert set(get_args(CertificationStatus)) <= set(TEAM_EVENT_STATUS_STAGE)


def test_lifecycle_review_is_precertification_and_never_verified() -> None:
    route = f"{TEAM_EVENT}:NBA:WINNER"
    assert TEAM_EVENT_STATUS_STAGE["READY_FOR_LIFECYCLE_REVIEW"] == 3
    report = score_restoration(team_event_evidence={
        route: {
            "status": "READY_FOR_LIFECYCLE_REVIEW",
            "production_verified": True,
            "verification_reference": "readback:lifecycle-review",
        },
    })
    row = _row(report, route)
    assert row["stage"] == 3
    assert row["stage_label"] == "CALIBRATION_EVIDENCE_REQUIRED"
    assert row["production_verified"] is False
    assert report["verified_route_count"] == 0
    assert report["invalid_evidence"] == [{
        "route_id": route,
        "reason": "PRODUCTION_VERIFICATION_REQUIRES_STAGE_6",
        "status": "READY_FOR_LIFECYCLE_REVIEW",
    }]


def test_no_evidence_item_can_credit_two_capabilities() -> None:
    operational = [c for c in CAPABILITIES if c.kind == "OPERATIONAL"]
    credited: dict[str, str] = {}
    for capability in operational:
        for item in (*capability.milestones, *capability.acceptance):
            assert item not in credited, f"{item} credits both {credited[item]} and {capability.name}"
            credited[item] = capability.name
    assert len(credited) == sum(len(c.milestones) + len(c.acceptance) for c in operational)


def test_operational_items_credit_engineering_and_acceptance_separately() -> None:
    capability = CAPABILITY_BY_NAME["ENGINEERING_AND_BACKEND_RELIABILITY"]
    engineering_only = score_restoration(capability_evidence={
        "ENGINEERING_AND_BACKEND_RELIABILITY": [capability.milestones[0]],
    })
    row = _capability(engineering_only, "ENGINEERING_AND_BACKEND_RELIABILITY")
    assert row["engineering_progress"] == round(1 / len(capability.milestones), 4)
    assert row["verified_production_coverage"] == 0.0
    assert row["remaining_milestones"] == list(capability.milestones[1:])

    acceptance_only = score_restoration(capability_evidence={
        "ENGINEERING_AND_BACKEND_RELIABILITY": [capability.acceptance[0]],
    })
    row = _capability(acceptance_only, "ENGINEERING_AND_BACKEND_RELIABILITY")
    assert row["engineering_progress"] == 0.0
    assert row["verified_production_coverage"] == round(1 / len(capability.acceptance), 4)
    assert row["remaining_milestones"] == list(capability.milestones)


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (None, "UNSUPPORTED_EVIDENCE_SHAPE"),
        (123, "UNSUPPORTED_EVIDENCE_SHAPE"),
        (True, "UNSUPPORTED_EVIDENCE_SHAPE"),
        ({"canonical_action_route": True}, "UNSUPPORTED_EVIDENCE_SHAPE"),
        ([123, "canonical_action_route"], "INVALID_CAPABILITY_ITEM"),
        (["", "canonical_action_route"], "INVALID_CAPABILITY_ITEM"),
        ("", "INVALID_CAPABILITY_ITEM"),
        ("   ", "INVALID_CAPABILITY_ITEM"),
    ],
    ids=["none", "int", "bool", "mapping", "mixed", "blank-item", "blank-string", "blank-space"],
)
def test_malformed_capability_values_earn_no_credit(value, reason) -> None:
    capability = "PLATFORM_INTEGRATION_AND_USER_DELIVERY"
    report = score_restoration(capability_evidence={capability: value})
    row = _capability(report, capability)
    assert row["engineering_progress"] == 0.0
    assert row["verified_production_coverage"] == 0.0
    assert report["invalid_evidence"] == [{
        "source": "capability_evidence",
        "key": capability,
        "reason": reason,
    }]


def test_non_mapping_capability_root_and_bad_names_are_typed_invalid() -> None:
    report = score_restoration(capability_evidence=123)
    assert report["invalid_evidence"] == [{
        "source": "capability_evidence",
        "reason": "UNSUPPORTED_EVIDENCE_SHAPE",
    }]
    assert all(
        row["engineering_progress"] == 0.0
        for row in report["capabilities"]
        if row["kind"] == "OPERATIONAL"
    )

    bad_names = score_restoration(capability_evidence={
        1: ["canonical_action_route"],
        "   ": ["canonical_action_route"],
        "PLATFORM_INTEGRATION_AND_USER_DELIVERY": ["canonical_action_route"],
    })
    assert bad_names["invalid_evidence"] == [
        {"source": "capability_evidence", "reason": "INVALID_CAPABILITY_NAME"},
        {"source": "capability_evidence", "reason": "INVALID_CAPABILITY_NAME"},
    ]
    row = _capability(bad_names, "PLATFORM_INTEGRATION_AND_USER_DELIVERY")
    assert row["engineering_progress"] == round(1 / 3, 4)
    assert bad_names["unregistered_evidence"] == []


def test_single_string_capability_item_matches_one_item_list() -> None:
    capability = "PLATFORM_INTEGRATION_AND_USER_DELIVERY"
    as_string = score_restoration(capability_evidence={capability: "canonical_action_route"})
    as_list = score_restoration(capability_evidence={capability: ["canonical_action_route"]})
    expected = round(1 / 3, 4)
    assert _capability(as_string, capability)["engineering_progress"] == expected
    assert _capability(as_list, capability)["engineering_progress"] == expected
    assert as_string["invalid_evidence"] == []
    assert as_list["invalid_evidence"] == []
    assert as_string["unregistered_evidence"] == []


def test_weighted_totals_equal_manual_calculation() -> None:
    report = score_restoration(capability_evidence=_all_capability_evidence())
    manual_engineering = round(
        sum(c["weight"] * c["engineering_progress"] for c in report["capabilities"]), 4
    )
    manual_verified = round(
        sum(c["weight"] * c["verified_production_coverage"] for c in report["capabilities"]), 4
    )
    assert report["engineering_restoration_progress"] == manual_engineering
    assert report["independently_verified_production_coverage"] == manual_verified
    # Operational capabilities are fully evidenced, but no route is proven.
    assert report["overall_status"] == "WORKING_NOT_COMPLETE"
    assert report["independently_verified_production_coverage"] == 0.4


def test_execution_authority_can_never_enter_evidence() -> None:
    with pytest.raises(ValueError, match="execution authority"):
        score_restoration(prop_evidence={
            f"{PROP}:NBA:POINTS": {"status": "CANDIDATE_ONLY", "can_execute": True},
        })


def monkeypatch_targets(monkeypatch) -> None:
    """Remove declared target-scope gaps to isolate the evidence rules."""
    monkeypatch.setattr(scorecard, "TARGET_TEAM_EVENT_SCOPE", ())
    monkeypatch.setattr(scorecard, "SPORTS_WITHOUT_DECLARED_ROUTE", ())
    monkeypatch.setattr(
        scorecard,
        "TARGET_PROP_SCOPE",
        {
            sport: tuple(
                stat_type for (lane_sport, stat_type) in DECLARED_PROP_LANES
                if lane_sport == sport
            )
            for sport in EXPECTED_TEAM_EVENT_SPORTS
        },
    )
