#!/usr/bin/env python3
"""Shared bounded GitHub rate-limit parsing for every read lane.

One owner for the header parsing, the fallback sleeps and the bounds. The V17
agent policy and the CI PR-read helper both import this module, so a change to
the wait policy lands in both lanes at once.

This is infrastructure only: it never authorizes merge, release or probability
publication. ``can_execute`` is false. There are no third-party imports.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Mapping

CAN_EXECUTE = False

DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_MAX_SLEEP_SECONDS = 240.0
# Kept under the caller's remaining job time so a long wait still ends in the
# typed HOLD rather than a job timeout.
DEFAULT_TOTAL_BUDGET_SECONDS = 300.0
DEFAULT_FALLBACK_BACKOFF_SECONDS = 2.0
# Bounded fallback used when no usable header is present at all.
DEFAULT_FALLBACK_SLEEPS = (5.0, 20.0)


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


def normalize_headers(headers: object) -> dict[str, str]:
    if headers is None:
        return {}
    if hasattr(headers, "items"):
        items = headers.items()  # type: ignore[union-attr]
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
    if "rate limit" in lowered or "secondary rate" in lowered or "abuse detection" in lowered:
        return True
    remaining = headers.get("x-ratelimit-remaining")
    return remaining == "0"


def retry_delay(
    headers: Mapping[str, str],
    *,
    attempt: int,
    max_sleep_seconds: float = DEFAULT_MAX_SLEEP_SECONDS,
    remaining_budget_seconds: float = DEFAULT_TOTAL_BUDGET_SECONDS,
    fallback_sleeps: tuple[float, ...] | None = None,
    minimum_delay: float = 1.0,
    now: datetime | None = None,
) -> float | None:
    """One bounded wait decision for every lane.

    Prefer Retry-After, then X-RateLimit-Reset, else the caller's fallback.
    A missing, malformed or negative hint is never read as permission to retry
    sooner. ``None`` means: do not retry (the caller keeps its typed failure).
    """
    hints: list[float] = []
    retry_after = headers.get("retry-after") or headers.get("Retry-After")
    if retry_after is not None:
        if not isinstance(retry_after, str) or retry_after.strip().startswith("-"):
            return None if fallback_sleeps is None else _bounded(
                fallback_sleeps[min(max(0, attempt), len(fallback_sleeps) - 1)],
                max_sleep_seconds, remaining_budget_seconds, minimum_delay,
            )
        delay = parse_retry_after_seconds(retry_after, now=now)
        if delay is None or not math.isfinite(delay) or delay < 0:
            return None if fallback_sleeps is None else _bounded(
                fallback_sleeps[min(max(0, attempt), len(fallback_sleeps) - 1)],
                max_sleep_seconds, remaining_budget_seconds, minimum_delay,
            )
        hints.append(delay)
    if headers.get("x-ratelimit-remaining") == "0":
        reset = parse_rate_limit_reset_delay(headers, now=now)
        if reset is None:
            if "x-ratelimit-reset" in headers or not hints:
                return None if fallback_sleeps is None else _bounded(
                    fallback_sleeps[min(max(0, attempt), len(fallback_sleeps) - 1)],
                    max_sleep_seconds, remaining_budget_seconds, minimum_delay,
                )
        else:
            hints.append(reset)
    if not hints:
        if fallback_sleeps is None:
            return None
        return _bounded(
            fallback_sleeps[min(max(0, attempt), len(fallback_sleeps) - 1)],
            max_sleep_seconds, remaining_budget_seconds, minimum_delay,
        )
    return _bounded(max(hints), max_sleep_seconds, remaining_budget_seconds, minimum_delay)


def compute_backoff_seconds(
    *,
    headers: Mapping[str, str],
    attempt: int,
    max_sleep_seconds: float = DEFAULT_MAX_SLEEP_SECONDS,
    fallback_backoff_seconds: float = DEFAULT_FALLBACK_BACKOFF_SECONDS,
    now: datetime | None = None,
) -> float:
    """Legacy clamping variant kept for the CI helper's published contract."""
    ceiling = max(0.0, float(max_sleep_seconds))
    retry_after = parse_retry_after_seconds(
        headers.get("retry-after") or headers.get("Retry-After"), now=now
    )
    if retry_after is not None:
        return max(0.0, min(retry_after, ceiling))
    reset_delay = parse_rate_limit_reset_delay(headers, now=now)
    if reset_delay is not None:
        return max(0.0, min(reset_delay, ceiling))
    base = max(0.0, float(fallback_backoff_seconds)) * (2 ** max(0, attempt))
    return max(0.0, min(base, ceiling))


def _bounded(delay: float, max_sleep_seconds: float, remaining_budget_seconds: float, minimum_delay: float) -> float | None:
    if not math.isfinite(delay) or delay < 0:
        return None
    if delay > max_sleep_seconds or delay >= remaining_budget_seconds:
        return None
    return max(0.0, minimum_delay, delay)
