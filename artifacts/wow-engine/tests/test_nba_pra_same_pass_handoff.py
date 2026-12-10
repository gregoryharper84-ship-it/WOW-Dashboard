"""Exact source-row eligibility and same-pass receipt handoff, no network or writes."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from v17 import prop_universal_forward_evidence as runtime

CAPTURE = datetime.fromisoformat("2026-12-09T02:15:55.883649+00:00")
TIP = datetime.fromisoformat("2026-12-09T02:45:00+00:00")
SID = "81a43475-dbff-5e05-8bd6-1ab50d106f02"


class Query:
    def __init__(self, rows):
        self.rows = rows
        self.filters = []

    def table(self, table):
        assert table == "wow_prop_evidence_snapshots"
        return self

    def select(self, columns):
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def limit(self, count):
        self.count = count
        return self

    def execute(self):
        return SimpleNamespace(data=[
            r for r in self.rows if all(r.get(k) == v for k, v in self.filters)
        ][:self.count])


def row():
    return {
        "source_snapshot_id": SID, "sport": "NBA", "stat_type": "PRA",
        "event_id": "NBA:0022601230", "player": "Fixture", "line": 25.5,
        "captured_at": CAPTURE.isoformat(), "event_start_time": TIP.isoformat(),
        "hydration_status": "PASS", "blockers": [], "can_execute": False,
        "role_status": {"player_id": "p", "team": "SAS", "availability": {
            "basis": "CONFIRMED_STARTER", "fresh": True, "lineup_status": "confirmed",
            "source": "PROPLINE_NBA_LINEUPS_V1", "event_id": "0022601230",
            "athlete_id": "p", "team": "SAS",
            "captured_at": (CAPTURE - timedelta(seconds=9)).isoformat(),
            "lineup_since": (CAPTURE - timedelta(minutes=8)).isoformat(),
        }},
    }


def test_exact_confirmation_window_and_identity():
    other = dict(row(), source_snapshot_id="other")
    db = Query([other, row()])
    assert runtime._eligible_exact_pra_snapshot(db, SID, CAPTURE + timedelta(seconds=1)) == [row()]
    assert ("source_snapshot_id", SID) in db.filters
    assert runtime._eligible_exact_pra_snapshot(Query([row(), row()]), SID, CAPTURE) == []
    assert runtime._eligible_exact_pra_snapshot(Query([]), SID, CAPTURE) == []
    assert runtime._eligible_exact_pra_snapshot(Query([row()]), SID, TIP - timedelta(minutes=20)) == []


@pytest.mark.parametrize("key,value", [
    ("basis", "PROBABLE_STARTER"), ("fresh", False), ("lineup_status", "expected"),
    ("event_id", "different"), ("athlete_id", "different"), ("team", "MEM"),
    ("source", "UNVERIFIED"), ("lineup_since", "invalid"),
])
def test_exact_availability_rejects_untrusted_input(key, value):
    candidate = row()
    candidate["role_status"]["availability"][key] = value
    assert runtime._eligible_exact_pra_snapshot(Query([candidate]), SID, CAPTURE) == []


@pytest.mark.parametrize("key,value", [
    ("blockers", ["RECHECK"]), ("blockers", None), ("can_execute", True),
    ("can_execute", None), ("hydration_status", "FAIL"), ("captured_at", "invalid"),
    ("event_start_time", "invalid"),
])
def test_exact_snapshot_rejects_ineligible_input(key, value):
    candidate = row()
    candidate[key] = value
    assert runtime._eligible_exact_pra_snapshot(Query([candidate]), SID, CAPTURE) == []


def test_exact_route_scope(monkeypatch):
    monkeypatch.setattr(runtime, "_eligible_exact_pra_snapshot", lambda *a: pytest.fail("must not read"))
    for sport, stat, maximum in [("NFL", "PRA", 1), ("NBA", "POINTS", 1), ("NBA", "PRA", 2)]:
        with pytest.raises(ValueError, match="EXACT_NBA_PRA_SCOPE_REQUIRED"):
            runtime.run_generic_forward_route(sport=sport, stat_type=stat, max_snapshots=maximum,
                                              db=object(), market_api=object(), now=CAPTURE,
                                              source_snapshot_id=SID)


def test_receipt_passes_exact_snapshot_to_existing_research_collector(monkeypatch):
    from v17 import daily_snapshot_runtime as daily
    from v17 import prop_forward_cohort_market_adapter as adapter
    calls = []
    monkeypatch.setattr(adapter, "ForwardCohortMarketAdapter", lambda api: api)
    def collect(**kwargs):
        calls.append(kwargs)
        return {"status": "COMPLETED", "snapshots_considered": 1,
                "captured_forward_predictions": 0, "held": 2, "row_reconciliation": {"balanced": True}}
    monkeypatch.setattr(runtime, "run_generic_forward_route", collect)
    receipt = {"status": "READBACK_VERIFIED", "can_execute": False, "capture": {
        "status": "READBACK_VERIFIED", "lineup_status": "confirmed",
        "availability_basis": "CONFIRMED_STARTER", "snapshot_blockers": [], "source_snapshot_id": SID,
    }}
    result = daily._score_just_confirmed_pra(object(), object(), receipt)
    assert result["can_execute"] is False and result["captured_forward_predictions"] == 0
    assert len(calls) == 1 and calls[0]["source_snapshot_id"] == SID
    assert (calls[0]["sport"], calls[0]["stat_type"], calls[0]["max_snapshots"]) == ("NBA", "PRA", 1)
    receipt["capture"]["lineup_status"] = "expected"
    assert daily._score_just_confirmed_pra(object(), object(), receipt)["status"] == "NO_CONFIRMED_CAPTURE"
    assert len(calls) == 1
