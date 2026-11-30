"""Exact-head regressions for WOW-SI-20261130 unified intelligence contracts."""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "v17"))

from si_dependence_research import LegIdentity, assess_leg_dependence, remove_weakest_leg
from si_learning_levels import classify_learning
from si_matchup_factor_contract import MatchupFactorRequirement, assess_matchup_factors
from si_niche_market_manifest import SI_NICHE_MARKETS, get_niche_market, list_niche_markets
from si_opportunity_contract import (
    MODEL_INPUTS_INSUFFICIENT,
    OPPORTUNITY_INPUTS_READY,
    assess_opportunity_inputs,
)
from prop_capability_manifest import DECLARED_PROP_LANES, BUILD_REQUIRED, SUPPORTED_HOLD_ONLY


def test_opportunity_missing_field_fails_closed():
    result = assess_opportunity_inputs(
        {
            "role_state": {"value": "STARTER", "source_digest": "a" * 64},
            "expected_minutes_or_workload": {"value": 28.0, "source_digest": "b" * 64},
            "lineup_state": {"value": "CONFIRMED", "source_digest": "c" * 64},
            # teammate_displacement omitted
        }
    )
    assert result.status == MODEL_INPUTS_INSUFFICIENT
    assert "teammate_displacement" in result.missing_fields
    assert result.can_execute is False


def test_opportunity_genuine_zero_is_ready():
    result = assess_opportunity_inputs(
        {
            "role_state": {"value": "DNP", "source_digest": "a" * 64},
            "expected_minutes_or_workload": {"is_genuine_zero": True, "source_digest": "b" * 64},
            "lineup_state": {"value": "OUT", "source_digest": "c" * 64},
            "teammate_displacement": {"value": 0.0, "is_genuine_zero": True, "source_digest": "d" * 64},
        }
    )
    assert result.status == OPPORTUNITY_INPUTS_READY
    assert result.missing_fields == ()
    minutes = next(f for f in result.fields if f.name == "expected_minutes_or_workload")
    assert minutes.is_genuine_zero is True
    assert minutes.value == 0


def test_matchup_missing_required_factor_fails_closed():
    reqs = [
        MatchupFactorRequirement("opp_def_rating", "L5", "DEFENSE", required=True),
        MatchupFactorRequirement("team_off_rating", "SEASON", "OFFENSE", required=True),
    ]
    result = assess_matchup_factors(reqs, {"opp_def_rating:L5:DEFENSE": 112.3})
    assert result.status == MODEL_INPUTS_INSUFFICIENT
    assert "team_off_rating:SEASON:OFFENSE" in result.missing_required


def test_matchup_ready_when_all_required_present():
    reqs = [
        MatchupFactorRequirement("opp_def_rating", "L10", "DEFENSE"),
        MatchupFactorRequirement("team_off_rating", "L3", "OFFENSE"),
    ]
    result = assess_matchup_factors(
        reqs,
        {
            "opp_def_rating:L10:DEFENSE": 108.1,
            "team_off_rating:L3:OFFENSE": 118.4,
        },
    )
    assert result.status == "MATCHUP_FACTORS_READY"
    assert result.missing_required == ()


def test_niche_markets_never_publication_allowed():
    rows = list_niche_markets(include_held=True)
    assert len(rows) >= 6
    assert all(r["publication_allowed"] is False for r in rows)
    assert all(r["can_execute"] is False for r in rows)
    fta = get_niche_market("NBA_FREE_THROW_ATTEMPTS")
    assert fta is not None
    assert fta.lane_status == "SAFE_HOLD"
    three_pa = get_niche_market("NBA_THREE_POINT_ATTEMPTS")
    assert three_pa is not None
    assert three_pa.stat_type == "THREE_POINT_ATTEMPTS"
    assert three_pa.stat_type != "THREE_POINTERS_MADE"
    q1 = get_niche_market("NFL_Q1_COMBINED_KICKER_FGM")
    assert q1 is not None
    assert q1.period == "Q1"
    milestone = get_niche_market("NBA_MILESTONE_AT_LEAST")
    assert milestone is not None
    assert milestone.threshold_semantics == "AT_LEAST_GE"
    assert "NBA_THREE_POINT_ATTEMPTS" in SI_NICHE_MARKETS


def test_learning_levels_dedup_and_no_overwrite():
    first = classify_learning(level="L1", observation_key="share-123")
    assert first.duplicate_of is None
    assert first.probability_overwrite_forbidden is True
    second = classify_learning(
        level="L3",
        observation_key="share-123",
        seen_observation_keys={"share-123"},
    )
    assert second.duplicate_of == "share-123"
    with pytest.raises(ValueError):
        classify_learning(level="L9", observation_key="x")  # type: ignore[arg-type]


def test_dependence_flags_and_weakest_leg_removal():
    legs = (
        LegIdentity("e1", "p1", "t1", "m1", 0.41),
        LegIdentity("e1", "p2", "t1", "m2", 0.55),
        LegIdentity("e2", "p3", "t2", "m3", 0.60),
    )
    assessment = assess_leg_dependence(legs)
    assert assessment.flags.same_game is True
    assert assessment.flags.same_player is False
    assert assessment.flags.same_team is True
    assert assessment.weakest_leg_market_id == "m1"
    assert assessment.zero_eligible_allowed is True
    remaining = remove_weakest_leg(legs)
    assert [leg.market_id for leg in remaining] == ["m2", "m3"]
    assert remove_weakest_leg(()) == ()


def test_prop_capability_manifest_declares_si_niche_lanes():
    three_pa = DECLARED_PROP_LANES[("NBA", "THREE_POINT_ATTEMPTS")]
    assert three_pa.lane_status == BUILD_REQUIRED
    assert three_pa.publication_allowed is False
    fta = DECLARED_PROP_LANES[("NBA", "FREE_THROW_ATTEMPTS")]
    assert fta.lane_status == SUPPORTED_HOLD_ONLY
    assert fta.publication_allowed is False
    soccer = DECLARED_PROP_LANES[("SOCCER", "PASSES_ATTEMPTED")]
    assert soccer.lane_status == BUILD_REQUIRED
    q1 = DECLARED_PROP_LANES[("NFL", "Q1_COMBINED_FIELD_GOALS_MADE")]
    assert q1.blocker == "B07_NFL_Q1_COMBINED_KICKER_UNBUILT"
