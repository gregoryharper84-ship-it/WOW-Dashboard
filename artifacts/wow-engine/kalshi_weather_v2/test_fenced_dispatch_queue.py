from __future__ import annotations

from types import SimpleNamespace

import pytest

from kalshi_weather_v2.dispatch_queue import (
    DispatchLeaseLost,
    claim_next_dispatch,
    finish_dispatch,
)


class _Rpc:
    def __init__(self, data):
        self.data = data

    def execute(self):
        return SimpleNamespace(data=self.data)


class _Client:
    def __init__(self, claim_rows=None, finish_result=True):
        self.claim_rows = claim_rows or []
        self.finish_result = finish_result
        self.calls = []

    def rpc(self, name, params):
        self.calls.append((name, params))
        if name == "claim_wow_kalshi_weather_collection_dispatch":
            return _Rpc(self.claim_rows)
        if name == "finish_wow_kalshi_weather_collection_dispatch":
            return _Rpc(self.finish_result)
        raise AssertionError(f"unexpected RPC: {name}")

    def table(self, _name):
        raise AssertionError("queue writes must use atomic RPCs, not PostgREST updates")


def test_claim_returns_owner_token_and_expiry_from_atomic_rpc():
    client = _Client(
        claim_rows=[
            {
                "dispatch_id": 41,
                "scheduled_slot": "2026-12-01T12:00:00Z",
                "attempts": 1,
                "lease_owner": "worker-a",
                "fencing_token": 9001,
                "lease_expires_at": "2026-12-01T12:15:00Z",
            }
        ]
    )
    lease = claim_next_dispatch(lambda: client, worker_id="worker-a")
    assert lease.dispatch_id == 41
    assert lease.worker_id == "worker-a"
    assert lease.fencing_token == 9001
    assert lease.attempts == 1
    assert client.calls[0][0] == "claim_wow_kalshi_weather_collection_dispatch"
    assert client.calls[0][1]["p_worker_id"] == "worker-a"


def test_claim_rejects_malformed_or_wrong_owner_lease():
    client = _Client(
        claim_rows=[
            {
                "dispatch_id": 41,
                "scheduled_slot": "2026-12-01T12:00:00Z",
                "attempts": 1,
                "lease_owner": "worker-b",
                "fencing_token": 9001,
                "lease_expires_at": "2026-12-01T12:15:00Z",
            }
        ]
    )
    with pytest.raises(ValueError, match="LEASE_IDENTITY_MISMATCH"):
        claim_next_dispatch(lambda: client, worker_id="worker-a")


def test_finish_uses_atomic_owner_token_and_expiry_checked_rpc():
    client = _Client(finish_result=True)
    accepted = finish_dispatch(
        lambda: client,
        dispatch_id=41,
        worker_id="worker-a",
        fencing_token=9001,
        status="COMPLETED",
        result={"samples_captured": 1, "can_execute": False},
    )
    assert accepted is True
    name, params = client.calls[0]
    assert name == "finish_wow_kalshi_weather_collection_dispatch"
    assert params["p_dispatch_id"] == 41
    assert params["p_worker_id"] == "worker-a"
    assert params["p_fencing_token"] == 9001
    assert params["p_status"] == "COMPLETED"


def test_expired_worker_cannot_finish_after_new_worker_reclaims_lease():
    # Worker B has already reclaimed this dispatch with a newer token.
    client = _Client(finish_result=False)
    with pytest.raises(DispatchLeaseLost) as exc:
        finish_dispatch(
            lambda: client,
            dispatch_id=41,
            worker_id="worker-a",
            fencing_token=9001,
            status="COMPLETED",
        )
    assert exc.value.code == "LEASE_LOST"


def test_finish_rejects_invalid_terminal_status_before_rpc():
    client = _Client(finish_result=True)
    with pytest.raises(ValueError, match="DISPATCH_STATUS_INVALID"):
        finish_dispatch(
            lambda: client,
            dispatch_id=41,
            worker_id="worker-a",
            fencing_token=9001,
            status="CLAIMED",
        )
    assert client.calls == []
