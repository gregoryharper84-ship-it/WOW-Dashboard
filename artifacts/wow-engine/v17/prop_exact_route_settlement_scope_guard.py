"""Scope guard for exact-route settlement.

Settlement grades every fitted-provider prediction that meets the pregame
chronology rule: forward evidence first, then predictions made for a direct
request. A direct prediction gets an outcome as a receipt only. Certification,
calibration and learning drop it by ``is_forward_evidence``, so its outcome is
never a calibration observation. Strikeout rows also keep their existing
forward selector.

No calibration, certification, promotion, publication, or execution authority
is granted here. ``can_execute`` remains false.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import logging
from typing import Any, Callable

import httpx

import v17.prop_exact_route_settlement as runtime
from v17.nfl_atd_historical_grade_packet import PINNED as SEPARATELY_GRADED_IDS
from v17.prop_evidence_chronology import quarantine_reasons
from v17.prop_forward_cohort_identity import LEGACY_UNMARKED_ROUTE, is_forward_evidence
from v17.prop_forward_cohort_runtime import _forward_predictions as legacy_strikeout_forward_predictions
from v17.prop_universal_forward_evidence import route_key, route_token
from v17.prediction_keyset_pagination import paginate_by_prediction_id


LEGACY_STRIKEOUT_ROUTE = LEGACY_UNMARKED_ROUTE
BASE_RUNNER = runtime.run_exact_route_settlement
QUARANTINE_LOG_PREFIX = "WOW_PROP_CHRONOLOGY_QUARANTINE"
_log = logging.getLogger("wow.v17.prop_exact_route_settlement_scope_guard")


CANDIDATE_READ_BOUNDARY = "wow_predictions.select_exact_route_forward_settlement_candidates"
CAPTURE_READ_BOUNDARY = "wow_prop_evidence_snapshots.select_exact_route_capture_times"


def _eligible_predictions(
    db: Any,
    *,
    requested_routes: set[tuple[str, str]],
    now: datetime,
) -> list[dict[str, Any]]:
    """Return settleable rows, all forward evidence ahead of any direct prediction."""
    try:
        rows = paginate_by_prediction_id(
            lambda: db.table("wow_predictions")
            .select(
                "prediction_id,source_snapshot_id,event_id,event_start_time,model_timestamp,locked_at,"
                "player,sport,stat_type,line,direction,model_family,model_artifact_version,"
                "model_artifact_checksum,primary_failure_path,evidence_source_kind"
            )
            .eq("model_provider_identity", runtime.PROVIDER)
            .lt("event_start_time", now.isoformat()),
            page_size=runtime.PAGE_SIZE,
        )
    except ValueError:
        raise  # keyset cursor integrity failures stay distinct from persistence failures
    except Exception as exc:
        raise runtime.SettlementPersistenceError(CANDIDATE_READ_BOUNDARY, exc) from exc

    candidates: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        key = route_key(row.get("sport"), row.get("stat_type"))
        if key not in requested_routes or key not in runtime.SUPPORTED_SETTLEMENT_ROUTES:
            continue
        if not row.get("source_snapshot_id"):
            continue
        # These receipts need the separate official NFL document check (#1942).
        if str(row.get("prediction_id")) in SEPARATELY_GRADED_IDS:
            continue
        candidates.append(row)
    try:
        quarantined = quarantine_reasons(db, candidates)
    except Exception as exc:
        raise runtime.SettlementPersistenceError(CAPTURE_READ_BOUNDARY, exc) from exc
    if quarantined:
        _log.warning("%s %s", QUARANTINE_LOG_PREFIX, json.dumps(
            {"by_reason": Counter(quarantined.values()), "rows": len(quarantined), "can_execute": False},
            sort_keys=True,
        ))

    legacy_ids: set[str] = set()
    if LEGACY_STRIKEOUT_ROUTE in requested_routes:
        legacy_ids = {
            str(row.get("prediction_id"))
            for row in legacy_strikeout_forward_predictions(db)
            if row.get("prediction_id")
        }

    eligible: list[dict[str, Any]] = []
    for row in candidates:
        prediction_id = str(row.get("prediction_id") or "")
        if prediction_id in quarantined:
            continue
        if route_key(row.get("sport"), row.get("stat_type")) == LEGACY_STRIKEOUT_ROUTE and prediction_id not in legacy_ids:
            continue
        eligible.append(row)
    eligible.sort(
        key=lambda row: (
            not is_forward_evidence(row),
            runtime._aware(row.get("event_start_time")),
            str(row.get("prediction_id") or ""),
        )
    )
    return eligible


def settlement_scope(predictions: list[dict[str, Any]]) -> dict[str, Any]:
    forward_n = sum(1 for row in predictions if is_forward_evidence(row))
    return {
        "settlement_scope": "FORWARD_EVIDENCE_THEN_DIRECT_RECEIPTS",
        "forward_evidence_predictions_eligible": forward_n,
        "direct_predictions_eligible": len(predictions) - forward_n,
        "direct_predictions_are_calibration_evidence": False,
    }


def run_exact_route_settlement(
    req: runtime.ExactRouteSettlementRequest,
    *,
    db: Any,
    http_get: Callable[..., Any] = httpx.get,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    requested_routes = runtime._parse_routes(req.routes)
    supported_requested = set(requested_routes) & set(runtime.SUPPORTED_SETTLEMENT_ROUTES)
    predictions = _eligible_predictions(
        db,
        requested_routes=supported_requested,
        now=now,
    )
    ids = [str(row["prediction_id"]) for row in predictions if row.get("prediction_id")]
    existing = runtime._existing_outcomes(db, ids) if ids else set()
    pending = [
        row for row in predictions
        if str(row.get("prediction_id")) not in existing
    ][: req.limit]
    snapshot_ids = [
        str(row["source_snapshot_id"])
        for row in pending
        if row.get("source_snapshot_id")
    ]
    snapshot_map = runtime._snapshots(db, snapshot_ids) if snapshot_ids else {}

    results: list[dict[str, Any]] = []
    for prediction in pending:
        prediction_id = str(prediction.get("prediction_id") or "")
        snapshot_id = str(prediction.get("source_snapshot_id") or "")
        snapshot = snapshot_map.get(snapshot_id)
        key = route_key(prediction.get("sport"), prediction.get("stat_type"))
        if not snapshot:
            results.append({
                "prediction_id": prediction_id,
                "route": route_token(*key),
                "status": "IDENTITY_UNRESOLVED",
                "blocker": "SOURCE_SNAPSHOT_REQUIRED",
                "can_execute": False,
            })
            continue
        if key in runtime.MLB_SUPPORTED:
            result = runtime.settle_mlb_scalar(
                prediction, snapshot, http_get=http_get, now=now
            )
        elif key in runtime.WNBA_SUPPORTED:
            result = runtime.settle_wnba_scalar(
                prediction, snapshot, http_get=http_get, now=now
            )
        else:
            result = {
                "status": "EXACT_ROUTE_SETTLEMENT_ADAPTER_REQUIRED",
                "can_execute": False,
            }
        outcome = result.get("outcome") if isinstance(result.get("outcome"), dict) else None
        if outcome is not None:
            runtime._persist_outcome(db, outcome)
        results.append({
            "prediction_id": prediction_id,
            "route": route_token(*key),
            **result,
        })

    settled = sum(
        1 for row in results if str(row.get("status") or "").startswith("SETTLED")
    )
    held = len(results) - settled
    route_dispositions = []
    for key in requested_routes:
        status, source, blocker = runtime._route_status(key)
        route_dispositions.append({
            "sport": key[0],
            "stat_type": key[1],
            "status": status,
            "official_source": source,
            "blocker": blocker,
            "can_execute": False,
        })
    return {
        "terminal": True,
        "run_status": "COMPLETED",
        "requested_routes": len(requested_routes),
        "supported_settlement_routes_requested": len(supported_requested),
        "pending_predictions_considered": len(pending),
        "settled_or_voided": settled,
        "held": held,
        "results": results,
        "route_dispositions": route_dispositions,
        "full_settlement_inventory": runtime.build_settlement_inventory(),
        **settlement_scope(predictions),
        "calibration_performed": False,
        "certification_performed": False,
        "promotion_performed": False,
        "production_registration_performed": False,
        "can_execute": False,
    }


def install() -> None:
    runtime.run_exact_route_settlement = run_exact_route_settlement


install()


__all__ = [
    "BASE_RUNNER",
    "install",
    "run_exact_route_settlement",
    "settlement_scope",
]
