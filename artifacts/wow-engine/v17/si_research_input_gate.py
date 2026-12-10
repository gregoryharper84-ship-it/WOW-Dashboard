"""WOW-SI-20261130: compose niche lane + opportunity + matchup into a fail-closed gate.

Research/integration adapter only. Does not publish probability, does not replace
controlling specialists, and never invents missing inputs. SI niche lanes remain
BUILD_REQUIRED or HOLD until independently certified.

can_execute=false. V17_TERMINAL_REDUCER remains sole terminal authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

try:
    from v17.si_matchup_factor_contract import (
        MATCHUP_FACTORS_READY,
        MODEL_INPUTS_INSUFFICIENT as MATCHUP_INSUFFICIENT,
        MatchupFactorRequirement,
        assess_matchup_factors,
    )
    from v17.si_niche_market_manifest import (
        BUILD_REQUIRED,
        SUPPORTED_HOLD_ONLY,
        si_niche_market_capability,
    )
    from v17.si_opportunity_contract import (
        MODEL_INPUTS_INSUFFICIENT as OPPORTUNITY_INSUFFICIENT,
        OPPORTUNITY_INPUTS_READY,
        assess_opportunity_inputs,
    )
except ImportError:  # pragma: no cover
    from si_matchup_factor_contract import (
        MATCHUP_FACTORS_READY,
        MODEL_INPUTS_INSUFFICIENT as MATCHUP_INSUFFICIENT,
        MatchupFactorRequirement,
        assess_matchup_factors,
    )
    from si_niche_market_manifest import (
        BUILD_REQUIRED,
        SUPPORTED_HOLD_ONLY,
        si_niche_market_capability,
    )
    from si_opportunity_contract import (
        MODEL_INPUTS_INSUFFICIENT as OPPORTUNITY_INSUFFICIENT,
        OPPORTUNITY_INPUTS_READY,
        assess_opportunity_inputs,
    )

CAN_EXECUTE = False
MODEL_INPUTS_INSUFFICIENT = "MODEL_INPUTS_INSUFFICIENT"
MODEL_ROUTE_UNSUPPORTED = "MODEL_ROUTE_UNSUPPORTED"
SAFE_HOLD = "SAFE_HOLD"
SI_RESEARCH_GATE_READY = "SI_RESEARCH_GATE_READY"
NOT_SI_NICHE_LANE = "NOT_SI_NICHE_LANE"


@dataclass(frozen=True)
class SiResearchGateResult:
    status: str
    sport: str
    stat_type: str
    niche_blocker: str | None
    lane_status: str | None
    missing_opportunity_fields: tuple[str, ...]
    missing_matchup_factors: tuple[str, ...]
    publication_allowed: bool = False
    can_execute: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "sport": self.sport,
            "stat_type": self.stat_type,
            "niche_blocker": self.niche_blocker,
            "lane_status": self.lane_status,
            "missing_opportunity_fields": list(self.missing_opportunity_fields),
            "missing_matchup_factors": list(self.missing_matchup_factors),
            "publication_allowed": False,
            "can_execute": False,
        }


def default_nba_matchup_requirements() -> tuple[MatchupFactorRequirement, ...]:
    """Season + L3/L5/L10 offense/defense checklist for NBA niche challengers."""
    return (
        MatchupFactorRequirement("pace_adj_reb_chance", "SEASON", "OFFENSE"),
        MatchupFactorRequirement("pace_adj_reb_chance", "L10", "DEFENSE"),
        MatchupFactorRequirement("assist_conversion", "L5", "OFFENSE"),
        MatchupFactorRequirement("positional_mismatch", "L3", "NET"),
        MatchupFactorRequirement("opp_def_rating", "SEASON", "DEFENSE"),
        MatchupFactorRequirement("opp_def_rating", "L3", "DEFENSE"),
        MatchupFactorRequirement("opp_def_rating", "L5", "DEFENSE"),
        MatchupFactorRequirement("opp_def_rating", "L10", "DEFENSE"),
    )


def assess_si_research_inputs(
    sport: str,
    stat_type: str,
    *,
    opportunity_payload: Mapping[str, Any] | None = None,
    matchup_available: Mapping[str, Any] | None = None,
    matchup_requirements: Sequence[MatchupFactorRequirement] | None = None,
) -> SiResearchGateResult:
    """Fail closed for SI niche lanes until opportunity + matchup keys are ready.

    Non-niche sports/stats return NOT_SI_NICHE_LANE without inventing capability.
    READY here means research inputs are structurally present — never publication.
    """
    sport_key = str(sport or "").strip().upper()
    stat_key = str(stat_type or "").strip().upper()
    lane = si_niche_market_capability(sport_key, stat_key)
    if lane is None:
        return SiResearchGateResult(
            status=NOT_SI_NICHE_LANE,
            sport=sport_key,
            stat_type=stat_key,
            niche_blocker=None,
            lane_status=None,
            missing_opportunity_fields=(),
            missing_matchup_factors=(),
        )

    if lane.lane_status == SUPPORTED_HOLD_ONLY:
        return SiResearchGateResult(
            status=SAFE_HOLD,
            sport=sport_key,
            stat_type=stat_key,
            niche_blocker=lane.blocker,
            lane_status=lane.lane_status,
            missing_opportunity_fields=(),
            missing_matchup_factors=(),
        )

    opportunity = assess_opportunity_inputs(opportunity_payload)
    requirements: Iterable[MatchupFactorRequirement]
    if matchup_requirements is None:
        requirements = default_nba_matchup_requirements() if sport_key == "NBA" else ()
    else:
        requirements = matchup_requirements
    matchup = assess_matchup_factors(requirements, matchup_available)

    missing_opp = opportunity.missing_fields if opportunity.status == OPPORTUNITY_INSUFFICIENT else ()
    missing_match = (
        matchup.missing_required if matchup.status == MATCHUP_INSUFFICIENT else ()
    )

    if missing_opp or missing_match:
        return SiResearchGateResult(
            status=MODEL_INPUTS_INSUFFICIENT,
            sport=sport_key,
            stat_type=stat_key,
            niche_blocker=lane.blocker,
            lane_status=lane.lane_status,
            missing_opportunity_fields=missing_opp,
            missing_matchup_factors=missing_match,
        )

    if lane.lane_status == BUILD_REQUIRED:
        # Inputs structurally ready, but route remains unsupported for publication.
        if opportunity.status != OPPORTUNITY_INPUTS_READY:
            return SiResearchGateResult(
                status=MODEL_INPUTS_INSUFFICIENT,
                sport=sport_key,
                stat_type=stat_key,
                niche_blocker=lane.blocker,
                lane_status=lane.lane_status,
                missing_opportunity_fields=opportunity.missing_fields,
                missing_matchup_factors=(),
            )
        if requirements and matchup.status != MATCHUP_FACTORS_READY:
            return SiResearchGateResult(
                status=MODEL_INPUTS_INSUFFICIENT,
                sport=sport_key,
                stat_type=stat_key,
                niche_blocker=lane.blocker,
                lane_status=lane.lane_status,
                missing_opportunity_fields=(),
                missing_matchup_factors=matchup.missing_required,
            )
        return SiResearchGateResult(
            status=MODEL_ROUTE_UNSUPPORTED,
            sport=sport_key,
            stat_type=stat_key,
            niche_blocker=lane.blocker,
            lane_status=lane.lane_status,
            missing_opportunity_fields=(),
            missing_matchup_factors=(),
        )

    return SiResearchGateResult(
        status=MODEL_ROUTE_UNSUPPORTED,
        sport=sport_key,
        stat_type=stat_key,
        niche_blocker=lane.blocker,
        lane_status=lane.lane_status,
        missing_opportunity_fields=(),
        missing_matchup_factors=(),
    )


__all__ = [
    "CAN_EXECUTE",
    "MODEL_INPUTS_INSUFFICIENT",
    "MODEL_ROUTE_UNSUPPORTED",
    "NOT_SI_NICHE_LANE",
    "SAFE_HOLD",
    "SI_RESEARCH_GATE_READY",
    "SiResearchGateResult",
    "assess_si_research_inputs",
    "default_nba_matchup_requirements",
]
