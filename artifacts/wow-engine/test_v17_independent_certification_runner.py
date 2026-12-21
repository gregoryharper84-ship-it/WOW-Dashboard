"""WOW-MTCE-001 independent certification runner proofs (Phase 2 CERT-001..005)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from v17.independent_certification_runner import (
    REPLAY_BLOCKED,
    REPLAY_INCOMPLETE,
    REPLAY_READY,
    assess_certification_eligibility,
    assess_prospective_integrity,
    bind_independent_replay,
    detect_row_leakage,
    run_independent_certification,
    verify_calibration_and_bounds,
    verify_candidate_receipt,
)
from v17.universal_inhouse_trainer import DEFAULT_SEED, RouteIdentity, TrainRequest, run_training


SHA = "c" * 40


def _candidate():
    return run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            mode="RESEARCH_FIXTURE",
        )
    )


def _paired_rows(*, second_cohort: str = "PROSPECTIVE_HOLDOUT", pregame_attested: bool = False):
    """Challenger evaluator requires HISTORICAL_REPLAY + PROSPECTIVE_HOLDOUT labels.

    CERT-004 treats PROSPECTIVE_HOLDOUT without pregame attestation as ineligible.
    """
    rows = []
    for i in range(40):
        cohort = "HISTORICAL_REPLAY" if i < 20 else second_cohort
        y = i % 2
        inc = 0.35 if y == 0 else 0.65
        ch = 0.25 if y == 0 else 0.75
        row = {
            "row_id": f"row-{i:02d}",
            "market_family": "NBA_WINNER",
            "cohort": cohort,
            "incumbent_p": inc,
            "challenger_p": ch,
            "outcome": y,
            "forecast_at": f"2025-01-{(i % 28) + 1:02d}T18:00:00+00:00",
            "settled_at": f"2025-01-{(i % 28) + 1:02d}T21:00:00+00:00",
        }
        if pregame_attested and cohort == "PROSPECTIVE_HOLDOUT":
            row["immutable_pregame_receipt"] = True
            row["pregame_forecast_attested"] = True
        rows.append(row)
    return rows


def _clean_training_rows():
    """Synthetic leakage rows bound to NBA.TEAM_EVENT.WINNER (CERT-001)."""
    return [
        {
            "event_id": row["event_id"],
            "row_id": row["event_id"],
            "sport": "NBA",
            "surface": "TEAM_EVENT",
            "market": "WINNER",
            "route_key": "NBA.TEAM_EVENT.WINNER",
            "feature_snapshot_id": row.get("feature_snapshot_id") or f"fs-{row['event_id']}",
            "candidate_artifact_version": row.get("candidate_artifact_version")
            or "NBA_TEAM_EVENT_RESEARCH_FIXTURE_V1",
            "feature_as_of": row["feature_as_of"],
            "event_start_time": row["event_start_time"],
            "synthetic_fixture": True,
        }
        for row in __import__(
            "v17.universal_inhouse_trainer", fromlist=["build_nba_team_event_research_fixture"]
        ).build_nba_team_event_research_fixture(n=300)[:20]
    ]


def test_verify_valid_candidate_receipt():
    result = verify_candidate_receipt(_candidate())
    assert result["status"] == "CANDIDATE_RECEIPT_VERIFIED"
    assert result["checks"]["inertness_preserved"] is True
    assert result["can_execute"] is False
    assert result["automatic_promotion"] is False


def test_tampered_receipt_hash_fails():
    candidate = dict(_candidate())
    candidate["receipt_sha256"] = "d" * 64
    result = verify_candidate_receipt(candidate)
    assert result["status"] == "HOLD"
    assert result["code"] == "CERT_CANDIDATE_RECEIPT_INVALID"


def test_execution_flag_fails_inertness():
    candidate = dict(_candidate())
    candidate["can_execute"] = True
    result = verify_candidate_receipt(candidate)
    assert result["status"] == "HOLD"


def test_cert001_leakage_empty_and_missing_fail_closed():
    empty = detect_row_leakage([])
    assert empty["leakage_free"] is False
    assert empty["code"] == "CERT_LEAKAGE_EMPTY_ROWS"
    missing = detect_row_leakage(None)
    assert missing["leakage_free"] is False
    assert missing["code"] == "CERT_LEAKAGE_INPUTS_MISSING"
    no_ts = detect_row_leakage([{"row_id": "missing"}])
    assert no_ts["leakage_free"] is False
    assert any("MISSING_TIMESTAMP" in r or "MISSING_ROW" in r for r in no_ts["typed_reasons"]) or no_ts[
        "typed_reasons"
    ]


def test_cert001_naive_and_offset_and_forecast_substitute():
    naive = detect_row_leakage(
        [
            {
                "event_id": "n1",
                "feature_as_of": "2025-01-01T12:00:00",
                "event_start_time": "2025-01-01T18:00:00Z",
            }
        ]
    )
    assert naive["leakage_free"] is False
    assert any("NAIVE_TIMESTAMP" in r for r in naive["typed_reasons"])

    # Different offsets must compare as aware UTC, not lexicographic strings.
    offset_ok = detect_row_leakage(
        [
            {
                "event_id": "o1",
                "feature_as_of": "2025-01-01T07:00:00-05:00",
                "event_start_time": "2025-01-01T18:00:00Z",
            }
        ]
    )
    assert offset_ok["leakage_free"] is True

    forged = detect_row_leakage(
        [
            {
                "event_id": "f1",
                "feature_as_of": "2025-01-01T19:00:00Z",
                "event_start_time": "2025-01-01T18:00:00Z",
            }
        ]
    )
    assert forged["leakage_free"] is False
    assert forged["leakage_violations"] == ["f1"]

    sub = detect_row_leakage(
        [
            {
                "event_id": "s1",
                "feature_as_of": "2025-01-01T12:00:00Z",
                "forecast_at": "2025-01-01T18:00:00Z",
            }
        ]
    )
    assert sub["leakage_free"] is False
    assert any("FORECAST_AT_SUBSTITUTED" in r for r in sub["typed_reasons"])


def test_cert001_duplicate_identity_fails():
    rows = [
        {
            "event_id": "dup",
            "feature_as_of": "2025-01-01T12:00:00Z",
            "event_start_time": "2025-01-01T18:00:00Z",
        },
        {
            "event_id": "dup",
            "feature_as_of": "2025-01-02T12:00:00Z",
            "event_start_time": "2025-01-02T18:00:00Z",
        },
    ]
    result = detect_row_leakage(rows)
    assert result["leakage_free"] is False
    assert "dup" in result["duplicate_row_ids"]


def test_leakage_detection_clean_path():
    clean = [
        {
            "event_id": "e1",
            "feature_as_of": "2025-01-01T12:00:00Z",
            "event_start_time": "2025-01-01T18:00:00Z",
        }
    ]
    assert detect_row_leakage(clean)["leakage_free"] is True


def test_end_to_end_independent_certification_research_pass():
    candidate = _candidate()
    result = run_independent_certification(
        candidate=candidate,
        paired_rows=_paired_rows(),
        training_rows=_clean_training_rows(),
    )
    assert result["status"] == "INDEPENDENT_CERTIFICATION_PASS_RESEARCH"
    assert result["can_execute"] is False
    assert result["automatic_certification"] is False
    assert result["prospective_certification_eligible"] is False
    assert result["production_acceptance_status"] == "NOT_PERFORMED"
    assert result["checks"]["research_fixture_only"] is True
    blockers = result["certification_eligibility"]["blockers"]
    assert "CERT_EMPIRICAL_EVIDENCE_REQUIRED" in blockers
    assert any("REPLAY" in b for b in blockers)
    assert any("CALIBRATION" in b or "LOWER_BOUND" in b for b in blockers)
    assert len(result["certification_receipt_sha256"]) == 64


def test_cert005_hold_never_marks_prospective_eligible():
    candidate = dict(_candidate())
    candidate["receipt_sha256"] = "a" * 64
    result = run_independent_certification(
        candidate=candidate,
        paired_rows=_paired_rows(),
        training_rows=_clean_training_rows(),
        replay_override={"status": REPLAY_READY, "numerical_replay_status": "PASS", "exact_bundle_match": True},
    )
    assert result["status"] == "HOLD"
    assert result["prospective_certification_eligible"] is False
    assert result["certification_eligibility"]["eligible"] is False


def test_cert002_mismatched_replay_artifact_blocked():
    candidate = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=DEFAULT_SEED,
            mode="EMPIRICAL_HISTORICAL",
        )
    )
    replay = {
        "status": REPLAY_READY,
        "numerical_replay_status": "PASS",
        "exact_bundle_match": True,
        "model_artifact_version": "SOME_OTHER_REGISTERED_MODEL",
        "artifact_checksum": "1" * 64,
    }
    bound = bind_independent_replay(candidate=candidate, replay=replay)
    assert bound["ok"] is False
    assert "CERT_REPLAY_CANDIDATE_VERSION_MISMATCH" in bound["blockers"]


def test_cert002_failed_replay_status_blocked():
    bound = bind_independent_replay(
        candidate=None,
        replay={"status": "FAILED", "numerical_replay_status": "FAILED"},
    )
    assert bound["ok"] is False
    assert bound["code"]


def test_cert003_boolean_flags_insufficient():
    forged = {
        "evidence": {"calibration_evidence": True, "lower_bound_evidence": True, "evidence_kind": "EMPIRICAL"},
        "artifact": {"calibrator_payload": {"method": "NONE_RAW_ONLY_RESEARCH"}},
    }
    result = verify_calibration_and_bounds(forged)
    assert result["status"] == "HOLD"
    assert "CERT_CALIBRATION_BOOLEAN_WITHOUT_ARTIFACT" in result["blockers"] or "CERT_CALIBRATION_EVIDENCE_REQUIRED" in result["blockers"]


def test_cert004_prospective_mislabeled_retrospective_blocked():
    candidate = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=DEFAULT_SEED,
            mode="EMPIRICAL_HISTORICAL",
        )
    )
    result = run_independent_certification(
        candidate=candidate,
        paired_rows=_paired_rows(second_cohort="PROSPECTIVE_HOLDOUT"),
        training_rows=_clean_training_rows(),
    )
    assert result["status"] == "INDEPENDENT_CERTIFICATION_PASS_RESEARCH"
    assert result["prospective_certification_eligible"] is False
    blockers = result["certification_eligibility"]["blockers"]
    assert any("PROSPECTIVE" in b or "RETROSPECTIVE" in b for b in blockers)


def test_cert005_no_policy_comparison_blocks_eligibility():
    candidate = _candidate()
    eligibility = assess_certification_eligibility(
        candidate=candidate,
        leakage=detect_row_leakage(_clean_training_rows()),
        comparison={
            "status": "COMPARISON_COMPLETE",
            "champion_challenger": {"recommendation": "SHADOW_ONLY_NO_APPROVED_POLICY"},
        },
        replay={"status": REPLAY_READY, "numerical_replay_status": "PASS", "exact_bundle_match": True},
        receipt_ok=True,
    )
    assert eligibility["eligible"] is False
    assert "CERT_COMPARISON_NO_APPROVED_POLICY" in eligibility["blockers"]


def test_empirical_candidate_still_not_auto_certification_eligible_without_gates():
    candidate = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=DEFAULT_SEED,
            mode="EMPIRICAL_HISTORICAL",
        )
    )
    assert candidate["status"] == "EMPIRICAL_CANDIDATE_TRAINED"
    assert candidate["artifact"]["metrics"].get("raw_brier") is not None
    result = run_independent_certification(
        candidate=candidate,
        paired_rows=_paired_rows(),
        training_rows=_clean_training_rows(),
    )
    assert result["status"] == "INDEPENDENT_CERTIFICATION_PASS_RESEARCH"
    assert result["prospective_certification_eligible"] is False
    blockers = result["certification_eligibility"]["blockers"]
    assert any("REPLAY" in b for b in blockers)
    assert any("CALIBRATION" in b or "LOWER_BOUND" in b for b in blockers)
    assert result["automatic_certification"] is False
    assert result["automatic_promotion"] is False


def test_no_inputs_holds():
    result = run_independent_certification()
    assert result["status"] == "HOLD"
    assert result["code"] == "CERT_NO_INPUTS"
    assert result["prospective_certification_eligible"] is False


def test_nba_prop_candidate_receipt_verified():
    candidate = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "PROP", "POINTS"),
            source_head_sha=SHA,
            mode="RESEARCH_FIXTURE",
        )
    )
    result = verify_candidate_receipt(candidate)
    assert result["status"] == "CANDIDATE_RECEIPT_VERIFIED"
    assert result["checks"]["prop_lane_declared"] is True
    assert result["checks"]["prop_offers_not_authentic"] is True
    assert result["checks"]["holdout_sample_present"] is True
    assert result["can_execute"] is False


def test_replay_blocked_constant_exported():
    assert REPLAY_BLOCKED == "NUMERICAL_REPLAY_BLOCKED"
    assert REPLAY_READY == "REPLAY_EVIDENCE_READY_FOR_INDEPENDENT_REVIEW"


# ---------------------------------------------------------------------------
# Phase 3 — 24 stress cases from PR comment 7445378168 (synthetic fixtures).
# 9 expected rejects preserved; 15 previously-permissive paths must now HOLD.
# ---------------------------------------------------------------------------

_H64 = "a" * 64
_H64B = "b" * 64


def _synthetic_candidate_for_calib(**calibrator_overrides):
    """Synthetic candidate labeled for CERT-003 stress only."""
    payload = {
        "model_artifact_version": "TEST_MODEL",
        "artifact_sha256": _H64,
        "dataset_hash": _H64,
        "calibrator_payload": {
            "method": "PLATT",
            "calibrator_version": "TEST_CAL",
            "model_artifact_version": "TEST_MODEL",
            "dataset_hash": _H64,
            "calibration_row_count": 200,
            "chronological_separation": True,
            "brier": 0.23,
            "log_loss": 0.55,
            "independent_verification_receipt": "synth-calib-receipt",
            "lower_bound": {
                "method": "DATE_CLUSTER_BOOTSTRAP_CI",
                "reliability_attested": True,
                "independent_bound_receipt": "synth-bound-receipt",
            },
            **calibrator_overrides,
        },
        "metrics": {"raw_brier": 0.23, "test_n": 200},
    }
    return {
        "evidence": {
            "evidence_kind": "EMPIRICAL",
            "evidence_class": "SYNTHETIC_STRESS_FIXTURE",
            "synthetic_fixture": True,
        },
        "artifact": payload,
        "synthetic_fixture": True,
    }


def _full_replay_for(candidate):
    artifact = candidate.get("artifact") or {}
    evidence = candidate.get("evidence") or {}
    route = candidate.get("route") or {"sport": "NBA", "surface": "TEAM_EVENT", "market": "WINNER"}
    replay = {
        "status": REPLAY_READY,
        "numerical_replay_status": "PASS",
        "exact_bundle_match": True,
        "model_artifact_version": artifact.get("model_artifact_version")
        or (artifact.get("artifact_payload") or {}).get("model_artifact_version"),
        "artifact_checksum": artifact.get("artifact_sha256") or artifact.get("artifact_checksum"),
        "training_dataset_hash": artifact.get("dataset_hash") or evidence.get("dataset_hash"),
        "training_code_sha": artifact.get("code_hash") or evidence.get("code_hash") or _H64,
        "calibrator_version": "TEST_CAL",
        "calibrator_digest": _H64B,
        "route_key": f"{route.get('sport')}.{route.get('surface')}.{route.get('market')}",
        "feature_schema_version": "TEAM_EVENT_V1",
        "independent_receipt_sha256": _H64B,
        "synthetic_fixture": True,
    }

    # Synthetic full-corpus proof for the positive binding fixture only.
    # This is not a live source receipt and cannot be used for certification.
    if route.get("sport") == "NBA" and route.get("surface") == "TEAM_EVENT":
        from test_nba_raw_source_acceptance import fixture, digest

        _, raw = fixture()
        scope = raw["raw_source_release_evidence"]
        identity = raw["replay_evidence_identity"]
        replay["model_artifact_id"] = scope["artifact_id"]
        for field in ("model_artifact_version", "artifact_checksum", "training_dataset_hash", "training_code_sha"):
            scope[field] = replay[field]
        for field in ("model_artifact_version", "artifact_checksum", "calibrator_version"):
            identity[field] = replay[field]
        identity["calibrator_sha256_observed"] = replay["calibrator_digest"]
        raw["raw_source_release_evidence_sha256"] = identity["raw_source_release_evidence_sha256"] = digest(scope)
        raw["replay_evidence_sha256"] = raw["independent_receipt_sha256"] = digest(identity)
        for field in (
            "raw_source_proof_kind", "raw_source_release_evidence", "raw_source_release_evidence_sha256",
            "replay_evidence_identity", "replay_evidence_sha256", "independent_receipt_sha256",
        ):
            replay[field] = raw[field]
    return replay


def test_stress_cert002_expected_rejects_missing_failed_incomplete_wrong_model():
    """9 expected rejects include these 4 CERT-002 paths (synthetic)."""
    assert bind_independent_replay(candidate=None, replay=None)["ok"] is False
    assert bind_independent_replay(
        candidate=None, replay={"status": "FAILED", "numerical_replay_status": "FAILED"}
    )["ok"] is False
    assert bind_independent_replay(
        candidate=None, replay={"status": REPLAY_INCOMPLETE, "numerical_replay_status": "PASS"}
    )["ok"] is False
    candidate = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=DEFAULT_SEED,
            mode="EMPIRICAL_HISTORICAL",
        )
    )
    bad = _full_replay_for(candidate)
    bad["model_artifact_version"] = "SOME_OTHER_REGISTERED_MODEL"
    bound = bind_independent_replay(candidate=candidate, replay=bad)
    assert bound["ok"] is False
    assert "CERT_REPLAY_CANDIDATE_VERSION_MISMATCH" in bound["blockers"]


def test_stress_cert002_ready_without_model_checksum_numerical_rejected():
    """Unexpected #1: READY + exact_bundle_match without model/checksum/numerical."""
    bound = bind_independent_replay(
        candidate={"artifact": {"model_artifact_version": "M", "artifact_sha256": _H64, "dataset_hash": _H64}},
        replay={"status": REPLAY_READY, "exact_bundle_match": True, "synthetic_fixture": True},
    )
    assert bound["ok"] is False
    assert bound["blockers"]
    assert "CERT_NUMERICAL_REPLAY_NOT_PASS" in bound["blockers"]


def test_stress_cert002_ready_pass_without_exact_bundle_rejected():
    """Unexpected #2: READY + model/checksum/PASS but no exact_bundle_match."""
    candidate = {
        "route": {"sport": "NBA", "surface": "TEAM_EVENT", "market": "WINNER"},
        "artifact": {
            "model_artifact_version": "M1",
            "artifact_sha256": _H64,
            "dataset_hash": _H64,
            "code_hash": _H64,
        },
        "synthetic_fixture": True,
    }
    replay = _full_replay_for(candidate)
    del replay["exact_bundle_match"]
    bound = bind_independent_replay(candidate=candidate, replay=replay)
    assert bound["ok"] is False
    assert "CERT_REPLAY_EXACT_BUNDLE_REQUIRED" in bound["blockers"]


def test_stress_cert002_ready_bundle_without_numerical_rejected():
    """Unexpected #3: READY matching model/checksum/bundle without numerical status."""
    candidate = {
        "route": {"sport": "NBA", "surface": "TEAM_EVENT", "market": "WINNER"},
        "artifact": {
            "model_artifact_version": "M1",
            "artifact_sha256": _H64,
            "dataset_hash": _H64,
            "code_hash": _H64,
        },
        "synthetic_fixture": True,
    }
    replay = _full_replay_for(candidate)
    replay["numerical_replay_status"] = ""
    bound = bind_independent_replay(candidate=candidate, replay=replay)
    assert bound["ok"] is False
    assert "CERT_NUMERICAL_REPLAY_NOT_PASS" in bound["blockers"]


def test_stress_cert002_ready_pass_bundle_checksum_missing_bindings_rejected():
    """Unexpected #4: READY/PASS/bundle/checksum but absent model/dataset/calibrator bindings."""
    bound = bind_independent_replay(
        candidate={"artifact": {"artifact_sha256": _H64, "dataset_hash": _H64}, "synthetic_fixture": True},
        replay={
            "status": REPLAY_READY,
            "numerical_replay_status": "PASS",
            "exact_bundle_match": True,
            "artifact_checksum": _H64,
            "synthetic_fixture": True,
        },
    )
    assert bound["ok"] is False
    assert "CERT_REPLAY_MODEL_IDENTITY_REQUIRED" in bound["blockers"]
    assert "CERT_REPLAY_TRAINING_DATASET_HASH_REQUIRED" in bound["blockers"]
    assert "CERT_REPLAY_CALIBRATOR_IDENTITY_REQUIRED" in bound["blockers"]


def test_stress_cert002_ready_pass_wrong_training_dataset_hash_rejected():
    """Unexpected #5: READY/PASS/matching version/checksum/bundle, different training_dataset_hash."""
    candidate = {
        "route": {"sport": "NBA", "surface": "TEAM_EVENT", "market": "WINNER"},
        "artifact": {
            "model_artifact_version": "M1",
            "artifact_sha256": _H64,
            "dataset_hash": _H64,
            "code_hash": _H64,
        },
        "synthetic_fixture": True,
    }
    replay = _full_replay_for(candidate)
    replay["training_dataset_hash"] = _H64B
    bound = bind_independent_replay(candidate=candidate, replay=replay)
    assert bound["ok"] is False
    assert "CERT_REPLAY_TRAINING_DATASET_HASH_MISMATCH" in bound["blockers"]


def test_stress_cert002_fully_bound_positive_path_reachable():
    """Legitimate positive fully-bound replay path remains reachable (synthetic)."""
    candidate = {
        "route": {"sport": "NBA", "surface": "TEAM_EVENT", "market": "WINNER"},
        "artifact": {
            "model_artifact_version": "M1",
            "artifact_sha256": _H64,
            "dataset_hash": _H64,
            "code_hash": _H64,
        },
        "synthetic_fixture": True,
    }
    bound = bind_independent_replay(candidate=candidate, replay=_full_replay_for(candidate))
    assert bound["ok"] is True
    assert bound["blockers"] == []


def test_stress_cert003_expected_empty_boolean_raw_hold():
    """Expected CERT-003 rejects: empty, booleans-only, raw-only."""
    assert verify_calibration_and_bounds({})["status"] == "HOLD"
    assert verify_calibration_and_bounds(
        {"evidence": {"calibration_evidence": True, "lower_bound_evidence": True}, "artifact": {}}
    )["status"] == "HOLD"
    assert verify_calibration_and_bounds(
        {"artifact": {"calibrator_payload": {"method": "NONE_RAW_ONLY_RESEARCH"}}, "synthetic_fixture": True}
    )["status"] == "HOLD"


def test_stress_cert003_unknown_method_rejected():
    """Unexpected: unknown method previously verified."""
    result = verify_calibration_and_bounds(_synthetic_candidate_for_calib(method="UNKNOWN_MAGIC"))
    assert result["status"] == "HOLD"
    assert "CERT_CALIBRATION_METHOD_UNSUPPORTED" in result["blockers"]


def test_stress_cert003_wrong_model_binding_rejected():
    """Unexpected: wrong-model binding previously verified."""
    result = verify_calibration_and_bounds(
        _synthetic_candidate_for_calib(model_artifact_version="OTHER_MODEL")
    )
    assert result["status"] == "HOLD"
    assert "CERT_CALIBRATOR_MODEL_BINDING_MISMATCH" in result["blockers"]


def test_stress_cert003_negative_and_nan_brier_rejected():
    """Unexpected: negative / NaN Brier previously verified."""
    neg = verify_calibration_and_bounds(_synthetic_candidate_for_calib(brier=-0.1))
    assert neg["status"] == "HOLD"
    assert any("OUT_OF_RANGE" in b or "NONFINITE" in b for b in neg["blockers"])
    nan = verify_calibration_and_bounds(_synthetic_candidate_for_calib(brier=float("nan")))
    assert nan["status"] == "HOLD"
    assert any("NONFINITE" in b for b in nan["blockers"])


def test_stress_cert003_reliability_gap_without_attestation_rejected():
    """Unexpected: reliability_gap=999 without attestation previously verified."""
    result = verify_calibration_and_bounds(
        _synthetic_candidate_for_calib(
            lower_bound={
                "method": "DATE_CLUSTER_BOOTSTRAP_CI",
                "reliability_gap": 999,
                "reliability_attested": False,
                "independent_bound_receipt": "x",
            }
        )
    )
    assert result["status"] == "HOLD"
    assert "CERT_LOWER_BOUND_RELIABILITY_UNVERIFIED" in result["blockers"]


def test_stress_cert003_malformed_sample_count_typed_hold():
    """Unexpected: malformed count raised ValueError; must be typed HOLD."""
    result = verify_calibration_and_bounds(
        _synthetic_candidate_for_calib(calibration_row_count="not numeric")
    )
    assert result["status"] == "HOLD"
    assert "CERT_CALIBRATION_SAMPLE_MALFORMED" in result["blockers"]


def test_stress_cert003_base_without_independent_receipt_rejected():
    """Unexpected: base PLATT artifact without independent receipts previously verified."""
    base = _synthetic_candidate_for_calib()
    del base["artifact"]["calibrator_payload"]["independent_verification_receipt"]
    del base["artifact"]["calibrator_payload"]["lower_bound"]["independent_bound_receipt"]
    result = verify_calibration_and_bounds(base)
    assert result["status"] == "HOLD"
    assert "CERT_CALIBRATION_INDEPENDENT_RECEIPT_REQUIRED" in result["blockers"]


def test_stress_cert004_empty_rows_not_pass():
    """Unexpected #1 CERT-004: empty rows must not PROSPECTIVE_INTEGRITY_PASS."""
    result = assess_prospective_integrity(candidate={"synthetic_fixture": True}, paired_rows=[])
    assert result["status"] == "HOLD"
    assert "CERT_PROSPECTIVE_COHORT_EMPTY" in result["blockers"]
    none_rows = assess_prospective_integrity(candidate={"synthetic_fixture": True}, paired_rows=None)
    assert none_rows["status"] == "HOLD"
    assert "CERT_PROSPECTIVE_COHORT_EMPTY" in none_rows["blockers"]


def test_stress_cert004_candidate_wide_boolean_insufficient():
    """Unexpected #2: candidate-wide immutable_pregame_receipt with unattested row."""
    result = assess_prospective_integrity(
        candidate={
            "evidence": {"immutable_pregame_receipt": True},
            "artifact": {"model_artifact_version": "M1"},
            "synthetic_fixture": True,
        },
        paired_rows=[
            {
                "cohort": "PROSPECTIVE_HOLDOUT",
                "row_id": "p1",
                "event_id": "e1",
                "outcome": 1,
                "synthetic_fixture": True,
            }
        ],
    )
    assert result["status"] == "HOLD"
    assert "CERT_PROSPECTIVE_CANDIDATE_WIDE_BOOLEAN_INSUFFICIENT" in result["blockers"]


def test_stress_cert004_flag_without_immutable_receipt_rejected():
    """Unexpected #3: per-row pregame_forecast_attested without immutable receipt."""
    result = assess_prospective_integrity(
        candidate={"artifact": {"model_artifact_version": "M1"}, "synthetic_fixture": True},
        paired_rows=[
            {
                "cohort": "PROSPECTIVE_HOLDOUT",
                "row_id": "p1",
                "event_id": "e1",
                "pregame_forecast_attested": True,
                "outcome": 1,
                "synthetic_fixture": True,
            }
        ],
    )
    assert result["status"] == "HOLD"
    assert "CERT_PROSPECTIVE_FLAG_WITHOUT_IMMUTABLE_RECEIPT" in result["blockers"]


def test_stress_cert004_expected_unattested_and_mislabeled_hold():
    """Expected CERT-004 rejects preserved."""
    unattested = assess_prospective_integrity(
        candidate={"synthetic_fixture": True},
        paired_rows=[{"cohort": "PROSPECTIVE_HOLDOUT", "event_id": "e1", "synthetic_fixture": True}],
    )
    assert unattested["status"] == "HOLD"
    mislabeled = assess_prospective_integrity(
        candidate={
            "evidence": {"evidence_class": "HISTORICAL_FIXED_WINDOW"},
            "synthetic_fixture": True,
        },
        paired_rows=[{"cohort": "PROSPECTIVE_HOLDOUT", "event_id": "e1", "synthetic_fixture": True}],
    )
    assert mislabeled["status"] == "HOLD"
    assert "CERT_RETROSPECTIVE_HOLDOUT_MISLABELED_PROSPECTIVE" in mislabeled["blockers"]


def test_stress_cert001_timestamp_alone_not_arbitrary_route():
    """CERT-001: timestamp pair alone must not authorize arbitrary route_key."""
    rows = [
        {
            "row_id": "only-ts",
            "feature_as_of": "2025-01-01T12:00:00Z",
            "event_start_time": "2025-01-01T18:00:00Z",
            "synthetic_fixture": True,
        }
    ]
    alone = detect_row_leakage(rows)
    assert alone["leakage_free"] is True  # no route requested
    with_route = detect_row_leakage(rows, route_key="NBA.TEAM_EVENT.WINNER")
    assert with_route["leakage_free"] is False
    assert any("MISSING_ROUTE_IDENTITY" in r for r in with_route["typed_reasons"])


def test_stress_cert005_prop_comparison_rejects_moneyline_eligibility():
    eligibility = assess_certification_eligibility(
        candidate={
            "route": {"sport": "NBA", "surface": "TEAM_EVENT", "market": "WINNER"},
            "evidence": {
                "evidence_kind": "EMPIRICAL",
                "dataset_hash": _H64,
                "code_hash": _H64,
                "dataset_hash_bound": True,
                "code_hash_bound": True,
                "dataset_pin_sha256": _H64,
                "code_pin_sha256": _H64,
            },
            "artifact": {"dataset_hash": _H64, "code_hash": _H64},
            "can_execute": False,
            "automatic_certification": False,
            "automatic_promotion": False,
            "synthetic_fixture": True,
        },
        leakage={"leakage_free": True},
        comparison={
            "status": "COMPARISON_COMPLETE",
            "champion_challenger": {
                "recommendation": "KEEP_INCUMBENT",
                "market_family": "NBA_PROP_POINTS",
                "policy": {"status": "APPROVED", "policy_id": "p1", "approved_by": "reviewer"},
                "cohorts": {"HISTORICAL_REPLAY": {"n": 20}, "PROSPECTIVE_HOLDOUT": {"n": 20}},
                "identical_cutoffs": True,
                "incumbent_artifact_version": "I1",
                "challenger_artifact_version": "C1",
            },
        },
        replay=None,
        receipt_ok=True,
    )
    assert eligibility["eligible"] is False
    assert "CERT_COMPARISON_PROP_FOR_MONEYLINE" in eligibility["blockers"]
