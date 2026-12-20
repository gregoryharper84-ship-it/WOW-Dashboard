import asyncio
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


class _Result:
    def __init__(self, data):
        self.data = data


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


def test_sql_lease_renewal_is_fenced_and_only_renews_live_owners():
    migration = (
        Path(__file__).parents[1]
        / "migrations"
        / "20261220_v17_daily_async_lease_heartbeat.sql"
    ).read_text()
    normalized = " ".join(migration.split()).lower()
    assert "where run_id = p_run_id" in normalized
    assert "and run_status = 'running'" in normalized
    assert "and lease_token = p_lease_token" in normalized
    assert "and lease_expires_at > now()" in normalized
    assert "status',case when changed = 1 then 'renewed' else 'stale_lease' end" in normalized
    assert "can_execute',false" in normalized


def test_runtime_renews_lease_during_existing_scorer_and_skips_stale_completion():
    source = (
        Path(__file__).parents[1]
        / "v17"
        / "daily_async_runtime.py"
    ).read_text()
    assert '"wow_renew_v17_daily_async_run"' in source
    assert "_lease_heartbeat_loop(" in source
    assert '"WOW_V17_DAILY_ASYNC_COMPLETION_SKIPPED_STALE_LEASE"' in source
    assert "WOW_V17_DAILY_ASYNC_HEARTBEAT_SECONDS" in source
    assert "heartbeat_seconds = min(heartbeat_seconds, max(5, lease_seconds // 3))" in source


def test_renew_rpc_passes_exact_fencing_identity_and_lease():
    class Rpc:
        def __init__(self):
            self.name = None
            self.args = None

        def execute(self):
            return type("Result", (), {"data": {"status": "RENEWED"}})()

    class Db:
        def __init__(self):
            self.call = Rpc()

        def rpc(self, name, args):
            self.call.name = name
            self.call.args = args
            return self.call

    db = Db()
    receipt = daily_async_runtime._renew(
        db,
        run_id="v17-daily-async-test",
        lease_token="00000000-0000-0000-0000-000000000001",
        lease_seconds=900,
    )
    assert receipt["status"] == "RENEWED"
    assert db.call.name == "wow_renew_v17_daily_async_run"
    assert db.call.args == {
        "p_run_id": "v17-daily-async-test",
        "p_lease_token": "00000000-0000-0000-0000-000000000001",
        "p_lease_seconds": 900,
    }


def test_worker_always_cancels_lease_heartbeat_on_exit():
    source = (
        Path(__file__).parents[1]
        / "v17"
        / "daily_async_runtime.py"
    ).read_text()
    assert "finally:\\n                if not heartbeat_task.done():" in source
    assert "heartbeat_task.cancel()" in source
