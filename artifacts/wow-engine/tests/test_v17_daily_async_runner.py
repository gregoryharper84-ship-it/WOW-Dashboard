import asyncio
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI

import v17.daily_async_runtime as daily_async_runtime
from v17.daily_async_runtime import (
    AsyncDailySubmitRequest,
    _read,
    _submit,
    install_daily_async_routes,
)


MIGRATION = (
    Path(__file__).parents[1] / "migrations" / "20260921_v17_daily_async_runs.sql"
).read_text()
SCOPE_MIGRATION = (
    Path(__file__).parents[1] / "migrations" / "20261220_v17_daily_async_scope_worker_contract.sql"
).read_text()


class _Result:
    def __init__(self, data):
        self.data = data


class _Rpc:
    def __init__(self, data):
        self.data = data
    def execute(self):
        return _Result(self.data)


class _Table:
    def __init__(self, rows):
        self.rows = rows
        self.payload = None
        self.run_id = None

    def insert(self, payload):
        self.payload = dict(payload)
        return self

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, field, value):
        if field == "run_id":
            self.run_id = value
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def execute(self):
        if self.payload is not None:
            self.rows.append(dict(self.payload))
            return _Result([self.payload])
        return _Result([row for row in self.rows if row.get("run_id") == self.run_id])


class _Db:
    def __init__(self):
        self.rows = []

    def table(self, name):
        assert name == "wow_v17_daily_async_runs"
        return _Table(self.rows)


def _auth():
    return None


def test_submit_persists_queued_run_with_execution_disabled():
    db = _Db()
    req = AsyncDailySubmitRequest(
        requested_slate_date="2026-09-21",
        requested_timezone="America/Chicago",
        lanes=["PROPS", "MONEYLINE"],
        max_props=6,
        max_team_events=6,
        response_mode="COMPACT",
    )

    run_id = _submit(db, req)
    assert run_id.startswith("v17-daily-async-")
    assert len(db.rows) == 1
    assert db.rows[0]["run_status"] == "QUEUED"
    assert db.rows[0]["can_execute"] is False
    assert db.rows[0]["request_payload"]["requested_slate_date"] == "2026-09-21"

    row = _read(db, run_id)
    assert row is not None
    assert row["run_id"] == run_id
    assert row["can_execute"] is False


def test_async_routes_mount_without_changing_scoring_authority():
    app = FastAPI()
    db = _Db()
    installed = install_daily_async_routes(
        app,
        auth_callable=_auth,
        db_client_fn=lambda: db,
        market_api=object(),
        event_api=object(),
    )
    assert installed is True
    routes = {getattr(route, "path", None): getattr(route, "operation_id", None) for route in app.routes}
    assert routes["/v17/daily-snapshot-submit"] == "submitWowV17DailySnapshot"
    assert routes["/v17/daily-snapshot-run/{run_id}"] == "getWowV17DailySnapshotRun"


def test_sql_claims_with_skip_locked_and_lease_token():
    normalized = " ".join(MIGRATION.split()).lower()
    assert "for update skip locked" in normalized
    assert "lease_token uuid" in normalized
    assert "gen_random_uuid()" in normalized
    assert "run_status = 'running'" in normalized
    assert "lease_expires_at <= now()" in normalized


def test_sql_terminal_results_are_immutable_and_execution_disabled():
    normalized = " ".join(MIGRATION.split()).lower()
    assert "v17_daily_async_terminal_immutable" in normalized
    assert "old.run_status in ('completed','failed')" in normalized
    assert "raise exception 'v17_daily_async_terminal_immutable'" in normalized
    assert "can_execute boolean not null default false check (can_execute = false)" in normalized


def test_completion_requires_current_lease_and_result_payload():
    normalized = " ".join(MIGRATION.split()).lower()
    assert "and lease_token = p_lease_token" in normalized
    assert "if p_result_payload is null" in normalized
    assert "result_payload = p_result_payload" in normalized
    assert "status',case when changed = 1 then 'completed' else 'stale_lease' end" in normalized


def test_worker_staggers_first_database_claim_after_startup(monkeypatch):
    app = FastAPI()
    app.state.wow_v17_daily_async_wake = asyncio.Event()
    sleeps = []

    async def stop_on_initial_delay(seconds):
        sleeps.append(seconds)
        raise asyncio.CancelledError

    def db_must_not_be_touched():
        raise AssertionError("daily async database claim occurred before startup delay")

    monkeypatch.setenv("WOW_V17_DAILY_ASYNC_INITIAL_DELAY_SECONDS", "10")
    monkeypatch.setattr(daily_async_runtime.asyncio, "sleep", stop_on_initial_delay)

    async def exercise():
        with pytest.raises(asyncio.CancelledError):
            await daily_async_runtime._worker_loop(
                app,
                db_client_fn=db_must_not_be_touched,
                market_api=object(),
                event_api=object(),
            )

    asyncio.run(exercise())
    assert sleeps == [10.0]


def test_idle_worker_uses_slow_poll_and_bounded_db_failure_backoff():
    assert daily_async_runtime.DEFAULT_IDLE_POLL_SECONDS == 30
    assert daily_async_runtime.DEFAULT_DB_FAILURE_BACKOFF_MAX_SECONDS == 120
    assert daily_async_runtime._idle_wait_seconds(30, 0, 120) == 30.0
    assert daily_async_runtime._idle_wait_seconds(30, 1, 120) == 60.0
    assert daily_async_runtime._idle_wait_seconds(30, 2, 120) == 120.0
    assert daily_async_runtime._idle_wait_seconds(30, 5, 120) == 120.0


def test_scoped_worker_migration_routes_legacy_workers_away_from_scoped_rows():
    normalized = " ".join(SCOPE_MIGRATION.split()).lower()
    assert "p_worker_contract text default 'legacy_v1'" in normalized
    assert "coalesce(request_payload->'prop_scope','null'::jsonb) = 'null'::jsonb" in normalized
    assert "worker_contract = 'prop_scope_v1'" in normalized
    assert "wow_v17_daily_scope_worker_contract_ready" in normalized
    assert "drop function if exists public.wow_claim_v17_daily_async_run(integer)" in normalized
    assert "p_worker_contract text default 'legacy_v1'" in normalized
    assert "p_worker_sha text default null" in normalized
    assert "worker_sha !~ '^[0-9a-f]{40}
    # Existing one-argument callers resolve the new function's default LEGACY_V1.
    assert "p_lease_seconds integer default 900" in normalized


def _live_scope_worker_app(monkeypatch, *, status="EMPTY", age_seconds=0, done=False):
    app = FastAPI()
    sha = "a" * 40
    monkeypatch.setenv("RENDER_GIT_COMMIT", sha)
    class Task:
        def done(self):
            return done
    app.state.wow_v17_daily_async_worker_receipt = {
        "contract": "PROP_SCOPE_V1",
        "deployed_sha": sha,
        "last_claim_probe_at": (datetime.now(timezone.utc) - timedelta(seconds=age_seconds)).isoformat(),
        "last_claim_probe_status": status,
        "last_claim_worker_sha": sha if status in {"EMPTY", "CLAIMED"} else None,
        "task": Task(),
    }
    return app


def test_scoped_worker_preflight_fails_closed_when_migration_is_missing(monkeypatch):
    class MissingContractDb:
        def rpc(self, name, args):
            assert name == "wow_v17_daily_scope_worker_contract_ready"
            assert args == {}
            raise RuntimeError("function not found")
    with pytest.raises(RuntimeError, match="DAILY_SCOPE_WORKER_CONTRACT_NOT_READY"):
        daily_async_runtime._require_scope_worker_contract(MissingContractDb(), _live_scope_worker_app(monkeypatch))


def test_scoped_worker_preflight_requires_exact_contract_receipt(monkeypatch):
    class ContractDb:
        def __init__(self, receipt):
            self.receipt = receipt
        def rpc(self, name, args):
            assert name == "wow_v17_daily_scope_worker_contract_ready"
            assert args == {}
            return _Rpc(self.receipt)
    app = _live_scope_worker_app(monkeypatch)
    result = daily_async_runtime._require_scope_worker_contract(ContractDb({
        "contract":"PROP_SCOPE_V1","can_execute":False,
    }), app)
    assert result["worker"]["worker_live"] is True
    assert result["worker"]["worker_deployed_sha"] == "a" * 40
    with pytest.raises(RuntimeError, match="DAILY_SCOPE_WORKER_CONTRACT_NOT_READY"):
        daily_async_runtime._require_scope_worker_contract(ContractDb({
            "contract":"LEGACY_V1","can_execute":False,
        }), app)


def test_new_worker_declares_scope_contract_and_exact_sha_when_claiming(monkeypatch):
    sha = "b" * 40
    monkeypatch.setenv("RENDER_GIT_COMMIT", sha)
    class ClaimDb:
        def __init__(self):
            self.calls=[]
        def rpc(self, name, args):
            self.calls.append((name,args))
            return _Rpc({"status":"EMPTY","worker_contract":"PROP_SCOPE_V1","worker_sha":sha,"can_execute":False})
    db=ClaimDb()
    assert daily_async_runtime._claim(db, 900) is None
    assert db.calls == [("wow_claim_v17_daily_async_run", {
        "p_lease_seconds":900,"p_worker_contract":"PROP_SCOPE_V1","p_worker_sha":sha,
    })]


def test_scoped_worker_preflight_requires_live_exact_sha_and_recent_successful_claim_probe(monkeypatch):
    class ContractDb:
        def rpc(self, name, args):
            assert name == "wow_v17_daily_scope_worker_contract_ready"
            return _Rpc({"contract":"PROP_SCOPE_V1","can_execute":False})
    for app, expected in [
        (FastAPI(), "DAILY_SCOPE_WORKER_CONTRACT_NOT_READY"),
        (_live_scope_worker_app(monkeypatch, status="CLAIM_ERROR"), "DAILY_SCOPE_WORKER_CLAIM_PROBE_STALE_OR_FAILED"),
        (_live_scope_worker_app(monkeypatch, age_seconds=3601), "DAILY_SCOPE_WORKER_CLAIM_PROBE_STALE_OR_FAILED"),
        (_live_scope_worker_app(monkeypatch, done=True), "DAILY_SCOPE_WORKER_NOT_LIVE"),
    ]:
        with pytest.raises(RuntimeError, match=expected):
            daily_async_runtime._require_scope_worker_contract(ContractDb(), app)


def test_scope_submission_receipt_contains_live_worker_sha_and_claim_probe(monkeypatch):
    app = _live_scope_worker_app(monkeypatch, status="CLAIMED")
    receipt = daily_async_runtime._worker_contract_readiness(app)
    assert receipt["contract"] == "PROP_SCOPE_V1"
    assert receipt["worker_deployed_sha"] == "a" * 40
    assert receipt["worker_claim_probe_status"] == "CLAIMED"
    assert receipt["worker_live"] is True
    assert receipt["can_execute"] is False
" in normalized
    assert "claimed_worker_contract = worker_contract" in normalized
    assert "claimed_worker_sha = worker_sha" in normalized
    assert "or worker_contract = 'prop_scope_v1'" in normalized
    # Existing one-argument callers resolve the new function's default LEGACY_V1.
    assert "p_lease_seconds integer default 900" in normalized


def _live_scope_worker_app(monkeypatch, *, status="EMPTY", age_seconds=0, done=False):
    app = FastAPI()
    sha = "a" * 40
    monkeypatch.setenv("RENDER_GIT_COMMIT", sha)
    class Task:
        def done(self):
            return done
    app.state.wow_v17_daily_async_worker_receipt = {
        "contract": "PROP_SCOPE_V1",
        "deployed_sha": sha,
        "last_claim_probe_at": (datetime.now(timezone.utc) - timedelta(seconds=age_seconds)).isoformat(),
        "last_claim_probe_status": status,
        "task": Task(),
    }
    return app


def test_scoped_worker_preflight_fails_closed_when_migration_is_missing(monkeypatch):
    class MissingContractDb:
        def rpc(self, name, args):
            assert name == "wow_v17_daily_scope_worker_contract_ready"
            assert args == {}
            raise RuntimeError("function not found")
    with pytest.raises(RuntimeError, match="DAILY_SCOPE_WORKER_CONTRACT_NOT_READY"):
        daily_async_runtime._require_scope_worker_contract(MissingContractDb(), _live_scope_worker_app(monkeypatch))


def test_scoped_worker_preflight_requires_exact_contract_receipt(monkeypatch):
    class ContractDb:
        def __init__(self, receipt):
            self.receipt = receipt
        def rpc(self, name, args):
            assert name == "wow_v17_daily_scope_worker_contract_ready"
            assert args == {}
            return _Rpc(self.receipt)
    app = _live_scope_worker_app(monkeypatch)
    result = daily_async_runtime._require_scope_worker_contract(ContractDb({
        "contract":"PROP_SCOPE_V1","can_execute":False,
    }), app)
    assert result["worker"]["worker_live"] is True
    assert result["worker"]["worker_deployed_sha"] == "a" * 40
    with pytest.raises(RuntimeError, match="DAILY_SCOPE_WORKER_CONTRACT_NOT_READY"):
        daily_async_runtime._require_scope_worker_contract(ContractDb({
            "contract":"LEGACY_V1","can_execute":False,
        }), app)


def test_new_worker_declares_scope_contract_when_claiming():
    class ClaimDb:
        def __init__(self):
            self.calls=[]
        def rpc(self, name, args):
            self.calls.append((name,args))
            return _Rpc({"status":"EMPTY","can_execute":False})
    db=ClaimDb()
    assert daily_async_runtime._claim(db, 900) is None
    assert db.calls == [("wow_claim_v17_daily_async_run", {
        "p_lease_seconds":900,"p_worker_contract":"PROP_SCOPE_V1",
    })]


def test_scoped_worker_preflight_requires_live_exact_sha_and_recent_successful_claim_probe(monkeypatch):
    class ContractDb:
        def rpc(self, name, args):
            assert name == "wow_v17_daily_scope_worker_contract_ready"
            return _Rpc({"contract":"PROP_SCOPE_V1","can_execute":False})
    for app, expected in [
        (FastAPI(), "DAILY_SCOPE_WORKER_CONTRACT_NOT_READY"),
        (_live_scope_worker_app(monkeypatch, status="CLAIM_ERROR"), "DAILY_SCOPE_WORKER_CLAIM_PROBE_STALE_OR_FAILED"),
        (_live_scope_worker_app(monkeypatch, age_seconds=3601), "DAILY_SCOPE_WORKER_CLAIM_PROBE_STALE_OR_FAILED"),
        (_live_scope_worker_app(monkeypatch, done=True), "DAILY_SCOPE_WORKER_NOT_LIVE"),
    ]:
        with pytest.raises(RuntimeError, match=expected):
            daily_async_runtime._require_scope_worker_contract(ContractDb(), app)


def test_scope_submission_receipt_contains_live_worker_sha_and_claim_probe(monkeypatch):
    app = _live_scope_worker_app(monkeypatch, status="CLAIMED")
    receipt = daily_async_runtime._worker_contract_readiness(app)
    assert receipt["contract"] == "PROP_SCOPE_V1"
    assert receipt["worker_deployed_sha"] == "a" * 40
    assert receipt["worker_claim_probe_status"] == "CLAIMED"
    assert receipt["worker_live"] is True
    assert receipt["can_execute"] is False
