"""WOW V17 Candidate Intelligence 2.0 — research-only candidate analysis.

This layer describes historical distributions, opportunity stability, exact-line
sensitivity and research priority. It never predicts, calibrates, authorizes or
mutates a sporting probability. Official ranking remains governed by the
controlling fitted specialist and immutable pregame receipt.
"""
from __future__ import annotations

from math import isfinite, log, sqrt
from statistics import mean, median, pstdev
from typing import Any, Iterable, Mapping, Sequence

CAN_EXECUTE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
PROBABILITY_AUTHORITY = "GOVERNED_BACKEND_ONLY"
RESEARCH_WEIGHTS = {
    "fitted_probability": 0.25,
    "opportunity_stability": 0.20,
    "distribution_line_value": 0.20,
    "matchup": 0.15,
    "availability_personnel": 0.10,
    "historical_consistency": 0.05,
    "head_to_head": 0.05,
}
_WINDOWS = (("L5", 5), ("L10", 10), ("L15", 15))


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _wilson_interval(successes: int, trials: int, z: float = 1.959963984540054) -> tuple[float, float] | None:
    if trials <= 0 or successes < 0 or successes > trials:
        return None
    p = successes / trials
    denominator = 1.0 + z * z / trials
    center = (p + z * z / (2.0 * trials)) / denominator
    margin = z * sqrt((p * (1.0 - p) + z * z / (4.0 * trials)) / trials) / denominator
    return max(0.0, center - margin), min(1.0, center + margin)


def _eligible_history(
    rows: Iterable[Mapping[str, Any]], *, market: str, period: str
) -> list[dict[str, Any]]:
    eligible: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping) or row.get("completed") is not True or row.get("official_result_verified") is not True:
            continue
        if str(row.get("market") or "").strip().casefold() != market.strip().casefold():
            continue
        if str(row.get("period") or "").strip().casefold() != period.strip().casefold():
            continue
        game_id = str(row.get("game_id") or "").strip()
        value = _finite_number(row.get("value"))
        observed_at = str(row.get("game_started_at") or "").strip()
        if not game_id or game_id in seen or value is None or not observed_at:
            continue
        seen.add(game_id)
        eligible.append({"game_id": game_id, "value": value, "game_started_at": observed_at})
    return sorted(eligible, key=lambda row: row["game_started_at"], reverse=True)


def summarize_distribution(
    rows: Iterable[Mapping[str, Any]], *, market: str, period: str, line: Any,
    direction: str, tie_rule: str = "UNKNOWN",
) -> dict[str, Any]:
    """Summarize verified comparable games against today's exact threshold.

    Hit rates are descriptive only. Ties are excluded unless the supplied
    settlement rule explicitly defines PUSH/ WIN/ LOSS.
    """
    threshold = _finite_number(line)
    side = str(direction or "").strip().upper()
    if threshold is None or side not in {"MORE", "LESS"} or not market.strip() or not period.strip():
        return {"state": "HELD", "reason": "EXACT_MARKET_PERIOD_LINE_OR_SIDE_INVALID", "can_execute": False}
    history = _eligible_history(rows, market=market, period=period)
    if not history:
        return {"state": "HELD", "reason": "NO_VERIFIED_COMPARABLE_HISTORY", "can_execute": False}

    def summarize(sample: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        values = [float(row["value"]) for row in sample]
        wins = losses = pushes = 0
        for value in values:
            if value == threshold and tie_rule in {"PUSH", "WIN", "LOSS"}:
                if tie_rule == "PUSH":
                    pushes += 1
                elif tie_rule == "WIN":
                    wins += 1
                else:
                    losses += 1
            elif (value > threshold if side == "MORE" else value < threshold):
                wins += 1
            else:
                losses += 1
        decided = wins + losses
        interval = _wilson_interval(wins, decided)
        ordered = sorted(values)
        return {
            "games": len(values), "wins": wins, "losses": losses, "pushes": pushes,
            "decided": decided, "mean": mean(values), "median": median(values),
            "population_stddev": pstdev(values) if len(values) > 1 else 0.0,
            "minimum": min(values), "maximum": max(values),
            "p10": ordered[max(0, int((len(ordered) - 1) * 0.10))],
            "p90": ordered[min(len(ordered) - 1, int((len(ordered) - 1) * 0.90))],
            "descriptive_hit_rate": wins / decided if decided else None,
            "descriptive_hit_rate_wilson_95": list(interval) if interval else None,
            "evidence_only": True,
        }

    output = {name: summarize(history[:size]) for name, size in _WINDOWS}
    output["SEASON"] = summarize(history)
    output["state"] = "DESCRIPTIVE_RESEARCH"
    output["market"] = market
    output["period"] = period
    output["exact_line"] = threshold
    output["direction"] = side
    output["history_games"] = len(history)
    output["can_execute"] = False
    return output


def analyze_opportunity_stability(
    observations: Iterable[Mapping[str, Any]], *, workload_field: str,
    minimum_observations: int = 5,
) -> dict[str, Any]:
    """Describe workload consistency from verified pregame role observations."""
    values: list[float] = []
    role_changes = 0
    previous_role: str | None = None
    for row in observations:
        if not isinstance(row, Mapping) or row.get("source_verified") is not True or row.get("pregame_observed") is not True:
            continue
        value = _finite_number(row.get(workload_field))
        if value is None or value < 0:
            continue
        role = str(row.get("role") or "").strip()
        if previous_role is not None and role and role != previous_role:
            role_changes += 1
        if role:
            previous_role = role
        values.append(value)
    if len(values) < minimum_observations:
        return {"state": "HELD", "reason": "OPPORTUNITY_SAMPLE_INSUFFICIENT", "observations": len(values), "can_execute": False}
    avg = mean(values)
    sd = pstdev(values) if len(values) > 1 else 0.0
    return {
        "state": "DESCRIPTIVE_RESEARCH", "observations": len(values),
        "mean_workload": avg, "median_workload": median(values),
        "workload_stddev": sd, "workload_cv": sd / avg if avg > 0 else None,
        "role_changes": role_changes, "role_change_rate": role_changes / max(1, len(values) - 1),
        "evidence_only": True, "can_execute": False,
    }


def exact_line_sensitivity(
    rows: Iterable[Mapping[str, Any]], *, market: str, period: str,
    current_line: Any, direction: str, tick: Any, tie_rule: str = "UNKNOWN",
) -> dict[str, Any]:
    """Show descriptive hit-rate sensitivity at adjacent thresholds; no interpolation."""
    line, step = _finite_number(current_line), _finite_number(tick)
    side = str(direction or "").strip().upper()
    if line is None or step is None or step <= 0 or side not in {"MORE", "LESS"}:
        return {"state": "HELD", "reason": "LINE_SENSITIVITY_INPUT_INVALID", "can_execute": False}
    raw_rows = list(rows)
    levels = [line - step, line, line + step]
    levels = sorted(set(value for value in levels if value >= 0))
    return {
        "state": "DESCRIPTIVE_RESEARCH",
        "current_line": line,
        "direction": side,
        "tick": step,
        "levels": {
            str(level): summarize_distribution(raw_rows, market=market, period=period, line=level, direction=side, tie_rule=tie_rule)
            for level in levels
        },
        "not_a_probability": True,
        "can_execute": False,
    }


def compare_line_snapshots(
    snapshots: Iterable[Mapping[str, Any]], *, identity: Mapping[str, Any],
) -> dict[str, Any]:
    """Compare line history only when every snapshot matches the exact market identity."""
    required = ("provider", "event_id", "player_id", "market", "period", "settlement_rule")
    if any(not str(identity.get(key) or "").strip() for key in required):
        return {"state": "HELD", "reason": "LINE_IDENTITY_INCOMPLETE", "can_execute": False}
    matched: list[dict[str, Any]] = []
    for row in snapshots:
        if not isinstance(row, Mapping) or any(str(row.get(key) or "").strip().casefold() != str(identity[key]).strip().casefold() for key in required):
            continue
        line = _finite_number(row.get("line"))
        observed_at = str(row.get("observed_at") or "").strip()
        if line is not None and observed_at:
            matched.append({"line": line, "observed_at": observed_at})
    matched.sort(key=lambda row: row["observed_at"])
    if len(matched) < 2:
        return {"state": "HELD", "reason": "MATCHED_LINE_HISTORY_INSUFFICIENT", "matched_snapshots": len(matched), "can_execute": False}
    return {
        "state": "DESCRIPTIVE_RESEARCH", "identity": dict(identity),
        "opening_line": matched[0]["line"], "current_line": matched[-1]["line"],
        "line_change": matched[-1]["line"] - matched[0]["line"],
        "snapshots": matched, "market_evidence_only": True, "can_execute": False,
    }


def score_candidate_research_priority(
    *, calibrated_probability: Any, calibrated_lower_bound: Any,
    component_scores: Mapping[str, Any],
) -> dict[str, Any]:
    """Calculate a research-priority score, never a sporting probability."""
    probability = _finite_number(calibrated_probability)
    lower = _finite_number(calibrated_lower_bound)
    if probability is None or lower is None or not 0 <= lower <= probability <= 1:
        return {"state": "HELD", "reason": "GOVERNED_CALIBRATED_PROBABILITY_INVALID", "can_execute": False}
    required_components = [key for key in RESEARCH_WEIGHTS if key not in {"fitted_probability", "head_to_head"}]
    missing = [key for key in required_components if _finite_number(component_scores.get(key)) is None]
    invalid = [key for key in RESEARCH_WEIGHTS if key != "fitted_probability" and (
        _finite_number(component_scores.get(key)) is not None and not 0 <= float(component_scores[key]) <= 100
    )]
    if missing or invalid:
        return {"state": "HELD", "missing_components": missing, "invalid_components": invalid, "can_execute": False}
    active_weights = dict(RESEARCH_WEIGHTS)
    if _finite_number(component_scores.get("head_to_head")) is None:
        active_weights.pop("head_to_head")
        total_weight = sum(active_weights.values())
        active_weights = {key: value / total_weight for key, value in active_weights.items()}
    parts = {"fitted_probability": lower * 100.0}
    parts.update({key: float(component_scores[key]) for key in component_scores if key in active_weights and key != "fitted_probability"})
    score = sum(parts[key] * weight for key, weight in active_weights.items())
    return {
        "state": "RESEARCH_PRIORITY_ONLY", "research_priority_score": round(score, 4),
        "components": parts, "weights": active_weights,
        "head_to_head_status": "INCLUDED" if "head_to_head" in active_weights else "UNAVAILABLE_WEIGHT_RENORMALIZED",
        "calibrated_probability": probability, "calibrated_lower_bound": lower,
        "probability_uncertainty_width": probability - lower,
        "probability_authority": PROBABILITY_AUTHORITY,
        "score_is_probability": False, "may_override_governed_rank": False,
        "can_execute": False,
    }


def rank_governed_candidates(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Rank only by backend-authorized lower bound; research score is tie-break context."""
    eligible: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping) or row.get("rank_eligible") is not True or row.get("probability_publishable") is not True:
            held.append({"candidate_id": row.get("candidate_id") if isinstance(row, Mapping) else None, "reason": "GOVERNED_RANK_GATE_NOT_PASSED"})
            continue
        lower = _finite_number(row.get("calibrated_lower_bound"))
        probability = _finite_number(row.get("calibrated_probability"))
        if lower is None or probability is None or not 0 <= lower <= probability <= 1:
            held.append({"candidate_id": row.get("candidate_id"), "reason": "GOVERNED_PROBABILITY_INVALID"})
            continue
        eligible.append({**dict(row), "_rank_lower": lower, "_rank_research": _finite_number(row.get("research_priority_score")) or 0.0})
    eligible.sort(key=lambda row: (row["_rank_lower"], row["_rank_research"]), reverse=True)
    ranked = [{**row, "governed_rank": index + 1} for index, row in enumerate(eligible)]
    for row in ranked:
        row.pop("_rank_lower", None)
        row.pop("_rank_research", None)
    return {"state": "RANKED" if ranked else "HELD", "ranked": ranked, "held": held, "rank_authority": "CALIBRATED_LOWER_BOUND_FIRST", "can_execute": False}


def grade_immutable_prediction(
    *, receipt: Mapping[str, Any], settlement: Mapping[str, Any],
) -> dict[str, Any]:
    """Grade only an exact immutable pregame prediction against official final settlement."""
    required = ("prediction_id", "event_id", "player_id", "market", "period", "line", "direction", "settlement_rule")
    reasons: list[str] = []
    if receipt.get("immutable_pregame_receipt") is not True:
        reasons.append("IMMUTABLE_PREGAME_RECEIPT_UNVERIFIED")
    if receipt.get("probability_publishable") is not True or receipt.get("rank_eligible") is not True:
        reasons.append("PREGAME_PREDICTION_NOT_GOVERNED")
    for key in required:
        left, right = receipt.get(key), settlement.get(key)
        if left is None or right is None or str(left).strip().casefold() != str(right).strip().casefold():
            reasons.append(f"{key.upper()}_SETTLEMENT_MISMATCH")
    if settlement.get("official_final") is not True or not str(settlement.get("settlement_id") or "").strip() or not str(settlement.get("settlement_source") or "").strip():
        reasons.append("OFFICIAL_FINAL_SETTLEMENT_UNVERIFIED")
    outcome = str(settlement.get("outcome") or "").strip().upper()
    if outcome not in {"WIN", "LOSS", "PUSH", "VOID"}:
        reasons.append("SETTLEMENT_OUTCOME_INVALID")
    probability = _finite_number(receipt.get("calibrated_probability"))
    if probability is None or not 0 < probability < 1:
        reasons.append("PREGAME_CALIBRATED_PROBABILITY_INVALID")
    if reasons:
        return {"state": "HELD", "reasons": reasons, "can_execute": False}
    if outcome in {"PUSH", "VOID"}:
        return {
            "state": "GRADED_NON_DECISION", "outcome": outcome,
            "prediction_id": receipt["prediction_id"],
            "settlement_id": settlement["settlement_id"],
            "brier_score": None, "log_loss": None,
            "training_eligible": False, "can_execute": False,
        }
    observed = 1.0 if outcome == "WIN" else 0.0
    brier = (probability - observed) ** 2
    log_loss = -(observed * log(probability) + (1.0 - observed) * log(1.0 - probability))
    return {
        "state": "GRADED", "outcome": outcome,
        "prediction_id": receipt["prediction_id"],
        "settlement_id": settlement["settlement_id"],
        "predicted_probability": probability, "observed_outcome": observed,
        "brier_score": brier, "log_loss": log_loss,
        "training_eligible": True,
        "learning_policy": "APPEND_ONLY_REVIEW_NO_AUTOMATIC_MODEL_UPDATE_OR_PROMOTION",
        "can_execute": False,
    }
