"""Incident #2136 — real ephemeral-PostgreSQL regressions for the reviewer
provider quota/reservation ledger candidate.

Isolated review-required candidate. Requires three real, distinct
authenticated DSNs:

  WOW_REVIEWER_QUOTA_TEST_DSN        -- admin/setup connection
  WOW_REVIEWER_QUOTA_CONTROLLER_DSN  -- logs in as wow_quota_controller
  WOW_REVIEWER_QUOTA_AUDITOR_DSN     -- logs in as wow_quota_auditor

There is no local/mocked fallback. See
.github/workflows/wow-v17-reviewer-quota-ledger-postgres-proof.yml.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "v17"))

psycopg = pytest.importorskip("psycopg")

from reviewer_provider_quota_ledger import (  # noqa: E402
    CircuitOpenError,
    DuplicateReservationError,
    NotConsumableError,
    NotRecoverableError,
    QuotaExhaustedError,
    QuotaWindowNotActiveError,
    ReviewerProviderQuotaLedger,
    ScopeInFlightError,
    StaleTokenError,
    canonical_request_key,
)

ADMIN_DSN = os.environ.get("WOW_REVIEWER_QUOTA_TEST_DSN")
CONTROLLER_DSN = os.environ.get("WOW_REVIEWER_QUOTA_CONTROLLER_DSN")
AUDITOR_DSN = os.environ.get("WOW_REVIEWER_QUOTA_AUDITOR_DSN")

pytestmark = pytest.mark.skipif(
    not (ADMIN_DSN and CONTROLLER_DSN and AUDITOR_DSN),
    reason="WOW_REVIEWER_QUOTA_{TEST,CONTROLLER,AUDITOR}_DSN not set; real-PostgreSQL proof "
    "runs only in the wow-v17-reviewer-quota-ledger-postgres-proof CI lane -- no mocked fallback.",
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


def _window(auditor: ReviewerProviderQuotaLedger, key: str, limit: int = 5, project_scope: str = "wow") -> None:
    """Quota-window provisioning is an entitlement-authority action
    (hardening item A.1) -- only the auditor connection can do this."""
    now = datetime.now(timezone.utc)
    auditor.ensure_quota_window(key, "gemini", project_scope, now - timedelta(seconds=1), now + timedelta(hours=1), limit)


def _ident(**overrides: Any) -> dict[str, Any]:
    base = dict(
        repo="gregoryharper84-ship-it/WOW-Dashboard", pr="2135", head_sha="headsha-1",
        base_sha="basesha-1", diff_digest="diffdigest-1", reviewer="wow-v17-simple-security-review",
        provider="gemini", project_scope="wow", model="gemini-2.5-pro", policy="policy-v1",
        payload_digest="payloaddigest-1", entitlement="entitlement-epoch-1",
        window_key="w1", ttl_seconds=60, circuit_threshold=3,
    )
    base.update(overrides)
    return base


# -- Property 7 (hardened): canonical identity, Python/SQL parity ----------
def test_canonical_key_matches_python_mirror(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    ident = _ident()
    r = ledger.reserve(**ident)
    expected = canonical_request_key(
        repo=ident["repo"], pr=ident["pr"], head_sha=ident["head_sha"], base_sha=ident["base_sha"],
        diff_digest=ident["diff_digest"], reviewer=ident["reviewer"], provider=ident["provider"],
        project_scope=ident["project_scope"], model=ident["model"], policy=ident["policy"],
        payload_digest=ident["payload_digest"],
    )
    assert r.logical_request_key == expected


# -- Property 2 & 3 (hardened): identity survives entitlement renewal -----
def test_identity_stable_across_entitlement_renewal(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    first = ledger.reserve(**_ident(entitlement="entitlement-epoch-1"))
    ledger.release(first.logical_request_key, first.reservation_token)
    second = ledger.reserve(**_ident(entitlement="entitlement-epoch-2-RENEWED"))
    assert second.logical_request_key == first.logical_request_key
    assert second.attempt_count == 2
    assert second.reservation_token != first.reservation_token


def test_different_operation_identity_produces_different_key(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    first = ledger.reserve(**_ident(head_sha="headsha-1"))
    ledger.release(first.logical_request_key, first.reservation_token)
    second = ledger.reserve(**_ident(head_sha="headsha-DIFFERENT"))
    assert second.logical_request_key != first.logical_request_key


def test_duplicate_logical_key_rejected_while_live(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    ledger.reserve(**_ident())
    with pytest.raises(DuplicateReservationError):
        ledger.reserve(**_ident())


# -- Property 6 (hardened): one in-flight operation per provider/project --
def test_scope_in_flight_blocks_a_different_key(ledger, auditor_ledger):
    _window(auditor_ledger, "w1", limit=5)
    ledger.reserve(**_ident(head_sha="headsha-first"))
    with pytest.raises(ScopeInFlightError):
        ledger.reserve(**_ident(head_sha="headsha-second"))


def test_completing_a_reservation_frees_the_inflight_slot(ledger, auditor_ledger):
    _window(auditor_ledger, "w1", limit=5)
    first = ledger.reserve(**_ident(head_sha="headsha-first"))
    ledger.begin_consumption(first.logical_request_key, first.reservation_token)
    ledger.mark_completed(first.logical_request_key)
    # A different logical operation for the same scope must now admit --
    # COMPLETED (unlike CONSUMED) does not occupy the in-flight slot.
    second = ledger.reserve(**_ident(head_sha="headsha-second"))
    assert second.logical_request_key != first.logical_request_key


def test_consumed_but_unresolved_still_blocks_a_different_key(ledger, auditor_ledger):
    _window(auditor_ledger, "w1", limit=5)
    first = ledger.reserve(**_ident(head_sha="headsha-first"))
    ledger.begin_consumption(first.logical_request_key, first.reservation_token)
    # Still CONSUMED, outcome not yet known -- the slot must stay occupied.
    with pytest.raises(ScopeInFlightError):
        ledger.reserve(**_ident(head_sha="headsha-second"))


# -- Property 3 & 8: atomic aggregate quota reservation / exhaustion ------
def test_quota_exhaustion_rejects_reservation_past_limit(ledger, auditor_ledger):
    """Quota is a budget over completed/consumed admissions, not a count
    of concurrently in-flight operations -- only one of those can ever
    exist per scope at all (property 6), so exhaustion must be exercised
    sequentially: reserve, complete (frees the slot), repeat."""
    _window(auditor_ledger, "w1", limit=2)
    for i in range(2):
        r = ledger.reserve(**_ident(head_sha=f"headsha-{i}"))
        ledger.begin_consumption(r.logical_request_key, r.reservation_token)
        ledger.mark_completed(r.logical_request_key)
    with pytest.raises(QuotaExhaustedError):
        ledger.reserve(**_ident(head_sha="headsha-over-limit"))


def test_cross_project_isolation_separate_windows(ledger, auditor_ledger):
    """An in-flight reservation in project-a must not block project-b, and
    after project-a completes, its own limit_count=1 window still exhausts
    independently of project-b."""
    from reviewer_provider_quota_ledger import ScopeInFlightError

    _window(auditor_ledger, "w-proj-a", limit=1, project_scope="project-a")
    _window(auditor_ledger, "w-proj-b", limit=1, project_scope="project-b")
    a1 = ledger.reserve(**_ident(project_scope="project-a", window_key="w-proj-a", head_sha="a1"))
    # Cross-project: project-b still admits while project-a is in flight.
    b1 = ledger.reserve(**_ident(project_scope="project-b", window_key="w-proj-b", head_sha="b1"))
    # Same-scope second key is blocked by in-flight exclusivity first.
    with pytest.raises(ScopeInFlightError):
        ledger.reserve(**_ident(project_scope="project-a", window_key="w-proj-a", head_sha="a2"))
    # Complete a1 so the scope slot frees, then prove project-a's own
    # limit_count=1 still exhausts without touching project-b's window.
    ledger.begin_consumption(a1.logical_request_key, a1.reservation_token)
    ledger.mark_completed(a1.logical_request_key)
    with pytest.raises(QuotaExhaustedError):
        ledger.reserve(**_ident(project_scope="project-a", window_key="w-proj-a", head_sha="a3"))
    assert ledger.get(b1.logical_request_key).state == "RESERVED"


def test_reservation_outside_window_bounds_rejected(ledger, auditor_ledger):
    now = datetime.now(timezone.utc)
    auditor_ledger.ensure_quota_window("w-future", "gemini", "wow", now + timedelta(hours=1), now + timedelta(hours=2), 5)
    with pytest.raises(QuotaWindowNotActiveError):
        ledger.reserve(**_ident(window_key="w-future"))


# -- Property 5 (hardened): window validity re-checked at consumption -----
def test_window_ending_before_consumption_blocks_it(ledger, auditor_ledger):
    now = datetime.now(timezone.utc)
    auditor_ledger.ensure_quota_window("w-short", "gemini", "wow", now - timedelta(seconds=1), now + timedelta(seconds=1), 5)
    r = ledger.reserve(**_ident(window_key="w-short", ttl_seconds=30))
    time.sleep(1.2)
    # The reservation's own expires_at (30s out) is still in the future,
    # but the *window* it belongs to has ended -- consumption must still
    # be blocked.
    with pytest.raises(QuotaWindowNotActiveError):
        ledger.begin_consumption(r.logical_request_key, r.reservation_token)


# -- True concurrency ------------------------------------------------------
def test_two_truly_simultaneous_sessions_same_new_key_only_one_wins(ledger, auditor_ledger, admin_conn):
    _window(auditor_ledger, "w1", limit=5)
    conn_b = _connect(CONTROLLER_DSN)
    ledger_b = ReviewerProviderQuotaLedger(conn_b)
    barrier = threading.Barrier(2)
    results: dict[str, str] = {}

    def attempt(which: str, led: ReviewerProviderQuotaLedger) -> None:
        barrier.wait(timeout=5)
        try:
            led.reserve(**_ident())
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

    assert sorted(results.values()) == ["DUPLICATE", "OK"], results
    with admin_conn.cursor() as cur:
        cur.execute("SELECT reserved_count FROM wow_reviewer_quota.quota_window WHERE window_key = 'w1'")
        (reserved,) = cur.fetchone()
    assert reserved == 1


def test_two_truly_simultaneous_sessions_different_keys_one_blocked_by_scope(ledger, auditor_ledger):
    _window(auditor_ledger, "w1", limit=5)
    conn_b = _connect(CONTROLLER_DSN)
    ledger_b = ReviewerProviderQuotaLedger(conn_b)
    barrier = threading.Barrier(2)
    results: dict[str, str] = {}

    def attempt(which: str, led: ReviewerProviderQuotaLedger, head_sha: str) -> None:
        barrier.wait(timeout=5)
        try:
            led.reserve(**_ident(head_sha=head_sha))
            results[which] = "OK"
        except ScopeInFlightError:
            results[which] = "SCOPE_IN_FLIGHT"
        except Exception as exc:  # pragma: no cover
            results[which] = f"UNEXPECTED:{exc!r}"

    t1 = threading.Thread(target=attempt, args=("a", ledger, "headsha-a"))
    t2 = threading.Thread(target=attempt, args=("b", ledger_b, "headsha-b"))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    conn_b.close()

    assert sorted(results.values()) == ["OK", "SCOPE_IN_FLIGHT"], results


# -- Property 4: consume-before-transport -----------------------------------
def test_consume_before_transport_commits_before_caller_may_proceed(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident())
    ledger.begin_consumption(r.logical_request_key, r.reservation_token)
    row = ledger.get(r.logical_request_key)
    assert row.state == "CONSUMED"
    with pytest.raises(StaleTokenError):
        ledger.begin_consumption(r.logical_request_key, r.reservation_token)


# -- Property 6 (hardened): stale reservation-token rejection ---------------
def test_stale_token_rejected_after_renewal(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    first = ledger.reserve(**_ident())
    ledger.release(first.logical_request_key, first.reservation_token)
    ledger.reserve(**_ident())
    with pytest.raises(StaleTokenError):
        ledger.begin_consumption(first.logical_request_key, first.reservation_token)


# -- Property 1 & 7 (hardened): fenced leadership lease ---------------------
def test_lock_renewal_with_stale_epoch_rejected(ledger):
    locked, epoch = ledger.acquire_scope_lock("gemini", "wow", ttl_seconds=60)
    assert locked and epoch == 1
    still_locked, _ = ledger.acquire_scope_lock("gemini", "wow", ttl_seconds=60)
    assert still_locked is False, "lock must not be stealable while the current lease is live"
    assert ledger.renew_scope_lock("gemini", "wow", epoch, ttl_seconds=60) is True
    assert ledger.renew_scope_lock("gemini", "wow", epoch + 99, ttl_seconds=60) is False


def test_lock_renewal_rejected_once_lease_expired(ledger):
    locked, epoch = ledger.acquire_scope_lock("gemini", "wow-short-lease", ttl_seconds=1)
    assert locked
    time.sleep(1.2)
    # Correct epoch, correct holder -- but the lease itself already
    # expired, so renewal must still fail.
    assert ledger.renew_scope_lock("gemini", "wow-short-lease", epoch, ttl_seconds=60) is False
    # A fresh acquisition is allowed, since the old lease is dead.
    locked_again, new_epoch = ledger.acquire_scope_lock("gemini", "wow-short-lease", ttl_seconds=60)
    assert locked_again and new_epoch == epoch + 1


# -- Property 5: recovery of provably-unsent reservations -------------------
def test_expired_never_consumed_is_recoverable_and_frees_quota(ledger, auditor_ledger):
    _window(auditor_ledger, "w1", limit=1)
    r = ledger.reserve(**_ident(ttl_seconds=0))
    time.sleep(0.05)
    ledger.recover_unsent(r.logical_request_key)
    assert ledger.get(r.logical_request_key).state == "EXPIRED"
    ledger.reserve(**_ident(head_sha="headsha-after-recovery"))


def test_consumed_request_is_never_recoverable_as_unsent(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident(ttl_seconds=5))
    ledger.begin_consumption(r.logical_request_key, r.reservation_token)
    time.sleep(0.05)
    with pytest.raises(NotRecoverableError):
        ledger.recover_unsent(r.logical_request_key)


# -- Property 7 & 9: never automatically retry; durable quarantine --------
@pytest.mark.parametrize("reason", ["TIMEOUT", "HTTP_402"])
def test_quarantine_is_terminal_for_timeout_and_late_402(ledger, auditor_ledger, reason):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident())
    ledger.begin_consumption(r.logical_request_key, r.reservation_token)
    ledger.mark_uncertain_outcome(r.logical_request_key, {"reason": reason})
    assert ledger.get(r.logical_request_key).state == "UNKNOWN_QUARANTINE"
    with pytest.raises(DuplicateReservationError):
        ledger.reserve(**_ident())


def test_late_response_after_quarantine_does_not_resurrect_reservation(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident())
    ledger.begin_consumption(r.logical_request_key, r.reservation_token)
    ledger.mark_uncertain_outcome(r.logical_request_key, {"reason": "timeout"})
    with pytest.raises(NotConsumableError):
        ledger.mark_uncertain_outcome(r.logical_request_key, {"reason": "late-duplicate"})


def test_completed_reservation_cannot_be_quarantined(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident())
    ledger.begin_consumption(r.logical_request_key, r.reservation_token)
    ledger.mark_completed(r.logical_request_key)
    with pytest.raises(NotConsumableError):
        ledger.mark_uncertain_outcome(r.logical_request_key, {"reason": "late-signal"})


# -- Property 9: durable circuit breaker ------------------------------------
def test_circuit_opens_after_threshold_unresolved_quarantines(ledger, auditor_ledger):
    _window(auditor_ledger, "w1", limit=5)
    first = ledger.reserve(**_ident(head_sha="headsha-quarantine-1", circuit_threshold=1))
    ledger.begin_consumption(first.logical_request_key, first.reservation_token)
    ledger.mark_uncertain_outcome(first.logical_request_key, {"reason": "timeout"})
    assert ledger.circuit_open("gemini", "wow", threshold=1) is True
    with pytest.raises(CircuitOpenError):
        ledger.reserve(**_ident(head_sha="headsha-blocked-by-circuit", circuit_threshold=1))


def test_reconciling_the_quarantine_closes_the_circuit(ledger, auditor_ledger):
    _window(auditor_ledger, "w1", limit=5)
    first = ledger.reserve(**_ident(head_sha="headsha-quarantine-2", circuit_threshold=1))
    ledger.begin_consumption(first.logical_request_key, first.reservation_token)
    ledger.mark_uncertain_outcome(first.logical_request_key, {"reason": "timeout"})
    auditor_ledger.reconcile_quarantine(first.logical_request_key, resolution="CONFIRMED_UNUSED", reason="provider never received the call")
    assert ledger.circuit_open("gemini", "wow", threshold=1) is False
    ledger.reserve(**_ident(head_sha="headsha-now-allowed", circuit_threshold=1))


# -- Property 10: authenticated administrative reconciliation + audit -----
def test_controller_cannot_reconcile_its_own_quarantine(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident())
    ledger.begin_consumption(r.logical_request_key, r.reservation_token)
    ledger.mark_uncertain_outcome(r.logical_request_key, {})
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with ledger._conn.cursor() as cur:
            cur.execute(
                "SELECT wow_reviewer_quota.fn_reconcile_quarantine(%s, %s, %s)",
                (r.logical_request_key, "CONFIRMED_UNUSED", "controller trying to self-reconcile"),
            )
    ledger._conn.rollback()


def test_auditor_reconcile_is_logged_and_terminal(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident())
    ledger.begin_consumption(r.logical_request_key, r.reservation_token)
    ledger.mark_uncertain_outcome(r.logical_request_key, {})
    auditor_ledger.reconcile_quarantine(r.logical_request_key, resolution="CONFIRMED_UNUSED", reason="provider never received the call")
    with ledger._conn.cursor() as cur:
        cur.execute(
            "SELECT event, actor FROM wow_reviewer_quota.audit_log WHERE logical_request_key = %s ORDER BY id",
            (r.logical_request_key,),
        )
        rows = cur.fetchall()
    events = [row[0] for row in rows]
    assert events == ["RESERVE", "CONSUME_BEGIN", "QUARANTINE_UNCERTAIN", "RECONCILE_QUARANTINE"]
    assert rows[-1][1] == "wow_quota_auditor"
    with pytest.raises(DuplicateReservationError):
        ledger.reserve(**_ident())


# -- Property 8 (hardened): immutable reservation-attempt history ---------
def test_audit_log_preserves_every_attempt_even_though_row_is_mutated(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    first = ledger.reserve(**_ident(entitlement="e1"))
    ledger.release(first.logical_request_key, first.reservation_token)
    ledger.reserve(**_ident(entitlement="e2-renewed"))
    with ledger._conn.cursor() as cur:
        cur.execute(
            "SELECT detail FROM wow_reviewer_quota.audit_log "
            "WHERE logical_request_key = %s AND event = 'RESERVE' ORDER BY id",
            (first.logical_request_key,),
        )
        rows = [row[0] for row in cur.fetchall()]
    assert len(rows) == 2
    assert rows[0]["attempt_count"] == 1
    assert rows[1]["attempt_count"] == 2
    # The reservation row itself only reflects the latest attempt.
    assert ledger.get(first.logical_request_key).attempt_count == 2


# -- Property 1 (hardened): window provisioning is an entitlement-
# authority action, not something the controller can do for itself ------
def test_controller_cannot_provision_quota_window(ledger):
    now = datetime.now(timezone.utc)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with ledger._conn.cursor() as cur:
            cur.execute(
                "SELECT wow_reviewer_quota.fn_ensure_quota_window(%s,%s,%s,%s,%s,%s)",
                ("w-attempted-by-controller", "gemini", "wow", now, now + timedelta(hours=1), 999),
            )
    ledger._conn.rollback()


# -- Property 9 (defense in depth): restricted roles / default-deny -------
def test_controller_cannot_bypass_via_raw_update_on_reservation(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    ledger.reserve(**_ident())
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with ledger._conn.cursor() as cur:
            cur.execute(
                "UPDATE wow_reviewer_quota.reservation SET state = 'RESERVED' WHERE logical_request_key = %s",
                (canonical_request_key(
                    repo=_ident()["repo"], pr=_ident()["pr"], head_sha=_ident()["head_sha"],
                    base_sha=_ident()["base_sha"], diff_digest=_ident()["diff_digest"],
                    reviewer=_ident()["reviewer"], provider=_ident()["provider"],
                    project_scope=_ident()["project_scope"], model=_ident()["model"],
                    policy=_ident()["policy"], payload_digest=_ident()["payload_digest"],
                ),),
            )
    ledger._conn.rollback()


def test_controller_cannot_raise_quota_limit(ledger, auditor_ledger):
    _window(auditor_ledger, "w1", limit=1)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with ledger._conn.cursor() as cur:
            cur.execute("UPDATE wow_reviewer_quota.quota_window SET limit_count = 999 WHERE window_key = 'w1'")
    ledger._conn.rollback()


def test_controller_cannot_rewrite_audit_history(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    ledger.reserve(**_ident())
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with ledger._conn.cursor() as cur:
            cur.execute("UPDATE wow_reviewer_quota.audit_log SET event = 'TAMPERED'")
    ledger._conn.rollback()
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with ledger._conn.cursor() as cur:
            cur.execute("DELETE FROM wow_reviewer_quota.audit_log")
    ledger._conn.rollback()


def test_unauthorized_role_has_no_access(admin_conn):
    with admin_conn.cursor() as cur:
        cur.execute("DROP ROLE IF EXISTS wow_quota_test_unauthorized")
        cur.execute("CREATE ROLE wow_quota_test_unauthorized LOGIN PASSWORD 'unauth-ephemeral-ci-only'")
    admin_conn.commit()
    dsn_suffix = ADMIN_DSN.rsplit("@", 1)[-1]
    unauth_dsn = f"postgresql://wow_quota_test_unauthorized:unauth-ephemeral-ci-only@{dsn_suffix}"
    conn = _connect(unauth_dsn)
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM wow_reviewer_quota.reservation")
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM wow_reviewer_quota.fn_reserve('r','pr','h','b','d','rv','gemini','wow','m','p','pd','e','w1',60)"
                )
        conn.rollback()
    finally:
        conn.close()
        with admin_conn.cursor() as cur:
            cur.execute("DROP ROLE wow_quota_test_unauthorized")
        admin_conn.commit()


# -- Database-unavailable fail-closed behavior ------------------------------
def test_unreachable_database_fails_closed_not_open():
    with pytest.raises(psycopg.OperationalError):
        _connect("postgresql://wow_quota_controller:wrong@127.0.0.1:1/does_not_exist")


# =========================================================================
# Phase A acceptance corrections (#2136 Phase B0).
#
# PostgreSQL now() is the *transaction start* time and never advances while
# a statement waits on a lock. Every test below starts the controller's
# transaction before a deadline (window end / reservation expiry / lease
# expiry) and only lets the call proceed after the deadline has passed --
# either because the caller already holds an open transaction, or because a
# real second session holds a real lock the call must wait on. The sleep-
# then-call tests above never cover that, so they passed against now().
# =========================================================================
import typing  # noqa: E402

from reviewer_provider_quota_ledger import State  # noqa: E402

IDENTITY_FIELDS = (
    "repo", "pr", "head_sha", "base_sha", "diff_digest", "reviewer",
    "provider", "project_scope", "model", "policy", "payload_digest",
)


def _seconds_until(deadline: datetime) -> float:
    return max(0.0, (deadline - datetime.now(timezone.utc)).total_seconds())


def _open_caller_transaction(led: ReviewerProviderQuotaLedger) -> None:
    """Simulate a long-lived caller that already has a transaction open on
    the connection (e.g. a prior read that was never committed)."""
    with led._conn.cursor() as cur:
        cur.execute("SELECT 1")
    assert led._conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS


def _call_while_lock_held(admin_conn, blocker_sql: str, blocker_params: tuple, op, release_after: datetime):
    """Hold a real lock in a second (admin) session, start `op` in the
    controller session *before* `release_after`, prove via pg_stat_activity
    that it is genuinely blocked on that lock, and release the lock only once
    wall-clock time is past `release_after`. Returns ("ok", value) or
    ("error", exc)."""
    with admin_conn.cursor() as cur:
        cur.execute(blocker_sql, blocker_params)
    outcome: dict[str, Any] = {}

    def worker() -> None:
        try:
            outcome["ok"] = op()
        except Exception as exc:  # noqa: BLE001 - asserted by caller
            outcome["error"] = exc

    observer = psycopg.connect(ADMIN_DSN, autocommit=True)
    t = threading.Thread(target=worker, daemon=True)
    t.start()
    try:
        deadline = time.monotonic() + 5
        waiting = 0
        while time.monotonic() < deadline:
            with observer.cursor() as cur:
                cur.execute(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE usename = 'wow_quota_controller' AND wait_event_type = 'Lock'"
                )
                (waiting,) = cur.fetchone()
            if waiting:
                break
            time.sleep(0.02)
        assert waiting, "controller call never blocked on the held lock; test would not prove anything"
        time.sleep(_seconds_until(release_after) + 0.3)
        assert t.is_alive(), "controller call finished before the lock was released"
    finally:
        admin_conn.commit()
        observer.close()
    t.join(timeout=10)
    assert not t.is_alive()
    return ("ok", outcome["ok"]) if "ok" in outcome else ("error", outcome["error"])


def _short_window(auditor: ReviewerProviderQuotaLedger, key: str, seconds: float) -> datetime:
    now = datetime.now(timezone.utc)
    end = now + timedelta(seconds=seconds)
    auditor.ensure_quota_window(key, "gemini", "wow", now - timedelta(seconds=1), end, 5)
    return end


def _window_counts(admin_conn, key: str) -> tuple[int, int]:
    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT reserved_count, consumed_count FROM wow_reviewer_quota.quota_window WHERE window_key = %s", (key,)
        )
        row = cur.fetchone()
    admin_conn.commit()
    return row


# -- Clock: caller-held transaction ----------------------------------------
def test_reserve_in_stale_caller_transaction_rejects_ended_window(ledger, auditor_ledger, admin_conn):
    end = _short_window(auditor_ledger, "w-stale", 1.0)
    _open_caller_transaction(ledger)
    time.sleep(_seconds_until(end) + 0.2)
    with pytest.raises(QuotaWindowNotActiveError):
        ledger.reserve(**_ident(window_key="w-stale"))
    assert _window_counts(admin_conn, "w-stale") == (0, 0)


def test_begin_consumption_in_stale_caller_transaction_rejects_expired_reservation(ledger, auditor_ledger, admin_conn):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident(ttl_seconds=1))
    _open_caller_transaction(ledger)
    time.sleep(_seconds_until(r.expires_at) + 0.2)
    with pytest.raises(StaleTokenError):
        ledger.begin_consumption(r.logical_request_key, r.reservation_token)
    assert ledger.get(r.logical_request_key).state == "RESERVED"
    assert _window_counts(admin_conn, "w1") == (1, 0)


def test_renew_in_stale_caller_transaction_rejects_expired_lease(ledger):
    locked, epoch = ledger.acquire_scope_lock("gemini", "wow-stale-lease", ttl_seconds=1)
    assert locked
    _open_caller_transaction(ledger)
    time.sleep(1.3)
    assert ledger.renew_scope_lock("gemini", "wow-stale-lease", epoch, ttl_seconds=60) is False


def test_acquire_in_stale_caller_transaction_never_returns_an_already_expired_lease(ledger, admin_conn):
    _open_caller_transaction(ledger)
    time.sleep(1.3)
    locked, _ = ledger.acquire_scope_lock("gemini", "wow-born-expired", ttl_seconds=1)
    assert locked
    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT locked_until > clock_timestamp() FROM wow_reviewer_quota.provider_scope_lock "
            "WHERE provider = 'gemini' AND project_scope = 'wow-born-expired'"
        )
        (live,) = cur.fetchone()
    admin_conn.commit()
    assert live, "acquire granted a lease whose locked_until was already in the past"


def test_recover_unsent_in_stale_caller_transaction_sees_real_expiry(ledger, auditor_ledger, admin_conn):
    # Positive counterexample: the expiry boundary is symmetric. A
    # reservation that is too old to consume must be recoverable as unsent.
    _window(auditor_ledger, "w1", limit=1)
    r = ledger.reserve(**_ident(ttl_seconds=1))
    _open_caller_transaction(ledger)
    time.sleep(_seconds_until(r.expires_at) + 0.2)
    ledger.recover_unsent(r.logical_request_key)
    assert ledger.get(r.logical_request_key).state == "EXPIRED"
    assert _window_counts(admin_conn, "w1") == (0, 0)


# -- Clock/fencing: real two-session lock waits ----------------------------
def test_reserve_rejects_window_that_ended_while_waiting_on_scope_lock(ledger, auditor_ledger, admin_conn):
    end = _short_window(auditor_ledger, "w-lockwait", 1.5)
    kind, result = _call_while_lock_held(
        admin_conn,
        "SELECT pg_advisory_xact_lock(hashtextextended(%s || chr(31) || %s, 0))", ("gemini", "wow"),
        lambda: ledger.reserve(**_ident(window_key="w-lockwait")),
        release_after=end,
    )
    assert kind == "error" and isinstance(result, QuotaWindowNotActiveError), (kind, result)
    assert _window_counts(admin_conn, "w-lockwait") == (0, 0)


def test_begin_consumption_rejects_reservation_that_expired_while_waiting_on_row_lock(ledger, auditor_ledger, admin_conn):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident(ttl_seconds=2))
    kind, result = _call_while_lock_held(
        admin_conn,
        "SELECT 1 FROM wow_reviewer_quota.reservation WHERE logical_request_key = %s FOR UPDATE",
        (r.logical_request_key,),
        lambda: ledger.begin_consumption(r.logical_request_key, r.reservation_token),
        release_after=r.expires_at,
    )
    assert kind == "error" and isinstance(result, StaleTokenError), (kind, result)
    assert ledger.get(r.logical_request_key).state == "RESERVED"
    assert _window_counts(admin_conn, "w1") == (1, 0)


def test_begin_consumption_rejects_window_that_ended_while_waiting_on_window_lock(ledger, auditor_ledger, admin_conn):
    end = _short_window(auditor_ledger, "w-lockwait-2", 2.0)
    r = ledger.reserve(**_ident(window_key="w-lockwait-2", ttl_seconds=60))
    kind, result = _call_while_lock_held(
        admin_conn,
        "SELECT 1 FROM wow_reviewer_quota.quota_window WHERE window_key = %s FOR UPDATE", ("w-lockwait-2",),
        lambda: ledger.begin_consumption(r.logical_request_key, r.reservation_token),
        release_after=end,
    )
    assert kind == "error" and isinstance(result, QuotaWindowNotActiveError), (kind, result)
    assert ledger.get(r.logical_request_key).state == "RESERVED"


def test_renew_rejects_lease_that_expired_while_waiting_on_row_lock(ledger, admin_conn):
    locked, epoch = ledger.acquire_scope_lock("gemini", "wow-lockwait-lease", ttl_seconds=2)
    assert locked
    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT locked_until FROM wow_reviewer_quota.provider_scope_lock "
            "WHERE provider = 'gemini' AND project_scope = 'wow-lockwait-lease'"
        )
        (locked_until,) = cur.fetchone()
    admin_conn.commit()
    kind, result = _call_while_lock_held(
        admin_conn,
        "SELECT 1 FROM wow_reviewer_quota.provider_scope_lock WHERE provider = %s AND project_scope = %s FOR UPDATE",
        ("gemini", "wow-lockwait-lease"),
        lambda: ledger.renew_scope_lock("gemini", "wow-lockwait-lease", epoch, ttl_seconds=60),
        release_after=locked_until,
    )
    assert (kind, result) == ("ok", False), (kind, result)


def test_renew_still_succeeds_after_short_lock_wait_on_live_lease(ledger, admin_conn):
    # Positive counterexample: a wait that ends while the lease is still
    # live must not be turned into a false rejection.
    locked, epoch = ledger.acquire_scope_lock("gemini", "wow-live-lease", ttl_seconds=30)
    assert locked
    kind, result = _call_while_lock_held(
        admin_conn,
        "SELECT 1 FROM wow_reviewer_quota.provider_scope_lock WHERE provider = %s AND project_scope = %s FOR UPDATE",
        ("gemini", "wow-live-lease"),
        lambda: ledger.renew_scope_lock("gemini", "wow-live-lease", epoch, ttl_seconds=60),
        release_after=datetime.now(timezone.utc) + timedelta(seconds=0.5),
    )
    assert (kind, result) == ("ok", True), (kind, result)


# -- Audit: every RESERVE attempt carries its full identity context ---------
def test_reserve_audit_records_full_attempt_identity_context(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    ident = _ident(entitlement="e1")
    first = ledger.reserve(**ident)
    ledger.release(first.logical_request_key, first.reservation_token)
    ledger.reserve(**_ident(entitlement="e2-renewed"))
    with ledger._conn.cursor() as cur:
        cur.execute(
            "SELECT detail FROM wow_reviewer_quota.audit_log "
            "WHERE logical_request_key = %s AND event = 'RESERVE' ORDER BY id",
            (first.logical_request_key,),
        )
        rows = [row[0] for row in cur.fetchall()]
    ledger._conn.commit()
    assert [row["entitlement"] for row in rows] == ["e1", "e2-renewed"]
    for row in rows:
        for field in IDENTITY_FIELDS:
            assert row[field] == ident[field], field
        # The key is a one-way hash; the audit row alone must let an auditor
        # recompute it, i.e. the attempt is fully reconstructable.
        assert canonical_request_key(**{f: row[f] for f in IDENTITY_FIELDS}) == first.logical_request_key


# -- Python client contract -------------------------------------------------
def test_state_literal_matches_sql_state_constraint(admin_conn):
    import re

    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = 'wow_reviewer_quota.reservation'::regclass AND conname = 'reservation_state_check'"
        )
        (definition,) = cur.fetchone()
    admin_conn.commit()
    sql_states = set(re.findall(r"'([A-Z_]+)'::text", definition))
    assert sql_states and set(typing.get_args(State)) == sql_states


def test_get_does_not_leave_a_transaction_open(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident())
    assert ledger.get(r.logical_request_key).state == "RESERVED"
    assert ledger._conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert ledger.get("no-such-key") is None
    assert ledger._conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_failed_scope_lock_call_does_not_poison_the_connection(ledger):
    with pytest.raises(psycopg.errors.NotNullViolation):
        ledger.acquire_scope_lock("gemini", "wow-poison", None)  # type: ignore[arg-type]
    assert ledger._conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert ledger.circuit_open("gemini", "wow-poison") is False


# -- Portability (#2136 B1): identity hashing must not depend on pgcrypto's
# schema (Supabase installs it in `extensions`, not `public`) and must hash
# the exact UTF-8 bytes Python hashes, including backslashes and non-ASCII.
def test_canonical_key_parity_for_backslash_and_non_ascii_fields(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    ident = _ident(policy="policy\\x41\\\\v2", model="modèle-ü-\\001", payload_digest="ends-with-\\")
    r = ledger.reserve(**ident)
    assert r.logical_request_key == canonical_request_key(**{f: ident[f] for f in IDENTITY_FIELDS})


def test_every_ledger_table_has_rls_and_no_anon_style_access(admin_conn):
    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT c.relname, c.relrowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'wow_reviewer_quota' AND c.relkind = 'r' ORDER BY 1"
        )
        rows = cur.fetchall()
        cur.execute(
            "SELECT count(*) FROM information_schema.role_table_grants "
            "WHERE table_schema = 'wow_reviewer_quota' AND grantee = 'PUBLIC'"
        )
        (public_grants,) = cur.fetchone()
    admin_conn.commit()
    assert len(rows) == 5 and all(enabled for _, enabled in rows), rows
    assert public_grants == 0


# -- #2136 B2: actual provider token usage, recorded atomically at completion --
from reviewer_provider_quota_ledger import UsageInvalidError  # noqa: E402


def _usage_row(admin_conn, key):
    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT r.state, r.input_tokens, r.output_tokens, r.usage_attempt, "
            "w.input_tokens_used, w.output_tokens_used FROM wow_reviewer_quota.reservation r "
            "JOIN wow_reviewer_quota.quota_window w ON w.window_key = r.window_key "
            "WHERE r.logical_request_key = %s", (key,))
        row = cur.fetchone()
    admin_conn.commit()
    return row


def test_complete_with_usage_records_row_and_window_totals(ledger, auditor_ledger, admin_conn):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident())
    ledger.begin_consumption(r.logical_request_key, r.reservation_token)
    ledger.complete_with_usage(r.logical_request_key, 1200, 345)
    assert _usage_row(admin_conn, r.logical_request_key) == ("COMPLETED", 1200, 345, 1, 1200, 345)
    with ledger._conn.cursor() as cur:
        cur.execute("SELECT detail FROM wow_reviewer_quota.audit_log WHERE logical_request_key = %s "
                    "AND event = 'MARK_COMPLETED'", (r.logical_request_key,))
        (detail,) = cur.fetchone()
    ledger._conn.commit()
    assert (detail["input_tokens"], detail["output_tokens"], detail["attempt_count"]) == (1200, 345, 1)


def test_usage_is_write_once_and_only_after_consumption(ledger, auditor_ledger, admin_conn):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident())
    with pytest.raises(NotConsumableError):
        ledger.complete_with_usage(r.logical_request_key, 1, 1)
    ledger.begin_consumption(r.logical_request_key, r.reservation_token)
    ledger.complete_with_usage(r.logical_request_key, 10, 20)
    with pytest.raises(NotConsumableError):
        ledger.complete_with_usage(r.logical_request_key, 999, 999)
    assert _usage_row(admin_conn, r.logical_request_key)[1:3] == (10, 20)


@pytest.mark.parametrize("inp,out", [(-1, 5), (5, -1), (None, 5), (5, None)])
def test_invalid_usage_is_rejected_and_leaves_the_call_unresolved(ledger, auditor_ledger, admin_conn, inp, out):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident())
    ledger.begin_consumption(r.logical_request_key, r.reservation_token)
    with pytest.raises(UsageInvalidError):
        ledger.complete_with_usage(r.logical_request_key, inp, out)
    assert _usage_row(admin_conn, r.logical_request_key)[0] == "CONSUMED"
    assert ledger._conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_usage_accumulates_per_window_and_is_labelled_by_attempt(ledger, auditor_ledger, admin_conn):
    _window(auditor_ledger, "w1")
    first = ledger.reserve(**_ident())
    ledger.begin_consumption(first.logical_request_key, first.reservation_token)
    ledger.complete_with_usage(first.logical_request_key, 100, 10)
    again = ledger.reserve(**_ident())
    assert again.attempt_count == 2
    ledger.begin_consumption(again.logical_request_key, again.reservation_token)
    ledger.complete_with_usage(again.logical_request_key, 200, 20)
    assert _usage_row(admin_conn, first.logical_request_key) == ("COMPLETED", 200, 20, 2, 300, 30)


def test_controller_cannot_write_usage_columns_directly(ledger, auditor_ledger):
    _window(auditor_ledger, "w1")
    r = ledger.reserve(**_ident())
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with ledger._conn.cursor() as cur:
            cur.execute("UPDATE wow_reviewer_quota.quota_window SET output_tokens_used = 0")
    ledger._conn.rollback()
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with ledger._conn.cursor() as cur:
            cur.execute("UPDATE wow_reviewer_quota.reservation SET input_tokens = 0 WHERE logical_request_key = %s",
                        (r.logical_request_key,))
    ledger._conn.rollback()
