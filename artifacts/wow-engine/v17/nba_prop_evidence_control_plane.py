"""Bounded OIDC control plane for NBA scalar prop forward evidence.

The Render web-process evidence scheduler is intentionally memory-bounded.
This route lets a governed GitHub OIDC workflow seed immutable pregame evidence
in small repeat-safe batches by reusing the existing official-CDN NBA daily
acquisition adapter (`_acquire_nba_daily_prop_snapshots`).

Official CDN/stats GETs remain default-deny until code-reviewed permits exist
in `nba_official_source_rights`. Missing rights are reported honestly; this
route never invents permits, sportsbook lines, certification, promotion,
publication, ranking, pricing, or execution authority. can_execute=false.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

import httpx
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field

from github_actions_oidc import scout_route_auth_dependency
from v17 import memory_admission
from v17.nba_prop_auto_hydration import (
    NBA_OFFICIAL_SOURCE_RIGHTS_MISSING,
    PROVIDER_ID,
    nba_prop_pregame_sources_ready,
)

CAN_EXECUTE = False
ROUTE_PATH = "/internal/v17/nba-prop-forward-evidence/acquire"
SPORT = "NBA"
STAT_TYPES = (
    "POINTS",
    "REBOUNDS",
    "ASSISTS",
    "PRA",
    "POINTS_REBOUNDS",
    "POINTS_ASSISTS",
    "REBOUNDS_ASSISTS",
)


class NBAForwardEvidenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requested_date: str
    requested_timezone: str = "America/Chicago"
    candidate_offset: int = Field(default=0, ge=0, le=2000)
    max_candidates: int = Field(default=24, ge=1, le=48)


def _run_daily_nba_acquisition(**kwargs: Any) -> dict[str, Any]:
    # Late-bind so importing this control plane (for route install) does not pull
    # Celery/queue dependencies into every process.
    from v17.daily_prop_acquisition import _acquire_nba_daily_prop_snapshots

    return _acquire_nba_daily_prop_snapshots(**kwargs)


def acquire_nba_forward_evidence_batch(
    req: NBAForwardEvidenceRequest,
    *,
    db: Any,
    now: datetime | None = None,
    http_get: Callable[..., Any] = httpx.get,
) -> dict[str, Any]:
    """Seed bounded NBA discovery snapshots for the seven fitted scalar routes."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    rights_ready = nba_prop_pregame_sources_ready() is True
    result: dict[str, Any] = {
        "status": "COMPLETED",
        "sport": SPORT,
        "requested_date": req.requested_date,
        "requested_timezone": req.requested_timezone,
        "candidate_offset": req.candidate_offset,
        "max_candidates": req.max_candidates,
        "total_candidates": 0,
        "window_candidate_n": 0,
        "attempted": 0,
        "already_captured": 0,
        "hydrated": 0,
        "persisted": 0,
        "held": 0,
        "snapshot_write_failed": 0,
        "next_offset": None,
        "blockers": [],
        "stat_types": list(STAT_TYPES),
        "platform": PROVIDER_ID,
        "rights_ready": rights_ready,
        "probability_publishable": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "can_execute": False,
    }

    if not rights_ready:
        # Producer is reachable; official GETs remain default-deny until permits land.
        result["status"] = "DATA_UNOBTAINABLE"
        result["blockers"] = [NBA_OFFICIAL_SOURCE_RIGHTS_MISSING]
        return result

    # Daily acquisition advances large slates via hourly rotation; candidate_offset
    # is accepted for request-contract parity with MLB/NFL/WNBA and recorded above.
    _ = req.candidate_offset
    inner = _run_daily_nba_acquisition(
        db=db,
        requested_date=req.requested_date,
        requested_timezone=req.requested_timezone,
        max_candidates=req.max_candidates,
        now=now,
        http_get=http_get,
    )

    result["status"] = str(inner.get("status") or "COMPLETED")
    result["attempted"] = int(inner.get("attempted") or 0)
    result["hydrated"] = int(inner.get("hydrated") or 0)
    result["persisted"] = int(inner.get("persisted") or 0)
    result["held"] = int(inner.get("held") or 0)
    result["snapshot_write_failed"] = int(inner.get("snapshot_write_failed") or 0)
    result["blockers"] = list(inner.get("blockers") or [])
    result["total_candidates"] = int(inner.get("total_candidate_routes") or 0)
    result["window_candidate_n"] = result["attempted"]
    result["candidate_rotation_offset"] = inner.get("candidate_rotation_offset")
    result["candidate_source"] = inner.get("candidate_source")
    result["line_source"] = inner.get("line_source")
    result["feature_schema_version"] = inner.get("feature_schema_version")
    result["receipts"] = list(inner.get("receipts") or [])
    # Keep lifecycle contract fields fail-closed even if an inner adapter drifts.
    result["probability_publishable"] = False
    result["automatic_certification"] = False
    result["automatic_promotion"] = False
    result["can_execute"] = False
    return result


def install_nba_prop_forward_evidence_route(
    app: FastAPI,
    *,
    auth_dependency: Any,
    db_client_fn: Any,
) -> None:
    if any(getattr(route, "path", None) == ROUTE_PATH for route in app.router.routes):
        return

    @app.post(
        ROUTE_PATH,
        dependencies=[scout_route_auth_dependency(auth_dependency)],
        operation_id="acquireWowV17NbaPropForwardEvidence",
    )
    def acquire(req: NBAForwardEvidenceRequest) -> dict[str, Any]:
        try:
            return acquire_nba_forward_evidence_batch(req, db=db_client_fn())
        finally:
            memory_admission.release_process_memory()


__all__ = [
    "CAN_EXECUTE",
    "ROUTE_PATH",
    "STAT_TYPES",
    "NBAForwardEvidenceRequest",
    "acquire_nba_forward_evidence_batch",
    "install_nba_prop_forward_evidence_route",
]
