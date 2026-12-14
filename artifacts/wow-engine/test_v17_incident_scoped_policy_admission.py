"""#1021: incident-scoped refusals in provider worker admission (offline).

Owner decision 2026-12-14: a verified ACTIONABLE_REPAIR_POLICY_BOUNDARY holds
only the incident it names. Unrelated eligible incidents continue through the
existing admission checks. Provider quota, credential and authentication
breakers, in-flight writer holds and unknown failures stay fail-closed.
No network, no provider call; can_execute=false.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent / "v17" / "engineering_provider_worker_admission.py"
sys.path.insert(0, str(SRC.parent))
spec = importlib.util.spec_from_file_location("incident_scoped_admission", SRC)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

NOW = dt.datetime(2026, 12, 15, 2, 0, tzinfo=dt.timezone.utc)
REPO = module.REPO
SELF = 900
POLICY = "ACTIONABLE_REPAIR_POLICY_BOUNDARY"
NOT_REPAIRABLE = "ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE"
REVIEW = "PROVIDER_WORKER_FAILED_REVIEW_REQUIRED:"


def refusal(code: str, incident: str) -> str:
    return f"2026-12-10T21:47:20Z ##[error]{code}: incident={incident}; governed lease denied."


def delivery_steps(provider: str) -> list[dict]:
    return [{"name": name, "status": "completed", "conclusion": result}
            for name, result in module._delivery_only_steps(provider)]


def held_steps() -> list[dict]:
    # A worker held at admission never reaches the Lead agent.
    return [{"name": module.AGENT_STEP, "status": "completed", "conclusion": "skipped"}]


def failed_agent_steps() -> list[dict]:
    return [{"name": module.AGENT_STEP, "status": "completed", "conclusion": "failure"}]


def run(ident, *, log="", steps=None, completed="2026-12-10T21:47:20Z",
        status="completed", conclusion="failure"):
    return {"id": ident, "log": log, "steps": steps, "completed": completed,
            "status": status, "conclusion": conclusion}


def reader(history, *, provider="anthropic", self_status="in_progress", title="AUTO"):
    """Newest-first history behind a current self run (id SELF)."""
    workflow, job_name = module.WORKFLOWS[provider]
    inventory = [{"id": SELF, "run_attempt": 1, "status": self_status,
                  "display_title": f"{workflow.removesuffix('.yml')} lease=GLOBAL incident={title}"}]
    for item in history:
        inventory.append({
            "id": item["id"], "run_attempt": 1, "status": item["status"],
            "conclusion": item["conclusion"], "head_branch": "main",
            "event": "workflow_dispatch", "path": f".github/workflows/{workflow}",
        })
    by_id = {item["id"]: item for item in history}

    def read(cmd):
        path = cmd[2] if len(cmd) > 2 else ""
        if "/actions/workflows/" in path:
            return json.dumps({"total_count": len(inventory), "workflow_runs": inventory})
        if "/attempts/1/jobs?" in path:
            item = by_id[int(path.split("/actions/runs/")[1].split("/")[0])]
            return json.dumps({"total_count": 1, "jobs": [{
                "run_id": item["id"], "name": job_name, "status": "completed",
                "conclusion": item["conclusion"], "steps": item["steps"],
                "completed_at": item["completed"]}]})
        if cmd[:3] == ["gh", "run", "view"]:
            return by_id[int(cmd[3])]["log"]
        raise AssertionError("unexpected read: " + repr(cmd))
    return read


def admit(history, selected, *, provider="anthropic", target="", now=NOW, **kw):
    kw.setdefault("title", target or "AUTO")
    return module.admission(provider, SELF, reader(history, provider=provider, **kw),
                            now=now, target_incident=target, selected_incident=selected)


def policy_run(ident, incident, provider="anthropic", **kw):
    return run(ident, log=refusal(POLICY, incident), steps=delivery_steps(provider), **kw)


# 1. Cross-incident isolation ------------------------------------------------

def test_policy_boundary_on_other_incident_admits_unrelated_incident():
    # The production shape: three admission holds, then the #1779 refusal.
    history = [run(83, steps=held_steps()), run(82, steps=held_steps()),
               run(81, steps=held_steps()), policy_run(80, "1779")]
    assert admit(history, "487") == {"status": "ADMITTED", "can_execute": False,
                                     "code": "PROVIDER_TASK_ONLY_DIFFERENT_INCIDENT"}


def test_mixed_scoped_refusals_isolate_each_incident():
    history = [policy_run(80, "1779"),
               run(79, log=refusal(NOT_REPAIRABLE, "1150"), steps=delivery_steps("anthropic"))]
    assert admit(history, "487")["status"] == "ADMITTED"
    assert admit(history, "1779")["code"] == REVIEW + POLICY
    assert admit(history, "1150")["code"] == REVIEW + NOT_REPAIRABLE


# 2. Same-incident refusal ---------------------------------------------------

def test_same_incident_policy_boundary_holds():
    assert admit([policy_run(80, "1779")], "1779") == {
        "status": "HELD", "code": REVIEW + POLICY, "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER"}


def test_older_same_incident_refusal_holds_after_newer_other_refusal():
    # A -> B -> A: the newer refusal for 1779 must not hide the older one for 487.
    history = [policy_run(80, "1779"),
               policy_run(70, "487", completed="2026-11-20T10:00:00Z")]
    assert admit(history, "487")["code"] == REVIEW + POLICY


def test_explicit_target_is_scoped_the_same_way():
    history = [policy_run(80, "1779")]
    assert admit(history, None, target="487")["status"] == "ADMITTED"
    assert admit(history, None, target="1779")["status"] == "HELD"


# 3. Missing incident identity -----------------------------------------------

@pytest.mark.parametrize("selected", [None, "", "AUTO", "0", "487;x"])
def test_missing_or_invalid_selection_holds(selected):
    assert admit([policy_run(80, "1779")], selected)["status"] == "HELD"


@pytest.mark.parametrize("line", [
    f"##[error]{POLICY}: risk=R2-repair-policy; governed implementation lease denied.",
    f"##[error]{POLICY}: incident=; denied.",
    f"##[error]{POLICY}: incident=0; denied.",
    f"##[error]{POLICY}: incident=1779 denied.",
])
def test_refusal_without_verifiable_incident_holds(line):
    history = [run(80, log=line, steps=delivery_steps("anthropic"))]
    assert admit(history, "487")["code"] == REVIEW + POLICY


# 4. Stale or untrustworthy receipts -----------------------------------------

def test_same_incident_hold_never_expires():
    history = [policy_run(80, "1779", completed="2026-06-01T00:00:00Z")]
    later = dt.datetime(2027, 12, 1, tzinfo=dt.timezone.utc)
    assert admit(history, "1779", now=later)["code"] == REVIEW + POLICY


@pytest.mark.parametrize("log", [
    # Echoed workflow source is not a GitHub-emitted error.
    f"echo '::error::{POLICY}: incident=1779; denied.'",
    # Duplicate emission is ambiguous.
    refusal(POLICY, "1779") + "\n" + refusal(POLICY, "1779"),
    # Two different typed delivery codes are ambiguous.
    refusal(POLICY, "1779") + "\n" + refusal(NOT_REPAIRABLE, "1150"),
])
def test_ambiguous_or_echoed_refusal_holds(log):
    history = [run(80, log=log, steps=delivery_steps("anthropic"))]
    assert admit(history, "487")["status"] == "HELD"


def test_refusal_outside_delivery_only_profile_holds():
    steps = delivery_steps("anthropic")
    for step in steps:
        if step["name"] == "Implementation agent":
            step["conclusion"] = "success"  # code was written: not task-only
    assert admit([run(80, log=refusal(POLICY, "1779"), steps=steps)], "487")["status"] == "HELD"


def test_unknown_failure_stays_fail_closed():
    history = [run(80, log="##[error]Process completed with exit code 2.",
                   steps=failed_agent_steps())]
    decision = admit(history, "487")
    assert decision["status"] == "HELD"
    assert decision["code"].startswith(REVIEW)


# 5. Provider quota, credential and authentication ---------------------------

@pytest.mark.parametrize("signal,code", [
    ("rate_limit_error", "ANTHROPIC_API_RATE_LIMITED"),
    ("Your credit balance is too low", "ANTHROPIC_API_CREDIT_EXHAUSTED"),
    ("authentication_error: invalid x-api-key", "ANTHROPIC_API_AUTH_FAILED"),
])
def test_recent_provider_failure_still_trips_breaker(signal, code):
    history = [run(81, log=f"##[error]{signal}", steps=failed_agent_steps(),
                   completed="2026-12-15T01:30:00Z"),
               policy_run(80, "1779")]
    assert admit(history, "487")["code"] == "PROVIDER_WORKER_CIRCUIT_BREAKER:" + code


def test_policy_refusal_carrying_provider_signal_is_not_task_only():
    log = refusal(POLICY, "1779") + "\n##[error]usage limit reached"
    assert admit([run(80, log=log, steps=delivery_steps("anthropic"))], "487")["status"] == "HELD"


# 6. Concurrent writers -------------------------------------------------------

def test_in_flight_sibling_writer_still_holds():
    history = [run(85, status="in_progress", conclusion=None), policy_run(80, "1779")]
    assert admit(history, "487")["code"] == "PROVIDER_WORKER_OTHER_INFLIGHT"


def test_queued_sibling_is_still_ignored():
    # #3158 preserved: a queued run cannot block the current worker.
    history = [run(85, status="queued", conclusion=None), policy_run(80, "1779")]
    assert admit(history, "487")["status"] == "ADMITTED"


def test_current_run_not_in_progress_holds():
    decision = admit([policy_run(80, "1779")], "487", self_status="completed")
    assert decision["code"] == "PROVIDER_WORKER_SELF_INVALID"


# 7. One policy for every supported provider ----------------------------------

def test_openai_uses_the_same_scoped_rule():
    history = [policy_run(80, "1779", provider="openai")]
    assert admit(history, "487", provider="openai")["status"] == "ADMITTED"
    assert admit(history, "1779", provider="openai")["code"] == REVIEW + POLICY
    # Without a bound incident (the current ChatGPT wiring) nothing changes.
    assert admit(history, None, provider="openai")["code"] == REVIEW + POLICY


def test_provider_profiles_do_not_cross():
    # A Claude-shaped job cannot satisfy the OpenAI profile, and vice versa.
    claude_shaped = [run(80, log=refusal(POLICY, "1779"), steps=delivery_steps("anthropic"))]
    assert admit(claude_shaped, "487", provider="openai")["status"] == "HELD"
    openai_shaped = [run(80, log=refusal(POLICY, "1779"), steps=delivery_steps("openai"))]
    assert admit(openai_shaped, "487")["status"] == "HELD"


def test_scoped_refusal_codes_are_exactly_the_typed_pair():
    assert module.INCIDENT_SCOPED_REFUSALS == {
        NOT_REPAIRABLE: "UNRESOLVED_TYPED_FAILURE",
        POLICY: "BLOCKED_WITH_EXACT_REASON",
    }
