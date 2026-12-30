"""Accept one agent-authored commit, as data, in the trusted delivery job (#1021).

The agent job holds no write credential and hands over a git bundle. This module
runs in a separate job, on a machine that never ran agent code. It imports the
bundle into a new repository with no working tree and accepts exactly one commit
with the expected SHA, parent, author and message. It never executes, imports or
checks out anything from the bundle, and it does not judge the change itself:
CI, QA and Release review still do that on the pull request.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# Safe under `python -I` on Python 3.11+: adds ONLY the trusted script directory,
# never cwd or a candidate repository path.
_TRUSTED_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_TRUSTED_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_TRUSTED_SCRIPT_DIR))

REPO = "gregoryharper84-ship-it/WOW-Dashboard"
BUNDLE_REF = "refs/heads/wow-delivery"
INCOMING_REF = "refs/wow/incoming"
IDENTITY = "wow-engineering[bot] <339932922+wow-engineering[bot]@users.noreply.github.com>"
MAX_BUNDLE_BYTES = 8 * 1024 * 1024
MAX_FILES = 100
SHA = re.compile(r"[0-9a-f]{40}\Z")
SAFE_PATH = re.compile(r"[A-Za-z0-9_.@+=,()\[\] /-]{1,300}\Z")
# Files that steer automation, review ownership or git itself. Engineering
# source that is a governance trust root is not listed: such a PR is allowed and
# waits for the owner's approval.
DENIED_PREFIXES = (".github/", ".agents/", ".claude/", ".codex/", ".git/",
                   "artifacts/wow-engine/v17/.agent-handoff/")
DENIED_NAMES = frozenset({"CODEOWNERS", "AGENTS.md", "AGENTS.override.md", "CLAUDE.md",
                          "GEMINI.md", ".gitattributes", ".gitmodules"})


class DeliveryHold(RuntimeError):
    """Typed refusal; the text is safe to print."""


def _git(cwd: Path, *args: str, code: str) -> bytes:
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(cwd), "LC_ALL": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd,
                              env=env, check=True, capture_output=True, timeout=120).stdout
    except (OSError, subprocess.SubprocessError):
        raise DeliveryHold(code) from None


def _check_paths(raw: bytes) -> list[str]:
    fields = raw.split(b"\0")[:-1]
    if len(fields) % 2 or not 1 <= len(fields) // 2 <= MAX_FILES:
        raise DeliveryHold("DELIVERY_FILE_COUNT_INVALID")
    paths = []
    for meta, name in zip(fields[::2], fields[1::2]):
        path = name.decode("utf-8", "replace")
        parts = path.split("/")
        if (not SAFE_PATH.fullmatch(path) or path.startswith(DENIED_PREFIXES)
                or parts[-1] in DENIED_NAMES or {"", ".", ".."} & set(parts)):
            raise DeliveryHold("DELIVERY_PATH_DENIED")
        # 000000 is a deletion; 120000 a symlink; 160000 a nested repository.
        if meta.split()[1] not in (b"100644", b"100755", b"000000"):
            raise DeliveryHold("DELIVERY_FILE_MODE_DENIED")
        paths.append(path)
    return paths


def import_commit(*, source: Path, bundle: Path, dest: Path, head_sha: str,
                  base_sha: str, message: str) -> list[str]:
    """Verify the bundle and leave ``dest`` with HEAD at the exact commit."""
    if not SHA.fullmatch(head_sha or "") or not SHA.fullmatch(base_sha or ""):
        raise DeliveryHold("DELIVERY_IDENTITY_INVALID")
    if (bundle.is_symlink() or not bundle.is_file()
            or not 0 < bundle.stat().st_size <= MAX_BUNDLE_BYTES):
        raise DeliveryHold("DELIVERY_BUNDLE_INVALID")
    if dest.exists():
        raise DeliveryHold("DELIVERY_DESTINATION_EXISTS")
    objects = _git(source, "rev-parse", "--path-format=absolute", "--git-path", "objects",
                   code="DELIVERY_SOURCE_INVALID").decode().strip()
    dest.mkdir(mode=0o700, parents=True)
    _git(dest, "init", "-q", code="DELIVERY_REPOSITORY_FAILED")
    (dest / ".git/objects/info/alternates").write_text(objects + "\n", encoding="utf-8")
    _git(dest, "remote", "add", "origin", f"https://github.com/{REPO}",
         code="DELIVERY_REPOSITORY_FAILED")
    _git(dest, "cat-file", "-e", base_sha + "^{commit}", code="DELIVERY_BASE_UNAVAILABLE")
    _git(dest, "-c", "fetch.fsckObjects=true", "fetch", "-q", "--no-tags",
         str(bundle.resolve()), f"{BUNDLE_REF}:{INCOMING_REF}",
         code="DELIVERY_BUNDLE_UNREADABLE")
    incoming = _git(dest, "rev-parse", INCOMING_REF, code="DELIVERY_BUNDLE_UNREADABLE")
    if incoming.decode().strip() != head_sha:
        raise DeliveryHold("DELIVERY_HEAD_MISMATCH")

    header, _, body = _git(dest, "cat-file", "commit", head_sha,
                           code="DELIVERY_COMMIT_IDENTITY_INVALID").partition(b"\n\n")
    lines = header.decode("utf-8", "replace").split("\n")
    if [line for line in lines if line.startswith("parent ")] != ["parent " + base_sha]:
        raise DeliveryHold("DELIVERY_PARENT_MISMATCH")
    # The message becomes public under the App's name, and release automation
    # reads commit messages, so an agent may not add anything to it.
    if ([line.split(" ", 1)[0] for line in lines] != ["tree", "parent", "author", "committer"]
            or any(not re.fullmatch(re.escape(f"{role} {IDENTITY} ") + r"\d+ [+-]\d{4}", line)
                   for role, line in zip(("author", "committer"), lines[2:]))
            or body != (message + "\n").encode("utf-8")):
        raise DeliveryHold("DELIVERY_COMMIT_IDENTITY_INVALID")
    paths = _check_paths(_git(dest, "diff-tree", "-r", "-z", "--raw", "--no-renames",
                              base_sha, head_sha, code="DELIVERY_DIFF_UNREADABLE"))
    _git(dest, "update-ref", "--no-deref", "HEAD", head_sha, code="DELIVERY_REPOSITORY_FAILED")
    return paths


# One line, no markup: these values end up in PR bodies, comments and receipts
# that other automation parses line by line.
ANSWER = re.compile(r"[A-Za-z0-9_.:/#-]{0,120}\Z")
FREE_TEXT = frozenset({"acceleration_next_action", "acceleration_advancement"})
# Closed set of agent-job outputs. An unknown key is a forged answer, not a
# forward-compatible extension: delivery must not grow a new steering field
# because an agent invented one.
KNOWN_ANSWERS = frozenset({
    "acceleration_advancement", "acceleration_next_action", "architect_decision",
    "claude_peer_available", "claude_peer_verdict", "claude_qa_verdict",
    "claude_review_decision", "impl_changed", "impl_head_sha", "impl_incident",
    "impl_outcome", "impl_risk", "implementation_agent_outcome", "lead_action",
    "lead_incident", "mutation_gate_allowed", "mutation_gate_outcome",
    "qa_decision", "regression_status", "review_decision", "specialist_hypothesis",
    "specialist_incident", "specialist_subagent", "triage_incident",
    "triage_outcome", "triage_repairable", "triage_risk",
})
ADMITTED_RISKS = frozenset({"R0", "R1", "R2-restorative"})
INCIDENT_CLAIMS = ("impl_incident", "lead_incident", "triage_incident", "specialist_incident")


def write_answers(raw: str, output: Path) -> bool:
    """Copy the agent job's outputs to step outputs; blank whatever is not plain.

    The two free-text fields are reduced to one plain line instead.

    Returns False when an answer that steers delivery had to be blanked.
    """
    try:
        answers = json.loads(raw or "null")
        answers = {} if answers is None else answers
    except ValueError:
        return False
    if (not isinstance(answers, dict)
            or any(not re.fullmatch(r"[a-z][a-z_]{0,60}", key) or not isinstance(value, str)
                   for key, value in answers.items())
            or set(answers) - KNOWN_ANSWERS):
        return False
    for key in FREE_TEXT & answers.keys():
        answers[key] = re.sub(r"[^A-Za-z0-9_.:/#,-]+", " ", answers[key]).strip()[:120]
    bad = {key for key in answers.keys() - FREE_TEXT if not ANSWER.fullmatch(answers[key])}
    with output.open("a", encoding="utf-8") as handle:
        for key, value in answers.items():
            handle.write(f"{key}={'' if key in bad else value}\n")
    return not bad


def bind_delivery_identity(expected_incident: str, answers: dict[str, str]) -> None:
    """Hold unless every incident claim equals the admitted incident.

    Admit does not classify risk. A delivered change may proceed only when the
    agent risk claims agree and stay inside the mutation set. That check does
    not make the agent risk authoritative for completion or morning-green.
    """
    if not re.fullmatch(r"[1-9][0-9]{0,11}", expected_incident or ""):
        raise DeliveryHold("DELIVERY_ADMISSION_INCIDENT_INVALID")
    for field in INCIDENT_CLAIMS:
        if answers.get(field) != expected_incident:
            raise DeliveryHold("DELIVERY_INCIDENT_MISMATCH")
    risk = answers.get("impl_risk") or ""
    if risk not in ADMITTED_RISKS or answers.get("triage_risk") != risk:
        raise DeliveryHold("DELIVERY_RISK_NOT_ADMITTED")


def main() -> int:
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("answers")
    identity = actions.add_parser("identity")
    identity.add_argument("--expected-incident", required=True)
    importer = actions.add_parser("import")
    for name in ("source", "bundle", "dest"):
        importer.add_argument(f"--{name}", required=True, type=Path)
    for name in ("head-sha", "base-sha", "message"):
        importer.add_argument(f"--{name}", required=True)
    args = vars(parser.parse_args())
    action = args.pop("action")
    if action == "answers":
        if not write_answers(os.environ["AGENT_ANSWERS"], Path(os.environ["GITHUB_OUTPUT"])):
            print("::error::DELIVERY_AGENT_ANSWERS_INVALID")
            return 1
        return 0
    if action == "identity":
        try:
            bind_delivery_identity(args["expected_incident"], {
                field: os.environ.get(field.upper(), "")
                for field in (*INCIDENT_CLAIMS, "impl_risk", "triage_risk")
            })
        except (DeliveryHold, ValueError, KeyError) as error:
            code = str(error) if isinstance(error, DeliveryHold) else "DELIVERY_AGENT_ANSWERS_INVALID"
            print(f"::error::{code}")
            return 1
        print(json.dumps({"status": "DELIVERY_IDENTITY_BOUND",
                          "incident": args["expected_incident"],
                          "can_execute": False}, sort_keys=True))
        return 0
    try:
        paths = import_commit(**args)
    except DeliveryHold as error:
        print(f"::error::{error}")
        return 1
    print(json.dumps({"status": "DELIVERY_COMMIT_ACCEPTED", "head_sha": args["head_sha"],
                      "files": len(paths), "can_execute": False}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
