"""WOW-SI-20261130 SI-C: exact niche settlement identity rules (research-only).

Defines period, direction, threshold, and adjacent-stat bans for niche lanes.
Does not settle outcomes, invent probabilities, or certify publication.

can_execute=false.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

try:
    from v17.si_niche_market_manifest import (
        NBA_FREE_THROW_ATTEMPTS,
        NBA_MINUTES,
        NBA_PERSONAL_FOULS,
        NBA_THREE_POINT_ATTEMPTS,
        NBA_TURNOVERS,
        NFL_Q1_COMBINED_KICKER_FGM,
        SOCCER_PASSES_ATTEMPTED,
        si_niche_market_capability,
    )
except ImportError:  # pragma: no cover
    from si_niche_market_manifest import (
        NBA_FREE_THROW_ATTEMPTS,
        NBA_MINUTES,
        NBA_PERSONAL_FOULS,
        NBA_THREE_POINT_ATTEMPTS,
        NBA_TURNOVERS,
        NFL_Q1_COMBINED_KICKER_FGM,
        SOCCER_PASSES_ATTEMPTED,
        si_niche_market_capability,
    )

CAN_EXECUTE = False
SETTLEMENT_CONTRACT_READY = "SETTLEMENT_CONTRACT_READY"
SETTLEMENT_CONTRACT_UNSUPPORTED = "SETTLEMENT_CONTRACT_UNSUPPORTED"
ADJACENT_STAT_SUBSTITUTION_FORBIDDEN = "ADJACENT_STAT_SUBSTITUTION_FORBIDDEN"

# Exact offered identity rules. Adjacent stats listed here must never substitute.
FORBIDDEN_ADJACENT_STATS: dict[tuple[str, str], frozenset[str]] = {
    ("NBA", NBA_THREE_POINT_ATTEMPTS): frozenset(
        {"THREE_POINTERS_MADE", "3PM", "THREES_MADE", "THREE_POINTERS"}
    ),
    ("NBA", NBA_TURNOVERS): frozenset({"STEALS", "POTENTIAL_ASSISTS"}),
    ("NBA", NBA_PERSONAL_FOULS): frozenset({"TECHNICAL_FOULS", "FOULS_DRAWN"}),
    ("NBA", NBA_FREE_THROW_ATTEMPTS): frozenset({"FREE_THROWS_MADE", "FTM", "POINTS"}),
    ("NBA", NBA_MINUTES): frozenset({"POINTS", "REBOUNDS", "ASSISTS", "PLAYED"}),
    ("SOCCER", SOCCER_PASSES_ATTEMPTED): frozenset(
        {"PASSES_COMPLETED", "KEY_PASSES", "TOUCHES"}
    ),
    ("NFL", NFL_Q1_COMBINED_KICKER_FGM): frozenset(
        {
            "FIELD_GOALS_MADE",
            "KICKING_POINTS",
            "EXTRA_POINTS_MADE",
            "FULL_GAME_COMBINED_KICKER_FGM",
            "SINGLE_KICKER_FGM",
        }
    ),
}


@dataclass(frozen=True)
class NicheSettlementContract:
    sport: str
    stat_type: str
    period: str
    both_sides_required: bool
    threshold_semantics: str
    push_void_required: bool
    forbidden_adjacent_stats: tuple[str, ...]
    status: str
    can_execute: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "sport": self.sport,
            "stat_type": self.stat_type,
            "period": self.period,
            "both_sides_required": self.both_sides_required,
            "threshold_semantics": self.threshold_semantics,
            "push_void_required": True,
            "forbidden_adjacent_stats": list(self.forbidden_adjacent_stats),
            "status": self.status,
            "can_execute": False,
        }


def resolve_niche_settlement_contract(sport: str, stat_type: str) -> NicheSettlementContract | None:
    lane = si_niche_market_capability(sport, stat_type)
    if lane is None:
        return None
    key = (lane.sport, lane.stat_type)
    forbidden = tuple(sorted(FORBIDDEN_ADJACENT_STATS.get(key, frozenset())))
    threshold = "STRICT_OVER_UNDER_OR_LITERAL_MILESTONE"
    if lane.stat_type == NFL_Q1_COMBINED_KICKER_FGM:
        threshold = "COMBINED_Q1_FGM_OVER_0_5"
    return NicheSettlementContract(
        sport=lane.sport,
        stat_type=lane.stat_type,
        period=lane.period,
        both_sides_required=lane.both_sides_required,
        threshold_semantics=threshold,
        push_void_required=True,
        forbidden_adjacent_stats=forbidden,
        status=SETTLEMENT_CONTRACT_READY,
    )


def reject_adjacent_stat_substitution(
    sport: str,
    requested_stat: str,
    offered_stat: str,
) -> str | None:
    """Return forbid reason when offered_stat is an illegal adjacent substitute."""
    contract = resolve_niche_settlement_contract(sport, requested_stat)
    if contract is None:
        return None
    offered = "_".join(str(offered_stat or "").strip().upper().replace("-", " ").split())
    requested = contract.stat_type
    if offered == requested:
        return None
    if offered in contract.forbidden_adjacent_stats:
        return ADJACENT_STAT_SUBSTITUTION_FORBIDDEN
    return SETTLEMENT_CONTRACT_UNSUPPORTED if offered != requested else None


__all__ = [
    "ADJACENT_STAT_SUBSTITUTION_FORBIDDEN",
    "CAN_EXECUTE",
    "FORBIDDEN_ADJACENT_STATS",
    "NicheSettlementContract",
    "SETTLEMENT_CONTRACT_READY",
    "SETTLEMENT_CONTRACT_UNSUPPORTED",
    "reject_adjacent_stat_substitution",
    "resolve_niche_settlement_contract",
]
