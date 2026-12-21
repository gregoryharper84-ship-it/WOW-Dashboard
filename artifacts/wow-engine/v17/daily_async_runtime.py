"""Durable asynchronous V17 Daily submission and polling runtime.

The synchronous Daily scorer remains the single scoring implementation. This
module only changes transport/orchestration: submission persists a small run
request and returns immediately; a background worker claims it with a database
lease, executes the existing governed Daily runner, and stores the terminal result.
A process restart can reclaim an expired lease. No probability, terminal, or
execution authority is added here; can_execute remains false.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from v17 import memory_admission
from v17.daily_prop_scope import DailyPropScope, validate_scope_request


def _render_deployed_sha() -> str | None:
    sha = str(os.getenv("RENDER_GIT_COMMIT") or "").strip().lower()
    return sha if len(sha) == 40 and all(c in "0123456789abcdef" for c in sha) else None


LOGGER = logging.getLogger("wow.v17.daily_async")
TABLE = "wow_v17_daily_async_runs"
_WORKER_STATE_KEY = "wow_v17_daily_async_worker_installed"
_WORKER_RECEIPT_KEY = "wow_v17_daily_async_worker_receipt"
_ROUTE_STATE_KEY = "wow_v17_daily_async_routes_installed"
WORKER_CONTRACT = "PROP_SCOPE_V1"
SCOPE_WORKER_PROBE_MAX_AGE_SECONDS = 3600
CAN_EXECUTE = False
DEFAULT_IDLE_POLL_SECONDS = 30
DEFAULT_DB_FAILURE_BACKOFF_MAX_SECONDS = 120



class AsyncDailySubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requested_slate_date: str
    requested_timezone: str = Field(min_length=1, max_length=64)
    lanes: list[Literal["PROPS", "MONEYLINE"]] = Field(default_factory=lambda: ["PROPS", "MONEYLINE"])
    max_props: int = Field(default=6, ge=0, le=12)
    max_team_events: int = Field(default=6, ge=0, le=12)
    response_mode: Literal["COMPACT", "FULL"] = "COMPACT"
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)
    prop_scope: DailyPropScope | None = None

    @model_validator(mode="after")
    def validate_prop_page(self):
        validate_scope_request(self)
        return self



def _int_env(name: str, default: int, *, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, min(value, maximum))


def _idle_wait_seconds(poll_seconds: int, failure_streak: int, max_backoff_seconds: int) -> float:
    if failure_streak <= 0:
        return float(poll_seconds)
    exponent = min(int(failure_streak), 3)
    return float(min(max_backoff_seconds, poll_seconds * (2 ** exponent)))


def _worker_contract_readiness(app: FastAPI) -> dict[str, Any]:
    """Prove this serving process has a live compatible worker and successful claim probe."""
    receipt = getattr(app.state, _WORKER_RECEIPT_KEY, None)
    if not isinstance(receipt, dict) or receipt.get("contract") != WORKER_CONTRACT:
        raise RuntimeError("DAILY_SCOPE_WORKER_CONTRACT_NOT_READY")
    task = receipt.get("task")
    if task is None or not callable(getattr(task, "done", None)) or task.done():
        raise RuntimeError("DAILY_SCOPE_WORKER_NOT_LIVE")
    deployed_sha = receipt.get("deployed_sha")
    if deployed_sha != _render_deployed_sha() or not isinstance(deployed_sha, str) or len(deployed_sha) != 40:
        raise RuntimeError("DAILY_SCOPE_WORKER_SHA_UNVERIFIED")
    probe_at = receipt.get("last_claim_probe_at")
    probe_status = receipt.get("last_claim_probe_status")
    try:
        parsed = datetime.fromisoformat(str(probe_at).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone required")
        age = (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError):
        raise RuntimeError("DAILY_SCOPE_WORKER_CLAIM_PROBE_MISSING")
    if (age < 0 or age > SCOPE_WORKER_PROBE_MAX_AGE_SECONDS
            or probe_status not in {"EMPTY", "CLAIMED"}
            or receipt.get("last_claim_worker_sha") != deployed_sha):
        raise RuntimeError("DAILY_SCOPE_WORKER_CLAIM_PROBE_STALE_OR_FAILED")
    return {
        "contract": WORKER_CONTRACT,
        "worker_deployed_sha": deployed_sha,
        "worker_claim_probe_at": probe_at,
        "worker_claim_probe_status": probe_status,
        "worker_live": True,
        "can_execute": False,
    }


def _require_scope_worker_contract(db: Any, app: FastAPI) -> dict[str, Any]:
    """Require both the DB claim contract and a live, exact-SHA compatible worker."""
    try:
        database_receipt = db.rpc("wow_v17_daily_scope_worker_contract_ready", {}).execute().data
    except Exception as exc:
        raise RuntimeError("DAILY_SCOPE_WORKER_CONTRACT_NOT_READY") from exc
    if not isinstance(database_receipt, dict) or database_receipt.get("can_execute") is not False:
        raise RuntimeError("DAILY_SCOPE_WORKER_CONTRACT_NOT_READY")
    if (
        database_receipt.get("scoped_child_claim_verified") is not True
        or database_receipt.get("legacy_unscoped_continuity_verified") is not True
    ):
        raise RuntimeError("DAILY_SCOPE_WORKER_CANARY_PENDING")
    if database_receipt.get("contract") != WORKER_CONTRACT:
        raise RuntimeError("DAILY_SCOPE_WORKER_CONTRACT_NOT_READY")
    if database_receipt.get("scoped_worker_sha") != _render_deployed_sha():
        raise RuntimeError("DAILY_SCOPE_WORKER_SHA_UNVERIFIED")
    worker_receipt = _worker_contract_readiness(app)
    return {"database_contract": database_receipt, "worker": worker_receipt, "can_execute": False}


def _record_worker_claim_probe(app: FastAPI, *, status: str, worker_sha: str | None) -> None:
    receipt = getattr(app.state, _WORKER_RECEIPT_KEY, None)
    if not isinstance(receipt, dict):
        return
    receipt["last_claim_probe_at"] = datetime.now(timezone.utc).isoformat()
    receipt["last_claim_probe_status"] = status
    receipt["last_claim_worker_sha"] = worker_sha


def _submit(db: Any, req: AsyncDailySubmitRequest) -> str:
    payload = req.model_dump(mode="json", exclude={"idempotency_key"})
    # Keep legacy idempotency hashes stable for unscoped callers and queued runs.
    if payload.get("prop_scope") is None:
        payload.pop("prop_scope", None)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    request_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    idempotency_key = req.idempotency_key

    if idempotency_key:
        existing = (
            db.table(TABLE)
            .select("run_id,request_hash")
            .eq("idempotency_key", idempotency_key)
            .limit(1)
            .execute().data
            or []
        )
        if existing:
            row = existing[0]
            if not isinstance(row, dict) or row.get("request_hash") != request_hash:
                raise ValueError("DAILY_ASYNC_IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST")
            return str(row["run_id"])

    run_id = f"v17-daily-async-{uuid4()}"
    db.table(TABLE).insert({
        "run_id": run_id,
        "idempotency_key": idempotency_key,
        "request_hash": request_hash,
        "request_payload": payload,
        "run_status": "QUEUED",
        "can_execute": False,
    }).execute()
    return run_id


def _read(db: Any, run_id: str) -> dict[str, Any] | None:
    rows = (
        db.table(TABLE)
        .select(
            "run_id,run_status,submitted_at,started_at,completed_at,attempt_count,"
            "result_run_id,result_payload,last_error_code,can_execute"
        )
        .eq("run_id", run_id)
        .limit(1)
        .execute().data
        or []
    )
    return dict(rows[0]) if rows and isinstance(rows[0], dict) else None


def _claim(db: Any, lease_seconds: int) -> dict[str, Any] | None:
    worker_sha = _render_deployed_sha()
    if worker_sha is None:
        raise RuntimeError("DAILY_SCOPE_WORKER_SHA_UNVERIFIED")
    result = db.rpc(
        "wow_claim_v17_daily_async_run",
        {
            "p_lease_seconds": lease_seconds,
            "p_worker_contract": WORKER_CONTRACT,
            "p_worker_sha": worker_sha,
        },
    ).execute().data
    if not isinstance(result, dict) or result.get("worker_contract") != WORKER_CONTRACT or result.get("worker_sha") != worker_sha:
        raise RuntimeError("DAILY_SCOPE_WORKER_CLAIM_RECEIPT_MISMATCH")
    if result.get("status") == "EMPTY":
        return None
    if result.get("status") != "CLAIMED":
        raise RuntimeError("DAILY_SCOPE_WORKER_CLAIM_RECEIPT_INVALID")
    return dict(result)


def _complete(db: Any, *, run_id: str, lease_token: str, result: dict[str, Any]) -> dict[str, Any]:
    receipt = db.rpc(
        "wow_complete_v17_daily_async_run",
        {
            "p_run_id": run_id,
            "p_lease_token": lease_token,
            "p_result_run_id": str(result.get("run_id") or ""),
            "p_result_payload": result,
        },
    ).execute().data
    return dict(receipt) if isinstance(receipt, dict) else {"status": "INVALID_COMPLETION_RECEIPT"}


def _fail(db: Any, *, run_id: str, lease_token: str, error_code: str, max_attempts: int) -> dict[str, Any]:
    receipt = db.rpc(
        "wow_fail_v17_daily_async_run",
        {
            "p_run_id": run_id,
            "p_lease_token": lease_token,
            "p_error_code": error_code,
            "p_max_attempts": max_attempts,
        },
    ).execute().data
    return dict(receipt) if isinstance(receipt, dict) else {"status": "INVALID_FAILURE_RECEIPT"}


def _claim_from_factory(db_client_fn: Any, lease_seconds: int) -> dict[str, Any] | None:
    return _claim(db_client_fn(), lease_seconds)


def _complete_from_factory(
    db_client_fn: Any,
    *,
    run_id: str,
    lease_token: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    return _complete(db_client_fn(), run_id=run_id, lease_token=lease_token, result=result)


def _fail_from_factory(
    db_client_fn: Any,
    *,
    run_id: str,
    lease_token: str,
    error_code: str,
    max_attempts: int,
) -> dict[str, Any]:
    return _fail(
        db_client_fn(),
        run_id=run_id,
        lease_token=lease_token,
        error_code=error_code,
        max_attempts=max_attempts,
    )


def _run_existing_daily(
    request_payload: dict[str, Any],
    *,
    db_client_fn: Any,
    market_api: Any,
    event_api: Any,
    heavy_permit: memory_admission.HeavyJobPermit,
) -> dict[str, Any]:
    # Imported only when a worker actually claims a row. This avoids circular
    # import side effects while v17 package composition is still mounting routes.
    from v17.daily_snapshot_runtime import DailySnapshotRequest, run_daily_snapshot

    request = DailySnapshotRequest(**request_payload)
    return run_daily_snapshot(
        request,
        db=db_client_fn(),
        market_api=market_api,
        event_api=event_api,
        _heavy_permit=heavy_permit,
    )


async def _worker_loop(
    app: FastAPI,
    *,
    db_client_fn: Any,
    market_api: Any,
    event_api: Any,
) -> None:
    poll_seconds = _int_env("WOW_V17_DAILY_ASYNC_POLL_SECONDS", DEFAULT_IDLE_POLL_SECONDS, minimum=5, maximum=300)
    lease_seconds = _int_env("WOW_V17_DAILY_ASYNC_LEASE_SECONDS", 900, minimum=60, maximum=3600)
    max_attempts = _int_env("WOW_V17_DAILY_ASYNC_MAX_ATTEMPTS", 3, minimum=1, maximum=10)
    max_backoff_seconds = _int_env("WOW_V17_DAILY_ASYNC_DB_FAILURE_BACKOFF_MAX_SECONDS", DEFAULT_DB_FAILURE_BACKOFF_MAX_SECONDS, minimum=30, maximum=600)
    initial_delay_seconds = _int_env(
        "WOW_V17_DAILY_ASYNC_INITIAL_DELAY_SECONDS", 10, minimum=0, maximum=300
    )
    wake: asyncio.Event = app.state.wow_v17_daily_async_wake

    if initial_delay_seconds:
        LOGGER.warning(
            "WOW_V17_DAILY_ASYNC_STARTUP_DELAY seconds=%s can_execute=false",
            initial_delay_seconds,
        )
        await asyncio.sleep(float(initial_delay_seconds))

    failure_streak = 0
    while True:
        permit: memory_admission.HeavyJobPermit | None = None
        try:
            # Admission occurs before the durable claim. This preserves the
            # queued row and attempt budget when memory is pressured or Scout
            # currently owns the heavyweight slot.
            try:
                permit = memory_admission.try_acquire_heavy_job("DAILY_SNAPSHOT")
            except memory_admission.HeavyJobDeferred as exc:
                receipt = exc.receipt()
                LOGGER.warning(
                    "WOW_V17_DAILY_ASYNC_DEFERRED code=%s memory_ratio=%s retry_after_seconds=%s can_execute=false",
                    receipt.get("code"),
                    receipt.get("memory_ratio"),
                    receipt.get("retry_after_seconds"),
                )
                try:
                    await asyncio.wait_for(
                        wake.wait(),
                        timeout=memory_admission.pressure_retry_seconds(),
                    )
                    wake.clear()
                except TimeoutError:
                    pass
                continue

            if permit is None:
                try:
                    await asyncio.wait_for(wake.wait(), timeout=1.0)
                    wake.clear()
                except TimeoutError:
                    pass
                continue

            claim: dict[str, Any] | None = None
            claim_probe_status = "CLAIM_ERROR"
            try:
                claim = await asyncio.to_thread(_claim_from_factory, db_client_fn, lease_seconds)
                failure_streak = 0
                claim_probe_status = "CLAIMED" if claim is not None else "EMPTY"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failure_streak += 1
                wait_seconds = _idle_wait_seconds(poll_seconds, failure_streak, max_backoff_seconds)
                LOGGER.warning(
                    "WOW_V17_DAILY_ASYNC_CLAIM_FAILED error=%s failure_streak=%s backoff_seconds=%s can_execute=false",
                    type(exc).__name__,
                    failure_streak,
                    int(wait_seconds),
                )

            _record_worker_claim_probe(
                app,
                status=claim_probe_status,
                worker_sha=_render_deployed_sha() if claim_probe_status in {"EMPTY", "CLAIMED"} else None,
            )
            if claim is None:
                permit.release()
                permit = None
                wait_seconds = _idle_wait_seconds(poll_seconds, failure_streak, max_backoff_seconds)
                try:
                    await asyncio.wait_for(wake.wait(), timeout=wait_seconds)
                    wake.clear()
                except TimeoutError:
                    pass
                continue

            run_id = str(claim.get("run_id") or "")
            lease_token = str(claim.get("lease_token") or "")
            request_payload = claim.get("request_payload")
            if not run_id or not lease_token or not isinstance(request_payload, dict):
                LOGGER.error(
                    "WOW_V17_DAILY_ASYNC_CLAIM_INVALID run_id=%s can_execute=false",
                    run_id or "MISSING",
                )
                continue

            started = datetime.now(timezone.utc)
            LOGGER.warning(
                "WOW_V17_DAILY_ASYNC_RUN_STARTED run_id=%s attempt=%s can_execute=false",
                run_id,
                claim.get("attempt_count"),
            )
            try:
                result = await asyncio.to_thread(
                    _run_existing_daily,
                    dict(request_payload),
                    db_client_fn=db_client_fn,
                    market_api=market_api,
                    event_api=event_api,
                    heavy_permit=permit,
                )
                completion = await asyncio.to_thread(
                    _complete_from_factory,
                    db_client_fn,
                    run_id=run_id,
                    lease_token=lease_token,
                    result=result,
                )
                LOGGER.warning(
                    "WOW_V17_DAILY_ASYNC_RUN_FINISHED run_id=%s status=%s result_run_id=%s elapsed_seconds=%.3f can_execute=false",
                    run_id,
                    completion.get("status"),
                    result.get("run_id"),
                    (datetime.now(timezone.utc) - started).total_seconds(),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error_code = f"ASYNC_DAILY_WORKER_EXCEPTION:{type(exc).__name__}"
                try:
                    failure = await asyncio.to_thread(
                        _fail_from_factory,
                        db_client_fn,
                        run_id=run_id,
                        lease_token=lease_token,
                        error_code=error_code,
                        max_attempts=max_attempts,
                    )
                    failure_status = failure.get("status")
                except Exception as persist_exc:
                    failure_status = f"FAILURE_RECEIPT_ERROR:{type(persist_exc).__name__}"
                LOGGER.exception(
                    "WOW_V17_DAILY_ASYNC_RUN_FAILED run_id=%s error=%s disposition=%s can_execute=false",
                    run_id,
                    type(exc).__name__,
                    failure_status,
                )
        except asyncio.CancelledError:
            raise
        finally:
            if permit is not None:
                permit.release()

def install_daily_async_routes(
    app: FastAPI,
    *,
    auth_callable: Any,
    db_client_fn: Any,
    market_api: Any,
    event_api: Any,
) -> bool:
    """Mount durable submit/status routes and one recoverable worker loop."""
    if getattr(app.state, _ROUTE_STATE_KEY, False):
        return True

    auth = Depends(auth_callable) if callable(auth_callable) else auth_callable

    @app.post(
        "/v17/daily-snapshot-submit",
        dependencies=[auth],
        operation_id="submitWowV17DailySnapshot",
        status_code=202,
    )
    def submit_daily_snapshot(req: AsyncDailySubmitRequest):
        try:
            db = db_client_fn()
            worker_contract_receipt = (
                _require_scope_worker_contract(db, app) if req.prop_scope is not None else None
            )
            run_id = _submit(db, req)
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": (
                        str(exc).split(":", 1)[0]
                        if req.prop_scope is not None and str(exc).startswith("DAILY_SCOPE_WORKER_")
                        else "DAILY_ASYNC_SUBMISSION_PERSISTENCE_FAILED"
                    ),
                    "error_type": type(exc).__name__,
                    "can_execute": False,
                },
            ) from exc
        wake = getattr(app.state, "wow_v17_daily_async_wake", None)
        if isinstance(wake, asyncio.Event):
            try:
                loop = asyncio.get_running_loop()
                loop.call_soon(wake.set)
            except RuntimeError:
                pass
        return {
            "run_id": run_id,
            "run_status": "QUEUED",
            "terminal": False,
            "poll_path": f"/v17/daily-snapshot-run/{run_id}",
            "submitted_at": datetime.now(timezone.utc).isoformat(),
            "worker_contract_receipt": worker_contract_receipt,
            "can_execute": False,
        }

    @app.get(
        "/v17/daily-snapshot-run/{run_id}",
        dependencies=[auth],
        operation_id="getWowV17DailySnapshotRun",
    )
    def get_daily_snapshot_run(run_id: str):
        try:
            row = _read(db_client_fn(), run_id)
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "DAILY_ASYNC_STATUS_UNAVAILABLE",
                    "error_type": type(exc).__name__,
                    "can_execute": False,
                },
            ) from exc
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "DAILY_ASYNC_RUN_NOT_FOUND", "run_id": run_id, "can_execute": False},
            )
        result_payload = row.get("result_payload")
        deployed_sha = (
            result_payload.get("deployed_sha")
            if isinstance(result_payload, dict) and result_payload.get("deployed_sha")
            else _render_deployed_sha()
        )
        return {
            "run_id": row["run_id"],
            "deployed_sha": deployed_sha,
            "run_status": row["run_status"],
            "terminal": row["run_status"] in {"COMPLETED", "FAILED"},
            "submitted_at": row.get("submitted_at"),
            "started_at": row.get("started_at"),
            "completed_at": row.get("completed_at"),
            "attempt_count": row.get("attempt_count"),
            "result_run_id": row.get("result_run_id"),
            "result": result_payload,
            "last_error_code": row.get("last_error_code"),
            "can_execute": False,
        }

    app.state.wow_v17_daily_async_wake = asyncio.Event()

    if not getattr(app.state, _WORKER_STATE_KEY, False):
        @app.on_event("startup")
        async def start_daily_async_worker() -> None:
            task = asyncio.create_task(
                _worker_loop(
                    app,
                    db_client_fn=db_client_fn,
                    market_api=market_api,
                    event_api=event_api,
                )
            )
            tasks = getattr(app.state, "wow_v17_daily_async_tasks", None)
            if tasks is None:
                tasks = set()
                app.state.wow_v17_daily_async_tasks = tasks
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            app.state.wow_v17_daily_async_worker_receipt = {
                "contract": WORKER_CONTRACT,
                "deployed_sha": _render_deployed_sha(),
                "started_at": datetime.now(timezone.utc).isoformat(),
                "last_claim_probe_at": None,
                "last_claim_probe_status": "STARTING",
                "last_claim_worker_sha": None,
                "task": task,
            }

        @app.on_event("shutdown")
        async def stop_daily_async_worker() -> None:
            tasks = tuple(getattr(app.state, "wow_v17_daily_async_tasks", set()) or ())
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

        app.state.wow_v17_daily_async_worker_installed = True

    app.state.wow_v17_daily_async_routes_installed = True
    return True


__all__ = [
    "AsyncDailySubmitRequest",
    "CAN_EXECUTE",
    "TABLE",
    "WORKER_CONTRACT",
    "install_daily_async_routes",
]
