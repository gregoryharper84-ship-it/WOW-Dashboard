"""#2136 Phase B1: shared provider quota meter for both reviewer entrypoints.

Pins that every provider request either reviewer makes is admitted through
the quota ledger consume-before-transport, that catalog and inference are
separate scopes, that any missing or refusing ledger fails closed before the
network, and that only a definite provider response is marked COMPLETED.
Real-PostgreSQL behaviour of the same meter is covered by
artifacts/wow-engine/tests/test_reviewer_provider_meter_postgres.py.
"""
import hashlib
import importlib.util
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "artifacts" / "wow-engine" / "v17"))

import reviewer_provider_quota_ledger as ledger_lib  # noqa: E402
import wow_reviewer_provider_meter as meter  # noqa: E402

_spec = importlib.util.spec_from_file_location("meter_security_review", SCRIPTS / "wow_simple_security_review.py")
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)
_bspec = importlib.util.spec_from_file_location("meter_gemini_bridge", SCRIPTS / "wow_v28_gemini_qa_bridge.py")
bridge = importlib.util.module_from_spec(_bspec)
_bspec.loader.exec_module(bridge)

ANTHROPIC_MSG = "https://api.anthropic.com/v1/messages"
ANTHROPIC_CAT = "https://api.anthropic.com/v1/models?limit=1000"
GEMINI_CAT = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000"
GEMINI_GEN = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash:generateContent"
GEMINI_META = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash"
GITHUB = "https://api.github.com/repos/" + m.REPO + "/pulls/1"
SECRET_KEY = "AIza-not-a-real-key-but-treated-as-secret"
GEN_BODY = {"generationConfig": {"maxOutputTokens": 1024}}


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConn:
    def __init__(self, events, window="w-1", stale=()):
        self.events, self.window, self.stale, self.closed = events, window, list(stale), False
        self._last = None

    def cursor(self):
        conn = self

        class _Cur:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, params=()):
                conn._last = sql

            def fetchall(self):
                return conn.stale

            def fetchone(self):
                return (conn.window,) if conn.window else None
        return _Cur()

    def commit(self):
        pass

    def close(self):
        self.closed = True


class FakeLedger:
    reserve_error = None
    begin_error = None

    def __init__(self, conn):
        self.events = conn.events
        self.reserved = None

    def reserve(self, **kw):
        self.events.append(("reserve", kw))
        if FakeLedger.reserve_error:
            raise FakeLedger.reserve_error
        return ledger_lib.Reservation(
            logical_request_key="key-1", provider=kw["provider"], project_scope=kw["project_scope"],
            window_key=kw["window_key"], state="RESERVED", reservation_token="tok",
            attempt_count=1, expires_at=None)

    def begin_consumption(self, key, token):
        self.events.append(("begin_consumption", key))
        if FakeLedger.begin_error:
            raise FakeLedger.begin_error

    def release(self, key, token):
        self.events.append(("release", key))

    def mark_completed(self, key):
        self.events.append(("mark_completed", key))

    def complete_with_usage(self, key, input_tokens, output_tokens):
        self.events.append(("complete_with_usage", key, input_tokens, output_tokens))

    def mark_uncertain_outcome(self, key, detail):
        self.events.append(("mark_uncertain_outcome", key, detail))

    def recover_unsent(self, key):
        self.events.append(("recover_unsent", key))


class FakeModule:
    ReviewerProviderQuotaLedger = FakeLedger
    QuotaLedgerError = ledger_lib.QuotaLedgerError


class MeterTests(unittest.TestCase):
    def setUp(self):
        FakeLedger.reserve_error = None
        FakeLedger.begin_error = None
        self.events = []
        self.conn = FakeConn(self.events)
        self._open = patch.object(meter, "_open_ledger", side_effect=lambda: (FakeModule, self.conn))
        self._open.start()
        self.addCleanup(self._open.stop)
        meter.bind(reviewer="wow-v17-simple-security-review", policy="review-contract-v2",
                   pr=2935, head_sha="h" * 40, base_sha="b" * 40, diff_digest="d" * 64)
        self.addCleanup(meter.unbind)

    def _send(self, url, *, data=None, headers=None, outcome=None, reply=b'{"ok": true}'):
        def opener(*args, **kwargs):
            self.events.append(("network",))
            if outcome is not None:
                raise outcome
            return _Response(reply)
        with patch.object(m.HTTP_CLIENT, "open", side_effect=opener) as net:
            try:
                return m.request_json(url, data=data, headers=headers), net
            except Exception as exc:  # noqa: BLE001 - asserted by callers
                exc.network = net
                raise

    def names(self):
        return [e[0] for e in self.events]

    # -- classification ----------------------------------------------------
    def test_every_provider_endpoint_is_catalog_or_inference_and_github_is_not_metered(self):
        self.assertIsNone(meter.classify(GITHUB, None))
        self.assertEqual(meter.classify(ANTHROPIC_MSG, {"model": "claude-sonnet-4-6"}),
                         meter.ProviderCall("anthropic-claude-api", meter.INFERENCE, "claude-sonnet-4-6"))
        self.assertEqual(meter.classify(ANTHROPIC_CAT, None).kind, meter.CATALOG)
        self.assertEqual(meter.classify(GEMINI_CAT, None).kind, meter.CATALOG)
        self.assertEqual(meter.classify(GEMINI_META, None),
                         meter.ProviderCall("gemini-generative-api", meter.CATALOG, "gemini-3.5-flash"))
        self.assertEqual(meter.classify(GEMINI_GEN, {}),
                         meter.ProviderCall("gemini-generative-api", meter.INFERENCE, "gemini-3.5-flash"))

    def test_github_requests_never_touch_the_ledger(self):
        self._send(GITHUB)
        self.assertEqual(self.names(), ["network"])

    def test_unclassified_provider_endpoint_refused_before_network(self):
        url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash:countTokens"
        with self.assertRaises(m.ProviderUnavailable) as cm:
            self._send(url, data={})
        self.assertEqual(str(cm.exception), "PROVIDER_QUOTA_ENDPOINT_UNCLASSIFIED")
        self.assertEqual(self.events, [])

    # -- admission ---------------------------------------------------------
    def test_consumption_is_committed_before_any_byte_is_sent(self):
        body = {"model": "claude-sonnet-4-6", "max_tokens": 6144, "messages": []}
        self._send(ANTHROPIC_MSG, data=body, headers={"x-api-key": SECRET_KEY})
        self.assertEqual(self.names(), ["reserve", "begin_consumption", "network", "mark_completed"])
        kw = self.events[0][1]
        self.assertEqual(kw["project_scope"], "wow-v17-simple-security-review:inference")
        self.assertEqual(kw["provider"], "anthropic-claude-api")
        self.assertEqual(kw["model"], "claude-sonnet-4-6")
        self.assertEqual((kw["pr"], kw["head_sha"], kw["base_sha"], kw["diff_digest"]),
                         ("2935", "h" * 40, "b" * 40, "d" * 64))
        self.assertEqual(kw["payload_digest"], hashlib.sha256(
            json.dumps(body, separators=(",", ":")).encode()).hexdigest())
        self.assertNotIn(SECRET_KEY, json.dumps(kw))
        self.assertEqual(kw["entitlement"], "anthropic-claude-api:unlabeled")

    def test_entitlement_is_an_owner_label_never_derived_from_the_key(self):
        real, hashed = hashlib.sha256, []

        def spy(data=b"", *args, **kwargs):
            hashed.append(bytes(data))
            return real(data, *args, **kwargs)
        with patch.dict(os.environ, {meter.ENTITLEMENT_LABEL_ENV: "gemini-key-gen-2"}), \
             patch.object(meter.hashlib, "sha256", side_effect=spy):
            self._send(GEMINI_GEN, data=GEN_BODY, headers={"x-goog-api-key": SECRET_KEY})
        self.assertEqual(self.events[0][1]["entitlement"], "gemini-generative-api:gemini-key-gen-2")
        self.assertTrue(hashed and all(SECRET_KEY.encode() not in b for b in hashed), "key material was hashed")

    def test_catalog_and_inference_are_separate_scopes(self):
        self._send(GEMINI_CAT, headers={"x-goog-api-key": SECRET_KEY})
        self._send(GEMINI_GEN, data=GEN_BODY, headers={"x-goog-api-key": SECRET_KEY})
        scopes = [e[1]["project_scope"] for e in self.events if e[0] == "reserve"]
        self.assertEqual(scopes, ["wow-v17-simple-security-review:catalog",
                                  "wow-v17-simple-security-review:inference"])

    def test_unbound_identity_fails_closed_before_network(self):
        meter.unbind()
        with self.assertRaises(m.ProviderUnavailable) as cm:
            self._send(GEMINI_CAT)
        self.assertEqual(str(cm.exception), "PROVIDER_QUOTA_CONTEXT_UNBOUND")
        self.assertEqual(self.events, [])

    def test_no_active_window_fails_closed_before_network(self):
        self.conn.window = None
        with self.assertRaises(m.ProviderUnavailable) as cm:
            self._send(GEMINI_CAT)
        self.assertEqual(str(cm.exception), "PROVIDER_QUOTA_WINDOW_UNAVAILABLE")
        self.assertNotIn("network", self.names())

    def test_every_ledger_refusal_is_typed_and_sends_nothing(self):
        for exc, code in (
            (ledger_lib.QuotaExhaustedError("x"), "PROVIDER_QUOTA_EXHAUSTED"),
            (ledger_lib.CircuitOpenError("x"), "PROVIDER_QUOTA_CIRCUIT_OPEN"),
            (ledger_lib.ScopeInFlightError("x"), "PROVIDER_QUOTA_SCOPE_IN_FLIGHT"),
            (ledger_lib.DuplicateReservationError("x"), "PROVIDER_QUOTA_DUPLICATE_IN_FLIGHT"),
            (ledger_lib.QuotaWindowNotActiveError("x"), "PROVIDER_QUOTA_WINDOW_UNAVAILABLE"),
            (ledger_lib.QuotaLedgerError("x"), "PROVIDER_QUOTA_REFUSED"),
        ):
            with self.subTest(code=code):
                self.events.clear()
                FakeLedger.reserve_error = exc
                with self.assertRaises(m.ProviderUnavailable) as cm:
                    self._send(GEMINI_GEN, data=GEN_BODY)
                self.assertEqual(str(cm.exception), code)
                self.assertNotIn("network", self.names())

    def test_failed_begin_consumption_releases_and_sends_nothing(self):
        FakeLedger.begin_error = ledger_lib.StaleTokenError("x")
        with self.assertRaises(m.ProviderUnavailable) as cm:
            self._send(GEMINI_GEN, data=GEN_BODY)
        self.assertEqual(str(cm.exception), "PROVIDER_QUOTA_RESERVATION_STALE")
        self.assertEqual(self.names(), ["reserve", "begin_consumption", "release"])

    def test_unexpected_ledger_error_fails_closed(self):
        FakeLedger.reserve_error = RuntimeError("db went away")
        with self.assertRaises(m.ProviderUnavailable) as cm:
            self._send(GEMINI_GEN, data=GEN_BODY)
        self.assertEqual(str(cm.exception), "PROVIDER_QUOTA_LEDGER_UNAVAILABLE")
        self.assertNotIn("network", self.names())

    def test_sweep_recovers_expired_unsent_and_quarantines_stale_consumed(self):
        self.conn.stale = [("old-reserved", "RESERVED"), ("old-consumed", "CONSUMED")]
        self._send(GEMINI_CAT)
        self.assertEqual(self.events[:2], [
            ("recover_unsent", "old-reserved"),
            ("mark_uncertain_outcome", "old-consumed", {"reason": "STALE_CONSUMED_SWEEP"})])

    # -- bounded output (#2136 B2) -------------------------------------------
    def test_inference_without_an_output_cap_is_refused_before_network(self):
        for url, body in ((GEMINI_GEN, {}), (GEMINI_GEN, {"generationConfig": {}}),
                          (ANTHROPIC_MSG, {"model": "claude-sonnet-4-6"}),
                          (GEMINI_GEN, {"generationConfig": {"maxOutputTokens": True}}),
                          (GEMINI_GEN, {"generationConfig": {"maxOutputTokens": 0}})):
            with self.subTest(url=url, body=body):
                self.events.clear()
                with self.assertRaises(m.ProviderUnavailable) as cm:
                    self._send(url, data=body)
                self.assertEqual(str(cm.exception), "PROVIDER_QUOTA_OUTPUT_UNBOUNDED")
                self.assertEqual(self.events, [])

    def test_output_cap_above_ceiling_is_refused(self):
        too_big = {"generationConfig": {"maxOutputTokens": meter.OUTPUT_TOKEN_CEILING + 1}}
        with self.assertRaises(m.ProviderUnavailable) as cm:
            self._send(GEMINI_GEN, data=too_big)
        self.assertEqual(str(cm.exception), "PROVIDER_QUOTA_OUTPUT_UNBOUNDED")

    def test_owner_env_can_only_lower_the_ceiling_and_malformed_fails_closed(self):
        for value, cap, refused in (("512", 1024, True), ("4096", 1024, False),
                                    (str(meter.OUTPUT_TOKEN_CEILING * 4), meter.OUTPUT_TOKEN_CEILING + 1, True),
                                    ("not-a-number", 1, True)):
            with self.subTest(value=value, cap=cap):
                self.events.clear()
                body = {"generationConfig": {"maxOutputTokens": cap}}
                with patch.dict(os.environ, {meter.MAX_OUTPUT_TOKENS_ENV: value}):
                    if refused:
                        with self.assertRaises(m.ProviderUnavailable):
                            self._send(GEMINI_GEN, data=body)
                        self.assertNotIn("network", self.names())
                    else:
                        self._send(GEMINI_GEN, data=body)

    def test_stale_consumed_sweep_outlasts_the_longest_transport_timeout(self):
        self.assertGreater(meter.STALE_CONSUMED_SECONDS, m.GEMINI_GENERATE_TIMEOUT_SECONDS)

    def test_catalog_requests_need_no_output_cap(self):
        self._send(GEMINI_CAT)
        self.assertIn("network", self.names())

    # -- actual usage accounting (#2136 B2) ------------------------------------
    def test_gemini_usage_counts_thinking_as_output(self):
        reply = json.dumps({"usageMetadata": {"promptTokenCount": 1200, "candidatesTokenCount": 300,
                                              "thoughtsTokenCount": 700, "totalTokenCount": 2200}}).encode()
        self._send(GEMINI_GEN, data=GEN_BODY, reply=reply)
        self.assertEqual(self.events[-1], ("complete_with_usage", "key-1", 1200, 1000))

    def test_anthropic_usage_includes_cache_tokens_as_input(self):
        reply = json.dumps({"usage": {"input_tokens": 900, "output_tokens": 400,
                                      "cache_creation_input_tokens": 50, "cache_read_input_tokens": 25}}).encode()
        self._send(ANTHROPIC_MSG, data={"model": "claude-sonnet-4-6", "max_tokens": 6144}, reply=reply)
        self.assertEqual(self.events[-1], ("complete_with_usage", "key-1", 975, 400))

    def test_missing_or_malformed_usage_completes_without_inventing_numbers(self):
        for reply in (b'{"ok": true}', b'{"usageMetadata": {"promptTokenCount": -1}}',
                      b'{"usageMetadata": {"promptTokenCount": true, "candidatesTokenCount": 3}}'):
            with self.subTest(reply=reply):
                self.events.clear()
                self._send(GEMINI_GEN, data=GEN_BODY, reply=reply)
                self.assertEqual(self.events[-1], ("mark_completed", "key-1"))

    def test_catalog_responses_record_no_usage(self):
        self._send(GEMINI_CAT, reply=b'{"models": [], "usageMetadata": {"promptTokenCount": 5}}')
        self.assertEqual(self.events[-1], ("mark_completed", "key-1"))

    # -- outcome accounting --------------------------------------------------
    def test_definite_http_error_is_completed_and_keeps_its_typed_reason(self):
        err = HTTPError(GEMINI_GEN, 529, "busy", {}, io.BytesIO(b"{}"))
        with self.assertRaises(m.ProviderUnavailable) as cm:
            self._send(GEMINI_GEN, data=GEN_BODY, outcome=err)
        self.assertEqual(str(cm.exception), "PROVIDER_HTTP_529")
        self.assertEqual(self.names()[-1], "mark_completed")

    def test_lost_transport_is_quarantined_never_completed(self):
        with self.assertRaises(m.ProviderUnavailable) as cm:
            self._send(GEMINI_GEN, data=GEN_BODY, outcome=TimeoutError())
        self.assertEqual(str(cm.exception), "PROVIDER_TRANSPORT")
        self.assertEqual(self.events[-1], ("mark_uncertain_outcome", "key-1", {"reason": "PROVIDER_TRANSPORT"}))
        self.assertEqual(cm.exception.network.call_count, 1, "no hidden retry")

    def test_unexpected_transport_crash_is_quarantined_and_reraised(self):
        with self.assertRaises(ConnectionResetError):
            self._send(GEMINI_GEN, data=GEN_BODY, outcome=ConnectionResetError())
        self.assertEqual(self.events[-1][0], "mark_uncertain_outcome")
        self.assertEqual(self.events[-1][2], {"reason": "TRANSPORT_CONNECTIONRESETERROR"})


class FailClosedWithoutLedgerTests(unittest.TestCase):
    """No fakes: the real meter with no reachable ledger."""

    def setUp(self):
        meter.bind(reviewer="wow-v17-simple-security-review", policy="p", pr=1,
                   head_sha="h", base_sha="b", diff_digest="d")
        self.addCleanup(meter.unbind)

    def test_missing_dsn_fails_closed_before_network(self):
        with patch.dict(os.environ, {meter.LEDGER_DSN_ENV: ""}), \
             patch.object(m.HTTP_CLIENT, "open") as net:
            with self.assertRaises(m.ProviderUnavailable) as cm:
                m.request_json(GEMINI_GEN, data=GEN_BODY, headers={"x-goog-api-key": SECRET_KEY})
        self.assertEqual(str(cm.exception), "PROVIDER_QUOTA_LEDGER_UNAVAILABLE")
        net.assert_not_called()

    def test_unreachable_ledger_fails_closed_without_leaking_the_dsn(self):
        dsn = "postgresql://wow_quota_controller:dsn-secret@127.0.0.1:1/none"
        with patch.dict(os.environ, {meter.LEDGER_DSN_ENV: dsn}), \
             patch.object(m.HTTP_CLIENT, "open") as net:
            with self.assertRaises(m.ProviderUnavailable) as cm:
                m.request_json(GEMINI_GEN, data=GEN_BODY)
        self.assertEqual(str(cm.exception), "PROVIDER_QUOTA_LEDGER_UNAVAILABLE")
        self.assertIsNone(cm.exception.__cause__)
        self.assertNotIn("dsn-secret", repr(cm.exception.__context__))
        net.assert_not_called()

    def test_both_providers_refused_falls_through_to_owner_review(self):
        target = {"pr": 1, "head_sha": "a" * 40, "base_sha": "b" * 40, "diff_sha256": "c" * 64,
                  "author": "someone", "title": "t", "diff": "{}", "files": []}
        creds = {"anthropic-claude-api": "k1", "gemini-generative-api": "k2"}
        with patch.dict(os.environ, {meter.LEDGER_DSN_ENV: ""}), \
             patch.object(m, "prompt_for", return_value="p"), \
             patch.object(m.HTTP_CLIENT, "open") as net:
            with self.assertRaises(m.OwnerFallbackRequired) as cm:
                m.semantic_review(target, creds)
        self.assertEqual([a["result"] for a in cm.exception.attempts],
                         ["PROVIDER_QUOTA_LEDGER_UNAVAILABLE"] * 2)
        net.assert_not_called()


class EntrypointBindingTests(unittest.TestCase):
    def tearDown(self):
        meter.unbind()

    def test_gemini_qa_bridge_binds_its_exact_review_identity(self):
        captured = {"pr": {"base": {"sha": "b" * 40}}}
        env = {"WOW_QA_REVIEW_GEMINI_API_KEY": "k", "WOW_QA_GEMINI_MODEL": bridge.MODEL,
               "WOW_QA_GEMINI_FREE_TIER_CONFIRMED": "true"}
        with patch.dict(os.environ, env), \
             patch.object(bridge, "target", return_value=(7, "a" * 40, "author", [], "f" * 64)), \
             patch.object(bridge.semantic, "review_models", side_effect=bridge.GeminiHold("STOP")):
            with self.assertRaises(bridge.GeminiHold):
                bridge.model_review(captured)
        self.assertEqual(meter._identity, meter.ReviewIdentity(
            reviewer="wow-v28-gemini-qa-bridge", policy=bridge.PREFIX, pr="7",
            head_sha="a" * 40, base_sha="b" * 40, diff_digest="f" * 64))

    def test_gemini_qa_bridge_inference_request_carries_its_output_cap(self):
        env = {"WOW_QA_REVIEW_GEMINI_API_KEY": "k", "WOW_QA_GEMINI_MODEL": bridge.MODEL,
               "WOW_QA_GEMINI_FREE_TIER_CONFIRMED": "true"}
        with patch.dict(os.environ, env), \
             patch.object(bridge, "target", return_value=(7, "a" * 40, "author", [], "f" * 64)), \
             patch.object(bridge.semantic, "review_models", return_value=[bridge.MODEL]), \
             patch.object(bridge.semantic, "request_json", side_effect=bridge.GeminiHold("STOP")) as req:
            with self.assertRaises(bridge.GeminiHold):
                bridge.model_review({"pr": {"base": {"sha": "b" * 40}}})
        config = req.call_args.kwargs["data"]["generationConfig"]
        self.assertEqual(config["maxOutputTokens"], bridge.MAX_OUTPUT_TOKENS)
        self.assertLessEqual(bridge.MAX_OUTPUT_TOKENS, meter.OUTPUT_TOKEN_CEILING)

    def test_security_preflight_binds_a_catalog_only_identity(self):
        env = {"GITHUB_REPOSITORY": m.REPO, "GITHUB_REF": "refs/heads/main",
               "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": m.OWNER_LOGIN,
               "GITHUB_SHA": "e" * 40, "WOW_QA_REVIEW_GEMINI_API_KEY": "",
               "WOW_QA_REVIEW_ANTHROPIC_API_KEY": ""}
        with patch.dict(os.environ, env):
            with self.assertRaises(m.Hold):
                m.reviewer_preflight()
        self.assertEqual((meter._identity.reviewer, meter._identity.pr, meter._identity.head_sha),
                         ("wow-v17-simple-security-review", "preflight", "e" * 40))


class RefusalEvidenceTests(unittest.TestCase):
    """A refusal must name the gate that refused, not just that it refused."""

    def setUp(self):
        FakeLedger.reserve_error = None
        FakeLedger.begin_error = None
        self.events = []
        self.conn = FakeConn(self.events, window="gemini-generative-api|scope:x|2026-12-04")
        self._open = patch.object(meter, "_open_ledger", side_effect=lambda: (FakeModule, self.conn))
        self._open.start()
        self.addCleanup(self._open.stop)
        meter.bind(reviewer="wow-v17-simple-security-review", policy="review-contract-v2", pr=2915,
                   head_sha="h" * 40, base_sha="b" * 40, diff_digest="d" * 64)
        self.addCleanup(meter.unbind)

    def _send(self, url, *, data=None, headers=None):
        def opener(*args, **kwargs):
            self.events.append(("network",))
            return _Response(b'{"ok": true}')
        with patch.object(m.HTTP_CLIENT, "open", side_effect=opener):
            return m.request_json(url, data=data, headers=headers)

    def names(self):
        return [e[0] for e in self.events]

    def test_exhausted_window_carries_errcode_window_and_endpoint_but_no_secret(self):
        FakeLedger.reserve_error = ledger_lib.QuotaExhaustedError("x")
        with self.assertRaises(m.ProviderUnavailable) as cm:
            self._send(GEMINI_GEN, data=GEN_BODY, headers={"x-goog-api-key": SECRET_KEY})
        refusal = cm.exception.refusal
        self.assertEqual(refusal["code"], "PROVIDER_QUOTA_EXHAUSTED")
        self.assertEqual(refusal["ledger_errcode"], "WOW06")
        self.assertEqual(refusal["provider"], "gemini-generative-api")
        self.assertEqual(refusal["kind"], meter.INFERENCE)
        self.assertEqual(refusal["window_key"], "gemini-generative-api|scope:x|2026-12-04")
        self.assertEqual(refusal["endpoint"], "GEMINI_API:POST:GENERATE_CONTENT")
        self.assertNotIn(SECRET_KEY, json.dumps(refusal))
        self.assertNotIn("network", self.names())

    def test_unreachable_ledger_refusal_names_no_window_it_never_read(self):
        with patch.object(meter, "_open_ledger",
                          side_effect=meter.MeterRefused("PROVIDER_QUOTA_LEDGER_UNAVAILABLE")):
            with self.assertRaises(m.ProviderUnavailable) as cm:
                self._send(GEMINI_GEN, data=GEN_BODY)
        refusal = cm.exception.refusal
        self.assertEqual(refusal["code"], "PROVIDER_QUOTA_LEDGER_UNAVAILABLE")
        self.assertNotIn("window_key", refusal)
        self.assertNotIn("ledger_errcode", refusal)
        self.assertNotIn("network", self.names())


if __name__ == "__main__":
    unittest.main()
