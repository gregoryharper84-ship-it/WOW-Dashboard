"""Live NBA POINTS forward-evidence capture attempt (WOW-MTCE-001 Phase 2).

Attempts the governed acquisition path for candidate
NBA_POINTS_JOINT_RESIDUAL_CANDIDATE_V1_ee0620690bcd. Does not invent sportsbook
lines. Discovery half-point lines are not authentic offers.

Preserves exact failure codes when provider/hydration/rights are blocked.
can_execute=false; no certification or promotion.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

CAN_EXECUTE = False
CANDIDATE_VERSION = "NBA_POINTS_JOINT_RESIDUAL_CANDIDATE_V1_ee0620690bcd"
VALIDATION_PROJECT = "wow-engine-validation"


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(payload: Any) -> str:
    return sha256(_canonical(payload).encode()).hexdigest()


def attempt_nba_points_forward_capture(
    *,
    source_head_sha: str,
    prop_evidence_snapshots_nba: int = 0,
    forward_evidence_captures_nba: int = 0,
    live_probe: bool = True,
) -> dict[str, Any]:
    """Run a live capture probe and return an immutable status receipt body."""
    now = datetime.now(timezone.utc).isoformat()
    typed_blockers: list[str] = []
    probe: dict[str, Any] = {
        "attempted_at_utc": now,
        "candidate_model_artifact_version": CANDIDATE_VERSION,
        "reuse_path": [
            "v17.nba_scalar_fitted_candidate",
            "v17.prop_fitted_provider",
            "v17.prop_universal_forward_evidence",
            "v17.daily_prop_acquisition._acquire_nba_daily_prop_snapshots",
            "v17.nba_prop_auto_hydration",
        ],
        "authentic_book_lines_invented": False,
        "discovery_half_point_lines_are_not_authentic_offers": True,
        "line_source_if_hydrated": "PRIOR10_MEDIAN_HALF_POINT_DISCOVERY_ONLY",
    }

    sources_ready = False
    rights_code = "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"
    schedule_probe: dict[str, Any] = {"status": "NOT_RUN"}
    if live_probe:
        try:
            from v17.nba_prop_auto_hydration import (
                NBA_OFFICIAL_SOURCE_RIGHTS_MISSING,
                NBA_SCHEDULE_URL,
                CDN_HEADERS,
                PREGAME_SCHEDULE,
                NBAPropHydrationError,
                _request_json,
                nba_prop_pregame_sources_ready,
            )
            import httpx

            sources_ready = bool(nba_prop_pregame_sources_ready())
            rights_code = NBA_OFFICIAL_SOURCE_RIGHTS_MISSING
            probe["nba_prop_pregame_sources_ready"] = sources_ready
            if not sources_ready:
                typed_blockers.append(rights_code)
            try:
                _request_json(
                    NBA_SCHEDULE_URL,
                    purpose=PREGAME_SCHEDULE,
                    http_get=httpx.get,
                    headers=CDN_HEADERS,
                    error_code="NBA_SCHEDULE_UNAVAILABLE",
                )
                schedule_probe = {"status": "UNEXPECTED_SUCCESS"}
            except NBAPropHydrationError as exc:
                schedule_probe = {
                    "status": "BLOCKED",
                    "code": exc.code,
                    "detail": dict(exc.detail or {}),
                }
                if exc.code not in typed_blockers:
                    typed_blockers.append(exc.code)
            # Independent raw CDN observation (not an authorized capture).
            raw = httpx.get(
                NBA_SCHEDULE_URL, headers=dict(CDN_HEADERS), timeout=12.0, follow_redirects=False
            )
            probe["raw_cdn_schedule_http_status"] = int(raw.status_code)
            if int(raw.status_code) != 200:
                typed_blockers.append(f"NBA_CDN_SCHEDULE_HTTP_{int(raw.status_code)}")
        except Exception as exc:  # pragma: no cover - environment dependent
            schedule_probe = {
                "status": "PROBE_EXCEPTION",
                "error_type": type(exc).__name__,
                "message": str(exc)[:240],
            }
            typed_blockers.append(f"NBA_POINTS_CAPTURE_PROBE_EXCEPTION:{type(exc).__name__}")

    probe["schedule_probe"] = schedule_probe
    probe["nba_prop_pregame_sources_ready"] = sources_ready

    if prop_evidence_snapshots_nba <= 0:
        typed_blockers.append("NBA_PROP_EVIDENCE_SNAPSHOTS_ABSENT")
    if forward_evidence_captures_nba <= 0:
        typed_blockers.append("NBA_FORWARD_EVIDENCE_CAPTURES_ABSENT")
    typed_blockers.extend(
        [
            "NBA_AUTHENTIC_BOOK_LINE_FEED_ABSENT",
            "NBA_SCALAR_FORWARD_COHORT_NOT_CERTIFIED",
            "NBA_SCALAR_EXACT_LINE_CALIBRATION_MISSING",
            "NBA_SCALAR_CANONICAL_ACTION_CANARY_MISSING",
        ]
    )
    # Deduplicate preserving order.
    typed_blockers = list(dict.fromkeys(typed_blockers))

    if sources_ready is False:
        typed_blockers.append("NBA_CAPTURE_OBSERVATIONS_ARE_NOT_PROP_OFFERS")
        typed_blockers = list(dict.fromkeys(typed_blockers))

    body = {
        "kind": "WOW_MTCE_001_NBA_PROP_POINTS_FORWARD_EVIDENCE_STATUS",
        "status": "BLOCKED_WITH_EXACT_REASON",
        "evidence_kind": "EMPIRICAL_CAPTURE_ATTEMPT",
        "attempt_class": "LIVE_GOVERNED_PATH_PROBE",
        "stat": "POINTS",
        "lane": "WOW_PROP_LANE",
        "validation_project": VALIDATION_PROJECT,
        "source_head_sha": source_head_sha,
        "fitted_artifact": {
            "model_artifact_version": CANDIDATE_VERSION,
            "model_family": "NBA_PLAYER_PROP_EMPIRICAL_RESIDUAL_JOINT_V1",
            "sport": "NBA",
            "stat_type": "POINTS",
            "active": False,
            "promoted": False,
            "candidate_research_active": True,
            "probability_publishable": False,
        },
        "prop_evidence_snapshots_nba": int(prop_evidence_snapshots_nba),
        "forward_evidence_captures_nba": int(forward_evidence_captures_nba),
        "capture_attempt": probe,
        "authorized_alternatives_tried": [
            "nba_prop_pregame_sources_ready",
            "NBA CDN schedule via nba_prop_auto_hydration._request_json",
            "raw CDN schedule GET",
        ],
        "nba_capture_observations_note": (
            "wow_v17_nba_capture_observations are team-event rows, not prop offers"
        ),
        "typed_blockers": typed_blockers,
        "authentic_historical_offers_invented": False,
        "genuine_points_pregame_snapshot": False,
        "shadow_scoring_receipt": None,
        "next_action": (
            "Obtain reviewed NBA official source permits + authentic pregame book lines; "
            "do not invent lines or waive rights gates"
        ),
        "certification_status": "NOT_CERTIFIED",
        "prospective_certification_eligible": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
        "issue_comment_ids": [7444615544, 7444686798, 7444839062],
    }
    body["receipt_sha256"] = _sha256({k: v for k, v in body.items() if k != "receipt_sha256"})
    return body


__all__ = [
    "CAN_EXECUTE",
    "CANDIDATE_VERSION",
    "attempt_nba_points_forward_capture",
]
