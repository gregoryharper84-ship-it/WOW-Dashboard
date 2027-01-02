"""PropLine NBA POINTS offer intake (#1988): one exact pregame offer -> immutable snapshot + readback."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

import v17.nba_propline_lineup_probe as probe
import v17.nba_propline_points_offer_intake as intake
import v17.prop_universal_forward_evidence as forward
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


OFFICIAL_GAME_ID = "0022601229"
OFFICIAL_SCHEDULE = {"leagueSchedule": {"gameDates": [{"games": [{
    "gameId": OFFICIAL_GAME_ID, "gameStatus": 1, "gameDateTimeUTC": _z(TIP),
    "homeTeam": {"teamTricode": "ATL"}, "awayTeam": {"teamTricode": "BOS"},
}]}]}}

LINEUPS = {"games": [{"event_id": "991179", "game_date": TIP_DATE, "source_game_id": OFFICIAL_GAME_ID,
                      "teams": [{"team_abbr": "ATL", "home": True,
                                 "players": [_player("nba:1630700", "Dyson Daniels")]},
                                {"team_abbr": "BOS", "home": False,
                                 "players": [_player("nba:1628369", "Jayson Tatum")]}]}]}


class _ScheduleResponse:
    def __init__(self, status: int, payload):
        self.status_code = status
        self._payload = deepcopy(payload)
        self.content = json.dumps(payload).encode() if payload is not None else b""
        self.headers = {"Date": "Tue, 08 Dec 2026 20:00:00 GMT"}

    def json(self):
        return deepcopy(self._payload)


def _official_fetcher(*, schedule=OFFICIAL_SCHEDULE, status=200, calls=None):
    def get(url, **kwargs):
        if calls is not None:
            calls.append((url, kwargs))
        return _ScheduleResponse(status, schedule)
    return get


def _outcome(side, price, point=24.5, name="Dyson Daniels", pid="nba:1630700"):
    return {"name": side, "description": name, "price": price, "point": point, "player_id": pid}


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
        if (self.op == "select" and self.table.readback_failures > 0
                and any(column == "source_snapshot_id" for column, _value in self.filters)):
            self.table.readback_failures -= 1
            raise OSError("transient readback interruption")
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
            field = self.table.corrupt_readback if isinstance(self.table.corrupt_readback, str) else "line"
            corrupted = deepcopy(rows[0])
            if field == "game_log":
                corrupted["game_log"] = [999.0]
            elif field == "quoted_offer":
                ledger = deepcopy(corrupted.get("opportunity_ledger") or {})
                quote = deepcopy(ledger.get("quoted_offer") or {})
                over = deepcopy(quote.get("over") or {})
                over["price_american"] = 999
                quote["over"] = over
                ledger["quoted_offer"] = quote
                corrupted["opportunity_ledger"] = ledger
            else:
                corrupted["line"] = 99.5
            rows = [corrupted]
        return _Result(deepcopy(rows))


class _Table:
    def __init__(self):
        self.rows, self.upserts, self.corrupt_readback = {}, 0, False
        self.readback_failures = 0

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


def _run(db=None, *, permit=PERMIT, logs=None, clock_at=NOW, schedule=None, official_status=200,
         official_calls=None, **kw):
    db = db or _DB()
    out = intake.capture_nba_points_offer(
        db, permit=permit, fetch=kw.pop("fetch", None) or _fetcher(**kw),
        official_http_get=_official_fetcher(
            schedule=OFFICIAL_SCHEDULE if schedule is None else schedule,
            status=official_status, calls=official_calls),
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
    out = intake.capture_nba_points_offer(db, fetch=_fetcher(calls=calls), environ={probe.KEY_ENV: KEY},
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
    out = intake.capture_nba_points_offer(_DB(), permit=PERMIT, fetch=_fetcher(), environ={},
                                       clock=lambda: NOW, log=lambda _s: None)
    assert out["status"] == "PROPLINE_KEY_MISSING"


def test_freezes_one_exact_two_sided_offer_and_reads_it_back():
    calls, logs, official_calls = [], [], []
    db, out = _run(calls=calls, logs=logs, official_calls=official_calls)
    capture = out["capture"]
    assert out["status"] == capture["status"] == "READBACK_VERIFIED"
    assert [k for k, _q in calls] == ["EVENTS", "LINEUPS", "ODDS", "GAMES"]
    assert calls[2][1]["markets"] == [intake.MARKET_KEY]
    assert len(official_calls) == 1
    assert official_calls[0][0] == intake._official_hydration.NBA_SCHEDULE_URL
    assert db.snapshots.upserts == 1
    row = db.snapshots.rows[capture["source_snapshot_id"]]
    assert (row["event_id"], row["sport"], row["stat_type"], row["player"], row["line"]) == (
        "NBA:0022601229", "NBA", "POINTS", "Dyson Daniels", 24.5)
    assert row["event_start_time"] == TIP.isoformat() and row["can_execute"] is False
    offer = row["opportunity_ledger"]["quoted_offer"]
    assert (offer["book"], offer["side"], offer["direction"], offer["market_key"]) == (
        "draftkings", "OVER", "MORE", intake.MARKET_KEY)
    assert offer["over"]["price_american"] == -115 and offer["under"]["price_american"] == -105
    assert offer["market_last_update"] == (NOW - timedelta(minutes=5)).isoformat()
    assert offer["book_scheduled_start_utc"] == TIP.isoformat()
    assert offer["official_start_utc"] == TIP.isoformat()
    assert (offer["tip_basis"], offer["min_lead_minutes"]) == ("PROPLINE_BOOK_SCHEDULED_START", 10)
    assert row["role_status"]["player_id"] == "1630700" and row["role_status"]["official_game_id"] == OFFICIAL_GAME_ID
    assert row["role_status"]["official_start_time_source"] == intake.OFFICIAL_TIP_SOURCE
    assert row["source_timestamps"]["NBA_CDN_SCHEDULE_V2"] == NOW.isoformat()
    receipt = row["role_status"]["official_tip_receipt"]
    assert receipt["verification_status"] == "PASS"
    assert receipt["source_kind"] == "INDEPENDENT_OFFICIAL_SCHEDULE"
    assert receipt["source"] == intake.OFFICIAL_TIP_SOURCE
    assert receipt["event_id"] == f"NBA:{OFFICIAL_GAME_ID}"
    assert receipt["official_game_id"] == OFFICIAL_GAME_ID
    assert receipt["official_start"] == TIP.isoformat()
    assert receipt["book_scheduled_start_utc"] == TIP.isoformat()
    assert receipt["observed_at"] == NOW.isoformat()
    schedule_receipt = receipt["schedule_receipt"]
    assert schedule_receipt["source"] == intake.OFFICIAL_TIP_SOURCE
    assert schedule_receipt["url"] == intake._official_hydration.NBA_SCHEDULE_URL
    assert schedule_receipt["observed_at"] == NOW.isoformat()
    assert len(schedule_receipt["sha256"]) == 64
    # Expected (not confirmed) starters are provisional and never read as clearance.
    assert row["role_status"]["availability"]["basis"] == "PROBABLE_STARTER"
    assert "PLAYER_AVAILABILITY_RECHECK_REQUIRED" in row["blockers"]
    # Ten most recent completed games before tip, most recent first, PTS.
    assert row["game_log"] == [float(10 + i) for i in range(10)]
    assert all(b["components"] == {"PTS": 10 + i} for i, b in enumerate(row["box_score_log"]))
    assert KEY not in logs[-1] and logs[-1].startswith(intake.LOG_PREFIX)


def test_confirmed_starter_clears_availability_and_passes_exact_timing_check():
    lineups = deepcopy(LINEUPS)
    lineups["games"][0]["teams"][0]["players"][0]["status"] = "confirmed"
    db, out = _run(lineups=lineups)
    row = db.snapshots.rows[out["capture"]["source_snapshot_id"]]
    assert row["role_status"]["availability"]["basis"] == "CONFIRMED_STARTER" and row["blockers"] == []
    assert row["role_status"]["official_start_time_source"] == intake.OFFICIAL_TIP_SOURCE
    assert row["role_status"]["official_tip_receipt"]["event_id"] == "NBA:0022601229"
    rows, code = forward._eligible_exact_nba_scalar_snapshot(
        db, out["capture"]["source_snapshot_id"], "NBA", "POINTS", NOW + timedelta(seconds=1))
    assert rows == [row] and code is None


def test_one_sided_offer_is_not_used():
    odds = deepcopy(ODDS)
    odds["bookmakers"][0]["markets"][0]["outcomes"] = [_outcome("Over", -115)]
    db, out = _run(odds=odds)
    assert out["status"] == "NO_OFFER_FROZEN" and db.snapshots.upserts == 0
    assert out["holds"][0]["code"] == "NO_TWO_SIDED_POINTS_OFFER"


@pytest.mark.parametrize("market_change", [{"last_update": _z(TIP + timedelta(minutes=5))},
                                           {"last_update": _z(NOW).rstrip("Z")},
                                           {"suspended_at": _z(NOW - timedelta(minutes=4))},
                                           {"key": "player_rebounds"}])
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
    assert row["game_log"] == [float(10 + i) for i in range(10)]  # no post-tip or 0-minute game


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


# The lead is measured to the verified official tip, so ten minutes is enough.
@pytest.mark.parametrize("clock_at", [TIP - timedelta(minutes=10), TIP - timedelta(minutes=5), TIP,
                                      TIP + timedelta(minutes=1)])
def test_no_capture_at_or_near_tip(clock_at):
    db, out = _run(clock_at=clock_at)
    assert out["status"] == "NO_UPCOMING_NBA_EVENT" and db.snapshots.upserts == 0


def test_already_frozen_offer_is_not_recaptured():
    calls = []
    db, first = _run()
    _db, second = _run(db, calls=calls)
    assert first["status"] == "READBACK_VERIFIED" and second["status"] == "READBACK_VERIFIED"
    assert second["capture"]["source_snapshot_id"] == first["capture"]["source_snapshot_id"]
    assert db.snapshots.upserts == 1 and "GAMES" not in [k for k, _q in calls]


def test_readback_mismatch_is_reported():
    db = _DB()
    db.snapshots.corrupt_readback = True
    _db, out = _run(db)
    assert out["status"] == "READBACK_MISMATCH"

@pytest.mark.parametrize("corrupt_field", ["game_log", "quoted_offer"])
def test_readback_verifies_full_history_and_both_quote_prices(corrupt_field):
    db = _DB()
    db.snapshots.corrupt_readback = corrupt_field
    _db, out = _run(db)
    assert out["status"] == "READBACK_MISMATCH"


def _odds_with_first_book(book):
    """The fixture odds with the same quotes also offered by a book that sorts first."""
    odds = deepcopy(ODDS)
    extra = deepcopy(next(b for b in odds["bookmakers"]
                          if any(m["key"] == intake.MARKET_KEY for m in b["markets"])))
    odds["bookmakers"].append({**extra, "key": book, "title": book})
    return odds


def test_another_book_listed_first_does_not_block_the_confirmed_capture():
    # Production 2026-12-26 15:21Z: CHA@ATL was frozen from bet99, then bet105 sorted
    # first, read as READBACK_MISMATCH, and the whole game was skipped.
    db, first = _run(clock_at=NOW - timedelta(minutes=2))
    assert first["status"] == "READBACK_VERIFIED"
    book = first["capture"]["book"]
    assert "000" < book
    lineups = _confirmed_lineups_since((NOW - timedelta(minutes=1)).isoformat())
    clear_interactive_runtime_caches()
    _db, out = _run(db, odds=_odds_with_first_book("000"), lineups=lineups)
    assert out["status"] == "READBACK_VERIFIED"
    assert out["capture"]["availability_basis"] == "CONFIRMED_STARTER" and out["capture"]["book"] == book
    assert db.snapshots.upserts == 2


def test_a_mismatched_stored_row_is_never_rewritten_or_reported_as_verified():
    db, first = _run()
    stored = db.snapshots.rows[first["capture"]["source_snapshot_id"]]
    stored["game_log"] = [1.0]
    before = deepcopy(stored)
    _db, out = _run(db)
    assert out["status"] == "READBACK_MISMATCH" and db.snapshots.upserts == 1
    assert db.snapshots.rows[first["capture"]["source_snapshot_id"]] == before
    assert out["game_outcomes"][0]["reason"] == "EXISTING_SNAPSHOT_MISMATCH"


def _confirmed_lineups_since(since):
    lineups = deepcopy(LINEUPS)
    player = lineups["games"][0]["teams"][0]["players"][0]
    player.update(status="confirmed", since=since)
    return lineups


def _postgres_role_timestamp(db, rewrite):
    """Serve ``role_timestamp`` the way the timestamptz column returns it."""
    original = db.snapshots.upsert

    def upsert(payload, on_conflict=None):
        payload = {**payload, "role_timestamp": rewrite(payload["role_timestamp"])}
        return original(payload, on_conflict=on_conflict)

    db.snapshots.upsert = upsert


def test_fresh_readback_accepts_postgres_trimmed_microseconds():
    # Production 2026-12-26 11:08Z: wrote ...54.176050+00:00, read ...54.17605+00:00.
    since = (NOW - timedelta(minutes=4)).replace(microsecond=176050).isoformat()
    db = _DB()
    _postgres_role_timestamp(db, lambda value: value.replace(".176050+", ".17605+"))
    _db, out = _run(db, lineups=_confirmed_lineups_since(since))
    stored = next(iter(db.snapshots.rows.values()))
    assert ".17605+" in stored["role_timestamp"]
    assert out["status"] == "READBACK_VERIFIED"
    assert out["capture"]["availability_basis"] == "CONFIRMED_STARTER"
    assert out["capture"]["fingerprint"]


@pytest.mark.parametrize("rewrite", [
    lambda _v: None,
    lambda _v: "not-a-time",
    lambda v: (datetime.fromisoformat(v) + timedelta(microseconds=1)).isoformat(),
])
def test_fresh_readback_still_rejects_a_different_role_timestamp(rewrite):
    db = _DB()
    _postgres_role_timestamp(db, rewrite)
    _db, out = _run(db)
    assert out["status"] == "READBACK_MISMATCH"


def test_odds_body_above_the_general_limit_is_used():
    odds = {**deepcopy(ODDS), "padding": "x" * (probe.MAX_BYTES + 1)}
    _db, out = _run(odds=odds)
    assert out["status"] == "READBACK_VERIFIED"


@pytest.mark.parametrize("body,reason", [(b"", "EMPTY"), (b"x" * 101, "TOO_LARGE")])
def test_unusable_odds_body_is_held_with_its_reason(monkeypatch, body, reason):
    monkeypatch.setattr(probe, "ODDS_MAX_BYTES", 100)
    base = _fetcher()

    def fetch(url, timeout):
        status, headers, original = base(url, timeout)
        return status, headers, body if urlsplit(url).path.endswith("/odds") else original

    db, out = _run(fetch=fetch)
    hold = out["holds"][0]
    assert hold["code"] == "PROPLINE_ODDS_BODY_INVALID" and hold["reason"] == reason
    assert hold["bytes_read"] == len(body) and hold["byte_limit"] == 100
    assert db.snapshots.upserts == 0


def test_committed_snapshot_readback_recovers_without_duplicate_write():
    db = _DB()
    db.snapshots.readback_failures = 1
    _db, first = _run(db)
    assert first["status"].startswith("INTAKE_ERROR_")
    assert db.snapshots.upserts == 1
    calls = []
    _db, second = _run(db, calls=calls)
    assert second["status"] == "READBACK_VERIFIED"
    assert second["capture"]["source_snapshot_id"]
    assert db.snapshots.upserts == 1
    assert "GAMES" not in [kind for kind, _query in calls]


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




def test_official_schedule_identity_mismatch_holds_before_odds_fetch():
    lineups = deepcopy(LINEUPS)
    lineups["games"][0]["source_game_id"] = "0022609999"
    calls = []
    db, out = _run(lineups=lineups, calls=calls)
    assert out["holds"][0]["code"] == "OFFICIAL_GAME_START_TIME_UNVERIFIED"
    assert out["holds"][0]["reason"] == "OFFICIAL_GAME_ID_NOT_IN_SCHEDULE"
    assert "ODDS" not in [kind for kind, _query in calls]
    assert db.snapshots.upserts == 0
    from v17 import daily_snapshot_runtime as daily
    result = daily._score_just_confirmed_nba_offer(db, object(), out)
    assert result == {"status": "NO_VERIFIED_CAPTURE", "can_execute": False}


def test_official_schedule_http_failure_is_a_typed_hold_before_odds():
    calls, official_calls = [], []
    db, out = _run(calls=calls, official_status=403, official_calls=official_calls)
    assert out["holds"][0]["code"] == "NBA_SCHEDULE_UNAVAILABLE"
    assert "ODDS" not in [kind for kind, _query in calls]
    assert len(official_calls) == 1 and db.snapshots.upserts == 0


@pytest.mark.parametrize("mutation,code", [
    ({"homeTeam": {"teamTricode": "NYK"}}, "OFFICIAL_SCHEDULE_TEAM_MISMATCH"),
    ({"gameDateTimeUTC": _z(TIP + timedelta(minutes=16))}, "OFFICIAL_GAME_START_TIME_UNVERIFIED"),
    ({"gameStatus": 2}, "EVENT_ALREADY_STARTED"),
    ({"gameStatus": "scheduled"}, "OFFICIAL_GAME_STATUS_INVALID"),
])
def test_official_schedule_binding_rejects_mismatched_identity(mutation, code):
    schedule = deepcopy(OFFICIAL_SCHEDULE)
    schedule["leagueSchedule"]["gameDates"][0]["games"][0].update(mutation)
    calls = []
    db, out = _run(schedule=schedule, calls=calls)
    assert out["holds"][0]["code"] == code and db.snapshots.upserts == 0
    assert "ODDS" not in [kind for kind, _query in calls]


def test_official_schedule_time_receipt_must_not_be_in_the_future():
    schedule = deepcopy(OFFICIAL_SCHEDULE)
    db, out = _run(schedule=schedule, clock_at=NOW)
    assert out["status"] == "READBACK_VERIFIED"
    row = db.snapshots.rows[out["capture"]["source_snapshot_id"]]
    row_clock = datetime.fromisoformat(row["source_timestamps"]["NBA_CDN_SCHEDULE_V2"])
    assert row_clock == NOW


def test_daily_pass_points_same_pass_routes_verified_snapshot_to_exact_path(monkeypatch, caplog):
    from v17 import daily_snapshot_runtime as daily
    from v17 import prop_forward_cohort_market_adapter as adapter

    lineups = deepcopy(LINEUPS)
    lineups["games"][0]["teams"][0]["players"][0]["status"] = "confirmed"
    db, out = _run(lineups=lineups)
    calls, checks = [], []
    monkeypatch.setattr(adapter, "ForwardCohortMarketAdapter", lambda api: api)

    def route(**kwargs):
        calls.append(kwargs)
        rows, code = forward._eligible_exact_nba_scalar_snapshot(
            db, kwargs["source_snapshot_id"], "NBA", "POINTS", kwargs["now"])
        checks.append((len(rows), code))
        return {"status": "COMPLETED", "snapshots_considered": 1,
                "captured_forward_predictions": 0, "held": 2,
                "blockers": [], "row_reconciliation": {"balanced": True}}

    monkeypatch.setattr(forward, "run_generic_forward_route", route)
    monkeypatch.setattr(intake, "capture_nba_points_offer", lambda _db: out)
    daily._run_nba_points_offer_intake(db, object())
    assert checks == [(1, None)] and len(calls) == 1
    assert (calls[0]["sport"], calls[0]["stat_type"], calls[0]["max_snapshots"],
            calls[0]["source_snapshot_id"]) == (
        "NBA", "POINTS", 1, out["capture"]["source_snapshot_id"])
    assert "COMPLETED" in caplog.text


def test_daily_pass_points_wiring_is_isolated(monkeypatch, caplog):
    import inspect

    import v17.daily_snapshot_runtime as daily

    def boom(_db):
        raise ImportError("missing")
    monkeypatch.setattr(intake, "capture_nba_points_offer", boom)
    daily._run_nba_points_offer_intake(_DB(), object())  # must not raise into Daily
    assert "WOW_NBA_POINTS_OFFER_INTAKE status=INTAKE_UNAVAILABLE error_type=ImportError" in caplog.text
    source = inspect.getsource(daily._run_daily_snapshot_impl)
    pra = source.index("_run_nba_pra_offer_intake(db, market_api)")
    call = source.index("_run_nba_points_offer_intake(db, market_api)")
    assert pra < call < source.index("response = {")
    line = source[source.rindex("\n", 0, call) + 1:call]
    assert line == "    ", repr(line)  # top level of the function body: not under any condition


def test_past_but_too_old_quote_is_held():
    odds = deepcopy(ODDS)
    odds["bookmakers"][0]["markets"][0]["last_update"] = _z(NOW - timedelta(minutes=11))
    db, out = _run(odds=odds)
    assert out["status"] == "NO_OFFER_FROZEN"
    assert db.snapshots.upserts == 0


@pytest.mark.parametrize("side,index", [("OVER", 0), ("UNDER", 1)])
def test_invalid_american_price_holds_entire_pair(side, index):
    odds = deepcopy(ODDS)
    odds["bookmakers"][0]["markets"][0]["outcomes"][index]["price"] = -99
    db, out = _run(odds=odds)
    assert out["status"] == "NO_OFFER_FROZEN"
    assert db.snapshots.upserts == 0


def test_quote_name_must_match_official_player_identity():
    odds = deepcopy(ODDS)
    for outcome in odds["bookmakers"][0]["markets"][0]["outcomes"]:
        outcome["description"] = "Bogus Teammate"
    db, out = _run(odds=odds)
    assert any(h["code"] == "OFFER_PLAYER_NAME_IDENTITY_CONFLICT" for h in out["holds"])
    assert db.snapshots.upserts == 0


def test_logging_failure_does_not_mask_successful_capture():
    def broken_log(_message):
        raise OSError("log sink unavailable")
    db = _DB()
    out = intake.capture_nba_points_offer(
        db, permit=PERMIT, fetch=_fetcher(), official_http_get=_official_fetcher(),
        environ={probe.KEY_ENV: KEY}, clock=lambda: NOW, log=broken_log)
    assert out["status"] == "READBACK_VERIFIED"
    assert db.snapshots.upserts == 1


def test_official_schedule_binding_accepts_observed_ten_minute_book_lag_and_preserves_both_times():
    book_tip = datetime(2026, 12, 9, 0, 10, tzinfo=timezone.utc)
    official_tip = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)
    observed_at = datetime(2026, 12, 8, 23, 0, tzinfo=timezone.utc)
    schedule = {"leagueSchedule": {"gameDates": [{"games": [{
        "gameId": "0022601229", "gameStatus": 1, "gameDateTimeUTC": _z(official_tip),
        "homeTeam": {"teamTricode": "ATL"}, "awayTeam": {"teamTricode": "BOS"},
    }]}]}}
    game = {"event_id": "991179", "game_date": probe._eastern_date(book_tip).isoformat(),
            "source_game_id": "0022601229",
            "teams": [{"team_abbr": "ATL", "home": True}, {"team_abbr": "BOS", "home": False}]}
    lookup = intake._official_schedule_lookup(
        http_get=_official_fetcher(schedule=schedule), clock=lambda: observed_at)
    resolved = lookup(game, book_tip)
    assert resolved["official_start_time_utc"] == official_tip.isoformat()
    assert resolved["official_start_time_source"] == intake.OFFICIAL_TIP_SOURCE
    assert resolved["official_schedule_observed_at"] == observed_at.isoformat()


def test_capture_cutoff_uses_official_tip_not_later_book_tip():
    schedule = deepcopy(OFFICIAL_SCHEDULE)
    official_tip = TIP - timedelta(minutes=4)
    schedule["leagueSchedule"]["gameDates"][0]["games"][0]["gameDateTimeUTC"] = _z(official_tip)
    db, out = _run(schedule=schedule, clock_at=TIP - timedelta(minutes=13))
    assert out["game_outcomes"][0]["reason"] == "EVENT_TOO_CLOSE_TO_OFFICIAL_TIP"
    assert db.snapshots.upserts == 0


@pytest.mark.parametrize("minutes", [19, 15, 11])
def test_lineup_confirmed_inside_twenty_minutes_is_still_captured(minutes):
    # 2026-12-30: three 01:00Z games were confirmed 19-22 minutes before tip and lost.
    tip = NOW + timedelta(minutes=minutes)  # move the tip: the validator refuses future captures
    events, lineups, odds = deepcopy(EVENTS), deepcopy(LINEUPS), deepcopy(ODDS)
    schedule = deepcopy(OFFICIAL_SCHEDULE)
    events[0]["commence_time"] = odds["commence_time"] = _z(tip)
    schedule["leagueSchedule"]["gameDates"][0]["games"][0]["gameDateTimeUTC"] = _z(tip)
    lineups["games"][0]["game_date"] = probe._eastern_date(tip).isoformat()
    lineups["games"][0]["teams"][0]["players"][0].update(status="confirmed", since=_z(NOW - timedelta(minutes=1)))
    db, out = _run(events=events, lineups=lineups, odds=odds, schedule=schedule)
    assert out["status"] == "READBACK_VERIFIED" and db.snapshots.upserts == 1
    assert out["capture"]["availability_basis"] == "CONFIRMED_STARTER"


def test_unverified_official_tip_is_never_captured_inside_the_shorter_lead():
    db, out = _run(official_status=503, clock_at=TIP - timedelta(minutes=15))
    assert db.snapshots.upserts == 0 and out["status"] == "NO_OFFER_FROZEN"


def test_confirmed_points_pregame_capture_produces_more_and_less_forward_rows(monkeypatch):
    from v17 import daily_snapshot_runtime as daily
    from v17 import prop_forward_cohort_market_adapter as adapter

    lineups = deepcopy(LINEUPS)
    lineups["games"][0]["teams"][0]["players"][0]["status"] = "confirmed"
    db, out = _run(lineups=lineups)
    assert out["status"] == "READBACK_VERIFIED" and db.snapshots.upserts == 1
    writes, score_calls = [], []
    monkeypatch.setattr(adapter, "ForwardCohortMarketAdapter", lambda api: api)
    monkeypatch.setattr(forward, "_route_readiness", lambda *_a: {})
    monkeypatch.setattr(forward, "_existing_thesis_directions", lambda *_a: set())
    monkeypatch.setattr(forward, "_persist_prediction", lambda _db, payload: writes.append(dict(payload)))

    def score_prop(req, _identity):
        score_calls.append(req.direction)
        return {
            "research_only": True, "probability_publishable": False,
            "research_model_output": {
                "raw_specialist_probability": 0.62 if req.direction == "MORE" else 0.38,
                "provider_identity": forward.PROVIDER,
                "model_family": "NBA_POINTS_TEST_V1",
                "model_artifact_version": "v1",
                "model_artifact_checksum": "a" * 64,
                "model_timestamp": NOW.isoformat(),
            },
        }

    market_api = SimpleNamespace(
        ScorePropRequest=lambda **kwargs: SimpleNamespace(**kwargs), score_prop=score_prop,
    )
    scored = daily._score_just_confirmed_nba_offer(db, market_api, out, stat_type="POINTS")
    assert scored["status"] == "COMPLETED"
    assert scored["stat_type"] == "POINTS" and scored["snapshots_considered"] == 1
    assert scored["captured_forward_predictions"] == 2 and scored["held"] == 0
    assert set(score_calls) == {"MORE", "LESS"} and len(writes) == 2
    assert {write["direction"] for write in writes} == {"MORE", "LESS"}
    assert all(write["event_id"] == f"NBA:{OFFICIAL_GAME_ID}" for write in writes)
    assert all(write["player"] == "Dyson Daniels" and write["line"] == 24.5 for write in writes)
    assert all(write["team"] == "ATL" and write["opponent"] == "BOS" for write in writes)
    assert all(write["source_snapshot_id"] == out["capture"]["source_snapshot_id"] for write in writes)
    assert all(write["probability_publishable"] is False for write in writes)
    assert scored["row_reconciliation"]["balanced"] is True and scored["can_execute"] is False


def _multi_slate(count, *, spacing=timedelta(hours=2), statuses=None):
    """Build chronological events with exact lineups and an official schedule."""
    statuses = statuses or {}
    events, lineup_games, schedule_games = [], [], []
    for index in range(count):
        tip = TIP + spacing * index
        event_id = str(991179 + index)
        game_id = f"002260{1229 + index:04d}"
        home = _player(f"nba:{1630700 + 2 * index}", f"Home Player {index}",
                       status=statuses.get(index, "expected"))
        away = _player(f"nba:{1630701 + 2 * index}", f"Away Player {index}")
        events.append({"id": event_id, "commence_time": _z(tip)})
        lineup_games.append({
            "event_id": event_id, "game_date": probe._eastern_date(tip).isoformat(),
            "source_game_id": game_id,
            "teams": [{"team_abbr": "ATL", "home": True, "players": [home]},
                      {"team_abbr": "BOS", "home": False, "players": [away]}],
        })
        schedule_games.append({
            "gameId": game_id, "gameStatus": 1, "gameDateTimeUTC": _z(tip),
            "homeTeam": {"teamTricode": "ATL"}, "awayTeam": {"teamTricode": "BOS"},
        })
    return events, {"games": lineup_games}, {"leagueSchedule": {"gameDates": [{"games": schedule_games}]}}


def _slate_odds(event_id, tip, players):
    outcomes = []
    for name, pid, point in players:
        for side, price in (("Over", -115), ("Under", -105)):
            outcomes.append({"name": side, "description": name, "price": price,
                             "point": point, "player_id": pid})
    return {"id": event_id, "commence_time": _z(tip),
            "bookmakers": [{"key": "draftkings", "title": "DraftKings",
                            "markets": [{"key": intake.MARKET_KEY,
                                         "last_update": _z(NOW - timedelta(minutes=5)),
                                         "outcomes": outcomes}]}]}


def _slate_fetcher(events, lineups, odds, *, invalid_odds=(), calls=None):
    def fetch(url, _timeout):
        parts = urlsplit(url)
        assert parts.hostname == probe.PROPLINE_HOST and parts.scheme == "https"
        assert parse_qs(parts.query)["apiKey"] == [KEY]
        path, key = parts.path, None
        if path.endswith("/events"):
            kind, body = "EVENTS", events
        elif path.endswith("/lineups"):
            kind, body = "LINEUPS", lineups
        elif path.endswith("/odds"):
            kind = "ODDS"
            key = path.split("/events/")[1].split("/odds")[0]
            body = odds.get(key)
        elif path.endswith("/games"):
            kind = "GAMES"
            key = unquote(path.split("/players/")[1].split("/games")[0])
            body = {"player_name": key, "games": _games()["games"]}
        else:
            raise AssertionError(path)
        if calls is not None:
            calls.append((kind, key))
        raw = b"" if kind == "ODDS" and key in invalid_odds else json.dumps(body).encode()
        return 200, {"x-daily-remaining": "900", "x-daily-used": "100",
                     "Date": "Tue, 08 Dec 2026 20:00:00 GMT"}, raw
    return fetch


def test_confirmed_starter_priority_uses_only_exact_confirmed_starters():
    base, event_id = deepcopy(LINEUPS["games"]), LINEUPS["games"][0]["event_id"]
    assert intake._lineup_has_confirmed_starter(base, event_id) is False
    for status, expected in (("confirmed", True), ("official", False), ("expected", False)):
        lineups = deepcopy(LINEUPS["games"])
        lineups[0]["teams"][0]["players"][0]["status"] = status
        assert intake._lineup_has_confirmed_starter(lineups, event_id) is expected
    lineups = deepcopy(LINEUPS["games"])
    lineups[0]["teams"][0]["players"][0].update(status="confirmed", role="bench")
    assert intake._lineup_has_confirmed_starter(lineups, event_id) is False
    lineups = deepcopy(LINEUPS["games"])
    lineups[0]["teams"][0]["players"][0].update(status="confirmed", player_id="espn:1")
    assert intake._lineup_has_confirmed_starter(lineups, event_id) is False


def test_confirmed_starter_game_is_attempted_before_earlier_probable_games():
    events, lineups, schedule = _multi_slate(3, statuses={2: "confirmed"})
    odds = {}
    for index, event in enumerate(events):
        tip = TIP + timedelta(hours=2) * index
        odds[event["id"]] = _slate_odds(event["id"], tip, [
            (f"Home Player {index}", f"nba:{1630700 + 2 * index}", 22.5),
            (f"Away Player {index}", f"nba:{1630701 + 2 * index}", 19.5),
        ])
    calls = []
    db, out = _run(fetch=_slate_fetcher(events, lineups, odds, calls=calls),
                   clock_at=NOW, schedule=schedule)
    assert out["can_execute"] is False
    assert out["rotation"]["confirmed_starter_event_count"] == 1
    assert out["rotation"]["visit_order"][0] == events[2]["id"]
    assert [key for kind, key in calls if kind == "ODDS"] == [events[2]["id"]]
    assert len([kind for kind, _key in calls if kind == "GAMES"]) <= intake.MAX_GAME_LOG_CALLS
    assert out["status"] == "READBACK_VERIFIED"
    assert (out["capture"]["player"], out["capture"]["lineup_status"],
            out["capture"]["availability_basis"], out["capture"]["snapshot_blockers"]) == (
        "Home Player 2", "confirmed", "CONFIRMED_STARTER", [])
    assert db.snapshots.upserts == 1
    skipped = [o for o in out["game_outcomes"] if o["propline_event_id"] != events[2]["id"]]
    assert {o["reason"] for o in skipped} == {"CONFIRMED_OFFER_ALREADY_SELECTED"}
    assert {o["status"] for o in skipped} == {"NOT_ATTEMPTED"}


def test_probable_starter_capture_stays_held_when_it_rotates_first():
    events, lineups, schedule = _multi_slate(2)
    odds = {}
    for index, event in enumerate(events):
        tip = TIP + timedelta(hours=2) * index
        odds[event["id"]] = _slate_odds(event["id"], tip, [
            (f"Home Player {index}", f"nba:{1630700 + 2 * index}", 22.5),
        ])
    db, out = _run(fetch=_slate_fetcher(events, lineups, odds, invalid_odds={events[1]["id"]}),
                   clock_at=NOW, schedule=schedule)
    assert out["status"] == "READBACK_VERIFIED" and out["capture"]["player"] == "Home Player 0"
    assert out["capture"]["lineup_status"] == "expected"
    assert out["capture"]["availability_basis"] == "PROBABLE_STARTER"
    assert out["capture"]["snapshot_blockers"] == ["PLAYER_AVAILABILITY_RECHECK_REQUIRED"]
    assert db.snapshots.upserts == 1
    assert out["capture"]["source_snapshot_id"] in db.snapshots.rows
    assert db.snapshots.rows[out["capture"]["source_snapshot_id"]]["can_execute"] is False


def test_hourly_rotation_touches_every_eligible_event_without_starvation():
    count = 5
    events, lineups, schedule = _multi_slate(count)
    invalid = {event["id"] for event in events}
    event_ids = [event["id"] for event in events]
    hour0 = int(NOW.timestamp() // intake.ROTATION_SECONDS)
    seen, first_rotation = set(), None
    for bump in range(count - 1):
        calls = []
        _db, out = _run(fetch=_slate_fetcher(events, lineups, {}, invalid_odds=invalid, calls=calls),
                        clock_at=NOW + timedelta(hours=bump), schedule=schedule)
        start = (hour0 + bump) % count
        expected_order = event_ids[start:] + event_ids[:start]
        assert out["rotation"]["basis"] == "HOURLY_DETERMINISTIC"
        assert out["rotation"]["hour_index"] == hour0 + bump
        assert out["rotation"]["visit_order"] == expected_order
        assert out["rotation"]["confirmed_starter_event_count"] == 0
        odds_events = [key for kind, key in calls if kind == "ODDS"]
        assert odds_events == expected_order[:intake.MAX_ODDS_CALLS]
        assert len(odds_events) <= intake.MAX_ODDS_CALLS
        assert [kind for kind, _key in calls if kind == "GAMES"] == []
        assert out["status"] == "NO_OFFER_FROZEN" and out["can_execute"] is False
        assert {h["code"] for h in out["holds"]} == {"PROPLINE_ODDS_BODY_INVALID"}
        skipped = [o for o in out["game_outcomes"] if o["propline_event_id"] not in odds_events]
        assert {o["reason"] for o in skipped} == {"PASS_REQUEST_BUDGET_EXHAUSTED"}
        if bump == 0:
            first_rotation = dict(out["rotation"])
        seen.update(odds_events)
    assert seen == set(event_ids)
    calls = []
    _db, repeat = _run(fetch=_slate_fetcher(events, lineups, {}, invalid_odds=invalid, calls=calls),
                       clock_at=NOW, schedule=schedule)
    assert repeat["rotation"] == first_rotation
    assert [key for kind, key in calls if kind == "ODDS"] == first_rotation["visit_order"][:intake.MAX_ODDS_CALLS]


def test_rotation_preserves_min_lead_official_tip_cutoff():
    events, lineups, schedule = _multi_slate(3)
    official_tip_0 = TIP - timedelta(minutes=4)
    schedule["leagueSchedule"]["gameDates"][0]["games"][0]["gameDateTimeUTC"] = _z(official_tip_0)
    invalid = {event["id"] for event in events}
    calls = []
    _db, out = _run(fetch=_slate_fetcher(events, lineups, {}, invalid_odds=invalid, calls=calls),
                    clock_at=official_tip_0 - intake.MIN_LEAD, schedule=schedule)
    cutoff = next(o for o in out["game_outcomes"] if o["propline_event_id"] == events[0]["id"])
    assert cutoff["status"] == "HELD" and cutoff["reason"] == "EVENT_TOO_CLOSE_TO_OFFICIAL_TIP"
    odds_events = [key for kind, key in calls if kind == "ODDS"]
    assert events[0]["id"] not in odds_events
    eligible_order = [eid for eid in out["rotation"]["visit_order"] if eid != events[0]["id"]]
    assert odds_events == eligible_order[:intake.MAX_ODDS_CALLS]
    assert {h["code"] for h in out["holds"]} == {"PROPLINE_ODDS_BODY_INVALID"}


def test_simultaneous_same_tip_confirmed_games_do_not_starve_within_same_hour():
    # Two same-tip confirmed games both become eligible only 5 minutes before the
    # MIN_LEAD cutoff within the same UTC hour. Pass 1 captures the first confirmed
    # game; Pass 2 (10 s later, same hour_index, still strictly <= wall-clock now)
    # must prioritize the unserved confirmed peer before the cutoff expires it.
    if NOW.second >= 20:
        pass1_clock = NOW - timedelta(seconds=15)
        pass2_clock = NOW - timedelta(seconds=5)
    else:
        pass1_clock = NOW + timedelta(seconds=5)
        pass2_clock = NOW + timedelta(seconds=15)
    same_tip = pass2_clock + intake.MIN_LEAD + timedelta(minutes=5)
    expiry_clock = same_tip - intake.MIN_LEAD
    assert int(pass1_clock.timestamp() // intake.ROTATION_SECONDS) == int(
        pass2_clock.timestamp() // intake.ROTATION_SECONDS
    )
    same_tip_date = probe._eastern_date(same_tip).isoformat()
    events = [
        {"id": "993001", "commence_time": _z(same_tip)},
        {"id": "993002", "commence_time": _z(same_tip)},
    ]
    lineups = {"games": [
        {"event_id": "993001", "game_date": same_tip_date, "source_game_id": "0022602001",
         "teams": [{"team_abbr": "ATL", "home": True,
                    "players": [_player("nba:1630700", "Confirmed One", status="confirmed")]},
                   {"team_abbr": "BOS", "home": False,
                    "players": [_player("nba:1630701", "Confirmed Two")]}]},
        {"event_id": "993002", "game_date": same_tip_date, "source_game_id": "0022602002",
         "teams": [{"team_abbr": "ATL", "home": True,
                    "players": [_player("nba:1630702", "Confirmed Three", status="confirmed")]},
                   {"team_abbr": "BOS", "home": False,
                    "players": [_player("nba:1630703", "Confirmed Four")]}]},
    ]}
    schedule = {"leagueSchedule": {"gameDates": [{"games": [
        {"gameId": "0022602001", "gameStatus": 1, "gameDateTimeUTC": _z(same_tip),
         "homeTeam": {"teamTricode": "ATL"}, "awayTeam": {"teamTricode": "BOS"}},
        {"gameId": "0022602002", "gameStatus": 1, "gameDateTimeUTC": _z(same_tip),
         "homeTeam": {"teamTricode": "ATL"}, "awayTeam": {"teamTricode": "BOS"}},
    ]}]}}
    odds = {}
    for eid, name, pid, line in (
        ("993001", "Confirmed One", "nba:1630700", 21.5),
        ("993002", "Confirmed Three", "nba:1630702", 24.5),
    ):
        entry = _slate_odds(eid, same_tip, [(name, pid, line)])
        entry["bookmakers"][0]["markets"][0]["last_update"] = _z(pass1_clock - timedelta(minutes=2))
        odds[eid] = entry

    shared_db = _DB()
    calls1: list[tuple[str, str | None]] = []
    _, out1 = _run(db=shared_db, fetch=_slate_fetcher(events, lineups, odds, calls=calls1),
                   clock_at=pass1_clock, schedule=schedule)
    assert out1["status"] == "READBACK_VERIFIED"
    first_event = out1["capture"]["propline_event_id"]
    assert [key for kind, key in calls1 if kind == "ODDS"] == [first_event]

    calls2: list[tuple[str, str | None]] = []
    _, out2 = _run(db=shared_db, fetch=_slate_fetcher(events, lineups, odds, calls=calls2),
                   clock_at=pass2_clock, schedule=schedule)
    assert out2["status"] == "READBACK_VERIFIED"
    second_event = out2["capture"]["propline_event_id"]
    assert {first_event, second_event} == {"993001", "993002"}
    assert out2["rotation"]["visit_order"][0] == second_event
    assert [key for kind, key in calls2 if kind == "ODDS"] == [second_event]
    assert len(shared_db.snapshots.rows) == 2

    # At the MIN_LEAD boundary both games expire cleanly after both were served.
    _, expired = _run(db=shared_db, fetch=_slate_fetcher(events, lineups, odds),
                      clock_at=expiry_clock, schedule=schedule)
    assert expired["status"] == "NO_UPCOMING_NBA_EVENT"
    assert out1["can_execute"] is False and out2["can_execute"] is False
