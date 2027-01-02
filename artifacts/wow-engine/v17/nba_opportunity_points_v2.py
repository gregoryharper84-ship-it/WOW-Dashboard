"""NBA POINTS opportunity-first challenger, version 2 (Class C, research only, #1988).

Version 1's model with one change fitted on 2025-26 data only: the odds of reaching each
whole point total are tempered by one factor, because version 1 was overconfident. Over,
under and push all come from that one adjusted count distribution. Not registered, not wired
to any route, and it cannot publish, rank or execute.
"""
from __future__ import annotations

import math
from typing import Any, Mapping

import numpy as np

from v17 import nba_opportunity_points_challenger as v1

CAN_EXECUTE = False
MODEL_FAMILY = "NBA_POINTS_OPPORTUNITY_FIRST_V2"
FEATURES = v1.FEATURES
OpportunityInputError = v1.OpportunityInputError


def confirmed_five(ids: Any, statuses: Any) -> tuple[str, ...]:
    """Exactly five distinct starters, each with the literal status ``confirmed``; else a typed hold."""
    ids, statuses = list(ids or ()), list(statuses or ())
    if len(ids) != 5 or len(statuses) != 5:
        raise OpportunityInputError("LINEUP_NOT_FIVE")
    if any(status != "confirmed" for status in statuses):
        raise OpportunityInputError("LINEUP_NOT_CONFIRMED")
    names = tuple(str(i).strip() if i is not None and not isinstance(i, bool) else "" for i in ids)
    if "" in names or len(set(names)) != 5:
        raise OpportunityInputError("LINEUP_IDENTITY_INVALID")
    return names


def temper(p: Any, factor: float) -> Any:
    """Pull a probability toward one half on the log-odds scale; certain events stay certain."""
    p = np.asarray(p, float)
    with np.errstate(divide="ignore"):
        return 1 / (1 + np.exp(-factor * (np.log(p) - np.log(1 - p))))


def count_survival(draws: Any, factor: float) -> np.ndarray:
    """Tempered P(points >= k) for k = 0, 1, ... up to one past the largest draw.

    Tempering is increasing, so the result never rises with k and is a valid distribution.
    """
    counts = np.bincount(np.asarray(draws, int))
    at_least = np.append(counts[::-1].cumsum()[::-1], 0) / counts.sum()
    return temper(at_least, factor)


def exact_line_probability(artifact: Mapping[str, Any], *, features: Mapping[str, Any], line: float,
                           event_id: Any, player_id: Any) -> dict[str, Any]:
    if (artifact.get("model_family") != MODEL_FAMILY or artifact.get("can_execute") is not False
            or tuple(artifact.get("features", ())) != FEATURES or not 0 < float(artifact.get("temper", 0)) <= 1):
        raise ValueError("NBA_OPPORTUNITY_ARTIFACT_INVALID")
    value = float(line)
    if not math.isfinite(value) or value < 0:
        raise ValueError("LINE_INVALID")
    draws = v1.simulate(artifact, v1.vector(features), event_id=event_id, player_id=player_id)
    survival = count_survival(draws, float(artifact["temper"]))
    top = len(survival) - 1
    over = float(survival[min(math.floor(value) + 1, top)])
    under = 1 - float(survival[min(math.ceil(value), top)])
    if over <= 0 or under <= 0:
        raise ValueError("MODEL_OUTPUT_INVALID:DEGENERATE_PROBABILITY")
    return {"model_family": MODEL_FAMILY, "stat_type": "POINTS", "line": value, "mean": float(survival[1:].sum()),
            "P(MORE)": over, "P(LESS)": under, "P(PUSH)": max(0.0, 1 - over - under),
            "calibrated_probability": None, "calibrated_lower_bound": None,
            "probability_publishable": False, "rank_eligible": False, "can_execute": False}
