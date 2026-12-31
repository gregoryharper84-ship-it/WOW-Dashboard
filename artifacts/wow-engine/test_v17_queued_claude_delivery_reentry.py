"""Offline cross-stage Claude task-only admission tests; no paid API calls."""
import datetime as dt
import importlib.util
import json
from pathlib import Path
import sys

SRC = Path(__file__).resolve().parent / "v17" / "engineering_provider_worker_admission.py"
sys.path.insert(0, str(SRC.parent))
spec = importlib.util.spec_from_file_location("worker_delivery_reentry", SRC)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
CLOCK = dt.datetime(2026, 11, 3, 5, 30, tzinfo=dt.timezone.utc)
REPO = "gregoryharper84-ship-it/WOW-Dashboard"
FLOW = "wow-v17-claude-engineering-worker.yml"


def _read_factory(*, previous="1150", target="1021", mode="valid"):
    steps = [
        {"name": name, "status": "completed", "conclusion": result}
        for name, result in module.DELIVERY_ONLY_STEPS
    ]
    if mode == "bad-step":
        steps[0]["conclusion"] = "failure"
    job = {"run_id": 71, "name": module.WORKFLOWS["anthropic"][1],
           "status": "completed", "conclusion": "failure", "steps": steps,
           "completed_at": "2026-10-23T07:41:06Z"}
    lines = [
        f"2026-10-23T07:41:06Z ##[error]ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE: incident={previous}; triage repairable=false."
    ]
    if mode == "provider":
        lines.append("##[error]rate_limit_error")
    if mode == "policy":
        lines = ["##[error]ACTIONABLE_REPAIR_POLICY_BOUNDARY: incident=1150; forbidden"]
    if mode == "duplicate":
        lines.append(lines[0])
    if mode == "bad-log":
        lines = ["echo '::error::ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE: incident=1150'"]

    def read(cmd):
        path = cmd[2] if len(cmd) > 2 else ""
        if "/actions/workflows/" in path:
            return json.dumps({"total_count": 2, "workflow_runs": [
                {"id": 72, "run_attempt": 1, "status": "in_progress",
                 "display_title": f"wow-v17-claude-engineering-worker lease=GLOBAL incident={target}"},
                {"id": 71, "run_attempt": 1, "status": "completed", "conclusion": "failure",
                 "head_branch": "main", "event": "workflow_dispatch",
                 "path": f".github/workflows/{FLOW}"}
            ]})
        if "/actions/runs/71/attempts/1/jobs?" in path:
            if mode == "unverified":
                raise ValueError("job API unavailable")
            return json.dumps({"total_count": 1, "jobs": [job]})
        if cmd[:3] == ["gh", "run", "view"]:
            return "\n".join(lines)
        if "/issues/" in path and "/events?" in path:
            return "[]"  # no owner resolution recorded
        raise AssertionError("Unexpected authenticated GitHub request: " + repr(cmd))
    return read


def test_new_target_after_authenticated_task_refusal():
    decision = module.admission("anthropic", 72, _read_factory(),
                                target_incident="1021", now=CLOCK)
    assert decision["status"] == "ADMITTED"
    assert decision["code"] == "PROVIDER_TASK_ONLY_DIFFERENT_INCIDENT"
    assert decision["can_execute"] is False


def test_same_or_invalid_target_is_held():
    for value in ("1150", "AUTO", "0", "1150;malicious"):
        decision = module.admission(
            "anthropic", 72, _read_factory(target=value),
            target_incident=value, now=CLOCK,
        )
        assert decision["status"] == "HELD", value


def test_auto_selected_different_incident_uses_existing_verified_refusal():
    for now in (dt.datetime(2026, 10, 24, 7, 41, 5, tzinfo=dt.timezone.utc), CLOCK):
        decision = module.admission("anthropic", 72, _read_factory(target="AUTO"),
                                    selected_incident="1021", now=now)
        assert decision == {"status": "ADMITTED",
                            "code": "PROVIDER_TASK_ONLY_DIFFERENT_INCIDENT",
                            "can_execute": False}


def test_auto_same_incident_and_missing_selection_remain_held():
    for selected in (None, "", "1150", "AUTO", "0", "1150;malicious"):
        decision = module.admission("anthropic", 72, _read_factory(target="AUTO"),
                                    selected_incident=selected, now=CLOCK)
        assert decision["status"] == "HELD", selected
    mismatch = module.admission("anthropic", 72, _read_factory(),
                                target_incident="1021", selected_incident="1200", now=CLOCK)
    assert mismatch["status"] == "HELD"


def test_auto_unverified_and_policy_failures_never_expire():
    for mode in ("bad-step", "duplicate", "bad-log", "unverified", "provider"):
        decision = module.admission("anthropic", 72, _read_factory(target="AUTO", mode=mode),
                                    selected_incident="1021", now=CLOCK)
        assert decision["status"] == "HELD", mode
    # Owner decision (#1021, 2026-12-14): a policy boundary holds only the
    # incident it names, and that hold never expires with age.
    for now in (CLOCK, dt.datetime(2027, 6, 1, tzinfo=dt.timezone.utc)):
        same = module.admission("anthropic", 72, _read_factory(target="AUTO", mode="policy"),
                                selected_incident="1150", now=now)
        assert same == {"status": "HELD", "can_execute": False,
                        "code": "PROVIDER_WORKER_FAILED_REVIEW_REQUIRED:"
                                "ACTIONABLE_REPAIR_POLICY_BOUNDARY",
                        "terminal_authority": "V17_TERMINAL_REDUCER"}
    other = module.admission("anthropic", 72, _read_factory(target="AUTO", mode="policy"),
                             selected_incident="1021", now=CLOCK)
    assert other == {"status": "ADMITTED", "code": "PROVIDER_TASK_ONLY_DIFFERENT_INCIDENT",
                     "can_execute": False}


def test_auto_history_preserves_same_incident_refusal_after_healthy_worker():
    for middle_success in (False, True):
        held = module.admission("anthropic", 73,
                                _three_run_history(target="AUTO", middle_success=middle_success),
                                selected_incident="1150", now=CLOCK)
        assert held["status"] == "HELD"
        admitted = module.admission("anthropic", 73,
                                    _three_run_history(target="AUTO", middle_success=middle_success),
                                    selected_incident="1021", now=CLOCK)
        assert admitted["status"] == "ADMITTED"


def test_provider_failure_and_incomplete_provenance_never_reenter():
    for mode in ("bad-step", "provider", "duplicate", "bad-log", "unverified"):
        decision = module.admission("anthropic", 72, _read_factory(mode=mode),
                                    target_incident="1021", now=CLOCK)
        assert decision["status"] == "HELD", mode


def test_source_job_target_binding_is_mandatory():
    decision = module.admission("anthropic", 72, _read_factory(target="1150"),
                                target_incident="1021", now=CLOCK)
    assert decision["status"] == "HELD"


def test_claude_workflow_passes_its_own_exact_target():
    workflow = (Path(__file__).resolve().parents[2] /
                ".github/workflows/wow-v17-claude-engineering-worker.yml").read_text()
    block = workflow.split(
        "- name: Recheck anthropic provider breaker under the global writer mutex", 1
    )[1].split("- name: Engineering Lead agent", 1)[0]
    assert "TARGET_INCIDENT:" in block
    assert "inputs.target_incident" in block
    assert "--target-incident" in block
    assert "--selected-incident" in block
    assert "steps.dispatch.outputs.restoration" in block
    assert "PROVIDER_WORKER_SELECTED_TARGET_MISMATCH" in block
    assert "engineering_provider_worker_admission.py" in block



def _three_run_history(*, target="1150", middle_success=False):
    """Authenticated simulated A -> B -> requested target, without paid calls."""
    incidents = {71: "1150", 72: "1200"}
    def read(cmd):
        path = cmd[2] if len(cmd) > 2 else ""
        if "/actions/workflows/" in path:
            return json.dumps({"total_count": 3, "workflow_runs": [
                {"id": 73, "run_attempt": 1, "status": "in_progress",
                 "display_title": f"wow-v17-claude-engineering-worker lease=GLOBAL incident={target}"},
                *[
                    {"id": ident, "run_attempt": 1, "status": "completed",
                     "conclusion": "success" if ident == 72 and middle_success else "failure",
                     "head_branch": "main", "event": "workflow_dispatch",
                     "path": f".github/workflows/{FLOW}"}
                    for ident in (72, 71)
                ],
            ]})
        for ident in (72, 71):
            if f"/actions/runs/{ident}/attempts/1/jobs?" in path:
                succeeded = ident == 72 and middle_success
                steps = (
                    [{"name": module.AGENT_STEP, "status": "completed",
                      "conclusion": "success"}]
                    if succeeded else
                    [{"name": name, "status": "completed", "conclusion": conclusion}
                     for name, conclusion in module.DELIVERY_ONLY_STEPS]
                )
                return json.dumps({"total_count": 1, "jobs": [{
                    "run_id": ident, "name": module.WORKFLOWS["anthropic"][1],
                    "status": "completed",
                    "conclusion": "success" if succeeded else "failure",
                    "steps": steps, "completed_at": "2026-10-23T07:41:06Z",
                }]})
        if cmd[:3] == ["gh", "run", "view"]:
            incident = incidents[int(cmd[3])]
            return (
                "2026-10-23T07:41:06Z "
                f"##[error]ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE: incident={incident}; "
                "triage repairable=false."
            )
        if "/issues/" in path and "/events?" in path:
            return "[]"  # no owner resolution recorded
        raise AssertionError("Unexpected authenticated GitHub request: " + repr(cmd))
    return read


def test_historical_same_incident_refusal_blocks_reentry():
    # Re-asking for incident A must not be admitted merely because the
    # immediately preceding attempt was B, including after a healthy B.
    for middle_success in (False, True):
        decision = module.admission(
            "anthropic", 73,
            _three_run_history(target="1150", middle_success=middle_success),
            target_incident="1150", now=CLOCK,
        )
        assert decision["status"] == "HELD", decision
        assert "ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE" in decision["code"]
        assert decision["can_execute"] is False


def test_new_incident_after_two_independent_refusals_remains_eligible():
    decision = module.admission(
        "anthropic", 73, _three_run_history(target="1021"),
        target_incident="1021", now=CLOCK,
    )
    assert decision == {
        "status": "ADMITTED",
        "code": "PROVIDER_TASK_ONLY_DIFFERENT_INCIDENT",
        "can_execute": False,
    }



def test_claude_empty_queue_guard_executes(tmp_path):
    import os
    import shutil
    import subprocess
    import textwrap
    assert shutil.which("jq"), "workflow contract requires jq"
    workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/wow-v17-claude-engineering-worker.yml").read_text()
    guard = textwrap.dedent(workflow.split("# BEGIN_WOW_EMPTY_QUEUE_GUARD\n", 1)[1].split("          # END_WOW_EMPTY_QUEUE_GUARD", 1)[0])
    packet = tmp_path / "artifacts/wow-engine/v17/.agent-handoff/dispatch.json"
    packet.parent.mkdir(parents=True)
    out = tmp_path / "output"
    def run(payload, selected="", requested="", acceleration=""):
        packet.write_text(payload)
        out.write_text("")
        env = dict(os.environ, GITHUB_OUTPUT=str(out), SELECTED_INCIDENT=selected,
                   TARGET_INCIDENT=requested, SELECTED_ACCELERATION=acceleration)
        result = subprocess.run(["bash", "-euo", "pipefail", "-c", guard], cwd=tmp_path, env=env, capture_output=True, text=True)
        return result.returncode, out.read_text().strip()
    lane = {"incident_id": None, "severity": "NONE", "state": "NONE"}
    empty = {"restoration": dict(lane), "acceleration": dict(lane), "can_execute": False, "terminal_authority": "V17_TERMINAL_REDUCER"}
    payload = json.dumps(empty)
    assert run(payload) == (0, "mode=NO_ACTION")
    assert run(payload, requested="1952")[0] != 0
    assert run(payload, acceleration="1952")[0] != 0
    assert run(payload + "\n{}")[0] != 0
    for bad in ({}, {**empty, "can_execute": True}, {**empty, "can_execute": 0},
                {**empty, "terminal_authority": "OTHER"},
                {**empty, "restoration": {"severity": "NONE", "state": "NONE"}},
                {**empty, "acceleration": None},
                {**empty, "acceleration": {**lane, "incident_id": "1952"}}):
        assert run(json.dumps(bad))[0] != 0
    assert run("not json")[0] != 0
    assert run(payload, selected="1021", acceleration="1952") == (0, "mode=CHECK_TARGET")


def test_claude_no_action_is_not_inference_or_delivery():
    from tests.worker_workflow_view import resolved_text
    workflow = resolved_text(Path(__file__).resolve().parents[2]
                             / ".github/workflows/wow-v17-claude-engineering-worker.yml")
    assert "if: steps.selection.outputs.mode == 'CHECK_TARGET'" in workflow
    admission = workflow.split("- name: Recheck anthropic provider breaker under the global writer mutex", 1)[1].split("- name: Deterministic repair lane", 1)[0]
    assert admission.index('== "NO_ACTION"') < admission.index('engineering_provider_worker_admission.py')
    assert "'admission_status=NOT_REQUIRED'" in admission
    assert "PROVIDER_WORKER_SELECTED_TARGET_MISMATCH" in admission
    assert 'LEASE_STATE=RELEASED_ON_NO_ACTION' in workflow
    assert 'LEAD_ACTION=NO_ACTION' in workflow
    assert "if: steps.provider_admission.outputs.mode == 'INFERENCE_AVAILABLE'" in workflow
    assert "if: always() && steps.lead.outputs.action == 'REPAIR'" in workflow
