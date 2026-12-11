import re
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
LOOP = ROOT / ".github/workflows/wow-v17-24h-engineering-closure-loop.yml"
WORKER = ROOT / ".github/workflows/wow-v17-chatgpt-engineering-worker.yml"
SUPPORT = ROOT / ".github/workflows/wow-v17-engineering-specialist-support.yml"
EXPERIMENT = ROOT / ".github/workflows/wow-v17-model-improvement-experiment.yml"
PRODUCT = ROOT / ".github/workflows/wow-v17-golden-product-acceptance.yml"
IMPACT = ROOT / ".github/workflows/wow-v17-change-impact-gate.yml"
SPECIALISTS = ROOT / ".agents/skills/wow-engineering-specialist-subagents/SKILL.md"


def _text(path: Path) -> str:
    return path.read_text()


def _assert_experiment_merge_handoff_contract(text: str) -> None:
    assert "wow-v17-morning-green-continuation.yml" in text
    assert "gh pr merge" not in text, "experiment PRs must use the serialized merge coordinator"


def test_24h_loop_runs_hourly_and_advances_real_work() -> None:
    text = _text(LOOP)
    assert 'cron: "47 * * * *"' in text
    assert "push:" in text
    assert "branches: [main]" in text
    assert "wow-v17-morning-green-continuation.yml" in text
    assert "wow-v17-release-resume-agent.yml" in text
    assert "P0 planner runs independently every 15 minutes" in text
    assert "wow-v17-engineering-provider-dispatcher.yml" in text
    assert "wow-v17-golden-product-acceptance.yml" in text
    assert "wow-v17-model-improvement-experiment.yml" in text
    assert "wow-v17-nightly-engineering-scan.yml" in text
    assert "finish existing work before starting new work" in text
    assert "can_execute: false" in text


def test_24h_loop_prioritizes_product_reliability_before_model_improvement() -> None:
    text = _text(LOOP)
    repair_pr = text.index('action="RESUME_REPAIR_PR"')
    release = text.index('action="VERIFY_RELEASE"')
    repair = text.index('action="REQUEST_ADMITTED_REPAIR"')
    product = text.index('action="VERIFY_PRODUCT"')
    experiment = text.index('action="RESUME_EXPERIMENT_PR"')
    improve = text.index('action="IMPROVE_MODEL"')
    assert repair_pr < release < repair < product < experiment < improve
    assert 'product_health" != "PASS"' in text
    assert "no discretionary model research while golden user journey is not PASS" in text
    assert 'elif [ "$product_health" != "PASS" ]; then' in text
    assert 'Golden user journey is not PASS; run independent product acceptance before discretionary model research.' in text
    assert "manifest-backed P0 planner runs independently every 15 minutes" in text
    assert "no duplicate provider request" in text


def test_continuation_selector_never_hands_off_draft_prs() -> None:
    text = _text(LOOP)
    assert text.count("select(.draft == false)") >= 2
    assert 'contains("Morning-Green-Autonomous: true")' in text
    assert 'contains("Model-Experiment-Autonomous: true")' in text


def test_repair_pr_base_drift_is_revalidated_in_place_without_pr_recreation() -> None:
    text = _text(LOOP)
    resume = text.split("- name: Resume autonomous repair PR", 1)[1].split(
        "- name: Resume release verification", 1
    )[0]
    assert "mergeable_state=$(jq -r" in resume
    assert '.mergeable_state // "unknown"' in resume
    assert '[ "$mergeable_state" = "behind" ]' in resume
    assert "REVALIDATE_IN_PLACE" in resume
    assert '"/repos/${GITHUB_REPOSITORY}/pulls/${PR_NUMBER}/update-branch"' in resume
    assert '-f expected_head_sha="$head_sha"' in resume
    assert "Same PR preserved" in resume
    assert "stale certification is not dispatched" in resume
    assert "gh pr close" not in resume
    assert "create_pull_request" not in resume


def test_real_merge_conflict_preserves_same_pr_and_fails_closed() -> None:
    text = _text(LOOP)
    resume = text.split("- name: Resume autonomous repair PR", 1)[1].split(
        "- name: Resume release verification", 1
    )[0]
    assert '[ "$mergeable_state" = "dirty" ]' in resume
    assert "BLOCKED_WITH_EXACT_REASON" in resume
    assert "RESTACK_SAME_PR is required" in resume
    assert "do not close, supersede, or recreate it" in resume


def test_open_experiment_pr_is_actively_advanced_only_after_product_health_pass() -> None:
    text = _text(LOOP)
    assert "Resume governed model-experiment PR" in text
    assert 'elif [ -n "$experiment_pr" ] && [ "$frontier_allowed" = "true" ]; then' in text
    assert text.index('product_health" != "PASS"') < text.index('elif [ -n "$experiment_pr" ] && [ "$frontier_allowed" = "true" ]; then')
    _assert_experiment_merge_handoff_contract(text)
    assert 'repair_pr="$PR_NUMBER"' in text
    assert "Failed experiment CI routed to bounded ChatGPT experiment repair." in text
    assert "Experiment PR escaped non-serving boundary" in text


def test_golden_product_acceptance_never_infers_pass_from_backend_health() -> None:
    text = _text(PRODUCT)
    assert "Independent golden product acceptance" in text
    assert "backend/CI success alone can never produce USER_JOURNEY_HEALTH=PASS" in text
    assert "engineering_effectiveness.py health" in text
    assert "WOW_BETTING_ENGINE" in text
    assert "scoreWowPickRequest" in text
    assert "can_execute: false" in text


def test_change_impact_gate_runs_adjacent_contract_regressions() -> None:
    text = _text(IMPACT)
    assert "engineering_effectiveness.py impact" in text
    assert "WORKFLOW_HANDOFF_ACCEPTANCE" in text
    assert "GPT_EDITOR_SYNC_ACCEPTANCE" in text
    assert "FULL_SLATE_PRODUCTION_ACCEPTANCE" in text
    assert "EXACT_SHA_RENDER_VERIFICATION" in text
    assert "GOLDEN_BACKEND_ACCEPTANCE" in text
    assert "Repository CI does not satisfy" in text


def test_model_improvement_is_non_serving_and_path_guarded() -> None:
    text = _text(EXPERIMENT)
    assert "MODEL_IMPROVEMENT_EXPERIMENT_AGENT" in text
    assert "actual evidence-backed model-improvement work, not a narrative status report" in text
    assert "artifacts/wow-engine/v17/experiments/*" in text
    assert "Experiment escaped non-serving boundary" in text
    assert "Production-Behavior-Change: false" in text
    assert "Class-C-Promotion: false" in text
    assert "production_change: false" in text
    assert "can_execute=false" in text
    assert "OPENAI_API_KEY" in text
    assert "Claude" not in text
    assert "ANTHROPIC" not in text


def test_model_experiment_requires_tests_regression_and_repair_mode() -> None:
    text = _text(EXPERIMENT)
    assert "repair_pr:" in text
    assert 'echo "mode=repair"' in text
    assert "Experiment repair run produced no corrective change." in text
    assert "python -m pytest -q artifacts/wow-engine/v17/experiments" in text
    assert "python -m pytest -q artifacts/wow-engine" in text
    assert "wow-v17-morning-green-continuation.yml" in text
    assert "gh pr merge" not in text
    _assert_experiment_merge_handoff_contract(_text(LOOP))


def test_new_workflows_parse_as_yaml() -> None:
    assert yaml.safe_load(LOOP.read_text())["name"] == "wow-v17-24h-engineering-closure-loop"
    assert yaml.safe_load(WORKER.read_text())["name"] == "wow-v17-chatgpt-engineering-worker"
    assert yaml.safe_load(SUPPORT.read_text())["name"] == "wow-v17-engineering-specialist-support"
    assert yaml.safe_load(EXPERIMENT.read_text())["name"] == "wow-v17-model-improvement-experiment"
    assert yaml.safe_load(PRODUCT.read_text())["name"] == "wow-v17-golden-product-acceptance"
    assert yaml.safe_load(IMPACT.read_text())["name"] == "wow-v17-change-impact-gate"


def test_closure_controller_has_hard_wip_and_golden_journeys() -> None:
    team = _text(ROOT / "artifacts/wow-engine/v17/engineering_agent_team.py")
    assert 'TEAM_VERSION = "5.1"' in team
    assert "MAX_ACTIVE_PRODUCT_RECOVERY = 1" in team
    assert "MAX_ACTIVE_SUPPORTING_INVESTIGATION = 1" in team
    assert "ALL_SPORTS_PROPS" in team
    assert "ALL_SPORTS_ML_WINNERS" in team
    assert "ALL_SPORTS_SPREADS" in team
    assert "ALL_SPORTS_TEAM_MARKETS" in team
    assert "ALL_SPORTS_UPSETS" in team
    assert "validate_closure_record" in team
    assert "closure_wip" in team
    assert "SPECIALIST_SUBAGENTS" in team
    assert "select_support_subagent" in team
    assert "LIFECYCLE_CONTROLLER_AGENT" in team
    assert "QUEUE_STEWARD_AGENT" in team
    assert "RELEASE_VERIFICATION_OWNER_AGENT" in team
    assert "validate_lifecycle_classification" in team


def test_engineering_worker_invokes_specialist_before_implementation() -> None:
    text = _text(WORKER)
    route = text.index("Route specialist subagent")
    specialist = text.index("Specialist diagnostic subagent")
    implementation = text.index("Implementation agent")
    assert route < specialist < implementation
    assert "engineering_agent_team.py support-route" in text
    assert "wow-engineering-specialist-subagents/SKILL.md" in text
    assert "hypothesis == 'CONFIRMED'" in text
    assert "hypothesis == 'NARROWED'" in text
    assert "single implementation lease" in text
    assert SPECIALISTS.exists()


def test_specialist_support_workflow_keeps_external_waits_productive() -> None:
    text = _text(SUPPORT)
    assert 'cron: "32 * * * *"' in text
    assert "wow-v17-engineering-specialist-support" in text
    assert "support-route" in text
    assert "CI_PENDING" in text
    assert "MERGE_PENDING" in text
    assert "DEPLOYMENT_PENDING" in text
    assert "EXTERNAL_WAIT" in text
    assert "permission_profile: \":read-only\"" in text
    assert "support_only:true" in text.replace(" ", "")
    assert "implementation_lease:false" in text.replace(" ", "")
    assert "contents: read" in text
    assert "pull-requests: read" in text
    assert "contents: write" not in text
    assert "pull-requests: write" not in text


def test_failure_router_preserves_typed_failure_ownership() -> None:
    team = _text(ROOT / "artifacts/wow-engine/v17/engineering_agent_team.py")
    for failure in (
        "DISCOVERY_FAILURE", "PROVIDER_FAILURE", "CANONICAL_IDENTITY_FAILURE",
        "HYDRATION_FAILURE", "MODEL_INPUTS_INSUFFICIENT", "MODEL_UNAVAILABLE",
        "SCORER_FAILURE", "ACTION_TRANSPORT_FAILURE", "PERSISTENCE_FAILURE",
    ):
        assert failure in team
    assert 'route_failure("ACTION_TRANSPORT_FAILURE") == "transport"' in team
    assert 'route_failure("MODEL_UNAVAILABLE") == "model-capability"' in team


def test_capability_matrix_is_explicit_and_fail_closed() -> None:
    team = _text(ROOT / "artifacts/wow-engine/v17/engineering_agent_team.py")
    for dimension in (
        "discovery_supported", "canonicalization_supported", "hydration_supported",
        "fitted_specialist_registered", "artifact_certified", "calibration_valid",
        "production_enabled",
    ):
        assert dimension in team
    assert "production_enabled requires every upstream capability" in team


def test_release_verifier_is_independently_scheduled_and_controller_does_not_reselect_it() -> None:
    loop = _text(LOOP)
    verifier = _text(ROOT / ".github/workflows/wow-v17-release-resume-agent.yml")
    assert 'cron: "37 * * * *"' in verifier
    assert "engineering_agent_team.py priority)" in verifier
    assert "engineering_agent_team.py priority --exclude-release)" in loop
    assert loop.index("action=\"RESUME_REPAIR_PR\"") < loop.index("action=\"REQUEST_ADMITTED_REPAIR\"")
    assert "can_execute: false" in loop
    assert "permission_profile: \":read-only\"" in verifier


def test_controller_never_dispatches_unbound_worker_from_pm_ledger() -> None:
    loop = _text(LOOP)
    route = loop.split("- name: Request vetted engineering repair intake", 1)[1].split(
        "- name: Verify golden product acceptance", 1
    )[0]
    assert "action=\"REQUEST_ADMITTED_REPAIR\"" in loop
    assert 'action="REPAIR"' not in loop
    assert "workflow=wow-v17-engineering-provider-dispatcher.yml" in route
    assert "workflow=wow-v17-p0-rapid-dispatch.yml" not in route
    assert "wow-v17-chatgpt-engineering-worker.yml" not in route
    assert 'gh workflow run "$workflow" --repo "$GITHUB_REPOSITORY" --ref main' in route
    assert 'target_incident="$incident"' not in route
    assert "if [ \"$active\" -gt 0 ]; then" in route

    rapid = _text(ROOT / ".github/workflows/wow-v17-p0-rapid-dispatch.yml")
    assert "engineering_dispatch_queue.py build" in rapid
    assert "p0_parallel_dispatch.py" in rapid
    assert "-f target_incident=\"$incident\"" in rapid
    assert "-f lease_group=\"$lease_group\"" in rapid


def test_experiment_pr_resumption_requires_frontier_permission() -> None:
    loop = _text(LOOP)
    assert 'elif [ -n "$experiment_pr" ] && [ "$frontier_allowed" = "true" ]; then' in loop
    assert 'elif [ -n "$experiment_pr" ]; then' not in loop
    assert 'elif [ "$frontier_allowed" = "true" ] && [ $((utc_hour % 6)) -eq 0 ]; then' in loop
    assert "frontier_allowed=not reliability_blocks_frontier(records)" in _text(
        ROOT / "artifacts/wow-engine/v17/engineering_agent_team.py"
    )


def test_rapid_p0_intake_remains_independent_of_pm_severity() -> None:
    loop = _text(LOOP)
    route = loop.split("- name: Request vetted engineering repair intake", 1)[1].split(
        "- name: Verify golden product acceptance", 1
    )[0]
    assert 'if [ "$SEVERITY" = "P0" ]; then' not in route
    assert 'workflow=wow-v17-engineering-provider-dispatcher.yml' in route
    assert "Neither path accepts a PM ledger ID as a worker target." in route
    rapid = _text(ROOT / ".github/workflows/wow-v17-p0-rapid-dispatch.yml")
    assert 'cron: "*/15 * * * *"' in rapid
    assert "engineering_dispatch_queue.py build" in rapid
    assert "p0_parallel_dispatch.py" in rapid
    assert 'gh workflow run wow-v17-engineering-provider-dispatcher.yml' in rapid
    assert '-f target_incident="$incident"' in rapid
    assert '-f lease_group="$lease_group"' in rapid


def test_all_autonomous_main_merges_share_one_bounded_global_queue() -> None:
    morning = yaml.safe_load(_text(ROOT / ".github/workflows/wow-v17-morning-green-continuation.yml"))
    global_group = "wow-v17-engineering-implementation-single-writer"
    for path in (
        ".github/workflows/wow-v17-morning-green-continuation.yml",
        ".github/workflows/wow-v17-engineering-pr-keep-current.yml",
        ".github/workflows/wow-v17-model-improvement-experiment.yml",
        ".github/workflows/wow-v17-engineering-probe-cleanup.yml",
        ".github/workflows/wow-v17-chatgpt-engineering-worker.yml",
        ".github/workflows/wow-v17-claude-engineering-worker.yml",
    ):
        concurrency = yaml.safe_load(_text(ROOT / path))["concurrency"]
        assert concurrency["group"] == global_group
        assert concurrency["cancel-in-progress"] is False
        assert concurrency["queue"] == "max"
    auto_repair = yaml.safe_load(_text(ROOT / ".github/workflows/wow-v17-engineering-auto-repair.yml"))
    assert auto_repair["jobs"]["adopt-reviewed-owner-source"]["concurrency"]["group"] == global_group
    remote_finalize = yaml.safe_load(_text(ROOT / ".github/workflows/wow-v17-remote-writer-finalize.yml"))
    assert remote_finalize["jobs"]["finalize-original-cursor"]["concurrency"]["group"] == global_group
    text = _text(ROOT / ".github/workflows/wow-v17-morning-green-continuation.yml")
    assert "Model-Experiment-Autonomous: true" in text
    assert "artifacts/wow-engine/v17/experiments/*" in text
    assert "gh pr merge" not in _text(LOOP)
    assert "gh pr merge" not in _text(EXPERIMENT)
    keep_current = yaml.safe_load(_text(ROOT / ".github/workflows/wow-v17-engineering-pr-keep-current.yml"))
    assert keep_current["concurrency"]["queue"] == "max"
    assert "wow-v17-engineering-pr-keep-current.yml" in _text(LOOP)
    assert "EXPERIMENT_SWEEP_SYNC" in _text(ROOT / ".github/workflows/wow-v17-morning-green-continuation.yml")
