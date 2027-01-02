"""Regime-aware NBA current-pregame feature producer for W3RESET.

Builds the exact season-reset feature package used by the fitted W3RESET
champion.  Legacy and W3STD requests still delegate to the existing PR #1511
cumulative builder so their behavior is unchanged.

The season-reset row is produced by the same ``build_fit_features`` arithmetic
as fit, candidate capture and certification replay.  An unplayed placeholder
game supplies the target identity; the builder never reads a game's own score
into its row.  History strictly before the target local date is used.

History follows the fit's standings rule (``standings_history``).  The training
window is not applied: games of the season being played must stay in.

can_execute=False is unconditional.  This module does not score, promote,
publish, or execute.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from hashlib import sha256
import json
import math
from typing import Any, Callable, Iterable, Mapping
from zoneinfo import ZoneInfo

from basketball_specialist_pipeline import TRAIN_TABLE
from basketball_team_event_specialist import (
    FEATURE_NAMES,
    TrainingGame,
    build_pregame_features,
)
from nba_fit_corpus_window import (
    FitCorpusRegime,
    NBA_SEASON_RESET_LAST3_SEASONS,
    NbaFitCorpusError,
    SEASON_RESET_FORM,
    bare_event_id,
    build_fit_features,
    fit_feature_schema_version,
    is_season_reset,
    load_nonstandings_event_ids,
)
from v17.nba_event_identity import (
    _schedule_rows,
    resolve_nba_current_event_identity,
    schedule_season_year,
)

CAN_EXECUTE = False
can_execute = False
SUPPORTED_SPORT = "NBA"
VERIFIED_NBA_PROVIDER = "SPORTSDATAVERSE_ESPN"
PAGE_SIZE = 1000
_HISTORY_COLUMNS = (
    "game_id,season,game_date,home_team_id,away_team_id,home_score,away_score,"
    "source_provider,source_endpoint,source_retrieved_at,source_payload_sha256"
)


class NBACurrentPregameFeatureError(RuntimeError):
    """Typed, fail-closed current-pregame feature failure."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail or code
        super().__init__(f"{code}: {detail}" if detail else code)


def _aware(value: Any) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError) as exc:
        raise NBACurrentPregameFeatureError("NBA_EVENT_TIME_INVALID") from exc
    if parsed.utcoffset() is None:
        raise NBACurrentPregameFeatureError("NBA_EVENT_TIME_INVALID")
    return parsed.astimezone(timezone.utc)


def _get(raw: Any, name: str, default: Any = None) -> Any:
    if isinstance(raw, Mapping):
        return raw.get(name, default)
    return getattr(raw, name, default)


def _as_training_game(raw: Any) -> TrainingGame:
    if isinstance(raw, TrainingGame):
        game = raw
    else:
        raw_date = _get(raw, "game_date")
        try:
            game_date = (
                raw_date
                if isinstance(raw_date, date) and not isinstance(raw_date, datetime)
                else date.fromisoformat(str(raw_date)[:10])
            )
            game = TrainingGame(
                game_id=str(_get(raw, "game_id") or "").strip(),
                sport=str(_get(raw, "sport") or "").strip().upper(),
                season=int(_get(raw, "season")),
                game_date=game_date,
                home_team_id=str(_get(raw, "home_team_id") or "").strip(),
                away_team_id=str(_get(raw, "away_team_id") or "").strip(),
                home_score=int(_get(raw, "home_score")),
                away_score=int(_get(raw, "away_score")),
                source_provider=str(_get(raw, "source_provider") or "").strip().upper(),
                source_endpoint=str(_get(raw, "source_endpoint") or "").strip(),
                source_retrieved_at=str(_get(raw, "source_retrieved_at") or "").strip(),
                source_payload_sha256=str(_get(raw, "source_payload_sha256") or "").strip().lower(),
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise NBACurrentPregameFeatureError("NBA_HISTORY_ROW_INVALID") from exc
    if str(game.sport).upper() != SUPPORTED_SPORT:
        raise NBACurrentPregameFeatureError("NBA_FEATURE_SPORT_MISMATCH", str(game.sport))
    if not str(game.game_id or "").strip():
        raise NBACurrentPregameFeatureError("NBA_HISTORY_IDENTITY_INVALID")
    home = str(game.home_team_id or "").strip()
    away = str(game.away_team_id or "").strip()
    if not home or not away or home == away:
        raise NBACurrentPregameFeatureError("NBA_HISTORY_IDENTITY_INVALID", str(game.game_id))
    if int(game.home_score) == int(game.away_score):
        raise NBACurrentPregameFeatureError("NBA_HISTORY_INVALID_SCORE", str(game.game_id))
    return game


def _season_for_local_date(target_date: date) -> int:
    return target_date.year + 1 if target_date.month >= 7 else target_date.year


def load_history_rows(db: Any, seasons: Iterable[int]) -> list[Mapping[str, Any]]:
    """Settled NBA rows of these seasons only, in a stable page order.

    The table holds NBA games only and has no sport column, so it is added here.
    """
    rows: list[Mapping[str, Any]] = []
    while True:
        batch = (
            db.table(TRAIN_TABLE[SUPPORTED_SPORT])
            .select(_HISTORY_COLUMNS)
            .eq("settled", True)
            .in_("season", sorted(set(seasons)))
            .order("game_date")
            .order("game_id")
            .range(len(rows), len(rows) + PAGE_SIZE - 1)
            .execute()
        ).data or []
        rows.extend({**row, "sport": SUPPORTED_SPORT} for row in batch)
        if len(batch) < PAGE_SIZE:
            return rows


def schedule_standings_flags(rows: Iterable[Mapping[str, Any]]) -> dict[str, bool]:
    """Event id -> is it a standings game, from the official schedule's own fields.

    Same rule as the fit's exclusion list: ``season_type`` 2 and ``STD``. A game
    with either field missing, or listed twice with different answers, is left
    out of the result, so it stays unproven.
    """
    seen: dict[str, set[bool | None]] = {}
    for row in rows:
        event_id = bare_event_id(row.get("game_id") or row.get("id"))
        season_type = str(row.get("season_type") or "").strip()
        kind = str(row.get("type_abbreviation") or "").strip().upper()
        known = bool(event_id and season_type and kind)
        seen.setdefault(event_id, set()).add(
            (season_type in {"2", "2.0"} and kind == "STD") if known else None
        )
    return {
        event_id: next(iter(answers)) is True
        for event_id, answers in seen.items()
        if len(answers) == 1 and None not in answers
    }


def missing_team_games(
    rows: Iterable[Mapping[str, Any]],
    *,
    stored_event_ids: Iterable[str],
    teams: Iterable[str],
    target_date: date,
) -> list[str]:
    """Earlier standings games of these teams that the stored history lacks.

    A game the schedule does not show as finished yet also counts as missing:
    its result is unknown, so the team's form is not current. Postponed and
    cancelled games were not played and are skipped.
    """
    stored = {bare_event_id(event_id) for event_id in stored_event_ids}
    wanted = {bare_event_id(team) for team in teams}
    rows = list(rows)
    flags = schedule_standings_flags(rows)
    missing = set()
    for row in rows:
        event_id = bare_event_id(row.get("game_id") or row.get("id"))
        status = " ".join(
            str(row.get(key) or "") for key in ("status_type_name", "status_type_description")
        ).lower()
        if (
            event_id not in stored
            and flags.get(event_id) is not False
            and str(row.get("game_date") or row.get("date") or "")[:10] < target_date.isoformat()
            and wanted & {bare_event_id(row.get("home_id")), bare_event_id(row.get("away_id"))}
            and "postpon" not in status
            and "cancel" not in status
        ):
            missing.add(event_id)
    return sorted(missing)


def _standings_exclusions(
    fit_regime: FitCorpusRegime, target_season: int,
) -> dict[int, frozenset[str]]:
    previous = target_season - 1
    if previous not in fit_regime.seasons:
        raise NBACurrentPregameFeatureError(
            "NBA_SEASON_RESET_PREVIOUS_SEASON_UNPINNED", f"season={previous}"
        )
    try:
        return load_nonstandings_event_ids(fit_regime)
    except NbaFitCorpusError as exc:
        raise NBACurrentPregameFeatureError(exc.code, exc.detail) from exc


def _standings_row_status(
    raw: Any,
    *,
    target_season: int,
    target_date: date,
    fit_regime: FitCorpusRegime,
    excluded_by_season: Mapping[int, frozenset[str]],
    current_standings: Mapping[str, bool],
) -> str:
    """Classify a raw row before row validity or provider checks.

    ``keep`` rows can enter standings history. ``skip`` rows are outside the
    two seasons or not earlier than the target date. ``excluded`` rows are
    proven non-standings by the pinned list or the official schedule. A row
    with an unreadable season, date or id stays ``keep`` so validation holds.
    """
    try:
        season = int(_get(raw, "season"))
    except (TypeError, ValueError, OverflowError):
        return "keep"
    if season not in (target_season - 1, target_season):
        return "skip"
    raw_date = _get(raw, "game_date")
    try:
        if isinstance(raw_date, datetime):
            game_date = raw_date.date()
        elif isinstance(raw_date, date):
            game_date = raw_date
        else:
            game_date = date.fromisoformat(str(raw_date)[:10])
    except (TypeError, ValueError, OverflowError):
        return "keep"
    if game_date >= target_date:
        return "skip"
    event_id = bare_event_id(_get(raw, "game_id"))
    if season in fit_regime.seasons:
        return "excluded" if event_id in excluded_by_season[season] else "keep"
    return "excluded" if current_standings.get(event_id) is False else "keep"


def _filter_standings_rows(
    raw_rows: Iterable[Any],
    *,
    target_season: int,
    target_date: date,
    fit_regime: FitCorpusRegime,
    current_standings: Mapping[str, bool],
) -> tuple[list[Any], int]:
    excluded_by_season = _standings_exclusions(fit_regime, target_season)
    kept: list[Any] = []
    excluded = 0
    for raw in raw_rows:
        status = _standings_row_status(
            raw,
            target_season=target_season,
            target_date=target_date,
            fit_regime=fit_regime,
            excluded_by_season=excluded_by_season,
            current_standings=current_standings,
        )
        if status == "skip":
            continue
        if status == "excluded":
            excluded += 1
            continue
        kept.append(raw)
    return kept, excluded


def standings_history(
    games: Iterable[TrainingGame],
    *,
    target_season: int,
    fit_regime: FitCorpusRegime,
    current_standings: Mapping[str, bool],
) -> tuple[list[TrainingGame], dict[str, Any]]:
    """Standings games of the target season and the one before it.

    A season in the fit window uses the fit's own hash-pinned exclusion list.
    A later season has no such list, so each game needs its own answer in
    ``current_standings``: a standings game counts, any other game is left out,
    and a game without an answer holds.

    The previous season must be in the window and present: its final form
    feeds every feature row. As in the fit, a season can hold fewer games than
    the season size limit, but it cannot be absent or over that limit.
    """
    previous = target_season - 1
    excluded_by_season = _standings_exclusions(fit_regime, target_season)

    kept: list[TrainingGame] = []
    counts = {previous: 0, target_season: 0}
    excluded = 0
    for game in games:
        season = int(game.season)
        if season not in counts:
            continue
        if season in fit_regime.seasons:
            if bare_event_id(game.game_id) in excluded_by_season[season]:
                excluded += 1
                continue
        else:
            is_standings = current_standings.get(bare_event_id(game.game_id))
            if is_standings is None:
                raise NBACurrentPregameFeatureError(
                    "NBA_CURRENT_SEASON_STANDINGS_PROVENANCE_UNVERIFIED", str(game.game_id)
                )
            if not is_standings:
                excluded += 1
                continue
        counts[season] += 1
        kept.append(game)

    full = fit_regime.max_games_per_season
    if counts[previous] == 0:
        raise NBACurrentPregameFeatureError(
            "NBA_SEASON_RESET_PREVIOUS_SEASON_INCOMPLETE",
            f"season={previous} games=0",
        )
    if counts[previous] > full:
        raise NBACurrentPregameFeatureError(
            "NBA_SEASON_RESET_PREVIOUS_SEASON_OVERFLOW",
            f"season={previous} games={counts[previous]} max={full}",
        )
    if counts[target_season] > full:
        raise NBACurrentPregameFeatureError(
            "NBA_CURRENT_SEASON_STANDINGS_OVERFLOW",
            f"season={target_season} games={counts[target_season]}",
        )
    return kept, {
        "standings_manifest_sha256": fit_regime.manifest_sha256,
        "standings_games_by_season": {str(s): n for s, n in sorted(counts.items())},
        "nonstandings_games_excluded": excluded,
    }


def build_nba_season_reset_current_features(
    games: Iterable[Any],
    *,
    target_date: date,
    home_team_id: str,
    away_team_id: str,
    target_season: int | None = None,
    fit_regime: FitCorpusRegime | None = NBA_SEASON_RESET_LAST3_SEASONS,
    target_game_id: str = "__nba_current_target__",
    current_standings: Mapping[str, bool] | None = None,
) -> tuple[dict[str, float], dict[str, Any]]:
    """Build the exact W3RESET current feature row and its lineage audit."""
    if not is_season_reset(fit_regime):
        raise NBACurrentPregameFeatureError("NBA_FEATURE_REGIME_UNSUPPORTED")
    if not isinstance(target_date, date) or isinstance(target_date, datetime):
        raise NBACurrentPregameFeatureError("NBA_TARGET_DATE_INVALID")
    home = str(home_team_id or "").strip()
    away = str(away_team_id or "").strip()
    if not home or not away or home == away:
        raise NBACurrentPregameFeatureError("NBA_TEAM_IDENTITY_INVALID")
    season = int(target_season) if target_season is not None else _season_for_local_date(target_date)
    evidence_season = season - 1

    standings_flags = current_standings or {}
    candidate_rows, excluded_before_validation = _filter_standings_rows(
        games,
        target_season=season,
        target_date=target_date,
        fit_regime=fit_regime,
        current_standings=standings_flags,
    )
    normalized: list[TrainingGame] = []
    seen: set[str] = set()
    for raw in candidate_rows:
        game = _as_training_game(raw)
        # ``401`` and ``espn-401`` are one event.
        event_id = bare_event_id(game.game_id)
        if event_id in seen:
            raise NBACurrentPregameFeatureError(
                "NBA_HISTORY_IDENTITY_DUPLICATE_OR_MISSING", game.game_id
            )
        seen.add(event_id)
        normalized.append(game)

    history, standings_audit = standings_history(
        (game for game in normalized if game.game_date < target_date),
        target_season=season,
        fit_regime=fit_regime,
        current_standings=standings_flags,
    )
    standings_audit["nonstandings_games_excluded"] += excluded_before_validation
    teams = (home, away)
    for team in teams:
        if not any(
            game.season == evidence_season
            and team in (game.home_team_id, game.away_team_id)
            for game in history
        ):
            raise NBACurrentPregameFeatureError(
                "NBA_SEASON_RESET_PREVIOUS_SEASON_MISSING",
                f"team={team} season={evidence_season}",
            )

    placeholder = TrainingGame(
        game_id=str(target_game_id),
        sport=SUPPORTED_SPORT,
        season=season,
        game_date=target_date,
        home_team_id=home,
        away_team_id=away,
        home_score=1,
        away_score=0,
    )
    if any(game.game_id == placeholder.game_id for game in history):
        raise NBACurrentPregameFeatureError(
            "NBA_CURRENT_GAME_ID_CONFLICT", placeholder.game_id
        )

    rows = build_fit_features(
        [*history, placeholder],
        SUPPORTED_SPORT,
        fit_regime,
        build_pregame_features,
    )
    row = next((item for item in rows if item.game_id == placeholder.game_id), None)
    if row is None:
        raise NBACurrentPregameFeatureError("NBA_SEASON_RESET_FEATURES_UNAVAILABLE")

    values = tuple(float(value) for value in row.values)
    if (
        len(values) != len(FEATURE_NAMES)
        or any(not math.isfinite(value) for value in values)
    ):
        raise NBACurrentPregameFeatureError("NBA_CURRENT_FEATURES_INVALID")
    features = {name: values[index] for index, name in enumerate(FEATURE_NAMES)}

    relevant = sorted(
        (
            game for game in history
            if game.season in (evidence_season, season)
            and (game.home_team_id in teams or game.away_team_id in teams)
        ),
        key=lambda game: (game.game_date, game.game_id),
    )
    relevant_payload = [
        {
            "game_id": game.game_id,
            "game_date": game.game_date.isoformat(),
            "season": int(game.season),
            "home_team_id": game.home_team_id,
            "away_team_id": game.away_team_id,
            "home_score": int(game.home_score),
            "away_score": int(game.away_score),
        }
        for game in relevant
    ]
    digest = sha256(
        json.dumps(relevant_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    team_games = {
        team: [game for game in history if team in (game.home_team_id, game.away_team_id)]
        for team in teams
    }
    latest = {team: max(game.game_date for game in items) for team, items in team_games.items()}
    previous_counts = {
        team: sum(1 for game in items if game.season == evidence_season)
        for team, items in team_games.items()
    }
    audit: dict[str, Any] = {
        "feature_schema_version": fit_feature_schema_version(fit_regime),
        "feature_design": SEASON_RESET_FORM,
        "fit_regime_tag": fit_regime.tag,
        "fit_regime_seasons": list(fit_regime.seasons),
        "feature_as_of": target_date.isoformat(),
        "home_prior_games": int(row.home_games_prior),
        "away_prior_games": int(row.away_games_prior),
        "home_previous_season_games": previous_counts[home],
        "away_previous_season_games": previous_counts[away],
        "home_latest_prior_game_date": latest[home].isoformat(),
        "away_latest_prior_game_date": latest[away].isoformat(),
        "prior_history_sha256": digest,
        "prior_history_events": len(relevant_payload),
        **standings_audit,
        "home_history_age_days": (target_date - latest[home]).days,
        "away_history_age_days": (target_date - latest[away]).days,
        "market_features_used": False,
        "market_probability_used_as_model": False,
        "generic_reasoning_used_as_model": False,
        "can_execute": False,
    }
    return features, audit


def hydrate_nba_regime_current_features(
    db: Any,
    *,
    event_start_time: str,
    home_team_alias: str,
    away_team_alias: str,
    event_id: str | None = None,
    fit_regime: FitCorpusRegime | None = NBA_SEASON_RESET_LAST3_SEASONS,
    nba_identity_resolver: Callable[..., Mapping[str, Any]] | None = None,
    schedule_rows_fn: Callable[[int], Iterable[Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Resolve exact current identity and build the regime-matching package.

    Non-season-reset regimes (legacy and W3STD) delegate to the unchanged
    cumulative PR #1511 builder.
    """
    resolver = nba_identity_resolver or resolve_nba_current_event_identity
    if not is_season_reset(fit_regime):
        from v17 import basketball_team_event_forward_features as forward_features

        return forward_features.hydrate_current_basketball_features(
            db,
            sport=SUPPORTED_SPORT,
            event_start_time=event_start_time,
            home_team_alias=str(home_team_alias),
            away_team_alias=str(away_team_alias),
            event_id=event_id,
            nba_identity_resolver=resolver,
        )

    target = _aware(event_start_time)
    identity = dict(
        resolver(
            event_start_time=target.isoformat(),
            home_team_alias=str(home_team_alias),
            away_team_alias=str(away_team_alias),
        )
    )
    home_team_id = str(identity.get("home_team_id") or "").strip()
    away_team_id = str(identity.get("away_team_id") or "").strip()
    canonical_event_id = str(identity.get("event_id") or "").strip()
    if not canonical_event_id or not home_team_id or not away_team_id:
        raise NBACurrentPregameFeatureError("NBA_CANONICAL_IDENTITY_INCOMPLETE")

    target_season = schedule_season_year(target)
    raw_game_date = str(identity.get("game_date") or "").strip()
    if raw_game_date:
        try:
            target_date = date.fromisoformat(raw_game_date[:10])
        except ValueError as exc:
            raise NBACurrentPregameFeatureError("NBA_CURRENT_GAME_DATE_INVALID") from exc
    else:
        target_date = target.astimezone(ZoneInfo("America/New_York")).date()

    loaded = load_history_rows(db, (target_season - 1, target_season))
    if not loaded:
        raise NBACurrentPregameFeatureError("NBA_SEASON_RESET_HISTORY_UNAVAILABLE")
    # The schedule the identity resolver just read; cached, so no new request.
    schedule = list((schedule_rows_fn or _schedule_rows)(target_season))
    current_standings = schedule_standings_flags(schedule)
    candidate_rows, excluded_rows = _filter_standings_rows(
        loaded,
        target_season=target_season,
        target_date=target_date,
        fit_regime=fit_regime,
        current_standings=current_standings,
    )
    games = [_as_training_game(raw) for raw in candidate_rows]
    providers = {str(game.source_provider or "").strip().upper() for game in games}
    if providers - {VERIFIED_NBA_PROVIDER}:
        raise NBACurrentPregameFeatureError(
            "NBA_TEAM_PROVIDER_CROSSWALK_UNVERIFIED",
            "mixed, missing, or BallDontLie team identity provenance",
        )
    missing = missing_team_games(
        schedule,
        stored_event_ids=(game.game_id for game in games),
        teams=(home_team_id, away_team_id),
        target_date=target_date,
    )
    if missing:
        raise NBACurrentPregameFeatureError(
            "NBA_CURRENT_SEASON_HISTORY_INCOMPLETE", ",".join(missing[:5])
        )
    features, audit = build_nba_season_reset_current_features(
        games,
        target_date=target_date,
        target_season=target_season,
        home_team_id=home_team_id,
        away_team_id=away_team_id,
        fit_regime=fit_regime,
        target_game_id=f"__nba_current__{canonical_event_id}",
        current_standings=current_standings,
    )
    audit["nonstandings_games_excluded"] += excluded_rows
    audit.update(
        {
            "sport": SUPPORTED_SPORT,
            "official_event_id": canonical_event_id,
            "event_start_time_utc": target.isoformat(),
            "home_team_id": home_team_id,
            "away_team_id": away_team_id,
            "identity_provider": identity.get("identity_provider"),
            "identity_resolution": identity.get("identity_resolution"),
            "provider_event_alias": identity.get("provider_event_alias"),
        }
    )
    return {
        "status": "PASS",
        "sport": SUPPORTED_SPORT,
        "official_event_id": canonical_event_id,
        "event_start_time_utc": target.isoformat(),
        "home_team_id": home_team_id,
        "away_team_id": away_team_id,
        "feature_schema_version": fit_feature_schema_version(fit_regime),
        "features": features,
        "feature_audit": audit,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


__all__ = [
    "CAN_EXECUTE",
    "NBACurrentPregameFeatureError",
    "SUPPORTED_SPORT",
    "VERIFIED_NBA_PROVIDER",
    "build_nba_season_reset_current_features",
    "can_execute",
    "hydrate_nba_regime_current_features",
    "load_history_rows",
    "missing_team_games",
    "schedule_standings_flags",
    "standings_history",
]
