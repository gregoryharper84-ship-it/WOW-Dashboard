"""Focused guards for inference-free V17 engineering worker routing.

2026-12-06: the worker was ADMITTED by the post-mutex breaker and then failed
the Engineering Lead agent on ``ERROR: Quota exceeded``, which skipped every
remaining stage. These tests pin the separation: provider unavailability is a
typed deterministic lane, every other refusal still fails closed, and the
deterministic lane can never write, approve or claim a cycle.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from tests.worker_workflow_view import resolved_text


ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "artifacts/wow-engine/v17/engineering_inference_independence.py"
FAILOVER_PATH = ROOT / "artifacts/wow-engine/v17/engineering_provider_failover.py"
WORKFLOW = ROOT / ".github/workflows/wow-v17-chatgpt-engineering-worker.yml"
CLAUDE_WORKFLOW = ROOT / ".github/workflows/wow-v17-claude-engineering-worker.yml"

TERMINAL = "V17_TERMINAL_REDUCER"


def _load(path: Path, name: str):
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    # Register before execution: dataclasses resolve string annotations through
    # sys.modules and raise otherwise.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _module():
    return _load(MODULE_PATH, "inference_independence_under_test")


def _admitted() -> dict:
    # Exact shape the admission module returns for ADMITTED.
    return {"status": "ADMITTED", "code": "NO_PREVIOUS_PROVIDER_INVOCATION",
            "can_execute": False}


def _held(code: str) -> dict:
    return {"status": "HELD", "code": code, "can_execute": False,
            "terminal_authority": TERMINAL}


def _steps(text: str) -> dict[str, str]:
    return {
        block.split("\n", 1)[0].strip(): block
        for block in text.split("\n      - name: ")[1:]
    }


INFERENCE_STEPS = (
    "Engineering Lead agent",
    "Acceleration evidence / triage agent",
    "Research / Root-Cause Triage agent",
    "Claude peer root-cause diagnosis",
    "Specialist diagnostic subagent",
    "Implementation agent",
    "Independent Review agent",
    "Claude cross-provider adversarial review",
    "System Architect agent",
    "Claude post-regression counterexample review",
    "QA Verification agent",
)


def test_admitted_run_keeps_the_inference_agents():
    receipt = _module().route(provider="openai", admission=_admitted())
    assert receipt["status"] == "INFERENCE_AVAILABLE"
    assert receipt["inference_stages_allowed"] is True
    assert receipt["deterministic_lane_allowed"] is False
    assert receipt["blocked_by"] == ""
    assert receipt["can_execute"] is False
    assert receipt["terminal_authority"] == TERMINAL


def test_typed_provider_breaker_routes_to_deterministic_survival():
    receipt = _module().route(
        provider="openai",
        admission=_held("PROVIDER_WORKER_CIRCUIT_BREAKER:OPENAI_API_QUOTA_EXCEEDED"),
        restoration_incident="1688",
    )
    assert receipt["status"] == "DETERMINISTIC_SURVIVAL"
    assert receipt["blocked_by"] == "OPENAI_API_QUOTA_EXCEEDED"
    assert receipt["deterministic_lane_allowed"] is True
    assert receipt["inference_stages_allowed"] is False
    assert receipt["restoration_incident"] == "1688"
    # Survival never becomes authority or credit.
    assert receipt["provider_invoked"] is False
    assert receipt["paid_retry_attempted"] is False
    assert receipt["writer_lease_granted"] is False
    assert receipt["pr_authoring_allowed"] is False
    assert receipt["approval_authority"] is False
    assert receipt["autonomous_cycle_counted"] is False
    assert receipt["can_execute"] is False


def test_every_provider_unavailability_code_survives_without_inference():
    module = _module()
    for code in sorted(module.PROVIDER_UNAVAILABLE_CODES):
        receipt = module.route(
            provider="openai", admission=_held("PROVIDER_WORKER_CIRCUIT_BREAKER:" + code)
        )
        assert receipt["status"] == "DETERMINISTIC_SURVIVAL", code
        assert receipt["blocked_by"] == code


def test_non_provider_refusals_still_fail_closed():
    module = _module()
    for code in (
        "PROVIDER_WORKER_INVENTORY_UNVERIFIED",
        "PROVIDER_WORKER_INVENTORY_GAP_OR_DRIFT",
        "PROVIDER_WORKER_CURRENT_RUN_UNVERIFIED",
        "PROVIDER_WORKER_IDENTITY_INVALID",
        "PROVIDER_WORKER_AUTH_INVALID",
        "PROVIDER_WORKER_REF_INVALID",
        "PROVIDER_WORKER_CIRCUIT_BREAKER:NON_PROVIDER_FAILURE",
        "PROVIDER_WORKER_CIRCUIT_BREAKER:UNCLASSIFIED_PROVIDER_OR_WORKFLOW_FAILURE",
        "PROVIDER_WORKER_FAILED_REVIEW_REQUIRED:OPENAI_API_QUOTA_EXCEEDED",
        "PROVIDER_WORKER_CIRCUIT_BREAKER:",
    ):
        receipt = module.route(provider="openai", admission=_held(code))
        assert receipt["status"] == "UNVERIFIED_HOLD", code
        assert receipt["deterministic_lane_allowed"] is False
        assert receipt["can_execute"] is False


def test_tampered_or_unreadable_admission_never_admits_deterministic_work():
    module = _module()
    for admission in (
        {},
        None,
        [],
        {"status": "ADMITTED", "code": "NO_PREVIOUS_PROVIDER_INVOCATION",
         "can_execute": True},
        {"status": "ADMITTED", "code": "NO_PREVIOUS_PROVIDER_INVOCATION",
         "can_execute": False, "terminal_authority": "SOMETHING_ELSE"},
        {"status": "ADMITTED", "code": "", "can_execute": False},
        {"status": "PENDING", "code": "ADMITTED", "can_execute": False},
    ):
        receipt = module.route(provider="openai", admission=admission)
        assert receipt["status"] == "UNVERIFIED_HOLD", admission
        assert receipt["admission_status"] == "INVALID"


def test_unknown_provider_is_labelled_unknown_not_trusted():
    receipt = _module().route(provider="other", admission=_admitted())
    assert receipt["provider"] == "unknown"


def test_unavailable_code_set_matches_the_failover_classifier():
    module = _module()
    failover = _load(FAILOVER_PATH, "failover_for_independence_test")
    openai_side = {code for code in module.PROVIDER_UNAVAILABLE_CODES
                   if code.startswith("OPENAI_API_")}
    assert openai_side == set(failover.OPENAI_FAILOVER_ELIGIBLE)
    assert {code for code in module.PROVIDER_UNAVAILABLE_CODES
            if code.startswith("ANTHROPIC_API_")} == {
        code for code, _ in failover.ANTHROPIC_FAILURE_PATTERNS
    }


def test_cli_writes_receipt_and_github_outputs_and_holds_unverified(tmp_path):
    module = _module()
    admission = tmp_path / "admission.json"
    dispatch = tmp_path / "dispatch.json"
    output = tmp_path / "inference-independence.json"
    github_output = tmp_path / "github-output"

    dispatch.write_text(json.dumps({"restoration": {"incident_id": "1688"}}))
    admission.write_text(json.dumps(
        _held("PROVIDER_WORKER_CIRCUIT_BREAKER:OPENAI_API_QUOTA_EXCEEDED")))
    assert module.main([
        "route", "--provider", "openai", "--admission", str(admission),
        "--dispatch", str(dispatch), "--output", str(output),
        "--github-output", str(github_output),
    ]) == 0
    receipt = json.loads(output.read_text())
    assert receipt["status"] == "DETERMINISTIC_SURVIVAL"
    assert receipt["blocked_by"] == "OPENAI_API_QUOTA_EXCEEDED"
    assert receipt["restoration_incident"] == "1688"
    written = github_output.read_text()
    assert "mode=DETERMINISTIC_SURVIVAL" in written
    assert "blocked_by=OPENAI_API_QUOTA_EXCEEDED" in written

    admission.write_text(json.dumps(_held("PROVIDER_WORKER_INVENTORY_UNVERIFIED")))
    assert module.main([
        "route", "--provider", "openai", "--admission", str(admission),
        "--dispatch", str(dispatch), "--output", str(output),
        "--github-output", str(github_output),
    ]) == 2
    assert json.loads(output.read_text())["status"] == "UNVERIFIED_HOLD"

    # A missing or unreadable admission receipt is unverified, never survival.
    assert module.main([
        "route", "--provider", "openai", "--admission", str(tmp_path / "absent.json"),
        "--output", str(output),
    ]) == 2


def test_every_inference_stage_is_gated_on_available_routing():
    steps = _steps(resolved_text(WORKFLOW))
    gate = "steps.provider_admission.outputs.mode == 'INFERENCE_AVAILABLE'"
    for name in INFERENCE_STEPS:
        assert name in steps, name
        assert gate in steps[name], name


def test_claude_fallback_worker_uses_the_same_inference_independence():
    steps = _steps(resolved_text(CLAUDE_WORKFLOW))
    gate = "steps.provider_admission.outputs.mode == 'INFERENCE_AVAILABLE'"
    for name in (
        "Engineering Lead agent",
        "Acceleration evidence / triage agent",
        "Research / Root-Cause Triage agent",
        "Specialist diagnostic subagent",
        "Implementation agent",
        "Independent Review agent",
        "System Architect agent",
        "QA Verification agent",
    ):
        assert name in steps, name
        assert gate in steps[name], name
    lane = steps["Deterministic repair lane (inference-free)"]
    assert "steps.provider_admission.outputs.mode == 'DETERMINISTIC_SURVIVAL'" in lane
    assert "anthropic_api_key" not in lane
    assert "uses:" not in lane
    # Its own exact-target admission contract must survive the routing change.
    admission = steps["Recheck anthropic provider breaker under the global writer mutex"]
    assert "--target-incident" in admission
    assert "TARGET_INCIDENT:" in admission
    assert "engineering_inference_independence.py route" in admission


def test_deterministic_lane_never_invokes_a_provider_or_writes():
    lane = _steps(WORKFLOW.read_text())["Deterministic repair lane (inference-free)"]
    assert "steps.provider_admission.outputs.mode == 'DETERMINISTIC_SURVIVAL'" in lane
    assert "openai_api_key" not in lane
    assert "anthropic_api_key" not in lane
    assert "uses:" not in lane
    assert "engineering_dispatch_queue.py validate" in lane
    assert "engineering_dispatch_queue.py build" in lane
    assert "autonomous_cycle_counted: false" in lane
    assert "can_execute: false" in lane


def test_router_runs_after_the_mandatory_breaker_and_before_any_agent():
    text = WORKFLOW.read_text()
    breaker = text.index(
        "Recheck openai provider breaker under the global writer mutex")
    router = text.index("engineering_inference_independence.py route")
    lane = text.index("Deterministic repair lane (inference-free)")
    lead = text.index("Engineering Lead agent")
    assert breaker < router < lane < lead
    assert "engineering_provider_worker_admission.py" in text
    assert "admission_status=$admission_status" in text


def test_lead_normalization_cannot_run_without_a_lead_result():
    steps = _steps(WORKFLOW.read_text())
    assert "steps.lead_agent.outcome == 'success'" in steps["Normalize Lead dispatch"]


def test_survival_heartbeat_is_safe_hold_with_released_lease():
    heartbeat = _steps(resolved_text(WORKFLOW))["Persist dual-stream heartbeat and receipt"]
    assert "INFERENCE_MODE: ${{ steps.provider_admission.outputs.mode }}" in heartbeat
    assert 'release_on_survival' not in heartbeat
    assert "RELEASED_ON_SURVIVAL" in heartbeat
    assert "inference_mode: $inference_mode" in heartbeat
    assert "- inference_mode: ${INFERENCE_MODE:-UNVERIFIED}" in heartbeat
