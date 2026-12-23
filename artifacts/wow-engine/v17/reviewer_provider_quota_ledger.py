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

Hardening pass 1: every state transition is a thin wrapper around a
SECURITY DEFINER PostgreSQL function. This module holds no enforcement
authority itself.

Hardening pass 2:
  - logical_request_key is computed server-side (fn_canonical_request_key /
    fn_reserve), never accepted as a caller-chosen string. `reserve()` now
    takes the raw identity fields plus a separate, renewable `entitlement`
    that is tracked but never enters the identity or any admission decision.
  - Quota-window provisioning requires the auditor identity -- the
    application-facing controller connection cannot create its own windows.
  - A circuit breaker (`circuit_open`) blocks new reservations for a
    provider/project once unresolved UNKNOWN_QUARANTINE outcomes reach a
    threshold, until an auditor reconciles them.

Schema: artifacts/wow-engine/migrations/20261130_reviewer_provider_quota_ledger_REVIEW_ONLY.sql
        + artifacts/wow-engine/migrations/20261201_reviewer_provider_quota_usage.sql (B2 usage)
        + artifacts/wow-engine/migrations/20261204_reviewer_provider_quota_outstanding_reservations.sql
          (reserved_count = outstanding, consumed_count = spent, admission on their sum)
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


# Must match the reservation_state_check constraint in the SQL schema exactly.
State = Literal["RESERVED", "CONSUMED", "COMPLETED", "RELEASED", "EXPIRED", "UNKNOWN_QUARANTINE"]

_ERRCODE_TO_EXCEPTION: dict[str, type["QuotaLedgerError"]] = {}


class QuotaLedgerError(Exception):
    """Base error for all ledger rejections. Never silently swallowed."""

    errcode: str = ""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if cls.errcode:
            _ERRCODE_TO_EXCEPTION[cls.errcode] = cls


class QuotaWindowNotFoundError(QuotaLedgerError):
    errcode = "WOW02"


class QuotaWindowNotActiveError(QuotaLedgerError):
    """Reservation/consumption attempted outside the window's own
    [window_start, window_end) interval -- including the case where the
    window ended while the caller was waiting on the admission lock."""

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
    errcode = "WOW07"


class NotConsumableError(QuotaLedgerError):
    errcode = "WOW08"


class NotRecoverableError(QuotaLedgerError):
    errcode = "WOW09"


class AuditorIdentityRequiredError(QuotaLedgerError):
    """Raised server-side when a non-auditor session calls an
    auditor-only function (quarantine reconciliation, quota-window
    provisioning)."""

    errcode = "WOW10"


class ScopeInFlightError(QuotaLedgerError):
    """A different logical_request_key already has a non-terminal
    reservation for this (provider, project_scope) -- only one durable
    in-flight operation per scope is allowed, across PRs/entrypoints."""

    errcode = "WOW11"


class UsageInvalidError(QuotaLedgerError):
    """Provider usage must be two non-negative integers (#2136 B2)."""

    errcode = "WOW13"


class CircuitOpenError(QuotaLedgerError):
    """Too many unresolved UNKNOWN_QUARANTINE outcomes for this provider/
    project; blocked until an auditor reconciles them."""

    errcode = "WOW12"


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
    *, repo: str, pr: str, head_sha: str, base_sha: str, diff_digest: str,
    reviewer: str, provider: str, project_scope: str, model: str,
    policy: str, payload_digest: str,
) -> str:
    """Pure-Python mirror of fn_canonical_request_key, for callers that want
    to predict a key without a round trip. Deliberately excludes
    entitlement: identity must survive an entitlement renewal, not change
    with it. Each field is hashed individually to a fixed 64-hex-char width
    before concatenation so no delimiter choice can create ambiguity. Must
    stay byte-for-byte identical to the SQL function or the two will
    silently diverge -- the SQL function is always the authoritative one
    actually written to a reservation row.
    """
    def _h(value: str) -> str:
        return hashlib.sha256((value or "").encode("utf-8")).hexdigest()

    joined = "".join(
        _h(v) for v in (repo, pr, head_sha, base_sha, diff_digest, reviewer,
                         provider, project_scope, model, policy, payload_digest)
    )
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


class ReviewerProviderQuotaLedger:
    """Thin RPC wrapper: every method is one call to a SECURITY DEFINER
    PostgreSQL function. This class holds no enforcement logic of its own.
    """

    def __init__(self, conn: "psycopg.Connection[Any]") -> None:
        self._conn = conn

    def acquire_scope_lock(self, provider: str, project_scope: str, ttl_seconds: int) -> tuple[bool, int | None]:
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT locked, epoch FROM wow_reviewer_quota.fn_acquire_scope_lock(%s, %s, %s)",
                    (provider, project_scope, ttl_seconds),
                )
                locked, epoch = cur.fetchone()
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover
        self._conn.commit()
        return locked, epoch

    def renew_scope_lock(self, provider: str, project_scope: str, epoch: int, ttl_seconds: int) -> bool:
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT wow_reviewer_quota.fn_renew_scope_lock(%s, %s, %s, %s)",
                    (provider, project_scope, epoch, ttl_seconds),
                )
                (renewed,) = cur.fetchone()
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover
        self._conn.commit()
        return bool(renewed)

    def ensure_quota_window(
        self, window_key: str, provider: str, project_scope: str,
        window_start: datetime, window_end: datetime, limit_count: int,
    ) -> None:
        """Requires an auditor-identity connection -- fn_ensure_quota_window
        rejects any other session server-side (AuditorIdentityRequiredError),
        and the controller role has no EXECUTE grant on it at all."""
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT wow_reviewer_quota.fn_ensure_quota_window(%s, %s, %s, %s, %s, %s)",
                    (window_key, provider, project_scope, window_start, window_end, limit_count),
                )
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover
        self._conn.commit()

    def circuit_open(self, provider: str, project_scope: str, threshold: int = 3) -> bool:
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT wow_reviewer_quota.fn_circuit_open(%s, %s, %s)",
                    (provider, project_scope, threshold),
                )
                (open_,) = cur.fetchone()
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover
        self._conn.commit()
        return bool(open_)

    def reserve(
        self, *, repo: str, pr: str, head_sha: str, base_sha: str, diff_digest: str,
        reviewer: str, provider: str, project_scope: str, model: str, policy: str,
        payload_digest: str, entitlement: str, window_key: str, ttl_seconds: int,
        circuit_threshold: int = 3,
    ) -> Reservation:
        """Computes logical_request_key server-side from the identity
        fields -- callers cannot choose or override it. `entitlement` is
        stored for audit/traceability only; it never affects identity or
        admission, so renewing it does not create a new operation. It is
        written to the append-only audit log, so it must be a non-secret
        identifier (e.g. a credential generation label), never a key."""
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT logical_request_key, reservation_token, attempt_count, expires_at "
                    "FROM wow_reviewer_quota.fn_reserve(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (repo, pr, head_sha, base_sha, diff_digest, reviewer, provider, project_scope,
                     model, policy, payload_digest, entitlement, window_key, ttl_seconds, circuit_threshold),
                )
                key, token, attempt_count, expires_at = cur.fetchone()
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover
        self._conn.commit()
        return Reservation(
            logical_request_key=key, provider=provider, project_scope=project_scope,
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

    def mark_completed(self, logical_request_key: str) -> None:
        """Closes out a known-good outcome. This is what frees the
        provider/project in-flight slot for a different operation --
        a CONSUMED row with an unknown outcome must use
        mark_uncertain_outcome instead."""
        try:
            with self._conn.cursor() as cur:
                cur.execute("SELECT wow_reviewer_quota.fn_mark_completed(%s)", (logical_request_key,))
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover
        self._conn.commit()

    def complete_with_usage(self, logical_request_key: str, input_tokens: int, output_tokens: int) -> None:
        """Closes a known-good outcome AND records the provider-reported token
        usage in the same transaction (#2136 B2). Write-once per attempt: only
        a CONSUMED reservation can complete."""
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT wow_reviewer_quota.fn_complete_with_usage(%s, %s, %s)",
                    (logical_request_key, input_tokens, output_tokens),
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
        """Read-only lookup. Always ends its transaction so a long-lived
        process never keeps a snapshot (or a stale transaction start time)
        open between ledger calls."""
        try:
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
        except psycopg.errors.Error as exc:
            self._conn.rollback()
            _raise_for_errcode(exc)
            raise  # pragma: no cover
        self._conn.commit()
        if row is None:
            return None
        return Reservation(*row)
