"""Negative validation for protected receipt-to-gateway integration (#1739)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from v17.engineering_fenced_writer import FencingHold
from v17.engineering_fenced_mutation_cli import deliver, deliver_with_recovery, receipt_identity


REPO = "gregoryharper84-ship-it/WOW-Dashboard"
ID = "68e69cd5-7f55-4baa-a2a2-8ab5b4c35313"
SHA = "a" * 40


def context():
    return {
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW": "wow-v17-engineering-auto-repair",
        "GITHUB_RUN_ID": "401111",
        "GITHUB_RUN_ATTEMPT": "2",
        "WOW_CAN_EXECUTE": "false",
        "WOW_DRY_RUN_ONLY": "true",
        "APP_TOKEN": "app-writer-only",
        "GH_TOKEN": "read-token-only",
        "WOW_ENGINEERING_LEASE_GROUP": "GLOBAL",
    }


def receipt(tmp_path, *, owner="github-actions:401111:2:wow-v17-engineering-auto-repair",
            group="GLOBAL"):
    p = tmp_path / "lease.json"
    p.write_text(json.dumps([{"incident_id": 1739, "owner_id": owner, "epoch": 7,
                              "lease_group": group}]))
    return p


def args(p, op="CREATE_BRANCH", payload_file=""):
    return SimpleNamespace(receipt=str(p), mutation_id=ID, operation=op,
        branch="wow-engineering/fenced-1739-7-68e69cd5",
        sha=SHA, payload_file=payload_file)


def test_valid_authenticated_existing_lease_is_bound_to_the_db(tmp_path):
    p = receipt(tmp_path)
    store = Mock()
    store.begin.return_value = "STARTED"
    store.confirm.return_value = True
    github = Mock()
    github.exact_readback.return_value = True
    out = deliver(args(p), context(), store=store, github=github)
    assert out == "EXACT_GITHUB_WRITE_CONFIRMED"
    intent = store.begin.call_args.args[0]
    assert (intent.incident_id, intent.epoch, intent.lease_group) == (1739,7,"GLOBAL")
    assert intent.owner_id.startswith("github-actions:401111:2:")
    github.create_branch.assert_called_once_with(intent)
    github.create_pr.assert_not_called()


@pytest.mark.parametrize("variable,value", [
    ("GITHUB_REPOSITORY", "other/repo"),
    ("GITHUB_REF", "refs/pull/1/merge"),
    ("GITHUB_WORKFLOW", "untrusted"),
    ("WOW_CAN_EXECUTE", "true"),
    ("WOW_DRY_RUN_ONLY", "false"),
])
def test_untrusted_run_context_cannot_begin_mutation(tmp_path,variable,value):
    env=context()
    env[variable]=value
    store=Mock()
    with pytest.raises(FencingHold,match="UNTRUSTED_ENGINEERING_WORKFLOW_CONTEXT"):
        deliver(args(receipt(tmp_path)),env,store=store,github=Mock())
    store.begin.assert_not_called()


@pytest.mark.parametrize("variable,value", [
    ("APP_TOKEN", ""), ("GH_TOKEN", ""), ("APP_TOKEN", "read-token-only"),
])
def test_missing_or_shared_write_identity_denied(tmp_path,variable,value):
    env=context()
    env[variable]=value
    store=Mock()
    with pytest.raises(FencingHold,match="INDEPENDENT_APP_WRITE_IDENTITY_REQUIRED"):
        deliver(args(receipt(tmp_path)),env,store=store,github=Mock())
    store.begin.assert_not_called()


@pytest.mark.parametrize("wrong_owner", [
    "github-actions:401110:2:wow-v17-engineering-auto-repair",
    "github-actions:401111:1:wow-v17-engineering-auto-repair",
    "manual:other-session"
])
def test_wrong_run_and_attempt_cannot_reuse_receipt(tmp_path,wrong_owner):
    store=Mock()
    with pytest.raises(FencingHold,match="WRITER_LEASE_RECEIPT_UNVERIFIED"):
        deliver(args(receipt(tmp_path,owner=wrong_owner)),context(),store=store,github=Mock())
    store.begin.assert_not_called()


def test_missing_lease_receipt_is_not_autoclaimed(tmp_path):
    with pytest.raises(FencingHold,match="WRITER_LEASE_RECEIPT_UNVERIFIED"):
        receipt_identity(tmp_path/"missing.json",context())


def test_create_pr_needs_real_body_and_uses_same_fence(tmp_path):
    p=receipt(tmp_path)
    file=tmp_path/"body.md"
    file.write_text("Source PR exact SHA; independent review required.")
    store=Mock()
    store.begin.return_value="STARTED"
    store.confirm.return_value=True
    github=Mock()
    github.exact_readback.return_value=True
    assert deliver(args(p,"CREATE_PR",str(file)),context(),store=store,github=github)=="EXACT_GITHUB_WRITE_CONFIRMED"
    github.create_pr.assert_called_once()
    assert store.begin.call_args.args[0].payload==file.read_text()


def test_non_pr_payload_is_rejected_before_any_db_request(tmp_path):
    store=Mock()
    with pytest.raises(FencingHold,match="NON_PR_BODY_FORBIDDEN"):
        deliver(args(receipt(tmp_path),"CREATE_BRANCH","bogus.md"),context(),store=store,github=Mock())
    store.begin.assert_not_called()


def test_ambiguous_github_write_does_not_create_second_post(tmp_path):
    p=receipt(tmp_path)
    store=Mock()
    store.begin.return_value="PENDING"
    store.confirm.return_value=True
    github=Mock()
    github.exact_readback.return_value=True
    assert deliver(args(p),context(),store=store,github=github)=="EXACT_GITHUB_WRITE_CONFIRMED"
    github.create_branch.assert_not_called()
    github.create_pr.assert_not_called()


def test_store_not_attested_cannot_be_skipped_with_real_writer(tmp_path):
    env=context()
    env.update(SUPABASE_URL="https://wrong-project.supabase.co",
               SUPABASE_SERVICE_ROLE_KEY="dummy-key",
               WOW_ENGINEERING_SUPABASE_PROJECT_ID="iczfhsmjrrafhvcpmqhr")
    with pytest.raises(FencingHold,match="LEASE_STORE_CONFIGURATION_INVALID"):
        deliver(args(receipt(tmp_path)),env,github=Mock())


def test_boolean_or_duplicate_lease_receipts_rejected(tmp_path):
    path=receipt(tmp_path)
    path.write_text(json.dumps([
        {"incident_id":1739,"owner_id":"github-actions:401111:2:wow-v17-engineering-auto-repair","epoch":7,"lease_group":"GLOBAL"},
        {"incident_id":1739,"owner_id":"github-actions:401111:2:wow-v17-engineering-auto-repair","epoch":7,"lease_group":"GLOBAL"}]))
    with pytest.raises(FencingHold,match="WRITER_LEASE_RECEIPT_UNVERIFIED"):
        receipt_identity(path,context())


@pytest.mark.parametrize("owner,group", [
    ("github-actions:401111:2:wow-v17-claude-engineering-worker", "GLOBAL"),
    ("github-actions:401111:2:wow-v17-engineering-auto-repair", "P0_NFL"),
])
def test_receipt_owner_workflow_and_group_must_match_current_context(tmp_path, owner, group):
    store = Mock()
    with pytest.raises(FencingHold, match="WRITER_LEASE_RECEIPT_UNVERIFIED"):
        deliver(args(receipt(tmp_path, owner=owner, group=group)), context(),
                store=store, github=Mock())
    store.begin.assert_not_called()


@pytest.mark.parametrize("workflow", ["wow-v17-chatgpt-engineering-worker", "wow-v17-claude-engineering-worker"])
def test_approved_worker_entrypoints_use_same_fenced_context(tmp_path, workflow):
    env = context()
    env["GITHUB_WORKFLOW"] = workflow
    p = receipt(tmp_path, owner=f"github-actions:401111:2:{workflow}")
    store = Mock()
    store.begin.return_value = "STARTED"
    store.confirm.return_value = True
    github = Mock()
    github.exact_readback.return_value = True
    assert deliver(args(p), env, store=store, github=github) == "EXACT_GITHUB_WRITE_CONFIRMED"


def test_gateway_and_admission_share_trusted_workflows():
    from v17 import engineering_fenced_mutation_cli as cli
    from v17 import engineering_writer_admission as admission
    assert cli.TRUSTED_WORKFLOWS == admission.TRUSTED_WORKFLOWS == frozenset({
        "wow-v17-engineering-auto-repair",
        "wow-v17-chatgpt-engineering-worker",
        "wow-v17-claude-engineering-worker",
    })


def test_fenced_writer_and_sql_are_explicitly_codeowned():
    root = Path(__file__).resolve().parents[3]
    text = (root / ".github/CODEOWNERS").read_text()
    owner = "@gregoryharper84-ship-it"
    for path in (
        "/artifacts/wow-engine/v17/engineering_fenced_writer.py",
        "/artifacts/wow-engine/v17/engineering_fenced_mutation_cli.py",
        "/artifacts/wow-engine/v17/engineering_writer_admission.py",
        "/artifacts/wow-engine/migrations/20261027_writer_mutation_fence_REVIEW_ONLY.sql",
    ):
        assert f"{path} {owner}" in text


def test_exact_source_replay_uses_old_app_branch_with_false_draft(tmp_path):
    p=receipt(tmp_path)
    sha="b"*40
    q=args(p, "CREATE_PR", payload_file="")
    body=tmp_path/"app-body.md"
    body.write_text("Independent review and CODEOWNER still required.")
    q.payload_file=str(body)
    q.source_pr=2158
    q.source_sha=sha
    q.branch="wow-engineering/exact-replay-2158-"+sha[:12]
    store=Mock()
    store.begin.return_value="STARTED"
    store.confirm.return_value=True
    github=Mock()
    github.exact_readback.return_value=True
    assert deliver(q,context(),store=store,github=github)=="EXACT_GITHUB_WRITE_CONFIRMED"
    i=store.begin.call_args.args[0]
    assert i.source_pr==2158 and i.source_sha==sha
    assert i.draft is False and i.branch==q.branch


@pytest.mark.parametrize("source_pr,source_sha",[
    (2158, ""), (0,"b"*40), (2158, "bad"), (True,"b"*40)
])
def test_replay_requires_complete_trusted_source_identity(tmp_path,source_pr,source_sha):
    p=receipt(tmp_path)
    q=args(p)
    q.source_pr=source_pr
    q.source_sha=source_sha
    store=Mock()
    with pytest.raises(FencingHold,match="SOURCE_REPLAY_IDENTITY_INCOMPLETE|MUTATION_REPLAY_PROVENANCE_INVALID"):
        deliver(q,context(),store=store,github=Mock())
    store.begin.assert_not_called()


@pytest.mark.parametrize("status", ["DRAINED", "DRAINING"])
def test_close_epoch_uses_receipt_without_mutating_github(tmp_path, status):
    p = receipt(tmp_path)
    q = args(p, "CLOSE_EPOCH")
    q.branch = q.sha = q.mutation_id = ""
    store, github = Mock(), Mock()
    store.close_epoch.return_value = status
    assert deliver(q, context(), store=store, github=github) == status
    store.close_epoch.assert_called_once_with(1739,
        "github-actions:401111:2:wow-v17-engineering-auto-repair", 7, "GLOBAL")
    store.begin.assert_not_called()
    assert not github.mock_calls


def test_denied_close_does_not_become_a_release_success(tmp_path):
    q = args(receipt(tmp_path), "CLOSE_EPOCH")
    q.branch = q.sha = q.mutation_id = ""
    store = Mock()
    store.close_epoch.return_value = "DENIED"
    with pytest.raises(FencingHold, match="WRITER_EPOCH_CLOSE_DENIED"):
        deliver(q, context(), store=store, github=Mock())


def test_close_rejects_mutation_arguments_before_store_request(tmp_path):
    q = args(receipt(tmp_path), "CLOSE_EPOCH")
    store = Mock()
    with pytest.raises(FencingHold, match="EPOCH_CLOSE_MUTATION_ARGUMENTS_FORBIDDEN"):
        deliver(q, context(), store=store, github=Mock())
    assert not store.mock_calls


def test_close_rejects_repair_arguments_before_store_request(tmp_path):
    q = args(receipt(tmp_path), "CLOSE_EPOCH")
    q.branch = q.sha = q.mutation_id = ""
    q.repair_pr = 2158
    q.repair_sha = "c" * 40
    store = Mock()
    with pytest.raises(FencingHold, match="EPOCH_CLOSE_MUTATION_ARGUMENTS_FORBIDDEN"):
        deliver(q, context(), store=store, github=Mock())
    assert not store.mock_calls


def worker_args(p, *, operation="PUSH_REF", mutation_id="",
                branch="wow-engineering/fenced-1739-7-chatgpt-99-1", sha=SHA,
                payload_file="", source_pr=0, source_sha="", repair_pr=0,
                repair_sha="", non_draft=False, expected_incident=None):
    return SimpleNamespace(receipt=str(p), mutation_id=mutation_id, operation=operation,
        branch=branch, sha=sha, payload_file=payload_file, source_pr=source_pr,
        source_sha=source_sha, repair_pr=repair_pr, repair_sha=repair_sha,
        non_draft=non_draft, expected_incident=expected_incident)


def worker_context(workflow="wow-v17-chatgpt-engineering-worker"):
    return {
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW": workflow,
        "GITHUB_RUN_ID": "401111",
        "GITHUB_RUN_ATTEMPT": "2",
        "WOW_CAN_EXECUTE": "false",
        "WOW_DRY_RUN_ONLY": "true",
        "APP_TOKEN": "app-writer-only",
        "GH_TOKEN": "read-token-only",
        "WOW_ENGINEERING_LEASE_GROUP": "GLOBAL",
    }


def worker_receipt(tmp_path, workflow="wow-v17-chatgpt-engineering-worker"):
    return receipt(tmp_path, owner=f"github-actions:401111:2:{workflow}")


class StatefulStore:
    def __init__(self):
        self.intents = {}
        self.fail_confirm_after_commit = False

    def begin(self, intent):
        row = self.intents.get(intent.mutation_id)
        if row:
            return row[1] if row[0] == intent else "DENIED"
        self.intents[intent.mutation_id] = [intent, "PENDING"]
        return "STARTED"

    def confirm(self, intent):
        row = self.intents.get(intent.mutation_id)
        if not row or row[0] != intent or row[1] != "PENDING":
            return False
        row[1] = "CONFIRMED"
        if self.fail_confirm_after_commit:
            self.fail_confirm_after_commit = False
            raise FencingHold("LEASE_STORE_UNAVAILABLE")
        return True


class StatefulGitHub:
    def __init__(self):
        self.refs = {}
        self.prs = {}
        self.writes = []
        self.preflights = []
        self.fail_before = False
        self.fail_after = False

    def preflight(self, intent):
        self.preflights.append(intent)

    def _write(self, intent):
        self.writes.append((intent.operation, intent.branch, intent.sha))
        if self.fail_before:
            raise FencingHold("GITHUB_API_OUTCOME_UNKNOWN")
        self.refs[intent.branch] = intent.sha
        if intent.operation == "CREATE_PR":
            self.prs[intent.branch] = {
                "body": intent.payload, "sha": intent.sha, "ref": intent.branch,
                "draft": intent.draft, "author": "wow-engineering[bot]",
                "base": "main", "repo": REPO,
            }
        elif intent.operation == "REPAIR_REF":
            self.prs[intent.branch]["sha"] = intent.sha
        if self.fail_after:
            raise FencingHold("GITHUB_API_OUTCOME_UNKNOWN")

    push_ref = repair_ref = create_branch = create_pr = _write

    def exact_readback(self, intent):
        if self.refs.get(intent.branch) != intent.sha:
            return False
        if intent.operation == "CREATE_PR":
            return self.prs.get(intent.branch) == {
                "body": intent.payload, "sha": intent.sha, "ref": intent.branch,
                "draft": intent.draft, "author": "wow-engineering[bot]",
                "base": "main", "repo": REPO,
            }
        if intent.operation == "REPAIR_REF":
            pr = self.prs.get(intent.branch, {})
            return (pr.get("sha") == intent.sha and pr.get("ref") == intent.branch
                    and pr.get("author") == "wow-engineering[bot]"
                    and pr.get("base") == "main" and pr.get("repo") == REPO)
        return True


@pytest.mark.parametrize("workflow", ["wow-v17-chatgpt-engineering-worker",
                                       "wow-v17-claude-engineering-worker"])
def test_worker_push_crash_after_durable_begin_recovers_by_readback_only(tmp_path, workflow):
    p = worker_receipt(tmp_path, workflow)
    env = worker_context(workflow)
    provider = "claude" if "claude" in workflow else "chatgpt"
    q = worker_args(p, branch=f"wow-engineering/fenced-1739-7-{provider}-99-1")
    store, github = StatefulStore(), StatefulGitHub()
    github.fail_before = True
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_OUTCOME_UNKNOWN"):
        deliver(q, env, store=store, github=github)
    assert list(store.intents.values())[0][1] == "PENDING"
    assert len(github.writes) == 1
    github.fail_before = False
    # The GitHub write never landed: never repeat it blindly.
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_RECONCILIATION_REQUIRED"):
        deliver(q, env, store=store, github=github)
    assert len(github.writes) == 1
    # A delayed acceptance becomes visible; only exact readback confirms it.
    pending = next(iter(store.intents.values()))[0]
    github.refs[pending.branch] = pending.sha
    assert deliver(q, env, store=store, github=github) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert len(github.writes) == 1
    assert list(store.intents.values())[0][1] == "CONFIRMED"


@pytest.mark.parametrize("operation", ["PUSH_REF", "CREATE_PR"])
def test_worker_ambiguous_response_never_repeats_mutation(tmp_path, operation):
    p = worker_receipt(tmp_path)
    env = worker_context()
    payload_file = ""
    if operation == "CREATE_PR":
        payload_file = str(tmp_path / "pr.md")
        Path(payload_file).write_text("Exact body\n")
    q = worker_args(p, operation=operation, payload_file=payload_file)
    store, github = StatefulStore(), StatefulGitHub()
    github.fail_after = True
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_OUTCOME_UNKNOWN"):
        deliver(q, env, store=store, github=github)
    assert len(github.writes) == 1
    github.fail_after = False
    assert deliver(q, env, store=store, github=github) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert deliver(q, env, store=store, github=github) == "ALREADY_CONFIRMED"
    assert len(github.writes) == 1
    intent = next(iter(store.intents.values()))[0]
    if operation == "CREATE_PR":
        assert intent.draft is True and intent.payload == "Exact body\n"
        assert list(github.prs) == [intent.branch]


def test_worker_crash_after_confirm_commit_returns_already_confirmed(tmp_path):
    p = worker_receipt(tmp_path)
    q = worker_args(p)
    store, github = StatefulStore(), StatefulGitHub()
    store.fail_confirm_after_commit = True
    with pytest.raises(FencingHold, match="LEASE_STORE_UNAVAILABLE"):
        deliver(q, worker_context(), store=store, github=github)
    assert list(store.intents.values())[0][1] == "CONFIRMED"
    assert deliver(q, worker_context(), store=store, github=github) == "ALREADY_CONFIRMED"
    assert len(github.writes) == 1


def test_worker_repair_ref_is_fenced_and_recovers_ambiguous_response(tmp_path):
    workflow = "wow-v17-claude-engineering-worker"
    p = worker_receipt(tmp_path, workflow)
    env = worker_context(workflow)
    old = "c" * 40
    branch = "wow-engineering/fenced-1739-7-claude-99-1"
    q = worker_args(p, operation="REPAIR_REF", branch=branch,
                    repair_pr=2158, repair_sha=old)
    store, github = StatefulStore(), StatefulGitHub()
    github.refs[branch] = old
    github.prs[branch] = {"body": "old", "sha": old, "ref": branch,
                          "draft": False, "author": "wow-engineering[bot]",
                          "base": "main", "repo": REPO}
    github.fail_after = True
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_OUTCOME_UNKNOWN"):
        deliver(q, env, store=store, github=github)
    intent = next(iter(store.intents.values()))[0]
    assert (intent.operation, intent.repair_pr, intent.repair_sha) == ("REPAIR_REF", 2158, old)
    assert github.refs[branch] == SHA and github.prs[branch]["sha"] == SHA
    assert github.preflights == [intent]
    github.fail_after = False
    assert deliver(q, env, store=store, github=github) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert len(github.writes) == 1 and len(github.preflights) == 2


def test_real_writer_preflight_blocks_db_reservation_on_local_mismatch(tmp_path, monkeypatch):
    p = worker_receipt(tmp_path)
    q = worker_args(p)
    store = Mock()

    def output(args, **kwargs):
        if args[-2:] == ["rev-parse", "HEAD"]:
            return "b" * 40 + "\n"
        return f"https://github.com/{REPO}.git\n"

    monkeypatch.setattr(subprocess, "check_output", output)
    with pytest.raises(FencingHold, match="PUSH_REF_LOCAL_SHA_MISMATCH"):
        deliver(q, worker_context(), store=store)
    store.begin.assert_not_called()


def test_worker_mutation_identity_is_stable_and_rejects_changed_payload(tmp_path):
    p = worker_receipt(tmp_path)
    env = worker_context()
    body = tmp_path / "body.md"
    body.write_text("body A\n")
    q = worker_args(p, operation="CREATE_PR", payload_file=str(body))
    store, github = StatefulStore(), StatefulGitHub()
    assert deliver(q, env, store=store, github=github) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert deliver(q, env, store=store, github=github) == "ALREADY_CONFIRMED"
    first_id = next(iter(store.intents))
    body.write_text("body B\n")
    with pytest.raises(FencingHold, match="LEASE_STALE_OR_CONFLICTING"):
        deliver(q, env, store=store, github=github)
    assert list(store.intents) == [first_id]
    assert len(github.writes) == 1


@pytest.mark.parametrize("workflow,provider", [
    ("wow-v17-chatgpt-engineering-worker", "chatgpt"),
    ("wow-v17-claude-engineering-worker", "claude"),
])
def test_worker_non_draft_pr_only_allowed_for_create_pr(tmp_path, workflow, provider):
    p = worker_receipt(tmp_path, workflow)
    env = worker_context(workflow)
    branch = f"wow-engineering/fenced-1739-7-{provider}-99-1"
    store, github = StatefulStore(), StatefulGitHub()
    with pytest.raises(FencingHold, match="NON_PR_DRAFT_ARGUMENT_FORBIDDEN"):
        deliver(worker_args(p, operation="PUSH_REF", non_draft=True, branch=branch), env,
                store=store, github=github)
    assert not store.intents and not github.writes
    body = tmp_path / "pr.md"
    body.write_text("Governed PR body\n")
    q = worker_args(p, operation="CREATE_PR", payload_file=str(body), non_draft=True,
                    branch=branch)
    assert deliver(q, env, store=store, github=github) == "EXACT_GITHUB_WRITE_CONFIRMED"
    intent = next(iter(store.intents.values()))[0]
    assert intent.draft is False and github.prs[intent.branch]["draft"] is False


def test_worker_expected_incident_and_repair_provenance_are_bound(tmp_path):
    p = worker_receipt(tmp_path)
    env = worker_context()
    store, github = StatefulStore(), StatefulGitHub()
    with pytest.raises(FencingHold, match="LEASE_RECEIPT_INCIDENT_MISMATCH"):
        deliver(worker_args(p, expected_incident=1740), env, store=store, github=github)
    for repair_pr, repair_sha in ((2158, ""), (0, "c" * 40)):
        with pytest.raises(FencingHold, match="REPAIR_PROVENANCE_INCOMPLETE"):
            deliver(worker_args(p, operation="REPAIR_REF", repair_pr=repair_pr,
                                repair_sha=repair_sha), env, store=store, github=github)
    with pytest.raises(FencingHold, match="MUTATION_REPAIR_PROVENANCE_INVALID"):
        deliver(worker_args(p, operation="REPAIR_REF"), env, store=store, github=github)
    with pytest.raises(FencingHold, match="MUTATION_REPAIR_PROVENANCE_INVALID"):
        deliver(worker_args(p, operation="PUSH_REF", repair_pr=2158,
                            repair_sha="c" * 40), env, store=store, github=github)
    assert not store.intents and not github.writes


def test_deliver_with_recovery_retries_readback_only(tmp_path):
    p = worker_receipt(tmp_path)
    env = worker_context()
    q = worker_args(p)
    # Ambiguous GitHub response after the write landed: retry reads back and confirms.
    store, github = StatefulStore(), StatefulGitHub()
    github.fail_after = True
    sleeps = []
    assert deliver_with_recovery(q, env, store=store, github=github,
                                 sleep=sleeps.append) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert sleeps == [2] and len(github.writes) == 1
    assert list(store.intents.values())[0][1] == "CONFIRMED"
    # Lost confirmation response after commit: retry observes CONFIRMED.
    store, github = StatefulStore(), StatefulGitHub()
    store.fail_confirm_after_commit = True
    sleeps = []
    assert deliver_with_recovery(q, env, store=store, github=github,
                                 sleep=sleeps.append) == "ALREADY_CONFIRMED"
    assert sleeps == [2] and len(github.writes) == 1
    # Ambiguous response with no proof of the write fails closed, never repeats it.
    store, github = StatefulStore(), StatefulGitHub()
    github.fail_before = True
    sleeps = []
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_RECONCILIATION_REQUIRED"):
        deliver_with_recovery(q, env, store=store, github=github, sleep=sleeps.append)
    assert sleeps == [2] and len(github.writes) == 1
    assert list(store.intents.values())[0][1] == "PENDING"
    # Deterministic validation failures and CLOSE_EPOCH are never retried.
    store, github = StatefulStore(), StatefulGitHub()
    sleeps = []
    with pytest.raises(FencingHold, match="MUTATION_REPAIR_PROVENANCE_INVALID"):
        deliver_with_recovery(worker_args(p, operation="REPAIR_REF"), env,
                              store=store, github=github, sleep=sleeps.append)
    assert sleeps == [] and not store.intents and not github.writes

    class CloseFailingStore(StatefulStore):
        calls = 0

        def close_epoch(self, *a):
            self.calls += 1
            raise FencingHold("LEASE_STORE_UNAVAILABLE")

    close = worker_args(p, operation="CLOSE_EPOCH")
    close.branch = close.sha = ""
    close_store, sleeps = CloseFailingStore(), []
    with pytest.raises(FencingHold, match="LEASE_STORE_UNAVAILABLE"):
        deliver_with_recovery(close, env, store=close_store, github=StatefulGitHub(),
                              sleep=sleeps.append)
    assert close_store.calls == 1 and sleeps == []
