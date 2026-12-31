"""Universal exact-route forward-evidence orchestration for V17 props.

This module does not certify, promote, publish, rank, or execute anything.  It
makes every declared prop route and every required V17 sport visible, dispatches
routes to the narrow evidence collector that owns them, and adds a generic
exact-route collector only for fitted scalar routes that already use the canonical
WOW prop scorer.

A declared build target is not evidence-collection capability. BUILD_REQUIRED and
candidate routes without an exact forward contract stay visible but receive no
generic collector. Production/calibration authority is never inferred from
evidence collection. can_execute=false unconditionally.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Callable, Iterable, Mapping
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from v17.cross_sport_certification_inventory import CERTIFICATION_SPORTS
from v17.fantasy_score_forward_cohort_runtime import (
    FantasyScoreForwardCohortRequest,
    LANE_SPECS,
    run_fantasy_score_forward_cohort,
)
from v17.prop_capability_manifest import BUILD_REQUIRED, DECLARED_PROP_LANES, normalize_prop_sport
from v17.prop_evidence_chronology import lock_order_blocker, pregame_evidence
from v17.prop_forward_cohort_identity import is_forward_evidence
from v17.prop_forward_cohort_runtime import PropForwardCohortRequest, run_prop_forward_cohort
from v17.prop_forward_latest_snapshot import normalized_finite_line, select_latest_pregame_snapshots
from v17.prop_forward_lock import avoid_quarantined_id, rescored_id, stamp_lock
from v17.prop_route_lifecycle import FEATURE_SCHEMA_VERSION

CAN_EXECUTE = False
PROVIDER = "WOW_PROP_FITTED_MODEL_V1"
EVIDENCE_SOURCE_KIND = "IMMUTABLE_PREGAME_SETTLED"
DIRECTIONS = ("MORE", "LESS")
PAGE_SIZE = 1000
IN_FILTER_CHUNK_SIZE = 200
FORWARD_ROUTE_WORKERS = 8

COLLECTOR_STRIKEOUT = "LEGACY_STRIKEOUT_FORWARD_COHORT"
COLLECTOR_FANTASY = "FANTASY_SCORE_FORWARD_COHORT"
COLLECTOR_GENERIC = "GENERIC_EXACT_ROUTE_FORWARD_COHORT"
COLLECTOR_SEPARATE = "SEPARATE_LANE_CONTRACT"
COLLECTOR_NONE = "NO_COLLECTOR"

COLLECTING = "FORWARD_EVIDENCE_COLLECTING"
COLLECTION_AVAILABLE = "FORWARD_EVIDENCE_COLLECTION_AVAILABLE"
SEPARATE_CONTRACT_REQUIRED = "SEPARATE_FORWARD_CONTRACT_REQUIRED"
MODEL_BUILD_REQUIRED = "MODEL_BUILD_REQUIRED"
FORWARD_CONTRACT_REQUIRED = "FORWARD_CONTRACT_REQUIRED"
NO_CURRENT_PROP_CATEGORY_DECLARED = "NO_CURRENT_PROP_CATEGORY_DECLARED"

STRIKEOUT_ROUTE = ("MLB", "PITCHER_STRIKEOUTS")
SEPARATE_ROUTES = {("MLB", "1ST_INNING_PITCHES_THROWN")}
EXACT_NBA_PRA_ROUTE = ("NBA", "PRA")
EXACT_NBA_SCALAR_ROUTES = frozenset({
    ("NBA", "POINTS"),
    ("NBA", "REBOUNDS"),
    ("NBA", "ASSISTS"),
})
_OFFICIAL_NBA_TIMING_SOURCES = frozenset({
    "NBA_OFFICIAL_SCHEDULE_V1",
    "NBA_CDN_SCHEDULE_V2",
})
FANTASY_ROUTE_TO_LANE = {
    (spec.sport, spec.stat_type): lane for lane, spec in LANE_SPECS.items()
}


class UniversalPropForwardEvidenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    routes: list[str] = Field(default_factory=list)
    max_snapshots_per_route: int = Field(default=25, ge=1, le=100)


@dataclass(frozen=True)
class ForwardRouteInventoryRow:
    sport: str
    stat_type: str
    collector: str
    status: str
    blocker: str | None
    controlling_specialist: str | None
    declared_lane_status: str | None
    can_execute: bool = CAN_EXECUTE

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def route_key(sport: str, stat_type: str) -> tuple[str, str]:
    return normalize_prop_sport(sport), str(stat_type or "").strip().upper()


def route_token(sport: str, stat_type: str) -> str:
    s, stat = route_key(sport, stat_type)
    return f"{s}:{stat}"


def _collector_for(key: tuple[str, str]) -> tuple[str, str, str | None]:
    if key == STRIKEOUT_ROUTE:
        return COLLECTOR_STRIKEOUT, COLLECTING, None
    if key in FANTASY_ROUTE_TO_LANE:
        return COLLECTOR_FANTASY, COLLECTION_AVAILABLE, None
    if key in SEPARATE_ROUTES:
        return (
            COLLECTOR_SEPARATE,
            SEPARATE_CONTRACT_REQUIRED,
            "EXACT_ROUTE_SEPARATE_FORWARD_CONTRACT_REQUIRED",
        )
    capability = DECLARED_PROP_LANES.get(key)
    if capability is None:
        return COLLECTOR_NONE, NO_CURRENT_PROP_CATEGORY_DECLARED, "PROP_ROUTE_NOT_DECLARED"
    if capability.lane_status == BUILD_REQUIRED:
        return COLLECTOR_NONE, MODEL_BUILD_REQUIRED, "PROP_FITTED_SPECIALIST_BUILD_REQUIRED"
    if not capability.route_active:
        return (
            COLLECTOR_NONE,
            FORWARD_CONTRACT_REQUIRED,
            capability.blocker or "EXACT_ROUTE_FORWARD_ADAPTER_REQUIRED",
        )
    return COLLECTOR_GENERIC, COLLECTION_AVAILABLE, None


def build_forward_evidence_inventory(
    *,
    sports: Iterable[str] = CERTIFICATION_SPORTS,
) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    seen_sports: set[str] = set()
    for key, capability in sorted(DECLARED_PROP_LANES.items()):
        collector, status, blocker = _collector_for(key)
        output.append(
            ForwardRouteInventoryRow(
                sport=key[0],
                stat_type=key[1],
                collector=collector,
                status=status,
                blocker=blocker,
                controlling_specialist=capability.controlling_specialist,
                declared_lane_status=capability.lane_status,
            ).as_dict()
        )
        seen_sports.add(key[0])

    for raw_sport in sports:
        sport = normalize_prop_sport(raw_sport)
        if sport in seen_sports:
            continue
        output.append(
            ForwardRouteInventoryRow(
                sport=sport,
                stat_type="__SPORT_PROP_CATEGORY_INVENTORY__",
                collector=COLLECTOR_NONE,
                status=NO_CURRENT_PROP_CATEGORY_DECLARED,
                blocker="NO_CURRENT_PROP_CATEGORY_DECLARED",
                controlling_specialist=None,
                declared_lane_status=None,
            ).as_dict()
        )
    output.sort(key=lambda row: (row["sport"], row["stat_type"]))
    return output


def _db_call(boundary: str, call: Callable[[], Any]) -> Any:
    try:
        return call()
    except Exception as exc:
        raise RuntimeError(f"{boundary}: {type(exc).__name__}") from exc


def _paginate(boundary: str, build: Callable[[], Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    start = 0
    while True:
        page = _db_call(
            boundary,
            lambda start=start: build().range(start, start + PAGE_SIZE - 1).execute().data or [],
        )
        batch = [dict(row) for row in page]
        rows.extend(batch)
        if len(batch) < PAGE_SIZE:
            return rows
        start += PAGE_SIZE


def _chunks(values: list[str], size: int) -> list[list[str]]:
    return [values[index:index + size] for index in range(0, len(values), size)]


def _aware(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _normalized_line(value: Any) -> str | None:
    return normalized_finite_line(value)


def thesis_key(row: dict[str, Any]) -> tuple[str, str, str, str] | None:
    event_id = str(row.get("event_id") or "").strip()
    player = " ".join(str(row.get("player") or "").split()).casefold()
    stat_type = str(row.get("stat_type") or "").strip().upper()
    line = _normalized_line(row.get("line"))
    if not event_id or not player or not stat_type or line is None:
        return None
    return event_id, player, stat_type, line


def _eligible_snapshots(
    db: Any,
    *,
    sport: str,
    stat_type: str,
    limit: int | None,
    now: datetime,
    excluded: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    # Read every upcoming row: a newest-first row cap hides the theses that have
    # waited longest once refreshes and same-kickoff games fill the window.
    rows = _paginate(
        f"wow_prop_evidence_snapshots.select_universal_{sport.lower()}_{stat_type.lower()}",
        lambda: db.table("wow_prop_evidence_snapshots")
        .select(
            "source_snapshot_id,captured_at,event_id,event_start_time,sport,player,team,opponent,"
            "stat_type,line,hydration_status,blockers"
        )
        .eq("sport", sport)
        .eq("stat_type", stat_type)
        .eq("hydration_status", "PASS")
        .gt("event_start_time", now.isoformat())
        .order("event_start_time")
        .order("captured_at", desc=True)
        .order("source_snapshot_id"),
    )
    # A row inserted between page reads can repeat one; that is not a capture tie.
    rows = list({str(row.get("source_snapshot_id")): row for row in rows}.values())
    return select_latest_pregame_snapshots(
        rows, limit=limit, now=now, aware=_aware, key_fn=thesis_key,
        oldest_first=True, excluded=excluded,
    )


def _existing_thesis_directions(db: Any, sport: str, stat_type: str) -> set[tuple[tuple[str, str, str, str], str]]:
    rows = _paginate(
        f"wow_predictions.select_universal_existing_{sport.lower()}_{stat_type.lower()}",
        lambda: db.table("wow_predictions")
        .select("prediction_id,source_snapshot_id,event_id,player,stat_type,line,direction,"
                "event_start_time,model_timestamp,locked_at")
        .eq("sport", sport)
        .eq("stat_type", stat_type)
        .eq("model_provider_identity", PROVIDER),
    )
    evidence = _db_call(
        "wow_prop_evidence_snapshots.select_existing_captured_at",
        lambda: pregame_evidence(db, rows),
    )
    return {
        (key, str(row.get("direction") or "").upper())
        for row in evidence
        if (key := thesis_key(row)) is not None
        if str(row.get("direction") or "").upper() in DIRECTIONS
    }


def _extract_output(scored: dict[str, Any], direction: str) -> dict[str, Any] | None:
    """Normalize fitted/candidate scorer envelopes into a forward package.

    Fantasy and NBA scalar research candidates emit ``raw_candidate_probability``
    plus ``P(MORE)/P(LESS)/P(PUSH)``. The universal forward collector historically
    only accepted governed ``raw_model_probability`` aliases, so confirmed NBA
    specialist scores could score successfully and still fail package extraction
    with ``FORWARD_MODEL_OUTPUT_MISSING``. Accept the candidate aliases without
    promoting, calibrating, or publishing anything.
    """
    for name in ("prediction", "research_model_output", "candidate_model_output"):
        value = scored.get(name)
        if isinstance(value, dict):
            output = dict(value)
            break
    else:
        output = dict(scored)

    if output.get("probability_more") is None and output.get("P(MORE)") is not None:
        output["probability_more"] = output["P(MORE)"]
    if output.get("probability_less") is None and output.get("P(LESS)") is not None:
        output["probability_less"] = output["P(LESS)"]
    if output.get("push_probability") is None and output.get("P(PUSH)") is not None:
        output["push_probability"] = output["P(PUSH)"]

    side = str(direction or "").strip().upper()
    raw = output.get("raw_model_probability")
    if raw is None:
        raw = output.get("raw_specialist_probability")
    # Prefer the requested-side directional field before a side-bound candidate
    # scalar, so extracting LESS from a MORE-scored envelope cannot invert.
    if raw is None:
        raw = output.get("raw_probability_more" if side == "MORE" else "raw_probability_less")
    if raw is None:
        raw = output.get("probability_more" if side == "MORE" else "probability_less")
    if raw is None:
        raw = output.get("raw_candidate_probability")
    if raw is None:
        return None
    output["raw_model_probability"] = raw
    return output


def _prediction_id(sport: str, stat_type: str, thesis: tuple[str, str, str, str], direction: str) -> str:
    identity = "|".join((sport, stat_type, *thesis, direction))
    return str(uuid5(NAMESPACE_URL, f"wow-v17-universal-forward:{identity}"))


def _artifact_pinned_prediction_id(
    sport: str,
    stat_type: str,
    thesis: tuple[str, str, str, str],
    direction: str,
    artifact: tuple[str, str, str, str, str],
) -> str:
    identity = "|".join((sport, stat_type, *thesis, direction, *artifact))
    return str(uuid5(NAMESPACE_URL, f"wow-v17-prop-forward-artifact:{identity}"))


def _prediction_payload(
    *,
    sport: str,
    stat_type: str,
    snapshot: dict[str, Any],
    direction: str,
    scored: dict[str, Any],
    now: datetime,
) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
    output = _extract_output(scored, direction)
    blockers: list[str] = []
    if output is None:
        return None, ("FORWARD_MODEL_OUTPUT_MISSING",)

    if sport == "NFL":
        # An acquisition receipt cannot prove the identity of a persisted score.
        acquisition = scored.get("acquisition_evidence")
        persisted = isinstance(scored.get("prediction"), dict)
        requested = str(snapshot.get("source_snapshot_id") or "").strip()
        output_id = output.get("source_snapshot_id")
        acquisition_id = acquisition.get("evidence_snapshot_id") if isinstance(acquisition, dict) else None
        authoritative_id = output_id if persisted else acquisition_id
        if not requested or not isinstance(authoritative_id, str) or not authoritative_id.strip():
            return None, ("NFL_FORWARD_SCORED_SNAPSHOT_UNPROVEN",)
        bound_ids = [value for value in (output_id, acquisition_id) if value is not None]
        if any(not isinstance(value, str) or not value.strip() for value in bound_ids):
            return None, ("NFL_FORWARD_SCORED_SNAPSHOT_UNPROVEN",)
        if any(value.strip() != requested for value in bound_ids):
            return None, ("NFL_FORWARD_SCORED_SNAPSHOT_MISMATCH",)

    model_timestamp = _aware(output.get("model_timestamp") or scored.get("model_timestamp"))
    event_start = _aware(snapshot.get("event_start_time"))
    captured_at = _aware(snapshot.get("captured_at"))
    if model_timestamp is None:
        blockers.append("FORWARD_MODEL_TIMESTAMP_MISSING")
    if event_start is None or captured_at is None:
        blockers.append("FORWARD_EVENT_OR_CAPTURE_TIMESTAMP_INVALID")
    elif captured_at >= event_start or now >= event_start:
        blockers.append("FORWARD_NOT_PREGAME")
    if model_timestamp is not None and event_start is not None and model_timestamp >= event_start:
        blockers.append("FORWARD_MODEL_TIMESTAMP_NOT_PREGAME")

    provider = str(output.get("model_provider_identity") or output.get("provider_identity") or PROVIDER)
    if provider != PROVIDER:
        blockers.append("FORWARD_MODEL_PROVIDER_IDENTITY_MISMATCH")
    model_family = str(output.get("model_family") or "").strip()
    artifact_version = str(output.get("model_artifact_version") or output.get("model_version") or "").strip()
    artifact_checksum = str(output.get("model_artifact_checksum") or output.get("model_source_sha256") or "").strip()
    if not model_family:
        blockers.append("FORWARD_MODEL_FAMILY_MISSING")
    if not artifact_version:
        blockers.append("FORWARD_MODEL_ARTIFACT_VERSION_MISSING")
    if not artifact_checksum:
        blockers.append("FORWARD_MODEL_ARTIFACT_CHECKSUM_MISSING")

    thesis = thesis_key(snapshot)
    if thesis is None:
        blockers.append("FORWARD_THESIS_IDENTITY_INVALID")
    try:
        raw_probability = float(output["raw_model_probability"])
    except (TypeError, ValueError, KeyError):
        raw_probability = -1.0
    if not 0.0 < raw_probability < 1.0:
        blockers.append("FORWARD_RAW_PROBABILITY_INVALID")

    if blockers or thesis is None or model_timestamp is None:
        return None, tuple(dict.fromkeys(blockers))

    capability = DECLARED_PROP_LANES[(sport, stat_type)]
    payload: dict[str, Any] = {
        "prediction_id": _prediction_id(sport, stat_type, thesis, direction),
        "event_id": snapshot["event_id"],
        "event_start_time": snapshot["event_start_time"],
        "model_timestamp": model_timestamp.isoformat(),
        "player": snapshot.get("player"),
        "team": snapshot.get("team"),
        "opponent": snapshot.get("opponent"),
        "sport": sport,
        "market_type": "PLAYER_PROP",
        "stat_type": stat_type,
        "line": float(snapshot["line"]),
        "direction": direction,
        "raw_model_probability": raw_probability,
        "source_snapshot_id": snapshot["source_snapshot_id"],
        "model_provider_identity": provider,
        "model_family": model_family,
        "model_artifact_version": artifact_version,
        "model_artifact_checksum": artifact_checksum,
        "feature_schema_version": str(output.get("feature_schema_version") or FEATURE_SCHEMA_VERSION),
        "controlling_specialist": capability.controlling_specialist,
        "evidence_source_kind": EVIDENCE_SOURCE_KIND,
        "probability_publishable": bool(scored.get("probability_publishable") is True),
        "money_lane_status": "PAYOUT_UNRESOLVED",
        "blockers": list(scored.get("blockers") or []),
    }
    if scored.get("research_only") is True:
        payload["probability_publishable"] = False
    for key in (
        "independent_model_probability", "effective_sample_size", "calibration_status",
        "calibration_method", "calibration_version", "calibrator_version",
        "calibration_training_n", "calibration_parent_cohort", "calibration_fit_start",
        "calibration_fit_end", "bounds_method_version", "calibrated_probability",
        "calibrated_probability_lower_bound", "calibrated_probability_upper_bound",
        "probability_ceiling", "model_bundle_fingerprint", "model_artifact_lifecycle_state",
        "feature_transform_version", "feature_snapshot_hash", "training_dataset_hash",
        "training_code_sha", "specialist_version", "certification_id", "distribution_type",
        "probability_more", "probability_less", "push_probability",
    ):
        if output.get(key) is not None:
            payload[key] = output[key]
    return payload, ()


def _persisted_forward_receipt(
    scored: dict[str, Any],
    *,
    sport: str,
    stat_type: str,
    snapshot: dict[str, Any],
    direction: str,
    cutoff: datetime | None,
) -> dict[str, Any] | None:
    """Return a validated already-persisted bridge receipt, if one exists.

    Persistence bridges write the immutable forward row during scoring. A
    receipt that does not prove the exact snapshot, thesis, direction, artifact
    cohort, identity, and pregame timing is ignored so the collector keeps its
    normal direct-persistence path instead of trusting it.
    """
    if not isinstance(scored, dict):
        return None
    evidence = scored.get("forward_evidence")
    if not isinstance(evidence, dict) or evidence.get("status") != "CAPTURED_FORWARD":
        return None
    prediction_id = str(evidence.get("prediction_id") or "").strip()
    snapshot_id = str(snapshot.get("source_snapshot_id") or "").strip()
    direction = str(direction or "").strip().upper()
    if (
        not prediction_id
        or not snapshot_id
        or str(evidence.get("source_snapshot_id") or "").strip() != snapshot_id
        or str(evidence.get("direction") or "").strip().upper() != direction
        or evidence.get("evidence_source_kind") != EVIDENCE_SOURCE_KIND
        or evidence.get("probability_publishable") is not False
        or evidence.get("can_execute") is not False
    ):
        return None
    thesis = thesis_key(snapshot)
    if thesis is None or thesis_key(evidence) != thesis:
        return None
    artifact = tuple(
        str(evidence.get(key) or "").strip()
        for key in (
            "feature_schema_version",
            "model_family",
            "model_artifact_version",
            "model_artifact_checksum",
            "calibration_version",
        )
    )
    if not all(artifact):
        return None
    pinned_id = _artifact_pinned_prediction_id(sport, stat_type, thesis, direction, artifact)
    if prediction_id not in (pinned_id, rescored_id(pinned_id)):
        return None
    captured_at = _aware(snapshot.get("captured_at"))
    event_start = _aware(snapshot.get("event_start_time"))
    model_at = _aware(evidence.get("model_timestamp"))
    locked_at = _aware(evidence.get("locked_at"))
    if any(value is None for value in (captured_at, event_start, model_at, locked_at)):
        return None
    if not (captured_at <= model_at <= locked_at < event_start):
        return None
    if cutoff is not None and locked_at >= cutoff:
        return None
    return evidence


def _lock_blocker(payload: dict[str, Any], snapshot: dict[str, Any], cutoff: datetime | None) -> str | None:
    """Lock the scored row now; a route cutoff replaces kickoff as the latest lock."""
    reason = stamp_lock(payload, snapshot)
    if cutoff is not None and (reason is not None or _aware(payload["locked_at"]) >= cutoff):
        return "NBA_PRA_FORWARD_PREGAME_CUTOFF"
    return reason


def _persist_prediction(db: Any, payload: dict[str, Any]) -> None:
    _db_call(
        "wow_predictions.select_quarantined_forward_id",
        lambda: avoid_quarantined_id(db, payload),
    )
    _db_call(
        "wow_predictions.upsert_universal_forward_prediction",
        lambda: db.table("wow_predictions").upsert(
            payload, on_conflict="prediction_id", ignore_duplicates=True
        ).execute(),
    )


def _route_predictions(db: Any, sport: str, stat_type: str) -> list[dict[str, Any]]:
    rows = _paginate(
        f"wow_predictions.select_universal_evidence_{sport.lower()}_{stat_type.lower()}",
        lambda: db.table("wow_predictions")
        .select(
            "prediction_id,event_id,player,stat_type,line,direction,source_snapshot_id,"
            "event_start_time,model_timestamp,locked_at,sport,evidence_source_kind"
        )
        .eq("sport", sport)
        .eq("stat_type", stat_type)
        .eq("model_provider_identity", PROVIDER),
    )
    return [row for row in rows if is_forward_evidence(row) and lock_order_blocker(row) is None]


def _settled_ids(db: Any, prediction_ids: list[str]) -> set[str]:
    settled: set[str] = set()
    for chunk in _chunks(prediction_ids, IN_FILTER_CHUNK_SIZE):
        rows = _paginate(
            "wow_outcomes.select_universal_settled_predictions",
            lambda chunk=chunk: db.table("wow_outcomes")
            .select("prediction_id,actual_stat,settlement_timestamp,void")
            .in_("prediction_id", chunk),
        )
        settled.update(
            str(row["prediction_id"])
            for row in rows
            if row.get("prediction_id")
            and row.get("actual_stat") is not None
            and row.get("settlement_timestamp") is not None
            and row.get("void") is not True
        )
    return settled


def _unsettled_outcome_classes(db: Any, unsettled_ids: list[str]) -> dict[str, str]:
    """Typed, evidence-only classification of predictions that are not settled.

    SETTLEMENT_INCOMPLETE: a backend outcome row exists, is not void, but lacks
    the official stat or settlement timestamp (settlement error).
    VOID_OUTCOME / NO_OUTCOME_ROW: unresolved. Read-only; never feeds probability.
    """
    classes = {pid: "NO_OUTCOME_ROW" for pid in unsettled_ids}
    for chunk in _chunks(unsettled_ids, IN_FILTER_CHUNK_SIZE):
        rows = _paginate(
            "wow_outcomes.select_universal_unsettled_classification",
            lambda chunk=chunk: db.table("wow_outcomes")
            .select("prediction_id,actual_stat,settlement_timestamp,void")
            .in_("prediction_id", chunk),
        )
        for row in rows:
            pid = str(row.get("prediction_id") or "")
            if pid not in classes:
                continue
            if row.get("void") is True:
                classes[pid] = "VOID_OUTCOME"
            elif row.get("actual_stat") is None or row.get("settlement_timestamp") is None:
                classes[pid] = "SETTLEMENT_INCOMPLETE"
    return classes


def _thesis_accounting(
    db: Any, predictions: list[dict[str, Any]], settled: set[str]
) -> dict[str, Any]:
    """Disjoint thesis-level buckets: settled + unresolved + settlement_error.

    A thesis is settled if any of its predictions is settled (existing rule),
    else a settlement error if any prediction has an incomplete outcome row,
    else unresolved. forward_settled_n/forward_unsettled_n are unchanged.
    duplicate_independent_thesis_n counts extra prediction rows that share a
    thesis (for example a MORE/LESS twin), not distinct theses.
    """
    pred_ids = {str(r["prediction_id"]) for r in predictions if r.get("prediction_id")}
    classes = _unsettled_outcome_classes(db, sorted(pred_ids - settled)) if pred_ids else {}
    by_thesis: dict[Any, set[str]] = {}
    for row in predictions:
        key = thesis_key(row)
        if key is None:
            continue
        pid = str(row.get("prediction_id"))
        by_thesis.setdefault(key, set()).add("SETTLED" if pid in settled else classes.get(pid, "NO_OUTCOME_ROW"))
    settled_n = sum(1 for v in by_thesis.values() if "SETTLED" in v)
    error_n = sum(1 for v in by_thesis.values() if "SETTLED" not in v and "SETTLEMENT_INCOMPLETE" in v)
    keyed_ids = {str(r.get("prediction_id")) for r in predictions
                 if r.get("prediction_id") and thesis_key(r) is not None}
    return {
        "unresolved_n": len(by_thesis) - settled_n - error_n,
        "settlement_error_n": error_n,
        "duplicate_independent_thesis_n": max(0, len(keyed_ids) - len(by_thesis)),
    }


def _route_readiness(db: Any, sport: str, stat_type: str) -> dict[str, Any]:
    predictions = _route_predictions(db, sport, stat_type)
    ids = [str(row["prediction_id"]) for row in predictions if row.get("prediction_id")]
    settled = _settled_ids(db, ids) if ids else set()
    theses = {key for row in predictions if (key := thesis_key(row)) is not None}
    settled_theses = {
        key
        for row in predictions
        if str(row.get("prediction_id")) in settled
        if (key := thesis_key(row)) is not None
    }
    return {
        "sport": sport,
        "stat_type": stat_type,
        "forward_prediction_n": len(theses),
        "forward_settled_n": len(settled_theses),
        "forward_unsettled_n": max(0, len(theses) - len(settled_theses)),
        **_thesis_accounting(db, predictions, settled),
        "counting_basis": "UNIQUE_EVENT_PLAYER_STAT_LINE_THESIS",
        "calibration_or_certification_performed": False,
        "can_execute": False,
    }


def _nba_pra_forward_cutoff(snapshot: dict[str, Any], sport: str, stat_type: str) -> datetime | None:
    # PropLine PRA currently stores the book's scheduled start, not an
    # independently verified official tip. Preserve the conservative 20-minute
    # lead (#3095), including older snapshots. This is not official-tip proof.
    if (sport, stat_type) != ("NBA", "PRA"):
        return None
    tip = _aware(snapshot.get("event_start_time"))
    return tip - timedelta(minutes=20) if tip is not None else None


def _exact_nba_official_timing_verified(
    row: Mapping[str, Any],
    role: Mapping[str, Any],
    *,
    event_start: datetime,
    now: datetime,
) -> bool:
    """Require proof that the snapshot carries independently verified official timing."""
    if now >= event_start:
        return False
    official_start = _aware(role.get("official_game_start_utc"))
    if official_start is None:
        official_start = _aware(row.get("official_start_time_utc"))
    receipt = role.get("official_tip_receipt")
    if not isinstance(receipt, Mapping):
        receipt = row.get("official_tip_receipt")
    receipt_verified = False
    if isinstance(receipt, Mapping):
        receipt_start = _aware(receipt.get("official_start"))
        observed_at = _aware(receipt.get("observed_at"))
        receipt_verified = (
            receipt.get("verification_status") == "PASS"
            and receipt.get("source_kind") == "INDEPENDENT_OFFICIAL_SCHEDULE"
            and receipt.get("event_id") == row.get("event_id")
            and receipt_start is not None
            and observed_at is not None
            and observed_at <= now
        )
        if receipt_verified:
            if official_start is not None and official_start != receipt_start:
                return False
            official_start = official_start or receipt_start
    if official_start is None or official_start != event_start or now >= official_start:
        return False
    declared_source = role.get("official_start_time_source") or row.get("official_start_time_source")
    if str(declared_source or "").strip() in _OFFICIAL_NBA_TIMING_SOURCES:
        return True
    source_timestamps = row.get("source_timestamps")
    cdn_observed = (
        _aware(source_timestamps.get("NBA_CDN_SCHEDULE_V2"))
        if isinstance(source_timestamps, Mapping) else None
    )
    if cdn_observed is not None and cdn_observed <= now:
        return True
    availability = role.get("availability")
    if (
        isinstance(availability, Mapping)
        and availability.get("basis") == "OFFICIAL_NBA_CDN_PREGAME_BOXSCORE"
        and availability.get("source") == "NBA_CDN_LIVEDATA_BOXSCORE"
    ):
        return True
    return receipt_verified


def _exact_nba_availability_confirmed(
    role: Mapping[str, Any],
    *,
    captured: datetime,
) -> bool:
    """Require a confirmed, fresh availability record for the exact NBA player/event."""
    availability = role.get("availability")
    if not isinstance(availability, Mapping) or availability.get("fresh") is not True:
        return False
    available_at = _aware(availability.get("captured_at"))
    if available_at is None or available_at > captured:
        return False
    basis = str(availability.get("basis") or "").strip()
    source = str(availability.get("source") or "").strip()
    if basis == "CONFIRMED_STARTER" and source == "PROPLINE_NBA_LINEUPS_V1":
        confirmed_since = _aware(availability.get("lineup_since"))
        return (
            availability.get("lineup_status") == "confirmed"
            and confirmed_since is not None
            and confirmed_since <= available_at <= captured
        )
    if basis == "OFFICIAL_NBA_CDN_PREGAME_BOXSCORE" and source == "NBA_CDN_LIVEDATA_BOXSCORE":
        return (
            availability.get("status") == "AVAILABLE"
            and availability.get("designation") == "ACTIVE"
        )
    return False


def _eligible_exact_nba_scalar_snapshot(
    db: Any, source_snapshot_id: str, sport: str, stat_type: str, now: datetime
) -> tuple[list[dict[str, Any]], str | None]:
    """Re-read one exact NBA scalar snapshot with official timing and confirmed availability."""
    rows = _db_call(
        f"wow_prop_evidence_snapshots.select_exact_{stat_type.lower()}",
        lambda: db.table("wow_prop_evidence_snapshots")
        .select("source_snapshot_id,captured_at,event_id,event_start_time,sport,player,stat_type,line,hydration_status,blockers,role_status,source_timestamps,can_execute")
        .eq("source_snapshot_id", source_snapshot_id)
        .eq("sport", "NBA").eq("stat_type", stat_type).limit(2).execute().data or [],
    )
    if not rows:
        return [], "EXACT_NBA_SNAPSHOT_NOT_FOUND"
    if len(rows) != 1 or not isinstance(rows[0], Mapping):
        return [], "EXACT_NBA_SNAPSHOT_NOT_UNIQUE"
    row = dict(rows[0])
    if (
        str(row.get("source_snapshot_id")) != source_snapshot_id
        or row.get("sport") != "NBA"
        or row.get("stat_type") != stat_type
    ):
        return [], "EXACT_NBA_SNAPSHOT_IDENTITY_MISMATCH"
    if (
        row.get("hydration_status") != "PASS"
        or row.get("blockers") != []
        or row.get("can_execute") is not False
    ):
        return [], "EXACT_NBA_SNAPSHOT_NOT_CLEARED"
    captured = _aware(row.get("captured_at"))
    event_start = _aware(row.get("event_start_time"))
    if captured is None or event_start is None or thesis_key(row) is None:
        return [], "EXACT_NBA_SNAPSHOT_CHRONOLOGY_INVALID"
    if not captured <= now < event_start:
        return [], "EXACT_NBA_SNAPSHOT_NOT_PREGAME"
    role = row.get("role_status")
    if not isinstance(role, Mapping):
        return [], "EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"
    availability = role.get("availability")
    if not isinstance(availability, Mapping):
        return [], "EXACT_NBA_AVAILABILITY_UNCONFIRMED"
    role_game_id = role.get("official_game_id")
    availability_game_id = availability.get("event_id")
    official_game_id = role_game_id if role_game_id is not None else availability_game_id
    if (
        not isinstance(official_game_id, str)
        or re.fullmatch(r"[0-9]{10}", official_game_id) is None
        or row.get("event_id") != f"NBA:{official_game_id}"
        or str(availability_game_id or "") != official_game_id
    ):
        return [], "EXACT_NBA_SNAPSHOT_IDENTITY_MISMATCH"
    player_id = str(role.get("player_id") or "").strip()
    team = str(role.get("team") or "").strip()
    if (
        not player_id
        or str(availability.get("athlete_id") or "").strip() != player_id
        or not team
        or str(availability.get("team") or "").strip() != team
    ):
        return [], "EXACT_NBA_SNAPSHOT_IDENTITY_MISMATCH"
    if not _exact_nba_official_timing_verified(row, role, event_start=event_start, now=now):
        return [], "EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"
    if not _exact_nba_availability_confirmed(role, captured=captured):
        return [], "EXACT_NBA_AVAILABILITY_UNCONFIRMED"
    return [row], None


def _eligible_exact_pra_snapshot(db: Any, source_snapshot_id: str, now: datetime) -> list[dict[str, Any]]:
    """Re-read only the just-confirmed immutable NBA:PRA snapshot, fail closed."""
    rows = _db_call(
        "wow_prop_evidence_snapshots.select_exact_nba_pra",
        lambda: db.table("wow_prop_evidence_snapshots")
        .select("source_snapshot_id,captured_at,event_id,event_start_time,sport,player,stat_type,line,hydration_status,blockers,role_status,can_execute")
        .eq("source_snapshot_id", source_snapshot_id)
        .eq("sport", "NBA").eq("stat_type", "PRA").limit(2).execute().data or [],
    )
    if len(rows) != 1 or not isinstance(rows[0], dict):
        return []
    row = dict(rows[0])
    role = row.get("role_status")
    availability = role.get("availability") if isinstance(role, dict) else None
    captured = _aware(row.get("captured_at"))
    lineup_at = _aware(availability.get("captured_at")) if isinstance(availability, dict) else None
    confirmed_since = _aware(availability.get("lineup_since")) if isinstance(availability, dict) else None
    cutoff = _nba_pra_forward_cutoff(row, "NBA", "PRA")
    if (str(row.get("source_snapshot_id")) != source_snapshot_id or row.get("sport") != "NBA"
            or row.get("stat_type") != "PRA" or row.get("hydration_status") != "PASS"
            or row.get("blockers") != [] or row.get("can_execute") is not False
            or thesis_key(row) is None or captured is None or cutoff is None
            or not captured <= now < cutoff or not isinstance(availability, dict)
            or availability.get("basis") != "CONFIRMED_STARTER" or availability.get("fresh") is not True
            or availability.get("lineup_status") != "confirmed"
            or availability.get("source") != "PROPLINE_NBA_LINEUPS_V1"
            or not availability.get("event_id") or row.get("event_id") != f"NBA:{availability['event_id']}"
            or not role.get("player_id") or str(role["player_id"]) != str(availability.get("athlete_id"))
            or not role.get("team") or role["team"] != availability.get("team")
            or lineup_at is None or confirmed_since is None or not confirmed_since <= lineup_at <= captured):
        return []
    return [row]


def _exact_snapshot_hold_result(
    *, sport: str, stat_type: str, source_snapshot_id: str, hold_code: str
) -> dict[str, Any]:
    rows = [
        {
            "source_snapshot_id": source_snapshot_id,
            "direction": direction,
            "status": "HELD_FORWARD_PACKAGE_INVALID",
            "blockers": [hold_code],
            "probability_publishable": False,
            "can_execute": False,
        }
        for direction in DIRECTIONS
    ]
    expected = len(rows)
    return {
        "sport": sport,
        "stat_type": stat_type,
        "collector": COLLECTOR_GENERIC,
        "status": "HELD_EXACT_SNAPSHOT_INELIGIBLE",
        "blockers": [hold_code],
        "snapshots_considered": 0,
        "directions_considered": expected,
        "captured_forward_predictions": 0,
        "skipped_already_captured": 0,
        "held": expected,
        "rows": rows,
        "row_reconciliation": {
            "rows_in": expected,
            "rows_completed": 0,
            "rows_skipped": 0,
            "rows_held": expected,
            "balanced": True,
            "can_execute": False,
        },
        "calibration_readiness": {
            "sport": sport,
            "stat_type": stat_type,
            "forward_prediction_n": 0,
            "forward_settled_n": 0,
            "forward_unsettled_n": 0,
            "counting_basis": "UNIQUE_EVENT_PLAYER_STAT_LINE_THESIS",
            "calibration_or_certification_performed": False,
            "can_execute": False,
        },
        "settlement_adapter": "BACKEND_DERIVED_SCALAR_FROM_FROZEN_LINE_DIRECTION_V1",
        "settlement_actual_stat_source": "OFFICIAL_STAT_REQUIRED",
        "calibration_or_certification_performed": False,
        "can_execute": False,
    }


def run_generic_forward_route(
    *,
    sport: str,
    stat_type: str,
    max_snapshots: int,
    db: Any,
    market_api: Any,
    now: datetime,
    skip_theses: frozenset[tuple[str, str, str, str]] = frozenset(),
    should_stop: Callable[[], bool] | None = None,
    source_snapshot_id: str | None = None,
    queue: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    # queue: eligible snapshots the caller already read and ordered.
    # skip_theses: theses the caller knows are already captured for the active
    # artifact, so a bounded run moves on to unscored theses instead of
    # rescoring the soonest ones. Empty by default (unchanged behaviour).
    if source_snapshot_id is not None:
        exact_key = (sport, stat_type)
        in_scope = (
            isinstance(source_snapshot_id, str)
            and bool(source_snapshot_id.strip())
            and max_snapshots == 1
            and not skip_theses
            and (exact_key == EXACT_NBA_PRA_ROUTE or exact_key in EXACT_NBA_SCALAR_ROUTES)
        )
        if not in_scope:
            raise ValueError("EXACT_NBA_PRA_SCOPE_REQUIRED")
        if exact_key == EXACT_NBA_PRA_ROUTE:
            snapshots = _eligible_exact_pra_snapshot(db, source_snapshot_id, now)
        else:
            snapshots, hold_code = _eligible_exact_nba_scalar_snapshot(
                db, source_snapshot_id, sport, stat_type, now
            )
            if not snapshots:
                return _exact_snapshot_hold_result(
                    sport=sport,
                    stat_type=stat_type,
                    source_snapshot_id=source_snapshot_id,
                    hold_code=hold_code or "EXACT_NBA_SNAPSHOT_INELIGIBLE",
                )
    else:
        snapshots = queue if queue is not None else _eligible_snapshots(
            db, sport=sport, stat_type=stat_type, limit=max_snapshots + len(skip_theses), now=now
        )
    eligible_snapshot_count = len(snapshots)
    if source_snapshot_id is not None and (sport, stat_type) in EXACT_NBA_SCALAR_ROUTES:
        # The exact scalar read selects no team/opponent columns. Preserve the
        # verified participant identity on the prediction payload without
        # changing the PRA path or its eligibility return shape.
        for snapshot in snapshots:
            role = snapshot.get("role_status")
            if isinstance(role, Mapping):
                snapshot["team"] = snapshot.get("team") or role.get("team")
                snapshot["opponent"] = snapshot.get("opponent") or role.get("opponent")
    if skip_theses or queue is not None:
        snapshots = [row for row in snapshots if thesis_key(row) not in skip_theses][:max_snapshots]
    existing = _existing_thesis_directions(db, sport, stat_type)
    rows: list[dict[str, Any]] = []
    for index, snapshot in enumerate(snapshots):
        # A caller budget stops between snapshots; the rest stay for the next run.
        if index and should_stop is not None and should_stop():
            snapshots = snapshots[:index]
            break
        thesis = thesis_key(snapshot)
        assert thesis is not None
        for direction in DIRECTIONS:
            key = (thesis, direction)
            if key in existing:
                rows.append({
                    "source_snapshot_id": snapshot["source_snapshot_id"],
                    "direction": direction,
                    "status": "SKIPPED_ALREADY_CAPTURED_THESIS",
                    "can_execute": False,
                })
                continue
            cutoff = _nba_pra_forward_cutoff(snapshot, sport, stat_type)
            if (sport, stat_type) == ("NBA", "PRA") and (
                cutoff is None or now >= cutoff or datetime.now(timezone.utc) >= cutoff
            ):
                rows.append({
                    "source_snapshot_id": snapshot["source_snapshot_id"],
                    "direction": direction, "status": "HELD_FORWARD_PACKAGE_INVALID",
                    "blockers": ["NBA_PRA_FORWARD_PREGAME_CUTOFF"],
                    "probability_publishable": False, "can_execute": False,
                })
                continue
            identity = {
                "event_id": snapshot.get("event_id"),
                "event_start_time": snapshot.get("event_start_time"),
                "sport": sport,
                "player": snapshot.get("player"),
                "stat_type": stat_type,
                "line": snapshot.get("line"),
                "source_snapshot_id": snapshot.get("source_snapshot_id"),
                "direction": direction,
            }
            try:
                scored = market_api.score_prop(
                    market_api.ScorePropRequest(**identity), "WOW_BETTING_ENGINE"
                )
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
                rows.append({
                    "source_snapshot_id": snapshot["source_snapshot_id"],
                    "direction": direction,
                    "status": "HELD_SCORER",
                    "detail": detail,
                    "probability_publishable": False,
                    "can_execute": False,
                })
                continue
            except Exception as exc:
                rows.append({
                    "source_snapshot_id": snapshot["source_snapshot_id"],
                    "direction": direction,
                    "status": "HELD_SCORER_EXCEPTION",
                    "error_type": type(exc).__name__,
                    "probability_publishable": False,
                    "can_execute": False,
                })
                continue
            receipt = _persisted_forward_receipt(
                scored,
                sport=sport,
                stat_type=stat_type,
                snapshot=snapshot,
                direction=direction,
                cutoff=cutoff,
            )
            if receipt is not None:
                existing.add(key)
                rows.append({
                    "source_snapshot_id": snapshot["source_snapshot_id"],
                    "direction": direction,
                    "prediction_id": receipt["prediction_id"],
                    "status": "CAPTURED_FORWARD",
                    "probability_publishable": False,
                    "can_execute": False,
                })
                continue
            payload, package_blockers = _prediction_payload(
                sport=sport,
                stat_type=stat_type,
                snapshot=snapshot,
                direction=direction,
                scored=dict(scored),
                now=now,
            )
            if payload is None:
                rows.append({
                    "source_snapshot_id": snapshot["source_snapshot_id"],
                    "direction": direction,
                    "status": "HELD_FORWARD_PACKAGE_INVALID",
                    "blockers": list(package_blockers),
                    "probability_publishable": False,
                    "can_execute": False,
                })
                continue
            lock_blocker = _lock_blocker(payload, snapshot, cutoff)
            if lock_blocker is not None:
                rows.append({
                    "source_snapshot_id": snapshot["source_snapshot_id"],
                    "direction": direction, "status": "HELD_FORWARD_PACKAGE_INVALID",
                    "blockers": [lock_blocker],
                    "probability_publishable": False, "can_execute": False,
                })
                continue
            if source_snapshot_id is not None and payload.get("probability_publishable") is not False:
                authority_blocker = (
                    "NBA_PRA_RESEARCH_AUTHORITY_REQUIRED"
                    if (sport, stat_type) == EXACT_NBA_PRA_ROUTE
                    else "NBA_EXACT_SNAPSHOT_RESEARCH_AUTHORITY_REQUIRED"
                )
                rows.append({"source_snapshot_id": source_snapshot_id, "direction": direction,
                             "status": "HELD_FORWARD_PACKAGE_INVALID",
                             "blockers": [authority_blocker],
                             "probability_publishable": False, "can_execute": False})
                continue
            _persist_prediction(db, payload)
            existing.add(key)
            rows.append({
                "source_snapshot_id": snapshot["source_snapshot_id"],
                "direction": direction,
                "prediction_id": payload["prediction_id"],
                "status": "CAPTURED_FORWARD",
                "probability_publishable": payload["probability_publishable"],
                "can_execute": False,
            })

    expected = len(snapshots) * len(DIRECTIONS)
    completed = sum(row["status"] == "CAPTURED_FORWARD" for row in rows)
    skipped = sum(row["status"] == "SKIPPED_ALREADY_CAPTURED_THESIS" for row in rows)
    held = len(rows) - completed - skipped
    balanced = len(rows) == expected == completed + skipped + held
    blockers: list[str] = []
    if eligible_snapshot_count == 0:
        status = "HELD_NO_ELIGIBLE_PREGAME_SNAPSHOTS"
        blockers = ["NO_ELIGIBLE_PREGAME_SNAPSHOTS"]
    else:
        status = "COMPLETED" if balanced else "RECONCILIATION_FAILED"
    return {
        "sport": sport,
        "stat_type": stat_type,
        "collector": COLLECTOR_GENERIC,
        "status": status,
        "blockers": blockers,
        "snapshots_considered": len(snapshots),
        "directions_considered": expected,
        "captured_forward_predictions": completed,
        "skipped_already_captured": skipped,
        "held": held,
        "rows": rows,
        "row_reconciliation": {
            "rows_in": expected,
            "rows_completed": completed,
            "rows_skipped": skipped,
            "rows_held": held,
            "balanced": balanced,
            "can_execute": False,
        },
        "calibration_readiness": _route_readiness(db, sport, stat_type),
        "settlement_adapter": "BACKEND_DERIVED_SCALAR_FROM_FROZEN_LINE_DIRECTION_V1",
        "settlement_actual_stat_source": "OFFICIAL_STAT_REQUIRED",
        "calibration_or_certification_performed": False,
        "can_execute": False,
    }


def _parse_requested_routes(tokens: list[str]) -> list[tuple[str, str]]:
    if not tokens:
        return sorted(DECLARED_PROP_LANES)
    routes: list[tuple[str, str]] = []
    for token in tokens:
        parts = str(token or "").split(":", 1)
        if len(parts) != 2:
            raise ValueError(f"invalid prop route token: {token!r}; expected SPORT:STAT_TYPE")
        key = route_key(parts[0], parts[1])
        if key not in DECLARED_PROP_LANES:
            raise ValueError(f"undeclared prop route: {route_token(*key)}")
        if key not in routes:
            routes.append(key)
    return routes


def run_universal_prop_forward_evidence(
    req: UniversalPropForwardEvidenceRequest,
    *,
    db: Any,
    market_api: Any,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    requested = _parse_requested_routes(req.routes)
    route_results: list[dict[str, Any]] = []

    fantasy_requested = [FANTASY_ROUTE_TO_LANE[key] for key in requested if key in FANTASY_ROUTE_TO_LANE]
    fantasy_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    if fantasy_requested:
        fantasy = run_fantasy_score_forward_cohort(
            FantasyScoreForwardCohortRequest(
                lanes=fantasy_requested,
                max_snapshots_per_lane=req.max_snapshots_per_route,
            ),
            db=db,
            market_api=market_api,
            now=now,
        )
        for lane_result in fantasy["lanes"]:
            spec = LANE_SPECS[lane_result["lane"]]
            fantasy_by_key[(spec.sport, spec.stat_type)] = lane_result

    def collect_route(key: tuple[str, str]) -> dict[str, Any]:
        sport, stat_type = key
        collector, inventory_status, blocker = _collector_for(key)
        if collector == COLLECTOR_STRIKEOUT:
            result = run_prop_forward_cohort(
                PropForwardCohortRequest(max_snapshots=req.max_snapshots_per_route),
                db=db,
                market_api=market_api,
                now=now,
            )
            return {
                "sport": sport,
                "stat_type": stat_type,
                "collector": collector,
                "status": result["run_status"],
                "result": result,
                "can_execute": False,
            }
        elif collector == COLLECTOR_FANTASY:
            result = fantasy_by_key[key]
            return {
                "sport": sport,
                "stat_type": stat_type,
                "collector": collector,
                "status": "COMPLETED" if result["row_reconciliation"]["balanced"] else "RECONCILIATION_FAILED",
                "result": result,
                "can_execute": False,
            }
        elif collector == COLLECTOR_GENERIC:
            return run_generic_forward_route(
                sport=sport,
                stat_type=stat_type,
                max_snapshots=req.max_snapshots_per_route,
                db=db,
                market_api=market_api,
                now=now,
            )
        return {
            "sport": sport,
            "stat_type": stat_type,
            "collector": collector,
            "status": inventory_status,
            "blockers": [blocker] if blocker else [],
            "can_execute": False,
        }

    # Network-backed route collection dominates the universal cycle. Keep the
    # complete declared inventory, but collect independent routes concurrently
    # with a fixed bound. executor.map preserves requested-route order so the
    # reconciliation and audit output remain deterministic.
    worker_n = min(FORWARD_ROUTE_WORKERS, max(1, len(requested)))
    with ThreadPoolExecutor(max_workers=worker_n, thread_name_prefix="wow-prop-forward") as pool:
        route_results.extend(pool.map(collect_route, requested))

    route_keys = {(row["sport"], row["stat_type"]) for row in route_results}
    requested_keys = set(requested)
    balanced = route_keys == requested_keys and len(route_results) == len(requested)
    return {
        "terminal": True,
        "run_status": "COMPLETED" if balanced else "RECONCILIATION_FAILED",
        "routes_requested": len(requested),
        "routes_terminated": len(route_results),
        "route_reconciliation_balanced": balanced,
        "route_results": route_results,
        "full_inventory": build_forward_evidence_inventory(),
        "calibration_performed": False,
        "certification_performed": False,
        "promotion_performed": False,
        "production_registration_performed": False,
        "can_execute": False,
    }


__all__ = [
    "CAN_EXECUTE",
    "COLLECTOR_FANTASY",
    "COLLECTOR_GENERIC",
    "COLLECTOR_NONE",
    "COLLECTOR_SEPARATE",
    "COLLECTOR_STRIKEOUT",
    "EVIDENCE_SOURCE_KIND",
    "FORWARD_CONTRACT_REQUIRED",
    "MODEL_BUILD_REQUIRED",
    "ForwardRouteInventoryRow",
    "UniversalPropForwardEvidenceRequest",
    "build_forward_evidence_inventory",
    "route_key",
    "route_token",
    "run_generic_forward_route",
    "run_universal_prop_forward_evidence",
    "thesis_key",
]
