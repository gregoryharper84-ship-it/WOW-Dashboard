#!/usr/bin/env python3
"""Wait for the QA App's hourly GitHub allowance before exact-head QA starts.

On 2026-12-22 two QA runs for #3265 met an exhausted installation allowance.
One could not read the PR and one could not publish, so no QA check existed,
Release Authority held on RELEASE_QA_MISSING, and nothing evaluated that head
again. Publishing uses the same installation, so an immediate retry cannot help.

``GET /rate_limit`` does not spend the allowance. When too little is left for a
full evaluation, this waits until GitHub's advertised reset. The wait decision
and its bounds belong to ``github_read_backoff.retry_delay``.

This never fails the job and never decides anything: an unreadable or
unbounded answer means "do not wait", and the existing fail-closed QA steps then
run unchanged. can_execute is always false.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "artifacts" / "wow-engine"))
from github_read_backoff import retry_delay  # noqa: E402

CAN_EXECUTE = False
# One evaluation makes many reads and one publish; start only with clear room.
MINIMUM_REMAINING = 300
# GitHub's primary window is one hour. The job timeout leaves room beyond this.
MAX_WAIT_SECONDS = 3600.0
RESET_MARGIN_SECONDS = 5
# Spreads runs that wait for the same reset, so they do not resume together.
SPREAD_SECONDS = 30


def wait_decision(payload: Any, *, run_id: int, now: datetime) -> dict[str, Any]:
    """Return {"wait_seconds", "reason"}; zero seconds means start now."""
    core = None
    if isinstance(payload, dict) and isinstance(payload.get("resources"), dict):
        core = payload["resources"].get("core")
    if (
        not isinstance(core, dict)
        or type(core.get("remaining")) is not int
        or type(core.get("reset")) is not int
        or core["remaining"] < 0
    ):
        return {"wait_seconds": 0, "reason": "QA_RATE_BUDGET_UNREADABLE"}
    if core["remaining"] >= MINIMUM_REMAINING:
        return {"wait_seconds": 0, "reason": "QA_RATE_BUDGET_AVAILABLE"}
    delay = retry_delay(
        {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(core["reset"])},
        max_sleep_seconds=MAX_WAIT_SECONDS,
        remaining_budget_seconds=MAX_WAIT_SECONDS + 1,
        now=now,
    )
    if delay is None:
        return {"wait_seconds": 0, "reason": "QA_RATE_BUDGET_RESET_UNBOUNDED"}
    return {
        "wait_seconds": int(delay) + RESET_MARGIN_SECONDS + run_id % SPREAD_SECONDS,
        "reason": "QA_RATE_BUDGET_WAIT",
    }


def read_rate_limit() -> Any:
    try:
        result = subprocess.run(
            ["gh", "api", "rate_limit"], capture_output=True, text=True, timeout=30, check=True,
        )
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def main(
    *, read: Callable[[], Any] = read_rate_limit, sleep: Callable[[float], None] = time.sleep,
) -> int:
    raw_run_id = os.environ.get("GITHUB_RUN_ID", "")
    decision = wait_decision(
        read(), run_id=int(raw_run_id) if raw_run_id.isdigit() else 0,
        now=datetime.now(timezone.utc),
    )
    level = "warning" if decision["reason"] != "QA_RATE_BUDGET_AVAILABLE" else "notice"
    print(f"::{level}::{decision['reason']}: wait_seconds={decision['wait_seconds']}", flush=True)
    if decision["wait_seconds"]:
        sleep(decision["wait_seconds"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
