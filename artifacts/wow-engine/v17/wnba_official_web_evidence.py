"""Official wnba.com roster and game-log recovery for WNBA prop hydration.

stats.wnba.com remains the primary CommonTeamRoster and LeagueGameLog
transport. When that host is unavailable, this module recovers the same
official identities from wnba.com team pages and completed-game box scores.
It does not lower the ten-game minimum, invent player identity, certify a
model, publish a probability, or enable execution.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re
from typing import Any, Callable, Mapping

import wnba_prop_auto_hydration as wnba

CAN_EXECUTE = False
TEAM_PAGE_PROVIDER = "WNBA_OFFICIAL_TEAM_PAGE"
GAME_PAGE_PROVIDER = "WNBA_OFFICIAL_GAME_PAGE"
MAX_PRIOR_GAME_SCAN = 40
_NEXT_DATA = re.compile(
    r"<script[^>]*\bid=[\"']__NEXT_DATA__[\"'][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_STAT_FIELDS = {
    "PTS": "points",
    "REB": "reboundsTotal",
    "AST": "assists",
    "FG3M": "threePointersMade",
}


def _web_headers() -> dict[str, str]:
    return {
        "User-Agent": wnba._stats_headers()["User-Agent"],
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.5",
        "Referer": "https://www.wnba.com/",
    }


def _page_props(html: bytes | str) -> dict[str, Any]:
    text = html.decode("utf-8", errors="replace") if isinstance(html, (bytes, bytearray)) else str(html)
    match = _NEXT_DATA.search(text)
    if match is None:
        raise wnba.WNBAPropHydrationError(
            "WNBA_OFFICIAL_SOURCE_UNAVAILABLE",
            "official WNBA page did not include parseable NEXT_DATA",
        )
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise wnba.WNBAPropHydrationError(
            "WNBA_OFFICIAL_SOURCE_UNAVAILABLE",
            "official WNBA page NEXT_DATA was not valid JSON",
        ) from exc
    props = payload.get("props") if isinstance(payload, Mapping) else None
    page = props.get("pageProps") if isinstance(props, Mapping) else None
    if not isinstance(page, Mapping):
        raise wnba.WNBAPropHydrationError(
            "WNBA_OFFICIAL_SOURCE_UNAVAILABLE",
            "official WNBA page NEXT_DATA was missing pageProps",
        )
    return dict(page)


def _html(url: str, *, http_get: Callable[..., Any]) -> bytes:
    body = wnba._request(
        url,
        http_get=http_get,
        headers=_web_headers(),
        expect_json=False,
    )
    if not isinstance(body, (bytes, bytearray)) or not body:
        raise wnba.WNBAPropHydrationError(
            "WNBA_OFFICIAL_SOURCE_UNAVAILABLE",
            "official WNBA page returned an empty body",
            detail={"url": url},
        )
    return bytes(body)


def official_team_roster(team_id: str, *, http_get: Callable[..., Any]) -> list[dict[str, Any]]:
    """Return CommonTeamRoster-shaped rows from the official team page."""
    url = f"https://www.wnba.com/team/{team_id}"
    page = _page_props(_html(url, http_get=http_get))
    team = page.get("team")
    if not isinstance(team, Mapping):
        raise wnba.WNBAPropHydrationError(
            "WNBA_STATS_RESULT_SET_MISSING",
            "official WNBA team page was missing the team roster",
            detail={"url": url, "team_id": str(team_id)},
        )
    page_team_id = str(team.get("tid") or team.get("teamId") or "").strip()
    if page_team_id and page_team_id != str(team_id):
        raise wnba.WNBAPropHydrationError(
            "PROP_PLAYER_IDENTITY_UNRESOLVED",
            "official WNBA team page identity did not match the scheduled team",
            detail={"requested_team_id": str(team_id), "page_team_id": page_team_id},
        )
    roster = team.get("roster")
    if not isinstance(roster, list) or not roster:
        raise wnba.WNBAPropHydrationError(
            "WNBA_STATS_RESULT_SET_MISSING",
            "official WNBA team page roster was empty",
            detail={"url": url, "team_id": str(team_id)},
        )
    rows: list[dict[str, Any]] = []
    for player in roster:
        if not isinstance(player, Mapping):
            continue
        player_id = str(player.get("id") or player.get("personId") or "").strip()
        name = str(player.get("name") or player.get("displayName") or "").strip()
        if not name:
            name = " ".join(
                part for part in (str(player.get("firstName") or "").strip(), str(player.get("lastName") or "").strip()) if part
            )
        if not player_id or not name:
            continue
        rows.append(
            {
                "TeamID": str(team_id),
                "PLAYER": name,
                "PLAYER_ID": player_id,
                "POSITION": str(player.get("position") or ""),
            }
        )
    if not rows:
        raise wnba.WNBAPropHydrationError(
            "WNBA_STATS_RESULT_SET_MISSING",
            "official WNBA team page roster had no usable player identities",
            detail={"url": url, "team_id": str(team_id)},
        )
    return rows


def _minutes(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text or text in {"0", "00:00", "0:00"}:
        return None
    if ":" in text:
        parts = text.split(":")
        try:
            if len(parts) == 2:
                minutes = int(parts[0]) + int(parts[1]) / 60.0
            elif len(parts) == 3:
                minutes = int(parts[0]) * 60 + int(parts[1]) + int(parts[2]) / 60.0
            else:
                return None
        except ValueError:
            return None
    else:
        try:
            minutes = float(text)
        except ValueError:
            return None
    if not (0 < minutes <= 60):
        return None
    return minutes


def _schedule_payload(*, http_get: Callable[..., Any]) -> dict[str, Any]:
    payload = wnba._request(
        wnba.WNBA_SCHEDULE_URL,
        http_get=http_get,
        headers=wnba._cdn_headers(),
    )
    if not isinstance(payload, Mapping):
        raise wnba.WNBAPropHydrationError("WNBA_SCHEDULE_INVALID", "official WNBA schedule was not an object")
    return dict(payload)


def _completed_team_games(
    schedule: Mapping[str, Any],
    *,
    team_id: str,
    event_start: datetime,
) -> list[dict[str, Any]]:
    league = schedule.get("leagueSchedule")
    blocks = league.get("gameDates") if isinstance(league, Mapping) else None
    if not isinstance(blocks, list):
        raise wnba.WNBAPropHydrationError("WNBA_SCHEDULE_INVALID", "leagueSchedule.gameDates was missing")
    games: list[tuple[datetime, dict[str, Any]]] = []
    for block in blocks:
        raw_games = block.get("games") if isinstance(block, Mapping) else None
        if not isinstance(raw_games, list):
            continue
        for game in raw_games:
            if not isinstance(game, Mapping):
                continue
            home = game.get("homeTeam") if isinstance(game.get("homeTeam"), Mapping) else {}
            away = game.get("awayTeam") if isinstance(game.get("awayTeam"), Mapping) else {}
            team_ids = {str(home.get("teamId") or ""), str(away.get("teamId") or "")}
            if str(team_id) not in team_ids:
                continue
            if int(game.get("gameStatus") or 0) != 3:
                continue
            raw_start = game.get("gameDateTimeUTC") or game.get("gameDateUTC")
            try:
                scheduled = wnba._aware(raw_start)
            except wnba.WNBAPropHydrationError:
                continue
            if scheduled >= event_start or scheduled.date() >= event_start.date():
                continue
            games.append((scheduled, dict(game)))
    games.sort(key=lambda item: (item[0], str(item[1].get("gameId") or "")), reverse=True)
    return [game for _, game in games[:MAX_PRIOR_GAME_SCAN]]


def _player_box(game_payload: Mapping[str, Any], *, player_id: str, team_id: str) -> Mapping[str, Any] | None:
    game = game_payload.get("game") if isinstance(game_payload.get("game"), Mapping) else game_payload
    if not isinstance(game, Mapping):
        return None
    page_game_id = str(game.get("gameId") or "").strip()
    for side in ("homeTeam", "awayTeam"):
        team = game.get(side)
        if not isinstance(team, Mapping):
            continue
        if str(team.get("teamId") or "") != str(team_id):
            continue
        players = team.get("players")
        if not isinstance(players, list):
            return None
        for player in players:
            if isinstance(player, Mapping) and str(player.get("personId") or "") == str(player_id):
                return player
        return None
    if page_game_id:
        return None
    return None


def official_player_game_log(
    *,
    player_id: str,
    team_id: str,
    stat_column: str,
    event_start: datetime,
    http_get: Callable[..., Any],
) -> tuple[list[float], list[dict[str, Any]]]:
    """Build the existing L10 game-log shape from official completed game pages."""
    stat_field = _STAT_FIELDS.get(stat_column)
    if stat_field is None:
        raise wnba.WNBAPropHydrationError(
            "PROP_AUTO_HYDRATION_UNSUPPORTED_ROUTE",
            "WNBA automatic hydration is not certified for this stat route",
            detail={"stat_column": stat_column},
        )
    schedule = _schedule_payload(http_get=http_get)
    selected: list[dict[str, Any]] = []
    for game in _completed_team_games(schedule, team_id=team_id, event_start=event_start):
        game_id = str(game.get("gameId") or "").strip()
        if not game_id:
            continue
        page = _page_props(_html(f"https://www.wnba.com/game/{game_id}", http_get=http_get))
        player = _player_box(page, player_id=player_id, team_id=team_id)
        if player is None:
            continue
        stats = player.get("statistics") if isinstance(player.get("statistics"), Mapping) else {}
        minutes = _minutes(stats.get("minutes"))
        if minutes is None:
            continue
        try:
            stat = float(stats.get(stat_field))
        except (TypeError, ValueError):
            continue
        if stat < 0 or stat != int(stat):
            continue
        home = game.get("homeTeam") if isinstance(game.get("homeTeam"), Mapping) else {}
        away = game.get("awayTeam") if isinstance(game.get("awayTeam"), Mapping) else {}
        team_tricode = str(
            (home if str(home.get("teamId") or "") == str(team_id) else away).get("teamTricode") or ""
        )
        opponent = away if str(home.get("teamId") or "") == str(team_id) else home
        opponent_tricode = str(opponent.get("teamTricode") or "")
        raw_start = str(game.get("gameDateTimeUTC") or game.get("gameDateUTC") or "")
        selected.append(
            {
                "date": raw_start[:10],
                "game_id": game_id,
                "team": team_tricode,
                "matchup": f"{team_tricode} vs. {opponent_tricode}".strip(),
                "minutes": minutes,
                "stat": int(stat),
            }
        )
        if len(selected) >= wnba.MIN_PRIOR_GAMES:
            break
    if len(selected) < wnba.MIN_PRIOR_GAMES:
        raise wnba.WNBAPropHydrationError(
            "WNBA_RECENT_GAMES_INSUFFICIENT",
            "fewer than ten official prior WNBA games with aligned minutes/stat were available",
            detail={"games_found": len(selected), "required": wnba.MIN_PRIOR_GAMES, "source": GAME_PAGE_PROVIDER},
        )
    game_log = [float(row["stat"]) for row in selected]
    box = [
        {
            "date": row["date"],
            "game_id": row["game_id"],
            "team": row["team"],
            "matchup": row["matchup"],
            "minutes": row["minutes"],
        }
        for row in selected
    ]
    return game_log, box
