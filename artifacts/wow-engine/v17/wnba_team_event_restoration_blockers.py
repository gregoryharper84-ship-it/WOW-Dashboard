"""Read-only WNBA team-event restoration blockers.

WNBA candidate binding stays with shared basketball infrastructure. This module
never writes, never binds calibrators, never fabricates pregame features, and
never reuses NBA coefficients. ``can_execute`` remains false.

Typed HOLDs:
* unbound ``calibrator_id`` / missing ordered corpus manifest
* ``scheduled_start_utc`` absent, so feature ``as_of`` cannot prove pretip
* midnight-UTC ``as_of`` is not pretip proof even when a start exists
* low-history settled games remain outcomes without fabricated features
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Any, Iterable, Mapping

from basketball_team_event_specialist import MIN_PRIOR_GAMES

CAN_EXECUTE = False
SPORT = "WNBA"
BINDING_LEFT_TO_SHARED_INFRASTRUCTURE = "WNBA_CANDIDATE_BINDING_LEFT_TO_SHARED_INFRASTRUCTURE"
CALIBRATOR_UNBOUND = "ARTIFACT_CALIBRATOR_UNBOUND"
CORPUS_MANIFEST_NOT_PERSISTED = "CANDIDATE_CORPUS_MANIFEST_NOT_PERSISTED"
SCHEDULED_START_MISSING = "WNBA_SCHEDULED_START_UTC_MISSING"
PRETIP_ASOF_UNPROVEN = "WNBA_PRETIP_ASOF_UNPROVEN"
LOW_HISTORY_FEATURES_FABRICATED = "WNBA_LOW_HISTORY_FEATURES_FABRICATED"
NBA_COEFFICIENTS_REUSED = "WNBA_NBA_COEFFICIENTS_REUSED"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _is_sha256(value: Any) -> bool:
    token = _text(value).lower()
    return len(token) == 64 and all(char in "0123456789abcdef" for char in token)


def _aware_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _game_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value)[:10]
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def midnight_utc_as_of(game_date: Any) -> datetime | None:
    parsed = _game_date(game_date)
    if parsed is None:
        return None
    return datetime.combine(parsed, time.min, tzinfo=timezone.utc)


def _hold(blockers: list[str], **extra: Any) -> dict[str, Any]:
    typed = list(dict.fromkeys(blockers))
    return {
        "status": "HOLD" if typed else "PASS",
        "code": typed[0] if typed else None,
        "sport": SPORT,
        "blockers": typed,
        "binding_attempted": False,
        "binding_persisted": False,
        "features_fabricated": False,
        "nba_coefficients_reused": False,
        "probability_publishable": False,
        "can_execute": False,
        **extra,
    }


def evaluate_wnba_artifact_binding(row: Mapping[str, Any] | None) -> dict[str, Any]:
    """Unbound WNBA artifacts stay unbound. Shared binding owns any later write."""
    blockers = [BINDING_LEFT_TO_SHARED_INFRASTRUCTURE]
    if not isinstance(row, Mapping):
        blockers.append("CANDIDATE_ARTIFACT_NOT_FOUND")
        return _hold(blockers, model_artifact_version=None)
    sport = _text(row.get("sport")).upper()
    if sport and sport != SPORT:
        blockers.append("CANDIDATE_BINDING_SPORT_UNSUPPORTED")
    if _text(row.get("sport")).upper() == "NBA" or _text(row.get("nba_coefficients_reused")).lower() == "true":
        blockers.append(NBA_COEFFICIENTS_REUSED)
    if not _text(row.get("calibrator_id")):
        blockers.append(CALIBRATOR_UNBOUND)
    manifest = _text(row.get("ordered_corpus_manifest_sha256"))
    if not manifest:
        blockers.append(CORPUS_MANIFEST_NOT_PERSISTED)
    elif not _is_sha256(manifest):
        blockers.append("ARTIFACT_ORDERED_CORPUS_MANIFEST_MALFORMED")
    return _hold(
        blockers,
        model_artifact_version=_text(row.get("model_artifact_version")) or None,
        artifact_checksum=_text(row.get("artifact_checksum")).lower() or None,
        calibrator_id=_text(row.get("calibrator_id")) or None,
        ordered_corpus_manifest_sha256=manifest or None,
        runtime_ready=False,
    )


def evaluate_wnba_pretip_proof(
    games: Iterable[Mapping[str, Any]] | None,
    features: Iterable[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Midnight UTC ``as_of`` cannot prove a pretip cutoff without tip times."""
    game_rows = [dict(row) for row in (games or []) if isinstance(row, Mapping)]
    feature_rows = [dict(row) for row in (features or []) if isinstance(row, Mapping)]
    by_id = {_text(row.get("game_id")): row for row in game_rows if _text(row.get("game_id"))}
    blockers: list[str] = []
    missing_start = 0
    midnight_as_of = 0
    pretip_unproven = 0

    for game in game_rows:
        if _aware_utc(game.get("scheduled_start_utc")) is None:
            missing_start += 1
    if missing_start:
        blockers.append(SCHEDULED_START_MISSING)

    for feature in feature_rows:
        game_id = _text(feature.get("game_id"))
        game = by_id.get(game_id) or {}
        as_of = _aware_utc(feature.get("as_of"))
        start = _aware_utc(game.get("scheduled_start_utc"))
        expected_midnight = midnight_utc_as_of(game.get("game_date") or feature.get("game_date"))
        if as_of is not None and expected_midnight is not None and as_of == expected_midnight:
            midnight_as_of += 1
        # A missing start, a missing as_of, or as_of not strictly before tip
        # cannot prove the feature row was frozen pregame.
        if start is None or as_of is None or not as_of < start:
            pretip_unproven += 1
        elif expected_midnight is not None and as_of == expected_midnight:
            # Midnight UTC of the listed game date is not an observed freeze
            # instant. Without a proven tip it cannot establish pretip, and
            # even with a tip it is a calendar convention rather than evidence.
            pretip_unproven += 1
    if pretip_unproven or (feature_rows and missing_start):
        blockers.append(PRETIP_ASOF_UNPROVEN)

    return _hold(
        blockers,
        games=len(game_rows),
        feature_rows=len(feature_rows),
        scheduled_start_missing=missing_start,
        midnight_utc_as_of_rows=midnight_as_of,
        pretip_unproven_rows=pretip_unproven,
    )


def evaluate_wnba_low_history_outcomes(
    games: Iterable[Mapping[str, Any]] | None,
    features: Iterable[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Settled low-history games stay outcomes. Features must not be invented."""
    game_rows = [dict(row) for row in (games or []) if isinstance(row, Mapping)]
    feature_rows = [dict(row) for row in (features or []) if isinstance(row, Mapping)]
    feature_ids = {_text(row.get("game_id")) for row in feature_rows if _text(row.get("game_id"))}
    game_ids = {_text(row.get("game_id")) for row in game_rows if _text(row.get("game_id"))}
    without_features = sorted(game_ids - feature_ids)
    fabricated = []
    below_min_prior = []
    for row in feature_rows:
        home_prior = row.get("home_games_prior")
        away_prior = row.get("away_games_prior")
        if type(home_prior) is int and type(away_prior) is int:
            if home_prior < MIN_PRIOR_GAMES or away_prior < MIN_PRIOR_GAMES:
                below_min_prior.append(_text(row.get("game_id")))
        payload = row.get("feature_payload")
        if isinstance(payload, Mapping) and payload.get("fabricated") is True:
            fabricated.append(_text(row.get("game_id")))
    blockers: list[str] = []
    if below_min_prior or fabricated:
        blockers.append(LOW_HISTORY_FEATURES_FABRICATED)
    return _hold(
        blockers,
        games=len(game_rows),
        feature_rows=len(feature_rows),
        games_without_features=len(without_features),
        low_history_game_ids=without_features,
        min_prior_games=MIN_PRIOR_GAMES,
        fabricated_feature_rows=len(fabricated) + len(below_min_prior),
    )


def evaluate_wnba_team_event_restoration(
    *,
    games: Iterable[Mapping[str, Any]] | None = None,
    features: Iterable[Mapping[str, Any]] | None = None,
    artifacts: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Aggregate typed WNBA HOLDs. Binding is never attempted here."""
    artifact_reports = [evaluate_wnba_artifact_binding(row) for row in (artifacts or [])]
    pretip = evaluate_wnba_pretip_proof(games, features)
    low_history = evaluate_wnba_low_history_outcomes(games, features)
    blockers = [BINDING_LEFT_TO_SHARED_INFRASTRUCTURE]
    if artifact_reports:
        if any(CALIBRATOR_UNBOUND in report["blockers"] for report in artifact_reports):
            blockers.append(CALIBRATOR_UNBOUND)
        if any(CORPUS_MANIFEST_NOT_PERSISTED in report["blockers"] for report in artifact_reports):
            blockers.append(CORPUS_MANIFEST_NOT_PERSISTED)
        if any(NBA_COEFFICIENTS_REUSED in report["blockers"] for report in artifact_reports):
            blockers.append(NBA_COEFFICIENTS_REUSED)
    else:
        blockers.append(CALIBRATOR_UNBOUND)
        blockers.append(CORPUS_MANIFEST_NOT_PERSISTED)
    blockers.extend(code for code in pretip["blockers"] if code not in blockers)
    blockers.extend(code for code in low_history["blockers"] if code not in blockers)
    unbound = sum(1 for report in artifact_reports if CALIBRATOR_UNBOUND in report["blockers"])
    return _hold(
        blockers,
        artifacts=len(artifact_reports),
        unbound_artifacts=unbound,
        pretip=pretip,
        low_history=low_history,
        artifact_reports=artifact_reports,
    )


__all__ = [
    "BINDING_LEFT_TO_SHARED_INFRASTRUCTURE",
    "CALIBRATOR_UNBOUND",
    "CAN_EXECUTE",
    "CORPUS_MANIFEST_NOT_PERSISTED",
    "LOW_HISTORY_FEATURES_FABRICATED",
    "PRETIP_ASOF_UNPROVEN",
    "SCHEDULED_START_MISSING",
    "evaluate_wnba_artifact_binding",
    "evaluate_wnba_low_history_outcomes",
    "evaluate_wnba_pretip_proof",
    "evaluate_wnba_team_event_restoration",
    "midnight_utc_as_of",
]
