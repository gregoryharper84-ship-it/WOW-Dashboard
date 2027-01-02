"""One exact, quoted, pregame NBA POINTS offer -> immutable V17 prop evidence snapshot (#1988).

Forward proof for POINTS needs real offers, not discovery lines. This intake takes
one quoted ``player_points`` offer from PropLine and freezes it
with the evidence the existing V17 snapshot writer already requires:

- offer: book, market key, side, exact line, American price, market
  ``last_update``; both sides of the same line from the same book must be
  quoted, otherwise the offer is not used;
- official identity: NBA game id from the PropLine lineup ``source_game_id``
  bound to the existing official NBA CDN schedule hydration (exact game id,
  teams, Eastern game date, scheduled tip time, and observed receipt time),
  and NBA person id from the namespaced ``nba:`` player id; the odds event, the
  events list and the lineup must agree on the event id and PropLine book time;
  the PropLine book start is never relabeled as the official tip;
- availability and role: PropLine lineup starter status. ``confirmed`` or
  ``official`` maps to ``CONFIRMED_STARTER``; ``expected`` maps to the
  provisional ``PROBABLE_STARTER`` basis, so the snapshot carries
  ``PLAYER_AVAILABILITY_RECHECK_REQUIRED`` and is never read as clearance;
- history: the ten most recent completed games before tip from the PropLine
  player game log, each with minutes played and PTS.

The writer is the existing ``_validate_evidence`` + ``_snapshot_payload`` +
upsert, followed by a readback of the persisted row. Source use is default-deny:
``SOURCE_USE_PERMIT`` is a code-reviewed record of the owner's decision and no
environment variable or request can supply it. Any gap returns a typed status;
nothing raises into the caller. The key is sent only to the pinned PropLine
host and is never logged. Evidence only: no probability, no model call,
can_execute=false.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import logging
import math
import os
import re
import unicodedata
from typing import Any, Callable, Mapping
from urllib.parse import quote, urlencode

import httpx

from v17 import nba_confirmed_lineup_evidence as _lineups
from v17 import nba_points_offer_board as _board
from v17 import nba_prop_auto_hydration as _official_hydration
from v17 import nba_propline_lineup_probe as _probe

CAN_EXECUTE = False
INTAKE_VERSION = "PROPLINE_NBA_POINTS_OFFER_INTAKE_V1"
LOG_PREFIX = "WOW_NBA_POINTS_OFFER_INTAKE"
SNAPSHOT_TABLE = "wow_prop_evidence_snapshots"
SPORT = "NBA"
STAT_TYPE = "POINTS"
MARKET_KEY = "player_points"
COMPONENTS = ("PTS",)
MIN_PRIOR_GAMES = 10
GAME_LOG_LIMIT = 25
# Capture must end this long before the official NBA schedule tip, which every
# game is bound to below; an unverified tip holds. PropLine's ``commence_time``
# can trail that tip by ~10 minutes, so it is only a first filter. Lineups are
# usually confirmed 19-25 minutes before tip, so a 20-minute lead lost games.
# PRA still relies on the book time and keeps its own 20-minute lead.
MIN_LEAD = timedelta(minutes=10)
MAX_LOOKAHEAD = timedelta(hours=18)
MAX_ODDS_CALLS = 2
MAX_GAME_LOG_CALLS = 2
# Deterministic hourly rotation mirrors the Daily NBA acquisition helper: a
# slate larger than the per-pass budget advances one event per hour across
# successive scheduled passes without mutable state.
ROTATION_SECONDS = 3600
MAX_QUOTE_AGE = timedelta(minutes=10)
OFFICIAL_TIP_SOURCE = "NBA_CDN_SCHEDULE_V2"
OFFICIAL_TIP_SOURCE_KIND = "INDEPENDENT_OFFICIAL_SCHEDULE"
# Match the official hydration identity window: book commence times can trail
# the official schedule tip by 10 minutes (2026-12-08/09 and 2026-12-25).
OFFICIAL_TIP_MAX_DELTA = timedelta(minutes=15)

_BASE = f"https://{_probe.PROPLINE_HOST}/v1/sports/basketball_nba"
EVENTS_URL = f"{_BASE}/events"
ODDS_URL = f"{_BASE}/events/{{event_id}}/odds"
GAMES_URL = f"{_BASE}/players/{{player}}/games"

REQUIRED_PURPOSES = frozenset({"ODDS_PLAYER_PROPS", "PLAYER_GAME_LOG", "LINEUPS"})
_STARTER_STATUS_BASIS = {"confirmed": "CONFIRMED_STARTER", "official": "CONFIRMED_STARTER",
                         "expected": "PROBABLE_STARTER"}
_FINAL_STATUSES = frozenset({"final", "closed", "complete", "completed", "status_final"})
_STAT_KEYS = {"PTS": ("points", "pts"), "MIN": ("minutes", "min", "minutes_played")}
_NBA_PLAYER_ID = re.compile(r"nba:([1-9][0-9]{0,9})")
_NBA_GAME_ID = re.compile(r"[0-9]{10}")
_EVENT_ID = re.compile(r"[A-Za-z0-9_-]{1,32}")

_log = logging.getLogger("wow.v17.nba_points_offer_intake")


@dataclass(frozen=True, slots=True)
class PropLineSourceUsePermit:
    """The owner's recorded decision that WOW may use PropLine for these purposes."""

    owner_decision_receipt: str
    decided_at: datetime
    purposes: frozenset[str]
    automated_fetch: bool
    retention: bool
    derived_modeling: bool
    republication: bool


# Code-reviewed record of the owner's decision (Greg, #1988 comment 7522600338):
# WOW may use his PropLine key to fetch NBA prop odds, player game logs and
# lineups automatically, keep them in Supabase and use them to train and feed
# the model. Nothing is republished (PropLine terms: bulk republication or
# resale requires an Enterprise license). This authorizes the source only, not
# any model output. Only a reviewed code change can add, widen or revoke it.
SOURCE_USE_PERMIT: PropLineSourceUsePermit | None = PropLineSourceUsePermit(
    owner_decision_receipt="github:gregoryharper84-ship-it/WOW-Dashboard#1988:issuecomment-7522600338",
    decided_at=datetime(2026, 12, 8, 15, 56, 22, tzinfo=timezone.utc),
    purposes=frozenset({"ODDS_PLAYER_PROPS", "PLAYER_GAME_LOG", "LINEUPS"}),
    automated_fetch=True,
    retention=True,
    derived_modeling=True,
    republication=False,
)


class _Hold(Exception):
    def __init__(self, code: str, **detail: Any) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def source_use_authorized(permit: PropLineSourceUsePermit | None) -> bool:
    return (
        isinstance(permit, PropLineSourceUsePermit)
        and bool(str(permit.owner_decision_receipt or "").strip())
        and isinstance(permit.decided_at, datetime)
        and permit.decided_at.utcoffset() is not None
        and REQUIRED_PURPOSES <= set(permit.purposes)
        and permit.automated_fetch is True
        and permit.retention is True
        and permit.derived_modeling is True
        and permit.republication is False
    )


def _utc(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.astimezone(timezone.utc) if parsed.utcoffset() is not None else None


def _name_key(value: Any) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", str(value or "").lower().replace(".", "")).split())


_UNDECOMPOSED = str.maketrans("\u0111\u0110\u0142\u0141\u00f8\u00d8\u0131", "dDlLoOi")  # letters NFKD leaves whole
_TEAM_SUFFIX = re.compile(r"(.*\S)\s*\(([A-Za-z]{2,4})\)\s*")


def _plain_name_key(value: Any) -> str:
    """``_name_key`` with accents removed: Egor D\u00ebmin and Egor Demin give one key."""
    text = unicodedata.normalize("NFKD", str(value or "").translate(_UNDECOMPOSED))
    return _name_key("".join(c for c in text if not unicodedata.combining(c)))


def _spelling_of(quoted: Any, official: Any, team_abbr: Any) -> bool:
    """Whether a quote spells this official player's name, once the official id has matched.

    Only two differences are allowed: accents, and a trailing ``(TEAM)`` that is his own
    team. A dropped or added Jr. or III, or any other difference, is still a conflict.
    """
    text = str(quoted or "")
    suffix = _TEAM_SUFFIX.fullmatch(text)
    if suffix:
        if suffix.group(2).upper() != str(team_abbr or "").strip().upper():
            return False
        text = suffix.group(1)
    return bool(_plain_name_key(text)) and _plain_name_key(text) == _plain_name_key(official)


def _count(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _keys(value: Any, limit: int = 16) -> list[str]:
    return sorted(str(k)[:32] for k in value.keys())[:limit] if isinstance(value, Mapping) else []


def _get_json(url: str, params: Mapping[str, Any], key: str, fetch: _probe.Fetch,
              clock: Callable[[], datetime], kind: str) -> tuple[Any, dict[str, Any]]:
    if not _probe._quota_allows():
        raise _Hold("QUOTA_FLOOR_REACHED", call=kind)
    status, headers, body = fetch(f"{url}?{urlencode({**params, 'apiKey': key})}", _probe.TIMEOUT_SECONDS)
    _probe._record_quota(headers)
    lower = {str(k).lower(): v for k, v in headers.items()}
    if int(status) != 200:
        raise _Hold(f"PROPLINE_{kind}_HTTP_{int(status)}")
    limit = _probe.response_byte_limit(url)
    if not isinstance(body, bytes) or not 0 < len(body) <= limit:
        size = len(body) if isinstance(body, bytes) else None
        raise _Hold(f"PROPLINE_{kind}_BODY_INVALID",
                    reason="NOT_BYTES" if size is None else "EMPTY" if size == 0 else "TOO_LARGE",
                    bytes_read=size, byte_limit=limit)
    try:
        data = json.loads(body)
    except ValueError:
        raise _Hold(f"PROPLINE_{kind}_JSON_INVALID") from None
    return data, {"sha256": sha256(body).hexdigest(), "bytes": len(body),
                  "http_date": str(lower.get("date") or "")[:64] or None,
                  "x_daily_used": str(lower.get("x-daily-used") or "")[:12] or None,
                  "fetched_at": clock().astimezone(timezone.utc).isoformat()}


def _upcoming_events(data: Any, now: datetime) -> list[tuple[datetime, str, Mapping[str, Any]]]:
    events = data if isinstance(data, list) else (
        data.get("events") or data.get("data") if isinstance(data, Mapping) else None)
    if not isinstance(events, list):
        raise _Hold("PROPLINE_EVENTS_SHAPE_UNRECOGNIZED", top_level_keys=_keys(data))
    upcoming = []
    for event in events:
        if not isinstance(event, Mapping):
            continue
        event_id, tip = str(event.get("id") or ""), _utc(event.get("commence_time"))
        if _EVENT_ID.fullmatch(event_id) and tip is not None and now + MIN_LEAD < tip <= now + MAX_LOOKAHEAD:
            upcoming.append((tip, event_id, event))
    return sorted(upcoming, key=lambda item: (item[0], item[1]))


def _official_schedule_lookup(
    *, http_get: Callable[..., Any], clock: Callable[[], datetime]
) -> Callable[[Mapping[str, Any], datetime], Mapping[str, Any]]:
    """Bind one PropLine lineup game to the official NBA CDN schedule.

    The official schedule response is fetched at most once per intake pass and
    its observation time is preserved as the official-tip receipt timestamp.
    The PropLine commence_time remains the book scheduled start only.
    """
    state: dict[str, Any] = {"response": None, "observed_at": None, "receipt": None, "error": None}

    def observed_get(url: str, **kwargs: Any) -> Any:
        if state["response"] is not None:
            return state["response"]
        if state["error"] is not None:
            raise state["error"]
        response = http_get(url, **kwargs)
        if int(getattr(response, "status_code", 200)) == 200:
            observed_at = clock().astimezone(timezone.utc)
            content = getattr(response, "content", None)
            if isinstance(content, (bytes, bytearray)):
                body = bytes(content)
            else:
                try:
                    body = json.dumps(response.json(), sort_keys=True, separators=(",", ":"), default=str).encode()
                except Exception:
                    body = b""
            headers = {str(k).lower(): v for k, v in (getattr(response, "headers", {}) or {}).items()}
            state["response"] = response
            state["observed_at"] = observed_at
            state["receipt"] = {
                "source": OFFICIAL_TIP_SOURCE,
                "source_kind": OFFICIAL_TIP_SOURCE_KIND,
                "url": _official_hydration.NBA_SCHEDULE_URL,
                "observed_at": observed_at.isoformat(),
                "http_date": str(headers.get("date") or "")[:64] or None,
                "sha256": sha256(body).hexdigest() if body else None,
                "bytes": len(body) if body else None,
            }
        return response

    def lookup(game: Mapping[str, Any], book_tip: datetime) -> Mapping[str, Any]:
        source_game_id = str(game.get("source_game_id") or "")
        if state["error"] is not None:
            raise _Hold(state["error"].code, source=OFFICIAL_TIP_SOURCE)
        try:
            candidates = _official_hydration._schedule_candidates(
                book_tip, http_get=observed_get, expected_game_id=source_game_id,
            )
        except _official_hydration.NBAPropHydrationError as exc:
            if exc.code == "PROP_EVENT_IDENTITY_CONFLICT":
                raise _Hold("OFFICIAL_GAME_START_TIME_UNVERIFIED",
                            reason="OFFICIAL_GAME_ID_NOT_IN_SCHEDULE",
                            source_game_id=source_game_id) from None
            state["error"] = exc
            raise _Hold(exc.code, source=OFFICIAL_TIP_SOURCE, **dict(exc.detail or {})) from None
        matches = [g for g in candidates if str(g.get("gameId") or "") == source_game_id]
        if not matches:
            raise _Hold("OFFICIAL_GAME_START_TIME_UNVERIFIED",
                        reason="OFFICIAL_GAME_ID_NOT_IN_SCHEDULE", source_game_id=source_game_id)
        if len(matches) != 1:
            raise _Hold("OFFICIAL_GAME_ID_NOT_UNIQUE", source_game_id=source_game_id)
        official = matches[0]
        official_tip = _utc(official.get("gameDateTimeUTC") or official.get("gameDateUTC"))
        if official_tip is None:
            raise _Hold("OFFICIAL_GAME_START_TIME_UNVERIFIED", reason="OFFICIAL_SCHEDULE_TIME_INVALID")
        status = official.get("gameStatus")
        if status is not None:
            if isinstance(status, bool) or not isinstance(status, int) or status not in (1, 2, 3):
                raise _Hold("OFFICIAL_GAME_STATUS_INVALID", game_status=status)
            if status != 1:
                raise _Hold("EVENT_ALREADY_STARTED", game_status=status)
        if abs(official_tip - book_tip) > OFFICIAL_TIP_MAX_DELTA:
            raise _Hold("OFFICIAL_GAME_START_TIME_UNVERIFIED",
                        reason="OFFICIAL_SCHEDULE_TIME_CONFLICT",
                        official_start=official_tip.isoformat(),
                        book_start=book_tip.isoformat())
        if str(game.get("game_date") or "")[:10] != _probe._eastern_date(official_tip).isoformat():
            raise _Hold("OFFICIAL_GAME_DATE_MISMATCH")
        home = official.get("homeTeam")
        away = official.get("awayTeam")
        if not isinstance(home, Mapping) or not isinstance(away, Mapping):
            raise _Hold("OFFICIAL_SCHEDULE_TEAMS_INVALID")
        official_codes = {
            True: str(home.get("teamTricode") or "").strip().upper(),
            False: str(away.get("teamTricode") or "").strip().upper(),
        }
        lineup_codes = {
            bool(team["home"]): str(team.get("team_abbr") or "").strip().upper()
            for team in game.get("teams") or []
            if isinstance(team, Mapping) and isinstance(team.get("home"), bool)
        }
        if (any(not code for code in official_codes.values())
                or official_codes != lineup_codes):
            raise _Hold("OFFICIAL_SCHEDULE_TEAM_MISMATCH",
                        official_teams=official_codes, lineup_teams=lineup_codes)
        observed_at = state.get("observed_at")
        if observed_at is None or observed_at > clock().astimezone(timezone.utc):
            raise _Hold("OFFICIAL_GAME_START_TIME_UNVERIFIED",
                        reason="OFFICIAL_SCHEDULE_TIMESTAMP_INVALID")
        resolved = dict(game)
        resolved["official_start_time_utc"] = official_tip.isoformat()
        resolved["official_start_time_source"] = OFFICIAL_TIP_SOURCE
        resolved["official_schedule_observed_at"] = observed_at.isoformat()
        resolved["official_schedule_receipt"] = dict(state["receipt"] or {})
        return resolved

    return lookup


def _lineup_game(
    games: list[Any],
    event_id: str,
    tip: datetime,
    *,
    schedule_lookup: Callable[[Mapping[str, Any], datetime], Mapping[str, Any]],
) -> Mapping[str, Any]:
    matches = [g for g in games if isinstance(g, Mapping) and str(g.get("event_id") or "") == event_id]
    if len(matches) != 1:
        raise _Hold("LINEUP_EVENT_NOT_LISTED" if not matches else "LINEUP_EVENT_NOT_UNIQUE")
    game = matches[0]
    if not _NBA_GAME_ID.fullmatch(str(game.get("source_game_id") or "")):
        raise _Hold("OFFICIAL_GAME_ID_MISSING", game_keys=_keys(game))
    if str(game.get("game_date") or "")[:10] != _probe._eastern_date(tip).isoformat():
        raise _Hold("LINEUP_GAME_DATE_MISMATCH")
    teams = game.get("teams")
    if (not isinstance(teams, list) or len(teams) != 2
            or any(not isinstance(t, Mapping) or not isinstance(t.get("home"), bool) for t in teams)
            or {t["home"] for t in teams} != {True, False}):
        raise _Hold("LINEUP_TEAMS_INVALID")
    return schedule_lookup(game, tip)


def _two_sided_offers(odds: Any, event_id: str, tip: datetime, fetched_at: datetime,
                      ambiguous: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Fresh offers with both sides quoted.

    A book that quotes one player, line and side twice with different terms has no single
    price. That offer is never returned; it goes to ``ambiguous`` when the caller asks.
    """
    if not isinstance(odds, Mapping) or str(odds.get("id") or "") != event_id:
        raise _Hold("ODDS_EVENT_IDENTITY_CONFLICT")
    if _utc(odds.get("commence_time")) != tip:
        raise _Hold("ODDS_EVENT_TIME_CONFLICT")
    books = odds.get("bookmakers")
    if not isinstance(books, list):
        raise _Hold("ODDS_SHAPE_UNRECOGNIZED", top_level_keys=_keys(odds))
    offers: dict[tuple[str, str, float], dict[str, Any]] = {}
    conflicts: set[tuple[str, str, float]] = set()

    def terms(outcome: Mapping[str, Any]) -> tuple[Any, str]:
        return outcome.get("price"), str(outcome.get("player_id") or "")

    for book in sorted((b for b in books if isinstance(b, Mapping)), key=lambda b: str(b.get("key") or "")):
        book_key = str(book.get("key") or "").strip()
        for market in book.get("markets") or []:
            if not isinstance(market, Mapping) or market.get("key") != MARKET_KEY or not book_key:
                continue
            updated = _utc(market.get("last_update"))
            if (updated is None or updated > fetched_at or updated >= tip
                    or fetched_at - updated > MAX_QUOTE_AGE or market.get("suspended_at")):
                continue
            sides: dict[tuple[str, float], dict[str, Mapping[str, Any]]] = {}
            for outcome in market.get("outcomes") or []:
                if not isinstance(outcome, Mapping):
                    continue
                side, point, price = str(outcome.get("name") or "").strip().upper(), outcome.get("point"), outcome.get("price")
                player = " ".join(str(outcome.get("description") or "").split())
                if (side not in ("OVER", "UNDER") or not player or _count(point) is None
                        or isinstance(price, bool) or not isinstance(price, int) or abs(price) < 100):
                    continue
                pair = sides.setdefault((player, float(point)), {})
                if side in pair and terms(pair[side]) != terms(outcome):
                    conflicts.add((book_key, player, float(point)))
                pair[side] = outcome
            for (player, point), pair in sorted(sides.items()):
                if set(pair) != {"OVER", "UNDER"}:
                    continue
                key = (book_key, player, point)
                earlier = offers.get(key)
                if earlier and any(terms(earlier[s.lower()]) != terms(pair[s]) for s in ("OVER", "UNDER")):
                    conflicts.add(key)
                if earlier and _utc(earlier["market_last_update"]) >= updated:
                    continue
                offers[key] = {"book": book_key, "book_title": str(book.get("title") or "")[:48] or None,
                               "market_key": MARKET_KEY, "market_last_update": updated.isoformat(),
                               "player": player, "line": point, "over": pair["OVER"], "under": pair["UNDER"]}
    if ambiguous is not None:
        ambiguous.extend({"book": b, "player": p, "line": line} for b, p, line in sorted(conflicts))
    return [offer for key, offer in offers.items() if key not in conflicts]


def _lineup_player(game: Mapping[str, Any], offer: Mapping[str, Any]) -> tuple[Mapping[str, Any], Mapping[str, Any], str]:
    offer_ids = {str(offer["over"].get("player_id") or ""), str(offer["under"].get("player_id") or "")} - {""}
    if len(offer_ids) > 1:
        raise _Hold("OFFER_PLAYER_ID_CONFLICT")
    hits = []
    for team in game["teams"]:
        for player in (team.get("players") or []) if isinstance(team, Mapping) else []:
            if not isinstance(player, Mapping):
                continue
            pid = str(player.get("player_id") or "")
            same = pid in offer_ids if offer_ids else _name_key(player.get("player_name")) == _name_key(offer["player"])
            if same:
                hits.append((team, player, pid))
    if len(hits) != 1:
        raise _Hold("PLAYER_NOT_IN_LINEUP" if not hits else "PLAYER_IDENTITY_NOT_UNIQUE")
    team, player, pid = hits[0]
    match = _NBA_PLAYER_ID.fullmatch(pid)
    if match is None:
        raise _Hold("OFFICIAL_PLAYER_ID_MISSING")
    if _name_key(player.get("player_name")) != _name_key(offer.get("player")) and not (
        _spelling_of(offer.get("player"), player.get("player_name"), team.get("team_abbr"))  # reached by official id only
    ):
        raise _Hold("OFFER_PLAYER_NAME_IDENTITY_CONFLICT")
    if str(player.get("role") or "").strip().lower() != "starter":
        raise _Hold("PLAYER_ROLE_NOT_STARTER")
    if str(player.get("status") or "").strip().lower() not in _STARTER_STATUS_BASIS:
        raise _Hold("PLAYER_LINEUP_STATUS_NOT_PLAYABLE")
    return team, player, match.group(1)


def _confirmed_first_offers(game: Mapping[str, Any], offers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Use existing history slots on exact confirmed starters before provisional ones.

    This is acquisition ordering only. The normal identity, deduplication,
    freshness, chronology and verified snapshot gates still run for each offer.
    Keep stable book/line order inside each priority class; an "official" label
    is not the strict "confirmed" label required by the same-pass scorer.
    """
    def priority(offer: Mapping[str, Any]) -> int:
        try:
            _team, player, _person_id = _lineup_player(game, offer)
        except _Hold:
            return 1
        return 0 if str(player.get("status") or "").strip().lower() == "confirmed" else 1

    return sorted(offers, key=priority)


def _lineup_has_confirmed_starter(games: list[Any], event_id: str) -> bool:
    """True when the already-fetched lineup has an exact confirmed starter.

    Priority classification only. The exact offer identity, role, status,
    clock, history and readback gates still run for every captured offer, and
    an "official" or "expected" listing is never treated as confirmed.
    """
    matches = [g for g in games if isinstance(g, Mapping) and str(g.get("event_id") or "") == event_id]
    if len(matches) != 1:
        return False
    game = matches[0]
    if not _NBA_GAME_ID.fullmatch(str(game.get("source_game_id") or "")):
        return False
    teams = game.get("teams")
    if (not isinstance(teams, list) or len(teams) != 2
            or any(not isinstance(t, Mapping) or not isinstance(t.get("home"), bool) for t in teams)
            or {t["home"] for t in teams} != {True, False}):
        return False
    for team in teams:
        players = team.get("players") if isinstance(team, Mapping) else None
        if not isinstance(players, list):
            continue
        for player in players:
            if not isinstance(player, Mapping):
                continue
            if (str(player.get("role") or "").strip().lower() == "starter"
                    and str(player.get("status") or "").strip().lower() == "confirmed"
                    and _NBA_PLAYER_ID.fullmatch(str(player.get("player_id") or ""))):
                return True
    return False


def _hourly_rotation(items: list[Any], now: datetime) -> tuple[int, list[Any]]:
    """Rotate candidates by a deterministic hourly offset; no mutable state.

    Every candidate becomes the first candidate within one slate-length of
    consecutive hourly passes, even when a pass can only spend one request.
    """
    if len(items) <= 1:
        return 0, list(items)
    offset = int(now.timestamp() // ROTATION_SECONDS) % len(items)
    return offset, items[offset:] + items[:offset]


def _persisted_event_coverage(
    db: Any, games: list[Any], upcoming: list[tuple[datetime, str, Mapping[str, Any]]]
) -> tuple[set[str], set[str]]:
    """Classify upcoming PropLine event IDs already covered by persisted snapshots.

    Uses existing persisted ``wow_prop_evidence_snapshots`` rows so an event
    already served earlier in the same hour cannot monopolize the single
    confirmed capture slot or repeated probable budget ahead of unserved
    simultaneous near-tip games. Never skips an event: served events remain in
    the visit list after unserved peers of the same priority class.
    """
    canonical_to_propline: dict[str, str] = {}
    for _tip, event_id, _event in upcoming:
        matches = [g for g in games if isinstance(g, Mapping) and str(g.get("event_id") or "") == event_id]
        if len(matches) != 1:
            continue
        source_game_id = str(matches[0].get("source_game_id") or "")
        if _NBA_GAME_ID.fullmatch(source_game_id):
            canonical_to_propline[f"NBA:{source_game_id}"] = event_id
    if not canonical_to_propline or db is None:
        return set(), set()

    cols = "event_id,sport,stat_type,hydration_status,blockers,role_status"
    rows: list[Mapping[str, Any]] = []
    try:
        probe_query = db.table(SNAPSHOT_TABLE).select(cols).eq("sport", SPORT).eq("stat_type", STAT_TYPE)
        if hasattr(probe_query, "in_"):
            resp = probe_query.in_("event_id", sorted(canonical_to_propline)).limit(200).execute()
            rows.extend(r for r in (getattr(resp, "data", None) or []) if isinstance(r, Mapping))
        else:
            for canonical_id in sorted(canonical_to_propline):
                resp = (
                    db.table(SNAPSHOT_TABLE)
                    .select(cols)
                    .eq("sport", SPORT)
                    .eq("stat_type", STAT_TYPE)
                    .eq("event_id", canonical_id)
                    .limit(20)
                    .execute()
                )
                rows.extend(r for r in (getattr(resp, "data", None) or []) if isinstance(r, Mapping))
    except Exception:
        return set(), set()

    confirmed_served: set[str] = set()
    any_served: set[str] = set()
    for row in rows:
        propline_id = canonical_to_propline.get(str(row.get("event_id") or ""))
        if not propline_id or row.get("hydration_status") != "PASS":
            continue
        any_served.add(propline_id)
        role_status = row.get("role_status")
        availability = role_status.get("availability") if isinstance(role_status, Mapping) else None
        blockers = row.get("blockers")
        if (
            isinstance(availability, Mapping)
            and availability.get("basis") == "CONFIRMED_STARTER"
            and str(availability.get("lineup_status") or "").strip().lower() == "confirmed"
            and isinstance(blockers, list)
            and not blockers
        ):
            confirmed_served.add(propline_id)
    return confirmed_served, any_served


def _stat(stats: Mapping[str, Any], name: str) -> float | None:
    for key in _STAT_KEYS[name]:
        if key in stats:
            return _count(stats[key])
    return None


def _recent_games(payload: Any, player: str, team_abbr: str, tip: datetime) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("games"), list):
        raise _Hold("PROPLINE_GAME_LOG_SHAPE_UNRECOGNIZED", top_level_keys=_keys(payload))
    if _plain_name_key(payload.get("player_name")) != _plain_name_key(player):
        raise _Hold("GAME_LOG_PLAYER_IDENTITY_CONFLICT")
    rows, seen, stats_keys = [], set(), None
    for game in payload["games"]:
        if not isinstance(game, Mapping):
            continue
        start, event_id = _utc(game.get("commence_time")), str(game.get("event_id") or "")
        stats = game.get("stats")
        if start is None or start >= tip or not event_id or event_id in seen:
            continue
        if str(game.get("status") or "").strip().lower() not in _FINAL_STATUSES or not isinstance(stats, Mapping):
            continue
        stats_keys = stats_keys or _keys(stats, 24)
        values = {name: _stat(stats, name) for name in (*COMPONENTS, "MIN")}
        if any(values[c] is None or not float(values[c]).is_integer() for c in COMPONENTS) or values["MIN"] is None:
            continue
        if values["MIN"] <= 0:
            continue  # did not play: not a prior game for a played-game log
        seen.add(event_id)
        # PropLine game rows carry both ``team_abbr`` and ``player_team``; their
        # formats are not documented, so either may carry the lineup abbreviation.
        team_fields = {k: " ".join(str(game.get(k) or "").split())[:32] for k in ("team_abbr", "player_team")}
        rows.append({"date": start.date().isoformat(), "commence_time": start.isoformat(),
                     "team_fields": team_fields,
                     "game_id": f"PROPLINE:{event_id}", "team": team_fields["team_abbr"] or team_fields["player_team"],
                     "opponent": str(game.get("opponent") or ""), "season": str(game.get("season") or ""),
                     "minutes": float(values["MIN"]), "stat": float(sum(values[c] for c in COMPONENTS)),
                     "components": {c: int(values[c]) for c in COMPONENTS}})
    rows.sort(key=lambda r: (r["commence_time"], r["game_id"]), reverse=True)
    if len(rows) < MIN_PRIOR_GAMES:
        raise _Hold("PROPLINE_RECENT_GAMES_INSUFFICIENT", games_found=len(rows), stats_keys=stats_keys)
    latest = {v.upper() for v in rows[0]["team_fields"].values() if v}
    if not team_abbr or team_abbr.upper() not in latest:
        raise _Hold("PLAYER_CURRENT_TEAM_UNVERIFIED", lineup_team=team_abbr[:8],
                    latest_game_team_fields=rows[0]["team_fields"])
    return rows[:MIN_PRIOR_GAMES]


def _already_frozen(
    db: Any, event_id: str, player: str, line: float, *,
    book: str, team: str, person_id: str, lineup_status: str,
    lineup_fetched_at: datetime | None, lineup_since: datetime | None,
) -> dict[str, Any] | None:
    """Recover a previously committed snapshot receipt, or permit a confirmed successor.

    Never rewrite an existing immutable row. A valid existing row is read and
    verified in place; a provisional row can be superseded only by a strictly
    newer confirmed lineup snapshot under the existing transition rules.
    """
    result = (db.table(SNAPSHOT_TABLE)
              .select("*")
              .eq("event_id", event_id).eq("stat_type", STAT_TYPE)
              .eq("player", player).eq("line", line)
              .order("captured_at", desc=True).limit(2).execute())
    rows = getattr(result, "data", None)
    if not isinstance(rows, list):
        raise _Hold("SNAPSHOT_DEDUP_READBACK_INVALID")
    if not rows:
        return None
    if len(rows) > 1 and (
        not isinstance(rows[1], Mapping) or
        _utc(rows[1].get("captured_at")) is None or
        _utc(rows[1].get("captured_at")) == _utc(rows[0].get("captured_at"))
    ):
        prior = rows[0] if isinstance(rows[0], Mapping) else {}
        return {"status": "READBACK_MISMATCH", "source_snapshot_id": prior.get("source_snapshot_id"),
                "event_id": event_id, "player": player, "line": line,
                "snapshot_blockers": list(prior.get("blockers") or []),
                "lineup_status": lineup_status, "availability_basis": None,
                "fingerprint": None}
    prior = rows[0]
    if not isinstance(prior, Mapping):
        return {"status": "READBACK_MISMATCH", "event_id": event_id, "player": player, "line": line,
                "snapshot_blockers": ["SNAPSHOT_ROW_INVALID"], "lineup_status": lineup_status,
                "availability_basis": None, "fingerprint": None}
    role = prior.get("role_status")
    role = role if isinstance(role, Mapping) else {}
    availability = role.get("availability")
    availability = availability if isinstance(availability, Mapping) else {}
    ledger = prior.get("opportunity_ledger")
    ledger = ledger if isinstance(ledger, Mapping) else {}
    quote = ledger.get("quoted_offer")
    quote = quote if isinstance(quote, Mapping) else {}
    prior_at = _utc(prior.get("captured_at"))
    previous_lineup_at = _utc(availability.get("captured_at"))
    previous_since = _utc(availability.get("lineup_since"))
    source_timestamps = prior.get("source_timestamps")
    source_timestamps = source_timestamps if isinstance(source_timestamps, Mapping) else {}
    official_tip = _utc(role.get("official_game_start_utc"))
    official_receipt = role.get("official_tip_receipt")
    official_receipt = official_receipt if isinstance(official_receipt, Mapping) else {}
    schedule_observed_at = _utc(source_timestamps.get("NBA_CDN_SCHEDULE_V2"))
    quote_over = quote.get("over") if isinstance(quote.get("over"), Mapping) else {}
    quote_under = quote.get("under") if isinstance(quote.get("under"), Mapping) else {}
    market_updated = _utc(quote.get("market_last_update"))
    can_refresh = (
        prior.get("hydration_status") == "PASS"
        and prior.get("can_execute") is False
        and prior.get("blockers") == ["PLAYER_AVAILABILITY_RECHECK_REQUIRED"]
        and availability.get("basis") == "PROBABLE_STARTER"
        and availability.get("source") == "PROPLINE_NBA_LINEUPS_V1"
        and str(availability.get("athlete_id") or "") == person_id
        and str(availability.get("event_id") or "") == event_id.removeprefix("NBA:")
        and str(availability.get("team") or "").upper() == team.upper()
        and role.get("official_start_time_source") == OFFICIAL_TIP_SOURCE
        and official_tip is not None and official_tip == _utc(prior.get("event_start_time"))
        and quote.get("provider") == "PROPLINE"
        and quote.get("book") == book
        and quote.get("market_key") == MARKET_KEY
        and quote.get("side") == "OVER"
        and _count(quote.get("line")) == line
        and prior_at is not None
        and previous_lineup_at is not None
        and lineup_fetched_at is not None
        and lineup_since is not None
        and previous_lineup_at <= prior_at < lineup_fetched_at
        and previous_lineup_at < lineup_since <= lineup_fetched_at
        and (previous_since is None or previous_since < lineup_since)
        and lineup_status in {"confirmed", "official"}
    )
    if can_refresh:
        return None

    blockers = list(prior.get("blockers") or [])
    integrity_ok = (
        prior.get("event_id") == event_id
        and prior.get("player") == player
        and prior.get("stat_type") == STAT_TYPE
        and _count(prior.get("line")) == line
        and prior.get("hydration_status") == "PASS"
        and prior.get("can_execute") is False
        and role.get("player_id") == person_id
        and str(role.get("team") or "").upper() == team.upper()
        and role.get("official_game_id") == event_id.removeprefix("NBA:")
        and role.get("official_start_time_source") == OFFICIAL_TIP_SOURCE
        and official_tip is not None and official_tip == _utc(prior.get("event_start_time"))
        and official_receipt.get("verification_status") == "PASS"
        and official_receipt.get("source_kind") == OFFICIAL_TIP_SOURCE_KIND
        and official_receipt.get("event_id") == event_id
        and _utc(official_receipt.get("official_start")) == official_tip
        and official_receipt.get("observed_at") == source_timestamps.get("NBA_CDN_SCHEDULE_V2")
        and official_receipt.get("source") == OFFICIAL_TIP_SOURCE
        and str(availability.get("athlete_id") or "") == person_id
        and str(availability.get("event_id") or "") == event_id.removeprefix("NBA:")
        and str(availability.get("team") or "").upper() == team.upper()
        and isinstance(prior.get("game_log"), list) and len(prior["game_log"]) >= MIN_PRIOR_GAMES
        and isinstance(prior.get("box_score_log"), list) and len(prior["box_score_log"]) >= MIN_PRIOR_GAMES
        and isinstance(prior.get("source_timestamps"), Mapping)
        and prior_at is not None
        and schedule_observed_at is not None and schedule_observed_at <= prior_at
        and _utc(source_timestamps.get("PROPLINE_EVENTS")) is not None
        and _utc(source_timestamps.get("PROPLINE_NBA_LINEUPS")) is not None
        and _utc(source_timestamps.get("PROPLINE_EVENT_ODDS")) is not None
        and _utc(source_timestamps.get("PROPLINE_PLAYER_GAME_LOG")) is not None
        and prior.get("evidence_version") == INTAKE_VERSION
        and ledger.get("status") == "READY"
        and quote.get("provider") == "PROPLINE"
        and quote.get("book") == book
        and quote.get("market_key") == MARKET_KEY
        and quote.get("side") == "OVER"
        and _count(quote.get("line")) == line
        and isinstance(quote.get("over"), Mapping)
        and isinstance(quote.get("under"), Mapping)
        and isinstance(quote_over.get("price_american"), int)
        and not isinstance(quote_over.get("price_american"), bool)
        and abs(quote_over["price_american"]) >= 100
        and isinstance(quote_under.get("price_american"), int)
        and not isinstance(quote_under.get("price_american"), bool)
        and abs(quote_under["price_american"]) >= 100
        and market_updated is not None
        and source_timestamps.get("PROPLINE_ODDS_MARKET_LAST_UPDATE") == quote.get("market_last_update")
    )
    fingerprint = sha256(json.dumps(prior, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest() if integrity_ok else None
    return {
        "status": "READBACK_VERIFIED" if integrity_ok else "READBACK_MISMATCH",
        "source_snapshot_id": prior.get("source_snapshot_id"),
        "fingerprint": fingerprint,
        "event_id": event_id,
        "player": player,
        "line": line,
        "lineup_status": lineup_status,
        "availability_basis": availability.get("basis"),
        "snapshot_blockers": blockers,
        "prior_games": len(prior.get("game_log") or []) if isinstance(prior.get("game_log"), list) else 0,
    }


def _price(outcome: Mapping[str, Any]) -> dict[str, Any]:
    return {"price_american": outcome.get("price"), "player_id": outcome.get("player_id")}


def _freeze(db: Any, *, offer: Mapping[str, Any], game: Mapping[str, Any], team: Mapping[str, Any],
            player: Mapping[str, Any], person_id: str, games: list[dict[str, Any]], tip: datetime,
            book_tip: datetime, event_id: str, receipts: Mapping[str, Mapping[str, Any]],
            now: datetime) -> dict[str, Any]:
    from pick_request_runtime import PickRequestRow, RawPropEvidence, _snapshot_payload, _validate_evidence

    official_game_id = str(game["source_game_id"])
    canonical_event_id = f"NBA:{official_game_id}"
    lineup_at = receipts["lineups"]["fetched_at"]
    official_tip = _utc(game.get("official_start_time_utc"))
    official_source = str(game.get("official_start_time_source") or "").strip()
    schedule_observed_at = _utc(game.get("official_schedule_observed_at"))
    schedule_receipt = game.get("official_schedule_receipt")
    if (official_tip is None or official_tip != tip or official_source != OFFICIAL_TIP_SOURCE
            or schedule_observed_at is None or schedule_observed_at > now
            or not isinstance(schedule_receipt, Mapping)
            or str(schedule_receipt.get("source") or "") != OFFICIAL_TIP_SOURCE
            or _utc(schedule_receipt.get("observed_at")) != schedule_observed_at):
        raise _Hold("OFFICIAL_GAME_START_TIME_UNVERIFIED")
    status = str(player.get("status") or "").strip().lower()
    team_abbr = str(team.get("team_abbr") or "").strip().upper()
    other = next(t for t in game["teams"] if t is not team)
    opponent = str(other.get("team_abbr") or "").strip().upper() or None
    since = _utc(player.get("since"))
    role_ts = since if since is not None and since < tip and since <= now else _utc(lineup_at)
    captured = now.astimezone(timezone.utc).isoformat()
    offer_receipt = {
        "provider": "PROPLINE", "intake_version": INTAKE_VERSION, "propline_event_id": event_id,
        "book": offer["book"], "book_title": offer["book_title"], "market_key": offer["market_key"],
        "market_last_update": offer["market_last_update"], "line": offer["line"],
        "side": "OVER", "direction": "MORE", "over": _price(offer["over"]), "under": _price(offer["under"]),
        "odds_response": dict(receipts["odds"]), "events_response": dict(receipts["events"]),
        "settlement": "OFFICIAL_NBA_FULL_GAME_POINTS", "push_rule": "EXACT_LINE_PUSH",
        "tip_basis": "PROPLINE_BOOK_SCHEDULED_START", "book_scheduled_start_utc": book_tip.isoformat(),
        "official_start_utc": tip.isoformat(), "official_schedule_receipt": dict(schedule_receipt),
        "min_lead_minutes": int(MIN_LEAD.total_seconds() // 60),
    }
    evidence = RawPropEvidence(
        captured_at=captured,
        game_log=[g["stat"] for g in games],
        box_score_log=[{k: g[k] for k in ("date", "game_id", "team", "opponent", "season", "minutes", "components")}
                       for g in games],
        role_status={
            "status": "PROPLINE_LINEUP_" + status.upper() + "_STARTER",
            "role": str(player.get("position") or "").strip() or "STARTER",
            "confirmation_strength": "PROPLINE_LINEUP_" + status.upper(),
            "player_id": person_id, "team": team_abbr, "team_tricode": team_abbr,
            "opponent": opponent, "opponent_tricode": opponent,
            "official_game_id": official_game_id,
            "official_game_start_utc": tip.isoformat(),
            "official_start_time_source": official_source,
            "official_tip_receipt": {
                "verification_status": "PASS",
                "source_kind": OFFICIAL_TIP_SOURCE_KIND,
                "source": official_source,
                "event_id": canonical_event_id,
                "official_game_id": official_game_id,
                "official_start": tip.isoformat(),
                "book_scheduled_start_utc": book_tip.isoformat(),
                "observed_at": schedule_observed_at.isoformat(),
                "schedule_receipt": dict(schedule_receipt),
            },
            "propline_event_id": event_id,
            "availability": {
                "basis": _STARTER_STATUS_BASIS[status], "source": "PROPLINE_NBA_LINEUPS_V1",
                "captured_at": lineup_at, "fresh": True, "athlete_id": person_id,
                "event_id": official_game_id, "team": team_abbr,
                "lineup_status": status, "lineup_since": since.isoformat() if since else None,
                "lineup_response": dict(receipts["lineups"]),
            },
            "source": "PropLine NBA lineups + player game log + event odds",
        },
        role_timestamp=role_ts.isoformat(),
        opportunity_ledger={
            "status": "READY", "stat_type": STAT_TYPE, "stat_source_columns": list(COMPONENTS),
            "composite_method": "SINGLE_STAT_DIRECT", "box_score_alignment": "1:1",
            "l10_minutes": [g["minutes"] for g in games], "game_log_response": dict(receipts["games"]),
            "quoted_offer": offer_receipt,
        },
        source_timestamps={
            "NBA_CDN_SCHEDULE_V2": schedule_observed_at.isoformat(),
            "PROPLINE_EVENTS": receipts["events"]["fetched_at"],
            "PROPLINE_NBA_LINEUPS": lineup_at,
            "PROPLINE_EVENT_ODDS": receipts["odds"]["fetched_at"],
            "PROPLINE_ODDS_MARKET_LAST_UPDATE": offer["market_last_update"],
            "PROPLINE_PLAYER_GAME_LOG": receipts["games"]["fetched_at"],
        },
        evidence_version=INTAKE_VERSION,
        rate_provenance="PROPLINE_PLAYER_GAME_LOG_L10_PLAYED_GAMES",
    )
    row = PickRequestRow(
        row_key=f"propline:{event_id}:{offer['player']}:{STAT_TYPE}:{offer['line']}",
        event_id=canonical_event_id, event_start_time=tip.isoformat(), sport=SPORT,
        player=offer["player"], stat_type=STAT_TYPE, line=float(offer["line"]), direction="MORE",
        evidence=evidence, source_type="NORMALIZED", platform=f"PROPLINE:{offer['book']}",
        opponent=opponent, source_capture_timestamp=captured,
    )
    normalized = _validate_evidence(row, STAT_TYPE)
    snapshot_id, fingerprint, snapshot = _snapshot_payload(row, normalized)
    db.table(SNAPSHOT_TABLE).upsert(snapshot, on_conflict="source_snapshot_id").execute()
    back = (db.table(SNAPSHOT_TABLE)
            .select("*")
            .eq("source_snapshot_id", snapshot_id).limit(1).execute())
    rows = getattr(back, "data", None) or []
    stored = rows[0] if rows and isinstance(rows[0], Mapping) else {}
    stored_offer = (stored.get("opportunity_ledger") or {}).get("quoted_offer") if isinstance(stored.get("opportunity_ledger"), Mapping) else None
    matches = (
        stored.get("source_snapshot_id") == snapshot_id
        and stored.get("event_id") == canonical_event_id and stored.get("player") == offer["player"]
        and stored.get("stat_type") == STAT_TYPE and _count(stored.get("line")) == float(offer["line"])
        and _utc(stored.get("captured_at")) == _utc(snapshot.get("captured_at"))
        and _utc(stored.get("event_start_time")) == _utc(snapshot.get("event_start_time"))
        and stored.get("role_status") == snapshot.get("role_status")
        # Compare instants: Postgres drops trailing zeros of the microseconds.
        and _utc(stored.get("role_timestamp")) is not None
        and _utc(stored.get("role_timestamp")) == _utc(snapshot.get("role_timestamp"))
        and stored.get("game_log") == snapshot.get("game_log")
        and stored.get("box_score_log") == snapshot.get("box_score_log")
        and stored.get("source_timestamps") == snapshot.get("source_timestamps")
        and stored.get("evidence_version") == snapshot.get("evidence_version")
        and stored.get("rate_provenance") == snapshot.get("rate_provenance")
        and stored.get("opportunity_ledger") == snapshot.get("opportunity_ledger")
        and stored.get("blockers") == snapshot.get("blockers")
        and stored.get("hydration_status") == "PASS"
        and stored.get("can_execute") is False
        and isinstance(stored_offer, Mapping) and stored_offer.get("book") == offer["book"]
        and stored_offer.get("side") == "OVER" and stored_offer.get("market_last_update") == offer["market_last_update"]
    )
    verified_fingerprint = (
        sha256(json.dumps(stored, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
        if matches else None
    )
    return {
        "status": "READBACK_VERIFIED" if matches else "READBACK_MISMATCH",
        "source_snapshot_id": snapshot_id, "fingerprint": verified_fingerprint,
        "event_id": canonical_event_id, "propline_event_id": event_id, "tip": tip.isoformat(),
        "player": offer["player"], "nba_person_id": person_id, "team": team_abbr, "opponent": opponent,
        "book": offer["book"], "side": "OVER", "line": offer["line"],
        "price_american": offer["over"].get("price"), "market_last_update": offer["market_last_update"],
        "lineup_status": status, "availability_basis": _STARTER_STATUS_BASIS[status],
        "snapshot_blockers": list(stored.get("blockers") or snapshot.get("blockers") or []),
        "prior_games": len(games), "minutes_before_tip": round((tip - now).total_seconds() / 60.0, 1),
    }


def capture_nba_points_offer(
    db: Any,
    *,
    permit: PropLineSourceUsePermit | None = None,
    fetch: _probe.Fetch = _probe._http_fetch,
    official_http_get: Callable[..., Any] | None = None,
    environ: Mapping[str, str] = os.environ,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    log: Callable[[str], None] | None = None,
    event_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Visit eligible games within existing shared caps, selecting at most one confirmed offer.

    ``event_ids`` limits the visit to those PropLine events; every rule still applies.
    """
    out: dict[str, Any] = {"intake": INTAKE_VERSION, "sport": SPORT, "stat_type": STAT_TYPE,
                           "market_key": MARKET_KEY, "can_execute": False, "holds": [], "game_outcomes": []}
    try:
        if not source_use_authorized(SOURCE_USE_PERMIT if permit is None else permit):
            raise _Hold("PROPLINE_NBA_PROP_SOURCE_USE_NOT_AUTHORIZED")
        key = str(environ.get(_probe.KEY_ENV) or "").strip()
        if not key:
            raise _Hold("PROPLINE_KEY_MISSING")
        now = clock().astimezone(timezone.utc)
        events, events_receipt = _get_json(EVENTS_URL, {}, key, fetch, clock, "EVENTS")
        upcoming = _upcoming_events(events, now)
        if event_ids is not None:
            upcoming = [event for event in upcoming if event[1] in event_ids]
        out["upcoming_events"] = len(upcoming)
        if not upcoming:
            raise _Hold("NO_UPCOMING_NBA_EVENT")
        slate = _probe._fetch_slate(key, fetch, clock)
        if slate.get("status") != 200:
            raise _Hold(f"PROPLINE_LINEUPS_HTTP_{slate.get('status')}")
        lineups = json.loads(slate["body"])
        games = lineups.get("games") if isinstance(lineups, Mapping) else None
        if not isinstance(games, list):
            raise _Hold("PROPLINE_LINEUPS_SHAPE_UNRECOGNIZED", top_level_keys=_keys(lineups))
        lineup_receipt = {"sha256": sha256(slate["body"]).hexdigest(), "bytes": len(slate["body"]),
                          "http_date": slate.get("source_http_date"), "fetched_at": slate["fetched_at"]}
        schedule_lookup = _official_schedule_lookup(
            http_get=official_http_get or httpx.get, clock=clock,
        )
        # Prioritize games whose already-fetched lineup lists an exact confirmed
        # starter, placing unserved confirmed games ahead of already-served
        # confirmed games so simultaneous near-tip games cannot starve within
        # the same hour. Remaining games likewise visit unserved events first.
        confirmed_served, any_served = _persisted_event_coverage(db, games, upcoming)
        confirmed_all = [item for item in upcoming if _lineup_has_confirmed_starter(games, item[1])]
        confirmed_ids = {item[1] for item in confirmed_all}
        remaining_all = [item for item in upcoming if item[1] not in confirmed_ids]
        unserved_confirmed = [item for item in confirmed_all if item[1] not in confirmed_served]
        served_confirmed = [item for item in confirmed_all if item[1] in confirmed_served]
        unserved_remaining = [item for item in remaining_all if item[1] not in any_served]
        served_remaining = [item for item in remaining_all if item[1] in any_served]
        confirmed_offset, unserved_confirmed = _hourly_rotation(unserved_confirmed, now)
        _served_confirmed_offset, served_confirmed = _hourly_rotation(served_confirmed, now)
        remaining_offset, unserved_remaining = _hourly_rotation(unserved_remaining, now)
        _served_remaining_offset, served_remaining = _hourly_rotation(served_remaining, now)
        confirmed_events = unserved_confirmed + served_confirmed
        remaining_events = unserved_remaining + served_remaining
        ordered_upcoming = confirmed_events + remaining_events
        out["rotation"] = {
            "basis": "HOURLY_DETERMINISTIC",
            "hour_index": int(now.timestamp() // ROTATION_SECONDS),
            "confirmed_starter_event_count": len(confirmed_events),
            "confirmed_offset": confirmed_offset,
            "remaining_offset": remaining_offset,
            "visit_order": [event_id for _tip, event_id, _event in ordered_upcoming],
        }
        odds_calls = game_log_calls = 0
        selected_confirmed = False
        for index, (tip, event_id, _event) in enumerate(ordered_upcoming):
            game_outcome = {"event_id": None, "propline_event_id": event_id,
                            "status": "NOT_ATTEMPTED"}
            out["game_outcomes"].append(game_outcome)
            skip_reason = (
                "PASS_REQUEST_BUDGET_EXHAUSTED"
                if odds_calls >= MAX_ODDS_CALLS or game_log_calls >= MAX_GAME_LOG_CALLS
                else "CONFIRMED_OFFER_ALREADY_SELECTED" if selected_confirmed else None
            )
            try:
                game = _lineup_game(games, event_id, tip, schedule_lookup=schedule_lookup)
            except _Hold as hold:
                if skip_reason:
                    game_outcome.update(reason=skip_reason, identity_hold=hold.code)
                else:
                    game_outcome.update(status="HELD", reason=hold.code)
                    out["holds"].append({"propline_event_id": event_id, "code": hold.code, **hold.detail})
                continue
            game_outcome["event_id"] = f"NBA:{game['source_game_id']}"
            official_tip = _utc(game.get("official_start_time_utc"))
            if official_tip is None:
                game_outcome.update(status="HELD", reason="OFFICIAL_GAME_START_TIME_UNVERIFIED")
                out["holds"].append({"propline_event_id": event_id, "code": "OFFICIAL_GAME_START_TIME_UNVERIFIED"})
                continue
            # Evidence only, from the response already in hand; it never affects the offer below.
            out.setdefault("lineup_evidence", []).append(
                _lineups.record_lineup(db, slate=slate, game=game, now=clock().astimezone(timezone.utc)))
            if skip_reason:
                game_outcome["reason"] = skip_reason
                continue
            if clock().astimezone(timezone.utc) + MIN_LEAD >= official_tip:
                game_outcome.update(status="HELD", reason="EVENT_TOO_CLOSE_TO_OFFICIAL_TIP")
                continue
            # Reserve a history attempt for a later event when it can still get
            # its own odds request. The total allowances remain unchanged.
            history_ceiling = MAX_GAME_LOG_CALLS
            if odds_calls + 1 < MAX_ODDS_CALLS:
                for later_tip, later_id, _later_event in ordered_upcoming[index + 1:]:
                    try:
                        later_game = _lineup_game(games, later_id, later_tip, schedule_lookup=schedule_lookup)
                        later_official_tip = _utc(later_game.get("official_start_time_utc"))
                    except _Hold:
                        continue
                    if later_official_tip is None or clock().astimezone(timezone.utc) + MIN_LEAD >= later_official_tip:
                        continue
                    history_ceiling = max(game_log_calls + 1, MAX_GAME_LOG_CALLS - 1)
                    break
            game_outcome.update(status="HELD", reason="NO_NEW_OFFER_FROZEN")
            try:
                odds_calls += 1
                odds, odds_receipt = _get_json(ODDS_URL.format(event_id=event_id), {"markets": MARKET_KEY},
                                               key, fetch, clock, "ODDS")
                ambiguous: list[dict[str, Any]] = []
                offers = _two_sided_offers(odds, event_id, tip, _utc(odds_receipt["fetched_at"]), ambiguous)
            except _Hold as hold:
                game_outcome["reason"] = hold.code
                out["holds"].append({"propline_event_id": event_id, "code": hold.code, **hold.detail})
                continue
            # Evidence only: every offer in this response, which the one snapshot below cannot hold.
            if offers or ambiguous:
                out.setdefault("offer_boards", []).append(_board.record_board(
                    db, game=game, offers=offers, resolve=lambda offer, game=game: _lineup_player(game, offer),
                    odds_receipt=odds_receipt, lineup_receipt=lineup_receipt, ambiguous=ambiguous,
                    now=clock().astimezone(timezone.utc)))
            if not offers:
                game_outcome["reason"] = "NO_TWO_SIDED_POINTS_OFFER"
                out["holds"].append({"propline_event_id": event_id, "code": "NO_TWO_SIDED_POINTS_OFFER",
                                     "books": len(odds.get("bookmakers") or []), "ambiguous": len(ambiguous)})
                continue
            for offer in _confirmed_first_offers(game, offers):
                if game_log_calls >= history_ceiling:
                    break
                try:
                    team, player, person_id = _lineup_player(game, offer)
                    if _name_key(player.get("player_name")) != _name_key(offer["player"]):
                        # One player, one name: snapshots use the lineup's spelling.
                        offer = {**offer, "player": str(player["player_name"]).strip()}
                    existing_capture = _already_frozen(
                        db, f"NBA:{game['source_game_id']}", offer["player"], float(offer["line"]),
                        book=offer["book"], team=str(team.get("team_abbr") or ""),
                        person_id=person_id, lineup_status=str(player.get("status") or "").strip().lower(),
                        lineup_fetched_at=_utc(lineup_receipt["fetched_at"]),
                        lineup_since=_utc(player.get("since")),
                    )
                    if existing_capture is not None and existing_capture["status"] != "READBACK_VERIFIED":
                        # The stored row is not this offer (for example another book's
                        # quote of the same line). Leave it alone and try the next offer.
                        game_outcome.update(status=existing_capture["status"], reason="EXISTING_SNAPSHOT_MISMATCH")
                        out.setdefault("capture", existing_capture)
                        continue
                    if existing_capture is not None:
                        game_outcome.update(status=existing_capture["status"], reason="EXISTING_SNAPSHOT_RECOVERED")
                        out["capture"] = existing_capture
                        selected_confirmed = (
                            existing_capture.get("lineup_status") == "confirmed"
                            and existing_capture.get("availability_basis") == "CONFIRMED_STARTER"
                            and existing_capture.get("snapshot_blockers") == []
                        )
                        break
                    game_log_calls += 1
                    payload, games_receipt = _get_json(
                        GAMES_URL.format(player=quote(offer["player"], safe="")), {"limit": GAME_LOG_LIMIT},
                        key, fetch, clock, "GAME_LOG")
                    recent = _recent_games(payload, offer["player"], str(team.get("team_abbr") or ""), official_tip)
                    if clock().astimezone(timezone.utc) + MIN_LEAD >= official_tip:
                        raise _Hold("EVENT_TOO_CLOSE_TO_OFFICIAL_TIP")
                    capture = _freeze(
                        db, offer=offer, game=game, team=team, player=player, person_id=person_id,
                        games=recent, tip=official_tip, book_tip=tip, event_id=event_id,
                        receipts={"events": events_receipt, "lineups": lineup_receipt,
                                  "odds": odds_receipt, "games": games_receipt},
                        now=clock().astimezone(timezone.utc))
                    confirmed = (
                        capture["status"] == "READBACK_VERIFIED"
                        # Match the existing exact-snapshot scorer's strict label.
                        and capture["lineup_status"] == "confirmed"
                        and capture["availability_basis"] == "CONFIRMED_STARTER"
                        and capture["snapshot_blockers"] == []
                    )
                    game_outcome.update(
                        status=capture["status"], reason=capture["availability_basis"],
                        source_snapshot_id=capture["source_snapshot_id"],
                    )
                    if confirmed or out.get("capture", {}).get("status") != "READBACK_VERIFIED":
                        out["capture"] = capture
                    selected_confirmed = confirmed
                    break
                except _Hold as hold:
                    game_outcome["reason"] = hold.code
                    out["holds"].append({"propline_event_id": event_id, "player": offer["player"][:48],
                                         "code": hold.code, **hold.detail})
                except ValueError as exc:  # the V17 evidence validator's typed rejection
                    out["holds"].append({"propline_event_id": event_id, "player": offer["player"][:48],
                                         "code": f"EVIDENCE_REJECTED:{str(exc)[:80]}"})
        out["status"] = out.get("capture", {}).get("status", "NO_OFFER_FROZEN")
    except _Hold as hold:
        out["status"] = hold.code
        out.update(hold.detail)
    except Exception as exc:  # a source or write failure never reaches the caller
        out["status"] = f"INTAKE_ERROR_{type(exc).__name__}"
    finally:
        out["holds"] = out["holds"][:12]
        try:
            serialized = json.dumps(out, sort_keys=True, default=str)
        except Exception:
            serialized = '{"status":"INTAKE_RESULT_SERIALIZATION_FAILED"}'
        try:
            (log or _log.warning)(f"{LOG_PREFIX} {serialized}")
        except Exception:
            pass
    return out


__all__ = ["CAN_EXECUTE", "INTAKE_VERSION", "LOG_PREFIX", "MARKET_KEY", "PropLineSourceUsePermit",
           "SOURCE_USE_PERMIT", "capture_nba_points_offer", "source_use_authorized"]
