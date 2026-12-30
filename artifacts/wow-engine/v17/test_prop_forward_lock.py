"""A forward row is locked when it is saved, not when its collector run started."""
from datetime import datetime, timedelta, timezone

import pytest

from v17 import prop_forward_lock
from v17.fantasy_score_forward_cohort_runtime import (
    FantasyScoreForwardCohortRequest,
    run_fantasy_score_forward_cohort,
)
from v17.prop_evidence_chronology import quarantine_reasons
from v17.prop_forward_cohort_runtime import (
    PROVIDER,
    PropForwardCohortRequest,
    run_prop_forward_cohort,
)
from v17.prop_priority_lifecycle_runtime import run_pregame_forward_scoring
from v17.test_fantasy_score_forward_cohort_runtime import _candidate
from v17.test_prop_universal_forward_evidence import NOW, _Db, _Market, _Req, _snapshot

ROUTE = "NFL:RECEIVING_YARDS"
ARTIFACT = "WNBA_POINTS_MODEL_V1"


class _Clock:
    def __init__(self):
        self.now = NOW


@pytest.fixture
def clock(monkeypatch):
    value = _Clock()
    monkeypatch.setattr(prop_forward_lock, "lock_clock", lambda: value.now)
    return value


class _TimedMarket(_Market):
    """Each score finishes one minute after the previous one, then the save takes a second."""

    def __init__(self, clock, *, minutes=1, scored_offset=timedelta(0)):
        self.clock, self.minutes, self.scored_offset = clock, minutes, scored_offset

    def score_prop(self, req, identity):
        self.clock.now += timedelta(minutes=self.minutes)
        scored = super().score_prop(req, identity)
        scored["research_model_output"]["model_timestamp"] = (self.clock.now + self.scored_offset).isoformat()
        self.clock.now += timedelta(seconds=1)
        return scored


def _nfl(index, *, hours=2):
    return {**_snapshot(f"00000000-0000-0000-0000-00000000e{index:03d}"), "sport": "NFL",
            "event_id": "2026_16_TEST", "stat_type": "RECEIVING_YARDS", "player": f"Receiver {index}",
            "event_start_time": (NOW + timedelta(hours=hours)).isoformat()}


def _nfl_db(*snapshots):
    return _Db({
        "wow_prop_evidence_snapshots": list(snapshots), "wow_predictions": [], "wow_outcomes": [],
        "wow_prop_fitted_model_artifacts": [{
            "sport": "NFL", "stat_type": "RECEIVING_YARDS", "active": True,
            "model_artifact_version": ARTIFACT,
            "calibrator_version": "WNBA_PROP_PRECALIBRATION_BOOTSTRAP_V1"}],
    })


def _run(db, clock, market=None):
    return run_pregame_forward_scoring(db, market or _TimedMarket(clock), [ROUTE], now=NOW)


def _at(value):
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def test_every_row_of_a_long_run_is_locked_after_its_own_score(clock):
    db = _nfl_db(_nfl(1), _nfl(2), _nfl(3))
    out = _run(db, clock)
    rows = db.tables["wow_predictions"]
    assert out["captured_forward_predictions"] == len(rows) == 6
    assert all(_at(r["model_timestamp"]) + timedelta(seconds=1) == _at(r["locked_at"]) for r in rows)
    assert quarantine_reasons(db, rows) == {}


def test_score_that_finishes_after_kickoff_is_not_saved(clock):
    db = _nfl_db(_nfl(1, hours=2))
    out = _run(db, clock, _TimedMarket(clock, minutes=121, scored_offset=timedelta(minutes=-5)))
    assert db.tables["wow_predictions"] == []
    assert out["routes"][0]["held"] == 2


@pytest.mark.parametrize("offset", [timedelta(minutes=-30), timedelta(minutes=5)])
def test_impossible_score_time_is_not_saved(clock, offset):
    """A score dated before its evidence, or after the save, proves nothing."""
    db = _nfl_db(_nfl(1))
    out = _run(db, clock, _TimedMarket(clock, scored_offset=offset))
    assert db.tables["wow_predictions"] == [] and out["routes"][0]["held"] == 2


def _break_lock(db):
    """Reproduce stored rows: the lock is the run start, before the score."""
    for row in db.tables["wow_predictions"]:
        row["locked_at"] = (_at(row["model_timestamp"]) - timedelta(minutes=1)).isoformat()
    return [dict(row) for row in db.tables["wow_predictions"]]


def _break_capture(db):
    """Each row's own clocks stay in order; only the snapshot shows the problem."""
    for row in db.tables["wow_predictions"]:
        row["model_timestamp"] = (NOW - timedelta(days=1)).isoformat()
    return [dict(row) for row in db.tables["wow_predictions"]]


def test_upcoming_thesis_with_only_quarantined_rows_is_scored_again_once(clock):
    db = _nfl_db(_nfl(1))
    _run(db, clock)
    broken = _break_lock(db)

    again = _run(db, clock)
    rows = db.tables["wow_predictions"]
    assert again["routes"][0]["skipped_captured_for_active_artifact"] == 0
    assert rows[:2] == broken, "stored evidence must stay exactly as written"
    assert len(rows) == 4 and len({r["prediction_id"] for r in rows}) == 4
    assert set(quarantine_reasons(db, rows)) == {r["prediction_id"] for r in broken}
    assert all(_at(r["model_timestamp"]) > _at(b["model_timestamp"]) for r in rows[2:] for b in broken)

    third = _run(db, clock)
    assert third["routes"][0]["skipped_captured_for_active_artifact"] == 1
    assert len(db.tables["wow_predictions"]) == 4


def test_thesis_scored_before_its_evidence_was_captured_is_scored_again(clock):
    db = _nfl_db(_nfl(1))
    _run(db, clock)
    rows = db.tables["wow_predictions"]
    broken = _break_capture(db)
    assert set(quarantine_reasons(db, rows).values()) == {"MODEL_SCORED_BEFORE_EVIDENCE_CAPTURE"}

    again = _run(db, clock)
    assert again["routes"][0]["skipped_captured_for_active_artifact"] == 0
    assert again["captured_forward_predictions"] == 2
    assert rows[:2] == broken and len(rows) == 4
    assert set(quarantine_reasons(db, rows)) == {r["prediction_id"] for r in broken}


def test_rescore_id_is_stable_when_the_thesis_is_not_skipped(clock):
    db = _nfl_db(_nfl(1))
    _run(db, clock)
    _break_lock(db)
    _run(db, clock)
    db.tables["wow_prop_fitted_model_artifacts"].clear()  # no active artifact: nothing is skipped
    _run(db, clock)
    assert len(db.tables["wow_predictions"]) == 4


@pytest.mark.parametrize("break_rows", [_break_lock, _break_capture])
def test_strikeout_collector_locks_after_scoring_and_reopens_quarantined_rows(clock, break_rows):
    snapshot = {**_nfl(1), "sport": "MLB", "event_id": "MLB:1", "stat_type": "PITCHER_STRIKEOUTS", "line": 5.5}
    db = _Db({"wow_prop_evidence_snapshots": [snapshot], "wow_predictions": [], "wow_outcomes": [],
              "wow_runtime_capabilities": []})

    def run():
        return run_prop_forward_cohort(PropForwardCohortRequest(max_snapshots=1), db=db,
                                       market_api=_TimedMarket(clock), now=NOW)

    assert run()["captured_forward_predictions"] == 2
    assert quarantine_reasons(db, db.tables["wow_predictions"]) == {}
    assert run()["captured_forward_predictions"] == 0
    broken = break_rows(db)
    assert run()["captured_forward_predictions"] == 2
    rows = db.tables["wow_predictions"]
    assert rows[:2] == broken and len(rows) == 4
    assert all(r["model_provider_identity"] == PROVIDER for r in rows)


def test_fantasy_collector_locks_after_scoring(clock):
    snapshot = {**_snapshot("00000000-0000-0000-0000-00000000f001"), "sport": "NBA",
                "event_id": "NBA:1", "stat_type": "FANTASY_SCORE"}
    db = _Db({"wow_prop_evidence_snapshots": [snapshot], "wow_predictions": [], "wow_outcomes": []})

    class Market:
        ScorePropRequest = _Req

        def score_prop(self, req, _identity):
            clock.now += timedelta(minutes=1)
            scored = _candidate("NBA", req.payload["direction"])
            scored["model_timestamp"] = clock.now.isoformat()
            clock.now += timedelta(seconds=1)
            return scored

    run_fantasy_score_forward_cohort(
        FantasyScoreForwardCohortRequest(lanes=["NBA"], max_snapshots_per_lane=1),
        db=db, market_api=Market(), now=NOW)
    rows = db.tables["wow_predictions"]
    assert len(rows) == 2 and quarantine_reasons(db, rows) == {}
