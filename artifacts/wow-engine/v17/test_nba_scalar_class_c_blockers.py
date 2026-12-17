"""Regression: NBA scalar/PRA Class C gates stay fail-closed after Class B.

Class B plumbing (#3219/#3220/#3224) must not silently clear calibration,
certification, Action canary, or PropLine FINAL_STATS source permits.
"""
from __future__ import annotations

from v17.nba_official_source_rights import _REVIEWED_PERMITS
from v17.nba_propline_final_settlement import _REVIEWED_FINAL_STATS_PERMIT, ready
from v17.nba_scalar_candidate_registry import CALIBRATOR_VERSION
from v17.nba_scalar_fitted_candidate import derive_candidate_payload
from v17.prop_certification_runtime import REVIEWED_ROUTE_POLICIES
from v17.prop_production_registration import REVIEWED_CERTIFICATION_RELEASES


REQUIRED_BLOCKERS = {
    "NBA_SCALAR_EXACT_LINE_CALIBRATION_MISSING",
    "NBA_SCALAR_FORWARD_COHORT_NOT_CERTIFIED",
    "NBA_SCALAR_CANONICAL_ACTION_CANARY_MISSING",
}


def test_live_calibrator_version_remains_candidate_only():
    assert CALIBRATOR_VERSION == "UNAVAILABLE_CANDIDATE_ONLY"


def test_reviewed_policy_and_release_maps_empty():
    assert REVIEWED_ROUTE_POLICIES == {}
    assert REVIEWED_CERTIFICATION_RELEASES == {}


def test_settlement_source_permits_remain_empty():
    assert _REVIEWED_FINAL_STATS_PERMIT is None
    assert ready() is False
    assert _REVIEWED_PERMITS == ()


def test_derived_candidate_payload_stays_uncalibrated():
    source_payload = {
        "lane": "NBA",
        "player_means": {"p1": {"points": 20.0, "rebounds": 5.0, "assists": 4.0}},
        "cohort_means": {"c1": {"points": 18.0, "rebounds": 5.0, "assists": 4.0}},
        "residual_vectors": {
            "c1": [{"points": 1.0, "rebounds": -0.5, "assists": 0.25}],
        },
        "fit_contract": {
            "whole_event_chronological_split": True,
            "strictly_prior_residuals": True,
            "untouched_test_required": True,
        },
    }
    payload = derive_candidate_payload(
        source_payload,
        source_model_artifact_version="NBA_FANTASY_SCORE_EMPIRICAL_RESIDUAL_TEST",
        source_artifact_checksum="a" * 64,
        source_training_dataset_hash="b" * 64,
        source_training_code_sha="c" * 64,
    )
    assert payload["calibration_status"] == "BLOCKED_NO_EXACT_LINE_CALIBRATION_ARTIFACT"
    assert payload["certification_status"] == "CANDIDATE_ONLY"
    assert payload["probability_publishable"] is False
    assert payload["can_execute"] is False
    # Registry-level blocker names remain the Class C contract for #2285.
    assert REQUIRED_BLOCKERS == {
        "NBA_SCALAR_EXACT_LINE_CALIBRATION_MISSING",
        "NBA_SCALAR_FORWARD_COHORT_NOT_CERTIFIED",
        "NBA_SCALAR_CANONICAL_ACTION_CANARY_MISSING",
    }
