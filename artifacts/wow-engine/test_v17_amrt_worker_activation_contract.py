"""Existing trusted worker AMRT call sites have one source/lease authority."""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from tests.worker_workflow_view import AGENT_JOB

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "artifacts/wow-engine"
WORKFLOWS = (
    ROOT / ".github/workflows/wow-v17-chatgpt-engineering-worker.yml",
    ROOT / ".github/workflows/wow-v17-claude-engineering-worker.yml",
)
MANIFEST = ENGINE / "v17/engineering_dispatch_manifest.json"


def test_chatgpt_worker_records_amrt_decisions_under_the_mutation_lease():
    source = WORKFLOWS[0].read_text()
    assert source.count("- name: Record lease-fenced AMRT specialist decisions") == 1
    admit = _by_name(WORKFLOWS[0], "admit")
    init_idx, _ = admit["Initialize persistent-worker safety state"]
    check_idx, check = admit["Check AMRT admission and publish agent guidance"]
    give_idx, _ = admit["Hand the dispatch packet to the agent job"]
    assert init_idx < check_idx < give_idx
    assert check["env"]["AMRT_PHASE"] == "CYCLE"
    assert check["continue-on-error"] is True
    gate = _by_name(WORKFLOWS[0], AGENT_JOB)["Enforce mutation safety gate"][1]
    assert "needs.admit.outputs.amrt_cycle_outcome != 'failure' &&" in gate["if"]

    deliver = _by_name(WORKFLOWS[0], "deliver")
    record_idx, record = deliver["Record lease-fenced AMRT specialist decisions"]
    push_idx, push = deliver["Deliver the exact implementation commit"]
    assert record_idx < push_idx
    assert record["env"]["AMRT_PHASE"] == "RECORD"
    assert "steps.lease_verify.outputs.allowed == 'true'" in record["if"]
    assert "mutation_gate_allowed" not in record["if"]
    _assert_ledger_writer(record)
    assert record["env"]["LEASE_JSON"] == "${{ needs.admit.outputs.safety_lease_json }}"
    assert "needs.admit.outputs.safety_worker_id" in record["env"]["AMRT_WORKER_ID"]
    for condition in ("steps.lease_verify.outputs.allowed == 'true'",
                      "steps.identity.outputs.bound == 'true'",
                      "needs.admit.outputs.amrt_cycle_outcome != 'failure'"):
        assert condition in push["if"]
    assert "mutation_gate_allowed" not in push["if"]
    assert "always()" not in push["if"] and "failure()" not in push["if"]


def test_claude_worker_checks_amrt_before_agents_and_records_before_the_push():
    source = WORKFLOWS[1].read_text()
    assert source.count("- name: Record lease-fenced AMRT specialist decisions") == 1
    admit = _by_name(WORKFLOWS[1], "admit")
    init_idx, init = admit["Initialize persistent-worker safety state"]
    check_idx, check = admit["Check AMRT admission and publish agent guidance"]
    give_idx, _ = admit["Hand the dispatch packet to the agent job"]
    assert init_idx < check_idx < give_idx
    assert check["env"]["AMRT_PHASE"] == "CYCLE"
    # A refusal does not stop diagnosis, but it closes the gate and the push.
    assert check["continue-on-error"] is True
    gate = _by_name(WORKFLOWS[1], AGENT_JOB)["Enforce mutation safety gate"][1]
    assert "needs.admit.outputs.amrt_cycle_outcome != 'failure' &&" in gate["if"]

    deliver = _by_name(WORKFLOWS[1], "deliver")
    record_idx, record = deliver["Record lease-fenced AMRT specialist decisions"]
    push_idx, push = deliver["Deliver the exact implementation commit"]
    assert record_idx < push_idx
    assert record["env"]["AMRT_PHASE"] == "RECORD"
    assert "steps.lease_verify.outputs.allowed == 'true'" in record["if"]
    assert "mutation_gate_allowed" not in record["if"]
    _assert_ledger_writer(record)
    # The lease packet comes from the admission job's outputs, which the agent
    # job cannot change, not from its artifact.
    assert record["env"]["LEASE_JSON"] == "${{ needs.admit.outputs.safety_lease_json }}"
    assert "needs.admit.outputs.safety_worker_id" in record["env"]["AMRT_WORKER_ID"]
    for condition in ("steps.lease_verify.outputs.allowed == 'true'",
                      "steps.identity.outputs.bound == 'true'",
                      "needs.admit.outputs.amrt_cycle_outcome != 'failure'"):
        assert condition in push["if"]
    assert "mutation_gate_allowed" not in push["if"]
    # No status function in the condition: a failed record step stops the push.
    assert "always()" not in push["if"] and "failure()" not in push["if"]


def _by_name(path, job):
    steps = yaml.safe_load(path.read_text())["jobs"][job]["steps"]
    return {step.get("name"): (i, step) for i, step in enumerate(steps)}


def _assert_ledger_writer(step):
    assert "github.ref == 'refs/heads/main'" in step["if"]
    # An admitted AMRT persistence/readback failure must fail this existing job.
    assert step.get("continue-on-error", False) is False
    assert "set -euo pipefail" in step["run"]
    assert step["env"]["WOW_CAN_EXECUTE"] == "false"
    assert step["env"]["WOW_DRY_RUN_ONLY"] == "true"
    assert "steps.eng_token.outputs.token" in step["env"]["GH_TOKEN"]
    assert "amrt_protected_worker_adoption.py" in step["run"]
    assert "PYTHONPATH=" in step["run"]


def test_claude_worker_trusted_steps_accept_either_service_key_name():
    """Run 51064893344: only SUPABASE_SERVICE_KEY is configured in Actions."""
    source = WORKFLOWS[1].read_text()
    holders = [(job, step) for job, body in yaml.safe_load(source)["jobs"].items()
               for step in body["steps"] if "SUPABASE" in json.dumps(step)]
    assert [(job, step["name"]) for job, step in holders] == [
        ("admit", "Claim canonical writer admission lease"),
        ("admit", "Check AMRT admission and publish agent guidance"),
        ("deliver", "Record lease-fenced AMRT specialist decisions"),
        ("deliver", "Deliver the exact implementation commit"),
        ("deliver", "Open governed engineering PR"),
        ("deliver", "Release canonical writer admission lease"),
    ]
    for _, step in holders:
        assert step.get("uses") is None
        assert step["env"]["SUPABASE_SERVICE_ROLE_KEY"] == (
            "$" + "{{ secrets.SUPABASE_SERVICE_ROLE_KEY || secrets.SUPABASE_SERVICE_KEY }}")
    assert source.count("secrets.SUPABASE_SERVICE_KEY") == len(holders)


def test_existing_open_p0_sport_recovery_lanes_admitted_without_second_queue():
    manifest = json.loads(MANIFEST.read_text())
    restoration = manifest["restoration"]
    numbers = [row["issue_number"] for row in restoration]
    assert len(numbers) == len(set(numbers))
    assert manifest["can_execute"] is False
    assert manifest["terminal_authority"] == "V17_TERMINAL_REDUCER"
    for issue, group in (
        (1950, "P0_NBA_RESTORE"),
        (1951, "P0_NCAAF_RESTORE"),
        (1952, "P0_NHL_RESTORE"),
    ):
        row, = [r for r in restoration if r["issue_number"] == issue]
        assert row["amrt_owned"] is True
        assert row["can_execute"] is False
        assert row["severity"] == "P0"
        assert row["execution_lane"] == "RAPID"
        assert row["lease_group"] == group
        assert row["change_class"] == "B"
        assert row["amrt_accountable_owner"] == "gregoryharper84-ship-it"


def test_no_autonomous_model_publication_or_agent_approval():
    source = (ENGINE / "v17/amrt_protected_worker_adoption.py").read_text()
    assert "persist_authenticated_specialist_handoff" in source
    assert 'issue.get("state") == "open"' in source
    assert "AMRT_LEASE_CHANGED_DURING_HANDOFF" in source
    assert "AMRT_CANONICAL_LEDGER_CREDENTIAL_UNAVAILABLE" in source
    assert "AUTO_APPROVE" not in source
    assert "place_wager" not in source
    assert "cancel_wager" not in source
    assert "can_execute" in source
