"""Exact official-stat settlement overlay for NBA P/R/A scalar and composite props.

Grades immutable governed NBA prediction rows against the official NBA CDN final
boxscore (``boxscore_{game_id}.json``) for the 7 exact routes that already have
registered fitted CANDIDATE artifacts: POINTS, REBOUNDS, ASSISTS, PRA,
POINTS_REBOUNDS, POINTS_ASSISTS, and REBOUNDS_ASSISTS.

It never infers a neighboring stat, never combines games, never substitutes
sportsbook settlement, and never grants model, calibration, certification,
promotion, publication, or execution authority.

THREE_POINTERS_MADE remains ``CERTIFIED_OFFICIAL_OUTCOME_ADAPTER_NOT_WIRED``
(model build required) and FANTASY_SCORE keeps its separate scoring-profile
component settlement blocker.

``can_execute`` is always false.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
import sys
from typing import Any, Callable, Mapping

import httpx

from v17 import nba_official_source_rights as source_rights
from v17 import nba_propline_final_settlement as propline
import v17.prop_exact_route_settlement as settlement
import v17.prop_exact_route_settlement_scope_guard as scope_guard
from v17.nba_points_official_history import BOX_BASE, HEADERS as NBA_CDN_HEADERS
from v17.prop_universal_forward_evidence import route_key, route_token

CAN_EXECUTE = False
OFFICIAL_SOURCE = "NBA_OFFICIAL_CDN_LIVE_BOXSCORE"
_PATCH_MARKER = "_nba_prop_exact_settlement_installed"
_GAME_ID_RE = re.compile(r"^[0-9]{10}$")
_PLAYER_ID_RE = re.compile(r"^[0-9]+$")

NBA_STAT_COMPONENTS: dict[str, tuple[str, ...]] = {
    "POINTS": ("points",),
    "REBOUNDS": ("reboundsTotal",),
    "ASSISTS": ("assists",),
    "PRA": ("points", "reboundsTotal", "assists"),
    "POINTS_REBOUNDS": ("points", "reboundsTotal"),
    "POINTS_ASSISTS": ("points", "assists"),
    "REBOUNDS_ASSISTS": ("reboundsTotal", "assists"),
}
NBA_SUPPORTED = frozenset(("NBA", stat) for stat in NBA_STAT_COMPONENTS)

_PREVIOUS_ROUTE_STATUS = settlement._route_status
_PREVIOUS_RUN_EXACT_ROUTE_SETTLEMENT = settlement.run_exact_route_settlement


FINAL_BOXSCORE_PURPOSE = "FINAL_BOXSCORE"
NBA_SOURCE_UNAVAILABLE_BLOCKER = "NBA_FINAL_BOXSCORE_SOURCE_UNAVAILABLE"


def nba_final_boxscore_ready() -> bool:
    """The fixed final-boxscore adapter is enabled; provider reachability is tested per fetch."""
    return True


def nba_settlement_route_ready(key: tuple[str, str]) -> bool:
    return key in NBA_SUPPORTED and (
        nba_final_boxscore_ready() or (key == ("NBA", "PRA") and propline.ready())
    )


def propline_batch(*, http_get: Callable[..., Any]) -> propline.Batch | None:
    return propline.Batch(http_get=http_get) if propline.ready() else None


def hydrate_propline_snapshots(db: Any, pending: list[dict[str, Any]],
                              snapshot_map: dict[str, dict[str, Any]]) -> None:
    """Read full pregame clearance only for PRA when the alternate is approved."""
    if not propline.ready():
        return
    ids = list(dict.fromkeys(str(row["source_snapshot_id"]) for row in pending
                           if route_key(row.get("sport"), row.get("stat_type")) == ("NBA", "PRA")
                           and row.get("source_snapshot_id")))
    for chunk in settlement._chunks(ids):
        rows = settlement._paginate(
            "wow_prop_evidence_snapshots.select_propline_final_settlement_identity",
            lambda chunk=chunk: db.table("wow_prop_evidence_snapshots")
            .select("source_snapshot_id,event_id,event_start_time,sport,player,stat_type,line,"
                    "role_status,opportunity_ledger,captured_at,hydration_status,blockers,can_execute")
            .in_("source_snapshot_id", chunk),
        )
        snapshot_map.update({str(row["source_snapshot_id"]): row for row in rows
                             if row.get("source_snapshot_id") in chunk})


def settle_propline_pra(prediction: Mapping[str, Any], snapshot: Mapping[str, Any],
                        *, batch: propline.Batch, now: datetime) -> dict[str, Any]:
    return batch.grade(prediction, snapshot, now=now, settlement_result=settlement._settlement_result)


def nba_final_boxscore_source_hold() -> dict[str, Any]:
    return {
        "status": "OFFICIAL_SOURCE_UNAVAILABLE",
        "blocker": NBA_SOURCE_UNAVAILABLE_BLOCKER,
        "can_execute": False,
    }


def _final_boxscore_url_allowed(url: str) -> bool:
    # Keep exact host/path validation; the separate permit registry is not a
    # prerequisite for NBA source acquisition or settlement.
    return source_rights._valid_url_for_purpose(FINAL_BOXSCORE_PURPOSE, url) is True


def nba_final_boxscore_outcome_allowed(snapshot: Mapping[str, Any], outcome: Mapping[str, Any]) -> bool:
    """Revalidate the exact endpoint and canonical event/player identity before writes."""
    if outcome.get("settlement_source") == propline.source_url(snapshot):
        return propline.outcome_allowed(snapshot, outcome)
    role = snapshot.get("role_status")
    game_id = str(role.get("official_game_id") or "").strip() if isinstance(role, Mapping) else ""
    if not _GAME_ID_RE.fullmatch(game_id):
        return False
    url = f"{BOX_BASE}boxscore_{game_id}.json"
    return outcome.get("settlement_source") == url and _final_boxscore_url_allowed(url)


def _route_status(key: tuple[str, str]) -> tuple[str, str | None, str | None]:
    if key in NBA_SUPPORTED:
        if key == ("NBA", "PRA") and propline.ready():
            return settlement.SETTLEMENT_READY, propline.SOURCE, None
        if not nba_final_boxscore_ready():
            return "OFFICIAL_SOURCE_UNAVAILABLE", None, NBA_SOURCE_UNAVAILABLE_BLOCKER
        return settlement.SETTLEMENT_READY, OFFICIAL_SOURCE, None
    return _PREVIOUS_ROUTE_STATUS(key)


def _extract_players(game: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    """Return both teams' player rows, or None when either roster is missing or empty.

    Both rosters must be present; an absent player is unresolved, not proof of
    nonparticipation. Only an explicit matched player row can establish DNP.
    """
    players: list[Mapping[str, Any]] = []
    for side in ("homeTeam", "awayTeam"):
        team = game.get(side)
        if not isinstance(team, Mapping):
            return None
        roster = team.get("players")
        if not isinstance(roster, list):
            return None
        entries = [entry for entry in roster if isinstance(entry, Mapping)]
        if not entries:
            return None
        players.extend(entries)
    return players


def _non_negative_int(value: Any) -> float | None:
    number = settlement._finite_number(value)
    if number is None or number < 0 or not number.is_integer():
        return None
    return float(number)


def settle_nba_scalar(
    prediction: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    *,
    http_get: Callable[..., Any] = httpx.get,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stat_type = str(prediction.get("stat_type") or "").strip().upper()
    components = NBA_STAT_COMPONENTS.get(stat_type)
    if components is None:
        return {
            "status": "MODEL_OR_IDENTITY_UNSUPPORTED",
            "blocker": "NBA_STAT_SETTLEMENT_UNSUPPORTED",
            "can_execute": False,
        }

    role = snapshot.get("role_status") if isinstance(snapshot.get("role_status"), Mapping) else {}
    game_id = str(role.get("official_game_id") or "").strip()
    player_id = str(role.get("player_id") or "").strip()
    if not _GAME_ID_RE.fullmatch(game_id) or not _PLAYER_ID_RE.fullmatch(player_id):
        return {
            "status": "IDENTITY_UNRESOLVED",
            "blocker": "NBA_OFFICIAL_GAME_AND_PLAYER_ID_REQUIRED",
            "can_execute": False,
        }

    url = f"{BOX_BASE}boxscore_{game_id}.json"
    if not _final_boxscore_url_allowed(url):
        return nba_final_boxscore_source_hold()

    def fetch_exact_endpoint(request_url: str, **kwargs: Any) -> Any:
        # Only this exact fixed endpoint is fetched; redirects are never followed.
        if request_url != url:
            raise RuntimeError("NBA_FINAL_BOXSCORE_URL_MISMATCH")
        kwargs["follow_redirects"] = False
        response = http_get(request_url, **kwargs)
        if int(getattr(response, "status_code", 0)) != 200:
            raise RuntimeError("NBA_FINAL_BOXSCORE_HTTP_NOT_OK")
        return response

    try:
        payload = settlement._request_json(
            url, http_get=fetch_exact_endpoint, headers=NBA_CDN_HEADERS
        )
    except Exception as exc:
        return {
            "status": "OFFICIAL_SOURCE_UNAVAILABLE",
            "error_type": type(exc).__name__,
            "can_execute": False,
        }

    game = payload.get("game") if isinstance(payload, Mapping) else None
    if not isinstance(game, Mapping):
        return {"status": "OFFICIAL_SOURCE_INVALID", "can_execute": False}
    if str(game.get("gameId") or "").strip() != game_id:
        return {"status": "OFFICIAL_EVENT_ID_MISMATCH", "can_execute": False}
    try:
        game_status = int(game.get("gameStatus"))
    except (TypeError, ValueError):
        game_status = 0
    if game_status != 3:
        return {"status": "NOT_FINAL", "game_status": game.get("gameStatus"), "can_execute": False}

    players = _extract_players(game)
    if players is None:
        return {
            "status": "OFFICIAL_SOURCE_INVALID",
            "blocker": "NBA_FINAL_BOXSCORE_ROSTER_INCOMPLETE",
            "can_execute": False,
        }
    matches = [p for p in players if str(p.get("personId") or "").strip() == player_id]
    if not matches:
        return {
            "status": "IDENTITY_UNRESOLVED",
            "blocker": "NBA_FINAL_BOXSCORE_PLAYER_MISSING",
            "can_execute": False,
        }
    if len(matches) != 1:
        return {
            "status": "OFFICIAL_PLAYER_EVENT_IDENTITY_AMBIGUOUS",
            "match_n": len(matches),
            "can_execute": False,
        }

    player_row = matches[0]
    played = player_row.get("played")
    # The official feed may encode its 0/1 flag as a string or an integer.
    # Do not turn missing, boolean or malformed flags into participation proof.
    flag = str(played).strip() if type(played) in (str, int) else None
    if flag not in ("0", "1"):
        return {
            "status": "OFFICIAL_SOURCE_INVALID",
            "blocker": "NBA_FINAL_BOXSCORE_PARTICIPATION_UNVERIFIED",
            "can_execute": False,
        }
    if flag == "0":
        stats = player_row.get("statistics")
        # A DNP flag with positive or invalid P/R/A counts is contradictory.
        if isinstance(stats, Mapping):
            for column in NBA_STAT_COMPONENTS["PRA"]:
                if column in stats and _non_negative_int(stats[column]) != 0:
                    return {
                        "status": "OFFICIAL_SOURCE_INVALID",
                        "blocker": "NBA_FINAL_BOXSCORE_PARTICIPATION_CONFLICT",
                        "can_execute": False,
                    }
        return {
            "status": "SETTLED_VOID_DNP",
            "outcome": settlement._settlement_result(
                prediction=prediction,
                actual_stat=None,
                source=url,
                now=now,
                void_reason="PLAYER_DNP",
            ),
            "can_execute": False,
        }

    stats = player_row.get("statistics")
    if not isinstance(stats, Mapping):
        return {
            "status": "OFFICIAL_STAT_MISSING",
            "stat_columns": list(components),
            "can_execute": False,
        }

    values = [_non_negative_int(stats.get(column)) for column in components]
    if any(value is None for value in values):
        return {
            "status": "OFFICIAL_STAT_MISSING",
            "stat_columns": list(components),
            "can_execute": False,
        }

    actual = float(sum(value for value in values if value is not None))
    result: dict[str, Any] = {
        "status": "SETTLED",
        "outcome": settlement._settlement_result(
            prediction=prediction,
            actual_stat=actual,
            source=url,
            now=now,
        ),
        "can_execute": False,
    }
    if len(components) > 1:
        result["settlement_components"] = {
            column: value for column, value in zip(components, values)
        }
        result["composite_method"] = "EXACT_SAME_OFFICIAL_PLAYER_EVENT_ROW_SUM"
    return result


def run_exact_route_settlement(
    req: settlement.ExactRouteSettlementRequest,
    *,
    db: Any,
    http_get: Callable[..., Any] = httpx.get,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Settle one globally bounded immutable-forward batch across all wired routes."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    requested_routes = settlement._parse_routes(req.routes)
    supported_requested = set(requested_routes) & set(settlement.SUPPORTED_SETTLEMENT_ROUTES)
    supported_requested.difference_update(key for key in NBA_SUPPORTED if not nba_settlement_route_ready(key))
    predictions = scope_guard._eligible_forward_predictions(
        db,
        requested_routes=supported_requested,
        now=now,
    ) if supported_requested else []
    ids = [str(row["prediction_id"]) for row in predictions if row.get("prediction_id")]
    existing = settlement._existing_outcomes(db, ids) if ids else set()
    pending = [
        row for row in predictions
        if str(row.get("prediction_id")) not in existing
    ][: req.limit]
    snapshot_ids = [
        str(row["source_snapshot_id"])
        for row in pending
        if row.get("source_snapshot_id")
    ]
    snapshot_map = settlement._snapshots(db, snapshot_ids) if snapshot_ids else {}

    batch = propline_batch(http_get=http_get)
    if batch is not None:
        hydrate_propline_snapshots(db, pending, snapshot_map)

    nfl_supported = getattr(settlement, "NFL_SUPPORTED", frozenset())
    settle_nfl_fn = getattr(settlement, "settle_nfl_scalar", None)

    results: list[dict[str, Any]] = []
    for prediction in pending:
        prediction_id = str(prediction.get("prediction_id") or "")
        snapshot_id = str(prediction.get("source_snapshot_id") or "")
        snapshot = snapshot_map.get(snapshot_id)
        key = route_key(prediction.get("sport"), prediction.get("stat_type"))
        if not snapshot:
            results.append({
                "prediction_id": prediction_id,
                "route": route_token(*key),
                "status": "IDENTITY_UNRESOLVED",
                "blocker": "SOURCE_SNAPSHOT_REQUIRED",
                "can_execute": False,
            })
            continue

        if key in settlement.MLB_SUPPORTED:
            result = settlement.settle_mlb_scalar(
                prediction, snapshot, http_get=http_get, now=now
            )
        elif key in settlement.WNBA_SUPPORTED:
            result = settlement.settle_wnba_scalar(
                prediction, snapshot, http_get=http_get, now=now
            )
        elif key in nfl_supported and callable(settle_nfl_fn):
            result = settle_nfl_fn(
                prediction, snapshot, http_get=http_get, now=now
            )
        elif key == ("NBA", "PRA") and batch is not None:
            result = settle_propline_pra(prediction, snapshot, batch=batch, now=now)
        elif key in NBA_SUPPORTED:
            result = settle_nba_scalar(
                prediction, snapshot, http_get=http_get, now=now
            )
        else:
            result = {
                "status": "EXACT_ROUTE_SETTLEMENT_ADAPTER_REQUIRED",
                "can_execute": False,
            }

        outcome = result.get("outcome") if isinstance(result.get("outcome"), dict) else None
        if outcome is not None:
            if key in NBA_SUPPORTED and not nba_final_boxscore_outcome_allowed(snapshot, outcome):
                result = nba_final_boxscore_rights_hold()
            else:
                settlement._persist_outcome(db, outcome)
        results.append({
            "prediction_id": prediction_id,
            "route": route_token(*key),
            **result,
        })

    settled = sum(
        1 for row in results if str(row.get("status") or "").startswith("SETTLED")
    )
    held = len(results) - settled
    route_dispositions = []
    for key in requested_routes:
        status, source, blocker = settlement._route_status(key)
        route_dispositions.append({
            "sport": key[0],
            "stat_type": key[1],
            "status": status,
            "official_source": source,
            "blocker": blocker,
            "can_execute": False,
        })

    return {
        "terminal": True,
        "run_status": "COMPLETED",
        "requested_routes": len(requested_routes),
        "supported_settlement_routes_requested": len(supported_requested),
        "forward_evidence_predictions_eligible": len(predictions),
        "pending_predictions_considered": len(pending),
        "settled_or_voided": settled,
        "held": held,
        "results": results,
        "route_dispositions": route_dispositions,
        "full_settlement_inventory": settlement.build_settlement_inventory(),
        "settlement_scope": "IMMUTABLE_FORWARD_EVIDENCE_ONLY",
        "ordinary_prediction_rows_excluded": True,
        "calibration_performed": False,
        "certification_performed": False,
        "promotion_performed": False,
        "production_registration_performed": False,
        "can_execute": False,
    }


def install() -> None:
    if getattr(settlement, _PATCH_MARKER, False):
        return

    settlement.NBA_SUPPORTED = NBA_SUPPORTED
    settlement.SUPPORTED_SETTLEMENT_ROUTES = frozenset(
        set(settlement.SUPPORTED_SETTLEMENT_ROUTES) | set(NBA_SUPPORTED)
    )
    settlement._route_status = _route_status
    settlement.settle_nba_scalar = settle_nba_scalar
    if not hasattr(settlement, "settle_nfl_scalar"):
        settlement.run_exact_route_settlement = run_exact_route_settlement
        scope_guard.run_exact_route_settlement = run_exact_route_settlement

        for module_name in (
            "v17.prop_lifecycle_autopilot",
            "v17.prop_forward_cohort_route",
        ):
            module = sys.modules.get(module_name)
            if module is not None:
                setattr(module, "run_exact_route_settlement", run_exact_route_settlement)

    setattr(settlement, _PATCH_MARKER, True)


install()


__all__ = [
    "CAN_EXECUTE",
    "NBA_STAT_COMPONENTS",
    "NBA_SUPPORTED",
    "OFFICIAL_SOURCE",
    "install",
    "run_exact_route_settlement",
    "settle_nba_scalar",
]
