"""Exact source-row eligibility and same-pass receipt handoff, no network or writes."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from v17 import prop_universal_forward_evidence as runtime

CAPTURE = datetime.fromisoformat("2026-12-09T02:15:55.883649+00:00")
TIP = datetime.fromisoformat("2026-12-09T02:45:00+00:00")
SID = "81a43475-dbff-5e05-8bd6-1ab50d106f02"


@pytest.fixture(autouse=True)
def _save_clock(monkeypatch):
    monkeypatch.setattr("v17.prop_forward_lock.lock_clock", lambda: CAPTURE + timedelta(seconds=1))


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
    monkeypatch.setattr(runtime, "_eligible_exact_nba_scalar_snapshot", lambda *a: pytest.fail("must not read"))
    cases = [
        ("NFL", "PRA", 1, frozenset()),
        ("NBA", "PRA", 2, frozenset()),
        ("NBA", "POINTS", 2, frozenset()),
        ("NBA", "POINTS_REBOUNDS", 1, frozenset()),
        ("NBA", "POINTS", 1, frozenset({("NBA:0022601230", "Fixture", "POINTS", "24.5")})),
    ]
    for sport, stat, maximum, skip in cases:
        with pytest.raises(ValueError, match="EXACT_NBA_PRA_SCOPE_REQUIRED"):
            runtime.run_generic_forward_route(sport=sport, stat_type=stat, max_snapshots=maximum,
                                              db=object(), market_api=object(), now=CAPTURE,
                                              source_snapshot_id=SID, skip_theses=skip)


def test_exact_route_scope_routes_nba_scalars_to_official_timed_path(monkeypatch):
    calls = []
    monkeypatch.setattr(runtime, "_eligible_exact_pra_snapshot", lambda *a: pytest.fail("PRA helper must not be used"))

    def scalar(db, source_snapshot_id, sport, stat_type, now):
        calls.append((source_snapshot_id, sport, stat_type))
        return [], "EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"

    monkeypatch.setattr(runtime, "_eligible_exact_nba_scalar_snapshot", scalar)
    result = runtime.run_generic_forward_route(
        sport="NBA", stat_type="POINTS", max_snapshots=1, db=object(), market_api=object(),
        now=CAPTURE, source_snapshot_id=SID,
    )
    assert calls == [(SID, "NBA", "POINTS")]
    assert result["status"] == "HELD_EXACT_SNAPSHOT_INELIGIBLE"
    assert result["blockers"] == ["EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"]
    assert result["snapshots_considered"] == 0
    assert result["can_execute"] is False


def scalar_row(stat_type="POINTS"):
    return {
        "source_snapshot_id": SID, "sport": "NBA", "stat_type": stat_type,
        "event_id": "NBA:0022601230", "player": "Fixture", "line": 24.5,
        "captured_at": CAPTURE.isoformat(), "event_start_time": TIP.isoformat(),
        "hydration_status": "PASS", "blockers": [], "can_execute": False,
        "role_status": {
            "status": "ACTIVE_OFFICIAL_NBA_PREGAME_ROSTER",
            "official_game_id": "0022601230",
            "official_game_start_utc": TIP.isoformat(),
            "official_start_time_source": "NBA_OFFICIAL_SCHEDULE_V1",
            "player_id": "203999", "team": "DEN",
            "availability": {
                "status": "AVAILABLE", "designation": "ACTIVE",
                "basis": "OFFICIAL_NBA_CDN_PREGAME_BOXSCORE",
                "source": "NBA_CDN_LIVEDATA_BOXSCORE",
                "fresh": True,
                "captured_at": (CAPTURE - timedelta(seconds=5)).isoformat(),
                "athlete_id": "203999", "event_id": "0022601230", "team": "DEN",
            },
        },
        "opportunity_ledger": {
            "availability_gate": "PASS", "current_roster_confirmation": "PASS",
        },
        "source_timestamps": {
            "NBA_CDN_SCHEDULE_V2": (CAPTURE - timedelta(seconds=5)).isoformat(),
        },
    }


def _prop_line_unverified_row():
    candidate = scalar_row("POINTS")
    role = candidate["role_status"]
    role.pop("official_start_time_source")
    role["availability"] = {
        "basis": "CONFIRMED_STARTER", "fresh": True, "lineup_status": "confirmed",
        "source": "PROPLINE_NBA_LINEUPS_V1", "event_id": "0022601230",
        "athlete_id": "203999", "team": "DEN",
        "captured_at": (CAPTURE - timedelta(seconds=9)).isoformat(),
        "lineup_since": (CAPTURE - timedelta(minutes=8)).isoformat(),
    }
    candidate["source_timestamps"] = {
        "PROPLINE_EVENTS": (CAPTURE - timedelta(seconds=5)).isoformat(),
    }
    return candidate


@pytest.mark.parametrize("stat_type", ["POINTS", "REBOUNDS", "ASSISTS"])
def test_exact_nba_scalar_accepts_verified_official_timing_and_confirmed_availability(stat_type):
    candidate = scalar_row(stat_type)
    db = Query([candidate])
    rows, code = runtime._eligible_exact_nba_scalar_snapshot(
        db, SID, "NBA", stat_type, CAPTURE + timedelta(seconds=1),
    )
    assert rows == [candidate] and code is None
    assert ("source_snapshot_id", SID) in db.filters


def test_exact_nba_scalar_accepts_official_cdn_schedule_or_receipt_proof():
    cdn_only = scalar_row("POINTS")
    cdn_only["role_status"].pop("official_start_time_source")
    rows, code = runtime._eligible_exact_nba_scalar_snapshot(
        Query([cdn_only]), SID, "NBA", "POINTS", CAPTURE + timedelta(seconds=1),
    )
    assert rows == [cdn_only] and code is None

    receipt_only = _prop_line_unverified_row()
    receipt_only["source_timestamps"] = {}
    receipt_only["role_status"]["official_tip_receipt"] = {
        "verification_status": "PASS", "source_kind": "INDEPENDENT_OFFICIAL_SCHEDULE",
        "event_id": "NBA:0022601230", "official_start": TIP.isoformat(),
        "observed_at": (CAPTURE - timedelta(seconds=1)).isoformat(),
    }
    rows, code = runtime._eligible_exact_nba_scalar_snapshot(
        Query([receipt_only]), SID, "NBA", "POINTS", CAPTURE + timedelta(seconds=1),
    )
    assert rows == [receipt_only] and code is None


def test_exact_nba_scalar_accepts_propline_confirmed_starter_with_official_source():
    candidate = _prop_line_unverified_row()
    candidate["role_status"]["official_start_time_source"] = "NBA_OFFICIAL_SCHEDULE_V1"
    rows, code = runtime._eligible_exact_nba_scalar_snapshot(
        Query([candidate]), SID, "NBA", "POINTS", CAPTURE + timedelta(seconds=1),
    )
    assert rows == [candidate] and code is None


def test_exact_nba_scalar_holds_unverified_propline_offer():
    candidate = _prop_line_unverified_row()
    rows, code = runtime._eligible_exact_nba_scalar_snapshot(
        Query([candidate]), SID, "NBA", "POINTS", CAPTURE + timedelta(seconds=1),
    )
    assert rows == [] and code == "EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"


@pytest.mark.parametrize("mutation,expected_code", [
    (lambda r: (r["role_status"].update(official_start_time_source="UNTRUSTED"), r.update(source_timestamps={}), r["role_status"]["availability"].update(basis="CONFIRMED_STARTER", source="PROPLINE_NBA_LINEUPS_V1", lineup_status="confirmed", lineup_since=(CAPTURE - timedelta(minutes=8)).isoformat())), "EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"),
    (lambda r: r["role_status"].update(official_game_start_utc=(TIP + timedelta(minutes=1)).isoformat()), "EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"),
    (lambda r: (r["role_status"].pop("official_start_time_source"), r.update(source_timestamps={}), r["role_status"]["availability"].update(basis="CONFIRMED_STARTER", source="PROPLINE_NBA_LINEUPS_V1", lineup_status="confirmed", lineup_since=(CAPTURE - timedelta(minutes=8)).isoformat()), r["role_status"].update(official_tip_receipt={"verification_status": "FAIL"})), "EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"),
    (lambda r: r["role_status"]["availability"].update(fresh=False), "EXACT_NBA_AVAILABILITY_UNCONFIRMED"),
    (lambda r: r["role_status"]["availability"].update(status="INACTIVE"), "EXACT_NBA_AVAILABILITY_UNCONFIRMED"),
    (lambda r: r["role_status"]["availability"].update(designation=None), "EXACT_NBA_AVAILABILITY_UNCONFIRMED"),
    (lambda r: r["role_status"]["availability"].update(basis="PROBABLE_STARTER"), "EXACT_NBA_AVAILABILITY_UNCONFIRMED"),
    (lambda r: r["role_status"]["availability"].update(captured_at=(CAPTURE + timedelta(seconds=1)).isoformat()), "EXACT_NBA_AVAILABILITY_UNCONFIRMED"),
    (lambda r: r["role_status"]["availability"].update(athlete_id="different"), "EXACT_NBA_SNAPSHOT_IDENTITY_MISMATCH"),
    (lambda r: r["role_status"]["availability"].update(event_id="0022609999"), "EXACT_NBA_SNAPSHOT_IDENTITY_MISMATCH"),
    (lambda r: r["role_status"]["availability"].update(team="BOS"), "EXACT_NBA_SNAPSHOT_IDENTITY_MISMATCH"),
    (lambda r: r.update(event_id="NBA:0022609999"), "EXACT_NBA_SNAPSHOT_IDENTITY_MISMATCH"),
    (lambda r: r.update(blockers=["PLAYER_AVAILABILITY_RECHECK_REQUIRED"]), "EXACT_NBA_SNAPSHOT_NOT_CLEARED"),
    (lambda r: r.update(hydration_status="FAIL"), "EXACT_NBA_SNAPSHOT_NOT_CLEARED"),
    (lambda r: r.update(can_execute=True), "EXACT_NBA_SNAPSHOT_NOT_CLEARED"),
])
def test_exact_nba_scalar_rejects_unverified_or_unconfirmed_fields(mutation, expected_code):
    candidate = scalar_row("POINTS")
    mutation(candidate)
    rows, code = runtime._eligible_exact_nba_scalar_snapshot(
        Query([candidate]), SID, "NBA", "POINTS", CAPTURE + timedelta(seconds=1),
    )
    assert rows == [] and code == expected_code


def test_exact_nba_scalar_timing_source_is_not_inherited_from_untrusted_cdn_or_future_observation():
    candidate = scalar_row("POINTS")
    candidate["role_status"].pop("official_start_time_source")
    candidate["role_status"]["availability"].update(basis="PROBABLE_STARTER")
    candidate["source_timestamps"] = {
        "NBA_CDN_SCHEDULE_V2": (CAPTURE + timedelta(seconds=5)).isoformat(),
    }
    rows, code = runtime._eligible_exact_nba_scalar_snapshot(
        Query([candidate]), SID, "NBA", "POINTS", CAPTURE + timedelta(seconds=1),
    )
    assert rows == [] and code == "EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"


def test_exact_nba_scalar_rejects_missing_duplicate_or_pregame_only_snapshots():
    candidate = scalar_row("POINTS")
    assert runtime._eligible_exact_nba_scalar_snapshot(
        Query([]), SID, "NBA", "POINTS", CAPTURE + timedelta(seconds=1),
    ) == ([], "EXACT_NBA_SNAPSHOT_NOT_FOUND")
    assert runtime._eligible_exact_nba_scalar_snapshot(
        Query([candidate, candidate]), SID, "NBA", "POINTS", CAPTURE + timedelta(seconds=1),
    ) == ([], "EXACT_NBA_SNAPSHOT_NOT_UNIQUE")
    assert runtime._eligible_exact_nba_scalar_snapshot(
        Query([candidate]), SID, "NBA", "POINTS", TIP,
    ) == ([], "EXACT_NBA_SNAPSHOT_NOT_PREGAME")


def test_generic_exact_scalar_unverified_offer_is_typed_hold_without_scoring(monkeypatch):
    monkeypatch.setattr(runtime, "_persist_prediction", lambda *_a, **_k: pytest.fail("must not write"))
    monkeypatch.setattr(runtime, "_route_readiness", lambda *_a: pytest.fail("must not read readiness"))
    result = runtime.run_generic_forward_route(
        sport="NBA", stat_type="POINTS", max_snapshots=1,
        db=Query([_prop_line_unverified_row()]), market_api=object(),
        now=CAPTURE + timedelta(seconds=1), source_snapshot_id=SID,
    )
    assert result["status"] == "HELD_EXACT_SNAPSHOT_INELIGIBLE"
    assert result["blockers"] == ["EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"]
    assert result["snapshots_considered"] == 0
    assert result["captured_forward_predictions"] == 0
    assert result["held"] == 2 and result["row_reconciliation"]["balanced"] is True
    assert all(
        row["status"] == "HELD_FORWARD_PACKAGE_INVALID"
        and row["blockers"] == ["EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"]
        and row["probability_publishable"] is False and row["can_execute"] is False
        for row in result["rows"]
    )
    assert result["can_execute"] is False


def test_generic_exact_scalar_verified_official_snapshot_scores_non_publishable(monkeypatch):
    writes, score_calls = [], []

    def package(**kwargs):
        return {
            "prediction_id": kwargs["direction"],
            "direction": kwargs["direction"],
            "source_snapshot_id": kwargs["snapshot"]["source_snapshot_id"],
            "model_timestamp": kwargs["now"].isoformat(),
            "probability_publishable": False,
        }, ()

    monkeypatch.setattr(runtime, "_prediction_payload", package)
    monkeypatch.setattr(runtime, "_route_readiness", lambda *_a: {})
    monkeypatch.setattr(runtime, "_existing_thesis_directions", lambda *_a: set())
    monkeypatch.setattr(runtime, "_persist_prediction", lambda db, payload: writes.append(dict(payload)))
    market_api = SimpleNamespace(
        ScorePropRequest=lambda **kwargs: SimpleNamespace(**kwargs),
        score_prop=lambda req, identity: score_calls.append(req.direction) or {},
    )
    result = runtime.run_generic_forward_route(
        sport="NBA", stat_type="POINTS", max_snapshots=1,
        db=Query([scalar_row("POINTS")]), market_api=market_api,
        now=CAPTURE + timedelta(seconds=1), source_snapshot_id=SID,
    )
    assert result["status"] == "COMPLETED" and result["snapshots_considered"] == 1
    assert result["captured_forward_predictions"] == 2
    assert len(writes) == 2 and set(score_calls) == {"MORE", "LESS"}
    assert all(write["probability_publishable"] is False for write in writes)
    assert result["can_execute"] is False


def test_generic_exact_scalar_verified_snapshot_persists_team_and_opponent(monkeypatch):
    candidate = scalar_row("POINTS")
    candidate["role_status"]["opponent"] = "BOS"
    writes, score_calls = [], []
    now = CAPTURE + timedelta(seconds=1)
    monkeypatch.setattr(runtime, "_route_readiness", lambda *_a: {})
    monkeypatch.setattr(runtime, "_existing_thesis_directions", lambda *_a: set())
    monkeypatch.setattr(runtime, "_persist_prediction", lambda db, payload: writes.append(dict(payload)))

    def score_prop(req, identity):
        score_calls.append(req.direction)
        return {
            "research_only": True, "probability_publishable": False,
            "research_model_output": {
                "raw_specialist_probability": 0.6 if req.direction == "MORE" else 0.4,
                "provider_identity": runtime.PROVIDER,
                "model_family": "NBA_POINTS_TEST_V1",
                "model_artifact_version": "v1",
                "model_artifact_checksum": "a" * 64,
                "model_timestamp": now.isoformat(),
            },
        }

    market_api = SimpleNamespace(
        ScorePropRequest=lambda **kwargs: SimpleNamespace(**kwargs),
        score_prop=score_prop,
    )
    result = runtime.run_generic_forward_route(
        sport="NBA", stat_type="POINTS", max_snapshots=1,
        db=Query([candidate]), market_api=market_api,
        now=now, source_snapshot_id=SID,
    )
    assert result["status"] == "COMPLETED" and result["captured_forward_predictions"] == 2
    assert set(score_calls) == {"MORE", "LESS"} and len(writes) == 2
    assert all(write["team"] == "DEN" and write["opponent"] == "BOS" for write in writes)
    assert all(write["probability_publishable"] is False for write in writes)
    assert result["can_execute"] is False


@pytest.mark.parametrize("stat_type", ["POINTS", "REBOUNDS", "ASSISTS"])
def test_daily_confirmed_offer_handoff_dispatches_nba_scalar_exact_path(monkeypatch, stat_type):
    from v17 import daily_snapshot_runtime as daily
    from v17 import prop_forward_cohort_market_adapter as adapter

    calls = []
    monkeypatch.setattr(adapter, "ForwardCohortMarketAdapter", lambda api: api)

    def collect(**kwargs):
        calls.append(kwargs)
        return {
            "status": "HELD_EXACT_SNAPSHOT_INELIGIBLE", "snapshots_considered": 0,
            "captured_forward_predictions": 0, "held": 2,
            "blockers": ["EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"],
            "row_reconciliation": {"balanced": True},
        }

    monkeypatch.setattr(runtime, "run_generic_forward_route", collect)
    receipt = {
        "status": "READBACK_VERIFIED", "can_execute": False, "stat_type": stat_type,
        "capture": {
            "status": "READBACK_VERIFIED", "lineup_status": "confirmed",
            "availability_basis": "CONFIRMED_STARTER", "snapshot_blockers": [],
            "source_snapshot_id": SID,
        },
    }
    result = daily._score_just_confirmed_nba_offer(object(), object(), receipt)
    assert len(calls) == 1
    assert (calls[0]["sport"], calls[0]["stat_type"], calls[0]["max_snapshots"],
            calls[0]["source_snapshot_id"]) == ("NBA", stat_type, 1, SID)
    assert result["status"] == "HELD_EXACT_SNAPSHOT_INELIGIBLE"
    assert result["stat_type"] == stat_type
    assert result["blockers"] == ["EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"]
    assert result["can_execute"] is False


def test_daily_confirmed_offer_handoff_rejects_unsupported_stat_type(monkeypatch):
    from v17 import daily_snapshot_runtime as daily
    from v17 import prop_forward_cohort_market_adapter as adapter

    monkeypatch.setattr(adapter, "ForwardCohortMarketAdapter", lambda api: api)
    monkeypatch.setattr(runtime, "run_generic_forward_route",
                        lambda **_kw: pytest.fail("unsupported stat type must not score"))
    receipt = {
        "status": "READBACK_VERIFIED", "can_execute": False, "stat_type": "POINTS_REBOUNDS",
        "capture": {
            "status": "READBACK_VERIFIED", "lineup_status": "confirmed",
            "availability_basis": "CONFIRMED_STARTER", "snapshot_blockers": [],
            "source_snapshot_id": SID,
        },
    }
    result = daily._score_just_confirmed_pra(object(), object(), receipt)
    assert result["status"] == "UNSUPPORTED_EXACT_STAT_TYPE"
    assert result["stat_type"] == "POINTS_REBOUNDS"
    assert result["can_execute"] is False


def test_daily_confirmed_offer_handoff_holds_unverified_scalar_through_exact_path(monkeypatch):
    from v17 import daily_snapshot_runtime as daily
    from v17 import prop_forward_cohort_market_adapter as adapter

    class _Now(datetime):
        @classmethod
        def now(cls, tz=None):
            value = CAPTURE + timedelta(seconds=1)
            return value.astimezone(tz) if tz else value

    monkeypatch.setattr(daily, "datetime", _Now)
    monkeypatch.setattr(adapter, "ForwardCohortMarketAdapter", lambda api: api)
    monkeypatch.setattr(runtime, "_persist_prediction",
                        lambda *_a, **_k: pytest.fail("unverified offer must not persist"))
    receipt = {
        "status": "READBACK_VERIFIED", "can_execute": False, "stat_type": "POINTS",
        "capture": {
            "status": "READBACK_VERIFIED", "lineup_status": "confirmed",
            "availability_basis": "CONFIRMED_STARTER", "snapshot_blockers": [],
            "source_snapshot_id": SID,
        },
    }
    result = daily._score_just_confirmed_pra(Query([_prop_line_unverified_row()]), object(), receipt)
    assert result["status"] == "HELD_EXACT_SNAPSHOT_INELIGIBLE"
    assert result["snapshots_considered"] == 0
    assert result["captured_forward_predictions"] == 0
    assert result["blockers"] == ["EXACT_NBA_OFFICIAL_TIMING_UNVERIFIED"]
    assert result["can_execute"] is False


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
