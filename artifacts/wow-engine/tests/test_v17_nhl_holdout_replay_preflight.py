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


# Recovered production-shaped held-out artifact: stored source versions from November 7,
# not the subsequent November 23 re-ingestion. It is not prospective evidence.
def _recovered_nhl():
    from v17 import forward_evidence as fe
    from v17.forward_evidence_adapters import NHLRegularSeasonAdapter
    document = fe.load_holdout_replay(fe.NHL_HOLDOUT_REPLAY_ID)
    registration = dict(document["binding"], training_dataset_hash=(
        "5528ab8891df79fdea3b94982525158e2110ed697715dacef4e67ff76309728b"))
    return fe, NHLRegularSeasonAdapter, document, registration


def test_recovered_nhl_exact_corpus_and_pinned_rows():
    fe, adapter, doc, registration = _recovered_nhl()
    block = doc["block"]
    assert block["fit_dataset_hash"] == block["registered_training_dataset_hash"] == registration["training_dataset_hash"]
    assert block["corpus"]["created_before_exclusive"] == "2026-11-08T00:00:00Z"
    assert block["corpus"]["invalid_manifest_digest"] == block["corpus"]["invalid_source_rows"] == 0
    assert (block["index_start"], block["index_end_exclusive"], block["n"]) == (4902, 6128, 1226)
    assert block["captured_before_kickoff"] is False
    assert doc["rows_sha256"] == adapter.holdout_replay_sha256 == fe.holdout_rows_sha256(doc["rows"])
    assert fe.resolve_holdout_replay(adapter, registration)["status"] == "ACTIVE"
    assert fe.resolve_holdout_replay(adapter, dict(registration, training_dataset_hash="0" * 64))["status"] == (
        "NHL_HOLDOUT_REPLAY_PROVENANCE_MISMATCH")


def test_recovered_nhl_heldout_passes_all_five_thresholds_and_live_stays_distinct():
    from v17 import forward_bound_calibrator as fbc
    from test_v17_nhl_forward_gate import _DB
    fe, adapter, doc, registration = _recovered_nhl()
    bins = fbc.load_frozen(fbc.NHL_BOUND_CALIBRATOR_ID)["bins"]
    rows, overlap = fe._holdout_cohort(doc["rows"], set(), bins)
    assert len(rows) == 1226 and overlap == 0
    gate = fe.forward_certification_gate(rows, sport="NHL", min_forward=50, policy_id="test")
    assert gate["status"] == "PASS"
    assert gate["brier"] == pytest.approx(0.2476691196012854, abs=1e-12)
    assert gate["log_loss"] == pytest.approx(0.6886518041189212, abs=1e-12)
    assert gate["ece"] == pytest.approx(0.0274244620396658, abs=1e-12)
    assert gate["calibration_bias"] == pytest.approx(0.0274244620396658, abs=1e-12)
    assert gate["lower_bound_reliability_gap"] == pytest.approx(0.0781992683094941, abs=1e-12)
    card = fe.scorecard(_DB([]), registration, bound_calibrator_id=adapter.bound_calibrator_id,
                        bound_bins=bins, holdout_rows=doc["rows"], holdout_replay_id=adapter.holdout_replay_id, holdout_status="ACTIVE")
    combined = card["certification_gate"]
    assert card["graded_n"] == 0 and combined["graded_n"] == 1226
    assert combined["holdout_decision"] == fe.NHL_HOLDOUT_REPLAY_DECISION
    assert combined["live_check"]["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert combined["can_execute"] is False and combined["probability_publishable"] is False


def test_recovered_nhl_replay_metadata_cannot_relabel_training_or_prospective(monkeypatch):
    from copy import deepcopy
    fe, adapter, doc, registration = _recovered_nhl()
    for key in ("model_fit_used_block", "bound_fit_used_block", "captured_before_kickoff"):
        invalid = deepcopy(doc)
        invalid["block"][key] = True
        monkeypatch.setattr(fe, "load_holdout_replay", lambda replay_id: invalid)
        assert fe.resolve_holdout_replay(adapter, registration)["status"] == "NHL_HOLDOUT_REPLAY_PROVENANCE_MISMATCH"


def test_nhl_bad_replay_cannot_hide_in_combined_pass():
    from v17 import forward_evidence as fe
    from v17 import forward_bound_calibrator as fbc
    from test_v17_nhl_forward_gate import _DB, _good
    _, adapter, _, registration = _recovered_nhl()
    bins = fbc.load_frozen(fbc.NHL_BOUND_CALIBRATOR_ID)["bins"]
    bad = [{"official_event_id": f"bad{i}", "probabilities": {"HOME": 0.9, "AWAY": 0.1},
            "outcome": "AWAY"} for i in range(50)]
    good = [dict(row, official_event_id=f"good{i}", bound_calibrator_id=adapter.bound_calibrator_id,
                 selected_outcome="HOME", calibrated_lower_bound=0.5)
            for i, row in enumerate(_good(4000))]
    gate = fe.scorecard(_DB(good), registration, bound_calibrator_id=adapter.bound_calibrator_id,
                        bound_bins=bins, holdout_rows=bad, holdout_replay_id=adapter.holdout_replay_id, holdout_status="ACTIVE")["certification_gate"]
    # Aggregate accuracy passes; the separate failing replay is still decisive.
    assert gate["brier"] < 0.25 and gate["log_loss"] < 0.6931471805599453
    assert gate["live_check"]["status"] == "PASS"
    assert gate["holdout_replay_check"]["status"] == "FAIL"
    assert gate["status"] == "FAIL"
    assert "NHL_HOLDOUT_REPLAY_CHECK_FAILED" in gate["blockers"]


# P1 #3100: exercise actual scorecard and native metrics, not helper doubles.
@pytest.mark.parametrize("resolver_status", [None, "NOT_CONFIGURED", "FORWARD_HOLDOUT_REPLAY_DIGEST_MISMATCH",
                                            "NHL_HOLDOUT_REPLAY_PROVENANCE_MISMATCH"])
def test_configured_nhl_missing_replay_blocks_good_forward(resolver_status):
    from test_v17_nhl_forward_gate import _DB, _good
    from v17 import forward_bound_calibrator as fbc
    fe, adapter, _, reg = _recovered_nhl()
    bins = fbc.load_frozen(fbc.NHL_BOUND_CALIBRATOR_ID)["bins"]
    good = [dict(r, official_event_id=f"g{i}", bound_calibrator_id=adapter.bound_calibrator_id,
                 selected_outcome="HOME", calibrated_lower_bound=0.5)
            for i, r in enumerate(_good(4000))]
    gate = fe.scorecard(_DB(good), reg, bound_calibrator_id=adapter.bound_calibrator_id,
                        bound_bins=bins, holdout_replay_id=adapter.holdout_replay_id,
                        holdout_status=resolver_status)["certification_gate"]
    assert gate["live_check"]["status"] == "PASS"
    assert gate["status"] == "FAIL" and gate["certification_recommendation"] == "DO_NOT_CERTIFY_YET"
    assert "NHL_HOLDOUT_REPLAY_PROOF_UNAVAILABLE" in gate["blockers"]
    if resolver_status:
        assert resolver_status in gate["blockers"]


@pytest.mark.parametrize("overlap_n", [0, 1200, 1226])
def test_nhl_full_replay_independent_of_aggregate_overlap(overlap_n):
    from test_v17_nhl_forward_gate import _DB
    from v17 import forward_bound_calibrator as fbc
    fe, adapter, doc, reg = _recovered_nhl()
    bins = fbc.load_frozen(fbc.NHL_BOUND_CALIBRATOR_ID)["bins"]
    full, _ = fe._holdout_cohort(doc["rows"], set(), bins)
    forward = [dict(row, bound_calibrator_id=adapter.bound_calibrator_id) for row in full[:overlap_n]]
    gate = fe.scorecard(_DB(forward), reg, bound_calibrator_id=adapter.bound_calibrator_id,
                        bound_bins=bins, holdout_rows=doc["rows"], holdout_replay_id=adapter.holdout_replay_id,
                        holdout_status="ACTIVE")["certification_gate"]
    assert gate["holdout_replay_full_n"] == 1226
    assert gate["holdout_replay_n"] == 1226 - overlap_n
    assert gate["holdout_replay_overlap_excluded"] == overlap_n
    assert gate["holdout_replay_check"]["status"] == "PASS"
    assert gate["graded_n"] == 1226
    assert gate["can_execute"] is False and gate["probability_publishable"] is False


@pytest.mark.parametrize("n", [49, 1226])
def test_nhl_insufficient_or_failed_complete_overlap_cannot_hide(n):
    from test_v17_nhl_forward_gate import _DB, _good
    from v17 import forward_bound_calibrator as fbc
    fe, adapter, _, reg = _recovered_nhl()
    bins = fbc.load_frozen(fbc.NHL_BOUND_CALIBRATOR_ID)["bins"]
    good = [dict(r, official_event_id=f"g{i}", bound_calibrator_id=adapter.bound_calibrator_id,
                 selected_outcome="HOME", calibrated_lower_bound=0.5)
            for i, r in enumerate(_good(4000))]
    bad = [{"official_event_id": f"g{i}", "probabilities": {"HOME": 0.9, "AWAY": 0.1},
            "outcome": "AWAY"} for i in range(n)]
    gate = fe.scorecard(_DB(good), reg, bound_calibrator_id=adapter.bound_calibrator_id,
                        bound_bins=bins, holdout_rows=bad, holdout_replay_id=adapter.holdout_replay_id,
                        holdout_status="ACTIVE")["certification_gate"]
    assert gate["holdout_replay_n"] == 0 and gate["holdout_replay_full_n"] == n
    assert gate["holdout_replay_overlap_excluded"] == n
    assert gate["live_check"]["status"] == "PASS"
    assert gate["status"] == "FAIL"
    assert "NHL_HOLDOUT_REPLAY_CHECK_FAILED" in gate["blockers"]
    assert gate["holdout_replay_check"]["status"] == (
        "INSUFFICIENT_FORWARD_EVIDENCE" if n < 50 else "FAIL")


def test_nhl_missing_bound_cannot_admit_replay():
    from test_v17_nhl_forward_gate import _DB
    fe, adapter, doc, reg = _recovered_nhl()
    gate = fe.scorecard(_DB([]), reg, holdout_rows=doc["rows"],
                        holdout_replay_id=adapter.holdout_replay_id,
                        holdout_status="ACTIVE")["certification_gate"]
    assert gate["status"] == "FAIL"
    assert "NHL_HOLDOUT_REPLAY_BOUND_UNAVAILABLE" in gate["blockers"]


def test_nhl_duplicate_replay_identity_cannot_pass():
    from test_v17_nhl_forward_gate import _DB
    from v17 import forward_bound_calibrator as fbc
    fe, adapter, doc, reg = _recovered_nhl()
    bins = fbc.load_frozen(fbc.NHL_BOUND_CALIBRATOR_ID)["bins"]
    duplicate = [*doc["rows"][:-1], doc["rows"][0]]
    gate = fe.scorecard(_DB([]), reg, bound_calibrator_id=adapter.bound_calibrator_id,
                        bound_bins=bins, holdout_rows=duplicate, holdout_replay_id=adapter.holdout_replay_id,
                        holdout_status="ACTIVE")["certification_gate"]
    assert gate["status"] == "FAIL"
    assert "NHL_HOLDOUT_REPLAY_COMPLETE_COHORT_REQUIRED" in gate["blockers"]
