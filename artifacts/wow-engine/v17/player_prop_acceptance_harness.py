"""Read-only cross-sport player-prop acceptance harness.

Callers supply independently collected evidence. This module classifies declared
lanes, evaluates one exact identity packet, and types settlement holds. It does
not hydrate, score, settle, certify, publish, or execute.

Declaration is not registration. Registration is not certification. A packet
that satisfies the scoring gates is still not a production-operational claim.

can_execute is always false.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from v17.prop_capability_manifest import (
    BUILD_REQUIRED,
    CANDIDATE_ONLY,
    CERTIFIED_PRODUCTION,
    DECLARED_PROP_LANES,
    NOT_DECLARED,
    SUPPORTED_HOLD_ONLY,
    normalize_prop_sport,
    normalize_prop_stat,
    prop_capability,
)
from v17.prop_exact_route_settlement import (
    FANTASY_SETTLEMENT_ROUTES,
    SEPARATE_SETTLEMENT_ROUTES,
    SUPPORTED_SETTLEMENT_ROUTES,
)
from v17.prop_route_lifecycle import hydration_route_registered

CAN_EXECUTE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
HARNESS_VERSION = "WOW_V17_PLAYER_PROP_ACCEPTANCE_HARNESS_V1"

# Classification mirror of the NFL settlement overlay. Importing that overlay
# installs runtime patches, so this harness keeps a read-only copy of the four
# already-wired NFL routes and never settles a row.
NFL_SETTLEMENT_ROUTES = frozenset({
    ("NFL", "PASSING_YARDS"),
    ("NFL", "RUSHING_YARDS"),
    ("NFL", "RECEIVING_YARDS"),
    ("NFL", "ANYTIME_TD"),
})

ROUTE_CERTIFIED_DECLARED = "CERTIFIED_PRODUCTION_DECLARED"
ROUTE_REGISTERED_HOLD_ONLY = "REGISTERED_HOLD_ONLY"
ROUTE_RESEARCH_CANDIDATE = "RESEARCH_CANDIDATE"
ROUTE_BUILD_REQUIRED = "BUILD_REQUIRED"
ROUTE_NOT_DECLARED = "NOT_DECLARED"

_DIRECTIONS = frozenset({"MORE", "LESS"})
_PASS_HYDRATION = frozenset({"PASS", "HYDRATED"})
_BLOCKED_AVAILABILITY = frozenset({
    "OUT", "SCRATCHED", "INACTIVE", "DNP", "IR", "PUP", "SUSPENDED", "DOUBTFUL",
})
_TERMINAL_RESULTS = frozenset({
    "HIT",
    "MISS",
    "PUSH",
    "VOID_PLAYER_DNP",
    "VOID_POSTPONED",
    "VOID_EVENT_CANCELLED",
    "VOID_NOT_STARTING_PITCHER",
    "VOID_NOT_STARTING_BATTER",
})
_SETTLED_STATUSES = frozenset({
    "SETTLED",
    "SETTLED_VOID_DNP",
    "SETTLED_VOID_NOT_STARTER",
})
_RECEIPT_FIELDS = (
    "prediction_id",
    "is_immutable_pregame",
    "event_id",
    "player",
    "stat_type",
    "period",
    "line",
    "direction",
    "source_snapshot_id",
    "model_timestamp",
    "locked_at",
    "event_start_time",
)
_HOLD_SETTLEMENT_STATUSES = frozenset({
    "IDENTITY_UNRESOLVED",
    "OFFICIAL_PLAYER_STAT_ROW_MISSING",
    "OFFICIAL_STAT_MISSING",
    "OFFICIAL_STAT_SOURCE_NOT_YET_UPDATED",
    "OFFICIAL_SOURCE_UNAVAILABLE",
    "OFFICIAL_EVENT_ID_MISMATCH",
    "OFFICIAL_PLAYER_EVENT_IDENTITY_AMBIGUOUS",
    "NOT_FINAL",
    "MODEL_OR_IDENTITY_UNSUPPORTED",
    "EXACT_ROUTE_SETTLEMENT_ADAPTER_REQUIRED",
    "SOURCE_SNAPSHOT_REQUIRED",
})
_RETRYABLE_PROVIDER = frozenset({
    "OFFICIAL_SOURCE_UNAVAILABLE",
    "NFL_EVENT_STATUS_SOURCE_UNAVAILABLE",
    "NFL_CANONICAL_PLAYER_STATS_SOURCE_UNAVAILABLE",
    "NFL_WEEKLY_ROSTER_SOURCE_UNAVAILABLE",
    "WNBA_OFFICIAL_SOURCE_UNAVAILABLE",
})


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _player_key(value: Any) -> str:
    return _text(value).casefold()


def _line_key(value: Any) -> str | None:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not parsed.is_finite():
        return None
    return format(parsed.normalize(), "f")


def _positive_seconds(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds != seconds or seconds <= 0.0 or seconds == float("inf"):
        return None
    return seconds


def _unique_match_count(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _aware(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        stamp = value
    elif isinstance(value, str) and value.strip():
        raw = value.strip().replace("Z", "+00:00")
        try:
            stamp = datetime.fromisoformat(raw)
        except ValueError:
            return None
    else:
        return None
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        return None
    return stamp.astimezone(timezone.utc)


def _receipt_field_key(field: str, value: Any, sport: str) -> Any:
    if field == "is_immutable_pregame":
        return value is True
    if field == "line":
        return _line_key(value)
    if field in {"model_timestamp", "locked_at", "event_start_time"}:
        return _aware(value)
    if field == "stat_type":
        return normalize_prop_stat(sport, str(value))
    if field == "player":
        return _player_key(value)
    if field in {"period", "direction"}:
        return _text(value).upper()
    return _text(value)


def _receipt_view(lookup: Mapping[str, Any], sport: str) -> tuple[dict[str, Any], bool]:
    """Flatten one lookup outcome and report whether its levels disagree.

    The lookup runtime nests the persisted row under ``matches[0].prediction``.
    Every level that states a field must state the same value, so a top-level
    claim cannot hide a contradictory nested receipt.
    """
    layers = [dict(lookup)]
    contradictory = False
    matches = lookup.get("matches")
    if matches is not None:
        if isinstance(matches, list) and len(matches) == 1 and isinstance(matches[0], Mapping):
            layers += [dict(matches[0]), _mapping(matches[0].get("prediction"))]
        else:
            contradictory = True

    view: dict[str, Any] = {}
    for field in _RECEIPT_FIELDS:
        names = ("prediction_id", "governed_prediction_id") if field == "prediction_id" else (field,)
        stated = [
            layer[name]
            for layer in layers
            for name in names
            if layer.get(name) is not None and layer.get(name) != ""
        ]
        if not stated:
            continue
        view[field] = stated[0]
        if len({_receipt_field_key(field, value, sport) for value in stated}) > 1:
            contradictory = True
            if field == "is_immutable_pregame":
                view[field] = False
    return view, contradictory


def _receipt_chronology_blockers(
    receipt: Mapping[str, Any],
    *,
    captured: datetime | None,
    start: datetime | None,
    now: datetime | None,
) -> list[str]:
    """Require capture <= score <= lock < kickoff from persisted times.

    ``is_immutable_pregame`` alone is not enough: the lookup runtime accepts a
    lock at kickoff and never compares the score time with the lock. Snapshot
    and receipt must also state the same kickoff instant, because a lock that
    precedes two different kickoffs does not prove which event was scored.
    """
    blockers: list[str] = []
    receipt_start = _aware(receipt.get("event_start_time"))
    if start is None or receipt_start is None:
        blockers.append("RECEIPT_EVENT_START_UNPROVEN")
    elif receipt_start != start:
        blockers.append("RECEIPT_EVENT_START_MISMATCH")
    scored = _aware(receipt.get("model_timestamp"))
    locked = _aware(receipt.get("locked_at"))
    if scored is None or locked is None or captured is None or start is None or now is None:
        blockers.append("RECEIPT_CHRONOLOGY_UNPROVEN")
    elif not (captured <= scored <= locked < start and locked <= now):
        blockers.append("RECEIPT_CHRONOLOGY_INVALID")
    return blockers


def _probability(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0.0 or number >= 1.0:
        return None
    return number


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def route_class(sport: str, stat_type: str) -> str:
    status = prop_capability(sport, stat_type).lane_status
    if status == CERTIFIED_PRODUCTION:
        return ROUTE_CERTIFIED_DECLARED
    if status == SUPPORTED_HOLD_ONLY:
        return ROUTE_REGISTERED_HOLD_ONLY
    if status == CANDIDATE_ONLY:
        return ROUTE_RESEARCH_CANDIDATE
    if status == BUILD_REQUIRED:
        return ROUTE_BUILD_REQUIRED
    return ROUTE_NOT_DECLARED


def settlement_adapter_declared(sport: str, stat_type: str) -> bool:
    key = (normalize_prop_sport(sport), normalize_prop_stat(sport, stat_type))
    return (
        key in NFL_SETTLEMENT_ROUTES
        or key in SUPPORTED_SETTLEMENT_ROUTES
        or key in SEPARATE_SETTLEMENT_ROUTES
        or key in FANTASY_SETTLEMENT_ROUTES
    )


def classify_declared_lane(sport: str, stat_type: str) -> dict[str, Any]:
    capability = prop_capability(sport, stat_type)
    classified = route_class(sport, stat_type)
    hydration = hydration_route_registered(capability.sport, capability.stat_type)
    settlement = settlement_adapter_declared(capability.sport, capability.stat_type)
    blockers: list[str] = []
    if classified == ROUTE_NOT_DECLARED:
        blockers.append("PROP_LANE_NOT_DECLARED")
    elif capability.blocker:
        blockers.append(capability.blocker)
    if classified in {ROUTE_BUILD_REQUIRED, ROUTE_NOT_DECLARED}:
        blockers.append("FITTED_SPECIALIST_NOT_AUTHORIZED")
    if classified == ROUTE_RESEARCH_CANDIDATE:
        blockers.append("RESEARCH_CANDIDATE_NOT_OPERATIONAL")
    if classified == ROUTE_REGISTERED_HOLD_ONLY:
        blockers.append("REGISTERED_ROUTE_PUBLICATION_HELD")
    if not hydration:
        blockers.append("HYDRATION_ROUTE_NOT_REGISTERED")
    if not settlement:
        blockers.append("SETTLEMENT_ADAPTER_NOT_DECLARED")
    blockers.append("PRODUCTION_OPERATIONAL_PROOF_ABSENT")
    return {
        "sport": capability.sport,
        "stat_type": capability.stat_type,
        "route_class": classified,
        "lane_status": capability.lane_status,
        "controlling_specialist": capability.controlling_specialist,
        "route_active": capability.route_active,
        "publication_allowed_declaration": capability.publication_allowed,
        "hydration_route_registered": hydration,
        "settlement_adapter_declared": settlement,
        "operational": False,
        "production_operational_claim": False,
        "blockers": tuple(dict.fromkeys(blockers)),
        "can_execute": False,
    }


def readiness_matrix() -> dict[str, Any]:
    lanes = [
        classify_declared_lane(sport, stat_type)
        for sport, stat_type in sorted(DECLARED_PROP_LANES)
    ]
    counts = {
        ROUTE_CERTIFIED_DECLARED: 0,
        ROUTE_REGISTERED_HOLD_ONLY: 0,
        ROUTE_RESEARCH_CANDIDATE: 0,
        ROUTE_BUILD_REQUIRED: 0,
        ROUTE_NOT_DECLARED: 0,
    }
    for lane in lanes:
        counts[lane["route_class"]] = counts.get(lane["route_class"], 0) + 1
    return {
        "harness_version": HARNESS_VERSION,
        "terminal_authority": TERMINAL_AUTHORITY,
        "declared_lane_count": len(lanes),
        "route_class_counts": counts,
        "operational_lane_count": 0,
        "declaration_is_not_capability": True,
        "research_candidates_separated": True,
        "registered_routes_separated": True,
        "certified_production_routes_separated": True,
        "lanes": lanes,
        "can_execute": False,
    }


def nfl_post_deploy_acceptance_procedure() -> dict[str, Any]:
    """Ordered post-deploy checks. Completing the list is an owner action."""
    return {
        "procedure": "NFL_PLAYER_PROP_POST_DEPLOY_ACCEPTANCE",
        "required_deployed_fix": "PR_3260_LATEST_PREGAME_SNAPSHOT",
        "steps": (
            "Confirm deployed SHA contains the latest-snapshot selector.",
            "Acquire one official NFL pregame snapshot after deploy.",
            "Confirm the requested snapshot id equals the scored snapshot id.",
            "Confirm the fitted specialist, calibrated probability, and calibrated lower bound.",
            "Confirm an immutable prediction receipt was inserted.",
            "Independently look up that receipt by prediction id and snapshot id.",
            "After the event is final, reconcile HIT, MISS, PUSH, VOID_PLAYER_DNP, and postponement from official evidence.",
            "Leave ACT roster rows without a player-game stat row on typed hold.",
        ),
        "production_operational_claim": False,
        "can_execute": False,
    }


def classify_settlement_result(result: Mapping[str, Any] | None) -> dict[str, Any]:
    payload = _mapping(result)
    status = _text(payload.get("status")).upper()
    blocker = _text(payload.get("blocker")) or None
    roster_status = _text(payload.get("roster_status")).upper() or None
    outcome = _mapping(payload.get("outcome"))
    official_result = _text(payload.get("official_result") or outcome.get("official_result")).upper()
    source = _text(payload.get("settlement_source") or outcome.get("settlement_source"))
    prediction_id = _text(payload.get("prediction_id") or outcome.get("prediction_id")) or None

    classification = "HOLD_UNCLASSIFIED"
    retry_allowed = False
    dnp_inferred = False
    reconciled = False
    hold_present = status in _HOLD_SETTLEMENT_STATUSES or (
        bool(blocker) and status not in _SETTLED_STATUSES
    )

    if hold_present and status == "IDENTITY_UNRESOLVED":
        classification = "HOLD_CANONICAL_IDENTITY_UNRESOLVED"
    elif hold_present and status == "OFFICIAL_PLAYER_STAT_ROW_MISSING":
        if roster_status == "ACT":
            classification = "HOLD_ACTIVE_ROSTER_PLAYER_GAME_ROW_MISSING"
        else:
            classification = "HOLD_PLAYER_GAME_ROW_MISSING"
    elif hold_present and status == "NOT_FINAL":
        official_state = _text(payload.get("official_state")).upper()
        classification = (
            "HOLD_EVENT_POSTPONED_OR_NOT_FINAL"
            if official_state in {"POSTPONED", "DELAYED", "PRE", "IN"}
            else "HOLD_EVENT_NOT_FINAL"
        )
    elif hold_present:
        classification = f"HOLD_{status or blocker}"
        retry_allowed = status == "OFFICIAL_SOURCE_UNAVAILABLE" or (blocker in _RETRYABLE_PROVIDER)
    elif official_result in _TERMINAL_RESULTS and source and (
        not status or status in _SETTLED_STATUSES
    ):
        classification = f"RECONCILED_{official_result}"
        reconciled = True
    elif status in _SETTLED_STATUSES and official_result in _TERMINAL_RESULTS:
        classification = "HOLD_SETTLEMENT_SOURCE_MISSING"
    elif not payload:
        classification = "HOLD_SETTLEMENT_EVIDENCE_MISSING"

    if roster_status == "ACT" and official_result == "VOID_PLAYER_DNP":
        classification = "HOLD_ACTIVE_ROSTER_CANNOT_VOID_AS_DNP"
        reconciled = False
        dnp_inferred = True

    return {
        "classification": classification,
        "status": status or None,
        "blocker": blocker,
        "roster_status": roster_status,
        "official_result": official_result or None,
        "prediction_id": prediction_id,
        "reconciled": reconciled,
        "retry_allowed": retry_allowed,
        "dnp_inferred_from_active_roster": dnp_inferred,
        "settlement_rules_weakened": False,
        "can_execute": False,
    }


def _identity(packet: Mapping[str, Any]) -> dict[str, Any]:
    sport = normalize_prop_sport(str(packet.get("sport") or ""))
    stat_type = normalize_prop_stat(sport, str(packet.get("stat_type") or ""))
    return {
        "sport": sport,
        "event_id": _text(packet.get("event_id")),
        "player": _text(packet.get("player")),
        "stat_type": stat_type,
        "period": _text(packet.get("period")).upper(),
        "line": _line_key(packet.get("line")),
        "direction": _text(packet.get("direction")).upper(),
    }


def _identity_blockers(expected: Mapping[str, Any], observed: Mapping[str, Any], prefix: str) -> list[str]:
    blockers: list[str] = []
    checks = (
        ("event_id", "EVENT_IDENTITY_MISMATCH"),
        ("stat_type", "STAT_IDENTITY_MISMATCH"),
        ("period", "PERIOD_IDENTITY_MISMATCH"),
        ("direction", "DIRECTION_IDENTITY_MISMATCH"),
    )
    for field, code in checks:
        left = _text(expected.get(field)).upper() if field != "event_id" else _text(expected.get(field))
        right_raw = observed.get(field)
        right = _text(right_raw).upper() if field != "event_id" else _text(right_raw)
        if field == "stat_type":
            right = normalize_prop_stat(str(expected.get("sport") or ""), str(right_raw or ""))
            left = str(expected.get("stat_type") or "")
        if not left or not right or left != right:
            blockers.append(f"{prefix}_{code}")
    if _player_key(expected.get("player")) != _player_key(observed.get("player")) or not _player_key(expected.get("player")):
        blockers.append(f"{prefix}_PLAYER_IDENTITY_MISMATCH")
    if expected.get("line") is None or _line_key(observed.get("line")) != expected.get("line"):
        blockers.append(f"{prefix}_LINE_IDENTITY_MISMATCH")
    return blockers


def evaluate_snapshot_integrity(
    snapshots: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
    *,
    requested_snapshot_id: str,
    now: datetime | None = None,
    allow_started_event: bool = False,
) -> dict[str, Any]:
    blockers: list[str] = []
    parsed: list[tuple[datetime, dict[str, Any]]] = []
    seen_ids: set[str] = set()
    if now is None:
        blockers.append("SNAPSHOT_FRESHNESS_UNPROVEN")
    if not _text(requested_snapshot_id):
        blockers.append("REQUESTED_SNAPSHOT_ID_MISSING")
    for raw in snapshots:
        row = _mapping(raw)
        snapshot_id = _text(row.get("source_snapshot_id"))
        captured = _aware(row.get("captured_at"))
        start = _aware(row.get("event_start_time"))
        if not snapshot_id or captured is None or start is None:
            blockers.append("SNAPSHOT_TIMESTAMP_OR_ID_MISSING")
            continue
        if snapshot_id in seen_ids:
            blockers.append("DUPLICATE_SNAPSHOT_ID")
        seen_ids.add(snapshot_id)
        if captured >= start:
            blockers.append("SNAPSHOT_NOT_PREGAME")
        if now is not None and start <= now and not allow_started_event:
            blockers.append("EVENT_ALREADY_STARTED")
        parsed.append((captured, row))

    selected = None
    if parsed:
        latest_at = max(captured for captured, _row in parsed)
        latest = [row for captured, row in parsed if captured == latest_at]
        if len(latest) != 1:
            blockers.append("TIED_LATEST_CAPTURE_TIMESTAMP")
        else:
            selected = latest[0]
            if selected.get("blockers") or str(selected.get("hydration_status") or "").upper() not in _PASS_HYDRATION:
                blockers.append("LATEST_SNAPSHOT_BLOCKED")
            if _text(selected.get("source_snapshot_id")) != _text(requested_snapshot_id):
                blockers.append("REQUESTED_SNAPSHOT_IS_NOT_LATEST")
    elif not blockers:
        blockers.append("SNAPSHOT_EVIDENCE_MISSING")

    return {
        "selected_snapshot_id": None if selected is None else _text(selected.get("source_snapshot_id")),
        "blockers": tuple(dict.fromkeys(blockers)),
        "can_execute": False,
    }


def evaluate_acceptance(packet: Mapping[str, Any]) -> dict[str, Any]:
    identity = _identity(packet)
    capability = prop_capability(identity["sport"], identity["stat_type"])
    classified = route_class(identity["sport"], identity["stat_type"])
    blockers: list[str] = []

    if packet.get("can_execute") is True:
        blockers.append("EXECUTION_AUTHORITY_FORBIDDEN")
    if not all(identity[field] for field in ("sport", "event_id", "player", "stat_type", "period", "line", "direction")):
        blockers.append("EXACT_IDENTITY_INCOMPLETE")
    if identity["direction"] not in _DIRECTIONS:
        blockers.append("DIRECTION_INVALID")

    if classified == ROUTE_NOT_DECLARED:
        blockers.append("PROP_LANE_NOT_DECLARED")
    elif classified == ROUTE_BUILD_REQUIRED:
        blockers.append(capability.blocker or "PROP_FITTED_SPECIALIST_BUILD_REQUIRED")
        blockers.append("FITTED_SPECIALIST_NOT_AUTHORIZED")
    elif classified == ROUTE_RESEARCH_CANDIDATE:
        blockers.append(capability.blocker or "RESEARCH_CANDIDATE_NOT_OPERATIONAL")
    elif classified == ROUTE_REGISTERED_HOLD_ONLY:
        blockers.append(capability.blocker or "REGISTERED_ROUTE_PUBLICATION_HELD")

    snapshot = _mapping(packet.get("snapshot"))
    snapshots = packet.get("snapshots")
    requested_id = _text(packet.get("requested_snapshot_id"))
    scored_id = _text(packet.get("scored_snapshot_id"))
    now = _aware(packet.get("now"))
    prediction_id = _text(packet.get("prediction_id"))
    settlement = classify_settlement_result(packet.get("settlement"))
    lookup = _mapping(packet.get("receipt_lookup"))
    receipt, receipt_contradictory = _receipt_view(lookup, identity["sport"])
    model_scored_at = _aware(receipt.get("model_timestamp"))
    captured = start = None
    settlement_bound = bool(
        settlement["reconciled"]
        and prediction_id
        and settlement.get("prediction_id") == prediction_id
    )

    if isinstance(snapshots, (list, tuple)) and snapshots:
        integrity = evaluate_snapshot_integrity(
            snapshots,
            requested_snapshot_id=requested_id,
            now=now,
            allow_started_event=settlement_bound,
        )
        blockers.extend(integrity["blockers"])
        if not snapshot and integrity["selected_snapshot_id"]:
            snapshot = next(
                (
                    _mapping(row)
                    for row in snapshots
                    if _text(_mapping(row).get("source_snapshot_id")) == integrity["selected_snapshot_id"]
                ),
                {},
            )

    if not snapshot:
        blockers.append("OFFICIAL_PREGAME_EVIDENCE_MISSING")
    else:
        blockers.extend(_identity_blockers(identity, snapshot, "SNAPSHOT"))
        hydration = _text(snapshot.get("hydration_status")).upper()
        if hydration not in _PASS_HYDRATION:
            blockers.append("HYDRATION_NOT_PASS")
        if snapshot.get("blockers"):
            blockers.append("SNAPSHOT_BLOCKED")
        captured = _aware(snapshot.get("captured_at"))
        start = _aware(snapshot.get("event_start_time") or packet.get("event_start_time"))
        if packet.get("event_start_time") is not None and (
            start is None or _aware(packet.get("event_start_time")) != start
        ):
            blockers.append("SNAPSHOT_EVENT_START_MISMATCH")
        age_limit = _positive_seconds(packet.get("max_snapshot_age_seconds"))
        if captured is None or start is None or now is None or age_limit is None:
            blockers.append("SNAPSHOT_FRESHNESS_UNPROVEN")
        else:
            if captured >= start:
                blockers.append("SNAPSHOT_NOT_PREGAME")
            if captured > now:
                blockers.append("SNAPSHOT_FRESHNESS_UNPROVEN")
            # Before settlement, age runs to now. Afterwards only the persisted
            # score time counts, because game duration does not make a snapshot
            # that was fresh when scored stale.
            anchors = [] if settlement_bound and now >= start else [now]
            if model_scored_at is not None:
                anchors.append(model_scored_at)
            if not anchors:
                blockers.append("SNAPSHOT_FRESHNESS_UNPROVEN")
            if any((anchor - captured).total_seconds() > age_limit for anchor in anchors):
                blockers.append("SNAPSHOT_STALE")
            if start <= now and not settlement_bound:
                blockers.append("EVENT_ALREADY_STARTED")
        availability = _text(snapshot.get("availability_status") or packet.get("availability_status")).upper()
        if availability in _BLOCKED_AVAILABILITY:
            blockers.append("PLAYER_UNAVAILABLE_OR_SCRATCHED")

    snapshot_id = _text(snapshot.get("source_snapshot_id"))
    if not requested_id:
        blockers.append("REQUESTED_SNAPSHOT_ID_MISSING")
    if not requested_id or not scored_id or requested_id != scored_id or (snapshot_id and scored_id != snapshot_id):
        blockers.append("REQUESTED_SNAPSHOT_SCORED_SNAPSHOT_MISMATCH")

    specialist = _text(packet.get("controlling_specialist"))
    if not capability.controlling_specialist:
        if classified not in {ROUTE_BUILD_REQUIRED, ROUTE_NOT_DECLARED}:
            blockers.append("AUTHORIZED_SPECIALIST_MISSING")
    elif specialist != capability.controlling_specialist:
        blockers.append("AUTHORIZED_SPECIALIST_MISMATCH")

    fitted = _probability(packet.get("fitted_probability") or packet.get("raw_model_probability"))
    calibrated = _probability(packet.get("calibrated_probability"))
    lower = _probability(packet.get("calibrated_probability_lower_bound"))
    if classified in {ROUTE_BUILD_REQUIRED, ROUTE_NOT_DECLARED} and any(
        packet.get(field) is not None
        for field in (
            "fitted_probability",
            "raw_model_probability",
            "calibrated_probability",
            "calibrated_probability_lower_bound",
        )
    ):
        blockers.append("MANUFACTURED_PROBABILITY_REJECTED")
    if fitted is None:
        blockers.append("FITTED_PROBABILITY_INVALID")
    if calibrated is None:
        blockers.append("CALIBRATED_PROBABILITY_INVALID")
    if lower is None:
        blockers.append("CALIBRATED_LOWER_BOUND_INVALID")
    elif calibrated is not None and lower > calibrated:
        blockers.append("CALIBRATED_LOWER_BOUND_EXCEEDS_PROBABILITY")

    if not prediction_id:
        blockers.append("IMMUTABLE_RECEIPT_MISSING")
    if packet.get("duplicate_receipt_attempt") is True:
        blockers.append("DUPLICATE_RECEIPT_ATTEMPT")
    if not lookup:
        blockers.append("INDEPENDENT_RECEIPT_LOOKUP_MISSING")
    else:
        if receipt_contradictory:
            blockers.append("RECEIPT_LOOKUP_CONTRADICTORY")
        if _text(receipt.get("prediction_id")) != prediction_id:
            blockers.append("RECEIPT_LOOKUP_PREDICTION_MISMATCH")
        if _unique_match_count(lookup.get("match_count")) != 1:
            blockers.append("RECEIPT_LOOKUP_NOT_UNIQUE")
        if receipt.get("is_immutable_pregame") is not True:
            blockers.append("RECEIPT_NOT_PROVEN_IMMUTABLE_PREGAME")
        blockers.extend(_identity_blockers(identity, receipt, "RECEIPT"))
        if _text(receipt.get("source_snapshot_id")) != scored_id:
            blockers.append("RECEIPT_LOOKUP_SNAPSHOT_MISMATCH")
        blockers.extend(
            _receipt_chronology_blockers(receipt, captured=captured, start=start, now=now)
        )
        if packet.get("scored_at") is not None and (
            model_scored_at is None or _aware(packet.get("scored_at")) != model_scored_at
        ):
            blockers.append("SCORED_AT_RECEIPT_MISMATCH")

    if not settlement["reconciled"]:
        blockers.append(settlement["classification"])
    elif settlement["official_result"] not in _TERMINAL_RESULTS:
        blockers.append("SETTLEMENT_RESULT_UNRECOGNIZED")
    elif not settlement.get("prediction_id"):
        blockers.append("HOLD_SETTLEMENT_PREDICTION_ID_MISSING")
    elif settlement.get("prediction_id") != prediction_id:
        blockers.append("HOLD_SETTLEMENT_PREDICTION_MISMATCH")

    unique_blockers = tuple(dict.fromkeys(blockers))
    scoring_gates_complete = not unique_blockers
    operational = bool(
        scoring_gates_complete and classified == ROUTE_CERTIFIED_DECLARED
    )
    return {
        "harness_version": HARNESS_VERSION,
        "terminal_authority": TERMINAL_AUTHORITY,
        "identity": identity,
        "route_class": classified,
        "lane_status": capability.lane_status,
        "controlling_specialist": capability.controlling_specialist,
        "requested_snapshot_id": requested_id or None,
        "scored_snapshot_id": scored_id or None,
        "fitted_probability": fitted,
        "calibrated_probability": calibrated,
        "calibrated_probability_lower_bound": lower,
        "prediction_id": prediction_id or None,
        "settlement": settlement,
        "blockers": unique_blockers,
        "acceptance_status": "PASSED" if scoring_gates_complete else "HOLD",
        "operational": operational,
        "production_operational_claim": False,
        "publication_allowed": False,
        "can_execute": False,
    }
