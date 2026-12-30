"""Multi-sport Package A/B expansion regression & governance tests (Chunks 1-3)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import uuid

import pytest

from research.wow_rvi_001.rvi_evidence_manifest import build_immutable_evidence_manifest
from research.wow_rvi_001.rvi_package_b_benchmark import (
    evaluate_frozen_incumbent_benchmark,
    evaluate_paired_predictive_acceptance,
    evaluate_postmortem_learning_efficacy,
    run_multisport_package_b_suite,
    run_opportunity_feature_ablation,
)
from research.wow_rvi_001.rvi_package_b_shadow_monitoring import (
    SPORT_DRIFT_THRESHOLDS,
    build_m12_multisport_acceptance_receipt,
    evaluate_multisport_shadow_integration,
    evaluate_sport_drift_and_calibration_health,
)
from v17.postmortem_training_bridge import (
    build_multisport_trainer_readiness_matrix,
    build_postmortem_trainer_handoff,
    dispatch_trainer_handoff,
)
from v17.si_opportunity_contract import (
    CROSS_SPORT_CONTRACT_READY,
    build_sport_opportunity_readiness_summary,
    validate_cross_sport_opportunity_contract,
)

SHA64 = "a" * 64
SHA40 = "b" * 40


def _make_manifest_rows(sport: str, n_events: int = 30, sides: tuple[str, ...] = ("MORE", "LESS")) -> list[dict]:
    base = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(n_events):
        ev_start = base + timedelta(days=i)
        cutoff = ev_start - timedelta(hours=1)
        captured = ev_start - timedelta(hours=3)
        label_avail = ev_start + timedelta(hours=4)
        for s_idx, side in enumerate(sides):
            payload = f"{sport}|ev-{i}|{side}".encode("utf-8")
            rows.append({
                "sport": sport,
                "event_id": f"{sport}_EV_{i:03d}",
                "home_participant": f"TEAM_H_{i}",
                "stat_type": "OUTRIGHT_WINNER" if side in {"HOME", "AWAY", "DRAW"} else "RUSHING_YARDS",
                "line": None if side in {"HOME", "AWAY", "DRAW"} else 55.5,
                "side": side,
                "source_id": f"{sport}_OFFICIAL_FEED",
                "source_use_authorized": True,
                "source_verification_status": "PASS",
                "source_bytes": payload,
                "source_sha256": sha256(payload).hexdigest(),
                "captured_at_utc": captured.isoformat(),
                "forecast_cutoff_utc": cutoff.isoformat(),
                "event_start_time_utc": ev_start.isoformat(),
                "label_available_at_utc": label_avail.isoformat(),
                "settlement_status": "WIN" if (i + s_idx) % 2 == 0 else "LOSS",
                "settlement_source": "OFFICIAL_BOXSCORE",
            })
    return rows


def _make_eval_rows(n_events: int = 25, *, improve_more: bool = True, improve_less: bool = True) -> list[dict]:
    base = datetime(2026, 11, 1, 18, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(n_events):
        y_more = 1 if i % 2 == 0 else 0
        y_less = 1 - y_more
        ev_ts = (base + timedelta(days=i)).isoformat()
        inc_m = 0.55 if y_more == 1 else 0.45
        cha_m = (0.78 if y_more == 1 else 0.22) if improve_more else (0.42 if y_more == 1 else 0.58)
        inc_l = 0.55 if y_less == 1 else 0.45
        cha_l = (0.78 if y_less == 1 else 0.22) if improve_less else (0.42 if y_less == 1 else 0.58)
        rows.append({
            "event_id": f"EV_{i:03d}",
            "event_start_time_utc": ev_ts,
            "direction": "MORE",
            "target": y_more,
            "incumbent_probability": inc_m,
            "challenger_probability": cha_m,
            "feat_opp_prob": 0.72 if y_more == 1 else 0.28,
            "calibrated_lower_bound": 0.40 if y_more == 1 else 0.15,
        })
        rows.append({
            "event_id": f"EV_{i:03d}",
            "event_start_time_utc": ev_ts,
            "direction": "LESS",
            "target": y_less,
            "incumbent_probability": inc_l,
            "challenger_probability": cha_l,
            "feat_opp_prob": 0.72 if y_less == 1 else 0.28,
            "calibrated_lower_bound": 0.40 if y_less == 1 else 0.15,
        })
    return rows


def test_multisport_opportunity_summary_covers_all_12_sports_and_team_events():
    summary = build_sport_opportunity_readiness_summary()
    assert summary["sport_count"] == 12
    assert summary["can_execute"] is False
    assert summary["probability_publishable"] is False
    assert summary["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert summary["sports"]["NBA"]["priority_tier"] == "P0"
    assert summary["sports"]["SOCCER"]["priority_tier"] == "P1"
    assert summary["sports"]["GOLF"]["priority_tier"] == "P2"
    assert "OUTRIGHT_WINNER" in summary["sports"]["NHL"]["supported_markets"]
    assert "1X2" in summary["sports"]["SOCCER"]["supported_markets"]

    soccer_ok = validate_cross_sport_opportunity_contract({
        "sport": "SOCCER",
        "market_applicability": "1X2",
        "participant_id": "ARSENAL",
        "event_id": "EPL_2026_001",
        "team_regime": "HIGH_PRESS",
        "role_regime": "HOME_FAVORITE",
        "source_id": "FOOTBALL_DATA_ORG_V4",
        "source_provenance_sha256": SHA64,
        "source_rights_authorized": True,
        "observed_at_utc": "2026-12-10T10:00:00Z",
        "available_at_utc": "2026-12-10T10:05:00Z",
        "forecast_cutoff_utc": "2026-12-10T15:00:00Z",
        "freshness_status": "FRESH",
        "missingness_classification": "COMPLETE",
        "uncertainty": {"ci_width": 0.08},
        "sport_metrics": {"starting_xi": 11, "minutes": 90, "tactical_roles": "4-3-3", "set_pieces": 0.32},
    })
    assert soccer_ok["status"] == CROSS_SPORT_CONTRACT_READY


def test_manifest_supports_soccer_draw_and_independent_direction_sufficiency():
    soccer_manifest = build_immutable_evidence_manifest(
        _make_manifest_rows("SOCCER", n_events=25, sides=("HOME", "DRAW", "AWAY")),
        min_settled_rows=30,
    )
    assert soccer_manifest["disposition"] == "READY_FOR_OFFLINE_RESEARCH"
    assert set(soccer_manifest["by_direction"].keys()) == {"AWAY", "DRAW", "HOME"}
    assert soccer_manifest["partitions"]["event_overlap_count"] == 0

    prop_manifest = build_immutable_evidence_manifest(
        _make_manifest_rows("MLB", n_events=30, sides=("MORE", "LESS")),
        min_settled_rows=20,
    )
    assert prop_manifest["by_direction"]["MORE"]["per_partition_sufficient"] is True
    assert prop_manifest["by_direction"]["LESS"]["per_partition_sufficient"] is True


def test_trainer_routing_repairs_maintenance_lane_and_blocks_nfl_auth_leakage():
    matrix = build_multisport_trainer_readiness_matrix()
    assert len(matrix["sports"]) == 12
    assert matrix["sports"]["SOCCER"]["team_event_readiness"] == "CANARY_READY_VIA_MAINTENANCE_LANE"
    assert matrix["sports"]["TENNIS"]["team_event_readiness"] == "CANARY_READY_VIA_MAINTENANCE_LANE"
    assert matrix["sports"]["GOLF"]["team_event_readiness"] == "HOLD_NO_FITTED_LANE"
    assert matrix["sports"]["NFL"]["consolidated_fitting_authorization_required"] is False
    assert matrix["sports"]["NBA"]["consolidated_fitting_authorization_required"] is True

    soccer_proposal = {
        "proposal_id": str(uuid.uuid4()),
        "trigger_id": "TRIG_SOCCER_01",
        "trigger_source": "POSTMORTEM",
        "proposal_type": "SPECIALIST_CHALLENGER",
        "target_key": "EVENT|SOCCER|EPL|OUTRIGHT_WINNER|MATCH|SOCCER_1X2_MULTINOMIAL_LOGIT_V1|v1|cal1|HOME",
        "evidence_n": 68,
        "authority": "ADVISORY_ONLY",
        "can_execute": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
    }
    handoff = build_postmortem_trainer_handoff(soccer_proposal)
    assert handoff["handoff_status"] == "ROUTED"
    assert handoff["handoff_kind"] == "EXISTING_MAINTENANCE_LANE"

    # NFL-only authorization MUST NOT extend to Soccer
    dispatched = dispatch_trainer_handoff(
        handoff,
        fitting_authorized=True,
        authorized_sports=("NFL",),
        training_rows=[{"event_id": "E1"}],
        source_head_sha=SHA40,
    )
    assert dispatched["dispatch_status"] == "CANARY_READY"
    assert dispatched["trainer_owner"] == "v17.soccer_openfootball_candidate"
    assert dispatched["training_invoked"] is False
    assert dispatched["required_authorization"] == "CONSOLIDATED_MULTISPORT_FITTING_AUTHORIZATION_REQUIRED"

    # NFL-only authorization MUST NOT extend to MLB REFIT_SCHEDULER either
    mlb_refit = build_postmortem_trainer_handoff({
        "proposal_id": str(uuid.uuid4()),
        "trigger_id": "TRIG_MLB_K",
        "trigger_source": "POSTMORTEM",
        "proposal_type": "RECALIBRATION_CHALLENGER",
        "target_key": "PROP|MLB|MLB|PLAYER_PROP|PITCHER_STRIKEOUTS|MLB_K_V1|v1|cal1|MORE",
        "evidence_n": 991,
        "authority": "ADVISORY_ONLY",
        "can_execute": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
    })
    mlb_disp = dispatch_trainer_handoff(
        mlb_refit,
        fitting_authorized=True,
        authorized_sports=("NFL",),
        training_rows=[{"event_id": "MLB_1"}],
        source_head_sha=SHA40,
    )
    assert mlb_disp["dispatch_status"] == "CANARY_READY"
    assert mlb_disp["training_invoked"] is False
    assert mlb_disp["required_authorization"] == "CONSOLIDATED_MULTISPORT_FITTING_AUTHORIZATION_REQUIRED"


def test_m9_independent_more_less_validation_and_postmortem_efficacy_and_suite_isolation():
    rows_both = _make_eval_rows(25, improve_more=True, improve_less=True)
    m9_both = evaluate_paired_predictive_acceptance(
        rows_both,
        challenger_artifact_id="CHA_V2",
        incumbent_artifact_id="INC_V1",
        corpus_sha256=SHA64,
        min_events=20,
        min_rows=40,
        bootstrap_resamples=200,
    )
    assert m9_both["disposition"] == "CHALLENGER_ACCEPTED_FOR_REVIEW"
    assert m9_both["both_more_and_less_validated"] is True
    assert m9_both["by_direction_acceptance"]["MORE"]["disposition"] == "CHALLENGER_ACCEPTED_FOR_REVIEW"
    assert m9_both["by_direction_acceptance"]["LESS"]["disposition"] == "CHALLENGER_ACCEPTED_FOR_REVIEW"

    # If LESS regresses while MORE improves, independent MORE/LESS gate MUST fail
    rows_one_sided = _make_eval_rows(25, improve_more=True, improve_less=False)
    m9_one = evaluate_paired_predictive_acceptance(
        rows_one_sided,
        challenger_artifact_id="CHA_V2",
        incumbent_artifact_id="INC_V1",
        corpus_sha256=SHA64,
        min_events=20,
        min_rows=40,
        bootstrap_resamples=200,
    )
    assert m9_one["both_more_and_less_validated"] is False
    assert m9_one["by_direction_acceptance"]["MORE"]["disposition"] == "CHALLENGER_ACCEPTED_FOR_REVIEW"
    assert m9_one["by_direction_acceptance"]["LESS"]["disposition"] == "CHALLENGER_DISPROVED_REJECT"

    # Postmortem learning efficacy rejects pre-cutoff rows and validates strictly future rows
    eff = evaluate_postmortem_learning_efficacy(
        rows_both,
        postmortem_cutoff_utc="2026-11-05T00:00:00Z",
        handoff_id="HO_001",
        incumbent_artifact_id="INC_V1",
        postmortem_challenger_id="PM_CHA_V2",
        corpus_sha256=SHA64,
        min_events=10,
        min_rows=20,
        bootstrap_resamples=150,
    )
    assert eff["rejected_pre_cutoff_rows"] == 8  # 4 events * 2 sides on Nov 1..4
    assert eff["disposition"] == "POSTMORTEM_LEARNING_VERIFIED_IMPROVEMENT"
    assert eff["learning_improved_future_predictions"] is True

    # Multi-sport suite continues NFL & MLB even when GOLF hits EVIDENCE_SUFFICIENCY_HOLD
    suite = run_multisport_package_b_suite(
        [
            {
                "sport": "GOLF",
                "market_family": "OUTRIGHT_WINNER",
                "holdout_rows": [],
                "corpus_sha256": SHA64,
                "incumbent_artifact_id": "NONE",
            },
            {
                "sport": "NFL",
                "market_family": "PLAYER_PROP",
                "holdout_rows": rows_both,
                "corpus_sha256": SHA64,
                "incumbent_artifact_id": "NFL_INC",
                "challenger_artifact_id": "NFL_CHA",
                "feature_probability_keys": {"opportunity_snaps": "feat_opp_prob"},
            },
            {
                "sport": "MLB",
                "market_family": "PLAYER_PROP",
                "holdout_rows": rows_both,
                "corpus_sha256": SHA64,
                "incumbent_artifact_id": "MLB_INC",
                "challenger_artifact_id": "MLB_CHA",
            },
        ],
        min_events=20,
        min_rows=40,
        bootstrap_resamples=100,
    )
    assert suite["held_cohorts"] == ["GOLF.OUTRIGHT_WINNER"]
    assert suite["evaluated_cohorts"] == ["MLB.PLAYER_PROP", "NFL.PLAYER_PROP"]
    assert suite["cohorts"]["NFL.PLAYER_PROP"]["m8_ablation"]["feature_ablations"]["opportunity_snaps"]["improved_brier_and_log_loss"] is True


def test_m10_m11_m12_shadow_drift_and_independent_acceptance_gates():
    assert len(SPORT_DRIFT_THRESHOLDS) == 12
    base_dt = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
    shadow_ok = [
        {
            "event_id": f"EV_{i}",
            "captured_at_utc": (base_dt + timedelta(days=i, hours=-2)).isoformat(),
            "event_start_time_utc": (base_dt + timedelta(days=i)).isoformat(),
            "incumbent_probability": 0.55,
            "challenger_probability": 0.62,
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
        }
        for i in range(12)
    ]
    m10 = evaluate_multisport_shadow_integration(
        shadow_ok, sport="NFL", market_family="PLAYER_PROP",
        challenger_artifact_id="NFL_CHA", incumbent_artifact_id="NFL_INC", min_shadow_events=10,
    )
    assert m10["status"] == "SHADOW_PARITY_VERIFIED"
    assert m10["can_execute"] is False

    # Governance violation fails closed
    bad_shadow = [dict(shadow_ok[0], can_execute=True)]
    m10_bad = evaluate_multisport_shadow_integration(
        bad_shadow, sport="NFL", market_family="PLAYER_PROP",
        challenger_artifact_id="NFL_CHA", incumbent_artifact_id="NFL_INC", min_shadow_events=1,
    )
    assert m10_bad["status"] == "SHADOW_HOLD_VIOLATION"
    assert "SHADOW_GOVERNANCE_INVARIANT_VIOLATION" in m10_bad["blockers"]

    # M11: healthy (well-calibrated 0.50 on balanced 50/50 outcomes) vs drifted
    eval_rows = _make_eval_rows(25, improve_more=True, improve_less=True)
    calibrated_rows = [dict(r, incumbent_probability=0.50) for r in eval_rows[:48]]  # 24 events -> exact 50/50 per side
    m11_healthy = evaluate_sport_drift_and_calibration_health(
        calibrated_rows, calibrated_rows, sport="NFL", market_family="PLAYER_PROP", prob_key="incumbent_probability"
    )
    assert m11_healthy["health_status"] == "HEALTHY"
    assert m11_healthy["recommend_postmortem_handoff"] is False

    drifted_rows = [dict(r, incumbent_probability=0.92 if r["target"] == 0 else 0.08) for r in calibrated_rows]
    m11_drift = evaluate_sport_drift_and_calibration_health(
        calibrated_rows, drifted_rows, sport="NFL", market_family="PLAYER_PROP", prob_key="incumbent_probability"
    )
    assert m11_drift["health_status"] == "DRIFT_ALERT"
    assert m11_drift["recommend_postmortem_handoff"] is True
    assert "BRIER_DRIFT_EXCEEDED" in m11_drift["alerts"]

    # M12 independent receipts: NFL ready for owner review; NBA held awaiting consolidated fitting authorization
    manifest = build_immutable_evidence_manifest(_make_manifest_rows("NFL", n_events=25), min_settled_rows=20)
    m7 = evaluate_frozen_incumbent_benchmark(eval_rows, incumbent_artifact_id="INC", corpus_sha256=SHA64)
    m8 = run_opportunity_feature_ablation(eval_rows, feature_probability_keys={"opp": "feat_opp_prob"}, corpus_sha256=SHA64)
    m9 = evaluate_paired_predictive_acceptance(
        eval_rows, challenger_artifact_id="CHA", incumbent_artifact_id="INC",
        corpus_sha256=SHA64, min_events=20, min_rows=40, bootstrap_resamples=100,
    )
    m12_nfl = build_m12_multisport_acceptance_receipt(
        sport="NFL", market_family="PLAYER_PROP",
        corpus_manifest=manifest, m7_benchmark=m7, m8_ablation=m8, m9_acceptance=m9,
        m10_shadow=m10, m11_health=m11_healthy,
        require_both_more_and_less=True, fitting_authorized_for_sport=True,
    )
    assert m12_nfl["disposition"] == "READY_FOR_OWNER_PROMOTION_REVIEW"
    assert m12_nfl["promotion_authorized"] is False
    assert m12_nfl["automatic_promotion"] is False
    assert m12_nfl["can_execute"] is False

    m12_nba_unauth = build_m12_multisport_acceptance_receipt(
        sport="NBA", market_family="PLAYER_PROP",
        corpus_manifest=manifest, m7_benchmark=m7, m8_ablation=m8, m9_acceptance=m9,
        m10_shadow=m10, m11_health=m11_healthy,
        require_both_more_and_less=True, fitting_authorized_for_sport=False,
    )
    assert m12_nba_unauth["disposition"] == "HOLD_INDEPENDENT_ACCEPTANCE_GATE"
    assert "CONSOLIDATED_MULTISPORT_FITTING_AUTHORIZATION_REQUIRED" in m12_nba_unauth["independent_gate_failures"]
