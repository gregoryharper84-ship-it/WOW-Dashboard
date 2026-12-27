"""Verify incidents whose repair is already merged, without a coding worker.

The dispatch manifest marks such an incident ``work_type: VERIFY`` and names the
merged repair PRs and the production checks that prove it. This reads finished
GitHub runs (and Render failure events where required) and reduces them:

* ``PASSED``  - every named check printed its passing receipt in N consecutive production runs.
* ``FAILED``  - a named check did not, or the web service failed, in that window.
* ``PENDING`` - not enough evidence yet. Nothing is written.

An incident is closed only when it PASSED, the last repair PR has an Independent
QA App PASS at its own head, and no hold label is present. Otherwise the result
is posted once and the incident stays open. No model runs here, nothing is
merged or deployed, and can_execute=false.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable

from v17 import engineering_receipts as ledger
from v17.engineering_delivery_pipeline import INDEPENDENT_QA_CHECK, QA_APP_ID
from v17.engineering_dispatch_queue import AUTOMATION_HOLD_LABELS, _validate_manifest
from v17.lean_production_readback import SERVICES, _get_json

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
MANIFEST = Path(__file__).with_name("engineering_dispatch_manifest.json")
AUTHOR = "github-actions[bot]"
MARKER = "<!-- WOW_INCIDENT_VERIFICATION:"
MAX_RUNS = 60
MAX_AGE = dt.timedelta(hours=24)
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"

Read = Callable[[str], Any]


class VerificationError(Exception):
    """Typed failure whose text is safe to log."""


def _must(condition: bool, code: str) -> None:
    if not condition:
        raise VerificationError(code)


def _time(value: Any) -> dt.datetime:
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise VerificationError("TIMESTAMP_INVALID") from None


def judge_run(jobs: list[dict[str, Any]], checks: list[dict[str, str]],
              read_log: Callable[[int], str]) -> list[str] | None:
    """Names of the checks this run did not prove; None when they did not all run.

    A green job is not proof: the canary jobs stay green when the canary inside
    them fails (#1152). Each check must print its own passing receipt.
    """
    pairs = []
    for check in checks:
        matched = [job for job in jobs if check["job"] in str(job.get("name"))]
        if not matched or any(job.get("conclusion") in (None, "skipped", "cancelled") for job in matched):
            return None
        pairs += [(check, job) for job in matched]
    failed = set()
    for check, job in pairs:
        # Lines in this colour are the job's own script, which names the receipt too.
        output = "\n".join(line for line in (read_log(job["id"]).splitlines()
                                             if job["conclusion"] == "success" else [])
                           if "\x1b[36;1m" not in line)
        if not re.search(check["proof"], output):
            failed.add(check["job"])
    return sorted(failed)


def assess(entry: dict[str, Any], *, read: Read, read_log: Callable[[int], str], web_failures: Callable[[int], int],
           now: dt.datetime) -> dict[str, Any]:
    spec = entry["verification"]
    needed = spec["min_consecutive_passes"]
    _must(type(needed) is int and needed > 0 and spec["checks"] and spec["repair_prs"],
          "VERIFICATION_CONTRACT_INVALID")
    repairs = [read(f"repos/{REPO}/pulls/{number}") for number in spec["repair_prs"]]
    _must(all(pr.get("merged_at") for pr in repairs), "REPAIR_PR_NOT_MERGED")
    merged = max(_time(pr["merged_at"]) for pr in repairs)
    result: dict[str, Any] = {"incident": entry["issue_number"], "needed": needed,
                              "repair_prs": spec["repair_prs"], "passes": [],
                              "failed_run": None, "failed_checks": [], "deployed_sha": None}
    rows = read(f"repos/{REPO}/actions/workflows/{spec['workflow']}/runs"
                f"?branch=main&status=completed&per_page={MAX_RUNS}")["workflow_runs"]
    for run in sorted(rows, key=lambda r: r["id"], reverse=True):
        created = _time(run["created_at"])
        if created <= merged or len(result["passes"]) >= needed:
            break
        jobs = read(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100")
        _must(jobs["total_count"] == len(jobs["jobs"]), "RUN_JOBS_INCOMPLETE")
        outcome = judge_run(jobs["jobs"], spec["checks"], read_log)
        if outcome is None:
            continue
        if not result["passes"] and now - created > MAX_AGE:
            break
        if outcome:
            result.update(failed_run=run["id"], failed_checks=outcome)
            break
        result["passes"].append(run["id"])
        result["deployed_sha"] = result["deployed_sha"] or run["head_sha"]
    if result["failed_run"]:
        return {**result, "verdict": "FAILED", "reason": "PRODUCTION_CHECK_FAILED"}
    if len(result["passes"]) < needed:
        return {**result, "verdict": "PENDING", "reason": "PASSES_INSUFFICIENT"}
    if "max_web_failures" in spec:
        result["web_failures"] = web_failures(spec["web_failure_window_hours"])
        if result["web_failures"] > spec["max_web_failures"]:
            return {**result, "verdict": "FAILED", "reason": "WEB_SERVICE_FAILED"}
    return {**result, "verdict": "PASSED", "reason": "PRODUCTION_EVIDENCE_COMPLETE",
            "qa_pass": _qa_pass(read, repairs[-1]["head"]["sha"])}


def _qa_pass(read: Read, sha: str) -> bool:
    """The Independent QA App's own newest result at the repair's exact head."""
    rows = read(f"repos/{REPO}/commits/{sha}/check-runs?filter=latest&per_page=100"
                f"&check_name={INDEPENDENT_QA_CHECK.replace(' ', '%20')}")["check_runs"]
    rows = [r for r in rows if (r.get("app") or {}).get("id") == QA_APP_ID]
    return bool(rows) and max(rows, key=lambda r: r["id"]).get("conclusion") == "success"


def web_failures(hours: int, *, get: Callable[..., Any] = _get_json) -> int:
    key = os.environ.get("RENDER_API_KEY") or ""
    _must(bool(key), "RENDER_CREDENTIAL_UNAVAILABLE")
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = get(f"https://api.render.com/v1/services/{SERVICES['web']}/events"
               f"?type=server_failed&startTime={since}&limit=100",
               {"Authorization": f"Bearer {key}", "Accept": "application/json"})
    _must(isinstance(rows, list), "RENDER_EVENTS_INVALID")
    events = [r.get("event", r) for r in rows if isinstance(r, dict)]
    _must(len(events) == len(rows) and all(e.get("type") == "server_failed" for e in events),
          "RENDER_EVENTS_INVALID")
    return len(events)


def receipt(result: dict[str, Any], *, closes: bool, holds: list[str], run: str,
            trigger: str) -> tuple[str, str]:
    """(marker, body). The marker ignores run ids, so one lasting failure is one comment."""
    outcome = [result["verdict"], result["reason"], closes, holds, result["failed_checks"]]
    key = hashlib.sha256(json.dumps(outcome).encode()).hexdigest()[:16]
    marker = f"{MARKER}{result['incident']}:{key} -->"
    if closes:
        action = "Closing: production evidence and Independent QA are both present."
    elif result["verdict"] == "FAILED":
        action = "Stays open. File or link the specific failing defect; no coding worker is started for this incident."
    elif holds:
        action = f"Stays open: hold label {', '.join(holds)}."
    else:
        action = "Stays open: the repair PR has no Independent QA PASS at its head. Owner closes."
    lines = [marker, "### WOW V17 incident verification receipt",
             f"- incident: #{result['incident']}",
             f"- verdict: {result['verdict']} ({result['reason']})",
             "- merged repairs: " + ", ".join(f"#{n}" for n in result["repair_prs"]),
             f"- consecutive production passes: {len(result['passes'])} of {result['needed']} needed"
             + (f" (runs {result['passes'][-1]} to {result['passes'][0]})" if result["passes"] else ""),
             f"- failed run: {result['failed_run'] or 'none'}",
             f"- checks without a passing receipt: {'; '.join(result['failed_checks']) or 'none'}",
             f"- web service failures in window: {result.get('web_failures', 'not checked')}",
             f"- deployed_sha: {result['deployed_sha']}",
             f"- independent_qa_at_repair_head: {'PASS' if result.get('qa_pass') else 'NOT_FOUND'}",
             f"- verifier_run: {run}", f"- trigger: {trigger}", f"- next: {action}",
             "- can_execute: false", f"- terminal_authority: {TERMINAL_AUTHORITY}"]
    return marker, "\n".join(lines)


def ledger_row(result: dict[str, Any], *, run: str, attempt: str, trigger: str) -> dict[str, Any]:
    return ledger.build_receipt(
        incident_id=str(result["incident"]), provider="automation", role="conductor",
        worker_run_id=f"github-actions:{run}:{attempt}:verifier:{result['incident']}",
        pr_number=result["repair_prs"][-1], deployed_sha=result["deployed_sha"],
        qa_decision="PASS", disposition="FIXED_AND_VERIFIED",
        tests=[{"source": "WOW_INCIDENT_VERIFICATION", "trigger": trigger,
                "passes": result["passes"], "web_failures": result.get("web_failures"),
                "can_execute": False}])


def process(entry: dict[str, Any], *, read: Read, read_log: Callable[[int], str], write: Callable[[str, str, dict], Any],
            store: Callable[[dict[str, Any]], Any], failures: Callable[[int], int],
            now: dt.datetime, run: str, attempt: str, trigger: str) -> dict[str, Any]:
    number = entry["issue_number"]
    issue = read(f"repos/{REPO}/issues/{number}")
    if issue.get("state") != "open":
        return {"incident": number, "verdict": "ALREADY_CLOSED"}
    result = assess(entry, read=read, read_log=read_log, web_failures=failures, now=now)
    if result["verdict"] == "PENDING":
        return result
    holds = sorted({str(l.get("name")).lower() for l in issue.get("labels") or []}
                   & AUTOMATION_HOLD_LABELS)
    closes = result["verdict"] == "PASSED" and result["qa_pass"] and not holds
    marker, body = receipt(result, closes=closes, holds=holds, run=run, trigger=trigger)
    seen = False
    for page in range(1, 11):
        rows = read(f"repos/{REPO}/issues/{number}/comments?per_page=100&page={page}")
        seen = seen or any((r.get("user") or {}).get("login") == AUTHOR
                           and str(r.get("body") or "").startswith(marker) for r in rows)
        if len(rows) < 100:
            break
    else:
        raise VerificationError("COMMENTS_NOT_EXHAUSTIVE")
    # The ledger comes first: an incident never closes without its durable row.
    # A repeat after a partial failure writes a new row for its own run.
    if closes:
        store(ledger_row(result, run=run, attempt=attempt, trigger=trigger))
    if not seen:
        write("POST", f"repos/{REPO}/issues/{number}/comments", {"body": body})
    if closes:
        write("PATCH", f"repos/{REPO}/issues/{number}",
              {"state": "closed", "state_reason": "completed"})
    return {**result, "closed": closes}


def _call(what: str, args: list[str], **kwargs: Any) -> str:
    """Run gh; a failure names the endpoint and HTTP status, never the response text."""
    done = subprocess.run(["gh", "api", *args], capture_output=True, text=True,
                          errors="replace", timeout=60, **kwargs)
    if done.returncode:
        status = re.search(r"HTTP (\d{3})", done.stderr)
        endpoint = what.split("?")[0].removeprefix(f"repos/{REPO}/")
        raise VerificationError(f"GITHUB_CALL_FAILED:{endpoint}:{status.group(1) if status else 'NO_STATUS'}")
    return done.stdout


def _gh_text(path: str) -> str:
    return _call(path, [path])


def _gh(path: str) -> Any:
    return json.loads(_gh_text(path))


def _gh_log(job_id: int) -> str:
    # Job logs carry colour codes, which gh 2.107 refuses to print without this flag.
    path = f"repos/{REPO}/actions/jobs/{job_id}/logs"
    return _call(path, [path, "--allow-escape-sequences"])


def _gh_write(method: str, path: str, payload: dict) -> Any:
    _call(path, ["-X", method, path, "--input", "-"], input=json.dumps(payload))


def dry_run(manifest: dict[str, Any], *, read: Read, read_log: Callable[[int], str],
            now: dt.datetime) -> int:
    """Print what the evidence says. No write, no ledger, no Render credential."""
    failed = False
    for entry in manifest["restoration"] + manifest["acceleration"]:
        if entry.get("work_type") != "VERIFY":
            continue
        try:
            outcome = assess(entry, read=read, read_log=read_log, web_failures=lambda hours: 0, now=now)
        except VerificationError as exc:
            outcome, failed = {"incident": entry["issue_number"], "verdict": f"HELD:{exc}"}, True
        print("WOW_INCIDENT_VERIFICATION_DRY_RUN " + json.dumps(outcome, sort_keys=True))
    return 1 if failed else 0


def main() -> int:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    _validate_manifest(manifest)
    if sys.argv[1:] == ["--dry-run"]:
        return dry_run(manifest, read=_gh, read_log=_gh_log, now=dt.datetime.now(dt.timezone.utc))
    url = os.getenv("SUPABASE_URL", "")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_SERVICE_KEY", "")
    run, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
    _must(bool(re.fullmatch(r"[1-9][0-9]*", run)), "RUN_IDENTITY_INVALID")
    failed = False
    for entry in manifest["restoration"] + manifest["acceleration"]:
        if entry.get("work_type") != "VERIFY":
            continue
        try:
            outcome = process(entry, read=_gh, read_log=_gh_log, write=_gh_write,
                              store=lambda row: ledger.record_receipt(url, key, row),
                              failures=web_failures, now=dt.datetime.now(dt.timezone.utc),
                              run=run, attempt=attempt, trigger=os.environ["GITHUB_EVENT_NAME"])
        except (VerificationError, ledger.ReceiptError) as exc:
            outcome, failed = {"incident": entry["issue_number"], "verdict": f"HELD:{exc}"}, True
        except Exception as exc:  # upstream text may carry URLs; log only the type
            outcome, failed = {"incident": entry["issue_number"],
                               "verdict": f"HELD:{type(exc).__name__.upper()}"}, True
        print("WOW_INCIDENT_VERIFICATION " + json.dumps(outcome, sort_keys=True))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
