"""WOW-SI-20261130: SI research input gate fails closed without inventing probability."""
from v17.si_research_input_gate import (
    CAN_EXECUTE,
    MODEL_INPUTS_INSUFFICIENT,
    MODEL_ROUTE_UNSUPPORTED,
    NOT_SI_NICHE_LANE,
    SAFE_HOLD,
    assess_si_research_inputs,
    default_nba_matchup_requirements,
)


def _ready_opportunity():
    return {
        "role_state": {"value": "STARTER", "source_digest": "sha256:role"},
        "expected_minutes_or_workload": {"value": 32.0, "source_digest": "sha256:min"},
        "lineup_state": {"value": "CONFIRMED", "source_digest": "sha256:lu"},
        "teammate_displacement": {"value": 0.0, "is_genuine_zero": True, "source_digest": "sha256:disp"},
    }


def _ready_matchup():
    return {
        "pace_adj_reb_chance:SEASON:OFFENSE": 0.41,
        "pace_adj_reb_chance:L10:DEFENSE": 0.38,
        "assist_conversion:L5:OFFENSE": 0.62,
        "positional_mismatch:L3:NET": -0.05,
        "opp_def_rating:SEASON:DEFENSE": 112.0,
        "opp_def_rating:L3:DEFENSE": 110.0,
        "opp_def_rating:L5:DEFENSE": 111.0,
        "opp_def_rating:L10:DEFENSE": 109.5,
    }


def test_non_niche_lane_is_explicit_not_si():
    result = assess_si_research_inputs("NBA", "POINTS")
    assert result.status == NOT_SI_NICHE_LANE
    assert result.can_execute is False
    assert CAN_EXECUTE is False


def test_fta_remains_safe_hold_even_with_ready_inputs():
    result = assess_si_research_inputs(
        "NBA",
        "FREE_THROW_ATTEMPTS",
        opportunity_payload=_ready_opportunity(),
        matchup_available=_ready_matchup(),
    )
    assert result.status == SAFE_HOLD
    assert result.publication_allowed is False
    assert result.can_execute is False


def test_missing_opportunity_fails_closed_for_3pa():
    result = assess_si_research_inputs(
        "NBA",
        "THREE_POINT_ATTEMPTS",
        opportunity_payload={"role_state": {"value": "STARTER", "source_digest": "x"}},
        matchup_available=_ready_matchup(),
    )
    assert result.status == MODEL_INPUTS_INSUFFICIENT
    assert "expected_minutes_or_workload" in result.missing_opportunity_fields


def test_unqualified_matchup_keys_fail_closed():
    result = assess_si_research_inputs(
        "NBA",
        "TURNOVERS",
        opportunity_payload=_ready_opportunity(),
        matchup_available={"opp_def_rating": 112.0},
        matchup_requirements=default_nba_matchup_requirements(),
    )
    assert result.status == MODEL_INPUTS_INSUFFICIENT
    assert result.missing_matchup_factors
    assert all(":" in key for key in result.missing_matchup_factors)


def test_ready_inputs_still_route_unsupported_until_certified():
    result = assess_si_research_inputs(
        "NBA",
        "THREE_POINT_ATTEMPTS",
        opportunity_payload=_ready_opportunity(),
        matchup_available=_ready_matchup(),
    )
    assert result.status == MODEL_ROUTE_UNSUPPORTED
    assert result.publication_allowed is False
    assert result.as_dict()["can_execute"] is False
