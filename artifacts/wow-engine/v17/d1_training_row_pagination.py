"""Stable UUID keyset pagination for the append-only V17 D1 training ledger.

The existing training_row_id UUID primary key is the cursor index. Callers must
provide a fresh, identically filtered query on every page and should bound the
cohort with its immutable candidate-created-at timestamp where applicable.
"""
from __future__ import annotations

from typing import Any, Callable


class D1TrainingRowPaginationError(ValueError):
    """Typed fail-closed pagination error with a stable machine-readable code."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def paginate_by_training_row_id(
    build: Callable[[], Any],
    *,
    page_size: int = 1000,
) -> list[dict[str, Any]]:
    """Read a complete filtered cohort without OFFSET scans.

    Stops only on an empty page, not a short page: PostgREST may enforce a
    server-side row cap below the requested limit. Missing or non-advancing
    UUID identities fail closed instead of silently truncating or repeating
    the candidate corpus.
    """
    size = int(page_size)
    if size < 1:
        raise D1TrainingRowPaginationError("D1_TRAINING_ROW_PAGE_SIZE_INVALID")

    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        query = build()
        if cursor is not None:
            query = query.gt("training_row_id", cursor)
        response = query.order("training_row_id").limit(size).execute()
        batch = [dict(row) for row in (getattr(response, "data", None) or [])]
        if not batch:
            return rows

        next_cursor = cursor
        for row in batch:
            raw_identity = row.get("training_row_id")
            if raw_identity is None:
                raise D1TrainingRowPaginationError("D1_TRAINING_ROW_CURSOR_MISSING")
            identity = str(raw_identity)
            if next_cursor is not None and identity <= next_cursor:
                raise D1TrainingRowPaginationError("D1_TRAINING_ROW_CURSOR_STALLED")
            next_cursor = identity

        rows.extend(batch)
        cursor = next_cursor
