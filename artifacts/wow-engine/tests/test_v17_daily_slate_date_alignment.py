"""The Daily boundary must not accept a UTC-derived slate date.

The Daily request names a calendar day in ``requested_timezone``. A caller that
formats the date on a UTC host during the Central evening asks for tomorrow's
local day; discovery then opens the window at local midnight and every family
reconciles as an empty board. That is indistinguishable from "no games" in the
response, so the boundary refuses the exact UTC-derived signature and reports
every other disagreement without reinterpreting the request.

This is request plumbing: no probability, terminal label, or model semantics
change, and ``can_execute`` stays false.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from v17 import daily_snapshot_runtime as runtime
from v17.daily_snapshot_runtime import DailySnapshotRequest

# Monday 7:05 PM CT: already 2026-11-03 in UTC, still 2026-11-02 locally.
EVENING = datetime(2026, 11, 3, 0, 5, tzinfo=timezone.utc)


def test_midnight_crossing_utc_date_is_identified_as_utc_derived():
    alignment = runtime.evaluate_slate_date_alignment(
        "2026-11-03", "America/Chicago", now=EVENING
    )
    assert alignment["status"] == "UTC_DERIVED_DATE"
    assert alignment["caller_local_date"] == "2026-11-02"
    assert alignment["caller_utc_date"] == "2026-11-03"
    assert alignment["delta_days"] == 1
    assert alignment["code"] == runtime.SLATE_DATE_UTC_DERIVED
    assert alignment["can_execute"] is False


def test_the_caller_local_day_is_aligned_at_the_same_instant():
    alignment = runtime.evaluate_slate_date_alignment(
        "2026-11-02", "America/Chicago", now=EVENING
    )
    assert alignment["status"] == "ALIGNED"
    assert alignment["delta_days"] == 0
    assert "code" not in alignment


def test_explicit_future_and_historical_slates_are_reported_not_rejected():
    morning = datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc)
    ahead = runtime.evaluate_slate_date_alignment(
        "2026-11-03", "America/Chicago", now=morning
    )
    behind = runtime.evaluate_slate_date_alignment(
        "2026-10-22", "America/Chicago", now=morning
    )
    assert ahead["status"] == "AHEAD_OF_CALLER_LOCAL_DATE"
    assert ahead["delta_days"] == 1
    assert "code" not in ahead
    assert behind["status"] == "BEHIND_CALLER_LOCAL_DATE"
    assert behind["delta_days"] < 0
    assert "code" not in behind


def test_an_utc_caller_is_never_flagged():
    alignment = runtime.evaluate_slate_date_alignment(
        "2026-11-03", "UTC", now=EVENING
    )
    assert alignment["status"] == "ALIGNED"
    assert alignment["caller_local_date"] == "2026-11-03"


def test_invalid_timezone_and_invalid_date_are_typed_not_guessed():
    bad_zone = runtime.evaluate_slate_date_alignment(
        "2026-11-03", "Not/AZone", now=EVENING
    )
    bad_date = runtime.evaluate_slate_date_alignment(
        "11/03/2026", "America/Chicago", now=EVENING
    )
    assert bad_zone["status"] == "TIMEZONE_INVALID"
    assert bad_zone["caller_local_date"] is None
    assert bad_date["status"] == "REQUESTED_SLATE_DATE_INVALID"
    assert "code" not in bad_date


class _EmptyDB:
    """No canonical rows: the board is empty for reasons unrelated to the request."""

    def table(self, _name):
        raise RuntimeError("stop-after-slate-read")


def _fixed_clock(monkeypatch, instant):
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    monkeypatch.setattr(runtime, "datetime", _FixedDatetime)


def _run(lanes, slate_date, monkeypatch):
    monkeypatch.setattr(runtime.discovery_feed, "enabled", lambda: False)
    return runtime.run_daily_snapshot(
        DailySnapshotRequest(
            requested_slate_date=slate_date,
            requested_timezone="America/Chicago",
            lanes=lanes,
            response_mode="FULL",
        ),
        db=_EmptyDB(),
        market_api=None,
        event_api=None,
    )


def test_empty_board_from_a_utc_derived_date_is_diagnosed_not_silent(monkeypatch):
    _fixed_clock(monkeypatch, EVENING)
    result = _run(["MONEYLINE"], "2026-11-03", monkeypatch)

    # A future slate is a valid request, so the run is not refused...
    assert result["run_status"] != "RUN_INVALID_REQUEST"
    assert runtime.SLATE_DATE_UTC_DERIVED not in result["blockers"]
    # ...but the empty board names the date mismatch instead of reading as a
    # real no-game slate.
    assert result["slate_date_alignment"]["status"] == "UTC_DERIVED_DATE"
    assert result["slate_date_alignment"]["caller_local_date"] == "2026-11-02"
    assert result["empty_board_diagnosis"]["code"] == runtime.SLATE_DATE_UTC_DERIVED
    assert result["empty_board_diagnosis"]["requested_slate_date"] == "2026-11-03"
    assert result["rows"] == []
    assert result["reconciliation"]["rows_in"] == 0
    assert result["can_execute"] is False


def test_aligned_local_slate_is_not_diagnosed_as_a_date_mismatch(monkeypatch):
    _fixed_clock(monkeypatch, EVENING)
    result = _run(["MONEYLINE"], "2026-11-02", monkeypatch)

    assert result["slate_date_alignment"]["status"] == "ALIGNED"
    assert "empty_board_diagnosis" not in result
    assert result["can_execute"] is False
