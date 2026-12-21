"""Pregame research-only gate for cross-sport multi-market slip proposals.

Additive to slip_portfolio_optimizer; never scores a sporting probability, infers
a parlay joint probability, changes terminal V17 state, or places an order.
The candidate/quote/news fields below are *untrusted caller-supplied claims*.
Passing their shape checks is not independent verification or certification.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from math import isfinite
from typing import Any, Mapping, Sequence

from v17.niche_prop_research import classify_niche_prop
from v17.prop_capability_manifest import normalize_prop_sport, normalize_prop_stat

CAN_EXECUTE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
RESEARCH_CLASS = "RESEARCH_ONLY_UNCERTIFIED"
_TOTALS = {"GAME_TOTAL", "TEAM_TOTAL", "TOTAL", "OVER_UNDER"}
_PROPS = {"PLAYER_PROP", "PLAYER_POINTS", "PLAYER_REBOUNDS", "PLAYER_ASSISTS", "PROP"}
_STANDARD_MAX_LEGS = 3
# Research evidence is never an independently authenticated fitted model.
# An asserted high-confidence label must be downgraded, regardless of
# apparently favorable historic hit rates or an expensive favorite price.
_HIGH_CONFIDENCE_CLAIMS = {
    "STRONG", "STRONG_CONFIDENCE", "HIGH", "HIGH_CONFIDENCE",
    "VERY_HIGH", "ELITE", "LOCK", "CERTIFIED", "FULL_MODEL",
}
_MARKET_ALIASES = {
    "ML": "MONEYLINE", "MONEYLINE": "MONEYLINE",
    "SPREAD": "POINT_SPREAD", "POINT_SPREAD": "POINT_SPREAD",
    "TOTAL": "GAME_TOTAL", "OVER_UNDER": "GAME_TOTAL", "GAME_TOTAL": "GAME_TOTAL",
    "PROP": "PLAYER_PROP", "PLAYER_PROP": "PLAYER_PROP",
    "PLAYER_POINTS": "PLAYER_PROP", "PLAYER_REBOUNDS": "PLAYER_PROP",
    "PLAYER_ASSISTS": "PLAYER_PROP",
}


def _market(raw: Any) -> str:
    key = _text(raw).upper()
    return _MARKET_ALIASES.get(key, key)



def _time(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value.astimezone(timezone.utc) if value.tzinfo is not None and value.utcoffset() is not None else None


def _text(x: Any) -> str:
    return x.strip() if isinstance(x, str) else ""


def _number(value: Any, *, minimum: float | None = None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if isfinite(result) and (minimum is None or result >= minimum) else None


def _line_key(raw: Any) -> str:
    num = _number(raw)
    return str(num) if num is not None else ""


def exact_key(leg: Mapping[str, Any]) -> tuple[str, ...] | None:
    """Bind cross-sport, exact event/market/period/side/line/player thesis."""
    sport = _text(leg.get("sport")).upper()
    event = _text(leg.get("official_event_id"))
    market = _market(leg.get("market_family"))
    side = _text(leg.get("side")).upper()
    period = _text(leg.get("market_period")).upper()
    if not all((sport, event, market, side, period)):
        return None
    return (sport, event, market, period, side,
            _line_key(leg.get("exact_line")),
            _text(leg.get("official_player_id")).casefold(),
            _text(leg.get("stat_type")).upper(),
            _text(leg.get("selected_team_id")).upper(),
            _text(leg.get("settlement_basis")).upper())


def _fixture_blockers(leg: Mapping[str, Any], as_of: datetime, start: datetime) -> list[str]:
    """Screen caller-supplied official fixture provenance, without authenticating it.

    A sportsbook quote, player matchup narrative or yesterday's fixture cannot
    supply the required scheduled official event for this research card.
    """
    fixture = leg.get("official_fixture_evidence")
    if not isinstance(fixture, Mapping):
        return ["OFFICIAL_FIXTURE_EVIDENCE_MISSING"]
    observed = _time(fixture.get("verified_at_utc"))
    scheduled = _time(fixture.get("event_start_utc"))
    if (not _text(fixture.get("official_source_id"))
            or not _text(fixture.get("manifest_receipt_id"))
            or observed is None or observed > as_of or observed >= start
            or scheduled != start
            or _text(fixture.get("sport")).upper() != _text(leg.get("sport")).upper()
            or _text(fixture.get("official_event_id")) != _text(leg.get("official_event_id"))
            or any(_text(fixture.get(k)) != _text(leg.get(k))
                   for k in ("home_team_id", "away_team_id")
                   if _text(leg.get(k)))):
        return ["OFFICIAL_FIXTURE_IDENTITY_OR_CHRONOLOGY_UNVERIFIED"]
    if _text(fixture.get("event_status")).upper() not in {"SCHEDULED", "NOT_STARTED"}:
        return ["OFFICIAL_FIXTURE_NOT_SCHEDULED"]
    return []


def _price_edge_blockers(leg: Mapping[str, Any], as_of: datetime, start: datetime) -> list[str]:
    """Contradiction screening only; this cannot authorize a positive-EV claim."""
    value = leg.get("research_value_evidence")
    asserted = _text(leg.get("value_claim")).upper() in {"POSITIVE_VALUE", "STRONG_VALUE", "ELITE_VALUE"}
    if not isinstance(value, Mapping):
        return ["RESEARCH_VALUE_CLAIM_UNSUPPORTED"] if asserted else []
    recorded = _time(value.get("observed_at_utc"))
    p = _number(value.get("estimated_selection_probability"), minimum=0)
    if (recorded is None or recorded > as_of or recorded >= start
            or not _text(value.get("source_id")) or p is None or p > 1
            or _text(value.get("sport")).upper() != _text(leg.get("sport")).upper()
            or _text(value.get("official_event_id")) != _text(leg.get("official_event_id"))
            or _market(value.get("market_family")) != _market(leg.get("market_family"))
            or _text(value.get("market_period")).upper() != _text(leg.get("market_period")).upper()
            or _text(value.get("side")).upper() != _text(leg.get("side")).upper()
            or _text(value.get("settlement_basis")).upper() != _text(leg.get("settlement_basis")).upper()
            or _line_key(value.get("exact_line")) != _line_key(leg.get("exact_line"))):
        return ["RESEARCH_VALUE_EVIDENCE_UNVERIFIED"]
    # Research forecasts must bind to the *same* market selection, not just
    # the same game/line. Otherwise another player's stat or the other team's
    # total can be laundered into an apparently favorable quoted edge.
    market = _market(leg.get("market_family"))
    if market in _PROPS and (
            not _text(leg.get("official_player_id"))
            or not _text(leg.get("stat_type"))
            or _text(value.get("official_player_id")) != _text(leg.get("official_player_id"))
            or _text(value.get("stat_type")).upper() != _text(leg.get("stat_type")).upper()):
        return ["RESEARCH_VALUE_PLAYER_STAT_MISMATCH"]
    if market == "TEAM_TOTAL" and (
            not _text(leg.get("selected_team_id"))
            or _text(value.get("selected_team_id")) != _text(leg.get("selected_team_id"))):
        return ["RESEARCH_VALUE_TEAM_MISMATCH"]
    quote = leg.get("market_quote")
    if not isinstance(quote, Mapping):
        return ["RESEARCH_VALUE_PRICE_UNVERIFIED"]
    decimal = _number(quote.get("decimal_odds"), minimum=1.00000001)
    if decimal is None:
        american = quote.get("american_odds")
        if type(american) is not int or -100 < american < 100:
            return ["RESEARCH_VALUE_PRICE_UNVERIFIED"]
        decimal = 1 + (100 / -american if american < 0 else american / 100)
    # Even a caller-claimed forecast greater than market breakeven is not
    # independently authenticated or a calibrated sporting probability.
    if p <= 1 / decimal:
        return ["RESEARCH_PRICE_EDGE_NOT_SUPPORTED"]
    return []


def _quote_blockers(leg: Mapping[str, Any], as_of: datetime, start: datetime) -> list[str]:
    quote = leg.get("market_quote")
    if not isinstance(quote, Mapping):
        return ["EXACT_MARKET_QUOTE_MISSING"]
    for field in ("sport", "official_event_id", "side", "market_period", "settlement_basis"):
        if _text(quote.get(field)).upper() != _text(leg.get(field)).upper():
            return ["EXACT_MARKET_QUOTE_IDENTITY_MISMATCH"]
    market = _market(leg.get("market_family"))
    if _market(quote.get("market_family")) != market:
        return ["EXACT_MARKET_QUOTE_IDENTITY_MISMATCH"]
    if market in _PROPS:
        if not _text(leg.get("official_player_id")) or not _text(leg.get("stat_type")):
            return ["PROP_PLAYER_OR_STAT_ID_MISSING"]
        if (_text(quote.get("official_player_id")) != _text(leg.get("official_player_id"))
                or _text(quote.get("stat_type")).upper() != _text(leg.get("stat_type")).upper()):
            return ["PROP_QUOTE_PLAYER_STAT_MISMATCH"]
    if market == "TEAM_TOTAL":
        if (not _text(leg.get("selected_team_id"))
                or _text(quote.get("selected_team_id")) != _text(leg.get("selected_team_id"))):
            return ["TEAM_TOTAL_QUOTE_TEAM_MISMATCH"]
    if _line_key(quote.get("exact_line")) != _line_key(leg.get("exact_line")):
        return ["EXACT_MARKET_QUOTE_LINE_MISMATCH"]
    qtime = _time(quote.get("quoted_at_utc"))
    max_age = _number(leg.get("max_quote_age_minutes"), minimum=0)
    if qtime is None or max_age is None or qtime > as_of or qtime >= start:
        return ["MARKET_QUOTE_CHRONOLOGY_UNVERIFIED"]
    if (as_of - qtime).total_seconds() / 60 > max_age:
        return ["MARKET_QUOTE_STALE"]
    if not _text(quote.get("quote_source_id")) or not _text(quote.get("bookmaker")):
        return ["MARKET_QUOTE_PROVENANCE_MISSING"]
    american = quote.get("american_odds")
    decimal = quote.get("decimal_odds")
    if ((type(american) is not int or (american > -100 and american < 100))
            and (_number(decimal, minimum=1.00000001) is None)):
        return ["MARKET_QUOTE_PRICE_UNVERIFIED"]
    return []


def _total_blockers(leg: Mapping[str, Any], as_of: datetime, start: datetime) -> list[str]:
    details = leg.get("total_evidence")
    if not isinstance(details, Mapping):
        return ["TOTAL_CONTEXT_MISSING", "TOTAL_DISTRIBUTION_UNVERIFIED"]
    fields = ("source_receipt_id", "opponent_efficiency_source_id",
              "lineup_scenario_source_id", "rest_travel_source_id",
              "tail_scenario_source_id")
    missing = [k for k in fields if not _text(details.get(k))]
    is_team_total = _market(leg.get("market_family")) == "TEAM_TOTAL"
    team = _text(leg.get("selected_team_id"))
    if is_team_total and (not team or team not in {
            _text(leg.get("home_team_id")), _text(leg.get("away_team_id"))}):
        missing.append("selected_team_id")
    if is_team_total and _text(details.get("selected_team_id")) != team:
        missing.append("team_score_process_binding")
    sport = _text(leg.get("sport")).upper()
    basketball = sport in {
        "NBA", "NCAAB", "WNBA", "BASKETBALL_NBA", "BASKETBALL_NCAAB",
        "BASKETBALL_WNBA",
    }
    if basketball:
        for key in ("projected_possessions", "home_adjusted_ppp", "away_adjusted_ppp"):
            if _number(details.get(key), minimum=0.000001) is None:
                missing.append(key)
    else:
        # NHL goals, NFL points, soccer goals, baseball runs, etc. must use
        # their *own* scoring process. No basketball possessions x PPP bridge.
        if not _text(details.get("sport_score_process_source_id")):
            missing.append("sport_score_process_source_id")
        expected_key = "team_projected_score" if is_team_total else "projected_total_score"
        if _number(details.get(expected_key), minimum=0) is None:
            missing.append(expected_key)
    seen = _time(details.get("context_observed_at_utc"))
    if (seen is None or seen > as_of or seen >= start
            or _text(details.get("sport")).upper() != _text(leg.get("sport")).upper()
            or _text(details.get("official_event_id")) != _text(leg.get("official_event_id"))):
        missing.append("context_timestamp_or_identity")
    # Directional sanity only: independently fitted totals probabilities are
    # still required. Mean versus line is NOT a calibrated tail probability.
    line = _number(leg.get("exact_line"), minimum=0)
    side = _text(leg.get("side")).upper()
    estimate = None
    if basketball:
        possessions = _number(details.get("projected_possessions"), minimum=0.000001)
        home_ppp = _number(details.get("home_adjusted_ppp"), minimum=0.000001)
        away_ppp = _number(details.get("away_adjusted_ppp"), minimum=0.000001)
        if all(x is not None for x in (possessions, home_ppp, away_ppp)):
            if is_team_total:
                estimate = possessions * (home_ppp if team == _text(leg.get("home_team_id"))
                                          else away_ppp) if team else None
            else:
                estimate = possessions * (home_ppp + away_ppp)
    else:
        estimate = _number(
            details.get("team_projected_score" if is_team_total else "projected_total_score"),
            minimum=0,
        )
    if estimate is not None and line is not None:
        if ((side == "OVER" and estimate <= line)
                or (side == "UNDER" and estimate >= line)):
            missing.append("point_estimate_opposes_selected_side")
    # No marginal-distribution numbers or "certified" flags are fabricated here.
    distribution = details.get("fitted_total_distribution_receipt")
    dist_ok = (
        isinstance(distribution, Mapping)
        and bool(_text(distribution.get("immutable_pregame_receipt_id")))
        and bool(_text(distribution.get("fitted_model_hash")))
        and bool(_text(distribution.get("calibration_receipt_id")))
        and (_time(distribution.get("frozen_at_utc")) is not None)
        and _time(distribution.get("frozen_at_utc")) <= as_of
        and _time(distribution.get("frozen_at_utc")) < start
        and _text(distribution.get("sport")).upper() == _text(leg.get("sport")).upper()
        and _text(distribution.get("official_event_id")) == _text(leg.get("official_event_id"))
        and _line_key(distribution.get("exact_line")) == _line_key(leg.get("exact_line"))
        and _text(distribution.get("side")).upper() == _text(leg.get("side")).upper()
        and (not is_team_total or _text(distribution.get("selected_team_id")) == team)
    )
    return (
        (["TOTAL_CONTEXT_MISSING"] if any(x != "point_estimate_opposes_selected_side" for x in missing) else [])
        + (["TOTAL_POINT_ESTIMATE_CONTRADICTS_SIDE"] if "point_estimate_opposes_selected_side" in missing else [])
        + (["TOTAL_DISTRIBUTION_UNVERIFIED"] if not dist_ok else [])
    )


def _prop_context_blockers(leg: Mapping[str, Any], as_of: datetime, start: datetime) -> list[str]:
    """Require sourced opportunity, matchup, game-script and tail context for props."""
    evidence = leg.get("prop_matchup_evidence")
    if not isinstance(evidence, Mapping):
        return ["PROP_MATCHUP_CONTEXT_MISSING"]
    required = ("source_receipt_id", "opponent_efficiency_source_id",
                "role_minutes_source_id", "usage_source_id",
                "pace_game_script_source_id", "tail_scenario_source_id")
    observed = _time(evidence.get("observed_at_utc"))
    if (any(not _text(evidence.get(k)) for k in required)
            or observed is None or observed > as_of or observed >= start
            or _text(evidence.get("sport")).upper() != _text(leg.get("sport")).upper()
            or _text(evidence.get("official_event_id")) != _text(leg.get("official_event_id"))
            or _text(evidence.get("official_player_id")) != _text(leg.get("official_player_id"))
            or _text(evidence.get("stat_type")).upper() != _text(leg.get("stat_type")).upper()):
        return ["PROP_MATCHUP_CONTEXT_UNVERIFIED"]
    return []


def _dec09_prop_context_blockers(
    leg: Mapping[str, Any], as_of: datetime, start: datetime,
) -> list[str]:
    """Exact-line NHL volume/scoring role and NCAAB PRA context screen, research only.

    Receipt identifiers are caller claims, not authentication. Missing context
    holds research review; this function never estimates a probability.
    """
    sport = normalize_prop_sport(_text(leg.get("sport")))
    stat = normalize_prop_stat(sport, _text(leg.get("stat_type")))
    if sport == "NHL" and stat in {"SOG", "SHOTS_ON_GOAL"}:
        prefix = "NHL_SOG"
        fields = (
            "shot_attempts_source_id", "unblocked_attempts_source_id",
            "on_net_conversion_source_id", "shots_per_60_source_id",
            "strength_state_toi_source_id", "line_deployment_source_id",
            "offensive_zone_usage_source_id", "opponent_shot_suppression_source_id",
            "power_play_opportunities_source_id", "rest_travel_source_id",
            "score_state_scenarios_source_id", "zero_shot_tail_source_id",
        )
    elif sport == "NHL" and stat in {"POINTS", "ASSISTS"}:
        prefix = "NHL_SCORING_ROLE"
        fields = (
            "active_roster_source_id", "even_strength_role_source_id",
            "expected_even_strength_minutes_source_id", "rest_days_source_id",
            "power_play_unit_source_id", "expected_power_play_minutes_source_id",
            "linemate_shot_rate_source_id", "linemate_finishing_rate_source_id",
            "opponent_penalty_rate_source_id", "opponent_penalty_kill_source_id",
            "team_scoring_environment_source_id", "primary_assist_exposure_source_id",
            "secondary_assist_exposure_source_id",
        )
    elif sport == "NCAAB" and stat in {
        "PRA", "POINTS_REBOUNDS_ASSISTS", "POINTS_PLUS_REBOUNDS_PLUS_ASSISTS",
        "PTS_REBS_ASTS",
    }:
        prefix = "NCAAB_PRA"
        fields = (
            "conditional_minutes_source_id", "role_stability_source_id",
            "two_point_volume_efficiency_source_id",
            "three_point_volume_efficiency_source_id",
            "free_throw_volume_efficiency_source_id",
            "rebound_chances_source_id", "potential_assists_source_id",
            "opponent_pace_source_id", "tail_scenarios_source_id",
            "component_dependence_source_id",
        )
    else:
        return []
    evidence = leg.get("sport_prop_context_evidence")
    if not isinstance(evidence, Mapping):
        return [prefix + "_CONTEXT_MISSING"]
    observed = _time(evidence.get("observed_at_utc"))
    identity_fields = ("sport", "official_event_id", "official_player_id",
                       "stat_type", "side", "market_period", "settlement_basis")
    if (observed is None or observed > as_of or observed >= start
            or any(not _text(leg.get(k)) or not _text(evidence.get(k))
                   for k in identity_fields)
            or any(_text(evidence.get(k)) != _text(leg.get(k))
                   for k in identity_fields)
            or _number(leg.get("exact_line")) is None
            or _line_key(evidence.get("exact_line")) != _line_key(leg.get("exact_line"))
            or not _text(evidence.get("source_receipt_id"))):
        return [prefix + "_CONTEXT_IDENTITY_OR_CHRONOLOGY_UNVERIFIED"]
    if any(not _text(evidence.get(k)) for k in fields):
        return [prefix + "_CONTEXT_FEATURES_MISSING"]
    if prefix == "NHL_SCORING_ROLE":
        # Caller claims only: a role receipt is not authenticated by this screen.
        available = _time(evidence.get("available_at_utc"))
        unit = _text(evidence.get("power_play_unit")).upper()
        minutes = _number(evidence.get("expected_power_play_minutes"), minimum=0)
        if (available is None or not observed <= available <= as_of
                or available >= start
                or evidence.get("active_roster_confirmed") is not True
                or evidence.get("source_conflict") is not False
                or unit not in {"PP1", "PP2", "NONE"} or minutes is None
                or (unit == "NONE" and minutes != 0)):
            return [prefix + "_CONTEXT_ROLE_OR_AVAILABILITY_UNVERIFIED"]
    return []


def _nfl_opportunity_downside_blockers(
    leg: Mapping[str, Any], as_of: datetime, start: datetime,
) -> list[str]:
    """NFL-specific research context only; source IDs are untrusted claims.

    Do not infer a distribution from season hit rates, a backup-QB narrative,
    or a projected trailing game script. Never modify the fitted probability.
    """
    if _text(leg.get("sport")).upper() != "NFL":
        return []
    stat = _text(leg.get("stat_type")).upper().replace(" ", "_")
    receiving = stat in {"RECEPTIONS", "REC", "RECEIVING_YARDS", "REC_YDS"}
    rushing = stat in {"RUSHING_YARDS", "RUSH_YDS", "QB_RUSHING_YARDS", "RUSH_ATTEMPTS", "RUSH_ATT"}
    if not (receiving or rushing):
        return []
    context = leg.get("nfl_opportunity_downside_evidence")
    if not isinstance(context, Mapping):
        return ["NFL_OPPORTUNITY_DOWNSIDE_CONTEXT_MISSING"]
    seen = _time(context.get("observed_at_utc"))
    roster = leg.get("player_roster_evidence")
    team = _text(roster.get("player_team_id")) if isinstance(roster, Mapping) else ""
    # Reject missing identity on either side before equality comparisons:
    # empty == empty is not a valid binding, and a missing line is not a match.
    required_leg_identity = (
        _text(leg.get("official_event_id")),
        _text(leg.get("official_player_id")),
        _text(leg.get("stat_type")),
        _text(leg.get("side")),
        _text(leg.get("market_period")),
        _text(leg.get("settlement_basis")),
    )
    required_context_identity = (
        _text(context.get("official_event_id")),
        _text(context.get("official_player_id")),
        _text(context.get("stat_type")),
        _text(context.get("side")),
        _text(context.get("market_period")),
        _text(context.get("settlement_basis")),
    )
    if (seen is None or seen > as_of or seen >= start
            or not team
            or not all(required_leg_identity)
            or not all(required_context_identity)
            or _number(leg.get("exact_line")) is None
            or _number(context.get("exact_line")) is None
            or required_context_identity != required_leg_identity
            or any(_text(context.get(k)) != _text(leg.get(k))
                   for k in ("official_event_id", "official_player_id"))
            or _text(context.get("sport")).upper() != "NFL"
            or _text(context.get("player_team_id")) != team
            or _text(context.get("stat_type")).upper().replace(" ", "_") != stat
            or _text(context.get("side")).upper() != _text(leg.get("side")).upper()
            or _line_key(context.get("exact_line")) != _line_key(leg.get("exact_line"))
            or _text(context.get("market_period")).upper() != _text(leg.get("market_period")).upper()
            or _text(context.get("settlement_basis")).upper() != _text(leg.get("settlement_basis")).upper()
            or not _text(context.get("source_receipt_id"))):
        return ["NFL_OPPORTUNITY_DOWNSIDE_IDENTITY_OR_CHRONOLOGY_UNVERIFIED"]
    reasons = []
    if not all(_text(context.get(k)) for k in (
            "possession_distribution_source_id", "turnover_scenario_source_id",
            "playing_time_scenario_source_id", "offensive_protection_source_id")):
        reasons.append("NFL_OFFENSIVE_DOWNSIDE_SCENARIOS_UNVERIFIED")
    if receiving:
        if not all(_text(context.get(k)) for k in (
                "starting_qb_id", "qb_availability_source_id",
                "qb_conditioned_target_distribution_source_id",
                "qb_conditioned_catch_distribution_source_id")):
            reasons.append("NFL_QB_CONDITIONED_RECEIVING_UNVERIFIED")
        if stat in {"RECEIVING_YARDS", "REC_YDS"} and not all(
                _text(context.get(k)) for k in (
                    "yards_per_catch_distribution_source_id",
                    "explosive_play_scenario_source_id")):
            reasons.append("NFL_RECEIVING_YARD_TAIL_UNVERIFIED")
    if rushing:
        role = _text(context.get("player_role")).upper()
        if role not in {"QB", "RB", "WR", "TE", "FB"} or not _text(context.get("role_source_id")):
            reasons.append("NFL_RUSHING_ROLE_UNVERIFIED")
        if stat == "QB_RUSHING_YARDS" and role != "QB":
            reasons.append("NFL_RUSHING_ROLE_UNVERIFIED")
        if role == "QB" and not all(_text(context.get(k)) for k in (
                "designed_run_distribution_source_id",
                "scramble_distribution_source_id",
                "pressure_to_scramble_source_id",
                "kneel_down_settlement_source_id",
                "weather_scenario_source_id")):
            reasons.append("NFL_QB_RUSHING_COMPONENTS_UNVERIFIED")
    news = leg.get("news_evidence")
    if isinstance(news, Mapping) and news.get("material_change") is True:
        updated = _time(news.get("last_reviewed_at_utc"))
        if updated is None or seen < updated:
            reasons.append("NFL_DOWNSIDE_CONTEXT_RESCENARIO_REQUIRED")
    return reasons




def _nfl_opportunity_intelligence_blockers(
    leg: Mapping[str, Any], as_of: datetime, start: datetime,
) -> list[str]:
    """Require source-bound opportunity/role/market evidence for strong NFL prop claims.

    This is a research completeness screen only. Caller-provided source IDs and
    distributions are not authenticated and never become model probabilities.
    """
    if _text(leg.get("sport")).upper() != "NFL":
        return []
    stat = _text(leg.get("stat_type")).upper().replace(" ", "_")
    if stat not in {
        "RECEPTIONS", "REC", "RECEIVING_YARDS", "REC_YDS",
        "RUSHING_YARDS", "RUSH_YDS", "RUSH_ATTEMPTS", "RUSH_ATT",
        "QB_RUSHING_YARDS",
    }:
        return []
    evidence = leg.get("nfl_opportunity_intelligence")
    if not isinstance(evidence, Mapping):
        return ["NFL_OPPORTUNITY_INTELLIGENCE_MISSING"]
    observed = _time(evidence.get("observed_at_utc"))
    line_observed = _time(evidence.get("current_market_line_observed_at_utc"))
    identity = ("official_event_id", "official_player_id", "stat_type",
                "side", "market_period", "settlement_basis")
    roster = leg.get("player_roster_evidence")
    roster_team = _text(roster.get("player_team_id")) if isinstance(roster, Mapping) else ""
    if (observed is None or observed > as_of or observed >= start
            or line_observed is None or line_observed > as_of or line_observed >= start
            or not roster_team or _text(evidence.get("player_team_id")) != roster_team
            or any(not _text(leg.get(k)) or not _text(evidence.get(k)) for k in identity)
            or any(_text(leg.get(k)).upper() != _text(evidence.get(k)).upper()
                   for k in identity)
            or _number(leg.get("exact_line")) is None
            or _line_key(evidence.get("exact_line")) != _line_key(leg.get("exact_line"))
            or not _text(evidence.get("player_team_id"))
            or not _text(evidence.get("source_receipt_id"))):
        return ["NFL_OPPORTUNITY_INTELLIGENCE_IDENTITY_OR_CHRONOLOGY_UNVERIFIED"]
    findings = []
    trend = _text(evidence.get("role_trend")).upper()
    if trend not in {"STABLE", "EMERGING", "DECLINING"} or not _text(evidence.get("role_trend_source_id")):
        findings.append("NFL_ROLE_TREND_UNVERIFIED")
    opportunity = evidence.get("opportunity_distribution")
    if (not isinstance(opportunity, Mapping)
            or any(_number(opportunity.get(k), minimum=0) is None for k in ("p10", "p50", "p90"))
            or not (_number(opportunity.get("p10"), minimum=0)
                    <= _number(opportunity.get("p50"), minimum=0)
                    <= _number(opportunity.get("p90"), minimum=0))
            or not _text(evidence.get("opportunity_distribution_source_id"))):
        findings.append("NFL_OPPORTUNITY_DISTRIBUTION_UNVERIFIED")
    recent = _number(evidence.get("recent_opportunity_per_game"), minimum=0)
    baseline = _number(evidence.get("baseline_opportunity_per_game"), minimum=0)
    if (recent is None or baseline is None
            or not _text(evidence.get("trend_comparison_source_id"))):
        findings.append("NFL_OPPORTUNITY_TREND_COMPARISON_UNVERIFIED")
    if not _text(evidence.get("competing_workload_source_id")):
        findings.append("NFL_COMPETING_WORKLOAD_UNVERIFIED")
    if not _text(evidence.get("matchup_scheme_source_id")) or not _text(evidence.get("matchup_dimension")):
        findings.append("NFL_MATCHUP_SCHEME_EVIDENCE_UNVERIFIED")
    if (not _text(evidence.get("current_market_line_source_id"))
            or _line_key(evidence.get("current_market_line")) != _line_key(leg.get("exact_line"))
            or line_observed is None or line_observed > as_of or line_observed >= start):
        findings.append("NFL_MARKET_LINE_SNAPSHOT_UNVERIFIED")
    downside = evidence.get("downside_distribution")
    if (not isinstance(downside, Mapping)
            or any(_number(downside.get(k), minimum=0) is None for k in ("p10", "p50", "p90"))
            or not (_number(downside.get("p10"), minimum=0)
                    <= _number(downside.get("p50"), minimum=0)
                    <= _number(downside.get("p90"), minimum=0))
            or not _text(evidence.get("downside_distribution_source_id"))):
        findings.append("NFL_DOWNSIDE_DISTRIBUTION_UNVERIFIED")
    # Projection consensus is contextual evidence only, never a probability.
    projection_low = _number(evidence.get("independent_projection_low"), minimum=0)
    projection_median = _number(evidence.get("independent_projection_median"), minimum=0)
    projection_high = _number(evidence.get("independent_projection_high"), minimum=0)
    if (projection_low is None or projection_median is None or projection_high is None
            or not projection_low <= projection_median <= projection_high
            or not _text(evidence.get("independent_projection_source_id"))):
        findings.append("NFL_INDEPENDENT_PROJECTION_CONTEXT_UNVERIFIED")
    return findings


def _nfl_first_half_blockers(
    leg: Mapping[str, Any], as_of: datetime, start: datetime,
) -> list[str]:
    """Validate first-half-only opportunity evidence; shape checks are not authentication."""
    if _text(leg.get("sport")).upper() != "NFL":
        return []
    period = _text(leg.get("market_period")).upper().replace(" ", "_")
    if period not in {"1H", "FIRST_HALF", "1ST_HALF"}:
        return []
    stat = _text(leg.get("stat_type")).upper().replace(" ", "_")
    receiving = stat in {
        "RECEPTIONS", "REC", "RECEIVING_YARDS", "REC_YDS",
        "RECEIVING_TD", "RECEIVING_TDS",
    }
    rushing = stat in {
        "RUSHING_YARDS", "RUSH_YDS", "QB_RUSHING_YARDS",
        "RUSH_ATTEMPTS", "RUSH_ATT", "RUSHING_TD", "RUSHING_TDS",
    }
    passing = stat in {
        "PASSING_YARDS", "PASS_YDS", "PASS_ATTEMPTS", "PASS_ATT",
        "PASSING_TD", "PASSING_TDS",
    }
    touchdown = stat in {
        "ANYTIME_TD", "TOUCHDOWNS", "TD", "RUSHING_TD", "RUSHING_TDS",
        "RECEIVING_TD", "RECEIVING_TDS", "PASSING_TD", "PASSING_TDS",
    }
    if not (receiving or rushing or passing or touchdown):
        return ["NFL_FIRST_HALF_STAT_SPECIALIST_CONTEXT_UNSUPPORTED"]
    context = leg.get("nfl_opportunity_downside_evidence")
    first = context.get("first_half") if isinstance(context, Mapping) else None
    if not isinstance(first, Mapping):
        return ["NFL_FIRST_HALF_OPPORTUNITY_EVIDENCE_MISSING"]
    seen = _time(first.get("observed_at_utc"))
    identity_fields = ("sport", "official_event_id", "official_player_id",
                       "stat_type", "side", "market_period", "settlement_basis")
    parent_seen = _time(context.get("observed_at_utc"))
    roster = leg.get("player_roster_evidence")
    roster_team = _text(roster.get("player_team_id")) if isinstance(roster, Mapping) else ""
    parent_team = _text(context.get("player_team_id"))
    first_team = _text(first.get("player_team_id"))
    if (seen is None or seen > as_of or seen >= start or parent_seen is None
            or seen < parent_seen or not _text(context.get("source_receipt_id"))
            or not roster_team or not parent_team or not first_team
            or roster_team != parent_team or first_team != parent_team
            or any(not _text(leg.get(k)) or not _text(first.get(k))
                   or not _text(context.get(k)) for k in identity_fields)
            or any(_text(first.get(k)).upper() != _text(leg.get(k)).upper()
                   or _text(context.get(k)).upper() != _text(leg.get(k)).upper()
                   for k in identity_fields)
            or _number(first.get("exact_line")) is None
            or _line_key(first.get("exact_line")) != _line_key(leg.get("exact_line"))
            or _line_key(context.get("exact_line")) != _line_key(leg.get("exact_line"))
            or not _text(first.get("source_receipt_id"))):
        return ["NFL_FIRST_HALF_IDENTITY_OR_CHRONOLOGY_UNVERIFIED"]
    reasons: list[str] = []
    first_role = _text(first.get("player_role")).upper()
    parent_role = _text(context.get("player_role")).upper()
    if not first_role or not parent_role:
        reasons.append("NFL_FIRST_HALF_PLAYER_ROLE_UNVERIFIED")
    elif first_role != parent_role:
        reasons.append("NFL_FIRST_HALF_ROLE_OR_QB_BINDING_MISMATCH")
    if receiving or passing:
        first_qb = _text(first.get("starting_qb_id"))
        parent_qb = _text(context.get("starting_qb_id"))
        if not first_qb or not parent_qb or first_qb != parent_qb:
            reasons.append("NFL_FIRST_HALF_ROLE_OR_QB_BINDING_MISMATCH")
    news = leg.get("news_evidence")
    if isinstance(news, Mapping) and news.get("material_change") is True:
        reviewed = _time(news.get("last_reviewed_at_utc"))
        if reviewed is None or seen < reviewed:
            reasons.append("NFL_FIRST_HALF_RESCENARIO_REQUIRED")
    exposure = first.get("expected_exposure_distribution")
    opportunity = first.get("opportunity_distribution")
    scripts = first.get("game_script_scenarios")

    def valid_quantiles(value: Any) -> bool:
        if not isinstance(value, Mapping):
            return False
        q10, q50, q90 = (_number(value.get(k), minimum=0) for k in ("p10", "p50", "p90"))
        return q10 is not None and q50 is not None and q90 is not None and q10 <= q50 <= q90

    if not valid_quantiles(exposure) or not _text(first.get("exposure_source_id")):
        reasons.append("NFL_FIRST_HALF_EXPOSURE_DISTRIBUTION_UNVERIFIED")
    if not valid_quantiles(opportunity) or not _text(first.get("opportunity_source_id")):
        reasons.append("NFL_FIRST_HALF_OPPORTUNITY_DISTRIBUTION_UNVERIFIED")
    if not isinstance(scripts, Mapping) or not _text(scripts.get("source_id")):
        reasons.append("NFL_FIRST_HALF_GAME_SCRIPT_SCENARIOS_UNVERIFIED")
    elif (not all(_number(scripts.get(k), minimum=0) is not None for k in ("leading", "neutral", "trailing"))
          or abs(sum(float(scripts[k]) for k in ("leading", "neutral", "trailing")) - 1.0) > 0.02):
        reasons.append("NFL_FIRST_HALF_GAME_SCRIPT_SCENARIOS_UNVERIFIED")

    if not _text(first.get("player_role")) or not _text(first.get("role_source_id")):
        reasons.append("NFL_FIRST_HALF_PLAYER_ROLE_UNVERIFIED")
    if first.get("quarterback_changed") is True and not _text(first.get("qb_conditioned_distribution_source_id")):
        reasons.append("NFL_FIRST_HALF_QB_CHANGE_CONDITIONING_MISSING")
    if first.get("role_changed") is True and not _text(first.get("role_conditioned_distribution_source_id")):
        reasons.append("NFL_FIRST_HALF_ROLE_CHANGE_CONDITIONING_MISSING")
    if first.get("material_inactive") is True and not _text(first.get("workload_reallocation_source_id")):
        reasons.append("NFL_FIRST_HALF_INACTIVE_REALLOCATION_MISSING")

    if receiving or passing:
        if (not _text(first.get("starting_qb_id")) or not _text(first.get("starting_qb_status"))
                or not _text(first.get("starting_qb_status_source_id"))):
            reasons.append("NFL_FIRST_HALF_STARTING_QB_UNVERIFIED")

    if receiving:
        for field in ("route_participation_distribution", "target_distribution", "catch_distribution"):
            distribution = first.get(field)
            invalid = not valid_quantiles(distribution)
            if field == "route_participation_distribution" and isinstance(distribution, Mapping):
                upper = _number(distribution.get("p90"), minimum=0)
                invalid = invalid or upper is None or upper > 1
            if invalid:
                reasons.append("NFL_FIRST_HALF_RECEIVING_" + field.upper() + "_UNVERIFIED")
        for field in (
            "route_participation_source_id", "target_distribution_source_id",
            "catch_distribution_source_id",
        ):
            if not _text(first.get(field)):
                reasons.append("NFL_FIRST_HALF_RECEIVING_SOURCE_MISSING")
        if stat in {"RECEIVING_YARDS", "REC_YDS"} and (
            not valid_quantiles(first.get("yards_per_catch_distribution"))
            or not _text(first.get("yards_per_catch_source_id"))
            or not _text(first.get("explosive_tail_scenario_source_id"))
        ):
            reasons.append("NFL_FIRST_HALF_RECEIVING_YARD_TAIL_UNVERIFIED")

    if passing:
        if _text(first.get("player_role")).upper() != "QB" or not _text(first.get("role_source_id")):
            reasons.append("NFL_FIRST_HALF_PASSING_ROLE_UNVERIFIED")
        if (not valid_quantiles(first.get("pass_attempt_distribution"))
                or not _text(first.get("pass_attempt_distribution_source_id"))):
            reasons.append("NFL_FIRST_HALF_PASS_ATTEMPT_DISTRIBUTION_UNVERIFIED")
        if (not valid_quantiles(first.get("pass_yards_per_attempt_distribution"))
                or not _text(first.get("pass_efficiency_source_id"))):
            reasons.append("NFL_FIRST_HALF_PASS_EFFICIENCY_DISTRIBUTION_UNVERIFIED")
        if not _text(first.get("protection_pressure_scenario_source_id")):
            reasons.append("NFL_FIRST_HALF_PASS_PROTECTION_SCENARIO_UNVERIFIED")

    if rushing:
        if not _text(first.get("player_role")) or not _text(first.get("role_source_id")):
            reasons.append("NFL_FIRST_HALF_RUSHING_ROLE_UNVERIFIED")
        if (not valid_quantiles(first.get("carry_distribution"))
                or not _text(first.get("carry_distribution_source_id"))):
            reasons.append("NFL_FIRST_HALF_CARRY_DISTRIBUTION_UNVERIFIED")
        if _text(first.get("player_role")).upper() == "QB":
            for field in ("designed_run_distribution_source_id", "scramble_distribution_source_id",
                          "pressure_to_scramble_source_id", "kneel_settlement_source_id"):
                if not _text(first.get(field)):
                    reasons.append("NFL_FIRST_HALF_QB_RUSH_COMPONENTS_UNVERIFIED")
                    break

    if touchdown:
        if not _text(first.get("player_role")) or not _text(first.get("role_source_id")):
            reasons.append("NFL_FIRST_HALF_TD_ROLE_UNVERIFIED")
        if (not valid_quantiles(first.get("red_zone_opportunity_distribution"))
                or not _text(first.get("red_zone_opportunity_source_id"))):
            reasons.append("NFL_FIRST_HALF_TD_OPPORTUNITY_DISTRIBUTION_UNVERIFIED")
    return list(dict.fromkeys(reasons))

def _player_blockers(leg: Mapping[str, Any], as_of: datetime, start: datetime) -> list[str]:
    if not _text(leg.get("official_player_id")):
        return ["PROP_PLAYER_ID_UNVERIFIED"]
    if not _text(leg.get("stat_type")):
        return ["PROP_STAT_ID_UNVERIFIED"]
    roster = leg.get("player_roster_evidence")
    if not isinstance(roster, Mapping):
        return ["PROP_ROSTER_EVIDENCE_MISSING"]
    seen = _time(roster.get("observed_at_utc"))
    if (seen is None or seen > as_of or seen >= start
            or not _text(roster.get("official_source_id"))
            or _text(roster.get("official_player_id")) != _text(leg.get("official_player_id"))
            or _text(roster.get("sport")).upper() != _text(leg.get("sport")).upper()
            or _text(roster.get("official_event_id")) != _text(leg.get("official_event_id"))
            or not _text(roster.get("player_team_id"))
            or _text(roster.get("player_team_id")) not in {
                _text(leg.get("home_team_id")), _text(leg.get("away_team_id"))
            }):
        return ["PROP_ROSTER_IDENTITY_OR_FRESHNESS_UNVERIFIED"]
    return []


def _opportunity_blockers(leg: Mapping[str, Any], as_of: datetime, start: datetime) -> list[str]:
    """Research-shape gate for workload and current availability, not a fitted forecast.

    A raw last-ten hit rate is not a workload distribution. All values here
    remain caller-supplied and unauthenticated; they can only block research.
    """
    evidence = leg.get("opportunity_evidence")
    if not isinstance(evidence, Mapping):
        return ["PROP_OPPORTUNITY_EVIDENCE_MISSING", "PROP_AVAILABILITY_NOT_CONFIRMED"]
    reasons: list[str] = []
    observed = _time(evidence.get("observed_at_utc"))
    if (observed is None or observed > as_of or observed >= start
            or _text(evidence.get("sport")).upper() != _text(leg.get("sport")).upper()
            or _text(evidence.get("official_event_id")) != _text(leg.get("official_event_id"))
            or _text(evidence.get("official_player_id")) != _text(leg.get("official_player_id"))
            or _text(evidence.get("stat_type")).upper() != _text(leg.get("stat_type")).upper()
            or not _text(evidence.get("source_receipt_id"))
            or not _text(evidence.get("lineup_scenario_source_id"))
            or not _text(evidence.get("role_source_id"))):
        reasons.append("PROP_OPPORTUNITY_IDENTITY_OR_FRESHNESS_UNVERIFIED")
    availability = _text(evidence.get("availability")).upper()
    if availability in {"OUT", "DNP", "RULED_OUT", "INACTIVE"}:
        reasons.append("PROP_PLAYER_RULED_OUT")
    elif availability != "ACTIVE_CONFIRMED":
        reasons.append("PROP_AVAILABILITY_NOT_CONFIRMED")
    expected = _number(evidence.get("expected_opportunities"), minimum=0)
    low = _number(evidence.get("opportunity_p10"), minimum=0)
    high = _number(evidence.get("opportunity_p90"), minimum=0)
    method = _text(evidence.get("forecast_method")).upper()
    if (not _text(evidence.get("opportunity_unit"))
            or not method or method in {"LAST_10", "LAST_10_HIT_RATE", "HIT_RATE_ONLY"}
            or expected is None or low is None or high is None
            or not low <= expected <= high):
        reasons.append("PROP_WORKLOAD_DISTRIBUTION_UNVERIFIED")
    # If availability changed after the workload snapshot, the previous
    # opportunities cannot be treated as a current pregame scenario.
    news = leg.get("news_evidence")
    if isinstance(news, Mapping) and news.get("material_change") is True:
        reviewed = _time(news.get("last_reviewed_at_utc"))
        if reviewed is None or observed is None or observed < reviewed:
            reasons.append("PROP_OPPORTUNITY_RESCENARIO_REQUIRED")
    # WOW-SI-20261130 SI-A: additive fail-closed when SI-shaped inputs are present.
    try:
        from v17.si_opportunity_adapter import si_opportunity_research_blockers
    except ImportError:  # pragma: no cover
        from si_opportunity_adapter import si_opportunity_research_blockers
    reasons.extend(si_opportunity_research_blockers(leg))
    return reasons


def _prizepicks_offer_binding(offer: Any) -> dict[str, str] | None:
    """Canonical exact lineup identity; missing pieces cannot match a payout.

    Not an independent provider authentication. The receipt must come from
    a separately verified current provider response before publication.
    """
    if not isinstance(offer, Mapping):
        return None
    result = {
        "source_receipt_id": _text(offer.get("source_receipt_id")),
        "sport": _text(offer.get("sport")).upper(),
        "official_event_id": _text(offer.get("official_event_id")),
        "official_player_id": _text(offer.get("official_player_id")),
        "stat_type": _text(offer.get("stat_type")).upper(),
        "direction": _text(offer.get("direction")).upper(),
        "exact_line": _line_key(offer.get("exact_line")),
        "projection_type": _text(offer.get("projection_type")).upper(),
    }
    return result if all(result.values()) else None


def _prizepicks_offer_blockers(
    leg: Mapping[str, Any], as_of: datetime, start: datetime,
) -> list[str]:
    """Check exact player/stat/side/line/tier bindings for a PrizePicks offer.

    The asserted offer and model receipt are not independently authenticated
    here. An apparent PASS never makes a bet/payout or certified model claim.
    """
    offer = leg.get("platform_offer")
    if not isinstance(offer, Mapping):
        return ["PRIZEPICKS_EXACT_OFFER_MISSING"]
    reasons: list[str] = []
    if (not _text(offer.get("source_receipt_id"))
            or _text(offer.get("platform")).upper() != "PRIZEPICKS"
            or _text(offer.get("sport")).upper() != _text(leg.get("sport")).upper()
            or _text(offer.get("official_event_id")) != _text(leg.get("official_event_id"))
            or _text(offer.get("official_player_id")) != _text(leg.get("official_player_id"))
            or _text(offer.get("stat_type")).upper() != _text(leg.get("stat_type")).upper()
            or _text(offer.get("direction")).upper() != _text(leg.get("side")).upper()
            or _line_key(offer.get("exact_line")) != _line_key(leg.get("exact_line"))):
        reasons.append("PRIZEPICKS_EXACT_OFFER_IDENTITY_MISMATCH")
    tier = _text(offer.get("projection_type")).upper()
    if tier not in {"STANDARD", "GOBLIN", "DEMON"}:
        reasons.append("PRIZEPICKS_PROJECTION_TYPE_UNVERIFIED")
    if _text(offer.get("status")).upper() != "ACTIVE":
        reasons.append("PRIZEPICKS_OFFER_NOT_ACTIVE")
    seen = _time(offer.get("captured_at_utc"))
    if (seen is None or seen > as_of or seen >= start
            or (as_of - seen).total_seconds() > 15 * 60):
        reasons.append("PRIZEPICKS_OFFER_STALE_OR_NOT_PREGAME")
    receipt = leg.get("sporting_receipt_binding")
    if not isinstance(receipt, Mapping):
        reasons.append("PRIZEPICKS_EXACT_MODEL_RECEIPT_MISSING")
    elif (not _text(receipt.get("immutable_prediction_id"))
          or _text(receipt.get("sport")).upper() != _text(leg.get("sport")).upper()
          or _text(receipt.get("official_event_id")) != _text(leg.get("official_event_id"))
          or _text(receipt.get("official_player_id")) != _text(leg.get("official_player_id"))
          or _text(receipt.get("stat_type")).upper() != _text(leg.get("stat_type")).upper()
          or _text(receipt.get("direction")).upper() != _text(leg.get("side")).upper()
          or _line_key(receipt.get("exact_line")) != _line_key(leg.get("exact_line"))
          or _time(receipt.get("frozen_at_utc")) is None
          or _time(receipt.get("frozen_at_utc")) > as_of
          or _time(receipt.get("frozen_at_utc")) >= start):
        reasons.append("PRIZEPICKS_EXACT_MODEL_RECEIPT_MISMATCH_RESCORING_REQUIRED")
    news = leg.get("news_evidence")
    if isinstance(news, Mapping) and news.get("material_change") is True:
        latest_news = _time(news.get("last_reviewed_at_utc"))
        frozen = _time(receipt.get("frozen_at_utc")) if isinstance(receipt, Mapping) else None
        expected_id = _text(news.get("new_model_receipt_id"))
        bound_id = _text(receipt.get("immutable_prediction_id")) if isinstance(receipt, Mapping) else ""
        if (latest_news is None or frozen is None or frozen < latest_news
                or not expected_id or expected_id != bound_id):
            reasons.append("PRIZEPICKS_MATERIAL_NEWS_PREDICTION_STALE")
    return reasons


def _prizepicks_lineup_blockers(
    slip: Mapping[str, Any], as_of: datetime, legs: list[Any],
) -> list[str]:
    """Fail closed unless the payout quote binds to *these exact offers*.

    Caller-supplied receipt metadata is research context, not authenticated
    payout evidence. An optimizer replacement invalidates the old lineup quote.
    """
    receipt = slip.get("platform_lineup_payout")
    if not isinstance(receipt, Mapping):
        return ["PRIZEPICKS_LINEUP_PAYOUT_CONTEXT_MISSING"]
    observed = _time(receipt.get("captured_at_utc"))
    actual_offers = [
        leg.get("platform_offer") if isinstance(leg, Mapping) else None
        for leg in legs
    ]
    actual_types = [
        _text(offer.get("projection_type")).upper() if isinstance(offer, Mapping) else ""
        for offer in actual_offers
    ]
    expected_bindings = [_prizepicks_offer_binding(offer) for offer in actual_offers]
    raw_bindings = receipt.get("ordered_offer_bindings")
    supplied_bindings = (
        [_prizepicks_offer_binding(item) for item in raw_bindings]
        if isinstance(raw_bindings, list) else []
    )
    offer_times = [
        _time(offer.get("captured_at_utc")) if isinstance(offer, Mapping) else None
        for offer in actual_offers
    ]
    starts = [
        _time(leg.get("event_start_utc")) if isinstance(leg, Mapping) else None
        for leg in legs
    ]
    if (not _text(receipt.get("source_receipt_id"))
            or _text(receipt.get("platform")).upper() != "PRIZEPICKS"
            or _text(receipt.get("structure")).upper() != _text(slip.get("structure")).upper()
            or type(receipt.get("leg_count")) is not int or receipt.get("leg_count") != len(legs)
            or receipt.get("projection_types") != actual_types
            or len(supplied_bindings) != len(legs)
            or any(binding is None for binding in expected_bindings + supplied_bindings)
            or supplied_bindings != expected_bindings
            or _number(receipt.get("gross_payout_multiple"), minimum=1.000001) is None
            or observed is None or observed > as_of
            or (as_of - observed).total_seconds() > 15 * 60
            or any(t is None or observed < t for t in offer_times)
            or any(t is None or observed >= t for t in starts)):
        return ["PRIZEPICKS_LINEUP_PAYOUT_CONTEXT_MISMATCH"]
    return []


def _longest_reception_blockers(leg: Mapping[str, Any], as_of: datetime, start: datetime) -> list[str]:
    """Hold research when a longest-reception tail scenario is unverified.

    One 24+ yard play wins the OVER; 1/7 last-game hit rates are insufficient
    to authorize a strong UNDER. Caller-supplied evidence remains untrusted,
    never a calibrated sporting probability or executable price.
    """
    sport = _text(leg.get("sport")).upper()
    stat = _text(leg.get("stat_type")).upper().replace(" ", "_")
    if sport != "NFL" or stat not in {
        "LONGEST_RECEPTION", "LONGEST_RECEPTION_YARDS", "LONGEST_REC",
        "LONGEST_REC_YDS", "LONGEST_RECEIVING_PLAY",
    }:
        return []
    context = leg.get("longest_reception_tail_evidence")
    if not isinstance(context, Mapping):
        return ["LONGEST_RECEPTION_TAIL_SCENARIOS_UNVERIFIED"]
    sources = (
        "route_depth_distribution_source_id",
        "explosive_target_source_id",
        "yards_after_catch_distribution_source_id",
        "opponent_coverage_source_id",
        "single_play_tail_scenario_source_id",
        "source_receipt_id",
    )
    seen = _time(context.get("observed_at_utc"))
    consistent = (
        all(_text(context.get(field)) for field in sources)
        and seen is not None and seen <= as_of and seen < start
        and _text(context.get("sport")).upper() == sport
        and _text(context.get("official_event_id")) == _text(leg.get("official_event_id"))
        and _text(context.get("official_player_id")) == _text(leg.get("official_player_id"))
        and _text(context.get("stat_type")).upper().replace(" ", "_") == stat
        and _line_key(context.get("exact_line")) == _line_key(leg.get("exact_line"))
        and _text(context.get("side")).upper() == _text(leg.get("side")).upper()
    )
    reasons: list[str] = []
    if not consistent:
        reasons.append("LONGEST_RECEPTION_TAIL_SCENARIOS_UNVERIFIED")
    if context.get("return_from_injury") is True:
        if not _text(context.get("return_to_play_workload_scenario_id")):
            reasons.append("LONGEST_RECEPTION_RETURN_TO_PLAY_SCENARIO_UNVERIFIED")
        news = leg.get("news_evidence")
        updated = _time(news.get("last_reviewed_at_utc")) if isinstance(news, Mapping) else None
        if updated is None or seen is None or seen < updated:
            reasons.append("LONGEST_RECEPTION_CONTEXT_STALE_AFTER_MATERIAL_NEWS")
    return reasons

def _news_blockers(leg: Mapping[str, Any], as_of: datetime, start: datetime) -> list[str]:
    news = leg.get("news_evidence")
    if not isinstance(news, Mapping):
        return ["NEWS_PREGAME_EVIDENCE_MISSING"]
    seen = _time(news.get("last_reviewed_at_utc"))
    if (seen is None or seen > as_of or seen >= start
            or not _text(news.get("independent_review_receipt_id"))
            or not _text(news.get("official_source_id"))
            or _text(news.get("sport")).upper() != _text(leg.get("sport")).upper()
            or _text(news.get("official_event_id")) != _text(leg.get("official_event_id"))):
        return ["NEWS_PREGAME_VERIFICATION_UNVERIFIED"]
    # A free-text receipt ID is not evidence that the fitted model saw the
    # post-change lineup/role. This is a downgrade-only, research-level shape
    # audit: even a passing caller-supplied receipt is NOT authenticated proof.
    if news.get("material_change") is True:
        receipt = news.get("new_model_receipt")
        if not isinstance(receipt, Mapping):
            return ["MATERIAL_NEWS_RESCORE_NOT_VERIFIED"]
        frozen = _time(receipt.get("frozen_at_utc"))
        if (not _text(news.get("new_model_receipt_id"))
                or _text(receipt.get("immutable_pregame_receipt_id")) != _text(news.get("new_model_receipt_id"))
                or not _text(receipt.get("fitted_model_hash"))
                or not _text(receipt.get("calibration_receipt_id"))
                or _text(receipt.get("consumed_news_review_receipt_id")) != _text(news.get("independent_review_receipt_id"))
                or frozen is None or frozen < seen or frozen > as_of or frozen >= start
                or _text(receipt.get("sport")).upper() != _text(leg.get("sport")).upper()
                or _text(receipt.get("official_event_id")) != _text(leg.get("official_event_id"))
                or _market(receipt.get("market_family")) != _market(leg.get("market_family"))
                or _text(receipt.get("market_period")).upper() != _text(leg.get("market_period")).upper()
                or _text(receipt.get("side")).upper() != _text(leg.get("side")).upper()
                or _text(receipt.get("settlement_basis")).upper() != _text(leg.get("settlement_basis")).upper()
                or _line_key(receipt.get("exact_line")) != _line_key(leg.get("exact_line"))):
            return ["MATERIAL_NEWS_RESCORE_NOT_VERIFIED"]
        market = _market(leg.get("market_family"))
        if market in _PROPS and (
                not _text(leg.get("official_player_id")) or not _text(leg.get("stat_type"))
                or _text(receipt.get("official_player_id")) != _text(leg.get("official_player_id"))
                or _text(receipt.get("stat_type")).upper() != _text(leg.get("stat_type")).upper()):
            return ["MATERIAL_NEWS_RESCORE_NOT_VERIFIED"]
        if market == "TEAM_TOTAL" and (
                not _text(leg.get("selected_team_id"))
                or _text(receipt.get("selected_team_id")) != _text(leg.get("selected_team_id"))):
            return ["MATERIAL_NEWS_RESCORE_NOT_VERIFIED"]
    return []


def _context_impact_blockers(leg: Mapping[str, Any]) -> list[str]:
    """Hold research candidates when event-wide news invalidation is pending.

    Never use caller-supplied flags as proof that a fitted scorer consumed the
    update. They may only downgrade the research card, not clear an invalidation.
    """
    impact = leg.get("context_change_impact")
    recommendation_status = _text(leg.get("research_recommendation_status"))
    impact_status = ""
    if isinstance(impact, Mapping):
        impact_status = _text(impact.get("impact_status"))
        if impact.get("research_invalidation_requested") is True:
            return ["CONTEXT_STALE_RECALC_REQUIRED"]
    # Neither caller-supplied assessment can clear the other. A newer
    # NO_MATERIAL_EVENT_RECEIPT is NOT a verified fitted rescore or a release
    # of an earlier peer-derived stale recommendation.
    stale_states = {
        "CONTEXT_STALE_RECALC_REQUIRED", "CONTEXT_UNRESOLVED_REVIEW_REQUIRED",
        "CONTEXT_MATERIAL_EVIDENCE_INVALID", "CONTEXT_RECEIPT_DIGEST_INVALID",
        "CONTEXT_EVENT_IDENTITY_OR_START_UNRESOLVED",
        "CONTEXT_EVIDENCE_EVENT_IDENTITY_MISMATCH", "CONTEXT_SPORT_NOT_MAPPED",
    }
    if recommendation_status in stale_states or impact_status in stale_states:
        return ["CONTEXT_STALE_RECALC_REQUIRED"]
    return []


def audit_research_slips(
    slips: Sequence[Mapping[str, Any]],
    *,
    as_of_utc: str,
    max_distinct_slips_per_leg: int = 1,
    max_distinct_slips_per_event: int = 2,
    max_standard_legs: int = _STANDARD_MAX_LEGS,
) -> dict[str, Any]:
    """Evaluate all proposed slips as one portfolio; input remains unchanged.

    No fields asserted by this audit are treated as externally authenticated.
    Missing research evidence is a HOLD; complete supplied evidence means
    'reviewable' only, never platform value, calibrated confidence, or execution.
    """
    at = _time(as_of_utc)
    if at is None:
        raise ValueError("RESEARCH_PREFLIGHT_AS_OF_INVALID")
    if max_distinct_slips_per_leg < 1 or max_distinct_slips_per_event < 1 or max_standard_legs < 2:
        raise ValueError("RESEARCH_PREFLIGHT_LIMIT_INVALID")
    seen_exact: dict[tuple[str, ...], set[str]] = {}
    seen_events: dict[tuple[str, str], set[str]] = {}
    seen_card_ids: set[str] = set()
    reports: list[dict[str, Any]] = []
    for idx, slip in enumerate(slips):
        if not isinstance(slip, Mapping):
            raise ValueError("RESEARCH_PREFLIGHT_SLIP_INVALID")
        slip_id = _text(slip.get("card_id")) or str(idx)
        legs = slip.get("legs")
        if not isinstance(legs, list):
            legs = []
        blockers = []
        card_warnings: list[str] = []
        if _text(slip.get("confidence_label")).upper() in _HIGH_CONFIDENCE_CLAIMS:
            blockers.append("SLIP_JOINT_CONFIDENCE_UNVERIFIED")
        if slip_id in seen_card_ids:
            blockers.append("RESEARCH_CARD_ID_DUPLICATE")
        seen_card_ids.add(slip_id)
        if len(legs) < 2:
            blockers.append("RESEARCH_SLIP_TOO_FEW_LEGS")
        if len(legs) > max_standard_legs:
            blockers.append("LONG_SLIP_JOINT_PROBABILITY_UNVERIFIED")
        event_counts: Counter = Counter()
        leg_reports = []
        for i, leg in enumerate(legs):
            if not isinstance(leg, Mapping):
                leg_reports.append({"index": i, "blockers": ["RESEARCH_LEG_INVALID"], "warnings": []})
                blockers.append("RESEARCH_LEG_INVALID")
                continue
            reasons: list[str] = _context_impact_blockers(leg)
            leg_warnings: list[str] = []
            if _text(leg.get("confidence_label")).upper() in _HIGH_CONFIDENCE_CLAIMS:
                reasons.append("RESEARCH_STRONG_CONFIDENCE_CLAIM_UNVERIFIED")
            identity = exact_key(leg)
            start = _time(leg.get("event_start_utc"))
            snapshot = _time(leg.get("source_snapshot_at_utc"))
            if identity is None or not _text(leg.get("source_snapshot_receipt_id")):
                reasons.append("CANONICAL_PREGAME_SOURCE_IDENTITY_MISSING")
            if start is None or snapshot is None or not snapshot <= at < start:
                reasons.append("PREGAME_CHRONOLOGY_UNVERIFIED")
            if _text(leg.get("market_family")).upper() not in _TOTALS | _PROPS | {"MONEYLINE", "ML", "POINT_SPREAD", "SPREAD"}:
                reasons.append("MARKET_FAMILY_UNSUPPORTED")
            market = _market(leg.get("market_family"))
            niche_research = classify_niche_prop(leg)
            if (niche_research["stat_type"] == "FIELD_GOALS_MADE_COMBO"
                    and _text(leg.get("sport")).upper() == "NFL"):
                # The fitted prop manifest has no dedicated first-quarter
                # two-kicker combo route. Never launder a combo into the
                # individual-player prop contract, even with a plausible quote.
                reasons.append("NFL_KICKER_COMBO_SPECIALIST_NOT_DECLARED")
                if market == "PLAYER_PROP":
                    reasons.append("NFL_KICKER_COMBO_NOT_SINGLE_PLAYER_PROP")
                reasons.extend("NICHE_" + gap for gap in niche_research["identity_gaps"])
            if market in _TOTALS | _PROPS | {"POINT_SPREAD", "SPREAD"} and _number(leg.get("exact_line")) is None:
                reasons.append("EXACT_LINE_MISSING")
            if not _text(leg.get("settlement_basis")):
                reasons.append("EXACT_SETTLEMENT_RULE_MISSING")
            if start is not None:
                reasons.extend(_fixture_blockers(leg, at, start))
                reasons.extend(_quote_blockers(leg, at, start))
                reasons.extend(_price_edge_blockers(leg, at, start))
                reasons.extend(_news_blockers(leg, at, start))
                card_platform = _text(slip.get("platform")).upper()
                leg_platform = _text(leg.get("platform")).upper()
                if card_platform and leg_platform and card_platform != leg_platform:
                    reasons.append("SLIP_CARD_LEG_PLATFORM_CONFLICT")
                if market in _PROPS:
                    reasons.extend(_opportunity_blockers(leg, at, start))
                    reasons.extend(_longest_reception_blockers(leg, at, start))
                    if card_platform == "PRIZEPICKS" or leg_platform == "PRIZEPICKS":
                        reasons.extend(_prizepicks_offer_blockers(leg, at, start))
                if market in _TOTALS:
                    reasons.extend(_total_blockers(leg, at, start))
                if market in _PROPS:
                    reasons.extend(_player_blockers(leg, at, start))
                    reasons.extend(_prop_context_blockers(leg, at, start))
                    reasons.extend(_dec09_prop_context_blockers(leg, at, start))
                    nfl_context_findings = _nfl_opportunity_downside_blockers(leg, at, start)
                    nfl_context_findings.extend(_nfl_opportunity_intelligence_blockers(leg, at, start))
                    nfl_context_findings.extend(_nfl_first_half_blockers(leg, at, start))
                    high_confidence_claim = (
                        _text(slip.get("confidence_label")).upper() in _HIGH_CONFIDENCE_CLAIMS
                        or _text(leg.get("confidence_label")).upper() in _HIGH_CONFIDENCE_CLAIMS
                    )
                    if high_confidence_claim:
                        reasons.extend(nfl_context_findings)
                    else:
                        leg_warnings.extend(nfl_context_findings)
            if identity:
                previous = seen_exact.setdefault(identity, set())
                if any(x != slip_id for x in previous) and len(previous) >= max_distinct_slips_per_leg:
                    reasons.append("CROSS_SLIP_DUPLICATE_THESIS_EXPOSURE")
                previous.add(slip_id)
                if identity[0] and identity[1]:
                    event_key = (identity[0], identity[1])
                    prior_cards = seen_events.setdefault(event_key, set())
                    if slip_id not in prior_cards and len(prior_cards) >= max_distinct_slips_per_event:
                        reasons.append("CROSS_SLIP_EVENT_HINGE_CONCENTRATION")
                    prior_cards.add(slip_id)
                    event_counts[event_key] += 1
            reasons = list(dict.fromkeys(reasons))
            leg_warnings = list(dict.fromkeys(leg_warnings))
            card_warnings.extend(leg_warnings)
            leg_reports.append({"index": i, "row_id": leg.get("row_id"),
                                "blockers": reasons, "warnings": leg_warnings, "research_only": True,
                                "niche_prop_research": niche_research,
                                "quote_independently_authenticated": False,
                                "news_independently_authenticated": False,
                                "model_probability_verified": False})
            blockers.extend(reasons)
        if (_text(slip.get("platform")).upper() == "PRIZEPICKS"
                or any(isinstance(l, Mapping) and _text(l.get("platform")).upper() == "PRIZEPICKS"
                       for l in legs)):
            blockers.extend(_prizepicks_lineup_blockers(slip, at, legs))
        # A requested 2x/3x/5x gross payout is a construction constraint,
        # not evidence that the platform actually offers that payout.
        # Only the existing exact-lineup PrizePicks receipt shape can
        # support a research comparison here; other platforms need their
        # own authenticated whole-card adapter. Never multiply leg prices.
        if "target_gross_payout_multiple" in slip:
            target = _number(slip.get("target_gross_payout_multiple"))
            is_pp = (_text(slip.get("platform")).upper() == "PRIZEPICKS"
                     or any(isinstance(l, Mapping) and
                            _text(l.get("platform")).upper() == "PRIZEPICKS"
                            for l in legs))
            if target not in (2.0, 3.0, 5.0):
                blockers.append("RESEARCH_PAYOUT_TARGET_INVALID")
            elif not is_pp or _prizepicks_lineup_blockers(slip, at, legs):
                blockers.append("RESEARCH_PAYOUT_TARGET_UNVERIFIED")
            else:
                quoted = _number(slip["platform_lineup_payout"].get("gross_payout_multiple"))
                if quoted is None or quoted < target:
                    blockers.append("RESEARCH_PAYOUT_TARGET_NOT_MET")
        if any(x > 1 for x in event_counts.values()):
            blockers.append("SAME_EVENT_JOINT_DEPENDENCE_UNVERIFIED")
        if len({exact_key(l) for l in legs if isinstance(l, Mapping)}) < len(legs):
            blockers.append("INTRA_SLIP_DUPLICATE_THESIS")
        blockers = sorted(set(blockers))
        reports.append({
            "card_id": slip_id,
            "status": "RESEARCH_HOLD" if blockers else "RESEARCH_CONTEXT_REVIEWABLE_UNCERTIFIED",
            "blockers": blockers,
            "warnings": sorted(set(card_warnings)),
            "legs": leg_reports,
            "niche_category_counts": dict(sorted(Counter(
                item["niche_prop_research"]["category"]
                for item in leg_reports if "niche_prop_research" in item
            ).items())),
            "can_publish_as_certified": False,
            "model_rescore_verified": False,
            "joint_probability": None,
            "joint_probability_certified": False,
            "executable_quote_verified": False,
            "can_execute": False,
        })
    return {
        "schema_version": "wow.v17.slip_research_preflight.v1",
        "status": "RESEARCH_HOLD" if any(r["blockers"] for r in reports) else "RESEARCH_CONTEXT_REVIEWABLE_UNCERTIFIED",
        "as_of_utc": at.isoformat(),
        "cards": reports,
        "warnings": [
            {"card_id": report["card_id"], "warnings": report["warnings"]}
            for report in reports if report.get("warnings")
        ],
        "cross_slip_exact_exposure_counts": {
            "|".join(key): len(value) for key, value in sorted(seen_exact.items())
        },
        "cross_slip_event_exposure_counts": {
            "|".join(key): len(value) for key, value in sorted(seen_events.items())
        },
        "research_only": True,
        "fitted_model_changed": False,
        "calibration_changed": False,
        "certified_sporting_probability": None,
        "joint_probability": None,
        "terminal_authority": TERMINAL_AUTHORITY,
        "prediction_authority": False,
        "can_execute": False,
    }
