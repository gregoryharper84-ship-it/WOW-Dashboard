"""Artifact provenance, file-policy, and mutation identity tests."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from v17.engineering_mutation_gateway import (
    GatewayHold, branch_name, commit_patch, mutation_id, pr_body, validate_artifact,
)

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
SOURCE_WORKFLOW = "wow-v17-chatgpt-engineering-worker"


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def fixture_candidate(tmp_path: Path, protected=()):
    root = tmp_path / "repo"
    (root / "artifacts/wow-engine/v17").mkdir(parents=True)
    (root / "artifacts/wow-engine/v17/agent_identity_policy.py").write_text(
        "def governance_trust_roots(root):\n    return " + repr(list(protected)) + "\n"
    )
    (root / "README.md").write_text("base\n")
    git(root, "init")
    git(root, "config", "user.name", "test")
    git(root, "config", "user.email", "test@example.com")
    git(root, "add", ".")
    git(root, "commit", "-m", "base")
    base = git(root, "rev-parse", "HEAD")
    (root / "README.md").write_text("candidate\n")
    artifact = tmp_path / "artifact"
    artifact.mkdir()
    patch = subprocess.run(["git", "-C", str(root), "diff", "--binary", base],
                           check=True, capture_output=True).stdout
    files = git(root, "diff", "--name-only", base).splitlines()
    (artifact / "patch.diff").write_bytes(patch)
    (artifact / "changed-files.txt").write_text("\n".join(files) + "\n")
    (artifact / "implementation.json").write_text(json.dumps({
        "changed": True, "incident_id": "1739", "risk_class": "P0_RESTORE",
    }))
    manifest = {
        "schema_version": 1,
        "status": "ISOLATED_PATCH_PREPARED",
        "build_only": True,
        "base_sha": base,
        "source_sha": base,
        "source_workflow": SOURCE_WORKFLOW,
        "source_event": "workflow_dispatch",
        "repository": REPO,
        "workflow_run_id": 402222,
        "workflow_attempt": 3,
        "incident_id": 1739,
        "risk_class": "P0_RESTORE",
        "lease_group": "GLOBAL",
        "provider": "openai",
        "repair_pr": None,
        "repair_head_sha": None,
        "repair_bound": False,
        "patch_sha256": hashlib.sha256(patch).hexdigest(),
        "changed_files": files,
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
    }
    (artifact / "manifest.json").write_text(json.dumps(manifest))
    git(root, "checkout", "--", "README.md")
    return root, artifact, manifest, base


def validate(root, artifact, manifest, base, **overrides):
    values = {
        "source_run_id": 402222,
        "source_run_attempt": 3,
        "source_sha": base,
        "source_workflow": SOURCE_WORKFLOW,
        "source_event": "workflow_dispatch",
        "repository": REPO,
        "current_main_sha": base,
    }
    values.update(overrides)
    return validate_artifact(artifact, root, **values)


def test_validate_artifact_checks_provenance_and_applies_exact_patch(tmp_path):
    root, artifact, manifest, base = fixture_candidate(tmp_path)
    result = validate(root, artifact, manifest, base)
    assert result["incident_id"] == 1739
    assert git(root, "diff", "--cached", "--name-only") == "README.md"
    assert (root / "README.md").read_text() == "candidate\n"
    sha = commit_patch(root, 1739, "P0_RESTORE")
    assert re.fullmatch(r"[0-9a-f]{40}", sha)
    assert git(root, "status", "--porcelain") == ""


def test_validate_rejects_stale_main_before_applying(tmp_path):
    root, artifact, manifest, base = fixture_candidate(tmp_path)
    with pytest.raises(GatewayHold, match="PATCH_BASE_ADVANCED"):
        validate(root, artifact, manifest, base, current_main_sha="f" * 40)
    assert git(root, "status", "--porcelain") == ""


def test_validate_rejects_patch_digest_mismatch(tmp_path):
    root, artifact, manifest, base = fixture_candidate(tmp_path)
    manifest["patch_sha256"] = "0" * 64
    (artifact / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(GatewayHold, match="PATCH_DIGEST_MISMATCH"):
        validate(root, artifact, manifest, base)


def test_validate_rejects_trust_root_changes(tmp_path):
    root, artifact, manifest, base = fixture_candidate(tmp_path, protected=["README.md"])
    with pytest.raises(GatewayHold, match="PATCH_PROTECTED_PATH_DENIED"):
        validate(root, artifact, manifest, base)


def test_validate_rejects_repair_artifact_and_legacy_run(tmp_path):
    root, artifact, manifest, base = fixture_candidate(tmp_path)
    manifest["repair_bound"] = True
    (artifact / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(GatewayHold, match="PATCH_REPAIR_REPLAY_REQUIRES_SEPARATE_GATE"):
        validate(root, artifact, manifest, base)
    manifest["repair_bound"] = False
    manifest["build_only"] = False
    (artifact / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(GatewayHold, match="PATCH_ARTIFACT_NOT_BUILD_ONLY"):
        validate(root, artifact, manifest, base)


def test_validate_rejects_source_run_or_workflow_mismatch(tmp_path):
    root, artifact, manifest, base = fixture_candidate(tmp_path)
    with pytest.raises(GatewayHold, match="PATCH_SOURCE_PROVENANCE_MISMATCH"):
        validate(root, artifact, manifest, base, source_run_attempt=4)
    manifest["provider"] = "anthropic"
    (artifact / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(GatewayHold, match="PATCH_PROVIDER_WORKFLOW_MISMATCH"):
        validate(root, artifact, manifest, base)


def test_branch_and_mutation_ids_are_deterministic_and_epoch_bound():
    branch = branch_name(1739, 7, 402222, 3, "openai")
    assert branch == "wow-engineering/fenced-1739-7-r402222-a3-openai"
    assert branch_name(1739, 8, 402222, 3, "openai") != branch
    one = mutation_id(REPO, 402222, 3, 1739, 7, "PUSH_REF")
    two = mutation_id(REPO, 402222, 3, 1739, 7, "PUSH_REF")
    assert one == two
    assert one != mutation_id(REPO, 402222, 3, 1739, 7, "CREATE_PR")


def test_pr_body_contains_stable_source_marker_and_execution_boundary(tmp_path):
    _, _, manifest, base = fixture_candidate(tmp_path)
    body = pr_body(manifest, 402222, 3, SOURCE_WORKFLOW, base)
    assert "<!-- WOW_ENGINEERING_BUILD_SOURCE:402222:3 -->" in body
    assert "can_execute=false" in body
    assert "no merge, deployment" in body
