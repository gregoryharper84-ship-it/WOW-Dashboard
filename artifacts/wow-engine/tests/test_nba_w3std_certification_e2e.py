"""End-to-end evidence test for fixed-regime W3STD artifacts (#1950, Class C).

One real fit inserts a new W3STD artifact with certification_notes embedded in
artifact_payload. The real producer binds that exact artifact, and the real
candidate-scoped replay re-derives the holdout and calibrator evidence.

The existing immutable W3STD artifact is represented by a sentinel row. The fit,
binding and replay must leave that row untouched.
"""
from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import os
import re
from datetime import date, datetime, timedelta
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
from v17.nba_raw_source_extractor import (
    admit_schedule_rows,
    index_raw_rows_by_game_id,
)
from v17.nba_raw_source_storage import (
    BINDING_TABLE as RAW_BINDING_TABLE,
    RAW_BUCKET,
    SNAPSHOT_TABLE as RAW_SNAPSHOT_TABLE,
    canonical_source_url,
    preserve_new_nba_source_rows,
)
from v17.nba_raw_source_storage_gate import RAW_SOURCE_STORAGE_ENABLED_ENV
from v17.nba_team_event_certification_replay import (
    RAW_SOURCE_APPROVED_WINDOW_SCOPE_POLICY,
    RAW_SOURCE_PROOF_HISTORICAL,
    TRUSTED_EVENT_START_PRODUCERS,
    TRUSTED_SETTLEMENT_PRODUCERS,
    _canonical_payload_sha256,
    _event_start_identity_payload,
    _settlement_identity_payload,
    run_nba_team_event_certification_replay,
)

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
INSERT_TIME = "2026-12-16T14:00:00+00:00"


def _sha256_json(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _season(season_year: int) -> list[dict]:
    """Build a deterministic season with enough history for W3STD training."""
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
    """Minimal copy of the existing immutable W3STD row.

    It is only a mutation sentinel, never parsed as the replay candidate, so an
    abbreviated payload without certification_notes is enough.
    """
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
        self._in_filters = []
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

    def in_(self, field, values):
        self._in_filters.append((field, set(values)))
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
            if self.table_name == RAW_SNAPSHOT_TABLE and not row.get("snapshot_id"):
                row["snapshot_id"] = f"raw-e2e-snapshot-{len(rows) + 1}"
            rows.append(row)
            return SimpleNamespace(data=[copy.deepcopy(row)])

        rows = list(self.db.tables.get(self.table_name, []))
        for field, value in self._filters:
            rows = [row for row in rows if row.get(field) == value]
        for field, values in self._in_filters:
            rows = [row for row in rows if row.get(field) in values]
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


def test_fixed_regime_artifact_evidence_survives_insert_binding_and_replay():
    games = [row for season in (2024, 2025, 2026) for row in _season(season)]
    existing_artifact = _existing_artifact_sentinel()
    assert "certification_notes" not in existing_artifact["artifact_payload"]
    existing_snapshot = copy.deepcopy(existing_artifact)
    db = _FakeDB(
        {
            "wow_nba_training_games": games,
            "wow_nba_pregame_feature_rows": _feature_rows(games),
            ARTIFACT_TABLE: [existing_artifact],
            CALIBRATOR_TABLE: [],
            CERTIFICATION_TABLE: [],
        }
    )

    # 1. One real fit inserts a new W3STD version with evidence in its payload.
    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    version = fit["model_artifact_version"]
    assert fit["fit_corpus_regime"]["tag"] == "W3STD_2024_2026"
    assert re.fullmatch(
        r"NBA_TEAM_EVENT_LOGISTIC_V1_W3STD_2024_2026_\d{8}T\d{6}Z", version
    )
    assert version != EXISTING_VERSION
    assert fit["persisted_status"] == "SHADOW"
    assert fit["can_execute"] is False
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot

    # Capture the row before the producer update to prove insert-time evidence.
    inserted_artifact = copy.deepcopy(_artifact_row(db, version))
    assert inserted_artifact["artifact_id"] == NEW_ARTIFACT_ID
    assert inserted_artifact["promoted"] is False
    assert inserted_artifact["active"] is False
    assert inserted_artifact["artifact_payload"]["model_artifact_version"] == version
    notes = inserted_artifact["artifact_payload"]["certification_notes"]
    assert notes["model_artifact_version"] == version
    assert notes["fit_corpus_regime"] == fit["fit_corpus_regime"]
    assert notes["calibration_training_cutoff"] == fit["calibration_training_cutoff"]
    assert notes["calibration_training_rows"] == fit["calibration_training_rows"]
    assert notes["calibration_holdout_overlap_rows"] == 0
    assert notes["can_execute"] is False
    holdout = notes["untouched_holdout_evidence"]
    assert holdout == {
        **fit["untouched_holdout_evidence"],
        "model_artifact_version": version,
    }
    assert holdout["holdout_rows"] > 0
    assert holdout["publication_authorized"] is False
    assert holdout["can_execute"] is False

    # 2. The real producer binds only the two mutable identity columns.
    receipt = persist_candidate_corpus_binding(db, version)
    assert receipt["status"] == "BINDING_PERSISTED"
    assert receipt["persisted"] is True
    surfaced = build_candidate_binding_payload(db, version)
    assert surfaced["status"] == "BINDING_COMPLETE"
    assert surfaced["bindings_complete"] is True
    assert surfaced["blockers"] == []
    binding = surfaced["binding"]
    assert binding["model_artifact_id"] == NEW_ARTIFACT_ID
    assert binding["model_artifact_version"] == version
    assert binding["calibrator_id"] == NEW_CALIBRATOR_ID
    assert (
        binding["ordered_corpus_manifest_sha256"]
        == receipt["observed_corpus_manifest_sha256"]
    )
    assert _artifact_row(db, version) == {
        **inserted_artifact,
        "calibrator_id": NEW_CALIBRATOR_ID,
        "ordered_corpus_manifest_sha256": binding["ordered_corpus_manifest_sha256"],
    }
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot

    # 3. Candidate-scoped replay clears holdout/calibrator blockers from the
    #    embedded notes. The approved window is scoped to 2024-2026, so missing
    #    raw bindings block every evaluated window row. Source provenance holds.
    replay = run_nba_team_event_certification_replay(db, candidate_binding=binding)
    assert replay["candidate_scoped_replay"] is True
    assert replay["replay_scope"] == "CANDIDATE_BOUND"
    assert replay["candidate_binding_attested"] is True
    assert replay["artifact_ready"] is True
    assert replay["calibrator_ready"] is True
    assert replay["numerical_replay_status"] == "PASS"
    assert replay["status"] == "REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE"
    assert "CANDIDATE_HOLDOUT_EVIDENCE_MISSING" not in replay["blockers"]
    assert "CALIBRATOR_NOT_READY" not in replay["blockers"]
    assert replay["blockers"] == [
        "RAW_SOURCE_BINDING_MISSING",
        "SOURCE_PROVENANCE_NOT_CERTIFIED",
    ]
    corpus = replay["pregame_corpus"]
    assert corpus["source_payload_raw_bytes_persisted"] is False
    assert corpus["source_payload_hash_independently_recomputable"] is False
    assert corpus["raw_source_scope_policy"] == RAW_SOURCE_APPROVED_WINDOW_SCOPE_POLICY
    assert corpus["raw_source_scope_min_season"] == 2024
    assert corpus["raw_source_scope_seasons"] == [2024, 2025, 2026]
    assert corpus["raw_source_evaluated_game_rows"] == len(games)
    assert corpus["raw_source_excluded_game_rows"] == 0
    assert corpus["raw_source_blocked_game_rows"] == len(games)
    assert corpus["raw_source_historical_corpus_proven"] is False
    assert corpus["raw_source_proof_kind"] != RAW_SOURCE_PROOF_HISTORICAL
    assert replay["pregame_corpus_ready"] is False
    assert replay["exact_bundle_match"] is False
    assert replay["probability_publishable"] is False
    assert replay["rank_eligible"] is False
    assert replay["can_execute"] is False
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot


RAW_CSV_FIELDS = (
    "game_id",
    "game_date",
    "game_date_time",
    "home_id",
    "away_id",
    "home_score",
    "away_score",
    "status_type_completed",
    "status_type_name",
    "status_type_description",
    "status_type_state",
    "season",
    "season_type",
    "type_abbreviation",
)
RAW_OBSERVED_AT = "2026-12-18T12:00:00+00:00"


class _FakeBucket:
    def __init__(self, objects):
        self.objects = objects

    def upload(self, *, path, file, file_options):
        assert file_options == {"content-type": "text/csv", "upsert": "false"}
        self.objects[path] = bytes(file)
        return {"Key": path}

    def download(self, path):
        return self.objects[path]


class _FakeStorage:
    def __init__(self):
        self.objects = {}

    def from_(self, bucket):
        assert bucket == RAW_BUCKET
        return _FakeBucket(self.objects)


def _raw_schedule_bytes(season_year: int) -> bytes:
    rows = []
    for game in _season(season_year):
        day_text = game["game_date"]
        rows.append(
            {
                "game_id": game["game_id"],
                "game_date": day_text,
                "game_date_time": f"{day_text}T19:00:00-05:00",
                "home_id": game["home_team_id"],
                "away_id": game["away_team_id"],
                "home_score": str(game["home_score"]),
                "away_score": str(game["away_score"]),
                "status_type_completed": "True",
                "status_type_name": "STATUS_FINAL",
                "status_type_description": "Final",
                "status_type_state": "post",
                "season": str(season_year),
                "season_type": "2",
                "type_abbreviation": "STD",
            }
        )
    buffer = io.StringIO()
    writer = csv.DictWriter(
        buffer, fieldnames=list(RAW_CSV_FIELDS), lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def _seed_raw_w3std_corpus(db: _FakeDB) -> list[dict]:
    db.storage = _FakeStorage()
    all_games = []
    for season in (2024, 2025, 2026):
        raw_bytes = _raw_schedule_bytes(season)
        normalized = []
        for grouped in index_raw_rows_by_game_id(raw_bytes).values():
            admitted = admit_schedule_rows(
                grouped,
                sport="NBA",
                season=season,
                observed_at=RAW_OBSERVED_AT,
            )
            assert len(admitted) == 1
            normalized.append(admitted[0][1])
        stored = preserve_new_nba_source_rows(
            db,
            season=season,
            source_url=canonical_source_url(season),
            raw_bytes=raw_bytes,
            observed_at=RAW_OBSERVED_AT,
            candidates=normalized,
        )
        assert stored["stored"] is True
        assert stored["binding_game_ids"] == sorted(
            row["game_id"] for row in normalized
        )
        all_games.extend(normalized)
    assert len(all_games) == sum(len(_season(season)) for season in (2024, 2025, 2026))
    assert {row["season"] for row in all_games} == {2024, 2025, 2026}
    db.tables["wow_nba_training_games"] = all_games
    db.tables["wow_nba_pregame_feature_rows"] = _feature_rows(all_games)
    return all_games


def _attestation_receipts(rows: list[dict]) -> list[dict]:
    receipts = []
    for row in rows:
        tipoff = datetime.fromisoformat(
            str(row["scheduled_start_utc"]).replace("Z", "+00:00")
        )
        start_payload = _event_start_identity_payload(row)
        retrieved_at = (tipoff - timedelta(hours=1)).isoformat()
        receipts.append(
            {
                "receipt_id": f"tip-{row['game_id']}",
                "kind": "EVENT_START",
                "game_id": row["game_id"],
                "producer": next(iter(TRUSTED_EVENT_START_PRODUCERS)),
                "retrieved_at": retrieved_at,
                "attested_at": retrieved_at,
                "payload": start_payload,
                "payload_sha256": _canonical_payload_sha256(start_payload),
            }
        )
        settlement_payload = _settlement_identity_payload(row)
        attested_at = (tipoff + timedelta(hours=3)).isoformat()
        receipts.append(
            {
                "receipt_id": f"settle-{row['game_id']}",
                "kind": "OFFICIAL_SETTLEMENT",
                "game_id": row["game_id"],
                "producer": next(iter(TRUSTED_SETTLEMENT_PRODUCERS)),
                "retrieved_at": attested_at,
                "attested_at": attested_at,
                "payload": settlement_payload,
                "payload_sha256": _canonical_payload_sha256(settlement_payload),
            }
        )
    return receipts


def test_w3std_real_raw_evidence_clears_approved_window_provenance_hold(monkeypatch):
    monkeypatch.delenv(RAW_SOURCE_STORAGE_ENABLED_ENV, raising=False)
    existing_artifact = _existing_artifact_sentinel()
    existing_snapshot = copy.deepcopy(existing_artifact)
    db = _FakeDB(
        {
            "wow_nba_training_games": [],
            "wow_nba_pregame_feature_rows": [],
            ARTIFACT_TABLE: [existing_artifact],
            CALIBRATOR_TABLE: [],
            CERTIFICATION_TABLE: [],
            RAW_SNAPSHOT_TABLE: [],
            RAW_BINDING_TABLE: [],
            "wow_nba_training_attestation_receipts": [],
        }
    )
    all_games = _seed_raw_w3std_corpus(db)
    assert len(db.tables[RAW_SNAPSHOT_TABLE]) == 3
    assert len(db.tables[RAW_BINDING_TABLE]) == len(all_games)
    assert os.environ.get(RAW_SOURCE_STORAGE_ENABLED_ENV) is None

    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    version = fit["model_artifact_version"]
    assert fit["fit_corpus_regime"]["tag"] == "W3STD_2024_2026"
    assert fit["persisted_status"] == "SHADOW"
    assert fit["can_execute"] is False
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot

    receipt = persist_candidate_corpus_binding(db, version)
    assert receipt["status"] == "BINDING_PERSISTED"
    surfaced = build_candidate_binding_payload(db, version)
    assert surfaced["status"] == "BINDING_COMPLETE"
    binding = surfaced["binding"]
    db.tables["wow_nba_training_attestation_receipts"] = _attestation_receipts(
        all_games
    )

    report = run_nba_team_event_certification_replay(db, candidate_binding=binding)
    corpus = report["pregame_corpus"]
    assert report["candidate_scoped_replay"] is True
    assert report["replay_scope"] == "CANDIDATE_BOUND"
    assert report["candidate_binding_attested"] is True
    assert report["artifact_ready"] is True
    assert report["calibrator_ready"] is True
    assert report["numerical_replay_status"] == "PASS"
    assert corpus["source_payload_raw_bytes_persisted"] is True
    assert corpus["source_payload_hash_independently_recomputable"] is True
    assert corpus["raw_source_scope_policy"] == RAW_SOURCE_APPROVED_WINDOW_SCOPE_POLICY
    assert corpus["raw_source_scope_min_season"] == 2024
    assert corpus["raw_source_scope_seasons"] == [2024, 2025, 2026]
    assert corpus["raw_source_full_corpus_game_rows"] == len(all_games)
    assert corpus["raw_source_evaluated_game_rows"] == len(all_games)
    assert corpus["raw_source_excluded_game_rows"] == 0
    assert corpus["raw_source_cohort_reconciliation_valid"] is True
    assert corpus["raw_source_proof_kind"] == RAW_SOURCE_PROOF_HISTORICAL
    assert corpus["raw_source_historical_corpus_proven"] is True
    assert corpus["raw_source_prospective_cohort_proven"] is True
    assert corpus["raw_source_blockers"] == []
    assert corpus["artifact_corpus_hash_bound"] is True
    assert corpus["training_dataset_hash_recomputed"] is True
    assert corpus["event_start_independently_attested"] is True
    assert corpus["official_settlement_attestation_persisted"] is True
    assert report["pregame_corpus_ready"] is True
    assert report["exact_bundle_match"] is True
    assert report["blockers"] == []
    assert "SOURCE_PROVENANCE_NOT_CERTIFIED" not in report["blockers"]
    assert report["status"] == "REPLAY_EVIDENCE_READY_FOR_INDEPENDENT_REVIEW"
    assert report["probability_publishable"] is False
    assert report["rank_eligible"] is False
    assert report["can_execute"] is False
    assert report["automatic_certification"] is False
    assert report["automatic_promotion"] is False
    assert _artifact_row(db, EXISTING_VERSION) == existing_snapshot

    release = report["raw_source_release_evidence"]
    assert release["scope_policy"] == RAW_SOURCE_APPROVED_WINDOW_SCOPE_POLICY
    assert release["cutover_season"] == 2024
    assert release["scope_seasons"] == [2024, 2025, 2026]
    assert release["full_corpus_game_rows"] == len(all_games)
    assert release["evaluated_game_rows"] == len(all_games)
    assert release["excluded_game_rows"] == 0
    assert release["cohort_reconciliation_valid"] is True
    assert release["historical_corpus_proven"] is True
    assert release["proof_kind"] == RAW_SOURCE_PROOF_HISTORICAL
    assert report["raw_source_release_evidence_sha256"] == _sha256_json(release)

    # Removing one in-window binding must fail closed; the 2024-2026 raw
    # evidence is the authority for this approved-window candidate.
    removed = db.tables[RAW_BINDING_TABLE].pop()
    assert removed["game_id"]
    failed = run_nba_team_event_certification_replay(db, candidate_binding=binding)
    failed_corpus = failed["pregame_corpus"]
    assert failed["pregame_corpus_ready"] is False
    assert failed["exact_bundle_match"] is False
    assert failed["status"] == "REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE"
    assert "SOURCE_PROVENANCE_NOT_CERTIFIED" in failed["blockers"]
    assert "RAW_SOURCE_BINDING_MISSING" in failed["blockers"]
    assert failed_corpus["source_payload_raw_bytes_persisted"] is False
    assert failed_corpus["source_payload_hash_independently_recomputable"] is False
    assert failed_corpus["raw_source_blocked_game_rows"] == 1
    assert failed_corpus["raw_source_historical_corpus_proven"] is False
    assert failed_corpus["raw_source_proof_kind"] != RAW_SOURCE_PROOF_HISTORICAL
    assert failed["can_execute"] is False
    assert os.environ.get(RAW_SOURCE_STORAGE_ENABLED_ENV) is None
