"""Hourly priority audit scores persisted pregame snapshots (DB-first, bounded, inert)."""
from datetime import timedelta

import pytest

from v17.prop_priority_lifecycle_runtime import (
    PriorityPropDurableAuditRequest,
    _captured_theses_for_active_artifact,
    run_pregame_forward_scoring,
    run_priority_durable_audit,
)
import v17.prop_universal_forward_schema_repair  # noqa: F401 - production overlay (artifact-pinned ids)
from v17.prop_universal_forward_evidence import COLLECTOR_GENERIC, _collector_for, route_key
from v17.test_prop_universal_forward_evidence import NOW, _Db, _Market, _snapshot

NFL_ROUTE = "NFL:RECEIVING_YARDS"


@pytest.fixture(autouse=True)
def _save_clock(monkeypatch):
    monkeypatch.setattr("v17.prop_forward_lock.lock_clock", lambda: NOW)


NBA_SCALAR_ROUTES = (
    "NBA:POINTS",
    "NBA:REBOUNDS",
    "NBA:ASSISTS",
    "NBA:PRA",
    "NBA:POINTS_REBOUNDS",
    "NBA:POINTS_ASSISTS",
    "NBA:REBOUNDS_ASSISTS",
)


def _nfl_snapshot(snapshot_id, *, hours_to_start=2, player="Test Receiver"):
    row = _snapshot(snapshot_id)
    row.update({"sport": "NFL", "stat_type": "RECEIVING_YARDS", "event_id": f"NFL:{snapshot_id[-4:]}",
                "player": player, "line": 54.5,
                "event_start_time": (NOW + timedelta(hours=hours_to_start)).isoformat()})
    return row


CALIBRATOR = "WNBA_PROP_PRECALIBRATION_BOOTSTRAP_V1"  # what the fake scorer stamps on its rows


def _db(*snapshots, active_version="WNBA_POINTS_MODEL_V1", calibrator=CALIBRATOR):
    return _Db({"wow_prop_evidence_snapshots": list(snapshots), "wow_predictions": [], "wow_outcomes": [],
                "wow_prop_fitted_model_artifacts": [
                    {"sport": "NFL", "stat_type": "RECEIVING_YARDS", "active": True,
                     "model_artifact_version": active_version, "calibrator_version": calibrator}]})


def test_nfl_core_routes_use_the_generic_exact_route_scorer():
    for stat in ("PASSING_YARDS", "RUSHING_YARDS", "RECEIVING_YARDS", "ANYTIME_TD"):
        assert _collector_for(route_key("NFL", stat))[0] == COLLECTOR_GENERIC


def _nba_snapshot(snapshot_id, *, stat_type="POINTS", hours_to_start=2, now=NOW):
    row = _snapshot(snapshot_id)
    row.update({
        "sport": "NBA", "stat_type": stat_type, "player": "Test NBA Player",
        "event_id": f"NBA:{snapshot_id[-4:]}",
        "captured_at": (now - timedelta(minutes=10)).isoformat(),
        "event_start_time": (now + timedelta(hours=hours_to_start)).isoformat(),
    })
    return row


def test_all_seven_nba_routes_dispatch_and_absent_snapshots_are_typed_holds():
    out = run_pregame_forward_scoring(_db(), _Market(), list(NBA_SCALAR_ROUTES), now=NOW)
    by_route = {row["route"]: row for row in out["routes"]}
    assert set(by_route) == set(NBA_SCALAR_ROUTES)
    for token in NBA_SCALAR_ROUTES:
        route = by_route[token]
        assert route["collector"] == COLLECTOR_GENERIC
        assert route["status"] == "HELD_NO_ELIGIBLE_PREGAME_SNAPSHOTS"
        assert route["blockers"] == ["NO_ELIGIBLE_PREGAME_SNAPSHOTS"]
        assert route["snapshots_considered"] == 0
        assert route["captured_forward_predictions"] == 0
        assert route["can_execute"] is False
    assert out["can_execute"] is False
    assert out["acquisition_performed"] is False
    assert out["calibration_or_certification_performed"] is False
    assert out["probability_publishable"] is False


def test_non_pra_nba_route_scores_without_pra_only_guard():
    db = _db(_nba_snapshot("00000000-0000-0000-0000-00000000e001",
                           stat_type="POINTS", hours_to_start=0.1))
    out = run_pregame_forward_scoring(db, _Market(), ["NBA:POINTS"], now=NOW)
    route = out["routes"][0]
    assert route["status"] == "COMPLETED"
    assert route["snapshots_considered"] == 1
    assert route["captured_forward_predictions"] == 2
    assert route["held"] == 0
    assert route["row_reconciliation"]["balanced"] is True
    assert "NBA_PRA_FORWARD_PREGAME_CUTOFF" not in str(route)
    rows = db.tables["wow_predictions"]
    assert len(rows) == 2
    assert {row["direction"] for row in rows} == {"MORE", "LESS"}
    assert all(row["sport"] == "NBA" and row["stat_type"] == "POINTS" for row in rows)
    assert all(row["probability_publishable"] is False for row in rows)
    assert all(row.get("can_execute") is not True for row in rows)
    assert out["can_execute"] is False


def test_unfresh_nba_snapshot_remains_a_typed_hold():
    db = _db(_nba_snapshot("00000000-0000-0000-0000-00000000e002",
                           stat_type="REBOUNDS", hours_to_start=-2))
    out = run_pregame_forward_scoring(db, _Market(), ["NBA:REBOUNDS"], now=NOW)
    route = out["routes"][0]
    assert route["status"] == "HELD_NO_ELIGIBLE_PREGAME_SNAPSHOTS"
    assert route["blockers"] == ["NO_ELIGIBLE_PREGAME_SNAPSHOTS"]
    assert route["captured_forward_predictions"] == 0
    assert db.tables["wow_predictions"] == []
    assert out["can_execute"] is False


def test_nba_durable_audit_scores_routes_and_keeps_candidate_only_flags():
    from v17.prop_capability_manifest import CANDIDATE_ONLY, DECLARED_PROP_LANES
    db = _db(_nba_snapshot("00000000-0000-0000-0000-00000000e003",
                           stat_type="POINTS"))
    req = PriorityPropDurableAuditRequest(routes=list(NBA_SCALAR_ROUTES))
    result = run_priority_durable_audit(req, db=db, market_api=_Market(), now=NOW)
    assert result["routes_requested"] == 7
    assert result["automatic_certification"] is False
    assert result["automatic_promotion"] is False
    assert result["can_execute"] is False
    stage = result["pregame_forward_scoring"]
    assert stage["status"] == "PASS"
    scoring = stage["result"]
    assert scoring["can_execute"] is False
    assert scoring["probability_publishable"] is False
    assert scoring["calibration_or_certification_performed"] is False
    assert scoring["acquisition_performed"] is False
    by_route = {row["route"]: row for row in scoring["routes"]}
    assert set(by_route) == set(NBA_SCALAR_ROUTES)
    assert by_route["NBA:POINTS"]["captured_forward_predictions"] == 2
    for token in NBA_SCALAR_ROUTES:
        capability = DECLARED_PROP_LANES[("NBA", token.split(":", 1)[1])]
        assert capability.lane_status == CANDIDATE_ONLY
        assert capability.route_active is False
        assert capability.publication_allowed is False
        assert capability.can_execute is False
    for row in db.tables["wow_predictions"]:
        assert row["probability_publishable"] is False
        assert row.get("can_execute") is not True


def test_pregame_snapshots_become_immutable_forward_predictions_and_past_events_do_not():
    db = _db(_nfl_snapshot("00000000-0000-0000-0000-00000000a001"),
             _nfl_snapshot("00000000-0000-0000-0000-00000000a002", hours_to_start=-3, player="Past Game"))
    out = run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)
    route = out["routes"][0]
    assert route["status"] == "COMPLETED" and route["captured_forward_predictions"] == 2
    assert route["row_reconciliation"]["balanced"] is True
    rows = db.tables["wow_predictions"]
    assert len(rows) == 2 and {r["player"] for r in rows} == {"Test Receiver"}
    assert all(r["evidence_source_kind"] == "IMMUTABLE_PREGAME_SETTLED" for r in rows)
    assert all(r["probability_publishable"] is False for r in rows)
    assert out["acquisition_performed"] is False and out["can_execute"] is False
    # Hourly reruns skip theses the active artifact already captured and move on.
    db.tables["wow_prop_evidence_snapshots"].append(
        _nfl_snapshot("00000000-0000-0000-0000-00000000a004", hours_to_start=5, player="Later Receiver"))
    again = run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW, max_snapshots=1)
    assert again["routes"][0]["skipped_captured_for_active_artifact"] == 1
    assert again["captured_forward_predictions"] == 2
    assert {r["player"] for r in db.tables["wow_predictions"]} == {"Test Receiver", "Later Receiver"}
    # A new active artifact may collect its own observation on the same thesis.
    db.tables["wow_prop_fitted_model_artifacts"][0]["model_artifact_version"] = "NEW_ARTIFACT_V2"
    fresh = run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW, max_snapshots=1)
    assert fresh["routes"][0]["skipped_captured_for_active_artifact"] == 0


def _capture_two_theses(db):
    db.tables["wow_prop_evidence_snapshots"].append(
        _nfl_snapshot("00000000-0000-0000-0000-00000000a004", hours_to_start=5, player="Later Receiver"))
    run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)
    assert len(db.tables["wow_predictions"]) == 4


def test_calibrator_change_on_same_artifact_rescores_captured_theses_once():
    db = _db(_nfl_snapshot("00000000-0000-0000-0000-00000000a001"))
    _capture_two_theses(db)
    same = run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)
    assert same["routes"][0]["skipped_captured_for_active_artifact"] == 2
    assert same["captured_forward_predictions"] == 0
    # A governed calibrator change on the same artifact is a new identity: none of
    # the theses captured under the old calibrator are skipped any more.
    db.tables["wow_prop_fitted_model_artifacts"][0]["calibrator_version"] = "NEW_CALIBRATOR_V2"
    changed = run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)
    assert changed["routes"][0]["skipped_captured_for_active_artifact"] == 0
    # Rows stamped with the new calibrator are skipped on the next run.
    for row in db.tables["wow_predictions"]:
        row["calibration_version"] = "NEW_CALIBRATOR_V2"
    # Exercise the reader directly so a fail-closed cursor error is not hidden
    # by the route's deliberate rescore fallback.
    captured = _captured_theses_for_active_artifact(db, "NFL", "RECEIVING_YARDS", NOW)
    assert len(captured) == 2
    again = run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)
    assert again["routes"][0]["skipped_captured_for_active_artifact"] == 2


def test_rows_from_another_artifact_with_the_same_calibrator_are_not_skipped():
    db = _db(_nfl_snapshot("00000000-0000-0000-0000-00000000a001"))
    _capture_two_theses(db)
    db.tables["wow_prop_fitted_model_artifacts"][0]["model_artifact_version"] = "NEW_ARTIFACT_V2"
    out = run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)
    assert out["routes"][0]["skipped_captured_for_active_artifact"] == 0


class _SlowMarket(_Market):
    """Production scorer calls took ~5 s each (11-26 05:46-05:47 UTC); simulate 15 s."""

    def __init__(self, clock):
        self.clock = clock

    def score_prop(self, req, identity):
        self.clock[0] += 15.0
        return super().score_prop(req, identity)


def _rush_snapshot(snapshot_id, hours_to_start=2):
    row = _nfl_snapshot(snapshot_id, hours_to_start=hours_to_start, player=f"Rusher {snapshot_id[-1]}")
    row["stat_type"] = "RUSHING_YARDS"
    return row


def test_budget_stops_between_snapshots_and_defers_remaining_routes():
    t = [0.0]
    db = _db(*[_nfl_snapshot(f"00000000-0000-0000-0000-00000000b00{i}", player=f"Receiver {i}") for i in range(3)],
             *[_rush_snapshot(f"00000000-0000-0000-0000-00000000c00{i}") for i in range(3)])
    out = run_pregame_forward_scoring(db, _SlowMarket(t), ["MLB:PITCHER_STRIKEOUTS", NFL_ROUTE, "NFL:RUSHING_YARDS"],
                                      now=NOW, deadline_seconds=45, clock=lambda: t[0])
    by_route = {r["route"]: r for r in out["routes"]}
    assert by_route["MLB:PITCHER_STRIKEOUTS"]["status"] == "SKIPPED_NOT_GENERIC_COLLECTOR"
    receiving = by_route[NFL_ROUTE]
    assert receiving["captured_forward_predictions"] == 4  # 2 snapshots, then the budget stops it
    assert receiving["row_reconciliation"]["balanced"] is True
    assert by_route["NFL:RUSHING_YARDS"]["status"] == "DEFERRED_DEADLINE"
    assert t[0] < 45 + 2 * 15 + 1  # overshoot is at most one snapshot


def test_least_covered_route_is_scored_first():
    t = [0.0]
    db = _db(_nfl_snapshot("00000000-0000-0000-0000-00000000d001"), _rush_snapshot("00000000-0000-0000-0000-00000000d002"))
    db.tables["wow_prop_fitted_model_artifacts"].append(
        {"sport": "NFL", "stat_type": "RUSHING_YARDS", "active": True, "model_artifact_version": "WNBA_POINTS_MODEL_V1"})
    run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)  # receiving now has 1 captured thesis
    db.tables["wow_prop_evidence_snapshots"].append(
        _nfl_snapshot("00000000-0000-0000-0000-00000000d003", hours_to_start=4, player="Another Receiver"))
    out = run_pregame_forward_scoring(db, _SlowMarket(t), [NFL_ROUTE, "NFL:RUSHING_YARDS"], now=NOW,
                                      deadline_seconds=10, clock=lambda: t[0])
    assert [r["route"] for r in out["routes"]] == ["NFL:RUSHING_YARDS", NFL_ROUTE]
    assert out["routes"][0]["captured_forward_predictions"] == 2
    assert out["routes"][1]["status"] == "DEFERRED_DEADLINE"


def test_route_failures_are_isolated(monkeypatch):

    def boom(**kwargs):
        if kwargs["stat_type"] == "RECEIVING_YARDS":
            raise RuntimeError("scorer down")
        return {"status": "COMPLETED", "rows": [], "captured_forward_predictions": 0}

    monkeypatch.setattr("v17.prop_priority_lifecycle_runtime.run_generic_forward_route", boom)
    out = run_pregame_forward_scoring(_db(), _Market(), [NFL_ROUTE, "NFL:RUSHING_YARDS"], now=NOW)
    assert [r["status"] for r in out["routes"]] == ["FAILED", "COMPLETED"]


def test_durable_audit_scores_before_counting_and_is_unchanged_without_a_scorer():
    db = _db(_nfl_snapshot("00000000-0000-0000-0000-00000000a003"))
    req = PriorityPropDurableAuditRequest(routes=[NFL_ROUTE])
    plain = run_priority_durable_audit(req, db=db)
    assert "pregame_forward_scoring" not in plain and db.tables["wow_predictions"] == []
    scored = run_priority_durable_audit(req, db=db, market_api=_Market(), now=NOW)
    stage = scored["pregame_forward_scoring"]
    assert stage["status"] == "PASS" and stage["result"]["captured_forward_predictions"] == 2
    assert len(db.tables["wow_predictions"]) == 2
    assert scored["automatic_certification"] is False and scored["automatic_promotion"] is False
    assert scored["can_execute"] is False


def test_production_route_wires_the_existing_scorer_into_the_hourly_audit():
    from pathlib import Path

    root = Path(__file__).resolve().parent
    route = (root / "prop_forward_cohort_route.py").read_text()
    runtime = (root / "prop_priority_lifecycle_runtime.py").read_text()
    assert "db_client_fn=db_client_fn,\n        market_api=cohort_market_api,\n    )" in route
    assert "run_priority_durable_audit(req, db=db_client_fn(), market_api=market_api)" in runtime
    assert "run_universal_prop_forward_evidence" not in runtime  # no network-backed acquisition here


# --- oldest-unresolved-first scheduling (#491) -------------------------------

def _captured(row, minutes_ago):
    return {**row, "captured_at": (NOW - timedelta(minutes=minutes_ago)).isoformat()}


def _players(db):
    return [r["player"] for r in db.tables["wow_predictions"] if r["direction"] == "MORE"]


def test_oldest_unresolved_prop_is_scored_before_newer_ones_in_the_same_kickoff():
    db = _db(*[_captured(_nfl_snapshot(f"00000000-0000-0000-0000-00000000f0{i:02d}", player=f"Receiver {i}"),
                         minutes_ago=100 - i) for i in range(4)])
    run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW, max_snapshots=1)
    # Fresh identities keep arriving; they may not overtake the waiting ones.
    db.tables["wow_prop_evidence_snapshots"].append(
        _captured(_nfl_snapshot("00000000-0000-0000-0000-00000000f099", player="Fresh"), 1))
    run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW, max_snapshots=1)
    assert _players(db) == ["Receiver 0", "Receiver 1"]


def test_a_refresh_keeps_the_queue_place_but_scores_the_latest_snapshot():
    first = _captured(_nfl_snapshot("00000000-0000-0000-0000-00000000f101", player="Waiting"), 90)
    refresh = {**_captured(first, 2), "source_snapshot_id": "00000000-0000-0000-0000-00000000f102"}
    other = _captured(_nfl_snapshot("00000000-0000-0000-0000-00000000f103", player="Newer"), 30)
    db = _db(other, first, refresh)
    run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW, max_snapshots=1)
    assert _players(db) == ["Waiting"]
    assert {r["source_snapshot_id"] for r in db.tables["wow_predictions"]} == {refresh["source_snapshot_id"]}


def test_old_prop_behind_many_refreshes_is_still_seen():
    """Production 2026-12-26: a limit*10 newest-first read saw 20 of 237 TD theses."""
    old = _captured(_nfl_snapshot("00000000-0000-0000-0000-00000000f200", player="Old"), 600)
    noise = [_captured(_nfl_snapshot(f"00000000-0000-0000-0001-{i:012d}", player=f"New {i % 40}"), 5 + i % 60)
             for i in range(200)]
    for row in (old, *noise):
        row["event_id"] = "NFL:ONE"
    db = _db(*noise, old)
    run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW, max_snapshots=1)
    assert _players(db) == ["Old"]


def test_route_order_follows_unresolved_work_not_already_scored_count():
    t = [0.0]
    db = _db(_captured(_nfl_snapshot("00000000-0000-0000-0000-00000000f301"), 200))
    db.tables["wow_prop_fitted_model_artifacts"].append(
        {"sport": "NFL", "stat_type": "RUSHING_YARDS", "active": True, "model_artifact_version": "WNBA_POINTS_MODEL_V1"})
    run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)
    db.tables["wow_prop_evidence_snapshots"] += [
        _captured(_nfl_snapshot("00000000-0000-0000-0000-00000000f302", player="Waiting Receiver"), 150),
        _captured(_rush_snapshot("00000000-0000-0000-0000-00000000f303"), 5)]
    out = run_pregame_forward_scoring(db, _SlowMarket(t), [NFL_ROUTE, "NFL:RUSHING_YARDS"], now=NOW,
                                      deadline_seconds=10, clock=lambda: t[0])
    assert out["routes"][0]["route"] == NFL_ROUTE and out["routes"][0]["captured_forward_predictions"] == 2
    assert out["routes"][1]["status"] == "DEFERRED_DEADLINE"


def test_every_candidate_is_counted_once_with_a_reason():
    t = [0.0]
    tied = _nfl_snapshot("00000000-0000-0000-0000-00000000f401", player="Tied")
    blocked = {**_nfl_snapshot("00000000-0000-0000-0000-00000000f403", player="Blocked"), "blockers": ["PLAYER_OUT"]}
    db = _db(*[_nfl_snapshot(f"00000000-0000-0000-0000-00000000f41{i}", player=f"Receiver {i}") for i in range(4)],
             tied, {**tied, "source_snapshot_id": "00000000-0000-0000-0000-00000000f402"}, blocked,
             _rush_snapshot("00000000-0000-0000-0000-00000000f420", hours_to_start=9))
    out = run_pregame_forward_scoring(db, _SlowMarket(t), [NFL_ROUTE, "NFL:RUSHING_YARDS"], now=NOW,
                                      deadline_seconds=45, clock=lambda: t[0])
    receiving, rushing = out["routes"]
    assert receiving["thesis_disposition"] == {
        "SCORED": 2, "HELD": 0, "ALREADY_SCORED": 0, "DEFERRED_DEADLINE": 2, "DEFERRED_ROUTE_CAP": 0,
        "HELD_LATEST_SNAPSHOT_TIED": 1, "HELD_LATEST_SNAPSHOT_BLOCKED": 1}
    assert receiving["theses_total"] == 6 == sum(receiving["thesis_disposition"].values())
    assert rushing["status"] == "DEFERRED_DEADLINE"
    assert rushing["thesis_disposition"]["DEFERRED_DEADLINE"] == 1 == rushing["theses_total"]
    assert out["deferred_theses"] == 3 and out["can_execute"] is False


def test_route_cap_is_reported_separately_from_the_deadline():
    db = _db(*[_nfl_snapshot(f"00000000-0000-0000-0000-00000000f51{i}", player=f"Receiver {i}") for i in range(3)])
    route = run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW, max_snapshots=1)["routes"][0]
    assert route["thesis_disposition"]["SCORED"] == 1
    assert route["thesis_disposition"]["DEFERRED_ROUTE_CAP"] == 2


def test_a_prop_the_scorer_keeps_holding_cannot_block_the_queue():
    class Holding(_Market):
        def score_prop(self, req, identity):
            if req.payload["player"] == "Stuck":
                raise RuntimeError("scorer failed")
            return super().score_prop(req, identity)
    db = _db(_captured(_nfl_snapshot("00000000-0000-0000-0000-00000000f601", player="Stuck"), 90),
             _captured(_nfl_snapshot("00000000-0000-0000-0000-00000000f602", player="Next"), 30))
    first = run_pregame_forward_scoring(db, Holding(), [NFL_ROUTE], now=NOW, max_snapshots=1)["routes"][0]
    assert first["thesis_disposition"]["HELD"] == 1 and first["held_by_code"] == {"HELD_SCORER_EXCEPTION": 2}
    run_pregame_forward_scoring(db, Holding(), [NFL_ROUTE], now=NOW, max_snapshots=1)
    assert _players(db) == ["Next"]
    # It is retried once nothing else is waiting, never dropped.
    again = run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW, max_snapshots=1)["routes"][0]
    assert again["thesis_disposition"]["SCORED"] == 1 and _players(db) == ["Next", "Stuck"]


def test_backlog_is_logged_for_production_verification(caplog):
    db = _db(_nfl_snapshot("00000000-0000-0000-0000-00000000f701"))
    run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)
    line = next(r.getMessage() for r in caplog.records if "WOW_PRIORITY_PREGAME_BACKLOG" in r.getMessage())
    assert '"NFL:RECEIVING_YARDS"' in line and '"SCORED": 1' in line and "Test Receiver" not in line


def test_a_fully_scored_route_is_complete_not_without_snapshots():
    db = _db(_nfl_snapshot("00000000-0000-0000-0000-00000000f801"))
    run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)
    route = run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)["routes"][0]
    assert route["status"] == "COMPLETED" and route["blockers"] == []
    assert route["thesis_disposition"]["ALREADY_SCORED"] == 1 == route["theses_total"]


def test_a_failed_route_is_named_in_the_backlog_log(monkeypatch, caplog):
    def boom(**_kwargs):
        raise RuntimeError("scorer down")
    monkeypatch.setattr("v17.prop_priority_lifecycle_runtime.run_generic_forward_route", boom)
    run_pregame_forward_scoring(_db(_nfl_snapshot("00000000-0000-0000-0000-00000000f802")), _Market(), [NFL_ROUTE], now=NOW)
    line = next(r.getMessage() for r in caplog.records if "WOW_PRIORITY_PREGAME_BACKLOG" in r.getMessage())
    assert '"failed_routes": ["NFL:RECEIVING_YARDS"]' in line


# --- bounded continuation (#491 capacity) ------------------------------------

def _two_route_db(n):
    db = _db(*[_captured(_nfl_snapshot(f"00000000-0000-0000-0000-0000000a{i:04d}", player=f"Receiver {i}"), 300 - i)
               for i in range(n)],
             *[_captured({**_rush_snapshot(f"00000000-0000-0000-0000-0000000b{i:04d}"), "player": f"Rusher {i}"}, 200 - i)
               for i in range(n)])
    db.tables["wow_prop_fitted_model_artifacts"].append(
        {**db.tables["wow_prop_fitted_model_artifacts"][0], "stat_type": "RUSHING_YARDS"})
    return db


def _receipts(db):
    return [(r["stat_type"], r["player"], r["direction"]) for r in db.tables["wow_predictions"]]


def test_repeated_bounded_runs_drain_every_route_without_duplicate_receipts():
    db, backlog = _two_route_db(7), []
    for _ in range(12):
        t = [0.0]
        out = run_pregame_forward_scoring(db, _SlowMarket(t), [NFL_ROUTE, "NFL:RUSHING_YARDS"], now=NOW,
                                          deadline_seconds=45, clock=lambda: t[0])
        backlog.append(out["deferred_theses"])
        assert t[0] <= 45 + 30  # one in-flight prop is the most a run can overshoot
        if not backlog[-1]:
            break
    assert backlog == sorted(backlog, reverse=True) and len(set(backlog)) == len(backlog) and backlog[-1] == 0
    receipts = _receipts(db)
    assert len(receipts) == len(set(receipts)) == 2 * 14
    before = [dict(r) for r in db.tables["wow_predictions"]]
    run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE, "NFL:RUSHING_YARDS"], now=NOW)
    assert db.tables["wow_predictions"] == before


def test_an_urgent_kickoff_in_the_other_route_goes_first():
    t = [0.0]
    db = _two_route_db(3)
    db.tables["wow_prop_evidence_snapshots"].append(
        _captured(_rush_snapshot("00000000-0000-0000-0000-0000000bffff", hours_to_start=0.5), 1))
    out = run_pregame_forward_scoring(db, _SlowMarket(t), [NFL_ROUTE, "NFL:RUSHING_YARDS"], now=NOW,
                                      deadline_seconds=10, clock=lambda: t[0])
    assert out["routes"][0]["route"] == "NFL:RUSHING_YARDS"
    assert {r["source_snapshot_id"] for r in db.tables["wow_predictions"]} == {"00000000-0000-0000-0000-0000000bffff"}


def test_a_run_killed_between_sides_resumes_with_only_the_missing_side():
    class Killed(_Market):
        calls = 0

        def score_prop(self, req, identity):
            Killed.calls += 1
            if Killed.calls == 2:
                raise KeyboardInterrupt  # the worker dies; not a scorer error
            return super().score_prop(req, identity)
    db = _two_route_db(2)
    with pytest.raises(KeyboardInterrupt):
        run_pregame_forward_scoring(db, Killed(), [NFL_ROUTE], now=NOW)
    assert _receipts(db) == [("RECEIVING_YARDS", "Receiver 0", "MORE")]
    scored = []

    class Recording(_Market):
        def score_prop(self, req, identity):
            scored.append((req.payload["player"], req.payload["direction"]))
            return super().score_prop(req, identity)
    out = run_pregame_forward_scoring(db, Recording(), [NFL_ROUTE], now=NOW)
    assert scored == [("Receiver 0", "LESS"), ("Receiver 1", "MORE"), ("Receiver 1", "LESS")]
    assert out["routes"][0]["thesis_disposition"]["SCORED"] == 2
    assert len(_receipts(db)) == len(set(_receipts(db))) == 4


def test_deferral_and_resume_point_are_saved_on_the_durable_health_row(monkeypatch):
    from v17.prop_lifecycle_autopilot import _persistence_rows
    monkeypatch.setattr(run_pregame_forward_scoring, "__kwdefaults__",
                        {**run_pregame_forward_scoring.__kwdefaults__, "max_snapshots": 1})
    out = run_priority_durable_audit(PriorityPropDurableAuditRequest(routes=[NFL_ROUTE]), db=_two_route_db(2),
                                     market_api=_Market(), now=NOW)
    rows = [r for r in _persistence_rows("cycle", out["dashboard"]) if "pregame_scoring" in r["payload"]]
    assert len(rows) == 1 and (rows[0]["sport"], rows[0]["stat_type"]) == ("NFL", "RECEIVING_YARDS")
    saved = rows[0]["payload"]["pregame_scoring"]
    assert saved["thesis_disposition"]["DEFERRED_ROUTE_CAP"] == 1 and saved["can_execute"] is False
    assert saved["next_source_snapshot_id"] == "00000000-0000-0000-0000-0000000a0001"


def test_a_new_artifact_still_scores_both_sides_of_a_half_finished_prop():
    db = _two_route_db(1)
    run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)
    db.tables["wow_predictions"] = [r for r in db.tables["wow_predictions"] if r["direction"] == "MORE"]
    db.tables["wow_prop_fitted_model_artifacts"][0]["model_artifact_version"] = "NEW_ARTIFACT_V2"
    route = run_pregame_forward_scoring(db, _Market(), [NFL_ROUTE], now=NOW)["routes"][0]
    assert route["captured_forward_predictions"] == 2 and route["skipped_already_captured"] == 0
