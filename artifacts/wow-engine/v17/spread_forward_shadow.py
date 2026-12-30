"""Current-slate NCAAF point-spread forward shadow scoring.

This is a Class C challenger serving surface. It uses the existing governed
NCAAF spread-margin challenger from immutable prior-only team-state training
rows, constructs the target matchup from settled prior sporting results only,
and applies the requested spread solely as a post-fit threshold.

Serving reliability is Class B only: historical replay diagnostics stay off the
interactive path and one immutable fitted research context is cached briefly per
process with a single cold-build lock. No fitted math, coefficients, residuals,
threshold semantics, certification, promotion, publication, ranking, or wager
execution authority is changed.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from time import monotonic
import threading
import unicodedata
from typing import Any, Mapping, Sequence

from v17.spread_margin_challenger import (
    AUTOMATIC_CERTIFICATION,
    AUTOMATIC_PROMOTION,
    CAN_EXECUTE,
    DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS,
    GLOBAL_TERMINAL_REDUCER,
    MODEL_PROGRAM,
    PROBABILITY_PUBLISHABLE,
    RUNTIME_GENERATION,
    SPORT_CONFIG,
    MarginDistributionArtifact,
    MarginTrainingRow,
    SpreadChallengerUnavailable,
    _append_history,
    _dt,
    score_home_spread,
)
from v17.spread_margin_forward_fit import fit_margin_distribution_artifact
from v17.spread_margin_replay import (
    NCAAF_PERSISTED_FEATURE_MODEL_FAMILY,
    NCAAF_PERSISTED_FEATURE_SCHEMA_VERSION,
    _execute_read_with_retry,
    _load_ncaaf_persisted_feature_rows,
    _load_ncaaf_persisted_game_rows,
    _assert_ncaaf_persisted_feature_freshness,
    NCAAF_PERSISTED_READ_TIMEOUT_RETRIES,
    _ncaaf_events_from_games,
    _ncaaf_raw_event_id,
    adapt_ncaaf_persisted_rows,
)
from v17.team_state_intelligence import FEATURE_FAMILY_VERSION, build_team_state, paired_matchup_features

SPORT = "NCAAF"
MIN_PRIOR_GAMES = 5
MIN_TRAIN_ROWS = 300
RIDGE_ALPHA = 4.0
FORWARD_CONTEXT_CACHE_TTL_SECONDS = 300.0
FORWARD_CONTEXT_BUILD_LOCK_TIMEOUT_SECONDS = 45.0


@dataclass(frozen=True)
class _ForwardContext:
    artifact: MarginDistributionArtifact
    settled_events: tuple[dict[str, Any], ...]
    latest_training_event: datetime
    loaded_at_monotonic: float
    loaded_at_utc: str
    cache_key: tuple[int, int, int, float]
    source_fingerprint: tuple[str | None, str | None, str | None, str | None]


@dataclass(frozen=True)
class _VerifiedFeatureLedger:
    """One verified feature row per event, and how far the ledger was read.

    ``wow_d1_training_rows`` rejects UPDATE and DELETE, and each daily refresh
    stores every event again. Holding the verified rows lets a rebuild read only
    what was added, instead of all ~93k copies for ~3.8k events (#3402).
    """

    rows: tuple[dict[str, Any], ...]
    read_through: datetime


# Re-read this much before the newest stored row, so a row committed late or
# during a long first read is still seen. Repeats are compared, never skipped.
FEATURE_LEDGER_OVERLAP = timedelta(hours=1)

_VERIFIED_FEATURE_LEDGER: _VerifiedFeatureLedger | None = None
_FORWARD_CONTEXT_LOCK = threading.Lock()
_FORWARD_CONTEXT_CACHE: _ForwardContext | None = None


def _forward_context_cache_key() -> tuple[int, int, int, float]:
    """Invalidate automatically when fitted/context functions or config change."""
    return (
        id(load_ncaaf_forward_context),
        id(fit_margin_distribution_artifact),
        int(MIN_TRAIN_ROWS),
        float(RIDGE_ALPHA),
    )


def _clear_forward_context_cache() -> None:
    """Test/operational helper; process restart also clears the research cache."""
    global _FORWARD_CONTEXT_CACHE, _VERIFIED_FEATURE_LEDGER
    with _FORWARD_CONTEXT_LOCK:
        _FORWARD_CONTEXT_CACHE = None
        _VERIFIED_FEATURE_LEDGER = None


def _ncaaf_loaded_source_fingerprint(
    replay_rows: Sequence[MarginTrainingRow],
    settled_events: Sequence[Mapping[str, Any]],
) -> tuple[str | None, str | None, str | None, str | None]:
    """Derive the same freshness identity from already-loaded immutable rows."""
    latest_feature = max(
        replay_rows,
        key=lambda row: (_dt(row.event_start_time), str(row.event_id)),
    )
    dated_games = [row for row in settled_events if row.get("event_start_time") is not None]
    latest_game = (
        max(
            dated_games,
            key=lambda row: (_dt(row["event_start_time"]), str(row.get("event_id") or "")),
        )
        if dated_games
        else {}
    )
    feature = {"official_event_id": latest_feature.event_id, "event_start_time": latest_feature.event_start_time}
    game = {
        "official_event_id": latest_game.get("event_id") or latest_feature.event_id,
        "event_start_time": latest_game.get("event_start_time") or latest_feature.event_start_time,
    }
    return (*_source_identity(feature), *_source_identity(game))


def _ncaaf_forward_source_fingerprint(client: Any) -> tuple[str | None, str | None, str | None, str | None]:
    """Read only the latest immutable feature/game identities used by the forward fit."""
    feature_rows = (
        _execute_read_with_retry(
            # The security-invoker view pins SPORT and the exact persisted
            # family/schema constants above; migration regression checks both.
            # Literal predicates allow the narrow chronological partial index.
            lambda: client.table("wow_ncaaf_spread_forward_feature_identity")
            .select("official_event_id,event_start_time")
            .order("event_start_time", desc=True)
            .order("official_event_id", desc=True)
            .limit(1),
            retries=NCAAF_PERSISTED_READ_TIMEOUT_RETRIES,
        ).data
        or []
    )
    game_rows = (
        _execute_read_with_retry(
            lambda: client.table("wow_ncaaf_training_games")
            .select("official_event_id,event_start_time")
            .order("event_start_time", desc=True)
            .order("official_event_id", desc=True)
            .limit(1),
            retries=NCAAF_PERSISTED_READ_TIMEOUT_RETRIES,
        ).data
        or []
    )
    # Feature rows store "NCAAF:<id>" while the loaded context keeps the bare id.
    # Compare one form, or an unchanged source always looks changed (#1152).
    return (
        *_source_identity(feature_rows[0] if feature_rows else {}),
        *_source_identity(game_rows[0] if game_rows else {}),
    )


def _source_identity(row: Mapping[str, Any]) -> tuple[str | None, str | None]:
    start = row.get("event_start_time")
    return (
        _ncaaf_raw_event_id(row.get("official_event_id")) or None,
        _dt(start).isoformat() if start is not None else None,
    )


def load_ncaaf_settled_events(client: Any) -> list[dict[str, Any]]:
    """Load settled NCAAF sporting history with stable event-id pagination."""
    events = _ncaaf_events_from_games(_load_ncaaf_persisted_game_rows(client))
    if not events:
        raise SpreadChallengerUnavailable(
            "SPREAD_FORWARD_HISTORY_UNAVAILABLE",
            "NCAAF settled sporting history is unavailable for forward shadow scoring",
        )
    return events


def _verified_feature_ledger(
    rows: Sequence[Mapping[str, Any]], known: _VerifiedFeatureLedger | None
) -> _VerifiedFeatureLedger | None:
    """Keep the first copy of each event, as the adapter does. None forces a full read."""
    if not rows or any(row.get("created_at") is None for row in rows):
        return None
    first: dict[str, dict[str, Any]] = {}
    for row in rows:
        first.setdefault(_ncaaf_raw_event_id(row.get("official_event_id")), dict(row))
    # The kept copies are the oldest ones, so never move back to their times.
    times = [_dt(row["created_at"]) for row in rows] + ([known.read_through] if known else [])
    return _VerifiedFeatureLedger(tuple(first.values()), max(times))


def load_ncaaf_forward_context(client: Any) -> tuple[list[MarginTrainingRow], list[dict[str, Any]]]:
    """Load immutable training rows and settled matchup history exactly once.

    After the first full read, only newly stored feature rows are fetched. They go
    through the same adapter together with the verified rows, so a stored row that
    conflicts with an earlier copy of its event still blocks.
    """
    global _VERIFIED_FEATURE_LEDGER
    known = _VERIFIED_FEATURE_LEDGER
    if known is None:
        feature_rows = _load_ncaaf_persisted_feature_rows(client)
    else:
        feature_rows = [*known.rows, *_load_ncaaf_persisted_feature_rows(
            client, created_since=known.read_through - FEATURE_LEDGER_OVERLAP
        )]
    game_rows = _load_ncaaf_persisted_game_rows(client)
    replay_rows = adapt_ncaaf_persisted_rows(feature_rows, game_rows)
    _VERIFIED_FEATURE_LEDGER = _verified_feature_ledger(feature_rows, known)
    settled_events = _ncaaf_events_from_games(game_rows)
    if not replay_rows:
        raise SpreadChallengerUnavailable(
            "SPREAD_FORWARD_TRAINING_UNAVAILABLE",
            "NCAAF spread replay rows are unavailable",
        )
    if not settled_events:
        raise SpreadChallengerUnavailable(
            "SPREAD_FORWARD_HISTORY_UNAVAILABLE",
            "NCAAF settled sporting history is unavailable for forward shadow scoring",
        )

    _assert_ncaaf_persisted_feature_freshness(replay_rows, game_rows, min_prior_games=MIN_PRIOR_GAMES)
    return replay_rows, settled_events


def _cached_forward_context(client: Any) -> tuple[_ForwardContext, str, float]:
    """Return a briefly cached immutable fit/history context with one cold builder.

    Broad board scans previously made every request page thousands of persisted
    rows and re-fit the same immutable artifact. That amplified PostgREST pool
    pressure and CPU saturation. The cache is research-only and process-local.
    Every five minutes it validates a cheap latest-row fingerprint; unchanged
    immutable source ledgers reuse the exact fitted artifact, while changed
    ledgers rebuild immediately. Concurrent cold callers never trigger parallel
    full-corpus loads/fits.
    """
    global _FORWARD_CONTEXT_CACHE

    key = _forward_context_cache_key()
    now = monotonic()
    cached = _FORWARD_CONTEXT_CACHE
    if (
        cached is not None
        and cached.cache_key == key
        and now - cached.loaded_at_monotonic < FORWARD_CONTEXT_CACHE_TTL_SECONDS
    ):
        return cached, "HIT", max(0.0, now - cached.loaded_at_monotonic)

    acquired = _FORWARD_CONTEXT_LOCK.acquire(timeout=FORWARD_CONTEXT_BUILD_LOCK_TIMEOUT_SECONDS)
    if not acquired:
        raise SpreadChallengerUnavailable(
            "SPREAD_FORWARD_CONTEXT_BUILD_BUSY",
            "another spread forward context build is still in progress",
        )
    try:
        now = monotonic()
        cached = _FORWARD_CONTEXT_CACHE
        if (
            cached is not None
            and cached.cache_key == key
            and now - cached.loaded_at_monotonic < FORWARD_CONTEXT_CACHE_TTL_SECONDS
        ):
            return cached, "HIT_AFTER_WAIT", max(0.0, now - cached.loaded_at_monotonic)

        if cached is not None and cached.cache_key == key:
            fingerprint = _ncaaf_forward_source_fingerprint(client)
            if fingerprint == cached.source_fingerprint:
                validated_at = monotonic()
                refreshed = _ForwardContext(
                    artifact=cached.artifact,
                    settled_events=cached.settled_events,
                    latest_training_event=cached.latest_training_event,
                    loaded_at_monotonic=validated_at,
                    loaded_at_utc=datetime.now(timezone.utc).isoformat(),
                    cache_key=cached.cache_key,
                    source_fingerprint=cached.source_fingerprint,
                )
                _FORWARD_CONTEXT_CACHE = refreshed
                return refreshed, "HIT_SOURCE_UNCHANGED", 0.0

        replay_rows, settled = load_ncaaf_forward_context(client)
        latest_training_event = max(_dt(row.event_start_time) for row in replay_rows)
        artifact = fit_margin_distribution_artifact(
            replay_rows,
            sport=SPORT,
            min_rows=MIN_TRAIN_ROWS,
            ridge_alpha=RIDGE_ALPHA,
        )
        loaded_at_monotonic = monotonic()
        source_fingerprint = _ncaaf_loaded_source_fingerprint(replay_rows, settled)
        context = _ForwardContext(
            artifact=artifact,
            settled_events=tuple(settled),
            latest_training_event=latest_training_event,
            loaded_at_monotonic=loaded_at_monotonic,
            loaded_at_utc=datetime.now(timezone.utc).isoformat(),
            cache_key=key,
            source_fingerprint=source_fingerprint,
        )
        _FORWARD_CONTEXT_CACHE = context
        return context, "MISS_REBUILT", 0.0
    finally:
        _FORWARD_CONTEXT_LOCK.release()


# Explicit provider display-name identities. Never infer a school from an arbitrary
# prefix: "Kansas St" must not inherit Kansas's settled history.
# Short-school aliases are shared with the canonical NCAAF identity module.
from v17.ncaaf_event_identity import _VERIFIED_SHORT_SCHOOL_MASCOTS, _norm as _identity_norm

_VERIFIED_HISTORY_ALIASES: dict[str, str] = {
    "texaslonghorns": "Texas",
    "texastechredraiders": "Texas Tech",
    "oklahomasooners": "Oklahoma",
    "oklahomastatecowboys": "Oklahoma State",
    "miamihurricanes": "Miami",
    "miamiohredhawks": "Miami (OH)",
    "washingtonhuskies": "Washington",
    "kansasjayhawks": "Kansas",
    "kansasstatewildcats": "Kansas State",
    "michiganwolverines": "Michigan",
    "michiganstatespartans": "Michigan State",
    "washingtonstatecougars": "Washington State",
    "ohiostatebuckeyes": "Ohio State",
    # Verified provider display names for the incident #1636 current slate.
    # CFBD source history uses the canonical short school names below.
    "oregonducks": "Oregon",
    "houstoncougars": "Houston",
    "illinoisfightingillini": "Illinois",
}
for _school_norm, _aliases in _VERIFIED_SHORT_SCHOOL_MASCOTS.items():
    for _alias in _aliases:
        _VERIFIED_HISTORY_ALIASES[_alias] = _school_norm

# Incident #1636/#1651 (Oct 14): the slate-specific list above missed every
# other FBS school. Merge the complete explicit FBS table; any alias that would
# name two different schools raises at import instead of borrowing history.
from v17.ncaaf_fbs_school_aliases import (
    FBS_DISPLAY_ALIASES as _FBS_DISPLAY_ALIASES,
    merge_verified_aliases as _merge_verified_aliases,
    school_spellings as _school_spellings,
)

_VERIFIED_HISTORY_ALIASES = _merge_verified_aliases(_VERIFIED_HISTORY_ALIASES, _FBS_DISPLAY_ALIASES)


def _resolve_history_team(requested: str, known_teams: Sequence[str]) -> str:
    """Resolve only exact school identities or explicitly verified mascot aliases.

    Ambiguous abbreviations and unknown provider spellings retain their original
    name, which fails closed under SPREAD_FORWARD_HISTORY_INSUFFICIENT.
    """
    if requested in known_teams:
        return requested
    normalized = _identity_norm(requested)
    # Normalized exact CFBD names are acceptable only when unambiguous.
    exact = [team for team in known_teams if _identity_norm(team) == normalized]
    if len(exact) == 1:
        return exact[0]
    if exact:
        return requested
    canonical = _VERIFIED_HISTORY_ALIASES.get(normalized)
    if canonical is None:
        return requested
    # A renamed school may appear under one of several CFBD spellings. Exactly
    # one history key must match; a split or duplicated history fails closed.
    targets = {_identity_norm(name) for name in _school_spellings(canonical)}
    targets.add(_identity_norm(canonical))
    matches = [team for team in known_teams if _identity_norm(team) in targets]
    return matches[0] if len(matches) == 1 else requested


def build_forward_matchup_features(
    settled_events: Sequence[Mapping[str, Any]],
    *,
    target_event: Mapping[str, Any],
    min_prior_games: int = MIN_PRIOR_GAMES,
) -> tuple[dict[str, float], dict[str, Any]]:
    """Build the same prior-only team-state feature family used by replay."""
    target_start = _dt(target_event.get("event_start_time"))
    home = str(target_event.get("home_team") or "").strip()
    away = str(target_event.get("away_team") or "").strip()
    if not home or not away:
        raise SpreadChallengerUnavailable(
            "SPREAD_FORWARD_EVENT_IDENTITY_INCOMPLETE",
            "home_team and away_team are required",
        )
    if home == away:
        raise SpreadChallengerUnavailable(
            "SPREAD_FORWARD_EVENT_IDENTITY_INVALID",
            "home_team and away_team must differ",
        )

    history: dict[str, list[dict[str, Any]]] = {}
    consumed = 0
    latest_prior = None
    for event in sorted(settled_events, key=lambda row: (_dt(row["event_start_time"]), str(row.get("event_id") or ""))):
        start = _dt(event.get("event_start_time"))
        if start >= target_start:
            continue
        if event.get("home_score") is None or event.get("away_score") is None:
            continue
        event_home = str(event.get("home_team") or "")
        event_away = str(event.get("away_team") or "")
        if not event_home or not event_away:
            continue
        _append_history(
            history,
            event,
            home=event_home,
            away=event_away,
            start=start,
            home_score=int(event["home_score"]),
            away_score=int(event["away_score"]),
        )
        consumed += 1
        latest_prior = start if latest_prior is None or start > latest_prior else latest_prior

    known_teams = tuple(history)
    home = _resolve_history_team(home, known_teams)
    away = _resolve_history_team(away, known_teams)
    if home == away:
        raise SpreadChallengerUnavailable(
            "SPREAD_FORWARD_EVENT_IDENTITY_INVALID",
            "home_team and away_team resolve to the same school",
        )
    home_history = history.get(home, [])
    away_history = history.get(away, [])
    if len(home_history) < min_prior_games or len(away_history) < min_prior_games:
        raise SpreadChallengerUnavailable(
            "SPREAD_FORWARD_HISTORY_INSUFFICIENT",
            f"need at least {min_prior_games} prior games per team; home={len(home_history)} away={len(away_history)}",
        )

    expected = int(SPORT_CONFIG[SPORT]["expected_season_games"])
    home_state = build_team_state(
        home_history,
        target_time=target_start,
        expected_season_games=expected,
        current_roster=target_event.get("home_roster_ids"),
        current_lineup=target_event.get("home_lineup_ids"),
        target_season=target_event.get("season"),
    )
    away_state = build_team_state(
        away_history,
        target_time=target_start,
        expected_season_games=expected,
        current_roster=target_event.get("away_roster_ids"),
        current_lineup=target_event.get("away_lineup_ids"),
        target_season=target_event.get("season"),
    )
    paired = paired_matchup_features(home_state, away_state)
    features = {name: float(paired[name]) for name in sorted(paired)}
    return features, {
        "feature_family_version": FEATURE_FAMILY_VERSION,
        "feature_as_of": (target_start - timedelta(seconds=1)).isoformat(),
        "latest_settled_prior_event_time": latest_prior.isoformat() if latest_prior is not None else None,
        "settled_events_consumed": consumed,
        "home_prior_events": len(home_history),
        "away_prior_events": len(away_history),
        "market_features_used": False,
        "moneyline_probability_used": False,
        "spread_line_used_as_feature": False,
        "manual_probability_adjustments": False,
        "can_execute": False,
    }



def warm_ncaaf_forward_context(client: Any) -> dict[str, Any]:
    """Build or validate the immutable NCAAF forward context before interactive use."""
    context, cache_status, cache_age_seconds = _cached_forward_context(client)
    return {
        "status": "READY",
        "code": "SPREAD_FORWARD_CONTEXT_READY",
        "sport": SPORT,
        "cache_status": cache_status,
        "cache_age_seconds": round(cache_age_seconds, 3),
        "training_cutoff_event_time": context.latest_training_event.isoformat(),
        "probability_publishable": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "can_execute": False,
    }

def run_ncaaf_forward_shadow(
    client: Any,
    *,
    event_id: str,
    event_start_time: str,
    home_team: str,
    away_team: str,
    home_spread: float,
    season: int | None = None,
) -> dict[str, Any]:
    """Return research-only exact-line cover distribution for one future NCAAF event."""
    target_start = _dt(event_start_time)
    if season is None:
        raise SpreadChallengerUnavailable(
            "SPREAD_FORWARD_SEASON_REQUIRED",
            "season is required for current-slate spread shadow scoring",
        )
    if int(season) != int(target_start.year):
        raise SpreadChallengerUnavailable(
            "SPREAD_FORWARD_SEASON_MISMATCH",
            "season must match the target event calendar year",
        )
    try:
        line = float(home_spread)
    except (TypeError, ValueError) as exc:
        raise SpreadChallengerUnavailable("SPREAD_FORWARD_LINE_INVALID", "home_spread must be numeric") from exc
    if not (-100.0 < line < 100.0):
        raise SpreadChallengerUnavailable("SPREAD_FORWARD_LINE_INVALID", "home_spread is outside supported sanity bounds")

    context, cache_status, cache_age_seconds = _cached_forward_context(client)
    latest_training_event = context.latest_training_event
    if latest_training_event >= target_start:
        raise SpreadChallengerUnavailable(
            "SPREAD_FORWARD_TARGET_NOT_AFTER_TRAINING_CUTOFF",
            "forward-shadow target must be later than every fitted/replay sporting row",
        )

    artifact = context.artifact
    features, feature_audit = build_forward_matchup_features(
        context.settled_events,
        target_event={
            "event_id": str(event_id),
            "event_start_time": str(event_start_time),
            "home_team": str(home_team),
            "away_team": str(away_team),
            "season": int(season),
        },
    )
    if tuple(sorted(features)) != tuple(artifact.feature_names):
        raise SpreadChallengerUnavailable(
            "SPREAD_FORWARD_FEATURE_SCHEMA_MISMATCH",
            "forward feature schema does not match fitted artifact",
        )

    scored = score_home_spread(artifact, features, home_spread=line)
    return {
        "status": "EXPERIMENT_CREATED",
        "code": "SPREAD_FORWARD_SHADOW_COMPLETE",
        "sport": SPORT,
        "event_id": str(event_id),
        "event_start_time": str(event_start_time),
        "season": int(season),
        "home_team": str(home_team),
        "away_team": str(away_team),
        "home_spread": line,
        "model_program": MODEL_PROGRAM,
        "model_family": artifact.model_family,
        "feature_schema_version": artifact.feature_schema_version,
        "training_dataset_hash": artifact.training_dataset_hash,
        "artifact_train_rows": artifact.train_rows,
        "artifact_calibration_rows": artifact.calibration_rows,
        "artifact_test_rows": artifact.test_rows,
        "training_cutoff_event_time": latest_training_event.isoformat(),
        "forward_context_cache": {
            "status": cache_status,
            "age_seconds": round(cache_age_seconds, 3),
            "ttl_seconds": FORWARD_CONTEXT_CACHE_TTL_SECONDS,
            "loaded_at": context.loaded_at_utc,
            "single_cold_builder": True,
        },
        "predicted_home_margin_center": scored["predicted_home_margin_center"],
        "p_cover": scored["p_cover"],
        "p_push": scored["p_push"],
        "p_not_cover": scored["p_not_cover"],
        "p_cover_given_no_push": scored["p_cover_given_no_push"],
        "research_lower_bound_cover": scored["research_lower_bound_cover"],
        "research_lower_bound_cover_unconditional": scored.get(
            "research_lower_bound_cover_unconditional",
            scored["research_lower_bound_cover"],
        ),
        "research_lower_bound_cover_given_no_push": scored.get(
            "research_lower_bound_cover_given_no_push"
        ),
        "cover_count": scored.get("cover_count"),
        "push_count": scored.get("push_count"),
        "not_cover_count": scored.get("not_cover_count"),
        "non_push_count": scored.get("non_push_count"),
        "distribution_sample_n": scored["distribution_sample_n"],
        "feature_audit": feature_audit,
        "historical_replay_diagnostic": {
            "status": "NOT_RECOMPUTED_ON_FORWARD_PATH",
            "reason": "FULL_GRID_DIAGNOSTICS_REMAIN_IN_GOVERNED_HISTORICAL_REPLAY",
            "margin_mae": None,
            "cover_brier": None,
            "cover_log_loss": None,
            "cover_ece": None,
        },
        "evaluation_state": "FORWARD_SHADOW_UNCERTIFIED",
        "market_features_used": False,
        "spread_line_used_as_feature": False,
        "market_probability_substitution_used": False,
        "moneyline_probability_used": False,
        "automatic_certification": AUTOMATIC_CERTIFICATION,
        "automatic_promotion": AUTOMATIC_PROMOTION,
        "probability_publishable": PROBABILITY_PUBLISHABLE,
        "runtime_generation": RUNTIME_GENERATION,
        "global_terminal_reducer": GLOBAL_TERMINAL_REDUCER,
        "dry_run_only_no_live_trading_no_market_orders": DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS,
        "can_execute": CAN_EXECUTE,
    }


__all__ = [
    "FORWARD_CONTEXT_BUILD_LOCK_TIMEOUT_SECONDS",
    "FORWARD_CONTEXT_CACHE_TTL_SECONDS",
    "MIN_PRIOR_GAMES",
    "MIN_TRAIN_ROWS",
    "RIDGE_ALPHA",
    "SPORT",
    "_ncaaf_forward_source_fingerprint",
    "_ncaaf_loaded_source_fingerprint",
    "build_forward_matchup_features",
    "load_ncaaf_forward_context",
    "load_ncaaf_settled_events",
    "run_ncaaf_forward_shadow",
    "warm_ncaaf_forward_context",
]
