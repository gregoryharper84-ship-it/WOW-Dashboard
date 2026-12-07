#!/usr/bin/env python3
"""Shared provider quota meter for BOTH reviewer entrypoints (#2136 Phase B1).

wow_simple_security_review.request_json is the only HTTP path that either
reviewer (wow_simple_security_review.py, wow_v28_gemini_qa_bridge.py) uses to
reach a model provider. It calls classify() and admit() before every
non-GitHub request and Ticket.finish() after it, so admission and accounting
are identical for both entrypoints by construction.

Admission is consume-before-transport against the reviewer quota ledger
(artifacts/wow-engine/v17/reviewer_provider_quota_ledger.py): reserve, then
begin_consumption is committed before a single byte is sent. Model-catalog
and inference requests are separate quota scopes ("<reviewer>:catalog" and
"<reviewer>:inference"), each with its own auditor-provisioned window.

Fail closed: no bound review identity, no ledger DSN, no driver, an
unreachable ledger, no active quota window, an unclassified endpoint, or any
ledger refusal raises MeterRefused and nothing is sent. Outcomes: a definite
provider response (2xx or a typed HTTP/body error) marks the reservation
COMPLETED; anything else (timeout, reset, crash) quarantines it as an
uncertain outcome. Nothing here retries.

Phase B2: every inference request must carry an explicit output-token cap
(Anthropic max_tokens / Gemini generationConfig.maxOutputTokens) no higher
than OUTPUT_TOKEN_CEILING, or it is refused before admission. The provider's
reported input/output tokens from a successful inference response are
recorded with its completion; missing or malformed usage is never invented.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

LEDGER_DSN_ENV = "WOW_REVIEWER_QUOTA_CONTROLLER_DSN"
# Optional non-secret label for the credential generation backing a call (set
# it when rotating a key). The meter never reads, hashes or stores a key.
ENTITLEMENT_LABEL_ENV = "WOW_REVIEWER_ENTITLEMENT_LABEL"
# Hard ceiling for any single request's output-token cap. The owner may LOWER
# the effective ceiling with this variable (never raise it); a malformed value
# fails closed to zero, refusing every inference request.
OUTPUT_TOKEN_CEILING = 16384
MAX_OUTPUT_TOKENS_ENV = "WOW_REVIEWER_MAX_OUTPUT_TOKENS"
REPO = "gregoryharper84-ship-it/WOW-Dashboard"
CATALOG = "catalog"
INFERENCE = "inference"
RESERVATION_TTL_SECONDS = 60
LEDGER_CONNECT_TIMEOUT_SECONDS = 10
# A CONSUMED row older than this outlived any bounded transport (the longest
# socket timeout is 600s), so the process that sent it died mid-call and the
# outcome is unknown: it is quarantined, never assumed unsent.
STALE_CONSUMED_SECONDS = 900
_LEDGER_DIR = Path(__file__).resolve().parents[2] / "artifacts" / "wow-engine" / "v17"
_GEMINI_MODELS = "https://generativelanguage.googleapis.com/v1beta/models"

# Ledger errcode -> typed refusal. Unknown codes map to PROVIDER_QUOTA_REFUSED.
_REFUSALS = {
    "WOW02": "PROVIDER_QUOTA_WINDOW_UNAVAILABLE",
    "WOW03": "PROVIDER_QUOTA_WINDOW_UNAVAILABLE",
    "WOW04": "PROVIDER_QUOTA_WINDOW_SCOPE_MISMATCH",
    "WOW05": "PROVIDER_QUOTA_DUPLICATE_IN_FLIGHT",
    "WOW06": "PROVIDER_QUOTA_EXHAUSTED",
    "WOW07": "PROVIDER_QUOTA_RESERVATION_STALE",
    "WOW11": "PROVIDER_QUOTA_SCOPE_IN_FLIGHT",
    "WOW12": "PROVIDER_QUOTA_CIRCUIT_OPEN",
}


class MeterRefused(Exception):
    """Typed admission refusal. Raised before any provider byte is sent.

    The message stays the only thing a caller must read. The optional evidence
    says which gate refused (ledger errcode, provider, scope kind, window key)
    so a published HOLD can name the real reason instead of a generic review
    failure. Evidence is non-secret and bounded; empty fields are omitted.
    """

    def __init__(self, *args, provider: str = "", kind: str = "",
                 window_key: str = "", ledger_errcode: str = ""):
        super().__init__(*args)
        self.provider, self.kind = provider, kind
        self.window_key, self.ledger_errcode = window_key, ledger_errcode

    def evidence(self) -> dict[str, str]:
        pairs = {"provider": self.provider, "kind": self.kind,
                 "window_key": self.window_key, "ledger_errcode": self.ledger_errcode}
        return {key: str(value) for key, value in pairs.items() if value}


@dataclass(frozen=True)
class ReviewIdentity:
    reviewer: str
    policy: str
    pr: str
    head_sha: str
    base_sha: str
    diff_digest: str


@dataclass(frozen=True)
class ProviderCall:
    provider: str
    kind: str
    model: str


_identity: ReviewIdentity | None = None


def bind(*, reviewer, policy, pr, head_sha, base_sha, diff_digest) -> None:
    """Bind the exact review identity every later provider call is metered under."""
    global _identity
    _identity = ReviewIdentity(reviewer=str(reviewer or ""), policy=str(policy or ""),
                               pr=str(pr or ""), head_sha=str(head_sha or ""),
                               base_sha=str(base_sha or ""), diff_digest=str(diff_digest or ""))


def unbind() -> None:
    global _identity
    _identity = None


def classify(url, data):
    """None only for GitHub API calls; every other endpoint is metered or refused."""
    if url.startswith("https://api.github.com/"):
        return None
    if url == "https://api.anthropic.com/v1/messages" and data is not None:
        model = data.get("model") if isinstance(data, dict) else None
        return ProviderCall("anthropic-claude-api", INFERENCE, model if isinstance(model, str) else "")
    if url == "https://api.anthropic.com/v1/models?limit=1000" and data is None:
        return ProviderCall("anthropic-claude-api", CATALOG, "")
    if url == _GEMINI_MODELS + "?pageSize=1000" and data is None:
        return ProviderCall("gemini-generative-api", CATALOG, "")
    if url.startswith(_GEMINI_MODELS + "/"):
        name = url[len(_GEMINI_MODELS) + 1:]
        if name.endswith(":generateContent") and data is not None:
            return ProviderCall("gemini-generative-api", INFERENCE, name[:-len(":generateContent")])
        if data is None and name and not any(ch in name for ch in ":/?"):
            return ProviderCall("gemini-generative-api", CATALOG, name)
    raise MeterRefused("PROVIDER_QUOTA_ENDPOINT_UNCLASSIFIED")


def _output_ceiling():
    raw = os.environ.get(MAX_OUTPUT_TOKENS_ENV, "").strip()
    if not raw:
        return OUTPUT_TOKEN_CEILING
    try:
        return max(0, min(int(raw), OUTPUT_TOKEN_CEILING))
    except ValueError:
        return 0


def _require_bounded_output(call, data):
    if call.kind != INFERENCE:
        return
    cap = None
    if isinstance(data, dict):
        if call.provider == "anthropic-claude-api":
            cap = data.get("max_tokens")
        else:
            config = data.get("generationConfig")
            cap = config.get("maxOutputTokens") if isinstance(config, dict) else None
    if type(cap) is not int or cap < 1 or cap > _output_ceiling():
        raise MeterRefused("PROVIDER_QUOTA_OUTPUT_UNBOUNDED")


def _count(value):
    return value if type(value) is int and value >= 0 else None


def usage_from(call, response):
    """Provider-reported (input_tokens, output_tokens) for a successful
    inference response, or None when absent or malformed."""
    if call.kind != INFERENCE or not isinstance(response, dict):
        return None
    if call.provider == "anthropic-claude-api":
        usage = response.get("usage")
        if not isinstance(usage, dict):
            return None
        parts = [_count(usage.get("input_tokens")), _count(usage.get("output_tokens")),
                 _count(usage.get("cache_creation_input_tokens", 0)),
                 _count(usage.get("cache_read_input_tokens", 0))]
        if None in parts:
            return None
        return parts[0] + parts[2] + parts[3], parts[1]
    usage = response.get("usageMetadata")
    if not isinstance(usage, dict):
        return None
    # Gemini bills thinking tokens as output.
    parts = [_count(usage.get("promptTokenCount")), _count(usage.get("candidatesTokenCount", 0)),
             _count(usage.get("thoughtsTokenCount", 0))]
    if None in parts:
        return None
    return parts[0], parts[1] + parts[2]


def serialize(data):
    """The exact request bytes sent (and digested): one rule for both."""
    return b"" if data is None else json.dumps(data, separators=(",", ":")).encode()


def _entitlement(provider):
    label = os.environ.get(ENTITLEMENT_LABEL_ENV, "").strip()
    return provider + ":" + (label[:80] if label else "unlabeled")


def _open_ledger():
    dsn = os.environ.get(LEDGER_DSN_ENV, "")
    if not dsn:
        raise MeterRefused("PROVIDER_QUOTA_LEDGER_UNAVAILABLE")
    try:
        import psycopg
        if str(_LEDGER_DIR) not in sys.path:
            sys.path.insert(0, str(_LEDGER_DIR))
        import reviewer_provider_quota_ledger as ledger_module
        conn = psycopg.connect(dsn, autocommit=False, connect_timeout=LEDGER_CONNECT_TIMEOUT_SECONDS)
    except Exception:
        # `from None`: never chain an exception that could carry the DSN.
        raise MeterRefused("PROVIDER_QUOTA_LEDGER_UNAVAILABLE") from None
    return ledger_module, conn


def _quiet(fn, *args):
    try:
        fn(*args)
    except Exception:
        pass


def _sweep(mod, conn, ledger, provider, scope):
    """Unwedge this scope: recover provably-unsent expired reservations and
    quarantine CONSUMED rows whose sender must have died mid-call."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT logical_request_key, state FROM wow_reviewer_quota.reservation "
            "WHERE provider = %s AND project_scope = %s AND ("
            " (state = 'RESERVED' AND expires_at <= clock_timestamp()) OR"
            " (state = 'CONSUMED' AND consumed_at <= clock_timestamp() - make_interval(secs => %s)))",
            (provider, scope, STALE_CONSUMED_SECONDS),
        )
        rows = cur.fetchall()
    conn.commit()
    for key, state in rows:
        try:
            if state == "RESERVED":
                ledger.recover_unsent(key)
            else:
                ledger.mark_uncertain_outcome(key, {"reason": "STALE_CONSUMED_SWEEP"})
        except mod.QuotaLedgerError:
            pass  # another session moved it first; the ledger re-checked under lock


def _active_window(conn, provider, scope):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT window_key FROM wow_reviewer_quota.quota_window "
            "WHERE provider = %s AND project_scope = %s "
            "AND window_start <= clock_timestamp() AND window_end > clock_timestamp() "
            "ORDER BY window_end, window_key LIMIT 1",
            (provider, scope),
        )
        row = cur.fetchone()
    conn.commit()
    return row[0] if row else None


class Ticket:
    """A committed CONSUMED reservation for exactly one provider request."""

    def __init__(self, ledger, conn, logical_request_key, call):
        self._ledger, self._conn, self.logical_request_key = ledger, conn, logical_request_key
        self._call = call
        self._done = False

    def finish(self, *, definite, reason="", response=None):
        if self._done:
            return
        self._done = True
        try:
            usage = usage_from(self._call, response) if definite else None
            if usage is not None:
                self._ledger.complete_with_usage(self.logical_request_key, *usage)
            elif definite:
                if self._call.kind == INFERENCE and response is not None:
                    print("PROVIDER_USAGE_UNREPORTED", file=sys.stderr)
                self._ledger.mark_completed(self.logical_request_key)
            else:
                self._ledger.mark_uncertain_outcome(
                    self.logical_request_key, {"reason": reason or "TRANSPORT_OUTCOME_UNKNOWN"})
        except Exception:
            # The request already happened. The row stays CONSUMED, which keeps
            # this scope blocked until _sweep quarantines it. Never retried.
            print("PROVIDER_QUOTA_FINALIZE_FAILED", file=sys.stderr)
        finally:
            _quiet(self._conn.close)


def admit(call, data):
    """Reserve and commit consumption for one provider request, or refuse."""
    _require_bounded_output(call, data)
    body = serialize(data)
    identity = _identity
    if identity is None:
        raise MeterRefused("PROVIDER_QUOTA_CONTEXT_UNBOUND")
    mod, conn = _open_ledger()
    window_key = ""
    try:
        ledger = mod.ReviewerProviderQuotaLedger(conn)
        scope = identity.reviewer + ":" + call.kind
        _sweep(mod, conn, ledger, call.provider, scope)
        window_key = _active_window(conn, call.provider, scope)
        if window_key is None:
            raise MeterRefused("PROVIDER_QUOTA_WINDOW_UNAVAILABLE",
                               provider=call.provider, kind=call.kind)
        reservation = ledger.reserve(
            repo=REPO, pr=identity.pr, head_sha=identity.head_sha, base_sha=identity.base_sha,
            diff_digest=identity.diff_digest, reviewer=identity.reviewer, provider=call.provider,
            project_scope=scope, model=call.model, policy=identity.policy,
            payload_digest=hashlib.sha256(body or b"").hexdigest(),
            entitlement=_entitlement(call.provider),
            window_key=window_key, ttl_seconds=RESERVATION_TTL_SECONDS,
        )
        try:
            ledger.begin_consumption(reservation.logical_request_key, reservation.reservation_token)
        except mod.QuotaLedgerError:
            _quiet(ledger.release, reservation.logical_request_key, reservation.reservation_token)
            raise
    except MeterRefused:
        _quiet(conn.close)
        raise
    except mod.QuotaLedgerError as exc:
        _quiet(conn.close)
        raise MeterRefused(_REFUSALS.get(exc.errcode, "PROVIDER_QUOTA_REFUSED"),
                           provider=call.provider, kind=call.kind,
                           window_key=window_key, ledger_errcode=exc.errcode) from None
    except Exception:
        _quiet(conn.close)
        raise MeterRefused("PROVIDER_QUOTA_LEDGER_UNAVAILABLE") from None
    return Ticket(ledger, conn, reservation.logical_request_key, call)
