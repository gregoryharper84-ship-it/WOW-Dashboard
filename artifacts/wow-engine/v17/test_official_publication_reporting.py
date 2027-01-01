"""Official prop publication reporting stays fail-closed under Phase A holds."""
from __future__ import annotations

from dataclasses import replace

import numpy as np

from nfl_event_model_v17 import CertifiedNFLModel, score_feature_row
from v17.daily_response_contract import compact_row
from v17.daily_snapshot_runtime import _is_row_certified
from copy import deepcopy

from v17.official_publication_reporting import (
    annotate_phase_a_prop_publication,
    official_prop_direction_publication_allowed,
    official_prop_publication_allowed,
    official_prop_row_publication_allowed,
    sporting_probability_publishable,
)


def _phase_a_preflight() -> dict:
    return {
        "probability_publishable": False,
        "governed_publishable": False,
        "probability_claim_status": "CALIBRATION_BLOCKED_NO_PUBLISH",
        "terminal_ceiling": "MODEL_QUALIFIED_HOLD",
        "governed_publication_capability": "HELD_PHASE_A",
    }


def _sporting_hold_payload() -> dict:
    return {
        "probability_publishable": True,
        "rank_eligible": True,
        "can_execute": False,
        "probability_qualification": {
            "terminal_label": "MODEL_QUALIFIED_HOLD",
            "rank_eligible": True,
            "model_evaluated": True,
        },
        "prediction": {"prediction_id": "pred-sporting-hold"},
        "backend_traversal": {
            "governed_model": "PASS",
            "controlling_specialist": "PASS",
            "exact_route_artifact": "PASS",
            "prediction_ledger_write": "PASS",
        },
        "model_evidence": {
            "calibrated_probability": 0.62,
        },
        "pick_rejected": False,
    }


def test_sporting_package_is_not_official_publication():
    payload = _sporting_hold_payload()
    assert sporting_probability_publishable(payload) is True
    assert official_prop_publication_allowed(payload) is False


def _official_proof_payload() -> dict:
    return {
        **_sporting_hold_payload(),
        "terminal_label": "FINAL_APPROVED",
        "governed_publishable": True,
        "official_publication_allowed": True,
        "artifact_probability_publishable": True,
        "global_terminal_authority": "V17_TERMINAL_REDUCER",
        "probability_qualification": {
            "terminal_label": "FINAL_APPROVED",
            "rank_eligible": True,
            "model_evaluated": True,
        },
    }


def test_official_publication_requires_explicit_governed_proof():
    assert official_prop_publication_allowed(_official_proof_payload()) is True


def _completed_direction(**overrides) -> dict:
    outcome = {
        "direction": "MORE",
        "status": "COMPLETED",
        "payload": _official_proof_payload(),
    }
    outcome.update(overrides)
    return outcome


def test_direction_publication_accepts_complete_valid_proof():
    assert official_prop_direction_publication_allowed(_completed_direction()) is True


def test_direction_publication_accepts_matching_completed_status_fields():
    assert official_prop_direction_publication_allowed(
        _completed_direction(status="COMPLETED", stage_status="COMPLETED", can_execute=False)
    ) is True


def test_direction_publication_rejects_rejected_direction():
    assert official_prop_direction_publication_allowed(
        _completed_direction(status="REJECTED")
    ) is False


def test_direction_publication_rejects_completed_status_with_rejected_stage_status():
    assert official_prop_direction_publication_allowed(
        _completed_direction(status="COMPLETED", stage_status="REJECTED")
    ) is False


def test_direction_publication_rejects_explicit_direction_hold_over_inner_approval():
    assert official_prop_direction_publication_allowed(
        _completed_direction(official_publication_allowed=False)
    ) is False


def test_direction_publication_rejects_contradictory_execution_flags():
    assert official_prop_direction_publication_allowed(
        _completed_direction(can_execute=True)
    ) is False


def test_artifact_nonpublishable_blocks_official_publication_even_with_other_proof():
    payload = {**_official_proof_payload(), "artifact_probability_publishable": False}
    assert official_prop_publication_allowed(payload) is False


def test_missing_or_null_artifact_proof_fails_closed():
    missing = _official_proof_payload()
    missing.pop("artifact_probability_publishable")
    null_flag = {**_official_proof_payload(), "artifact_probability_publishable": None}
    assert official_prop_publication_allowed(missing) is False
    assert official_prop_publication_allowed(null_flag) is False


def test_missing_terminal_authority_fails_closed():
    payload = _official_proof_payload()
    payload.pop("global_terminal_authority")
    assert official_prop_publication_allowed(payload) is False


def test_outer_final_approved_cannot_override_nested_hold():
    payload = {
        **_official_proof_payload(),
        "terminal_label": "FINAL_APPROVED",
        "probability_qualification": {
            "terminal_label": "MODEL_QUALIFIED_HOLD",
            "rank_eligible": True,
            "model_evaluated": True,
        },
    }
    assert official_prop_publication_allowed(payload) is False


def test_missing_authenticated_receipt_fails_closed():
    payload = _official_proof_payload()
    payload.pop("backend_traversal")
    assert official_prop_publication_allowed(payload) is False


def test_phase_a_annotation_preserves_sporting_flag_and_holds_official_publication():
    scored = {
        "probability_publishable": True,
        "can_execute": False,
        "calibrated_probability": 0.58,
    }
    annotated = annotate_phase_a_prop_publication(scored, _phase_a_preflight())
    assert annotated["probability_publishable"] is True
    assert annotated["calibrated_probability"] == 0.58
    assert annotated["sporting_probability_publishable"] is True
    assert annotated["governed_publishable"] is False
    assert annotated["official_publication_allowed"] is False
    assert "artifact_probability_publishable" not in annotated
    assert annotated["terminal_ceiling"] == "MODEL_QUALIFIED_HOLD"
    assert annotated["can_execute"] is False
    assert official_prop_publication_allowed(annotated) is False


def test_daily_sporting_completed_prop_is_not_counted_as_certified():
    payload = annotate_phase_a_prop_publication(_sporting_hold_payload(), _phase_a_preflight())
    row = {
        "lane": "PROPS",
        "row_status": "COMPLETED",
        "probability_publishable": True,
        "rank_eligible": True,
        "official_publication_allowed": False,
        "result": {
            "probability_publishable": True,
            "rank_eligible": True,
            "official_publication_allowed": False,
            "can_execute": False,
            "outcomes": [
                {"direction": "MORE", "status": "COMPLETED", "payload": payload},
            ],
        },
    }
    assert _is_row_certified(row, evaluated=True) is False


def test_daily_compact_prop_reports_modeled_held_when_sporting_flag_is_true():
    row = {
        "lane": "PROPS",
        "identity": {"sport": "NFL"},
        "row_status": "COMPLETED",
        "probability_publishable": True,
        "sporting_probability_publishable": True,
        "official_publication_allowed": False,
        "result": {
            "probability_publishable": True,
            "sporting_probability_publishable": True,
            "official_publication_allowed": False,
            "outcomes": [],
            "can_execute": False,
        },
    }
    compact = compact_row(row, run_id="run-1", row_index=0, detail_available=False)
    assert compact["probability_publishable"] is True
    assert compact["sporting_probability_publishable"] is True
    assert compact["official_publication_allowed"] is False
    assert compact["probability_visibility_status"] == "MODELED_HELD"
    assert compact["can_execute"] is False


def test_compact_row_result_flags_without_eligible_direction_are_not_official():
    row = {
        "lane": "PROPS",
        "identity": {"sport": "NFL"},
        "row_status": "COMPLETED",
        "probability_publishable": True,
        "sporting_probability_publishable": True,
        "official_publication_allowed": True,
        "result": {
            "probability_publishable": True,
            "sporting_probability_publishable": True,
            "official_publication_allowed": True,
            "can_execute": False,
            "outcomes": [
                {
                    "direction": "MORE",
                    "status": "COMPLETED",
                    "payload": _sporting_hold_payload(),
                }
            ],
        },
    }
    compact = compact_row(row, run_id="run-1", row_index=0, detail_available=False)
    assert compact["official_publication_allowed"] is False
    assert compact["probability_visibility_status"] == "MODELED_HELD"
    assert compact["can_execute"] is False


def test_explicit_outer_official_hold_is_not_overridden_by_inner_payload():
    row = {
        "lane": "PROPS",
        "identity": {"sport": "NFL"},
        "row_status": "COMPLETED",
        "probability_publishable": True,
        "sporting_probability_publishable": True,
        "official_publication_allowed": False,
        "result": {
            "probability_publishable": True,
            "official_publication_allowed": False,
            "can_execute": False,
            "outcomes": [
                {
                    "direction": "MORE",
                    "status": "COMPLETED",
                    "payload": _official_proof_payload(),
                }
            ],
        },
    }
    compact = compact_row(row, run_id="run-1", row_index=0, detail_available=False)
    assert compact["official_publication_allowed"] is False
    assert compact["probability_visibility_status"] == "MODELED_HELD"
    assert compact["can_execute"] is False


def test_compact_replay_keeps_consistent_authoritative_official_decision():
    row = {
        "lane": "PROPS",
        "identity": {"sport": "NFL"},
        "row_status": "COMPLETED",
        "probability_publishable": True,
        "sporting_probability_publishable": True,
        "official_publication_allowed": True,
        "rank_eligible": True,
        "result": {
            "probability_publishable": True,
            "official_publication_allowed": True,
            "rank_eligible": True,
            "can_execute": False,
            "outcomes": [
                {
                    "direction": "MORE",
                    "status": "COMPLETED",
                    "payload": _official_proof_payload(),
                }
            ],
        },
    }
    compact = compact_row(row, run_id="run-1", row_index=0, detail_available=False)
    assert compact["official_publication_allowed"] is True
    assert compact["probability_visibility_status"] == "OFFICIAL_QUALIFIED"
    assert compact["can_execute"] is False


def _official_completed_row(**overrides) -> dict:
    row = {
        "lane": "PROPS",
        "identity": {"sport": "NFL"},
        "row_status": "COMPLETED",
        "probability_publishable": True,
        "sporting_probability_publishable": True,
        "official_publication_allowed": True,
        "rank_eligible": True,
        "can_execute": False,
        "result": {
            "probability_publishable": True,
            "official_publication_allowed": True,
            "governed_publishable": True,
            "rank_eligible": True,
            "can_execute": False,
            "outcomes": [
                {
                    "direction": "MORE",
                    "status": "COMPLETED",
                    "payload": _official_proof_payload(),
                }
            ],
        },
    }
    row.update(overrides)
    return row


def test_row_publication_rejects_row_can_execute_true_over_safe_result():
    row = _official_completed_row(can_execute=True)
    source = deepcopy(row)
    compact = compact_row(row, run_id="run-1", row_index=0, detail_available=False)
    assert official_prop_row_publication_allowed(row) is False
    assert compact["official_publication_allowed"] is False
    assert compact["probability_visibility_status"] == "MODELED_HELD"
    assert compact["can_execute"] is False
    assert row == source
    assert row["can_execute"] is True


def test_row_publication_rejects_result_governed_publishable_false():
    row = _official_completed_row()
    row["result"]["governed_publishable"] = False
    compact = compact_row(row, run_id="run-1", row_index=0, detail_available=False)
    assert official_prop_row_publication_allowed(row) is False
    assert compact["official_publication_allowed"] is False
    assert compact["can_execute"] is False


def _persisted_official_prop_row() -> dict:
    payload = {
        **_official_proof_payload(),
        "prediction": {
            "prediction_id": "pred-nfl-recv-yds-snap-3446-more",
            "sport": "NFL",
            "stat_type": "RECEIVING_YARDS",
            "direction": "MORE",
            "can_execute": False,
        },
        "backend_traversal": {
            "requester_model": "WOW_BETTING_ENGINE",
            "render": "PASS",
            "supabase_capability": "PASS",
            "supabase_evidence": "PASS",
            "controlling_specialist": "PASS",
            "exact_route_artifact": "PASS",
            "governed_model": "PASS",
            "prediction_ledger_write": "PASS",
        },
        "global_terminal_authority": "V17_TERMINAL_REDUCER",
        "terminal_label": "FINAL_APPROVED",
    }
    return {
        "lane": "PROPS",
        "identity": {
            "sport": "NFL",
            "player": "persisted-source-player",
            "stat_type": "RECEIVING_YARDS",
            "line": 45.5,
            "source_snapshot_id": "snap-3446-persisted",
        },
        "row_status": "COMPLETED",
        "probability_publishable": True,
        "sporting_probability_publishable": True,
        "official_publication_allowed": True,
        "rank_eligible": True,
        "can_execute": False,
        "result": {
            "probability_publishable": True,
            "official_publication_allowed": True,
            "governed_publishable": True,
            "rank_eligible": True,
            "can_execute": False,
            "global_terminal_authority": "V17_TERMINAL_REDUCER",
            "outcomes": [
                {
                    "direction": "MORE",
                    "status": "COMPLETED",
                    "stage_status": "COMPLETED",
                    "payload": payload,
                }
            ],
        },
    }


def test_persisted_row_replay_keeps_source_reducer_and_receipt_provenance():
    row = _persisted_official_prop_row()
    source = deepcopy(row)
    payload = row["result"]["outcomes"][0]["payload"]
    compact = compact_row(row, run_id="run-persisted", row_index=0, detail_available=False)
    assert payload["prediction"]["prediction_id"] == "pred-nfl-recv-yds-snap-3446-more"
    assert payload["backend_traversal"]["prediction_ledger_write"] == "PASS"
    assert payload["global_terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert official_prop_row_publication_allowed(row) is True
    assert compact["official_publication_allowed"] is True
    assert compact["probability_visibility_status"] == "OFFICIAL_QUALIFIED"
    assert compact["can_execute"] is False
    assert row == source

    missing_receipt = deepcopy(row)
    missing_receipt["result"]["outcomes"][0]["payload"].pop("backend_traversal")
    assert official_prop_row_publication_allowed(missing_receipt) is False

    missing_reducer = deepcopy(row)
    missing_reducer["result"]["outcomes"][0]["payload"].pop("global_terminal_authority")
    assert official_prop_row_publication_allowed(missing_reducer) is False


def test_held_row_with_rejected_direction_is_not_official():
    row = {
        "lane": "PROPS",
        "identity": {"sport": "NFL"},
        "row_status": "HELD",
        "probability_publishable": True,
        "sporting_probability_publishable": True,
        "official_publication_allowed": True,
        "rank_eligible": True,
        "result": {
            "probability_publishable": True,
            "official_publication_allowed": True,
            "rank_eligible": True,
            "can_execute": False,
            "outcomes": [
                {
                    "direction": "MORE",
                    "status": "REJECTED",
                    "payload": _official_proof_payload(),
                }
            ],
        },
    }
    compact = compact_row(row, run_id="run-1", row_index=0, detail_available=False)
    assert compact["official_publication_allowed"] is False
    assert compact["probability_visibility_status"] == "MODELED_HELD"
    assert compact["row_status"] == "HELD"
    assert compact["can_execute"] is False
    assert _is_row_certified(row, evaluated=True) is False


def test_phase_a_annotation_preserves_source_artifact_flag():
    held = annotate_phase_a_prop_publication(
        {
            "probability_publishable": True,
            "can_execute": False,
            "artifact_probability_publishable": False,
        },
        _phase_a_preflight(),
    )
    published_artifact = annotate_phase_a_prop_publication(
        {
            "probability_publishable": True,
            "can_execute": False,
            "artifact_probability_publishable": True,
        },
        _phase_a_preflight(),
    )
    assert held["artifact_probability_publishable"] is False
    assert published_artifact["artifact_probability_publishable"] is True
    assert held["official_publication_allowed"] is False
    assert published_artifact["official_publication_allowed"] is False
    assert held["probability_publishable"] is True
    assert published_artifact["can_execute"] is False


def test_nfl_winner_score_copies_unpublished_artifact_flag():
    model = CertifiedNFLModel(
        artifact_id="synthetic-nfl-artifact",
        model_artifact_version="synthetic-fitted-v1",
        model_family="NFL_OUTRIGHT_WIN_LOGREG_V1",
        feature_schema_version="NFL_SYNTHETIC_TWO_FEATURES_V1",
        feature_order=("home_recent", "away_recent"),
        feature_order_hash="synthetic-order",
        scaler_mean=np.zeros(2, dtype=float),
        scaler_scale=np.ones(2, dtype=float),
        coefficients=np.array([0.1, -0.2]),
        intercept=0.0,
        platt_a=1.0,
        platt_b=0.0,
        calibration_version="synthetic-platt-v1",
        calibration_training_n=500,
        uncertainty_margin=0.05,
        bounds_method_version="synthetic-test-only",
        artifact_checksum="synthetic-artifact-sha",
        training_dataset_hash="synthetic-training-sha",
        validation_metrics={},
        probability_publishable=False,
    )
    row = {
        "feature_schema_version": "NFL_SYNTHETIC_TWO_FEATURES_V1",
        "feature_order": ["home_recent", "away_recent"],
        "feature_vector": [0.2, 0.7],
        "row_inputs_hash": "synthetic-input-row-hash",
        "training_eligible": True,
    }
    held = score_feature_row(model, row)
    published = score_feature_row(replace(model, probability_publishable=True), row)
    assert held["probability_publishable"] is False
    assert published["probability_publishable"] is True
    assert held["calibrated_home_probability"] == published["calibrated_home_probability"]
    assert held["can_execute"] is False
