"""Shared provider routing policy: one implementation for live shell and Python.

Offline, deterministic, can_execute=false. Verifies OpenAI credit/circuit
breaker and credential re-probe rules, Anthropic daily cap/credit/re-probe
rules, authorized Gemini fallback, CLI parity with the live dispatcher shell
and route_provider parity with the shared selector.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

ENGINE = Path(__file__).resolve().parent
ROOT = ENGINE.parents[1]
WORKFLOW = ROOT / ".github/workflows/wow-v17-engineering-provider-dispatcher.yml"
DISPATCH = ENGINE / "v17/engineering_autonomous_dispatch.py"
ROUTING = ENGINE / "v17/engineering_provider_routing.py"
sys.path.insert(0, str(ENGINE / "v17"))

import engineering_autonomous_dispatch as mod  # noqa: E402
import engineering_provider_routing as policy  # noqa: E402


def cli(command: str, state: object) -> dict:
    result = subprocess.run(
        [sys.executable, str(ROUTING), command, "--state-json", json.dumps(state)],
        cwd=ROOT, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def selection() -> dict:
    return {
        "state": "TARGET_SELECTED",
        "selected": {
            "incident_id": "1988",
            "lease_group": "P0_NBA_RESTORE",
            "can_execute": False,
            "terminal_authority": "V17_TERMINAL_REDUCER",
            "reason": "ELIGIBLE_RAPID_P0",
        },
    }


def test_shared_policy_is_the_only_live_routing_rule_set():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "engineering_provider_routing.py" in workflow
    assert '$routing_script" openai' in workflow
    assert '$routing_script" anthropic' in workflow
    assert "engineering_provider_failover.py circuit-breaker" not in workflow
    assert "credential-restored-primary-probe" not in workflow
    assert 'failure_age_minutes" -ge 1440' not in workflow
    assert "claude_daily_cap=2" not in workflow
    assert "gemini_backup_eligible" in workflow
    assert "ANTHROPIC_API_CREDIT_EXHAUSTED|" not in workflow
    assert "ANTHROPIC_API_BILLING_REQUIRED|ANTHROPIC_API_RATE_LIMITED" not in workflow
    dispatch = DISPATCH.read_text(encoding="utf-8")
    assert "from .engineering_provider_routing import" in dispatch
    for constant in ("OPENAI_CIRCUIT_BREAKER_MINUTES = 120",
                     "OPENAI_CREDIT_RECHECK_MINUTES = 60",
                     "ANTHROPIC_REPROBE_MINUTES = 1440",
                     "ANTHROPIC_DAILY_CAP = 2"):
        assert constant not in dispatch
    assert "ANTHROPIC_DAILY_CAP = 2" in ROUTING.read_text(encoding="utf-8")


def test_openai_persistent_quota_never_heals_and_never_probes():
    state = {"configured": True, "last_failure": {
        "code": "OPENAI_API_QUOTA_EXCEEDED", "age_minutes": 999999}}
    for result in (policy.evaluate_openai(state), cli("openai", state)):
        assert result["available"] is False
        assert result["reason"] == "CIRCUIT_BREAKER:OPENAI_API_QUOTA_EXCEEDED"
        assert result["breaker_active"] is True
        assert result["credential_probe"] is False
        assert result["can_execute"] is False
        assert result["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_openai_stale_key_missing_probes_only_after_recheck_interval():
    state = {"configured": True, "last_failure": {
        "code": "OPENAI_API_KEY_MISSING", "age_minutes": 60}}
    probe = policy.evaluate_openai(state)
    assert probe["available"] is True
    assert probe["reason"] == "CREDENTIAL_RESTORED_PRIMARY_PROBE:OPENAI_API_KEY_MISSING"
    assert cli("openai", state) == probe

    fresh = {"configured": True, "last_failure": {
        "code": "OPENAI_API_KEY_MISSING", "age_minutes": 59}}
    held = policy.evaluate_openai(fresh)
    assert held["available"] is False
    assert held["reason"] == "CIRCUIT_BREAKER:OPENAI_API_KEY_MISSING"
    assert cli("openai", fresh) == held

    no_key = {"configured": False, "last_failure": {
        "code": "OPENAI_API_KEY_MISSING", "age_minutes": 999}}
    assert policy.evaluate_openai(no_key)["reason"] == "CIRCUIT_BREAKER:OPENAI_API_KEY_MISSING"


def test_openai_transient_rate_limit_uses_120_minute_cooldown():
    cooling = policy.evaluate_openai({"configured": True, "last_failure": {
        "code": "OPENAI_API_RATE_LIMITED", "age_minutes": 30}})
    assert cooling["available"] is False
    assert cooling["reason"] == "CIRCUIT_BREAKER:OPENAI_API_RATE_LIMITED"
    elapsed = {"configured": True, "last_failure": {
        "code": "OPENAI_API_RATE_LIMITED", "age_minutes": 120}}
    assert policy.evaluate_openai(elapsed)["available"] is True
    assert cli("openai", elapsed) == policy.evaluate_openai(elapsed)


def test_anthropic_daily_cap_wins_before_credit_and_reprobe():
    capped = {"configured": True, "runs_today": 2, "daily_cap": 2,
              "last_failure": {"code": "ANTHROPIC_API_CREDIT_EXHAUSTED", "age_minutes": 5000}}
    result = policy.evaluate_anthropic(capped)
    assert result["available"] is False
    assert result["reason"] == "ANTHROPIC_DAILY_CAP_REACHED"
    assert result["daily_cap_reached"] is True
    assert cli("anthropic", capped) == result


def test_anthropic_credit_block_and_1440_minute_bounded_reprobe():
    blocked_state = {"configured": True, "runs_today": 1, "last_failure": {
        "code": "ANTHROPIC_API_CREDIT_EXHAUSTED", "age_minutes": 1439}}
    blocked = policy.evaluate_anthropic(blocked_state)
    assert blocked["available"] is False
    assert blocked["reason"] == "ANTHROPIC_CREDIT_BLOCKED:ANTHROPIC_API_CREDIT_EXHAUSTED"
    assert cli("anthropic", blocked_state) == blocked

    stale = {"configured": True, "runs_today": 1, "last_failure": {
        "code": "ANTHROPIC_API_CREDIT_EXHAUSTED", "age_minutes": 1440}}
    reprobe = policy.evaluate_anthropic(stale)
    assert reprobe["available"] is True
    assert reprobe["reason"] == "ANTHROPIC_BOUNDED_REPROBE:ANTHROPIC_API_CREDIT_EXHAUSTED"
    assert reprobe["reprobe"] is True
    assert cli("anthropic", stale) == reprobe


def test_anthropic_delivery_refusal_other_target_allows_retry():
    state = {"configured": True, "runs_today": 1, "last_failure": {
        "code": "ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE", "age_minutes": 5,
        "delivery_refusal_other_target": True}}
    result = policy.evaluate_anthropic(state)
    assert result["available"] is True
    assert result["reason"] == "ANTHROPIC_DELIVERY_REFUSAL_OTHER_TARGET"
    assert cli("anthropic", state) == result


def test_malformed_state_fails_closed_in_shared_policy_and_cli():
    for command, state in (
        ("openai", {"configured": "yes", "last_failure": None}),
        ("openai", {"configured": True, "last_failure": {"code": "bad", "age_minutes": 1}}),
        ("anthropic", {"configured": True, "runs_today": "0"}),
        ("anthropic", {"configured": True, "runs_today": 0,
                       "last_failure": {"code": "X", "age_minutes": -1}}),
    ):
        result = cli(command, state)
        assert result["available"] is False
        assert result["reason"].endswith("_STATE_UNVERIFIED") or result["reason"].endswith("_USAGE_UNVERIFIED")
        assert result["can_execute"] is False


def test_authorized_gemini_fallback_and_route_provider_parity():
    providers = {
        "openai": {"configured": True, "last_failure": {
            "code": "OPENAI_API_QUOTA_EXCEEDED", "age_minutes": 999999}},
        "anthropic": {"configured": True, "runs_today": 2, "daily_cap": 2},
        "gemini": {"authorized": True, "reason": "GEMINI_CANARY_HEALTHY"},
        "independent": {"authorized": True},
    }
    openai_state = policy.evaluate_openai(providers["openai"])
    anthropic_state = policy.evaluate_anthropic(providers["anthropic"])
    gemini_state = policy.evaluate_gemini(providers["gemini"])
    expected = policy.select_provider(
        openai_state, anthropic_state, gemini_state, independent_authorized=True,
    )
    routed = mod.route_provider(selection(), providers)
    for key in ("action", "provider", "reason", "independent_fallback_allowed"):
        assert routed[key] == expected[key]
    assert routed["action"] == "DISPATCH"
    assert routed["provider"] == "gemini"
    assert routed["reason"] == (
        "FALLBACK_GEMINI:CIRCUIT_BREAKER:OPENAI_API_QUOTA_EXCEEDED:"
        "GEMINI_CANARY_HEALTHY"
    )
    assert routed["can_execute"] is False
    assert routed["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_non_provider_openai_failure_holds_with_present_key():
    state = {"configured": True, "last_failure": {
        "code": "NON_PROVIDER_FAILURE", "age_minutes": 5}}
    expected = {
        "available": False,
        "reason": "OPENAI_NON_PROVIDER_FAILURE:NON_PROVIDER_FAILURE",
        "breaker_active": False,
        "credential_probe": False,
    }
    shared = policy.evaluate_openai(state)
    for key, value in expected.items():
        assert shared[key] == value
    cli_result = cli("openai", state)
    for key, value in expected.items():
        assert cli_result[key] == value
    assert cli_result["can_execute"] is False

    providers = {
        "openai": state,
        "anthropic": {"configured": False},
        "gemini": {"authorized": False},
        "independent": {"authorized": True},
    }
    routed = mod.route_provider(selection(), providers)
    assert routed["action"] == "SURVIVAL"
    assert routed["provider"] == "deterministic"
    assert routed["reason"] == (
        "NO_HEALTHY_ENGINEERING_PROVIDER_AVAILABLE:"
        "OPENAI=OPENAI_NON_PROVIDER_FAILURE:NON_PROVIDER_FAILURE;"
        "ANTHROPIC=ANTHROPIC_AUTH_MISSING;"
        "GEMINI=GEMINI_DISABLED_OR_UNAUTHORIZED"
    )
    assert routed["provider_states"]["openai"] == {
        "available": False,
        "reason": "OPENAI_NON_PROVIDER_FAILURE:NON_PROVIDER_FAILURE",
    }


def test_anthropic_gemini_backup_eligibility_is_shared_for_claude_failures():
    for code in ("ANTHROPIC_API_CREDIT_EXHAUSTED",
                 "ANTHROPIC_API_BILLING_REQUIRED",
                 "ANTHROPIC_API_RATE_LIMITED"):
        state = {"configured": True, "runs_today": 0, "last_failure": {
            "code": code, "age_minutes": 0}}
        result = policy.evaluate_anthropic(state)
        assert result["gemini_backup_eligible"] is True, code
        assert cli("anthropic", state) == result
    for code in ("ANTHROPIC_API_AUTH_FAILED",
                 "ANTHROPIC_API_UPSTREAM_UNAVAILABLE",
                 "ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE",
                 "NON_PROVIDER_FAILURE"):
        state = {"configured": True, "runs_today": 0, "last_failure": {
            "code": code, "age_minutes": 0}}
        result = policy.evaluate_anthropic(state)
        assert result["gemini_backup_eligible"] is False, code
        assert cli("anthropic", state) == result
    healthy = policy.evaluate_anthropic({"configured": True, "runs_today": 0})
    assert healthy["gemini_backup_eligible"] is False


def test_route_provider_matches_shared_anthropic_reprobe_decision():
    providers = {
        "openai": {"configured": False},
        "anthropic": {"configured": True, "runs_today": 1, "last_failure": {
            "code": "ANTHROPIC_API_CREDIT_EXHAUSTED", "age_minutes": 1440}},
        "gemini": {"authorized": False},
    }
    routed = mod.route_provider(selection(), providers)
    expected = policy.select_provider(
        policy.evaluate_openai(providers["openai"]),
        policy.evaluate_anthropic(providers["anthropic"]),
        policy.evaluate_gemini(providers["gemini"]),
    )
    assert routed["action"] == expected["action"] == "DISPATCH"
    assert routed["provider"] == expected["provider"] == "anthropic"
    assert routed["reason"] == expected["reason"]
    assert "ANTHROPIC_BOUNDED_REPROBE:ANTHROPIC_API_CREDIT_EXHAUSTED" in routed["reason"]
