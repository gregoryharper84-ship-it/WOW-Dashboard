"""Offline NHL holdout admission: exact fit-corpus identity, no runtime activation."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import pytest

from v17 import binary_candidate_lifecycle as binary
from v17 import forward_bound_calibrator as fbc
from v17.candidate_certification_evidence import _hash
from v17.nhl_certification_evidence import _validated_row


@pytest.fixture(scope="module")
def corpus():
    # Pure fixture: adjacent pairs share a feature value and opposite outcomes.
    # Never use these synthetic rows as operational evidence.
    start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    records = []
    for i in range(600):
        tip = start + timedelta(days=i)
        manifest = {"source_id": "NHL_PUBLIC_WEB_API", "fixture": i}
        records.append({
            "sport": "NHL", "league": "NHL", "model_family": "NHL_REGULAR_SEASON_LOGISTIC_V1",
            "feature_schema_version": "NHL_REGULAR_SEASON_FEATURES_V1",
            "official_event_id": str(i),
            "event_start_time": tip.isoformat(),
            "feature_as_of": (tip - timedelta(seconds=1)).isoformat(),
            "created_at": "2025-01-01T00:00:00+00:00",
            "features": {"elo_delta": float((i // 2) % 7)},
            "outcome_json": {"positive_outcome": bool(i % 2)},
            "source_manifest": manifest, "source_manifest_sha256": _hash(manifest),
            "market_features_used": False, "can_execute": False,
        })
    rows = [_validated_row(row, ("elo_delta",))[0] for row in records]
    model = binary.train_binary_candidate(rows, model_family="NHL_REGULAR_SEASON_LOGISTIC_V1",
                                          feature_names=("elo_delta",))
    from dataclasses import asdict
    registration = {
        "sport": "NHL", "league": "NHL", "market_family": "OUTRIGHT_WINNER",
        "cohort_role": "EVALUATION", "model_family": model.model_family,
        "registration_id": "fixture-registration", "candidate_id": "fixture-candidate",
        "model_artifact_version": "fixture-version", "artifact_checksum": _hash(model.artifact_payload),
        "training_dataset_hash": model.dataset_hash, "can_execute": False,
        "probability_publishable": False,
    }
    candidate = {**registration, "created_at": "2025-01-02T00:00:00+00:00",
                 "feature_schema_version": "NHL_REGULAR_SEASON_FEATURES_V1",
                 "artifact_payload": model.artifact_payload, "calibrator_payload": model.calibrator_payload,
                 "validation_metrics": asdict(model.metrics),
                 "training_rows": model.metrics.train_n, "calibration_rows": model.metrics.calibration_n,
                 "test_rows": model.metrics.test_n}
    bound = fbc.build_frozen(fbc.NHL_BOUND_CALIBRATOR_ID, registration, candidate, rows,
                             fit_dataset_hash=model.dataset_hash)
    return registration, candidate, records, bound


def test_exact_original_corpus_builds_inert_untouched_replay(corpus):
    registration, candidate, rows, bound = corpus
    result = fbc.build_nhl_holdout_replay(registration, candidate, rows, bound)
    assert result["holdout_replay_id"] == fbc.NHL_HOLDOUT_REPLAY_ID
    assert result["owner_decision"] == fbc.NHL_HOLDOUT_REPLAY_DECISION
    assert result["block"]["n"] == candidate["test_rows"]
    assert result["block"]["fit_dataset_hash"] == registration["training_dataset_hash"]
    assert result["block"]["captured_before_kickoff"] is False
    assert result["block"]["model_fit_used_block"] is False
    assert result["block"]["bound_fit_used_block"] is False
    assert result["can_execute"] is False and result["probability_publishable"] is False
    assert result["rows"][0]["official_event_id"] == str(candidate["training_rows"] + candidate["calibration_rows"])


def test_same_features_new_manifest_does_not_reestablish_corpus_identity(corpus):
    registration, candidate, records, bound = corpus
    mutated = copy.deepcopy(records)
    mutated[0]["source_manifest"]["version"] = "different"
    mutated[0]["source_manifest_sha256"] = _hash(mutated[0]["source_manifest"])
    with pytest.raises(fbc.ForwardBoundCalibratorError, match="NHL_HOLDOUT_ORIGINAL_CORPUS_DIGEST_MISMATCH"):
        fbc.build_nhl_holdout_replay(registration, candidate, mutated, bound)


@pytest.mark.parametrize("field,value", [
    ("created_at", "2025-01-03T00:00:00+00:00"),
    ("feature_as_of", "2019-12-31T23:59:59"),
    ("can_execute", True),
    ("market_features_used", True),
    ("source_manifest_sha256", "0" * 64),
])
def test_invalid_source_row_is_rejected(corpus, field, value):
    registration, candidate, records, bound = corpus
    mutated = copy.deepcopy(records)
    mutated[0][field] = value
    with pytest.raises(fbc.ForwardBoundCalibratorError, match="NHL_HOLDOUT_SOURCE_ROW_INVALID"):
        fbc.build_nhl_holdout_replay(registration, candidate, mutated, bound)


def test_duplicate_or_missing_event_does_not_pass(corpus):
    registration, candidate, records, bound = corpus
    mutated = list(records[:-1]) + [records[0]]
    with pytest.raises(fbc.ForwardBoundCalibratorError, match="NHL_HOLDOUT_CORPUS_PARTITION_INVALID"):
        fbc.build_nhl_holdout_replay(registration, candidate, mutated, bound)


def test_tampered_candidate_coefficients_do_not_pass(corpus):
    registration, candidate, records, bound = corpus
    mutated = copy.deepcopy(candidate)
    mutated["artifact_payload"]["intercept"] += 0.01
    with pytest.raises(fbc.ForwardBoundCalibratorError, match="NHL_HOLDOUT_ARTIFACT_DIGEST_MISMATCH"):
        fbc.build_nhl_holdout_replay(registration, mutated, records, bound)


def test_cross_registration_bound_does_not_pass(corpus):
    registration, candidate, records, bound = corpus
    mutated = copy.deepcopy(bound)
    mutated["binding"]["registration_id"] = "different-registration"
    with pytest.raises(fbc.ForwardBoundCalibratorError, match="NHL_HOLDOUT_BOUND_REGISTRATION_MISMATCH"):
        fbc.build_nhl_holdout_replay(registration, candidate, records, mutated)
