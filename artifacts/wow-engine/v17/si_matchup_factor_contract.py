"""WOW-SI-20261130 SI-B: tactical matchup factor consumption contract.

Specialists declare which season and L3/L5/L10 offense/defense factors they
require. Missing required factors fail closed as MODEL_INPUTS_INSUFFICIENT.
No narrative probability is produced here.

can_execute=false.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

CAN_EXECUTE = False
MODEL_INPUTS_INSUFFICIENT = "MODEL_INPUTS_INSUFFICIENT"
MATCHUP_FACTORS_READY = "MATCHUP_FACTORS_READY"

ALLOWED_WINDOWS = frozenset({"SEASON", "L3", "L5", "L10"})
ALLOWED_SIDES = frozenset({"OFFENSE", "DEFENSE", "NET"})


@dataclass(frozen=True)
class MatchupFactorRequirement:
    factor_id: str
    window: str
    side: str
    required: bool = True


@dataclass(frozen=True)
class MatchupFactorAssessment:
    status: str
    missing_required: tuple[str, ...]
    present: tuple[str, ...]
    can_execute: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "missing_required": list(self.missing_required),
            "present": list(self.present),
            "can_execute": False,
        }


def validate_requirement(req: MatchupFactorRequirement) -> None:
    if req.window not in ALLOWED_WINDOWS:
        raise ValueError(f"unsupported matchup window: {req.window}")
    if req.side not in ALLOWED_SIDES:
        raise ValueError(f"unsupported matchup side: {req.side}")
    if not req.factor_id or not str(req.factor_id).strip():
        raise ValueError("factor_id required")


def assess_matchup_factors(
    requirements: Iterable[MatchupFactorRequirement],
    available: Mapping[str, Any] | None,
) -> MatchupFactorAssessment:
    """Return READY only when every required factor is present and non-null.

    Only the exact qualified key ``factor_id:window:side`` is accepted. An
    unqualified ``factor_id`` must not satisfy SEASON/L3/L5/L10 or side
    dimensions — that would bypass the missing-input gate.
    """
    body = available if isinstance(available, Mapping) else {}
    missing: list[str] = []
    present: list[str] = []
    for req in requirements:
        validate_requirement(req)
        key = f"{req.factor_id}:{req.window}:{req.side}"
        value = body.get(key)
        if value is None:
            if req.required:
                missing.append(key)
            continue
        present.append(key)
    if missing:
        return MatchupFactorAssessment(
            status=MODEL_INPUTS_INSUFFICIENT,
            missing_required=tuple(missing),
            present=tuple(present),
        )
    return MatchupFactorAssessment(
        status=MATCHUP_FACTORS_READY,
        missing_required=(),
        present=tuple(present),
    )


__all__ = [
    "ALLOWED_SIDES",
    "ALLOWED_WINDOWS",
    "CAN_EXECUTE",
    "MATCHUP_FACTORS_READY",
    "MODEL_INPUTS_INSUFFICIENT",
    "MatchupFactorAssessment",
    "MatchupFactorRequirement",
    "assess_matchup_factors",
    "validate_requirement",
]
