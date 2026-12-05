"""Focused tests for the WOW V17 7-sport x 4-market capability matrix."""
from __future__ import annotations

import pytest

from v17.sport_market_capability_matrix import (
    AUDIT_SPORTS,
    CAN_EXECUTE,
    DEFAULT_AUDIT_EVIDENCE_SNAPSHOT,
    MARKET_CATEGORIES,
    MILESTONE_LADDER,
    SPORT_MARKET_CONTRACTS,
    CapabilityEvidence,
    assess,
    build_capability_matrix,
    is_moneyline_specialist_id,
)
from v17.team_event_capability_manifest import EXPECTED_TEAM_EVENT_SPORTS


def test_all_seven_sports_and_four_markets_present() -> None:
    expected_sports = {"NFL", "NBA", "NHL", "NCAAF", "NCAAB", "SOCCER", "TENNIS"}
    expected_markets = {"PLAYER_PROPS", "MONEYLINE", "SPREAD_HANDICAP", "TOTALS"}
    assert set(AUDIT_SPORTS) == expected_sports
    assert set(AUDIT_SPORTS).issubset(set(EXPECTED_TEAM_EVENT_SPORTS))
    assert set(MARKET_CATEGORIES) == expected_markets
    assert len(SPORT_MARKET_CONTRACTS) == 28

    matrix = build_capability_matrix()
    assert matrix["cell_count"] == 28
    assert matrix["can_execute"] is False
    assert matrix["dry_run_only"] is True
    assert matrix["static_snapshot_is_authority"] is False
    assert matrix["live_evidence_required"] is True
    assert matrix["cross_market_derivation_allowed"] is False

    seen = {(cell["sport"], cell["market_category"]) for cell in matrix["cells"]}
    assert len(seen) == 28
    for sport in expected_sports:
        for market in expected_markets:
            assert (sport, market) in seen


def test_strict_monotone_milestone_ladder() -> None:
    # Level 0 -> NONE when fitted_model_present is False, even if higher flags are True
    non_monotone_0 = assess(
        CapabilityEvidence(
            sport="NFL",
            market_category="SPREAD_HANDICAP",
            fitted_model_present=False,
            probability_generated=True,
            calibrated_certified=True,
            qualified_publishable=True,
            controlling_specialists=("NFL_SPREAD_MARGIN_DISTRIBUTION_CHALLENGER_V1",),
            settlement_adapter_ready=True,
            forward_evidence_sufficient=True,
            certification_replay_passed=True,
            verified=True,
        )
    )
    assert non_monotone_0.achieved_milestone == "NONE"
    assert non_monotone_0.probability_publishable is False
    assert "LADDER_MONOTONICITY_VIOLATION" in non_monotone_0.blockers
    assert "MODEL_BUILD_REQUIRED" in non_monotone_0.blockers

    # Level 1 -> FITTED_MODEL_PRESENT when probability_generated is False
    non_monotone_1 = assess(
        CapabilityEvidence(
            sport="NBA",
            market_category="PLAYER_PROPS",
            fitted_model_present=True,
            probability_generated=False,
            calibrated_certified=True,
            qualified_publishable=True,
            controlling_specialists=("wow.nba-player-prop-probability-expert",),
            settlement_adapter_ready=True,
            forward_evidence_sufficient=True,
            certification_replay_passed=True,
            verified=True,
        )
    )
    assert non_monotone_1.achieved_milestone == "FITTED_MODEL_PRESENT"
    assert non_monotone_1.probability_publishable is False
    assert "LADDER_MONOTONICITY_VIOLATION" in non_monotone_1.blockers

    # Level 2 -> PROBABILITY_GENERATED when certification replay has not passed
    rung_2 = assess(
        CapabilityEvidence(
            sport="NHL",
            market_category="MONEYLINE",
            fitted_model_present=True,
            probability_generated=True,
            calibrated_certified=True,
            qualified_publishable=True,
            controlling_specialists=("NHL_GAME_WIN_PROBABILITY_EXPERT_V1",),
            settlement_adapter_ready=True,
            forward_evidence_sufficient=True,
            certification_replay_passed=False,
            verified=True,
        )
    )
    assert rung_2.achieved_milestone == "PROBABILITY_GENERATED"
    assert rung_2.probability_publishable is False
    assert "CERTIFICATION_REPLAY_REQUIRED" in rung_2.blockers

    # Level 3 -> CALIBRATED_CERTIFIED when forward evidence is insufficient
    rung_3 = assess(
        CapabilityEvidence(
            sport="NFL",
            market_category="MONEYLINE",
            fitted_model_present=True,
            probability_generated=True,
            calibrated_certified=True,
            qualified_publishable=True,
            controlling_specialists=("wow.nfl-game-win-probability-expert",),
            settlement_adapter_ready=True,
            forward_evidence_sufficient=False,
            certification_replay_passed=True,
            verified=True,
        )
    )
    assert rung_3.achieved_milestone == "CALIBRATED_CERTIFIED"
    assert rung_3.probability_publishable is False
    assert "FORWARD_EVIDENCE_INSUFFICIENT" in rung_3.blockers

    # Level 4 -> QUALIFIED_PUBLISHABLE only when every lower rung and gate is proven
    rung_4 = assess(
        CapabilityEvidence(
            sport="NFL",
            market_category="MONEYLINE",
            fitted_model_present=True,
            probability_generated=True,
            calibrated_certified=True,
            qualified_publishable=True,
            controlling_specialists=("wow.nfl-game-win-probability-expert",),
            settlement_adapter_ready=True,
            forward_evidence_sufficient=True,
            certification_replay_passed=True,
            verified=True,
        )
    )
    assert rung_4.achieved_milestone == "QUALIFIED_PUBLISHABLE"
    assert rung_4.probability_publishable is True
    assert rung_4.blockers == ()
    assert rung_4.can_execute is False

    # Verify milestone ladder ordering
    assert MILESTONE_LADDER == (
        "NONE",
        "FITTED_MODEL_PRESENT",
        "PROBABILITY_GENERATED",
        "CALIBRATED_CERTIFIED",
        "QUALIFIED_PUBLISHABLE",
    )


def test_exactly_one_controlling_specialist_enforced() -> None:
    missing = assess(
        CapabilityEvidence(
            sport="NBA",
            market_category="MONEYLINE",
            fitted_model_present=True,
            probability_generated=True,
            controlling_specialists=(),
            verified=True,
        )
    )
    assert missing.achieved_milestone == "FITTED_MODEL_PRESENT"
    assert "CONTROLLING_SPECIALIST_MISSING" in missing.blockers

    multiple = assess(
        CapabilityEvidence(
            sport="NBA",
            market_category="MONEYLINE",
            fitted_model_present=True,
            probability_generated=True,
            controlling_specialists=(
                "wow.nba-game-win-probability-expert",
                "NBA_BACKUP_SPECIALIST_V2",
            ),
            verified=True,
        )
    )
    assert multiple.achieved_milestone == "FITTED_MODEL_PRESENT"
    assert "MULTIPLE_CONTROLLING_SPECIALISTS_FORBIDDEN" in multiple.blockers


@pytest.mark.parametrize("market", ["SPREAD_HANDICAP", "TOTALS"])
@pytest.mark.parametrize(
    "moneyline_specialist",
    [
        "wow.nfl-game-win-probability-expert",
        "NHL_GAME_WIN_PROBABILITY_EXPERT_V1",
        "SOCCER_1X2_WIN_PROBABILITY_EXPERT_V1",
        "TENNIS_MATCH_WIN_PROBABILITY_EXPERT_V1",
        "wow.nba-game-win-probability-expert",
        "custom_moneyline_converter_v1",
    ],
)
def test_cross_market_derivation_forbidden_guard(
    market: str, moneyline_specialist: str
) -> None:
    result = assess(
        CapabilityEvidence(
            sport="NFL",
            market_category=market,  # type: ignore[arg-type]
            fitted_model_present=True,
            probability_generated=True,
            calibrated_certified=True,
            qualified_publishable=True,
            controlling_specialists=(moneyline_specialist,),
            settlement_adapter_ready=True,
            forward_evidence_sufficient=True,
            certification_replay_passed=True,
            verified=True,
        )
    )
    assert result.achieved_milestone == "NONE"
    assert result.controlling_specialist is None
    assert result.probability_publishable is False
    assert "CROSS_MARKET_DERIVATION_FORBIDDEN" in result.blockers
    assert result.can_execute is False


def test_soccer_3way_and_handicap_settlement_requirements() -> None:
    ml = SPORT_MARKET_CONTRACTS[("SOCCER", "MONEYLINE")]
    assert ml.outcome_space == "HOME_DRAW_AWAY_3WAY_1X2"
    assert "SOCCER_3WAY_1X2_NORMALIZATION" in ml.required_capabilities
    assert "PUSH_DRAW_VOID_PRESERVATION" in ml.required_capabilities
    assert "REGULATION_VS_ET_PENALTIES_QUALIFICATION_DISTINCTION" in ml.required_capabilities

    spread = SPORT_MARKET_CONTRACTS[("SOCCER", "SPREAD_HANDICAP")]
    assert "ASIAN_EUROPEAN_HANDICAP_SETTLEMENT" in spread.required_capabilities
    assert "REGULATION_VS_ET_PENALTIES_QUALIFICATION_DISTINCTION" in spread.required_capabilities
    assert spread.cross_market_derivation_allowed is False

    totals = SPORT_MARKET_CONTRACTS[("SOCCER", "TOTALS")]
    assert "REGULATION_VS_ET_PENALTIES_QUALIFICATION_DISTINCTION" in totals.required_capabilities
    assert totals.cross_market_derivation_allowed is False


def test_tennis_surface_and_retirement_requirements() -> None:
    ml = SPORT_MARKET_CONTRACTS[("TENNIS", "MONEYLINE")]
    assert "SURFACE_AWARE_MATCH_WINNER_SPECIALIST" in ml.required_capabilities
    assert "TENNIS_RETIREMENT_SETTLEMENT_RULES" in ml.required_capabilities

    spread = SPORT_MARKET_CONTRACTS[("TENNIS", "SPREAD_HANDICAP")]
    assert "SURFACE_AWARE_GAMES_SETS_HANDICAP_DISTRIBUTION" in spread.required_capabilities
    assert "TENNIS_RETIREMENT_SETTLEMENT_RULES" in spread.required_capabilities
    assert spread.cross_market_derivation_allowed is False

    totals = SPORT_MARKET_CONTRACTS[("TENNIS", "TOTALS")]
    assert "SURFACE_AWARE_GAMES_SETS_TOTALS_DISTRIBUTION" in totals.required_capabilities
    assert "TENNIS_RETIREMENT_SETTLEMENT_RULES" in totals.required_capabilities
    assert totals.cross_market_derivation_allowed is False

    props = SPORT_MARKET_CONTRACTS[("TENNIS", "PLAYER_PROPS")]
    assert "TENNIS_RETIREMENT_SETTLEMENT_RULES" in props.required_settlement_rules


def test_can_execute_always_false_and_rejects_true() -> None:
    assert CAN_EXECUTE is False
    with pytest.raises(ValueError, match="execution authority"):
        assess(
            CapabilityEvidence(
                sport="NFL",
                market_category="MONEYLINE",
                can_execute=True,
            )
        )


def test_default_static_audit_snapshot_is_conservative_and_non_authoritative() -> None:
    assert len(DEFAULT_AUDIT_EVIDENCE_SNAPSHOT) == 28
    matrix = build_capability_matrix(use_static_audit_seed=True)
    assert matrix["static_snapshot_used"] is True
    assert matrix["static_snapshot_is_authority"] is False
    assert matrix["live_evidence_required"] is True
    assert matrix["can_execute"] is False
    for cell in matrix["cells"]:
        assert cell["can_execute"] is False
        assert cell["probability_publishable"] is False
        assert cell["achieved_milestone"] != "QUALIFIED_PUBLISHABLE"
        assert "UNVERIFIED" in cell["blockers"]


def test_static_audit_seed_tracks_dec_2_audit_evidence_not_declared_code() -> None:
    cells = {
        (c["sport"], c["market_category"]): c
        for c in build_capability_matrix(use_static_audit_seed=True)["cells"]
    }
    assert cells[("NFL", "PLAYER_PROPS")]["achieved_milestone"] == "PROBABILITY_GENERATED"
    assert cells[("NBA", "PLAYER_PROPS")]["achieved_milestone"] == "FITTED_MODEL_PRESENT"
    assert cells[("NFL", "SPREAD_HANDICAP")]["achieved_milestone"] == "FITTED_MODEL_PRESENT"
    assert cells[("NCAAF", "SPREAD_HANDICAP")]["achieved_milestone"] == "FITTED_MODEL_PRESENT"
    for market in ("PLAYER_PROPS", "MONEYLINE", "SPREAD_HANDICAP", "TOTALS"):
        assert cells[("TENNIS", market)]["achieved_milestone"] == "NONE"
    assert not any(
        c["achieved_milestone"] in ("CALIBRATED_CERTIFIED", "QUALIFIED_PUBLISHABLE")
        for c in cells.values()
    )


def test_repository_spread_and_totals_registries_never_name_moneyline_specialist() -> None:
    """Scan actual repository spread/totals scorer registrations for cross-market violations."""
    from v17 import (
        nfl_spread_context_challenger,
        nfl_spread_scale_calibrated_challenger,
        nfl_total_points_challenger,
        nfl_total_points_tiebreaker_specialist,
        nhl_total_goals_challenger,
        spread_forward_shadow_leagues,
        spread_margin_challenger,
    )

    assert spread_margin_challenger.MONEYLINE_TO_SPREAD_CONVERSION_ALLOWED is False

    spread_totals_owners: dict[str, str] = {
        "spread_margin_challenger.MODEL_PROGRAM": spread_margin_challenger.MODEL_PROGRAM,
        "nfl_spread_context_challenger.MODEL_PROGRAM": nfl_spread_context_challenger.MODEL_PROGRAM,
        "nfl_spread_scale_calibrated_challenger.MODEL_PROGRAM": nfl_spread_scale_calibrated_challenger.MODEL_PROGRAM,
        "nfl_total_points_challenger.MODEL_PROGRAM": nfl_total_points_challenger.MODEL_PROGRAM,
        "nfl_total_points_tiebreaker_specialist.CONTROLLING_SPECIALIST": nfl_total_points_tiebreaker_specialist.CONTROLLING_SPECIALIST,
        "nhl_total_goals_challenger.MODEL_FAMILY": nhl_total_goals_challenger.MODEL_FAMILY,
    }
    for sport, specialist_id in spread_forward_shadow_leagues.CONTROLLING_SPREAD_SPECIALISTS.items():
        spread_totals_owners[f"spread_forward_shadow_leagues.CONTROLLING_SPREAD_SPECIALISTS[{sport}]"] = specialist_id

    violations = [
        f"{source}={owner}"
        for source, owner in spread_totals_owners.items()
        if is_moneyline_specialist_id(owner)
    ]
    assert violations == [], f"Spread/totals registry names moneyline specialist: {violations}"


def test_build_capability_matrix_rejects_mismatched_observation_key_and_identity() -> None:
    misplaced_sport = CapabilityEvidence(
        sport="NBA",
        market_category="MONEYLINE",
        fitted_model_present=True,
        probability_generated=True,
        calibrated_certified=True,
        qualified_publishable=True,
        controlling_specialists=("wow.nba-game-win-probability-expert",),
        settlement_adapter_ready=True,
        forward_evidence_sufficient=True,
        certification_replay_passed=True,
        verified=True,
    )
    with pytest.raises(ValueError, match="does not match embedded evidence identity"):
        build_capability_matrix(observations={("NFL", "MONEYLINE"): misplaced_sport})

    misplaced_market = CapabilityEvidence(
        sport="NFL",
        market_category="SPREAD_HANDICAP",
        fitted_model_present=True,
        verified=True,
    )
    with pytest.raises(ValueError, match="does not match embedded evidence identity"):
        build_capability_matrix(observations={("NFL", "MONEYLINE"): misplaced_market})

    normalized_match = CapabilityEvidence(
        sport="nfl",
        market_category="moneyline",
        fitted_model_present=True,
        controlling_specialists=("wow.nfl-game-win-probability-expert",),
        verified=True,
    )
    matrix = build_capability_matrix(observations={("nfl", "moneyline"): normalized_match})
    assert matrix["cell_count"] == 28
    cells = {(c["sport"], c["market_category"]): c for c in matrix["cells"]}
    assert cells[("NFL", "MONEYLINE")]["achieved_milestone"] == "FITTED_MODEL_PRESENT"
