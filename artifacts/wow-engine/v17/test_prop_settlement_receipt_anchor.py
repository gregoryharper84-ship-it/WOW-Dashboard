"""Settlement receipt anchors: chronology, push grading and team identity."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest

import v17.wnba_composite_settlement_overlay  # noqa: F401 - production overlay order
import v17.prop_settlement_receipt_anchor as anchor
from v17.prop_settlement_receipt_anchor import (
    SettlementReceiptAnchorRequest,
    install_settlement_receipt_anchor_route,
    verify_settlement_receipt_anchors,
)

PID = "8f885ed2-60f8-5f0f-a6b9-738d9ab11ba0"
SID = "75ef5bb2-aac8-5008-8b61-b8110d094ba7"
NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
START = "2026-12-26T21:30:00+00:00"
UNSET = object()


class _Response:
    status_code = 200

    def __init__(self, payload=None, text=""):
        self._payload = payload
        self.text = text
        self.content = text.encode()

    def json(self):
        return self._payload


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def select(self, *_a):
        return self

    order = select

    def in_(self, column, ids):
        self.rows = [row for row in self.rows if str(row[column]) in ids]
        return self

    def range(self, start, stop):
        self.rows = self.rows[start:stop + 1]
        return self

    def execute(self):
        return SimpleNamespace(data=self.rows)


class _ReadOnlyDb:
    """Has no insert, update, upsert, delete or rpc, so any write raises."""

    def __init__(self, **tables):
        self.tables = tables

    def table(self, name):
        return _Query(self.tables[name])


ROLES = {
    "MLB": {"official_game_pk": 824057, "team": "KC", "opponent": "CLE"},
    "NBA": {"official_game_id": "0022600409", "player_id": "1629636", "team": "LA Clippers",
            "opponent": "Indiana Pacers", "team_tricode": "LAC", "opponent_tricode": "IND"},
    "NFL": {"event_id": "401873145", "player": "Test Player", "provider_season": 2026,
            "verified_canonical_event_id": "2026_16_WAS_MIN", "provider_home_team": "MIN",
            "provider_away_team": "WSH", "team": "WSH", "opponent": "MIN"},
}
EVENTS = {"MLB": "PP-CLE-KC", "NBA": "NBA:0022600409", "NFL": "2026_16_WAS_MIN"}
STATS = {"MLB": "PITCHER_STRIKEOUTS", "NBA": "PRA", "NFL": "RECEIVING_YARDS"}


def _case(sport="MLB", *, line=4.0, direction="MORE", outcome=UNSET, role=None, **prediction):
    identity = {
        "event_id": EVENTS[sport], "event_start_time": START, "player": "Test Player",
        "sport": sport, "stat_type": STATS[sport], "line": line,
    }
    row = {
        **identity, "prediction_id": PID, "source_snapshot_id": SID, "direction": direction,
        "model_timestamp": "2026-12-26T01:38:02+00:00", "locked_at": "2026-12-26T01:38:10+00:00",
        "created_at": "2026-12-26T01:38:10+00:00", "team": None, "opponent": None,
        "model_provider_identity": "WOW_PROP_FITTED_MODEL_V1", "model_artifact_version": "V1",
        "model_artifact_checksum": "abc", "primary_failure_path": None, "evidence_source_kind": None,
        **prediction,
    }
    snapshot = {
        **identity, "source_snapshot_id": SID, "captured_at": "2026-12-26T01:37:55+00:00",
        "role_status": {**ROLES[sport], **(role or {})}, "opportunity_ledger": {},
    }
    stored = _outcome("PUSH", 4, None, push=True) if outcome is UNSET else outcome
    return row, snapshot, stored


def _outcome(result, actual, hit, *, push=False, void=False, **changes):
    return {
        "prediction_id": PID, "official_result": result, "actual_stat": actual, "hit": hit,
        "push": push, "void": void, "settlement_source": "https://official.example",
        "settlement_timestamp": "2026-12-27T06:20:27+00:00", **changes,
    }


def _source(sport="MLB", *, stat=4, team=None, other=None, final=True):
    """Fake official payloads. ``team`` and ``other`` replace the player's team and opponent."""
    def get(url, **_kwargs):
        if urlsplit(url).hostname == "statsapi.mlb.com":
            player = {"person": {"id": 1}, "stats": {"pitching": {"gamesStarted": 1, "strikeOuts": stat}}}
            return _Response({
                "gameData": {
                    "status": {"abstractGameState": "Final" if final else "Live"},
                    "players": {"ID1": {"fullName": "Test Player"}},
                    "teams": {"home": {"abbreviation": team or "KC"}, "away": {"abbreviation": other or "CLE"}},
                },
                "liveData": {"boxscore": {"teams": {"home": {"players": {"ID1": player}}, "away": {}}}},
            })
        if "boxscore_" in url:
            def row(person, points):
                return {"personId": person, "played": "1",
                        "statistics": {"points": points, "reboundsTotal": 0, "assists": 0}}
            return _Response({"game": {
                "gameId": "0022600409", "gameStatus": 3 if final else 2,
                "homeTeam": {"teamTricode": team or "LAC", "players": [row(1629636, stat)]},
                "awayTeam": {"teamTricode": other or "IND", "players": [row(7, 3)]},
            }})
        if "scoreboard" in url:
            return _Response({"events": [{
                "id": "401873145", "status": {"type": {"completed": final, "state": "post"}},
                "competitions": [{"competitors": [
                    {"homeAway": "home", "team": {"abbreviation": "MIN"}},
                    {"homeAway": "away", "team": {"abbreviation": "WSH"}},
                ]}],
            }]})
        if "weekly_rosters" in url:
            return _Response(text=(
                "season,team,position,status,full_name,week,game_type\n2026,WAS,WR,INA,Test Player,16,REG\n"
            ))
        name = "Someone Else" if stat is None else "Test Player"
        return _Response(text=(
            "player_display_name,game_id,season,week,team,opponent_team,passing_yards,rushing_yards,"
            "receiving_yards,rushing_tds,receiving_tds,special_teams_tds\n"
            f"{name},2026_16_WAS_MIN,2026,16,{team or 'WAS'},{other or 'MIN'},0,0,{stat or 0},0,0,0\n"
        ))
    return get


def _verify(case, get=None):
    row, snapshot, outcome = case
    db = _ReadOnlyDb(
        wow_predictions=[row],
        wow_prop_evidence_snapshots=[snapshot] if snapshot else [],
        wow_outcomes=outcome if isinstance(outcome, list) else [outcome] if outcome else [],
    )
    result = verify_settlement_receipt_anchors(
        SettlementReceiptAnchorRequest(prediction_ids=[PID]), db=db,
        http_get=get or _source(row["sport"]), now=NOW,
    )
    assert result["can_execute"] is False and result["outcomes_written"] == 0
    assert result["rows_in"] == result["rows_anchored"] + result["rows_held"] == 1
    return result["results"][0]


@pytest.mark.parametrize("direction", ["MORE", "LESS"])
def test_exact_line_push_anchors_in_both_directions(direction):
    out = _verify(_case(direction=direction))
    assert (out["status"], out["blockers"]) == ("ANCHORED", [])
    assert out["official_recheck"]["official_result"] == "PUSH"
    assert (out["team"], out["opponent"]) == ("KC", "CLE")


@pytest.mark.parametrize("outcome", [
    _outcome("HIT", 4, True),
    _outcome("MISS", 4, False),
    _outcome("PUSH", 4, False, push=True),
    _outcome("PUSH", 4, None),
])
def test_exact_line_graded_as_anything_but_a_push_holds(outcome):
    out = _verify(_case(outcome=outcome))
    assert out["status"] == "HOLD" and "PUSH_GRADE_MISMATCH" in out["blockers"]
    assert "OFFICIAL_GRADE_MISMATCH" in out["blockers"]


def test_push_claimed_off_the_line_holds():
    out = _verify(_case(outcome=_outcome("PUSH", 5, None, push=True)), _source(stat=5))
    assert "PUSH_GRADE_MISMATCH" in out["blockers"]


def test_wrong_side_grade_holds():
    out = _verify(_case(line=4.5, outcome=_outcome("HIT", 4, True)))
    assert "OUTCOME_GRADE_MISMATCH" in out["blockers"]


def test_stored_stat_that_differs_from_the_official_source_holds():
    out = _verify(_case(line=4.5, outcome=_outcome("HIT", 6, True)), _source(stat=5))
    assert out["blockers"] == ["OFFICIAL_GRADE_MISMATCH"]


@pytest.mark.parametrize("sport, line, stat", [("NBA", 28.5, 34), ("NFL", 9.5, 23)])
def test_nba_and_nfl_rows_anchor_with_canonical_team_codes(sport, line, stat):
    out = _verify(_case(sport, line=line, outcome=_outcome("HIT", stat, True)), _source(sport, stat=stat))
    assert (out["status"], out["blockers"]) == ("ANCHORED", [])
    assert (out["team"], out["opponent"]) == {"NBA": ("LAC", "IND"), "NFL": ("WAS", "MIN")}[sport]


def test_nfl_inactive_void_takes_its_team_from_the_roster():
    out = _verify(
        _case("NFL", line=9.5, outcome=_outcome("VOID_PLAYER_DNP", None, None, void=True)),
        _source("NFL", stat=None),
    )
    assert (out["status"], out["blockers"]) == ("ANCHORED", [])
    assert out["official_recheck"]["team"] == "WAS"


@pytest.mark.parametrize("sport", ["MLB", "NBA", "NFL"])
def test_official_team_or_opponent_mismatch_holds(sport):
    outcome = _outcome("HIT", 23, True)
    for change in ({"team": "ZZZ"}, {"other": "ZZZ"}):
        out = _verify(_case(sport, line=9.5, outcome=outcome), _source(sport, stat=23, **change))
        assert out["blockers"] == ["OFFICIAL_TEAM_MISMATCH"]


@pytest.mark.parametrize("role", [{"team": ""}, {"opponent": None}, {"opponent": "KC"}])
def test_missing_or_identical_team_and_opponent_holds(role):
    assert "TEAM_OPPONENT_UNPROVEN" in _verify(_case(role=role))["blockers"]


def test_persisted_team_that_contradicts_the_snapshot_holds():
    assert "TEAM_OPPONENT_CONFLICT" in _verify(_case(team="CLE"))["blockers"]
    assert _verify(_case(team="KC", opponent="CLE"))["status"] == "ANCHORED"


def test_nfl_teams_must_match_the_canonical_game_id():
    case = _case("NFL", line=9.5, outcome=_outcome("HIT", 23, True), role={"opponent": "DAL"})
    assert "TEAM_OPPONENT_CONFLICT" in _verify(case, _source("NFL", stat=23))["blockers"]


@pytest.mark.parametrize("change, blocker", [
    ({"locked_at": "2026-12-26T01:38:01+00:00"}, "RECEIPT_CHRONOLOGY_INVALID"),
    ({"locked_at": START}, "RECEIPT_CHRONOLOGY_INVALID"),
    ({"model_timestamp": "2026-12-26T01:37:00+00:00"}, "RECEIPT_CHRONOLOGY_INVALID"),
    ({"model_timestamp": None}, "RECEIPT_CHRONOLOGY_UNPROVEN"),
    ({"event_start_time": "2026-12-26T22:30:00+00:00"}, "RECEIPT_EVENT_START_MISMATCH"),
    ({"created_at": "2026-12-26T21:30:01+00:00"}, "RECEIPT_NOT_STORED_PREGAME"),
    ({"model_artifact_checksum": None}, "ARTIFACT_CHECKSUM_MISSING"),
    ({"model_provider_identity": "OTHER"}, "PREDICTION_PROVIDER_UNSUPPORTED"),
    ({"player": "Other Player"}, "SNAPSHOT_IDENTITY_MISMATCH"),
    ({"line": 5.0}, "SNAPSHOT_IDENTITY_MISMATCH"),
])
def test_unproven_receipt_holds(change, blocker):
    row, snapshot, outcome = _case()
    assert blocker in _verify(({**row, **change}, snapshot, outcome))["blockers"]


def test_snapshot_role_naming_another_player_holds():
    """The NFL adapter grades the role player, so it must be the frozen player."""
    case = _case("NFL", line=9.5, outcome=_outcome("HIT", 23, True), role={"player": "Other Player"})
    source = _source("NFL", stat=23)

    def get(url, **kwargs):
        response = source(url, **kwargs)
        response.text = response.text.replace("Test Player", "Other Player")
        return response

    out = _verify(case, get)
    assert out["official_recheck"]["official_result"] == "HIT"
    assert (out["status"], out["blockers"]) == ("HOLD", ["SNAPSHOT_IDENTITY_MISMATCH"])


def test_forward_marker_does_not_excuse_a_score_after_the_lock():
    out = _verify(_case(
        evidence_source_kind="IMMUTABLE_PREGAME_SETTLED", locked_at="2026-12-26T01:38:01+00:00",
    ))
    assert out["receipt_kind"] == "IMMUTABLE_FORWARD"
    assert out["blockers"] == ["RECEIPT_CHRONOLOGY_INVALID"]


@pytest.mark.parametrize("change, blocker", [
    ({"settlement_timestamp": "2026-12-26T20:00:00+00:00"}, "OUTCOME_TIMING_INVALID"),
    ({"settlement_timestamp": "2026-12-29T00:00:00+00:00"}, "OUTCOME_TIMING_INVALID"),
    ({"settlement_source": " "}, "OUTCOME_SOURCE_MISSING"),
    ({"actual_stat": None}, "OUTCOME_GRADE_UNPROVEN"),
    ({"void": True}, "OUTCOME_VOID_INCONSISTENT"),
])
def test_unproven_outcome_holds(change, blocker):
    assert blocker in _verify(_case(outcome=_outcome("PUSH", 4, None, **{"push": True, **change})))["blockers"]


def test_ungraded_direct_receipt_holds_and_is_not_settled():
    out = _verify(_case(outcome=None))
    assert out["blockers"] == ["OUTCOME_NOT_PERSISTED"]
    assert out["official_recheck"]["official_result"] == "PUSH"
    assert out["official_recheck"]["persisted_by_this_check"] is False


def test_missing_rows_and_duplicate_outcomes_hold():
    row, snapshot, outcome = _case()
    assert _verify((row, None, outcome))["blockers"] == ["SNAPSHOT_NOT_FOUND"]
    assert _verify(({**row, "prediction_id": SID}, snapshot, outcome))["blockers"] == ["PREDICTION_NOT_FOUND"]
    assert "OUTCOME_AMBIGUOUS" in _verify((row, snapshot, [outcome, outcome]))["blockers"]


def test_source_failure_or_unfinished_game_holds():
    def broken(url, **_kwargs):
        raise TimeoutError("source down")

    assert _verify(_case(), broken)["blockers"] == ["OFFICIAL_RECHECK_UNRESOLVED"]
    assert _verify(_case(), _source(final=False))["blockers"] == ["OFFICIAL_RECHECK_UNRESOLVED"]


def test_unsupported_route_holds():
    row, snapshot, outcome = _case()
    change = {"sport": "WNBA", "stat_type": "POINTS"}
    out = _verify(({**row, **change}, {**snapshot, **change}, outcome), _source())
    assert "OFFICIAL_RECHECK_NOT_SUPPORTED" in out["blockers"]


def test_route_is_authenticated_bounded_and_reports_read_failures(monkeypatch):
    calls = []

    def auth():
        calls.append(1)

    class _FailingDb:
        def table(self, _name):
            raise RuntimeError("down")

    app = FastAPI()
    for _ in range(2):
        install_settlement_receipt_anchor_route(app, auth_dependency=Depends(auth), db_client_fn=_FailingDb)
    assert sum(route.path == anchor.ROUTE_PATH for route in app.router.routes) == 1

    client = TestClient(app)
    failed = client.post(anchor.ROUTE_PATH, json={"prediction_ids": [PID]})
    assert failed.status_code == 503 and failed.json()["status"] == "SETTLEMENT_ANCHOR_READ_FAILED"
    assert failed.json()["boundary"] == "wow_predictions.select_settlement_receipt_anchor" and calls
    for ids in ([], ["not-a-uuid"], [PID] * (anchor.MAX_PREDICTION_IDS + 1)):
        assert client.post(anchor.ROUTE_PATH, json={"prediction_ids": ids}).status_code == 422
