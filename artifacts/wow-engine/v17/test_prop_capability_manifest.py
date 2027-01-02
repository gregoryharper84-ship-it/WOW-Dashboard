from v17.team_event_capability_manifest import EXPECTED_TEAM_EVENT_SPORTS
from v17.prop_capability_manifest import (
    BASKETBALL_BLOCKS,
    BASKETBALL_PRA,
    BASKETBALL_STEALS,
    BUILD_REQUIRED,
    CANDIDATE_ONLY,
    CERTIFIED_PRODUCTION,
    FANTASY_SCORE,
    MLB_1IP_STAT_TYPE,
    MLB_EARNED_RUNS,
    MLB_HITS,
    MLB_HITS_ALLOWED,
    MLB_HITS_RUNS_RBI,
    MLB_HITTER_FANTASY_SCORE,
    MLB_PITCHER_FANTASY_SCORE,
    MLB_TOTAL_BASES,
    MLB_TOTAL_PITCHES,
    NBA_FIRST_HALF,
    NBA_FIRST_QUARTER,
    NBA_PLAYER_PROP_EXPERT,
    NFL_TARGETS,
    NHL_BLOCKED_SHOTS,
    NOT_DECLARED,
    SOCCER_CLEARANCES,
    SOCCER_INTERCEPTIONS,
    SOCCER_TACKLES,
    SUPPORTED_HOLD_ONLY,
    WNBA_COMPOSITE_PROP_EXPERT,
    WNBA_PLAYER_PROP_EXPERT,
    declared_prop_lane_manifest,
    normalize_prop_stat,
    prop_capability,
)


def test_certified_mlb_lanes_remain_production_capable():
    for stat in (
        "PITCHER_STRIKEOUTS",
        "PITCHING_OUTS",
        "STRIKES_THROWN",
        "BALLS_THROWN",
        "PLATE_APPEARANCES",
    ):
        lane = prop_capability("MLB", stat)
        assert lane.lane_status == CERTIFIED_PRODUCTION
        assert lane.route_active is True
        assert lane.publication_allowed is True
        assert lane.blocker is None
        assert lane.can_execute is False


def test_mlb_gap_batch_lanes_are_build_required_without_alias_or_publication():
    for stat, blocker in (
        (MLB_HITS, "MLB_HITS_BUILD_REQUIRED"),
        (MLB_TOTAL_PITCHES, "MLB_TOTAL_PITCHES_BUILD_REQUIRED"),
        (MLB_HITS_ALLOWED, "MLB_HITS_ALLOWED_BUILD_REQUIRED"),
    ):
        lane = prop_capability("MLB", stat)
        assert lane.stat_type == stat
        assert lane.lane_status == BUILD_REQUIRED
        assert lane.controlling_specialist is None
        assert lane.route_active is False
        assert lane.publication_allowed is False
        assert lane.blocker == blocker
        assert lane.can_execute is False
    # No alias is invented for the new lanes.
    assert normalize_prop_stat("MLB", "PLAYER_HITS") == "PLAYER_HITS"
    assert prop_capability("MLB", "PLAYER_HITS").lane_status == NOT_DECLARED


def test_mlb_gap_batch_2_lanes_are_build_required_without_alias_or_publication():
    for stat, blocker in (
        (MLB_EARNED_RUNS, "MLB_EARNED_RUNS_BUILD_REQUIRED"),
        (MLB_TOTAL_BASES, "MLB_TOTAL_BASES_BUILD_REQUIRED"),
        (MLB_HITS_RUNS_RBI, "MLB_HITS_RUNS_RBI_BUILD_REQUIRED"),
    ):
        lane = prop_capability("MLB", stat)
        assert lane.stat_type == stat
        assert lane.lane_status == BUILD_REQUIRED
        assert lane.controlling_specialist is None
        assert lane.route_active is False
        assert lane.publication_allowed is False
        assert lane.blocker == blocker
        assert lane.can_execute is False
    # No shorthand, adjacent-stat or composite alias is invented. Only exact
    # case folding may resolve the three new identities.
    for alias in (
        "ER", "PLAYER_EARNED_RUNS", "EARNED_RUNS_ALLOWED",
        "TB", "PLAYER_TOTAL_BASES", "TOTAL_BASES_ALLOWED",
        "HRR", "H+R+RBI", "H_R_RBI", "PLAYER_HITS_RUNS_RBI",
    ):
        assert normalize_prop_stat("MLB", alias) == alias
        assert prop_capability("MLB", alias).lane_status == NOT_DECLARED
    assert prop_capability("MLB", "total_bases").stat_type == MLB_TOTAL_BASES
    assert prop_capability("MLB", "earned_runs").stat_type == MLB_EARNED_RUNS
    # HITS is a different model from TOTAL_BASES.
    assert prop_capability("MLB", MLB_TOTAL_BASES).stat_type != MLB_HITS


def test_basketball_defensive_lanes_are_build_required_without_cross_sport_alias():
    for sport, stat, blocker in (
        ("NBA", BASKETBALL_STEALS, "NBA_STEALS_BUILD_REQUIRED"),
        ("NBA", BASKETBALL_BLOCKS, "NBA_BLOCKS_BUILD_REQUIRED"),
        ("WNBA", BASKETBALL_STEALS, "WNBA_STEALS_BUILD_REQUIRED"),
        ("WNBA", BASKETBALL_BLOCKS, "WNBA_BLOCKS_BUILD_REQUIRED"),
    ):
        lane = prop_capability(sport, stat)
        assert lane.sport == sport
        assert lane.stat_type == stat
        assert lane.lane_status == BUILD_REQUIRED
        assert lane.controlling_specialist is None
        assert lane.route_active is False
        assert lane.publication_allowed is False
        assert lane.blocker == blocker
        assert lane.can_execute is False
    # No shorthand or adjacent-stat alias is invented for the new lanes in
    # either sport; only exact case folding may resolve them.
    for sport in ("NBA", "WNBA"):
        for alias in ("STL", "BLK", "STEAL", "BLOCK", "PLAYER_STEALS", "PLAYER_BLOCKS"):
            assert normalize_prop_stat(sport, alias) == alias
            assert prop_capability(sport, alias).lane_status == NOT_DECLARED
        # The exact words still resolve per sport, not across sports.
        assert prop_capability(sport, BASKETBALL_STEALS).sport == sport
        assert prop_capability(sport, "steals").stat_type == BASKETBALL_STEALS
    # NBA TURNOVERS is a separate declared lane and never resolves to STEALS.
    assert prop_capability("NBA", "TURNOVERS").stat_type == "TURNOVERS"


def test_nba_segment_lanes_are_build_required_without_alias_or_publication():
    for stat, blocker in (
        (NBA_FIRST_QUARTER, "NBA_FIRST_QUARTER_BUILD_REQUIRED"),
        (NBA_FIRST_HALF, "NBA_FIRST_HALF_BUILD_REQUIRED"),
    ):
        lane = prop_capability("NBA", stat)
        assert lane.sport == "NBA"
        assert lane.stat_type == stat
        assert lane.lane_status == BUILD_REQUIRED
        assert lane.controlling_specialist is None
        assert lane.route_active is False
        assert lane.publication_allowed is False
        assert lane.blocker == blocker
        assert lane.can_execute is False
    # Only exact case and separator folding may resolve the segment names.
    assert prop_capability("NBA", "first_quarter").stat_type == NBA_FIRST_QUARTER
    assert prop_capability("NBA", "first quarter").stat_type == NBA_FIRST_QUARTER
    assert prop_capability("NBA", "first-quarter").stat_type == NBA_FIRST_QUARTER
    assert prop_capability("NBA", "first_half").stat_type == NBA_FIRST_HALF
    assert prop_capability("NBA", "first half").stat_type == NBA_FIRST_HALF
    # No shorthand, player prefix or widened segment alias is invented.
    for alias in (
        "1Q", "Q1", "1ST_QUARTER", "PLAYER_FIRST_QUARTER", "FIRST_QUARTER_POINTS",
        "1Q_POINTS", "Q1_POINTS",
        "1H", "H1", "1ST_HALF", "PLAYER_FIRST_HALF", "FIRST_HALF_POINTS",
        "1H_POINTS", "HALF_POINTS",
    ):
        assert normalize_prop_stat("NBA", alias) == alias
        assert prop_capability("NBA", alias).lane_status == NOT_DECLARED
    # WNBA has no declared segment lane; the NBA segment route never leaks.
    for stat in (NBA_FIRST_QUARTER, NBA_FIRST_HALF):
        assert prop_capability("WNBA", stat).lane_status == NOT_DECLARED
    assert prop_capability("WNBA", "first quarter").lane_status == NOT_DECLARED
    assert prop_capability("WNBA", "first_half").lane_status == NOT_DECLARED


def test_nfl_targets_lane_is_build_required_without_alias_or_publication():
    lane = prop_capability("NFL", NFL_TARGETS)
    assert lane.stat_type == NFL_TARGETS
    assert lane.lane_status == BUILD_REQUIRED
    assert lane.controlling_specialist is None
    assert lane.route_active is False
    assert lane.publication_allowed is False
    assert lane.blocker == "NFL_TARGETS_BUILD_REQUIRED"
    assert lane.can_execute is False
    assert prop_capability("NFL", "targets").stat_type == NFL_TARGETS
    # Receptions measure the outcome, not the opportunity. They never resolve
    # to the targets lane, and targets never resolve to receptions.
    assert prop_capability("NFL", "RECEPTIONS").stat_type == "RECEPTIONS"
    for alias in ("TGT", "TRG", "TARGET", "PLAYER_TARGETS", "RECEIVING_TARGETS"):
        assert normalize_prop_stat("NFL", alias) == alias
        assert prop_capability("NFL", alias).lane_status == NOT_DECLARED
    # The NFL lane does not leak to another sport.
    for sport in ("NBA", "NCAAF", "NCAAB"):
        assert prop_capability(sport, NFL_TARGETS).lane_status == NOT_DECLARED


def test_nhl_and_soccer_defensive_lanes_are_build_required_without_alias_or_publication():
    for sport, stat, blocker in (
        ("NHL", NHL_BLOCKED_SHOTS, "NHL_BLOCKED_SHOTS_BUILD_REQUIRED"),
        ("SOCCER", SOCCER_CLEARANCES, "SOCCER_CLEARANCES_BUILD_REQUIRED"),
        ("SOCCER", SOCCER_TACKLES, "SOCCER_TACKLES_BUILD_REQUIRED"),
        ("SOCCER", SOCCER_INTERCEPTIONS, "SOCCER_INTERCEPTIONS_BUILD_REQUIRED"),
    ):
        lane = prop_capability(sport, stat)
        assert lane.sport == sport
        assert lane.stat_type == stat
        assert lane.lane_status == BUILD_REQUIRED
        assert lane.controlling_specialist is None
        assert lane.route_active is False
        assert lane.publication_allowed is False
        assert lane.blocker == blocker
        assert lane.can_execute is False
    # Exact names resolve by case folding only.
    assert prop_capability("NHL", "blocked_shots").stat_type == NHL_BLOCKED_SHOTS
    assert prop_capability("SOCCER", "clearances").stat_type == SOCCER_CLEARANCES
    assert prop_capability("SOCCER", "tackles").stat_type == SOCCER_TACKLES
    assert prop_capability("SOCCER", "interceptions").stat_type == SOCCER_INTERCEPTIONS
    # No shorthand alias is invented for either sport.
    for sport, aliases in (
        ("NHL", ("BS", "BLK", "BLOCKS", "PLAYER_BLOCKED_SHOTS")),
        ("SOCCER", ("CLR", "TKL", "INT", "PLAYER_CLEARANCES", "PLAYER_TACKLES", "PLAYER_INTERCEPTIONS")),
    ):
        for alias in aliases:
            assert normalize_prop_stat(sport, alias) == alias
            assert prop_capability(sport, alias).lane_status == NOT_DECLARED
    # The lanes do not leak across sports.
    assert prop_capability("NBA", NHL_BLOCKED_SHOTS).lane_status == NOT_DECLARED
    assert prop_capability("NFL", SOCCER_TACKLES).lane_status == NOT_DECLARED


def test_mlb_1ip_remains_hold_only_and_exact_line_governed():
    lane = prop_capability("MLB", MLB_1IP_STAT_TYPE)
    assert lane.lane_status == SUPPORTED_HOLD_ONLY
    assert lane.route_active is True
    assert lane.publication_allowed is False
    assert lane.blocker == "MLB_1IP_PUBLICATION_HELD"
    assert lane.can_execute is False


def test_wnba_component_artifacts_are_hold_only_until_publication_ratification():
    for stat in ("POINTS", "REBOUNDS", "ASSISTS", "THREE_POINTERS_MADE"):
        lane = prop_capability("WNBA", stat)
        assert lane.lane_status == SUPPORTED_HOLD_ONLY
        assert lane.controlling_specialist == WNBA_PLAYER_PROP_EXPERT
        assert lane.route_active is True
        assert lane.publication_allowed is False
        assert lane.blocker == "WNBA_PROP_PROSPECTIVE_NOT_PUBLISHABLE"
        assert lane.can_execute is False


def test_wnba_pra_and_composites_are_fitted_candidates_without_fake_authority():
    for stat in ("PRA", "POINTS_REBOUNDS", "POINTS_ASSISTS", "REBOUNDS_ASSISTS"):
        lane = prop_capability("WNBA", stat)
        assert lane.lane_status == CANDIDATE_ONLY
        assert lane.controlling_specialist == WNBA_COMPOSITE_PROP_EXPERT
        assert lane.route_active is False
        assert lane.publication_allowed is False
        assert lane.blocker == "WNBA_COMPOSITE_CANDIDATE_NOT_PROMOTED"
        assert lane.can_execute is False


def test_wnba_pra_aliases_resolve_to_one_exact_governed_identity():
    for raw in ("PRA", "PTS+REB+AST", "POINTS+REBOUNDS+ASSISTS", "POINTS_REBOUNDS_ASSISTS"):
        assert normalize_prop_stat("WNBA", raw) == BASKETBALL_PRA
        lane = prop_capability("WNBA", raw)
        assert lane.stat_type == BASKETBALL_PRA
        assert lane.blocker == "WNBA_COMPOSITE_CANDIDATE_NOT_PROMOTED"


def test_nba_pr_a_scalar_families_are_fitted_candidates_but_three_pointer_model_still_required():
    for stat in (
        "POINTS", "REBOUNDS", "ASSISTS", "PRA",
        "POINTS_REBOUNDS", "POINTS_ASSISTS", "REBOUNDS_ASSISTS",
    ):
        lane = prop_capability("NBA", stat)
        assert lane.lane_status == CANDIDATE_ONLY
        assert lane.controlling_specialist == NBA_PLAYER_PROP_EXPERT
        assert lane.route_active is False
        assert lane.publication_allowed is False
        assert lane.blocker == "NBA_SCALAR_CANDIDATE_NOT_PROMOTED"
        assert lane.can_execute is False
    threes = prop_capability("NBA", "THREE_POINTERS_MADE")
    assert threes.lane_status == BUILD_REQUIRED
    assert threes.blocker == "PROP_FITTED_SPECIALIST_BUILD_REQUIRED"
    assert threes.publication_allowed is False
    assert threes.can_execute is False


def test_fantasy_score_lanes_are_visible_without_granting_authority():
    for sport, stat in (
        ("NFL", FANTASY_SCORE),
        ("NBA", FANTASY_SCORE),
        ("WNBA", FANTASY_SCORE),
        ("MLB", MLB_HITTER_FANTASY_SCORE),
        ("MLB", MLB_PITCHER_FANTASY_SCORE),
    ):
        lane = prop_capability(sport, stat)
        assert lane.lane_status == CANDIDATE_ONLY
        assert lane.route_active is False
        assert lane.publication_allowed is False
        assert lane.blocker == "FANTASY_SCORE_CANDIDATE_NOT_PROMOTED"
        assert lane.can_execute is False


def test_certified_nfl_direct_prop_lanes_are_exact_and_route_specific():
    for stat in ("PASSING_YARDS", "RUSHING_YARDS", "RECEIVING_YARDS", "ANYTIME_TD"):
        lane = prop_capability("NFL", stat)
        assert lane.lane_status == CERTIFIED_PRODUCTION
        assert lane.route_active is True
        assert lane.publication_allowed is True
        assert lane.controlling_specialist == "wow.nfl-player-prop-probability-expert"
        assert lane.blocker is None
        assert lane.can_execute is False


def test_remaining_cross_sport_build_targets_stay_explicitly_fail_closed():
    targets = (
        ("NCAAF", "RUSHING_YARDS"),
        ("NCAAB", "PRA"),
        ("NHL", "POINTS"),
        ("SOCCER", "SHOTS_ON_TARGET"),
        ("TENNIS", "ACES"),
        ("GOLF", "BIRDIES"),
        ("PGA", "BIRDIES"),
        ("CRICKET", "BATTER_RUNS"),
        ("CRICKET", "BOWLER_WICKETS"),
        ("MMA", "SIGNIFICANT_STRIKES"),
        ("BOXING", "PUNCHES_LANDED"),
    )
    for sport, stat in targets:
        lane = prop_capability(sport, stat)
        assert lane.lane_status == BUILD_REQUIRED
        assert lane.publication_allowed is False
        assert lane.blocker == "PROP_FITTED_SPECIALIST_BUILD_REQUIRED"
        assert lane.can_execute is False


def test_truly_unknown_lane_fails_closed_without_guessing():
    lane = prop_capability("LACROSSE", "GROUND_BALLS")
    assert lane.lane_status == NOT_DECLARED
    assert lane.route_active is False
    assert lane.publication_allowed is False
    assert lane.controlling_specialist is None
    assert lane.blocker == "PROP_LANE_NOT_DECLARED"
    assert lane.can_execute is False


def test_manifest_reports_cross_sport_state_without_claiming_universal_model_support():
    manifest = declared_prop_lane_manifest()
    lanes = manifest["lanes"]
    advertised = {(lane["sport"], lane["stat_type"]) for lane in lanes}

    assert ("MLB", "PITCHER_STRIKEOUTS") in advertised
    assert ("MLB", MLB_1IP_STAT_TYPE) in advertised
    assert ("WNBA", "POINTS") in advertised
    assert ("WNBA", BASKETBALL_PRA) in advertised
    assert ("NFL", "PASSING_YARDS") in advertised
    assert ("NFL", "ANYTIME_TD") in advertised
    assert ("NFL", FANTASY_SCORE) in advertised
    assert ("NBA", FANTASY_SCORE) in advertised
    assert ("NBA", "POINTS") in advertised
    assert ("NCAAF", "RUSHING_YARDS") in advertised
    assert ("NCAAB", "PRA") in advertised
    assert ("NHL", "SHOTS_ON_GOAL") in advertised
    assert ("SOCCER", "SHOTS_ON_TARGET") in advertised
    assert ("TENNIS", "ACES") in advertised
    assert ("PGA", "BIRDIES") in advertised
    assert ("CRICKET", "BATTER_RUNS") in advertised
    assert ("CRICKET", "BOWLER_WICKETS") in advertised
    assert ("GOLF", "BIRDIES") not in advertised
    assert ("MMA", "SIGNIFICANT_STRIKES") in advertised
    assert ("BOXING", "PUNCHES_LANDED") in advertised

    assert manifest["manifest_version"] == "WOW_V17_PROP_LANE_MANIFEST_V6"
    assert manifest["numerical_engine_scope"] == "SPORT_AGNOSTIC_BY_CERTIFIED_ADAPTER"
    assert manifest["production_authority_is_route_specific"] is True
    assert manifest["candidate_presence_does_not_grant_probability_authority"] is True
    assert manifest["build_target_presence_does_not_grant_probability_authority"] is True
    assert manifest["legacy_provisional_formulas_grant_v17_authority"] is False
    assert manifest["unsupported_route_fallback_prohibited"] is True
    assert manifest["declared_lane_count"] == len(lanes)
    assert manifest["route_active_lane_count"] == sum(1 for lane in lanes if lane["route_active"])
    assert manifest["publication_allowed_lane_count"] == sum(1 for lane in lanes if lane["publication_allowed"])
    assert manifest["candidate_lane_count"] == sum(1 for lane in lanes if lane["lane_status"] == CANDIDATE_ONLY)
    assert manifest["build_required_lane_count"] == sum(1 for lane in lanes if lane["lane_status"] == BUILD_REQUIRED)
    assert manifest["sports_declared"] == [
        "BOXING", "CRICKET", "MLB", "MMA", "NBA", "NCAAB",
        "NCAAF", "NFL", "NHL", "PGA", "SOCCER", "TENNIS", "WNBA",
    ]
    assert manifest["declaration_is_not_capability"] is True
    assert manifest["adjacent_line_substitution_permitted"] is False
    assert manifest["can_execute"] is False


def test_sport_aliases_resolve_without_changing_authority():
    assert prop_capability("baseball", MLB_1IP_STAT_TYPE).lane_status == SUPPORTED_HOLD_ONLY
    assert prop_capability("womens_nba", "POINTS").lane_status == SUPPORTED_HOLD_ONLY
    assert prop_capability("CFB", "PASS_YDS").lane_status == BUILD_REQUIRED


def test_props_share_all_13_canonical_sports_without_publishing_missing_models():
    manifest = declared_prop_lane_manifest()
    assert set(manifest["sports_declared"]) == set(EXPECTED_TEAM_EVENT_SPORTS)
    assert len(manifest["sports_declared"]) == 13
    assert prop_capability("GOLF", "BIRDIES").sport == "PGA"
    assert prop_capability("PGA", "BIRDIES").lane_status == BUILD_REQUIRED
    assert prop_capability("CRICKET", "BATTER_RUNS").lane_status == BUILD_REQUIRED
    assert prop_capability("T20", "BOWLER_WICKETS").sport == "CRICKET"
    for sport, stat in (("PGA", "BIRDIES"), ("CRICKET", "BATTER_RUNS"),
                        ("CRICKET", "BOWLER_WICKETS")):
        lane = prop_capability(sport, stat)
        assert lane.controlling_specialist is None
        assert lane.route_active is False
        assert lane.publication_allowed is False
        assert lane.can_execute is False
    # LPGA requires independent data/fit/entitlement, never inherits PGA.
    assert prop_capability("LPGA", "BIRDIES").lane_status == NOT_DECLARED

def test_si_niche_aliases_normalize_to_declared_lanes():
    """WOW-SI-20261130: shorthand aliases resolve to exact niche lanes, never 3PM."""
    three_pa = prop_capability("NBA", "3PA")
    assert three_pa.stat_type == "THREE_POINT_ATTEMPTS"
    assert three_pa.lane_status == BUILD_REQUIRED
    assert three_pa.publication_allowed is False
    assert three_pa.stat_type != "THREE_POINTERS_MADE"

    fta = prop_capability("NBA", "FTA")
    assert fta.stat_type == "FREE_THROW_ATTEMPTS"
    assert fta.lane_status == SUPPORTED_HOLD_ONLY
    assert fta.publication_allowed is False

    minutes = prop_capability("NBA", "MIN")
    assert minutes.stat_type == "MINUTES"
    assert minutes.lane_status == BUILD_REQUIRED
    assert minutes.publication_allowed is False

    soccer = prop_capability("SOCCER", "PASSES")
    assert soccer.stat_type == "PASSES_ATTEMPTED"
    assert soccer.publication_allowed is False

    q1 = prop_capability("NFL", "Q1_COMBINED_FG")
    assert q1.stat_type == "Q1_COMBINED_KICKER_FGM"
    assert q1.publication_allowed is False
    assert q1.can_execute is False

