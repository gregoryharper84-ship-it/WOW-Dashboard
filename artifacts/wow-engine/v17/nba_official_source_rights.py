"""Server-owned, default-deny entitlement for exact official NBA requests.

This module does not validate a provider contract or make a request. Adding a
permit requires separately verified rights and code review; a fitted model,
source configuration, or a generic capture switch is not a permit.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

PREGAME_SCHEDULE = "PREGAME_SCHEDULE"
PREGAME_BOXSCORE = "PREGAME_BOXSCORE"
PREGAME_GAMELOG = "PREGAME_GAMELOG"
FINAL_BOXSCORE = "FINAL_BOXSCORE"

_PURPOSES = frozenset((PREGAME_SCHEDULE, PREGAME_BOXSCORE, PREGAME_GAMELOG, FINAL_BOXSCORE))
_BOXSCORE_PURPOSES = frozenset((PREGAME_BOXSCORE, FINAL_BOXSCORE))
_SCHEDULE_PATH = "/static/json/staticData/scheduleLeagueV2.json"
_BOXSCORE_PATH = re.compile(r"/static/json/liveData/boxscore/boxscore_[0-9]{10}\.json")
_GAMELOG_PATH = "/stats/playergamelog"
_GAMELOG_KEYS = frozenset(("PlayerID", "Season", "SeasonType", "LeagueID"))
_SEASON = re.compile(r"([1-9][0-9]{3})-([0-9]{2})")
_PLAYER_ID = re.compile(r"[1-9][0-9]{0,9}")
_RECEIPT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")


@dataclass(frozen=True, slots=True)
class NBAOfficialSourcePermit:
    purpose: str
    receipt_id: str
    exact_urls: tuple[str, ...]
    valid_from: datetime
    valid_until: datetime
    revoked: bool
    automated_fetch: bool
    retention: bool
    derived_modeling: bool


# Intentionally empty. No environment variables, request data, or run-time
# adapters can supply grants to this code-reviewed collection.
_REVIEWED_PERMITS: tuple[NBAOfficialSourcePermit, ...] = ()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime | None:
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    try:
        return value.astimezone(timezone.utc) if value.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _known_purpose(purpose: str) -> bool:
    return type(purpose) is str and purpose in _PURPOSES


def _valid_game_log_query(query: str) -> bool:
    try:
        pairs = parse_qsl(
            query, keep_blank_values=True, strict_parsing=True,
            encoding="ascii", errors="strict", max_num_fields=len(_GAMELOG_KEYS),
        )
    except (ValueError, UnicodeError):
        return False
    params = dict(pairs)
    if (
        len(pairs) != len(_GAMELOG_KEYS)
        or params.keys() != _GAMELOG_KEYS
        or urlencode(pairs) != query
    ):
        return False
    season = _SEASON.fullmatch(params["Season"])
    return (
        _PLAYER_ID.fullmatch(params["PlayerID"]) is not None
        and season is not None
        and (int(season[1]) + 1) % 100 == int(season[2])
        and params["SeasonType"] == "Regular Season"
        and params["LeagueID"] == "00"
    )


def _valid_url_for_purpose(purpose: str, url: str) -> bool:
    if (
        not _known_purpose(purpose)
        or type(url) is not str
        or not url.startswith("https://")
        or "#" in url
        or any(not "!" <= char <= "~" for char in url)
    ):
        return False
    try:
        parsed = urlsplit(url)
    except (ValueError, UnicodeError):
        return False
    # Checking the raw authority rejects userinfo, alternate hosts, and *all*
    # explicit ports (including 443), not just unsafe parsed hostnames.
    if purpose == PREGAME_GAMELOG:
        return (
            parsed.netloc == "stats.nba.com"
            and parsed.path == _GAMELOG_PATH
            and _valid_game_log_query(parsed.query)
        )
    if parsed.netloc != "cdn.nba.com" or "?" in url:
        return False
    if purpose == PREGAME_SCHEDULE:
        return parsed.path == _SCHEDULE_PATH
    return purpose in _BOXSCORE_PURPOSES and _BOXSCORE_PATH.fullmatch(parsed.path) is not None


def _active_permits(purposes: frozenset[str]) -> tuple[NBAOfficialSourcePermit, ...]:
    now = _as_utc(_utc_now())
    if now is None or type(_REVIEWED_PERMITS) is not tuple:
        return ()
    active = []
    for permit in _REVIEWED_PERMITS:
        if (
            type(permit) is not NBAOfficialSourcePermit
            or not _known_purpose(permit.purpose)
            or permit.purpose not in purposes
            or type(permit.receipt_id) is not str
            or _RECEIPT_ID.fullmatch(permit.receipt_id) is None
            or permit.revoked is not False
            or permit.automated_fetch is not True
            or permit.retention is not True
            or permit.derived_modeling is not True
            or type(permit.exact_urls) is not tuple
            or not permit.exact_urls
        ):
            continue
        start = _as_utc(permit.valid_from)
        end = _as_utc(permit.valid_until)
        if (
            start is not None
            and end is not None
            and start <= now < end
            and all(_valid_url_for_purpose(permit.purpose, url) for url in permit.exact_urls)
            and len(set(permit.exact_urls)) == len(permit.exact_urls)
        ):
            active.append(permit)
    return tuple(active)


def nba_official_source_ready(*purposes: str) -> bool:
    """Whether every requested purpose has at least one valid exact URL permit."""
    if not purposes or not all(_known_purpose(purpose) for purpose in purposes):
        return False
    requested = frozenset(purposes)
    return requested <= {permit.purpose for permit in _active_permits(requested)}


def nba_official_source_url_allowed(purpose: str, url: str) -> bool:
    """Check the actual request URL immediately before a GET without redirects."""
    if not _valid_url_for_purpose(purpose, url):
        return False
    return any(url in permit.exact_urls for permit in _active_permits(frozenset((purpose,))))
