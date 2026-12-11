#!/usr/bin/env python3
"""Least-privilege GitHub PR read with Retry-After / rate-limit-reset backoff.

Used by CI to re-read the live PR body/head without trusting a stale Actions
event payload. The one bounded wait decision lives in the shared engine module
``github_read_backoff`` so the V17 agent policy and this helper cannot drift.
A wait the shared decision refuses is a typed hold, never an early retry. This
is infrastructure only: it never authorizes merge, release, or probability
publication. can_execute=false.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

_ENGINE_ROOT = Path(__file__).resolve().parents[2] / "artifacts" / "wow-engine"
if str(_ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(_ENGINE_ROOT))

from github_read_backoff import (  # noqa: E402
    CAN_EXECUTE,
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_MAX_SLEEP_SECONDS,
    DEFAULT_TOTAL_BUDGET_SECONDS,
    is_rate_limit_response,
    normalize_headers,
    retry_delay,
)

# First step of the separate network-error backoff. It is not a rate-limit wait
# decision, so it stays in this lane.
DEFAULT_FALLBACK_BACKOFF_SECONDS = 2.0

REASON_OK = "GITHUB_PR_READ_OK"
REASON_RATE_LIMITED = "GITHUB_PR_READ_RATE_LIMITED"
REASON_HTTP = "GITHUB_PR_READ_HTTP_FAILED"
REASON_UNREACHABLE = "GITHUB_PR_READ_UNREACHABLE"
REASON_INVALID = "GITHUB_PR_READ_RESPONSE_INVALID"
REASON_TOKEN_MISSING = "GITHUB_PR_READ_TOKEN_MISSING"
REASON_IDENTITY_INVALID = "GITHUB_PR_READ_IDENTITY_INVALID"
REASON_ANONYMOUS_REPOSITORY_NOT_ALLOWED = "GITHUB_PR_READ_ANONYMOUS_REPOSITORY_NOT_ALLOWED"
CANONICAL_PUBLIC_REPOSITORY = "gregoryharper84-ship-it/WOW-Dashboard"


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
    allow_anonymous_public_read: bool = False,
) -> dict[str, Any]:
    """GET live PR metadata; anonymous reads are restricted to the canonical public repo."""
    token = token.strip()
    if not token and not allow_anonymous_public_read:
        raise RuntimeError(REASON_TOKEN_MISSING)
    if not token and repository != CANONICAL_PUBLIC_REPOSITORY:
        raise RuntimeError(REASON_ANONYMOUS_REPOSITORY_NOT_ALLOWED)
    if not isinstance(allow_anonymous_public_read, bool):
        raise RuntimeError(REASON_IDENTITY_INVALID)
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
        "User-Agent": "wow-v17-github-pr-read-with-backoff",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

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
                delay = retry_delay(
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
            # Separate network-error backoff, not the shared rate-limit wait.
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
    parser.add_argument("--allow-anonymous-public-read", action="store_true",
                        help="allow an unauthenticated GET only for the canonical public WOW repository")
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
            allow_anonymous_public_read=args.allow_anonymous_public_read,
        )
    except RuntimeError as exc:
        reason = str(exc) or REASON_HTTP
        hold = {"status": "HOLD", "reason": reason, "can_execute": CAN_EXECUTE}
        with open(out_path, "w", encoding="utf-8") as handle:
            json.dump(hold, handle, indent=2, sort_keys=True)
            handle.write("\n")
        print(f"::error::{reason}", file=sys.stderr)
        print(json.dumps(hold, sort_keys=True))
        return 1

    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
    print(json.dumps({"status": REASON_OK, "pr_number": args.pr_number, "can_execute": CAN_EXECUTE}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
