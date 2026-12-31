"""NBA POINTS opportunity-first challenger, version 2 (Class C, research only, #1988).

Version 1's model with one change fitted on 2025-26 data only: the two-way odds are
tempered by one factor, because version 1 was overconfident. Not registered, not wired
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
    """Pull a two-way probability toward one half on the log-odds scale."""
    p = np.asarray(p, float)
    return 1 / (1 + np.exp(-factor * np.log(p / (1 - p))))


def exact_line_probability(artifact: Mapping[str, Any], *, features: Mapping[str, Any], line: float,
                           event_id: Any, player_id: Any) -> dict[str, Any]:
    if (artifact.get("model_family") != MODEL_FAMILY or artifact.get("can_execute") is not False
            or tuple(artifact.get("features", ())) != FEATURES or not 0 < float(artifact.get("temper", 0)) <= 1):
        raise ValueError("NBA_OPPORTUNITY_ARTIFACT_INVALID")
    value = float(line)
    if not math.isfinite(value) or value < 0:
        raise ValueError("LINE_INVALID")
    draws = v1.simulate(artifact, v1.vector(features), event_id=event_id, player_id=player_id)
    more, less = int((draws > value).sum()), int((draws < value).sum())
    if not more or not less:
        raise ValueError("MODEL_OUTPUT_INVALID:DEGENERATE_PROBABILITY")
    push = 1 - (more + less) / v1.DRAWS
    two_way = float(temper(more / (more + less), float(artifact["temper"])))
    return {"model_family": MODEL_FAMILY, "stat_type": "POINTS", "line": value, "mean": float(draws.mean()),
            "P(MORE)": two_way * (1 - push), "P(LESS)": (1 - two_way) * (1 - push), "P(PUSH)": push,
            "calibrated_probability": None, "calibrated_lower_bound": None,
            "probability_publishable": False, "rank_eligible": False, "can_execute": False}
