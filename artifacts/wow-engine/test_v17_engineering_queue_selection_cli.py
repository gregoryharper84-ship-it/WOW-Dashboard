"""Regression tests for Package I queue selection CLI and workflow selection step.

Covers EMPTY_QUEUE output, P1 RAPID lane, and bare P0_ lease handling.
"""
from __future__ import annotations

from datetime import timedelta
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import textwrap

import pytest

ENGINE = Path(__file__).resolve().parent
ROOT = ENGINE.parents[1]
sys.path.insert(0, str(ENGINE))

import test_v17_engineering_autonomous_restoration as base  # noqa: E402

NOW = base.NOW
iso = base.iso
entry = base.entry
manifest = base.manifest
issue = base.issue
providers = base.providers


def _run_select_cli(
    case_dir: Path, doc: dict, issues: list[dict],
) -> tuple[subprocess.CompletedProcess, dict, str]:
    case_dir.mkdir(parents=True, exist_ok=True)
    files = {"manifest": doc, "issues": issues, "prs": [], "runs": [], "providers": providers()}
    for name, payload in files.items():
        (case_dir / f"{name}.json").write_text(json.dumps(payload))
    github_output = case_dir / "github-output"
    github_output.write_text("")
    script = ENGINE / "v17" / "engineering_autonomous_dispatch.py"
    selected = subprocess.run(
        [sys.executable, str(script), "select",
         "--manifest", str(case_dir / "manifest.json"),
         "--issues", str(case_dir / "issues.json"),
         "--prs", str(case_dir / "prs.json"),
         "--runs", str(case_dir / "runs.json"),
         "--now", iso(NOW), "--output", str(case_dir / "selection.json"),
         "--github-output", str(github_output)],
        capture_output=True, text=True, env=dict(os.environ), check=False,
    )
    selection = json.loads((case_dir / "selection.json").read_text()) if selected.returncode == 0 else {}
    return selected, selection, github_output.read_text()


def _run_route_cli(case_dir: Path) -> dict:
    script = ENGINE / "v17" / "engineering_autonomous_dispatch.py"
    routed = subprocess.run(
        [sys.executable, str(script), "route",
         "--selection", str(case_dir / "selection.json"),
         "--providers", str(case_dir / "providers.json")],
        capture_output=True, text=True, env=dict(os.environ), check=False,
    )
    assert routed.returncode == 0, routed.stderr
    return json.loads(routed.stdout)


@pytest.mark.parametrize(
    "name, doc, issues, expected_state, expected_reason",
    [
        ("empty", manifest(entry(1988, keys=("NBA_PROPS",))), [], "EMPTY_QUEUE", "EMPTY_QUEUE"),
        (
            "p1_rapid",
            manifest(entry(487, severity="P1", lane="RAPID", lease=None, keys=("X",))),
            [issue(487)],
            "BLOCKED_QUEUE",
            "STANDARD_LANE_INVALID",
        ),
        (
            "p0_lease_empty",
            manifest(entry(1988, lease="P0_", amrt=False)),
            [issue(1988)],
            "BLOCKED_QUEUE",
            "P0_DOMAIN_LEASE_MISSING",
        ),
    ],
)
def test_cli_select_returns_typed_result_for_empty_and_malformed_queues(
    tmp_path, name, doc, issues, expected_state, expected_reason,
):
    case_dir = tmp_path / name
    selected, selection, output = _run_select_cli(case_dir, doc, issues)
    assert selected.returncode == 0, selected.stderr
    assert selection["state"] == expected_state
    assert selection["selected"] is None
    assert selection["queue"]["eligible_count"] == 0
    assert selection["queue"]["blocked_count"] == (0 if expected_state == "EMPTY_QUEUE" else 1)
    assert f"selection_state={expected_state}" in output
    assert f"selection_reason={selection['reason']}" in output
    assert f"queue_open_count={len(issues)}" in output
    assert f"queue_blocked_count={selection['queue']['blocked_count']}" in output
    assert "selected_incident=\n" in output
    assert "selected_lease_group=GLOBAL" in output
    if expected_state == "EMPTY_QUEUE":
        assert selection["reason"] == "EMPTY_QUEUE"
        assert selection["blocked"] == []
    else:
        assert expected_reason in selection["blocked_reason_codes"]
        assert expected_reason in selection["reason"]
        assert any(expected_reason in item["reasons"] for item in selection["blocked"])
    routed = _run_route_cli(case_dir)
    assert (routed["action"], routed["provider"]) == ("NO_ACTION", "none")
    assert routed["reason"] == selection["reason"]
    assert routed["target_incident"] == ""
    assert routed["lease_group"] == "GLOBAL"
    assert routed["queue_state"] == expected_state
    assert routed["can_execute"] is False
    assert routed["terminal_authority"] == "V17_TERMINAL_REDUCER"


def _run_selection_step(
    case_dir: Path, issues: list[dict], *, manifest_path: Path | None = None,
    prs: list[dict] | None = None,
) -> tuple[subprocess.CompletedProcess, dict, dict[str, str]]:
    case_dir.mkdir(parents=True, exist_ok=True)
    fixture = case_dir / "fixture"
    fixture.mkdir()
    (fixture / "issues.json").write_text(json.dumps(issues))
    (fixture / "prs.json").write_text(json.dumps(prs or []))
    bin_dir = case_dir / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, sys
        args = sys.argv[1:]
        if args[:2] == ["issue", "list"]:
            print(open({str(fixture / 'issues.json')!r}, encoding="utf-8").read()); raise SystemExit(0)
        if args[:2] == ["pr", "list"]:
            print(open({str(fixture / 'prs.json')!r}, encoding="utf-8").read()); raise SystemExit(0)
        if args[:1] == ["api"]:
            print(json.dumps({{"total_count": 0, "workflow_runs": []}})); raise SystemExit(0)
        raise SystemExit(9)
    """))
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    python = bin_dir / "python"
    python.write_text(f"#!/usr/bin/env bash\nexec '{sys.executable}' \"$@\"\n")
    python.chmod(python.stat().st_mode | stat.S_IEXEC)
    script = base._selection_step_run()
    if manifest_path is not None:
        script = script.replace(
            "artifacts/wow-engine/v17/engineering_dispatch_manifest.json",
            str(manifest_path),
        )
    output = case_dir / "github-output"
    output.write_text("")
    env = dict(
        os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
        RUNNER_TEMP=str(case_dir), GITHUB_OUTPUT=str(output),
        GITHUB_REPOSITORY="test/repo", GH_TOKEN="test-token",
    )
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
    )
    outputs = dict(
        line.split("=", 1) for line in output.read_text().splitlines()
        if "=" in line
    )
    selection_path = case_dir / "wow-autonomous-selection.json"
    selection = json.loads(selection_path.read_text()) if selection_path.exists() else {}
    return result, selection, outputs


@pytest.mark.parametrize(
    "name, doc, issues, expected_state, expected_reason",
    [
        ("empty", None, [], "EMPTY_QUEUE", "EMPTY_QUEUE"),
        (
            "p1_rapid",
            manifest(entry(487, severity="P1", lane="RAPID", lease=None, keys=("X",))),
            [issue(487)],
            "BLOCKED_QUEUE",
            "STANDARD_LANE_INVALID",
        ),
        (
            "p0_lease_empty",
            manifest(entry(1988, lease="P0_", amrt=False)),
            [issue(1988)],
            "BLOCKED_QUEUE",
            "P0_DOMAIN_LEASE_MISSING",
        ),
    ],
)
def test_selection_step_returns_typed_result_for_empty_and_malformed_queues(
    tmp_path, name, doc, issues, expected_state, expected_reason,
):
    case_dir = tmp_path / name
    manifest_path = None
    if doc is not None:
        case_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = case_dir / "manifest.json"
        manifest_path.write_text(json.dumps(doc))
    result, selection, outputs = _run_selection_step(case_dir, issues, manifest_path=manifest_path)
    assert result.returncode == 0, result.stderr
    assert selection["state"] == expected_state
    assert outputs["selection_state"] == expected_state
    assert outputs["queue_open_count"] == str(len(issues))
    assert outputs["queue_blocked_count"] == ("0" if expected_state == "EMPTY_QUEUE" else "1")
    assert outputs["selected_incident"] == ""
    assert outputs["selected_lease_group"] == "GLOBAL"
    if expected_state == "EMPTY_QUEUE":
        assert selection["reason"] == "EMPTY_QUEUE"
        assert outputs["selection_reason"] == "EMPTY_QUEUE"
    else:
        assert expected_reason in selection["reason"]
        assert expected_reason in outputs["selection_reason"]
        assert expected_reason in selection["blocked_reason_codes"]
    route_dir = case_dir / "route"
    route_dir.mkdir()
    route_env = base._route_env(
        route_dir,
        EVENT_NAME="workflow_dispatch",
        FORCE_PROVIDER="auto",
        AUTO_SELECTION_STATE=outputs["selection_state"],
        AUTO_SELECTION_REASON=outputs["selection_reason"],
        AUTO_SELECTED_REASON=outputs.get("selected_reason", ""),
        AUTO_TARGET_INCIDENT=outputs.get("selected_incident", ""),
        AUTO_SELECTION_LEASE_GROUP=outputs.get("selected_lease_group", "GLOBAL"),
    )
    routed = subprocess.run(
        ["bash", "-c", base._route_script()], env=route_env,
        capture_output=True, text=True, timeout=30,
    )
    assert routed.returncode == 0, routed.stderr
    receipt = json.loads((route_dir / "provider-route.json").read_text())
    assert (receipt["action"], receipt["provider"]) == ("NO_ACTION", "none")
    assert receipt["reason"] == outputs["selection_reason"]
    assert receipt["target_incident"] == ""
    assert receipt["lease_group"] == "GLOBAL"
    assert receipt["queue_state"] == expected_state
    assert receipt["can_execute"] is False
    assert receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_selection_step_gates_existing_pr_resume_on_failed_check_evidence(tmp_path):
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    passing = {
        "__typename": "CheckRun", "name": "WOW Independent QA exact-head",
        "status": "completed", "conclusion": "success",
    }
    green_dir = tmp_path / "green"
    green_dir.mkdir()
    green_manifest = green_dir / "manifest.json"
    green_manifest.write_text(json.dumps(doc))
    result, selection, outputs = _run_selection_step(
        green_dir, [issue(1988)], manifest_path=green_manifest,
        prs=[base.pr(3300, incident=1988, checks=(passing,))],
    )
    assert result.returncode == 0, result.stderr
    assert selection["state"] == "BLOCKED_QUEUE"
    assert outputs["selection_state"] == "BLOCKED_QUEUE"
    assert "EXISTING_PR_NO_REPAIR_EVIDENCE" in selection["reason"]
    assert outputs["selected_incident"] == ""

    failed_dir = tmp_path / "failed"
    failed_dir.mkdir()
    failed_manifest = failed_dir / "manifest.json"
    failed_manifest.write_text(json.dumps(doc))
    result, selection, outputs = _run_selection_step(
        failed_dir, [issue(1988)], manifest_path=failed_manifest,
        prs=[base.pr(3300, incident=1988)],
    )
    assert result.returncode == 0, result.stderr
    assert selection["state"] == "TARGET_SELECTED"
    assert outputs["selected_incident"] == "1988"
    assert outputs["selected_reason"] == "RESUME_EXISTING_PR"
    assert outputs["selected_repair_pr"] == "3300"
    assert outputs["selected_repair_head_sha"] == base.HEAD_A
    assert selection["selected"]["repair_evidence"] == [
        "WOW required-three regression",
    ]


def test_cli_select_publishes_blocked_failover_for_failed_attempt_only(tmp_path):
    doc = manifest(
        entry(1988, rank=1, keys=("NBA_PROPS",), lease="P0_NBA_RESTORE"),
        entry(1021, rank=2, keys=("ENG_AUTOMATION",), lease="P0_ENGINEERING_AUTONOMY",
              stream="AUTONOMY_RESTORE"),
    )
    failed = base.run(970, incident=1988, lease="P0_NBA_RESTORE", conclusion="failure",
                      updated=NOW - timedelta(minutes=20))
    case_dir = tmp_path / "select"
    case_dir.mkdir()
    files = {
        "manifest": doc,
        "issues": [issue(1988, updated=NOW - timedelta(minutes=60)),
                   issue(1021, updated=NOW - timedelta(minutes=60))],
        "prs": [],
        "runs": [failed],
    }
    for name, payload in files.items():
        (case_dir / f"{name}.json").write_text(json.dumps(payload))
    output = case_dir / "github-output"
    script = ENGINE / "v17" / "engineering_autonomous_dispatch.py"

    def run_select():
        output.write_text("")
        proc = subprocess.run(
            [sys.executable, str(script), "select",
             "--manifest", str(case_dir / "manifest.json"),
             "--issues", str(case_dir / "issues.json"),
             "--prs", str(case_dir / "prs.json"),
             "--runs", str(case_dir / "runs.json"),
             "--now", iso(NOW), "--output", str(case_dir / "selection.json"),
             "--github-output", str(output)],
            capture_output=True, text=True, env=dict(os.environ), check=False,
        )
        assert proc.returncode == 0, proc.stderr
        return dict(line.split("=", 1) for line in output.read_text().splitlines()
                    if "=" in line)

    outputs = run_select()
    assert outputs["selection_state"] == "TARGET_SELECTED"
    assert outputs["selected_incident"] == "1021"
    assert outputs["eligible_p0_incidents"] == "1021"
    assert json.loads(outputs["blocked_failover"]) == [{
        "incident_id": "1988", "latest_conclusion": "failure",
        "latest_run_id": 970, "lease_group": "P0_NBA_RESTORE",
    }]

    # At the attempt cap an unchanged failure must not reach another provider.
    (case_dir / "runs.json").write_text(json.dumps([
        base.run(970 + n, incident=1988, lease="P0_NBA_RESTORE", conclusion="failure",
                 updated=NOW - timedelta(minutes=60 - 20 * n)) for n in range(3)]))
    outputs = run_select()
    assert json.loads(outputs["blocked_failover"]) == []
    selection = json.loads((case_dir / "selection.json").read_text())
    assert [row["reasons"] for row in selection["blocked"]
            if row["incident_id"] == "1988"] == [["ATTEMPT_CAP_REACHED"]]
    (case_dir / "runs.json").write_text(json.dumps([failed]))

    # An owner hold keeps the blocked incident out of failover.
    (case_dir / "issues.json").write_text(json.dumps([
        issue(1988, updated=NOW - timedelta(minutes=60), labels=("needs-owner",)),
        issue(1021, updated=NOW - timedelta(minutes=60)),
    ]))
    outputs = run_select()
    assert json.loads(outputs["blocked_failover"]) == []

    # A failed attempt with new PR evidence resumes that PR, not a new one.
    (case_dir / "issues.json").write_text(json.dumps([
        issue(1988, updated=NOW - timedelta(minutes=60)),
        issue(1021, updated=NOW - timedelta(minutes=60)),
    ]))
    (case_dir / "runs.json").write_text("[]")
    (case_dir / "prs.json").write_text(json.dumps([base.pr(3300, incident=1988)]))
    outputs = run_select()
    assert json.loads(outputs["blocked_failover"]) == []
    assert outputs["selected_incident"] == "1988"
    assert outputs["selected_reason"] == "RESUME_EXISTING_PR"
    assert outputs["selected_repair_pr"] == "3300"
    assert outputs["selected_repair_head_sha"] == base.HEAD_A
