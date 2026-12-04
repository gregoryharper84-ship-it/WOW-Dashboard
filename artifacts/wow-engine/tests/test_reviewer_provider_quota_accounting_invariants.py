"""Accounting invariants for the reviewer provider quota ledger (read-only).

These assertions read the migration files instead of a live database, so they
run in every lane rather than only in the ephemeral-PostgreSQL proof. They pin
the two-counter contract from 2026-12-04, whose violation is invisible in any
single call: ``reserved_count`` is what is *outstanding*, ``consumed_count`` is
what has been *spent*, and admission must judge their sum. The bug this guards
against charged every reserve -- including in-place renewals -- and never
returned the unit on consumption, so a window looked fully spent while nothing
was in flight.

Each assertion names the behaviour a revert would change, and tolerates
whitespace, column order and operand order, so reformatting a function does not
fail it. Behaviour that needs a live row -- a stale token that matches no
reservation, an expired reservation, a crash between statements -- stays in the
PostgreSQL suites.

The newest migration to define a function wins here, exactly as applying them
in filename order with ``psql -f`` does.
"""
from __future__ import annotations

import re
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"

ADMITS_BELOW_LIMIT = re.compile(
    r"\b(?:reserved_count\s*\+\s*consumed_count|consumed_count\s*\+\s*reserved_count)"
    r"\s*<\s*limit_count\b"
)
ADMITS_ON_CHARGES_ALONE = re.compile(r"\breserved_count\s*<\s*limit_count\b")
SPENT_INCREMENT = re.compile(
    r"\bconsumed_count\s*=\s*(?:consumed_count\s*\+\s*1|1\s*\+\s*consumed_count)\b"
)
OUTSTANDING_RELEASE = re.compile(r"\breserved_count\s*=\s*reserved_count\s*-\s*1\b")
RECONCILES_RESERVED = re.compile(r"\bSET\s+reserved_count\s*=\s*COALESCE\(")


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


def _statements(sql: str) -> list[str]:
    """Split SQL into statements, each with its whitespace collapsed."""
    return [" ".join(part.split()) for part in sql.split(";")]


def test_admission_judges_outstanding_plus_spent():
    name, body = _latest_body("fn_reserve")
    sql = " ".join(body.split())
    assert ADMITS_BELOW_LIMIT.search(sql), (
        f"{name}: fn_reserve must admit only while outstanding + spent is under the "
        "window limit; a consumed unit is never refunded and must still count"
    )
    # Strip the correct sum first: untrimmed, its second operand also reads as a
    # bare ``reserved_count < limit_count``.
    assert not ADMITS_ON_CHARGES_ALONE.search(ADMITS_BELOW_LIMIT.sub(" ", sql)), (
        f"{name}: admission is back to counting charges alone, which counts spend as "
        "outstanding and makes the two counters mean the same thing"
    )


def test_consumption_moves_the_unit_from_outstanding_to_spent():
    name, body = _latest_body("fn_begin_consumption")
    assert any(
        SPENT_INCREMENT.search(statement) and OUTSTANDING_RELEASE.search(statement)
        for statement in _statements(body)
    ), (
        f"{name}: one statement must record the spend and release the outstanding "
        "unit; split across statements a crash between them leaves the window "
        "miscounted, and without the release a completed call keeps its reserve"
    )


def test_completion_and_usage_never_move_the_slot_counters():
    for function in ("fn_mark_completed", "fn_complete_with_usage"):
        name, body = _latest_body(function)
        sql = " ".join(body.split())
        for counter in ("reserved_count", "consumed_count"):
            assert counter not in sql, (
                f"{name}: {function} must not touch {counter}; consumption already "
                "moved the unit, so completing must not shift it again"
            )


def test_existing_windows_are_reconciled_to_outstanding_reservations():
    for path in sorted(MIGRATIONS.glob("*.sql")):
        for statement in _statements(path.read_text()):
            if RECONCILES_RESERVED.search(statement) and "RESERVED" in statement:
                return
    raise AssertionError(
        "no migration reconciles existing quota_window.reserved_count to the "
        "reservations it actually holds; windows charged under the old accounting "
        "are then double-counted by the new gate"
    )
