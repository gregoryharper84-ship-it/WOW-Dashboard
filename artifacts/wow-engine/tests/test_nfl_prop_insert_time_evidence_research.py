"""Research for #491: support for quarantined NFL props. Fails closed, unwired."""
from __future__ import annotations

import csv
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


def test_two_runs_sharing_market_and_start_are_merged_so_next_row_is_not_support():
    # Review comment 8258266538: the stored columns cannot tell these runs apart.
    # Run B's row becomes run A's "next row", though A may not have finished.
    run_a = _row(prediction_id="a1", prediction_xid="100", player="A", event_id="e", line=10.5)
    run_b = _row(prediction_id="b1", prediction_xid="101", player="B", event_id="e", line=20.5,
                 created_at="2026-12-13T17:00:04+00:00")
    assert research.following_rows([run_a, run_b])["a1"]["prediction_id"] == "b1"
    assert research.next_row(run_a, run_b)
    lines = research.origins([{**run_a, "actual_stat": 1, "settlement_timestamp": "x"}], [], _evidence())
    assert [line["origin"] for line in lines] == [research.NO_RECEIPT]


def test_mixed_runs_are_detected_when_they_interleave_or_repeat():
    def row(pid, xid, player, side):
        return _row(prediction_id=pid, prediction_xid=xid, player=player, direction=side, event_id="e", line=1.5)

    one_run = [row("1", "1", "A", "MORE"), row("2", "2", "A", "LESS"), row("3", "3", "B", "MORE"), row("4", "4", "B", "LESS")]
    mixed = [row("1", "1", "A", "MORE"), row("3", "2", "B", "MORE"), row("2", "3", "A", "LESS"), row("4", "4", "B", "LESS")]
    assert research.run_contamination(one_run)["groups_with_more_and_less_apart"] == 0
    assert research.run_contamination(mixed)["groups_with_more_and_less_apart"] == 1
    assert research.run_contamination([*one_run, row("5", "5", "A", "MORE")])["groups_repeating_a_prop_and_side"] == 1


JOB = {"run_id": 1, "job_id": 2, "started_at": "2026-12-20T16:58:00Z", "completed_at": "2026-12-20T17:05:00Z"}


def _evidence(jobs=(JOB,), requests=(), labels=(research.DISCOVERY_LABEL,)):
    return research.OriginEvidence(list(jobs), list(requests), {"s1": {"source_timestamps": dict.fromkeys(labels, "x")}})


def _late(row, **changes):
    moved = {k: v.replace("2026-12-13", "2026-12-20") if isinstance(v, str) else v for k, v in row.items()}
    return {**moved, "player": "Pat Doe Jr.", **changes}


def test_origin_is_corroborated_only_when_every_check_passes():
    assert _evidence().classify(_late(_row()), _late(_receipt())) == research.CORROBORATED


@pytest.mark.parametrize("evidence, receipt, origin", [
    ({"requests": [{"prediction_id": "d1"}]}, {}, "OTHER_REQUEST_RECORDED"),
    ({}, {"created_at": "2026-12-20T16:00:00+00:00"}, "UNKNOWN_RECEIPT_OLDER_THAN_RUN"),
    ({"jobs": []}, {}, "UNKNOWN_NO_SINGLE_COLLECTOR_JOB"),
    ({"jobs": [JOB, {**JOB, "job_id": 3}]}, {}, "UNKNOWN_NO_SINGLE_COLLECTOR_JOB"),
    ({"jobs": [{**JOB, "completed_at": "2026-12-20T17:00:01Z"}]}, {}, "UNKNOWN_NO_SINGLE_COLLECTOR_JOB"),
    ({"labels": ["INPUT_CAPTURE_NORMALIZED:KALSHI"]}, {}, "UNKNOWN_CANDIDATE_NOT_FROM_SLATE_DISCOVERY"),
    ({"requests": [{"source_snapshot_id": "s1"}]}, {}, "UNKNOWN_SNAPSHOT_IN_A_PERSON_REQUEST"),
    ({"requests": [{"player": "PAT DOE JR", "run_created_at": "2026-12-19T00:00:00+00:00"}]}, {},
     "UNKNOWN_PLAYER_REQUESTED_EARLIER"),
])
def test_any_missing_or_conflicting_record_keeps_the_origin_unproven(evidence, receipt, origin):
    assert _evidence(**evidence).classify(_late(_row()), _late(_receipt(), **receipt)) == origin


def test_receipts_older_than_the_request_logs_stay_unknown():
    job = {**JOB, "started_at": "2026-12-13T16:58:00Z", "completed_at": "2026-12-13T17:05:00Z"}
    row, receipt = _row(player="Pat Doe"), _receipt(player="Pat Doe")
    assert _evidence(jobs=[job]).classify(row, receipt) == "UNKNOWN_BEFORE_REQUEST_LOGS"


def test_current_code_saves_the_receipt_before_the_collector_row():
    for name, check in research.CODE_CHECKS.items():
        assert research.saves_in_order((ENGINE / name.replace("__", "/")).read_text(), *check), name


@pytest.mark.parametrize("source", [
    "def run():\n    save()\n    score()\n",
    "async def run():\n    score()\n    save()\n",
    "def run():\n    pool.submit(score)\n    score()\n    save()\n",
    "def run():\n    save()\n",
    "def other():\n    score()\n    save()\n",
])
def test_code_check_rejects_other_orders(source):
    assert research.saves_in_order("def run():\n    score()\n    save()\n", "run", "score", "save")
    assert not research.saves_in_order(source, "run", "score", "save")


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
    props = report["settled_props"]
    for counts in props.values():
        assert counts["settled_props"] == sum(v for k, v in counts.items() if k != "settled_props")
    assert sum(c["settled_props"] for m, c in props.items() if m != "ALL") == props["ALL"]["settled_props"] == 1349
    with REPORT.with_name("origins.csv").open(newline="") as handle:
        lines = list(csv.DictReader(handle))
    assert len(lines) == len({line["prediction_id"] for line in lines}) == 1349 - props["ALL"]["PASSES_LIVE_RULE"]
    for line in lines:
        if line["origin"] == research.CORROBORATED:
            assert line["receipt_id"] and line["actions_job_id"]
    assert all(version["saves_in_order"] for version in report["code_versions"])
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
