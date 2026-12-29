"""Regressions for NBA W3STD candidate binding and forward-feature parity."""

from __future__ import annotations

from datetime import date, timedelta
import hashlib
import json
from types import SimpleNamespace

import pytest

from basketball_team_event_specialist import (
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    TrainingGame,
    build_pregame_features,
)
from nba_fit_corpus_window import NBA_STD_LAST3_SEASONS
from v17 import nba_candidate_binding_producer as binding
from v17 import nba_candidate_forward_shadow as forward_shadow
from v17 import nba_team_event_certification_replay as replay


class _Query:
    def __init__(self, rows):
        self.rows = list(rows)
        self.filters = []
        self.orders = []
        self.window = (0, 10**9)

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, field, value):
        self.filters.append((field, value))
        return self

    def order(self, field, desc=False, **_kwargs):
        self.orders.append((field, desc))
        return self

    def range(self, start, end):
        self.window = (int(start), int(end))
        return self

    def execute(self):
        rows = [
            dict(row)
            for row in self.rows
            if all(row.get(field) == value for field, value in self.filters)
        ]
        for field, desc in reversed(self.orders):
            rows.sort(key=lambda row: str(row.get(field) or ""), reverse=desc)
        start, end = self.window
        return SimpleNamespace(data=rows[start : end + 1])


class _DB:
    def __init__(self, games, features):
        self.tables = {
            "wow_nba_training_games": [dict(row) for row in games],
            "wow_nba_pregame_feature_rows": [dict(row) for row in features],
        }

    def table(self, name):
        return _Query(self.tables.get(name, []))


def _training_game(game_id, season, day, home, away, home_score, away_score):
    return TrainingGame(
        game_id=game_id,
        sport="NBA",
        season=season,
        game_date=day,
        home_team_id=home,
        away_team_id=away,
        home_score=home_score,
        away_score=away_score,
    )


def _db_game(game):
    day = game.game_date.isoformat()
    return {
        "game_id": game.game_id,
        "settled": True,
        "season": game.season,
        "game_date": day,
        "scheduled_start_utc": f"{day}T23:00:00Z",
        "home_team_id": game.home_team_id,
        "away_team_id": game.away_team_id,
        "home_score": game.home_score,
        "away_score": game.away_score,
        "home_win": game.home_score > game.away_score,
        "source_provider": "SPORTSDATAVERSE_ESPN",
        "source_endpoint": "/nba/games",
        "source_retrieved_at": f"{day}T23:30:00Z",
        "source_payload_sha256": hashlib.sha256(game.game_id.encode()).hexdigest(),
    }


def _persisted_feature_rows(games):
    rows = []
    for feature in build_pregame_features(games, "NBA"):
        values = {
            name: float(value)
            for name, value in zip(FEATURE_NAMES, feature.values)
        }
        payload = {
            "sport": "NBA",
            "game_id": feature.game_id,
            "game_date": feature.game_date.isoformat(),
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "home_games_prior": feature.home_games_prior,
            "away_games_prior": feature.away_games_prior,
            "features": values,
        }
        rows.append(
            {
                "game_id": feature.game_id,
                "as_of": f"{feature.game_date.isoformat()}T12:00:00Z",
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "home_games_prior": feature.home_games_prior,
                "away_games_prior": feature.away_games_prior,
                "home_win_rate_prior": values["home_win_rate_prior"],
                "away_win_rate_prior": values["away_win_rate_prior"],
                "home_point_diff_prior": values["home_point_diff_prior"],
                "away_point_diff_prior": values["away_point_diff_prior"],
                "home_rest_days": int(values["home_rest_days_capped"]),
                "away_rest_days": int(values["away_rest_days_capped"]),
                "home_back_to_back": bool(values["home_back_to_back"]),
                "away_back_to_back": bool(values["away_back_to_back"]),
                "feature_payload": payload,
                "feature_payload_sha256": replay._sha256_json(payload),
            }
        )
    return rows


def _history_with_legacy_rows():
    games = []
    # These six prior games per event team are outside the approved fit window.
    for index in range(6):
        day = date(2023, 1, 2) + timedelta(days=index * 2)
        games.append(
            _training_game(
                f"legacy-home-{index}", 2023, day, "home", f"legacy-h-{index}",
                118 + index, 99,
            )
        )
        games.append(
            _training_game(
                f"legacy-away-{index}", 2023, day + timedelta(days=1),
                f"legacy-a-{index}", "away", 98, 107 + index,
            )
        )

    # Five prior games per event team inside W3STD_2024_2026.
    for index in range(5):
        day = date(2023, 10, 22) + timedelta(days=index * 2)
        games.append(
            _training_game(
                f"window-home-{index}", 2024, day, "home", f"window-h-{index}",
                120, 96 + index,
            )
        )
        games.append(
            _training_game(
                f"window-away-{index}", 2024, day + timedelta(days=1),
                f"window-a-{index}", "away", 94 + index, 109,
            )
        )

    games.append(
        _training_game("target", 2025, date(2024, 11, 1), "home", "away", 111, 109)
    )
    # The real regime requires all three complete seasons to be represented.
    games.append(
        _training_game("season-2026-dummy", 2026, date(2025, 10, 22), "x", "y", 101, 99)
    )
    return games


def test_w3std_corpus_rebuilds_features_instead_of_reusing_all_history_rows():
    games = _history_with_legacy_rows()
    raw_games = [_db_game(game) for game in games]
    persisted_features = _persisted_feature_rows(games)
    stored_target = next(row for row in persisted_features if row["game_id"] == "target")

    # The current all-history feature replay sees both the legacy and W3STD games.
    assert stored_target["home_games_prior"] == 11
    assert stored_target["away_games_prior"] == 11

    db = _DB(raw_games, persisted_features)
    filtered_games, fit_features = replay.load_governed_corpus(
        db,
        fit_regime=NBA_STD_LAST3_SEASONS,
    )

    target = next(row for row in fit_features if row["game_id"] == "target")
    assert {row["season"] for row in filtered_games} == {2024, 2025, 2026}
    assert target["home_games_prior"] == 5
    assert target["away_games_prior"] == 5
    assert target["feature_payload"] != stored_target["feature_payload"]

    expected_games = [game for game in games if game.season in {2024, 2025, 2026}]
    expected = next(
        row for row in build_pregame_features(expected_games, "NBA")
        if row.game_id == "target"
    )
    expected_values = {
        name: float(value)
        for name, value in zip(FEATURE_NAMES, expected.values)
    }
    assert target["feature_payload"]["features"] == expected_values
    assert target["feature_payload_sha256"] == replay._sha256_json(target["feature_payload"])


def test_w3std_forward_history_starts_at_the_window_and_keeps_this_season():
    games = [
        _training_game("legacy", 2023, date(2023, 1, 1), "h", "a", 100, 90),
        _training_game("s24", 2024, date(2024, 1, 1), "h", "a", 100, 90),
        _training_game("s25", 2025, date(2025, 1, 1), "h", "a", 100, 90),
        _training_game("s26", 2026, date(2026, 1, 1), "h", "a", 100, 90),
        _training_game("current", 2027, date(2026, 11, 1), "h", "a", 100, 90),
    ]
    w3std = forward_shadow._candidate_history_for_fit_regime(
        {"model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_20261215T133315Z"},
        games,
    )
    # Fitted window first, then this season's finals; nothing from before it.
    assert [game.game_id for game in w3std] == ["s24", "s25", "s26", "current"]

    incumbent = forward_shadow._candidate_history_for_fit_regime(
        {"model_artifact_version": "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z"},
        games,
    )
    assert incumbent == games


def test_w3std_forward_capture_requires_a_persisted_candidate_binding(monkeypatch):
    from v17 import nba_candidate_binding_producer as binding

    version = "NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_20261215T133315Z"
    observed = []

    def held(_db, requested_version):
        observed.append(requested_version)
        return {
            "status": "HOLD",
            "code": "CANDIDATE_BINDING_SCHEMA_UNAVAILABLE",
            "bindings_complete": False,
        }

    monkeypatch.setattr(binding, "build_candidate_binding_payload", held)
    with pytest.raises(forward_shadow.NBACandidateForwardShadowError) as caught:
        forward_shadow._require_candidate_binding(object(), version)

    assert observed == [version]
    assert caught.value.code == "CANDIDATE_BINDING_SCHEMA_UNAVAILABLE"
    assert caught.value.typed_failure == "MODEL_INPUTS_INSUFFICIENT"  # the model is not unavailable

    # Existing all-history candidate behavior remains unaffected by the W3STD guard.
    assert forward_shadow._require_candidate_binding(
        object(), "NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z"
    ) is None


_W3STD_VERSION = "NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_20261215T133315Z"


def test_w3std_empty_schedule_capture_is_a_completed_noop(monkeypatch):
    from datetime import datetime, timezone

    monkeypatch.setattr(
        forward_shadow,
        "load_candidate",
        lambda _db: {
            "model_artifact_version": _W3STD_VERSION,
            "capability_status": "SHADOW",
        },
    )
    now = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)
    result = forward_shadow.capture(
        object(),
        schedule_rows_fn=lambda _year: [],
        clock=lambda: now,
    )
    assert result["status"] == "COMPLETED"
    assert result["events_in_window"] == 0
    assert result["rows_scored"] == 0
    assert result["rows_inserted"] == 0

    # A nonempty capture still fails closed when the fitted seasons are absent.
    event = {
        "official_event_id": "espn-1",
        "event_game_date": date(2026, 12, 21),
        "event_start_time_utc": datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc),
        "home_team_id": "home",
        "away_team_id": "away",
        "source_snapshot_id": "snap",
        "source_observed_at": now,
    }
    with pytest.raises(forward_shadow.NBACandidateForwardShadowError) as caught:
        forward_shadow.build_capture_rows(
            {"model_artifact_version": _W3STD_VERSION},
            [event],
            [],
            knowledge_cutoff=now,
            verified_window=[
                _training_game("s24", 2024, date(2024, 1, 1), "h", "a", 100, 90),
            ],
        )
    assert caught.value.code == "NBA_FIT_CORPUS_SEASON_ABSENT"


def _window_corpus():
    games = [
        _training_game("s24", 2024, date(2024, 1, 1), "h", "a", 100, 90),
        _training_game("s25", 2025, date(2025, 1, 1), "h", "a", 101, 90),
        _training_game("s26", 2026, date(2026, 1, 1), "h", "a", 102, 90),
        _training_game("current", 2027, date(2026, 11, 1), "h", "a", 103, 90),
    ]
    raw = [_db_game(game) for game in games]
    return games, raw, _persisted_feature_rows(games)


def test_w3std_capture_rejects_a_window_game_written_after_the_binding_read():
    from datetime import datetime, timezone

    games, raw, features = _window_corpus()
    window_raw = [row for row in raw if row["season"] in {2024, 2025, 2026}]
    dataset_hash = replay.fit_window_dataset_sha256(window_raw)
    assert dataset_hash
    db = _DB(raw, features)
    stored = datetime(2026, 11, 2, tzinfo=timezone.utc)
    cutoff = datetime(2026, 12, 20, tzinfo=timezone.utc)
    settled = [(game, stored) for game in games]
    candidate = {
        "model_artifact_version": _W3STD_VERSION,
        "training_dataset_hash": dataset_hash,
    }

    verified = forward_shadow._verified_window_for_capture(db, candidate, settled, cutoff)
    assert [game.game_id for game in verified] == ["s24", "s25", "s26"]

    extra = _training_game("late-window", 2026, date(2026, 3, 1), "h", "a", 110, 90)
    with pytest.raises(forward_shadow.NBACandidateForwardShadowError) as caught:
        forward_shadow._verified_window_for_capture(
            db, candidate, settled + [(extra, stored)], cutoff
        )
    assert caught.value.code == "CANDIDATE_TRAINING_EVENT_ID_SET_MISMATCH"
    assert caught.value.typed_failure == "MODEL_INPUTS_INSUFFICIENT"
