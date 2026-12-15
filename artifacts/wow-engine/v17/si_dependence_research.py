"""WOW-SI-20261130 SI-D: research-only dependence / weakest-leg helpers.

Wraps structural flags for same-game/player/team exposure. Does not invent
joint probabilities or payouts. Downstream card construction must still use
governed marginals only.

can_execute=false.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

CAN_EXECUTE = False


@dataclass(frozen=True)
class LegIdentity:
    event_id: str
    player_id: str
    team_id: str
    market_id: str
    calibrated_lower_bound: float | None


@dataclass(frozen=True)
class DependenceFlags:
    same_game: bool
    same_player: bool
    same_team: bool
    overlapping_players_forbidden_for_user_facing: bool = True


@dataclass(frozen=True)
class DependenceAssessment:
    flags: DependenceFlags
    weakest_leg_market_id: str | None
    eligible_leg_count: int
    zero_eligible_allowed: bool = True
    can_execute: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "same_game": self.flags.same_game,
            "same_player": self.flags.same_player,
            "same_team": self.flags.same_team,
            "overlapping_players_forbidden_for_user_facing": True,
            "weakest_leg_market_id": self.weakest_leg_market_id,
            "eligible_leg_count": self.eligible_leg_count,
            "zero_eligible_allowed": True,
            "can_execute": False,
        }


def assess_leg_dependence(legs: Sequence[LegIdentity]) -> DependenceAssessment:
    event_ids = {leg.event_id for leg in legs}
    player_ids = {leg.player_id for leg in legs}
    team_ids = {leg.team_id for leg in legs}
    flags = DependenceFlags(
        same_game=len(event_ids) < len(legs),
        same_player=len(player_ids) < len(legs),
        same_team=len(team_ids) < len(legs),
    )
    ranked = sorted(
        (leg for leg in legs if isinstance(leg.calibrated_lower_bound, (int, float))),
        key=lambda leg: float(leg.calibrated_lower_bound),  # type: ignore[arg-type]
    )
    weakest = ranked[0].market_id if ranked else None
    return DependenceAssessment(
        flags=flags,
        weakest_leg_market_id=weakest,
        eligible_leg_count=len(ranked),
    )


def remove_weakest_leg(legs: Sequence[LegIdentity]) -> tuple[LegIdentity, ...]:
    """Return legs with the weakest calibrated lower bound removed.

    Never forces a requested count; empty result is allowed.
    """
    assessment = assess_leg_dependence(legs)
    if assessment.weakest_leg_market_id is None:
        return tuple(legs)
    return tuple(leg for leg in legs if leg.market_id != assessment.weakest_leg_market_id)
