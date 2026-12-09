"""WOW-SI-20261130 SI-F: research-only postmortem learning levels L0–L4.

Classifies learning actions without overwriting published probabilities.
Repeated archive copies count as one observation.

can_execute=false.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

CAN_EXECUTE = False

LearningLevel = Literal["L0", "L1", "L2", "L3", "L4"]

LEVEL_MEANINGS: dict[LearningLevel, str] = {
    "L0": "PRESERVE_SUCCESS",
    "L1": "LOG_ONLY",
    "L2": "WATCHLIST",
    "L3": "REPEATED_OR_HARD_ERROR_PATCH_HYPOTHESIS",
    "L4": "VALIDATION_ELIGIBLE_CHALLENGER",
}


@dataclass(frozen=True)
class LearningClassification:
    level: LearningLevel
    meaning: str
    observation_key: str
    duplicate_of: str | None
    probability_overwrite_forbidden: bool = True
    can_execute: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "meaning": self.meaning,
            "observation_key": self.observation_key,
            "duplicate_of": self.duplicate_of,
            "probability_overwrite_forbidden": True,
            "can_execute": False,
        }


def classify_learning(
    *,
    level: LearningLevel,
    observation_key: str,
    seen_observation_keys: set[str] | frozenset[str] | None = None,
) -> LearningClassification:
    if level not in LEVEL_MEANINGS:
        raise ValueError(f"unsupported learning level: {level}")
    if not observation_key or not str(observation_key).strip():
        raise ValueError("observation_key required")
    seen = seen_observation_keys or set()
    duplicate_of = observation_key if observation_key in seen else None
    return LearningClassification(
        level=level,
        meaning=LEVEL_MEANINGS[level],
        observation_key=observation_key,
        duplicate_of=duplicate_of,
    )
