"""Fail-closed settlement availability, final as-of binding, and duplicate-event guards."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from v17.chunk2_multisport.registered_sports_inventory import _extract_chronological_replay_rows
from v17.nba_chunk2 import chronological_validator as cv
from v17.nba_chunk2.chronological_validator import ChronologicalValidationError


def test_chunk3_settlement_and_duplicate_event_guards_fail_closed() -> None:
    assert cv.assert_settlement_available(
        {"official_event_id": "evt-1", "outcome": "HOME"}
    ) == "HOME"
    with pytest.raises(ChronologicalValidationError) as missing_id:
        cv.assert_settlement_available({"official_event_id": "", "outcome": "HOME"})
    assert missing_id.value.code == "SETTLEMENT_EVENT_IDENTITY_MISSING"
    with pytest.raises(ChronologicalValidationError) as unsettled:
        cv.assert_settlement_available({"official_event_id": "evt-1", "outcome": "PUSH"})
    assert unsettled.value.code == "SETTLEMENT_OUTCOME_UNAVAILABLE"

    cv.assert_unique_event_ids(["a", "b", "c"])
    with pytest.raises(ChronologicalValidationError) as dup:
        cv.assert_unique_event_ids(["a", "b", "a"])
    assert dup.value.code == "DUPLICATE_EVENT_IDENTITY"

    good = {
        "rows": [
            {
                "official_event_id": "1",
                "event_start_time_utc": "2026-01-01T18:00:00+00:00",
                "outcome": "HOME",
                "probabilities": {"HOME": 0.55, "AWAY": 0.45},
            },
            {
                "official_event_id": "2",
                "event_start_time_utc": "2026-01-02T18:00:00+00:00",
                "outcome": "AWAY",
                "probabilities": {"HOME": 0.40, "AWAY": 0.60},
            },
        ]
    }
    parsed = _extract_chronological_replay_rows(good)
    assert [row["official_event_id"] for row in parsed] == ["1", "2"]
    assert all(row["settlement_final_available_at_utc"] is None for row in parsed)

    with pytest.raises(ChronologicalValidationError) as extract_dup:
        _extract_chronological_replay_rows(
            {"rows": [good["rows"][0], {**good["rows"][1], "official_event_id": "1"}]}
        )
    assert extract_dup.value.code == "DUPLICATE_EVENT_IDENTITY"

    with pytest.raises(ChronologicalValidationError) as extract_unset:
        _extract_chronological_replay_rows(
            {
                "rows": [
                    {
                        "official_event_id": "9",
                        "event_start_time_utc": "2026-01-03T18:00:00+00:00",
                        "outcome": "VOID",
                        "probabilities": {"HOME": 0.5, "AWAY": 0.5},
                    }
                ]
            }
        )
    assert extract_unset.value.code == "SETTLEMENT_OUTCOME_UNAVAILABLE"


def test_timely_final_passes_fold_as_of_binding() -> None:
    tip = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)
    final_at = tip + timedelta(hours=3)
    as_of = tip + timedelta(hours=12)
    row = {
        "official_event_id": "timely-1",
        "event_start_time_utc": tip.isoformat(),
        "settlement_final_available_at_utc": final_at.isoformat(),
        "outcome": "HOME",
    }
    assert cv.assert_settlement_final_known_by(row, as_of) == final_at
    eligible, held = cv.partition_rows_by_settlement_final_as_of([row], as_of)
    assert len(eligible) == 1 and held == []


def test_earlier_tip_late_final_is_held_at_fold_as_of() -> None:
    tip = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)
    as_of = tip + timedelta(hours=6)
    late_final = as_of + timedelta(hours=2)  # settled after fold as-of
    row = {
        "official_event_id": "late-1",
        "event_start_time_utc": tip.isoformat(),
        "settlement_final_available_at_utc": late_final.isoformat(),
        "outcome": "AWAY",
    }
    with pytest.raises(ChronologicalValidationError) as late:
        cv.assert_settlement_final_known_by(row, as_of)
    assert late.value.code == "SETTLEMENT_FINAL_NOT_YET_AVAILABLE"

    eligible, held = cv.partition_rows_by_settlement_final_as_of([row], as_of)
    assert eligible == []
    assert len(held) == 1
    assert held[0]["code"] == "SETTLEMENT_FINAL_NOT_YET_AVAILABLE"
    assert held[0]["official_event_id"] == "late-1"


def test_missing_settlement_final_timestamp_blocks_acceptance_binding() -> None:
    as_of = datetime(2026, 1, 2, tzinfo=timezone.utc)
    row = {
        "official_event_id": "no-final-ts",
        "event_start_time_utc": "2026-01-01T18:00:00+00:00",
        "outcome": "HOME",
    }
    with pytest.raises(ChronologicalValidationError) as missing:
        cv.assert_settlement_final_known_by(row, as_of)
    assert missing.value.code == "SETTLEMENT_FINAL_TIMESTAMP_MISSING"
    # Tip time must never substitute for settlement-final availability.
    assert cv.settlement_final_available_at(row) is None
