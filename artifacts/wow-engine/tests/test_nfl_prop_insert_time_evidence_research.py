"""Research rule for #491: insert time as pregame proof. Fails closed, unwired."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

ENGINE = Path(__file__).resolve().parents[1]
for path in (ENGINE, ENGINE / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import nfl_prop_insert_time_evidence_research as research  # noqa: E402
from v17.prop_evidence_chronology import SCORED_AFTER_LOCK, quarantine_reasons  # noqa: E402

NAME = "nfl_prop_insert_time_evidence_research"
REPORT = ENGINE / "data" / "nfl_prop_insert_time_evidence" / "report.json"
WITNESSES = [
    {"xid": "90", "created_at": "2026-12-13T16:00:00+00:00"},
    {"xid": "110", "created_at": "2026-12-13T17:10:00+00:00"},
    {"xid": "200", "created_at": "2026-12-13T18:30:00+00:00"},
]


def _row(**changes):
    # The quarantined shape: the run-start lock is earlier than the score.
    row = {
        "prediction_id": "p1", "source_snapshot_id": "s1", "prediction_xid": "100",
        "captured_at": "2026-12-13T16:30:00+00:00", "locked_at": "2026-12-13T16:59:00+00:00",
        "model_timestamp": "2026-12-13T17:00:00+00:00", "created_at": "2026-12-13T17:00:03+00:00",
        "event_start_time": "2026-12-13T18:00:00+00:00",
        "snapshot_event_start_time": "2026-12-13T18:00:00+00:00",
    }
    return {**row, **changes}


def _proposed(row, witnesses=WITNESSES):
    return research.proposed_rule(row, research.WitnessIndex(witnesses))


def test_quarantined_shape_fails_live_rule_and_passes_proposed_rule():
    assert research.live_rule(_row()) == SCORED_AFTER_LOCK
    assert _proposed(_row()) is None


@pytest.mark.parametrize("changes, reason", [
    ({"created_at": "2026-12-13T18:00:00+00:00"}, research.INSERT_NOT_PREGAME),
    ({"created_at": "2026-12-13T16:59:59+00:00"}, research.SCORED_AFTER_INSERT),
    ({"captured_at": "2026-12-13T17:00:01+00:00"}, research.SCORED_BEFORE_CAPTURE),
    ({"captured_at": None}, research.CAPTURE_UNPROVEN),
    ({"created_at": None}, research.CREATED_UNPROVEN),
    ({"created_at": "2026-12-13T17:00:03"}, research.CREATED_UNPROVEN),
    ({"snapshot_event_start_time": "2026-12-13T18:05:00+00:00"}, research.KICKOFF_MISMATCH),
    ({"snapshot_event_start_time": None}, research.KICKOFF_MISMATCH),
    ({"prediction_xid": None}, research.ORDER_UNPROVEN),
])
def test_unproven_rows_stay_out(changes, reason):
    assert _proposed(_row(**changes)) == reason


def test_backdated_insert_time_is_caught_by_transaction_order():
    # Written after kickoff with a pregame created_at typed in by hand.
    assert _proposed(_row(prediction_xid="150")) == research.ORDER_UNPROVEN


def test_no_later_transaction_means_unproven():
    assert _proposed(_row(prediction_xid="500")) == research.ORDER_UNPROVEN


def test_updated_witness_cannot_vouch_for_a_late_row():
    # An UPDATE leaves the old created_at on a row that now has a high id.
    updated = {"xid": "250", "created_at": "2026-12-13T12:00:00+00:00"}
    index = research.WitnessIndex([*WITNESSES, updated])
    assert index.dropped == 1
    assert research.proposed_rule(_row(prediction_xid="210"), index) == research.ORDER_UNPROVEN


def test_live_rule_copy_agrees_with_the_deployed_rule():
    class Db:
        def __init__(self, captured):
            self.data = [{"source_snapshot_id": "s1", "captured_at": captured}]

        def __getattr__(self, _name):
            return lambda *args, **kwargs: self

    for row in (_row(), _row(locked_at="2026-12-13T17:00:02+00:00"),
                _row(locked_at="2026-12-13T18:00:00+00:00"),
                _row(locked_at="2026-12-13T17:00:02+00:00", captured_at="2026-12-13T17:00:01+00:00"),
                _row(locked_at="2026-12-13T17:00:02+00:00", captured_at=None)):
        assert research.live_rule(row) == quarantine_reasons(Db(row["captured_at"]), [row]).get("p1")


def test_leakage_check_reports_the_games_own_result():
    games = [{"game_id": f"2026_{w:02d}_A_B", "date": f"2026-10-{w:02d}T17:00:00+00:00", "opportunity": 5.0}
             for w in range(1, 11)]
    payload = {
        "model_kind": "BERNOULLI_LOGISTIC_BLEND_V1", "feature_names": list(research.adapter.FEATURE_NAMES),
        "feature_mean": [0.0] * 6, "feature_scale": [1.0] * 6, "coef": [0.1] * 6, "intercept": -1.0,
        "blend_weight_fitted": 0.9, "max_abs_z_for_coverage": 6.0,
    }
    snapshot = {"source_timestamps": {}, "game_log": [0.0] * 9 + [1.0], "box_score_log": games}
    row = _row(event_id="2026_14_C_D", player="P", stat_type="ANYTIME_TD", line=0.5, direction="MORE",
               snapshot_xid="80", outcome_xid="300", outcome_created_at="2026-12-14T05:00:00+00:00",
               model_artifact_version="V1", model_artifact_checksum="c")
    row["raw_model_probability"] = research.replay_probability(row, snapshot, payload)
    artifacts = {"V1": {"created_at": "2026-09-20T00:00:00+00:00", "artifact_checksum": "c", "artifact_payload": payload}}
    clean = research.leakage([row], {"s1": snapshot}, artifacts)["violations"]
    assert set(clean.values()) == {0}
    leaked = {**snapshot, "box_score_log": games[1:] + [
        {"game_id": "2026_14_C_D", "date": "2026-12-13T18:00:00+00:00", "opportunity": 9.0}]}
    dirty = research.leakage([row], {"s1": leaked}, artifacts)["violations"]
    assert {k for k, v in dirty.items() if v} == {
        "own_game_in_history", "game_not_from_an_earlier_week",
        "game_dated_at_or_after_capture", "score_not_reproduced_from_snapshot"}


def test_report_reconciles_and_claims_no_eligibility():
    report = json.loads(REPORT.read_text())
    for counts in report["settled_props"].values():
        assert counts["settled_props"] == sum(v for k, v in counts.items() if k != "settled_props")
    markets = [v for k, v in report["settled_props"].items() if k != "ALL"]
    assert sum(m["settled_props"] for m in markets) == report["settled_props"]["ALL"]["settled_props"] == 1349
    assert report["eligibility_changed"] is report["certification_performed"] is report["can_execute"] is False


def test_nothing_in_the_runtime_uses_this_research():
    users = {p.relative_to(ENGINE).as_posix() for p in ENGINE.rglob("*.py") if NAME in p.read_text(errors="ignore")}
    assert users <= {f"scripts/{NAME}.py", f"tests/test_{NAME}.py"}


def test_forward_writers_leave_insert_time_to_the_database():
    for name in ("prop_forward_cohort_runtime", "prop_universal_forward_evidence", "prop_forward_lock"):
        assert "created_at" not in (ENGINE / "v17" / f"{name}.py").read_text(), name


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
