"""Select the latest authoritative pregame snapshot for each prop thesis.

``score_prop`` rebinds a requested snapshot to the unique latest exact-identity
observation before event start. Forward collectors must request that same
snapshot. An older PASS row is not a fallback when the latest observation is
blocked, and a tied latest capture time is not scored.

can_execute=false. This module does not score, publish, or settle.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Callable


def normalized_finite_line(value: Any) -> str | None:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not parsed.is_finite():
        return None
    return format(parsed.normalize(), "f")


def thesis_key(row: dict[str, Any]) -> tuple[str, str, str, str] | None:
    event_id = str(row.get("event_id") or "").strip()
    player = " ".join(str(row.get("player") or "").split()).casefold()
    stat_type = str(row.get("stat_type") or "").strip().upper()
    line = normalized_finite_line(row.get("line"))
    if not event_id or not player or not stat_type or line is None:
        return None
    return event_id, player, stat_type, line


def select_latest_pregame_snapshots(
    rows: list[dict[str, Any]],
    *,
    limit: int,
    now: datetime,
    aware: Callable[[Any], datetime | None],
    key_fn: Callable[[dict[str, Any]], tuple[str, str, str, str] | None] = thesis_key,
) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str, str], list[tuple[datetime, dict[str, Any]]]] = {}
    order: list[tuple[str, str, str, str]] = []
    for raw in rows:
        row = dict(raw)
        key = key_fn(row)
        captured = aware(row.get("captured_at"))
        event_start = aware(row.get("event_start_time"))
        if key is None or captured is None or event_start is None:
            continue
        if captured >= event_start or event_start <= now:
            continue
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append((captured, row))

    selected: list[dict[str, Any]] = []
    for key in order:
        observations = grouped[key]
        latest_at = max(captured for captured, _row in observations)
        latest = [row for captured, row in observations if captured == latest_at]
        if len(latest) != 1:
            continue
        row = latest[0]
        if row.get("blockers") or not row.get("source_snapshot_id"):
            continue
        selected.append(row)
        if len(selected) >= limit:
            break
    return selected
