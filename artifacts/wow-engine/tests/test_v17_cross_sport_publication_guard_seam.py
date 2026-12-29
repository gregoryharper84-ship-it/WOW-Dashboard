"""Incident #1806: the cross-sport Daily terminal builder applies the
official-publication guard, so a COMPLETED row never carries unproven
publication. The guard can only depublish/hold, never upgrade."""
from __future__ import annotations

import copy

import pytest

from v17 import daily_snapshot_runtime as daily

PROBS = {"calibrated_home_probability": 0.61, "selected_calibrated_lower_bound": 0.55}


def _scan_row(detail: dict, *, bucket=None, rank=True, publishable=True) -> dict:
    return {
        "official_event_id": "evt-1",
        "sport": "NBA",
        "commence_time_utc": "2026-12-18T23:00:00+00:00",
        "home_team": "H",
        "away_team": "A",
        "bucket": bucket or daily.discovery.MODEL_COMPLETED,
        "rank_eligible": rank,
        "probability_publishable": publishable,
        "detail": detail,
    }


def test_unproven_completed_row_is_held_and_depublished():
    detail = {**PROBS, "can_execute": False, "probability_publishable": True, "rank_eligible": True}
    before = copy.deepcopy(detail)
    (row,) = daily._build_cross_sport_terminal_rows([_scan_row(detail)], set())
    assert row["row_status"] == "HELD"
    res = row["result"]
    assert res["probability_publishable"] is False
    assert res["rank_eligible"] is False
    assert res["official_publication_guard"]["official_publication_allowed"] is False
    assert res["prepublication_claim"] == {"probability_publishable": True, "rank_eligible": True}
    assert res["calibrated_home_probability"] == before["calibrated_home_probability"]
    assert res["selected_calibrated_lower_bound"] == before["selected_calibrated_lower_bound"]
    assert res["can_execute"] is False


@pytest.mark.parametrize(
    "hard,extra",
    [("REJECTED", {"pick_rejected": True}), ("PURGED", {"terminal_label": "SLATE_PURGE"})],
)
def test_hard_terminal_keeps_priority_over_hold(hard, extra):
    detail = {**PROBS, "can_execute": False, **extra}
    (row,) = daily._build_cross_sport_terminal_rows([_scan_row(detail)], set())
    assert row["row_status"] == hard


@pytest.mark.parametrize(
    "code",
    ["MODEL_UNAVAILABLE", "MODEL_SCORER_FAILED", "MODEL_INPUTS_INSUFFICIENT", "MODEL_OUTPUT_INVALID"],
)
def test_typed_failures_pass_through_unchanged(code):
    detail = {"code": code, "can_execute": False}
    scan = _scan_row(detail, bucket="OTHER_GOVERNED_HOLD", rank=False, publishable=False)
    (row,) = daily._build_cross_sport_terminal_rows([scan], set())
    assert row["row_status"] == "HELD"
    assert row["result"]["code"] == code
    assert "official_publication_guard" not in row["result"]


def test_guard_passing_row_stays_completed(monkeypatch):
    monkeypatch.setattr(
        daily,
        "evaluate_team_event_official_publication",
        lambda payload: {"official_publication_allowed": True},
    )
    detail = {**PROBS, "can_execute": False}
    (row,) = daily._build_cross_sport_terminal_rows([_scan_row(detail)], set())
    assert row["row_status"] == "COMPLETED"
    assert row["result"]["rank_eligible"] is True
    assert row["result"]["probability_publishable"] is True
    assert row["result"]["calibrated_home_probability"] == PROBS["calibrated_home_probability"]


def test_covered_events_skipped_and_rows_terminate_once():
    rows = daily._build_cross_sport_terminal_rows(
        [_scan_row({**PROBS, "can_execute": False}), {**_scan_row({}), "official_event_id": "evt-2"}],
        {"evt-2"},
    )
    assert len(rows) == 1
