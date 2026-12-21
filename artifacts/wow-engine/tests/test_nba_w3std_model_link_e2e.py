"""W3STD model-link evidence for a new artifact on current main (#1950).

A real fixed-regime fit writes version-bound certification notes. The producer
rebuilds the windowed features, refuses a corpus the fit did not use, and writes
only the two immutable binding columns. Candidate-scoped replay then reads the
same rebuilt corpus. Source proof is reported and is not required.

The previously linked W3STD row is a mutation sentinel only. This test does not
register, promote, publish, or execute a model.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import date, timedelta
from types import SimpleNamespace

import basketball_specialist_pipeline as pipeline
import basketball_training_replay as training
from basketball_team_event_specialist import (
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    TrainingGame,
    build_pregame_features,
)
from v17.nba_candidate_binding_producer import (
    build_candidate_binding_payload,
    persist_candidate_corpus_binding,
)
from v17.nba_team_event_certification_replay import (
    SOURCE_PROOF_POLICY,
    SOURCE_PROOF_REQUIRED,
    load_governed_corpus,
    run_nba_team_event_certification_replay,
)
from nba_fit_corpus_window import NBA_STD_LAST3_SEASONS

ARTIFACT_TABLE = "wow_basketball_team_event_model_artifacts"
CALIBRATOR_TABLE = "wow_basketball_team_event_calibrators"
CERTIFICATION_TABLE = "wow_basketball_team_event_certification"
EXISTING_ARTIFACT_ID = "133fa1a7-05c7-4a35-8d01-c05824761557"
EXISTING_VERSION = "NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_20261216T133444Z"
EXISTING_CHECKSUM = "adc44fd62969d96336d83e1d796c6898028dee15e59f46ec3f7a1fae44167fea"
EXISTING_CALIBRATOR_ID = "ddda10ef-8f0c-4354-aeac-aa56368d2aa7"
EXISTING_MANIFEST_SHA256 = "64554f7356264fe6ad03eac50cac790284de05466caefb5cd60a4620aeea8786"
NEW_ARTIFACT_ID = "22222222-2222-4222-8222-222222222222"
NEW_CALIBRATOR_ID = "11111111-1111-4111-8111-111111111111"
SEASON_TEAMS = 6
SEASON_DAYS = 63
INSERT_TIME = "2026-12-20T06:00:00+00:00"


def _sha256_json(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _season(season_year: int) -> list[dict]:
    team_ids = [f"t{i}" for i in range(SEASON_TEAMS)]
    start = date(season_year - 1, 11, 1)
    games = []
    for day in range(SEASON_DAYS):
        game_date = start + timedelta(days=day)
        day_text = game_date.isoformat()
        turn = day % (SEASON_TEAMS - 1)
        order = [team_ids[0]] + team_ids[1:][turn:] + team_ids[1:][:turn]
        for slot in range(SEASON_TEAMS // 2):
            home_id, away_id = order[slot], order[-1 - slot]
            if day % 2:
                home_id, away_id = away_id, home_id
            edge = (int(home_id[1:]) - int(away_id[1:])) * 2 + (
                5 if (day * 7 + slot * 3) % 5 < 3 else -6
            )
            if edge == 0:
                edge = 1
            home_score, away_score = 100 + edge, 100
            games.append(
                {
                    "game_id": f"nba-{season_year}-{day:03d}-{slot}",
                    "settled": True,
                    "season": season_year,
                    "game_date": day_text,
                    "scheduled_start_utc": f"{day_text}T23:00:00Z",
                    "home_team_id": home_id,
                    "away_team_id": away_id,
                    "home_score": home_score,
                    "away_score": away_score,
                    "home_win": home_score > away_score,
                    "source_provider": "SPORTSDATAVERSE_ESPN",
                    "source_endpoint": "https://example.test/games",
                    "source_retrieved_at": f"{day_text}T23:59:00Z",
                    "source_payload_sha256": hashlib.sha256(
                        f"{season_year}-{day}-{slot}".encode()
                    ).hexdigest(),
                }
            )
    return games


def _training_games(rows: list[dict]) -> list[TrainingGame]:
    return [
        TrainingGame(
            game_id=row["game_id"],
            sport="NBA",
            season=row["season"],
            game_date=date.fromisoformat(row["game_date"]),
            home_team_id=row["home_team_id"],
            away_team_id=row["away_team_id"],
            home_score=row["home_score"],
            away_score=row["away_score"],
            source_provider=row["source_provider"],
            source_endpoint=row["source_endpoint"],
            source_retrieved_at=row["source_retrieved_at"],
            source_payload_sha256=row["source_payload_sha256"],
        )
        for row in rows
    ]


def _feature_rows(games: list[dict]) -> list[dict]:
    rows = []
    for feature in build_pregame_features(_training_games(games), "NBA"):
        game_date = feature.game_date.isoformat()
        payload = {
            "sport": "NBA",
            "game_id": feature.game_id,
            "game_date": game_date,
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "home_games_prior": feature.home_games_prior,
            "away_games_prior": feature.away_games_prior,
            "features": {
                name: float(value)
                for name, value in zip(FEATURE_NAMES, feature.values)
            },
        }
        rows.append(
            {
                "game_id": feature.game_id,
                "as_of": f"{game_date}T00:00:00Z",
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "home_games_prior": feature.home_games_prior,
                "away_games_prior": feature.away_games_prior,
                "feature_payload": payload,
                "feature_payload_sha256": _sha256_json(payload),
            }
        )
    return rows


def _existing_artifact_sentinel() -> dict:
    return {
        "artifact_id": EXISTING_ARTIFACT_ID,
        "sport": "NBA",
        "model_family": pipeline.MODEL_FAMILY,
        "model_artifact_version": EXISTING_VERSION,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "artifact_format": "WOW_BASKETBALL_LOGISTIC_JSON_V1",
        "artifact_payload": {"model_artifact_version": EXISTING_VERSION},
        "artifact_checksum": EXISTING_CHECKSUM,
        "promoted": False,
        "active": False,
        "certified_at": None,
        "created_at": "2026-12-16T13:34:44+00:00",
        "calibrator_id": EXISTING_CALIBRATOR_ID,
        "ordered_corpus_manifest_sha256": EXISTING_MANIFEST_SHA256,
    }


_INSERT_DEFAULTS = {
    ARTIFACT_TABLE: {
        "artifact_id": NEW_ARTIFACT_ID,
        "created_at": INSERT_TIME,
        "certified_at": None,
        "calibrator_id": None,
        "ordered_corpus_manifest_sha256": None,
    },
    CALIBRATOR_TABLE: {
        "calibrator_id": NEW_CALIBRATOR_ID,
        "created_at": INSERT_TIME,
    },
}


class _FakeQuery:
    def __init__(self, db: "_FakeDB", table_name: str):
        self.db = db
        self.table_name = table_name
        self._filters = []
        self._orders = []
        self._limit = None
        self._range = None
        self._insert = None
        self._update = None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, field, value):
        self._filters.append((field, value))
        return self

    def order(self, field, desc=False):
        self._orders.append((field, desc))
        return self

    def limit(self, count):
        self._limit = count
        return self

    def range(self, start, end):
        self._range = (int(start), int(end))
        return self

    def insert(self, values):
        self._insert = copy.deepcopy(dict(values))
        return self

    def update(self, values):
        self._update = dict(values)
        return self

    def execute(self):
        if self._insert is not None:
            rows = self.db.tables.setdefault(self.table_name, [])
            row = {**_INSERT_DEFAULTS.get(self.table_name, {}), **self._insert}
            rows.append(row)
            return SimpleNamespace(data=[copy.deepcopy(row)])

        rows = list(self.db.tables.get(self.table_name, []))
        for field, value in self._filters:
            rows = [row for row in rows if row.get(field) == value]
        for field, desc in reversed(self._orders):
            rows.sort(key=lambda row: str(row.get(field) or ""), reverse=desc)
        if self._range is not None:
            rows = rows[self._range[0] : self._range[1] + 1]
        elif self._limit is not None:
            rows = rows[: self._limit]
        if self._update is not None:
            for row in rows:
                row.update(self._update)
        return SimpleNamespace(data=[copy.deepcopy(row) for row in rows])


class _FakeDB:
    def __init__(self, tables: dict[str, list[dict]]):
        self.tables = {name: copy.deepcopy(rows) for name, rows in tables.items()}

    def table(self, name: str) -> _FakeQuery:
        return _FakeQuery(self, name)


def _artifact_row(db: _FakeDB, version: str) -> dict:
    rows = [
        row
        for row in db.tables[ARTIFACT_TABLE]
        if row["model_artifact_version"] == version
    ]
    assert len(rows) == 1, version
    return rows[0]


def test_new_w3std_artifact_links_to_the_window_it_was_fitted_on(monkeypatch):
    # Daily fits moved to the season-reset design; W3STD must still link and replay.
    monkeypatch.setattr(pipeline, "FIT_CORPUS_REGIMES", {"NBA": NBA_STD_LAST3_SEASONS})
    legacy = _season(2023)
    window = [row for season in (2024, 2025, 2026) for row in _season(season)]
    games = legacy + window
    stored_features = _feature_rows(games)
    window_features = _feature_rows(window)
    sample_id = window_features[0]["game_id"]
    stored_sample = next(row for row in stored_features if row["game_id"] == sample_id)
    window_sample = next(row for row in window_features if row["game_id"] == sample_id)
    assert stored_sample["home_games_prior"] != window_sample["home_games_prior"]

    existing_artifact = _existing_artifact_sentinel()
    existing_snapshot = copy.deepcopy(existing_artifact)
    db = _FakeDB(
        {
            "wow_nba_training_games": games,
            "wow_nba_pregame_feature_rows": stored_features,
            ARTIFACT_TABLE: [existing_artifact],
            CALIBRATOR_TABLE: [],
            CERTIFICATION_TABLE: [],
        }
    )

    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    version = fit["model_artifact_version"]
    assert fit["fit_corpus_regime"]["tag"] == "W3STD_2024_2026"
    assert re.fullmatch(
        r"NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_\d{8}T\d{6}Z", version
    )
    assert fit["persisted_status"] == "SHADOW"
    assert fit["can_execute"] is False
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot

    inserted = copy.deepcopy(_artifact_row(db, version))
    notes = inserted["artifact_payload"]["certification_notes"]
    assert notes["model_artifact_version"] == version
    assert notes["untouched_holdout_evidence"]["model_artifact_version"] == version
    assert notes["can_execute"] is False

    loaded_games, loaded_features = load_governed_corpus(
        db, fit_regime=NBA_STD_LAST3_SEASONS
    )
    assert {row["season"] for row in loaded_games} == {2024, 2025, 2026}
    loaded_sample = next(row for row in loaded_features if row["game_id"] == sample_id)
    assert loaded_sample["home_games_prior"] == window_sample["home_games_prior"]
    assert loaded_sample["feature_payload"] == window_sample["feature_payload"]

    # Persist-time binding may already have written the two immutable columns.
    # A retry must stay idempotent and must not rewrite the existing sentinel.
    receipt = persist_candidate_corpus_binding(db, version)
    assert receipt["status"] in {"BINDING_PERSISTED", "BINDING_ALREADY_PERSISTED"}, receipt
    surfaced = build_candidate_binding_payload(db, version)
    assert surfaced["status"] == "BINDING_COMPLETE", surfaced["blockers"]
    binding = surfaced["binding"]
    assert _artifact_row(db, version) == {
        **inserted,
        "calibrator_id": NEW_CALIBRATOR_ID,
        "ordered_corpus_manifest_sha256": binding["ordered_corpus_manifest_sha256"],
    }
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot

    replay = run_nba_team_event_certification_replay(db, candidate_binding=binding)
    corpus = replay["pregame_corpus"]
    assert replay["candidate_scoped_replay"] is True
    assert replay["candidate_binding_attested"] is True
    assert corpus["artifact_ordered_corpus_manifest_matches_observed"] is True
    assert corpus["feature_reconstruction_status"] == "PASS"
    assert corpus["training_dataset_hash_recomputed"] is True
    assert corpus["source_proof_required"] is False
    assert corpus["source_proof_policy"] == SOURCE_PROOF_POLICY
    assert SOURCE_PROOF_REQUIRED is False
    assert "CANDIDATE_TRAINING_DATASET_HASH_MISMATCH" not in replay["blockers"]
    assert "CANDIDATE_HOLDOUT_EVIDENCE_MISSING" not in replay["blockers"]
    assert replay["numerical_replay_status"] == "PASS"
    assert replay["probability_publishable"] is False
    assert replay["rank_eligible"] is False
    assert replay["can_execute"] is False

    # The daily run reaches the replay through this step. With the real producer
    # receipt it must give the replay the identity the direct call above used.
    daily = training._run_candidate_bound_replay(db, fit)
    assert daily["status"] == replay["status"], daily["blockers"]
    assert daily["blockers"] == replay["blockers"]
    assert daily["numerical_replay_status"] == "PASS"
    assert daily["candidate_binding_attested"] is True
    assert daily["candidate_binding_identity"] == binding
    assert daily["incumbent_registry_consulted"] is False
    assert daily["probability_publishable"] is False
    assert daily["can_execute"] is False
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot
