#!/usr/bin/env python3
"""Refresh behind-main class A/B branches that have five green exact-head checks.

This is branch synchronization only. It dispatches the existing keep-current
workflow with both pr_number and expected_head_sha; keep-current independently
re-verifies identity, behind state, all five exact-head protected checks, and
then updates with the engineering App token. It never merges or enables
auto-merge. Morning-Green and opted-in ordinary PRs are handled by their own
lanes and are excluded here. can_execute=false.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from typing import Any, Callable, Mapping

KEEP_CURRENT_WORKFLOW = "wow-v17-engineering-pr-keep-current.yml"
FIVE_CHECKS = {
    "WOW required-three regression": 15368,
    "WOW governed probability backend": 15368,
    "WOW additional required regression": 15368,
    "WOW Independent QA exact-head": 5245832,
    "WOW Release Authority exact-head": 5245853,
}
ORDINARY_OPT_IN = "WOW-Ordinary-Auto-Merge: true"
MORNING_GREEN_MARKER = "Morning-Green-Autonomous: true"
CHANGE_CLASS_RE = re.compile(r"(?m)^WOW-Change-Class[ \t]*:[ \t]*([AB])[ \t]*$")
SHA_RE = re.compile(r"[0-9a-f]{40}")
MAX_CANDIDATES = 5
CAN_EXECUTE = False


def _repo_full_name(pr: Mapping[str, Any]) -> str | None:
    head = pr.get("head")
    if not isinstance(head, Mapping):
        return None
    repo = head.get("repo")
    if not isinstance(repo, Mapping):
        return None
    name = repo.get("full_name")
    return name if isinstance(name, str) else None


def is_candidate(pr: Any, *, repository: str) -> bool:
    if not isinstance(pr, Mapping) or pr.get("draft") is not False:
        return False
    number = pr.get("number")
    if type(number) is not int or number <= 0:
        return False
    if _repo_full_name(pr) != repository:
        return False
    body = str(pr.get("body") or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = body.split("\n")
    if ORDINARY_OPT_IN in lines or MORNING_GREEN_MARKER in body:
        return False
    return bool(CHANGE_CLASS_RE.search(body))


def checks_green(payload: Any, *, sha: str) -> bool:
    if not isinstance(payload, Mapping) or not SHA_RE.fullmatch(sha):
        return False
    runs = payload.get("check_runs")
    if not isinstance(runs, list):
        return False
    total = payload.get("total_count")
    if type(total) is int and total > len(runs):
        return False
    latest: dict[str, Mapping[str, Any]] = {}
    for run in runs:
        if not isinstance(run, Mapping):
            continue
        name = run.get("name")
        if name not in FIVE_CHECKS or run.get("head_sha") != sha:
            continue
        current = latest.get(name)
        if current is None or int(run.get("id") or 0) >= int(current.get("id") or 0):
            latest[name] = run
    for name, app_id in FIVE_CHECKS.items():
        run = latest.get(name)
        if run is None:
            return False
        app = run.get("app")
        if not isinstance(app, Mapping) or app.get("id") != app_id:
            return False
        if run.get("status") != "completed" or run.get("conclusion") != "success":
            return False
    return True


def _gh(args: list[str], *, token: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["GH_TOKEN"] = token
    result = subprocess.run(
        ["gh", *args], env=env, text=True, capture_output=True, timeout=30
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"GH_COMMAND_FAILED:{args[0]}")
    return result


def read_open_prs(repository: str, token: str) -> list[dict[str, Any]]:
    result = _gh(
        [
            "api",
            "--paginate",
            f"/repos/{repository}/pulls?state=open&base=main&per_page=100",
            "--jq",
            ".[] | @json",
        ],
        token=token,
        check=True,
    )
    prs: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        item = json.loads(line)
        if isinstance(item, dict):
            prs.append(item)
    return prs


def read_pr(repository: str, number: int, token: str) -> dict[str, Any]:
    result = _gh(["api", f"/repos/{repository}/pulls/{number}"], token=token, check=True)
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict):
        raise RuntimeError("PR_RESPONSE_INVALID")
    return payload


def read_checks(repository: str, sha: str, token: str) -> dict[str, Any]:
    result = _gh(
        [
            "api",
            f"/repos/{repository}/commits/{sha}/check-runs?per_page=100&filter=all",
        ],
        token=token,
        check=True,
    )
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict):
        raise RuntimeError("CHECKS_RESPONSE_INVALID")
    return payload


def dispatch_keep_current(
    repository: str, number: int, head_sha: str, token: str
) -> bool:
    result = _gh(
        [
            "workflow",
            "run",
            KEEP_CURRENT_WORKFLOW,
            "--repo",
            repository,
            "--ref",
            "main",
            "-f",
            f"pr_number={number}",
            "-f",
            f"expected_head_sha={head_sha}",
        ],
        token=token,
    )
    return result.returncode == 0


def refresh_green_branches(
    *,
    repository: str,
    list_prs: Callable[[], Any],
    get_pr: Callable[[int], Any],
    get_checks: Callable[[str], Any],
    dispatch: Callable[[int, str], Any],
    emit: Callable[[str], None],
    sleep: Callable[[float], None] = time.sleep,
    max_candidates: int = MAX_CANDIDATES,
) -> None:
    prs = list_prs()
    candidates = [
        pr for pr in (prs if isinstance(prs, list) else [])
        if is_candidate(pr, repository=repository)
    ]
    candidates.sort(key=lambda pr: (str(pr.get("created_at") or ""), int(pr["number"])))
    for pr in candidates[:max_candidates]:
        number = int(pr["number"])
        try:
            detail = get_pr(number)
        except Exception:
            emit(f"GREEN_BRANCH_REFRESH_READ_FAILED:#{number}")
            continue
        if not isinstance(detail, Mapping):
            emit(f"GREEN_BRANCH_REFRESH_READ_FAILED:#{number}")
            continue
        state = str(detail.get("mergeable_state") or "unknown")
        tries = 1
        while state == "unknown" and tries < 4:
            sleep(3)
            try:
                detail = get_pr(number)
            except Exception:
                detail = {}
            state = str(detail.get("mergeable_state") or "unknown") if isinstance(detail, Mapping) else "unknown"
            tries += 1
        if state != "behind":
            continue
        if (
            detail.get("state") != "open"
            or detail.get("draft") is not False
            or detail.get("auto_merge") is not None
        ):
            continue
        head = detail.get("head")
        sha = str(head.get("sha") or "") if isinstance(head, Mapping) else ""
        if not SHA_RE.fullmatch(sha):
            continue
        try:
            green = checks_green(get_checks(sha), sha=sha)
        except Exception:
            green = False
        if not green:
            emit(f"GREEN_BRANCH_REFRESH_WAIT_CHECKS:#{number}:{sha}")
            continue
        try:
            ok = bool(dispatch(number, sha))
        except Exception:
            ok = False
        outcome = "DELEGATED" if ok else "DISPATCH_FAILED"
        emit(f"GREEN_BRANCH_REFRESH_{outcome}:#{number}:{sha}")


def main() -> int:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" not in repository:
        print("GREEN_BRANCH_REFRESH_REPOSITORY_MISSING")
        return 0
    read_token = os.environ.get("READ_TOKEN") or os.environ.get("GH_TOKEN") or ""
    dispatch_token = os.environ.get("GH_TOKEN") or ""
    if not read_token or not dispatch_token:
        print("GREEN_BRANCH_REFRESH_TOKEN_MISSING")
        return 0
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "")

    def emit(line: str) -> None:
        print(line, flush=True)
        if summary_path:
            try:
                with open(summary_path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError:
                pass

    try:
        refresh_green_branches(
            repository=repository,
            list_prs=lambda: read_open_prs(repository, read_token),
            get_pr=lambda number: read_pr(repository, number, read_token),
            get_checks=lambda sha: read_checks(repository, sha, read_token),
            dispatch=lambda number, sha: dispatch_keep_current(
                repository, number, sha, dispatch_token
            ),
            emit=emit,
        )
    except Exception as exc:  # noqa: BLE001 - non-failing branch sync helper
        emit(f"GREEN_BRANCH_REFRESH_ERROR:{type(exc).__name__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
