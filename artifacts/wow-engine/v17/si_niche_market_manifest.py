"""WOW-SI-20261130 SI-C: research-lane niche market declarations.

Declaration is not capability. These lanes are BUILD_REQUIRED or explicitly
held research targets. They are never publication-allowed from this module.
Reuse incumbent specialists when one already exists; do not invent four
competing bettor models or fabricate probability.

can_execute=false.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

try:
    from v17.prop_capability_manifest import BUILD_REQUIRED, SUPPORTED_HOLD_ONLY
except ImportError:  # pragma: no cover - direct v17 path insertion in tests
    from prop_capability_manifest import BUILD_REQUIRED, SUPPORTED_HOLD_ONLY

CAN_EXECUTE = False
MANIFEST_ID = "WOW-SI-20261130-NICHE-MARKET-MANIFEST"
MANIFEST_VERSION = "WOW_V17_SI_NICHE_MARKET_MANIFEST_V1"

NBA_THREE_POINT_ATTEMPTS = "THREE_POINT_ATTEMPTS"
NBA_TURNOVERS = "TURNOVERS"
NBA_PERSONAL_FOULS = "PERSONAL_FOULS"
NBA_FREE_THROW_ATTEMPTS = "FREE_THROW_ATTEMPTS"
NBA_MINUTES = "MINUTES"
SOCCER_PASSES_ATTEMPTED = "PASSES_ATTEMPTED"
NFL_Q1_COMBINED_KICKER_FGM = "Q1_COMBINED_KICKER_FGM"


@dataclass(frozen=True)
class SiNicheMarketLane:
    sport: str
    stat_type: str
    lane_status: str
    publication_allowed: bool
    both_sides_required: bool
    period: str
    blocker: str
    notes: str
    adjacent_stat_substitution_permitted: bool = False
    can_execute: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "sport": self.sport,
            "stat_type": self.stat_type,
            "lane_status": self.lane_status,
            "publication_allowed": False,
            "both_sides_required": self.both_sides_required,
            "period": self.period,
            "blocker": self.blocker,
            "notes": self.notes,
            "adjacent_stat_substitution_permitted": False,
            "can_execute": False,
        }


def _build_required(sport: str, stat_type: str, *, period: str, blocker: str, notes: str) -> SiNicheMarketLane:
    return SiNicheMarketLane(
        sport=sport,
        stat_type=stat_type,
        lane_status=BUILD_REQUIRED,
        publication_allowed=False,
        both_sides_required=True,
        period=period,
        blocker=blocker,
        notes=notes,
    )


# Blocker IDs are shared with prop_capability_manifest niche rows (single identity).
DECLARED_SI_NICHE_LANES: dict[tuple[str, str], SiNicheMarketLane] = {
    ("NBA", NBA_THREE_POINT_ATTEMPTS): _build_required(
        "NBA",
        NBA_THREE_POINT_ATTEMPTS,
        period="FULL_GAME",
        blocker="B05_SPECIALIZED_NBA_MARKET_UNBUILT",
        notes=(
            "Exact 3PA distribution research lane. Distinct from THREE_POINTERS_MADE / 3PM. "
            "Not publishable until fitted specialist, actual-offer cohort, and certification exist."
        ),
    ),
    ("NBA", NBA_TURNOVERS): _build_required(
        "NBA",
        NBA_TURNOVERS,
        period="FULL_GAME",
        blocker="B05_SPECIALIZED_NBA_MARKET_UNBUILT",
        notes=(
            "Reuse incumbent turnover research candidate where present; this declaration does not "
            "promote or publish. Exact TO route remains non-publishable pending certification."
        ),
    ),
    ("NBA", NBA_PERSONAL_FOULS): _build_required(
        "NBA",
        NBA_PERSONAL_FOULS,
        period="FULL_GAME",
        blocker="B05_SPECIALIZED_NBA_MARKET_UNBUILT",
        notes="Exact personal-fouls research lane; not interchangeable with other counting stats.",
    ),
    ("NBA", NBA_FREE_THROW_ATTEMPTS): SiNicheMarketLane(
        sport="NBA",
        stat_type=NBA_FREE_THROW_ATTEMPTS,
        lane_status=SUPPORTED_HOLD_ONLY,
        publication_allowed=False,
        both_sides_required=True,
        period="FULL_GAME",
        blocker="B05_FTA_HOLD_FAILED_GATE",
        notes=(
            "FTA remains held after offline candidate HOLD_FAILED_GATE. Preserve hold until earned "
            "actual-line certification; do not promote from pseudo-line diagnostics."
        ),
    ),
    ("NBA", NBA_MINUTES): _build_required(
        "NBA",
        NBA_MINUTES,
        period="FULL_GAME",
        blocker="B05_SPECIALIZED_NBA_MARKET_UNBUILT",
        notes=(
            "DAFT minutes / opportunity-redistribution research lane. Distinct from POINTS/REBOUNDS/"
            "ASSISTS incumbents — reuse those scalar candidates; do not invent a second REB/AST model. "
            "Not publishable until rights-cleared player minutes corpus and fitted route exist."
        ),
    ),
    ("SOCCER", SOCCER_PASSES_ATTEMPTED): _build_required(
        "SOCCER",
        SOCCER_PASSES_ATTEMPTED,
        period="FULL_MATCH",
        blocker="B06_SOCCER_PASSES_RIGHTS_AND_FIT_OUTSTANDING",
        notes=(
            "Goblin first-challenger research lane. Requires approved source rights, confirmed XI/"
            "minutes/possession-share inputs, and exact fitted route before any publication claim."
        ),
    ),
    ("NFL", NFL_Q1_COMBINED_KICKER_FGM): _build_required(
        "NFL",
        NFL_Q1_COMBINED_KICKER_FGM,
        period="FIRST_QUARTER",
        blocker="B07_NFL_Q1_COMBINED_KICKER_UNBUILT",
        notes=(
            "Exact two-kicker first-quarter combined FGM market (one offered contract). "
            "Never substitute full-game kicker or single-player FG models."
        ),
    ),
}


def si_niche_market_capability(sport: str, stat_type: str) -> SiNicheMarketLane | None:
    key = (str(sport or "").strip().upper(), str(stat_type or "").strip().upper())
    return DECLARED_SI_NICHE_LANES.get(key)


def declared_si_niche_market_manifest() -> dict[str, Any]:
    lanes = [lane.as_dict() for lane in DECLARED_SI_NICHE_LANES.values()]
    return {
        "manifest_id": MANIFEST_ID,
        "manifest_version": MANIFEST_VERSION,
        "objective": "WOW-SI-20261130",
        "declaration_is_not_capability": True,
        "publication_allowed_lane_count": 0,
        "build_required_or_held_only": True,
        "four_competing_bettor_models_prohibited": True,
        "reuse_incumbent_specialists": True,
        "lanes": lanes,
        "declared_lane_count": len(lanes),
        "can_execute": False,
    }


__all__ = [
    "BUILD_REQUIRED",
    "CAN_EXECUTE",
    "DECLARED_SI_NICHE_LANES",
    "MANIFEST_ID",
    "MANIFEST_VERSION",
    "NBA_FREE_THROW_ATTEMPTS",
    "NBA_MINUTES",
    "NBA_PERSONAL_FOULS",
    "NBA_THREE_POINT_ATTEMPTS",
    "NBA_TURNOVERS",
    "NFL_Q1_COMBINED_KICKER_FGM",
    "SOCCER_PASSES_ATTEMPTED",
    "SUPPORTED_HOLD_ONLY",
    "SiNicheMarketLane",
    "declared_si_niche_market_manifest",
    "si_niche_market_capability",
]
