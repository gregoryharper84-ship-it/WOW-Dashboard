"""Research for #491: support for quarantined NFL props. Fails closed, unwired."""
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

def _row(**changes):
    # The quarantined shape: the run-start lock is earlier than the score.
    row = {
        "prediction_id": "p1", "source_snapshot_id": "s1", "prediction_xid": "100",
        "stat_type": "RUSHING_YARDS", "direction": "MORE", "model_artifact_checksum": "c",
        "raw_model_probability": 0.41,
        "captured_at": "2026-12-13T16:30:00+00:00", "locked_at": "2026-12-13T16:59:00+00:00",
        "model_timestamp": "2026-12-13T17:00:00+00:00", "created_at": "2026-12-13T17:00:03+00:00",
        "event_start_time": "2026-12-13T18:00:00+00:00",
        "snapshot_event_start_time": "2026-12-13T18:00:00+00:00",
    }
    return {**row, **changes}


def _receipt(**changes):
    # Saved by the scoring call itself; the database stamps lock and insert alike.
    return _row(**{"prediction_id": "d1", "prediction_xid": "99", "locked_at": "2026-12-13T17:00:02+00:00",
                   "created_at": "2026-12-13T17:00:02+00:00", **changes})


def _next(**changes):
    return _row(**{"prediction_id": "p2", "prediction_xid": "102", "direction": "LESS",
                   "model_timestamp": "2026-12-13T17:00:08+00:00",
                   "created_at": "2026-12-13T17:00:09+00:00", **changes})


def test_quarantined_row_with_both_kinds_of_support():
    assert research.live_rule(_row()) == SCORED_AFTER_LOCK
    assert research.live_rule(_receipt()) is None
    assert research.direct_receipt(_row(), [_receipt()])
    assert research.next_row(_row(), _next())


def test_higher_transaction_id_that_started_pregame_is_not_proof():
    # Review comment 8257585595, reproduced on PostgreSQL 16. Kickoff 18:00.
    # The target begins 17:50 and first writes at 18:01, taking id 100. Another
    # transaction begins 17:55 and first writes at 18:02, taking id 110. Both
    # show a pregame created_at. The withdrawn rule passed this row.
    target = _row(prediction_xid="100", created_at="2026-12-13T17:50:00+00:00")
    other = {"xid": "110", "created_at": "2026-12-13T17:55:00+00:00"}
    assert int(other["xid"]) > int(target["prediction_xid"])
    assert other["created_at"] < target["event_start_time"]
    assert not research.direct_receipt(target, [])
    assert not research.next_row(target, research.following_rows([target]).get("p1"))
    assert not hasattr(research, "WitnessIndex")


@pytest.mark.parametrize("changes", [
    {"created_at": "2026-12-13T18:00:00+00:00"},
    {"created_at": "2026-12-13T16:59:59+00:00"},
    {"created_at": None},
    {"created_at": "2026-12-13T17:00:03"},
    {"captured_at": "2026-12-13T17:00:01+00:00"},
    {"captured_at": None},
    {"snapshot_event_start_time": "2026-12-13T18:05:00+00:00"},
    {"snapshot_event_start_time": None},
])
def test_rows_with_times_out_of_order_get_no_support(changes):
    late = _next(created_at="2026-12-13T17:59:00+00:00")
    assert not research.direct_receipt(_row(**changes), [_receipt()])
    assert not research.next_row(_row(**changes), late)


@pytest.mark.parametrize("changes", [
    {"source_snapshot_id": "other"},
    {"direction": "LESS"},
    {"model_artifact_checksum": "other"},
    {"model_artifact_checksum": None},
    {"model_timestamp": "2026-12-13T17:00:01+00:00"},
    {"raw_model_probability": 0.42},
    {"locked_at": "2026-12-13T16:59:00+00:00"},
    {"locked_at": "2026-12-13T18:00:00+00:00"},
    {"created_at": "2026-12-13T17:00:04+00:00"},
    {"prediction_xid": "101"},
    {"event_start_time": "2026-12-13T21:00:00+00:00", "snapshot_event_start_time": "2026-12-13T21:00:00+00:00"},
])
def test_receipt_must_be_the_same_score_saved_first_and_pass_the_live_rule(changes):
    assert not research.direct_receipt(_row(), [_receipt(**changes)])


@pytest.mark.parametrize("changes", [
    {"created_at": "2026-12-13T18:00:00+00:00"},
    {"created_at": "2026-12-13T17:00:03+00:00"},
    {"created_at": None},
    {"prediction_xid": "98"},
])
def test_next_row_must_begin_later_and_before_kickoff(changes):
    assert not research.next_row(_row(), _next(**changes))


def test_next_row_comes_only_from_the_same_run_and_market():
    rows = [_row(), _next(locked_at="2026-12-13T16:59:30+00:00"),
            _next(prediction_id="p3", stat_type="ANYTIME_TD"), _next(prediction_id="p4", prediction_xid="105")]
    assert research.following_rows(rows)["p1"]["prediction_id"] == "p4"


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
    row = _row(event_id="2026_14_C_D", player="P", stat_type="ANYTIME_TD", line=0.5,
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
    assert report["status"] == "SENSITIVITY_ANALYSIS_ONLY"
    assert report["eligibility_changed"] is report["certification_performed"] is report["can_execute"] is False


def test_nothing_in_the_runtime_uses_this_research():
    users = {p.relative_to(ENGINE).as_posix() for p in ENGINE.rglob("*.py") if NAME in p.read_text(errors="ignore")}
    assert users <= {f"scripts/{NAME}.py", f"tests/test_{NAME}.py"}


def test_forward_writers_leave_insert_time_to_the_database():
    for name in ("prop_forward_cohort_runtime", "prop_universal_forward_evidence", "prop_forward_lock"):
        assert "created_at" not in (ENGINE / "v17" / f"{name}.py").read_text(), name


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
