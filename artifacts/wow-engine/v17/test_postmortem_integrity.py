from __future__ import annotations

import pytest

from v17.postmortem_integrity import (
    calculate_fantasy_score,
    derive_nfl_stat,
    evaluate_learning_eligibility,
    opportunity_diagnostics,
    validate_exact_identity,
)


def test_wrong_event_or_player_identity_is_held():
    result = validate_exact_identity(
        prediction={"event_id":"BUF-CHI-2026-12-19","player_id":"p1","sport":"NFL","stat_type":"TACKLES_PLUS_ASSISTS"},
        snapshot={"role_status":{"verified_event_id":"SEA-PHI-2026-12-19","player_id":"p1","sport":"NFL","stat_type":"TACKLES_PLUS_ASSISTS"}},
    )
    assert result["status"] == "IDENTITY_MISMATCH"
    assert "EVENT_ID_MISMATCH" in result["blockers"]
    assert result["can_execute"] is False


def test_exact_identity_requires_player_event_and_market_match():
    result = validate_exact_identity(
        prediction={"event_id":"BUF-CHI-2026-12-19","player_id":"p1","sport":"NFL","stat_type":"TACKLES_PLUS_ASSISTS"},
        snapshot={"role_status":{"verified_event_id":"BUF-CHI-2026-12-19","player_id":"p1","sport":"NFL","stat_type":"TACKLES_PLUS_ASSISTS"}},
    )
    assert result["status"] == "IDENTITY_VERIFIED"
    assert result["blockers"] == []


def test_tackles_plus_assists_uses_both_official_components():
    value, components = derive_nfl_stat(
        {"tackles_solo":3,"tackles_assists":2},
        stat_type="TACKLES_PLUS_ASSISTS",
    )
    assert value == 5
    assert components == {"tackles_solo":3.0,"tackles_assists":2.0}


def test_tackle_settlement_refuses_missing_component_instead_of_zero():
    with pytest.raises(ValueError, match="OFFICIAL_TACKLE_COMPONENTS_REQUIRED"):
        derive_nfl_stat({"tackles_solo":5}, stat_type="TACKLES_PLUS_ASSISTS")


def test_longest_rush_uses_player_rush_plays_not_total_rushing_yards():
    plays = [
        {"rusher_player_id":"p1","play_type":"run","yards_gained":7},
        {"rusher_player_id":"p1","play_type":"run","yards_gained":3},
        {"rusher_player_id":"p2","play_type":"run","yards_gained":42},
        {"rusher_player_id":"p1","play_type":"pass","yards_gained":50},
    ]
    value, components = derive_nfl_stat(
        {"player_id":"p1","plays":plays},
        stat_type="LONGEST_RUSH",
    )
    assert value == 7
    assert components["rush_attempt_count"] == 2


def test_longest_rush_requires_official_play_by_play():
    with pytest.raises(ValueError, match="OFFICIAL_RUSH_PLAY_BY_PLAY_REQUIRED"):
        derive_nfl_stat({"rushing_yards":100}, stat_type="LONGEST_RUSH")


def test_fantasy_score_requires_explicit_platform_profile():
    with pytest.raises(ValueError, match="SCORING_PROFILE_REQUIRED"):
        calculate_fantasy_score({"receptions":5,"receiving_yards":65,"receiving_tds":1}, None)


def test_fantasy_score_uses_only_explicit_profile_coefficients():
    profile = {
        "profile_id":"TEST_PPR_V1",
        "components":{
            "receptions":1.0,
            "receiving_yards":0.1,
            "receiving_tds":6.0,
        },
    }
    result = calculate_fantasy_score(
        {"receptions":5,"receiving_yards":65,"receiving_tds":1},
        profile,
    )
    assert result == pytest.approx(17.5)


def test_opportunity_diagnostics_are_descriptive_and_never_probabilities():
    result = opportunity_diagnostics({
        "targets":10,"receptions":5,"routes":30,
        "potential_assists":8,"assists":3,
        "rebound_chances":12,"rebounds":9,
    })
    assert result["target_conversion"] == 0.5
    assert result["potential_assist_conversion"] == 3/8
    assert result["rebound_chance_conversion"] == 0.75
    assert result["probability"] is None
    assert result["authority"] == "POSTGAME_DIAGNOSTIC_ONLY"


def test_only_exact_pregame_final_binary_rows_are_learning_eligible():
    assert evaluate_learning_eligibility(
        capture_timing="PREGAME", immutable=True, identity_verified=True,
        official_final=True, settled_result="WIN", probability=0.7,
    )["eligible"] is True
    for overrides in (
        {"capture_timing":"POSTGAME"},
        {"immutable":False},
        {"identity_verified":False},
        {"official_final":False},
        {"settled_result":"PUSH"},
        {"settled_result":"VOID"},
        {"probability":None},
    ):
        base = dict(capture_timing="PREGAME", immutable=True, identity_verified=True,
                    official_final=True, settled_result="WIN", probability=0.7)
        base.update(overrides)
        assert evaluate_learning_eligibility(**base)["eligible"] is False
