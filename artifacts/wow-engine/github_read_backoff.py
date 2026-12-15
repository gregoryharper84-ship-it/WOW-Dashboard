#!/usr/bin/env python3
"""Shared bounded GitHub rate-limit wait decision for every read lane.

One owner for the header parsing and the bounds. The V17 agent policy
(``gh_fetch``) and the CI PR-read helper both call ``retry_delay``, so a change
to the wait policy lands in both lanes at once.

``retry_delay`` returns ``None`` when the wait cannot be proven to fit the
sleep cap and the caller's remaining budget. A caller must then keep its typed
fail-closed failure instead of retrying early. Unbounded limits are refused for
the same reason: they would make the shared decision meaningless.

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
# A retry never happens sooner than this, even when GitHub advertises zero.
DEFAULT_MINIMUM_DELAY_SECONDS = 1.0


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
    """Seconds until X-RateLimit-Reset (unix epoch). None when unusable."""
    reset_at = _as_float(normalize_headers(headers).get("x-ratelimit-reset"))
    if reset_at is None or not math.isfinite(reset_at):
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
    max_sleep_seconds: float = DEFAULT_MAX_SLEEP_SECONDS,
    remaining_budget_seconds: float = DEFAULT_TOTAL_BUDGET_SECONDS,
    now: datetime | None = None,
) -> float | None:
    """The one bounded wait decision both read lanes use.

    Prefer Retry-After, then X-RateLimit-Reset when the remaining allowance is
    zero, and honor the longer valid hint. ``None`` means: do not retry. A
    missing, malformed, negative or over-limit hint is never read as permission
    to retry sooner, and neither is a wait at or over the remaining budget.
    """
    if not math.isfinite(max_sleep_seconds) or not math.isfinite(remaining_budget_seconds):
        return None
    if max_sleep_seconds <= 0 or remaining_budget_seconds <= 0:
        return None
    headers = normalize_headers(headers)
    hints: list[float] = []
    retry_after = headers.get("retry-after")
    if retry_after is not None:
        if not isinstance(retry_after, str) or retry_after.strip().startswith("-"):
            return None
        delay = parse_retry_after_seconds(retry_after, now=now)
        if delay is None or not math.isfinite(delay):
            return None
        hints.append(delay)
    if headers.get("x-ratelimit-remaining") == "0":
        reset = parse_rate_limit_reset_delay(headers, now=now)
        if reset is None:
            if not hints:
                return None
        else:
            hints.append(reset)
    if not hints:
        return None
    return _bounded(max(hints), max_sleep_seconds, remaining_budget_seconds)


def _bounded(delay: float, max_sleep_seconds: float, remaining_budget_seconds: float) -> float | None:
    if not math.isfinite(delay) or delay < 0:
        return None
    if delay > max_sleep_seconds or delay >= remaining_budget_seconds:
        return None
    return max(DEFAULT_MINIMUM_DELAY_SECONDS, delay)
