"""Exercise the actual generic forward collector with controlled clock and I/O."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from v17 import prop_universal_forward_evidence as runtime


TIP = datetime(2026, 12, 9, 0, 10, tzinfo=timezone.utc)
CUTOFF = TIP - timedelta(minutes=20)


def before(seconds):
    return CUTOFF - timedelta(seconds=seconds)


def invoke(monkeypatch, readings, *, sport="NBA", stat="PRA", run_at=None,
           model_at=None, capture_at=None, tip=TIP):
    writes, calls = [], []
    ticks = iter(readings)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return next(ticks)

    snapshot = {
        "source_snapshot_id": "snapshot-test",
        "event_id": "NBA:0022601229",
        "player": "Fixture Player",
        "stat_type": stat,
        "line": 24.5,
        "captured_at": (capture_at or before(3600)).isoformat(),
        "event_start_time": tip.isoformat() if tip else None,
    }
    start = run_at or before(120)
    model = model_at or before(90)
    monkeypatch.setattr(runtime, "datetime", Clock)
    monkeypatch.setattr("v17.prop_forward_lock.lock_clock", lambda: next(ticks))
    monkeypatch.setattr(runtime, "_eligible_snapshots", lambda *a, **kw: [snapshot])
    monkeypatch.setattr(runtime, "_existing_thesis_directions", lambda *a: set())
    monkeypatch.setattr(runtime, "_route_readiness", lambda *a: {})
    monkeypatch.setattr(runtime, "_persist_prediction", lambda db, payload: writes.append(dict(payload)))

    def package(**kwargs):
        direction = kwargs["direction"]
        return {
            "prediction_id": direction,
            "direction": direction,
            "model_timestamp": model.isoformat(),
            "locked_at": start.isoformat(),
            "probability_publishable": False,
        }, ()

    def score(req, identity):
        calls.append(req.direction)
        return {}

    monkeypatch.setattr(runtime, "_prediction_payload", package)
    api = SimpleNamespace(ScorePropRequest=SimpleNamespace, score_prop=score)
    result = runtime.run_generic_forward_route(
        sport=sport, stat_type=stat, max_snapshots=1, db=object(), market_api=api, now=start
    )
    assert result["row_reconciliation"]["balanced"] is True
    assert result["can_execute"] is False
    return writes, calls, result


@pytest.mark.parametrize("offset", [0, -1, -60, -600, -1200])
def test_at_or_after_cutoff_no_score_or_write(monkeypatch, offset):
    writes, calls, result = invoke(monkeypatch, [before(offset)] * 2)
    assert not writes and not calls
    assert result["held"] == 2
    assert all(row["blockers"] == ["NBA_PRA_FORWARD_PREGAME_CUTOFF"] for row in result["rows"])


def test_both_directions_use_actual_lock(monkeypatch):
    writes, calls, result = invoke(monkeypatch, [before(100), before(80), before(70), before(60)])
    assert set(calls) == {"MORE", "LESS"}
    assert [p["locked_at"] for p in writes] == [before(80).isoformat(), before(60).isoformat()]
    assert result["captured_forward_predictions"] == 2


def test_scoring_crosses_cutoff(monkeypatch):
    writes, calls, result = invoke(monkeypatch, [before(1), before(0), before(-1)])
    assert not writes and len(calls) == 1 and result["held"] == 2


def test_second_direction_crosses_cutoff(monkeypatch):
    writes, calls, result = invoke(monkeypatch, [before(100), before(80), before(1), before(0)])
    assert len(writes) == 1 and len(calls) == 2 and result["held"] == 1


@pytest.mark.parametrize("capture,model", [(before(80), before(90)), (before(3600), before(1))])
def test_impossible_model_clock_rejected(monkeypatch, capture, model):
    writes, calls, result = invoke(
        monkeypatch, [before(100), before(70), before(60), before(50)],
        capture_at=capture, model_at=model,
    )
    assert not writes and len(calls) == 2 and result["held"] == 2


@pytest.mark.parametrize("sport,stat", [("NBA", "POINTS"), ("NFL", "PRA"), ("WNBA", "PRA")])
def test_adjacent_routes_lock_at_save_without_the_pra_cutoff(monkeypatch, sport, stat):
    writes, calls, result = invoke(monkeypatch, [before(80), before(-60)], sport=sport, stat=stat)
    assert len(writes) == len(calls) == 2
    assert [p["locked_at"] for p in writes] == [before(80).isoformat(), before(-60).isoformat()]
    assert result["captured_forward_predictions"] == 2


def test_missing_provider_start_fails_closed(monkeypatch):
    writes, calls, result = invoke(monkeypatch, [], tip=None)
    assert not writes and not calls and result["held"] == 2


def test_run_already_late_fails_closed(monkeypatch):
    writes, calls, result = invoke(monkeypatch, [], run_at=CUTOFF)
    assert not writes and not calls and result["held"] == 2
