"""Integration repair selection for the existing V17 provider dispatcher.

The dispatcher may only spend a provider worker on a pull request that needs a
real code repair: a merge conflict, or failing required checks on the current
head.  A pull that is merely *behind main* is not repair work -- branch currency
belongs to ``wow-v17-engineering-pr-keep-current``, which updates
``wow-engineering[bot]`` pull requests with an App token and triggers the normal
PR checks for free.

This module makes only that selection decision, statelessly: one inventory in,
one selected pull or none out.  It never merges, pushes, refreshes a branch,
reruns a workflow, deploys or waives a gate, and it returns ``can_execute: false``
with no merge authorization.

Two fail-closed rules survive from the earlier design:

* Required-check success recorded against an older head is not evidence about the
  current head, so a stale green check can never select a pull request.
* Unattested evidence -- an unknown ``behind_by``, an unrecognised merge state, a
  missing author -- is never guessed at.  It excludes **that pull** from
  selection with an exact blocker.  A single cloudy pull therefore cannot disable
  selection for the rest of the inventory; the blockers stay in the receipt.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from typing import Any, Mapping, Sequence

try:  # imported as v17.pr_integration_reservation
    from .engineering_pr_keep_current import ENGINEERING_BOT_LOGIN
except ImportError:  # direct `python artifacts/wow-engine/v17/pr_integration_reservation.py`
    from engineering_pr_keep_current import ENGINEERING_BOT_LOGIN

TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
STARVATION_WARNING_HOURS = 72.0

READY = "READY_FOR_AUTHORIZED_INTEGRATION"
BEHIND_BASE = "BEHIND_BASE"
CLOSED_OR_MERGED = "CLOSED_OR_MERGED"
CONFLICT_REPAIR = "MERGE_CONFLICT_REPAIR_REQUIRED"
CHECKS_REPAIR = "REQUIRED_CHECKS_FAILED_REPAIR_REQUIRED"
# Mechanical branch currency already has an owner: wow-v17-engineering-pr-keep-current
# updates behind-main wow-engineering[bot] PRs with an App token, which triggers the
# normal PR checks. The selector records that ownership instead of paying a provider
# worker to run `update-branch`.
REFRESH_OWNER = "WOW_V17_ENGINEERING_PR_KEEP_CURRENT"
# keep-current resolves candidates with its exact login, ENGINEERING_BOT_LOGIN. It is
# imported from that module rather than re-declared here so the two identities cannot
# drift; any other author is never seen by that sweep.
REFRESH_OWNER_KEEP_CURRENT = "KEEP_CURRENT_SELECTS_THIS_PULL"
REFRESH_OWNER_NO_OWNER = "NO_AUTOMATIC_REFRESH_OWNER_FOR_AUTHOR"
REFRESH_OWNER_AUTHOR_UNATTESTED = "AUTHOR_UNATTESTED"
REFRESH_OWNER_MERGE_STATE_UNATTESTED = "MERGE_STATE_NOT_ATTESTED_AS_BEHIND"

SELECTED = "SELECTED"
NO_ELIGIBLE_PULL = "NO_ELIGIBLE_PULL"
BLOCKED_EVIDENCE = "BLOCKED_EVIDENCE"

SELECTABLE_STATES = frozenset({READY, BEHIND_BASE, CONFLICT_REPAIR, CHECKS_REPAIR})
CODE_REPAIR_STATES = frozenset({CONFLICT_REPAIR, CHECKS_REPAIR})
MERGE_STATES = frozenset(
    {"behind", "clean", "blocked", "dirty", "draft", "has_hooks", "unstable", "unknown"}
)
DISPATCH_PROVIDERS = frozenset({"openai", "anthropic"})
FAILING_CONCLUSIONS = frozenset(
    {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}
)
PASSING_CONCLUSIONS = frozenset({"SUCCESS", "NEUTRAL", "SKIPPED"})
CHECK_STATES = frozenset({"SUCCESS", "FAILURE", "PENDING", "MISSING"})
REVIEW_STATES = frozenset({"APPROVED", "CHANGES_REQUESTED", "PENDING"})
REPOSITORY_STATES = frozenset({"open", "closed", "merged"})

_HEX = frozenset("0123456789abcdef")


def _sha(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 40 and all(c in _HEX for c in value.lower())


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _hours(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and isfinite(value)
        and value >= 0
    )


def _parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _assess_pull(pull: Any, index: int) -> dict[str, Any]:
    """Return one attested pull assessment, or an excluded record with blockers."""
    if not isinstance(pull, Mapping):
        return {"index": index, "invalid": True, "number": None, "blockers": [f"PULL_{index}_NOT_A_MAPPING"]}

    blockers: list[str] = []
    number = pull.get("number")
    if not (_count(number) and number > 0):
        blockers.append(f"PULL_{index}_NUMBER_INVALID")
    head = pull.get("head_sha")
    if not _sha(head):
        blockers.append(f"PULL_{index}_HEAD_SHA_INVALID")

    repository_state = str(pull.get("state") or "open").strip().lower()
    if repository_state not in REPOSITORY_STATES:
        blockers.append(f"PULL_{index}_STATE_UNKNOWN")

    draft = pull.get("draft", False)
    if not isinstance(draft, bool):
        blockers.append(f"PULL_{index}_DRAFT_FLAG_INVALID")

    review = str(pull.get("review_state") or "").strip().upper()
    if review not in REVIEW_STATES:
        blockers.append(f"PULL_{index}_REVIEW_STATE_UNKNOWN")

    behind = pull.get("behind_by")
    if not _count(behind):
        blockers.append(f"PULL_{index}_BEHIND_BASE_UNATTESTED")

    author_login = pull.get("author_login")
    if author_login is not None:
        author_login = str(author_login).strip() or None
        if author_login is None:
            blockers.append(f"PULL_{index}_AUTHOR_INVALID")

    merge_state = pull.get("merge_state")
    if merge_state is not None:
        merge_state = str(merge_state).strip().lower() or None
        if merge_state is not None and merge_state not in MERGE_STATES:
            blockers.append(f"PULL_{index}_MERGE_STATE_UNKNOWN")

    age_hours = pull.get("age_hours")
    if not _hours(age_hours):
        blockers.append(f"PULL_{index}_AGE_UNATTESTED")

    checks = pull.get("checks")
    check_status: str | None = None
    check_sha: Any = None
    if not isinstance(checks, Mapping):
        blockers.append(f"PULL_{index}_REQUIRED_CHECKS_UNATTESTED")
    else:
        check_status = str(checks.get("status") or "").strip().upper() or None
        check_sha = checks.get("sha")
        if check_status not in CHECK_STATES:
            blockers.append(f"PULL_{index}_REQUIRED_CHECKS_STATUS_UNKNOWN")
        if not _sha(check_sha):
            blockers.append(f"PULL_{index}_REQUIRED_CHECKS_SHA_INVALID")

    accepted = pull.get("accepted_head_sha")
    if accepted is not None and not _sha(accepted):
        blockers.append(f"PULL_{index}_ACCEPTED_HEAD_SHA_INVALID")

    if blockers:
        return {"index": index, "invalid": True, "number": number if _count(number) else None, "blockers": blockers}

    if repository_state in {"closed", "merged"}:
        state = CLOSED_OR_MERGED
    elif draft:
        state = "DRAFT"
    elif review != "APPROVED":
        state = "REVIEW_NOT_APPROVED"
    elif merge_state == "dirty":
        # A real conflict cannot be fixed by a mechanical update-branch.
        state = CONFLICT_REPAIR
    elif check_sha != head:
        state = "CHECKS_NOT_ON_CURRENT_HEAD"
    elif check_status == "FAILURE":
        state = CHECKS_REPAIR
    elif check_status == "PENDING":
        state = "CHECKS_PENDING"
    elif check_status == "MISSING":
        state = "CHECKS_MISSING"
    elif behind > 0:
        state = BEHIND_BASE
    elif accepted != head:
        state = "FRESH_ACCEPTANCE_REQUIRED"
    else:
        state = READY

    requires_code_repair = state in CODE_REPAIR_STATES
    requires_refresh = state == BEHIND_BASE
    requires_fresh_acceptance = requires_refresh or requires_code_repair or accepted != head
    return {
        "index": index,
        "invalid": False,
        "number": number,
        "head_sha": head,
        "state": state,
        "selectable": state in SELECTABLE_STATES,
        "requires_code_repair": requires_code_repair,
        "requires_refresh": requires_refresh,
        "requires_fresh_acceptance": requires_fresh_acceptance,
        "merge_state": merge_state,
        "author_login": author_login,
        "behind_by": behind,
        "age_hours": float(age_hours),
    }


def _blocked(reason: str, **extra: Any) -> dict[str, Any]:
    result = {
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
        "decision": BLOCKED_EVIDENCE,
        "blockers": [reason],
        "selected_pull_number": None,
        "selected_head_sha": None,
        "requires_code_repair": False,
        "requires_refresh": False,
        "requires_fresh_acceptance": False,
        "refresh_owner": None,
        "refresh_owner_reason": None,
        "excluded": [],
        "waiting": [],
        "starvation_risk": [],
    }
    result.update(extra)
    return result


def plan_integration(pulls: Sequence[Mapping[str, Any]], *, now: datetime) -> dict[str, Any]:
    """Select at most one pull request for a repair dispatch.

    The plan is stateless: it reads one supplied inventory and returns the oldest
    eligible pull, or none.  Cross-run single-flight is the dispatcher's job, not
    this module's.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("NOW_MUST_BE_TIMEZONE_AWARE")
    if not isinstance(pulls, Sequence) or isinstance(pulls, (str, bytes)):
        return _blocked("PULL_INVENTORY_NOT_A_SEQUENCE")

    assessed = [_assess_pull(pull, index) for index, pull in enumerate(pulls)]
    excluded = [item for item in assessed if item["invalid"]]
    attested = [item for item in assessed if not item["invalid"]]

    counts: dict[int, int] = {}
    for item in attested:
        counts[item["number"]] = counts.get(item["number"], 0) + 1
    ambiguous = {number for number, seen in counts.items() if seen > 1}
    for item in attested:
        if item["number"] in ambiguous:
            excluded.append(
                {
                    "index": item["index"],
                    "invalid": True,
                    "number": item["number"],
                    "blockers": ["DUPLICATE_PULL_NUMBER"],
                }
            )
    attested = [item for item in attested if item["number"] not in ambiguous]

    candidates = sorted(
        (item for item in attested if item["selectable"]),
        key=lambda item: (-item["age_hours"], item["number"]),
    )
    selected = candidates[0] if candidates else None
    selected_number = selected["number"] if selected else None

    waiting = [
        item["number"]
        for item in attested
        if item["number"] != selected_number and item["state"] != CLOSED_OR_MERGED
    ]
    starvation_risk = [
        item["number"]
        for item in attested
        if item["number"] != selected_number
        and item["state"] != CLOSED_OR_MERGED
        and item["age_hours"] >= STARVATION_WARNING_HOURS
    ]

    # Only wow-engineering[bot] authored, open, non-draft PRs reported as `behind`
    # are candidates for wow-v17-engineering-pr-keep-current. Crediting that sweep
    # for any other author would name an owner that will never see the pull.
    refresh_owner: str | None = None
    refresh_owner_reason: str | None = None
    if selected and selected["requires_refresh"] and not selected["requires_code_repair"]:
        if selected["merge_state"] != "behind":
            refresh_owner_reason = REFRESH_OWNER_MERGE_STATE_UNATTESTED
        elif selected["author_login"] is None:
            refresh_owner_reason = REFRESH_OWNER_AUTHOR_UNATTESTED
        elif selected["author_login"] == ENGINEERING_BOT_LOGIN:
            refresh_owner = REFRESH_OWNER
            refresh_owner_reason = REFRESH_OWNER_KEEP_CURRENT
        else:
            refresh_owner_reason = REFRESH_OWNER_NO_OWNER

    return {
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
        "decision": SELECTED if selected else NO_ELIGIBLE_PULL,
        # Excluded pulls keep their exact reason in the receipt; they never vote on
        # the decision, so one unattested pull cannot blind the whole inventory.
        "blockers": [],
        "selected_pull_number": selected_number,
        "selected_head_sha": selected["head_sha"] if selected else None,
        "requires_code_repair": bool(selected and selected["requires_code_repair"]),
        "requires_refresh": bool(selected and selected["requires_refresh"]),
        "requires_fresh_acceptance": bool(selected and selected["requires_fresh_acceptance"]),
        "refresh_owner": refresh_owner,
        "refresh_owner_reason": refresh_owner_reason,
        "excluded": excluded,
        "waiting": waiting,
        "starvation_risk": starvation_risk,
    }


def summarize_status_rollup(rollup: Any) -> str:
    """Reduce GitHub's per-PR check rollup to one attested status.

    ``UNATTESTED`` is returned for an unrecognised shape so the pull record is
    rejected downstream instead of being treated as green.
    """
    if not isinstance(rollup, list) or not rollup:
        return "MISSING"
    failed = False
    pending = False
    for entry in rollup:
        if not isinstance(entry, Mapping):
            return "UNATTESTED"
        state = str(entry.get("state") or "").strip().upper()
        if state:
            # Legacy commit-status context (no status/conclusion pair).
            if state in {"FAILURE", "ERROR"}:
                failed = True
            elif state != "SUCCESS":
                pending = True
            continue
        status = str(entry.get("status") or "").strip().upper()
        conclusion = str(entry.get("conclusion") or "").strip().upper()
        if not status and not conclusion:
            return "UNATTESTED"
        if status and status != "COMPLETED":
            pending = True
        elif conclusion in FAILING_CONCLUSIONS:
            failed = True
        elif conclusion not in PASSING_CONCLUSIONS:
            pending = True
    if failed:
        return "FAILURE"
    if pending:
        return "PENDING"
    return "SUCCESS"


def _author_login(pull: Mapping[str, Any]) -> str | None:
    """Extract the PR author login from either `gh pr list` shape or a flat record."""
    author = pull.get("author")
    if isinstance(author, Mapping):
        return str(author.get("login") or "").strip() or None
    return str(pull.get("author_login") or "").strip() or None


def github_pull_record(pull: Any, *, now: datetime, behind_by: Any) -> dict[str, Any]:
    """Normalise one ``gh pr list`` row into the attested pull record.

    ``behind_by`` must come from an explicit base comparison; when it is unknown
    the record stays unattested and that pull is excluded.  No acceptance is
    inferred from a green rollup, so ``accepted_head_sha`` is only ever supplied
    by a caller that holds independent QA/Release evidence for the exact head.
    """
    if not isinstance(pull, Mapping):
        return {
            "number": None,
            "head_sha": None,
            "state": "unknown",
            "draft": False,
            "review_state": "PENDING",
            "checks": {"status": "UNATTESTED", "sha": None},
            "accepted_head_sha": None,
            "behind_by": behind_by,
            "merge_state": None,
            "author_login": None,
            "age_hours": None,
        }
    head = pull.get("headRefOid")
    review = str(pull.get("reviewDecision") or "").strip().upper()
    review_state = {
        "APPROVED": "APPROVED",
        "CHANGES_REQUESTED": "CHANGES_REQUESTED",
    }.get(review, "PENDING")
    created = _parse_ts(pull.get("createdAt"))
    return {
        "number": pull.get("number"),
        "head_sha": head,
        "state": str(pull.get("state") or "open").strip().lower(),
        "draft": pull.get("isDraft") is True,
        "review_state": review_state,
        "checks": {
            "status": summarize_status_rollup(pull.get("statusCheckRollup")),
            "sha": head,
        },
        "accepted_head_sha": None,
        "behind_by": behind_by,
        "merge_state": str(pull.get("mergeStateStatus") or "").strip().lower() or None,
        "author_login": _author_login(pull),
        "age_hours": None if created is None else max(0.0, (now - created).total_seconds() / 3600.0),
    }


def render_integration_receipt(
    plan: Mapping[str, Any], *, mode: str, generated_at: datetime, provider: str = "none"
) -> dict[str, Any]:
    """Render the auditable selector receipt; never authorises a merge."""
    decision = plan.get("decision")
    if decision == BLOCKED_EVIDENCE:
        status = BLOCKED_EVIDENCE
    elif decision == NO_ELIGIBLE_PULL:
        status = NO_ELIGIBLE_PULL
    else:
        status = SELECTED
    # Branch currency is not a code repair: wow-v17-engineering-pr-keep-current
    # already updates behind-main wow-engineering[bot] PRs with an App token that
    # triggers normal CI. Paying a provider worker for a mechanical update-branch
    # would duplicate that lane, so dispatch is limited to real repairs (a merge
    # conflict or failing required checks on the current head).
    requires_code_repair = bool(plan.get("requires_code_repair"))
    requires_refresh = bool(plan.get("requires_refresh"))
    dispatch_repair = bool(
        mode == "dispatch"
        and status == SELECTED
        and requires_code_repair
        and plan.get("selected_pull_number") is not None
        and str(provider).strip().lower() in DISPATCH_PROVIDERS
    )
    # The plan already decided who, if anyone, owns a mechanical refresh; the
    # receipt must not re-derive an owner from rules the plan did not apply.
    refresh_owner = plan.get("refresh_owner") if status == SELECTED else None
    refresh_owner_reason = plan.get("refresh_owner_reason") if status == SELECTED else None
    return {
        "status": status,
        "mode": mode,
        "provider": str(provider).strip().lower() or "none",
        "plan_decision": decision,
        "selected_pull_number": plan.get("selected_pull_number"),
        "selected_head_sha": plan.get("selected_head_sha"),
        "requires_code_repair": requires_code_repair,
        "requires_refresh": requires_refresh,
        "requires_fresh_acceptance": bool(plan.get("requires_fresh_acceptance")),
        "refresh_owner": refresh_owner,
        "refresh_owner_reason": refresh_owner_reason,
        "dispatch_repair": dispatch_repair,
        "starvation_risk": list(plan.get("starvation_risk") or []),
        "waiting": list(plan.get("waiting") or []),
        "excluded": list(plan.get("excluded") or []),
        "blockers": list(plan.get("blockers") or []),
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
        "generated_at": _iso(generated_at),
    }


def _load_json(path: str | None) -> Any:
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_receipt(path: str, receipt: Mapping[str, Any]) -> None:
    Path(path).write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _disabled_receipt(generated_at: datetime) -> dict[str, Any]:
    return {
        "status": "DISABLED",
        "mode": "off",
        "provider": "none",
        "plan_decision": "NOT_EVALUATED",
        "selected_pull_number": None,
        "selected_head_sha": None,
        "requires_code_repair": False,
        "requires_refresh": False,
        "requires_fresh_acceptance": False,
        "refresh_owner": None,
        "refresh_owner_reason": None,
        "dispatch_repair": False,
        "starvation_risk": [],
        "waiting": [],
        "excluded": [],
        "blockers": [],
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
        "generated_at": _iso(generated_at),
    }


def main(argv: Sequence[str] | None = None) -> int:
    """CLI used by the provider dispatcher.  Read-only; never merges."""
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    select = subcommands.add_parser("select", help="select the next integration repair")
    select.add_argument("--mode", choices=("off", "report", "dispatch"), default="off")
    select.add_argument("--output", required=True)
    select.add_argument("--prs-file", default=None)
    select.add_argument("--provider", default="none")
    select.add_argument("--now", default=None)
    args = parser.parse_args(argv)

    now = _parse_ts(args.now) if args.now else datetime.now(timezone.utc)
    if now is None:
        raise SystemExit("NOW_INVALID")
    if args.mode == "off":
        receipt = _disabled_receipt(now)
        _write_receipt(args.output, receipt)
        print(json.dumps(receipt, sort_keys=True))
        return 0

    payload = _load_json(args.prs_file)
    if not isinstance(payload, list):
        receipt = render_integration_receipt(
            {"decision": BLOCKED_EVIDENCE, "blockers": ["PULL_EVIDENCE_UNREADABLE"]},
            mode=args.mode,
            generated_at=now,
            provider=args.provider,
        )
    else:
        pulls = [
            github_pull_record(
                pull,
                now=now,
                behind_by=(pull.get("behind_by") if isinstance(pull, Mapping) else None),
            )
            for pull in payload
        ]
        plan = plan_integration(pulls, now=now)
        receipt = render_integration_receipt(
            plan, mode=args.mode, generated_at=now, provider=args.provider
        )
    _write_receipt(args.output, receipt)
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entrypoint
    raise SystemExit(main())


# Only what the dispatcher, the CLI and the tests actually import. State names and
# owner reasons stay module-internal; nothing outside reads them.
__all__ = [
    "ENGINEERING_BOT_LOGIN",
    "github_pull_record",
    "main",
    "plan_integration",
    "render_integration_receipt",
    "summarize_status_rollup",
]
