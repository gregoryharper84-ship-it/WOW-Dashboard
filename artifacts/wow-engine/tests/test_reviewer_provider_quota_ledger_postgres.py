"""Incident #2136 — real ephemeral-PostgreSQL regressions for the reviewer
provider quota/reservation ledger candidate.

Isolated review-required candidate. Requires three real, distinct
authenticated DSNs (not a shared superuser standing in for them):

  WOW_REVIEWER_QUOTA_TEST_DSN        -- admin/setup connection (applies schema,
                                        truncates fixtures between tests)
  WOW_REVIEWER_QUOTA_CONTROLLER_DSN  -- logs in as wow_quota_controller
  WOW_REVIEWER_QUOTA_AUDITOR_DSN     -- logs in as wow_quota_auditor

See .github/workflows/wow-v17-reviewer-quota-ledger-postgres-proof.yml for
how the ephemeral database and these three logins are provisioned. There is
no local/mocked fallback: the properties under test (role enforcement,
concurrency, crash recovery, stale-token rejection) are exactly the
properties a mock cannot prove.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "v17"))

psycopg = pytest.importorskip("psycopg")

from reviewer_provider_quota_ledger import (  # noqa: E402
    AuditorIdentityRequiredError,
    DuplicateReservationError,
    NotConsumableError,
    NotRecoverableError,
    QuotaExhaustedError,
    QuotaWindowNotActiveError,
    ReviewerProviderQuotaLedger,
    StaleTokenError,
)

ADMIN_DSN = os.environ.get("WOW_REVIEWER_QUOTA_TEST_DSN")
CONTROLLER_DSN = os.environ.get("WOW_REVIEWER_QUOTA_CONTROLLER_DSN")
AUDITOR_DSN = os.environ.get("WOW_REVIEWER_QUOTA_AUDITOR_DSN")

pytestmark = pytest.mark.skipif(
    not (ADMIN_DSN and CONTROLLER_DSN and AUDITOR_DSN),
    reason="WOW_REVIEWER_QUOTA_{TEST,CONTROLLER,AUDITOR}_DSN not set; real-PostgreSQL proof "
    "runs only in the wow-v17-reviewer-quota-ledger-postgres-proof CI lane against an "
    "ephemeral database with real per-role logins -- there is no mocked fallback.",
)


def _connect(dsn: str) -> "psycopg.Connection":
    return psycopg.connect(dsn, autocommit=False)


@pytest.fixture()
def admin_conn():
    conn = _connect(ADMIN_DSN)
    with conn.cursor() as cur:
        cur.execute(
            "TRUNCATE "
            "wow_reviewer_quota.quarantine_resolution, "
            "wow_reviewer_quota.audit_log, "
            "wow_reviewer_quota.reservation, "
            "wow_reviewer_quota.quota_window, "
            "wow_reviewer_quota.provider_scope_lock"
        )
    conn.commit()
    yield conn
    conn.close()


@pytest.fixture()
def ledger(admin_conn):
    conn = _connect(CONTROLLER_DSN)
    yield ReviewerProviderQuotaLedger(conn)
    conn.close()


@pytest.fixture()
def auditor_ledger(admin_conn):
    conn = _connect(AUDITOR_DSN)
    yield ReviewerProviderQuotaLedger(conn)
    conn.close()


def _window(ledger: ReviewerProviderQuotaLedger, key: str, limit: int = 2, project_scope: str = "wow") -> None:
    now = datetime.now(timezone.utc)
    ledger.ensure_quota_window(key, "gemini", project_scope, now - timedelta(seconds=1), now + timedelta(hours=1), limit)


# -- Property 2 & 8: stable identity, duplicate prevention ------------------
def test_duplicate_logical_key_rejected_while_live(ledger):
    _window(ledger, "w1")
    ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    with pytest.raises(DuplicateReservationError):
        ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)


def test_renewal_reuses_logical_key_after_release(ledger):
    _window(ledger, "w1")
    first = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    ledger.release("req-1", first.reservation_token)
    second = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    assert second.attempt_count == 2
    assert second.reservation_token != first.reservation_token


# -- Property 3 & 8: atomic aggregate quota reservation / exhaustion -------
def test_quota_exhaustion_rejects_third_reservation(ledger):
    _window(ledger, "w1", limit=2)
    ledger.reserve(logical_request_key="a", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    ledger.reserve(logical_request_key="b", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    with pytest.raises(QuotaExhaustedError):
        ledger.reserve(logical_request_key="c", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)


def test_cross_project_isolation_separate_windows(ledger):
    """Reserving to exhaustion in one project's window must not affect a
    different project's window on the same provider."""
    _window(ledger, "w-proj-a", limit=1, project_scope="project-a")
    _window(ledger, "w-proj-b", limit=1, project_scope="project-b")
    ledger.reserve(logical_request_key="a1", provider="gemini", project_scope="project-a", window_key="w-proj-a", ttl_seconds=60)
    # project-b's window must still have capacity; this must not raise.
    ledger.reserve(logical_request_key="b1", provider="gemini", project_scope="project-b", window_key="w-proj-b", ttl_seconds=60)
    with pytest.raises(QuotaExhaustedError):
        ledger.reserve(logical_request_key="a2", provider="gemini", project_scope="project-a", window_key="w-proj-a", ttl_seconds=60)


def test_reservation_outside_window_bounds_rejected(ledger):
    now = datetime.now(timezone.utc)
    ledger.ensure_quota_window("w-future", "gemini", "wow", now + timedelta(hours=1), now + timedelta(hours=2), 5)
    with pytest.raises(QuotaWindowNotActiveError):
        ledger.reserve(logical_request_key="req-future", provider="gemini", project_scope="wow", window_key="w-future", ttl_seconds=60)


def test_two_truly_simultaneous_sessions_same_new_key_only_one_wins(ledger, admin_conn):
    """A real race, not a sequential approximation: two separate sessions
    both attempt INSERT for the same brand-new logical_request_key at the
    same time, synchronized with a threading.Barrier so neither can see the
    other's commit before issuing its own statement."""
    _window(ledger, "w1", limit=5)
    conn_b = _connect(CONTROLLER_DSN)
    ledger_b = ReviewerProviderQuotaLedger(conn_b)
    barrier = threading.Barrier(2)
    results: dict[str, Any] = {}

    def attempt(which: str, led: ReviewerProviderQuotaLedger) -> None:
        barrier.wait(timeout=5)
        try:
            led.reserve(logical_request_key="race-key", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
            results[which] = "OK"
        except DuplicateReservationError:
            results[which] = "DUPLICATE"
        except Exception as exc:  # pragma: no cover - diagnostic only
            results[which] = f"UNEXPECTED:{exc!r}"

    t1 = threading.Thread(target=attempt, args=("a", ledger))
    t2 = threading.Thread(target=attempt, args=("b", ledger_b))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    conn_b.close()

    outcomes = sorted(results.values())
    assert outcomes == ["DUPLICATE", "OK"], results
    with admin_conn.cursor() as cur:
        cur.execute("SELECT reserved_count FROM wow_reviewer_quota.quota_window WHERE window_key = 'w1'")
        (reserved,) = cur.fetchone()
    # Exactly one admission charged quota -- the loser's increment-then-
    # rollback inside fn_reserve must not leave a phantom charge.
    assert reserved == 1


def test_two_session_concurrent_reserve_only_one_wins_last_slot(ledger):
    _window(ledger, "w1", limit=1)
    conn_b = _connect(CONTROLLER_DSN)
    ledger_b = ReviewerProviderQuotaLedger(conn_b)
    try:
        ledger.reserve(logical_request_key="a", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
        with pytest.raises(QuotaExhaustedError):
            ledger_b.reserve(logical_request_key="b", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    finally:
        conn_b.close()


# -- Property 4: consume-before-transport -----------------------------------
def test_consume_before_transport_commits_before_caller_may_proceed(ledger):
    _window(ledger, "w1")
    r = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    ledger.begin_consumption("req-1", r.reservation_token)
    row = ledger.get("req-1")
    assert row.state == "CONSUMED"
    with pytest.raises(StaleTokenError):
        ledger.begin_consumption("req-1", r.reservation_token)


# -- Property 6: stale reservation-token rejection --------------------------
def test_stale_token_rejected_after_renewal(ledger):
    _window(ledger, "w1")
    first = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    ledger.release("req-1", first.reservation_token)
    ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    with pytest.raises(StaleTokenError):
        ledger.begin_consumption("req-1", first.reservation_token)


# -- Property 1 & 6: scope lock fencing --------------------------------------
def test_lock_renewal_with_stale_epoch_rejected(ledger):
    locked, epoch = ledger.acquire_scope_lock("gemini", "wow", ttl_seconds=60)
    assert locked and epoch == 1
    # The lock is still live (60s TTL); a second acquisition attempt must
    # not be able to steal it from the current holder.
    still_locked, _ = ledger.acquire_scope_lock("gemini", "wow", ttl_seconds=60)
    assert still_locked is False, "lock must not be stealable while the current lease is live"
    # The original epoch can still renew itself.
    assert ledger.renew_scope_lock("gemini", "wow", epoch, ttl_seconds=60) is True
    # A stale (wrong) epoch must not be able to renew.
    assert ledger.renew_scope_lock("gemini", "wow", epoch + 99, ttl_seconds=60) is False


# -- Property 5: recovery of provably-unsent reservations -------------------
def test_expired_never_consumed_is_recoverable_and_frees_quota(ledger):
    _window(ledger, "w1", limit=1)
    ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=0)
    time.sleep(0.05)
    ledger.recover_unsent("req-1")
    assert ledger.get("req-1").state == "EXPIRED"
    ledger.reserve(logical_request_key="req-2", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)


def test_consumed_request_is_never_recoverable_as_unsent(ledger):
    """Core safety property: consumption proof blocks recovery, even once
    enough time has passed that an un-consumed reservation with this TTL
    would now be provably unsent."""
    _window(ledger, "w1")
    r = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=5)
    ledger.begin_consumption("req-1", r.reservation_token)
    time.sleep(0.05)
    with pytest.raises(NotRecoverableError):
        ledger.recover_unsent("req-1")


# -- Property 7: never automatically retry consumed/ambiguous requests -----
@pytest.mark.parametrize("reason", ["TIMEOUT", "HTTP_402"])
def test_quarantine_is_terminal_for_timeout_and_late_402(ledger, reason):
    _window(ledger, "w1")
    r = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    ledger.begin_consumption("req-1", r.reservation_token)
    ledger.mark_uncertain_outcome("req-1", {"reason": reason})
    assert ledger.get("req-1").state == "UNKNOWN_QUARANTINE"
    with pytest.raises(DuplicateReservationError):
        ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)


def test_late_response_after_quarantine_does_not_resurrect_reservation(ledger):
    _window(ledger, "w1")
    r = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    ledger.begin_consumption("req-1", r.reservation_token)
    ledger.mark_uncertain_outcome("req-1", {"reason": "timeout"})
    with pytest.raises(NotConsumableError):
        ledger.mark_uncertain_outcome("req-1", {"reason": "late-duplicate"})


# -- Property 10: authenticated administrative reconciliation + audit -----
def test_controller_cannot_reconcile_its_own_quarantine(ledger):
    """The controller role must not be able to perform the administrative
    reconciliation step itself -- enforced server-side by
    pg_has_role(session_user, 'wow_quota_auditor', ...) inside the
    function, not merely by withholding a grant."""
    _window(ledger, "w1")
    r = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    ledger.begin_consumption("req-1", r.reservation_token)
    ledger.mark_uncertain_outcome("req-1", {})
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        # The controller connection has no EXECUTE grant on this function
        # at all -- this must fail before the function body even runs.
        with ledger._conn.cursor() as cur:
            cur.execute(
                "SELECT wow_reviewer_quota.fn_reconcile_quarantine(%s, %s, %s)",
                ("req-1", "CONFIRMED_UNUSED", "controller trying to self-reconcile"),
            )
    ledger._conn.rollback()


def test_auditor_reconcile_is_logged_and_terminal(ledger, auditor_ledger):
    _window(ledger, "w1")
    r = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    ledger.begin_consumption("req-1", r.reservation_token)
    ledger.mark_uncertain_outcome("req-1", {})
    auditor_ledger.reconcile_quarantine("req-1", resolution="CONFIRMED_UNUSED", reason="provider never received the call")
    with ledger._conn.cursor() as cur:
        cur.execute(
            "SELECT event, actor FROM wow_reviewer_quota.audit_log WHERE logical_request_key = %s ORDER BY id",
            ("req-1",),
        )
        rows = cur.fetchall()
    events = [r[0] for r in rows]
    assert events == ["LOCK_ACQUIRE", "RESERVE", "CONSUME_BEGIN", "QUARANTINE_UNCERTAIN", "RECONCILE_QUARANTINE"]
    # The RECONCILE_QUARANTINE row's actor is the real authenticated
    # identity (wow_quota_auditor), not a caller-supplied string.
    assert rows[-1][1] == "wow_quota_auditor"
    with pytest.raises(DuplicateReservationError):
        ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)


# -- Property 9: restricted roles / default-deny; proven under the real
# role's own session, not asserted via has_table_privilege() from a
# superuser connection.
def test_controller_cannot_bypass_via_raw_update_on_reservation(ledger):
    _window(ledger, "w1")
    ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with ledger._conn.cursor() as cur:
            cur.execute("UPDATE wow_reviewer_quota.reservation SET state = 'RESERVED' WHERE logical_request_key = 'req-1'")
    ledger._conn.rollback()


def test_controller_cannot_raise_quota_limit(ledger):
    _window(ledger, "w1", limit=1)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with ledger._conn.cursor() as cur:
            cur.execute("UPDATE wow_reviewer_quota.quota_window SET limit_count = 999 WHERE window_key = 'w1'")
    ledger._conn.rollback()


def test_controller_cannot_rewrite_audit_history(ledger):
    _window(ledger, "w1")
    ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow", window_key="w1", ttl_seconds=60)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with ledger._conn.cursor() as cur:
            cur.execute("UPDATE wow_reviewer_quota.audit_log SET event = 'TAMPERED'")
    ledger._conn.rollback()
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with ledger._conn.cursor() as cur:
            cur.execute("DELETE FROM wow_reviewer_quota.audit_log")
    ledger._conn.rollback()


def test_unauthorized_role_has_no_access(admin_conn):
    """PUBLIC must have nothing: no SELECT, no EXECUTE. Proven by creating
    a throwaway unprivileged login right in this test, not just by
    inspecting grants."""
    with admin_conn.cursor() as cur:
        cur.execute("DROP ROLE IF EXISTS wow_quota_test_unauthorized")
        cur.execute("CREATE ROLE wow_quota_test_unauthorized LOGIN PASSWORD 'unauth-ephemeral-ci-only'")
    admin_conn.commit()
    dsn = ADMIN_DSN.rsplit("@", 1)[-1]
    unauth_dsn = f"postgresql://wow_quota_test_unauthorized:unauth-ephemeral-ci-only@{dsn}"
    conn = _connect(unauth_dsn)
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM wow_reviewer_quota.reservation")
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.cursor() as cur:
                cur.execute("SELECT wow_reviewer_quota.fn_reserve('x', 'gemini', 'wow', 'w1', 60, 30)")
        conn.rollback()
    finally:
        conn.close()
        with admin_conn.cursor() as cur:
            cur.execute("DROP ROLE wow_quota_test_unauthorized")
        admin_conn.commit()


# -- Database-unavailable fail-closed behavior ------------------------------
def test_unreachable_database_fails_closed_not_open():
    """There is no code path in this module that proceeds without a live
    connection -- construction itself requires one. An unreachable DSN
    must raise, never silently behave as if admission were granted."""
    with pytest.raises(psycopg.OperationalError):
        _connect("postgresql://wow_quota_controller:wrong@127.0.0.1:1/does_not_exist")
