"""Bounded, server-owned V17 Daily snapshot runner.

Daily first consumes canonical pregame snapshots. If the PROPS lane is empty,
it invokes the certified server-owned prop acquisition producer once, receipts
that producer's write outcomes, and then performs a paged canonical readback.
Persisted rows may not silently disappear between producer and canonical store.
It never invents a probability or executable wager.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from v17 import cross_sport_discovery_feed as discovery_feed
from v17 import free_core_source_policy as source_policy
from v17 import memory_admission
from v17 import cross_sport_winner_discovery as discovery
from v17 import team_event_bridge_runtime as bridge_runtime
from v17.daily_prop_acquisition import acquire_daily_prop_snapshots
from v17.daily_response_contract import (
    ACQUISITION_DETAIL_PAGE_DEFAULT_LIMIT,
    ACQUISITION_DETAIL_PAGE_MAX_LIMIT,
    DETAIL_PAGE_DEFAULT_LIMIT,
    DETAIL_PAGE_MAX_LIMIT,
    acquisition_detail_reference,
    compact_response,
    persist_acquisition_detail,
    persist_row_detail,
    read_acquisition_detail_page,
    read_row_detail_page,
    summarize_acquisition_by_family,
)
from v17.daily_terminal_reduction import (
    assert_no_terminal_upgrade,
    classify_stage_status,
    reduce_row_terminal,
)
from v17.official_publication_reporting import (
    official_prop_direction_publication_allowed,
    official_prop_row_publication_allowed,
    prop_publication_visibility,
    sporting_probability_publishable,
)
from v17.team_event_probability_preservation import _annotate_probability_visibility
from v17.detailed_evidence_install import install_v17_detailed_evidence
from v17.prop_evidence_acquisition_scheduler import run_prop_evidence_acquisition_loop
from v17.sep21_orchestration_integrity_repair import force_daily_prop_acquisition
from v17.prop_forward_cohort_route import install_prop_forward_cohort_route
from v17.player_availability_gate import (
    PLAYER_AVAILABILITY_RECHECK_REQUIRED,
    evaluate_player_availability,
)
from v17.prop_canonical_identity import canonical_event_start_time, canonical_source_snapshot_ids, canonical_sporting_key, canonicalize_prop_manifest
from v17.team_event_official_publication_guard import evaluate_team_event_official_publication
from v17 import team_event_request_runtime as team_event_runtime
from v17.full_model_card_promotion import attach_full_model_card_promotion

TeamEventRequest = team_event_runtime.TeamEventRequest


class DailySnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requested_slate_date: str
    requested_timezone: str = Field(min_length=1, max_length=64)
    lanes: list[Literal["PROPS", "MONEYLINE"]] = Field(default_factory=lambda: ["PROPS", "MONEYLINE"])
    max_props: int = Field(default=6, ge=0, le=12)
    max_team_events: int = Field(default=6, ge=0, le=12)
    # COMPACT is the normal client contract: full per-row evidence is persisted
    # and read back through the paged retrieval route instead of being inlined.
    response_mode: Literal["COMPACT", "FULL"] = "COMPACT"


def _render_deployed_sha() -> str | None:
    sha = str(os.getenv("RENDER_GIT_COMMIT") or "").strip().lower()
    return sha if len(sha) == 40 and all(c in "0123456789abcdef" for c in sha) else None


def _detail(exc: HTTPException) -> dict[str, Any]:
    return dict(exc.detail) if isinstance(exc.detail, dict) else {"code": "HTTP_EXCEPTION", "message": str(exc.detail)}


def _withhold_publication(value: Any) -> Any:
    """Copy an ineligible result, retaining original claims only as audit data.

    Full responses and durable detail share this projection. Nested direction,
    qualification and governance receipts cannot contradict the row ceiling.
    Numerical model evidence and blockers remain intact.
    """
    if isinstance(value, list):
        return [_withhold_publication(item) for item in value]
    if not isinstance(value, dict):
        return value
    flags = {key: value[key] for key in (
        "probability_publishable", "rank_eligible", "probability_rank_eligible",
        "official_leaderboard_eligible",
    ) if key in value}
    projected = {
        key: item if key == "prepublication_claim" else _withhold_publication(item)
        for key, item in value.items()
    }
    if flags:
        # An existing guard may already have captured the earlier scorer claim.
        projected.setdefault("prepublication_claim", flags)
        projected.update({key: False for key in flags})
    if "can_execute" in projected:
        projected["can_execute"] = False
    return projected


def _direction_publication_entry(outcome: dict[str, Any]) -> dict[str, Any]:
    payload = outcome.get("payload") if isinstance(outcome.get("payload"), dict) else {}
    qualification = (
        payload.get("probability_qualification")
        if isinstance(payload.get("probability_qualification"), dict)
        else {}
    )
    terminal_label = (
        payload.get("terminal_label")
        or qualification.get("terminal_label")
        or outcome.get("code")
    )
    blockers = payload.get("blockers")
    if not isinstance(blockers, (list, tuple)):
        blockers = qualification.get("blockers")
    return {
        "direction": str(outcome.get("direction") or "").upper() or None,
        "stage_status": outcome.get("status"),
        "terminal_label": terminal_label,
        "probability_publishable": payload.get("probability_publishable") is True,
        "rank_eligible": _prop_outcome_rank_eligible(payload),
        "model_qualified": bool(
            payload.get("model_qualified") is True
            or qualification.get("model_qualified") is True
        ),
        "blockers": [str(item) for item in blockers] if isinstance(blockers, (list, tuple)) else [],
        "can_execute": False,
    }


def _directional_publication(outcomes: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(outcomes, list):
        return {}
    publication: dict[str, dict[str, Any]] = {}
    for outcome in outcomes:
        if not isinstance(outcome, dict):
            continue
        entry = _direction_publication_entry(outcome)
        direction = entry.get("direction")
        if direction:
            publication[str(direction)] = entry
    return publication


def _terminal_row(
    lane: str,
    identity: dict[str, Any],
    payload: dict[str, Any],
    reduction: dict[str, Any],
) -> dict[str, Any]:
    """Build one terminal row whose status is the reduced stage terminal.

    The row status is never computed independently of the stage ladder, so the
    wrapper cannot report a terminal softer than the stages it aggregated.
    """
    row_status = reduction["final_terminal"]
    directional = _directional_publication(payload.get("outcomes"))
    any_direction_publishable = any(
        entry.get("probability_publishable") is True for entry in directional.values()
    )
    any_direction_rank_eligible = any(
        entry.get("probability_publishable") is True
        and entry.get("rank_eligible") is True
        for entry in directional.values()
    )
    # Keep the strict row ceiling: row-level publication still requires the
    # aggregate payload flags and a COMPLETED row. Rows with no directional
    # outcomes (for example MONEYLINE) keep their original payload behavior.
    # A direction that is merely model-qualified or publishable stays visible
    # in directional_publication and never promotes the row or its blocked
    # complement.
    directional_gate = any_direction_rank_eligible if directional else True
    publishable = bool(
        directional_gate
        and payload.get("probability_publishable") is True
        and payload.get("rank_eligible") is True
        and row_status == "COMPLETED"
    )
    if publishable:
        publication_scope = "ROW"
    elif any_direction_publishable:
        publication_scope = "DIRECTION_ONLY"
    else:
        publication_scope = "NONE"
    if not publishable:
        payload = _withhold_publication(payload)
        payload = {**payload, "probability_publishable": False, "rank_eligible": False}
    return {
        "lane": lane,
        "identity": identity,
        "result": payload,
        "terminal": True,
        "row_status": row_status,
        "terminal_reduction": reduction,
        "probability_publishable": publishable,
        "rank_eligible": publishable,
        "directional_publication": directional,
        "any_direction_publishable": any_direction_publishable,
        "row_publication_scope": publication_scope,
        "can_execute": False,
    }


def _props_row_reduction(outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    """Reduce both direction assessments to one row terminal, lowest wins."""
    return assert_no_terminal_upgrade(
        reduce_row_terminal(outcome.get("status") for outcome in outcomes)
    )


def _reconcile(rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {"COMPLETED": 0, "HELD": 0, "REJECTED": 0, "PURGED": 0, "INVALID": 0}
    unclassified = 0
    for row in rows:
        status = row.get("row_status")
        if status in counts:
            counts[status] += 1
        else:
            unclassified += 1
    rows_in = len(rows)
    terminal_total = sum(counts.values())
    # Hard terminals (REJECTED/PURGED/INVALID) all count toward rows_rejected so
    # the governed identity rows_in = completed + held + rejected remains true
    # whenever every row has exactly one classified terminal.
    rows_rejected = counts["REJECTED"] + counts["PURGED"] + counts["INVALID"]
    return {
        "rows_in": rows_in,
        "rows_completed": counts["COMPLETED"],
        "rows_held": counts["HELD"],
        "rows_rejected": rows_rejected,
        "rows_purged": counts["PURGED"],
        "rows_invalid": counts["INVALID"],
        "rows_unclassified": unclassified,
        "balanced": (
            unclassified == 0
            and terminal_total == rows_in
            and rows_in == counts["COMPLETED"] + counts["HELD"] + rows_rejected
        ),
    }


def _row_sport(row: dict[str, Any]) -> str:
    identity = row.get("identity") or {}
    sport = identity.get("sport") or row.get("sport")
    if not sport:
        result = row.get("result") or {}
        sport = result.get("sport") or result.get("league")
    if not sport and row.get("lane") == "MONEYLINE":
        sport = "MLB"
    return str(sport or "UNKNOWN").upper().strip()


def _prop_outcome_rank_eligible(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    qualification = payload.get("probability_qualification")
    qual = qualification if isinstance(qualification, dict) else {}
    return bool(
        payload.get("rank_eligible") is True
        or payload.get("probability_rank_eligible") is True
        or qual.get("rank_eligible") is True
        or qual.get("probability_rank_eligible") is True
    )


def _prop_outcome_hydrated(payload: Any) -> bool:
    if not isinstance(payload, dict) or payload.get("can_execute") is not False:
        return False
    traversal = payload.get("backend_traversal")
    evidence = payload.get("evidence")
    return bool(
        isinstance(traversal, dict)
        and traversal.get("supabase_evidence") == "PASS"
        and isinstance(evidence, dict)
        and evidence.get("ok") is True
        and evidence.get("hydration_status") == "PASS"
    )


def _prop_outcome_evaluated(payload: Any) -> bool:
    if not isinstance(payload, dict) or payload.get("can_execute") is not False:
        return False
    traversal = payload.get("backend_traversal")
    model_ev = payload.get("model_evidence")
    qual = payload.get("probability_qualification")
    return bool(
        isinstance(traversal, dict)
        and traversal.get("governed_model") == "PASS"
        and isinstance(model_ev, dict)
        and model_ev.get("calibrated_probability") is not None
        and isinstance(qual, dict)
        and qual.get("model_evaluated") is True
    )


def _prop_outcome_certified(outcome: Any) -> bool:
    if not isinstance(outcome, dict) or outcome.get("status") != "COMPLETED":
        return False
    payload = outcome.get("payload")
    if not isinstance(payload, dict):
        return False
    traversal = payload.get("backend_traversal")
    qual = payload.get("probability_qualification")
    prediction = payload.get("prediction")
    return bool(
        _prop_outcome_hydrated(payload)
        and _prop_outcome_evaluated(payload)
        and payload.get("probability_publishable") is True
        and payload.get("pick_rejected") is False
        and payload.get("can_execute") is False
        and isinstance(traversal, dict)
        and traversal.get("controlling_specialist") == "PASS"
        and traversal.get("exact_route_artifact") == "PASS"
        and traversal.get("prediction_ledger_write") == "PASS"
        and isinstance(qual, dict)
        and qual.get("rank_eligible") is True
        and qual.get("pick_rejected") is False
        and isinstance(prediction, dict)
        and bool(str(prediction.get("prediction_id") or "").strip())
    )


def _is_row_hydrated(row: dict[str, Any]) -> tuple[bool, list[str]]:
    """Count only verified consumed features, not absence of an input error.

    MODEL_UNAVAILABLE is a model-stage HOLD, not evidence that feature
    hydration failed. Missing proof remains uncounted rather than guessed.
    """
    result = row.get("result") or {}
    code = str(result.get("code") or result.get("model_status") or result.get("terminal_status") or "")
    blockers = [str(b) for b in (result.get("blockers") or []) if str(b).strip()]
    if not blockers and code:
        blockers = [code]
    # Cross-sport discovery nests the controlling scorer package under detail.
    # Harvest nested typed blockers for stage telemetry without promoting the row.
    # Outer typed status stays when already captured; nested codes are additive.
    inner = result.get("detail")
    if isinstance(inner, dict):
        if not code:
            code = str(inner.get("code") or inner.get("model_status") or "")
            if code and code not in blockers:
                blockers.append(code)
        inner_blockers = inner.get("blockers")
        if isinstance(inner_blockers, (list, tuple)):
            for item in inner_blockers:
                if isinstance(item, str) and item.strip() and item not in blockers:
                    blockers.append(item)
    input_failures = (
        "MODEL_INPUTS_INSUFFICIENT",
        "SPORT_SPECIFIC_MODEL_INPUTS_INSUFFICIENT",
        "RUN_INVALID_ACQUISITION_INCOMPLETE",
        "RUN_INVALID_DATA_CONTRACT",
        "TEAM_EVENT_REQUEST_CONTRACT_INVALID",
        "TEAM_EVENT_CONTRACT_INVALID",
        "PROP_EVIDENCE_SNAPSHOT_NOT_FOUND",
        "NO_CANONICAL_PREGAME_SNAPSHOTS",
        "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE",
        "NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE",
        "NBA_UNTRUSTED_CALLER_FEATURES_REJECTED",
        "NBA_CURRENT_PREGAME_FEATURE_HYDRATION_UNAVAILABLE",
        "NBA_CURRENT_FEATURES_INVALID",
        "NCAAB_CANONICAL_SERVER_HYDRATION_UNAVAILABLE",
    )
    if any(code == m or any(m in b for b in blockers) for m in input_failures):
        return False, blockers
    if result.get("hydration_status") not in (None, "", "PASS"):
        return False, blockers

    if row.get("lane") == "PROPS":
        outcomes = result.get("outcomes")
        if isinstance(outcomes, list) and any(
            isinstance(o, dict) and _prop_outcome_hydrated(o.get("payload"))
            for o in outcomes
        ):
            return True, blockers

    receipt = result.get("feature_consumption_receipt")
    verified_consumption = (
        isinstance(receipt, dict)
        and receipt.get("consumption_verification_status") == "VERIFIED"
        and receipt.get("receipt_complete") is True
    )
    # An approved terminal result is independently protected by the existing
    # official-publication guard; a bare model_invoked/PASS flag is not.
    guard = result.get("official_publication_guard")
    verified_terminal = (
        row.get("row_status") == "COMPLETED"
        and isinstance(guard, dict)
        and guard.get("official_publication_allowed") is True
        and result.get("terminal_label") == "FINAL_APPROVED"
        and result.get("global_terminal_authority") == "V17_TERMINAL_REDUCER"
        and result.get("can_execute") is False
    )
    return bool(verified_consumption or verified_terminal), blockers


def _is_row_model_evaluated(row: dict[str, Any], hydrated: bool) -> bool:
    if not hydrated:
        return False
    result = row.get("result") or {}
    if result.get("model_invoked") is True:
        return True
    if result.get("model_invoked") is False:
        return False
    has_probs = any(
        result.get(k) is not None
        for k in (
            "raw_model_probability",
            "calibrated_probability",
            "model_probability",
            "calibrated_home_probability",
            "raw_probability",
        )
    )
    if has_probs:
        return True
    outcomes = result.get("outcomes")
    if isinstance(outcomes, list) and outcomes:
        return any(
            isinstance(o, dict)
            and (
                _prop_outcome_evaluated(o.get("payload"))
                or o.get("payload", {}).get("model_invoked") is True
                or o.get("payload", {}).get("specialist_invoked") is True
                or o.get("payload", {}).get("probability") is not None
            )
            for o in outcomes
        )
    return False


def _is_row_certified(row: dict[str, Any], evaluated: bool) -> bool:
    """Count a governing terminal approval, never a self-described cert flag.

    The monitor is not a certificate authority. A bare PASS, certified=True,
    certification_id, or unauthenticated receipt cannot assert certification.
    """
    if not evaluated or row.get("row_status") != "COMPLETED":
        return False
    result = row.get("result") or {}
    if row.get("lane") == "PROPS":
        if (
            result.get("can_execute") is not False
            or result.get("probability_publishable") is not True
            or result.get("rank_eligible") is not True
            or row.get("probability_publishable") is not True
            or row.get("rank_eligible") is not True
            or row.get("official_publication_allowed") is not True
            or result.get("official_publication_allowed") is not True
        ):
            return False
        outcomes = result.get("outcomes")
        return bool(
            official_prop_row_publication_allowed(row)
            and isinstance(outcomes, list)
            and any(
                _prop_outcome_certified(o)
                and official_prop_direction_publication_allowed(o)
                for o in outcomes
            )
        )
    if (
        result.get("model_invoked") is not True
        or result.get("terminal_label") != "FINAL_APPROVED"
        or result.get("global_terminal_authority") != "V17_TERMINAL_REDUCER"
        or result.get("can_execute") is not False
        or result.get("probability_publishable") is not True
        or result.get("rank_eligible") is not True
        or row.get("probability_publishable") is not True
        or row.get("rank_eligible") is not True
    ):
        return False
    guard = result.get("official_publication_guard")
    if not (
        isinstance(guard, dict)
        and guard.get("official_publication_allowed") is True
        and guard.get("status") == "PASS"
        and guard.get("terminal_authority") == "V17_TERMINAL_REDUCER"
    ):
        return False
    # Re-evaluate the complete deterministic publication contract, rather
    # than trusting a copied or caller-provided guard label.
    try:
        return evaluate_team_event_official_publication(result).get("official_publication_allowed") is True
    except (TypeError, ValueError, KeyError):
        return False


def _is_row_publishable(row: dict[str, Any], certified: bool) -> bool:
    if not certified:
        return False
    result = row.get("result") or {}
    row_status = row.get("row_status")
    return bool(
        row_status == "COMPLETED"
        and row.get("probability_publishable") is True
        and row.get("rank_eligible") is True
        and result.get("probability_publishable") is True
    )


def _compute_stage_progression_by_sport(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_sport: dict[str, dict[str, Any]] = {}
    for row in rows:
        sport = _row_sport(row)
        if sport not in by_sport:
            by_sport[sport] = {
                "discovered": 0,
                "hydrated": 0,
                "model_evaluated": 0,
                "certified": 0,
                "publishable": 0,
                "failure_codes": [],
            }
        entry = by_sport[sport]
        entry["discovered"] += 1
        hydrated, blockers = _is_row_hydrated(row)
        if hydrated:
            entry["hydrated"] += 1
        evaluated = _is_row_model_evaluated(row, hydrated)
        if evaluated:
            entry["model_evaluated"] += 1
        certified = _is_row_certified(row, evaluated)
        if certified:
            entry["certified"] += 1
        publishable = _is_row_publishable(row, certified)
        if publishable:
            entry["publishable"] += 1
        for b in blockers:
            if b and b not in entry["failure_codes"]:
                entry["failure_codes"].append(b)

    for entry in by_sport.values():
        entry["failure_codes"].sort()

    total_discovered = sum(e["discovered"] for e in by_sport.values())
    total_hydrated = sum(e["hydrated"] for e in by_sport.values())
    total_evaluated = sum(e["model_evaluated"] for e in by_sport.values())
    total_certified = sum(e["certified"] for e in by_sport.values())
    total_publishable = sum(e["publishable"] for e in by_sport.values())

    return {
        "discovered": total_discovered,
        "hydrated": total_hydrated,
        "model_evaluated": total_evaluated,
        "certified": total_certified,
        "publishable": total_publishable,
        "by_sport": by_sport,
    }


def _compute_scoring_run_status(
    rows: list[dict[str, Any]],
    progression: dict[str, Any],
) -> str:
    total = len(rows)
    if total == 0:
        return "ZERO_ROWS_DISCOVERED"
    evaluated = progression.get("model_evaluated", 0)
    publishable = progression.get("publishable", 0)
    if evaluated == 0:
        return "ALL_HELD_ZERO_EVALUATED"
    if publishable == 0:
        return "ALL_HELD_ZERO_PUBLISHABLE"
    if publishable < total:
        return "PARTIAL_PUBLISHABLE"
    return "ALL_PUBLISHABLE"


def _future(value: Any) -> bool:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.utcoffset() is not None and parsed.astimezone(timezone.utc) > datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return False


def _matching_slate(row: dict[str, Any], requested_date: str, requested_timezone: str) -> bool:
    try:
        zone = ZoneInfo(requested_timezone)
        parsed = datetime.fromisoformat(str(row.get("event_start_time")).replace("Z", "+00:00"))
        return parsed.utcoffset() is not None and parsed.astimezone(zone).date().isoformat() == requested_date
    except (TypeError, ValueError, Exception):
        return False


def _snapshot_captured_at(row: dict[str, Any]) -> datetime:
    raw = str(row.get("captured_at") or "").strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.utcoffset() is not None:
            return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        pass
    return datetime.min.replace(tzinfo=timezone.utc)


def _prop_manifest_requires_refresh(
    manifest: list[dict[str, Any]], *, selected_limit: int,
    now: datetime | None = None,
) -> bool:
    """Request fresh research evidence for selected stale NFL/MLB snapshots.

    Source freshness is not a certification or terminal decision. Refreshing
    only selected stale rows keeps Daily bounded while preventing a historical
    PASS snapshot from suppressing pregame acquisition indefinitely.
    """
    if selected_limit <= 0 or not manifest:
        return False
    cutoff = (now or datetime.now(timezone.utc)).astimezone(timezone.utc) - timedelta(minutes=30)
    return any(
        datetime.min.replace(tzinfo=timezone.utc) < _snapshot_captured_at(row) < cutoff
        for row in manifest[:selected_limit]
    )


def _read_side_availability_blocker(row: dict[str, Any]) -> str | None:
    """Re-evaluate persisted role_status so Daily does not trust blockers alone.

    When ``role_status`` is absent (older rows / unread column), fall back to
    persisted blockers. When it is present, official availability is authoritative
    even if ``blockers`` was left empty by a writer-trust gap.
    """
    role_status = row.get("role_status")
    if role_status is None:
        return None
    decision = evaluate_player_availability(role_status)
    if decision.blocker:
        return str(decision.blocker)
    if decision.requires_revalidation:
        return PLAYER_AVAILABILITY_RECHECK_REQUIRED
    return None


def _effective_evidence_blockers(row: dict[str, Any]) -> list[str]:
    blockers = [str(code) for code in (row.get("blockers") or []) if str(code).strip()]
    availability_blocker = _read_side_availability_blocker(row)
    if availability_blocker and availability_blocker not in blockers:
        blockers.append(availability_blocker)
    return blockers


def _evidence_not_ready(row: dict[str, Any]) -> bool:
    hydration = str(row.get("hydration_status") or "").strip().upper()
    return hydration != "PASS" or bool(_effective_evidence_blockers(row))


def _merge_prop_evidence_authority(
    previous: dict[str, Any] | None, row: dict[str, Any]
) -> dict[str, Any] | None:
    """Newest snapshot wins; same-time conflicts fail closed to non-ready evidence.

    Do not prefilter PASS in SQL: a newer FAILED/blocked observation must remain
    visible to canonicalization so an older clean PASS cannot clear it.
    """
    peers = [item for item in (previous, row) if item is not None]
    candidates = canonicalize_prop_manifest(peers)
    if not candidates:
        return None
    chosen = candidates[0]
    capture_times = [(peer, _snapshot_captured_at(peer)) for peer in peers]
    # An unorderable blocked observation (e.g. PostgreSQL infinity) must
    # never be silently discarded in favor of a finite-time PASS.
    unknown_blocked = next(
        (peer for peer, stamp in capture_times
         if stamp == datetime.min.replace(tzinfo=timezone.utc) and _evidence_not_ready(peer)),
        None,
    )
    newest_ts = max(stamp for _, stamp in capture_times)
    newest_peers = [peer for peer, stamp in capture_times if stamp == newest_ts]
    blocked_newest = (
        unknown_blocked if unknown_blocked is not None
        else next((peer for peer in newest_peers if _evidence_not_ready(peer)), None)
    )
    if blocked_newest is None:
        return chosen
    merged = dict(blocked_newest)
    merged["source_snapshot_ids"] = list(chosen.get("source_snapshot_ids") or [])
    merged["source_instance_count"] = chosen.get("source_instance_count")
    merged["canonical_sporting_key"] = chosen.get("canonical_sporting_key")
    return merged


def _prop_manifest_rows(
    db: Any,
    requested_date: str,
    requested_timezone: str,
    *,
    page_size: int = 250,
    exclusions: list[dict[str, Any]] | None = None,
    stats: dict[str, Any] | None = None,
    retain_exclusion_snapshot_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Stream ordered snapshot history, retaining one start-time group at a time.

    Sporting identity includes event start time, so rows from a finished ordered
    group cannot supersede later groups. Newest selection still precedes blocker
    filtering, and the SQL read must not hide non-PASS hydration before that
    selection. Historical exclusions are counted rather than retained in full;
    keep bounded display detail plus rows needed for current write receipts.
    """
    selected = (
        "source_snapshot_id,captured_at,event_id,event_start_time,sport,player,"
        "stat_type,line,hydration_status,blockers,role_status,source_timestamps"
    )
    manifest: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    excluded_count = 0
    reason_counts: dict[str, int] = {}
    retained_by_reason: dict[str, int] = {}
    retain_ids = retain_exclusion_snapshot_ids or set()
    active: dict[tuple[str, ...], dict[str, Any]] = {}
    seen_keys: set[tuple[str, ...]] = set()
    group_time: str | None = None
    raw_count = merged = offset = 0
    if exclusions is not None:
        exclusions.clear()
    if stats is not None:
        stats.clear()
        stats.update(raw_rows_read=0, canonical_merged_rows=0, read_complete=False)

    def account(row: dict[str, Any]) -> None:
        nonlocal excluded_count
        effective_blockers = _effective_evidence_blockers(row)
        if not _future(row.get("event_start_time")):
            reason = "EVENT_NOT_PREGAME"
        elif not _matching_slate(row, requested_date, requested_timezone):
            reason = "NOT_REQUESTED_SLATE"
        elif _evidence_not_ready(row):
            reason = "EVIDENCE_BLOCKED"
        else:
            manifest.append(row)
            return
        excluded_count += 1
        reason_counts[reason] = reason_counts.get(reason, 0) + 1
        ids = canonical_source_snapshot_ids([row])
        if retained_by_reason.get(reason, 0) < 50 or ids & retain_ids:
            retained_by_reason[reason] = retained_by_reason.get(reason, 0) + 1
            excluded.append({
                **{key: row.get(key) for key in (
                    "source_snapshot_id", "event_id", "sport", "player", "stat_type", "line",
                )},
                "source_snapshot_ids": sorted(ids & retain_ids),
                "reason": reason,
                "blockers": effective_blockers[:4],
                "can_execute": False,
            })

    # Event start belongs to the identity. Bound the slate before paging,
    # but retain every version within it, including failed evidence.
    zone = ZoneInfo(requested_timezone)
    midnight = datetime.combine(date.fromisoformat(requested_date), datetime.min.time(), tzinfo=zone)
    lower = midnight.astimezone(timezone.utc).isoformat()
    upper = (midnight + timedelta(days=1)).astimezone(timezone.utc).isoformat()

    while True:
        # Intentionally no hydration_status=PASS SQL prefilter: newer FAILED or
        # blocked evidence must participate in canonical newest-wins selection.
        query = (
            db.table("wow_prop_evidence_snapshots")
            .select(selected)
            .gte("event_start_time", lower)
            .lt("event_start_time", upper)
            .order("event_start_time")
            .order("source_snapshot_id")
        )
        ranged = getattr(query, "range", None)
        if callable(ranged):
            batch = ranged(offset, offset + page_size - 1).execute().data or []
        else:
            batch = query.limit(page_size).execute().data or []
        for raw in batch:
            row = dict(raw)
            raw_count += 1
            key = canonical_sporting_key(row)
            row_time = canonical_event_start_time(row.get("event_start_time"))
            if group_time is not None and row_time != group_time:
                for candidate in active.values():
                    account(candidate)
                active.clear()
                seen_keys.clear()
            group_time = row_time
            if key is None:
                # An incomplete identity cannot merge with any other instance.
                for candidate in canonicalize_prop_manifest([row]):
                    account(candidate)
                continue
            if key in seen_keys:
                merged += 1
            seen_keys.add(key)
            previous = active.get(key)
            selected_row = _merge_prop_evidence_authority(previous, row)
            if selected_row is not None:
                active[key] = selected_row
            else:
                active.pop(key, None)
        if stats is not None:
            stats.update(raw_rows_read=raw_count, canonical_merged_rows=merged)
        if not callable(ranged) or len(batch) < page_size:
            break
        offset += page_size
    for candidate in active.values():
        account(candidate)
    excluded.sort(key=lambda row: (
        0 if canonical_source_snapshot_ids([row]) & retain_ids else 1,
        0 if row["reason"] == "EVIDENCE_BLOCKED" else 1,
    ))
    if exclusions is not None:
        exclusions.extend(excluded)
    if stats is not None:
        stats.update(
            read_complete=callable(ranged) or len(batch) < page_size,
            excluded_rows=excluded_count,
            excluded_by_reason=reason_counts,
        )
    return manifest


def _prop_rows(
    db: Any, requested_date: str, requested_timezone: str, limit: int,
    *, exclusions: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    return _prop_manifest_rows(
        db, requested_date, requested_timezone, exclusions=exclusions
    )[:limit]


def _team_rows(db: Any, requested_date: str, limit: int) -> list[dict[str, Any]]:
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            rows = db.table("wow_mlb_forward_shadow_events").select("official_event_id,official_date,event_start_time,home_team,away_team,venue_name,home_probable_pitcher,away_probable_pitcher,snapshot_id,snapshot_timestamp,feature_hydration_status").eq("official_date", requested_date).eq("feature_hydration_status", "PASS").order("event_start_time").limit(limit).execute().data or []
            return [dict(row) for row in rows if _future(row.get("event_start_time"))]
        except Exception as exc:
            last_exc = exc
            if type(exc).__name__ != "ReadTimeout" or attempt == 2:
                raise
            time.sleep(0.5 * (attempt + 1))
    raise last_exc or RuntimeError("TEAM_EVENT_SNAPSHOT_QUERY_FAILED")


def _acquisition_counts(acquisition: dict[str, Any] | None) -> dict[str, int]:
    acquisition = acquisition or {}
    return {
        "lane_discovered_raw": int(acquisition.get("attempted") or 0),
        "lane_snapshot_write_succeeded": int(acquisition.get("snapshot_write_succeeded", acquisition.get("persisted", 0)) or 0),
        "lane_snapshot_write_failed": int(acquisition.get("snapshot_write_failed") or 0),
        "explicit_prewrite_exclusions": int(acquisition.get("explicit_prewrite_exclusions", acquisition.get("held", 0)) or 0),
        "persisted_candidates": int(acquisition.get("persisted") or 0),
    }


_SAME_PASS_NBA_STAT_TYPES = frozenset({"PRA", "POINTS", "REBOUNDS", "ASSISTS"})


def _score_just_confirmed_nba_offer(
    db: Any, market_api: Any, receipt: Any, stat_type: str | None = None
) -> dict[str, Any]:
    """Attempt only the newly read-back, confirmed NBA offer; never backfill a past event."""
    if not isinstance(receipt, dict) or receipt.get("status") != "READBACK_VERIFIED" or receipt.get("can_execute") is not False:
        return {"status": "NO_VERIFIED_CAPTURE", "can_execute": False}
    capture = receipt.get("capture")
    if (not isinstance(capture, dict) or capture.get("status") != "READBACK_VERIFIED"
            or capture.get("lineup_status") != "confirmed" or capture.get("availability_basis") != "CONFIRMED_STARTER"
            or capture.get("snapshot_blockers") != [] or not isinstance(capture.get("source_snapshot_id"), str)
            or not capture["source_snapshot_id"] or market_api is None):
        return {"status": "NO_CONFIRMED_CAPTURE", "can_execute": False}
    requested_stat = stat_type
    if requested_stat is None:
        requested_stat = receipt.get("stat_type") or capture.get("stat_type") or "PRA"
    normalized_stat = str(requested_stat).strip().upper()
    if normalized_stat not in _SAME_PASS_NBA_STAT_TYPES:
        return {"status": "UNSUPPORTED_EXACT_STAT_TYPE", "stat_type": normalized_stat, "can_execute": False}
    from v17.prop_forward_cohort_market_adapter import ForwardCohortMarketAdapter
    from v17.prop_universal_forward_evidence import run_generic_forward_route

    out = run_generic_forward_route(sport="NBA", stat_type=normalized_stat, max_snapshots=1, db=db,
                                    market_api=ForwardCohortMarketAdapter(market_api),
                                    now=datetime.now(timezone.utc), source_snapshot_id=capture["source_snapshot_id"])
    status = "HELD_EXACT_SNAPSHOT_INELIGIBLE" if out.get("snapshots_considered") == 0 else out.get("status")
    return {"status": status, "source_snapshot_id": capture["source_snapshot_id"],
            "stat_type": normalized_stat,
            "snapshots_considered": out.get("snapshots_considered"),
            "captured_forward_predictions": out.get("captured_forward_predictions"),
            "held": out.get("held"), "blockers": list(out.get("blockers") or []),
            "row_reconciliation": out.get("row_reconciliation"),
            "can_execute": False}


def _score_just_confirmed_pra(
    db: Any, market_api: Any, receipt: Any, stat_type: str | None = None
) -> dict[str, Any]:
    """Backward-compatible PRA default for the Daily same-pass confirmed-offer scorer."""
    return _score_just_confirmed_nba_offer(db, market_api, receipt, stat_type=stat_type)


def _run_nba_points_offer_intake(
    db: Any, market_api: Any = None, *, event_ids: frozenset[str] | None = None
) -> None:
    """#1988: select at most one confirmed pregame NBA POINTS offer per Daily pass."""
    try:
        from v17.nba_propline_points_offer_intake import capture_nba_points_offer

        receipt = (capture_nba_points_offer(db) if event_ids is None
                   else capture_nba_points_offer(db, event_ids=event_ids))
        try:
            scored = _score_just_confirmed_nba_offer(db, market_api, receipt, stat_type="POINTS")
            _ACQUISITION_LOGGER.warning("WOW_NBA_POINTS_SAME_PASS_FORWARD %s", scored)
        except Exception as exc:
            _ACQUISITION_LOGGER.warning("WOW_NBA_POINTS_SAME_PASS_FORWARD status=SCORING_FAILED error_type=%s can_execute=false", type(exc).__name__)
    except Exception as exc:  # the intake never raises; an import failure must not break Daily
        _ACQUISITION_LOGGER.warning(
            "WOW_NBA_POINTS_OFFER_INTAKE status=INTAKE_UNAVAILABLE error_type=%s can_execute=false",
            type(exc).__name__,
        )


def _run_nba_pra_offer_intake(
    db: Any, market_api: Any = None, *, event_ids: frozenset[str] | None = None
) -> None:
    """#1988: select at most one confirmed pregame NBA PRA offer per Daily pass.

    Runs after this pass has selected and scored its rows, so it never changes
    the current run's rows, blockers or status. It is not prop-row acquisition,
    so it also runs on team-event-only passes (``max_props=0``), which is the
    hourly internal Daily caller's default. Default-deny source use and
    every provider/write gap are typed and logged inside the intake.
    """
    try:
        from v17.nba_propline_pra_offer_intake import capture_nba_pra_offer

        receipt = (capture_nba_pra_offer(db) if event_ids is None
                   else capture_nba_pra_offer(db, event_ids=event_ids))
        try:
            scored = _score_just_confirmed_pra(db, market_api, receipt)
            _ACQUISITION_LOGGER.warning("WOW_NBA_PRA_SAME_PASS_FORWARD %s", scored)
        except Exception as exc:
            _ACQUISITION_LOGGER.warning("WOW_NBA_PRA_SAME_PASS_FORWARD status=SCORING_FAILED error_type=%s can_execute=false", type(exc).__name__)
    except Exception as exc:  # the intake never raises; an import failure must not break Daily
        _ACQUISITION_LOGGER.warning(
            "WOW_NBA_PRA_OFFER_INTAKE status=INTAKE_UNAVAILABLE error_type=%s can_execute=false",
            type(exc).__name__,
        )


def _receipt_snapshot_ids(acquisition: dict[str, Any] | None) -> set[str]:
    return {
        str(receipt.get("source_snapshot_id"))
        for receipt in ((acquisition or {}).get("receipts") or [])
        if receipt.get("write_status") == "SNAPSHOT_WRITE_SUCCEEDED" and receipt.get("source_snapshot_id")
    }


def _prop_handoff_reconciliation(
    *,
    acquisition: dict[str, Any] | None,
    canonical_manifest: list[dict[str, Any]],
    scored_rows: int,
    exclusions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    counts = _acquisition_counts(acquisition)
    canonical_ids = canonical_source_snapshot_ids(canonical_manifest)
    persisted_ids = _receipt_snapshot_ids(acquisition)
    excluded_ids = canonical_source_snapshot_ids(exclusions or []) - canonical_ids
    explicit_precanonical_exclusions = len(persisted_ids & excluded_ids)
    if persisted_ids:
        missing_persisted_ids = sorted(persisted_ids - canonical_ids - excluded_ids)
        canonical_from_current_acquisition = len(persisted_ids & canonical_ids)
    else:
        # Backward-compatible fallback for older acquisition payloads. The count
        # is still explicit, but identity-level proof requires receipts.
        missing_count = max(counts["persisted_candidates"] - len(canonical_manifest), 0)
        missing_persisted_ids = [f"UNRECEIPTED_PERSISTED_ROW_{index + 1}" for index in range(missing_count)]
        canonical_from_current_acquisition = min(counts["persisted_candidates"], len(canonical_manifest))
    prewrite_balanced = (
        counts["lane_discovered_raw"]
        == counts["lane_snapshot_write_succeeded"]
        + counts["lane_snapshot_write_failed"]
        + counts["explicit_prewrite_exclusions"]
    )
    persisted_balanced = counts["persisted_candidates"] == canonical_from_current_acquisition + explicit_precanonical_exclusions
    unscored = max(len(canonical_manifest) - scored_rows, 0)
    return {
        **counts,
        "canonical_rows": len(canonical_manifest),
        "canonical_rows_from_current_acquisition": canonical_from_current_acquisition,
        "explicit_precanonical_exclusions": explicit_precanonical_exclusions,
        "missing_persisted_snapshot_ids": missing_persisted_ids,
        "scored_rows": scored_rows,
        "explicitly_unscored_with_terminal_reason": unscored,
        "prewrite_balanced": prewrite_balanced,
        "persisted_to_canonical_balanced": persisted_balanced and not missing_persisted_ids,
        "canonical_to_scored_balanced": len(canonical_manifest) == scored_rows + unscored,
        "can_execute": False,
    }


def _lane_reconciliation(
    rows: list[dict[str, Any]],
    lane: str,
    blockers: list[str] | None = None,
    acquisition: dict[str, Any] | None = None,
    canonical_manifest: list[dict[str, Any]] | None = None,
    requested_limit: int | None = None,
    exclusions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    blockers = blockers or []
    lane_rows = [row for row in rows if row.get("lane") == lane]
    canonical_count = len(canonical_manifest or []) if lane == "PROPS" else len(lane_rows)
    source_instance_count = (
        sum(int(row.get("source_instance_count") or 1) for row in (canonical_manifest or []))
        if lane == "PROPS"
        else canonical_count
    )
    zero_row_reason = None
    if not lane_rows:
        expected = "PROP_SNAPSHOT_QUERY_FAILED" if lane == "PROPS" else "TEAM_EVENT_SNAPSHOT_QUERY_FAILED"
        if expected in " ".join(blockers):
            zero_row_reason = "DISCOVERY_DATA_UNOBTAINABLE"
        elif lane == "PROPS" and acquisition and acquisition.get("status") == "DATA_UNOBTAINABLE":
            zero_row_reason = "DISCOVERY_DATA_UNOBTAINABLE"
        elif lane == "PROPS" and "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE" in blockers:
            zero_row_reason = "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE"
        elif lane == "PROPS" and "PROP_SNAPSHOT_INGESTION_EMPTY" in blockers:
            zero_row_reason = "PROP_SNAPSHOT_INGESTION_EMPTY"
        elif requested_limit == 0:
            # Zero rows caused by the request itself are never evidence that the
            # canonical lane is empty. Reporting NO_CANONICAL_CANDIDATES here
            # misattributes a client-requested bound to missing upstream data.
            zero_row_reason = "REQUESTED_ROW_LIMIT_ZERO"
        elif any(row.get("reason") == "EVIDENCE_BLOCKED" for row in (exclusions or [])):
            zero_row_reason = "ALL_CANONICAL_CANDIDATES_EXCLUDED"
        else:
            zero_row_reason = "NO_CANONICAL_CANDIDATES"
    result = {
        "discovered_count": source_instance_count,
        "canonicalized_count": canonical_count,
        "duplicate_source_instance_count": max(source_instance_count - canonical_count, 0),
        "requested_row_limit": requested_limit,
        "scored_count": len(lane_rows),
        "completed_count": sum(1 for row in lane_rows if row.get("row_status") == "COMPLETED"),
        "held_count": sum(1 for row in lane_rows if row.get("row_status") == "HELD"),
        "rejected_count": sum(1 for row in lane_rows if row.get("row_status") == "REJECTED"),
        "zero_row_reason": zero_row_reason,
        "acquisition": acquisition if lane == "PROPS" else None,
    }
    lane_progression = _compute_stage_progression_by_sport(lane_rows)
    result["scoring_run_status"] = _compute_scoring_run_status(lane_rows, lane_progression)
    result["stage_progression"] = lane_progression
    if lane == "PROPS":
        result["handoff_reconciliation"] = _prop_handoff_reconciliation(
            acquisition=acquisition,
            canonical_manifest=canonical_manifest or [],
            scored_rows=len(lane_rows),
            exclusions=exclusions,
        )
    return result


def _settlement_basis(sport: str) -> str:
    """Governed settlement identity per sport.  Never a generic default."""
    return {
        "MLB": "FULL_GAME_INCLUDING_EXTRA_INNINGS",
        "NFL": "FULL_GAME_INCLUDING_OVERTIME",
        "NCAAF": "FULL_GAME_INCLUDING_OVERTIME",
        "NBA": "FULL_GAME_INCLUDING_OVERTIME",
        "WNBA": "FULL_GAME_INCLUDING_OVERTIME",
        "NCAAB": "FULL_GAME_INCLUDING_OVERTIME",
        "NHL": "FULL_GAME_INCLUDING_OVERTIME_AND_SHOOTOUT",
        "SOCCER": "FULL_TIME_1X2_EXCLUDING_EXTRA_TIME",
        "TENNIS": "MATCH_WINNER_INCLUDING_RETIREMENT_RULES",
        "PGA": "TOURNAMENT_OR_HEAD_TO_HEAD_SETTLEMENT",
        "MMA": "FIGHT_WINNER_INCLUDING_DRAW_AND_NO_CONTEST",
        "BOXING": "FIGHT_WINNER_INCLUDING_DRAW_AND_NO_CONTEST",
    }.get(sport, "FULL_GAME_OUTRIGHT")


def _promote_cross_sport_scorer_result(row: dict[str, Any]) -> dict[str, Any]:
    """Surface the controlling scorer package on the Daily row result.

    Cross-sport discovery nests the actual scorer completion under ``detail``.
    Daily reduction, stage telemetry, and compact moneyline transport read
    top-level fields. Promoting the nested package preserves the real scorer
    codes/probabilities/blockers without inventing probability or soft-holding
    a hard rejection. Envelope ``rank_eligible`` / ``probability_publishable``
    win over nested values so the publication-chain rank ceiling still demotes.
    Visibility metadata is recomputed from those final eligibility flags so a
    demoted row cannot keep a stale ``OFFICIAL_QUALIFIED`` label.
    """
    detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
    if not detail:
        promoted = dict(row)
    else:
        promoted = {**row, **detail}
        promoted["detail"] = detail
        if "rank_eligible" in row:
            promoted["rank_eligible"] = row.get("rank_eligible") is True
        if "probability_publishable" in row:
            promoted["probability_publishable"] = row.get("probability_publishable") is True
        if "bucket" in row:
            promoted["bucket"] = row.get("bucket")
        if row.get("model_status") is not None:
            promoted["model_status"] = row.get("model_status")

    # Recompute presentation metadata from the final eligibility surface.
    # Numerical probabilities are preserved; only the visibility label/flags
    # are refreshed so rank-ceiling demotion cannot advertise OFFICIAL_QUALIFIED.
    return _annotate_probability_visibility(promoted)


def _cross_sport_stage_status(row: dict[str, Any]) -> str:
    """Native Daily stage terminal for one discovered cross-sport row.

    Hard terminals are read from the controlling scorer package (nested
    ``detail`` or promoted surface) so ``pick_rejected`` / purge labels are
    never soft-held as ``HELD``. ``bucket`` records the model outcome before
    the full-board overlay runs. The overlay may later withdraw
    ``rank_eligible`` when the publication-chain audit proves a mandatory
    stage unproven; a row without rank eligibility is not an approved stage.
    Pre-overlay, MODEL_COMPLETED already implies rank_eligible, so the
    completed path only ever lowers a row to HELD.
    """
    detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
    native = classify_stage_status(detail) if detail else classify_stage_status(row)
    if native in ("INVALID", "PURGED", "REJECTED"):
        return native
    completed = row.get("bucket") == discovery.MODEL_COMPLETED
    return "COMPLETED" if completed and row.get("rank_eligible") is True else "HELD"


def _build_cross_sport_terminal_rows(
    scan_rows: list[dict[str, Any]],
    covered_event_ids: set[str],
) -> list[dict[str, Any]]:
    """Shared Daily MONEYLINE terminal builder for base and installed paths."""
    rows: list[dict[str, Any]] = []
    for row in scan_rows:
        if str(row.get("official_event_id") or "") in covered_event_ids:
            continue
        payload = _promote_cross_sport_scorer_result(row)
        stage_status = _cross_sport_stage_status(row)
        if stage_status == "COMPLETED":
            # Same official-publication proof as the MLB canonical loop. It can
            # only depublish/hold; hard terminals and typed failures never
            # reach this branch, so they pass through unchanged.
            payload, stage_status = _guard_moneyline_result(payload)
        terminal_row = _terminal_row(
            "MONEYLINE",
            {
                key: row.get(key)
                for key in (
                    "official_event_id",
                    "commence_time_utc",
                    "home_team",
                    "away_team",
                    "sport",
                )
            },
            payload,
            assert_no_terminal_upgrade(reduce_row_terminal([stage_status])),
        )
        rows.append(attach_full_model_card_promotion(terminal_row))
    return rows


def _cross_sport_moneyline_rows(
    req: DailySnapshotRequest,
    *,
    run_id: str,
    event_api: Any,
    covered_event_ids: set[str],
    fetch_sport_events: Any = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """Discover the full cross-sport winner slate, then ask the registry per row.

    MLB's certified canonical-snapshot path above is untouched. This lane exists
    so the board stops *being* MLB whenever MLB is the only healthy bridge: every
    supported sport is discovered, rows whose sport has no registered model are
    retained with a typed MODEL_UNAVAILABLE, and the whole discovered slate
    reconciles.
    """
    if not discovery_feed.enabled():
        return None

    feed = fetch_sport_events
    if feed is None:
        feed = discovery_feed.union_feed(
            discovery_feed.odds_proxy_feed(),
            discovery_feed.rundown_board_feed(slate_date=req.requested_slate_date),
        )

    def resolve_model(event: discovery.DiscoveredEvent) -> Any:
        return bridge_runtime.TEAM_EVENT_BRIDGES.get(event.sport)

    def score(event: discovery.DiscoveredEvent, _model: Any) -> dict[str, Any]:
        if str(event.official_event_id or "") in covered_event_ids:
            return {
                "code": "ALREADY_SCORED_IN_CANONICAL_LANE",
                "probability_publishable": False,
                "rank_eligible": False,
                "can_execute": False,
            }
        try:
            request = TeamEventRequest(
                requester_host_identity="WOW_BETTING_ENGINE",
                research_run_id=run_id,
                requested_slate_date=req.requested_slate_date,
                requested_timezone=req.requested_timezone,
                candidate_family="OUTRIGHT_WINNER",
                decision_intent="BEST_SIDE",
                event_key=event.event_key,
                official_event_id=str(event.official_event_id),
                event_start_time_utc=str(event.commence_time_utc),
                sport=event.sport,
                league=event.league or event.sport,
                settlement_basis=_settlement_basis(event.sport),
                home_team=str(event.home_team),
                away_team=str(event.away_team),
                source_snapshot_id=f"discovery:{event.sport_key}:{event.official_event_id}",
            )
        except Exception as exc:  # noqa: BLE001 - a malformed row is inputs-insufficient
            return {
                "code": "MODEL_INPUTS_INSUFFICIENT",
                "blockers": ["TEAM_EVENT_REQUEST_CONTRACT_INVALID"],
                "error_type": type(exc).__name__,
                "probability_publishable": False,
                "rank_eligible": False,
                "can_execute": False,
            }
        try:
            # The registered bridge owns its own canonical acquisition, so a
            # discovered row that cannot be hydrated terminates as
            # MODEL_INPUTS_INSUFFICIENT rather than as a missing model.
            scored = _score_team_event_request(request, event_api=event_api)
            return _attach_post_score_market_evidence(request, scored)
        except HTTPException as exc:
            return _detail(exc)
        except Exception as exc:  # noqa: BLE001 - an invoked scorer that throws
            return {
                "code": "MODEL_SCORER_FAILED",
                "error_type": type(exc).__name__,
                "model_invoked": True,
                "probability_publishable": False,
                "rank_eligible": False,
                "can_execute": False,
            }

    scan = discovery.run_cross_sport_winner_scan(
        requested_slate_date=req.requested_slate_date,
        requested_timezone=req.requested_timezone,
        fetch_sport_events=feed,
        resolve_model=resolve_model,
        score_row=score,
        # "Across all sports" must inventory active regime variants too.
        # Without this, September discovery silently omitted NHL preseason
        # (and analogous NFL/NBA/MLB variants) and could make the slate appear
        # MLB-only even though the provider registry contained those events.
        include_regime_variants=True,
    )
    rows = _build_cross_sport_terminal_rows(list(scan.get("rows") or []), covered_event_ids)
    return rows, scan


def score_team_event_request(
    request: Any,
    *,
    event_api: Any,
    canonical_hydration_required: bool = False,
) -> dict[str, Any]:
    """Resolve the installed team-event scorer at call time.

    The registered bridge replaces the shared runtime's scorer after this
    module is imported. A module-level function binding keeps the pre-install
    MLB-only scorer, so discovered NFL rows would fail as MODEL_UNAVAILABLE
    before the NFL specialist, its calibrated bounds, or its receipts run.
    """
    scorer = getattr(team_event_runtime, "score_team_event_request", None)
    if not callable(scorer):
        scorer = bridge_runtime.score_registered_team_event_request
    return scorer(
        request,
        event_api=event_api,
        canonical_hydration_required=canonical_hydration_required,
    )


def _score_team_event_request(request: Any, *, event_api: Any) -> dict[str, Any]:
    return score_team_event_request(
        request, event_api=event_api, canonical_hydration_required=True
    )


def _has_scored_model_package(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    return any(
        result.get(field) is not None
        for field in (
            "calibrated_selection_probability",
            "calibrated_probability",
            "calibrated_home_probability",
            "calibrated_away_probability",
        )
    )


def _attach_post_score_market_evidence(
    request: Any,
    result: Any,
    *,
    resolver: Any = None,
) -> Any:
    """Attach post-score exact-line market context without changing model values."""
    if not isinstance(result, dict) or not _has_scored_model_package(result):
        return result
    if isinstance(result.get("llp_rundown_market_evidence"), dict):
        return result
    timing = "POST_SPORTING_SCORE_PRE_DOWNSTREAM_MARKET_GOVERNANCE"
    if resolver is None:
        try:
            from v17.llp_rundown_market_bridge import (
                POST_SCORE_TIMING,
                resolve_rundown_market_context,
            )

            timing = POST_SCORE_TIMING
            resolver = resolve_rundown_market_context
        except Exception:  # noqa: BLE001 - missing bridge is an explicit hold
            resolver = None
    if resolver is None:
        context: dict[str, Any] = {
            "status": "MARKET_BRIDGE_UNAVAILABLE",
            "prediction_authority": False,
            "market_role_evidence_only": True,
            "can_execute": False,
        }
    else:
        try:
            raw_context = resolver(request)
            if (
                not isinstance(raw_context, dict)
                or raw_context.get("can_execute") not in (None, False)
                or raw_context.get("probability_mutated_by_bridge") not in (None, False)
            ):
                context = {
                    "status": "MARKET_CONTEXT_INVALID",
                    "prediction_authority": False,
                    "market_role_evidence_only": True,
                    "can_execute": False,
                }
            else:
                context = dict(raw_context)
        except Exception as exc:  # noqa: BLE001 - market evidence never rewrites model terminal
            context = {
                "status": "MARKET_DATA_UNOBTAINABLE",
                "reason_code": type(exc).__name__,
                "prediction_authority": False,
                "market_role_evidence_only": True,
                "can_execute": False,
            }
    out = dict(result)
    out["llp_rundown_market_evidence"] = {
        **context,
        "market_context_timing": context.get("market_context_timing") or timing,
        "probability_mutated_by_bridge": False,
        "can_execute": False,
    }
    return out


def _guard_moneyline_result(result: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Apply official-publication proof without erasing the sporting output."""
    guard = evaluate_team_event_official_publication(result)
    guarded = {
        **result,
        "official_publication_guard": guard,
        "prepublication_claim": {
            "probability_publishable": result.get("probability_publishable"),
            "rank_eligible": result.get("rank_eligible"),
        },
    }
    if guard["official_publication_allowed"] is not True:
        # Depublication is a publication control, not a terminal. If the inner
        # model already decided a hard rejection, that terminal is preserved
        # rather than being softened into a hold by the guard.
        inner_status = classify_stage_status(result)
        guarded["probability_publishable"] = False
        guarded["rank_eligible"] = False
        return guarded, inner_status if inner_status in ("REJECTED", "PURGED") else "HELD"
    return guarded, "COMPLETED"


# Bounded scheduled Daily NBA forward-evidence pass: seven exact scalar/composite
# routes x two candidate players per call, optionally split across the current
# and next local slate within the same total candidate budget. The existing
# acquisition helper's deterministic hourly rotation advances across a larger
# slate. The wall-clock guard checks the deadline between discovery and
# hydration requests so a slow NBA source truncates the pass instead of running
# toward the scheduled Daily client's 240 s POST timeout.
NBA_FORWARD_EVIDENCE_DAILY_MAX_CANDIDATES = 14
NBA_FORWARD_EVIDENCE_DAILY_MAX_SECONDS = 45.0


def _acquire_nba_daily_forward_evidence(
    db: Any, req: Any
) -> tuple[dict[str, Any], list[str]]:
    """Seed bounded NBA snapshots through the existing Daily acquisition path.

    Called only when the Daily request opts in. It seeds all seven fitted
    routes, optionally across the next local slate, within one shared candidate
    budget and deadline without scoring Daily rows or adding a second producer
    or scheduler; source-rights and pregame gates stay inside the existing
    acquisition helper.
    """
    deadline = time.monotonic() + NBA_FORWARD_EVIDENCE_DAILY_MAX_SECONDS

    def past_deadline() -> bool:
        return time.monotonic() >= deadline

    next_slate_date = None
    if bool(getattr(req, "include_nba_next_slate", False)):
        next_slate_date = (
            date.fromisoformat(req.requested_slate_date) + timedelta(days=1)
        ).isoformat()

    acquisition = acquire_daily_prop_snapshots(
        db=db,
        requested_date=req.requested_slate_date,
        requested_timezone=req.requested_timezone,
        max_candidates=NBA_FORWARD_EVIDENCE_DAILY_MAX_CANDIDATES,
        include_nfl=False,
        include_nba=True,
        include_mlb=False,
        nba_should_stop=past_deadline,
        nba_next_slate_date=next_slate_date,
    )
    if acquisition.get("can_execute") is not False:
        raise RuntimeError("NBA_FORWARD_EVIDENCE_CAN_EXECUTE_INVARIANT_FAILED")
    blockers: list[str] = []
    if acquisition.get("status") == "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE":
        blockers.append("RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE")
    blockers.extend(acquisition.get("blockers") or [])
    return acquisition, blockers


def _run_daily_snapshot_impl(req: DailySnapshotRequest, *, db: Any, market_api: Any, event_api: Any) -> dict[str, Any]:
    try:
        date.fromisoformat(req.requested_slate_date)
    except ValueError:
        return {"run_id": f"v17-daily-{uuid4()}", "terminal": True, "run_status": "RUN_INVALID_REQUEST", "rows": [], "blockers": ["REQUESTED_SLATE_DATE_INVALID"], "can_execute": False}

    run_id = f"v17-daily-{uuid4()}"
    # Server-generated, non-secret provenance; never trust a client-supplied identity.
    # The same context is persisted with every detail row, so two concurrent
    # runs of the same event inventory can be reconciled by requested local date.
    request_context = {
        "request_trace_id": str(uuid4()),
        "requested_slate_date": req.requested_slate_date,
        "requested_timezone": req.requested_timezone,
        "caller_class": (
            "INTERNAL_AUTOMATION" if type(req).__name__ == "InternalDailySnapshotRequest"
            else "V17_DAILY_ACTION"
        ),
        "accepted_at_utc": datetime.now(timezone.utc).isoformat(),
        "can_execute": False,
    }
    rows: list[dict[str, Any]] = []
    blockers: list[str] = []
    requested_lanes = set(req.lanes)
    prop_acquisition: dict[str, Any] | None = None
    prop_manifest: list[dict[str, Any]] = []
    prop_exclusions: list[dict[str, Any]] = []
    prop_read_stats: dict[str, Any] = {}
    prop_candidate_accounting: dict[str, Any] | None = None
    nba_forward_acquisition: dict[str, Any] | None = None

    if "PROPS" in requested_lanes:
        try:
            prop_manifest = _prop_manifest_rows(
                db, req.requested_slate_date, req.requested_timezone,
                exclusions=prop_exclusions, stats=prop_read_stats,
            )
            prop_rows = prop_manifest[:req.max_props]
        except Exception as exc:
            prop_rows = []
            prop_manifest = []
            blockers.append(f"PROP_SNAPSHOT_QUERY_FAILED:{type(exc).__name__}")
        # A trusted orchestration context can require a fresh acquisition
        # even when the canonical slate is populated. Keep the initial manifest
        # to prioritize exact stale NFL identities; never infer market offers.
        refresh_targets = [
            {key: row.get(key) for key in
             ("event_id", "event_start_time", "sport", "player", "stat_type", "line")}
            for row in prop_manifest[:req.max_props]
            if _prop_manifest_requires_refresh([row], selected_limit=1)
        ]
        # max_props=0 is an explicit no-acquisition request, not an empty slate.
        if (
            req.max_props > 0
            and not any(str(x).startswith("PROP_SNAPSHOT_QUERY_FAILED") for x in blockers)
            and (
                not prop_manifest
                or bool(refresh_targets)
                or force_daily_prop_acquisition()
            )
        ):
            prop_acquisition = acquire_daily_prop_snapshots(
                db=db,
                requested_date=req.requested_slate_date,
                requested_timezone=req.requested_timezone,
                max_candidates=max(req.max_props * 3, req.max_props),
                include_nfl=True,
                include_nba=True,
                refresh_targets=refresh_targets,
            )
            if prop_acquisition.get("status") in {"DATA_UNOBTAINABLE", "COMPLETED_WITH_SOURCE_BLOCKERS"}:
                blockers.extend(prop_acquisition.get("blockers") or [])
            elif prop_acquisition.get("status") == "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE":
                blockers.append("RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE")
                blockers.extend(prop_acquisition.get("blockers") or [])
            try:
                prop_manifest = _prop_manifest_rows(
                    db, req.requested_slate_date, req.requested_timezone,
                    exclusions=prop_exclusions, stats=prop_read_stats,
                    retain_exclusion_snapshot_ids=_receipt_snapshot_ids(prop_acquisition),
                )
                prop_rows = prop_manifest[:req.max_props]
            except Exception as exc:
                prop_rows = []
                prop_manifest = []
                blockers.append(f"PROP_SNAPSHOT_QUERY_FAILED:{type(exc).__name__}")

            persisted = int(prop_acquisition.get("persisted") or 0)
            if persisted > 0 and not prop_manifest:
                handoff = _prop_handoff_reconciliation(
                    acquisition=prop_acquisition, canonical_manifest=prop_manifest,
                    scored_rows=0, exclusions=prop_exclusions,
                )
                if not (
                    prop_read_stats.get("read_complete") is True
                    and handoff["persisted_to_canonical_balanced"] is True
                ):
                    blockers.append("PROP_SNAPSHOT_INGESTION_EMPTY")

        for row in prop_rows:
            identity = {key: row.get(key) for key in ("event_id", "event_start_time", "sport", "player", "stat_type", "line", "source_snapshot_id")}
            outcomes: list[dict[str, Any]] = []
            for direction in ("MORE", "LESS"):
                try:
                    scored = market_api.score_prop(market_api.ScorePropRequest(**{**identity, "direction": direction}), "WOW_BETTING_ENGINE")
                    outcomes.append({"direction": direction, "status": classify_stage_status(scored), "payload": scored})
                except HTTPException as exc:
                    # A typed rejection returned as an error still carries the
                    # controlling model's terminal; it is classified, not assumed held.
                    detail = _detail(exc)
                    outcomes.append({"direction": direction, "status": classify_stage_status(detail), "payload": detail})
                except Exception as exc:
                    outcomes.append({"direction": direction, "status": "HELD", "payload": {"code": "PROP_SCORER_EXCEPTION", "error_type": type(exc).__name__, "probability_publishable": False, "can_execute": False}})
            publishable = any(
                x.get("status") == "COMPLETED"
                and x["payload"].get("probability_publishable") is True
                and _prop_outcome_rank_eligible(x["payload"])
                for x in outcomes
            )
            # This table freezes sporting evidence, not an authenticated
            # sportsbook offer (offer ID/book/period/quote timestamp/price).
            # Even a successful fitted sporting model cannot authorize a
            # market-value edge or a multi-leg betting card from this source.
            # Keep calibrated sporting evidence and model evaluation intact.
            source_times = row.get("source_timestamps")
            source_times = source_times if isinstance(source_times, dict) else {}
            discovery_line = any(key in source_times for key in (
                "WOW_AUTONOMOUS_DISCOVERY_LINE",
                "INPUT_CAPTURE_V17_DAILY_AUTONOMOUS_DISCOVERY",
            ))
            offer_receipt = {
                "status": "MARKET_OFFER_NOT_ATTESTED",
                "line_provenance": (
                    "AUTONOMOUS_DISCOVERY_PRIOR10_HALF_POINT"
                    if discovery_line else "UNVERIFIED_SOURCE_LINE"
                ),
                "exact_offer_verified": False,
                "market_value_edge_eligible": False,
                "market_card_eligible": False,
                "can_execute": False,
            }
            official_publication_allowed = any(
                official_prop_direction_publication_allowed(x)
                for x in outcomes
                if isinstance(x, dict)
            )
            sporting_publishable = any(
                sporting_probability_publishable(x.get("payload"))
                for x in outcomes
                if isinstance(x, dict)
            )
            terminal_row = _terminal_row(
                "PROPS", identity,
                {
                    "outcomes": outcomes,
                    "probability_publishable": publishable,
                    "rank_eligible": publishable,
                    "sporting_probability_publishable": sporting_publishable,
                    "official_publication_allowed": official_publication_allowed,
                    "probability_visibility_status": prop_publication_visibility(
                        sporting_publishable=sporting_publishable,
                        official_publication_allowed=official_publication_allowed,
                    ),
                    "market_offer_verification": offer_receipt,
                    "market_value_edge_eligible": False,
                    "market_card_eligible": False,
                    "can_execute": False,
                },
                _props_row_reduction(outcomes),
            )
            terminal_row["market_offer_verification"] = offer_receipt
            terminal_row["market_card_eligible"] = False
            terminal_row["sporting_probability_publishable"] = sporting_publishable
            terminal_row["official_publication_allowed"] = official_publication_allowed
            if isinstance(terminal_row.get("result"), dict):
                terminal_row["result"]["official_publication_allowed"] = official_publication_allowed
            official_publication_allowed = official_prop_row_publication_allowed(terminal_row)
            terminal_row["official_publication_allowed"] = official_publication_allowed
            if isinstance(terminal_row.get("result"), dict):
                terminal_row["result"]["official_publication_allowed"] = official_publication_allowed
            terminal_row["probability_visibility_status"] = prop_publication_visibility(
                sporting_publishable=sporting_publishable,
                official_publication_allowed=official_publication_allowed,
            )
            if isinstance(terminal_row.get("result"), dict):
                terminal_row["result"]["probability_visibility_status"] = terminal_row[
                    "probability_visibility_status"
                ]
            rows.append(terminal_row)

    if "PROPS" in requested_lanes:
        scored_prop_rows = sum(1 for row in rows if row.get("lane") == "PROPS")
        eligible_not_scored = max(len(prop_manifest) - len(prop_rows), 0)
        reason_counts = dict(prop_read_stats.get("excluded_by_reason") or {})
        excluded_rows = int(prop_read_stats.get("excluded_rows") or 0)
        if eligible_not_scored:
            reason_counts["MAX_PROPS_LIMIT"] = (
                reason_counts.get("MAX_PROPS_LIMIT", 0) + eligible_not_scored
            )
        seen = int(prop_read_stats.get("raw_rows_read") or 0)
        merged_rows = int(prop_read_stats.get("canonical_merged_rows") or 0)
        accounted = scored_prop_rows + eligible_not_scored + excluded_rows + merged_rows
        accounting_balanced = prop_read_stats.get("read_complete") is True and accounted == seen
        prop_candidate_accounting = {
            "manifest_rows_seen": seen,
            "raw_rows_read": seen,
            "canonical_merged_rows": merged_rows,
            "read_complete": prop_read_stats.get("read_complete") is True,
            "eligible_rows": len(prop_manifest),
            "scored_rows": scored_prop_rows,
            "eligible_not_scored_rows": eligible_not_scored,
            "excluded_rows": excluded_rows,
            "accounted_rows": accounted,
            "excluded_by_reason": reason_counts,
            "exclusions": prop_exclusions[:50],
            "exclusions_truncated": max(excluded_rows - 50, 0),
            "balanced": accounting_balanced,
            "can_execute": False,
        }
        if not accounting_balanced:
            blockers.append("RUN_INVALID_PROP_CANDIDATE_ACCOUNTING")

    cross_sport_audit: dict[str, Any] | None = None
    if "MONEYLINE" in requested_lanes:
        try:
            event_rows = _team_rows(db, req.requested_slate_date, req.max_team_events)
        except Exception as exc:
            event_rows = []
            blockers.append(f"TEAM_EVENT_SNAPSHOT_QUERY_FAILED:{type(exc).__name__}")
        for event in event_rows:
            identity = {key: event.get(key) for key in ("official_event_id", "event_start_time", "home_team", "away_team", "snapshot_id")}
            identity["sport"] = str(event.get("sport") or "MLB")
            request = TeamEventRequest(requester_host_identity="WOW_BETTING_ENGINE", research_run_id=run_id, requested_slate_date=req.requested_slate_date, requested_timezone=req.requested_timezone, candidate_family="OUTRIGHT_WINNER", decision_intent="BEST_SIDE", event_key=f"MLB:{event['official_event_id']}", official_event_id=str(event["official_event_id"]), event_start_time_utc=event["event_start_time"], sport="MLB", league="MLB", settlement_basis="FULL_GAME_INCLUDING_EXTRA_INNINGS", home_team=event["home_team"], away_team=event["away_team"], source_snapshot_id=str(event["snapshot_id"]), latest_material_update_timestamp=event.get("snapshot_timestamp"), sport_specific_evidence={"venue": event.get("venue_name"), "home_starting_pitcher": event.get("home_probable_pitcher"), "away_starting_pitcher": event.get("away_probable_pitcher"), "home_starter_status": "PROBABLE", "away_starter_status": "PROBABLE", "home_lineup_status": "PROJECTED", "away_lineup_status": "PROJECTED"})
            try:
                result = _score_team_event_request(request, event_api=event_api)
            except HTTPException as exc:
                result = _detail(exc)
            except Exception as exc:
                result = {"code": "TEAM_EVENT_SCORER_EXCEPTION", "error_type": type(exc).__name__, "probability_publishable": False, "can_execute": False}
            result = _attach_post_score_market_evidence(request, result)
            result, stage_status = _guard_moneyline_result(result)
            reduction = assert_no_terminal_upgrade(reduce_row_terminal([stage_status]))
            rows.append(attach_full_model_card_promotion(_terminal_row("MONEYLINE", identity, result, reduction)))

        # Broad discovery runs after — never instead of — the certified MLB
        # canonical lane, and never filtered by which sports have a model.
        covered = {str(event.get("official_event_id") or "") for event in event_rows}
        try:
            produced = _cross_sport_moneyline_rows(
                req, run_id=run_id, event_api=event_api, covered_event_ids=covered
            )
        except Exception as exc:  # noqa: BLE001 - discovery defects must not void the lane
            produced = None
            blockers.append(f"CROSS_SPORT_DISCOVERY_FAILED:{type(exc).__name__}")
        if produced is not None:
            cross_sport_rows, cross_sport_audit = produced
            cross_sport_audit = dict(cross_sport_audit)
            acquisition_details = [
                dict(detail)
                for detail in (cross_sport_audit.pop("acquisition_details", []) or [])
                if isinstance(detail, dict)
            ]
            expected_acquisition_targets = [
                dict(target)
                for target in (
                    cross_sport_audit.pop("expected_acquisition_targets", []) or []
                )
                if isinstance(target, dict)
            ]
            acquisition_persistence = persist_acquisition_detail(
                db,
                run_id=run_id,
                details=acquisition_details,
                expected_targets=expected_acquisition_targets,
            )
            acquisition_ref = acquisition_detail_reference(
                run_id=run_id,
                detail_available=bool(acquisition_persistence.get("detail_available")),
                details_count=int(acquisition_persistence.get("details_expected") or 0),
            )
            cross_sport_audit["acquisition_detail_persistence"] = acquisition_persistence
            cross_sport_audit["acquisition_detail_ref"] = acquisition_ref
            cross_sport_audit["acquisition_family_summary"] = summarize_acquisition_by_family(
                acquisition_details
            )
            reconciliation = dict(cross_sport_audit.get("reconciliation") or {})
            detail_accounted = acquisition_persistence.get("detail_available") is True and not (
                acquisition_persistence.get("blockers")
            )
            if acquisition_persistence.get("board_completeness") is True:
                reconciliation["acquisition_detail_reconciliation"] = "PASS"
                reconciliation["board_completeness"] = "PASS"
            elif detail_accounted:
                # #823: every target is accounted for, but some failed. Truthful
                # partial board; not a run blocker and no row is changed.
                reconciliation["acquisition_detail_reconciliation"] = "PASS"
                reconciliation["board_completeness"] = "INCOMPLETE"
            else:
                reconciliation["acquisition_detail_reconciliation"] = "BLOCKED"
                reconciliation["board_completeness"] = "BLOCKED"
                blockers.extend(acquisition_persistence.get("blockers") or [])
            reconciliation["can_execute"] = False
            cross_sport_audit["reconciliation"] = reconciliation
            rows.extend(cross_sport_rows)
            if cross_sport_audit["reconciliation"]["row_reconciliation"] != "PASS":
                blockers.append("RUN_INVALID_CROSS_SPORT_ROW_RECONCILIATION")

    if bool(getattr(req, "include_nba", False)):
        nba_forward_acquisition, nba_blockers = _acquire_nba_daily_forward_evidence(db, req)
        blockers.extend(nba_blockers)

    prop_counts = _acquisition_counts(prop_acquisition)
    true_zero_upstream = (
        "PROPS" in requested_lanes
        and not prop_manifest
        and not (prop_read_stats.get("excluded_by_reason") or {}).get("EVIDENCE_BLOCKED")
        and prop_counts["lane_discovered_raw"] == 0
        and not any(str(x).startswith("PROP_SNAPSHOT_QUERY_FAILED") for x in blockers)
        and not any(x in blockers for x in ("PROP_SNAPSHOT_INGESTION_EMPTY", "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE"))
        and not (prop_acquisition and prop_acquisition.get("status") == "DATA_UNOBTAINABLE")
    )
    if not rows and not blockers:
        if true_zero_upstream:
            blockers.append("NO_CANONICAL_PREGAME_SNAPSHOTS")
        elif "PROPS" not in requested_lanes:
            blockers.append("NO_CANONICAL_PREGAME_SNAPSHOTS")

    requested_limits = {"PROPS": req.max_props, "MONEYLINE": req.max_team_events}
    lane_reconciliation = {
        lane: _lane_reconciliation(
            rows,
            lane,
            blockers,
            prop_acquisition,
            prop_manifest if lane == "PROPS" else None,
            requested_limit=requested_limits.get(lane),
            exclusions=prop_exclusions if lane == "PROPS" else None,
        )
        for lane in requested_lanes
    }
    # Full per-row evidence is persisted before the response is compacted, so
    # compact transport relocates evidence rather than discarding it.
    detail_persistence = persist_row_detail(
        db, run_id=run_id, rows=rows, request_context=request_context
    )
    blockers.extend(detail_persistence.get("blockers") or [])

    run_status = "COMPLETED"
    if "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE" in blockers:
        run_status = "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE"
    elif blockers:
        run_status = "COMPLETED_WITH_ACQUISITION_BLOCKERS"

    # Independent evidence lane: runs on every pass, including the hourly
    # team-event pass (max_props=0), because it never adds Daily rows.
    _run_nba_pra_offer_intake(db, market_api)
    _run_nba_points_offer_intake(db, market_api)

    stage_progression = _compute_stage_progression_by_sport(rows)
    stage_progression_by_sport = stage_progression["by_sport"]
    scoring_run_status = _compute_scoring_run_status(rows, stage_progression)

    response = {
        "run_id": run_id,
        "deployed_sha": _render_deployed_sha(),
        "terminal": True,
        "run_status": run_status,
        "scoring_run_status": scoring_run_status,
        "stage_progression": stage_progression,
        "stage_progression_by_sport": stage_progression_by_sport,
        "requested_slate_date": req.requested_slate_date,
        "requested_timezone": req.requested_timezone,
        "request_trace_id": request_context["request_trace_id"],
        "caller_class": request_context["caller_class"],
        "requested_lanes": sorted(requested_lanes),
        "rows": rows,
        "reconciliation": _reconcile(rows),
        "lane_reconciliation": lane_reconciliation,
        "cross_sport_discovery_audit": cross_sport_audit,
        "prop_acquisition": prop_acquisition,
        "nba_forward_acquisition": nba_forward_acquisition,
        "prop_candidate_accounting": prop_candidate_accounting,
        "row_detail_persistence": detail_persistence,
        "blockers": list(dict.fromkeys(blockers)),
        "can_execute": False,
    }
    if req.response_mode == "FULL":
        response["response_mode"] = "FULL"
        return response
    return compact_response(response, detail_available=bool(detail_persistence.get("detail_available")))


def run_daily_snapshot(
    req: DailySnapshotRequest,
    *,
    db: Any,
    market_api: Any,
    event_api: Any,
    _heavy_permit: memory_admission.HeavyJobPermit | None = None,
) -> dict[str, Any]:
    """Run one Daily slate inside the shared bounded heavyweight slot."""
    owned_permit: memory_admission.HeavyJobPermit | None = None
    if _heavy_permit is None:
        owned_permit = memory_admission.acquire_heavy_job("DAILY_SNAPSHOT")

    token = source_policy.begin_paid_budget_scope()
    try:
        return _run_daily_snapshot_impl(
            req,
            db=db,
            market_api=market_api,
            event_api=event_api,
        )
    finally:
        source_policy.end_paid_budget_scope(token)
        if owned_permit is not None:
            owned_permit.release()


_ACQUISITION_LOGGER = logging.getLogger("wow.v17.prop_evidence_acquisition")
_ACQUISITION_STATE_KEY = "wow_prop_evidence_acquisition_scheduler_installed"


def _int_env(name: str, default: int, *, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, min(value, maximum))


def _install_prop_evidence_acquisition_scheduler(app: FastAPI, *, db_client_fn: Any) -> None:
    """Give prop evidence acquisition an autonomous pass.

    Off by default: enabling it is an explicit production decision, exactly like
    the forward cohort loop it feeds. It seeds the same snapshots the
    authenticated daily route already produces and changes no scoring,
    publication, or calibration semantics.
    """
    if os.getenv("WOW_PROP_EVIDENCE_ACQUISITION_ENABLED", "0") != "1":
        return
    if getattr(app.state, _ACQUISITION_STATE_KEY, False):
        return
    setattr(app.state, _ACQUISITION_STATE_KEY, True)

    interval_seconds = _int_env(
        "WOW_PROP_EVIDENCE_ACQUISITION_INTERVAL_SECONDS", 3600, minimum=300, maximum=86400
    )
    max_candidates = _int_env(
        "WOW_PROP_EVIDENCE_ACQUISITION_MAX_CANDIDATES", 60, minimum=1, maximum=200
    )
    forward_days = _int_env("WOW_PROP_EVIDENCE_ACQUISITION_FORWARD_DAYS", 2, minimum=1, maximum=3)
    initial_delay_seconds = _int_env(
        "WOW_PROP_EVIDENCE_ACQUISITION_INITIAL_DELAY_SECONDS", 15, minimum=0, maximum=300
    )
    timezone_name = os.getenv("WOW_PROP_EVIDENCE_ACQUISITION_TIMEZONE", "America/Chicago").strip() or "America/Chicago"

    @app.on_event("startup")
    async def schedule_prop_evidence_acquisition() -> None:
        task = asyncio.create_task(
            run_prop_evidence_acquisition_loop(
                db_client_fn=db_client_fn,
                logger=_ACQUISITION_LOGGER,
                interval_seconds=interval_seconds,
                max_candidates=max_candidates,
                forward_days=forward_days,
                timezone_name=timezone_name,
                initial_delay_seconds=initial_delay_seconds,
            )
        )
        tasks = getattr(app.state, "wow_prop_evidence_acquisition_tasks", None)
        if tasks is None:
            tasks = set()
            app.state.wow_prop_evidence_acquisition_tasks = tasks
        tasks.add(task)
        task.add_done_callback(tasks.discard)


def install_daily_snapshot_route(app: FastAPI, *, auth_dependency: Any, db_client_fn: Any, market_api: Any, event_api: Any) -> None:
    install_v17_detailed_evidence(app, auth_dependency=auth_dependency, market_api=market_api)
    install_prop_forward_cohort_route(app, auth_dependency=auth_dependency, db_client_fn=db_client_fn, market_api=market_api)
    _install_prop_evidence_acquisition_scheduler(app, db_client_fn=db_client_fn)
    from v17.nba_pretip_prop_intake import install_nba_pretip_prop_intake

    install_nba_pretip_prop_intake(app, db_client_fn=db_client_fn, market_api=market_api)
    # Additive LLP read-only readback is OFF unless explicitly enabled. It
    # consumes durable Daily row details; it never calls the NFL Pick'em runtime,
    # changes the existing /rows contract, or performs any scoring.
    if os.getenv("WOW_LLP_TEAM_INTELLIGENCE_READBACK_ENABLED", "0") == "1":
        from v17.llp_team_intelligence_readback import install_llp_team_intelligence_readback

        install_llp_team_intelligence_readback(
            app, auth_dependency=auth_dependency, db_client_fn=db_client_fn
        )
    if any(getattr(route, "path", None) == "/v17/daily-snapshot-run" for route in app.router.routes):
        return

    @app.post("/v17/daily-snapshot-run", dependencies=[auth_dependency], operation_id="runWowV17DailySnapshot")
    def daily_snapshot_run(req: DailySnapshotRequest):
        try:
            return run_daily_snapshot(
                req,
                db=db_client_fn(),
                market_api=market_api,
                event_api=event_api,
            )
        except memory_admission.HeavyJobDeferred as exc:
            raise HTTPException(status_code=503, detail=exc.receipt()) from exc

    @app.get(
        "/v17/daily-snapshot-run/{run_id}/rows",
        dependencies=[auth_dependency],
        operation_id="readWowV17DailySnapshotRowDetail",
    )
    def daily_snapshot_row_detail(
        run_id: str,
        offset: int = 0,
        limit: int = DETAIL_PAGE_DEFAULT_LIMIT,
    ):
        """Page the full per-row evidence a compact Daily response points at."""
        return read_row_detail_page(
            db_client_fn(),
            run_id=run_id,
            offset=offset,
            limit=min(limit, DETAIL_PAGE_MAX_LIMIT),
        )

    @app.get(
        "/v17/daily-snapshot-run/{run_id}/acquisition-details",
        dependencies=[auth_dependency],
        operation_id="readWowV17DailySnapshotAcquisitionDetail",
    )
    def daily_snapshot_acquisition_detail(
        run_id: str,
        offset: int = 0,
        limit: int = ACQUISITION_DETAIL_PAGE_DEFAULT_LIMIT,
    ):
        """Page sanitized target-level acquisition outcomes for one Daily run."""
        return read_acquisition_detail_page(
            db_client_fn(),
            run_id=run_id,
            offset=offset,
            limit=min(limit, ACQUISITION_DETAIL_PAGE_MAX_LIMIT),
        )
