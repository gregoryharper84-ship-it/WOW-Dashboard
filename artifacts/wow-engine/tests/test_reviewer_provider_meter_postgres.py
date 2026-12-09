"""#2136 Phase B1 -- the shared reviewer provider meter against the REAL ledger.

Runs in the same isolated ephemeral-PostgreSQL lane as the ledger itself
(.github/workflows/wow-v17-reviewer-quota-ledger-postgres-proof.yml) with the
same three real role DSNs. No network: the meter is driven directly with
admit()/Ticket.finish(), exactly as wow_simple_security_review.request_json
drives it around every provider request from both reviewer entrypoints.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "artifacts" / "wow-engine" / "v17"))
sys.path.insert(0, str(ROOT / ".github" / "scripts"))

psycopg = pytest.importorskip("psycopg")

import wow_reviewer_provider_meter as meter  # noqa: E402
from reviewer_provider_quota_ledger import ReviewerProviderQuotaLedger  # noqa: E402

ADMIN_DSN = os.environ.get("WOW_REVIEWER_QUOTA_TEST_DSN")
CONTROLLER_DSN = os.environ.get("WOW_REVIEWER_QUOTA_CONTROLLER_DSN")
AUDITOR_DSN = os.environ.get("WOW_REVIEWER_QUOTA_AUDITOR_DSN")

pytestmark = pytest.mark.skipif(
    not (ADMIN_DSN and CONTROLLER_DSN and AUDITOR_DSN),
    reason="real-PostgreSQL proof runs only in the wow-v17-reviewer-quota-ledger-postgres-proof CI lane",
)

REVIEWER = "wow-v17-simple-security-review"
GEMINI = "gemini-generative-api"
INFER = meter.ProviderCall(GEMINI, meter.INFERENCE, "gemini-3.5-flash")
CATALOG = meter.ProviderCall(GEMINI, meter.CATALOG, "")


@pytest.fixture()
def admin_conn():
    conn = psycopg.connect(ADMIN_DSN, autocommit=False)
    with conn.cursor() as cur:
        cur.execute(
            "TRUNCATE wow_reviewer_quota.quarantine_resolution, wow_reviewer_quota.audit_log, "
            "wow_reviewer_quota.reservation, wow_reviewer_quota.quota_window, "
            "wow_reviewer_quota.provider_scope_lock"
        )
    conn.commit()
    meter.bind(reviewer=REVIEWER, policy="review-contract-v2", pr=2935,
               head_sha="a" * 40, base_sha="b" * 40, diff_digest="c" * 64)
    yield conn
    meter.unbind()
    conn.close()


@pytest.fixture()
def auditor(admin_conn):
    conn = psycopg.connect(AUDITOR_DSN, autocommit=False)
    yield ReviewerProviderQuotaLedger(conn)
    conn.close()


def _window(auditor, kind, limit, key=None):
    now = datetime.now(timezone.utc)
    auditor.ensure_quota_window(key or f"{kind}-w", GEMINI, f"{REVIEWER}:{kind}",
                                now - timedelta(seconds=1), now + timedelta(hours=1), limit)


def _row(admin_conn, sql, params=()):
    with admin_conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    admin_conn.commit()
    return row


def _refusal(call, p="x"):
    with pytest.raises(meter.MeterRefused) as info:
        meter.admit(call, {"generationConfig": {"maxOutputTokens": 64}, "p": p})
    return str(info.value)


def test_definite_outcome_completes_and_accounts(admin_conn, auditor):
    _window(auditor, "inference", 5)
    ticket = meter.admit(INFER, {"generationConfig": {"maxOutputTokens": 64}, "p": "payload"})
    state = _row(admin_conn, "SELECT state FROM wow_reviewer_quota.reservation WHERE logical_request_key = %s",
                 (ticket.logical_request_key,))
    assert state == ("CONSUMED",), "consumption must be committed before transport"
    ticket.finish(definite=True)
    assert _row(admin_conn, "SELECT state, attempt_count FROM wow_reviewer_quota.reservation "
                            "WHERE logical_request_key = %s", (ticket.logical_request_key,)) == ("COMPLETED", 1)
    # 20261204 accounting: the reserve is returned once the request is spent
    # (reserved_count is "outstanding", not "ever charged"); the spend stays.
    assert _row(admin_conn, "SELECT reserved_count, consumed_count FROM wow_reviewer_quota.quota_window "
                            "WHERE window_key = 'inference-w'") == (0, 1), (
        "a completed review must not keep holding a reservation slot")
    (detail,) = _row(admin_conn, "SELECT detail FROM wow_reviewer_quota.audit_log "
                                 "WHERE logical_request_key = %s AND event = 'RESERVE'", (ticket.logical_request_key,))
    assert (detail["reviewer"], detail["pr"], detail["head_sha"], detail["model"]) == (
        REVIEWER, "2935", "a" * 40, "gemini-3.5-flash")
    assert detail["entitlement"] == GEMINI + ":unlabeled"


def test_uncertain_outcome_quarantines_and_circuit_opens_at_threshold(admin_conn, auditor):
    _window(auditor, "inference", 10)
    for i in range(3):
        meter.admit(INFER, {"generationConfig": {"maxOutputTokens": 64}, "p": i}).finish(definite=False, reason="PROVIDER_TRANSPORT")
    assert _row(admin_conn, "SELECT count(*) FROM wow_reviewer_quota.reservation "
                            "WHERE state = 'UNKNOWN_QUARANTINE'") == (3,)
    assert _refusal(INFER, "p-next") == "PROVIDER_QUOTA_CIRCUIT_OPEN"


def test_catalog_and_inference_budgets_are_independent(admin_conn, auditor):
    _window(auditor, "inference", 1)
    _window(auditor, "catalog", 5)
    meter.admit(INFER, {"generationConfig": {"maxOutputTokens": 64}, "p": "one"}).finish(definite=True)
    assert _refusal(INFER, "two") == "PROVIDER_QUOTA_EXHAUSTED"
    meter.admit(CATALOG, None).finish(definite=True)


def test_no_window_for_scope_fails_closed(admin_conn, auditor):
    _window(auditor, "catalog", 5)
    assert _refusal(INFER) == "PROVIDER_QUOTA_WINDOW_UNAVAILABLE"


def test_zero_limit_window_admits_nothing(admin_conn, auditor):
    _window(auditor, "inference", 0)
    assert _refusal(INFER) == "PROVIDER_QUOTA_EXHAUSTED"


def test_second_call_while_first_in_flight_is_refused(admin_conn, auditor):
    _window(auditor, "inference", 5)
    first = meter.admit(INFER, {"generationConfig": {"maxOutputTokens": 64}, "p": "first"})
    assert _refusal(INFER, "second") == "PROVIDER_QUOTA_SCOPE_IN_FLIGHT"
    first.finish(definite=True)
    meter.admit(INFER, {"generationConfig": {"maxOutputTokens": 64}, "p": "second"}).finish(definite=True)


def test_sweep_recovers_an_expired_unsent_reservation_instead_of_wedging(admin_conn, auditor):
    _window(auditor, "inference", 5)
    controller = ReviewerProviderQuotaLedger(psycopg.connect(CONTROLLER_DSN, autocommit=False))
    orphan = controller.reserve(
        repo=meter.REPO, pr="crashed", head_sha="x", base_sha="y", diff_digest="z", reviewer=REVIEWER,
        provider=GEMINI, project_scope=f"{REVIEWER}:inference", model="m", policy="p",
        payload_digest="q", entitlement="e", window_key="inference-w", ttl_seconds=0)
    controller._conn.close()
    meter.admit(INFER, {"generationConfig": {"maxOutputTokens": 64}, "p": "after-crash"}).finish(definite=True)
    assert _row(admin_conn, "SELECT state FROM wow_reviewer_quota.reservation WHERE logical_request_key = %s",
                (orphan.logical_request_key,)) == ("EXPIRED",)


def test_unreachable_ledger_refuses(admin_conn, monkeypatch):
    monkeypatch.setenv(meter.LEDGER_DSN_ENV, "postgresql://wow_quota_controller:x@127.0.0.1:1/none")
    assert _refusal(INFER) == "PROVIDER_QUOTA_LEDGER_UNAVAILABLE"


def test_inference_usage_reaches_the_window_totals(admin_conn, auditor):
    _window(auditor, "inference", 5)
    ticket = meter.admit(INFER, {"generationConfig": {"maxOutputTokens": 2048}})
    ticket.finish(definite=True, response={"usageMetadata": {
        "promptTokenCount": 4000, "candidatesTokenCount": 250, "thoughtsTokenCount": 750}})
    assert _row(admin_conn, "SELECT input_tokens_used, output_tokens_used FROM wow_reviewer_quota.quota_window "
                            "WHERE window_key = 'inference-w'") == (4000, 1000)


def test_completion_returns_the_reserve_but_never_refunds_the_budget(admin_conn, auditor):
    """A done review stops holding a reserve; it does not get its unit back.

    The window funds exactly ``limit`` provider requests: under the previous
    accounting the gate counted charges that were never refunded once sent, so
    N charges meant N requests. Counting outstanding + consumed must admit the
    same N requests and no more -- a third request in a limit-2 window is
    refused while reserved_count reads 0, which is the whole point of the two
    separate counters.
    """
    _window(auditor, "inference", 2)
    for payload in ("first", "second"):
        meter.admit(INFER, {"generationConfig": {"maxOutputTokens": 64}, "p": payload}).finish(definite=True)
        assert _row(admin_conn, "SELECT reserved_count FROM wow_reviewer_quota.quota_window "
                                "WHERE window_key = 'inference-w'") == (0,), (
            "an outstanding reserve must be released as soon as the request is consumed")
    assert _refusal(INFER, "third") == "PROVIDER_QUOTA_EXHAUSTED"
    assert _row(admin_conn, "SELECT reserved_count, consumed_count FROM wow_reviewer_quota.quota_window "
                            "WHERE window_key = 'inference-w'") == (0, 2)


def test_admission_judges_outstanding_plus_spent(admin_conn, auditor):
    """Spend blocks admission even when no reservation is outstanding.

    A window whose old-style ``reserved_count`` had already been given back
    would look roomy to a gate that reads reserved_count alone; the sum is
    what keeps the window from funding more than ``limit`` requests.
    """
    _window(auditor, "inference", 3)
    with admin_conn.cursor() as cur:
        cur.execute("UPDATE wow_reviewer_quota.quota_window "
                    "SET reserved_count = 2, consumed_count = 0 WHERE window_key = 'inference-w'")
    admin_conn.commit()
    meter.admit(INFER, {"generationConfig": {"maxOutputTokens": 64}, "p": "one"}).finish(definite=True)
    assert _refusal(INFER, "two") == "PROVIDER_QUOTA_EXHAUSTED"
    assert _row(admin_conn, "SELECT reserved_count, consumed_count FROM wow_reviewer_quota.quota_window "
                            "WHERE window_key = 'inference-w'") == (2, 1)


def test_unbounded_inference_never_touches_the_ledger(admin_conn, auditor):
    _window(auditor, "inference", 5)
    with pytest.raises(meter.MeterRefused) as info:
        meter.admit(INFER, {"generationConfig": {}})
    assert str(info.value) == "PROVIDER_QUOTA_OUTPUT_UNBOUNDED"
    assert _row(admin_conn, "SELECT count(*) FROM wow_reviewer_quota.reservation") == (0,)
