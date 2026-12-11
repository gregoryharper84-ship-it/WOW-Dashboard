"""Bind a repair target's exact head, required-check state and review decision.

The AMRT operating loop can already reconstruct admission, writer authority,
independent QA, release and production proof from durable evidence. What it
could not see was the one thing every later stage depends on: the bound repair
branch's **current** head, whether the ruleset-required checks passed on that
exact head, and whether a reviewer is still requesting changes. Without those
three reads a live loop stops at source-PR adoption and a restarted process
cannot tell "waiting for CI" apart from "CI is red" or "review asked for
rework".

This module supplies exactly those reads, and nothing else:

* the head is the PR's ``head.sha``, never a branch name resolved separately;
* CI state is delegated to ``required_checks_deploy.required_checks_state``, so
  the loop and the deploy gate agree on what "green" means (the three ruleset
  checks, GitHub Actions App 15368, latest run at that exact SHA, other apps
  never counted);
* a review decision is only ever *negative*: a standing ``CHANGES_REQUESTED``
  from the newest submitted review per reviewer. ``APPROVED`` is deliberately
  not derived here -- approval is the independent QA lane's authority, and a
  REST review list is not a durable exact-head QA receipt. An absent opinion is
  therefore reported as no opinion, which can never be read as approval;
* base currency is a hint for ``REFRESH_STALE_BRANCH``: ``None`` when ``main``
  could not be read, because an unread base is not a current base.

Every read is injected, bounded and refuses rather than truncates. A read
failure raises a typed code so the caller holds instead of guessing. No write,
no merge, no deploy. ``can_execute=false``; ``V17_TERMINAL_REDUCER``.
"""
from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from v17.agent_identity_policy import REQUIRED_REGRESSION_CHECKS
from v17.required_checks_deploy import required_checks_state

PAGE_SIZE = 100
MAX_REVIEW_PAGES = 10
SHA = re.compile(r"[0-9a-f]{40}")

# Review states that are a submitted, standing opinion. PENDING was never
# submitted; DISMISSED clears the reviewer's earlier standing opinion.
STANDING_REVIEW_STATES = frozenset({
    "APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED",
})


class RepairTargetEvidenceHold(ValueError):
    """A typed refusal: nothing was read, so nothing may be claimed."""


def check_run_paths(repo: str, sha: str) -> tuple[str, ...]:
    """One bounded read per ruleset-required check, at the exact head.

    Querying each required name directly means a commit carrying hundreds of
    optional check runs can never hide one behind pagination, and a run from
    another App can never be mistaken for a required context.
    """
    if not SHA.fullmatch(sha or ""):
        raise RepairTargetEvidenceHold("AMRT_REPAIR_HEAD_SHA_INVALID")
    return tuple(
        f"/repos/{repo}/commits/{sha}/check-runs?check_name="
        f"{urllib.parse.quote(name, safe='')}&filter=latest"
        f"&per_page={PAGE_SIZE}&page=1"
        for name in REQUIRED_REGRESSION_CHECKS
    )


def read_required_check_runs(
    read: Callable[[str], Any], *, repo: str, sha: str,
) -> list[dict[str, Any]] | None:
    """Every required check run at ``sha``, or ``None`` when that is unreadable.

    ``None`` is not "no runs": the caller must report the stage as unread rather
    than treating missing evidence as a pass.
    """
    runs: list[dict[str, Any]] = []
    for path in check_run_paths(repo, sha):
        payload = read(path)
        if not isinstance(payload, Mapping) or not isinstance(payload.get("check_runs"), list):
            return None
        runs.extend(row for row in payload["check_runs"] if isinstance(row, Mapping))
    return runs


def read_reviews(
    read: Callable[[str], Any], *, repo: str, pr_number: int,
) -> list[Any]:
    """All submitted reviews for the PR, paged, or a typed refusal."""
    reviews: list[Any] = []
    for page in range(1, MAX_REVIEW_PAGES + 1):
        rows = read(
            f"/repos/{repo}/pulls/{pr_number}/reviews"
            f"?per_page={PAGE_SIZE}&page={page}"
        )
        if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
            raise RepairTargetEvidenceHold("AMRT_REVIEW_INVENTORY_INVALID")
        reviews.extend(rows)
        if len(rows) < PAGE_SIZE:
            return reviews
    raise RepairTargetEvidenceHold("AMRT_REVIEW_INVENTORY_NOT_EXHAUSTIVE")


def standing_review_decision(reviews: Any) -> str:
    """``CHANGES_REQUESTED`` only from a standing review, otherwise no opinion.

    The newest submitted review per reviewer wins, so a later approval or a
    dismissal clears that reviewer's earlier block. Approval is never returned:
    this function may only downgrade a cycle, never authorize one.
    """
    if not isinstance(reviews, list):
        raise RepairTargetEvidenceHold("AMRT_REVIEW_INVENTORY_INVALID")
    latest: dict[str, tuple[int, str]] = {}
    for review in reviews:
        if not isinstance(review, Mapping):
            raise RepairTargetEvidenceHold("AMRT_REVIEW_INVENTORY_INVALID")
        state = str(review.get("state") or "").upper()
        if state not in STANDING_REVIEW_STATES:
            # PENDING never became a submitted opinion; unknown states are not
            # promoted into one either.
            continue
        user = review.get("user")
        login = user.get("login") if isinstance(user, Mapping) else None
        if not isinstance(login, str) or not login.strip():
            raise RepairTargetEvidenceHold("AMRT_REVIEW_AUTHOR_MISSING")
        order = review.get("id")
        if isinstance(order, bool) or not isinstance(order, int):
            order = 0
        prior = latest.get(login)
        if prior is None or order >= prior[0]:
            latest[login] = (order, state)
    if any(state == "CHANGES_REQUESTED" for _, state in latest.values()):
        return "CHANGES_REQUESTED"
    return ""


@dataclass(frozen=True)
class RepairTargetEvidence:
    """The bound target's exact head and the stage evidence read from it."""

    pr_number: int
    head_sha: str
    state: str
    base_sha: str
    ci_state: str
    review_decision: str
    base_is_current: bool | None

    def branch(self) -> dict[str, Any]:
        return {
            "head_sha": self.head_sha,
            "base_is_current": self.base_is_current,
        }

    def pull(self) -> dict[str, Any]:
        return {
            "number": self.pr_number,
            "state": self.state,
            "head_sha": self.head_sha,
            "ci_state": self.ci_state,
            "review_decision": self.review_decision,
        }

    def describe(self) -> str:
        return (
            f"AMRT_REPAIR_EVIDENCE:pr={self.pr_number}:head={self.head_sha}"
            f":ci={self.ci_state or 'UNREAD'}"
            f":review={self.review_decision or 'NO_OPINION'}"
            f":base_current={self.base_is_current}"
        )


def _main_head_sha(read: Callable[[str], Any], repo: str) -> str | None:
    """``main``'s head, or ``None`` when the read cannot be trusted."""
    try:
        payload = read(f"/repos/{repo}/branches/main")
    except Exception:
        return None
    commit = payload.get("commit") if isinstance(payload, Mapping) else None
    sha = commit.get("sha") if isinstance(commit, Mapping) else None
    return sha if isinstance(sha, str) and SHA.fullmatch(sha) else None


def bind_repair_target(
    read: Callable[[str], Any], *, repo: str, pr_number: int,
) -> RepairTargetEvidence:
    """Read one bound repair target into loop evidence. Read-only.

    The PR must still be open, on ``main`` and on the exact head being bound;
    anything else is a typed refusal rather than stale evidence.
    """
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number < 1:
        raise RepairTargetEvidenceHold("AMRT_REPAIR_PR_INVALID")
    pr = read(f"/repos/{repo}/pulls/{pr_number}")
    if not isinstance(pr, Mapping):
        raise RepairTargetEvidenceHold("AMRT_REPAIR_PULL_INVALID")
    if pr.get("number") != pr_number:
        raise RepairTargetEvidenceHold("AMRT_REPAIR_PULL_IDENTITY_MISMATCH")
    if pr.get("state") != "open":
        raise RepairTargetEvidenceHold("AMRT_REPAIR_PULL_NOT_OPEN")
    if pr.get("draft") is not False:
        raise RepairTargetEvidenceHold("AMRT_REPAIR_PULL_DRAFT")

    base = pr.get("base")
    head = pr.get("head")
    if not isinstance(base, Mapping) or base.get("ref") != "main":
        raise RepairTargetEvidenceHold("AMRT_REPAIR_BASE_NOT_MAIN")
    if not isinstance(head, Mapping):
        raise RepairTargetEvidenceHold("AMRT_REPAIR_PULL_INVALID")
    head_sha = head.get("sha")
    base_sha = base.get("sha")
    if not isinstance(head_sha, str) or not SHA.fullmatch(head_sha):
        raise RepairTargetEvidenceHold("AMRT_REPAIR_HEAD_SHA_INVALID")
    if not isinstance(base_sha, str) or not SHA.fullmatch(base_sha):
        raise RepairTargetEvidenceHold("AMRT_REPAIR_BASE_SHA_INVALID")

    # CI is read for the bound head only. An unreadable inventory is reported as
    # unread, which the loop already routes to COLLECT_STAGE_EVIDENCE.
    runs = read_required_check_runs(read, repo=repo, sha=head_sha)
    ci_state = "" if runs is None else required_checks_state(runs, head_sha)

    decision = standing_review_decision(read_reviews(read, repo=repo, pr_number=pr_number))

    main_sha = _main_head_sha(read, repo)
    return RepairTargetEvidence(
        pr_number=pr_number,
        head_sha=head_sha,
        state="open",
        base_sha=base_sha,
        ci_state=ci_state,
        review_decision=decision,
        # Unknown is not current: the loop only refreshes on an explicit False.
        base_is_current=None if main_sha is None else main_sha == base_sha,
    )
