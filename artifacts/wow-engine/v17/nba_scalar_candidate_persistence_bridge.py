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
from v17.prop_universal_forward_evidence import _persist_prediction, _prediction_payload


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

    traversal = dict(scored.get("backend_traversal") or {})
    source_snapshot_id = str(getattr(req, "source_snapshot_id", "") or "").strip()
    if not source_snapshot_id:
        traversal["prediction_ledger_write"] = "NOT_ATTEMPTED_SOURCE_SNAPSHOT_REQUIRED"
        scored["backend_traversal"] = traversal
        scored.setdefault("forward_evidence", {})
        scored["forward_evidence"].update(
            {
                "status": "HELD_SOURCE_SNAPSHOT_REQUIRED",
                "probability_publishable": False,
                "rank_eligible": False,
                "can_execute": False,
            }
        )
        return scored

    db = market_api.prod.get_client()
    try:
        snapshot = _snapshot_for_prediction(db, source_snapshot_id)
    except Exception as exc:
        traversal["prediction_ledger_write"] = "FAILED"
        scored["backend_traversal"] = traversal
        scored["forward_evidence"] = {
            "status": "HELD_FORWARD_SNAPSHOT_LOOKUP_FAILED",
            "error_type": type(exc).__name__,
            "blockers": ["NBA_SCALAR_FORWARD_SNAPSHOT_LOOKUP_FAILED"],
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        }
        return scored

    if snapshot is None:
        traversal["prediction_ledger_write"] = "HELD_SOURCE_SNAPSHOT_NOT_FOUND"
        scored["backend_traversal"] = traversal
        scored["forward_evidence"] = {
            "status": "HELD_SOURCE_SNAPSHOT_NOT_FOUND",
            "blockers": ["NBA_SCALAR_SOURCE_SNAPSHOT_NOT_FOUND"],
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        }
        return scored

    if (
        snapshot.get("hydration_status") != "PASS"
        or snapshot.get("blockers") != []
        or snapshot.get("can_execute") is not False
    ):
        traversal["prediction_ledger_write"] = "HELD_SNAPSHOT_NOT_FORWARD_ELIGIBLE"
        scored["backend_traversal"] = traversal
        scored["forward_evidence"] = {
            "status": "HELD_SNAPSHOT_NOT_FORWARD_ELIGIBLE",
            "blockers": ["NBA_SCALAR_SNAPSHOT_NOT_FORWARD_ELIGIBLE"],
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        }
        return scored

    now = datetime.now(timezone.utc)
    payload, blockers = _prediction_payload(
        sport="NBA",
        stat_type=str(getattr(req, "stat_type", "") or snapshot.get("stat_type") or ""),
        snapshot=snapshot,
        direction=str(getattr(req, "direction", "") or "").strip().upper(),
        scored=scored,
        now=now,
    )
    if payload is None:
        traversal["prediction_ledger_write"] = "HELD_INVALID_FORWARD_PACKAGE"
        scored["backend_traversal"] = traversal
        scored["forward_evidence"] = {
            "status": "HELD_INVALID_FORWARD_PACKAGE",
            "blockers": list(blockers),
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        }
        return scored

    # Research-only authority is mandatory for candidate forward rows.
    payload["probability_publishable"] = False
    try:
        _persist_prediction(db, payload)
    except Exception as exc:
        traversal["prediction_ledger_write"] = "FAILED"
        scored["backend_traversal"] = traversal
        scored["forward_evidence"] = {
            "status": "HELD_FORWARD_PERSISTENCE_FAILED",
            "error_type": type(exc).__name__,
            "blockers": ["NBA_SCALAR_FORWARD_PERSISTENCE_FAILED"],
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        }
        return scored

    traversal["prediction_ledger_write"] = "PASS"
    scored["backend_traversal"] = traversal
    scored["forward_evidence"] = {
        "status": "CAPTURED_FORWARD",
        "prediction_id": payload["prediction_id"],
        "source_snapshot_id": source_snapshot_id,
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
