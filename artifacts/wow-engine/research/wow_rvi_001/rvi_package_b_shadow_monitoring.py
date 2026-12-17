"""WOW V17 Package B Deploy-Readiness & Adaptive Monitoring (M10, M11, M12).

- M10: Multi-sport shadow integration & parity verification (zero production mutation).
- M11: Sport-specific drift monitoring, calibration health, and continuous learning triggers.
- M12: Independent per-sport / per-market acceptance receipts with fail-closed
       promotion & fitting authorization gates.

Research/shadow only. can_execute=False. probability_publishable=False.
automatic_promotion=False. promotion_authorized=False.
terminal_authority=V17_TERMINAL_REDUCER.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
from typing import Any

from research.wow_rvi_001.rvi_package_b_benchmark import _core_metrics, _validate_eval_rows

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
AUTOMATIC_PROMOTION = False
PROMOTION_AUTHORIZED = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
SCHEMA_VERSION = "WOW17_PACKAGE_B_SHADOW_MONITORING_V1"

# Sport-specific drift & calibration health thresholds (calibrated by event volume & variance)
SPORT_DRIFT_THRESHOLDS: dict[str, dict[str, float]] = {
    "NBA": {"max_brier_drift": 0.015, "max_log_loss_drift": 0.035, "max_ece": 0.060, "max_abs_bias": 0.050, "min_recent_events": 15},
    "NFL": {"max_brier_drift": 0.020, "max_log_loss_drift": 0.045, "max_ece": 0.075, "max_abs_bias": 0.065, "min_recent_events": 10},
    "NHL": {"max_brier_drift": 0.018, "max_log_loss_drift": 0.040, "max_ece": 0.065, "max_abs_bias": 0.055, "min_recent_events": 15},
    "NCAAB": {"max_brier_drift": 0.015, "max_log_loss_drift": 0.035, "max_ece": 0.060, "max_abs_bias": 0.050, "min_recent_events": 20},
    "NCAAF": {"max_brier_drift": 0.020, "max_log_loss_drift": 0.045, "max_ece": 0.075, "max_abs_bias": 0.065, "min_recent_events": 10},
    "SOCCER": {"max_brier_drift": 0.018, "max_log_loss_drift": 0.050, "max_ece": 0.070, "max_abs_bias": 0.060, "min_recent_events": 15},
    "MLB": {"max_brier_drift": 0.015, "max_log_loss_drift": 0.035, "max_ece": 0.060, "max_abs_bias": 0.050, "min_recent_events": 20},
    "WNBA": {"max_brier_drift": 0.020, "max_log_loss_drift": 0.045, "max_ece": 0.070, "max_abs_bias": 0.060, "min_recent_events": 10},
    "TENNIS": {"max_brier_drift": 0.018, "max_log_loss_drift": 0.040, "max_ece": 0.065, "max_abs_bias": 0.055, "min_recent_events": 15},
    "GOLF": {"max_brier_drift": 0.025, "max_log_loss_drift": 0.055, "max_ece": 0.080, "max_abs_bias": 0.070, "min_recent_events": 10},
    "MMA": {"max_brier_drift": 0.025, "max_log_loss_drift": 0.055, "max_ece": 0.080, "max_abs_bias": 0.070, "min_recent_events": 10},
    "BOXING": {"max_brier_drift": 0.025, "max_log_loss_drift": 0.055, "max_ece": 0.080, "max_abs_bias": 0.070, "min_recent_events": 10},
}


def _digest(payload: Any) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.astimezone(timezone.utc)


def evaluate_multisport_shadow_integration(
    shadow_records: Sequence[Mapping[str, Any]],
    *,
    sport: str,
    market_family: str,
    challenger_artifact_id: str,
    incumbent_artifact_id: str,
    min_shadow_events: int = 10,
) -> dict[str, Any]:
    """M10: Verify multi-sport shadow-only integration, pregame cutoff discipline, and governance safety."""
    norm_sport = str(sport or "").strip().upper()
    norm_market = str(market_family or "").strip().upper()
    blockers: list[str] = []
    valid_events: set[str] = set()
    post_cutoff_violations = 0
    governance_violations = 0
    prob_diffs: list[float] = []

    for rec in shadow_records:
        if not isinstance(rec, Mapping):
            blockers.append("SHADOW_RECORD_SHAPE_INVALID")
            continue
        if (
            rec.get("can_execute") is not False
            or rec.get("probability_publishable") is not False
            or rec.get("automatic_promotion") is not False
        ):
            governance_violations += 1
            continue
        cap = _parse_utc(rec.get("captured_at_utc"))
        start = _parse_utc(rec.get("event_start_time_utc"))
        if cap is None or start is None or cap >= start:
            post_cutoff_violations += 1
            continue
        pi = rec.get("incumbent_probability")
        pc = rec.get("challenger_probability")
        if (
            isinstance(pi, bool) or isinstance(pc, bool)
            or not isinstance(pi, (int, float)) or not isinstance(pc, (int, float))
            or not isfinite(float(pi)) or not isfinite(float(pc))
            or not (0.0 < float(pi) < 1.0) or not (0.0 < float(pc) < 1.0)
        ):
            blockers.append("SHADOW_PROBABILITY_INVALID")
            continue
        eid = str(rec.get("event_id") or "").strip()
        if eid:
            valid_events.add(eid)
        prob_diffs.append(abs(float(pc) - float(pi)))

    if governance_violations > 0:
        blockers.append("SHADOW_GOVERNANCE_INVARIANT_VIOLATION")
    if post_cutoff_violations > 0:
        blockers.append("SHADOW_POST_CUTOFF_LEAKAGE")
    if len(valid_events) < min_shadow_events:
        blockers.append("SHADOW_INSUFFICIENT_EVENTS")

    blockers = sorted(set(blockers))
    if not blockers:
        status = "SHADOW_PARITY_VERIFIED"
    elif blockers == ["SHADOW_INSUFFICIENT_EVENTS"]:
        status = "SHADOW_HOLD_INSUFFICIENT_EVENTS"
    else:
        status = "SHADOW_HOLD_VIOLATION"

    out = {
        "schema_version": SCHEMA_VERSION,
        "milestone": "M10_MULTISPORT_SHADOW_INTEGRATION",
        "sport": norm_sport,
        "market_family": norm_market,
        "incumbent_artifact_id": incumbent_artifact_id,
        "challenger_artifact_id": challenger_artifact_id,
        "status": status,
        "total_records": len(shadow_records),
        "valid_shadow_records": len(prob_diffs),
        "distinct_shadow_events": len(valid_events),
        "min_shadow_events": min_shadow_events,
        "post_cutoff_violations": post_cutoff_violations,
        "governance_violations": governance_violations,
        "mean_abs_probability_delta": (sum(prob_diffs) / len(prob_diffs)) if prob_diffs else None,
        "blockers": blockers,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "promotion_authorized": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    out["shadow_receipt_sha256"] = _digest(out)
    return out


def evaluate_sport_drift_and_calibration_health(
    baseline_rows: Sequence[Mapping[str, Any]],
    recent_rows: Sequence[Mapping[str, Any]],
    *,
    sport: str,
    market_family: str,
    prob_key: str = "incumbent_probability",
) -> dict[str, Any]:
    """M11: Sport-specific drift monitoring & calibration health with independent direction checks."""
    norm_sport = str(sport or "").strip().upper()
    norm_market = str(market_family or "").strip().upper()
    thresholds = SPORT_DRIFT_THRESHOLDS.get(norm_sport, SPORT_DRIFT_THRESHOLDS["NFL"])

    base_clean = _validate_eval_rows(baseline_rows, prob_key) if baseline_rows else []
    rec_clean = _validate_eval_rows(recent_rows, prob_key) if recent_rows else []
    rec_events = len({r["event_id"] for r in rec_clean})
    min_ev = int(thresholds["min_recent_events"])

    if not base_clean or rec_events < min_ev:
        out = {
            "schema_version": SCHEMA_VERSION,
            "milestone": "M11_SPORT_DRIFT_AND_CALIBRATION_HEALTH",
            "sport": norm_sport,
            "market_family": norm_market,
            "health_status": "INSUFFICIENT_MONITORING_SAMPLE",
            "recent_events": rec_events,
            "min_recent_events": min_ev,
            "thresholds": dict(thresholds),
            "alerts": ["MONITORING_SAMPLE_BELOW_FLOOR"],
            "recommend_postmortem_handoff": False,
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
            "promotion_authorized": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
        out["health_receipt_sha256"] = _digest(out)
        return out

    base_m = _core_metrics([r["prob"] for r in base_clean], [r["target"] for r in base_clean])
    rec_m = _core_metrics([r["prob"] for r in rec_clean], [r["target"] for r in rec_clean])
    brier_drift = rec_m["brier"] - base_m["brier"]
    ll_drift = rec_m["log_loss"] - base_m["log_loss"]

    alerts: list[str] = []
    if brier_drift > thresholds["max_brier_drift"]:
        alerts.append("BRIER_DRIFT_EXCEEDED")
    if ll_drift > thresholds["max_log_loss_drift"]:
        alerts.append("LOG_LOSS_DRIFT_EXCEEDED")
    if rec_m["ece"] > thresholds["max_ece"]:
        alerts.append("CALIBRATION_ECE_EXCEEDED")
    if abs(rec_m["calibration_bias"]) > thresholds["max_abs_bias"]:
        alerts.append("CALIBRATION_BIAS_EXCEEDED")

    # Independent direction-level calibration health (e.g., MORE vs LESS)
    by_direction: dict[str, dict[str, Any]] = {}
    for direction in sorted({r["direction"] for r in rec_clean}):
        sub = [r for r in rec_clean if r["direction"] == direction]
        dm = _core_metrics([r["prob"] for r in sub], [r["target"] for r in sub])
        d_alerts = []
        if abs(dm["calibration_bias"]) > thresholds["max_abs_bias"]:
            d_alerts.append(f"DIRECTION_BIAS_EXCEEDED:{direction}")
        if dm["ece"] > thresholds["max_ece"]:
            d_alerts.append(f"DIRECTION_ECE_EXCEEDED:{direction}")
        alerts.extend(d_alerts)
        by_direction[direction] = {"metrics": dm, "alerts": d_alerts}

    alerts = sorted(set(alerts))
    health_status = "DRIFT_ALERT" if alerts else "HEALTHY"
    out = {
        "schema_version": SCHEMA_VERSION,
        "milestone": "M11_SPORT_DRIFT_AND_CALIBRATION_HEALTH",
        "sport": norm_sport,
        "market_family": norm_market,
        "health_status": health_status,
        "baseline_metrics": base_m,
        "recent_metrics": rec_m,
        "brier_drift": brier_drift,
        "log_loss_drift": ll_drift,
        "recent_events": rec_events,
        "min_recent_events": min_ev,
        "thresholds": dict(thresholds),
        "by_direction": by_direction,
        "alerts": alerts,
        "recommend_postmortem_handoff": bool(alerts),
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "promotion_authorized": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    out["health_receipt_sha256"] = _digest(out)
    return out


def build_m12_multisport_acceptance_receipt(
    *,
    sport: str,
    market_family: str,
    corpus_manifest: Mapping[str, Any] | None,
    m7_benchmark: Mapping[str, Any] | None,
    m8_ablation: Mapping[str, Any] | None,
    m9_acceptance: Mapping[str, Any] | None,
    m10_shadow: Mapping[str, Any] | None,
    m11_health: Mapping[str, Any] | None,
    require_both_more_and_less: bool = False,
    fitting_authorized_for_sport: bool = False,
) -> dict[str, Any]:
    """M12: Build an independent per-sport / per-market acceptance receipt without production promotion."""
    norm_sport = str(sport or "").strip().upper()
    norm_market = str(market_family or "").strip().upper()
    gate_failures: list[str] = []

    if not corpus_manifest or corpus_manifest.get("disposition") != "READY_FOR_OFFLINE_RESEARCH":
        gate_failures.append("CORPUS_MANIFEST_NOT_READY")
    if not m7_benchmark or not m7_benchmark.get("benchmark_sha256"):
        gate_failures.append("M7_BENCHMARK_MISSING")
    if not m8_ablation or not m8_ablation.get("ablation_sha256"):
        gate_failures.append("M8_ABLATION_MISSING")
    if not m9_acceptance or m9_acceptance.get("disposition") != "CHALLENGER_ACCEPTED_FOR_REVIEW":
        gate_failures.append("M9_PAIRED_ACCEPTANCE_NOT_PASSED")
    elif require_both_more_and_less and not m9_acceptance.get("both_more_and_less_validated"):
        gate_failures.append("M9_MORE_AND_LESS_INDEPENDENT_ACCEPTANCE_NOT_PASSED")
    if not m10_shadow or m10_shadow.get("status") != "SHADOW_PARITY_VERIFIED":
        gate_failures.append("M10_SHADOW_PARITY_NOT_VERIFIED")
    if not m11_health or m11_health.get("health_status") != "HEALTHY":
        gate_failures.append("M11_CALIBRATION_HEALTH_NOT_HEALTHY")

    if not fitting_authorized_for_sport and norm_sport != "NFL":
        gate_failures.append("CONSOLIDATED_MULTISPORT_FITTING_AUTHORIZATION_REQUIRED")

    gate_failures = sorted(set(gate_failures))
    disposition = "READY_FOR_OWNER_PROMOTION_REVIEW" if not gate_failures else "HOLD_INDEPENDENT_ACCEPTANCE_GATE"

    receipt = {
        "schema_version": SCHEMA_VERSION,
        "milestone": "M12_INDEPENDENT_MULTISPORT_ACCEPTANCE_RECEIPT",
        "sport": norm_sport,
        "market_family": norm_market,
        "disposition": disposition,
        "independent_gate_failures": gate_failures,
        "evidence_digests": {
            "corpus_sha256": (corpus_manifest or {}).get("corpus_sha256"),
            "m7_benchmark_sha256": (m7_benchmark or {}).get("benchmark_sha256"),
            "m8_ablation_sha256": (m8_ablation or {}).get("ablation_sha256"),
            "m9_acceptance_sha256": (m9_acceptance or {}).get("acceptance_sha256"),
            "m10_shadow_receipt_sha256": (m10_shadow or {}).get("shadow_receipt_sha256"),
            "m11_health_receipt_sha256": (m11_health or {}).get("health_receipt_sha256"),
        },
        "consolidated_fitting_authorization_required": (norm_sport != "NFL" and not fitting_authorized_for_sport),
        "promotion_authorized": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    receipt["m12_receipt_sha256"] = _digest(receipt)
    return receipt


__all__ = [
    "AUTOMATIC_PROMOTION",
    "CAN_EXECUTE",
    "PROBABILITY_PUBLISHABLE",
    "PROMOTION_AUTHORIZED",
    "SCHEMA_VERSION",
    "SPORT_DRIFT_THRESHOLDS",
    "TERMINAL_AUTHORITY",
    "build_m12_multisport_acceptance_receipt",
    "evaluate_multisport_shadow_integration",
    "evaluate_sport_drift_and_calibration_health",
]
