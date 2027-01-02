"""Focused tests for the W3RESET current-pregame feature producer (#1950)."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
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
    load_nonstandings_event_ids,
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
# The real regime and its real pinned exclusion list; only the season size is
# reduced to the four previous-season games in these fixtures.
def _schedule(*ids, season_type="2", kind="STD"):
    return [{"game_id": i, "season_type": season_type, "type_abbreviation": kind} for i in ids]


STANDINGS = {name: True for name in ("c1", "c2", "c3", "c4", "x0", "x1", "x2", "x3")}
REGIME = replace(NBA_SEASON_RESET_LAST3_SEASONS, max_games_per_season=4)
SCHEDULE_URL = (
    "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/"
    "espn_nba_schedules/nba_schedule_{}.csv"
)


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
    endpoint: str | None = None,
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
        source_endpoint=SCHEDULE_URL.format(season) if endpoint is None else endpoint,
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
        fit_regime=REGIME,
        current_standings=STANDINGS,
    )
    clean_values, clean_audit = build_nba_season_reset_current_features(
        history,
        target_date=TARGET_DATE,
        home_team_id="espn-1",
        away_team_id="espn-2",
        fit_regime=REGIME,
        current_standings=STANDINGS,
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
        fit_regime=REGIME,
        current_standings=STANDINGS,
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
        fit_regime=REGIME,
        current_standings=STANDINGS,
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
        fit_regime=REGIME,
        current_standings=STANDINGS,
    )
    assert values == baseline
    assert audit["prior_history_sha256"] == baseline_audit["prior_history_sha256"]
    assert audit["feature_as_of"] == "2026-10-22"


def test_w3reset_current_features_require_previous_season_form_for_both_teams():
    # Same number of previous-season games, but none for espn-2.
    history = [
        replace(game, home_team_id="espn-5") if game.season == 2026 and game.home_team_id == "espn-2" else game
        for game in _history()
    ]
    with pytest.raises(NBACurrentPregameFeatureError) as caught:
        build_nba_season_reset_current_features(
            history,
            target_date=TARGET_DATE,
            home_team_id="espn-1",
            away_team_id="espn-2",
            fit_regime=REGIME,
            current_standings=STANDINGS,
        )
    assert caught.value.code == "NBA_SEASON_RESET_PREVIOUS_SEASON_MISSING"


def test_w3reset_current_features_reject_duplicate_history_identity():
    history = _history()
    with pytest.raises(NBACurrentPregameFeatureError) as caught:
        build_nba_season_reset_current_features(
            [*history, history[-1]],
            target_date=TARGET_DATE,
            home_team_id="espn-1",
            away_team_id="espn-2",
            fit_regime=REGIME,
            current_standings=STANDINGS,
        )
    assert caught.value.code == "NBA_HISTORY_IDENTITY_DUPLICATE_OR_MISSING"


def test_hydrate_w3reset_builds_scorer_ready_package_and_rejects_provider_mix(monkeypatch):
    monkeypatch.setattr(features, "load_history_rows", lambda _db, _seasons: _history())
    package = hydrate_nba_regime_current_features(
        object(),
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        fit_regime=REGIME,
        nba_identity_resolver=_fixed_identity,
        schedule_rows_fn=lambda _season: _schedule(*STANDINGS),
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
    monkeypatch.setattr(features, "load_history_rows", lambda _db, _seasons: mixed)
    with pytest.raises(NBACurrentPregameFeatureError) as caught:
        hydrate_nba_regime_current_features(
            object(),
            event_start_time=EVENT_START,
            home_team_alias="espn-1",
            away_team_alias="espn-2",
            fit_regime=REGIME,
            nba_identity_resolver=_fixed_identity,
        schedule_rows_fn=lambda _season: _schedule(*STANDINGS),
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
        ("NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z", None),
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
    return [
        _game(f"prev-home-{previous}", previous, prior_day, "espn-1", "espn-3", 110, 100),
        _game(f"prev-home2-{previous}", previous, prior_day + timedelta(days=1), "espn-2", "espn-4", 105, 95),
        _game(f"prev-away-{previous}", previous, prior_day + timedelta(days=4), "espn-4", "espn-1", 101, 98),
        _game(f"prev-away2-{previous}", previous, prior_day + timedelta(days=5), "espn-2", "espn-3", 108, 102),
        _game("cur-1", target_season, target_date - timedelta(days=4), "espn-1", "espn-3", 112, 104),
        _game("cur-2", target_season, target_date - timedelta(days=3), "espn-2", "espn-4", 99, 101),
        _game("cur-3", target_season, target_date - timedelta(days=2), "espn-1", "espn-4", 115, 110),
        _game("cur-4", target_season, target_date - timedelta(days=1), "espn-2", "espn-3", 97, 95),
    ]


def test_server_hydration_selects_w3reset_producer_and_scorer_consumes_package(monkeypatch, tmp_path):
    from v17.nba_event_identity import schedule_season_year

    now = datetime.now(timezone.utc).replace(microsecond=0)
    tip = now + timedelta(hours=2)
    target_date = tip.astimezone(ZoneInfo("America/New_York")).date()
    target_season = schedule_season_year(tip)
    history = _dynamic_history(target_date, target_season)
    # Pin whichever season is the previous one today, so this test cannot expire.
    manifest = tmp_path / "nonstandings.json"
    manifest.write_text(json.dumps(
        {"seasons": {str(target_season - 1): {"excluded_event_ids": []}}}
    ), encoding="utf-8")
    reset_regime = replace(
        REGIME,
        seasons=(target_season - 1,),
        manifest_path=manifest,
        manifest_sha256=sha256(manifest.read_bytes()).hexdigest(),
    )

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
    monkeypatch.setattr(features, "load_history_rows", lambda _db, _seasons: history)
    monkeypatch.setattr(features, "resolve_nba_current_event_identity", dynamic_identity)
    monkeypatch.setattr(
        features, "_schedule_rows", lambda _season: _schedule("cur-1", "cur-2", "cur-3", "cur-4")
    )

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
    monkeypatch.setattr(features, "load_history_rows", lambda _db, _seasons: [])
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


def _build(games, **overrides):
    return build_nba_season_reset_current_features(games, **{
        "target_date": TARGET_DATE, "home_team_id": "espn-1", "away_team_id": "espn-2",
        "fit_regime": REGIME, "current_standings": STANDINGS, **overrides,
    })


def _real_previous_season() -> list[TrainingGame]:
    path = (
        Path(features.__file__).parents[1]
        / "data" / "nba_season_isolated_challenger_prior_games_v1.json"
    )
    data = json.loads(path.read_text("utf-8"))
    return [
        _game(gid, 2026, date.fromisoformat(day), home, away, int(hs), int(as_))
        for gid, day, home, away, hs, as_ in data
    ]


def test_postseason_games_in_the_store_do_not_change_the_serving_row():
    """The defect on #3448: fit excluded these rows and serving kept them."""
    clean = _real_previous_season()
    excluded = sorted(load_nonstandings_event_ids(NBA_SEASON_RESET_LAST3_SEASONS)[2026])
    assert len(clean) == 1230 and "401859967" in excluded
    home, away = clean[0].home_team_id, clean[0].away_team_id
    dirty = clean + [
        _game(f"espn-{eid}", 2026, date(2026, 6, 13), home, away, 90, 140) for eid in excluded
    ]
    args = {"home_team_id": home, "away_team_id": away, "fit_regime": NBA_SEASON_RESET_LAST3_SEASONS}
    clean_values, clean_audit = _build(clean, **args)
    values, audit = _build(dirty, **args)
    assert values == clean_values
    assert audit["prior_history_sha256"] == clean_audit["prior_history_sha256"]
    assert audit["home_latest_prior_game_date"] == clean_audit["home_latest_prior_game_date"]
    assert audit["nonstandings_games_excluded"] == len(excluded) == 96
    assert audit["standings_games_by_season"] == {"2026": 1230, "2027": 0}
    assert audit["standings_manifest_sha256"] == NBA_SEASON_RESET_LAST3_SEASONS.manifest_sha256


@pytest.mark.parametrize("rows", [
    [],
    _schedule("cup", kind=""),
    _schedule("cup", season_type=""),
    _schedule("cup") + _schedule("cup", kind="CC"),
])
def test_current_season_game_without_standings_proof_holds(rows):
    """An older snapshot could admit a Cup final with no game type."""
    game = _game("espn-cup", 2027, date(2026, 10, 20), "espn-1", "espn-2", 130, 90)
    flags = {**STANDINGS, **features.schedule_standings_flags(rows)}
    with pytest.raises(NBACurrentPregameFeatureError) as caught:
        _build([*_history(), game], current_standings=flags)
    assert caught.value.code == "NBA_CURRENT_SEASON_STANDINGS_PROVENANCE_UNVERIFIED"


@pytest.mark.parametrize("rows", [_schedule("cup", kind="CC"), _schedule("cup", season_type="3")])
def test_proven_nonstandings_current_game_is_left_out(rows):
    game = _game("espn-cup", 2027, date(2026, 10, 20), "espn-1", "espn-2", 130, 90)
    flags = {**STANDINGS, **features.schedule_standings_flags(rows)}
    values, audit = _build([*_history(), game], current_standings=flags)
    clean, clean_audit = _build(_history())
    assert values == clean
    assert audit["prior_history_sha256"] == clean_audit["prior_history_sha256"]
    assert audit["nonstandings_games_excluded"] == 1


def test_prefixed_and_bare_ids_of_one_event_are_a_duplicate():
    alias = replace(_history()[-1], game_id="espn-c4")
    with pytest.raises(NBACurrentPregameFeatureError) as caught:
        _build([*_history(), alias])
    assert caught.value.code == "NBA_HISTORY_IDENTITY_DUPLICATE_OR_MISSING"


def test_previous_season_fewer_than_full_count_is_accepted():
    # Fit accepts a season with fewer games than the season size limit.
    fewer = [g for g in _history() if g.game_id != "p1"]
    values, audit = _build(fewer)
    assert audit["standings_games_by_season"] == {"2026": 3, "2027": 4}
    assert audit["home_previous_season_games"] == 1
    assert audit["away_previous_season_games"] == 2
    assert values  # features still build from the shorter previous season


def test_incomplete_overfull_or_unpinned_seasons_hold():
    extra = [_game(f"x{i}", 2027, date(2026, 10, 20), "espn-7", "espn-8", 100, 90) for i in range(4)]
    previous_extra = _game("p9", 2026, date(2026, 4, 7), "espn-1", "espn-2", 100, 90)
    for games, overrides, code in (
        ([g for g in _history() if g.season != 2026], {}, "NBA_SEASON_RESET_PREVIOUS_SEASON_INCOMPLETE"),
        ([*_history(), previous_extra], {}, "NBA_SEASON_RESET_PREVIOUS_SEASON_OVERFLOW"),
        ([*_history(), *extra], {}, "NBA_CURRENT_SEASON_STANDINGS_OVERFLOW"),
        (_history(), {"target_season": 2028}, "NBA_SEASON_RESET_PREVIOUS_SEASON_UNPINNED"),
        (_history(), {"fit_regime": replace(REGIME, manifest_sha256="0" * 64)},
         "NBA_FIT_CORPUS_MANIFEST_DIGEST_MISMATCH"),
    ):
        with pytest.raises(NBACurrentPregameFeatureError) as caught:
            _build(games, **overrides)
        assert caught.value.code == code


def test_history_read_is_limited_to_two_seasons_and_paginates(monkeypatch):
    monkeypatch.setattr(features, "PAGE_SIZE", 2)
    calls = []

    class Query:
        def table(self, name):
            calls.append(("table", name))
            return self

        def select(self, _columns):
            return self

        def eq(self, *args):
            calls.append(("eq", *args))
            return self

        def in_(self, *args):
            calls.append(("in", *args))
            return self

        def order(self, column):
            calls.append(("order", column))
            return self

        def range(self, start, end):
            self.window = (start, end)
            return self

        def execute(self):
            start, end = self.window
            return SimpleNamespace(data=[{"n": n} for n in range(5)][start:end + 1])

    rows = features.load_history_rows(Query(), (2027, 2026))
    assert [row["n"] for row in rows] == [0, 1, 2, 3, 4]
    assert calls[:5] == [
        ("table", "wow_nba_training_games"), ("eq", "settled", True),
        ("in", "season", [2026, 2027]), ("order", "game_date"), ("order", "game_id"),
    ]
    assert calls.count(("in", "season", [2026, 2027])) == 3


def test_hydration_builds_from_database_rows_as_the_table_returns_them():
    """The NBA table has no sport column; the loader must supply the identity."""
    columns = features._HISTORY_COLUMNS.split(",")
    assert "sport" not in columns
    stored = [
        {name: value.isoformat() if isinstance(value, date) else value
         for name in columns for value in (getattr(game, name),)}
        for game in _history() if game.season in (2026, 2027)
    ]

    class Table:
        def __getattr__(self, _name):
            return lambda *_args, **_kwargs: self

        def execute(self):
            return SimpleNamespace(data=stored)

    package = hydrate_nba_regime_current_features(
        Table(),
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        fit_regime=REGIME,
        nba_identity_resolver=_fixed_identity,
        schedule_rows_fn=lambda _season: _schedule(*STANDINGS),
    )
    expected, _ = _build(_history())
    assert package["status"] == "PASS"
    assert package["features"] == expected


@pytest.mark.parametrize("row, holds", [
    ({}, True),
    ({"status_type_name": "STATUS_SCHEDULED", "status_type_completed": "false"}, True),
    ({"type_abbreviation": ""}, True),
    ({"home_id": "7", "away_id": "8"}, False),
    ({"type_abbreviation": "CC"}, False),
    ({"status_type_name": "STATUS_POSTPONED"}, False),
    ({"game_date": TARGET_DATE.isoformat()}, False),
])
def test_an_earlier_team_game_missing_from_the_store_holds(monkeypatch, row, holds):
    missed = {
        "game_id": "999", "season_type": "2", "type_abbreviation": "STD",
        "game_date": "2026-10-21", "home_id": "1", "away_id": "6",
        "status_type_name": "STATUS_FINAL", "status_type_completed": "true", **row,
    }
    monkeypatch.setattr(features, "load_history_rows", lambda _db, _seasons: _history())

    def hydrate():
        return hydrate_nba_regime_current_features(
            object(),
            event_start_time=EVENT_START,
            home_team_alias="espn-1",
            away_team_alias="espn-2",
            fit_regime=REGIME,
            nba_identity_resolver=_fixed_identity,
            schedule_rows_fn=lambda _season: [*_schedule(*STANDINGS), missed],
        )

    if not holds:
        assert hydrate()["status"] == "PASS"
        return
    with pytest.raises(NBACurrentPregameFeatureError) as caught:
        hydrate()
    assert caught.value.code == "NBA_CURRENT_SEASON_HISTORY_INCOMPLETE"


def _legacy_calendar_year_history():
    """The 2026-09-24 ingest stores Oct-Dec season-2027 rows under the 2026 link."""
    return [
        replace(game, source_endpoint=SCHEDULE_URL.format(2026))
        if game.season == 2027 else game
        for game in _history()
    ]


def test_stored_calendar_year_release_link_does_not_hold_proven_standings():
    values, audit = _build(_legacy_calendar_year_history())
    expected, clean_audit = _build(_history())
    assert values == expected
    assert audit["prior_history_sha256"] == clean_audit["prior_history_sha256"]
    assert audit["standings_games_by_season"] == {"2026": 4, "2027": 4}


def test_stored_calendar_year_link_still_holds_without_schedule_proof():
    unproven = _game(
        "espn-x9", 2027, date(2026, 10, 20), "espn-7", "espn-8", 100, 90,
        endpoint=SCHEDULE_URL.format(2026),
    )
    games = [game for game in _legacy_calendar_year_history() if game.game_id != "c4"]
    with pytest.raises(NBACurrentPregameFeatureError) as caught:
        _build([*games, unproven])
    assert caught.value.code == "NBA_CURRENT_SEASON_STANDINGS_PROVENANCE_UNVERIFIED"
    assert caught.value.detail == "espn-x9"


def test_mixed_provider_proven_nonstandings_row_does_not_hold(monkeypatch):
    cup = _game(
        "espn-cup", 2027, date(2026, 10, 20), "espn-1", "espn-2", 130, 90,
        provider="BALLDONTLIE",
    )
    monkeypatch.setattr(
        features, "load_history_rows", lambda _db, _seasons: [*_history(), cup]
    )
    package = hydrate_nba_regime_current_features(
        object(),
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        fit_regime=REGIME,
        nba_identity_resolver=_fixed_identity,
        schedule_rows_fn=lambda _season: [
            *_schedule(*STANDINGS), *_schedule("cup", kind="CC")
        ],
    )
    assert package["status"] == "PASS"
    assert package["feature_audit"]["nonstandings_games_excluded"] == 1


def test_malformed_proven_nonstandings_row_does_not_hold(monkeypatch):
    malformed = replace(
        _game("espn-cup-bad", 2027, date(2026, 10, 20), "espn-1", "espn-2", 130, 90),
        away_team_id="espn-1",
    )
    monkeypatch.setattr(
        features, "load_history_rows", lambda _db, _seasons: [*_history(), malformed]
    )
    package = hydrate_nba_regime_current_features(
        object(),
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        fit_regime=REGIME,
        nba_identity_resolver=_fixed_identity,
        schedule_rows_fn=lambda _season: [
            *_schedule(*STANDINGS), *_schedule("cup-bad", kind="CC")
        ],
    )
    assert package["status"] == "PASS"
    assert package["feature_audit"]["nonstandings_games_excluded"] == 1


def test_hydrate_accepts_stored_calendar_year_rows_with_schedule_proof(monkeypatch):
    monkeypatch.setattr(
        features, "load_history_rows", lambda _db, _seasons: _legacy_calendar_year_history()
    )
    package = hydrate_nba_regime_current_features(
        object(),
        event_start_time=EVENT_START,
        home_team_alias="espn-1",
        away_team_alias="espn-2",
        fit_regime=REGIME,
        nba_identity_resolver=_fixed_identity,
        schedule_rows_fn=lambda _season: _schedule(*STANDINGS),
    )
    expected, _ = _build(_history())
    assert package["status"] == "PASS"
    assert package["features"] == expected
