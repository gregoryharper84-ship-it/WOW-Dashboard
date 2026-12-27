"""Protected Engineering App entrypoint for a single fenced GitHub mutation.

This is a staged integration adapter, NOT an independent writer/controller.
The existing Engineering worker must first produce an authoritative lease
receipt and only then invoke this module with App-only credentials.
"""
from __future__ import annotations

import argparse
import json
import os
import time
import uuid
from pathlib import Path

try:
    from .engineering_fenced_writer import (
        GROUP, REPO, FencingHold, Gateway, GitHubAppWriter, Intent, store_from_env,
    )
    from .engineering_writer_admission import (
        AdmissionError, TRUSTED_WORKFLOWS, canonical_owner,
    )
except ImportError:  # trusted direct-script Actions invocation
    from engineering_fenced_writer import (
        GROUP, REPO, FencingHold, Gateway, GitHubAppWriter, Intent, store_from_env,
    )
    from engineering_writer_admission import (
        AdmissionError, TRUSTED_WORKFLOWS, canonical_owner,
    )


def receipt_identity(path: Path, env: dict) -> tuple[int, str, int, str]:
    try:
        expected_owner = canonical_owner(env)
        items = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(items, list) or len(items) != 1:
            raise ValueError("one canonical lease receipt required")
        row = items[0]
        incident = row["incident_id"]
        owner = row["owner_id"]
        epoch = row["epoch"]
        group = env["WOW_ENGINEERING_LEASE_GROUP"]
        if (type(incident) is not int or incident <= 0 or
                type(epoch) is not int or epoch <= 0 or
                owner != expected_owner or
                not isinstance(group, str) or not GROUP.fullmatch(group) or
                row.get("lease_group") != group):
            raise ValueError("untrusted actor or lease identity")
        return incident, owner, epoch, group
    except (OSError, ValueError, KeyError, TypeError, AdmissionError):
        raise FencingHold("WRITER_LEASE_RECEIPT_UNVERIFIED") from None


def worker_mutation_id(incident: int, owner: str, epoch: int, group: str,
                       operation: str, branch: str, sha: str,
                       source_pr: int | None = None, source_sha: str = "",
                       repair_pr: int | None = None, repair_sha: str = "") -> str:
    """Deterministic retry identity for one exact worker mutation attempt."""
    material = "|".join((
        f"incident={incident}", f"owner={owner}", f"epoch={epoch}", f"group={group}",
        f"operation={operation}", f"branch={branch}", f"sha={sha}",
        f"source_pr={source_pr if source_pr is not None else ''}",
        f"source_sha={source_sha}",
        f"repair_pr={repair_pr if repair_pr is not None else ''}",
        f"repair_sha={repair_sha}",
    ))
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "wow-worker-mutation:" + material))


def deliver(args, env: dict | None = None, *, store=None, github=None) -> str:
    env = dict(os.environ if env is None else env)
    # This can never be invoked as provider-supplied code or on a PR checkout.
    if (env.get("GITHUB_REPOSITORY") != REPO
            or env.get("GITHUB_REF") != "refs/heads/main"
            or env.get("GITHUB_WORKFLOW") not in TRUSTED_WORKFLOWS
            or env.get("WOW_CAN_EXECUTE") != "false"
            or env.get("WOW_DRY_RUN_ONLY") != "true"):
        raise FencingHold("UNTRUSTED_ENGINEERING_WORKFLOW_CONTEXT")
    app = env.get("APP_TOKEN", "")
    readonly = env.get("GH_TOKEN", "")
    if not app or not readonly or app == readonly:
        raise FencingHold("INDEPENDENT_APP_WRITE_IDENTITY_REQUIRED")
    incident, owner, epoch, group = receipt_identity(Path(args.receipt), env)
    expected_incident = getattr(args, "expected_incident", None)
    if expected_incident is not None:
        if (type(expected_incident) is not int or expected_incident <= 0
                or expected_incident != incident):
            raise FencingHold("LEASE_RECEIPT_INCIDENT_MISMATCH")
    if args.operation == "CLOSE_EPOCH":
        if any(getattr(args, field, "") for field in (
                "mutation_id", "branch", "sha", "payload_file", "source_pr", "source_sha",
                "repair_pr", "repair_sha", "non_draft")):
            raise FencingHold("EPOCH_CLOSE_MUTATION_ARGUMENTS_FORBIDDEN")
        if store is None:
            store = store_from_env(env)
        status = store.close_epoch(incident, owner, epoch, group)
        if status not in {"DRAINED", "DRAINING"}:
            raise FencingHold("WRITER_EPOCH_CLOSE_DENIED")
        return status
    payload = ""
    if args.operation == "CREATE_PR":
        try:
            payload = Path(args.payload_file).read_text(encoding="utf-8")
        except (OSError, TypeError):
            raise FencingHold("PR_BODY_UNAVAILABLE") from None
    elif args.payload_file:
        raise FencingHold("NON_PR_BODY_FORBIDDEN")
    source_pr = getattr(args, "source_pr", 0) or None
    source_sha = getattr(args, "source_sha", "") or ""
    if (source_pr is None) != (not bool(source_sha)):
        raise FencingHold("SOURCE_REPLAY_IDENTITY_INCOMPLETE")
    repair_pr = getattr(args, "repair_pr", 0) or None
    repair_sha = getattr(args, "repair_sha", "") or ""
    if (repair_pr is None) != (not bool(repair_sha)):
        raise FencingHold("REPAIR_PROVENANCE_INCOMPLETE")
    non_draft = bool(getattr(args, "non_draft", False))
    if non_draft and args.operation != "CREATE_PR":
        raise FencingHold("NON_PR_DRAFT_ARGUMENT_FORBIDDEN")
    mutation_id = getattr(args, "mutation_id", "") or worker_mutation_id(
        incident, owner, epoch, group, args.operation, args.branch, args.sha,
        source_pr, source_sha, repair_pr, repair_sha)
    intent = Intent(mutation_id, incident, owner, epoch, group,
                    args.operation, args.branch, args.sha, payload,
                    source_pr=source_pr, source_sha=source_sha,
                    draft=False if (source_pr is not None or non_draft) else True,
                    repair_pr=repair_pr, repair_sha=repair_sha)
    intent.validate()
    if args.operation in {"PUSH_REF", "REPAIR_REF"} and github is None:
        # A deterministic local checkout failure must never create a durable
        # PENDING remote reservation; record it before reserving in the DB.
        import subprocess
        try:
            sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
            remote = subprocess.check_output(["git", "remote", "get-url", "origin"], text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            raise FencingHold("PUSH_REF_LOCAL_PREFLIGHT_FAILED") from None
        if sha != args.sha or remote not in {
                f"https://github.com/{REPO}", f"https://github.com/{REPO}.git"}:
            raise FencingHold("PUSH_REF_LOCAL_PREFLIGHT_FAILED")
        if args.operation == "REPAIR_REF":
            try:
                ancestor = subprocess.run(
                    ["git", "merge-base", "--is-ancestor", repair_sha, args.sha],
                    capture_output=True, timeout=15).returncode == 0
            except (OSError, subprocess.SubprocessError):
                ancestor = False
            if not ancestor:
                raise FencingHold("REPAIR_REF_LOCAL_HISTORY_INVALID")
    if store is None:
        store = store_from_env(env)
    if github is None:
        github = GitHubAppWriter(app)
    return Gateway(store, github).deliver(intent)


MUTATION_RECONCILE_RETRY_CODES = frozenset({
    "GITHUB_MUTATION_OUTCOME_UNKNOWN",
    "MUTATION_CONFIRMATION_UNVERIFIED",
    "LEASE_STORE_UNAVAILABLE",
    "LEASE_STORE_INVALID_RESPONSE",
})


def deliver_with_recovery(args, env: dict | None = None, *, store=None, github=None,
                          sleep=time.sleep) -> str:
    """Bounded same-owner reconcile retry; never repeats an ambiguous write.

    A second deliver() with the same deterministic identity observes
    PENDING/CONFIRMED and is readback-only. CLOSE_EPOCH is never retried.
    """
    if args.operation == "CLOSE_EPOCH":
        return deliver(args, env, store=store, github=github)
    try:
        return deliver(args, env, store=store, github=github)
    except FencingHold as err:
        if str(err) not in MUTATION_RECONCILE_RETRY_CODES:
            raise
        sleep(2)
        return deliver(args, env, store=store, github=github)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--receipt", required=True)
    p.add_argument("--mutation-id", default="")
    p.add_argument("--operation", required=True, choices=["CREATE_BRANCH","PUSH_REF","CREATE_PR","REPAIR_REF","CLOSE_EPOCH"])
    p.add_argument("--branch", default="")
    p.add_argument("--sha", default="")
    p.add_argument("--payload-file", default="")
    p.add_argument("--source-pr", type=int, default=0)
    p.add_argument("--source-sha", default="")
    p.add_argument("--repair-pr", type=int, default=0)
    p.add_argument("--repair-sha", default="")
    p.add_argument("--expected-incident", type=int, default=None)
    p.add_argument("--non-draft", action="store_true")
    args = p.parse_args()
    try:
        status = deliver_with_recovery(args)
    except FencingHold as err:
        print(f"::error::{err}")
        raise SystemExit(1) from None
    print(json.dumps({"status":status, "can_execute":False}, sort_keys=True))
    if status == "DRAINING":
        raise SystemExit(1)  # Durable owned re-entry; never a release authorization.


if __name__ == "__main__":
    main()
