"""Existing trusted worker AMRT call sites have one source/lease authority."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "artifacts/wow-engine"
WORKFLOWS = (
    ROOT / ".github/workflows/wow-v17-chatgpt-engineering-worker.yml",
    ROOT / ".github/workflows/wow-v17-claude-engineering-worker.yml",
)
MANIFEST = ENGINE / "v17/engineering_dispatch_manifest.json"


@pytest.mark.parametrize("path", WORKFLOWS)
def test_no_new_writer_only_protected_lease_fenced_amrt_worker_step(path):
    source = path.read_text()
    workflow = yaml.safe_load(source)
    steps = workflow["jobs"]["multi-agent-engineering"]["steps"]
    by_name = {step.get("name"): (i, step) for i, step in enumerate(steps)}
    deliver = workflow["jobs"]["deliver-writer"]["steps"]
    deliver_by_name = {step.get("name"): (i, step) for i, step in enumerate(deliver)}
    assert source.count("- name: Record lease-fenced AMRT specialist decisions") == 1
    init_idx, _ = by_name["Initialize persistent-worker safety state"]
    gate_idx, _ = by_name["Enforce mutation safety gate"]
    checkout_idx, checkout = by_name["Checkout protected AMRT integration source"]
    impl_idx, _ = by_name["Implementation agent"]
    assert init_idx < gate_idx < checkout_idx < impl_idx
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["ref"] == "$" + "{{ github.sha }}"
    assert checkout["with"]["persist-credentials"] is False
    assert "github.ref == 'refs/heads/main'" in checkout["if"]
    handoff_idx, handoff = deliver_by_name["Record lease-fenced AMRT specialist decisions"]
    push_idx, _ = deliver_by_name["Push the exact implementation commit through the fenced gateway"]
    assert handoff_idx < push_idx
    assert "needs.multi-agent-engineering.outputs.amrt_allowed == 'true'" in handoff["if"]
    # An admitted AMRT persistence/readback failure must fail the trusted delivery job.
    assert handoff.get("continue-on-error", False) is False
    assert "set -euo pipefail" in handoff["run"]
    assert handoff["env"]["WOW_CAN_EXECUTE"] == "false"
    assert handoff["env"]["WOW_DRY_RUN_ONLY"] == "true"
    assert handoff["env"]["GH_TOKEN"] == "$" + "{{ github.token }}"
    assert "needs.multi-agent-engineering.outputs.worker_id" in handoff["env"]["AMRT_WORKER_ID"]
    assert "amrt_protected_worker_adoption.py" in handoff["run"]
    assert 'test "$(git rev-parse HEAD)" = "$GITHUB_SHA"' in handoff["run"]
    assert "PYTHONPATH=" in handoff["run"]


def test_claude_worker_trusted_steps_accept_either_service_key_name():
    """Run 51064893344: only SUPABASE_SERVICE_KEY is configured in Actions."""
    source = WORKFLOWS[1].read_text()
    jobs = yaml.safe_load(source)["jobs"]
    holders = [step for job in jobs.values() for step in job["steps"]
               if "SUPABASE_SERVICE" in json.dumps(step)]
    # The credential stays in jobs that never execute candidate code.
    assert "SUPABASE_SERVICE" not in json.dumps(jobs["multi-agent-engineering"])
    assert [step["name"] for step in holders] == [
        "Claim canonical writer admission lease",
        "Renew until the implementation job finishes",
        "Record lease-fenced AMRT specialist decisions",
        "Push the exact implementation commit through the fenced gateway",
        "Open governed engineering PR",
        "Release canonical writer admission lease",
    ]
    for step in holders:
        assert step.get("uses") is None
        expected = ("$" + "{{ secrets.SUPABASE_SERVICE_ROLE_KEY }}"
                    if step["name"] == "Record lease-fenced AMRT specialist decisions"
                    else "$" + "{{ secrets.SUPABASE_SERVICE_ROLE_KEY || secrets.SUPABASE_SERVICE_KEY }}")
        assert step["env"]["SUPABASE_SERVICE_ROLE_KEY"] == expected
        fallback_holders = [step for step in holders
                            if "secrets.SUPABASE_SERVICE_KEY" in json.dumps(step["env"])]
        assert source.count("secrets.SUPABASE_SERVICE_KEY") == len(fallback_holders)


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
