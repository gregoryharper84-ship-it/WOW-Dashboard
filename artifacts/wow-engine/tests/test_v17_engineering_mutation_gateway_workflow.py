"""Static acceptance tests for the parallel-build / serialized-mutation split."""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CHAT = ROOT / ".github/workflows/wow-v17-chatgpt-engineering-worker.yml"
CLAUDE = ROOT / ".github/workflows/wow-v17-claude-engineering-worker.yml"
DISPATCHER = ROOT / ".github/workflows/wow-v17-engineering-provider-dispatcher.yml"
GATEWAY = ROOT / ".github/workflows/wow-v17-engineering-mutation-gateway.yml"


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def triggers(workflow):
    return workflow.get("on", workflow.get(True, {}))


def test_provider_workers_build_in_parallel_only_when_explicitly_build_only():
    for path in (CHAT, CLAUDE):
        workflow = load(path)
        trigger = triggers(workflow)
        build_only = trigger["workflow_dispatch"]["inputs"]["build_only"]
        assert build_only["type"] == "boolean"
        assert build_only["default"] is False
        assert "inputs.build_only" in workflow["concurrency"]["group"]
        steps = workflow["jobs"]["multi-agent-engineering"]["steps"]
        names = [step.get("name") for step in steps]
        upload = names.index("Upload isolated patch candidate")
        complete = names.index("Complete read-only build stage")
        fence = names.index("Fence unresolved remote writers")
        assert upload < complete < fence
        assert "build_only" in steps[names.index("Persist isolated patch candidate before writer admission")]["run"]
        assert "source_sha" in steps[names.index("Persist isolated patch candidate before writer admission")]["run"]
        assert steps[upload]["uses"] == "actions/upload-artifact@v4"
        assert steps[complete]["if"] == "inputs.build_only == true"
        # Every step after the read-only completion receipt is suppressed in build-only mode.
        for step in steps[complete + 1:]:
            assert "inputs.build_only != true" in step.get("if", ""), step.get("name")
        implementation = steps[names.index("Implementation agent")]
        assert "steps.mutation_gate.outputs.allowed" not in implementation.get("if", "")
        assert "do NOT hold the single implementation lease yet" in implementation.get("with", {}).get("prompt", "")
        assert workflow["permissions"]["contents"] == "read"
        assert workflow["permissions"]["pull-requests"] == "read"


def test_dispatcher_build_only_switch_is_opt_in_and_defaults_to_legacy():
    workflow = load(DISPATCHER)
    text = DISPATCHER.read_text(encoding="utf-8")
    assert text.count("vars.WOW_ENGINEERING_MUTATION_GATEWAY_ENABLED == 'true'") == 2
    assert text.count('-f build_only="$BUILD_ONLY"') == 2
    assert "WOW_ENGINEERING_MUTATION_GATEWAY_ENABLED" in text


def test_gateway_verifies_read_only_then_serializes_all_source_writes():
    workflow = load(GATEWAY)
    trigger = triggers(workflow)
    assert trigger["workflow_run"]["workflows"] == [
        "wow-v17-chatgpt-engineering-worker",
        "wow-v17-claude-engineering-worker",
    ]
    assert trigger["workflow_dispatch"]["inputs"]["source_run_id"]["type"] == "string"
    verify = workflow["jobs"]["verify"]
    mutation = workflow["jobs"]["mutation"]
    assert "concurrency" not in verify
    assert "environment" not in verify
    assert verify["permissions"]["contents"] == "read"
    assert verify["permissions"]["pull-requests"] == "read"
    assert mutation["environment"] == "wow-engineering"
    assert mutation["concurrency"]["group"] == "wow-v17-engineering-implementation-single-writer"
    assert mutation["concurrency"]["cancel-in-progress"] is False
    assert mutation["permissions"]["contents"] == "read"
    assert mutation["permissions"]["pull-requests"] == "read"
    names = [step.get("name") for step in mutation["steps"]]
    order = [
        "Detect an already delivered source run",
        "Revalidate exact artifact and apply patch",
        "Commit verified patch locally (no remote write)",
        "Preflight durable mutation schema and legacy epoch inventory",
        "Claim durable writer lease for exact source run",
        "Bind exact branch to the claimed writer epoch",
        "Mint short-lived Engineering App write token",
        "Push exact commit through durable mutation intent",
        "Create exact-readback draft PR through durable mutation intent",
        "Close and release writer epoch only after all intents drain",
    ]
    assert [names.index(name) for name in order] == sorted(names.index(name) for name in order)
    text = GATEWAY.read_text(encoding="utf-8")
    assert "engineering_fenced_lease_cli.py preflight" in text
    assert "engineering_fenced_lease_cli.py claim" in text
    assert "engineering_fenced_lease_cli.py bind" in text
    assert "engineering_fenced_lease_cli.py release" in text
    assert "--operation PUSH_REF" in text and "--operation CREATE_PR" in text
    assert "WOW_ENGINEERING_BUILD_SOURCE" in text
    assert "can_execute=false" not in text  # the PR body is generated by the trusted Python helper
    assert "gh pr merge" not in text and "render deploy" not in text.lower()


def test_mutation_gateway_does_not_apply_the_review_only_database_migration():
    text = GATEWAY.read_text(encoding="utf-8")
    assert "20261027_writer_mutation_fence_REVIEW_ONLY.sql" not in text
    assert "engineering_fenced_lease_cli.py preflight" in text
    assert "engineering_fenced_lease_cli.py claim" in text
    assert "engineering_fenced_lease_cli.py release" in text
