"""WOW-SI-20261130 SI-A: sport-agnostic dynamic opportunity contract.

Research/feature contract only. Does not publish probability, does not replace
any controlling specialist, and never invents missing inputs. True numeric
zero is distinct from missing/unavailable evidence.

can_execute=false. V17_TERMINAL_REDUCER remains sole terminal authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, Mapping, Sequence

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"

MODEL_INPUTS_INSUFFICIENT = "MODEL_INPUTS_INSUFFICIENT"
OPPORTUNITY_INPUTS_READY = "OPPORTUNITY_INPUTS_READY"
CROSS_SPORT_CONTRACT_READY = "CROSS_SPORT_CONTRACT_READY"
CROSS_SPORT_CONTRACT_HOLD = "CROSS_SPORT_CONTRACT_HOLD"

CROSS_SPORT_OPPORTUNITY_SCHEMAS: dict[str, dict[str, Any]] = {
    "NBA": {
        "priority_tier": "P0",
        "required_metrics": ("minutes", "rotation", "usage", "potential_assists", "rebound_chances"),
        "supported_markets": ("PRA", "POINTS", "REBOUNDS", "ASSISTS", "THREE_POINTERS", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "PARTIAL_PREGAME_SNAPSHOTS_VERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_AND_FORWARD_SHADOW",
    },
    "WNBA": {
        "priority_tier": "P2",
        "required_metrics": ("minutes", "rotation", "usage", "potential_assists", "rebound_chances"),
        "supported_markets": ("PRA", "POINTS", "REBOUNDS", "ASSISTS", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_CORPUS",
    },
    "NFL": {
        "priority_tier": "P0",
        "required_metrics": ("snaps", "routes", "targets", "carries", "red_zone_usage"),
        "supported_markets": ("ANYTIME_TD", "RECEIVING_YARDS", "RUSHING_YARDS", "PASSING_YARDS", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "PREGAME_SNAPSHOTS_VERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_AND_FORWARD_SHADOW",
    },
    "NCAAF": {
        "priority_tier": "P1",
        "required_metrics": ("snaps", "routes", "targets", "carries", "red_zone_usage"),
        "supported_markets": ("ANYTIME_TD", "RECEIVING_YARDS", "RUSHING_YARDS", "PASSING_YARDS", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_AND_FORWARD_SETTLED",
    },
    "NHL": {
        "priority_tier": "P0",
        "required_metrics": ("ice_time", "line_assignments", "power_play_usage", "shot_attempts"),
        "supported_markets": ("POINTS", "ASSISTS", "SHOTS_ON_GOAL", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_AND_FORWARD_SETTLED",
    },
    "NCAAB": {
        "priority_tier": "P1",
        "required_metrics": ("rotation", "minutes_volatility", "pace", "foul_risk"),
        "supported_markets": ("PRA", "POINTS", "REBOUNDS", "ASSISTS", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_AND_FORWARD_SETTLED",
    },
    "MLB": {
        "priority_tier": "P2",
        "required_metrics": ("lineup_position", "plate_appearances", "pitch_count", "bullpen_exposure"),
        "supported_markets": ("PITCHER_STRIKEOUTS", "PITCHING_OUTS", "PLATE_APPEARANCES", "STRIKES_THROWN", "BALLS_THROWN", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "PREGAME_SNAPSHOTS_VERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_CORPUS",
    },
    "SOCCER": {
        "priority_tier": "P1",
        "required_metrics": ("starting_xi", "minutes", "tactical_roles", "set_pieces"),
        "supported_markets": ("SHOTS", "SHOTS_ON_TARGET", "ASSISTS", "GOALS", "OUTRIGHT_WINNER", "1X2", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_AND_FORWARD_SETTLED_1X2",
    },
    "TENNIS": {
        "priority_tier": "P2",
        "required_metrics": ("surface", "serve", "return_metrics", "match_duration"),
        "supported_markets": ("ACES", "GAMES_WON", "TOTAL_GAMES", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "VERIFIED_HISTORICAL_CORPUS",
    },
    "GOLF": {
        "priority_tier": "P2",
        "required_metrics": ("course_fit", "conditions", "expected_rounds"),
        "supported_markets": ("BIRDIES_OR_BETTER", "ROUND_SCORE", "FINISHING_POSITION", "OUTRIGHT_WINNER"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
    },
    "MMA": {
        "priority_tier": "P2",
        "required_metrics": ("matchup_style", "pace", "expected_duration"),
        "supported_markets": ("SIGNIFICANT_STRIKES", "TAKEDOWNS", "FIGHT_MINUTES", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
    },
    "BOXING": {
        "priority_tier": "P2",
        "required_metrics": ("matchup_style", "pace", "expected_duration"),
        "supported_markets": ("PUNCHES_LANDED", "ROUNDS_FOUGHT", "OUTRIGHT_WINNER", "MONEYLINE"),
        "schema_implemented": True,
        "verified_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
        "team_event_source_coverage": "SCHEMA_ONLY_SOURCE_UNVERIFIED",
    },
}


def build_sport_opportunity_readiness_summary() -> dict[str, Any]:
    """Return the priority-tiered 12-sport opportunity intelligence readiness summary."""
    sports: dict[str, dict[str, Any]] = {}
    for sport, spec in CROSS_SPORT_OPPORTUNITY_SCHEMAS.items():
        feat_contracts = SPORT_OPPORTUNITY_FEATURE_CONTRACTS.get(sport, {})
        sports[sport] = {
            "priority_tier": spec["priority_tier"],
            "schema_implemented": bool(spec["schema_implemented"]),
            "verified_source_coverage": spec["verified_source_coverage"],
            "team_event_source_coverage": spec["team_event_source_coverage"],
            "required_metrics": list(spec["required_metrics"]),
            "supported_markets": list(spec["supported_markets"]),
            "feature_contract_count": len(feat_contracts),
            "available_source_features": sorted(k for k, v in feat_contracts.items() if v["source_available"]),
            "blocked_source_features": sorted(k for k, v in feat_contracts.items() if not v["source_available"]),
        }
    return {
        "sport_count": len(sports),
        "sports": sports,
        "can_execute": False,
        "probability_publishable": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }


def _fspec(permitted_source: str, observation_kind: str, source_available: bool, blocker_code: str | None = None) -> dict[str, Any]:
    return {
        "permitted_source": permitted_source,
        "observation_kind": observation_kind,  # OBSERVED_FACT | ESTIMATED_OPPORTUNITY
        "source_available": source_available,
        "blocker_code": None if source_available else (blocker_code or "OPPORTUNITY_SOURCE_UNAVAILABLE_BLOCKER"),
    }


SPORT_OPPORTUNITY_FEATURE_CONTRACTS: dict[str, dict[str, dict[str, Any]]] = {
    "NBA": {
        "confirmed_rotations": _fspec("ESPN_NBA_INJURY_AND_LINEUPS", "OBSERVED_FACT", True),
        "minutes_redistribution": _fspec("NBA_PREGAME_BOX_AND_ON_OFF", "ESTIMATED_OPPORTUNITY", True),
        "usage_rate": _fspec("NBA_PREGAME_BOX_AND_ON_OFF", "OBSERVED_FACT", True),
        "potential_assists": _fspec("NBA_TRACKING_FEED_PENDING", "ESTIMATED_OPPORTUNITY", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:NBA_POTENTIAL_ASSISTS"),
        "rebound_opportunities": _fspec("NBA_TRACKING_FEED_PENDING", "ESTIMATED_OPPORTUNITY", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:NBA_REBOUND_CHANCES"),
        "trades_and_debut_effects": _fspec("ESPN_NBA_ROSTER_TRANSACTIONS", "OBSERVED_FACT", True),
    },
    "NFL": {
        "snap_share": _fspec("NFLVERSE_SNAP_COUNTS", "OBSERVED_FACT", True),
        "routes_run": _fspec("NFLVERSE_PARTICIPATION_PENDING", "ESTIMATED_OPPORTUNITY", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:NFL_ROUTES"),
        "target_share": _fspec("NFLVERSE_PLAYER_STATS", "OBSERVED_FACT", True),
        "carries": _fspec("NFLVERSE_PLAYER_STATS", "OBSERVED_FACT", True),
        "red_zone_usage": _fspec("NFLVERSE_PBP_ARCHIVE", "OBSERVED_FACT", True),
        "offensive_line_continuity": _fspec("ESPN_NFL_INJURY_ROSTER", "OBSERVED_FACT", True),
        "game_script": _fspec("WOW_NFL_TEAM_EVENT_PRIOR", "ESTIMATED_OPPORTUNITY", True),
    },
    "NHL": {
        "starting_goalies": _fspec("NHL_PUBLIC_WEB_API_GAMECENTER", "OBSERVED_FACT", True),
        "ice_time": _fspec("NHL_PUBLIC_WEB_API_BOXSCORE", "OBSERVED_FACT", True),
        "line_combinations": _fspec("NHL_LINEUP_FEED_PENDING", "OBSERVED_FACT", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:NHL_LINE_COMBOS"),
        "power_play_assignments": _fspec("NHL_PUBLIC_WEB_API_BOXSCORE", "OBSERVED_FACT", True),
        "rest_and_b2b": _fspec("NHL_PUBLIC_WEB_API_SCHEDULE", "OBSERVED_FACT", True),
        "shot_opportunities": _fspec("NHL_PUBLIC_WEB_API_BOXSCORE", "ESTIMATED_OPPORTUNITY", True),
    },
    "NCAAB": {
        "opponent_adjusted_efficiency": _fspec("SPORTSDATAVERSE_ESPN_MBB", "ESTIMATED_OPPORTUNITY", True),
        "rotation_continuity": _fspec("SPORTSDATAVERSE_ESPN_MBB", "OBSERVED_FACT", True),
        "pace": _fspec("SPORTSDATAVERSE_ESPN_MBB", "OBSERVED_FACT", True),
        "travel_load": _fspec("SPORTSDATAVERSE_ESPN_MBB_SCHEDULE", "OBSERVED_FACT", True),
        "schedule_strength": _fspec("SPORTSDATAVERSE_ESPN_MBB", "ESTIMATED_OPPORTUNITY", True),
    },
    "NCAAF": {
        "quarterback_availability": _fspec("CFBD_ROSTER_AND_INJURY", "OBSERVED_FACT", True),
        "offensive_efficiency": _fspec("CFBD_GAMES_AND_STATS", "OBSERVED_FACT", True),
        "roster_changes": _fspec("CFBD_ROSTER", "OBSERVED_FACT", True),
        "opponent_strength": _fspec("CFBD_GAMES", "ESTIMATED_OPPORTUNITY", True),
        "game_script": _fspec("WOW_NCAAF_TEAM_EVENT_PRIOR", "ESTIMATED_OPPORTUNITY", True),
    },
    "SOCCER": {
        "expected_goals": _fspec("SOCCER_XG_FEED_PENDING", "ESTIMATED_OPPORTUNITY", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:SOCCER_XG"),
        "expected_goals_against": _fspec("SOCCER_XG_FEED_PENDING", "ESTIMATED_OPPORTUNITY", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:SOCCER_XGA"),
        "confirmed_lineups": _fspec("FOOTBALL_DATA_ORG_V4", "OBSERVED_FACT", True),
        "fatigue_schedule": _fspec("OPENFOOTBALL_CC0_AND_FD_ORG", "OBSERVED_FACT", True),
        "finishing_regression": _fspec("OPENFOOTBALL_CC0_RESULTS_V1", "ESTIMATED_OPPORTUNITY", True),
        "draw_probability_context": _fspec("OPENFOOTBALL_CC0_RESULTS_V1", "ESTIMATED_OPPORTUNITY", True),
    },
    "MLB": {
        "pitch_count": _fspec("MLB_STATSAPI_GAMELOG", "OBSERVED_FACT", True),
        "workload_recent_pitches": _fspec("MLB_STATSAPI_GAMELOG", "OBSERVED_FACT", True),
        "strikeout_opportunities": _fspec("MLB_STATSAPI_BATTERS_FACED", "ESTIMATED_OPPORTUNITY", True),
        "opponent_contact_rates": _fspec("MLB_STATSAPI_TEAM_BATTING", "OBSERVED_FACT", True),
        "bullpen_exposure": _fspec("MLB_STATSAPI_BULLPEN_USAGE", "OBSERVED_FACT", True),
    },
    "WNBA": {
        "minutes": _fspec("ESPN_WNBA_BOXSCORE", "OBSERVED_FACT", True),
        "rotation_stability": _fspec("ESPN_WNBA_BOXSCORE", "ESTIMATED_OPPORTUNITY", True),
        "usage": _fspec("ESPN_WNBA_BOXSCORE", "OBSERVED_FACT", True),
        "rest": _fspec("ESPN_WNBA_SCHEDULE", "OBSERVED_FACT", True),
    },
    "TENNIS": {
        "surface_adjusted_performance": _fspec("TENNIS_MAIN_TOUR_RESULTS", "ESTIMATED_OPPORTUNITY", True),
        "serve_return_strength": _fspec("TENNIS_MATCH_STATS_PENDING", "OBSERVED_FACT", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:TENNIS_SERVE_RETURN"),
        "fatigue": _fspec("TENNIS_MAIN_TOUR_SCHEDULE", "OBSERVED_FACT", True),
        "opponent_quality": _fspec("TENNIS_MAIN_TOUR_RESULTS", "ESTIMATED_OPPORTUNITY", True),
    },
    "GOLF": {
        "course_fit": _fspec("GOLF_SOURCE_UNVERIFIED", "ESTIMATED_OPPORTUNITY", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:GOLF_COURSE_FIT"),
        "strokes_gained": _fspec("GOLF_SOURCE_UNVERIFIED", "OBSERVED_FACT", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:GOLF_STROKES_GAINED"),
        "field_strength": _fspec("GOLF_SOURCE_UNVERIFIED", "ESTIMATED_OPPORTUNITY", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:GOLF_FIELD_STRENGTH"),
        "conditions": _fspec("GOLF_SOURCE_UNVERIFIED", "OBSERVED_FACT", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:GOLF_CONDITIONS"),
    },
    "MMA": {
        "opponent_adjusted_striking": _fspec("MMA_SOURCE_UNVERIFIED", "ESTIMATED_OPPORTUNITY", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:MMA_STRIKING"),
        "grappling": _fspec("MMA_SOURCE_UNVERIFIED", "OBSERVED_FACT", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:MMA_GRAPPLING"),
        "pace": _fspec("MMA_SOURCE_UNVERIFIED", "OBSERVED_FACT", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:MMA_PACE"),
        "matchup_characteristics": _fspec("MMA_SOURCE_UNVERIFIED", "ESTIMATED_OPPORTUNITY", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:MMA_MATCHUP"),
    },
    "BOXING": {
        "opponent_quality": _fspec("BOXING_SOURCE_UNVERIFIED", "ESTIMATED_OPPORTUNITY", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:BOXING_OPPONENT_QUALITY"),
        "activity": _fspec("BOXING_SOURCE_UNVERIFIED", "OBSERVED_FACT", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:BOXING_ACTIVITY"),
        "style_matchup": _fspec("BOXING_SOURCE_UNVERIFIED", "ESTIMATED_OPPORTUNITY", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:BOXING_STYLE_MATCHUP"),
        "weight_class_context": _fspec("BOXING_SOURCE_UNVERIFIED", "OBSERVED_FACT", False, "OPPORTUNITY_SOURCE_UNAVAILABLE:BOXING_WEIGHT_CLASS"),
    },
}


def validate_opportunity_feature_observations(
    sport: str,
    observations: Sequence[Mapping[str, Any]],
    *,
    forecast_cutoff_utc: str,
) -> dict[str, Any]:
    """Validate sport-specific feature observations against permitted sources and pregame cutoff.

    Distinguishes OBSERVED_FACT vs ESTIMATED_OPPORTUNITY, rejects fabricated values for
    unavailable sources (emitting typed blockers instead), rejects future/contradictory
    records, and preserves source-rights restrictions.
    """
    norm_sport = _SPORT_ALIASES.get(str(sport or "").strip().upper(), str(sport or "").strip().upper())
    contracts = SPORT_OPPORTUNITY_FEATURE_CONTRACTS.get(norm_sport)
    cutoff = _parse_utc(forecast_cutoff_utc)
    if contracts is None:
        return {
            "status": CROSS_SPORT_CONTRACT_HOLD,
            "sport": norm_sport or None,
            "accepted_features": {},
            "typed_blockers": ["OPPORTUNITY_SPORT_UNSUPPORTED"],
            "can_execute": False,
            "probability_publishable": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        }
    if cutoff is None:
        return {
            "status": CROSS_SPORT_CONTRACT_HOLD,
            "sport": norm_sport,
            "accepted_features": {},
            "typed_blockers": ["OPPORTUNITY_FORECAST_CUTOFF_INVALID"],
            "can_execute": False,
            "probability_publishable": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        }

    accepted: dict[str, dict[str, Any]] = {}
    blockers: list[str] = []
    seen_vals: dict[str, Any] = {}

    for obs in observations:
        if not isinstance(obs, Mapping):
            blockers.append("OPPORTUNITY_OBSERVATION_SHAPE_INVALID")
            continue
        fname = str(obs.get("feature_name") or "").strip().lower()
        spec = contracts.get(fname)
        if spec is None:
            blockers.append(f"OPPORTUNITY_FEATURE_UNREGISTERED:{fname or 'EMPTY'}")
            continue
        if not spec["source_available"]:
            blockers.append(str(spec["blocker_code"]))
            continue
        if obs.get("source_rights_authorized") is not True:
            blockers.append(f"OPPORTUNITY_SOURCE_RIGHTS_UNVERIFIED:{fname}")
            continue
        if obs.get("is_synthetic_substitute") is True:
            blockers.append(f"OPPORTUNITY_FABRICATED_VALUE_REJECTED:{fname}")
            continue
        kind = str(obs.get("observation_kind") or "").strip().upper()
        if kind not in {"OBSERVED_FACT", "ESTIMATED_OPPORTUNITY"} or kind != spec["observation_kind"]:
            blockers.append(f"OPPORTUNITY_OBSERVATION_KIND_MISMATCH:{fname}")
            continue
        avail = _parse_utc(obs.get("available_at_utc"))
        if avail is None or avail >= cutoff:
            blockers.append(f"OPPORTUNITY_PREGAME_AVAILABILITY_VIOLATION:{fname}")
            continue
        val = obs.get("value")
        if fname in seen_vals and seen_vals[fname] != val:
            blockers.append(f"OPPORTUNITY_CONTRADICTORY_VALUE:{fname}")
            accepted.pop(fname, None)
            continue
        seen_vals[fname] = val
        accepted[fname] = {
            "value": val,
            "observation_kind": kind,
            "permitted_source": spec["permitted_source"],
            "available_at_utc": avail.isoformat(),
            "missingness": str(obs.get("missingness") or "COMPLETE").strip().upper(),
        }

    blockers = sorted(set(blockers))
    return {
        "status": CROSS_SPORT_CONTRACT_READY if (accepted and not blockers) else CROSS_SPORT_CONTRACT_HOLD,
        "sport": norm_sport,
        "accepted_features": accepted,
        "typed_blockers": blockers,
        "can_execute": False,
        "probability_publishable": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }

_SPORT_ALIASES = {"PGA": "GOLF", "CBB": "NCAAB", "CFB": "NCAAF"}
_FRESHNESS_VALID = frozenset({"FRESH", "STALE", "EXPIRED", "UNKNOWN"})
_MISSINGNESS_VALID = frozenset({"COMPLETE", "PARTIAL_NON_CRITICAL", "MISSING_REQUIRED", "GENUINE_ZERO"})


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _is_hex64(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def validate_cross_sport_opportunity_contract(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate cross-sport opportunity intelligence under the shared fail-closed contract.

    Distinguishes implemented schema support from verified live source coverage,
    rejects contradictory/future information, and explicitly holds unsupported
    sports or markets. Research/feature contract only (can_execute=False).
    """
    body = payload if isinstance(payload, Mapping) else {}
    raw_sport = str(body.get("sport") or "").strip().upper()
    sport = _SPORT_ALIASES.get(raw_sport, raw_sport)
    spec = CROSS_SPORT_OPPORTUNITY_SCHEMAS.get(sport)
    blockers: list[str] = []

    if spec is None:
        return {
            "status": CROSS_SPORT_CONTRACT_HOLD,
            "sport": sport or None,
            "schema_implemented": False,
            "verified_source_coverage": "UNSUPPORTED_SPORT",
            "blockers": ["OPPORTUNITY_SPORT_UNSUPPORTED"],
            "probability_publishable": False,
            "can_execute": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        }

    market = str(body.get("market_applicability") or "").strip().upper()
    if not market or market not in spec["supported_markets"]:
        blockers.append("OPPORTUNITY_MARKET_UNSUPPORTED")

    for req_str in ("participant_id", "event_id", "team_regime", "role_regime", "source_id"):
        if not str(body.get(req_str) or "").strip():
            blockers.append(f"OPPORTUNITY_MISSING:{req_str}")

    if not _is_hex64(body.get("source_provenance_sha256")):
        blockers.append("OPPORTUNITY_SOURCE_PROVENANCE_INVALID")
    if body.get("source_rights_authorized") is not True:
        blockers.append("OPPORTUNITY_SOURCE_RIGHTS_UNVERIFIED")

    observed = _parse_utc(body.get("observed_at_utc"))
    available = _parse_utc(body.get("available_at_utc"))
    cutoff = _parse_utc(body.get("forecast_cutoff_utc"))
    if observed is None or available is None or cutoff is None:
        blockers.append("OPPORTUNITY_TIMESTAMP_INVALID")
    else:
        if observed > available:
            blockers.append("OPPORTUNITY_CHRONOLOGY_CONTRADICTION")
        if observed > cutoff or available > cutoff:
            blockers.append("OPPORTUNITY_FUTURE_INFORMATION_REJECTED")

    freshness = str(body.get("freshness_status") or "").strip().upper()
    if freshness not in _FRESHNESS_VALID:
        blockers.append("OPPORTUNITY_FRESHNESS_INVALID")
    elif freshness in {"STALE", "EXPIRED"}:
        blockers.append(f"OPPORTUNITY_FRESHNESS_{freshness}")

    missingness = str(body.get("missingness_classification") or "").strip().upper()
    if missingness not in _MISSINGNESS_VALID:
        blockers.append("OPPORTUNITY_MISSINGNESS_CLASSIFICATION_INVALID")
    elif missingness == "MISSING_REQUIRED":
        blockers.append("OPPORTUNITY_REQUIRED_EVIDENCE_MISSING")

    uncertainty = body.get("uncertainty")
    if not isinstance(uncertainty, Mapping) or not uncertainty:
        blockers.append("OPPORTUNITY_UNCERTAINTY_MISSING")

    # Reject contradictory duplicate observations if caller supplies observation_records
    records = body.get("observation_records")
    if isinstance(records, Sequence) and not isinstance(records, (str, bytes)):
        seen_obs: dict[tuple[str, str], Any] = {}
        for rec in records:
            if not isinstance(rec, Mapping):
                blockers.append("OPPORTUNITY_RECORD_SHAPE_INVALID")
                continue
            key = (str(rec.get("participant_id") or "").strip(), str(rec.get("metric") or "").strip())
            val = rec.get("value")
            if key in seen_obs and seen_obs[key] != val:
                blockers.append(f"OPPORTUNITY_CONTRADICTORY_RECORD:{key[0]}:{key[1]}")
            seen_obs[key] = val

    metrics = body.get("sport_metrics")
    missing_metrics: list[str] = []
    if not isinstance(metrics, Mapping):
        missing_metrics = list(spec["required_metrics"])
        blockers.append("OPPORTUNITY_SPORT_METRICS_MISSING")
    else:
        for m in spec["required_metrics"]:
            if m not in metrics or metrics.get(m) is None:
                missing_metrics.append(m)
        if missing_metrics:
            blockers.extend(f"OPPORTUNITY_METRIC_MISSING:{m}" for m in missing_metrics)

    blockers = sorted(set(blockers))
    ready = not blockers
    return {
        "status": CROSS_SPORT_CONTRACT_READY if ready else CROSS_SPORT_CONTRACT_HOLD,
        "sport": sport,
        "market_applicability": market,
        "participant_id": str(body.get("participant_id") or "").strip() or None,
        "event_id": str(body.get("event_id") or "").strip() or None,
        "team_regime": str(body.get("team_regime") or "").strip() or None,
        "role_regime": str(body.get("role_regime") or "").strip() or None,
        "schema_implemented": True,
        "verified_source_coverage": spec["verified_source_coverage"],
        "required_metrics": list(spec["required_metrics"]),
        "missing_metrics": missing_metrics,
        "freshness_status": freshness or None,
        "missingness_classification": missingness or None,
        "blockers": blockers,
        "probability_publishable": False,
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }

RequiredField = Literal[
    "role_state",
    "expected_minutes_or_workload",
    "lineup_state",
    "teammate_displacement",
]

REQUIRED_FIELDS: tuple[RequiredField, ...] = (
    "role_state",
    "expected_minutes_or_workload",
    "lineup_state",
    "teammate_displacement",
)


@dataclass(frozen=True)
class OpportunityField:
    name: RequiredField
    present: bool
    value: Any = None
    is_genuine_zero: bool = False
    source_digest: str | None = None


@dataclass(frozen=True)
class OpportunityAssessment:
    status: str
    missing_fields: tuple[str, ...]
    fields: tuple[OpportunityField, ...]
    can_execute: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "missing_fields": list(self.missing_fields),
            "fields": [
                {
                    "name": f.name,
                    "present": f.present,
                    "value": f.value,
                    "is_genuine_zero": f.is_genuine_zero,
                    "source_digest": f.source_digest,
                }
                for f in self.fields
            ],
            "can_execute": False,
        }


def _normalize_field(name: RequiredField, raw: Mapping[str, Any] | None) -> OpportunityField:
    if not isinstance(raw, Mapping):
        return OpportunityField(name=name, present=False)
    if "value" not in raw and "is_genuine_zero" not in raw:
        return OpportunityField(name=name, present=False)
    value = raw.get("value")
    is_zero = bool(raw.get("is_genuine_zero"))
    if value is None and not is_zero:
        return OpportunityField(name=name, present=False)
    digest = raw.get("source_digest")
    if digest is not None and (not isinstance(digest, str) or not digest.strip()):
        return OpportunityField(name=name, present=False)
    return OpportunityField(
        name=name,
        present=True,
        value=0 if is_zero and value is None else value,
        is_genuine_zero=is_zero or value == 0,
        source_digest=digest if isinstance(digest, str) else None,
    )


def assess_opportunity_inputs(payload: Mapping[str, Any] | None) -> OpportunityAssessment:
    """Fail closed when any required opportunity input is missing.

    A genuine zero (e.g. zero expected minutes after certified DNP evidence)
    is admissible. An omitted field or null without is_genuine_zero is not.
    """
    body = payload if isinstance(payload, Mapping) else {}
    fields = tuple(_normalize_field(name, body.get(name) if isinstance(body.get(name), Mapping) else None) for name in REQUIRED_FIELDS)
    missing = tuple(f.name for f in fields if not f.present)
    if missing:
        return OpportunityAssessment(
            status=MODEL_INPUTS_INSUFFICIENT,
            missing_fields=missing,
            fields=fields,
        )
    return OpportunityAssessment(
        status=OPPORTUNITY_INPUTS_READY,
        missing_fields=(),
        fields=fields,
    )


__all__ = [
    "CAN_EXECUTE",
    "PROBABILITY_PUBLISHABLE",
    "TERMINAL_AUTHORITY",
    "MODEL_INPUTS_INSUFFICIENT",
    "OPPORTUNITY_INPUTS_READY",
    "CROSS_SPORT_CONTRACT_READY",
    "CROSS_SPORT_CONTRACT_HOLD",
    "CROSS_SPORT_OPPORTUNITY_SCHEMAS",
    "REQUIRED_FIELDS",
    "OpportunityAssessment",
    "OpportunityField",
    "RequiredField",
    "assess_opportunity_inputs",
    "validate_cross_sport_opportunity_contract",
]
