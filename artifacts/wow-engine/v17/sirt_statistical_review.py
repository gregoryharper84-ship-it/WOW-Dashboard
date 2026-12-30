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
from math import exp, isfinite, log, sqrt
from typing import Any, Mapping, Sequence

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
REVIEWER_ID = "SIRT_STATS_INDEPENDENT_REVIEWER"
ECE_BIN_COUNT = 10
WILSON_Z_95_ONE_SIDED = 1.6448536269514722
WILSON_Z_95_TWO_SIDED = 1.959963984540054

_RUNTIME_ATTESTATION_REQUIRED = (
    "attestation_id", "reviewer_identity", "implementation_owner", "runtime_id",
    "runtime_environment", "runtime_code_sha256", "attestation_status",
    "attested_by", "attestation_receipt_ref", "artifact_sha256",
    "calibrator_sha256", "issued_at", "expires_at",
)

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
    "prediction_timestamp", "model_timestamp", "feature_as_of", "locked_at", "event_start_time",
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


def _wilson_interval(
    successes: float, n: int, z: float = WILSON_Z_95_ONE_SIDED
) -> tuple[float | None, float | None]:
    if n <= 0:
        return None, None
    rate = successes / n
    z2 = z * z
    denom = 1.0 + z2 / n
    centre = rate + z2 / (2.0 * n)
    spread = z * sqrt((rate * (1.0 - rate) / n) + (z2 / (4.0 * n * n)))
    lower = max(0.0, (centre - spread) / denom)
    upper = min(1.0, (centre + spread) / denom)
    return lower, upper


def _wilson_lower(successes: float, n: int, z: float = WILSON_Z_95_ONE_SIDED) -> float | None:
    lower, _upper = _wilson_interval(successes, n, z)
    return lower


def _sigmoid(value: float) -> float:
    if value >= 0.0:
        scaled = exp(-value)
        return 1.0 / (1.0 + scaled)
    scaled = exp(value)
    return scaled / (1.0 + scaled)


def _not_estimable_calibration_fit(reason: str) -> dict[str, Any]:
    return {
        "status": "NOT_ESTIMABLE", "reason": reason,
        "intercept": None, "slope": None,
    }


def _calibration_fit(
    outcomes: Sequence[float], probabilities: Sequence[float]
) -> dict[str, Any]:
    """Descriptive logistic calibration fit: logit(P(y=1)) = a + b*logit(p).

    This is a read-only diagnostic on independent observations. It never
    refits or changes the reviewed model or calibrator.
    """
    not_estimable = _not_estimable_calibration_fit

    n = len(outcomes)
    if n < 2:
        return not_estimable("INSUFFICIENT_OBSERVATIONS")
    if any(not 0.0 < p < 1.0 for p in probabilities):
        return not_estimable("BOUNDARY_PROBABILITY")
    if min(outcomes) == max(outcomes):
        return not_estimable("CONSTANT_OUTCOME")
    logits = [log(p / (1.0 - p)) for p in probabilities]
    if max(logits) - min(logits) <= 1e-12:
        return not_estimable("CONSTANT_PROBABILITY")

    intercept = 0.0
    slope = 0.0
    converged = False
    for _iteration in range(100):
        mus = [_sigmoid(intercept + slope * x) for x in logits]
        gradient_0 = sum(y - m for y, m in zip(outcomes, mus))
        gradient_1 = sum(x * (y - m) for x, y, m in zip(logits, outcomes, mus))
        weights = [m * (1.0 - m) for m in mus]
        information_00 = sum(weights)
        information_01 = sum(w * x for w, x in zip(weights, logits))
        information_11 = sum(w * x * x for w, x in zip(weights, logits))
        determinant = information_00 * information_11 - information_01 * information_01
        if abs(determinant) <= 1e-15:
            return not_estimable("SINGULAR_INFORMATION")
        step_0 = (information_11 * gradient_0 - information_01 * gradient_1) / determinant
        step_1 = (-information_01 * gradient_0 + information_00 * gradient_1) / determinant
        if not (isfinite(step_0) and isfinite(step_1)):
            return not_estimable("NUMERICAL_FAILURE")
        intercept += step_0
        slope += step_1
        if max(abs(step_0), abs(step_1)) <= 1e-11:
            converged = True
            break
    if not converged or not (isfinite(intercept) and isfinite(slope)):
        return not_estimable("NOT_CONVERGED")
    return {
        "status": "ESTIMATED", "reason": None,
        "intercept": intercept, "slope": slope,
    }


def _metrics(
    rows: Sequence[dict[str, Any]],
    contract_groups: Sequence[Sequence[dict[str, Any]]] | None = None,
    *,
    event_clusters: Sequence[Sequence[dict[str, Any]]] | None = None,
    repeated_event_dependence: bool = False,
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

    # Descriptive aggregates use event-contract groups (one group per event
    # contract; opposite sides of one contract share a group). Inferential
    # diagnostics use event clusters. When an event holds more than one
    # contract (repeated line/market) or more than one side of one contract,
    # independence-based inference is withheld pending an approved clustered
    # method. Each event cluster counts once even when it holds several rows.
    groups = contract_groups if contract_groups is not None else [[r] for r in rows]
    clusters = event_clusters if event_clusters is not None else groups
    independent_outcomes = [
        sum(int(r["outcome"]) for r in group) / len(group) for group in groups
    ]
    independent_probabilities = [
        sum(float(r["calibrated_probability"]) for r in group) / len(group)
        for group in groups
    ]
    independent_lower_bounds = [
        sum(float(r["calibrated_lower_bound"]) for r in group) / len(group)
        for group in groups
    ]
    independent_n = len(independent_outcomes)
    independent_hit_rate = sum(independent_outcomes) / independent_n
    independent_mean_lb = sum(independent_lower_bounds) / independent_n
    cluster_outcomes = [
        sum(int(r["outcome"]) for r in cluster) / len(cluster) for cluster in clusters
    ]
    cluster_probabilities = [
        sum(float(r["calibrated_probability"]) for r in cluster) / len(cluster)
        for cluster in clusters
    ]
    cluster_n = len(cluster_outcomes)
    cluster_successes = sum(cluster_outcomes)
    # Two sides of one contract or several contracts on one event share event
    # dependence. A repeated event is withheld under its own typed status; a
    # two-sided pair also has a fractional group mean, so a binomial Wilson
    # interval is not valid. Withhold independence-based inference for both.
    has_multirow_event_cluster = any(len(cluster) > 1 for cluster in clusters)
    withholding_status: str | None
    if repeated_event_dependence:
        withholding_status = "WITHHELD_REPEATED_EVENT_DEPENDENCE"
    elif has_multirow_event_cluster:
        withholding_status = "WITHHELD_DEPENDENT_GROUP"
    else:
        withholding_status = None
    inference_withheld = withholding_status is not None
    if withholding_status is not None:
        wilson: float | None = None
        wilson_two_lower: float | None = None
        wilson_two_upper: float | None = None
        wilson_successes: float | None = None
        wilson_status = withholding_status
    else:
        wilson = _wilson_lower(cluster_successes, cluster_n)
        wilson_two_lower, wilson_two_upper = _wilson_interval(
            cluster_successes, cluster_n, WILSON_Z_95_TWO_SIDED)
        wilson_successes = cluster_successes
        wilson_status = "COMPUTED_INDEPENDENT_OBSERVATIONS"

    relative_attainment = (
        independent_hit_rate / independent_mean_lb
        if independent_mean_lb > 0.0 else None
    )
    row_level_relative_attainment = hit_rate / mean_lb if mean_lb > 0.0 else None

    lower_bound_bins: list[dict[str, Any]] = []
    violation_bins: list[int] = []
    zero_bound_observation_count = sum(
        1 for lb in independent_lower_bounds if lb <= 0.0)
    for index in range(ECE_BIN_COUNT):
        low, high = index / ECE_BIN_COUNT, (index + 1) / ECE_BIN_COUNT
        # A zero lower bound proves no reliability and is excluded from the
        # reliability denominator rather than counted as covered.
        members = [
            (lb, y) for lb, y in zip(independent_lower_bounds, independent_outcomes)
            if lb > 0.0 and (
                low <= lb < high or (index == ECE_BIN_COUNT - 1 and lb == 1.0))
        ]
        if not members:
            continue
        avg_lb = sum(lb for lb, _ in members) / len(members)
        observed = sum(y for _, y in members) / len(members)
        covered = observed >= avg_lb
        if not covered:
            violation_bins.append(index)
        if inference_withheld:
            bin_interval: dict[str, float | None] | None = None
            bin_wilson_status = withholding_status
        else:
            bin_lower, bin_upper = _wilson_interval(
                sum(y for _, y in members), len(members), WILSON_Z_95_TWO_SIDED)
            bin_interval = {"lower": bin_lower, "upper": bin_upper}
            bin_wilson_status = "COMPUTED_INDEPENDENT_OBSERVATIONS"
        lower_bound_bins.append({
            "bin": index, "lower_edge": low, "upper_edge": high,
            "n": len(members), "mean_lower_bound": avg_lb,
            "observed_rate": observed, "absolute_gap": abs(observed - avg_lb),
            "relative_attainment": observed / avg_lb,
            "covered": covered,
            "observed_below_lower_bound": not covered,
            "observed_rate_wilson_95_interval": bin_interval,
            "observed_rate_wilson_95_status": bin_wilson_status,
        })

    populated_bin_count = len(lower_bound_bins)
    covered_bins = [entry for entry in lower_bound_bins if entry["covered"]]
    informative_observation_count = sum(entry["n"] for entry in lower_bound_bins)
    bin_pass_fraction = (
        len(covered_bins) / populated_bin_count if populated_bin_count else None
    )
    observation_pass_fraction = (
        sum(entry["n"] for entry in covered_bins) / informative_observation_count
        if informative_observation_count else None
    )

    if repeated_event_dependence:
        calibration_fit = _not_estimable_calibration_fit("REPEATED_EVENT_DEPENDENCE")
    elif has_multirow_event_cluster:
        calibration_fit = _not_estimable_calibration_fit(
            "DEPENDENT_GROUP_FRACTIONAL_OUTCOMES")
    else:
        calibration_fit = _calibration_fit(
            cluster_outcomes, cluster_probabilities)
    return {
        "n": n,
        "descriptive_aggregation_unit": "EVENT_CONTRACT_GROUP",
        "inferential_aggregation_unit": "EVENT_CLUSTER",
        "mean_calibrated_probability": mean_p,
        "observed_hit_rate": hit_rate,
        "independent_hit_rate": independent_hit_rate,
        "calibration_bias_observed_minus_predicted": hit_rate - mean_p,
        "brier_score": brier,
        "log_loss": log_loss,
        "ece_10_equal_width_bins": ece,
        "calibration_bin_count": len(bins),
        "calibration_bins": bins,
        "calibration_fit_status": calibration_fit["status"],
        "calibration_fit_reason": calibration_fit["reason"],
        "calibration_fit_n": cluster_n,
        "calibration_intercept": calibration_fit["intercept"],
        "calibration_slope": calibration_fit["slope"],
        "mean_calibrated_lower_bound": mean_lb,
        "independent_mean_calibrated_lower_bound": independent_mean_lb,
        "wilson_95_one_sided_lower_hit_rate": wilson,
        "wilson_95_two_sided_lower_hit_rate": wilson_two_lower,
        "wilson_95_two_sided_upper_hit_rate": wilson_two_upper,
        "wilson_interval_status": wilson_status,
        "inference_withheld": inference_withheld,
        "inference_independence_status": (
            withholding_status if withholding_status is not None
            else "INDEPENDENT_EVENT_CLUSTERS"
        ),
        "wilson_independent_n": cluster_n,
        "wilson_independent_successes": wilson_successes,
        "lower_bound_empirical_gap": hit_rate - mean_lb,
        "independent_lower_bound_empirical_gap": independent_hit_rate - independent_mean_lb,
        "lower_bound_wilson_gap": None if wilson is None else wilson - independent_mean_lb,
        "lower_bound_relative_attainment": relative_attainment,
        "row_level_lower_bound_relative_attainment": row_level_relative_attainment,
        "lower_bound_relative_attainment_interpretation": (
            "OBSERVED_HIT_RATE_DIVIDED_BY_MEAN_LOWER_BOUND_NOT_EMPIRICAL_COVERAGE"
        ),
        "lower_bound_formal_coverage_status": (
            "NOT_ESTIMABLE_FROM_SINGLE_COHORT_WITHOUT_KNOWN_TRUE_PROBABILITIES"
        ),
        "lower_bound_reliability_bin_pass_fraction": bin_pass_fraction,
        "lower_bound_reliability_observation_pass_fraction": observation_pass_fraction,
        "lower_bound_reliability_passing_bin_count": len(covered_bins),
        "lower_bound_reliability_informative_bin_count": populated_bin_count,
        "lower_bound_reliability_populated_bin_count": populated_bin_count,
        "lower_bound_reliability_informative_observation_count": (
            informative_observation_count),
        "lower_bound_noninformative_zero_bound_count": zero_bound_observation_count,
        "lower_bound_reliability_method": (
            "EQUAL_WIDTH_LOWER_BOUND_BIN_RELIABILITY_EXCLUDING_ZERO_BOUNDS_"
            "ON_INDEPENDENT_GROUPS_NOT_FORMAL_COVERAGE"
        ),
        "lower_bound_reliability_bins": lower_bound_bins,
        "lower_bound_reliability_violation_bins": violation_bins,
        "lower_bound_reliability_violation_count": len(violation_bins),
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


def check_runtime_identity_attestation(
    attestation: Mapping[str, Any] | None,
    *,
    reviewer_identity: str,
    implementation_owner: str,
    cohort_identity: Mapping[str, Any] | None,
    expected_runtime_code_sha256: str | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    """Validate a supplied runtime identity attestation without side effects.

    The check verifies declared bindings and compares the runtime code hash with
    a caller-supplied expected hash. It does not hold a trust root or signature
    key, so a valid result is not cryptographic authentication and the expected
    hash is not independently authenticated by this evaluator.
    """
    if not isinstance(attestation, Mapping):
        return _runtime_attestation_result(
            ["RUNTIME_IDENTITY_ATTESTATION_INVALID"], None, reviewer_identity,
            implementation_owner)

    attestation_id = str(attestation.get("attestation_id") or "").strip()
    label = attestation_id or "UNKNOWN"
    missing = [
        key for key in _RUNTIME_ATTESTATION_REQUIRED
        if not isinstance(attestation.get(key), str) or not attestation[key].strip()
    ]
    blockers: list[str] = []
    if missing:
        blockers.append(f"RUNTIME_IDENTITY_ATTESTATION_INVALID:{label}")
    if attestation.get("can_execute") is not False:
        blockers.append(
            f"RUNTIME_IDENTITY_ATTESTATION_CAN_EXECUTE_FORBIDDEN:{label}")
    if str(attestation.get("attestation_status") or "").strip().upper() != "VERIFIED":
        blockers.append(f"RUNTIME_IDENTITY_ATTESTATION_NOT_VERIFIED:{label}")
    runtime_code_sha256 = str(attestation.get("runtime_code_sha256") or "").strip().lower()
    if not _sha256(runtime_code_sha256):
        blockers.append(
            f"RUNTIME_IDENTITY_ATTESTATION_RUNTIME_CODE_SHA_INVALID:{label}")
    expected_code_sha256 = str(expected_runtime_code_sha256 or "").strip().lower()
    expected_code_valid = _sha256(expected_code_sha256)
    if not expected_code_valid:
        blockers.append("RUNTIME_IDENTITY_ATTESTATION_EXPECTED_CODE_HASH_MISSING")
    elif runtime_code_sha256 != expected_code_sha256:
        blockers.append(
            f"RUNTIME_IDENTITY_ATTESTATION_RUNTIME_CODE_MISMATCH:{label}")
    if (not isinstance(attestation.get("reviewer_identity"), str)
            or attestation["reviewer_identity"].strip() != str(reviewer_identity or "").strip()):
        blockers.append(f"RUNTIME_IDENTITY_ATTESTATION_REVIEWER_MISMATCH:{label}")
    if (not isinstance(attestation.get("implementation_owner"), str)
            or attestation["implementation_owner"].strip() != str(implementation_owner or "").strip()):
        blockers.append(
            f"RUNTIME_IDENTITY_ATTESTATION_IMPLEMENTATION_OWNER_MISMATCH:{label}")
    attester = str(attestation.get("attested_by") or "").strip()
    if not attester or attester in {
            str(reviewer_identity or "").strip(), str(implementation_owner or "").strip()}:
        blockers.append(
            f"RUNTIME_IDENTITY_ATTESTATION_ATTESTER_NOT_INDEPENDENT:{label}")

    if not isinstance(cohort_identity, Mapping):
        blockers.append("RUNTIME_IDENTITY_ATTESTATION_COHORT_UNAVAILABLE")
    else:
        cohort_artifact = str(cohort_identity.get("artifact_sha256") or "").strip().lower()
        cohort_calibrator = str(cohort_identity.get("calibrator_sha256") or "").strip().lower()
        if not _sha256(cohort_artifact) or not _sha256(cohort_calibrator):
            blockers.append("RUNTIME_IDENTITY_ATTESTATION_COHORT_UNAVAILABLE")
        else:
            if str(attestation.get("artifact_sha256") or "").strip().lower() != cohort_artifact:
                blockers.append(
                    f"RUNTIME_IDENTITY_ATTESTATION_ARTIFACT_MISMATCH:{label}")
            if str(attestation.get("calibrator_sha256") or "").strip().lower() != cohort_calibrator:
                blockers.append(
                    f"RUNTIME_IDENTITY_ATTESTATION_CALIBRATOR_MISMATCH:{label}")

    issued_time = _aware_time(attestation.get("issued_at"))
    expires_time = _aware_time(attestation.get("expires_at"))
    reference_time: datetime | None
    if now is None:
        reference_time = datetime.now(timezone.utc)
    elif isinstance(now, str):
        reference_time = _aware_time(now)
    elif isinstance(now, datetime) and now.tzinfo is not None:
        reference_time = now.astimezone(timezone.utc)
    else:
        reference_time = None
    if issued_time is None or expires_time is None or reference_time is None:
        blockers.append(f"RUNTIME_IDENTITY_ATTESTATION_INVALID_TIMESTAMP:{label}")
    elif expires_time <= issued_time:
        blockers.append(
            f"RUNTIME_IDENTITY_ATTESTATION_INVALID_VALIDITY_WINDOW:{label}")
    elif issued_time > reference_time:
        blockers.append(f"RUNTIME_IDENTITY_ATTESTATION_NOT_YET_VALID:{label}")
    elif expires_time <= reference_time:
        blockers.append(f"RUNTIME_IDENTITY_ATTESTATION_EXPIRED:{label}")

    details = {
        "runtime_id": str(attestation.get("runtime_id") or "").strip() or None,
        "runtime_environment": str(attestation.get("runtime_environment") or "").strip() or None,
        "runtime_code_sha256": runtime_code_sha256 or None,
        "expected_runtime_code_sha256": (
            expected_code_sha256 if expected_code_valid else None),
        "runtime_code_matches_expected": bool(
            _sha256(runtime_code_sha256) and expected_code_valid
            and runtime_code_sha256 == expected_code_sha256),
        "attested_by": attester or None,
        "attestation_receipt_ref": (
            str(attestation.get("attestation_receipt_ref") or "").strip() or None),
        "attestation_status": (
            str(attestation.get("attestation_status") or "").strip() or None),
    }
    return _runtime_attestation_result(
        blockers, attestation_id or None, reviewer_identity, implementation_owner,
        details=details)


def _runtime_attestation_result(
    blockers: list[str], attestation_id: str | None,
    reviewer_identity: str, implementation_owner: str,
    *, details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    blockers = sorted(set(blockers))
    valid = not blockers
    result = {
        "status": (
            "RUNTIME_IDENTITY_ATTESTATION_VALID" if valid
            else "RUNTIME_IDENTITY_ATTESTATION_INVALID"
        ),
        "attested": valid,
        "blockers": blockers,
        "attestation_id": attestation_id,
        "reviewer_identity": reviewer_identity,
        "implementation_owner": implementation_owner,
        "runtime_id": None,
        "runtime_environment": None,
        "runtime_code_sha256": None,
        "expected_runtime_code_sha256": None,
        "expected_code_hash_anchor": (
            "CALLER_SUPPLIED_NOT_AUTHENTICATED_BY_EVALUATOR"
        ),
        "runtime_code_matches_expected": False,
        "attested_by": None,
        "attestation_receipt_ref": None,
        "attestation_status": None,
        "interpretation": (
            "SUPPLIED_ATTESTATION_BINDINGS_MATCHED_CALLER_EXPECTED_RUNTIME_CODE_"
            "NOT_CRYPTOGRAPHICALLY_VERIFIED"
        ),
        "certification_recommendation": "NOT_ISSUED",
        "probability_publishable": False,
        "can_execute": CAN_EXECUTE,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    if details:
        result.update(details)
    return result


def _reviewer_identity_check(runtime_check: Mapping[str, Any] | None) -> str:
    if runtime_check is None:
        return "CLAIMED_DISTINCTNESS_ONLY_NOT_AUTHENTICATED"
    if runtime_check.get("attested") is True:
        return (
            "RUNTIME_IDENTITY_ATTESTATION_BINDINGS_AND_CALLER_EXPECTED_CODE_"
            "MATCHED_NOT_CRYPTOGRAPHICALLY_VERIFIED"
        )
    return "RUNTIME_IDENTITY_ATTESTATION_REJECTED"


def evaluate_statistical_evidence(
    rows: Sequence[Mapping[str, Any]],
    *,
    reviewer_identity: str,
    implementation_owner: str,
    source_review_ref: str,
    outcome_review_ref: str,
    exact_cohort_ref: str,
    certification_registry: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None = None,
    runtime_identity_attestation: Mapping[str, Any] | None = None,
    expected_runtime_code_sha256: str | None = None,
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
    seen_directions: set[tuple[str, str, str, str, str, str]] = set()
    # Contract groups describe distinct event contracts; event clusters are the
    # predeclared dependence unit. Two sides of one contract share a contract
    # group, and several contracts on one event share an event cluster.
    # HOME/AWAY are event-level sides; other sides key the contract subject by
    # participant so different players or props on one event stay distinct.
    directional_groups: dict[tuple[str, str, str, str, str], set[str]] = {}
    directional_outcomes: dict[tuple[str, str, str, str, str], dict[str, int]] = {}
    event_contract_sides: dict[tuple[str, str, str, str], set[str]] = {}
    contract_members: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = {}
    event_members: dict[str, list[dict[str, Any]]] = {}
    event_contract_groups: dict[str, set[tuple[str, str, str, str, str]]] = {}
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
        row_blocker_count = len(blockers)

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
        participant = str(row["participant"]).strip().casefold()
        opponent = str(row["opponent"]).strip().casefold()
        contract_subject = (
            "" if side in {"HOME", "AWAY"} else f"{participant}|{opponent}")
        base_contract_key = (event_id, market_identity, period, line)
        group_key = base_contract_key + (contract_subject,)
        directional_key = group_key + (side,)
        existing_sides = directional_groups.get(group_key, set())
        event_level_sides = event_contract_sides.get(base_contract_key, set())
        if directional_key in seen_directions:
            # Same event, market, period, contract subject, direction and line
            # twice: a duplicated directional row, not an opposing pair.
            blockers.append(f"DUPLICATE_EVENT_ID:{event_id}")
            blockers.append(f"DUPLICATE_DIRECTIONAL_ROW:{event_id}:{side}")
        elif existing_sides and _OPPOSITE_SELECTION_SIDE[side] not in existing_sides:
            # A second side is legitimate only when it is the exact opposite of
            # the existing side for this event contract.
            blockers.append(f"INVALID_OPPOSING_DIRECTION:{event_id}:{side}")
            continue
        elif (
            ({side} & {"HOME", "AWAY"} or event_level_sides & {"HOME", "AWAY"})
            and event_level_sides
            and _OPPOSITE_SELECTION_SIDE[side] not in event_level_sides
        ):
            # HOME/AWAY are event-level two-sided sides; another side kind on
            # the same event contract is not a valid opposite.
            blockers.append(f"INVALID_OPPOSING_DIRECTION:{event_id}:{side}")
            continue
        seen_directions.add(directional_key)
        directional_groups.setdefault(group_key, set()).add(side)
        event_contract_sides.setdefault(base_contract_key, set()).add(side)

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
        locked_time = _aware_time(row["locked_at"])
        event_time = _aware_time(row["event_start_time"])
        event_end_time = _aware_time(row["event_end_time"])
        settled_time = _aware_time(row["settled_at"])
        if None in (prediction_time, model_time, feature_time, locked_time,
                    event_time, event_end_time, settled_time):
            blockers.append(f"INVALID_OR_NAIVE_TIMESTAMP:{event_id}")
            continue
        if (prediction_time >= event_time or model_time >= event_time
                or feature_time >= event_time or locked_time >= event_time):
            blockers.append(f"PREGAME_TEMPORAL_LEAKAGE:{event_id}")
        if feature_time > model_time:
            blockers.append(f"FEATURE_AFTER_MODEL_INVOCATION:{event_id}")
        if model_time > prediction_time:
            blockers.append(f"MODEL_INVOCATION_AFTER_PREDICTION:{event_id}")
        if model_time > locked_time:
            blockers.append(f"MODEL_INVOCATION_AFTER_IMMUTABLE_LOCK:{event_id}")
        if prediction_time > locked_time:
            blockers.append(f"PREDICTION_AFTER_IMMUTABLE_LOCK:{event_id}")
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
        side_outcomes = directional_outcomes.setdefault(group_key, {})
        opposite_side = _OPPOSITE_SELECTION_SIDE[side]
        if opposite_side in side_outcomes and side_outcomes[opposite_side] + outcome != 1:
            blockers.append(f"CONTRADICTORY_TWO_SIDED_OUTCOME:{event_id}:{side}")
        side_outcomes[side] = outcome
        if len(blockers) == row_blocker_count:
            normalized.append(normalized_row)
            contract_members.setdefault(group_key, []).append(normalized_row)
            event_members.setdefault(event_id, []).append(normalized_row)
            event_contract_groups.setdefault(event_id, set()).add(group_key)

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
    runtime_check: dict[str, Any] | None = None
    if runtime_identity_attestation is not None:
        runtime_check = check_runtime_identity_attestation(
            runtime_identity_attestation,
            reviewer_identity=reviewer_identity,
            implementation_owner=implementation_owner,
            cohort_identity=cohort_payload,
            expected_runtime_code_sha256=expected_runtime_code_sha256,
        )
        if not runtime_check["attested"]:
            blockers.extend(runtime_check["blockers"])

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
            "runtime_identity_attestation_check": (
                runtime_check if runtime_check is not None else "NOT_PROVIDED"
            ),
            "reviewer_identity": reviewer_identity,
            "reviewer_identity_check": _reviewer_identity_check(runtime_check),
            "review_role": REVIEWER_ID,
            "certification_recommendation": "NOT_ISSUED",
            "probability_publishable": False,
            "can_execute": CAN_EXECUTE,
            "terminal_authority": TERMINAL_AUTHORITY,
        }

    repeated_event_dependence = any(
        len(group_keys) > 1 for group_keys in event_contract_groups.values())
    metrics = _metrics(
        normalized,
        list(contract_members.values()),
        event_clusters=list(event_members.values()),
        repeated_event_dependence=repeated_event_dependence)
    metrics["directional_two_sided_groups"] = sum(
        1 for sides in directional_groups.values() if len(sides) >= 2)
    metrics["distinct_event_count"] = len(event_members)
    metrics["contract_group_count"] = len(directional_groups)
    metrics["independent_observation_count"] = len(event_members)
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
        "runtime_identity_attestation_check": (
            runtime_check if runtime_check is not None else "NOT_PROVIDED"
        ),
        "reviewer_identity": reviewer_identity,
        "reviewer_identity_check": _reviewer_identity_check(runtime_check),
        "review_role": REVIEWER_ID,
        "certification_recommendation": "NOT_ISSUED",
        "interpretation": "DESCRIPTIVE_RECOMPUTATION_ONLY_REQUIRES_INDEPENDENT_STATISTICAL_JUDGMENT_AND_GOVERNED_POLICY",
        "probability_publishable": False,
        "can_execute": CAN_EXECUTE,
        "terminal_authority": TERMINAL_AUTHORITY,
    }


__all__ = ["CAN_EXECUTE", "PROBABILITY_PUBLISHABLE", "TERMINAL_AUTHORITY",
           "REVIEWER_ID", "check_certification_registry_consistency",
           "check_runtime_identity_attestation",
           "evaluate_statistical_evidence"]
