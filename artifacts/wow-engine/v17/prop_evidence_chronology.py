"""One chronology rule for every reader of forward prop evidence.

A forecast is pregame evidence only when ``captured_at <= model_timestamp <=
locked_at < event_start_time``. Rows that break the rule stay stored exactly as
written and are left out when read, with a typed reason. Nothing here edits,
deletes or re-dates a row.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

CHRONOLOGY_UNPROVEN = "CHRONOLOGY_UNPROVEN"
CAPTURE_UNPROVEN = "EVIDENCE_CAPTURE_TIME_UNPROVEN"
SCORED_BEFORE_CAPTURE = "MODEL_SCORED_BEFORE_EVIDENCE_CAPTURE"
SCORED_AFTER_LOCK = "MODEL_SCORED_AFTER_LOCK"
LOCK_NOT_PREGAME = "LOCK_NOT_PREGAME"

# Keeps each ``in.(...)`` filter well under the Supabase edge URI limit.
SNAPSHOT_CHUNK_SIZE = 150


def _aware(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.astimezone(timezone.utc) if parsed.utcoffset() is not None else None


def lock_order_blocker(row: Mapping[str, Any]) -> str | None:
    """Check the part of the rule that the prediction row states by itself."""
    scored = _aware(row.get("model_timestamp"))
    locked = _aware(row.get("locked_at"))
    start = _aware(row.get("event_start_time"))
    if scored is None or locked is None or start is None:
        return CHRONOLOGY_UNPROVEN
    if locked >= start:
        return LOCK_NOT_PREGAME
    if scored > locked:
        return SCORED_AFTER_LOCK
    return None


def quarantine_reasons(db: Any, rows: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """Return ``{prediction_id: reason}`` for each row that is not pregame evidence.

    Capture times are read only for rows whose own clocks are in order.
    """
    reasons: dict[str, str] = {}
    in_order: list[Mapping[str, Any]] = []
    for row in rows:
        reason = lock_order_blocker(row)
        if reason is None:
            in_order.append(row)
        else:
            reasons[str(row.get("prediction_id"))] = reason

    captured: dict[str, datetime | None] = {}
    snapshot_ids = sorted({str(row["source_snapshot_id"]) for row in in_order if row.get("source_snapshot_id")})
    for index in range(0, len(snapshot_ids), SNAPSHOT_CHUNK_SIZE):
        result = (
            db.table("wow_prop_evidence_snapshots").select("source_snapshot_id,captured_at")
            .in_("source_snapshot_id", snapshot_ids[index:index + SNAPSHOT_CHUNK_SIZE]).execute()
        )
        for snapshot in result.data or []:
            captured[str(snapshot.get("source_snapshot_id"))] = _aware(snapshot.get("captured_at"))

    for row in in_order:
        captured_at = captured.get(str(row.get("source_snapshot_id")))
        if captured_at is None:
            reasons[str(row.get("prediction_id"))] = CAPTURE_UNPROVEN
        elif captured_at > _aware(row.get("model_timestamp")):
            reasons[str(row.get("prediction_id"))] = SCORED_BEFORE_CAPTURE
    return reasons


def pregame_evidence(db: Any, rows: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Keep the rows that meet the whole rule, including the evidence capture time."""
    rows = list(rows)
    quarantined = quarantine_reasons(db, rows)
    return [row for row in rows if str(row.get("prediction_id")) not in quarantined]


__all__ = [
    "CAPTURE_UNPROVEN",
    "CHRONOLOGY_UNPROVEN",
    "LOCK_NOT_PREGAME",
    "SCORED_AFTER_LOCK",
    "SCORED_BEFORE_CAPTURE",
    "lock_order_blocker",
    "pregame_evidence",
    "quarantine_reasons",
]
