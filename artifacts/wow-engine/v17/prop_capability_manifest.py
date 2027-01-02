"""Machine-readable V17 player-prop lane classification.

Declaration is not capability. Production publication still requires the exact
controlling specialist, a promoted/active fitted artifact, calibration/bounds,
valid current inputs, and terminal governance. Candidate/development/build-required
lanes remain non-publishable until the governed lifecycle promotes them.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

CAN_EXECUTE = False

MLB_STRIKEOUT_EXPERT = "wow.mlb-pitcher-failure-path-expert"
MLB_FIRST_INNING_PITCH_COUNT_EXPERT = "wow.mlb-first-inning-pitch-count-expert"
MLB_PITCHING_OUTS_EXPERT = "wow.mlb-pitcher-outs-workload-expert"
MLB_PITCH_COMPOSITION_EXPERT = "wow.mlb-pitcher-pitch-composition-expert"
MLB_PLATE_APPEARANCES_EXPERT = "wow.mlb-batter-plate-appearances-expert"
WNBA_PLAYER_PROP_EXPERT = "wow.wnba-player-prop-probability-expert"
WNBA_COMPOSITE_PROP_EXPERT = "wow.wnba-composite-prop-expert"
NBA_PLAYER_PROP_EXPERT = "wow.nba-player-prop-probability-expert"
NFL_PLAYER_PROP_EXPERT = "wow.nfl-player-prop-probability-expert"
NFL_FANTASY_SCORE_EXPERT = "wow.nfl-dfs-fantasy-score-expert"
NBA_FANTASY_SCORE_EXPERT = "wow.nba-dfs-fantasy-score-expert"
WNBA_FANTASY_SCORE_EXPERT = "wow.wnba-dfs-fantasy-score-expert"
MLB_HITTER_FANTASY_SCORE_EXPERT = "wow.mlb-hitter-fantasy-score-expert"
MLB_PITCHER_FANTASY_SCORE_EXPERT = "wow.mlb-pitcher-fantasy-score-expert"

CERTIFIED_PRODUCTION = "CERTIFIED_PRODUCTION"
SUPPORTED_HOLD_ONLY = "SUPPORTED_HOLD_ONLY"
CANDIDATE_ONLY = "CANDIDATE_ONLY"
BUILD_REQUIRED = "BUILD_REQUIRED"
TEST_ONLY = "TEST_ONLY"
NOT_DECLARED = "NOT_DECLARED"

PUBLICATION_ALLOWED_LANES = frozenset({CERTIFIED_PRODUCTION})
EXACT_CERTIFIED_LINES_ONLY = "EXACT_CERTIFIED_LINES_ONLY_REJECT_OOD"
CONTINUOUS_LINE_SUPPORT = "CONTINUOUS_LINE_SUPPORT"

MLB_PITCHER_STRIKEOUTS = "PITCHER_STRIKEOUTS"
MLB_1IP_STAT_TYPE = "1ST_INNING_PITCHES_THROWN"
MLB_PITCHING_OUTS = "PITCHING_OUTS"
MLB_STRIKES_THROWN = "STRIKES_THROWN"
MLB_BALLS_THROWN = "BALLS_THROWN"
MLB_PLATE_APPEARANCES = "PLATE_APPEARANCES"
MLB_HITS = "HITS"
MLB_TOTAL_PITCHES = "TOTAL_PITCHES"
MLB_HITS_ALLOWED = "HITS_ALLOWED"
MLB_EARNED_RUNS = "EARNED_RUNS"
MLB_TOTAL_BASES = "TOTAL_BASES"
MLB_HITS_RUNS_RBI = "HITS_RUNS_RBI"
WNBA_POINTS = "POINTS"
WNBA_REBOUNDS = "REBOUNDS"
WNBA_ASSISTS = "ASSISTS"
WNBA_THREES_MADE = "THREE_POINTERS_MADE"
BASKETBALL_PRA = "PRA"
BASKETBALL_STEALS = "STEALS"
BASKETBALL_BLOCKS = "BLOCKS"
NBA_FIRST_QUARTER = "FIRST_QUARTER"
NBA_FIRST_HALF = "FIRST_HALF"
BASKETBALL_POINTS_REBOUNDS = "POINTS_REBOUNDS"
BASKETBALL_POINTS_ASSISTS = "POINTS_ASSISTS"
BASKETBALL_REBOUNDS_ASSISTS = "REBOUNDS_ASSISTS"
NFL_TARGETS = "TARGETS"
NHL_BLOCKED_SHOTS = "BLOCKED_SHOTS"
SOCCER_CLEARANCES = "CLEARANCES"
SOCCER_TACKLES = "TACKLES"
SOCCER_INTERCEPTIONS = "INTERCEPTIONS"
NFL_PASSING_YARDS = "PASSING_YARDS"
NFL_RUSHING_YARDS = "RUSHING_YARDS"
NFL_RECEIVING_YARDS = "RECEIVING_YARDS"
NFL_ANYTIME_TD = "ANYTIME_TD"
FANTASY_SCORE = "FANTASY_SCORE"
MLB_HITTER_FANTASY_SCORE = "HITTER_FANTASY_SCORE"
MLB_PITCHER_FANTASY_SCORE = "PITCHER_FANTASY_SCORE"


@dataclass(frozen=True)
class PropCapability:
    sport: str
    stat_type: str
    lane_status: str
    controlling_specialist: str | None
    route_active: bool
    declared_skill_status: str | None
    exact_line_support_policy: str | None
    certified_line_support_source: str | None
    publication_allowed: bool
    blocker: str | None
    notes: str | None = None
    can_execute: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "sport": self.sport,
            "stat_type": self.stat_type,
            "lane_status": self.lane_status,
            "controlling_specialist": self.controlling_specialist,
            "route_active": self.route_active,
            "declared_skill_status": self.declared_skill_status,
            "exact_line_support_policy": self.exact_line_support_policy,
            "certified_line_support_source": self.certified_line_support_source,
            "publication_allowed": self.publication_allowed,
            "blocker": self.blocker,
            "notes": self.notes,
            "can_execute": False,
        }


def _certified(sport: str, stat_type: str, specialist: str, notes: str) -> PropCapability:
    return PropCapability(
        sport=sport,
        stat_type=stat_type,
        lane_status=CERTIFIED_PRODUCTION,
        controlling_specialist=specialist,
        route_active=True,
        declared_skill_status="PRODUCTION",
        exact_line_support_policy=CONTINUOUS_LINE_SUPPORT,
        certified_line_support_source="wow_prop_fitted_model_artifacts",
        publication_allowed=True,
        blocker=None,
        notes=notes,
    )


def _certified_mlb(stat_type: str, specialist: str, *, notes: str | None = None) -> PropCapability:
    row = _certified(
        "MLB",
        stat_type,
        specialist,
        notes or "Exact route still requires runtime artifact/input/calibration gates.",
    )
    return PropCapability(
        **{**row.as_dict(), "certified_line_support_source": "wow_prop_certified_model_artifact"}
    )


def _wnba_component_hold(stat_type: str) -> PropCapability:
    return PropCapability(
        sport="WNBA",
        stat_type=stat_type,
        lane_status=SUPPORTED_HOLD_ONLY,
        controlling_specialist=WNBA_PLAYER_PROP_EXPERT,
        route_active=True,
        declared_skill_status="PROSPECTIVE_CERTIFIED",
        exact_line_support_policy=CONTINUOUS_LINE_SUPPORT,
        certified_line_support_source="wow_prop_fitted_model_artifacts",
        publication_allowed=False,
        blocker="WNBA_PROP_PROSPECTIVE_NOT_PUBLISHABLE",
        notes=(
            "A promoted/active prospective WNBA component artifact exists, but the governed "
            "artifact registry still marks probability_publishable=false pending forward calibration."
        ),
    )


def _wnba_composite_candidate(stat_type: str) -> PropCapability:
    return PropCapability(
        sport="WNBA",
        stat_type=stat_type,
        lane_status=CANDIDATE_ONLY,
        controlling_specialist=WNBA_COMPOSITE_PROP_EXPERT,
        route_active=False,
        declared_skill_status="RESEARCH_ONLY_FORWARD_TEST",
        exact_line_support_policy=CONTINUOUS_LINE_SUPPORT,
        certified_line_support_source="wow_prop_fitted_model_artifacts",
        publication_allowed=False,
        blocker="WNBA_COMPOSITE_CANDIDATE_NOT_PROMOTED",
        notes=(
            "Joint P/R/A fitted-candidate infrastructure and candidate registration exist. Exact-line calibration, "
            "settled forward certification, governed promotion, production registration, and Action-canary proof remain required."
        ),
    )


def _nba_scalar_candidate(stat_type: str) -> PropCapability:
    return PropCapability(
        sport="NBA",
        stat_type=stat_type,
        lane_status=CANDIDATE_ONLY,
        controlling_specialist=NBA_PLAYER_PROP_EXPERT,
        route_active=False,
        declared_skill_status="RESEARCH_ONLY_FORWARD_TEST",
        exact_line_support_policy=CONTINUOUS_LINE_SUPPORT,
        certified_line_support_source="wow_prop_fitted_model_artifacts",
        publication_allowed=False,
        blocker="NBA_SCALAR_CANDIDATE_NOT_PROMOTED",
        notes=(
            "Exact-route candidate derived from the fitted NBA joint component residual artifact. It preserves P/R/A "
            "dependence and is research-only until exact-line calibration, settlement, certification and production registration pass."
        ),
    )


def _fantasy_candidate(sport: str, stat_type: str, specialist: str, *, source: str) -> PropCapability:
    return PropCapability(
        sport=sport,
        stat_type=stat_type,
        lane_status=CANDIDATE_ONLY,
        controlling_specialist=specialist,
        route_active=False,
        declared_skill_status="CANDIDATE",
        exact_line_support_policy=CONTINUOUS_LINE_SUPPORT,
        certified_line_support_source=source,
        publication_allowed=False,
        blocker="FANTASY_SCORE_CANDIDATE_NOT_PROMOTED",
        notes=(
            "Fitted candidate stage only: chronological split, joint residual simulation, 50k standard "
            "simulation floor, exact scoring profile, and failure-regime support exist."
        ),
    )


def _build_required(sport: str, stat_type: str, *, blocker: str = "PROP_FITTED_SPECIALIST_BUILD_REQUIRED", notes: str | None = None) -> PropCapability:
    return PropCapability(
        sport=sport,
        stat_type=stat_type,
        lane_status=BUILD_REQUIRED,
        controlling_specialist=None,
        route_active=False,
        declared_skill_status="MODEL_BUILD_REQUIRED",
        exact_line_support_policy=CONTINUOUS_LINE_SUPPORT,
        certified_line_support_source="wow_prop_fitted_model_artifacts",
        publication_allowed=False,
        blocker=blocker,
        notes=notes or (
            "This stat family is in the V17 cross-sport inventory but has no route-specific governed "
            "fitted specialist artifact/calibrator registered in production."
        ),
    )


DECLARED_PROP_LANES: dict[tuple[str, str], PropCapability] = {
    ("MLB", MLB_PITCHER_STRIKEOUTS): _certified_mlb(MLB_PITCHER_STRIKEOUTS, MLB_STRIKEOUT_EXPERT, notes="Certified failure-path negative-binomial pitcher strikeout route."),
    ("MLB", MLB_PITCHING_OUTS): _certified_mlb(MLB_PITCHING_OUTS, MLB_PITCHING_OUTS_EXPERT, notes="Certified pitcher workload/outs route."),
    ("MLB", MLB_STRIKES_THROWN): _certified_mlb(MLB_STRIKES_THROWN, MLB_PITCH_COMPOSITION_EXPERT, notes="Certified pitcher pitch-composition strikes-thrown route."),
    ("MLB", MLB_BALLS_THROWN): _certified_mlb(MLB_BALLS_THROWN, MLB_PITCH_COMPOSITION_EXPERT, notes="Certified pitcher pitch-composition balls-thrown route."),
    # MLB gap batch 1: exact route names only. No stat alias, no adjacent-line
    # substitution, and no publication until each exact fitted specialist,
    # calibrator and production registry row exist.
    ("MLB", MLB_HITS): _build_required(
        "MLB",
        MLB_HITS,
        blocker="MLB_HITS_BUILD_REQUIRED",
        notes="Exact batter hits route; TOTAL_BASES and HITS_RUNS_RBI are separate models and cannot substitute.",
    ),
    ("MLB", MLB_TOTAL_PITCHES): _build_required(
        "MLB",
        MLB_TOTAL_PITCHES,
        blocker="MLB_TOTAL_PITCHES_BUILD_REQUIRED",
        notes="Exact total pitches equals balls thrown plus strikes thrown; the joint count model and push rule are required.",
    ),
    ("MLB", MLB_HITS_ALLOWED): _build_required(
        "MLB",
        MLB_HITS_ALLOWED,
        blocker="MLB_HITS_ALLOWED_BUILD_REQUIRED",
        notes="Exact pitcher hits-allowed route; PITCHING_OUTS and PITCHER_STRIKEOUTS never certify it.",
    ),
    # MLB gap batch 2: exact route names only. A composite total is one joint
    # model, never the sum of separate component models, and no adjacent stat
    # may substitute for these identities.
    ("MLB", MLB_EARNED_RUNS): _build_required(
        "MLB",
        MLB_EARNED_RUNS,
        blocker="MLB_EARNED_RUNS_BUILD_REQUIRED",
        notes=(
            "Exact pitcher earned-runs route; HITS_ALLOWED, PITCHING_OUTS, PITCHER_STRIKEOUTS "
            "and team runs never certify it. The earned/unearned split and the official-scorer "
            "decision are required model inputs."
        ),
    ),
    ("MLB", MLB_TOTAL_BASES): _build_required(
        "MLB",
        MLB_TOTAL_BASES,
        blocker="MLB_TOTAL_BASES_BUILD_REQUIRED",
        notes=(
            "Exact batter total-bases route; HITS is a separate model and cannot be scaled "
            "into total bases because singles, doubles, triples and home runs weigh 1/2/3/4."
        ),
    ),
    ("MLB", MLB_HITS_RUNS_RBI): _build_required(
        "MLB",
        MLB_HITS_RUNS_RBI,
        blocker="MLB_HITS_RUNS_RBI_BUILD_REQUIRED",
        notes=(
            "Exact combined hits+runs+RBI route; one joint model is required because the three "
            "outcomes are dependent. Summed independent marginals are not a valid probability. "
            "HITS and TOTAL_BASES never certify it."
        ),
    ),
    ("MLB", MLB_PLATE_APPEARANCES): _certified_mlb(MLB_PLATE_APPEARANCES, MLB_PLATE_APPEARANCES_EXPERT, notes="Certified batter plate-appearances route."),
    ("MLB", MLB_1IP_STAT_TYPE): PropCapability(
        sport="MLB", stat_type=MLB_1IP_STAT_TYPE, lane_status=SUPPORTED_HOLD_ONLY,
        controlling_specialist=MLB_FIRST_INNING_PITCH_COUNT_EXPERT, route_active=True,
        declared_skill_status=TEST_ONLY, exact_line_support_policy=EXACT_CERTIFIED_LINES_ONLY,
        certified_line_support_source="wow_prop_fitted_model_artifacts.validation_metrics.validated_lines",
        publication_allowed=False, blocker="MLB_1IP_PUBLICATION_HELD",
        notes="Exact fitted 1IP artifact is registry-ready but remains hold-only; unsupported lines REJECT_OOD.",
    ),
    ("WNBA", WNBA_POINTS): _wnba_component_hold(WNBA_POINTS),
    ("WNBA", WNBA_REBOUNDS): _wnba_component_hold(WNBA_REBOUNDS),
    ("WNBA", WNBA_ASSISTS): _wnba_component_hold(WNBA_ASSISTS),
    ("WNBA", WNBA_THREES_MADE): _wnba_component_hold(WNBA_THREES_MADE),
    ("WNBA", BASKETBALL_PRA): _wnba_composite_candidate(BASKETBALL_PRA),
    ("WNBA", BASKETBALL_POINTS_REBOUNDS): _wnba_composite_candidate(BASKETBALL_POINTS_REBOUNDS),
    ("WNBA", BASKETBALL_POINTS_ASSISTS): _wnba_composite_candidate(BASKETBALL_POINTS_ASSISTS),
    ("WNBA", BASKETBALL_REBOUNDS_ASSISTS): _wnba_composite_candidate(BASKETBALL_REBOUNDS_ASSISTS),

    # NBA fitted P/R/A research candidates. 3PM remains BUILD_REQUIRED because the
    # existing joint Fantasy artifact does not contain a three-pointer component.
    ("NBA", "POINTS"): _nba_scalar_candidate("POINTS"),
    ("NBA", "REBOUNDS"): _nba_scalar_candidate("REBOUNDS"),
    ("NBA", "ASSISTS"): _nba_scalar_candidate("ASSISTS"),
    ("NBA", BASKETBALL_PRA): _nba_scalar_candidate(BASKETBALL_PRA),
    ("NBA", BASKETBALL_POINTS_REBOUNDS): _nba_scalar_candidate(BASKETBALL_POINTS_REBOUNDS),
    ("NBA", BASKETBALL_POINTS_ASSISTS): _nba_scalar_candidate(BASKETBALL_POINTS_ASSISTS),
    ("NBA", BASKETBALL_REBOUNDS_ASSISTS): _nba_scalar_candidate(BASKETBALL_REBOUNDS_ASSISTS),

    # Basketball defensive counting lanes. Each sport keeps its own exact route
    # identity; an NBA lane never certifies the WNBA lane, and no aggregate or
    # adjacent stat (for example TURNOVERS) may substitute for STEALS.
    ("NBA", BASKETBALL_STEALS): _build_required(
        "NBA",
        BASKETBALL_STEALS,
        blocker="NBA_STEALS_BUILD_REQUIRED",
        notes="Exact NBA steals route; any candidate still passes the existing NBA candidate promotion gate.",
    ),
    ("NBA", BASKETBALL_BLOCKS): _build_required(
        "NBA",
        BASKETBALL_BLOCKS,
        blocker="NBA_BLOCKS_BUILD_REQUIRED",
        notes="Exact NBA blocks route; any candidate still passes the existing NBA candidate promotion gate.",
    ),
    ("WNBA", BASKETBALL_STEALS): _build_required(
        "WNBA",
        BASKETBALL_STEALS,
        blocker="WNBA_STEALS_BUILD_REQUIRED",
        notes="Exact WNBA steals route; publication stays behind the existing WNBA forward calibration gate.",
    ),
    ("WNBA", BASKETBALL_BLOCKS): _build_required(
        "WNBA",
        BASKETBALL_BLOCKS,
        blocker="WNBA_BLOCKS_BUILD_REQUIRED",
        notes="Exact WNBA blocks route; publication stays behind the existing WNBA forward calibration gate.",
    ),

    # NBA segment lanes. The bare family name means points in that segment only.
    # First-quarter rebounds, assists, threes and PRA are different lanes. The
    # first-half model is not twice the first-quarter model; neither certifies
    # the other.
    ("NBA", NBA_FIRST_QUARTER): _build_required(
        "NBA",
        NBA_FIRST_QUARTER,
        blocker="NBA_FIRST_QUARTER_BUILD_REQUIRED",
        notes="Exact NBA first-quarter points route; no segment alias and no full-game model may certify it.",
    ),
    ("NBA", NBA_FIRST_HALF): _build_required(
        "NBA",
        NBA_FIRST_HALF,
        blocker="NBA_FIRST_HALF_BUILD_REQUIRED",
        notes="Exact NBA first-half points route; the first-quarter model never certifies the half.",
    ),

    # NFL direct-prop production routes from the governed NFL build.
    ("NFL", NFL_PASSING_YARDS): _certified("NFL", NFL_PASSING_YARDS, NFL_PLAYER_PROP_EXPERT, "Validated rolling fitted NFL passing-yards route; runtime artifact/input/calibration gates remain mandatory."),
    ("NFL", NFL_RUSHING_YARDS): _certified("NFL", NFL_RUSHING_YARDS, NFL_PLAYER_PROP_EXPERT, "Validated rolling fitted NFL rushing-yards route; runtime artifact/input/calibration gates remain mandatory."),
    ("NFL", NFL_RECEIVING_YARDS): _certified("NFL", NFL_RECEIVING_YARDS, NFL_PLAYER_PROP_EXPERT, "Validated rolling fitted NFL receiving-yards route; runtime artifact/input/calibration gates remain mandatory."),
    ("NFL", NFL_ANYTIME_TD): _certified("NFL", NFL_ANYTIME_TD, NFL_PLAYER_PROP_EXPERT, "Validated fitted NFL anytime-TD Bernoulli route; runtime artifact/input/calibration gates remain mandatory."),
    # NFL targets are a distinct opportunity lane. Receptions measure the
    # outcome; targets measure the opportunity. Neither model certifies the other.
    ("NFL", NFL_TARGETS): _build_required(
        "NFL",
        NFL_TARGETS,
        blocker="NFL_TARGETS_BUILD_REQUIRED",
        notes="Exact NFL targets route; a receptions model never certifies targets.",
    ),

    # Defensive counting lanes for hockey and soccer. Each is a distinct exact
    # stat. NHL blocked shots is not an NBA block; soccer clearances, tackles
    # and interceptions are separate models and none substitutes for another.
    ("NHL", NHL_BLOCKED_SHOTS): _build_required(
        "NHL",
        NHL_BLOCKED_SHOTS,
        blocker="NHL_BLOCKED_SHOTS_BUILD_REQUIRED",
        notes="Exact NHL player blocked-shots route; never substitute shots on goal or goals.",
    ),
    ("SOCCER", SOCCER_CLEARANCES): _build_required(
        "SOCCER",
        SOCCER_CLEARANCES,
        blocker="SOCCER_CLEARANCES_BUILD_REQUIRED",
        notes="Exact soccer clearances route; a tackles model never certifies clearances.",
    ),
    ("SOCCER", SOCCER_TACKLES): _build_required(
        "SOCCER",
        SOCCER_TACKLES,
        blocker="SOCCER_TACKLES_BUILD_REQUIRED",
        notes="Exact soccer tackles route; interceptions are a separate lane.",
    ),
    ("SOCCER", SOCCER_INTERCEPTIONS): _build_required(
        "SOCCER",
        SOCCER_INTERCEPTIONS,
        blocker="SOCCER_INTERCEPTIONS_BUILD_REQUIRED",
        notes="Exact soccer interceptions route; a tackles model never certifies interceptions.",
    ),

    # Fitted research candidates: explicit, nonpublishable until exact-route lifecycle graduation.
    ("NFL", FANTASY_SCORE): _fantasy_candidate("NFL", FANTASY_SCORE, NFL_FANTASY_SCORE_EXPERT, source="services/nfl_dfs_fitted_simulator.py"),
    ("NBA", FANTASY_SCORE): _fantasy_candidate("NBA", FANTASY_SCORE, NBA_FANTASY_SCORE_EXPERT, source="services/fantasy_score_fitted_candidates.py"),
    ("WNBA", FANTASY_SCORE): _fantasy_candidate("WNBA", FANTASY_SCORE, WNBA_FANTASY_SCORE_EXPERT, source="services/fantasy_score_fitted_candidates.py"),
    ("MLB", MLB_HITTER_FANTASY_SCORE): _fantasy_candidate("MLB", MLB_HITTER_FANTASY_SCORE, MLB_HITTER_FANTASY_SCORE_EXPERT, source="services/fantasy_score_fitted_candidates.py"),
    ("MLB", MLB_PITCHER_FANTASY_SCORE): _fantasy_candidate("MLB", MLB_PITCHER_FANTASY_SCORE, MLB_PITCHER_FANTASY_SCORE_EXPERT, source="services/fantasy_score_fitted_candidates.py"),

    # WOW-SI-20261130 niche challenger declarations (BUILD_REQUIRED / held).
    # Not certified, not publishable, not four bettor-specific models.
    ("NBA", "THREE_POINT_ATTEMPTS"): _build_required(
        "NBA",
        "THREE_POINT_ATTEMPTS",
        blocker="B05_SPECIALIZED_NBA_MARKET_UNBUILT",
        notes="Exact 3PA route; never substitute THREE_POINTERS_MADE (3PM).",
    ),
    ("NBA", "TURNOVERS"): _build_required(
        "NBA",
        "TURNOVERS",
        blocker="B05_SPECIALIZED_NBA_MARKET_UNBUILT",
        notes="Both directions required; reuse existing turnover research candidates.",
    ),
    ("NBA", "PERSONAL_FOULS"): _build_required(
        "NBA",
        "PERSONAL_FOULS",
        blocker="B05_SPECIALIZED_NBA_MARKET_UNBUILT",
        notes="Exact personal-fouls route; both directions.",
    ),
    ("NBA", "FREE_THROW_ATTEMPTS"): PropCapability(
        sport="NBA",
        stat_type="FREE_THROW_ATTEMPTS",
        lane_status=SUPPORTED_HOLD_ONLY,
        controlling_specialist=None,
        route_active=False,
        declared_skill_status="MODEL_BUILD_REQUIRED",
        exact_line_support_policy=CONTINUOUS_LINE_SUPPORT,
        certified_line_support_source="wow_prop_fitted_model_artifacts",
        publication_allowed=False,
        blocker="B05_FTA_HOLD_FAILED_GATE",
        notes="FTA remains held until chronological gate is earned; do not promote from pseudo-line Brier.",
    ),
    ("NBA", "MINUTES"): _build_required(
        "NBA",
        "MINUTES",
        blocker="B05_SPECIALIZED_NBA_MARKET_UNBUILT",
        notes=(
            "DAFT minutes research lane. Reuse incumbent NBA REBOUNDS/ASSISTS scalar candidates for "
            "those markets; minutes remains BUILD_REQUIRED until player-minutes corpus + fit exist."
        ),
    ),
    ("SOCCER", "PASSES_ATTEMPTED"): _build_required(
        "SOCCER",
        "PASSES_ATTEMPTED",
        blocker="B06_SOCCER_PASSES_RIGHTS_AND_FIT_OUTSTANDING",
        notes="Requires rights-cleared XI/minutes/possession; Open Matchday not production-authorized.",
    ),
    ("NFL", "Q1_COMBINED_KICKER_FGM"): _build_required(
        "NFL",
        "Q1_COMBINED_KICKER_FGM",
        blocker="B07_NFL_Q1_COMBINED_KICKER_UNBUILT",
        notes="Exact two-kicker first-quarter FGM > 0.5; never substitute full-game/single-player model.",
    ),
}


_CROSS_SPORT_BUILD_TARGETS: dict[str, tuple[str, ...]] = {
    "NBA": ("POINTS", "REBOUNDS", "ASSISTS", "THREE_POINTERS_MADE", BASKETBALL_PRA, BASKETBALL_POINTS_REBOUNDS, BASKETBALL_POINTS_ASSISTS, BASKETBALL_REBOUNDS_ASSISTS),
    "NFL": ("PASSING_YARDS", "PASSING_TOUCHDOWNS", "PASS_ATTEMPTS", "COMPLETIONS", "RUSHING_YARDS", "RUSH_ATTEMPTS", "RECEIVING_YARDS", "RECEPTIONS"),
    "NCAAF": ("PASSING_YARDS", "PASSING_TOUCHDOWNS", "PASS_ATTEMPTS", "COMPLETIONS", "RUSHING_YARDS", "RUSH_ATTEMPTS", "RECEIVING_YARDS", "RECEPTIONS"),
    "NCAAB": ("POINTS", "REBOUNDS", "ASSISTS", "THREE_POINTERS_MADE", BASKETBALL_PRA),
    "NHL": ("GOALS", "ASSISTS", "POINTS", "SHOTS_ON_GOAL", "SAVES"),
    "SOCCER": ("SHOTS", "SHOTS_ON_TARGET", "GOALS", "ASSISTS", "SAVES", "PASSES_ATTEMPTED"),
    "TENNIS": ("ACES", "DOUBLE_FAULTS", "GAMES_WON", "SETS_WON"),
    "PGA": ("BIRDIES", "ROUND_SCORE", "GREENS_IN_REGULATION"),
    "MMA": ("SIGNIFICANT_STRIKES", "TAKEDOWNS", "FIGHT_TIME"),
    "BOXING": ("PUNCHES_LANDED", "FIGHT_TIME"),
    # Cricket T20 is an unbuilt, explicitly held sport—not a missing route.
    "CRICKET": ("BATTER_RUNS", "BOWLER_WICKETS"),
}

for _sport, _stats in _CROSS_SPORT_BUILD_TARGETS.items():
    for _stat in _stats:
        if (_sport, _stat) == ("NHL", "SHOTS_ON_GOAL"):
            DECLARED_PROP_LANES.setdefault(
                (_sport, _stat),
                _build_required(
                    _sport,
                    _stat,
                    blocker="NHL_SOG_REAL_MULTI_SEASON_CORPUS_REQUIRED",
                    notes=(
                        "NHL SOG identity, ingestion, leakage-safe hydration, feature hardening, challenger fitting, "
                        "ablation and OOS-validation pipeline exist, but Phase 3 produced NO_PHASE4_CANDIDATE because "
                        "a real multi-season training corpus is not yet available."
                    ),
                ),
            )
        else:
            DECLARED_PROP_LANES.setdefault((_sport, _stat), _build_required(_sport, _stat))


SPORT_ALIASES = {
    "BASEBALL": "MLB", "BASEBALL_MLB": "MLB", "MAJOR LEAGUE BASEBALL": "MLB", "MAJOR_LEAGUE_BASEBALL": "MLB",
    "WOMENS_NBA": "WNBA", "WOMEN'S NBA": "WNBA", "WOMEN'S BASKETBALL": "WNBA",
    "COLLEGE FOOTBALL": "NCAAF", "CFB": "NCAAF", "COLLEGE BASKETBALL": "NCAAB", "CBB": "NCAAB",
    "ATP": "TENNIS", "WTA": "TENNIS", "UFC": "MMA", "MLS": "SOCCER", "EPL": "SOCCER",
    "GOLF": "PGA", "PGA_TOUR": "PGA", "T20": "CRICKET", "T20_CRICKET": "CRICKET",
}

STAT_ALIASES: dict[tuple[str, str], str] = {
    ("MLB", "PLAYER_STRIKEOUTS"): MLB_PITCHER_STRIKEOUTS,
    ("MLB", "PLAYER_PITCHER_STRIKEOUTS"): MLB_PITCHER_STRIKEOUTS,
    ("MLB", "PLAYER_OUTS"): MLB_PITCHING_OUTS,
    ("MLB", "PLAYER_PITCHING_OUTS"): MLB_PITCHING_OUTS,
    ("MLB", "PITCHING_OUTS_RECORDED"): MLB_PITCHING_OUTS,
    ("MLB", "PLAYER_PITCHING_OUTS_RECORDED"): MLB_PITCHING_OUTS,
    ("MLB", "PLAYER_STRIKES_THROWN"): MLB_STRIKES_THROWN,
    ("MLB", "PLAYER_BALLS_THROWN"): MLB_BALLS_THROWN,
    ("MLB", "PLAYER_PLATE_APPEARANCES"): MLB_PLATE_APPEARANCES,
    ("MLB", "PLAYER_1ST_INNING_PITCHES_THROWN"): MLB_1IP_STAT_TYPE,
    ("MLB", "PLAYER_HITTER_FANTASY_SCORE"): MLB_HITTER_FANTASY_SCORE,
    ("MLB", "PLAYER_PITCHER_FANTASY_SCORE"): MLB_PITCHER_FANTASY_SCORE,
    ("WNBA", "PTS"): WNBA_POINTS, ("WNBA", "POINT"): WNBA_POINTS,
    ("WNBA", "PLAYER_POINTS"): WNBA_POINTS,
    ("WNBA", "REB"): WNBA_REBOUNDS, ("WNBA", "REBOUND"): WNBA_REBOUNDS,
    ("WNBA", "PLAYER_REBOUNDS"): WNBA_REBOUNDS,
    ("WNBA", "AST"): WNBA_ASSISTS, ("WNBA", "ASSIST"): WNBA_ASSISTS,
    ("WNBA", "PLAYER_ASSISTS"): WNBA_ASSISTS,
    ("WNBA", "3PM"): WNBA_THREES_MADE, ("WNBA", "3PT_MADE"): WNBA_THREES_MADE,
    ("WNBA", "3_PT_MADE"): WNBA_THREES_MADE, ("WNBA", "THREES_MADE"): WNBA_THREES_MADE,
    ("WNBA", "MADE_THREES"): WNBA_THREES_MADE,
    ("WNBA", "THREE_POINTERS"): WNBA_THREES_MADE,
    ("WNBA", "PLAYER_MADE_THREES"): WNBA_THREES_MADE,
    ("WNBA", "PLAYER_THREES_MADE"): WNBA_THREES_MADE,
    ("WNBA", "PLAYER_THREE_POINTERS_MADE"): WNBA_THREES_MADE,
    ("WNBA", "PLAYER_3PM"): WNBA_THREES_MADE,
    ("WNBA", "PTS+REB+AST"): BASKETBALL_PRA, ("WNBA", "POINTS+REBOUNDS+ASSISTS"): BASKETBALL_PRA,
    ("WNBA", "POINTS_REBOUNDS_ASSISTS"): BASKETBALL_PRA, ("WNBA", "PTS_REB_AST"): BASKETBALL_PRA,
    ("WNBA", "PLAYER_PRA"): BASKETBALL_PRA, ("WNBA", "PLAYER_POINTS_REBOUNDS_ASSISTS"): BASKETBALL_PRA,
    ("WNBA", "PTS+REB"): BASKETBALL_POINTS_REBOUNDS, ("WNBA", "POINTS+REBOUNDS"): BASKETBALL_POINTS_REBOUNDS,
    ("WNBA", "PTS_REB"): BASKETBALL_POINTS_REBOUNDS, ("WNBA", "PLAYER_POINTS_REBOUNDS"): BASKETBALL_POINTS_REBOUNDS,
    ("WNBA", "PTS+AST"): BASKETBALL_POINTS_ASSISTS, ("WNBA", "POINTS+ASSISTS"): BASKETBALL_POINTS_ASSISTS,
    ("WNBA", "PTS_AST"): BASKETBALL_POINTS_ASSISTS, ("WNBA", "PLAYER_POINTS_ASSISTS"): BASKETBALL_POINTS_ASSISTS,
    ("WNBA", "REB+AST"): BASKETBALL_REBOUNDS_ASSISTS, ("WNBA", "REBOUNDS+ASSISTS"): BASKETBALL_REBOUNDS_ASSISTS,
    ("WNBA", "REB_AST"): BASKETBALL_REBOUNDS_ASSISTS, ("WNBA", "PLAYER_REBOUNDS_ASSISTS"): BASKETBALL_REBOUNDS_ASSISTS,
    ("WNBA", "PLAYER_FANTASY_SCORE"): FANTASY_SCORE,
    ("NFL", "PASS_YDS"): NFL_PASSING_YARDS, ("NFL", "PASSING_YDS"): NFL_PASSING_YARDS,
    ("NFL", "RUSH_YDS"): NFL_RUSHING_YARDS, ("NFL", "REC_YDS"): NFL_RECEIVING_YARDS,
    ("NFL", "ANYTIME_TOUCHDOWN"): NFL_ANYTIME_TD, ("NFL", "ANYTIME_TOUCHDOWN_SCORER"): NFL_ANYTIME_TD,
    ("NFL", "PLAYER_ANYTIME_TD"): NFL_ANYTIME_TD, ("NFL", "PLAYER_ANYTIME_TOUCHDOWN"): NFL_ANYTIME_TD,
    ("NFL", "PLAYER_FANTASY_SCORE"): FANTASY_SCORE,
}

for _basketball_sport in ("NBA", "NCAAB"):
    STAT_ALIASES.update({
        (_basketball_sport, "PTS"): "POINTS", (_basketball_sport, "REB"): "REBOUNDS",
        (_basketball_sport, "AST"): "ASSISTS", (_basketball_sport, "3PM"): "THREE_POINTERS_MADE",
        (_basketball_sport, "MADE_THREES"): "THREE_POINTERS_MADE",
        (_basketball_sport, "THREES_MADE"): "THREE_POINTERS_MADE",
        (_basketball_sport, "PLAYER_POINTS"): "POINTS",
        (_basketball_sport, "PLAYER_REBOUNDS"): "REBOUNDS",
        (_basketball_sport, "PLAYER_ASSISTS"): "ASSISTS",
        (_basketball_sport, "PLAYER_MADE_THREES"): "THREE_POINTERS_MADE",
        (_basketball_sport, "PLAYER_THREES_MADE"): "THREE_POINTERS_MADE",
        (_basketball_sport, "PLAYER_THREE_POINTERS_MADE"): "THREE_POINTERS_MADE",
        (_basketball_sport, "PLAYER_3PM"): "THREE_POINTERS_MADE",
        (_basketball_sport, "PTS+REB+AST"): BASKETBALL_PRA,
        (_basketball_sport, "POINTS+REBOUNDS+ASSISTS"): BASKETBALL_PRA,
        (_basketball_sport, "POINTS_REBOUNDS_ASSISTS"): BASKETBALL_PRA,
        (_basketball_sport, "PLAYER_PRA"): BASKETBALL_PRA,
        (_basketball_sport, "PLAYER_POINTS_REBOUNDS_ASSISTS"): BASKETBALL_PRA,
        (_basketball_sport, "PTS+REB"): BASKETBALL_POINTS_REBOUNDS,
        (_basketball_sport, "PTS+AST"): BASKETBALL_POINTS_ASSISTS,
        (_basketball_sport, "REB+AST"): BASKETBALL_REBOUNDS_ASSISTS,
    })

STAT_ALIASES.update({
    ("NBA", "PLAYER_POINTS_REBOUNDS"): BASKETBALL_POINTS_REBOUNDS,
    ("NBA", "PLAYER_POINTS_ASSISTS"): BASKETBALL_POINTS_ASSISTS,
    ("NBA", "PLAYER_REBOUNDS_ASSISTS"): BASKETBALL_REBOUNDS_ASSISTS,
    ("NBA", "PLAYER_FANTASY_SCORE"): FANTASY_SCORE,
    ("NBA", "PLAYER_THREE_POINT_ATTEMPTS"): "THREE_POINT_ATTEMPTS",
    ("NBA", "PLAYER_TURNOVERS"): "TURNOVERS",
    ("NBA", "PLAYER_PERSONAL_FOULS"): "PERSONAL_FOULS",
    ("NBA", "PLAYER_FREE_THROW_ATTEMPTS"): "FREE_THROW_ATTEMPTS",
    ("NBA", "PLAYER_MINUTES"): "MINUTES",
})

# WOW-SI-20261130 niche aliases — normalize offered shorthand to exact declared lanes.
# Never map 3PA→3PM or Q1 combo→full-game kicker.
STAT_ALIASES.update({
    ("NBA", "3PA"): "THREE_POINT_ATTEMPTS",
    ("NBA", "THREE_POINT_ATTEMPT"): "THREE_POINT_ATTEMPTS",
    ("NBA", "THREES_ATTEMPTED"): "THREE_POINT_ATTEMPTS",
    ("NBA", "TO"): "TURNOVERS",
    ("NBA", "TURNOVER"): "TURNOVERS",
    ("NBA", "PF"): "PERSONAL_FOULS",
    ("NBA", "FOULS"): "PERSONAL_FOULS",
    ("NBA", "FTA"): "FREE_THROW_ATTEMPTS",
    ("NBA", "FREE_THROW_ATTEMPT"): "FREE_THROW_ATTEMPTS",
    ("NBA", "MIN"): "MINUTES",
    ("NBA", "MINS"): "MINUTES",
    ("NBA", "MP"): "MINUTES",
    ("SOCCER", "PASSES"): "PASSES_ATTEMPTED",
    ("SOCCER", "PASS_ATTEMPTS"): "PASSES_ATTEMPTED",
    ("SOCCER", "PLAYER_SHOTS"): "SHOTS",
    ("SOCCER", "PLAYER_SHOTS_ON_TARGET"): "SHOTS_ON_TARGET",
    ("SOCCER", "PLAYER_GOALS"): "GOALS",
    ("SOCCER", "PLAYER_ASSISTS"): "ASSISTS",
    ("SOCCER", "PLAYER_SAVES"): "SAVES",
    ("SOCCER", "PLAYER_PASSES_ATTEMPTED"): "PASSES_ATTEMPTED",
    ("NHL", "PLAYER_GOALS"): "GOALS",
    ("NHL", "PLAYER_ASSISTS"): "ASSISTS",
    ("NHL", "PLAYER_POINTS"): "POINTS",
    ("NHL", "PLAYER_SHOTS_ON_GOAL"): "SHOTS_ON_GOAL",
    ("NHL", "PLAYER_SAVES"): "SAVES",
    ("NFL", "Q1_COMBINED_FG"): "Q1_COMBINED_KICKER_FGM",
    ("NFL", "Q1_KICKER_COMBINED_FGM"): "Q1_COMBINED_KICKER_FGM",
})

for _football_sport in ("NFL", "NCAAF"):
    STAT_ALIASES.update({
        (_football_sport, "PASS_YDS"): "PASSING_YARDS", (_football_sport, "PASSING_YDS"): "PASSING_YARDS",
        (_football_sport, "PASS_TDS"): "PASSING_TOUCHDOWNS", (_football_sport, "PASS_TD"): "PASSING_TOUCHDOWNS",
        (_football_sport, "RUSH_YDS"): "RUSHING_YARDS", (_football_sport, "REC_YDS"): "RECEIVING_YARDS",
        (_football_sport, "REC"): "RECEPTIONS",
        (_football_sport, "PLAYER_PASSING_YARDS"): "PASSING_YARDS",
        (_football_sport, "PLAYER_PASSING_TOUCHDOWNS"): "PASSING_TOUCHDOWNS",
        (_football_sport, "PLAYER_PASS_ATTEMPTS"): "PASS_ATTEMPTS",
        (_football_sport, "PLAYER_COMPLETIONS"): "COMPLETIONS",
        (_football_sport, "PLAYER_RUSHING_YARDS"): "RUSHING_YARDS",
        (_football_sport, "PLAYER_RUSH_ATTEMPTS"): "RUSH_ATTEMPTS",
        (_football_sport, "PLAYER_RECEIVING_YARDS"): "RECEIVING_YARDS",
    })

STAT_ALIASES[("NCAAF", "PLAYER_RECEPTIONS")] = "RECEPTIONS"


def normalize_prop_sport(value: str) -> str:
    sport = str(value or "").strip().upper()
    return SPORT_ALIASES.get(sport, sport)


def normalize_prop_stat(sport: str, stat_type: str) -> str:
    normalized_sport = normalize_prop_sport(sport)
    raw = "_".join(str(stat_type or "").strip().upper().replace("-", " ").split())
    return STAT_ALIASES.get((normalized_sport, raw), raw)


def runtime_prop_stat_aliases() -> dict[tuple[str, str], str]:
    return dict(STAT_ALIASES)


def prop_capability(sport: str, stat_type: str) -> PropCapability:
    normalized_sport = normalize_prop_sport(sport)
    normalized_stat = normalize_prop_stat(normalized_sport, stat_type)
    declared = DECLARED_PROP_LANES.get((normalized_sport, normalized_stat))
    if declared is not None:
        return declared
    return PropCapability(
        sport=normalized_sport, stat_type=normalized_stat, lane_status=NOT_DECLARED,
        controlling_specialist=None, route_active=False, declared_skill_status=None,
        exact_line_support_policy=None, certified_line_support_source=None,
        publication_allowed=False, blocker="PROP_LANE_NOT_DECLARED",
        notes="Undeclared prop lane terminates against the route-specific model-capability contract.",
    )


def declared_prop_lane_manifest() -> dict[str, Any]:
    lanes = [capability.as_dict() for capability in DECLARED_PROP_LANES.values()]
    return {
        "manifest_version": "WOW_V17_PROP_LANE_MANIFEST_V6",
        "numerical_engine_scope": "SPORT_AGNOSTIC_BY_CERTIFIED_ADAPTER",
        "production_authority_is_route_specific": True,
        "candidate_presence_does_not_grant_probability_authority": True,
        "build_target_presence_does_not_grant_probability_authority": True,
        "unsupported_route_fallback_prohibited": True,
        "legacy_provisional_formulas_grant_v17_authority": False,
        "lanes": lanes,
        "declared_lane_count": len(lanes),
        "publication_allowed_lane_count": sum(1 for lane in lanes if lane["publication_allowed"]),
        "route_active_lane_count": sum(1 for lane in lanes if lane["route_active"]),
        "candidate_lane_count": sum(1 for lane in lanes if lane["lane_status"] == CANDIDATE_ONLY),
        "build_required_lane_count": sum(1 for lane in lanes if lane["lane_status"] == BUILD_REQUIRED),
        "sports_declared": sorted({lane["sport"] for lane in lanes}),
        "declaration_is_not_capability": True,
        "adjacent_line_substitution_permitted": False,
        "can_execute": False,
    }


__all__ = [
    "BASKETBALL_BLOCKS", "BASKETBALL_PRA", "BASKETBALL_POINTS_ASSISTS", "BASKETBALL_POINTS_REBOUNDS",
    "BASKETBALL_REBOUNDS_ASSISTS", "BASKETBALL_STEALS",
    "BUILD_REQUIRED", "CAN_EXECUTE", "CANDIDATE_ONLY", "CERTIFIED_PRODUCTION", "CONTINUOUS_LINE_SUPPORT",
    "DECLARED_PROP_LANES", "EXACT_CERTIFIED_LINES_ONLY", "FANTASY_SCORE",
    "MLB_1IP_STAT_TYPE", "MLB_BALLS_THROWN", "MLB_FIRST_INNING_PITCH_COUNT_EXPERT",
    "MLB_EARNED_RUNS", "MLB_HITS", "MLB_HITS_ALLOWED", "MLB_HITS_RUNS_RBI",
    "MLB_HITTER_FANTASY_SCORE", "MLB_HITTER_FANTASY_SCORE_EXPERT",
    "MLB_TOTAL_BASES",
    "MLB_PITCHER_FANTASY_SCORE",
    "MLB_PITCHER_FANTASY_SCORE_EXPERT", "MLB_PITCHING_OUTS", "MLB_PITCHING_OUTS_EXPERT",
    "MLB_PITCHER_STRIKEOUTS", "MLB_PLATE_APPEARANCES", "MLB_PLATE_APPEARANCES_EXPERT",
    "MLB_PITCH_COMPOSITION_EXPERT", "MLB_STRIKES_THROWN", "MLB_STRIKEOUT_EXPERT", "MLB_TOTAL_PITCHES",
    "NBA_FANTASY_SCORE_EXPERT", "NBA_FIRST_HALF", "NBA_FIRST_QUARTER", "NBA_PLAYER_PROP_EXPERT", "NFL_ANYTIME_TD", "NFL_FANTASY_SCORE_EXPERT", "NFL_PASSING_YARDS",
    "NFL_PLAYER_PROP_EXPERT", "NFL_RECEIVING_YARDS", "NFL_RUSHING_YARDS", "NFL_TARGETS",
    "NHL_BLOCKED_SHOTS", "NOT_DECLARED", "SOCCER_CLEARANCES", "SOCCER_INTERCEPTIONS", "SOCCER_TACKLES",
    "PUBLICATION_ALLOWED_LANES", "STAT_ALIASES", "SUPPORTED_HOLD_ONLY", "TEST_ONLY",
    "WNBA_ASSISTS", "WNBA_COMPOSITE_PROP_EXPERT", "WNBA_FANTASY_SCORE_EXPERT", "WNBA_PLAYER_PROP_EXPERT",
    "WNBA_POINTS", "WNBA_REBOUNDS", "WNBA_THREES_MADE", "PropCapability", "declared_prop_lane_manifest",
    "normalize_prop_sport", "normalize_prop_stat", "prop_capability", "runtime_prop_stat_aliases",
]
