"""WOW-MTCE-001 independent certification runner proofs (Phase 2 CERT-001..005)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from v17.independent_certification_runner import (
    REPLAY_BLOCKED,
    REPLAY_READY,
    assess_certification_eligibility,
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
    return [
        {
            "event_id": row["event_id"],
            "feature_as_of": row["feature_as_of"],
            "event_start_time": row["event_start_time"],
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
