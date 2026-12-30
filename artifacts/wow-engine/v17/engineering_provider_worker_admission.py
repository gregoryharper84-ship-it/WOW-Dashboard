"""Post-single-writer-mutex provider breaker for queued engineering workers.

Read-only authenticated GitHub evidence. No provider/network invocation and no
branch writes or probability/trading authority. A stale dispatcher decision
must never permit a new provider attempt after the preceding worker failed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
from typing import Any, Callable

try:
    from .engineering_provider_failover import classify_provider_failure
except ImportError:
    from engineering_provider_failover import classify_provider_failure

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
OWNER = REPO.split("/", 1)[0]
# Standing incident-scoped refusals are recorded on the incident with this
# label; only the owner removing it after the refusal resolves the hold.
RESOLUTION_LABEL = "needs-owner"
WORKFLOWS = {
    "openai": ("wow-v17-chatgpt-engineering-worker.yml",
               "WOW V17 ChatGPT engineering team"),
    "anthropic": ("wow-v17-claude-engineering-worker.yml",
                  "WOW V17 Claude fallback engineering team"),
}
AGENT_STEP = "Engineering Lead agent"
# Each provider's own authentication step; everything after it is shared.
AUTH_STEPS = {
    "openai": "Verify OpenAI authentication",
    "anthropic": "Verify Anthropic authentication",
}
# Native Actions outcomes must agree with dispatcher admission.
DELIVERY_ONLY_STEPS = (
    (AUTH_STEPS["anthropic"], "success"),
    ("Engineering Lead agent", "success"),
    ("Research / Root-Cause Triage agent", "success"),
    ("Normalize Triage packet", "success"),
    ("Specialist diagnostic subagent", "success"),
    ("Normalize specialist packet", "success"),
    ("Implementation agent", "skipped"),
    ("Enforce mutation safety gate", "skipped"),
    ("Enforce actionable repair delivery", "failure"),
)
# Typed delivery refusals that are scoped to the incident they name (#1021).
# Each is evidence about that task, never about the provider, so it keeps
# holding its own incident (same incident and A -> B -> A) while unrelated
# eligible incidents continue through the normal admission checks. The value
# is the only disposition accepted for that code; anything else fails closed.
INCIDENT_SCOPED_REFUSALS = {
    "ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE": "UNRESOLVED_TYPED_FAILURE",
    "ACTIONABLE_REPAIR_POLICY_BOUNDARY": "BLOCKED_WITH_EXACT_REASON",
}
_EMITTED_DELIVERY_CODE = re.compile(r"##\[error\](ACTIONABLE_REPAIR_[A-Z_]+):")
_READ_MAX_BYTES = 1048576
# A failed-step log is larger than an API page but is still classified whole:
# dropping lines first could change which typed signal the classifier sees.
_FAILURE_LOG_MAX_BYTES = 8 * 1024 * 1024


def logical_worker_job(rows: Any, job_name: str) -> dict[str, Any] | None:
    """One worker run as one job, or None when the job evidence is incomplete.

    A worker runs its agents between a trusted admission job and a trusted
    delivery job. Readers of run evidence keep one set of rules: the three jobs
    are joined in execution order, and older single-job runs pass through.
    """
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        return None
    if len(rows) == 1:
        return rows[0]
    by_name = {r.get("name"): r for r in rows}
    order = (job_name + " admission", job_name, job_name + " delivery")
    if (len(rows) != 3 or set(by_name) != set(order)
            or len({r.get("run_id") for r in rows}) != 1
            or any(r.get("status") != "completed" or not isinstance(r.get("steps"), list)
                   for r in rows)):
        return None
    agents = by_name[job_name]
    steps = {r["name"]: r["steps"] for r in rows}
    if agents.get("conclusion") == "skipped" and not agents["steps"]:
        # GitHub lists no steps for a job that never started.
        auth = AUTH_STEPS["openai" if job_name == WORKFLOWS["openai"][1] else "anthropic"]
        steps[job_name] = [{"name": name, "status": "completed", "conclusion": "skipped"}
                           for name in (auth, AGENT_STEP)]
    outcomes = [by_name[name].get("conclusion") for name in order]
    bad = [c for index, c in enumerate(outcomes)
           if c != "success" and not (index == 1 and c == "skipped")]
    return {"name": job_name, "run_id": agents.get("run_id"), "status": "completed",
            "conclusion": ("failure" if "failure" in bad else bad[0]) if bad else "success",
            "completed_at": by_name[order[2]].get("completed_at"),
            "steps": [s for name in order for s in steps[name]]}


def _failure_log_command(ident: int, number: int, job: dict[str, Any]) -> list[str]:
    command = ["gh", "run", "view", str(ident), "--repo", REPO,
               "--attempt", str(number), "--log-failed"]
    job_id = job.get("id")
    if type(job_id) is int and job_id > 0:
        command.extend(["--job", str(job_id)])
    return command


def _failure_log_context(command: list[str]) -> dict[str, int | None]:
    context: dict[str, int | None] = {"run_id": None, "attempt": None, "job_id": None}
    if command[:3] != ["gh", "run", "view"] or len(command) < 4:
        return context
    if command[3].isdecimal() and int(command[3]) > 0:
        context["run_id"] = int(command[3])
    for index, arg in enumerate(command[:-1]):
        value = command[index + 1]
        if not value.isdecimal() or int(value) <= 0:
            continue
        if arg == "--attempt" and int(value) <= 10:
            context["attempt"] = int(value)
        elif arg == "--job":
            context["job_id"] = int(value)
    return context


def _delivery_only_steps(provider: str) -> tuple[tuple[str, str], ...]:
    return ((AUTH_STEPS[provider], "success"), *DELIVERY_ONLY_STEPS[1:])


def _delivery_only_profile(job: dict[str, Any], provider: str) -> bool:
    """Native step outcomes of a task-only refusal: no implementation ran."""
    if provider not in AUTH_STEPS or job.get("conclusion") != "failure":
        return False
    steps = job.get("steps")
    if not isinstance(steps, list) or any(not isinstance(s, dict) for s in steps):
        return False
    if [s.get("name") for s in steps if s.get("conclusion") == "failure"] != [
        "Enforce actionable repair delivery"
    ]:
        return False
    if any(
        len([s for s in steps if s.get("name") == name and s.get("status") == "completed"
             and s.get("conclusion") == conclusion]) != 1
        for name, conclusion in _delivery_only_steps(provider)
    ):
        return False
    return True


def _scoped_refusal(job: dict[str, Any], log: str, provider: str) -> tuple[str, str] | None:
    """(code, incident) of a verified incident-scoped refusal, else None."""
    if not _delivery_only_profile(job, provider):
        return None
    finding = classify_provider_failure(provider, log)
    if (INCIDENT_SCOPED_REFUSALS.get(finding.code) != finding.disposition
            or finding.provider_signal is not None):
        return None
    # GitHub-emitted errors only; echoed workflow source is not proof. Exactly
    # one typed delivery code, emitted once, must name a valid incident.
    if set(_EMITTED_DELIVERY_CODE.findall(log)) != {finding.code}:
        return None
    originals = re.findall(
        rf"##\[error\]{re.escape(finding.code)}:\s*incident=([1-9][0-9]*);",
        log,
    )
    return (finding.code, originals[0]) if len(originals) == 1 else None


def _typed_non_provider_task_failure(job: dict[str, Any], log: str,
                                     provider: str) -> tuple[str, str] | None:
    """(code, incident) when complete evidence proves the provider worked and
    the run failed in a typed task/plumbing gate, without a provider signal.

    These failures are not provider-capacity evidence. They are never accepted
    as owner holds (the scoped pair above stays strict), and any missing,
    ambiguous or provider-bearing evidence still fails closed to review hold.
    """
    if provider not in AUTH_STEPS or job.get("conclusion") != "failure":
        return None
    steps = job.get("steps")
    if not isinstance(steps, list) or any(not isinstance(s, dict) for s in steps):
        return None

    def unique(name: str, conclusion: str) -> bool:
        rows = [s for s in steps if s.get("name") == name]
        return (len(rows) == 1 and rows[0].get("status") == "completed"
                and rows[0].get("conclusion") == conclusion)

    if not unique(AUTH_STEPS[provider], "success") or not unique(AGENT_STEP, "success"):
        return None
    if not any(s.get("conclusion") == "failure" for s in steps):
        return None
    finding = classify_provider_failure(provider, log)
    code = finding.code
    if (finding.disposition != "UNRESOLVED_TYPED_FAILURE"
            or finding.provider_signal is not None
            or not isinstance(code, str)
            or not re.fullmatch(r"ACTIONABLE_REPAIR_[A-Z_]+", code)
            or code in INCIDENT_SCOPED_REFUSALS):
        return None
    if set(_EMITTED_DELIVERY_CODE.findall(log)) != {code}:
        return None
    originals = re.findall(
        rf"##\[error\]{re.escape(code)}:\s*incident=([1-9][0-9]*);",
        log,
    )
    return (code, originals[0]) if len(originals) == 1 else None


def _verified_different_incident_delivery(job: dict[str, Any], log: str,
                                          target_incident: str,
                                          provider: str = "anthropic") -> bool:
    if not isinstance(target_incident, str) or not re.fullmatch(r"[1-9][0-9]*", target_incident):
        return False
    scoped = _scoped_refusal(job, log, provider)
    return scoped is not None and scoped[1] != target_incident


def _owner_resolved_after(read: Callable[[list[str]], str], incident: str,
                          refused_at: dt.datetime) -> bool:
    """True only if the repository owner removed `needs-owner` after the refusal.

    This is the authorized resolution of a standing incident-scoped refusal
    (#1021, owner 2026-12-14). Any unreadable or malformed evidence is False.
    """
    for page in range(1, 11):
        try:
            events = json.loads(read([
                "gh", "api",
                f"repos/{REPO}/issues/{incident}/events?per_page=100&page={page}",
            ]))
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False
        if not isinstance(events, list):
            return False
        for event in events:
            if not (isinstance(event, dict) and event.get("event") == "unlabeled"
                    and isinstance(event.get("label"), dict)
                    and str(event["label"].get("name", "")).lower() == RESOLUTION_LABEL
                    and isinstance(event.get("actor"), dict)
                    and event["actor"].get("login") == OWNER):
                continue
            try:
                stamp = dt.datetime.fromisoformat(str(event["created_at"]).replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            if stamp.tzinfo is not None and stamp > refused_at:
                return True
        if len(events) < 100:
            return False
    return False


def _older_same_incident_hold(job: dict[str, Any], ident: int, number: int, job_name: str,
                              provider: str, incident: str,
                              read: Callable[[list[str]], str]) -> str | None:
    """Hold code for an older attempt, or None when it cannot hold this incident.

    Only a verified incident-scoped refusal naming `incident` holds. Other
    workflow shapes, healthy runs and unrelated failures are not evidence
    about this incident or about the provider's current state.
    """
    if (job.get("name") != job_name or job.get("status") != "completed"
            or not isinstance(job.get("steps"), list)
            or not _delivery_only_profile(job, provider)):
        return None
    try:
        logs = read(_failure_log_command(ident, number, job))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "PROVIDER_WORKER_FAILURE_LOG_UNVERIFIED"
    scoped = _scoped_refusal(job, logs, provider)
    if scoped is None or scoped[1] != incident:
        return None
    lead = [s for s in job["steps"] if isinstance(s, dict) and s.get("name") == AGENT_STEP]
    stamp = (lead[0].get("completed_at") if len(lead) == 1 else None) or job.get("completed_at")
    try:
        refused_at = dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return "PROVIDER_WORKER_FAILURE_TIME_INVALID"
    if refused_at.tzinfo is None:
        return "PROVIDER_WORKER_FAILURE_TIME_INVALID"
    if _owner_resolved_after(read, incident, refused_at):
        return None
    return "PROVIDER_WORKER_FAILED_REVIEW_REQUIRED:" + scoped[0]


def admission(provider: str, run_id: int, read: Callable[[list[str]], str],
              *, run_attempt: int = 1, now: dt.datetime | None = None,
              target_incident: str = "", selected_incident: str | None = None) -> dict[str, Any]:
    def held(code: str) -> dict[str, Any]:
        return {"status": "HELD", "code": code, "can_execute": False,
                "terminal_authority": "V17_TERMINAL_REDUCER"}

    if (provider not in WORKFLOWS or type(run_id) is not int or run_id <= 0
            or type(run_attempt) is not int or not 1 <= run_attempt <= 10):
        return held("PROVIDER_WORKER_IDENTITY_INVALID")
    workflow, job_name = WORKFLOWS[provider]
    if target_incident and not re.fullmatch(r"[1-9][0-9]*", target_incident):
        return held("PROVIDER_WORKER_TARGET_INVALID")
    # Requested input binds the authenticated run title; the deterministic
    # dispatch output separately binds the actual task for AUTO. A missing or
    # contradictory selected task must not grant inference admission.
    effective_incident = target_incident
    if selected_incident is not None:
        if (not isinstance(selected_incident, str)
                or not re.fullmatch(r"[1-9][0-9]*", selected_incident)
                or (target_incident and selected_incident != target_incident)):
            return held("PROVIDER_WORKER_SELECTED_TARGET_INVALID")
        effective_incident = selected_incident
    clock = now or dt.datetime.now(dt.timezone.utc)
    if clock.tzinfo is None:
        return held("PROVIDER_WORKER_CLOCK_INVALID")
    seen: set[int] = set()
    expected_total: int | None = None
    count = 0
    current_seen = False
    # Admissions bound to an incident inspect the full bounded history, so an
    # older same-incident refusal is never skipped (A -> B -> A). Only the newest
    # provider-exercising attempt is provider evidence; once it has been
    # accepted (candidate_code set), older attempts can hold only the incident
    # they name (#1021, owner 2026-12-14).
    candidate_code: str | None = None
    # Bounded pagination, never infer first-use from a truncated run inventory.
    for page in range(1, 51):
        try:
            raw = json.loads(read([
                "gh", "api",
                f"repos/{REPO}/actions/workflows/{workflow}/runs?per_page=100&page={page}",
            ]))
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return held("PROVIDER_WORKER_INVENTORY_UNVERIFIED")
        if not isinstance(raw, dict) or type(raw.get("total_count")) is not int:
            return held("PROVIDER_WORKER_INVENTORY_UNVERIFIED")
        total, entries = raw["total_count"], raw.get("workflow_runs")
        if total < 0 or not isinstance(entries, list) or len(entries) != min(100, total-count):
            return held("PROVIDER_WORKER_INVENTORY_GAP_OR_DRIFT")
        if expected_total is None:
            expected_total = total
        if total != expected_total:
            return held("PROVIDER_WORKER_INVENTORY_GAP_OR_DRIFT")
        for run in entries:
            if not isinstance(run, dict) or type(run.get("id")) is not int:
                return held("PROVIDER_WORKER_RUN_INVALID")
            ident = run["id"]
            if ident in seen:
                return held("PROVIDER_WORKER_RUN_DUPLICATED")
            seen.add(ident)
            is_self = ident == run_id
            if is_self:
                current_seen = True
                if (run.get("status") not in ("queued", "pending", "in_progress")
                        or run.get("run_attempt") != run_attempt
                        or (provider == "anthropic" and target_incident and not re.search(
                            rf"\bincident={re.escape(target_incident)}(?:\s|$)",
                            str(run.get("display_title", ""))
                        ))):
                    return held("PROVIDER_WORKER_SELF_INVALID")
            elif run.get("status") in {"queued", "pending", "waiting", "requested"}:
                # Queued siblings are not active writers. Holding the current
                # worker for a pending run creates a self-blocking admission
                # cycle: the pending run cannot start until this worker ends.
                continue
            elif run.get("status") != "completed":
                # Unknown or genuinely active sibling states remain fail-closed.
                return held("PROVIDER_WORKER_OTHER_INFLIGHT")
            attempt = run.get("run_attempt")
            if type(attempt) is not int or not 1 <= attempt <= 10:
                return held("PROVIDER_WORKER_ATTEMPT_INVALID")
            finished = attempt - 1 if is_self else attempt
            for number in range(finished, 0, -1):
                try:
                    jobs = json.loads(read([
                        "gh", "api",
                        f"repos/{REPO}/actions/runs/{ident}/attempts/{number}/jobs?per_page=100",
                    ]))
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    return held("PROVIDER_WORKER_JOB_EVIDENCE_UNAVAILABLE")
                if not isinstance(jobs, dict) or type(jobs.get("total_count")) is not int:
                    return held("PROVIDER_WORKER_JOB_EVIDENCE_INVALID")
                rows = jobs.get("jobs")
                if candidate_code is not None:
                    # Older than the provider evidence: hold only on a verified
                    # refusal of this same incident that the owner has not
                    # resolved. Older workflow shapes (no job, several jobs)
                    # cannot carry that refusal; malformed responses still hold.
                    if (not isinstance(rows, list) or len(rows) != jobs["total_count"]
                            or len(rows) > 100
                            or any(not isinstance(r, dict) or r.get("run_id") != ident
                                   for r in rows)):
                        return held("PROVIDER_WORKER_JOB_EVIDENCE_INVALID")
                    merged = logical_worker_job(rows, job_name)
                    for older_job in rows if merged is None else [merged]:
                        older = _older_same_incident_hold(
                            older_job, ident, number, job_name, provider,
                            effective_incident, read)
                        if older is not None:
                            return held(older)
                    continue
                if not isinstance(rows, list) or len(rows) != jobs["total_count"]:
                    return held("PROVIDER_WORKER_JOB_EVIDENCE_INVALID")
                job = logical_worker_job(rows, job_name)
                if job is None:
                    return held("PROVIDER_WORKER_JOB_EVIDENCE_INVALID")
                if not isinstance(job, dict) or job.get("run_id") != ident:
                    return held("PROVIDER_WORKER_JOB_PROVENANCE_INVALID")
                if job.get("name") != job_name or job.get("status") != "completed":
                    return held("PROVIDER_WORKER_JOB_PROVENANCE_INVALID")
                steps = job.get("steps")
                if not isinstance(steps, list):
                    return held("PROVIDER_WORKER_STEPS_INVALID")
                lead = [step for step in steps if isinstance(step, dict)
                        and step.get("name") == AGENT_STEP]
                if len(lead) != 1:
                    return held("PROVIDER_WORKER_AGENT_STEP_INVALID")
                outcome = lead[0].get("conclusion")
                if outcome == "skipped":
                    continue
                if outcome not in ("success", "failure"):
                    return held("PROVIDER_WORKER_AGENT_STEP_UNKNOWN")
                # A successful agent is not a healthy run if subsequent
                # validation or delivery failed.
                if job.get("conclusion") == "success" and outcome == "success":
                    if not current_seen:
                        return held("PROVIDER_WORKER_CURRENT_RUN_UNVERIFIED")
                    if effective_incident:
                        if candidate_code is None:
                            candidate_code = "PREVIOUS_WORKER_HEALTHY"
                        continue
                    return {"status": "ADMITTED", "code": "PREVIOUS_WORKER_HEALTHY",
                            "can_execute": False}
                stamp = lead[0].get("completed_at") or job.get("completed_at")
                try:
                    completed = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                    if completed.tzinfo is None:
                        raise ValueError("naive timestamp")
                    age = (clock-completed).total_seconds()
                except (ValueError, TypeError, AttributeError):
                    return held("PROVIDER_WORKER_FAILURE_TIME_INVALID")
                if age < 0:
                    return held("PROVIDER_WORKER_FUTURE_FAILURE")
                try:
                    logs = read(_failure_log_command(ident, number, job))
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    return held("PROVIDER_WORKER_FAILURE_LOG_UNVERIFIED")
                finding = classify_provider_failure(provider, logs)
                if (finding.code.startswith(("OPENAI_API_", "ANTHROPIC_API_"))
                        and age < 120 * 60):
                    return held("PROVIDER_WORKER_CIRCUIT_BREAKER:"+finding.code)
                if finding.code.startswith(("OPENAI_API_", "ANTHROPIC_API_")):
                    if not current_seen:
                        return held("PROVIDER_WORKER_CURRENT_RUN_UNVERIFIED")
                    if effective_incident:
                        if candidate_code is None:
                            candidate_code = "PROVIDER_COOLDOWN_EXPIRED_PROBE"
                        continue
                    return {"status": "ADMITTED", "code": "PROVIDER_COOLDOWN_EXPIRED_PROBE",
                            "can_execute": False}
                # A task-scoped refusal is not evidence that the provider failed
                # or exhausted its credits. It holds only the incident it names.
                scoped = (_scoped_refusal(job, logs, provider)
                          if effective_incident and current_seen
                          and run.get("conclusion") == "failure"
                          and run.get("head_branch") == "main"
                          and run.get("event") == "workflow_dispatch"
                          and run.get("path") == f".github/workflows/{workflow}"
                          else None)
                if scoped is not None and scoped[1] != effective_incident:
                    candidate_code = "PROVIDER_TASK_ONLY_DIFFERENT_INCIDENT"
                    # Continue searching older attempts for a refusal of the
                    # requested incident. A -> B -> A must never call Claude again.
                    continue
                if scoped is not None and _owner_resolved_after(read, effective_incident, completed):
                    candidate_code = "PROVIDER_TASK_ONLY_OWNER_RESOLVED"
                    continue
                task_failure = (
                    _typed_non_provider_task_failure(job, logs, provider)
                    if current_seen and run.get("conclusion") == "failure"
                    and run.get("head_branch") == "main"
                    and run.get("event") == "workflow_dispatch"
                    and run.get("path") == f".github/workflows/{workflow}"
                    else None)
                if task_failure is not None:
                    if candidate_code is None:
                        candidate_code = "PROVIDER_TASK_FAILURE_NON_PROVIDER:" + task_failure[0]
                    continue
                # All other policy, code and unclassified failures remain held.
                return held("PROVIDER_WORKER_FAILED_REVIEW_REQUIRED:"+finding.code)
        count += len(entries)
        if count == total:
            if not current_seen:
                return held("PROVIDER_WORKER_CURRENT_RUN_UNVERIFIED")
            return {"status": "ADMITTED",
                    "code": candidate_code or "NO_PREVIOUS_PROVIDER_INVOCATION",
                    "can_execute": False}
    return held("PROVIDER_WORKER_INVENTORY_PAGE_CAP")


# Project only fields consumed by admission. Preserve malformed containers/rows
# for the existing fail-closed checks; never slice the array or alter totals.
_RUN_INVENTORY_JQ = (
    'if type == "object" then {total_count, workflow_runs: '
    '(.workflow_runs | if type == "array" then map(if type == "object" '
    'then {id, status, run_attempt, display_title, conclusion, head_branch, event, path} '
    'else . end) else . end)} else . end'
)


def _read_github(command: list[str]) -> str:
    import sys

    is_api = command[:2] == ["gh", "api"]
    is_inventory = is_api and len(command) == 3 and any(
        command[2].startswith(f"repos/{REPO}/actions/workflows/{workflow}/runs?")
        for workflow, _ in WORKFLOWS.values()
    )
    kind = "RUN_INVENTORY" if is_inventory else "JOB_EVIDENCE" if is_api else "FAILURE_LOG"
    argv = [*command, "--jq", _RUN_INVENTORY_JQ] if is_inventory else command
    failure_context = _failure_log_context(command) if kind == "FAILURE_LOG" else {}

    def fail(reason: str, *, size: int | None = None, returncode: int | None = None):
        # Fixed fields only: never emit API bodies, stderr, URLs or credentials.
        payload = {"provider_worker_read_failure": reason, "kind": kind,
                   "output_bytes": size, "returncode": returncode,
                   "can_execute": False}
        payload.update(failure_context)
        print(json.dumps(payload, sort_keys=True), file=sys.stderr)
        raise ValueError("PROVIDER_WORKER_API_UNVERIFIED")

    try:
        completed = subprocess.run(argv, text=True, capture_output=True,
                                   check=False, timeout=25)
    except subprocess.TimeoutExpired:
        fail("TIMEOUT")
    except OSError:
        fail("OS_ERROR")
    size = len(completed.stdout.encode("utf-8"))
    if completed.returncode:
        fail("API_NONZERO", size=size, returncode=completed.returncode)
    if size > (_FAILURE_LOG_MAX_BYTES if kind == "FAILURE_LOG" else _READ_MAX_BYTES):
        fail("OUTPUT_TOO_LARGE", size=size)
    if is_api:
        try:
            json.loads(completed.stdout)
        except ValueError:
            fail("INVALID_JSON", size=size)
    return completed.stdout


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=sorted(WORKFLOWS), required=True)
    parser.add_argument("--target-incident", default="")
    parser.add_argument("--selected-incident", default=None)
    args = parser.parse_args()
    if os.getenv("GITHUB_REPOSITORY") != REPO or os.getenv("GITHUB_REF") != "refs/heads/main":
        print(json.dumps({"status": "HELD", "code": "PROVIDER_WORKER_REF_INVALID",
                          "can_execute": False}))
        return 1
    rid = os.getenv("GITHUB_RUN_ID", "")
    attempt = os.getenv("GITHUB_RUN_ATTEMPT", "")
    if (not rid.isdecimal() or not attempt.isdecimal()
            or not 1 <= int(attempt) <= 10 or not os.getenv("GH_TOKEN")):
        print(json.dumps({"status": "HELD", "code": "PROVIDER_WORKER_AUTH_INVALID",
                          "can_execute": False}))
        return 1

    result = admission(args.provider, int(rid), _read_github,
                       run_attempt=int(attempt), target_incident=args.target_incident,
                       selected_incident=args.selected_incident)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "ADMITTED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
