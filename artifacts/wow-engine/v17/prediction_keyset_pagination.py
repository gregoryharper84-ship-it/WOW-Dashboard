"""Stable primary-key cursor pagination for immutable WOW prediction reads.

Uses the existing prediction_id UUID primary-key index. No schema or index
change is required. A short non-empty page is not treated as end-of-data because
PostgREST may enforce a server-side row cap lower than the requested limit.
"""
from __future__ import annotations

from typing import Any, Callable


def paginate_by_prediction_id(
    build: Callable[[], Any],
    *,
    page_size: int = 1000,
) -> list[dict[str, Any]]:
    """Read a complete prediction cohort without OFFSET scans.

    build must return a fresh filtered query for wow_predictions and must
    select prediction_id. The helper adds a strictly advancing UUID cursor,
    ascending order, and a bounded limit. It stops only on an empty page, and
    fails closed if a response omits or repeats the cursor identity.
    """
    size = int(page_size)
    if size < 1:
        raise ValueError("PREDICTION_KEYSET_PAGE_SIZE_INVALID")

    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        query = build()
        if cursor is not None:
            query = query.gt("prediction_id", cursor)
        response = query.order("prediction_id").limit(size).execute()
        batch = [dict(row) for row in (getattr(response, "data", None) or [])]
        if not batch:
            return rows

        next_cursor = cursor
        for row in batch:
            raw_identity = row.get("prediction_id")
            if raw_identity is None:
                raise ValueError("PREDICTION_KEYSET_CURSOR_MISSING")
            identity = str(raw_identity)
            if next_cursor is not None and identity <= next_cursor:
                raise ValueError("PREDICTION_KEYSET_CURSOR_STALLED")
            next_cursor = identity

        rows.extend(batch)
        cursor = next_cursor
