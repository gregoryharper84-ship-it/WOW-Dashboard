"""WOW-SI-20261130: map research opportunity evidence into SI-A assessment.

Additive fail-closed helper. Does not invent missing fields or publish
probability. Callers only block research when SI-shaped inputs are present
and incomplete.

can_execute=false.
"""
from __future__ import annotations

from typing import Any, Mapping

try:
    from v17.si_opportunity_contract import (
        MODEL_INPUTS_INSUFFICIENT,
        OPPORTUNITY_INPUTS_READY,
        REQUIRED_FIELDS,
        assess_opportunity_inputs,
    )
except ImportError:  # pragma: no cover
    from si_opportunity_contract import (
        MODEL_INPUTS_INSUFFICIENT,
        OPPORTUNITY_INPUTS_READY,
        REQUIRED_FIELDS,
        assess_opportunity_inputs,
    )

CAN_EXECUTE = False


def extract_si_opportunity_payload(leg: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return SI-A payload when the leg explicitly carries SI-shaped inputs.

    Accepts top-level ``si_opportunity_inputs`` or the same keys nested under
    ``opportunity_evidence``. Returns None when SI assessment is not requested,
    so incumbent opportunity blockers remain unchanged.
    """
    direct = leg.get("si_opportunity_inputs")
    if isinstance(direct, Mapping):
        return direct
    evidence = leg.get("opportunity_evidence")
    if not isinstance(evidence, Mapping):
        return None
    if any(key in evidence for key in REQUIRED_FIELDS):
        return {key: evidence.get(key) for key in REQUIRED_FIELDS if key in evidence}
    return None


def si_opportunity_research_blockers(leg: Mapping[str, Any]) -> list[str]:
    """Fail closed with MODEL_INPUTS_INSUFFICIENT when SI inputs are incomplete."""
    payload = extract_si_opportunity_payload(leg)
    if payload is None:
        return []
    assessment = assess_opportunity_inputs(payload)
    if assessment.status == OPPORTUNITY_INPUTS_READY:
        return []
    reasons = [MODEL_INPUTS_INSUFFICIENT]
    reasons.extend(f"SI_OPPORTUNITY_MISSING:{name}" for name in assessment.missing_fields)
    return reasons


__all__ = [
    "CAN_EXECUTE",
    "extract_si_opportunity_payload",
    "si_opportunity_research_blockers",
]
