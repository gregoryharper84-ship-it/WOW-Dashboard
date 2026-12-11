"""Trusted CLI for claim/bind/release of a durable writer lease.

The CLI is permitted only in the protected mutation gateway on main. It does
not grant execution authority and never exposes service-role credentials to an
implementation provider.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from v17.engineering_fenced_lease import SupabaseLeaseController
from v17.engineering_fenced_writer import FencingHold, GROUP, OWNER, REPO


def trusted_context(env: dict) -> tuple[str, str]:
    if (env.get("GITHUB_REPOSITORY") != REPO
            or env.get("GITHUB_REF") != "refs/heads/main"
            or env.get("GITHUB_WORKFLOW") != "wow-v17-engineering-mutation-gateway"
            or env.get("WOW_CAN_EXECUTE") != "false"
            or env.get("WOW_DRY_RUN_ONLY") != "true"):
        raise FencingHold("UNTRUSTED_ENGINEERING_WORKFLOW_CONTEXT")
    run_id = env.get("WOW_ENGINEERING_OWNER_RUN_ID") or env.get("GITHUB_RUN_ID", "")
    attempt = env.get("WOW_ENGINEERING_OWNER_RUN_ATTEMPT") or env.get("GITHUB_RUN_ATTEMPT", "")
    if not run_id.isdigit() or int(run_id) <= 0 or not attempt.isdigit() or int(attempt) <= 0:
        raise FencingHold("WRITER_OWNER_RUN_IDENTITY_INVALID")
    return run_id, attempt


def controller(env: dict) -> SupabaseLeaseController:
    return SupabaseLeaseController(
        env.get("SUPABASE_URL", ""),
        env.get("SUPABASE_SERVICE_ROLE_KEY", ""),
        env.get("WOW_ENGINEERING_SUPABASE_PROJECT_ID", ""),
    )


def read_receipt(path: Path, env: dict) -> dict:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError("one canonical receipt required")
        row = rows[0]
        run_id, attempt = trusted_context(env)
        incident, epoch, owner, group = row["incident_id"], row["epoch"], row["owner_id"], row["lease_group"]
        if (type(incident) is not int or incident <= 0
                or type(epoch) is not int or epoch <= 0
                or not OWNER.fullmatch(owner or "") or not GROUP.fullmatch(group or "")
                or not owner.startswith(f"github-actions:{run_id}:{attempt}:")
                or group != env.get("WOW_ENGINEERING_LEASE_GROUP")):
            raise ValueError("receipt identity mismatch")
        return row
    except (OSError, ValueError, KeyError, TypeError):
        raise FencingHold("WRITER_LEASE_RECEIPT_UNVERIFIED") from None


def write_receipt(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps([row], sort_keys=True, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def main() -> None:
    env = dict(os.environ)
    run_id, attempt = trusted_context(env)
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("preflight")
    claim = sub.add_parser("claim")
    claim.add_argument("--incident", type=int, required=True)
    claim.add_argument("--lease-group", required=True)
    claim.add_argument("--receipt", required=True)
    claim.add_argument("--ttl-seconds", type=int, default=1800)
    bind = sub.add_parser("bind")
    bind.add_argument("--receipt", required=True)
    bind.add_argument("--branch", required=True)
    release = sub.add_parser("release")
    release.add_argument("--receipt", required=True)
    args = p.parse_args()
    try:
        api = controller(env)
        if args.command == "preflight":
            result = api.preflight()
        elif args.command == "claim":
            group = args.lease_group
            if not GROUP.fullmatch(group):
                raise FencingHold("WRITER_LEASE_GROUP_INVALID")
            owner = f"github-actions:{run_id}:{attempt}:mutation-gateway"
            row = api.claim(args.incident, owner, group, args.ttl_seconds)
            write_receipt(Path(args.receipt), row)
            result = {"status": "CLAIMED", "epoch": row["epoch"], "branch": row["branch"]}
        elif args.command == "bind":
            path = Path(args.receipt)
            row = read_receipt(path, env)
            bound = api.bind_branch(row, args.branch)
            write_receipt(path, bound)
            result = {"status": "BOUND", "branch": args.branch, "epoch": row["epoch"]}
        else:
            row = read_receipt(Path(args.receipt), env)
            status = api.release(row)
            result = {"status": status, "epoch": row["epoch"]}
            if status == "DRAINING":
                print(json.dumps(result, sort_keys=True))
                raise SystemExit(1)
        print(json.dumps(result, sort_keys=True))
    except FencingHold as err:
        print(f"::error::{err}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
