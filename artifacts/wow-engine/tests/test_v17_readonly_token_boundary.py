"""The read-only App token boundary must stay structural, not per-step luck.

Every ``GITHUB_TOKEN`` caller spends one shared per-installation API allowance,
so read-only scans mint a short-lived App installation token instead. That is
only safe while four properties hold:

* the calling job checks out protected main first, because a local composite
  action is read from the workspace;
* the minted token never exceeds ``read``;
* a mutation (merge, dispatch, label, comment, push) keeps the built-in token;
* a run/artifact read keeps the built-in token when the App cannot grant
  ``actions: read``.

``wow-qa`` admits only ``main``, so a ``pull_request`` job cannot use it either.
can_execute=false; none of this grants any write authority.
"""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github" / "workflows"
ACTION = ROOT / ".github" / "actions" / "wow-readonly-token" / "action.yml"

READ_TOKEN_ACTION = "./.github/actions/wow-readonly-token"

MUTATIONS = (
    "gh workflow run",
    "gh pr merge",
    "gh pr edit",
    "gh pr comment",
    "gh issue comment",
    "gh label",
    "gh api -X",
    "gh api --method",
    "gh api -f",
    "git push",
)

READ_HELPER_MUTATIONS = (
    "gh_read workflow run",
    "gh_read pr merge",
    "gh_read pr edit",
    "gh_read pr comment",
    "gh_read issue",
    "gh_read label",
    "gh_read api -X",
    "gh_read api --method",
    "gh_read api -f",
)


def _document(path: Path) -> dict | None:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return document if isinstance(document, dict) else None


def _users():
    for path in sorted(WORKFLOWS.glob("*.yml")):
        document = _document(path)
        if document is None:
            continue
        for job_name, job in (document.get("jobs") or {}).items():
            steps = job.get("steps") or []
            if any(step.get("uses") == READ_TOKEN_ACTION for step in steps):
                yield path, document, job_name, job, steps


def test_the_read_only_action_exists() -> None:
    assert ACTION.is_file(), "the read-only token action was removed"
    document = _document(ACTION)
    assert document is not None


def test_every_user_checks_out_trusted_main_and_holds_the_key_environment() -> None:
    users = list(_users())
    assert users, "no workflow uses the read-only App token action"
    for path, _document_, job_name, job, steps in users:
        checkout_indexes = [
            index
            for index, step in enumerate(steps)
            if str(step.get("uses", "")).startswith("actions/checkout")
        ]
        mint_indexes = [
            index for index, step in enumerate(steps) if step.get("uses") == READ_TOKEN_ACTION
        ]
        assert checkout_indexes, (
            f"{path.name}:{job_name} cannot resolve a local action without a checkout"
        )
        assert min(checkout_indexes) < min(mint_indexes), (
            f"{path.name}:{job_name} mints before the workspace exists"
        )
        for index in mint_indexes:
            assert steps[index].get("continue-on-error") is True, (
                f"{path.name}:{job_name} must fall back to github.token on a failed mint"
            )
        assert job.get("environment") == "wow-qa", (
            f"{path.name}:{job_name} cannot read the App key outside the wow-qa environment"
        )


def test_a_mutating_command_never_runs_on_the_read_token() -> None:
    for path, _document_, job_name, _job, steps in _users():
        for step in steps:
            script = str(step.get("run", ""))
            if not any(marker in script for marker in MUTATIONS):
                continue
            token = str((step.get("env") or {}).get("GH_TOKEN", ""))
            assert "read_token" not in token, (
                f"{path.name}:{job_name}:{step.get('name')} mutates with the read-only token"
            )


def test_the_read_helper_is_never_used_for_a_mutation() -> None:
    for path, _document_, job_name, _job, steps in _users():
        for step in steps:
            script = str(step.get("run", ""))
            for command in READ_HELPER_MUTATIONS:
                assert command not in script, (
                    f"{path.name}:{job_name}:{step.get('name')} mutates through {command}"
                )


def test_run_and_artifact_reads_keep_a_token_that_grants_actions_read() -> None:
    for path, _document_, job_name, _job, steps in _users():
        for step in steps:
            script = str(step.get("run", ""))
            if "/actions/" not in script:
                continue
            token = str((step.get("env") or {}).get("GH_TOKEN", ""))
            if "read_token" not in token:
                continue
            assert "steps.read_token.outputs.actions-token" in token, (
                f"{path.name}:{job_name}:{step.get('name')} reads runs or artifacts with a "
                "token that may lack actions: read"
            )


def test_the_action_requests_read_scopes_only() -> None:
    document = _document(ACTION)
    assert document is not None
    mints = [
        step
        for step in document["runs"]["steps"]
        if str(step.get("uses", "")).startswith("actions/create-github-app-token")
    ]
    assert len(mints) == 2, "expected one full mint and one narrower fallback mint"
    for step in mints:
        assert step.get("continue-on-error") is True
        grants = {
            key: value for key, value in (step.get("with") or {}).items()
            if key.startswith("permission-")
        }
        assert grants, "a mint without explicit permissions inherits the App grant"
        for permission, scope in grants.items():
            assert scope == "read", f"{permission} must be read, not {scope}"
    outputs = document["outputs"]
    # A failed mint leaves only an empty token, so callers keep github.token.
    assert outputs["token"]["value"] == (
        "${{ steps.mint.outputs.token || steps.mint_minimal.outputs.token }}"
    )
    assert outputs["actions-token"]["value"] == "${{ steps.mint.outputs.token }}"


def test_pull_request_refs_cannot_use_the_main_only_environment() -> None:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        document = _document(path)
        if document is None:
            continue
        triggers = document.get("on") or document.get(True) or {}
        if not isinstance(triggers, dict) or "pull_request" not in triggers:
            continue
        for job_name, job in (document.get("jobs") or {}).items():
            for step in job.get("steps") or []:
                assert step.get("uses") != READ_TOKEN_ACTION, (
                    f"{path.name}:{job_name} runs on pull_request, whose ref "
                    "refs/pull/<n>/merge the wow-qa branch policy refuses"
                )
