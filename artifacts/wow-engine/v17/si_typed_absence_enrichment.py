"""WOW-SI-20261130: enrich typed artifact-absence responses for SI niche lanes.

Pure helper — no FastAPI/Celery imports. Used by pick-request bridges to attach
research gate + settlement identity without inventing probability.

can_execute=false.
"""
from __future__ import annotations

from typing import Any, Mapping

try:
    from v17.si_niche_settlement_contract import resolve_niche_settlement_contract
    from v17.si_research_input_gate import NOT_SI_NICHE_LANE, assess_si_research_inputs
except ImportError:  # pragma: no cover
    from si_niche_settlement_contract import resolve_niche_settlement_contract
    from si_research_input_gate import NOT_SI_NICHE_LANE, assess_si_research_inputs

CAN_EXECUTE = False
_GATE_TERMINALS = frozenset({"SAFE_HOLD", "MODEL_ROUTE_UNSUPPORTED", "MODEL_INPUTS_INSUFFICIENT"})


def enrich_typed_absence_with_si(
    typed: Mapping[str, Any],
    *,
    sport: str,
    stat_type: str,
) -> dict[str, Any]:
    """Return a copy of typed absence with SI gate/settlement when niche applies."""
    out = dict(typed)
    gate = assess_si_research_inputs(sport, stat_type)
    if gate.status == NOT_SI_NICHE_LANE:
        return out
    out["si_research_gate"] = gate.as_dict()
    settlement = resolve_niche_settlement_contract(sport, stat_type)
    if settlement is not None:
        out["si_niche_settlement_contract"] = settlement.as_dict()
    if gate.status in _GATE_TERMINALS:
        out["si_terminal_label"] = gate.status
    out["probability_publishable"] = False
    out["can_execute"] = False
    return out


__all__ = ["CAN_EXECUTE", "enrich_typed_absence_with_si"]
