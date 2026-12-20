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
    assert components == {"rush_attempt_count": 2.0, "longest_rush_yards": 7.0}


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


def test_postmortem_leg_exposes_opportunity_diagnostics_without_probability_authority():
    from uuid import uuid4
    from v17.postmortem_engine import PostmortemLegInput, normalize_leg

    leg = PostmortemLegInput(
        row_key="opportunity", position_reference="p", sport="NBA",
        participant="Player One", market="ASSISTS", side="MORE",
        selection="Player One MORE 5.5 ASSISTS", exact_line=5.5,
        actual_stat=3, settled_result="LOSS", settlement_source="official",
        opportunity_context={"potential_assists":8,"assists":3},
    )
    result = normalize_leg(leg, run_id=uuid4())
    assert result["opportunity_diagnostics"]["potential_assist_conversion"] == 3/8
    assert result["opportunity_diagnostics"]["probability"] is None
    assert result["calibration_eligible"] is False


def test_linked_recommendation_rejects_changed_exact_line():
    from uuid import uuid4
    from v17.postmortem_engine import PostmortemLegInput, normalize_leg

    leg = PostmortemLegInput(
        row_key="line", position_reference="p", sport="NFL",
        participant="Player One", market="RECEIVING_YARDS", side="MORE",
        selection="Player One MORE 60 RECEIVING_YARDS", exact_line=60,
        actual_stat=80, settled_result="WIN", settlement_source="official",
        event_id="BUF-CHI-2026-12-19", recommendation_record_id=str(uuid4()),
    )
    recommendation = {
        "recommendation_record_id":leg.recommendation_record_id,
        "sport":"NFL", "participant":"Player One", "market_family":"RECEIVING_YARDS",
        "selection":leg.selection, "event_id":leg.event_id, "capture_timing":"PREGAME",
        "display_payload":{"line":55,"direction":"MORE"},
    }
    with pytest.raises(ValueError, match="recommendation identity mismatch"):
        normalize_leg(leg, run_id=uuid4(), recommendation=recommendation)


def test_fantasy_score_retro_requires_explicit_profile_to_be_calibration_eligible():
    from uuid import uuid4
    from v17.postmortem_engine import PostmortemLegInput, normalize_leg

    leg = PostmortemLegInput(
        row_key="fantasy", position_reference="p", sport="NFL",
        participant="Player One", market="FANTASY_SCORE", side="MORE",
        selection="Player One MORE 20.5 FANTASY_SCORE", exact_line=20.5,
        actual_stat=17.5, settled_result="LOSS", settlement_source="official",
        scoring_profile_id=None,
    )
    result = normalize_leg(leg, run_id=uuid4())
    assert result["settlement_integrity_status"] == "SCORING_PROFILE_UNVERIFIED"
    assert result["calibration_eligible"] is False


def test_postmortem_tackle_grade_requires_solo_and_assisted_components():
    from pydantic import ValidationError
    from v17.postmortem_engine import PostmortemLegInput

    base = dict(
        row_key="tackles", position_reference="p", sport="NFL",
        participant="Linebacker", market="TACKLES_PLUS_ASSISTS", side="MORE",
        selection="Linebacker MORE 4.5 TACKLES_PLUS_ASSISTS", exact_line=4.5,
        actual_stat=5, settled_result="WIN", settlement_source="official",
    )
    with pytest.raises(ValidationError, match="OFFICIAL_TACKLE_COMPONENTS_REQUIRED"):
        PostmortemLegInput(**base)
    leg = PostmortemLegInput(**base, stat_components={"tackles_solo":3,"tackles_assists":2})
    assert leg.actual_stat == 5


def test_postmortem_longest_rush_cannot_use_total_rushing_yards_basis():
    from pydantic import ValidationError
    from v17.postmortem_engine import PostmortemLegInput

    with pytest.raises(ValidationError, match="OFFICIAL_LONGEST_RUSH_BASIS_REQUIRED"):
        PostmortemLegInput(
            row_key="longest", position_reference="p", sport="NCAAF",
            participant="Quarterback", market="LONGEST_RUSH", side="LESS",
            selection="Quarterback LESS 5.5 LONGEST_RUSH", exact_line=5.5,
            actual_stat=7, settled_result="LOSS", settlement_source="official",
            stat_components={"rush_attempt_count":1}, stat_basis="RUSHING_YARDS",
        )


def test_postmortem_fantasy_score_profile_calculation_is_exact():
    from v17.postmortem_engine import PostmortemLegInput

    leg = PostmortemLegInput(
        row_key="fantasy-profile", position_reference="p", sport="NFL",
        participant="Receiver", market="FANTASY_SCORE", side="LESS",
        selection="Receiver LESS 20.5 FANTASY_SCORE", exact_line=20.5,
        actual_stat=17.5, settled_result="LOSS", settlement_source="official",
        scoring_profile_id="TEST_PPR_V1",
        scoring_profile={"profile_id":"TEST_PPR_V1","components":{
            "receptions":1,"receiving_yards":0.1,"receiving_tds":6,
        }},
        stat_components={"receptions":5,"receiving_yards":65,"receiving_tds":1},
    )
    assert leg.scoring_profile_id == "TEST_PPR_V1"


def test_tackle_market_name_with_symbol_normalizes_to_component_guard():
    from pydantic import ValidationError
    from v17.postmortem_engine import PostmortemLegInput

    with pytest.raises(ValidationError, match="OFFICIAL_TACKLE_COMPONENTS_REQUIRED"):
        PostmortemLegInput(
            row_key="tackles-symbol", position_reference="p", sport="NFL",
            participant="Linebacker", market="TACKLES + ASSISTS", side="MORE",
            selection="Linebacker MORE 4.5 TACKLES + ASSISTS", exact_line=4.5,
            actual_stat=5, settled_result="WIN", settlement_source="official",
        )


def test_tackle_market_requires_components_for_every_nonvoid_grade():
    from pydantic import ValidationError
    from v17.postmortem_engine import PostmortemLegInput

    with pytest.raises(ValidationError, match="OFFICIAL_TACKLE_COMPONENTS_REQUIRED"):
        PostmortemLegInput(
            row_key="tackles-no-actual", position_reference="p", sport="NFL",
            participant="Linebacker", market="TACKLES_PLUS_ASSISTS", side="MORE",
            selection="Linebacker MORE 4.5 TACKLES_PLUS_ASSISTS", exact_line=4.5,
            actual_stat=None, settled_result="LOSS", settlement_source="official",
        )


def test_new_integrity_evidence_is_embedded_in_existing_persisted_jsonb_field():
    from uuid import uuid4
    from v17.postmortem_engine import PostmortemLegInput, normalize_leg

    leg = PostmortemLegInput(
        row_key="persisted-opportunity", position_reference="p", sport="NBA",
        participant="Player One", market="ASSISTS", side="MORE",
        selection="Player One MORE 5.5 ASSISTS", exact_line=5.5,
        actual_stat=3, settled_result="LOSS", settlement_source="official",
        player_id="nba-player-1", team="HOME", period="FULL_GAME",
        stat_type="ASSISTS", platform="PrizePicks",
        opportunity_context={"potential_assists":8,"assists":3},
    )
    result = normalize_leg(leg, run_id=uuid4())
    persisted = result["tail_diagnostics"]["postmortem_integrity"]
    assert persisted["player_id"] == "nba-player-1"
    assert persisted["platform"] == "PrizePicks"
    assert persisted["opportunity_diagnostics"]["potential_assist_conversion"] == 3/8
    assert persisted["opportunity_diagnostics"]["probability"] is None


def test_longest_rush_postmortem_requires_component_to_match_actual():
    from pydantic import ValidationError
    from v17.postmortem_engine import PostmortemLegInput

    with pytest.raises(ValidationError, match="LONGEST_RUSH_COMPONENT_TOTAL_MISMATCH"):
        PostmortemLegInput(
            row_key="longest-mismatch", position_reference="p", sport="NCAAF",
            participant="Quarterback", market="LONGEST RUSH", side="LESS",
            selection="Quarterback LESS 5.5 LONGEST RUSH", exact_line=5.5,
            actual_stat=8, settled_result="LOSS", settlement_source="official",
            stat_components={"rush_attempt_count":1,"longest_rush_yards":7},
            stat_basis="LONGEST_RUSH",
        )


def test_void_fantasy_leg_with_profile_does_not_require_missing_stat_components():
    from v17.postmortem_engine import PostmortemLegInput

    leg = PostmortemLegInput(
        row_key="fantasy-void", position_reference="p", sport="NFL",
        participant="Receiver", market="FANTASY_SCORE", side="MORE",
        selection="Receiver MORE 20.5 FANTASY_SCORE", exact_line=20.5,
        actual_stat=None, settled_result="VOID", settlement_source="official",
        scoring_profile_id="TEST_PPR_V1",
        scoring_profile={"profile_id":"TEST_PPR_V1","components":{
            "receptions":1,"receiving_yards":0.1,"receiving_tds":6,
        }},
        stat_components=None,
    )
    assert leg.settled_result == "VOID"
