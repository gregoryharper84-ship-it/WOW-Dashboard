"""Read-only exact-head evidence for the 24x7 selector's RESUME_PR choice.

The native controller used to pick the lowest-numbered ready PR on every tick
and only then discover that nothing could be done with it, so one stale PR hid
every other one (#1021, observed on #3104). This module answers one question
per candidate: can this exact head advance now? Anything else is a typed hold.

It never reviews, dispatches, merges, updates a branch or grants authority.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
from pathlib import Path
import re
import subprocess

try:
    from .agent_identity_policy import governance_trust_roots, is_trust_root
    from .engineering_delivery_pipeline import QA_CHECK, reduce_pr
except ImportError:  # executed as a script
    from agent_identity_policy import governance_trust_roots, is_trust_root  # type: ignore
    from engineering_delivery_pipeline import QA_CHECK, reduce_pr  # type: ignore

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
SHA = re.compile(r"[0-9a-f]{40}\Z")
ACTIONABLE = "REVIEW_STAGE_ACCEPTED"
REPO_ROOT = Path(__file__).resolve().parents[3]
PROTECTED_PATHS = REPO_ROOT / ".github/morning-green-protected-paths.txt"
GITHUB_FILE_LIMIT = 3000  # GitHub lists no more files than this for one PR.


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


def semantic_review_required(paths: list[str]) -> bool:
    """Trust roots and protected (security, model, certification) paths need it."""
    guards = frozenset(governance_trust_roots(REPO_ROOT))
    patterns = [line.strip() for line in PROTECTED_PATHS.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith("#")]
    if not guards or not patterns or not paths or len(paths) >= GITHUB_FILE_LIMIT:
        return True
    return any(is_trust_root(path, guards)
               or any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)
               for path in paths)


def pr_semantic_review_required(number: int, *, runner=subprocess.run) -> bool:
    text = _api(f"/repos/{REPO}/pulls/{number}/files?per_page=100",
                ".[] | .filename, (.previous_filename // empty) | @json",
                runner=runner, paginate=True)
    try:
        paths = [json.loads(line) for line in text.splitlines() if line.strip()]
    except ValueError as exc:
        raise EvidenceUnreadable("PR_FILES_INVALID") from exc
    return semantic_review_required(paths)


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
        required = None
        if not any(row.get("name") == QA_CHECK for row in checks):
            required = pr_semantic_review_required(pr["number"], runner=runner)
        decision = reduce_pr(pr, checks, head, semantic_required=required)
    except EvidenceUnreadable as exc:
        return held("RESUME_EVIDENCE_UNREADABLE", str(exc))
    except (ValueError, TypeError):
        return held("REVIEW_EVIDENCE_INVALID", "VALID_REVIEW_EVIDENCE")
    return {"actionable": decision["decision"] == ACTIONABLE,
            "decision": decision["decision"],
            "reentry_trigger": decision["reentry_trigger"]}


def main() -> int:
    """Print whether one PR needs the semantic review, for the resume job."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--pr", type=int, required=True)
    args = parser.parse_args()
    print("true" if pr_semantic_review_required(args.pr) else "false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
