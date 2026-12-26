from __future__ import annotations

import asyncio
import hmac
import logging
import os
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException

from .bounded_cohort import run_bounded_capture_only_cohort_once
from .dispatch_queue import DispatchLeaseLost, claim_next_dispatch, finish_dispatch
from .http_client import ReadOnlyJsonClient
from .operational_cycle import VERIFIED_HOURLY_TARGETS
from .shadow_cohort import HourlyCohortTarget, _settle_ready_predictions


_logger = logging.getLogger("wow.kalshi_weather_v2.empirical_cohort")
_tasks: set[asyncio.Task] = set()


def _weather_memory_pressure() -> tuple[bool, float | None]:
    """Shed noncritical shadow collection when the shared web process is near OOM."""
    candidates = (
        (Path("/sys/fs/cgroup/memory.current"), Path("/sys/fs/cgroup/memory.max")),
        (
            Path("/sys/fs/cgroup/memory/memory.usage_in_bytes"),
            Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
        ),
    )
    sample: tuple[int, int] | None = None
    for current_path, limit_path in candidates:
        try:
            current_text = current_path.read_text(encoding="utf-8").strip()
            limit_text = limit_path.read_text(encoding="utf-8").strip()
            if not current_text or not limit_text or limit_text.lower() == "max":
                continue
            current = int(current_text)
            limit = int(limit_text)
        except (OSError, ValueError):
            continue
        if current >= 0 and limit > 0:
            sample = (current, limit)
            break

    if sample is None:
        return False, None

    try:
        max_ratio = float(os.getenv("WOW_KALSHI_WEATHER_EMPIRICAL_MAX_MEMORY_RATIO", "0.85"))
    except ValueError:
        max_ratio = 0.85
    max_ratio = max(0.50, min(max_ratio, 0.95))
    ratio = sample[0] / sample[1]
    return ratio >= max_ratio, ratio


def _automated_shadow_targets() -> tuple[HourlyCohortTarget, ...]:
    """Mirror governed operational targets into the bounded empirical collector.

    Exact settlement identity remains controlled by frozen Kalshi rules. These
    coordinates are forecast-grid references only.
    """
    return tuple(
        HourlyCohortTarget(
            index_city=target.index_city,
            expected_location=target.expected_location,
            forecast_latitude=target.forecast_latitude,
            forecast_longitude=target.forecast_longitude,
            forecast_reference_note=target.forecast_reference_note,
            enabled=target.enabled,
        )
        for target in VERIFIED_HOURLY_TARGETS
    )


def _scheduled_shadow_targets() -> tuple[HourlyCohortTarget, ...]:
    """Keep the empirical collector pinned to the Miami hourly pilot only.

    No automatic rotation or fallback to another city is allowed. An explicit
    non-Miami override is a configuration blocker, not permission to expand.
    """
    enabled = tuple(target for target in _automated_shadow_targets() if target.enabled)
    if not enabled:
        return ()
    pinned_city = os.getenv("WOW_KALSHI_WEATHER_EMPIRICAL_TARGET_CITY", "miami").strip().lower()
    if pinned_city != "miami":
        return ()
    return tuple(target for target in enabled if target.index_city == "miami")[:1]


def _run_bounded_shadow_cycle(*, db_client_fn: Callable[[], object]):
    # Capture and grading remain separate operations. Settlement can run only
    # on the explicitly owned singleton and is capped to avoid replay storms.
    targets = _scheduled_shadow_targets()
    if len(targets) != 1 or targets[0].index_city != "miami":
        raise RuntimeError("MIAMI_ONLY_TARGET_CONFIGURATION_INVALID")
    result = run_bounded_capture_only_cohort_once(
        db_client_fn=db_client_fn,
        targets=targets,
    )
    if (
        os.getenv("WOW_KALSHI_WEATHER_ISOLATED_CAPTURE_OWNER", "0") != "1"
        or os.getenv("WOW_KALSHI_WEATHER_ISOLATED_SETTLEMENT_ENABLED", "0") != "1"
    ):
        return result

    failures: list[str] = []
    settled = 0
    http = ReadOnlyJsonClient()
    try:
        settled = _settle_ready_predictions(
            db_client_fn(),
            http,
            datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            failures,
            max_attempts=2,
        )
    except Exception as exc:
        failures.append(f"BOUNDED_SETTLEMENT:{type(exc).__name__}")
    finally:
        http.close()
    return replace(
        result,
        predictions_settled=settled,
        settlement_failures=tuple(failures),
    )


def _run_fenced_dispatch_once(*, db_client_fn: Callable[[], object]) -> dict[str, object]:
    """Run one bounded collection pass under an atomic, expiring writer lease."""
    worker_id = str(uuid4())
    lease = claim_next_dispatch(
        db_client_fn,
        worker_id=worker_id,
        lease_seconds=900,
    )
    if lease is None:
        return {
            "status": "NO_DISPATCH_READY",
            "probability_publishable": False,
            "can_execute": False,
        }

    try:
        result = _run_bounded_shadow_cycle(db_client_fn=db_client_fn)
        clean_pass = (
            result.status == "EMPIRICAL_SHADOW_COHORT_PASS"
            and not result.capture_failures
            and not result.supplemental_failures
            and not result.settlement_failures
            and not result.market_microstructure_failures
        )
        dispatch_status = (
            "COMPLETED"
            if clean_pass
            else ("PENDING" if lease.attempts < 3 else "FAILED")
        )
        finish_dispatch(
            db_client_fn,
            dispatch_id=lease.dispatch_id,
            worker_id=lease.worker_id,
            fencing_token=lease.fencing_token,
            status=dispatch_status,
            error_code=None if clean_pass else "SHADOW_COHORT_PARTIAL",
            result=asdict(result),
        )
        return {
            **asdict(result),
            "dispatch_id": lease.dispatch_id,
            "fencing_token": lease.fencing_token,
            "queue_status": dispatch_status,
            "status": (
                "DISPATCH_COMPLETED"
                if clean_pass
                else ("DISPATCH_PARTIAL_REQUEUED" if dispatch_status == "PENDING" else "DISPATCH_FAILED")
            ),
            "probability_publishable": False,
            "can_execute": False,
        }
    except DispatchLeaseLost:
        # A reclaimed/expired worker must never try an un-fenced fallback write.
        raise
    except Exception as exc:
        finish_dispatch(
            db_client_fn,
            dispatch_id=lease.dispatch_id,
            worker_id=lease.worker_id,
            fencing_token=lease.fencing_token,
            status="PENDING" if lease.attempts < 3 else "FAILED",
            error_code=type(exc).__name__,
            result={"error_type": type(exc).__name__, "can_execute": False},
        )
        raise


def install_empirical_cohort_scheduler(
    app: FastAPI,
    *,
    db_client_fn: Callable[[], object],
) -> None:
    """Install bounded automated Weather calibration collection plus trigger.

    The shared web process captures one representative threshold sibling for
    the Miami hourly pilot only. Historical settlement backlog is kept
    out of this process boundary so old rows cannot recycle the production API.
    Exact sibling contracts remain available through authenticated on-demand
    Weather routes.

    Nothing here can promote model capability, publish an uncertified
    probability, or execute a trade. Queue-driven mode is the only supported
    external scheduler for this isolated pilot.
    """
    if getattr(app.state, "kalshi_weather_empirical_scheduler_installed", False):
        return
    app.state.kalshi_weather_empirical_scheduler_installed = True

    @app.post(
        "/internal/kalshi-weather/v17/empirical-cohort/cron-run",
        operation_id="runKalshiWeatherV17EmpiricalCohortCron",
        include_in_schema=False,
    )
    def _cron_run(
        x_wow_weather_cohort_key: str | None = Header(
            default=None,
            alias="X-WOW-Weather-Cohort-Key",
        ),
    ):
        expected = os.getenv("WOW_KALSHI_WEATHER_COHORT_KEY", "")
        supplied = str(x_wow_weather_cohort_key or "")
        if not expected:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "KALSHI_WEATHER_COHORT_TRIGGER_UNCONFIGURED",
                    "probability_publishable": False,
                    "can_execute": False,
                },
            )
        if not supplied or not hmac.compare_digest(supplied, expected):
            raise HTTPException(
                status_code=401,
                detail={
                    "code": "KALSHI_WEATHER_COHORT_TRIGGER_UNAUTHORIZED",
                    "probability_publishable": False,
                    "can_execute": False,
                },
            )
        if os.getenv("WOW_KALSHI_WEATHER_EMPIRICAL_DISPATCH_QUEUE_ENABLED", "0") != "1":
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "KALSHI_WEATHER_DISPATCH_QUEUE_DISABLED",
                    "probability_publishable": False,
                    "can_execute": False,
                },
            )
        under_pressure, memory_ratio = _weather_memory_pressure()
        if under_pressure:
            _logger.warning(
                "WOW_KALSHI_WEATHER_EMPIRICAL_COHORT status=SKIPPED_MEMORY_PRESSURE trigger=EXTERNAL_LEAST_PRIVILEGE_SCHEDULER memory_ratio=%.4f probability_publishable=false can_execute=false",
                memory_ratio or 0.0,
            )
            return {
                "status": "SKIPPED_MEMORY_PRESSURE",
                "trigger": "EXTERNAL_LEAST_PRIVILEGE_SCHEDULER",
                "collection_mode": "BOUNDED_ROTATING_CAPTURE_ONLY_SHADOW",
                "memory_ratio": memory_ratio,
                "probability_publishable": False,
                "can_execute": False,
            }

        try:
            result = _run_fenced_dispatch_once(db_client_fn=db_client_fn)
        except DispatchLeaseLost as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "LEASE_LOST",
                    "dispatch_id": exc.dispatch_id,
                    "probability_publishable": False,
                    "can_execute": False,
                },
            ) from exc
        return {
            **result,
            "trigger": "AUTHENTICATED_FENCED_QUEUE_DISPATCH",
            "collection_mode": "BOUNDED_ROTATING_CAPTURE_ONLY_SHADOW",
            "probability_publishable": False,
            "can_execute": False,
        }

    @app.on_event("startup")
    async def _schedule_empirical_cohort() -> None:
        if os.getenv("WOW_KALSHI_WEATHER_EMPIRICAL_DISPATCH_QUEUE_ENABLED", "0") == "1":
            if os.getenv("WOW_KALSHI_WEATHER_EMPIRICAL_COHORT_ENABLED", "0") == "1":
                _logger.error(
                    "WOW_KALSHI_WEATHER_EMPIRICAL_COHORT status=MULTIPLE_SCHEDULERS_BLOCKED probability_publishable=false can_execute=false"
                )
            else:
                _logger.warning(
                    "WOW_KALSHI_WEATHER_EMPIRICAL_COHORT status=QUEUE_DRIVEN_NO_IN_PROCESS_WRITER probability_publishable=false can_execute=false"
                )
            return
        if os.getenv("WOW_KALSHI_WEATHER_EMPIRICAL_COHORT_ENABLED", "0") != "1":
            _logger.warning(
                "WOW_KALSHI_WEATHER_EMPIRICAL_COHORT status=DISABLED probability_publishable=false can_execute=false"
            )
            return
        try:
            interval_seconds = int(
                os.getenv("WOW_KALSHI_WEATHER_EMPIRICAL_COHORT_INTERVAL_SECONDS", "900")
            )
        except ValueError:
            interval_seconds = 900
        interval_seconds = max(300, interval_seconds)
        try:
            initial_delay_seconds = int(
                os.getenv("WOW_KALSHI_WEATHER_EMPIRICAL_INITIAL_DELAY_SECONDS", "45")
            )
        except ValueError:
            initial_delay_seconds = 45
        initial_delay_seconds = max(0, min(initial_delay_seconds, 300))
        task = asyncio.create_task(
            _run_bounded_shadow_loop(
                db_client_fn=db_client_fn,
                interval_seconds=interval_seconds,
                initial_delay_seconds=initial_delay_seconds,
            )
        )
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)


async def _run_bounded_shadow_loop(
    *,
    db_client_fn: Callable[[], object],
    interval_seconds: int,
    initial_delay_seconds: int = 45,
) -> None:
    initial_delay = max(0, min(int(initial_delay_seconds), 300))
    _logger.warning(
        "WOW_KALSHI_WEATHER_EMPIRICAL_COHORT status=STARTED collection_mode=BOUNDED_ROTATING_CAPTURE_ONLY_SHADOW interval_seconds=%s initial_delay_seconds=%s max_targets=%s probability_publishable=false can_execute=false",
        interval_seconds,
        initial_delay,
        os.getenv("WOW_KALSHI_WEATHER_EMPIRICAL_MAX_TARGETS", "1"),
    )
    if initial_delay:
        await asyncio.sleep(float(initial_delay))
    while True:
        try:
            under_pressure, memory_ratio = _weather_memory_pressure()
            if under_pressure:
                _logger.warning(
                    "WOW_KALSHI_WEATHER_EMPIRICAL_COHORT status=SKIPPED_MEMORY_PRESSURE collection_mode=BOUNDED_ROTATING_CAPTURE_ONLY_SHADOW memory_ratio=%.4f probability_publishable=false can_execute=false",
                    memory_ratio or 0.0,
                )
                await asyncio.sleep(interval_seconds)
                continue

            result = await asyncio.to_thread(
                _run_bounded_shadow_cycle,
                db_client_fn=db_client_fn,
            )
            _logger.warning(
                "WOW_KALSHI_WEATHER_EMPIRICAL_COHORT status=%s collection_mode=BOUNDED_ROTATING_CAPTURE_ONLY_SHADOW targets=%s discovered=%s captured=%s skipped=%s supplemental=%s market_microstructure=%s settled=%s capture_failures=%s supplemental_failures=%s market_microstructure_failures=%s settlement_failures=%s failure_samples=%s probability_publishable=false can_execute=false",
                result.status,
                result.targets_checked,
                result.contracts_discovered,
                result.samples_captured,
                result.samples_skipped_existing,
                result.supplemental_snapshots_captured,
                result.market_microstructure_snapshots_captured,
                result.predictions_settled,
                len(result.capture_failures),
                len(result.supplemental_failures),
                len(result.market_microstructure_failures),
                len(result.settlement_failures),
                list(result.capture_failures[:6]),
            )
        except Exception as exc:
            _logger.exception(
                "WOW_KALSHI_WEATHER_EMPIRICAL_COHORT status=FAILED collection_mode=BOUNDED_ROTATING_CAPTURE_ONLY_SHADOW error_type=%s probability_publishable=false can_execute=false",
                type(exc).__name__,
            )
        await asyncio.sleep(interval_seconds)
