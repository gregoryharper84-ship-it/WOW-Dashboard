"""Reproduce the dated production registry reading and guard its mapping rules."""
from __future__ import annotations

import copy

import pytest

from v17 import production_registry_evidence as mapper
from v17.full_restoration_scorecard import (
    INVENTORY_DIGEST,
    PROP_BUCKET,
    ROUTES,
    TEAM_EVENT_BUCKET,
    inventory_digest,
)


ENGINEERING = 0.0518
PROP_ENGINEERING = 0.1333
TEAM_ENGINEERING = 0.0205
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


def _snapshot():
    return mapper.load_snapshot()


def _mutated():
    return copy.deepcopy(_snapshot())


def _mapping(snapshot=None):
    return mapper.build_evidence(_snapshot() if snapshot is None else snapshot)


def _reading(snapshot=None, *, verify_digest=True):
    snapshot = _snapshot() if snapshot is None else snapshot
    return mapper.build_reading(
        snapshot,
        expected_digest=mapper.EXPECTED_SNAPSHOT_DIGEST if verify_digest else None,
    )


def _capability(reading, name):
    return next(row for row in reading["capabilities"] if row["capability"] == name)


def _route_key(snapshot, index=0):
    row = snapshot["prop_registry"]["rows"][index]
    return f"PLAYER_PROP:{row['sport']}:{row['stat_type']}"


def test_snapshot_is_dated_and_digest_is_frozen() -> None:
    snapshot = _snapshot()
    assert snapshot["snapshot_version"] == mapper.SNAPSHOT_VERSION
    assert snapshot["as_of"].startswith("2026-12-10T16:49:04")
    assert snapshot["can_execute"] is False
    assert mapper.CAN_EXECUTE is False
    assert mapper.snapshot_digest(snapshot) == mapper.EXPECTED_SNAPSHOT_DIGEST
    assert mapper.verify_snapshot_freeze(snapshot) == mapper.EXPECTED_SNAPSHOT_DIGEST
    assert snapshot["prop_registry"]["artifact_rows"] == 33
    assert snapshot["prop_registry"]["distinct_routes"] == 31
    assert snapshot["prop_registry"]["sports"] == 4
    assert snapshot["prop_registry"]["publishable_rows"] == 0
    assert snapshot["team_event_certification"]["row_count"] == 0
    assert snapshot["action_canary_receipts"]["row_count"] == 0


def test_reading_reproduces_the_reported_numbers() -> None:
    result = _reading()
    reading = result["reading"]
    mapping = result["mapping"]
    assert mapping["mapped_prop_routes"] == 30
    assert mapping["mapped_team_event_routes"] == 0
    assert reading["engineering_restoration_progress"] == ENGINEERING
    assert reading["independently_verified_production_coverage"] == 0.0
    assert reading["overall_status"] == "WORKING_NOT_COMPLETE"
    assert reading["verdict_blockers"] == [
        "UNVERIFIED_PRODUCTION_ROUTES",
        "UNCOVERED_TARGET_SCOPE",
    ]
    assert reading["verified_route_count"] == 0
    assert reading["inventory"]["route_count"] == 132
    assert reading["measurement_rules"]["weight_total"] == 1.0
    assert reading["can_execute"] is False
    assert reading["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_inventory_and_weights_are_unchanged() -> None:
    assert inventory_digest() == INVENTORY_DIGEST
    assert len(ROUTES) == 132
    report = _reading()["reading"]
    assert report["measurement_rules"]["weights"] == SECTION_13_WEIGHTS
    assert report["inventory"]["inventory_digest"] == INVENTORY_DIGEST
    assert report["inventory"]["scope_changes"] == []


def test_mapping_is_exact_and_never_invents_routes() -> None:
    mapping = _mapping()
    assert mapping["outside_frozen_inventory"] == ["PLAYER_PROP:MLB:PLAYER_DOUBLES"]
    assert mapping["missing_route_status"] == []
    assert mapping["unmapped_statuses"] == []
    assert mapping["publishable_wrong_stage"] == []
    assert mapping["publishable_without_reference"] == []
    assert mapping["production_verified_routes"] == []
    registry_keys = {
        f"PLAYER_PROP:{row['sport']}:{row['stat_type']}"
        for row in _snapshot()["prop_registry"]["rows"]
    }
    assert set(mapping["prop_evidence"]) == registry_keys - {"PLAYER_PROP:MLB:PLAYER_DOUBLES"}
    assert len(mapping["prop_evidence"]) == 30


def test_prop_bucket_stages_and_weighted_contribution() -> None:
    reading = _reading()["reading"]
    prop = _capability(reading, PROP_BUCKET)
    assert prop["stage_counts"]["CALIBRATION_EVIDENCE_REQUIRED"] == 31
    assert prop["stage_counts"]["DECLARED_ONLY"] == 62
    assert prop["engineering_progress"] == PROP_ENGINEERING
    assert prop["verified_production_coverage"] == 0.0


def test_empty_team_event_table_scores_from_baselines_only() -> None:
    result = _reading()
    team = _capability(result["reading"], TEAM_EVENT_BUCKET)
    assert result["mapping"]["team_event_evidence"] == {}
    assert result["mapping"]["team_event_certification_row_count"] == 0
    assert team["route_count"] == 39
    assert team["stage_counts"]["INDEPENDENTLY_CERTIFIED"] == 1
    assert team["stage_counts"]["DECLARED_ONLY"] == 38
    assert team["engineering_progress"] == TEAM_ENGINEERING
    assert team["verified_production_coverage"] == 0.0


def test_stage_six_publishable_without_reference_is_not_verified() -> None:
    snapshot = _mutated()
    row = snapshot["prop_registry"]["rows"][0]
    row["probability_publishable"] = True
    row["route_lifecycle_status"] = "PRODUCTION_REGISTERED"
    snapshot["prop_registry"]["publishable_rows"] = 1
    key = _route_key(snapshot)
    mapping = mapper.build_evidence(snapshot)
    assert key in mapping["publishable_without_reference"]
    assert mapping["production_verified_routes"] == []
    reading = _reading(snapshot, verify_digest=False)["reading"]
    assert reading["verified_route_count"] == 0
    assert reading["independently_verified_production_coverage"] == 0.0


def test_publishable_route_below_stage_six_is_reported() -> None:
    snapshot = _mutated()
    row = snapshot["prop_registry"]["rows"][0]
    row["probability_publishable"] = True
    snapshot["prop_registry"]["publishable_rows"] = 1
    key = _route_key(snapshot)
    mapping = mapper.build_evidence(snapshot)
    assert key in [item["route_id"] for item in mapping["publishable_wrong_stage"]]
    assert mapping["production_verified_routes"] == []
    assert mapping["prop_evidence"][key] == row["route_lifecycle_status"]


def test_reference_and_stage_six_do_earn_production_credit() -> None:
    snapshot = _mutated()
    row = snapshot["prop_registry"]["rows"][0]
    row["probability_publishable"] = True
    row["route_lifecycle_status"] = "PRODUCTION_REGISTERED"
    snapshot["prop_registry"]["publishable_rows"] = 1
    key = _route_key(snapshot)
    snapshot["verification_references"][key] = "readback:test-route"
    mapping = mapper.build_evidence(snapshot)
    assert mapping["production_verified_routes"] == [key]
    reading = _reading(snapshot, verify_digest=False)["reading"]
    assert reading["verified_route_count"] == 1
    assert reading["independently_verified_production_coverage"] == round(0.35 / 93, 4)


@pytest.mark.parametrize(
    "reference",
    [True, False, 1, {}, [], "", "   ", None],
    ids=["true", "false", "int", "dict", "list", "empty", "blank", "none"],
)
def test_malformed_snapshot_reference_never_earns_credit(reference) -> None:
    snapshot = _mutated()
    row = snapshot["prop_registry"]["rows"][0]
    row["probability_publishable"] = True
    row["route_lifecycle_status"] = "PRODUCTION_REGISTERED"
    snapshot["prop_registry"]["publishable_rows"] = 1
    key = _route_key(snapshot)
    snapshot["verification_references"][key] = reference
    mapping = mapper.build_evidence(snapshot)
    assert mapping["publishable_without_reference"] == [key]
    assert mapping["production_verified_routes"] == []
    assert mapping["prop_evidence"][key] == "PRODUCTION_REGISTERED"
    reading = _reading(snapshot, verify_digest=False)["reading"]
    assert reading["verified_route_count"] == 0
    assert reading["independently_verified_production_coverage"] == 0.0


def test_unknown_registry_status_is_reported_not_coerced() -> None:
    snapshot = _mutated()
    row = snapshot["prop_registry"]["rows"][0]
    row["route_lifecycle_status"] = "PROSPECTIVE_CERTIFIED"
    key = _route_key(snapshot)
    mapping = mapper.build_evidence(snapshot)
    assert {"route_id": key, "status": "PROSPECTIVE_CERTIFIED"} in mapping["unmapped_statuses"]
    assert key not in mapping["prop_evidence"]
    assert "PROSPECTIVE_CERTIFIED" not in mapper.ACCEPTED_ROUTE_STATUSES
    route = next(
        item for item in _reading(snapshot, verify_digest=False)["reading"]["routes"]
        if item["route_id"] == key
    )
    assert route["stage"] == route["baseline_stage"]


def test_missing_route_status_leaves_the_baseline() -> None:
    snapshot = _mutated()
    row = snapshot["prop_registry"]["rows"][0]
    row["route_lifecycle_status"] = None
    row["route_status_captured_at"] = None
    key = _route_key(snapshot)
    mapping = mapper.build_evidence(snapshot)
    assert key in mapping["missing_route_status"]
    assert key not in mapping["prop_evidence"]
    route = next(
        item for item in _reading(snapshot, verify_digest=False)["reading"]["routes"]
        if item["route_id"] == key
    )
    assert route["stage"] == route["baseline_stage"]


def test_totals_duplicates_and_execution_authority_fail_closed() -> None:
    bad_totals = _mutated()
    bad_totals["prop_registry"]["publishable_rows"] = 1
    with pytest.raises(ValueError, match="publishable_rows"):
        mapper.validate_snapshot(bad_totals)

    duplicate = _mutated()
    duplicate["prop_registry"]["rows"].append(copy.deepcopy(duplicate["prop_registry"]["rows"][0]))
    duplicate["prop_registry"]["distinct_routes"] += 1
    with pytest.raises(ValueError, match="duplicate"):
        mapper.validate_snapshot(duplicate)

    authority = _mutated()
    authority["can_execute"] = True
    with pytest.raises(ValueError, match="execution authority"):
        mapper.validate_snapshot(authority)

    early = _mutated()
    early["as_of"] = "2026-12-01T00:00:00Z"
    with pytest.raises(ValueError, match="as_of precedes"):
        mapper.validate_snapshot(early)


def test_frozen_digest_rejects_a_modified_snapshot() -> None:
    snapshot = _mutated()
    snapshot["prop_registry"]["rows"][0]["active"] = False
    with pytest.raises(ValueError, match="snapshot digest mismatch"):
        mapper.build_reading(snapshot)


def test_snapshot_artifact_counts_recompute_the_total() -> None:
    snapshot = _snapshot()
    counts = [row["artifact_row_count"] for row in snapshot["prop_registry"]["rows"]]
    assert sum(counts) == snapshot["prop_registry"]["artifact_rows"] == 33
    assert len(counts) == snapshot["prop_registry"]["distinct_routes"] == 31


def test_inflated_artifact_total_fails_closed() -> None:
    snapshot = _mutated()
    snapshot["prop_registry"]["artifact_rows"] = 9999
    with pytest.raises(ValueError, match="per-route counts"):
        mapper.validate_snapshot(snapshot)


def test_status_allowlist_is_explicit_and_excludes_self_reported_states() -> None:
    assert "PROSPECTIVE_CERTIFIED" not in mapper.ACCEPTED_ROUTE_STATUSES


def _team_snapshot(**overrides):
    snapshot = _mutated()
    row = {
        "sport": "MLB",
        "market_family": "WINNER",
        "status": "CERTIFIED_ROUTE",
        "probability_publishable": True,
        "can_execute": False,
    }
    row.update(overrides)
    snapshot["team_event_certification"]["rows"] = [row]
    snapshot["team_event_certification"]["row_count"] = 1
    return snapshot


def test_team_event_certified_route_with_reference_earns_credit() -> None:
    snapshot = _team_snapshot()
    key = "TEAM_EVENT:MLB:WINNER"
    snapshot["verification_references"][key] = "readback:team-test"
    mapping = mapper.build_evidence(snapshot)
    assert mapping["mapped_team_event_routes"] == 1
    assert mapping["production_verified_routes"] == [key]
    assert mapping["team_event_evidence"][key]["production_verified"] is True
    reading = _reading(snapshot, verify_digest=False)["reading"]
    assert reading["verified_route_count"] == 1
    assert reading["independently_verified_production_coverage"] == round(0.25 / 39, 4)


def test_team_event_certified_route_without_reference_is_not_verified() -> None:
    snapshot = _team_snapshot()
    key = "TEAM_EVENT:MLB:WINNER"
    mapping = mapper.build_evidence(snapshot)
    assert mapping["publishable_without_reference"] == [key]
    assert mapping["production_verified_routes"] == []
    assert mapping["team_event_evidence"][key] == "CERTIFIED_ROUTE"
    reading = _reading(snapshot, verify_digest=False)["reading"]
    assert reading["verified_route_count"] == 0
    assert reading["independently_verified_production_coverage"] == 0.0


def test_team_event_lifecycle_review_is_precertification_and_not_verified() -> None:
    snapshot = _team_snapshot(status="READY_FOR_LIFECYCLE_REVIEW")
    key = "TEAM_EVENT:MLB:WINNER"
    mapping = mapper.build_evidence(snapshot)
    assert mapping["team_event_evidence"][key] == "READY_FOR_LIFECYCLE_REVIEW"
    assert key in [item["route_id"] for item in mapping["publishable_wrong_stage"]]
    assert mapping["production_verified_routes"] == []
    reading = _reading(snapshot, verify_digest=False)["reading"]
    route = next(item for item in reading["routes"] if item["route_id"] == key)
    assert route["stage"] == 3
    assert route["stage_label"] == "CALIBRATION_EVIDENCE_REQUIRED"
    assert route["production_verified"] is False
    assert reading["verified_route_count"] == 0


def test_team_event_row_with_execution_authority_is_rejected() -> None:
    snapshot = _team_snapshot(can_execute=True)
    with pytest.raises(ValueError, match="execution authority"):
        mapper.validate_snapshot(snapshot)


def test_duplicate_team_event_route_fails_closed() -> None:
    snapshot = _team_snapshot()
    rows = snapshot["team_event_certification"]["rows"]
    rows.append({
        "sport": "MLB",
        "market_family": "WINNER",
        "status": "MODEL_UNAVAILABLE",
        "probability_publishable": False,
        "can_execute": False,
    })
    snapshot["team_event_certification"]["row_count"] = 2
    with pytest.raises(ValueError, match="duplicate team/event route"):
        mapper.validate_snapshot(snapshot)


def test_missing_source_provenance_fails_closed() -> None:
    snapshot = _mutated()
    snapshot.pop("source")
    with pytest.raises(ValueError, match="source is required"):
        mapper.validate_snapshot(snapshot)
