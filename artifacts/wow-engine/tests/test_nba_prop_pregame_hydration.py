"""Focused tests for governed NBA pregame prop auto-hydration and scheduler wiring.

Covers:
- provider registration for exactly the 7 fitted scalar/composite routes
- unsupported routes (THREE_POINTERS_MADE, FANTASY_SCORE, etc.) still blocked
- full provenance (official game id, player id, source timestamps, feature_schema_version)
- missing lineup/availability and ruled-out typed holds
- identity mismatch and missing minutes/prior-games typed holds
- scheduler and acquire_daily_prop_snapshots NBA inclusion
- can_execute=false everywhere
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import pytest

import prop_auto_hydration_router as router
from pick_request_runtime import PickRequestRow, RawPropEvidence, _snapshot_payload, _validate_evidence
from v17 import daily_prop_acquisition as acquisition
from v17 import nba_prop_auto_hydration as nba_hydrator

NOW = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
EVENT_START_DT = NOW + timedelta(hours=6)
EVENT_START = EVENT_START_DT.isoformat()
SLATE_DATE_CHICAGO = EVENT_START_DT.astimezone(ZoneInfo("America/Chicago")).date().isoformat()
GAME_ID = "0022600311"
PLAYER_ID = "203999"
PLAYER_NAME = "Nikola Jokic"

FITTED_7_ROUTES = (
    "POINTS",
    "REBOUNDS",
    "ASSISTS",
    "PRA",
    "POINTS_REBOUNDS",
    "POINTS_ASSISTS",
    "REBOUNDS_ASSISTS",
)


class _FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeTable:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def upsert(self, row: dict[str, Any], on_conflict: str | None = None) -> "_FakeTable":
        self._rows.append(dict(row))
        return self

    def execute(self) -> dict[str, Any]:
        return {"data": self._rows}


class _FakeDB:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def table(self, name: str) -> _FakeTable:
        assert name == "wow_prop_evidence_snapshots"
        return _FakeTable(self.rows)


def _schedule_payload(*, game_status: int = 1) -> dict[str, Any]:
    return {
        "leagueSchedule": {
            "gameDates": [
                {
                    "gameDate": "12/02/2026 00:00:00",
                    "games": [
                        {
                            "gameId": GAME_ID,
                            "gameStatus": game_status,
                            "gameStatusText": "8:00 pm ET",
                            "gameDateTimeUTC": EVENT_START,
                            "homeTeam": {"teamId": 1610612743, "teamCity": "Denver", "teamName": "Nuggets", "teamTricode": "DEN"},
                            "awayTeam": {"teamId": 1610612747, "teamCity": "Los Angeles", "teamName": "Lakers", "teamTricode": "LAL"},
                        }
                    ],
                }
            ]
        }
    }


def _boxscore_payload(
    *,
    player_status: str | None = "ACTIVE",
    not_playing_reason: str | None = None,
    game_status: int = 1,
) -> dict[str, Any]:
    player_entry: dict[str, Any] = {
        "personId": PLAYER_ID,
        "name": PLAYER_NAME,
        "position": "C",
    }
    if player_status is not None:
        player_entry["status"] = player_status
    if not_playing_reason is not None:
        player_entry["notPlayingReason"] = not_playing_reason
    return {
        "game": {
            "gameId": GAME_ID,
            "gameStatus": game_status,
            "gameStatusText": "8:00 pm ET",
            "gameTimeUTC": EVENT_START,
            "homeTeam": {
                "teamId": 1610612743,
                "teamCity": "Denver",
                "teamName": "Nuggets",
                "teamTricode": "DEN",
                "players": [player_entry],
            },
            "awayTeam": {
                "teamId": 1610612747,
                "teamCity": "Los Angeles",
                "teamName": "Lakers",
                "teamTricode": "LAL",
                "players": [],
            },
        }
    }


def _gamelog_payload(*, games: int = 10, minutes_value: Any = "34:15") -> dict[str, Any]:
    headers = ["Player_ID", "Game_ID", "GAME_DATE", "MATCHUP", "MIN", "PTS", "REB", "AST"]
    rows = []
    for idx in range(games):
        game_day = (EVENT_START_DT - timedelta(days=idx + 2)).date().isoformat()
        rows.append(
            [
                int(PLAYER_ID),
                f"0022600{200 + idx:03d}",
                game_day,
                "DEN vs. OPP",
                minutes_value,
                26 + (idx % 3),
                12 + (idx % 2),
                9 + (idx % 2),
            ]
        )
    return {"resultSets": [{"name": "PlayerGameLog", "headers": headers, "rowSet": rows}]}


def _make_http_get(
    *,
    schedule: dict[str, Any] | None = None,
    boxscore: dict[str, Any] | None = None,
    gamelog: dict[str, Any] | None = None,
):
    sched = schedule if schedule is not None else _schedule_payload()
    box = boxscore if boxscore is not None else _boxscore_payload()
    log = gamelog if gamelog is not None else _gamelog_payload()

    def _http_get(url: str, **kwargs: Any) -> _FakeResponse:
        if "scheduleLeagueV2.json" in url:
            return _FakeResponse(sched)
        if f"boxscore_{GAME_ID}.json" in url:
            return _FakeResponse(box)
        if "playergamelog" in url:
            return _FakeResponse(log)
        if urlparse(url).hostname == "statsapi.mlb.com":
            return _FakeResponse({"dates": []})
        raise AssertionError(f"unexpected URL: {url}")

    return _http_get


@pytest.mark.parametrize("stat_type", FITTED_7_ROUTES)
def test_provider_registered_for_exact_7_fitted_routes(stat_type: str):
    assert router.provider_for_sport("NBA", stat_type) == router.NBA_PROVIDER
    assert nba_hydrator.CAN_EXECUTE is False


@pytest.mark.parametrize("stat_type", ["THREE_POINTERS_MADE", "FANTASY_SCORE", "STEALS", "BLOCKS", None])
def test_unsupported_nba_routes_remain_unregistered(stat_type: str | None):
    assert router.provider_for_sport("NBA", stat_type) == router.UNREGISTERED_PROVIDER


@pytest.mark.parametrize("stat_type,expected_first", [("POINTS", 26.0), ("PRA", 47.0)])
def test_hydrate_nba_prop_evidence_provenance_and_snapshot_contract(stat_type: str, expected_first: float):
    result = router.auto_hydrate_prop_evidence(
        sport="NBA",
        player=PLAYER_NAME,
        stat_type=stat_type,
        event_start_time=EVENT_START,
        http_get=_make_http_get(),
        now=NOW,
        opponent="LAL",
        canonical_event_id=f"NBA:{GAME_ID}",
    )
    assert nba_hydrator.CAN_EXECUTE is False
    assert len(result["game_log"]) == 10
    assert result["game_log"][0] == expected_first
    role = result["role_status"]
    assert role["official_game_id"] == GAME_ID
    assert role["player_id"] == PLAYER_ID
    assert role["provider_event_ids"] == {"NBA_OFFICIAL": GAME_ID}
    assert role["canonical_event_id"] == f"NBA:{GAME_ID}"
    assert role["identity_binding_status"] == "PASS"
    assert role["feature_schema_version"] == "PROP_FEATURES_V1"
    assert "PROP_FEATURES_V1" in result["rate_provenance"]
    assert set(result["source_timestamps"]) >= {
        "NBA_CDN_SCHEDULE_V2",
        "NBA_CDN_LIVEDATA_BOXSCORE",
        "NBA_STATS_PLAYER_GAME_LOG",
    }

    evidence = RawPropEvidence.model_validate(result)
    row = PickRequestRow(
        row_key=f"nba:{GAME_ID}:{PLAYER_NAME}:{stat_type}",
        event_id=f"NBA:{GAME_ID}",
        event_start_time=EVENT_START,
        sport="NBA",
        player=PLAYER_NAME,
        stat_type=stat_type,
        line=25.5,
        direction="MORE",
        evidence=evidence,
        source_type="AUTONOMOUS_DISCOVERY",
        platform=router.NBA_PROVIDER,
        opponent="LAL",
        source_capture_timestamp=NOW.isoformat(),
    )
    normalized = _validate_evidence(row, stat_type)
    snapshot_id, _fp, snapshot = _snapshot_payload(row, normalized)
    assert snapshot_id
    assert snapshot["sport"] == "NBA"
    assert snapshot["stat_type"] == stat_type


def test_missing_lineup_availability_fails_closed_with_typed_hold():
    with pytest.raises(router.PropAutoHydrationError) as exc:
        router.auto_hydrate_prop_evidence(
            sport="NBA",
            player=PLAYER_NAME,
            stat_type="POINTS",
            event_start_time=EVENT_START,
            http_get=_make_http_get(boxscore=_boxscore_payload(player_status=None)),
            now=NOW,
        )
    assert exc.value.code == "NBA_LINEUP_AVAILABILITY_MISSING"


def test_ruled_out_player_fails_closed_with_typed_hold():
    with pytest.raises(router.PropAutoHydrationError) as exc:
        router.auto_hydrate_prop_evidence(
            sport="NBA",
            player=PLAYER_NAME,
            stat_type="POINTS",
            event_start_time=EVENT_START,
            http_get=_make_http_get(
                boxscore=_boxscore_payload(player_status="INACTIVE", not_playing_reason="INJURY_ILLNESS")
            ),
            now=NOW,
        )
    assert exc.value.code == "NBA_PLAYER_RULED_OUT_OR_INACTIVE"


def test_missing_minutes_fails_closed_with_typed_hold():
    with pytest.raises(router.PropAutoHydrationError) as exc:
        router.auto_hydrate_prop_evidence(
            sport="NBA",
            player=PLAYER_NAME,
            stat_type="POINTS",
            event_start_time=EVENT_START,
            http_get=_make_http_get(gamelog=_gamelog_payload(games=10, minutes_value=None)),
            now=NOW,
        )
    assert exc.value.code == "NBA_RECENT_GAMES_INSUFFICIENT"


def test_identity_mismatch_opponent_fails_closed():
    with pytest.raises(router.PropAutoHydrationError) as exc:
        router.auto_hydrate_prop_evidence(
            sport="NBA",
            player=PLAYER_NAME,
            stat_type="POINTS",
            event_start_time=EVENT_START,
            http_get=_make_http_get(),
            now=NOW,
            opponent="BOS",
        )
    assert exc.value.code == "PROP_EVENT_IDENTITY_CONFLICT"


def test_acquire_daily_prop_snapshots_includes_nba_with_can_execute_false():
    db = _FakeDB()
    result = acquisition.acquire_daily_prop_snapshots(
        db=db,
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=7,
        now=NOW,
        http_get=_make_http_get(),
        include_nfl=False,
        include_nba=True,
    )
    assert result["can_execute"] is False
    assert result["persisted"] == 7
    assert result["source_results"]["NBA"][0]["persisted"] == 7
    assert len(db.rows) == 7
    assert {row["stat_type"] for row in db.rows} == set(FITTED_7_ROUTES)
    assert all(row["sport"] == "NBA" for row in db.rows)
    assert all(r["can_execute"] is False for r in result["receipts"])


def _failing_http_get(failing_fragment: str, *, status_code: int = 503, raise_exc: bool = False):
    healthy = _make_http_get()

    def _http_get(url: str, **kwargs: Any) -> _FakeResponse:
        if failing_fragment in url:
            if raise_exc:
                raise TimeoutError("upstream timed out")
            return _FakeResponse({}, status_code=status_code)
        return healthy(url, **kwargs)

    return _http_get


def _hydrate(http_get: Any, **overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "sport": "NBA",
        "player": PLAYER_NAME,
        "stat_type": "POINTS",
        "event_start_time": EVENT_START,
        "http_get": http_get,
        "now": NOW,
    }
    kwargs.update(overrides)
    return router.auto_hydrate_prop_evidence(**kwargs)


@pytest.mark.parametrize(
    "fragment,expected_code",
    [
        ("scheduleLeagueV2.json", "NBA_SCHEDULE_UNAVAILABLE"),
        (f"boxscore_{GAME_ID}.json", "NBA_BOXSCORE_UNAVAILABLE"),
        ("playergamelog", "NBA_GAMELOG_UNAVAILABLE"),
    ],
)
@pytest.mark.parametrize("raise_exc", [False, True])
def test_official_source_failures_fail_closed_with_typed_codes(
    fragment: str, expected_code: str, raise_exc: bool
):
    with pytest.raises(router.PropAutoHydrationError) as exc:
        _hydrate(_failing_http_get(fragment, raise_exc=raise_exc))
    assert exc.value.code == expected_code


def test_game_log_excludes_event_day_and_later_games():
    payload = _gamelog_payload(games=10)
    rowset = payload["resultSets"][0]["rowSet"]
    for offset_days, game_id in ((0, "0022600990"), (1, "0022600991")):
        day = (EVENT_START_DT.astimezone(ZoneInfo("America/New_York")) + timedelta(days=offset_days)).date()
        rowset.insert(0, [int(PLAYER_ID), game_id, day.isoformat(), "DEN vs. OPP", "36:00", 99, 30, 30])

    result = _hydrate(_make_http_get(gamelog=payload))

    assert 99.0 not in result["game_log"]
    assert len(result["game_log"]) == nba_hydrator.MIN_PRIOR_GAMES
    assert {row["game_id"] for row in result["box_score_log"]}.isdisjoint({"0022600990", "0022600991"})


def test_fewer_than_ten_prior_games_fails_closed():
    with pytest.raises(router.PropAutoHydrationError) as exc:
        _hydrate(_make_http_get(gamelog=_gamelog_payload(games=nba_hydrator.MIN_PRIOR_GAMES - 1)))
    assert exc.value.code == "NBA_RECENT_GAMES_INSUFFICIENT"
    assert exc.value.detail["games_found"] == nba_hydrator.MIN_PRIOR_GAMES - 1


def test_started_game_on_pregame_boxscore_fails_closed():
    with pytest.raises(router.PropAutoHydrationError) as exc:
        _hydrate(_make_http_get(boxscore=_boxscore_payload(game_status=2)))
    assert exc.value.code == "EVENT_ALREADY_STARTED"


def test_hydration_after_event_start_fails_closed():
    with pytest.raises(router.PropAutoHydrationError) as exc:
        _hydrate(_make_http_get(), now=EVENT_START_DT + timedelta(minutes=1))
    assert exc.value.code == "EVENT_ALREADY_STARTED"


class _FailingWriteDB:
    def table(self, name: str) -> "_FailingWriteDB":
        assert name == "wow_prop_evidence_snapshots"
        return self

    def upsert(self, row: dict[str, Any], on_conflict: str | None = None) -> "_FailingWriteDB":
        return self

    def execute(self) -> None:
        raise RuntimeError("write refused")


def test_daily_nba_snapshot_write_failure_is_held_not_persisted():
    result = acquisition.acquire_daily_prop_snapshots(
        db=_FailingWriteDB(),
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=7,
        now=NOW,
        http_get=_make_http_get(),
        include_nfl=False,
        include_nba=True,
    )
    nba = result["source_results"]["NBA"][0]
    assert nba["persisted"] == 0
    assert nba["held"] == 7
    assert nba["status"] == "RUN_INVALID_PROP_SNAPSHOT_WRITE_FAILURE"
    nba_receipts = [r for r in result["receipts"] if r["sport"] == "NBA"]
    assert len(nba_receipts) == 7
    assert {r["write_status"] for r in nba_receipts} == {"SNAPSHOT_WRITE_FAILED"}
    assert result["can_execute"] is False


def test_daily_nba_schedule_outage_is_data_unobtainable():
    db = _FakeDB()
    result = acquisition.acquire_daily_prop_snapshots(
        db=db,
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=7,
        now=NOW,
        http_get=_failing_http_get("scheduleLeagueV2.json"),
        include_nfl=False,
        include_nba=True,
    )
    nba = result["source_results"]["NBA"][0]
    assert nba["status"] == "DATA_UNOBTAINABLE"
    assert nba["attempted"] == 0
    assert db.rows == []
    assert result["can_execute"] is False


def test_mismatched_canonical_nba_event_alias_fails_closed():
    with pytest.raises(router.PropAutoHydrationError) as exc:
        _hydrate(_make_http_get(), opponent="LAL", canonical_event_id="NBA:0022600999")
    assert exc.value.code == "PROP_EVENT_IDENTITY_CONFLICT"
    assert exc.value.detail["provider"] == "NBA_OFFICIAL"
    assert exc.value.detail["provider_event_id"] == GAME_ID


OTHER_GAME_ID = "0022600312"


def _two_game_http_get(*, other_boxscore_status: int):
    schedule = _schedule_payload()
    schedule["leagueSchedule"]["gameDates"][0]["games"].append(
        {
            "gameId": OTHER_GAME_ID,
            "gameStatus": 1,
            "gameDateTimeUTC": EVENT_START,
            "homeTeam": {"teamId": 1610612738, "teamCity": "Boston", "teamName": "Celtics", "teamTricode": "BOS"},
            "awayTeam": {"teamId": 1610612752, "teamCity": "New York", "teamName": "Knicks", "teamTricode": "NYK"},
        }
    )
    healthy = _make_http_get(schedule=schedule)

    def _http_get(url: str, **kwargs: Any) -> _FakeResponse:
        if f"boxscore_{OTHER_GAME_ID}.json" in url:
            return _FakeResponse({}, status_code=other_boxscore_status)
        return healthy(url, **kwargs)

    return _http_get


def test_unrelated_boxscore_failure_does_not_block_opponent_pinned_player():
    result = _hydrate(_two_game_http_get(other_boxscore_status=503), opponent="LAL")
    assert result["role_status"]["official_game_id"] == GAME_ID
    assert len(result["game_log"]) == nba_hydrator.MIN_PRIOR_GAMES


def test_unrelated_boxscore_failure_without_opponent_still_fails_closed():
    with pytest.raises(router.PropAutoHydrationError) as exc:
        _hydrate(_two_game_http_get(other_boxscore_status=503))
    assert exc.value.code == "NBA_BOXSCORE_UNAVAILABLE"


def test_daily_nba_rotation_covers_a_slate_larger_than_the_budget():
    roster = [
        {"personId": str(203999 + idx), "name": name, "status": "ACTIVE"}
        for idx, name in enumerate(("Nikola Jokic", "Jamal Murray", "Aaron Gordon"))
    ]
    box = _boxscore_payload()
    box["game"]["homeTeam"]["players"] = roster
    http_get = _make_http_get(boxscore=box)

    seen: set[tuple[str, str]] = set()
    attempted = []
    for hour in range(3):
        result = acquisition.acquire_daily_prop_snapshots(
            db=_FakeDB(),
            requested_date=SLATE_DATE_CHICAGO,
            requested_timezone="America/Chicago",
            max_candidates=7,
            now=NOW + timedelta(hours=hour),
            http_get=http_get,
            include_nfl=False,
            include_nba=True,
        )
        nba_receipts = [r for r in result["receipts"] if r["sport"] == "NBA"]
        assert len(nba_receipts) == 7
        attempted.append(result["source_results"]["NBA"][0]["attempted"])
        seen |= {(r["player"], r["stat_type"]) for r in nba_receipts}

    assert attempted == [7, 7, 7]
    assert seen == {(p["name"], stat) for p in roster for stat in FITTED_7_ROUTES}
