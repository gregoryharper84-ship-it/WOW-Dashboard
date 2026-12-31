"""Adversarial source-level tests for issue #1739's single write boundary."""
from __future__ import annotations

from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import subprocess
import threading
from types import SimpleNamespace

import pytest

from v17.engineering_fenced_writer import FencingHold, Gateway, Intent, GitHubAppWriter, SupabaseRpcStore


ID = "68e69cd5-7f55-4baa-a2a2-8ab5b4c35313"
ID2 = "57a7a33e-b5bb-459b-a7b6-594714776a39"


def make(*, epoch=1, incident_id=1739, mutation_id=ID, operation="CREATE_BRANCH"):
    branch = f"wow-engineering/fenced-{incident_id}-{epoch}-{mutation_id[:8]}"
    return Intent(mutation_id, incident_id, "github-actions:worker:123", epoch,
                  "GLOBAL", operation, branch, "a" * 40,
                  "" if operation in {"CREATE_BRANCH", "PUSH_REF"} else "Immutable source and governance receipt")


class Store:
    """Test double models one atomic DB transaction per claim/begin/confirm."""
    def __init__(self):
        self.lock = threading.RLock()
        self.owners = {1739: ("github-actions:worker:123", 1, "GLOBAL")}
        self.intents = {}

    def begin(self, intent):
        with self.lock:
            current = self.owners.get(intent.incident_id)
            row = self.intents.get(intent.mutation_id)
            if row:
                if row[0] != intent:
                    return "DENIED"
                return row[1]
            if current != (intent.owner_id, intent.epoch, intent.lease_group):
                return "DENIED"
            if any(i.incident_id == intent.incident_id and state == "PENDING"
                   for i, state in self.intents.values()):
                return "DENIED"
            if any(inc != intent.incident_id and
                   (group == "GLOBAL" or intent.lease_group == "GLOBAL" or group == intent.lease_group)
                   for inc, (_, _, group) in self.owners.items()):
                return "DENIED"
            if any(i.incident_id != intent.incident_id and state == "PENDING"
                   and (i.lease_group == "GLOBAL" or intent.lease_group == "GLOBAL"
                        or i.lease_group == intent.lease_group)
                   for i, state in self.intents.values()):
                return "DENIED"
            self.intents[intent.mutation_id] = (intent, "PENDING")
            return "STARTED"

    def confirm(self, intent):
        with self.lock:
            if self.intents.get(intent.mutation_id) != (intent, "PENDING"):
                return False
            self.intents[intent.mutation_id] = (intent, "CONFIRMED")
            return True

    def takeover(self, incident, owner, epoch):
        with self.lock:
            if any(i.incident_id == incident and state == "PENDING"
                   for i, state in self.intents.values()):
                return False
            group = self.owners[incident][2]
            self.owners[incident] = (owner, epoch, group)
            return True


class GitHub:
    def __init__(self):
        self.accepted = set()
        self.writes = []
        self.started = threading.Event()
        self.resume = threading.Event()
        self.pause = False
        self.raise_after_write = False

    def preflight(self, intent):
        pass

    def create_branch(self, intent):
        self._write(intent)

    def create_pr(self, intent):
        self._write(intent)

    def push_ref(self, intent):
        self._write(intent)

    def repair_ref(self, intent):
        self._write(intent)

    def _write(self, intent):
        if self.pause:
            self.started.set()
            assert self.resume.wait(2)
        self.writes.append(intent.mutation_id)
        self.accepted.add(intent)
        if self.raise_after_write:
            raise TimeoutError("unknown POST status")

    def exact_readback(self, intent):
        return intent in self.accepted


def test_normal_commit_exact_readback_and_idempotent_replay():
    s, g = Store(), GitHub()
    i = make()
    assert Gateway(s, g).deliver(i) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert Gateway(s, g).deliver(i) == "ALREADY_CONFIRMED"
    assert len(g.writes) == 1


def test_late_writer_after_takeover_cannot_write():
    s, g = Store(), GitHub()
    assert s.takeover(1739, "github-actions:worker:456", 2)
    with pytest.raises(FencingHold, match="LEASE_STALE_OR_CONFLICTING"):
        Gateway(s, g).deliver(make())
    assert g.writes == []


def test_paused_external_write_prevents_lease_reassignment():
    s, g = Store(), GitHub()
    g.pause = True
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(Gateway(s, g).deliver, make())
        assert g.started.wait(2)
        assert s.takeover(1739, "github-actions:worker:456", 2) is False
        g.resume.set()
        assert future.result(timeout=3) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert s.takeover(1739, "github-actions:worker:456", 2) is True
    with pytest.raises(FencingHold, match="LEASE_STALE_OR_CONFLICTING"):
        Gateway(s, g).deliver(make(mutation_id=ID2))
    assert len(g.writes) == 1


def test_ambiguous_github_write_reconciles_without_replaying_post():
    s, g = Store(), GitHub()
    g.raise_after_write = True
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_OUTCOME_UNKNOWN"):
        Gateway(s, g).deliver(make())
    assert not s.takeover(1739, "github-actions:worker:456", 2)
    g.raise_after_write = False
    assert Gateway(s, g).deliver(make()) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert len(g.writes) == 1


def test_no_proof_after_ambiguous_write_fails_closed():
    s, g = Store(), GitHub()
    s.begin(make())
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_RECONCILIATION_REQUIRED"):
        Gateway(s, g).deliver(make())
    assert g.writes == []
    assert not s.takeover(1739, "github-actions:worker:456", 2)


@pytest.mark.parametrize("mutator", [
    lambda i: replace(i, epoch=2),
    lambda i: replace(i, incident_id=7),
    lambda i: replace(i, branch="main"),
    lambda i: replace(i, owner_id="invalid"),
    lambda i: replace(i, mutation_id="invalid"),
    lambda i: replace(i, sha="no-sha"),
])
def test_invalid_identity_or_stale_lease_cannot_mutate(mutator):
    s, g = Store(), GitHub()
    with pytest.raises(FencingHold):
        Gateway(s, g).deliver(mutator(make()))
    assert g.writes == []


def test_different_incidents_in_global_conflict_but_disjoint_domains_can_pass():
    s, g = Store(), GitHub()
    s.owners[1739] = ("github-actions:worker:123", 1, "P0_NFL")
    candidate = replace(make(), lease_group="P0_NFL")
    s.owners[1777] = ("github-actions:worker:123", 1, "GLOBAL")
    with pytest.raises(FencingHold, match="LEASE_STALE_OR_CONFLICTING"):
        Gateway(s, g).deliver(candidate)
    s.owners[1777] = ("github-actions:worker:123", 1, "P0_NBA")
    assert Gateway(s, g).deliver(candidate) == "EXACT_GITHUB_WRITE_CONFIRMED"


def test_create_pr_uses_same_fence():
    s, g = Store(), GitHub()
    i = make(operation="CREATE_PR")
    assert Gateway(s, g).deliver(i) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert len(g.writes) == 1


def test_missing_store_ack_and_drift_cannot_be_called_verified():
    s, g = Store(), GitHub()
    i = make()
    s.begin(i)
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_RECONCILIATION_REQUIRED"):
        Gateway(s, g).deliver(i)
    assert g.writes == []

def test_expired_pending_writer_blocks_another_global_incident():
    s, g = Store(), GitHub()
    s.begin(make())
    # Old lease is no longer live, but its external POST is still ambiguous.
    s.owners = {1777: ("github-actions:worker:123", 1, "GLOBAL")}
    with pytest.raises(FencingHold, match="LEASE_STALE_OR_CONFLICTING"):
        Gateway(s, g).deliver(make(incident_id=1777, mutation_id=ID2))
    assert not g.writes


def test_sql_contract_guards_expired_pending_and_no_advisory_deadlock():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "migrations" /
            "20261027_writer_mutation_fence_REVIEW_ONLY.sql").read_text()
    assert "pg_try_advisory_xact_lock(901734,1739)" in text
    assert "WRITER_LEASE_TRANSITION_RETRY" in text
    assert "m.state='PENDING'" in text
    assert "y.state='PENDING'" in text
    assert "WRITER_MUTATION_IN_FLIGHT" in text

def test_push_ref_epoch_fence_and_idempotence():
    s, g = Store(), GitHub()
    i = make(operation="PUSH_REF")
    assert Gateway(s, g).deliver(i) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert Gateway(s, g).deliver(i) == "ALREADY_CONFIRMED"
    assert len(g.writes) == 1


def test_push_ref_lost_ack_never_repeats_git_push():
    s, g = Store(), GitHub()
    i = make(operation="PUSH_REF")
    g.raise_after_write = True
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_OUTCOME_UNKNOWN"):
        Gateway(s, g).deliver(i)
    g.raise_after_write = False
    assert Gateway(s, g).deliver(i) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert len(g.writes) == 1


def test_push_ref_untrusted_remote_rejected_before_push(monkeypatch):
    import subprocess
    app = GitHubAppWriter("dummy-app-token")
    i = make(operation="PUSH_REF")
    calls = []
    def output(args, **kwargs):
        calls.append(args)
        if args[-2:] == ["rev-parse", "HEAD"]:
            return "a" * 40 + "\n"
        return "https://attacker.example.invalid/project.git\n"
    monkeypatch.setattr(subprocess, "check_output", output)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected push"))
    with pytest.raises(FencingHold, match="PUSH_REF_REMOTE_UNTRUSTED"):
        app.push_ref(i)
    assert len(calls) == 2


def test_push_ref_wrong_local_sha_rejected_before_remote_probe(monkeypatch):
    import subprocess
    app = GitHubAppWriter("dummy-app-token")
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "b" * 40)
    with pytest.raises(FencingHold, match="PUSH_REF_LOCAL_SHA_MISMATCH"):
        app.push_ref(make(operation="PUSH_REF"))


@pytest.mark.parametrize("hostname", [
    "https://attacker.example.invalid", "http://iczfhsmjrrafhvcpmqhr.supabase.co",
    "https://evil.supabase.co", "https://iczfhsmjrrafhvcpmqhr.supabase.co.evil.test",
    "https://iczfhsmjrrafhvcpmqhr.supabase.co/anything",
])
def test_rpc_rejects_unattested_or_insecure_project(hostname):
    with pytest.raises(FencingHold, match="LEASE_STORE_CONFIGURATION_INVALID"):
        SupabaseRpcStore(hostname, "dummy-key", "iczfhsmjrrafhvcpmqhr")


def test_rpc_attests_exact_project():
    store = SupabaseRpcStore("https://iczfhsmjrrafhvcpmqhr.supabase.co", "dummy", "iczfhsmjrrafhvcpmqhr")
    assert store.base_url == "https://iczfhsmjrrafhvcpmqhr.supabase.co"


def test_exact_readback_rejects_foreign_pr_author_or_wrong_draft(monkeypatch):
    app = GitHubAppWriter("dummy")
    i = make(operation="CREATE_PR")
    ref = {"ref": "refs/heads/" + i.branch, "object": {"sha": i.sha}}
    pr = {"state": "open", "body": i.payload,
          "head": {"sha": i.sha, "ref": i.branch,
          "repo": {"full_name": "gregoryharper84-ship-it/WOW-Dashboard"}},
          "base": {"ref": "main"}, "draft": True,
          "user": {"login": "wow-engineering[bot]"}}
    def mock_api(method, path, payload=None):
        return ref if "git/ref/heads/" in path else [pr]
    monkeypatch.setattr(app, "_call", mock_api)
    assert app.exact_readback(i)
    pr["draft"] = False
    assert not app.exact_readback(i)
    pr["draft"] = True
    pr["state"] = "closed"
    assert not app.exact_readback(i)
    pr["state"] = "open"
    pr["user"]["login"] = "external-user"
    assert not app.exact_readback(i)


def test_sql_allows_only_scoped_nonforce_push():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "migrations" /
            "20261027_writer_mutation_fence_REVIEW_ONLY.sql").read_text()
    assert "('CREATE_BRANCH','PUSH_REF','CREATE_PR','REPAIR_REF')" in text
    assert "p_operation='REPAIR_REF'" in text
    assert "p_branch NOT LIKE 'refs/%'" in text


def test_database_branch_identity_matches_gateway_incident_and_epoch():
    """Database must reject a valid-looking branch from a different lease."""
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[1] / "migrations" /
           "20261027_writer_mutation_fence_REVIEW_ONLY.sql").read_text()
    assert "p_incident_id::text" in sql
    assert "p_epoch::text" in sql
    assert "p_branch ~ ('^wow-engineering/fenced-'" in sql
    assert "p_branch !~ '^wow-engineering/fenced-[0-9]+-[0-9]+" not in sql
    store, github = Store(), GitHub()
    wrong = replace(make(), branch=make(incident_id=1740).branch)
    with pytest.raises(FencingHold, match="MUTATION_BRANCH_UNBOUND"):
        Gateway(store, github).deliver(wrong)
    assert github.writes == []


def test_worker_non_draft_create_pr_and_repair_ref_provenance():
    base = replace(make(operation="CREATE_PR"), incident_id=823, epoch=3,
                   branch="wow-engineering/fenced-823-3-chatgpt-99-1", draft=False)
    base.validate()
    with pytest.raises(FencingHold, match="MUTATION_BRANCH_UNBOUND"):
        replace(base, operation="PUSH_REF", payload="", draft=False).validate()
    old = "c" * 40
    repair = replace(base, operation="REPAIR_REF", payload="", draft=True,
                     branch="claude/engineering/123-1", repair_pr=2158, repair_sha=old)
    repair.validate()
    for bad in (
        replace(base, operation="REPAIR_REF", payload=""),
        replace(repair, repair_pr=None),
        replace(repair, repair_sha=""),
        replace(repair, repair_pr=0),
        replace(repair, operation="PUSH_REF"),
        replace(repair, branch="main"),
        replace(repair, branch="refs/heads/x"),
        replace(repair, branch="a..b"),
        replace(repair, branch="a//b"),
        replace(repair, draft=False),
        replace(repair, source_pr=2158, source_sha=old),
    ):
        with pytest.raises(FencingHold, match="MUTATION_(PROVENANCE|REPAIR_PROVENANCE)_INVALID"):
            bad.validate()


@pytest.mark.parametrize("operation", ["PUSH_REF", "REPAIR_REF"])
def test_preflight_failure_never_reserves_pending(operation):
    class FailingPreflight(GitHub):
        preflight_calls = 0

        def preflight(self, intent):
            self.preflight_calls += 1
            raise FencingHold("PUSH_REF_REMOTE_UNTRUSTED")

    s, g = Store(), FailingPreflight()
    intent = make(operation="PUSH_REF") if operation == "PUSH_REF" else replace(
        make(operation="CREATE_PR"), operation="REPAIR_REF", payload="",
        repair_pr=2158, repair_sha="c" * 40, draft=True)
    with pytest.raises(FencingHold, match="PUSH_REF_REMOTE_UNTRUSTED"):
        Gateway(s, g).deliver(intent)
    assert g.preflight_calls == 1
    assert g.writes == [] and s.intents == {}


def test_repair_ref_retry_after_lost_ack_reaches_readback(monkeypatch):
    app = GitHubAppWriter("dummy")
    old, new = "c" * 40, "a" * 40
    repair = replace(make(operation="CREATE_PR"), operation="REPAIR_REF",
                     branch="wow-engineering/fenced-1739-1-claude-99-1", payload="",
                     sha=new, repair_pr=2158, repair_sha=old, draft=True)

    def make_pr(head_sha):
        return {"number": 2158, "state": "open", "draft": False,
                "body": "Incident: `1739`\n\nRepair details",
                "head": {"sha": head_sha, "ref": repair.branch,
                         "repo": {"full_name": "gregoryharper84-ship-it/WOW-Dashboard"}},
                "base": {"ref": "main", "repo": {"full_name": "gregoryharper84-ship-it/WOW-Dashboard"}},
                "user": {"login": "wow-engineering[bot]"}}

    remote = {"ref": old, "pr": old}

    def api(method, path, payload=None):
        assert method == "GET"
        if "/git/ref/heads/" in path:
            return {"ref": "refs/heads/" + repair.branch, "object": {"sha": remote["ref"]}}
        assert path.endswith("/pulls/2158")
        return make_pr(remote["pr"])

    pushes = []

    def push(intent):
        pushes.append(intent)
        remote["ref"] = remote["pr"] = intent.sha
        raise RuntimeError("lost acknowledgement")

    def output(args, **kwargs):
        if args[-2:] == ["rev-parse", "HEAD"]:
            return new + "\n"
        return "https://github.com/gregoryharper84-ship-it/WOW-Dashboard.git\n"

    monkeypatch.setattr(app, "_call", api)
    monkeypatch.setattr(app, "_push_exact", push)
    monkeypatch.setattr(subprocess, "check_output", output)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0))
    s = Store()
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_OUTCOME_UNKNOWN"):
        Gateway(s, app).deliver(repair)
    assert s.intents[ID] == (repair, "PENDING")
    assert remote == {"ref": new, "pr": new}
    assert Gateway(s, app).deliver(repair) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert s.intents[ID] == (repair, "CONFIRMED")
    assert pushes == [repair]


def test_repair_ref_preflight_requires_exact_pr_and_target_remote_head(monkeypatch):
    app = GitHubAppWriter("dummy")
    old, new = "c" * 40, "a" * 40
    repair = replace(make(operation="CREATE_PR"), operation="REPAIR_REF",
                     branch="wow-engineering/fenced-1739-1-claude-99-1", payload="",
                     sha=new, repair_pr=2158, repair_sha=old, draft=True)
    pr = {"number": 2158, "state": "open", "draft": False,
          "body": "Incident: `1739`\n\nRepair details",
          "head": {"sha": old, "ref": repair.branch,
                   "repo": {"full_name": "gregoryharper84-ship-it/WOW-Dashboard"}},
          "base": {"ref": "main", "repo": {"full_name": "gregoryharper84-ship-it/WOW-Dashboard"}},
          "user": {"login": "wow-engineering[bot]"}}
    def verify(ref_sha, pr_body, run_rc=0):
        methods = []
        def api(method, path, payload=None):
            methods.append(method)
            if "git/ref/heads/" in path:
                return {"ref": "refs/heads/" + repair.branch, "object": {"sha": ref_sha}}
            return pr_body
        def output(args, **kwargs):
            if args[-2:] == ["rev-parse", "HEAD"]:
                return new + "\n"
            return "https://github.com/gregoryharper84-ship-it/WOW-Dashboard.git\n"
        monkeypatch.setattr(app, "_call", api)
        monkeypatch.setattr(subprocess, "check_output", output)
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=run_rc))
        app.preflight(repair)
        assert all(method == "GET" for method in methods)
    verify(old, pr)
    # Retry after a lost acknowledgement: remote and PR head are already the
    # exact new SHA, so preflight must let PENDING reconciliation proceed.
    verify(new, {**pr, "head": {**pr["head"], "sha": new}})
    with pytest.raises(FencingHold, match="REPAIR_REF_PR_PROVENANCE_INVALID"):
        verify(new, pr)
    with pytest.raises(FencingHold, match="REPAIR_REF_REMOTE_HEAD_MISMATCH"):
        verify("d" * 40, pr)
    with pytest.raises(FencingHold, match="REPAIR_REF_LOCAL_HISTORY_INVALID"):
        verify(old, pr, run_rc=1)
    for bad in (
        {"user": {"login": "external"}},
        {"draft": True},
        {"state": "closed"},
        {"body": "Incident: `9999`"},
        {"body": "no incident marker"},
        {"body": "Incident: `1739`\nIncident: 1740"},
        {"head": {**pr["head"], "ref": "other-branch"}},
        {"head": {**pr["head"], "sha": new}},
        {"base": {**pr["base"], "ref": "develop"}},
    ):
        with pytest.raises(FencingHold, match="REPAIR_REF_PR_PROVENANCE_INVALID"):
            verify(old, {**pr, **bad})


def test_repair_ref_readback_requires_exact_pr_head_and_author(monkeypatch):
    app = GitHubAppWriter("dummy")
    old, new = "c" * 40, "a" * 40
    repair = replace(make(operation="CREATE_PR"), operation="REPAIR_REF",
                     branch="wow-engineering/fenced-1739-1-claude-99-1", payload="",
                     sha=new, repair_pr=2158, repair_sha=old, draft=True)
    ref = {"ref": "refs/heads/" + repair.branch, "object": {"sha": new}}
    pr = {"number": 2158, "state": "open", "draft": False,
          "body": "Incident: `1739`\n",
          "head": {"sha": new, "ref": repair.branch,
                   "repo": {"full_name": "gregoryharper84-ship-it/WOW-Dashboard"}},
          "base": {"ref": "main", "repo": {"full_name": "gregoryharper84-ship-it/WOW-Dashboard"}},
          "user": {"login": "wow-engineering[bot]"}}
    def api(method, path, payload=None):
        return ref if "git/ref/heads/" in path else pr
    monkeypatch.setattr(app, "_call", api)
    assert app.exact_readback(repair)
    pr["head"]["sha"] = old
    assert not app.exact_readback(repair)
    pr["head"]["sha"] = new
    pr["user"]["login"] = "external"
    assert not app.exact_readback(repair)
    pr["user"]["login"] = "wow-engineering[bot]"
    pr["draft"] = True
    assert not app.exact_readback(repair)
    pr["draft"] = False
    pr["body"] = "Incident: `9999`"
    assert not app.exact_readback(repair)
    pr["body"] = "Incident: `1739`\n"
    pr["state"] = "closed"
    assert not app.exact_readback(repair)


def test_repair_ref_lost_ack_reconciles_without_second_push():
    s, g = Store(), GitHub()
    repair = replace(make(operation="CREATE_PR"), operation="REPAIR_REF",
                     branch="wow-engineering/fenced-1739-1-claude-99-1", payload="",
                     repair_pr=2158, repair_sha="c" * 40, draft=True)
    g.raise_after_write = True
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_OUTCOME_UNKNOWN"):
        Gateway(s, g).deliver(repair)
    assert not s.takeover(1739, "github-actions:worker:456", 2)
    g.raise_after_write = False
    assert Gateway(s, g).deliver(repair) == "EXACT_GITHUB_WRITE_CONFIRMED"
    assert len(g.writes) == 1


def test_exact_existing_engineering_app_replay_requires_source_provenance():
    source = "b" * 40
    replay = replace(make(operation="CREATE_PR"), source_pr=2158,
                     source_sha=source, draft=False,
                     branch="wow-engineering/exact-replay-2158-" + source[:12])
    replay.validate()
    for bad in (
        replace(replay, source_pr=2159),
        replace(replay, source_sha="bad"),
        replace(replay, draft=True),
        replace(replay, operation="CREATE_BRANCH"),
        replace(replay, branch="wow-engineering/exact-replay-2158-" + "c"*12),
    ):
        with pytest.raises(FencingHold, match="MUTATION_REPLAY_PROVENANCE_INVALID"):
            bad.validate()


def test_database_source_protocol_has_one_canonical_rpc_and_matching_grants():
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[1] / "migrations" /
           "20261027_writer_mutation_fence_REVIEW_ONLY.sql").read_text()
    assert sql.count("CREATE TABLE IF NOT EXISTS public.wow_engineering_writer_mutation_intents") == 1
    assert sql.count("CREATE OR REPLACE FUNCTION public.wow_engineering_begin_writer_mutation(") == 1
    assert sql.count("CREATE OR REPLACE FUNCTION public.wow_engineering_confirm_writer_mutation(") == 1
    sig = "public.wow_engineering_begin_writer_mutation(uuid,bigint,text,bigint,text,text,text,text,text,bigint,text,boolean,bigint,text)"
    assert sql.count("REVOKE ALL ON FUNCTION " + sig) == 1
    assert sql.count("GRANT EXECUTE ON FUNCTION " + sig) == 1
    assert "m.source_pr IS DISTINCT FROM p_source_pr" in sql
    assert "m.draft IS DISTINCT FROM p_draft" in sql
    assert "m.repair_pr IS DISTINCT FROM p_repair_pr" in sql
    assert "m.repair_sha IS DISTINCT FROM p_repair_sha" in sql
    assert "p_branch = ('wow-engineering/exact-replay-'" in sql


def test_rpc_store_claim_check_renew_release_use_canonical_rpc_contract(monkeypatch):
    store = SupabaseRpcStore("https://iczfhsmjrrafhvcpmqhr.supabase.co", "dummy", "iczfhsmjrrafhvcpmqhr")
    calls = []
    replies = {
        "wow_engineering_claim_writer_lease": {"ok": True, "incident_id": 1739,
            "owner_id": "github-actions:1:1:wf", "epoch": 3},
        "wow_engineering_check_writer_lease": True,
        "wow_engineering_renew_writer_lease": True,
        "wow_engineering_release_writer_lease": True,
    }
    def rpc(name, payload):
        calls.append((name, payload))
        return replies[name]
    monkeypatch.setattr(store, "_rpc", rpc)
    lease = store.claim_writer_lease(1739, "github-actions:1:1:wf", "GLOBAL")
    assert lease == {"incident_id": 1739, "owner_id": "github-actions:1:1:wf", "epoch": 3}
    assert store.check_writer_lease(1739, "github-actions:1:1:wf", 3) is True
    assert store.renew_writer_lease(1739, "github-actions:1:1:wf", 3) is True
    assert store.release_writer_lease(1739, "github-actions:1:1:wf", 3) is True
    assert [name for name, _ in calls] == [
        "wow_engineering_claim_writer_lease",
        "wow_engineering_check_writer_lease",
        "wow_engineering_renew_writer_lease",
        "wow_engineering_release_writer_lease",
    ]
    assert calls[0][1]["p_owner_id"] == "github-actions:1:1:wf"
    assert calls[0][1]["p_incident_id"] == 1739


def test_rpc_store_busy_and_invalid_responses_fail_closed(monkeypatch):
    store = SupabaseRpcStore("https://iczfhsmjrrafhvcpmqhr.supabase.co", "dummy", "iczfhsmjrrafhvcpmqhr")
    monkeypatch.setattr(store, "_rpc", lambda *a: {"ok": False, "reason": "WRITER_LEASE_GROUP_CONFLICT"})
    with pytest.raises(FencingHold, match="LEASE_BUSY"):
        store.claim_writer_lease(1739, "github-actions:1:1:wf", "GLOBAL")
    monkeypatch.setattr(store, "_rpc", lambda *a: {"ok": True, "incident_id": 1739,
        "owner_id": "github-actions:1:1:wf", "epoch": 0})
    with pytest.raises(FencingHold, match="LEASE_STORE_INVALID_RESPONSE"):
        store.claim_writer_lease(1739, "github-actions:1:1:wf", "GLOBAL")
    monkeypatch.setattr(store, "_rpc", lambda *a: pytest.fail("invalid identity reached store"))
    with pytest.raises(FencingHold, match="LEASE_CLAIM_IDENTITY_INVALID"):
        store.claim_writer_lease(1739, "bad", "GLOBAL")
    with pytest.raises(FencingHold, match="LEASE_CLAIM_IDENTITY_INVALID"):
        store.claim_writer_lease(1739, "github-actions:1:1:wf", "unknown")
    assert store.check_writer_lease(True, "github-actions:1:1:wf", 1) is False
    assert store.renew_writer_lease(1739, "bad", 1) is False
    assert store.release_writer_lease(1739, "github-actions:1:1:wf", 0) is False


def test_review_only_migration_creates_all_columns_referenced_by_cas():
    """Prevent green Python tests while staged PostgreSQL DDL cannot compile."""
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[1] / "migrations" /
           "20261027_writer_mutation_fence_REVIEW_ONLY.sql").read_text()
    declaration = sql.split(
        "CREATE TABLE IF NOT EXISTS public.wow_engineering_writer_mutation_intents (", 1
    )[1].split("\n);", 1)[0]
    assert "payload_digest text NOT NULL CHECK (payload_digest ~ '^[0-9a-f]{64}$')" in declaration
    for column in ("source_pr", "source_sha", "draft", "repair_pr", "repair_sha"):
        assert any(line.strip().startswith(column + " ")
                   for line in declaration.splitlines()), column
        assert "m." + column in sql or column in {"source_pr", "source_sha", "draft"}, column
    assert "source_sha ~ '^[0-9a-f]{40}$'" in declaration
    assert "repair_sha ~ '^[0-9a-f]{40}$'" in declaration
    assert "source_pr IS NULL AND source_sha = ''" in declaration
    assert "operation='CREATE_PR' AND draft IS FALSE" in declaration
    assert "source_pr IS NOT NULL AND source_pr > 0 AND source_sha ~ '^[0-9a-f]{40}$' AND draft IS FALSE" in declaration
    assert "repair_pr IS NOT NULL AND repair_pr > 0 AND repair_sha ~ '^[0-9a-f]{40}$'" in declaration
    assert "AND operation <> 'REPAIR_REF'" in declaration
    assert "AND p_operation <> 'REPAIR_REF'" in sql
    assert "operation='REPAIR_REF'" in declaration
    assert "source_pr,source_sha,draft,repair_pr,repair_sha,state" in sql.replace(" ", "").replace("\n", "")
    assert "REVIEW_ONLY" in sql and "ENABLE ROW LEVEL SECURITY" in sql
    # Direct DML was a security regression: service_role must use RPCs only.
    assert "GRANT SELECT,INSERT,UPDATE ON public.wow_engineering_writer_mutation_intents TO service_role" not in sql
    assert "GRANT SELECT,INSERT ON public.wow_engineering_closed_writer_epochs TO service_role" not in sql
    assert "REVOKE ALL ON public.wow_engineering_writer_mutation_intents FROM service_role;" in sql
    assert "REVOKE ALL ON public.wow_engineering_closed_writer_epochs FROM service_role;" in sql
    assert "GRANT SELECT ON public.wow_engineering_writer_mutation_intents TO service_role;" in sql
    assert "GRANT SELECT ON public.wow_engineering_closed_writer_epochs TO service_role;" in sql
    # Three mutation RPCs, three legacy lease RPCs, plus the SQL check RPC.
    assert sql.count("LANGUAGE plpgsql SECURITY DEFINER\n SET search_path=pg_catalog") == 6
    assert sql.count("LANGUAGE sql VOLATILE SECURITY DEFINER\n SET search_path=pg_catalog") == 1


def test_legacy_lease_admission_rpcs_are_repaired_and_privileges_revoked():
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[1] / "migrations" /
           "20261027_writer_mutation_fence_REVIEW_ONLY.sql").read_text()
    for name in ("claim", "check", "renew", "release"):
        assert f"FUNCTION public.wow_engineering_{name}_writer_lease(" in sql
        assert f"REVOKE ALL ON FUNCTION public.wow_engineering_{name}_writer_lease(" in sql
        assert f"GRANT EXECUTE ON FUNCTION public.wow_engineering_{name}_writer_lease(" in sql
    assert "REVOKE INSERT,UPDATE ON public.wow_engineering_incident_writer_leases FROM service_role;" in sql
    assert "pg_catalog.pg_advisory_xact_lock(901734,1739)" in sql
    assert "WRITER_CUTOVER_INVENTORY_UNVERIFIED" in sql
    # Retry-safe close/release plus closed-epoch denial for check/renew.
    assert "l.state IN ('HELD','RELEASED')" in sql
    assert "Exact identity already released" in sql
    assert sql.count("FROM public.wow_engineering_closed_writer_epochs") >= 4


@pytest.mark.parametrize("status", ["DRAINING", "DRAINED", "DENIED"])
def test_close_epoch_binds_exact_identity_and_does_not_release(status, monkeypatch):
    store = SupabaseRpcStore("https://iczfhsmjrrafhvcpmqhr.supabase.co", "dummy", "iczfhsmjrrafhvcpmqhr")
    requests = []
    def rpc(name, payload):
        requests.append((name, payload))
        return {"status": status}
    monkeypatch.setattr(store, "_rpc", rpc)
    assert store.close_epoch(1739, "github-actions:worker:123", 7, "GLOBAL") == status
    assert requests == [("wow_engineering_close_writer_epoch", {
        "p_incident_id": 1739, "p_owner_id": "github-actions:worker:123",
        "p_epoch": 7, "p_lease_group": "GLOBAL",
    })]


@pytest.mark.parametrize("response", [None, True, [], {}, {"status": "STARTED"}, {"status": "RELEASED"}])
def test_close_epoch_rejects_unknown_store_response(response, monkeypatch):
    store = SupabaseRpcStore("https://iczfhsmjrrafhvcpmqhr.supabase.co", "dummy", "iczfhsmjrrafhvcpmqhr")
    monkeypatch.setattr(store, "_rpc", lambda *args: response)
    with pytest.raises(FencingHold, match="LEASE_STORE_INVALID_RESPONSE"):
        store.close_epoch(1739, "github-actions:worker:123", 7, "GLOBAL")


@pytest.mark.parametrize("identity", [
    (True, "github-actions:worker:123", 7, "GLOBAL"),
    (1739, "github-actions:worker:123", True, "GLOBAL"),
    (1739, None, 7, "GLOBAL"), (1739, "github-actions:worker:123", 7, None),
    (1739, "github-actions:worker:123", 0, "GLOBAL"),
])
def test_close_epoch_invalid_identity_never_contacts_store(identity, monkeypatch):
    store = SupabaseRpcStore("https://iczfhsmjrrafhvcpmqhr.supabase.co", "dummy", "iczfhsmjrrafhvcpmqhr")
    monkeypatch.setattr(store, "_rpc", lambda *args: pytest.fail("unexpected RPC"))
    with pytest.raises(FencingHold, match="EPOCH_CLOSE_IDENTITY_INVALID"):
        store.close_epoch(*identity)


def test_writer_migration_has_no_postgres_invalid_regex_repetition_count():
    """PostgreSQL POSIX regex rejects repetition counts above 255 (#3376)."""
    import re
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[1] / "migrations" /
           "20261027_writer_mutation_fence_REVIEW_ONLY.sql").read_text()
    for low, high in re.findall(r"\{(\d+),(\d+)\}", sql):
        assert int(high) <= 255, f"invalid PostgreSQL repetition count {{{low},{high}}}"
    assert "p_owner_id ~ '^[A-Za-z0-9:._/-]+$'" in sql
    assert "length(p_owner_id) BETWEEN 8 AND 256" in sql
    assert "{8,256}" not in sql


def test_repair_push_loses_a_race_without_overwriting_the_other_push(tmp_path, monkeypatch):
    """The branch moves after the last check and before the push reaches GitHub.

    Real git against a local repository. The other push must survive, and the
    unresolved intent must stay readback-only: a second try sends nothing.
    """
    def git(cwd, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@e", *args],
                              cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    remote, ours, rival = (tmp_path / name for name in ("remote", "ours", "rival"))
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    subprocess.run(["git", "clone", "-q", str(remote), str(ours)], check=True, capture_output=True)
    branch = "wow-engineering/fenced-1739-1-claude-99-1"
    git(ours, "commit", "-q", "--allow-empty", "-m", "old")
    old = git(ours, "rev-parse", "HEAD")
    git(ours, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    subprocess.run(["git", "clone", "-q", "-b", branch, str(remote), str(rival)], check=True)
    git(rival, "commit", "-q", "--allow-empty", "-m", "rival")
    moved = git(rival, "rev-parse", "HEAD")
    git(ours, "commit", "-q", "--allow-empty", "-m", "repair")
    new = git(ours, "rev-parse", "HEAD")
    monkeypatch.chdir(ours)

    def head():
        return git(remote, "rev-parse", f"refs/heads/{branch}")

    pushes = []

    class Writer(GitHubAppWriter):
        def preflight(self, intent):
            assert head() in (old, moved)

        def _assert_local_push_target(self, intent):
            pushes.append(intent.sha)
            git(rival, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")

        def exact_readback(self, intent):
            return head() == intent.sha

    intent = replace(make(operation="PUSH_REF"), operation="REPAIR_REF", branch=branch,
                     sha=new, repair_pr=2158, repair_sha=old, draft=True)
    gateway = Gateway(Store(), Writer("token"))
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_OUTCOME_UNKNOWN"):
        gateway.deliver(intent)
    assert head() == moved
    with pytest.raises(FencingHold, match="GITHUB_MUTATION_RECONCILIATION_REQUIRED"):
        gateway.deliver(intent)
    assert head() == moved and pushes == [new]
