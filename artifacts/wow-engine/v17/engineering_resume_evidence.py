"""Read-only exact-head evidence for the 24x7 selector's RESUME_PR choice.

The native controller used to pick the lowest-numbered ready PR on every tick
and only then discover that nothing could be done with it, so one stale PR hid
every other one (#1021, observed on #3104). This module answers one question
per candidate: can this exact head advance now? Anything else is a typed hold.

It never reviews, dispatches, merges, updates a branch or grants authority.
"""
from __future__ import annotations

import json
import re
import subprocess

try:
    from .engineering_delivery_pipeline import QA_CHECK, reduce_pr
except ImportError:  # executed as a script
    from engineering_delivery_pipeline import QA_CHECK, reduce_pr  # type: ignore

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
SHA = re.compile(r"[0-9a-f]{40}\Z")
ACTIONABLE = "REVIEW_STAGE_ACCEPTED"


class EvidenceUnreadable(RuntimeError):
    """GitHub evidence is missing or malformed; the candidate stays held."""


def _api(path: str, jq: str, *, runner, paginate: bool = False) -> str:
    command = ["gh", "api", *(["--paginate"] if paginate else []), path, "--jq", jq]
    try:
        call = runner(command, capture_output=True, encoding="utf-8", check=False)
    except (OSError, UnicodeDecodeError) as exc:
        raise EvidenceUnreadable("GITHUB_READ_FAILED") from exc
    if call.returncode != 0:
        raise EvidenceUnreadable("GITHUB_READ_FAILED")
    return call.stdout


def _checks(head: str, query: str, *, runner) -> list:
    text = _api(f"/repos/{REPO}/commits/{head}/check-runs?per_page=100&{query}",
                ".check_runs[] | {id, name, status, conclusion, app: {id: .app.id}, "
                "output: {title: .output.title, summary: .output.summary}}",
                runner=runner, paginate=True)
    try:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    except ValueError as exc:
        raise EvidenceUnreadable("CHECK_INVENTORY_INVALID") from exc


def assess(pr: dict, main_sha: str, *, runner=subprocess.run) -> dict:
    """Return {'actionable', 'decision', 'reentry_trigger'} for one exact head."""
    def held(decision: str, trigger: str) -> dict:
        return {"actionable": False, "decision": decision, "reentry_trigger": trigger}

    head = pr["head"]["sha"]
    if not SHA.fullmatch(main_sha) or not SHA.fullmatch(head):
        raise ValueError("exact main and head SHAs are required")
    try:
        behind = _api(f"/repos/{REPO}/compare/{main_sha}...{head}?per_page=1",
                      ".behind_by", runner=runner).strip()
        if not re.fullmatch(r"[0-9]+", behind):
            raise EvidenceUnreadable("COMPARE_INVALID")
        if int(behind) > 0:
            # Protected main requires an up-to-date head, so checks recorded on
            # this one cannot finish a release. A sync creates a new SHA.
            return held("STALE_HEAD_BEHIND_MAIN", "PR_HEAD_SYNCHRONIZED_WITH_MAIN")
        # filter=latest can hide an older signed REJECT, so read its history too.
        checks = _checks(head, "filter=latest", runner=runner)
        checks += _checks(
            head, "filter=all&check_name=" + QA_CHECK.replace(" ", "%20"), runner=runner)
        decision = reduce_pr(pr, checks, head)
    except EvidenceUnreadable as exc:
        return held("RESUME_EVIDENCE_UNREADABLE", str(exc))
    except (ValueError, TypeError):
        return held("REVIEW_EVIDENCE_INVALID", "VALID_REVIEW_EVIDENCE")
    return {"actionable": decision["decision"] == ACTIONABLE,
            "decision": decision["decision"],
            "reentry_trigger": decision["reentry_trigger"]}
