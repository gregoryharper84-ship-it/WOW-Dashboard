"""Exercise the real overnight provider-routing shell with bounded offline fixtures.

No live providers, GitHub writes, deploys, or sporting model calls.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap

import pytest

ROOT = Path(__file__).resolve().parents[2]
DISPATCHER = ROOT / ".github/workflows/wow-v17-engineering-provider-dispatcher.yml"
PRIMARY = ROOT / ".github/workflows/wow-v17-chatgpt-engineering-worker.yml"


def _route(*, event="schedule", primary="failure", secondary="failure",
           anthro=True, openai=True, target="", claude_failure="delivery",
           last_incident="1150", receipt_fetch="ok", receipt_invalid="",
           artifact="", run_identity="", run_id="",
           breaker_code="OPENAI_API_QUOTA_EXCEEDED", breaker_age_minutes=999999,
           source_workflow="wow-v17-nightly-engineering-scan", claude_code="",
           claude_today="0", secondary_updated="", gemini=False, gemini_history="",
           claude_task="", claude_non_invoked=False):
    if not shutil.which("jq"):
        pytest.skip("Workflow shell fixture requires jq (present on GitHub Actions)")
    text = DISPATCHER.read_text()
    section = text.split("      - name: Resolve provider action", 1)[1]
    script = textwrap.dedent(section.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0])
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text("#!/usr/bin/env python3\nimport json\nimport os\nimport sys\nfrom pathlib import Path\n\nargs = sys.argv[1:]\nenv = os.environ\nrepo = \"test/repo\"\nrun_id = 901\nsha = \"a\" * 40\nname = \"wow-v17-dual-stream-receipt-901-1\"\nstamp = env.get(\"TEST_SECONDARY_UPDATED\") or __import__(\"datetime\").datetime.now(__import__(\"datetime\").timezone.utc).strftime(\"%Y-%m-%dT%H:%M:%SZ\")\ndef emit(value):\n    print(json.dumps(value))\n\nif args[:2] == [\"run\", \"list\"]:\n    workflow = args[args.index(\"--workflow\") + 1]\n    if \"chatgpt\" in workflow:\n        emit([{\"databaseId\": 900, \"conclusion\": env[\"TEST_PRIMARY\"], \"updatedAt\": \"2026-10-23T03:00:00Z\"}])\n    elif \"claude\" in workflow:\n        if \"--branch\" not in args or args[args.index(\"--branch\") + 1] != \"main\":\n            sys.exit(2)\n        if env[\"TEST_SECONDARY\"] == \"none\":\n            emit([])\n        else:\n            rid = \"../escape\" if env.get(\"TEST_RUN_ID\") == \"malicious\" else 901.5 if env.get(\"TEST_RUN_ID\") == \"float\" else run_id\n            emit([{\"databaseId\": rid, \"conclusion\": env[\"TEST_SECONDARY\"], \"updatedAt\": stamp}])\n    else:\n        sys.exit(3)\nelif args[:2] == [\"run\", \"view\"]:\n    if env.get(\"TEST_RECEIPT_INVALID\") == \"log\":\n        print(\"##[error]UNVERIFIED_DELIVERY\")\n    elif env.get(\"TEST_CLAUDE_TASK\") in (\"triage\", \"triage_provider\"):\n        print(f\"##[error]ACTIONABLE_REPAIR_TRIAGE_FAILED: incident={env.get('TEST_LAST_INCIDENT', '1951')}; triage outcome=failure.\")\n        if env.get(\"TEST_CLAUDE_TASK\") == \"triage_provider\":\n            print(\"##[error]Claude AI usage limit reached\")\n    else:\n        line = f\"##[error]ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE: incident={env.get('TEST_LAST_INCIDENT', '1150')}; triage repairable=false.\"\n        print(line)\n        if env.get(\"TEST_RECEIPT_INVALID\") == \"duplicate-log\":\n            print(line)\nelif args[:1] == [\"api\"]:\n    path = args[1]\n    if \"/actions/workflows/wow-v17-claude-engineering-worker.yml/runs?created=%3E%3D\" in path:\n        if env.get(\"TEST_CLAUDE_TODAY\") == \"api-fail\":\n            sys.exit(6)\n        n_today = int(env.get(\"TEST_CLAUDE_TODAY\") or 0)\n        emit({\"total_count\": n_today, \"workflow_runs\": [{\"id\": 1000 + i, \"status\": \"completed\"} for i in range(n_today)]})\n    elif path.endswith(\"/actions/runs/901/jobs?per_page=100\") or path.endswith(\"/actions/runs/901/attempts/1/jobs?per_page=100\"):\n        if env.get(\"TEST_RECEIPT_FETCH\") == \"api-fail\":\n            sys.exit(4)\n        names = [\n            (\"Verify Anthropic authentication\", \"success\"),\n            (\"Engineering Lead agent\", \"success\"),\n            (\"Research / Root-Cause Triage agent\", \"success\"),\n            (\"Normalize Triage packet\", \"success\"),\n            (\"Specialist diagnostic subagent\", \"success\"),\n            (\"Normalize specialist packet\", \"success\"),\n            (\"Implementation agent\", \"skipped\"),\n            (\"Enforce mutation safety gate\", \"skipped\"),\n            (\"Enforce actionable repair delivery\", \"failure\")\n        ]\n        steps = [{\"name\": n, \"status\": \"completed\", \"conclusion\": c} for n, c in names]\n        if env.get(\"TEST_CLAUDE_FAILURE\") == \"provider\":\n            steps[0][\"conclusion\"] = \"failure\"\n        if env.get(\"TEST_CLAUDE_NON_INVOKED\") == \"1\":\n            steps[0][\"conclusion\"] = \"skipped\"\n            steps[1][\"conclusion\"] = \"skipped\"\n            for s in steps[2:]:\n                s[\"conclusion\"] = \"skipped\"\n        if env.get(\"TEST_RECEIPT_INVALID\") == \"lease\":\n            steps[6][\"conclusion\"] = \"success\"\n        if env.get(\"TEST_RECEIPT_INVALID\") == \"incident\":\n            steps[8][\"conclusion\"] = \"success\"\n        job = {\"id\": 1, \"run_id\": 901, \"name\": \"WOW V17 Claude fallback engineering team\",\n               \"status\": \"completed\", \"conclusion\": \"failure\", \"steps\": steps}\n        if env.get(\"TEST_RECEIPT_INVALID\") == \"worker\":\n            job[\"name\"] = \"Unrelated workflow\"\n        items = [] if env.get(\"TEST_ARTIFACT\") == \"missing\" else [job, job] if env.get(\"TEST_ARTIFACT\") == \"duplicate\" else [job]\n        emit({\"total_count\": len(items), \"jobs\": items})\n    elif path.endswith(\"/actions/runs/901\"):\n        emit({\n            \"id\": run_id, \"repository\": {\"full_name\": repo},\n            \"path\": \".github/workflows/other.yml\" if env.get(\"TEST_RUN_IDENTITY\") == \"bad\" else \".github/workflows/wow-v17-claude-engineering-worker.yml\",\n            \"head_branch\": \"main\", \"event\": \"workflow_dispatch\",\n            \"status\": \"completed\", \"conclusion\": \"failure\",\n            \"head_sha\": sha, \"run_attempt\": 1, \"updated_at\": stamp\n        })\n    else:\n        sys.exit(5)\nelse:\n    sys.exit(8)\n")
        gh.chmod(0o755)
        python = bin_dir / "python"
        python.write_text(
            "#!/bin/sh\n"
            "case \"$*\" in *engineering_provider_routing.py*) exec /usr/bin/python3 \"$@\" ;; esac\n"
            "if [ \"$1\" = -c ]; then printf '%s\\n' \"${TEST_AGE_MINUTES:-5}\"; exit 0; fi\n"
            "if [ \"$1\" = - ]; then printf '%s\\n' \"${TEST_GEMINI_AGE:-2000}\"; exit 0; fi\n"
            "case \"$*\" in\n"
            "  *'provider-history-github'*)\n"
            "    [ \"${TEST_GEMINI_HISTORY:-}\" = ok ] || exit 31\n"
            "    printf '{\"status\":\"VERIFIED_PROVIDER_HISTORY\",\"run\":{\"status\":\"completed\",\"conclusion\":\"success\",\"updatedAt\":\"2026-01-01T00:00:00Z\"}}\\n' ;;\n"
            "  *' classify '*'--provider anthropic'*)\n"
            "    if [ -n \"${TEST_CLAUDE_CODE:-}\" ]; then\n"
            "      printf '{\"provider\":\"anthropic\",\"code\":\"%s\",\"failover_eligible\":false}\\n' \"$TEST_CLAUDE_CODE\"\n"
            "    elif [ \"$TEST_CLAUDE_TASK\" = triage ]; then\n"
            "      printf '{\"provider\":\"anthropic\",\"code\":\"ACTIONABLE_REPAIR_TRIAGE_FAILED\",\"provider_signal\":null,\"disposition\":\"UNRESOLVED_TYPED_FAILURE\",\"failover_eligible\":false}\\n'\n"
            "    elif [ \"$TEST_CLAUDE_TASK\" = triage_provider ]; then\n"
            "      printf '{\"provider\":\"anthropic\",\"code\":\"ACTIONABLE_REPAIR_TRIAGE_FAILED\",\"provider_signal\":\"ANTHROPIC_API_RATE_LIMITED\",\"disposition\":\"UNRESOLVED_TYPED_FAILURE\",\"failover_eligible\":false}\\n'\n"
            "    elif [ \"$TEST_CLAUDE_FAILURE\" = delivery ]; then\n"
            "      printf '{\"provider\":\"anthropic\",\"code\":\"ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE\",\"provider_signal\":null,\"disposition\":\"UNRESOLVED_TYPED_FAILURE\",\"failover_eligible\":false}\\n'\n"
            "    else\n"
            "      printf '{\"provider\":\"anthropic\",\"code\":\"ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE\",\"provider_signal\":\"ANTHROPIC_API_RATE_LIMITED\",\"disposition\":\"UNRESOLVED_TYPED_FAILURE\",\"failover_eligible\":false}\\n'\n"
            "    fi ;;\n"
            "  *' classify '*)\n"
            "    code=${TEST_BREAKER_CODE:-OPENAI_API_QUOTA_EXCEEDED}\n"
            "    printf '{\"code\":\"%s\",\"failover_eligible\":true}\\n' \"$code\" ;;\n"
            "  *' circuit-breaker '*) printf '{\"active\":true}\\n' ;;\n"
            "  *' credential-restored-primary-probe '*)\n"
            "    age=${TEST_AGE_MINUTES:-999999}\n"
            "    prev=\"\"\n"
            "    for arg in \"$@\"; do\n"
            "      [ \"$prev\" = \"--age-minutes\" ] && age=$arg\n"
            "      prev=$arg\n"
            "    done\n"
            "    if echo \"$*\" | grep -q 'OPENAI_API_KEY_MISSING' && echo \"$*\" | grep -q 'true' && awk \"BEGIN{exit !(${age:-0} >= 60)}\"; then\n"
            "      printf '{\"allowed\":true}\n'\n"
            "    else\n"
            "      printf '{\"allowed\":false}\n'\n"
            "    fi ;;\n"
            "  *) exit 30 ;;\n"
            "esac\n"
        )
        python.chmod(0o755)
        output = root / "github-output"
        output.touch()
        env = dict(
            os.environ,
            PATH=str(bin_dir) + ":" + os.environ["PATH"],
            RUNNER_TEMP=str(root),
            GITHUB_OUTPUT=str(output),
            GITHUB_REPOSITORY="test/repo",
            GITHUB_RUN_ID="999",
            EVENT_NAME=event,
            SOURCE_WORKFLOW=source_workflow if event == "workflow_run" else "",
            SOURCE_RUN_ID="777" if event == "workflow_run" else "",
            SOURCE_CONCLUSION="failure" if event == "workflow_run" else "",
            SOURCE_DISPLAY_TITLE="",
            FORCE_PROVIDER="auto",
            MANUAL_REASON="",
            MANUAL_TARGET_INCIDENT=target,
            MANUAL_LEASE_GROUP="",
            OPENAI_API_KEY="test-key" if openai else "",
            ANTHROPIC_API_KEY="test-key" if anthro else "",
            CLAUDE_CODE_OAUTH_TOKEN="",
            TEST_PRIMARY=primary,
            TEST_SECONDARY=secondary,
            TEST_CLAUDE_FAILURE=claude_failure,
            TEST_CLAUDE_TASK=claude_task,
            TEST_CLAUDE_NON_INVOKED="1" if claude_non_invoked else "",
            TEST_LAST_INCIDENT=last_incident,
            TEST_RECEIPT_FETCH=receipt_fetch,
            TEST_RECEIPT_INVALID=receipt_invalid,
            TEST_ARTIFACT=artifact,
            TEST_RUN_IDENTITY=run_identity,
            TEST_RUN_ID=run_id,
            TEST_BREAKER_CODE=breaker_code,
            TEST_AGE_MINUTES=str(breaker_age_minutes),
            TEST_CLAUDE_CODE=claude_code,
            TEST_CLAUDE_TODAY=claude_today,
            TEST_SECONDARY_UPDATED=secondary_updated,
            TEST_GEMINI_HISTORY=gemini_history,
            GEMINI_ENGINEERING_ENABLED="true" if gemini else "",
            GEMINI_SPEND_CAP_CONFIRMED="true" if gemini else "",
            GEMINI_AUTO_ROUTING_ENABLED="",
        )
        proc = subprocess.run(["bash", "-c", script], cwd=ROOT, env=env,
                              capture_output=True, text=True, timeout=20)
        assert proc.returncode == 0, proc.stderr
        receipt = json.loads((root / "provider-route.json").read_text())
        assert receipt["can_execute"] is False
        assert receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"
        return receipt


def test_scheduled_quota_without_secondary_uses_credit_free_survival():
    receipt = _route(anthro=False)
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")
    assert "CIRCUIT_BREAKER:OPENAI_API_QUOTA_EXCEEDED" in receipt["reason"]


def test_key_missing_breaker_with_restored_secret_probes_primary_without_secondary():
    """B02: stale KEY_MISSING must not deadlock once OPENAI_API_KEY is present."""
    receipt = _route(
        anthro=False,
        openai=True,
        breaker_code="OPENAI_API_KEY_MISSING",
    )
    assert (receipt["action"], receipt["provider"]) == ("DISPATCH", "openai")
    assert "CREDENTIAL_RESTORED_PRIMARY_PROBE:OPENAI_API_KEY_MISSING" in receipt["reason"]


def test_key_missing_probe_prefers_primary_over_healthy_secondary():
    """A restored key must probe primary, not mask the fix with a fallback."""
    receipt = _route(
        anthro=True,
        openai=True,
        secondary="success",
        breaker_code="OPENAI_API_KEY_MISSING",
    )
    assert (receipt["action"], receipt["provider"]) == ("DISPATCH", "openai")
    assert "CREDENTIAL_RESTORED_PRIMARY_PROBE:OPENAI_API_KEY_MISSING" in receipt["reason"]


def test_fresh_key_missing_breaker_does_not_probe_even_with_a_present_key():
    """The 60-minute interval is enforced in the dispatcher, not only the supervisor."""
    receipt = _route(
        anthro=True,
        openai=True,
        secondary="success",
        breaker_code="OPENAI_API_KEY_MISSING",
        breaker_age_minutes=5,
    )
    assert (receipt["action"], receipt["provider"]) == ("DISPATCH", "anthropic")
    assert "CREDENTIAL_RESTORED_PRIMARY_PROBE" not in receipt["reason"]


def test_key_missing_breaker_without_secret_stays_survival():
    receipt = _route(
        anthro=False,
        openai=False,
        breaker_code="OPENAI_API_KEY_MISSING",
    )
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")
    assert "CIRCUIT_BREAKER:OPENAI_API_KEY_MISSING:SECONDARY_UNAVAILABLE_OR_FAILED" in receipt["reason"]


def test_auth_failed_breaker_prefers_healthy_secondary_over_present_key():
    """AUTH_FAILED + nonempty key must not bypass secondary (Codex P2)."""
    receipt = _route(
        anthro=True,
        openai=True,
        secondary="success",
        breaker_code="OPENAI_API_AUTH_FAILED",
    )
    assert (receipt["action"], receipt["provider"]) == ("DISPATCH", "anthropic")
    assert "CIRCUIT_BREAKER:OPENAI_API_AUTH_FAILED" in receipt["reason"]
    assert "CREDENTIAL_RESTORED_PRIMARY_PROBE" not in receipt["reason"]


def test_auth_failed_breaker_without_secondary_stays_survival_despite_key():
    receipt = _route(
        anthro=False,
        openai=True,
        breaker_code="OPENAI_API_AUTH_FAILED",
    )
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")
    assert "CIRCUIT_BREAKER:OPENAI_API_AUTH_FAILED:SECONDARY_UNAVAILABLE_OR_FAILED" in receipt["reason"]


def test_scheduled_quota_does_not_retry_failed_claude():
    receipt = _route(anthro=True, secondary="failure")
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")
    assert receipt["reason"].endswith("SECONDARY_UNAVAILABLE_OR_FAILED")


def test_scheduled_quota_uses_successfully_recovered_secondary():
    receipt = _route(anthro=True, secondary="success")
    assert (receipt["action"], receipt["provider"]) == ("DISPATCH", "anthropic")


def test_first_secondary_attempt_allowed_when_no_history():
    receipt = _route(anthro=True, secondary="none")
    assert (receipt["action"], receipt["provider"]) == ("DISPATCH", "anthropic")


def test_successful_primary_run_reopens_normal_dispatch():
    receipt = _route(primary="success", secondary="failure")
    assert (receipt["action"], receipt["provider"]) == ("DISPATCH", "openai")


def test_nightly_scan_routes_as_fresh_intake_not_a_provider_failure():
    receipt = _route(event="workflow_run", anthro=False)
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")
    assert "UNKNOWN_ENGINEERING_WORKFLOW_FAILURE" not in receipt["reason"]


def test_only_dispatcher_owns_automatic_primary_entrypoint():
    worker = PRIMARY.read_text()
    dispatch = DISPATCHER.read_text()
    worker_triggers = worker.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    dispatch_triggers = dispatch.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert "workflow_dispatch:" in worker_triggers
    assert "  schedule:" not in worker_triggers
    assert "  workflow_run:" not in worker_triggers
    assert 'cron: "17 * * * *"' in dispatch_triggers
    assert "wow-v17-nightly-engineering-scan" in dispatch_triggers
    assert "wow-v17-chatgpt-engineering-worker" in dispatch_triggers
    assert "wow-v17-claude-engineering-worker" in dispatch_triggers
    assert "wow-v17-gemini-engineering-worker" in dispatch_triggers
    secondary = dispatch.split("secondary_usable()", 1)[1].split("gemini_child_held()", 1)[0]
    assert "--branch main --status completed" in secondary


def test_delivery_only_failed_claude_allows_a_different_exact_target():
    receipt = _route(secondary="failure", target="1021")
    assert (receipt["action"], receipt["provider"]) == ("DISPATCH", "anthropic")


def test_failed_claude_requires_explicit_target_for_one_shot_retry():
    receipt = _route(secondary="failure", target="")
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")


def test_provider_failure_still_blocks_new_target():
    receipt = _route(secondary="failure", target="1021", claude_failure="provider")
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")


def test_unverifiable_job_api_still_blocks_new_target():
    receipt = _route(secondary="failure", target="1021", receipt_fetch="api-fail")
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")


def test_cancelled_claude_is_never_treated_as_recovered():
    receipt = _route(secondary="cancelled", target="1021")
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")

def test_native_job_api_failure_blocks():
    assert _route(secondary="failure", target="1021", receipt_fetch="api-fail")["provider"] == "deterministic"


def test_missing_or_duplicate_native_job_blocks():
    for artifact in ("missing", "duplicate"):
        assert _route(secondary="failure", target="1021", artifact=artifact)["provider"] == "deterministic"


def test_invalid_native_job_step_outcome_or_job_identity_blocks():
    for invalid in ("worker", "lease", "incident"):
        assert _route(secondary="failure", target="1021", receipt_invalid=invalid)["provider"] == "deterministic"


def test_wrong_workflow_run_identity_blocks():
    assert _route(secondary="failure", target="1021", run_identity="bad")["provider"] == "deterministic"


def test_run_ids_must_be_positive_integers():
    for invalid in ("malicious", "float"):
        assert _route(secondary="failure", target="1021", run_id=invalid)["provider"] == "deterministic"


def test_missing_explicit_target_remains_held_after_task_only_failure():
    assert _route(secondary="failure", target="")["provider"] == "deterministic"

def test_same_incident_is_never_retried_after_delivery_only_failure():
    receipt = _route(secondary="failure", target="1150", last_incident="1150")
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")


def test_unique_emitted_delivery_incident_is_mandatory():
    for bad in ("log", "duplicate-log"):
        receipt = _route(secondary="failure", target="1021", receipt_invalid=bad)
        assert receipt["provider"] == "deterministic"


# --- #1021 (2026-12-09): subscription Claude route, daily cap, Gemini backup ---

def test_stale_claude_failure_reprobes_without_explicit_target():
    """A failed Claude run >= 24h old must not hold the subscription route forever."""
    receipt = _route(secondary="failure", target="", secondary_updated="2026-10-23T07:39:30Z")
    assert (receipt["action"], receipt["provider"]) == ("DISPATCH", "anthropic")


def test_fresh_claude_failure_still_needs_explicit_target():
    receipt = _route(secondary="failure", target="")
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")


def test_daily_cap_blocks_third_claude_run_even_when_healthy():
    for today in ("2", "5"):
        receipt = _route(secondary="success", claude_today=today)
        assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")
    assert _route(secondary="success", claude_today="1")["provider"] == "anthropic"


def test_daily_cap_also_bounds_stale_reprobe():
    receipt = _route(secondary="failure", secondary_updated="2026-10-23T07:39:30Z", claude_today="2")
    assert receipt["provider"] == "deterministic"


def test_unreadable_daily_count_fails_closed():
    assert _route(secondary="success", claude_today="api-fail")["provider"] == "deterministic"


def _claude_failed(code, **kw):
    return _route(event="workflow_run", source_workflow="wow-v17-claude-engineering-worker",
                  claude_code=code, **kw)


def test_claude_quota_failure_routes_to_gemini_backup():
    for code in ("ANTHROPIC_API_CREDIT_EXHAUSTED", "ANTHROPIC_API_BILLING_REQUIRED",
                 "ANTHROPIC_API_RATE_LIMITED"):
        receipt = _claude_failed(code, gemini=True, gemini_history="ok")
        assert (receipt["action"], receipt["provider"]) == ("DISPATCH", "gemini"), code
        assert receipt["reason"].startswith(f"{code}:GEMINI_BACKUP_AFTER_CLAUDE_QUOTA")
        assert receipt["independent_fallback_allowed"] is False


def test_gemini_backup_requires_enable_spend_cap_and_healthy_history():
    for kw in ({"gemini": False, "gemini_history": "ok"},
               {"gemini": True, "gemini_history": ""}):
        receipt = _claude_failed("ANTHROPIC_API_CREDIT_EXHAUSTED", **kw)
        assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")
        assert receipt["independent_fallback_allowed"] is True


def test_gemini_backup_respects_24_hour_cost_circuit():
    import os as _os
    _os.environ["TEST_GEMINI_AGE"] = "60"
    try:
        receipt = _claude_failed("ANTHROPIC_API_RATE_LIMITED", gemini=True, gemini_history="ok")
    finally:
        del _os.environ["TEST_GEMINI_AGE"]
    assert receipt["provider"] == "deterministic"


def test_non_quota_claude_failure_never_uses_gemini_backup():
    for code in ("ANTHROPIC_API_AUTH_FAILED", "ANTHROPIC_API_UPSTREAM_UNAVAILABLE",
                 "ACTIONABLE_REPAIR_TRIAGE_NOT_REPAIRABLE"):
        receipt = _claude_failed(code, gemini=True, gemini_history="ok")
        assert receipt["provider"] == "deterministic", code


def test_subscription_usage_limit_text_is_a_typed_quota_hold():
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent / "v17"))
    from engineering_provider_failover import classify_provider_failure
    for text in ("Claude AI usage limit reached|1765300000",
                 "5-hour limit reached ∙ resets 3pm", "Weekly limit reached"):
        assert classify_provider_failure("anthropic", text).code == "ANTHROPIC_API_RATE_LIMITED"


def test_secondary_route_receipt_records_decision_and_evidence_on_success():
    receipt = _route(secondary="success")
    assert (receipt["action"], receipt["provider"]) == ("DISPATCH", "anthropic")
    assert receipt["secondary_decision"] == "ALLOW:PRIOR_RUN_SUCCESS"
    assert receipt["secondary_evidence"]["run_id"] == 901
    assert receipt["secondary_evidence"]["evidence"] == "CLAUDE_PRIOR_RUN_SUCCESS"
    assert receipt["can_execute"] is False
    assert receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_non_provider_triage_failure_allows_route_and_records_exact_evidence():
    receipt = _route(secondary="failure", target="2749", claude_task="triage",
                     last_incident="1951")
    assert (receipt["action"], receipt["provider"]) == ("DISPATCH", "anthropic")
    assert receipt["secondary_decision"] == "ALLOW:NON_PROVIDER_TASK_FAILURE"
    evidence = receipt["secondary_evidence"]
    assert evidence["run_id"] == 901
    assert evidence["run_attempt"] == 1
    assert evidence["head_sha"] == "a" * 40
    assert evidence["auth_step"] == "success"
    assert evidence["lead_step"] == "success"
    assert evidence["code"] == "ACTIONABLE_REPAIR_TRIAGE_FAILED"
    assert evidence["provider_signal"] is None
    assert evidence["disposition"] == "UNRESOLVED_TYPED_FAILURE"
    assert "TASK_INCIDENT=1951:TARGET=2749" in evidence["evidence"]


def test_provider_signal_with_task_code_still_holds_and_records_evidence():
    receipt = _route(secondary="failure", target="2749", claude_task="triage_provider",
                     last_incident="1951")
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")
    assert receipt["secondary_decision"] == "HELD:PROVIDER_FAILURE_POLICY"
    evidence = receipt["secondary_evidence"]
    assert evidence["code"] == "ANTHROPIC_API_RATE_LIMITED"
    assert evidence["provider_signal"] == "ANTHROPIC_API_RATE_LIMITED"
    assert evidence["auth_step"] == "success"
    assert evidence["lead_step"] == "success"


def test_non_invoked_hold_receipt_has_no_stale_provider_policy():
    receipt = _route(secondary="failure", target="2749", claude_non_invoked=True)
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")
    assert receipt["secondary_decision"] == "HELD:NON_INVOKED_ADMISSION_HOLD"
    evidence = receipt["secondary_evidence"]
    assert evidence["auth_step"] == "skipped"
    assert evidence["lead_step"] == "skipped"
    assert evidence["code"] is None
    assert evidence["provider_signal"] is None


def test_provider_failure_route_records_policy_hold_evidence():
    receipt = _route(secondary="failure", target="1021", claude_failure="provider")
    assert (receipt["action"], receipt["provider"]) == ("SURVIVAL", "deterministic")
    assert receipt["secondary_decision"] == "HELD:PROVIDER_FAILURE_POLICY"
    evidence = receipt["secondary_evidence"]
    assert evidence["run_id"] == 901
    assert evidence["code"] == "ANTHROPIC_API_RATE_LIMITED"
    assert evidence["auth_step"] == "failure"
    assert evidence["lead_step"] == "success"
