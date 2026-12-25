"""WOW V17 Package C — 10-Point Cross-Sport Postmortem Learning System (Chunk 5).

Implements across all 12 WOW-supported sports:
  1. Structured failure classification (11-class taxonomy)
  2. Opportunity forecast vs actual opportunity reconciliation
  3. Availability & lineup forecast error tracking
  4. Model error vs settlement/data error separation
  5. Calibration error attribution (bucket & direction)
  6. Feature-level learning hypotheses
  7. Future-only efficacy validation & no-self-event leakage guard
  8. Automatic rejection of ineffective learning patches
  9. Recurring failure detection
 10. Immutable SHA-256 learning and acceptance receipts

Postmortem observations NEVER become pregame features for the event that generated them.
can_execute=False. probability_publishable=False. automatic_promotion=False.
promotion_authorized=False. DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=True.
terminal_authority=V17_TERMINAL_REDUCER.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from hashlib import sha256
import json
from typing import Any

from research.wow_rvi_001.rvi_package_b_benchmark import evaluate_postmortem_learning_efficacy
from v17.postmortem_learning_ledger import POSTMORTEM_ROOT_CAUSE_CATEGORIES

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
AUTOMATIC_PROMOTION = False
PROMOTION_AUTHORIZED = False
DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS = True
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
SCHEMA_VERSION = "WOW17_PACKAGE_C_POSTMORTEM_LEARNING_V1"

_DATA_OR_SETTLEMENT_CLASSES = frozenset({
    "SOURCE_FRESHNESS_AND_INTEGRITY_ERROR",
})


def _digest(payload: Any) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def reconcile_opportunity_forecast_vs_actual(
    *,
    sport: str,
    event_id: str,
    participant_id: str,
    forecast_opportunity: Mapping[str, float],
    actual_opportunity: Mapping[str, float],
) -> dict[str, Any]:
    """Reconcile pregame opportunity forecast against observed post-event opportunity."""
    deltas: dict[str, dict[str, float]] = {}
    material_misses: list[str] = []
    for metric, f_val in sorted(forecast_opportunity.items()):
        if metric not in actual_opportunity or actual_opportunity[metric] is None:
            continue
        a_val = float(actual_opportunity[metric])
        f_num = float(f_val)
        diff = a_val - f_num
        rel = diff / max(abs(f_num), 1e-6)
        deltas[metric] = {"forecast": f_num, "actual": a_val, "delta": diff, "relative_delta": rel}
        if abs(rel) >= 0.20:
            material_misses.append(metric)
    return {
        "sport": str(sport).upper(),
        "event_id": str(event_id),
        "participant_id": str(participant_id),
        "opportunity_deltas": deltas,
        "material_opportunity_misses": material_misses,
        "opportunity_miss_detected": bool(material_misses),
    }


def evaluate_availability_lineup_error(
    *,
    forecast_active: bool,
    actual_active: bool,
    forecast_starter: bool | None = None,
    actual_starter: bool | None = None,
) -> dict[str, Any]:
    """Track pregame availability and lineup/role forecast errors."""
    availability_mismatch = bool(forecast_active) != bool(actual_active)
    role_mismatch = (
        forecast_starter is not None
        and actual_starter is not None
        and bool(forecast_starter) != bool(actual_starter)
    )
    return {
        "availability_mismatch": availability_mismatch,
        "role_or_lineup_mismatch": role_mismatch,
        "error_class": (
            "INJURY_OR_AVAILABILITY_SHOCK" if availability_mismatch
            else "ROTATION_OR_ROLE_REGIME_SHIFT" if role_mismatch
            else "NO_AVAILABILITY_ERROR"
        ),
    }


def classify_and_separate_error(
    *,
    root_cause_category: str,
    availability_error: Mapping[str, Any] | None = None,
    opportunity_reconciliation: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Classify failure under the 11-class taxonomy and separate model error from data/settlement error."""
    cat = str(root_cause_category or "").strip().upper()
    if cat not in POSTMORTEM_ROOT_CAUSE_CATEGORIES:
        raise ValueError(f"UNSUPPORTED_ROOT_CAUSE_CATEGORY:{cat}")
    error_domain = "SETTLEMENT_OR_DATA_ERROR" if cat in _DATA_OR_SETTLEMENT_CLASSES else "MODEL_OR_OPPORTUNITY_ERROR"
    hypotheses: list[str] = []
    if error_domain == "SETTLEMENT_OR_DATA_ERROR":
        hypotheses.append("REPAIR_INGESTION_OR_SETTLEMENT_PIPELINE_BEFORE_MODEL_RETRAIN")
    else:
        if availability_error and availability_error.get("availability_mismatch"):
            hypotheses.append("STRENGTHEN_PREGAME_AVAILABILITY_GATE")
        if opportunity_reconciliation and opportunity_reconciliation.get("opportunity_miss_detected"):
            for m in opportunity_reconciliation.get("material_opportunity_misses") or []:
                hypotheses.append(f"INVESTIGATE_OPPORTUNITY_FEATURE:{m}")
        if cat == "CALIBRATION_ERROR":
            hypotheses.append("EVALUATE_DIRECTION_SPECIFIC_CALIBRATION_REFIT")
    return {
        "root_cause_category": cat,
        "error_domain": error_domain,
        "retrain_eligible_domain": error_domain == "MODEL_OR_OPPORTUNITY_ERROR" and cat not in {"NORMAL_STATISTICAL_VARIANCE", "INSUFFICIENT_EVIDENCE"},
        "feature_learning_hypotheses": sorted(set(hypotheses)),
    }


def attribute_calibration_error(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Attribute calibration bias by probability bucket and direction."""
    buckets: dict[str, list[tuple[float, int]]] = {}
    by_dir: dict[str, list[tuple[float, int]]] = {}
    for r in rows:
        p = float(r["probability"])
        y = int(r["target"])
        d = str(r.get("direction") or "UNSPECIFIED").upper()
        b_idx = min(9, int(p * 10))
        b_key = f"{b_idx/10:.1f}-{(b_idx+1)/10:.1f}"
        buckets.setdefault(b_key, []).append((p, y))
        by_dir.setdefault(d, []).append((p, y))

    bucket_report = {
        k: {
            "n": len(v),
            "mean_p": sum(p for p, _ in v) / len(v),
            "obs_rate": sum(y for _, y in v) / len(v),
            "bias": (sum(y for _, y in v) - sum(p for p, _ in v)) / len(v),
        }
        for k, v in sorted(buckets.items())
    }
    dir_report = {
        k: {
            "n": len(v),
            "mean_p": sum(p for p, _ in v) / len(v),
            "obs_rate": sum(y for _, y in v) / len(v),
            "bias": (sum(y for _, y in v) - sum(p for p, _ in v)) / len(v),
        }
        for k, v in sorted(by_dir.items())
    }
    return {"by_bucket": bucket_report, "by_direction": dir_report}


def guard_no_self_event_leakage(
    *,
    postmortem_event_ids: Sequence[str],
    target_pregame_event_ids: Sequence[str],
) -> dict[str, Any]:
    """Enforce that postmortem observations never become pregame features for generating events."""
    pm_set = {str(e).strip() for e in postmortem_event_ids if str(e).strip()}
    tgt_set = {str(e).strip() for e in target_pregame_event_ids if str(e).strip()}
    overlap = sorted(pm_set & tgt_set)
    return {
        "leakage_free": len(overlap) == 0,
        "leaked_event_ids": overlap,
        "status": "NO_SELF_EVENT_LEAKAGE" if not overlap else "SELF_EVENT_LEAKAGE_REJECTED",
    }


def detect_recurring_failures(
    postmortem_records: Sequence[Mapping[str, Any]],
    *,
    min_recurrence: int = 3,
) -> dict[str, Any]:
    """Detect recurring (sport, market, root_cause_category) failure motifs across distinct events."""
    motif_events: dict[tuple[str, str, str], set[str]] = {}
    for rec in postmortem_records:
        key = (
            str(rec.get("sport") or "").upper(),
            str(rec.get("market_family") or "").upper(),
            str(rec.get("root_cause_category") or "").upper(),
        )
        eid = str(rec.get("event_id") or "").strip()
        if eid:
            motif_events.setdefault(key, set()).add(eid)
    recurring = [
        {"sport": k[0], "market_family": k[1], "root_cause_category": k[2], "distinct_event_count": len(evs)}
        for k, evs in sorted(motif_events.items())
        if len(evs) >= min_recurrence
    ]
    return {"min_recurrence": min_recurrence, "recurring_motifs": recurring, "recurring_detected": bool(recurring)}


def validate_learning_patch_and_emit_receipt(
    *,
    sport: str,
    market_family: str,
    handoff_id: str,
    postmortem_event_ids: Sequence[str],
    postmortem_cutoff_utc: str,
    future_rows: Sequence[Mapping[str, Any]],
    incumbent_artifact_id: str,
    patched_challenger_id: str,
    corpus_sha256: str,
    min_events: int = 10,
    min_rows: int = 20,
    bootstrap_resamples: int = 300,
) -> dict[str, Any]:
    """Validate a learning patch on strictly future events, auto-rejecting ineffective patches."""
    leak_guard = guard_no_self_event_leakage(
        postmortem_event_ids=postmortem_event_ids,
        target_pregame_event_ids=[str(r.get("event_id") or "") for r in future_rows],
    )
    if not leak_guard["leakage_free"]:
        receipt = {
            "schema_version": SCHEMA_VERSION,
            "sport": str(sport).upper(),
            "market_family": str(market_family).upper(),
            "handoff_id": handoff_id,
            "patch_disposition": "LEARNING_PATCH_AUTO_REJECTED_SELF_EVENT_LEAKAGE",
            "learning_complete": False,
            "leak_guard": leak_guard,
            "can_execute": False,
            "probability_publishable": False,
            "automatic_promotion": False,
            "promotion_authorized": False,
            "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
        receipt["learning_receipt_sha256"] = _digest(receipt)
        return receipt

    eff = evaluate_postmortem_learning_efficacy(
        future_rows,
        postmortem_cutoff_utc=postmortem_cutoff_utc,
        handoff_id=handoff_id,
        incumbent_artifact_id=incumbent_artifact_id,
        postmortem_challenger_id=patched_challenger_id,
        corpus_sha256=corpus_sha256,
        min_events=min_events,
        min_rows=min_rows,
        bootstrap_resamples=bootstrap_resamples,
    )
    improved = bool(eff.get("learning_improved_future_predictions"))
    disp = "LEARNING_PATCH_ACCEPTED_FOR_REVIEW" if improved else "LEARNING_PATCH_AUTO_REJECTED"
    receipt = {
        "schema_version": SCHEMA_VERSION,
        "sport": str(sport).upper(),
        "market_family": str(market_family).upper(),
        "handoff_id": handoff_id,
        "patch_disposition": disp,
        "learning_complete": improved,
        "leak_guard": leak_guard,
        "future_efficacy": eff,
        "can_execute": False,
        "probability_publishable": False,
        "automatic_promotion": False,
        "promotion_authorized": False,
        "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS": True,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    receipt["learning_receipt_sha256"] = _digest(receipt)
    return receipt


__all__ = [
    "AUTOMATIC_PROMOTION",
    "CAN_EXECUTE",
    "DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS",
    "PROBABILITY_PUBLISHABLE",
    "PROMOTION_AUTHORIZED",
    "SCHEMA_VERSION",
    "TERMINAL_AUTHORITY",
    "attribute_calibration_error",
    "classify_and_separate_error",
    "detect_recurring_failures",
    "evaluate_availability_lineup_error",
    "guard_no_self_event_leakage",
    "reconcile_opportunity_forecast_vs_actual",
    "validate_learning_patch_and_emit_receipt",
]
