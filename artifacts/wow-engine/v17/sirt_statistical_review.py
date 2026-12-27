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

_VALID_SELECTION_SIDES = frozenset({
    "HOME", "AWAY", "MORE", "LESS", "OVER", "UNDER", "YES", "NO",
})
_OPPOSITE_SELECTION_SIDE = {
    "HOME": "AWAY", "AWAY": "HOME",
    "MORE": "LESS", "LESS": "MORE",
    "OVER": "UNDER", "UNDER": "OVER",
    "YES": "NO", "NO": "YES",
}

_REGISTRY_REQUIRED = (
    "certification_id", "sport", "league_scope", "model_family", "model_version",
    "artifact_sha256", "calibration_sha256", "certification_status",
    "independent_verification_status",
)

_REQUIRED = (
    "prediction_id", "official_event_id", "sport", "league", "participant", "opponent",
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


def _wilson_lower(successes: float, n: int, z: float = WILSON_Z_95_ONE_SIDED) -> float | None:
    if n <= 0:
        return None
    rate = successes / n
    z2 = z * z
    denom = 1.0 + z2 / n
    centre = rate + z2 / (2.0 * n)
    spread = z * sqrt((rate * (1.0 - rate) / n) + (z2 / (4.0 * n * n)))
    return max(0.0, (centre - spread) / denom)


def _metrics(
    rows: Sequence[dict[str, Any]],
    independent_groups: Sequence[Sequence[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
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

    # Rows on the same event contract are not independent observations, so the
    # Wilson diagnostic uses one mean per independent group instead of raw row
    # count. Each group counts once, even when it holds two sides.
    groups = independent_groups if independent_groups is not None else [[r] for r in rows]
    independent_outcomes = [
        sum(int(r["outcome"]) for r in group) / len(group) for group in groups
    ]
    independent_lower_bounds = [
        sum(float(r["calibrated_lower_bound"]) for r in group) / len(group)
        for group in groups
    ]
    independent_n = len(independent_outcomes)
    independent_successes = sum(independent_outcomes)
    independent_mean_lb = sum(independent_lower_bounds) / independent_n
    wilson = _wilson_lower(independent_successes, independent_n)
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
        "independent_mean_calibrated_lower_bound": independent_mean_lb,
        "wilson_95_one_sided_lower_hit_rate": wilson,
        "wilson_independent_n": independent_n,
        "wilson_independent_successes": independent_successes,
        "lower_bound_empirical_gap": hit_rate - mean_lb,
        "lower_bound_wilson_gap": None if wilson is None else wilson - independent_mean_lb,
    }


def check_certification_registry_consistency(
    registry: Sequence[Mapping[str, Any]] | Mapping[str, Any],
    cohort_identity: Mapping[str, Any],
) -> dict[str, Any]:
    """Read-only consistency check of one cohort against certification records.

    Accepts a list of certification records, a mapping with a ``certifications``
    list, or one record. Never writes, promotes or certifies anything.
    """
    blockers: list[str] = []
    if not isinstance(cohort_identity, Mapping):
        return _registry_result(["CERTIFICATION_REGISTRY_COHORT_IDENTITY_INVALID"], None)
    cohort = {
        "sport": str(cohort_identity.get("sport") or "").strip().casefold(),
        "league": str(cohort_identity.get("league") or "").strip().casefold(),
        "model_family": str(cohort_identity.get("model_family") or "").strip().casefold(),
        "model_version": str(cohort_identity.get("model_version") or "").strip().casefold(),
        "artifact_sha256": str(cohort_identity.get("artifact_sha256") or "").strip().lower(),
        "calibrator_sha256": str(cohort_identity.get("calibrator_sha256") or "").strip().lower(),
        "dataset_sha256": str(cohort_identity.get("dataset_sha256") or "").strip().lower(),
    }
    if (not all(cohort[key] for key in (
            "sport", "league", "model_family", "model_version"))
            or not _sha256(cohort["artifact_sha256"])
            or not _sha256(cohort["calibrator_sha256"])):
        return _registry_result(["CERTIFICATION_REGISTRY_COHORT_IDENTITY_INVALID"], None)

    if isinstance(registry, Mapping):
        inner = registry.get("certifications")
        records: list[Any] = list(inner) if isinstance(inner, (list, tuple)) else [registry]
    elif isinstance(registry, (list, tuple)):
        records = list(registry)
    else:
        return _registry_result(["CERTIFICATION_REGISTRY_INVALID"], None)
    if not records:
        return _registry_result(["CERTIFICATION_REGISTRY_EMPTY"], None)

    matched: list[str] = []
    for index, record in enumerate(records):
        if not isinstance(record, Mapping):
            blockers.append(f"CERTIFICATION_REGISTRY_RECORD_INVALID:{index}")
            continue
        cert_id = str(record.get("certification_id") or "").strip()
        label = cert_id or str(index)
        missing = [key for key in _REGISTRY_REQUIRED
                   if not isinstance(record.get(key), str) or not record[key].strip()]
        if missing:
            blockers.append(f"CERTIFICATION_REGISTRY_RECORD_INVALID:{label}")
            continue
        if record.get("can_execute") is not False:
            blockers.append(f"CERTIFICATION_REGISTRY_CAN_EXECUTE_FORBIDDEN:{label}")
        record_identity = {
            "sport": str(record["sport"]).strip().casefold(),
            "league": str(record["league_scope"]).strip().casefold(),
            "model_family": str(record["model_family"]).strip().casefold(),
            "model_version": str(record["model_version"]).strip().casefold(),
        }
        # Records for another sport, league or model are not this cohort and are
        # ignored; they neither match nor block this evaluation.
        if record_identity != {key: cohort[key] for key in record_identity}:
            continue
        mismatched = False
        if str(record["artifact_sha256"]).strip().lower() != cohort["artifact_sha256"]:
            blockers.append(f"CERTIFICATION_REGISTRY_ARTIFACT_MISMATCH:{label}")
            mismatched = True
        if str(record["calibration_sha256"]).strip().lower() != cohort["calibrator_sha256"]:
            blockers.append(f"CERTIFICATION_REGISTRY_CALIBRATOR_MISMATCH:{label}")
            mismatched = True
        record_dataset = record.get("dataset_sha256")
        if (record_dataset is not None and str(record_dataset).strip()
                and cohort["dataset_sha256"]
                and str(record_dataset).strip().lower() != cohort["dataset_sha256"]):
            blockers.append(f"CERTIFICATION_REGISTRY_DATASET_MISMATCH:{label}")
            mismatched = True
        status = str(record["certification_status"]).strip().upper()
        verification = str(record["independent_verification_status"]).strip().upper()
        if status != "CERTIFIED":
            blockers.append(f"CERTIFICATION_REGISTRY_NOT_CERTIFIED:{label}")
            mismatched = True
        if verification != "PASS":
            blockers.append(
                f"CERTIFICATION_REGISTRY_INDEPENDENT_VERIFICATION_NOT_PASS:{label}")
            mismatched = True
        if not mismatched:
            matched.append(cert_id)

    unique_matches = sorted(set(matched))
    if not unique_matches:
        blockers.append("CERTIFICATION_REGISTRY_NO_MATCHING_CERTIFICATION")
    elif len(unique_matches) > 1:
        blockers.append("CERTIFICATION_REGISTRY_MULTIPLE_MATCHING_CERTIFICATIONS")
    return _registry_result(
        blockers, unique_matches[0] if len(unique_matches) == 1 else None)


def _registry_result(blockers: list[str], matched_id: str | None) -> dict[str, Any]:
    blockers = sorted(set(blockers))
    return {
        "status": "REGISTRY_CONSISTENT" if not blockers else "REGISTRY_INCONSISTENT",
        "consistent": not blockers,
        "blockers": blockers,
        "matched_certification_id": matched_id,
        "matched_certification_count": 0 if matched_id is None else 1,
        "interpretation": "READ_ONLY_IDENTITY_COMPARISON_NOT_INDEPENDENT_ACCEPTANCE",
        "certification_recommendation": "NOT_ISSUED",
        "probability_publishable": False,
        "can_execute": CAN_EXECUTE,
        "terminal_authority": TERMINAL_AUTHORITY,
    }


def evaluate_statistical_evidence(
    rows: Sequence[Mapping[str, Any]],
    *,
    reviewer_identity: str,
    implementation_owner: str,
    source_review_ref: str,
    outcome_review_ref: str,
    exact_cohort_ref: str,
    certification_registry: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None = None,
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
    seen_directions: set[tuple[str, str, str, str, str]] = set()
    # One entry per event contract; sides let two-sided rows share a contract
    # while still counting as one independent observation.
    directional_groups: dict[tuple[str, str, str, str], set[str]] = {}
    independent_members: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    cohort_identity: tuple[Any, ...] | None = None

    for index, raw in enumerate(rows or []):
        row = dict(raw)
        missing = [
            key for key in _REQUIRED
            if row.get(key) is None
            or row.get(key) == ""
            or (isinstance(row.get(key), str) and not row.get(key).strip())
        ]
        if missing:
            blockers.append(f"ROW_{index}_MISSING_FIELDS:{','.join(missing)}")
            continue

        prediction_id = str(row["prediction_id"]).strip()
        event_id = str(row["official_event_id"]).strip()
        if prediction_id in seen_predictions:
            blockers.append(f"DUPLICATE_PREDICTION_ID:{prediction_id}")
        seen_predictions.add(prediction_id)
        side = str(row["selection_side"]).strip().upper()
        line = str(row["line_or_threshold"]).strip()
        period = str(row["period"]).strip()
        market_identity = str(row["market_identity"]).strip()
        if side not in _VALID_SELECTION_SIDES:
            blockers.append(f"INVALID_SELECTION_SIDE:{event_id}:{side}")
            continue
        directional_key = (event_id, market_identity, period, side, line)
        group_key = (event_id, market_identity, period, line)
        existing_sides = directional_groups.get(group_key, set())
        if directional_key in seen_directions:
            # Same event, market, period, direction and line twice: a duplicated
            # directional row, not a legitimate opposite-side pair.
            blockers.append(f"DUPLICATE_EVENT_ID:{event_id}")
            blockers.append(f"DUPLICATE_DIRECTIONAL_ROW:{event_id}:{side}")
        elif existing_sides and _OPPOSITE_SELECTION_SIDE[side] not in existing_sides:
            # A second side is legitimate only when it is the exact opposite of
            # the existing side for this event contract.
            blockers.append(f"INVALID_OPPOSING_DIRECTION:{event_id}:{side}")
            continue
        seen_directions.add(directional_key)
        directional_groups.setdefault(group_key, set()).add(side)

        identity = (
            row["sport"], row["league"], row["market_family"], row["market_identity"],
            row["period"], row["settlement_identity"], row["model_family"],
            row["model_version"], row["artifact_sha256"],
            row["calibrator_sha256"], row["dataset_sha256"],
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
        if feature_time > model_time:
            blockers.append(f"FEATURE_AFTER_MODEL_INVOCATION:{event_id}")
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
        normalized_row = {
            "outcome": outcome,
            "calibrated_probability": probability,
            "calibrated_lower_bound": lower_bound,
        }
        normalized.append(normalized_row)
        independent_members.setdefault(group_key, []).append(normalized_row)

    cohort_payload = None if cohort_identity is None else {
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
    }
    registry_check: dict[str, Any] | None = None
    if not blockers and certification_registry is not None:
        registry_check = check_certification_registry_consistency(
            certification_registry, cohort_payload or {})
        if not registry_check["consistent"]:
            blockers.extend(registry_check["blockers"])

    if blockers:
        return {
            "status": "BLOCKED_EVIDENCE_INVALID",
            "blockers": sorted(set(blockers)),
            "rows_received": len(rows or []),
            "rows_valid_for_metrics": len(normalized),
            "metrics": None,
            "certification_registry_check": (
                registry_check if registry_check is not None else "NOT_CHECKED"
            ),
            "reviewer_identity": reviewer_identity,
            "reviewer_identity_check": "CLAIMED_DISTINCTNESS_ONLY_NOT_AUTHENTICATED",
            "review_role": REVIEWER_ID,
            "certification_recommendation": "NOT_ISSUED",
            "probability_publishable": False,
            "can_execute": CAN_EXECUTE,
            "terminal_authority": TERMINAL_AUTHORITY,
        }

    metrics = _metrics(normalized, list(independent_members.values()))
    metrics["directional_two_sided_groups"] = sum(
        1 for sides in directional_groups.values() if len(sides) >= 2)
    metrics["independent_observation_count"] = len(directional_groups)
    return {
        "status": "REVIEW_EVIDENCE_COMPUTED",
        "blockers": [],
        "rows_received": len(rows),
        "rows_valid_for_metrics": len(normalized),
        "cohort_identity": cohort_payload,
        "evidence_refs": {
            "source_review": source_review_ref,
            "outcome_review": outcome_review_ref,
            "exact_cohort": exact_cohort_ref,
        },
        "metrics": metrics,
        "certification_registry_check": (
            registry_check if registry_check is not None else "NOT_CHECKED"
        ),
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
           "REVIEWER_ID", "check_certification_registry_consistency",
           "evaluate_statistical_evidence"]
