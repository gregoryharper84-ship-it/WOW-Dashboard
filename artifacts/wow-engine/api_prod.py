"""Production WOW governed backend compatibility layer.

This wrapper preserves the proven MLB event bridge from api_g11 and provides
lane-scoped governance/acquisition contracts used by api_prod_market.

Player props are a WOW Betting Engine lane, not an LLP Team Betting lane.
The production prop scorer is owned by api_prod_market and traverses:
  WOW_BETTING_ENGINE -> Render -> Supabase evidence -> controlling specialist
  -> WOW_PROP_FITTED_MODEL_V1 -> calibration -> wow_predictions.

The direct api_prod /score-prop route intentionally fails closed after the
capability/evidence/specialist gates. It can never fall back to the legacy
pitcher-shaped FittedParamsBundle scorer if this module is started directly.

No live wager execution is possible here; can_execute is always false.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional

from fastapi import Depends, FastAPI, Header, HTTPException

import api as base_api
import api_g11 as event_api
from mcp_acceptance_auth import build_action_auth_dependency
from wolfram_arithmetic_auditor import readiness as wolfram_arithmetic_readiness

ScorePropRequest = base_api.ScorePropRequest
_require_action_api_key = build_action_auth_dependency(base_api._require_action_api_key)
get_client = base_api.get_client

PROP_CAPABILITY_KEY = "PROP_PROBABILITY"
MLB_EVENT_CAPABILITY_KEY = "MLB_EVENT_PROBABILITY"
LLP_IDENTITIES = {
    "LLP",
    "LLP_TEAM_BETTING_MODEL",
    "LLP_TEAM_BETTING_ENGINE",
    "WOW_LLP_TEAM_BETTING_MODEL",
}

app = FastAPI(
    title=event_api.app.title,
    version=event_api.app.version,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.router.routes.extend(
    route
    for route in event_api.app.router.routes
    if not (
        (getattr(route, "path", None) == "/score-prop" and "POST" in (getattr(route, "methods", set()) or set()))
        or (getattr(route, "path", None) == "/governance" and "GET" in (getattr(route, "methods", set()) or set()))
    )
)
app.exception_handlers.update(event_api.app.exception_handlers)


def _runtime_capability(capability_key: str) -> dict[str, Any]:
    """Read one lane capability from Supabase; missing evidence fails closed."""
    try:
        result = (
            get_client()
            .table("wow_runtime_capabilities")
            .select("capability_key,capability_status,evidence,can_execute,updated_at")
            .eq("capability_key", capability_key)
            .limit(1)
            .execute()
        )
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "RUNTIME_CAPABILITY_LEDGER_UNAVAILABLE",
                "capability_key": capability_key,
                "probability_publishable": False,
                "can_execute": False,
            },
        ) from exc

    rows = result.data or []
    if not rows:
        return {
            "capability_key": capability_key,
            "capability_status": "UNAVAILABLE",
            "evidence": {"reason": "RUNTIME_CAPABILITY_ROW_MISSING"},
            "can_execute": False,
            "updated_at": None,
        }
    row = dict(rows[0])
    row["can_execute"] = False
    return row


def _prop_evidence(req: ScorePropRequest) -> dict[str, Any]:
    if not req.player:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PROP_PLAYER_IDENTITY_REQUIRED",
                "failure_class": "RUN_INVALID_ACQUISITION_INCOMPLETE",
                "probability_publishable": False,
                "can_execute": False,
            },
        )
    try:
        result = get_client().rpc(
            "wow_prop_evidence_snapshot",
            {
                "p_source_snapshot_id": req.source_snapshot_id,
                "p_event_id": req.event_id,
                "p_sport": req.sport,
                "p_player": req.player,
                "p_stat_type": req.stat_type,
                "p_line": req.line,
            },
        ).execute()
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "PROP_EVIDENCE_BRIDGE_UNAVAILABLE",
                "probability_publishable": False,
                "can_execute": False,
            },
        ) from exc

    payload = result.data
    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=503,
            detail={
                "code": "PROP_EVIDENCE_BRIDGE_INVALID_RESPONSE",
                "probability_publishable": False,
                "can_execute": False,
            },
        )
    return payload


_ISO_GAME_TIME = re.compile(r"\d{4}-\d{2}-\d{2}(?:T.+)?")
_NFL_GAME_ID = re.compile(r"(\d{4})_(\d{2})_([A-Z]{2,3})_([A-Z]{2,3})")


def _nfl_week(box: dict[str, Any]) -> tuple[int, int]:
    """Season and week, only when label, fields and canonical game id all agree.

    ``2025-W10`` is NFL week 10. Python would read it as an ISO calendar week.
    """
    match = _NFL_GAME_ID.fullmatch(str(box["game_id"]))
    if match is None or match[3] == match[4]:
        raise ValueError("game id is not a canonical NFL game id")
    season, week = int(match[1]), int(match[2])
    if (box["season"], box["week"]) != (season, week) or box["date"] != f"{season}-W{week:02d}":
        raise ValueError("NFL season/week identity disagrees")
    if not 1 <= week <= 22:
        raise ValueError("NFL week is out of range")
    return season, week


def _chronology(log: list[Any], boxes: Any) -> tuple[str, list[Any]]:
    """Return the game-log direction and one sort key per game.

    Writers differ: NFL snapshots are stored oldest first, MLB, NBA and WNBA
    newest first. The direction is read from the aligned box scores, never
    assumed from the sport. Anything ambiguous is UNVERIFIED.
    """
    unverified: tuple[str, list[Any]] = ("UNVERIFIED", [])
    if not isinstance(boxes, list) or len(boxes) != len(log) or len(log) < 2:
        return unverified
    try:
        labels = [str(box["date"]) for box in boxes]
        weekly = any("W" in label for label in labels)
        if weekly:
            keys: list[Any] = [_nfl_week(box) for box in boxes]
        elif all(_ISO_GAME_TIME.fullmatch(label) for label in labels):
            if len({"T" in label for label in labels}) != 1:
                return unverified
            keys = [datetime.fromisoformat(label.replace("Z", "+00:00")) for label in labels]
        else:
            return unverified
        ids = [str(box[name]) for box in boxes for name in ("game_id", "official_game_pk") if box.get(name)]
        if len(set(ids)) != len(ids) or (weekly and len(set(keys)) != len(keys)):
            return unverified
        steps = list(zip(keys, keys[1:]))
        if keys[0] < keys[-1] and all(x <= y for x, y in steps):
            return "OLDEST_FIRST", keys
        if keys[0] > keys[-1] and all(x >= y for x, y in steps):
            return "NEWEST_FIRST", keys
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    return unverified


def _latest(log: list[Any], order: str, keys: list[Any], count: int) -> list[Any]:
    """The latest ``count`` games in stored order, or [] when that set is ambiguous."""
    if order == "UNVERIFIED":
        return []
    if len(log) <= count:
        return list(log)
    cut = len(log) - count if order == "OLDEST_FIRST" else count
    if keys[cut - 1] == keys[cut]:
        return []
    return log[cut:] if order == "OLDEST_FIRST" else log[:cut]


def _history_basis(log: list[Any], boxes: Any) -> dict[str, Any]:
    """Say which games the history holds, so L5 is not read as "last five played".

    The NFL writer records ``opportunity`` (targets, carries or attempts) for each
    game and leaves out games without any. Other writers do not record it, so
    their basis is not claimed here.
    """
    recorded = (
        isinstance(boxes, list)
        and 0 < len(boxes) == len(log)
        and all(
            isinstance(box, dict)
            and isinstance(box.get("opportunity"), (int, float))
            and not isinstance(box["opportunity"], bool)
            and box["opportunity"] > 0
            for box in boxes
        )
    )
    if not recorded:
        return {"history_basis": "UNSPECIFIED", "history_basis_note": None}
    return {
        "history_basis": "GAMES_WITH_RECORDED_OPPORTUNITY",
        "history_basis_note": (
            "L5 and L10 count only games with at least one target, carry or attempt for this stat. "
            "Games played without one are left out, so these may not be the last games played."
        ),
    }


def _visible_acquisition_evidence(evidence: dict[str, Any], line: float) -> dict[str, Any]:
    """Return auditable non-probability acquisition evidence to the caller."""
    raw_log = evidence.get("game_log")
    log = list(raw_log) if isinstance(raw_log, list) else []
    order, keys = _chronology(log, evidence.get("box_score_log"))
    values, l5 = _latest(log, order, keys, 10), _latest(log, order, keys, 5)
    more = sum(1 for value in values if isinstance(value, (int, float)) and value > line)
    less = sum(1 for value in values if isinstance(value, (int, float)) and value < line)
    pushes = sum(1 for value in values if isinstance(value, (int, float)) and value == line)
    return {
        "evidence_snapshot_id": evidence.get("source_snapshot_id"),
        "hydration_status": evidence.get("hydration_status"),
        "l10_values": values,
        "l5_values": l5,
        "l10_n": len(values),
        "l5_n": len(l5),
        "history_order": order,
        "history_n": len(log),
        **_history_basis(log, evidence.get("box_score_log")),
        "exact_line_results": {
            "line": line,
            "more_n": more,
            "less_n": less,
            "push_n": pushes,
        },
        "role_status": evidence.get("role_status"),
        "role_timestamp": evidence.get("role_timestamp"),
        "opportunity_ledger": evidence.get("opportunity_ledger"),
        "source_timestamps": evidence.get("source_timestamps") or {},
        "evidence_version": evidence.get("evidence_version"),
        "rate_provenance": evidence.get("rate_provenance"),
        "probability_fields_withheld": True,
        "can_execute": False,
    }


def _visible_model_evidence(row: Any) -> dict[str, Any]:
    """Project the legacy event/model fields still used by compatibility tests."""
    return {
        "effective_sample_size": getattr(row, "effective_sample_size", None),
        "simulation_draws": getattr(row, "simulation_draws", None),
        "regime_model_version": getattr(row, "regime_model_version", None),
        "calibration_status": getattr(row, "calibration_status", None),
        "calibration_version": getattr(row, "calibration_version", None),
        "bounds_method_version": getattr(row, "bounds_method_version", None),
        "calibrated_probability_lower_bound": getattr(row, "calibrated_probability_lower_bound", None),
        "calibrated_probability_upper_bound": getattr(row, "calibrated_probability_upper_bound", None),
        "model_timestamp": getattr(row, "model_timestamp", None),
        "probability_publishable": bool(getattr(row, "probability_publishable", False)),
        "can_execute": False,
    }


def _reject_llp_prop_identity(model_identity: Optional[str]) -> str:
    identity = (model_identity or "WOW_BETTING_ENGINE").strip().upper()
    if identity in LLP_IDENTITIES:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "LLP_PLAYER_PROP_SCOPE_PROHIBITED",
                "message": "LLP Team Betting Model is governed for team/event outright winners and upsets, not player props. Use the WOW Betting Engine prop lane.",
                "probability_publishable": False,
                "can_execute": False,
            },
        )
    return identity


@app.get("/governance")
def governance():
    """Report global state plus explicit event/prop lane capabilities."""
    global_state = base_api._query_deployment_gate_state()
    calibration_health = base_api._query_calibration_health()

    if global_state:
        global_capability = global_state.get("governed_probability_capability", "UNAVAILABLE")
        global_status = global_state.get("governed_probability_status", "NOT_PRODUCED")
        deployment_gates = global_state.get("deployment_gates", [])
    else:
        global_capability = "UNAVAILABLE"
        global_status = "NOT_PRODUCED"
        deployment_gates = "GATE_LEDGER_UNREACHABLE"

    # Imported lazily: v17/__init__ composes the active runtime at import time
    # and must not run before api_prod_market is in sys.modules.
    from v17.prop_capability_manifest import declared_prop_lane_manifest

    event_lane = _runtime_capability(MLB_EVENT_CAPABILITY_KEY)
    prop_lane = _runtime_capability(PROP_CAPABILITY_KEY)

    return {
        "governed_probability_capability": global_capability,
        "governed_probability_status": global_status,
        "probability_publishable": False,
        "can_execute": False,
        "deployment_gates": deployment_gates,
        "calibration_health": calibration_health,
        "compute_provider": "RENDER",
        "database_provider": "SUPABASE",
        "deployed_sha": base_api._render_deployed_sha(),
        "lane_capabilities": {
            MLB_EVENT_CAPABILITY_KEY: {
                "status": event_lane.get("capability_status", "UNAVAILABLE"),
                "evidence": event_lane.get("evidence") or {},
                "probability_publishable": False,
                "can_execute": False,
            },
            PROP_CAPABILITY_KEY: {
                "status": prop_lane.get("capability_status", "UNAVAILABLE"),
                "evidence": prop_lane.get("evidence") or {},
                # Every reachable prop lane is declared with its true status, so
                # an active route can never be silently absent from the manifest.
                "declared_lanes": declared_prop_lane_manifest(),
                "probability_publishable": False,
                "can_execute": False,
            },
        },
        "routing_contract": {
            "LLP_TEAM_BETTING_MODEL": "/score-event only for governed team/event outright-winner lanes",
            "WOW_BETTING_ENGINE_PLAYER_PROPS": "/score-prop via api_prod_market",
            "prop_required_path": "WOW_BETTING_ENGINE->RENDER->SUPABASE_EVIDENCE->CONTROLLING_SPECIALIST->WOW_PROP_FITTED_MODEL_V1->CALIBRATION->WOW_PREDICTIONS",
        },
        "arithmetic_audit": wolfram_arithmetic_readiness(),
    }


@app.post(
    "/score-prop",
    dependencies=[Depends(_require_action_api_key)],
    operation_id="scoreWowProp",
)
def score_prop(
    req: ScorePropRequest,
    x_wow_model_identity: Optional[str] = Header(default=None, alias="X-WOW-Model-Identity"),
):
    """Compatibility prop boundary that cannot invoke the legacy scorer.

    The route keeps governance, acquisition, and specialist gates intact so a
    direct launch still fails with the most specific upstream blocker. If those
    gates pass and the capability is AVAILABLE, it stops rather than touching
    the retired pitcher-shaped scoring path. The serving production wrapper
    api_prod_market owns the certified discrete-PMF runtime.
    """
    model_identity = _reject_llp_prop_identity(x_wow_model_identity)
    lane = _runtime_capability(PROP_CAPABILITY_KEY)

    evidence = _prop_evidence(req)
    if evidence.get("ok") is not True or evidence.get("code") != "PROP_EVIDENCE_READY":
        detail = dict(evidence)
        detail.setdefault("code", "RUN_INVALID_ACQUISITION_INCOMPLETE")
        detail["failure_class"] = "RUN_INVALID_ACQUISITION_INCOMPLETE"
        detail["specialist_invoked"] = False
        detail["probability_publishable"] = False
        detail["can_execute"] = False
        raise HTTPException(status_code=422, detail=detail)

    specialist = base_api._controlling_specialist_provider(req.sport, req.stat_type)
    if specialist is None:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "SPECIALIST_ROUTING_UNAVAILABLE",
                "evidence_hydration": "PASS",
                "probability_publishable": False,
                "can_execute": False,
            },
        )
    if specialist.get("controlling_specialist") == "MODEL_UNAVAILABLE":
        raise HTTPException(
            status_code=422,
            detail={
                "code": "MODEL_UNAVAILABLE",
                "controlling_specialist": "MODEL_UNAVAILABLE",
                "sport": specialist.get("sport"),
                "canonical_prop_type": specialist.get("canonical_prop_type"),
                "evidence_hydration": "PASS",
                "probability_publishable": False,
                "can_execute": False,
            },
        )

    if lane.get("capability_status") != "AVAILABLE":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "PROP_PROBABILITY_UNAVAILABLE",
                "governed_probability_capability": "UNAVAILABLE",
                "governed_probability_status": "NOT_PRODUCED",
                "capability_evidence": lane.get("evidence") or {},
                "evidence_hydration": "PASS",
                "acquisition_evidence": _visible_acquisition_evidence(evidence, req.line),
                "controlling_specialist": specialist.get("controlling_specialist"),
                "backend_traversal": {
                    "requester_model": model_identity,
                    "render": "PASS",
                    "supabase_capability": "PASS",
                    "supabase_evidence": "PASS",
                    "controlling_specialist": "PASS",
                    "governed_model": "BLOCKED",
                    "prediction_ledger_write": "NOT_ATTEMPTED",
                },
                "model_path": "WOW_PROP_FITTED_MODEL_V1->RAW_DISCRETE_DISTRIBUTION->CALIBRATION->PERSISTENCE",
                "probability_publishable": False,
                "can_execute": False,
            },
        )

    raise HTTPException(
        status_code=409,
        detail={
            "code": "PROP_DISCRETE_RUNTIME_ENTRYPOINT_REQUIRED",
            "message": "Legacy api_prod prop scoring is retired. The governed production prop runtime is api_prod_market.",
            "evidence_hydration": "PASS",
            "controlling_specialist": specialist.get("controlling_specialist"),
            "backend_traversal": {
                "requester_model": model_identity,
                "supabase_capability": "PASS",
                "supabase_evidence": "PASS",
                "controlling_specialist": "PASS",
                "legacy_fitted_params_path": "DISABLED",
                "prediction_ledger_write": "NOT_ATTEMPTED",
            },
            "model_path": "WOW_PROP_FITTED_MODEL_V1->RAW_DISCRETE_DISTRIBUTION->CALIBRATION->PERSISTENCE",
            "probability_publishable": False,
            "can_execute": False,
        },
    )
