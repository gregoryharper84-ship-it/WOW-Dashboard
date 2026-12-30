"""Direct predictions settle as receipts, behind forward evidence, and teach nothing."""
from datetime import timedelta

import pytest

import v17.wnba_composite_settlement_overlay  # noqa: F401 - production overlay order
import v17.nfl_prop_settlement_overlay  # noqa: F401 - production overlay order
import v17.prop_certification_runtime as certification
import v17.prop_exact_route_settlement as settlement
import v17.prop_exact_route_settlement_scope_guard as guard
from v17.nfl_atd_historical_grade_packet import PINNED
from v17.test_nfl_prop_exact_route_settlement import (
    CANONICAL_GAME_ID, _get_factory, _snapshot as _role_snapshot,
)
from v17.test_prop_evidence_chronology import ARTIFACT, CAPTURED, INVALID, NOW, START, _Db, _row

ROUTE = "NFL:RECEIVING_YARDS"
OFFICIAL_YARDS = 64.0


def _direct(prediction_id, **changes):
    return _row(prediction_id, **{
        "evidence_source_kind": None, "player": "Test Player", "event_id": CANONICAL_GAME_ID, "line": 9.5, **changes})


def _forward(prediction_id, **changes):
    return _direct(prediction_id, evidence_source_kind="IMMUTABLE_PREGAME_SETTLED", **changes)


def _db(*rows):
    return _Db(
        wow_predictions=list(rows), wow_outcomes=[], wow_prop_fitted_model_artifacts=[ARTIFACT],
        wow_prop_evidence_snapshots=[
            {**_role_snapshot(), "source_snapshot_id": "snapshot", "captured_at": CAPTURED.isoformat()}],
    )


def _settle(db, *, routes=(ROUTE,), limit=60):
    return settlement.run_exact_route_settlement(
        settlement.ExactRouteSettlementRequest(routes=list(routes), limit=limit),
        db=db, http_get=_get_factory(), now=NOW)


def test_both_directions_settle_from_the_official_stat_and_only_once():
    db = _db(_direct("more"), _direct("less", direction="LESS"), _direct("push", line=OFFICIAL_YARDS))
    out = _settle(db)
    stored = {row["prediction_id"]: row for row in db.tables["wow_outcomes"]}
    assert {key: (row["official_result"], row["hit"], row["push"]) for key, row in stored.items()} == {
        "more": ("HIT", True, False), "less": ("MISS", False, False), "push": ("PUSH", None, True)}
    assert {row["actual_stat"] for row in stored.values()} == {OFFICIAL_YARDS}
    assert (out["forward_evidence_predictions_eligible"], out["direct_predictions_eligible"]) == (0, 3)
    assert out["direct_predictions_are_calibration_evidence"] is False and out["can_execute"] is False

    assert _settle(db)["pending_predictions_considered"] == 0
    assert len(db.tables["wow_outcomes"]) == 3


def test_settled_direct_prediction_is_not_certification_evidence():
    db = _db(_forward("forward"), _direct("direct", line=20.5))
    assert _settle(db)["settled_or_voided"] == 2
    row, = certification.run_prop_certification_audit(
        certification.PropCertificationAuditRequest(routes=[ROUTE]), db=db)["artifact_rows"]
    assert (row["independent_settled_thesis_n"], row["direct_prediction_excluded_n"]) == (1, 1)


def test_direct_backlog_never_takes_a_forward_place_in_the_batch():
    older = START - timedelta(hours=30)
    clocks = {"event_start_time": older, "locked_at": older - timedelta(minutes=1),
              "model_timestamp": older - timedelta(minutes=2)}
    db = _db(*(_direct(f"direct-{i}", line=i + 0.5, **clocks) for i in range(3)), _forward("forward"))
    db.tables["wow_prop_evidence_snapshots"][0]["captured_at"] = (older - timedelta(hours=1)).isoformat()
    assert [row["prediction_id"] for row in _settle(db, limit=1)["results"]] == ["forward"]


def test_forward_row_with_no_official_stat_does_not_block_direct_rows():
    db = _db(_forward("absent", player="Nobody Listed"), _direct("direct"))
    assert [row["prediction_id"] for row in _settle(db, limit=1)["results"]] == ["direct"]


@pytest.mark.parametrize("reason", sorted(INVALID))
def test_direct_prediction_that_breaks_the_chronology_rule_never_settles(reason):
    db = _db(_direct("direct", **INVALID[reason]))
    assert _settle(db)["pending_predictions_considered"] == 0
    assert db.tables["wow_outcomes"] == []


def test_receipts_under_the_official_document_check_are_left_alone():
    db = _db(*(_direct(key, stat_type="ANYTIME_TD", line=0.5) for key in [*PINNED, "other"]))
    out = _settle(db, routes=["NFL:ANYTIME_TD"])
    assert [row["prediction_id"] for row in out["results"]] == ["other"]


def test_forward_rows_come_first_from_the_shared_selector():
    db = _db(_direct("a-direct"), _forward("z-forward"))
    rows = guard._eligible_predictions(db, requested_routes={("NFL", "RECEIVING_YARDS")}, now=NOW)
    assert [row["prediction_id"] for row in rows] == ["z-forward", "a-direct"]
