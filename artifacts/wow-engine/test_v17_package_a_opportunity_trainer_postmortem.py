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
                "source_verification_status": "PASS",
                "source_use_authorized": True,
                "source_sha256": raw_sha,
                "source_bytes": raw_bytes,
                "captured_at_utc": (cutoff - timedelta(hours=2)).isoformat(),
                "forecast_cutoff_utc": cutoff.isoformat(),
                "event_start_time_utc": cutoff.isoformat(),
                "label_available_at_utc": (cutoff + timedelta(hours=4)).isoformat(),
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
            "source_id": "nfl-official", "source_verification_status": "PASS",
            "source_use_authorized": True, "source_sha256": raw_sha, "source_bytes": raw_bytes,
            "captured_at_utc": (cutoff - timedelta(hours=2)).isoformat(),
            "forecast_cutoff_utc": cutoff.isoformat(),
            "event_start_time_utc": cutoff.isoformat(),
            "label_available_at_utc": (cutoff + timedelta(hours=4)).isoformat(),
            "settlement_status": st,
        })

    # Add 1 post-cutoff leakage row and 1 tampered source-bytes row (must be rejected)
    raw.append({
        "sport": "NFL", "event_id": "nfl-evt-09", "player_id": "leak-1",
        "stat_type": "RECEIVING_YARDS", "line": 40.5, "side": "MORE",
        "source_id": "nfl-official", "source_verification_status": "PASS",
        "source_use_authorized": True, "source_sha256": raw_sha, "source_bytes": raw_bytes,
        "captured_at_utc": (base_dt + timedelta(days=9, hours=1)).isoformat(),
        "forecast_cutoff_utc": (base_dt + timedelta(days=9)).isoformat(),
        "event_start_time_utc": (base_dt + timedelta(days=9)).isoformat(),
        "label_available_at_utc": (base_dt + timedelta(days=9, hours=4)).isoformat(),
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

    # Single losing prediction must NOT infer systematic model error -> INSUFFICIENT_EVIDENCE
    single_loss = classify_postmortem_root_cause(
        proposed_category="CALIBRATION_ERROR",
        supporting_evidence=[{"prediction_id": "pred-1", "official_result": "LOSS"}],
        cohort_n=1,
        min_systematic_n=15,
    )
    assert single_loss["resolved_category"] == "INSUFFICIENT_EVIDENCE"
    assert single_loss["trainer_eligibility"] == "INELIGIBLE_INSUFFICIENT_EVIDENCE"

    # Sufficient cohort within expected bounds -> NORMAL_STATISTICAL_VARIANCE
    normal_var = classify_postmortem_root_cause(
        proposed_category="CALIBRATION_ERROR",
        supporting_evidence=[{"cohort_brier_delta": 0.001, "ci_includes_zero": True}],
        cohort_n=30,
        min_systematic_n=15,
        within_expected_variance=True,
    )
    assert normal_var["resolved_category"] == "NORMAL_STATISTICAL_VARIANCE"
    assert normal_var["trainer_eligibility"] == "INELIGIBLE_VARIANCE_ONLY"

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


# ── QA 7818841151 Adversarial Regressions (PR #3233) ───────────────────────


def _make_manifest_row(
    *,
    event_id: str,
    player_id: str,
    cutoff: datetime,
    settlement: str = "WIN",
    source_bytes: bytes = b'{"source":"verified"}',
    source_id: str = "nfl-official",
    label_delay_hours: float = 4.0,
) -> dict:
    return {
        "sport": "NFL",
        "event_id": event_id,
        "player_id": player_id,
        "stat_type": "RUSHING_YARDS",
        "line": 65.5,
        "side": "MORE",
        "source_id": source_id,
        "source_verification_status": "PASS",
        "source_use_authorized": True,
        "source_sha256": sha256(source_bytes).hexdigest(),
        "source_bytes": source_bytes,
        "captured_at_utc": (cutoff - timedelta(hours=2)).isoformat(),
        "forecast_cutoff_utc": cutoff.isoformat(),
        "event_start_time_utc": cutoff.isoformat(),
        "label_available_at_utc": (cutoff + timedelta(hours=label_delay_hours)).isoformat(),
        "settlement_status": settlement,
        "settlement_source": "NFL_OFFICIAL_BOXSCORE",
    }


def test_qa_7818841151_manifest_requires_bytes_rejects_conflicts_and_enforces_label_chronology():
    base_dt = datetime(2026, 11, 1, 18, 0, tzinfo=timezone.utc)

    # 1. Missing source_bytes must be rejected
    missing_bytes = _make_manifest_row(event_id="e1", player_id="p1", cutoff=base_dt)
    missing_bytes.pop("source_bytes")
    m_mb = build_immutable_evidence_manifest([missing_bytes], min_train_settled=1, min_calibration_settled=1, min_holdout_settled=1)
    assert m_mb["deduplicated_observation_count"] == 0
    assert "SOURCE_BYTES_OR_DIGEST_REQUIRED" in m_mb["rejected_reasons"]

    # 2. Conflicting settlement labels on duplicate observation must reject the observation entirely
    r_win = _make_manifest_row(event_id="e1", player_id="p1", cutoff=base_dt, settlement="WIN")
    r_loss = _make_manifest_row(event_id="e1", player_id="p1", cutoff=base_dt, settlement="LOSS")
    m_cs = build_immutable_evidence_manifest([r_win, r_loss], min_train_settled=1, min_calibration_settled=1, min_holdout_settled=1)
    assert m_cs["deduplicated_observation_count"] == 0
    assert "CONFLICTING_SETTLEMENT_LABELS_REJECTED" in m_cs["rejected_reasons"]

    # 3. Duplicate provenance mixing (different source_id/source_sha256) must be rejected
    r_src1 = _make_manifest_row(event_id="e1", player_id="p1", cutoff=base_dt, source_id="src-a", source_bytes=b"bytes-a")
    r_src2 = _make_manifest_row(event_id="e1", player_id="p1", cutoff=base_dt, source_id="src-b", source_bytes=b"bytes-b")
    m_pm = build_immutable_evidence_manifest([r_src1, r_src2], min_train_settled=1, min_calibration_settled=1, min_holdout_settled=1)
    assert m_pm["deduplicated_observation_count"] == 0
    assert "DUPLICATE_PROVENANCE_CONFLICT" in m_pm["rejected_reasons"]

    # 4. Label available before or at forecast cutoff must be rejected
    r_bad_lbl = _make_manifest_row(event_id="e1", player_id="p1", cutoff=base_dt, label_delay_hours=-1.0)
    m_lbl = build_immutable_evidence_manifest([r_bad_lbl], min_train_settled=1, min_calibration_settled=1, min_holdout_settled=1)
    assert m_lbl["deduplicated_observation_count"] == 0
    assert "LABEL_AVAILABILITY_CHRONOLOGY_INVALID" in m_lbl["rejected_reasons"]

    # 5. Same event_id with two different event_start_time_utc must NOT split across partitions
    r_ev1 = _make_manifest_row(event_id="e-dup", player_id="p1", cutoff=base_dt)
    r_ev2 = _make_manifest_row(event_id="e-dup", player_id="p2", cutoff=base_dt + timedelta(hours=2))
    m_ev = build_immutable_evidence_manifest([r_ev1, r_ev2], min_train_settled=1, min_calibration_settled=1, min_holdout_settled=1)
    assert "EVENT_TIME_CONFLICT_REJECTED" in m_ev["rejected_reasons"]
    assert m_ev["partitions"]["event_overlap_count"] == 0


def test_qa_7818841151_per_partition_sufficiency_and_thin_cohort_insufficient_evidence():
    # Per-partition sufficiency: 10 events with 1 row each -> holdout has only 2 rows < min_holdout_settled=5
    base_dt = datetime(2026, 11, 1, 18, 0, tzinfo=timezone.utc)
    rows = [_make_manifest_row(event_id=f"e-{i:02d}", player_id="p1", cutoff=base_dt + timedelta(days=i)) for i in range(10)]
    m = build_immutable_evidence_manifest(rows, min_train_settled=5, min_calibration_settled=2, min_holdout_settled=5)
    assert m["disposition"] == "INSUFFICIENT_EVIDENCE"

    # Thin cohort must classify as INSUFFICIENT_EVIDENCE, NOT NORMAL_STATISTICAL_VARIANCE
    thin = classify_postmortem_root_cause(
        proposed_category="CALIBRATION_ERROR",
        supporting_evidence=[{"prediction_id": "pred-1", "official_result": "LOSS"}],
        cohort_n=3,
        min_systematic_n=15,
    )
    assert thin["resolved_category"] == "INSUFFICIENT_EVIDENCE"
    assert thin["trainer_eligibility"] == "INELIGIBLE_INSUFFICIENT_EVIDENCE"


def test_qa_7818841151_nfl_rushing_yards_refit_scheduler_dispatches_via_existing_refit_owner():
    from v17.universal_inhouse_trainer import SUPPORTED_ROUTES

    # Verify NFL.PROP.RUSHING_YARDS was NOT blindly whitelisted into universal_inhouse_trainer
    assert ("NFL", "PROP", "RUSHING_YARDS") not in SUPPORTED_ROUTES

    target_key = "PROP|NFL|NFL|PROP|RUSHING_YARDS|NFL_RUSH_V1|art-1|cal-1|MORE"
    proposal = {
        "proposal_id": str(uuid.uuid4()),
        "trigger_id": "pm-nfl-rush-001",
        "trigger_source": "POSTMORTEM_LEDGER",
        "proposal_type": "RECALIBRATION_CHALLENGER",
        "target_key": target_key,
        "evidence_n": 233,
        "authority": "ADVISORY_ONLY",
        "can_execute": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
    }
    handoff = build_postmortem_trainer_handoff(proposal)
    assert handoff["handoff_status"] == "ROUTED"
    assert handoff["handoff_kind"] == "REFIT_SCHEDULER"
    assert handoff["trainer_route"] == "NFL.PROP.RUSHING_YARDS"

    # Build 80 chronological events for refit_scheduler (50 fit + 30 diagnostic)
    base_dt = datetime(2026, 9, 1, 18, 0, tzinfo=timezone.utc)
    frozen_rows = []
    for i in range(80):
        ev_start = base_dt + timedelta(days=i)
        frozen_rows.append({
            "source_prediction_id": f"pred-rush-{i:03d}",
            "official_event_id": f"nfl-evt-{i:03d}",
            "cohort_key": target_key,
            "probability_source": "calibrated_probability",
            "probability": 0.58 if i % 2 == 0 else 0.42,
            "outcome_target": 1 if i % 2 == 0 else 0,
            "model_timestamp": (ev_start - timedelta(hours=2)).isoformat(),
            "event_start_time": ev_start.isoformat(),
            "settlement_timestamp": (ev_start + timedelta(hours=4)).isoformat(),
        })

    # Authorized REFIT_SCHEDULER dispatch invokes v17.refit_scheduler.build_recalibration_candidate
    res = dispatch_trainer_handoff(
        handoff,
        fitting_authorized=True,
        training_rows=frozen_rows,
        source_head_sha="0" * 40,
    )
    assert res["dispatch_status"] == "CANDIDATE_CREATED"
    assert res["training_invoked"] is True
    assert res["candidate_created"] is True
    assert res["trainer_owner"] == "v17.refit_scheduler.build_recalibration_candidate"
    assert res["candidate_id"] is not None
    assert res["automatic_promotion"] is False
    assert res["probability_publishable"] is False
    assert res["can_execute"] is False


# ── Package B Preparation: M7, M8, M9 Tests ────────────────────────────────


def test_package_b_m7_m8_m9_benchmark_ablation_and_paired_acceptance():
    from research.wow_rvi_001.rvi_package_b_benchmark import (
        evaluate_frozen_incumbent_benchmark,
        evaluate_paired_predictive_acceptance,
        run_opportunity_feature_ablation,
    )

    corpus_sha = "a" * 64
    rows = []
    for e in range(25):
        for p in range(3):
            y = 1 if (e + p) % 2 == 0 else 0
            # Incumbent is weakly calibrated; challenger improves Brier & log loss consistently
            inc_p = 0.52 if y == 1 else 0.48
            cha_p = 0.72 if y == 1 else 0.28
            bad_p = 0.40 if y == 1 else 0.60
            rows.append({
                "event_id": f"evt-{e:02d}",
                "direction": "MORE" if p % 2 == 0 else "LESS",
                "target": y,
                "incumbent_probability": inc_p,
                "challenger_probability": cha_p,
                "feat_minutes_prob": cha_p,
                "feat_noise_prob": bad_p,
                "calibrated_lower_bound": 0.45,
            })

    # M7: Frozen incumbent benchmark
    m7 = evaluate_frozen_incumbent_benchmark(
        rows, incumbent_artifact_id="incumbent-v1", corpus_sha256=corpus_sha
    )
    assert m7["distinct_events"] == 25
    assert set(m7["by_direction"].keys()) == {"MORE", "LESS"}
    assert m7["can_execute"] is False
    assert m7["probability_publishable"] is False

    # M8: Individual opportunity feature ablation
    m8 = run_opportunity_feature_ablation(
        rows,
        feature_probability_keys={"minutes": "feat_minutes_prob", "noise": "feat_noise_prob"},
        corpus_sha256=corpus_sha,
    )
    assert m8["feature_ablations"]["minutes"]["improved_brier_and_log_loss"] is True
    assert m8["feature_ablations"]["noise"]["improved_brier_and_log_loss"] is False

    # M9: Paired predictive acceptance (strict event-cluster bootstrap CI)
    m9 = evaluate_paired_predictive_acceptance(
        rows,
        challenger_artifact_id="challenger-v1",
        incumbent_artifact_id="incumbent-v1",
        corpus_sha256=corpus_sha,
        min_events=20,
        min_rows=50,
        bootstrap_resamples=200,
        seed=17,
    )
    assert m9["disposition"] == "CHALLENGER_ACCEPTED_FOR_REVIEW"
    assert m9["delta_brier_ci_95"][1] < 0.0
    assert m9["delta_log_loss_ci_95"][1] < 0.0
    assert m9["correct_picks_harmed"] == 0
    assert m9["automatic_promotion"] is False
    assert m9["can_execute"] is False

    # M9: Insufficient sample returns INSUFFICIENT_SAMPLE honestly
    m9_small = evaluate_paired_predictive_acceptance(
        rows[:10],
        challenger_artifact_id="challenger-v1",
        incumbent_artifact_id="incumbent-v1",
        corpus_sha256=corpus_sha,
        min_events=20,
        min_rows=50,
    )
    assert m9_small["disposition"] == "INSUFFICIENT_SAMPLE"
