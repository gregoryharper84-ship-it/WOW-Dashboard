# Protected-check refresh: non-behavioral test-file touch after branch-governance update.
import asyncio
import json
import logging
from pathlib import Path
import time

import pytest
from fastapi import HTTPException

import api_ncaaf_acceptance as api


class _WarmPermit:
    def __init__(self):
        self.releases = 0

    def release(self):
        self.releases += 1


def _stub_warm_admission(monkeypatch):
    permit = _WarmPermit()
    monkeypatch.setattr(api.memory_admission, "try_acquire_heavy_job", lambda _: permit)
    return permit


def test_readiness_reports_external_and_model_blockers(monkeypatch):
    monkeypatch.delenv("CFBD_API_KEY", raising=False)
    monkeypatch.setattr(api, "_safe_count", lambda table: 0)
    monkeypatch.setattr(api, "_artifact_state", lambda: {"ok": False, "code": "NCAAF_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND"})
    monkeypatch.setattr(api, "_calibrator_state", lambda version: {"ok": False, "code": "NCAAF_MODEL_ARTIFACT_UNAVAILABLE"})

    result = api.ncaaf_readiness()
    assert result["ncaaf_controlling_model"] == "MODEL_UNAVAILABLE"
    assert result["ncaaf_trust_state"] == "NCAAF_TEST_ONLY"
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False
    assert "CFBD_API_KEY_MISSING" in result["blockers"]
    assert "NCAAF_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND" in result["blockers"]


def test_hydration_missing_key_fails_closed(monkeypatch):
    monkeypatch.delenv("CFBD_API_KEY", raising=False)
    with pytest.raises(HTTPException) as exc:
        api.hydrate_ncaaf_history(2025, 1, 1)
    assert exc.value.status_code == 503
    assert exc.value.detail["code"] == "CFBD_API_KEY_MISSING"
    assert exc.value.detail["probability_publishable"] is False
    assert exc.value.detail["can_execute"] is False


def test_runtime_contract_is_service_role_only_and_non_executable():
    sql = Path("ncaaf_runtime_contract.sql").read_text()
    assert "enable row level security" in sql.lower()
    assert "revoke all on table public.wow_ncaaf_event_feature_snapshots" in sql.lower()
    assert "grant all on table public.wow_ncaaf_event_feature_snapshots" in sql.lower()
    assert "to service_role" in sql.lower()
    assert "security invoker" in sql.lower()
    assert "can_execute = false" in sql.lower()
    assert "feature_as_of < event_start_time" in sql
    assert "injury_evidence_timestamp < event_start_time" in sql


def test_readiness_and_hydration_routes_are_authenticated():
    source = Path("api_ncaaf_acceptance.py").read_text()
    assert '"/internal/ncaaf/readiness"' in source
    assert '"/internal/ncaaf/hydrate-history"' in source
    assert '"/internal/v17/spread-forward-warm-status"' in source
    assert "operation_id=\"getWowV17SpreadForwardWarmStatus\"" in source
    assert "dependencies=[_auth]" in source
    warm_route = source[source.index('"/internal/v17/spread-forward-warm-status"'):source.index("def get_ncaaf_spread_forward_warm_status")]
    assert "dependencies=[_spread_forward_auth]" in warm_route
    assert "_spread_forward_auth = scout_route_auth_dependency(_auth)" in source
    assert "probability_publishable\": False" in source
    assert "can_execute\": False" in source


def test_startup_handler_only_schedules_readiness_audit(monkeypatch):
    scheduled = []

    class _DummyTask:
        def add_done_callback(self, _callback):
            return None

        def __hash__(self):
            return id(self)

    def fake_create_task(coro):
        scheduled.append(coro)
        coro.close()
        return _DummyTask()

    monkeypatch.setattr(api.asyncio, "create_task", fake_create_task)
    monkeypatch.setattr(
        api,
        "ncaaf_readiness",
        lambda: (_ for _ in ()).throw(AssertionError("startup must not call readiness synchronously")),
    )
    api._background_tasks.clear()

    started = time.monotonic()
    asyncio.run(api.log_ncaaf_startup_readiness())
    elapsed = time.monotonic() - started

    assert len(scheduled) == 1
    assert elapsed < 0.1
    assert len(api._background_tasks) == 1
    api._background_tasks.clear()


def test_background_readiness_timeout_emits_degraded_receipt(monkeypatch, caplog):
    monkeypatch.setattr(api, "_NCAAF_STARTUP_READINESS_TIMEOUT_SECONDS", 0.01)

    def slow_readiness():
        time.sleep(0.05)
        return {"can_execute": False}

    monkeypatch.setattr(api, "ncaaf_readiness", slow_readiness)
    with caplog.at_level(logging.ERROR, logger="wow.ncaaf.readiness"):
        asyncio.run(api._run_ncaaf_startup_readiness_audit())

    messages = [record.getMessage() for record in caplog.records]
    assert any("assessment=DEGRADED" in message for message in messages)
    assert any("code=NCAAF_READINESS_TIMEOUT" in message for message in messages)
    assert any("probability_publishable=false" in message for message in messages)
    assert any("can_execute=false" in message for message in messages)


def test_background_readiness_preserves_responsive_payload_semantics(monkeypatch):
    state = {
        "cfbd_configured": True,
        "historical_source_snapshot_n": 1,
        "training_game_n": 2,
        "training_feature_n": 3,
        "evidence_provider_n": 4,
        "pregame_evidence_n": 5,
        "forward_shadow_n": 6,
        "artifact_status": "ARTIFACT_STATUS",
        "calibrator_status": "CALIBRATOR_STATUS",
        "ncaaf_controlling_model": "MODEL_UNAVAILABLE",
        "ncaaf_trust_state": "NCAAF_TEST_ONLY",
        "blockers": ["BLOCKER"],
        "probability_publishable": False,
        "can_execute": False,
    }
    emitted = []
    monkeypatch.setattr(api, "ncaaf_readiness", lambda: dict(state))
    monkeypatch.setattr(api, "_emit_ncaaf_readiness_state", lambda payload: emitted.append(payload))

    asyncio.run(api._run_ncaaf_startup_readiness_audit())

    assert emitted == [state]
    assert emitted[0]["probability_publishable"] is False
    assert emitted[0]["can_execute"] is False



def test_spread_warm_staggers_then_recovers_from_transient_failures(monkeypatch):
    _stub_warm_admission(monkeypatch)
    sleeps = []
    attempts = []
    monkeypatch.setenv("WOW_NCAAF_SPREAD_WARM_STARTUP_DELAY_SECONDS", "1")

    async def fake_sleep(seconds):
        sleeps.append(float(seconds))

    class ReadTimeout(Exception):
        pass

    def fake_warm(_client):
        attempts.append(len(attempts) + 1)
        if len(attempts) < 3:
            raise ReadTimeout("transient")
        return {
            "status": "READY",
            "code": "SPREAD_FORWARD_CONTEXT_READY",
            "cache_status": "MISS_REBUILT",
            "can_execute": False,
        }

    monkeypatch.setattr(api.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(api, "_db_client", lambda: object())
    monkeypatch.setattr(api, "warm_ncaaf_forward_context", fake_warm)

    asyncio.run(api._warm_ncaaf_spread_forward_context_after_startup())

    assert attempts == [1, 2, 3]
    assert sleeps == [1.0, 15.0, 30.0]
    state = api.get_ncaaf_spread_forward_warm_status()
    assert state["status"] == "READY"
    assert state["code"] == "SPREAD_FORWARD_CONTEXT_READY"
    assert state["attempt"] == 3
    assert state["can_execute"] is False
    assert state["probability_publishable"] is False
    assert state["automatic_certification"] is False
    assert state["automatic_promotion"] is False


def test_spread_warm_stops_after_first_success(monkeypatch):
    _stub_warm_admission(monkeypatch)
    sleeps = []
    monkeypatch.setenv("WOW_NCAAF_SPREAD_WARM_STARTUP_DELAY_SECONDS", "0")

    async def fake_sleep(seconds):
        sleeps.append(float(seconds))

    monkeypatch.setattr(api.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(api, "_db_client", lambda: object())
    monkeypatch.setattr(
        api,
        "warm_ncaaf_forward_context",
        lambda _client: {
            "status": "READY",
            "code": "SPREAD_FORWARD_CONTEXT_READY",
            "cache_status": "MISS_REBUILT",
            "can_execute": False,
        },
    )

    asyncio.run(api._warm_ncaaf_spread_forward_context_after_startup())

    assert sleeps == []
    state = api.get_ncaaf_spread_forward_warm_status()
    assert state["status"] == "READY"
    assert state["attempt"] == 1
    assert state["can_execute"] is False



def test_spread_warm_does_not_retry_deterministic_failure(monkeypatch):
    _stub_warm_admission(monkeypatch)
    attempts = []
    monkeypatch.setenv("WOW_NCAAF_SPREAD_WARM_STARTUP_DELAY_SECONDS", "0")

    def fake_warm(_client):
        attempts.append(1)
        raise ValueError("deterministic")

    monkeypatch.setattr(api, "_db_client", lambda: object())
    monkeypatch.setattr(api, "warm_ncaaf_forward_context", fake_warm)

    asyncio.run(api._warm_ncaaf_spread_forward_context_after_startup())

    assert attempts == [1]
    state = api.get_ncaaf_spread_forward_warm_status()
    assert state["status"] == "FAILED"
    assert state["code"] == "SPREAD_FORWARD_CONTEXT_WARM_FAILED"
    assert state["error_type"] == "ValueError"
    assert state["transient"] is False
    assert state["can_execute"] is False



def test_spread_warm_retries_exact_postgrest_schema_cache_failure(monkeypatch):
    _stub_warm_admission(monkeypatch)
    attempts = []
    sleeps = []
    monkeypatch.setenv("WOW_NCAAF_SPREAD_WARM_STARTUP_DELAY_SECONDS", "0")

    async def fake_sleep(seconds):
        sleeps.append(float(seconds))

    class APIError(Exception):
        code = "PGRST002"

    def fake_warm(_client):
        attempts.append(len(attempts) + 1)
        if len(attempts) == 1:
            raise APIError("schema cache unavailable")
        return {
            "status": "READY",
            "code": "SPREAD_FORWARD_CONTEXT_READY",
            "cache_status": "MISS_REBUILT",
            "cache_age_seconds": 0.0,
            "training_cutoff_event_time": "2026-09-30T00:00:00+00:00",
            "can_execute": False,
        }

    monkeypatch.setattr(api.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(api, "_db_client", lambda: object())
    monkeypatch.setattr(api, "warm_ncaaf_forward_context", fake_warm)

    asyncio.run(api._warm_ncaaf_spread_forward_context_after_startup())

    assert attempts == [1, 2]
    assert sleeps == [15.0]
    state = api.get_ncaaf_spread_forward_warm_status()
    assert state["status"] == "READY"
    assert state["attempt"] == 2
    assert state["cache_status"] == "MISS_REBUILT"
    assert state["can_execute"] is False


def test_spread_warm_retries_postgres_statement_timeout(monkeypatch):
    """#2663: Postgres 57014 under startup contention is transient, not terminal."""
    attempts = []
    sleeps = []
    monkeypatch.setenv("WOW_NCAAF_SPREAD_WARM_STARTUP_DELAY_SECONDS", "0")

    async def fake_sleep(seconds):
        sleeps.append(float(seconds))

    class APIError(Exception):
        code = "57014"

    def fake_warm(_client):
        attempts.append(len(attempts) + 1)
        if len(attempts) == 1:
            raise APIError("canceling statement due to statement timeout")
        return {
            "status": "READY",
            "code": "SPREAD_FORWARD_CONTEXT_READY",
            "cache_status": "MISS_REBUILT",
            "cache_age_seconds": 0.0,
            "training_cutoff_event_time": "2026-09-30T00:00:00+00:00",
            "can_execute": False,
        }

    monkeypatch.setattr(api.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(api, "_db_client", lambda: object())
    monkeypatch.setattr(api, "warm_ncaaf_forward_context", fake_warm)

    asyncio.run(api._warm_ncaaf_spread_forward_context_after_startup())

    assert attempts == [1, 2]
    assert sleeps == [15.0]
    state = api.get_ncaaf_spread_forward_warm_status()
    assert state["status"] == "READY"
    assert state["code"] == "SPREAD_FORWARD_CONTEXT_READY"
    assert state["attempt"] == 2
    assert state["can_execute"] is False


def test_spread_warm_persistent_statement_timeout_still_fails_closed(monkeypatch):
    """#2663: a persistent 57014 exhausts the bounded retry and ends FAILED."""
    attempts = []
    sleeps = []
    monkeypatch.setenv("WOW_NCAAF_SPREAD_WARM_STARTUP_DELAY_SECONDS", "0")

    async def fake_sleep(seconds):
        sleeps.append(float(seconds))

    class APIError(Exception):
        code = "57014"

    def fake_warm(_client):
        attempts.append(len(attempts) + 1)
        raise APIError("canceling statement due to statement timeout")

    monkeypatch.setattr(api.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(api, "_db_client", lambda: object())
    monkeypatch.setattr(api, "warm_ncaaf_forward_context", fake_warm)

    asyncio.run(api._warm_ncaaf_spread_forward_context_after_startup())

    assert attempts == [1, 2, 3]
    assert sleeps == [15.0, 30.0]
    state = api.get_ncaaf_spread_forward_warm_status()
    assert state["status"] == "FAILED"
    assert state["code"] == "SPREAD_FORWARD_CONTEXT_WARM_FAILED"
    assert state["error_code"] == "57014"
    assert state["transient"] is True
    assert state["attempt"] == 3
    assert state["max_attempts"] == 3
    assert state["probability_publishable"] is False
    assert state["can_execute"] is False


def test_spread_warm_retry_state_exposes_sanitized_error_attribution(monkeypatch):
    """A retrying warm must name its cause so a canary can attribute the retry."""
    observed = []
    attempts = []
    monkeypatch.setenv("WOW_NCAAF_SPREAD_WARM_STARTUP_DELAY_SECONDS", "0")

    async def fake_sleep(_seconds):
        observed.append(api.get_ncaaf_spread_forward_warm_status())

    class APIError(Exception):
        code = "57014"

    def fake_warm(_client):
        attempts.append(len(attempts) + 1)
        if len(attempts) == 1:
            raise APIError(
                "canceling statement due to statement timeout postgresql://user:secret@db.internal/wow"
            )
        return {
            "status": "READY",
            "code": "SPREAD_FORWARD_CONTEXT_READY",
            "cache_status": "MISS_REBUILT",
            "cache_age_seconds": 0.0,
            "training_cutoff_event_time": "2026-09-30T00:00:00+00:00",
            "can_execute": False,
        }

    monkeypatch.setattr(api.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(api, "_db_client", lambda: object())
    monkeypatch.setattr(api, "warm_ncaaf_forward_context", fake_warm)

    asyncio.run(api._warm_ncaaf_spread_forward_context_after_startup())

    assert attempts == [1, 2]
    assert len(observed) == 1
    retry_state = observed[0]
    assert retry_state["status"] == "RETRYING"
    assert retry_state["code"] == "SPREAD_FORWARD_CONTEXT_WARM_RETRYING"
    assert retry_state["error_type"] == "APIError"
    assert retry_state["error_code"] == "57014"
    assert retry_state["transient"] is True
    assert retry_state["attempt"] == 2
    assert retry_state["max_attempts"] == 3
    assert retry_state["can_execute"] is False
    rendered = json.dumps(retry_state)
    assert "postgresql" not in rendered
    assert "secret" not in rendered


def test_spread_warm_error_attribution_never_publishes_a_message(monkeypatch):
    """An unusable code shape falls back to the exception type, never the message."""
    monkeypatch.setenv("WOW_NCAAF_SPREAD_WARM_STARTUP_DELAY_SECONDS", "0")

    class APIError(Exception):
        code = "57014 postgresql://user:secret@db.internal/wow"

    def fake_warm(_client):
        raise APIError("boom postgresql://user:secret@db.internal/wow")

    monkeypatch.setattr(api, "_db_client", lambda: object())
    monkeypatch.setattr(api, "warm_ncaaf_forward_context", fake_warm)

    asyncio.run(api._warm_ncaaf_spread_forward_context_after_startup())

    state = api.get_ncaaf_spread_forward_warm_status()
    assert state["status"] == "FAILED"
    assert state["error_type"] == "APIError"
    assert state["error_code"] == "APIError"
    assert state["transient"] is False
    rendered = json.dumps(state)
    assert "postgresql" not in rendered
    assert "secret" not in rendered


def test_spread_warm_status_read_is_process_local_and_db_free(monkeypatch):
    monkeypatch.setattr(
        api,
        "_db_client",
        lambda: (_ for _ in ()).throw(AssertionError("warm status must not touch Supabase")),
    )
    api._set_spread_forward_warm_state(
        "WARMING",
        "SPREAD_FORWARD_CONTEXT_WARMING",
        attempt=1,
        max_attempts=3,
    )

    state = api.get_ncaaf_spread_forward_warm_status()

    assert state == {
        "status": "WARMING",
        "code": "SPREAD_FORWARD_CONTEXT_WARMING",
        "sport": "NCAAF",
        "probability_publishable": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "can_execute": False,
        "attempt": 1,
        "max_attempts": 3,
    }


def test_spread_warm_busy_never_opens_db(monkeypatch):
    monkeypatch.setattr(api.memory_admission, "try_acquire_heavy_job", lambda _: None)
    monkeypatch.setattr(api, "_db_client", lambda: (_ for _ in ()).throw(AssertionError("DB not permitted")))
    with pytest.raises(api.memory_admission.HeavyJobDeferred) as exc:
        api._warm_ncaaf_spread_under_heavy_slot()
    assert exc.value.code == "HEAVY_JOB_BUSY"
    assert exc.value.receipt()["can_execute"] is False


def test_spread_warm_pressure_is_typed_and_never_builds(monkeypatch):
    monkeypatch.setenv("WOW_NCAAF_SPREAD_WARM_STARTUP_DELAY_SECONDS", "0")
    intervals = []
    attempts = []

    async def fake_sleep(seconds):
        intervals.append(float(seconds))

    def defer(operation):
        attempts.append(operation)
        raise api.memory_admission.HeavyJobDeferred(
            code="MEMORY_PRESSURE",
            operation=operation,
            detail={"retry_after_seconds": 15.0},
        )

    monkeypatch.setattr(api.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(api.memory_admission, "try_acquire_heavy_job", defer)
    monkeypatch.setattr(api, "_db_client", lambda: (_ for _ in ()).throw(AssertionError("DB never accessed")))
    asyncio.run(api._warm_ncaaf_spread_forward_context_after_startup())
    assert attempts == ["NCAAF_SPREAD_FORWARD_WARM"] * 3
    assert intervals == [15.0, 30.0]
    receipt = api.get_ncaaf_spread_forward_warm_status()
    assert receipt["status"] == "DEFERRED"
    assert receipt["error_code"] == "MEMORY_PRESSURE"
    assert receipt["attempt"] == 3
    assert receipt["probability_publishable"] is False
    assert receipt["can_execute"] is False


def test_spread_warm_slot_spans_db_and_research_then_releases(monkeypatch):
    permit = _WarmPermit()
    events = []
    monkeypatch.setattr(
        api.memory_admission,
        "try_acquire_heavy_job",
        lambda op: (events.append(("admitted", op)), permit)[1],
    )
    monkeypatch.setattr(api, "_db_client", lambda: (events.append(("db", None)), "client")[1])
    monkeypatch.setattr(
        api, "warm_ncaaf_forward_context",
        lambda client: (events.append(("warm", client)), {"status": "READY"})[1],
    )
    assert api._warm_ncaaf_spread_under_heavy_slot()["status"] == "READY"
    assert events == [
        ("admitted", "NCAAF_SPREAD_FORWARD_WARM"),
        ("db", None),
        ("warm", "client"),
    ]
    assert permit.releases == 1


def test_spread_warm_exception_releases_heavy_slot(monkeypatch):
    permit = _stub_warm_admission(monkeypatch)
    monkeypatch.setattr(api, "_db_client", lambda: object())
    monkeypatch.setattr(
        api, "warm_ncaaf_forward_context",
        lambda _: (_ for _ in ()).throw(ValueError("corpus stale")),
    )
    with pytest.raises(ValueError, match="corpus stale"):
        api._warm_ncaaf_spread_under_heavy_slot()
    assert permit.releases == 1


def test_spread_warm_cannot_overlap_scout_heavy_slot(monkeypatch):
    mutex = api.memory_admission._HEAVY_JOB_LOCK
    assert mutex.acquire(blocking=False)
    try:
        monkeypatch.setattr(
            api, "_db_client",
            lambda: (_ for _ in ()).throw(AssertionError("corpus must not load")),
        )
        with pytest.raises(api.memory_admission.HeavyJobDeferred) as exc:
            api._warm_ncaaf_spread_under_heavy_slot()
        assert exc.value.code == "HEAVY_JOB_BUSY"
    finally:
        mutex.release()
