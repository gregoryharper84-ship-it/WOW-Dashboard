"""Pregame capture semantics for NFL immutable evidence acquisition."""
from datetime import datetime, timezone

import pytest

import nfl_prop_auto_hydration as nfl


def test_old_board_capture_is_provenance_not_new_retrieval_time() -> None:
    board_capture = "2026-12-22T22:38:54.791526Z"
    retrieval = datetime(2026, 12, 22, 23, 7, 0, tzinfo=timezone.utc)
    event_start, captured, input_capture = nfl._capture_times(
        event_start_time="2026-12-25T01:15:00Z",
        now=retrieval,
        source_capture_timestamp=board_capture,
        source_label="NORMALIZED_PICK_REQUEST",
    )

    assert event_start.isoformat() == "2026-12-25T01:15:00+00:00"
    assert captured == retrieval
    assert input_capture.isoformat() == "2026-12-22T22:38:54.791526+00:00"
    assert captured != input_capture


def test_actual_post_kickoff_retrieval_fails_even_with_old_board_timestamp() -> None:
    with pytest.raises(nfl.NFLPropHydrationError) as exc_info:
        nfl._capture_times(
            event_start_time="2026-12-22T23:00:00Z",
            now=datetime(2026, 12, 22, 23, 1, tzinfo=timezone.utc),
            source_capture_timestamp="2026-12-22T22:00:00Z",
            source_label="NORMALIZED_PICK_REQUEST",
        )

    assert exc_info.value.code == "EVENT_ALREADY_STARTED"


def test_post_kickoff_board_capture_fails_even_if_retrieval_clock_is_earlier() -> None:
    with pytest.raises(nfl.NFLPropHydrationError) as exc_info:
        nfl._capture_times(
            event_start_time="2026-12-22T23:00:00Z",
            now=datetime(2026, 12, 22, 22, 59, tzinfo=timezone.utc),
            source_capture_timestamp="2026-12-22T23:01:00Z",
            source_label="NORMALIZED_PICK_REQUEST",
        )

    assert exc_info.value.code == "SOURCE_CAPTURE_AFTER_EVENT_START"


def test_identical_clock_and_board_timestamp_are_not_silently_rewritten() -> None:
    same = "2026-12-22T22:38:54.791526Z"
    _, captured, input_capture = nfl._capture_times(
        event_start_time="2026-12-25T01:15:00Z",
        now=datetime.fromisoformat(same.replace("Z", "+00:00")),
        source_capture_timestamp=same,
        source_label="NORMALIZED_PICK_REQUEST",
    )

    assert captured == input_capture


def test_naive_trusted_clock_is_rejected() -> None:
    with pytest.raises(nfl.NFLPropHydrationError) as exc_info:
        nfl._capture_times(
            event_start_time="2026-12-25T01:15:00Z",
            now=datetime(2026, 12, 22, 23, 7),
            source_capture_timestamp="2026-12-22T22:38:54Z",
            source_label="NORMALIZED_PICK_REQUEST",
        )

    assert exc_info.value.code == "PROP_CAPTURE_CLOCK_INVALID"
