"""WOW-SI-20261130 SI-C: niche market route declarations (BUILD_REQUIRED).

Declares exact challenger markets without promoting or publishing them.
Separates 3PA from 3PM, full-game from quarter, milestone >= from strict >,
and holds FTA until an earned gate. Not four bettor-specific models.

can_execute=false. publication_allowed=false for every row.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

CAN_EXECUTE = False
BUILD_REQUIRED = "BUILD_REQUIRED"
SAFE_HOLD = "SAFE_HOLD"


@dataclass(frozen=True)
class NicheMarketDeclaration:
    sport: str
    market_id: str
    stat_type: str
    period: str
    threshold_semantics: str  # STRICT_GT | AT_LEAST_GE
    lane_status: str
    publication_allowed: bool
    blocker: str
    notes: str
    can_execute: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "sport": self.sport,
            "market_id": self.market_id,
            "stat_type": self.stat_type,
            "period": self.period,
            "threshold_semantics": self.threshold_semantics,
            "lane_status": self.lane_status,
            "publication_allowed": False,
            "blocker": self.blocker,
            "notes": self.notes,
            "can_execute": False,
        }


SI_NICHE_MARKETS: dict[str, NicheMarketDeclaration] = {
    "NBA_THREE_POINT_ATTEMPTS": NicheMarketDeclaration(
        sport="NBA",
        market_id="NBA_THREE_POINT_ATTEMPTS",
        stat_type="THREE_POINT_ATTEMPTS",
        period="FULL_GAME",
        threshold_semantics="STRICT_GT",
        lane_status=BUILD_REQUIRED,
        publication_allowed=False,
        blocker="B05_SPECIALIZED_NBA_MARKET_UNBUILT",
        notes="Exact 3PA route; never substitute THREE_POINTERS_MADE (3PM).",
    ),
    "NBA_TURNOVERS": NicheMarketDeclaration(
        sport="NBA",
        market_id="NBA_TURNOVERS",
        stat_type="TURNOVERS",
        period="FULL_GAME",
        threshold_semantics="STRICT_GT",
        lane_status=BUILD_REQUIRED,
        publication_allowed=False,
        blocker="B05_SPECIALIZED_NBA_MARKET_UNBUILT",
        notes="Reuse existing turnover research candidates; both directions required.",
    ),
    "NBA_PERSONAL_FOULS": NicheMarketDeclaration(
        sport="NBA",
        market_id="NBA_PERSONAL_FOULS",
        stat_type="PERSONAL_FOULS",
        period="FULL_GAME",
        threshold_semantics="STRICT_GT",
        lane_status=BUILD_REQUIRED,
        publication_allowed=False,
        blocker="B05_SPECIALIZED_NBA_MARKET_UNBUILT",
        notes="Personal fouls exact route; both directions.",
    ),
    "NBA_FREE_THROW_ATTEMPTS": NicheMarketDeclaration(
        sport="NBA",
        market_id="NBA_FREE_THROW_ATTEMPTS",
        stat_type="FREE_THROW_ATTEMPTS",
        period="FULL_GAME",
        threshold_semantics="STRICT_GT",
        lane_status=SAFE_HOLD,
        publication_allowed=False,
        blocker="B05_FTA_HOLD_FAILED_GATE",
        notes="FTA remains held until chronological gate is earned; do not promote from pseudo-line Brier.",
    ),
    "SOCCER_PASSES_ATTEMPTED": NicheMarketDeclaration(
        sport="SOCCER",
        market_id="SOCCER_PASSES_ATTEMPTED",
        stat_type="PASSES_ATTEMPTED",
        period="FULL_GAME",
        threshold_semantics="STRICT_GT",
        lane_status=BUILD_REQUIRED,
        publication_allowed=False,
        blocker="B06_SOCCER_PASSES_RIGHTS_AND_FIT_OUTSTANDING",
        notes="Requires rights-cleared XI/minutes/possession inputs; Open Matchday not production-authorized.",
    ),
    "NFL_Q1_COMBINED_KICKER_FGM": NicheMarketDeclaration(
        sport="NFL",
        market_id="NFL_Q1_COMBINED_KICKER_FGM",
        stat_type="COMBINED_FIELD_GOALS_MADE",
        period="Q1",
        threshold_semantics="STRICT_GT",
        lane_status=BUILD_REQUIRED,
        publication_allowed=False,
        blocker="B07_NFL_Q1_COMBINED_KICKER_UNBUILT",
        notes="Exact two-kicker first-quarter FGM > 0.5; never substitute full-game or single-player model.",
    ),
    "NBA_MILESTONE_AT_LEAST": NicheMarketDeclaration(
        sport="NBA",
        market_id="NBA_MILESTONE_AT_LEAST",
        stat_type="MILESTONE_GENERIC",
        period="FULL_GAME",
        threshold_semantics="AT_LEAST_GE",
        lane_status=BUILD_REQUIRED,
        publication_allowed=False,
        blocker="B05_MILESTONE_LITERAL_GE_REQUIRED",
        notes="Literal at-least milestones (>=) are distinct from strict-over lines.",
    ),
}


def list_niche_markets(*, include_held: bool = True) -> list[dict[str, Any]]:
    rows = [m.as_dict() for m in SI_NICHE_MARKETS.values()]
    if include_held:
        return rows
    return [r for r in rows if r["lane_status"] != SAFE_HOLD]


def get_niche_market(market_id: str) -> NicheMarketDeclaration | None:
    return SI_NICHE_MARKETS.get(market_id)
