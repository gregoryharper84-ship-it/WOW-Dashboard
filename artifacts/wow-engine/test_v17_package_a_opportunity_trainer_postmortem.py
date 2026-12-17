"""Package A regression tests: Milestones 3, 4, 5, and 6 (#3082).

Covers:
- M3: Cross-sport opportunity intelligence contracts (all 12 sports, shared contract,
      contradiction/future rejection, schema vs verified source coverage, unsupported HOLD).
- M4: Immutable training evidence manifest (dedup, earliest timestamp, settlement
      classification, post-cutoff leakage rejection, zero event overlap, reproducible digests).
- M5: Internal trainer handoff dispatcher (idempotency, normal-variance guard,
      CANARY_READY gating, offline research candidate creation without promotion).
- M6: Structured postmortem 11-category classification and 11-field learning handoff
      (no causal conclusion inferred solely from a losing prediction).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import uuid

import pytest

from research.wow_rvi_001.rvi_evidence_manifest import build_immutable_evidence_manifest
from v17.postmortem_learning_ledger import (
    POSTMORTEM_ROOT_CAUSE_CATEGORIES,
    build_structured_learning_handoff,
    classify_postmortem_root_cause,
)
from v17.postmortem_training_bridge import (
    build_postmortem_trainer_handoff,
    dispatch_trainer_handoff,
)
from v17.si_opportunity_contract import (
    CROSS_SPORT_CONTRACT_HOLD,
    CROSS_SPORT_CONTRACT_READY,
    CROSS_SPORT_OPPORTUNITY_SCHEMAS,
    validate_cross_sport_opportunity_contract,
)


def _valid_cross_sport_payload(sport: str) -> dict:
    spec = CROSS_SPORT_OPPORTUNITY_SCHEMAS[sport]
    return {
        "sport": sport,
        "participant_id": f"player-{sport.lower()}-1",
        "event_id": f"evt-{sport.lower()}-1",
        "team_regime": "TEAM_A_PRIMARY",
        "role_regime": "STARTER",
        "source_id": "verified-official-feed",
        "source_provenance_sha256": "a" * 64,
        "observed_at_utc": "2026-12-17T16:00:00Z",
        "available_at_utc": "2026-12-17T16:05:00Z",
        "forecast_cutoff_utc": "2026-12-17T18:00:00Z",
        "market_applicability": spec["supported_markets"][0],
        "freshness_status": "FRESH",
        "missingness_classification": "COMPLETE",
        "uncertainty": {"minutes_std": 2.5},
        "source_rights_authorized": True,
        "sport_metrics": {m: 1.0 for m in spec["required_metrics"]},
    }


# ── Milestone 3: Cross-sport opportunity intelligence ────────────────────────


@pytest.mark.parametrize("sport", sorted(CROSS_SPORT_OPPORTUNITY_SCHEMAS.keys()))
def test_m3_all_twelve_sports_validate_and_distinguish_schema_from_source_coverage(sport: str):
    res = validate_cross_sport_opportunity_contract(_valid_cross_sport_payload(sport))
    assert res["status"] == CROSS_SPORT_CONTRACT_READY
    assert res["schema_implemented"] is True
    assert res["probability_publishable"] is False
    assert res["can_execute"] is False
    assert res["terminal_authority"] == "V17_TERMINAL_REDUCER"
    if sport in {"NFL", "MLB"}:
        assert res["verified_source_coverage"] == "PREGAME_SNAPSHOTS_VERIFIED"
    elif sport == "NBA":
        assert res["verified_source_coverage"] == "PARTIAL_PREGAME_SNAPSHOTS_VERIFIED"
    else:
        assert res["verified_source_coverage"] == "SCHEMA_ONLY_SOURCE_UNVERIFIED"


def test_m3_rejects_future_information_contradictory_records_and_unsupported_sport_or_market():
    # Future information rejected
    future = _valid_cross_sport_payload("NBA")
    future["available_at_utc"] = "2026-12-17T19:00:00Z"
    res_fut = validate_cross_sport_opportunity_contract(future)
    assert res_fut["status"] == CROSS_SPORT_CONTRACT_HOLD
    assert "OPPORTUNITY_FUTURE_INFORMATION_REJECTED" in res_fut["blockers"]

    # Contradictory observation records rejected
    contra = _valid_cross_sport_payload("NFL")
    contra["observation_records"] = [
        {"participant_id": "p1", "metric": "snaps", "value": 55},
        {"participant_id": "p1", "metric": "snaps", "value": 12},
    ]
    res_con = validate_cross_sport_opportunity_contract(contra)
    assert res_con["status"] == CROSS_SPORT_CONTRACT_HOLD
    assert any("OPPORTUNITY_CONTRADICTORY_RECORD" in b for b in res_con["blockers"])

    # Unsupported sport held
    res_unsup = validate_cross_sport_opportunity_contract({"sport": "DARTS"})
    assert res_unsup["status"] == CROSS_SPORT_CONTRACT_HOLD
    assert "OPPORTUNITY_SPORT_UNSUPPORTED" in res_unsup["blockers"]

    # Unsupported market held
    bad_mkt = _valid_cross_sport_payload("NHL")
    bad_mkt["market_applicability"] = "PASSING_YARDS"
    res_mkt = validate_cross_sport_opportunity_contract(bad_mkt)
    assert res_mkt["status"] == CROSS_SPORT_CONTRACT_HOLD
    assert "OPPORTUNITY_MARKET_UNSUPPORTED" in res_mkt["blockers"]


# ── Milestone 4: Immutable training evidence manifest ──────────────────────


def test_m4_immutable_evidence_manifest_dedups_rejects_leakage_and_partitions_without_overlap():
    base_dt = datetime(2026, 11, 1, 18, 0, tzinfo=timezone.utc)
    raw = []
    raw_bytes = b'{"verified":"payload"}'
    raw_sha = sha256(raw_bytes).hexdigest()

    # 10 distinct chronological events, 6 settled rows per event (60 total) + 1 duplicate per event
    for e_idx in range(10):
        cutoff = base_dt + timedelta(days=e_idx)
        for p_idx in range(6):
            settlement = "WIN" if (e_idx + p_idx) % 2 == 0 else "LOSS"
            row = {
                "sport": "NFL",
                "event_id": f"nfl-evt-{e_idx:02d}",
                "player_id": f"p-{p_idx}",
                "stat_type": "RECEIVING_YARDS",
                "line": 55.5,
                "side": "MORE",
                "source_id": "nfl-official",
                "source_use_authorized": True,
                "source_sha256": raw_sha,
                "source_bytes": raw_bytes,
                "captured_at_utc": (cutoff - timedelta(hours=2)).isoformat(),
                "forecast_cutoff_utc": cutoff.isoformat(),
                "settlement_status": settlement,
                "settlement_source": "NFL_OFFICIAL_BOXSCORE",
            }
            raw.append(row)
        # Add later duplicate snapshot for p-0 (should collapse and preserve earlier capture time)
        dup = dict(raw[-6])
        dup["captured_at_utc"] = (cutoff - timedelta(hours=1)).isoformat()
        raw.append(dup)

    # Add 1 PUSH, 1 VOID, 1 DNP on event 9
    for st_idx, st in enumerate(("PUSH", "VOID", "DNP")):
        cutoff = base_dt + timedelta(days=9)
        raw.append({
            "sport": "NFL", "event_id": "nfl-evt-09", "player_id": f"special-{st_idx}",
            "stat_type": "RECEIVING_YARDS", "line": 40.0, "side": "MORE",
            "source_id": "nfl-official", "source_use_authorized": True,
            "captured_at_utc": (cutoff - timedelta(hours=2)).isoformat(),
            "forecast_cutoff_utc": cutoff.isoformat(),
            "settlement_status": st,
        })

    # Add 1 post-cutoff leakage row and 1 tampered source-bytes row (must be rejected)
    raw.append({
        "sport": "NFL", "event_id": "nfl-evt-09", "player_id": "leak-1",
        "stat_type": "RECEIVING_YARDS", "line": 40.5, "side": "MORE",
        "source_id": "nfl-official", "source_use_authorized": True,
        "captured_at_utc": (base_dt + timedelta(days=9, hours=1)).isoformat(),
        "forecast_cutoff_utc": (base_dt + timedelta(days=9)).isoformat(),
        "settlement_status": "WIN",
    })
    raw.append({
        "sport": "NFL", "event_id": "nfl-evt-09", "player_id": "tamper-1",
        "stat_type": "RECEIVING_YARDS", "line": 40.5, "side": "MORE",
        "source_id": "nfl-official", "source_use_authorized": True,
        "source_sha256": raw_sha, "source_bytes": b"tampered",
        "captured_at_utc": (base_dt + timedelta(days=8)).isoformat(),
        "forecast_cutoff_utc": (base_dt + timedelta(days=9)).isoformat(),
        "settlement_status": "WIN",
    })

    m1 = build_immutable_evidence_manifest(raw, min_settled_rows=50)
    m2 = build_immutable_evidence_manifest(raw, min_settled_rows=50)
    assert m1["reconciliation_exact"] is True
    assert m1["raw_snapshot_count"] == 75
    assert m1["rejected_count"] == 2
    assert m1["duplicate_collapsed_count"] == 10
    assert m1["deduplicated_observation_count"] == 63
    assert m1["settlement_counts"]["WIN"] == 30
    assert m1["settlement_counts"]["LOSS"] == 30
    assert m1["settlement_counts"]["PUSH"] == 1
    assert m1["settlement_counts"]["VOID"] == 1
    assert m1["settlement_counts"]["DNP"] == 1
    assert m1["partitions"]["event_overlap_count"] == 0
    assert m1["disposition"] == "READY_FOR_OFFLINE_RESEARCH"
    assert m1["corpus_sha256"] == m2["corpus_sha256"]
    assert m1["partition_digests"] == m2["partition_digests"]
    assert "POST_CUTOFF_LEAKAGE_REJECTED" in m1["rejected_reasons"]
    assert "SOURCE_BYTES_DIGEST_MISMATCH" in m1["rejected_reasons"]
    assert m1["can_execute"] is False
    assert m1["promotion_authorized"] is False

    # Insufficient evidence gets explicit typed disposition
    small = build_immutable_evidence_manifest(raw[:5], min_settled_rows=50)
    assert small["disposition"] == "INSUFFICIENT_EVIDENCE"


# ── Milestone 5: Internal trainer handoff activation & idempotency ─────────


def _sample_nba_routed_handoff():
    proposal = {
        "proposal_id": str(uuid.uuid4()),
        "trigger_id": "pm-run-001",
        "trigger_source": "POSTMORTEM_LEDGER",
        "proposal_type": "SPECIALIST_CHALLENGER",
        "target_key": "EVENT|NBA|NBA|OUTRIGHT_WINNER|WINNER|NBA_TEAM_EVENT_V1|art-1|cal-1|",
        "evidence_n": 120,
        "authority": "ADVISORY_ONLY",
        "can_execute": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "recipe": {"root_cause_category": "MATCHUP_ERROR"},
    }
    return build_postmortem_trainer_handoff(proposal)


def test_m5_trainer_dispatch_canary_ready_idempotency_and_normal_variance_guard():
    handoff = _sample_nba_routed_handoff()
    assert handoff["handoff_status"] == "ROUTED"
    assert handoff["trainer_route"] == "NBA.TEAM_EVENT.WINNER"

    # Build deterministic frozen chronological training rows
    rows = []
    base = datetime(2026, 10, 1, 18, 0, tzinfo=timezone.utc)
    for i in range(60):
        t = base + timedelta(days=i)
        rows.append({
            "event_id": f"nba-evt-{i:03d}",
            "event_start_time_utc": t.isoformat(),
            "captured_at_utc": (t - timedelta(hours=2)).isoformat(),
            "label": 1 if i % 2 == 0 else 0,
            "features": {"net_rating_diff": 4.0 if i % 2 == 0 else -4.0, "rest_diff": 1.0},
        })

    # 1. Without fitting authorization -> CANARY_READY (zero unauthorized dispatch)
    canary = dispatch_trainer_handoff(handoff, fitting_authorized=False, training_rows=rows)
    assert canary["dispatch_status"] == "CANARY_READY"
    assert canary["required_authorization"] == "OWNER_OFFLINE_FITTING_AUTHORIZATION_REQUIRED"
    assert canary["training_invoked"] is False
    assert canary["candidate_created"] is False
    assert canary["automatic_promotion"] is False
    assert canary["can_execute"] is False

    # 2. Idempotency: duplicate handoff_id skipped without creating duplicate candidate
    dup = dispatch_trainer_handoff(
        handoff,
        executed_handoff_ids=[handoff["handoff_id"]],
        fitting_authorized=True,
        training_rows=rows,
        source_head_sha="0" * 40,
    )
    assert dup["dispatch_status"] == "DUPLICATE_HANDOFF_SKIPPED"
    assert dup["training_invoked"] is False

    # 3. Normal statistical variance must NOT trigger retraining
    var_handoff = dict(handoff)
    var_handoff["root_cause_category"] = "NORMAL_STATISTICAL_VARIANCE"
    var_res = dispatch_trainer_handoff(
        var_handoff,
        fitting_authorized=True,
        training_rows=rows,
        source_head_sha="0" * 40,
    )
    assert var_res["dispatch_status"] == "HOLD"
    assert var_res["reason"] == "NO_RETRAIN_ON_NORMAL_STATISTICAL_VARIANCE"
    assert var_res["training_invoked"] is False


# ── Milestone 6: Postmortem 11-class classification & learning handoff ─────


def test_m6_postmortem_taxonomy_and_no_causal_conclusion_from_single_loss():
    assert len(POSTMORTEM_ROOT_CAUSE_CATEGORIES) == 11

    # Single losing prediction must NOT infer systematic model error
    single_loss = classify_postmortem_root_cause(
        proposed_category="CALIBRATION_ERROR",
        supporting_evidence=[{"prediction_id": "pred-1", "official_result": "LOSS"}],
        cohort_n=1,
        min_systematic_n=15,
    )
    assert single_loss["resolved_category"] == "NORMAL_STATISTICAL_VARIANCE"
    assert single_loss["trainer_eligibility"] == "INELIGIBLE_VARIANCE_ONLY"

    # Empty supporting evidence -> INSUFFICIENT_EVIDENCE
    empty = classify_postmortem_root_cause(
        proposed_category="MINUTES_AND_USAGE_ERROR",
        supporting_evidence=[],
        cohort_n=25,
    )
    assert empty["resolved_category"] == "INSUFFICIENT_EVIDENCE"
    assert empty["trainer_eligibility"] == "INELIGIBLE_INSUFFICIENT_EVIDENCE"

    # Systematic cohort builds complete 11-field structured learning handoff
    handoff = build_structured_learning_handoff(
        original_forecast_identity={"prediction_id": "pred-99", "event_id": "evt-99", "sport": "NBA"},
        original_pregame_evidence={"captured_at_utc": "2026-12-17T16:00:00Z", "minutes_proj": 32.0},
        official_settlement={"official_result": "LOSS", "actual_stat": 24.0, "settlement_source": "NBA_OFFICIAL"},
        root_cause_hypothesis="TRADE_AND_DEBUT_BIAS",
        supporting_evidence=[{"cohort_brier_delta": 0.04, "events": 20}],
        uncertainty={"ci_95_low": 0.01, "ci_95_high": 0.07},
        cohort_n=20,
    )
    for required_key in (
        "original_forecast_identity",
        "original_pregame_evidence",
        "official_settlement",
        "root_cause_hypothesis",
        "supporting_evidence",
        "affected_component",
        "proposed_corrective_action",
        "experiment_id",
        "validation_requirements",
        "trainer_eligibility",
        "uncertainty",
    ):
        assert required_key in handoff
    assert handoff["root_cause_hypothesis"] == "TRADE_AND_DEBUT_BIAS"
    assert handoff["affected_component"] == "role_regime_transition_cohort"
    assert handoff["trainer_eligibility"] == "ELIGIBLE_FOR_OFFLINE_RESEARCH"
    assert handoff["research_only"] is True
    assert handoff["probability_publishable"] is False
    assert handoff["can_execute"] is False
