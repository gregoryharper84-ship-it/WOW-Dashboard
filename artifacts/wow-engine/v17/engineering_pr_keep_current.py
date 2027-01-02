#!/usr/bin/env python3
"""Keep wow-engineering[bot] PRs current against protected main (#1550/#1663 item 2).

Legacy selectors use pure decision logic. The caller supplies the current list of open PRs
(as returned by `GET /repos/{repo}/pulls?state=open`) and this module decides which
ones need `PUT /pulls/{n}/update-branch`, using `expected_head_sha` so GitHub rejects
the call if the PR moved underneath it. The authorized sync-only lane can
refresh one exact-head same-repository PR regardless of classification, without
ordinary auto-merge opt-in. Never merges or grants release authority. can_execute=false.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any

ENGINEERING_BOT_LOGIN = "wow-engineering[bot]"
EXACT_REPLAY_REF_PREFIX = "wow-engineering/exact-replay-"
PR_UPDATE_CONFLICT = "PR_UPDATE_CONFLICT"
KEEP_CURRENT_DENIED_MARKER = "WOW_KEEP_CURRENT_DENIED"
_KEEP_CURRENT_DENIED = re.compile(
    rf"<!--\s*{KEEP_CURRENT_DENIED_MARKER}:"
    r"head_sha=([0-9a-f]{40}):code=([^>]+?)\s*-->"
)


def _author_login(pr: dict[str, Any]) -> str | None:
    user = pr.get("user") or {}
    return user.get("login")


def select_prs_to_update(
    prs: list[dict[str, Any]], *, bot_login: str = ENGINEERING_BOT_LOGIN
) -> list[dict[str, Any]]:
    """Return [{number, expected_head_sha}] for every eligible behind-main PR.

    Eligible means: open, non-draft, authored by `bot_login`, and
    `mergeable_state == "behind"`. Every other PR (including every PR from any other
    author, regardless of its mergeable_state) is left untouched.
    """
    plan: list[dict[str, Any]] = []
    for pr in prs:
        if pr.get("state") != "open":
            continue
        if pr.get("draft"):
            continue
        if _author_login(pr) != bot_login:
            continue
        if pr.get("mergeable_state") != "behind":
            continue
        head_sha = (pr.get("head") or {}).get("sha")
        number = pr.get("number")
        if not head_sha or number is None:
            continue
        plan.append({"number": number, "expected_head_sha": head_sha})
    return plan


ORDINARY_OPT_IN = "WOW-Ordinary-Auto-Merge: true"
MORNING_GREEN_MARKER = "Morning-Green-Autonomous: true"


def select_ordinary_pr(pr: dict[str, Any], *, repository: str) -> list[dict[str, Any]]:
    """Plan an App-token update for one opted-in ordinary PR (#2753 lane).

    The ordinary-lane sweep names a single PR. It is updated only when it is
    open, non-draft, from this repository, carries the exact opt-in line, is
    not a Morning-Green PR, and is ``behind``. A GITHUB_TOKEN update would start
    no QA/Release, so the sweep delegates the update here.
    """
    if pr.get("state") != "open" or pr.get("draft"):
        return []
    head = pr.get("head") or {}
    if ((head.get("repo") or {}).get("full_name")) != repository:
        return []
    lines = [line.rstrip("\r") for line in str(pr.get("body") or "").split("\n")]
    if ORDINARY_OPT_IN not in lines or any(MORNING_GREEN_MARKER in line for line in lines):
        return []
    if pr.get("mergeable_state") != "behind":
        return []
    if not head.get("sha") or pr.get("number") is None:
        return []
    return [{"number": pr["number"], "expected_head_sha": head["sha"]}]


def conflict_comment(pr_number: int) -> dict[str, Any]:
    body = (
        f"{PR_UPDATE_CONFLICT}: automatic branch-update skipped for PR #{pr_number} "
        "because GitHub reports a real merge conflict against protected main. "
        "Preserve this PR; do not close, supersede, or recreate it. A human or the "
        "recovery planner must resolve the conflict. can_execute=false."
    )
    return {"pr_number": pr_number, "finding": PR_UPDATE_CONFLICT, "body": body}


def classify_update_result(pr_number: int, *, status_code: int) -> dict[str, Any]:
    """Classify the HTTP status of `PUT /pulls/{n}/update-branch`.

    202 is GitHub's documented success response (update accepted, asynchronous).
    422/409 mean a real conflict: never retried here, routed to a typed comment instead.
    Anything else is an unresolved failure; the caller should not treat it as handled.
    """
    if status_code == 202:
        return {"pr_number": pr_number, "outcome": "UPDATED", "comment": None}
    if status_code in (409, 422):
        return {
            "pr_number": pr_number,
            "outcome": "CONFLICT",
            "comment": conflict_comment(pr_number),
        }
    return {"pr_number": pr_number, "outcome": "UNKNOWN_FAILURE", "comment": None}


# Targeted path only: a 202 is admission, never synchronization evidence.
# The legacy sweep/classifier is preserved for separate #1021 follow-through.
_SHA = re.compile(r"[0-9a-f]{40}")


def _target_identity(pr: dict, repository: str, number: int, *, allow_draft: bool = False) -> bool:
    return (
        pr.get("number") == number
        and pr.get("state") == "open"
        and isinstance(pr.get("draft"), bool)
        and (allow_draft or pr.get("draft") is False)
        and (pr.get("base") or {}).get("ref") == "main"
        and ((pr.get("base") or {}).get("repo") or {}).get("full_name") == repository
        and ((pr.get("head") or {}).get("repo") or {}).get("full_name") == repository
        and _SHA.fullmatch(str((pr.get("head") or {}).get("sha") or "")) is not None
    )


def select_targeted_app_pr(pr: dict, *, repository: str, number: int) -> list[dict]:
    if not _target_identity(pr, repository, number):
        return []
    if _author_login(pr) != ENGINEERING_BOT_LOGIN or pr.get("auto_merge") is not None:
        return []
    return select_prs_to_update([pr])


class TargetedSyncError(Exception):
    def __init__(self, code: str, stage: str, status: int | None = None):
        self.code, self.stage, self.status = code, stage, status
        super().__init__(f"{code}:{stage}:{status if status is not None else 'NA'}")


def _app_exact_replay_ref(ref: str | None) -> bool:
    return isinstance(ref, str) and ref.startswith(EXACT_REPLAY_REF_PREFIX)


def _is_denial_code(code: str) -> bool:
    return (code == "BRANCH_SYNC_HTTP_ERROR:update:403"
            or re.fullmatch(r"BRANCH_SYNC_HTTP_ERROR:merge_fallback:[1-5][0-9]{2}", code) is not None)


def _is_denial_error(error: TargetedSyncError) -> bool:
    if error.code != "BRANCH_SYNC_HTTP_ERROR":
        return False
    if error.stage == "update":
        return error.status == 403
    return (error.stage == "merge_fallback" and isinstance(error.status, int)
            and 100 <= error.status <= 599)


def keep_current_denial_comment(*, head_sha: str, error: TargetedSyncError) -> dict[str, Any]:
    """Hidden PR marker after a typed keep-current denial without a new head."""
    if not _is_denial_error(error):
        raise ValueError("not a typed keep-current denial")
    if _SHA.fullmatch(head_sha) is None:
        raise ValueError("invalid head_sha")
    action = "update-branch" if error.stage == "update" else "merge fallback"
    body = (
        f"<!-- {KEEP_CURRENT_DENIED_MARKER}:head_sha={head_sha}:"
        f"code={error.code}:{error.stage}:{error.status} -->"
        f"{KEEP_CURRENT_DENIED_MARKER}: automatic {action} denied for this exact head; "
        "no keep-current redispatch until the PR head changes. can_execute=false."
    )
    return {"head_sha": head_sha, "error": str(error), "body": body}


def redispatch_blocked_for_head(*, head_sha: str, comment_bodies: list[str]) -> bool:
    """True when a prior typed keep-current denial still applies to this head."""
    if _SHA.fullmatch(head_sha) is None:
        return False
    for body in comment_bodies:
        match = _KEEP_CURRENT_DENIED.search(body or "")
        if match and match.group(1) == head_sha and _is_denial_code(match.group(2)):
            return True
    return False


def sync_targeted_pr(request, *, repository: str, number: int, sleep=time.sleep,
                     attempts: int = 15, expected_head_sha: str | None = None) -> dict:
    """Mutate at most one requested branch, once; poll and prove current-main ancestry.

    request(method, path, body) returns (HTTP status, parsed JSON). No merge, auto-merge,
    sibling enumeration, or authorization override. A 409/422 is not itself conflict proof.
    expected_head_sha is only supplied by the protected-main authenticated sync-only lane;
    the caller must authenticate that authorization before minting the App token.
    In that lane prove the resulting merge binds the old head and current main.
    A draft PR is eligible only in that explicit lane, and must remain a draft.
    """
    path = f"/repos/{repository}/pulls/{number}"
    def read(endpoint, stage):
        status, data = request("GET", endpoint, None)
        if status != 200 or not isinstance(data, dict):
            raise TargetedSyncError("BRANCH_SYNC_HTTP_ERROR", stage, status)
        return data

    pr = read(path, "preflight")
    for _ in range(3):
        if pr.get("mergeable_state") != "unknown":
            break
        sleep(3)
        pr = read(path, "mergeability")
    sync_only = expected_head_sha is not None
    # Only the explicit owner-authorized, exact-head lane may refresh a draft.
    # The ordinary sweep and automatic App path still reject every draft PR.
    if not _target_identity(pr, repository, number, allow_draft=sync_only):
        raise TargetedSyncError("TARGETED_PR_SYNC_INELIGIBLE", "identity")
    app = _author_login(pr) == ENGINEERING_BOT_LOGIN
    draft = pr.get("draft")
    if pr.get("mergeable_state") == "dirty":
        raise TargetedSyncError("PR_UPDATE_CONFLICT", "preflight")
    if sync_only:
        # No merge opt-in or lease is needed to synchronize a pre-existing PR.
        # The exact expected head is an authorization boundary, not a hint.
        if (not isinstance(expected_head_sha, str)
                or _SHA.fullmatch(expected_head_sha) is None
                or pr["head"]["sha"] != expected_head_sha):
            raise TargetedSyncError("TARGETED_PR_SYNC_STALE_HEAD", "selection")
        if (pr.get("mergeable_state") != "behind" or not _author_login(pr)
                or pr.get("auto_merge") is not None
                or pr["head"].get("ref") in (None, "", "main")):
            raise TargetedSyncError("TARGETED_PR_SYNC_INELIGIBLE", "selection")
        plan = [{"number": number, "expected_head_sha": expected_head_sha}]
    else:
        plan = (select_targeted_app_pr(pr, repository=repository, number=number) if app
                else select_ordinary_pr(pr, repository=repository))
    if not plan:
        raise TargetedSyncError("TARGETED_PR_SYNC_INELIGIBLE", "selection")
    old = plan[0]["expected_head_sha"]
    author, ref = _author_login(pr), (pr.get("head") or {}).get("ref")
    if not ref:
        raise TargetedSyncError("TARGETED_PR_SYNC_INELIGIBLE", "head_ref")

    def same_target(row):
        return (_target_identity(row, repository, number, allow_draft=sync_only)
                and row.get("draft") is draft
                and _author_login(row) == author
                and (row.get("head") or {}).get("ref") == ref
                and (not (app or sync_only) or row.get("auto_merge") is None))

    status, _ = request("PUT", path + "/update-branch", {"expected_head_sha": old})
    if status != 202:
        if status in (409, 422):
            after = read(path, "conflict_readback")
            if (same_target(after) and after["head"]["sha"] == old
                    and after.get("mergeable_state") == "dirty"):
                raise TargetedSyncError("PR_UPDATE_CONFLICT", "update", status)
        if (status == 403 and not sync_only and app and _app_exact_replay_ref(ref)):
            merge_status, _ = request(
                "POST",
                f"/repos/{repository}/merges",
                {
                    "base": ref,
                    "head": "main",
                    "commit_message": (
                        f"Merge main into {ref} (App exact-replay keep-current fallback)"
                    ),
                },
            )
            if merge_status == 409:
                after = read(path, "conflict_readback")
                if (same_target(after) and after["head"]["sha"] == old
                        and after.get("mergeable_state") == "dirty"):
                    raise TargetedSyncError("PR_UPDATE_CONFLICT", "merge_fallback", merge_status)
            if merge_status not in (201, 204):
                raise TargetedSyncError("BRANCH_SYNC_HTTP_ERROR", "merge_fallback", merge_status)
            _used_merge_fallback = True  # POST /merges instead of update-branch (#1021)
        else:
            raise TargetedSyncError("BRANCH_SYNC_HTTP_ERROR", "update", status)
    for _ in range(attempts):
        sleep(2)
        after = read(path, "poll_head")
        if not same_target(after):
            raise TargetedSyncError("TARGETED_PR_SYNC_INELIGIBLE", "changed_identity")
        new = after["head"]["sha"]
        if new == old:
            continue
        if after.get("mergeable_state") == "dirty":
            raise TargetedSyncError("PR_UPDATE_CONFLICT", "poll_head")
        cmp = read(f"/repos/{repository}/compare/main...{new}", "compare_main")
        base = (cmp.get("base_commit") or {}).get("sha")
        if type(cmp.get("behind_by")) is not int or cmp["behind_by"] != 0:
            continue
        if not _SHA.fullmatch(str(base or "")):
            raise TargetedSyncError("BRANCH_SYNC_HTTP_ERROR", "compare_evidence", 200)
        if sync_only:
            # GitHub update-branch uses a merge commit. An unrelated writer's
            # changed head is not evidence that this requested sync completed.
            merge = read(f"/repos/{repository}/commits/{new}", "sync_merge_commit")
            parents = merge.get("parents")
            if (merge.get("sha") != new or not isinstance(parents, list)
                    or len(parents) != 2 or not all(isinstance(p, dict) for p in parents)
                    or [p.get("sha") for p in parents] != [old, base]):
                raise TargetedSyncError("BRANCH_SYNC_UNEXPECTED_MERGE", "sync_merge_commit")
        final = read(path, "final_head")
        main = read(f"/repos/{repository}/commits/main", "final_main")
        if not same_target(final):
            raise TargetedSyncError("TARGETED_PR_SYNC_INELIGIBLE", "changed_identity")
        if final.get("mergeable_state") == "dirty":
            raise TargetedSyncError("PR_UPDATE_CONFLICT", "final_head")
        if final["head"]["sha"] == new and main.get("sha") == base:
            return {"pr_number": number, "old_head_sha": old, "new_head_sha": new,
                    "main_sha": base, "behind_by": 0, "can_execute": False}
    raise TargetedSyncError("BRANCH_SYNC_TIMEOUT", "poll_head_or_ancestry")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_GITHUB_HTTP_ERROR_LIMIT = 300
_CREDENTIAL_TEXT = re.compile(
    r"(?i)(?:\bgh[pousr]_[A-Za-z0-9]{8,}|\bgithub_pat_[A-Za-z0-9_]{8,}"
    r"|\bBearer\s+[^\s\"']+|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"
)


def _secret_values(token: str) -> tuple[str, ...]:
    values = {token} if token else set()
    for name, value in os.environ.items():
        upper = name.upper()
        if (len(value) >= 4
                and any(marker in upper for marker in (
                    "TOKEN", "SECRET", "PASSWORD", "PRIVATE_KEY", "API_KEY", "CREDENTIAL"))):
            values.add(value)
    return tuple(sorted((value for value in values if value), key=len, reverse=True))


def _redact_log_text(text: str, *, secrets: tuple[str, ...] = ()) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return _CREDENTIAL_TEXT.sub("[REDACTED]", text)


def _safe_http_error_message(raw: bytes, *, secrets: tuple[str, ...] = ()) -> str:
    """Return one bounded line from a GitHub error body; never return raw or secret text."""
    try:
        payload = json.loads(raw.decode("utf-8", "replace")) if raw else {}
    except (UnicodeDecodeError, ValueError):
        return "<unparsed>"
    message = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(message, str) or not message.strip():
        return "<no-message>"
    text = _redact_log_text(message, secrets=secrets)
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return "<no-message>"
    if len(text) > _GITHUB_HTTP_ERROR_LIMIT:
        text = text[:_GITHUB_HTTP_ERROR_LIMIT - 3] + "..."
    return text


def _http_error_endpoint(method: str, path: str) -> str:
    if method == "PUT" and path.endswith("/update-branch"):
        return "update-branch"
    if method == "POST" and path.endswith("/merges"):
        return "merge-fallback"
    return "read" if method == "GET" else "other"


def _cmd_sync_targeted(args: argparse.Namespace) -> int:
    token = os.environ.get("GH_TOKEN")
    if (not token or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repository)
            or args.pr_number <= 0):
        print("TARGETED_PR_SYNC_INELIGIBLE:credentials_or_arguments", file=sys.stderr)
        return 1
    opener = urllib.request.build_opener(_NoRedirect())
    secrets = _secret_values(token)

    def request(method, path, body):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request("https://api.github.com" + path, data=data, method=method,
                    headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                             "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json"})
        try:
            with opener.open(req, timeout=15) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                try:
                    raw = exc.read(8192)
                except Exception:
                    raw = b""
                finally:
                    try:
                        exc.close()
                    except Exception:
                        pass
                detail = _safe_http_error_message(raw, secrets=secrets)
                print(
                    f"GITHUB_HTTP_ERROR:method={method}:endpoint={_http_error_endpoint(method, path)}"
                    f":status=403:message={detail}",
                    file=sys.stderr,
                )
            # Preserve the exact HTTP status without printing raw payloads, headers, or tokens.
            return exc.code, {}
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            raise TargetedSyncError("BRANCH_SYNC_HTTP_ERROR", method + "_transport") from None

    try:
        print(json.dumps(sync_targeted_pr(request, repository=args.repository, number=args.pr_number,
                                          expected_head_sha=args.expected_head_sha)))
        return 0
    except TargetedSyncError as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _read_file(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _cmd_plan(args: argparse.Namespace) -> int:
    prs = json.loads(_read_file(args.prs_json))
    plan = select_prs_to_update(prs, bot_login=args.bot_login)
    print(json.dumps(plan))
    return 0


def _cmd_plan_ordinary(args: argparse.Namespace) -> int:
    pr = json.loads(_read_file(args.pr_json))
    print(json.dumps(select_ordinary_pr(pr, repository=args.repository)))
    return 0


def _cmd_conflict_comment(args: argparse.Namespace) -> int:
    print(json.dumps(conflict_comment(args.pr_number)))
    return 0


def _cmd_denial_comment(args: argparse.Namespace) -> int:
    exc = TargetedSyncError(args.code, args.stage, args.status)
    print(json.dumps(keep_current_denial_comment(head_sha=args.head_sha, error=exc)))
    return 0


def _cmd_redispatch_blocked(args: argparse.Namespace) -> int:
    comments = json.loads(_read_file(args.comments_json))
    bodies = [c.get("body", "") for c in comments if isinstance(c, dict)]
    blocked = redispatch_blocked_for_head(head_sha=args.head_sha, comment_bodies=bodies)
    print(json.dumps({"blocked": blocked, "can_execute": False}))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    plan_parser = sub.add_parser("plan", help="Emit the update-branch plan as JSON.")
    plan_parser.add_argument("--prs-json", required=True)
    plan_parser.add_argument("--bot-login", default=ENGINEERING_BOT_LOGIN)
    plan_parser.set_defaults(func=_cmd_plan)

    ordinary_parser = sub.add_parser("plan-ordinary", help="Plan one opted-in ordinary PR update as JSON.")
    ordinary_parser.add_argument("--pr-json", required=True)
    ordinary_parser.add_argument("--repository", required=True)
    ordinary_parser.set_defaults(func=_cmd_plan_ordinary)

    targeted_parser = sub.add_parser("sync-targeted", help="Synchronize only the named PR; prove changed head and ancestry.")
    targeted_parser.add_argument("--pr-number", required=True, type=int)
    targeted_parser.add_argument("--repository", required=True)
    targeted_parser.add_argument("--expected-head-sha", help="Protected-main authenticated sync-only target")
    targeted_parser.set_defaults(func=_cmd_sync_targeted)

    comment_parser = sub.add_parser(
        "conflict-comment", help="Emit the typed PR_UPDATE_CONFLICT comment as JSON."
    )
    comment_parser.add_argument("--pr-number", required=True, type=int)
    comment_parser.set_defaults(func=_cmd_conflict_comment)

    denial_parser = sub.add_parser(
        "denial-comment", help="Emit a typed keep-current denial marker as JSON."
    )
    denial_parser.add_argument("--head-sha", required=True)
    denial_parser.add_argument("--code", default="BRANCH_SYNC_HTTP_ERROR")
    denial_parser.add_argument("--stage", default="update")
    denial_parser.add_argument("--status", required=True, type=int)
    denial_parser.set_defaults(func=_cmd_denial_comment)

    block_parser = sub.add_parser(
        "redispatch-blocked", help="True when auto-repair must not re-dispatch keep-current."
    )
    block_parser.add_argument("--head-sha", required=True)
    block_parser.add_argument("--comments-json", required=True)
    block_parser.set_defaults(func=_cmd_redispatch_blocked)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
