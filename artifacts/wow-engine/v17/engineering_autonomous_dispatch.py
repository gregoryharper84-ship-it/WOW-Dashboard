"""Autonomous engineering dispatch controller for WOW V17 (#1021 / #1988).

Deterministic, evidence-only control plane:

* diagnoses EMPTY_QUEUE vs BLOCKED_QUEUE vs TARGET_SELECTED;
* selects one eligible RAPID P0 or STANDARD P1 incident from the approved
  manifest, preserving one concurrent source writer;
* rejects duplicate writers, existing PR ownership, held incidents, conflict
  keys and unchanged diagnostic receipts;
* recovers expired/abandoned executions with bounded attempts and backoff;
* routes work only to an authorized provider that is not credit-blocked;
* reduces the full lifecycle (selection -> admission -> dispatch -> regression
  -> PR -> engineering receipt -> writer release) and resumes from durable
  checkpoints.

This module never dispatches a workflow, writes GitHub, spends credits or
merges. ``can_execute`` stays false and ``V17_TERMINAL_REDUCER`` remains the
sole terminal authority.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Mapping, Sequence
import uuid

try:  # pragma: no cover - exercised by package and direct-script callers
    from .engineering_dispatch_queue import (
        automation_hold_labels,
        build_queue,
        standard_conflicts_with_rapid,
    )
    from .engineering_24x7_selector import ATTEMPT_INCIDENT, related_incidents
    from .engineering_provider_failover import (
        OPENAI_FAILOVER_ELIGIBLE,
        circuit_breaker_active,
        credential_restored_primary_probe,
    )
    from .engineering_receipts import FIELDS as RECEIPT_FIELDS
    from .engineering_receipts import ReceiptError, build_receipt
    from .engineering_remote_fallback import ProviderUnavailable, local_heartbeat_state
except ImportError:  # direct script execution from artifacts/wow-engine/v17
    from engineering_dispatch_queue import (  # type: ignore
        automation_hold_labels,
        build_queue,
        standard_conflicts_with_rapid,
    )
    from engineering_24x7_selector import ATTEMPT_INCIDENT, related_incidents  # type: ignore
    from engineering_provider_failover import (  # type: ignore
        OPENAI_FAILOVER_ELIGIBLE,
        circuit_breaker_active,
        credential_restored_primary_probe,
    )
    from engineering_receipts import FIELDS as RECEIPT_FIELDS  # type: ignore
    from engineering_receipts import ReceiptError, build_receipt  # type: ignore
    from engineering_remote_fallback import (  # type: ignore
        ProviderUnavailable,
        local_heartbeat_state,
    )


SCHEMA_VERSION = "1.0"
CAN_EXECUTE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
REPOSITORY = "gregoryharper84-ship-it/WOW-Dashboard"
PR_URL_PREFIX = f"https://github.com/{REPOSITORY}/pull/"

MAX_INCIDENT_ATTEMPTS = 3
ATTEMPT_WINDOW_MINUTES = 1440
RECOVERY_BACKOFF_MINUTES = 15
OPENAI_CIRCUIT_BREAKER_MINUTES = 120
OPENAI_CREDIT_RECHECK_MINUTES = 60
ANTHROPIC_REPROBE_MINUTES = 1440
ANTHROPIC_DAILY_CAP = 2

INTERRUPTED_CONCLUSIONS = frozenset({
    "cancelled", "timed_out", "startup_failure", "action_required", "stale",
})
PRODUCTIVE_RELEASE_STATES = frozenset({"RELEASED_ON_DELIVERY", "RELEASED_ON_SUCCESS"})
SUPPORTED_PROVIDERS = frozenset({"openai", "anthropic", "gemini"})
# engineering_receipts has no "gemini" provider code; Gemini engineering
# receipts use its existing "automation" code so all authorized routes can
# finalize through the same validated receipt contract.
RECEIPT_PROVIDER_BY_ADMISSION = {
    "openai": "openai", "anthropic": "claude", "gemini": "automation",
}
INCIDENT_RE = re.compile(r"^[1-9][0-9]*$")
LEASE_RE = re.compile(r"^(?:GLOBAL|P0_[A-Z0-9_]+)$")
SAFE_CODE_RE = re.compile(r"^[A-Z0-9_]{1,80}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
LEASE_TITLE_RE = re.compile(r"(?:^|\s)lease=([A-Za-z0-9_-]+)(?=\s|$)")

LIFECYCLE_STAGES = (
    "INCIDENT_SELECTION",
    "ADMISSION",
    "IMPLEMENTATION_DISPATCH",
    "REGRESSION_VERIFICATION",
    "PR_CREATION",
    "ENGINEERING_RECEIPT",
    "WRITER_RELEASE",
)
CHECKPOINT_VERIFIED_KEYS = (
    "lease_group", "severity", "execution_lane", "provider", "worker_id",
    "lease_id", "lease_epoch", "worker_run_id", "head_sha", "pr_number",
    "regression_command", "receipt_id",
)


def _receipt(**overrides: Any) -> dict[str, Any]:
    base = {
        "can_execute": CAN_EXECUTE,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    base.update(overrides)
    return base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _timestamp(value: Any) -> float | None:
    parsed = _parse_datetime(value)
    return parsed.timestamp() if parsed is not None else None


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_code(value: Any, *, max_length: int = 120) -> str:
    if isinstance(value, str) and value and len(value) <= max_length and SAFE_CODE_RE.fullmatch(value):
        return value
    return "UNVERIFIED"


def _write_json(path: Path | None, payload: Mapping[str, Any]) -> None:
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    print(text, end="")


def _write_github_output(path: str | None, values: Mapping[str, Any]) -> None:
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            text = str(value)
            if "\n" in text or "\r" in text or "=" in key:
                raise ValueError("GITHUB_OUTPUT_INVALID")
            handle.write(f"{key}={text}\n")


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

def _normalize_run(row: Any) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise ValueError("WORKER_RUN_INVENTORY_INVALID")
    title = row.get("displayTitle")
    if not isinstance(title, str):
        title = row.get("display_title")
    if not isinstance(title, str):
        raise ValueError("WORKER_RUN_INVENTORY_INVALID")
    run_id = row.get("databaseId", row.get("id"))
    if type(run_id) is not int or run_id <= 0:
        raise ValueError("WORKER_RUN_INVENTORY_INVALID")
    status = row.get("status")
    if not isinstance(status, str) or not status.strip():
        raise ValueError("WORKER_RUN_INVENTORY_INVALID")
    status = status.strip().lower()
    conclusion = row.get("conclusion")
    if conclusion is not None and not isinstance(conclusion, str):
        raise ValueError("WORKER_RUN_INVENTORY_INVALID")
    if isinstance(conclusion, str):
        conclusion = conclusion.strip().lower() or None
    created_raw = row.get("createdAt", row.get("created_at"))
    updated_raw = row.get("updatedAt", row.get("updated_at"))
    created = _timestamp(created_raw)
    updated = _timestamp(updated_raw)
    incident_match = ATTEMPT_INCIDENT.search(title)
    lease_match = LEASE_TITLE_RE.search(title)
    return {
        "run_id": run_id,
        "title": title,
        "status": status,
        "conclusion": conclusion,
        "created_at": created_raw,
        "updated_at": updated_raw,
        "created_ts": created,
        "updated_ts": updated,
        "incident_id": incident_match.group(1) if incident_match else None,
        "lease_group": lease_match.group(1).upper() if lease_match else None,
        "active": status != "completed",
    }


def _normalize_runs(runs: Sequence[Any]) -> list[dict[str, Any]]:
    if not isinstance(runs, list):
        raise ValueError("WORKER_RUN_INVENTORY_INVALID")
    return [_normalize_run(row) for row in runs]


def _normalize_pr(pr: Any) -> dict[str, Any]:
    if not isinstance(pr, dict):
        raise ValueError("PR_INVENTORY_INVALID")
    number = pr.get("number")
    if type(number) is not int or number <= 0:
        raise ValueError("PR_INVENTORY_INVALID")
    state = pr.get("state")
    if state is not None and not isinstance(state, str):
        raise ValueError("PR_INVENTORY_INVALID")
    body = pr.get("body")
    if body is not None and not isinstance(body, str):
        raise ValueError("PR_INVENTORY_INVALID")
    return {
        "number": number,
        "state": (state or "open").strip().lower(),
        "body": body or "",
        "draft": pr.get("draft") is True or pr.get("isDraft") is True,
    }


def _normalize_prs(prs: Sequence[Any]) -> list[dict[str, Any]]:
    if not isinstance(prs, list):
        raise ValueError("PR_INVENTORY_INVALID")
    return [_normalize_pr(pr) for pr in prs]


def _manifest_entries(manifest: Mapping[str, Any]) -> dict[int, dict[str, Any]]:
    entries: dict[int, dict[str, Any]] = {}
    for stream in ("restoration", "acceleration"):
        for entry in manifest.get(stream, []):
            if isinstance(entry, dict):
                try:
                    entries[int(entry["issue_number"])] = entry
                except (KeyError, TypeError, ValueError):
                    continue
    return entries


def _issue_timestamps(issues: Sequence[Any]) -> dict[int, tuple[float | None, Any]]:
    result: dict[int, tuple[float | None, Any]] = {}
    for issue in issues:
        if not isinstance(issue, dict):
            raise ValueError("ISSUE_INVENTORY_INVALID")
        number = issue.get("number")
        if type(number) is not int or number <= 0:
            raise ValueError("ISSUE_INVENTORY_INVALID")
        stamp = issue.get("updatedAt", issue.get("updated_at"))
        result[number] = (_timestamp(stamp), stamp)
    return result


# ---------------------------------------------------------------------------
# Queue diagnosis and target selection
# ---------------------------------------------------------------------------

def _related_pr_numbers(prs: Sequence[dict[str, Any]], incident: int) -> list[int]:
    numbers = []
    for pr in prs:
        if pr["state"] != "open":
            continue
        if incident in related_incidents({"body": pr["body"]}):
            numbers.append(pr["number"])
    return sorted(set(numbers))


def _prior_attempt_analysis(
    incident: str,
    runs: Sequence[dict[str, Any]],
    issue_updated: float | None,
    *,
    now_ts: float,
    backoff_minutes: int,
    max_attempts: int,
    attempt_window_minutes: int,
) -> dict[str, Any]:
    matching = [run for run in runs if run["incident_id"] == incident]
    if not matching:
        return {
            "reasons": [],
            "decision": "NO_PRIOR_ATTEMPT",
            "retry_count": 0,
            "recovery": None,
            "latest_run_id": None,
        }
    reasons: list[str] = []
    for run in matching:
        if run["status"] == "completed" and (
            run["created_ts"] is None or run["updated_ts"] is None
            or run["updated_ts"] < run["created_ts"]
        ):
            reasons.append("PRIOR_ATTEMPT_UNVERIFIED")
            break
    if issue_updated is None:
        reasons.append("ISSUE_TIMESTAMP_UNVERIFIED")
    if reasons:
        return {
            "reasons": sorted(set(reasons)),
            "decision": "UNVERIFIED",
            "retry_count": 0,
            "recovery": None,
            "latest_run_id": None,
        }
    completed = [run for run in matching if run["status"] == "completed"]
    if not completed:
        # Active runs are handled globally; this is a fail-closed fallback.
        return {
            "reasons": ["WRITER_ACTIVE"],
            "decision": "ACTIVE",
            "retry_count": 0,
            "recovery": None,
            "latest_run_id": None,
        }
    window_start = now_ts - attempt_window_minutes * 60
    attempts = [
        run for run in completed
        if run["created_ts"] is not None and run["created_ts"] >= window_start
    ]
    latest = max(completed, key=lambda run: (run["created_ts"] or 0.0, run["run_id"]))
    retry_count = len(attempts)
    conclusion = latest["conclusion"]
    base = {
        "latest_run_id": latest["run_id"],
        "latest_conclusion": conclusion,
        "retry_count": retry_count,
        "issue_updated_at": issue_updated,
        "latest_updated_at": latest["updated_ts"],
    }
    if conclusion in {"success", "failure"}:
        if issue_updated <= latest["updated_ts"]:
            return {
                **base,
                "reasons": ["PRIOR_ATTEMPT_NO_NEW_EVIDENCE"],
                "decision": "RECEIPT_UNCHANGED",
                "recovery": None,
            }
        if retry_count >= max_attempts:
            return {
                **base,
                "reasons": ["ATTEMPT_CAP_REACHED"],
                "decision": "ATTEMPT_CAP",
                "recovery": None,
            }
        return {
            **base,
            "reasons": [],
            "decision": "NEW_EVIDENCE",
            "reason": "NEW_EVIDENCE_AFTER_PRIOR_ATTEMPT",
            "recovery": None,
        }
    if conclusion in INTERRUPTED_CONCLUSIONS:
        if retry_count >= max_attempts:
            return {
                **base,
                "reasons": ["ATTEMPT_CAP_REACHED"],
                "decision": "ATTEMPT_CAP",
                "recovery": None,
            }
        elapsed = max(0.0, now_ts - latest["updated_ts"])
        if elapsed < max(0, backoff_minutes) * 60:
            return {
                **base,
                "reasons": ["RETRY_BACKOFF_ACTIVE"],
                "decision": "BACKOFF",
                "recovery": None,
                "backoff_remaining_seconds": int(max(0, backoff_minutes) * 60 - elapsed),
            }
        return {
            **base,
            "reasons": [],
            "decision": "INTERRUPTED_RECOVERY",
            "reason": "RECOVERY_AFTER_INTERRUPTED_EXECUTION",
            "recovery": {
                "classification": "INTERRUPTED_EXECUTION",
                "previous_conclusion": conclusion,
                "previous_run_id": latest["run_id"],
                "backoff_elapsed": True,
                "resume_from": "ADMISSION",
            },
        }
    return {
        **base,
        "reasons": ["PRIOR_ATTEMPT_UNVERIFIED"],
        "decision": "UNVERIFIED",
        "recovery": None,
    }


def select_target(
    manifest: Mapping[str, Any],
    issues: Sequence[Any],
    prs: Sequence[Any],
    runs: Sequence[Any] = (),
    *,
    now: datetime | None = None,
    backoff_minutes: int = RECOVERY_BACKOFF_MINUTES,
    max_attempts: int = MAX_INCIDENT_ATTEMPTS,
    attempt_window_minutes: int = ATTEMPT_WINDOW_MINUTES,
) -> dict[str, Any]:
    """Select at most one approved incident; classify empty vs blocked queue."""
    if not isinstance(manifest, Mapping):
        raise ValueError("MANIFEST_INVALID")
    if not isinstance(issues, list):
        raise ValueError("ISSUE_INVENTORY_INVALID")
    if type(max_attempts) is not int or max_attempts < 1:
        raise ValueError("MAX_ATTEMPTS_INVALID")
    if type(backoff_minutes) is not int or backoff_minutes < 0:
        raise ValueError("BACKOFF_INVALID")
    if type(attempt_window_minutes) is not int or attempt_window_minutes < 1:
        raise ValueError("ATTEMPT_WINDOW_INVALID")
    now = now or _utc_now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_ts = now.timestamp()
    queue = build_queue(dict(manifest), issues)
    entries = _manifest_entries(manifest)
    issue_times = _issue_timestamps(issues)
    normalized_prs = _normalize_prs(list(prs))
    normalized_runs = _normalize_runs(list(runs))
    records = list(queue.get("records") or [])
    active_runs = [run for run in normalized_runs if run["active"]]

    base_summary = {
        "manifest_open_records": len(records),
        "rapid_p0_open": sum(1 for row in records if row["severity"] == "P0"),
        "standard_open": sum(1 for row in records if row["severity"] != "P0"),
        "writer_active": bool(active_runs),
        "active_run_ids": sorted(run["run_id"] for run in active_runs),
        "active_lease_groups": sorted({
            run["lease_group"] for run in active_runs if run["lease_group"]
        }),
    }
    if not records:
        return _receipt(
            schema_version=SCHEMA_VERSION,
            state="EMPTY_QUEUE",
            reason="EMPTY_QUEUE",
            selected=None,
            blocked=[],
            blocked_reason_codes=[],
            queue=base_summary,
            can_execute=CAN_EXECUTE,
            terminal_authority=TERMINAL_AUTHORITY,
        )

    blocked: list[dict[str, Any]] = []
    eligible: list[dict[str, Any]] = []

    for record in records:
        incident = str(record["incident_id"])
        number = int(record["issue_number"])
        entry = entries.get(number, {})
        severity = str(record.get("severity") or "").upper()
        lane = str(record.get("execution_lane") or "").upper()
        lease_group = str(record.get("lease_group") or "").upper()
        reasons: list[str] = []
        held = automation_hold_labels(record)
        if held:
            reasons.append("AUTOMATION_HOLD_LABEL:" + "+".join(held))
        if severity == "P0":
            if lane != "RAPID":
                reasons.append("RAPID_LANE_INVALID")
            if not lease_group.startswith("P0_"):
                reasons.append("P0_DOMAIN_LEASE_MISSING")
            if not record.get("rapid_stream"):
                reasons.append("RAPID_STREAM_MISSING")
            effective_lease = lease_group or "GLOBAL"
        else:
            if lane != "STANDARD":
                reasons.append("STANDARD_LANE_INVALID")
            if lease_group not in {"", "GLOBAL"}:
                reasons.append("STANDARD_LEASE_MUST_BE_GLOBAL")
            overlap = standard_conflicts_with_rapid(queue, incident)
            if overlap:
                reasons.append("OPEN_P0_CONFLICT_KEYS:" + "+".join(overlap))
            effective_lease = "GLOBAL"
        if entry.get("amrt_owned") is True:
            if not (
                severity == "P0" and lane == "RAPID"
                and lease_group.startswith("P0_")
                and entry.get("change_class") in {"A", "B"}
                and entry.get("can_execute") is False
                and isinstance(entry.get("conflict_keys"), list)
                and entry.get("conflict_keys")
            ):
                reasons.append("AMRT_DISPATCH_NOT_READY")
        related = _related_pr_numbers(normalized_prs, number)
        if related:
            reasons.append("EXISTING_PR:" + "+".join(str(n) for n in related[:5]))
        issue_updated = issue_times.get(number, (None, None))[0]
        if issue_updated is None:
            reasons.append("ISSUE_TIMESTAMP_UNVERIFIED")
        attempts = _prior_attempt_analysis(
            incident, normalized_runs, issue_updated,
            now_ts=now_ts, backoff_minutes=backoff_minutes,
            max_attempts=max_attempts, attempt_window_minutes=attempt_window_minutes,
        )
        reasons.extend(attempts["reasons"])
        if active_runs:
            reasons.append("WRITER_ACTIVE")
        item = {
            "incident_id": incident,
            "severity": severity,
            "execution_lane": lane,
            "priority_rank": int(record.get("priority_rank") or 0),
            "rapid_stream": str(record.get("rapid_stream") or "") or None,
            "lease_group": effective_lease,
            "title": str(record.get("title") or ""),
            "issue_updated_ts": issue_updated,
            "reasons": sorted(set(reasons)),
            "attempts": attempts,
        }
        if item["reasons"]:
            blocked.append(item)
        else:
            eligible.append(item)

    eligible.sort(key=lambda item: (
        0 if item["severity"] == "P0" else 1,
        item["priority_rank"],
        -(item["issue_updated_ts"] or 0.0),
        int(item["incident_id"]),
    ))
    selected = None
    if eligible:
        chosen = eligible[0]
        attempt = chosen["attempts"]
        selected_lane_reason = "ELIGIBLE_RAPID_P0" if chosen["severity"] == "P0" else "ELIGIBLE_STANDARD"
        selection_reason = attempt.get("reason") or selected_lane_reason
        selected = _receipt(
            incident_id=chosen["incident_id"],
            severity=chosen["severity"],
            execution_lane=chosen["execution_lane"],
            priority_rank=chosen["priority_rank"],
            rapid_stream=chosen["rapid_stream"],
            lease_group=chosen["lease_group"],
            title=chosen["title"],
            reason=selection_reason,
            lane_reason=selected_lane_reason,
            prior_decision=attempt.get("decision"),
            retry_count=attempt.get("retry_count", 0),
            prior_attempt_count=attempt.get("retry_count", 0),
            recovery=attempt.get("recovery"),
            single_writer=True,
        )
        for item in eligible[1:]:
            blocked.append({
                **item,
                "reasons": [f"DEFERRED_BEHIND_SELECTED:{chosen['incident_id']}"],
            })

    blocked.sort(key=lambda item: (
        0 if item["severity"] == "P0" else 1,
        item["priority_rank"],
        int(item["incident_id"]),
    ))
    queue_summary = {
        **base_summary,
        "eligible_count": 1 if selected is not None else 0,
        "blocked_count": len(blocked),
    }
    if selected is not None:
        return _receipt(
            schema_version=SCHEMA_VERSION,
            state="TARGET_SELECTED",
            reason="TARGET_SELECTED:" + ("RAPID_P0" if selected["severity"] == "P0" else "STANDARD"),
            selected=selected,
            blocked=blocked,
            blocked_reason_codes=sorted({
                reason.split(":", 1)[0]
                for item in blocked for reason in item["reasons"]
            }),
            queue=queue_summary,
            can_execute=CAN_EXECUTE,
            terminal_authority=TERMINAL_AUTHORITY,
        )
    codes = sorted({
        reason.split(":", 1)[0]
        for item in blocked for reason in item["reasons"]
    })
    if not codes:
        codes = ["NO_ELIGIBLE_INCIDENT"]
    return _receipt(
        schema_version=SCHEMA_VERSION,
        state="BLOCKED_QUEUE",
        reason="BLOCKED_QUEUE:" + ",".join(codes),
        selected=None,
        blocked=blocked,
        blocked_reason_codes=codes,
        queue=queue_summary,
        can_execute=CAN_EXECUTE,
        terminal_authority=TERMINAL_AUTHORITY,
    )


# ---------------------------------------------------------------------------
# Credit-aware provider routing
# ---------------------------------------------------------------------------

def _provider_failure(value: Any) -> tuple[str, float] | None | bool:
    """Return (code, age_minutes), None when healthy, False when malformed."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        return False
    code = value.get("code")
    age = value.get("age_minutes")
    if not isinstance(code, str) or not SAFE_CODE_RE.fullmatch(code):
        return False
    if isinstance(age, bool) or not isinstance(age, (int, float)) or age < 0:
        return False
    return code, float(age)


def _openai_provider_state(status: Any, *, cooldown_minutes: int, recheck_minutes: int) -> tuple[bool, str]:
    if not isinstance(status, Mapping):
        return False, "OPENAI_STATE_UNVERIFIED"
    configured = status.get("configured")
    if type(configured) is not bool:
        return False, "OPENAI_STATE_UNVERIFIED"
    failure = _provider_failure(status.get("last_failure"))
    if failure is False:
        return False, "OPENAI_STATE_UNVERIFIED"
    if failure is not None:
        code, age = failure
        if code not in OPENAI_FAILOVER_ELIGIBLE:
            return False, f"OPENAI_NON_PROVIDER_FAILURE:{code}"
        if circuit_breaker_active(code, age_minutes=age, cooldown_minutes=cooldown_minutes):
            if credential_restored_primary_probe(
                code, openai_key_present=configured, age_minutes=age,
                credential_recheck_interval_minutes=recheck_minutes,
            ):
                return True, f"CREDENTIAL_RESTORED_PRIMARY_PROBE:{code}"
            return False, f"CIRCUIT_BREAKER:{code}"
    if not configured:
        return False, "OPENAI_API_KEY_MISSING"
    return True, "OPENAI_PRIMARY_AVAILABLE"


def _anthropic_provider_state(status: Any, *, daily_cap: int, reprobe_minutes: int) -> tuple[bool, str]:
    if not isinstance(status, Mapping):
        return False, "ANTHROPIC_STATE_UNVERIFIED"
    configured = status.get("configured")
    if type(configured) is not bool:
        return False, "ANTHROPIC_STATE_UNVERIFIED"
    if not configured:
        return False, "ANTHROPIC_AUTH_MISSING"
    cap = status.get("daily_cap", daily_cap)
    runs_today = status.get("runs_today")
    if (isinstance(cap, bool) or not isinstance(cap, int) or cap < 1
            or isinstance(runs_today, bool) or not isinstance(runs_today, int)
            or runs_today < 0):
        return False, "ANTHROPIC_USAGE_UNVERIFIED"
    if runs_today >= cap:
        return False, "ANTHROPIC_DAILY_CAP_REACHED"
    failure = _provider_failure(status.get("last_failure"))
    if failure is False:
        return False, "ANTHROPIC_STATE_UNVERIFIED"
    if failure is not None:
        code, age = failure
        if age < reprobe_minutes:
            if code in {"ANTHROPIC_API_CREDIT_EXHAUSTED", "ANTHROPIC_API_BILLING_REQUIRED",
                        "ANTHROPIC_API_AUTH_FAILED", "ANTHROPIC_API_RATE_LIMITED"}:
                return False, f"ANTHROPIC_CREDIT_BLOCKED:{code}"
            return False, f"ANTHROPIC_COOLDOWN_ACTIVE:{code}"
        return True, f"ANTHROPIC_BOUNDED_REPROBE:{code}"
    return True, "ANTHROPIC_SECONDARY_AVAILABLE"


def route_provider(
    selection: Mapping[str, Any],
    providers: Mapping[str, Any],
    *,
    openai_cooldown_minutes: int = OPENAI_CIRCUIT_BREAKER_MINUTES,
    openai_recheck_minutes: int = OPENAI_CREDIT_RECHECK_MINUTES,
    anthropic_reprobe_minutes: int = ANTHROPIC_REPROBE_MINUTES,
    anthropic_daily_cap: int = ANTHROPIC_DAILY_CAP,
) -> dict[str, Any]:
    """Choose an authorized provider for a selected target, or NO_ACTION/SURVIVAL."""
    if not isinstance(selection, Mapping):
        return _receipt(
            action="NO_ACTION", provider="none", reason="SELECTION_UNVERIFIED",
            target_incident="", lease_group="GLOBAL", independent_fallback_allowed=False,
        )
    state = selection.get("state")
    if state in {"EMPTY_QUEUE", "BLOCKED_QUEUE"}:
        reason = selection.get("reason")
        if not isinstance(reason, str) or not reason:
            reason = str(state)
        return _receipt(
            action="NO_ACTION", provider="none", reason=reason,
            target_incident="", lease_group="GLOBAL",
            queue_state=state, independent_fallback_allowed=False,
            provider_states={},
        )
    if state != "TARGET_SELECTED":
        return _receipt(
            action="NO_ACTION", provider="none", reason="SELECTION_UNVERIFIED",
            target_incident="", lease_group="GLOBAL", independent_fallback_allowed=False,
        )
    chosen = selection.get("selected")
    if (not isinstance(chosen, Mapping)
            or not isinstance(chosen.get("incident_id"), str)
            or not INCIDENT_RE.fullmatch(chosen["incident_id"])
            or not isinstance(chosen.get("lease_group"), str)
            or not LEASE_RE.fullmatch(chosen["lease_group"])
            or chosen.get("can_execute") is not False
            or chosen.get("terminal_authority") != TERMINAL_AUTHORITY):
        return _receipt(
            action="NO_ACTION", provider="none", reason="SELECTION_UNVERIFIED",
            target_incident="", lease_group="GLOBAL", independent_fallback_allowed=False,
        )
    incident = chosen["incident_id"]
    lease = chosen["lease_group"]
    if not isinstance(providers, Mapping):
        providers = {}

    openai_ok, openai_reason = _openai_provider_state(
        providers.get("openai"),
        cooldown_minutes=openai_cooldown_minutes,
        recheck_minutes=openai_recheck_minutes,
    )
    anthropic_ok, anthropic_reason = _anthropic_provider_state(
        providers.get("anthropic"),
        daily_cap=anthropic_daily_cap,
        reprobe_minutes=anthropic_reprobe_minutes,
    )
    gemini_status = providers.get("gemini")
    if isinstance(gemini_status, Mapping) and gemini_status.get("authorized") is True:
        gemini_allowed = True
        gemini_reason = _safe_code(gemini_status.get("reason"), max_length=80)
        if gemini_reason == "UNVERIFIED":
            gemini_reason = "GEMINI_AUTHORIZED_BACKUP"
    else:
        gemini_allowed = False
        gemini_reason = "GEMINI_DISABLED_OR_UNAUTHORIZED"
    independent = providers.get("independent")
    independent_allowed = isinstance(independent, Mapping) and independent.get("authorized") is True

    provider_states = {
        "openai": {"available": openai_ok, "reason": openai_reason},
        "anthropic": {"available": anthropic_ok, "reason": anthropic_reason},
        "gemini": {"available": gemini_allowed, "reason": gemini_reason},
        "independent": {"available": independent_allowed},
    }
    queue_state = "TARGET_SELECTED"
    base = {
        "target_incident": incident,
        "lease_group": lease,
        "queue_state": queue_state,
        "selection_reason": chosen.get("reason"),
        "retry_count": chosen.get("retry_count", 0),
        "provider_states": provider_states,
        "can_execute": CAN_EXECUTE,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    if openai_ok:
        reason = openai_reason if openai_reason.startswith("CREDENTIAL_RESTORED") else "OPENAI_PRIMARY_AVAILABLE"
        return _receipt(
            action="DISPATCH", provider="openai", reason=reason,
            independent_fallback_allowed=False, **base,
        )
    if anthropic_ok:
        suffix = ""
        if anthropic_reason.startswith("ANTHROPIC_BOUNDED_REPROBE:"):
            suffix = ":" + anthropic_reason
        return _receipt(
            action="DISPATCH", provider="anthropic",
            reason=f"FALLBACK_ANTHROPIC:{openai_reason}{suffix}",
            independent_fallback_allowed=False, **base,
        )
    if gemini_allowed:
        return _receipt(
            action="DISPATCH", provider="gemini",
            reason=f"FALLBACK_GEMINI:{openai_reason}:{gemini_reason}",
            independent_fallback_allowed=False, **base,
        )
    reason = (
        "NO_HEALTHY_ENGINEERING_PROVIDER_AVAILABLE:"
        f"OPENAI={openai_reason};ANTHROPIC={anthropic_reason};GEMINI={gemini_reason}"
    )
    return _receipt(
        action="SURVIVAL", provider="deterministic", reason=reason,
        independent_fallback_allowed=independent_allowed,
        provider_generation_allowed=False,
        deterministic_checks_allowed=True,
        **base,
    )


# ---------------------------------------------------------------------------
# Stale reservation / abandoned execution diagnosis
# ---------------------------------------------------------------------------

def diagnose_local_writer(comments: Sequence[Any], *, get_run: Any = None,
                          now: datetime | None = None) -> dict[str, Any]:
    """Classify local heartbeat leases: active, expired or abandoned."""
    try:
        entries = local_heartbeat_state(list(comments), get_run=get_run, now=now)
    except ProviderUnavailable as exc:
        code = str(exc) if str(exc) in {"REMOTE_HEARTBEAT_INVALID"} else "LOCAL_HEARTBEAT_INVALID"
        return _receipt(
            state="INVALID_LOCAL_WRITER", recovery_allowed=False,
            reason=code, entries=[],
        )
    active = [row for row in entries if row["state"] not in {"EXPIRED", "ABANDONED"}]
    expired = [row for row in entries if row["state"] == "EXPIRED"]
    abandoned = [row for row in entries if row["state"] == "ABANDONED"]
    if active:
        return _receipt(
            state="ACTIVE_LOCAL_WRITER", recovery_allowed=False,
            reason="CONCURRENT_WRITER", entries=entries,
        )
    if abandoned:
        return _receipt(
            state="RECOVERABLE_LOCAL_WRITER", recovery_allowed=True,
            reason="ABANDONED_EXECUTION_VERIFIED", entries=entries,
            action="RELEASE_STALE_HEARTBEAT",
        )
    if expired:
        return _receipt(
            state="RECOVERABLE_LOCAL_WRITER", recovery_allowed=True,
            reason="EXPIRED_LOCAL_LEASE", entries=entries,
            action="RELEASE_STALE_HEARTBEAT",
        )
    return _receipt(
        state="NO_LOCAL_WRITER", recovery_allowed=True,
        reason="NO_LOCAL_WRITER", entries=[],
    )


# ---------------------------------------------------------------------------
# Admission, lifecycle reduction and checkpoints
# ---------------------------------------------------------------------------

def admit_writer(
    selection: Mapping[str, Any],
    *,
    writer_lease: Mapping[str, Any],
    provider_admission: Mapping[str, Any],
    active_writer_runs: Sequence[Any] = (),
) -> dict[str, Any]:
    """Admit one source writer for the selected target or reject duplicate writers."""
    if not isinstance(selection, Mapping) or selection.get("state") != "TARGET_SELECTED":
        return _receipt(
            status="REJECTED", reason="SELECTION_NOT_ACTIONABLE", duplicate_writer=False,
        )
    chosen = selection.get("selected")
    if not isinstance(chosen, Mapping):
        return _receipt(status="REJECTED", reason="SELECTION_UNVERIFIED", duplicate_writer=False)
    incident = chosen.get("incident_id")
    lease_group = chosen.get("lease_group")
    if active_writer_runs:
        return _receipt(
            status="REJECTED", reason="DUPLICATE_WRITER_REJECTED",
            duplicate_writer=True, incident_id=incident,
        )
    if not isinstance(writer_lease, Mapping):
        return _receipt(status="REJECTED", reason="WRITER_LEASE_INVALID", duplicate_writer=False)
    lease_fields_ok = (
        str(writer_lease.get("incident_id") or writer_lease.get("work_item_id") or "") == str(incident)
        and writer_lease.get("lease_group") == lease_group
        and isinstance(writer_lease.get("worker_id"), str)
        and bool(writer_lease["worker_id"].strip())
        and type(writer_lease.get("lease_epoch")) is int
        and writer_lease.get("lease_epoch", 0) >= 1
        and _parse_datetime(writer_lease.get("expires_at")) is not None
        and writer_lease.get("can_execute") is False
        and writer_lease.get("terminal_authority") == TERMINAL_AUTHORITY
    )
    if not lease_fields_ok:
        return _receipt(status="REJECTED", reason="WRITER_LEASE_INVALID", duplicate_writer=False)
    if not isinstance(provider_admission, Mapping):
        return _receipt(status="REJECTED", reason="PROVIDER_ADMISSION_INVALID", duplicate_writer=False)
    if provider_admission.get("duplicate_writer") is True:
        return _receipt(
            status="REJECTED", reason="DUPLICATE_WRITER_REJECTED",
            duplicate_writer=True, incident_id=incident,
        )
    provider = provider_admission.get("provider")
    provider_ok = (
        provider_admission.get("status") == "PROVIDER_ADMITTED"
        and provider in SUPPORTED_PROVIDERS
        and provider_admission.get("can_execute") is False
        and provider_admission.get("terminal_authority") == TERMINAL_AUTHORITY
        and str(provider_admission.get("incident_id") or incident) == str(incident)
    )
    if not provider_ok:
        return _receipt(status="REJECTED", reason="PROVIDER_NOT_ADMITTED", duplicate_writer=False)
    lease_id = writer_lease.get("lease_id") or f"{lease_group}:{writer_lease['worker_id']}:{writer_lease['lease_epoch']}"
    if not isinstance(lease_id, str) or not lease_id.strip():
        return _receipt(status="REJECTED", reason="WRITER_LEASE_INVALID", duplicate_writer=False)
    return _receipt(
        status="ADMITTED",
        incident_id=str(incident),
        lease_group=str(lease_group),
        provider=str(provider),
        writer_lease={**dict(writer_lease), "lease_id": lease_id},
        provider_admission=dict(provider_admission),
        duplicate_writer=False,
        single_writer=True,
    )


def build_writer_release(
    admission: Mapping[str, Any],
    *,
    lease_state: str,
    released_at: datetime,
) -> dict[str, Any]:
    """Build a valid terminal writer-release heartbeat after PR delivery."""
    if lease_state not in PRODUCTIVE_RELEASE_STATES:
        raise ValueError("WRITER_RELEASE_STATE_INVALID")
    if not isinstance(admission, Mapping) or admission.get("status") != "ADMITTED":
        raise ValueError("ADMISSION_NOT_VERIFIED")
    lease = admission.get("writer_lease")
    if not isinstance(lease, Mapping):
        raise ValueError("WRITER_LEASE_INVALID")
    return _receipt(
        incident_id=str(admission["incident_id"]),
        lease_group=str(admission["lease_group"]),
        worker_id=str(lease["worker_id"]),
        lease_epoch=int(lease["lease_epoch"]),
        worker_mode="SAFE_HOLD",
        lease_state=lease_state,
        lease_expires_at=_iso(released_at),
        active_writer=False,
    )


def _validate_selection_stage(sel: Any, state: Mapping[str, Any]) -> tuple[list[str], dict[str, Any]]:
    if sel is None:
        return ["SELECTION_MISSING"], {}
    if not isinstance(sel, Mapping):
        return ["SELECTION_INVALID"], {}
    if sel.get("state") in {"EMPTY_QUEUE", "BLOCKED_QUEUE"}:
        return [f"NO_ACTION_NOT_PRODUCTIVE:{sel.get('state')}"], {}
    if sel.get("state") != "TARGET_SELECTED":
        return ["SELECTION_NOT_ACTIONABLE"], {}
    chosen = sel.get("selected")
    if not isinstance(chosen, Mapping):
        return ["SELECTION_INVALID"], {}
    blockers: list[str] = []
    incident = chosen.get("incident_id")
    lease = chosen.get("lease_group")
    severity = chosen.get("severity")
    lane = chosen.get("execution_lane")
    if not isinstance(incident, str) or not INCIDENT_RE.fullmatch(incident):
        blockers.append("SELECTION_INCIDENT_INVALID")
    if not isinstance(lease, str) or not LEASE_RE.fullmatch(lease):
        blockers.append("SELECTION_LEASE_INVALID")
    if chosen.get("can_execute") is not False or chosen.get("terminal_authority") != TERMINAL_AUTHORITY:
        blockers.append("SELECTION_AUTHORITY_INVALID")
    if chosen.get("single_writer") is not True:
        blockers.append("SELECTION_SINGLE_WRITER_UNVERIFIED")
    if severity == "P0":
        if lane != "RAPID" or not isinstance(lease, str) or not lease.startswith("P0_"):
            blockers.append("SELECTION_RAPID_CONTRACT_INVALID")
    elif severity == "P1":
        if lane != "STANDARD" or lease != "GLOBAL":
            blockers.append("SELECTION_STANDARD_CONTRACT_INVALID")
    else:
        blockers.append("SELECTION_SEVERITY_INVALID")
    if blockers:
        return sorted(set(blockers)), {}
    return [], {
        "incident_id": incident,
        "lease_group": lease,
        "severity": severity,
        "execution_lane": lane,
    }


def _validate_admission_stage(adm: Any, state: Mapping[str, Any]) -> tuple[list[str], dict[str, Any]]:
    if adm is None:
        return ["ADMISSION_MISSING"], {}
    if not isinstance(adm, Mapping):
        return ["ADMISSION_INVALID"], {}
    blockers: list[str] = []
    if str(adm.get("incident_id")) != state.get("incident_id"):
        blockers.append("ADMISSION_INCIDENT_MISMATCH")
    if adm.get("duplicate_writer") is not False or adm.get("single_writer") is not True:
        blockers.append("DUPLICATE_WRITER_NOT_REJECTED")
    lease = adm.get("writer_lease")
    if not isinstance(lease, Mapping):
        blockers.append("ADMISSION_WRITER_LEASE_MISSING")
        lease = {}
    if str(lease.get("incident_id") or lease.get("work_item_id") or "") != state.get("incident_id"):
        blockers.append("ADMISSION_LEASE_INCIDENT_MISMATCH")
    if lease.get("lease_group") != state.get("lease_group"):
        blockers.append("ADMISSION_LEASE_GROUP_MISMATCH")
    worker_id = lease.get("worker_id")
    if not isinstance(worker_id, str) or not worker_id.strip():
        blockers.append("ADMISSION_WORKER_ID_INVALID")
    epoch = lease.get("lease_epoch")
    if type(epoch) is not int or epoch < 1:
        blockers.append("ADMISSION_LEASE_EPOCH_INVALID")
    expires = _parse_datetime(lease.get("expires_at"))
    if expires is None:
        blockers.append("ADMISSION_LEASE_EXPIRY_INVALID")
    if lease.get("can_execute") is not False or lease.get("terminal_authority") != TERMINAL_AUTHORITY:
        blockers.append("ADMISSION_LEASE_AUTHORITY_INVALID")
    provider_admission = adm.get("provider_admission")
    provider = None
    if not isinstance(provider_admission, Mapping):
        blockers.append("ADMISSION_PROVIDER_RECEIPT_MISSING")
    else:
        provider = provider_admission.get("provider")
        if provider not in SUPPORTED_PROVIDERS:
            blockers.append("ADMISSION_PROVIDER_UNSUPPORTED")
        if provider_admission.get("status") != "PROVIDER_ADMITTED":
            blockers.append("ADMISSION_PROVIDER_NOT_ADMITTED")
        if (provider_admission.get("can_execute") is not False
                or provider_admission.get("terminal_authority") != TERMINAL_AUTHORITY):
            blockers.append("ADMISSION_PROVIDER_AUTHORITY_INVALID")
    lease_id = lease.get("lease_id") or (f"{state.get('lease_group')}:{worker_id}:{epoch}" if worker_id else None)
    if blockers:
        return sorted(set(blockers)), {}
    return [], {
        "provider": provider,
        "worker_id": worker_id,
        "lease_epoch": epoch,
        "lease_id": lease_id,
    }


def _validate_dispatch_stage(dispatch: Any, state: Mapping[str, Any]) -> tuple[list[str], dict[str, Any]]:
    if dispatch is None:
        return ["DISPATCH_MISSING"], {}
    if not isinstance(dispatch, Mapping):
        return ["DISPATCH_INVALID"], {}
    blockers: list[str] = []
    if dispatch.get("action") != "DISPATCH":
        blockers.append("DISPATCH_ACTION_INVALID")
    if dispatch.get("provider") != state.get("provider"):
        blockers.append("DISPATCH_PROVIDER_MISMATCH")
    if str(dispatch.get("target_incident")) != state.get("incident_id"):
        blockers.append("DISPATCH_TARGET_MISMATCH")
    if dispatch.get("lease_group") != state.get("lease_group"):
        blockers.append("DISPATCH_LEASE_MISMATCH")
    if dispatch.get("single_writer") is not True:
        blockers.append("DISPATCH_SINGLE_WRITER_UNVERIFIED")
    if dispatch.get("duplicate_dispatch") is True or dispatch.get("duplicate_writer") is True:
        blockers.append("DUPLICATE_DISPATCH_DETECTED")
    run_id = dispatch.get("worker_run_id")
    if isinstance(run_id, int) and not isinstance(run_id, bool) and run_id > 0:
        run_id = str(run_id)
    if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 120:
        blockers.append("DISPATCH_WORKER_RUN_ID_INVALID")
    if dispatch.get("can_execute") is not False or (
        "terminal_authority" in dispatch and dispatch.get("terminal_authority") != TERMINAL_AUTHORITY
    ):
        blockers.append("DISPATCH_AUTHORITY_INVALID")
    if blockers:
        return sorted(set(blockers)), {}
    return [], {"worker_run_id": run_id}


def _validate_regression_stage(reg: Any, state: Mapping[str, Any]) -> tuple[list[str], dict[str, Any]]:
    if reg is None:
        return ["REGRESSION_MISSING"], {}
    if not isinstance(reg, Mapping):
        return ["REGRESSION_INVALID"], {}
    blockers: list[str] = []
    if str(reg.get("incident_id")) != state.get("incident_id"):
        blockers.append("REGRESSION_INCIDENT_MISMATCH")
    if str(reg.get("worker_run_id")) != state.get("worker_run_id"):
        blockers.append("REGRESSION_WORKER_RUN_MISMATCH")
    if reg.get("status") != "PASSED":
        blockers.append("REGRESSION_NOT_PASSED")
    exit_code = reg.get("exit_code")
    if type(exit_code) is not int or exit_code != 0:
        blockers.append("REGRESSION_EXIT_NONZERO")
    tests_run = reg.get("tests_run")
    if type(tests_run) is not int or tests_run < 1:
        blockers.append("REGRESSION_TESTS_MISSING")
    command = reg.get("command")
    if not isinstance(command, str) or not command.strip():
        blockers.append("REGRESSION_COMMAND_MISSING")
    head = reg.get("head_sha")
    if not isinstance(head, str) or not SHA_RE.fullmatch(head):
        blockers.append("REGRESSION_HEAD_INVALID")
    if blockers:
        return sorted(set(blockers)), {}
    return [], {"head_sha": head, "regression_command": command.strip()}


def _validate_pr_stage(pr: Any, state: Mapping[str, Any]) -> tuple[list[str], dict[str, Any]]:
    if pr is None:
        return ["PR_MISSING"], {}
    if not isinstance(pr, Mapping):
        return ["PR_INVALID"], {}
    blockers: list[str] = []
    number = pr.get("number")
    if type(number) is not int or number <= 0:
        blockers.append("PR_NUMBER_INVALID")
    if str(pr.get("incident_id")) != state.get("incident_id"):
        blockers.append("PR_INCIDENT_MISMATCH")
    if pr.get("head_sha") != state.get("head_sha"):
        blockers.append("PR_HEAD_SHA_MISMATCH")
    if pr.get("url") != f"{PR_URL_PREFIX}{number}":
        blockers.append("PR_URL_INVALID")
    if pr.get("duplicate_pr") is True:
        blockers.append("DUPLICATE_PR_DETECTED")
    if "base_ref" in pr and pr.get("base_ref") != "main":
        blockers.append("PR_BASE_NOT_MAIN")
    if blockers:
        return sorted(set(blockers)), {}
    return [], {"pr_number": number}


def _validate_receipt_stage(receipt: Any, state: Mapping[str, Any]) -> tuple[list[str], dict[str, Any]]:
    if receipt is None:
        return ["RECEIPT_MISSING"], {}
    if not isinstance(receipt, Mapping):
        return ["RECEIPT_INVALID"], {}
    blockers: list[str] = []
    if "can_execute" in receipt and receipt.get("can_execute") is not False:
        blockers.append("RECEIPT_AUTHORITY_INVALID")
    receipt_id = receipt.get("receipt_id")
    try:
        uuid.UUID(str(receipt_id))
    except (ValueError, TypeError, AttributeError):
        blockers.append("RECEIPT_ID_INVALID")
        receipt_id = None
    sanitized = {key: receipt[key] for key in RECEIPT_FIELDS if key in receipt}
    try:
        row = build_receipt(**sanitized)
    except ReceiptError as exc:
        blockers.append("RECEIPT_INVALID:" + getattr(exc, "code", "UNVERIFIED"))
        row = {}
    if row:
        if row.get("disposition") != "PR_CREATED":
            blockers.append("RECEIPT_DISPOSITION_NOT_PRODUCTIVE")
        if str(row.get("incident_id")) != state.get("incident_id"):
            blockers.append("RECEIPT_INCIDENT_MISMATCH")
        if row.get("pr_number") != state.get("pr_number"):
            blockers.append("RECEIPT_PR_NUMBER_MISMATCH")
        if row.get("head_sha") != state.get("head_sha"):
            blockers.append("RECEIPT_HEAD_SHA_MISMATCH")
        if str(row.get("worker_run_id")) != state.get("worker_run_id"):
            blockers.append("RECEIPT_WORKER_RUN_MISMATCH")
        expected_provider = RECEIPT_PROVIDER_BY_ADMISSION.get(state.get("provider"))
        if row.get("provider") != expected_provider:
            blockers.append("RECEIPT_PROVIDER_MISMATCH")
        if row.get("role") != "implementer":
            blockers.append("RECEIPT_ROLE_INVALID")
        tests = row.get("tests", [])
        if not isinstance(tests, list) or not tests or any(
            not isinstance(item, str) or not item.strip() for item in tests
        ):
            blockers.append("RECEIPT_REGRESSION_EVIDENCE_MISSING")
        if "qa_decision" in row and row.get("qa_decision") != "PASS":
            blockers.append("RECEIPT_QA_NOT_PASSED")
        if "lease_epoch" in row and row.get("lease_epoch") != state.get("lease_epoch"):
            blockers.append("RECEIPT_LEASE_EPOCH_MISMATCH")
    if blockers:
        return sorted(set(blockers)), {}
    return [], {"receipt_id": str(receipt_id)}


def _validate_release_stage(rel: Any, state: Mapping[str, Any], now: datetime,
                            evidence_now: datetime | None) -> tuple[list[str], dict[str, Any]]:
    if rel is None:
        return ["WRITER_RELEASE_MISSING"], {}
    if not isinstance(rel, Mapping):
        return ["WRITER_RELEASE_INVALID"], {}
    blockers: list[str] = []
    if str(rel.get("incident_id")) != state.get("incident_id"):
        blockers.append("RELEASE_INCIDENT_MISMATCH")
    if rel.get("lease_group") != state.get("lease_group"):
        blockers.append("RELEASE_LEASE_GROUP_MISMATCH")
    if rel.get("worker_id") != state.get("worker_id"):
        blockers.append("RELEASE_WORKER_ID_MISMATCH")
    if rel.get("lease_epoch") != state.get("lease_epoch"):
        blockers.append("RELEASE_LEASE_EPOCH_MISMATCH")
    if rel.get("worker_mode") != "SAFE_HOLD":
        blockers.append("RELEASE_MODE_NOT_SAFE_HOLD")
    if rel.get("lease_state") not in PRODUCTIVE_RELEASE_STATES:
        blockers.append("RELEASE_STATE_NOT_PRODUCTIVE")
    if rel.get("active_writer") is True:
        blockers.append("RELEASE_ACTIVE_WRITER_REMAINS")
    released_expiry = _parse_datetime(rel.get("lease_expires_at"))
    if released_expiry is None:
        blockers.append("RELEASE_EXPIRY_INVALID")
    else:
        reference = evidence_now or now
        if released_expiry > reference + timedelta(seconds=60):
            blockers.append("RELEASE_LEASE_STILL_ACTIVE")
    if rel.get("can_execute") is not False or rel.get("terminal_authority") != TERMINAL_AUTHORITY:
        blockers.append("RELEASE_AUTHORITY_INVALID")
    if blockers:
        return sorted(set(blockers)), {}
    return [], {}


def _checkpoint_document(cycle_id: str, incident_id: str | None,
                         completed: Sequence[str], state: Mapping[str, Any]) -> dict[str, Any] | None:
    if not incident_id or not INCIDENT_RE.fullmatch(str(incident_id)):
        return None
    verified = {
        key: state[key] for key in CHECKPOINT_VERIFIED_KEYS
        if key in state and state[key] is not None
    }
    return _receipt(
        schema_version=SCHEMA_VERSION,
        cycle_id=cycle_id,
        incident_id=str(incident_id),
        completed_stages=list(completed),
        verified=verified,
    )


def _validate_checkpoint(checkpoint: Any) -> tuple[list[str], dict[str, Any]]:
    if not isinstance(checkpoint, Mapping):
        return ["CHECKPOINT_INVALID"], {}
    blockers: list[str] = []
    cycle_id = checkpoint.get("cycle_id")
    incident = checkpoint.get("incident_id")
    completed = checkpoint.get("completed_stages")
    verified = checkpoint.get("verified")
    if checkpoint.get("can_execute") is not False or checkpoint.get("terminal_authority") != TERMINAL_AUTHORITY:
        blockers.append("CHECKPOINT_AUTHORITY_INVALID")
    if not isinstance(cycle_id, str) or not cycle_id.strip() or len(cycle_id) > 200:
        blockers.append("CHECKPOINT_CYCLE_ID_INVALID")
    if not isinstance(incident, str) or not INCIDENT_RE.fullmatch(incident):
        blockers.append("CHECKPOINT_INCIDENT_INVALID")
    if (not isinstance(completed, list) or len(completed) > len(LIFECYCLE_STAGES)
            or list(completed) != list(LIFECYCLE_STAGES[:len(completed)])):
        blockers.append("CHECKPOINT_STAGES_INVALID")
        completed = []
    if not isinstance(verified, Mapping):
        blockers.append("CHECKPOINT_VERIFIED_INVALID")
        verified = {}
    if "lease_group" in verified and not (
        isinstance(verified["lease_group"], str) and LEASE_RE.fullmatch(verified["lease_group"])
    ):
        blockers.append("CHECKPOINT_LEASE_INVALID")
    if not blockers:
        required_by_stage = {
            "INCIDENT_SELECTION": ("lease_group", "severity", "execution_lane"),
            "ADMISSION": ("provider", "worker_id", "lease_epoch"),
            "IMPLEMENTATION_DISPATCH": ("worker_run_id",),
            "REGRESSION_VERIFICATION": ("head_sha",),
            "PR_CREATION": ("pr_number",),
            "ENGINEERING_RECEIPT": ("receipt_id",),
            "WRITER_RELEASE": (),
        }
        for stage in completed:
            for key in required_by_stage[stage]:
                if key not in verified:
                    blockers.append(f"CHECKPOINT_VERIFIED_MISSING:{key}")
        if "provider" in verified and verified["provider"] not in SUPPORTED_PROVIDERS:
            blockers.append("CHECKPOINT_PROVIDER_INVALID")
        if "lease_epoch" in verified and (
            type(verified["lease_epoch"]) is not int or verified["lease_epoch"] < 1
        ):
            blockers.append("CHECKPOINT_LEASE_EPOCH_INVALID")
        if "head_sha" in verified and not (
            isinstance(verified["head_sha"], str) and SHA_RE.fullmatch(verified["head_sha"])
        ):
            blockers.append("CHECKPOINT_HEAD_SHA_INVALID")
        if "pr_number" in verified and (
            type(verified["pr_number"]) is not int or verified["pr_number"] <= 0
        ):
            blockers.append("CHECKPOINT_PR_NUMBER_INVALID")
    if blockers:
        return sorted(set(blockers)), {}
    return [], {
        "cycle_id": cycle_id,
        "incident_id": incident,
        "completed_stages": list(completed),
        "verified": dict(verified),
    }


def reduce_lifecycle(evidence: Mapping[str, Any], *,
                     checkpoint: Mapping[str, Any] | None = None,
                     now: datetime | None = None) -> dict[str, Any]:
    """Reduce lifecycle evidence into a productive-cycle verdict and checkpoint."""
    if not isinstance(evidence, Mapping):
        evidence = {}
    now_dt = now or _utc_now()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    evidence_now = _parse_datetime(evidence.get("now"))
    evidence_incident = evidence.get("incident_id")
    if evidence_incident is not None:
        evidence_incident = str(evidence_incident)
    evidence_cycle = evidence.get("cycle_id")
    state: dict[str, Any] = {}
    completed: list[str] = []
    cycle_id = evidence_cycle if isinstance(evidence_cycle, str) and evidence_cycle.strip() else None
    incident_id: str | None = None
    if checkpoint is not None:
        blockers, parsed = _validate_checkpoint(checkpoint)
        if blockers:
            return _receipt(
                status="INVALID_CHECKPOINT", productive=False, stage="CHECKPOINT",
                completed_stages=[], blockers=blockers, checkpoint=None,
                cycle_id=cycle_id, incident_id=evidence_incident,
            )
        cycle_id = parsed["cycle_id"]
        incident_id = parsed["incident_id"]
        completed = list(parsed["completed_stages"])
        state = dict(parsed["verified"])
        state["incident_id"] = incident_id
        if evidence_cycle is not None and evidence_cycle != cycle_id:
            return _receipt(
                status="INVALID_CHECKPOINT", productive=False, stage="CHECKPOINT",
                completed_stages=[], blockers=["CHECKPOINT_CYCLE_MISMATCH"],
                checkpoint=None, cycle_id=cycle_id, incident_id=incident_id,
            )
        if evidence_incident is not None and evidence_incident != incident_id:
            return _receipt(
                status="INVALID_CHECKPOINT", productive=False, stage="CHECKPOINT",
                completed_stages=[], blockers=["CHECKPOINT_INCIDENT_MISMATCH"],
                checkpoint=None, cycle_id=cycle_id, incident_id=incident_id,
            )
        selection = evidence.get("selection")
        if isinstance(selection, Mapping) and selection.get("state") == "TARGET_SELECTED":
            selected = selection.get("selected")
            if isinstance(selected, Mapping) and str(selected.get("incident_id")) != incident_id:
                return _receipt(
                    status="INVALID_CHECKPOINT", productive=False, stage="CHECKPOINT",
                    completed_stages=[], blockers=["CHECKPOINT_INCIDENT_MISMATCH"],
                    checkpoint=None, cycle_id=cycle_id, incident_id=incident_id,
                )
    if cycle_id is None:
        cycle_id = f"cycle-{incident_id}" if incident_id else "cycle-unknown"

    if not completed and checkpoint is None:
        initial_selection = evidence.get("selection")
        if isinstance(initial_selection, Mapping) and initial_selection.get("state") in {
            "EMPTY_QUEUE", "BLOCKED_QUEUE",
        }:
            state_name = initial_selection.get("state")
            selection_reason = initial_selection.get("reason") or state_name
            return _receipt(
                status="NOT_PRODUCTIVE", productive=False, stage="INCIDENT_SELECTION",
                completed_stages=[],
                blockers=[f"NO_ACTION_NOT_PRODUCTIVE:{state_name}", str(selection_reason)],
                resumed_from_checkpoint=False, cycle_id=cycle_id, incident_id=None,
                checkpoint=None,
            )

    validators = {
        "INCIDENT_SELECTION": lambda value, st: _validate_selection_stage(value, st),
        "ADMISSION": lambda value, st: _validate_admission_stage(value, st),
        "IMPLEMENTATION_DISPATCH": lambda value, st: _validate_dispatch_stage(value, st),
        "REGRESSION_VERIFICATION": lambda value, st: _validate_regression_stage(value, st),
        "PR_CREATION": lambda value, st: _validate_pr_stage(value, st),
        "ENGINEERING_RECEIPT": lambda value, st: _validate_receipt_stage(value, st),
        "WRITER_RELEASE": lambda value, st: _validate_release_stage(value, st, now_dt, evidence_now),
    }
    stage_keys = {
        "INCIDENT_SELECTION": "selection",
        "ADMISSION": "admission",
        "IMPLEMENTATION_DISPATCH": "dispatch",
        "REGRESSION_VERIFICATION": "regression",
        "PR_CREATION": "pr",
        "ENGINEERING_RECEIPT": "receipt",
        "WRITER_RELEASE": "release",
    }
    # A checkpoint only proves earlier stage inputs/results; a completed
    # checkpoint still requires every stage's evidence so receipt, PR, head and
    # writer release are independently validated before PRODUCTIVE_CYCLE.
    if len(completed) == len(LIFECYCLE_STAGES):
        missing_final = [
            stage for stage in LIFECYCLE_STAGES
            if evidence.get(stage_keys[stage]) is None
        ]
        if missing_final:
            return _receipt(
                status="REJECTED", productive=False, stage="CHECKPOINT",
                completed_stages=completed,
                blockers=["CHECKPOINT_FINAL_EVIDENCE_MISSING:" + ",".join(missing_final)],
                resumed_from_checkpoint=True, cycle_id=cycle_id, incident_id=incident_id,
                checkpoint=_checkpoint_document(cycle_id, incident_id, completed, state),
            )
    for index, stage in enumerate(LIFECYCLE_STAGES):
        key = stage_keys[stage]
        value = evidence.get(key)
        already_completed = index < len(completed)
        if value is None:
            if already_completed:
                continue
            return _receipt(
                status="INCOMPLETE", productive=False, stage=stage,
                completed_stages=completed, blockers=[f"MISSING_STAGE_EVIDENCE:{stage}"],
                resumed_from_checkpoint=checkpoint is not None,
                cycle_id=cycle_id, incident_id=incident_id,
                checkpoint=_checkpoint_document(cycle_id, incident_id, completed, state),
            )
        blockers, updates = validators[stage](value, state)
        if not blockers and already_completed:
            for field, expected in updates.items():
                if field in state and state[field] is not None and state[field] != expected:
                    blockers.append(f"CHECKPOINT_STAGE_MISMATCH:{stage}:{field}")
        if blockers:
            return _receipt(
                status="REJECTED", productive=False, stage=stage,
                completed_stages=completed, blockers=blockers,
                resumed_from_checkpoint=checkpoint is not None,
                cycle_id=cycle_id, incident_id=incident_id,
                checkpoint=_checkpoint_document(cycle_id, incident_id, completed, state),
            )
        if already_completed:
            continue
        if stage == "INCIDENT_SELECTION":
            if evidence_incident is not None and evidence_incident != updates.get("incident_id"):
                return _receipt(
                    status="REJECTED", productive=False, stage=stage,
                    completed_stages=completed, blockers=["LIFECYCLE_INCIDENT_MISMATCH"],
                    cycle_id=cycle_id, incident_id=updates.get("incident_id"),
                    checkpoint=_checkpoint_document(cycle_id, updates.get("incident_id"), completed, state),
                )
            incident_id = updates["incident_id"]
            if evidence_cycle is None and checkpoint is None:
                cycle_id = f"cycle-{incident_id}"
            elif cycle_id == "cycle-unknown":
                cycle_id = f"cycle-{incident_id}"
            updates["incident_id"] = incident_id
        state.update(updates)
        if incident_id is None:
            incident_id = state.get("incident_id")
        completed.append(stage)

    return _receipt(
        status="PRODUCTIVE_CYCLE", productive=True, stage="COMPLETE",
        completed_stages=completed, blockers=[], resumed_from_checkpoint=checkpoint is not None,
        cycle_id=cycle_id, incident_id=incident_id,
        checkpoint=_checkpoint_document(cycle_id, incident_id, completed, state),
    )


# ---------------------------------------------------------------------------
# Offline acceptance: two productive unattended cycles
# ---------------------------------------------------------------------------

def _acceptance_manifest() -> dict[str, Any]:
    return {
        "schema_version": "2.1",
        "source": "WOW_V17_ACTIVE_EXECUTION_BOARD",
        "description": "Offline acceptance manifest fixture. can_execute=false.",
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
        "restoration": [
            {
                "issue_number": 1988, "severity": "P0", "priority_rank": 8,
                "execution_lane": "RAPID", "rapid_stream": "NBA_PROPS_RESTORE",
                "lease_group": "P0_NBA_RESTORE",
                "conflict_keys": ["NBA_PROPS", "ALL_SPORTS_PROPS"],
                "amrt_owned": True, "change_class": "B", "can_execute": False,
                "amrt_accountable_owner": "gregoryharper84-ship-it",
            },
            {
                "issue_number": 1021, "severity": "P0", "priority_rank": 1,
                "execution_lane": "RAPID", "rapid_stream": "AUTONOMY_RESTORE",
                "lease_group": "P0_ENGINEERING_AUTONOMY",
                "conflict_keys": ["ENGINEERING_AUTONOMY", "WORKER_ADMISSION"],
                "amrt_owned": True, "change_class": "B", "can_execute": False,
                "amrt_accountable_owner": "gregoryharper84-ship-it",
            },
        ],
        "acceleration": [],
    }


def _acceptance_issue(number: int, updated: str) -> dict[str, Any]:
    return {
        "number": number, "title": f"acceptance incident {number}", "body": "",
        "state": "open", "labels": [], "updatedAt": updated,
    }


def _acceptance_evidence(incident: str, cycle_id: str, selection: Mapping[str, Any],
                         route: Mapping[str, Any], admission: Mapping[str, Any],
                         head_sha: str, pr_number: int, worker_run_id: str,
                         release: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    provider = route["provider"]
    receipt_provider = RECEIPT_PROVIDER_BY_ADMISSION[provider]
    return {
        "cycle_id": cycle_id,
        "incident_id": incident,
        "now": _iso(now),
        "selection": selection,
        "admission": {
            "incident_id": incident,
            "duplicate_writer": False,
            "single_writer": True,
            "writer_lease": admission["writer_lease"],
            "provider_admission": admission["provider_admission"],
        },
        "dispatch": {
            "action": "DISPATCH",
            "provider": provider,
            "target_incident": incident,
            "lease_group": selection["selected"]["lease_group"],
            "worker_run_id": worker_run_id,
            "single_writer": True,
            "duplicate_dispatch": False,
            "can_execute": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        },
        "regression": {
            "incident_id": incident,
            "worker_run_id": worker_run_id,
            "status": "PASSED",
            "exit_code": 0,
            "tests_run": 12,
            "command": "pytest -q test_v17_engineering_autonomous_restoration.py",
            "head_sha": head_sha,
        },
        "pr": {
            "number": pr_number,
            "url": f"{PR_URL_PREFIX}{pr_number}",
            "incident_id": incident,
            "head_sha": head_sha,
            "base_ref": "main",
            "duplicate_pr": False,
        },
        "receipt": {
            "receipt_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{REPOSITORY}:{cycle_id}:{pr_number}")),
            "incident_id": incident,
            "provider": receipt_provider,
            "role": "implementer",
            "worker_run_id": worker_run_id,
            "lease_id": str(admission["writer_lease"].get("lease_id") or "acceptance-lease"),
            "lease_epoch": admission["writer_lease"]["lease_epoch"],
            "priority": "P0",
            "change_class": "B",
            "pr_number": pr_number,
            "head_sha": head_sha,
            "disposition": "PR_CREATED",
            "tests": ["pytest -q test_v17_engineering_autonomous_restoration.py"],
            "qa_decision": "PASS",
            "retry_count": selection["selected"].get("retry_count", 0),
            "can_execute": False,
        },
        "release": dict(release),
    }


def run_acceptance(*, workdir: Path | None = None,
                   now: datetime | None = None) -> dict[str, Any]:
    """Run two deterministic offline productive cycles and verify NO_ACTION."""
    now = now or _utc_now()
    manifest = _acceptance_manifest()
    sha_a = "a" * 40
    sha_b = "b" * 40
    lease_a = "P0_NBA_RESTORE"
    lease_b = "P0_ENGINEERING_AUTONOMY"

    # Cycle 1: eligible P0 #1988; OpenAI credits exhausted; Anthropic fallback.
    issues_a = [_acceptance_issue(1988, _iso(now - timedelta(minutes=5)))]
    selection_a = select_target(manifest, issues_a, [], [], now=now)
    providers_a = {
        "openai": {
            "configured": True,
            "last_failure": {"code": "OPENAI_API_QUOTA_EXCEEDED", "age_minutes": 5000},
        },
        "anthropic": {"configured": True, "runs_today": 0, "daily_cap": 2},
        "gemini": {"authorized": False},
        "independent": {"authorized": True},
    }
    route_a = route_provider(selection_a, providers_a)
    admission_a = admit_writer(
        selection_a,
        writer_lease={
            "incident_id": "1988", "lease_group": lease_a,
            "worker_id": "github-actions:8801:1", "lease_epoch": 1,
            "expires_at": _iso(now + timedelta(hours=3)),
            "can_execute": False, "terminal_authority": TERMINAL_AUTHORITY,
        },
        provider_admission={
            "incident_id": "1988", "provider": route_a["provider"],
            "status": "PROVIDER_ADMITTED", "can_execute": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        },
    )
    release_a = build_writer_release(
        admission_a, lease_state="RELEASED_ON_DELIVERY", released_at=now,
    )
    evidence_a = _acceptance_evidence(
        "1988", "acceptance-cycle-1988", selection_a, route_a, admission_a,
        sha_a, 4001, "8801", release_a, now,
    )
    result_a = reduce_lifecycle(evidence_a, now=now)

    # Cycle 2: P0 #1021 recovers from an interrupted execution, saves a durable
    # checkpoint after dispatch, resumes and finalizes with OpenAI healthy.
    issues_b = [_acceptance_issue(1021, _iso(now - timedelta(minutes=1)))]
    runs_b = [{
        "databaseId": 8701,
        "displayTitle": "wow-v17-chatgpt-engineering-worker lease=P0_ENGINEERING_AUTONOMY incident=1021",
        "status": "completed", "conclusion": "timed_out",
        "createdAt": _iso(now - timedelta(minutes=40)),
        "updatedAt": _iso(now - timedelta(minutes=20)),
    }]
    selection_b = select_target(manifest, issues_b, [], runs_b, now=now)
    providers_b = {
        "openai": {"configured": True, "last_failure": None},
        "anthropic": {"configured": True, "runs_today": 2, "daily_cap": 2},
        "gemini": {"authorized": False},
        "independent": {"authorized": True},
    }
    route_b = route_provider(selection_b, providers_b)
    admission_b = admit_writer(
        selection_b,
        writer_lease={
            "incident_id": "1021", "lease_group": lease_b,
            "worker_id": "github-actions:8802:1", "lease_epoch": 2,
            "expires_at": _iso(now + timedelta(hours=3)),
            "can_execute": False, "terminal_authority": TERMINAL_AUTHORITY,
        },
        provider_admission={
            "incident_id": "1021", "provider": route_b["provider"],
            "status": "PROVIDER_ADMITTED", "can_execute": False,
            "terminal_authority": TERMINAL_AUTHORITY,
        },
    )
    release_b = build_writer_release(
        admission_b, lease_state="RELEASED_ON_DELIVERY", released_at=now,
    )
    evidence_b = _acceptance_evidence(
        "1021", "acceptance-cycle-1021", selection_b, route_b, admission_b,
        sha_b, 4002, "8802", release_b, now,
    )
    partial = {"cycle_id": evidence_b["cycle_id"], "incident_id": "1021",
               "selection": selection_b, "admission": evidence_b["admission"],
               "dispatch": evidence_b["dispatch"], "now": _iso(now)}
    interrupted = reduce_lifecycle(partial, now=now)
    checkpoint = interrupted.get("checkpoint")
    if checkpoint is None:
        raise RuntimeError("ACCEPTANCE_CHECKPOINT_NOT_CREATED")
    if workdir is not None:
        checkpoint_path = workdir / "cycle-1021-checkpoint.json"
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        checkpoint_path.write_text(json.dumps(checkpoint, sort_keys=True), encoding="utf-8")
        checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    resumed_evidence = {
        **evidence_b,
        "selection": None,
        "admission": None,
        "dispatch": None,
    }
    result_b = reduce_lifecycle(resumed_evidence, checkpoint=checkpoint, now=now)

    # NO_ACTION is never a productive cycle.
    blocked = select_target(manifest, [], [], [], now=now)
    no_action = reduce_lifecycle({"selection": blocked}, now=now)
    productive = [row for row in (result_a, result_b) if row.get("productive") is True]
    accepted = (
        len(productive) == 2
        and not no_action.get("productive")
        and result_a.get("status") == "PRODUCTIVE_CYCLE"
        and result_b.get("status") == "PRODUCTIVE_CYCLE"
    )
    return _receipt(
        schema_version=SCHEMA_VERSION,
        status="ACCEPTED" if accepted else "BLOCKED",
        productive_cycles=len(productive),
        required_productive_cycles=2,
        cycles=[
            {
                "cycle_id": "acceptance-cycle-1988",
                "incident_id": "1988",
                "status": result_a["status"],
                "productive": result_a["productive"],
                "selected_reason": selection_a["selected"]["reason"],
                "provider": route_a["provider"],
                "route_reason": route_a["reason"],
                "completed_stages": result_a["completed_stages"],
                "resumed_from_checkpoint": result_a["resumed_from_checkpoint"],
                "writer_release": dict(release_a),
            },
            {
                "cycle_id": "acceptance-cycle-1021",
                "incident_id": "1021",
                "status": result_b["status"],
                "productive": result_b["productive"],
                "selected_reason": selection_b["selected"]["reason"],
                "provider": route_b["provider"],
                "route_reason": route_b["reason"],
                "completed_stages": result_b["completed_stages"],
                "resumed_from_checkpoint": result_b["resumed_from_checkpoint"],
                "checkpoint_saved_stage": interrupted.get("stage"),
                "checkpoint_completed_stages": interrupted.get("completed_stages"),
                "writer_release": dict(release_b),
            },
        ],
        no_action_check={
            "selection_state": blocked["state"],
            "selection_reason": blocked["reason"],
            "productive": no_action["productive"],
            "status": no_action["status"],
        },
        offline=True,
        live_dispatch_executed=False,
        can_execute=CAN_EXECUTE,
        terminal_authority=TERMINAL_AUTHORITY,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _load_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _now_arg(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = _parse_datetime(value)
    if parsed is None:
        raise ValueError("NOW_INVALID")
    return parsed


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    select = sub.add_parser("select")
    select.add_argument("--manifest", required=True)
    select.add_argument("--issues", required=True)
    select.add_argument("--prs", required=True)
    select.add_argument("--runs", required=True)
    select.add_argument("--output")
    select.add_argument("--github-output")
    select.add_argument("--now")
    select.add_argument("--backoff-minutes", type=int, default=RECOVERY_BACKOFF_MINUTES)
    select.add_argument("--max-attempts", type=int, default=MAX_INCIDENT_ATTEMPTS)
    select.add_argument("--attempt-window-minutes", type=int, default=ATTEMPT_WINDOW_MINUTES)

    route = sub.add_parser("route")
    route.add_argument("--selection", required=True)
    route.add_argument("--providers", required=True)
    route.add_argument("--output")

    writer = sub.add_parser("writer-state")
    writer.add_argument("--comments", required=True)
    writer.add_argument("--runs-map")
    writer.add_argument("--output")
    writer.add_argument("--now")

    lifecycle = sub.add_parser("lifecycle")
    lifecycle.add_argument("--evidence", required=True)
    lifecycle.add_argument("--checkpoint")
    lifecycle.add_argument("--output")
    lifecycle.add_argument("--now")

    acceptance = sub.add_parser("acceptance")
    acceptance.add_argument("--output")
    acceptance.add_argument("--workdir")
    acceptance.add_argument("--now")

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "select":
        result = select_target(
            _load_json(args.manifest), _load_json(args.issues), _load_json(args.prs),
            _load_json(args.runs), now=_now_arg(args.now),
            backoff_minutes=args.backoff_minutes, max_attempts=args.max_attempts,
            attempt_window_minutes=args.attempt_window_minutes,
        )
        selected = result.get("selected") or {}
        _write_github_output(args.github_output, {
            "selection_state": result["state"],
            "selection_reason": result["reason"],
            "selected_reason": selected.get("reason", ""),
            "selected_incident": selected.get("incident_id", ""),
            "selected_lease_group": selected.get("lease_group", "GLOBAL"),
            "selected_severity": selected.get("severity", ""),
            "selected_execution_lane": selected.get("execution_lane", ""),
            "queue_open_count": result["queue"]["manifest_open_records"],
            "queue_blocked_count": result["queue"]["blocked_count"],
        })
        _write_json(Path(args.output) if args.output else None, result)
        return 0
    if args.command == "route":
        result = route_provider(_load_json(args.selection), _load_json(args.providers))
        _write_json(Path(args.output) if args.output else None, result)
        return 0
    if args.command == "writer-state":
        runs_map = _load_json(args.runs_map) if args.runs_map else None
        if runs_map is not None and not isinstance(runs_map, Mapping):
            raise ValueError("RUNS_MAP_INVALID")
        get_run = (lambda rid: runs_map.get(str(rid))) if runs_map is not None else None
        result = diagnose_local_writer(
            _load_json(args.comments), get_run=get_run, now=_now_arg(args.now),
        )
        _write_json(Path(args.output) if args.output else None, result)
        return 0
    if args.command == "lifecycle":
        checkpoint = _load_json(args.checkpoint) if args.checkpoint else None
        result = reduce_lifecycle(
            _load_json(args.evidence), checkpoint=checkpoint, now=_now_arg(args.now),
        )
        _write_json(Path(args.output) if args.output else None, result)
        return 0
    if args.command == "acceptance":
        workdir = Path(args.workdir) if args.workdir else None
        if workdir is not None:
            workdir.mkdir(parents=True, exist_ok=True)
            result = run_acceptance(workdir=workdir, now=_now_arg(args.now))
        else:
            with tempfile.TemporaryDirectory() as directory:
                result = run_acceptance(workdir=Path(directory), now=_now_arg(args.now))
        _write_json(Path(args.output) if args.output else None, result)
        return 0 if result["status"] == "ACCEPTED" else 1
    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, ProviderUnavailable) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        raise SystemExit(1)
