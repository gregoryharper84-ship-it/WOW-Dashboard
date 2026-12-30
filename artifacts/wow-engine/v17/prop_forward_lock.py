"""Lock a forward prop row at the moment it is saved, after it is scored.

A collector run can score for many minutes, so its start time is never a
prediction's lock. A row is written only when ``captured_at <= model_timestamp
<= locked_at < event_start_time`` holds on the clock read here.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import NAMESPACE_URL, uuid5

from v17.prop_evidence_chronology import (
    CAPTURE_UNPROVEN,
    SCORED_BEFORE_CAPTURE,
    _aware,
    lock_order_blocker,
    quarantine_reasons,
)


def lock_clock() -> datetime:
    return datetime.now(timezone.utc)


def stamp_lock(payload: dict[str, Any], snapshot: Mapping[str, Any]) -> str | None:
    """Set ``locked_at`` to the current time; return a reason when the row must hold."""
    payload["locked_at"] = lock_clock().isoformat()
    reason = lock_order_blocker({**payload, "event_start_time": snapshot.get("event_start_time")})
    if reason is not None:
        return reason
    captured_at = _aware(snapshot.get("captured_at"))
    if captured_at is None:
        return CAPTURE_UNPROVEN
    if captured_at > _aware(payload["model_timestamp"]):
        return SCORED_BEFORE_CAPTURE
    return None


def rescored_id(prediction_id: str) -> str:
    """The one other id a forward row may have: a new score for a quarantined row."""
    return str(uuid5(NAMESPACE_URL, f"wow-v17-forward-rescore:{prediction_id}"))


def avoid_quarantined_id(db: Any, payload: dict[str, Any]) -> None:
    """Keep a quarantined row from swallowing this new pregame score.

    Forward ids are deterministic and saved with duplicates ignored. If the row
    already under this id broke the chronology rule, it stays as written and the
    new score gets its own deterministic id, so repeat runs still write once.
    """
    prediction_id = str(payload["prediction_id"])
    stored = (
        db.table("wow_predictions")
        .select("prediction_id,source_snapshot_id,event_start_time,model_timestamp,locked_at")
        .eq("prediction_id", prediction_id).limit(1).execute().data or []
    )
    if quarantine_reasons(db, stored):
        payload["prediction_id"] = rescored_id(prediction_id)


__all__ = ["avoid_quarantined_id", "lock_clock", "rescored_id", "stamp_lock"]
