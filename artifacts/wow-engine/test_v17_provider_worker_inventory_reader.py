"""Offline reader regressions; no GitHub calls or provider inference."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SRC = Path(__file__).resolve().parent / "v17" / "engineering_provider_worker_admission.py"
sys.path.insert(0, str(SRC.parent))
spec = importlib.util.spec_from_file_location("worker_inventory_reader", SRC)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
REAL_RUN = subprocess.run
INVENTORY = ["gh", "api", f"repos/{module.REPO}/actions/workflows/"
             "wow-v17-chatgpt-engineering-worker.yml/runs?per_page=100&page=1"]
JOBS = ["gh", "api", f"repos/{module.REPO}/actions/runs/42/attempts/1/jobs?per_page=100"]


def test_large_inventory_projection_keeps_all_admission_fields(monkeypatch):
    assert shutil.which("jq"), "jq is required for this offline projection regression"
    required = dict(id=42, status="in_progress", run_attempt=1,
                    display_title="incident=1950", conclusion=None,
                    head_branch="main", event="workflow_dispatch",
                    path=".github/workflows/wow-v17-chatgpt-engineering-worker.yml")
    payload = {"total_count": 100, "workflow_runs": [
        dict(required, id=i + 1, irrelevant="x" * 12000) for i in range(100)]}
    original = json.dumps(payload)
    assert len(original.encode()) > 1048576
    def fake_run(argv, **kwargs):
        assert argv[:3] == INVENTORY
        if len(argv) == 3:
            return subprocess.CompletedProcess(argv, 0, original, "")
        assert argv[3] == "--jq"
        return REAL_RUN(["jq", "-c", argv[4]], input=original, text=True,
                        capture_output=True, check=False)
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    projected = json.loads(module._read_github(INVENTORY))
    assert projected["total_count"] == 100
    assert projected["workflow_runs"] == [dict(required, id=i + 1) for i in range(100)]


@pytest.mark.parametrize("payload", [
    {"total_count": 3, "workflow_runs": [None, 9, "bad"]},
    {"total_count": "3", "workflow_runs": None},
    {"total_count": 200, "workflow_runs": [{"id": 1}, {"id": 1}]},
    ["malformed"],
])
def test_projection_preserves_malformed_and_duplicate_inventory(monkeypatch, payload):
    def fake_run(argv, **kwargs):
        return REAL_RUN(["jq", "-c", argv[4]], input=json.dumps(payload),
                        text=True, capture_output=True, check=False)
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    projected = json.loads(module._read_github(INVENTORY))
    if isinstance(payload, list):
        assert projected == payload
    else:
        assert projected["total_count"] == payload["total_count"]
        rows = payload["workflow_runs"]
        if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
            assert [row["id"] for row in projected["workflow_runs"]] == [row["id"] for row in rows]
        else:
            assert projected["workflow_runs"] == rows


@pytest.mark.parametrize("reason,outcome", [
    ("API_NONZERO", subprocess.CompletedProcess([], 1, "", "private-error")),
    ("OUTPUT_TOO_LARGE", subprocess.CompletedProcess([], 0, "x" * 1048577, "")),
    ("INVALID_JSON", subprocess.CompletedProcess([], 0, "private-body", "")),
    ("TIMEOUT", subprocess.TimeoutExpired("gh", 25)),
    ("OS_ERROR", OSError("private-error")),
])
def test_fail_closed_diagnostic_is_redacted(monkeypatch, capsys, reason, outcome):
    def fake_run(argv, **kwargs):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    with pytest.raises(ValueError, match="PROVIDER_WORKER_API_UNVERIFIED"):
        module._read_github(INVENTORY)
    captured = capsys.readouterr()
    assert "private-" not in captured.err
    diagnostic = json.loads(captured.err)
    assert diagnostic["provider_worker_read_failure"] == reason
    assert diagnostic["kind"] == "RUN_INVENTORY"
    assert diagnostic["can_execute"] is False


def test_job_and_failure_log_are_not_projected(monkeypatch):
    log = ["gh", "run", "view", "42", "--log-failed"]
    def fake_run(argv, **kwargs):
        assert argv in (JOBS, log)
        return subprocess.CompletedProcess(argv, 0, "{}" if argv == JOBS else "failure log", "")
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    assert module._read_github(JOBS) == "{}"
    assert module._read_github(log) == "failure log"


def _oversized_failure_log(extra=""):
    noise = ("WOW V17 Claude fallback engineering team\tCheckout\t"
             "2026-12-22T13:06:00Z unrelated checkout output " + "x" * 900 + "\n") * 1200
    payload = noise + extra
    assert len(payload.encode("utf-8")) > 1048576
    return payload


def test_oversized_failure_log_returns_bounded_exact_step_receipt(monkeypatch):
    log = ["gh", "run", "view", "51064893344", "--repo", module.REPO,
           "--attempt", "1", "--log-failed", "--job", "157670483987"]
    receipt = (
        "WOW V17 Claude fallback engineering team\tEnforce actionable repair delivery\t"
        "2026-12-22T13:12:49Z ##[error]ACTIONABLE_REPAIR_IMPLEMENTATION_FAILED: "
        "incident=2401; agent=skipped; normalize=skipped.\n"
        "WOW V17 Claude fallback engineering team\tEngineering Lead agent\t"
        "2026-12-22T13:12:45Z ##[warning]API_KEY:PROVIDER_HTTP_400_REQUEST_REJECTED\n"
    )
    payload = _oversized_failure_log(receipt)
    def fake_run(argv, **kwargs):
        assert argv == log
        return subprocess.CompletedProcess(argv, 0, payload, "")
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    observed = module._read_github(log)
    assert len(observed.encode("utf-8")) <= module._FAILURE_RECEIPT_MAX_BYTES
    assert "ACTIONABLE_REPAIR_IMPLEMENTATION_FAILED: incident=2401;" in observed
    assert "API_KEY:PROVIDER_HTTP_400_REQUEST_REJECTED" in observed
    assert "unrelated checkout output" not in observed


def test_oversized_failure_log_without_evidence_is_held(monkeypatch, capsys):
    log = ["gh", "run", "view", "51064893344", "--repo", module.REPO,
           "--attempt", "1", "--log-failed", "--job", "157670483987"]
    payload = _oversized_failure_log(
        "WOW V17 Claude fallback engineering team\tCheckout\t"
        "2026-12-22T13:12:49Z more unrelated checkout lines\n")
    def fake_run(argv, **kwargs):
        assert argv == log
        return subprocess.CompletedProcess(argv, 0, payload, "")
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    with pytest.raises(ValueError, match="PROVIDER_WORKER_API_UNVERIFIED"):
        module._read_github(log)
    diagnostic = json.loads(capsys.readouterr().err)
    assert diagnostic["provider_worker_read_failure"] == "OUTPUT_TOO_LARGE"
    assert diagnostic["kind"] == "FAILURE_LOG"
    assert diagnostic["can_execute"] is False
    assert (diagnostic["run_id"], diagnostic["attempt"], diagnostic["job_id"]) == (
        51064893344, 1, 157670483987)


def test_oversized_failure_log_preserves_provider_circuit_breaker_evidence(monkeypatch):
    log = ["gh", "run", "view", "42", "--attempt", "1", "--log-failed"]
    payload = _oversized_failure_log(
        "WOW V17 ChatGPT engineering team\tEngineering Lead agent\t"
        "2026-12-22T13:12:49Z ##[error]You exceeded your current quota: insufficient_quota\n")
    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, payload, "")
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    observed = module._read_github(log)
    assert "insufficient_quota" in observed
    assert module.classify_provider_failure("openai", observed).code == "OPENAI_API_QUOTA_EXCEEDED"
