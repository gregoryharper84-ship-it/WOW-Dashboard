"""Observe-only probe of PropLine's free NBA lineups feed (#1950).

Purpose: record what the live feed returns (auth, shape, per-team
expected/confirmed status and timing before tip) so the confirmed-lineup loader
can be built against real payloads. The probe never feeds lineup evidence, the
rotation gate, a probability or any persisted row. It logs one sanitized
structural summary line: no player names, no API key, no raw body.

Safety properties (review of #3047 at abbbeef7):
- The key is sent only to https://api.prop-line.com; redirects are refused, so
  the key-bearing URL is never replayed to another host.
- One upstream fetch per slate is shared through the existing single-flight TTL
  cache (v17.interactive_runtime_optimizations); a daily-quota floor stops
  fetching when the provider reports few calls left.
- The canonical game must match home/away teams AND the Eastern-time game date.
- Provider-controlled strings are reduced to a safe charset and length.
- Callers run it after hydration evidence is frozen, off the request thread.

Evidence only. can_execute=false unconditionally.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from hashlib import sha256
import json
import logging
import os
import re
from threading import Lock
from time import monotonic
from typing import Any, Callable, Mapping
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

CAN_EXECUTE = False
PROPLINE_HOST = "api.prop-line.com"
NBA_LINEUPS_URL = f"https://{PROPLINE_HOST}/v1/sports/basketball_nba/lineups"
KEY_ENV = "PROPLINE_API_KEY"
TIMEOUT_SECONDS = 5.0
MAX_BYTES = 2_000_000
# One event's odds carry every book's quotes and alternates. Accepted bodies
# reached 1,995,203 bytes (2026-12), so the general limit cut off busy games.
ODDS_MAX_BYTES = 8_000_000
_ODDS_PATH = re.compile(r"/v1/sports/basketball_nba/events/[A-Za-z0-9_-]{1,32}/odds")
LOG_PREFIX = "WOW_NBA_PROPLINE_LINEUP_OBSERVATION"
CACHE_NAMESPACE = "propline_nba_lineups_probe"
DAILY_REMAINING_FLOOR = 200
# Lineups are confirmed within about an hour of tip. For a game further away than
# this, one slate response serves every read for FAR_SLATE_TTL_SECONDS.
FAR_TIP_MINUTES = 180.0
FAR_SLATE_TTL_SECONDS = 2700.0
FEED_WINDOW_DAYS = 1  # today and tomorrow, Eastern dates (observed 12-07: 11-game slate)
_RATE_HEADERS = ("x-daily-limit", "x-daily-used", "x-daily-remaining", "x-daily-reset")
_EASTERN = ZoneInfo("America/New_York")
_SAFE = re.compile(r"[^A-Za-z0-9 _.:+\-/]")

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
_QUOTA_LOCK = Lock()
_QUOTA: dict[str, Any] = {"remaining": None, "observed_at": None}


class ProbeHostError(ValueError):
    """Raised before any request when a URL is not the pinned PropLine HTTPS host."""


class _RefuseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 - urllib API
        return None  # urllib then raises HTTPError(3xx); nothing is sent to newurl


_OPENER = build_opener(_RefuseRedirect)


def _assert_pinned(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != PROPLINE_HOST or parts.port not in (None, 443) or parts.username:
        raise ProbeHostError("PROPLINE_HOST_NOT_PINNED")


def response_byte_limit(url: str) -> int:
    """Return the body limit for one URL; only the event-odds path gets the larger one."""
    return ODDS_MAX_BYTES if _ODDS_PATH.fullmatch(urlsplit(url).path) else MAX_BYTES


def _open_no_redirect(url: str, timeout: float) -> tuple[int, Mapping[str, str], bytes]:
    req = Request(url, headers={"Accept": "application/json", "User-Agent": "WOW-V17-NBA-Lineup-Probe/2.0"})
    try:
        with _OPENER.open(req, timeout=timeout) as response:
            return int(response.status), dict(response.headers.items()), response.read(response_byte_limit(url) + 1)
    except HTTPError as exc:
        return int(exc.code), dict(exc.headers.items()) if exc.headers else {}, b""


def _http_fetch(url: str, timeout: float) -> tuple[int, Mapping[str, str], bytes]:
    _assert_pinned(url)
    return _open_no_redirect(url, timeout)


def _clean(value: Any, limit: int = 64) -> str | None:
    if value is None:
        return None
    return _SAFE.sub("", str(value))[:limit]


def _clean_counts(counts: Mapping[str, int], limit: int = 12) -> dict[str, int]:
    out: dict[str, int] = {}
    for key, value in sorted(counts.items()):
        if len(out) >= limit:
            break
        out[_clean(key, 32) or ""] = int(value)
    return out


def _team_id(value: Any) -> str:
    return str(value or "").removeprefix("espn-")


def _eastern_date(tip: datetime) -> date:
    return tip.astimezone(_EASTERN).date()


def _match_game(games: list[Any], home_id: str, away_id: str, tip: datetime) -> tuple[str, Mapping[str, Any] | None]:
    home_alias = _ESPN_TEAM_ALIASES.get(home_id)
    away_alias = _ESPN_TEAM_ALIASES.get(away_id)
    if home_alias is None or away_alias is None:
        return "TEAM_ALIAS_UNKNOWN", None
    team_matches = []
    for game in games:
        teams = game.get("teams") if isinstance(game, Mapping) else None
        if not isinstance(teams, list) or len(teams) != 2:
            continue
        sides: dict[str, str] = {}
        for team in teams:
            if not isinstance(team, Mapping) or not isinstance(team.get("home"), bool):
                break
            side = "home" if team["home"] else "away"
            if side in sides:
                break
            sides[side] = str(team.get("team_abbr") or "").strip().upper()
        else:
            if sides.get("home") in home_alias and sides.get("away") in away_alias:
                team_matches.append(game)
    if not team_matches:
        return "GAME_NOT_LISTED", None
    want = _eastern_date(tip).isoformat()
    dated = [g for g in team_matches if str(g.get("game_date") or "")[:10] == want]
    if not dated:
        return "GAME_DATE_MISMATCH", None
    if len(dated) > 1:
        return "GAME_NOT_UNIQUE", None
    return "MATCHED", dated[0]


def _team_summary(team: Mapping[str, Any]) -> dict[str, Any]:
    players = team.get("players") if isinstance(team.get("players"), list) else []
    roles: dict[str, int] = {}
    statuses: dict[str, int] = {}
    keys: set[str] = set()
    for p in players:
        if isinstance(p, Mapping):
            roles[str(p.get("role"))] = roles.get(str(p.get("role")), 0) + 1
            statuses[str(p.get("status"))] = statuses.get(str(p.get("status")), 0) + 1
            keys.update(str(k) for k in p.keys())
    return {"home": team.get("home") if isinstance(team.get("home"), bool) else None,
            "team_abbr": _clean(team.get("team_abbr"), 8), "status": _clean(team.get("status"), 24),
            "updated_at": _clean(team.get("updated_at"), 40), "players": len(players),
            "player_roles": _clean_counts(roles), "player_statuses": _clean_counts(statuses),
            "player_keys": sorted({_clean(k, 32) or "" for k in keys})[:20]}


def _home_token(value: Any) -> str:
    if isinstance(value, bool):
        return "bool:" + ("true" if value else "false")
    if value is None:
        return "missing"
    return f"{type(value).__name__}:" + (_clean(value, 12) or "")


def _slate_shape(games: list[Any], limit: int = 12) -> list[dict[str, Any]]:
    """Sanitized shape of every listed game when the canonical game is not matched.

    Team codes, dates and field names are public schedule structure; player names,
    ids and bodies are never included.
    """
    shape = []
    for game in games[:limit]:
        if not isinstance(game, Mapping):
            shape.append({"type": type(game).__name__})
            continue
        teams = game.get("teams") if isinstance(game.get("teams"), list) else []
        shape.append({"game_date": _clean(game.get("game_date"), 24),
                      "game_keys": sorted(_clean(k, 32) or "" for k in game.keys())[:20],
                      "teams": [{"team_abbr": _clean(t.get("team_abbr"), 8), "team": _clean(t.get("team"), 32),
                                 "home": _home_token(t.get("home")),
                                 "team_keys": sorted(_clean(k, 32) or "" for k in t.keys())[:20]}
                                if isinstance(t, Mapping) else {"type": type(t).__name__}
                                for t in teams[:4]]})
    return shape


def _quota_allows() -> bool:
    with _QUOTA_LOCK:
        remaining, observed = _QUOTA["remaining"], _QUOTA["observed_at"]
    if remaining is None or observed != datetime.now(timezone.utc).date():
        return True  # unknown or a new UTC day (PropLine resets at UTC midnight)
    return remaining >= DAILY_REMAINING_FLOOR


def _record_quota(headers: Mapping[str, str]) -> None:
    lower = {str(k).lower(): v for k, v in headers.items()}
    try:
        remaining = int(str(lower.get("x-daily-remaining")))
    except ValueError:
        return
    with _QUOTA_LOCK:
        _QUOTA.update(remaining=remaining, observed_at=datetime.now(timezone.utc).date())


def _fetch_slate(key: str, fetch: Fetch, clock: Callable[[], datetime], *,
                 tip: datetime | None = None) -> dict[str, Any]:
    """One upstream call for the whole slate, shared via the existing single-flight TTL cache.

    A caller that names a far-away ``tip`` may get an older response, with its
    real ``fetched_at``. Callers without ``tip`` always use the short cache.
    """
    from v17.interactive_runtime_optimizations import _cache_get, _cache_put, _positive_cached_call

    if tip is not None and (tip - clock()).total_seconds() / 60.0 > FAR_TIP_MINUTES:
        shared = _cache_get(CACHE_NAMESPACE, "basketball_nba_far")
        if shared is not None:
            return shared

    def usable(v: dict[str, Any]) -> bool:
        return v.get("status") == 200 and 0 < len(v.get("body", b"")) <= MAX_BYTES

    def load() -> dict[str, Any]:
        status, headers, body = fetch(f"{NBA_LINEUPS_URL}?{urlencode({'apiKey': key})}", TIMEOUT_SECONDS)
        _record_quota(headers)
        lower = {str(k).lower(): v for k, v in headers.items()}
        return {"status": int(status), "body": body if isinstance(body, bytes) else b"",
                "rate": {h: _clean(lower[h], 24) for h in _RATE_HEADERS if h in lower},
                "source_http_date": str(lower["date"])[:64] if lower.get("date") else None,  # not logged
                "fetched_at": clock().astimezone(timezone.utc).isoformat()}

    slate = _positive_cached_call(CACHE_NAMESPACE, "basketball_nba", load, usable)
    if usable(slate):
        _cache_put(CACHE_NAMESPACE, "basketball_nba_far", slate, ttl_seconds=FAR_SLATE_TTL_SECONDS)
    return slate


def observe_nba_propline_lineups(
    package: Mapping[str, Any],
    *,
    fetch: Fetch = _http_fetch,
    environ: Mapping[str, str] = os.environ,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Return/log a sanitized structural summary for the package's game. Never raises."""
    out: dict[str, Any] = {"probe": "PROPLINE_NBA_LINEUPS_V2", "observe_only": True, "can_execute": False,
                           "official_event_id": _clean(package.get("official_event_id"), 32)}
    try:
        key = str(environ.get(KEY_ENV) or "").strip()
        if not key:
            out["status"] = "KEY_MISSING"
            return out
        tip = datetime.fromisoformat(str(package["event_start_time_utc"]).replace("Z", "+00:00"))
        if tip.utcoffset() is None:
            out["status"] = "TIP_TIME_NOT_TZ_AWARE"
            return out
        # The feed lists today's and tomorrow's slate (Eastern dates). A later game
        # cannot be listed yet; classify it without spending a call.
        if (_eastern_date(tip) - _eastern_date(clock())).days > FEED_WINDOW_DAYS:
            out["status"] = "OUTSIDE_FEED_WINDOW"
            return out
        if not _quota_allows():
            out["status"] = "QUOTA_FLOOR_REACHED"
            return out
        slate = _fetch_slate(key, fetch, clock, tip=tip)
        fetched_at = datetime.fromisoformat(slate["fetched_at"])
        out.update(http_status=slate["status"], rate=slate["rate"], fetched_at=slate["fetched_at"],
                   minutes_before_tip=round((tip - fetched_at).total_seconds() / 60.0, 1))
        body = slate["body"]
        if slate["status"] != 200 or not 0 < len(body) <= MAX_BYTES:
            out["status"] = f"HTTP_{slate['status']}" if slate["status"] != 200 else "BODY_INVALID"
            try:
                detail = json.loads(body).get("detail") if body else None
                out["error"] = _clean(detail.get("error"), 40) if isinstance(detail, Mapping) else None
            except Exception:
                pass
            return out
        out["sha256"] = sha256(body).hexdigest()
        data = json.loads(body)
        if not isinstance(data, Mapping):
            out["status"] = "PAYLOAD_NOT_OBJECT"
            return out
        out["top_level_keys"] = sorted(_clean(k, 32) or "" for k in data.keys())[:20]
        games = data.get("games") if isinstance(data.get("games"), list) else []
        out["games"] = len(games)
        match, game = _match_game(games, _team_id(package.get("home_team_id")),
                                  _team_id(package.get("away_team_id")), tip)
        out["status"] = match
        if game is None:
            out["slate_shape"] = _slate_shape(games)
        if game is not None:
            out["game"] = {"event_id": _clean(game.get("event_id"), 24), "game_date": _clean(game.get("game_date"), 24),
                           "source_game_id": _clean(game.get("source_game_id"), 24),
                           "game_keys": sorted(_clean(k, 32) or "" for k in game.keys())[:20],
                           "teams": [_team_summary(t) for t in game.get("teams", []) if isinstance(t, Mapping)]}
        return out
    except Exception as exc:  # observe-only: a probe failure never reaches the request
        out["status"] = f"PROBE_ERROR_{type(exc).__name__}"
        return out
    finally:
        (log or _log.warning)(f"{LOG_PREFIX} {json.dumps(out, sort_keys=True, default=str)}")


__all__ = ["CAN_EXECUTE", "KEY_ENV", "LOG_PREFIX", "NBA_LINEUPS_URL", "PROPLINE_HOST",
           "ProbeHostError", "observe_nba_propline_lineups"]
