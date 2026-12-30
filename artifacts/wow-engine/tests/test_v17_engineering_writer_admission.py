"""Fail-closed canonical writer admission and receipt tests."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest
import yaml

from v17 import engineering_writer_admission as admission
from v17.engineering_fenced_writer import (
    REPO, FencingHold, GitHubAppWriter, OrphanedIntent,
)


ROOT = Path(__file__).resolve().parents[3]
OWNER = "github-actions:401111:2:wow-v17-chatgpt-engineering-worker"
SERVICE_SECRET = "$" + "{{ secrets.SUPABASE_SERVICE_ROLE_KEY || secrets.SUPABASE_SERVICE_KEY }}"


class Store:
    """In-memory model of the canonical close-then-release SQL semantics."""

    def __init__(self, leases=None):
        self.leases = leases if leases is not None else {
            1740: {"owner_id": OWNER, "epoch": 1, "lease_group": "GLOBAL",
                   "closed": False, "released": False}}
        self.calls = []

    def claim_writer_lease(self, incident_id, owner_id, group):
        self.calls.append(("claim", incident_id, owner_id, group))
        row = self.leases.get(incident_id)
        if row and not row.get("released"):
            raise FencingHold("LEASE_BUSY")
        row = {"owner_id": owner_id, "epoch": (row["epoch"] + 1 if row else 1),
               "lease_group": group, "closed": False, "released": False}
        self.leases[incident_id] = row
        return {"incident_id": incident_id, "owner_id": owner_id, "epoch": row["epoch"]}

    def _match(self, incident_id, owner_id, epoch):
        row = self.leases.get(incident_id)
        if row and row["owner_id"] == owner_id and row["epoch"] == epoch:
            return row
        return None

    def check_writer_lease(self, incident_id, owner_id, epoch):
        row = self._match(incident_id, owner_id, epoch)
        return bool(row and not row["closed"] and not row["released"])

    def renew_writer_lease(self, incident_id, owner_id, epoch, ttl):
        return self.check_writer_lease(incident_id, owner_id, epoch)

    def close_epoch(self, incident_id, owner_id, epoch, group):
        self.calls.append(("close", incident_id))
        row = self._match(incident_id, owner_id, epoch)
        if not row or row["lease_group"] != group:
            return "DENIED"
        row["closed"] = True
        return "DRAINED"

    def release_writer_lease(self, incident_id, owner_id, epoch):
        self.calls.append(("release", incident_id))
        row = self._match(incident_id, owner_id, epoch)
        if not row:
            return False
        if row["released"]:
            return True
        if not row["closed"]:
            return False
        row["released"] = True
        return True


def _held_lease(owner=OWNER, epoch=1, group="GLOBAL"):
    return {"owner_id": owner, "epoch": epoch, "lease_group": group,
            "closed": False, "released": False}


def _receipt(path, rows):
    path.write_text(json.dumps(rows, sort_keys=True) + "\n", encoding="utf-8")


def test_claim_rolls_back_partial_claims_through_closed_epoch(tmp_path):
    store = Store()
    path = tmp_path / "lease.json"
    with pytest.raises(FencingHold, match="LEASE_BUSY"):
        admission.claim([1739, 1740], OWNER, "GLOBAL", path, store=store)
    assert not path.exists()
    assert store.leases[1739]["closed"] is True
    assert store.leases[1739]["released"] is True
    assert store.leases[1740]["released"] is False
    assert store.calls[-2:] == [("close", 1739), ("release", 1739)]


def test_claim_rollback_leaves_lease_held_if_epoch_cannot_close(tmp_path):
    class Draining(Store):
        def close_epoch(self, incident_id, owner_id, epoch, group):
            self.calls.append(("close", incident_id))
            return "DRAINING"
    store = Draining()
    path = tmp_path / "lease.json"
    with pytest.raises(FencingHold, match="LEASE_BUSY"):
        admission.claim([1739, 1740], OWNER, "GLOBAL", path, store=store)
    assert not path.exists()
    assert store.leases[1739]["released"] is False
    assert ("release", 1739) not in store.calls


def test_claim_rolls_back_when_store_returns_mismatched_owner(tmp_path):
    class BadOwner(Store):
        def claim_writer_lease(self, incident_id, owner_id, group):
            lease = super().claim_writer_lease(incident_id, owner_id, group)
            return {**lease, "owner_id": "github-actions:9:1:wow-v17-claude-engineering-worker"}

    store = BadOwner(leases={})
    path = tmp_path / "lease.json"
    with pytest.raises(FencingHold, match="LEASE_STORE_INVALID_RESPONSE"):
        admission.claim([1739], OWNER, "GLOBAL", path, store=store)
    assert not path.exists()
    assert store.leases[1739]["closed"] is True
    assert store.leases[1739]["released"] is True


def test_claim_refuses_existing_receipt_and_invalid_identity(tmp_path):
    store = Store()
    path = tmp_path / "lease.json"
    path.write_text("[]")
    with pytest.raises(admission.AdmissionError, match="RECEIPT_ALREADY_EXISTS"):
        admission.claim([1739], OWNER, "GLOBAL", path, store=store)
    with pytest.raises(admission.AdmissionError, match="CLAIM_INVALID"):
        admission.claim([1739], "manual:other", "GLOBAL", tmp_path / "other.json", store=store)
    with pytest.raises(admission.AdmissionError, match="CLAIM_INVALID"):
        admission.claim([], OWNER, "GLOBAL", tmp_path / "empty.json", store=store)
    with pytest.raises(admission.AdmissionError, match="CLAIM_INVALID"):
        admission.claim([1739], OWNER, "unknown", tmp_path / "group.json", store=store)
    with pytest.raises(admission.AdmissionError, match="CLAIM_INVALID"):
        admission.claim([True], OWNER, "GLOBAL", tmp_path / "bool.json", store=store)


def test_claim_gate_renew_and_release_roundtrip(tmp_path):
    store = Store(leases={})
    path = tmp_path / "lease.json"
    held = admission.claim([1739], OWNER, "GLOBAL", path, store=store)
    assert held == [{"incident_id": 1739, "owner_id": OWNER, "epoch": 1,
                     "lease_group": "GLOBAL"}]
    assert json.loads(path.read_text())[0]["epoch"] == 1
    admission.gate(path, store=store, incident_id=1739, expected_owner=OWNER)
    admission.renew(path, store=store, expected_owner=OWNER)
    admission.release(path, store=store, expected_owner=OWNER)
    assert not path.exists()
    assert store.leases[1739]["released"] is True


def test_renew_asks_for_the_longest_lease_once_and_fails_closed_when_lost(tmp_path):
    store = Store(leases={})
    path = tmp_path / "lease.json"
    admission.claim([1739], OWNER, "GLOBAL", path, store=store)
    calls = []
    original = store.renew_writer_lease
    store.renew_writer_lease = lambda *args: calls.append(args) or original(*args)
    admission.renew(path, store=store, expected_owner=OWNER)
    assert calls == [(1739, OWNER, 1, 1800)]
    store.leases[1739]["epoch"] = 2
    with pytest.raises(admission.AdmissionError, match="LEASE_LOST:1739"):
        admission.renew(path, store=store, expected_owner=OWNER)


def test_gate_fails_closed_after_lost_or_closed_epoch(tmp_path):
    store = Store(leases={})
    path = tmp_path / "lease.json"
    admission.claim([1739], OWNER, "GLOBAL", path, store=store)
    store.leases[1739]["epoch"] = 2
    with pytest.raises(admission.AdmissionError, match="LEASE_LOST:1739"):
        admission.gate(path, store=store)
    store.leases[1739]["epoch"] = 1
    assert store.close_epoch(1739, OWNER, 1, "GLOBAL") == "DRAINED"
    with pytest.raises(admission.AdmissionError, match="LEASE_LOST:1739"):
        admission.gate(path, store=store)


def test_gate_binds_incident_and_owner_to_receipt(tmp_path):
    store = Store(leases={})
    path = tmp_path / "lease.json"
    admission.claim([1739], OWNER, "GLOBAL", path, store=store)
    with pytest.raises(admission.AdmissionError, match="INCIDENT_MISMATCH:1740"):
        admission.gate(path, store=store, incident_id=1740)
    with pytest.raises(admission.AdmissionError, match="RECEIPT_INVALID"):
        admission.gate(path, store=store, expected_owner="github-actions:401111:2:wow-v17-claude-engineering-worker")
    with pytest.raises(admission.AdmissionError, match="GATE_INVALID"):
        admission.gate(path, store=store, incident_id=True)


def test_receipt_rejects_missing_or_invalid_group_and_owner(tmp_path):
    path = tmp_path / "lease.json"
    for rows in (
        [{"incident_id": 1739, "owner_id": OWNER, "epoch": 1}],
        [{"incident_id": 1739, "owner_id": OWNER, "epoch": 1, "lease_group": "ENGINEERING"}],
        [{"incident_id": 1739, "owner_id": "manual:operator", "epoch": 1, "lease_group": "GLOBAL"}],
        [{"incident_id": True, "owner_id": OWNER, "epoch": 1, "lease_group": "GLOBAL"}],
        [{"incident_id": 1739, "owner_id": OWNER, "epoch": 1, "lease_group": "GLOBAL"},
         {"incident_id": 1739, "owner_id": OWNER, "epoch": 2, "lease_group": "GLOBAL"}],
    ):
        _receipt(path, rows)
        with pytest.raises(admission.AdmissionError, match="RECEIPT_INVALID"):
            admission.gate(path, store=Store())


def test_release_drains_all_epochs_before_releasing_any(tmp_path):
    class DrainingSecond(Store):
        def __init__(self):
            super().__init__({1739: _held_lease(), 1740: _held_lease()})
            self.allow_second = False

        def close_epoch(self, incident_id, owner_id, epoch, group):
            self.calls.append(("close", incident_id))
            if incident_id == 1740 and not self.allow_second:
                return "DRAINING"
            row = self._match(incident_id, owner_id, epoch)
            if not row or row["lease_group"] != group:
                return "DENIED"
            row["closed"] = True
            return "DRAINED"

    store = DrainingSecond()
    path = tmp_path / "lease.json"
    _receipt(path, [
        {"incident_id": 1739, "owner_id": OWNER, "epoch": 1, "lease_group": "GLOBAL"},
        {"incident_id": 1740, "owner_id": OWNER, "epoch": 1, "lease_group": "GLOBAL"},
    ])
    with pytest.raises(admission.AdmissionError, match="NOT_DRAINED:1740:DRAINING"):
        admission.release(path, store=store)
    assert store.leases[1739]["released"] is False
    assert store.leases[1740]["released"] is False
    assert not any(call[0] == "release" for call in store.calls)
    assert path.exists()
    store.allow_second = True
    admission.release(path, store=store)
    assert store.leases[1739]["released"] is True
    assert store.leases[1740]["released"] is True
    assert not path.exists()


def test_release_retry_completes_after_partial_release_failure(tmp_path):
    class FailSecondOnce(Store):
        def __init__(self):
            super().__init__({1739: _held_lease(), 1740: _held_lease()})
            self.failed = False

        def release_writer_lease(self, incident_id, owner_id, epoch):
            if incident_id == 1740 and not self.failed:
                self.failed = True
                return False
            return super().release_writer_lease(incident_id, owner_id, epoch)

    store = FailSecondOnce()
    path = tmp_path / "lease.json"
    _receipt(path, [
        {"incident_id": 1739, "owner_id": OWNER, "epoch": 1, "lease_group": "GLOBAL"},
        {"incident_id": 1740, "owner_id": OWNER, "epoch": 1, "lease_group": "GLOBAL"},
    ])
    with pytest.raises(admission.AdmissionError, match="LEASE_RELEASE_REJECTED:1740"):
        admission.release(path, store=store)
    assert store.leases[1739]["released"] is True
    assert store.leases[1740]["released"] is False
    assert path.exists()
    admission.release(path, store=store)
    assert store.leases[1740]["released"] is True
    assert not path.exists()


def test_release_without_receipt_is_a_noop(tmp_path):
    admission.release(tmp_path / "missing.json", store=Store())


def test_chatgpt_worker_admission_runs_trusted_copy_and_binds_incident():
    path = ROOT / ".github/workflows/wow-v17-chatgpt-engineering-worker.yml"
    flow = yaml.safe_load(path.read_text())
    jobs = flow["jobs"]
    assert list(jobs) == ["admit", "multi-agent-engineering", "deliver"]
    text = path.read_text()
    admit = {step["name"]: step for step in jobs["admit"]["steps"]}
    claim = admit["Claim canonical writer admission lease"]
    assert claim["if"] == "steps.dispatch.outputs.restoration != ''"
    assert "install -d -m 0700 \"$RUNNER_TEMP/wow-writer-admission\"" in claim["run"]
    assert "agent_identity_policy.py" in claim["run"]
    assert 'test "$(git rev-parse HEAD)" = "$GITHUB_SHA"' in claim["run"]
    assert '--incidents "$RESTORATION"' in claim["run"]
    assert "--owner" not in claim["run"]
    assert "python artifacts/wow-engine/v17/engineering_writer_admission.py" not in text
    assert text.count('engineering_writer_admission.py" claim') == 1
    assert text.count('engineering_writer_admission.py" release') == 1
    assert text.count('engineering_writer_admission.py" renew') == 0
    agents = json.dumps(jobs["multi-agent-engineering"])
    assert "SUPABASE" not in agents and "wow-engineering-token" not in agents
    deliver = {step["name"]: step for step in jobs["deliver"]["steps"]}
    for name in ("Deliver the exact implementation commit", "Open governed engineering PR"):
        step = deliver[name]
        assert "engineering_fenced_mutation_cli.py" in step["run"]
        assert "python -I" in step["run"]
        assert step["env"]["WOW_CAN_EXECUTE"] == "false"
        assert step["env"]["APP_TOKEN"] == "${{ steps.eng_token.outputs.token }}"
    assert "--repo-dir" in deliver["Deliver the exact implementation commit"]["run"]
    assert 'cd "$RUNNER_TEMP/wow-delivery-repository"' not in text
    release = deliver["Release canonical writer admission lease"]
    assert release["if"] == "always()"
    guard = next(step["run"] for step in jobs["multi-agent-engineering"]["steps"]
                 if step["name"] == "Normalize Implementation result")
    assert '(cd "$RUNNER_TEMP/wow-writer-admission"' in guard
    assert "sys.path.insert" not in guard
    assert "engineering_fenced_mutation_cli.py" not in guard


def test_claude_worker_gives_the_agent_job_nothing_it_could_write_with():
    """The boundary of #3376: agent code and write credentials never share a machine.

    A step boundary is not enough. Agents can run Python, so they can read the
    runner process, and that process holds every secret the job references.
    """
    path = ROOT / ".github/workflows/wow-v17-claude-engineering-worker.yml"
    flow = yaml.safe_load(path.read_text())
    jobs = flow["jobs"]
    assert list(jobs) == ["admit", "multi-agent-engineering", "deliver"]
    agents = jobs["multi-agent-engineering"]
    text = json.dumps(agents)
    assert set(re.findall(r"secrets[.\[]+['\"]?(\w+)", text)) == {
        "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"}
    assert "wow-engineering-token" not in text and "eng_token" not in text
    # Its own GitHub token is the workflow default, and that can only read.
    assert "permissions" not in agents
    assert flow["permissions"] and set(flow["permissions"].values()) == {"read"}
    assert "secrets: inherit" not in path.read_text()
    runs_agent_code = [(name, step["name"]) for name, job in jobs.items() for step in job["steps"]
                       if str(step.get("uses", "")).endswith("-agent") or "pytest" in step.get("run", "")]
    assert {job for job, _ in runs_agent_code} == {"multi-agent-engineering"}
    assert len(runs_agent_code) == 9
    for name in ("admit", "deliver"):
        assert jobs[name]["permissions"] == {
            "actions": "read", "checks": "read", "contents": "read",
            "issues": "write", "pull-requests": "read"}
        # A cache is writable by the agent job, so trusted jobs restore none.
        assert '"cache' not in json.dumps(jobs[name]) and "actions/cache" not in json.dumps(jobs[name])


def test_claude_delivery_job_treats_the_agent_job_as_data():
    path = ROOT / ".github/workflows/wow-v17-claude-engineering-worker.yml"
    deliver = yaml.safe_load(path.read_text())["jobs"]["deliver"]
    steps = {step["name"]: step for step in deliver["steps"]}
    names = list(steps)
    # One reader of the raw answers; every other step sees the checked copies.
    raw = [name for name, step in steps.items()
           if "needs.multi-agent-engineering.outputs" in json.dumps(step)]
    assert raw == ["Validate the agent job answers"]
    assert names.index(raw[0]) < names.index("Mint wow-engineering App token")
    for name, step in steps.items():
        # Expressions are pasted into the script before the shell parses it.
        assert "${{" not in step.get("run", ""), name
    assert deliver["if"].startswith("always() && ")
    push = steps["Deliver the exact implementation commit"]["run"]
    order = [push.index(part) for part in (
        "CLAUDE_REPAIR_HEAD_MOVED", "verify-evidence", 'engineering_trusted_delivery.py" import',
        'engineering_writer_admission.py" resume', 'engineering_fenced_mutation_cli.py"')]
    assert order == sorted(order)
    for forbidden in ("git checkout", "git switch", "git merge", "git push", "PYTHONPATH"):
        assert forbidden not in push
    download = steps["Receive the implementation commit"]["with"]["path"]
    assert download == "${{ runner.temp }}/wow-delivery"
    for name in ("Deliver the exact implementation commit", "Open governed engineering PR"):
        env = steps[name]["env"]
        assert env["APP_TOKEN"] == "${{ steps.eng_token.outputs.token }}"
        assert env["GH_TOKEN"] == "${{ github.token }}"
        assert env["SUPABASE_SERVICE_ROLE_KEY"] == SERVICE_SECRET
        assert (env["WOW_CAN_EXECUTE"], env["WOW_DRY_RUN_ONLY"]) == ("false", "true")
        assert "--expected-incident " in steps[name]["run"]
    release = steps["Release canonical writer admission lease"]
    assert release["if"] == "always()"
    assert names.index("Restore canonical writer lease receipt") < names.index(release["name"])
    # An earlier failure in this job must not leave the lease held.
    assert steps["Restore canonical writer lease receipt"]["if"] == (
        "always() && needs.admit.outputs.writer_lease_receipt != ''")


def test_claude_lease_receipt_travels_as_a_job_output():
    path = ROOT / ".github/workflows/wow-v17-claude-engineering-worker.yml"
    jobs = yaml.safe_load(path.read_text())["jobs"]
    admit = {step["name"]: step for step in jobs["admit"]["steps"]}
    claim = admit["Claim canonical writer admission lease"]
    assert claim["if"] == "steps.dispatch.outputs.restoration != ''"
    assert 'test "$(git rev-parse HEAD)" = "$GITHUB_SHA"' in claim["run"]
    assert '--incidents "$RESTORATION"' in claim["run"] and "--owner" not in claim["run"]
    assert jobs["admit"]["outputs"]["writer_lease_receipt"] == "${{ steps.writer_lease.outputs.receipt }}"
    restore = next(s for s in jobs["deliver"]["steps"]
                   if s["name"] == "Restore canonical writer lease receipt")
    assert restore["env"] == {"LEASE_RECEIPT": "${{ needs.admit.outputs.writer_lease_receipt }}"}
    assert "umask 077" in restore["run"]
    text = path.read_text()
    for action in ("claim", "resume", "release"):
        assert text.count(f'engineering_writer_admission.py" {action}') == 1
    assert 'engineering_writer_admission.py" renew' not in text


def test_adoption_workflow_passes_service_key_fallback_and_dry_run_env():
    workflow = yaml.safe_load((ROOT / ".github/workflows/wow-v17-engineering-auto-repair.yml").read_text())
    steps = workflow["jobs"]["adopt-reviewed-owner-source"]["steps"]
    integrate = next(step for step in steps
                     if "engineering_authorized_adoption.py integrate" in step.get("run", ""))
    assert integrate["env"]["SUPABASE_SERVICE_ROLE_KEY"] == SERVICE_SECRET
    assert integrate["env"]["WOW_ENGINEERING_LEASE_GROUP"] == "GLOBAL"
    assert integrate["env"]["WOW_CAN_EXECUTE"] == "false"
    assert integrate["env"]["WOW_DRY_RUN_ONLY"] == "true"


def test_canonical_owner_requires_exact_run_identity_and_trusted_workflow():
    env = {"GITHUB_RUN_ID": "401111", "GITHUB_RUN_ATTEMPT": "2",
           "GITHUB_WORKFLOW": "wow-v17-claude-engineering-worker"}
    assert admission.canonical_owner(env) == OWNER.replace("chatgpt", "claude")
    for workflow in admission.TRUSTED_WORKFLOWS:
        assert admission.canonical_owner({**env, "GITHUB_WORKFLOW": workflow}).endswith(workflow)
    for bad in ({}, {"GITHUB_RUN_ID": "x", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_WORKFLOW": "wow-v17-claude-engineering-worker"},
                {"GITHUB_RUN_ID": "1", "GITHUB_RUN_ATTEMPT": "11", "GITHUB_WORKFLOW": "wow-v17-claude-engineering-worker"},
                {"GITHUB_RUN_ID": "1", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_WORKFLOW": ""},
                {**env, "GITHUB_WORKFLOW": "untrusted-workflow"}):
        with pytest.raises(admission.AdmissionError, match="IDENTITY_INVALID"):
            admission.canonical_owner(bad)


class ExpiringStore(Store):
    """Adds expiry: an expired lease cannot renew but still blocks takeover."""

    def renew_writer_lease(self, incident_id, owner_id, epoch, ttl):
        row = self._match(incident_id, owner_id, epoch)
        return (super().renew_writer_lease(incident_id, owner_id, epoch, ttl)
                and not row.get("expired"))

    def lease_held_and_open(self, incident_id, owner_id, epoch):
        return super().check_writer_lease(incident_id, owner_id, epoch)


def _one(epoch=1):
    return [{"incident_id": 1739, "owner_id": OWNER, "epoch": epoch, "lease_group": "GLOBAL"}]


def test_resume_keeps_a_live_lease(tmp_path):
    path, store = tmp_path / "lease.json", ExpiringStore({1739: _held_lease()})
    _receipt(path, _one())
    admission.resume(path, store=store, expected_owner=OWNER)
    assert json.loads(path.read_text()) == _one()
    assert store.calls == []


def test_resume_replaces_its_own_expired_lease_with_a_new_epoch(tmp_path):
    path = tmp_path / "lease.json"
    store = ExpiringStore({1739: {**_held_lease(), "expired": True}})
    _receipt(path, _one())
    admission.resume(path, store=store, expected_owner=OWNER)
    assert json.loads(path.read_text()) == _one(epoch=2)
    assert [c[0] for c in store.calls] == ["close", "release", "claim"]
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("row", [
    {**_held_lease(), "closed": True},                       # an operator ended this epoch
    {**_held_lease(), "closed": True, "released": True},
    _held_lease(owner="github-actions:9:1:wow-v17-claude-engineering-worker", epoch=2),
])
def test_resume_never_reclaims_a_lease_that_was_ended_or_taken(tmp_path, row):
    path, store = tmp_path / "lease.json", ExpiringStore({1739: row})
    _receipt(path, _one())
    with pytest.raises(admission.AdmissionError, match="LEASE_LOST:1739"):
        admission.resume(path, store=store, expected_owner=OWNER)
    assert store.calls == []


def test_resume_refuses_while_an_earlier_write_is_unresolved(tmp_path):
    class Draining(ExpiringStore):
        def close_epoch(self, *args):
            super().close_epoch(*args)
            return "DRAINING"
    path = tmp_path / "lease.json"
    store = Draining({1739: {**_held_lease(), "expired": True}})
    _receipt(path, _one())
    with pytest.raises(admission.AdmissionError, match="WRITER_EPOCH_NOT_DRAINED:1739:DRAINING"):
        admission.resume(path, store=store, expected_owner=OWNER)
    assert not any(c[0] == "claim" for c in store.calls)


def test_resume_drops_the_receipt_when_another_writer_wins(tmp_path):
    """Nothing is held afterwards, so the release step must have nothing to do."""
    class Busy(ExpiringStore):
        def claim_writer_lease(self, *args):
            raise FencingHold("LEASE_BUSY")
    path = tmp_path / "lease.json"
    store = Busy({1739: {**_held_lease(), "expired": True}})
    _receipt(path, _one())
    with pytest.raises(FencingHold, match="LEASE_BUSY"):
        admission.resume(path, store=store, expected_owner=OWNER)
    assert store.leases[1739]["released"] is True
    assert not path.exists()


@pytest.mark.parametrize("lease,closed,expected", [
    ([{"incident_id": 1739}], [], True),
    ([{"incident_id": 1739}], [{"epoch": 4}], False),
    ([], [], False),
])
def test_store_reads_whether_an_exact_lease_is_still_open(monkeypatch, lease, closed, expected):
    from v17.engineering_fenced_writer import SupabaseRpcStore
    project = "a" * 20
    store = SupabaseRpcStore(f"https://{project}.supabase.co", "k", project)
    seen = []

    def select(table, query):
        seen.append((table, query))
        return lease if table.endswith("writer_leases") else closed
    monkeypatch.setattr(store, "_select", select)
    assert store.lease_held_and_open(1739, OWNER, 4) is expected
    assert seen[0][1] == {"incident_id": "eq.1739", "owner_id": f"eq.{OWNER}",
                          "epoch": "eq.4", "state": "eq.HELD", "select": "incident_id"}
    monkeypatch.setattr(store, "_select", lambda *a: {"message": "x"})
    with pytest.raises(FencingHold, match="LEASE_STORE_INVALID_RESPONSE"):
        store.lease_held_and_open(1739, OWNER, 4)


def _orphan_row(**changes):
    row = {"mutation_id": "6f1f3a52-8f0b-4b6e-9a53-0f6f4f0f3a11", "incident_id": 1739,
           "owner_id": OWNER, "epoch": 4, "lease_group": "GLOBAL", "operation": "PUSH_REF",
           "branch": "wow-engineering/fenced-1739-4-abcdefgh", "sha": "a" * 40,
           "payload_digest": hashlib.sha256(b"").hexdigest(), "source_pr": None,
           "source_sha": "", "draft": True, "repair_pr": None, "repair_sha": ""}
    return {**row, **changes}


class OrphanStore:
    def __init__(self, *rows):
        self.rows, self.confirmed = rows, []

    def orphaned_mutations(self):
        return [OrphanedIntent.from_row(row) for row in self.rows]

    def confirm(self, intent):
        self.confirmed.append((intent.owner_id, intent.epoch, intent.digest))
        return True


class Reader:
    """Exposes readback only, so any write attempt raises AttributeError."""

    def __init__(self, proven):
        self.proven = proven

    def exact_readback(self, intent):
        return self.proven


def test_recover_confirms_dead_run_write_under_its_original_identity():
    store = OrphanStore(_orphan_row())
    result = admission.recover_orphans(store=store, reader=Reader(True), env={})
    assert len(result["confirmed"]) == 1 and result["unresolved"] == []
    assert store.confirmed == [(OWNER, 4, _orphan_row()["payload_digest"])]


def test_recover_without_proof_leaves_intent_pending():
    store = OrphanStore(_orphan_row())
    result = admission.recover_orphans(store=store, reader=Reader(False), env={})
    assert result["confirmed"] == [] and len(result["unresolved"]) == 1
    assert store.confirmed == []


def test_recover_needs_no_github_credential_when_nothing_is_orphaned():
    assert admission.recover_orphans(store=OrphanStore(), env={}) == {
        "confirmed": [], "unresolved": []}
    with pytest.raises(FencingHold, match="GITHUB_WRITER_TOKEN_MISSING"):
        admission.recover_orphans(store=OrphanStore(_orphan_row()), env={})


@pytest.mark.parametrize("changes", [
    {"payload_digest": "short"}, {"payload_digest": None}, {"sha": "main"},
    {"branch": "main"}, {"operation": "DELETE_REF"}, {"epoch": 0},
])
def test_recover_rejects_malformed_store_rows(changes):
    with pytest.raises(FencingHold):
        admission.recover_orphans(
            store=OrphanStore(_orphan_row(**changes)), reader=Reader(True), env={})


@pytest.mark.parametrize("body,proven", [("exact body", True), ("edited body", False)])
def test_orphaned_pr_readback_binds_the_stored_body_digest(monkeypatch, body, proven):
    row = _orphan_row(operation="CREATE_PR",
                      payload_digest=hashlib.sha256(b"exact body").hexdigest())
    ref = {"ref": "refs/heads/" + row["branch"], "object": {"sha": row["sha"]}}
    pr = {"state": "open", "body": body, "draft": True,
          "user": {"login": "wow-engineering[bot]"},
          "head": {"sha": row["sha"], "ref": row["branch"], "repo": {"full_name": REPO}},
          "base": {"ref": "main"}}
    writer = GitHubAppWriter("read-only")

    def call(method, path, payload=None):
        assert method == "GET" and payload is None
        return ref if "/git/ref/" in path else [pr]

    monkeypatch.setattr(writer, "_call", call)
    assert writer.exact_readback(OrphanedIntent.from_row(row)) is proven


@pytest.mark.parametrize("provider", ["chatgpt", "claude"])
def test_worker_claim_step_can_read_github_for_orphan_recovery(provider):
    text = (ROOT / f".github/workflows/wow-v17-{provider}-engineering-worker.yml").read_text()
    steps = [step for job in yaml.safe_load(text)["jobs"].values()
             for step in job.get("steps", [])
             if step.get("name") == "Claim canonical writer admission lease"]
    assert len(steps) == 1
    assert steps[0]["env"]["GH_TOKEN"] == "$" + "{{ github.token }}"


def test_orphan_recovery_blocks_lease_group_until_exact_github_readback_confirms():
    store = OrphanStore(_orphan_row())
    blocked = admission.recover_orphans(store=store, reader=Reader(False), env={})
    assert blocked["confirmed"] == [] and blocked["unresolved"]
    assert store.confirmed == []
    confirmed = admission.recover_orphans(store=store, reader=Reader(True), env={})
    assert confirmed["unresolved"] == [] and len(confirmed["confirmed"]) == 1
    assert store.confirmed == [(OWNER, 4, _orphan_row()["payload_digest"])]
