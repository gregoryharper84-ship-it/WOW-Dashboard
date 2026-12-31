"""Canonical database writer admission for trusted engineering workflows.

The lease RPCs are the single admission authority for ChatGPT, Claude and the
owner-source adoption route. A caller-supplied owner is never trusted by itself:
the RPCs are SECURITY DEFINER and only the trusted runner holds the attested
service-role store credentials. Provider agents never receive this module's
credentials or the mutation gateway token.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path

# Safe under `python -I` on Python 3.11+: adds ONLY the trusted script directory,
# never cwd or a candidate repository path.
_TRUSTED_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_TRUSTED_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_TRUSTED_SCRIPT_DIR))

try:
    from .engineering_fenced_writer import FencingHold, GitHubAppWriter, store_from_env
except ImportError:  # trusted direct-script Actions invocation
    from engineering_fenced_writer import FencingHold, GitHubAppWriter, store_from_env

OWNER_PREFIX = "github-actions:"
OWNER_RE = re.compile(r"[A-Za-z0-9:._/-]{8,256}\Z")
GROUP_RE = re.compile(r"(?:GLOBAL|P0_[A-Z0-9_]+)\Z")
TRUSTED_WORKFLOWS = frozenset({
    "wow-v17-engineering-auto-repair",
    "wow-v17-chatgpt-engineering-worker",
    "wow-v17-claude-engineering-worker",
})


class AdmissionError(RuntimeError):
    pass


def canonical_owner(env: dict) -> str:
    run = str(env.get("GITHUB_RUN_ID", ""))
    attempt = str(env.get("GITHUB_RUN_ATTEMPT", ""))
    workflow = str(env.get("GITHUB_WORKFLOW", ""))
    if (not run.isdecimal() or not attempt.isdecimal()
            or int(run) <= 0 or not 1 <= int(attempt) <= 10
            or workflow not in TRUSTED_WORKFLOWS):
        raise AdmissionError("WRITER_ADMISSION_IDENTITY_INVALID")
    owner = f"{OWNER_PREFIX}{run}:{attempt}:{workflow}"
    if not OWNER_RE.fullmatch(owner):
        raise AdmissionError("WRITER_ADMISSION_IDENTITY_INVALID")
    return owner


def _read_receipt(path: Path, expected_owner: str | None = None) -> list[dict]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or not rows:
            raise ValueError("receipt must contain one or more leases")
        checked = []
        for row in rows:
            if (not isinstance(row, dict)
                    or type(row.get("incident_id")) is not int
                    or row["incident_id"] <= 0
                    or type(row.get("epoch")) is not int
                    or row["epoch"] <= 0
                    or not isinstance(row.get("owner_id"), str)
                    or not row["owner_id"].startswith(OWNER_PREFIX)
                    or not OWNER_RE.fullmatch(row["owner_id"])
                    or (expected_owner is not None and row["owner_id"] != expected_owner)
                    or not isinstance(row.get("lease_group"), str)
                    or not GROUP_RE.fullmatch(row["lease_group"])):
                raise ValueError("receipt identity invalid")
            checked.append({"incident_id": row["incident_id"],
                            "owner_id": row["owner_id"], "epoch": row["epoch"],
                            "lease_group": row["lease_group"]})
        incidents = [row["incident_id"] for row in checked]
        if len(set(incidents)) != len(incidents):
            raise ValueError("duplicate receipt incidents")
        return checked
    except (OSError, ValueError, TypeError):
        raise AdmissionError("WRITER_ADMISSION_RECEIPT_INVALID") from None


def recover_orphans(*, store=None, reader=None, env: dict | None = None) -> dict:
    """Confirm writes a dead run left PENDING, by exact GitHub readback only.

    One orphaned PENDING intent blocks every claim in its lease group. This
    never resends, clears or guesses: an intent without positive proof stays
    PENDING, is reported, and keeps blocking until governed resolution.
    """
    env = env if env is not None else dict(os.environ)
    store = store or store_from_env(env)
    orphans = store.orphaned_mutations()
    confirmed, unresolved = [], []
    if orphans and reader is None:
        reader = GitHubAppWriter(env.get("GH_TOKEN", ""))
    for intent in orphans:
        proven = reader.exact_readback(intent) and store.confirm(intent) is True
        (confirmed if proven else unresolved).append(
            f"{intent.incident_id}:{intent.epoch}:{intent.operation}:{intent.mutation_id}")
    return {"confirmed": confirmed, "unresolved": unresolved}


def claim(incident_ids: list[int], owner: str, lease_group: str, path: Path,
          *, store=None, env: dict | None = None) -> list[dict]:
    if (not incident_ids or len(set(incident_ids)) != len(incident_ids)
            or any(type(i) is not int or i <= 0 for i in incident_ids)
            or not isinstance(owner, str)
            or not owner.startswith(OWNER_PREFIX) or not OWNER_RE.fullmatch(owner)
            or not isinstance(lease_group, str) or not GROUP_RE.fullmatch(lease_group)):
        raise AdmissionError("WRITER_ADMISSION_CLAIM_INVALID")
    if path.exists():
        raise AdmissionError("WRITER_ADMISSION_RECEIPT_ALREADY_EXISTS")
    store = store or store_from_env(env or dict(os.environ))
    held: list[dict] = []
    try:
        for incident_id in incident_ids:
            lease = store.claim_writer_lease(incident_id, owner, lease_group)
            if (not isinstance(lease, dict)
                    or lease.get("incident_id") != incident_id
                    or type(lease.get("epoch")) is not int or lease["epoch"] <= 0):
                raise FencingHold("LEASE_STORE_INVALID_RESPONSE")
            held.append({"incident_id": incident_id, "owner_id": owner,
                         "epoch": lease["epoch"], "lease_group": lease_group})
            if lease.get("owner_id") != owner:
                raise FencingHold("LEASE_STORE_INVALID_RESPONSE")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(held, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        return held
    except Exception:
        # Release partial claims through the same closed-epoch path as a normal
        # release: a HELD lease cannot transition directly to RELEASED.
        for lease in reversed(held):
            try:
                status = store.close_epoch(
                    lease["incident_id"], lease["owner_id"],
                    lease["epoch"], lease["lease_group"])
                if status == "DRAINED":
                    store.release_writer_lease(
                        lease["incident_id"], lease["owner_id"], lease["epoch"])
            except FencingHold:
                pass
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def gate(path: Path, *, store=None, env: dict | None = None,
         incident_id: int | None = None,
         expected_owner: str | None = None) -> None:
    if incident_id is not None and (type(incident_id) is not int or incident_id <= 0):
        raise AdmissionError("WRITER_ADMISSION_GATE_INVALID")
    store = store or store_from_env(env or dict(os.environ))
    leases = _read_receipt(path, expected_owner)
    if incident_id is not None and all(row["incident_id"] != incident_id for row in leases):
        raise AdmissionError(f"LEASE_RECEIPT_INCIDENT_MISMATCH:{incident_id}")
    for lease in leases:
        if store.check_writer_lease(
                lease["incident_id"], lease["owner_id"], lease["epoch"]) is not True:
            raise AdmissionError(f"LEASE_LOST:{lease['incident_id']}")


# Longest lease the claim and renew RPCs accept. Every agent or test step must
# finish inside it; if one does not, the next renewal or gate fails closed.
LEASE_TTL_SECONDS = 1800


def renew(path: Path, *, store=None, env: dict | None = None,
          expected_owner: str | None = None) -> None:
    """Extend every held lease once, then exit.

    There is no background renewal on purpose. A resident process would keep the
    store credential in its environment while agents, and the tests they wrote,
    run under the same UID and can read ``/proc/<pid>/environ``.
    """
    store = store or store_from_env(env or dict(os.environ))
    for lease in _read_receipt(path, expected_owner):
        if store.renew_writer_lease(
                lease["incident_id"], lease["owner_id"],
                lease["epoch"], LEASE_TTL_SECONDS) is not True:
            raise AdmissionError(f"LEASE_LOST:{lease['incident_id']}")


def resume(path: Path, *, store=None, env: dict | None = None,
           expected_owner: str | None = None) -> None:
    """Make every lease in the receipt usable for a write by the delivery job.

    A live lease is extended. An agent run can outlast the longest lease; its
    expired, unclosed epoch still blocks every other claim on the incident, so
    the same run closes and releases it and claims the next epoch. An epoch that
    was closed, released or taken over is never reclaimed.
    """
    store = store or store_from_env(env or dict(os.environ))
    leases = _read_receipt(path, expected_owner)
    for index, lease in enumerate(leases):
        identity = (lease["incident_id"], lease["owner_id"], lease["epoch"])
        if store.renew_writer_lease(*identity, LEASE_TTL_SECONDS) is True:
            continue
        if store.lease_held_and_open(*identity) is not True:
            raise AdmissionError(f"LEASE_LOST:{lease['incident_id']}")
        status = store.close_epoch(*identity, lease["lease_group"])
        if status != "DRAINED":
            raise AdmissionError(
                f"WRITER_EPOCH_NOT_DRAINED:{lease['incident_id']}:{status}")
        if store.release_writer_lease(*identity) is not True:
            raise AdmissionError(f"LEASE_RELEASE_REJECTED:{lease['incident_id']}")
        # From here this run holds nothing for the incident until the claim lands.
        _write_receipt(path, leases[:index] + leases[index + 1:])
        claimed = store.claim_writer_lease(
            lease["incident_id"], lease["owner_id"], lease["lease_group"])
        leases[index] = {**lease, "epoch": claimed["epoch"]}
        _write_receipt(path, leases)


def _write_receipt(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.unlink(missing_ok=True)
        return
    temporary = path.with_name(path.name + ".new")
    temporary.unlink(missing_ok=True)
    temporary.touch(mode=0o600)
    temporary.write_text(json.dumps(rows, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def release(path: Path, *, store=None, env: dict | None = None,
            expected_owner: str | None = None) -> None:
    """Close every epoch first, then release only DRAINED exact leases."""
    if not path.exists():
        return
    store = store or store_from_env(env or dict(os.environ))
    leases = _read_receipt(path, expected_owner)
    for lease in leases:
        status = store.close_epoch(
            lease["incident_id"], lease["owner_id"], lease["epoch"],
            lease["lease_group"])
        if status != "DRAINED":
            raise AdmissionError(
                f"WRITER_EPOCH_NOT_DRAINED:{lease['incident_id']}:{status}")
    for lease in leases:
        if store.release_writer_lease(
                lease["incident_id"], lease["owner_id"], lease["epoch"]) is not True:
            raise AdmissionError(f"LEASE_RELEASE_REJECTED:{lease['incident_id']}")
    try:
        path.unlink()
    except OSError:
        raise AdmissionError("WRITER_ADMISSION_RECEIPT_UNLINK_FAILED") from None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["claim", "gate", "renew", "resume", "release"])
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument("--incidents", default="")
    parser.add_argument("--incident", type=int, default=None)
    parser.add_argument("--group", default="GLOBAL")
    args = parser.parse_args()
    env = dict(os.environ)
    try:
        owner = canonical_owner(env)
        if args.action == "claim":
            if args.incident is not None:
                raise AdmissionError("WRITER_ADMISSION_ARGUMENT_INVALID")
            ids = [int(i) for i in args.incidents.split(",")
                   if i and i not in {"null", "NONE"}]
            recovery = recover_orphans(env=env)
            if recovery["confirmed"] or recovery["unresolved"]:
                print("WRITER_ORPHAN_RECOVERY " + json.dumps(recovery, sort_keys=True))
            if recovery["unresolved"]:
                raise AdmissionError("LEASE_BUSY")
            claim(ids, owner, args.group, args.receipt, env=env)
        elif args.action == "gate":
            if args.incident is None:
                raise AdmissionError("WRITER_ADMISSION_GATE_INCIDENT_REQUIRED")
            gate(args.receipt, env=env, incident_id=args.incident,
                 expected_owner=owner)
        elif args.action == "renew":
            if args.incident is not None:
                raise AdmissionError("WRITER_ADMISSION_ARGUMENT_INVALID")
            renew(args.receipt, env=env, expected_owner=owner)
        elif args.action == "resume":
            if args.incident is not None:
                raise AdmissionError("WRITER_ADMISSION_ARGUMENT_INVALID")
            resume(args.receipt, env=env, expected_owner=owner)
        else:
            if args.incident is not None:
                raise AdmissionError("WRITER_ADMISSION_ARGUMENT_INVALID")
            release(args.receipt, env=env, expected_owner=owner)
    except (AdmissionError, FencingHold, ValueError) as error:
        print("::error::" + str(error))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
