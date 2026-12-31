"""Chronology-invalid forward rows never settle, certify, calibrate or teach."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

import v17.wnba_composite_settlement_overlay  # noqa: F401 - production overlay order
import v17.nfl_prop_settlement_overlay  # noqa: F401 - production overlay order
import v17.prop_calibrator_candidate_runtime as calibrator
import v17.prop_certification_runtime as certification
import v17.prop_exact_route_settlement as settlement
import v17.prop_exact_route_settlement_scope_guard as guard
import v17.prop_priority_lifecycle_runtime as priority
from v17.core_intelligence_runtime import capture_settled_prop_observations, load_observations
from v17.learning_capture_guard import capture_eligibility
from v17.prop_evidence_chronology import (
    CAPTURE_UNPROVEN,
    CHRONOLOGY_UNPROVEN,
    LOCK_NOT_PREGAME,
    SCORED_AFTER_LOCK,
    SCORED_BEFORE_CAPTURE,
    lock_order_blocker,
    quarantine_reasons,
)
from v17.prop_forward_cohort_identity import FORWARD_EVIDENCE_KIND

NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
START = NOW - timedelta(hours=6)
CAPTURED, SCORED, LOCKED = (START - timedelta(hours=h) for h in (3, 2, 1))
ARTIFACT = {
    "sport": "NFL", "stat_type": "RECEIVING_YARDS", "model_family": "FAMILY", "model_artifact_version": "V1",
    "feature_schema_version": "S1", "artifact_checksum": "a" * 64, "active": True,
    "provider_identity": settlement.PROVIDER, "can_execute": False,
}
INVALID = {
    SCORED_AFTER_LOCK: {"model_timestamp": LOCKED + timedelta(microseconds=1)},
    LOCK_NOT_PREGAME: {"locked_at": START},
    SCORED_BEFORE_CAPTURE: {"model_timestamp": CAPTURED - timedelta(microseconds=1)},
    CAPTURE_UNPROVEN: {"source_snapshot_id": "snapshot-missing"},
}


class _Query:
    def __init__(self, db, name):
        self.db, self.name, self.rows, self.payload = db, name, deepcopy(db.tables.get(name, [])), None

    def _where(self, test):
        self.rows = [row for row in self.rows if test(row)]
        return self

    def select(self, *_a):
        return self

    def eq(self, field, value):
        return self._where(lambda row: row.get(field) == value)

    def in_(self, field, values):
        return self._where(lambda row: row.get(field) in set(values))

    def lt(self, field, value):
        return self._where(lambda row: str(row.get(field)) < str(value))

    def gt(self, field, value):
        return self._where(lambda row: str(row.get(field)) > str(value))

    def order(self, field, desc=False):
        self.rows.sort(key=lambda row: str(row.get(field)), reverse=desc)
        return self

    def limit(self, n):
        self.rows = self.rows[:n]
        return self

    def range(self, start, stop):
        self.rows = self.rows[start:stop + 1]
        return self

    def upsert(self, payload, **_kw):
        self.payload = payload if isinstance(payload, list) else [payload]
        return self

    def execute(self):
        if self.payload is not None:
            self.db.writes.append((self.name, self.payload))
            self.db.tables.setdefault(self.name, []).extend(self.payload)
            return SimpleNamespace(data=self.payload)
        return SimpleNamespace(data=self.rows)


class _Db:
    """Predictions and snapshots have no update or delete, like the live ledger."""

    def __init__(self, **tables):
        self.tables, self.writes = deepcopy(tables), []

    def table(self, name):
        return _Query(self, name)


def _row(prediction_id="valid", **changes):
    row = {
        "prediction_id": prediction_id, "source_snapshot_id": "snapshot", "event_id": f"event-{prediction_id}",
        "event_start_time": START, "created_at": LOCKED, "model_timestamp": SCORED, "locked_at": LOCKED,
        "player": f"Player {prediction_id}", "sport": "NFL", "stat_type": "RECEIVING_YARDS", "line": 50.5,
        "direction": "MORE", "market_type": "PLAYER_PROP", "model_provider_identity": settlement.PROVIDER,
        "model_family": "FAMILY", "model_artifact_version": "V1", "model_artifact_checksum": "a" * 64,
        "feature_schema_version": "S1", "calibration_version": "C1", "raw_model_probability": 0.6,
        "calibrated_probability": 0.6, "calibrated_probability_lower_bound": 0.5, "probability_publishable": True,
        "evidence_source_kind": FORWARD_EVIDENCE_KIND, **changes,
    }
    return {key: value.isoformat() if isinstance(value, datetime) else value for key, value in row.items()}


def _outcome(prediction_id):
    settled = (START + timedelta(hours=4)).isoformat()
    return {
        "prediction_id": prediction_id, "official_result": "HIT", "actual_stat": 60, "hit": True, "push": False,
        "void": False, "settlement_source": "official", "settlement_timestamp": settled, "created_at": settled,
    }


def _ledger(*, settled=True):
    rows = [_row(), *(_row(reason, **change) for reason, change in INVALID.items())]
    return _Db(
        wow_predictions=rows,
        wow_prop_evidence_snapshots=[{"source_snapshot_id": "snapshot", "captured_at": CAPTURED.isoformat()}],
        wow_outcomes=[_outcome(row["prediction_id"]) for row in rows] if settled else [],
        wow_prop_fitted_model_artifacts=[ARTIFACT],
    )


EXPECTED = {reason: 1 for reason in INVALID}


@pytest.mark.parametrize("change", [
    {},
    {"model_timestamp": CAPTURED},
    {"locked_at": SCORED},
    {"locked_at": START - timedelta(microseconds=1)},
])
def test_ordered_clocks_pass_including_equal_steps(change):
    db = _ledger()
    assert quarantine_reasons(db, [_row(**change)]) == {}


@pytest.mark.parametrize("field", ["model_timestamp", "locked_at", "event_start_time"])
@pytest.mark.parametrize("value", [None, "", "2026-12-30T03:00:00"])
def test_missing_or_naive_clock_is_unproven(field, value):
    assert lock_order_blocker(_row(**{field: value})) == CHRONOLOGY_UNPROVEN


def test_each_broken_order_has_its_own_reason_and_changes_no_row():
    db = _ledger()
    before = deepcopy(db.tables)
    assert quarantine_reasons(db, db.tables["wow_predictions"]) == {reason: reason for reason in INVALID}
    assert (db.tables, db.writes) == (before, [])


def test_offsets_compare_as_instants():
    later_clock = SCORED.astimezone(timezone(timedelta(hours=5)))
    assert later_clock.isoformat() > LOCKED.isoformat()
    assert lock_order_blocker(_row(model_timestamp=later_clock)) is None


def test_settlement_writes_the_valid_row_and_no_quarantined_row(monkeypatch, caplog):
    db = _ledger(settled=False)
    before = deepcopy(db.tables["wow_predictions"])
    monkeypatch.setattr(
        v17.nfl_prop_settlement_overlay, "settle_nfl_scalar",
        lambda prediction, *_a, **_k: {"status": "SETTLED", "outcome": _outcome(prediction["prediction_id"])},
    )
    monkeypatch.setattr(v17.nfl_prop_settlement_overlay, "_settleable_first", lambda rows, **_k: rows)
    out = settlement.run_exact_route_settlement(
        settlement.ExactRouteSettlementRequest(routes=["NFL:RECEIVING_YARDS"], limit=60), db=db, now=NOW,
    )
    assert (out["pending_predictions_considered"], out["settled_or_voided"], out["can_execute"]) == (1, 1, False)
    assert [(name, [row["prediction_id"] for row in rows]) for name, rows in db.writes] == [("wow_outcomes", ["valid"])]
    assert db.tables["wow_predictions"] == before
    logged = next(r.getMessage() for r in caplog.records if guard.QUARANTINE_LOG_PREFIX in r.getMessage())
    assert json.loads(logged.split(" ", 1)[1]) == {"by_reason": EXPECTED, "rows": 4, "can_execute": False}


def test_legacy_strikeout_selector_applies_the_same_rule():
    change = {"sport": "MLB", "stat_type": "PITCHER_STRIKEOUTS", "evidence_source_kind": None}
    db = _Db(
        wow_predictions=[_row("ok", **change), _row("late", **change, **INVALID[SCORED_AFTER_LOCK])],
        wow_prop_evidence_snapshots=[{"source_snapshot_id": "snapshot", "captured_at": CAPTURED.isoformat()}],
    )
    rows = guard._eligible_predictions(db, requested_routes={guard.LEGACY_STRIKEOUT_ROUTE}, now=NOW)
    assert [row["prediction_id"] for row in rows] == ["ok"]


def test_capture_read_failure_is_a_typed_persistence_error():
    db = _ledger(settled=False)
    real = db.table

    def table(name):
        if name == "wow_prop_evidence_snapshots":
            raise RuntimeError("down")
        return real(name)

    db.table = table
    with pytest.raises(settlement.SettlementPersistenceError) as failure:
        guard._eligible_predictions(db, requested_routes={("NFL", "RECEIVING_YARDS")}, now=NOW)
    assert failure.value.boundary == guard.CAPTURE_READ_BOUNDARY


def test_certification_counts_only_the_valid_row():
    out = certification.run_prop_certification_audit(
        certification.PropCertificationAuditRequest(routes=["NFL:RECEIVING_YARDS"]), db=_ledger()
    )
    row, = out["artifact_rows"]
    assert row["independent_settled_thesis_n"] == 1
    assert row["chronology_quarantined"] == EXPECTED


def test_calibrator_trains_on_only_the_valid_row(monkeypatch):
    seen = []
    build = calibrator.build_calibrator_candidate_packet
    monkeypatch.setattr(calibrator, "build_calibrator_candidate_packet",
                        lambda artifact, rows, **kw: (seen.extend(rows), build(artifact, rows, **kw))[1])
    request = calibrator.PropCalibratorCandidateRequest(routes=["NFL:RECEIVING_YARDS"])
    out = calibrator.run_prop_calibrator_candidate_audit(request, db=_ledger())
    assert [row.prediction_id for row in seen] == ["valid"]
    assert next(iter(_find(out, "chronology_quarantined"))) == EXPECTED


def _find(value, key):
    if isinstance(value, dict):
        if key in value:
            yield value[key]
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _find(item, key)


def test_calibrator_still_blocks_on_a_row_with_an_unproven_score_time():
    db = _ledger()
    db.tables["wow_predictions"].append(_row("unproven", model_timestamp=None))
    db.tables["wow_outcomes"].append(_outcome("unproven"))
    request = calibrator.PropCalibratorCandidateRequest(routes=["NFL:RECEIVING_YARDS"])
    out = calibrator.run_prop_calibrator_candidate_audit(request, db=db)
    assert "INVALID_LABEL_CHRONOLOGY" in json.dumps(out)


def test_durable_readiness_counts_only_the_valid_thesis():
    out = priority._durable_route_readiness(_ledger(), sport="NFL", stat_type="RECEIVING_YARDS")
    assert (out["forward_prediction_n"], out["forward_settled_n"]) == (1, 1)
    assert out["chronology_quarantined"] == EXPECTED


def test_learning_capture_skips_quarantined_rows():
    db = _ledger()
    out = capture_settled_prop_observations(db)
    (table, rows), = db.writes
    assert table == "wow_intelligence_observations"
    assert [row["source_prediction_id"] for row in rows] == ["valid"]
    assert (out["observation_n"], out["skipped_n"]) == (1, 4)
    assert capture_eligibility(_row(**INVALID[SCORED_AFTER_LOCK]), _outcome("valid"), kind="PROP") == \
        "IMMUTABLE_PREGAME_LOCK_UNVERIFIED"


def test_learning_reader_leaves_out_observations_already_copied_from_quarantined_rows():
    db = _ledger()
    capture_settled_prop_observations(db)
    template, = db.tables["wow_intelligence_observations"]
    polluted = [dict(template, observation_id=name, source_prediction_id=name) for name in (*INVALID, "deleted-source")]
    event = dict(template, observation_id="event", source_prediction_id="event", source_prediction_kind="EVENT")
    db.tables["wow_intelligence_observations"] += [*polluted, event]
    stored = len(db.tables["wow_intelligence_observations"])
    assert {row.source_prediction_id for row in load_observations(db)} == {"valid", "event"}
    assert len(db.tables["wow_intelligence_observations"]) == stored
