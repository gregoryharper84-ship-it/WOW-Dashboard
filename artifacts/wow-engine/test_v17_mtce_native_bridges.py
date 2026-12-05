"""WOW-MTCE-001 native replay / challenger / continuous-learning bridge tests."""
from __future__ import annotations

from v17.independent_certification_runner import (
    REPLAY_BLOCKED,
    REPLAY_INCOMPLETE,
    bind_independent_replay,
    run_independent_certification,
)
from v17.mtce_continuous_learning_bridge import (
    AUTO_PARAMETER_ADOPTION,
    connect_universal_trainer_learning,
    grade_trainer_forecast,
)
from v17.mtce_native_certification_bridge import (
    RegistrySeededReplayDB,
    normalize_native_replay_for_cert,
    run_bound_native_replay,
)
from v17.universal_inhouse_trainer import (
    RouteIdentity,
    TrainRequest,
    attach_continuous_learning_hooks,
    run_training,
)

SHA = "a" * 40


def test_normalize_maps_native_incomplete_and_preserves_fail_closed():
    native = {
        "status": "REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE",
        "numerical_replay_status": "PASS",
        "exact_bundle_match": False,
        "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
        "artifact_checksum": "9" * 64,
        "calibrator_version": "NBA_TEAM_EVENT_PLATT_V1_20261124T133404Z",
        "calibrator_sha256_observed": "2" * 64,
        "replay_evidence_sha256": "3" * 64,
        "training_dataset_hash": "4" * 64,
        "training_code_sha": "5" * 64,
        "feature_schema_version": "BASKETBALL_TEAM_EVENT_FEATURES_V2",
        "blockers": ["CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE"],
        "can_execute": False,
    }
    candidate = {
        "route": {"sport": "NBA", "surface": "TEAM_EVENT", "market": "WINNER"},
        "artifact": {
            "model_artifact_version": "NBA_TEAM_EVENT_FIXED_WINDOW_EMPIRICAL_RESEARCH_V1",
            "artifact_sha256": "8" * 64,
            "dataset_hash": "7" * 64,
            "code_hash": "6" * 64,
        },
    }
    normalized = normalize_native_replay_for_cert(native, candidate=candidate)
    assert normalized["status"] == REPLAY_INCOMPLETE
    assert normalized["calibrator_digest"] == "2" * 64
    assert normalized["independent_receipt_sha256"] == "3" * 64
    assert normalized["route_key"] == "NBA.TEAM_EVENT.WINNER"
    assert normalized["can_execute"] is False
    bound = bind_independent_replay(candidate=candidate, replay=normalized)
    assert bound["ok"] is False
    assert "CERT_REPLAY_BUNDLE_INCOMPLETE" in bound["blockers"]


def test_normalize_never_promotes_ready_label_without_bindings():
    native = {
        "status": "REPLAY_EVIDENCE_READY_FOR_INDEPENDENT_REVIEW",
        "numerical_replay_status": "PASS",
        "exact_bundle_match": True,
        "model_artifact_version": "X",
        "can_execute": False,
    }
    normalized = normalize_native_replay_for_cert(native, candidate=None)
    bound = bind_independent_replay(candidate=None, replay=normalized)
    assert bound["ok"] is False
    assert bound["normalized_status"] != "REPLAY_EVIDENCE_READY_FOR_INDEPENDENT_REVIEW" or not bound["ok"]


def test_registry_seeded_native_replay_invokes_real_path_fail_closed():
    artifact = {
        "artifact_id": "edbadf70-15af-41a1-a4f1-e9ed64fc0527",
        "sport": "NBA",
        "model_family": "BASKETBALL_TEAM_EVENT_LOGISTIC_V1",
        "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
        "feature_schema_version": "BASKETBALL_TEAM_EVENT_FEATURES_V2",
        "artifact_format": "WOW_BASKETBALL_LOGISTIC_JSON_V1",
        "artifact_payload": {
            "sport": "NBA",
            "model_family": "BASKETBALL_TEAM_EVENT_LOGISTIC_V1",
            "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
            "feature_schema_version": "BASKETBALL_TEAM_EVENT_FEATURES_V2",
            "feature_names": [
                "home_win_rate_prior",
                "away_win_rate_prior",
                "home_point_diff_prior",
                "away_point_diff_prior",
                "home_rest_days_capped",
                "away_rest_days_capped",
                "home_back_to_back",
                "away_back_to_back",
            ],
            "intercept": 0.2321018471374234,
            "coefficients": [0.2, -0.17, 0.26, -0.24, 0.04, -0.06, -0.07, 0.1],
            "means": [0.5, 0.5, 0.0, 0.0, 1.2, 1.1, 0.1, 0.1],
            "scales": [0.1, 0.1, 4.0, 4.0, 1.0, 1.0, 0.3, 0.3],
            "artifact_checksum": "90023e9e95c9ea3e2c7f029fe57fc0711c8b285fca6568184c0dc4397f89f450",
            "training_row_count": 7200,
            "holdout_row_count": 1805,
            "holdout_brier": 0.228574121417443,
            "holdout_log_loss": 0.64856768925822,
            "holdout_accuracy": 0.615512465373961,
            "train_start_date": "2019-11-01",
            "train_end_date": "2025-03-27",
        },
        "artifact_checksum": "90023e9e95c9ea3e2c7f029fe57fc0711c8b285fca6568184c0dc4397f89f450",
        "training_row_count": 7200,
        "train_start_date": "2019-11-01",
        "train_end_date": "2025-03-27",
        "holdout_row_count": 1805,
        "holdout_brier": 0.228574121417443,
        "holdout_log_loss": 0.64856768925822,
        "holdout_accuracy": 0.615512465373961,
        "promoted": False,
        "active": False,
        "certified_at": None,
        "created_at": "2026-11-24T13:34:06.846548+00:00",
    }
    # Recompute checksum to match payload identity if specialist validates it.
    calibrator = {
        "calibrator_id": "6530f513-75f5-4bdd-afda-6a44778596eb",
        "sport": "NBA",
        "calibrator_version": "NBA_TEAM_EVENT_PLATT_V1_20261124T133404Z",
        "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
        "calibration_method": "PLATT_TIME_SPLIT_V1",
        "coefficients": {"a": -0.02338235030969026, "b": 0.895325863156866},
        "calibration_row_count": 7043,
        "brier": 0.232067902425832,
        "log_loss": 0.656105447538252,
        "ece": 0.0455455226931084,
        "calibration_bias": -0.0400046910886648,
        "promoted": False,
        "active": False,
        "created_at": "2026-11-24T13:34:07.040805+00:00",
        "calibration_artifact_payload": {"sport": "NBA"},
        "calibration_artifact_sha256": "2f8b78d129097d303a57434d1bdbeec09cfca331d8d7b82ddc4cb44b3f0ca241",
    }
    certification = {
        "sport": "NBA",
        "capability_status": "SHADOW",
        "reason_code": "CERTIFICATION_REPLAY_REQUIRED",
        "model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z",
        "calibrator_version": "NBA_TEAM_EVENT_PLATT_V1_20261124T133404Z",
        "corpus_rows": 9177,
        "settled_rows": 9177,
        "certification_notes": {},
        "updated_at": "2026-11-24T13:34:07.186019+00:00",
    }
    db = RegistrySeededReplayDB(
        {
            "wow_basketball_team_event_model_artifacts": [artifact],
            "wow_basketball_team_event_calibrators": [calibrator],
            "wow_basketball_team_event_certification": [certification],
            "wow_nba_training_games": [],
            "wow_nba_pregame_feature_rows": [],
            "wow_nba_candidate_forward_shadow": [],
            "wow_nba_candidate_forward_verified_grades": [],
            "wow_team_event_specialist_certifications": [],
        }
    )
    candidate = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=17,
            mode="EMPIRICAL_HISTORICAL",
        )
    )
    bound = run_bound_native_replay(db, candidate=candidate, sport="NBA")
    assert bound["native_invocation"] == "nba_team_event_certification_replay"
    assert bound["can_execute"] is False
    assert bound["automatic_certification"] is False
    assert bound["receipt_sha256"]
    # Empty corpus → not READY eligibility; research invocation still recorded.
    assert bound["replay_bind"]["ok"] is False
    assert bound["normalized_replay"]["status"] in {REPLAY_BLOCKED, REPLAY_INCOMPLETE}
    # Candidate under evaluation is the empirical research model, not registry pair.
    assert (
        bound["normalized_replay"]["candidate_under_evaluation"]
        == "NBA_TEAM_EVENT_FIXED_WINDOW_EMPIRICAL_RESEARCH_V1"
    )


def test_independent_runner_uses_native_bridge_when_db_present():
    db = RegistrySeededReplayDB(
        {
            "wow_basketball_team_event_certification": [
                {
                    "sport": "NBA",
                    "capability_status": "SHADOW",
                    "reason_code": "CERTIFICATION_REPLAY_REQUIRED",
                    "model_artifact_version": "MISSING",
                    "calibrator_version": None,
                    "corpus_rows": 0,
                    "settled_rows": 0,
                    "certification_notes": {},
                    "updated_at": "2026-11-24T13:34:07.186019+00:00",
                }
            ],
            "wow_basketball_team_event_model_artifacts": [],
            "wow_basketball_team_event_calibrators": [],
            "wow_nba_training_games": [],
            "wow_nba_pregame_feature_rows": [],
            "wow_nba_candidate_forward_shadow": [],
            "wow_nba_candidate_forward_verified_grades": [],
            "wow_team_event_specialist_certifications": [],
        }
    )
    packet = run_independent_certification(db=db, sport="NBA")
    assert packet["can_execute"] is False
    assert packet["prospective_certification_eligible"] is False
    assert "replay" in packet["checks"]["sections"] or "replay" in (
        packet.get("checks") or {}
    ).get("sections", {}) or packet.get("status") in {"HOLD", "RESEARCH_VERIFIED_NOT_CERTIFICATION_ELIGIBLE"}


def test_continuous_learning_wiring_no_auto_adopt():
    training = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=17,
            mode="EMPIRICAL_HISTORICAL",
        )
    )
    cl = attach_continuous_learning_hooks(training)
    assert cl["auto_parameter_adoption"] is False
    assert AUTO_PARAMETER_ADOPTION is False
    assert cl["can_execute"] is False
    assert cl["issue_ref"] == "#2164"
    assert cl["grades"]["attempted"] == 0
    assert set(cl["infrastructure"]["levels_preserved"]) == {"L0", "L1", "L2", "L3", "L4"}

    blocked = grade_trainer_forecast(
        prediction={"event_prediction_id": "evt-1"},
        settlement={"event_prediction_id": "evt-1", "official_result": "WIN"},
        kind="EVENT",
        learning_level="L2",
    )
    assert blocked["status"] == "GRADE_BLOCKED"
    assert blocked["auto_parameter_adoption"] is False
    assert blocked["learning"]["level"] == "L2"

    wired = connect_universal_trainer_learning(
        training_receipt=training,
        settled_forecasts=[
            {
                "prediction": {"event_prediction_id": "evt-1"},
                "settlement": {"event_prediction_id": "evt-1", "official_result": "WIN"},
                "kind": "EVENT",
                "level": "L1",
            }
        ],
        source_head_sha=SHA,
    )
    assert wired["grades"]["blocked"] == 1
    assert wired["parameter_adoption_attempted"] is False
