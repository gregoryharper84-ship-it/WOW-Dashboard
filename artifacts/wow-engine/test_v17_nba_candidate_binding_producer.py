"""Fail-closed regressions for the NBA candidate binding producer.

Covers the gap this branch closes: ``ordered_corpus_manifest_sha256`` and
``calibrator_id`` had no producer, so every real candidate resolved to
``CANDIDATE_BINDING_INCOMPLETE``. Also proves the producer's fingerprint is the
replay's fingerprint — a persisted expectation that the replay cannot reproduce
would be worse than no expectation at all.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from basketball_specialist_pipeline import (
    TRAINING_CODE_FILES,
    TRAINING_CODE_HASH_SCOPE,
    TRAINING_DATASET_HASH_SCOPE,
    TRAINING_EVENT_IDS_HASH_SCOPE,
    _canonical_sha256,
    game_id_set_sha256,
)
from v17.nba_candidate_binding_producer import (
    ARTIFACT_TABLE,
    build_candidate_binding_payload,
    persist_candidate_corpus_binding,
)
from v17.nba_team_event_certification_replay import (
    _artifact_corpus_hash_bound,
    CALIBRATOR_FIELDS,
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    MODEL_FAMILY,
    candidate_binding_complete,
    ordered_corpus_manifest_sha256,
)

GAME_ROWS = [
    {
        "game_id": "g1",
        "settled": True,
        "season": "2024",
        "game_date": "2024-01-02",
        "scheduled_start_utc": "2024-01-02T23:00:00Z",
        "home_team_id": "1610612738",
        "away_team_id": "1610612744",
        "home_score": 110,
        "away_score": 104,
        "home_win": True,
        "source_provider": "ballsports",
        "source_endpoint": "/nba/games",
        "source_retrieved_at": "2024-01-03T04:00:00Z",
        "source_payload_sha256": "a" * 64,
    },
    {
        "game_id": "g2",
        "settled": True,
        "season": "2025",
        "game_date": "2025-01-03",
        "scheduled_start_utc": "2025-01-03T23:30:00Z",
        "home_team_id": "1610612747",
        "away_team_id": "1610612752",
        "home_score": 99,
        "away_score": 101,
        "home_win": False,
        "source_provider": "ballsports",
        "source_endpoint": "/nba/games",
        "source_retrieved_at": "2025-01-04T03:00:00Z",
        "source_payload_sha256": "b" * 64,
    },
    {
        "game_id": "g3",
        "settled": True,
        "season": "2026",
        "game_date": "2026-01-04",
        "scheduled_start_utc": "2026-01-04T23:30:00Z",
        "home_team_id": "1610612751",
        "away_team_id": "1610612761",
        "home_score": 108,
        "away_score": 100,
        "home_win": True,
        "source_provider": "ballsports",
        "source_endpoint": "/nba/games",
        "source_retrieved_at": "2026-01-05T03:00:00Z",
        "source_payload_sha256": "e" * 64,
    },
]

FEATURE_ROWS = [
    {
        "game_id": "g1",
        "as_of": "2024-01-02T12:00:00Z",
        "feature_schema_version": "NBA_TEAM_EVENT_V1",
        "home_games_prior": 20,
        "away_games_prior": 19,
        "feature_payload_sha256": "c" * 64,
    },
    {
        "game_id": "g2",
        "as_of": "2025-01-03T12:00:00Z",
        "feature_schema_version": "NBA_TEAM_EVENT_V1",
        "home_games_prior": 21,
        "away_games_prior": 20,
        "feature_payload_sha256": "d" * 64,
    },
    {
        "game_id": "g3",
        "as_of": "2026-01-04T12:00:00Z",
        "feature_schema_version": "NBA_TEAM_EVENT_V1",
        "home_games_prior": 22,
        "away_games_prior": 21,
        "feature_payload_sha256": "f" * 64,
    },
]

VERSION = "NBA_TEAM_EVENT_LOGISTIC_V1_20240104T000000Z"
CALIBRATOR_VERSION = "NBA_TEAM_EVENT_PLATT_V1_20240104T000000Z"
CALIBRATOR_ID = "11111111-1111-4111-8111-111111111111"


class _Query:
    def __init__(self, db, table):
        self.db = db
        self.table_name = table
        self._filters = []
        self._order = None
        self._limit = None
        self._range = None
        self._update = None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, field, value):
        self._filters.append((field, value))
        return self

    def order(self, field, desc=False, **_kwargs):
        self._order = (field, desc)
        return self

    def limit(self, count):
        self._limit = count
        return self

    def range(self, start, end):
        # Inclusive PostgREST range; the replay's corpus reader paginates this way.
        self._range = (int(start), int(end))
        return self

    def update(self, values):
        self._update = dict(values)
        return self

    def execute(self):
        rows = list(self.db.tables.get(self.table_name, []))
        for field, value in self._filters:
            rows = [row for row in rows if row.get(field) == value]
        if self._order:
            field, desc = self._order
            rows.sort(key=lambda row: str(row.get(field) or ""), reverse=desc)
        if self._range is not None:
            rows = rows[self._range[0] : self._range[1] + 1]
        elif self._limit is not None:
            rows = rows[: self._limit]
        if self._update is not None:
            for row in rows:
                row.update(self._update)
            self.db.updates.append((self.table_name, dict(self._update), len(rows)))
            return SimpleNamespace(data=[dict(row) for row in rows])
        return SimpleNamespace(data=[dict(row) for row in rows])


class FakeDB:
    def __init__(self, tables):
        self.tables = {name: [dict(row) for row in rows] for name, rows in tables.items()}
        self.updates = []

    def table(self, name):
        return _Query(self, name)


ARTIFACT_CHECKSUM_FIELDS = (
    "sport", "model_family", "model_artifact_version", "feature_schema_version",
    "feature_names", "intercept", "coefficients", "means", "scales",
)


def _artifact_payload(**overrides):
    training_code_manifest = [
        {"path": path, "sha256": "9" * 64}
        for path in TRAINING_CODE_FILES
    ]
    training_code_sha = _canonical_sha256(
        {"kind": TRAINING_CODE_HASH_SCOPE, "files": training_code_manifest}
    )
    payload = {
        "sport": "NBA",
        "model_family": MODEL_FAMILY,
        "model_artifact_version": VERSION,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_names": list(FEATURE_NAMES),
        "intercept": 0.1,
        "coefficients": [0.01] * len(FEATURE_NAMES),
        "means": [0.0] * len(FEATURE_NAMES),
        "scales": [1.0] * len(FEATURE_NAMES),
        "training_row_count": 100,
        "holdout_row_count": 30,
        "train_start_date": "2023-10-01",
        "train_end_date": "2024-01-01",
        "holdout_brier": 0.2,
        "holdout_log_loss": 0.6,
        "holdout_accuracy": 0.55,
        "training_dataset_hash": "7" * 64,
        "training_dataset_hash_scope": TRAINING_DATASET_HASH_SCOPE,
        "training_code_sha": training_code_sha,
        "training_code_sha_scope": TRAINING_CODE_HASH_SCOPE,
        "training_code_manifest": training_code_manifest,
        "training_event_ids_sha256": game_id_set_sha256(
            [row["game_id"] for row in GAME_ROWS],
            sport="NBA",
        ),
        "training_event_ids_hash_scope": TRAINING_EVENT_IDS_HASH_SCOPE,
        "training_corpus_row_count": len(GAME_ROWS),
        "training_feature_row_count": len(FEATURE_ROWS),
    }
    payload.update(overrides)
    checksum_body = {field: payload[field] for field in ARTIFACT_CHECKSUM_FIELDS}
    payload["artifact_checksum"] = hashlib.sha256(
        json.dumps(checksum_body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return payload


def _artifact_row(**overrides):
    payload_overrides = overrides.pop("artifact_payload", {})
    payload = _artifact_payload(**payload_overrides)
    row = {
        "artifact_id": "22222222-2222-4222-8222-222222222222",
        "sport": "NBA",
        "model_family": MODEL_FAMILY,
        "model_artifact_version": VERSION,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "artifact_format": "WOW_BASKETBALL_LOGISTIC_JSON_V1",
        "artifact_payload": payload,
        "artifact_checksum": payload["artifact_checksum"],
        "training_row_count": payload["training_row_count"],
        "train_start_date": payload["train_start_date"],
        "train_end_date": payload["train_end_date"],
        "holdout_row_count": payload["holdout_row_count"],
        "holdout_brier": payload["holdout_brier"],
        "holdout_log_loss": payload["holdout_log_loss"],
        "holdout_accuracy": payload["holdout_accuracy"],
        "promoted": False,
        "active": False,
        "certified_at": None,
        "created_at": "2024-01-04T00:00:00+00:00",
        "calibrator_id": None,
        "ordered_corpus_manifest_sha256": None,
    }
    row.update(overrides)
    return row

def _calibrator_row(**overrides):
    row = {
        "calibrator_id": CALIBRATOR_ID,
        "sport": "NBA",
        "calibrator_version": CALIBRATOR_VERSION,
        "model_artifact_version": VERSION,
        "calibration_method": "PLATT_TIME_SPLIT_V1",
        "coefficients": {"a": 1.0, "b": -0.05},
        "calibration_row_count": 100,
        "brier": 0.2,
        "log_loss": 0.6,
        "ece": 0.02,
        "calibration_bias": 0.0,
        "calibration_artifact_sha256": "f" * 64,
        "created_at": "2024-01-04T00:00:00+00:00",
    }
    row.update(overrides)
    return row


def _db(*, artifact=None, calibrators=None, games=None, features=None):
    return FakeDB(
        {
            ARTIFACT_TABLE: [artifact if artifact is not None else _artifact_row()],
            "wow_basketball_team_event_calibrators": (
                calibrators if calibrators is not None else [_calibrator_row()]
            ),
            "wow_nba_training_games": list(GAME_ROWS if games is None else games),
            "wow_nba_pregame_feature_rows": list(
                FEATURE_ROWS if features is None else features
            ),
        }
    )


def _reference_manifest(games, features):
    """Independent implementation of the documented byte format."""
    games_by_id = {row["game_id"]: row for row in games}
    features_by_id = {row["game_id"]: row for row in features}
    digest = hashlib.sha256()
    for game_id in sorted(games_by_id):
        row = games_by_id[game_id]
        digest.update(
            (
                "G|"
                + "|".join(
                    [
                        game_id,
                        str(row["season"]),
                        str(row["game_date"]),
                        str(row["scheduled_start_utc"]),
                        str(row["home_team_id"]),
                        str(row["away_team_id"]),
                        str(row["home_score"]),
                        str(row["away_score"]),
                        str(row["source_provider"]),
                        str(row["source_endpoint"]),
                        str(row["source_retrieved_at"]),
                        str(row["source_payload_sha256"]),
                        str(row["home_win"]),
                    ]
                )
                + "\n"
            ).encode("utf-8")
        )
    for game_id in sorted(features_by_id):
        row = features_by_id[game_id]
        digest.update(
            (
                "F|"
                + "|".join(
                    [
                        game_id,
                        str(row["as_of"]),
                        str(row["feature_schema_version"]),
                        str(row["home_games_prior"]),
                        str(row["away_games_prior"]),
                        str(row["feature_payload_sha256"]),
                    ]
                )
                + "\n"
            ).encode("utf-8")
        )
    return digest.hexdigest()


# --------------------------------------------------------------------------- #
# Fingerprint authority
# --------------------------------------------------------------------------- #


def test_manifest_matches_independent_reference_implementation():
    assert ordered_corpus_manifest_sha256(GAME_ROWS, FEATURE_ROWS) == _reference_manifest(
        GAME_ROWS, FEATURE_ROWS
    )


def test_manifest_is_order_independent_and_row_sensitive():
    forward = ordered_corpus_manifest_sha256(GAME_ROWS, FEATURE_ROWS)
    reversed_input = ordered_corpus_manifest_sha256(
        list(reversed(GAME_ROWS)), list(reversed(FEATURE_ROWS))
    )
    assert forward == reversed_input

    mutated = [dict(row) for row in GAME_ROWS]
    mutated[0]["home_score"] = 111
    assert ordered_corpus_manifest_sha256(mutated, FEATURE_ROWS) != forward


def test_manifest_preserves_zero_and_false_tokens():
    # A legitimate 0 must not collapse into the empty-string token.
    zeroed = [dict(row) for row in GAME_ROWS]
    zeroed[0]["home_score"] = 0
    zero_manifest = ordered_corpus_manifest_sha256(zeroed, FEATURE_ROWS)
    missing = [dict(row) for row in GAME_ROWS]
    missing[0]["home_score"] = None
    assert zero_manifest != ordered_corpus_manifest_sha256(missing, FEATURE_ROWS)


# --------------------------------------------------------------------------- #
# Persisting the binding
# --------------------------------------------------------------------------- #


def test_persist_writes_manifest_and_calibrator_id():
    db = _db()
    before = build_candidate_binding_payload(db, VERSION)
    assert before["candidate"] is None
    assert "CANDIDATE_CORPUS_MANIFEST_NOT_PERSISTED" in before["blockers"]

    receipt = persist_candidate_corpus_binding(db, VERSION)
    assert receipt["status"] == "BINDING_PERSISTED"
    assert receipt["persisted"] is True
    assert receipt["can_execute"] is False
    assert receipt["artifact_integrity_valid"] is True
    assert receipt["artifact_provenance_ready"] is True
    assert receipt["artifact_provenance_blockers"] == []

    row = db.tables[ARTIFACT_TABLE][0]
    assert row["ordered_corpus_manifest_sha256"] == _reference_manifest(
        GAME_ROWS, FEATURE_ROWS
    )
    assert row["calibrator_id"] == CALIBRATOR_ID


def test_persist_refuses_tampered_artifact_before_binding():
    db = _db()
    db.tables[ARTIFACT_TABLE][0]["artifact_payload"]["coefficients"][0] = 0.987654

    receipt = persist_candidate_corpus_binding(db, VERSION)

    assert receipt["status"] == "HOLD"
    assert receipt["code"] == "CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE"
    assert db.updates == []


@pytest.mark.parametrize(
    ("payload_overrides", "expected_blocker"),
    [
        ({"training_dataset_hash": ""}, "CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE"),
        ({"training_code_sha": ""}, "CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE"),
        ({"training_code_sha": "not-a-sha256"}, "CANDIDATE_TRAINING_CODE_HASH_MISSING_OR_MALFORMED"),
        ({"training_code_manifest": []}, "CANDIDATE_TRAINING_CODE_MANIFEST_MISMATCH"),
        (
            {
                "training_code_manifest": [
                    {"path": path, "sha256": "f" * 64}
                    for path in TRAINING_CODE_FILES
                ],
            },
            "CANDIDATE_TRAINING_CODE_MANIFEST_MISMATCH",
        ),
    ],
)
def test_manifest_binding_refuses_incomplete_training_provenance(
    payload_overrides, expected_blocker
):
    db = _db(artifact=_artifact_row(artifact_payload=payload_overrides))

    receipt = persist_candidate_corpus_binding(db, VERSION)

    assert receipt["status"] == "HOLD"
    assert receipt["persisted"] is False
    assert expected_blocker in receipt["blockers"]
    assert db.updates == []
    assert db.tables[ARTIFACT_TABLE][0]["ordered_corpus_manifest_sha256"] is None
    assert db.tables[ARTIFACT_TABLE][0]["calibrator_id"] is None

    candidate = build_candidate_binding_payload(db, VERSION)
    assert candidate["status"] == "HOLD"
    assert candidate["candidate"] is None


def test_training_dataset_hash_and_ordered_corpus_manifest_remain_distinct():
    db = _db()
    original_dataset_hash = db.tables[ARTIFACT_TABLE][0]["artifact_payload"]["training_dataset_hash"]

    receipt = persist_candidate_corpus_binding(db, VERSION)

    assert receipt["status"] == "BINDING_PERSISTED"
    row = db.tables[ARTIFACT_TABLE][0]
    assert row["artifact_payload"]["training_dataset_hash"] == original_dataset_hash
    assert row["ordered_corpus_manifest_sha256"] == _reference_manifest(GAME_ROWS, FEATURE_ROWS)
    assert row["ordered_corpus_manifest_sha256"] != original_dataset_hash


def test_persist_refuses_training_event_set_mismatch_before_binding():
    db = _db()
    db.tables[ARTIFACT_TABLE][0]["artifact_payload"]["training_event_ids_sha256"] = "f" * 64

    receipt = persist_candidate_corpus_binding(db, VERSION)

    assert receipt["status"] == "HOLD"
    assert "CANDIDATE_TRAINING_EVENT_ID_SET_MISMATCH" in receipt["blockers"]
    assert db.updates == []


def test_persist_refuses_training_corpus_shape_mismatch_before_binding():
    db = _db()
    db.tables[ARTIFACT_TABLE][0]["artifact_payload"]["training_feature_row_count"] = 99

    receipt = persist_candidate_corpus_binding(db, VERSION)

    assert receipt["status"] == "HOLD"
    assert "CANDIDATE_TRAINING_CORPUS_SHAPE_MISMATCH" in receipt["blockers"]
    assert db.updates == []


def test_persist_refuses_training_code_manifest_digest_mismatch():
    db = _db()
    db.tables[ARTIFACT_TABLE][0]["artifact_payload"]["training_code_manifest"][0]["sha256"] = "f" * 64

    receipt = persist_candidate_corpus_binding(db, VERSION)

    assert receipt["status"] == "HOLD"
    assert "CANDIDATE_TRAINING_CODE_MANIFEST_MISMATCH" in receipt["blockers"]
    assert db.updates == []


def test_persist_refuses_ambiguous_training_hash_scope():
    db = _db()
    db.tables[ARTIFACT_TABLE][0]["artifact_payload"]["training_dataset_hash_scope"] = "RAW_SOURCE_FILE_SHA256"

    receipt = persist_candidate_corpus_binding(db, VERSION)

    assert receipt["status"] == "HOLD"
    assert "CANDIDATE_TRAINING_HASH_SCOPE_MISMATCH" in receipt["blockers"]
    assert db.updates == []


def test_persist_is_idempotent_and_never_rewrites():
    db = _db()
    assert persist_candidate_corpus_binding(db, VERSION)["status"] == "BINDING_PERSISTED"
    second = persist_candidate_corpus_binding(db, VERSION)
    assert second["status"] == "BINDING_ALREADY_PERSISTED"
    assert second["persisted"] is False
    assert len(db.updates) == 1


def test_persist_refuses_missing_artifact():
    db = _db()
    db.tables[ARTIFACT_TABLE] = []
    receipt = persist_candidate_corpus_binding(db, VERSION)
    assert receipt["status"] == "HOLD"
    assert receipt["code"] == "CANDIDATE_ARTIFACT_NOT_FOUND"
    assert receipt["persisted"] is False
    assert db.updates == []


def test_persist_refuses_ambiguous_calibrator():
    db = _db(calibrators=[_calibrator_row(), _calibrator_row(calibrator_id="33333333-3333-4333-8333-333333333333")])
    receipt = persist_candidate_corpus_binding(db, VERSION)
    assert receipt["code"] == "CANDIDATE_CALIBRATOR_AMBIGUOUS"
    assert db.updates == []


def test_persist_refuses_empty_corpus():
    db = _db(games=[], features=[])
    receipt = persist_candidate_corpus_binding(db, VERSION)
    assert receipt["status"] == "HOLD"
    # Empty settled rows cannot satisfy the approved W3STD seasons.
    assert receipt["code"] == "NBA_FIT_CORPUS_SEASON_ABSENT"
    assert db.updates == []


def test_persist_refuses_duplicate_game_rows():
    db = _db(games=GAME_ROWS + [dict(GAME_ROWS[0])])
    receipt = persist_candidate_corpus_binding(db, VERSION)
    assert receipt["code"] == "CANDIDATE_CORPUS_DUPLICATE_GAME_IDS"
    assert db.updates == []


def test_persist_refuses_feature_row_without_game():
    orphan = [dict(row) for row in FEATURE_ROWS]
    orphan[1]["game_id"] = "g-orphan"
    db = _db(features=orphan)
    receipt = persist_candidate_corpus_binding(db, VERSION)
    assert receipt["code"] == "CANDIDATE_CORPUS_FEATURE_WITHOUT_GAME"
    assert db.updates == []


def test_persist_fails_closed_when_approved_window_season_absent():
    """Binding must not invent a W3STD corpus from a partial season set."""
    db = _db(games=GAME_ROWS[:2], features=FEATURE_ROWS[:2])
    receipt = persist_candidate_corpus_binding(db, VERSION)
    assert receipt["status"] == "HOLD"
    assert receipt["code"] == "NBA_FIT_CORPUS_SEASON_ABSENT"
    assert db.updates == []


def test_persist_drops_out_of_window_seasons_before_binding():
    """Seasons outside 2024-2026 never enter the immutable ordered manifest."""
    extra_game = dict(GAME_ROWS[0])
    extra_game.update(
        {
            "game_id": "g-legacy",
            "season": "2022",
            "game_date": "2022-01-01",
            "source_payload_sha256": "1" * 64,
        }
    )
    extra_feature = dict(FEATURE_ROWS[0])
    extra_feature.update({"game_id": "g-legacy", "feature_payload_sha256": "2" * 64})
    db = _db(games=GAME_ROWS + [extra_game], features=FEATURE_ROWS + [extra_feature])
    receipt = persist_candidate_corpus_binding(db, VERSION)
    assert receipt["status"] == "BINDING_PERSISTED"
    assert receipt["corpus_rows"] == len(GAME_ROWS)
    assert receipt["feature_rows"] == len(FEATURE_ROWS)
    observed = receipt["observed_corpus_manifest_sha256"]
    assert observed == ordered_corpus_manifest_sha256(GAME_ROWS, FEATURE_ROWS)
    assert "g-legacy" not in observed


def test_persist_refuses_conflicting_immutable_manifest():
    # A stored expectation that no longer describes this corpus is a governance
    # conflict: no write, typed blocker.
    db = _db(artifact=_artifact_row(ordered_corpus_manifest_sha256="9" * 64))
    receipt = persist_candidate_corpus_binding(db, VERSION)
    assert receipt["status"] == "HOLD"
    assert receipt["code"] == "CANDIDATE_CORPUS_MANIFEST_IMMUTABLE_CONFLICT"
    assert db.updates == []


def test_persist_refuses_repointing_calibrator():
    db = _db(artifact=_artifact_row(calibrator_id="44444444-4444-4444-8444-444444444444"))
    receipt = persist_candidate_corpus_binding(db, VERSION)
    assert receipt["code"] == "CANDIDATE_CALIBRATOR_BINDING_IMMUTABLE_CONFLICT"
    assert db.updates == []


def test_persist_only_claims_when_the_write_is_readable():
    db = _db()
    # A transport that silently drops the write must not yield a success receipt.
    original = _Query.execute

    def dropping_execute(query):
        result = original(query)
        if query._update is not None:
            for row in db.tables.get(query.table_name, []):
                for key in query._update:
                    row[key] = None
        return result

    _Query.execute = dropping_execute
    try:
        receipt = persist_candidate_corpus_binding(db, VERSION)
    finally:
        _Query.execute = original
    assert receipt["status"] == "HOLD"
    assert receipt["code"] == "CANDIDATE_BINDING_PERSIST_VERIFY_FAILED"
    assert receipt["persisted"] is False


def test_persist_verify_fails_closed_when_readback_reports_blockers(monkeypatch):
    """BINDING_PERSISTED requires clean verify readback, not write-only success."""
    import v17.nba_candidate_binding_producer as producer

    db = _db()
    real_resolve = producer._resolve
    calls = {"n": 0}

    def resolve_with_poisoned_verify(db_arg, version, sport):
        calls["n"] += 1
        resolved = real_resolve(db_arg, version, sport)
        if calls["n"] >= 2:
            resolved = dict(resolved)
            resolved["blockers"] = ["CANDIDATE_CORPUS_UNREADABLE"]
            resolved["observed_manifest"] = "0" * 64
        return resolved

    monkeypatch.setattr(producer, "_resolve", resolve_with_poisoned_verify)
    receipt = persist_candidate_corpus_binding(db, VERSION)
    assert receipt["status"] == "HOLD"
    assert receipt["code"] == "CANDIDATE_BINDING_PERSIST_VERIFY_FAILED"
    assert receipt["persisted"] is False
    assert "CANDIDATE_CORPUS_UNREADABLE" in receipt["verify_blockers"]


def test_persist_refuses_unsupported_sport():
    receipt = persist_candidate_corpus_binding(_db(), VERSION, sport="WNBA")
    assert receipt["code"] == "CANDIDATE_BINDING_SPORT_UNSUPPORTED"
    assert receipt["can_execute"] is False


# --------------------------------------------------------------------------- #
# Surfacing the binding
# --------------------------------------------------------------------------- #


def test_binding_still_holds_without_dataset_and_code_hashes():
    """The producer must not invent the two provenance digests it cannot prove."""
    db = _db(artifact=_artifact_row(
        artifact_payload={"training_dataset_hash": None, "training_code_sha": None}
    ))
    persist_candidate_corpus_binding(db, VERSION)
    result = build_candidate_binding_payload(db, VERSION)
    assert result["status"] == "HOLD"
    assert result["candidate"] is None
    assert result["bindings_complete"] is False
    assert "CANDIDATE_DATASET_HASH_MISSING" in result["blockers"]
    assert "CANDIDATE_CODE_HASH_MISSING" in result["blockers"]
    assert result["can_execute"] is False
    assert candidate_binding_complete(result["binding"]) is False


def test_binding_complete_round_trips_through_the_bridge():
    payload = {"training_dataset_hash": "7" * 64}
    db = _db(artifact=_artifact_row(artifact_payload=payload))
    persist_candidate_corpus_binding(db, VERSION)

    result = build_candidate_binding_payload(db, VERSION)
    assert result["status"] == "BINDING_COMPLETE", result["blockers"]
    assert result["bindings_complete"] is True
    assert result["blockers"] == []
    assert candidate_binding_complete(result["binding"]) is True

    from v17.mtce_native_certification_bridge import extract_candidate_binding

    assert extract_candidate_binding(result["candidate"]) == result["binding"]
    assert result["can_execute"] is False
    assert result["candidate"]["route_key"] == "NBA.TEAM_EVENT.WINNER"


def test_binding_refuses_unpersisted_manifest():
    payload = {"training_dataset_hash": "7" * 64}
    db = _db(artifact=_artifact_row(artifact_payload=payload))
    result = build_candidate_binding_payload(db, VERSION)
    assert result["candidate"] is None
    assert "CANDIDATE_CORPUS_MANIFEST_NOT_PERSISTED" in result["blockers"]


def test_binding_refuses_manifest_that_no_longer_matches_corpus():
    payload = {"training_dataset_hash": "7" * 64}
    db = _db(artifact=_artifact_row(artifact_payload=payload))
    persist_candidate_corpus_binding(db, VERSION)
    # The governed corpus moves on; the artifact's expectation must not.
    db.tables["wow_nba_training_games"][0]["home_score"] = 111
    result = build_candidate_binding_payload(db, VERSION)
    assert result["candidate"] is None
    assert result["bindings_complete"] is False
    assert "CANDIDATE_CORPUS_MANIFEST_IMMUTABLE_CONFLICT" in result["blockers"]


def test_binding_refuses_malformed_digests():
    payload = {"training_dataset_hash": "not-a-digest"}
    db = _db(artifact=_artifact_row(artifact_payload=payload))
    persist_candidate_corpus_binding(db, VERSION)
    result = build_candidate_binding_payload(db, VERSION)
    assert result["candidate"] is None
    assert "CANDIDATE_BINDING_DIGEST_MALFORMED_DATASET_HASH" in result["blockers"]


def test_no_payload_can_enable_execution():
    payload = {"training_dataset_hash": "7" * 64}
    db = _db(artifact=_artifact_row(artifact_payload=payload))
    persist = persist_candidate_corpus_binding(db, VERSION)
    built = build_candidate_binding_payload(db, VERSION)
    for document in (persist, built):
        assert document["can_execute"] is False
        assert document["automatic_certification"] is False
        assert document["automatic_promotion"] is False
    assert built["probability_publishable"] is False
    assert built["rank_eligible"] is False
    assert json.dumps(built).count('"can_execute": true') == 0


# --------------------------------------------------------------------------- #
# Operable surface: the CLI the governed lane runs
# --------------------------------------------------------------------------- #


def test_cli_binds_and_emits_a_complete_candidate(monkeypatch, tmp_path):
    from v17 import nba_candidate_binding_producer as producer

    payload = {"training_dataset_hash": "7" * 64}
    db = _db(artifact=_artifact_row(artifact_payload=payload))
    monkeypatch.setattr("basketball_specialist_pipeline._client", lambda: db)

    out = tmp_path / "candidate.json"
    code = producer.main(
        ["--model-artifact-version", VERSION, "--bind", "--out", str(out)]
    )
    document = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0
    assert document["persist"]["status"] == "BINDING_PERSISTED"
    assert document["surface"]["bindings_complete"] is True
    assert document["surface"]["can_execute"] is False


def test_cli_exit_code_is_nonzero_when_binding_stays_incomplete(monkeypatch, tmp_path):
    from v17 import nba_candidate_binding_producer as producer

    db = _db(artifact=_artifact_row(
        artifact_payload={"training_dataset_hash": None, "training_code_sha": None}
    ))  # no dataset/code hash: must not be reported as a complete binding
    monkeypatch.setattr("basketball_specialist_pipeline._client", lambda: db)

    out = tmp_path / "candidate.json"
    code = producer.main(
        ["--model-artifact-version", VERSION, "--bind", "--out", str(out)]
    )
    document = json.loads(out.read_text(encoding="utf-8"))
    assert code == 2
    assert document["surface"]["candidate"] is None
    assert document["surface"]["can_execute"] is False


def test_training_dataset_hash_and_ordered_manifest_are_distinct_binding_domains():
    artifact_payload = _artifact_row()["artifact_payload"]
    dataset_hash = artifact_payload["training_dataset_hash"]
    observed_manifest = _reference_manifest(GAME_ROWS, FEATURE_ROWS)

    # These are real fixture commitments from the two canonical encodings.
    assert dataset_hash != observed_manifest
    assert _artifact_corpus_hash_bound(dataset_hash, True)
    assert not _artifact_corpus_hash_bound(dataset_hash, False)
    assert not _artifact_corpus_hash_bound("", True)
    assert not _artifact_corpus_hash_bound("not-a-sha256", True)
