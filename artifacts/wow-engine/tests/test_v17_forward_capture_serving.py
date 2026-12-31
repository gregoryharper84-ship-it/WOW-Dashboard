"""Frozen forward forecasts reach the team-event bridge as held research rows.

Incidents #1644 (NCAAB) and #1951 (NCAAF). The frozen candidate already scores
every upcoming D1 game into ``wow_v17_forward_evidence_captures``; the bridges
never read it. These tests pin that the bridge serves that exact forecast, that
every identity/chronology/bound defect withholds it, and that nothing here can
publish, rank or execute.
"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from v17 import daily_snapshot_runtime as daily
from v17 import forward_capture_serving as serving
from v17 import team_event_bridge_runtime as bridges
from v17.daily_response_contract import compact_row
from v17.team_event_probability_preservation import _annotate_probability_visibility

NOW = datetime.now(timezone.utc).replace(microsecond=0)
START = NOW + timedelta(hours=6)
CAPTURED = NOW - timedelta(hours=14)
BINS_DIR = Path(__file__).resolve().parents[1] / "data" / "forward_bound_calibrators"
CFG = {
    "NCAAB": {
        "event": "401920968", "home": "2413", "away": "2453",
        "home_name": "Morehead State Eagles", "away_name": "North Alabama Lions",
        "family": "NCAAB_RESULT_FORM_LOGIT_V1", "bound": "NCAAB_SELECTED_WILSON_LB_V1",
        "bins": "ncaab_selected_wilson_lb_v1.json", "request_event": "espn-401920968",
    },
    "NCAAF": {
        "event": "401874411", "home": "Washington", "away": "Arizona State",
        "home_name": "Washington Huskies", "away_name": "Arizona State Sun Devils",
        "family": "NCAAF_RESULT_FORM_LOGIT_V1", "bound": "NCAAF_SELECTED_WILSON_LB_V1",
        "bins": "ncaaf_selected_wilson_lb_v1.json", "request_event": "401874411",
    },
}
SPORTS = tuple(CFG)
SCORERS = {
    "NCAAB": bridges.score_ncaab_team_event_request,
    "NCAAF": bridges.score_ncaaf_team_event_request,
}
ORIGINAL_BLOCKER = {
    "NCAAB": "NCAAB_CANONICAL_SERVER_HYDRATION_UNAVAILABLE",
    "NCAAF": "NCAAF_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND",
}


class _Query:
    def __init__(self, rows):
        self.rows = list(rows)

    def select(self, *_a, **_k):
        return self

    def eq(self, key, value):
        self.rows = [r for r in self.rows if str(r.get(key)) == str(value)]
        return self

    def gt(self, key, value):
        self.rows = [r for r in self.rows if serving._aware(r[key]) > serving._aware(value)]
        return self

    def lt(self, key, value):
        self.rows = [r for r in self.rows if serving._aware(r[key]) < serving._aware(value)]
        return self

    def in_(self, key, values):
        self.rows = [r for r in self.rows if r.get(key) in values]
        return self

    def order(self, key, desc=False):
        self.rows = sorted(self.rows, key=lambda r: str(r.get(key)), reverse=desc)
        return self

    def limit(self, n):
        self.rows = self.rows[:n]
        return self

    def execute(self):
        return SimpleNamespace(data=self.rows)


class _DB:
    def __init__(self, tables):
        self.tables = tables
        self.reads = []

    def table(self, name):
        self.reads.append(name)
        return _Query(self.tables.get(name, []))

    def rpc(self, *_a, **_k):  # no certified NCAAF artifact exists
        return SimpleNamespace(execute=lambda: SimpleNamespace(
            data={"ok": False, "code": "NCAAF_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND"}))


def _bins(sport):
    payload = json.loads((BINS_DIR / CFG[sport]["bins"]).read_text())
    return payload["bins"] if isinstance(payload, dict) else payload


def _tables(sport):
    from v17.forward_evidence import bound_lower_bound

    cfg = CFG[sport]
    probabilities = {"HOME": 0.6900138218672535, "AWAY": 0.3099861781327465}
    side, lower = bound_lower_bound(probabilities, _bins(sport))
    inert = {"probability_publishable": False, "can_execute": False}
    return {
        "wow_v17_forward_evidence_registrations": [{
            "registration_id": "reg-1", "sport": sport, "league": sport,
            "market_family": "OUTRIGHT_WINNER", "cohort_role": "EVALUATION",
            "outcome_space": "BINARY_HOME_AWAY", "model_family": cfg["family"],
            "model_artifact_version": "artifact-v1", "artifact_checksum": "c" * 64, **inert,
        }],
        "wow_v17_forward_bound_calibrators": [{
            "bound_calibrator_id": cfg["bound"], "registration_id": "reg-1",
            "artifact_checksum": "c" * 64, "bins": _bins(sport),
        }],
        "wow_v17_forward_evidence_captures": [{
            "capture_id": "cap-1", "registration_id": "reg-1", "created_at": CAPTURED.isoformat(),
            "sport": sport, "league": sport, "official_event_id": cfg["event"],
            "event_start_time_utc": START.isoformat(), "home_participant": cfg["home"],
            "away_participant": cfg["away"], "identity_provider": "provider",
            "model_artifact_version": "artifact-v1", "artifact_checksum": "c" * 64,
            "probabilities": probabilities, "feature_payload_sha256": "f" * 64,
            "source_history_digest": "d" * 64, "bound_calibrator_id": cfg["bound"],
            "selected_outcome": side, "calibrated_lower_bound": lower,
            "rank_eligible": False, **inert,
        }],
        "wow_ncaaf_training_games": [],
    }


def _schedule():
    cfg = CFG["NCAAB"]
    return [{
        "game_id": cfg["event"], "home_id": cfg["home"], "away_id": cfg["away"],
        "home_display_name": cfg["home_name"], "away_display_name": cfg["away_name"],
        "home_short_display_name": "Morehead St", "away_short_display_name": "North Alabama",
        "home_location": "Morehead State", "away_location": "North Alabama",
        "home_name": "Eagles", "away_name": "Lions",
        "game_date_time": START.isoformat(), "time_valid": "true", "status_type_completed": "false",
    }]


def _req(sport, **overrides):
    cfg = CFG[sport]
    return SimpleNamespace(**{**dict(
        requester_host_identity="WOW_BETTING_ENGINE", candidate_family="OUTRIGHT_WINNER",
        decision_intent="BEST_SIDE", research_run_id="run-1", market_family="OUTRIGHT_WINNER",
        sport=sport, league=sport, official_event_id=cfg["request_event"], event_key=f"{sport}:1",
        home_team=cfg["home_name"], away_team=cfg["away_name"],
        event_start_time_utc=START.isoformat(), sport_specific_evidence={},
        latest_material_update_timestamp=None, source_snapshot_id="discovery:1",
    ), **overrides})


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    serving.reset_cache()
    monkeypatch.setattr(bridges._base_runtime, "_run_mandatory_scout_research",
                        lambda req: {"pass_scout_research_barrier": True})
    monkeypatch.setattr(serving, "_ncaab_schedule", lambda start: _schedule())
    yield
    serving.reset_cache()


def _api(db):
    return SimpleNamespace(get_client=lambda: db)


def _score(sport, tables=None, **overrides):
    return SCORERS[sport](_req(sport, **overrides), event_api=_api(_DB(tables or _tables(sport))))


@pytest.mark.parametrize("sport", SPORTS)
def test_frozen_forecast_is_served_unchanged_and_stays_held(sport):
    tables = _tables(sport)
    capture = tables["wow_v17_forward_evidence_captures"][0]
    out = _score(sport, tables)
    assert out["calibrated_home_probability"] == capture["probabilities"]["HOME"]
    assert out["calibrated_away_probability"] == capture["probabilities"]["AWAY"]
    assert out["selected_outcome"] == "HOME"
    assert out["selected_team"] == CFG[sport]["home_name"]
    assert out["selected_calibrated_probability"] == capture["probabilities"]["HOME"]
    assert out["selected_calibrated_lower_bound"] == capture["calibrated_lower_bound"]
    assert out["calibrated_home_lower_bound"] == capture["calibrated_lower_bound"]
    assert "calibrated_away_lower_bound" not in out  # never invented for the other side
    assert out["model_family"] == CFG[sport]["family"]
    assert out["model_version"] == "artifact-v1"
    assert out["immutable_model_timestamp"] == capture["created_at"]
    assert out["source_snapshot_id"] == "forward-capture:cap-1"
    assert out["code"] == out["terminal_label"] == "MODEL_RESEARCH_ONLY_HOLD"
    assert f"{sport}_MODEL_CANDIDATE_UNCERTIFIED" in out["blockers"]
    assert "OFFICIAL_PUBLICATION_NOT_CERTIFIED" in out["blockers"]
    assert out["global_terminal_authority"] == "V17_TERMINAL_REDUCER"
    for flag in ("probability_publishable", "rank_eligible", "can_execute"):
        assert out[flag] is False


@pytest.mark.parametrize("sport", SPORTS)
def test_away_selection_keeps_its_side(sport):
    from v17.forward_evidence import bound_lower_bound

    tables = _tables(sport)
    row = tables["wow_v17_forward_evidence_captures"][0]
    row["probabilities"] = {"HOME": 0.25, "AWAY": 0.75}
    row["selected_outcome"], row["calibrated_lower_bound"] = bound_lower_bound(row["probabilities"], _bins(sport))
    out = _score(sport, tables)
    assert out["selected_team"] == CFG[sport]["away_name"]
    assert out["calibrated_away_lower_bound"] == row["calibrated_lower_bound"]
    assert "calibrated_home_lower_bound" not in out


def _set_home_probability(tables, sport, home):
    from v17.forward_evidence import bound_lower_bound

    row = tables["wow_v17_forward_evidence_captures"][0]
    row["probabilities"] = {"HOME": home, "AWAY": 1.0 - home}
    row["selected_outcome"], row["calibrated_lower_bound"] = bound_lower_bound(row["probabilities"], _bins(sport))
    return row


def test_bound_above_its_own_probability_is_withheld_not_shown():
    """Production 2026-12-16: an NCAAB p of 0.928 was shown with lower bound 0.939.

    A frozen bin's Wilson lower can exceed the probabilities at its low end. The
    forecast stays; the bound does not. NCAAB now has a reviewed interval rule
    (tests/test_v17_ncaab_served_interval.py); every other sport still withholds.
    """
    tables = _tables("NCAAF")
    row = _set_home_probability(tables, "NCAAF", 0.878)
    assert row["calibrated_lower_bound"] > 0.878  # the stored defect, unchanged
    out = _score("NCAAF", tables)
    assert out["selected_calibrated_probability"] == 0.878
    assert not any(key.endswith("_lower_bound") for key in out)
    assert out["lower_bound_status"] == "WITHHELD_EXCEEDS_PROBABILITY"
    assert "FORWARD_CAPTURE_BOUND_EXCEEDS_PROBABILITY" in out["blockers"]
    assert out["probability_publishable"] is out["rank_eligible"] is out["can_execute"] is False


@pytest.mark.parametrize("sport", SPORTS)
def test_any_bound_shown_is_at_or_below_its_probability(sport):
    for step in range(501, 1000):
        serving.reset_cache()
        tables = _tables(sport)
        row = _set_home_probability(tables, sport, step / 1000)
        out = _score(sport, tables)
        shown = out.get("selected_calibrated_lower_bound")
        if sport == "NCAAB":  # the reviewed interval rule: always shown, never above the frozen bound
            assert shown <= row["calibrated_lower_bound"] == out["frozen_bin_wilson_lower"]
            assert shown <= out["selected_calibrated_probability"]
            assert out["lower_bound_status"] == "FROZEN_BIN_ENVELOPE"
        elif shown is None:
            assert row["calibrated_lower_bound"] > out["selected_calibrated_probability"]
        else:
            assert shown == row["calibrated_lower_bound"] <= out["selected_calibrated_probability"]
            assert out["lower_bound_status"] == "FROZEN_SELECTED_SIDE"


@pytest.mark.parametrize("sport", SPORTS)
def test_newest_capture_wins(sport):
    tables = _tables(sport)
    old = copy.deepcopy(tables["wow_v17_forward_evidence_captures"][0])
    old.update(capture_id="cap-0", created_at=(CAPTURED - timedelta(days=2)).isoformat(),
               probabilities={"HOME": 0.9, "AWAY": 0.1})
    tables["wow_v17_forward_evidence_captures"].insert(0, old)
    assert _score(sport, tables)["source_snapshot_id"] == "forward-capture:cap-1"


def _mutate(name, sport, tables, overrides):
    row = tables["wow_v17_forward_evidence_captures"][0]
    if name == "no_capture":
        tables["wow_v17_forward_evidence_captures"] = []
        return "FORWARD_CAPTURE_NOT_FOUND"
    if name == "no_registration":
        tables["wow_v17_forward_evidence_registrations"] = []
        return "FORWARD_CAPTURE_REGISTRATION_UNAVAILABLE"
    if name == "other_model_family":
        tables["wow_v17_forward_evidence_registrations"][0]["model_family"] = "SOMETHING_ELSE"
        return "FORWARD_CAPTURE_REGISTRATION_UNAVAILABLE"
    if name == "checksum":
        row["artifact_checksum"] = "e" * 64
        return "FORWARD_CAPTURE_ARTIFACT_MISMATCH"
    if name == "authority":
        row["probability_publishable"] = True
        return "FORWARD_CAPTURE_AUTHORITY_INVALID"
    if name == "swapped_teams":
        overrides.update(home_team=CFG[sport]["away_name"], away_team=CFG[sport]["home_name"])
        return "FORWARD_CAPTURE_TEAM_IDENTITY_MISMATCH"
    if name == "other_team":
        overrides["away_team"] = "Some Other School"
        return "FORWARD_CAPTURE_TEAM_IDENTITY_MISMATCH"
    if name == "start_moved":
        overrides["event_start_time_utc"] = (START + timedelta(hours=3)).isoformat()
        return "FORWARD_CAPTURE_START_MISMATCH"
    if name == "started":
        past = (NOW - timedelta(minutes=5)).isoformat()
        overrides["event_start_time_utc"] = past
        row["event_start_time_utc"] = past
        return "FORWARD_CAPTURE_EVENT_NOT_PREGAME"
    if name == "naive_start":
        overrides["event_start_time_utc"] = START.replace(tzinfo=None).isoformat()
        return "FORWARD_CAPTURE_EVENT_TIME_INVALID"
    if name == "future_capture":
        row["created_at"] = (NOW + timedelta(hours=1)).isoformat()
        return "FORWARD_CAPTURE_CHRONOLOGY_INVALID"
    if name == "probabilities":
        row["probabilities"] = {"HOME": 0.7, "AWAY": 0.7}
        return "FORWARD_CAPTURE_PROBABILITIES_INVALID"
    if name == "bound_missing":
        row.update(bound_calibrator_id=None, selected_outcome=None, calibrated_lower_bound=None)
        return "FORWARD_CAPTURE_BOUND_UNAVAILABLE"
    if name == "bound_tampered":
        row["calibrated_lower_bound"] = 0.99
        return "FORWARD_CAPTURE_BOUND_MISMATCH"
    if name == "bins_tampered":
        bins = copy.deepcopy(_bins(sport))
        bins[0]["wilson_lower"] = 0.5
        tables["wow_v17_forward_bound_calibrators"][0]["bins"] = bins
        return "FORWARD_CAPTURE_BOUND_UNAVAILABLE"
    raise AssertionError(name)


MUTATIONS = ("no_capture", "no_registration", "other_model_family", "checksum", "authority",
             "swapped_teams", "other_team", "start_moved", "started", "naive_start",
             "future_capture", "probabilities", "bound_missing", "bound_tampered", "bins_tampered")


@pytest.mark.parametrize("sport", SPORTS)
@pytest.mark.parametrize("name", MUTATIONS)
def test_every_defect_keeps_the_original_typed_hold(name, sport):
    tables, overrides = _tables(sport), {}
    expected = _mutate(name, sport, tables, overrides)
    with pytest.raises(HTTPException) as caught:
        _score(sport, tables, **overrides)
    detail = caught.value.detail
    assert ORIGINAL_BLOCKER[sport] in detail["blockers"]
    assert detail["forward_capture_status"] == expected
    assert not any(key.startswith(("calibrated_", "selected_")) for key in detail)
    for flag in ("probability_publishable", "rank_eligible", "can_execute"):
        assert detail[flag] is False


def test_ncaab_game_played_since_capture_withholds_the_old_forecast(monkeypatch):
    played = {**_schedule()[0], "game_id": "401999999", "away_id": "77", "status_type_completed": "true",
              "game_date_time": (CAPTURED + timedelta(hours=2)).isoformat()}
    monkeypatch.setattr(serving, "_ncaab_schedule", lambda start: [*_schedule(), played])
    with pytest.raises(HTTPException) as caught:
        _score("NCAAB")
    assert caught.value.detail["forward_capture_status"] == "FORWARD_CAPTURE_HISTORY_STALE"


def test_ncaaf_game_played_since_capture_withholds_the_old_forecast():
    tables = _tables("NCAAF")
    tables["wow_ncaaf_training_games"] = [{
        "official_event_id": "1", "home_team": "Oregon", "away_team": "Washington",
        "event_start_time": (CAPTURED + timedelta(hours=2)).isoformat(),
    }]
    with pytest.raises(HTTPException) as caught:
        _score("NCAAF", tables)
    assert caught.value.detail["forward_capture_status"] == "FORWARD_CAPTURE_HISTORY_STALE"


def test_game_played_before_capture_does_not_withhold():
    tables = _tables("NCAAF")
    tables["wow_ncaaf_training_games"] = [{
        "official_event_id": "1", "home_team": "Washington", "away_team": "Oregon",
        "event_start_time": (CAPTURED - timedelta(days=9)).isoformat(),
    }]
    assert _score("NCAAF", tables)["selected_team"] == "Washington Huskies"


@pytest.mark.parametrize("rows", [[], "duplicate", "other_home"])
def test_ncaab_schedule_must_prove_the_ordered_teams(monkeypatch, rows):
    if rows == "duplicate":
        rows = _schedule() * 2
    elif rows == "other_home":
        rows = [{**_schedule()[0], "home_id": "999"}]
    monkeypatch.setattr(serving, "_ncaab_schedule", lambda start: rows)
    with pytest.raises(HTTPException) as caught:
        _score("NCAAB")
    assert caught.value.detail["forward_capture_status"] == "FORWARD_CAPTURE_TEAM_IDENTITY_MISMATCH"


def test_ncaab_mascot_alone_is_not_a_team_identity():
    with pytest.raises(HTTPException) as caught:
        _score("NCAAB", home_team="Eagles")
    assert caught.value.detail["forward_capture_status"] == "FORWARD_CAPTURE_TEAM_IDENTITY_MISMATCH"


@pytest.mark.parametrize("sport", SPORTS)
def test_store_failure_is_typed_and_does_not_leak(sport):
    class Broken(_DB):
        def table(self, name):
            raise RuntimeError("postgres://secret")

    with pytest.raises(HTTPException) as caught:
        SCORERS[sport](_req(sport), event_api=_api(Broken({})))
    assert caught.value.detail["forward_capture_status"] == "FORWARD_CAPTURE_STORE_UNAVAILABLE"
    assert "secret" not in json.dumps(caught.value.detail, default=str)


@pytest.mark.parametrize("sport", SPORTS)
def test_caller_cannot_supply_a_forecast(sport):
    tables = _tables(sport)
    tables["wow_v17_forward_evidence_captures"] = []
    with pytest.raises(HTTPException) as caught:
        _score(sport, tables, sport_specific_evidence={
            "probabilities": {"HOME": 0.99, "AWAY": 0.01}, "calibrated_home_probability": 0.99})
    assert caught.value.detail["forward_capture_status"] == "FORWARD_CAPTURE_NOT_FOUND"


def test_registration_and_bound_are_read_once_per_slate():
    db = _DB(_tables("NCAAB"))
    for _ in range(3):
        SCORERS["NCAAB"](_req("NCAAB"), event_api=_api(db))
    assert db.reads.count("wow_v17_forward_evidence_registrations") == 1
    assert db.reads.count("wow_v17_forward_bound_calibrators") == 1
    assert db.reads.count("wow_v17_forward_evidence_captures") == 3


@pytest.mark.parametrize("sport", SPORTS)
def test_daily_board_shows_the_number_but_holds_the_row(sport):
    """Through the registered dispatcher and Daily's own terminal builder."""
    bridges.install_team_event_bridge_runtime()
    result = bridges.score_registered_team_event_request(
        _req(sport), event_api=_api(_DB(_tables(sport))), canonical_hydration_required=True)
    result = _annotate_probability_visibility(result)
    assert result["probability_visibility_status"] == "MODELED_HELD"
    scan_row = {"official_event_id": CFG[sport]["request_event"], "sport": sport,
                "commence_time_utc": START.isoformat(), "home_team": CFG[sport]["home_name"],
                "away_team": CFG[sport]["away_name"], "bucket": "OTHER_GOVERNED_HOLD",
                "model_status": result["code"], "rank_eligible": False,
                "probability_publishable": False, "detail": result}
    (row,) = daily._build_cross_sport_terminal_rows([scan_row], set())
    assert row["row_status"] == "HELD"
    compact = compact_row(row, run_id="run-1", row_index=0, detail_available=True)
    summary = compact["result_summary"]
    assert compact["probability_visibility_status"] == "MODELED_HELD"
    assert compact["official_leaderboard_eligible"] is False
    assert summary["selected_calibrated_lower_bound"] == result["selected_calibrated_lower_bound"]
    assert summary["calibrated_home_probability"] == result["calibrated_home_probability"]
    assert compact["probability_publishable"] is compact["can_execute"] is False


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
