"""V17 immutable postmortem learning helpers.

Settled outcomes remain exact wins/losses/pushes under the recorded pregame market.
Near-miss metadata is diagnostic only and MUST NOT rewrite the official result,
model probability, calibration, or historical win/loss record.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from math import isfinite
from typing import Any, Mapping, Sequence

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
POSTMORTEM_HANDOFF_SCHEMA_VERSION = "WOW17_STRUCTURED_POSTMORTEM_HANDOFF_V1"

POSTMORTEM_ROOT_CAUSE_CATEGORIES: tuple[str, ...] = (
    "OPPORTUNITY_PROJECTION_ERROR",
    "MINUTES_AND_USAGE_ERROR",
    "INJURY_AND_AVAILABILITY_ERROR",
    "TRADE_AND_DEBUT_BIAS",
    "MATCHUP_ERROR",
    "SOURCE_FRESHNESS_AND_INTEGRITY_ERROR",
    "CALIBRATION_ERROR",
    "CORRELATION_ERROR",
    "GAME_SCRIPT_ERROR",
    "NORMAL_STATISTICAL_VARIANCE",
    "INSUFFICIENT_EVIDENCE",
)

_CATEGORY_COMPONENT_ROUTE: dict[str, tuple[str, str, str]] = {
    "OPPORTUNITY_PROJECTION_ERROR": ("opportunity_intelligence", "AUDIT_OPPORTUNITY_FEATURES_AND_ABLATE", "ELIGIBLE_FOR_OFFLINE_RESEARCH"),
    "MINUTES_AND_USAGE_ERROR": ("minutes_and_usage_regime", "VALIDATE_PER_MINUTE_RATES_AND_USAGE_COHORTS", "ELIGIBLE_FOR_OFFLINE_RESEARCH"),
    "INJURY_AND_AVAILABILITY_ERROR": ("symmetric_availability_gate", "HARDEN_PREGAME_INJURY_AND_LINEUP_GATING", "ROUTE_TO_DATA_INTEGRITY_OWNER"),
    "TRADE_AND_DEBUT_BIAS": ("role_regime_transition_cohort", "ISOLATE_NEW_TEAM_TRANSITION_REGIME", "ELIGIBLE_FOR_OFFLINE_RESEARCH"),
    "MATCHUP_ERROR": ("opponent_environment_layer", "TEST_OPPONENT_PACE_AND_DEFENSE_ABLATION", "ELIGIBLE_FOR_OFFLINE_RESEARCH"),
    "SOURCE_FRESHNESS_AND_INTEGRITY_ERROR": ("evidence_acquisition_and_provenance", "REPAIR_SOURCE_FRESHNESS_AND_DIGEST_CHECKS", "ROUTE_TO_DATA_INTEGRITY_OWNER"),
    "CALIBRATION_ERROR": ("dynamic_calibration_refit", "EVALUATE_DIRECTIONAL_RECALIBRATION_ON_HOLDOUT", "ELIGIBLE_FOR_OFFLINE_RESEARCH"),
    "CORRELATION_ERROR": ("copula_joint_dependence", "REVALIDATE_COMPONENT_COPULA_CORRELATION", "ELIGIBLE_FOR_OFFLINE_RESEARCH"),
    "GAME_SCRIPT_ERROR": ("blowout_and_game_script_regimes", "REVALIDATE_COMPETITIVE_VS_BLOWOUT_WEIGHTS", "ELIGIBLE_FOR_OFFLINE_RESEARCH"),
    "NORMAL_STATISTICAL_VARIANCE": ("none", "NO_RETRAIN_PRESERVE_INCUMBENT", "INELIGIBLE_VARIANCE_ONLY"),
    "INSUFFICIENT_EVIDENCE": ("evidence_collection", "COLLECT_INDEPENDENT_PREGAME_AND_SETTLED_EVIDENCE", "INELIGIBLE_INSUFFICIENT_EVIDENCE"),
}


def classify_postmortem_root_cause(
    *,
    proposed_category: str,
    supporting_evidence: Sequence[Mapping[str, Any]] | None,
    cohort_n: int = 1,
    min_systematic_n: int = 15,
    source_integrity_defect_proven: bool = False,
    within_expected_variance: bool = False,
) -> dict[str, Any]:
    """Deterministically classify postmortem root cause without inferring causality from a single loss.

    Distinguishes insufficient evidence (thin cohort or empty evidence) from proven
    normal statistical variance (sufficient cohort within expected statistical bounds).
    """
    cat = _norm(proposed_category)
    if cat not in POSTMORTEM_ROOT_CAUSE_CATEGORIES:
        cat = "INSUFFICIENT_EVIDENCE"
    evidence_items = [dict(x) for x in (supporting_evidence or []) if isinstance(x, Mapping)]
    valid_n = not isinstance(cohort_n, bool) and isinstance(cohort_n, int) and cohort_n >= min_systematic_n

    if cat in {"SOURCE_FRESHNESS_AND_INTEGRITY_ERROR", "INJURY_AND_AVAILABILITY_ERROR"} and source_integrity_defect_proven and evidence_items:
        resolved = cat
        confidence = "DETERMINISTIC_INTEGRITY_DEFECT"
    elif not evidence_items:
        resolved = "INSUFFICIENT_EVIDENCE"
        confidence = "INSUFFICIENT_EVIDENCE"
    elif cat == "INSUFFICIENT_EVIDENCE":
        resolved = "INSUFFICIENT_EVIDENCE"
        confidence = "INSUFFICIENT_EVIDENCE"
    elif not valid_n:
        # QA 7818841151: thin cohort is insufficient evidence, NOT proven normal variance
        resolved = "INSUFFICIENT_EVIDENCE"
        confidence = "THIN_COHORT_INSUFFICIENT_EVIDENCE"
    elif cat == "NORMAL_STATISTICAL_VARIANCE" or within_expected_variance:
        resolved = "NORMAL_STATISTICAL_VARIANCE"
        confidence = "SUFFICIENT_COHORT_WITHIN_EXPECTED_VARIANCE"
    else:
        resolved = cat
        confidence = "SYSTEMATIC_HYPOTHESIS_RESEARCH_ONLY"

    component, corrective_action, eligibility = _CATEGORY_COMPONENT_ROUTE[resolved]
    return {
        "proposed_category": cat,
        "resolved_category": resolved,
        "affected_component": component,
        "proposed_corrective_action": corrective_action,
        "trainer_eligibility": eligibility,
        "classification_confidence": confidence,
        "cohort_n": int(cohort_n) if not isinstance(cohort_n, bool) else 0,
        "min_systematic_n": min_systematic_n,
        "research_only": True,
        "can_execute": False,
    }


def build_structured_learning_handoff(
    *,
    original_forecast_identity: Mapping[str, Any],
    original_pregame_evidence: Mapping[str, Any],
    official_settlement: Mapping[str, Any],
    root_cause_hypothesis: str,
    supporting_evidence: Sequence[Mapping[str, Any]] | None,
    uncertainty: Mapping[str, Any],
    cohort_n: int = 1,
    min_systematic_n: int = 15,
    source_integrity_defect_proven: bool = False,
    validation_requirements: Sequence[str] = (
        "EVENT_GROUPED_CHRONOLOGICAL_HOLDOUT",
        "PAIRED_INCUMBENT_COMPARISON",
        "CALIBRATION_AND_LOWER_BOUND_RELIABILITY",
    ),
) -> dict[str, Any]:
    """Build an auditable, deterministic learning handoff preserving all 11 required fields."""
    if not isinstance(original_forecast_identity, Mapping) or not str(original_forecast_identity.get("prediction_id") or "").strip():
        raise ValueError("ORIGINAL_FORECAST_IDENTITY_REQUIRED")
    if not isinstance(original_pregame_evidence, Mapping) or not original_pregame_evidence:
        raise ValueError("ORIGINAL_PREGAME_EVIDENCE_REQUIRED")
    if not isinstance(official_settlement, Mapping) or not str(official_settlement.get("official_result") or "").strip():
        raise ValueError("OFFICIAL_SETTLEMENT_REQUIRED")
    if not isinstance(uncertainty, Mapping) or not uncertainty:
        raise ValueError("EXPLICIT_UNCERTAINTY_REQUIRED")

    classification = classify_postmortem_root_cause(
        proposed_category=root_cause_hypothesis,
        supporting_evidence=supporting_evidence,
        cohort_n=cohort_n,
        min_systematic_n=min_systematic_n,
        source_integrity_defect_proven=source_integrity_defect_proven,
    )
    evidence_list = [dict(x) for x in (supporting_evidence or []) if isinstance(x, Mapping)]
    experiment_seed = {
        "schema_version": POSTMORTEM_HANDOFF_SCHEMA_VERSION,
        "prediction_id": original_forecast_identity.get("prediction_id"),
        "resolved_category": classification["resolved_category"],
        "affected_component": classification["affected_component"],
    }
    experiment_id = sha256(
        json.dumps(experiment_seed, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    return {
        "schema_version": POSTMORTEM_HANDOFF_SCHEMA_VERSION,
        "original_forecast_identity": dict(original_forecast_identity),
        "original_pregame_evidence": dict(original_pregame_evidence),
        "official_settlement": dict(official_settlement),
        "root_cause_hypothesis": classification["resolved_category"],
        "proposed_root_cause_category": classification["proposed_category"],
        "supporting_evidence": evidence_list,
        "affected_component": classification["affected_component"],
        "proposed_corrective_action": classification["proposed_corrective_action"],
        "experiment_id": experiment_id,
        "validation_requirements": list(validation_requirements),
        "trainer_eligibility": classification["trainer_eligibility"],
        "uncertainty": dict(uncertainty),
        "classification_confidence": classification["classification_confidence"],
        "research_only": True,
        "probability_publishable": False,
        "automatic_promotion": False,
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }

WIN_RESULTS = {"WIN", "WON", "SETTLED_WIN"}
LOSS_RESULTS = {"LOSS", "LOST", "SETTLED_LOSS"}
PUSH_RESULTS = {"PUSH", "TIE", "VOID", "REFUND"}
MORE_DIRECTIONS = {"MORE", "OVER", "YES_MORE"}
LESS_DIRECTIONS = {"LESS", "UNDER", "YES_LESS"}


def _norm(value: Any) -> str:
    return str(value or "").strip().upper()


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if isfinite(value) else None


def signed_distance_to_threshold(*, actual_value: Any, line: Any, direction: Any) -> float | None:
    """Return selected-side clearance distance for scalar exact-line outcomes.

    Positive means the selected direction cleared the recorded line, negative means
    it missed, and zero means the outcome landed exactly on the numerical boundary.
    Non-scalar markets such as moneyline winners return ``None``.
    """
    actual = _number(actual_value)
    threshold = _number(line)
    side = _norm(direction)
    if actual is None or threshold is None:
        return None
    if side in MORE_DIRECTIONS:
        return actual - threshold
    if side in LESS_DIRECTIONS:
        return threshold - actual
    return None


def close_miss_flag(
    *,
    official_result: Any,
    signed_distance: float | None,
    close_miss_tolerance: float | None,
) -> bool | None:
    """Classify a numerical loss as close only when a lane supplies a tolerance.

    A universal tolerance is intentionally prohibited because one unit has different
    meaning across strikeouts, pitches, games, points, yards and other markets.
    """
    if close_miss_tolerance is None or signed_distance is None:
        return None
    tolerance = _number(close_miss_tolerance)
    if tolerance is None or tolerance < 0:
        raise ValueError("INVALID_CLOSE_MISS_TOLERANCE")
    if _norm(official_result) not in LOSS_RESULTS:
        return False
    return signed_distance < 0 and abs(signed_distance) <= tolerance


@dataclass(frozen=True)
class PostmortemOutcome:
    prediction_id: str
    official_result: str
    settlement_source: str
    settlement_timestamp: str
    closing_market_probability: float | None
    observed_path: str | None
    process_classification: str | None
    actual_value: float | None
    signed_distance_to_threshold: float | None
    close_miss_flag: bool | None
    close_miss_tolerance: float | None
    duplicate_thesis_count: int
    cards_killed: int
    critical_leg_rank: int | None
    can_execute: bool = CAN_EXECUTE

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_postmortem_outcome(
    prediction: Mapping[str, Any],
    *,
    official_result: str,
    settlement_source: str,
    settlement_timestamp: str,
    actual_value: Any = None,
    closing_market_probability: Any = None,
    observed_path: str | None = None,
    process_classification: str | None = None,
    close_miss_tolerance: float | None = None,
    duplicate_thesis_count: int = 1,
    cards_killed: int = 0,
    critical_leg_rank: int | None = None,
) -> PostmortemOutcome:
    """Append learning metadata while preserving immutable pregame grading."""
    prediction_id = str(prediction.get("prediction_id") or "").strip()
    if not prediction_id:
        raise ValueError("PREDICTION_ID_REQUIRED")
    if not str(settlement_source or "").strip():
        raise ValueError("SETTLEMENT_SOURCE_REQUIRED")
    if not str(settlement_timestamp or "").strip():
        raise ValueError("SETTLEMENT_TIMESTAMP_REQUIRED")
    result = _norm(official_result)
    if result not in WIN_RESULTS | LOSS_RESULTS | PUSH_RESULTS:
        raise ValueError("OFFICIAL_RESULT_UNRECOGNIZED")
    if isinstance(duplicate_thesis_count, bool) or int(duplicate_thesis_count) < 1:
        raise ValueError("INVALID_DUPLICATE_THESIS_COUNT")
    if isinstance(cards_killed, bool) or int(cards_killed) < 0:
        raise ValueError("INVALID_CARDS_KILLED")
    if critical_leg_rank is not None and (
        isinstance(critical_leg_rank, bool) or int(critical_leg_rank) < 1
    ):
        raise ValueError("INVALID_CRITICAL_LEG_RANK")

    distance = signed_distance_to_threshold(
        actual_value=actual_value,
        line=prediction.get("exact_line", prediction.get("line")),
        direction=prediction.get("direction", prediction.get("side")),
    )
    close = close_miss_flag(
        official_result=result,
        signed_distance=distance,
        close_miss_tolerance=close_miss_tolerance,
    )
    actual = _number(actual_value)
    closing = _number(closing_market_probability)
    if closing is not None and not 0.0 <= closing <= 1.0:
        raise ValueError("INVALID_CLOSING_MARKET_PROBABILITY")

    # Governance invariant: close-miss information is metadata only. It never changes
    # the settlement result supplied by the official source.
    return PostmortemOutcome(
        prediction_id=prediction_id,
        official_result=result,
        settlement_source=str(settlement_source).strip(),
        settlement_timestamp=str(settlement_timestamp).strip(),
        closing_market_probability=closing,
        observed_path=str(observed_path).strip() if observed_path else None,
        process_classification=str(process_classification).strip() if process_classification else None,
        actual_value=actual,
        signed_distance_to_threshold=distance,
        close_miss_flag=close,
        close_miss_tolerance=_number(close_miss_tolerance),
        duplicate_thesis_count=int(duplicate_thesis_count),
        cards_killed=int(cards_killed),
        critical_leg_rank=int(critical_leg_rank) if critical_leg_rank is not None else None,
        can_execute=False,
    )


__all__ = [
    "CAN_EXECUTE",
    "POSTMORTEM_HANDOFF_SCHEMA_VERSION",
    "POSTMORTEM_ROOT_CAUSE_CATEGORIES",
    "PROBABILITY_PUBLISHABLE",
    "TERMINAL_AUTHORITY",
    "PostmortemOutcome",
    "build_postmortem_outcome",
    "build_structured_learning_handoff",
    "classify_postmortem_root_cause",
    "close_miss_flag",
    "signed_distance_to_threshold",
]
