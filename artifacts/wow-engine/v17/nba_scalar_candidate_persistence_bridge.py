"""Persist immutable NBA scalar candidate predictions during research scoring.

The base NBA scalar scorer remains the sole fitted-model owner. This wrapper only
turns an already-frozen pregame snapshot plus a valid research candidate output
into the existing universal forward-evidence ledger row. It does not calibrate,
certify, promote, rank, publish, or execute anything.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from v17.nba_scalar_candidate_bridge import (
    is_nba_scalar_candidate_request,
    score_nba_scalar_candidate_research as _score_nba_scalar_candidate_research,
)
from v17 import prop_universal_forward_evidence as forward_runtime
from v17.prop_universal_forward_evidence import (
    _aware,
    _nba_pra_forward_cutoff,
    _persist_prediction,
)


def _prediction_payload(**kwargs: Any):
    # The live-schema installer may replace the builder after this bridge
    # imports. Resolve it at call time so both collectors use the same
    # artifact-pinned immutable prediction identity.
    return forward_runtime._prediction_payload(**kwargs)


def _snapshot_for_prediction(db: Any, source_snapshot_id: str) -> dict[str, Any] | None:
    result = (
        db.table("wow_prop_evidence_snapshots")
        .select(
            "source_snapshot_id,captured_at,event_id,event_start_time,sport,player,"
            "stat_type,line,hydration_status,blockers,can_execute"
        )
        .eq("source_snapshot_id", source_snapshot_id)
        .limit(2)
        .execute()
    )
    rows = [dict(row) for row in (result.data or [])]
    return rows[0] if len(rows) == 1 else None


def _hold(
    scored: dict[str, Any],
    *,
    traversal_status: str,
    forward_status: str,
    blockers: list[str] | None = None,
    error_type: str | None = None,
) -> dict[str, Any]:
    traversal = dict(scored.get("backend_traversal") or {})
    traversal["prediction_ledger_write"] = traversal_status
    scored["backend_traversal"] = traversal
    evidence = {
        "status": forward_status,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }
    if blockers is not None:
        evidence["blockers"] = list(blockers)
    if error_type is not None:
        evidence["error_type"] = error_type
    scored["forward_evidence"] = evidence
    return scored


def score_nba_scalar_candidate_research(
    market_api: Any,
    req: Any,
    *,
    model_identity: str,
    trusted_context_loader: Any = None,
) -> dict[str, Any]:
    """Score through the frozen candidate and persist forward evidence exactly once."""
    scored = dict(
        _score_nba_scalar_candidate_research(
            market_api,
            req,
            model_identity=model_identity,
            trusted_context_loader=trusted_context_loader,
        )
    )
    scored["probability_publishable"] = False
    scored["governed_publishable"] = False
    scored["rank_eligible"] = False
    scored["can_execute"] = False

    requested_id = str(getattr(req, "source_snapshot_id", "") or "").strip()
    effective_id = str(scored.get("effective_source_snapshot_id") or "").strip()
    source_snapshot_id = effective_id or requested_id
    if not source_snapshot_id:
        return _hold(
            scored,
            traversal_status="NOT_ATTEMPTED_SOURCE_SNAPSHOT_REQUIRED",
            forward_status="HELD_SOURCE_SNAPSHOT_REQUIRED",
        )

    db = market_api.prod.get_client()
    try:
        snapshot = _snapshot_for_prediction(db, source_snapshot_id)
    except Exception as exc:
        return _hold(
            scored,
            traversal_status="FAILED",
            forward_status="HELD_FORWARD_SNAPSHOT_LOOKUP_FAILED",
            blockers=["NBA_SCALAR_FORWARD_SNAPSHOT_LOOKUP_FAILED"],
            error_type=type(exc).__name__,
        )

    if snapshot is None:
        return _hold(
            scored,
            traversal_status="HELD_SOURCE_SNAPSHOT_NOT_FOUND",
            forward_status="HELD_SOURCE_SNAPSHOT_NOT_FOUND",
            blockers=["NBA_SCALAR_SOURCE_SNAPSHOT_NOT_FOUND"],
        )

    if (
        snapshot.get("hydration_status") != "PASS"
        or snapshot.get("blockers") != []
        or snapshot.get("can_execute") is not False
    ):
        return _hold(
            scored,
            traversal_status="HELD_SNAPSHOT_NOT_FORWARD_ELIGIBLE",
            forward_status="HELD_SNAPSHOT_NOT_FORWARD_ELIGIBLE",
            blockers=["NBA_SCALAR_SNAPSHOT_NOT_FORWARD_ELIGIBLE"],
        )

    now = datetime.now(timezone.utc)
    stat_type = str(
        (scored.get("requested_scope") or {}).get("stat_type")
        or getattr(req, "stat_type", "")
        or snapshot.get("stat_type")
        or ""
    ).strip().upper()
    cutoff = _nba_pra_forward_cutoff(snapshot, "NBA", stat_type)
    if cutoff is not None and (now >= cutoff or datetime.now(timezone.utc) >= cutoff):
        return _hold(
            scored,
            traversal_status="HELD_INVALID_FORWARD_PACKAGE",
            forward_status="HELD_INVALID_FORWARD_PACKAGE",
            blockers=["NBA_PRA_FORWARD_PREGAME_CUTOFF"],
        )

    payload, blockers = _prediction_payload(
        sport="NBA",
        stat_type=stat_type,
        snapshot=snapshot,
        direction=str(getattr(req, "direction", "") or "").strip().upper(),
        scored=scored,
        now=now,
    )
    if payload is None:
        return _hold(
            scored,
            traversal_status="HELD_INVALID_FORWARD_PACKAGE",
            forward_status="HELD_INVALID_FORWARD_PACKAGE",
            blockers=list(blockers),
        )

    if cutoff is not None:
        lock_now = datetime.now(timezone.utc)
        model_at = _aware(payload.get("model_timestamp"))
        captured_at = _aware(snapshot.get("captured_at"))
        if (
            model_at is None
            or captured_at is None
            or not captured_at <= model_at <= lock_now < cutoff
        ):
            return _hold(
                scored,
                traversal_status="HELD_INVALID_FORWARD_PACKAGE",
                forward_status="HELD_INVALID_FORWARD_PACKAGE",
                blockers=["NBA_PRA_FORWARD_PREGAME_CUTOFF"],
            )
        payload["locked_at"] = lock_now.isoformat()

    # Research-only authority is mandatory for candidate forward rows.
    payload["probability_publishable"] = False
    try:
        _persist_prediction(db, payload)
    except Exception as exc:
        return _hold(
            scored,
            traversal_status="FAILED",
            forward_status="HELD_FORWARD_PERSISTENCE_FAILED",
            blockers=["NBA_SCALAR_FORWARD_PERSISTENCE_FAILED"],
            error_type=type(exc).__name__,
        )

    traversal = dict(scored.get("backend_traversal") or {})
    traversal["prediction_ledger_write"] = "PASS"
    scored["backend_traversal"] = traversal
    scored["forward_evidence"] = {
        "status": "CAPTURED_FORWARD",
        "prediction_id": payload["prediction_id"],
        "source_snapshot_id": source_snapshot_id,
        "direction": payload.get("direction"),
        "event_id": payload.get("event_id"),
        "player": payload.get("player"),
        "stat_type": payload.get("stat_type"),
        "line": payload.get("line"),
        "model_timestamp": payload.get("model_timestamp"),
        "locked_at": payload.get("locked_at"),
        "feature_schema_version": payload.get("feature_schema_version"),
        "model_family": payload.get("model_family"),
        "model_artifact_version": payload.get("model_artifact_version"),
        "model_artifact_checksum": payload.get("model_artifact_checksum"),
        "calibration_version": payload.get("calibration_version"),
        "evidence_source_kind": payload.get("evidence_source_kind"),
        "calibration_status": payload.get("calibration_status"),
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }
    return scored


__all__ = [
    "is_nba_scalar_candidate_request",
    "score_nba_scalar_candidate_research",
]
