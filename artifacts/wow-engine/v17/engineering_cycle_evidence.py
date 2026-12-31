"""Count productive unattended engineering cycles from recorded evidence.

#1021 asks for "two consecutive unattended cycles with unresolved work advancing
automatically". One cycle is one automatic run with a row in the append-only
attempt ledger. It is productive only when that row is:

* ``PR_CREATED``         - a repair cycle: a worker delivered a PR;
* ``FIXED_AND_VERIFIED`` - a verification cycle: a merged repair was proven in
  production and its incident closed.

The Package I contract defines a cycle by its delivered PR, so only repair
cycles count toward the target. Verification cycles are reported beside them:
they neither count nor break the streak. Every other row (policy hold, failure,
not repairable) breaks it. While it works, a run also writes interim rows with
role ``conductor``; its delivery row replaces them. A run with interim rows only
has no recorded delivery and breaks the streak until the recorder adds it. A run
that did nothing writes no row and counts for nothing. A person starting the run
makes it attended, so it is left out. This reports evidence; it accepts nothing.
"""
from __future__ import annotations

import json
import os
import re
import sys
from typing import Any, Callable

from v17 import engineering_receipts as ledger
from v17.engineering_incident_verification import REPO, _gh

TARGET = 2
AUTOMATIC_ACTOR = "github-actions[bot]"
PRODUCTIVE = {"PR_CREATED": "REPAIR", "FIXED_AND_VERIFIED": "VERIFICATION"}
INTERIM_ROLE = "conductor"
_RUN = re.compile(r"github-actions:([1-9][0-9]*):([1-9][0-9]*):(anthropic|verifier:[1-9][0-9]*)\Z")


def unattended(run: dict[str, Any]) -> bool:
    # GitHub names the owner as the actor of scheduled runs, so a person shows up
    # there only as a later attempt.
    return ((run.get("event") == "schedule" and run.get("run_attempt") == 1)
            or (run.get("event") == "workflow_dispatch"
                and (run.get("actor") or {}).get("login") == AUTOMATIC_ACTOR
                and (run.get("triggering_actor") or {}).get("login") == AUTOMATIC_ACTOR))


def summarize(rows: list[dict[str, Any]], read_run: Callable[[str, str], dict[str, Any]]) -> dict[str, Any]:
    cycles = []
    delivered = {row.get("worker_run_id") for row in rows if row.get("role") != INTERIM_ROLE}
    pending: set[str] = set()
    matched = []
    for row in rows:
        if row.get("role") == INTERIM_ROLE:
            if row["worker_run_id"] in delivered | pending:
                continue
            pending.add(row["worker_run_id"])
        matched.append((_RUN.fullmatch(str(row.get("worker_run_id"))), row))
    # Order by run: the recorder can store a later run before an earlier one.
    for match, row in sorted((m for m in matched if m[0]), key=lambda m: int(m[0].group(1))):
        if not unattended(read_run(match.group(1), match.group(2))):
            continue
        cycles.append({"incident": row["incident_id"], "run": int(match.group(1)),
                       "recorded_at": row["recorded_at"], "disposition": row["disposition"],
                       "blocker": row.get("typed_blocker"), "pr": row.get("pr_number"),
                       "productive": PRODUCTIVE.get(row["disposition"])})
    streak = 0
    for cycle in reversed(cycles):
        if not cycle["productive"]:
            break
        streak += cycle["productive"] == "REPAIR"
    return {"unattended_cycles": len(cycles),
            "repair_cycles": sum(c["productive"] == "REPAIR" for c in cycles),
            "verification_cycles": sum(c["productive"] == "VERIFICATION" for c in cycles),
            "consecutive_repair_cycles": streak, "target": TARGET,
            "evidence_target_met": streak >= TARGET, "recent": cycles[-10:],
            "acceptance": "OWNER_DECISION", "can_execute": False}


def main() -> int:
    url = os.getenv("SUPABASE_URL", "")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_SERVICE_KEY", "")
    try:
        rows = ledger._call(ledger._request(
            ledger._endpoint(url) + "?select=*&worker_run_id=like.github-actions:*"
            "&order=recorded_at.desc&limit=100", key, method="GET"), 10)
        if not isinstance(rows, list):
            raise ledger.ReceiptError("RECEIPT_RESPONSE_MALFORMED")
        report = summarize(rows, lambda run, attempt: _gh(
            f"repos/{REPO}/actions/runs/{run}/attempts/{attempt}"))
    except Exception as exc:  # upstream text may carry URLs; log only the type
        print(f"::error::ENGINEERING_CYCLE_EVIDENCE_HELD:{type(exc).__name__.upper()}", file=sys.stderr)
        return 1
    print("WOW_ENGINEERING_CYCLE_EVIDENCE " + json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
