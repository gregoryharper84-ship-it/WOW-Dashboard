#!/usr/bin/env python3
from __future__ import annotations

import io
import json
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "github_pr_read_with_backoff.py"


def _load():
    spec = importlib.util.spec_from_file_location("github_pr_read_with_backoff", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


mod = _load()


class _FakeResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeHTTPError(urllib.error.HTTPError):
    def __init__(self, code: int, body: str, headers: dict[str, str] | None = None):
        super().__init__(
            url="https://api.github.com/repos/o/r/pulls/1",
            code=code,
            msg="rate limited",
            hdrs=headers or {},
            fp=io.BytesIO(body.encode("utf-8")),
        )


class GithubPrReadWithBackoffTests(unittest.TestCase):
    def test_retry_after_delta_is_honored(self):
        delay = mod.retry_delay(headers={"retry-after": "12"}, max_sleep_seconds=60)
        self.assertEqual(delay, 12.0)

    def test_rate_limit_reset_used_when_retry_after_absent(self):
        now = datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc)
        reset = int(now.timestamp()) + 25
        delay = mod.retry_delay(
            headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)},
            max_sleep_seconds=60,
            now=now,
        )
        self.assertEqual(delay, 25.0)

    def test_wait_over_the_cap_fails_closed_instead_of_retrying_early(self):
        # The removed variant clamped this to 30 and retried early. The shared
        # decision refuses it, so the caller keeps its typed failure.
        self.assertIsNone(mod.retry_delay(headers={"retry-after": "999"}, max_sleep_seconds=30))

    def test_read_retries_rate_limit_then_succeeds(self):
        sleeps: list[float] = []
        calls = {"n": 0}

        def opener(request, timeout=30):
            calls["n"] += 1
            if calls["n"] == 1:
                raise _FakeHTTPError(
                    403,
                    "API rate limit exceeded for installation",
                    {"Retry-After": "2", "X-RateLimit-Remaining": "0"},
                )
            return _FakeResponse({"number": 1, "state": "open", "head": {"sha": "a" * 40}})

        payload = mod.read_pull_request(
            repository="owner/repo",
            pr_number=1,
            token="tok",
            max_attempts=3,
            max_sleep_seconds=10,
            total_budget_seconds=30,
            sleeper=sleeps.append,
            opener=opener,
            clock=lambda: 0.0,
        )
        self.assertEqual(payload["number"], 1)
        self.assertEqual(sleeps, [2.0])
        self.assertEqual(calls["n"], 2)

    def test_read_fails_closed_after_rate_limit_exhaustion(self):
        def opener(request, timeout=30):
            raise _FakeHTTPError(
                403,
                "API rate limit exceeded for installation",
                {"Retry-After": "1", "X-RateLimit-Remaining": "0"},
            )

        with self.assertRaises(RuntimeError) as ctx:
            mod.read_pull_request(
                repository="owner/repo",
                pr_number=7,
                token="tok",
                max_attempts=2,
                max_sleep_seconds=1,
                total_budget_seconds=5,
                sleeper=lambda _delay: None,
                opener=opener,
                clock=lambda: 0.0,
            )
        self.assertEqual(str(ctx.exception), mod.REASON_RATE_LIMITED)

    def test_missing_token_fails_closed(self):
        with self.assertRaises(RuntimeError) as ctx:
            mod.read_pull_request(repository="owner/repo", pr_number=1, token="")
        self.assertEqual(str(ctx.exception), mod.REASON_TOKEN_MISSING)

    def test_anonymous_read_is_allowed_only_for_canonical_public_repository(self):
        calls = []

        def opener(request, timeout=30):
            calls.append(request)
            return _FakeResponse({"number": 1, "state": "open", "head": {"sha": "a" * 40}})

        payload = mod.read_pull_request(
            repository=mod.CANONICAL_PUBLIC_REPOSITORY,
            pr_number=1,
            token="",
            allow_anonymous_public_read=True,
            opener=opener,
        )
        self.assertEqual(payload["number"], 1)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0].get_header("Authorization"))
        self.assertEqual(
            calls[0].full_url,
            "https://api.github.com/repos/gregoryharper84-ship-it/WOW-Dashboard/pulls/1",
        )

    def test_anonymous_read_rejects_every_other_repository(self):
        with self.assertRaises(RuntimeError) as ctx:
            mod.read_pull_request(
                repository="someone/private-repo",
                pr_number=1,
                token="",
                allow_anonymous_public_read=True,
            )
        self.assertEqual(str(ctx.exception), mod.REASON_ANONYMOUS_REPOSITORY_NOT_ALLOWED)


    def test_over_budget_rate_limit_does_not_retry_early(self):
        for headers in (
            {"Retry-After":"120"},
            {"Retry-After":"9999"},
            {"Retry-After":"1","X-RateLimit-Remaining":"0","X-RateLimit-Reset":"9999999999"},
            {"Retry-After":"invalid"},
            {},
        ):
            with self.subTest(headers=headers):
                calls=[]; sleeps=[]
                def opener(request, timeout=30):
                    calls.append(request.get_method())
                    raise _FakeHTTPError(403,"API rate limit exceeded for installation",headers)
                with self.assertRaisesRegex(RuntimeError,mod.REASON_RATE_LIMITED):
                    mod.read_pull_request(repository="owner/repo",pr_number=1,token="test",
                        max_attempts=5,max_sleep_seconds=10,total_budget_seconds=20,
                        opener=opener,sleeper=sleeps.append,clock=lambda:0.0)
                self.assertEqual(calls,["GET"])
                self.assertEqual(sleeps,[])

    def test_longer_valid_header_controls_retry(self):
        now=datetime(2026,12,9,0,0,tzinfo=timezone.utc)
        reset=str(int(now.timestamp())+8)
        self.assertEqual(mod.retry_delay(
            {"retry-after":"2","x-ratelimit-remaining":"0","x-ratelimit-reset":reset},
            max_sleep_seconds=10,remaining_budget_seconds=20,now=now),8)
        self.assertIsNone(mod.retry_delay(
            {"retry-after":"2","x-ratelimit-remaining":"0","x-ratelimit-reset":reset},
            max_sleep_seconds=10,remaining_budget_seconds=8,now=now))

    def test_permission_denial_remains_nonretryable(self):
        calls=[]
        def opener(request,timeout=30):
            calls.append(request.get_method())
            raise _FakeHTTPError(403,"Resource not accessible by integration",{})
        with self.assertRaisesRegex(RuntimeError,"GITHUB_PR_READ_HTTP_FAILED:403"):
            mod.read_pull_request(repository="owner/repo",pr_number=1,token="test",
                opener=opener,sleeper=lambda _:self.fail("unexpected retry"))
        self.assertEqual(calls,["GET"])

    def test_default_bounds_drive_a_real_retry(self):
        # read_pull_request does not take a clock for the header math, so use a
        # reset relative to the real clock and allow for the elapsed second.
        reset = str(int(datetime.now(timezone.utc).timestamp()) + 200)
        headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset}
        calls = []
        sleeps = []

        def opener(request, timeout=30):
            calls.append(request.get_method())
            if len(calls) == 1:
                raise _FakeHTTPError(403, "API rate limit exceeded for installation", headers)
            return _FakeResponse({"number": 1, "head": {"sha": "a" * 40}})

        payload = mod.read_pull_request(
            repository="owner/repo",
            pr_number=1,
            token="test",
            opener=opener,
            sleeper=sleeps.append,
            clock=lambda: 0.0,
        )
        self.assertEqual(payload["number"], 1)
        self.assertEqual(calls, ["GET", "GET"])
        self.assertEqual(len(sleeps), 1)
        self.assertGreaterEqual(sleeps[0], 195.0)
        self.assertLessEqual(sleeps[0], 200.0)

    def test_default_bounds_honor_an_installation_reset(self):
        now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        reset = str(int(now.timestamp()) + 240)
        self.assertEqual(
            mod.retry_delay(
                {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset},
                max_sleep_seconds=mod.DEFAULT_MAX_SLEEP_SECONDS,
                remaining_budget_seconds=mod.DEFAULT_TOTAL_BUDGET_SECONDS,
                now=now,
            ),
            240,
        )

    def test_delay_decision_is_the_shared_one(self):
        from github_read_backoff import retry_delay

        self.assertIs(mod.retry_delay, retry_delay)
        # The legacy clamped variant and the local adapter are gone, so the
        # shared decision is the only place the bounds are applied.
        self.assertFalse(hasattr(mod, "compute_backoff_seconds"))
        self.assertFalse(hasattr(mod, "rate_limit_retry_delay"))

if __name__ == "__main__":
    unittest.main()
