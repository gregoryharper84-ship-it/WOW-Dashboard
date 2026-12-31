"""Negative-path static contract for quota-governed same-PR Claude fallback (#1688).

These tests run in the required governed backend shards. They never mint credentials,
authorize merges, modify model probabilities or execute a wager.
"""
from pathlib import Path

from tests.worker_workflow_view import job_steps, resolved_text

ROOT = Path(__file__).resolve().parents[2]
AUTO = ROOT / '.github/workflows/wow-v17-engineering-auto-repair.yml'
CLAUDE = ROOT / '.github/workflows/wow-v17-claude-engineering-worker.yml'


def test_fallback_requires_proven_provider_failure_before_claude_dispatch():
    s = AUTO.read_text()
    assert 'engineering_provider_failover.py classify' in s
    assert 'failover_eligible' in s
    assert 'if [ "${ANTHROPIC_AVAILABLE:-false}" = "true" ]' in s
    assert 'provider=anthropic' in s
    assert 'gh workflow run wow-v17-chatgpt-engineering-worker.yml' in s


def test_both_worker_routes_preserve_exact_incident_pr_and_head():
    s = AUTO.read_text()
    a = s[s.index('if [ "$provider" = "anthropic" ]; then'):]
    assert 'gh workflow run wow-v17-claude-engineering-worker.yml' in a
    assert a.count('-f repair_pr="$PR_NUMBER" -f repair_head_sha="$HEAD_SHA"') >= 2
    assert '-f target_incident="$incident" -f lease_group="$lease_group"' in a
    assert 'DISPATCH_HOLD_SUPERSEDED_REQUIRES_RECONCILIATION' in s


def test_claude_requires_exact_bound_app_pr_and_same_head():
    s=CLAUDE.read_text()
    for item in (
        'CLAUDE_REPAIR_TARGET_INCOMPLETE_OR_INVALID',
        'CLAUDE_REPAIR_TARGET_STALE_OR_UNTRUSTED',
        'CLAUDE_REPAIR_INCIDENT_MISMATCH',
        'CLAUDE_REPAIR_HEAD_MOVED',
        '.user.login == "wow-engineering[bot]"',
        '.draft == false',
        'git switch --detach "$REPAIR_SHA"',
        'engineering_fenced_mutation_cli.py',
        '--operation REPAIR_REF',
        '--repair-pr "$REPAIR_PR"',
        '--repair-sha "$REPAIR_SHA"',
    ):
        assert item in s, item
    assert "--force-with-lease" not in s
    assert "git push" not in s


def test_claude_resume_requires_exact_head_failed_check_evidence():
    s = resolved_text(CLAUDE)
    assert 'Require exact-head failed-check repair evidence' in s
    assert 'amrt_repair_binding.py verify-evidence' in s
    assert "if: steps.repair_target.outputs.bound == 'true'" in s
    # Re-check before the push, using the protected main checkout.
    assert s.count('verify-evidence') >= 2
    push = job_steps(CLAUDE, "deliver")["Deliver the exact implementation commit"]["run"]
    assert (push.index("CLAUDE_REPAIR_HEAD_MOVED") < push.index("amrt_repair_binding.py verify-evidence")
            < push.index("engineering_fenced_mutation_cli.py"))


def test_claude_cannot_create_second_pr_for_targeted_repair():
    s=resolved_text(CLAUDE)
    assert "if: steps.push.outcome == 'success' && steps.repair_target.outputs.bound != 'true'" in s
    assert '--operation CREATE_PR' in s
    assert '--non-draft' in s
    assert 'gh pr create' not in s
    assert 'ACTIONABLE_REPAIR_WRONG_PR' in s
    assert 'REPAIR_PR: ${{ steps.repair_target.outputs.pr_number }}' in s
    assert 'Repair artifact: PR #' in s


def test_no_model_or_execution_authority_added():
    s=CLAUDE.read_text(); a=AUTO.read_text()
    assert 'can_execute=false' in s
    assert 'DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS=true' in s
    assert 'can_execute=false' in a
    assert 'V17_TERMINAL_REDUCER' in s


# Real extraction contract; static string checks alone would not expose the
# formerly incompatible "Incident: #1688" and "Incident: `1688`" formats.
import pytest
from v17.engineering_incident_identity import exact_incident_id

@pytest.mark.parametrize("body", [
    "Incident: #1688", "Incident: `1688`", "Incident: 1688",
    "## P0 repair\nIncident: #1688\nChange-Class: B",
    "## Historical PR\nIncident: `1688`\nSafety: false",
])
def test_repair_ingress_accepts_all_valid_incident_formats(body):
    assert exact_incident_id(body) == "1688"

@pytest.mark.parametrize("body", [
    "", "Incident: #0", "Incident: #01688", "Incident: `#1688`",
    "Incident: #1688\nIncident: `823`", "Incident: 1688\nIncident: 1688",
    "Incident: #1688 injected", "Incident: 1688 #823",
    "Incidents: #1688", "Incident: #1688\rgarbage",
])
def test_repair_ingress_rejects_ambiguous_or_malformed_incident(body):
    with pytest.raises(ValueError):
        exact_incident_id(body)

def test_both_recovery_workflows_use_identical_strict_parser():
    auto = AUTO.read_text()
    claude = CLAUDE.read_text()
    executable = "python artifacts/wow-engine/v17/engineering_incident_identity.py"
    assert executable in auto and executable in claude
    assert "REPAIR_INCIDENT_MISSING_OR_AMBIGUOUS" in auto
    assert "CLAUDE_REPAIR_INCIDENT_MISSING_OR_AMBIGUOUS" in claude
    assert '"$incident" = "$TARGET_INCIDENT"' in claude
