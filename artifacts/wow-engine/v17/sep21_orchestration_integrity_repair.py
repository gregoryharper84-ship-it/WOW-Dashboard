"""Sep-21 V17 orchestration-integrity repairs shared by WOW and LLP.

These repairs change orchestration/accounting only. They do not change model
weights, probabilities, calibration thresholds, ranking, terminal authority, or
execution posture.
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Any

CAN_EXECUTE = False

_DAILY_CONTEXT: ContextVar[dict[str, Any] | None] = ContextVar(
    "wow_v17_sep21_daily_context", default=None
)

_DAILY_REPAIR_ORIGINALS: dict[str, Any] | None = None
_DAILY_REPAIR_WRAPPERS: dict[str, Any] | None = None
_RUNDOWN_REPAIR_ORIGINAL: Any | None = None
_RUNDOWN_REPAIR_WRAPPER: Any | None = None

_DAILY_REPAIR_ATTRS = (
    "acquire_daily_prop_snapshots",
    "_prop_manifest_rows",
    "classify_stage_status",
    "run_daily_snapshot",
)
_DAILY_REPAIR_FLAG = "_v17_sep21_current_acquisition_repair_installed"
_RUNDOWN_REPAIR_FLAG = "_v17_sep21_rundown_quota_circuit_installed"


def force_daily_prop_acquisition() -> bool:
    """Read the trusted server orchestration flag, never client-provided input."""
    context = _DAILY_CONTEXT.get()
    return bool(context is not None and context.get("force_current_acquisition"))


def install_daily_current_acquisition_repair() -> bool:
    """Acquire now, then separately account for existing canonical slate rows.

    The old flow could score persisted canonical rows while reporting zero current
    acquisition. A tempting repair is to keep only current producer receipts, but
    that would incorrectly erase valid NFL/WNBA/user-board rows because today's
    autonomous Daily producer is MLB-specific. Instead, force the producer once,
    keep the full requested-date canonical manifest, and explicitly partition the
    accounting into current-run receipt-backed rows vs preexisting canonical rows.
    """
    global _DAILY_REPAIR_ORIGINALS, _DAILY_REPAIR_WRAPPERS
    from v17 import daily_snapshot_runtime as daily
    from v17.prop_sport_parity import prop_sport_parity_summary

    if getattr(daily, _DAILY_REPAIR_FLAG, False):
        return True

    original_run = daily.run_daily_snapshot
    original_manifest = daily._prop_manifest_rows
    original_acquire = daily.acquire_daily_prop_snapshots
    original_classify = daily.classify_stage_status
    _DAILY_REPAIR_ORIGINALS = {
        "acquire_daily_prop_snapshots": original_acquire,
        "_prop_manifest_rows": original_manifest,
        "classify_stage_status": original_classify,
        "run_daily_snapshot": original_run,
    }

    def tracked_acquire(*args: Any, **kwargs: Any) -> dict[str, Any]:
        result = original_acquire(*args, **kwargs)
        context = _DAILY_CONTEXT.get()
        if context is not None:
            context["acquisition"] = result
        return result

    def current_manifest(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        context = _DAILY_CONTEXT.get()
        if context is not None and context.get("force_current_acquisition"):
            context["manifest_calls"] = int(context.get("manifest_calls") or 0) + 1
        # Preserve current canonical rows on the first read so the producer can
        # prioritize exact stale identities. Daily explicitly reads the trusted
        # context flag and still acquires once; it no longer needs to pretend
        # the first canonical read was empty. The second read verifies writes.
        return original_manifest(*args, **kwargs)

    def binding_aware_classify(payload: Any) -> str:
        if isinstance(payload, dict):
            mismatch = payload.get("evidence_handoff_schema_mismatch")
            if payload.get("run_validity_status") == "RUN_INVALID_EVIDENCE_BINDING":
                return "INVALID"
            if isinstance(mismatch, dict) and mismatch.get("status") == "FAIL":
                return "INVALID"
        return original_classify(payload)

    def repaired_run(
        req: Any,
        *,
        db: Any,
        market_api: Any,
        event_api: Any,
        _heavy_permit: Any = None,
    ) -> dict[str, Any]:
        lanes = set(getattr(req, "lanes", []) or [])
        force = "PROPS" in lanes and int(getattr(req, "max_props", 0) or 0) > 0
        if not force:
            response = original_run(
                req,
                db=db,
                market_api=market_api,
                event_api=event_api,
                _heavy_permit=_heavy_permit,
            )
            if "PROPS" in lanes and isinstance(response, dict):
                response["prop_sport_parity"] = prop_sport_parity_summary()
                response["can_execute"] = False
            return response

        requested_mode = str(getattr(req, "response_mode", "COMPACT") or "COMPACT").upper()
        full_req = req.model_copy(update={"response_mode": "FULL"})
        context = {
            "force_current_acquisition": True,
            "manifest_calls": 0,
            "acquisition": None,
        }
        token = _DAILY_CONTEXT.set(context)
        try:
            response = original_run(
                full_req,
                db=db,
                market_api=market_api,
                event_api=event_api,
                _heavy_permit=_heavy_permit,
            )
        finally:
            _DAILY_CONTEXT.reset(token)

        acquisition = response.get("prop_acquisition")
        lane = (response.get("lane_reconciliation") or {}).get("PROPS")
        if isinstance(acquisition, dict) and isinstance(lane, dict):
            counts = daily._acquisition_counts(acquisition)
            handoff = lane.get("handoff_reconciliation") or {}
            canonical_rows = int(handoff.get("canonical_rows") or lane.get("manifest_count") or 0)
            current_rows = int(handoff.get("canonical_rows_from_current_acquisition") or 0)
            preexisting_rows = max(canonical_rows - current_rows, 0)

            # Current producer counts and canonical slate counts are separate
            # populations. Never call preexisting NFL/WNBA/user-board rows
            # "duplicates" of this producer run.
            lane["current_run_discovered_raw"] = counts["lane_discovered_raw"]
            lane["current_run_snapshot_write_succeeded"] = counts["lane_snapshot_write_succeeded"]
            lane["current_run_snapshot_write_failed"] = counts["lane_snapshot_write_failed"]
            lane["current_run_persisted_candidates"] = counts["persisted_candidates"]
            lane["current_acquisition_receipt_count"] = len(
                daily._receipt_snapshot_ids(acquisition)
            )
            lane["current_acquisition_canonical_rows"] = current_rows
            lane["preexisting_canonical_slate_rows"] = preexisting_rows
            lane["canonical_rows_total"] = canonical_rows
            lane["acquisition_accounting_scope"] = (
                "CURRENT_RUN_PRODUCER_AND_PREEXISTING_CANONICAL_SLATE_SEPARATED"
            )
            lane["preexisting_canonical_rows_included"] = preexisting_rows > 0
            lane["historical_manifest_substitution"] = False

        response["current_acquisition_required"] = True
        response["historical_manifest_substitution"] = False
        response["prop_sport_parity"] = prop_sport_parity_summary()
        response["can_execute"] = False
        if requested_mode == "FULL":
            response["response_mode"] = "FULL"
            return response
        detail = response.get("row_detail_persistence") or {}
        return daily.compact_response(
            response,
            detail_available=bool(detail.get("detail_available")),
        )

    _DAILY_REPAIR_WRAPPERS = {
        "acquire_daily_prop_snapshots": tracked_acquire,
        "_prop_manifest_rows": current_manifest,
        "classify_stage_status": binding_aware_classify,
        "run_daily_snapshot": repaired_run,
    }
    daily.acquire_daily_prop_snapshots = tracked_acquire
    daily._prop_manifest_rows = current_manifest
    daily.classify_stage_status = binding_aware_classify
    daily.run_daily_snapshot = repaired_run
    setattr(daily, _DAILY_REPAIR_FLAG, True)
    return True


def uninstall_daily_current_acquisition_repair() -> bool:
    """Restore the callables replaced by the Daily acquisition repair.

    Test suites and app factories import api_ncaaf_acceptance, which installs
    this repair at import time.  Being able to remove it keeps collection order
    from leaking wrapper state into unrelated tests or repeated app builds.
    """
    global _DAILY_REPAIR_ORIGINALS, _DAILY_REPAIR_WRAPPERS
    from v17 import daily_snapshot_runtime as daily

    originals = _DAILY_REPAIR_ORIGINALS
    wrappers = _DAILY_REPAIR_WRAPPERS
    if not getattr(daily, _DAILY_REPAIR_FLAG, False):
        _DAILY_REPAIR_ORIGINALS = None
        _DAILY_REPAIR_WRAPPERS = None
        return False
    if originals is None or wrappers is None:
        return False
    # Refuse to clobber a later installer that wrapped on top of this one.
    if any(getattr(daily, name) is not wrappers[name] for name in _DAILY_REPAIR_ATTRS):
        return False
    for name in _DAILY_REPAIR_ATTRS:
        setattr(daily, name, originals[name])
    try:
        delattr(daily, _DAILY_REPAIR_FLAG)
    except AttributeError:
        pass
    _DAILY_REPAIR_ORIGINALS = None
    _DAILY_REPAIR_WRAPPERS = None
    return True


def install_rundown_quota_circuit_repair() -> bool:
    """Stop repeatedly charging an exhausted Rundown provider during one scan."""
    global _RUNDOWN_REPAIR_ORIGINAL, _RUNDOWN_REPAIR_WRAPPER
    from v17 import cross_sport_discovery_feed as feed
    from v17 import cross_sport_winner_discovery as discovery

    if getattr(feed, _RUNDOWN_REPAIR_FLAG, False):
        return True
    original_factory = feed.rundown_board_feed
    _RUNDOWN_REPAIR_ORIGINAL = original_factory

    def repaired_factory(*args: Any, **kwargs: Any):
        base_fetch = original_factory(*args, **kwargs)
        cache: dict[str, list[Any]] = {}
        quota_blocker: list[str] = []

        def fetch(family: str, target: Any = None):
            if quota_blocker:
                raise discovery.DiscoveryFeedError(quota_blocker[0])
            key = str(getattr(target, "sport_id", None) or family)
            if key in cache:
                return list(cache[key])
            try:
                rows = list(base_fetch(family, target) or ())
            except discovery.DiscoveryFeedError as exc:
                code = str(exc.code or "RUNDOWN_DISCOVERY_FAILED")
                upper = code.upper()
                if "QUOTA" in upper or "RATE_LIMIT" in upper or "429" in upper:
                    quota_blocker.append(code)
                raise
            cache[key] = rows
            return list(rows)

        return fetch

    _RUNDOWN_REPAIR_WRAPPER = repaired_factory
    feed.rundown_board_feed = repaired_factory
    setattr(feed, _RUNDOWN_REPAIR_FLAG, True)
    return True


def uninstall_rundown_quota_circuit_repair() -> bool:
    """Restore the Rundown board feed replaced by the quota repair."""
    global _RUNDOWN_REPAIR_ORIGINAL, _RUNDOWN_REPAIR_WRAPPER
    from v17 import cross_sport_discovery_feed as feed

    original = _RUNDOWN_REPAIR_ORIGINAL
    wrapper = _RUNDOWN_REPAIR_WRAPPER
    if not getattr(feed, _RUNDOWN_REPAIR_FLAG, False):
        _RUNDOWN_REPAIR_ORIGINAL = None
        _RUNDOWN_REPAIR_WRAPPER = None
        return False
    if original is None or wrapper is None:
        return False
    if feed.rundown_board_feed is not wrapper:
        return False
    feed.rundown_board_feed = original
    try:
        delattr(feed, _RUNDOWN_REPAIR_FLAG)
    except AttributeError:
        pass
    _RUNDOWN_REPAIR_ORIGINAL = None
    _RUNDOWN_REPAIR_WRAPPER = None
    return True


def install_sep21_orchestration_integrity_repairs() -> dict[str, bool]:
    return {
        "daily_current_acquisition": install_daily_current_acquisition_repair(),
        "rundown_quota_circuit": install_rundown_quota_circuit_repair(),
    }


def uninstall_sep21_orchestration_integrity_repairs() -> dict[str, bool]:
    return {
        "daily_current_acquisition": uninstall_daily_current_acquisition_repair(),
        "rundown_quota_circuit": uninstall_rundown_quota_circuit_repair(),
    }


__all__ = [
    "install_daily_current_acquisition_repair",
    "install_rundown_quota_circuit_repair",
    "install_sep21_orchestration_integrity_repairs",
    "uninstall_daily_current_acquisition_repair",
    "uninstall_rundown_quota_circuit_repair",
    "uninstall_sep21_orchestration_integrity_repairs",
]
