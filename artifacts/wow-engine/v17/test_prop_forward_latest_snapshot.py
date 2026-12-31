"""Forward scoring must request the latest authoritative pregame snapshot.

score_prop rebinds a caller-selected snapshot to the unique latest exact-identity
observation. The NFL forward package then rejects a score whose snapshot id does
not match the requested id. Selecting the oldest snapshot therefore scores the
fitted model and still drops the immutable receipt.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import v17.fantasy_score_forward_cohort_runtime as fantasy_runtime
import v17.fantasy_score_forward_cohort_thesis_dedupe as fantasy_dedupe
import v17.prop_forward_cohort_runtime as mlb_runtime
import v17.prop_forward_cohort_thesis_dedupe as mlb_dedupe
import v17.prop_universal_forward_evidence as universal
import v17.prop_universal_forward_schema_repair as schema_repair
from v17.prop_forward_latest_snapshot import thesis_key as latest_thesis_key


NOW = datetime(2026, 12, 15, 10, 46, tzinfo=timezone.utc)
OLDER = "0e60f8f9-2a73-547b-a8cd-a04177fd7736"
LATEST = "0a397bb5-5a25-5d68-aa06-647581403652"


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, rows):
        self.rows = list(rows)
        self._limit = None
        self._orders = []
        self._range = None

    def select(self, *_args):
        return self

    def eq(self, field, value):
        self.rows = [row for row in self.rows if row.get(field) == value]
        return self

    def gt(self, field, value):
        self.rows = [row for row in self.rows if str(row.get(field) or "") > str(value)]
        return self

    def order(self, field, desc=False):
        self._orders.append((field, desc))
        return self

    def limit(self, value):
        self._limit = value
        return self

    def range(self, start, end):
        self._range = (start, end)
        return self

    def execute(self):
        rows = list(self.rows)
        for field, desc in reversed(self._orders):
            rows.sort(key=lambda row: str(row.get(field) or ""), reverse=desc)
        if self._limit is not None:
            rows = rows[: self._limit]
        if self._range is not None:
            rows = rows[self._range[0]: self._range[1] + 1]
        return _Result(rows)


class _Db:
    def __init__(self, rows):
        self.rows = rows

    def table(self, name):
        assert name == "wow_prop_evidence_snapshots"
        return _Query(self.rows)


def _row(snapshot_id, captured_at, **overrides):
    row = {
        "source_snapshot_id": snapshot_id,
        "captured_at": captured_at,
        "event_id": "2026_15_SF_LAC",
        "event_start_time": "2026-12-18T01:15:00+00:00",
        "sport": "NFL",
        "player": "Mike Evans",
        "stat_type": "ANYTIME_TD",
        "line": 0.5,
        "hydration_status": "PASS",
        "blockers": [],
    }
    row.update(overrides)
    return row


def _pair(**latest_overrides):
    return [
        _row(OLDER, "2026-12-15T06:15:57.777576+00:00"),
        _row(LATEST, "2026-12-15T10:15:57.199140+00:00", **latest_overrides),
    ]


def test_live_schema_selector_requests_the_latest_snapshot():
    selected = schema_repair._eligible_snapshots_live_schema(
        _Db(_pair()), sport="NFL", stat_type="ANYTIME_TD", limit=8, now=NOW,
    )
    assert [row["source_snapshot_id"] for row in selected] == [LATEST]


def test_universal_selector_requests_the_latest_snapshot():
    selected = universal._eligible_snapshots(
        _Db(_pair()), sport="NFL", stat_type="ANYTIME_TD", limit=8, now=NOW,
    )
    assert [row["source_snapshot_id"] for row in selected] == [LATEST]


def test_latest_blocked_snapshot_does_not_fall_back_to_an_older_pass():
    selected = schema_repair._eligible_snapshots_live_schema(
        _Db(_pair(blockers=["PLAYER_RULED_OUT"])),
        sport="NFL",
        stat_type="ANYTIME_TD",
        limit=8,
        now=NOW,
    )
    assert selected == []


def test_tied_latest_capture_times_are_not_scored():
    tied = "2026-12-15T10:15:57.199140+00:00"
    rows = [
        _row(OLDER, "2026-12-15T06:15:57.777576+00:00"),
        _row(LATEST, tied),
        _row("tied-latest", tied),
    ]
    selected = schema_repair._eligible_snapshots_live_schema(
        _Db(rows), sport="NFL", stat_type="ANYTIME_TD", limit=8, now=NOW,
    )
    assert selected == []


def test_snapshot_captured_at_or_after_kickoff_is_rejected():
    rows = [_row(LATEST, "2026-12-18T01:15:00+00:00")]
    selected = schema_repair._eligible_snapshots_live_schema(
        _Db(rows), sport="NFL", stat_type="ANYTIME_TD", limit=8, now=NOW,
    )
    assert selected == []


def test_nfl_package_accepts_a_score_of_the_latest_requested_snapshot():
    snapshot = schema_repair._eligible_snapshots_live_schema(
        _Db(_pair()), sport="NFL", stat_type="ANYTIME_TD", limit=8, now=NOW,
    )[0]
    scored_id = snapshot["source_snapshot_id"]
    model = {
        "source_snapshot_id": scored_id,
        "raw_model_probability": 0.41,
        "model_timestamp": NOW.isoformat(),
        "model_provider_identity": "WOW_PROP_FITTED_MODEL_V1",
        "model_family": "NFL_ATTD_ROLLING_FITTED_V1",
        "model_artifact_version": "NFL_ATTD_ROLLING_FITTED_V1_2026_09_20",
        "model_artifact_checksum": "a" * 64,
        "feature_schema_version": "NFL_PROP_FEATURES_V1",
        "calibration_version": "NFL_PROP_PLATT_HISTORICAL_REPLAY_V1",
    }
    payload, blockers = universal._prediction_payload(
        sport="NFL",
        stat_type="ANYTIME_TD",
        snapshot=snapshot,
        direction="MORE",
        scored={
            "prediction": model,
            "acquisition_evidence": {"evidence_snapshot_id": scored_id},
            "probability_publishable": True,
        },
        now=NOW,
    )
    assert blockers == ()
    assert payload is not None
    assert payload["source_snapshot_id"] == LATEST
    assert payload["raw_model_probability"] == 0.41
    assert payload.get("can_execute") is not True


def test_nfl_package_still_rejects_a_rebound_snapshot():
    snapshot = _row(OLDER, "2026-12-15T06:15:57.777576+00:00")
    model = {
        "source_snapshot_id": LATEST,
        "raw_model_probability": 0.41,
        "model_timestamp": NOW.isoformat(),
        "model_provider_identity": "WOW_PROP_FITTED_MODEL_V1",
        "model_family": "NFL_ATTD_ROLLING_FITTED_V1",
        "model_artifact_version": "NFL_ATTD_ROLLING_FITTED_V1_2026_09_20",
        "model_artifact_checksum": "a" * 64,
    }
    payload, blockers = universal._prediction_payload(
        sport="NFL",
        stat_type="ANYTIME_TD",
        snapshot=snapshot,
        direction="MORE",
        scored={
            "prediction": model,
            "acquisition_evidence": {"evidence_snapshot_id": LATEST},
        },
        now=NOW,
    )
    assert payload is None
    assert blockers == ("NFL_FORWARD_SCORED_SNAPSHOT_MISMATCH",)


def test_mlb_cohort_selector_requests_the_latest_snapshot():
    rows = [
        _row("mlb-old", (NOW - timedelta(minutes=40)).isoformat(), sport="MLB", player="Pitcher",
             stat_type="PITCHER_STRIKEOUTS", line=5.5, event_id="MLB:1",
             event_start_time=(NOW + timedelta(hours=3)).isoformat()),
        _row("mlb-new", (NOW - timedelta(minutes=5)).isoformat(), sport="MLB", player="Pitcher",
             stat_type="PITCHER_STRIKEOUTS", line=5.5, event_id="MLB:1",
             event_start_time=(NOW + timedelta(hours=3)).isoformat()),
    ]
    selected = mlb_dedupe._eligible_snapshots(_Db(rows), 8, now=NOW)
    assert [row["source_snapshot_id"] for row in selected] == ["mlb-new"]
    base = mlb_runtime._eligible_snapshots(_Db(rows), 8, now=NOW)
    assert [row["source_snapshot_id"] for row in base] == ["mlb-new"]


def test_fantasy_selector_requests_the_latest_snapshot():
    rows = [
        _row("fs-old", (NOW - timedelta(minutes=40)).isoformat(), sport="NBA", player="Player A",
             stat_type="FANTASY_SCORE", line=30.5, event_id="NBA:1",
             event_start_time=(NOW + timedelta(hours=3)).isoformat()),
        _row("fs-new", (NOW - timedelta(minutes=5)).isoformat(), sport="NBA", player="Player A",
             stat_type="FANTASY_SCORE", line=30.5, event_id="NBA:1",
             event_start_time=(NOW + timedelta(hours=3)).isoformat()),
    ]
    selected = fantasy_dedupe._eligible_snapshots(
        _Db(rows), fantasy_runtime.LANE_SPECS["NBA"], 8, now=NOW,
    )
    assert [row["source_snapshot_id"] for row in selected] == ["fs-new"]


def _identity(line):
    return {
        "event_id": "2026_15_SF_LAC",
        "player": "Mike Evans",
        "stat_type": "ANYTIME_TD",
        "line": line,
    }


@pytest.mark.parametrize("line", ["NaN", "Infinity", "-Infinity", float("nan"), float("inf"), float("-inf")])
def test_thesis_key_rejects_non_finite_lines(line):
    assert latest_thesis_key(_identity(line)) is None
    assert universal.thesis_key(_identity(line)) is None
    assert mlb_dedupe.thesis_key(_identity(line)) is None
    assert fantasy_dedupe.thesis_key(_identity(line)) is None


@pytest.mark.parametrize("line, expected", [(0.5, "0.5"), ("0.50", "0.5"), ("30.500", "30.5")])
def test_thesis_key_keeps_normalized_finite_lines(line, expected):
    assert latest_thesis_key(_identity(line)) == ("2026_15_SF_LAC", "mike evans", "ANYTIME_TD", expected)
    assert universal.thesis_key(_identity(line))[-1] == expected
    assert mlb_dedupe.thesis_key(_identity(line))[-1] == expected
    assert fantasy_dedupe.thesis_key(_identity(line))[-1] == expected


def test_non_finite_line_does_not_consume_the_forward_selection_limit():
    rows = [
        _row("nan-line", "2026-12-15T10:15:57.199140+00:00", line="NaN", player="Invalid Line"),
        _row(LATEST, "2026-12-15T10:10:00+00:00"),
    ]
    selected = schema_repair._eligible_snapshots_live_schema(
        _Db(rows), sport="NFL", stat_type="ANYTIME_TD", limit=1, now=NOW,
    )
    assert [row["source_snapshot_id"] for row in selected] == [LATEST]


def test_selector_reads_past_the_first_page_and_ignores_a_row_repeated_across_pages(monkeypatch):
    monkeypatch.setattr(universal, "PAGE_SIZE", 2)
    old = _row("oldest", "2026-12-14T00:00:00+00:00", player="Oldest")
    rows = [_row(f"n{i}", f"2026-12-15T0{i}:00:00+00:00", player=f"New {i}") for i in range(5)] + [old]
    for select in (schema_repair._eligible_snapshots_live_schema, universal._eligible_snapshots):
        # An insert between page reads can shift one row onto both pages.
        got = select(_Db(rows + [dict(rows[0])]), sport="NFL", stat_type="ANYTIME_TD", limit=None, now=NOW)
        assert [r["source_snapshot_id"] for r in got] == ["oldest", "n0", "n1", "n2", "n3", "n4"]
