"""Read-only numerical replay tests for the NBA fitted team/event bundle."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import csv
import hashlib
import io
import json
import math
from pathlib import Path
from types import SimpleNamespace
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from basketball_team_event_specialist import (
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    MODEL_FAMILY,
    TrainingGame,
    build_pregame_features,
)
import v17.nba_team_event_certification_replay as nba_replay_module
from v17.nba_team_event_certification_replay import run_nba_team_event_certification_replay
from v17 import nba_raw_source_extractor as raw_extractor
from v17.nba_raw_source_storage import (
    BINDING_TABLE as RAW_BINDING_TABLE,
    RAW_BUCKET,
    SNAPSHOT_TABLE as RAW_SNAPSHOT_TABLE,
    canonical_source_url as raw_canonical_source_url,
    object_key as raw_object_key,
    preserve_new_nba_source_rows,
)
from v17.nba_team_event_source_payload_archive import (
    attach_preimage_to_normalized_row,
    build_archive_insert_row,
)
from v17.multisport_team_event_calibration import calibration_payload_sha256
from v17.team_event_certification_replay import run_certification_replay


def _sha(payload):
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, table, rows):
        self.db = db
        self.table = table
        self.rows = list(rows)
        self.filters = []
        self.in_filters = []
        self.orderings = []
        self.ordering = None
        self.start = None
        self.end = None
        self.max_rows = None
        self.op = "select"
        self.insert_payload = None

    def select(self, _fields):
        return self

    def eq(self, field, value):
        self.filters.append((field, value))
        return self

    def in_(self, field, values):
        self.in_filters.append((field, set(values)))
        return self

    def order(self, field, desc=False):
        self.orderings.append(field)
        self.ordering = (field, desc)
        return self

    def range(self, start, end):
        self.start, self.end = start, end
        return self

    def limit(self, count):
        self.max_rows = count
        return self

    def insert(self, payload):
        self.op = "insert"
        self.insert_payload = dict(payload)
        return self

    def execute(self):
        if self.op == "insert":
            table_rows = self.db.tables.setdefault(self.table, [])
            record = dict(self.insert_payload)
            if self.table == "wow_nba_source_snapshots" and not record.get("snapshot_id"):
                record["snapshot_id"] = f"raw-e2e-snapshot-{len(table_rows) + 1}"
            table_rows.append(record)
            return _Result([dict(record)])
        rows = [
            row for row in self.rows
            if all(row.get(field) == value for field, value in self.filters)
            and all(row.get(field) in values for field, values in self.in_filters)
        ]
        if self.ordering:
            field, desc = self.ordering
            rows.sort(key=lambda row: str(row.get(field) or ""), reverse=desc)
        if self.start is not None:
            rows = rows[self.start:self.end + 1]
        elif self.max_rows is not None:
            rows = rows[:self.max_rows]
        return _Result(rows)


class _DB:
    def __init__(self, tables):
        self.tables = tables
        self.queries = []

    def table(self, name):
        query = _Query(self, name, self.tables.get(name, []))
        self.queries.append((name, query))
        return query


def _fixture():
    games = []
    base = date(2025, 3, 1)

    # Five prior appearances for both target teams. The ten opponents are
    # unique and have fewer than five prior games, so only target games form
    # feature rows under MIN_PRIOR_GAMES=5.
    for index in range(5):
        day = (base + timedelta(days=index)).isoformat()
        games.append({
            "game_id": f"history-a-{index}",
            "season": 2025,
            "game_date": day,
            "status": "Final",
            "home_team_id": "A",
            "away_team_id": f"AX{index}",
            "home_score": 100 + index,
            "away_score": 90,
            "home_win": True,
        })
        games.append({
            "game_id": f"history-b-{index}",
            "season": 2025,
            "game_date": day,
            "status": "Final",
            "home_team_id": "B",
            "away_team_id": f"BX{index}",
            "home_score": 90,
            "away_score": 95 + index,
            "home_win": False,
        })

    target_games = [
        ("train-1", "2025-03-06", "A", "B", 101, 99),
        ("train-2", "2025-03-07", "B", "A", 98, 100),
        ("holdout-1", "2025-03-08", "A", "B", 102, 100),
    ]
    for game_id, game_date, home, away, home_score, away_score in target_games:
        games.append({
            "game_id": game_id,
            "season": 2025,
            "game_date": game_date,
            "status": "Final",
            "home_team_id": home,
            "away_team_id": away,
            "home_score": home_score,
            "away_score": away_score,
            "home_win": home_score > away_score,
        })

    training_rows = []
    training_games = []
    for row in games:
        game_id = row["game_id"]
        source_hash = hashlib.sha256(("source:" + game_id).encode()).hexdigest()
        training_rows.append({
            **row,
            "source_provider": "SPORTSDATAVERSE_ESPN",
            "source_endpoint": "https://data.example/nba/schedule.csv",
            "source_retrieved_at": "2026-11-08T18:00:00+00:00",
            "source_payload_sha256": source_hash,
            "settled": True,
        })
        training_games.append(TrainingGame(
            game_id=game_id,
            sport="NBA",
            season=2025,
            game_date=date.fromisoformat(row["game_date"]),
            home_team_id=row["home_team_id"],
            away_team_id=row["away_team_id"],
            home_score=row["home_score"],
            away_score=row["away_score"],
        ))

    generated = build_pregame_features(training_games, "NBA")
    feature_rows = []
    for row in generated:
        values = {
            name: float(value)
            for name, value in zip(FEATURE_NAMES, row.values)
        }
        payload = {
            "sport": "NBA",
            "game_id": row.game_id,
            "game_date": row.game_date.isoformat(),
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "home_games_prior": row.home_games_prior,
            "away_games_prior": row.away_games_prior,
            "features": values,
        }
        feature_rows.append({
            "game_id": row.game_id,
            "as_of": datetime.combine(
                row.game_date, time.min, tzinfo=timezone.utc
            ).isoformat(),
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "home_games_prior": row.home_games_prior,
            "away_games_prior": row.away_games_prior,
            "feature_payload": payload,
            "feature_payload_sha256": _sha(payload),
        })

    version = "NBA_TEAM_EVENT_LOGISTIC_V1_TEST"
    core = {
        "sport": "NBA",
        "model_family": MODEL_FAMILY,
        "model_artifact_version": version,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_names": list(FEATURE_NAMES),
        "intercept": 0.0,
        "coefficients": [0.0] * len(FEATURE_NAMES),
        "means": [0.0] * len(FEATURE_NAMES),
        "scales": [1.0] * len(FEATURE_NAMES),
    }
    artifact_checksum = _sha(core)
    raw_brier = 0.25
    raw_log_loss = math.log(2.0)
    artifact_payload = {
        **core,
        "training_row_count": 2,
        "holdout_row_count": 1,
        "train_start_date": "2025-03-06",
        "train_end_date": "2025-03-07",
        "holdout_brier": raw_brier,
        "holdout_log_loss": raw_log_loss,
        "holdout_accuracy": 1.0,
        "artifact_checksum": artifact_checksum,
    }
    artifact = {
        "artifact_id": "nba-artifact-1",
        "sport": "NBA",
        "model_family": MODEL_FAMILY,
        "model_artifact_version": version,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "artifact_format": "WOW_BASKETBALL_LOGISTIC_JSON_V1",
        "artifact_payload": artifact_payload,
        "artifact_checksum": artifact_checksum,
        "training_row_count": 2,
        "train_start_date": "2025-03-06",
        "train_end_date": "2025-03-07",
        "holdout_row_count": 1,
        "holdout_brier": raw_brier,
        "holdout_log_loss": raw_log_loss,
        "holdout_accuracy": 1.0,
        "promoted": False,
        "active": False,
        "certified_at": None,
        "created_at": "2026-11-08T18:20:41+00:00",
    }
    calibrator = {
        "calibrator_id": "nba-calibrator-1",
        "sport": "NBA",
        "calibrator_version": "NBA_TEAM_EVENT_PLATT_V1_TEST",
        "model_artifact_version": version,
        "calibration_method": "PLATT_TIME_SPLIT_V1",
        "coefficients": {"a": 0.0, "b": 1.0},
        "calibration_row_count": 2,
        "brier": 0.25,
        "log_loss": math.log(2.0),
        "ece": 0.0,
        "calibration_bias": 0.0,
        "promoted": False,
        "active": False,
        "created_at": "2026-11-08T18:20:41+00:00",
    }
    holdout_evidence = {
        "holdout_rows": 1,
        "holdout_start_date": "2025-03-08",
        "holdout_end_date": "2025-03-08",
        "calibrated_brier": 0.25,
        "calibrated_log_loss": math.log(2.0),
        "mean_calibrated_probability": 0.5,
        "observed_home_win_rate": 1.0,
        "calibration_bias": -0.5,
        "publication_authorized": False,
        "can_execute": False,
    }
    certification = {
        "sport": "NBA",
        "capability_status": "SHADOW",
        "reason_code": "CERTIFICATION_REPLAY_REQUIRED",
        "model_artifact_version": version,
        "calibrator_version": calibrator["calibrator_version"],
        "corpus_rows": len(training_rows),
        "settled_rows": len(training_rows),
        "certification_notes": {
            "calibration_training_cutoff": "2025-03-07",
            "calibration_training_rows": 2,
            "calibration_holdout_overlap_rows": 0,
            "untouched_holdout_evidence": holdout_evidence,
            "provenance_complete": True,
            "promotion_attempted": False,
            "can_execute": False,
        },
        "updated_at": "2026-11-08T18:20:41+00:00",
    }
    tables = {
        "wow_basketball_team_event_model_artifacts": [artifact],
        "wow_basketball_team_event_calibrators": [calibrator],
        "wow_basketball_team_event_certification": [certification],
        "wow_team_event_specialist_certifications": [],
        "wow_nba_training_games": training_rows,
        "wow_nba_pregame_feature_rows": feature_rows,
        "wow_d1_candidate_artifacts": [],
        "wow_d1_certification_evidence_receipts": [],
    }
    return tables


def test_nba_replay_reproduces_holdout_but_keeps_incomplete_bundle_held():
    report = run_nba_team_event_certification_replay(_DB(_fixture()))

    assert report["status"] == "REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE"
    assert report["numerical_replay_status"] == "PASS"
    assert report["numerical_replay_metrics_match"] is True
    assert report["artifact_integrity_valid"] is True
    assert report["artifact_ready"] is False
    assert report["calibrator_model_artifact_version_match"] is True
    assert report["calibrator_checksum_persisted"] is False
    assert report["calibrator_ready"] is False
    assert report["pregame_corpus"]["feature_reconstruction_status"] == "PASS"
    assert report["pregame_corpus"]["source_provenance_fields_valid"] is True
    assert report["pregame_corpus"]["source_payload_raw_bytes_persisted"] is False
    assert report["pregame_corpus"]["source_payload_hash_independently_recomputable"] is False
    assert report["pregame_corpus"]["settled_game_rows"] == 13
    assert report["pregame_corpus"]["persisted_feature_rows"] == 3
    assert report["pregame_corpus"]["settled_games_without_features"] == 10
    assert report["pregame_corpus_ready"] is False
    assert report["exact_bundle_match"] is False
    assert report["immutable_certification_record_present"] is False
    assert report["immutable_replay_receipt_persisted"] is False
    assert report["probability_publishable"] is False
    assert report["rank_eligible"] is False
    assert report["can_execute"] is False
    assert len(report["replay_evidence_sha256"]) == 64


def test_nba_replay_does_not_treat_a_missing_artifact_as_a_candidate():
    tables = _fixture()
    tables["wow_basketball_team_event_model_artifacts"] = []
    report = run_nba_team_event_certification_replay(_DB(tables))

    assert report["status"] == "CANDIDATE_ARTIFACT_MISSING"
    assert report["blockers"] == ["CANDIDATE_ARTIFACT_MISSING"]
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_nba_replay_detects_a_tampered_feature_payload_hash():
    tables = _fixture()
    tables["wow_nba_pregame_feature_rows"][0]["feature_payload_sha256"] = "f" * 64
    report = run_nba_team_event_certification_replay(_DB(tables))

    assert report["numerical_replay_status"] == "PASS"
    assert report["pregame_corpus"]["feature_reconstruction_status"] == "BLOCKED"
    assert report["pregame_corpus"]["source_payload_hash_independently_recomputable"] is False
    assert "SOURCE_PROVENANCE_NOT_CERTIFIED" in report["blockers"]
    assert report["exact_bundle_match"] is False
    assert report["probability_publishable"] is False


def test_nba_replay_blocks_when_stored_holdout_metrics_do_not_reproduce():
    tables = _fixture()
    tables["wow_basketball_team_event_model_artifacts"][0]["holdout_brier"] = 0.20
    report = run_nba_team_event_certification_replay(_DB(tables))

    assert report["numerical_replay_status"] == "METRICS_MISMATCH"
    assert report["status"] == "NUMERICAL_REPLAY_BLOCKED"
    assert "CANDIDATE_PARTITION_METRICS_MISMATCH" in report["blockers"]
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_team_event_replay_endpoint_exposes_nba_artifact_lane_without_promotion():
    report = run_certification_replay(_DB(_fixture()))

    assert report["status"] == "CERTIFICATION_REPLAY_COMPLETE"
    assert report["nba_team_event_replay"]["numerical_replay_status"] == "PASS"
    assert report["summary"]["nba_team_event_replay_status"] == (
        "REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE"
    )
    assert report["summary"]["nba_team_event_exact_bundle_match"] is False
    assert report["automatic_certification"] is False
    assert report["automatic_promotion"] is False
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False



def test_nba_replay_holds_when_calibration_metadata_overlaps_holdout():
    tables = _fixture()
    tables["wow_basketball_team_event_certification"][0]["certification_notes"][
        "calibration_holdout_overlap_rows"
    ] = 1
    report = run_nba_team_event_certification_replay(_DB(tables))

    assert report["numerical_replay_status"] == "PASS"
    assert report["calibrator_fit_cohort_metadata_valid"] is False
    assert report["calibrator_ready"] is False
    assert report["exact_bundle_match"] is False
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False



def test_nba_calibrator_walk_forward_fit_replays_exact_persisted_parameters(monkeypatch):
    tables = _fixture()
    fit = SimpleNamespace(
        result=SimpleNamespace(calibration_status="PLATT_TIME_SPLIT_V1"),
        metrics=SimpleNamespace(
            brier=0.25,
            log_loss=math.log(2.0),
            ece=0.0,
            calibration_bias=0.0,
        ),
        coefficients=SimpleNamespace(a=0.0, b=1.0),
        fold_train_audit={1: [0]},
    )

    monkeypatch.setattr(
        nba_replay_module,
        "_walk_forward_raw",
        lambda _rows: (
            [0.4, 0.6],
            [0, 1],
            [0, 1],
            ["2025-03-06T00:00:00+00:00", "2025-03-07T00:00:00+00:00"],
        ),
    )
    monkeypatch.setattr(nba_replay_module, "phase_b_platt", lambda *_args: fit)

    report = run_nba_team_event_certification_replay(_DB(tables))

    assert report["calibrator_fit_replay_status"] == "PASS"
    assert report["calibrator_fit_evidence_ready"] is True
    assert len(report["calibrator_fit_replay_sha256"]) == 64
    assert report["calibrator_fit_cohort_metadata_valid"] is True
    # A reproducible fit still is not a complete persisted calibrator bundle:
    # the table has no immutable checksum or persisted fit-cohort digest.
    assert report["calibrator_checksum_persisted"] is False
    assert report["calibrator_ready"] is False
    assert report["exact_bundle_match"] is False
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False



def test_nba_corpus_reconstruction_failure_is_typed_and_does_not_fallback(monkeypatch):
    def fail_reconstruction(*_args):
        raise RuntimeError("reconstruction fixture failure")

    monkeypatch.setattr(nba_replay_module, "build_pregame_features", fail_reconstruction)
    report = run_nba_team_event_certification_replay(_DB(_fixture()))

    assert report["status"] == "REPLAY_FAILED"
    assert report["replay_stage"] == "PREGAME_CORPUS_RECONSTRUCTION"
    assert report["error_type"] == "RuntimeError"
    assert report["artifact_ready"] is False
    assert report["calibrator_ready"] is False
    assert report["pregame_corpus_ready"] is False
    assert report["exact_bundle_match"] is False
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_nba_calibrator_digest_readback_uses_real_persisted_artifact_evidence():
    """A persisted verified calibrator digest is evidence, never certification."""
    tables = _fixture()
    calibrator = tables["wow_basketball_team_event_calibrators"][0]
    payload = {
        "model_version": calibrator["model_artifact_version"],
        "calibration_version": calibrator["calibrator_version"],
        "calibration_method": calibrator["calibration_method"],
        # Signed artifact uses Platt slope then intercept, while the
        # historical calibrator row uses a=intercept and b=slope.
        "platt_a": calibrator["coefficients"]["b"],
        "platt_b": calibrator["coefficients"]["a"],
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }
    calibrator["calibration_artifact_payload"] = payload
    calibrator["calibration_artifact_sha256"] = calibration_payload_sha256(payload)

    report = run_nba_team_event_certification_replay(_DB(tables))
    assert report["calibrator_checksum_persisted"] is True
    assert report["exact_bundle_match"] is False
    assert report["pregame_corpus_ready"] is False
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False

    # A declared hash is insufficient if the content changes after signing.
    calibrator["calibration_artifact_payload"] = {**payload, "platt_a": 2.0}
    report = run_nba_team_event_certification_replay(_DB(tables))
    assert report["calibrator_checksum_persisted"] is False
    assert report["probability_publishable"] is False

    # Even an internally consistent new payload hash cannot bless an artifact
    # bearing a different model lineage, changed coefficients or publication flags.
    for changed in (
        # Regression: a legacy a/b payload with keys simply copied across
        # is internally hash-consistent but describes the wrong fitted model.
        {**payload, "platt_a": calibrator["coefficients"]["a"], "platt_b": calibrator["coefficients"]["b"]},
        {**payload, "model_version": "NBA_OTHER"},
        {**payload, "calibration_version": "NBA_OTHER"},
        {**payload, "platt_b": 100.0},
        {**payload, "probability_publishable": True},
        {**payload, "can_execute": True},
    ):
        calibrator["calibration_artifact_payload"] = changed
        calibrator["calibration_artifact_sha256"] = calibration_payload_sha256(changed)
        report = run_nba_team_event_certification_replay(_DB(tables))
        assert report["calibrator_checksum_persisted"] is False
        assert report["probability_publishable"] is False
        assert report["can_execute"] is False


def test_malformed_artifact_partition_dates_fail_closed_without_shared_endpoint_crash():
    for broken_start, broken_end in (
        ("2025-03-06", "not-a-date"),
        ("2025-03-08", "2025-03-07"),
        ("bad-date", "2025-03-07"),
    ):
        tables = _fixture()
        artifact = tables["wow_basketball_team_event_model_artifacts"][0]
        artifact["artifact_payload"]["train_start_date"] = broken_start
        artifact["artifact_payload"]["train_end_date"] = broken_end
        artifact["train_start_date"] = broken_start
        artifact["train_end_date"] = broken_end
        report = run_nba_team_event_certification_replay(_DB(tables))
        assert report["status"] == "ARTIFACT_IDENTITY_INVALID"
        assert "CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE" in report["blockers"]
        assert report["probability_publishable"] is False
        assert report["rank_eligible"] is False
        assert report["can_execute"] is False


def test_replay_evidence_sha_binds_observed_calibrator_content_even_when_blocked():
    tables = _fixture()
    calibrator = tables["wow_basketball_team_event_calibrators"][0]
    calibrator["ece"] = 0.15
    first = run_nba_team_event_certification_replay(_DB(tables))
    calibrator["ece"] = 0.25
    second = run_nba_team_event_certification_replay(_DB(tables))

    assert first["calibrator_sha256_observed"] != second["calibrator_sha256_observed"]
    assert first["calibrator_fit_replay_status"] == second["calibrator_fit_replay_status"]
    assert first["calibrator_fit_replay_sha256"] == second["calibrator_fit_replay_sha256"]
    assert first["replay_evidence_sha256"] != second["replay_evidence_sha256"]
    assert first["probability_publishable"] is second["probability_publishable"] is False
    assert first["can_execute"] is second["can_execute"] is False


def test_replay_evidence_sha_binds_tampered_signed_payload_even_when_digest_invalid():
    tables = _fixture()
    calibrator = tables["wow_basketball_team_event_calibrators"][0]
    payload = {
        "model_version": calibrator["model_artifact_version"],
        "calibration_version": calibrator["calibrator_version"],
        "calibration_method": calibrator["calibration_method"],
        "platt_a": calibrator["coefficients"]["b"],
        "platt_b": calibrator["coefficients"]["a"],
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }
    calibrator["calibration_artifact_sha256"] = calibration_payload_sha256(payload)
    calibrator["calibration_artifact_payload"] = {**payload, "platt_a": 2.0}
    first = run_nba_team_event_certification_replay(_DB(tables))
    calibrator["calibration_artifact_payload"] = {**payload, "platt_a": 3.0}
    second = run_nba_team_event_certification_replay(_DB(tables))
    assert first["calibrator_checksum_persisted"] is second["calibrator_checksum_persisted"] is False
    assert first["replay_evidence_sha256"] != second["replay_evidence_sha256"]
    assert first["exact_bundle_match"] is second["exact_bundle_match"] is False
    assert first["can_execute"] is second["can_execute"] is False


def test_forward_shadow_audit_distinguishes_twelve_games_from_repeated_captures():
    tables = _fixture()
    captures = []
    for index in range(28):
        captures.append({
            "capture_id": f"capture-{index}",
            "official_event_id": f"nba-event-{index % 12}",
            "event_start_time_utc": "2026-11-22T22:00:00+00:00",
            "source_observed_at": "2026-11-22T20:00:00+00:00",
            "knowledge_cutoff": "2026-11-22T20:00:00+00:00",
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        })
    tables["wow_nba_candidate_forward_shadow"] = captures
    tables["wow_nba_candidate_forward_verified_grades"] = []
    result = run_nba_team_event_certification_replay(_DB(tables))
    audit = result["forward_shadow_audit"]
    assert audit["status"] == "FORWARD_UNGRADED"
    assert audit["shadow_capture_rows"] == 28
    assert audit["distinct_shadow_events"] == 12
    assert audit["official_verified_grade_rows"] == 0
    assert audit["capture_rows_with_ordered_timestamps"] == 28
    assert audit["official_start_attestation_verified"] is False
    assert audit["probability_publishable"] is False
    assert result["exact_bundle_match"] is False
    assert result["can_execute"] is False


def test_forward_shadow_audit_rejects_post_start_observation_and_does_not_promote_grades():
    tables = _fixture()
    tables["wow_nba_candidate_forward_shadow"] = [{
        "capture_id": "one",
        "official_event_id": "game-one",
        "event_start_time_utc": "2026-11-22T20:00:00+00:00",
        "source_observed_at": "2026-11-22T20:01:00+00:00",
        "knowledge_cutoff": "2026-11-22T20:01:00+00:00",
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }]
    tables["wow_nba_candidate_forward_verified_grades"] = [{
        "capture_id": "one",
        "official_event_id": "game-one",
        "outcome": 1,
        "created_at": "2026-11-23T00:00:00+00:00",
        "can_execute": False,
    }]
    report = run_nba_team_event_certification_replay(_DB(tables))
    audit = report["forward_shadow_audit"]
    assert audit["status"] == "FORWARD_GRADES_PRESENT_REVIEW_REQUIRED"
    assert audit["official_verified_grade_rows"] == 1
    assert audit["official_verified_grade_capture_matches"] == 1
    assert audit["capture_rows_with_ordered_timestamps"] == 0
    assert audit["independent_grading_acceptance"] is False
    assert audit["probability_publishable"] is False
    assert report["probability_publishable"] is False


def test_historical_training_tipoff_coverage_is_observed_not_inferred():
    tables = _fixture()
    training = tables["wow_nba_training_games"]
    training[0]["scheduled_start_utc"] = "2025-03-01T20:00:00+00:00"
    report = run_nba_team_event_certification_replay(_DB(tables))
    corpus = report["pregame_corpus"]
    assert corpus["event_start_timestamp_rows"] == 1
    assert corpus["event_start_timestamp_missing_rows"] == len(training) - 1
    assert corpus["event_start_timestamp_persisted"] is False
    assert corpus["event_start_independently_attested"] is False
    assert corpus["official_settlement_attestation_persisted"] is False
    assert corpus["pregame_corpus_ready"] is False
    assert report["can_execute"] is False
    assert report["replay_scope"] == "REGISTERED_INCUMBENT"


def _make_tipoff_receipt(row, *, receipt_id=None, producer=None, retrieved_at=None, mutate_payload=None):
    from v17.nba_team_event_certification_replay import (
        TRUSTED_EVENT_START_PRODUCERS,
        _canonical_payload_sha256,
        _event_start_identity_payload,
    )

    payload = _event_start_identity_payload(row)
    if mutate_payload:
        payload = mutate_payload(dict(payload))
    day = str(row.get("game_date") or "2025-03-01")[:10]
    return {
        "receipt_id": receipt_id or f"tip-{row['game_id']}",
        "kind": "EVENT_START",
        "game_id": row["game_id"],
        "producer": producer or next(iter(TRUSTED_EVENT_START_PRODUCERS)),
        "retrieved_at": retrieved_at or f"{day}T19:00:00+00:00",
        "attested_at": retrieved_at or f"{day}T19:00:00+00:00",
        "payload": payload,
        "payload_sha256": _canonical_payload_sha256(payload),
    }


def _make_settlement_receipt(row, *, receipt_id=None, producer=None, attested_at=None, mutate_payload=None):
    from v17.nba_team_event_certification_replay import (
        TRUSTED_SETTLEMENT_PRODUCERS,
        _canonical_payload_sha256,
        _settlement_identity_payload,
    )

    payload = _settlement_identity_payload(row)
    if mutate_payload:
        payload = mutate_payload(dict(payload))
    day = str(row.get("game_date") or "2025-03-01")[:10]
    return {
        "receipt_id": receipt_id or f"settle-{row['game_id']}",
        "kind": "OFFICIAL_SETTLEMENT",
        "game_id": row["game_id"],
        "producer": producer or next(iter(TRUSTED_SETTLEMENT_PRODUCERS)),
        "retrieved_at": attested_at or f"{day}T23:00:00+00:00",
        "attested_at": attested_at or f"{day}T23:00:00+00:00",
        "payload": payload,
        "payload_sha256": _canonical_payload_sha256(payload),
    }


def test_attestation_inventory_types_absent_read_error_and_empty():
    from v17.nba_team_event_certification_replay import (
        ATTESTATION_INVENTORY_ABSENT,
        ATTESTATION_INVENTORY_EMPTY,
        ATTESTATION_INVENTORY_READ_ERROR,
        ATTESTATION_RECEIPT_TABLE,
        SOURCE_CAPTURE_ATTESTATION_TABLE,
        _read_attestation_inventory,
    )

    class _AbsentDB:
        def table(self, name):
            class _Q:
                def select(self, *_a, **_k):
                    return self

                def eq(self, *_a, **_k):
                    return self

                def order(self, *_a, **_k):
                    return self

                def range(self, *_a, **_k):
                    return self

                def execute(self):
                    raise RuntimeError(f'relation "{name}" does not exist')

            return _Q()

    dedicated, capture, status = _read_attestation_inventory(_AbsentDB())
    assert dedicated == []
    assert capture == []
    assert status["dedicated_attestation_inventory_status"] == ATTESTATION_INVENTORY_ABSENT
    assert status["source_capture_attestation_inventory_status"] == (
        "SOURCE_CAPTURE_ATTESTATION_TABLE_ABSENT"
    )

    class _ReadErrorDB:
        def table(self, name):
            class _Q:
                def select(self, *_a, **_k):
                    return self

                def eq(self, *_a, **_k):
                    return self

                def order(self, *_a, **_k):
                    return self

                def range(self, *_a, **_k):
                    return self

                def execute(self):
                    raise RuntimeError(f"timeout reading {name}")

            return _Q()

    _, _, status = _read_attestation_inventory(_ReadErrorDB())
    assert status["dedicated_attestation_inventory_status"] == ATTESTATION_INVENTORY_READ_ERROR
    assert status["source_capture_attestation_inventory_status"] == (
        "SOURCE_CAPTURE_ATTESTATION_READ_ERROR"
    )

    empty = _DB(
        {
            ATTESTATION_RECEIPT_TABLE: [],
            SOURCE_CAPTURE_ATTESTATION_TABLE: [],
        }
    )
    _, _, status = _read_attestation_inventory(empty)
    assert status["dedicated_attestation_inventory_status"] == ATTESTATION_INVENTORY_EMPTY
    assert status["source_capture_attestation_inventory_status"] == (
        "SOURCE_CAPTURE_ATTESTATIONS_EMPTY_OR_UNMATCHED"
    )


def test_source_capture_attestation_adapts_only_when_tip_matches_training_row():
    from v17.nba_team_event_certification_replay import (
        TRUSTED_EVENT_START_PRODUCERS,
        _adapt_source_capture_receipt_to_row,
        _event_start_independently_attested,
    )

    row = {
        "game_id": "espn-401584903",
        "scheduled_start_utc": "2025-03-01T20:00:00+00:00",
        "home_team_id": "A",
        "away_team_id": "B",
        "settled": True,
        "home_score": 100,
        "away_score": 90,
        "home_win": True,
    }
    capture = {
        "receipt_id": "att-1",
        "kind": "EVENT_START",
        "game_id": "espn-401584903",
        "producer": next(iter(TRUSTED_EVENT_START_PRODUCERS - {"SPORTSDATAVERSE_ESPN_EVENT_START_V1"}) or TRUSTED_EVENT_START_PRODUCERS),
        "retrieved_at": "2025-03-01T19:00:00+00:00",
        "attested_at": "2025-03-01T19:00:00+00:00",
        "event_start_time_utc": "2025-03-01T20:00:00+00:00",
        "source_raw_sha256": "a" * 64,
    }
    # Prefer the server-clock producer explicitly.
    capture["producer"] = "SUPABASE_SERVER_CLOCK_RECEIPT_V1"
    adapted = _adapt_source_capture_receipt_to_row(row, capture)
    assert adapted is not None
    assert _event_start_independently_attested(row, adapted) is True
    mismatch = dict(row, scheduled_start_utc="2025-03-01T21:00:00+00:00")
    assert _adapt_source_capture_receipt_to_row(mismatch, capture) is None


def test_calibrator_binding_digest_accepts_persisted_artifact_sha_not_only_row_digest():
    """TestDriver major: row digest must not mask calibration_artifact_sha256."""
    from v17.nba_team_event_certification_replay import _calibrator_binding_digests_match

    row_digest = "a" * 64
    artifact_sha = "b" * 64
    assert _calibrator_binding_digests_match(
        artifact_sha, row_digest=row_digest, artifact_sha256=artifact_sha
    ) is True
    assert _calibrator_binding_digests_match(
        row_digest, row_digest=row_digest, artifact_sha256=artifact_sha
    ) is True
    assert _calibrator_binding_digests_match(
        "c" * 64, row_digest=row_digest, artifact_sha256=artifact_sha
    ) is False
    # Boolean-or masking would have rejected binders that supply artifact SHA.
    assert _calibrator_binding_digests_match(
        artifact_sha, row_digest=row_digest, artifact_sha256=""
    ) is False


def test_attestation_flags_require_verified_persisted_evidence_not_hardcoded_true():
    """MTCE-CERT-REPLAY-001: self-asserted row metadata never attests."""
    from v17.nba_team_event_certification_replay import (
        _event_start_independently_attested,
        _official_settlement_attested,
    )

    bare_tipoff = {
        "game_id": "g1",
        "game_date": "2025-03-01",
        "scheduled_start_utc": "2025-03-01T20:00:00+00:00",
        "home_team_id": "A",
        "away_team_id": "B",
        "settled": True,
        "home_score": 100,
        "away_score": 90,
        "home_win": True,
        # Self-asserted columns must not satisfy independent attestation.
        "event_start_attestation_source": "official-nba-tipoff",
        "event_start_attestation_retrieved_at": "2025-03-01T19:00:00+00:00",
        "event_start_attestation_sha256": "a" * 64,
        "settlement_receipt_id": "nba-final-1",
        "settlement_source": "official-nba-boxscore",
        "official_settlement_at": "2025-03-01T22:30:00+00:00",
        "settlement_payload_sha256": "b" * 64,
    }
    assert _event_start_independently_attested(bare_tipoff) is False
    assert _official_settlement_attested(bare_tipoff) is False

    tip_receipt = _make_tipoff_receipt(bare_tipoff)
    assert _event_start_independently_attested(bare_tipoff, tip_receipt) is True
    post_tip = _make_tipoff_receipt(
        bare_tipoff, retrieved_at="2025-03-01T21:00:00+00:00"
    )
    assert _event_start_independently_attested(bare_tipoff, post_tip) is False

    settlement = _make_settlement_receipt(bare_tipoff)
    assert _official_settlement_attested(bare_tipoff, settlement) is True
    assert _official_settlement_attested(bare_tipoff, None) is False


def test_attestation_rejects_arbitrary_hash_untrusted_producer_tipoff_and_ties():
    from v17.nba_team_event_certification_replay import (
        _event_start_independently_attested,
        _official_settlement_attested,
    )

    row = {
        "game_id": "g1",
        "game_date": "2025-03-01",
        "scheduled_start_utc": "2025-03-01T20:00:00+00:00",
        "home_team_id": "A",
        "away_team_id": "B",
        "settled": True,
        "home_score": 100,
        "away_score": 90,
        "home_win": True,
    }
    forged = _make_tipoff_receipt(row)
    forged["payload_sha256"] = "a" * 64
    assert _event_start_independently_attested(row, forged) is False

    untrusted = _make_tipoff_receipt(row, producer="INVENTED_SOURCE")
    assert _event_start_independently_attested(row, untrusted) is False

    at_tipoff = _make_settlement_receipt(
        row, attested_at="2025-03-01T20:00:00+00:00"
    )
    assert _official_settlement_attested(row, at_tipoff) is False

    tie = dict(row, home_score=100, away_score=100, home_win=False)
    tie["scheduled_start_utc"] = row["scheduled_start_utc"]
    tie_receipt = _make_settlement_receipt(tie)
    assert _official_settlement_attested(tie, tie_receipt) is False

    conflict = dict(row, home_win=False)
    conflict_receipt = _make_settlement_receipt(conflict)
    assert _official_settlement_attested(conflict, conflict_receipt) is False


def test_corpus_attestation_passes_only_with_independent_verified_receipts():
    tables = _fixture()
    training = tables["wow_nba_training_games"]
    receipts = []
    for row in training:
        day = str(row["game_date"])[:10]
        tip = f"{day}T20:00:00+00:00"
        row.update({"scheduled_start_utc": tip, "settled": True})
        receipts.append(_make_tipoff_receipt(row))
        receipts.append(_make_settlement_receipt(row))
    tables["wow_nba_training_attestation_receipts"] = receipts
    report = run_nba_team_event_certification_replay(_DB(tables))
    corpus = report["pregame_corpus"]
    assert corpus["event_start_timestamp_persisted"] is True
    assert corpus["event_start_independently_attested"] is True
    assert corpus["official_settlement_attestation_persisted"] is True
    assert report["can_execute"] is False


def test_corpus_attestation_holds_on_duplicate_or_mismatched_receipts():
    tables = _fixture()
    training = tables["wow_nba_training_games"]
    receipts = []
    for row in training:
        day = str(row["game_date"])[:10]
        row.update({"scheduled_start_utc": f"{day}T20:00:00+00:00", "settled": True})
        receipts.append(_make_tipoff_receipt(row, receipt_id="reused-tip"))
        receipts.append(_make_settlement_receipt(row))
    tables["wow_nba_training_attestation_receipts"] = receipts
    report = run_nba_team_event_certification_replay(_DB(tables))
    corpus = report["pregame_corpus"]
    assert corpus["event_start_independently_attested"] is False
    assert report["can_execute"] is False


def test_historical_tipoff_timestamp_changes_are_bound_to_replay_evidence_sha():
    tables = _fixture()
    training = tables["wow_nba_training_games"]
    training[0]["scheduled_start_utc"] = "2025-03-01T20:00:00+00:00"
    first = run_nba_team_event_certification_replay(_DB(tables))
    training[0]["scheduled_start_utc"] = "2025-03-01T21:00:00+00:00"
    second = run_nba_team_event_certification_replay(_DB(tables))
    assert first["pregame_corpus"]["event_start_timestamp_rows"] == 1
    assert second["pregame_corpus"]["event_start_timestamp_rows"] == 1
    assert first["pregame_corpus"]["observed_corpus_manifest_sha256"] != second["pregame_corpus"]["observed_corpus_manifest_sha256"]
    assert first["replay_evidence_sha256"] != second["replay_evidence_sha256"]
    assert first["probability_publishable"] is second["probability_publishable"] is False


def test_signed_calibrator_with_non_mapping_coefficients_fails_closed():
    tables = _fixture()
    calibrator = tables["wow_basketball_team_event_calibrators"][0]
    payload = {
        "model_version": calibrator["model_artifact_version"],
        "calibration_version": calibrator["calibrator_version"],
        "calibration_method": calibrator["calibration_method"],
        "platt_a": 1.0, "platt_b": 0.0,
        "probability_publishable": False,
        "rank_eligible": False, "can_execute": False,
    }
    calibrator["calibration_artifact_payload"] = payload
    calibrator["calibration_artifact_sha256"] = calibration_payload_sha256(payload)
    calibrator["coefficients"] = ["not-a-mapping"]
    report = run_nba_team_event_certification_replay(_DB(tables))
    assert report["status"] != "READ_FAILED"
    assert report["calibrator_checksum_persisted"] is False
    assert report["calibrator_model_artifact_version_match"] is False
    assert "CALIBRATOR_NOT_READY" in report["blockers"]
    assert report["probability_publishable"] is False
    assert report["rank_eligible"] is False
    assert report["can_execute"] is False


def test_newer_settled_games_do_not_expand_original_holdout(monkeypatch):
    from dataclasses import replace

    original = nba_replay_module._corpus_replay

    def additional_later_feature(*args, **kwargs):
        rows, summary, valid = original(*args, **kwargs)
        future = replace(
            rows[-1], game_id="post-original-holdout",
            game_date=date(2025, 3, 12),
        )
        return rows + [future], summary, valid

    monkeypatch.setattr(nba_replay_module, "_corpus_replay", additional_later_feature)
    report = run_nba_team_event_certification_replay(_DB(_fixture()))
    assert report["numerical_replay_status"] == "PASS"
    assert report["post_original_holdout_feature_rows"] == 1
    assert report["exact_bundle_match"] is False
    assert report["automatic_certification"] is False
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_missing_original_holdout_end_date_blocks_numerical_replay():
    tables = _fixture()
    notes = tables["wow_basketball_team_event_certification"][0]["certification_notes"]
    notes["untouched_holdout_evidence"].pop("holdout_end_date")
    report = run_nba_team_event_certification_replay(_DB(tables))
    assert report["numerical_replay_status"] != "PASS"
    assert "CANDIDATE_PARTITION_METRICS_MISMATCH" in report["blockers"]
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_forward_shadow_and_grades_use_unique_capture_pagination_key(monkeypatch):
    calls = []

    def read_rows(_db, table, _fields, **kwargs):
        calls.append((table, kwargs.get("order_by")))
        return []

    monkeypatch.setattr(nba_replay_module, "_read_all", read_rows)
    audit = nba_replay_module._forward_shadow_audit(_DB(_fixture()))
    assert calls == [
        ("wow_nba_candidate_forward_shadow", ("official_event_id", "capture_id")),
        ("wow_nba_candidate_forward_verified_grades", ("official_event_id", "capture_id")),
    ]
    assert audit["shadow_capture_rows"] == 0
    assert audit["official_verified_grade_rows"] == 0
    assert audit["probability_publishable"] is False
    assert audit["can_execute"] is False

def test_forward_shadow_read_orders_by_event_then_capture_and_holds_duplicate_capture_ids():
    """A repeated capture id means the paged read repeated a row: hold, never count."""
    tables = _fixture()
    # The hold returns before any other column is read, so identity is enough.
    duplicate = {"capture_id": "capture-dup", "official_event_id": "game-one"}
    tables["wow_nba_candidate_forward_shadow"] = [dict(duplicate), dict(duplicate)]
    tables["wow_nba_candidate_forward_verified_grades"] = []
    db = _DB(tables)

    audit = run_nba_team_event_certification_replay(db)["forward_shadow_audit"]

    assert audit["status"] == "FORWARD_AUDIT_PAGINATION_HOLD"
    assert audit["error_type"] == "NBA_REPLAY_FORWARD_PAGINATION_DUPLICATE_CAPTURE_IDS"
    assert audit["official_verified_grades_available"] is False
    assert audit["certification_authority"] is False
    assert audit["can_execute"] is False

    # capture_id is the only unique key; official_event_id alone is not a stable
    # page cursor, so both are ordered, in this sequence, in one read.
    shadow_orders = [
        query.orderings for name, query in db.queries
        if name == nba_replay_module.FORWARD_SHADOW_TABLE
    ]
    assert shadow_orders == [["official_event_id", "capture_id"]]
    grade_orders = [
        query.orderings for name, query in db.queries
        if name == nba_replay_module.FORWARD_VERIFIED_GRADE_TABLE
    ]
    assert grade_orders == [["official_event_id", "capture_id"]]


def test_shared_endpoint_survives_an_uncaught_nba_replay_failure(monkeypatch):
    """An unexpected NBA failure becomes a typed block, never a D1 outage."""
    import v17.team_event_certification_replay as integration

    def explode(_db):
        raise RuntimeError("unexpected nba replay failure")

    monkeypatch.setattr(integration, "run_nba_team_event_certification_replay", explode)
    report = run_certification_replay(_DB(_fixture()))

    assert report["status"] == "CERTIFICATION_REPLAY_COMPLETE"
    assert report["sports"]
    nba_block = report["nba_team_event_replay"]
    assert nba_block["status"] == "REPLAY_UNCAUGHT_FAILURE"
    assert nba_block["error_type"] == "RuntimeError"
    assert nba_block["blockers"] == ["NBA_REPLAY_UNCAUGHT_FAILURE"]
    assert report["summary"]["nba_team_event_replay_status"] == "REPLAY_UNCAUGHT_FAILURE"
    assert report["summary"]["nba_team_event_exact_bundle_match"] is False
    assert nba_block["artifact_ready"] is False
    assert nba_block["calibrator_ready"] is False
    assert nba_block["pregame_corpus_ready"] is False
    assert nba_block["exact_bundle_match"] is False
    assert nba_block["probability_publishable"] is False
    assert nba_block["rank_eligible"] is False
    assert nba_block["can_execute"] is False
    assert report["automatic_certification"] is False
    assert report["automatic_promotion"] is False
    assert report["can_execute"] is False


def test_immutable_certification_lookup_binds_exact_model_and_artifact():
    """A prior NBA certificate cannot masquerade as the current candidate."""
    tables = _fixture()
    artifact = tables["wow_basketball_team_event_model_artifacts"][0]
    version, checksum = artifact["model_artifact_version"], artifact["artifact_checksum"]
    certificates = [
        {"certification_id": "other-version", "model_version": "NBA_OLDER",
         "artifact_sha256": checksum, "sport": "NBA", "certified_at": "2026-01-01T00:00:00Z"},
        {"certification_id": "other-artifact", "model_version": version,
         "artifact_sha256": "f" * 64, "sport": "NBA", "certified_at": "2026-01-02T00:00:00Z"},
    ]
    tables["wow_team_event_specialist_certifications"] = certificates
    db = _DB(tables)
    report = run_nba_team_event_certification_replay(db)
    assert report["immutable_certification_record_present"] is False
    query = [q for name, q in db.queries
             if name == "wow_team_event_specialist_certifications"][0]
    assert ("model_version", version) in query.filters
    assert ("artifact_sha256", checksum) in query.filters
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False

    certificates.append({
        "certification_id": "exact-candidate", "model_version": version,
        "artifact_sha256": checksum, "sport": "NBA",
        "certified_at": "2026-01-03T00:00:00Z",
    })
    report = run_nba_team_event_certification_replay(_DB(tables))
    assert report["immutable_certification_record_present"] is True
    assert report["probability_publishable"] is False
    assert report["automatic_certification"] is False


def test_nonfinite_nba_candidate_remains_json_serializable_and_unpublished():
    """A corrupt numeric artifact must not cause a D1 replay API JSON 500."""
    tables = _fixture()
    artifact = tables["wow_basketball_team_event_model_artifacts"][0]
    artifact["artifact_payload"]["intercept"] = "NaN"
    report = run_nba_team_event_certification_replay(_DB(tables))
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False
    assert report.get("numerical_replay_status") != "PASS"
    # This fails if NaN/Infinity escapes through any partial replay metric.
    json.dumps(report, allow_nan=False)


def test_manifest_zero_and_false_values_are_distinct_from_missing_fields():
    """Corpus identities must never collapse zero score/count into NULL."""
    assert nba_replay_module._manifest_token({"home_score": 0}, "home_score") == "0"
    assert nba_replay_module._manifest_token({"away_score": 0}, "away_score") == "0"
    assert nba_replay_module._manifest_token({"season": 0}, "season") == "0"
    assert nba_replay_module._manifest_token({"home_games_prior": 0}, "home_games_prior") == "0"
    assert nba_replay_module._manifest_token({"home_win": False}, "home_win") == "False"
    assert nba_replay_module._manifest_token({"home_score": None}, "home_score") == ""
    assert nba_replay_module._manifest_token({}, "home_score") == ""


def test_holdout_boundary_drift_blocks_numerical_replay():
    tables = _fixture()
    evidence = tables["wow_basketball_team_event_certification"][0][
        "certification_notes"
    ]["untouched_holdout_evidence"]
    evidence["holdout_end_date"] = "2025-03-09"
    report = run_nba_team_event_certification_replay(_DB(tables))
    assert report["numerical_replay_status"] != "PASS"
    assert report["exact_bundle_match"] is False
    assert "CANDIDATE_PARTITION_METRICS_MISMATCH" in report["blockers"]
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_nba_numerical_replay_uses_registered_pair_not_newer_challenger():
    tables = _fixture()
    artifacts = tables["wow_basketball_team_event_model_artifacts"]
    calibrators = tables["wow_basketball_team_event_calibrators"]
    registered = artifacts[0]["model_artifact_version"]
    registered_calibrator = calibrators[0]["calibrator_version"]
    artifacts.append({
        **artifacts[0],
        "model_artifact_version": "UNREGISTERED_CHALLENGER",
        "created_at": "2026-12-03T13:33:21+00:00",
    })
    calibrators.append({
        **calibrators[0],
        "calibrator_version": "UNREGISTERED_CALIBRATOR",
        "created_at": "2026-12-03T13:33:21+00:00",
    })
    report = run_nba_team_event_certification_replay(_DB(tables))
    assert report["model_artifact_version"] == registered
    assert report["calibrator_version"] == registered_calibrator
    assert report["certification_binding_valid"] is True
    assert report["numerical_replay_status"] == "PASS"
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_nba_numerical_replay_does_not_substitute_for_missing_registered_artifact():
    tables = _fixture()
    artifacts = tables["wow_basketball_team_event_model_artifacts"]
    artifacts[0] = {**artifacts[0], "model_artifact_version": "UNREGISTERED_CHALLENGER"}
    report = run_nba_team_event_certification_replay(_DB(tables))
    assert report["status"] == "CANDIDATE_ARTIFACT_MISSING"
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_nba_numerical_replay_does_not_substitute_for_missing_registered_calibrator():
    tables = _fixture()
    calibrators = tables["wow_basketball_team_event_calibrators"]
    calibrators[0] = {**calibrators[0], "calibrator_version": "UNREGISTERED_CALIBRATOR"}
    report = run_nba_team_event_certification_replay(_DB(tables))
    assert report["status"] == "CALIBRATOR_MISSING"
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_nba_replay_archive_rows_do_not_set_raw_source_flags():
    """#3230 archive rows stay diagnostic; only raw-byte evidence sets flags."""
    tables = _fixture()
    archives = []
    for index, row in enumerate(tables["wow_nba_training_games"]):
        preimage = "source:" + row["game_id"]
        archives.append({
            "archive_id": f"archive-{index}",
            "archived_at": "2026-12-17T00:00:00+00:00",
            "game_id": row["game_id"],
            "sport": "NBA",
            "source_provider": row["source_provider"],
            "source_endpoint": row["source_endpoint"],
            "source_retrieved_at": row["source_retrieved_at"],
            "source_payload_sha256": row["source_payload_sha256"],
            "payload_preimage_utf8": preimage,
            "payload_preimage_bytes": len(preimage.encode("utf-8")),
            "hash_scope": "SPORTSDATAVERSE_CSV_ROW_CANONICAL_JSON_V1",
            "can_execute": False,
        })
    tables["wow_nba_team_event_source_payload_archives"] = archives

    report = run_nba_team_event_certification_replay(_DB(tables))
    corpus = report["pregame_corpus"]
    assert corpus["source_payload_raw_bytes_persisted"] is False
    assert corpus["source_payload_hash_independently_recomputable"] is False
    assert corpus["source_payload_archive_rows_matched"] == len(archives)
    # Tipoff/settlement attestations remain absent → provenance still held.
    assert "SOURCE_PROVENANCE_NOT_CERTIFIED" in report["blockers"]
    assert report["pregame_corpus_ready"] is False
    assert report["exact_bundle_match"] is False
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_nba_replay_keeps_source_flags_false_when_archive_table_absent():
    report = run_nba_team_event_certification_replay(_DB(_fixture()))
    corpus = report["pregame_corpus"]
    assert corpus["source_payload_raw_bytes_persisted"] is False
    assert corpus["source_payload_hash_independently_recomputable"] is False
    assert corpus["source_payload_archive_inventory_status"] in {
        "SOURCE_PAYLOAD_ARCHIVE_TABLE_ABSENT",
        "SOURCE_PAYLOAD_ARCHIVES_EMPTY",
    }


def _raw_replay_context():
    """Build replay tables and seed raw evidence through the storage writer."""
    observed_at = "2026-11-10T12:00:00+00:00"
    tables = _fixture()
    artifact_row = tables["wow_basketball_team_event_model_artifacts"][0]
    artifact_row["train_start_date"] = "2026-11-06"
    artifact_row["train_end_date"] = "2026-11-07"
    artifact_payload = artifact_row["artifact_payload"]
    artifact_payload["train_start_date"] = "2026-11-06"
    artifact_payload["train_end_date"] = "2026-11-07"
    certification_notes = tables[
        "wow_basketball_team_event_certification"
    ][0]["certification_notes"]
    certification_notes["calibration_training_cutoff"] = "2026-11-07"
    holdout_evidence = certification_notes["untouched_holdout_evidence"]
    holdout_evidence["holdout_start_date"] = "2026-11-08"
    holdout_evidence["holdout_end_date"] = "2026-11-08"
    raw_rows = []
    for fixture_row in tables["wow_nba_training_games"]:
        game_date = fixture_row["game_date"].replace("2025-03-", "2026-11-")
        raw_rows.append({
            "game_id": fixture_row["game_id"],
            "game_date": game_date,
            "game_date_time": game_date + "T19:00:00-05:00",
            "home_id": fixture_row["home_team_id"],
            "away_id": fixture_row["away_team_id"],
            "home_score": str(fixture_row["home_score"]),
            "away_score": str(fixture_row["away_score"]),
            "status_type_completed": "True",
            "status_type_name": "STATUS_FINAL",
            "status_type_description": "Final",
            "status_type_state": "post",
            "season": "2027",
            "season_type": "2",
            "type_abbreviation": "STD",
        })
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(raw_rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(raw_rows)
    raw_bytes = buffer.getvalue().encode("utf-8")

    raw_rows_by_game = {}
    normalized = []
    for game_id, grouped in raw_extractor.index_raw_rows_by_game_id(raw_bytes).items():
        admitted = raw_extractor.admit_schedule_rows(
            grouped, sport="NBA", season=2027, observed_at=observed_at
        )
        assert len(admitted) == 1
        raw_row, normalized_row = admitted[0]
        raw_rows_by_game[game_id] = raw_row
        normalized.append(normalized_row)
    assert len(normalized) == len(raw_rows)

    training_games = [
        TrainingGame(
            game_id=row["game_id"],
            sport="NBA",
            season=row["season"],
            game_date=date.fromisoformat(row["game_date"]),
            home_team_id=row["home_team_id"],
            away_team_id=row["away_team_id"],
            home_score=row["home_score"],
            away_score=row["away_score"],
        )
        for row in normalized
    ]
    raw_features = []
    for generated_row in build_pregame_features(training_games, "NBA"):
        values = {
            name: float(value)
            for name, value in zip(FEATURE_NAMES, generated_row.values)
        }
        payload = {
            "sport": "NBA",
            "game_id": generated_row.game_id,
            "game_date": generated_row.game_date.isoformat(),
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "home_games_prior": generated_row.home_games_prior,
            "away_games_prior": generated_row.away_games_prior,
            "features": values,
        }
        raw_features.append({
            "game_id": generated_row.game_id,
            "as_of": datetime.combine(
                generated_row.game_date, time.min, tzinfo=timezone.utc
            ).isoformat(),
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "home_games_prior": generated_row.home_games_prior,
            "away_games_prior": generated_row.away_games_prior,
            "feature_payload": payload,
            "feature_payload_sha256": _sha(payload),
        })
    assert len(raw_features) == 3
    tables["wow_nba_pregame_feature_rows"] = raw_features

    archives = []
    for index, row in enumerate(normalized):
        with_preimage = attach_preimage_to_normalized_row(
            row, raw_rows_by_game[row["game_id"]]
        )
        archive = build_archive_insert_row(with_preimage)
        archive["archive_id"] = f"raw-e2e-archive-{index}"
        archive["archived_at"] = "2026-12-17T00:00:00+00:00"
        archives.append(archive)

    raw_sha = hashlib.sha256(raw_bytes).hexdigest()
    source_url = raw_canonical_source_url(2027)
    raw_key = raw_object_key(2027, raw_sha)

    raw_objects = {}
    bucket_calls = []

    class _Bucket:
        def upload(self, *, path, file, file_options):
            assert file_options == {
                "content-type": "text/csv",
                "upsert": "false",
            }
            raw_objects[path] = bytes(file)
            return {"Key": path}

        def download(self, path):
            return raw_objects[path]

    def _bucket(bucket):
        bucket_calls.append(bucket)
        return _Bucket()

    # Match hydration order: store raw bytes and bindings before the training
    # rows exist, then add the normalized rows to the replay corpus.
    tables["wow_nba_training_games"] = []
    tables[RAW_SNAPSHOT_TABLE] = []
    tables[RAW_BINDING_TABLE] = []
    db = _DB(tables)
    db.storage = SimpleNamespace(from_=_bucket)
    stored = preserve_new_nba_source_rows(
        db,
        season=2027,
        source_url=source_url,
        raw_bytes=raw_bytes,
        observed_at=observed_at,
        candidates=normalized,
    )
    assert stored["stored"] is True
    assert stored["binding_game_ids"] == sorted(
        row["game_id"] for row in normalized
    )
    snapshots = tables[RAW_SNAPSHOT_TABLE]
    bindings = tables[RAW_BINDING_TABLE]
    assert len(snapshots) == 1
    assert len(bindings) == len(normalized)
    tables["wow_nba_training_games"] = normalized

    return SimpleNamespace(
        tables=tables,
        db=db,
        raw_bytes=raw_bytes,
        raw_objects=raw_objects,
        raw_key=raw_key,
        archives=archives,
        snapshots=snapshots,
        bindings=bindings,
        normalized=normalized,
        bucket_calls=bucket_calls,
    )


def test_nba_replay_end_to_end_raw_store_sets_flags_and_archives_alone_do_not(monkeypatch):
    """Stored raw bytes flow through the real replay; archive rows stay diagnostic."""
    monkeypatch.delenv("WOW_NBA_RAW_SOURCE_STORAGE_ENABLED", raising=False)
    ctx = _raw_replay_context()
    tables = ctx.tables
    raw_objects = ctx.raw_objects
    normalized = ctx.normalized

    tables["wow_nba_team_event_source_payload_archives"] = ctx.archives
    tables[RAW_SNAPSHOT_TABLE] = []
    tables[RAW_BINDING_TABLE] = []
    archive_only = run_nba_team_event_certification_replay(ctx.db)
    archive_corpus = archive_only["pregame_corpus"]
    assert archive_corpus["source_payload_archive_rows_matched"] == len(normalized)
    assert archive_corpus["source_payload_raw_bytes_persisted"] is False
    assert archive_corpus["source_payload_hash_independently_recomputable"] is False
    assert archive_corpus["raw_source_scope_min_season"] == (
        nba_replay_module.RAW_SOURCE_REPLAY_CUTOVER_SEASON
    )
    assert archive_corpus["raw_source_out_of_scope_game_rows"] == 0
    assert archive_corpus["raw_source_full_corpus_game_rows"] == len(normalized)
    assert archive_corpus["raw_source_evaluated_game_rows"] == len(normalized)
    assert archive_corpus["raw_source_excluded_game_rows"] == 0
    assert archive_corpus["raw_source_cohort_reconciliation_valid"] is True
    assert archive_corpus["raw_source_proof_kind"] == (
        nba_replay_module.RAW_SOURCE_PROOF_NONE
    )
    assert archive_corpus["raw_source_prospective_cohort_proven"] is False
    assert archive_corpus["raw_source_historical_corpus_proven"] is False
    assert archive_only["raw_source_proof_kind"] == (
        nba_replay_module.RAW_SOURCE_PROOF_NONE
    )
    assert archive_only["pregame_corpus_ready"] is False
    assert "SOURCE_PROVENANCE_NOT_CERTIFIED" in archive_only["blockers"]

    tables["wow_nba_team_event_source_payload_archives"] = []
    tables[RAW_SNAPSHOT_TABLE] = ctx.snapshots
    tables[RAW_BINDING_TABLE] = ctx.bindings
    raw_only = run_nba_team_event_certification_replay(ctx.db)
    raw_corpus = raw_only["pregame_corpus"]
    assert raw_corpus["source_payload_raw_bytes_persisted"] is True
    assert raw_corpus["source_payload_hash_independently_recomputable"] is True
    assert raw_corpus["raw_source_evaluated_game_rows"] == len(normalized)
    assert raw_corpus["raw_source_raw_object_verified_rows"] == len(normalized)
    assert raw_corpus["raw_source_digest_recomputed_rows"] == len(normalized)
    assert raw_corpus["raw_source_blocked_game_rows"] == 0
    assert raw_corpus["raw_source_blockers"] == []
    assert raw_corpus["raw_source_scope_min_season"] == 2027
    assert raw_corpus["raw_source_out_of_scope_game_rows"] == 0
    assert raw_corpus["raw_source_full_corpus_game_rows"] == len(normalized)
    assert raw_corpus["raw_source_excluded_game_rows"] == 0
    assert raw_corpus["raw_source_evaluated_game_rows"] == len(normalized)
    assert raw_corpus["raw_source_cohort_reconciliation_valid"] is True
    assert raw_corpus["raw_source_proof_kind"] == (
        nba_replay_module.RAW_SOURCE_PROOF_HISTORICAL
    )
    assert raw_corpus["raw_source_prospective_cohort_proven"] is True
    assert raw_corpus["raw_source_historical_corpus_proven"] is True
    assert raw_only["raw_source_proof_kind"] == (
        nba_replay_module.RAW_SOURCE_PROOF_HISTORICAL
    )
    assert raw_only["raw_source_prospective_cohort_proven"] is True
    assert raw_only["raw_source_historical_corpus_proven"] is True
    assert raw_only["raw_source_cohort_reconciliation_valid"] is True
    assert raw_only["raw_source_scope_min_season"] == 2027
    assert raw_only["raw_source_full_corpus_game_rows"] == len(normalized)
    assert raw_only["raw_source_evaluated_game_rows"] == len(normalized)
    assert raw_only["raw_source_excluded_game_rows"] == 0
    assert len(raw_only["raw_source_release_evidence_sha256"]) == 64
    assert (
        raw_only["raw_source_release_evidence_sha256"]
        == raw_corpus["raw_source_release_evidence_sha256"]
    )
    release_evidence = raw_only["raw_source_release_evidence"]
    assert release_evidence["schema_version"] == (
        nba_replay_module.RAW_SOURCE_RELEASE_EVIDENCE_SCHEMA_VERSION
    )
    assert release_evidence["cutover_season"] == 2027
    assert release_evidence["scope_policy"] == (
        nba_replay_module.RAW_SOURCE_REPLAY_SCOPE_POLICY
    )
    assert release_evidence["full_corpus_game_rows"] == len(normalized)
    assert release_evidence["evaluated_game_rows"] == len(normalized)
    assert release_evidence["excluded_game_rows"] == 0
    assert release_evidence["cohort_reconciliation_valid"] is True
    assert release_evidence["proof_kind"] == (
        nba_replay_module.RAW_SOURCE_PROOF_HISTORICAL
    )
    assert release_evidence["prospective_cohort_proven"] is True
    assert release_evidence["historical_corpus_proven"] is True
    assert release_evidence["artifact_checksum"] == (
        ctx.tables["wow_basketball_team_event_model_artifacts"][0][
            "artifact_checksum"
        ]
    )
    assert release_evidence["observed_corpus_manifest_sha256"] == (
        raw_corpus["observed_corpus_manifest_sha256"]
    )
    assert raw_corpus["source_payload_archive_rows_matched"] == 0
    assert raw_corpus["raw_source_snapshot_inventory_status"] == (
        nba_replay_module.RAW_SOURCE_SNAPSHOT_INVENTORY_READY
    )
    assert raw_corpus["raw_source_binding_inventory_status"] == (
        nba_replay_module.RAW_SOURCE_BINDING_INVENTORY_READY
    )
    assert ctx.bucket_calls and all(
        bucket == RAW_BUCKET for bucket in ctx.bucket_calls
    )
    # Both source flags true do not clear #3200's guard without attestations.
    assert raw_only["pregame_corpus_ready"] is False
    assert "SOURCE_PROVENANCE_NOT_CERTIFIED" in raw_only["blockers"]
    assert raw_only["probability_publishable"] is False
    assert raw_only["can_execute"] is False


def test_nba_replay_clears_source_provenance_hold_when_all_checks_pass(monkeypatch):
    """All raw, scope, corpus and attestation checks pass -> blocker clears."""
    monkeypatch.delenv("WOW_NBA_RAW_SOURCE_STORAGE_ENABLED", raising=False)
    ctx = _raw_replay_context()
    tables = ctx.tables
    tables["wow_nba_team_event_source_payload_archives"] = []
    tables[RAW_SNAPSHOT_TABLE] = ctx.snapshots
    tables[RAW_BINDING_TABLE] = ctx.bindings
    receipts = []
    for row in ctx.normalized:
        tipoff = nba_replay_module._aware_timestamp(row["scheduled_start_utc"])
        receipts.append(
            _make_tipoff_receipt(
                row, retrieved_at=(tipoff - timedelta(hours=1)).isoformat()
            )
        )
        receipts.append(
            _make_settlement_receipt(
                row, attested_at=(tipoff + timedelta(hours=3)).isoformat()
            )
        )
    tables["wow_nba_training_attestation_receipts"] = receipts
    artifact = tables["wow_basketball_team_event_model_artifacts"][0]
    manifest = nba_replay_module.ordered_corpus_manifest_sha256(
        tables["wow_nba_training_games"],
        tables["wow_nba_pregame_feature_rows"],
    )
    artifact["training_dataset_hash"] = "a" * 64
    artifact["training_code_sha"] = "b" * 64
    artifact["ordered_corpus_manifest_sha256"] = manifest
    artifact["artifact_payload"].update({
        "training_dataset_hash": "a" * 64,
        "training_code_sha": "b" * 64,
    })

    report = run_nba_team_event_certification_replay(ctx.db)
    corpus = report["pregame_corpus"]
    assert corpus["source_payload_raw_bytes_persisted"] is True
    assert corpus["source_payload_hash_independently_recomputable"] is True
    assert corpus["artifact_corpus_hash_bound"] is True
    assert corpus["event_start_independently_attested"] is True
    assert corpus["official_settlement_attestation_persisted"] is True
    assert report["pregame_corpus_ready"] is True
    assert "SOURCE_PROVENANCE_NOT_CERTIFIED" not in report["blockers"]
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def _bound_fixture():
    """Fixture whose model is linked to the exact stored games, with tip times."""
    tables = _fixture()
    for row in tables["wow_nba_training_games"]:
        row["scheduled_start_utc"] = f"{str(row['game_date'])[:10]}T20:00:00+00:00"
    artifact = tables["wow_basketball_team_event_model_artifacts"][0]
    artifact["training_dataset_hash"] = "a" * 64
    artifact["training_code_sha"] = "b" * 40
    artifact["ordered_corpus_manifest_sha256"] = nba_replay_module.ordered_corpus_manifest_sha256(
        tables["wow_nba_training_games"], tables["wow_nba_pregame_feature_rows"]
    )
    return tables


def test_corpus_is_not_ready_when_data_is_present_without_v2_source_proof():
    """Present data is not NBA historical certification proof.

    OWNER_DATA_PRESENT_V1 is superseded. Missing V2 raw-source evidence keeps
    the corpus held. Prospective proof stays a separate evidence class.
    """
    report = run_nba_team_event_certification_replay(_DB(_bound_fixture()))
    corpus = report["pregame_corpus"]

    assert report["pregame_corpus_ready"] is False
    assert "SOURCE_PROVENANCE_NOT_CERTIFIED" in report["blockers"]
    assert corpus["source_proof_required"] is True
    assert corpus["source_proof_policy"] == "NBA_RAW_SOURCE_RELEASE_EVIDENCE_V2"
    assert corpus["source_payload_raw_bytes_persisted"] is False
    assert corpus["source_payload_hash_independently_recomputable"] is False
    assert corpus["event_start_independently_attested"] is False
    assert corpus["official_settlement_attestation_persisted"] is False
    assert report["automatic_certification"] is False
    assert report["automatic_promotion"] is False
    assert report["probability_publishable"] is False
    assert report["can_execute"] is False


def test_nba_replay_raw_scope_ignores_older_unbound_history_but_blocks_scoped_gaps(monkeypatch):
    """Older unbound seasons do not block; unbound rows inside scope still fail."""
    monkeypatch.delenv("WOW_NBA_RAW_SOURCE_STORAGE_ENABLED", raising=False)
    ctx = _raw_replay_context()
    tables = ctx.tables
    old_history = dict(ctx.normalized[0])
    old_history.update({
        "game_id": "espn-history-2026-0",
        "game_date": "2025-12-01",
        "season": 2026,
        "home_team_id": "espn-HISTORY-2026-HOME",
        "away_team_id": "espn-HISTORY-2026-AWAY",
        "home_score": 101,
        "away_score": 99,
        "home_win": True,
        "scheduled_start_utc": "2025-12-02T00:00:00+00:00",
    })
    tables["wow_nba_training_games"] = [*ctx.normalized, old_history]
    tables["wow_nba_team_event_source_payload_archives"] = []
    tables[RAW_SNAPSHOT_TABLE] = ctx.snapshots
    tables[RAW_BINDING_TABLE] = ctx.bindings

    scoped_report = run_nba_team_event_certification_replay(ctx.db)
    scoped_corpus = scoped_report["pregame_corpus"]
    assert scoped_corpus["source_payload_raw_bytes_persisted"] is True
    assert scoped_corpus["source_payload_hash_independently_recomputable"] is True
    assert scoped_corpus["raw_source_scope_min_season"] == (
        nba_replay_module.RAW_SOURCE_REPLAY_CUTOVER_SEASON
    )
    assert scoped_corpus["raw_source_evaluated_game_rows"] == len(ctx.normalized)
    assert scoped_corpus["raw_source_excluded_game_rows"] == 1
    assert scoped_corpus["raw_source_out_of_scope_game_rows"] == 1
    assert scoped_corpus["raw_source_full_corpus_game_rows"] == len(ctx.normalized) + 1
    assert (
        scoped_corpus["raw_source_evaluated_game_rows"]
        + scoped_corpus["raw_source_excluded_game_rows"]
        == scoped_corpus["raw_source_full_corpus_game_rows"]
    )
    assert scoped_corpus["raw_source_cohort_reconciliation_valid"] is True
    assert scoped_corpus["raw_source_proof_kind"] == (
        nba_replay_module.RAW_SOURCE_PROOF_PROSPECTIVE
    )
    assert scoped_corpus["raw_source_prospective_cohort_proven"] is True
    assert scoped_corpus["raw_source_historical_corpus_proven"] is False
    assert scoped_report["raw_source_proof_kind"] == (
        nba_replay_module.RAW_SOURCE_PROOF_PROSPECTIVE
    )
    assert scoped_report["raw_source_prospective_cohort_proven"] is True
    assert scoped_report["raw_source_historical_corpus_proven"] is False
    assert scoped_report["raw_source_full_corpus_game_rows"] == len(ctx.normalized) + 1
    assert scoped_report["raw_source_evaluated_game_rows"] == len(ctx.normalized)
    assert scoped_report["raw_source_excluded_game_rows"] == 1
    assert len(scoped_report["raw_source_release_evidence_sha256"]) == 64
    assert scoped_report["raw_source_release_evidence"]["cutover_season"] == 2027
    assert scoped_report["raw_source_release_evidence"]["historical_corpus_proven"] is False
    assert scoped_corpus["settled_game_rows"] == len(ctx.normalized) + 1
    assert scoped_corpus["raw_source_blockers"] == []

    unbound_current = dict(ctx.normalized[0])
    unbound_current.update({
        "game_id": "espn-unbound-2027-0",
        "game_date": "2026-11-09",
        "home_team_id": "espn-UNBOUND-2027-HOME",
        "away_team_id": "espn-UNBOUND-2027-AWAY",
        "home_score": 104,
        "away_score": 100,
        "home_win": True,
        "scheduled_start_utc": "2026-11-10T00:00:00+00:00",
        "source_payload_sha256": "a" * 64,
    })
    tables["wow_nba_training_games"] = [
        *ctx.normalized, old_history, unbound_current
    ]
    gap_report = run_nba_team_event_certification_replay(ctx.db)
    gap_corpus = gap_report["pregame_corpus"]
    assert gap_corpus["source_payload_raw_bytes_persisted"] is False
    assert gap_corpus["source_payload_hash_independently_recomputable"] is False
    assert gap_corpus["raw_source_scope_min_season"] == 2027
    assert gap_corpus["raw_source_evaluated_game_rows"] == len(ctx.normalized) + 1
    assert gap_corpus["raw_source_excluded_game_rows"] == 1
    assert gap_corpus["raw_source_full_corpus_game_rows"] == len(ctx.normalized) + 2
    assert (
        gap_corpus["raw_source_evaluated_game_rows"]
        + gap_corpus["raw_source_excluded_game_rows"]
        == gap_corpus["raw_source_full_corpus_game_rows"]
    )
    assert gap_corpus["raw_source_cohort_reconciliation_valid"] is True
    assert gap_corpus["raw_source_proof_kind"] == (
        nba_replay_module.RAW_SOURCE_PROOF_NONE
    )
    assert gap_corpus["raw_source_prospective_cohort_proven"] is False
    assert gap_corpus["raw_source_historical_corpus_proven"] is False
    assert gap_corpus["raw_source_out_of_scope_game_rows"] == 1
    assert gap_corpus["raw_source_blocked_game_rows"] == 1
    assert "RAW_SOURCE_BINDING_MISSING" in gap_corpus["raw_source_blockers"]


def test_nba_replay_raw_scope_ignores_extra_and_malformed_snapshot_seasons(monkeypatch):
    """Snapshot rows cannot move the fixed cutover season or scope counts."""
    monkeypatch.delenv("WOW_NBA_RAW_SOURCE_STORAGE_ENABLED", raising=False)
    ctx = _raw_replay_context()
    tables = ctx.tables
    old_history = dict(ctx.normalized[0])
    old_history.update({
        "game_id": "espn-history-2026-0",
        "game_date": "2025-12-01",
        "season": 2026,
        "home_team_id": "espn-HISTORY-2026-HOME",
        "away_team_id": "espn-HISTORY-2026-AWAY",
        "home_score": 101,
        "away_score": 99,
        "home_win": True,
        "scheduled_start_utc": "2025-12-02T00:00:00+00:00",
    })
    tables["wow_nba_training_games"] = [*ctx.normalized, old_history]
    tables["wow_nba_team_event_source_payload_archives"] = []
    tables[RAW_BINDING_TABLE] = ctx.bindings
    extra_old_snapshot = {
        "snapshot_id": "raw-e2e-extra-old-snapshot",
        "provider": raw_extractor.PROVIDER,
        "dataset": raw_extractor.DATASET,
        "season": 2026,
        "source_url": raw_canonical_source_url(2026),
        "source_raw_sha256": "b" * 64,
        "raw_byte_count": 10,
        "can_execute": False,
    }
    malformed_old_snapshot = {
        "snapshot_id": "raw-e2e-malformed-old-snapshot",
        "provider": "WRONG_PROVIDER",
        "dataset": raw_extractor.DATASET,
        "season": 2024,
        "source_url": raw_canonical_source_url(2024),
        "source_raw_sha256": "c" * 64,
        "raw_byte_count": 10,
        "can_execute": False,
    }
    tables[RAW_SNAPSHOT_TABLE] = [
        *ctx.snapshots, extra_old_snapshot, malformed_old_snapshot
    ]
    malformed_report = run_nba_team_event_certification_replay(ctx.db)
    malformed_corpus = malformed_report["pregame_corpus"]
    assert malformed_corpus["raw_source_scope_min_season"] == (
        nba_replay_module.RAW_SOURCE_REPLAY_CUTOVER_SEASON
    )
    assert malformed_corpus["raw_source_evaluated_game_rows"] == len(ctx.normalized)
    assert malformed_corpus["raw_source_excluded_game_rows"] == 1
    assert malformed_corpus["raw_source_full_corpus_game_rows"] == len(ctx.normalized) + 1
    assert malformed_corpus["raw_source_cohort_reconciliation_valid"] is True
    assert malformed_corpus["raw_source_out_of_scope_game_rows"] == 1
    assert malformed_corpus["raw_source_proof_kind"] == (
        nba_replay_module.RAW_SOURCE_PROOF_NONE
    )
    assert malformed_corpus["raw_source_blockers"] == ["RAW_SOURCE_SNAPSHOT_MALFORMED"]
    assert malformed_corpus["source_payload_raw_bytes_persisted"] is False
    assert malformed_corpus["source_payload_hash_independently_recomputable"] is False

    tables[RAW_SNAPSHOT_TABLE] = [*ctx.snapshots, extra_old_snapshot]
    clean_report = run_nba_team_event_certification_replay(ctx.db)
    clean_corpus = clean_report["pregame_corpus"]
    assert clean_corpus["raw_source_scope_min_season"] == 2027
    assert clean_corpus["raw_source_evaluated_game_rows"] == len(ctx.normalized)
    assert clean_corpus["raw_source_excluded_game_rows"] == 1
    assert clean_corpus["raw_source_full_corpus_game_rows"] == len(ctx.normalized) + 1
    assert clean_corpus["raw_source_cohort_reconciliation_valid"] is True
    assert clean_corpus["raw_source_out_of_scope_game_rows"] == 1
    assert clean_corpus["raw_source_proof_kind"] == (
        nba_replay_module.RAW_SOURCE_PROOF_PROSPECTIVE
    )
    assert clean_corpus["raw_source_prospective_cohort_proven"] is True
    assert clean_corpus["raw_source_historical_corpus_proven"] is False
    assert clean_report["raw_source_proof_kind"] == (
        nba_replay_module.RAW_SOURCE_PROOF_PROSPECTIVE
    )
    assert clean_report["raw_source_historical_corpus_proven"] is False
    assert clean_corpus["raw_source_blockers"] == []
    assert clean_corpus["source_payload_raw_bytes_persisted"] is True
    assert clean_corpus["source_payload_hash_independently_recomputable"] is True


def test_raw_source_release_evidence_binds_cutover_exact_cohort_and_replay_hash(monkeypatch):
    """Cutover and exact cohort are bound into immutable replay evidence."""
    monkeypatch.delenv("WOW_NBA_RAW_SOURCE_STORAGE_ENABLED", raising=False)
    ctx = _raw_replay_context()
    tables = ctx.tables
    tables["wow_nba_team_event_source_payload_archives"] = []
    tables[RAW_SNAPSHOT_TABLE] = ctx.snapshots
    tables[RAW_BINDING_TABLE] = ctx.bindings

    report = run_nba_team_event_certification_replay(ctx.db)
    evidence = report["raw_source_release_evidence"]
    assert report["raw_source_release_evidence_sha256"] == _sha(evidence)
    assert evidence["cutover_season"] == 2027
    assert evidence["full_corpus_game_rows"] == len(ctx.normalized)
    assert evidence["evaluated_game_rows"] == len(ctx.normalized)
    assert evidence["excluded_game_rows"] == 0
    assert evidence["cohort_reconciliation_valid"] is True
    assert evidence["evaluated_cohort_sha256"] == (
        report["pregame_corpus"]["raw_source_evaluated_cohort_sha256"]
    )
    assert evidence["excluded_cohort_sha256"] == (
        report["pregame_corpus"]["raw_source_excluded_cohort_sha256"]
    )
    base_release_sha = report["raw_source_release_evidence_sha256"]
    base_replay_sha = report["replay_evidence_sha256"]

    monkeypatch.setattr(
        nba_replay_module, "RAW_SOURCE_REPLAY_CUTOVER_SEASON", 2028
    )
    changed = run_nba_team_event_certification_replay(ctx.db)
    changed_evidence = changed["raw_source_release_evidence"]
    assert changed_evidence["cutover_season"] == 2028
    assert changed_evidence["full_corpus_game_rows"] == len(ctx.normalized)
    assert changed_evidence["evaluated_game_rows"] == 0
    assert changed_evidence["excluded_game_rows"] == len(ctx.normalized)
    assert changed_evidence["cohort_reconciliation_valid"] is True
    assert changed_evidence["proof_kind"] == (
        nba_replay_module.RAW_SOURCE_PROOF_NONE
    )
    assert changed["raw_source_release_evidence_sha256"] != base_release_sha
    assert changed["replay_evidence_sha256"] != base_replay_sha


def test_corpus_is_held_when_any_tip_time_is_missing():
    tables = _bound_fixture()
    tables["wow_nba_training_games"][0]["scheduled_start_utc"] = None
    report = run_nba_team_event_certification_replay(_DB(tables))

    assert report["pregame_corpus_ready"] is False
    assert "SOURCE_PROVENANCE_NOT_CERTIFIED" in report["blockers"]


def test_corpus_is_held_when_any_score_is_missing():
    tables = _bound_fixture()
    tables["wow_nba_training_games"][0]["home_score"] = None
    report = run_nba_team_event_certification_replay(_DB(tables))

    assert report.get("pregame_corpus_ready") is not True
    assert report.get("exact_bundle_match") is not True


def test_corpus_is_held_when_the_model_is_not_linked_to_the_stored_games():
    tables = _bound_fixture()
    tables["wow_basketball_team_event_model_artifacts"][0][
        "ordered_corpus_manifest_sha256"
    ] = "c" * 64
    report = run_nba_team_event_certification_replay(_DB(tables))

    assert report["pregame_corpus_ready"] is False
    assert "SOURCE_PROVENANCE_NOT_CERTIFIED" in report["blockers"]


def test_corpus_is_held_when_a_stored_feature_does_not_match_its_game():
    tables = _bound_fixture()
    tables["wow_nba_pregame_feature_rows"][0]["feature_payload_sha256"] = "f" * 64
    report = run_nba_team_event_certification_replay(_DB(tables))

    assert report["pregame_corpus_ready"] is False
    assert "SOURCE_PROVENANCE_NOT_CERTIFIED" in report["blockers"]
