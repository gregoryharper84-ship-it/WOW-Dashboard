"""WOW V17 Package C — 5-Lane Challenger Improvement Specs, Multiple-Testing Control & Preflight (Chunk 4).

Prepares predeclared challenger hypotheses, acceptance thresholds, Holm-Bonferroni
multiple-testing correction, untouched final holdout protection, and trainer preflight
receipts for the 5 unsuccessful Package B lanes (NBA, NHL, NCAAB, Soccer, MLB).

Does NOT invoke any fitting run under the exhausted six-lane authorization.
Renewed bounded authorization is required before any Package C fitting invocation.
can_execute=False. probability_publishable=False. automatic_promotion=False.
promotion_authorized=False. DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=True.
terminal_authority=V17_TERMINAL_REDUCER.
"""
from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256
import json
from typing import Any

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
AUTOMATIC_PROMOTION = False
PROMOTION_AUTHORIZED = False
DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS = True
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
SCHEMA_VERSION = "WOW17_PACKAGE_C_CHALLENGER_PREFLIGHT_V1"


def _digest(payload: Any) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


PACKAGE_C_CHALLENGER_SPECS: dict[str, dict[str, Any]] = {
    "NBA": {
        "lane": "NBA.TEAM_EVENT.WINNER",
        "package_b_outcome": "CHALLENGER_DISPROVED_REJECT (dB=-0.00026, CI=[-0.00071, +0.00018])",
        "root_diagnosis": "Generic process_form_l5_edge was collinear with l10 point diff and lacked confirmed rotation/availability deltas.",
        "proposed_features": ["confirmed_rotations", "minutes_redistribution", "trades_and_debut_effects"],
        "existing_trainer_owner": "v17.binary_candidate_lifecycle.train_binary_candidate",
        "coordination_dependency": "None (disjoint from PR #3147 research PRA)",
        "predeclared_thresholds": {"max_brier_ci_upper": 0.0, "max_log_loss_ci_upper": 0.0, "max_ece_deterioration": 0.015},
        "untouched_final_holdout_protected": True,
        "fitting_authorization_status": "RENEWED_BOUNDED_AUTHORIZATION_REQUIRED",
    },
    "NHL": {
        "lane": "NHL.TEAM_EVENT.WINNER",
        "package_b_outcome": "CHALLENGER_DISPROVED_REJECT (dB=-0.00002, CI=[-0.00241, +0.00226])",
        "root_diagnosis": "Back-to-back indicators carried near-zero incremental signal without confirmed starting goalie identity and shot-opportunity context.",
        "proposed_features": ["starting_goalies", "power_play_assignments", "shot_opportunities", "rest_and_b2b"],
        "existing_trainer_owner": "v17.binary_candidate_lifecycle.train_binary_candidate",
        "coordination_dependency": "Coordinate with Cursor PR #3234 (NHL Action assembler & Wilson candidate preference); do not modify #3234.",
        "predeclared_thresholds": {"max_brier_ci_upper": 0.0, "max_log_loss_ci_upper": 0.0, "max_ece_deterioration": 0.015},
        "untouched_final_holdout_protected": True,
        "fitting_authorization_status": "RENEWED_BOUNDED_AUTHORIZATION_REQUIRED",
    },
    "NCAAB": {
        "lane": "NCAAB.TEAM_EVENT.WINNER",
        "package_b_outcome": "CHALLENGER_DISPROVED_REJECT (dB=-0.00064, CI=[-0.00312, +0.00139])",
        "root_diagnosis": "schedule_adjusted_point_diff_l5_edge was the strongest single ablation (6/6 improved point estimates) but pooled conference and season effects inflated variance.",
        "proposed_features": ["opponent_adjusted_efficiency", "schedule_strength", "pace", "travel_load"],
        "existing_trainer_owner": "v17.binary_candidate_lifecycle.train_binary_candidate",
        "coordination_dependency": "Separate conference, opponent-strength, and season effects strictly inside train/cal partitions.",
        "predeclared_thresholds": {"max_brier_ci_upper": 0.0, "max_log_loss_ci_upper": 0.0, "max_ece_deterioration": 0.015},
        "untouched_final_holdout_protected": True,
        "fitting_authorization_status": "RENEWED_BOUNDED_AUTHORIZATION_REQUIRED",
    },
    "SOCCER": {
        "lane": "SOCCER.TEAM_EVENT.1X2",
        "package_b_outcome": "CHALLENGER_DISPROVED_REJECT (dB=+0.00032 regression, CI=[-0.00066, +0.00127])",
        "root_diagnosis": "Pooled 5-league challenger regressed on DRAW class (0.1881 -> 0.1885); requires per-league models, draw-specific calibration, and finishing-regression features (xG blocked until permitted source verified).",
        "proposed_features": ["confirmed_lineups", "fatigue_schedule", "finishing_regression", "draw_probability_context"],
        "blocked_features": ["expected_goals", "expected_goals_against"],
        "existing_trainer_owner": "v17.multiclass_candidate_lifecycle.train_multiclass_candidate",
        "coordination_dependency": "Fit each competition independently (EPL, LaLiga, Bundesliga, Serie A, Ligue 1) per soccer_openfootball_candidate.py.",
        "predeclared_thresholds": {"max_brier_ci_upper": 0.0, "max_log_loss_ci_upper": 0.0, "max_draw_brier_deterioration": 0.005},
        "untouched_final_holdout_protected": True,
        "fitting_authorization_status": "RENEWED_BOUNDED_AUTHORIZATION_REQUIRED",
    },
    "MLB": {
        "lane": "MLB.PROP.PITCHER_STRIKEOUTS",
        "package_b_outcome": "CHALLENGER_DISPROVED_REJECT (MORE dB=-0.00082, LESS dB=-0.00138; both CIs cross 0)",
        "root_diagnosis": "Intercept-only recalibration has low leverage; pitcher opportunity features (pitch count, recent workload, batters faced, opponent contact rates, bullpen exposure) are required rather than repeated intercept tuning.",
        "proposed_features": ["pitch_count", "workload_recent_pitches", "strikeout_opportunities", "opponent_contact_rates", "bullpen_exposure"],
        "existing_trainer_owner": "v17.refit_scheduler.build_recalibration_candidate",
        "coordination_dependency": "Maintain independent MORE and LESS evaluation, push/void exclusion, event-time conflict rejection, and event-clustered CIs.",
        "predeclared_thresholds": {"max_brier_ci_upper": 0.0, "max_log_loss_ci_upper": 0.0, "require_both_more_and_less": True},
        "untouched_final_holdout_protected": True,
        "fitting_authorization_status": "RENEWED_BOUNDED_AUTHORIZATION_REQUIRED",
    },
}


def apply_multiple_testing_correction(
    p_values_by_challenger: Mapping[str, float],
    *,
    alpha: float = 0.05,
) -> dict[str, Any]:
    """Holm-Bonferroni step-down family-wise error correction for repeated challenger testing."""
    if not p_values_by_challenger:
        raise ValueError("EMPTY_P_VALUES")
    items = sorted(p_values_by_challenger.items(), key=lambda kv: (float(kv[1]), kv[0]))
    m = len(items)
    decisions: dict[str, dict[str, Any]] = {}
    rejected_prefix = True
    for rank, (name, raw_p) in enumerate(items, start=1):
        p = float(raw_p)
        if not (0.0 <= p <= 1.0):
            raise ValueError(f"INVALID_P_VALUE:{name}")
        threshold = alpha / (m - rank + 1)
        adj_p = min(1.0, p * (m - rank + 1))
        if rejected_prefix and p <= threshold:
            passed = True
        else:
            rejected_prefix = False
            passed = False
        decisions[name] = {
            "raw_p_value": p,
            "holm_adjusted_p_value": adj_p,
            "holm_threshold": threshold,
            "passes_fwer_control": passed,
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "method": "HOLM_BONFERRONI_FWER",
        "alpha": alpha,
        "hypothesis_count": m,
        "decisions": decisions,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "promotion_authorized": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }


def build_package_c_trainer_preflight_receipts() -> dict[str, Any]:
    """Emit fail-closed trainer preflight receipts for all 5 lanes (zero unauthorized fitting)."""
    receipts: dict[str, dict[str, Any]] = {}
    for sport, spec in PACKAGE_C_CHALLENGER_SPECS.items():
        rec = {
            "sport": sport,
            "lane": spec["lane"],
            "existing_trainer_owner": spec["existing_trainer_owner"],
            "proposed_features": list(spec["proposed_features"]),
            "blocked_features": list(spec.get("blocked_features") or []),
            "predeclared_thresholds": dict(spec["predeclared_thresholds"]),
            "untouched_final_holdout_protected": True,
            "preflight_status": "PREFLIGHT_READY_AWAITING_RENEWED_FITTING_AUTHORIZATION",
            "fitting_invoked": False,
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
            "promotion_authorized": False,
            "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
        rec["preflight_sha256"] = _digest(rec)
        receipts[sport] = rec
    out = {
        "schema_version": SCHEMA_VERSION,
        "milestone": "PACKAGE_C_5_LANE_CHALLENGER_PREFLIGHT",
        "lane_count": len(receipts),
        "fitting_invoked_count": 0,
        "receipts": receipts,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "promotion_authorized": False,
        "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    out["bundle_sha256"] = _digest(out)
    return out


__all__ = [
    "AUTOMATIC_PROMOTION",
    "CAN_EXECUTE",
    "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS",
    "PACKAGE_C_CHALLENGER_SPECS",
    "PROBABILITY_PUBLISHABLE",
    "PROMOTION_AUTHORIZED",
    "SCHEMA_VERSION",
    "TERMINAL_AUTHORITY",
    "apply_multiple_testing_correction",
    "build_package_c_trainer_preflight_receipts",
]
