"""Resolve the one existing source PR an AMRT incident may be repaired on.

The protected worker already knows how to bind a repair target: its
``Validate bound repair target`` step takes ``repair_pr``, ``repair_head_sha``
and ``target_incident`` and refuses anything that is closed, draft, not based on
``main``, not authored by the Engineering App, head-SHA-drifting, or missing the
``Incident: #N`` body marker. That gate stays the only authority for binding.

What was missing is the decision *before* it: which PR, if any, an AMRT incident
should be handed to. This module makes that decision executable without adding a
writer:

* It selects a target only when the candidate would pass the worker's own
  binding gate *and* the worker's repair-diff policy (bounded file count, no
  governance trust root, no ``scripts/``).
* Exactly one eligible candidate means ``SELECTED``. The worker then binds it
  and edits that branch, so no duplicate PR is opened.
* More than one means ``AMBIGUOUS``: the owner must choose. Nothing is bound.
* Zero eligible candidates while PRs still reference the incident means
  ``NONE``. The caller must hold rather than open a second PR for the same
  incident.

A candidate that only *looks* adoptable is worse than no candidate: binding a
trust-root PR would fail the worker's own diff guard after the branch was
checked out, and binding an owner-authored PR would fail the App-author gate.
Both are reported as typed refusals instead.

The same module also owns the shared ``statusCheckRollup`` evidence rule. A
worker re-reads the exact bound PR head before resume and refuses it unless a
current failed check or failed status still exists (``verify-evidence``).

Read-only: this module performs no GitHub write, no merge, no dispatch and sets
``can_execute=false``.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

try:  # Package import inside the engine.
    from v17.agent_identity_policy import governance_trust_roots, is_trust_root
    from v17.engineering_incident_identity import exact_incident_id
except ImportError:  # pragma: no cover - worker runs with the v17 dir on sys.path
    from agent_identity_policy import governance_trust_roots, is_trust_root  # type: ignore
    from engineering_incident_identity import exact_incident_id  # type: ignore

# This file lives at <repo>/artifacts/wow-engine/v17/. Never derive the trust-root
# policy from the working directory: a cycle started inside artifacts/wow-engine
# would silently resolve an empty guard list.
REPO_ROOT = Path(__file__).resolve().parents[3]
BINDABLE_AUTHOR = "wow-engineering[bot]"
MAX_REPAIR_FILES = 100
MAX_INVENTORY_PAGES = 10
PAGE_SIZE = 100

# Mirrors the worker's repair-diff policy. A PR whose *existing* diff touches any
# of these is not repairable by the worker even if every other gate would pass.
BLOCKED_PREFIXES = (
    ".github/", ".agents/", ".codex/", ".git/", ".wow-repair-target/",
    "artifacts/wow-engine/v17/.agent-handoff/", "scripts/",
)
BLOCKED_EXACT = frozenset({
    ".gitmodules", ".gitattributes", ".gitignore", "CODEOWNERS", "AGENTS.md",
})
BLOCKED_BASENAMES = frozenset({"CODEOWNERS", "AGENTS.md", ".gitattributes", ".gitmodules"})

SHA = re.compile(r"[0-9a-f]{40}")
BRANCH = re.compile(r"[A-Za-z0-9_./-]+")

SELECTED = "SELECTED"
NONE = "NONE"
AMBIGUOUS = "AMBIGUOUS"
NOT_AMRT_OWNED = "NOT_AMRT_OWNED"

FAILED_CHECK_CONCLUSIONS = frozenset({"failure"})
CHECK_CONCLUSIONS = frozenset({
    "action_required", "cancelled", "failure", "neutral", "skipped", "stale",
    "startup_failure", "success", "timed_out",
})
FAILED_STATUS_STATES = frozenset({"failure", "error"})
STATUS_STATES = frozenset({"error", "expected", "failure", "pending", "success"})
CHECK_STATUSES = frozenset({"completed", "in_progress", "queued"})
CHECK_TIMESTAMP_KEYS = ("completedAt", "startedAt", "createdAt")


# gh prints Go's zero time for a check that has not completed yet.
GO_ZERO_TIME = "0001-01-01T00:00:00Z"


def canonical_login(author: Any) -> str | None:
    """REST login for an author from REST or from ``gh --json author``.

    REST names the App ``wow-engineering[bot]``; gh prints the same author as
    ``{"is_bot": true, "login": "app/wow-engineering"}``. A user login cannot
    contain ``/``, so the prefix cannot be claimed by a person.
    """
    if not isinstance(author, Mapping) or not isinstance(author.get("login"), str):
        return None
    login = author["login"]
    if author.get("is_bot") is True and login.startswith("app/"):
        return login.removeprefix("app/") + "[bot]"
    return login


def _check_timestamp(value: Any) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).timestamp()


def repair_evidence(value: Any) -> dict[str, Any] | None:
    """Latest check state per name from ``gh pr list --json statusCheckRollup``.

    ``None`` means the rollup was absent or malformed and must fail closed.
    GitHub returns every check run, including superseded reruns, so the newest
    entry per workflow/name wins; a failed rerun that later passed is not repair
    evidence. Status contexts use the same latest-entry rule.
    """
    if not isinstance(value, list):
        return None
    grouped: dict[tuple[str, str, str], list[tuple[float | None, int, bool]]] = {}
    for index, row in enumerate(value):
        if not isinstance(row, dict):
            return None
        kind = row.get("__typename")
        if kind not in {"CheckRun", "StatusContext"}:
            return None
        stamp = None
        for key in CHECK_TIMESTAMP_KEYS:
            raw = row.get(key)
            if raw is None or raw == GO_ZERO_TIME:
                continue
            stamp = _check_timestamp(raw)
            if stamp is None:
                return None
            break
        if kind == "StatusContext":
            name = row.get("context")
            state = row.get("state")
            if not isinstance(name, str) or not name.strip() or not isinstance(state, str):
                return None
            state = state.strip().lower()
            if state not in STATUS_STATES:
                return None
            failed_here = state in FAILED_STATUS_STATES
            key = ("status", name.strip(), "")
        else:
            name = row.get("name")
            status = row.get("status")
            conclusion = row.get("conclusion")
            workflow = row.get("workflowName")
            if not isinstance(name, str) or not name.strip() or not isinstance(status, str):
                return None
            if workflow is not None and not isinstance(workflow, str):
                return None
            status = status.strip().lower()
            if status not in CHECK_STATUSES:
                return None
            if status == "completed":
                if not isinstance(conclusion, str):
                    return None
                conclusion = conclusion.strip().lower()
                if conclusion not in CHECK_CONCLUSIONS:
                    return None
                failed_here = conclusion in FAILED_CHECK_CONCLUSIONS
            else:
                if conclusion not in (None, ""):
                    return None
                failed_here = False
            key = ("check", name.strip(), workflow.strip() if isinstance(workflow, str) else "")
        grouped.setdefault(key, []).append((stamp, index, failed_here))
    latest: dict[tuple[str, str, str], tuple[float | None, int, bool]] = {}
    for key, rows in grouped.items():
        stamps = [stamp for stamp, _, _ in rows]
        if len(rows) > 1:
            # A newer queued rerun may have no completion time yet. Without a
            # usable timestamp on every duplicate, the latest row is unknown;
            # fail closed instead of letting an older failure win.
            if any(stamp is None for stamp in stamps) or stamps.count(max(stamps)) != 1:
                return None
        latest[key] = max(
            rows,
            key=lambda row: (
                row[0] if row[0] is not None else float("-inf"), row[1],
            ),
        )
    failed = sorted({
        name for (_, name, _), (_, _, is_failed) in latest.items() if is_failed
    })
    failed_ts = [
        stamp for stamp, _, is_failed in latest.values()
        if is_failed and stamp is not None
    ]
    return {
        "failed_checks": failed,
        "evidence_ts": max(failed_ts) if failed_ts else None,
    }


class RepairEvidenceError(RuntimeError):
    """Typed refusal for a repair head without verified failed-check evidence."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def verify_repair_evidence(payload: Any, *, pr_number: int, head_sha: str) -> dict[str, Any]:
    """Require failed-check evidence on the exact current head of one PR."""
    if not isinstance(head_sha, str) or not SHA.fullmatch(head_sha):
        raise RepairEvidenceError("REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED")
    if not isinstance(payload, dict) or type(payload.get("number")) is not int \
            or payload.get("number") != pr_number:
        raise RepairEvidenceError("REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED")
    head = payload.get("headRefOid")
    if not isinstance(head, str) or not SHA.fullmatch(head):
        raise RepairEvidenceError("REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED")
    if head != head_sha:
        raise RepairEvidenceError("REPAIR_TARGET_HEAD_MOVED")
    if "statusCheckRollup" not in payload:
        raise RepairEvidenceError("REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED")
    if (payload.get("state") != "OPEN"
            or payload.get("isDraft") is not False
            or payload.get("baseRefName") != "main"
            or canonical_login(payload.get("author")) != BINDABLE_AUTHOR):
        raise RepairEvidenceError("REPAIR_TARGET_STALE_OR_UNTRUSTED")
    evidence = repair_evidence(payload.get("statusCheckRollup"))
    if evidence is None:
        raise RepairEvidenceError("REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED")
    if not evidence["failed_checks"]:
        raise RepairEvidenceError("REPAIR_TARGET_NO_REPAIR_EVIDENCE")
    return evidence


def _gh_pr_view(repo: str, pr_number: int) -> Any:
    """Bounded read through the worker's own authenticated ``gh`` CLI."""
    try:
        proc = subprocess.run(
            ["gh", "pr", "view", str(pr_number), "--repo", repo,
             "--json",
             "number,headRefOid,statusCheckRollup,state,isDraft,baseRefName,author"],
            capture_output=True, text=True, timeout=60, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise RepairEvidenceError("REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED") from None
    if proc.returncode != 0:
        raise RepairEvidenceError("REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED")
    try:
        return json.loads(proc.stdout or "null")
    except json.JSONDecodeError:
        raise RepairEvidenceError("REPAIR_TARGET_REPAIR_EVIDENCE_UNVERIFIED") from None


@dataclass(frozen=True)
class RepairBinding:
    """One decision. ``reasons`` is empty only for ``SELECTED``/no-reference."""

    state: str
    pr_number: int | None = None
    head_sha: str | None = None
    branch: str | None = None
    referencing: int = 0
    reasons: tuple[str, ...] = ()

    def outputs(self) -> dict[str, str]:
        return {
            "repair_pr": "" if self.pr_number is None else str(self.pr_number),
            "repair_head_sha": self.head_sha or "",
        }

    def describe(self) -> str:
        head = "pr=%s" % ("none" if self.pr_number is None else self.pr_number)
        return "%s:%s:%s" % (self.state, head, ",".join(self.reasons) or "-")


def incident_marker(incident: int) -> re.Pattern[str]:
    """Same marker the worker requires, tolerant of backticks and ``#``."""
    if isinstance(incident, bool) or not isinstance(incident, int) or incident < 1:
        raise ValueError("INCIDENT_INVALID")
    return re.compile(
        r"(?im)(?:^|\s)Incident:\s*`?#?%d`?(?:\s|$)" % incident,
    )


def amrt_owned(manifest: Mapping[str, Any], incident: int) -> bool:
    """True only when the admitted manifest row marks this incident AMRT-owned."""
    for lane in ("restoration", "acceleration"):
        rows = manifest.get(lane)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            number = row.get("issue_number")
            if number == incident and row.get("amrt_owned") is True:
                return True
    return False


@lru_cache(maxsize=4)
def _guards(root: str) -> frozenset[str] | None:
    """Declared trust roots for ``root``, or ``None`` when they cannot be resolved.

    ``None`` is not the same as "no roots": callers must fail closed. Returning
    an empty set here is what let a subdirectory working directory silently
    disable the whole policy.
    """
    try:
        return frozenset(governance_trust_roots(Path(root)))
    except (ValueError, OSError):
        return None


def _blocked_path(path: str, guards: frozenset[str]) -> bool:
    if not path or path.startswith("/") or ".." in Path(path).parts:
        return True
    if path in BLOCKED_EXACT or Path(path).name in BLOCKED_BASENAMES:
        return True
    if path.startswith(BLOCKED_PREFIXES):
        return True
    # ``is_trust_root`` already covers exact membership in ``guards``.
    return is_trust_root(path, guards)


def pr_refusals(pr: Any, *, incident: int) -> tuple[str, ...]:
    """Every reason this PR may not be bound, ignoring its changed paths.

    Split out so an inventory can skip reading a PR's files when the PR is
    already ineligible for a reason that has nothing to do with its diff.
    """
    if not isinstance(pr, dict):
        return ("AMRT_REPAIR_CANDIDATE_INVALID",)
    number = pr.get("number")
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        return ("AMRT_REPAIR_CANDIDATE_INVALID",)

    reasons: list[str] = []
    if pr.get("state") != "open":
        reasons.append("PR_NOT_OPEN")
    if pr.get("draft") is not False:
        reasons.append("PR_DRAFT")
    base = pr.get("base")
    head = pr.get("head")
    if not isinstance(base, dict) or base.get("ref") != "main":
        reasons.append("PR_BASE_NOT_MAIN")
    if not isinstance(head, dict):
        reasons.append("PR_HEAD_INVALID")
        return tuple(reasons)
    if not isinstance(base, dict) or head.get("repo", {}).get("full_name") != base.get("repo", {}).get("full_name"):
        reasons.append("PR_FORK")
    user = pr.get("user")
    if not isinstance(user, dict) or user.get("login") != BINDABLE_AUTHOR:
        reasons.append("PR_NOT_ENGINEERING_APP")
    sha = head.get("sha")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        reasons.append("PR_HEAD_SHA_INVALID")
    branch = head.get("ref")
    if (
        not isinstance(branch, str)
        or not BRANCH.fullmatch(branch)
        or branch.startswith("-")
        or ".." in branch
        or branch == "main"
    ):
        reasons.append("PR_BRANCH_INVALID")
    if not incident_marker(incident).search(str(pr.get("body") or "")):
        reasons.append("INCIDENT_MARKER_MISSING")
    else:
        # The worker binds only a body with exactly one canonical Incident line.
        # Selecting anything else would spend an attempt on a certain refusal.
        try:
            exact = exact_incident_id(str(pr.get("body") or "")) == str(incident)
        except ValueError:
            exact = False
        if not exact:
            reasons.append("INCIDENT_MARKER_AMBIGUOUS")

    changed = pr.get("changed_files")
    if isinstance(changed, bool) or not isinstance(changed, int) or not 1 <= changed <= MAX_REPAIR_FILES:
        reasons.append("PR_SCOPE_UNBOUNDED")
    return tuple(reasons)


def file_refusals(files: Any, *, root: Path) -> tuple[str, ...]:
    """Every reason this PR's changed paths are outside the repair policy."""
    if not isinstance(files, list) or not files or len(files) > MAX_REPAIR_FILES:
        return ("PR_FILES_UNVERIFIED",)
    guards = _guards(str(root.resolve()))
    if guards is None:
        # An unresolvable policy is never "no protected paths".
        return ("PR_TRUST_ROOT_POLICY_UNAVAILABLE",)
    blocked = sorted(
        path for path in files
        if not isinstance(path, str) or _blocked_path(path, guards)
    )
    if not blocked:
        return ()
    # Trust-root and script paths are not repairable by this worker at all.
    return ("PR_PROTECTED_PATH:" + blocked[0],)


def repair_refusals(
    candidate: Mapping[str, Any], *, incident: int, root: Path,
) -> tuple[str, ...]:
    """Every reason this candidate may not be bound. Empty means eligible.

    One predicate, shared by the worker's resolver, the resident supervisor and
    the operating loop. The order mirrors the worker's own bind gate, so a log
    line names the first thing the worker would have refused.
    """
    if not isinstance(candidate, Mapping):
        return ("AMRT_REPAIR_CANDIDATE_INVALID",)
    reasons = pr_refusals(candidate.get("pr"), incident=incident)
    if "AMRT_REPAIR_CANDIDATE_INVALID" in reasons:
        return reasons
    return reasons + file_refusals(candidate.get("files"), root=root)


def bindable_numbers(
    incident: int,
    candidates: Sequence[Mapping[str, Any]],
    *,
    root: Path,
) -> tuple[int, ...]:
    """PR numbers that would pass the worker's bind gate, sorted."""
    return tuple(sorted({
        int(candidate["pr"]["number"])
        for candidate in candidates
        if isinstance(candidate, Mapping)
        and not repair_refusals(candidate, incident=incident, root=root)
    }))


def select_repair_target(
    incident: int,
    candidates: Sequence[Mapping[str, Any]],
    *,
    root: Path,
) -> RepairBinding:
    """Choose exactly one bindable PR, or a typed hold."""
    eligible: list[Mapping[str, Any]] = []
    refuses: list[str] = []
    referencing = 0
    for candidate in candidates:
        pr = candidate.get("pr") if isinstance(candidate, Mapping) else None
        if isinstance(pr, dict) and incident_marker(incident).search(str(pr.get("body") or "")):
            referencing += 1
        why = repair_refusals(candidate, incident=incident, root=root)
        if why:
            refuses.extend(why)
        else:
            eligible.append(candidate)

    if len(eligible) == 1:
        pr = eligible[0]["pr"]
        head = pr["head"]
        return RepairBinding(
            SELECTED, pr_number=pr["number"], head_sha=head["sha"],
            branch=head["ref"], referencing=referencing,
        )
    if len(eligible) > 1:
        numbers = ",".join(str(c["pr"]["number"]) for c in eligible)
        return RepairBinding(
            AMBIGUOUS, referencing=referencing,
            reasons=("AMRT_REPAIR_TARGET_AMBIGUOUS:" + numbers,),
        )
    # Preserve first-seen order while de-duplicating identical reason strings.
    unique = tuple(dict.fromkeys(refuses))
    return RepairBinding(NONE, referencing=referencing, reasons=unique)


def _gh_json(path: str) -> Any:
    """Bounded read through the worker's own authenticated ``gh`` CLI."""
    proc = subprocess.run(
        ["gh", "api", path], capture_output=True, text=True, timeout=60, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError("AMRT_GITHUB_READ_FAILED:" + path.split("?")[0])
    try:
        return json.loads(proc.stdout or "null")
    except json.JSONDecodeError:
        raise RuntimeError("AMRT_GITHUB_READ_MALFORMED:" + path.split("?")[0]) from None


def load_candidates(
    repo: str, incident: int, *, fetch: Callable[[str], Any] = _gh_json,
) -> list[dict[str, Any]]:
    """Open PRs that reference the incident, each with its changed paths."""
    marker = incident_marker(incident)
    seen: set[int] = set()
    candidates: list[dict[str, Any]] = []
    for page in range(1, MAX_INVENTORY_PAGES + 1):
        pulls = fetch(f"/repos/{repo}/pulls?state=open&per_page={PAGE_SIZE}&page={page}")
        if not isinstance(pulls, list) or len(pulls) > PAGE_SIZE:
            raise RuntimeError("AMRT_OPEN_PR_INVENTORY_INVALID")
        for pr in pulls:
            if not isinstance(pr, dict):
                raise RuntimeError("AMRT_OPEN_PR_INVENTORY_INVALID")
            number = pr.get("number")
            if isinstance(number, bool) or not isinstance(number, int) or number < 1:
                raise RuntimeError("AMRT_OPEN_PR_INVENTORY_INVALID")
            if number in seen:
                raise RuntimeError("AMRT_OPEN_PR_INVENTORY_INCOMPLETE")
            seen.add(number)
            # The endpoint already filters; re-check so a stale or cached row
            # can never enter a binding decision.
            if pr.get("state") != "open":
                continue
            if not marker.search(str(pr.get("body") or "")):
                continue
            # Read changed paths only when nothing else already refuses the PR;
            # a long-lived incident can carry many owner-authored candidates.
            files: list[Any] = []
            if not pr_refusals(pr, incident=incident):
                rows = fetch(
                    f"/repos/{repo}/pulls/{number}/files?per_page={PAGE_SIZE}&page=1"
                )
                if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
                    raise RuntimeError("AMRT_OPEN_PR_FILES_INVALID")
                files = [
                    row.get("filename") for row in rows if isinstance(row, dict)
                ]
            candidates.append({"pr": pr, "files": files})
        if len(pulls) < PAGE_SIZE:
            return candidates
        if page == MAX_INVENTORY_PAGES:
            raise RuntimeError("AMRT_OPEN_PR_INVENTORY_NOT_EXHAUSTIVE")
    raise RuntimeError("AMRT_OPEN_PR_INVENTORY_NOT_EXHAUSTIVE")


def resolve(
    *,
    repo: str,
    incident: int,
    manifest: Mapping[str, Any],
    root: Path,
    candidates: Sequence[Mapping[str, Any]] | None = None,
    fetch: Callable[[str], Any] = _gh_json,
) -> RepairBinding:
    if not amrt_owned(manifest, incident):
        return RepairBinding(NOT_AMRT_OWNED, referencing=0)
    if candidates is None:
        candidates = load_candidates(repo, incident, fetch=fetch)
    return select_repair_target(incident, candidates, root=root)


def _write_outputs(path: Path, outputs: Mapping[str, str]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        for key, value in outputs.items():
            handle.write(f"{key}={value}\n")


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["resolve", "verify-evidence"])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--incident", type=int)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument(
        "--manifest", type=Path,
        default=Path("artifacts/wow-engine/v17/engineering_dispatch_manifest.json"),
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--candidates", type=Path)
    parser.add_argument("--pr", type=int)
    parser.add_argument("--head-sha")
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "verify-evidence":
        if args.pr is None or args.pr < 1:
            print("::error::REPAIR_TARGET_EVIDENCE_INVALID", file=sys.stderr)
            return 1
        try:
            payload = _gh_pr_view(args.repo, args.pr)
            evidence = verify_repair_evidence(
                payload, pr_number=args.pr, head_sha=args.head_sha,
            )
        except RepairEvidenceError as exc:
            print(f"::error::{exc.code}", file=sys.stderr)
            return 1
        print("REPAIR_EVIDENCE_VERIFIED:" + ",".join(evidence["failed_checks"]))
        return 0
    if args.incident is None:
        print("::error::INCIDENT_REQUIRED", file=sys.stderr)
        return 2

    manifest = json.loads((args.root / args.manifest).read_text(encoding="utf-8"))
    candidates = None
    if args.candidates is not None:
        candidates = json.loads(args.candidates.read_text(encoding="utf-8"))

    binding = resolve(
        repo=args.repo, incident=args.incident, manifest=manifest,
        root=args.root, candidates=candidates,
    )
    print("AMRT_REPAIR_BINDING:" + binding.describe())
    if args.output is not None:
        _write_outputs(args.output, binding.outputs())

    if binding.state == SELECTED:
        return 0
    if binding.state == NOT_AMRT_OWNED:
        return 0
    if binding.state == NONE and binding.referencing == 0:
        # No existing PR references the incident: normal first-repair dispatch.
        return 0
    # A second PR for an incident that already has one is a duplicate writer.
    # Hold loudly instead; the supervisor does not dispatch this state either.
    print(
        "::error::AMRT_REPAIR_TARGET_HOLD:%s" % binding.describe(), file=sys.stderr,
    )
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
