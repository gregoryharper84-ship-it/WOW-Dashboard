from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

import basketball_specialist_pipeline as pipeline
from basketball_team_event_specialist import (
    FEATURE_NAMES,
    FeatureRow,
    TrainingGame,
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
