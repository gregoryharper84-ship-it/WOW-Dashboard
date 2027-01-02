"""PropLine NBA PRA offer intake (#1988): one exact pregame offer -> immutable snapshot + readback."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from urllib.parse import parse_qs, urlsplit

import pytest

import v17.nba_propline_lineup_probe as probe
import v17.nba_propline_pra_offer_intake as intake
from v17.interactive_runtime_optimizations import clear_interactive_runtime_caches

# The V17 evidence validator checks chronology against the real clock, so the
# fixture slate is anchored a minute in the past with the tip four hours ahead.
NOW = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)
TIP = NOW + timedelta(hours=4)


def _z(value):
    return value.isoformat().replace("+00:00", "Z")


TIP_DATE = probe._eastern_date(TIP).isoformat()
KEY = "test-secret-key-123"
PERMIT = intake.PropLineSourceUsePermit(
    owner_decision_receipt="test:owner-decision", decided_at=NOW - timedelta(hours=1),
    purposes=frozenset({"ODDS_PLAYER_PROPS", "PLAYER_GAME_LOG", "LINEUPS"}),
    automated_fetch=True, retention=True, derived_modeling=True, republication=False)

EVENTS = [{"id": "991179", "commence_time": _z(TIP),
           "home_team": "Atlanta Hawks", "away_team": "Boston Celtics"}]


def _player(pid, name, role="starter", status="expected"):
    return {"player_id": pid, "player_name": name, "position": "G", "role": role,
            "status": status, "since": _z(NOW - timedelta(hours=2))}


LINEUPS = {"games": [{"event_id": "991179", "game_date": TIP_DATE, "source_game_id": "0022601229",
                      "teams": [{"team_abbr": "ATL", "home": True,
                                 "players": [_player("nba:1630700", "Dyson Daniels")]},
                                {"team_abbr": "BOS", "home": False,
                                 "players": [_player("nba:1628369", "Jayson Tatum")]}]}]}


def _outcome(side, price, point=24.5, name="Dyson Daniels", pid="nba:1630700"):
    return {"name": side, "description": name, "price": price, "point": point, "player_id": pid}


class _ScheduleResponse:
    def __init__(self, status: int, payload):
        self.status_code = status
        self._payload = deepcopy(payload)
        self.content = json.dumps(payload).encode() if payload is not None else b""
        self.headers = {"Date": "Tue, 08 Dec 2026 20:00:00 GMT"}

    def json(self):
        return deepcopy(self._payload)


def _official_fetcher(*, schedule, status=200):
    def get(url, **kwargs):
        return _ScheduleResponse(status, schedule)
    return get


def _schedule_for(events, lineups):
    by_id = {g.get("event_id"): g for g in lineups.get("games", []) if isinstance(g, dict)}
    games = []
    for event in events:
        game = by_id.get(event.get("id"))
        if not isinstance(game, dict):
            continue
        teams = game.get("teams")
        if not isinstance(teams, list) or len(teams) != 2:
            continue
        home = [t for t in teams if isinstance(t, dict) and t.get("home") is True]
        away = [t for t in teams if isinstance(t, dict) and t.get("home") is False]
        if len(home) != 1 or len(away) != 1:
            continue
        games.append({"gameId": game.get("source_game_id"), "gameStatus": 1,
                      "gameDateTimeUTC": event.get("commence_time"),
                      "homeTeam": {"teamTricode": home[0].get("team_abbr")},
                      "awayTeam": {"teamTricode": away[0].get("team_abbr")}})
    return {"leagueSchedule": {"gameDates": [{"games": games}]}}


ODDS = {"id": "991179", "commence_time": _z(TIP),
        "bookmakers": [{"key": "draftkings", "title": "DraftKings",
                        "markets": [{"key": intake.MARKET_KEY, "last_update": _z(NOW - timedelta(minutes=5)),
                                     "outcomes": [_outcome("Over", -115), _outcome("Under", -105)]}]}]}


def _games(n=12, team="ATL"):
    rows = []
    for i in range(n):
        start = TIP - timedelta(days=2 * (i + 1))
        rows.append({"event_id": f"e{i}", "commence_time": _z(start),
                     "status": "final", "player_team": team, "opponent": "NYK", "season": "2026-27",
                     "stats": {"points": 10 + i, "rebounds": 5, "assists": 4, "minutes": 32.5}})
    return {"player_name": "Dyson Daniels", "games": rows}


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, table, op, payload=None):
        self.table, self.op, self.payload, self.filters = table, op, payload, []
        self._order, self._limit = None, None

    def select(self, _cols):
        return self

    def eq(self, column, value):
        self.filters.append((column, value))
        return self

    def order(self, column, desc=False):
        self._order = (column, desc)
        return self

    def limit(self, n):
        self._limit = n
        return self

    def execute(self):
        if self.op == "upsert":
            self.table.rows[self.payload["source_snapshot_id"]] = deepcopy(self.payload)
            self.table.upserts += 1
            return _Result([self.payload])
        rows = [r for r in self.table.rows.values() if all(r.get(c) == v for c, v in self.filters)]
        if self._order:
            key, desc = self._order
            rows.sort(key=lambda row: row[key], reverse=desc)
        if self._limit is not None:
            rows = rows[:self._limit]
        if self.table.corrupt_readback and ("source_snapshot_id", rows[0]["source_snapshot_id"] if rows else None) in self.filters:
            rows = [{**rows[0], "line": 99.5}]
        return _Result(deepcopy(rows))


class _Table:
    def __init__(self):
        self.rows, self.upserts, self.corrupt_readback = {}, 0, False

    def select(self, cols):
        return _Query(self, "select").select(cols)

    def upsert(self, payload, on_conflict=None):
        assert on_conflict == "source_snapshot_id"
        return _Query(self, "upsert", payload)


class _DB:
    def __init__(self):
        self.snapshots = _Table()

    def table(self, name):
        assert name == intake.SNAPSHOT_TABLE
        return self.snapshots


def _fetcher(*, events=EVENTS, lineups=LINEUPS, odds=ODDS, games=None, status=None, calls=None):
    games = _games() if games is None else games
    status = status or {}

    def fetch(url, _timeout):
        parts = urlsplit(url)
        assert parts.hostname == probe.PROPLINE_HOST and parts.scheme == "https"
        assert parse_qs(parts.query)["apiKey"] == [KEY]
        path = parts.path
        kind = ("ODDS" if path.endswith("/odds") else "LINEUPS" if path.endswith("/lineups")
                else "GAMES" if path.endswith("/games") else "EVENTS")
        if calls is not None:
            calls.append((kind, parse_qs(parts.query)))
        body = {"EVENTS": events, "LINEUPS": lineups, "ODDS": odds, "GAMES": games}[kind]
        return status.get(kind, 200), {"x-daily-remaining": "900", "x-daily-used": "100",
                                       "Date": "Tue, 08 Dec 2026 20:00:00 GMT"}, json.dumps(body).encode()
    return fetch


@pytest.fixture(autouse=True)
def _fresh_state():
    clear_interactive_runtime_caches()
    probe._QUOTA.update(remaining=None, observed_at=None)
    yield
    clear_interactive_runtime_caches()
    probe._QUOTA.update(remaining=None, observed_at=None)


def _run(db=None, *, permit=PERMIT, logs=None, clock_at=NOW, schedule=None, official_status=200, **kw):
    db = db or _DB()
    if schedule is None:
        schedule = _schedule_for(kw.get("events", EVENTS), kw.get("lineups", LINEUPS))
    out = intake.capture_nba_pra_offer(
        db, permit=permit, fetch=kw.pop("fetch", None) or _fetcher(**kw),
        official_http_get=kw.pop("official_http_get", None) or _official_fetcher(schedule=schedule, status=official_status),
        environ={probe.KEY_ENV: KEY},
        clock=lambda: clock_at, log=(logs.append if logs is not None else lambda _s: None))
    return db, out


def test_committed_permit_records_the_owner_decision():
    permit = intake.SOURCE_USE_PERMIT
    assert intake.source_use_authorized(permit)
    assert permit.owner_decision_receipt.endswith("#1988:issuecomment-7522600338")
    assert permit.republication is False and permit.purposes == intake.REQUIRED_PURPOSES


def test_without_a_permit_denies_without_any_call(monkeypatch):
    monkeypatch.setattr(intake, "SOURCE_USE_PERMIT", None)
    calls, logs = [], []
    db = _DB()
    out = intake.capture_nba_pra_offer(db, fetch=_fetcher(calls=calls), environ={probe.KEY_ENV: KEY},
                                       clock=lambda: NOW, log=logs.append)
    assert out["status"] == "PROPLINE_NBA_PROP_SOURCE_USE_NOT_AUTHORIZED"
    assert calls == [] and db.snapshots.upserts == 0 and out["can_execute"] is False


@pytest.mark.parametrize("change", [{"republication": True}, {"retention": False}, {"derived_modeling": False},
                                    {"automated_fetch": False}, {"owner_decision_receipt": " "},
                                    {"purposes": frozenset({"ODDS_PLAYER_PROPS", "LINEUPS"})},
                                    {"decided_at": datetime(2026, 12, 8)}])
def test_incomplete_permit_denies(change):
    permit = replace(PERMIT, **change)
    calls = []
    _db, out = _run(permit=permit, calls=calls)
    assert out["status"] == "PROPLINE_NBA_PROP_SOURCE_USE_NOT_AUTHORIZED" and calls == []


def test_missing_key_holds():
    out = intake.capture_nba_pra_offer(_DB(), permit=PERMIT, fetch=_fetcher(), environ={},
                                       clock=lambda: NOW, log=lambda _s: None)
    assert out["status"] == "PROPLINE_KEY_MISSING"


def test_freezes_one_exact_two_sided_offer_and_reads_it_back():
    calls, logs = [], []
    db, out = _run(calls=calls, logs=logs)
    capture = out["capture"]
    assert out["status"] == capture["status"] == "READBACK_VERIFIED"
    assert [k for k, _q in calls] == ["EVENTS", "LINEUPS", "ODDS", "GAMES"]
    assert calls[2][1]["markets"] == [intake.MARKET_KEY]
    assert db.snapshots.upserts == 1
    row = db.snapshots.rows[capture["source_snapshot_id"]]
    assert (row["event_id"], row["sport"], row["stat_type"], row["player"], row["line"]) == (
        "NBA:0022601229", "NBA", "PRA", "Dyson Daniels", 24.5)
    assert row["event_start_time"] == TIP.isoformat() and row["can_execute"] is False
    offer = row["opportunity_ledger"]["quoted_offer"]
    assert (offer["book"], offer["side"], offer["direction"], offer["market_key"]) == (
        "draftkings", "OVER", "MORE", intake.MARKET_KEY)
    assert offer["over"]["price_american"] == -115 and offer["under"]["price_american"] == -105
    assert offer["market_last_update"] == (NOW - timedelta(minutes=5)).isoformat()
    assert (offer["tip_basis"], offer["min_lead_minutes"]) == ("PROPLINE_BOOK_SCHEDULED_START", 10)
    assert offer["official_start_utc"] == TIP.isoformat()
    assert row["role_status"]["official_start_time_source"] == intake.OFFICIAL_TIP_SOURCE
    assert row["role_status"]["official_tip_receipt"]["verification_status"] == "PASS"
    assert row["source_timestamps"]["NBA_CDN_SCHEDULE_V2"] == NOW.isoformat()
    assert row["role_status"]["player_id"] == "1630700" and row["role_status"]["official_game_id"] == "0022601229"
    # Expected (not confirmed) starters are provisional and never read as clearance.
    assert row["role_status"]["availability"]["basis"] == "PROBABLE_STARTER"
    assert "PLAYER_AVAILABILITY_RECHECK_REQUIRED" in row["blockers"]
    # Ten most recent completed games before tip, most recent first, PTS+REB+AST.
    assert row["game_log"] == [float(10 + i + 9) for i in range(10)]
    assert all(b["components"] == {"PTS": 10 + i, "REB": 5, "AST": 4} for i, b in enumerate(row["box_score_log"]))
    assert KEY not in logs[-1] and logs[-1].startswith(intake.LOG_PREFIX)


def test_confirmed_starter_clears_availability():
    lineups = deepcopy(LINEUPS)
    lineups["games"][0]["teams"][0]["players"][0]["status"] = "confirmed"
    db, out = _run(lineups=lineups)
    row = db.snapshots.rows[out["capture"]["source_snapshot_id"]]
    assert row["role_status"]["availability"]["basis"] == "CONFIRMED_STARTER" and row["blockers"] == []


def test_one_sided_offer_is_not_used():
    odds = deepcopy(ODDS)
    odds["bookmakers"][0]["markets"][0]["outcomes"] = [_outcome("Over", -115)]
    db, out = _run(odds=odds)
    assert out["status"] == "NO_OFFER_FROZEN" and db.snapshots.upserts == 0
    assert out["holds"][0]["code"] == "NO_TWO_SIDED_PRA_OFFER"


@pytest.mark.parametrize("market_change", [{"last_update": _z(TIP + timedelta(minutes=5))},
                                           {"last_update": _z(NOW).rstrip("Z")},
                                           {"suspended_at": _z(NOW - timedelta(minutes=4))},
                                           {"key": "player_points"}])
def test_stale_unsuspended_and_exact_market_only(market_change):
    odds = deepcopy(ODDS)
    odds["bookmakers"][0]["markets"][0].update(market_change)
    db, out = _run(odds=odds)
    assert out["status"] == "NO_OFFER_FROZEN" and db.snapshots.upserts == 0


def test_game_log_excludes_post_tip_and_unplayed_games():
    games = _games(10)
    games["games"].append({"event_id": "late", "commence_time": _z(TIP), "status": "final",
                           "player_team": "ATL", "stats": {"points": 99, "rebounds": 0, "assists": 0, "minutes": 30}})
    games["games"].append({"event_id": "dnp", "commence_time": _z(TIP - timedelta(days=1)), "status": "final",
                           "player_team": "ATL", "stats": {"points": 0, "rebounds": 0, "assists": 0, "minutes": 0}})
    db, out = _run(games=games)
    row = db.snapshots.rows[out["capture"]["source_snapshot_id"]]
    assert row["game_log"] == [float(19 + i) for i in range(10)]  # no post-tip or 0-minute game


def test_insufficient_history_holds_without_write():
    db, out = _run(games=_games(9))
    assert out["status"] == "NO_OFFER_FROZEN" and db.snapshots.upserts == 0
    assert out["holds"][0]["code"] == "PROPLINE_RECENT_GAMES_INSUFFICIENT"


def test_missing_minutes_or_component_is_not_a_game():
    games = _games()
    for g in games["games"]:
        g["stats"].pop("minutes")
    db, out = _run(games=games)
    assert out["holds"][0]["code"] == "PROPLINE_RECENT_GAMES_INSUFFICIENT"
    assert out["holds"][0]["stats_keys"] == ["assists", "points", "rebounds"]


def test_current_team_must_match_lineup_team():
    db, out = _run(games=_games(team="NYK"))
    hold = out["holds"][0]
    assert hold["code"] == "PLAYER_CURRENT_TEAM_UNVERIFIED" and db.snapshots.upserts == 0
    assert hold["lineup_team"] == "ATL" and hold["latest_game_team_fields"] == {"team_abbr": "", "player_team": "NYK"}


def test_team_abbr_field_verifies_when_player_team_is_a_full_name():
    # Production 2026-12-08 17:47Z: offers for ATL starters held on PLAYER_CURRENT_TEAM_UNVERIFIED.
    games = _games(team="Atlanta Hawks")
    for g in games["games"]:
        g["team_abbr"] = "ATL"
    db, out = _run(games=games)
    assert out["status"] == "READBACK_VERIFIED" and db.snapshots.upserts == 1
    row = db.snapshots.rows[out["capture"]["source_snapshot_id"]]
    assert {b["team"] for b in row["box_score_log"]} == {"ATL"}


def test_neither_team_field_matching_still_holds():
    games = _games(team="Atlanta Hawks")
    for g in games["games"]:
        g["team_abbr"] = "NYK"
    db, out = _run(games=games)
    assert out["holds"][0]["code"] == "PLAYER_CURRENT_TEAM_UNVERIFIED" and db.snapshots.upserts == 0


def test_game_log_identity_must_match_offer_player():
    games = _games()
    games["player_name"] = "Daniel Dyson"
    _db, out = _run(games=games)
    assert out["holds"][0]["code"] == "GAME_LOG_PLAYER_IDENTITY_CONFLICT"


@pytest.mark.parametrize("player_change,code", [({"role": "bench"}, "PLAYER_ROLE_NOT_STARTER"),
                                                ({"status": "out"}, "PLAYER_LINEUP_STATUS_NOT_PLAYABLE"),
                                                ({"player_id": "espn:4432"}, "PLAYER_NOT_IN_LINEUP")])
def test_lineup_role_and_identity_gates(player_change, code):
    lineups = deepcopy(LINEUPS)
    lineups["games"][0]["teams"][0]["players"][0].update(player_change)
    db, out = _run(lineups=lineups)
    assert out["holds"][0]["code"] == code and db.snapshots.upserts == 0


def test_name_match_requires_namespaced_official_player_id():
    lineups, odds = deepcopy(LINEUPS), deepcopy(ODDS)
    lineups["games"][0]["teams"][0]["players"][0]["player_id"] = None
    for o in odds["bookmakers"][0]["markets"][0]["outcomes"]:
        o.pop("player_id")
    _db, out = _run(lineups=lineups, odds=odds)
    assert out["holds"][0]["code"] == "OFFICIAL_PLAYER_ID_MISSING"


@pytest.mark.parametrize("odds_change,code", [({"commence_time": _z(TIP + timedelta(minutes=30))}, "ODDS_EVENT_TIME_CONFLICT"),
                                              ({"id": "991180"}, "ODDS_EVENT_IDENTITY_CONFLICT")])
def test_odds_event_must_match_events_list(odds_change, code):
    odds = deepcopy(ODDS)
    odds.update(odds_change)
    _db, out = _run(odds=odds)
    assert out["holds"][0]["code"] == code


@pytest.mark.parametrize("game_change,code", [({"source_game_id": None}, "OFFICIAL_GAME_ID_MISSING"),
                                              ({"game_date": "2000-01-01"}, "LINEUP_GAME_DATE_MISMATCH"),
                                              ({"event_id": "1"}, "LINEUP_EVENT_NOT_LISTED")])
def test_official_game_identity_gates(game_change, code):
    lineups = deepcopy(LINEUPS)
    lineups["games"][0].update(game_change)
    calls = []
    db, out = _run(lineups=lineups, calls=calls)
    assert out["holds"][0]["code"] == code and db.snapshots.upserts == 0
    assert "ODDS" not in [k for k, _q in calls]


def test_official_game_id_not_in_schedule_is_held_before_odds():
    schedule = _schedule_for(EVENTS, LINEUPS)
    schedule["leagueSchedule"]["gameDates"][0]["games"][0]["gameId"] = "0022609999"
    calls = []
    db, out = _run(schedule=schedule, calls=calls)
    hold = out["holds"][0]
    assert hold["code"] == "OFFICIAL_GAME_START_TIME_UNVERIFIED"
    assert hold["reason"] == "OFFICIAL_GAME_ID_NOT_IN_SCHEDULE"
    assert db.snapshots.upserts == 0
    assert "ODDS" not in [k for k, _q in calls]


def test_official_schedule_team_mismatch_is_held_before_odds():
    schedule = _schedule_for(EVENTS, LINEUPS)
    schedule["leagueSchedule"]["gameDates"][0]["games"][0]["homeTeam"] = {"teamTricode": "NYK"}
    calls = []
    db, out = _run(schedule=schedule, calls=calls)
    assert out["holds"][0]["code"] == "OFFICIAL_SCHEDULE_TEAM_MISMATCH"
    assert db.snapshots.upserts == 0
    assert "ODDS" not in [k for k, _q in calls]


@pytest.mark.parametrize("game_status,code", [(2, "EVENT_ALREADY_STARTED"), (3, "EVENT_ALREADY_STARTED"),
                                              ("scheduled", "OFFICIAL_GAME_STATUS_INVALID")])
def test_official_schedule_wrong_game_status_is_held_before_odds(game_status, code):
    schedule = _schedule_for(EVENTS, LINEUPS)
    schedule["leagueSchedule"]["gameDates"][0]["games"][0]["gameStatus"] = game_status
    calls = []
    db, out = _run(schedule=schedule, calls=calls)
    assert out["holds"][0]["code"] == code
    assert db.snapshots.upserts == 0
    assert "ODDS" not in [k for k, _q in calls]


def test_official_schedule_http_failure_is_a_typed_hold_before_odds():
    calls = []
    db, out = _run(calls=calls, official_status=403)
    assert out["holds"][0]["code"] == "NBA_SCHEDULE_UNAVAILABLE"
    assert db.snapshots.upserts == 0
    assert "ODDS" not in [k for k, _q in calls]


def test_post_tip_official_start_is_held_before_odds():
    # Book start is still ahead, but the verified official tip has passed.
    clock_at = NOW.replace(hour=12, minute=0, second=0, microsecond=0)
    if clock_at > NOW:
        clock_at -= timedelta(days=1)
    official_tip = clock_at - timedelta(minutes=1)
    book_tip = clock_at + timedelta(minutes=13)
    events = [{**EVENTS[0], "commence_time": _z(book_tip)}]
    odds = deepcopy(ODDS)
    odds["commence_time"] = _z(book_tip)
    odds["bookmakers"][0]["markets"][0]["last_update"] = _z(clock_at - timedelta(minutes=5))
    lineups = deepcopy(LINEUPS)
    lineups["games"][0]["game_date"] = probe._eastern_date(book_tip).isoformat()
    schedule = _schedule_for(events, lineups)
    schedule["leagueSchedule"]["gameDates"][0]["games"][0]["gameDateTimeUTC"] = _z(official_tip)
    calls = []
    db, out = _run(clock_at=clock_at, events=events, lineups=lineups, odds=odds,
                   schedule=schedule, calls=calls)
    assert out["game_outcomes"][0]["status"] == "HELD"
    assert out["game_outcomes"][0]["reason"] == "EVENT_TOO_CLOSE_TO_OFFICIAL_TIP"
    assert db.snapshots.upserts == 0
    assert "ODDS" not in [k for k, _q in calls]


# The lead is measured to the verified official tip, so ten minutes is enough.
@pytest.mark.parametrize("clock_at", [TIP - timedelta(minutes=10), TIP - timedelta(minutes=5), TIP,
                                      TIP + timedelta(minutes=1)])
def test_no_capture_at_or_near_tip(clock_at):
    db, out = _run(clock_at=clock_at)
    assert out["status"] == "NO_UPCOMING_NBA_EVENT" and db.snapshots.upserts == 0


@pytest.mark.parametrize("book_offset", [0, 8])
def test_nineteen_minutes_before_official_tip_reaches_freeze_with_official_tip(monkeypatch, book_offset):
    # Book starts trail the official tip; the old 20-minute book-time lead lost
    # games whose lineups confirm 19 minutes before tip. The snapshot must use
    # the verified official tip, not the book start.
    book_tip = TIP + timedelta(minutes=book_offset)
    events = [{**EVENTS[0], "commence_time": _z(book_tip)}]
    odds = deepcopy(ODDS)
    odds["commence_time"] = _z(book_tip)
    seen = {}

    def freeze(db, **kw):
        seen.update(kw)
        return {"status": "READBACK_VERIFIED", "source_snapshot_id": "snap", "lineup_status": "confirmed",
                "availability_basis": "CONFIRMED_STARTER", "snapshot_blockers": [], "tip": kw["tip"].isoformat()}

    monkeypatch.setattr(intake, "_freeze", freeze)
    monkeypatch.setattr(intake, "_recent_games", lambda *a, **k: [1] * 10)
    schedule = _schedule_for(events, LINEUPS)
    schedule["leagueSchedule"]["gameDates"][0]["games"][0]["gameDateTimeUTC"] = _z(TIP)
    _db, out = _run(clock_at=TIP - timedelta(minutes=19), events=events, odds=odds, schedule=schedule)
    assert out["status"] == "READBACK_VERIFIED"
    assert seen["tip"] == TIP and seen["book_tip"] == book_tip


def test_already_frozen_offer_is_not_recaptured():
    calls = []
    db, first = _run()
    _db, second = _run(db, calls=calls)
    assert first["status"] == "READBACK_VERIFIED" and second["status"] == "NO_OFFER_FROZEN"
    assert db.snapshots.upserts == 1 and "GAMES" not in [k for k, _q in calls]


def test_readback_mismatch_is_reported():
    db = _DB()
    db.snapshots.corrupt_readback = True
    _db, out = _run(db)
    assert out["status"] == "READBACK_MISMATCH"


def test_provider_http_failure_is_typed():
    db, out = _run(status={"ODDS": 401})
    assert out["holds"][0]["code"] == "PROPLINE_ODDS_HTTP_401" and db.snapshots.upserts == 0
    _db, out = _run(status={"EVENTS": 429})
    assert out["status"] == "PROPLINE_EVENTS_HTTP_429"


def test_quota_floor_stops_before_any_call():
    probe._QUOTA.update(remaining=probe.DAILY_REMAINING_FLOOR - 1, observed_at=datetime.now(timezone.utc).date())
    calls = []
    _db, out = _run(calls=calls)
    assert out["status"] == "QUOTA_FLOOR_REACHED" and calls == []


def test_write_failure_never_raises():
    class _Broken(_DB):
        def table(self, name):
            raise RuntimeError("db down")
    _db, out = _run(_Broken())
    assert out["status"] == "NO_OFFER_FROZEN" or out["status"].startswith("INTAKE_ERROR_")
    assert out["can_execute"] is False


def test_daily_pass_wiring_is_isolated(monkeypatch, caplog):
    import inspect

    import v17.daily_snapshot_runtime as daily

    def boom(_db):
        raise ImportError("missing")
    monkeypatch.setattr(intake, "capture_nba_pra_offer", boom)
    daily._run_nba_pra_offer_intake(_DB(), object())  # must not raise into Daily
    assert "status=INTAKE_UNAVAILABLE error_type=ImportError" in caplog.text
    source = inspect.getsource(daily._run_daily_snapshot_impl)
    call = source.index("_run_nba_pra_offer_intake(db, market_api)")
    # After rows are scored, before the response, and on every pass: the hourly internal
    # Daily caller sends max_props=0 (team events only), which must not skip the intake.
    assert source.rindex("for row in prop_rows:", 0, call) < call < source.index("response = {")
    line = source[source.rindex("\n", 0, call) + 1:call]
    assert line == "    ", repr(line)  # top level of the function body: not under any condition


def test_daily_pass_without_permit_touches_nothing(monkeypatch):
    monkeypatch.setattr(intake, "SOURCE_USE_PERMIT", None)
    calls = []

    class _NoDB:
        def table(self, _name):
            calls.append("db")
            raise AssertionError("no DB access without a permit")
    out = intake.capture_nba_pra_offer(_NoDB(), fetch=_fetcher(calls=calls), environ={probe.KEY_ENV: KEY},
                                       clock=lambda: NOW, log=lambda _s: None)
    assert out["status"] == "PROPLINE_NBA_PROP_SOURCE_USE_NOT_AUTHORIZED" and calls == []


def _confirmed_lineup(since):
    lineups = deepcopy(LINEUPS)
    lineup_player = lineups["games"][0]["teams"][0]["players"][0]
    lineup_player.update(status="confirmed", since=_z(since))
    return lineups


def test_fresh_confirmed_starter_creates_new_snapshot_without_rewriting_provisional():
    first_at = NOW - timedelta(minutes=2)
    db, first = _run(clock_at=first_at)
    first_id = first["capture"]["source_snapshot_id"]
    first_row = deepcopy(db.snapshots.rows[first_id])
    assert first_row["blockers"] == ["PLAYER_AVAILABILITY_RECHECK_REQUIRED"]
    clear_interactive_runtime_caches()
    db, second = _run(db, lineups=_confirmed_lineup(NOW - timedelta(minutes=1)))
    assert second["status"] == "READBACK_VERIFIED"
    second_id = second["capture"]["source_snapshot_id"]
    assert second_id != first_id and db.snapshots.upserts == 2
    assert db.snapshots.rows[first_id] == first_row
    assert db.snapshots.rows[second_id]["blockers"] == []
    assert db.snapshots.rows[second_id]["role_status"]["availability"]["basis"] == "CONFIRMED_STARTER"
    assert db.snapshots.rows[second_id]["can_execute"] is False
    clear_interactive_runtime_caches()
    db, third = _run(db, lineups=_confirmed_lineup(NOW - timedelta(minutes=1)))
    assert third["status"] == "NO_OFFER_FROZEN" and db.snapshots.upserts == 2


@pytest.mark.parametrize("change", ["old_since", "different_book", "other_hold", "wrong_player"])
def test_confirmation_does_not_clear_conflicting_or_other_held_evidence(change):
    db, first = _run(clock_at=NOW - timedelta(minutes=2))
    prior = db.snapshots.rows[first["capture"]["source_snapshot_id"]]
    since = NOW - timedelta(minutes=1)
    if change == "old_since":
        since = NOW - timedelta(minutes=3)
    elif change == "different_book":
        prior["opportunity_ledger"]["quoted_offer"]["book"] = "other"
    elif change == "other_hold":
        prior["blockers"].append("UNRELATED_HOLD")
    elif change == "wrong_player":
        prior["role_status"]["availability"]["athlete_id"] = "999"
    before = deepcopy(prior)
    clear_interactive_runtime_caches()
    db, second = _run(db, lineups=_confirmed_lineup(since))
    assert second["status"] == "NO_OFFER_FROZEN" and db.snapshots.upserts == 1
    assert db.snapshots.rows[first["capture"]["source_snapshot_id"]] == before


def test_cached_lineup_is_not_a_newer_confirmation_receipt():
    db, first = _run(clock_at=NOW - timedelta(minutes=2))
    # The cached expected slate is still authoritative for this invocation;
    # it must not be transformed into a confirmed successor.
    db, second = _run(db, lineups=_confirmed_lineup(NOW - timedelta(minutes=1)))
    assert second["status"] == "NO_OFFER_FROZEN" and db.snapshots.upserts == 1


@pytest.mark.parametrize(
    ("first_history_usable", "first_status", "third_lineup_valid"),
    [(True, "expected", True), (False, "expected", True),
     (True, "official", True), (True, "expected", False)],
)
def test_two_eligible_games_share_the_existing_provider_budget(
    first_history_usable, first_status, third_lineup_valid, monkeypatch, caplog,
):
    second_tip = TIP + timedelta(minutes=30)
    second_event = {**EVENTS[0], "id": "991180", "commence_time": _z(second_tip),
                    "home_team": "Boston Celtics", "away_team": "Atlanta Hawks"}
    first_game = deepcopy(LINEUPS["games"][0])
    first_game["teams"][0]["players"][0]["status"] = first_status
    second_game = {
        **first_game, "event_id": "991180", "source_game_id": "0022601230",
        "game_date": probe._eastern_date(second_tip).isoformat(),
        "teams": [{"team_abbr": "BOS", "home": True, "players": [
            _player("nba:1628369", "Jayson Tatum", status="confirmed")]},
            {"team_abbr": "ATL", "home": False, "players": []}],
    }
    first_odds = deepcopy(ODDS)
    first_odds["bookmakers"][0]["markets"][0]["outcomes"].extend(
        [_outcome("Over", -115, point=25.5), _outcome("Under", -105, point=25.5)])
    second_odds = deepcopy(ODDS)
    second_odds.update(id="991180", commence_time=_z(second_tip))
    second_odds["bookmakers"][0]["markets"][0]["outcomes"] = [
        _outcome(side, -110, name="Jayson Tatum", pid="nba:1628369")
        for side in ("Over", "Under")
    ]
    third_tip = second_tip + timedelta(minutes=20)
    third_event = {**EVENTS[0], "id": "991181", "commence_time": _z(third_tip)}
    third_game = {**first_game, "event_id": "991181", "source_game_id": "0022601231",
                  "game_date": probe._eastern_date(third_tip).isoformat()}
    logs = []
    static = _fetcher(events=[*EVENTS, second_event, third_event],
                      lineups={"games": [first_game, second_game] + ([third_game] if third_lineup_valid else [])})

    def fetch(url, timeout):
        path = urlsplit(url).path
        if path.endswith("/odds"):
            event = path.split("/")[-2]
            logs.append(("odds", event))
            payload = first_odds if event == "991179" else second_odds
        elif path.endswith("/games"):
            first = "Dyson" in path
            logs.append(("history", "991179" if first else "991180"))
            payload = (_games(n=12 if first_history_usable else 0) if first else
                       {**_games(team="BOS"), "player_name": "Jayson Tatum"})
        else:
            return static(url, timeout)
        return 200, {"x-daily-remaining": "900", "x-daily-used": "100"}, json.dumps(payload).encode()

    schedule = _schedule_for([*EVENTS, second_event, third_event],
                             {"games": [first_game, second_game] + ([third_game] if third_lineup_valid else [])})
    db, out = _run(fetch=fetch, schedule=schedule)
    assert logs == [("odds", "991179"), ("history", "991179"),
                    ("odds", "991180"), ("history", "991180")]
    second = [r for r in db.snapshots.rows.values() if r["event_id"] == "NBA:0022601230"]
    assert len(second) == 1
    assert second[0]["role_status"]["availability"]["basis"] == "CONFIRMED_STARTER"
    first = [r for r in db.snapshots.rows.values() if r["event_id"] == "NBA:0022601229"]
    assert len(first) == int(first_history_usable)
    assert all(
        r["role_status"]["availability"]["basis"] ==
        ("CONFIRMED_STARTER" if first_status == "official" else "PROBABLE_STARTER")
        for r in first
    )
    assert out["capture"]["source_snapshot_id"] == second[0]["source_snapshot_id"]

    assert [(r["event_id"], r["status"]) for r in out["game_outcomes"]] == [
        ("NBA:0022601229", "READBACK_VERIFIED" if first_history_usable else "HELD"),
        ("NBA:0022601230", "READBACK_VERIFIED"),
        ("NBA:0022601231" if third_lineup_valid else None, "NOT_ATTEMPTED"),
    ]
    assert out["game_outcomes"][2]["reason"] == "PASS_REQUEST_BUDGET_EXHAUSTED"
    if not third_lineup_valid:
        assert out["game_outcomes"][2]["identity_hold"]

    from v17 import daily_snapshot_runtime as daily
    from v17 import prop_forward_cohort_market_adapter as adapter
    from v17 import prop_universal_forward_evidence as forward

    calls = []
    monkeypatch.setattr(adapter, "ForwardCohortMarketAdapter", lambda api: api)

    def route(**kwargs):
        calls.append(kwargs["source_snapshot_id"])
        assert kwargs["max_snapshots"] == 1
        # Exercise the real exact-row guard against the independently read fixture.
        assert forward._eligible_exact_pra_snapshot(db, calls[-1], kwargs["now"])
        return {"status": "COMPLETED", "snapshots_considered": 1,
                "captured_forward_predictions": 0, "held": 2}

    monkeypatch.setattr(forward, "run_generic_forward_route", route)
    monkeypatch.setattr(intake, "capture_nba_pra_offer", lambda _db: out)
    daily._run_nba_pra_offer_intake(db, object())
    assert "COMPLETED" in caplog.text
    monkeypatch.undo()
    _, retry = _run(db, fetch=fetch, schedule=schedule)
    monkeypatch.setattr(adapter, "ForwardCohortMarketAdapter", lambda api: api)
    monkeypatch.setattr(forward, "run_generic_forward_route", route)
    monkeypatch.setattr(intake, "capture_nba_pra_offer", lambda _db: retry)
    caplog.clear()
    daily._run_nba_pra_offer_intake(db, object())
    assert any(code in caplog.text for code in ("NO_VERIFIED_CAPTURE", "NO_CONFIRMED_CAPTURE"))
    assert calls == [second[0]["source_snapshot_id"]]


@pytest.mark.parametrize("malformed_later", [False, True])
def test_unusable_later_lineup_does_not_reserve_history(malformed_later):
    second_tip = TIP + timedelta(minutes=30)
    second_event = {**EVENTS[0], "id": "991180", "commence_time": _z(second_tip)}
    lineups = deepcopy(LINEUPS)
    if malformed_later:
        later_game = deepcopy(lineups["games"][0])
        later_game.update(event_id="991180", source_game_id="0022601230",
                          game_date=probe._eastern_date(second_tip).isoformat())
        later_game["teams"][0]["home"] = []
        lineups["games"].append(later_game)
    odds = deepcopy(ODDS)
    odds["bookmakers"][0]["markets"][0]["outcomes"].extend(
        [_outcome(side, -110, name="Jayson Tatum", pid="nba:1628369")
         for side in ("Over", "Under")]
    )
    static = _fetcher(events=[*EVENTS, second_event], lineups=lineups, odds=odds)
    histories = []

    def fetch(url, timeout):
        path = urlsplit(url).path
        if not path.endswith("/games"):
            return static(url, timeout)
        first = "Dyson" in path
        histories.append("Dyson" if first else "Jayson")
        payload = _games(n=0) if first else {**_games(team="BOS"), "player_name": "Jayson Tatum"}
        return 200, {"x-daily-remaining": "900", "x-daily-used": "100"}, json.dumps(payload).encode()

    db, out = _run(fetch=fetch, schedule=_schedule_for([*EVENTS, second_event], lineups))
    assert histories == ["Dyson", "Jayson"]
    assert db.snapshots.upserts == 1
    assert out["status"] == "READBACK_VERIFIED"
    assert out["capture"]["player"] == "Jayson Tatum"
    assert out["game_outcomes"][1]["status"] == "NOT_ATTEMPTED"
    assert out["game_outcomes"][1]["reason"] == "PASS_REQUEST_BUDGET_EXHAUSTED"
    assert out["game_outcomes"][1]["identity_hold"] == (
        "LINEUP_TEAMS_INVALID" if malformed_later else "LINEUP_EVENT_NOT_LISTED"
    )


@pytest.mark.parametrize("invalid_home", [[], {}, None, "true", 1])
def test_malformed_skipped_lineup_preserves_confirmed_handoff(invalid_home):
    second_tip = TIP + timedelta(minutes=30)
    second_event = {**EVENTS[0], "id": "991180", "commence_time": _z(second_tip)}
    lineups = _confirmed_lineup(NOW - timedelta(minutes=1))
    later_game = deepcopy(lineups["games"][0])
    later_game.update(event_id="991180", source_game_id="0022601230",
                      game_date=probe._eastern_date(second_tip).isoformat())
    later_game["teams"][0]["home"] = invalid_home
    lineups["games"].append(later_game)
    calls = []
    db, out = _run(events=[*EVENTS, second_event], lineups=lineups, calls=calls)
    assert [kind for kind, _query in calls] == ["EVENTS", "LINEUPS", "ODDS", "GAMES"]
    assert out["status"] == "READBACK_VERIFIED"
    assert out["capture"]["lineup_status"] == "confirmed"
    assert out["capture"]["snapshot_blockers"] == []
    assert out["game_outcomes"][1]["status"] == "NOT_ATTEMPTED"
    assert out["game_outcomes"][1]["reason"] == "CONFIRMED_OFFER_ALREADY_SELECTED"
    assert out["game_outcomes"][1]["identity_hold"] == "LINEUP_TEAMS_INVALID"
    from v17 import prop_universal_forward_evidence as forward
    assert forward._eligible_exact_pra_snapshot(db, out["capture"]["source_snapshot_id"], NOW)


def _book(key, outcomes, *, last_update=None):
    return {"key": key, "title": key.upper(),
            "markets": [{"key": intake.MARKET_KEY, "last_update": last_update or _z(NOW - timedelta(minutes=5)),
                         "outcomes": outcomes}]}


def test_conflicting_quote_from_one_book_is_never_priced():
    outcomes = [_outcome("Over", -115), _outcome("Under", -105),
                _outcome("Over", -130), _outcome("Under", -105)]
    odds = {**ODDS, "bookmakers": [_book("draftkings", outcomes)]}
    db, out = _run(odds=odds)
    assert out["status"] == "NO_OFFER_FROZEN" and db.snapshots.upserts == 0
    assert out["holds"][0]["code"] == "NO_TWO_SIDED_PRA_OFFER" and out["holds"][0]["ambiguous"] == 1


def test_a_conflict_across_two_markets_of_one_book_is_ambiguous_and_an_exact_repeat_is_one_offer():
    first = _book("draftkings", [_outcome("Over", -115), _outcome("Under", -105)])
    second = _book("draftkings", [_outcome("Over", -120), _outcome("Under", -105)])
    odds = {**ODDS, "bookmakers": [first, second]}
    ambiguous: list[dict] = []
    assert intake._two_sided_offers(odds, "991179", TIP, NOW, ambiguous) == [] and len(ambiguous) == 1
    ambiguous = []
    repeated = {**ODDS, "bookmakers": [first, deepcopy(first)]}
    assert len(intake._two_sided_offers(repeated, "991179", TIP, NOW, ambiguous)) == 1 and not ambiguous


def test_one_ambiguous_book_does_not_block_another_fresh_book():
    conflict = _book("draftkings", [_outcome("Over", -115), _outcome("Under", -105),
                                    _outcome("Over", -130), _outcome("Under", -105)])
    clean = _book("fanduel", [_outcome("Over", -112), _outcome("Under", -108)])
    db, out = _run(odds={**ODDS, "bookmakers": [conflict, clean]})
    assert out["status"] == "READBACK_VERIFIED" and db.snapshots.upserts == 1
    assert out["capture"]["book"] == "fanduel"


def _resolve(quoted, official="Dyson Daniels", *, pid="nba:1630700", role="starter", status="confirmed"):
    player = {**base_player("nba:1630700", official), "role": role, "status": status}
    game = {"teams": [{"team_abbr": "ATL", "players": [player]},
                      {"team_abbr": "BOS", "players": [_player("nba:1628369", "Jayson Tatum")]}]}
    side = {"player_id": pid}
    try:
        return intake._lineup_player(game, {"player": quoted, "over": side, "under": side})[2]
    except intake._Hold as hold:
        return hold.code


def base_player(pid, name):
    return _player(pid, name)


@pytest.mark.parametrize("quoted,official", [
    ("Dyson Daniels (ATL)", "Dyson Daniels"), ("Dyson Daniels (atl) ", "Dyson Daniels"),
    ("Darius Acuff Jr. (ATL)", "Darius Acuff Jr."), ("Egor Demin", "Egor D\u00ebmin"),
    ("Nikola Jokic", "Nikola Joki\u0107"), ("Luka Doncic", "Luka Don\u010di\u0107"),
    ("Dennis Schroder", "Dennis Schr\u00f6der"), ("Nikola Durisic", "Nikola \u0110uri\u0161i\u0107"),
])
def test_pra_accents_and_own_team_suffix_resolve(quoted, official):
    assert _resolve(quoted, official) == "1630700"


@pytest.mark.parametrize("quoted,official", [
    ("Dyson Daniels (BOS)", "Dyson Daniels"), ("Trey Murphy", "Trey Murphy III"),
    ("Trey Murphy (ATL)", "Trey Murphy III"), ("Bogus Teammate (ATL)", "Dyson Daniels"),
    ("D Daniels", "Dyson Daniels"),
])
def test_pra_other_name_differences_stay_a_conflict(quoted, official):
    assert _resolve(quoted, official) == "OFFER_PLAYER_NAME_IDENTITY_CONFLICT"


def test_pra_suffixed_quote_is_stored_under_the_official_name():
    odds = deepcopy(ODDS)
    for market in odds["bookmakers"][0]["markets"]:
        for outcome in market["outcomes"]:
            outcome["description"] = "Dyson Daniels (ATL)"
    db, out = _run(odds=odds)
    assert out["status"] == "READBACK_VERIFIED" and out["capture"]["player"] == "Dyson Daniels"
    row = db.snapshots.rows[out["capture"]["source_snapshot_id"]]
    assert row["player"] == "Dyson Daniels" and row["opportunity_ledger"]["quoted_offer"]["book"] == "draftkings"
