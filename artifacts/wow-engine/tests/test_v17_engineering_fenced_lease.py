"""Unit tests for the durable writer lease lifecycle controller."""
from __future__ import annotations

from unittest.mock import Mock

import pytest

import v17.engineering_fenced_lease as lease
from v17.engineering_fenced_writer import FencingHold

OWNER = "github-actions:402222:3:mutation-gateway"
BRANCH = "wow-engineering/fenced-1739-7-r402222-a3-openai"


class FakeStore:
    def __init__(self):
        self.base_url = "https://iczfhsmjrrafhvcpmqhr.supabase.co"
        self.key = "test-key"
        self.calls = []
        self.responses = {
            "wow_engineering_begin_writer_mutation": {"status": "DENIED"},
            "wow_engineering_bind_writer_branch": {"status": "DENIED"},
            "wow_engineering_close_writer_epoch": {"status": "DENIED"},
            "wow_engineering_confirm_writer_mutation": False,
            "wow_engineering_claim_writer_lease": {
                "ok": True, "incident_id": 1739, "owner_id": OWNER,
                "epoch": 7, "expires_at": "2099-01-01T00:00:00Z",
            },
            "wow_engineering_release_writer_lease": True,
        }

    def _rpc(self, name, payload):
        self.calls.append((name, payload))
        return self.responses[name]

    def close_epoch(self, incident, owner, epoch, group):
        self.calls.append(("close_epoch", (incident, owner, epoch, group)))
        return "DRAINED"


@pytest.fixture
def controller(monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(lease, "SupabaseRpcStore", lambda *args: store)
    api = lease.SupabaseLeaseController("https://iczfhsmjrrafhvcpmqhr.supabase.co", "key", "iczfhsmjrrafhvcpmqhr")
    monkeypatch.setattr(api, "_get", lambda table, query: [])
    return api, store


def test_preflight_requires_all_mutation_rpcs_and_closed_epoch_inventory(controller):
    api, store = controller
    assert api.preflight() == {"status": "READY", "released_rows": 0, "closed_epochs": 0}
    assert [name for name, _ in store.calls] == [
        "wow_engineering_begin_writer_mutation",
        "wow_engineering_bind_writer_branch",
        "wow_engineering_close_writer_epoch",
        "wow_engineering_confirm_writer_mutation",
    ]


def test_preflight_fails_closed_when_branch_bind_rpc_is_missing(controller):
    api, store = controller
    store.responses["wow_engineering_bind_writer_branch"] = None
    with pytest.raises(FencingHold, match="FENCED_MUTATION_SCHEMA_PREFLIGHT_INVALID"):
        api.preflight()


def test_preflight_rejects_unreconciled_legacy_release(controller, monkeypatch):
    api, _ = controller
    def get(table, query):
        if table == "wow_engineering_incident_writer_leases":
            return [{"incident_id":1739,"owner_id":OWNER,"epoch":7,"lease_group":"GLOBAL"}]
        return []
    monkeypatch.setattr(api, "_get", get)
    with pytest.raises(FencingHold, match="WRITER_LEGACY_EPOCHS_NOT_RECONCILED"):
        api.preflight()


def test_claim_reuses_same_live_epoch_for_same_source_run(controller, monkeypatch):
    api, store = controller
    row = {"incident_id":1739,"owner_id":OWNER,"epoch":7,"lease_group":"GLOBAL",
           "branch":"pending","state":"HELD","expires_at":"2099-01-01T00:00:00Z"}
    monkeypatch.setattr(api, "_lease_row", lambda incident: row)
    result = api.claim(1739, OWNER, "GLOBAL")
    assert result["epoch"] == 7 and result["branch"] == "pending" and result["reused"] is True
    assert not any(name == "wow_engineering_claim_writer_lease" for name, _ in store.calls)


def test_claim_denies_a_different_active_owner(controller, monkeypatch):
    api, _ = controller
    row = {"incident_id":1739,"owner_id":"github-actions:other:1:worker","epoch":7,
           "lease_group":"GLOBAL","branch":"pending","state":"HELD",
           "expires_at":"2099-01-01T00:00:00Z"}
    monkeypatch.setattr(api, "_lease_row", lambda incident: row)
    with pytest.raises(FencingHold, match="WRITER_LEASE_BUSY"):
        api.claim(1739, OWNER, "GLOBAL")


def test_expired_epoch_with_pending_mutation_is_not_released(controller, monkeypatch):
    api, store = controller
    row = {"incident_id":1739,"owner_id":"github-actions:old:1:worker","epoch":6,
           "lease_group":"GLOBAL","branch":"old","state":"HELD",
           "expires_at":"2000-01-01T00:00:00Z"}
    monkeypatch.setattr(api, "_lease_row", lambda incident: row)
    store.close_epoch = lambda *args: "DRAINING"
    with pytest.raises(FencingHold, match="WRITER_EXPIRED_EPOCH_DRAINING"):
        api.claim(1739, OWNER, "GLOBAL")
    assert not any(name == "wow_engineering_claim_writer_lease" for name, _ in store.calls)


def test_branch_bind_is_exact_and_returns_the_bound_branch(controller):
    api, store = controller
    store.responses["wow_engineering_bind_writer_branch"] = {"status":"BOUND","branch":BRANCH}
    receipt = {"incident_id":1739,"owner_id":OWNER,"epoch":7,"lease_group":"GLOBAL"}
    result = api.bind_branch(receipt, BRANCH)
    assert result["branch"] == BRANCH
    assert store.calls[-1] == ("wow_engineering_bind_writer_branch", {
        "p_incident_id":1739,"p_owner_id":OWNER,"p_epoch":7,"p_lease_group":"GLOBAL","p_branch":BRANCH,
    })


def test_branch_bind_rejects_epoch_mismatch_before_rpc(controller):
    api, store = controller
    receipt = {"incident_id":1739,"owner_id":OWNER,"epoch":7,"lease_group":"GLOBAL"}
    with pytest.raises(FencingHold, match="WRITER_BRANCH_BIND_IDENTITY_INVALID"):
        api.bind_branch(receipt, "wow-engineering/fenced-1739-8-r402222-a3-openai")
    assert not store.calls


def test_release_draining_keeps_lease_and_does_not_release(controller, monkeypatch):
    api, store = controller
    row = {"incident_id":1739,"owner_id":OWNER,"epoch":7,"lease_group":"GLOBAL",
           "branch":BRANCH,"state":"HELD","expires_at":"2099-01-01T00:00:00Z"}
    monkeypatch.setattr(api, "_lease_row", lambda incident: row)
    store.close_epoch = lambda *args: "DRAINING"
    receipt = {"incident_id":1739,"owner_id":OWNER,"epoch":7,"lease_group":"GLOBAL"}
    assert api.release(receipt) == "DRAINING"
    assert not any(name == "wow_engineering_release_writer_lease" for name, _ in store.calls)


def test_release_closes_then_releases_and_reads_back(controller, monkeypatch):
    api, store = controller
    held = {"incident_id":1739,"owner_id":OWNER,"epoch":7,"lease_group":"GLOBAL",
            "branch":BRANCH,"state":"HELD","expires_at":"2099-01-01T00:00:00Z"}
    released = {**held,"state":"RELEASED"}
    rows = iter([held,released])
    monkeypatch.setattr(api, "_lease_row", lambda incident: next(rows))
    receipt = {"incident_id":1739,"owner_id":OWNER,"epoch":7,"lease_group":"GLOBAL"}
    assert api.release(receipt) == "RELEASED"
    assert ("wow_engineering_release_writer_lease", {
        "p_incident_id":1739,"p_owner_id":OWNER,"p_epoch":7,
    }) in store.calls
