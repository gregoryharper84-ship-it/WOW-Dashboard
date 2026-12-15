"""Pure per-route settlement counters for forward prop evidence (#487).

Reporting only: no probability, calibration, certification or promotion input.
Every independent thesis lands in exactly one bucket so that
``forward_settled_n + unresolved_n + settlement_error_n == forward_prediction_n``.

* settled: a complete, non-void outcome row exists for a prediction of the thesis.
* settlement_error_n: only malformed/incomplete outcome rows exist (outcome row
  without actual_stat or settlement_timestamp). Never counted as settled.
* unresolved_n: no outcome row yet, or only void outcome rows.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping


def classify_outcome_rows(rows: Iterable[Mapping[str, Any]]) -> tuple[set[str], set[str], set[str]]:
    """Return (settled, void, incomplete) prediction-id sets from outcome rows."""
    settled: set[str] = set()
    void: set[str] = set()
    incomplete: set[str] = set()
    for row in rows:
        prediction_id = row.get("prediction_id")
        if not prediction_id:
            continue
        prediction_id = str(prediction_id)
        if row.get("void") is True:
            void.add(prediction_id)
        elif row.get("actual_stat") is None or row.get("settlement_timestamp") is None:
            incomplete.add(prediction_id)
        else:
            settled.add(prediction_id)
    return settled, void, incomplete


def thesis_counters(
    predictions: Iterable[Mapping[str, Any]],
    key_fn: Callable[[Mapping[str, Any]], Any],
    settled_ids: set[str],
    incomplete_ids: set[str],
) -> dict[str, int]:
    """Exact-once thesis reconciliation; duplicates are reported, not counted."""
    thesis_ids: dict[Any, set[str]] = {}
    keyed_predictions = 0
    for row in predictions:
        key = key_fn(row)
        if key is None:
            continue
        keyed_predictions += 1
        thesis_ids.setdefault(key, set()).add(str(row.get("prediction_id")))
    settled = errors = 0
    for ids in thesis_ids.values():
        if ids & settled_ids:
            settled += 1
        elif ids & incomplete_ids:
            errors += 1
    total = len(thesis_ids)
    return {
        "forward_prediction_n": total,
        "forward_settled_n": settled,
        "forward_unsettled_n": total - settled,
        "unresolved_n": total - settled - errors,
        "settlement_error_n": errors,
        "duplicate_independent_thesis_n": max(0, keyed_predictions - total),
    }
