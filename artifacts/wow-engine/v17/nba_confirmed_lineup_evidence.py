"""Store all ten confirmed NBA starters from the lineup response already fetched (#1988).

The POINTS intake reads the PropLine lineup slate and keeps only the target player's
status. This writes one insert-only row per game and response: CONFIRMED with five home
and five away starters, or HELD with a typed reason. It makes no provider call, changes
no snapshot, score or publication rule, and never raises into the intake.

Reading back fails closed: a second set of starters, or a lineup withdrawn after it was
confirmed, holds the game.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import re
from typing import Any, Iterable, Mapping

from v17.nba_personnel_hydration_loader import _decode_verified_body, _utc, _verify_chronology
from v17.nba_propline_lineup_loader import ROTATION_SOURCE, _confirmed_starters

CAN_EXECUTE = False
TABLE = "wow_v17_nba_confirmed_lineups"
EVIDENCE_VERSION = "NBA_TEN_CONFIRMED_STARTERS_V1"
# Hourly passes read lineups up to 18 hours ahead. An unconfirmed one is only worth a row near tip.
NEAR_TIP = timedelta(minutes=60)
_PERSON = re.compile(r"nba:([0-9]{1,12})")
_REASON = re.compile(r"[A-Z0-9_]{1,64}")
# Keep exact lineup fetch identity; only transient schedule observation metadata
# is immaterial when the canonical event, tip and schedule authority agree.
_SCHEDULE_OBSERVATION_FIELDS = frozenset({"bytes", "http_date", "observed_at", "sha256"})


class LineupHold(ValueError):
    """The ten starters cannot be used; the message is the typed reason."""


def _digest(value: Any) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _five(team: Mapping[str, Any], fetched: datetime) -> list[dict[str, Any]]:
    reason, ids = _confirmed_starters(team, fetched)
    if ids is None:
        raise LineupHold(reason)
    out = []
    for player in team["players"]:
        if str(player.get("role") or "").strip().lower() != "starter":
            continue
        provider = str(player.get("player_id") or "").strip()
        match = _PERSON.fullmatch(provider)
        if match is None:
            raise LineupHold("PLAYER_IDENTITY_UNKNOWN")
        out.append({"nba_person_id": match.group(1), "provider_player_id": provider, "name": player.get("player_name"),
                    "position": player.get("position"), "status": player.get("status"), "since": player.get("since")})
    if len({p["nba_person_id"] for p in out}) != 5:
        raise LineupHold("STARTER_ID_INVALID")
    return sorted(out, key=lambda p: int(p["nba_person_id"]))


def _starters(slate: Mapping[str, Any], game: Mapping[str, Any], digest: str, tip: datetime,
              frozen_at: datetime) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Re-read this game from the verified response bytes, then require five and five."""
    try:
        source = parsedate_to_datetime(str(slate.get("source_http_date") or ""))
    except (TypeError, ValueError):
        raise LineupHold("SOURCE_HTTP_DATE_INVALID") from None
    try:
        _sha, data = _decode_verified_body(slate.get("body"), digest)
        _source, fetched = _verify_chronology(source, slate["fetched_at"], frozen_at, tip)
    except Exception as exc:
        code = str(exc)
        raise LineupHold(code if _REASON.fullmatch(code) else "SOURCE_REPLAY_FAILED") from None
    listed = [g for g in data.get("games") or [] if isinstance(g, Mapping) and g.get("event_id") == game["event_id"]]
    if len(listed) != 1 or listed[0].get("source_game_id") != game["source_game_id"]:
        raise LineupHold("GAME_IDENTITY_INVALID")
    sides = {t.get("home"): t for t in listed[0].get("teams") or [] if isinstance(t, Mapping)}
    if len(listed[0].get("teams") or []) != 2 or set(sides) != {True, False}:
        raise LineupHold("TEAMS_INVALID")
    home, away = _five(sides[True], fetched), _five(sides[False], fetched)
    if {p["nba_person_id"] for p in home} & {p["nba_person_id"] for p in away}:
        raise LineupHold("STARTER_OVERLAP")
    return home, away


def lineup_row(*, slate: Mapping[str, Any], game: Mapping[str, Any], frozen_at: datetime) -> dict[str, Any]:
    """Build the row. ``game`` is the intake's game, already matched to the official schedule."""
    digest, tip = sha256(slate["body"]).hexdigest(), _utc(game["official_start_time_utc"])
    codes = {bool(t["home"]): str(t.get("team_abbr") or "").strip().upper() for t in game["teams"]}
    row = {
        "event_id": f"NBA:{game['source_game_id']}", "propline_event_id": str(game["event_id"]),
        "official_tip": tip.isoformat(), "official_tip_receipt": dict(game["official_schedule_receipt"]),
        "home_team": codes[True], "away_team": codes[False], "source": ROTATION_SOURCE,
        "source_sha256": digest, "source_bytes": len(slate["body"]), "source_http_date": slate.get("source_http_date"),
        "source_fetched_at": _utc(slate["fetched_at"]).isoformat(), "evidence_version": EVIDENCE_VERSION, "can_execute": False,
    }
    try:
        home, away = _starters(slate, game, digest, tip, _utc(frozen_at))
        ids = [[p["nba_person_id"] for p in side] for side in (home, away)]
        row.update(status="CONFIRMED", reason="CONFIRMED", home_starters=home, away_starters=away, starters_sha256=_digest(ids))
    except LineupHold as hold:
        row.update(status="HELD", reason=str(hold), home_starters=[], away_starters=[], starters_sha256=None)
    # Preserve the full schedule receipt in the row, but do not key a lineup
    # observation on a refresh of that same official schedule.
    identity = dict(row)
    identity["official_tip_receipt"] = {
        k: v for k, v in row["official_tip_receipt"].items() if k not in _SCHEDULE_OBSERVATION_FIELDS
    }
    row["observation_sha256"] = _digest(identity)
    row["frozen_at"] = _utc(frozen_at).isoformat()
    return row


def record_lineup(db: Any, *, slate: Mapping[str, Any], game: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """Store one observation and read it back. Returns a short receipt; never raises."""
    try:
        row = lineup_row(slate=slate, game=game, frozen_at=now)
        out = {"event_id": row["event_id"], "lineup": row["reason"]}
        tip = _utc(row["official_tip"])
        if now >= tip:
            return {**out, "stored": "AFTER_TIP_NOT_STORED"}
        if row["status"] == "HELD" and tip - now > NEAR_TIP:
            return {**out, "stored": "NOT_NEAR_TIP"}
        db.table(TABLE).upsert(row, on_conflict="observation_sha256", ignore_duplicates=True).execute()
        back = db.table(TABLE).select("*").eq("observation_sha256", row["observation_sha256"]).limit(1).execute()
        stored = (getattr(back, "data", None) or [{}])[0]
        same = all(stored.get(k) == row[k] for k in ("event_id", "status", "reason", "home_starters", "away_starters",
                                                     "starters_sha256", "source_sha256"))
        return {**out, "stored": "READBACK_VERIFIED" if same else "READBACK_MISMATCH", "observation": row["observation_sha256"][:12]}
    except Exception as exc:  # evidence only: the offer capture continues unchanged
        return {"event_id": f"NBA:{game.get('source_game_id')}", "stored": f"FAILED_{type(exc).__name__}"[:64]}


def confirmed_ten(rows: Iterable[Mapping[str, Any]], snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """The ten starters usable with one stored offer snapshot, or a typed ``LineupHold``.

    ``rows`` must be every stored row of the game.
    """
    tip = _utc(snapshot["event_start_time"])
    seen = sorted((r for r in rows if r.get("event_id") == snapshot.get("event_id")), key=lambda r: _utc(r["received_at"]))
    confirmed = [r for r in seen if r.get("status") == "CONFIRMED"]
    if not confirmed:
        raise LineupHold("NO_CONFIRMED_TEN")
    if any(_utc(r["official_tip"]) != tip for r in seen):
        raise LineupHold("OFFICIAL_TIP_CHANGED")
    if any(_utc(r["received_at"]) >= tip for r in seen):
        raise LineupHold("EVIDENCE_AFTER_TIP")
    for r in confirmed:
        ids = [[p.get("nba_person_id") for p in r[side]] for side in ("home_starters", "away_starters")]
        if [len(set(side)) for side in ids] != [5, 5] or set(ids[0]) & set(ids[1]) or _digest(ids) != r.get("starters_sha256"):
            raise LineupHold("STORED_TEN_INVALID")
    if len({r["starters_sha256"] for r in confirmed}) != 1:
        raise LineupHold("STARTERS_CHANGED_AFTER_CONFIRMATION")
    if any(r.get("status") != "CONFIRMED" for r in seen[seen.index(confirmed[0]):]):
        raise LineupHold("LINEUP_HELD_AFTER_CONFIRMATION")
    role = snapshot.get("role_status") or {}
    side = {confirmed[-1]["home_team"]: "home_starters", confirmed[-1]["away_team"]: "away_starters"}.get(role.get("team"))
    if side is None or str(role.get("player_id")) not in {p["nba_person_id"] for p in confirmed[-1][side]}:
        raise LineupHold("OFFER_PLAYER_NOT_IN_TEN")
    response = ((role.get("availability") or {}).get("lineup_response") or {}).get("sha256")
    return {"home": [p["nba_person_id"] for p in confirmed[-1]["home_starters"]],
            "away": [p["nba_person_id"] for p in confirmed[-1]["away_starters"]],
            "confirmed_at": _utc(confirmed[0]["received_at"]).isoformat(), "last_seen_at": _utc(confirmed[-1]["received_at"]).isoformat(),
            "same_response_as_offer": any(r["source_sha256"] == response for r in confirmed), "can_execute": False}


__all__ = ["CAN_EXECUTE", "EVIDENCE_VERSION", "LineupHold", "TABLE", "confirmed_ten", "lineup_row", "record_lineup"]
