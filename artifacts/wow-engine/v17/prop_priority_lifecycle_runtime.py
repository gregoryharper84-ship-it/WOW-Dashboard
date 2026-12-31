"""Bounded priority lifecycle endpoints for NFL/MLB/WNBA/NBA prop closure.

The scheduled priority workflow already owns sport-specific hydration/evidence
acquisition. Re-running the universal network-backed forward collector inside the
same synchronous HTTP request duplicated work and could exceed the production
proxy deadline before lifecycle health was persisted.

This module separates the remaining closure work into:
* exact-route settlement; and
* a durable DB-first lifecycle audit over already persisted predictions/outcomes.

Neither endpoint fits, certifies, promotes, publishes, ranks, prices or executes
sporting probabilities. ``can_execute`` is false unconditionally.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import logging
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from github_actions_oidc import scout_route_auth_dependency
# Research-only NBA/WNBA candidate routes join the generic forward collector
# through this overlay. Import it before binding collector helpers below so
# direct callers of this module dispatch all seven NBA scalar routes.
import v17.basketball_candidate_forward_overlay  # noqa: F401
import v17.prop_exact_route_settlement as settlement_runtime
import v17.prop_lifecycle_autopilot as lifecycle_base
import v17.prop_universal_forward_evidence as forward_runtime
from v17.prop_calibrator_candidate_runtime import (
    PropCalibratorCandidateRequest,
    run_prop_calibrator_candidate_audit,
)
from v17.prop_certification_runtime import (
    PropCertificationAuditRequest,
    run_prop_certification_audit,
)
from v17.prop_evidence_chronology import pregame_evidence, quarantine_reasons
from v17.prop_forward_cohort_identity import FORWARD_EVIDENCE_KIND, is_forward_evidence
from v17.prop_lifecycle_autopilot_runtime import (
    enrich_artifact_cohort_health,
    enrich_calibrator_candidate_health,
)
from v17.prop_operator_summary import summarize_prop_routes
from v17.prediction_keyset_pagination import paginate_by_prediction_id
from v17.prop_production_registration import (
    PropProductionRegistrationAuditRequest,
    _run_prop_production_registration_audit_from_cert,
    run_prop_production_registration_audit,
)
from v17.prop_universal_forward_evidence import (
    COLLECTOR_GENERIC,
    _collector_for,
    build_forward_evidence_inventory,
    route_key,
    run_generic_forward_route,
)

CAN_EXECUTE = False
PROVIDER = "WOW_PROP_FITTED_MODEL_V1"
PAGE_SIZE = 1000
OUTCOME_CHUNK_SIZE = 150
COUNTING_BASIS = "UNIQUE_EVENT_PLAYER_STAT_LINE_THESIS"
# Pregame scoring of already persisted snapshots (DB-first, no acquisition).
# Bounded so the hourly audit stays inside the caller's 120 s deadline.
PREGAME_SCORING_MAX_SNAPSHOTS = 8
PREGAME_SCORING_DEADLINE_SECONDS = 45.0
MAX_HELD_IDS_REPORTED = 20


class PriorityPropSettlementRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    routes: list[str] = Field(default_factory=list)
    limit: int = Field(default=20, ge=1, le=200)


class PriorityPropDurableAuditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    routes: list[str] = Field(default_factory=list)


def _line_key(value: Any) -> str | None:
    try:
        return format(Decimal(str(value)).normalize(), "f")
    except (InvalidOperation, TypeError, ValueError):
        return None


def _thesis_key(row: Mapping[str, Any]) -> tuple[str, str, str, str] | None:
    event_id = str(row.get("event_id") or "").strip()
    player = " ".join(str(row.get("player") or "").split()).casefold()
    stat_type = str(row.get("stat_type") or "").strip().upper()
    line = _line_key(row.get("line"))
    if not event_id or not player or not stat_type or line is None:
        return None
    return event_id, player, stat_type, line


def _artifact_identity(row: Mapping[str, Any]) -> tuple[str, str, str, str, str]:
    return (
        str(row.get("feature_schema_version") or ""),
        str(row.get("model_family") or ""),
        str(row.get("model_artifact_version") or ""),
        str(row.get("model_artifact_checksum") or row.get("artifact_checksum") or ""),
        str(row.get("calibration_version") or row.get("calibrator_version") or ""),
    )


def _paginate(build: Callable[[], Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    start = 0
    while True:
        page = build().range(start, start + PAGE_SIZE - 1).execute().data or []
        batch = [dict(row) for row in page]
        output.extend(batch)
        if len(batch) < PAGE_SIZE:
            return output
        start += PAGE_SIZE


def _settled_prediction_ids(db: Any, prediction_ids: list[str]) -> set[str]:
    settled: set[str] = set()
    for offset in range(0, len(prediction_ids), OUTCOME_CHUNK_SIZE):
        chunk = prediction_ids[offset:offset + OUTCOME_CHUNK_SIZE]
        rows = _paginate(
            lambda chunk=chunk: db.table("wow_outcomes")
            .select("prediction_id,actual_stat,settlement_timestamp,void")
            .in_("prediction_id", chunk)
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


def _durable_route_readiness(db: Any, *, sport: str, stat_type: str) -> dict[str, Any]:
    rows = paginate_by_prediction_id(
        lambda: db.table("wow_predictions")
        .select(
            "prediction_id,event_id,event_start_time,model_timestamp,locked_at,player,stat_type,line,"
            "source_snapshot_id,evidence_source_kind,feature_schema_version,model_family,"
            "model_artifact_version,model_artifact_checksum,calibration_version"
        )
        .eq("sport", sport)
        .eq("stat_type", stat_type)
        .eq("model_provider_identity", PROVIDER),
        page_size=PAGE_SIZE,
    )

    forward: list[dict[str, Any]] = []
    for row in rows:
        if not row.get("prediction_id") or not row.get("source_snapshot_id"):
            continue
        if not is_forward_evidence({**row, "sport": sport, "stat_type": stat_type}):
            continue
        if _thesis_key(row) is None:
            continue
        forward.append(row)
    quarantined = quarantine_reasons(db, forward)
    eligible = [row for row in forward if str(row["prediction_id"]) not in quarantined]

    ids = [str(row["prediction_id"]) for row in eligible]
    settled_ids = _settled_prediction_ids(db, ids) if ids else set()
    route_theses = {_thesis_key(row) for row in eligible}
    route_theses.discard(None)
    settled_theses = {
        _thesis_key(row)
        for row in eligible
        if str(row.get("prediction_id")) in settled_ids
    }
    settled_theses.discard(None)

    grouped: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in eligible:
        identity = _artifact_identity(row)
        if not all(identity[:4]):
            continue
        grouped[identity].append(row)

    artifact_cohorts: list[dict[str, Any]] = []
    for identity, group in sorted(grouped.items()):
        theses = {_thesis_key(row) for row in group}
        theses.discard(None)
        settled = {
            _thesis_key(row)
            for row in group
            if str(row.get("prediction_id")) in settled_ids
        }
        settled.discard(None)
        feature_schema, family, version, checksum, calibration = identity
        artifact_cohorts.append({
            "feature_schema_version": feature_schema,
            "model_family": family,
            "model_artifact_version": version,
            "model_artifact_checksum": checksum,
            "calibration_version": calibration,
            "forward_prediction_n": len(theses),
            "forward_settled_n": len(settled),
            "forward_unsettled_n": max(0, len(theses) - len(settled)),
            "counting_basis": COUNTING_BASIS,
            "can_execute": False,
        })

    return {
        "sport": sport,
        "stat_type": stat_type,
        "forward_prediction_n": len(route_theses),
        "forward_settled_n": len(settled_theses),
        "forward_unsettled_n": max(0, len(route_theses) - len(settled_theses)),
        "chronology_quarantined": dict(Counter(quarantined.values())),
        "artifact_cohorts": artifact_cohorts,
        "counting_basis": COUNTING_BASIS,
        "calibration_or_certification_performed": False,
        "can_execute": False,
    }


def _durable_forward_result(db: Any, tokens: list[str]) -> dict[str, Any]:
    inventory = {
        lifecycle_base._route_token(row.get("sport"), row.get("stat_type")): dict(row)
        for row in build_forward_evidence_inventory()
        if isinstance(row, Mapping)
    }
    route_results: list[dict[str, Any]] = []
    for token in tokens:
        sport, stat_type = token.split(":", 1)
        item = inventory.get(token, {})
        route_results.append({
            "sport": sport,
            "stat_type": stat_type,
            "collector": item.get("collector"),
            "status": item.get("status") or "DURABLE_EVIDENCE_AUDIT",
            "blockers": [item.get("blocker")] if item.get("blocker") else [],
            "calibration_readiness": _durable_route_readiness(db, sport=sport, stat_type=stat_type),
            "can_execute": False,
        })
    return {
        "terminal": True,
        "run_status": "COMPLETED",
        "routes_requested": len(tokens),
        "routes_terminated": len(route_results),
        "route_reconciliation_balanced": len(route_results) == len(tokens),
        "route_results": route_results,
        "calibration_performed": False,
        "certification_performed": False,
        "promotion_performed": False,
        "production_registration_performed": False,
        "can_execute": False,
    }


def _settlement_inventory_result(tokens: list[str]) -> dict[str, Any]:
    wanted = set(tokens)
    rows = [
        dict(row) for row in settlement_runtime.build_settlement_inventory()
        if lifecycle_base._route_token(row.get("sport"), row.get("stat_type")) in wanted
    ]
    return {
        "route_dispositions": rows,
        "results": [],
        "can_execute": False,
    }


def _captured_theses_for_active_artifact(db: Any, sport: str, stat_type: str, now: datetime
                                         ) -> frozenset[tuple[str, str, str, str]]:
    """Upcoming theses already captured in both directions for the active identity."""
    return _complete_theses(_captured_sides_for_active_artifact(db, sport, stat_type, now))


def _complete_theses(captured_sides: frozenset) -> frozenset[tuple[str, str, str, str]]:
    return frozenset(key for key, side in captured_sides if side == "MORE" and (key, "LESS") in captured_sides)


def _captured_sides_for_active_artifact(db: Any, sport: str, stat_type: str, now: datetime
                                        ) -> frozenset[tuple[tuple[str, str, str, str], str]]:
    """(thesis, direction) pairs of upcoming props already captured by the route's
    active artifact under its current calibrator.

    The identity is (model_artifact_version, calibrator_version): a governed
    calibrator change on the same artifact yields distinct immutable rows, so
    theses captured before the change are scored once more under it.
    """
    active = db.table("wow_prop_fitted_model_artifacts").select("model_artifact_version,calibrator_version") \
        .eq("sport", sport).eq("stat_type", stat_type).eq("active", True).execute().data or []
    identities = {(str(row["model_artifact_version"]), str(row.get("calibrator_version") or ""))
                  for row in active if row.get("model_artifact_version")}
    if not identities:
        return frozenset()
    rows = paginate_by_prediction_id(
        lambda: db.table("wow_predictions")
        .select("prediction_id,source_snapshot_id,event_id,player,stat_type,line,direction,model_artifact_version,"
                "calibration_version,event_start_time,model_timestamp,locked_at")
        .eq("sport", sport)
        .eq("stat_type", stat_type)
        .eq("model_provider_identity", PROVIDER)
        .eq("evidence_source_kind", FORWARD_EVIDENCE_KIND)
        .gt("event_start_time", now.isoformat()),
        page_size=PAGE_SIZE,
    )
    sides: set[tuple[tuple[str, str, str, str], str]] = set()
    # A row that broke the chronology rule is not evidence, so its thesis is still open.
    for row in pregame_evidence(db, rows):
        key = _thesis_key(row)
        identity = (str(row.get("model_artifact_version")), str(row.get("calibration_version") or ""))
        if key is not None and identity in identities:
            sides.add((key, str(row.get("direction") or "").upper()))
    return frozenset(sides)


# Snapshots the scorer held on both sides. They go behind untried ones, so a prop
# that cannot be scored never blocks its route. Process-local: a restart retries.
_held_snapshot_ids: dict[str, set[str]] = {}


def _pregame_queue(db: Any, token: str, skip: frozenset, now: datetime
                   ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """One route's eligible snapshots, its unresolved ones oldest first, and typed exclusions."""
    sport, stat_type = token.split(":", 1)
    excluded = {"HELD_LATEST_SNAPSHOT_TIED": 0, "HELD_LATEST_SNAPSHOT_BLOCKED": 0}
    eligible = forward_runtime._eligible_snapshots(
        db, sport=sport, stat_type=stat_type, limit=None, now=now, excluded=excluded)
    queue = [row for row in eligible if forward_runtime.thesis_key(row) not in skip]
    held = _held_snapshot_ids.get(token, set())
    queue.sort(key=lambda row: str(row["source_snapshot_id"]) in held)  # stable: keeps oldest first
    return eligible, queue, excluded


def _queue_priority(token: str, queue: list[dict[str, Any]]) -> tuple:
    if not queue:
        return (2, "", "", token)
    head = queue[0]
    held = str(head["source_snapshot_id"]) in _held_snapshot_ids.get(token, set())
    kickoff = datetime.fromisoformat(str(head["event_start_time"]).replace("Z", "+00:00")).astimezone(timezone.utc)
    return (int(held), kickoff.isoformat(), str(head.get("first_captured_at") or ""), token)


def _thesis_disposition(queue_n: int, excluded: Mapping[str, int], already_scored: int, *,
                        scored: int = 0, held: int = 0, deadline: bool = True) -> dict[str, Any]:
    """Count every upcoming thesis exactly once, with the reason it is not scored."""
    waiting = queue_n - scored - held
    disposition = {"SCORED": scored, "HELD": held, "ALREADY_SCORED": already_scored,
                   "DEFERRED_DEADLINE": waiting if deadline else 0,
                   "DEFERRED_ROUTE_CAP": 0 if deadline else waiting, **excluded}
    return {"theses_total": queue_n + already_scored + sum(excluded.values()),
            "thesis_disposition": disposition}


def _continuation(queue: list[dict[str, Any]], tried: frozenset[str] | set[str] = frozenset(),
                  held: frozenset[str] | set[str] = frozenset()) -> dict[str, Any]:
    """Where the next run resumes this route. Scoring reads receipts, not this record."""
    waiting = [str(row["source_snapshot_id"]) for row in queue if str(row["source_snapshot_id"]) not in tried]
    return {"next_source_snapshot_id": waiting[0] if waiting else None,
            "held_source_snapshot_ids": sorted(held)[:MAX_HELD_IDS_REPORTED]}


def _attach_pregame_scoring(dashboard: Any, scoring_stage: Mapping[str, Any]) -> None:
    """Put each route's scoring disposition on its health row, so a deferral is durable."""
    result = scoring_stage.get("result")
    if not isinstance(result, Mapping) or not isinstance(dashboard, Mapping):
        return
    keys = ("status", "error_type", "theses_total", "thesis_disposition", "held_by_code",
            "next_source_snapshot_id", "held_source_snapshot_ids")
    by_route = {row["route"]: {key: row[key] for key in keys if key in row} for row in result.get("routes") or []}
    for row in dashboard.get("route_rows") or []:
        scoring = by_route.get(f"{row.get('sport')}:{row.get('stat_type')}")
        if scoring is not None:
            row["pregame_scoring"] = {**scoring, "can_execute": False}


def run_pregame_forward_scoring(
    db: Any,
    market_api: Any,
    tokens: list[str],
    *,
    now: datetime,
    max_snapshots: int = PREGAME_SCORING_MAX_SNAPSHOTS,
    deadline_seconds: float = PREGAME_SCORING_DEADLINE_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Score persisted pregame snapshots with the route's existing fitted scorer.

    The hourly lane seeds snapshots but nothing scored them pregame, so the
    immutable forward cohort could not grow. This runs only the generic
    exact-route scorer over snapshots already in the database (no acquisition),
    persists immutable IMMUTABLE_PREGAME_SETTLED predictions, and never fits,
    calibrates, certifies, promotes, publishes or executes.
    """
    started = clock()
    routes: list[dict[str, Any]] = []
    generic: list[tuple[str, frozenset, frozenset, list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]] = []
    for token in tokens:
        sport, stat_type = token.split(":", 1)
        collector, _status, blocker = _collector_for(route_key(sport, stat_type))
        if collector != COLLECTOR_GENERIC:
            routes.append({"route": token, "status": "SKIPPED_NOT_GENERIC_COLLECTOR",
                           "collector": collector, "blocker": blocker, "can_execute": False})
            continue
        try:
            sides = _captured_sides_for_active_artifact(db, sport, stat_type, now)
        except Exception:  # noqa: BLE001 - lookup failure only costs a rescore (upsert dedupes)
            sides = frozenset()
        skip = _complete_theses(sides)
        try:
            generic.append((token, skip, sides, *_pregame_queue(db, token, skip, now)))
        except Exception as exc:  # noqa: BLE001 - one route never blocks another
            routes.append({"route": token, "status": "FAILED", "error_type": type(exc).__name__,
                           "can_execute": False})
    # The route whose next unresolved prop kicks off soonest, then has waited longest.
    # Counting already-scored props instead starved the routes with the most props.
    generic.sort(key=lambda item: _queue_priority(item[0], item[4]))

    def over_budget() -> bool:
        return clock() - started > deadline_seconds

    for token, skip, sides, eligible, queue, excluded in generic:
        sport, stat_type = token.split(":", 1)
        already_scored = len(eligible) - len(queue)
        if over_budget():
            routes.append({"route": token, "status": "DEFERRED_DEADLINE",
                           "skipped_captured_for_active_artifact": len(skip),
                           **_thesis_disposition(len(queue), excluded, already_scored),
                           **_continuation(queue), "can_execute": False})
            continue
        try:
            out = run_generic_forward_route(sport=sport, stat_type=stat_type, max_snapshots=max_snapshots,
                                            db=db, market_api=market_api, now=now, skip_theses=skip,
                                            should_stop=over_budget,
                                            queue=queue or eligible, captured_sides=sides)
        except Exception as exc:  # noqa: BLE001 - one route never blocks another
            routes.append({"route": token, "status": "FAILED", "error_type": type(exc).__name__,
                           "can_execute": False})
            continue
        held_codes: dict[str, int] = defaultdict(int)
        held_sides: Counter[str] = Counter()
        tried: set[str] = set()
        for row in out.get("rows") or []:
            tried.add(str(row.get("source_snapshot_id")))
            if str(row.get("status", "")).startswith("HELD"):
                held_sides[str(row.get("source_snapshot_id"))] += 1
                detail = row.get("detail") if isinstance(row.get("detail"), Mapping) else {}
                held_codes[str(detail.get("code") or row.get("status"))] += 1
        waiting_ids = {str(row["source_snapshot_id"]) for row in queue}
        _held_snapshot_ids[token] = (_held_snapshot_ids.get(token, set()) & waiting_ids) | {
            snapshot_id for snapshot_id, sides in held_sides.items() if sides >= 2}
        routes.append({
            "route": token,
            "collector": out.get("collector"),
            "status": out.get("status"),
            "blockers": list(out.get("blockers") or []),
            "skipped_captured_for_active_artifact": len(skip),
            "snapshots_considered": out.get("snapshots_considered"),
            "captured_forward_predictions": out.get("captured_forward_predictions"),
            "skipped_already_captured": out.get("skipped_already_captured"),
            "held": out.get("held"),
            "held_by_code": dict(held_codes),
            "row_reconciliation": out.get("row_reconciliation"),
            **_thesis_disposition(len(queue), excluded, already_scored,
                                  scored=len(tried) - len(held_sides), held=len(held_sides),
                                  deadline=len(tried) < max_snapshots),
            **_continuation(queue, tried, set(held_sides)),
            "can_execute": False,
        })
    backlog = {row["route"]: row["thesis_disposition"] for row in routes if "thesis_disposition" in row}
    deferred = sum(d["DEFERRED_DEADLINE"] + d["DEFERRED_ROUTE_CAP"] for d in backlog.values())
    _log.warning("%s %s", PREGAME_BACKLOG_LOG_PREFIX, json.dumps(
        {"deferred_theses": deferred, "routes": backlog, "can_execute": False,
         "failed_routes": [row["route"] for row in routes if row["status"] == "FAILED"]}, sort_keys=True))
    return {
        "routes": routes,
        "deferred_theses": deferred,
        "captured_forward_predictions": sum(int(r.get("captured_forward_predictions") or 0) for r in routes),
        "max_snapshots_per_route": max_snapshots,
        "elapsed_seconds": round(clock() - started, 3),
        "acquisition_performed": False,
        "calibration_or_certification_performed": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def _emit_audit_stage_log(
    *,
    cycle_id: str,
    stage_name: str,
    event: str,
    routes_requested: int,
    elapsed_seconds: float | None = None,
    status: str | None = None,
    failure_code: str | None = None,
) -> None:
    """Emit a bounded non-PII server breadcrumb that survives client HTTP timeouts."""
    payload: dict[str, Any] = {
        "cycle_id": cycle_id,
        "stage": stage_name,
        "event": event,
        "routes_requested": int(routes_requested),
        "can_execute": False,
    }
    if status is not None:
        payload["status"] = str(status)[:80]
    if elapsed_seconds is not None:
        payload["elapsed_seconds"] = elapsed_seconds
    if failure_code is not None:
        payload["failure_code"] = str(failure_code)[:120]
    try:
        _log.warning("%s %s", AUDIT_STAGE_LOG_PREFIX, json.dumps(payload, sort_keys=True))
    except Exception:  # noqa: BLE001 - logging never alters audit behavior
        pass


def _timed_safe_stage(
    stage_name: str,
    call: Callable[[], Any],
    *,
    cycle_id: str,
    routes_requested: int,
    perf_clock: Callable[[], float] = time.perf_counter,
) -> dict[str, Any]:
    """Bracket one audit stage with crash-surviving START/END/FAIL breadcrumbs."""
    _emit_audit_stage_log(
        cycle_id=cycle_id,
        stage_name=stage_name,
        event="START",
        routes_requested=routes_requested,
    )
    started = perf_clock()
    try:
        stage = lifecycle_base._safe_stage(stage_name, call)
    except BaseException as exc:
        elapsed = round(max(0.0, perf_clock() - started), 3)
        _emit_audit_stage_log(
            cycle_id=cycle_id,
            stage_name=stage_name,
            event="FAIL",
            routes_requested=routes_requested,
            elapsed_seconds=elapsed,
            status="CANCELLED",
            failure_code=type(exc).__name__,
        )
        raise
    elapsed = round(max(0.0, perf_clock() - started), 3)
    stage["elapsed_seconds"] = elapsed
    if stage.get("status") == "PASS":
        _emit_audit_stage_log(
            cycle_id=cycle_id,
            stage_name=stage_name,
            event="END",
            routes_requested=routes_requested,
            elapsed_seconds=elapsed,
            status="PASS",
        )
    else:
        _emit_audit_stage_log(
            cycle_id=cycle_id,
            stage_name=stage_name,
            event="FAIL",
            routes_requested=routes_requested,
            elapsed_seconds=elapsed,
            status=str(stage.get("status") or "FAILED"),
            failure_code=str(stage.get("error_type") or "STAGE_FAILED"),
        )
    return stage


class CertificationStageReuseError(RuntimeError):
    """Typed fail-closed refusal when the preceding certification stage cannot be reused."""


def _canonical_route_token(token: Any) -> str:
    if not isinstance(token, str):
        raise CertificationStageReuseError("CERTIFICATION_REUSE_ROUTE_TOKEN_INVALID")
    parts = token.split(":")
    if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
        raise CertificationStageReuseError("CERTIFICATION_REUSE_ROUTE_TOKEN_INVALID")
    canonical = lifecycle_base._route_token(parts[0], parts[1])
    if canonical != token:
        raise CertificationStageReuseError("CERTIFICATION_REUSE_ROUTE_TOKEN_NOT_CANONICAL")
    return canonical


def _validated_certification_for_reuse(
    certification_stage: Mapping[str, Any],
    *,
    expected_tokens: tuple[str, ...],
    include_inactive: bool,
) -> Mapping[str, Any]:
    """Validate exact route scope and wrapper integrity before reusing certification."""
    if include_inactive is not True:
        raise CertificationStageReuseError("CERTIFICATION_REUSE_INCLUDE_INACTIVE_REQUIRED")
    if not expected_tokens:
        raise CertificationStageReuseError("CERTIFICATION_REUSE_EMPTY_ROUTE_SCOPE")
    canonical_expected = tuple(_canonical_route_token(token) for token in expected_tokens)
    if len(set(canonical_expected)) != len(canonical_expected):
        raise CertificationStageReuseError("CERTIFICATION_REUSE_DUPLICATE_REQUEST_TOKEN")
    if (
        not isinstance(certification_stage, Mapping)
        or certification_stage.get("stage") != "CALIBRATION_CERTIFICATION_READINESS"
        or certification_stage.get("status") != "PASS"
        or certification_stage.get("can_execute") is not False
    ):
        raise CertificationStageReuseError("CERTIFICATION_STAGE_NOT_PASS")
    cert_result = certification_stage.get("result")
    if (
        not isinstance(cert_result, Mapping)
        or cert_result.get("status") != "PROP_CERTIFICATION_AUDIT_COMPLETE"
        or cert_result.get("can_execute") is not False
        or not isinstance(cert_result.get("artifact_rows"), list)
        or isinstance(cert_result.get("certified_pass_n"), bool)
        or not isinstance(cert_result.get("certified_pass_n"), int)
        or isinstance(cert_result.get("reviewed_policy_count"), bool)
        or not isinstance(cert_result.get("reviewed_policy_count"), int)
    ):
        raise CertificationStageReuseError("CERTIFICATION_RESULT_CONTRACT_INVALID")
    inventory = cert_result.get("route_policy_inventory")
    if not isinstance(inventory, list):
        raise CertificationStageReuseError("CERTIFICATION_ROUTE_INVENTORY_MISSING")
    observed_tokens: list[str] = []
    for entry in inventory:
        if not isinstance(entry, Mapping):
            raise CertificationStageReuseError("CERTIFICATION_ROUTE_INVENTORY_ENTRY_INVALID")
        sport = entry.get("sport")
        stat_type = entry.get("stat_type")
        if (
            not isinstance(sport, str)
            or not isinstance(stat_type, str)
            or not sport.strip()
            or not stat_type.strip()
            or ":" in sport
            or ":" in stat_type
        ):
            raise CertificationStageReuseError("CERTIFICATION_ROUTE_INVENTORY_IDENTITY_INVALID")
        observed_tokens.append(lifecycle_base._route_token(sport, stat_type))
    if len(set(observed_tokens)) != len(observed_tokens):
        raise CertificationStageReuseError("CERTIFICATION_ROUTE_INVENTORY_DUPLICATE")
    if set(observed_tokens) != set(canonical_expected):
        raise CertificationStageReuseError("CERTIFICATION_ROUTE_SCOPE_MISMATCH")
    return cert_result


def _bracket_health_persistence(
    db: Any,
    *,
    cycle_id: str,
    dashboard: Mapping[str, Any],
    routes_requested: int,
    perf_clock: Callable[[], float] = time.perf_counter,
) -> tuple[dict[str, Any], float]:
    stage_name = "HEALTH_PERSISTENCE"
    _emit_audit_stage_log(
        cycle_id=cycle_id,
        stage_name=stage_name,
        event="START",
        routes_requested=routes_requested,
    )
    started = perf_clock()
    try:
        persistence = lifecycle_base.persist_lifecycle_health(
            db, cycle_id=cycle_id, dashboard=dashboard
        )
    except BaseException as exc:
        elapsed = round(max(0.0, perf_clock() - started), 3)
        _emit_audit_stage_log(
            cycle_id=cycle_id,
            stage_name=stage_name,
            event="FAIL",
            routes_requested=routes_requested,
            elapsed_seconds=elapsed,
            status="CANCELLED" if not isinstance(exc, Exception) else "FAILED",
            failure_code=type(exc).__name__,
        )
        raise
    elapsed = round(max(0.0, perf_clock() - started), 3)
    status = str(persistence.get("status") or "UNKNOWN") if isinstance(persistence, Mapping) else "UNKNOWN"
    if status in {"PASS", "NO_ROWS"}:
        _emit_audit_stage_log(
            cycle_id=cycle_id,
            stage_name=stage_name,
            event="END",
            routes_requested=routes_requested,
            elapsed_seconds=elapsed,
            status=status,
        )
    else:
        failure_code = (
            str(persistence.get("error_type") or status)
            if isinstance(persistence, Mapping)
            else "HEALTH_PERSISTENCE_INVALID"
        )
        _emit_audit_stage_log(
            cycle_id=cycle_id,
            stage_name=stage_name,
            event="FAIL",
            routes_requested=routes_requested,
            elapsed_seconds=elapsed,
            status=status,
            failure_code=failure_code,
        )
    return persistence, elapsed


def run_priority_durable_audit(
    req: PriorityPropDurableAuditRequest,
    *,
    db: Any,
    market_api: Any = None,
    now: datetime | None = None,
    perf_clock: Callable[[], float] = time.perf_counter,
) -> dict[str, Any]:
    captured_at = datetime.now(timezone.utc).isoformat()
    cycle_id = str(uuid4())
    tokens = list(lifecycle_base._requested_tokens(req.routes))
    frozen_tokens = tuple(tokens)
    routes_requested = len(frozen_tokens)
    scoring_stage = None
    if market_api is not None:
        scoring_stage = _timed_safe_stage(
            "PREGAME_FORWARD_SCORING",
            lambda: run_pregame_forward_scoring(db, market_api, list(frozen_tokens),
                                                now=now or datetime.now(timezone.utc)),
            cycle_id=cycle_id,
            routes_requested=routes_requested,
            perf_clock=perf_clock,
        )

    forward_stage = _timed_safe_stage(
        "DURABLE_FORWARD_EVIDENCE_AUDIT",
        lambda: _durable_forward_result(db, list(frozen_tokens)),
        cycle_id=cycle_id,
        routes_requested=routes_requested,
        perf_clock=perf_clock,
    )
    certification_include_inactive = True
    certification_stage = _timed_safe_stage(
        "CALIBRATION_CERTIFICATION_READINESS",
        lambda: run_prop_certification_audit(
            PropCertificationAuditRequest(
                routes=list(frozen_tokens),
                include_inactive=certification_include_inactive,
            ),
            db=db,
        ),
        cycle_id=cycle_id,
        routes_requested=routes_requested,
        perf_clock=perf_clock,
    )
    registration_stage = _timed_safe_stage(
        "PRODUCTION_REGISTRATION_AUDIT",
        lambda: _run_prop_production_registration_audit_from_cert(
            PropProductionRegistrationAuditRequest(routes=list(frozen_tokens)),
            _validated_certification_for_reuse(
                certification_stage,
                expected_tokens=frozen_tokens,
                include_inactive=certification_include_inactive,
            ),
            db=db,
        ),
        cycle_id=cycle_id,
        routes_requested=routes_requested,
        perf_clock=perf_clock,
    )
    candidate_stage = _timed_safe_stage(
        "CALIBRATOR_CANDIDATE_EVIDENCE",
        lambda: run_prop_calibrator_candidate_audit(
            PropCalibratorCandidateRequest(routes=list(frozen_tokens), include_inactive=True), db=db
        ),
        cycle_id=cycle_id,
        routes_requested=routes_requested,
        perf_clock=perf_clock,
    )

    dashboard = lifecycle_base.build_lifecycle_dashboard(
        forward=forward_stage.get("result"),
        settlement=_settlement_inventory_result(list(frozen_tokens)),
        certification=certification_stage.get("result"),
        registration=registration_stage.get("result"),
        requested_tokens=list(frozen_tokens),
        captured_at=captured_at,
    )
    result = {
        "terminal": True,
        "cycle_id": cycle_id,
        "captured_at": captured_at,
        "routes_requested": routes_requested,
        "forward_capture": forward_stage,
        "certification_readiness": certification_stage,
        "production_registration": registration_stage,
        "calibrator_candidate_evidence": candidate_stage,
        "dashboard": dashboard,
        "automatic_certification": False,
        "automatic_promotion": False,
        "can_execute": False,
    }
    enrich_artifact_cohort_health(result)
    enrich_calibrator_candidate_health(result, candidate_stage.get("result"))
    stage_statuses = {
        stage["stage"]: stage["status"]
        for stage in (forward_stage, certification_stage, registration_stage, candidate_stage)
    }
    failed = [name for name, status in stage_statuses.items() if status != "PASS"]
    result["stage_statuses"] = stage_statuses
    result["operator_summary"] = summarize_prop_routes(
        result["dashboard"], requested_routes=list(frozen_tokens), stage_statuses=stage_statuses,
    )
    timed_stages = []
    if scoring_stage is not None:
        timed_stages.append(scoring_stage)
        result["pregame_forward_scoring"] = scoring_stage
        _attach_pregame_scoring(result["dashboard"], scoring_stage)
        if scoring_stage["status"] != "PASS":
            failed.append(scoring_stage["stage"])
    timed_stages.extend((forward_stage, certification_stage, registration_stage, candidate_stage))
    stage_timings = {
        stage["stage"]: stage["elapsed_seconds"] for stage in timed_stages
    }
    result["failed_stages"] = failed
    result["run_status"] = "COMPLETED" if not failed else "COMPLETED_WITH_STAGE_BLOCKERS"
    persistence, persistence_elapsed = _bracket_health_persistence(
        db,
        cycle_id=cycle_id,
        dashboard=result["dashboard"],
        routes_requested=routes_requested,
        perf_clock=perf_clock,
    )
    stage_timings["HEALTH_PERSISTENCE"] = persistence_elapsed
    result["stage_timings_seconds"] = stage_timings
    result["health_persistence"] = persistence
    result["artifact_isolation_enforced"] = True
    result["calibrator_candidate_generation_enabled"] = True
    result["untouched_holdout_required"] = True
    result["automatic_certification"] = False
    result["automatic_promotion"] = False
    result["can_execute"] = False
    return result


_log = logging.getLogger("wow.v17.prop_priority_lifecycle_runtime")
AUDIT_STAGE_LOG_PREFIX = "WOW_PRIORITY_AUDIT_STAGE"
PREGAME_BACKLOG_LOG_PREFIX = "WOW_PRIORITY_PREGAME_BACKLOG"
SETTLEMENT_SUMMARY_LOG_PREFIX = "WOW_PRIORITY_SETTLEMENT_SUMMARY"
SETTLEMENT_FAILURE_LOG_PREFIX = "WOW_PRIORITY_SETTLEMENT_PERSISTENCE_FAILURE"


def settlement_held_summary(result: Mapping[str, Any], *, sample_limit: int = 12) -> dict[str, Any]:
    """Count settlement rows by route, status and blocker (observability only).

    Reads the endpoint's own per-row results; changes no row, hold or outcome.
    Samples carry ids and typed codes only, never player data or provider bodies.
    """
    counts: dict[str, int] = defaultdict(int)
    samples: list[dict[str, Any]] = []
    for row in result.get("results") or []:
        if not isinstance(row, Mapping):
            counts["ROW_NOT_OBJECT"] += 1
            continue
        status = str(row.get("status") or "UNKNOWN")
        key = "|".join((str(row.get("route") or ""), status, str(row.get("blocker") or "")))
        counts[key] += 1
        if not status.startswith("SETTLED") and len(samples) < sample_limit:
            samples.append({k: row.get(k) for k in ("prediction_id", "route", "status", "blocker",
                                                    "error_type", "provider_event_id", "match_n",
                                                    "canonical_game_id", "official_state",
                                                    "roster_blocker", "roster_status")
                            if row.get(k) is not None})
    return {"by_route_status_blocker": dict(sorted(counts.items())), "held_samples": samples}


def install_priority_prop_lifecycle_runtime(
    app: FastAPI,
    *,
    auth_dependency: Any,
    db_client_fn: Callable[[], Any],
    market_api: Any = None,
) -> None:
    automation_auth = scout_route_auth_dependency(auth_dependency)

    if not any(getattr(route, "path", None) == "/v17/prop-priority-settlement-run" for route in app.router.routes):
        @app.post(
            "/v17/prop-priority-settlement-run",
            dependencies=[automation_auth],
            operation_id="runWowV17PriorityPropSettlement",
        )
        def priority_prop_settlement(req: PriorityPropSettlementRequest):
            try:
                result = settlement_runtime.run_exact_route_settlement(
                    settlement_runtime.ExactRouteSettlementRequest(routes=req.routes, limit=req.limit),
                    db=db_client_fn(),
                )
            except settlement_runtime.SettlementPersistenceError as exc:
                # Nothing was settled or held: report the failed boundary as a typed 503.
                failure = {
                    "status": "SETTLEMENT_PERSISTENCE_FAILED",
                    "boundary": exc.boundary,
                    "error_type": exc.error_type,
                    "error_code": exc.error_code,
                    "automatic_certification": False,
                    "automatic_promotion": False,
                    "can_execute": False,
                }
                _log.warning("%s %s", SETTLEMENT_FAILURE_LOG_PREFIX, json.dumps(failure, sort_keys=True))
                return JSONResponse(status_code=503, content=failure)
            result["automatic_certification"] = False
            result["automatic_promotion"] = False
            result["can_execute"] = False
            try:
                summary = settlement_held_summary(result)
                result["held_by_status"] = summary["by_route_status_blocker"]
                _log.warning("%s %s", SETTLEMENT_SUMMARY_LOG_PREFIX, json.dumps(
                    {"held": result.get("held"), "settled_or_voided": result.get("settled_or_voided"),
                     "considered": result.get("pending_predictions_considered"), **summary,
                     "can_execute": False}, sort_keys=True, default=str))
            except Exception:  # noqa: BLE001 - observability never changes the settlement response
                pass
            return result

    if not any(getattr(route, "path", None) == "/v17/prop-priority-durable-audit-run" for route in app.router.routes):
        @app.post(
            "/v17/prop-priority-durable-audit-run",
            dependencies=[automation_auth],
            operation_id="runWowV17PriorityPropDurableAudit",
        )
        def priority_prop_durable_audit(req: PriorityPropDurableAuditRequest):
            return run_priority_durable_audit(req, db=db_client_fn(), market_api=market_api)


__all__ = [
    "CAN_EXECUTE",
    "PriorityPropDurableAuditRequest",
    "PriorityPropSettlementRequest",
    "install_priority_prop_lifecycle_runtime",
    "run_priority_durable_audit",
]
