"""#487/#491: per-route unresolved / settlement-error / duplicate-thesis counters."""
import v17.prop_priority_lifecycle_runtime as priority
import v17.prop_universal_forward_evidence as universal
import v17.prop_universal_forward_schema_repair  # noqa: F401  install override
from v17.prop_forward_settlement_counters import classify_outcome_rows, thesis_counters
from v17.test_prop_forward_artifact_cohorts import NOW, _Db

KEYS = {
    "forward_prediction_n", "forward_settled_n", "forward_unsettled_n",
    "unresolved_n", "settlement_error_n", "duplicate_independent_thesis_n",
}


def _prediction(pid, event, direction="MORE", player="Player"):
    return {
        "prediction_id": pid, "event_id": event, "player": player,
        "sport": "WNBA", "stat_type": "POINTS", "line": 20.5, "direction": direction,
        "model_provider_identity": universal.PROVIDER,
        "feature_schema_version": "F1", "model_family": "FAM",
        "model_artifact_version": "V1", "model_artifact_checksum": "a" * 64,
        "calibration_version": "C1",
    }


def _outcome(pid, **overrides):
    row = {"prediction_id": pid, "actual_stat": 22.0,
           "settlement_timestamp": NOW.isoformat(), "void": False}
    row.update(overrides)
    return row


def _db():
    predictions = [
        _prediction("settled-more", "E1"), _prediction("settled-less", "E1", "LESS"),
        _prediction("void", "E2"), _prediction("incomplete", "E3"),
        _prediction("pending", "E4"),
    ]
    outcomes = [
        _outcome("settled-more"), _outcome("settled-less", actual_stat=None),
        _outcome("void", void=True), _outcome("incomplete", actual_stat=None),
    ]
    return _Db({"wow_predictions": predictions, "wow_outcomes": outcomes})


def test_classification_is_exclusive_and_void_or_incomplete_never_settled():
    settled, void, incomplete = classify_outcome_rows(_db().tables["wow_outcomes"])
    assert settled == {"settled-more"}
    assert void == {"void"}
    assert incomplete == {"settled-less", "incomplete"}


def test_universal_readiness_reconciles_and_reports_twin_duplicates():
    readiness = universal._route_readiness(_db(), "WNBA", "POINTS")
    assert KEYS <= set(readiness)
    assert readiness["forward_prediction_n"] == 4
    assert readiness["forward_settled_n"] == 1
    assert readiness["unresolved_n"] == 2  # void + no outcome
    assert readiness["settlement_error_n"] == 1
    assert readiness["duplicate_independent_thesis_n"] == 1  # MORE/LESS twin
    assert (readiness["forward_settled_n"] + readiness["unresolved_n"]
            + readiness["settlement_error_n"]) == readiness["forward_prediction_n"]
    assert readiness["forward_unsettled_n"] == 3
    assert readiness["calibration_or_certification_performed"] is False
    assert readiness["can_execute"] is False


def test_override_and_artifact_cohorts_emit_the_same_counters():
    readiness = universal._route_readiness(_db(), "WNBA", "POINTS")
    assert readiness["artifact_cohorts"]
    for cohort in readiness["artifact_cohorts"]:
        assert KEYS <= set(cohort)
        assert cohort["can_execute"] is False
    assert {k: readiness["artifact_cohorts"][0][k] for k in KEYS} == {k: readiness[k] for k in KEYS}


def test_priority_durable_readiness_matches_counters():
    db = _db()
    start = "2099-01-01T00:00:00+00:00"
    for row in db.tables["wow_predictions"]:
        row.update(event_start_time=start, model_timestamp="2098-12-31T00:00:00+00:00",
                   locked_at="2098-12-31T00:00:00+00:00", source_snapshot_id="s",
                   evidence_source_kind=priority.FORWARD_EVIDENCE_KIND)
    readiness = priority._durable_route_readiness(db, sport="WNBA", stat_type="POINTS")
    assert KEYS <= set(readiness)
    assert readiness["forward_settled_n"] == 1
    assert readiness["settlement_error_n"] == 1
    assert readiness["unresolved_n"] == 2
    assert readiness["duplicate_independent_thesis_n"] == 1
    assert readiness["can_execute"] is False


def test_thesis_counters_empty_is_all_zero_and_reconciled():
    counters = thesis_counters([], lambda row: None, set(), set())
    assert counters == {k: 0 for k in KEYS}
