"""NBA prop challenger scored from the ten stored pregame games (research only, #1988).

The served candidate uses player means frozen in its artifact and never reads the
snapshot. This challenger reads only the snapshot's own prior games. It is not
registered, not wired to any route, and cannot publish, rank or execute.
"""
from __future__ import annotations

from datetime import date
import math
from typing import Any, Mapping, Sequence

from v17.nba_scalar_fitted_candidate import COMPONENTS_BY_STAT, canonical_stat

CAN_EXECUTE = False
MODEL_FAMILY = "NBA_PLAYER_PROP_ROLLING_RIDGE_V1"
HISTORY_GAMES = 10
FEATURES = ("mean3", "mean5", "mean10", "minutes3", "minutes10", "rate10_x_minutes3", "sd10")
_KEYS = {"points": "PTS", "rebounds": "REB", "assists": "AST"}


class RollingInputError(ValueError):
    """Typed hold: the candidate-specific history is missing or unusable."""

    code = "MODEL_INPUTS_INSUFFICIENT"


def _number(value: Any) -> float:
    if value is None or isinstance(value, bool):
        raise RollingInputError("HISTORY_VALUE_INVALID")
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise RollingInputError("HISTORY_VALUE_INVALID") from None
    if not math.isfinite(out) or out < 0:
        raise RollingInputError("HISTORY_VALUE_INVALID")
    return out


def history_from_box_score_log(log: Any, stat_type: str) -> list[tuple[float, float]]:
    """Return ``(minutes, stat total)`` for the ten prior games, newest first."""
    if not isinstance(log, Sequence) or isinstance(log, (str, bytes)) or len(log) != HISTORY_GAMES:
        raise RollingInputError("TEN_PRIOR_GAMES_REQUIRED")
    keys = [_KEYS[name] for name in COMPONENTS_BY_STAT[canonical_stat(stat_type)]]
    games = []
    for row in log:
        parts = row.get("components") if isinstance(row, Mapping) else None
        if not isinstance(parts, Mapping) or any(key not in parts for key in keys):
            raise RollingInputError("STAT_COMPONENT_MISSING")
        try:
            day = date.fromisoformat(str(row.get("date") or "")[:10])
        except ValueError:
            raise RollingInputError("HISTORY_DATE_INVALID") from None
        minutes = _number(row.get("minutes"))
        if minutes <= 0:
            raise RollingInputError("HISTORY_VALUE_INVALID")
        games.append((day, str(row.get("game_id") or ""), minutes, sum(_number(parts[key]) for key in keys)))
    ids = [game[1] for game in games]
    if "" in ids or len(set(ids)) != len(ids):
        raise RollingInputError("HISTORY_GAME_NOT_UNIQUE")
    games.sort(key=lambda game: game[0], reverse=True)
    return [(minutes, total) for _day, _id, minutes, total in games]


def features(history: Sequence[tuple[float, float]]) -> list[float]:
    if len(history) != HISTORY_GAMES:
        raise RollingInputError("TEN_PRIOR_GAMES_REQUIRED")
    minutes, totals = [g[0] for g in history], [g[1] for g in history]
    mean10 = sum(totals) / 10
    minutes3 = sum(minutes[:3]) / 3
    return [sum(totals[:3]) / 3, sum(totals[:5]) / 5, mean10, minutes3, sum(minutes) / 10,
            sum(totals) / sum(minutes) * minutes3,
            math.sqrt(sum((x - mean10) ** 2 for x in totals) / 10)]


def center_and_spread(model: Mapping[str, Any], x: Sequence[float]) -> tuple[float, float]:
    mu = float(model["intercept"]) + sum(float(c) * v for c, v in zip(model["coefficients"], x, strict=True))
    mu = max(0.0, mu)
    return mu, max(float(model["spread_floor"]), float(model["spread_intercept"]) + float(model["spread_slope"]) * mu)


def exact_line_probability(artifact: Mapping[str, Any], *, box_score_log: Any, stat_type: str,
                           line: float) -> dict[str, Any]:
    """Score one line from the stored history. Unknown players hold; there is no league fallback."""
    if artifact.get("model_family") != MODEL_FAMILY or artifact.get("can_execute") is not False:
        raise ValueError("NBA_ROLLING_ARTIFACT_INVALID")
    stat, value = canonical_stat(stat_type), float(line)
    if not math.isfinite(value) or value < 0:
        raise ValueError("LINE_INVALID")
    model = artifact["models"][stat]
    mu, spread = center_and_spread(model, features(history_from_box_score_log(box_score_log, stat)))
    library = model["standardized_residuals"]
    draws = [max(0, math.floor(mu + spread * float(z) + 0.5)) for z in library]
    more, less = sum(d > value for d in draws), sum(d < value for d in draws)
    if not more or not less:
        raise ValueError("MODEL_OUTPUT_INVALID:DEGENERATE_PROBABILITY")
    n = len(draws)
    return {"model_family": MODEL_FAMILY, "stat_type": stat, "line": value, "mean": mu, "spread": spread,
            "P(MORE)": more / n, "P(LESS)": less / n, "P(PUSH)": (n - more - less) / n,
            "calibrated_probability": None, "calibrated_lower_bound": None,
            "probability_publishable": False, "rank_eligible": False, "can_execute": False}


__all__ = ["CAN_EXECUTE", "FEATURES", "HISTORY_GAMES", "MODEL_FAMILY", "RollingInputError",
           "center_and_spread", "exact_line_probability", "features", "history_from_box_score_log"]
