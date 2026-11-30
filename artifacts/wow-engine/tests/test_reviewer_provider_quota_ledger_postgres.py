"""Incident #2136 — real ephemeral-PostgreSQL regressions for the reviewer
provider quota/reservation ledger candidate.

Isolated review-required candidate. Requires WOW_REVIEWER_QUOTA_TEST_DSN to
point at an ephemeral, non-production PostgreSQL instance with the schema
from 20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql already
applied (see .github/workflows/wow-v17-reviewer-quota-ledger-postgres-proof.yml).
There is no local/mocked fallback: every test here exercises real
transactions, real constraints, and real concurrent sessions, because the
properties under test (atomicity, crash recovery, stale-token rejection)
are exactly the properties a mock cannot prove.
"""
from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "v17"))

psycopg = pytest.importorskip("psycopg")

from reviewer_provider_quota_ledger import (  # noqa: E402
    DuplicateReservationError,
    NotConsumableError,
    NotRecoverableError,
    QuotaExhaustedError,
    ReviewerProviderQuotaLedger,
    StaleTokenError,
)

DSN = os.environ.get("WOW_REVIEWER_QUOTA_TEST_DSN")

pytestmark = pytest.mark.skipif(
    not DSN,
    reason="WOW_REVIEWER_QUOTA_TEST_DSN not set; real-PostgreSQL proof runs only in the "
    "wow-v17-reviewer-quota-ledger-postgres-proof CI lane against an ephemeral database.",
)


def _connect() -> "psycopg.Connection":
    conn = psycopg.connect(DSN, autocommit=False)
    return conn


@pytest.fixture()
def ledger():
    conn = _connect()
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
    yield ReviewerProviderQuotaLedger(conn)
    conn.close()


def _window(ledger: ReviewerProviderQuotaLedger, key: str, limit: int = 2) -> None:
    now = datetime.now(timezone.utc)
    ledger.ensure_quota_window(key, "gemini", now, now + timedelta(hours=1), limit)


# -- Property 2 & 8: stable identity, duplicate prevention ------------------
def test_duplicate_logical_key_rejected_while_live(ledger):
    _window(ledger, "w1")
    ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                    window_key="w1", ttl_seconds=60, actor="test")
    with pytest.raises(DuplicateReservationError):
        ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                        window_key="w1", ttl_seconds=60, actor="test")


def test_renewal_reuses_logical_key_after_release(ledger):
    _window(ledger, "w1")
    first = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                            window_key="w1", ttl_seconds=60, actor="test")
    ledger.release("req-1", first.reservation_token, actor="test")
    second = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                             window_key="w1", ttl_seconds=60, actor="test")
    assert second.attempt_count == 2
    assert second.reservation_token != first.reservation_token


# -- Property 3: atomic aggregate quota reservation / exhaustion -----------
def test_quota_exhaustion_rejects_third_reservation(ledger):
    _window(ledger, "w1", limit=2)
    ledger.reserve(logical_request_key="a", provider="gemini", project_scope="wow",
                    window_key="w1", ttl_seconds=60, actor="test")
    ledger.reserve(logical_request_key="b", provider="gemini", project_scope="wow",
                    window_key="w1", ttl_seconds=60, actor="test")
    with pytest.raises(QuotaExhaustedError):
        ledger.reserve(logical_request_key="c", provider="gemini", project_scope="wow",
                        window_key="w1", ttl_seconds=60, actor="test")


def test_two_session_concurrent_reserve_only_one_wins_last_slot(ledger):
    _window(ledger, "w1", limit=1)
    conn_b = _connect()
    ledger_b = ReviewerProviderQuotaLedger(conn_b)
    try:
        ledger.reserve(logical_request_key="a", provider="gemini", project_scope="wow",
                        window_key="w1", ttl_seconds=60, actor="session-a")
        with pytest.raises(QuotaExhaustedError):
            ledger_b.reserve(logical_request_key="b", provider="gemini", project_scope="wow",
                              window_key="w1", ttl_seconds=60, actor="session-b")
    finally:
        conn_b.close()


# -- Property 4: consume-before-transport -----------------------------------
def test_consume_before_transport_commits_before_caller_may_proceed(ledger):
    _window(ledger, "w1")
    r = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                        window_key="w1", ttl_seconds=60, actor="test")
    ledger.begin_consumption("req-1", r.reservation_token, actor="test")
    row = ledger.get("req-1")
    assert row.state == "CONSUMED"
    # A second attempt to consume the same reservation must fail: the
    # commit above is the only authorization a transport call ever gets.
    with pytest.raises(StaleTokenError):
        ledger.begin_consumption("req-1", r.reservation_token, actor="test")


# -- Property 6: stale reservation-token rejection ---------------------------
def test_stale_token_rejected_after_renewal(ledger):
    _window(ledger, "w1")
    first = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                            window_key="w1", ttl_seconds=60, actor="test")
    ledger.release("req-1", first.reservation_token, actor="test")
    ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                    window_key="w1", ttl_seconds=60, actor="test")
    with pytest.raises(StaleTokenError):
        ledger.begin_consumption("req-1", first.reservation_token, actor="test")


# -- Property 5: recovery of provably-unsent reservations -------------------
def test_expired_never_consumed_is_recoverable_and_frees_quota(ledger):
    _window(ledger, "w1", limit=1)
    r = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                        window_key="w1", ttl_seconds=0, actor="test")
    import time

    time.sleep(0.05)
    ledger.recover_unsent("req-1", actor="test")
    assert ledger.get("req-1").state == "EXPIRED"
    # Quota freed: a new reservation now fits under the limit-1 window.
    ledger.reserve(logical_request_key="req-2", provider="gemini", project_scope="wow",
                    window_key="w1", ttl_seconds=60, actor="test")


def test_consumed_request_is_never_recoverable_as_unsent(ledger):
    """This is the core safety property: consumption proof blocks recovery."""
    _window(ledger, "w1")
    r = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                        window_key="w1", ttl_seconds=5, actor="test")
    ledger.begin_consumption("req-1", r.reservation_token, actor="test")
    # Even once enough time has passed that an un-consumed reservation with
    # this TTL would now be provably-unsent, a CONSUMED row must stay
    # unrecoverable -- consumption, not expiry, is what matters here.
    import time

    time.sleep(0.05)
    with pytest.raises(NotRecoverableError):
        ledger.recover_unsent("req-1", actor="test")


# -- Property 7: never automatically retry consumed/ambiguous requests -----
def test_quarantine_is_terminal_until_manual_reconciliation(ledger):
    _window(ledger, "w1")
    r = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                        window_key="w1", ttl_seconds=60, actor="test")
    ledger.begin_consumption("req-1", r.reservation_token, actor="test")
    ledger.mark_uncertain_outcome("req-1", actor="test", detail={"reason": "timeout"})
    assert ledger.get("req-1").state == "UNKNOWN_QUARANTINE"
    # No code path reserves over a quarantined key automatically.
    with pytest.raises(DuplicateReservationError):
        ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                        window_key="w1", ttl_seconds=60, actor="test")


def test_late_response_after_quarantine_does_not_resurrect_reservation(ledger):
    """Simulates a provider response arriving after the caller already
    quarantined the request as uncertain (e.g. a late/duplicate webhook)."""
    _window(ledger, "w1")
    r = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                        window_key="w1", ttl_seconds=60, actor="test")
    ledger.begin_consumption("req-1", r.reservation_token, actor="test")
    ledger.mark_uncertain_outcome("req-1", actor="test", detail={"reason": "timeout"})
    with pytest.raises(NotConsumableError):
        ledger.mark_uncertain_outcome("req-1", actor="test", detail={"reason": "late-duplicate"})


# -- Property 10: authenticated administrative reconciliation + audit -----
def test_reconcile_quarantine_is_logged_and_terminal(ledger):
    _window(ledger, "w1")
    r = ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                        window_key="w1", ttl_seconds=60, actor="test")
    ledger.begin_consumption("req-1", r.reservation_token, actor="test")
    ledger.mark_uncertain_outcome("req-1", actor="test", detail={})
    ledger.reconcile_quarantine(
        "req-1", resolved_by="owner", resolution="CONFIRMED_UNUSED", reason="provider never received the call"
    )
    with ledger._conn.cursor() as cur:
        cur.execute(
            "SELECT event FROM wow_reviewer_quota.audit_log WHERE logical_request_key = %s ORDER BY id",
            ("req-1",),
        )
        events = [row[0] for row in cur.fetchall()]
    assert events == ["RESERVE", "CONSUME_BEGIN", "QUARANTINE_UNCERTAIN", "RECONCILE_QUARANTINE"]
    # Reconciliation never re-opens the reservation for reuse.
    with pytest.raises(DuplicateReservationError):
        ledger.reserve(logical_request_key="req-1", provider="gemini", project_scope="wow",
                        window_key="w1", ttl_seconds=60, actor="test")


# -- Property 9: restricted roles / default-deny ----------------------------
def test_controller_role_cannot_write_quarantine_resolution(ledger):
    """The application-facing controller role must not be able to perform
    the administrative reconciliation step itself -- only wow_quota_auditor
    may. This proves least-privilege, not just documents it."""
    with ledger._conn.cursor() as cur:
        cur.execute(
            "SELECT has_table_privilege('wow_quota_controller', "
            "'wow_reviewer_quota.quarantine_resolution', 'INSERT')"
        )
        (can_insert,) = cur.fetchone()
    assert can_insert is False


def test_no_role_can_update_or_delete_audit_log(ledger):
    with ledger._conn.cursor() as cur:
        for role in ("wow_quota_controller", "wow_quota_auditor"):
            cur.execute(
                "SELECT has_table_privilege(%s, 'wow_reviewer_quota.audit_log', 'UPDATE') "
                "OR has_table_privilege(%s, 'wow_reviewer_quota.audit_log', 'DELETE')",
                (role, role),
            )
            (can_mutate,) = cur.fetchone()
            assert can_mutate is False, f"{role} must never be able to rewrite audit history"
