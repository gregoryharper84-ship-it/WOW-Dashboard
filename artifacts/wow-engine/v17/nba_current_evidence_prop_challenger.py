"""Current-evidence NBA prop challenger. Research only, not wired to any route.

The held production candidate scores from player means frozen in its artifact.
This challenger scores from the snapshot's own ten prior games after official
identity resolution. It cannot publish, rank, certify, or execute.
"""
from __future__ import annotations

from datetime import date
import math
from typing import Any, Mapping, Sequence

from v17.nba_discrete_prop_distribution import (
    probabilities_from_outcomes,
    require_conserved,
    require_integer_half_identity,
)
from v17.nba_player_identity_research import NBAPlayerIdentityError, resolve_player_identity
from v17.nba_scalar_fitted_candidate import COMPONENTS_BY_STAT, canonical_stat

CAN_EXECUTE = False
MODEL_FAMILY = "NBA_CURRENT_EVIDENCE_MINUTES_RATE_V1"
HISTORY_GAMES = 10
RECENT_MINUTES_GAMES = 3
_KEYS = {"points": "PTS", "rebounds": "REB", "assists": "AST"}


class CurrentEvidenceHold(ValueError):
    """Typed research hold. The message is the blocker code."""

    def __init__(self, code: str, failure_class: str):
        super().__init__(code)
        self.code = code
        self.failure_class = failure_class


def _number(value: Any, *, code: str) -> float:
    if value is None or isinstance(value, bool):
        raise CurrentEvidenceHold(code, "MODEL_INPUTS_INSUFFICIENT")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise CurrentEvidenceHold(code, "MODEL_INPUTS_INSUFFICIENT") from None
    if not math.isfinite(number) or number < 0:
        raise CurrentEvidenceHold(code, "MODEL_INPUTS_INSUFFICIENT")
    return number


def _event_day(value: Any) -> date:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        raise CurrentEvidenceHold("EVENT_DATE_INVALID", "MODEL_INPUTS_INSUFFICIENT") from None


def history_from_box_score_log(log: Any, stat_type: str, *, event_date: Any) -> list[dict[str, float]]:
    """Return ten strictly prior games, newest first."""
    if not isinstance(log, Sequence) or isinstance(log, (str, bytes)) or len(log) != HISTORY_GAMES:
        raise CurrentEvidenceHold("TEN_PRIOR_GAMES_REQUIRED", "MODEL_INPUTS_INSUFFICIENT")
    cutoff = _event_day(event_date)
    keys = [_KEYS[name] for name in COMPONENTS_BY_STAT[canonical_stat(stat_type)]]
    games = []
    for row in log:
        if not isinstance(row, Mapping):
            raise CurrentEvidenceHold("HISTORY_ROW_INVALID", "MODEL_INPUTS_INSUFFICIENT")
        parts = row.get("components")
        if not isinstance(parts, Mapping) or any(key not in parts for key in keys):
            raise CurrentEvidenceHold("STAT_COMPONENT_MISSING", "MODEL_INPUTS_INSUFFICIENT")
        try:
            day = date.fromisoformat(str(row.get("date") or "")[:10])
        except ValueError:
            raise CurrentEvidenceHold("HISTORY_DATE_INVALID", "MODEL_INPUTS_INSUFFICIENT") from None
        if day >= cutoff:
            raise CurrentEvidenceHold("HISTORY_NOT_STRICTLY_PRIOR", "MODEL_INPUTS_INSUFFICIENT")
        minutes = _number(row.get("minutes"), code="HISTORY_VALUE_INVALID")
        if minutes <= 0:
            raise CurrentEvidenceHold("HISTORY_VALUE_INVALID", "MODEL_INPUTS_INSUFFICIENT")
        total = sum(_number(parts[key], code="HISTORY_VALUE_INVALID") for key in keys)
        games.append((day, str(row.get("game_id") or ""), minutes, total))
    ids = [game[1] for game in games]
    if "" in ids or len(set(ids)) != len(ids):
        raise CurrentEvidenceHold("HISTORY_GAME_NOT_UNIQUE", "MODEL_INPUTS_INSUFFICIENT")
    games.sort(key=lambda game: game[0], reverse=True)
    return [{"minutes": minutes, "total": total} for _day, _gid, minutes, total in games]


def project_mean(history: Sequence[Mapping[str, float]]) -> dict[str, float]:
    minutes = [float(row["minutes"]) for row in history]
    totals = [float(row["total"]) for row in history]
    minute_sum = sum(minutes)
    if minute_sum <= 0:
        raise CurrentEvidenceHold("HISTORY_VALUE_INVALID", "MODEL_INPUTS_INSUFFICIENT")
    rate = sum(totals) / minute_sum
    projected_minutes = sum(minutes[:RECENT_MINUTES_GAMES]) / RECENT_MINUTES_GAMES
    historical_mean = sum(totals) / len(totals)
    return {
        "rate_per_minute": rate,
        "projected_minutes": projected_minutes,
        "historical_mean": historical_mean,
        "predictive_mean": rate * projected_minutes,
    }


def discrete_outcomes(history: Sequence[Mapping[str, float]], predictive_mean: float) -> list[int]:
    historical_mean = sum(float(row["total"]) for row in history) / len(history)
    outcomes = []
    for row in history:
        shifted = predictive_mean + (float(row["total"]) - historical_mean)
        outcomes.append(max(0, int(math.floor(shifted + 0.5))))
    return outcomes


def score_current_evidence_prop(
    *,
    player_name: Any,
    player_id: Any,
    stat_type: str,
    line: Any,
    side: str,
    event_date: Any,
    box_score_log: Any,
    registry: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Score one research row from current evidence. Never publishes."""
    try:
        identity = resolve_player_identity(player_name=player_name, player_id=player_id, registry=registry)
    except NBAPlayerIdentityError as exc:
        raise CurrentEvidenceHold(exc.code, "MODEL_INPUTS_INSUFFICIENT") from None
    side_n = str(side or "").strip().upper()
    if side_n not in {"MORE", "LESS"}:
        raise CurrentEvidenceHold("SIDE_INVALID", "MODEL_INPUTS_INSUFFICIENT")
    try:
        stat = canonical_stat(stat_type)
    except ValueError:
        raise CurrentEvidenceHold("STAT_UNSUPPORTED", "MODEL_INPUTS_INSUFFICIENT") from None
    history = history_from_box_score_log(box_score_log, stat, event_date=event_date)
    projection = project_mean(history)
    outcomes = discrete_outcomes(history, projection["predictive_mean"])
    try:
        probabilities = probabilities_from_outcomes(outcomes, line)
        require_conserved(probabilities)
        if float(line) == math.floor(float(line)):
            require_integer_half_identity(outcomes, int(float(line)))
    except Exception as exc:
        code = getattr(exc, "args", ["MODEL_OUTPUT_INVALID"])[0]
        raise CurrentEvidenceHold(str(code), "MODEL_OUTPUT_INVALID") from None
    requested = probabilities["P(MORE)"] if side_n == "MORE" else probabilities["P(LESS)"]
    if not 0.0 < requested < 1.0:
        raise CurrentEvidenceHold("DEGENERATE_PROBABILITY", "MODEL_OUTPUT_INVALID")
    return {
        "model_family": MODEL_FAMILY,
        "nba_person_id": identity["nba_person_id"],
        "official_name": identity["official_name"],
        "stat_type": stat,
        "line": float(line),
        "side": side_n,
        "outcomes": outcomes,
        "predictive_mean": projection["predictive_mean"],
        "projected_minutes": projection["projected_minutes"],
        "rate_per_minute": projection["rate_per_minute"],
        "P(MORE)": probabilities["P(MORE)"],
        "P(LESS)": probabilities["P(LESS)"],
        "P(PUSH)": probabilities["P(PUSH)"],
        "raw_research_probability": requested,
        "calibrated_probability": None,
        "calibrated_lower_bound": None,
        "probability_publishable": False,
        "rank_eligible": False,
        "certification_status": "RESEARCH_ONLY",
        "can_execute": False,
        "cohort_fallback_used": False,
    }
