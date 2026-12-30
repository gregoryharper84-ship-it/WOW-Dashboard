"""Executed regression for #1021: the worker's "Normalize Implementation result" step
must treat a repair that only adds new (untracked) files as a real change.

``git diff --quiet`` ignores untracked files, so an implementation that created
a new test or module was rejected with "reported changes but returned no
working-tree diff". This runs the real step script from both worker workflows in
a throwaway repository whose push target is a local bare repository.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = {
    "openai": (ROOT / ".github/workflows/wow-v17-chatgpt-engineering-worker.yml", "chatgpt"),
    "anthropic": (ROOT / ".github/workflows/wow-v17-claude-engineering-worker.yml", "claude"),
}
STEP_NAME = "Normalize Implementation result"
TOKEN = "test-token"
REPO = "o/r"


def _step_script(workflow: Path, name: str = STEP_NAME) -> str:
    doc = yaml.safe_load(workflow.read_text())
    for job in doc["jobs"].values():
        for step in job.get("steps", []):
            if step.get("name") == name:
                assert "${{" not in step["run"]
                return step["run"]
    raise AssertionError(f"{name} missing from {workflow.name}")


def _git(cwd: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def sandbox(tmp_path: Path):
    if shutil.which("jq") is None or shutil.which("git") is None:
        pytest.skip("jq and git are required")
    gitconfig = tmp_path / "gitconfig"
    bare = tmp_path / "remote.git"
    work = tmp_path / "work"
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "GIT_CONFIG_GLOBAL": str(gitconfig),
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, env=env)
    gitconfig.write_text(
        "[user]\n\tname = t\n\temail = t@example.com\n"
        "[init]\n\tdefaultBranch = main\n"
    )
    work.mkdir()
    _git(work, "init", "-q", env=env)
    (work / ".gitignore").write_text("__pycache__/\n/artifacts/wow-engine/v17/.agent-handoff/\n")
    (work / "module.py").write_text("x = 1\n")
    policy = work / "artifacts/wow-engine/v17/agent_identity_policy.py"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("def governance_trust_roots(root):\n    return [\'artifacts/wow-engine/v17/agent_identity_policy.py\']\n")
    for name in ("engineering_writer_admission.py", "engineering_fenced_writer.py",
                 "engineering_fenced_mutation_cli.py", "engineering_incident_identity.py",
                 "engineering_trusted_manifest.py"):
        (policy.parent / name).write_text("# trusted fixture\n")
    _git(work, "add", "-A", env=env)
    _git(work, "commit", "-q", "-m", "init", env=env)
    _git(work, "remote", "add", "origin", str(bare), env=env)
    return work, bare, env


FAKE_CLI = '''import argparse, json, os, subprocess
p = argparse.ArgumentParser()
p.add_argument("--receipt", required=True)
p.add_argument("--operation", required=True)
p.add_argument("--branch", default="")
p.add_argument("--sha", default="")
p.add_argument("--repair-pr", type=int, default=0)
p.add_argument("--repair-sha", default="")
p.add_argument("--expected-incident", type=int, default=None)
args = p.parse_args()
record = {"args": vars(args), "cwd": os.getcwd(),
          "env": {k: os.environ.get(k, "") for k in
                  ("APP_TOKEN", "GH_TOKEN", "WOW_CAN_EXECUTE", "WOW_DRY_RUN_ONLY",
                   "WOW_ENGINEERING_LEASE_GROUP")}}
open(CALLS, "a").write(json.dumps(record, sort_keys=True) + "\\n")
if args.operation in {"PUSH_REF", "REPAIR_REF"}:
    subprocess.run(["git", "push", "--porcelain", "origin",
                    "HEAD:refs/heads/" + args.branch], check=True, capture_output=True, text=True)
print(json.dumps({"status": "EXACT_GITHUB_WRITE_CONFIRMED", "can_execute": False}, sort_keys=True))
'''


def _run(provider: str, work: Path, env: dict, changed: bool, *,
         repair_branch: str = "", repair_sha: str = "", repair_pr: int = 0):
    workflow, prefix = WORKFLOWS[provider]
    out = work.parent / "github_output"
    out.write_text("")
    runner_temp = work.parent / "runner_temp"
    calls_path = work.parent / "mutation-calls.jsonl"
    calls_path.unlink(missing_ok=True)
    verify_calls_path = work.parent / "verify-calls.txt"
    verify_calls_path.unlink(missing_ok=True)
    bin_dir = work.parent / "bin"
    bin_dir.mkdir(exist_ok=True)
    python = bin_dir / "python"
    python.write_text(
        "#!/usr/bin/env bash\n"
        "if [[ \"${1:-}\" == *amrt_repair_binding.py ]]; then\n"
        "  printf '%s\\n' \"$*\" >> \"$VERIFY_CALLS\"\n"
        "  echo REPAIR_EVIDENCE_VERIFIED:test\n"
        "  exit 0\n"
        "fi\n"
        "if [[ \"${1:-}\" == *engineering_fenced_mutation_cli.py ]]; then\n"
        f"  exec '{sys.executable}' \"$RUNNER_TEMP/fake_mutation_cli.py\" \"${{@:2}}\"\n"
        "fi\n"
        f"exec '{sys.executable}' \"$@\"\n"
    )
    python.chmod(0o755)
    admission = runner_temp / "wow-writer-admission"
    admission.mkdir(parents=True, exist_ok=True)
    (runner_temp / "fake_mutation_cli.py").write_text(
        "CALLS = " + repr(str(calls_path)) + "\n" + FAKE_CLI)
    (runner_temp / "wow-writer-lease.json").write_text(json.dumps([{
        "incident_id": 823, "epoch": 1, "lease_group": "GLOBAL",
        "owner_id": f"github-actions:99:1:{workflow.stem}",
    }]))
    shutil.copy(
        work / "artifacts/wow-engine/v17/agent_identity_policy.py",
        admission / "agent_identity_policy.py",
    )
    step_env = dict(env)
    step_env.update(
        {
            "RESULT": json.dumps({"changed": changed, "incident_id": "823", "risk_class": "R1"}),
            "APP_TOKEN": TOKEN,
            "GH_TOKEN": "read-token",
            "WOW_CAN_EXECUTE": "false",
            "WOW_DRY_RUN_ONLY": "true",
            "WOW_ENGINEERING_LEASE_GROUP": "GLOBAL",
            "EXPECTED_INCIDENT": "823",
            "EXPECTED_RISK": "R1",
            "REPAIR_BOUND": "true" if repair_branch else "",
            "REPAIR_BRANCH": repair_branch,
            "REPAIR_SHA": repair_sha,
            "REPAIR_PR": str(repair_pr) if repair_pr else "",
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_WORKFLOW": workflow.stem,
            "GITHUB_RUN_ID": "99",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_OUTPUT": str(out),
            "GITHUB_WORKSPACE": str(work),
            "GITHUB_SHA": _git(work, "rev-parse", "HEAD", env=env).strip(),
            "RUNNER_TEMP": str(runner_temp),
            "VERIFY_CALLS": str(verify_calls_path),
            "PATH": f"{bin_dir}:{env['PATH']}",
        }
    )
    proc = subprocess.run(
        ["bash", "-c", _step_script(workflow)],
        cwd=work, env=step_env, capture_output=True, text=True,
    )
    outputs = dict(line.split("=", 1) for line in out.read_text().splitlines() if "=" in line)
    if proc.returncode == 0 and outputs.get("changed") == "true":
        delivery = subprocess.run(
            ["bash", "-c", _step_script(workflow, "Push the exact implementation commit through the fenced gateway")],
            cwd=work, env=step_env, capture_output=True, text=True,
        )
        if delivery.returncode != 0:
            proc = delivery
    return proc, outputs, f"wow-engineering/fenced-823-1-{prefix}-99-1"


def _calls(work: Path):
    path = work.parent / "mutation-calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _verify_calls(work: Path):
    path = work.parent / "verify-calls.txt"
    if not path.exists():
        return []
    return [line for line in path.read_text().splitlines() if line]


@pytest.mark.parametrize("provider", sorted(WORKFLOWS))
def test_untracked_only_repair_is_delivered(provider, sandbox):
    work, bare, env = sandbox
    (work / "test_new_regression.py").write_text("def test_x():\n    assert True\n")
    proc, outputs, branch = _run(provider, work, env, changed=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert outputs["changed"] == "true"
    assert outputs["branch"] == branch
    assert len(outputs["head_sha"]) == 40
    calls = _calls(work)
    assert len(calls) == 1
    call = calls[0]
    assert call["args"]["operation"] == "PUSH_REF"
    assert call["args"]["branch"] == branch
    assert call["args"]["sha"] == outputs["head_sha"]
    assert call["args"]["expected_incident"] == 823
    assert call["args"]["receipt"] == str(work.parent / "runner_temp" / "wow-writer-lease.json")
    assert call["env"] == {
        "APP_TOKEN": TOKEN, "GH_TOKEN": "read-token",
        "WOW_CAN_EXECUTE": "false", "WOW_DRY_RUN_ONLY": "true",
        "WOW_ENGINEERING_LEASE_GROUP": "GLOBAL",
    }
    assert call["cwd"] == str(work)
    assert (work.parent / "runner_temp" / "wow-delivery" / "change.bundle").is_file()
    assert _verify_calls(work) == []
    pushed = _git(bare, "ls-tree", "--name-only", "-r", branch, env=env).split()
    assert "test_new_regression.py" in pushed


@pytest.mark.parametrize("provider", sorted(WORKFLOWS))
def test_repair_ref_is_fenced_with_repair_provenance(provider, sandbox):
    work, bare, env = sandbox
    repair_sha = _git(work, "rev-parse", "HEAD", env=env).strip()
    prefix = WORKFLOWS[provider][1]
    branch = f"wow-engineering/fenced-823-1-{prefix}-99-1"
    if provider == "openai":
        target = work / ".wow-repair-target"
        _git(work, "worktree", "add", "--detach", str(target), repair_sha, env=env)
        (target / "module.py").write_text("x = 3\n")
    else:
        target = work
        (work / "module.py").write_text("x = 3\n")
    proc, outputs, _ = _run(
        provider, work, env, True,
        repair_branch=branch, repair_sha=repair_sha, repair_pr=2158,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert outputs["branch"] == branch
    calls = _calls(work)
    assert len(calls) == 1
    call = calls[0]
    assert call["args"]["operation"] == "REPAIR_REF"
    assert call["args"]["branch"] == branch
    assert call["args"]["sha"] == outputs["head_sha"]
    assert call["args"]["repair_pr"] == 2158
    assert call["args"]["repair_sha"] == repair_sha
    assert call["args"]["expected_incident"] == 823
    assert call["args"]["receipt"] == str(work.parent / "runner_temp" / "wow-writer-lease.json")
    assert call["cwd"] == str(work)
    verify_calls = _verify_calls(work)
    assert len(verify_calls) >= 1
    assert "verify-evidence" in verify_calls[0]
    assert "--pr 2158" in verify_calls[0]
    assert f"--head-sha {repair_sha}" in verify_calls[0]
    assert _git(bare, "show", f"{branch}:module.py", env=env) == "x = 3\n"


@pytest.mark.parametrize("provider", sorted(WORKFLOWS))
def test_tracked_modification_still_delivered(provider, sandbox):
    work, bare, env = sandbox
    (work / "module.py").write_text("x = 2\n")
    proc, outputs, branch = _run(provider, work, env, changed=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _git(bare, "show", f"{branch}:module.py", env=env) == "x = 2\n"


@pytest.mark.parametrize("provider", sorted(WORKFLOWS))
def test_claimed_change_without_any_change_fails_closed(provider, sandbox):
    work, bare, env = sandbox
    proc, outputs, branch = _run(provider, work, env, changed=True)
    assert proc.returncode != 0
    # Both providers must reject a false change; their typed failure codes differ.
    expected_error = (
        "ENGINEERING_CHANGED_BUT_NO_DIFF" if provider == "openai"
        else "Claude reported changes but returned no working-tree diff."
    )
    assert expected_error in proc.stderr + proc.stdout
    assert "branch" not in outputs
    assert _calls(work) == []
    assert _git(bare, "branch", "--list", branch, env=env).strip() == ""


@pytest.mark.parametrize("provider", sorted(WORKFLOWS))
def test_ignored_files_only_are_not_a_change(provider, sandbox):
    work, bare, env = sandbox
    (work / "__pycache__").mkdir()
    (work / "__pycache__" / "module.cpython-311.pyc").write_bytes(b"\0")
    handoff = work / "artifacts/wow-engine/v17/.agent-handoff"
    handoff.mkdir(parents=True)
    (handoff / "implementation.json").write_text("{}")
    proc, _, branch = _run(provider, work, env, changed=True)
    assert proc.returncode != 0
    # Both providers must reject a false change; their typed failure codes differ.
    expected_error = (
        "ENGINEERING_CHANGED_BUT_NO_DIFF" if provider == "openai"
        else "Claude reported changes but returned no working-tree diff."
    )
    assert expected_error in proc.stderr + proc.stdout
    assert _calls(work) == []
    assert _git(bare, "branch", "--list", branch, env=env).strip() == ""


@pytest.mark.parametrize("provider", sorted(WORKFLOWS))
def test_reported_no_change_does_not_push(provider, sandbox):
    work, bare, env = sandbox
    (work / "scratch.txt").write_text("not delivered\n")
    proc, outputs, branch = _run(provider, work, env, changed=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert outputs["changed"] == "false"
    assert outputs["branch"] == ""
    assert _calls(work) == []
    assert _git(bare, "branch", "--list", branch, env=env).strip() == ""
