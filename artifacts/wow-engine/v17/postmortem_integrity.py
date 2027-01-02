"""Postmortem integrity helpers: exact identity, component settlement and diagnostics.

All functions are read-only evidence transforms. They do not score sporting
probabilities, alter calibration, publish picks, or enable execution.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

CAN_EXECUTE = False


def _norm(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def validate_exact_identity(
    *, prediction: Mapping[str, Any], snapshot: Mapping[str, Any]
) -> dict[str, Any]:
    """Require event, player, sport and stat identity to agree exactly."""
    role = snapshot.get("role_status") if isinstance(snapshot.get("role_status"), Mapping) else {}
    expected = {
        "event_id": _norm(prediction.get("event_id")),
        "player_id": _norm(prediction.get("player_id")),
        "sport": _norm(prediction.get("sport")),
        "stat_type": _norm(prediction.get("stat_type")),
    }
    observed = {
        "event_id": _norm(
            role.get("verified_event_id")
            or role.get("verified_canonical_event_id")
            or role.get("event_id")
        ),
        "player_id": _norm(role.get("player_id")),
        "sport": _norm(role.get("sport")),
        "stat_type": _norm(role.get("stat_type")),
    }
    blockers = [
        f"{key.upper()}_MISMATCH"
        for key in expected
        if not expected[key] or not observed[key] or expected[key] != observed[key]
    ]
    return {
        "status": "IDENTITY_MISMATCH" if blockers else "IDENTITY_VERIFIED",
        "expected_identity": expected,
        "observed_identity": observed,
        "blockers": blockers,
        "can_execute": CAN_EXECUTE,
    }


def derive_nfl_stat(
    row: Mapping[str, Any], *, stat_type: str
) -> tuple[float, dict[str, float]]:
    """Derive exact NFL component stats; never substitute adjacent totals."""
    stat = str(stat_type or "").strip().upper()
    if stat == "TACKLES_PLUS_ASSISTS":
        solo = _number(row.get("tackles_solo"))
        assisted = _number(row.get("tackles_assists"))
        if solo is None or assisted is None or solo < 0 or assisted < 0:
            raise ValueError("OFFICIAL_TACKLE_COMPONENTS_REQUIRED")
        components = {"tackles_solo": solo, "tackles_assists": assisted}
        return solo + assisted, components

    if stat == "LONGEST_RUSH":
        player_id = _norm(row.get("player_id"))
        plays = row.get("plays")
        if not player_id or not isinstance(plays, list):
            raise ValueError("OFFICIAL_RUSH_PLAY_BY_PLAY_REQUIRED")
        rushes: list[float] = []
        for play in plays:
            if not isinstance(play, Mapping):
                continue
            if _norm(play.get("rusher_player_id")) != player_id:
                continue
            play_type = _norm(play.get("play_type"))
            is_rush = play.get("rush_attempt") is True or play_type in {"run", "rush"}
            yards = _number(play.get("yards_gained"))
            if is_rush and yards is not None:
                rushes.append(yards)
        if not rushes:
            raise ValueError("OFFICIAL_PLAYER_RUSH_ATTEMPTS_REQUIRED")
        longest = max(rushes)
        return longest, {
            "rush_attempt_count": float(len(rushes)),
            "longest_rush_yards": longest,
        }

    raise ValueError("NFL_STAT_COMPONENT_ADAPTER_UNSUPPORTED")


def calculate_fantasy_score(
    components: Mapping[str, Any], scoring_profile: Mapping[str, Any] | None
) -> float:
    """Calculate fantasy points only from an explicitly identified scoring profile."""
    if not isinstance(scoring_profile, Mapping) or not _norm(scoring_profile.get("profile_id")):
        raise ValueError("SCORING_PROFILE_REQUIRED")
    weights = scoring_profile.get("components")
    if not isinstance(weights, Mapping) or not weights:
        raise ValueError("SCORING_PROFILE_COMPONENTS_REQUIRED")
    total = 0.0
    for key, raw_weight in weights.items():
        value = _number(components.get(str(key)))
        weight = _number(raw_weight)
        if value is None or weight is None:
            raise ValueError(f"FANTASY_COMPONENT_OR_WEIGHT_INVALID:{key}")
        total += value * weight
    if not math.isfinite(total):
        raise ValueError("FANTASY_SCORE_INVALID")
    return total


def opportunity_diagnostics(observed: Mapping[str, Any]) -> dict[str, Any]:
    """Summarize observed opportunity-to-production conversion without probabilities."""
    allowed = (
        "minutes", "snaps", "routes", "targets", "receptions", "carries",
        "touches", "potential_assists", "assists", "rebound_chances", "rebounds",
    )
    values: dict[str, float | None] = {}
    for key in allowed:
        if key not in observed:
            values[key] = None
            continue
        number = _number(observed.get(key))
        if number is None or number < 0:
            raise ValueError(f"OPPORTUNITY_COMPONENT_INVALID:{key}")
        values[key] = number

    def ratio(numerator: str, denominator: str) -> float | None:
        top, bottom = values[numerator], values[denominator]
        return top / bottom if top is not None and bottom is not None and bottom > 0 else None

    return {
        **values,
        "target_conversion": ratio("receptions", "targets"),
        "potential_assist_conversion": ratio("assists", "potential_assists"),
        "rebound_chance_conversion": ratio("rebounds", "rebound_chances"),
        "probability": None,
        "authority": "POSTGAME_DIAGNOSTIC_ONLY",
        "can_execute": CAN_EXECUTE,
    }


def evaluate_learning_eligibility(
    *,
    capture_timing: str,
    immutable: bool,
    identity_verified: bool,
    official_final: bool,
    settled_result: str,
    probability: Any,
) -> dict[str, Any]:
    """Fail closed: only exact, immutable pregame final binary outcomes qualify."""
    result = str(settled_result or "").strip().upper()
    p = _number(probability)
    reasons = []
    if str(capture_timing or "").strip().upper() != "PREGAME":
        reasons.append("PREGAME_RECEIPT_REQUIRED")
    if immutable is not True:
        reasons.append("IMMUTABLE_RECEIPT_REQUIRED")
    if identity_verified is not True:
        reasons.append("EXACT_IDENTITY_REQUIRED")
    if official_final is not True:
        reasons.append("OFFICIAL_FINAL_RESULT_REQUIRED")
    if result not in {"WIN", "LOSS"}:
        reasons.append("BINARY_FINAL_RESULT_REQUIRED")
    if p is None or not 0.0 <= p <= 1.0:
        reasons.append("VALID_PREGAME_PROBABILITY_REQUIRED")
    return {
        "eligible": not reasons,
        "blockers": reasons,
        "settlement_class": result if result in {"WIN", "LOSS", "PUSH", "VOID"} else "UNRESOLVED",
        "can_execute": CAN_EXECUTE,
    }


__all__ = [
    "calculate_fantasy_score",
    "derive_nfl_stat",
    "evaluate_learning_eligibility",
    "opportunity_diagnostics",
    "validate_exact_identity",
]
