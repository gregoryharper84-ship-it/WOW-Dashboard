"""Research candidates never look like, or become, V17 picks (#1988)."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

import api_prod_market as market_api
import pick_request_runtime as runtime
from v17 import nba_research_candidate_surface as surface

NOW = datetime.now(timezone.utc)
FORBIDDEN_KEYS = {"terminal_label", "terminal_status", "verdict", "verdict_class", "direction", "side", "price", "over", "under",
                  "model_probability", "calibrated_probability", "calibrated_lower_bound", "edge", "rank", "score", "game_log"}


def snapshot(n=1, **over):
    ts = (NOW - timedelta(minutes=n)).isoformat()
    basis = over.pop("basis", "CONFIRMED_STARTER")
    row = {
        "source_snapshot_id": f"s{n}", "captured_at": ts, "event_id": "NBA:0022600478",
        "event_start_time": (NOW + timedelta(hours=1)).isoformat(), "sport": "NBA", "player": f"Player {n}",
        "stat_type": "POINTS", "line": 10.5, "game_log": [10.0] * 10, "hydration_status": "PASS", "blockers": [],
        "evidence_version": "PROPLINE_NBA_POINTS_OFFER_INTAKE_V1",
        "role_status": {"official_game_id": "0022600478", "team": "MIL", "opponent": "ATL", "availability": {
            "basis": basis, "source": "PROPLINE_NBA_LINEUPS_V1", "captured_at": ts, "fresh": True,
            "athlete_id": "1", "event_id": "0022600478", "team": "MIL"}},
    }
    row.update(over)
    return row


def one(**over):
    return surface.build_research_candidates([snapshot(**over)], now=NOW)["candidates"][0]


@pytest.mark.parametrize("over,status,reason", [
    ({}, surface.COMPLETE, None),
    ({"basis": "PROBABLE_STARTER", "blockers": ["PLAYER_AVAILABILITY_RECHECK_REQUIRED"]}, surface.WAITING, "STARTER_NOT_CONFIRMED"),
    ({"basis": "PROBABLE_STARTER"}, surface.WAITING, "STARTER_NOT_CONFIRMED"),
    ({"game_log": [1.0] * 9}, surface.INCOMPLETE, "L10_GAME_LOG_INCOMPLETE"),
    ({"hydration_status": "HOLD"}, surface.INCOMPLETE, "HYDRATION_INCOMPLETE"),
    ({"blockers": ["STALE_EVIDENCE"]}, surface.INCOMPLETE, "STALE_EVIDENCE"),
    ({"evidence_version": "OTHER"}, surface.EXCLUDED, "SOURCE_NOT_RECOGNISED"),
    ({"event_id": "NBA:0022600999"}, surface.EXCLUDED, "EVENT_IDENTITY_NOT_VERIFIED"),
    ({"role_status": None}, surface.EXCLUDED, "EVENT_IDENTITY_NOT_VERIFIED"),
    ({"event_start_time": (NOW - timedelta(minutes=1)).isoformat()}, surface.EXCLUDED, "NOT_VERIFIED_PREGAME"),
    ({"captured_at": "bad"}, surface.EXCLUDED, "NOT_VERIFIED_PREGAME"),
])
def test_each_snapshot_gets_one_typed_research_status(over, status, reason):
    row = one(**over)
    assert row["research_status"] == status and row["reasons"] == ([reason] if reason else [])


def test_ruled_out_player_is_excluded():
    row = snapshot(); row["role_status"]["availability"]["designation"] = "OUT"
    out = surface.build_research_candidates([row], now=NOW)["candidates"][0]
    assert (out["research_status"], out["reasons"]) == (surface.EXCLUDED, ["PLAYER_RULED_OUT"])


def test_newest_capture_replaces_older_lines_and_every_row_reconciles():
    rows = [snapshot(3, player="A", line=9.5), snapshot(1, player="A", line=11.5), snapshot(2, player="B")]
    out = surface.build_research_candidates(rows, now=NOW)
    assert [(c["player"], c["line"]) for c in out["candidates"]] == [("A", 11.5), ("B", 10.5)]
    rec = out["reconciliation"]
    assert rec["rows_in"] == 3 == sum(rec["by_status"].values()) and rec["reconciled"] is True
    assert rec["by_status"][surface.SUPERSEDED] == 1


def _keys(value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield k; yield from _keys(v)
    elif isinstance(value, list):
        for v in value: yield from _keys(v)


def test_response_cannot_be_read_as_a_pick():
    out = surface.build_research_candidates([snapshot(1), snapshot(2, basis="PROBABLE_STARTER")], now=NOW)
    assert not FORBIDDEN_KEYS & set(_keys(out))
    assert out["surface"] == "RESEARCH_ONLY" and out["scoring_hold_code"] == "NBA_SCALAR_SCORING_HELD_FROZEN_PLAYER_MEANS"
    for flag in ("is_v17_terminal", "pick_eligible", "probability_publishable", "rank_eligible", "can_execute"):
        assert out[flag] is False
    assert all(c["research_status"].startswith("RESEARCH_") for c in out["candidates"])


class _ReadOnlyDb:
    """Any call other than the one read fails the test."""
    def __init__(self, rows, fail=False):
        self.rows, self.fail, self.calls = rows, fail, []

    def table(self, name):
        assert name == "wow_prop_evidence_snapshots"
        return self

    def __getattr__(self, name):
        if name not in {"select", "eq", "gt", "order", "limit"}:
            raise AssertionError(f"unexpected database call: {name}")
        return lambda *a, **k: self.calls.append((name, a)) or self

    def execute(self):
        if self.fail:
            raise RuntimeError("secret-dsn")
        return SimpleNamespace(data=deepcopy(self.rows))


def _client(monkeypatch, db, auth=lambda: None):
    monkeypatch.setattr(market_api.prod, "get_client", lambda: db)
    monkeypatch.setattr(market_api, "score_prop", lambda *a, **k: pytest.fail("the research surface must not score"))
    app = FastAPI()
    runtime.install_pick_request_routes(app, market_api=market_api, auth_dependency=Depends(auth))
    return TestClient(app)


def test_route_reads_only_upcoming_nba_rows(monkeypatch):
    db = _ReadOnlyDb([snapshot(i) for i in range(1, surface.MAX_ROWS + 2)])
    body = _client(monkeypatch, db).get(surface.PATH).json()
    assert ("eq", ("sport", "NBA")) in db.calls and any(n == "gt" and a[0] == "event_start_time" for n, a in db.calls)
    assert body["reconciliation"]["truncated"] is True and body["reconciliation"]["rows_in"] == surface.MAX_ROWS
    json.dumps(body)


def test_route_needs_authentication(monkeypatch):
    def deny():
        raise HTTPException(status_code=401)
    assert _client(monkeypatch, _ReadOnlyDb([]), deny).get(surface.PATH).status_code == 401


def test_read_failure_is_typed_and_hides_the_message(monkeypatch):
    res = _client(monkeypatch, _ReadOnlyDb([], fail=True)).get(surface.PATH)
    assert res.status_code == 503 and res.json()["detail"]["code"] == "RESEARCH_EVIDENCE_READ_UNAVAILABLE"
    assert "secret-dsn" not in res.text
