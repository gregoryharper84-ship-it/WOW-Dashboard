"""Run evidence reads the same whether a worker ran as one job or as three (#3376).

The worker is split into trusted admission, agents and trusted delivery. The
dispatcher, the worker's own admission check and the delivery ledger must judge
such a run exactly as they judge the older single-job runs in the history.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from v17 import engineering_delivery_ledger as ledger  # noqa: E402
from v17 import engineering_provider_worker_admission as admission  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
NAME = admission.WORKFLOWS["anthropic"][1]
AUTH, LEAD = admission.AUTH_STEPS["anthropic"], admission.AGENT_STEP


def step(name, conclusion):
    return {"name": name, "status": "completed", "conclusion": conclusion}


def job(suffix, conclusion, steps, run_id=7):
    return {"id": 1, "run_id": run_id, "name": NAME + suffix, "status": "completed",
            "conclusion": conclusion, "steps": steps, "completed_at": "2026-12-30T00:00:00Z"}


def three(admit="success", agents="success", deliver="success", steps=None):
    if steps is None:
        steps = [] if agents == "skipped" else [step(AUTH, "success"), step(LEAD, "success")]
    return [job(" delivery", deliver, [step(ledger.RECEIPT_STEP, "success")]),
            job("", agents, steps), job(" admission", admit, [step("Set up Python", "success")])]


def shell_view(rows):
    """The dispatcher's own jq normalizer, run as written in the workflow."""
    text = (ROOT / ".github/workflows/wow-v17-engineering-provider-dispatcher.yml").read_text()
    body = text.split("          worker_logical_jobs() {\n", 1)[1].split("\n          }\n", 1)[0]
    out = subprocess.run(["bash", "-c", "worker_logical_jobs() {\n" + body + "\n}\nworker_logical_jobs"],
                         input=json.dumps({"total_count": len(rows), "jobs": rows}),
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


@pytest.mark.parametrize("states,expected", [
    (("success", "success", "success"), "success"),
    (("success", "skipped", "success"), "success"),       # NO_ACTION or survival
    (("failure", "skipped", "success"), "failure"),
    (("success", "failure", "failure"), "failure"),
    (("success", "success", "failure"), "failure"),
    (("success", "cancelled", "success"), "cancelled"),
])
def test_three_jobs_become_one_with_the_worst_outcome(states, expected):
    rows = three(*states)
    merged = admission.logical_worker_job(rows, NAME)
    assert (merged["name"], merged["run_id"], merged["conclusion"]) == (NAME, 7, expected)
    names = [s["name"] for s in merged["steps"]]
    assert names.count(AUTH) == names.count(LEAD) == 1
    # Order is execution order, not the order GitHub happened to list the jobs in.
    assert names[0] == "Set up Python" and names[-1] == ledger.RECEIPT_STEP
    assert "id" not in merged  # the failure log must then cover the whole run
    view = shell_view(rows)
    assert view["total_count"] == 1
    assert view["jobs"][0]["conclusion"] == expected
    assert view["jobs"][0]["steps"] == merged["steps"]


def test_agents_never_started_is_proof_that_no_provider_was_called():
    merged = admission.logical_worker_job(three(agents="skipped"), NAME)
    assert [s["conclusion"] for s in merged["steps"] if s["name"] in (AUTH, LEAD)] == [
        "skipped", "skipped"]


def test_a_single_job_run_is_unchanged():
    row = job("", "success", [step(AUTH, "success"), step(LEAD, "success")])
    assert admission.logical_worker_job([row], NAME) is row
    assert shell_view([row]) == {"total_count": 1, "jobs": [row]}


@pytest.mark.parametrize("rows", [
    [], three()[:2], three() + three()[:1],
    [*three()[:2], job(" other", "success", [])],
    [*three()[:2], job(" admission", "success", [], run_id=8)],
    [*three()[:2], {**job(" admission", "success", []), "status": "in_progress"}],
    [*three()[:2], {**job(" admission", "success", []), "steps": None}],
    [*three()[:2], "x"],
])
def test_any_other_shape_is_not_evidence(rows):
    assert admission.logical_worker_job(rows, NAME) is None


def _reader(rows, log=""):
    title = "wow-v17-claude-engineering-worker lease=GLOBAL incident=1021"
    run = {"event": "workflow_dispatch", "head_branch": "main", "run_attempt": 1,
           "path": ".github/workflows/wow-v17-claude-engineering-worker.yml"}

    def read(command):
        if command[:3] == ["gh", "run", "view"]:
            assert "--job" not in command
            return log
        if "/runs?" in command[2]:
            return json.dumps({"total_count": 2, "workflow_runs": [
                {**run, "id": 9, "status": "in_progress", "display_title": title},
                {**run, "id": 7, "status": "completed", "display_title": title,
                 "conclusion": "failure"}]})
        return json.dumps({"total_count": len(rows), "jobs": rows})
    return read


def _admit(rows, log="", incident="1021"):
    return admission.admission("anthropic", 9, _reader(rows, log), target_incident=incident,
                               selected_incident=incident)


def test_worker_admission_accepts_a_healthy_three_job_run():
    assert _admit(three())["code"] == "PREVIOUS_WORKER_HEALTHY"
    assert _admit(three(agents="skipped"))["code"] == "NO_PREVIOUS_PROVIDER_INVOCATION"
    assert _admit(three()[:2])["code"] == "PROVIDER_WORKER_JOB_EVIDENCE_INVALID"


def test_a_refusal_split_over_two_jobs_still_holds_only_its_own_incident():
    """The agents refuse in one job; the typed refusal is printed in the next."""
    agents = [step(name, result) for name, result in admission.DELIVERY_ONLY_STEPS[:-1]]
    rows = three(deliver="failure", steps=agents)
    rows[0]["steps"] = [step("Enforce actionable repair delivery", "failure"),
                        step(ledger.RECEIPT_STEP, "success")]
    log = ("##[error]ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE: incident=1150; "
           "triage repairable=false.")
    assert _admit(rows, log)["code"] == "PROVIDER_TASK_ONLY_DIFFERENT_INCIDENT"
    held = _admit(rows, log, incident="1150")
    assert held["status"] == "HELD"


def test_ledger_finds_the_receipt_step_in_the_delivery_job():
    def read(path):
        if "/jobs?" in path:
            return {"total_count": 3, "jobs": three()}
        if path.endswith("/actions/runs/7"):
            return {"id": 7, "path": ledger.WORKFLOW_PATH, "event": "workflow_dispatch",
                    "head_branch": "main", "status": "completed", "run_attempt": 1,
                    "display_title": "wow-v17-claude-engineering-worker lease=G incident=1021"}
        raise LookupError(path)
    # Reaching the comment lookup means the job evidence was accepted.
    with pytest.raises(LookupError, match="comments"):
        ledger.find_receipt(read, 7)
