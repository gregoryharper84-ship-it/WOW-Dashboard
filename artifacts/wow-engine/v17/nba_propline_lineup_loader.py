"""Server-owned PropLine NBA confirmed-starter capture + replay (#1950).

Supplies the existing NBA rotation gate with the evidence it already asks for:
``expected_starters_rotation == "CONFIRMED"`` only when a raw PropLine lineups
capture verifies and BOTH teams of the canonical game carry an explicitly
confirmed lineup of exactly 5 distinct starters. Expected/projected lineups
never confirm. The gate, model, calibration and publication are unchanged.

Contract (same as the ESPN personnel loader):
- raw bytes + sha256 + provider HTTP ``Date`` + host capture clock, captured
  pregame and before the feature freeze;
- replay re-verifies the digest, strict JSON, chronology and clock skew;
- canonical game identity = home/away teams AND Eastern-time game date
  (``v17.nba_propline_lineup_probe._match_game``);
- any doubt returns ``UNAVAILABLE`` with a typed reason; nothing raises into
  the request path.

The upstream call is shared with the observe-only probe through the existing
single-flight TTL cache, so the loader adds no quota. The key is sent only to
the pinned PropLine host and is never recorded. Evidence only; can_execute=false.
"""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import os
from typing import Any, Callable, Mapping

from v17 import nba_propline_lineup_probe as _probe
from v17.nba_personnel_hydration_loader import (
    MAX_CLOCK_SKEW_SECONDS,
    _CONFIRMED_STATUS_VALUES,
    _decode_verified_body,
    _utc,
    _verify_chronology,
)

CAN_EXECUTE = False
ROTATION_SOURCE = "PROPLINE_NBA_LINEUPS_V1"


def _unavailable(reason: str, **receipt: Any) -> dict[str, Any]:
    return {"expected_starters_rotation": "UNAVAILABLE",
            "rotation_receipt": {"source": ROTATION_SOURCE, "status": reason, **receipt}}


def load_propline_lineups_capture(
    package: Mapping[str, Any],
    *,
    fetch: _probe.Fetch = _probe._http_fetch,
    environ: Mapping[str, str] = os.environ,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> dict[str, Any] | None:
    """Capture the raw PropLine NBA lineups slate pregame. Returns None on any gap."""
    try:
        key = str(environ.get(_probe.KEY_ENV) or "").strip()
        if not key or not _probe._quota_allows():
            return None
        tip = _utc(package["event_start_time_utc"])
        current = _utc(clock())
        if tip <= current or (_probe._eastern_date(tip) - _probe._eastern_date(current)).days > _probe.FEED_WINDOW_DAYS:
            return None
        slate = _probe._fetch_slate(key, fetch, clock, tip=tip)
        body = slate.get("body")
        if slate.get("status") != 200 or not isinstance(body, bytes) or not 0 < len(body) <= _probe.MAX_BYTES:
            return None
        date_header = slate.get("source_http_date")
        source = parsedate_to_datetime(str(date_header)) if date_header else None
        if source is None or source.utcoffset() is None:
            return None
        capture = _utc(slate["fetched_at"])
        if capture >= tip:
            return None
        return {"body": body, "sha256": sha256(body).hexdigest(),
                "source_http_date": source.astimezone(timezone.utc).isoformat(),
                "capture_time": capture.isoformat(), "can_execute": False}
    except Exception:
        return None


def _status_confirmed(value: Any) -> bool:
    return isinstance(value, str) and value.strip().upper() in _CONFIRMED_STATUS_VALUES


def _confirmed_starters(team: Mapping[str, Any], capture: datetime) -> tuple[str, set[str] | None]:
    if not _status_confirmed(team.get("status")):
        return "TEAM_LINEUP_NOT_CONFIRMED", None
    updated = team.get("updated_at")
    if updated is not None:
        try:
            if (_utc(updated) - capture).total_seconds() > MAX_CLOCK_SKEW_SECONDS:
                return "LINEUP_UPDATED_AFTER_CAPTURE", None
        except (TypeError, ValueError):
            return "LINEUP_UPDATED_AT_INVALID", None
    players = team.get("players")
    if not isinstance(players, list):
        return "STARTER_COUNT_INVALID", None
    starters: set[str] = set()
    for player in players:
        if not isinstance(player, Mapping):
            return "PLAYER_ENTRY_INVALID", None
        if str(player.get("role") or "").strip().lower() != "starter":
            continue
        if not _status_confirmed(player.get("status")):
            return "STARTER_NOT_CONFIRMED", None
        pid = str(player.get("player_id") or "").strip()
        if not pid or pid in starters:
            return "STARTER_ID_INVALID", None
        starters.add(pid)
    if len(starters) != 5:
        return "STARTER_COUNT_INVALID", None
    return "CONFIRMED", starters


def replay_propline_rotation(
    body: Any,
    *,
    expected_sha256: Any,
    package: Mapping[str, Any],
    source_http_date: Any,
    capture_time: Any,
    freeze_time: Any,
) -> dict[str, Any]:
    """Verify a PropLine capture and derive the rotation state. Never raises."""
    try:
        tip = _utc(package["event_start_time_utc"])
        digest, data = _decode_verified_body(body, expected_sha256)
        _source, capture = _verify_chronology(source_http_date, capture_time, _utc(freeze_time), tip)
    except Exception as exc:
        return _unavailable(str(exc) if isinstance(exc, ValueError) and str(exc).startswith("NBA_")
                            else "CAPTURE_REPLAY_FAILED")
    receipt = {"sha256": digest, "captured_at": capture.isoformat()}
    games = data.get("games")
    if not isinstance(games, list):
        return _unavailable("PAYLOAD_INVALID", **receipt)
    match, game = _probe._match_game(games, _probe._team_id(package.get("home_team_id")),
                                     _probe._team_id(package.get("away_team_id")), tip)
    if game is None:
        return _unavailable(match, **receipt)
    sets: list[set[str]] = []
    for team in game.get("teams", []):
        reason, starters = _confirmed_starters(team, capture)
        if starters is None:
            return _unavailable(reason, **receipt)
        sets.append(starters)
    if len(sets) != 2 or sets[0] & sets[1]:
        return _unavailable("STARTER_OVERLAP", **receipt)
    return {"expected_starters_rotation": "CONFIRMED",
            "latest_material_update_timestamp": capture.isoformat(),
            "rotation_receipt": {"source": ROTATION_SOURCE, "status": "CONFIRMED", **receipt}}


__all__ = ["CAN_EXECUTE", "ROTATION_SOURCE", "load_propline_lineups_capture", "replay_propline_rotation"]
