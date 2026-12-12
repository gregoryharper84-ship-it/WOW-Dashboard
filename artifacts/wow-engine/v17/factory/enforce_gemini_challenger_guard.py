"""
WOW V17 Pipe 2 Guard: Deterministic Input Sanitizer, Repair-PR Scope Validator,
Committed Branch-Diff Auditor, HTTP 402 Receipt Inspector, Write-Boundary
Enforcer, and Provenance Validator.

Destination in repo:
    artifacts/wow-engine/v17/factory/enforce_gemini_challenger_guard.py

GOVERNANCE INVARIANTS:
- custom_gpt_identity = WOW_BETTING_ENGINE
- runtime_generation = V17_ACTIVE
- terminal_authority = V17_TERMINAL_REDUCER
- can_execute = False
- DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS = True
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

ALLOWED_WRITE_PREFIX = "artifacts/wow-engine/v17/experiments/"
ALLOWED_SPORTS = frozenset({
    "nfl", "nba", "nhl", "mlb", "wnba", "ncaaf", "ncaab",
    "soccer", "tennis", "golf", "mma", "boxing", "cricket",
})
ALLOWED_REPAIR_AUTHORS = frozenset({
    "wow-engineering",
    "wow-engineering[bot]",
    "app/wow-engineering",
})
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
MODEL_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
PR_NUMBER_RE = re.compile(r"^[1-9][0-9]{0,7}$")
REPAIR_BRANCH_RE = re.compile(r"^wow-v17/gemini-experiment-[a-z0-9][a-z0-9_-]{0,120}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

TRUST_ROOT_PREFIXES = (
    ".github/",
    ".agents/",
)
TRUST_ROOT_EXACT = frozenset({
    "CODEOWNERS",
    ".github/CODEOWNERS",
    "GEMINI.md",
})

HTTP_402_PATTERNS = (
    re.compile(r"\bhttp\s*402\b", re.IGNORECASE),
    re.compile(r"\bstatus(?:\s*code)?\s*[:=]\s*402\b", re.IGNORECASE),
    re.compile(r"\bpayment\s+required\b", re.IGNORECASE),
    re.compile(r"\bcredit(?:s)?\s+exhausted\b", re.IGNORECASE),
    re.compile(r"\bbilling\s+(?:required|disabled|not\s+enabled)\b", re.IGNORECASE),
)

QUOTA_PATTERNS = (
    re.compile(r"\bresource_exhausted\b", re.IGNORECASE),
    re.compile(r"\bstatus(?:\s*code)?\s*[:=]\s*429\b", re.IGNORECASE),
    re.compile(r"\bquota\s+exceeded\b", re.IGNORECASE),
)


class GuardViolation(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def sanitize_inputs(
    sport: str,
    market: str,
    repair_pr: str = "",
    model: str = "auto",
) -> Dict[str, str]:
    """Strictly validate workflow_dispatch inputs before shell/branch/prompt use."""
    s = sport.strip().lower()
    m = market.strip().lower()
    pr = repair_pr.strip()
    mdl = (model or "auto").strip()

    if pr:
        if not PR_NUMBER_RE.match(pr):
            raise GuardViolation("INVALID_REPAIR_PR", f"repair_pr must be positive integer, got {pr!r}")
    else:
        if s not in ALLOWED_SPORTS:
            raise GuardViolation(
                "INVALID_SPORT",
                f"sport {s!r} not in governed 13-sport allowlist: {sorted(ALLOWED_SPORTS)}",
            )
        if not SLUG_RE.match(m):
            raise GuardViolation(
                "INVALID_MARKET",
                f"market {m!r} must match {SLUG_RE.pattern}",
            )

    if mdl and not MODEL_NAME_RE.match(mdl):
        raise GuardViolation("INVALID_MODEL_NAME", f"model {mdl!r} contains disallowed characters")

    return {
        "sport": s,
        "market": m,
        "repair_pr": pr,
        "model": mdl or "auto",
        "experiment_slug": f"{s}_{m}" if (s and m) else "repair",
    }


def validate_repair_pr_target(
    *,
    branch: str,
    base_ref: str,
    state: str,
    is_cross_repo: bool,
    author_login: str,
) -> Dict[str, object]:
    """
    Fail closed unless `repair_pr` resolves to an open, same-repo, main-targeting
    PR on a governed `wow-v17/gemini-experiment-*` branch authored by wow-engineering.
    """
    br = branch.strip()
    base = base_ref.strip()
    st = state.strip().upper()
    author = author_login.strip().lower()

    if st != "OPEN":
        raise GuardViolation("REPAIR_PR_NOT_OPEN", f"repair_pr state must be OPEN, got {st!r}")
    if base != "main":
        raise GuardViolation("REPAIR_PR_INVALID_BASE", f"repair_pr base must be 'main', got {base!r}")
    if is_cross_repo:
        raise GuardViolation("REPAIR_PR_CROSS_REPO_FORBIDDEN", "repair_pr must not originate from a fork")
    if not REPAIR_BRANCH_RE.match(br):
        raise GuardViolation(
            "REPAIR_PR_BRANCH_NOT_GOVERNED_GEMINI_EXPERIMENT",
            f"repair_pr head branch {br!r} does not match {REPAIR_BRANCH_RE.pattern}",
        )
    if author not in ALLOWED_REPAIR_AUTHORS:
        raise GuardViolation(
            "REPAIR_PR_AUTHOR_NOT_ENGINEERING_APP",
            f"repair_pr author {author_login!r} not in {sorted(ALLOWED_REPAIR_AUTHORS)}",
        )

    return {
        "status": "REPAIR_PR_VERIFIED",
        "branch": br,
        "base_ref": base,
        "author": author,
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
    }


def inspect_gemini_receipt(
    receipt_path: Path,
    stderr_path: Optional[Path] = None,
    exit_code: int = 0,
) -> Dict[str, object]:
    """
    Fail closed on HTTP 402 / billing / quota faults or malformed headless receipts.
    Never triggers retries; returns structured telemetry for GitHub step summaries.
    """
    raw_out = receipt_path.read_text(encoding="utf-8", errors="replace") if receipt_path.exists() else ""
    raw_err = stderr_path.read_text(encoding="utf-8", errors="replace") if (stderr_path and stderr_path.exists()) else ""
    combined = f"{raw_out}\n{raw_err}"

    for pat in HTTP_402_PATTERNS:
        if pat.search(combined):
            raise GuardViolation(
                "GEMINI_PROVIDER_HTTP_402_BLOCKED",
                "Detected HTTP 402 / billing / credit exhaustion in Gemini CLI output; halting fail-closed without retry.",
            )

    for pat in QUOTA_PATTERNS:
        if pat.search(combined):
            raise GuardViolation(
                "GEMINI_PROVIDER_QUOTA_BLOCKED",
                "Detected HTTP 429 / RESOURCE_EXHAUSTED quota fault in Gemini CLI output; halting fail-closed.",
            )

    if exit_code != 0:
        raise GuardViolation(
            "GEMINI_CLI_EXECUTION_FAILED",
            f"Gemini CLI exited with non-zero code {exit_code}.",
        )

    parsed: Optional[dict] = None
    stripped = raw_out.strip()
    if stripped:
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                parsed = obj
        except json.JSONDecodeError:
            start = stripped.find("{")
            end = stripped.rfind("}")
            if start != -1 and end > start:
                try:
                    obj = json.loads(stripped[start : end + 1])
                    if isinstance(obj, dict):
                        parsed = obj
                except json.JSONDecodeError:
                    parsed = None

    if parsed is None:
        raise GuardViolation(
            "GEMINI_RECEIPT_MALFORMED_JSON",
            "Headless Gemini CLI output did not contain a valid JSON receipt object.",
        )

    if parsed.get("error"):
        err_text = json.dumps(parsed["error"])
        for pat in HTTP_402_PATTERNS:
            if pat.search(err_text):
                raise GuardViolation("GEMINI_PROVIDER_HTTP_402_BLOCKED", err_text)
        raise GuardViolation("GEMINI_CLI_REPORTED_ERROR", err_text)

    return {
        "status": "RECEIPT_OK",
        "has_response": bool(parsed.get("response")),
        "has_stats": isinstance(parsed.get("stats"), dict),
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
    }


def _normalize_rel_path(path_str: str) -> str:
    """Normalize a git-reported relative path without silently stripping traversal."""
    p = path_str.strip().replace("\\", "/")
    if p.startswith('"') and p.endswith('"'):
        p = p[1:-1]
    return p


def is_path_within_experiments(rel_path: str, repo_root: Path) -> Tuple[bool, str]:
    """
    Validate that rel_path:
      1. Is strictly relative with no '..' segments or leading '/'
      2. Does not touch any trust root (.github/, .agents/, CODEOWNERS, GEMINI.md)
      3. Starts with artifacts/wow-engine/v17/experiments/
      4. If present on disk, is NOT a symlink escaping the allowed root
    """
    norm_p = _normalize_rel_path(rel_path)
    if not norm_p:
        return False, "EMPTY_PATH"
    if norm_p.startswith("/") or norm_p.startswith("./"):
        return False, f"NON_CANONICAL_PATH({norm_p})"
    segments = norm_p.split("/")
    if ".." in segments or "." in segments:
        return False, f"PATH_TRAVERSAL_REJECTED({norm_p})"
    if norm_p in TRUST_ROOT_EXACT or any(norm_p.startswith(pref) for pref in TRUST_ROOT_PREFIXES):
        return False, f"TRUST_ROOT_TOUCH_FORBIDDEN({norm_p})"
    if not norm_p.startswith(ALLOWED_WRITE_PREFIX):
        return False, f"OUTSIDE_EXPERIMENTS_SANDBOX({norm_p})"

    allowed_root_resolved = (repo_root / ALLOWED_WRITE_PREFIX).resolve()
    candidate = repo_root / norm_p
    if candidate.is_symlink():
        target_resolved = candidate.resolve()
        try:
            target_resolved.relative_to(allowed_root_resolved)
        except ValueError:
            return False, f"SYMLINK_ESCAPE_REJECTED({norm_p}->{target_resolved})"
        return False, f"SYMLINK_FORBIDDEN_IN_EXPERIMENTS({norm_p})"

    if candidate.exists():
        resolved = candidate.resolve()
        try:
            resolved.relative_to(allowed_root_resolved)
        except ValueError:
            return False, f"RESOLVED_PATH_ESCAPE({norm_p}->{resolved})"

    return True, "OK"


def parse_git_status_porcelain_z(raw_bytes: bytes) -> List[str]:
    """
    Parse `git status --porcelain=v1 -z --untracked-files=all` reliably,
    handling renames/copies (which emit both destination and source paths).
    """
    if not raw_bytes:
        return []
    tokens = raw_bytes.decode("utf-8", errors="strict").split("\0")
    paths: List[str] = []
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        if not entry:
            i += 1
            continue
        status = entry[:2]
        path_a = entry[3:]
        paths.append(path_a)
        if status[0] in ("R", "C") or status[1] in ("R", "C"):
            if i + 1 < len(tokens) and tokens[i + 1]:
                paths.append(tokens[i + 1])
                i += 1
        i += 1
    return paths


def parse_git_diff_name_status_z(raw_bytes: bytes) -> List[str]:
    """
    Parse `git diff --name-status -z <base>...HEAD`, returning every touched path
    (including both old and new paths on renames/copies).
    """
    if not raw_bytes:
        return []
    tokens = [t for t in raw_bytes.decode("utf-8", errors="strict").split("\0") if t != ""]
    paths: List[str] = []
    i = 0
    while i < len(tokens):
        status = tokens[i]
        if status.startswith(("R", "C")):
            if i + 2 < len(tokens):
                paths.append(tokens[i + 1])
                paths.append(tokens[i + 2])
                i += 3
                continue
        if i + 1 < len(tokens):
            paths.append(tokens[i + 1])
            i += 2
        else:
            i += 1
    return paths


def get_committed_branch_diff_paths(repo_root: Path, base_ref: str) -> List[str]:
    """Return every committed path changed between trusted `base_ref` and `HEAD`."""
    proc = subprocess.run(
        ["git", "diff", "--name-status", "-z", f"{base_ref}...HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        check=True,
    )
    return parse_git_diff_name_status_z(proc.stdout)


def verify_committed_branch_diff(
    repo_root: Path,
    base_ref: str,
    committed_paths: Optional[Sequence[str]] = None,
) -> Dict[str, object]:
    """
    P1 Security Gate for repair mode:
    Inspects ALL committed changes on the branch relative to trusted `base_ref`
    BEFORE any branch code, Gemini CLI, or pytest runs, rejecting any branch
    that touches files outside `artifacts/wow-engine/v17/experiments/`.
    """
    paths = list(committed_paths) if committed_paths is not None else get_committed_branch_diff_paths(repo_root, base_ref)
    violations: List[str] = []
    for rel in paths:
        ok, reason = is_path_within_experiments(rel, repo_root=repo_root)
        if not ok:
            violations.append(reason)

    if violations:
        raise GuardViolation(
            "BRANCH_DIFF_BOUNDARY_VIOLATION",
            f"Committed branch changes relative to {base_ref} violate experiments-only boundary: "
            + "; ".join(violations),
        )

    return {
        "status": "BRANCH_DIFF_VERIFIED",
        "base_ref": base_ref,
        "committed_path_count": len(paths),
        "committed_paths": paths,
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
    }


def validate_provenance_manifest(manifest_path: Path) -> Dict[str, object]:
    """Validate mandatory WOW V17 invariants on any emitted provenance_manifest.json."""
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise GuardViolation("PROVENANCE_MANIFEST_INVALID_JSON", f"{manifest_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise GuardViolation("PROVENANCE_MANIFEST_NOT_OBJECT", str(manifest_path))

    if data.get("can_execute") is not False:
        raise GuardViolation(
            "INVARIANT_CAN_EXECUTE_VIOLATION",
            f"{manifest_path}: can_execute must be boolean false, got {data.get('can_execute')!r}",
        )
    if data.get("production_change", False) is not False:
        raise GuardViolation(
            "INVARIANT_PRODUCTION_CHANGE_VIOLATION",
            f"{manifest_path}: production_change must be boolean false",
        )
    if data.get("terminal_authority") != "V17_TERMINAL_REDUCER":
        raise GuardViolation(
            "INVARIANT_TERMINAL_AUTHORITY_VIOLATION",
            f"{manifest_path}: terminal_authority must be 'V17_TERMINAL_REDUCER', got {data.get('terminal_authority')!r}",
        )

    for key, val in data.items():
        if key.endswith("_sha256") and val is not None:
            if not isinstance(val, str) or not HEX64_RE.match(val):
                raise GuardViolation(
                    "INVALID_SHA256_DIGEST",
                    f"{manifest_path}: field {key!r} must be 64-char lowercase hex, got {val!r}",
                )

    return {"manifest": str(manifest_path), "verified": True}


def resolve_experiment_slug_dir(rel_path: str, repo_root: Path) -> Optional[Path]:
    """
    Strip ALLOWED_WRITE_PREFIX ('artifacts/wow-engine/v17/experiments/') before
    extracting the experiment slug subdirectory so manifest lookup always targets
    `<repo_root>/artifacts/wow-engine/v17/experiments/<slug>` (never `.../experiments/artifacts`).
    Returns None for files placed directly at the experiments root (no slug subdir).
    """
    norm_p = _normalize_rel_path(rel_path)
    if not norm_p.startswith(ALLOWED_WRITE_PREFIX):
        return None
    rel_under_experiments = norm_p.removeprefix(ALLOWED_WRITE_PREFIX)
    sub_parts = [seg for seg in rel_under_experiments.split("/") if seg]
    if len(sub_parts) < 2:
        return None
    experiment_slug = sub_parts[0]
    return repo_root / ALLOWED_WRITE_PREFIX / experiment_slug


def verify_workspace(
    repo_root: Path,
    changed_paths: Optional[Sequence[str]] = None,
    base_ref: Optional[str] = None,
    committed_paths: Optional[Sequence[str]] = None,
    require_manifest: bool = True,
) -> Dict[str, object]:
    """
    Verify BOTH:
      1. Uncommitted working tree changes (`git status --porcelain=v1 -z`)
      2. Complete committed branch diff relative to trusted `base_ref` (when supplied)
    Enforces:
      - At least one file changed under artifacts/wow-engine/v17/experiments/
      - Zero committed OR uncommitted modifications outside experiments/
      - Zero symlinks or trust-root touches
      - Every touched experiment directory contains a valid, non-deleted provenance_manifest.json.
    """
    if changed_paths is None:
        proc = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=str(repo_root),
            capture_output=True,
            check=True,
        )
        worktree_paths = parse_git_status_porcelain_z(proc.stdout)
    else:
        worktree_paths = list(changed_paths)

    if committed_paths is not None:
        branch_paths = list(committed_paths)
    elif base_ref:
        branch_paths = get_committed_branch_diff_paths(repo_root, base_ref)
    else:
        branch_paths = []

    if not worktree_paths:
        raise GuardViolation(
            "EXPERIMENT_NO_CHANGES_PRODUCED",
            "Gemini produced no file changes under artifacts/wow-engine/v17/experiments/.",
        )

    all_paths = list(dict.fromkeys([*branch_paths, *worktree_paths]))

    violations: List[str] = []
    manifest_paths_to_check: Dict[str, Path] = {}
    touched_exp_dirs: set[Path] = set()

    for rel in all_paths:
        ok, reason = is_path_within_experiments(rel, repo_root=repo_root)
        if not ok:
            violations.append(reason)
            continue
        norm_p = _normalize_rel_path(rel)
        exp_slug_dir = resolve_experiment_slug_dir(norm_p, repo_root=repo_root)
        if exp_slug_dir is not None:
            touched_exp_dirs.add(exp_slug_dir)
        full = repo_root / norm_p
        if full.name == "provenance_manifest.json":
            if not full.exists():
                violations.append(f"PROVENANCE_MANIFEST_DELETED({norm_p})")
            else:
                manifest_paths_to_check[str(full.resolve())] = full

    if violations:
        raise GuardViolation(
            "WRITE_BOUNDARY_VIOLATION",
            "Forbidden modifications detected: " + "; ".join(violations),
        )

    if require_manifest:
        for exp_dir in sorted(touched_exp_dirs):
            m_path = exp_dir / "provenance_manifest.json"
            if not m_path.exists() or m_path.is_symlink():
                raise GuardViolation(
                    "PROVENANCE_MANIFEST_MISSING",
                    f"Required provenance_manifest.json missing in touched experiment directory: {exp_dir}",
                )
            manifest_paths_to_check[str(m_path.resolve())] = m_path

        if not manifest_paths_to_check:
            raise GuardViolation(
                "PROVENANCE_MANIFEST_MISSING",
                "At least one valid provenance_manifest.json must exist under artifacts/wow-engine/v17/experiments/<slug>/.",
            )

    manifest_checks = [validate_provenance_manifest(mp) for mp in manifest_paths_to_check.values()]

    return {
        "status": "WORKSPACE_VERIFIED",
        "base_ref": base_ref or "",
        "committed_count": len(branch_paths),
        "changed_count": len(worktree_paths),
        "changed_paths": worktree_paths,
        "verified_manifests": manifest_checks,
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
    }


def _write_github_outputs(outputs: Dict[str, str], github_output_env: Optional[str]) -> None:
    if not github_output_env:
        return
    with open(github_output_env, "a", encoding="utf-8") as fh:
        for k, v in outputs.items():
            fh.write(f"{k}={v}\n")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="WOW V17 Gemini Challenger Guard (Pipe 2)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_san = sub.add_parser("sanitize-inputs")
    p_san.add_argument("--sport", default="")
    p_san.add_argument("--market", default="")
    p_san.add_argument("--repair-pr", default="")
    p_san.add_argument("--model", default="auto")

    p_rep = sub.add_parser("validate-repair-pr")
    p_rep.add_argument("--branch", required=True)
    p_rep.add_argument("--base-ref", required=True)
    p_rep.add_argument("--state", required=True)
    p_rep.add_argument("--is-cross-repo", required=True)
    p_rep.add_argument("--author", required=True)

    p_bd = sub.add_parser("verify-branch-diff")
    p_bd.add_argument("--repo-root", default=".")
    p_bd.add_argument("--base-ref", required=True)

    p_rec = sub.add_parser("inspect-receipt")
    p_rec.add_argument("--receipt", required=True)
    p_rec.add_argument("--stderr", default="")
    p_rec.add_argument("--exit-code", type=int, default=0)

    p_ws = sub.add_parser("verify-workspace")
    p_ws.add_argument("--repo-root", default=".")
    p_ws.add_argument("--base-ref", default="")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "sanitize-inputs":
            res = sanitize_inputs(
                sport=args.sport,
                market=args.market,
                repair_pr=args.repair_pr,
                model=args.model,
            )
            _write_github_outputs(res, os.environ.get("GITHUB_OUTPUT"))
            print(json.dumps(res, indent=2))
            return 0

        if args.cmd == "validate-repair-pr":
            cross = str(args.is_cross_repo).strip().lower() not in ("false", "0", "no")
            res = validate_repair_pr_target(
                branch=args.branch,
                base_ref=args.base_ref,
                state=args.state,
                is_cross_repo=cross,
                author_login=args.author,
            )
            print(json.dumps(res, indent=2))
            return 0

        if args.cmd == "verify-branch-diff":
            res = verify_committed_branch_diff(
                repo_root=Path(args.repo_root),
                base_ref=args.base_ref,
            )
            print(json.dumps(res, indent=2))
            return 0

        if args.cmd == "inspect-receipt":
            res = inspect_gemini_receipt(
                receipt_path=Path(args.receipt),
                stderr_path=Path(args.stderr) if args.stderr else None,
                exit_code=args.exit_code,
            )
            print(json.dumps(res, indent=2))
            return 0

        if args.cmd == "verify-workspace":
            res = verify_workspace(
                repo_root=Path(args.repo_root),
                base_ref=args.base_ref or None,
                require_manifest=True,
            )
            print(json.dumps(res, indent=2))
            return 0
    except GuardViolation as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
