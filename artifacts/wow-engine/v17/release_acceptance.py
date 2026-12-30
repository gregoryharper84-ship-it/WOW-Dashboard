"""Automatic ``PRODUCTION_VERIFIED`` for ordinary Class A and B repairs (#1021).

Owner decision, 2026-12-30: the release verifier may issue the status by itself
when all of these hold, on top of the required checks and the web and worker
deployment parity the workflow has already proven:

* the PR declares Class A or B, and neither the ordinary-lane diff guard nor the
  governance trust-root list contradicts that;
* the Independent QA App passed the exact PR head;
* the PR names one incident that is free to close;
* one commit message at that head names one production check for that incident,
  and the check printed its own passing receipt, on code containing the merge,
  after the merge was observed live. The PR description is never the proof,
  because it can be edited after the review and the merge.

Class C, trust-root, protected and sensitive changes keep waiting for the owner.
A green job is never proof by itself (#1152). This certifies an engineering
repair, never a model, a probability or a pick. can_execute=false.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from v17.agent_identity_policy import governance_trust_roots, trust_root_paths
from v17.engineering_24x7_selector import related_incidents
from v17.engineering_dispatch_queue import AUTOMATION_HOLD_LABELS
from v17.engineering_incident_verification import (
    MANIFEST, QA_APP_ID, REPO, VerificationError, _gh, _gh_log, _qa_pass, _time, judge_run)
from v17.lean_production_readback import ReadbackHold, validate_observer_run
from v17.ordinary_merge_guard import GuardInputError, evaluate, load_protected_patterns
from v17.release_worker_evidence import WorkerEvidenceHold, validate_receipt

__all__ = ["POLICY", "QA_APP_ID", "VerificationError", "decide", "main"]

POLICY = "OWNER_2026_12_30_AUTOMATIC_CLASS_A_B"
READY = "INDEPENDENT_ACCEPTANCE_PENDING"
ROOT = Path(__file__).resolve().parents[3]
PROTECTED = ROOT / ".github/morning-green-protected-paths.txt"
OBSERVER = "wow-v17-lean-production-readback.yml"
# The engineering program itself. No single repair finishes it.
NEVER_AUTOMATIC = frozenset({1021})
MAX_PAGES = 10
MAX_COMMITS = 250  # GitHub lists no more for one pull request.
MAX_OBSERVERS = 24
MAX_AGE = dt.timedelta(hours=24)
LIVE_EVENTS = frozenset({"push", "schedule", "workflow_dispatch", "workflow_run"})
# These report on the whole system or on this decision, so they prove no repair.
GENERIC_WORKFLOWS = frozenset({
    "wow-v17-nightly-engineering-scan.yml", OBSERVER,
    "wow-v17-release-production-verification-agent.yml",
    "wow-v17-terminal-closure-controller.yml",
})

_CLASS = re.compile(r"(?m)^WOW-Change-Class:[ \t]*(\S+)[ \t]*\r?$")
_INCIDENT = re.compile(r"(?m)^(?:Incident|Terminal-Issue):[ \t]*`?#?(\d+)`?[ \t]*\r?$")
_PROOF = re.compile(r"(?m)^Acceptance-Proof:[ \t]*(.*?)[ \t]*\r?$")
_WORKFLOW = re.compile(r"[a-z0-9][a-z0-9-]*\.yml")
# A typed success receipt, long enough not to match by accident.
_RECEIPT = re.compile(r"[A-Z][A-Z0-9_]{11,}")
_NOT_SUCCESS = re.compile(r"FAIL|HOLD|BLOCK|PENDING|UNAVAIL|UNVERIF|ERROR|MISSING|SKIP|DEFER")

NEXT_ACTION = {
    "OWNER_ACCEPTANCE_REQUIRED": "Resolve the listed reasons, or the owner accepts and closes",
    "ACCEPTANCE_EVIDENCE_PENDING": "Wait for the named production evidence",
    "ACCEPTANCE_PROOF_FAILED": "The named production check fails on the merged code; repair it",
}

Read = Callable[[str], Any]


def _pages(read: Read, path: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        batch = read(f"{path}&page={page}")
        rows += batch
        if len(batch) < 100:
            return rows
    raise VerificationError("GITHUB_PAGE_LIMIT")


def _proof(pr: dict[str, Any], incident: int | None, *, read: Read) -> tuple[dict[str, Any] | None, str]:
    """The proof fixed by the reviewed head SHA: its commit messages cannot change."""
    commits = _pages(read, f"repos/{REPO}/pulls/{pr['number']}/commits?per_page=100")
    if not commits or commits[-1]["sha"] != pr["head"]["sha"] or len(commits) >= MAX_COMMITS:
        return None, "COMMITS_NOT_BOUND_TO_HEAD"
    named = {line for row in commits for line in _PROOF.findall(row["commit"]["message"])}
    if len(named) != 1:
        return None, "ACCEPTANCE_PROOF_NOT_NAMED_ONCE"
    target, *parts = [part.strip() for part in named.pop().split("|")]
    if target != f"#{incident}":
        return None, "ACCEPTANCE_PROOF_FOR_ANOTHER_INCIDENT"
    if len(parts) == 3:
        parts.append("1")
    if (len(parts) != 4 or not _WORKFLOW.fullmatch(parts[0]) or parts[0] in GENERIC_WORKFLOWS
            or len(parts[1]) < 8 or not _RECEIPT.fullmatch(parts[2]) or _NOT_SUCCESS.search(parts[2])
            or not re.fullmatch(r"[1-9]|1\d|2[0-4]", parts[3])):
        return None, "ACCEPTANCE_PROOF_INVALID"
    return {"workflow": parts[0], "job": parts[1], "receipt": parts[2], "passes": int(parts[3])}, ""


def _scope_reasons(pr: dict[str, Any], *, read: Read, trust_roots: frozenset[str],
                   protected: list[str]) -> list[str]:
    reasons = []
    classes = _CLASS.findall(pr["body"] or "")
    if classes not in (["A"], ["B"]):
        reasons.append("CHANGE_CLASS_NOT_A_OR_B")
    files = _pages(read, f"repos/{REPO}/pulls/{pr['number']}/files?per_page=100")
    if len(files) != pr["changed_files"]:
        return [*reasons, "DIFF_INCOMPLETE"]
    head = pr["head"]["sha"]
    try:
        guard = evaluate(files=files, declared_class=classes[0] if classes else "",
                         protected_patterns=protected, expected_head=head, compared_head=head)
    except GuardInputError:
        return [*reasons, "DIFF_INCOMPLETE"]
    if trust_roots & set(guard["changed_paths"]):
        reasons.append("TRUST_ROOT_CHANGED")
    if any(not reason.startswith("DECLARED_CLASS_NOT_ORDINARY") for reason in guard["reasons"]):
        reasons.append("DIFF_NEEDS_OWNER")
    return reasons


def _incident_reasons(pr: dict[str, Any], *, read: Read,
                      manifest: dict[str, Any]) -> tuple[int | None, list[str]]:
    named = set(_INCIDENT.findall(pr["body"] or ""))
    if len(named) != 1:
        return None, ["INCIDENT_NOT_NAMED_ONCE"]
    number = named.pop()
    reasons = ["INCIDENT_NOT_ONE_REPAIR"] if int(number) in NEVER_AUTOMATIC else []
    labels = {str(row.get("name")).lower() for row in read(f"repos/{REPO}/issues/{number}")["labels"]}
    if labels & AUTOMATION_HOLD_LABELS:
        reasons.append("INCIDENT_ON_HOLD")
    for entry in manifest["restoration"] + manifest["acceleration"]:
        if str(entry["issue_number"]) == number and entry.get("work_type") in {"PROGRAM", "VERIFY"}:
            reasons.append("INCIDENT_NOT_ONE_REPAIR")
    # Another open repair means the incident is not finished.
    if any(int(number) in related_incidents(row)
           for row in _pages(read, f"repos/{REPO}/pulls?state=open&per_page=100")):
        reasons.append("OTHER_OPEN_REPAIR")
    return int(number), reasons


def _contains(sha: str, merge_sha: str, *, read: Read) -> bool:
    return read(f"repos/{REPO}/compare/{merge_sha}...{sha}")["status"] in {"identical", "ahead"}


def _live_since(pr: dict[str, Any], *, read: Read, read_log: Callable[[int], str]) -> dt.datetime | None:
    """When the read-only observer first saw the merged code live on both services."""
    rows = read(f"repos/{REPO}/actions/workflows/{OBSERVER}/runs"
                "?branch=main&status=completed&per_page=100")["workflow_runs"]
    merged = _time(pr["merged_at"])
    after = sorted((r for r in rows if _time(r["created_at"]) > merged), key=lambda r: r["id"])
    # Oldest first, but a long failed stretch must not hide the newest readbacks.
    half = MAX_OBSERVERS // 2
    for run in after if len(after) <= MAX_OBSERVERS else after[:half] + after[-half:]:
        sha = run["head_sha"]
        try:
            validate_observer_run(run, target_sha=sha, source_run_id=str(run["id"]))
        except ReadbackHold:
            continue
        for job in read(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]:
            for line in read_log(job["id"]).splitlines():
                start = line.find("{")
                if start < 0 or "WEB_WORKER_LIVE_SHA_AND_HEALTH_OBSERVED" not in line:
                    continue
                try:
                    validate_receipt(json.loads(line[start:]), run=run, main_sha=sha)
                except (ValueError, WorkerEvidenceHold):
                    continue
                if _contains(sha, pr["merge_commit_sha"], read=read):
                    return _time(run["updated_at"])
    return None


def _run_proof(proof: dict[str, Any], *, merge_sha: str, since: dt.datetime, read: Read,
               read_log: Callable[[int], str], now: dt.datetime) -> tuple[list[int], str]:
    rows = read(f"repos/{REPO}/actions/workflows/{proof['workflow']}/runs"
                "?branch=main&status=completed&per_page=60")["workflow_runs"]
    checks = [{"job": proof["job"], "proof": rf"(?<![A-Z0-9_]){proof['receipt']}(?![A-Z0-9_])"}]
    passes: list[int] = []
    for run in sorted(rows, key=lambda r: r["id"], reverse=True):
        created = _time(run["created_at"])
        if created <= since:
            break
        if (run.get("event") not in LIVE_EVENTS
                or (run.get("head_repository") or {}).get("full_name") != REPO):
            continue
        if not _contains(run["head_sha"], merge_sha, read=read):
            continue
        jobs = read(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100")
        if jobs["total_count"] != len(jobs["jobs"]):
            raise VerificationError("RUN_JOBS_INCOMPLETE")
        outcome = judge_run(jobs["jobs"], checks, read_log)
        if outcome is None:
            continue
        if not passes and now - created > MAX_AGE:
            break
        if outcome:
            return [run["id"]], "ACCEPTANCE_PROOF_FAILED"
        passes.append(run["id"])
        if len(passes) == proof["passes"]:
            return passes, ""
    return passes, "ACCEPTANCE_RUNS_INSUFFICIENT"


def decide(number: int, *, read: Read, read_log: Callable[[int], str], manifest: dict[str, Any],
           trust_roots: frozenset[str], protected: list[str], now: dt.datetime) -> dict[str, Any]:
    pr = read(f"repos/{REPO}/pulls/{number}")
    if not pr.get("merged_at") or not pr.get("merge_commit_sha"):
        raise VerificationError("PR_NOT_MERGED")
    result: dict[str, Any] = {"acceptance_policy": POLICY, "merge_sha": pr["merge_commit_sha"],
                              "qa_head_sha": pr["head"]["sha"], "can_execute": False}

    def pending(blocker: str, reasons: list[str], **extra: Any) -> dict[str, Any]:
        return {**result, **extra, "status": "PENDING", "blocker": blocker,
                "acceptance": "AUTOMATIC_ACCEPTANCE_NOT_MET", "acceptance_reasons": reasons,
                "next_action": NEXT_ACTION[blocker]}

    reasons = _scope_reasons(pr, read=read, trust_roots=trust_roots, protected=protected)
    # The controller closes only this incident, whatever the PR body says later.
    result["incident"], incident_reasons = _incident_reasons(pr, read=read, manifest=manifest)
    reasons += incident_reasons
    proof, invalid = _proof(pr, result["incident"], read=read)
    if proof is None:
        reasons.append(invalid)
    if reasons or proof is None:
        return pending("OWNER_ACCEPTANCE_REQUIRED", reasons)
    result["acceptance_proof"] = proof
    if not _qa_pass(read, pr["head"]["sha"]):
        return pending("ACCEPTANCE_EVIDENCE_PENDING", ["INDEPENDENT_QA_NOT_PASSED"])
    since = _live_since(pr, read=read, read_log=read_log)
    if since is None:
        return pending("ACCEPTANCE_EVIDENCE_PENDING", ["DEPLOYMENT_NOT_OBSERVED"])
    runs, problem = _run_proof(proof, merge_sha=pr["merge_commit_sha"], since=since, read=read, read_log=read_log, now=now)
    if problem:
        blocker = problem if problem in NEXT_ACTION else "ACCEPTANCE_EVIDENCE_PENDING"
        return pending(blocker, [problem], acceptance_runs=runs)
    return {**result, "status": "PRODUCTION_VERIFIED", "blocker": "", "next_action": "",
            "acceptance": "AUTOMATIC_ACCEPTANCE_MET", "acceptance_reasons": [],
            "acceptance_runs": runs}


def _decide_live(number: int) -> dict[str, Any]:
    return decide(number, read=_gh, read_log=_gh_log,
                  manifest=json.loads(MANIFEST.read_text(encoding="utf-8")),
                  trust_roots=frozenset(trust_root_paths(ROOT)) | frozenset(governance_trust_roots(ROOT)),
                  protected=load_protected_patterns(PROTECTED),
                  now=dt.datetime.now(dt.timezone.utc))


def main(argv: list[str] | None = None, *, run: Callable[[int], dict[str, Any]] = _decide_live) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--result", required=True, help="the deterministic deployment result")
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    result = json.loads(Path(args.result).read_text(encoding="utf-8"))
    if result.get("status") == "PENDING" and result.get("blocker") == READY:
        try:
            result = {**result, **run(args.pr)}
        except (VerificationError, KeyError, TypeError, ValueError, OSError,
                subprocess.SubprocessError) as exc:
            # Unread evidence decides nothing: the pending result stands.
            reason = str(exc) if isinstance(exc, VerificationError) else type(exc).__name__
            print(f"AUTOMATIC_ACCEPTANCE_UNREADABLE:{reason}", file=sys.stderr)
    Path(args.output).write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
