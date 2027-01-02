"""NCAAB/CBB research-only PRA context facade."""
from __future__ import annotations

from typing import Any, Mapping

from v17.basketball_pra_context_research import build_ncaab_pra_sporting_intelligence_pack

CAN_EXECUTE = False


def build_sporting_intelligence_pack(bundle: Mapping[str, Any]) -> dict[str, Any]:
    return build_ncaab_pra_sporting_intelligence_pack(bundle)


__all__ = ["CAN_EXECUTE", "build_sporting_intelligence_pack"]
