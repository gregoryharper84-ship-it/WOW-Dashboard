"""Settled direct predictions are receipts, never calibration or learning evidence."""
import pytest

import v17.prop_calibrator_candidate_runtime as calibrator
import v17.prop_certification_runtime as certification
import v17.prop_priority_lifecycle_runtime as priority
import v17.prop_universal_forward_evidence as universal
import v17.prop_universal_forward_schema_repair as schema_repair
from v17.core_intelligence_runtime import capture_settled_prop_observations, load_observations
from v17.prop_forward_cohort_identity import DIRECT_PREDICTION, is_forward_evidence
from v17.test_prop_evidence_chronology import ARTIFACT, CAPTURED, _Db, _outcome, _row

ROUTE = ["NFL:RECEIVING_YARDS"]


def _ledger():
    rows = [_row("forward"), _row("direct", evidence_source_kind=None, feature_snapshot_hash="f" * 64)]
    return _Db(
        wow_predictions=rows,
        wow_prop_evidence_snapshots=[{"source_snapshot_id": "snapshot", "captured_at": CAPTURED.isoformat()}],
        wow_outcomes=[_outcome(row["prediction_id"]) for row in rows],
        wow_prop_fitted_model_artifacts=[ARTIFACT],
    )


@pytest.mark.parametrize("change,expected", [
    ({}, True),
    ({"evidence_source_kind": None}, False),
    ({"evidence_source_kind": "SYNTHETIC_TEST_ONLY"}, False),
    ({"evidence_source_kind": None, "sport": "MLB", "stat_type": "PITCHING_OUTS"}, False),
    ({"evidence_source_kind": None, "sport": "MLB", "stat_type": "PITCHER_STRIKEOUTS"}, True),
])
def test_only_marked_rows_and_the_legacy_strikeout_route_are_forward_evidence(change, expected):
    assert is_forward_evidence(_row(**change)) is expected


def test_certification_ignores_a_settled_direct_prediction():
    row, = certification.run_prop_certification_audit(
        certification.PropCertificationAuditRequest(routes=ROUTE), db=_ledger())["artifact_rows"]
    assert (row["independent_settled_thesis_n"], row["direct_prediction_excluded_n"]) == (1, 1)


def test_calibrator_candidate_ignores_a_settled_direct_prediction():
    packet, = calibrator.run_prop_calibrator_candidate_audit(
        calibrator.PropCalibratorCandidateRequest(routes=ROUTE), db=_ledger())["artifact_packets"]
    assert packet["independent_settled_n"] == 1
    assert packet["cohort_audit"]["direct_prediction_excluded_n"] == 1
    assert packet["evidence_version"].endswith("_V5")


def test_learning_neither_captures_nor_reads_a_direct_prediction():
    db = _ledger()
    out = capture_settled_prop_observations(db)
    assert out["skip_reasons"] == {DIRECT_PREDICTION: 1}
    stored = db.tables["wow_intelligence_observations"]
    assert [row["source_prediction_id"] for row in stored] == ["forward"]
    stored.append({**stored[0], "observation_id": "copied-earlier", "source_prediction_id": "direct"})
    assert [row.source_prediction_id for row in load_observations(db)] == ["forward"]


@pytest.mark.parametrize("readiness", [
    universal._route_readiness, schema_repair._route_readiness,
    lambda db, sport, stat: priority._durable_route_readiness(db, sport=sport, stat_type=stat),
])
def test_readiness_does_not_count_a_direct_prediction(readiness):
    out = readiness(_ledger(), "NFL", "RECEIVING_YARDS")
    assert (out["forward_prediction_n"], out["forward_settled_n"]) == (1, 1)
