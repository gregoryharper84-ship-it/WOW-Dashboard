"""WOW-SI-20261130 SI-F: research-only postmortem learning levels L0–L4.

Observability vocabulary for preserve → log → watch → patch-hypothesis →
validation-eligible escalation. Never rewrites sporting probability, never
authorizes execution, and never promotes a challenger by itself.

Absent from postmortem_engine; kept as a small standalone module.
can_execute=false.
"""
from __future__ import annotations

from enum import Enum
from typing import Any


CAN_EXECUTE = False
OBJECTIVE = "WOW-SI-20261130"


class ResearchLearningLevel(str, Enum):
    """Ordered research learning escalation; L4 is eligibility only, not promotion."""

    L0 = "L0_PRESERVE"
    L1 = "L1_LOG"
    L2 = "L2_WATCH"
    L3 = "L3_PATCH_HYPOTHESIS"
    L4 = "L4_VALIDATION_ELIGIBLE"


LEVEL_ORDER: tuple[ResearchLearningLevel, ...] = (
    ResearchLearningLevel.L0,
    ResearchLearningLevel.L1,
    ResearchLearningLevel.L2,
    ResearchLearningLevel.L3,
    ResearchLearningLevel.L4,
)

LEVEL_DESCRIPTIONS: dict[ResearchLearningLevel, str] = {
    ResearchLearningLevel.L0: "Preserve successes and exact forecast/outcome join; no mutation.",
    ResearchLearningLevel.L1: "Log immutable retrospective evidence without altering probability.",
    ResearchLearningLevel.L2: "Watch repeated patterns; still research-only.",
    ResearchLearningLevel.L3: "Repeated or hard-error patch hypothesis; requires counterexamples and rollback plan.",
    ResearchLearningLevel.L4: "Validation-eligible for independent holdout/replay; not production promotion.",
}


def parse_research_learning_level(value: Any) -> ResearchLearningLevel | None:
    raw = str(value or "").strip().upper().replace("-", "_").replace(" ", "_")
    if not raw:
        return None
    aliases = {
        "L0": ResearchLearningLevel.L0,
        "L0_PRESERVE": ResearchLearningLevel.L0,
        "PRESERVE": ResearchLearningLevel.L0,
        "L1": ResearchLearningLevel.L1,
        "L1_LOG": ResearchLearningLevel.L1,
        "LOG": ResearchLearningLevel.L1,
        "L2": ResearchLearningLevel.L2,
        "L2_WATCH": ResearchLearningLevel.L2,
        "WATCH": ResearchLearningLevel.L2,
        "L3": ResearchLearningLevel.L3,
        "L3_PATCH_HYPOTHESIS": ResearchLearningLevel.L3,
        "PATCH_HYPOTHESIS": ResearchLearningLevel.L3,
        "L4": ResearchLearningLevel.L4,
        "L4_VALIDATION_ELIGIBLE": ResearchLearningLevel.L4,
        "VALIDATION_ELIGIBLE": ResearchLearningLevel.L4,
    }
    return aliases.get(raw)


def learning_level_rank(level: ResearchLearningLevel) -> int:
    return LEVEL_ORDER.index(level)


def learning_level_allows_production_mutation(level: ResearchLearningLevel | str | None) -> bool:
    """All SI-F levels remain non-authoritative for production probability mutation."""
    _ = parse_research_learning_level(level) if not isinstance(level, ResearchLearningLevel) else level
    return False


def research_learning_level_manifest() -> dict[str, Any]:
    return {
        "objective": OBJECTIVE,
        "levels": [
            {
                "level": level.value,
                "rank": learning_level_rank(level),
                "description": LEVEL_DESCRIPTIONS[level],
                "production_mutation_allowed": False,
            }
            for level in LEVEL_ORDER
        ],
        "retrospective_probability_overwrite_prohibited": True,
        "can_execute": False,
    }


__all__ = [
    "CAN_EXECUTE",
    "LEVEL_DESCRIPTIONS",
    "LEVEL_ORDER",
    "OBJECTIVE",
    "ResearchLearningLevel",
    "learning_level_allows_production_mutation",
    "learning_level_rank",
    "parse_research_learning_level",
    "research_learning_level_manifest",
]
