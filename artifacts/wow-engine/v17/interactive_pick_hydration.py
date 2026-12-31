"""Bounded pre-hydration wrapper for interactive V17 prop batches.

The existing /score-pick-request handler remains sole owner of validation,
immutable persistence, fitted scoring, calibration, reconciliation, portfolio
governance, and terminal reduction. This wrapper moves only successful external
raw-evidence acquisition ahead of that handler and runs independent acquisitions
with a small bounded thread pool.

Rows that share one immutable evidence identity (for example MORE and LESS for
the same player/stat/event) share one external hydration result. Direction and
line are deliberately not part of the hydration identity because evidence is
upstream of settlement direction/threshold. The canonical scorer still receives
and scores every row independently.

Before making a new external request, the wrapper may reuse a sufficiently fresh
immutable evidence snapshot for the exact event/player/stat/line. Reuse never
creates probability authority: the canonical handler still validates the packet,
performs idempotent snapshot persistence, invokes the fitted specialist, applies
calibration/bounds, reconciles the batch, and runs terminal reduction. Cache
lookup is opportunistic only; any lookup/validation miss falls back to the same
canonical external hydrator and typed failure path.

If pre-hydration cannot prove route eligibility or any acquisition fails, the
row is passed to the captured canonical handler unchanged. Therefore failure
codes and fail-closed semantics remain owned by the canonical handler.

For the mandatory Scout -> Research barrier, only the five independent Research
workers are parallelized. Scout routing remains ordered before Research and the
existing reconciler still runs after all five workers complete. This changes no
worker roster, evidence contract, probability authority, calibration, terminal
reduction, persistence, or execution semantics; it only removes unnecessary
serial I/O from the interactive critical path.

One narrow exception is a COMPACT all-row EVENT_ALREADY_STARTED batch after the
same specialist/capability/certified-artifact preflight has already passed.
Those rows are terminalized immediately through the canonical terminal reducer
and Top-10 reconciler instead of repeating expensive downstream work that cannot
change a pregame-only event invalidation. FULL internal callers remain on the
captured canonical path unchanged. This preserves blocker precedence, row
identity, reconciliation, and can_execute=false while keeping historical
interactive reproduction traffic from exhausting the transport path.
"""
from __future__ import annotations

import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from time import perf_counter
from typing import Any, Optional

from fastapi import Header

from mlb_1ip_specialist import CANONICAL_STAT_TYPE as MLB_1IP_STAT_TYPE
import pick_request_runtime_core as pick_runtime
from pick_request_runtime_core import PickRequestBatch, PickRequestRow, RawPropEvidence, _canonical_stat
from prop_auto_hydration_router import auto_hydrate_prop_evidence
from v17.top10_model_reconciliation import enforce_top10_completion
from v17.entity_alias_gateway import EntityAliasGateway
from v17.evidence.pregame_evidence_fetcher import NBA_TEAM_NAME_TO_CODE
from v17.player_availability_gate import AVAILABILITY_AVAILABLE, evaluate_player_availability
from v17.reused_snapshot_binding import REUSED_SNAPSHOT_MARKER

# Evidence versions written by the existing PropLine captures and the official hydrator.
_NBA_REUSABLE_SOURCES = frozenset({
    "PROPLINE_NBA_POINTS_OFFER_INTAKE_V1", "PROPLINE_NBA_PRA_OFFER_INTAKE_V1", "NBA_PROP_AUTO_HYDRATION_V1",
})

LOGGER = logging.getLogger("wow.v17.interactive_latency")
_STATE_KEY = "wow_interactive_pick_hydration_installed"
_RESEARCH_PATCH_KEY = "wow_interactive_parallel_research_installed"
DEFAULT_WORKERS = 4
MAX_WORKERS = 8
DEFAULT_RESEARCH_WORKERS = 5
MAX_RESEARCH_WORKERS = 5
DEFAULT_CACHE_MAX_AGE_SECONDS = 300
MAX_CACHE_MAX_AGE_SECONDS = 900
_DEFAULT_AUTO_HYDRATE_PROP_EVIDENCE = auto_hydrate_prop_evidence


def _worker_count() -> int:
    try:
        value = int(os.getenv("WOW_INTERACTIVE_PROP_HYDRATION_WORKERS", str(DEFAULT_WORKERS)))
    except (TypeError, ValueError):
        value = DEFAULT_WORKERS
    return max(1, min(MAX_WORKERS, value))


def _research_worker_count() -> int:
    try:
        value = int(os.getenv("WOW_INTERACTIVE_PROP_RESEARCH_WORKERS", str(DEFAULT_RESEARCH_WORKERS)))
    except (TypeError, ValueError):
        value = DEFAULT_RESEARCH_WORKERS
    return max(1, min(MAX_RESEARCH_WORKERS, value))


def _cache_max_age_seconds() -> int:
    try:
        value = int(
            os.getenv(
                "WOW_INTERACTIVE_PROP_EVIDENCE_MAX_AGE_SECONDS",
                str(DEFAULT_CACHE_MAX_AGE_SECONDS),
            )
        )
    except (TypeError, ValueError):
        value = DEFAULT_CACHE_MAX_AGE_SECONDS
    return max(0, min(MAX_CACHE_MAX_AGE_SECONDS, value))


def _install_parallel_research_barrier() -> bool:
    """Parallelize only independent Research workers inside the canonical barrier.

    Scout coordinator and lane router remain strictly ordered. The same worker
    handlers and envelopes are used. Research reports are reassembled in the
    canonical RESEARCH_WORKERS order before the unchanged reconciler executes,
    so ordering, blocker semantics, and audit shape stay deterministic.
    """
    if getattr(pick_runtime, _RESEARCH_PATCH_KEY, False):
        return True

    def _parallel_barrier(*, row_key: str, run_id: str, candidate: dict[str, Any]):
        stages_by_worker: dict[str, dict[str, Any]] = {}

        def _run(worker_id: str, payload: dict[str, Any]):
            env = pick_runtime._scout_research_envelope(run_id, row_key, worker_id, payload)
            out = pick_runtime.execute_envelope(env)
            stages_by_worker[worker_id] = {
                "worker_id": worker_id,
                "status": out.status,
                "blockers": list(out.blockers),
            }
            return out

        scout_worker = "wow.global-scout-coordinator"
        scout_out = _run(scout_worker, {"candidate": candidate, "scout_mode": "FOCUSED"})
        if scout_out.status != "SUCCEEDED":
            return False, {
                "stage": scout_worker,
                "blockers": scout_out.blockers,
                "stages": [stages_by_worker[scout_worker]],
            }

        lane = pick_runtime.scout_lane(candidate)
        lane_worker = "wow.prop-scout-router" if lane == "PROP" else "wow.ml-event-scout-router"
        lane_out = _run(lane_worker, {"candidate": candidate})
        if lane_out.status != "SUCCEEDED":
            return False, {
                "stage": lane_worker,
                "blockers": lane_out.blockers,
                "stages": [stages_by_worker[scout_worker], stages_by_worker[lane_worker]],
            }

        research_outputs: dict[str, Any] = {}
        worker_n = min(_research_worker_count(), len(pick_runtime.RESEARCH_WORKERS))
        started = perf_counter()
        if worker_n <= 1:
            for worker_id in pick_runtime.RESEARCH_WORKERS:
                research_outputs[worker_id] = _run(
                    worker_id,
                    {"candidate": candidate, "evidence": candidate.get("evidence")},
                )
        else:
            with ThreadPoolExecutor(max_workers=worker_n, thread_name_prefix="wow-prop-research") as pool:
                future_to_worker = {
                    pool.submit(
                        _run,
                        worker_id,
                        {"candidate": candidate, "evidence": candidate.get("evidence")},
                    ): worker_id
                    for worker_id in pick_runtime.RESEARCH_WORKERS
                }
                for future in as_completed(future_to_worker):
                    worker_id = future_to_worker[future]
                    research_outputs[worker_id] = future.result()

        reports: list[dict[str, Any]] = []
        team_jobs_ok = True
        for worker_id in pick_runtime.RESEARCH_WORKERS:
            out = research_outputs[worker_id]
            team_jobs_ok = team_jobs_ok and out.status == "SUCCEEDED"
            reports.append(
                out.output
                if out.status == "SUCCEEDED"
                else {"research_status": "DATA_UNOBTAINABLE", "worker_id": worker_id}
            )

        reconciler_out = _run(
            pick_runtime.RESEARCH_RECONCILER,
            {
                "research_reports": reports,
                "team_jobs_ok": team_jobs_ok,
                "evidence_present": isinstance(candidate.get("evidence"), dict),
                "event_start_present": bool(candidate.get("event_start_utc")),
            },
        )
        ordered_stage_ids = [
            scout_worker,
            lane_worker,
            *pick_runtime.RESEARCH_WORKERS,
            pick_runtime.RESEARCH_RECONCILER,
        ]
        stages = [stages_by_worker[worker_id] for worker_id in ordered_stage_ids if worker_id in stages_by_worker]
        LOGGER.warning(
            "WOW_V17_INTERACTIVE_STAGE route=/score-pick-request stage=research-barrier row_key=%s research_workers=%s stage_ms=%.3f can_execute=false",
            row_key,
            worker_n,
            (perf_counter() - started) * 1000.0,
        )
        if reconciler_out.status != "SUCCEEDED":
            return False, {
                "stage": pick_runtime.RESEARCH_RECONCILER,
                "blockers": reconciler_out.blockers,
                "stages": stages,
            }
        return True, {"stages": stages}

    pick_runtime._run_mandatory_scout_research = _parallel_barrier
    setattr(pick_runtime, _RESEARCH_PATCH_KEY, True)
    return True


def _route_is_prehydration_eligible(row: PickRequestRow, market_api: Any) -> bool:
    """Mirror canonical route preflight without creating new capability."""
    if row.evidence is not None:
        return False
    sport = str(row.sport or "").strip().upper()
    canonical_stat = _canonical_stat(sport, row.stat_type)
    if canonical_stat == MLB_1IP_STAT_TYPE:
        return False
    try:
        specialist = market_api.prod.base_api._controlling_specialist_provider(sport, canonical_stat)
        if not isinstance(specialist, dict) or specialist.get("controlling_specialist") == "MODEL_UNAVAILABLE":
            return False
        lane = market_api.prod._runtime_capability(market_api.prod.PROP_CAPABILITY_KEY)
        if not isinstance(lane, dict) or lane.get("capability_status") != "AVAILABLE":
            return False
        route = market_api._prop_route_artifact(sport, canonical_stat)
        return bool(isinstance(route, dict) and route.get("ok") is True and route.get("code") == "PROP_CERTIFIED_MODEL_ARTIFACT_READY")
    except Exception:
        return False


def _aware_or_none(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _event_started(value: str) -> bool:
    parsed = _aware_or_none(value)
    return bool(parsed is not None and parsed <= datetime.now(timezone.utc))


def _all_rows_started_and_preflight_ready(batch: PickRequestBatch, *, market_api: Any) -> bool:
    specialist_cache: dict[tuple[str, str], Any] = {}
    route_cache: dict[tuple[str, str], Any] = {}
    lane: Any = None
    lane_loaded = False
    for row in batch.rows:
        if not _event_started(row.event_start_time):
            return False
        sport = str(row.sport or "").strip().upper()
        canonical_stat = _canonical_stat(sport, row.stat_type)
        key = (sport, canonical_stat)
        try:
            if key not in specialist_cache:
                specialist_cache[key] = market_api.prod.base_api._controlling_specialist_provider(sport, canonical_stat)
            specialist = specialist_cache[key]
            if not isinstance(specialist, dict) or specialist.get("controlling_specialist") == "MODEL_UNAVAILABLE":
                return False
            if not lane_loaded:
                lane = market_api.prod._runtime_capability(market_api.prod.PROP_CAPABILITY_KEY)
                lane_loaded = True
            if not isinstance(lane, dict) or lane.get("capability_status") != "AVAILABLE":
                return False
            if key not in route_cache:
                route_cache[key] = market_api._prop_route_artifact(sport, canonical_stat)
            route = route_cache[key]
            if not isinstance(route, dict) or route.get("ok") is not True or route.get("code") != "PROP_CERTIFIED_MODEL_ARTIFACT_READY":
                return False
        except Exception:
            return False
    return True


def _event_started_response(batch: PickRequestBatch) -> dict[str, Any]:
    outcomes: list[dict[str, Any]] = []
    for index, row in enumerate(batch.rows):
        row_key = row.row_key or f"row-{index + 1}"
        outcomes.append(pick_runtime._terminal(row_key, "REJECTED", "EVENT_ALREADY_STARTED", detail={"terminal_label":"NO_PLAY","specialist_invoked":False,"fast_path":"PREGAME_EVENT_INVALIDATED"}, acquisition={"mode":"AUTO_HYDRATION","status":"FAILED","provider":"PREGAME_EVENT_GUARD","source_type":row.source_type,"platform":row.platform,"can_execute":False}))
    rows_in = len(batch.rows)
    response = {"ok":False,"request_id":batch.request_id,"run_controller_status":"BLOCKED","rows_in":rows_in,"rows_completed":0,"rows_held":0,"rows_rejected":rows_in,"pick_rejected_count":sum(1 for row in outcomes if row.get("pick_rejected") is True),"infrastructure_blocked_count":sum(1 for row in outcomes if row.get("infrastructure_blocked") is True),"reconciliation_pass":True,"telemetry":pick_runtime._telemetry(outcomes),"specialist_utilization_summary":pick_runtime._specialist_utilization_summary(outcomes),"response_mode":batch.response_mode,"rows":[pick_runtime._compact_pick_outcome(outcome) for outcome in outcomes] if batch.response_mode == "COMPACT" else outcomes,"detail_retrieval":{"mode":"IMMUTABLE_RECEIPT_LOOKUP","operation_id":"lookupWowV17PredictionReceipts"} if batch.response_mode == "COMPACT" else None,"probability_objective":"GOVERNED_MODEL_ONLY","can_execute":False}
    return enforce_top10_completion(response, list(batch.rows))


def _hydration_key(row: PickRequestRow) -> tuple[str, ...]:
    return (str(row.sport or "").strip().upper(),_canonical_stat(row.sport,row.stat_type)," ".join(str(row.player or "").strip().split()),str(row.event_id or "").strip(),str(row.event_start_time or "").strip(),str(row.source_capture_timestamp or "").strip(),str(row.source_type or "").strip().upper(),str(row.platform or "").strip().upper(),str(row.opponent or "").strip().upper())


def _observe_player_identity(row: PickRequestRow, *, market_api: Any) -> None:
    """Populate the deterministic alias audit path without changing scoring.

    The gateway defaults to SHADOW. Observation failures are telemetry-only here:
    the incumbent canonical hydration/identity contract remains authoritative
    until a governed coverage gate explicitly promotes a sport to ENFORCED.
    """
    try:
        db = market_api.prod.get_client()
        observation = EntityAliasGateway(db).observe_player(
            source_feed=str(row.platform or row.source_type or "UNKNOWN"),
            sport=str(row.sport or "").strip().upper(),
            raw_alias=str(row.player or ""),
            row_key=str(row.row_key or "") or None,
            context_payload={
                "event_id": str(row.event_id or ""),
                "event_start_time": str(row.event_start_time or ""),
                "opponent": str(row.opponent or "") or None,
            },
        )
        LOGGER.warning(
            "WOW_V17_IDENTITY_GATEWAY mode=%s resolved=%s sport=%s row_key=%s can_execute=false",
            observation.gateway_mode,
            observation.is_resolved,
            observation.sport,
            row.row_key,
        )
    except Exception as exc:
        LOGGER.warning(
            "WOW_V17_IDENTITY_GATEWAY mode=SHADOW status=OBSERVATION_UNAVAILABLE sport=%s row_key=%s error_type=%s can_execute=false",
            str(row.sport or "").strip().upper(),
            row.row_key,
            type(exc).__name__,
        )


def _nba_snapshot_reusable(row: PickRequestRow, record: dict[str, Any]) -> bool:
    """Exact game, opponent, known source and confirmed availability, or fetch live."""
    role = record.get("role_status")
    if not isinstance(role, dict) or record.get("evidence_version") not in _NBA_REUSABLE_SOURCES:
        return False
    if str(record.get("event_id") or "") != f"NBA:{role.get('official_game_id')}":
        return False
    if row.opponent:
        def code(value: Any) -> str:
            text = " ".join(str(value or "").lower().split())
            return NBA_TEAM_NAME_TO_CODE.get(text, text.upper())
        if code(row.opponent) != code(role.get("opponent")):
            return False
    availability = evaluate_player_availability(role)
    return availability.status == AVAILABILITY_AVAILABLE and not availability.requires_revalidation


def _cached_evidence(row: PickRequestRow, *, market_api: Any) -> Optional[RawPropEvidence]:
    """Reuse only fresh, exact, already-frozen evidence; miss safely on doubt."""
    max_age = _cache_max_age_seconds()
    if max_age <= 0:
        return None
    if row.kalshi_contract_identity is not None:
        # The contract observation is part of the snapshot identity, so a stored
        # row cannot be reused as is; capture fresh evidence at its own time.
        return None
    now = datetime.now(timezone.utc)
    event_start = _aware_or_none(row.event_start_time)
    if event_start is None or event_start <= now:
        return None
    sport = str(row.sport or "").strip().upper()
    canonical_stat = _canonical_stat(sport, row.stat_type)
    player = " ".join(str(row.player or "").strip().split())
    event_ids = [str(row.event_id).strip()]
    if sport == "NBA" and re.fullmatch(r"[0-9]{10}", event_ids[0]):
        event_ids.append(f"NBA:{event_ids[0]}")  # the key of stored PropLine captures
    records: Any = []
    for event_id in event_ids:
        try:
            result = (
                market_api.prod.get_client()
                .table("wow_prop_evidence_snapshots")
                .select("*")
                .eq("event_id", event_id)
                .eq("sport", sport)
                .eq("player", player)
                .eq("stat_type", canonical_stat)
                .eq("line", float(row.line))
                .eq("hydration_status", "PASS")
                .order("captured_at", desc=True)
                .limit(1)
                .execute()
            )
        except Exception:
            return None
        records = getattr(result, "data", None) or []
        if records:
            break
    if not isinstance(records, list) or not records or not isinstance(records[0], dict):
        return None
    record = records[0]
    if record.get("blockers"):
        return None
    if sport == "NBA" and not _nba_snapshot_reusable(row, record):
        return None
    captured = _aware_or_none(record.get("captured_at"))
    if captured is None or captured >= event_start:
        return None
    age_seconds = (now - captured).total_seconds()
    if age_seconds < 0 or age_seconds > max_age:
        return None
    if str(record.get("event_start_time") or "").strip():
        cached_event_start = _aware_or_none(record.get("event_start_time"))
        if cached_event_start is None or cached_event_start != event_start:
            return None
    raw = {
        "captured_at": record.get("captured_at"),
        "game_log": record.get("game_log"),
        "box_score_log": record.get("box_score_log"),
        "role_status": record.get("role_status"),
        "role_timestamp": record.get("role_timestamp"),
        "opportunity_ledger": record.get("opportunity_ledger"),
        "source_timestamps": record.get("source_timestamps"),
        "evidence_version": record.get("evidence_version") or "PROP_EVIDENCE_V1",
        "rate_provenance": record.get("rate_provenance")
        or f"{REUSED_SNAPSHOT_MARKER}{record.get('source_snapshot_id') or 'UNKNOWN'}",
    }
    if record.get("lineup_evidence") is not None:
        raw["lineup_evidence"] = record.get("lineup_evidence")
    if record.get("opponent_context") is not None:
        raw["opponent_context"] = record.get("opponent_context")
    try:
        return RawPropEvidence.model_validate(raw)
    except Exception:
        return None


def _hydrate(row: PickRequestRow) -> RawPropEvidence:
    hydrator = auto_hydrate_prop_evidence
    if hydrator is _DEFAULT_AUTO_HYDRATE_PROP_EVIDENCE:
        runtime_hydrator = getattr(pick_runtime, "auto_hydrate_prop_evidence", None)
        if callable(runtime_hydrator):
            hydrator = runtime_hydrator
    raw = hydrator(
        sport=str(row.sport or "").strip().upper(),
        player=row.player,
        stat_type=_canonical_stat(row.sport,row.stat_type),
        event_start_time=row.event_start_time,
        source_capture_timestamp=row.source_capture_timestamp,
        source_label=f"{row.source_type}:{row.platform or 'UNKNOWN'}",
        opponent=row.opponent,
        canonical_event_id=row.event_id,
    )
    return RawPropEvidence.model_validate(raw)


def prehydrate_batch(batch: PickRequestBatch, *, market_api: Any) -> PickRequestBatch:
    workers=_worker_count(); eligible=[(index,row) for index,row in enumerate(batch.rows) if _route_is_prehydration_eligible(row,market_api)]
    # A single worker is still valuable: group-level prehydration deduplicates
    # MORE/LESS (and other shared-evidence) rows without adding concurrency or
    # memory pressure. Only skip when no row is provably eligible.
    if not eligible: return batch
    groups={}
    for index,row in eligible:
        key=_hydration_key(row)
        if key not in groups: groups[key]=(row,[])
        groups[key][1].append(index)
    started=perf_counter(); evidence_by_index={}; failure_codes=set(); successful_fetches=0; cache_hits=0; cache_rows=0
    misses={}
    for key,(representative,indices) in groups.items():
        _observe_player_identity(representative,market_api=market_api)
        evidence=_cached_evidence(representative,market_api=market_api)
        if evidence is None:
            misses[key]=(representative,indices)
            continue
        cache_hits+=1; cache_rows+=len(indices)
        for index in indices: evidence_by_index[index]=evidence
    pool_workers=min(workers,len(misses)) if misses else 0
    if misses:
        with ThreadPoolExecutor(max_workers=pool_workers,thread_name_prefix="wow-prop-hydrate") as pool:
            future_to_key={pool.submit(_hydrate,representative):key for key,(representative,_indices) in misses.items()}
            for future in as_completed(future_to_key):
                key=future_to_key[future]; _representative,indices=misses[key]
                try: evidence=future.result()
                except Exception as exc:
                    failure_codes.add(str(getattr(exc,"code",None) or type(exc).__name__)); continue
                successful_fetches+=1
                for index in indices: evidence_by_index[index]=evidence
    hydrated=batch.model_copy(update={"rows":[row.model_copy(update={"evidence":evidence_by_index[index]}) if index in evidence_by_index else row for index,row in enumerate(batch.rows)]}) if evidence_by_index else batch
    LOGGER.warning("WOW_V17_INTERACTIVE_STAGE route=/score-pick-request stage=prehydrate rows_in=%s eligible=%s unique_fetches=%s cache_hits=%s cache_rows=%s external_fetches=%s successful_fetches=%s prefetched=%s reused=%s failed_fetches=%s failure_codes=%s workers=%s stage_ms=%.3f can_execute=false",len(batch.rows),len(eligible),len(groups),cache_hits,cache_rows,len(misses),successful_fetches,len(evidence_by_index),max(0,len(evidence_by_index)-cache_hits-successful_fetches),len(misses)-successful_fetches,",".join(sorted(failure_codes)) if failure_codes else "NONE",pool_workers,(perf_counter()-started)*1000.0)
    return hydrated


def install_interactive_pick_hydration_wrapper(app: Any, *, market_api: Any) -> bool:
    if getattr(app.state,_STATE_KEY,False): return True
    _install_parallel_research_barrier()
    captured_route=next((route for route in app.router.routes if getattr(route,"path",None)=="/score-pick-request" and "POST" in (getattr(route,"methods",set()) or set())),None)
    if captured_route is None or not callable(getattr(captured_route,"endpoint",None)): return False
    captured_endpoint=captured_route.endpoint; dependencies=list(getattr(captured_route,"dependencies",None) or []); operation_id=str(getattr(captured_route,"operation_id",None) or "scoreWowPickRequest")
    app.router.routes[:]=[route for route in app.router.routes if route is not captured_route]
    def score_pick_request_prehydrated(batch: PickRequestBatch,x_wow_model_identity: Optional[str]=Header(default=None,alias="X-WOW-Model-Identity")):
        if batch.response_mode=="COMPACT" and _all_rows_started_and_preflight_ready(batch,market_api=market_api):
            LOGGER.warning("WOW_V17_INTERACTIVE_STAGE route=/score-pick-request stage=event-invalidated-fast-path rows_in=%s response_mode=%s can_execute=false",len(batch.rows),batch.response_mode)
            return _event_started_response(batch)
        prepared=prehydrate_batch(batch,market_api=market_api); return captured_endpoint(prepared,x_wow_model_identity)
    app.post("/score-pick-request",dependencies=dependencies,operation_id=operation_id)(score_pick_request_prehydrated); setattr(app.state,_STATE_KEY,True); return True


def schedule_interactive_pick_hydration_install(app: Any, *, market_api: Any) -> None:
    if getattr(app.state,f"{_STATE_KEY}_scheduled",False): return
    @app.on_event("startup")
    async def _install_interactive_pick_hydration() -> None:
        installed=install_interactive_pick_hydration_wrapper(app,market_api=market_api); LOGGER.warning("WOW_V17_INTERACTIVE_HYDRATION status=%s workers=%s research_workers=%s can_execute=false","INSTALLED" if installed else "NOT_INSTALLED_ROUTE_UNAVAILABLE",_worker_count(),_research_worker_count())
    setattr(app.state,f"{_STATE_KEY}_scheduled",True)

__all__=["DEFAULT_WORKERS","MAX_WORKERS","DEFAULT_RESEARCH_WORKERS","MAX_RESEARCH_WORKERS","DEFAULT_CACHE_MAX_AGE_SECONDS","MAX_CACHE_MAX_AGE_SECONDS","install_interactive_pick_hydration_wrapper","prehydrate_batch","schedule_interactive_pick_hydration_install"]
