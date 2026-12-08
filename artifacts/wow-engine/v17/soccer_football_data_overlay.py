"""football-data.org v4 overlay for the openfootball soccer forward lane (#2178).

OpenFootball (CC0) stays the identity and training source of the soccer 1X2
research candidates. It lags in-season: past matches without a recorded
result block every later fixture of those teams (SOCCER_SOURCE_RESULTS_STALE),
and fixtures listed without a kickoff time cannot be anchored pregame
(SOCCER_KICKOFF_TIME_UNVERIFIED). football-data.org (owner-approved free
token, 2026-12-07) lists the same league seasons with UTC kickoffs and
full-time scores.

The overlay pairs a football-data.org match with an OpenFootball fixture only
when the matchday and both clubs match one to one. Clubs are matched by
normalized official name (case, accents, punctuation); a name that maps to
more than one club is dropped. Anything that does not pair stays exactly as
OpenFootball has it, so every existing hold still applies.

Engineering data only: no probability, threshold or calibration change.
can_execute is always false.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

CAN_EXECUTE = False
HOST = "api.football-data.org"
TOKEN_ENV = "FOOTBALL_DATA_API_TOKEN"
SOURCE = "FOOTBALL_DATA_ORG:v4"
TIMEOUT_SECONDS = 20.0
MAX_BYTES = 5_000_000
# OpenFootball league key -> football-data.org competition code.
COMPETITION_CODES = {"EPL": "PL", "LALIGA": "PD", "BUNDESLIGA": "BL1", "SERIE_A": "SA", "LIGUE_1": "FL1"}
_MATCHDAY = re.compile(r"^\s*matchday\s+(\d{1,2})\s*$", re.IGNORECASE)


class OverlayUnavailable(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class _RefuseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401, ANN001
        return None


_OPENER = build_opener(_RefuseRedirect)


def _assert_pinned(url: str) -> None:
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.hostname != HOST or parts.port not in (None, 443)
            or parts.username or parts.password):
        raise OverlayUnavailable("FOOTBALL_DATA_HOST_NOT_PINNED")


def _http_get(url: str, token: str) -> tuple[int, bytes]:
    _assert_pinned(url)
    request = Request(url, headers={"X-Auth-Token": token, "Accept": "application/json"})
    try:
        response = _OPENER.open(request, timeout=TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - HTTPError, URLError, timeouts
        status = getattr(exc, "code", None)
        if isinstance(status, int):
            return status, b""
        raise OverlayUnavailable("FOOTBALL_DATA_TRANSPORT_FAILED") from None
    with response:
        return int(response.status), response.read(MAX_BYTES + 1)


def fetch_matches(league: str, season_start_year: int, *, token: str,
                  http: Callable[[str, str], tuple[int, bytes]] = _http_get) -> list[Mapping[str, Any]]:
    """All matches of one league season. Raises OverlayUnavailable on any defect."""
    code = COMPETITION_CODES.get(league)
    if code is None:
        raise OverlayUnavailable("FOOTBALL_DATA_LEAGUE_UNMAPPED")
    if not token:
        raise OverlayUnavailable("FOOTBALL_DATA_TOKEN_MISSING")
    status, body = http(f"https://{HOST}/v4/competitions/{code}/matches?season={int(season_start_year)}", token)
    if status != 200:
        raise OverlayUnavailable(f"FOOTBALL_DATA_HTTP_{int(status)}")
    if len(body) > MAX_BYTES:
        raise OverlayUnavailable("FOOTBALL_DATA_BODY_TOO_LARGE")
    try:
        payload = json.loads(body)
    except ValueError:
        raise OverlayUnavailable("FOOTBALL_DATA_BODY_INVALID") from None
    matches = payload.get("matches") if isinstance(payload, dict) else None
    if not isinstance(matches, list):
        raise OverlayUnavailable("FOOTBALL_DATA_SCHEMA_INVALID")
    return [m for m in matches if isinstance(m, Mapping)]


def normalize_club(name: Any) -> str:
    text = unicodedata.normalize("NFKD", str(name or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).casefold().replace("&", " and ")
    return " ".join(re.sub(r"[^0-9a-z]+", " ", text).split())


def _matchday(match: Mapping[str, Any]) -> int | None:
    found = _MATCHDAY.match(str(match.get("round") or ""))
    return int(found.group(1)) if found else None


def _club_index(names: Sequence[str]) -> dict[str, str]:
    index: dict[str, str] = {}
    clashes: set[str] = set()
    for name in names:
        key = normalize_club(name)
        if not key:
            continue
        if key in index and index[key] != name:
            clashes.add(key)
        index[key] = name
    return {k: v for k, v in index.items() if k not in clashes}


def _map_club(team: Any, index: Mapping[str, str]) -> str | None:
    if not isinstance(team, Mapping):
        return None
    hits = {index[k] for k in (normalize_club(team.get("name")), normalize_club(team.get("shortName"))) if k in index}
    return hits.pop() if len(hits) == 1 else None


def _kickoff(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None


def _full_time(match: Mapping[str, Any]) -> tuple[int, int] | None:
    score = match.get("score")
    full = score.get("fullTime") if isinstance(score, Mapping) else None
    if match.get("status") != "FINISHED" or not isinstance(full, Mapping):
        return None
    home, away = full.get("home"), full.get("away")
    if type(home) is not int or type(away) is not int or home < 0 or away < 0:
        return None
    return home, away


def fixture_key(match: Mapping[str, Any]) -> tuple[str, str, str]:
    return (str(match.get("date") or "").strip(), str(match.get("team1") or "").strip(),
            str(match.get("team2") or "").strip())


def build_overlay(openfootball: Sequence[Mapping[str, Any]],
                  football_data: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Pair matches one to one on (matchday, home club, away club)."""
    clubs = sorted({name for m in openfootball for name in fixture_key(m)[1:] if name})
    index = _club_index(clubs)
    left: dict[tuple[int, str, str], list[Mapping[str, Any]]] = {}
    for match in openfootball:
        day = _matchday(match)
        _, home, away = fixture_key(match)
        if day is not None and home and away and home != away:
            left.setdefault((day, home, away), []).append(match)
    right: dict[tuple[int, str, str], list[Mapping[str, Any]]] = {}
    for match in football_data:
        day = match.get("matchday")
        home, away = _map_club(match.get("homeTeam"), index), _map_club(match.get("awayTeam"), index)
        if type(day) is int and home and away and home != away:
            right.setdefault((day, home, away), []).append(match)
    overlay: dict[tuple[str, str, str], dict[str, Any]] = {}
    for key, ours in left.items():
        theirs = right.get(key, [])
        if len(ours) != 1 or len(theirs) != 1:
            continue
        kickoff = _kickoff(theirs[0].get("utcDate"))
        if kickoff is None:
            continue
        overlay[fixture_key(ours[0])] = {
            "kickoff_utc": kickoff,
            "score": _full_time(theirs[0]),
            "status": str(theirs[0].get("status") or ""),
            "football_data_match_id": theirs[0].get("id"),
        }
    return overlay


def load_overlay(league: str, season_start_year: int, openfootball: Sequence[Mapping[str, Any]], *,
                 environ: Mapping[str, str] | None = None,
                 fetch: Callable[..., list[Mapping[str, Any]]] = fetch_matches) -> tuple[dict, str]:
    """(overlay, status). Never raises: an unavailable overlay is an empty one."""
    token = (os.environ if environ is None else environ).get(TOKEN_ENV, "").strip()
    if not token:
        return {}, "FOOTBALL_DATA_TOKEN_MISSING"
    try:
        matches = fetch(league, season_start_year, token=token)
    except OverlayUnavailable as exc:
        return {}, exc.code
    except Exception as exc:  # noqa: BLE001 - one league never blocks the lane
        return {}, f"FOOTBALL_DATA_{type(exc).__name__.upper()}"
    return build_overlay(openfootball, matches), "FOOTBALL_DATA_OVERLAY_LOADED"


__all__ = ["CAN_EXECUTE", "COMPETITION_CODES", "OverlayUnavailable", "SOURCE", "TOKEN_ENV",
           "build_overlay", "fetch_matches", "fixture_key", "load_overlay", "normalize_club"]
