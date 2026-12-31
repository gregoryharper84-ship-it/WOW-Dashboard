"""NBA POINTS opportunity-first challenger (Class C, research only, #1988).

minutes -> attempts per minute -> conversion -> simulated points. Not registered,
not wired to any route, and it cannot publish, rank or execute.
"""
from __future__ import annotations

from hashlib import sha256
import math
from typing import Any, Mapping

import numpy as np

CAN_EXECUTE = False
MODEL_FAMILY = "NBA_POINTS_OPPORTUNITY_FIRST_V1"
SEED, DRAWS = 20261231, 4000
KINDS = ("fg2", "fg3", "ft")
VALUE = {"fg2": 2, "fg3": 3, "ft": 1}
GROUPS = {
    "minutes": ("min3", "min10", "min_ewm", "min_season", "min_start", "min_sd10", "foul_rate"),
    "opportunity": ("r_fg2", "r_fg3", "r_ft", "s_fg2", "s_fg3", "s_ft"),
    "role": ("start10", "vac_min", "vac_att", "vac_pos_min", "costar_att", "missed_prev_min"),
    "conversion": ("p_fg2", "p_fg3", "p_ft"),
    "matchup": ("opp_fg2", "opp_fg3", "opp_ft", "opp_p2", "opp_p3"),
    "game_script": ("exp_margin", "abs_margin", "exp_total", "rest", "b2b", "home"),
}
FEATURES = tuple(name for names in GROUPS.values() for name in names)


class OpportunityInputError(ValueError):
    """Typed hold: a required pregame input is missing or unusable."""

    code = "MODEL_INPUTS_INSUFFICIENT"


def vector(features: Mapping[str, Any]) -> np.ndarray:
    out = []
    for name in FEATURES:
        value = features.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)) or not math.isfinite(value):
            raise OpportunityInputError(f"FEATURE_MISSING:{name}")
        out.append(float(value))
    return np.array(out)


def linear(model: Mapping[str, Any], x: np.ndarray) -> np.ndarray:
    return float(model["intercept"]) + x @ np.asarray(model["coefficients"], float)


def _rng(event_id: Any, player_id: Any) -> np.random.Generator:
    key = sha256(f"{SEED}|{event_id}|{player_id}".encode()).digest()
    return np.random.default_rng(int.from_bytes(key[:8], "big"))


def expected(artifact: Mapping[str, Any], x: np.ndarray) -> dict[str, Any]:
    """Point estimates for one row or a matrix of rows."""
    out = {"minutes": np.clip(linear(artifact["minutes"], x), 4.0, 44.0)}
    for kind in KINDS:
        out[f"rate_{kind}"] = np.clip(linear(artifact["rate"][kind], x), 0.002, 1.2)
        out[f"p_{kind}"] = np.clip(linear(artifact["conversion"][kind], x), 0.05, 0.98)
    out["mean"] = artifact["scale"] * out["minutes"] * sum(
        VALUE[k] * out[f"rate_{k}"] * out[f"p_{k}"] for k in KINDS)
    return out


def simulate(artifact: Mapping[str, Any], x: np.ndarray, *, event_id: Any, player_id: Any) -> np.ndarray:
    e, rng = expected(artifact, x), _rng(event_id, player_id)
    z = np.asarray(artifact["minutes_residuals"], float)
    spread = max(2.0, float(artifact["minutes_spread"][0]) + float(artifact["minutes_spread"][1]) * float(e["minutes"]))
    minutes = np.clip(float(e["minutes"]) + spread * z[rng.integers(0, len(z), DRAWS)], 0.0, 53.0)
    shared = float(artifact["shared_variance"])
    usage = rng.gamma(1 / shared, shared, DRAWS) if shared > 0 else np.ones(DRAWS)
    points = np.zeros(DRAWS, int)
    for kind in KINDS:
        own = float(artifact["own_variance"][kind])
        extra = rng.gamma(1 / own, own, DRAWS) if own > 0 else 1.0
        mean = artifact["scale"] * minutes * float(e[f"rate_{kind}"]) * usage * extra
        points += VALUE[kind] * rng.binomial(rng.poisson(mean), float(e[f"p_{kind}"]))
    return points


def exact_line_probability(artifact: Mapping[str, Any], *, features: Mapping[str, Any], line: float,
                           event_id: Any, player_id: Any) -> dict[str, Any]:
    if (artifact.get("model_family") != MODEL_FAMILY or artifact.get("can_execute") is not False
            or tuple(artifact.get("features", ())) != FEATURES):
        raise ValueError("NBA_OPPORTUNITY_ARTIFACT_INVALID")
    value = float(line)
    if not math.isfinite(value) or value < 0:
        raise ValueError("LINE_INVALID")
    draws = simulate(artifact, vector(features), event_id=event_id, player_id=player_id)
    more, less = int((draws > value).sum()), int((draws < value).sum())
    if not more or not less:
        raise ValueError("MODEL_OUTPUT_INVALID:DEGENERATE_PROBABILITY")
    return {"model_family": MODEL_FAMILY, "stat_type": "POINTS", "line": value, "mean": float(draws.mean()),
            "P(MORE)": more / DRAWS, "P(LESS)": less / DRAWS, "P(PUSH)": (DRAWS - more - less) / DRAWS,
            "calibrated_probability": None, "calibrated_lower_bound": None,
            "probability_publishable": False, "rank_eligible": False, "can_execute": False}
