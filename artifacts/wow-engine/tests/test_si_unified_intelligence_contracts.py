"""Exact-head regressions for WOW-SI-20261130 unified intelligence contracts."""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "v17"))

from si_dependence_research import LegIdentity, assess_leg_dependence, remove_weakest_leg
from si_learning_levels import classify_learning
from si_matchup_factor_contract import MatchupFactorRequirement, assess_matchup_factors
from si_niche_market_manifest import (
    DECLARED_SI_NICHE_LANES,
    NBA_FREE_THROW_ATTEMPTS,
    NBA_THREE_POINT_ATTEMPTS,
    NFL_Q1_COMBINED_KICKER_FGM,
    declared_si_niche_market_manifest,
    si_niche_market_capability,
)
from si_opportunity_contract import (
    MODEL_INPUTS_INSUFFICIENT,
    OPPORTUNITY_INPUTS_READY,
    assess_opportunity_inputs,
)
from si_source_reliability import SourceObservation, build_provenance_ledger, digest_payload
from prop_capability_manifest import BUILD_REQUIRED, DECLARED_PROP_LANES, SUPPORTED_HOLD_ONLY


def test_opportunity_missing_field_fails_closed():
    result = assess_opportunity_inputs(
        {
            "role_state": {"value": "STARTER", "source_digest": "a" * 64},
            "expected_minutes_or_workload": {"value": 28.0, "source_digest": "b" * 64},
            "lineup_state": {"value": "CONFIRMED", "source_digest": "c" * 64},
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
    manifest = declared_si_niche_market_manifest()
    assert manifest["publication_allowed_lane_count"] == 0
    assert all(lane["publication_allowed"] is False for lane in manifest["lanes"])
    fta = si_niche_market_capability("NBA", NBA_FREE_THROW_ATTEMPTS)
    assert fta is not None
    assert fta.lane_status == SUPPORTED_HOLD_ONLY
    three_pa = si_niche_market_capability("NBA", NBA_THREE_POINT_ATTEMPTS)
    assert three_pa is not None
    assert three_pa.stat_type == "THREE_POINT_ATTEMPTS"
    q1 = si_niche_market_capability("NFL", NFL_Q1_COMBINED_KICKER_FGM)
    assert q1 is not None
    assert q1.period == "FIRST_QUARTER"
    assert ("NBA", NBA_THREE_POINT_ATTEMPTS) in DECLARED_SI_NICHE_LANES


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
    q1 = DECLARED_PROP_LANES[("NFL", "Q1_COMBINED_KICKER_FGM")]
    assert q1.blocker == "B07_NFL_Q1_COMBINED_KICKER_UNBUILT"


def test_source_provenance_dedup_and_unauthorized():
    obs = (
        SourceObservation("discord:elite", "share-1", "2026-11-24T00:00:00Z", digest_payload("a"), False),
        SourceObservation("discord:elite", "share-1", "2026-11-24T00:01:00Z", digest_payload("a"), False),
        SourceObservation("board:scout", "share-2", "2026-11-25T00:00:00Z", digest_payload("b"), True),
    )
    ledger = build_provenance_ledger(obs, unmatched_explicit=("share-missing",))
    assert ledger.duplicate_share_ids == ("share-1",)
    assert ledger.unique_share_ids == ("share-2",)
    assert "discord:elite" in ledger.unauthorized_sources
    assert ledger.unmatched_explicit == ("share-missing",)
    assert ledger.can_execute is False
    assert ledger.as_dict()["source_agreement_is_not_probability"] is True
