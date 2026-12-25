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
    assert source.count("- name: Record lease-fenced AMRT specialist decisions") == 1
    fence_idx, _ = by_name["Fence unresolved remote writers"]
    token_idx, token = by_name["Mint wow-engineering App token"]
    init_idx, init = by_name["Initialize persistent-worker safety state"]
    gate_idx, _ = by_name["Enforce mutation safety gate"]
    checkout_idx, checkout = by_name["Checkout protected AMRT integration source"]
    handoff_idx, handoff = by_name["Record lease-fenced AMRT specialist decisions"]
    impl_idx, impl = by_name["Implementation agent"]
    patch_idx, patch = by_name["Persist isolated patch candidate before writer admission"]
    upload_idx, upload = by_name["Upload isolated patch candidate"]
    normalize_idx, normalize = by_name["Normalize Implementation result"]
    assert "steps.mutation_gate.outputs.allowed == 'true'" in normalize["if"]
    assert impl_idx < patch_idx < upload_idx < fence_idx < token_idx < init_idx < gate_idx < checkout_idx < handoff_idx < normalize_idx
    assert token["uses"] == "./.github/actions/wow-engineering-token"
    assert "steps.patch_candidate.outputs.ready" not in token.get("if", "")
    expected_issue_token = "${{ steps.eng_token.outputs.token }}" if "chatgpt" in path.name else "${{ github.token }}"
    assert init["env"]["GH_TOKEN"] == expected_issue_token
    assert "steps.mutation_gate.outputs.allowed" not in impl["if"]
    assert "single implementation lease yet" in impl["with"]["prompt"]
    assert patch["if"] == "steps.implementation_agent.outcome == 'success'"
    assert "PATCH_CANDIDATE_BASE_SHA_MISMATCH" in patch["run"]
    assert "PATCH_CANDIDATE_EMPTY" in patch["run"]
    assert "can_execute" in patch["run"] and "V17_TERMINAL_REDUCER" in patch["run"]
    assert "steps.patch_candidate.outputs.ready == 'true'" in by_name["Enforce mutation safety gate"][1]["if"]
    if path.name == "wow-v17-claude-engineering-worker.yml":
        materialize_idx, _ = by_name["Materialize isolated repair worktree (trusted checkout unchanged)"]
        assert materialize_idx < impl_idx < patch_idx < upload_idx
        assert "CLAUDE_WORKING_DIR" in impl.get("env", {})
        assert ".wow-repair-target" in impl["env"]["CLAUDE_WORKING_DIR"]
        assert ".wow-repair-target" in patch["env"]["PATCH_ROOT"]
        assert ".wow-repair-target" in normalize["env"]["PATCH_ROOT"]
        assert 'git -C "$target" push --force' not in normalize["run"]
        assert 'git -C "$target" status --porcelain' in normalize["run"]
        assert not any(step.get("name") == "Checkout exact existing repair head for isolated patch preparation" for step in steps)
    for workflow_path in WORKFLOWS:
        workflow_text = workflow_path.read_text()
        heartbeat_start = workflow_text.index("- name: Persist dual-stream heartbeat and receipt")
        heartbeat_end = workflow_text.find("\n      - name: ", heartbeat_start + 10)
        heartbeat = workflow_text[heartbeat_start:heartbeat_end if heartbeat_end >= 0 else None]
        expected_heartbeat_token = "${{ steps.eng_token.outputs.token }}" if "chatgpt" in workflow_path.name else "${{ github.token }}"
        assert f"GH_TOKEN: {expected_heartbeat_token}" in heartbeat
    assert upload["uses"] == "actions/upload-artifact@v4"
    assert upload["with"]["retention-days"] == 7
    # Provider workers cannot use GITHUB_TOKEN to mutate source or PRs.
    for workflow_path in WORKFLOWS:
        parsed = yaml.safe_load(workflow_path.read_text())
        perms = parsed["permissions"]
        assert perms["contents"] == "read"
        assert perms["pull-requests"] == "read"
        expected_issues_permission = "read" if "chatgpt" in workflow_path.name else "write"
        assert perms["issues"] == expected_issues_permission
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["ref"] == "$" + "{{ github.sha }}"
    assert checkout["with"]["persist-credentials"] is False
    assert "github.ref == 'refs/heads/main'" in checkout["if"]
    assert "steps.mutation_gate.outputs.allowed == 'true'" in handoff["if"]
    assert "github.ref == 'refs/heads/main'" in handoff["if"]
    # An admitted AMRT persistence/readback failure must fail this existing job.
    assert handoff.get("continue-on-error", False) is False
    assert "set -euo pipefail" in handoff["run"]
    assert handoff["env"]["WOW_CAN_EXECUTE"] == "false"
    assert handoff["env"]["WOW_DRY_RUN_ONLY"] == "true"
    assert "steps.eng_token.outputs.token" in handoff["env"]["GH_TOKEN"]
    assert "steps.safety.outputs.worker_id" in handoff["env"]["AMRT_WORKER_ID"]
    assert "amrt_protected_worker_adoption.py" in handoff["run"]
    assert "git -C .wow-v17-protected-amrt" in handoff["run"]
    assert "PYTHONPATH=" in handoff["run"]


def test_claude_worker_ledger_step_accepts_either_service_key_name():
    """Run 51064893344: only SUPABASE_SERVICE_KEY is configured in Actions."""
    source = WORKFLOWS[1].read_text()
    steps = yaml.safe_load(source)["jobs"]["multi-agent-engineering"]["steps"]
    holders = [step for step in steps if "SUPABASE_SERVICE" in json.dumps(step)]
    # The credential stays in the lease-fenced ledger step; no agent step gets it.
    assert [step["name"] for step in holders] == [
        "Record lease-fenced AMRT specialist decisions"]
    assert holders[0]["env"]["SUPABASE_SERVICE_ROLE_KEY"] == (
        "$" + "{{ secrets.SUPABASE_SERVICE_ROLE_KEY || secrets.SUPABASE_SERVICE_KEY }}")
    assert source.count("secrets.SUPABASE_SERVICE_KEY") == 1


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
