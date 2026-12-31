"""Governed official-source pregame auto-hydration for the 7 fitted NBA prop routes.

Uses only already-governed official NBA data surfaces:
- NBA CDN scheduleLeagueV2.json (official schedule & game start UTC)
- NBA CDN liveData boxscore_{gameId}.json (official pregame roster & ACTIVE status)
- NBA Stats playergamelog (official prior-game PTS/REB/AST/MIN)

Supports ONLY the 7 exact scalar/composite routes backed by fitted NBA candidates:
POINTS, REBOUNDS, ASSISTS, PRA, POINTS_REBOUNDS, POINTS_ASSISTS, REBOUNDS_ASSISTS.
THREE_POINTERS_MADE, FANTASY_SCORE, and all other NBA routes remain unsupported
and fail closed with PROP_AUTO_HYDRATION_UNSUPPORTED_ROUTE.

No probability, calibration, certification, publication, ranking, pricing, or
execution authority exists here. can_execute=false unconditionally.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
import re
import unicodedata
from typing import Any, Callable, Mapping, Optional
from zoneinfo import ZoneInfo

import httpx

from v17 import nba_official_source_rights as _source_rights
from v17.nba_scalar_fitted_candidate import (
    COMPONENTS_BY_STAT,
    NBAScalarCandidateError,
    canonical_stat as _canonical_nba_scalar_stat,
)

CAN_EXECUTE = False
PROVIDER_ID = "NBA_OFFICIAL_CDN_STATS_PREGAME_V1"
EVIDENCE_VERSION = "NBA_PROP_AUTO_HYDRATION_V1"
FEATURE_SCHEMA_VERSION = "PROP_FEATURES_V1"
MIN_PRIOR_GAMES = 10
MAX_EVENT_START_DELTA_SECONDS = 900.0
BOXSCORE_EXPECTED_MINUTES = 30
NBA_OFFICIAL_SOURCE_RIGHTS_MISSING = "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"
PREGAME_SCHEDULE = "PREGAME_SCHEDULE"
PREGAME_BOXSCORE = "PREGAME_BOXSCORE"
PREGAME_GAMELOG = "PREGAME_GAMELOG"
PREGAME_SOURCE_PURPOSES = (PREGAME_SCHEDULE, PREGAME_BOXSCORE, PREGAME_GAMELOG)

NBA_SCHEDULE_URL = "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json"
NBA_BOXSCORE_URL_TEMPLATE = "https://cdn.nba.com/static/json/liveData/boxscore/boxscore_{game_id}.json"
NBA_PLAYER_GAMELOG_URL = "https://stats.nba.com/stats/playergamelog"
ET = ZoneInfo("America/New_York")

CDN_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; WOW-V17-ReadOnly-Evidence/1.0)",
    "Accept": "application/json, text/plain, */*",
    # Mirror the official NBA web request context. The fixed CDN URL rejects
    # requests that omit these public Origin/Referer headers with HTTP 403.
    "Referer": "https://www.nba.com/",
    "Origin": "https://www.nba.com",
}
STATS_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; WOW-V17-ReadOnly-Evidence/1.0)",
    "Referer": "https://www.nba.com/",
    "Origin": "https://www.nba.com",
    "Accept": "application/json, text/plain, */*",
    "x-nba-stats-origin": "stats",
    "x-nba-stats-token": "true",
}

COMPONENT_COLUMNS: dict[str, tuple[str, ...]] = {
    "POINTS": ("PTS",),
    "REBOUNDS": ("REB",),
    "ASSISTS": ("AST",),
    "PRA": ("PTS", "REB", "AST"),
    "POINTS_REBOUNDS": ("PTS", "REB"),
    "POINTS_ASSISTS": ("PTS", "AST"),
    "REBOUNDS_ASSISTS": ("REB", "AST"),
}
SUPPORTED_STATS = frozenset(COMPONENT_COLUMNS)
assert SUPPORTED_STATS == frozenset(COMPONENTS_BY_STAT)

INACTIVE_STATUSES = frozenset(
    {
        "INACTIVE",
        "OUT",
        "DNP",
        "DID_NOT_PLAY",
        "SUSPENDED",
        "NOT_WITH_TEAM",
    }
)


class NBAPropHydrationError(RuntimeError):
    """Typed fail-closed hydration error for NBA pregame player props."""

    def __init__(self, code: str, message: str, *, detail: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code
        self.detail = dict(detail or {})


def _name_key(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^A-Za-z0-9]+", " ", text).strip().casefold()
    return " ".join(text.split())


def _aware(value: Any, *, field: str = "event_start_time") -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise NBAPropHydrationError(
            "PROP_EVENT_START_TIME_INVALID",
            f"{field} must be an ISO-8601 timestamp with timezone offset",
            detail={"field": field},
        )
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise NBAPropHydrationError(
            "PROP_EVENT_START_TIME_INVALID",
            f"{field} is not a valid ISO-8601 timestamp",
            detail={"field": field, "value": value},
        ) from exc
    if parsed.utcoffset() is None:
        raise NBAPropHydrationError(
            "PROP_EVENT_START_TIME_INVALID",
            f"{field} must include an explicit timezone offset",
            detail={"field": field, "value": value},
        )
    return parsed.astimezone(timezone.utc)


def canonical_nba_prop_stat(stat_type: Optional[str]) -> str:
    try:
        stat = _canonical_nba_scalar_stat(str(stat_type or ""))
    except NBAScalarCandidateError as exc:
        raise NBAPropHydrationError(
            "PROP_AUTO_HYDRATION_UNSUPPORTED_ROUTE",
            "NBA automatic evidence hydration is not registered for this stat route",
            detail={"sport": "NBA", "stat_type": str(stat_type or "").strip().upper()},
        ) from exc
    if stat not in SUPPORTED_STATS:
        raise NBAPropHydrationError(
            "PROP_AUTO_HYDRATION_UNSUPPORTED_ROUTE",
            "NBA automatic evidence hydration is not registered for this stat route",
            detail={"sport": "NBA", "stat_type": stat},
        )
    return stat


def is_supported_nba_prop_stat(stat_type: Optional[str]) -> bool:
    if not str(stat_type or "").strip():
        return False
    try:
        canonical_nba_prop_stat(stat_type)
        return True
    except NBAPropHydrationError:
        return False


def nba_season_label(event_start: datetime) -> str:
    local = event_start.astimezone(ET)
    start_year = local.year if local.month >= 7 else local.year - 1
    end_year = (start_year + 1) % 100
    return f"{start_year}-{end_year:02d}"


def nba_prop_pregame_sources_ready() -> bool:
    """Whether the fixed NBA pregame adapter is enabled; reachability is tested per request."""
    return True


def require_nba_prop_pregame_source_rights() -> None:
    """Deprecated compatibility shim: source entitlements are not an acquisition gate."""
    return None


@dataclass(frozen=True)
class NBAPregameSourceTrace:
    """In-process trace of the three selected, phase-validated provider requests."""

    schedule_url: str
    boxscore_url: str
    gamelog_url: str
    event_start: datetime

    def scoped_urls(self) -> tuple[tuple[str, str], ...]:
        return (
            (PREGAME_SCHEDULE, self.schedule_url),
            (PREGAME_BOXSCORE, self.boxscore_url),
            (PREGAME_GAMELOG, self.gamelog_url),
        )


def validate_nba_pregame_snapshot_trace(traces: list[NBAPregameSourceTrace]) -> None:
    """Validate the server-observed source trace and pregame phase, not a permit registry."""
    if len(traces) != 1 or not isinstance(traces[0], NBAPregameSourceTrace):
        raise NBAPropHydrationError(
            "NBA_PREGAME_SOURCE_TRACE_MISSING", "server NBA pregame source trace is missing",
        )
    trace = traces[0]
    if trace.event_start <= datetime.now(timezone.utc):
        raise NBAPropHydrationError("EVENT_ALREADY_STARTED", "NBA snapshot is no longer pregame")
    for purpose, url in trace.scoped_urls():
        if _source_rights._valid_url_for_purpose(purpose, url) is not True:
            raise NBAPropHydrationError(
                "NBA_PREGAME_SOURCE_TRACE_INVALID",
                "NBA pregame snapshot source URL is outside the fixed source adapter",
                detail={"purpose": purpose},
            )


def require_nba_pregame_snapshot_rights(traces: list[NBAPregameSourceTrace]) -> None:
    """Deprecated compatibility alias for source-trace validation."""
    validate_nba_pregame_snapshot_trace(traces)


def _wire_url(url: str, params: Optional[Mapping[str, Any]] = None) -> str:
    return str(httpx.URL(url, params=params))


def _http_failure_kind(status_code: int) -> str:
    if status_code in (403, 429):
        return f"HTTP_{status_code}"
    return "HTTP_5XX" if 500 <= status_code <= 599 else "HTTP_OTHER"


def _request_json(
    url: str,
    *,
    purpose: str,
    http_get: Callable[..., Any],
    headers: Mapping[str, str],
    params: Optional[Mapping[str, Any]] = None,
    error_code: str = "NBA_SOURCE_UNAVAILABLE",
) -> Mapping[str, Any]:
    try:
        kwargs: dict[str, Any] = {
            "headers": dict(headers), "timeout": 12.0, "follow_redirects": False,
        }
        if params:
            kwargs["params"] = dict(params)
        # Restrict requests to the fixed source hosts, paths and query schema.
        # No separate source-rights permit registry is required for acquisition.
        request_url = _wire_url(url, kwargs.get("params"))
        if _source_rights._valid_url_for_purpose(purpose, request_url) is not True:
            raise NBAPropHydrationError(
                "NBA_SOURCE_URL_NOT_ALLOWED",
                "NBA pregame source URL is outside the fixed source adapter",
                detail={"purpose": purpose},
            )
        response = http_get(url, **kwargs)
        status_code = int(getattr(response, "status_code", 200))
        if status_code != 200:
            raise NBAPropHydrationError(
                error_code,
                f"official NBA source returned HTTP {status_code}",
                detail={"url": url, "status_code": status_code, "failure_kind": _http_failure_kind(status_code)},
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise NBAPropHydrationError(
                error_code,
                "official NBA source payload was not valid JSON",
                detail={"url": url, "failure_kind": "MALFORMED_PAYLOAD", "error_type": type(exc).__name__},
            ) from exc
    except NBAPropHydrationError:
        raise
    except Exception as exc:
        raise NBAPropHydrationError(
            error_code,
            f"official NBA source request failed: {type(exc).__name__}",
            detail={
                "url": url, "error_type": type(exc).__name__,
                "failure_kind": "TIMEOUT" if isinstance(exc, (httpx.TimeoutException, TimeoutError)) else "TRANSPORT_ERROR",
            },
        ) from exc
    if not isinstance(payload, Mapping):
        raise NBAPropHydrationError(
            error_code,
            "official NBA source payload was not a JSON object",
            detail={"url": url, "failure_kind": "MALFORMED_PAYLOAD"},
        )
    return payload


def _parse_minutes(raw: Any) -> Optional[float]:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if math.isfinite(val) and 0.0 < val <= 65.0 else None
    text = str(raw).strip()
    if not text:
        return None
    if ":" in text:
        parts = text.split(":", 1)
        try:
            mins = float(parts[0])
            secs = float(parts[1])
        except ValueError:
            return None
        if not (math.isfinite(mins) and math.isfinite(secs)) or mins < 0 or not 0 <= secs < 60:
            return None
        val = mins + secs / 60.0
        return val if 0.0 < val <= 65.0 else None
    try:
        val = float(text)
    except ValueError:
        return None
    return val if math.isfinite(val) and 0.0 < val <= 65.0 else None


def _parse_game_date(raw: Any) -> Optional[datetime.date]:
    text = str(raw or "").strip()
    for fmt in ("%b %d, %Y", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:19] if "T" in text else text, fmt).date()
        except ValueError:
            continue
    return None


def _team_full_name(team: Mapping[str, Any]) -> str:
    return " ".join(
        part
        for part in (
            str(team.get("teamCity") or "").strip(),
            str(team.get("teamName") or "").strip(),
        )
        if part
    ).strip()


def _schedule_candidates(
    event_start: datetime,
    *,
    http_get: Callable[..., Any],
    expected_game_id: str | None = None,
) -> list[dict[str, Any]]:
    payload = _request_json(
        NBA_SCHEDULE_URL,
        purpose=PREGAME_SCHEDULE,
        http_get=http_get,
        headers=CDN_HEADERS,
        error_code="NBA_SCHEDULE_UNAVAILABLE",
    )
    league = payload.get("leagueSchedule")
    game_dates = league.get("gameDates") if isinstance(league, Mapping) else None
    if not isinstance(game_dates, list):
        raise NBAPropHydrationError(
            "NBA_SCHEDULE_INVALID",
            "official NBA schedule payload missing leagueSchedule.gameDates",
        )
    matches: list[tuple[float, dict[str, Any]]] = []
    for block in game_dates:
        games = block.get("games") if isinstance(block, Mapping) else None
        if not isinstance(games, list):
            continue
        for game in games:
            if not isinstance(game, Mapping):
                continue
            if expected_game_id is not None and str(game.get("gameId") or "") != expected_game_id:
                continue
            raw_start = game.get("gameDateTimeUTC") or game.get("gameDateUTC")
            if not raw_start:
                continue
            try:
                scheduled = _aware(str(raw_start), field="gameDateTimeUTC")
            except NBAPropHydrationError:
                continue
            delta = abs((scheduled - event_start).total_seconds())
            if delta <= MAX_EVENT_START_DELTA_SECONDS:
                matches.append((delta, dict(game)))
    if not matches:
        detail: dict[str, Any] = {"event_start_time": event_start.isoformat()}
        if expected_game_id is not None:
            detail["game_id"] = expected_game_id
        raise NBAPropHydrationError(
            "PROP_EVENT_IDENTITY_CONFLICT",
            "no official NBA schedule event matched the requested identity",
            detail=detail,
        )
    if expected_game_id is not None:
        # The caller already bound the exact official gameId. Return only that
        # identity so a nearby game can never replace it.
        return [game for _delta, game in sorted(matches, key=lambda item: item[0])]
    nearest = min(delta for delta, _ in matches)
    return [game for delta, game in matches if abs(delta - nearest) <= 60.0]


def _team_keys(team: Any) -> set[str]:
    """Names by which one official NBA team may be requested."""
    if not isinstance(team, Mapping):
        return set()
    keys = {_name_key(_team_full_name(team)), _name_key(team.get("teamTricode")), _name_key(team.get("teamName"))}
    if _name_key(team.get("teamCity")) == "la":  # the league writes "LA Clippers"
        keys.add(_name_key(f"Los Angeles {team.get('teamName') or ''}"))
    keys.discard("")
    return keys


def _bind_requested_game(
    candidates: list[dict[str, Any]], *, opponent: Optional[str], canonical_event_id: Optional[str],
) -> tuple[list[dict[str, Any]], bool]:
    """Keep only the requested game when several tip together.

    An official game id or the requested opponent names one game. With neither, the
    candidates stay unbound and the caller resolves the player across all of them.
    """
    official = re.fullmatch(r"(?:NBA:)?([0-9]{10})", str(canonical_event_id or "").strip())
    kept = candidates
    if official:
        kept = [game for game in kept if game.get("gameId") == official.group(1)]
    if opponent:
        wanted = _name_key(opponent)
        kept = [game for game in kept if wanted in _team_keys(game.get("homeTeam")) | _team_keys(game.get("awayTeam"))]
    if not official and not opponent:
        return kept, len(kept) == 1
    if len(kept) != 1:
        wanted_games = [
            game for game in candidates
            if not opponent or _name_key(opponent) in _team_keys(game.get("homeTeam")) | _team_keys(game.get("awayTeam"))
        ]
        raise NBAPropHydrationError(
            "PROP_EVENT_IDENTITY_CONFLICT",
            "the requested game did not match exactly one official NBA schedule event",
            detail={
                "requested_event_id": canonical_event_id, "requested_opponent": opponent,
                "schedule_game_ids": [str(game.get("gameId") or "") for game in candidates], "matching_event_n": len(kept),
                "provider": "NBA_OFFICIAL",
                "provider_event_id": wanted_games[0].get("gameId") if len(wanted_games) == 1 else None,
            },
        )
    return kept, True


def _boxscore_failure(
    failures: list[tuple[str, NBAPropHydrationError]], *, bound: bool, event_start: datetime, now: datetime,
) -> NBAPropHydrationError:
    """Describe a boxscore failure without naming a game that was not requested."""
    game_id, error = failures[-1]
    minutes = round((event_start - now).total_seconds() / 60.0, 1)
    detail: dict[str, Any] = {**error.detail, "event_bound": bound, "minutes_before_tip": minutes}
    if bound:
        detail["game_id"] = game_id
    else:
        detail.pop("url", None); detail.pop("game_id", None)
        detail["attempts"] = [
            {"game_id": gid, "code": exc.code, **{k: exc.detail[k] for k in ("status_code", "failure_kind") if k in exc.detail}}
            for gid, exc in failures
        ]
    if all(exc.detail.get("failure_kind") == "HTTP_403" for _gid, exc in failures) and minutes > BOXSCORE_EXPECTED_MINUTES:
        # Observed 12-26 to 12-31: the CDN answered 403 for these files from 584 to 96
        # minutes before tip, and 200 from 27 minutes, including for the same game.
        detail["likely_cause"] = "PREGAME_BOXSCORE_NOT_PUBLISHED_YET"
        detail["retry_not_before"] = (event_start - timedelta(minutes=BOXSCORE_EXPECTED_MINUTES)).isoformat()
    return NBAPropHydrationError(error.code, str(error), detail=detail)


def _require_pregame_boxscore_game(
    payload: Mapping[str, Any], expected_game_id: str,
) -> Mapping[str, Any]:
    """Validate the returned identity and phase before consuming a roster."""
    box_game = payload.get("game")
    if (
        type(expected_game_id) is not str
        or not re.fullmatch(r"[0-9]{10}", expected_game_id)
        or not isinstance(box_game, Mapping)
        or type(box_game.get("gameId")) is not str
        or box_game["gameId"] != expected_game_id
    ):
        raise NBAPropHydrationError(
            "PROP_EVENT_IDENTITY_CONFLICT",
            "official NBA boxscore gameId did not match the canonical schedule gameId",
            detail={"game_id": expected_game_id},
        )
    status = box_game.get("gameStatus")
    if type(status) is not int or status not in (1, 2, 3):
        raise NBAPropHydrationError(
            "NBA_BOXSCORE_PREGAME_STATUS_UNVERIFIED",
            "official NBA boxscore did not affirm a recognized game phase",
            detail={"game_id": expected_game_id},
        )
    if status != 1:
        raise NBAPropHydrationError(
            "EVENT_ALREADY_STARTED",
            "official NBA pregame boxscore no longer marks the event as scheduled",
            detail={"game_id": expected_game_id, "game_status": status},
        )
    return box_game


def _resolve_pregame_boxscore_player(
    *,
    candidates: list[dict[str, Any]],
    player_name: str,
    event_start: datetime,
    opponent: Optional[str],
    http_get: Callable[..., Any],
    now: datetime,
    canonical_event_id: Optional[str] = None,
) -> dict[str, Any]:
    candidates, bound = _bind_requested_game(candidates, opponent=opponent, canonical_event_id=canonical_event_id)
    failures: list[tuple[str, NBAPropHydrationError]] = []
    target_key = _name_key(player_name)
    resolved_matches: list[dict[str, Any]] = []
    last_error: Optional[NBAPropHydrationError] = None
    source_failure: Optional[NBAPropHydrationError] = None

    for game in candidates:
        game_id = game.get("gameId")
        if type(game_id) is not str or not re.fullmatch(r"[0-9]{10}", game_id):
            continue
        try:
            box_payload = _request_json(
                NBA_BOXSCORE_URL_TEMPLATE.format(game_id=game_id),
                purpose=PREGAME_BOXSCORE,
                http_get=http_get,
                headers=CDN_HEADERS,
                error_code="NBA_BOXSCORE_UNAVAILABLE",
            )
        except NBAPropHydrationError as exc:
            failures.append((game_id, exc))
            source_failure = last_error = _boxscore_failure(failures, bound=bound, event_start=event_start, now=now)
            continue
        try:
            box_game = _require_pregame_boxscore_game(box_payload, game_id)
        except NBAPropHydrationError as exc:
            last_error = exc
            if exc.code != "EVENT_ALREADY_STARTED":
                source_failure = exc
            continue
        raw_box_start = box_game.get("gameTimeUTC")
        if raw_box_start:
            box_start = _aware(str(raw_box_start), field="gameTimeUTC")
            if abs((box_start - event_start).total_seconds()) > MAX_EVENT_START_DELTA_SECONDS:
                last_error = NBAPropHydrationError(
                    "PROP_EVENT_IDENTITY_CONFLICT",
                    "official NBA boxscore start time did not match requested start time",
                    detail={"game_id": game_id, "box_start": box_start.isoformat()},
                )
                continue
        else:
            box_start = event_start

        for side in ("home", "away"):
            other = "away" if side == "home" else "home"
            team = box_game.get(f"{side}Team")
            opp = box_game.get(f"{other}Team")
            if not isinstance(team, Mapping) or not isinstance(opp, Mapping):
                continue
            players = team.get("players")
            if not isinstance(players, list):
                continue
            for person in players:
                if not isinstance(person, Mapping):
                    continue
                full_name = str(
                    person.get("name")
                    or f"{person.get('firstName') or ''} {person.get('familyName') or ''}"
                ).strip()
                if _name_key(full_name) != target_key:
                    continue
                resolved_matches.append(
                    {
                        "box_game": box_game,
                        "game_id": game_id,
                        "game_start_utc": box_start.isoformat(),
                        "team": team,
                        "opponent": opp,
                        "person": person,
                        "official_name": full_name,
                    }
                )

    if len(resolved_matches) == 0:
        if last_error is not None:
            raise last_error
        raise NBAPropHydrationError(
            "PROP_PLAYER_IDENTITY_UNRESOLVED",
            "player was not found on any official NBA pregame boxscore roster for the requested event",
            detail={"player": player_name, "event_start_time": event_start.isoformat()},
        )
    if len(resolved_matches) > 1:
        raise NBAPropHydrationError(
            "PROP_EVENT_IDENTITY_CONFLICT",
            "player matched multiple official NBA events at the requested start time",
            detail={"player": player_name, "matching_event_n": len(resolved_matches)},
        )
    # An unreadable boxscore at the same tipoff could hold a same-named player, so a
    # unique match only stands when the requested opponent pins the event.
    if source_failure is not None and not opponent:
        raise source_failure

    match = resolved_matches[0]
    opp = match["opponent"]
    opp_name = _team_full_name(opp)
    opp_tricode = str(opp.get("teamTricode") or "").strip().upper()
    if opponent:
        if _name_key(opponent) not in _team_keys(opp):
            raise NBAPropHydrationError(
                "PROP_EVENT_IDENTITY_CONFLICT",
                "requested opponent did not match the official NBA schedule event",
                detail={
                    "requested_opponent": opponent,
                    "official_opponent": opp_name,
                    "official_opponent_tricode": opp_tricode,
                },
            )

    person = match["person"]
    person_id = str(person.get("personId") or "").strip()
    if not re.fullmatch(r"[1-9][0-9]{0,9}", person_id):
        raise NBAPropHydrationError(
            "PROP_PLAYER_IDENTITY_UNRESOLVED",
            "official NBA boxscore personId was missing or invalid",
            detail={"player": player_name, "person_id": person_id},
        )

    raw_status = str(person.get("status") or "").strip().upper()
    not_playing_reason = str(person.get("notPlayingReason") or "").strip()
    not_playing_desc = str(person.get("notPlayingDescription") or "").strip()
    if not_playing_reason or not_playing_desc or raw_status in INACTIVE_STATUSES:
        raise NBAPropHydrationError(
            "NBA_PLAYER_RULED_OUT_OR_INACTIVE",
            "official NBA pregame boxscore marks player inactive or not playing",
            detail={
                "player": match["official_name"],
                "player_id": person_id,
                "status": raw_status or None,
                "not_playing_reason": not_playing_reason or None,
                "not_playing_description": not_playing_desc or None,
            },
        )
    if not raw_status:
        raise NBAPropHydrationError(
            "NBA_LINEUP_AVAILABILITY_MISSING",
            "official NBA pregame boxscore did not provide player availability status",
            detail={"player": match["official_name"], "player_id": person_id},
        )
    if raw_status != "ACTIVE":
        raise NBAPropHydrationError(
            "NBA_PLAYER_AVAILABILITY_UNVERIFIED",
            "official NBA pregame boxscore did not affirm ACTIVE status",
            detail={"player": match["official_name"], "player_id": person_id, "status": raw_status},
        )

    match["person_id"] = person_id
    match["team_name"] = _team_full_name(match["team"])
    match["team_tricode"] = str(match["team"].get("teamTricode") or "").strip().upper()
    match["opponent_name"] = opp_name
    match["opponent_tricode"] = opp_tricode
    return match


def _gamelog_rows(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    groups = payload.get("resultSets")
    if not isinstance(groups, list):
        raise NBAPropHydrationError(
            "NBA_GAMELOG_SCHEMA_INVALID",
            "official NBA playergamelog payload missing resultSets",
        )
    matches = [
        group
        for group in groups
        if isinstance(group, Mapping) and group.get("name") == "PlayerGameLog"
    ]
    if len(matches) != 1:
        raise NBAPropHydrationError(
            "NBA_GAMELOG_SCHEMA_INVALID",
            "official NBA playergamelog payload did not contain exactly one PlayerGameLog resultSet",
        )
    group = matches[0]
    headers = group.get("headers")
    rows = group.get("rowSet")
    required = {"Game_ID", "GAME_DATE", "Player_ID", "MIN", "PTS", "REB", "AST"}
    if (
        not isinstance(headers, list)
        or not isinstance(rows, list)
        or len(set(headers)) != len(headers)
        or not required.issubset(set(headers))
        or any(not isinstance(row, list) or len(row) != len(headers) for row in rows)
    ):
        raise NBAPropHydrationError(
            "NBA_GAMELOG_SCHEMA_INVALID",
            "official NBA playergamelog headers or rowSet schema invalid",
        )
    return [dict(zip(headers, row)) for row in rows]


def _player_gamelog_params(player_id: str, event_start: datetime) -> dict[str, str]:
    return {
        "PlayerID": player_id,
        "Season": nba_season_label(event_start),
        "SeasonType": "Regular Season",
        "LeagueID": "00",
    }


def _player_game_log(
    *,
    player_id: str,
    components: tuple[str, ...],
    event_start: datetime,
    http_get: Callable[..., Any],
) -> tuple[list[float], list[dict[str, Any]]]:
    payload = _request_json(
        NBA_PLAYER_GAMELOG_URL,
        purpose=PREGAME_GAMELOG,
        http_get=http_get,
        headers=STATS_HEADERS,
        params=_player_gamelog_params(player_id, event_start),
        error_code="NBA_GAMELOG_UNAVAILABLE",
    )
    rows = _gamelog_rows(payload)
    cutoff_day = event_start.astimezone(ET).date()
    from v17.nba_prop_context_source import retain_boxscore_context

    selected: list[dict[str, Any]] = []
    seen_games: set[str] = set()

    for row in rows:
        if str(row.get("Player_ID") or "").strip() != player_id:
            continue
        game_id = str(row.get("Game_ID") or "").strip()
        if not re.fullmatch(r"[0-9]{10}", game_id) or game_id in seen_games:
            continue
        game_date = _parse_game_date(row.get("GAME_DATE"))
        if game_date is None or game_date >= cutoff_day:
            continue
        minutes = _parse_minutes(row.get("MIN"))
        if minutes is None:
            continue
        values: dict[str, float] = {}
        valid = True
        for col in components:
            raw_val = row.get(col)
            if isinstance(raw_val, bool):
                valid = False
                break
            try:
                num = float(raw_val)
            except (TypeError, ValueError):
                valid = False
                break
            if not math.isfinite(num) or num < 0 or not num.is_integer():
                valid = False
                break
            values[col] = num
        if not valid:
            continue
        seen_games.add(game_id)
        selected.append(
            {
                "date": game_date.isoformat(),
                "game_id": game_id,
                "matchup": str(row.get("MATCHUP") or ""),
                "minutes": minutes,
                "stat": float(sum(values.values())),
                "components": {col: int(val) for col, val in values.items()},
                "context_fields": retain_boxscore_context(row),
            }
        )

    selected.sort(key=lambda item: (item["date"], item["game_id"]), reverse=True)
    recent = selected[:MIN_PRIOR_GAMES]
    if len(recent) < MIN_PRIOR_GAMES:
        raise NBAPropHydrationError(
            "NBA_RECENT_GAMES_INSUFFICIENT",
            "fewer than ten official prior NBA games with verified minutes and stat components were available",
            detail={"games_found": len(recent), "required": MIN_PRIOR_GAMES, "season": nba_season_label(event_start)},
        )
    return [float(item["stat"]) for item in recent], [
        {
            "date": item["date"],
            "game_id": item["game_id"],
            "matchup": item["matchup"],
            "minutes": item["minutes"],
            "components": item["components"],
            **item["context_fields"],
        }
        for item in recent
    ]


def hydrate_nba_prop_evidence(
    *,
    player: str,
    stat_type: str,
    event_start_time: str,
    http_get: Callable[..., Any] = httpx.get,
    now: Optional[datetime] = None,
    source_capture_timestamp: Optional[str] = None,
    source_label: str = "NORMALIZED_PICK_REQUEST",
    opponent: Optional[str] = None,
    canonical_event_id: Optional[str] = None,
    record_nba_pregame_sources: Optional[Callable[[NBAPregameSourceTrace], None]] = None,
) -> dict[str, Any]:
    stat = canonical_nba_prop_stat(stat_type)
    components = COMPONENT_COLUMNS[stat]
    normalized_player = " ".join(str(player or "").strip().split())
    if not normalized_player:
        raise NBAPropHydrationError("PROP_PLAYER_IDENTITY_REQUIRED", "player is required")

    captured = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    event_start = _aware(event_start_time, field="event_start_time")
    if event_start <= captured:
        raise NBAPropHydrationError(
            "EVENT_ALREADY_STARTED",
            "pregame evidence cannot be hydrated after event start",
            detail={"event_start_time": event_start.isoformat(), "captured_at": captured.isoformat()},
        )

    require_nba_prop_pregame_source_rights()
    observed: set[str] = set()

    def observe_get(url: str, **kwargs: Any) -> Any:
        # _request_json has already checked the scoped, normalized URL.
        response = http_get(url, **kwargs)
        if int(getattr(response, "status_code", 200)) == 200:
            observed.add(_wire_url(url, kwargs.get("params")))
        return response

    source_get = observe_get if record_nba_pregame_sources is not None else http_get
    candidates = _schedule_candidates(event_start, http_get=source_get)
    resolved = _resolve_pregame_boxscore_player(
        candidates=candidates,
        player_name=normalized_player,
        event_start=event_start,
        opponent=opponent,
        http_get=source_get,
        now=captured,
        canonical_event_id=canonical_event_id,
    )
    game_log, box_score_log = _player_game_log(
        player_id=resolved["person_id"],
        components=components,
        event_start=event_start,
        http_get=source_get,
    )
    if record_nba_pregame_sources is not None:
        trace = NBAPregameSourceTrace(
            schedule_url=_wire_url(NBA_SCHEDULE_URL),
            boxscore_url=_wire_url(NBA_BOXSCORE_URL_TEMPLATE.format(game_id=resolved["game_id"])),
            gamelog_url=_wire_url(
                NBA_PLAYER_GAMELOG_URL, _player_gamelog_params(resolved["person_id"], event_start),
            ),
            event_start=event_start,
        )
        if any(url not in observed for _, url in trace.scoped_urls()):
            raise NBAPropHydrationError(
                "NBA_PREGAME_SOURCE_TRACE_MISSING",
                "selected NBA pregame URLs were not observed in this server hydration",
            )
        record_nba_pregame_sources(trace)

    timestamp = captured.isoformat()
    source_timestamps = {
        "NBA_CDN_SCHEDULE_V2": timestamp,
        "NBA_CDN_LIVEDATA_BOXSCORE": timestamp,
        "NBA_STATS_PLAYER_GAME_LOG": timestamp,
    }
    if source_capture_timestamp:
        source_timestamps[f"INPUT_CAPTURE_{str(source_label).strip().upper()}"] = source_capture_timestamp

    l10_minutes = [float(row["minutes"]) for row in box_score_log]
    person = resolved["person"]
    role_position = str(person.get("position") or "").strip() or "NBA_ROTATION_PLAYER"

    return {
        "captured_at": timestamp,
        "game_log": game_log,
        "box_score_log": box_score_log,
        "role_status": {
            "status": "ACTIVE_OFFICIAL_NBA_PREGAME_ROSTER",
            "role": role_position,
            "confirmation_strength": "OFFICIAL_NBA_CDN_PREGAME_BOXSCORE_ACTIVE",
            "player_id": resolved["person_id"],
            "team_id": str(resolved["team"].get("teamId") or ""),
            "team": resolved["team_name"],
            "team_tricode": resolved["team_tricode"],
            "opponent": resolved["opponent_name"],
            "opponent_tricode": resolved["opponent_tricode"],
            "official_game_id": resolved["game_id"],
            "official_game_start_utc": resolved["game_start_utc"],
            "schedule_status": str(resolved["box_game"].get("gameStatusText") or "Scheduled"),
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "availability": {
                "status": "AVAILABLE",
                "designation": "ACTIVE",
                "basis": "OFFICIAL_NBA_CDN_PREGAME_BOXSCORE",
                "source": "NBA_CDN_LIVEDATA_BOXSCORE",
                "captured_at": timestamp,
                "fresh": True,
                "athlete_id": resolved["person_id"],
                "event_id": resolved["game_id"],
                "team": resolved["team_name"],
            },
            "source": "NBA official CDN schedule + NBA CDN liveData pregame boxscore + NBA Stats playergamelog",
        },
        "role_timestamp": timestamp,
        "opportunity_ledger": {
            "status": "READY",
            "stat_type": stat,
            "stat_source_columns": list(components),
            "composite_method": "EXACT_SAME_GAME_COMPONENT_SUM" if len(components) > 1 else "EXACT_SCALAR_COMPONENT",
            "box_score_alignment": "1:1",
            "prior_games": len(box_score_log),
            "l10_minutes_mean": sum(l10_minutes) / len(l10_minutes),
            "l5_minutes_mean": sum(l10_minutes[:5]) / 5.0,
            "current_roster_confirmation": "PASS",
            "availability_gate": "PASS",
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
        },
        "rate_provenance": f"NBA_STATS_PLAYER_GAME_LOG:{stat}:{FEATURE_SCHEMA_VERSION}",
        "source_timestamps": source_timestamps,
        "evidence_version": EVIDENCE_VERSION,
        "hydration_provider": PROVIDER_ID,
    }


__all__ = [
    "CAN_EXECUTE",
    "COMPONENT_COLUMNS",
    "EVIDENCE_VERSION",
    "FEATURE_SCHEMA_VERSION",
    "MIN_PRIOR_GAMES",
    "NBAPropHydrationError",
    "NBA_BOXSCORE_URL_TEMPLATE",
    "NBA_PLAYER_GAMELOG_URL",
    "NBA_SCHEDULE_URL",
    "PROVIDER_ID",
    "SUPPORTED_STATS",
    "canonical_nba_prop_stat",
    "hydrate_nba_prop_evidence",
    "is_supported_nba_prop_stat",
    "nba_season_label",
]
