"""QA waits for its App's hourly GitHub allowance instead of ending unanswered."""
from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "wow_qa_rate_budget_wait.py"
WORKFLOW = ROOT / ".github" / "workflows" / "wow-v17-independent-qa-check.yml"
spec = importlib.util.spec_from_file_location("wow_qa_rate_budget_wait", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
NOW = datetime(2026, 12, 22, 14, 41, 49, tzinfo=timezone.utc)
EPOCH = int(NOW.timestamp())


def payload(remaining, reset):
    return {"resources": {"core": {"limit": 5000, "remaining": remaining, "reset": reset}}}


def test_spent_allowance_waits_past_the_advertised_reset():
    result = mod.wait_decision(payload(0, EPOCH + 1800), run_id=61, now=NOW)
    assert result == {"wait_seconds": 1800 + mod.RESET_MARGIN_SECONDS + 1,
                      "reason": "QA_RATE_BUDGET_WAIT"}


def test_nearly_spent_allowance_waits_but_enough_does_not():
    low = mod.wait_decision(payload(mod.MINIMUM_REMAINING - 1, EPOCH + 60), run_id=0, now=NOW)
    enough = mod.wait_decision(payload(mod.MINIMUM_REMAINING, EPOCH + 60), run_id=0, now=NOW)
    assert low["wait_seconds"] == 60 + mod.RESET_MARGIN_SECONDS
    assert enough == {"wait_seconds": 0, "reason": "QA_RATE_BUDGET_AVAILABLE"}


def test_full_hour_window_still_waits():
    result = mod.wait_decision(payload(0, EPOCH + 3600), run_id=0, now=NOW)
    assert result["reason"] == "QA_RATE_BUDGET_WAIT"


def test_reset_beyond_one_window_is_not_waited_for():
    result = mod.wait_decision(payload(0, EPOCH + 3601), run_id=0, now=NOW)
    assert result == {"wait_seconds": 0, "reason": "QA_RATE_BUDGET_RESET_UNBOUNDED"}


@pytest.mark.parametrize("bad", [
    None, [], {}, {"resources": None}, {"resources": {"core": None}},
    payload("0", EPOCH + 60), payload(True, EPOCH + 60), payload(-1, EPOCH + 60),
    payload(0, None), payload(0, "soon"),
])
def test_unreadable_answer_never_waits_or_raises(bad):
    result = mod.wait_decision(bad, run_id=0, now=NOW)
    assert result == {"wait_seconds": 0, "reason": "QA_RATE_BUDGET_UNREADABLE"}


def test_main_sleeps_once_only_when_needed_and_never_fails(capsys, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "60")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    slept = []
    reset = int(datetime.now(timezone.utc).timestamp()) + 100
    assert mod.main(read=lambda: payload(0, reset), sleep=slept.append) == 0
    assert len(slept) == 1 and 100 <= slept[0] <= 106
    assert mod.main(read=lambda: payload(5000, reset), sleep=slept.append) == 0
    assert mod.main(read=lambda: None, sleep=slept.append) == 0
    assert len(slept) == 1
    out = capsys.readouterr().out
    assert "::warning::QA_RATE_BUDGET_WAIT" in out
    assert "::warning::QA_RATE_BUDGET_UNREADABLE" in out
    assert "QA_RATE_BUDGET_DETAIL" in out
    assert "QA_RATE_BUDGET_WAITING_UNTIL" in out
    assert "QA_RATE_BUDGET_RESUMED" in out


def test_main_writes_reason_remaining_reset_and_wait_to_step_summary(tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_RUN_ID", "61")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    slept = []
    assert mod.main(
        read=lambda: payload(0, EPOCH + 1800),
        sleep=slept.append,
        now=lambda: NOW,
    ) == 0
    assert slept == [1800 + mod.RESET_MARGIN_SECONDS + 1]
    text = summary.read_text(encoding="utf-8")
    assert "QA_RATE_BUDGET_WAIT" in text
    assert "- remaining: `0` (minimum `300`)" in text
    assert "- reset_at: `2026-12-22T15:11:49Z`" in text
    assert "- wait_seconds: `1806`" in text
    assert "- resume_at: `2026-12-22T15:11:55Z`" in text
    assert "- can_execute: `false`" in text


def test_workflow_waits_before_minting_any_working_token():
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["qa"]
    names = [step["name"] for step in job["steps"]]
    probe = names.index("Mint rate-budget probe token")
    wait = names.index("Wait for the QA App hourly allowance when it is nearly spent")
    assert wait == probe + 1
    assert wait < names.index("Mint least-privilege QA read token")
    assert wait < names.index("Mint checks-only App token")
    step = job["steps"][wait]
    assert step["env"] == {"GH_TOKEN": "${{ steps.budget_app.outputs.token }}"}
    assert "continue-on-error" not in step and "if" not in step
    permissions = {k: v for k, v in job["steps"][probe]["with"].items() if k.startswith("permission-")}
    assert permissions == {"permission-contents": "read"}
    # The longest wait plus the original 15 minutes of QA work fits the job.
    longest = mod.MAX_WAIT_SECONDS + mod.RESET_MARGIN_SECONDS + mod.SPREAD_SECONDS
    assert job["timeout-minutes"] * 60 >= longest + 15 * 60
