"""Read-only list of NBA props worth researching, kept apart from V17 picks (#1988).

``GET /v17/research/nba-prop-candidates`` reads stored pregame snapshots and says how
complete each one's evidence is. A research candidate is not a PICK, NO_PICK or HELD row:
the response carries no terminal label, probability, side, price or ranking, and says so.
It writes nothing, calls no provider or scorer, and cannot lift the NBA scoring hold.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from fastapi import HTTPException

from v17.nba_scalar_candidate_bridge import SCORING_HOLD_CODE
from v17.player_availability_gate import (
    AVAILABILITY_AVAILABLE, AVAILABILITY_UNAVAILABLE, evaluate_player_availability,
)

PATH = "/v17/research/nba-prop-candidates"
CONTRACT = "NBA_RESEARCH_CANDIDATES_V1"
TABLE = "wow_prop_evidence_snapshots"
MAX_ROWS = 200
FIELDS = ("source_snapshot_id,captured_at,event_id,event_start_time,sport,player,stat_type,line,"
          "game_log,role_status,hydration_status,blockers,evidence_version")
SOURCES = {
    "PROPLINE_NBA_POINTS_OFFER_INTAKE_V1": "PROPLINE",
    "PROPLINE_NBA_PRA_OFFER_INTAKE_V1": "PROPLINE",
    "NBA_PROP_AUTO_HYDRATION_V1": "NBA_OFFICIAL",
}
COMPLETE = "RESEARCH_EVIDENCE_COMPLETE"
WAITING = "RESEARCH_WAITING_FOR_LINEUP"
INCOMPLETE = "RESEARCH_EVIDENCE_INCOMPLETE"
EXCLUDED = "RESEARCH_EXCLUDED"
SUPERSEDED = "RESEARCH_SUPERSEDED"
STATUSES = (COMPLETE, WAITING, INCOMPLETE, EXCLUDED, SUPERSEDED)
_AWAITING = "PLAYER_AVAILABILITY_RECHECK_REQUIRED"


def _utc(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.utcoffset() is not None else None


def _classify(row: Mapping[str, Any], now: datetime) -> tuple[str, list[str]]:
    role = row.get("role_status") if isinstance(row.get("role_status"), Mapping) else {}
    tip, captured = _utc(row.get("event_start_time")), _utc(row.get("captured_at"))
    if tip is None or captured is None or tip <= now or captured >= tip or captured > now:
        return EXCLUDED, ["NOT_VERIFIED_PREGAME"]
    if row.get("evidence_version") not in SOURCES:
        return EXCLUDED, ["SOURCE_NOT_RECOGNISED"]
    if not role.get("official_game_id") or row.get("event_id") != f"NBA:{role['official_game_id']}":
        return EXCLUDED, ["EVENT_IDENTITY_NOT_VERIFIED"]
    availability = evaluate_player_availability(role)
    if availability.status == AVAILABILITY_UNAVAILABLE:
        return EXCLUDED, ["PLAYER_RULED_OUT"]
    blockers = [str(b) for b in row.get("blockers") or []]
    missing = [b for b in blockers if b != _AWAITING]
    if row.get("hydration_status") != "PASS":
        missing.append("HYDRATION_INCOMPLETE")
    if not isinstance(row.get("game_log"), list) or len(row["game_log"]) < 10:
        missing.append("L10_GAME_LOG_INCOMPLETE")
    if missing:
        return INCOMPLETE, missing
    if _AWAITING in blockers or availability.requires_revalidation:
        return WAITING, ["STARTER_NOT_CONFIRMED"]
    if availability.status != AVAILABILITY_AVAILABLE:
        return INCOMPLETE, ["PLAYER_AVAILABILITY_UNVERIFIED"]
    return COMPLETE, []


def build_research_candidates(rows: list[Mapping[str, Any]], *, now: datetime, truncated: bool = False) -> dict[str, Any]:
    """Classify stored snapshots. The newest per game, player and stat counts; older ones are superseded."""
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    newest_first = sorted(
        rows, key=lambda r: (_utc(r.get("captured_at")) or oldest, str(r.get("source_snapshot_id"))), reverse=True)
    counts = dict.fromkeys(STATUSES, 0)
    seen: set[tuple[Any, ...]] = set()
    candidates: list[dict[str, Any]] = []
    for row in newest_first:
        key = (row.get("event_id"), row.get("player"), row.get("stat_type"))
        if key in seen:
            counts[SUPERSEDED] += 1
            continue
        seen.add(key)
        status, reasons = _classify(row, now)
        counts[status] += 1
        role = row.get("role_status") if isinstance(row.get("role_status"), Mapping) else {}
        captured = _utc(row.get("captured_at"))
        candidates.append({
            "research_status": status, "reasons": reasons,
            "event_id": row.get("event_id"), "event_start_time": row.get("event_start_time"),
            "player": row.get("player"), "team": role.get("team"), "opponent": role.get("opponent"),
            "stat_type": row.get("stat_type"), "line": row.get("line"),
            "source": SOURCES.get(str(row.get("evidence_version"))),
            "source_snapshot_id": row.get("source_snapshot_id"), "captured_at": row.get("captured_at"),
            "evidence_age_minutes": round((now - captured).total_seconds() / 60, 1) if captured else None,
        })
    # Tip time then name: an order that cannot be read as a preference.
    candidates.sort(key=lambda c: (str(c["event_start_time"]), str(c["player"]), str(c["stat_type"])))
    return {
        "contract": CONTRACT, "surface": "RESEARCH_ONLY", "sport": "NBA", "generated_at": now.isoformat(),
        "is_v17_terminal": False, "pick_eligible": False, "probability_publishable": False,
        "rank_eligible": False, "ordering": "TIP_TIME_THEN_PLAYER_NOT_A_RANKING",
        "scoring_status": "HELD", "scoring_hold_code": SCORING_HOLD_CODE,
        "notice": ("Research candidates only. Not a V17 PICK, NO_PICK or HELD result, and not a recommendation. "
                   "Complete evidence says nothing about which side is likely."),
        "candidates": candidates,
        "reconciliation": {"rows_in": len(rows), "by_status": counts, "reconciled": sum(counts.values()) == len(rows),
                           "truncated": truncated, "row_limit": MAX_ROWS},
        "can_execute": False,
    }


def read_research_candidates(db: Any, *, now: datetime) -> dict[str, Any]:
    result = (db.table(TABLE).select(FIELDS).eq("sport", "NBA").gt("event_start_time", now.isoformat())
              .order("captured_at", desc=True).limit(MAX_ROWS + 1).execute())
    rows = getattr(result, "data", None)
    if not isinstance(rows, list):
        raise ValueError("SNAPSHOT_READ_INVALID")
    return build_research_candidates(rows[:MAX_ROWS], now=now, truncated=len(rows) > MAX_ROWS)


def install_nba_research_candidate_route(app: Any, *, db_client_fn: Any, auth_dependency: Any) -> None:
    if any(getattr(route, "path", None) == PATH for route in app.router.routes):
        return

    @app.get(PATH, dependencies=[auth_dependency])
    def get_v17_nba_research_candidates() -> dict[str, Any]:
        try:
            return read_research_candidates(db_client_fn(), now=datetime.now(timezone.utc))
        except Exception as exc:
            raise HTTPException(status_code=503, detail={
                "code": "RESEARCH_EVIDENCE_READ_UNAVAILABLE", "error_type": type(exc).__name__,
                "surface": "RESEARCH_ONLY", "can_execute": False}) from exc


__all__ = ["PATH", "build_research_candidates", "install_nba_research_candidate_route", "read_research_candidates"]
