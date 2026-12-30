"""Green class A/B branches behind main auto-delegate to keep-current without merge."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "wow_green_branch_refresh.py"
MORNING_GREEN = ROOT / ".github" / "workflows" / "wow-v17-morning-green-continuation.yml"
HEALTH = ROOT / ".github" / "workflows" / "wow-v17-daily-snapshot-health.yml"

spec = importlib.util.spec_from_file_location("wow_green_branch_refresh", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
SHA = "a" * 40


def _pr(number, *, body="WOW-Change-Class: A\nIncident: #1\n", draft=False, repo=REPO, created="2026-12-26T00:00:00Z"):
    return {
        "number": number,
        "draft": draft,
        "body": body,
        "created_at": created,
        "mergeable_state": "behind",
        "head": {"sha": f"{number:040d}", "repo": {"full_name": repo}},
    }


def _checks(sha=SHA, **overrides):
    runs = []
    for index, (name, app_id) in enumerate(mod.FIVE_CHECKS.items()):
        run = {
            "id": 100 + index,
            "name": name,
            "head_sha": sha,
            "status": "completed",
            "conclusion": "success",
            "app": {"id": app_id},
        }
        if name in overrides:
            run.update(overrides[name])
        runs.append(run)
    return {"total_count": len(runs), "check_runs": runs}


def test_candidate_selection_is_class_ab_non_draft_same_repo_not_opted_in():
    assert mod.is_candidate(_pr(1), repository=REPO) is True
    crlf = _pr(2, body="WOW-Change-Class: B\r\nIncident: #2\r\n")
    assert mod.is_candidate(crlf, repository=REPO) is True
    assert mod.is_candidate(_pr(3, draft=True), repository=REPO) is False
    assert mod.is_candidate(_pr(4, repo="fork/WOW-Dashboard"), repository=REPO) is False
    assert mod.is_candidate(_pr(5, body="WOW-Change-Class: C\n"), repository=REPO) is False
    assert mod.is_candidate(_pr(6, body="WOW-Change-Class: A\nWOW-Ordinary-Auto-Merge: true\n"), repository=REPO) is False
    assert mod.is_candidate(_pr(7, body="WOW-Change-Class: A\nMorning-Green-Autonomous: true\n"), repository=REPO) is False
    assert mod.is_candidate(_pr(8, body="WOW-Change-Class: A\nx WOW-Ordinary-Auto-Merge: true\n"), repository=REPO) is True


def test_checks_green_requires_all_five_exact_head_app_checks():
    assert mod.checks_green(_checks(), sha=SHA) is True
    name = "WOW Independent QA exact-head"
    assert mod.checks_green(_checks(**{name: {"app": {"id": 1}}}), sha=SHA) is False
    assert mod.checks_green(_checks(**{name: {"conclusion": "failure"}}), sha=SHA) is False
    assert mod.checks_green(_checks(**{name: {"head_sha": "b" * 40}}), sha=SHA) is False
    truncated = _checks()
    truncated["total_count"] = 200
    assert mod.checks_green(truncated, sha=SHA) is False
    missing = _checks()
    missing["check_runs"] = missing["check_runs"][:-1]
    missing["total_count"] = len(missing["check_runs"])
    assert mod.checks_green(missing, sha=SHA) is False
    older_fail = _checks(**{name: {"id": 1, "conclusion": "failure"}})
    newer_success = _checks()[ "check_runs"][3]
    older_fail["check_runs"].append(newer_success)
    older_fail["total_count"] = len(older_fail["check_runs"])
    assert mod.checks_green(older_fail, sha=SHA) is True


def test_refresh_only_dispatches_behind_green_checks_and_reports_waits():
    prs = [_pr(1), _pr(2), _pr(3)]
    details = {
        1: {"state": "open", "draft": False, "mergeable_state": "behind", "head": {"sha": SHA}},
        2: {"state": "open", "draft": False, "mergeable_state": "behind", "head": {"sha": "b" * 40}},
        3: {"state": "open", "draft": False, "mergeable_state": "clean", "head": {"sha": "c" * 40}},
    }
    checks = {SHA: _checks(SHA), "b" * 40: _checks("b" * 40, **{"WOW required-three regression": {"conclusion": "failure"}})}
    dispatched = []
    emitted = []
    mod.refresh_green_branches(
        repository=REPO,
        list_prs=lambda: prs,
        get_pr=lambda number: details[number],
        get_checks=lambda sha: checks[sha],
        dispatch=lambda number, sha: dispatched.append((number, sha)) or True,
        emit=emitted.append,
    )
    assert dispatched == [(1, SHA)]
    assert f"GREEN_BRANCH_REFRESH_DELEGATED:#1:{SHA}" in emitted
    assert f"GREEN_BRANCH_REFRESH_WAIT_CHECKS:#2:{'b' * 40}" in emitted
    assert not any("#3:" in line for line in emitted)


def test_refresh_waits_out_cold_unknown_state_and_handles_read_failure():
    details = {
        1: {"state": "open", "draft": False, "mergeable_state": "unknown", "head": {"sha": SHA}},
    }
    calls = {"pr": 0}
    def get_pr(number):
        calls["pr"] += 1
        if calls["pr"] < 4:
            return details[number]
        return {**details[number], "mergeable_state": "behind"}
    dispatched = []
    slept = []
    mod.refresh_green_branches(
        repository=REPO,
        list_prs=lambda: [_pr(1), _pr(2)],
        get_pr=lambda number: (_ for _ in ()).throw(RuntimeError("boom")) if number == 2 else get_pr(number),
        get_checks=lambda sha: _checks(sha),
        dispatch=lambda number, sha: dispatched.append((number, sha)) or True,
        emit=lambda line: None,
        sleep=slept.append,
    )
    assert slept == [3, 3, 3]
    assert dispatched == [(1, SHA)]


def test_workflow_wires_green_branch_refresh_and_daily_health_checks():
    workflow = yaml.safe_load(MORNING_GREEN.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["ordinary-sweep"]["steps"]
    by_name = {step.get("name"): step for step in steps}
    refresh = by_name["Refresh behind-main branches with five green exact-head checks (never merges)"]
    assert refresh["continue-on-error"] is True
    assert "python3 .github/scripts/wow_green_branch_refresh.py" in refresh["run"]
    assert refresh["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert refresh["env"]["READ_TOKEN"] == "${{ steps.read_token.outputs.token }}"
    health = by_name["Check scheduled Daily snapshot health (never fails main)"]
    assert health["continue-on-error"] is True
    assert "python3 .github/scripts/wow_daily_snapshot_health_monitor.py" in health["run"]
    assert health["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert HEALTH.exists()
