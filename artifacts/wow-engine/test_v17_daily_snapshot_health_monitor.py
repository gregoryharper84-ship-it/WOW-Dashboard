"""Health monitor flags missing, stale, or failed scheduled Daily runs."""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "wow_daily_snapshot_health_monitor.py"
WORKFLOW = ROOT / ".github" / "workflows" / "wow-v17-daily-snapshot-health.yml"
NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)

spec = importlib.util.spec_from_file_location("wow_daily_snapshot_health_monitor", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def _run(*, hours_ago: float, conclusion="success", status="completed", run_id=1, event="schedule"):
    return {
        "id": run_id,
        "event": event,
        "status": status,
        "conclusion": conclusion,
        "created_at": (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "html_url": f"https://example.test/runs/{run_id}",
    }


def test_recent_successful_scheduled_run_is_healthy():
    result = mod.evaluate_scheduled_runs([_run(hours_ago=2)], now=NOW)
    assert result["healthy"] is True
    assert result["reason"] == "DAILY_SNAPSHOT_SCHEDULED_RUN_RECENT"
    assert result["age_hours"] == 2.0
    assert result["can_execute"] is False


def test_missing_scheduled_run_is_flagged():
    assert mod.evaluate_scheduled_runs([], now=NOW)["reason"] == (
        "DAILY_SNAPSHOT_SCHEDULED_RUN_MISSING"
    )
    only_dispatch = [_run(hours_ago=1, event="workflow_dispatch")]
    assert mod.evaluate_scheduled_runs(only_dispatch, now=NOW)["healthy"] is False


def test_stale_or_failed_latest_scheduled_run_is_flagged():
    stale = mod.evaluate_scheduled_runs([_run(hours_ago=10)], now=NOW)
    assert stale["healthy"] is False
    assert stale["reason"] == "DAILY_SNAPSHOT_SCHEDULED_RUN_STALE"
    failed = mod.evaluate_scheduled_runs(
        [_run(hours_ago=1, conclusion="failure")], now=NOW
    )
    assert failed["healthy"] is False
    assert failed["reason"] == "DAILY_SNAPSHOT_LATEST_SCHEDULED_RUN_FAILED"


def test_in_progress_recent_run_is_not_reported_missing():
    result = mod.evaluate_scheduled_runs(
        [_run(hours_ago=0.1, conclusion=None, status="in_progress")], now=NOW
    )
    assert result["healthy"] is True
    assert result["reason"] == "DAILY_SNAPSHOT_SCHEDULED_RUN_IN_PROGRESS"


def test_latest_run_id_wins_when_multiple_runs_exist():
    result = mod.evaluate_scheduled_runs(
        [_run(hours_ago=5, run_id=10), _run(hours_ago=1, run_id=11)], now=NOW
    )
    assert result["latest_run_id"] == 11
    assert result["age_hours"] == 1.0


def test_main_writes_reason_and_fails_closed_on_unhealthy(tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert mod.main(read=lambda: [], now=lambda: NOW) == 1
    out = capsys.readouterr().out
    assert "::error::DAILY_SNAPSHOT_SCHEDULED_RUN_MISSING" in out
    text = summary.read_text(encoding="utf-8")
    assert "DAILY_SNAPSHOT_SCHEDULED_RUN_MISSING" in text
    assert "can_execute: `false`" in text
    assert mod.main(read=lambda: [_run(hours_ago=1)], now=lambda: NOW) == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["healthy"] is True


def test_health_workflow_is_read_only_and_checks_protected_main():
    body = WORKFLOW.read_text(encoding="utf-8")
    assert "schedule:" in body
    assert "actions: read" in body
    assert "contents: read" in body
    assert "python3 .github/scripts/wow_daily_snapshot_health_monitor.py" in body
    assert "GH_TOKEN: ${{ github.token }}" in body
    assert "github.ref == 'refs/heads/main'" in body
