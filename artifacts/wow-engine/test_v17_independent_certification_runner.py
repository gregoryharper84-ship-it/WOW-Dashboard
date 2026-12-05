"""WOW-MTCE-001 independent certification runner proofs."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from v17.independent_certification_runner import (
    detect_row_leakage,
    run_independent_certification,
    verify_candidate_receipt,
)
from v17.universal_inhouse_trainer import RouteIdentity, TrainRequest, run_training


SHA = "c" * 40


def _candidate():
    return run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
        )
    )


def _paired_rows():
    rows = []
    for i in range(40):
        cohort = "HISTORICAL_REPLAY" if i < 20 else "PROSPECTIVE_HOLDOUT"
        y = i % 2
        # Challenger slightly better calibrated than incumbent.
        inc = 0.35 if y == 0 else 0.65
        ch = 0.25 if y == 0 else 0.75
        rows.append(
            {
                "row_id": f"row-{i:02d}",
                "market_family": "NBA_WINNER",
                "cohort": cohort,
                "incumbent_p": inc,
                "challenger_p": ch,
                "outcome": y,
                "forecast_at": f"2025-01-{(i % 28) + 1:02d}T18:00:00+00:00",
                "settled_at": f"2025-01-{(i % 28) + 1:02d}T21:00:00+00:00",
            }
        )
    return rows


def test_verify_valid_candidate_receipt():
    result = verify_candidate_receipt(_candidate())
    assert result["status"] == "CANDIDATE_RECEIPT_VERIFIED"
    assert result["checks"]["inertness_preserved"] is True
    assert result["can_execute"] is False
    assert result["automatic_promotion"] is False


def test_tampered_receipt_hash_fails():
    candidate = _candidate()
    candidate = dict(candidate)
    candidate["receipt_sha256"] = "d" * 64
    result = verify_candidate_receipt(candidate)
    assert result["status"] == "HOLD"
    assert result["code"] == "CERT_CANDIDATE_RECEIPT_INVALID"


def test_execution_flag_fails_inertness():
    candidate = dict(_candidate())
    candidate["can_execute"] = True
    # Hash will also mismatch, but inertness must fail regardless.
    result = verify_candidate_receipt(candidate)
    assert result["status"] == "HOLD"


def test_leakage_detection():
    clean = [
        {
            "event_id": "e1",
            "feature_as_of": "2025-01-01T12:00:00Z",
            "event_start_time": "2025-01-01T18:00:00Z",
        }
    ]
    dirty = [
        {
            "event_id": "e2",
            "feature_as_of": "2025-01-01T19:00:00Z",
            "event_start_time": "2025-01-01T18:00:00Z",
        }
    ]
    assert detect_row_leakage(clean)["leakage_free"] is True
    leaked = detect_row_leakage(dirty)
    assert leaked["leakage_free"] is False
    assert leaked["leakage_violations"] == ["e2"]


def test_end_to_end_independent_certification_research_pass():
    candidate = _candidate()
    result = run_independent_certification(
        candidate=candidate,
        paired_rows=_paired_rows(),
        training_rows=[
            {
                "event_id": row["event_id"],
                "feature_as_of": row["feature_as_of"],
                "event_start_time": row["event_start_time"],
            }
            for row in __import__(
                "v17.universal_inhouse_trainer", fromlist=["build_nba_team_event_research_fixture"]
            ).build_nba_team_event_research_fixture(n=300)[:20]
        ],
    )
    assert result["status"] == "INDEPENDENT_CERTIFICATION_PASS_RESEARCH"
    assert result["can_execute"] is False
    assert result["automatic_certification"] is False
    assert result["prospective_certification_eligible"] is False
    assert result["production_acceptance_status"] == "NOT_PERFORMED"
    assert result["checks"]["research_fixture_only"] is True
    assert "CERT_EMPIRICAL_EVIDENCE_REQUIRED" in result["certification_eligibility"]["blockers"]
    assert "CERT_INDEPENDENT_REPLAY_REQUIRED" in result["certification_eligibility"]["blockers"]
    assert "CERT_CALIBRATION_EVIDENCE_REQUIRED" in result["certification_eligibility"]["blockers"]
    assert "CERT_LOWER_BOUND_EVIDENCE_REQUIRED" in result["certification_eligibility"]["blockers"]
    assert len(result["certification_receipt_sha256"]) == 64


def test_empirical_candidate_still_not_auto_certification_eligible_without_gates():
    from v17.universal_inhouse_trainer import DEFAULT_SEED

    candidate = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=DEFAULT_SEED,
            mode="EMPIRICAL_HISTORICAL",
        )
    )
    assert candidate["status"] == "EMPIRICAL_CANDIDATE_TRAINED"
    result = run_independent_certification(candidate=candidate, paired_rows=_paired_rows())
    assert result["status"] == "INDEPENDENT_CERTIFICATION_PASS_RESEARCH"
    assert result["prospective_certification_eligible"] is False
    blockers = result["certification_eligibility"]["blockers"]
    assert "CERT_LEAKAGE_CHECK_REQUIRED" in blockers or "CERT_INDEPENDENT_REPLAY_REQUIRED" in blockers
    assert "CERT_CALIBRATION_EVIDENCE_REQUIRED" in blockers
    assert "CERT_LOWER_BOUND_EVIDENCE_REQUIRED" in blockers
    assert result["automatic_certification"] is False
    assert result["automatic_promotion"] is False


def test_no_inputs_holds():
    result = run_independent_certification()
    assert result["status"] == "HOLD"
    assert result["code"] == "CERT_NO_INPUTS"


def test_nba_prop_candidate_receipt_verified():
    candidate = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "PROP", "POINTS"),
            source_head_sha=SHA,
        )
    )
    result = verify_candidate_receipt(candidate)
    assert result["status"] == "CANDIDATE_RECEIPT_VERIFIED"
    assert result["checks"]["prop_lane_declared"] is True
    assert result["checks"]["prop_offers_not_authentic"] is True
    assert result["checks"]["holdout_sample_present"] is True
    assert result["can_execute"] is False
