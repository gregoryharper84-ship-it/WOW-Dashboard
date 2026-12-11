"""Artifact validator and preparation helpers for the V17 mutation gateway.

Provider workers produce untrusted patch artifacts. This trusted module validates
provenance and file policy against the exact protected base before a serialized
writer is admitted. It never performs network access or GitHub writes.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from uuid import NAMESPACE_URL, uuid5

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
WORKFLOWS = {
    "wow-v17-chatgpt-engineering-worker": "openai",
    "wow-v17-claude-engineering-worker": "anthropic",
}
LEASE_GROUP = re.compile(r"^(GLOBAL|P0_[A-Z0-9_]+)$")
SHA = re.compile(r"^[0-9a-f]{40}$")
RISK = re.compile(r"^[A-Z][A-Z0-9_-]{1,31}$")
BLOCKED_PREFIXES = (
    ".github/", ".agents/", ".claude/", ".codex/", ".git/", "scripts/",
    "artifacts/wow-engine/v17/.agent-handoff/",
)
BLOCKED_EXACT = {
    "CODEOWNERS", ".gitmodules", ".gitattributes", ".gitignore", "render.yaml",
}


class GatewayHold(RuntimeError):
    pass


def _git(root: Path, *args: str, text: bool = True) -> str | bytes:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=text,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise GatewayHold("PATCH_GIT_OPERATION_FAILED") from exc
    return result.stdout.strip() if text else result.stdout


def _safe_paths(paths: list[str], protected: set[str]) -> None:
    if not paths or len(paths) > 24 or len(set(paths)) != len(paths):
        raise GatewayHold("PATCH_FILE_COUNT_INVALID")
    for path in paths:
        pure = PurePosixPath(path)
        if (not path or path.startswith("/") or "\\" in path or
                any(ord(ch) < 32 for ch in path) or ".." in pure.parts or
                path in BLOCKED_EXACT or pure.name in {"CODEOWNERS", "AGENTS.md"} or
                path.startswith(BLOCKED_PREFIXES) or path in protected or
                path.startswith("scripts/")):
            raise GatewayHold("PATCH_PROTECTED_PATH_DENIED:" + path)


def _trusted_policy(worktree: Path) -> set[str]:
    policy_dir = worktree / "artifacts/wow-engine/v17"
    if not (policy_dir / "agent_identity_policy.py").is_file():
        raise GatewayHold("PATCH_TRUST_POLICY_UNAVAILABLE")
    sys.path.insert(0, str(policy_dir))
    try:
        importlib.invalidate_caches()
        policy = importlib.import_module("agent_identity_policy")
        return set(policy.governance_trust_roots(worktree))
    except Exception as exc:
        raise GatewayHold("PATCH_TRUST_POLICY_UNAVAILABLE") from exc
    finally:
        try:
            sys.path.remove(str(policy_dir))
        except ValueError:
            pass
        sys.modules.pop("agent_identity_policy", None)


def validate_artifact(
    artifact_dir: Path,
    worktree: Path,
    *,
    source_run_id: int,
    source_run_attempt: int,
    source_sha: str,
    source_workflow: str,
    source_event: str,
    repository: str,
    current_main_sha: str,
) -> dict:
    artifact_dir, worktree = artifact_dir.resolve(), worktree.resolve()
    try:
        manifest = json.loads((artifact_dir / "manifest.json").read_text(encoding="utf-8"))
        implementation = json.loads((artifact_dir / "implementation.json").read_text(encoding="utf-8"))
        patch = (artifact_dir / "patch.diff").read_bytes()
        listed_files = (artifact_dir / "changed-files.txt").read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError, UnicodeDecodeError):
        raise GatewayHold("PATCH_ARTIFACT_INCOMPLETE") from None
    if not isinstance(manifest, dict) or not isinstance(implementation, dict):
        raise GatewayHold("PATCH_ARTIFACT_SCHEMA_INVALID")
    provider = manifest.get("provider")
    if (manifest.get("schema_version") != 1
            or manifest.get("status") != "ISOLATED_PATCH_PREPARED"
            or manifest.get("build_only") is not True
            or manifest.get("can_execute") is not False
            or manifest.get("terminal_authority") != "V17_TERMINAL_REDUCER"):
        raise GatewayHold("PATCH_ARTIFACT_NOT_BUILD_ONLY")
    if manifest.get("repair_bound") is True or manifest.get("repair_pr") is not None:
        raise GatewayHold("PATCH_REPAIR_REPLAY_REQUIRES_SEPARATE_GATE")
    if (repository != REPO or manifest.get("repository") != repository
            or manifest.get("source_sha") != source_sha
            or manifest.get("source_workflow") != source_workflow
            or manifest.get("source_event") != source_event
            or source_event != "workflow_dispatch"
            or manifest.get("workflow_run_id") != source_run_id
            or manifest.get("workflow_attempt") != source_run_attempt):
        raise GatewayHold("PATCH_SOURCE_PROVENANCE_MISMATCH")
    if provider not in WORKFLOWS or WORKFLOWS[provider] != source_workflow:
        raise GatewayHold("PATCH_PROVIDER_WORKFLOW_MISMATCH")
    if not SHA.fullmatch(source_sha or "") or manifest.get("base_sha") != source_sha:
        raise GatewayHold("PATCH_BASE_SHA_MISMATCH")
    if current_main_sha != source_sha:
        raise GatewayHold("PATCH_BASE_ADVANCED")
    incident, risk, lease_group = (
        manifest.get("incident_id"), manifest.get("risk_class"), manifest.get("lease_group"))
    if (type(incident) is not int or incident <= 0 or not isinstance(risk, str)
            or not RISK.fullmatch(risk) or not isinstance(lease_group, str)
            or not LEASE_GROUP.fullmatch(lease_group)):
        raise GatewayHold("PATCH_INCIDENT_RISK_OR_LEASE_IDENTITY_INVALID")
    if (implementation.get("changed") is not True
            or str(implementation.get("incident_id")) != str(incident)
            or implementation.get("risk_class") != risk):
        raise GatewayHold("PATCH_IMPLEMENTATION_RESULT_MISMATCH")
    if (not patch or len(patch) > 1024 * 1024
            or hashlib.sha256(patch).hexdigest() != manifest.get("patch_sha256")):
        raise GatewayHold("PATCH_DIGEST_MISMATCH")
    if listed_files != manifest.get("changed_files"):
        raise GatewayHold("PATCH_CHANGED_FILE_MANIFEST_MISMATCH")
    protected = _trusted_policy(worktree)
    _safe_paths(listed_files, protected)
    if _git(worktree, "rev-parse", "HEAD") != source_sha:
        raise GatewayHold("PATCH_WORKTREE_HEAD_MISMATCH")
    patch_path = artifact_dir / "patch.diff"
    try:
        subprocess.run(["git", "-C", str(worktree), "apply", "--check", str(patch_path)],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "-C", str(worktree), "apply", "--index", str(patch_path)],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except (OSError, subprocess.CalledProcessError):
        raise GatewayHold("PATCH_APPLY_FAILED") from None
    actual = _git(worktree, "diff", "--cached", "--name-only", "-z", text=False)
    actual_files = [p.decode("utf-8", errors="strict") for p in actual.split(b"\0") if p]
    if actual_files != listed_files:
        raise GatewayHold("PATCH_APPLIED_FILE_SET_MISMATCH")
    _git(worktree, "diff", "--cached", "--check")
    numstat = _git(worktree, "diff", "--cached", "--numstat")
    if any(line.split("\t", 2)[:2] == ["-", "-"] for line in numstat.splitlines()):
        raise GatewayHold("PATCH_BINARY_FILE_FORBIDDEN")
    modes = _git(worktree, "ls-files", "-s", "-z", text=False)
    mode_by_path = {}
    for entry in modes.split(b"\0"):
        if not entry:
            continue
        metadata, name = entry.split(b"\t", 1)
        mode_by_path[name.decode("utf-8", errors="strict")] = metadata.split()[0].decode()
    if any(mode_by_path.get(path) not in {"100644", None} for path in listed_files):
        raise GatewayHold("PATCH_UNSAFE_FILE_MODE")
    return manifest


def commit_patch(worktree: Path, incident: int, risk: str) -> str:
    worktree = worktree.resolve()
    if not _git(worktree, "diff", "--cached", "--quiet", text=True) == "":
        # git diff --quiet emits no stdout both when clean and dirty; inspect status below.
        pass
    status = _git(worktree, "status", "--porcelain")
    if not status:
        raise GatewayHold("PATCH_COMMIT_EMPTY")
    _git(worktree, "config", "user.name", "wow-engineering[bot]")
    _git(worktree, "config", "user.email", "339932922+wow-engineering[bot]@users.noreply.github.com")
    _git(worktree, "commit", "-m", f"WOW V17 Engineering: incident {incident} ({risk})")
    return str(_git(worktree, "rev-parse", "HEAD"))


def branch_name(incident: int, epoch: int, source_run_id: int,
                source_run_attempt: int, provider: str) -> str:
    if (type(incident) is not int or incident <= 0 or type(epoch) is not int or epoch <= 0
            or type(source_run_id) is not int or source_run_id <= 0
            or type(source_run_attempt) is not int or source_run_attempt <= 0
            or provider not in WORKFLOWS):
        raise GatewayHold("MUTATION_BRANCH_IDENTITY_INVALID")
    branch = f"wow-engineering/fenced-{incident}-{epoch}-r{source_run_id}-a{source_run_attempt}-{provider}"
    if len(branch) > 150:
        raise GatewayHold("MUTATION_BRANCH_LENGTH_INVALID")
    return branch


def mutation_id(repository: str, source_run_id: int, attempt: int,
                incident: int, epoch: int, operation: str) -> str:
    if (repository != REPO or operation not in {"PUSH_REF", "CREATE_PR"}
            or min(source_run_id, attempt, incident, epoch) <= 0):
        raise GatewayHold("MUTATION_IDENTITY_INVALID")
    return str(uuid5(NAMESPACE_URL,
                     f"{repository}:{source_run_id}:{attempt}:{incident}:{epoch}:{operation}"))


def pr_body(manifest: dict, source_run_id: int, source_run_attempt: int,
            source_workflow: str, source_sha: str) -> str:
    marker = f"<!-- WOW_ENGINEERING_BUILD_SOURCE:{source_run_id}:{source_run_attempt} -->"
    files = "\n".join(f"- `{p}`" for p in manifest["changed_files"])
    return f"""{marker}
## WOW V17 governed engineering patch

- Incident: #{manifest["incident_id"]}
- Risk class: `{manifest["risk_class"]}`
- Provider: `{manifest["provider"]}`
- Lease group: `{manifest["lease_group"]}`
- Build workflow: `{source_workflow}`
- Build run: [{source_run_id}]({{server_url}}/{{repository}}/actions/runs/{source_run_id}) (attempt {source_run_attempt})
- Exact base SHA: `{source_sha}`
- Patch SHA-256: `{manifest["patch_sha256"]}`

### Changed files
{files}

### Governance
- Candidate was built in read-only mode and independently revalidated before mutation.
- This PR is created as a draft through the durable, epoch-fenced mutation gateway.
- `can_execute=false`; no merge, deployment, production configuration change, live trading, or market order is authorized.
- Required CI, independent QA, Release Authority, exact-head verification, and owner approval remain mandatory.
"""


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="command", required=True)
    val = sub.add_parser("validate")
    val.add_argument("--artifact-dir", required=True)
    val.add_argument("--worktree", required=True)
    for arg in ("source-run-id", "source-run-attempt", "source-sha", "source-workflow",
                "source-event", "repository", "current-main-sha"):
        val.add_argument("--" + arg, required=True)
    commit = sub.add_parser("commit")
    commit.add_argument("--worktree", required=True)
    commit.add_argument("--incident", type=int, required=True)
    commit.add_argument("--risk", required=True)
    branch = sub.add_parser("branch")
    for arg in ("incident", "epoch", "source-run-id", "source-run-attempt"):
        branch.add_argument("--" + arg, type=int, required=True)
    branch.add_argument("--provider", required=True)
    mid = sub.add_parser("mutation-id")
    for arg in ("source-run-id", "attempt", "incident", "epoch"):
        mid.add_argument("--" + arg, type=int, required=True)
    mid.add_argument("--operation", required=True)
    mid.add_argument("--repository", default=REPO)
    body = sub.add_parser("pr-body")
    body.add_argument("--manifest", required=True)
    body.add_argument("--source-run-id", type=int, required=True)
    body.add_argument("--source-run-attempt", type=int, required=True)
    body.add_argument("--source-workflow", required=True)
    body.add_argument("--source-sha", required=True)
    args = p.parse_args()
    try:
        if args.command == "validate":
            result = validate_artifact(
                Path(args.artifact_dir), Path(args.worktree),
                source_run_id=args.source_run_id, source_run_attempt=args.source_run_attempt,
                source_sha=args.source_sha, source_workflow=args.source_workflow,
                source_event=args.source_event, repository=args.repository,
                current_main_sha=args.current_main_sha,
            )
            print(json.dumps(result, sort_keys=True))
        elif args.command == "commit":
            print(commit_patch(Path(args.worktree), args.incident, args.risk))
        elif args.command == "branch":
            print(branch_name(args.incident, args.epoch, args.source_run_id,
                              args.source_run_attempt, args.provider))
        elif args.command == "mutation-id":
            print(mutation_id(args.repository, args.source_run_id, args.attempt,
                              args.incident, args.epoch, args.operation))
        else:
            manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
            print(pr_body(manifest, args.source_run_id, args.source_run_attempt,
                          args.source_workflow, args.source_sha))
    except (GatewayHold, OSError, ValueError, KeyError, TypeError) as exc:
        reason = str(exc) if isinstance(exc, GatewayHold) else "MUTATION_GATEWAY_INPUT_INVALID"
        print(f"::error::{reason}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
