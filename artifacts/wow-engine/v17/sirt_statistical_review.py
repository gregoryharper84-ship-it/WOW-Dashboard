"""SIRT-Stats independent statistical evidence evaluator.

Read-only arithmetic and evidence-integrity checks for a separately operated
statistical reviewer. This module does not fit models, set policy thresholds,
certify/promote/publish models, write receipts, or execute wagers.

All acceptance thresholds remain externally governed. A successful computation
means only that the supplied exact-version evidence was structurally valid and
its descriptive metrics were independently recomputed by this evaluator.
"""
from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite, log, sqrt
from typing import Any, Mapping, Sequence

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
REVIEWER_ID = "SIRT_STATS_INDEPENDENT_REVIEWER"
ECE_BIN_COUNT = 10
WILSON_Z_95_ONE_SIDED = 1.6448536269514722

_REQUIRED = (
    "prediction_id", "event_id", "official_event_id", "sport", "league", "participant", "opponent",
    "market_family", "market_identity", "period", "selection_side",
    "line_or_threshold", "settlement_identity", "model_family", "model_version",
    "artifact_sha256", "calibrator_sha256", "dataset_sha256", "source_manifest_sha256",
    "prediction_timestamp", "model_timestamp", "feature_as_of", "event_start_time",
    "event_end_time", "settled_at", "outcome", "calibrated_probability", "calibrated_lower_bound",
    "prediction_receipt_ref", "settlement_source_ref",
)


def _aware_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _sha256(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return len(text) == 64 and all(c in "0123456789abcdef" for c in text)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if isfinite(result) else None


def _wilson_lower(successes: int, n: int, z: float = WILSON_Z_95_ONE_SIDED) -> float | None:
    if n <= 0:
        return None
    rate = successes / n
    z2 = z * z
    denom = 1.0 + z2 / n
    centre = rate + z2 / (2.0 * n)
    spread = z * sqrt((rate * (1.0 - rate) / n) + (z2 / (4.0 * n * n)))
    return max(0.0, (centre - spread) / denom)


def _metrics(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    outcomes = [int(r["outcome"]) for r in rows]
    probabilities = [float(r["calibrated_probability"]) for r in rows]
    lower_bounds = [float(r["calibrated_lower_bound"]) for r in rows]
    hit_rate = sum(outcomes) / n
    mean_p = sum(probabilities) / n
    mean_lb = sum(lower_bounds) / n
    brier = sum((p - y) ** 2 for p, y in zip(probabilities, outcomes)) / n
    if any((p == 0.0 and y == 1) or (p == 1.0 and y == 0)
           for p, y in zip(probabilities, outcomes)):
        log_loss: float | str = "INF"
    else:
        log_loss = sum(
            -log(p) if y == 1 else -log(1.0 - p)
            for p, y in zip(probabilities, outcomes)
        ) / n

    bins: list[dict[str, Any]] = []
    ece = 0.0
    for index in range(ECE_BIN_COUNT):
        low, high = index / ECE_BIN_COUNT, (index + 1) / ECE_BIN_COUNT
        members = [
            (p, y) for p, y in zip(probabilities, outcomes)
            if low <= p < high or (index == ECE_BIN_COUNT - 1 and p == 1.0)
        ]
        if not members:
            continue
        avg_p = sum(p for p, _ in members) / len(members)
        observed = sum(y for _, y in members) / len(members)
        weight = len(members) / n
        ece += weight * abs(observed - avg_p)
        bins.append({
            "bin": index, "lower_edge": low, "upper_edge": high,
            "n": len(members), "mean_probability": avg_p,
            "observed_rate": observed, "absolute_gap": abs(observed - avg_p),
        })

    wilson = _wilson_lower(sum(outcomes), n)
    return {
        "n": n,
        "mean_calibrated_probability": mean_p,
        "observed_hit_rate": hit_rate,
        "calibration_bias_observed_minus_predicted": hit_rate - mean_p,
        "brier_score": brier,
        "log_loss": log_loss,
        "ece_10_equal_width_bins": ece,
        "calibration_bins": bins,
        "mean_calibrated_lower_bound": mean_lb,
        "wilson_95_one_sided_lower_hit_rate": wilson,
        "lower_bound_empirical_gap": hit_rate - mean_lb,
        "lower_bound_wilson_gap": None if wilson is None else wilson - mean_lb,
    }


def evaluate_statistical_evidence(
    rows: Sequence[Mapping[str, Any]],
    *,
    reviewer_identity: str,
    implementation_owner: str,
    source_review_ref: str,
    outcome_review_ref: str,
    exact_cohort_ref: str,
) -> dict[str, Any]:
    """Validate and recompute one exact fitted-model cohort; never issue certification."""
    blockers: list[str] = []
    reviewer_identity = str(reviewer_identity or "").strip()
    implementation_owner = str(implementation_owner or "").strip()
    if not reviewer_identity or not implementation_owner or reviewer_identity == implementation_owner:
        blockers.append("SIRT_REVIEWER_INDEPENDENCE_UNPROVEN")
    for value, code in (
        (source_review_ref, "SIRT_SOURCE_REVIEW_EVIDENCE_MISSING"),
        (outcome_review_ref, "SIRT_OUTCOME_REVIEW_EVIDENCE_MISSING"),
        (exact_cohort_ref, "SIRT_EXACT_COHORT_EVIDENCE_MISSING"),
    ):
        if not isinstance(value, str) or not value.strip():
            blockers.append(code)
    if not rows:
        blockers.append("SIRT_STATISTICAL_ROWS_MISSING")

    normalized: list[dict[str, Any]] = []
    seen_predictions: set[str] = set()
    seen_events: set[str] = set()
    cohort_identity: tuple[Any, ...] | None = None

    for index, raw in enumerate(rows or []):
        row = dict(raw)
        missing = [key for key in _REQUIRED if row.get(key) is None or row.get(key) == ""]
        if missing:
            blockers.append(f"ROW_{index}_MISSING_FIELDS:{','.join(missing)}")
            continue

        prediction_id = str(row["prediction_id"]).strip()
        event_id = str(row["official_event_id"]).strip()
        if prediction_id in seen_predictions:
            blockers.append(f"DUPLICATE_PREDICTION_ID:{prediction_id}")
        seen_predictions.add(prediction_id)
        if event_id in seen_events:
            blockers.append(f"DUPLICATE_EVENT_ID:{event_id}")
        seen_events.add(event_id)

        identity = (
            row["sport"], row["league"], row["market_family"], row["market_identity"],
            row["period"], row["settlement_identity"], row["model_family"],
            row["model_version"], row["artifact_sha256"],
            row["calibrator_sha256"], row["dataset_sha256"],
            row["source_manifest_sha256"],
        )
        if cohort_identity is None:
            cohort_identity = identity
        elif identity != cohort_identity:
            blockers.append(f"MIXED_MODEL_COHORT:{event_id}")

        for key in ("artifact_sha256", "calibrator_sha256", "dataset_sha256", "source_manifest_sha256"):
            if not _sha256(row[key]):
                blockers.append(f"INVALID_{key.upper()}:{event_id}")

        prediction_time = _aware_time(row["prediction_timestamp"])
        model_time = _aware_time(row["model_timestamp"])
        feature_time = _aware_time(row["feature_as_of"])
        event_time = _aware_time(row["event_start_time"])
        event_end_time = _aware_time(row["event_end_time"])
        settled_time = _aware_time(row["settled_at"])
        if None in (prediction_time, model_time, feature_time, event_time, event_end_time, settled_time):
            blockers.append(f"INVALID_OR_NAIVE_TIMESTAMP:{event_id}")
            continue
        if prediction_time >= event_time or model_time >= event_time or feature_time >= event_time:
            blockers.append(f"PREGAME_TEMPORAL_LEAKAGE:{event_id}")
        if event_end_time < event_time:
            blockers.append(f"EVENT_END_PRECEDES_START:{event_id}")
        if settled_time < event_end_time:
            blockers.append(f"SETTLEMENT_PRECEDES_EVENT_END:{event_id}")

        outcome = row["outcome"]
        if isinstance(outcome, bool):
            outcome = int(outcome)
        if type(outcome) is not int or outcome not in (0, 1):
            blockers.append(f"INVALID_BINARY_OUTCOME:{event_id}")
            continue
        probability = _number(row["calibrated_probability"])
        lower_bound = _number(row["calibrated_lower_bound"])
        if probability is None or not 0.0 <= probability <= 1.0:
            blockers.append(f"INVALID_CALIBRATED_PROBABILITY:{event_id}")
            continue
        if lower_bound is None or not 0.0 <= lower_bound <= probability:
            blockers.append(f"INVALID_CALIBRATED_LOWER_BOUND:{event_id}")
            continue
        normalized.append({
            "outcome": outcome,
            "calibrated_probability": probability,
            "calibrated_lower_bound": lower_bound,
        })

    if blockers:
        return {
            "status": "BLOCKED_EVIDENCE_INVALID",
            "blockers": sorted(set(blockers)),
            "rows_received": len(rows or []),
            "rows_valid_for_metrics": len(normalized),
            "metrics": None,
            "reviewer_identity": reviewer_identity,
            "reviewer_identity_check": "CLAIMED_DISTINCTNESS_ONLY_NOT_AUTHENTICATED",
            "review_role": REVIEWER_ID,
            "certification_recommendation": "NOT_ISSUED",
            "probability_publishable": False,
            "can_execute": CAN_EXECUTE,
            "terminal_authority": TERMINAL_AUTHORITY,
        }

    return {
        "status": "REVIEW_EVIDENCE_COMPUTED",
        "blockers": [],
        "rows_received": len(rows),
        "rows_valid_for_metrics": len(normalized),
        "cohort_identity": {
            "sport": cohort_identity[0],
            "league": cohort_identity[1],
            "market_family": cohort_identity[2],
            "market_identity": cohort_identity[3],
            "period": cohort_identity[4],
            "settlement_identity": cohort_identity[5],
            "model_family": cohort_identity[6],
            "model_version": cohort_identity[7],
            "artifact_sha256": cohort_identity[8],
            "calibrator_sha256": cohort_identity[9],
            "dataset_sha256": cohort_identity[10],
            "source_manifest_sha256": cohort_identity[11],
        },
        "evidence_refs": {
            "source_review": source_review_ref,
            "outcome_review": outcome_review_ref,
            "exact_cohort": exact_cohort_ref,
        },
        "metrics": _metrics(normalized),
        "reviewer_identity": reviewer_identity,
        "reviewer_identity_check": "CLAIMED_DISTINCTNESS_ONLY_NOT_AUTHENTICATED",
        "review_role": REVIEWER_ID,
        "certification_recommendation": "NOT_ISSUED",
        "interpretation": "DESCRIPTIVE_RECOMPUTATION_ONLY_REQUIRES_INDEPENDENT_STATISTICAL_JUDGMENT_AND_GOVERNED_POLICY",
        "probability_publishable": False,
        "can_execute": CAN_EXECUTE,
        "terminal_authority": TERMINAL_AUTHORITY,
    }


__all__ = ["CAN_EXECUTE", "PROBABILITY_PUBLISHABLE", "TERMINAL_AUTHORITY",
           "REVIEWER_ID", "evaluate_statistical_evidence"]
