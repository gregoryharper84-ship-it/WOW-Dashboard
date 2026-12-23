"""Copy one finished Claude worker's delivery receipt into the attempt ledger.

The worker already publishes its own typed outcome as an append-only issue
comment (`WOW_REPAIR_DELIVERY_RECEIPT`). Only AMRT-owned incidents reached
`wow_engineering_attempt_receipts`, so every other attempt left the ledger
silent (#1021). This runs in its own agent-free workflow after the worker ends
and appends that same outcome through the existing verified writer. The worker
dispatches the recorder just before its run ends, so the recorder waits briefly
for that worker run to become completed before reading its receipt.

Evidence only: it never infers an outcome, approves QA or release, or closes an
incident. A run without a repair attempt is a no-op; a missing, duplicate or
malformed receipt is a typed failure. can_execute=false.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Callable
from urllib.parse import quote

from v17 import engineering_receipts as ledger

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
WORKFLOW_PATH = ".github/workflows/wow-v17-claude-engineering-worker.yml"
JOB_NAME = "WOW V17 Claude fallback engineering team"
RECEIPT_STEP = "Append incident delivery receipt"
RECEIPT_AUTHOR = "github-actions[bot]"
MAX_PAGES = 10
WAIT_FOR_COMPLETION_SECONDS = 60
CAN_EXECUTE = False
_IN_PROGRESS_STATUSES = frozenset({
    "queued", "pending", "waiting", "requested", "in_progress",
})
_LINE = re.compile(r"^- ([a-z_]+): (.+)$", re.MULTILINE)
_CODE = re.compile(r"^[A-Z][A-Z0-9_]{2,79}(?::[A-Za-z_]{1,20})?$")
_TITLE_INCIDENT = re.compile(r"\bincident=([1-9][0-9]*)$")

Read = Callable[[str], Any]


class DeliveryError(Exception):
    """Typed failure whose text is safe to log."""


def _must(condition: bool, code: str) -> None:
    if not condition:
        raise DeliveryError(code)


def find_receipt(read: Read, run_id: int, *, wait_seconds: int = 0,
                 sleep: Callable[[float], None] | None = None,
                 clock: Callable[[], float] | None = None) -> tuple[str, int] | None:
    """Return (comment body, attempt), or None when no repair was attempted."""
    sleep = time.sleep if sleep is None else sleep
    clock = time.monotonic if clock is None else clock
    deadline = clock() + wait_seconds
    while True:
        run = read(f"repos/{REPO}/actions/runs/{run_id}")
        _must(isinstance(run, dict) and run.get("id") == run_id
              and run.get("path") == WORKFLOW_PATH
              and run.get("event") == "workflow_dispatch"
              and run.get("head_branch") == "main", "DELIVERY_RUN_IDENTITY_INVALID")
        if run.get("status") == "completed":
            break
        _must(run.get("status") in _IN_PROGRESS_STATUSES and wait_seconds > 0
              and clock() < deadline, "DELIVERY_RUN_NOT_COMPLETED")
        sleep(min(1.0, max(0.0, deadline - clock())))
    attempt = run.get("run_attempt")
    _must(type(attempt) is int and attempt > 0, "DELIVERY_RUN_ATTEMPT_INVALID")

    payload = read(f"repos/{REPO}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    _must(isinstance(jobs, list) and len(jobs) == 1 and jobs[0].get("name") == JOB_NAME,
          "DELIVERY_JOB_EVIDENCE_INVALID")
    outcomes = [s.get("conclusion") for s in jobs[0].get("steps") or []
                if s.get("name") == RECEIPT_STEP]
    if outcomes == ["skipped"]:
        return None
    # An absent step means the job died before reporting; that is not a no-op.
    _must(outcomes == ["success"], "DELIVERY_RECEIPT_STEP_NOT_SUCCESSFUL")

    title = _TITLE_INCIDENT.search(str(run.get("display_title") or ""))
    scope = f"issues/{title.group(1)}/comments" if title else "issues/comments"
    marker = f"<!-- WOW_REPAIR_DELIVERY_RECEIPT:run={run_id}:attempt={attempt} -->"
    found: list[str] = []
    for page in range(1, MAX_PAGES + 1):
        rows = read(f"repos/{REPO}/{scope}?since={quote(str(run.get('created_at')), safe='')}"
                    f"&per_page=100&page={page}")
        _must(isinstance(rows, list), "DELIVERY_COMMENTS_INVALID")
        found += [r["body"] for r in rows
                  if (r.get("user") or {}).get("login") == RECEIPT_AUTHOR
                  and str(r.get("body") or "").startswith(marker)]
        if len(rows) < 100:
            break
    else:
        raise DeliveryError("DELIVERY_COMMENTS_NOT_EXHAUSTIVE")
    _must(len(found) == 1, "DELIVERY_RECEIPT_MISSING_OR_DUPLICATE")
    return found[0], attempt


def to_ledger_row(body: str, *, run_id: int, attempt: int) -> dict[str, Any]:
    """Translate the worker's receipt; reject anything it did not state."""
    pairs = _LINE.findall(body)
    fields = dict(pairs)
    _must(len(fields) == len(pairs), "DELIVERY_RECEIPT_FIELD_DUPLICATE")
    worker = f"github-actions:{run_id}:{attempt}:anthropic"
    _must(fields.get("workflow_run_id") == str(run_id)
          and fields.get("run_attempt") == str(attempt)
          and fields.get("worker_id") == worker, "DELIVERY_RECEIPT_RUN_MISMATCH")
    _must(fields.get("can_execute") == "false"
          and fields.get("independent_qa_approval") == "false"
          and fields.get("merge_or_deploy_authorized") == "false"
          and fields.get("terminal_authority") == "V17_TERMINAL_REDUCER",
          "DELIVERY_RECEIPT_GOVERNANCE_INVALID")
    incident = re.fullmatch(r"#([1-9][0-9]*)", fields.get("incident", ""))
    _must(incident is not None, "DELIVERY_RECEIPT_INCIDENT_INVALID")
    native, code = fields.get("disposition"), fields.get("delivery_code", "")
    row: dict[str, Any] = {
        "incident_id": incident.group(1),
        "provider": "claude",
        "role": "implementer",
        "worker_run_id": worker,
        "lease_id": fields.get("lease_group"),
        "next_action": fields.get("next_authorized_action"),
        "revisit_trigger": fields.get("revisit_trigger"),
        "tests": [{
            "source": "WOW_REPAIR_DELIVERY_RECEIPT",
            "delivery": fields.get("delivery"),
            "delivery_code": code,
            "native_disposition": native,
            "risk_class": fields.get("risk_class"),
            "can_execute": False,
        }],
    }
    if (fields.get("lease_epoch") or "").isdigit():
        row["lease_epoch"] = int(fields["lease_epoch"])
    if fields.get("implementation_head_sha") != "NONE":
        row["head_sha"] = fields.get("implementation_head_sha")
    if native == "PR_CREATED":
        _must(code == "NONE" and fields.get("pull_request", "").isdigit(),
              "DELIVERY_RECEIPT_PR_INVALID")
        row.update(disposition="PR_CREATED", pr_number=int(fields["pull_request"]))
    elif native in ("UNRESOLVED_TYPED_FAILURE", "BLOCKED_WITH_EXACT_REASON"):
        # The ledger has no UNRESOLVED value. The exact code is the blocker and
        # the worker's own disposition is kept in `tests`.
        _must(bool(_CODE.fullmatch(code)) and code != "NONE", "DELIVERY_RECEIPT_CODE_INVALID")
        row.update(disposition="BLOCKED_WITH_EXACT_REASON", typed_blocker=code,
                   blocker_owner=fields.get("accountable_owner"))
    else:
        raise DeliveryError("DELIVERY_RECEIPT_DISPOSITION_UNKNOWN")
    return ledger.build_receipt(**row)


def already_recorded(url: str, key: str, row: dict[str, Any]) -> bool:
    """True only for an identical stored receipt; anything else is a conflict."""
    endpoint = (ledger._endpoint(url) + "?select=*&role=eq.implementer&worker_run_id=eq."
                + quote(row["worker_run_id"], safe=""))
    rows = ledger._call(ledger._request(endpoint, key, method="GET"), 10)
    _must(isinstance(rows, list) and all(isinstance(r, dict) for r in rows),
          "DELIVERY_LEDGER_READ_INVALID")
    if not rows:
        return False
    # Compare every field, so a value only the stored row has also conflicts.
    _must(len(rows) == 1 and rows[0].get("can_execute") is False
          and all(rows[0].get(name) == row.get(name) for name in ledger.FIELDS),
          "DELIVERY_LEDGER_CONFLICTING_RECEIPT")
    return True


def record_run(read: Read, run_id: int, url: str, key: str, *,
               wait_seconds: int = 0) -> str:
    receipt = find_receipt(read, run_id, wait_seconds=wait_seconds)
    if receipt is None:
        return "NO_REPAIR_ATTEMPT"
    row = to_ledger_row(receipt[0], run_id=run_id, attempt=receipt[1])
    _must(bool(url) and bool(key), "DELIVERY_LEDGER_CREDENTIAL_UNAVAILABLE")
    if already_recorded(url, key, row):
        return "ALREADY_RECORDED"
    stored = ledger.record_receipt(url, key, row)
    return (f"PERSISTED_AND_VERIFIED:incident={stored['incident_id']}"
            f":disposition={stored['disposition']}:receipt={stored['receipt_id']}")


def _gh(path: str) -> Any:
    return json.loads(subprocess.run(
        ["gh", "api", path], check=True, capture_output=True, text=True, timeout=30).stdout)


def main() -> int:
    try:
        run_id = os.getenv("WORKER_RUN_ID", "")
        _must(bool(re.fullmatch(r"[1-9][0-9]{0,19}", run_id)), "DELIVERY_RUN_ID_INVALID")
        result = record_run(
            _gh, int(run_id), os.getenv("SUPABASE_URL", ""),
            os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_SERVICE_KEY", ""),
            wait_seconds=WAIT_FOR_COMPLETION_SECONDS)
    except (DeliveryError, ledger.ReceiptError) as exc:
        print(f"::error::ENGINEERING_DELIVERY_LEDGER_HELD:{exc}")
        return 1
    except Exception as exc:  # upstream text may carry URLs; log only the type
        print(f"::error::ENGINEERING_DELIVERY_LEDGER_HELD:{type(exc).__name__.upper()}")
        return 1
    print("ENGINEERING_DELIVERY_LEDGER:" + result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
