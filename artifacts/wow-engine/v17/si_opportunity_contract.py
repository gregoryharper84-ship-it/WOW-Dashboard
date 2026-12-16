"""WOW-SI-20261130 SI-A: sport-agnostic dynamic opportunity contract.

Research/feature contract only. Does not publish probability, does not replace
any controlling specialist, and never invents missing inputs. True numeric
zero is distinct from missing/unavailable evidence.

can_execute=false. V17_TERMINAL_REDUCER remains sole terminal authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Mapping

CAN_EXECUTE = False

MODEL_INPUTS_INSUFFICIENT = "MODEL_INPUTS_INSUFFICIENT"
OPPORTUNITY_INPUTS_READY = "OPPORTUNITY_INPUTS_READY"

RequiredField = Literal[
    "role_state",
    "expected_minutes_or_workload",
    "lineup_state",
    "teammate_displacement",
]

REQUIRED_FIELDS: tuple[RequiredField, ...] = (
    "role_state",
    "expected_minutes_or_workload",
    "lineup_state",
    "teammate_displacement",
)


@dataclass(frozen=True)
class OpportunityField:
    name: RequiredField
    present: bool
    value: Any = None
    is_genuine_zero: bool = False
    source_digest: str | None = None


@dataclass(frozen=True)
class OpportunityAssessment:
    status: str
    missing_fields: tuple[str, ...]
    fields: tuple[OpportunityField, ...]
    can_execute: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "missing_fields": list(self.missing_fields),
            "fields": [
                {
                    "name": f.name,
                    "present": f.present,
                    "value": f.value,
                    "is_genuine_zero": f.is_genuine_zero,
                    "source_digest": f.source_digest,
                }
                for f in self.fields
            ],
            "can_execute": False,
        }


def _normalize_field(name: RequiredField, raw: Mapping[str, Any] | None) -> OpportunityField:
    if not isinstance(raw, Mapping):
        return OpportunityField(name=name, present=False)
    if "value" not in raw and "is_genuine_zero" not in raw:
        return OpportunityField(name=name, present=False)
    value = raw.get("value")
    is_zero = bool(raw.get("is_genuine_zero"))
    if value is None and not is_zero:
        return OpportunityField(name=name, present=False)
    digest = raw.get("source_digest")
    if digest is not None and (not isinstance(digest, str) or not digest.strip()):
        return OpportunityField(name=name, present=False)
    return OpportunityField(
        name=name,
        present=True,
        value=0 if is_zero and value is None else value,
        is_genuine_zero=is_zero or value == 0,
        source_digest=digest if isinstance(digest, str) else None,
    )


def assess_opportunity_inputs(payload: Mapping[str, Any] | None) -> OpportunityAssessment:
    """Fail closed when any required opportunity input is missing.

    A genuine zero (e.g. zero expected minutes after certified DNP evidence)
    is admissible. An omitted field or null without is_genuine_zero is not.
    """
    body = payload if isinstance(payload, Mapping) else {}
    fields = tuple(_normalize_field(name, body.get(name) if isinstance(body.get(name), Mapping) else None) for name in REQUIRED_FIELDS)
    missing = tuple(f.name for f in fields if not f.present)
    if missing:
        return OpportunityAssessment(
            status=MODEL_INPUTS_INSUFFICIENT,
            missing_fields=missing,
            fields=fields,
        )
    return OpportunityAssessment(
        status=OPPORTUNITY_INPUTS_READY,
        missing_fields=(),
        fields=fields,
    )


__all__ = [
    "CAN_EXECUTE",
    "MODEL_INPUTS_INSUFFICIENT",
    "OPPORTUNITY_INPUTS_READY",
    "REQUIRED_FIELDS",
    "OpportunityAssessment",
    "OpportunityField",
    "RequiredField",
    "assess_opportunity_inputs",
]
