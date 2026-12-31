"""Shared player-history bootstrap for the NFL prop calibration adapters.

MORE and LESS of one prop resample the same ten games with the same indices, so
the fitted artifact's PMF is evaluated once per resample and both sides are read
from it. Results are pure functions of the arguments. can_execute=false
"""
from __future__ import annotations

import json
import math
from functools import lru_cache
from typing import Any, Mapping, Sequence

import numpy as np

from nfl_prop_model_adapter import _vector_from_pairs, distribution_for_vector


@lru_cache(maxsize=8)
def _side_probabilities(
    payload_json: str, pairs: tuple[tuple[float, float], ...], line: float, index_bytes: bytes, width: int
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    payload = json.loads(payload_json)
    indices = np.frombuffer(index_bytes, dtype=np.int64).reshape(-1, width)
    more: list[float] = []
    less: list[float] = []
    for row in indices:
        try:
            support, _ = distribution_for_vector(payload, _vector_from_pairs([pairs[int(j)] for j in row]))
            above = float(sum(p for k, p in support.items() if float(k) > line))
            below = float(sum(p for k, p in support.items() if float(k) < line))
        except Exception:  # noqa: BLE001 - the caller counts NaN as a failed realization
            above = below = math.nan
        more.append(above)
        less.append(below)
    return tuple(more), tuple(less)


def side_probabilities(
    payload: Mapping[str, Any], pairs: Sequence[tuple[float, float]], line: float, indices: np.ndarray
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Raw (P(MORE), P(LESS)) for each row of history indices; NaN where the model failed."""
    indices = np.ascontiguousarray(indices, dtype=np.int64)
    return _side_probabilities(
        json.dumps(payload, sort_keys=True), tuple((float(v), float(o)) for v, o in pairs), float(line),
        indices.tobytes(), int(indices.shape[1]),
    )


__all__ = ["side_probabilities"]
