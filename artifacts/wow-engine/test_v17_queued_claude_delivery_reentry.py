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


def test_missing_target_is_held_while_the_failure_is_fresh():
    """#1021: under 24 h, a scheduled (no-target) dispatch keeps the old hold."""
    fresh = dt.datetime(2026, 10, 24, 7, 41, 5, tzinfo=dt.timezone.utc)  # 23h59m59s
    decision = module.admission("anthropic", 72, _read_factory(target="AUTO"),
                                target_incident="", now=fresh)
    assert decision["status"] == "HELD"
    assert decision["code"].startswith("PROVIDER_WORKER_FAILED_REVIEW_REQUIRED")


def test_missing_target_reprobes_once_the_failure_is_24h_old():
    """#1021: the 10-23 NOT_REPAIRABLE run must not hold scheduled Claude forever."""
    for now in (dt.datetime(2026, 10, 24, 7, 41, 6, tzinfo=dt.timezone.utc), CLOCK):
        decision = module.admission("anthropic", 72, _read_factory(target="AUTO"),
                                    target_incident="", now=now)
        assert decision == {"status": "ADMITTED", "code": "PROVIDER_STALE_FAILURE_REPROBE",
                            "can_execute": False}, now


def test_stale_reprobe_scope():
    """Time-based and bounded: any >=24h non-provider failure, never an unread job."""
    for mode in ("bad-step", "duplicate", "bad-log"):
        decision = module.admission("anthropic", 72, _read_factory(target="AUTO", mode=mode),
                                    target_incident="", now=CLOCK)
        assert decision["code"] == "PROVIDER_STALE_FAILURE_REPROBE", mode
    unread = module.admission("anthropic", 72, _read_factory(target="AUTO", mode="unverified"),
                              target_incident="", now=CLOCK)
    assert unread["status"] == "HELD"
    # A delivery outcome carrying a provider signal stays held while fresh, and
    # after 24 h is re-probed (already past the 2 h provider cooldown).
    fresh = dt.datetime(2026, 10, 23, 9, 0, tzinfo=dt.timezone.utc)
    for now, status in ((fresh, "HELD"), (CLOCK, "ADMITTED")):
        provider = module.admission("anthropic", 72, _read_factory(target="AUTO", mode="provider"),
                                    target_incident="", now=now)
        assert provider["status"] == status, now
    # Explicit targets are unchanged by the stale rule (A -> B -> A still held).
    for mode in ("bad-step", "duplicate", "bad-log"):
        targeted = module.admission("anthropic", 72, _read_factory(mode=mode),
                                    target_incident="1021", now=CLOCK)
        assert targeted["status"] == "HELD", mode


def test_stale_reprobe_is_anthropic_only():
    decision = module.admission("openai", 72, _read_factory(target="AUTO"),
                                target_incident="", now=CLOCK)
    assert decision.get("code") != "PROVIDER_STALE_FAILURE_REPROBE"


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
