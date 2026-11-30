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
consumed or ambiguous-outcome request is never retried automatically --
recovery of those requires a distinct, explicitly authenticated
administrative reconciliation action logged to an append-only audit trail.

Hardening pass (2026-11-30): every state transition below is a thin wrapper
around a SECURITY DEFINER PostgreSQL function (see the migration). This
module holds *no* enforcement authority itself -- the enforcement lives in
the database, under roles this module's own connection may not even be
granted to bypass. A connection authenticated as wow_quota_controller has no
UPDATE grant on any of these tables; it can only EXECUTE the functions below,
and those functions are the only place `session_user` (the real, server
-verified identity) is written to the audit log.

Schema: artifacts/wow-engine/migrations/20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

try:  # pragma: no cover - exercised only when psycopg is installed
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None  # type: ignore[assignment]


State = Literal["RESERVED", "CONSUMED", "RELEASED", "EXPIRED", "UNKNOWN_QUARANTINE"]

# Maps the ERRCODE each SQL function raises to a typed Python exception.
# Keeping this as data (rather than scattered try/except per call site)
# means adding a new typed failure is a one-line change, not a new
# exception-handling branch at every call site.
_ERRCODE_TO_EXCEPTION: dict[str, type["QuotaLedgerError"]] = {}


class QuotaLedgerError(Exception):
    """Base error for all ledger rejections. Never silently swallowed."""

    errcode: str = ""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if cls.errcode:
            _ERRCODE_TO_EXCEPTION[cls.errcode] = cls


class ScopeLockUnavailableError(QuotaLedgerError):
    errcode = "WOW01"


class QuotaWindowNotFoundError(QuotaLedgerError):
    errcode = "WOW02"


class QuotaWindowNotActiveError(QuotaLedgerError):
    """Reservation/consumption attempted outside the window's own
    [window_start, window_end) interval."""

    errcode = "WOW03"


class QuotaWindowScopeMismatchError(QuotaLedgerError):
    errcode = "WOW04"


class DuplicateReservationError(QuotaLedgerError):
    """A logical_request_key already has a live (non-terminal) reservation,
    including the case where two sessions raced the same brand-new key."""

    errcode = "WOW05"


class QuotaExhaustedError(QuotaLedgerError):
    errcode = "WOW06"


class StaleTokenError(QuotaLedgerError):
    """The caller presented a reservation_token that is no longer current,
    or the reservation is not in a state eligible for this transition."""

    errcode = "WOW07"


class NotConsumableError(QuotaLedgerError):
    errcode = "WOW08"


class NotRecoverableError(QuotaLedgerError):
    errcode = "WOW09"


class AuditorIdentityRequiredError(QuotaLedgerError):
    """Raised server-side if a non-auditor session calls reconcile."""

    errcode = "WOW10"


def _raise_for_errcode(exc: "psycopg.errors.Error") -> None:
    sqlstate = getattr(exc, "sqlstate", None)
    cls = _ERRCODE_TO_EXCEPTION.get(sqlstate or "")
    if cls is not None:
        raise cls(str(exc).strip()) from exc
    raise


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


def canonical_request_key(
    *,
    repo: str,
    pr: str,
    head_sha: str,
    base_sha: str,
    diff_digest: str,
    reviewer: str,
    provider: str,
    project_scope: str,
    model: str,
    policy: str,
    entitlement: str,
    payload_digest: str,
) -> str:
    """Pure-Python mirror of fn_canonical_request_key, for callers that want
    to predict a key without a round trip. The database function is always
    the authoritative source of truth actually written to a reservation
    row; this must stay byte-for-byte identical to it (same concat_ws
    separator, same SHA-256 digest) or the two will silently diverge.
    """
    joined = "|".join(
        [repo, pr, head_sha, base_sha, diff_digest, reviewer, provider,
         project_scope, model, policy, entitlement, payload_digest]
    )
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


class ReviewerProviderQuotaLedger:
    """Thin RPC wrapper: every method is one call to a SECURITY DEFINER
    PostgreSQL function. This class holds no enforcement logic of its own
    -- that is the point. A direct SQL session authenticated as
    wow_quota_controller has the same capability this class exposes, no
    more: EXECUTE on these functions, SELECT on the tables, nothing else.
    """

    def __init__(self, conn: "psycopg.Connection[Any]") -> None:
        self._conn = conn

    def acquire_scope_lock(self, provider: str, project_scope: str, ttl_seconds: int) -> tuple[bool, int | None]:
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT locked, epoch FROM wow_reviewer_quota.fn_acquire_scope_lock(%s, %s, %s)",
                (provider, project_scope, ttl_seconds),
            )
            locked, epoch = cur.fetchone()
        self._conn.commit()
        return locked, epoch

    def renew_scope_lock(self, provider: str, project_scope: str, epoch: int, ttl_seconds: int) -> bool:
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT wow_reviewer_quota.fn_renew_scope_lock(%s, %s, %s, %s)",
                (provider, project_scope, epoch, ttl_seconds),
            )
            (renewed,) = cur.fetchone()
        self._conn.commit()
        return bool(renewed)

    def ensure_quota_window(
        self, window_key: str, provider: str, project_scope: str,
        window_start: datetime, window_end: datetime, limit_count: int,
    ) -> None:
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT wow_reviewer_quota.fn_ensure_quota_window(%s, %s, %s, %s, %s, %s)",
                (window_key, provider, project_scope, window_start, window_end, limit_count),
            )
        self._conn.commit()

    def reserve(
        self, *, logical_request_key: str, provider: str, project_scope: str,
        window_key: str, ttl_seconds: int, lock_ttl_seconds: int = 30,
    ) -> Reservation:
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT reservation_token, attempt_count, expires_at "
                    "FROM wow_reviewer_quota.fn_reserve(%s, %s, %s, %s, %s, %s)",
                    (logical_request_key, provider, project_scope, window_key, ttl_seconds, lock_ttl_seconds),
                )
                token, attempt_count, expires_at = cur.fetchone()
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover - _raise_for_errcode always raises
        self._conn.commit()
        return Reservation(
            logical_request_key=logical_request_key, provider=provider, project_scope=project_scope,
            window_key=window_key, state="RESERVED", reservation_token=token,
            attempt_count=attempt_count, expires_at=expires_at,
        )

    def begin_consumption(self, logical_request_key: str, reservation_token: uuid.UUID) -> None:
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT wow_reviewer_quota.fn_begin_consumption(%s, %s)",
                    (logical_request_key, reservation_token),
                )
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover
        self._conn.commit()

    def mark_uncertain_outcome(self, logical_request_key: str, detail: dict[str, Any]) -> None:
        import json

        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT wow_reviewer_quota.fn_mark_uncertain_outcome(%s, %s)",
                    (logical_request_key, json.dumps(detail)),
                )
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover
        self._conn.commit()

    def recover_unsent(self, logical_request_key: str) -> None:
        try:
            with self._conn.cursor() as cur:
                cur.execute("SELECT wow_reviewer_quota.fn_recover_unsent(%s)", (logical_request_key,))
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover
        self._conn.commit()

    def release(self, logical_request_key: str, reservation_token: uuid.UUID) -> None:
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT wow_reviewer_quota.fn_release(%s, %s)",
                    (logical_request_key, reservation_token),
                )
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover
        self._conn.commit()

    def reconcile_quarantine(
        self, logical_request_key: str, *,
        resolution: Literal["CONFIRMED_UNUSED", "CONFIRMED_BILLED", "UNRESOLVED_CLOSED"], reason: str,
    ) -> None:
        """Only succeeds if this connection's authenticated role is a
        member of wow_quota_auditor -- enforced inside fn_reconcile_quarantine
        via pg_has_role(session_user, ...), not by anything this class does.
        """
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT wow_reviewer_quota.fn_reconcile_quarantine(%s, %s, %s)",
                    (logical_request_key, resolution, reason),
                )
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover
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
