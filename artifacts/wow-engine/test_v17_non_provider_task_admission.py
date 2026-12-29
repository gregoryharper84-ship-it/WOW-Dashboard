"""#1021: typed non-provider task failures are not provider-capacity evidence.

Offline regression for run 50420568744: auth + Lead succeeded, then triage
packet normalization failed with a unique GitHub-emitted
ACTIONABLE_REPAIR_TRIAGE_FAILED: incident=1951. Valid quota/owner-hold,
ambiguous/incomplete evidence, and older same-incident policy refusals stay held.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "v17" / "engineering_provider_worker_admission.py"
sys.path.insert(0, str(SRC.parent))
spec = importlib.util.spec_from_file_location("non_provider_task_admission", SRC)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

NOW = dt.datetime(2026, 12, 19, 13, 0, tzinfo=dt.timezone.utc)
SELF = 900
POLICY = "ACTIONABLE_REPAIR_POLICY_BOUNDARY"
TRIAGE = "ACTIONABLE_REPAIR_TRIAGE_FAILED"
REVIEW = "PROVIDER_WORKER_FAILED_REVIEW_REQUIRED:"
FAILED_CODE = "PROVIDER_TASK_FAILURE_NON_PROVIDER:" + TRIAGE


def _steps(provider="anthropic"):
    names = [
        (module.AUTH_STEPS[provider], "success"),
        ("Engineering Lead agent", "success"),
        ("Research / Root-Cause Triage agent", "success"),
        ("Normalize Triage packet", "failure"),
        ("Specialist diagnostic subagent", "skipped"),
        ("Implementation agent", "skipped"),
        ("Enforce actionable repair delivery", "failure"),
    ]
    return [{"name": n, "status": "completed", "conclusion": c} for n, c in names]


def _log(code=TRIAGE, incident="1951", extra=""):
    return (f"2026-12-19T00:52:34Z ##[error]{code}: incident={incident}; "
            f"triage outcome=failure.\n{extra}")


def _run(ident, *, log=None, steps=None, completed="2026-12-19T00:52:41Z"):
    return {"id": ident, "log": _log() if log is None else log,
            "steps": _steps() if steps is None else steps,
            "completed": completed}


def _reader(history, *, provider="anthropic", title="2749"):
    workflow, job_name = module.WORKFLOWS[provider]
    inventory = [{"id": SELF, "run_attempt": 1, "status": "in_progress",
                  "display_title": f"{workflow.removesuffix('.yml')} lease=GLOBAL incident={title}"}]
    for item in history:
        inventory.append({"id": item["id"], "run_attempt": 1, "status": "completed",
                          "conclusion": "failure", "head_branch": "main",
                          "event": "workflow_dispatch",
                          "path": f".github/workflows/{workflow}"})
    by_id = {item["id"]: item for item in history}

    def read(cmd):
        path = cmd[2] if len(cmd) > 2 else ""
        if "/actions/workflows/" in path:
            return json.dumps({"total_count": len(inventory), "workflow_runs": inventory})
        if "/attempts/1/jobs?" in path:
            item = by_id[int(path.split("/actions/runs/")[1].split("/")[0])]
            return json.dumps({"total_count": 1, "jobs": [{
                "run_id": item["id"], "name": job_name, "status": "completed",
                "conclusion": "failure", "steps": item["steps"],
                "completed_at": item["completed"]}]})
        if cmd[:3] == ["gh", "run", "view"]:
            return by_id[int(cmd[3])]["log"]
        if "/issues/" in path and "/events?" in path:
            return "[]"
        raise AssertionError("unexpected read: " + repr(cmd))
    return read


def admit(history, selected, *, provider="anthropic", target=""):
    return module.admission(provider, SELF, _reader(history, provider=provider, title=selected or "2749"),
                            now=NOW, target_incident=target, selected_incident=selected)


def test_triage_failure_after_invocation_does_not_hold_provider_admission():
    history = [_run(50420568744)]
    for selected in ("2749", "1951"):
        decision = admit(history, selected)
        assert decision == {"status": "ADMITTED", "can_execute": False, "code": FAILED_CODE}


def test_provider_signal_in_same_log_stays_held():
    history = [_run(1, log=_log(extra="##[error]usage limit reached"))]
    decision = admit(history, "2749")
    assert decision["status"] == "HELD"
    assert decision["code"].startswith(REVIEW)


def test_ambiguous_or_unclassified_task_failure_stays_held():
    for log in (_log() + "\n" + _log(),
                _log().replace("##[error]", "echo '::error::"),
                "##[error]Process completed with exit code 2."):
        decision = admit([_run(1, log=log)], "2749")
        assert decision["status"] == "HELD", log
        assert decision["code"].startswith(REVIEW), log


def test_older_same_incident_policy_refusal_still_holds_behind_task_failure():
    policy_log = f"##[error]{POLICY}: incident=1951; governed implementation lease denied."
    policy_steps = [{"name": name, "status": "completed", "conclusion": result}
                    for name, result in module._delivery_only_steps("anthropic")]
    history = [_run(2), _run(1, log=policy_log, steps=policy_steps,
                              completed="2026-12-01T00:00:00Z")]
    assert admit(history, "1951")["code"] == REVIEW + POLICY
    assert admit(history, "2749")["status"] == "ADMITTED"


def test_missing_auth_success_or_lead_success_does_not_qualify():
    for index, conclusion in ((0, "skipped"), (0, "failure"), (1, "failure")):
        steps = _steps()
        steps[index]["conclusion"] = conclusion
        decision = admit([_run(1, steps=steps)], "2749")
        assert decision["status"] == "HELD", (index, conclusion)
        assert decision["code"].startswith(REVIEW)
    # Lead skipped is a non-invoked admission hold, never provider evidence.
    skipped = _steps()
    skipped[1]["conclusion"] = "skipped"
    assert admit([_run(1, steps=skipped)], "2749")["status"] == "ADMITTED"
