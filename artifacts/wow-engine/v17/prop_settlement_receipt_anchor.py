"""Read-only check that stored prop outcomes belong to valid pregame receipts.

For each exact prediction ID this reads the persisted prediction, its source
snapshot and its outcome, then re-grades the row against the official source
through the existing settlement adapters. A row is ``ANCHORED`` only when all
of these agree; everything else is ``HOLD`` with typed blockers.

It writes nothing. Ordinary prediction rows (no immutable-forward marker) can be
checked here but are never settled here: the candidate calibrator selects settled
rows without looking at that marker, so writing their outcomes would change its
training cohort.

``ANCHORED`` covers the official statistic only. It does not verify an exchange
contract result, where landing exactly on a threshold can be graded differently,
and it grants no calibration, certification, publication or execution authority.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re
from typing import Any, Callable, Mapping
from uuid import UUID

from fastapi import FastAPI
from fastapi.responses import JSONResponse
import httpx
from pydantic import BaseModel, ConfigDict, Field

import nfl_prop_auto_hydration as nfl_hydration
import v17.prop_exact_route_settlement as settlement
import v17.nfl_prop_settlement_overlay as nfl_overlay
import v17.nba_prop_settlement_overlay as nba_overlay
from v17.player_prop_acceptance_harness import _receipt_chronology_blockers
from v17.prop_universal_forward_evidence import EVIDENCE_SOURCE_KIND, route_key, route_token

CAN_EXECUTE = False
ROUTE_PATH = "/v17/prop-settlement-receipt-anchors"
MAX_PREDICTION_IDS = 10

_NFL_GAME_ID = re.compile(r"^\d{4}_\d{2}_([A-Z]{2,3})_([A-Z]{2,3})$")
_PREDICTION_FIELDS = (
    "prediction_id,source_snapshot_id,event_id,event_start_time,created_at,model_timestamp,locked_at,"
    "player,team,opponent,sport,stat_type,line,direction,model_provider_identity,"
    "model_artifact_version,model_artifact_checksum,primary_failure_path,evidence_source_kind"
)
_SNAPSHOT_FIELDS = (
    "source_snapshot_id,captured_at,event_id,event_start_time,sport,player,stat_type,line,"
    "role_status,opportunity_ledger"
)
_OUTCOME_FIELDS = (
    "prediction_id,official_result,actual_stat,hit,push,void,settlement_source,settlement_timestamp"
)


class SettlementReceiptAnchorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prediction_ids: list[UUID] = Field(min_length=1, max_length=MAX_PREDICTION_IDS)


class _CapturingGet:
    """Keep the payload an adapter graded so team identity uses the same response."""

    def __init__(self, http_get: Callable[..., Any]):
        self._http_get = http_get
        self.response: Any = None

    def __call__(self, url: str, **kwargs: Any) -> Any:
        self.response = self._http_get(url, **kwargs)
        return self.response


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _team_code(sport: str, value: Any) -> str:
    if sport == "NFL":
        return nfl_hydration._nflverse_team_code(value)
    return str(value or "").strip().upper()


def _team_pair(sport: str, team: Any, opponent: Any) -> tuple[str, str] | None:
    pair = _team_code(sport, team), _team_code(sport, opponent)
    return pair if all(pair) and pair[0] != pair[1] else None


def _snapshot_teams(sport: str, snapshot: Mapping[str, Any]) -> tuple[str, str] | None:
    role = _mapping(snapshot.get("role_status"))
    # NBA and WNBA snapshots may hold full names in team/opponent; tricodes are canonical.
    return _team_pair(
        sport,
        role.get("team_tricode") or role.get("team"),
        role.get("opponent_tricode") or role.get("opponent"),
    )


def _identity_blockers(prediction: Mapping[str, Any], snapshot: Mapping[str, Any]) -> list[str]:
    # The NFL adapter grades the role player when one is stored.
    role_player = _mapping(snapshot.get("role_status")).get("player") or snapshot.get("player")
    same = (
        str(prediction.get("event_id") or "") == str(snapshot.get("event_id") or "") != ""
        and settlement._name_key(prediction.get("player")) == settlement._name_key(snapshot.get("player")) != ""
        and settlement._name_key(prediction.get("player")) == settlement._name_key(role_player)
        and route_key(prediction.get("sport"), prediction.get("stat_type"))
        == route_key(snapshot.get("sport"), snapshot.get("stat_type"))
        and _decimal(prediction.get("line")) is not None
        and _decimal(prediction.get("line")) == _decimal(snapshot.get("line"))
    )
    return [] if same else ["SNAPSHOT_IDENTITY_MISMATCH"]


def _stored_team_blockers(
    sport: str, prediction: Mapping[str, Any], teams: tuple[str, str] | None
) -> list[str]:
    if teams is None:
        return ["TEAM_OPPONENT_UNPROVEN"]
    persisted = prediction.get("team"), prediction.get("opponent")
    conflict = any(
        value not in (None, "") and _team_code(sport, value) != expected
        for value, expected in zip(persisted, teams)
    )
    game = _NFL_GAME_ID.match(str(prediction.get("event_id") or "")) if sport == "NFL" else None
    if game is not None and {_team_code(sport, code) for code in game.groups()} != set(teams):
        conflict = True
    return ["TEAM_OPPONENT_CONFLICT"] if conflict else []


def _outcome_blockers(
    prediction: Mapping[str, Any], outcome: Mapping[str, Any], *, now: datetime
) -> list[str]:
    blockers: list[str] = []
    settled_at = settlement._aware(outcome.get("settlement_timestamp"))
    start = settlement._aware(prediction.get("event_start_time"))
    if settled_at is None or start is None or not start < settled_at <= now:
        blockers.append("OUTCOME_TIMING_INVALID")
    if not str(outcome.get("settlement_source") or "").strip():
        blockers.append("OUTCOME_SOURCE_MISSING")

    result = str(outcome.get("official_result") or "").upper()
    actual = _decimal(outcome.get("actual_stat"))
    line = _decimal(prediction.get("line"))
    direction = str(prediction.get("direction") or "").strip().upper()
    graded = result, outcome.get("hit"), outcome.get("push"), outcome.get("void")
    if outcome.get("void") is True or result.startswith("VOID"):
        if not result.startswith("VOID") or graded[1:] != (None, False, True) or actual is not None:
            blockers.append("OUTCOME_VOID_INCONSISTENT")
        return blockers
    if actual is None or line is None or direction not in {"MORE", "LESS"}:
        blockers.append("OUTCOME_GRADE_UNPROVEN")
        return blockers
    if actual == line:
        if graded != ("PUSH", None, True, False):
            blockers.append("PUSH_GRADE_MISMATCH")
        return blockers
    won = actual > line if direction == "MORE" else actual < line
    if graded != ("HIT" if won else "MISS", won, False, False):
        blockers.append("PUSH_GRADE_MISMATCH" if outcome.get("push") is True else "OUTCOME_GRADE_MISMATCH")
    return blockers


def _nfl_official_teams(
    snapshot: Mapping[str, Any], *, http_get: Callable[..., Any], now: datetime
) -> tuple[str, str] | None:
    role = _mapping(snapshot.get("role_status"))
    game_id = str(role.get("verified_canonical_event_id") or "").strip()
    season = int(role["provider_season"])
    player = str(role.get("player") or snapshot.get("player") or "")
    rows, _digest = nfl_hydration._cached_nflverse_rows(season, http_get=http_get, now_ts=now.timestamp())
    matches = [
        row for row in rows
        if str(row.get("game_id") or "").strip() == game_id
        and nfl_hydration._name_key(nfl_overlay._nfl_row_name(row)) == nfl_hydration._name_key(player)
    ]
    if matches:
        return _team_pair("NFL", matches[0].get("team"), matches[0].get("opponent_team")) if len(matches) == 1 else None
    # An inactive player has no stat row; the roster that proved the void names the team.
    team = nfl_overlay._roster_dnp_decision(
        canonical_game_id=game_id, season=season, player_name=player, http_get=http_get, now=now
    ).get("roster_team")
    game = _NFL_GAME_ID.match(game_id)
    if not team or game is None or team not in game.groups():
        return None
    away, home = game.groups()
    return _team_pair("NFL", team, home if team == away else away)


def _official_teams(
    sport: str,
    prediction: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    *,
    captured: Any,
    http_get: Callable[..., Any],
    now: datetime,
) -> tuple[str, str] | None:
    role = _mapping(snapshot.get("role_status"))
    if sport == "NFL":
        return _nfl_official_teams(snapshot, http_get=http_get, now=now)
    payload = _mapping(captured.json()) if captured is not None else {}
    if sport == "NBA":
        game = _mapping(payload.get("game"))
        sides = [_mapping(game.get(side)) for side in ("homeTeam", "awayTeam")]
        player_id = str(role.get("player_id") or "").strip()
        found = [
            index for index, side in enumerate(sides)
            for row in side.get("players") or []
            if isinstance(row, Mapping) and str(row.get("personId") or "").strip() == player_id
        ]
        if not player_id or len(found) != 1:
            return None
        return _team_pair(sport, sides[found[0]].get("teamTricode"), sides[1 - found[0]].get("teamTricode"))
    if sport == "MLB":
        _node, side = settlement._mlb_player_node(payload, prediction, role)
        if side is None:
            return None
        teams = _mapping(_mapping(payload.get("gameData")).get("teams"))
        other = "home" if side == "away" else "away"
        return _team_pair(
            sport,
            _mapping(teams.get(side)).get("abbreviation"),
            _mapping(teams.get(other)).get("abbreviation"),
        )
    return None


def _official_check(
    prediction: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    outcome: Mapping[str, Any] | None,
    teams: tuple[str, str] | None,
    *,
    http_get: Callable[..., Any],
    now: datetime,
) -> tuple[dict[str, Any], list[str]]:
    key = route_key(prediction.get("sport"), prediction.get("stat_type"))
    sport = key[0]
    settlers = {
        "NFL": (nfl_overlay.NFL_SUPPORTED, nfl_overlay.settle_nfl_scalar),
        "NBA": (nba_overlay.NBA_SUPPORTED, nba_overlay.settle_nba_scalar),
        "MLB": (settlement.MLB_SUPPORTED, settlement.settle_mlb_scalar),
    }
    supported, settle = settlers.get(sport, (frozenset(), None))
    if settle is None or key not in supported:
        return {"status": "UNSUPPORTED"}, ["OFFICIAL_RECHECK_NOT_SUPPORTED"]

    # The NFL adapter shares its season file only when it receives httpx.get itself.
    source_get = http_get if sport == "NFL" else _CapturingGet(http_get)
    try:
        regrade = settle(prediction, snapshot, http_get=source_get, now=now)
        grade = regrade.get("outcome")
        if not isinstance(grade, Mapping):
            detail = {k: regrade[k] for k in ("status", "blocker", "error_type") if regrade.get(k)}
            return detail, ["OFFICIAL_RECHECK_UNRESOLVED"]
        official_teams = _official_teams(
            sport, prediction, snapshot,
            captured=getattr(source_get, "response", None), http_get=http_get, now=now,
        )
    except Exception as exc:  # noqa: BLE001 - a source failure only keeps the hold
        return {"status": "ERROR", "error_type": type(exc).__name__}, ["OFFICIAL_RECHECK_UNRESOLVED"]

    blockers: list[str] = []
    if outcome is not None and (
        _decimal(grade["actual_stat"]) != _decimal(outcome.get("actual_stat"))
        or any(grade[field] != outcome.get(field) for field in ("official_result", "hit", "push", "void"))
    ):
        blockers.append("OFFICIAL_GRADE_MISMATCH")
    if official_teams is None:
        blockers.append("OFFICIAL_TEAM_UNPROVEN")
    elif teams is not None and official_teams != teams:
        blockers.append("OFFICIAL_TEAM_MISMATCH")
    return {
        "status": regrade.get("status"),
        **{field: grade[field] for field in ("official_result", "actual_stat", "hit", "push", "void")},
        "settlement_source": grade["settlement_source"],
        "team": official_teams[0] if official_teams else None,
        "opponent": official_teams[1] if official_teams else None,
        "persisted_by_this_check": False,
    }, blockers


def _anchor_row(
    prediction_id: str,
    prediction: Mapping[str, Any] | None,
    snapshot: Mapping[str, Any] | None,
    outcomes: list[dict[str, Any]],
    *,
    http_get: Callable[..., Any],
    now: datetime,
) -> dict[str, Any]:
    row: dict[str, Any] = {"prediction_id": prediction_id, "status": "HOLD", "can_execute": False}
    if prediction is None:
        return {**row, "blockers": ["PREDICTION_NOT_FOUND"]}

    key = route_key(prediction.get("sport"), prediction.get("stat_type"))
    kind = prediction.get("evidence_source_kind")
    row.update({
        "route": route_token(*key),
        "event_id": prediction.get("event_id"),
        "player": prediction.get("player"),
        "line": prediction.get("line"),
        "direction": prediction.get("direction"),
        "source_snapshot_id": prediction.get("source_snapshot_id"),
        "model_artifact_version": prediction.get("model_artifact_version"),
        "model_artifact_checksum": prediction.get("model_artifact_checksum"),
        "receipt_kind": "IMMUTABLE_FORWARD" if kind == EVIDENCE_SOURCE_KIND else "DIRECT_OR_LEGACY",
    })
    if snapshot is None:
        return {**row, "blockers": ["SNAPSHOT_NOT_FOUND"]}

    start = settlement._aware(snapshot.get("event_start_time"))
    teams = _snapshot_teams(key[0], snapshot)
    outcome = outcomes[0] if len(outcomes) == 1 else None
    blockers = _identity_blockers(prediction, snapshot)
    if prediction.get("model_provider_identity") != settlement.PROVIDER:
        blockers.append("PREDICTION_PROVIDER_UNSUPPORTED")
    if not prediction.get("model_artifact_checksum"):
        blockers.append("ARTIFACT_CHECKSUM_MISSING")
    blockers += _receipt_chronology_blockers(
        prediction, captured=settlement._aware(snapshot.get("captured_at")), start=start, now=now
    )
    created = settlement._aware(prediction.get("created_at"))
    if created is None or start is None or created >= start:
        blockers.append("RECEIPT_NOT_STORED_PREGAME")
    blockers += _stored_team_blockers(key[0], prediction, teams)
    if outcome is None:
        blockers.append("OUTCOME_AMBIGUOUS" if outcomes else "OUTCOME_NOT_PERSISTED")
    else:
        blockers += _outcome_blockers(prediction, outcome, now=now)
    official, official_blockers = _official_check(
        prediction, snapshot, outcome, teams, http_get=http_get, now=now
    )
    blockers += official_blockers
    return {
        **row,
        "status": "HOLD" if blockers else "ANCHORED",
        "blockers": blockers,
        "team": teams[0] if teams else None,
        "opponent": teams[1] if teams else None,
        "team_identity_source": "SNAPSHOT_ROLE_STATUS",
        "stored_outcome": {k: outcome.get(k) for k in _OUTCOME_FIELDS.split(",")[1:]} if outcome else None,
        "official_recheck": official,
    }


def _select(db: Any, table: str, fields: str, column: str, ids: list[str]) -> list[dict[str, Any]]:
    if not ids:
        return []
    return settlement._paginate(
        f"{table}.select_settlement_receipt_anchor",
        lambda: db.table(table).select(fields).in_(column, ids).order(column),
    )


def verify_settlement_receipt_anchors(
    req: SettlementReceiptAnchorRequest,
    *,
    db: Any,
    http_get: Callable[..., Any] = httpx.get,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ids = list(dict.fromkeys(str(value) for value in req.prediction_ids))
    predictions = {
        str(row["prediction_id"]): row
        for row in _select(db, "wow_predictions", _PREDICTION_FIELDS, "prediction_id", ids)
    }
    snapshot_ids = sorted({
        str(row["source_snapshot_id"]) for row in predictions.values() if row.get("source_snapshot_id")
    })
    snapshots = {
        str(row["source_snapshot_id"]): row
        for row in _select(
            db, "wow_prop_evidence_snapshots", _SNAPSHOT_FIELDS, "source_snapshot_id", snapshot_ids
        )
    }
    outcomes: dict[str, list[dict[str, Any]]] = {}
    for row in _select(db, "wow_outcomes", _OUTCOME_FIELDS, "prediction_id", ids):
        outcomes.setdefault(str(row["prediction_id"]), []).append(row)

    results = []
    for prediction_id in ids:
        prediction = predictions.get(prediction_id)
        snapshot_id = str((prediction or {}).get("source_snapshot_id") or "")
        results.append(_anchor_row(
            prediction_id, prediction, snapshots.get(snapshot_id), outcomes.get(prediction_id, []),
            http_get=http_get, now=now,
        ))
    anchored = sum(row["status"] == "ANCHORED" for row in results)
    return {
        "terminal": True,
        "rows_in": len(ids),
        "rows_anchored": anchored,
        "rows_held": len(results) - anchored,
        "results": results,
        "scope": "OFFICIAL_STATISTIC_ONLY",
        "exchange_settlement_verified": False,
        "outcomes_written": 0,
        "calibration_performed": False,
        "certification_performed": False,
        "promotion_performed": False,
        "can_execute": False,
    }


def install_settlement_receipt_anchor_route(
    app: FastAPI, *, auth_dependency: Any, db_client_fn: Callable[[], Any]
) -> None:
    if any(getattr(route, "path", None) == ROUTE_PATH for route in app.router.routes):
        return

    @app.post(
        ROUTE_PATH,
        dependencies=[auth_dependency],
        operation_id="verifyWowV17PropSettlementReceiptAnchors",
    )
    def prop_settlement_receipt_anchors(req: SettlementReceiptAnchorRequest):
        try:
            return verify_settlement_receipt_anchors(req, db=db_client_fn())
        except settlement.SettlementPersistenceError as exc:
            return JSONResponse(status_code=503, content={
                "status": "SETTLEMENT_ANCHOR_READ_FAILED",
                "boundary": exc.boundary,
                "error_type": exc.error_type,
                "error_code": exc.error_code,
                "can_execute": False,
            })


__all__ = [
    "MAX_PREDICTION_IDS",
    "ROUTE_PATH",
    "SettlementReceiptAnchorRequest",
    "install_settlement_receipt_anchor_route",
    "verify_settlement_receipt_anchors",
]
