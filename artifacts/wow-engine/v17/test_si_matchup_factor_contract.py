"""WOW-SI-20261130 SI-B: season + L3/L5/L10 matchup factors fail closed when missing."""
import pytest

from v17.si_matchup_factor_contract import (
    ALLOWED_WINDOWS,
    CAN_EXECUTE,
    MATCHUP_FACTORS_READY,
    MODEL_INPUTS_INSUFFICIENT,
    MatchupFactorRequirement,
    assess_matchup_factors,
)


def _nba_required_factors():
    return (
        MatchupFactorRequirement("pace_adj_reb_chance", "SEASON", "OFFENSE"),
        MatchupFactorRequirement("pace_adj_reb_chance", "L10", "DEFENSE"),
        MatchupFactorRequirement("assist_conversion", "L5", "OFFENSE"),
        MatchupFactorRequirement("positional_mismatch", "L3", "NET"),
    )


def test_allowed_windows_include_season_and_rolling_l_windows():
    assert ALLOWED_WINDOWS == frozenset({"SEASON", "L3", "L5", "L10"})
    assert CAN_EXECUTE is False


def test_all_required_factors_present_are_ready():
    available = {
        "pace_adj_reb_chance:SEASON:OFFENSE": 0.41,
        "pace_adj_reb_chance:L10:DEFENSE": 0.38,
        "assist_conversion:L5:OFFENSE": 0.62,
        "positional_mismatch:L3:NET": -0.05,
    }
    result = assess_matchup_factors(_nba_required_factors(), available)
    assert result.status == MATCHUP_FACTORS_READY
    assert result.missing_required == ()
    assert result.can_execute is False
    assert len(result.present) == 4


def test_missing_required_l10_defense_factor_fails_closed():
    available = {
        "pace_adj_reb_chance:SEASON:OFFENSE": 0.41,
        "assist_conversion:L5:OFFENSE": 0.62,
        "positional_mismatch:L3:NET": -0.05,
    }
    result = assess_matchup_factors(_nba_required_factors(), available)
    assert result.status == MODEL_INPUTS_INSUFFICIENT
    assert result.missing_required == ("pace_adj_reb_chance:L10:DEFENSE",)
    assert result.can_execute is False


def test_null_factor_value_is_treated_as_missing():
    available = {
        "pace_adj_reb_chance:SEASON:OFFENSE": 0.41,
        "pace_adj_reb_chance:L10:DEFENSE": None,
        "assist_conversion:L5:OFFENSE": 0.62,
        "positional_mismatch:L3:NET": -0.05,
    }
    result = assess_matchup_factors(_nba_required_factors(), available)
    assert result.status == MODEL_INPUTS_INSUFFICIENT
    assert "pace_adj_reb_chance:L10:DEFENSE" in result.missing_required


def test_optional_factor_may_be_absent():
    requirements = (
        MatchupFactorRequirement("epa_per_play", "SEASON", "OFFENSE", required=True),
        MatchupFactorRequirement("weather_script", "L3", "NET", required=False),
    )
    result = assess_matchup_factors(requirements, {"epa_per_play:SEASON:OFFENSE": 0.12})
    assert result.status == MATCHUP_FACTORS_READY
    assert result.missing_required == ()


def test_unsupported_window_raises():
    with pytest.raises(ValueError, match="unsupported matchup window"):
        assess_matchup_factors(
            (MatchupFactorRequirement("x", "L20", "OFFENSE"),),
            {},
        )


def test_unqualified_factor_id_does_not_satisfy_window_side_requirement():
    """Bare factor_id must not count as present for any window/side."""
    requirements = (MatchupFactorRequirement("rest_travel", "SEASON", "NET"),)
    result = assess_matchup_factors(requirements, {"rest_travel": 1.0})
    assert result.status == MODEL_INPUTS_INSUFFICIENT
    assert result.missing_required == ("rest_travel:SEASON:NET",)
    assert result.can_execute is False


def test_one_unqualified_value_cannot_satisfy_multiple_windows():
    requirements = (
        MatchupFactorRequirement("opp_def_rating", "SEASON", "DEFENSE"),
        MatchupFactorRequirement("opp_def_rating", "L3", "DEFENSE"),
        MatchupFactorRequirement("opp_def_rating", "L5", "DEFENSE"),
        MatchupFactorRequirement("opp_def_rating", "L10", "DEFENSE"),
    )
    result = assess_matchup_factors(requirements, {"opp_def_rating": 112.3})
    assert result.status == MODEL_INPUTS_INSUFFICIENT
    assert result.present == ()
    assert result.missing_required == (
        "opp_def_rating:SEASON:DEFENSE",
        "opp_def_rating:L3:DEFENSE",
        "opp_def_rating:L5:DEFENSE",
        "opp_def_rating:L10:DEFENSE",
    )
