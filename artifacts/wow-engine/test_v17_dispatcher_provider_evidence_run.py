"""#1021: the dispatcher judges Claude by the newest run that invoked Claude.

A worker run held before the Engineering Lead agent (an admission HOLD) never
called Claude, so it must not start the 24 h secondary cooldown. The real
`secondary_usable` shell from the workflow runs against an offline fake `gh`.
No network, no provider, no GitHub writes; can_execute=false.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import pytest

from tests.worker_workflow_view import job_steps, resolved_text

ROOT = Path(__file__).resolve().parents[2]
DISPATCHER = ROOT / ".github/workflows/wow-v17-engineering-provider-dispatcher.yml"
REPO = "test/repo"
NOW = dt.datetime.now(dt.timezone.utc)

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
runs = json.loads(os.environ["FAKE_RUNS"])
jobs = json.loads(os.environ["FAKE_JOBS"])
natives = json.loads(os.environ.get("FAKE_NATIVE_JOBS") or "{}")
if args[:2] == ["run", "list"]:
    limit = int(args[args.index("--limit") + 1])
    print(json.dumps(runs[:limit])); sys.exit(0)
if args[:2] == ["run", "view"]:
    print(os.environ.get("FAKE_LOG") or "2026-12-19T00:00:00Z ##[error]Claude AI usage limit reached")
    sys.exit(0)
if args[:1] == ["api"]:
    path = args[1]
    if "/runs?created=" in path:
        if os.environ.get("FAKE_TODAY_RUNS") == "unreadable":
            sys.exit(4)
        today = json.loads(os.environ.get("FAKE_TODAY_RUNS") or "null")
        if today is None:
            today = [{"id": 900 + i, "status": "completed"} for i in range(int(os.environ.get("FAKE_TODAY", "0")))]
        print(json.dumps({"total_count": len(today), "workflow_runs": today})); sys.exit(0)
    if "/actions/runs/" in path and "/jobs" in path:
        rid = int(path.split("/actions/runs/")[1].split("/")[0])
        if str(rid) in natives:
            print(json.dumps(natives[str(rid)])); sys.exit(0)
        kind = jobs.get(str(rid), "ran")
        if kind == "unreadable":
            sys.exit(4)
        lead = "skipped" if kind.startswith("held") or kind.startswith("noclaude") else "success"
        auth = "failure" if kind == "held-auth-fail" else "skipped" if kind.startswith("noclaude") else "success"
        steps = [{"name": "Verify Anthropic authentication", "status": "completed", "conclusion": auth},
                 {"name": "Engineering Lead agent", "status": "completed", "conclusion": lead},
                 {"name": "Implementation agent", "status": "completed",
                  "conclusion": "success" if kind == "noclaude-but-agent" else "skipped" if kind.startswith(("held", "noclaude")) else "success"}]
        job = {"run_id": rid, "name": "WOW V17 Claude fallback engineering team",
               "status": "completed", "conclusion": "success" if kind.startswith("noclaude") else "failure",
               "steps": steps}
        print(json.dumps({"total_count": 1, "jobs": [job]})); sys.exit(0)
    if "/actions/runs/" in path and "?" not in path:
        rid = int(path.split("/actions/runs/")[1])
        row = next((r for r in runs if r.get("databaseId") == rid), {})
        print(json.dumps({
            "id": rid, "repository": {"full_name": "test/repo"},
            "path": ".github/workflows/wow-v17-claude-engineering-worker.yml",
            "head_branch": "main", "event": "workflow_dispatch",
            "status": "completed", "conclusion": "failure",
            "head_sha": "a" * 40, "run_attempt": 1,
            "updated_at": row.get("updatedAt", "2020-01-01T00:00:00Z"),
        })); sys.exit(0)
sys.exit(9)
'''

def _functions() -> str:
    text = DISPATCHER.read_text()
    section = text.split("      - name: Resolve provider action", 1)[1]
    script = textwrap.dedent(section.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0])
    start = script.index("admission_only_run() {")
    end = script.index("gemini_child_held() {")
    return script[start:end]


def stamp(hours_ago: float) -> str:
    return (NOW - dt.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def secondary(runs, jobs, *, today=0, today_runs=None, native_jobs=None,
              target="", log_text=None):
    if not shutil.which("jq"):
        pytest.skip("requires jq (present on GitHub Actions)")
    with tempfile.TemporaryDirectory() as directory:
        bin_dir = Path(directory) / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        python_bin = bin_dir / "python"
        python_bin.symlink_to(sys.executable)
        script = _functions() + "\nsecondary_usable\necho \"rc=$?\"\n"
        env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
                   GITHUB_REPOSITORY=REPO, RUNNER_TEMP=directory,
                   CLAUDE_CODE_OAUTH_TOKEN="x",
                   FAKE_RUNS=json.dumps(runs), FAKE_JOBS=json.dumps(jobs),
                   FAKE_TODAY=str(today), target_incident=target,
                   FAKE_LOG=log_text or "",
                   FAKE_NATIVE_JOBS=json.dumps(native_jobs or {}),
                   FAKE_TODAY_RUNS=today_runs if isinstance(today_runs, str) else json.dumps(today_runs) if today_runs is not None else "")
        env.pop("GH_TOKEN", None)
        out = subprocess.run(["bash", "-c", script], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=60)
        return out.stdout


def run(ident, conclusion, hours_ago):
    return {"databaseId": ident, "conclusion": conclusion, "updatedAt": stamp(hours_ago)}


# The production shape on 12-14: three admission holds, then the 12-10 run
# that invoked Claude and was refused on a different incident.
PRODUCTION = [run(104, "failure", 1), run(103, "failure", 30), run(102, "failure", 55),
              run(101, "failure", 90)]
HELD = {"104": "held", "103": "held", "102": "held", "101": "ran"}


def test_admission_holds_do_not_start_the_cooldown():
    out = secondary(PRODUCTION, HELD, today=1)
    assert "rc=0" in out
    assert "CLAUDE_PROVIDER_EVIDENCE_RUN:101:skipped_admission_only_after=104" in out
    assert "CLAUDE_STALE_FAILURE_REPROBE" in out


def test_recent_failure_that_invoked_claude_still_holds():
    runs = [run(104, "failure", 1), run(101, "failure", 3)]
    out = secondary(runs, {"104": "held", "101": "ran"})
    assert "rc=1" in out and "CLAUDE_PROVIDER_EVIDENCE_RUN:101" in out


def test_newest_failure_that_invoked_claude_is_unchanged():
    out = secondary([run(104, "failure", 1), run(101, "success", 3)], {"104": "ran"})
    assert "rc=1" in out and "CLAUDE_PROVIDER_EVIDENCE_RUN" not in out


def test_admission_hold_after_success_is_usable():
    out = secondary([run(104, "failure", 1), run(101, "success", 3)], {"104": "held"})
    assert "rc=0" in out


def test_authentication_failure_is_provider_evidence():
    # A failed credential check is a provider signal even before the Lead agent.
    out = secondary([run(104, "failure", 1), run(101, "failure", 90)],
                    {"104": "held-auth-fail", "101": "ran"})
    assert "rc=1" in out and "CLAUDE_PROVIDER_EVIDENCE_RUN" not in out


def test_unreadable_job_evidence_keeps_the_existing_rule():
    out = secondary([run(104, "failure", 1), run(101, "failure", 90)],
                    {"104": "unreadable", "101": "ran"})
    assert "rc=1" in out and "CLAUDE_PROVIDER_EVIDENCE_RUN" not in out


def test_no_provider_run_in_window_keeps_the_existing_rule():
    runs = [run(200 - i, "failure", 1 + i * 0.1) for i in range(20)]
    out = secondary(runs, {str(200 - i): "held" for i in range(20)})
    assert "rc=1" in out


def test_cancelled_run_stops_the_search():
    runs = [run(104, "failure", 1), run(103, "cancelled", 2), run(101, "failure", 90)]
    out = secondary(runs, {"104": "held", "101": "ran"})
    assert "rc=1" in out


def test_daily_cap_still_applies():
    out = secondary(PRODUCTION, HELD, today=2)
    assert "CLAUDE_WORKER_DAILY_CAP_REACHED" in out and "rc=1" in out


# #1021 (12-16): the cap counts only runs that invoked Claude. On 12-15 and
# 12-16 a SELECTION_MODE NO_ACTION run (every agent and the Anthropic
# authentication step skipped) used one of the two daily slots.
def today_runs(*kinds):
    return [{"id": 950 + i, "status": status} for i, status in enumerate(kinds)]


def test_no_claude_run_does_not_use_the_daily_cap():
    jobs = dict(HELD, **{"950": "ran", "951": "noclaude"})
    out = secondary(PRODUCTION, jobs, today_runs=today_runs("completed", "completed"))
    assert "CLAUDE_DAILY_CAP_EXCLUDED_NO_CLAUDE_RUNS:951" in out
    assert "CLAUDE_WORKER_DAILY_CAP_REACHED" not in out and "rc=0" in out


def test_two_runs_that_invoked_claude_still_reach_the_cap():
    jobs = dict(HELD, **{"950": "ran", "951": "ran", "952": "noclaude"})
    out = secondary(PRODUCTION, jobs, today_runs=today_runs("completed", "completed", "completed"))
    assert "CLAUDE_WORKER_DAILY_CAP_REACHED:runs=2" in out and "rc=1" in out


def test_unfinished_run_counts_toward_the_cap():
    jobs = dict(HELD, **{"950": "ran", "951": "noclaude"})
    out = secondary(PRODUCTION, jobs, today_runs=today_runs("completed", "in_progress"))
    assert "CLAUDE_WORKER_DAILY_CAP_REACHED:runs=2" in out and "rc=1" in out


def test_any_agent_step_that_ran_counts():
    jobs = dict(HELD, **{"950": "ran", "951": "noclaude-but-agent"})
    out = secondary(PRODUCTION, jobs, today_runs=today_runs("completed", "completed"))
    assert "CLAUDE_WORKER_DAILY_CAP_REACHED:runs=2" in out and "rc=1" in out


def test_admission_hold_with_authentication_counts():
    # The authentication step talks to Anthropic, so a held run still counts.
    jobs = dict(HELD, **{"950": "ran", "951": "held"})
    out = secondary(PRODUCTION, jobs, today_runs=today_runs("completed", "completed"))
    assert "CLAUDE_WORKER_DAILY_CAP_REACHED:runs=2" in out and "rc=1" in out


def test_unreadable_job_evidence_counts():
    jobs = dict(HELD, **{"950": "ran", "951": "unreadable"})
    out = secondary(PRODUCTION, jobs, today_runs=today_runs("completed", "completed"))
    assert "CLAUDE_WORKER_DAILY_CAP_REACHED:runs=2" in out and "rc=1" in out


def test_unreadable_or_oversized_listing_fails_closed():
    assert "rc=1" in secondary(PRODUCTION, HELD, today_runs="unreadable")
    assert "rc=1" in secondary(PRODUCTION, HELD, today_runs=today_runs(*["completed"] * 101))


def test_worker_gates_anthropic_auth_after_provider_admission():
    # Non-invoked admission holds (provider_invoked=false, mode!=INFERENCE_AVAILABLE)
    # must skip Verify Anthropic authentication so claude_free_run excludes them
    # from the 2-run UTC daily cap without weakening genuine auth-failure evidence.
    worker = resolved_text(ROOT / ".github/workflows/wow-v17-claude-engineering-worker.yml")
    admission_pos = worker.index("- name: Recheck anthropic provider breaker under the global writer mutex")
    auth_pos = worker.index("- name: Verify Anthropic authentication")
    lead_pos = worker.index("- name: Engineering Lead agent")
    assert admission_pos < auth_pos < lead_pos
    auth_block = worker[auth_pos:lead_pos]
    assert "steps.selection.outputs.mode == 'CHECK_TARGET'" in auth_block
    assert "steps.provider_admission.outputs.mode == 'INFERENCE_AVAILABLE'" in auth_block

WORKER = ROOT / ".github/workflows/wow-v17-claude-engineering-worker.yml"
JOB_NAME = "WOW V17 Claude fallback engineering team"


def _worker_step_names():
    names = []
    for line in WORKER.read_text(encoding="utf-8").splitlines():
        if line.startswith("      - name: "):
            name = line.split("- name: ", 1)[1].strip()
            if len(name) >= 2 and name[0] == name[-1] and name[0] in "'\"":
                name = name[1:-1]
            names.append(name)
    return names


def _native_job(run_id, *, auth, agents, job_conclusion="failure"):
    """Build the authentic native jobs API payload for one worker outcome."""
    stopped = auth == "skipped" and agents == "skipped"
    rows = []
    for job, suffix in (("admit", " admission"), ("multi-agent-engineering", ""), ("deliver", " delivery")):
        steps = []
        for name in job_steps(WORKER, job):
            if name == "Verify Anthropic authentication":
                conclusion = auth
            elif name.endswith("agent"):
                conclusion = agents
            elif name == "Enforce actionable repair delivery":
                conclusion = "success" if job_conclusion == "success" else "failure"
            else:
                conclusion = "success"
            steps.append({"name": name, "status": "completed", "conclusion": conclusion})
        outcome = ("failure" if any(s["conclusion"] == "failure" for s in steps) else "success")
        if suffix == "" and stopped:
            steps, outcome = [], "skipped"  # the agent job never started
        rows.append({"run_id": run_id, "name": JOB_NAME + suffix, "status": "completed",
                     "conclusion": outcome, "steps": steps})
    return {"total_count": 3, "jobs": rows}


def test_native_job_fixture_matches_worker_steps():
    names = _worker_step_names()
    assert JOB_NAME in WORKER.read_text(encoding="utf-8")
    assert names.count("Verify Anthropic authentication") == 1
    assert names.count("Engineering Lead agent") == 1
    assert names.count("Enforce actionable repair delivery") == 1
    hold = _native_job(951, auth="skipped", agents="skipped")["jobs"]
    assert [(j["name"], j["conclusion"]) for j in hold] == [
        (JOB_NAME + " admission", "success"), (JOB_NAME, "skipped"), (JOB_NAME + " delivery", "failure")]
    # No step outside the agent job looks like an inference step to the dispatcher.
    assert not [s["name"] for j in hold for s in j["steps"]
                if s["name"].endswith("agent") or "Anthropic authentication" in s["name"]]


def test_native_admission_hold_skips_auth_and_agents_and_does_not_consume_cap():
    # GH native outcome after #3251's auth gate: an admission HOLD skips auth
    # and every inference agent. It must not consume one of the two daily slots.
    hold = _native_job(104, auth="skipped", agents="skipped")
    today_hold = _native_job(951, auth="skipped", agents="skipped")
    today_invoked = _native_job(950, auth="success", agents="success", job_conclusion="success")
    out = secondary(
        [run(104, "failure", 1), run(101, "failure", 90)],
        {"101": "ran"},
        today_runs=today_runs("completed", "completed"),
        native_jobs={"104": hold, "950": today_invoked, "951": today_hold},
    )
    assert "CLAUDE_DAILY_CAP_EXCLUDED_NO_CLAUDE_RUNS:951" in out
    assert "CLAUDE_WORKER_DAILY_CAP_REACHED" not in out
    assert "CLAUDE_PROVIDER_EVIDENCE_RUN:101:skipped_admission_only_after=104" in out
    assert "rc=0" in out


def test_native_auth_failure_and_invocation_still_count_toward_cap():
    today_invoked = _native_job(950, auth="success", agents="success", job_conclusion="success")
    today_auth_fail = _native_job(951, auth="failure", agents="skipped")
    out = secondary(
        [run(101, "failure", 90)],
        {"101": "ran"},
        today_runs=today_runs("completed", "completed"),
        native_jobs={"950": today_invoked, "951": today_auth_fail},
    )
    assert "CLAUDE_WORKER_DAILY_CAP_REACHED:runs=2" in out and "rc=1" in out
    assert "CLAUDE_DAILY_CAP_EXCLUDED_NO_CLAUDE_RUNS" not in out


def test_native_auth_failure_is_still_provider_evidence():
    auth_fail = _native_job(104, auth="failure", agents="skipped")
    out = secondary(
        [run(104, "failure", 1), run(101, "failure", 90)],
        {"101": "ran"},
        native_jobs={"104": auth_fail},
    )
    assert "rc=1" in out
    assert "CLAUDE_PROVIDER_EVIDENCE_RUN" not in out


def test_native_latest_non_invoked_hold_preserves_older_provider_failure_evidence():
    latest_hold = _native_job(104, auth="skipped", agents="skipped")
    older_failure = _native_job(101, auth="success", agents="success")
    out = secondary(
        [run(104, "failure", 1), run(101, "failure", 3)],
        {},
        native_jobs={"104": latest_hold, "101": older_failure},
    )
    assert "CLAUDE_PROVIDER_EVIDENCE_RUN:101:skipped_admission_only_after=104" in out
    assert "rc=1" in out


def test_combined_revision_proves_skip_auth_hold_and_multiline_triage_gate(tmp_path):
    """#3251 + #3252 combined revision, on the real merged worker workflow.

    1. A no-inference admission hold skips Anthropic auth and every agent, so
       the native job cannot consume a daily Claude slot.
    2. The sanitized multi-line triage fixture from failed run 50420568744
       normalizes through the actual workflow step into scalar GITHUB_OUTPUT
       values while incident/schema violations still fail closed.
    """
    import sys
    worker = resolved_text(WORKER)
    auth_block = worker.split("      - name: Verify Anthropic authentication\n", 1)[1].split(
        "      - name: Engineering Lead agent\n", 1)[0]
    assert "if: steps.selection.outputs.mode == 'CHECK_TARGET' && steps.provider_admission.outputs.mode == 'INFERENCE_AVAILABLE'" in auth_block
    lead_block = worker.split("      - name: Engineering Lead agent\n", 1)[1].split(
        "      - name: Normalize Lead dispatch\n", 1)[0]
    assert "if: steps.provider_admission.outputs.mode == 'INFERENCE_AVAILABLE'" in lead_block
    triage_block = worker.split("      - name: Normalize Triage packet\n", 1)[1].split(
        "      - name: Route specialist subagent\n", 1)[0]
    assert "python artifacts/wow-engine/v17/engineering_triage_packet.py normalize" in triage_block
    assert '--expected-incident "${EXPECTED_INCIDENT:-}"' in triage_block

    hold = _native_job(104, auth="skipped", agents="skipped")
    today_hold = _native_job(951, auth="skipped", agents="skipped")
    today_invoked = _native_job(950, auth="success", agents="success", job_conclusion="success")
    out = secondary(
        [run(104, "failure", 1), run(101, "failure", 90)],
        {"101": "ran"},
        today_runs=today_runs("completed", "completed"),
        native_jobs={"104": hold, "950": today_invoked, "951": today_hold},
    )
    assert "CLAUDE_DAILY_CAP_EXCLUDED_NO_CLAUDE_RUNS:951" in out
    assert "CLAUDE_WORKER_DAILY_CAP_REACHED" not in out
    assert "CLAUDE_PROVIDER_EVIDENCE_RUN:101:skipped_admission_only_after=104" in out
    assert "rc=0" in out

    body = worker.split("      - name: Normalize Triage packet\n", 1)[1]
    kept = []
    for line in body.splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= 6:
            break
        kept.append(line)
    script = textwrap.dedent("\n".join(kept).split("        run: |\n", 1)[1])
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "python"
    shim.write_text(f"#!/bin/sh\nexec {sys.executable} \"$@\"\n", encoding="utf-8")
    shim.chmod(0o755)
    artifact = ROOT / "artifacts/wow-engine/v17/.agent-handoff/triage.json"
    original = artifact.read_bytes() if artifact.exists() else None
    packet = {
        "incident_id": "1951",
        "repairable": True,
        "reproduction_status": "INSUFFICIENT_EVIDENCE for a runtime repro in this sandbox.",
        "root_cause": "First failing stage: snapshot materialization.\n- Consumer wiring exists.",
        "risk_class": "R1",
        "primary_subsystem": "LLP_TEAM_EVENT_ENGINE (NCAAF pregame isolated lane).",
        "typed_failure": "Preserve typed failures exactly:\n- NCAAF_CURRENT_SOURCE_RECEIPT_MISSING\n- MODEL_UNAVAILABLE",
        "acceptance_criteria": ["Persist one immutable market-free snapshot."],
        "recommended_fix_boundary": "Add an NCAAF-only producer module plus tests.",
        "hard_boundary": "can_execute=false; V17_TERMINAL_REDUCER unchanged.",
    }
    output = tmp_path / "github-output.txt"

    def run_step(candidate):
        artifact.unlink(missing_ok=True)
        output.write_text("", encoding="utf-8")
        env = dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}",
                   RESULT=json.dumps(candidate), EXPECTED_INCIDENT="1951",
                   GITHUB_OUTPUT=str(output))
        proc = subprocess.run(["bash", "-c", script], cwd=ROOT, env=env,
                              text=True, capture_output=True, timeout=30, check=False)
        return proc, output.read_text(encoding="utf-8").splitlines()

    try:
        proc, lines = run_step(packet)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert lines == [
            "repairable=true",
            "risk=R1",
            "incident=1951",
            "subsystem=LLP_TEAM_EVENT_ENGINE",
            "failure=NCAAF_CURRENT_SOURCE_RECEIPT_MISSING",
        ], lines
        saved = json.loads(artifact.read_text(encoding="utf-8"))
        assert saved["typed_failure"] == packet["typed_failure"]
        assert saved["root_cause"] == packet["root_cause"]
        for bad in ({**packet, "incident_id": "1952"}, {**packet, "unexpected": "field"}):
            proc, lines = run_step(bad)
            assert proc.returncode != 0
            assert "::error::TRIAGE_PACKET_INVALID" in proc.stdout + proc.stderr
            assert lines == []
            assert not artifact.exists()
    finally:
        if original is None:
            artifact.unlink(missing_ok=True)
        else:
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_bytes(original)


def _native_triage_job(run_id):
    """Native job shape of failed run 50420568744: auth + Lead ran, triage
    normalization failed, then the delivery gate failed."""
    # That run predates the three-job split, so its evidence is one job.
    steps = []
    for name in _worker_step_names():
        if name == "Verify Anthropic authentication":
            conclusion = "success"
        elif name == "Engineering Lead agent":
            conclusion = "success"
        elif name == "Normalize Triage packet":
            conclusion = "failure"
        elif name == "Enforce actionable repair delivery":
            conclusion = "failure"
        elif name.endswith("agent"):
            conclusion = "skipped"
        else:
            conclusion = "success"
        steps.append({"name": name, "status": "completed", "conclusion": conclusion})
    return {"total_count": 1, "jobs": [{
        "run_id": run_id, "name": JOB_NAME, "status": "completed",
        "conclusion": "failure", "steps": steps,
    }]}


TRIAGE_FAILED_LOG = "2026-12-19T00:52:34Z ##[error]ACTIONABLE_REPAIR_TRIAGE_FAILED: incident=1951; triage outcome=failure."


def test_non_provider_triage_failure_allows_dispatch_with_exact_run_evidence():
    out = secondary(
        [run(104, "failure", 1)], {}, target="2749",
        native_jobs={"104": _native_triage_job(104)},
        log_text=TRIAGE_FAILED_LOG,
    )
    assert "rc=0" in out
    assert "CLAUDE_SECONDARY_DECISION:ALLOW:NON_PROVIDER_TASK_FAILURE:ACTIONABLE_REPAIR_TRIAGE_FAILED" in out


def test_non_provider_triage_failure_with_provider_signal_stays_held():
    out = secondary(
        [run(104, "failure", 1)], {}, target="2749",
        native_jobs={"104": _native_triage_job(104)},
        log_text=TRIAGE_FAILED_LOG + "\n##[error]Claude AI usage limit reached",
    )
    assert "rc=1" in out
    assert "CLAUDE_SECONDARY_DECISION:HELD:PROVIDER_FAILURE_POLICY:ANTHROPIC_API_RATE_LIMITED" in out


def test_non_invoked_mutex_hold_after_true_quota_failure_keeps_quota_protection():
    out = secondary(
        [run(104, "failure", 1), run(101, "failure", 3)],
        {"104": "held", "101": "ran"},
        target="2749",
    )
    assert "rc=1" in out
    assert "CLAUDE_PROVIDER_EVIDENCE_RUN:101:skipped_admission_only_after=104" in out
    assert "CLAUDE_SECONDARY_DECISION:HELD:PROVIDER_FAILURE_POLICY:ANTHROPIC_API_RATE_LIMITED" in out


def test_triage_failure_requires_explicit_target_and_unique_emitted_code():
    out = secondary(
        [run(104, "failure", 1)], {}, target="",
        native_jobs={"104": _native_triage_job(104)},
        log_text=TRIAGE_FAILED_LOG,
    )
    assert "rc=1" in out
    assert "CLAUDE_SECONDARY_DECISION:HELD:EXPLICIT_TARGET_REQUIRED:ACTIONABLE_REPAIR_TRIAGE_FAILED" in out
    duplicate = secondary(
        [run(104, "failure", 1)], {}, target="2749",
        native_jobs={"104": _native_triage_job(104)},
        log_text=TRIAGE_FAILED_LOG + "\n" + TRIAGE_FAILED_LOG,
    )
    assert "rc=1" in duplicate
    assert "HELD:TASK_FAILURE_EVIDENCE_INCOMPLETE" in duplicate
