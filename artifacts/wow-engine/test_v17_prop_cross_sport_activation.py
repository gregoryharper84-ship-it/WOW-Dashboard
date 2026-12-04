"""Regression coverage for fail-closed cross-sport prop activation plumbing."""
from __future__ import annotations

import pick_request_runtime as runtime
import pick_request_runtime_core as core
import prop_auto_hydration_router


class _ArtifactMissingMarket:
    @staticmethod
    def _prop_route_artifact(_sport, _stat):
        return {
            "ok": False,
            "code": "PROP_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND",
            "probability_publishable": False,
            "can_execute": False,
        }


class _ArtifactLookupFailedMarket:
    @staticmethod
    def _prop_route_artifact(_sport, _stat):
        return {
            "ok": False,
            "code": "PROP_CERTIFIED_MODEL_ARTIFACT_LOOKUP_FAILED",
            "probability_publishable": False,
            "can_execute": False,
        }


def test_wnba_board_aliases_normalize_before_specialist_and_artifact_lookup():
    assert core._canonical_stat("WNBA", "PTS") == "POINTS"
    assert core._canonical_stat("WNBA", "reb") == "REBOUNDS"
    assert core._canonical_stat("WNBA", "ast") == "ASSISTS"
    assert core._canonical_stat("WNBA", "3PM") == "THREE_POINTERS_MADE"
    assert core._canonical_stat("WNBA", "3-pt made") == "THREE_POINTERS_MADE"
    assert core._canonical_stat("WNBA", "PRA") == "PRA"
    assert core._canonical_stat("WNBA", "PTS+REB+AST") == "PRA"
    assert core._canonical_stat("WNBA", "points+rebounds+assists") == "PRA"


def test_cross_sport_aliases_normalize_without_granting_probability_authority():
    assert core._canonical_stat("NBA", "PTS+REB+AST") == "PRA"
    assert core._canonical_stat("NFL", "PASS_YDS") == "PASSING_YARDS"
    assert core._canonical_stat("NCAAF", "RUSH_YDS") == "RUSHING_YARDS"


def test_pick_request_facade_defaults_to_reviewed_sport_aware_hydrator():
    assert runtime.auto_hydrate_prop_evidence is prop_auto_hydration_router.auto_hydrate_prop_evidence


def test_core_route_uses_facade_delegate_without_granting_probability_authority():
    assert core.auto_hydrate_prop_evidence is runtime._auto_hydrate_prop_evidence_delegate
    assert core.PROP_STAT_ALIASES[("WNBA", "PTS")] == "POINTS"
    assert core.PROP_STAT_ALIASES[("WNBA", "3PM")] == "THREE_POINTERS_MADE"
    assert core.PROP_STAT_ALIASES[("WNBA", "PTS+REB+AST")] == "PRA"
    assert core.PROP_STAT_ALIASES[("NFL", "PASS_YDS")] == "PASSING_YARDS"
    assert prop_auto_hydration_router.WNBA_PROVIDER
    assert prop_auto_hydration_router.WNBA_COMPOSITE_PROVIDER


def test_wnba_pra_missing_registry_candidate_is_typed_to_candidate_hold():
    route = runtime._ScoringReceiptMarketApi(_ArtifactMissingMarket())._prop_route_artifact("WNBA", "PRA")
    assert route["ok"] is False
    assert route["code"] == "WNBA_COMPOSITE_CANDIDATE_NOT_PROMOTED"
    assert route["capability_lane_status"] == "CANDIDATE_ONLY"
    assert route["controlling_specialist"] == "wow.wnba-composite-prop-expert"
    assert route["probability_publishable"] is False
    assert route["can_execute"] is False


def test_nba_points_missing_registry_candidate_is_typed_to_candidate_hold():
    route = runtime._ScoringReceiptMarketApi(_ArtifactMissingMarket())._prop_route_artifact("NBA", "POINTS")
    assert route["ok"] is False
    assert route["code"] == "NBA_SCALAR_CANDIDATE_NOT_PROMOTED"
    assert route["capability_lane_status"] == "CANDIDATE_ONLY"
    assert route["controlling_specialist"] == "wow.nba-player-prop-probability-expert"
    assert route["probability_publishable"] is False
    assert route["can_execute"] is False


def test_still_unbuilt_nba_3pm_is_typed_as_build_required():
    route = runtime._ScoringReceiptMarketApi(_ArtifactMissingMarket())._prop_route_artifact("NBA", "THREE_POINTERS_MADE")
    assert route["ok"] is False
    assert route["code"] == "PROP_FITTED_SPECIALIST_BUILD_REQUIRED"
    assert route["capability_lane_status"] == "BUILD_REQUIRED"
    assert route["probability_publishable"] is False
    assert route["can_execute"] is False


def test_truly_unknown_prop_lane_is_typed_as_undeclared():
    route = runtime._ScoringReceiptMarketApi(_ArtifactMissingMarket())._prop_route_artifact("LACROSSE", "GROUND_BALLS")
    assert route["ok"] is False
    assert route["code"] == "PROP_LANE_NOT_DECLARED"
    assert route["capability_lane_status"] == "NOT_DECLARED"
    assert route["probability_publishable"] is False
    assert route["can_execute"] is False


def test_registry_transport_or_lookup_failure_is_never_rewritten_as_capability_absence():
    route = runtime._ScoringReceiptMarketApi(_ArtifactLookupFailedMarket())._prop_route_artifact("WNBA", "PRA")
    assert route["ok"] is False
    assert route["code"] == "PROP_CERTIFIED_MODEL_ARTIFACT_LOOKUP_FAILED"
    assert "capability_lane_status" not in route


def test_player_prefixed_and_board_stat_aliases_normalize_across_all_seven_sports():
    from v17.prop_capability_manifest import (
        BUILD_REQUIRED,
        CANDIDATE_ONLY,
        CERTIFIED_PRODUCTION,
        DECLARED_PROP_LANES,
        SUPPORTED_HOLD_ONLY,
        normalize_prop_stat,
        prop_capability,
        runtime_prop_stat_aliases,
    )

    cases = [
        # WNBA (certified/hold component + candidate composite/fantasy)
        ("WNBA", "PLAYER_POINTS", "POINTS", SUPPORTED_HOLD_ONLY, False),
        ("WNBA", "PLAYER_REBOUNDS", "REBOUNDS", SUPPORTED_HOLD_ONLY, False),
        ("WNBA", "PLAYER_ASSISTS", "ASSISTS", SUPPORTED_HOLD_ONLY, False),
        ("WNBA", "PLAYER_MADE_THREES", "THREE_POINTERS_MADE", SUPPORTED_HOLD_ONLY, False),
        ("WNBA", "MADE_THREES", "THREE_POINTERS_MADE", SUPPORTED_HOLD_ONLY, False),
        ("WNBA", "THREES_MADE", "THREE_POINTERS_MADE", SUPPORTED_HOLD_ONLY, False),
        ("WNBA", "PLAYER_THREE_POINTERS_MADE", "THREE_POINTERS_MADE", SUPPORTED_HOLD_ONLY, False),
        ("WNBA", "PLAYER_PRA", "PRA", CANDIDATE_ONLY, False),
        ("WNBA", "PLAYER_POINTS_REBOUNDS", "POINTS_REBOUNDS", CANDIDATE_ONLY, False),
        ("WNBA", "PLAYER_POINTS_ASSISTS", "POINTS_ASSISTS", CANDIDATE_ONLY, False),
        ("WNBA", "PLAYER_REBOUNDS_ASSISTS", "REBOUNDS_ASSISTS", CANDIDATE_ONLY, False),
        ("WNBA", "PLAYER_FANTASY_SCORE", "FANTASY_SCORE", CANDIDATE_ONLY, False),
        # NBA (candidate scalar + fantasy + build-required)
        ("NBA", "PLAYER_POINTS", "POINTS", CANDIDATE_ONLY, False),
        ("NBA", "PLAYER_REBOUNDS", "REBOUNDS", CANDIDATE_ONLY, False),
        ("NBA", "PLAYER_ASSISTS", "ASSISTS", CANDIDATE_ONLY, False),
        ("NBA", "PLAYER_PRA", "PRA", CANDIDATE_ONLY, False),
        ("NBA", "PLAYER_POINTS_REBOUNDS", "POINTS_REBOUNDS", CANDIDATE_ONLY, False),
        ("NBA", "PLAYER_POINTS_ASSISTS", "POINTS_ASSISTS", CANDIDATE_ONLY, False),
        ("NBA", "PLAYER_REBOUNDS_ASSISTS", "REBOUNDS_ASSISTS", CANDIDATE_ONLY, False),
        ("NBA", "PLAYER_FANTASY_SCORE", "FANTASY_SCORE", CANDIDATE_ONLY, False),
        ("NBA", "PLAYER_MADE_THREES", "THREE_POINTERS_MADE", BUILD_REQUIRED, False),
        ("NBA", "MADE_THREES", "THREE_POINTERS_MADE", BUILD_REQUIRED, False),
        ("NBA", "THREES_MADE", "THREE_POINTERS_MADE", BUILD_REQUIRED, False),
        ("NBA", "PLAYER_THREE_POINTERS_MADE", "THREE_POINTERS_MADE", BUILD_REQUIRED, False),
        ("NBA", "PLAYER_THREE_POINT_ATTEMPTS", "THREE_POINT_ATTEMPTS", BUILD_REQUIRED, False),
        ("NBA", "PLAYER_TURNOVERS", "TURNOVERS", BUILD_REQUIRED, False),
        ("NBA", "PLAYER_PERSONAL_FOULS", "PERSONAL_FOULS", BUILD_REQUIRED, False),
        ("NBA", "PLAYER_FREE_THROW_ATTEMPTS", "FREE_THROW_ATTEMPTS", SUPPORTED_HOLD_ONLY, False),
        ("NBA", "PLAYER_MINUTES", "MINUTES", BUILD_REQUIRED, False),
        # MLB (certified production + hold + candidate fantasy)
        ("MLB", "PLAYER_STRIKEOUTS", "PITCHER_STRIKEOUTS", CERTIFIED_PRODUCTION, True),
        ("MLB", "PLAYER_PITCHER_STRIKEOUTS", "PITCHER_STRIKEOUTS", CERTIFIED_PRODUCTION, True),
        ("MLB", "PLAYER_OUTS", "PITCHING_OUTS", CERTIFIED_PRODUCTION, True),
        ("MLB", "PLAYER_PITCHING_OUTS", "PITCHING_OUTS", CERTIFIED_PRODUCTION, True),
        ("MLB", "PITCHING_OUTS_RECORDED", "PITCHING_OUTS", CERTIFIED_PRODUCTION, True),
        ("MLB", "PLAYER_PITCHING_OUTS_RECORDED", "PITCHING_OUTS", CERTIFIED_PRODUCTION, True),
        ("MLB", "PLAYER_STRIKES_THROWN", "STRIKES_THROWN", CERTIFIED_PRODUCTION, True),
        ("MLB", "PLAYER_BALLS_THROWN", "BALLS_THROWN", CERTIFIED_PRODUCTION, True),
        ("MLB", "PLAYER_PLATE_APPEARANCES", "PLATE_APPEARANCES", CERTIFIED_PRODUCTION, True),
        ("MLB", "PLAYER_1ST_INNING_PITCHES_THROWN", "1ST_INNING_PITCHES_THROWN", SUPPORTED_HOLD_ONLY, False),
        ("MLB", "PLAYER_HITTER_FANTASY_SCORE", "HITTER_FANTASY_SCORE", CANDIDATE_ONLY, False),
        ("MLB", "PLAYER_PITCHER_FANTASY_SCORE", "PITCHER_FANTASY_SCORE", CANDIDATE_ONLY, False),
        # NFL (certified direct + build-required + candidate fantasy)
        ("NFL", "PLAYER_PASSING_YARDS", "PASSING_YARDS", CERTIFIED_PRODUCTION, True),
        ("NFL", "PLAYER_RUSHING_YARDS", "RUSHING_YARDS", CERTIFIED_PRODUCTION, True),
        ("NFL", "PLAYER_RECEIVING_YARDS", "RECEIVING_YARDS", CERTIFIED_PRODUCTION, True),
        ("NFL", "PLAYER_ANYTIME_TD", "ANYTIME_TD", CERTIFIED_PRODUCTION, True),
        ("NFL", "PLAYER_ANYTIME_TOUCHDOWN", "ANYTIME_TD", CERTIFIED_PRODUCTION, True),
        ("NFL", "PLAYER_PASSING_TOUCHDOWNS", "PASSING_TOUCHDOWNS", BUILD_REQUIRED, False),
        ("NFL", "PLAYER_PASS_ATTEMPTS", "PASS_ATTEMPTS", BUILD_REQUIRED, False),
        ("NFL", "PLAYER_COMPLETIONS", "COMPLETIONS", BUILD_REQUIRED, False),
        ("NFL", "PLAYER_RUSH_ATTEMPTS", "RUSH_ATTEMPTS", BUILD_REQUIRED, False),
        ("NFL", "PLAYER_RECEPTIONS", "RECEPTIONS", BUILD_REQUIRED, False),
        ("NFL", "PLAYER_FANTASY_SCORE", "FANTASY_SCORE", CANDIDATE_ONLY, False),
        # NCAAF (build-required)
        ("NCAAF", "PLAYER_RECEIVING_YARDS", "RECEIVING_YARDS", BUILD_REQUIRED, False),
        ("NCAAF", "PLAYER_RUSHING_YARDS", "RUSHING_YARDS", BUILD_REQUIRED, False),
        ("NCAAF", "PLAYER_PASSING_YARDS", "PASSING_YARDS", BUILD_REQUIRED, False),
        ("NCAAF", "PLAYER_PASSING_TOUCHDOWNS", "PASSING_TOUCHDOWNS", BUILD_REQUIRED, False),
        ("NCAAF", "PLAYER_PASS_ATTEMPTS", "PASS_ATTEMPTS", BUILD_REQUIRED, False),
        ("NCAAF", "PLAYER_COMPLETIONS", "COMPLETIONS", BUILD_REQUIRED, False),
        ("NCAAF", "PLAYER_RUSH_ATTEMPTS", "RUSH_ATTEMPTS", BUILD_REQUIRED, False),
        ("NCAAF", "PLAYER_RECEPTIONS", "RECEPTIONS", BUILD_REQUIRED, False),
        # NHL (build-required)
        ("NHL", "PLAYER_ASSISTS", "ASSISTS", BUILD_REQUIRED, False),
        ("NHL", "PLAYER_POINTS", "POINTS", BUILD_REQUIRED, False),
        ("NHL", "PLAYER_GOALS", "GOALS", BUILD_REQUIRED, False),
        ("NHL", "PLAYER_SHOTS_ON_GOAL", "SHOTS_ON_GOAL", BUILD_REQUIRED, False),
        ("NHL", "PLAYER_SAVES", "SAVES", BUILD_REQUIRED, False),
        # SOCCER (build-required)
        ("SOCCER", "PLAYER_SHOTS", "SHOTS", BUILD_REQUIRED, False),
        ("SOCCER", "PLAYER_SHOTS_ON_TARGET", "SHOTS_ON_TARGET", BUILD_REQUIRED, False),
        ("SOCCER", "PLAYER_GOALS", "GOALS", BUILD_REQUIRED, False),
        ("SOCCER", "PLAYER_ASSISTS", "ASSISTS", BUILD_REQUIRED, False),
        ("SOCCER", "PLAYER_SAVES", "SAVES", BUILD_REQUIRED, False),
        ("SOCCER", "PLAYER_PASSES_ATTEMPTED", "PASSES_ATTEMPTED", BUILD_REQUIRED, False),
    ]

    manifest_aliases = runtime_prop_stat_aliases()
    for sport, raw_stat, expected_canonical, expected_lane_status, expected_publishable in cases:
        assert (sport, expected_canonical) in DECLARED_PROP_LANES
        assert normalize_prop_stat(sport, raw_stat) == expected_canonical
        assert core._canonical_stat(sport, raw_stat) == expected_canonical
        assert core.PROP_STAT_ALIASES[(sport, raw_stat)] == expected_canonical
        assert manifest_aliases[(sport, raw_stat)] == expected_canonical
        cap = prop_capability(sport, raw_stat)
        assert cap.stat_type == expected_canonical
        assert cap.lane_status == expected_lane_status
        assert cap.publication_allowed is expected_publishable
        assert cap.can_execute is False

    # Aliases never cross-map distinct stats (3PA != 3PM) and unknown PLAYER_* stays undeclared.
    assert normalize_prop_stat("NBA", "PLAYER_THREE_POINT_ATTEMPTS") == "THREE_POINT_ATTEMPTS"
    assert normalize_prop_stat("NBA", "PLAYER_THREE_POINT_ATTEMPTS") != "THREE_POINTERS_MADE"
    unknown = prop_capability("NBA", "PLAYER_STEALS_PLUS_BLOCKS")
    assert unknown.lane_status == "NOT_DECLARED"
    assert unknown.blocker == "PROP_LANE_NOT_DECLARED"
    assert unknown.publication_allowed is False
    assert unknown.can_execute is False


def test_core_module_loads_manifest_aliases_independently_of_bridge():
    """Direct imports of pick_request_runtime_core must carry all manifest STAT_ALIASES."""
    import subprocess
    import sys

    code = (
        "import pick_request_runtime_core as c; "
        "from v17.prop_capability_manifest import runtime_prop_stat_aliases; "
        "aliases = runtime_prop_stat_aliases(); "
        "missing = [k for k, v in aliases.items() if c.PROP_STAT_ALIASES.get(k) != v]; "
        "assert not missing, f'missing aliases: {missing[:5]}'"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
