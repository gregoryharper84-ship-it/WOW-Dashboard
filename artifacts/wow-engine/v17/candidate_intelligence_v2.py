"""WOW V17 Candidate Intelligence 2.0 — research-only candidate analysis.

This layer describes historical distributions, opportunity stability, exact-line
sensitivity and research priority. It never predicts, calibrates, authorizes or
mutates a sporting probability. Official ranking remains governed by the
controlling fitted specialist and immutable pregame receipt.
"""
from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite, sqrt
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
    rows: Iterable[Mapping[str, Any]], *, player_id: str, league: str, market: str, period: str
) -> list[dict[str, Any]]:
    eligible: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping) or row.get("completed") is not True or row.get("official_result_verified") is not True:
            continue
        if str(row.get("player_id") or "").strip().casefold() != player_id.strip().casefold():
            continue
        if str(row.get("league") or "").strip().casefold() != league.strip().casefold():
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
    rows: Iterable[Mapping[str, Any]], *, player_id: str, league: str, market: str, period: str, line: Any,
    direction: str, tie_rule: str = "UNKNOWN",
) -> dict[str, Any]:
    """Summarize verified comparable games against today's exact threshold.

    Hit rates are descriptive only. Ties are excluded unless the supplied
    settlement rule explicitly defines PUSH/ WIN/ LOSS.
    """
    threshold = _finite_number(line)
    side = str(direction or "").strip().upper()
    if threshold is None or side not in {"MORE", "LESS"} or not all(isinstance(value, str) and value.strip() for value in (player_id, league, market, period)):
        return {"state": "HELD", "reason": "EXACT_MARKET_PERIOD_LINE_OR_SIDE_INVALID", "can_execute": False}
    history = _eligible_history(rows, player_id=player_id, league=league, market=market, period=period)
    if not history:
        return {"state": "HELD", "reason": "NO_VERIFIED_COMPARABLE_HISTORY", "can_execute": False}

    def summarize(sample: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        values = [float(row["value"]) for row in sample]
        wins = losses = pushes = unresolved_ties = 0
        normalized_tie_rule = str(tie_rule or "UNKNOWN").strip().upper()
        for value in values:
            if value == threshold:
                if normalized_tie_rule == "PUSH":
                    pushes += 1
                elif normalized_tie_rule == "WIN":
                    wins += 1
                elif normalized_tie_rule == "LOSS":
                    losses += 1
                else:
                    unresolved_ties += 1
            elif (value > threshold if side == "MORE" else value < threshold):
                wins += 1
            else:
                losses += 1
        decided = wins + losses
        interval = _wilson_interval(wins, decided)
        ordered = sorted(values)
        return {
            "games": len(values), "wins": wins, "losses": losses, "pushes": pushes, "unresolved_ties": unresolved_ties,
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
    output["player_id"] = player_id
    output["league"] = league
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
    if minimum_observations < 1 or not str(workload_field or "").strip():
        return {"state": "HELD", "reason": "OPPORTUNITY_REQUIREMENTS_INVALID", "can_execute": False}
    eligible: list[dict[str, Any]] = []
    seen_games: set[str] = set()
    for row in observations:
        if not isinstance(row, Mapping) or row.get("source_verified") is not True or row.get("pregame_observed") is not True:
            continue
        game_id = str(row.get("game_id") or "").strip()
        observed_at = str(row.get("observed_at") or "").strip()
        value = _finite_number(row.get(workload_field))
        if not game_id or game_id in seen_games or not observed_at or value is None or value < 0:
            continue
        seen_games.add(game_id)
        eligible.append({"game_id": game_id, "observed_at": observed_at, "value": value, "role": str(row.get("role") or "").strip()})
    eligible.sort(key=lambda row: row["observed_at"])
    values = [row["value"] for row in eligible]
    role_changes = sum(
        1 for previous, current in zip(eligible, eligible[1:])
        if previous["role"] and current["role"] and previous["role"] != current["role"]
    )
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
    rows: Iterable[Mapping[str, Any]], *, player_id: str, league: str, market: str, period: str,
    current_line: Any, direction: str, tick: Any, tie_rule: str = "UNKNOWN",
) -> dict[str, Any]:
    """Show descriptive hit-rate sensitivity at adjacent thresholds; no interpolation."""
    line, step = _finite_number(current_line), _finite_number(tick)
    side = str(direction or "").strip().upper()
    if (line is None or step is None or step <= 0 or side not in {"MORE", "LESS"}
            or not all(isinstance(value, str) and value.strip() for value in (player_id, league, market, period))):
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
            str(level): summarize_distribution(raw_rows, player_id=player_id, league=league, market=market, period=period, line=level, direction=side, tie_rule=tie_rule)
            for level in levels
        },
        "not_a_probability": True,
        "can_execute": False,
    }


def summarize_empirical_pair_dependence(
    candidate_a: Mapping[str, Any], candidate_b: Mapping[str, Any],
    history_rows: Iterable[Mapping[str, Any]], *, minimum_pairs: int = 30,
) -> dict[str, Any]:
    """Describe paired same-game outcomes; never promote co-hit rate to future P(joint)."""
    identity_fields = ("candidate_id", "player_id", "league", "market", "period", "settlement_rule")
    for candidate in (candidate_a, candidate_b):
        if any(not str(candidate.get(key) or "").strip() for key in identity_fields):
            return {"state": "HELD", "reason": "PAIR_CANDIDATE_IDENTITY_INCOMPLETE", "can_execute": False}
    if candidate_a["candidate_id"] == candidate_b["candidate_id"] or not candidate_a.get("event_id") or candidate_a.get("event_id") != candidate_b.get("event_id"):
        return {"state": "HELD", "reason": "PAIR_EVENT_OR_CANDIDATE_IDENTITY_MISMATCH", "can_execute": False}
    if minimum_pairs < 2:
        return {"state": "HELD", "reason": "PAIR_MINIMUM_SAMPLE_INVALID", "can_execute": False}

    by_candidate: dict[str, dict[str, list[float]]] = {
        str(candidate_a["candidate_id"]): {}, str(candidate_b["candidate_id"]): {},
    }
    for row in history_rows:
        if not isinstance(row, Mapping) or row.get("completed") is not True or row.get("official_result_verified") is not True:
            continue
        candidate_id = str(row.get("candidate_id") or "")
        candidate = candidate_a if candidate_id == str(candidate_a["candidate_id"]) else (
            candidate_b if candidate_id == str(candidate_b["candidate_id"]) else None
        )
        if candidate is None:
            continue
        if any(str(row.get(key) or "").strip().casefold() != str(candidate[key]).strip().casefold()
               for key in ("player_id", "league", "market", "period", "settlement_rule")):
            continue
        game_id = str(row.get("game_id") or "").strip()
        value = _finite_number(row.get("value"))
        if not game_id or value is None:
            continue
        by_candidate[candidate_id].setdefault(game_id, []).append(value)

    def won(value: float, candidate: Mapping[str, Any]) -> bool | None:
        line = _finite_number(candidate.get("line"))
        direction = str(candidate.get("direction") or "").strip().upper()
        if line is None or direction not in {"MORE", "LESS"}:
            return None
        if value == line:
            tie_rule = str(candidate.get("tie_rule") or "UNKNOWN").strip().upper()
            if tie_rule == "WIN":
                return True
            if tie_rule in {"LOSS", "PUSH"}:
                return False if tie_rule == "LOSS" else None
            return None
        return value > line if direction == "MORE" else value < line

    a_id, b_id = str(candidate_a["candidate_id"]), str(candidate_b["candidate_id"])
    paired: list[tuple[bool, bool]] = []
    duplicate_game_ids = 0
    for game_id in set(by_candidate[a_id]).intersection(by_candidate[b_id]):
        a_values, b_values = by_candidate[a_id][game_id], by_candidate[b_id][game_id]
        if len(a_values) != 1 or len(b_values) != 1:
            duplicate_game_ids += 1
            continue
        a_win, b_win = won(a_values[0], candidate_a), won(b_values[0], candidate_b)
        if a_win is None or b_win is None:
            continue
        paired.append((a_win, b_win))

    n = len(paired)
    both = sum(a and b for a, b in paired)
    a_only = sum(a and not b for a, b in paired)
    b_only = sum(not a and b for a, b in paired)
    neither = sum(not a and not b for a, b in paired)
    a_rate = (both + a_only) / n if n else None
    b_rate = (both + b_only) / n if n else None
    joint_rate = both / n if n else None
    denominator = sqrt(a_rate * (1 - a_rate) * b_rate * (1 - b_rate)) if n and 0 < a_rate < 1 and 0 < b_rate < 1 else 0
    phi = ((both / n) - (a_rate * b_rate)) / denominator if denominator else None
    interval = _wilson_interval(both, n)
    return {
        "state": "DESCRIPTIVE_DEPENDENCE" if n >= minimum_pairs else "HELD",
        "reason": None if n >= minimum_pairs else "PAIRED_DEPENDENCE_SAMPLE_INSUFFICIENT",
        "candidate_ids": [a_id, b_id], "event_id": candidate_a["event_id"],
        "paired_games": n, "minimum_pairs": minimum_pairs,
        "both_win": both, "a_win_b_loss": a_only, "a_loss_b_win": b_only, "both_loss": neither,
        "a_descriptive_hit_rate": a_rate, "b_descriptive_hit_rate": b_rate,
        "descriptive_joint_hit_rate": joint_rate,
        "descriptive_joint_hit_rate_wilson_95": list(interval) if interval else None,
        "phi_correlation": phi,
        "duplicate_game_ids_excluded": duplicate_game_ids,
        "future_joint_probability": None,
        "future_joint_probability_status": "NOT_COMPUTED",
        "evidence_only": True, "can_execute": False,
    }


def validate_joint_scenario_receipt(
    *, candidate_ids: Sequence[str], receipt: Mapping[str, Any],
    event_id: str | None = None, event_ids: Sequence[str] | None = None,
    max_age_seconds: int = 120,
) -> dict[str, Any]:
    """Accept a joint probability only from a certified, exact-card specialist receipt."""
    expected_ids = sorted(str(value) for value in candidate_ids)
    expected_event_ids = sorted(set(str(value) for value in (event_ids or ([event_id] if event_id else []))))
    required = (
        "certification_id", "holdout_id", "calibration_id", "model_provider_identity",
        "model_family", "model_artifact_version", "training_code_sha",
        "feature_schema_version", "feature_transform_version", "controlling_specialist",
        "model_artifact_checksum", "training_dataset_hash", "source_snapshot_hash", "as_of_utc",
    )
    reasons: list[str] = []
    if receipt.get("joint_model_certified") is not True:
        reasons.append("JOINT_MODEL_NOT_CERTIFIED")
    if not expected_event_ids:
        reasons.append("JOINT_EVENT_IDENTITY_MISSING")
    receipt_event_ids = receipt.get("event_ids") if isinstance(receipt.get("event_ids"), (list, tuple)) else (
        [receipt.get("event_id")] if receipt.get("event_id") else []
    )
    if sorted(set(str(value) for value in receipt_event_ids)) != expected_event_ids:
        reasons.append("JOINT_EVENT_IDENTITY_MISMATCH")
    if event_id is not None and str(receipt.get("event_id") or "") != event_id:
        reasons.append("JOINT_EVENT_IDENTITY_MISMATCH")
    receipt_ids = receipt.get("candidate_ids") if isinstance(receipt.get("candidate_ids"), (list, tuple)) else []
    if sorted(str(value) for value in receipt_ids) != expected_ids or len(expected_ids) < 2 or len(set(expected_ids)) != len(expected_ids):
        reasons.append("JOINT_CANDIDATE_SET_MISMATCH")
    for key in required:
        value = str(receipt.get(key) or "").strip()
        if not value:
            reasons.append(f"JOINT_{key.upper()}_MISSING")
    for key in ("model_artifact_checksum", "training_dataset_hash", "source_snapshot_hash"):
        value = str(receipt.get(key) or "")
        if len(value) != 64 or any(char not in "0123456789abcdef" for char in value.lower()):
            reasons.append(f"JOINT_{key.upper()}_INVALID")
    training_sha = str(receipt.get("training_code_sha") or "")
    if len(training_sha) != 40 or any(char not in "0123456789abcdef" for char in training_sha.lower()):
        reasons.append("JOINT_TRAINING_CODE_SHA_INVALID")
    try:
        as_of = datetime.fromisoformat(str(receipt.get("as_of_utc") or "").replace("Z", "+00:00"))
        if as_of.tzinfo is None:
            raise ValueError("timezone required")
        age_seconds = (datetime.now(timezone.utc) - as_of.astimezone(timezone.utc)).total_seconds()
        if max_age_seconds < 1 or age_seconds < 0 or age_seconds > max_age_seconds:
            reasons.append("JOINT_RECEIPT_STALE_OR_FUTURE")
    except (TypeError, ValueError):
        reasons.append("JOINT_RECEIPT_AS_OF_INVALID")
    scenarios = receipt.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        reasons.append("JOINT_SCENARIOS_MISSING")
        scenarios = []
    normalized: list[tuple[float, float]] = []
    scenario_ids: set[str] = set()
    for scenario in scenarios:
        if not isinstance(scenario, Mapping) or scenario.get("source_verified") is not True:
            reasons.append("JOINT_SCENARIO_SOURCE_UNVERIFIED")
            continue
        scenario_candidate_ids = scenario.get("candidate_ids") if isinstance(scenario.get("candidate_ids"), (list, tuple)) else []
        scenario_id = str(scenario.get("scenario_id") or "").strip()
        scenario_event_ids = scenario.get("event_ids") if isinstance(scenario.get("event_ids"), (list, tuple)) else (
            [scenario.get("event_id")] if scenario.get("event_id") else []
        )
        if (not scenario_id or scenario_id in scenario_ids
                or sorted(set(str(value) for value in scenario_event_ids)) != expected_event_ids
                or (event_id is not None and str(scenario.get("event_id") or "") != event_id)
                or sorted(str(value) for value in scenario_candidate_ids) != expected_ids):
            reasons.append("JOINT_SCENARIO_IDENTITY_MISMATCH")
            continue
        scenario_ids.add(scenario_id)
        bound_fields = (
            "model_artifact_checksum", "training_dataset_hash", "source_snapshot_hash",
            "calibration_id", "holdout_id", "certification_id", "model_provider_identity",
            "model_family", "model_artifact_version", "training_code_sha",
            "feature_schema_version", "feature_transform_version", "controlling_specialist",
        )
        if any(str(scenario.get(key) or "") != str(receipt.get(key) or "") for key in bound_fields):
            reasons.append("JOINT_SCENARIO_ARTIFACT_MISMATCH")
            continue
        weight = _finite_number(scenario.get("weight"))
        probability = _finite_number(scenario.get("conditional_joint_probability"))
        if weight is None or weight <= 0 or probability is None or not 0 <= probability <= 1:
            reasons.append("JOINT_SCENARIO_VALUE_INVALID")
            continue
        normalized.append((weight, probability))
    total_weight = sum(weight for weight, _ in normalized)
    if len(normalized) != len(scenarios) or abs(total_weight - 1.0) > 1e-6:
        reasons.append("JOINT_SCENARIO_WEIGHTS_NOT_NORMALIZED")
    if reasons:
        return {"state": "HELD", "reasons": sorted(set(reasons)), "joint_probability": None, "can_execute": False}
    joint = sum(weight * probability for weight, probability in normalized)
    return {
        "state": "JOINT_MODEL_PASS", "event_id": event_id,
        "event_ids": expected_event_ids,
        "candidate_ids": expected_ids, "joint_probability": joint,
        "scenario_count": len(normalized), "scenario_weight_sum": total_weight,
        "certification_id": receipt["certification_id"], "holdout_id": receipt["holdout_id"],
        "calibration_id": receipt["calibration_id"],
        "model_provider_identity": receipt["model_provider_identity"],
        "model_family": receipt["model_family"],
        "model_artifact_version": receipt["model_artifact_version"],
        "training_code_sha": receipt["training_code_sha"],
        "feature_schema_version": receipt["feature_schema_version"],
        "feature_transform_version": receipt["feature_transform_version"],
        "controlling_specialist": receipt["controlling_specialist"],
        "model_artifact_checksum": receipt["model_artifact_checksum"],
        "training_dataset_hash": receipt["training_dataset_hash"],
        "source_snapshot_hash": receipt["source_snapshot_hash"],
        "as_of_utc": receipt["as_of_utc"],
        "probability_authority": "CERTIFIED_JOINT_SPECIALIST_RECEIPT",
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
    component_evidence: Mapping[str, Mapping[str, Any]],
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
    evidence_missing = [
        key for key in RESEARCH_WEIGHTS if key != "fitted_probability"
        and _finite_number(component_scores.get(key)) is not None
        and (
            not isinstance(component_evidence.get(key), Mapping)
            or component_evidence[key].get("source_verified") is not True
            or not str(component_evidence[key].get("source_ref") or "").strip()
            or not str(component_evidence[key].get("observed_at") or "").strip()
        )
    ]
    if missing or invalid or evidence_missing:
        return {"state": "HELD", "missing_components": missing, "invalid_components": invalid,
                "evidence_missing": evidence_missing, "can_execute": False}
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
        "component_evidence": {
            key: dict(component_evidence[key]) for key in active_weights
            if key != "fitted_probability" and key in component_evidence
        },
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

