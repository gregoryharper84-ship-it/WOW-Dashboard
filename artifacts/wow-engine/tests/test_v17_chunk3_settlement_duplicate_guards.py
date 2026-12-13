"""Fail-closed settlement availability and duplicate-event guards for Chunk 3."""
from __future__ import annotations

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
