#!/usr/bin/env python3
"""Least-privilege GitHub PR read with Retry-After / rate-limit-reset backoff.

Used by CI to re-read the live PR body/head without trusting a stale Actions
event payload. This is infrastructure only: it never authorizes merge, release,
or probability publication. can_execute=false.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping

CAN_EXECUTE = False

# A GitHub installation rate-limit window is normally far longer than one
# minute, so the old 60s ceiling turned a temporary allowance shortage into a
# permanent gate failure. Wait for the advertised reset inside the caller's
# job budget; an exhausted, malformed or over-budget wait still fails closed.
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_MAX_SLEEP_SECONDS = 240.0
# Kept under the caller's remaining job time so a long wait still ends in the
# typed HOLD rather than a job timeout.
DEFAULT_TOTAL_BUDGET_SECONDS = 300.0
DEFAULT_FALLBACK_BACKOFF_SECONDS = 2.0

REASON_OK = "GITHUB_PR_READ_OK"
REASON_RATE_LIMITED = "GITHUB_PR_READ_RATE_LIMITED"
REASON_HTTP = "GITHUB_PR_READ_HTTP_FAILED"
REASON_UNREACHABLE = "GITHUB_PR_READ_UNREACHABLE"
REASON_INVALID = "GITHUB_PR_READ_RESPONSE_INVALID"
REASON_TOKEN_MISSING = "GITHUB_PR_READ_TOKEN_MISSING"
REASON_IDENTITY_INVALID = "GITHUB_PR_READ_IDENTITY_INVALID"


def _as_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def parse_retry_after_seconds(value: object, *, now: datetime | None = None) -> float | None:
    """Parse Retry-After as delta-seconds or HTTP-date. Bounded by caller."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        return float(int(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    clock = now or datetime.now(timezone.utc)
    return max(0.0, (when - clock).total_seconds())


def parse_rate_limit_reset_delay(headers: Mapping[str, str], *, now: datetime | None = None) -> float | None:
    """Seconds until X-RateLimit-Reset (unix epoch)."""
    raw = headers.get("x-ratelimit-reset") or headers.get("X-RateLimit-Reset")
    reset_at = _as_float(raw)
    if reset_at is None:
        return None
    clock = now or datetime.now(timezone.utc)
    return max(0.0, reset_at - clock.timestamp())


def normalize_headers(headers: Any) -> dict[str, str]:
    if headers is None:
        return {}
    if hasattr(headers, "items"):
        items = headers.items()
    elif isinstance(headers, (list, tuple)):
        items = headers
    else:
        return {}
    out: dict[str, str] = {}
    for key, value in items:
        out[str(key).lower()] = str(value)
    return out


def is_rate_limit_response(status: int, body_text: str, headers: Mapping[str, str]) -> bool:
    if status == 429:
        return True
    if status != 403:
        return False
    lowered = (body_text or "").lower()
    if "rate limit" in lowered or "secondary rate" in lowered:
        return True
    remaining = headers.get("x-ratelimit-remaining")
    return remaining == "0"


def compute_backoff_seconds(
    *,
    headers: Mapping[str, str],
    attempt: int,
    max_sleep_seconds: float = DEFAULT_MAX_SLEEP_SECONDS,
    fallback_backoff_seconds: float = DEFAULT_FALLBACK_BACKOFF_SECONDS,
    now: datetime | None = None,
) -> float:
    """Prefer Retry-After, then X-RateLimit-Reset, else exponential fallback."""
    ceiling = max(0.0, float(max_sleep_seconds))
    retry_after = parse_retry_after_seconds(
        headers.get("retry-after") or headers.get("Retry-After"),
        now=now,
    )
    if retry_after is not None:
        return max(0.0, min(retry_after, ceiling))
    reset_delay = parse_rate_limit_reset_delay(headers, now=now)
    if reset_delay is not None:
        return max(0.0, min(reset_delay, ceiling))
    base = max(0.0, float(fallback_backoff_seconds)) * (2 ** max(0, attempt))
    return max(0.0, min(base, ceiling))


def rate_limit_retry_delay(
    headers: Mapping[str, str], *, max_sleep_seconds: float,
    remaining_budget_seconds: float, now: datetime | None = None,
) -> float | None:
    """Never issue a GET before GitHub's advertised retry/reset time.

    A long, missing, or malformed wait is a typed hold, not permission to
    retry earlier. If both headers apply, honor the longer wait. This helper
    does not add identities, change permissions, or synthesize evidence.
    """
    import math
    hints = []
    retry = headers.get("retry-after")
    if retry is not None:
        if not isinstance(retry, str) or retry.strip().startswith("-"):
            return None
        delay = parse_retry_after_seconds(retry, now=now)
        if delay is None or not math.isfinite(delay) or delay < 0:
            return None
        hints.append(delay)
    if headers.get("x-ratelimit-remaining") == "0":
        delay = parse_rate_limit_reset_delay(headers, now=now)
        if delay is None or not math.isfinite(delay):
            # An explicit Retry-After is sufficient when reset is absent,
            # but a supplied malformed reset must not be ignored.
            if "x-ratelimit-reset" in headers or not hints:
                return None
        else:
            hints.append(delay)
    if not hints:
        return None
    delay = max(1.0, max(hints))
    if delay > max_sleep_seconds or delay >= remaining_budget_seconds:
        return None
    return delay


def read_pull_request(
    *,
    repository: str,
    pr_number: int,
    token: str,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    max_sleep_seconds: float = DEFAULT_MAX_SLEEP_SECONDS,
    total_budget_seconds: float = DEFAULT_TOTAL_BUDGET_SECONDS,
    fallback_backoff_seconds: float = DEFAULT_FALLBACK_BACKOFF_SECONDS,
    sleeper: Callable[[float], None] | None = None,
    opener: Callable[..., Any] | None = None,
    clock: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """GET /repos/{repository}/pulls/{pr_number} with bounded rate-limit backoff."""
    if not token.strip():
        raise RuntimeError(REASON_TOKEN_MISSING)
    if "/" not in repository or not repository.strip():
        raise RuntimeError(REASON_IDENTITY_INVALID)
    if pr_number < 1:
        raise RuntimeError(REASON_IDENTITY_INVALID)

    sleep_fn = sleeper or time.sleep
    open_fn = opener or urllib.request.urlopen
    now_fn = clock or time.time
    started = now_fn()
    url = f"https://api.github.com/repos/{repository}/pulls/{pr_number}"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "wow-v17-github-pr-read-with-backoff",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    attempts = max(1, min(int(max_attempts), 8))
    last_reason = REASON_HTTP
    for attempt in range(attempts):
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with open_fn(request, timeout=30) as response:
                raw = response.read()
                payload = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:
                body = ""
            response_headers = normalize_headers(getattr(exc, "headers", None))
            if is_rate_limit_response(exc.code, body, response_headers):
                last_reason = REASON_RATE_LIMITED
                if attempt >= attempts - 1:
                    break
                remaining_budget = float(total_budget_seconds) - (now_fn() - started)
                delay = rate_limit_retry_delay(
                    response_headers,
                    max_sleep_seconds=float(max_sleep_seconds),
                    remaining_budget_seconds=remaining_budget,
                )
                if delay is None:
                    break
                sleep_fn(delay)
                continue
            last_reason = f"{REASON_HTTP}:{exc.code}"
            break
        except (urllib.error.URLError, TimeoutError, OSError):
            last_reason = REASON_UNREACHABLE
            if attempt >= attempts - 1:
                break
            delay = min(
                float(fallback_backoff_seconds) * (2 ** attempt),
                float(max_sleep_seconds),
                max(0.0, float(total_budget_seconds) - (now_fn() - started)),
            )
            if delay <= 0:
                break
            sleep_fn(delay)
            continue
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            raise RuntimeError(REASON_INVALID) from None

        if not isinstance(payload, dict):
            raise RuntimeError(REASON_INVALID)
        return payload

    raise RuntimeError(last_reason)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True, help="owner/name")
    parser.add_argument("--pr-number", required=True, type=int)
    parser.add_argument("--output", required=True, help="path to write PR JSON")
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    parser.add_argument("--max-sleep-seconds", type=float, default=DEFAULT_MAX_SLEEP_SECONDS)
    parser.add_argument("--total-budget-seconds", type=float, default=DEFAULT_TOTAL_BUDGET_SECONDS)
    args = parser.parse_args(argv)

    token = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    out_path = args.output
    try:
        payload = read_pull_request(
            repository=args.repository,
            pr_number=args.pr_number,
            token=token,
            max_attempts=args.max_attempts,
            max_sleep_seconds=args.max_sleep_seconds,
            total_budget_seconds=args.total_budget_seconds,
        )
    except RuntimeError as exc:
        reason = str(exc) or REASON_HTTP
        hold = {"status": "HOLD", "reason": reason, "can_execute": False}
        with open(out_path, "w", encoding="utf-8") as handle:
            json.dump(hold, handle, indent=2, sort_keys=True)
            handle.write("\n")
        print(f"::error::{reason}", file=sys.stderr)
        print(json.dumps(hold, sort_keys=True))
        return 1

    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
    print(json.dumps({"status": REASON_OK, "pr_number": args.pr_number, "can_execute": False}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
