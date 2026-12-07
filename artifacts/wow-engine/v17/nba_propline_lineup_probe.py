"""Observe-only probe of PropLine's free NBA lineups feed (#1950).

Purpose: record what the live feed actually returns (auth, shape, per-team
expected/confirmed status and timing before tip) so the confirmed-lineup loader
can be built against real payloads. The probe never feeds lineup evidence, the
rotation gate, a probability, or any persisted row. It logs one structural
summary line per NBA hydration: no player names, no API key, no raw body.

Endpoint (prop-line.com/docs): GET /v1/sports/basketball_nba/lineups, free tier.
The key is read from PROPLINE_API_KEY and is never logged or returned.

Evidence only. can_execute=false unconditionally.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import os
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

CAN_EXECUTE = False
PROPLINE_BASE = os.environ.get("WOW_PROPLINE_BASE_URL", "https://api.prop-line.com/v1").rstrip("/")
NBA_LINEUPS_URL = f"{PROPLINE_BASE}/sports/basketball_nba/lineups"
KEY_ENV = "PROPLINE_API_KEY"
TIMEOUT_SECONDS = 5.0
MAX_BYTES = 2_000_000
LOG_PREFIX = "WOW_NBA_PROPLINE_LINEUP_OBSERVATION"
_RATE_HEADERS = ("x-daily-limit", "x-daily-used", "x-daily-remaining", "x-daily-reset")

# ESPN team id -> abbreviations seen in ESPN data plus NBA tricodes.
_ESPN_TEAM_ALIASES: dict[str, frozenset[str]] = {
    "1": frozenset({"ATL"}), "2": frozenset({"BOS"}), "3": frozenset({"NO", "NOP"}),
    "4": frozenset({"CHI"}), "5": frozenset({"CLE"}), "6": frozenset({"DAL"}),
    "7": frozenset({"DEN"}), "8": frozenset({"DET"}), "9": frozenset({"GS", "GSW"}),
    "10": frozenset({"HOU"}), "11": frozenset({"IND"}), "12": frozenset({"LAC"}),
    "13": frozenset({"LAL"}), "14": frozenset({"MIA"}), "15": frozenset({"MIL"}),
    "16": frozenset({"MIN"}), "17": frozenset({"BKN"}), "18": frozenset({"NY", "NYK"}),
    "19": frozenset({"ORL"}), "20": frozenset({"PHI"}), "21": frozenset({"PHX"}),
    "22": frozenset({"POR"}), "23": frozenset({"SAC"}), "24": frozenset({"SA", "SAS"}),
    "25": frozenset({"OKC"}), "26": frozenset({"UTAH", "UTA"}), "27": frozenset({"WSH", "WAS"}),
    "28": frozenset({"TOR"}), "29": frozenset({"MEM"}), "30": frozenset({"CHA"}),
}

Fetch = Callable[[str, float], tuple[int, Mapping[str, str], bytes]]
_log = logging.getLogger("wow.v17.nba_propline_lineup_probe")


def _http_fetch(url: str, timeout: float) -> tuple[int, Mapping[str, str], bytes]:
    req = Request(url, headers={"Accept": "application/json", "User-Agent": "WOW-V17-NBA-Lineup-Probe/1.0"})
    try:
        with urlopen(req, timeout=timeout) as response:
            return int(response.status), dict(response.headers.items()), response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        return int(exc.code), dict(exc.headers.items()) if exc.headers else {}, b""


def _team_id(value: Any) -> str:
    return str(value or "").removeprefix("espn-")


def _match_game(games: list[Any], home_id: str, away_id: str) -> tuple[str, Mapping[str, Any] | None]:
    home_alias = _ESPN_TEAM_ALIASES.get(home_id)
    away_alias = _ESPN_TEAM_ALIASES.get(away_id)
    if home_alias is None or away_alias is None:
        return "TEAM_ALIAS_UNKNOWN", None
    found = []
    for game in games:
        teams = game.get("teams") if isinstance(game, Mapping) else None
        if not isinstance(teams, list):
            continue
        roles = {}
        for team in teams:
            if not isinstance(team, Mapping):
                continue
            abbr = str(team.get("team_abbr") or "").strip().upper()
            side = "home" if team.get("home") is True else "away" if team.get("home") is False else None
            if side:
                roles.setdefault(side, set()).add(abbr)
        if roles.get("home", set()) & home_alias and roles.get("away", set()) & away_alias:
            found.append(game)
    if not found:
        return "GAME_NOT_LISTED", None
    if len(found) > 1:
        return "GAME_NOT_UNIQUE", None
    return "MATCHED", found[0]


def _team_summary(team: Mapping[str, Any]) -> dict[str, Any]:
    players = team.get("players") if isinstance(team.get("players"), list) else []
    roles: dict[str, int] = {}
    statuses: dict[str, int] = {}
    for p in players:
        if isinstance(p, Mapping):
            roles[str(p.get("role"))] = roles.get(str(p.get("role")), 0) + 1
            statuses[str(p.get("status"))] = statuses.get(str(p.get("status")), 0) + 1
    return {"home": team.get("home"), "team_abbr": team.get("team_abbr"), "status": team.get("status"),
            "updated_at": team.get("updated_at"), "players": len(players),
            "player_roles": roles, "player_statuses": statuses,
            "player_keys": sorted({k for p in players if isinstance(p, Mapping) for k in p.keys()})}


def observe_nba_propline_lineups(
    package: Mapping[str, Any],
    *,
    fetch: Fetch = _http_fetch,
    environ: Mapping[str, str] = os.environ,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Fetch the feed once and return/log a structural summary. Never raises."""
    out: dict[str, Any] = {"probe": "PROPLINE_NBA_LINEUPS_V1", "observe_only": True, "can_execute": False,
                           "official_event_id": str(package.get("official_event_id") or "")}
    try:
        key = str(environ.get(KEY_ENV) or "").strip()
        if not key:
            out["status"] = "KEY_MISSING"
            return out
        tip = datetime.fromisoformat(str(package["event_start_time_utc"]).replace("Z", "+00:00"))
        status, headers, body = fetch(f"{NBA_LINEUPS_URL}?{urlencode({'apiKey': key})}", TIMEOUT_SECONDS)
        now = clock()
        out["http_status"] = status
        out["minutes_before_tip"] = round((tip - now).total_seconds() / 60.0, 1)
        lower = {str(k).lower(): v for k, v in headers.items()}
        out["rate"] = {h: lower[h] for h in _RATE_HEADERS if h in lower}
        if status != 200 or not isinstance(body, bytes) or not 0 < len(body) <= MAX_BYTES:
            out["status"] = f"HTTP_{status}" if status != 200 else "BODY_INVALID"
            if body:
                try:
                    detail = json.loads(body).get("detail")
                    out["error"] = detail.get("error") if isinstance(detail, Mapping) else None
                except Exception:
                    pass
            return out
        out["sha256"] = sha256(body).hexdigest()
        data = json.loads(body)
        if not isinstance(data, Mapping):
            out["status"] = "PAYLOAD_NOT_OBJECT"
            return out
        out["top_level_keys"] = sorted(data.keys())
        games = data.get("games") if isinstance(data.get("games"), list) else []
        out["games"] = len(games)
        match, game = _match_game(games, _team_id(package.get("home_team_id")), _team_id(package.get("away_team_id")))
        out["status"] = match
        if game is not None:
            out["game"] = {"event_id": game.get("event_id"), "game_date": game.get("game_date"),
                           "source_game_id": game.get("source_game_id"),
                           "game_keys": sorted(game.keys()),
                           "teams": [_team_summary(t) for t in game.get("teams", []) if isinstance(t, Mapping)]}
        return out
    except Exception as exc:  # observe-only: a probe failure never reaches the request
        out["status"] = f"PROBE_ERROR_{type(exc).__name__}"
        return out
    finally:
        line = f"{LOG_PREFIX} {json.dumps(out, sort_keys=True, default=str)}"
        (log or _log.warning)(line)


__all__ = ["CAN_EXECUTE", "KEY_ENV", "LOG_PREFIX", "NBA_LINEUPS_URL", "observe_nba_propline_lineups"]
