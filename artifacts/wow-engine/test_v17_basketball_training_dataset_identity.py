from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

import basketball_specialist_pipeline as pipeline
from basketball_team_event_specialist import (
    FEATURE_NAMES,
    FeatureRow,
    TrainingGame,
    build_pregame_features,
)


def _game(game_id: str, *, source_hash: str = "a" * 64) -> TrainingGame:
    return TrainingGame(
        game_id=game_id,
        sport="NBA",
        season=2024,
        game_date=date(2024, 1, 2),
        home_team_id="1610612738",
        away_team_id="1610612744",
        home_score=110,
        away_score=104,
        source_provider="BALLSPORTS",
        source_endpoint="/nba/games",
        source_retrieved_at="2024-01-03T04:00:00Z",
        source_payload_sha256=source_hash,
    )


def _feature(game_id: str, *, first_value: float = 0.1) -> FeatureRow:
    values = [0.0] * len(FEATURE_NAMES)
    values[0] = first_value
    return FeatureRow(
        game_id=game_id,
        sport="NBA",
        game_date=date(2024, 1, 2),
        home_games_prior=20,
        away_games_prior=19,
        values=tuple(values),
        outcome=1,
    )


def test_training_dataset_manifest_is_deterministic_and_source_bound():
    games = [_game("g1"), _game("g2", source_hash="b" * 64)]
    features = [_feature("g1"), _feature("g2", first_value=0.2)]

    first = pipeline._training_dataset_identity(
        "NBA", games, features, provenance_complete=True,
    )
    reordered = pipeline._training_dataset_identity(
        "NBA", list(reversed(games)), list(reversed(features)),
        provenance_complete=True,
    )

    assert first == reordered
    assert len(first["training_dataset_hash"]) == 64
    assert first["training_dataset_hash_scope"] == pipeline.TRAINING_DATASET_HASH_SCOPE
    assert first["training_event_ids_sha256"] == pipeline.game_id_set_sha256(
        ["g1", "g2"], sport="NBA",
    )
    assert first["training_corpus_row_count"] == 2
    assert first["training_feature_row_count"] == 2


def test_training_dataset_manifest_changes_on_source_or_feature_change():
    games = [_game("g1"), _game("g2", source_hash="b" * 64)]
    features = [_feature("g1"), _feature("g2", first_value=0.2)]
    original = pipeline._training_dataset_identity(
        "NBA", games, features, provenance_complete=True,
    )

    changed_source = pipeline._training_dataset_identity(
        "NBA",
        [_game("g1", source_hash="c" * 64), games[1]],
        features,
        provenance_complete=True,
    )
    changed_feature = pipeline._training_dataset_identity(
        "NBA",
        games,
        [_feature("g1", first_value=0.9), features[1]],
        provenance_complete=True,
    )

    assert changed_source["training_dataset_hash"] != original["training_dataset_hash"]
    assert changed_feature["training_dataset_hash"] != original["training_dataset_hash"]
    assert changed_source["training_event_ids_sha256"] == original["training_event_ids_sha256"]
    assert changed_feature["training_event_ids_sha256"] == original["training_event_ids_sha256"]


def test_incomplete_provenance_does_not_fabricate_training_dataset_hash():
    game = replace(_game("g1"), source_endpoint="", source_payload_sha256="")
    result = pipeline._training_dataset_identity(
        "NBA", [game], [_feature("g1")], provenance_complete=False,
    )
    assert result["training_dataset_hash"] is None
    assert result["training_event_ids_sha256"] == pipeline.game_id_set_sha256(
        ["g1"], sport="NBA",
    )


def test_complete_provenance_rejects_missing_source_commitment():
    game = replace(_game("g1"), source_payload_sha256="")
    with pytest.raises(ValueError, match="BASKETBALL_TRAINING_DATASET_PROVENANCE_INVALID"):
        pipeline._training_dataset_identity(
            "NBA", [game], [_feature("g1")], provenance_complete=True,
        )


def test_event_id_set_digest_is_order_independent_and_sport_scoped():
    nba = pipeline.game_id_set_sha256(["g1", "g2"], sport="NBA")
    assert nba == pipeline.game_id_set_sha256(["g2", "g1"], sport="NBA")
    assert nba != pipeline.game_id_set_sha256(["g1", "g2"], sport="WNBA")
    with pytest.raises(ValueError, match="BASKETBALL_TRAINING_GAME_ID_SET_INVALID"):
        pipeline.game_id_set_sha256(["g1", "g1"], sport="NBA")


def test_training_code_identity_records_exact_source_file_hashes():
    digest, manifest = pipeline._training_code_identity()
    assert len(digest) == 64
    assert manifest
    assert {item["path"] for item in manifest} == set(pipeline.TRAINING_CODE_FILES)
    assert all(len(item["sha256"]) == 64 for item in manifest)


# --- The real feature builder skips games until both teams have enough history,
# --- so these tests use build_pregame_features instead of hand-made rows.

def _season(sport: str, *, teams: int = 6, rounds: int = 60) -> list[TrainingGame]:
    """A round-robin schedule: every team plays once per date, scores vary."""
    ids = [f"t{i}" for i in range(teams)]
    games = []
    for day in range(rounds):
        turn = day % (teams - 1)
        order = [ids[0]] + ids[1:][turn:] + ids[1:][:turn]
        for slot in range(teams // 2):
            home, away = order[slot], order[-1 - slot]
            if day % 2:
                home, away = away, home
            edge = (int(home[1:]) - int(away[1:])) * 2 + (5 if (day * 7 + slot * 3) % 5 < 3 else -6)
            games.append(TrainingGame(
                game_id=f"{sport}-{day:03d}-{slot}", sport=sport, season=2024,
                game_date=date(2024, 1, 1) + timedelta(days=day),
                home_team_id=home, away_team_id=away,
                home_score=100 + (edge if edge else 1), away_score=100,
                source_provider="SPORTSDATAVERSE_ESPN", source_endpoint="https://example.test/games",
                source_retrieved_at="2024-06-01T00:00:00Z",
                source_payload_sha256=f"{day * 10 + slot:064x}",
            ))
    return games


@pytest.mark.parametrize("sport", ["NBA", "WNBA"])
def test_games_without_enough_history_do_not_block_the_dataset_identity(sport):
    games = _season(sport)
    features = build_pregame_features(games, sport)
    assert 0 < len(features) < len(games)

    result = pipeline._training_dataset_identity(
        sport, games, features, provenance_complete=True,
    )

    assert len(result["training_dataset_hash"]) == 64
    assert result["training_corpus_row_count"] == len(games)
    assert result["training_feature_row_count"] == len(features)
    assert result["training_event_ids_sha256"] == pipeline.game_id_set_sha256(
        [g.game_id for g in games], sport=sport,
    )


def test_every_single_dropped_feature_row_is_still_rejected():
    games = _season("NBA", rounds=12)
    features = build_pregame_features(games, "NBA")
    assert features
    for lost in range(len(features)):
        with pytest.raises(ValueError, match="BASKETBALL_TRAINING_DATASET_FEATURE_IDENTITY_MISMATCH"):
            pipeline._training_dataset_identity(
                "NBA", games, features[:lost] + features[lost + 1:], provenance_complete=True,
            )


def test_feature_rows_outside_the_corpus_or_duplicated_are_still_rejected():
    games = _season("NBA")
    features = build_pregame_features(games, "NBA")
    for bad in (
        features + [replace(features[-1], game_id="not-in-corpus")],
        features + [features[-1]],
    ):
        with pytest.raises(ValueError, match="BASKETBALL_TRAINING_DATASET_FEATURE_IDENTITY_MISMATCH"):
            pipeline._training_dataset_identity("NBA", games, bad, provenance_complete=True)


def test_required_history_matches_the_builder_including_same_day_games():
    games = _season("NBA", rounds=15)
    # A second game on one date must not count as history for that date.
    games.append(replace(games[13], game_id="same-day-rematch"))
    # One experienced team is not enough: the newcomer has no history yet.
    games.append(replace(games[-2], game_id="newcomer-home", home_team_id="t9"))
    games.append(replace(games[-3], game_id="newcomer-away", away_team_id="t8"))
    expected = {row.game_id for row in build_pregame_features(games, "NBA")}
    assert pipeline._game_ids_with_required_history(games) == expected
    assert pipeline._game_ids_with_required_history(list(reversed(games))) == expected


class _RecordingDb:
    """Serves settled games to load_games and records every write."""

    def __init__(self, games):
        self.rows = [
            {**{k: getattr(g, k) for k in (
                "game_id", "season", "home_team_id", "away_team_id", "home_score", "away_score",
                "source_provider", "source_endpoint", "source_retrieved_at", "source_payload_sha256",
            )}, "game_date": g.game_date.isoformat()}
            for g in games
        ]
        self.writes: list[tuple[str, dict]] = []

    def table(self, name):
        return _RecordingQuery(self, name)


class _RecordingQuery:
    def __init__(self, db, name):
        self.db, self.name, self.window, self.payload = db, name, None, None

    def select(self, *_args, **_kwargs):
        return self

    eq = order = limit = select

    def range(self, start, end):
        self.window = (start, end)
        return self

    def insert(self, payload, **_kwargs):
        self.payload = payload
        return self

    upsert = insert

    def execute(self):
        if self.payload is not None:
            self.db.writes.append((self.name, self.payload))
            return SimpleNamespace(data=[self.payload])
        if self.name.endswith("_training_games"):
            start, end = self.window
            return SimpleNamespace(data=self.db.rows[start:end + 1])
        return SimpleNamespace(data=[])


def test_fit_and_persist_saves_a_shadow_fit_with_nothing_stubbed():
    db = _RecordingDb(_season("WNBA", rounds=420))

    result = pipeline.fit_and_persist("WNBA", client=db, provenance_complete=True)

    saved = dict(db.writes)
    artifact = saved["wow_basketball_team_event_model_artifacts"]
    assert artifact["model_artifact_version"] == result["model_artifact_version"]
    assert artifact["promoted"] is False and artifact["active"] is False
    payload = artifact["artifact_payload"]
    assert len(payload["training_dataset_hash"]) == 64
    assert payload["training_feature_row_count"] < payload["training_corpus_row_count"]
    assert "wow_basketball_team_event_calibrators" in saved
