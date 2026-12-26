#!/usr/bin/env python3
"""Read-only watchdog for scheduled wow-v17-daily-snapshot runs.

Evaluates the latest scheduled workflow run from the GitHub Actions API.  A
missing, stale (older than nine hours), or failed latest scheduled run exits
non-zero and writes reason/details to the job summary.  It never mutates data
and can_execute is always false.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from typing import Any, Callable

WORKFLOW = "wow-v17-daily-snapshot.yml"
MAX_AGE_HOURS = 9.0
CAN_EXECUTE = False


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def evaluate_scheduled_runs(
    runs: Any, *, now: datetime, max_age_hours: float = MAX_AGE_HOURS
) -> dict[str, Any]:
    scheduled: list[tuple[datetime, dict[str, Any]]] = []
    if isinstance(runs, list):
        for run in runs:
            if not isinstance(run, dict) or run.get("event") != "schedule":
                continue
            created = _parse_time(run.get("created_at"))
            if created is not None:
                scheduled.append((created, run))

    if not scheduled:
        return {
            "healthy": False,
            "reason": "DAILY_SNAPSHOT_SCHEDULED_RUN_MISSING",
            "latest_run_id": None,
            "latest_run_created_at": None,
            "status": None,
            "conclusion": None,
            "age_hours": None,
            "max_age_hours": max_age_hours,
            "checked_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "can_execute": CAN_EXECUTE,
        }

    created, latest = max(scheduled, key=lambda item: (item[0], int(item[1].get("id") or 0)))
    age_hours = round(max(0.0, (now - created).total_seconds() / 3600.0), 2)
    status = str(latest.get("status") or "")
    conclusion = latest.get("conclusion")
    if age_hours > max_age_hours:
        healthy, reason = False, "DAILY_SNAPSHOT_SCHEDULED_RUN_STALE"
    elif status != "completed":
        healthy, reason = True, "DAILY_SNAPSHOT_SCHEDULED_RUN_IN_PROGRESS"
    elif conclusion == "success":
        healthy, reason = True, "DAILY_SNAPSHOT_SCHEDULED_RUN_RECENT"
    else:
        healthy, reason = False, "DAILY_SNAPSHOT_LATEST_SCHEDULED_RUN_FAILED"
    return {
        "healthy": healthy,
        "reason": reason,
        "latest_run_id": latest.get("id"),
        "latest_run_created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": status,
        "conclusion": conclusion,
        "age_hours": age_hours,
        "max_age_hours": max_age_hours,
        "checked_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "can_execute": CAN_EXECUTE,
    }


def read_workflow_runs() -> Any:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" not in repository:
        raise RuntimeError("GITHUB_REPOSITORY_MISSING")
    result = subprocess.run(
        [
            "gh",
            "api",
            f"repos/{repository}/actions/workflows/{WORKFLOW}/runs?event=schedule&per_page=20",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict) or not isinstance(payload.get("workflow_runs"), list):
        raise RuntimeError("DAILY_SNAPSHOT_RUNS_RESPONSE_INVALID")
    return payload["workflow_runs"]


def _write_summary(result: dict[str, Any]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("### Daily snapshot health monitor\n\n")
            fh.write(f"- healthy: `{str(result['healthy']).lower()}`\n")
            fh.write(f"- reason: `{result.get('reason')}`\n")
            fh.write(f"- latest_run_id: `{result.get('latest_run_id')}`\n")
            fh.write(f"- latest_run_created_at: `{result.get('latest_run_created_at')}`\n")
            fh.write(f"- age_hours: `{result.get('age_hours')}` (max `{result.get('max_age_hours')}`)\n")
            fh.write(f"- conclusion: `{result.get('conclusion')}`\n")
            fh.write("- can_execute: `false`\n\n")
    except OSError:
        pass


def main(
    *, read: Callable[[], Any] = read_workflow_runs, now: Callable[[], datetime] | None = None
) -> int:
    observed_at = now() if now is not None else datetime.now(timezone.utc)
    try:
        runs = read()
    except Exception as exc:  # noqa: BLE001 - watchdog must report, not crash opaquely
        result = {
            "healthy": False,
            "reason": "DAILY_SNAPSHOT_HEALTH_QUERY_FAILED",
            "error_type": type(exc).__name__,
            "checked_at": observed_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "can_execute": CAN_EXECUTE,
        }
    else:
        result = evaluate_scheduled_runs(runs, now=observed_at)
    level = "notice" if result.get("healthy") else "error"
    print(f"::{level}::{result.get('reason')}")
    print(json.dumps(result, sort_keys=True))
    _write_summary(result)
    return 0 if result.get("healthy") else 1


if __name__ == "__main__":
    raise SystemExit(main())
