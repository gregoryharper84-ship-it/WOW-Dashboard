"""#1021: auto-repair workflow_run wakes collapse per kind (installation API budget).

Offline, structural. No GitHub calls, deploys, providers or model behavior.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "wow-v17-engineering-auto-repair.yml"


def _load():
    text = WORKFLOW.read_text()
    return text, yaml.safe_load(text)


def test_wakes_collapse_by_kind_and_never_cancel_running_work():
    _, wf = _load()
    concurrency = wf["concurrency"]
    group = " ".join(concurrency["group"].split())
    assert concurrency["cancel-in-progress"] is False
    assert group.startswith("wow-v17-engineering-auto-repair-${{")
    assert "head_sha" not in group  # one group per wake kind, not per PR head
    assert "'review-wake'" in group
    assert "source-wake" not in group  # verify wakes removed: no doubled fan-out
    assert group.rstrip("} ").endswith("|| github.run_id")
    for name in ("wow-v17-independent-qa-check", "wow-v17-release-authority-check"):
        assert name in group
    for name in ("'wow-verify'", "'wow-engine-verify'"):
        assert name not in group
    assert group.count("github.event.workflow_run.conclusion == 'success'") == 1


def test_wake_kinds_match_the_jobs_own_gates():
    """A collapsed waiter must qualify for the same jobs as the runs it replaced."""
    _, wf = _load()
    discover_if = " ".join(wf["jobs"]["discover"]["if"].split())
    for name in ("wow-v17-independent-qa-check", "wow-v17-release-authority-check"):
        assert name in discover_if
    preflight_if = " ".join(wf["jobs"]["adoption-readonly-preflight"]["if"].split())
    for name in ("wow-v17-independent-qa-check", "wow-v17-release-authority-check"):
        assert name in preflight_if
    for name in ("'wow-verify'", "'wow-engine-verify'"):
        assert name not in discover_if and name not in preflight_if


def test_read_only_scans_use_the_app_installation_allowance():
    """Read-only jobs must not spend the shared GITHUB_TOKEN allowance."""
    _, wf = _load()
    for job_name in ("discover", "adoption-readonly-preflight"):
        job = wf["jobs"][job_name]
        mints = [step for step in job["steps"]
                 if step.get("uses") == "./.github/actions/wow-readonly-token"]
        assert len(mints) == 1, job_name
        assert mints[0]["continue-on-error"] is True
        assert job.get("environment") == "wow-qa"


def test_no_step_reads_the_triggering_run_so_collapsing_loses_nothing():
    """Collapsing is safe only while steps rescan state instead of reading the event."""
    _, wf = _load()
    leaks = []
    for job_name, job in wf["jobs"].items():
        for step in job.get("steps", []):
            body = " ".join(str(step.get(key, "")) for key in ("run", "with", "env"))
            if re.search(r"github\.event\.workflow_run\.(head_sha|head_branch|pull_requests|id)", body):
                leaks.append(f"{job_name}:{step.get('name')}")
    assert leaks == []


def test_schedule_backstop_remains():
    _, wf = _load()
    on = wf.get("on") or wf.get(True)
    assert any(entry.get("cron") for entry in on["schedule"])
    assert set(on["workflow_run"]["workflows"]) == {
        "wow-v17-independent-qa-check", "wow-v17-release-authority-check",
    }


def test_blocked_pull_request_target_is_replaced_with_main_push():
    text, wf = _load()
    on = wf.get("on") or wf.get(True)
    assert "pull_request_target" not in text
    assert on["push"] == {"branches": ["main"]}
    discover_if = " ".join(wf["jobs"]["discover"]["if"].split())
    preflight_if = " ".join(wf["jobs"]["adoption-readonly-preflight"]["if"].split())
    assert "github.event_name != 'push'" in discover_if
    assert "github.event_name != 'push'" not in preflight_if
    assert wf["jobs"]["adoption-readonly-preflight"]["steps"][0]["with"]["ref"] == "main"
