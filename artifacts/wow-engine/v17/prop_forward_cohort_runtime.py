"""Server-owned forward prop calibration cohort capture for WOW V17.

This runtime reuses canonical prop evidence and the existing fitted scorer to
record immutable pregame forecasts in ``wow_predictions``.  It does not fit,
certify, promote, or fabricate a calibrator.  The existing governed settlement
loop remains the sole grader.  Calibration thresholds are read from backend-
owned PROP_PROBABILITY capability evidence.

WOW-PATCH-2026-09-02-V17-PROP-FORWARD-COHORT
can_execute=false unconditionally.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from v17.prop_evidence_chronology import lock_order_blocker, pregame_evidence
from v17.prop_forward_latest_snapshot import select_latest_pregame_snapshots
from v17.prop_forward_lock import avoid_quarantined_id, stamp_lock

SPORT = "MLB"
STAT_TYPE = "PITCHER_STRIKEOUTS"
PROVIDER = "WOW_PROP_FITTED_MODEL_V1"
CAPABILITY_KEY = "PROP_PROBABILITY"
DIRECTIONS = ("MORE", "LESS")

# PostgREST returns at most 1000 rows per request. Any unbounded select over a
# growing ledger silently truncates, which would under-count the calibration
# cohort rather than fail. Page every unbounded read instead.
PAGE_SIZE = 1000

# The Supabase edge rejects an oversized request URI with a plain HTTP 400
# before PostgREST ever sees it, which supabase-py surfaces only as APIError.
# A ``prediction_id=in.(...)`` filter costs ~45 URL bytes per id, so the whole
# request line crosses that edge limit at roughly 630 ids. Chunking keeps every
# filtered read far below it regardless of how large the cohort grows.
IN_FILTER_CHUNK_SIZE = 200


class PropForwardCohortBoundaryError(RuntimeError):
    """A governed persistence boundary failed.

    Carries the exact table/operation that failed alongside the underlying
    exception type so a failed pass names its boundary instead of collapsing to
    an untyped ``APIError``. This never downgrades a failure into a success.
    """

    def __init__(self, boundary: str, error: BaseException) -> None:
        super().__init__(f"{boundary}: {type(error).__name__}")
        self.boundary = boundary
        self.error_type = type(error).__name__
        self.__cause__ = error


def _db_call(boundary: str, call: Callable[[], Any]) -> Any:
    try:
        return call()
    except PropForwardCohortBoundaryError:
        raise
    except Exception as exc:
        raise PropForwardCohortBoundaryError(boundary, exc) from exc


def _paginate(boundary: str, build: Callable[[], Any]) -> list[dict[str, Any]]:
    """Read every row behind ``build`` without truncating at the page cap."""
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


class PropForwardCohortRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_snapshots: int = Field(default=50, ge=1, le=200)


def _aware(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _snapshot_key(snapshot_id: Any, direction: str) -> tuple[str, str]:
    return str(snapshot_id), str(direction).upper()


def _eligible_snapshots(db: Any, limit: int, *, now: datetime) -> list[dict[str, Any]]:
    rows = _db_call(
        "wow_prop_evidence_snapshots.select_eligible",
        lambda: db.table("wow_prop_evidence_snapshots")
        .select(
            "source_snapshot_id,captured_at,event_id,event_start_time,sport,player,"
            "stat_type,line,hydration_status,blockers"
        )
        .eq("sport", SPORT)
        .eq("stat_type", STAT_TYPE)
        .eq("hydration_status", "PASS")
        # Bound the scan to the future slate the caller actually selects from.
        # Ordering the whole ledger by event_start_time and taking a fixed window
        # would let accumulated history crowd future rows out of that window
        # entirely, silently capturing nothing while still reporting success.
        .gt("event_start_time", now.isoformat())
        .order("event_start_time")
        .order("captured_at", desc=True)
        .limit(limit * 3)
        .execute().data or [],
    )
    return select_latest_pregame_snapshots(rows, limit=limit, now=now, aware=_aware)


def _existing_forward_keys(db: Any) -> set[tuple[str, str]]:
    rows = _paginate(
        "wow_predictions.select_existing_forward_keys",
        lambda: db.table("wow_predictions")
        .select("prediction_id,source_snapshot_id,direction,event_start_time,model_timestamp,locked_at")
        .eq("sport", SPORT)
        .eq("stat_type", STAT_TYPE)
        .eq("model_provider_identity", PROVIDER),
    )
    evidence = _db_call(
        "wow_prop_evidence_snapshots.select_existing_captured_at",
        lambda: pregame_evidence(db, rows),
    )
    return {
        _snapshot_key(row.get("source_snapshot_id"), row.get("direction"))
        for row in evidence
        if row.get("source_snapshot_id") and str(row.get("direction") or "").upper() in DIRECTIONS
    }


def _extract_model_output(scored: dict[str, Any], direction: str) -> dict[str, Any] | None:
    prediction = scored.get("prediction")
    if isinstance(prediction, dict):
        return dict(prediction)
    research = scored.get("research_model_output")
    if not isinstance(research, dict):
        return None
    selected = research.get("raw_specialist_probability")
    if selected is None:
        selected = research.get("raw_probability_more" if direction.upper() == "MORE" else "raw_probability_less")
    return {
        "raw_model_probability": selected,
        "probability_more": research.get("raw_probability_more"),
        "probability_less": research.get("raw_probability_less"),
        "push_probability": research.get("push_probability"),
        "model_provider_identity": research.get("provider_identity"),
        "model_family": research.get("model_family"),
        "model_artifact_version": research.get("model_artifact_version"),
        "model_artifact_checksum": research.get("model_artifact_checksum"),
        "specialist_version": research.get("specialist_version"),
        "certification_id": research.get("certification_id"),
        "distribution_type": research.get("distribution_type"),
        "calibration_status": research.get("calibration_status"),
        "calibrated_probability": research.get("calibrated_probability"),
        "calibrated_probability_lower_bound": research.get("calibrated_probability_lower_bound"),
        "calibrated_probability_upper_bound": research.get("calibrated_probability_upper_bound"),
        "model_timestamp": research.get("model_timestamp"),
    }


def _prediction_id(snapshot_id: str, direction: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"wow-v17-forward-prop:{snapshot_id}:{direction.upper()}"))


def _prediction_payload(
    snapshot: dict[str, Any],
    direction: str,
    scored: dict[str, Any],
    *,
    now: datetime,
) -> dict[str, Any] | None:
    output = _extract_model_output(scored, direction)
    if output is None or output.get("raw_model_probability") is None:
        return None
    # Temporal provenance is mandatory. Never substitute recorder wall-clock
    # time for a scorer that failed to state when the probability was knowable.
    model_timestamp = _aware(output.get("model_timestamp"))
    event_start = _aware(snapshot.get("event_start_time"))
    captured_at = _aware(snapshot.get("captured_at"))
    if model_timestamp is None or event_start is None or captured_at is None:
        return None
    if model_timestamp >= event_start or captured_at >= event_start or now >= event_start:
        return None

    provider = output.get("model_provider_identity") or PROVIDER
    if provider != PROVIDER:
        return None

    payload: dict[str, Any] = {
        "prediction_id": _prediction_id(str(snapshot["source_snapshot_id"]), direction),
        "event_id": snapshot["event_id"],
        "event_start_time": snapshot["event_start_time"],
        "model_timestamp": model_timestamp.isoformat(),
        "player": snapshot.get("player"),
        "sport": SPORT,
        "market_type": "PLAYER_PROP",
        "stat_type": STAT_TYPE,
        "line": float(snapshot["line"]),
        "direction": direction.upper(),
        "probability_publishable": bool(scored.get("probability_publishable") is True),
        "money_lane_status": "PAYOUT_UNRESOLVED",
        "source_snapshot_id": snapshot["source_snapshot_id"],
        "blockers": list(scored.get("blockers") or []),
        "model_provider_identity": provider,
    }
    for key in (
        "raw_model_probability", "independent_model_probability", "effective_sample_size",
        "calibration_status", "calibration_method", "calibration_version",
        "calibration_training_n", "calibration_parent_cohort", "calibration_fit_start",
        "calibration_fit_end", "bounds_method_version", "calibrated_probability",
        "calibrated_probability_lower_bound", "calibrated_probability_upper_bound",
        "probability_ceiling", "model_family", "model_artifact_version",
        "model_artifact_checksum", "model_bundle_fingerprint",
        "model_artifact_lifecycle_state", "feature_schema_version",
        "feature_transform_version", "feature_snapshot_hash", "training_dataset_hash",
        "training_code_sha", "specialist_version", "certification_id",
        "distribution_type", "probability_more", "probability_less", "push_probability",
    ):
        if output.get(key) is not None:
            payload[key] = output[key]
    if scored.get("research_only") is True:
        payload["probability_publishable"] = False
    return payload


def _persist_prediction(db: Any, payload: dict[str, Any]) -> None:
    _db_call(
        "wow_predictions.select_quarantined_forward_id",
        lambda: avoid_quarantined_id(db, payload),
    )
    _db_call(
        "wow_predictions.upsert_forward_prediction",
        lambda: db.table("wow_predictions").upsert(
            payload, on_conflict="prediction_id", ignore_duplicates=True
        ).execute(),
    )


def _forward_predictions(db: Any) -> list[dict[str, Any]]:
    rows = _paginate(
        "wow_predictions.select_forward_predictions",
        lambda: db.table("wow_predictions")
        .select("prediction_id,event_start_time,model_timestamp,locked_at,source_snapshot_id,direction")
        .eq("sport", SPORT)
        .eq("stat_type", STAT_TYPE)
        .eq("model_provider_identity", PROVIDER),
    )
    eligible: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        if not row.get("source_snapshot_id") or lock_order_blocker(row) is not None:
            continue
        if str(row.get("direction") or "").upper() in DIRECTIONS:
            eligible.append(row)
    return eligible


def _settled_prediction_ids(db: Any, prediction_ids: list[str]) -> set[str]:
    if not prediction_ids:
        return set()
    settled: set[str] = set()
    for chunk in _chunks(list(prediction_ids), IN_FILTER_CHUNK_SIZE):
        rows = _paginate(
            "wow_outcomes.select_settled_predictions",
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


def _capability_evidence(db: Any) -> tuple[dict[str, Any], bool]:
    result = _db_call(
        "wow_runtime_capabilities.select_evidence",
        lambda: db.table("wow_runtime_capabilities")
        .select("capability_key,evidence")
        .eq("capability_key", CAPABILITY_KEY)
        .limit(1).execute(),
    )
    row = (result.data or [None])[0]
    if not isinstance(row, dict):
        return {}, False
    return dict(row.get("evidence") or {}), True


def _readiness(evidence: dict[str, Any], prediction_n: int, settled_n: int) -> dict[str, Any]:
    try:
        phase_b_n = int(evidence.get("phase_b_min_settled_n"))
        phase_c_n = int(evidence.get("phase_c_min_settled_n"))
    except (TypeError, ValueError):
        return {
            "status": "CALIBRATION_THRESHOLDS_UNAVAILABLE",
            "forward_prediction_n": prediction_n,
            "forward_settled_n": settled_n,
            "calibrator_fit_allowed": False,
            "can_execute": False,
        }
    if phase_b_n <= 0 or phase_c_n < phase_b_n:
        return {
            "status": "CALIBRATION_THRESHOLDS_INVALID",
            "forward_prediction_n": prediction_n,
            "forward_settled_n": settled_n,
            "calibrator_fit_allowed": False,
            "can_execute": False,
        }
    status = "PHASE_A_FORWARD_COHORT_BUILDING"
    if settled_n >= phase_c_n:
        status = "PHASE_C_THRESHOLD_REACHED_CALIBRATOR_FIT_REQUIRED"
    elif settled_n >= phase_b_n:
        status = "PHASE_B_THRESHOLD_REACHED_CALIBRATOR_FIT_REQUIRED"
    return {
        "status": status,
        "forward_prediction_n": prediction_n,
        "forward_settled_n": settled_n,
        "phase_b_min_settled_n": phase_b_n,
        "phase_c_min_settled_n": phase_c_n,
        "remaining_to_phase_b": max(0, phase_b_n - settled_n),
        "remaining_to_phase_c": max(0, phase_c_n - settled_n),
        "calibrator_fit_allowed": False,
        "can_execute": False,
    }


def _cohort_counts(predictions: list[dict[str, Any]], settled_ids: set[str]) -> tuple[int, int]:
    """Count independent source snapshots, not paired directional rows.

    MORE/LESS forecasts from the same immutable line share one realized pitcher
    outcome. Counting both toward the 200/500 readiness thresholds would double
    effective sample size without adding an independent event.
    """
    prediction_sources = {
        str(row["source_snapshot_id"])
        for row in predictions
        if row.get("source_snapshot_id")
    }
    settled_sources = {
        str(row["source_snapshot_id"])
        for row in predictions
        if row.get("source_snapshot_id") and str(row.get("prediction_id")) in settled_ids
    }
    return len(prediction_sources), len(settled_sources)


def _reconcile_capability(db: Any) -> dict[str, Any]:
    predictions = _forward_predictions(db)
    ids = [str(row["prediction_id"]) for row in predictions]
    settled = _settled_prediction_ids(db, ids)
    prediction_n, settled_n = _cohort_counts(predictions, settled)
    evidence, exists = _capability_evidence(db)
    readiness = _readiness(evidence, prediction_n, settled_n)
    if exists:
        updated = dict(evidence)
        updated["forward_prediction_n"] = prediction_n
        updated["forward_settled_n"] = settled_n
        updated["forward_cohort_counting_basis"] = "UNIQUE_SOURCE_SNAPSHOT"
        updated["forward_cohort_readiness"] = readiness
        _db_call(
            "wow_runtime_capabilities.update_evidence",
            lambda: db.table("wow_runtime_capabilities").update({"evidence": updated}).eq(
                "capability_key", CAPABILITY_KEY
            ).execute(),
        )
    return readiness


def _reconcile_rows(snapshot_count: int, outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    """Account for every attempted direction exactly once.

    Mirrors the governed row contract ``rows_in = rows_completed + rows_held +
    rows_rejected``. An unbalanced pass is reported as a reconciliation failure
    rather than a success with a quietly short count.
    """
    rows_in = snapshot_count * len(DIRECTIONS)
    completed = sum(1 for row in outcomes if row["status"] == "CAPTURED_FORWARD")
    skipped = sum(1 for row in outcomes if row["status"] == "SKIPPED_ALREADY_CAPTURED")
    held = sum(1 for row in outcomes if str(row["status"]).startswith("HELD_"))
    return {
        "rows_in": rows_in,
        "rows_completed": completed,
        "rows_skipped_already_captured": skipped,
        "rows_held": held,
        "rows_terminated": len(outcomes),
        "balanced": rows_in == len(outcomes) == completed + skipped + held,
        "can_execute": False,
    }


def run_prop_forward_cohort(
    req: PropForwardCohortRequest,
    *,
    db: Any,
    market_api: Any,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    snapshots = _eligible_snapshots(db, req.max_snapshots, now=now)
    existing = _existing_forward_keys(db)
    outcomes: list[dict[str, Any]] = []

    for snapshot in snapshots:
        for direction in DIRECTIONS:
            key = _snapshot_key(snapshot.get("source_snapshot_id"), direction)
            if key in existing:
                outcomes.append({
                    "source_snapshot_id": key[0], "direction": direction,
                    "status": "SKIPPED_ALREADY_CAPTURED", "can_execute": False,
                })
                continue
            identity = {
                "event_id": snapshot.get("event_id"),
                "event_start_time": snapshot.get("event_start_time"),
                "sport": SPORT,
                "player": snapshot.get("player"),
                "stat_type": STAT_TYPE,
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
                outcomes.append({
                    "source_snapshot_id": key[0], "direction": direction,
                    "status": "HELD_SCORER", "detail": detail,
                    "probability_publishable": False, "can_execute": False,
                })
                continue
            except Exception as exc:
                outcomes.append({
                    "source_snapshot_id": key[0], "direction": direction,
                    "status": "HELD_SCORER_EXCEPTION", "error_type": type(exc).__name__,
                    "probability_publishable": False, "can_execute": False,
                })
                continue
            payload = _prediction_payload(snapshot, direction, scored, now=now)
            if payload is None:
                outcomes.append({
                    "source_snapshot_id": key[0], "direction": direction,
                    "status": "HELD_FORWARD_PACKAGE_INVALID",
                    "probability_publishable": False, "can_execute": False,
                })
                continue
            lock_blocker = stamp_lock(payload, snapshot)
            if lock_blocker is not None:
                outcomes.append({
                    "source_snapshot_id": key[0], "direction": direction,
                    "status": "HELD_FORWARD_PACKAGE_INVALID", "blockers": [lock_blocker],
                    "probability_publishable": False, "can_execute": False,
                })
                continue
            _persist_prediction(db, payload)
            existing.add(key)
            outcomes.append({
                "source_snapshot_id": key[0], "direction": direction,
                "prediction_id": payload["prediction_id"],
                "status": "CAPTURED_FORWARD",
                "probability_publishable": payload["probability_publishable"],
                "research_only": bool(scored.get("research_only") is True),
                "can_execute": False,
            })

    readiness = _reconcile_capability(db)
    reconciliation = _reconcile_rows(len(snapshots), outcomes)
    return {
        "terminal": True,
        # A pass that cannot account for every attempted row is not a success.
        "run_status": "COMPLETED" if reconciliation["balanced"] else "RECONCILIATION_FAILED",
        "snapshots_considered": len(snapshots),
        "directions_considered": reconciliation["rows_in"],
        "captured_forward_predictions": reconciliation["rows_completed"],
        "rows": outcomes,
        "row_reconciliation": reconciliation,
        "calibration_readiness": readiness,
        "calibrator_fit_performed": False,
        "can_execute": False,
    }
