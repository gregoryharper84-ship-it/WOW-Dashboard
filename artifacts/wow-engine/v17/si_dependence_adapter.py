"""WOW-SI-20261130: view SI-D dependence over incumbent portfolio legs.

Attaches research metadata only. Does not invent joint probabilities, mutate
sporting probabilities, or change portfolio qualification blockers.

can_execute=false.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

try:
    from v17.si_dependence_research import LegIdentity, assess_leg_dependence
except ImportError:  # pragma: no cover
    from si_dependence_research import LegIdentity, assess_leg_dependence

CAN_EXECUTE = False


def legs_to_si_identities(legs: Sequence[Mapping[str, Any]]) -> tuple[LegIdentity, ...]:
    out: list[LegIdentity] = []
    for leg in legs:
        row_id = str(leg.get("row_id") or leg.get("candidate_id") or leg.get("market_id") or "")
        event_id = str(
            leg.get("event_id")
            or leg.get("event_key")
            or leg.get("game_id")
            or leg.get("official_event_id")
            or ""
        )
        player_id = str(leg.get("player_id") or leg.get("official_player_id") or "")
        team_id = str(leg.get("team_id") or leg.get("selected_team_id") or "")
        lower = leg.get("calibrated_lower_bound")
        bound = float(lower) if isinstance(lower, (int, float)) and not isinstance(lower, bool) else None
        out.append(
            LegIdentity(
                event_id=event_id,
                player_id=player_id,
                team_id=team_id,
                market_id=row_id,
                calibrated_lower_bound=bound,
            )
        )
    return tuple(out)


def si_dependence_metadata(legs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    assessment = assess_leg_dependence(legs_to_si_identities(legs))
    body = assessment.as_dict()
    body["sporting_probability_mutated"] = False
    body["can_execute"] = False
    return body


__all__ = [
    "CAN_EXECUTE",
    "legs_to_si_identities",
    "si_dependence_metadata",
]
