"""Deterministic, no-model engineering work selection for 24x7 GitHub intake.

Inputs are read-only GitHub API snapshots from a trusted main-branch workflow.
This module NEVER executes code, approves changes, merges or authorizes wagers.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import re
from pathlib import Path

# Accept the canonical "#123" form AND the literal existing worker PR
# template: echo "Incident: \`$INCIDENT\`" (which produces "Incident: \`123\`").
# Keep grouped delimiters strict so malformed / partial IDs cannot claim a PR.
# GitHub PR bodies commonly place "Fixes #N" in a Markdown list.
MARKDOWN_ITEM_PREFIX = r"(?:[-*+]\s+|[0-9]+[.)]\s+)?"
INCIDENT_LINE = re.compile(
    r"(?im)^\s*" + MARKDOWN_ITEM_PREFIX
    + r"(?:Incident|Fixes|Closes|Resolves)\s*:\s*"
    r"(?:#(?P<hashed>[1-9][0-9]*)\b|"
    r"`(?P<backticked>[1-9][0-9]*)`|"
    r"(?P<plain>[1-9][0-9]*)\b)"
)
EXPLICIT_LINK = re.compile(
    r"(?im)^\s*" + MARKDOWN_ITEM_PREFIX
    + r"(?:Fixes|Closes|Resolves)\s+#([1-9][0-9]*)\b"
)
SHA = re.compile(r"^[0-9a-f]{40}$")
STOP_LABELS = {
    "needs-owner", "blocked", "security-hold", "do-not-automate",
    "no-autobuild", "no-auto-build", "duplicate", "wontfix",
}
# Independent-review intake tickets are work for reviewers, never BUILD
# targets for code writers. Labels are the explicit contract; the title
# prefixes also cover older SIRT intake tickets created without labels.
REVIEW_ONLY_LABELS = {
    "sirt-review-required", "independent-review-required",
    "review-only", "security-review-required",
}
REVIEW_ONLY_TITLE_PREFIXES = (
    "[sirt intake]", "[sirt / security review]",
)
PRIORITY = {
    "production-down": 0,
    "incident-p0": 0,
    "p0": 0,
    "production-restore": 1,
    "p1": 1,
    "incident-p1": 1,
    "p2": 2,
    "approved-improvement": 3,
    "engineering-improvement": 3,
}
MAX_ISSUES = 5000
MAX_PRS = 2000
MAX_RUNS = 1998
# One compare call per held PR; more candidates than this is reported, not hidden.
MAX_RESUME_ASSESSMENTS = 40
ATTEMPT_INCIDENT = re.compile(r"(?:^|\s)incident=([1-9][0-9]*)(?=\s|$)")


def labels(item: dict) -> set[str]:
    result = set()
    for value in item.get("labels", []):
        name = value.get("name") if isinstance(value, dict) else value
        if isinstance(name, str):
            result.add(name.strip().lower())
    return result


def review_only(issue: dict) -> bool:
    """True when the queue record asks for independent review, not a repair."""
    if labels(issue) & REVIEW_ONLY_LABELS:
        return True
    title = issue.get("title")
    return (
        isinstance(title, str)
        and title.strip().lower().startswith(REVIEW_ONLY_TITLE_PREFIXES)
    )


def eligible(issue: dict) -> tuple[int, int] | None:
    if not isinstance(issue, dict) or "pull_request" in issue:
        return None
    if issue.get("state") != "open":
        return None
    number = issue.get("number")
    if type(number) is not int or number <= 0:
        return None
    tags = labels(issue)
    if tags & STOP_LABELS:
        return None
    priorities = [PRIORITY[tag] for tag in tags if tag in PRIORITY]
    if not priorities:
        return None
    # Sensitively scoped changes get an existing independent review before merge;
    # selection itself never grants that approval.
    return min(priorities), number


def related_incidents(pr: dict) -> set[int]:
    body = pr.get("body") or ""
    if not isinstance(body, str):
        return set()
    tagged = {
        int(next(value for value in match.groups() if value is not None))
        for match in INCIDENT_LINE.finditer(body)
    }
    return tagged | {int(n) for n in EXPLICIT_LINK.findall(body)}


def valid_pr(pr: dict) -> bool:
    if not isinstance(pr, dict) or pr.get("state") != "open":
        return False
    number = pr.get("number")
    if type(number) is not int or number <= 0:
        return False
    head = pr.get("head") or {}
    base = pr.get("base") or {}
    return (
        isinstance(head, dict) and isinstance(base, dict)
        and isinstance(head.get("sha"), str)
        and SHA.fullmatch(head["sha"]) is not None
        and base.get("ref") == "main"
        and isinstance(head.get("repo"), dict)
        and isinstance(base.get("repo"), dict)
        and head["repo"].get("full_name") ==
        base["repo"].get("full_name")
    )


def _updated_timestamp(issue: dict) -> float:
    """Prefer recent incident activity among equal severities, not oldest IDs."""
    value = issue.get("updated_at")
    if not isinstance(value, str):
        return 0.0
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return 0.0
        return stamp.astimezone(timezone.utc).timestamp()
    except (ValueError, OverflowError):
        return 0.0


def prior_attempt_since_issue_update(issue: dict, runs: list) -> bool:
    """Treat an authenticated GitHub worker run as a one-attempt receipt.

    The same incident is not dispatched again until the issue gains new
    evidence. Run titles are only DENIAL evidence, never launch permission.
    """
    number = issue["number"]
    issue_updated = _updated_timestamp(issue)
    for run in runs:
        if not isinstance(run, dict):
            raise ValueError("worker inventory row invalid")
        title = run.get("displayTitle")
        match = ATTEMPT_INCIDENT.search(title) if isinstance(title, str) else None
        if match is None or int(match.group(1)) != number:
            continue
        created = _updated_timestamp({"updated_at": run.get("createdAt")})
        status = run.get("status")
        # A worker receipt can update the issue *after* run creation.
        # Only a verified completed-run boundary can prove new issue evidence.
        if status == "completed":
            attempt = _updated_timestamp({"updated_at": run.get("updatedAt")})
            if attempt <= 0 or created <= 0 or attempt < created:
                return True
        else:
            # Unknown or active status cannot authorize a second writer.
            return True
        if issue_updated <= 0 or attempt >= issue_updated:
            return True
    return False


def _active_legacy_auto_run(runs: list) -> bool:
    """Unattributable legacy AUTO jobs block overlap but not historic work."""
    for run in runs:
        if not isinstance(run, dict):
            raise ValueError("worker inventory row invalid")
        title = run.get("displayTitle")
        if (isinstance(title, str) and "incident=AUTO" in title.split()
                and run.get("status") in ("queued", "in_progress", "waiting", "pending", "requested")):
            return True
    return False


def _explicit_retry_authorized(incident: int, runs: list, retry_after_run_id: int) -> bool:
    """A manual retry is allowed only after the latest exact-target failed run."""
    matching = []
    for run in runs:
        title = run.get("displayTitle")
        match = ATTEMPT_INCIDENT.search(title) if isinstance(title, str) else None
        if match and int(match.group(1)) == incident:
            matching.append(run)
    if not matching:
        return False
    latest = max(
        matching,
        key=lambda run: (_updated_timestamp({"updated_at": run.get("createdAt")}),
                         run.get("databaseId") if type(run.get("databaseId")) is int else 0),
    )
    return (
        type(latest.get("databaseId")) is int
        and latest["databaseId"] == retry_after_run_id
        and latest.get("status") == "completed"
        and latest.get("conclusion") in ("failure", "timed_out")
    )


def plan(issues: list, prs: list, *, target: int | None = None,
         runs: list | None = None, retry_after_run_id: int | None = None,
         allowed_incidents: set[int] | None = None,
         conflict_held: set[int] | None = None,
         resume_held: set[tuple[int, str]] | None = None) -> dict:
    """Prefer P0/P1 restoration; resume existing PR, never duplicate its writer."""
    if not isinstance(issues, list) or not isinstance(prs, list):
        raise ValueError("inventory is not a pair of arrays")
    runs = [] if runs is None else runs
    if not isinstance(runs, list) or len(runs) > MAX_RUNS:
        raise ValueError("invalid or incomplete worker run inventory")
    if len(issues) > MAX_ISSUES or len(prs) > MAX_PRS:
        raise ValueError("inventory exceeded bounded scan; refuse truncated data")
    if target is not None and (type(target) is not int or target <= 0):
        raise ValueError("target must be a positive numeric incident ID")
    if allowed_incidents is not None and (
        not isinstance(allowed_incidents, set)
        or any(type(number) is not int or number <= 0 for number in allowed_incidents)
    ):
        raise ValueError("manifest incident allowlist invalid")
    if retry_after_run_id is not None and (
        target is None or type(retry_after_run_id) is not int or retry_after_run_id <= 0
    ):
        raise ValueError("manual retry requires exact incident and failed run ID")
    # Existing legacy auto workers cannot be safely mapped to any issue.
    # Deny all new writes while such a writer remains live.
    if _active_legacy_auto_run(runs):
        return {
            "action": "IDLE", "incident": None, "pr": None,
            "head_sha": None, "priority": None,
            "reason": "LEGACY_AUTO_WRITER_ACTIVE", "can_execute": False,
        }

    # A manual retry is an exact-run recovery, never a generic override
    # that becomes valid because issue metadata happened to change.
    if retry_after_run_id is not None and not _explicit_retry_authorized(
        target, runs, retry_after_run_id
    ):
        return {
            "action": "IDLE", "incident": None, "pr": None,
            "head_sha": None, "priority": None,
            "reason": "MANUAL_RETRY_RECEIPT_INVALID", "can_execute": False,
        }

    ranked = []
    review_only_ranked = []
    for issue in issues:
        priority = eligible(issue)
        if priority and (target is None or priority[1] == target) and (
            allowed_incidents is None or priority[1] in allowed_incidents
        ):
            tier, number = priority
            if review_only(issue):
                review_only_ranked.append((tier, number))
                continue
            ranked.append((tier, -_updated_timestamp(issue), number, issue))
    ranked.sort(key=lambda row: row[:3])
    # A held/open PR still owns its incident claim, but cannot consume every
    # selector tick while an unrelated eligible BUILD is ready. Keep the
    # highest-priority read-only follow-up as a fallback if no BUILD is safe.
    resumable = None
    for tier, _negative_updated, number, _issue in ranked:
        related_all = [
            pr for pr in prs
            if isinstance(pr, dict) and pr.get("state") == "open"
            and number in related_incidents(pr)
        ]
        # Untrusted or orphaned source PRs still own an incident claim.
        # Never generate a second branch to "fix" their missing provenance.
        if any(not valid_pr(pr) for pr in related_all):
            continue
        related = related_all
        if related:
            # A draft PR is a real non-duplicate claim, but not a runnable
            # review/merge step. Keep it untouched and move to another issue.
            ready = [pr for pr in related if pr.get("draft") is not True]
            if not ready:
                continue
            # Heads already proven unable to advance keep their incident claim
            # (no duplicate BUILD) but give up the resume slot.
            ready = [pr for pr in ready if
                     (pr["number"], pr["head"]["sha"]) not in (resume_held or set())]
            if resumable is None and ready:
                pr = min(ready, key=lambda row: row["number"])
                resumable = {
                    "action": "RESUME_PR", "incident": number,
                    "pr": pr["number"], "head_sha": pr["head"]["sha"],
                    "priority": tier, "reason": "EXISTING_PR_REQUIRES_EXACT_HEAD_GATES",
                    "can_execute": False,
                }
            continue
        # The provider dispatcher refuses a STANDARD incident while an open P0
        # owns one of its conflict keys. Like attempt history, this holds a new
        # BUILD only, never the read-only follow-up of an existing PR.
        if conflict_held and number in conflict_held:
            continue
        # Paid attempt history governs new BUILD only. It must never prevent
        # resuming an existing, identity-valid source PR through CI/review.
        if prior_attempt_since_issue_update(_issue, runs):
            if not (retry_after_run_id is not None and
                    _explicit_retry_authorized(number, runs, retry_after_run_id)):
                continue
        return {
            "action": "BUILD", "incident": number, "pr": None,
            "head_sha": None, "priority": tier,
            "reason": "NEXT_ELIGIBLE_PRIORITY_ISSUE", "can_execute": False,
        }
    if resumable is not None:
        return resumable
    if not ranked and review_only_ranked:
        return {
            "action": "IDLE", "incident": None, "pr": None,
            "head_sha": None, "priority": None,
            "reason": "REVIEW_ONLY_REQUIRES_INDEPENDENT_REVIEW",
            "can_execute": False,
        }
    reason = (
        "TARGET_NOT_IN_CANONICAL_MANIFEST"
        if target is not None and allowed_incidents is not None
        and target not in allowed_incidents
        else "TARGET_HELD_BY_OPEN_P0_CONFLICT"
        if target is not None and conflict_held and target in conflict_held
        else "NO_ELIGIBLE_ISSUE_OR_EXPLICIT_TARGET"
    )
    return {
        "action": "IDLE", "incident": None, "pr": None,
        "head_sha": None, "priority": None,
        "reason": reason, "can_execute": False,
    }


def plan_with_resume_evidence(issues: list, prs: list, assess, **kwargs) -> dict:
    """Skip resume candidates whose exact head cannot advance right now.

    ``assess(pr)`` reads evidence only. Holds are not remembered between runs:
    a new head or new check result is re-read on the next tick, so re-entry
    needs no cleanup. Every skipped PR is returned with its typed reason.
    """
    by_number = {pr["number"]: pr for pr in prs
                 if isinstance(pr, dict) and type(pr.get("number")) is int}
    held: set[tuple[int, str]] = set()
    receipts: list[dict] = []
    truncated = False
    while True:
        result = plan(issues, prs, resume_held=held, **kwargs)
        if result["action"] != "RESUME_PR":
            break
        if len(held) >= MAX_RESUME_ASSESSMENTS:
            truncated = True
            result = {**result, "action": "IDLE", "incident": None, "pr": None,
                      "head_sha": None, "priority": None}
            break
        evidence = assess(by_number[result["pr"]])
        if evidence["actionable"]:
            result["reason"] = evidence["decision"]
            break
        held.add((result["pr"], result["head_sha"]))
        receipts.append({"incident": result["incident"], "pr": result["pr"],
                         "head_sha": result["head_sha"],
                         "decision": evidence["decision"],
                         "reentry_trigger": evidence["reentry_trigger"]})
    if receipts and result["action"] == "IDLE":
        result["reason"] = ("RESUME_ASSESSMENT_LIMIT_REACHED" if truncated
                            else "ALL_RESUMABLE_PRS_HELD_BY_EVIDENCE")
    attached = {**result, "resume_held": receipts}
    attached["productive_cycle_accounting"] = _productive_cycle_accounting(result)
    if result["action"] == "IDLE":
        attached["queue_exhaustion_receipt"] = _queue_exhaustion_receipt(
            issues, prs, runs=kwargs.get("runs") or [],
            allowed_incidents=kwargs.get("allowed_incidents"),
            resume_held=receipts, result=result)
    return attached


INELIGIBLE_MANIFEST_EXCLUSIONS = (718, 1391)
SECURITY_HOLD_PR = 3411
OWNER_LOGIN = "gregoryharper84-ship-it"
APP_LOGIN = "wow-engineering[bot]"


def _productive_cycle_accounting(result: dict) -> dict:
    action = result.get("action")
    return {
        "cycle_outcome": action if action in {"IDLE", "BUILD", "RESUME_PR"} else "IDLE",
        "controller_execution_succeeded": True,
        "work_admitted": action in {"BUILD", "RESUME_PR"},
        "implementation_delivered": False,
        "tests_passed": False,
        "independent_acceptance_passed": False,
        "restoration_credit_earned": False,
        "can_execute": False,
    }


def _author(pr: dict) -> str:
    user = pr.get("user")
    if isinstance(user, dict) and isinstance(user.get("login"), str):
        return user["login"]
    return user if isinstance(user, str) else ""


def _security_held(pr: dict) -> bool:
    if pr.get("number") == SECURITY_HOLD_PR:
        return True
    tags = labels(pr)
    return bool(tags & {"security-hold", "do-not-automate"})


def _handoffs(issues: list, prs: list, runs: list, allowed: set[int] | None) -> list[dict]:
    handoffs = []
    for pr in prs:
        if not isinstance(pr, dict) or type(pr.get("number")) is not int:
            continue
        number = pr["number"]
        head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
        sha = head.get("sha") if isinstance(head.get("sha"), str) else ""
        if _security_held(pr):
            handoffs.append({
                "target": number, "code": "SECURITY_HOLD_NO_SYNC",
                "handoff": "CANONICAL_WRITER_RECONCILIATION",
                "workflow": None, "inputs": {},
            })
            continue
        behind = pr.get("mergeable_state") == "behind"
        if not behind or pr.get("state") != "open":
            continue
        author = _author(pr)
        if author == APP_LOGIN and pr.get("draft") is not True:
            handoffs.append({
                "target": number, "code": "APP_PR_BEHIND_MAIN",
                "handoff": "KEEP_CURRENT_APP_SWEEP",
                "workflow": "wow-v17-engineering-pr-keep-current.yml",
                "inputs": {"pr_number": str(number)},
            })
        elif author == OWNER_LOGIN and SHA.fullmatch(sha):
            handoffs.append({
                "target": number, "code": "OWNER_PR_BEHIND_MAIN",
                "handoff": "KEEP_CURRENT_OWNER_SYNC",
                "workflow": "wow-v17-engineering-pr-keep-current.yml",
                "inputs": {"pr_number": str(number), "expected_head_sha": sha},
                "actor": OWNER_LOGIN, "preserve_draft": True, "merge_authority": False,
            })
    for issue in issues:
        if not isinstance(issue, dict) or type(issue.get("number")) is not int:
            continue
        number = issue["number"]
        if allowed is not None and number in allowed and not labels(issue) & set(PRIORITY):
            handoffs.append({
                "target": number, "code": "MISSING_ISSUE_PRIORITY_LABEL",
                "handoff": "GITHUB_ISSUE_PRIORITY_LABEL",
                "labels": ["p0", "incident-p0"],
            })
        if eligible(issue) and prior_attempt_since_issue_update(issue, runs):
            failed = _latest_failed_run(number, runs)
            if failed is not None:
                handoffs.append({
                    "target": number, "code": "PRIOR_ATTEMPT_HOLD",
                    "handoff": "OWNER_EXACT_RUN_RETRY",
                    "failed_run_id": failed["databaseId"],
                    "attempt_number": failed.get("attempt_number", 1),
                })
    return handoffs


def _latest_failed_run(incident: int, runs: list) -> dict | None:
    matching = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        title = run.get("displayTitle")
        match = ATTEMPT_INCIDENT.search(title) if isinstance(title, str) else None
        if match and int(match.group(1)) == incident and run.get("status") == "completed" \
                and run.get("conclusion") in {"failure", "timed_out"} \
                and type(run.get("databaseId")) is int:
            matching.append(run)
    if not matching:
        return None
    return max(matching, key=lambda run: (
        _updated_timestamp({"updated_at": run.get("createdAt")}), run["databaseId"]))


def _queue_exhaustion_receipt(issues, prs, *, runs, allowed_incidents, resume_held, result) -> dict:
    eligible_issues = [issue for issue in issues if eligible(issue)]
    claims = [pr for pr in prs if isinstance(pr, dict) and pr.get("state") == "open"
              and related_incidents(pr)]
    stale = [pr for pr in claims if isinstance(pr.get("head"), dict)
             and any(row.get("head_sha") == pr["head"].get("sha") for row in resume_held)]
    drafts = [pr for pr in claims if pr.get("draft") is True]
    prior = [issue for issue in eligible_issues
             if prior_attempt_since_issue_update(issue, runs)]
    owner_holds = [issue for issue in issues if isinstance(issue, dict)
                   and labels(issue) & STOP_LABELS]
    unranked = []
    if allowed_incidents is not None:
        present = {issue.get("number") for issue in issues if isinstance(issue, dict)}
        unranked = sorted(number for number in allowed_incidents
                          if number in present and eligible(
                              next(issue for issue in issues
                                   if isinstance(issue, dict) and issue.get("number") == number)) is None)
    advanceable_build = 0 if result.get("action") != "BUILD" else 1
    advanceable_resume = 0 if result.get("action") != "RESUME_PR" else 1
    handoffs = _handoffs(issues, prs, runs, allowed_incidents)
    blocked = sorted({row["target"] for row in handoffs
                      if row["code"] in {"SECURITY_HOLD_NO_SYNC", "PRIOR_ATTEMPT_HOLD",
                                         "MISSING_ISSUE_PRIORITY_LABEL"}})
    exhausted = advanceable_build == 0 and advanceable_resume == 0
    return {
        "disposition": ("QUEUE_EXHAUSTED_RECOVERY_REQUIRED" if exhausted
                        else "QUEUE_NOT_EXHAUSTED"),
        "advanceable_build_count": advanceable_build,
        "advanceable_resume_pr_count": advanceable_resume,
        "eligible_issues_count": len(eligible_issues),
        "existing_pr_claims_count": len(claims),
        "stale_heads_count": len(stale),
        "draft_claims_count": len(drafts),
        "prior_attempt_holds_count": len(prior),
        "owner_holds_count": len(owner_holds),
        "unranked_manifest_entries_count": len(unranked),
        "ineligible_manifest_exclusions": list(INELIGIBLE_MANIFEST_EXCLUSIONS),
        "blocked_targets": blocked,
        "handoffs": handoffs,
        "can_execute": False,
    }


def manifest_issue_allowlist(manifest: dict) -> set[int]:
    """Validate and extract the canonical, non-executable dispatch manifest."""
    if (
        not isinstance(manifest, dict)
        or manifest.get("can_execute") is not False
        or manifest.get("terminal_authority") != "V17_TERMINAL_REDUCER"
    ):
        raise ValueError("canonical dispatch manifest invalid")
    allowed: set[int] = set()
    for stream in ("restoration", "acceleration"):
        entries = manifest.get(stream)
        if not isinstance(entries, list):
            raise ValueError("canonical dispatch manifest stream invalid")
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("canonical dispatch manifest entry invalid")
            number = entry.get("issue_number")
            if type(number) is not int or number <= 0 or number in allowed:
                raise ValueError("canonical dispatch manifest issue identity invalid")
            allowed.add(number)
    if not allowed:
        raise ValueError("canonical dispatch manifest empty")
    return allowed


def p0_conflict_held_incidents(manifest: dict, issues: list) -> set[int]:
    """Open incidents the dispatcher holds: not coding work, or behind an open P0.

    Uses the dispatcher's own queue functions so the two cannot drift.
    """
    try:
        from .engineering_dispatch_queue import (
            build_queue, standard_conflicts_with_rapid, work_type_hold,
        )
    except ImportError:  # executed as a script
        from engineering_dispatch_queue import (  # type: ignore
            build_queue, standard_conflicts_with_rapid, work_type_hold,
        )
    queue = build_queue(manifest, issues)
    return {
        row["issue_number"] for row in queue["records"]
        if work_type_hold(row) or row["execution_lane"] == "STANDARD"
        and standard_conflicts_with_rapid(queue, row["incident_id"])
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--issues", type=Path, required=True)
    parser.add_argument("--prs", type=Path, required=True)
    parser.add_argument("--runs", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--target", type=int)
    parser.add_argument("--retry-after-run-id", type=int)
    parser.add_argument("--resume-evidence-main-sha",
                        help="Protected main SHA; read exact-head evidence for RESUME_PR")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    issues = json.loads(args.issues.read_text(encoding="utf-8"))
    allowed_incidents = conflict_held = None
    if args.manifest:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        allowed_incidents = manifest_issue_allowlist(manifest)
        conflict_held = p0_conflict_held_incidents(manifest, issues)
    prs = json.loads(args.prs.read_text(encoding="utf-8"))
    options = dict(
        target=args.target,
        runs=json.loads(args.runs.read_text(encoding="utf-8")) if args.runs else [],
        retry_after_run_id=args.retry_after_run_id,
        allowed_incidents=allowed_incidents,
        conflict_held=conflict_held,
    )
    if args.resume_evidence_main_sha is not None:
        try:
            from .engineering_resume_evidence import SHA as FULL_SHA, assess
        except ImportError:  # executed as a script
            from engineering_resume_evidence import SHA as FULL_SHA, assess  # type: ignore
        main_sha = args.resume_evidence_main_sha
        if not FULL_SHA.fullmatch(main_sha):
            raise ValueError("--resume-evidence-main-sha must be a full commit SHA")
        result = plan_with_resume_evidence(
            issues, prs, lambda pr: assess(pr, main_sha), **options)
    else:
        result = plan(issues, prs, **options)
    args.output.write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
