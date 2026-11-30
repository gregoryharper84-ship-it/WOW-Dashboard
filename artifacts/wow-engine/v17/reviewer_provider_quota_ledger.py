"""Incident #2136 — reviewer provider quota/reservation ledger (candidate).

Isolated, review-required candidate. Not wired into the live reviewer
dispatcher. It is a new capability, not a patch to any existing production
ledger, and it supersedes no merged work (in particular PR #2933's QA
content-ledger recovery, which governs a different reservation: a GitHub QA
check, not a provider quota window).

This module never calls a reviewer provider over the network and contains
no HTTP client. Its only job is to make it *safe* to meter a future paid
provider call: default-deny admission, zero paid-call allowance (it issues
no calls itself), atomic quota accounting, consume-before-transport
enforcement, and recovery of reservations that are provably unsent. A
consumed or ambiguous-outcome request is never retried automatically —
recovery of those requires a distinct, explicitly authenticated
administrative reconciliation action logged to an append-only audit trail.

Schema: artifacts/wow-engine/migrations/20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

try:  # pragma: no cover - exercised only when psycopg is installed
    import psycopg
    from psycopg import errors as psycopg_errors
except ImportError:  # pragma: no cover
    psycopg = None  # type: ignore[assignment]
    psycopg_errors = None  # type: ignore[assignment]


State = Literal["RESERVED", "CONSUMED", "RELEASED", "EXPIRED", "UNKNOWN_QUARANTINE"]


class QuotaLedgerError(Exception):
    """Base error for all ledger rejections. Never silently swallowed."""


class DuplicateReservationError(QuotaLedgerError):
    """A logical_request_key already has a live (non-terminal) reservation."""


class QuotaExhaustedError(QuotaLedgerError):
    """The aggregate quota window has no remaining capacity."""


class StaleTokenError(QuotaLedgerError):
    """The caller presented a reservation_token that is no longer current."""


class NotConsumableError(QuotaLedgerError):
    """The reservation is not in a state that may transition to CONSUMED."""


class NotRecoverableError(QuotaLedgerError):
    """The reservation cannot be proven unsent, so it cannot be recovered."""


@dataclass(frozen=True)
class Reservation:
    logical_request_key: str
    provider: str
    project_scope: str
    window_key: str
    state: State
    reservation_token: uuid.UUID
    attempt_count: int
    expires_at: datetime


class ReviewerProviderQuotaLedger:
    """Thin, transaction-scoped wrapper around the quota-ledger schema.

    Every public method opens its own transaction (or takes one already
    open on ``self._conn``) and relies on database constraints -- not
    application-level locking -- for correctness under concurrency: the
    UNIQUE key on ``logical_request_key``, the CHECK constraints tying state
    to timestamps, and ``UPDATE ... WHERE reserved_count < limit_count`` for
    atomic quota admission.
    """

    def __init__(self, conn: "psycopg.Connection[Any]") -> None:
        self._conn = conn

    # -- Property 1: shared provider/project scope locking -----------------
    def acquire_scope_lock(self, provider: str, project_scope: str, holder: str, ttl_seconds: int) -> bool:
        now = datetime.now(timezone.utc)
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO wow_reviewer_quota.provider_scope_lock
                    (provider, project_scope, locked_by, locked_at, locked_until)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (provider, project_scope) DO UPDATE SET
                    locked_by = EXCLUDED.locked_by,
                    locked_at = EXCLUDED.locked_at,
                    locked_until = EXCLUDED.locked_until
                WHERE wow_reviewer_quota.provider_scope_lock.locked_until < %s
                RETURNING locked_by
                """,
                (provider, project_scope, holder, now, now + timedelta(seconds=ttl_seconds), now),
            )
            row = cur.fetchone()
        self._conn.commit()
        return row is not None and row[0] == holder

    # -- Property 3: atomic aggregate quota reservation ---------------------
    def ensure_quota_window(
        self, window_key: str, provider: str, window_start: datetime, window_end: datetime, limit_count: int
    ) -> None:
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO wow_reviewer_quota.quota_window
                    (window_key, provider, window_start, window_end, limit_count)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (window_key) DO NOTHING
                """,
                (window_key, provider, window_start, window_end, limit_count),
            )
        self._conn.commit()

    def reserve(
        self,
        *,
        logical_request_key: str,
        provider: str,
        project_scope: str,
        window_key: str,
        ttl_seconds: int,
        actor: str,
    ) -> Reservation:
        """Atomically admit one reservation against the quota window.

        Property 2: logical_request_key is the stable identity -- callers
        must reuse the same key across entitlement/credential renewals so a
        renewal can never create a second chargeable attempt.
        Property 8: a key with any existing non-RELEASED/EXPIRED row is
        rejected outright; quota is never double-charged for the same
        logical request.
        """
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=ttl_seconds)
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT state FROM wow_reviewer_quota.reservation WHERE logical_request_key = %s FOR UPDATE",
                (logical_request_key,),
            )
            existing = cur.fetchone()
            if existing is not None and existing[0] not in ("RELEASED", "EXPIRED"):
                raise DuplicateReservationError(
                    f"{logical_request_key} already has a live reservation in state {existing[0]}"
                )

            cur.execute(
                """
                UPDATE wow_reviewer_quota.quota_window
                   SET reserved_count = reserved_count + 1
                 WHERE window_key = %s AND reserved_count < limit_count
                RETURNING window_key
                """,
                (window_key,),
            )
            if cur.fetchone() is None:
                self._conn.rollback()
                raise QuotaExhaustedError(f"quota window {window_key} has no remaining capacity")

            token = uuid.uuid4()
            if existing is not None:
                cur.execute(
                    """
                    UPDATE wow_reviewer_quota.reservation
                       SET state = 'RESERVED', reservation_token = %s,
                           attempt_count = attempt_count + 1, reserved_at = %s,
                           expires_at = %s, consumed_at = NULL, quarantined_at = NULL,
                           provider = %s, project_scope = %s, window_key = %s
                     WHERE logical_request_key = %s
                    RETURNING attempt_count
                    """,
                    (token, now, expires_at, provider, project_scope, window_key, logical_request_key),
                )
                attempt_count = cur.fetchone()[0]
            else:
                cur.execute(
                    """
                    INSERT INTO wow_reviewer_quota.reservation
                        (logical_request_key, provider, project_scope, window_key,
                         state, reservation_token, attempt_count, reserved_at, expires_at)
                    VALUES (%s, %s, %s, %s, 'RESERVED', %s, 1, %s, %s)
                    """,
                    (logical_request_key, provider, project_scope, window_key, token, now, expires_at),
                )
                attempt_count = 1

            self._audit(cur, logical_request_key, "RESERVE", actor, {"token": str(token)})
        self._conn.commit()
        return Reservation(
            logical_request_key=logical_request_key,
            provider=provider,
            project_scope=project_scope,
            window_key=window_key,
            state="RESERVED",
            reservation_token=token,
            attempt_count=attempt_count,
            expires_at=expires_at,
        )

    # -- Property 4: consume-before-transport enforcement -------------------
    def begin_consumption(self, logical_request_key: str, reservation_token: uuid.UUID, actor: str) -> None:
        """Durably commit CONSUMED *before* the caller is allowed to transport.

        Callers must not attempt the actual provider call until this method
        returns without raising -- the commit below is the only authority
        that a paid call is allowed to happen, and it happens exactly once
        per logical_request_key because of the UNIQUE key and state guard.
        """
        now = datetime.now(timezone.utc)
        with self._conn.cursor() as cur:
            cur.execute(
                """
                UPDATE wow_reviewer_quota.reservation
                   SET state = 'CONSUMED', consumed_at = %s
                 WHERE logical_request_key = %s AND state = 'RESERVED'
                   AND reservation_token = %s AND expires_at > %s
                RETURNING window_key
                """,
                (now, logical_request_key, reservation_token, now),
            )
            row = cur.fetchone()
            if row is None:
                self._conn.rollback()
                raise StaleTokenError(
                    f"{logical_request_key} is not an active RESERVED reservation for this token"
                )
            cur.execute(
                """
                UPDATE wow_reviewer_quota.quota_window
                   SET consumed_count = consumed_count + 1
                 WHERE window_key = %s
                """,
                (row[0],),
            )
            self._audit(cur, logical_request_key, "CONSUME_BEGIN", actor, {})
        self._conn.commit()

    # -- Property 7: durable quarantine of uncertain outcomes ---------------
    def mark_uncertain_outcome(self, logical_request_key: str, actor: str, detail: dict[str, Any]) -> None:
        """Record that a CONSUMED call's outcome is unknown (timeout, crash).

        This never transitions back to RESERVED. The only path out of
        UNKNOWN_QUARANTINE is ``reconcile_quarantine`` by an auditor.
        """
        now = datetime.now(timezone.utc)
        with self._conn.cursor() as cur:
            cur.execute(
                """
                UPDATE wow_reviewer_quota.reservation
                   SET state = 'UNKNOWN_QUARANTINE', quarantined_at = %s
                 WHERE logical_request_key = %s AND state = 'CONSUMED'
                RETURNING logical_request_key
                """,
                (now, logical_request_key),
            )
            if cur.fetchone() is None:
                self._conn.rollback()
                raise NotConsumableError(
                    f"{logical_request_key} is not CONSUMED; cannot quarantine"
                )
            self._audit(cur, logical_request_key, "QUARANTINE_UNCERTAIN", actor, detail)
        self._conn.commit()

    # -- Property 5 & 6: recovery of provably-unsent reservations -----------
    def recover_unsent(self, logical_request_key: str, actor: str) -> None:
        """Release quota for a reservation that expired *before* consumption.

        Property 5: the ``expired_implies_never_consumed`` CHECK constraint
        is the proof obligation -- this can only succeed for a row that is
        still RESERVED and past expiry, i.e. one whose consumed_at is
        necessarily NULL. A CONSUMED or UNKNOWN_QUARANTINE row is invisible
        to this method; it is not "unsent" and must go through
        ``reconcile_quarantine`` instead (never an automatic retry).
        """
        now = datetime.now(timezone.utc)
        with self._conn.cursor() as cur:
            cur.execute(
                """
                UPDATE wow_reviewer_quota.reservation
                   SET state = 'EXPIRED'
                 WHERE logical_request_key = %s AND state = 'RESERVED' AND expires_at <= %s
                RETURNING window_key
                """,
                (logical_request_key, now),
            )
            row = cur.fetchone()
            if row is None:
                self._conn.rollback()
                raise NotRecoverableError(
                    f"{logical_request_key} is not a provably-unsent expired reservation"
                )
            cur.execute(
                """
                UPDATE wow_reviewer_quota.quota_window
                   SET reserved_count = reserved_count - 1
                 WHERE window_key = %s
                """,
                (row[0],),
            )
            self._audit(cur, logical_request_key, "RECOVER_UNSENT", actor, {})
        self._conn.commit()

    def release(self, logical_request_key: str, reservation_token: uuid.UUID, actor: str) -> None:
        """Voluntary release of a still-RESERVED, not-yet-consumed attempt."""
        with self._conn.cursor() as cur:
            cur.execute(
                """
                UPDATE wow_reviewer_quota.reservation
                   SET state = 'RELEASED'
                 WHERE logical_request_key = %s AND state = 'RESERVED' AND reservation_token = %s
                RETURNING window_key
                """,
                (logical_request_key, reservation_token),
            )
            row = cur.fetchone()
            if row is None:
                self._conn.rollback()
                raise StaleTokenError(f"{logical_request_key} is not an active reservation for this token")
            cur.execute(
                "UPDATE wow_reviewer_quota.quota_window SET reserved_count = reserved_count - 1 WHERE window_key = %s",
                (row[0],),
            )
            self._audit(cur, logical_request_key, "RELEASE", actor, {})
        self._conn.commit()

    # -- Property 10: authenticated administrative reconciliation -----------
    def reconcile_quarantine(
        self,
        logical_request_key: str,
        *,
        resolved_by: str,
        resolution: Literal["CONFIRMED_UNUSED", "CONFIRMED_BILLED", "UNRESOLVED_CLOSED"],
        reason: str,
    ) -> None:
        """Close out an UNKNOWN_QUARANTINE row. Never reopens it for reuse.

        This is a record of fact, not a retry mechanism: no branch of this
        method ever sets state back to RESERVED or CONSUMED.
        """
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT state FROM wow_reviewer_quota.reservation WHERE logical_request_key = %s FOR UPDATE",
                (logical_request_key,),
            )
            row = cur.fetchone()
            if row is None or row[0] != "UNKNOWN_QUARANTINE":
                self._conn.rollback()
                raise NotConsumableError(f"{logical_request_key} is not in UNKNOWN_QUARANTINE")
            cur.execute(
                """
                INSERT INTO wow_reviewer_quota.quarantine_resolution
                    (logical_request_key, resolved_by, resolution, reason)
                VALUES (%s, %s, %s, %s)
                """,
                (logical_request_key, resolved_by, resolution, reason),
            )
            self._audit(
                cur,
                logical_request_key,
                "RECONCILE_QUARANTINE",
                resolved_by,
                {"resolution": resolution, "reason": reason},
            )
        self._conn.commit()

    def get(self, logical_request_key: str) -> Reservation | None:
        with self._conn.cursor() as cur:
            cur.execute(
                """
                SELECT logical_request_key, provider, project_scope, window_key,
                       state, reservation_token, attempt_count, expires_at
                  FROM wow_reviewer_quota.reservation
                 WHERE logical_request_key = %s
                """,
                (logical_request_key,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return Reservation(*row)

    @staticmethod
    def _audit(cur: Any, logical_request_key: str, event: str, actor: str, detail: dict[str, Any]) -> None:
        import json

        cur.execute(
            """
            INSERT INTO wow_reviewer_quota.audit_log (logical_request_key, event, actor, detail)
            VALUES (%s, %s, %s, %s)
            """,
            (logical_request_key, event, actor, json.dumps(detail)),
        )
