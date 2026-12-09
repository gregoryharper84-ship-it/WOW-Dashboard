"""Inference-free routing for the admitted V17 engineering worker.

The provider breaker answers exactly one question: may this worker call the
paid inference provider? It must not also answer "does this worker do anything
at all?".

2026-12-06 (worker run 47662792690): admission verified the provider inventory
and ADMITTED the worker, the Engineering Lead agent then returned
``ERROR: Quota exceeded``, the run ended as an unclassified failure and every
remaining stage was skipped. Engineering recovery therefore still depended on
one paid provider being available.

This module separates the two questions. It consumes the existing admission
receipt (read-only, no provider/network call, no branch write) and returns one
of three routing modes:

``INFERENCE_AVAILABLE``     admission ADMITTED: the inference agents may run.
``DETERMINISTIC_SURVIVAL``  admission HELD by a typed provider breaker: no
                           provider call and no paid retry is attempted, and
                           the deterministic (inference-free) lane runs.
``UNVERIFIED_HOLD``         anything else, including unreadable or tampered
                           admission evidence: fail closed exactly as before.

Survival never grants a writer lease, never authors a PR, never approves or
certifies anything, is never counted as an autonomous engineering cycle, and
keeps ``can_execute=false`` with ``V17_TERMINAL_REDUCER`` as terminal authority.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping

TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
BREAKER_PREFIX = "PROVIDER_WORKER_CIRCUIT_BREAKER:"

INFERENCE_AVAILABLE = "INFERENCE_AVAILABLE"
DETERMINISTIC_SURVIVAL = "DETERMINISTIC_SURVIVAL"
UNVERIFIED_HOLD = "UNVERIFIED_HOLD"
MODES = (INFERENCE_AVAILABLE, DETERMINISTIC_SURVIVAL, UNVERIFIED_HOLD)
PROVIDERS = ("openai", "anthropic")

# Provider unavailability only. Mirrors engineering_provider_failover's
# OPENAI_FAILOVER_ELIGIBLE set plus the Anthropic codes the same admission
# breaker can carry; the focused test pins this constant to that classifier so
# the two cannot drift. Every other HELD code is a policy, provenance or
# inventory refusal and must stay a fail-closed hold.
PROVIDER_UNAVAILABLE_CODES = frozenset({
    "OPENAI_API_BILLING_REQUIRED",
    "OPENAI_API_QUOTA_EXCEEDED",
    "OPENAI_API_KEY_MISSING",
    "OPENAI_API_AUTH_FAILED",
    "OPENAI_API_RATE_LIMITED",
    "OPENAI_API_UPSTREAM_UNAVAILABLE",
    "ANTHROPIC_API_BILLING_REQUIRED",
    "ANTHROPIC_API_CREDIT_EXHAUSTED",
    "ANTHROPIC_API_AUTH_FAILED",
    "ANTHROPIC_API_RATE_LIMITED",
    "ANTHROPIC_API_UPSTREAM_UNAVAILABLE",
})


def positive_incident(value: Any) -> str:
    """Return a canonical positive decimal incident id, else ``""``."""
    if isinstance(value, str) and value.isdecimal() and not value.startswith("0") and value:
        return value
    if type(value) is int and value > 0:
        return str(value)
    return ""


def read_admission(admission: Any) -> tuple[str, str]:
    """Validate an admission receipt and return ``(status, code)``."""
    if not isinstance(admission, Mapping):
        raise ValueError("INFERENCE_ADMISSION_RECEIPT_INVALID")
    status, code = admission.get("status"), admission.get("code")
    if status not in {"ADMITTED", "HELD"}:
        raise ValueError("INFERENCE_ADMISSION_STATUS_INVALID")
    # The admission module always sets can_execute=False and, on HELD, carries
    # the terminal authority. A receipt that lost either is not usable evidence.
    if admission.get("can_execute") is not False:
        raise ValueError("INFERENCE_ADMISSION_SAFETY_INVALID")
    if admission.get("terminal_authority", TERMINAL_AUTHORITY) != TERMINAL_AUTHORITY:
        raise ValueError("INFERENCE_ADMISSION_AUTHORITY_INVALID")
    if not isinstance(code, str) or not code.strip() or len(code) > 200:
        raise ValueError("INFERENCE_ADMISSION_CODE_INVALID")
    return status, code


def classify(status: str, code: str) -> tuple[str, str]:
    """Map one validated admission outcome to ``(mode, blocked_by)``."""
    if status == "ADMITTED":
        return INFERENCE_AVAILABLE, ""
    if code.startswith(BREAKER_PREFIX):
        blocked_by = code[len(BREAKER_PREFIX):]
        if blocked_by in PROVIDER_UNAVAILABLE_CODES:
            return DETERMINISTIC_SURVIVAL, blocked_by
    return UNVERIFIED_HOLD, ""


def route(
    *,
    provider: str,
    admission: Any,
    restoration_incident: Any = "",
) -> dict[str, Any]:
    """Return the routing receipt for this worker run. Never raises."""
    provider_name = provider if provider in PROVIDERS else "unknown"
    try:
        status, code = read_admission(admission)
        mode, blocked_by = classify(status, code)
    except ValueError as exc:
        status, code, mode, blocked_by = "INVALID", str(exc), UNVERIFIED_HOLD, ""
    return {
        "schema_version": 1,
        "status": mode,
        "provider": provider_name,
        "admission_status": status,
        "admission_code": code,
        "blocked_by": blocked_by,
        "inference_stages_allowed": mode == INFERENCE_AVAILABLE,
        "deterministic_lane_allowed": mode == DETERMINISTIC_SURVIVAL,
        "provider_invoked": False,
        "paid_retry_attempted": False,
        "writer_lease_granted": False,
        "pr_authoring_allowed": False,
        "approval_authority": False,
        "autonomous_cycle_counted": False,
        "restoration_incident": positive_incident(restoration_incident) or None,
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }


def _restoration_incident(dispatch_path: Path | None) -> str:
    if dispatch_path is None:
        return ""
    try:
        dispatch = json.loads(dispatch_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(dispatch, Mapping):
        return ""
    restoration = dispatch.get("restoration")
    if not isinstance(restoration, Mapping):
        return ""
    return positive_incident(restoration.get("incident_id"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    route_cmd = sub.add_parser("route", help="route one worker run by admission evidence")
    route_cmd.add_argument("--provider", choices=PROVIDERS, required=True)
    route_cmd.add_argument("--admission", type=Path, required=True,
                           help="JSON receipt printed by engineering_provider_worker_admission.py")
    route_cmd.add_argument("--dispatch", type=Path,
                           help="optional .agent-handoff/dispatch.json for the exact target")
    route_cmd.add_argument("--output", type=Path, required=True)
    route_cmd.add_argument("--github-output", type=Path,
                           help="optional GITHUB_OUTPUT file for mode/blocked_by")
    args = parser.parse_args(argv)

    try:
        admission: Any = json.loads(args.admission.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        admission = {}
    receipt = route(
        provider=args.provider,
        admission=admission,
        restoration_incident=_restoration_incident(args.dispatch),
    )
    text = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding="utf-8")
    if args.github_output is not None:
        with args.github_output.open("a", encoding="utf-8") as handle:
            handle.write(f"mode={receipt['status']}\n")
            handle.write(f"blocked_by={receipt['blocked_by']}\n")
            handle.write(f"admission_status={receipt['admission_status']}\n")
    print(text, end="")
    if receipt["status"] == UNVERIFIED_HOLD:
        # Unexpected admission evidence is still a hard, typed stop.
        print(f"::error::INFERENCE_MODE_UNVERIFIED:{receipt['admission_code']}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
