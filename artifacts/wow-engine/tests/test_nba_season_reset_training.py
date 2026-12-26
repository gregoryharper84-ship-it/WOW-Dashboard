"""Daily NBA fits use season-reset team form, end to end (#1950, Class C).

Fit, link, replay and forward capture must all build the same features. The
older three-season (W3STD) artifacts keep working under their own design.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta, timezone
import re

import pytest

import basketball_specialist_pipeline as pipeline
from basketball_team_event_specialist import FEATURE_SCHEMA_VERSION as CUMULATIVE_SCHEMA
from basketball_team_event_specialist import TrainingGame, build_pregame_features
from nba_fit_corpus_window import (
    NBA_SEASON_RESET_LAST3_SEASONS,
    NBA_STD_LAST3_SEASONS,
    fit_regime_for_version,
)
from nba_season_isolated_features import FEATURE_SCHEMA_VERSION as RESET_SCHEMA
from nba_season_isolated_features import build_season_isolated_features
from tests import test_nba_w3std_model_link_e2e as link
from v17 import nba_candidate_binding_producer as producer
from v17 import nba_candidate_forward_shadow as shadow
from v17.nba_team_event_certification_replay import (
    load_governed_corpus,
    run_nba_team_event_certification_replay,
)

TAG = "W3RESET_2024_2026"


@pytest.fixture(autouse=True)
def _longer_seasons(monkeypatch):
    """Two fitted seasons must still leave 350 games before the holdout."""
    monkeypatch.setattr(link, "SEASON_DAYS", 90)


def _db():
    games = [row for season in (2023, 2024, 2025, 2026) for row in link._season(season)]
    return link._FakeDB({
        "wow_nba_training_games": games,
        "wow_nba_pregame_feature_rows": link._feature_rows(games),
        link.ARTIFACT_TABLE: [link._existing_artifact_sentinel()],
        link.CALIBRATOR_TABLE: [],
        link.CERTIFICATION_TABLE: [],
    })


def _fitted():
    db = _db()
    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    return db, fit, link._artifact_row(db, fit["model_artifact_version"])


def test_daily_nba_regime_is_the_season_reset_design():
    assert pipeline.FIT_CORPUS_REGIMES == {"NBA": NBA_SEASON_RESET_LAST3_SEASONS}
    regime = NBA_SEASON_RESET_LAST3_SEASONS
    assert regime.tag == TAG and regime.seasons == NBA_STD_LAST3_SEASONS.seasons
    assert regime.manifest_sha256 == NBA_STD_LAST3_SEASONS.manifest_sha256


@pytest.mark.parametrize("version, expected", [
    ("NBA_TEAM_EVENT_LOGISTIC_V1_W3RESET_2024_2026_20261222T133000Z", NBA_SEASON_RESET_LAST3_SEASONS),
    ("NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_20261221T160738Z", NBA_STD_LAST3_SEASONS),
    ("NBA_TEAM_EVENT_LOGISTIC_V1_20261124T133404Z", None),
    ("", None), (None, None),
])
def test_each_artifact_version_maps_to_the_design_it_was_fitted_with(version, expected):
    assert fit_regime_for_version(version) is expected


def test_fit_saves_an_inactive_season_reset_model_without_touching_the_registered_one():
    db, fit, row = _fitted()
    assert re.fullmatch(rf"NBA_TEAM_EVENT_LOGISTIC_V1_{TAG}_\d{{8}}T\d{{6}}Z", row["model_artifact_version"])
    assert row["feature_schema_version"] == row["artifact_payload"]["feature_schema_version"] == RESET_SCHEMA
    assert row["promoted"] is False and row["active"] is False
    assert fit["persisted_status"] == "SHADOW" and fit["provenance_complete"] is False
    assert fit["fit_corpus_regime"]["feature_design"] == "SEASON_RESET_FORM"
    assert db.tables[link.CERTIFICATION_TABLE] == []
    assert link._artifact_row(db, link.EXISTING_VERSION) == link._existing_artifact_sentinel()
    # 2023-24 only supplies last season's form; it is never a training row.
    assert row["artifact_payload"]["train_start_date"] >= "2024-11-01"
    paths = [f["path"] for f in row["artifact_payload"]["training_code_manifest"]]
    assert {"nba_season_isolated_features.py", "nba_fit_corpus_window.py"} <= set(paths)


def test_new_model_links_and_replays_on_the_features_it_was_fitted_on():
    db, fit, row = _fitted()
    version = row["model_artifact_version"]
    assert fit["candidate_corpus_binding"]["status"] == "BINDING_PERSISTED", fit
    assert fit["candidate_corpus_binding"]["runtime_ready"] is True
    receipt = producer.persist_candidate_corpus_binding(db, version)
    assert receipt["status"] == "BINDING_ALREADY_PERSISTED", receipt
    assert receipt["persisted"] is False
    surfaced = producer.build_candidate_binding_payload(db, version)
    assert surfaced["status"] == "BINDING_COMPLETE", surfaced["blockers"]

    games, features = load_governed_corpus(db, fit_regime=NBA_SEASON_RESET_LAST3_SEASONS)
    expected = {f.game_id: f.values for f in build_season_isolated_features(link._training_games(games), "NBA")}
    assert {f["game_id"] for f in features} == set(expected)
    for item in features:
        assert item["feature_schema_version"] == RESET_SCHEMA
        assert tuple(item["feature_payload"]["features"].values()) == expected[item["game_id"]]

    replay = run_nba_team_event_certification_replay(db, candidate_binding=surfaced["binding"])
    assert replay["numerical_replay_status"] == "PASS", replay["blockers"]
    assert replay["pregame_corpus"]["feature_reconstruction_status"] == "PASS"
    assert replay["pregame_corpus"]["training_dataset_hash_recomputed"] is True
    assert replay["probability_publishable"] is False and replay["can_execute"] is False


def test_changed_score_breaks_the_link():
    db, _fit, row = _fitted()
    bound_before = copy.deepcopy(row)
    assert bound_before["calibrator_id"] is not None
    assert bound_before["ordered_corpus_manifest_sha256"] is not None
    game = next(g for g in db.tables["wow_nba_training_games"] if g["season"] == 2026)
    game["home_score"] += 1 if game["home_win"] else -1
    receipt = producer.persist_candidate_corpus_binding(db, row["model_artifact_version"])
    assert receipt["status"] == "HOLD"
    assert "CANDIDATE_TRAINING_DATASET_HASH_MISMATCH" in receipt["blockers"]
    # The fit already wrote the binding; the changed corpus must not rewrite it.
    assert link._artifact_row(db, row["model_artifact_version"]) == bound_before


@pytest.mark.parametrize("claimed", [CUMULATIVE_SCHEMA, "SOMETHING_ELSE"])
def test_a_season_reset_version_cannot_carry_another_feature_schema(claimed):
    db, _fit, row = _fitted()
    payload = row["artifact_payload"]
    # Row and payload agree and the checksum is right, so only the version objects.
    row["feature_schema_version"] = payload["feature_schema_version"] = claimed
    fields = ("sport", "model_family", "model_artifact_version", "feature_schema_version",
              "feature_names", "intercept", "coefficients", "means", "scales")
    checksum = pipeline._canonical_sha256({field: payload[field] for field in fields})
    row["artifact_checksum"] = payload["artifact_checksum"] = checksum
    receipt = producer.persist_candidate_corpus_binding(db, row["model_artifact_version"])
    assert receipt["status"] == "HOLD"
    assert "CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE" in receipt["blockers"]


def test_dropped_feature_row_is_caught():
    games = link._training_games([r for s in (2024, 2025, 2026) for r in link._season(s)])
    rows = build_season_isolated_features(games, "NBA")
    kwargs = {"provenance_complete": True, "fit_regime": NBA_SEASON_RESET_LAST3_SEASONS}
    assert pipeline._training_dataset_identity("NBA", games, rows, **kwargs)["training_feature_row_count"] == len(rows)
    with pytest.raises(ValueError, match="FEATURE_IDENTITY_MISMATCH"):
        pipeline._training_dataset_identity("NBA", games, rows[1:], **kwargs)
    # The same rows are not a valid cumulative-form dataset.
    with pytest.raises(ValueError, match="FEATURE_IDENTITY_MISMATCH"):
        pipeline._training_dataset_identity("NBA", games, rows, provenance_complete=True)


# ---- forward capture ----------------------------------------------------------

def _registered(db, version):
    calibrator = next(c for c in db.tables[link.CALIBRATOR_TABLE] if c["model_artifact_version"] == version)
    db.tables[link.CERTIFICATION_TABLE] = [{
        "sport": "NBA", "capability_status": "SHADOW", "model_artifact_version": version,
        "calibrator_version": calibrator["calibrator_version"],
    }]


def _current_season(rows):
    start = date(2026, 10, 25)
    return [TrainingGame(f"now-{i}", "NBA", 2027, start + timedelta(days=i), f"t{i % 6}", f"t{(i + 1 + i % 4) % 6}",
                         100 + (i % 3) * 7, 104, source_provider="SPORTSDATAVERSE_ESPN")
            for i in range(rows)]


def test_forward_capture_scores_the_training_features(monkeypatch):
    db, fit, row = _fitted()
    version = row["model_artifact_version"]
    assert fit["candidate_corpus_binding"]["status"] == "BINDING_PERSISTED", fit
    assert producer.persist_candidate_corpus_binding(db, version)["status"] == "BINDING_ALREADY_PERSISTED"
    _registered(db, version)
    candidate = shadow.load_candidate(db)
    stored = datetime(2026, 12, 1, tzinfo=timezone.utc)
    window_rows = [g for g in db.tables["wow_nba_training_games"] if g["season"] >= 2024]
    current = _current_season(20)
    settled = [(g, stored) for g in [*link._training_games(window_rows), *current]]
    window = shadow._verified_window_for_capture(db, candidate, settled, stored)
    tip = datetime(2026, 12, 5, 1, tzinfo=timezone.utc)
    event = {
        "official_event_id": "espn-1", "event_game_date": date(2026, 12, 4), "event_start_time_utc": tip,
        "home_team_id": "t0", "away_team_id": "t3", "source_snapshot_id": "a" * 64, "source_observed_at": stored,
    }
    rows, holds = shadow.build_capture_rows(
        candidate, [event], settled, knowledge_cutoff=stored, verified_window=window)
    assert holds == {} and len(rows) == 1
    target = TrainingGame("espn-1", "NBA", 2027, date(2026, 12, 4), "t0", "t3", 1, 0)
    trained = build_season_isolated_features([g for g, _ in settled] + [target], "NBA")[-1]
    assert tuple(rows[0]["features"].values()) == trained.values
    assert rows[0]["feature_schema_version"] == RESET_SCHEMA
    assert rows[0]["raw_home_win_probability"] == candidate["artifact"].raw_probability(trained.values)
    assert rows[0]["probability_publishable"] is False and rows[0]["can_execute"] is False


def test_three_season_artifacts_still_fit_link_and_capture_their_own_design(monkeypatch):
    monkeypatch.setattr(pipeline, "FIT_CORPUS_REGIMES", {"NBA": NBA_STD_LAST3_SEASONS})
    db, fit, row = _fitted()
    assert row["feature_schema_version"] == CUMULATIVE_SCHEMA
    assert [f["path"] for f in row["artifact_payload"]["training_code_manifest"]] == list(pipeline.TRAINING_CODE_FILES)
    snapshot = copy.deepcopy(row["artifact_payload"])
    assert fit["candidate_corpus_binding"]["status"] == "BINDING_PERSISTED", fit
    monkeypatch.setattr(pipeline, "FIT_CORPUS_REGIMES", {"NBA": NBA_SEASON_RESET_LAST3_SEASONS})
    assert producer.persist_candidate_corpus_binding(db, row["model_artifact_version"])["status"] == "BINDING_ALREADY_PERSISTED"
    _games, features = load_governed_corpus(db, fit_regime=NBA_STD_LAST3_SEASONS)
    window = link._training_games([g for g in db.tables["wow_nba_training_games"] if g["season"] >= 2024])
    expected = {f.game_id: f.values for f in build_pregame_features(window, "NBA")}
    assert {f["game_id"]: tuple(f["feature_payload"]["features"].values()) for f in features} == expected
    assert row["artifact_payload"] == snapshot
