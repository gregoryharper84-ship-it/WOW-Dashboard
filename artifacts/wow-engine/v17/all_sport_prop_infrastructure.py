"""Sport-agnostic V17 player/scalar prop infrastructure inventory and adapters.

This module reuses the existing fitted-model registries, hydration router,
forward-evidence collectors, settlement overlays, and lifecycle assessor. It
does not train, calibrate, certify, promote, publish, or execute a prop model.

A shared infrastructure report never upgrades a route to PRODUCTION_REGISTERED.
Unsupported sports remain explicit typed HOLDs. ``can_execute`` is always false.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from math import isfinite, log
from typing import Any, Iterable, Mapping, Sequence

from calibration import PHASE_B_MIN_N

from v17.cross_sport_certification_inventory import CERTIFICATION_SPORTS
from v17.nba_prop_auto_hydration import nba_prop_pregame_sources_ready
from v17.prop_capability_manifest import (
    BUILD_REQUIRED,
    DECLARED_PROP_LANES,
    normalize_prop_sport,
    normalize_prop_stat,
)
from v17.prop_route_lifecycle import FEATURE_SCHEMA_VERSION, hydration_route_registered
from v17.prop_universal_forward_evidence import (
    COLLECTOR_FANTASY,
    COLLECTOR_GENERIC,
    COLLECTOR_SEPARATE,
    COLLECTOR_STRIKEOUT,
)

CAN_EXECUTE = False
STAGE_SUCCESS = "SUCCESS"
STAGE_FAILURE = "FAILURE"
STAGE_HOLD = "HOLD"
LIFECYCLE_STAGES = (
    "OFFICIAL_EVENT_AND_PLAYER_IDENTITY",
    "POINT_IN_TIME_PREGAME_EVIDENCE",
    "EXACT_PROP_AND_LINE_VALIDATION",
    "FITTED_SPECIALIST_ROUTING",
    "SCORING_AND_CALIBRATION",
    "CALIBRATED_LOWER_BOUND_PRESERVATION",
    "IMMUTABLE_PREDICTION_PERSISTENCE",
    "OFFICIAL_OUTCOME_SETTLEMENT",
    "EXACT_ONCE_RECONCILIATION",
    "FORWARD_CALIBRATION_EVIDENCE",
    "INDEPENDENT_CERTIFICATION_HANDOFF",
    "TERMINAL_REDUCER_RECEIPT",
)

THIN_SAMPLE = "THIN_SAMPLE_HOLD"
CHRONOLOGY_VIOLATION = "CHRONOLOGY_VIOLATION"
DUPLICATE_THESIS = "DUPLICATE_INDEPENDENT_THESIS"
UNMATCHED_OUTCOME = "UNMATCHED_OUTCOME"
EXACT_LINE_MISMATCH = "EXACT_LINE_MISMATCH"
PLAYER_IDENTITY_MISMATCH = "PLAYER_IDENTITY_MISMATCH"
EVENT_ALREADY_STARTED = "EVENT_ALREADY_STARTED"
EVENT_POSTPONED = "EVENT_POSTPONED"
LATE_LINEUP_CHANGE = "LATE_LINEUP_CHANGE"
MISSING_EVIDENCE = "MISSING_EVIDENCE"
DUPLICATE_PREDICTION = "DUPLICATE_PREDICTION"
DUPLICATE_SETTLEMENT = "DUPLICATE_SETTLEMENT"
PROVIDER_OUTAGE = "PROVIDER_OUTAGE"
STALE_MODEL_ARTIFACT = "STALE_MODEL_ARTIFACT"
CALIBRATION_FAILURE = "CALIBRATION_FAILURE"
TERMINAL_RECEIPT_FAILURE = "TERMINAL_RECEIPT_FAILURE"
VOID_OR_PUSH = "VOID_OR_PUSH_EXCLUDED_FROM_HIT_METRICS"
NBA_SOURCE_RIGHTS_MISSING = "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"
INVALID_CALIBRATED_PROBABILITY = "INVALID_CALIBRATED_PROBABILITY"
TERMINAL_SETTLEMENT_STATUSES = frozenset({"HIT", "MISS", "VOID", "PUSH", "SETTLED"})
UNSETTLED_STATUSES = frozenset({"", "UNSETTLED", "PENDING"})


@dataclass(frozen=True)
class SportPropAdapter:
    sport: str
    official_event_id_fields: tuple[str, ...]
    player_identity_fields: tuple[str, ...]
    default_period: str
    settlement_semantics: str
    evidence_source_provenance: str
    availability_and_workload_evidence: tuple[str, ...]
    opportunity_evidence_fields: tuple[str, ...]
    exact_line_identity_fields: tuple[str, ...]
    outcome_mapping: str
    can_execute: bool = CAN_EXECUTE

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


SPORT_ADAPTERS: dict[str, SportPropAdapter] = {
    "NFL": SportPropAdapter(
        sport="NFL",
        official_event_id_fields=("event_id", "nflverse_game_id", "espn_event_id"),
        player_identity_fields=("player", "team", "week", "season"),
        default_period="FULL_GAME",
        settlement_semantics="ESPN finality plus nflverse weekly player stats; DNP void only on official not-active roster evidence",
        evidence_source_provenance="NFL_ESPN_IDENTITY_NFLVERSE_STATS_V1",
        availability_and_workload_evidence=("weekly_roster_status", "injury_designation", "snaps"),
        opportunity_evidence_fields=("snaps", "routes", "targets", "carries", "red_zone_opportunities"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="exact official weekly stat; missing row is HOLD unless official DNP roster evidence exists",
    ),
    "NBA": SportPropAdapter(
        sport="NBA",
        official_event_id_fields=("official_game_id", "event_id"),
        player_identity_fields=("player", "player_id", "team"),
        default_period="FULL_GAME",
        settlement_semantics="official NBA CDN final boxscore; missing player row is unresolved, not DNP",
        evidence_source_provenance="NBA_OFFICIAL_CDN_STATS_PREGAME_V1",
        availability_and_workload_evidence=("roster_status", "minutes", "rotations"),
        opportunity_evidence_fields=("minutes", "rotations", "usage", "teammate_availability"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="exact official boxscore component sum for the declared scalar/composite route",
    ),
    "MLB": SportPropAdapter(
        sport="MLB",
        official_event_id_fields=("official_game_pk", "event_id"),
        player_identity_fields=("player", "player_id", "team"),
        default_period="FULL_GAME",
        settlement_semantics="MLB Stats API official game feed; 1IP uses the exact first-inning event-tree settlement overlay",
        evidence_source_provenance="MLB_STATS_API_OFFICIAL_GAME_FEED",
        availability_and_workload_evidence=("probable_starter", "pitch_count", "batting_order"),
        opportunity_evidence_fields=("batting_order", "pitcher_workload", "opponent_contact"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="exact official box/feed field for the declared pitcher or batter route",
    ),
    "NHL": SportPropAdapter(
        sport="NHL",
        official_event_id_fields=("official_game_id", "event_id"),
        player_identity_fields=("player", "player_id", "team"),
        default_period="FULL_GAME",
        settlement_semantics="official NHL gamecenter identity required; player-prop settlement adapter not wired",
        evidence_source_provenance="NHL_OFFICIAL_IDENTITY_REQUIRED",
        availability_and_workload_evidence=("line_assignment", "ice_time", "power_play_deployment"),
        opportunity_evidence_fields=("line_assignment", "ice_time", "power_play_deployment"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="typed HOLD until an exact official outcome adapter is wired",
    ),
    "NCAAF": SportPropAdapter(
        sport="NCAAF",
        official_event_id_fields=("official_game_id", "event_id"),
        player_identity_fields=("player", "team"),
        default_period="FULL_GAME",
        settlement_semantics="college football player-prop settlement adapter not wired",
        evidence_source_provenance="NCAAF_PROP_HISTORY_ADAPTER",
        availability_and_workload_evidence=("depth_chart", "snaps"),
        opportunity_evidence_fields=("snaps", "targets", "carries"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="typed HOLD until an exact official outcome adapter is wired",
    ),
    "NCAAB": SportPropAdapter(
        sport="NCAAB",
        official_event_id_fields=("official_game_id", "event_id"),
        player_identity_fields=("player", "team"),
        default_period="FULL_GAME",
        settlement_semantics="college basketball player-prop settlement adapter not wired",
        evidence_source_provenance="NCAAB_PREGAME_HYDRATION",
        availability_and_workload_evidence=("minutes", "starting_status"),
        opportunity_evidence_fields=("minutes", "usage", "teammate_availability"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="typed HOLD until an exact official outcome adapter is wired",
    ),
    "WNBA": SportPropAdapter(
        sport="WNBA",
        official_event_id_fields=("official_game_id", "event_id"),
        player_identity_fields=("player", "player_id", "team"),
        default_period="FULL_GAME",
        settlement_semantics="WNBA official CDN plus stats league game log",
        evidence_source_provenance="WNBA_OFFICIAL_STATS_CDN_INJURY_V1",
        availability_and_workload_evidence=("injury_report", "minutes"),
        opportunity_evidence_fields=("minutes", "usage", "teammate_availability"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="exact official game-log component or composite sum",
    ),
    "SOCCER": SportPropAdapter(
        sport="SOCCER",
        official_event_id_fields=("official_match_id", "event_id"),
        player_identity_fields=("player", "team"),
        default_period="FULL_TIME",
        settlement_semantics="soccer player-prop settlement adapter not wired",
        evidence_source_provenance="SOCCER_RIGHTS_CLEARED_SOURCE_REQUIRED",
        availability_and_workload_evidence=("starting_status", "minutes", "role"),
        opportunity_evidence_fields=("starting_status", "minutes", "role", "shot_opportunities"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="typed HOLD until an exact official outcome adapter is wired",
    ),
    "TENNIS": SportPropAdapter(
        sport="TENNIS",
        official_event_id_fields=("official_match_id", "event_id"),
        player_identity_fields=("player",),
        default_period="MATCH",
        settlement_semantics="tennis player-prop settlement adapter not wired",
        evidence_source_provenance="TENNIS_OFFICIAL_DRAW_IDENTITY_REQUIRED",
        availability_and_workload_evidence=("surface", "workload", "match_format"),
        opportunity_evidence_fields=("surface", "workload", "match_format"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="typed HOLD until an exact official outcome adapter is wired",
    ),
    "PGA": SportPropAdapter(
        sport="PGA",
        official_event_id_fields=("official_tournament_id", "round_id", "event_id"),
        player_identity_fields=("player",),
        default_period="ROUND",
        settlement_semantics="golf player-prop settlement adapter not wired",
        evidence_source_provenance="PGA_OFFICIAL_TOURNAMENT_IDENTITY_REQUIRED",
        availability_and_workload_evidence=("tee_time", "round_status"),
        opportunity_evidence_fields=("course", "round", "tee_time"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="typed HOLD until an exact official outcome adapter is wired",
    ),
    "MMA": SportPropAdapter(
        sport="MMA",
        official_event_id_fields=("official_fight_id", "event_id"),
        player_identity_fields=("fighter",),
        default_period="FIGHT",
        settlement_semantics="MMA player-prop settlement adapter not wired",
        evidence_source_provenance="MMA_OFFICIAL_FIGHT_IDENTITY_REQUIRED",
        availability_and_workload_evidence=("weigh_in", "fight_status"),
        opportunity_evidence_fields=("stance", "scheduled_rounds", "opponent"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="typed HOLD until an exact official outcome adapter is wired",
    ),
    "BOXING": SportPropAdapter(
        sport="BOXING",
        official_event_id_fields=("official_fight_id", "event_id"),
        player_identity_fields=("fighter",),
        default_period="FIGHT",
        settlement_semantics="boxing player-prop settlement adapter not wired",
        evidence_source_provenance="BOXING_OFFICIAL_FIGHT_IDENTITY_REQUIRED",
        availability_and_workload_evidence=("weigh_in", "fight_status"),
        opportunity_evidence_fields=("scheduled_rounds", "opponent"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="typed HOLD until an exact official outcome adapter is wired",
    ),
    "CRICKET": SportPropAdapter(
        sport="CRICKET",
        official_event_id_fields=("official_match_id", "event_id"),
        player_identity_fields=("player", "team"),
        default_period="MATCH",
        settlement_semantics="cricket player-prop settlement adapter not wired",
        evidence_source_provenance="CRICKET_OFFICIAL_MATCH_IDENTITY_REQUIRED",
        availability_and_workload_evidence=("playing_xi",),
        opportunity_evidence_fields=("batting_position", "overs"),
        exact_line_identity_fields=("sport", "event_id", "player", "stat_type", "line", "period", "direction"),
        outcome_mapping="typed HOLD until an exact official outcome adapter is wired",
    ),
}


def _norm(value: Any) -> str:
    return str(value or "").strip().upper()


def sport_adapter(sport: str) -> SportPropAdapter:
    key = normalize_prop_sport(sport)
    adapter = SPORT_ADAPTERS.get(key)
    if adapter is None:
        raise KeyError(f"SPORT_PROP_ADAPTER_NOT_DECLARED:{key}")
    return adapter


def pregame_evidence_blocker(sport: str, stat_type: str) -> str | None:
    sport_key = normalize_prop_sport(sport)
    if not hydration_route_registered(sport_key, stat_type):
        return "EXACT_ROUTE_HYDRATION_REQUIRED"
    if sport_key == "NBA" and not nba_prop_pregame_sources_ready():
        return NBA_SOURCE_RIGHTS_MISSING
    return None


def _install_runtime_overlays() -> None:
    # Import order matches the production forward-cohort route. The overlays
    # add evidence plumbing only; they do not certify or publish.
    import v17.basketball_candidate_forward_overlay  # noqa: F401
    import v17.wnba_composite_settlement_overlay  # noqa: F401
    import v17.mlb_1ip_exact_settlement_overlay  # noqa: F401
    import v17.nfl_prop_settlement_overlay  # noqa: F401
    import v17.nba_prop_settlement_overlay  # noqa: F401


def _settlement_index() -> dict[tuple[str, str], dict[str, Any]]:
    _install_runtime_overlays()
    from v17.prop_exact_route_settlement import build_settlement_inventory

    return {(row["sport"], row["stat_type"]): row for row in build_settlement_inventory()}


def _collector_index() -> dict[tuple[str, str], dict[str, Any]]:
    _install_runtime_overlays()
    from v17.prop_universal_forward_evidence import build_forward_evidence_inventory

    return {(row["sport"], row["stat_type"]): row for row in build_forward_evidence_inventory()}


def _capability_blocker(capability: Any) -> str | None:
    if capability.lane_status == BUILD_REQUIRED:
        return capability.blocker or "PROP_FITTED_SPECIALIST_BUILD_REQUIRED"
    return capability.blocker


def build_all_sport_prop_inventory(
    *,
    sports: Iterable[str] = CERTIFICATION_SPORTS,
) -> dict[str, Any]:
    """Return one explicit source-side inventory row per declared route.

    Fitted-artifact, calibration, certification, and production-registration
    truth that lives in the governed ledger is reported as ledger-required
    unless a caller later binds independently read ledger evidence. Source
    declaration never becomes production authority.
    """
    settlement = _settlement_index()
    collectors = _collector_index()
    requested = tuple(dict.fromkeys(normalize_prop_sport(sport) for sport in sports))
    requested_sports = set(requested)
    rows: list[dict[str, Any]] = []
    seen_sports: set[str] = set()

    for (sport, stat_type), capability in sorted(DECLARED_PROP_LANES.items()):
        if sport not in requested_sports:
            continue
        adapter = SPORT_ADAPTERS[sport]
        settlement_row = settlement.get((sport, stat_type), {})
        collector_row = collectors.get((sport, stat_type), {})
        hydration = hydration_route_registered(sport, stat_type)
        evidence_blocker = pregame_evidence_blocker(sport, stat_type)
        collector_name = collector_row.get("collector")
        if collector_name in {COLLECTOR_STRIKEOUT, COLLECTOR_FANTASY, COLLECTOR_GENERIC}:
            scoring_availability = "COLLECTOR_AVAILABLE"
        elif collector_name == COLLECTOR_SEPARATE:
            scoring_availability = "SEPARATE_CONTRACT"
        else:
            scoring_availability = "NO_COLLECTOR"
        scoring_available = scoring_availability != "NO_COLLECTOR"
        settlement_ready = settlement_row.get("status") == "OFFICIAL_SETTLEMENT_ADAPTER_READY"
        blockers = [
            blocker
            for blocker in (
                _capability_blocker(capability),
                None if hydration else "EXACT_ROUTE_HYDRATION_REQUIRED",
                evidence_blocker if evidence_blocker and evidence_blocker != "EXACT_ROUTE_HYDRATION_REQUIRED" else None,
                None if scoring_available else collector_row.get("blocker"),
                None if settlement_ready else settlement_row.get("blocker"),
                "LEDGER_CALIBRATION_CERTIFICATION_REQUIRED",
                "CANONICAL_ACTION_CANARY_REQUIRED",
            )
            if blocker
        ]
        rows.append(
            {
                "sport": sport,
                "stat_type": stat_type,
                "period": adapter.default_period,
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "declared_lane_status": capability.lane_status,
                "controlling_specialist": capability.controlling_specialist,
                "route_active": capability.route_active,
                "publication_allowed": False,
                "fitted_artifact_availability": (
                    "LEDGER_READ_REQUIRED"
                    if capability.lane_status != BUILD_REQUIRED
                    else "FITTED_MODEL_BUILD_REQUIRED"
                ),
                "hydration_availability": "REGISTERED" if hydration else "NOT_REGISTERED",
                "pregame_evidence_availability": "BLOCKED" if evidence_blocker else "HYDRATION_CONTRACT_READY",
                "pregame_evidence_blocker": evidence_blocker,
                "scoring_availability": scoring_availability,
                "forward_collector": collector_row.get("collector"),
                "forward_collector_status": collector_row.get("status"),
                "settlement_availability": settlement_row.get("status"),
                "settlement_source": settlement_row.get("official_source"),
                "settlement_blocker": settlement_row.get("blocker"),
                "calibration_status": "LEDGER_READ_REQUIRED",
                "certification_status": "NOT_CERTIFIED_BY_SOURCE_INVENTORY",
                "production_registration": "NOT_PRODUCTION_REGISTERED",
                "opportunity_evidence_fields": list(adapter.opportunity_evidence_fields),
                "exact_blocker": blockers[0] if blockers else None,
                "blockers": list(dict.fromkeys(blockers)),
                "can_execute": False,
            }
        )
        seen_sports.add(sport)

    for sport in requested:
        if sport in seen_sports:
            continue
        adapter = SPORT_ADAPTERS.get(sport)
        rows.append(
            {
                "sport": sport,
                "stat_type": "__SPORT_PROP_CATEGORY_INVENTORY__",
                "period": adapter.default_period if adapter else None,
                "declared_lane_status": "NO_CURRENT_PROP_CATEGORY_DECLARED",
                "publication_allowed": False,
                "fitted_artifact_availability": "NO_CURRENT_PROP_CATEGORY_DECLARED",
                "hydration_availability": "NOT_REGISTERED",
                "pregame_evidence_availability": "BLOCKED",
                "scoring_availability": "NO_COLLECTOR",
                "settlement_availability": "NO_CURRENT_PROP_CATEGORY_DECLARED",
                "calibration_status": "NOT_APPLICABLE",
                "certification_status": "NOT_CERTIFIED_BY_SOURCE_INVENTORY",
                "production_registration": "NOT_PRODUCTION_REGISTERED",
                "exact_blocker": "NO_CURRENT_PROP_CATEGORY_DECLARED",
                "blockers": ["NO_CURRENT_PROP_CATEGORY_DECLARED"],
                "can_execute": False,
            }
        )

    rows.sort(key=lambda row: (row["sport"], row["stat_type"]))
    sport_summaries = []
    for sport in requested:
        sport_rows = [row for row in rows if row["sport"] == sport]
        adapter = SPORT_ADAPTERS.get(sport)
        sport_summaries.append(
            {
                "sport": sport,
                "route_n": len(sport_rows),
                "hydration_registered_n": sum(1 for row in sport_rows if row["hydration_availability"] == "REGISTERED"),
                "settlement_ready_n": sum(
                    1 for row in sport_rows if row["settlement_availability"] == "OFFICIAL_SETTLEMENT_ADAPTER_READY"
                ),
                "production_registered_n": 0,
                "adapter": adapter.as_dict() if adapter else None,
                "can_execute": False,
            }
        )
    return {
        "inventory_version": "WOW_V17_ALL_SPORT_PROP_INFRASTRUCTURE_V1",
        "baseline_generation": "V17",
        "route_n": len(rows),
        "sport_n": len(requested),
        "production_registered_n": 0,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "sports": sport_summaries,
        "routes": rows,
    }


def _aware(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _participant_name(row: Mapping[str, Any]) -> str:
    raw = row.get("player") or row.get("fighter") or ""
    return " ".join(str(raw).split()).casefold()


def _normalized_line(value: Any) -> str | None:
    if value is None or value == "":
        return None
    try:
        return format(Decimal(str(value)).normalize(), "f")
    except (InvalidOperation, TypeError, ValueError):
        return None


def _open_unit_probability(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not isfinite(number) or not 0.0 < number < 1.0:
        return None
    return number


def thesis_key(row: Mapping[str, Any]) -> tuple[str, str, str, str, str] | None:
    sport = normalize_prop_sport(str(row.get("sport") or ""))
    event_id = str(row.get("event_id") or "").strip()
    player = _participant_name(row)
    stat_type = normalize_prop_stat(sport, str(row.get("stat_type") or ""))
    line = _normalized_line(row.get("line"))
    if not sport or not event_id or not player or not stat_type or line is None:
        return None
    return (sport, event_id, player, stat_type, line)


def assess_lifecycle_request(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Fail-closed stage assessment for one exact prop request."""
    stages = {stage: {"status": STAGE_HOLD, "blocker": None, "can_execute": False} for stage in LIFECYCLE_STAGES}
    sport = normalize_prop_sport(str(payload.get("sport") or ""))
    stat_type = normalize_prop_stat(sport, str(payload.get("stat_type") or ""))
    blockers: list[str] = []

    def hold(stage: str, blocker: str) -> None:
        stages[stage] = {"status": STAGE_HOLD, "blocker": blocker, "can_execute": False}
        blockers.append(blocker)

    def fail(stage: str, blocker: str) -> None:
        stages[stage] = {"status": STAGE_FAILURE, "blocker": blocker, "can_execute": False}
        blockers.append(blocker)

    def ok(stage: str) -> None:
        stages[stage] = {"status": STAGE_SUCCESS, "blocker": None, "can_execute": False}

    participant = payload.get("player") or payload.get("fighter")
    expected_participant = payload.get("expected_player") or payload.get("expected_fighter")
    if not payload.get("event_id") or not participant:
        hold("OFFICIAL_EVENT_AND_PLAYER_IDENTITY", PLAYER_IDENTITY_MISMATCH)
    elif expected_participant and _norm(participant) != _norm(expected_participant):
        fail("OFFICIAL_EVENT_AND_PLAYER_IDENTITY", PLAYER_IDENTITY_MISMATCH)
    else:
        ok("OFFICIAL_EVENT_AND_PLAYER_IDENTITY")

    captured_at = _aware(payload.get("captured_at") or payload.get("model_timestamp"))
    event_start = _aware(payload.get("event_start_time"))
    event_status = _norm(payload.get("event_status"))
    if event_status in {"POSTPONED", "CANCELLED"}:
        hold("POINT_IN_TIME_PREGAME_EVIDENCE", EVENT_POSTPONED)
    elif captured_at is None or event_start is None:
        hold("POINT_IN_TIME_PREGAME_EVIDENCE", MISSING_EVIDENCE)
    elif captured_at >= event_start:
        hold("POINT_IN_TIME_PREGAME_EVIDENCE", EVENT_ALREADY_STARTED)
    elif payload.get("lineup_changed_after_capture") is True:
        hold("POINT_IN_TIME_PREGAME_EVIDENCE", LATE_LINEUP_CHANGE)
    elif payload.get("provider_outage") is True:
        hold("POINT_IN_TIME_PREGAME_EVIDENCE", PROVIDER_OUTAGE)
    elif payload.get("evidence_status") not in {None, "PASS"}:
        hold("POINT_IN_TIME_PREGAME_EVIDENCE", MISSING_EVIDENCE)
    else:
        ok("POINT_IN_TIME_PREGAME_EVIDENCE")

    requested_line = payload.get("line")
    offered_line = payload.get("offered_line", requested_line)
    if requested_line is None or offered_line is None or str(requested_line) != str(offered_line):
        fail("EXACT_PROP_AND_LINE_VALIDATION", EXACT_LINE_MISMATCH)
    elif (sport, stat_type) not in DECLARED_PROP_LANES:
        hold("EXACT_PROP_AND_LINE_VALIDATION", "PROP_ROUTE_NOT_DECLARED")
    else:
        ok("EXACT_PROP_AND_LINE_VALIDATION")

    capability = DECLARED_PROP_LANES.get((sport, stat_type))
    if capability is None or capability.lane_status == BUILD_REQUIRED or not capability.controlling_specialist:
        hold("FITTED_SPECIALIST_ROUTING", capability.blocker if capability else "PROP_ROUTE_NOT_DECLARED")
    elif payload.get("stale_model_artifact") is True:
        hold("FITTED_SPECIALIST_ROUTING", STALE_MODEL_ARTIFACT)
    else:
        ok("FITTED_SPECIALIST_ROUTING")

    probability = payload.get("calibrated_probability")
    if payload.get("calibration_failed") is True:
        fail("SCORING_AND_CALIBRATION", CALIBRATION_FAILURE)
    elif probability is None:
        hold("SCORING_AND_CALIBRATION", "FITTED_SPECIALIST_OUTPUT_REQUIRED")
    else:
        try:
            value = float(probability)
        except (TypeError, ValueError):
            fail("SCORING_AND_CALIBRATION", CALIBRATION_FAILURE)
        else:
            if not 0.0 < value < 1.0:
                fail("SCORING_AND_CALIBRATION", CALIBRATION_FAILURE)
            else:
                ok("SCORING_AND_CALIBRATION")

    lower = payload.get("calibrated_lower_bound")
    if stages["SCORING_AND_CALIBRATION"]["status"] != STAGE_SUCCESS:
        hold("CALIBRATED_LOWER_BOUND_PRESERVATION", stages["SCORING_AND_CALIBRATION"]["blocker"] or CALIBRATION_FAILURE)
    elif lower is None:
        hold("CALIBRATED_LOWER_BOUND_PRESERVATION", "CALIBRATED_LOWER_BOUND_REQUIRED")
    else:
        try:
            lower_value = float(lower)
            point = float(probability)
        except (TypeError, ValueError):
            fail("CALIBRATED_LOWER_BOUND_PRESERVATION", CALIBRATION_FAILURE)
        else:
            if not 0.0 < lower_value <= point < 1.0:
                fail("CALIBRATED_LOWER_BOUND_PRESERVATION", CALIBRATION_FAILURE)
            else:
                ok("CALIBRATED_LOWER_BOUND_PRESERVATION")

    if payload.get("duplicate_prediction") is True:
        hold("IMMUTABLE_PREDICTION_PERSISTENCE", DUPLICATE_PREDICTION)
    elif stages["SCORING_AND_CALIBRATION"]["status"] != STAGE_SUCCESS:
        hold("IMMUTABLE_PREDICTION_PERSISTENCE", "IMMUTABLE_PREDICTION_NOT_WRITTEN")
    else:
        ok("IMMUTABLE_PREDICTION_PERSISTENCE")

    outcome = _norm(payload.get("settlement_status"))
    if payload.get("duplicate_settlement") is True:
        hold("OFFICIAL_OUTCOME_SETTLEMENT", DUPLICATE_SETTLEMENT)
    elif outcome in {"VOID", "PUSH"}:
        hold("OFFICIAL_OUTCOME_SETTLEMENT", VOID_OR_PUSH)
    elif outcome in {"", "UNSETTLED", "PENDING"}:
        hold("OFFICIAL_OUTCOME_SETTLEMENT", UNMATCHED_OUTCOME)
    elif outcome in {"HIT", "MISS", "SETTLED"}:
        ok("OFFICIAL_OUTCOME_SETTLEMENT")
    else:
        hold("OFFICIAL_OUTCOME_SETTLEMENT", UNMATCHED_OUTCOME)

    ok("EXACT_ONCE_RECONCILIATION")
    if stages["OFFICIAL_OUTCOME_SETTLEMENT"]["status"] == STAGE_SUCCESS:
        ok("FORWARD_CALIBRATION_EVIDENCE")
    else:
        hold("FORWARD_CALIBRATION_EVIDENCE", stages["OFFICIAL_OUTCOME_SETTLEMENT"]["blocker"] or UNMATCHED_OUTCOME)

    hold("INDEPENDENT_CERTIFICATION_HANDOFF", "INDEPENDENT_CERTIFICATION_REVIEW_REQUIRED")
    if payload.get("terminal_receipt_ok") is True:
        ok("TERMINAL_REDUCER_RECEIPT")
    else:
        hold("TERMINAL_REDUCER_RECEIPT", TERMINAL_RECEIPT_FAILURE)

    return {
        "sport": sport,
        "stat_type": stat_type,
        "stages": stages,
        "blockers": list(dict.fromkeys(blockers)),
        "terminal_authority": "V17_TERMINAL_REDUCER",
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def reconcile_exact_once(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    dispositions: list[dict[str, Any]] = []
    seen_predictions: set[str] = set()
    seen_settlements: set[str] = set()
    seen_theses: set[tuple[str, str, str, str, str]] = set()
    for row in rows:
        prediction_id = str(row.get("prediction_id") or "").strip()
        settlement_id = str(row.get("settlement_id") or "").strip()
        key = thesis_key(row)
        if not prediction_id:
            disposition = "UNRECONCILED"
        elif prediction_id in seen_predictions:
            disposition = DUPLICATE_PREDICTION
        elif settlement_id and settlement_id in seen_settlements:
            disposition = DUPLICATE_SETTLEMENT
        elif key is not None and key in seen_theses:
            disposition = "DIRECTION_TWIN"
        elif _norm(row.get("settlement_status")) in UNSETTLED_STATUSES:
            disposition = "UNSETTLED"
        elif _norm(row.get("settlement_status")) in TERMINAL_SETTLEMENT_STATUSES:
            disposition = "RECONCILED"
        else:
            disposition = "UNRECONCILED"
        if prediction_id:
            seen_predictions.add(prediction_id)
        if settlement_id:
            seen_settlements.add(settlement_id)
        if key is not None and disposition not in {"DIRECTION_TWIN", "UNRECONCILED"}:
            seen_theses.add(key)
        dispositions.append({"prediction_id": prediction_id or None, "disposition": disposition, "can_execute": False})
    counts: dict[str, int] = {}
    for item in dispositions:
        counts[item["disposition"]] = counts.get(item["disposition"], 0) + 1
    return {
        "rows_in": len(rows),
        "rows_accounted": len(dispositions),
        "conservation_holds": len(rows) == len(dispositions),
        "independent_thesis_n": len(seen_theses),
        "disposition_counts": counts,
        "rows": dispositions,
        "can_execute": False,
    }


def _binary_metrics(pairs: Sequence[tuple[float, int]]) -> dict[str, float | None]:
    if not pairs:
        return {"brier": None, "log_loss": None, "forecast_mean": None, "actual_mean": None, "calibration_bias": None}
    brier = sum((p - y) ** 2 for p, y in pairs) / len(pairs)
    eps = 1e-15
    log_loss = (
        -sum(
            y * log(min(max(p, eps), 1 - eps)) + (1 - y) * log(min(max(1 - p, eps), 1 - eps))
            for p, y in pairs
        )
        / len(pairs)
    )
    forecast_mean = sum(p for p, _y in pairs) / len(pairs)
    actual_mean = sum(y for _p, y in pairs) / len(pairs)
    return {
        "brier": brier,
        "log_loss": log_loss,
        "forecast_mean": forecast_mean,
        "actual_mean": actual_mean,
        "calibration_bias": forecast_mean - actual_mean,
    }


def report_forward_cohort(rows: Sequence[Mapping[str, Any]], *, holdout_fraction: float = 0.2) -> dict[str, Any]:
    """Chronological forward-cohort metrics. Never certifies or promotes."""
    eligible: list[dict[str, Any]] = []
    exclusions: dict[str, int] = {}
    seen: set[tuple[str, str, str, str, str]] = set()
    unmatched = 0
    duplicates = 0
    for row in rows:
        captured = _aware(row.get("model_timestamp") or row.get("captured_at"))
        start = _aware(row.get("event_start_time"))
        key = thesis_key(row)
        status = _norm(row.get("settlement_status"))
        if captured is None or start is None or captured >= start:
            exclusions[CHRONOLOGY_VIOLATION] = exclusions.get(CHRONOLOGY_VIOLATION, 0) + 1
            continue
        if key is None:
            exclusions[MISSING_EVIDENCE] = exclusions.get(MISSING_EVIDENCE, 0) + 1
            continue
        if status in {"VOID", "PUSH"}:
            exclusions[VOID_OR_PUSH] = exclusions.get(VOID_OR_PUSH, 0) + 1
            continue
        probability = _open_unit_probability(row.get("calibrated_probability"))
        if status not in {"HIT", "MISS"} or row.get("calibrated_probability") is None:
            unmatched += 1
            exclusions[UNMATCHED_OUTCOME] = exclusions.get(UNMATCHED_OUTCOME, 0) + 1
            continue
        if probability is None:
            exclusions[INVALID_CALIBRATED_PROBABILITY] = exclusions.get(INVALID_CALIBRATED_PROBABILITY, 0) + 1
            continue
        if key in seen:
            duplicates += 1
            exclusions[DUPLICATE_THESIS] = exclusions.get(DUPLICATE_THESIS, 0) + 1
            continue
        seen.add(key)
        eligible.append(dict(row, _captured=captured, _hit=1 if status == "HIT" else 0, calibrated_probability=probability))

    eligible.sort(key=lambda row: row["_captured"])
    holdout_n = int(len(eligible) * holdout_fraction) if eligible else 0
    train = eligible[:-holdout_n] if holdout_n else eligible
    holdout = eligible[-holdout_n:] if holdout_n else []
    train_pairs = [(float(row["calibrated_probability"]), int(row["_hit"])) for row in train]
    holdout_pairs = [(float(row["calibrated_probability"]), int(row["_hit"])) for row in holdout]
    lower_hits = 0
    lower_n = 0
    lower_sum = 0.0
    for row in eligible:
        lower = _open_unit_probability(row.get("calibrated_lower_bound"))
        point = _open_unit_probability(row.get("calibrated_probability"))
        if lower is None or point is None or lower > point:
            continue
        lower_n += 1
        lower_sum += lower
        lower_hits += int(row["_hit"])
    thin = len(eligible) < PHASE_B_MIN_N
    empirical_hit_rate = (lower_hits / lower_n) if lower_n else None
    mean_lower = (lower_sum / lower_n) if lower_n else None
    return {
        "independent_sample_n": len(eligible),
        "train_n": len(train),
        "holdout_n": len(holdout),
        "duplicate_independent_thesis_n": duplicates,
        "unmatched_outcome_n": unmatched,
        "exclusions": exclusions,
        "train_metrics": _binary_metrics(train_pairs),
        "holdout_metrics": _binary_metrics(holdout_pairs),
        "lower_bound_reliability": {
            "n": lower_n,
            "empirical_hit_rate": empirical_hit_rate,
            "mean_calibrated_lower_bound": mean_lower,
            "reliable": (
                empirical_hit_rate is not None
                and mean_lower is not None
                and empirical_hit_rate + 1e-12 >= mean_lower
            ),
        },
        "coverage_n": len(rows),
        "settlement_completeness": (len(eligible) / len(rows)) if rows else 0.0,
        "thin_sample": thin,
        "certification_eligible": False,
        "thin_sample_blocker": THIN_SAMPLE if thin else "FORWARD_CALIBRATION_CERTIFICATION_REQUIRED",
        "automatic_certification": False,
        "automatic_promotion": False,
        "can_execute": False,
    }


__all__ = [
    "CAN_EXECUTE",
    "LIFECYCLE_STAGES",
    "SPORT_ADAPTERS",
    "SportPropAdapter",
    "assess_lifecycle_request",
    "build_all_sport_prop_inventory",
    "hydration_route_registered",
    "pregame_evidence_blocker",
    "reconcile_exact_once",
    "report_forward_cohort",
    "sport_adapter",
    "thesis_key",
]
