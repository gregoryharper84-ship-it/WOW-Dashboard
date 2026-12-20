"""Regression: global Daily caps must not masquerade as sport coverage."""
from v17.daily_snapshot_runtime import _lane_reconciliation
from v17.daily_response_contract import compact_response


def manifest(sport, count):
    return [{"sport": sport, "source_snapshot_id": f"{sport}-{i}"} for i in range(count)]


def terminal(row, status="COMPLETED"):
    return {"lane": "PROPS", "identity": row, "row_status": status,
            "terminal": True, "can_execute": False}


def test_global_limit_exposes_wholly_unscored_sport():
    candidates = manifest("NFL", 12) + manifest("NBA", 3)
    lane = _lane_reconciliation(
        [terminal(r) for r in candidates[:12]], "PROPS",
        canonical_manifest=candidates, requested_limit=12,
        canonical_read_complete=True,
    )
    coverage = lane["canonical_sport_coverage"]
    assert coverage["status"] == "PARTIAL_ROW_LIMIT"
    assert coverage["full_board_claim_allowed"] is False
    assert coverage["by_sport"]["NBA"]["eligible_rows"] == 3
    assert coverage["by_sport"]["NBA"]["scored_rows"] == 0
    assert coverage["by_sport"]["NBA"]["unscored_rows"] == 3
    assert coverage["by_sport"]["NFL"]["unscored_rows"] == 0
    assert coverage["balanced"] is True
    compact = compact_response({"run_id": "test", "rows": [],
                                "lane_reconciliation": {"PROPS": lane}},
                               detail_available=False)
    assert compact["lane_reconciliation"]["PROPS"]["canonical_sport_coverage"] == coverage


def test_accounted_canonical_rows_do_not_prove_full_market_board():
    candidates = manifest("NBA", 2)
    lane = _lane_reconciliation(
        [terminal(candidates[0]), terminal(candidates[1], "HELD")],
        "PROPS", canonical_manifest=candidates, requested_limit=12,
        canonical_read_complete=True,
    )
    coverage = lane["canonical_sport_coverage"]
    assert coverage["status"] == "CANONICAL_ELIGIBLE_ROWS_ACCOUNTED"
    assert coverage["full_board_claim_allowed"] is False
    assert coverage["by_sport"]["NBA"]["held_rows"] == 1


def test_incomplete_read_or_invalid_terminal_fails_closed():
    candidates = manifest("MLB", 1)
    for read_complete, status in [(False, "COMPLETED"), (True, "UNKNOWN")]:
        coverage = _lane_reconciliation(
            [terminal(candidates[0], status)], "PROPS",
            canonical_manifest=candidates, requested_limit=12,
            canonical_read_complete=read_complete,
        )["canonical_sport_coverage"]
        assert coverage["status"] == "INCOMPLETE_ACCOUNTING"
        assert coverage["full_board_claim_allowed"] is False


def test_zero_limit_is_not_zero_discovery():
    candidates = manifest("WNBA", 2)
    coverage = _lane_reconciliation(
        [], "PROPS", canonical_manifest=candidates, requested_limit=0,
        canonical_read_complete=True,
    )["canonical_sport_coverage"]
    assert coverage["status"] == "PARTIAL_ROW_LIMIT"
    assert coverage["by_sport"]["WNBA"]["unscored_rows"] == 2


def test_missing_selected_row_and_duplicate_terminal_are_not_cap_holds():
    candidates = manifest("NFL", 2) + manifest("NBA", 1)
    for rows in (
        [terminal(candidates[0])],
        [terminal(candidates[0]), terminal(candidates[0])],
        [terminal(candidates[0]), terminal(candidates[2])],
    ):
        coverage = _lane_reconciliation(
            rows, "PROPS", canonical_manifest=candidates, requested_limit=2,
            canonical_read_complete=True,
        )["canonical_sport_coverage"]
        assert coverage["status"] == "INCOMPLETE_ACCOUNTING"
        assert coverage["balanced"] is False
