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

from basketball_event_hydration_runtime import SPORTSDATAVERSE_RELEASE_URLS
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


def _standings_source_verified(game: TrainingGame, season: int) -> tuple[bool, bool]:
    """Return ``(verified, legacy_calendar_year_link)`` for a standings row.

    A later season has no hash-pinned exclusion list, so its rows must come
    from the official release for that season with the verified provider.  The
    2026-09-24 ingest stored October-December games of the next season under
    the calendar-year release link (for example season 2027 games in 2026 under
    ``nba_schedule_2026.csv``).  Accept only that exact prior-year link for a
    game dated October-December of the prior year.  Every other link holds.
    """
    if str(game.source_provider or "").strip().upper() != VERIFIED_NBA_PROVIDER:
        return False, False
    url = SPORTSDATAVERSE_RELEASE_URLS[SUPPORTED_SPORT]
    endpoint = str(game.source_endpoint or "").strip()
    if endpoint == url.format(year=season):
        return True, False
    legacy_year = season - 1
    if (
        game.game_date.year == legacy_year
        and game.game_date.month >= 10
        and endpoint == url.format(year=legacy_year)
    ):
        return True, True
    return False, False


def standings_history(
    games: Iterable[TrainingGame], *, target_season: int, fit_regime: FitCorpusRegime,
) -> tuple[list[TrainingGame], dict[str, Any]]:
    """Standings games of the target season and the one before it.

    A season in the fit window uses the fit's own hash-pinned exclusion list.
    A later season has no such list, so each row must come from that season's
    official schedule release, whose ingest admits only regular-season ``STD``
    games.  Any other source is unknown provenance and holds.

    The previous season must be in the window and complete: its final form
    feeds every feature row.
    """
    previous = target_season - 1
    if previous not in fit_regime.seasons:
        raise NBACurrentPregameFeatureError(
            "NBA_SEASON_RESET_PREVIOUS_SEASON_UNPINNED", f"season={previous}"
        )
    try:
        excluded_by_season = load_nonstandings_event_ids(fit_regime)
    except NbaFitCorpusError as exc:
        raise NBACurrentPregameFeatureError(exc.code, exc.detail) from exc

    kept: list[TrainingGame] = []
    counts = {previous: 0, target_season: 0}
    excluded = 0
    legacy_endpoints = 0
    for game in games:
        season = int(game.season)
        if season not in counts:
            continue
        if season in fit_regime.seasons:
            if bare_event_id(game.game_id) in excluded_by_season[season]:
                excluded += 1
                continue
        else:
            verified, legacy = _standings_source_verified(game, season)
            if not verified:
                raise NBACurrentPregameFeatureError(
                    "NBA_CURRENT_SEASON_STANDINGS_PROVENANCE_UNVERIFIED", str(game.game_id)
                )
            if legacy:
                legacy_endpoints += 1
        counts[season] += 1
        kept.append(game)

    full = fit_regime.max_games_per_season
    if counts[previous] != full:
        raise NBACurrentPregameFeatureError(
            "NBA_SEASON_RESET_PREVIOUS_SEASON_INCOMPLETE",
            f"season={previous} games={counts[previous]} expected={full}",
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
        "legacy_calendar_year_endpoint_rows": legacy_endpoints,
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

    normalized: list[TrainingGame] = []
    seen: set[str] = set()
    for raw in games:
        game = _as_training_game(raw)
        if game.game_id in seen:
            raise NBACurrentPregameFeatureError(
                "NBA_HISTORY_IDENTITY_DUPLICATE_OR_MISSING", game.game_id
            )
        seen.add(game.game_id)
        normalized.append(game)

    history, standings_audit = standings_history(
        (game for game in normalized if game.game_date < target_date),
        target_season=season,
        fit_regime=fit_regime,
    )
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
    loaded = load_history_rows(db, (target_season - 1, target_season))
    if not loaded:
        raise NBACurrentPregameFeatureError("NBA_SEASON_RESET_HISTORY_UNAVAILABLE")
    games = [_as_training_game(raw) for raw in loaded]
    providers = {str(game.source_provider or "").strip().upper() for game in games}
    if providers != {VERIFIED_NBA_PROVIDER}:
        raise NBACurrentPregameFeatureError(
            "NBA_TEAM_PROVIDER_CROSSWALK_UNVERIFIED",
            "mixed, missing, or BallDontLie team identity provenance",
        )

    raw_game_date = str(identity.get("game_date") or "").strip()
    if raw_game_date:
        try:
            target_date = date.fromisoformat(raw_game_date[:10])
        except ValueError as exc:
            raise NBACurrentPregameFeatureError("NBA_CURRENT_GAME_DATE_INVALID") from exc
    else:
        target_date = target.astimezone(ZoneInfo("America/New_York")).date()
    features, audit = build_nba_season_reset_current_features(
        games,
        target_date=target_date,
        target_season=target_season,
        home_team_id=home_team_id,
        away_team_id=away_team_id,
        fit_regime=fit_regime,
        target_game_id=f"__nba_current__{canonical_event_id}",
    )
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
    "standings_history",
]
