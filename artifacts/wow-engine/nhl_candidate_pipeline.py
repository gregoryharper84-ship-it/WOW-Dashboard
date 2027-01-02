"""NHL regular-season historical reconstruction and governed D1 candidate fitting.

This lane uses first-party NHL schedule/result data only. Features are rebuilt
chronologically from prior settled games; sportsbook prices are never model
features. Reconstructed rows are explicitly marked historical reconstruction,
not immutable archived pregame observations, so outputs remain CANDIDATE-only
until independent source review and prospective evidence are complete.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from typing import Any, Iterable, Mapping, Sequence

import requests

from v17.binary_candidate_lifecycle import BinaryCandidate, BinaryTrainingRow, train_binary_candidate
from v17.model_source_entitlements import source_readiness
from v17.nhl_provenance import (
    SOURCE_PAYLOAD_HASH_SCOPE,
    SOURCE_PROVENANCE_VERSION,
    provenance_envelope_hash,
)

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
SOURCE_ID = "NHL_PUBLIC_WEB_API"
MODEL_FAMILY = "NHL_REGULAR_SEASON_LOGISTIC_V1"
FEATURE_SCHEMA_VERSION = "NHL_REGULAR_SEASON_FEATURES_V1"
FEATURE_RECONSTRUCTION_VERSION = "NHL_PRIOR_SETTLED_RECONSTRUCTION_V1"
BASE_URL = "https://api-web.nhle.com/v1/club-schedule-season/{team}/{season_id}"
MIN_PRIOR_GAMES = 5
ELO_K = 20.0
ELO_INITIAL = 1500.0
RECENT_WINDOW = 10

BASE_TEAMS = (
    "ANA", "BOS", "BUF", "CAR", "CBJ", "CGY", "CHI", "COL", "DAL", "DET",
    "EDM", "FLA", "LAK", "MIN", "MTL", "NJD", "NSH", "NYI", "NYR", "OTT",
    "PHI", "PIT", "SEA", "SJS", "STL", "TBL", "TOR", "VAN", "VGK", "WPG", "WSH",
)
TEAM_ABBREVIATIONS = tuple(sorted(set(BASE_TEAMS + ("ARI", "UTA"))))

FEATURE_NAMES = (
    "elo_delta",
    "win_pct_l10_delta",
    "goal_diff_l10_delta",
    "goals_for_l10_delta",
    "goals_against_l10_delta",
    "season_win_pct_delta",
    "rest_days_delta",
    "home_back_to_back",
    "away_back_to_back",
    "neutral_site",
)


class NHLCandidateError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class NHLGame:
    game_id: str
    season_id: int
    event_start_time: str
    home_team: str
    away_team: str
    home_score: int
    away_score: int
    neutral_site: bool
    source_uri: str
    source_retrieved_at: str
    source_payload_sha256: str
    game_type: int = 2
    game_state: str = "FINAL"
    historical_reconstruction: bool = True
    can_execute: bool = False
    # Preserve the raw upstream value so re-ingest can reject coerced evidence.
    # It is metadata, not part of the game's identity or hash.
    neutral_site_evidence: Any = field(default=None, compare=False)


@dataclass
class _TeamState:
    elo: float
    wins: int
    games: int
    recent: deque[tuple[int, int, int]]
    last_start: datetime | None
    history_hash: str


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: Any) -> datetime:
    """Parse an aware ISO timestamp and normalize it to UTC."""
    parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise NHLCandidateError("NHL_EVENT_TIME_INVALID", str(value))
    return parsed.astimezone(timezone.utc)


def _hash_payload(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()


def _exact_nonneg_int(value: Any) -> int | None:
    """Accept only exact non-negative integer scores; never truncate fractions."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return None
    text = str(value or "").strip()
    # Require ASCII digits: Unicode Nd (e.g. "²") can pass isdigit() while int()
    # raises, and other Nd forms can convert silently to a different numeral.
    if not text or not text.isascii() or not text.isdigit():
        return None
    try:
        return int(text)
    except ValueError:
        return None


def season_id(start_year: int) -> int:
    """Encode an NHL season as the official YYYYZZZZ integer label."""
    year = int(start_year)
    if year < 2000 or year > 2100:
        raise ValueError("invalid NHL season start year")
    return int(f"{year}{year + 1}")


def teams_for_start_year(start_year: int) -> tuple[str, ...]:
    """Return the exact active-team universe for modern training seasons.

    Arizona played through 2023-24; Utah begins with 2024-25. This prevents the
    same franchise history from being requested under both abbreviations in the
    same season and makes season membership auditable.
    """
    year = int(start_year)
    teams = set(BASE_TEAMS)
    if year <= 2023:
        teams.add("ARI")
    else:
        teams.add("UTA")
    if year < 2021:
        teams.discard("SEA")
    return tuple(sorted(teams))


def normalize_game(
    raw: Mapping[str, Any],
    *,
    source_uri: str,
    retrieved_at: str,
    strict: bool = False,
) -> NHLGame | None:
    """Normalize one official game.

    Non-strict mode preserves the training acquisition behavior of dropping
    malformed rows. Strict mode is used by append-only re-ingest so an eligible
    game cannot disappear before reconciliation.
    """
    def _drop(code: str, detail: str = "") -> None:
        """Raise in strict re-ingest; otherwise drop the malformed row."""
        if strict:
            raise NHLCandidateError(code, detail)
        return None

    raw_game_type = raw.get("gameType")
    if raw_game_type in (None, ""):
        return _drop("NHL_SOURCE_GAME_TYPE_INVALID", "gameType")
    game_type = _exact_nonneg_int(raw_game_type)
    if game_type is None:
        return _drop("NHL_SOURCE_GAME_TYPE_INVALID", "gameType")
    game_state = str(raw.get("gameState") or "").strip().upper()
    if game_type != 2:
        return None
    if not game_state:
        return _drop("NHL_SOURCE_GAME_STATE_UNVERIFIED", "gameState")
    if game_state not in {"FINAL", "OFF"}:
        if game_state not in UNSETTLED_SCHEDULE_STATES:
            return _drop("NHL_SOURCE_GAME_STATE_UNVERIFIED", game_state)
        return None
    home = raw.get("homeTeam")
    away = raw.get("awayTeam")
    if not isinstance(home, Mapping) or not isinstance(away, Mapping):
        return _drop("NHL_SOURCE_TEAM_IDENTITY_INVALID", "team")
    game_id = str(raw.get("id") or "").strip()
    start = str(raw.get("startTimeUTC") or "").strip()
    home_abbrev = str(home.get("abbrev") or "").strip().upper()
    away_abbrev = str(away.get("abbrev") or "").strip().upper()
    hs = home.get("score")
    aws = away.get("score")
    raw_season = raw.get("season")
    if not game_id or not start or not home_abbrev or not away_abbrev or raw_season is None:
        return _drop("NHL_SOURCE_EVENT_INVALID", "identity")
    if hs is None or aws is None:
        return _drop("NHL_SOURCE_SCORE_INVALID", "score")
    try:
        start_utc = _aware(start)
    except (NHLCandidateError, ValueError):
        # _aware raises NHLCandidateError for naive timestamps and ValueError
        # for malformed ones; both are invalid start evidence. Non-strict mode
        # drops the row, strict re-ingest fails closed as a typed block.
        return _drop("NHL_SOURCE_EVENT_TIME_INVALID", "startTimeUTC")
    home_score = _exact_nonneg_int(hs)
    away_score = _exact_nonneg_int(aws)
    if home_score is None or away_score is None:
        return _drop("NHL_SOURCE_SCORE_INVALID", "score")
    parsed_season = _exact_nonneg_int(raw_season)
    if parsed_season is None:
        return _drop("NHL_SOURCE_SEASON_IDENTITY_INVALID", "season")
    if home_score == away_score:
        return _drop("NHL_SOURCE_SCORE_INVALID", "tie")
    return NHLGame(
        game_id=game_id,
        season_id=parsed_season,
        event_start_time=start_utc.isoformat(),
        home_team=home_abbrev,
        away_team=away_abbrev,
        home_score=home_score,
        away_score=away_score,
        neutral_site=bool(raw.get("neutralSite", False)),
        neutral_site_evidence=raw.get("neutralSite"),
        game_type=game_type,
        game_state=game_state,
        source_uri=source_uri,
        source_retrieved_at=retrieved_at,
        source_payload_sha256=_hash_payload(raw),
    )


SETTLED_SCHEDULE_STATES = frozenset({"FINAL", "OFF"})
UNSETTLED_SCHEDULE_STATES = frozenset({"FUT", "PRE", "SCHED", "LIVE", "CRIT"})
_SCHEDULE_IDENTITY_KEYS = ("official_event_id", "event_start_time", "game_type")


def merge_equivalent_schedule_events(
    existing: Mapping[str, Any],
    incoming: Mapping[str, Any],
) -> dict[str, Any]:
    """Reconcile two club-schedule views of one official event.

    Official NHL snapshots may report the same completed game as FINAL and later
    as OFF. That lifecycle change is not an identity conflict. Any other field
    mismatch remains fail-closed as ``NHL_DUPLICATE_GAME_CONFLICT``.
    """
    if dict(existing) == dict(incoming):
        return dict(incoming)
    prior_state = str(existing.get("game_state") or "")
    incoming_state = str(incoming.get("game_state") or "")
    equivalent_settlement = (
        prior_state in SETTLED_SCHEDULE_STATES
        and incoming_state in SETTLED_SCHEDULE_STATES
        and all(
            existing.get(key) == incoming.get(key) for key in _SCHEDULE_IDENTITY_KEYS
        )
    )
    if not equivalent_settlement:
        raise NHLCandidateError(
            "NHL_DUPLICATE_GAME_CONFLICT",
            str(incoming.get("official_event_id") or existing.get("official_event_id") or ""),
        )
    return {
        **dict(incoming),
        "game_state": (
            "OFF" if "OFF" in (prior_state, incoming_state) else "FINAL"
        ),
    }


def _fetch_team_season_schedule_body(
    team: str,
    start_year: int,
    *,
    session: Any = requests,
    timeout: int = 20,
) -> tuple[str, str, list[Any]]:
    """Fetch one club-season schedule payload; shared by settled and coverage paths."""
    readiness = source_readiness(SOURCE_ID)
    if not readiness.ready_for_candidate_training:
        raise NHLCandidateError("NHL_SOURCE_NOT_READY", ",".join(readiness.blockers))
    sid = season_id(start_year)
    abbr = str(team or "").strip().upper()
    if abbr not in TEAM_ABBREVIATIONS:
        raise NHLCandidateError("NHL_TEAM_UNSUPPORTED", abbr)
    if abbr not in teams_for_start_year(start_year):
        raise NHLCandidateError("NHL_TEAM_NOT_ACTIVE_IN_SEASON", f"{abbr}:{start_year}")
    url = BASE_URL.format(team=abbr, season_id=sid)
    try:
        response = session.get(url, timeout=timeout, headers={"User-Agent": "WOW-V17-Model-Research/1.0"})
    except Exception as exc:  # noqa: BLE001
        raise NHLCandidateError("NHL_SOURCE_TRANSPORT_FAILED", type(exc).__name__) from exc
    if response.status_code == 429:
        raise NHLCandidateError("NHL_SOURCE_RATE_LIMITED", abbr)
    if response.status_code != 200:
        raise NHLCandidateError(f"NHL_SOURCE_HTTP_{response.status_code}", abbr)
    try:
        body = response.json()
    except Exception as exc:  # noqa: BLE001
        raise NHLCandidateError("NHL_SOURCE_RESPONSE_INVALID", type(exc).__name__) from exc
    games = body.get("games") if isinstance(body, Mapping) else None
    if not isinstance(games, list):
        raise NHLCandidateError("NHL_SOURCE_SCHEMA_DRIFT", "games array missing")
    return url, _utcnow().isoformat(), games


def normalize_schedule_event(
    raw: Mapping[str, Any],
    *,
    strict: bool = False,
) -> dict[str, Any] | None:
    """Normalize one regular-season schedule row, including unsettled states."""
    def _drop(code: str, detail: str = "") -> None:
        if strict:
            raise NHLCandidateError(code, detail)
        return None

    raw_game_type = raw.get("gameType")
    if raw_game_type in (None, ""):
        return _drop("NHL_SOURCE_GAME_TYPE_INVALID", "gameType")
    game_type = _exact_nonneg_int(raw_game_type)
    if game_type is None:
        return _drop("NHL_SOURCE_GAME_TYPE_INVALID", "gameType")
    if game_type != 2:
        return None
    game_state = str(raw.get("gameState") or "").strip().upper()
    if not game_state:
        return _drop("NHL_SOURCE_GAME_STATE_UNVERIFIED", "gameState")
    if game_state not in SETTLED_SCHEDULE_STATES | UNSETTLED_SCHEDULE_STATES:
        return _drop("NHL_SOURCE_GAME_STATE_UNVERIFIED", game_state)
    game_id = str(raw.get("id") or "").strip()
    start = str(raw.get("startTimeUTC") or "").strip()
    if not game_id or not start:
        return _drop("NHL_SOURCE_EVENT_INVALID", "identity")
    try:
        start_utc = _aware(start)
    except (NHLCandidateError, ValueError):
        return _drop("NHL_SOURCE_EVENT_TIME_INVALID", "startTimeUTC")
    return {
        "official_event_id": game_id,
        "event_start_time": start_utc.isoformat(),
        "game_state": game_state,
        "game_type": game_type,
    }


def fetch_team_season_games(
    team: str,
    start_year: int,
    *,
    session: Any = requests,
    timeout: int = 20,
    strict: bool = False,
) -> list[NHLGame]:
    """Fetch and normalize one team's settled regular-season games for a season."""
    url, retrieved_at, games = _fetch_team_season_schedule_body(
        team, start_year, session=session, timeout=timeout
    )
    normalized: list[NHLGame] = []
    for raw in games:
        if not isinstance(raw, Mapping):
            if strict:
                raise NHLCandidateError("NHL_SOURCE_EVENT_INVALID", "non-object game")
            continue
        game = normalize_game(
            raw,
            source_uri=url,
            retrieved_at=retrieved_at,
            strict=strict,
        )
        if game is not None:
            normalized.append(game)
    expected_sid = season_id(start_year)
    mismatched = [game.game_id for game in normalized if game.season_id != expected_sid]
    if mismatched:
        raise NHLCandidateError("NHL_SOURCE_SEASON_IDENTITY_DRIFT", mismatched[0])
    return normalized


def fetch_team_season_schedule_events(
    team: str,
    start_year: int,
    *,
    session: Any = requests,
    timeout: int = 20,
    strict: bool = False,
) -> tuple[list[dict[str, Any]], str]:
    """Fetch settled and unsettled regular-season schedule events for one club."""
    _url, retrieved_at, games = _fetch_team_season_schedule_body(
        team, start_year, session=session, timeout=timeout
    )
    normalized: list[dict[str, Any]] = []
    for raw in games:
        if not isinstance(raw, Mapping):
            if strict:
                raise NHLCandidateError("NHL_SOURCE_EVENT_INVALID", "non-object game")
            continue
        event = normalize_schedule_event(raw, strict=strict)
        if event is not None:
            normalized.append(event)
    return normalized, retrieved_at


def fetch_season_schedule_events(
    start_year: int,
    *,
    teams: Sequence[str] | None = None,
    session: Any = requests,
    strict: bool = False,
) -> tuple[list[dict[str, Any]], str]:
    """Acquire deduplicated season schedule events including unsettled games."""
    by_id: dict[str, dict[str, Any]] = {}
    retrieved_at = _utcnow().isoformat()
    season_teams = tuple(teams) if teams is not None else teams_for_start_year(start_year)
    for team in season_teams:
        events, stamp = fetch_team_season_schedule_events(
            team, start_year, session=session, strict=strict
        )
        retrieved_at = stamp
        for event in events:
            event_id = event["official_event_id"]
            existing = by_id.get(event_id)
            if existing is not None:
                by_id[event_id] = merge_equivalent_schedule_events(existing, event)
            else:
                by_id[event_id] = event
    ordered = sorted(
        by_id.values(),
        key=lambda row: (row["event_start_time"], row["official_event_id"]),
    )
    return ordered, retrieved_at


def fetch_season_reingest_corpus(
    start_year: int,
    *,
    teams: Sequence[str] | None = None,
    session: Any = requests,
    strict: bool = False,
) -> tuple[list[NHLGame], list[dict[str, Any]], str]:
    """One-pass season acquisition for settled games plus schedule coverage."""
    settled_by_id: dict[str, NHLGame] = {}
    schedule_by_id: dict[str, dict[str, Any]] = {}
    neutral_by_id: dict[str, bool] = {}
    retrieved_at = _utcnow().isoformat()
    season_teams = tuple(teams) if teams is not None else teams_for_start_year(start_year)
    for team in season_teams:
        url, stamp, games = _fetch_team_season_schedule_body(
            team, start_year, session=session
        )
        retrieved_at = stamp
        for raw in games:
            if not isinstance(raw, Mapping):
                if strict:
                    raise NHLCandidateError("NHL_SOURCE_EVENT_INVALID", "non-object game")
                continue
            event = normalize_schedule_event(raw, strict=strict)
            if event is not None:
                event_id = event["official_event_id"]
                existing_event = schedule_by_id.get(event_id)
                if existing_event is not None:
                    incoming_neutral = raw.get("neutralSite")
                    prior_neutral = neutral_by_id.get(event_id)
                    if (
                        type(incoming_neutral) is bool
                        and type(prior_neutral) is bool
                        and incoming_neutral != prior_neutral
                    ):
                        raise NHLCandidateError("NHL_DUPLICATE_GAME_CONFLICT", event_id)
                    event = merge_equivalent_schedule_events(existing_event, event)
                else:
                    if type(raw.get("neutralSite")) is bool:
                        neutral_by_id[event_id] = raw["neutralSite"]
                schedule_by_id[event_id] = event
            game = normalize_game(
                raw,
                source_uri=url,
                retrieved_at=stamp,
                strict=strict,
            )
            if game is None:
                continue
            current = settled_by_id.get(game.game_id)
            if current is not None:
                identity = (
                    game.season_id,
                    game.event_start_time,
                    game.home_team,
                    game.away_team,
                    game.home_score,
                    game.away_score,
                    game.neutral_site,
                )
                other = (
                    current.season_id,
                    current.event_start_time,
                    current.home_team,
                    current.away_team,
                    current.home_score,
                    current.away_score,
                    current.neutral_site,
                )
                if identity != other:
                    raise NHLCandidateError("NHL_DUPLICATE_GAME_CONFLICT", game.game_id)
                continue
            settled_by_id[game.game_id] = game
    settled = sorted(
        settled_by_id.values(), key=lambda row: (row.event_start_time, row.game_id)
    )
    schedule_events = sorted(
        schedule_by_id.values(),
        key=lambda row: (row["event_start_time"], row["official_event_id"]),
    )
    return settled, schedule_events, retrieved_at


def fetch_historical_games(
    start_years: Iterable[int],
    *,
    teams: Sequence[str] | None = None,
    session: Any = requests,
    strict: bool = False,
) -> list[NHLGame]:
    """Acquire the deduplicated chronological training corpus across seasons."""
    by_id: dict[str, NHLGame] = {}
    explicit_teams = tuple(teams) if teams is not None else None
    for year in sorted({int(v) for v in start_years}):
        season_teams = explicit_teams or teams_for_start_year(year)
        for team in season_teams:
            for game in fetch_team_season_games(
                team, year, session=session, strict=strict
            ):
                current = by_id.get(game.game_id)
                if current is not None:
                    identity = (
                        game.season_id,
                        game.event_start_time,
                        game.home_team,
                        game.away_team,
                        game.home_score,
                        game.away_score,
                    )
                    other = (
                        current.season_id,
                        current.event_start_time,
                        current.home_team,
                        current.away_team,
                        current.home_score,
                        current.away_score,
                    )
                    if identity != other:
                        raise NHLCandidateError("NHL_DUPLICATE_GAME_CONFLICT", game.game_id)
                    continue
                by_id[game.game_id] = game
    return sorted(by_id.values(), key=lambda row: (row.event_start_time, row.game_id))


def _state(team: str, season: int) -> _TeamState:
    seed = _hash_payload({"team": team, "season": season, "version": FEATURE_RECONSTRUCTION_VERSION})
    return _TeamState(
        elo=ELO_INITIAL,
        wins=0,
        games=0,
        recent=deque(maxlen=RECENT_WINDOW),
        last_start=None,
        history_hash=seed,
    )


def _recent_metrics(state: _TeamState) -> tuple[float, float, float, float]:
    """Derive recent win rate and scoring differentials from prior games only."""
    if not state.recent:
        raise NHLCandidateError("NHL_RECENT_HISTORY_EMPTY", "prior games required")
    n = len(state.recent)
    wins = sum(item[0] for item in state.recent)
    goals_for = sum(item[1] for item in state.recent)
    goals_against = sum(item[2] for item in state.recent)
    return wins / n, (goals_for - goals_against) / n, goals_for / n, goals_against / n


def _rest_days(state: _TeamState, start: datetime) -> float:
    """Compute capped rest days from the team's previous game start."""
    if state.last_start is None:
        raise NHLCandidateError("NHL_REST_HISTORY_EMPTY", "prior game required")
    value = (start - state.last_start).total_seconds() / 86400.0
    if value <= 0:
        raise NHLCandidateError("NHL_CHRONOLOGY_INVALID", "nonpositive rest interval")
    return min(value, 14.0)


def reconstruct_training_rows(games: Sequence[NHLGame]) -> tuple[list[BinaryTrainingRow], list[dict[str, Any]]]:
    """Rebuild chronological pregame features without look-ahead leakage."""
    ordered = sorted(games, key=lambda row: (row.event_start_time, row.game_id))
    if list(games) != ordered:
        raise NHLCandidateError("NHL_GAMES_NOT_CHRONOLOGICAL", "games must be sorted")
    states: dict[tuple[int, str], _TeamState] = {}
    rows: list[BinaryTrainingRow] = []
    feature_records: list[dict[str, Any]] = []

    for game in ordered:
        if game.game_type != 2 or game.can_execute is not False:
            continue
        start = _aware(game.event_start_time)
        home_key = (game.season_id, game.home_team)
        away_key = (game.season_id, game.away_team)
        home = states.setdefault(home_key, _state(game.home_team, game.season_id))
        away = states.setdefault(away_key, _state(game.away_team, game.season_id))

        if home.games >= MIN_PRIOR_GAMES and away.games >= MIN_PRIOR_GAMES:
            h_win10, h_gd10, h_gf10, h_ga10 = _recent_metrics(home)
            a_win10, a_gd10, a_gf10, a_ga10 = _recent_metrics(away)
            home_rest = _rest_days(home, start)
            away_rest = _rest_days(away, start)
            features = {
                "elo_delta": home.elo - away.elo,
                "win_pct_l10_delta": h_win10 - a_win10,
                "goal_diff_l10_delta": h_gd10 - a_gd10,
                "goals_for_l10_delta": h_gf10 - a_gf10,
                "goals_against_l10_delta": h_ga10 - a_ga10,
                "season_win_pct_delta": (home.wins / home.games) - (away.wins / away.games),
                "rest_days_delta": home_rest - away_rest,
                "home_back_to_back": 1.0 if home_rest <= 1.5 else 0.0,
                "away_back_to_back": 1.0 if away_rest <= 1.5 else 0.0,
                "neutral_site": 1.0 if game.neutral_site else 0.0,
            }
            manifest = {
                "source_id": SOURCE_ID,
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "reconstruction_version": FEATURE_RECONSTRUCTION_VERSION,
                "historical_reconstruction": True,
                "reconstruction_basis": "PRIOR_SETTLED_GAMES_ONLY",
                "archive_pregame_snapshot_claimed": False,
                "market_features_used": False,
                "home_prior_history_hash": home.history_hash,
                "away_prior_history_hash": away.history_hash,
                "game_source_payload_sha256": game.source_payload_sha256,
                "can_execute": False,
            }
            manifest_hash = _hash_payload(manifest)
            feature_as_of = (start - timedelta(seconds=1)).isoformat()
            row = BinaryTrainingRow(
                event_id=game.game_id,
                event_start_time=start.isoformat(),
                feature_as_of=feature_as_of,
                positive_outcome=game.home_score > game.away_score,
                features=features,
                source_manifest_sha256=manifest_hash,
            )
            rows.append(row)
            feature_records.append({
                "sport": "NHL",
                "league": "NHL",
                "official_event_id": game.game_id,
                "season": str(game.season_id),
                "event_start_time": start.isoformat(),
                "feature_as_of": feature_as_of,
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "features": features,
                "source_manifest": manifest,
                "source_manifest_sha256": manifest_hash,
                "historical_reconstruction": True,
                "archived_pregame_snapshot": False,
                "market_features_used": False,
                "can_execute": False,
            })

        home_win = game.home_score > game.away_score
        elo_expected_home = 1.0 / (1.0 + math.pow(10.0, (away.elo - home.elo) / 400.0))
        delta = ELO_K * ((1.0 if home_win else 0.0) - elo_expected_home)
        home.elo += delta
        away.elo -= delta
        home.wins += 1 if home_win else 0
        away.wins += 0 if home_win else 1
        home.games += 1
        away.games += 1
        home.recent.append((1 if home_win else 0, game.home_score, game.away_score))
        away.recent.append((0 if home_win else 1, game.away_score, game.home_score))
        home.last_start = start
        away.last_start = start
        game_chain = _hash_payload({
            "game_id": game.game_id,
            "start": start.isoformat(),
            "home": game.home_team,
            "away": game.away_team,
            "home_score": game.home_score,
            "away_score": game.away_score,
            "source_payload_sha256": game.source_payload_sha256,
        })
        home.history_hash = _hash_payload({"previous": home.history_hash, "game": game_chain})
        away.history_hash = _hash_payload({"previous": away.history_hash, "game": game_chain})

    return rows, feature_records


def fit_nhl_candidate(games: Sequence[NHLGame]) -> tuple[BinaryCandidate, list[dict[str, Any]]]:
    """Fit the research-only NHL logistic candidate on reconstructed rows."""
    rows, feature_records = reconstruct_training_rows(games)
    try:
        candidate = train_binary_candidate(
            rows,
            model_family=MODEL_FAMILY,
            feature_names=FEATURE_NAMES,
            min_rows=300,
        )
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, NHLCandidateError):
            raise
        code = getattr(exc, "code", "NHL_CANDIDATE_TRAINING_FAILED")
        raise NHLCandidateError(str(code), str(exc)) from exc
    return candidate, feature_records


def fit_nhl_certified_bound_candidate(games: Sequence[NHLGame]) -> tuple[BinaryCandidate, list[dict[str, Any]]]:
    """Fit NHL candidate with Design A EMPIRICAL_WILSON_BINS_V1 bound calibrator.

    Eliminates `NHL_IDENTITY_CALIBRATOR_FORBIDDEN` while preserving PR #3234
    Wilson-preference serving and `can_execute=False`.
    """
    from dataclasses import replace
    from v17.nhl_bound_calibrator import build_nhl_certification_bound_calibrator

    candidate, feature_records = fit_nhl_candidate(games)
    if candidate.calibrator_payload.get("method") == "IDENTITY_RAW_PROBABILITY_V1":
        rows, _ = reconstruct_training_rows(games)
        cal_end = int(len(rows) * 0.80)
        train_end = int(len(rows) * 0.60)
        ap = candidate.artifact_payload
        names = tuple(ap["feature_names"])
        import numpy as np
        mean = np.asarray(ap["scaler_mean"], dtype=float)
        scale = np.asarray(ap["scaler_scale"], dtype=float)
        coef = np.asarray(ap["coefficients"], dtype=float)
        intercept = float(ap["intercept"])
        cal_rows = rows[train_end:cal_end]
        X_cal = np.asarray([[float(r.features[n]) for n in names] for r in cal_rows], dtype=float)
        y_cal = np.asarray([1 if r.positive_outcome else 0 for r in cal_rows], dtype=int)
        logits = ((X_cal - mean) / scale) @ coef + intercept
        p_cal = 1.0 / (1.0 + np.exp(-np.clip(logits, -30.0, 30.0)))
        bound_result = build_nhl_certification_bound_calibrator(
            p_cal.tolist(),
            y_cal.tolist(),
            fit_end_timestamp=cal_rows[-1].event_start_time,
        )
        if not bound_result.get("certification_calibrator_ready"):
            raise NHLCandidateError("NHL_BOUND_CALIBRATOR_NOT_READY", str(bound_result.get("code") or ""))
        candidate = replace(candidate, calibrator_payload=dict(bound_result["calibrator_payload"]))
    return candidate, feature_records


def game_record(game: NHLGame) -> dict[str, Any]:
    return {
        "sport": "NHL",
        "league": "NHL",
        "official_event_id": game.game_id,
        "season": str(game.season_id),
        "event_start_time": game.event_start_time,
        "home_team": game.home_team,
        "away_team": game.away_team,
        "home_score": game.home_score,
        "away_score": game.away_score,
        "positive_outcome": game.home_score > game.away_score,
        "source_provider": SOURCE_ID,
        "source_uri": game.source_uri,
        "source_retrieved_at": game.source_retrieved_at,
        "source_payload_sha256": game.source_payload_sha256,
        "historical_reconstruction": True,
        "can_execute": False,
    }


def candidate_record(candidate: BinaryCandidate, *, training_code_sha: str) -> dict[str, Any]:
    """Serialize an inert CANDIDATE artifact with auditable training provenance."""
    sha = str(training_code_sha or "").strip()
    if len(sha) < 7:
        raise NHLCandidateError("NHL_TRAINING_CODE_SHA_REQUIRED", "auditable code SHA required")
    payload = dict(candidate.artifact_payload)
    calibrator = dict(candidate.calibrator_payload)
    artifact_checksum = _hash_payload(payload)
    version = f"NHL_RS_LOGISTIC_V1-{candidate.dataset_hash[:16]}-{sha[:12]}"
    metrics = asdict(candidate.metrics)
    metrics.update({
        "research_screen_pass": candidate.research_screen_pass,
        "historical_reconstruction": True,
        "archive_pregame_snapshot_claimed": False,
        "market_features_used": False,
        "probability_publishable": False,
        "can_execute": False,
    })
    return {
        "sport": "NHL",
        "league": "NHL",
        "model_family": MODEL_FAMILY,
        "model_artifact_version": version,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "source_policy_id": SOURCE_ID,
        "historical_reconstruction": True,
        "training_dataset_hash": candidate.dataset_hash,
        "training_code_sha": sha,
        "artifact_checksum": artifact_checksum,
        "artifact_payload": payload,
        "calibrator_payload": calibrator,
        "validation_metrics": metrics,
        # These are disjoint chronological partitions; total is their sum.
        # Never encode the total as training_rows or replay double-counts splits.
        "training_rows": candidate.metrics.train_n,
        "calibration_rows": candidate.metrics.calibration_n,
        "test_rows": candidate.metrics.test_n,
        "research_screen_pass": candidate.research_screen_pass,
        "source_review_status": "REQUIRED",
        "lifecycle_state": "CANDIDATE",
        "promoted": False,
        "active": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def build_candidate(start_years: Iterable[int], *, training_code_sha: str, session: Any = requests) -> dict[str, Any]:
    """Acquire, fit, and package an NHL research candidate without promotion."""
    games = fetch_historical_games(start_years, session=session)
    candidate, features = fit_nhl_candidate(games)
    return {
        "status": "CANDIDATE_BUILT",
        "source_id": SOURCE_ID,
        "games": [game_record(game) for game in games],
        "feature_rows": features,
        "candidate": candidate_record(candidate, training_code_sha=training_code_sha),
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }


__all__ = [
    "BASE_URL",
    "BASE_TEAMS",
    "CAN_EXECUTE",
    "FEATURE_NAMES",
    "FEATURE_RECONSTRUCTION_VERSION",
    "FEATURE_SCHEMA_VERSION",
    "MODEL_FAMILY",
    "NHLCandidateError",
    "NHLGame",
    "SOURCE_ID",
    "SOURCE_PAYLOAD_HASH_SCOPE",
    "SOURCE_PROVENANCE_VERSION",
    "TEAM_ABBREVIATIONS",
    "provenance_envelope_hash",
    "SETTLED_SCHEDULE_STATES",
    "UNSETTLED_SCHEDULE_STATES",
    "build_candidate",
    "candidate_record",
    "fetch_historical_games",
    "fetch_season_reingest_corpus",
    "fetch_season_schedule_events",
    "fetch_team_season_games",
    "fetch_team_season_schedule_events",
    "fit_nhl_candidate",
    "game_record",
    "merge_equivalent_schedule_events",
    "normalize_game",
    "normalize_schedule_event",
    "reconstruct_training_rows",
    "season_id",
    "teams_for_start_year",
]
