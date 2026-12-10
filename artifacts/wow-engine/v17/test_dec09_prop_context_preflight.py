"""Dec 9 research context regression: synthetic inputs, no certified probabilities."""
from copy import deepcopy
from datetime import datetime

import pytest

from v17.slip_research_preflight import (
    _dec09_prop_context_blockers, audit_research_slips,
)

AS_OF = datetime.fromisoformat("2026-12-09T21:00:00+00:00")
START = datetime.fromisoformat("2026-12-10T00:00:00+00:00")
NHL_FIELDS = (
    "shot_attempts_source_id", "unblocked_attempts_source_id",
    "on_net_conversion_source_id", "shots_per_60_source_id",
    "strength_state_toi_source_id", "line_deployment_source_id",
    "offensive_zone_usage_source_id", "opponent_shot_suppression_source_id",
    "power_play_opportunities_source_id", "rest_travel_source_id",
    "score_state_scenarios_source_id", "zero_shot_tail_source_id",
)
NHL_ROLE_FIELDS = (
    "active_roster_source_id", "even_strength_role_source_id",
    "expected_even_strength_minutes_source_id", "rest_days_source_id",
    "power_play_unit_source_id", "expected_power_play_minutes_source_id",
    "linemate_shot_rate_source_id", "linemate_finishing_rate_source_id",
    "opponent_penalty_rate_source_id", "opponent_penalty_kill_source_id",
    "team_scoring_environment_source_id", "primary_assist_exposure_source_id",
    "secondary_assist_exposure_source_id",
)
CBB_FIELDS = (
    "conditional_minutes_source_id", "role_stability_source_id",
    "two_point_volume_efficiency_source_id",
    "three_point_volume_efficiency_source_id",
    "free_throw_volume_efficiency_source_id",
    "rebound_chances_source_id", "potential_assists_source_id",
    "opponent_pace_source_id", "tail_scenarios_source_id",
    "component_dependence_source_id",
)


def row(sport, stat, fields):
    leg = dict(sport=sport, official_event_id="fixture-event",
               official_player_id="fixture-player", stat_type=stat,
               side="OVER", market_period="FULL_GAME", settlement_basis="INCL_OT",
               exact_line=2.0 if sport == "NHL" else 6.5)
    leg["sport_prop_context_evidence"] = dict(
        leg, observed_at_utc="2026-12-09T20:30:00Z",
        source_receipt_id="synthetic-context",
        **{key: "synthetic-" + key for key in fields},
    )
    if fields == NHL_ROLE_FIELDS:
        leg["sport_prop_context_evidence"].update(
            available_at_utc="2026-12-09T20:45:00Z", active_roster_confirmed=True,
            source_conflict=False, power_play_unit="PP2", expected_power_play_minutes=2,
        )
    return leg


@pytest.mark.parametrize("sport,stat,fields,prefix", [
    ("NHL", "SOG", NHL_FIELDS, "NHL_SOG"),
    ("NHL", "SHOTS_ON_GOAL", NHL_FIELDS, "NHL_SOG"),
    ("NHL", "PLAYER_SHOTS_ON_GOAL", NHL_FIELDS, "NHL_SOG"),
    ("NHL", "POINTS", NHL_ROLE_FIELDS, "NHL_SCORING_ROLE"),
    ("NHL", "ASSISTS", NHL_ROLE_FIELDS, "NHL_SCORING_ROLE"),
    ("NHL", "PLAYER_POINTS", NHL_ROLE_FIELDS, "NHL_SCORING_ROLE"),
    ("NHL", "PLAYER_ASSISTS", NHL_ROLE_FIELDS, "NHL_SCORING_ROLE"),
    ("NCAAB", "PRA", CBB_FIELDS, "NCAAB_PRA"),
    ("NCAAB", "PLAYER_PRA", CBB_FIELDS, "NCAAB_PRA"),
    ("NCAAB", "PTS+REB+AST", CBB_FIELDS, "NCAAB_PRA"),
    ("NCAAB", "POINTS_REBOUNDS_ASSISTS", CBB_FIELDS, "NCAAB_PRA"),
])
def test_exact_context_and_each_missing_feature(sport, stat, fields, prefix):
    leg = row(sport, stat, fields)
    original = deepcopy(leg)
    assert _dec09_prop_context_blockers(leg, AS_OF, START) == []
    assert leg == original
    for field in fields:
        broken = deepcopy(leg)
        del broken["sport_prop_context_evidence"][field]
        assert _dec09_prop_context_blockers(broken, AS_OF, START) == [
            prefix + "_CONTEXT_FEATURES_MISSING"]
    del leg["sport_prop_context_evidence"]
    assert _dec09_prop_context_blockers(leg, AS_OF, START) == [
        prefix + "_CONTEXT_MISSING"]


@pytest.mark.parametrize("key,value", [
    ("official_event_id", "another-event"),
    ("official_player_id", "another-player"),
    ("stat_type", "GOALS"),
    ("sport", "NBA"),
    ("side", "UNDER"),
    ("market_period", "FIRST_PERIOD"),
    ("settlement_basis", ""),
    ("exact_line", 1.5),
    ("exact_line", True),
    ("observed_at_utc", "2026-12-09T21:01:00Z"),
    ("observed_at_utc", "2026-12-10T00:00:00Z"),
    ("observed_at_utc", "2026-12-09T20:30:00"),
    ("source_receipt_id", ""),
])
def test_context_rejects_mismatched_or_late_receipt(key, value):
    leg = row("NHL", "SOG", NHL_FIELDS)
    leg["sport_prop_context_evidence"][key] = value
    assert _dec09_prop_context_blockers(leg, AS_OF, START) == [
        "NHL_SOG_CONTEXT_IDENTITY_OR_CHRONOLOGY_UNVERIFIED"]


def test_other_routes_unchanged():
    for sport, stat in [("NBA", "PRA"), ("NHL", "GOALS"), ("NFL", "RECEPTIONS")]:
        assert _dec09_prop_context_blockers(
            {"sport": sport, "stat_type": stat}, AS_OF, START) == []


def test_research_gate_holds_missing_context_and_never_certifies():
    leg = row("NHL", "SOG", NHL_FIELDS)
    del leg["sport_prop_context_evidence"]
    leg.update(market_family="PLAYER_PROP", event_start_utc=START.isoformat())
    result = audit_research_slips(
        [{"card_id": "fixture", "legs": [leg]}], as_of_utc=AS_OF.isoformat())
    assert "NHL_SOG_CONTEXT_MISSING" in result["cards"][0]["legs"][0]["blockers"]
    assert result["status"] == "RESEARCH_HOLD"
    assert result["can_execute"] is False
    assert result["joint_probability"] is None
    assert result["certified_sporting_probability"] is None


def test_alias_receipt_identity_remains_exact():
    leg = row("NHL", "PLAYER_SHOTS_ON_GOAL", NHL_FIELDS)
    leg["sport_prop_context_evidence"]["stat_type"] = "SHOTS_ON_GOAL"
    assert _dec09_prop_context_blockers(leg, AS_OF, START) == [
        "NHL_SOG_CONTEXT_IDENTITY_OR_CHRONOLOGY_UNVERIFIED"]


@pytest.mark.parametrize("key,value", [
    ("available_at_utc", "2026-12-09T21:01:00Z"),
    ("available_at_utc", "2026-12-09T20:00:00Z"),
    ("active_roster_confirmed", False), ("source_conflict", True),
    ("power_play_unit", "NONE"), ("expected_power_play_minutes", True),
    ("expected_power_play_minutes", -1),
])
def test_nhl_role_rejects_conflict_or_late_availability(key, value):
    leg = row("NHL", "PLAYER_ASSISTS", NHL_ROLE_FIELDS)
    leg["sport_prop_context_evidence"][key] = value
    assert _dec09_prop_context_blockers(leg, AS_OF, START) == [
        "NHL_SCORING_ROLE_CONTEXT_ROLE_OR_AVAILABILITY_UNVERIFIED"]


def test_verified_zero_power_play_minutes_not_missing():
    leg = row("NHL", "POINTS", NHL_ROLE_FIELDS)
    leg["sport_prop_context_evidence"].update(power_play_unit="NONE", expected_power_play_minutes=0)
    assert _dec09_prop_context_blockers(leg, AS_OF, START) == []
