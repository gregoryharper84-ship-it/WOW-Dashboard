"""Accounting invariants for the reviewer provider quota ledger (read-only).

These assertions read the migration files instead of a live database, so they
run in every lane rather than only in the ephemeral-PostgreSQL proof. They pin
the two-counter contract from 2026-12-04, whose violation is invisible in any
single call: ``reserved_count`` is what is *outstanding*, ``consumed_count`` is
what has been *spent*, and admission must judge their sum. The bug this guards
against charged every reserve -- including in-place renewals -- and never
returned the unit on consumption, so a window looked fully spent while nothing
was in flight.

The newest migration to define a function wins here, exactly as applying them
in filename order with ``psql -f`` does.
"""
from __future__ import annotations

import re
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


def _latest_body(function: str) -> tuple[str, str]:
    """Return (migration filename, body) of the last definition of ``function``."""
    found: tuple[str, str] | None = None
    for path in sorted(MIGRATIONS.glob("*.sql")):
        text = path.read_text()
        marker = f"FUNCTION wow_reviewer_quota.{function}("
        if marker not in text:
            continue
        start = text.index(marker)
        end = text.index("$$;", start)
        found = (path.name, text[start:end])
    assert found is not None, f"no migration defines {function}"
    return found


def test_admission_counts_spend_plus_outstanding_reservations():
    name, body = _latest_body("fn_reserve")
    normalised = " ".join(body.split())
    assert "reserved_count + consumed_count < limit_count" in normalised, (
        f"{name}: fn_reserve must admit only while outstanding + spent is under "
        "the window limit; a consumed unit is never refunded and must still count"
    )
    assert "AND reserved_count < limit_count" not in normalised, (
        f"{name}: admission is back to counting charges alone, which double-counts "
        "spend as outstanding and makes the two counters mean the same thing"
    )


def test_consumption_moves_the_unit_from_outstanding_to_spent():
    name, body = _latest_body("fn_begin_consumption")
    normalised = " ".join(body.split())
    assert re.search(
        r"SET consumed_count = consumed_count \+ 1, reserved_count = reserved_count - 1",
        normalised,
    ), (
        f"{name}: the spend and the outstanding release must happen in one "
        "statement, or a crash between them leaves the window miscounted"
    )
    assert "RETURNING true INTO v_consumed" in normalised, (
        f"{name}: a reservation UPDATE that matched no row (stale token, or expiry "
        "between the clock read and the write) must not bill a consumption"
    )


def test_completion_and_usage_never_move_the_slot_counters():
    for function in ("fn_mark_completed", "fn_complete_with_usage"):
        name, body = _latest_body(function)
        normalised = " ".join(body.split())
        assert "reserved_count" not in normalised, f"{name}: {function} must not touch reserved_count"
        assert "consumed_count" not in normalised, f"{name}: {function} must not touch consumed_count"


def test_existing_windows_are_reconciled_to_outstanding_reservations():
    name, body = _latest_body("fn_reserve")  # any file from the 20261204 fix onward
    assert name >= "20261204", f"current definition is {name}, older than the accounting fix"
    migration = (MIGRATIONS / name).read_text()
    assert re.search(
        r"UPDATE wow_reviewer_quota\.quota_window w\s+SET reserved_count = COALESCE\(\(",
        migration,
    ), (
        f"{name}: windows that already exist must be reconciled to the number of "
        "RESERVED rows, or the new gate double-counts their legacy charges"
    )
    assert "r.state = 'RESERVED'" in migration
