"""End-to-end evidence test for fixed-regime W3STD artifacts (#1950, Class C).

One real fit creates a new W3STD artifact with certification notes embedded at
insert time. The real producer binds that exact artifact, and the real
candidate-scoped replay re-derives the holdout and calibrator evidence.

The existing immutable W3STD artifact is represented by a sentinel row. This
test asserts that the fit, binding and replay leave that row untouched.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import date, timedelta
from types import SimpleNamespace

import basketball_specialist_pipeline as pipeline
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
    run_nba_team_event_certification_replay,
)

ARTIFACT_TABLE = "wow_basketball_team_event_model_artifacts"
CALIBRATOR_TABLE = "wow_basketball_team_event_calibrators"
EXISTING_ARTIFACT_ID = "133fa1a7-05c7-4a35-8d01-c05824761557"
EXISTING_VERSION = "NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_20261216T133444Z"
NEW_ARTIFACT_ID = "22222222-2222-4222-8222-222222222222"
NEW_CALIBRATOR_ID = "11111111-1111-4111-8111-111111111111"


def _sha256_json(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _season(season_year: int, *, teams: int = 6, rounds: int = 63) -> list[dict]:
    """A deterministic round-robin season with full team history after day 5."""
    ids = [f"t{i}" for i in range(teams)]
    games = []
    start = date(season_year - 1, 11, 1)
    for day in range(rounds):
        turn = day % (teams - 1)
        order = [ids[0]] + ids[1:][turn:] + ids[1:][:turn]
        for slot in range(teams // 2):
            home, away = order[slot], order[-1 - slot]
            if day % 2:
                home, away = away, home
            edge = (int(home[1:]) - int(away[1:])) * 2 + (
                5 if (day * 7 + slot * 3) % 5 < 3 else -6
            )
            if edge == 0:
                edge = 1
            home_score = 100 + edge
            away_score = 100
            game_date = start + timedelta(days=day)
            day_text = game_date.isoformat()
            games.append(
                {
                    "game_id": f"nba-{season_year}-{day:03d}-{slot}",
                    "settled": True,
                    "season": season_year,
                    "game_date": day_text,
                    "scheduled_start_utc": f"{day_text}T23:00:00Z",
                    "home_team_id": home,
                    "away_team_id": away,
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
        payload = {
            "sport": "NBA",
            "game_id": feature.game_id,
            "game_date": feature.game_date.isoformat(),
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
                "as_of": f"{feature.game_date.isoformat()}T00:00:00Z",
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "home_games_prior": feature.home_games_prior,
                "away_games_prior": feature.away_games_prior,
                "feature_payload": payload,
                "feature_payload_sha256": _sha256_json(payload),
            }
        )
    return rows


class _Query:
    def __init__(self, db, table_name: str):
        self.db = db
        self.table_name = table_name
        self._filters = []
        self._order = []
        self._limit = None
        self._range = None
        self._update = None
        self._insert = None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, field, value):
        self._filters.append((field, value))
        return self

    def order(self, field, desc=False, **_kwargs):
        self._order.append((field, desc))
        return self

    def limit(self, count):
        self._limit = count
        return self

    def range(self, start, end):
        self._range = (int(start), int(end))
        return self

    def update(self, values):
        self._update = dict(values)
        return self

    def insert(self, values):
        self._insert = copy.deepcopy(dict(values))
        return self

    upsert = insert

    def execute(self):
        table = self.db.tables.setdefault(self.table_name, [])
        if self._insert is not None:
            row = self._insert
            if self.table_name == ARTIFACT_TABLE:
                row.setdefault("artifact_id", NEW_ARTIFACT_ID)
                row.setdefault("created_at", "2026-12-16T00:00:00+00:00")
                row.setdefault("certified_at", None)
                row.setdefault("calibrator_id", None)
                row.setdefault("ordered_corpus_manifest_sha256", None)
            elif self.table_name == CALIBRATOR_TABLE:
                row.setdefault("calibrator_id", NEW_CALIBRATOR_ID)
                row.setdefault("created_at", "2026-12-16T00:00:00+00:00")
            table.append(row)
            self.db.inserts.append((self.table_name, copy.deepcopy(row)))
            return SimpleNamespace(data=[copy.deepcopy(row)])
        rows = list(table)
        for field, value in self._filters:
            rows = [row for row in rows if row.get(field) == value]
        for field, desc in reversed(self._order):
            rows.sort(key=lambda row: str(row.get(field) or ""), reverse=desc)
        if self._range is not None:
            rows = rows[self._range[0] : self._range[1] + 1]
        elif self._limit is not None:
            rows = rows[: self._limit]
        if self._update is not None:
            for row in rows:
                row.update(self._update)
            self.db.updates.append((self.table_name, dict(self._update), len(rows)))
            return SimpleNamespace(data=[copy.deepcopy(row) for row in rows])
        return SimpleNamespace(data=[copy.deepcopy(row) for row in rows])


class FakeDB:
    def __init__(self, tables: dict[str, list[dict]]):
        self.tables = {name: copy.deepcopy(rows) for name, rows in tables.items()}
        self.inserts = []
        self.updates = []

    def table(self, name: str):
        return _Query(self, name)


def test_fixed_regime_artifact_evidence_survives_insert_binding_and_replay():
    games = [row for season in (2024, 2025, 2026) for row in _season(season)]
    features = _feature_rows(games)
    existing_artifact = {
        "artifact_id": EXISTING_ARTIFACT_ID,
        "sport": "NBA",
        "model_family": pipeline.MODEL_FAMILY,
        "model_artifact_version": EXISTING_VERSION,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "artifact_format": "WOW_BASKETBALL_LOGISTIC_JSON_V1",
        "artifact_payload": {"model_artifact_version": EXISTING_VERSION},
        "artifact_checksum": "adc44fd62969d96336d83e1d796c6898028dee15e59f46ec3f7a1fae44167fea",
        "promoted": False,
        "active": False,
        "certified_at": None,
        "created_at": "2026-12-16T13:34:44+00:00",
        "calibrator_id": "ddda10ef-8f0c-4354-aeac-aa56368d2aa7",
        "ordered_corpus_manifest_sha256": (
            "64554f7356264fe6ad03eac50cac790284de05466caefb5cd60a4620aeea8786"
        ),
    }
    before_existing = copy.deepcopy(existing_artifact)
    db = FakeDB(
        {
            "wow_nba_training_games": games,
            "wow_nba_pregame_feature_rows": features,
            ARTIFACT_TABLE: [existing_artifact],
            CALIBRATOR_TABLE: [],
            "wow_basketball_team_event_certification": [],
        }
    )

    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    version = fit["model_artifact_version"]
    assert fit["fit_corpus_regime"]["tag"] == "W3STD_2024_2026"
    assert re.fullmatch(
        r"NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_\d{8}T\d{6}Z", version
    )
    assert version != EXISTING_VERSION
    assert fit["persisted_status"] == "SHADOW"
    assert fit["can_execute"] is False

    inserted = [
        row for table, row in db.inserts if table == ARTIFACT_TABLE
    ]
    assert len(inserted) == 1
    inserted_artifact = inserted[0]
    assert inserted_artifact["model_artifact_version"] == version
    assert inserted_artifact["artifact_id"] == NEW_ARTIFACT_ID
    assert inserted_artifact["promoted"] is False
    assert inserted_artifact["active"] is False
    certified_notes = inserted_artifact["artifact_payload"]["certification_notes"]
    assert certified_notes["model_artifact_version"] == version
    assert certified_notes["fit_corpus_regime"]["tag"] == "W3STD_2024_2026"
    assert certified_notes["calibration_training_rows"] == fit["calibration_training_rows"]
    assert certified_notes["calibration_holdout_overlap_rows"] == 0
    holdout = certified_notes["untouched_holdout_evidence"]
    assert holdout["model_artifact_version"] == version
    assert holdout["publication_authorized"] is False
    assert holdout["can_execute"] is False
    assert holdout["holdout_rows"] > 0
    assert "certification_notes" not in before_existing["artifact_payload"]

    binding_receipt = persist_candidate_corpus_binding(db, version)
    assert binding_receipt["status"] == "BINDING_PERSISTED"
    surfaced = build_candidate_binding_payload(db, version)
    assert surfaced["status"] == "BINDING_COMPLETE"
    assert surfaced["bindings_complete"] is True
    assert surfaced["blockers"] == []
    binding = surfaced["binding"]
    assert binding["model_artifact_id"] == NEW_ARTIFACT_ID
    assert binding["model_artifact_version"] == version
    assert binding["calibrator_id"] == NEW_CALIBRATOR_ID

    updated = [item for item in db.updates if item[0] == ARTIFACT_TABLE]
    assert len(updated) == 1
    assert set(updated[0][1]) == {
        "calibrator_id",
        "ordered_corpus_manifest_sha256",
    }
    assert updated[0][2] == 1
    new_artifact_row = next(
        row
        for row in db.tables[ARTIFACT_TABLE]
        if row["model_artifact_version"] == version
    )
    assert new_artifact_row["calibrator_id"] == NEW_CALIBRATOR_ID
    assert (
        new_artifact_row["ordered_corpus_manifest_sha256"]
        == binding["ordered_corpus_manifest_sha256"]
    )
    assert new_artifact_row["artifact_payload"] == inserted_artifact["artifact_payload"]
    assert new_artifact_row["artifact_checksum"] == inserted_artifact["artifact_checksum"]
    assert (
        next(
            row
            for row in db.tables[ARTIFACT_TABLE]
            if row["model_artifact_version"] == EXISTING_VERSION
        )
        == before_existing
    )

    replay = run_nba_team_event_certification_replay(
        db, candidate_binding=binding
    )
    assert replay["candidate_scoped_replay"] is True
    assert replay["replay_scope"] == "CANDIDATE_BOUND"
    assert replay["candidate_binding_attested"] is True
    assert replay["artifact_ready"] is True
    assert replay["calibrator_ready"] is True
    assert replay["numerical_replay_status"] == "PASS"
    assert replay["status"] == "REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE"
    assert "CANDIDATE_HOLDOUT_EVIDENCE_MISSING" not in replay["blockers"]
    assert "CALIBRATOR_NOT_READY" not in replay["blockers"]
    assert "CANDIDATE_PARTITION_METRICS_MISMATCH" not in replay["blockers"]
    assert replay["blockers"] == ["SOURCE_PROVENANCE_NOT_CERTIFIED"]
    assert replay["exact_bundle_match"] is False
    assert replay["probability_publishable"] is False
    assert replay["rank_eligible"] is False
    assert replay["can_execute"] is False
    assert (
        next(
            row
            for row in db.tables[ARTIFACT_TABLE]
            if row["model_artifact_version"] == EXISTING_VERSION
        )
        == before_existing
    )
