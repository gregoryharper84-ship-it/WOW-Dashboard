"""Single source of provider admission policy for WOW V17 engineering dispatch.

All provider credit limits, Anthropic daily caps and bounded re-probe rules live
here. Both the live provider-dispatcher workflow (through the CLI) and
``engineering_autonomous_dispatch.route_provider`` (through the Python API) use
these functions, so the shell and tests cannot drift apart.

Evidence only: this module never dispatches, spends, writes GitHub or grants
execution authority. ``can_execute`` stays false and ``V17_TERMINAL_REDUCER``
remains the sole terminal authority.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from typing import Any, Mapping, Sequence

try:  # pragma: no cover - exercised by package and direct-script callers
    from .engineering_provider_failover import (
        OPENAI_FAILOVER_ELIGIBLE,
        circuit_breaker_active,
        credential_restored_primary_probe,
    )
except ImportError:  # direct script execution from artifacts/wow-engine/v17
    from engineering_provider_failover import (  # type: ignore
        OPENAI_FAILOVER_ELIGIBLE,
        circuit_breaker_active,
        credential_restored_primary_probe,
    )

CAN_EXECUTE = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
OPENAI_CIRCUIT_BREAKER_MINUTES = 120
OPENAI_CREDIT_RECHECK_MINUTES = 60
ANTHROPIC_REPROBE_MINUTES = 1440
ANTHROPIC_DAILY_CAP = 2
ANTHROPIC_GEMINI_BACKUP_CODES = frozenset({
    "ANTHROPIC_API_CREDIT_EXHAUSTED",
    "ANTHROPIC_API_BILLING_REQUIRED",
    "ANTHROPIC_API_RATE_LIMITED",
})
ANTHROPIC_CREDIT_CODES = ANTHROPIC_GEMINI_BACKUP_CODES | {
    "ANTHROPIC_API_AUTH_FAILED",
}
SAFE_CODE_RE = re.compile(r"^[A-Z0-9_]{1,80}$")


def _safe_code(value: Any, *, fallback: str = "UNVERIFIED") -> str:
    if isinstance(value, str) and SAFE_CODE_RE.fullmatch(value):
        return value
    return fallback


def _provider_failure(value: Any) -> tuple[str, float, bool] | None | bool:
    """Return (code, age_minutes, delivery_refusal_other_target).

    ``None`` means no failure. ``False`` means malformed/unverified state and
    every caller fails closed.
    """
    if value is None:
        return None
    if not isinstance(value, Mapping):
        return False
    code = value.get("code")
    age = value.get("age_minutes")
    delivery_other = value.get("delivery_refusal_other_target", False)
    if not isinstance(code, str) or not SAFE_CODE_RE.fullmatch(code):
        return False
    if isinstance(age, bool) or not isinstance(age, (int, float)) or age < 0:
        return False
    if type(delivery_other) is not bool:
        return False
    return code, float(age), delivery_other


def _result(provider: str, available: bool, reason: str, **fields: Any) -> dict[str, Any]:
    return {
        "provider": provider,
        "available": available,
        "reason": reason,
        "can_execute": CAN_EXECUTE,
        "terminal_authority": TERMINAL_AUTHORITY,
        **fields,
    }


def evaluate_openai(
    status: Any,
    *,
    cooldown_minutes: int = OPENAI_CIRCUIT_BREAKER_MINUTES,
    recheck_minutes: int = OPENAI_CREDIT_RECHECK_MINUTES,
) -> dict[str, Any]:
    """Evaluate OpenAI primary availability from an observed provider status.

    Persistent quota/billing/auth breakers do not heal with time. Only the
    bounded ``OPENAI_API_KEY_MISSING`` primary probe uses key presence plus the
    60-minute recheck interval. Transient provider failures use the 120-minute
    cooldown. A non-provider/non-failover failure holds closed with
    ``OPENAI_NON_PROVIDER_FAILURE:<code>`` even when a key is present.
    """
    if not isinstance(status, Mapping):
        return _result("openai", False, "OPENAI_STATE_UNVERIFIED",
                       state_verified=False, breaker_active=False, credential_probe=False)
    configured = status.get("configured")
    if type(configured) is not bool:
        return _result("openai", False, "OPENAI_STATE_UNVERIFIED",
                       state_verified=False, breaker_active=False, credential_probe=False)
    failure = _provider_failure(status.get("last_failure"))
    if failure is False:
        return _result("openai", False, "OPENAI_STATE_UNVERIFIED",
                       state_verified=False, breaker_active=False, credential_probe=False)
    code: str | None = None
    failure_eligible = False
    if failure is not None:
        code, age, _delivery_other = failure
        if code not in OPENAI_FAILOVER_ELIGIBLE:
            return _result(
                "openai", False, f"OPENAI_NON_PROVIDER_FAILURE:{code}",
                state_verified=True, breaker_active=False, credential_probe=False,
                code=code, failure_eligible=False,
            )
        failure_eligible = True
        if circuit_breaker_active(code, age_minutes=age, cooldown_minutes=cooldown_minutes):
            if credential_restored_primary_probe(
                code, openai_key_present=configured, age_minutes=age,
                credential_recheck_interval_minutes=recheck_minutes,
            ):
                return _result(
                    "openai", True, f"CREDENTIAL_RESTORED_PRIMARY_PROBE:{code}",
                    state_verified=True, breaker_active=True, credential_probe=True,
                    code=code, failure_eligible=True,
                )
            return _result(
                "openai", False, f"CIRCUIT_BREAKER:{code}",
                state_verified=True, breaker_active=True, credential_probe=False,
                code=code, failure_eligible=True,
            )
    if not configured:
        return _result(
            "openai", False, "OPENAI_API_KEY_MISSING",
            state_verified=True, breaker_active=False, credential_probe=False,
            code=code, failure_eligible=failure_eligible,
        )
    return _result(
        "openai", True, "OPENAI_PRIMARY_AVAILABLE",
        state_verified=True, breaker_active=False, credential_probe=False,
        code=code, failure_eligible=failure_eligible,
    )


def evaluate_anthropic(
    status: Any,
    *,
    daily_cap: int = ANTHROPIC_DAILY_CAP,
    reprobe_minutes: int = ANTHROPIC_REPROBE_MINUTES,
) -> dict[str, Any]:
    """Evaluate Anthropic secondary availability.

    Applies the 2-run UTC daily cap first, then credit/cooldown holds and the
    1,440-minute bounded re-probe. A verified delivery-only refusal for a
    different explicit incident permits one-shot retry; same/missing target and
    unverified failures stay held. Unreadable usage or malformed status fails
    closed.
    """
    if not isinstance(status, Mapping):
        return _result("anthropic", False, "ANTHROPIC_STATE_UNVERIFIED", state_verified=False)
    configured = status.get("configured")
    if type(configured) is not bool:
        return _result("anthropic", False, "ANTHROPIC_STATE_UNVERIFIED", state_verified=False)
    if not configured:
        return _result("anthropic", False, "ANTHROPIC_AUTH_MISSING", state_verified=True)
    cap = status.get("daily_cap", daily_cap)
    runs_today = status.get("runs_today")
    if (isinstance(cap, bool) or not isinstance(cap, int) or cap < 1
            or isinstance(runs_today, bool) or not isinstance(runs_today, int)
            or runs_today < 0):
        return _result("anthropic", False, "ANTHROPIC_USAGE_UNVERIFIED", state_verified=False)
    if runs_today >= cap:
        return _result(
            "anthropic", False, "ANTHROPIC_DAILY_CAP_REACHED",
            state_verified=True, daily_cap_reached=True, runs_today=runs_today,
            daily_cap=cap, reprobe=False, gemini_backup_eligible=False,
        )
    failure = _provider_failure(status.get("last_failure"))
    if failure is False:
        return _result("anthropic", False, "ANTHROPIC_STATE_UNVERIFIED", state_verified=False)
    if failure is not None:
        code, age, delivery_other = failure
        backup_eligible = code in ANTHROPIC_GEMINI_BACKUP_CODES
        if age >= reprobe_minutes:
            return _result(
                "anthropic", True, f"ANTHROPIC_BOUNDED_REPROBE:{code}",
                state_verified=True, daily_cap_reached=False, runs_today=runs_today,
                daily_cap=cap, reprobe=True, failure_code=code, failure_age_minutes=age,
                delivery_refusal_other_target=delivery_other,
                gemini_backup_eligible=backup_eligible,
            )
        if delivery_other:
            return _result(
                "anthropic", True, "ANTHROPIC_DELIVERY_REFUSAL_OTHER_TARGET",
                state_verified=True, daily_cap_reached=False, runs_today=runs_today,
                daily_cap=cap, reprobe=False, failure_code=code,
                failure_age_minutes=age, delivery_refusal_other_target=True,
                gemini_backup_eligible=backup_eligible,
            )
        if code in ANTHROPIC_CREDIT_CODES:
            reason = f"ANTHROPIC_CREDIT_BLOCKED:{code}"
        else:
            reason = f"ANTHROPIC_COOLDOWN_ACTIVE:{code}"
        return _result(
            "anthropic", False, reason,
            state_verified=True, daily_cap_reached=False, runs_today=runs_today,
            daily_cap=cap, reprobe=False, failure_code=code,
            failure_age_minutes=age, delivery_refusal_other_target=False,
            gemini_backup_eligible=backup_eligible,
        )
    return _result(
        "anthropic", True, "ANTHROPIC_SECONDARY_AVAILABLE",
        state_verified=True, daily_cap_reached=False, runs_today=runs_today,
        daily_cap=cap, reprobe=False, failure_code=None,
        delivery_refusal_other_target=False, gemini_backup_eligible=False,
    )


def evaluate_gemini(status: Any) -> dict[str, Any]:
    """Evaluate authorized Gemini fallback evidence supplied by the caller."""
    if isinstance(status, Mapping) and status.get("authorized") is True:
        reason = _safe_code(status.get("reason"), fallback="GEMINI_AUTHORIZED_BACKUP")
        if reason == "UNVERIFIED":
            reason = "GEMINI_AUTHORIZED_BACKUP"
        return _result("gemini", True, reason, state_verified=True)
    return _result("gemini", False, "GEMINI_DISABLED_OR_UNAUTHORIZED", state_verified=True)


def select_provider(
    openai_status: Mapping[str, Any],
    anthropic_status: Mapping[str, Any],
    gemini_status: Mapping[str, Any],
    *,
    independent_authorized: bool = False,
) -> dict[str, Any]:
    """Choose the provider for an already-selected target.

    Precedence is fixed: OpenAI primary, Anthropic fallback, authorized Gemini
    backup, deterministic survival. This is the single route-selection rule
    used by ``route_provider``.
    """
    openai_ok = openai_status.get("available") is True
    openai_reason = str(openai_status.get("reason") or "OPENAI_STATE_UNVERIFIED")
    anthropic_ok = anthropic_status.get("available") is True
    anthropic_reason = str(anthropic_status.get("reason") or "ANTHROPIC_STATE_UNVERIFIED")
    gemini_ok = gemini_status.get("available") is True
    gemini_reason = str(gemini_status.get("reason") or "GEMINI_DISABLED_OR_UNAUTHORIZED")
    provider_states = {
        "openai": {"available": openai_ok, "reason": openai_reason},
        "anthropic": {"available": anthropic_ok, "reason": anthropic_reason},
        "gemini": {"available": gemini_ok, "reason": gemini_reason},
        "independent": {"available": bool(independent_authorized)},
    }
    if openai_ok:
        reason = (openai_reason if openai_reason.startswith("CREDENTIAL_RESTORED")
                  else "OPENAI_PRIMARY_AVAILABLE")
        return {
            "action": "DISPATCH", "provider": "openai", "reason": reason,
            "independent_fallback_allowed": False, "provider_states": provider_states,
        }
    if anthropic_ok:
        suffix = ""
        if anthropic_reason.startswith("ANTHROPIC_BOUNDED_REPROBE:"):
            suffix = ":" + anthropic_reason
        return {
            "action": "DISPATCH", "provider": "anthropic",
            "reason": f"FALLBACK_ANTHROPIC:{openai_reason}{suffix}",
            "independent_fallback_allowed": False, "provider_states": provider_states,
        }
    if gemini_ok:
        return {
            "action": "DISPATCH", "provider": "gemini",
            "reason": f"FALLBACK_GEMINI:{openai_reason}:{gemini_reason}",
            "independent_fallback_allowed": False, "provider_states": provider_states,
        }
    reason = (
        "NO_HEALTHY_ENGINEERING_PROVIDER_AVAILABLE:"
        f"OPENAI={openai_reason};ANTHROPIC={anthropic_reason};GEMINI={gemini_reason}"
    )
    return {
        "action": "SURVIVAL", "provider": "deterministic", "reason": reason,
        "independent_fallback_allowed": bool(independent_authorized),
        "provider_generation_allowed": False, "deterministic_checks_allowed": True,
        "provider_states": provider_states,
    }


def _read_state(args: argparse.Namespace) -> Any:
    if getattr(args, "state_json", None):
        return json.loads(args.state_json)
    if getattr(args, "state", None):
        return json.loads(args.state.read_text(encoding="utf-8"))
    raise ValueError("STATE_REQUIRED")


def _add_state_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--state-json")
    group.add_argument("--state")


def _write(payload: Mapping[str, Any], output: str | None) -> None:
    text = json.dumps(payload, sort_keys=True)
    if output:
        from pathlib import Path
        Path(output).write_text(text + "\n", encoding="utf-8")
    print(text)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    openai_parser = sub.add_parser("openai")
    _add_state_args(openai_parser)
    openai_parser.add_argument("--output")

    anthropic_parser = sub.add_parser("anthropic")
    _add_state_args(anthropic_parser)
    anthropic_parser.add_argument("--output")

    gemini_parser = sub.add_parser("gemini")
    _add_state_args(gemini_parser)
    gemini_parser.add_argument("--output")

    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        state = _read_state(args)
        if args.command == "openai":
            result = evaluate_openai(state)
        elif args.command == "anthropic":
            result = evaluate_anthropic(state)
        else:
            result = evaluate_gemini(state)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        print(json.dumps({
            "available": False,
            "reason": "PROVIDER_STATE_UNVERIFIED",
            "detail": type(exc).__name__,
            "can_execute": CAN_EXECUTE,
            "terminal_authority": TERMINAL_AUTHORITY,
        }, sort_keys=True))
        return 2
    _write(result, args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
