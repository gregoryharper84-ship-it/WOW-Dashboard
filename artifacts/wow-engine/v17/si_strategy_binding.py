"""WOW-SI-20261130: bind Goblin/DAFT/Elite/Jaylockz to shared SI lanes.

Research-only strategy binding. One shared architecture — not four competing
bettor models. Incumbent specialists are reused where they already exist.

can_execute=false.
"""
from __future__ import annotations

from typing import Any

try:
    from v17.prop_capability_manifest import DECLARED_PROP_LANES, CANDIDATE_ONLY
    from v17.si_niche_market_manifest import (
        NBA_MINUTES,
        NBA_THREE_POINT_ATTEMPTS,
        NBA_TURNOVERS,
        NFL_Q1_COMBINED_KICKER_FGM,
        SOCCER_PASSES_ATTEMPTED,
        si_niche_market_capability,
    )
except ImportError:  # pragma: no cover
    from prop_capability_manifest import DECLARED_PROP_LANES, CANDIDATE_ONLY
    from si_niche_market_manifest import (
        NBA_MINUTES,
        NBA_THREE_POINT_ATTEMPTS,
        NBA_TURNOVERS,
        NFL_Q1_COMBINED_KICKER_FGM,
        SOCCER_PASSES_ATTEMPTED,
        si_niche_market_capability,
    )

CAN_EXECUTE = False
BINDING_ID = "WOW-SI-20261130-STRATEGY-BINDING"
BINDING_VERSION = "WOW_V17_SI_STRATEGY_BINDING_V1"


def _lane(sport: str, stat: str) -> dict[str, Any]:
    prop = DECLARED_PROP_LANES.get((sport, stat))
    niche = si_niche_market_capability(sport, stat)
    return {
        "sport": sport,
        "stat_type": stat,
        "prop_lane_status": None if prop is None else prop.lane_status,
        "prop_blocker": None if prop is None else prop.blocker,
        "prop_publication_allowed": False if prop is None else prop.publication_allowed,
        "si_niche_declared": niche is not None,
        "reuse_incumbent": prop is not None and niche is None,
        "can_execute": False,
    }


def strategy_bindings() -> dict[str, Any]:
    """Map named strategies to exact market lanes without creating new models."""
    daft_reb = DECLARED_PROP_LANES.get(("NBA", "REBOUNDS"))
    daft_ast = DECLARED_PROP_LANES.get(("NBA", "ASSISTS"))
    return {
        "binding_id": BINDING_ID,
        "binding_version": BINDING_VERSION,
        "objective": "WOW-SI-20261130",
        "four_competing_bettor_models_prohibited": True,
        "publication_allowed": False,
        "can_execute": False,
        "strategies": {
            "Goblin": {
                "thesis": "soccer_passing_and_tactical_opportunity",
                "lanes": [_lane("SOCCER", SOCCER_PASSES_ATTEMPTED)],
                "opportunity_contract": "SI-A",
                "rights_blocker": "B06_SOCCER_PASSES_RIGHTS_AND_FIT_OUTSTANDING",
            },
            "DAFT": {
                "thesis": "nba_rebounds_assists_minutes_opportunity_redistribution",
                "lanes": [
                    _lane("NBA", "REBOUNDS"),
                    _lane("NBA", "ASSISTS"),
                    _lane("NBA", NBA_MINUTES),
                ],
                "incumbent_scalar_candidates_required": True,
                "rebounds_lane_status": None if daft_reb is None else daft_reb.lane_status,
                "assists_lane_status": None if daft_ast is None else daft_ast.lane_status,
                "minutes_niche": NBA_MINUTES,
                "opportunity_contract": "SI-A",
                "notes": (
                    "REBOUNDS/ASSISTS reuse incumbent NBA scalar candidates "
                    f"({CANDIDATE_ONLY}); MINUTES is the additive niche. "
                    "No second REB/AST model."
                ),
            },
            "Elite": {
                "thesis": "selective_two_leg_milestone_joint_outcomes",
                "lanes": [],
                "joint_construction": "niche_prop_joint_shadow + SI-D dependence",
                "notes": (
                    "Two-leg milestone construction uses existing joint-shadow research "
                    "helpers and SI-D dependence metadata; never force a requested leg count."
                ),
            },
            "Jaylockz": {
                "thesis": "nba_attempts_turnovers_and_nfl_q1_kicker_combinations",
                "lanes": [
                    _lane("NBA", NBA_THREE_POINT_ATTEMPTS),
                    _lane("NBA", NBA_TURNOVERS),
                    _lane("NFL", NFL_Q1_COMBINED_KICKER_FGM),
                ],
                "notes": (
                    "Exact 3PA/TO niches plus Q1 combined kicker; never substitute 3PM or "
                    "full-game single-kicker models. Empirics blocked until player-prop corpus."
                ),
            },
        },
    }


__all__ = [
    "BINDING_ID",
    "BINDING_VERSION",
    "CAN_EXECUTE",
    "strategy_bindings",
]
