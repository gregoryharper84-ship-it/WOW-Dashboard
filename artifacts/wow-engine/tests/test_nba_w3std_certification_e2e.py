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
    object_key,
    preserve_new_nba_source_rows,
)
from v17.nba_raw_source_storage_gate import RAW_SOURCE_STORAGE_ENABLED_ENV
from v17.nba_team_event_certification_replay import (
    RAW_SOURCE_PROOF_NONE,
    RAW_SOURCE_PROOF_PROSPECTIVE,
    RAW_SOURCE_REPLAY_CUTOVER_SEASON,
    RAW_SOURCE_REPLAY_SCOPE_POLICY,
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
    #    embedded notes. Raw verification uses the unfiltered corpus under the
    #    fixed 2027 cutover; with no 2027 rows its evaluated cohort is empty.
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
        "RAW_SOURCE_EVIDENCE_EMPTY",
        "RAW_SOURCE_EVIDENCE_INVALID",
        "SOURCE_PROVENANCE_NOT_CERTIFIED",
    ]
    corpus = replay["pregame_corpus"]
    assert corpus["source_payload_raw_bytes_persisted"] is False
    assert corpus["source_payload_hash_independently_recomputable"] is False
    assert corpus["raw_source_scope_min_season"] == RAW_SOURCE_REPLAY_CUTOVER_SEASON
    assert corpus["raw_source_full_corpus_game_rows"] == len(games)
    assert corpus["raw_source_evaluated_game_rows"] == 0
    assert corpus["raw_source_excluded_game_rows"] == len(games)
    assert corpus["raw_source_blocked_game_rows"] == 0
    assert corpus["raw_source_historical_corpus_proven"] is False
    assert corpus["raw_source_proof_kind"] == RAW_SOURCE_PROOF_NONE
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
FORWARD_2027_OBSERVED_AT = "2026-11-10T12:00:00+00:00"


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


def _forward_2027_raw_bytes() -> bytes:
    rows = []
    for slot in range(3):
        rows.append(
            {
                "game_id": f"fwd-2027-{slot}",
                "game_date": "2026-11-08",
                "game_date_time": "2026-11-08T19:00:00-05:00",
                "home_id": f"fwd-home-{slot}",
                "away_id": f"fwd-away-{slot}",
                "home_score": str(108 + slot),
                "away_score": str(100 + slot),
                "status_type_completed": "True",
                "status_type_name": "STATUS_FINAL",
                "status_type_description": "Final",
                "status_type_state": "post",
                "season": "2027",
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


def _seed_forward_2027_raw_evidence(db: _FakeDB) -> list[dict]:
    db.storage = _FakeStorage()
    raw_bytes = _forward_2027_raw_bytes()
    normalized = []
    for grouped in index_raw_rows_by_game_id(raw_bytes).values():
        admitted = admit_schedule_rows(
            grouped,
            sport="NBA",
            season=2027,
            observed_at=FORWARD_2027_OBSERVED_AT,
        )
        assert len(admitted) == 1
        normalized.append(admitted[0][1])
    stored = preserve_new_nba_source_rows(
        db,
        season=2027,
        source_url=canonical_source_url(2027),
        raw_bytes=raw_bytes,
        observed_at=FORWARD_2027_OBSERVED_AT,
        candidates=normalized,
    )
    assert stored["stored"] is True
    assert stored["binding_game_ids"] == sorted(
        row["game_id"] for row in normalized
    )
    db.tables["wow_nba_training_games"].extend(normalized)
    return normalized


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


def test_w3std_forward_2027_raw_evidence_clears_provenance_hold(monkeypatch):
    monkeypatch.delenv(RAW_SOURCE_STORAGE_ENABLED_ENV, raising=False)
    historical_games = [
        row for season in (2024, 2025, 2026) for row in _season(season)
    ]
    existing_artifact = _existing_artifact_sentinel()
    existing_snapshot = copy.deepcopy(existing_artifact)
    db = _FakeDB(
        {
            "wow_nba_training_games": historical_games,
            "wow_nba_pregame_feature_rows": _feature_rows(historical_games),
            ARTIFACT_TABLE: [existing_artifact],
            CALIBRATOR_TABLE: [],
            CERTIFICATION_TABLE: [],
            RAW_SNAPSHOT_TABLE: [],
            RAW_BINDING_TABLE: [],
            "wow_nba_training_attestation_receipts": [],
        }
    )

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

    # Forward-only writer binds genuinely new 2027 rows while the unbound
    # historical 2024-2026 training rows already exist.
    forward_games = _seed_forward_2027_raw_evidence(db)
    assert len(forward_games) == 3
    assert len(db.tables[RAW_SNAPSHOT_TABLE]) == 1
    bound_ids = {row["game_id"] for row in db.tables[RAW_BINDING_TABLE]}
    assert bound_ids == {row["game_id"] for row in forward_games}
    assert not bound_ids & {row["game_id"] for row in historical_games}
    assert os.environ.get(RAW_SOURCE_STORAGE_ENABLED_ENV) is None

    db.tables["wow_nba_training_attestation_receipts"] = _attestation_receipts(
        historical_games
    )

    report = run_nba_team_event_certification_replay(db, candidate_binding=binding)
    corpus = report["pregame_corpus"]
    assert report["candidate_scoped_replay"] is True
    assert report["replay_scope"] == "CANDIDATE_BOUND"
    assert report["candidate_binding_attested"] is True
    assert report["artifact_ready"] is True
    assert report["calibrator_ready"] is True
    assert report["numerical_replay_status"] == "PASS"
    assert corpus["settled_game_rows"] == len(historical_games)
    assert corpus["source_payload_raw_bytes_persisted"] is True
    assert corpus["source_payload_hash_independently_recomputable"] is True
    assert RAW_SOURCE_REPLAY_CUTOVER_SEASON == 2027
    assert corpus["raw_source_scope_min_season"] == 2027
    assert corpus["raw_source_full_corpus_game_rows"] == (
        len(historical_games) + len(forward_games)
    )
    assert corpus["raw_source_evaluated_game_rows"] == len(forward_games)
    assert corpus["raw_source_excluded_game_rows"] == len(historical_games)
    assert corpus["raw_source_out_of_scope_game_rows"] == len(historical_games)
    assert corpus["raw_source_cohort_reconciliation_valid"] is True
    assert corpus["raw_source_proof_kind"] == RAW_SOURCE_PROOF_PROSPECTIVE
    assert corpus["raw_source_prospective_cohort_proven"] is True
    assert corpus["raw_source_historical_corpus_proven"] is False
    assert corpus["raw_source_raw_object_verified_rows"] == len(forward_games)
    assert corpus["raw_source_digest_recomputed_rows"] == len(forward_games)
    assert corpus["raw_source_blocked_game_rows"] == 0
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
    assert release["scope_policy"] == RAW_SOURCE_REPLAY_SCOPE_POLICY
    assert release["cutover_season"] == 2027
    assert release["full_corpus_game_rows"] == (
        len(historical_games) + len(forward_games)
    )
    assert release["evaluated_game_rows"] == len(forward_games)
    assert release["excluded_game_rows"] == len(historical_games)
    assert release["cohort_reconciliation_valid"] is True
    assert release["historical_corpus_proven"] is False
    assert release["proof_kind"] == RAW_SOURCE_PROOF_PROSPECTIVE
    assert report["raw_source_release_evidence_sha256"] == _sha256_json(release)
    assert release["verified_source_commitment_rows"] == len(forward_games)

    # Same rows and model corpus, but a different, valid source byte snapshot.
    snapshot = db.tables[RAW_SNAPSHOT_TABLE][0]
    changed_bytes = b"\xef\xbb\xbf" + _forward_2027_raw_bytes()
    changed_hash = hashlib.sha256(changed_bytes).hexdigest()
    snapshot["source_raw_sha256"] = changed_hash
    snapshot["raw_byte_count"] = len(changed_bytes)
    db.storage.objects[object_key(2027, changed_hash)] = changed_bytes
    changed = run_nba_team_event_certification_replay(db, candidate_binding=binding)
    assert changed["pregame_corpus"]["source_payload_raw_bytes_persisted"] is True
    assert changed["raw_source_release_evidence"]["evaluated_cohort_sha256"] == release["evaluated_cohort_sha256"]
    assert changed["raw_source_release_evidence"]["verified_source_commitments_sha256"] != release["verified_source_commitments_sha256"]
    assert changed["raw_source_release_evidence_sha256"] != report["raw_source_release_evidence_sha256"]
    assert changed["replay_evidence_sha256"] != report["replay_evidence_sha256"]

    # Removing one forward-only 2027 binding must fail closed. Historical
    # unbound rows stay excluded and do not supply the missing proof.
    removed = db.tables[RAW_BINDING_TABLE].pop()
    assert removed["game_id"] in {
        row["game_id"] for row in forward_games
    }
    failed = run_nba_team_event_certification_replay(db, candidate_binding=binding)
    failed_corpus = failed["pregame_corpus"]
    assert failed["pregame_corpus_ready"] is False
    assert failed["exact_bundle_match"] is False
    assert failed["status"] == "REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE"
    assert "SOURCE_PROVENANCE_NOT_CERTIFIED" in failed["blockers"]
    assert "RAW_SOURCE_BINDING_MISSING" in failed["blockers"]
    assert failed_corpus["source_payload_raw_bytes_persisted"] is False
    assert failed_corpus["source_payload_hash_independently_recomputable"] is False
    assert failed_corpus["raw_source_evaluated_game_rows"] == len(forward_games)
    assert failed_corpus["raw_source_excluded_game_rows"] == len(historical_games)
    assert failed_corpus["raw_source_blocked_game_rows"] == 1
    assert failed_corpus["raw_source_proof_kind"] == RAW_SOURCE_PROOF_NONE
    assert failed["can_execute"] is False
    assert os.environ.get(RAW_SOURCE_STORAGE_ENABLED_ENV) is None

    # Prospective cohort proof can be valid replay evidence and still cannot
    # authorize historical corpus acceptance.
    from v17.independent_certification_runner import bind_independent_replay
    from v17.mtce_native_certification_bridge import normalize_native_replay_for_cert

    artifact = _artifact_row(db, version)
    candidate = {
        "route": {"sport": "NBA", "surface": "TEAM_EVENT", "market": "WINNER"},
        "artifact": {
            "model_artifact_version": version,
            "artifact_sha256": artifact.get("artifact_checksum"),
            "dataset_hash": artifact.get("training_dataset_hash")
            or (artifact.get("artifact_payload") or {}).get("training_dataset_hash"),
            "code_hash": artifact.get("training_code_sha")
            or (artifact.get("artifact_payload") or {}).get("training_code_sha"),
            "feature_schema_version": artifact.get("feature_schema_version"),
        },
    }
    normalized = normalize_native_replay_for_cert(report, candidate=candidate)
    bound = bind_independent_replay(candidate=candidate, replay=normalized)
    assert bound["ok"] is False
    assert bound["nba_raw_source_proof_valid"] is True
    assert bound["raw_source_proof_kind"] == RAW_SOURCE_PROOF_PROSPECTIVE
    assert "CERT_NBA_HISTORICAL_CORPUS_PROOF_REQUIRED" in bound["blockers"]
    assert normalized["can_execute"] is False
