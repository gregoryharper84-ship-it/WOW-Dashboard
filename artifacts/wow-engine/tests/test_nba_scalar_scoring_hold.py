"""#1988: the frozen-means NBA prop model must not score; capture must continue."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

import pick_request_runtime
from tests.test_nba_research_candidate_pick_request import (
    _build_test_app, _caller_supplied_nba_evidence, _FakeDb, _source_nba_artifact, build_nba_rows,
)
from v17 import nba_scalar_candidate_bridge as bridge
from v17 import nba_scalar_candidate_persistence_bridge as persistence
from v17 import prop_universal_forward_evidence as forward

HOLD = "NBA_SCALAR_SCORING_HELD_FROZEN_PLAYER_MEANS"


def _market(db, evidence=None):
    ready = {"ok": True, "code": "PROP_EVIDENCE_READY", "source_snapshot_id": "snap-1"}
    return SimpleNamespace(
        prod=SimpleNamespace(get_client=lambda: db, _prop_evidence=None),
        repair_prop_evidence=lambda *_a, **_k: evidence or ready,
    )


def _req(stat, direction="MORE"):
    return SimpleNamespace(sport="NBA", stat_type=stat, player="Shai Gilgeous-Alexander",
                           line=30.5, direction=direction, source_snapshot_id="snap-1", seed=17)


@pytest.fixture
def no_simulation(monkeypatch):
    def forbidden(*_a, **_k):
        raise AssertionError("the held model must not be simulated")
    monkeypatch.setattr(bridge, "simulate_exact_line", forbidden)


@pytest.mark.parametrize("direction", ["MORE", "LESS"])
@pytest.mark.parametrize("stat", sorted(bridge.RESEARCH_STATS))
def test_every_route_and_side_is_held_and_nothing_is_persisted(monkeypatch, no_simulation, stat, direction):
    monkeypatch.setattr(persistence, "_persist_prediction",
                        lambda *_a: pytest.fail("a held score must not be persisted"))
    with pytest.raises(HTTPException) as err:
        persistence.score_nba_scalar_candidate_research(
            _market(_FakeDb(build_nba_rows(_source_nba_artifact()))), _req(stat, direction), model_identity="t")
    detail = err.value.detail
    assert err.value.status_code == 409
    assert (detail["code"], detail["blocker_code"]) == ("MODEL_OUTPUT_INVALID", HOLD)
    assert detail["specialist_model_capability"] == "AVAILABLE"
    assert detail["probability_publishable"] is detail["rank_eligible"] is detail["can_execute"] is False
    assert not any("raw_candidate" in key or key.startswith("P(") for key in detail)


def test_missing_model_and_missing_inputs_keep_their_own_type(no_simulation):
    with pytest.raises(HTTPException) as missing:
        bridge.score_nba_scalar_candidate_research(_market(_FakeDb([])), _req("POINTS"), model_identity="t")
    assert missing.value.detail["code"] == "MODEL_UNAVAILABLE"
    db = _FakeDb(build_nba_rows(_source_nba_artifact()))
    with pytest.raises(HTTPException) as inputs:
        bridge.score_nba_scalar_candidate_research(
            _market(db, {"ok": False, "code": "STALE"}), _req("POINTS"), model_identity="t")
    assert inputs.value.detail["code"] == "MODEL_INPUTS_INSUFFICIENT"


def test_forward_collector_holds_both_sides_without_a_prediction(monkeypatch, no_simulation):
    now = datetime.now(timezone.utc)
    snapshot = {"source_snapshot_id": "snap-1", "captured_at": (now - timedelta(minutes=2)).isoformat(),
                "event_id": "NBA:0022600471", "event_start_time": (now + timedelta(hours=1)).isoformat(),
                "sport": "NBA", "player": "Shai Gilgeous-Alexander", "stat_type": "POINTS", "line": 30.5}
    monkeypatch.setattr(forward, "_eligible_snapshots", lambda *_a, **_k: [snapshot])
    monkeypatch.setattr(forward, "_existing_thesis_directions", lambda *_a: set())
    monkeypatch.setattr(forward, "_route_readiness", lambda *_a: {})
    monkeypatch.setattr(forward, "_persist_prediction", lambda *_a: pytest.fail("must not persist"))
    market = _market(_FakeDb(build_nba_rows(_source_nba_artifact())))
    market.ScorePropRequest = lambda **k: SimpleNamespace(seed=17, **k)
    market.score_prop = lambda req, identity: persistence.score_nba_scalar_candidate_research(
        market, req, model_identity=identity)
    out = forward.run_generic_forward_route(
        sport="NBA", stat_type="POINTS", max_snapshots=1, db=None, market_api=market, now=now)
    assert (out["status"], out["held"], out["captured_forward_predictions"]) == ("COMPLETED", 2, 0)
    assert out["row_reconciliation"]["balanced"] is True
    assert {row["detail"]["blocker_code"] for row in out["rows"]} == {HOLD}


def test_pick_request_stores_the_line_and_returns_a_typed_hold(monkeypatch, no_simulation):
    monkeypatch.setattr(pick_request_runtime._core, "_run_mandatory_scout_research",
                        lambda **_k: (True, {"stage": "SCOUT_RESEARCH_BARRIER", "status": "PASS", "blockers": []}))
    app, db, certified = _build_test_app(publication_allowed=True)
    now = datetime.now(timezone.utc)
    body = TestClient(app).post("/score-pick-request", json={"request_id": "held", "rows": [{
        "row_key": "r1", "event_id": "NBA:0022600101",
        "event_start_time": (now + timedelta(hours=4)).isoformat(), "sport": "NBA",
        "player": "Shai Gilgeous-Alexander", "opponent": "DAL", "stat_type": "POINTS", "line": 30.5,
        "direction": "MORE", "source_type": "SCREENSHOT", "platform": "PRIZEPICKS",
        "source_capture_timestamp": (now - timedelta(minutes=1)).isoformat(),
        "evidence": _caller_supplied_nba_evidence(now, [28.0, 32, 29, 34, 31, 33, 27, 35, 30, 31])}]}).json()
    row = body["rows"][0]
    assert (body["rows_in"], body["rows_held"], body["rows_completed"]) == (1, 1, 0)
    assert HOLD in str(row) and "raw_candidate_probability" not in str(row)
    assert row["code"] == "MODEL_OUTPUT_INVALID"
    assert row["probability_publishable"] is row["can_execute"] is False
    assert len(db.tables["wow_prop_evidence_snapshots"]) == 1 and certified == []
