"""Focused tests for the W3RESET current-pregame feature producer (#1950)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from basketball_team_event_specialist import (
    FEATURE_NAMES,
    TrainingGame,
    build_pregame_features,
)
from nba_fit_corpus_window import (
    NBA_SEASON_RESET_LAST3_SEASONS,
    NBA_STD_LAST3_SEASONS,
    SEASON_RESET_FORM,
    apply_fit_corpus_regime,
    build_fit_features,
)
from nba_season_isolated_features import FEATURE_SCHEMA_VERSION as SEASON_RESET_SCHEMA
from v17 import basketball_team_event_forward_features as forward_features
from v17 import nba_current_pregame_features as features
from v17 import nba_server_hydration as hydration
from v17.nba_current_pregame_features import (
    NBACurrentPregameFeatureError,
    build_nba_season_reset_current_features,
    hydrate_nba_regime_current_features,
)
from v17.nba_current_pregame_scorer import prepare_nba_current_pregame_scorer_receipt
from v17.nba_event_identity import resolve_nba_current_event_identity
from v17.source_capture_attestation import NBA_OBSERVATION_POLICY
from v17.team_event_capability_manifest import CERTIFIED_TEAM_EVENT_SPORTS

from test_v17_nba_current_pregame_scorer import (
    TEST_NBA_SPECIALIST,
    W3RESET_VERSION,
    _champion_artifact,
    _identity_resolver,
    _valid_nba_calibration_artifact,
    _w3reset_certification,
)


EVENT_START = "2026-10-22T23:00:00Z"
TARGET_DATE = date(2026, 10, 22)


def _game(
    game_id: str,
    season: int,
    day: date,
    home: str,
    away: str,
    home_score: int,
    away_score: int,
    *,
    provider: str = "SPORTSDATAVERSE_ESPN",
) -> TrainingGame:
    return TrainingGame(
        game_id=game_id,
        sport="NBA",
        season=season,
        game_date=day,
        home_team_id=home,
        away_team_id=away,
        home_score=home_score,
        away_score=away_score,
        source_provider=provider,
        source_endpoint="https://example.test/nba",
        source_retrieved_at="2026-04-07T00:00:00Z",
        source_payload_sha256="a" * 64,
    )


def _history(provider: str = "SPORTSDATAVERSE_ESPN") -> list[TrainingGame]:
    return [
        _game("p0", 2024, date(2024, 4, 1), "espn-1", "espn-3", 100, 90, provider=provider),
        _game("p5", 2025, date(2025, 4, 1), "espn-2", "espn-4", 100, 90, provider=provider),
        _game("p1", 2026, date(2026, 4, 1), "espn-1", "espn-3", 110, 100, provider=provider),
        _game("p2", 2026, date(2026, 4, 2), "espn-2", "espn-4", 105, 95, provider=provider),
        _game("p3", 2026, date(2026, 4, 5), "espn-4", "espn-1", 101, 98, provider=provider),
        _game("p4", 2026, date(2026, 4, 6), "espn-2", "espn-3", 108, 102, provider=provider),
        _game("c1", 2027, date(2026, 10, 18), "espn-1", "espn-3", 112, 104, provider=provider),
        _game("c2", 2027, date(2026, 10, 19), "espn-2", "espn-4", 99, 101, provider=provider),
        _game("c3", 2027, date(2026, 10, 20), "espn-1", "espn-4", 115, 110, provider=provider),
        _game("c4", 2027, date(2026, 10, 21), "espn-2", "espn-3", 97, 95, provider=provider),
    ]


def _fixed_identity(**_kwargs):
    return resolve_nba_current_event_identity(
        **_kwargs,
        fetcher=lambda _sport, _season: [{
            "game_id": "401950001",
            "game_date": "2026-10-22",
            "home_id": "1",
            "away_id": "2",
        }],
    )


def test_w3reset_current_features_match_training_and_replay_arithmetic():
    history = _history()
    # A 2026 non-standings game must not enter form or the audit digest.
    excluded = _game("401838140", 2026, date(2026, 4, 3), "espn-1", "espn-2", 200, 1)
    values, audit = build_nba_season_reset_current_features(
        [*history, excluded],
        target_date=TARGET_DATE,
        home_team_id="espn-1",
        away_team_id="espn-2",
    )
    clean_values, clean_audit = build_nba_season_reset_current_features(
        history,
        target_date=TARGET_DATE,
        home_team_id="espn-1",
        away_team_id="espn-2",
    )
    assert values == clean_values
    assert audit["prior_history_sha256"] == clean_audit["prior_history_sha256"]

    target = TrainingGame(
        game_id="__target__", sport="NBA", season=2027, game_date=TARGET_DATE,
        home_team_id="espn-1", away_team_id="espn-2", home_score=120, away_score=100,
    )
    regime = NBA_SEASON_RESET_LAST3_SEASONS
    filtered = apply_fit_corpus_regime(history, regime) + [
        game for game in history if game.season > max(regime.seasons)
    ]
    rows = build_fit_features(
        [*filtered, target], "NBA", regime, build_pregame_features
    )
    training = next(row for row in rows if row.game_id == "__target__")
    expected = dict(zip(FEATURE_NAMES, (float(value) for value in training.values)))

    assert values == expected
    assert audit["feature_schema_version"] == SEASON_RESET_SCHEMA
    assert audit["feature_design"] == SEASON_RESET_FORM
    assert audit["fit_regime_tag"] == "W3RESET_2024_2026"
    assert audit["fit_regime_seasons"] == [2024, 2025, 2026]
    assert audit["feature_as_of"] == "2026-10-22"
    assert audit["home_prior_games"] == training.home_games_prior == 2
    assert audit["away_prior_games"] == training.away_games_prior == 2
    assert audit["home_previous_season_games"] == 2
    assert audit["away_previous_season_games"] == 2
    assert audit["home_latest_prior_game_date"] == "2026-10-20"
    assert audit["away_latest_prior_game_date"] == "2026-10-21"
    assert audit["home_history_age_days"] == 2
    assert audit["away_history_age_days"] == 1
    assert len(audit["prior_history_sha256"]) == 64
    assert audit["can_execute"] is False

    reversed_values, reversed_audit = build_nba_season_reset_current_features(
        list(reversed(history)),
        target_date=TARGET_DATE,
        home_team_id="espn-1",
        away_team_id="espn-2",
    )
    assert reversed_values == values
    assert reversed_audit["prior_history_sha256"] == audit["prior_history_sha256"]


def test_w3reset_current_features_ignore_same_day_and_future_games():
    history = _history()
    baseline, baseline_audit = build_nba_season_reset_current_features(
        history,
        target_date=TARGET_DATE,
        home_team_id="espn-1",
        away_team_id="espn-2",
    )
    perturbed = [
        *history,
        _game("same-day", 2027, TARGET_DATE, "espn-1", "espn-2", 200, 1),
        _game("future", 2027, date(2026, 10, 23), "espn-1", "espn-2", 1, 200),
    ]
    values, audit = build_nba_season_reset_current_features(
        perturbed,
        target_date=TARGET_DATE,
        home_team_id="espn-1",
        away_team_id="espn-2",
    )
    assert values == baseline
    assert audit["prior_history_sha256"] == baseline_audit["prior_history_sha256"]
    assert audit["feature_as_of"] == "2026-10-22"


def test_w3reset_current_features_require_previous_season_form_for_both_teams():
    history = [game for game in _history() if not (
        game.season == 2026 and "espn-2" in (game.home_team_id, game.away_team_id)
    )]
    with pytest.raises(NBACurrentPregameFeatureError) as caught:
        build_nba_season_reset_current_features(
            history,
            target_date=TARGET_DATE,
            home_team_id="espn-1",
            away_team_id="espn-2",
        )
    assert caught.value.code == "NBA_SEASON_RESET_PREVIOUS_SEASON_MISSING"


def test_w3reset_current_features_reject_duplicate_history_identity():
    history = _history()
    with pytest.raises(NBACurrentPregameFeatureError) as caught:
        build_nba_season_reset_current_features(
            [*history, history[0]],
            target_date=TARGET_DATE,
            home_team_id="espn-1",
            away_team_id="espn-2",
        )
    assert caught.value.code == "NBA_HISTORY_IDENTITY_DUPLICATE_OR_MISSING"


def test_hydrate_w3reset_builds_scorer_ready_package_and_rejects_provider_mix(monkeypatch):
    monkeypatch.setattr(features, "load_games", lambda _db, _sport: _history())
    package = hydrate_nba_regime_current_features(
        object(),
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        fit_regime=NBA_SEASON_RESET_LAST3_SEASONS,
        nba_identity_resolver=_fixed_identity,
    )
    assert package["status"] == "PASS"
    assert package["sport"] == "NBA"
    assert package["official_event_id"] == "espn-401950001"
    assert package["feature_schema_version"] == SEASON_RESET_SCHEMA
    assert tuple(package["features"]) == tuple(FEATURE_NAMES)
    assert package["feature_audit"]["feature_design"] == SEASON_RESET_FORM
    assert package["feature_audit"]["fit_regime_tag"] == "W3RESET_2024_2026"
    assert package["feature_audit"]["feature_as_of"] == "2026-10-22"
    assert package["can_execute"] is False
    assert package["probability_publishable"] is False

    mixed = _history(provider="BALLDONTLIE")
    monkeypatch.setattr(features, "load_games", lambda _db, _sport: mixed)
    with pytest.raises(NBACurrentPregameFeatureError) as caught:
        hydrate_nba_regime_current_features(
            object(),
            event_start_time=EVENT_START,
            home_team_alias="espn-1",
            away_team_alias="espn-2",
            fit_regime=NBA_SEASON_RESET_LAST3_SEASONS,
            nba_identity_resolver=_fixed_identity,
        )
    assert caught.value.code == "NBA_TEAM_PROVIDER_CROSSWALK_UNVERIFIED"


def test_non_w3reset_regimes_delegate_to_unchanged_cumulative_builder(monkeypatch):
    seen = {}

    def cumulative(db, **kwargs):
        seen.update(db=db, kwargs=kwargs)
        return {"status": "CUMULATIVE_SENTINEL"}

    monkeypatch.setattr(
        forward_features, "hydrate_current_basketball_features", cumulative
    )
    db = object()
    for regime in (None, NBA_STD_LAST3_SEASONS):
        out = hydrate_nba_regime_current_features(
            db,
            event_start_time=EVENT_START,
            home_team_alias="espn-1",
            away_team_alias="espn-2",
            event_id="espn-401950001",
            fit_regime=regime,
        )
        assert out == {"status": "CUMULATIVE_SENTINEL"}
        assert seen["db"] is db
        assert seen["kwargs"]["sport"] == "NBA"
        assert seen["kwargs"]["event_id"] == "espn-401950001"


def test_active_nba_fit_regime_detects_w3reset_only(monkeypatch):
    from v17 import fitted_team_event_certification as certification

    for version, expected in (
        (W3RESET_VERSION, NBA_SEASON_RESET_LAST3_SEASONS),
        ("NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_20261216T133444Z", None),
        ("NBA_MODEL_V1", None),
    ):
        monkeypatch.setattr(
            certification,
            "resolve_certification",
            lambda *_args, **_kwargs: SimpleNamespace(model_version=version),
        )
        assert hydration._active_nba_fit_regime(object()) == expected

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(certification, "resolve_certification", unavailable)
    assert hydration._active_nba_fit_regime(object()) is None


def _dynamic_history(target_date: date, target_season: int) -> list[TrainingGame]:
    previous = target_season - 1
    prior_day = date(previous, 3, 1)
    window = [
        _game(f"window-{season}", season, date(season - 1, 11, 1), "espn-1", "espn-3", 100, 90)
        for season in (2024, 2025, 2026)
    ]
    return [
        *window,
        _game(f"prev-home-{previous}", previous, prior_day, "espn-1", "espn-3", 110, 100),
        _game(f"prev-home2-{previous}", previous, prior_day + timedelta(days=1), "espn-2", "espn-4", 105, 95),
        _game(f"prev-away-{previous}", previous, prior_day + timedelta(days=4), "espn-4", "espn-1", 101, 98),
        _game(f"prev-away2-{previous}", previous, prior_day + timedelta(days=5), "espn-2", "espn-3", 108, 102),
        _game("cur-1", target_season, target_date - timedelta(days=4), "espn-1", "espn-3", 112, 104),
        _game("cur-2", target_season, target_date - timedelta(days=3), "espn-2", "espn-4", 99, 101),
        _game("cur-3", target_season, target_date - timedelta(days=2), "espn-1", "espn-4", 115, 110),
        _game("cur-4", target_season, target_date - timedelta(days=1), "espn-2", "espn-3", 97, 95),
    ]


def test_server_hydration_selects_w3reset_producer_and_scorer_consumes_package(monkeypatch):
    from nba_fit_corpus_window import NBA_SEASON_RESET_LAST3_SEASONS as reset_regime
    from v17.nba_event_identity import schedule_season_year

    now = datetime.now(timezone.utc).replace(microsecond=0)
    tip = now + timedelta(hours=2)
    target_date = tip.astimezone(ZoneInfo("America/New_York")).date()
    target_season = schedule_season_year(tip)
    history = _dynamic_history(target_date, target_season)

    schedule_row = {
        "game_id": "401950001",
        "game_date": target_date.isoformat(),
        "home_id": "1",
        "away_id": "2",
    }

    def dynamic_identity(**kwargs):
        return resolve_nba_current_event_identity(
            **kwargs, fetcher=lambda _sport, _season: [dict(schedule_row)]
        )

    body = json.dumps({
        "events": [{
            "id": "401950001",
            "date": tip.isoformat(),
            "competitions": [{
                "id": "401950001",
                "date": tip.isoformat(),
                "status": {"type": {"state": "pre", "completed": False}},
                "competitors": [
                    {"homeAway": "home", "team": {"id": "1"}},
                    {"homeAway": "away", "team": {"id": "2"}},
                ],
            }],
        }],
    }).encode()
    capture = {
        "body": body,
        "sha256": sha256(body).hexdigest(),
        "source_http_date": now.isoformat(),
        "capture_time": now.isoformat(),
    }

    def fake_attest(_db, package):
        return {
            **package,
            "feature_audit": {
                **package["feature_audit"],
                "timestamp_attestation": "VERIFIED",
                "timestamp_attestation_id": "test-attestation-id",
                "as_of": datetime.now(timezone.utc).isoformat(),
                "timestamp_attestation_policy": NBA_OBSERVATION_POLICY,
            },
        }

    monkeypatch.setattr(
        hydration, "_active_nba_fit_regime", lambda _db: reset_regime
    )
    monkeypatch.setattr(hydration, "_attest_nba_observation", fake_attest)
    monkeypatch.setattr(features, "load_games", lambda _db, _sport: history)
    monkeypatch.setattr(features, "resolve_nba_current_event_identity", dynamic_identity)

    req = SimpleNamespace(
        official_event_id="espn-401950001",
        event_start_time_utc=tip.isoformat(),
        home_team="espn-1",
        away_team="espn-2",
    )
    hydrated = hydration.hydrate_nba_features(
        object(), req, source_authorized=True, load_capture=lambda _package: capture
    )
    assert hydrated is not None
    package = hydrated["feature_package"]
    assert package["feature_schema_version"] == SEASON_RESET_SCHEMA
    assert package["feature_audit"]["feature_design"] == SEASON_RESET_FORM
    assert package["feature_audit"]["fit_regime_tag"] == reset_regime.tag
    assert package["feature_audit"]["server_owned"] is True
    assert package["can_execute"] is False

    monkeypatch.setitem(CERTIFIED_TEAM_EVENT_SPORTS, "NBA", TEST_NBA_SPECIALIST)
    certification = _w3reset_certification()
    lineup = {
        "injury_report": {"status": "CURRENT"},
        "expected_starters_rotation": "CONFIRMED",
        "latest_material_update_timestamp": (now - timedelta(minutes=1)).isoformat(),
    }
    result = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=tip.isoformat(),
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        current_feature_package=package,
        lineup_evidence=lineup,
        source_snapshot_id=hydrated["source_snapshot_id"],
        client=object(),
        identity_resolver=_identity_resolver([schedule_row]),
        certification_resolver=lambda *_args, **_kwargs: certification,
        champion_artifact_resolver=lambda _client, cert: _champion_artifact(cert),
        calibration_artifact_resolver=lambda _client, _cert: _valid_nba_calibration_artifact(),
    )
    assert result["status"] == "SCORED", result
    assert result["code"] == "NBA_PREGAME_SCORED"
    assert result["model_artifact_version"] == W3RESET_VERSION
    assert result["can_execute"] is False
    assert result["probability_publishable"] is False
    assert result["rank_eligible"] is False


def test_w3reset_producer_failure_does_not_fall_back_to_cumulative(monkeypatch):
    monkeypatch.setattr(hydration, "_active_nba_fit_regime", lambda _db: NBA_SEASON_RESET_LAST3_SEASONS)
    monkeypatch.setattr(features, "resolve_nba_current_event_identity", _fixed_identity)
    monkeypatch.setattr(features, "load_games", lambda _db, _sport: [])
    monkeypatch.setattr(
        forward_features, "hydrate_current_basketball_features",
        lambda *args, **kwargs: pytest.fail("W3RESET failure must not use cumulative features"),
    )
    req = SimpleNamespace(
        official_event_id="espn-401950001",
        event_start_time_utc=EVENT_START,
        home_team="espn-1",
        away_team="espn-2",
    )
    with pytest.raises(NBACurrentPregameFeatureError) as caught:
        hydration.hydrate_nba_features(
            object(), req, source_authorized=True, load_capture=lambda _package: None
        )
    assert caught.value.code == "NBA_SEASON_RESET_HISTORY_UNAVAILABLE"


def test_hydration_falls_back_to_cumulative_for_non_w3reset_active_regime(monkeypatch):
    seen = {}

    def cumulative(db, **kwargs):
        seen.update(db=db, kwargs=kwargs)
        return {
            "status": "PASS",
            "sport": "NBA",
            "official_event_id": "espn-401950001",
            "event_start_time_utc": EVENT_START,
        }

    monkeypatch.setattr(
        forward_features, "hydrate_current_basketball_features", cumulative
    )
    monkeypatch.setattr(hydration, "_active_nba_fit_regime", lambda _db: None)
    req = SimpleNamespace(
        official_event_id="espn-401950001",
        event_start_time_utc=EVENT_START,
        home_team="espn-1",
        away_team="espn-2",
    )
    # Stop after the builder runs; load_capture returns None so no attestation.
    assert hydration.hydrate_nba_features(
        object(), req, source_authorized=True, load_capture=lambda _package: None
    ) is None
    assert seen["kwargs"]["sport"] == "NBA"
    assert seen["kwargs"]["event_id"] == "espn-401950001"
