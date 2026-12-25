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

from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx
import pytest

import prop_auto_hydration_router as router
from pick_request_runtime import PickRequestRow, RawPropEvidence, _snapshot_payload, _validate_evidence
from v17 import daily_prop_acquisition as acquisition
from v17 import nba_prop_auto_hydration as nba_hydrator
from v17 import nba_official_source_rights as rights
from v17 import nfl_prop_evidence_control_plane as nfl
from v17 import prop_evidence_acquisition_scheduler as scheduler


@pytest.fixture(autouse=True)
def _reviewed_offline_fixture_entitlement(monkeypatch):
    # Permissions are simulated only around the injected HTTP/DB fixtures.
    monkeypatch.setattr(rights, "nba_official_source_ready", lambda *purposes: True)
    monkeypatch.setattr(rights, "nba_official_source_url_allowed", lambda purpose, url: True)

NOW = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
EVENT_START_DT = NOW + timedelta(hours=6)
EVENT_START = EVENT_START_DT.isoformat()
SLATE_DATE_CHICAGO = EVENT_START_DT.astimezone(ZoneInfo("America/Chicago")).date().isoformat()
NEXT_SLATE_DATE = (date.fromisoformat(SLATE_DATE_CHICAGO) + timedelta(days=1)).isoformat()
NEXT_EVENT_START_DT = (
    datetime.combine(
        date.fromisoformat(NEXT_SLATE_DATE),
        datetime.min.time(),
        tzinfo=ZoneInfo("America/Chicago"),
    )
    + timedelta(hours=20)
)
NEXT_EVENT_START = NEXT_EVENT_START_DT.astimezone(timezone.utc).isoformat()
GAME_ID = "0022600311"
NEXT_GAME_ID = "0022600321"
PLAYER_ID = "203999"
PLAYER_NAME = "Nikola Jokic"


def _active_roster(
    names: tuple[str, ...], *, start_person_id: int = 203999
) -> list[dict[str, Any]]:
    return [
        {"personId": str(start_person_id + idx), "name": name, "status": "ACTIVE"}
        for idx, name in enumerate(names)
    ]


PRIMARY_ROSTER = _active_roster(("Nikola Jokic", "Jamal Murray", "Aaron Gordon"))
NEXT_ROTATION_ROSTER = _active_roster(
    tuple(f"Next Player {idx}" for idx in range(4)), start_person_id=204010
)
NEXT_TWO_PLAYER_ROSTER = _active_roster(
    ("Next Player 0", "Next Player 1"), start_person_id=204020
)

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


class _FakeResult:
    def __init__(self, data: list[dict[str, Any]]) -> None:
        self.data = data


class _FakeQuery:
    def __init__(
        self,
        rows: list[dict[str, Any]],
        query_log: list[tuple[str, list[Any]]] | None,
    ) -> None:
        self._rows = list(rows)
        self._query_log = query_log

    def in_(self, field: str, values: list[Any]) -> "_FakeQuery":
        if self._query_log is not None:
            self._query_log.append((field, list(values)))
        allowed = {str(value) for value in values}
        self._rows = [
            row for row in self._rows if str(row.get(field)) in allowed
        ]
        return self

    def execute(self) -> _FakeResult:
        return _FakeResult([dict(row) for row in self._rows])


class _FakeTable:
    def __init__(
        self,
        rows: list[dict[str, Any]],
        *,
        hidden_read_stat_types: set[str] | None = None,
        fail_readback: bool = False,
        fail_write_stat_types: set[str] | None = None,
        read_stat_type_overrides: dict[str, str] | None = None,
        query_log: list[tuple[str, list[Any]]] | None = None,
    ) -> None:
        self._rows = rows
        self._hidden_read_stat_types = hidden_read_stat_types or set()
        self._fail_readback = fail_readback
        self._fail_write_stat_types = fail_write_stat_types or set()
        self._read_stat_type_overrides = read_stat_type_overrides or {}
        self._query_log = query_log

    def upsert(self, row: dict[str, Any], on_conflict: str | None = None) -> "_FakeTable":
        if str(row.get("stat_type") or "") in self._fail_write_stat_types:
            raise RuntimeError("write refused")
        snapshot_id = row.get("source_snapshot_id")
        for index, current in enumerate(self._rows):
            if snapshot_id and current.get("source_snapshot_id") == snapshot_id:
                self._rows[index] = dict(row)
                return self
        self._rows.append(dict(row))
        return self

    def select(self, *_args: Any) -> _FakeQuery:
        if self._fail_readback:
            raise RuntimeError("readback unavailable")
        rows: list[dict[str, Any]] = []
        for row in self._rows:
            stat_type = str(row.get("stat_type") or "")
            if stat_type in self._hidden_read_stat_types:
                continue
            copied = dict(row)
            if stat_type in self._read_stat_type_overrides:
                copied["stat_type"] = self._read_stat_type_overrides[stat_type]
            rows.append(copied)
        return _FakeQuery(rows, self._query_log)

    def execute(self) -> _FakeResult:
        return _FakeResult(self._rows)


class _FakeDB:
    def __init__(
        self,
        *,
        hidden_read_stat_types: set[str] | None = None,
        fail_readback: bool = False,
        fail_write_stat_types: set[str] | None = None,
        read_stat_type_overrides: dict[str, str] | None = None,
    ) -> None:
        self.rows: list[dict[str, Any]] = []
        self.hidden_read_stat_types = hidden_read_stat_types or set()
        self.fail_readback = fail_readback
        self.fail_write_stat_types = fail_write_stat_types or set()
        self.read_stat_type_overrides = read_stat_type_overrides or {}
        self.readback_queries: list[tuple[str, list[Any]]] = []

    def table(self, name: str) -> _FakeTable:
        assert name == "wow_prop_evidence_snapshots"
        return _FakeTable(
            self.rows,
            hidden_read_stat_types=self.hidden_read_stat_types,
            fail_readback=self.fail_readback,
            fail_write_stat_types=self.fail_write_stat_types,
            read_stat_type_overrides=self.read_stat_type_overrides,
            query_log=self.readback_queries,
        )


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


def _gamelog_payload(
    *, games: int = 10, minutes_value: Any = "34:15", player_id: Any = PLAYER_ID
) -> dict[str, Any]:
    headers = ["Player_ID", "Game_ID", "GAME_DATE", "MATCHUP", "MIN", "PTS", "REB", "AST"]
    rows = []
    for idx in range(games):
        game_day = (EVENT_START_DT - timedelta(days=idx + 2)).date().isoformat()
        rows.append(
            [
                int(player_id),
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
    readback = result["canonical_readback"]
    assert readback["status"] == "PASS"
    assert readback["scope"] == "RECEIPT_SNAPSHOT_IDS_ONLY"
    assert readback["expected_rows"] == readback["verified_rows"] == 7
    assert readback["missing_count"] == 0
    assert readback["missing_snapshot_ids"] == []
    assert readback["routes_expected"] == 7
    assert readback["routes_persisted"] == readback["routes_readback_verified"] == 7
    assert readback["all_seven_routes_persisted"] is True
    assert readback["balanced"] is True
    assert readback["can_execute"] is False
    assert result["route_counts"] == {
        route: {"attempted": 1, "persisted": 1, "readback_verified": 1}
        for route in FITTED_7_ROUTES
    }
    assert len(db.readback_queries) == 1
    assert db.readback_queries[0][0] == "source_snapshot_id"
    assert set(db.readback_queries[0][1]) == {
        receipt["source_snapshot_id"] for receipt in result["receipts"]
    }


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


def _two_slate_http_get(
    *,
    primary_roster: list[dict[str, Any]] | None = None,
    next_roster: list[dict[str, Any]] | None = None,
    include_primary: bool = True,
):
    schedule = _schedule_payload()
    next_game = {
        "gameId": NEXT_GAME_ID,
        "gameStatus": 1,
        "gameDateTimeUTC": NEXT_EVENT_START,
        "homeTeam": {"teamId": 1610612743, "teamCity": "Denver", "teamName": "Nuggets", "teamTricode": "DEN"},
        "awayTeam": {"teamId": 1610612747, "teamCity": "Los Angeles", "teamName": "Lakers", "teamTricode": "LAL"},
    }
    games = schedule["leagueSchedule"]["gameDates"][0]["games"]
    if include_primary:
        games.append(next_game)
    else:
        games[:] = [next_game]
    primary_box = _boxscore_payload()
    if primary_roster is not None:
        primary_box["game"]["homeTeam"]["players"] = primary_roster
    next_box = _boxscore_payload()
    next_box["game"]["gameId"] = NEXT_GAME_ID
    next_box["game"]["gameTimeUTC"] = NEXT_EVENT_START
    if next_roster is not None:
        next_box["game"]["homeTeam"]["players"] = next_roster
    base_get = _make_http_get(schedule=schedule, boxscore=primary_box)

    def _http_get(url: str, **kwargs: Any) -> _FakeResponse:
        if f"boxscore_{NEXT_GAME_ID}.json" in url:
            return _FakeResponse(next_box)
        if "playergamelog" in url:
            params = kwargs.get("params")
            player_id = (
                params.get("PlayerID", PLAYER_ID)
                if isinstance(params, dict) else PLAYER_ID
            )
            return _FakeResponse(_gamelog_payload(player_id=player_id))
        return base_get(url, **kwargs)

    return _http_get


def test_scheduled_internal_daily_acquires_all_seven_nba_routes(monkeypatch):
    from v17 import daily_snapshot_runtime as daily_runtime
    from v17.daily_snapshot_oidc_bridge import InternalDailySnapshotRequest

    db = _FakeDB()
    calls = []
    real_acquire = daily_runtime.acquire_daily_prop_snapshots

    def acquire(**kwargs):
        calls.append(kwargs)
        return real_acquire(http_get=_make_http_get(), now=NOW, **kwargs)

    monkeypatch.setattr(daily_runtime, "acquire_daily_prop_snapshots", acquire)
    monkeypatch.setattr(daily_runtime, "_team_rows", lambda *_a, **_k: [])
    monkeypatch.setattr(daily_runtime, "_cross_sport_moneyline_rows", lambda *_a, **_k: None)
    monkeypatch.setattr(daily_runtime, "_run_nba_pra_offer_intake", lambda *_a, **_k: None)
    result = daily_runtime._run_daily_snapshot_impl(
        InternalDailySnapshotRequest(
            requested_slate_date=SLATE_DATE_CHICAGO,
            requested_timezone="America/Chicago",
            lanes=["MONEYLINE"], max_props=0, max_team_events=0,
            response_mode="COMPACT", include_nba=True,
        ),
        db=db, market_api=object(), event_api=object(),
    )
    assert len(calls) == 1
    assert calls[0]["include_nba"] is True
    assert calls[0]["include_nfl"] is False
    assert calls[0]["include_mlb"] is False
    assert calls[0]["nba_next_slate_date"] is None
    assert calls[0]["max_candidates"] == daily_runtime.NBA_FORWARD_EVIDENCE_DAILY_MAX_CANDIDATES
    assert callable(calls[0]["nba_should_stop"])
    assert calls[0]["nba_should_stop"]() is False
    acquisition_result = result["nba_forward_acquisition"]
    assert acquisition_result["status"] == "COMPLETED"
    assert acquisition_result["slate_dates"] == [SLATE_DATE_CHICAGO]
    assert acquisition_result["slate_counts"] == {
        SLATE_DATE_CHICAGO: {
            "attempted": 7, "persisted": 7, "readback_verified": 7,
        }
    }
    assert acquisition_result["persisted"] == 7
    assert acquisition_result["receipts_count"] == 7
    assert acquisition_result["receipts_inlined"] is False
    assert acquisition_result["canonical_readback"]["status"] == "PASS"
    assert acquisition_result["canonical_readback"]["verified_rows"] == 7
    assert acquisition_result["canonical_readback"]["all_seven_routes_persisted"] is True
    assert acquisition_result["canonical_readback"]["can_execute"] is False
    assert acquisition_result["route_counts"] == {
        route: {"attempted": 1, "persisted": 1, "readback_verified": 1}
        for route in FITTED_7_ROUTES
    }
    assert {row["stat_type"] for row in db.rows} == set(FITTED_7_ROUTES)
    assert all(row["sport"] == "NBA" for row in db.rows)
    assert result["prop_acquisition"] is None
    assert result["rows"] == []
    assert result["can_execute"] is False
    assert acquisition_result["can_execute"] is False


def test_scheduled_internal_daily_seeds_next_local_nba_slate_within_shared_budget(monkeypatch):
    from v17 import daily_snapshot_runtime as daily_runtime
    from v17.daily_snapshot_oidc_bridge import InternalDailySnapshotRequest

    roster = [
        {"personId": str(203999 + idx), "name": name, "status": "ACTIVE"}
        for idx, name in enumerate(("Nikola Jokic", "Jamal Murray", "Aaron Gordon"))
    ]
    db = _FakeDB()
    calls = []
    real_acquire = daily_runtime.acquire_daily_prop_snapshots

    def acquire(**kwargs):
        calls.append(kwargs)
        return real_acquire(
            http_get=_two_slate_http_get(primary_roster=roster), now=NOW, **kwargs
        )

    monkeypatch.setattr(daily_runtime, "acquire_daily_prop_snapshots", acquire)
    monkeypatch.setattr(daily_runtime, "_team_rows", lambda *_a, **_k: [])
    monkeypatch.setattr(daily_runtime, "_cross_sport_moneyline_rows", lambda *_a, **_k: None)
    monkeypatch.setattr(daily_runtime, "_run_nba_pra_offer_intake", lambda *_a, **_k: None)
    result = daily_runtime._run_daily_snapshot_impl(
        InternalDailySnapshotRequest(
            requested_slate_date=SLATE_DATE_CHICAGO,
            requested_timezone="America/Chicago",
            lanes=["MONEYLINE"], max_props=0, max_team_events=0,
            response_mode="COMPACT", include_nba=True,
            include_nba_next_slate=True,
        ),
        db=db, market_api=object(), event_api=object(),
    )
    assert len(calls) == 1
    assert calls[0]["include_nba"] is True
    assert calls[0]["include_nfl"] is False
    assert calls[0]["include_mlb"] is False
    assert calls[0]["nba_next_slate_date"] == NEXT_SLATE_DATE
    assert calls[0]["max_candidates"] == daily_runtime.NBA_FORWARD_EVIDENCE_DAILY_MAX_CANDIDATES
    assert callable(calls[0]["nba_should_stop"])
    acquisition_result = result["nba_forward_acquisition"]
    assert acquisition_result["status"] == "COMPLETED"
    assert acquisition_result["slate_dates"] == [SLATE_DATE_CHICAGO, NEXT_SLATE_DATE]
    assert acquisition_result["slate_counts"] == {
        SLATE_DATE_CHICAGO: {"attempted": 7, "persisted": 7, "readback_verified": 7},
        NEXT_SLATE_DATE: {"attempted": 7, "persisted": 7, "readback_verified": 7},
    }
    assert acquisition_result["attempted"] == acquisition_result["persisted"] == 14
    assert acquisition_result["route_counts"] == {
        route: {"attempted": 2, "persisted": 2, "readback_verified": 2}
        for route in FITTED_7_ROUTES
    }
    readback = acquisition_result["canonical_readback"]
    assert readback["status"] == "PASS"
    assert readback["expected_rows"] == readback["verified_rows"] == 14
    assert readback["routes_persisted"] == readback["routes_readback_verified"] == 7
    assert readback["all_seven_routes_persisted"] is True
    assert readback["balanced"] is True
    assert readback["can_execute"] is False
    assert acquisition_result["can_execute"] is False
    assert len(db.rows) == 14
    assert result["prop_acquisition"] is None
    assert result["rows"] == []
    assert result["can_execute"] is False


def test_daily_nba_acquisition_seeds_next_local_slate_within_shared_budget():
    roster = [
        {"personId": str(203999 + idx), "name": name, "status": "ACTIVE"}
        for idx, name in enumerate(("Nikola Jokic", "Jamal Murray", "Aaron Gordon"))
    ]
    db = _FakeDB()
    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=db,
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=14,
        now=NOW,
        http_get=_two_slate_http_get(primary_roster=roster),
        secondary_requested_date=NEXT_SLATE_DATE,
    )
    assert result["slate_dates"] == [SLATE_DATE_CHICAGO, NEXT_SLATE_DATE]
    assert result["slate_counts"] == {
        SLATE_DATE_CHICAGO: {"attempted": 7, "persisted": 7, "readback_verified": 7},
        NEXT_SLATE_DATE: {"attempted": 7, "persisted": 7, "readback_verified": 7},
    }
    assert result["primary_candidate_budget"] == 7
    assert result["secondary_candidate_budget"] == 7
    assert result["total_candidate_routes"] == 28
    assert result["attempted"] == result["persisted"] == 14
    assert result["held"] == 0
    assert result["can_execute"] is False
    readback = result["canonical_readback"]
    assert readback["status"] == "PASS"
    assert readback["expected_rows"] == readback["verified_rows"] == 14
    assert readback["routes_persisted"] == readback["routes_readback_verified"] == 7
    assert readback["all_seven_routes_persisted"] is True
    assert readback["balanced"] is True
    assert readback["can_execute"] is False
    assert result["route_counts"] == {
        route: {"attempted": 2, "persisted": 2, "readback_verified": 2}
        for route in FITTED_7_ROUTES
    }
    current = [r for r in result["receipts"] if r["event_id"] == f"NBA:{GAME_ID}"]
    next_slate = [r for r in result["receipts"] if r["event_id"] == f"NBA:{NEXT_GAME_ID}"]
    assert len(current) == len(next_slate) == 7
    assert {r["stat_type"] for r in current} == set(FITTED_7_ROUTES)
    assert {r["stat_type"] for r in next_slate} == set(FITTED_7_ROUTES)
    assert len(db.readback_queries) == 1
    assert db.readback_queries[0][0] == "source_snapshot_id"
    assert len(db.readback_queries[0][1]) == 14


def test_daily_nba_next_slate_shares_one_deadline_guard():
    urls: list[str] = []
    base_get = _two_slate_http_get()

    def http_get(url: str, **kwargs: Any) -> _FakeResponse:
        urls.append(url)
        return base_get(url, **kwargs)

    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=_FakeDB(),
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=14,
        now=NOW,
        http_get=http_get,
        should_stop=lambda: True,
        secondary_requested_date=NEXT_SLATE_DATE,
    )
    assert result["slate_dates"] == [SLATE_DATE_CHICAGO, NEXT_SLATE_DATE]
    assert result["attempted"] == result["persisted"] == 0
    assert result["stopped_early"] is True
    assert result["stop_reason"] == "NBA_DAILY_ACQUISITION_DEADLINE"
    assert "NBA_DAILY_ACQUISITION_DEADLINE" in result["blockers"]
    assert result["canonical_readback"]["status"] == "NO_PERSISTED_ROWS"
    assert result["canonical_readback"]["balanced"] is True
    assert len(urls) == 1
    assert "scheduleLeagueV2.json" in urls[0]


def test_daily_nba_next_slate_rotation_reaches_every_candidate():
    seen_next_players: set[str] = set()
    for hour in range(4):
        db = _FakeDB()
        result = acquisition._acquire_nba_daily_prop_snapshots(
            db=db,
            requested_date=SLATE_DATE_CHICAGO,
            requested_timezone="America/Chicago",
            max_candidates=14,
            now=NOW - timedelta(hours=6) + timedelta(hours=hour),
            http_get=_two_slate_http_get(
                primary_roster=PRIMARY_ROSTER,
                next_roster=NEXT_ROTATION_ROSTER,
            ),
            secondary_requested_date=NEXT_SLATE_DATE,
        )
        assert result["attempted"] == result["persisted"] == 14
        assert result["secondary_candidate_budget"] == 7
        assert result["canonical_readback"]["verified_rows"] == 14
        assert result["canonical_readback"]["all_seven_routes_persisted"] is True
        next_receipts = [
            receipt
            for receipt in result["receipts"]
            if receipt["event_id"] == f"NBA:{NEXT_GAME_ID}"
        ]
        assert len(next_receipts) == 7
        assert {receipt["stat_type"] for receipt in next_receipts} == set(FITTED_7_ROUTES)
        seen_next_players |= {receipt["player"] for receipt in next_receipts}
    assert seen_next_players == {f"Next Player {idx}" for idx in range(4)}


def test_daily_nba_next_slate_stops_when_deadline_expires_after_primary():
    checks = {"n": 0}

    def should_stop() -> bool:
        checks["n"] += 1
        return checks["n"] > 9

    db = _FakeDB()
    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=db,
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=14,
        now=NOW,
        http_get=_two_slate_http_get(
            primary_roster=PRIMARY_ROSTER,
            next_roster=NEXT_ROTATION_ROSTER,
        ),
        should_stop=should_stop,
        secondary_requested_date=NEXT_SLATE_DATE,
    )
    assert result["attempted"] == result["persisted"] == 7
    assert result["stopped_early"] is True
    assert result["stop_reason"] == "NBA_DAILY_ACQUISITION_DEADLINE"
    assert "NBA_DAILY_ACQUISITION_DEADLINE" in result["blockers"]
    assert {receipt["event_id"] for receipt in result["receipts"]} == {f"NBA:{GAME_ID}"}
    assert {receipt["stat_type"] for receipt in result["receipts"]} == set(FITTED_7_ROUTES)
    assert result["slate_counts"] == {
        SLATE_DATE_CHICAGO: {"attempted": 7, "persisted": 7, "readback_verified": 7},
        NEXT_SLATE_DATE: {"attempted": 0, "persisted": 0, "readback_verified": 0},
    }
    assert result["canonical_readback"]["status"] == "PASS"
    assert result["canonical_readback"]["expected_rows"] == 7
    assert result["canonical_readback"]["verified_rows"] == 7
    assert result["canonical_readback"]["all_seven_routes_persisted"] is True
    assert len(db.rows) == 7


def test_daily_nba_next_slate_uses_unused_primary_budget():
    db = _FakeDB()
    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=db,
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=14,
        now=NOW,
        http_get=_two_slate_http_get(
            next_roster=NEXT_TWO_PLAYER_ROSTER,
            include_primary=False,
        ),
        secondary_requested_date=NEXT_SLATE_DATE,
    )
    assert result["slate_dates"] == [SLATE_DATE_CHICAGO, NEXT_SLATE_DATE]
    assert result["primary_candidate_budget"] == 7
    assert result["secondary_candidate_budget"] == 14
    assert result["total_candidate_routes"] == 14
    assert result["attempted"] == result["persisted"] == 14
    assert {receipt["event_id"] for receipt in result["receipts"]} == {
        f"NBA:{NEXT_GAME_ID}"
    }
    assert {receipt["player"] for receipt in result["receipts"]} == {
        "Next Player 0", "Next Player 1",
    }
    assert result["slate_counts"] == {
        SLATE_DATE_CHICAGO: {"attempted": 0, "persisted": 0, "readback_verified": 0},
        NEXT_SLATE_DATE: {"attempted": 14, "persisted": 14, "readback_verified": 14},
    }
    assert result["route_counts"] == {
        route: {"attempted": 2, "persisted": 2, "readback_verified": 2}
        for route in FITTED_7_ROUTES
    }
    readback = result["canonical_readback"]
    assert readback["status"] == "PASS"
    assert readback["expected_rows"] == readback["verified_rows"] == 14
    assert readback["all_seven_routes_persisted"] is True
    assert readback["balanced"] is True
    assert readback["can_execute"] is False
    assert len(db.rows) == 14


def test_daily_nba_acquisition_stops_at_deadline_guard():
    roster = [
        {"personId": str(203999 + idx), "name": name, "status": "ACTIVE"}
        for idx, name in enumerate(("Nikola Jokic", "Jamal Murray", "Aaron Gordon"))
    ]
    box = _boxscore_payload()
    box["game"]["homeTeam"]["players"] = roster
    http_get = _make_http_get(boxscore=box)
    checks = {"n": 0}

    # One deadline check runs during discovery, then before each hydration attempt.
    def should_stop():
        checks["n"] += 1
        return checks["n"] > 4

    db = _FakeDB()
    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=db,
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=14,
        now=NOW,
        http_get=http_get,
        should_stop=should_stop,
    )
    assert result["attempted"] == 3
    assert result["persisted"] + result["held"] == 3
    assert len(result["receipts"]) == 3
    assert len(db.rows) == result["persisted"]
    assert result["stopped_early"] is True
    assert result["stop_reason"] == "NBA_DAILY_ACQUISITION_DEADLINE"
    assert "NBA_DAILY_ACQUISITION_DEADLINE" in result["blockers"]


def test_daily_nba_acquisition_deadline_during_discovery_stops_before_boxscore():
    urls: list[str] = []
    base_get = _make_http_get()

    def http_get(url: str, **kwargs: Any) -> _FakeResponse:
        urls.append(url)
        return base_get(url, **kwargs)

    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=_FakeDB(),
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=14,
        now=NOW,
        http_get=http_get,
        should_stop=lambda: True,
    )
    assert result["attempted"] == 0
    assert result["persisted"] == 0
    assert result["stopped_early"] is True
    assert result["stop_reason"] == "NBA_DAILY_ACQUISITION_DEADLINE"
    assert "NBA_DAILY_ACQUISITION_DEADLINE" in result["blockers"]
    assert len(urls) == 1
    assert "scheduleLeagueV2.json" in urls[0]


def test_daily_nba_canonical_readback_detects_missing_route_row():
    db = _FakeDB(hidden_read_stat_types={"ASSISTS"})
    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=db,
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=7,
        now=NOW,
        http_get=_make_http_get(),
    )
    readback = result["canonical_readback"]
    assert result["persisted"] == result["snapshot_write_succeeded"] == 7
    assert readback["status"] == "MISMATCH"
    assert readback["expected_rows"] == 7
    assert readback["verified_rows"] == 6
    assert readback["missing_count"] == 1
    assert readback["missing_snapshot_ids"] == [
        next(
            receipt["source_snapshot_id"]
            for receipt in result["receipts"]
            if receipt["stat_type"] == "ASSISTS"
        )
    ]
    assert readback["routes_persisted"] == 7
    assert readback["routes_readback_verified"] == 6
    assert readback["all_seven_routes_persisted"] is False
    assert readback["balanced"] is False
    assert readback["can_execute"] is False
    assert result["route_counts"]["ASSISTS"] == {
        "attempted": 1, "persisted": 1, "readback_verified": 0,
    }
    assert result["route_counts"]["POINTS"] == {
        "attempted": 1, "persisted": 1, "readback_verified": 1,
    }
    assert "NBA_DAILY_CANONICAL_READBACK_MISMATCH" in result["blockers"]
    assert result["status"] == "COMPLETED_WITH_SOURCE_BLOCKERS"


def test_daily_nba_canonical_readback_failure_is_typed_and_unbalanced():
    db = _FakeDB(fail_readback=True)
    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=db,
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=7,
        now=NOW,
        http_get=_make_http_get(),
    )
    readback = result["canonical_readback"]
    assert readback["status"] == "READBACK_FAILED"
    assert readback["expected_rows"] == 7
    assert readback["verified_rows"] == 0
    assert readback["missing_count"] == 7
    assert len(readback["missing_snapshot_ids"]) == 7
    assert readback["routes_readback_verified"] == 0
    assert readback["all_seven_routes_persisted"] is False
    assert readback["balanced"] is False
    assert result["route_counts"]["PRA"] == {
        "attempted": 1, "persisted": 1, "readback_verified": 0,
    }
    assert result["blockers"] == ["NBA_DAILY_CANONICAL_READBACK_FAILED:RuntimeError"]
    assert result["status"] == "COMPLETED_WITH_SOURCE_BLOCKERS"


def test_daily_nba_canonical_readback_queries_are_chunk_bounded():
    receipts = [
        {
            "sport": "NBA",
            "stat_type": acquisition.NBA_DAILY_STAT_TYPES[index % 7],
            "write_status": "SNAPSHOT_WRITE_SUCCEEDED",
            "source_snapshot_id": f"snap-{index:03d}",
        }
        for index in range(120)
    ]
    db = _FakeDB()
    db.rows.extend(
        {
            "source_snapshot_id": receipt["source_snapshot_id"],
            "sport": "NBA",
            "stat_type": receipt["stat_type"],
        }
        for receipt in receipts
    )
    readback, route_counts, blocker = acquisition._nba_daily_canonical_readback(
        db, receipts, acquisition.NBA_DAILY_STAT_TYPES
    )
    assert blocker is None
    assert acquisition.NBA_DAILY_CANONICAL_READBACK_CHUNK_SIZE == 50
    assert readback["status"] == "PASS"
    assert readback["expected_rows"] == readback["verified_rows"] == 120
    assert readback["all_seven_routes_persisted"] is True
    assert readback["balanced"] is True
    assert all(
        counts["attempted"] == counts["persisted"] == counts["readback_verified"] > 0
        for counts in route_counts.values()
    )
    assert [len(ids) for _, ids in db.readback_queries] == [50, 50, 20]
    assert all(field == "source_snapshot_id" for field, _ in db.readback_queries)


def test_daily_nba_readback_requires_canonical_row_route_match():
    db = _FakeDB(read_stat_type_overrides={"ASSISTS": "REBOUNDS"})
    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=db,
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=7,
        now=NOW,
        http_get=_make_http_get(),
    )
    readback = result["canonical_readback"]
    assert result["persisted"] == 7
    assert readback["status"] == "MISMATCH"
    assert readback["verified_rows"] == 6
    assert readback["missing_count"] == 1
    assert readback["missing_snapshot_ids"] == [
        next(
            receipt["source_snapshot_id"]
            for receipt in result["receipts"]
            if receipt["stat_type"] == "ASSISTS"
        )
    ]
    assert readback["routes_readback_verified"] == 6
    assert readback["all_seven_routes_persisted"] is False
    assert readback["balanced"] is False
    assert result["route_counts"]["ASSISTS"] == {
        "attempted": 1, "persisted": 1, "readback_verified": 0,
    }
    assert result["route_counts"]["REBOUNDS"] == {
        "attempted": 1, "persisted": 1, "readback_verified": 1,
    }
    assert "NBA_DAILY_CANONICAL_READBACK_MISMATCH" in result["blockers"]


def test_daily_nba_readback_rejects_duplicate_snapshot_identity():
    db = _FakeDB()
    db.rows.append({
        "source_snapshot_id": "dup-snap",
        "sport": "NBA",
        "stat_type": "POINTS",
    })
    receipts = [
        {
            "sport": "NBA",
            "stat_type": "POINTS",
            "write_status": "SNAPSHOT_WRITE_SUCCEEDED",
            "source_snapshot_id": "dup-snap",
        }
        for _ in range(2)
    ]
    readback, route_counts, blocker = acquisition._nba_daily_canonical_readback(
        db, receipts, acquisition.NBA_DAILY_STAT_TYPES
    )
    assert readback["status"] == "MISMATCH"
    assert readback["expected_rows"] == readback["verified_rows"] == 1
    assert readback["duplicate_receipt_count"] == 1
    assert readback["missing_count"] == 0
    assert readback["routes_persisted"] == 1
    assert readback["routes_readback_verified"] == 0
    assert readback["all_seven_routes_persisted"] is False
    assert readback["balanced"] is False
    assert route_counts["POINTS"] == {
        "attempted": 2, "persisted": 2, "readback_verified": 1,
    }
    assert blocker == "NBA_DAILY_CANONICAL_READBACK_MISMATCH"


def test_daily_nba_readback_is_bounded_to_successful_receipts():
    db = _FakeDB(fail_write_stat_types={"ASSISTS"})
    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=db,
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=7,
        now=NOW,
        http_get=_make_http_get(),
    )
    readback = result["canonical_readback"]
    assert result["persisted"] == 6
    assert result["snapshot_write_failed"] == result["held"] == 1
    assert readback["status"] == "PASS"
    assert readback["expected_rows"] == readback["verified_rows"] == 6
    assert readback["routes_persisted"] == readback["routes_readback_verified"] == 6
    assert readback["all_seven_routes_persisted"] is False
    assert readback["balanced"] is True
    assert result["route_counts"]["ASSISTS"] == {
        "attempted": 1, "persisted": 0, "readback_verified": 0,
    }
    assert result["status"] == "COMPLETED_WITH_ROW_BLOCKERS"
    assert len(db.readback_queries) == 1
    assert db.readback_queries[0][0] == "source_snapshot_id"
    queried_ids = set(db.readback_queries[0][1])
    assert len(queried_ids) == 6
    assert queried_ids == {
        receipt["source_snapshot_id"]
        for receipt in result["receipts"]
        if receipt["write_status"] == "SNAPSHOT_WRITE_SUCCEEDED"
    }


def test_scheduled_internal_daily_reports_nba_readback_mismatch(monkeypatch):
    from v17 import daily_snapshot_runtime as daily_runtime
    from v17.daily_snapshot_oidc_bridge import InternalDailySnapshotRequest

    db = _FakeDB(hidden_read_stat_types={"ASSISTS"})
    real_acquire = daily_runtime.acquire_daily_prop_snapshots

    def acquire(**kwargs):
        return real_acquire(http_get=_make_http_get(), now=NOW, **kwargs)

    monkeypatch.setattr(daily_runtime, "acquire_daily_prop_snapshots", acquire)
    monkeypatch.setattr(daily_runtime, "_team_rows", lambda *_a, **_k: [])
    monkeypatch.setattr(daily_runtime, "_cross_sport_moneyline_rows", lambda *_a, **_k: None)
    monkeypatch.setattr(daily_runtime, "_run_nba_pra_offer_intake", lambda *_a, **_k: None)
    result = daily_runtime._run_daily_snapshot_impl(
        InternalDailySnapshotRequest(
            requested_slate_date=SLATE_DATE_CHICAGO,
            requested_timezone="America/Chicago",
            lanes=["MONEYLINE"], max_props=0, max_team_events=0,
            response_mode="COMPACT", include_nba=True,
        ),
        db=db, market_api=object(), event_api=object(),
    )
    nba = result["nba_forward_acquisition"]
    assert nba["canonical_readback"]["status"] == "MISMATCH"
    assert nba["canonical_readback"]["verified_rows"] == 6
    assert nba["canonical_readback"]["all_seven_routes_persisted"] is False
    assert nba["route_counts"]["ASSISTS"]["readback_verified"] == 0
    assert "NBA_DAILY_CANONICAL_READBACK_MISMATCH" in nba["blockers"]
    assert "NBA_DAILY_CANONICAL_READBACK_MISMATCH" in result["blockers"]
    assert result["run_status"] == "COMPLETED_WITH_ACQUISITION_BLOCKERS"
    assert result["can_execute"] is False
    assert len(db.readback_queries) == 1
    assert len(db.readback_queries[0][1]) == 7


def test_daily_nba_acquisition_reuses_player_sources_across_seven_routes():
    urls: list[str] = []
    base_get = _make_http_get()

    def http_get(url: str, **kwargs: Any) -> _FakeResponse:
        urls.append(url)
        return base_get(url, **kwargs)

    db = _FakeDB()
    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=db,
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=7,
        now=NOW,
        http_get=http_get,
    )
    assert result["persisted"] == 7
    assert len(db.rows) == 7
    assert sum("scheduleLeagueV2.json" in url for url in urls) == 1
    assert sum(f"boxscore_{GAME_ID}.json" in url for url in urls) == 1
    assert sum("playergamelog" in url for url in urls) == 1
    assert len(urls) == 3


def test_truncated_daily_nba_passes_rotate_through_all_seven_routes():
    roster = [
        {"personId": str(203999 + idx), "name": name, "status": "ACTIVE"}
        for idx, name in enumerate(("Nikola Jokic", "Jamal Murray", "Aaron Gordon"))
    ]
    box = _boxscore_payload()
    box["game"]["homeTeam"]["players"] = roster
    http_get = _make_http_get(boxscore=box)
    seen: set[str] = set()
    for hour in range(7):
        checks = {"n": 0}

        def should_stop() -> bool:
            checks["n"] += 1
            return checks["n"] > 4

        result = acquisition._acquire_nba_daily_prop_snapshots(
            db=_FakeDB(),
            requested_date=SLATE_DATE_CHICAGO,
            requested_timezone="America/Chicago",
            max_candidates=14,
            now=NOW - timedelta(hours=6) + timedelta(hours=hour),
            http_get=http_get,
            should_stop=should_stop,
        )
        assert result["attempted"] == 3
        assert result["stopped_early"] is True
        seen |= {receipt["stat_type"] for receipt in result["receipts"]}
    assert seen == set(FITTED_7_ROUTES)


def test_daily_nba_only_acquisition_propagates_and_compacts_deadline_stop(monkeypatch):
    from v17.daily_response_contract import compact_acquisition

    stopped = {
        "status": "COMPLETED_WITH_SOURCE_BLOCKERS",
        "attempted": 3, "hydrated": 2, "persisted": 2, "held": 1,
        "snapshot_write_succeeded": 2, "snapshot_write_failed": 0,
        "explicit_prewrite_exclusions": 0,
        "receipts": [], "blockers": ["NBA_DAILY_ACQUISITION_DEADLINE"],
        "stopped_early": True,
        "stop_reason": "NBA_DAILY_ACQUISITION_DEADLINE",
        "can_execute": False,
    }
    monkeypatch.setattr(
        acquisition, "_acquire_nba_daily_prop_snapshots", lambda **_k: dict(stopped)
    )
    result = acquisition.acquire_daily_prop_snapshots(
        db=object(),
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=14,
        now=NOW,
        include_nba=True,
        include_mlb=False,
    )
    assert result["blockers"] == ["NBA_DAILY_ACQUISITION_DEADLINE"]
    assert result["stopped_early"] is True
    assert result["stop_reason"] == "NBA_DAILY_ACQUISITION_DEADLINE"
    compact = compact_acquisition(result)
    assert compact["stopped_early"] is True
    assert compact["stop_reason"] == "NBA_DAILY_ACQUISITION_DEADLINE"
    assert compact["can_execute"] is False


def test_daily_nba_only_acquisition_forwards_next_slate_date(monkeypatch):
    captured = {}

    def fake_nba(**kwargs):
        captured.update(kwargs)
        return {
            "status": "DATA_UNOBTAINABLE",
            "attempted": 0,
            "receipts": [],
            "blockers": ["NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"],
            "slate_dates": [SLATE_DATE_CHICAGO, NEXT_SLATE_DATE],
            "can_execute": False,
        }

    monkeypatch.setattr(acquisition, "_acquire_nba_daily_prop_snapshots", fake_nba)
    result = acquisition.acquire_daily_prop_snapshots(
        db=object(),
        requested_date=SLATE_DATE_CHICAGO,
        requested_timezone="America/Chicago",
        max_candidates=14,
        now=NOW,
        include_nba=True,
        include_mlb=False,
        nba_next_slate_date=NEXT_SLATE_DATE,
    )
    assert captured["secondary_requested_date"] == NEXT_SLATE_DATE
    assert captured["max_candidates"] == 14
    assert result["slate_dates"] == [SLATE_DATE_CHICAGO, NEXT_SLATE_DATE]
    assert result["can_execute"] is False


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



@pytest.mark.parametrize("entry", ["adapter", "router"])
def test_no_entitlement_blocks_before_nba_http_and_hydration(monkeypatch, entry):
    monkeypatch.setattr(rights, "nba_official_source_ready", lambda *purposes: False)
    http_calls = []
    hydration_calls = []

    def record_http(url, **kwargs):
        http_calls.append(url)
        return _make_http_get()(url, **kwargs)

    if entry == "adapter":
        with pytest.raises(nba_hydrator.NBAPropHydrationError) as exc:
            nba_hydrator.hydrate_nba_prop_evidence(
                player=PLAYER_NAME, stat_type="POINTS", event_start_time=EVENT_START,
                now=NOW, http_get=record_http,
            )
    else:
        original = router._hydrate_nba

        def record_hydration(**kwargs):
            hydration_calls.append(kwargs)
            return original(**kwargs)

        monkeypatch.setattr(router, "_hydrate_nba", record_hydration)
        with pytest.raises(router.PropAutoHydrationError) as exc:
            _hydrate(record_http)

    assert exc.value.code == "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"
    assert http_calls == []
    assert hydration_calls == []


def test_unauthorized_scheduled_nba_uses_no_http_write_or_candidate_budget(monkeypatch):
    monkeypatch.setattr(rights, "nba_official_source_ready", lambda *purposes: False)
    nfl_limits = []
    mlb_limits = []
    http_calls = []
    db = _FakeDB()

    def nfl_page(request, **kwargs):
        nfl_limits.append(request.max_candidates)
        return {"attempted": 0, "status": "COMPLETED"}

    def mlb_page(**kwargs):
        mlb_limits.append(kwargs["max_candidates"])
        return {"attempted": 0, "status": "COMPLETED"}

    def record_http(url, **kwargs):
        http_calls.append(url)
        return _make_http_get()(url, **kwargs)

    def acquire_offline(**kwargs):
        return acquisition.acquire_daily_prop_snapshots(now=NOW, http_get=record_http, **kwargs)

    monkeypatch.setattr(nfl, "acquire_nfl_forward_evidence_batch", nfl_page)
    monkeypatch.setattr(acquisition, "_acquire_mlb_daily_prop_snapshots", mlb_page)
    monkeypatch.setattr(scheduler, "acquire_daily_prop_snapshots", acquire_offline)
    result = scheduler._acquire_once(
        db_client_fn=lambda: db, requested_date=SLATE_DATE_CHICAGO,
        timezone_name="America/Chicago", max_candidates=10,
    )
    assert result["source_results"]["NBA"][0]["attempted"] == 0
    assert result["source_results"]["NBA"][0]["persisted"] == 0
    assert "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING" in result["blockers"]
    assert result["can_execute"] is False
    assert http_calls == []
    assert db.rows == []
    assert nfl_limits == [5]
    assert mlb_limits == [10]


def test_daily_nba_helper_blocks_before_http_without_rights(monkeypatch):
    monkeypatch.setattr(rights, "nba_official_source_ready", lambda *purposes: False)
    db = _FakeDB()
    http_calls = []

    def record_http(url, **kwargs):
        http_calls.append(url)
        return _make_http_get()(url, **kwargs)

    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=db, requested_date=SLATE_DATE_CHICAGO, requested_timezone="America/Chicago",
        max_candidates=7, now=NOW, http_get=record_http,
        secondary_requested_date=NEXT_SLATE_DATE,
    )
    assert result["slate_dates"] == [SLATE_DATE_CHICAGO, NEXT_SLATE_DATE]
    assert result["slate_counts"] == {
        SLATE_DATE_CHICAGO: {"attempted": 0, "persisted": 0, "readback_verified": 0},
        NEXT_SLATE_DATE: {"attempted": 0, "persisted": 0, "readback_verified": 0},
    }
    assert result["blockers"] == ["NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"]
    assert result["attempted"] == result["persisted"] == 0
    assert result["receipts"] == []
    assert result["canonical_readback"]["status"] == "NO_PERSISTED_ROWS"
    assert result["canonical_readback"]["balanced"] is True
    assert result["canonical_readback"]["all_seven_routes_persisted"] is False
    assert set(result["route_counts"]) == set(FITTED_7_ROUTES)
    assert all(
        counts == {"attempted": 0, "persisted": 0, "readback_verified": 0}
        for counts in result["route_counts"].values()
    )
    assert db.readback_queries == []
    assert http_calls == []
    assert db.rows == []


def test_last_mile_purpose_and_full_query_match_the_get(monkeypatch):
    checked = []
    requested = []

    def allow(purpose, url):
        checked.append((purpose, url))
        return True

    def handle_request(request):
        requested.append(str(request.url))
        fixture = _make_http_get()(str(request.url))
        return httpx.Response(fixture.status_code, json=fixture.json())

    monkeypatch.setattr(rights, "nba_official_source_url_allowed", allow)
    with httpx.Client(transport=httpx.MockTransport(handle_request), trust_env=False) as client:
        response = _hydrate(client.get, canonical_event_id=f"NBA:{GAME_ID}")
    assert response["role_status"]["canonical_event_id"] == f"NBA:{GAME_ID}"
    assert [purpose for purpose, _ in checked] == ["PREGAME_SCHEDULE", "PREGAME_BOXSCORE", "PREGAME_GAMELOG"]
    assert [url for _, url in checked] == requested
    assert httpx.URL(requested[-1]).params["PlayerID"] == PLAYER_ID


def test_provider_redirect_is_never_followed_even_with_client_default_enabled():
    requested = []

    def handle_request(request):
        requested.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://redirect.invalid/out-of-scope"})

    with httpx.Client(
        transport=httpx.MockTransport(handle_request), follow_redirects=True, trust_env=False,
    ) as client:
        with pytest.raises(router.PropAutoHydrationError) as exc:
            _hydrate(client.get)

    assert exc.value.code == "NBA_SCHEDULE_UNAVAILABLE"
    assert requested == [nba_hydrator.NBA_SCHEDULE_URL]


@pytest.mark.parametrize("denied", ["PREGAME_SCHEDULE", "PREGAME_BOXSCORE", "PREGAME_GAMELOG"])
def test_last_mile_denied_url_never_reaches_get(monkeypatch, denied):
    requested = []

    def deny_one(purpose, url):
        return purpose != denied

    def fake_get(url, **kwargs):
        requested.append(url)
        return _make_http_get()(url, **kwargs)

    monkeypatch.setattr(rights, "nba_official_source_url_allowed", deny_one)
    with pytest.raises(router.PropAutoHydrationError) as exc:
        _hydrate(fake_get)
    assert exc.value.code == "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"
    denied_url = {
        "PREGAME_SCHEDULE": nba_hydrator.NBA_SCHEDULE_URL,
        "PREGAME_BOXSCORE": nba_hydrator.NBA_BOXSCORE_URL_TEMPLATE.format(game_id=GAME_ID),
        "PREGAME_GAMELOG": nba_hydrator.NBA_PLAYER_GAMELOG_URL,
    }[denied]
    assert denied_url not in requested


@pytest.mark.parametrize("box_status,expected_code", [
    (None, "NBA_BOXSCORE_PREGAME_STATUS_UNVERIFIED"),
    (0, "NBA_BOXSCORE_PREGAME_STATUS_UNVERIFIED"),
    (True, "NBA_BOXSCORE_PREGAME_STATUS_UNVERIFIED"),
    ("1", "NBA_BOXSCORE_PREGAME_STATUS_UNVERIFIED"),
    (2, "EVENT_ALREADY_STARTED"),
    (3, "EVENT_ALREADY_STARTED"),
])
def test_exact_boxscore_phase_alone_is_required_before_gamelog(box_status, expected_code):
    box = _boxscore_payload()
    if box_status is None:
        box["game"].pop("gameStatus")
    else:
        box["game"]["gameStatus"] = box_status
    urls = []

    def record_get(url, **kwargs):
        urls.append(url)
        return _make_http_get(boxscore=box)(url, **kwargs)

    with pytest.raises(router.PropAutoHydrationError) as exc:
        _hydrate(record_get, canonical_event_id=f"NBA:{GAME_ID}")
    assert exc.value.code == expected_code
    assert urls == [
        nba_hydrator.NBA_SCHEDULE_URL,
        nba_hydrator.NBA_BOXSCORE_URL_TEMPLATE.format(game_id=GAME_ID),
    ]


@pytest.mark.parametrize("returned_id", [None, OTHER_GAME_ID, f" {GAME_ID} ", int(GAME_ID)])
def test_hydration_rejects_inexact_response_game_id_before_gamelog(returned_id):
    box = _boxscore_payload()
    box["game"]["gameId"] = returned_id
    urls = []

    def record_get(url, **kwargs):
        urls.append(url)
        return _make_http_get(boxscore=box)(url, **kwargs)

    with pytest.raises(router.PropAutoHydrationError) as exc:
        _hydrate(record_get, canonical_event_id=f"NBA:{GAME_ID}")
    assert exc.value.code == "PROP_EVENT_IDENTITY_CONFLICT"
    assert nba_hydrator.NBA_PLAYER_GAMELOG_URL not in urls


@pytest.mark.parametrize("game_overrides", [
    {"gameId": None},
    {"gameId": OTHER_GAME_ID},
    {"gameId": f" {GAME_ID} "},
    {"gameStatus": None},
    {"gameStatus": 0},
    {"gameStatus": True},
    {"gameStatus": "1"},
    {"gameStatus": 3},
])
def test_daily_nba_discovery_does_not_hydrate_or_write_unverified_box(game_overrides, monkeypatch):
    box = _boxscore_payload()
    box["game"].update(game_overrides)
    if game_overrides == {"gameStatus": None}:
        box["game"].pop("gameStatus")
    attempted = []
    db = _FakeDB()

    def record_hydration(**kwargs):
        attempted.append(kwargs)
        return _hydrate(_make_http_get(), canonical_event_id=f"NBA:{GAME_ID}")

    monkeypatch.setattr(acquisition, "auto_hydrate_prop_evidence", record_hydration)
    result = acquisition._acquire_nba_daily_prop_snapshots(
        db=db, requested_date=SLATE_DATE_CHICAGO, requested_timezone="America/Chicago",
        max_candidates=7, now=NOW, http_get=_make_http_get(boxscore=box),
    )

    assert result["attempted"] == result["persisted"] == 0
    assert result["receipts"] == []
    assert attempted == db.rows == []



@pytest.mark.parametrize("blocked_purpose", list(nba_hydrator.PREGAME_SOURCE_PURPOSES))
@pytest.mark.parametrize("entry", ["daily", "request"])
def test_last_http_revocation_prevents_nba_snapshot_write(monkeypatch, blocked_purpose, entry):
    import pick_request_runtime_core as core
    from types import SimpleNamespace

    revoked = False
    db = _FakeDB()
    all_urls = {}
    denied_urls = []
    hydrated = _make_http_get()

    def allow(purpose, url):
        if revoked and purpose == blocked_purpose:
            denied_urls.append(url)
            return False
        all_urls[purpose] = url
        return True

    def transport(url, **kwargs):
        nonlocal revoked
        reply = hydrated(url, **kwargs)
        if "playergamelog" in url:
            revoked = True
        return reply

    monkeypatch.setattr(rights, "nba_official_source_url_allowed", allow)
    if entry == "daily":
        result = acquisition._acquire_nba_daily_prop_snapshots(
            db=db, requested_date=SLATE_DATE_CHICAGO,
            requested_timezone="America/Chicago", max_candidates=1, now=NOW,
            http_get=transport,
        )
        assert result["receipts"][0]["terminal_reason"] == "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"
        assert result["receipts"][0]["write_status"] == "PREWRITE_EXCLUDED"
        assert result["snapshot_write_failed"] == 0
    else:
        def hydrate(**kwargs):
            return router.auto_hydrate_prop_evidence(
                **kwargs, http_get=transport, now=NOW,
            )

        monkeypatch.setattr(core, "auto_hydrate_prop_evidence", hydrate)
        monkeypatch.setattr(core, "_apply_portfolio_governance", lambda *a, **kw: None)
        invocations = []

        def unexpected(*args, **kwargs):
            invocations.append((args, kwargs))
            raise AssertionError("rights denial must not invoke research or scoring")

        monkeypatch.setattr(core, "_run_mandatory_scout_research", unexpected)
        endpoint = None

        def post(*args, **kwargs):
            def register(fn):
                nonlocal endpoint
                endpoint = fn
                return fn
            return register

        app = SimpleNamespace(router=SimpleNamespace(routes=[]), post=post)
        api = SimpleNamespace(
            prod=SimpleNamespace(
                PROP_CAPABILITY_KEY="PROPS",
                _runtime_capability=lambda *_: {"capability_status": "AVAILABLE"},
                base_api=SimpleNamespace(
                    _controlling_specialist_provider=lambda *_: {"controlling_specialist": "NBA"},
                ),
                get_client=lambda: db,
            ),
            _prop_route_artifact=lambda *_: {"ok": True, "code": "PROP_CERTIFIED_MODEL_ARTIFACT_READY"},
            score_prop=unexpected,
        )
        core.install_pick_request_routes(app, market_api=api, auth_dependency=None)
        result = endpoint(core.PickRequestBatch(
            response_mode="FULL",
            rows=[core.PickRequestRow(
                sport="NBA", event_id=f"NBA:{GAME_ID}", event_start_time=EVENT_START,
                player=PLAYER_NAME, stat_type="POINTS", line=25.5, direction="MORE",
            )],
        ), x_wow_model_identity=None)
        assert result["rows"][0]["terminal_status"] == "HELD"
        assert result["rows"][0]["code"] == "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"
        assert invocations == []
    assert revoked
    assert denied_urls == [all_urls[blocked_purpose]]
    assert db.rows == []



def test_caller_cannot_supply_a_source_trace_in_evidence_or_row():
    from pydantic import ValidationError

    raw = _hydrate(_make_http_get())
    assert "record_nba_pregame_sources" not in raw
    with pytest.raises(ValidationError):
        RawPropEvidence.model_validate({**raw, "record_nba_pregame_sources": []})
    with pytest.raises(ValidationError):
        PickRequestRow(
            sport="NBA", event_id=f"NBA:{GAME_ID}", event_start_time=EVENT_START,
            player=PLAYER_NAME, stat_type="POINTS", line=25.5, direction="MORE",
            record_nba_pregame_sources=[],
        )


def test_snapshot_without_a_complete_server_trace_fails_closed():
    with pytest.raises(nba_hydrator.NBAPropHydrationError) as exc:
        nba_hydrator.require_nba_pregame_snapshot_rights([])
    assert exc.value.code == "NBA_OFFICIAL_SOURCE_RIGHTS_MISSING"


def test_server_trace_cannot_be_used_after_actual_tipoff():
    traces = []
    _hydrate(_make_http_get(), record_nba_pregame_sources=traces.append)
    from dataclasses import replace
    expired = replace(traces[0], event_start=datetime.now(timezone.utc) - timedelta(seconds=1))
    with pytest.raises(nba_hydrator.NBAPropHydrationError) as exc:
        nba_hydrator.require_nba_pregame_snapshot_rights([expired])
    assert exc.value.code == "EVENT_ALREADY_STARTED"
