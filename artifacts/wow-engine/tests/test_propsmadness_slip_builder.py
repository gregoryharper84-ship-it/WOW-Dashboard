from datetime import datetime, timezone

from v17.propsmadness_slip_builder import build_model_slip_proposals


def candidate(i, event=None, lower=0.62):
    return {
        "candidate_id": f"c{i}", "receipt_id": f"p{i}",
        "event_id": event or f"e{i}", "sport": "NBA", "player": f"Player {i}",
        "market": "POINTS", "period": "FULL_GAME", "line": 20.5,
        "direction": "MORE", "model_probability": lower + 0.04,
        "calibrated_probability": lower + 0.04, "calibrated_lower_bound": lower,
        "immutable_pregame_receipt": True, "model_certified": True,
        "rank_eligible": True, "display_authorized": True, "can_execute": False,
        "model_timestamp": "2026-12-20T12:00:00Z",
        "event_start_time": "2030-01-01T00:00:00Z",
        "model_provider_identity": "WOW_PROP_FITTED_MODEL_V1",
        "model_artifact_version": "v1",
        "model_artifact_lifecycle_state": "PROSPECTIVE_CERTIFIED",
        "model_artifact_checksum": "a" * 64,
        "model_bundle_fingerprint": "b" * 64,
        "training_dataset_hash": "c" * 64,
        "training_code_sha": "d" * 40,
        "feature_schema_version": "v1",
        "feature_transform_version": "v1",
        "feature_snapshot_hash": "e" * 64,
        "specialist_version": "specialist-v1",
        "certification_id": "cert-1",
        "propsmadness_supported": True,
    }


def test_builds_stable_optimizer_qualified_cards_without_probability_mutation():
    rows = [candidate(i) for i in range(1, 8)]
    first = build_model_slip_proposals(rows, run_id="run-1")
    second = build_model_slip_proposals(rows, run_id="run-1")
    assert first["status"] == "COMPLETE"
    assert first["slips"] == second["slips"]
    assert first["qualified_slip_count"] > 0
    assert first["probability_fields_unchanged"] is True
    assert first["optimizer_probability_fields_mutated"] is False
    assert all(s["status"] == "MODEL_PROPOSED_PM_PENDING" and s["market_verification_status"] == "PENDING" and s["publication_status"] == "HELD_UNTIL_EVERY_LEG_PM_VERIFIED" for s in first["slips"])


def test_missing_receipt_or_certification_is_held_not_published():
    bad = candidate(1)
    bad["immutable_pregame_receipt"] = False
    good = candidate(2)
    result = build_model_slip_proposals([bad, good], run_id="run-2")
    assert result["slips"] == []
    assert result["status"] == "HELD"
    assert "IMMUTABLE_PREGAME_RECEIPT_UNVERIFIED" in result["held"][0]["reasons"]


def test_same_event_candidates_are_not_assumed_independent_or_reused():
    rows = [candidate(1, "same"), candidate(2, "same"), candidate(3, "other")]
    result = build_model_slip_proposals(rows, run_id="run-3", max_cards=1, max_legs=3)
    assert result["slips"]
    assert all(len({leg["event_id"] for leg in slip["legs"]}) == len(slip["legs"]) for slip in result["slips"])
    assert result["probability_fields_unchanged"] is True


def test_duplicate_ids_and_missing_lower_bounds_are_held():
    one = candidate(1)
    two = candidate(1)
    two["calibrated_lower_bound"] = None
    result = build_model_slip_proposals([one, two, candidate(2)], run_id="run-4")
    assert any("DUPLICATE_CANDIDATE_ID" in x["reasons"] for x in result["held"])
    assert result["probability_fields_unchanged"] is True


def test_candidate_remainder_is_explicitly_held_when_card_budget_is_exhausted():
    rows = [candidate(i) for i in range(1, 25)]
    result = build_model_slip_proposals(rows, run_id="run-budget", max_cards=1, max_legs=2)
    assert result["slips"]
    assert result["qualified_slip_count"] == 1
    held_ids = {item.get("candidate_id") for item in result["held"]}
    assert len(held_ids) == 22
    assert all("NOT_SELECTED_WITHIN_BOUNDED_CARD_BUDGET" in item["reasons"] for item in result["held"])


def test_propsmadness_unsupported_sport_remains_held_outside_pm_slips():
    unsupported = candidate(1)
    unsupported["sport"] = "NHL"
    unsupported["propsmadness_supported"] = False
    result = build_model_slip_proposals([unsupported, candidate(2)], run_id="run-unsupported")
    assert result["slips"] == []
    assert any("PROPSMADNESS_UNSUPPORTED_SPORT" in item["reasons"] for item in result["held"])


def test_malformed_candidate_rows_and_invalid_first_duplicate_are_held():
    invalid_first = candidate(77)
    invalid_first["calibrated_lower_bound"] = None
    valid_duplicate = candidate(77)
    result = build_model_slip_proposals([None, invalid_first, valid_duplicate, candidate(78)], run_id="run-duplicate-order")
    assert any("CANDIDATE_ROW_INVALID" in item["reasons"] for item in result["held"])
    assert any("CALIBRATED_LOWER_BOUND_MISSING" in item["reasons"] for item in result["held"])
    assert any("DUPLICATE_CANDIDATE_ID" in item["reasons"] for item in result["held"])
    assert all(leg["candidate_id"] != "c77" for slip in result["slips"] for leg in slip["legs"])
    assert result["can_execute"] is False


def test_optimizer_removal_is_not_probability_mutation(monkeypatch):
    from types import SimpleNamespace
    import v17.propsmadness_slip_builder as builder

    def shrink(cards, alternatives):
        card = cards[0]
        retained = card["legs"][:2]
        return SimpleNamespace(
            cards=[{**card, "legs": retained, "portfolio_governance": {
                "portfolio_qualified": True, "blockers": [],
                "joint_probability_status": "NOT_COMPUTED",
            }}],
            removals=[{"card_id": card["card_id"], "candidate_id": card["legs"][2]["candidate_id"],
                       "reason": "EXPOSURE_FAMILY_LIMIT"}],
            replacements=[],
            probability_fields_mutated=False,
        )
    monkeypatch.setattr(builder, "optimize_portfolio", shrink)
    result = builder.build_model_slip_proposals(
        [candidate(1), candidate(2), candidate(3)], run_id="run-shrink", max_cards=1, max_legs=3)
    assert result["status"] == "COMPLETE"
    assert result["probability_fields_unchanged"] is True
    assert result["slips"][0]["status"] == "MODEL_PROPOSED_PM_PENDING"
    assert len(result["slips"][0]["legs"]) == 2
    assert result["slips"][0]["optimizer_removals"][0]["reason"] == "EXPOSURE_FAMILY_LIMIT"


def test_same_event_legs_are_allowed_only_with_exact_certified_full_card_joint_receipt():
    rows = [candidate(1, "same"), candidate(2, "same"), candidate(3, "other")]
    ids = ["c1", "c2", "c3"]
    event_ids = ["other", "same"]
    checksum = "f" * 64
    receipt = {
        "joint_model_certified": True,
        "candidate_ids": ids,
        "event_ids": event_ids,
        "certification_id": "joint-cert-1",
        "holdout_id": "joint-holdout-1",
        "calibration_id": "joint-cal-1",
        "model_provider_identity": "WOW_V17_JOINT_SPECIALIST",
        "model_family": "MULTI_PROP_JOINT", "model_artifact_version": "v1",
        "training_code_sha": "d"*40, "feature_schema_version": "schema-v1",
        "feature_transform_version": "transform-v1", "controlling_specialist": "joint-v1",
        "model_artifact_checksum": checksum,
        "training_dataset_hash": "a" * 64,
        "source_snapshot_hash": "b" * 64,
        "as_of_utc": datetime.now(timezone.utc).isoformat(),
        "scenarios": [{
            "scenario_id": "scenario-1", "source_verified": True,
            "candidate_ids": ids, "event_ids": event_ids,
            "model_artifact_checksum": checksum,
            "training_dataset_hash": "a" * 64,
            "source_snapshot_hash": "b" * 64,
            "calibration_id": "joint-cal-1",
            "model_provider_identity": "WOW_V17_JOINT_SPECIALIST",
            "model_family": "MULTI_PROP_JOINT", "model_artifact_version": "v1",
            "training_code_sha": "d"*40, "feature_schema_version": "schema-v1",
            "feature_transform_version": "transform-v1", "controlling_specialist": "joint-v1",
            "holdout_id": "joint-holdout-1",
            "certification_id": "joint-cert-1",
            "weight": 1.0, "conditional_joint_probability": 0.31,
        }],
    }
    result = build_model_slip_proposals(
        rows, run_id="run-joint", max_cards=1, max_legs=3,
        joint_scenario_receipts=[receipt],
    )
    assert result["qualified_slip_count"] == 1
    slip = result["slips"][0]
    assert {leg["event_id"] for leg in slip["legs"]} == {"same", "other"}
    assert len(slip["legs"]) == 3
    assert slip["joint_probability_status"] == "PASS"
    assert slip["joint_probability"] == 0.31
    assert slip["correlation_treatment_status"] == "PASS"
    assert slip["probability_fields_unchanged"] is True
    assert slip["can_execute"] is False


def test_invalid_joint_receipt_does_not_unlock_same_event_combination():
    rows = [candidate(1, "same"), candidate(2, "same"), candidate(3, "other")]
    result = build_model_slip_proposals(
        rows, run_id="run-joint-invalid", max_cards=1, max_legs=3,
        joint_scenario_receipts=[{"joint_model_certified": True, "candidate_ids": ["c1", "c2"]}],
    )
    assert result["slips"]
    assert all(len({leg["event_id"] for leg in slip["legs"]}) == len(slip["legs"]) for slip in result["slips"])
    assert all(slip["joint_probability_status"] == "NOT_COMPUTED" for slip in result["slips"])


def test_optimizer_shrink_invalidates_joint_receipt_for_original_candidate_set(monkeypatch):
    from types import SimpleNamespace
    import v17.propsmadness_slip_builder as builder

    rows = [candidate(1, "same"), candidate(2, "same"), candidate(3, "same")]
    ids = ["c1", "c2", "c3"]
    checksum = "f" * 64
    receipt = {
        "joint_model_certified": True, "candidate_ids": ids, "event_ids": ["same"],
        "certification_id": "joint-cert-1", "holdout_id": "joint-holdout-1",
        "calibration_id": "joint-cal-1", "model_provider_identity": "WOW_V17_JOINT_SPECIALIST",
        "model_family": "MULTI_PROP_JOINT", "model_artifact_version": "v1",
        "training_code_sha": "d"*40, "feature_schema_version": "schema-v1",
        "feature_transform_version": "transform-v1", "controlling_specialist": "joint-v1",
        "model_artifact_checksum": checksum,
        "training_dataset_hash": "a"*64, "source_snapshot_hash": "b"*64,
        "as_of_utc": datetime.now(timezone.utc).isoformat(),
        "scenarios": [{
            "scenario_id":"scenario-1", "source_verified":True,
            "candidate_ids":ids, "event_ids":["same"], "model_artifact_checksum":checksum,
            "training_dataset_hash":"a"*64, "source_snapshot_hash":"b"*64,
            "calibration_id":"joint-cal-1", "holdout_id":"joint-holdout-1",
            "certification_id":"joint-cert-1", "model_provider_identity":"WOW_V17_JOINT_SPECIALIST",
            "model_family":"MULTI_PROP_JOINT", "model_artifact_version":"v1",
            "training_code_sha":"d"*40, "feature_schema_version":"schema-v1",
            "feature_transform_version":"transform-v1", "controlling_specialist":"joint-v1",
            "weight":1.0,
            "conditional_joint_probability":0.25,
        }],
    }

    def shrink(cards, alternatives):
        card = cards[0]
        return SimpleNamespace(
            cards=[{**card, "legs":card["legs"][:2], "portfolio_governance":{
                "portfolio_qualified":True, "blockers":[],
            }}],
            removals=[], replacements=[], probability_fields_mutated=False,
        )
    monkeypatch.setattr(builder, "optimize_portfolio", shrink)
    result = builder.build_model_slip_proposals(
        rows, run_id="run-shrink-joint", max_cards=1, max_legs=3,
        joint_scenario_receipts=[receipt],
    )
    assert result["slips"][0]["status"] == "HELD"
    assert result["slips"][0]["joint_probability"] is None
    assert result["slips"][0]["joint_probability_status"] == "NOT_COMPUTED"
    assert "FINAL_CARD_JOINT_RECEIPT_MISSING" in result["slips"][0]["blockers"]
    assert result["probability_fields_unchanged"] is True
