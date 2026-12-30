"""Worker evidence and receipt de-duplication for the post-merge release verifier.

The verifier holds no Render credential. The hourly GET-only observer
(``wow-v17-lean-production-readback``) already reads both services through the
protected environment, so this module authenticates its newest completed run on
the exact current main SHA and validates the receipt that run stored.

Anything missing, stale, foreign or failed is a typed hold: the verifier then
keeps ``RELEASE_WORKER_SHA_UNVERIFIED``. Valid evidence proves deployment
parity only, never acceptance or model certification. ``can_execute=false``.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from v17.lean_production_readback import OBSERVER_PATH, SHA, ReadbackHold, validate_observer_run

# The observer is hourly, but GitHub starts scheduled runs late.
MAX_AGE_SECONDS = 3 * 60 * 60
RECEIPT_HEADING = "## Release / Production Verification Agent"
RECEIPT_AUTHOR = "github-actions[bot]"
DEPLOY_ID = re.compile(r"^dep-[a-z0-9]+$")
_JSON_BLOCK = re.compile(r"~~~json\s*(\{.*?\})\s*~~~", re.S)
_MATERIAL = ("status", "blocker", "acceptance", "reconciliation")


class WorkerEvidenceHold(ValueError):
    pass


def _time(value: Any) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise WorkerEvidenceHold("WORKER_OBSERVER_TIME_INVALID") from exc
    if parsed.tzinfo is None:
        raise WorkerEvidenceHold("WORKER_OBSERVER_TIME_INVALID")
    return parsed


def select_observer_run(runs: Any, *, main_sha: str, now: datetime) -> dict[str, Any]:
    """Newest completed observer run on exact main; it must itself be valid.

    Older successes are never used in place of a newer failed observation.
    """
    if not SHA.fullmatch(main_sha or ""):
        raise WorkerEvidenceHold("MAIN_SHA_INVALID")
    candidates = [
        run for run in (runs if isinstance(runs, list) else [])
        if isinstance(run, dict) and run.get("path") == OBSERVER_PATH
        and run.get("head_sha") == main_sha and run.get("status") == "completed"
    ]
    if not candidates:
        raise WorkerEvidenceHold("WORKER_OBSERVER_RUN_MISSING")
    run = max(candidates, key=lambda item: _time(item.get("created_at")))
    try:
        validate_observer_run(run, target_sha=main_sha, source_run_id=str(run.get("id")))
    except ReadbackHold as exc:
        raise WorkerEvidenceHold(str(exc)) from exc
    if not 0 <= (now - _time(run.get("updated_at"))).total_seconds() <= MAX_AGE_SECONDS:
        raise WorkerEvidenceHold("WORKER_OBSERVATION_STALE")
    return run


def validate_receipt(receipt: Any, *, run: dict[str, Any], main_sha: str) -> dict[str, Any]:
    if not isinstance(receipt, dict):
        raise WorkerEvidenceHold("WORKER_RECEIPT_INVALID")
    if receipt.get("status") != "WEB_WORKER_LIVE_SHA_AND_HEALTH_OBSERVED":
        raise WorkerEvidenceHold("WORKER_PARITY_NOT_OBSERVED")
    if receipt.get("target_sha") != main_sha or receipt.get("observed_main_sha") != main_sha:
        raise WorkerEvidenceHold("WORKER_RECEIPT_SHA_MISMATCH")
    web, worker = receipt.get("web_deploy_id"), receipt.get("worker_deploy_id")
    if (not DEPLOY_ID.fullmatch(str(web or "")) or not DEPLOY_ID.fullmatch(str(worker or ""))
            or web == worker):
        raise WorkerEvidenceHold("WORKER_DEPLOY_ID_INVALID")
    if (receipt.get("health_live") != "HTTP_200"
            or receipt.get("can_execute") is not False
            or receipt.get("production_verified") is not False):
        raise WorkerEvidenceHold("WORKER_RECEIPT_INVARIANT_MISMATCH")
    return {
        "main_sha": main_sha,
        "web_deploy_id": web,
        "worker_deploy_id": worker,
        "observer_run_id": run["id"],
        "observed_at": run["updated_at"],
        "can_execute": False,
    }


def should_publish(result: dict[str, Any], comments: Any, *, merge_sha: str) -> bool:
    """Skip only a PENDING result that repeats the latest trusted receipt."""
    if result.get("status") != "PENDING":
        return True
    receipts = [
        item for item in (comments if isinstance(comments, list) else [])
        if isinstance(item, dict)
        and (item.get("user") or {}).get("login") == RECEIPT_AUTHOR
        and RECEIPT_HEADING in str(item.get("body") or "")
        and f"- protected_main_merge_sha: `{merge_sha}`" in str(item.get("body") or "")
    ]
    if not receipts:
        return True
    latest = max(receipts, key=lambda item: str(item.get("created_at") or ""))
    match = _JSON_BLOCK.search(str(latest.get("body") or ""))
    try:
        previous = json.loads(match.group(1)) if match else None
    except json.JSONDecodeError:
        previous = None
    if not isinstance(previous, dict):
        return True
    return any(previous.get(key) != result.get(key) for key in _MATERIAL)


def _load(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    select = commands.add_parser("select")
    select.add_argument("--runs", required=True)
    select.add_argument("--main-sha", required=True)
    select.add_argument("--output", required=True)
    validate = commands.add_parser("validate")
    validate.add_argument("--run", required=True)
    validate.add_argument("--receipt", required=True)
    validate.add_argument("--main-sha", required=True)
    validate.add_argument("--output", required=True)
    publish = commands.add_parser("should-publish")
    publish.add_argument("--result", required=True)
    publish.add_argument("--comments", required=True)
    publish.add_argument("--merge-sha", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "should-publish":
            print("true" if should_publish(
                _load(args.result), _load(args.comments), merge_sha=args.merge_sha) else "false")
            return 0
        if args.command == "select":
            value = select_observer_run(
                _load(args.runs), main_sha=args.main_sha, now=datetime.now(timezone.utc))
        else:
            value = validate_receipt(
                _load(args.receipt), run=_load(args.run), main_sha=args.main_sha)
    except (WorkerEvidenceHold, OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, WorkerEvidenceHold) else "WORKER_EVIDENCE_UNREADABLE"
        print("WORKER_EVIDENCE_HOLD:" + reason, file=sys.stderr)
        return 1
    Path(args.output).write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
