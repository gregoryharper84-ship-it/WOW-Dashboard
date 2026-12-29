"""Package I (#1021/#1988): autonomous engineering restoration regression tests.

Offline, deterministic, can_execute=false. Covers queue diagnosis, single-target
selection, credit-aware routing, duplicate writer rejection, stale/abandoned
recovery, bounded retries, lifecycle finalization, durable checkpoint resume and
two productive unattended cycles.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import textwrap
import uuid

import pytest
import yaml

ENGINE = Path(__file__).resolve().parent
ROOT = ENGINE.parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
sys.path.insert(0, str(ENGINE / "v17"))

import engineering_autonomous_dispatch as mod  # noqa: E402
import engineering_remote_fallback as remote  # noqa: E402

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
MAIN_SHA = "0123456789abcdef0123456789abcdef01234567"
HEAD_A = "a" * 40
HEAD_B = "b" * 40


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def entry(number: int = 1988, *, severity: str = "P0", rank: int = 1,
          lane: str | None = None, stream: str | None = "NBA_PROPS_RESTORE",
          lease: str | None = "P0_NBA_RESTORE",
          keys: tuple[str, ...] = ("NBA_PROPS", "ALL_SPORTS_PROPS"),
          amrt: bool | None = None, change_class: str | None = None) -> dict:
    row = {
        "issue_number": number,
        "severity": severity,
        "priority_rank": rank,
        "execution_lane": lane or ("RAPID" if severity == "P0" else "STANDARD"),
        "conflict_keys": list(keys),
        "can_execute": False,
    }
    if severity == "P0":
        row["rapid_stream"] = stream
        row["lease_group"] = lease
        row["amrt_owned"] = True if amrt is None else amrt
        row["change_class"] = change_class or "B"
        row["amrt_accountable_owner"] = "gregoryharper84-ship-it"
    elif lease:
        row["lease_group"] = lease
    if amrt is not None and severity != "P0":
        row["amrt_owned"] = amrt
        row["change_class"] = change_class or "B"
    return row


def manifest(*entries: dict) -> dict:
    return {
        "schema_version": "2.1",
        "source": "TEST_ACTIVE_EXECUTION_BOARD",
        "description": "offline fixture",
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
        "restoration": list(entries),
        "acceleration": [],
    }


def issue(number: int = 1988, *, updated: datetime | None = None,
          labels: tuple[str, ...] = (), state: str = "open") -> dict:
    return {
        "number": number,
        "title": f"incident {number}",
        "body": "",
        "state": state,
        "labels": [{"name": label} for label in labels],
        "updatedAt": iso(updated or (NOW - timedelta(minutes=5))),
    }


def run(number: int = 900, *, incident: str | int = 1988,
        lease: str = "P0_NBA_RESTORE", status: str = "completed",
        conclusion: str | None = "failure",
        created: datetime | None = None, updated: datetime | None = None) -> dict:
    updated = updated or (NOW - timedelta(minutes=30))
    created = created or (updated - timedelta(minutes=10))
    return {
        "databaseId": number,
        "displayTitle": f"wow-v17-chatgpt-engineering-worker lease={lease} incident={incident}",
        "status": status,
        "conclusion": conclusion,
        "createdAt": iso(created),
        "updatedAt": iso(updated),
    }


DEFAULT_FAILED_CHECK = {
    "__typename": "CheckRun",
    "name": "WOW required-three regression",
    "workflowName": "verify",
    "status": "completed",
    "conclusion": "failure",
}
_UNSET = object()


def pr(number: int, *, incident: int | None = 1988, draft: bool = False,
       author: str = "wow-engineering[bot]",
       files: tuple[str, ...] | None = ("artifacts/wow-engine/test_v17_fixture.py",),
       changed: int | None = None, updated: datetime | None = None,
       sha: str = HEAD_A, branch: str | None = None, base: str = "main",
       cross: bool = False, checks: object = _UNSET) -> dict:
    paths = list(files) if files is not None else None
    row = {
        "number": number, "state": "open", "isDraft": draft,
        "isCrossRepository": cross,
        "body": f"Repair\n\nIncident: `{incident}`\n" if incident else "Unrelated change",
        "headRefName": branch or f"wow/fix-{incident or number}",
        "headRefOid": sha, "baseRefName": base,
        "author": {"login": author},
        "changedFiles": len(paths) if changed is None and paths is not None else changed,
        "files": [{"path": path} for path in paths] if paths is not None else None,
        "updatedAt": iso(updated or (NOW - timedelta(minutes=60))),
    }
    if checks is _UNSET:
        checks = (DEFAULT_FAILED_CHECK,)
    if checks is not None:
        row["statusCheckRollup"] = list(checks)
    return row


def providers(**overrides) -> dict:
    base = {
        "openai": {"configured": True, "last_failure": None},
        "anthropic": {"configured": True, "runs_today": 0, "daily_cap": 2},
        "gemini": {"authorized": False},
        "independent": {"authorized": True},
    }
    base.update(overrides)
    return base


def eligible_selection(number: int = 1988, *, key: tuple[str, ...] = ("NBA_PROPS",)) -> tuple[dict, dict]:
    doc = manifest(entry(number, keys=key))
    result = mod.select_target(doc, [issue(number)], [], [], now=NOW)
    assert result["state"] == "TARGET_SELECTED", result
    return doc, result


# ---------------------------------------------------------------------------
# Manifest / selection
# ---------------------------------------------------------------------------

def test_real_manifest_admits_primary_incident_1988_and_1021():
    real = json.loads((ENGINE / "v17" / "engineering_dispatch_manifest.json").read_text())
    rows = {row["issue_number"]: row for row in real["restoration"]}
    assert real["can_execute"] is False
    assert real["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert rows[1021]["severity"] == "P0"
    assert rows[1988]["severity"] == "P0"
    assert rows[1988]["execution_lane"] == "RAPID"
    assert rows[1988]["lease_group"] == "P0_NBA_RESTORE"
    assert rows[1988]["amrt_owned"] is True
    assert rows[1988]["can_execute"] is False
    selection = mod.select_target(real, [issue(1988)], [], [], now=NOW)
    assert selection["state"] == "TARGET_SELECTED"
    assert selection["selected"]["incident_id"] == "1988"
    assert selection["selected"]["lease_group"] == "P0_NBA_RESTORE"
    assert selection["can_execute"] is False
    assert selection["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_eligible_p0_selection_prefers_priority_and_marks_single_writer():
    doc = manifest(
        entry(1952, rank=8, stream="NHL", lease="P0_NHL_RESTORE", keys=("NHL_GAME_WIN",)),
        entry(1021, rank=1, stream="AUTONOMY_RESTORE", lease="P0_ENGINEERING_AUTONOMY",
              keys=("ENGINEERING_AUTONOMY",)),
    )
    result = mod.select_target(doc, [issue(1952), issue(1021)], [], [], now=NOW)
    assert result["state"] == "TARGET_SELECTED"
    assert result["reason"] == "TARGET_SELECTED:RAPID_P0"
    selected = result["selected"]
    assert selected["incident_id"] == "1021"
    assert selected["lease_group"] == "P0_ENGINEERING_AUTONOMY"
    assert selected["reason"] == "ELIGIBLE_RAPID_P0"
    assert selected["single_writer"] is True
    assert selected["can_execute"] is False
    assert selected["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert result["blocked"][0]["incident_id"] == "1952"
    assert "DEFERRED_BEHIND_SELECTED:1021" in result["blocked"][0]["reasons"]
    assert result["queue"]["rapid_p0_open"] == 2
    assert result["queue"]["eligible_count"] == 1


def test_empty_queue_and_blocked_queue_are_distinct():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    empty = mod.select_target(doc, [], [], [], now=NOW)
    assert empty["state"] == "EMPTY_QUEUE"
    assert empty["reason"] == "EMPTY_QUEUE"
    assert empty["selected"] is None
    assert empty["blocked"] == []
    route_empty = mod.route_provider(empty, providers())
    assert (route_empty["action"], route_empty["provider"]) == ("NO_ACTION", "none")
    assert route_empty["reason"] == "EMPTY_QUEUE"
    assert route_empty["independent_fallback_allowed"] is False
    lifecycle_empty = mod.reduce_lifecycle({"selection": empty}, now=NOW)
    assert lifecycle_empty["status"] == "NOT_PRODUCTIVE"
    assert lifecycle_empty["productive"] is False
    assert any("NO_ACTION_NOT_PRODUCTIVE:EMPTY_QUEUE" in item
               for item in lifecycle_empty["blockers"])

    blocked = mod.select_target(doc, [issue(1988, labels=("needs-owner",))], [], [], now=NOW)
    assert blocked["state"] == "BLOCKED_QUEUE"
    assert blocked["selected"] is None
    assert "AUTOMATION_HOLD_LABEL" in blocked["blocked_reason_codes"]
    assert blocked["reason"].startswith("BLOCKED_QUEUE:")
    assert blocked["blocked"][0]["reasons"] == ["AUTOMATION_HOLD_LABEL:needs-owner"]
    route_blocked = mod.route_provider(blocked, providers())
    assert (route_blocked["action"], route_blocked["provider"]) == ("NO_ACTION", "none")
    assert route_blocked["reason"].startswith("BLOCKED_QUEUE:")
    lifecycle_blocked = mod.reduce_lifecycle({"selection": blocked}, now=NOW)
    assert lifecycle_blocked["productive"] is False


def test_standard_rapid_filtering_and_open_p0_conflicts():
    doc = manifest(
        entry(1021, rank=1, stream="AUTONOMY_RESTORE", lease="P0_ENGINEERING_AUTONOMY",
              keys=("ENGINEERING_AUTONOMY", "ALL_SPORTS_PROPS")),
        entry(1087, severity="P1", rank=10, lease=None, keys=("PROP_LIFECYCLE", "ALL_SPORTS_PROPS")),
        entry(1309, severity="P1", rank=7, lease=None, keys=("NBA_PROPS",)),
    )
    # The only P0 is held, so it owns no conflict keys: overlapping STANDARD
    # work is eligible and the higher-priority STANDARD incident is selected.
    result = mod.select_target(
        doc,
        [issue(1021, labels=("needs-owner",)), issue(1087), issue(1309)],
        [], [], now=NOW,
    )
    assert result["state"] == "TARGET_SELECTED"
    assert result["reason"] == "TARGET_SELECTED:STANDARD"
    assert result["selected"]["incident_id"] == "1309"
    assert result["selected"]["lease_group"] == "GLOBAL"
    assert result["selected"]["reason"] == "ELIGIBLE_STANDARD"
    assert result["queue"]["eligible_p0_incidents"] == []
    blocked = {row["incident_id"]: row["reasons"] for row in result["blocked"]}
    assert "AUTOMATION_HOLD_LABEL:needs-owner" in blocked["1021"]
    assert blocked["1087"] == ["DEFERRED_BEHIND_SELECTED:1309"]
    assert "1309" not in blocked

    # An eligible P0 owns its conflict keys: overlapping STANDARD work is held
    # behind it while independent STANDARD work stays selectable.
    doc_block = manifest(
        entry(1988, rank=1, keys=("NBA_PROPS", "ALL_SPORTS_PROPS")),
        entry(1087, severity="P1", rank=10, lease=None, keys=("ALL_SPORTS_PROPS",)),
        entry(1309, severity="P1", rank=7, lease=None, keys=("IPO",)),
    )
    with_p0 = mod.select_target(
        doc_block, [issue(1988), issue(1087), issue(1309)], [], [], now=NOW,
    )
    assert with_p0["state"] == "TARGET_SELECTED"
    assert with_p0["selected"]["incident_id"] == "1988"
    assert with_p0["queue"]["eligible_p0_incidents"] == ["1988"]
    blocked = {row["incident_id"]: row["reasons"] for row in with_p0["blocked"]}
    assert any(reason.startswith("OPEN_P0_CONFLICT_KEYS:") and "ALL_SPORTS_PROPS" in reason
               for reason in blocked["1087"])
    assert blocked["1309"] == ["DEFERRED_BEHIND_SELECTED:1988"]

    # A blocked P0 (owner hold) does not fence independent overlapping STANDARD.
    independent = mod.select_target(
        doc_block, [issue(1988, labels=("needs-owner",)), issue(1087)], [], [], now=NOW,
    )
    assert independent["state"] == "TARGET_SELECTED"
    assert independent["selected"]["incident_id"] == "1087"
    assert independent["selected"]["reason"] == "ELIGIBLE_STANDARD"
    assert independent["blocked"][0]["incident_id"] == "1988"
    assert independent["blocked"][0]["reasons"] == ["AUTOMATION_HOLD_LABEL:needs-owner"]

    # An eligible P0 always preempts an eligible STANDARD incident.
    doc_p0 = manifest(
        entry(1988, rank=8, keys=("NBA_PROPS",)),
        entry(1309, severity="P1", rank=1, lease=None, keys=("IPO",)),
    )
    both = mod.select_target(doc_p0, [issue(1988), issue(1309)], [], [], now=NOW)
    assert both["state"] == "TARGET_SELECTED"
    assert both["selected"]["incident_id"] == "1988"
    assert both["selected"]["execution_lane"] == "RAPID"
    assert both["blocked"][0]["incident_id"] == "1309"
    assert "DEFERRED_BEHIND_SELECTED:1988" in both["blocked"][0]["reasons"]


def test_existing_open_pr_owns_incident_but_loose_mentions_do_not():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    # One bindable Engineering App PR is resumed through the same writer.
    resumed = mod.select_target(doc, [issue(1988)], [pr(3300, incident=1988)], [], now=NOW)
    assert resumed["state"] == "TARGET_SELECTED"
    selected = resumed["selected"]
    assert selected["reason"] == "RESUME_EXISTING_PR"
    assert selected["resume_existing_pr"] is True
    assert selected["repair_pr"] == 3300
    assert selected["repair_head_sha"] == HEAD_A
    assert selected["repair_branch"] == "wow/fix-1988"
    assert selected["repair_target"] == {
        "state": "SELECTED", "pr_number": 3300, "head_sha": HEAD_A,
        "branch": "wow/fix-1988",
    }
    assert selected["repair_evidence"] == ["WOW required-three regression"]
    route = mod.route_provider(resumed, providers())
    assert route["resume_existing_pr"] is True and route["repair_pr"] == 3300
    assert route["repair_head_sha"] == HEAD_A
    lifecycle = mod.reduce_lifecycle({"selection": resumed, "admission": None}, now=NOW)
    assert lifecycle["blockers"] == ["MISSING_STAGE_EVIDENCE:ADMISSION"]

    # The dispatcher feeds gh output, where the App login is app/<slug>.
    listed = pr(3300, incident=1988)
    listed["author"] = {"is_bot": True, "login": "app/wow-engineering"}
    from_gh = mod.select_target(doc, [issue(1988)], [listed], [], now=NOW)
    assert from_gh["selected"]["repair_pr"] == 3300

    # Draft, owner-authored, fork, newer-base or protected-path PRs are refused
    # with typed reasons: never adopted and never duplicated.
    cases = (
        (pr(3300, incident=1988, draft=True), "PR_DRAFT"),
        (pr(3300, incident=1988, author="owner"), "PR_NOT_ENGINEERING_APP"),
        (pr(3300, incident=1988, cross=True), "PR_FORK"),
        (pr(3300, incident=1988, base="develop"), "PR_BASE_NOT_MAIN"),
        (pr(3300, incident=1988, files=(".github/workflows/example.yml",)),
         "PR_PROTECTED_PATH:.github/workflows/example.yml"),
        (pr(3300, incident=1988, files=None), "PR_FILES_UNVERIFIED"),
        (pr(3300, incident=1988, changed=2), "PR_FILES_INCOMPLETE"),
    )
    for candidate, refusal in cases:
        result = mod.select_target(doc, [issue(1988)], [candidate], [], now=NOW)
        assert result["state"] == "BLOCKED_QUEUE", (refusal, result)
        assert result["blocked"][0]["reasons"] == [
            "EXISTING_PR:3300", "EXISTING_PR_NOT_RESUMABLE:" + refusal,
        ], refusal

    # Two bindable PRs stay ambiguous: never pick one arbitrarily.
    ambiguous = mod.select_target(
        doc, [issue(1988)],
        [pr(3300, incident=1988), pr(3301, incident=1988)], [], now=NOW,
    )
    assert ambiguous["state"] == "BLOCKED_QUEUE"
    assert ambiguous["blocked"][0]["reasons"] == [
        "EXISTING_PR:3300+3301", "EXISTING_PR_AMBIGUOUS:3300+3301",
    ]

    unrelated = mod.select_target(
        doc, [issue(1988)],
        [{"number": 3301, "state": "open", "body": "See #1988 for context."}],
        [], now=NOW,
    )
    assert unrelated["state"] == "TARGET_SELECTED"


def test_existing_pr_resume_requires_verified_failed_check_evidence():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    passing = {
        "__typename": "CheckRun", "name": "WOW Independent QA exact-head",
        "status": "completed", "conclusion": "success",
    }
    pending = {
        "__typename": "CheckRun", "name": "WOW required-three regression",
        "status": "in_progress", "conclusion": None,
    }
    old_failed = {
        "__typename": "CheckRun", "name": "WOW required-three regression",
        "workflowName": "verify", "status": "completed", "conclusion": "failure",
        "completedAt": iso(NOW - timedelta(minutes=10)),
    }
    queued_untimed = {
        "__typename": "CheckRun", "name": "WOW required-three regression",
        "workflowName": "verify", "status": "queued", "conclusion": None,
    }
    queued_timed = {**queued_untimed, "startedAt": iso(NOW - timedelta(minutes=5))}
    cases = (
        ((), "NO_REPAIR_EVIDENCE"),
        ((passing,), "NO_REPAIR_EVIDENCE"),
        ((pending,), "NO_REPAIR_EVIDENCE"),
        ((old_failed, queued_timed), "NO_REPAIR_EVIDENCE"),
        ((old_failed, queued_untimed), "REPAIR_EVIDENCE_UNVERIFIED"),
        (None, "REPAIR_EVIDENCE_UNVERIFIED"),
        (("malformed",), "REPAIR_EVIDENCE_UNVERIFIED"),
        (({"status": "completed", "conclusion": "failure"},),
         "REPAIR_EVIDENCE_UNVERIFIED"),
        (({"name": "x", "conclusion": "failure", "workflowName": 7},),
         "REPAIR_EVIDENCE_UNVERIFIED"),
        (({"name": "x", "status": "weird", "conclusion": "failure"},),
         "REPAIR_EVIDENCE_UNVERIFIED"),
        (({"name": "x", "status": "in_progress", "conclusion": "failure"},),
         "REPAIR_EVIDENCE_UNVERIFIED"),
        (({"name": "x", "conclusion": "failure", "completedAt": "bad-time"},),
         "REPAIR_EVIDENCE_UNVERIFIED"),
    )
    for checks, suffix in cases:
        result = mod.select_target(
            doc, [issue(1988)], [pr(3300, incident=1988, checks=checks)], [], now=NOW,
        )
        assert result["state"] == "BLOCKED_QUEUE", (checks, result)
        assert result["selected"] is None
        assert result["blocked"][0]["reasons"] == [
            "EXISTING_PR:3300", "EXISTING_PR_" + suffix,
        ], checks


def test_failed_check_evidence_resumes_pr_and_superseded_failures_do_not():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    failed = {
        "__typename": "CheckRun", "name": "WOW Independent QA exact-head",
        "status": "completed", "conclusion": "FAILURE",
        "completedAt": iso(NOW - timedelta(minutes=10)),
    }
    resumed = mod.select_target(
        doc, [issue(1988)], [pr(3300, incident=1988, checks=(failed,))], [], now=NOW,
    )
    assert resumed["state"] == "TARGET_SELECTED"
    selected = resumed["selected"]
    assert selected["reason"] == "RESUME_EXISTING_PR"
    assert selected["repair_evidence"] == ["WOW Independent QA exact-head"]
    assert selected["repair_target"] == {
        "state": "SELECTED", "pr_number": 3300, "head_sha": HEAD_A,
        "branch": "wow/fix-1988",
    }
    lifecycle = mod.reduce_lifecycle({"selection": resumed, "admission": None}, now=NOW)
    assert lifecycle["blockers"] == ["MISSING_STAGE_EVIDENCE:ADMISSION"]

    status_context = {
        "__typename": "StatusContext", "context": "ci/build", "state": "FAILURE",
    }
    context_result = mod.select_target(
        doc, [issue(1988)],
        [pr(3300, incident=1988, checks=(status_context,))], [], now=NOW,
    )
    assert context_result["state"] == "TARGET_SELECTED"
    assert context_result["selected"]["repair_evidence"] == ["ci/build"]

    old_failure = {
        "__typename": "CheckRun", "name": "WOW required-three regression",
        "workflowName": "verify", "status": "completed", "conclusion": "FAILURE",
        "completedAt": iso(NOW - timedelta(minutes=20)),
    }
    new_success = {
        "__typename": "CheckRun", "name": "WOW required-three regression",
        "workflowName": "verify", "status": "completed", "conclusion": "SUCCESS",
        "completedAt": iso(NOW - timedelta(minutes=10)),
    }
    superseded = mod.select_target(
        doc, [issue(1988)],
        [pr(3300, incident=1988, checks=(old_failure, new_success))], [], now=NOW,
    )
    assert superseded["state"] == "BLOCKED_QUEUE"
    assert superseded["blocked"][0]["reasons"] == [
        "EXISTING_PR:3300", "EXISTING_PR_NO_REPAIR_EVIDENCE",
    ]
    new_failure = {**old_failure, "completedAt": iso(NOW - timedelta(minutes=5))}
    rerun_failed = mod.select_target(
        doc, [issue(1988)],
        [pr(3300, incident=1988, checks=(new_success, new_failure))], [], now=NOW,
    )
    assert rerun_failed["state"] == "TARGET_SELECTED"
    assert rerun_failed["selected"]["repair_evidence"] == [
        "WOW required-three regression",
    ]


def test_pr_without_repair_evidence_does_not_block_independent_work():
    doc = manifest(
        entry(1988, rank=1, keys=("NBA_PROPS",)),
        entry(1021, rank=2, stream="AUTONOMY_RESTORE",
              lease="P0_ENGINEERING_AUTONOMY", keys=("ENGINEERING_AUTONOMY",)),
    )
    passing = {
        "__typename": "CheckRun", "name": "WOW Independent QA exact-head",
        "status": "completed", "conclusion": "success",
    }
    result = mod.select_target(
        doc, [issue(1988), issue(1021)],
        [pr(3300, incident=1988, checks=(passing,))], [], now=NOW,
    )
    assert result["state"] == "TARGET_SELECTED"
    assert result["selected"]["incident_id"] == "1021"
    assert result["selected"]["resume_existing_pr"] is False
    blocked = {row["incident_id"]: row for row in result["blocked"]}
    assert blocked["1988"]["reasons"] == [
        "EXISTING_PR:3300", "EXISTING_PR_NO_REPAIR_EVIDENCE",
    ]


def test_failed_check_after_prior_success_is_new_evidence():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    old_issue = issue(1988, updated=NOW - timedelta(minutes=60))
    success = run(
        960, conclusion="success", updated=NOW - timedelta(minutes=20),
        created=NOW - timedelta(minutes=30),
    )
    check = {
        "__typename": "CheckRun", "name": "WOW Independent QA exact-head",
        "status": "completed", "conclusion": "failure",
        "completedAt": iso(NOW - timedelta(minutes=5)),
    }
    fresh_pr = pr(
        3300, incident=1988, updated=NOW - timedelta(minutes=30), checks=(check,),
    )
    result = mod.select_target(doc, [old_issue], [fresh_pr], [success], now=NOW)
    assert result["state"] == "TARGET_SELECTED"
    selected = result["selected"]
    assert selected["reason"] == "NEW_EVIDENCE_AFTER_PRIOR_ATTEMPT"
    assert selected["resume_existing_pr"] is True
    assert selected["repair_pr"] == 3300
    assert selected["repair_evidence"] == ["WOW Independent QA exact-head"]
    assert selected["diagnosis"]["classification"] == "NEW_EVIDENCE_AFTER_SUCCESS"
    assert selected["diagnosis"]["new_evidence"] is True
    assert selected["retry_count"] == 1

    stale_check = {**check, "completedAt": iso(NOW - timedelta(minutes=25))}
    stale_pr = pr(
        3300, incident=1988, updated=NOW - timedelta(minutes=30),
        checks=(stale_check,),
    )
    stale = mod.select_target(doc, [old_issue], [stale_pr], [success], now=NOW)
    assert stale["state"] == "BLOCKED_QUEUE"
    assert stale["blocked"][0]["reasons"] == ["PRIOR_ATTEMPT_NO_NEW_EVIDENCE"]


def test_lifecycle_rejects_resume_selection_without_repair_evidence():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    selection = mod.select_target(
        doc, [issue(1988)], [pr(3300, incident=1988)], [], now=NOW,
    )
    assert selection["state"] == "TARGET_SELECTED"
    for value in (None, [], [""], "failed"):
        broken = json.loads(json.dumps(selection))
        broken["selected"]["repair_evidence"] = value
        result = mod.reduce_lifecycle(
            {"selection": broken, "admission": None}, now=NOW,
        )
        assert result["status"] == "REJECTED", value
        assert result["stage"] == "INCIDENT_SELECTION"
        assert result["blockers"] == ["SELECTION_REPAIR_EVIDENCE_INVALID"]


@pytest.mark.parametrize("label", ["blocked", "no-autobuild", "no-auto-build"])
def test_recoverable_automation_holds_are_reevaluated_each_cycle(label):
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    result = mod.select_target(doc, [issue(1988, labels=(label,))], [], [], now=NOW)
    assert result["state"] == "TARGET_SELECTED"
    assert result["selected"]["incident_id"] == "1988"
    assert result["selected"]["recoverable_holds_reevaluated"] == [label]


@pytest.mark.parametrize("label", ["needs-owner", "security-hold", "do-not-automate",
                                   "duplicate", "wontfix"])
def test_explicit_owner_holds_always_block_selection(label):
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    result = mod.select_target(doc, [issue(1988, labels=(label,))], [], [], now=NOW)
    assert result["state"] == "BLOCKED_QUEUE"
    assert result["blocked"][0]["reasons"] == ["AUTOMATION_HOLD_LABEL:" + label]
    assert result["blocked"][0]["recoverable_holds_reevaluated"] == []
    unverified = mod.select_target(
        doc, [{"number": 1988, "title": "incident", "body": "", "state": "open",
               "updatedAt": iso(NOW - timedelta(minutes=5))}], [], [], now=NOW,
    )
    assert unverified["blocked"][0]["reasons"] == ["AUTOMATION_HOLD_LABEL:labels-unverified"]


def test_active_writer_blocks_dispatch_and_duplicate_writer_is_rejected():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    active = run(950, status="in_progress", conclusion=None,
                 updated=NOW - timedelta(minutes=1))
    result = mod.select_target(doc, [issue(1988)], [], [active], now=NOW)
    assert result["state"] == "BLOCKED_QUEUE"
    assert "WRITER_ACTIVE" in result["blocked_reason_codes"]
    assert result["selected"] is None
    route = mod.route_provider(result, providers())
    assert (route["action"], route["provider"]) == ("NO_ACTION", "none")

    # Legacy AUTO active writer is also a duplicate-writer fence.
    legacy = run(951, incident="AUTO", lease="GLOBAL", status="queued", conclusion=None)
    assert mod.select_target(doc, [issue(1988)], [], [legacy], now=NOW)["state"] == "BLOCKED_QUEUE"

    _, selection = eligible_selection()
    lease = {
        "incident_id": "1988", "lease_group": "P0_NBA_RESTORE",
        "worker_id": "github-actions:1:1", "lease_epoch": 1,
        "expires_at": iso(NOW + timedelta(hours=3)),
        "can_execute": False, "terminal_authority": "V17_TERMINAL_REDUCER",
    }
    provider_admission = {
        "incident_id": "1988", "provider": "openai", "status": "PROVIDER_ADMITTED",
        "can_execute": False, "terminal_authority": "V17_TERMINAL_REDUCER",
    }
    duplicate = mod.admit_writer(
        selection, writer_lease=lease, provider_admission=provider_admission,
        active_writer_runs=[run(952, status="in_progress", conclusion=None)],
    )
    assert duplicate["status"] == "REJECTED"
    assert duplicate["reason"] == "DUPLICATE_WRITER_REJECTED"
    assert duplicate["duplicate_writer"] is True
    admitted = mod.admit_writer(selection, writer_lease=lease,
                                provider_admission=provider_admission)
    assert admitted["status"] == "ADMITTED"
    assert admitted["duplicate_writer"] is False
    assert admitted["single_writer"] is True
    wrong_lease = mod.admit_writer(
        selection, writer_lease={**lease, "lease_group": "P0_OTHER"},
        provider_admission=provider_admission,
    )
    assert wrong_lease["reason"] == "WRITER_LEASE_INVALID"
    held_provider = mod.admit_writer(
        selection, writer_lease=lease,
        provider_admission={**provider_admission, "status": "HELD"},
    )
    assert held_provider["reason"] == "PROVIDER_NOT_ADMITTED"


# ---------------------------------------------------------------------------
# Prior attempts, retries, recovery
# ---------------------------------------------------------------------------

def test_reuses_diagnostic_receipt_until_new_issue_evidence():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    failed = run(901, conclusion="failure", updated=NOW - timedelta(minutes=20))
    unchanged = mod.select_target(
        doc, [issue(1988, updated=NOW - timedelta(minutes=60))], [], [failed], now=NOW,
    )
    assert unchanged["state"] == "BLOCKED_QUEUE"
    assert unchanged["blocked"][0]["reasons"] == ["PRIOR_ATTEMPT_NO_NEW_EVIDENCE"]
    assert unchanged["blocked"][0]["attempts"]["diagnosis"]["classification"] == (
        "FAILED_ATTEMPT_AWAITING_NEW_EVIDENCE")

    # A successful attempt that delivered an open PR reuses its receipt.
    delivered = mod.select_target(
        doc, [issue(1988, updated=NOW - timedelta(minutes=60))],
        [pr(3300, incident=1988, updated=NOW - timedelta(minutes=30))],
        [run(902, conclusion="success", updated=NOW - timedelta(minutes=20))], now=NOW,
    )
    assert delivered["state"] == "BLOCKED_QUEUE"
    assert delivered["blocked"][0]["reasons"] == ["PRIOR_ATTEMPT_NO_NEW_EVIDENCE"]
    assert delivered["blocked"][0]["attempts"]["diagnosis"]["classification"] == (
        "DELIVERED_ATTEMPT_AWAITING_DELIVERY_EVIDENCE")

    new_evidence = mod.select_target(
        doc, [issue(1988, updated=NOW - timedelta(minutes=5))], [], [failed], now=NOW,
    )
    assert new_evidence["state"] == "TARGET_SELECTED"
    assert new_evidence["selected"]["reason"] == "NEW_EVIDENCE_AFTER_PRIOR_ATTEMPT"
    assert new_evidence["selected"]["retry_count"] == 1
    assert new_evidence["selected"]["recovery"]["classification"] == "FAILED_ATTEMPT"
    assert new_evidence["selected"]["diagnosis"]["classification"] == "FAILED_ATTEMPT_NEW_EVIDENCE"


def test_failed_attempt_retries_on_new_pr_evidence_and_resumes_that_pr():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    failed = run(905, conclusion="failure", updated=NOW - timedelta(minutes=20))
    old_issue = issue(1988, updated=NOW - timedelta(minutes=60))
    stale_pr = pr(3300, incident=1988, updated=NOW - timedelta(minutes=30))
    stale = mod.select_target(doc, [old_issue], [stale_pr], [failed], now=NOW)
    assert stale["state"] == "BLOCKED_QUEUE"
    assert stale["blocked"][0]["reasons"] == ["PRIOR_ATTEMPT_NO_NEW_EVIDENCE"]

    fresh_pr = pr(3300, incident=1988, updated=NOW - timedelta(minutes=5))
    fresh = mod.select_target(doc, [old_issue], [fresh_pr], [failed], now=NOW)
    assert fresh["state"] == "TARGET_SELECTED"
    selected = fresh["selected"]
    assert selected["reason"] == "NEW_EVIDENCE_AFTER_PRIOR_ATTEMPT"
    assert selected["resume_existing_pr"] is True
    assert selected["repair_pr"] == 3300
    assert selected["diagnosis"]["new_evidence"] is True
    assert selected["diagnosis"]["classification"] == "FAILED_ATTEMPT_NEW_EVIDENCE"


def test_successful_zero_work_cycle_is_unproductive_and_recovers_with_bounded_retries():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    old_issue = issue(1988, updated=NOW - timedelta(hours=2))
    fresh_success = run(940, conclusion="success", updated=NOW - timedelta(minutes=5))
    backoff = mod.select_target(doc, [old_issue], [], [fresh_success], now=NOW)
    assert backoff["state"] == "BLOCKED_QUEUE"
    assert backoff["blocked"][0]["reasons"] == ["RETRY_BACKOFF_ACTIVE"]
    assert backoff["blocked"][0]["attempts"]["diagnosis"]["classification"] == "ZERO_WORK_SUCCESS"
    assert backoff["blocked"][0]["attempts"]["diagnosis"]["cycle_result"] == "UNPRODUCTIVE"

    elapsed = run(941, conclusion="success", updated=NOW - timedelta(minutes=20))
    recovered = mod.select_target(doc, [old_issue], [], [elapsed], now=NOW)
    assert recovered["state"] == "TARGET_SELECTED"
    selected = recovered["selected"]
    assert selected["reason"] == "RECOVERY_AFTER_UNPRODUCTIVE_CYCLE"
    assert selected["recovery"]["classification"] == "ZERO_WORK_SUCCESS"
    assert selected["recovery"]["cycle_result"] == "UNPRODUCTIVE"
    assert selected["recovery"]["trigger"] == "RECOVERY_AFTER_UNPRODUCTIVE_CYCLE"
    assert selected["recovery"]["resume_from"] == "INVESTIGATE"
    assert selected["diagnosis"]["cycle_result"] == "UNPRODUCTIVE"
    assert selected["retry_count"] == 1
    assert mod.route_provider(recovered, providers())["selection_reason"] == (
        "RECOVERY_AFTER_UNPRODUCTIVE_CYCLE")

    capped_runs = [
        run(950 + index, conclusion="success",
            updated=NOW - timedelta(minutes=60 - index * 10),
            created=NOW - timedelta(minutes=70 - index * 10))
        for index in range(3)
    ]
    capped = mod.select_target(doc, [old_issue], [], capped_runs, now=NOW)
    assert capped["state"] == "BLOCKED_QUEUE"
    assert capped["blocked"][0]["reasons"] == ["ATTEMPT_CAP_REACHED"]
    assert capped["blocked"][0]["attempts"]["diagnosis"]["classification"] == "ZERO_WORK_SUCCESS"


def test_attempt_cap_is_bounded_per_window():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    runs = [
        run(910 + index, conclusion="failure",
            updated=NOW - timedelta(minutes=50 - index * 10),
            created=NOW - timedelta(minutes=60 - index * 10))
        for index in range(3)
    ]
    capped = mod.select_target(
        doc, [issue(1988, updated=NOW - timedelta(minutes=1))], [], runs, now=NOW,
    )
    assert capped["state"] == "BLOCKED_QUEUE"
    assert capped["blocked"][0]["reasons"] == ["ATTEMPT_CAP_REACHED"]
    # The same three receipts fall outside the 24h window only after expiry.
    later = mod.select_target(
        doc, [issue(1988, updated=NOW + timedelta(hours=25))], [], runs,
        now=NOW + timedelta(hours=25),
    )
    assert later["state"] == "TARGET_SELECTED"


@pytest.mark.parametrize("conclusion", ["cancelled", "timed_out", "startup_failure"])
def test_interrupted_execution_recovers_after_backoff(conclusion):
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    fresh = run(920, conclusion=conclusion, updated=NOW - timedelta(minutes=5))
    backoff = mod.select_target(doc, [issue(1988)], [], [fresh], now=NOW)
    assert backoff["state"] == "BLOCKED_QUEUE"
    assert backoff["blocked"][0]["reasons"] == ["RETRY_BACKOFF_ACTIVE"]

    elapsed = run(921, conclusion=conclusion, updated=NOW - timedelta(minutes=20))
    recovered = mod.select_target(doc, [issue(1988)], [], [elapsed], now=NOW)
    assert recovered["state"] == "TARGET_SELECTED"
    selected = recovered["selected"]
    assert selected["reason"] == "RECOVERY_AFTER_INTERRUPTED_EXECUTION"
    assert selected["recovery"]["classification"] == "INTERRUPTED_EXECUTION"
    assert selected["recovery"]["previous_conclusion"] == conclusion
    assert selected["recovery"]["backoff_elapsed"] is True
    assert selected["retry_count"] == 1


def test_unverifiable_attempt_or_issue_timestamps_fail_closed():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    bad_run = run(930, conclusion="timed_out")
    bad_run.pop("updatedAt")
    unverified = mod.select_target(doc, [issue(1988)], [], [bad_run], now=NOW)
    assert unverified["state"] == "BLOCKED_QUEUE"
    assert "PRIOR_ATTEMPT_UNVERIFIED" in unverified["blocked"][0]["reasons"]
    bad_issue = issue(1988)
    bad_issue["updatedAt"] = "not-a-time"
    result = mod.select_target(doc, [bad_issue], [], [run(931)], now=NOW)
    assert result["state"] == "BLOCKED_QUEUE"
    assert "ISSUE_TIMESTAMP_UNVERIFIED" in result["blocked"][0]["reasons"]


# ---------------------------------------------------------------------------
# Credit-aware provider routing
# ---------------------------------------------------------------------------

def test_exhausted_openai_credits_route_to_authorized_anthropic_fallback():
    _, selection = eligible_selection()
    route = mod.route_provider(selection, providers(**{
        "openai": {"configured": True,
                   "last_failure": {"code": "OPENAI_API_QUOTA_EXCEEDED", "age_minutes": 5000}},
        "anthropic": {"configured": True, "runs_today": 1, "daily_cap": 2},
    }))
    assert route["action"] == "DISPATCH"
    assert route["provider"] == "anthropic"
    assert "CIRCUIT_BREAKER:OPENAI_API_QUOTA_EXCEEDED" in route["reason"]
    assert route["target_incident"] == "1988"
    assert route["lease_group"] == "P0_NBA_RESTORE"
    assert route["independent_fallback_allowed"] is False
    assert route["can_execute"] is False
    assert route["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert route["provider_states"]["openai"]["available"] is False


def test_persistent_quota_never_heals_without_credential_evidence():
    _, selection = eligible_selection()
    very_old = mod.route_provider(selection, providers(**{
        "openai": {"configured": True,
                   "last_failure": {"code": "OPENAI_API_QUOTA_EXCEEDED", "age_minutes": 999999}},
    }))
    assert very_old["provider"] == "anthropic"
    restored_probe = mod.route_provider(selection, providers(**{
        "openai": {"configured": True,
                   "last_failure": {"code": "OPENAI_API_KEY_MISSING", "age_minutes": 90}},
    }))
    assert restored_probe["provider"] == "openai"
    assert restored_probe["reason"] == "CREDENTIAL_RESTORED_PRIMARY_PROBE:OPENAI_API_KEY_MISSING"


def test_credit_exhausted_providers_do_not_repeat_launches():
    _, selection = eligible_selection()
    status = providers(**{
        "openai": {"configured": True,
                   "last_failure": {"code": "OPENAI_API_QUOTA_EXCEEDED", "age_minutes": 5000}},
        "anthropic": {"configured": True, "runs_today": 0, "daily_cap": 2,
                      "last_failure": {"code": "ANTHROPIC_API_CREDIT_EXHAUSTED", "age_minutes": 60}},
        "gemini": {"authorized": False},
    })
    route = mod.route_provider(selection, status)
    assert route["action"] == "SURVIVAL"
    assert route["provider"] == "deterministic"
    assert route["provider_generation_allowed"] is False
    assert route["deterministic_checks_allowed"] is True
    assert route["independent_fallback_allowed"] is True
    assert "ANTHROPIC_CREDIT_BLOCKED:ANTHROPIC_API_CREDIT_EXHAUSTED" in route["reason"]
    assert "OPENAI=OPENAI" not in route["reason"]  # no raw secrets/payloads
    # With independent fallback unauthorized, survival stays deterministic only.
    status["independent"] = {"authorized": False}
    assert mod.route_provider(selection, status)["independent_fallback_allowed"] is False
    # A blocked queue never launches a provider even when providers are healthy.
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    blocked = mod.select_target(doc, [issue(1988, labels=("needs-owner",))], [], [], now=NOW)
    assert mod.route_provider(blocked, providers())["action"] == "NO_ACTION"


def test_anthropic_daily_cap_and_bounded_reprobe():
    _, selection = eligible_selection()
    capped = mod.route_provider(selection, providers(**{
        "openai": {"configured": False, "last_failure": None},
        "anthropic": {"configured": True, "runs_today": 2, "daily_cap": 2},
    }))
    assert capped["provider"] == "deterministic"
    assert "ANTHROPIC_DAILY_CAP_REACHED" in capped["reason"]

    blocked = mod.route_provider(selection, providers(**{
        "openai": {"configured": False, "last_failure": None},
        "anthropic": {"configured": True, "runs_today": 0, "daily_cap": 2,
                      "last_failure": {"code": "ANTHROPIC_API_CREDIT_EXHAUSTED",
                                       "age_minutes": 100}},
    }))
    assert blocked["provider"] == "deterministic"
    reprobe = mod.route_provider(selection, providers(**{
        "openai": {"configured": False, "last_failure": None},
        "anthropic": {"configured": True, "runs_today": 0, "daily_cap": 2,
                      "last_failure": {"code": "ANTHROPIC_API_CREDIT_EXHAUSTED",
                                       "age_minutes": 1440}},
    }))
    assert reprobe["provider"] == "anthropic"
    assert "ANTHROPIC_BOUNDED_REPROBE" in reprobe["reason"]


def test_transient_openai_rate_limit_cooldown_and_gemini_authorized_route():
    _, selection = eligible_selection()
    cooling = mod.route_provider(selection, providers(**{
        "openai": {"configured": True,
                   "last_failure": {"code": "OPENAI_API_RATE_LIMITED", "age_minutes": 30}},
    }))
    assert cooling["provider"] == "anthropic"
    elapsed = mod.route_provider(selection, providers(**{
        "openai": {"configured": True,
                   "last_failure": {"code": "OPENAI_API_RATE_LIMITED", "age_minutes": 130}},
    }))
    assert elapsed["provider"] == "openai"
    gemini = mod.route_provider(selection, providers(**{
        "openai": {"configured": True,
                   "last_failure": {"code": "OPENAI_API_QUOTA_EXCEEDED", "age_minutes": 5000}},
        "anthropic": {"configured": False},
        "gemini": {"authorized": True, "reason": "GEMINI_CANARY_HEALTHY"},
    }))
    assert gemini["provider"] == "gemini"
    assert gemini["reason"].startswith("FALLBACK_GEMINI:")


def test_malformed_provider_state_fails_closed():
    _, selection = eligible_selection()
    malformed = mod.route_provider(selection, providers(**{
        "openai": {"configured": "yes", "last_failure": None},
        "anthropic": {"configured": True, "runs_today": "0", "daily_cap": 2},
        "gemini": {"authorized": "true"},
    }))
    assert malformed["action"] == "SURVIVAL"
    assert "OPENAI_STATE_UNVERIFIED" in malformed["reason"]
    assert "ANTHROPIC_USAGE_UNVERIFIED" in malformed["reason"]
    bad_age = mod.route_provider(selection, providers(**{
        "openai": {"configured": True,
                   "last_failure": {"code": "OPENAI_API_RATE_LIMITED", "age_minutes": -5}},
    }))
    assert bad_age["provider"] == "anthropic"
    assert "OPENAI_STATE_UNVERIFIED" in bad_age["reason"]


# ---------------------------------------------------------------------------
# Local heartbeat recovery
# ---------------------------------------------------------------------------

def heartbeat(run_id: int | None = 700, *, expiry: datetime | None = None,
              mode: str = "RUNNING", lease: str = "P0_NBA_RESTORE") -> dict:
    lines = [
        f"<!-- WOW_DUAL_STREAM_HEARTBEAT:{lease} -->",
        "### WOW V17 dual-stream dispatcher heartbeat",
    ]
    if run_id is not None:
        lines.append(f"- workflow_run_id: {run_id}")
    lines.extend([
        f"- lease_expires_at: {iso(expiry or (NOW + timedelta(hours=1)))}",
        f"- worker_mode: {mode}",
        "- can_execute: false",
    ])
    return {"id": 1138, "body": "\n".join(lines)}


def test_expired_local_reservation_is_recoverable():
    comments = [heartbeat(700, expiry=NOW - timedelta(minutes=1))]
    rows = remote.local_heartbeat_state(comments, now=NOW)
    assert rows[0]["state"] == "EXPIRED"
    remote.assert_no_local_writer(comments, now=NOW)  # no raise
    state = mod.diagnose_local_writer(comments, now=NOW)
    assert state["state"] == "RECOVERABLE_LOCAL_WRITER"
    assert state["recovery_allowed"] is True
    assert state["reason"] == "EXPIRED_LOCAL_LEASE"


def test_abandoned_execution_is_recoverable_only_with_completed_run_proof():
    comments = [heartbeat(700)]
    # Any GitHub-verified completed run (cancelled, failed or successful) proves
    # the run cannot still be writing, even with a future lease expiry.
    for conclusion in ("cancelled", "failure", "success"):
        abandoned_runs = {700: {"id": 700, "status": "completed", "conclusion": conclusion}}
        rows = remote.local_heartbeat_state(
            comments, get_run=lambda rid: abandoned_runs.get(rid), now=NOW,
        )
        assert rows[0]["state"] == "ABANDONED"
        remote.assert_no_local_writer(
            comments, get_run=lambda rid: abandoned_runs.get(rid), now=NOW,
        )
        state = mod.diagnose_local_writer(
            comments, get_run=lambda rid: abandoned_runs.get(rid), now=NOW,
        )
        assert state["state"] == "RECOVERABLE_LOCAL_WRITER"
        assert state["reason"] == "ABANDONED_EXECUTION_VERIFIED"
        assert state["action"] == "RELEASE_STALE_HEARTBEAT"
    unknown_conclusion = {700: {"id": 700, "status": "completed", "conclusion": None}}
    assert mod.diagnose_local_writer(
        comments, get_run=lambda rid: unknown_conclusion.get(rid), now=NOW,
    )["state"] == "ACTIVE_LOCAL_WRITER"

    active_runs = {700: {"id": 700, "status": "in_progress", "conclusion": None}}
    active = mod.diagnose_local_writer(comments, get_run=lambda rid: active_runs.get(rid), now=NOW)
    assert active["state"] == "ACTIVE_LOCAL_WRITER"
    assert active["recovery_allowed"] is False
    with pytest.raises(remote.ProviderUnavailable):
        remote.assert_no_local_writer(comments, get_run=lambda rid: active_runs.get(rid), now=NOW)
    # Unverifiable run/API failure stays fail-closed.
    with pytest.raises(remote.ProviderUnavailable):
        remote.assert_no_local_writer(comments, get_run=lambda rid: None, now=NOW)

    def unavailable(_rid):
        raise RuntimeError("api unavailable")

    with pytest.raises(remote.ProviderUnavailable):
        remote.assert_no_local_writer(comments, get_run=unavailable, now=NOW)


def test_unverified_or_malformed_heartbeat_blocks_recovery():
    missing_id = heartbeat(None, expiry=NOW + timedelta(hours=1))
    with pytest.raises(remote.ProviderUnavailable):
        remote.assert_no_local_writer([missing_id], get_run=lambda rid: None, now=NOW)
    missing_expiry = {"body": "<!-- WOW_DUAL_STREAM_HEARTBEAT:GLOBAL -->\n- worker_mode: RUNNING\n- workflow_run_id: 700"}
    state = mod.diagnose_local_writer([missing_expiry], get_run=lambda rid: None, now=NOW)
    assert state["state"] == "ACTIVE_LOCAL_WRITER"
    assert state["recovery_allowed"] is False
    invalid = {"body": 123}
    assert mod.diagnose_local_writer([invalid], now=NOW)["state"] == "INVALID_LOCAL_WRITER"
    with pytest.raises(remote.ProviderUnavailable):
        remote.assert_no_local_writer([invalid], now=NOW)


# ---------------------------------------------------------------------------
# Lifecycle and checkpoints
# ---------------------------------------------------------------------------

def full_evidence(incident: str = "1988", *, provider: str = "anthropic",
                  head_sha: str = HEAD_A, pr_number: int = 4001,
                  worker_run_id: str = "8801", lease_epoch: int = 1) -> dict:
    number = int(incident)
    lease_group = "P0_NBA_RESTORE" if incident == "1988" else "P0_ENGINEERING_AUTONOMY"
    key = "NBA_PROPS" if incident == "1988" else "ENGINEERING_AUTONOMY"
    doc = manifest(entry(number, rank=1, lease=lease_group, stream="NBA_PROPS_RESTORE",
                         keys=(key,)))
    selection = mod.select_target(doc, [issue(number)], [], [], now=NOW)
    assert selection["state"] == "TARGET_SELECTED"
    provider_status = providers(**{
        "openai": {"configured": True, "last_failure": None} if provider == "openai" else {
            "configured": True,
            "last_failure": {"code": "OPENAI_API_QUOTA_EXCEEDED", "age_minutes": 5000},
        },
    })
    if provider == "gemini":
        provider_status["anthropic"] = {"configured": False}
        provider_status["gemini"] = {"authorized": True, "reason": "GEMINI_CANARY_HEALTHY"}
    route = mod.route_provider(selection, provider_status)
    assert route["provider"] == provider
    admission = mod.admit_writer(
        selection,
        writer_lease={
            "incident_id": incident, "lease_group": lease_group,
            "worker_id": f"github-actions:{worker_run_id}:1", "lease_epoch": lease_epoch,
            "expires_at": iso(NOW + timedelta(hours=3)),
            "can_execute": False, "terminal_authority": "V17_TERMINAL_REDUCER",
        },
        provider_admission={
            "incident_id": incident, "provider": provider,
            "status": "PROVIDER_ADMITTED", "can_execute": False,
            "terminal_authority": "V17_TERMINAL_REDUCER",
        },
    )
    assert admission["status"] == "ADMITTED"
    release = mod.build_writer_release(
        admission, lease_state="RELEASED_ON_DELIVERY", released_at=NOW,
    )
    receipt_provider = {"openai": "openai", "anthropic": "claude", "gemini": "automation"}[provider]
    return {
        "cycle_id": f"cycle-{incident}",
        "incident_id": incident,
        "now": iso(NOW),
        "selection": selection,
        "admission": {
            "incident_id": incident, "duplicate_writer": False, "single_writer": True,
            "writer_lease": admission["writer_lease"],
            "provider_admission": admission["provider_admission"],
        },
        "dispatch": {
            "action": "DISPATCH", "provider": provider, "target_incident": incident,
            "lease_group": lease_group, "worker_run_id": worker_run_id,
            "single_writer": True, "duplicate_dispatch": False,
            "can_execute": False, "terminal_authority": "V17_TERMINAL_REDUCER",
        },
        "regression": {
            "incident_id": incident, "worker_run_id": worker_run_id,
            "status": "PASSED", "exit_code": 0, "tests_run": 12,
            "command": "pytest -q test_v17_engineering_autonomous_restoration.py",
            "head_sha": head_sha,
        },
        "pr": {
            "number": pr_number, "url": f"{mod.PR_URL_PREFIX}{pr_number}",
            "incident_id": incident, "head_sha": head_sha,
            "base_ref": "main", "duplicate_pr": False,
        },
        "receipt": {
            "receipt_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{incident}:{pr_number}")),
            "incident_id": incident, "provider": receipt_provider,
            "role": "implementer", "worker_run_id": worker_run_id,
            "lease_id": admission["writer_lease"]["lease_id"],
            "lease_epoch": lease_epoch, "priority": "P0", "change_class": "B",
            "pr_number": pr_number, "head_sha": head_sha,
            "disposition": "PR_CREATED",
            "tests": ["pytest -q test_v17_engineering_autonomous_restoration.py"],
            "qa_decision": "PASS", "retry_count": 0, "can_execute": False,
        },
        "release": dict(release),
    }


def test_complete_lifecycle_is_productive_and_releases_writer():
    result = mod.reduce_lifecycle(full_evidence(), now=NOW)
    assert result["status"] == "PRODUCTIVE_CYCLE"
    assert result["productive"] is True
    assert result["stage"] == "COMPLETE"
    assert result["completed_stages"] == list(mod.LIFECYCLE_STAGES)
    assert result["blockers"] == []
    assert result["can_execute"] is False
    assert result["terminal_authority"] == "V17_TERMINAL_REDUCER"
    checkpoint = result["checkpoint"]
    assert checkpoint["completed_stages"] == list(mod.LIFECYCLE_STAGES)
    assert checkpoint["verified"]["pr_number"] == 4001
    assert checkpoint["verified"]["head_sha"] == HEAD_A
    assert checkpoint["can_execute"] is False
    assert checkpoint["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_lifecycle_rejects_incomplete_or_tampered_evidence():
    base = full_evidence()
    missing_release = {**base}
    missing_release.pop("release")
    incomplete = mod.reduce_lifecycle(missing_release, now=NOW)
    assert incomplete["status"] == "INCOMPLETE"
    assert incomplete["stage"] == "WRITER_RELEASE"
    assert incomplete["productive"] is False
    assert incomplete["completed_stages"] == list(mod.LIFECYCLE_STAGES[:-1])

    cases = []
    dup = json.loads(json.dumps(base))
    dup["admission"]["duplicate_writer"] = True
    cases.append((dup, "DUPLICATE_WRITER_NOT_REJECTED"))

    wrong_head = json.loads(json.dumps(base))
    wrong_head["pr"]["head_sha"] = HEAD_B
    cases.append((wrong_head, "PR_HEAD_SHA_MISMATCH"))

    failed_regression = json.loads(json.dumps(base))
    failed_regression["regression"]["exit_code"] = 1
    cases.append((failed_regression, "REGRESSION_EXIT_NONZERO"))

    non_productive_receipt = json.loads(json.dumps(base))
    non_productive_receipt["receipt"]["disposition"] = "IN_PROGRESS"
    cases.append((non_productive_receipt, "RECEIPT_DISPOSITION_NOT_PRODUCTIVE"))

    authority = json.loads(json.dumps(base))
    authority["receipt"]["can_execute"] = True
    cases.append((authority, "RECEIPT_AUTHORITY_INVALID"))

    held_release = json.loads(json.dumps(base))
    held_release["release"]["worker_mode"] = "RUNNING"
    cases.append((held_release, "RELEASE_MODE_NOT_SAFE_HOLD"))

    wrong_release_state = json.loads(json.dumps(base))
    wrong_release_state["release"]["lease_state"] = "RELEASED_ON_FAILURE"
    cases.append((wrong_release_state, "RELEASE_STATE_NOT_PRODUCTIVE"))

    still_active = json.loads(json.dumps(base))
    still_active["release"]["lease_expires_at"] = iso(NOW + timedelta(hours=1))
    cases.append((still_active, "RELEASE_LEASE_STILL_ACTIVE"))

    for evidence, code in cases:
        result = mod.reduce_lifecycle(evidence, now=NOW)
        assert result["status"] == "REJECTED", (code, result)
        assert result["productive"] is False
        assert code in result["blockers"], (code, result["blockers"])


def test_durable_checkpoint_resumes_without_repeating_completed_stages(tmp_path):
    evidence = full_evidence("1021", provider="openai", head_sha=HEAD_B,
                             pr_number=4002, worker_run_id="8802", lease_epoch=2)
    partial = {
        "cycle_id": evidence["cycle_id"], "incident_id": "1021",
        "selection": evidence["selection"], "admission": evidence["admission"],
        "dispatch": evidence["dispatch"], "now": evidence["now"],
    }
    interrupted = mod.reduce_lifecycle(partial, now=NOW)
    assert interrupted["status"] == "INCOMPLETE"
    assert interrupted["stage"] == "REGRESSION_VERIFICATION"
    assert interrupted["completed_stages"] == list(mod.LIFECYCLE_STAGES[:3])
    checkpoint_path = tmp_path / "checkpoint.json"
    checkpoint_path.write_text(json.dumps(interrupted["checkpoint"]), encoding="utf-8")
    checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    resumed = mod.reduce_lifecycle(
        {**evidence, "selection": None, "admission": None, "dispatch": None},
        checkpoint=checkpoint, now=NOW,
    )
    assert resumed["status"] == "PRODUCTIVE_CYCLE"
    assert resumed["productive"] is True
    assert resumed["resumed_from_checkpoint"] is True
    assert resumed["completed_stages"] == list(mod.LIFECYCLE_STAGES)
    tampered = dict(checkpoint, completed_stages=["ADMISSION"])
    invalid = mod.reduce_lifecycle(evidence, checkpoint=tampered, now=NOW)
    assert invalid["status"] == "INVALID_CHECKPOINT"
    assert "CHECKPOINT_STAGES_INVALID" in invalid["blockers"]


def test_malformed_issue_timestamp_fails_closed_for_fresh_target():
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    for mutate in (lambda row: row.pop("updatedAt"), lambda row: row.update({"updatedAt": "bad"})):
        fresh = issue(1988)
        mutate(fresh)
        result = mod.select_target(doc, [fresh], [], [], now=NOW)
        assert result["state"] == "BLOCKED_QUEUE"
        assert "ISSUE_TIMESTAMP_UNVERIFIED" in result["blocked_reason_codes"]
        assert result["selected"] is None


def test_gemini_authorized_route_completes_lifecycle_with_valid_receipt():
    result = mod.reduce_lifecycle(full_evidence("1988", provider="gemini"), now=NOW)
    assert result["status"] == "PRODUCTIVE_CYCLE", result
    assert result["productive"] is True
    assert result["blockers"] == []


def test_completed_checkpoint_requires_and_validates_final_evidence():
    evidence = full_evidence()
    done = mod.reduce_lifecycle(evidence, now=NOW)
    checkpoint = done["checkpoint"]
    assert "receipt_id" in checkpoint["verified"]
    missing = mod.reduce_lifecycle({}, checkpoint=checkpoint, now=NOW)
    assert missing["status"] == "REJECTED"
    assert missing["productive"] is False
    assert any(code.startswith("CHECKPOINT_FINAL_EVIDENCE_MISSING:") for code in missing["blockers"])
    tampered = json.loads(json.dumps(evidence))
    tampered["release"]["worker_mode"] = "RUNNING"
    rejected = mod.reduce_lifecycle(tampered, checkpoint=checkpoint, now=NOW)
    assert rejected["status"] == "REJECTED"
    assert "RELEASE_MODE_NOT_SAFE_HOLD" in rejected["blockers"]
    valid = mod.reduce_lifecycle(evidence, checkpoint=checkpoint, now=NOW)
    assert valid["status"] == "PRODUCTIVE_CYCLE"
    assert valid["resumed_from_checkpoint"] is True


def test_cursor_reservation_verifies_abandoned_local_writer():
    class CursorApi:
        def __init__(self):
            self.paths = []

        def request(self, path, body=None, method="GET"):
            self.paths.append((method, path))
            if "/actions/runs/700" in path:
                return {"id": 700, "status": "completed", "conclusion": "cancelled"}
            return {"id": 901}

    api = CursorApi()
    comment_id, result = remote.reserve_cursor(
        api, [heartbeat(700, expiry=datetime.now(timezone.utc) + timedelta(hours=1))],
        incident="1988", main_sha=MAIN_SHA,
        pr_number=4001, pr_sha=HEAD_A, cursor_agent_id="agent-1",
        worker_id="github-actions:1:1", branch="cursor/fix-1988",
    )
    assert comment_id == 901
    assert result["status"] == "CURSOR_LAUNCH_RESERVED"
    assert ("GET", "/repos/gregoryharper84-ship-it/WOW-Dashboard/actions/runs/700") in api.paths


def test_two_productive_unattended_cycles_acceptance(tmp_path):
    result = mod.run_acceptance(workdir=tmp_path, now=NOW)
    assert result["status"] == "ACCEPTED"
    assert result["productive_cycles"] == 2
    assert result["required_productive_cycles"] == 2
    assert result["offline"] is True
    assert result["live_dispatch_executed"] is False
    assert result["can_execute"] is False
    assert result["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert (tmp_path / "cycle-1021-checkpoint.json").is_file()
    cycle_a, cycle_b = result["cycles"]
    assert (cycle_a["incident_id"], cycle_a["status"], cycle_a["provider"]) == (
        "1988", "PRODUCTIVE_CYCLE", "anthropic",
    )
    assert "OPENAI_API_QUOTA_EXCEEDED" in cycle_a["route_reason"]
    assert cycle_a["productive"] is True
    assert cycle_a["selected_reason"] == "ELIGIBLE_RAPID_P0"
    assert cycle_a["writer_release"]["lease_state"] == "RELEASED_ON_DELIVERY"
    assert cycle_b["incident_id"] == "1021"
    assert cycle_b["status"] == "PRODUCTIVE_CYCLE"
    assert cycle_b["productive"] is True
    assert cycle_b["selected_reason"] == "RECOVERY_AFTER_INTERRUPTED_EXECUTION"
    assert cycle_b["resumed_from_checkpoint"] is True
    assert cycle_b["checkpoint_saved_stage"] == "REGRESSION_VERIFICATION"
    assert cycle_b["provider"] == "openai"
    assert result["no_action_check"]["productive"] is False
    assert result["no_action_check"]["selection_state"] == "EMPTY_QUEUE"


def test_cli_select_route_and_acceptance(tmp_path):
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    files = {
        "manifest": doc,
        "issues": [issue(1988, labels=("needs-owner",))],
        "prs": [],
        "runs": [],
        "providers": providers(),
    }
    for name, payload in files.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(payload))
    github_output = tmp_path / "github-output"
    github_output.write_text("")
    env = dict(os.environ)
    script = ENGINE / "v17" / "engineering_autonomous_dispatch.py"
    selected = subprocess.run(
        [sys.executable, str(script), "select",
         "--manifest", str(tmp_path / "manifest.json"),
         "--issues", str(tmp_path / "issues.json"),
         "--prs", str(tmp_path / "prs.json"),
         "--runs", str(tmp_path / "runs.json"),
         "--now", iso(NOW), "--output", str(tmp_path / "selection.json"),
         "--github-output", str(github_output)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert selected.returncode == 0, selected.stderr
    selection = json.loads((tmp_path / "selection.json").read_text())
    assert selection["state"] == "BLOCKED_QUEUE"
    output = github_output.read_text()
    assert "selection_state=BLOCKED_QUEUE" in output
    assert "selection_reason=BLOCKED_QUEUE:" in output
    route = subprocess.run(
        [sys.executable, str(script), "route",
         "--selection", str(tmp_path / "selection.json"),
         "--providers", str(tmp_path / "providers.json")],
        capture_output=True, text=True, env=env, check=False,
    )
    assert route.returncode == 0, route.stderr
    routed = json.loads(route.stdout)
    assert (routed["action"], routed["provider"]) == ("NO_ACTION", "none")
    acceptance = subprocess.run(
        [sys.executable, str(script), "acceptance", "--now", iso(NOW)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert acceptance.returncode == 0, acceptance.stderr
    accepted = json.loads(acceptance.stdout)
    assert accepted["status"] == "ACCEPTED"
    assert accepted["productive_cycles"] == 2


# ---------------------------------------------------------------------------
# Workflow wiring and protected controls
# ---------------------------------------------------------------------------

def _workflow(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def _route_script() -> str:
    text = _workflow("wow-v17-engineering-provider-dispatcher.yml")
    section = text.split("      - name: Resolve provider action", 1)[1]
    return textwrap.dedent(
        section.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0]
    )


def _selection_step_run() -> str:
    doc = yaml.safe_load(_workflow("wow-v17-engineering-provider-dispatcher.yml"))
    step = next(
        item for item in doc["jobs"]["provider-control"]["steps"]
        if item.get("name") == "Diagnose autonomous engineering queue and select single target"
    )
    return step["run"]


def test_provider_dispatcher_runs_queue_diagnosis_before_provider_routing():
    text = _workflow("wow-v17-engineering-provider-dispatcher.yml")
    doc = yaml.safe_load(text)
    names = [step.get("name") for step in doc["jobs"]["provider-control"]["steps"]]
    assert names.index("Diagnose autonomous engineering queue and select single target") < names.index("Resolve provider action")
    assert "if: steps.route.outputs.action == 'DISPATCH'" in text
    queue_step = doc["jobs"]["provider-control"]["steps"][names.index(
        "Diagnose autonomous engineering queue and select single target"
    )]
    conditions = queue_step["if"]
    assert "github.event_name == 'schedule'" in conditions
    assert "wow-v17-nightly-engineering-scan" in conditions
    assert "github.event.workflow_run.conclusion != 'success'" in conditions
    for worker in (
        "wow-v17-chatgpt-engineering-worker",
        "wow-v17-claude-engineering-worker",
        "wow-v17-gemini-engineering-worker",
    ):
        assert worker in conditions
    assert "inputs.force_provider == 'auto'" in conditions
    run = queue_step["run"]
    assert "--json number,title,body,state,updatedAt,labels" in run
    assert "isCrossRepository" in run and "changedFiles" in run and "files" in run
    assert "AUTO_BLOCKED_FAILOVER: ${{ steps.queue.outputs.blocked_failover }}" in text
    assert "AUTO_ELIGIBLE_P0_INCIDENTS: ${{ steps.queue.outputs.eligible_p0_incidents }}" in text
    assert "--limit 1000" in run
    assert "OPEN_ISSUE_INVENTORY_TRUNCATED" in run
    assert "OPEN_PR_INVENTORY_TRUNCATED" in run
    assert "WORKER_RUN_INVENTORY_TRUNCATED" in run
    assert "RUN_HISTORY_DAYS=90" in run
    assert "RUN_WINDOW_DAYS=30" in run
    assert "actions/workflows/${worker}/runs?per_page=100&page=${page}" in run
    assert '"&created=${created}"' in run
    assert "for status in queued in_progress waiting requested pending" in run
    assert "WORKER_RUN_INVENTORY_UNREADABLE" in run
    assert "WORKER_RUN_INVENTORY_INVALID" in run
    assert "WORKER_RUN_INVENTORY_INCOMPLETE" in run
    assert "engineering_autonomous_dispatch.py select" in run
    assert "files,updatedAt,statusCheckRollup" in run
    # Files and checks are read per App PR, never in the all-open-PR listing.
    listing = run.split("gh pr list", 1)[1].split("wow-autonomous-prs.json", 1)[0]
    assert "statusCheckRollup" not in listing and "files" not in listing
    assert 'select(.author.login == "app/wow-engineering" and .isDraft == false)' in run
    assert "AUTO_SELECTION_STATE: ${{ steps.queue.outputs.selection_state }}" in text
    assert "AUTO_TARGET_INCIDENT: ${{ steps.queue.outputs.selected_incident }}" in text
    assert "AUTO_SELECTED_REASON: ${{ steps.queue.outputs.selected_reason }}" in text
    assert "AUTO_SELECTION_LEASE_GROUP: ${{ steps.queue.outputs.selected_lease_group }}" in text
    assert "AUTO_SELECTED_REPAIR_PR: ${{ steps.queue.outputs.selected_repair_pr }}" in text
    assert "AUTO_SELECTED_REPAIR_HEAD_SHA: ${{ steps.queue.outputs.selected_repair_head_sha }}" in text
    route = _route_script()
    assert "blocked_failover_recovered" in route
    assert "eligible_p0_incidents" in route
    assert "AUTO_SELECTION_REPAIR_TARGET_INVALID" in route
    assert "REPAIR_TARGET_PROVIDER_UNSUPPORTED" in route
    assert '[ -z "$repair_pr" ] && gemini_backup_ready' in route
    assert '[ -z "$repair_pr" ] && gemini_canary_healthy' in route
    assert 'echo "repair_pr=$repair_pr" >> "$GITHUB_OUTPUT"' in route
    assert 'echo "repair_head_sha=$repair_head_sha" >> "$GITHUB_OUTPUT"' in route
    assert '-f eligible_p0_incidents="$ELIGIBLE_P0_INCIDENTS"' in text
    assert '-f repair_pr="$REPAIR_PR"' in text
    assert '-f repair_head_sha="$REPAIR_HEAD_SHA"' in text
    for worker in ("wow-v17-chatgpt-engineering-worker.yml",
                   "wow-v17-claude-engineering-worker.yml"):
        worker_text = _workflow(worker)
        assert "eligible_p0_incidents:" in worker_text
        assert "ELIGIBLE_P0_INCIDENTS: ${{ inputs.eligible_p0_incidents }}" in worker_text
        assert '--eligible-p0-incidents "${ELIGIBLE_P0_INCIDENTS:-UNVERIFIED}"' in worker_text
        assert "ADOPT_EXISTING_SOURCE_PR" in worker_text
        assert "Require exact-head failed-check repair evidence" in worker_text
        assert "amrt_repair_binding.py verify-evidence" in worker_text
    assert "selection_blocked" in route
    assert "AUTO_SELECTION_STATE" in route
    assert "queue_state" in route
    assert "FAILOVER_SOURCE_TARGET_NOT_SELECTED" in route
    assert text.index("Diagnose autonomous engineering queue") < text.index("Fence unresolved remote writers") < text.index("Dispatch OpenAI primary worker")
    # Existing protected release controls remain intact.
    assert "Fence unresolved remote writers" in text
    assert "Validate provider-control receipts" in text
    assert "can_execute: false" in text
    assert "V17_TERMINAL_REDUCER" in text
    assert "OPENAI_API_QUOTA_EXCEEDED" not in text
    assert "may_override_dispatch" not in text


def test_workers_release_writer_after_delivered_pr():
    claude = _workflow("wow-v17-claude-engineering-worker.yml")
    chatgpt = _workflow("wow-v17-chatgpt-engineering-worker.yml")
    assert "LEASE_STATE=RELEASED_ON_DELIVERY" in claude
    assert "LEASE_STATE=RELEASED_ON_DELIVERY" in chatgpt
    assert "[ \"${DELIVERY:-}\" = \"PR_READY\" ]" in claude
    assert "[ \"${PR_OUTCOME:-}\" = \"success\" ]" in chatgpt
    assert "id: pr_delivery" in chatgpt
    assert "PR_OUTCOME: ${{ steps.pr_delivery.outcome }}" in chatgpt
    # Existing failure-safe release pins remain.
    assert "LEASE_STATE=RELEASED_ON_FAILURE" in claude
    assert "LEASE_STATE=RELEASED_ON_FAILURE" in chatgpt
    assert "WORKER_MODE:-SAFE_HOLD" in claude
    assert "WORKER_MODE:-SAFE_HOLD" in chatgpt
    assert "can_execute: false" in claude and "can_execute: false" in chatgpt


def _route_env(tmp_path: Path, **overrides: str) -> dict:
    output = tmp_path / "github-output"
    output.write_text("")
    env = dict(
        os.environ,
        PATH=f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        RUNNER_TEMP=str(tmp_path), GITHUB_OUTPUT=str(output),
        GITHUB_RUN_ID="900", GITHUB_REPOSITORY="test/repo",
        EVENT_NAME="workflow_dispatch", SOURCE_WORKFLOW="", SOURCE_RUN_ID="",
        SOURCE_RUN_ATTEMPT="", SOURCE_CONCLUSION="", SOURCE_DISPLAY_TITLE="",
        MANUAL_TARGET_INCIDENT="", MANUAL_LEASE_GROUP="", MANUAL_REASON="",
        FORCE_PROVIDER="auto", OPENAI_API_KEY="test-key", ANTHROPIC_API_KEY="",
        CLAUDE_CODE_OAUTH_TOKEN="", GEMINI_ENGINEERING_ENABLED="",
        GEMINI_AUTO_ROUTING_ENABLED="", GEMINI_SPEND_CAP_CONFIRMED="",
    )
    env.pop("GH_TOKEN", None)
    env.update(overrides)
    return env


def test_route_script_turns_blocked_or_empty_selection_into_typed_no_action_without_gh(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text("#!/usr/bin/env bash\necho UNEXPECTED_GH_CALL >&2\nexit 99\n")
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    script = _route_script()
    for state, reason in (
        ("EMPTY_QUEUE", "EMPTY_QUEUE"),
        ("BLOCKED_QUEUE", "BLOCKED_QUEUE:EXISTING_PR,AUTOMATION_HOLD_LABEL"),
    ):
        case_dir = tmp_path / state
        case_dir.mkdir()
        env = _route_env(
            case_dir, AUTO_SELECTION_STATE=state, AUTO_SELECTION_REASON=reason,
            AUTO_TARGET_INCIDENT="", AUTO_SELECTION_LEASE_GROUP="GLOBAL",
        )
        result = subprocess.run(["bash", "-c", script], env=env, capture_output=True,
                                text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        receipt = json.loads((case_dir / "provider-route.json").read_text())
        assert receipt["action"] == "NO_ACTION"
        assert receipt["provider"] == "none"
        assert receipt["reason"] == reason
        assert receipt["target_incident"] == ""
        assert receipt["lease_group"] == "GLOBAL"
        assert receipt["queue_state"] == state
        assert receipt["independent_fallback_allowed"] is False
        assert receipt["can_execute"] is False
        assert receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_route_script_propagates_selected_target_and_lease_to_dispatch(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(textwrap.dedent("""\
        #!/usr/bin/env bash
        if [ "$1" = "run" ] && [ "$2" = "list" ]; then
          printf '[{"databaseId":77,"conclusion":"success","updatedAt":"%s"}]\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
          exit 0
        fi
        echo UNEXPECTED_GH_CALL >&2
        exit 99
    """))
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    env = _route_env(
        tmp_path, AUTO_SELECTION_STATE="TARGET_SELECTED",
        AUTO_SELECTION_REASON="TARGET_SELECTED:RAPID_P0",
        AUTO_SELECTED_REASON="RESUME_EXISTING_PR",
        AUTO_TARGET_INCIDENT="1988", AUTO_SELECTION_LEASE_GROUP="P0_NBA_RESTORE",
        AUTO_SELECTED_REPAIR_PR="3300", AUTO_SELECTED_REPAIR_HEAD_SHA=HEAD_A,
    )
    result = subprocess.run(["bash", "-c", _route_script()], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    receipt = json.loads((tmp_path / "provider-route.json").read_text())
    assert receipt["action"] == "DISPATCH"
    assert receipt["provider"] == "openai"
    assert receipt["target_incident"] == "1988"
    assert receipt["lease_group"] == "P0_NBA_RESTORE"
    assert receipt["repair_pr"] == "3300"
    assert receipt["repair_head_sha"] == HEAD_A
    assert receipt["queue_state"] == "TARGET_SELECTED"
    assert receipt["can_execute"] is False
    output = (tmp_path / "github-output").read_text()
    assert "target_incident=1988" in output
    assert "lease_group=P0_NBA_RESTORE" in output
    assert "repair_pr=3300" in output
    assert f"repair_head_sha={HEAD_A}" in output


def test_route_script_drops_repair_target_and_blocks_gemini_dispatch(tmp_path):
    env = _route_env(
        tmp_path,
        AUTO_SELECTION_STATE="TARGET_SELECTED",
        AUTO_SELECTION_REASON="TARGET_SELECTED:RAPID_P0",
        AUTO_SELECTED_REASON="RESUME_EXISTING_PR",
        AUTO_TARGET_INCIDENT="1988", AUTO_SELECTION_LEASE_GROUP="P0_NBA_RESTORE",
        AUTO_SELECTED_REPAIR_PR="3300", AUTO_SELECTED_REPAIR_HEAD_SHA=HEAD_A,
        FORCE_PROVIDER="gemini", GEMINI_ENGINEERING_ENABLED="true",
        GEMINI_SPEND_CAP_CONFIRMED="true",
    )
    result = subprocess.run(["bash", "-c", _route_script()], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    receipt = json.loads((tmp_path / "provider-route.json").read_text())
    assert receipt["action"] == "SURVIVAL"
    assert receipt["provider"] == "deterministic"
    assert receipt["reason"] == "REPAIR_TARGET_PROVIDER_UNSUPPORTED:GEMINI"
    assert receipt["repair_pr"] == ""
    assert receipt["repair_head_sha"] == ""
    assert receipt["target_incident"] == "1988"
    assert receipt["lease_group"] == "P0_NBA_RESTORE"
    output = (tmp_path / "github-output").read_text()
    assert "repair_pr=\n" in output
    assert "repair_head_sha=\n" in output


def test_route_script_fails_closed_on_incoherent_repair_target(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text("#!/usr/bin/env bash\necho UNEXPECTED_GH_CALL >&2\nexit 99\n")
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    base = dict(
        AUTO_SELECTION_STATE="TARGET_SELECTED",
        AUTO_SELECTION_REASON="TARGET_SELECTED:RAPID_P0",
        AUTO_TARGET_INCIDENT="1988",
        AUTO_SELECTION_LEASE_GROUP="P0_NBA_RESTORE",
    )
    cases = (
        ("partial", {**base, "AUTO_SELECTED_REPAIR_PR": "3300"}),
        ("bad_sha", {**base, "AUTO_SELECTED_REPAIR_PR": "3300",
                     "AUTO_SELECTED_REPAIR_HEAD_SHA": "not-a-sha"}),
        ("resume_without_target", {**base, "AUTO_SELECTED_REASON": "RESUME_EXISTING_PR"}),
        ("blocked_with_target", {
            "AUTO_SELECTION_STATE": "BLOCKED_QUEUE",
            "AUTO_SELECTION_REASON": "BLOCKED_QUEUE:EXISTING_PR",
            "AUTO_SELECTED_REPAIR_PR": "3300",
            "AUTO_SELECTED_REPAIR_HEAD_SHA": HEAD_A,
        }),
    )
    for name, overrides in cases:
        case_dir = tmp_path / name
        case_dir.mkdir()
        (case_dir / "bin").mkdir()
        (case_dir / "bin" / "gh").write_text(gh.read_text())
        (case_dir / "bin" / "gh").chmod(0o755)
        env = _route_env(case_dir, **overrides)
        result = subprocess.run(["bash", "-c", _route_script()], env=env,
                                capture_output=True, text=True, timeout=30)
        assert result.returncode != 0, name
        assert "AUTO_SELECTION_REPAIR_TARGET_INVALID" in result.stderr, name


def test_selection_step_executes_with_fake_gh_and_writes_outputs(tmp_path):
    script = _selection_step_run()
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    doc = manifest(entry(1988, keys=("NBA_PROPS",)))
    (fixture / "issues.json").write_text(json.dumps([issue(1988)]))
    (fixture / "prs.json").write_text("[]")
    (fixture / "runs.json").write_text("[]")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(textwrap.dedent(f"""\
        #!/usr/bin/env bash
        case "$1 $2" in
          "issue list") cat "{fixture}/issues.json" ;;
          "pr list") cat "{fixture}/prs.json" ;;
          "api "*) jq -c '{{total_count: length, workflow_runs: [.[] | {{id: .databaseId, display_title: .displayTitle, status: .status, conclusion: .conclusion, created_at: .createdAt, updated_at: .updatedAt}}]}}' "{fixture}/runs.json" ;;
          *) echo "unexpected gh $*" >&2; exit 9 ;;
        esac
    """))
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    output = tmp_path / "github-output"
    output.write_text("")
    env = dict(
        os.environ,
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        RUNNER_TEMP=str(tmp_path), GITHUB_OUTPUT=str(output),
        GITHUB_REPOSITORY="test/repo", GH_TOKEN="test-token",
    )
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    selection = json.loads((tmp_path / "wow-autonomous-selection.json").read_text())
    assert selection["state"] == "TARGET_SELECTED"
    assert selection["selected"]["incident_id"] == "1988"
    assert selection["selected"]["lease_group"] == "P0_NBA_RESTORE"
    lines = output.read_text()
    assert "selection_state=TARGET_SELECTED" in lines
    assert f"selection_reason={selection['reason']}" in lines
    assert f"selected_reason={selection['selected']['reason']}" in lines
    assert "selected_incident=1988" in lines
    assert "selected_lease_group=P0_NBA_RESTORE" in lines


def test_selection_step_paginates_time_windows_and_preserves_active_runs(tmp_path):
    script = _selection_step_run()
    real_now = datetime.now(timezone.utc)
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "issues.json").write_text(
        json.dumps([issue(1988, updated=real_now - timedelta(minutes=60))])
    )
    (fixture / "prs.json").write_text("[]")
    runs = [
        {
            "databaseId": 8000 + index,
            "displayTitle": f"wow-v17-chatgpt-engineering-worker lease=GLOBAL incident={5000 + index}",
            "status": "completed", "conclusion": "success",
            "createdAt": iso(real_now - timedelta(hours=2, minutes=index)),
            "updatedAt": iso(real_now - timedelta(hours=1, minutes=index)),
        }
        for index in range(100)
    ]
    # This completed attempt is on page 2 of the first time window.
    runs.append(run(8500, conclusion="failure",
                    created=real_now - timedelta(minutes=40),
                    updated=real_now - timedelta(minutes=20)))
    # Older than the 90-day history horizon: only the active-status sweep sees it.
    older = real_now - timedelta(days=120)
    runs.append({
        "databaseId": 8600,
        "displayTitle": "wow-v17-chatgpt-engineering-worker lease=P0_NBA_RESTORE incident=1988",
        "status": "in_progress", "conclusion": None,
        "createdAt": iso(older), "updatedAt": iso(older + timedelta(minutes=5)),
    })
    (fixture / "runs.json").write_text(json.dumps(runs))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, sys
        from datetime import datetime
        from pathlib import Path
        from urllib.parse import parse_qs, urlparse
        args = sys.argv[1:]
        with open(os.environ["GH_CALLS"], "a", encoding="utf-8") as handle:
            handle.write(" ".join(args) + "\\n")
        fixture = Path(os.environ["FIXTURE_DIR"])
        if args[:2] == ["issue", "list"]:
            print((fixture / "issues.json").read_text()); raise SystemExit(0)
        if args[:2] == ["pr", "list"]:
            print((fixture / "prs.json").read_text()); raise SystemExit(0)
        if args[:1] == ["api"]:
            url = urlparse(args[1])
            query = parse_qs(url.query)
            all_runs = json.loads((fixture / "runs.json").read_text())
            if "wow-v17-chatgpt-engineering-worker.yml" not in url.path:
                print(json.dumps({{"total_count": 0, "workflow_runs": []}})); raise SystemExit(0)
            def parse(value):
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            if "created" in query:
                start, end = query["created"][0].split("..")
                selected = [r for r in all_runs
                            if parse(start) <= parse(r["createdAt"]) <= parse(end)]
            elif "status" in query:
                selected = [r for r in all_runs if r["status"] == query["status"][0]]
            else:
                raise SystemExit(3)
            page = int(query.get("page", ["1"])[0])
            per_page = int(query.get("per_page", ["100"])[0])
            chunk = selected[(page - 1) * per_page:page * per_page]
            print(json.dumps({{
                "total_count": len(selected),
                "workflow_runs": [
                    {{"id": r["databaseId"], "display_title": r["displayTitle"],
                      "status": r["status"], "conclusion": r["conclusion"],
                      "created_at": r["createdAt"], "updated_at": r["updatedAt"]}}
                    for r in chunk
                ],
            }}))
            raise SystemExit(0)
        raise SystemExit(9)
    """))
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    python = bin_dir / "python"
    python.write_text(f"#!/usr/bin/env bash\nexec '{sys.executable}' \"$@\"\n")
    python.chmod(python.stat().st_mode | stat.S_IEXEC)
    calls = tmp_path / "gh-calls"
    calls.write_text("")
    output = tmp_path / "github-output"
    output.write_text("")
    env = dict(
        os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
        RUNNER_TEMP=str(tmp_path), GITHUB_OUTPUT=str(output),
        GITHUB_REPOSITORY="test/repo", GH_TOKEN="test-token",
        FIXTURE_DIR=str(fixture), GH_CALLS=str(calls),
    )
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    selection = json.loads((tmp_path / "wow-autonomous-selection.json").read_text())
    assert selection["state"] == "BLOCKED_QUEUE"
    reasons = selection["blocked"][0]["reasons"]
    assert "PRIOR_ATTEMPT_NO_NEW_EVIDENCE" in reasons
    assert "WRITER_ACTIVE" in reasons
    assert selection["queue"]["active_run_ids"] == [8600]
    assert selection["blocked"][0]["attempts"]["latest_run_id"] == 8500
    api_calls = [line for line in calls.read_text().splitlines() if line.startswith("api ")]
    window_calls = [line for line in api_calls if "created=" in line]
    active_calls = [line for line in api_calls if "status=" in line]
    assert len(window_calls) == 10          # 3 windows per worker + one page-2 read
    assert len(active_calls) == 15          # 5 active statuses per worker
    assert any("page=2" in line for line in api_calls)
    assert len(api_calls) == len(window_calls) + len(active_calls) == 25


@pytest.mark.parametrize("marker, total, label", [
    ("created=", 1000, "window"),
    ("status=in_progress", 200, "active:in_progress"),
])
def test_selection_step_fails_closed_on_bounded_worker_run_truncation(
    tmp_path, marker, total, label,
):
    script = _selection_step_run()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "issues.json").write_text(json.dumps([issue(1988)]))
    gh = bin_dir / "gh"
    gh.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, sys
        args = sys.argv[1:]
        if args[:2] == ["issue", "list"]:
            print(open({str(fixture / 'issues.json')!r}, encoding="utf-8").read())
            raise SystemExit(0)
        if args[:2] == ["pr", "list"]:
            print("[]"); raise SystemExit(0)
        if args[:1] == ["api"]:
            url = args[1]
            if "wow-v17-chatgpt-engineering-worker.yml" in url and {marker!r} in url:
                print(json.dumps({{"total_count": {total}, "workflow_runs": []}}))
            else:
                print(json.dumps({{"total_count": 0, "workflow_runs": []}}))
            raise SystemExit(0)
        raise SystemExit(9)
    """))
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    python = bin_dir / "python"
    python.write_text(f"#!/usr/bin/env bash\nexec '{sys.executable}' \"$@\"\n")
    python.chmod(python.stat().st_mode | stat.S_IEXEC)
    output = tmp_path / "github-output"
    output.write_text("")
    env = dict(
        os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
        RUNNER_TEMP=str(tmp_path), GITHUB_OUTPUT=str(output),
        GITHUB_REPOSITORY="test/repo", GH_TOKEN="test-token",
    )
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode != 0
    assert "WORKER_RUN_INVENTORY_TRUNCATED" in result.stderr
    assert label in result.stderr
    assert not (tmp_path / "wow-autonomous-selection.json").exists()


def _run_selection_with_fake_api(tmp_path, pages_by_key: dict[str, dict[int, dict]]):
    script = _selection_step_run()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fixture = tmp_path / "fixture"
    fixture.mkdir(exist_ok=True)
    (fixture / "issues.json").write_text(json.dumps([issue(1988)]))
    (fixture / "pages.json").write_text(json.dumps(pages_by_key))
    calls = tmp_path / "gh.calls"
    gh = bin_dir / "gh"
    gh.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, re, sys
        args = sys.argv[1:]
        with open({str(calls)!r}, "a", encoding="utf-8") as fh:
            fh.write(" ".join(args) + "\\n")
        if args[:2] == ["issue", "list"]:
            print(open({str(fixture / 'issues.json')!r}, encoding="utf-8").read())
            raise SystemExit(0)
        if args[:2] == ["pr", "list"]:
            print("[]"); raise SystemExit(0)
        if args[:1] == ["api"]:
            url = args[1]
            pages = json.loads(open({str(fixture / 'pages.json')!r}, encoding="utf-8").read())
            m = re.search(r"[?&]page=(\\d+)", url)
            page = m.group(1) if m else "1"
            for key, by_page in pages.items():
                if all(part in url for part in key.split("|")):
                    if page in by_page:
                        print(json.dumps(by_page[page]))
                        raise SystemExit(0)
            print(json.dumps({{"total_count": 0, "workflow_runs": []}}))
            raise SystemExit(0)
        raise SystemExit(9)
    """))
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    python = bin_dir / "python"
    python.write_text(f"#!/usr/bin/env bash\nexec '{sys.executable}' \"$@\"\n")
    python.chmod(python.stat().st_mode | stat.S_IEXEC)
    output = tmp_path / "github-output"
    output.write_text("")
    env = dict(
        os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
        RUNNER_TEMP=str(tmp_path), GITHUB_OUTPUT=str(output),
        GITHUB_REPOSITORY="test/repo", GH_TOKEN="test-token",
    )
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
    )
    return result, calls


def _api_run_row(run_id: int, *, status: str = "completed", conclusion: str | None = "success",
                 title: str = "wow-v17-chatgpt-engineering-worker lease=GLOBAL incident=999") -> dict:
    return {
        "id": run_id,
        "display_title": title,
        "status": status,
        "conclusion": conclusion,
        "created_at": iso(NOW - timedelta(minutes=10)),
        "updated_at": iso(NOW - timedelta(minutes=5)),
    }


def test_selection_step_fails_closed_when_duplicate_id_masks_missing_row(tmp_path):
    """Review 7838524390: duplicate ID on page 2 must not satisfy exhaustion count."""
    page1 = [_api_run_row(1000 + i) for i in range(100)]
    # Shifting page 2 repeats ID 1099 and drops one row (only 104 unique IDs for total_count=105).
    page2 = [_api_run_row(1099)] + [_api_run_row(1100 + i) for i in range(4)]
    result, _ = _run_selection_with_fake_api(
        tmp_path,
        {
            "wow-v17-chatgpt-engineering-worker.yml/runs?per_page=100&page=": {
                "1": {"total_count": 105, "workflow_runs": page1},
                "2": {"total_count": 105, "workflow_runs": page2},
                "3": {"total_count": 105, "workflow_runs": []},
            },
        },
    )
    assert result.returncode != 0
    assert "WORKER_RUN_INVENTORY_INCOMPLETE" in result.stderr
    assert not (tmp_path / "wow-autonomous-selection.json").exists()


def test_selection_step_recovers_shifted_row_after_duplicate_id_page(tmp_path):
    """When page 2 repeats an ID from page 1, loop continues to page 3 and collects missing run."""
    page1 = [_api_run_row(2000 + i) for i in range(100)]
    page2 = [_api_run_row(2099)] + [_api_run_row(2100 + i) for i in range(4)]
    # Shifted-out active run for incident #1988 lands on page 3.
    shifted_active = _api_run_row(
        2104, status="in_progress", conclusion=None,
        title="wow-v17-chatgpt-engineering-worker lease=P0_NBA_RESTORE incident=1988",
    )
    result, calls = _run_selection_with_fake_api(
        tmp_path,
        {
            "wow-v17-chatgpt-engineering-worker.yml|&created=": {
                "1": {"total_count": 105, "workflow_runs": page1},
                "2": {"total_count": 105, "workflow_runs": page2},
                "3": {"total_count": 105, "workflow_runs": [shifted_active]},
            },
        },
    )
    assert result.returncode == 0, result.stderr
    selection = json.loads((tmp_path / "wow-autonomous-selection.json").read_text())
    assert selection["state"] == "BLOCKED_QUEUE"
    assert 2104 in selection["queue"]["active_run_ids"]
    assert any("page=3" in line for line in calls.read_text().splitlines())


def test_selection_step_fails_closed_on_duplicate_only_page_and_exhaustion(tmp_path):
    """Duplicate-only page fails WORKER_RUN_INVENTORY_INCOMPLETE; page-cap exhaustion fails TRUNCATED."""
    # Case A: page 2 contains only duplicate IDs (no unique progress).
    dup_dir = tmp_path / "dup_only"
    dup_dir.mkdir()
    page1 = [_api_run_row(3000 + i) for i in range(100)]
    res_dup, calls_dup = _run_selection_with_fake_api(
        dup_dir,
        {
            "wow-v17-chatgpt-engineering-worker.yml/runs?per_page=100&page=": {
                "1": {"total_count": 105, "workflow_runs": page1},
                "2": {"total_count": 105, "workflow_runs": page1[:5]},
            },
        },
    )
    assert res_dup.returncode != 0
    assert "WORKER_RUN_INVENTORY_INCOMPLETE" in res_dup.stderr
    assert not any("page=3" in line for line in calls_dup.read_text().splitlines())

    # Case B: active status hits max_pages=2 with 198 unique IDs for total_count=199.
    exh_dir = tmp_path / "exhausted"
    exh_dir.mkdir()
    active_p1 = [_api_run_row(4000 + i, status="in_progress", conclusion=None) for i in range(100)]
    active_p2 = (
        [_api_run_row(4099, status="in_progress", conclusion=None)]
        + [_api_run_row(4100 + i, status="in_progress", conclusion=None) for i in range(98)]
    )
    res_exh, _ = _run_selection_with_fake_api(
        exh_dir,
        {
            "status=in_progress": {
                "1": {"total_count": 199, "workflow_runs": active_p1},
                "2": {"total_count": 199, "workflow_runs": active_p2},
            },
        },
    )
    assert res_exh.returncode != 0
    assert "WORKER_RUN_INVENTORY_TRUNCATED" in res_exh.stderr
    assert not (exh_dir / "wow-autonomous-selection.json").exists()


def test_selection_step_fails_closed_on_growing_total_count_and_invalid_run_id(tmp_path):
    """Growing total_count across pages and non-positive/invalid run IDs both fail closed."""
    grow_dir = tmp_path / "grow"
    grow_dir.mkdir()
    p1 = [_api_run_row(5000 + i) for i in range(100)]
    p2 = [_api_run_row(5099)] + [_api_run_row(5100 + i) for i in range(5)]
    res_grow, _ = _run_selection_with_fake_api(
        grow_dir,
        {
            "wow-v17-chatgpt-engineering-worker.yml/runs?per_page=100&page=": {
                "1": {"total_count": 105, "workflow_runs": p1},
                "2": {"total_count": 106, "workflow_runs": p2},
                "3": {"total_count": 106, "workflow_runs": []},
            },
        },
    )
    assert res_grow.returncode != 0
    assert "WORKER_RUN_INVENTORY_INCOMPLETE" in res_grow.stderr

    bad_dir = tmp_path / "bad_id"
    bad_dir.mkdir()
    bad_row = _api_run_row(1)
    bad_row["id"] = 0
    res_bad, _ = _run_selection_with_fake_api(
        bad_dir,
        {
            "wow-v17-chatgpt-engineering-worker.yml/runs?per_page=100&page=": {
                "1": {"total_count": 1, "workflow_runs": [bad_row]},
            },
        },
    )
    assert res_bad.returncode != 0
    assert "WORKER_RUN_INVENTORY_INVALID" in res_bad.stderr


def test_worker_failure_route_rejects_source_target_not_selected_by_queue(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text("#!/usr/bin/env bash\necho UNEXPECTED_GH_CALL >&2\nexit 99\n")
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    env = _route_env(
        tmp_path, EVENT_NAME="workflow_run",
        SOURCE_WORKFLOW="wow-v17-chatgpt-engineering-worker",
        SOURCE_RUN_ID="123", SOURCE_CONCLUSION="failure",
        SOURCE_DISPLAY_TITLE="wow-v17-chatgpt-engineering-worker lease=P0_NBA_RESTORE incident=1988",
        AUTO_SELECTION_STATE="TARGET_SELECTED",
        AUTO_SELECTION_REASON="TARGET_SELECTED:RAPID_P0",
        AUTO_SELECTED_REASON="RECOVERY_AFTER_INTERRUPTED_EXECUTION",
        AUTO_TARGET_INCIDENT="1021", AUTO_SELECTION_LEASE_GROUP="P0_ENGINEERING_AUTONOMY",
        OPENAI_API_KEY="", ANTHROPIC_API_KEY="fixture",
    )
    result = subprocess.run(["bash", "-c", _route_script()], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    receipt = json.loads((tmp_path / "provider-route.json").read_text())
    assert receipt["action"] == "NO_ACTION"
    assert receipt["provider"] == "none"
    assert receipt["reason"] == "FAILOVER_SOURCE_TARGET_NOT_SELECTED:1988:1021"
    assert receipt["target_incident"] == ""
    assert receipt["lease_group"] == "GLOBAL"
    assert receipt["queue_state"] == "TARGET_SELECTED"
    assert receipt["independent_fallback_allowed"] is False
    assert receipt["can_execute"] is False
    assert receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"

    unverified_dir = tmp_path / "unverified"
    unverified_dir.mkdir()
    unverified_bin = unverified_dir / "bin"
    unverified_bin.mkdir()
    unverified_gh = unverified_bin / "gh"
    unverified_gh.write_text("#!/usr/bin/env bash\necho UNEXPECTED_GH_CALL >&2\nexit 99\n")
    unverified_gh.chmod(unverified_gh.stat().st_mode | stat.S_IEXEC)
    unverified_env = _route_env(
        unverified_dir, EVENT_NAME="workflow_run",
        SOURCE_WORKFLOW="wow-v17-chatgpt-engineering-worker",
        SOURCE_RUN_ID="123", SOURCE_CONCLUSION="failure",
        SOURCE_DISPLAY_TITLE="wow-v17-chatgpt-engineering-worker lease=P0_NBA_RESTORE incident=1988",
        AUTO_SELECTION_STATE="TARGET_SELECTED",
        AUTO_SELECTION_REASON="TARGET_SELECTED:RAPID_P0",
        AUTO_SELECTED_REASON="ELIGIBLE_RAPID_P0",
        AUTO_TARGET_INCIDENT="1988", AUTO_SELECTION_LEASE_GROUP="P0_NBA_RESTORE",
        OPENAI_API_KEY="", ANTHROPIC_API_KEY="fixture",
    )
    unverified = subprocess.run(["bash", "-c", _route_script()], env=unverified_env,
                                capture_output=True, text=True, timeout=30)
    assert unverified.returncode == 0, unverified.stderr
    unverified_receipt = json.loads((unverified_dir / "provider-route.json").read_text())
    assert unverified_receipt["action"] == "NO_ACTION"
    assert unverified_receipt["reason"] == "FAILOVER_TARGET_NOT_VERIFIED"
    assert unverified_receipt["target_incident"] == ""
    assert unverified_receipt["queue_state"] == "TARGET_SELECTED"
    assert unverified_receipt["can_execute"] is False
    assert unverified_receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_route_script_recovers_blocked_failover_for_verified_failed_attempt(tmp_path):
    real_now = datetime.now(timezone.utc)
    updated = real_now - timedelta(minutes=20)
    failed_run = {
        "databaseId": 9001,
        "displayTitle": "wow-v17-chatgpt-engineering-worker lease=P0_NBA_RESTORE incident=1988",
        "status": "completed", "conclusion": "failure",
        "createdAt": iso(updated - timedelta(minutes=10)), "updatedAt": iso(updated),
    }

    def route_case(name, failover):
        case_dir = tmp_path / name
        case_dir.mkdir()
        fixture = case_dir / "fixture"
        fixture.mkdir()
        (fixture / "runs.json").write_text(json.dumps([failed_run]))
        calls = case_dir / "gh-calls"
        calls.write_text("")
        bin_dir = case_dir / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(textwrap.dedent("""\
            #!/usr/bin/env bash
            printf '%s\\n' "$*" >> "$GH_CALLS"
            case "$1 $2" in
              "run view") printf 'fixture failed worker log\\n' ;;
              "run list")
                workflow=""; limit=""; prev=""
                for arg in "$@"; do
                  if [ "$prev" = "--workflow" ]; then workflow="$arg"; fi
                  if [ "$prev" = "--limit" ]; then limit="$arg"; fi
                  prev="$arg"
                done
                if [ "$limit" = "1" ] \
                    && [ "$workflow" = "wow-v17-claude-engineering-worker.yml" ]; then
                  printf '[{"databaseId":77,"conclusion":"success","updatedAt":"%s"}]\\n' \
                    "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
                elif [ "$limit" = "1000" ] \
                    && [ "$workflow" = "wow-v17-chatgpt-engineering-worker.yml" ]; then
                  cat "$FIXTURE_DIR/runs.json"
                else
                  printf '[]\\n'
                fi ;;
              "api "*) printf '{"total_count":0,"workflow_runs":[]}\\n' ;;
              *) echo "unexpected gh $*" >&2; exit 9 ;;
            esac
        """))
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        py = bin_dir / "python"
        py.write_text(textwrap.dedent(f"""\
            #!/usr/bin/env bash
            case "$*" in
              *"engineering_provider_failover.py classify"*)
                printf '{{"code":"OPENAI_API_QUOTA_EXCEEDED","failover_eligible":true}}\\n' ;;
              *) exec "{sys.executable}" "$@" ;;
            esac
        """))
        py.chmod(py.stat().st_mode | stat.S_IEXEC)
        env = _route_env(
            case_dir,
            EVENT_NAME="workflow_run",
            SOURCE_WORKFLOW="wow-v17-chatgpt-engineering-worker",
            SOURCE_RUN_ID="9001", SOURCE_CONCLUSION="failure",
            SOURCE_DISPLAY_TITLE="wow-v17-chatgpt-engineering-worker lease=P0_NBA_RESTORE incident=1988",
            AUTO_SELECTION_STATE="BLOCKED_QUEUE",
            AUTO_SELECTION_REASON="BLOCKED_QUEUE:PRIOR_ATTEMPT_NO_NEW_EVIDENCE",
            AUTO_SELECTED_REASON="",
            AUTO_BLOCKED_FAILOVER=failover,
            OPENAI_API_KEY="", ANTHROPIC_API_KEY="fixture",
            FIXTURE_DIR=str(fixture), GH_CALLS=str(calls),
        )
        proc = subprocess.run(["bash", "-c", _route_script()], env=env,
                              capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, proc.stderr
        receipt = json.loads((case_dir / "provider-route.json").read_text())
        return receipt, (case_dir / "github-output").read_text(), calls.read_text()

    eligible = json.dumps([{
        "incident_id": "1988", "latest_conclusion": "failure",
        "latest_run_id": 9001, "lease_group": "P0_NBA_RESTORE",
    }])
    receipt, output, calls = route_case("eligible", eligible)
    assert receipt["action"] == "DISPATCH"
    assert receipt["provider"] == "anthropic"
    assert receipt["reason"] == "OPENAI_API_QUOTA_EXCEEDED"
    assert receipt["target_incident"] == "1988"
    assert receipt["lease_group"] == "P0_NBA_RESTORE"
    assert receipt["repair_pr"] == ""
    assert receipt["repair_head_sha"] == ""
    assert receipt["queue_state"] == "BLOCKED_QUEUE"
    assert receipt["parent_run_id"] == "9001"
    assert receipt["can_execute"] is False
    assert receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert "target_incident=1988" in output
    assert "lease_group=P0_NBA_RESTORE" in output
    assert calls != ""

    # A stale entry for another failed run never authorizes a handoff.
    stale = json.dumps([{
        "incident_id": "1988", "latest_conclusion": "failure",
        "latest_run_id": 8999, "lease_group": "P0_NBA_RESTORE",
    }])
    blocked, _, calls = route_case("stale", stale)
    assert blocked["action"] == "NO_ACTION"
    assert blocked["provider"] == "none"
    assert blocked["reason"] == "BLOCKED_QUEUE:PRIOR_ATTEMPT_NO_NEW_EVIDENCE"
    assert blocked["target_incident"] == ""
    assert blocked["queue_state"] == "BLOCKED_QUEUE"
    assert calls == ""


def test_worker_failure_failover_gate_applies_queue_rules_but_allows_recovery(tmp_path):
    real_now = datetime.now(timezone.utc)

    def make_run(run_id, *, minutes_old, conclusion="timed_out", duration=10):
        updated = real_now - timedelta(minutes=minutes_old)
        created = updated - timedelta(minutes=duration)
        return {
            "databaseId": run_id,
            "displayTitle": "wow-v17-chatgpt-engineering-worker lease=P0_NBA_RESTORE incident=1988",
            "status": "completed", "conclusion": conclusion,
            "createdAt": iso(created), "updatedAt": iso(updated),
        }

    scenarios = [
        (
            "unchanged_failure",
            [make_run(9001, minutes_old=10, conclusion="failure", duration=10)],
            real_now - timedelta(minutes=30),
            "BLOCKED_QUEUE", "PRIOR_ATTEMPT_NO_NEW_EVIDENCE", None,
        ),
        (
            "interrupted_backoff",
            [make_run(9002, minutes_old=5)],
            real_now - timedelta(minutes=30),
            "BLOCKED_QUEUE", "RETRY_BACKOFF_ACTIVE", None,
        ),
        (
            "attempt_cap",
            [
                make_run(9003, minutes_old=80, duration=10),
                make_run(9004, minutes_old=70, duration=10),
                make_run(9005, minutes_old=20, duration=10),
            ],
            real_now - timedelta(minutes=30),
            "BLOCKED_QUEUE", "ATTEMPT_CAP_REACHED", None,
        ),
        (
            "verified_interrupted_recovery",
            [make_run(9006, minutes_old=20)],
            real_now - timedelta(minutes=30),
            "TARGET_SELECTED", "RECOVERY_AFTER_INTERRUPTED_EXECUTION", "anthropic",
        ),
        (
            "new_evidence_after_failure",
            [make_run(9007, minutes_old=20, conclusion="failure", duration=10)],
            real_now - timedelta(minutes=5),
            "TARGET_SELECTED", "NEW_EVIDENCE_AFTER_PRIOR_ATTEMPT", "anthropic",
        ),
    ]
    import sys as _sys

    selection_script = _selection_step_run()
    route_script = _route_script()
    for name, runs, issue_updated, want_state, want_reason, want_provider in scenarios:
        case_dir = tmp_path / name
        case_dir.mkdir()
        fixture = case_dir / "fixture"
        fixture.mkdir()
        bin_dir = case_dir / "bin"
        bin_dir.mkdir()
        (fixture / "issues.json").write_text(json.dumps([issue(1988, updated=issue_updated)]))
        (fixture / "prs.json").write_text("[]")
        (fixture / "runs.json").write_text(json.dumps(runs))
        calls = case_dir / "gh-calls"
        calls.write_text("")
        gh = bin_dir / "gh"
        gh.write_text(textwrap.dedent("""\
            #!/usr/bin/env bash
            printf '%s\\n' "$*" >> "$GH_CALLS"
            case "$1 $2" in
              "issue list") cat "$FIXTURE_DIR/issues.json" ;;
              "pr list") cat "$FIXTURE_DIR/prs.json" ;;
              "run view") printf 'fixture failed worker log\\n' ;;
              "run list")
                workflow=""; limit=""; prev=""
                for arg in "$@"; do
                  if [ "$prev" = "--workflow" ]; then workflow="$arg"; fi
                  if [ "$prev" = "--limit" ]; then limit="$arg"; fi
                  prev="$arg"
                done
                if [ "$limit" = "1" ] \
                    && [ "$workflow" = "wow-v17-claude-engineering-worker.yml" ]; then
                  printf '[{"databaseId":77,"conclusion":"success","updatedAt":"%s"}]\\n' \
                    "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
                elif [ "$limit" = "1000" ] \
                    && [ "$workflow" = "wow-v17-chatgpt-engineering-worker.yml" ]; then
                  cat "$FIXTURE_DIR/runs.json"
                else
                  printf '[]\\n'
                fi ;;
              "api "*)
                if [[ "$2" == *"wow-v17-chatgpt-engineering-worker.yml"* ]]; then
                  jq -c '{total_count: length, workflow_runs: [.[] | {id: .databaseId, display_title: .displayTitle, status: .status, conclusion: .conclusion, created_at: .createdAt, updated_at: .updatedAt}]}' "$FIXTURE_DIR/runs.json"
                else
                  printf '{"total_count":0,"workflow_runs":[]}\\n'
                fi ;;
              *) echo "unexpected gh $*" >&2; exit 9 ;;
            esac
        """))
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        py = bin_dir / "python"
        py.write_text(textwrap.dedent(f"""\
            #!/usr/bin/env bash
            case "$*" in
              *"engineering_provider_failover.py classify"*)
                printf '{{"code":"OPENAI_API_QUOTA_EXCEEDED","failover_eligible":true}}\\n' ;;
              *) exec "{_sys.executable}" "$@" ;;
            esac
        """))
        py.chmod(py.stat().st_mode | stat.S_IEXEC)

        selection_output = case_dir / "selection-output"
        selection_output.write_text("")
        selection_env = {
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(case_dir),
            "GITHUB_OUTPUT": str(selection_output),
            "GITHUB_REPOSITORY": "test/repo",
            "GH_TOKEN": "test-token",
            "FIXTURE_DIR": str(fixture),
            "GH_CALLS": str(calls),
        }
        selected = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", selection_script],
            cwd=ROOT, env=selection_env, capture_output=True, text=True, timeout=60,
        )
        assert selected.returncode == 0, (name, selected.stderr)
        outputs = dict(
            line.split("=", 1) for line in selection_output.read_text().splitlines()
            if "=" in line
        )
        assert outputs["selection_state"] == want_state, (name, outputs)
        if want_state == "TARGET_SELECTED":
            assert outputs["selected_reason"] == want_reason, (name, outputs)
        else:
            assert want_reason in outputs["selection_reason"], (name, outputs)
            assert outputs["selected_reason"] == "", (name, outputs)
        assert json.loads((case_dir / "wow-autonomous-selection.json").read_text())["state"] == want_state

        calls.write_text("")
        route_env = _route_env(
            case_dir,
            EVENT_NAME="workflow_run",
            SOURCE_WORKFLOW="wow-v17-chatgpt-engineering-worker",
            SOURCE_RUN_ID="123",
            SOURCE_CONCLUSION=("timed_out" if name.startswith("verified_interrupted") else "failure"),
            SOURCE_DISPLAY_TITLE="wow-v17-chatgpt-engineering-worker lease=P0_NBA_RESTORE incident=1988",
            AUTO_SELECTION_STATE=outputs["selection_state"],
            AUTO_SELECTION_REASON=outputs["selection_reason"],
            AUTO_SELECTED_REASON=outputs.get("selected_reason", ""),
            AUTO_TARGET_INCIDENT=outputs.get("selected_incident", ""),
            AUTO_SELECTION_LEASE_GROUP=outputs.get("selected_lease_group", "GLOBAL"),
            OPENAI_API_KEY="",
            ANTHROPIC_API_KEY="fixture",
            FIXTURE_DIR=str(fixture),
            GH_CALLS=str(calls),
        )
        routed = subprocess.run(
            ["bash", "-c", route_script], env=route_env,
            capture_output=True, text=True, timeout=30,
        )
        assert routed.returncode == 0, (name, routed.stderr)
        receipt = json.loads((case_dir / "provider-route.json").read_text())
        assert receipt["can_execute"] is False
        assert receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"
        if want_provider is None:
            assert receipt["action"] == "NO_ACTION", (name, receipt)
            assert receipt["provider"] == "none"
            assert receipt["reason"] == outputs["selection_reason"]
            assert receipt["target_incident"] == ""
            assert receipt["lease_group"] == "GLOBAL"
            assert receipt["queue_state"] == "BLOCKED_QUEUE"
            assert receipt["independent_fallback_allowed"] is False
            assert calls.read_text() == "", (name, calls.read_text())
        else:
            assert receipt["action"] == "DISPATCH", (name, receipt)
            assert receipt["provider"] == want_provider
            assert receipt["reason"] == "OPENAI_API_QUOTA_EXCEEDED"
            assert receipt["target_incident"] == "1988"
            assert receipt["lease_group"] == "P0_NBA_RESTORE"
            assert receipt["queue_state"] == "TARGET_SELECTED"
            assert receipt["parent_run_id"] == "123"
            assert "FAILOVER_SOURCE_TARGET_NOT_SELECTED" not in receipt["reason"]
            output = (case_dir / "github-output").read_text()
            assert "target_incident=1988" in output
            assert "lease_group=P0_NBA_RESTORE" in output



def test_delivered_pr_heartbeat_releases_writer_in_both_workers(tmp_path):
    gh_stub = textwrap.dedent("""\
        #!/usr/bin/env bash
        for arg in "$@"; do
          case "$arg" in
            body=*) printf '%s' "${arg#body=}" > "$GH_BODY_OUT" ;;
          esac
        done
        if [ "${2:-}" != "--method" ]; then echo '[]'; fi
    """)
    for provider, workflow, delivery_env in (
        ("anthropic", "wow-v17-claude-engineering-worker.yml", {"DELIVERY": "PR_READY"}),
        ("openai", "wow-v17-chatgpt-engineering-worker.yml", {"PR_OUTCOME": "success"}),
    ):
        case_dir = tmp_path / provider
        case_dir.mkdir()
        bin_dir = case_dir / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(gh_stub)
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        doc = yaml.safe_load(_workflow(workflow))
        step = next(
            item for job in doc["jobs"].values() for item in job.get("steps", [])
            if item.get("name") == "Persist dual-stream heartbeat and receipt"
        )
        body_out = case_dir / "body.md"
        env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(case_dir), "GITHUB_RUN_ID": "123",
            "GITHUB_REPOSITORY": "o/r", "GH_BODY_OUT": str(body_out),
            "RESTORATION": "1988", "LEASE_EPOCH": "4",
            "WORKER_ID": "github-actions:123:1", "LEASE_EXPIRES_AT": "2099-01-01T00:00:00Z",
            "WORKER_MODE": "RUNNING", "LEASE_GROUP": "P0_NBA_RESTORE",
            "JOB_STATUS": "success", "LEAD_ACTION": "REPAIR",
            "INFERENCE_MODE": "INFERENCE_AVAILABLE", **delivery_env,
        }
        result = subprocess.run(["bash", "-c", step["run"]], cwd=case_dir, env=env,
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        receipt = json.loads((case_dir / "wow-dual-stream-receipt.json").read_text())
        assert receipt["lease_state"] == "RELEASED_ON_DELIVERY"
        assert receipt["worker_mode"] == "SAFE_HOLD"
        assert receipt["lease_expires_at"] != "2099-01-01T00:00:00Z"
        body = body_out.read_text()
        assert "- worker_mode: RUNNING" not in body
        assert "- lease_state: RELEASED_ON_DELIVERY" in body
        assert receipt["can_execute"] is False
        assert receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_manifest_1988_addition_preserves_amrt_and_priority_contracts():
    real = json.loads((ENGINE / "v17" / "engineering_dispatch_manifest.json").read_text())
    numbers = [row["issue_number"] for row in real["restoration"]]
    assert len(numbers) == len(set(numbers))
    ordered = sorted(real["restoration"], key=lambda row: (
        {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "P4": 4}[row["severity"]],
        row["priority_rank"],
    ))
    assert [row["issue_number"] for row in ordered[:2]] == [1021, 2136]
    row = next(item for item in real["restoration"] if item["issue_number"] == 1988)
    assert row["severity"] == "P0" and row["execution_lane"] == "RAPID"
    assert row["lease_group"] == "P0_NBA_RESTORE"
    assert row["amrt_owned"] is True and row["change_class"] == "B"
    assert row["can_execute"] is False
    assert row["conflict_keys"]


def test_manifest_2401_and_3184_are_dispatchable_in_order():
    """#1021: the queue needs reachable, still-reproducing coding incidents."""
    real = json.loads((ENGINE / "v17" / "engineering_dispatch_manifest.json").read_text())
    rows = {row["issue_number"]: row for row in real["restoration"]}
    assert rows[2401]["lease_group"] == "P0_RECOMMENDATION_RESTORE"
    assert rows[2401]["amrt_owned"] is True and rows[2401]["change_class"] == "B"
    assert rows[2401]["can_execute"] is False
    assert rows[3184]["severity"] == "P1" and "lease_group" not in rows[3184]
    # New work never outranks an existing P0.
    assert rows[2401]["priority_rank"] > max(
        row["priority_rank"] for row in real["restoration"]
        if row["severity"] == "P0" and row["issue_number"] != 2401)

    def pick(*issues, prs=()):
        return mod.select_target(real, list(issues), list(prs), [], now=NOW)

    first = pick(issue(2401), issue(3184))
    assert first["selected"]["incident_id"] == "2401"
    assert first["selected"]["execution_lane"] == "RAPID"
    # No shared conflict key: #3184 stays dispatchable while #2401 has an open PR.
    second = pick(issue(2401), issue(3184), prs=[pr(9001, incident=2401)])
    assert second["selected"]["incident_id"] == "3184"
    assert second["selected"]["execution_lane"] == "STANDARD"
    held = pick(issue(2401, labels=("needs-owner",)))
    assert held["selected"] is None and held["state"] == "BLOCKED_QUEUE"
