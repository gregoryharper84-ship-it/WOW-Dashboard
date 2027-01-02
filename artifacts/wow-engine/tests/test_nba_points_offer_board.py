"""Every two-sided POINTS offer near tip is stored from the response already fetched (#1988)."""
from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import pytest

import v17.nba_points_offer_board as board
import v17.nba_propline_points_offer_intake as intake
from tests import test_nba_propline_points_offer_intake as base
from tests.test_nba_propline_points_offer_intake import NOW, TIP, _fresh_state, _z  # noqa: F401

NEAR = TIP - timedelta(minutes=30)
RECEIPT = {"sha256": "a" * 64, "bytes": 10, "fetched_at": NEAR.isoformat()}
LINEUP = {"sha256": "b" * 64, "bytes": 10, "fetched_at": NEAR.isoformat()}


def pair(name, pid, point, over=-115, under=-105):
    return [base._outcome("Over", over, point, name, pid), base._outcome("Under", under, point, name, pid)]


def odds(*books, updated=NEAR):
    return {"id": "991179", "commence_time": _z(TIP), "bookmakers": [
        {"key": key, "markets": [{"key": intake.MARKET_KEY, "last_update": _z(updated - timedelta(minutes=5)),
                                  "outcomes": outcomes}]} for key, outcomes in books]}


FULL = odds(("draftkings", pair("Dyson Daniels", "nba:1630700", 14.5) + pair("Jayson Tatum", "nba:1628369", 27.5)
             + pair("Bench Guy", "nba:55", 6.5)),
            ("fanduel", pair("Dyson Daniels", "nba:1630700", 15.0, 105, -135)
             + [base._outcome("Over", -110, 8.5, "One Side", "nba:56")]))


def game():
    return {**deepcopy(base.LINEUPS["games"][0]), "official_start_time_utc": TIP.isoformat(),
            "official_schedule_receipt": {"observed_at": NEAR.isoformat()}}


class Boards:
    def __init__(self, fail=False, corrupt=False):
        self.rows, self.fail, self.corrupt = {}, fail, corrupt

    def upsert(self, row, on_conflict=None, ignore_duplicates=False):
        assert on_conflict == "board_sha256" and ignore_duplicates is True
        if self.fail:
            raise OSError("relation does not exist")
        self.rows.setdefault(row["board_sha256"], deepcopy(row))
        return self

    def select(self, _cols):
        return self

    def eq(self, column, value):
        self._hit = [r for r in self.rows.values() if r[column] == value]
        return self

    def limit(self, _n):
        return self

    def execute(self):
        rows = deepcopy(getattr(self, "_hit", []))
        if self.corrupt and rows:
            rows[0]["offers"][0]["line"] = 99.5
        return base._Result(rows)


class DB(base._DB):
    def __init__(self, **kw):
        super().__init__(); self.boards = Boards(**kw)

    def table(self, name):
        return self.boards if name == board.TABLE else super().table(name)


def record(db, data=FULL, now=NEAR, the_game=None, **receipt):
    g, ambiguous = the_game or game(), []
    return board.record_board(db, game=g, offers=intake._two_sided_offers(data, "991179", TIP, NEAR, ambiguous), ambiguous=ambiguous,
                              resolve=lambda o: intake._lineup_player(g, o),
                              odds_receipt={**RECEIPT, **receipt}, lineup_receipt=LINEUP, now=now)


def test_every_player_book_and_line_is_kept_with_identity_or_a_typed_reason():
    db = DB(); out = record(db)
    assert (out["stored"], out["offers"], out["matched_players"]) == ("READBACK_VERIFIED", 4, 2)
    (row,) = db.boards.rows.values()
    got = {(o["book"], o["player"], o["line"]): (o["identity"], o["nba_person_id"], o["team"], o["lineup_status"]) for o in row["offers"]}
    assert got == {("draftkings", "Dyson Daniels", 14.5): (board.MATCHED, "1630700", "ATL", "expected"),
                   ("draftkings", "Jayson Tatum", 27.5): (board.MATCHED, "1628369", "BOS", "expected"),
                   ("draftkings", "Bench Guy", 6.5): ("PLAYER_NOT_IN_LINEUP", None, None, None),
                   ("fanduel", "Dyson Daniels", 15.0): (board.MATCHED, "1630700", "ATL", "expected")}
    price = next(o for o in row["offers"] if o["book"] == "fanduel")
    assert (price["over_price"], price["under_price"]) == (105, -135)
    assert row["event_id"] == f"NBA:{base.OFFICIAL_GAME_ID}" and row["can_execute"] is False
    assert not any("prob" in key for o in row["offers"] for key in (*o, *row))


def test_a_name_spelling_hold_keeps_the_provider_id_but_never_a_verified_one():
    db = DB(); record(db, odds(("dk", pair("Dyson Daniels Jr.", "nba:1630700", 14.5))))
    (offer,) = next(iter(db.boards.rows.values()))["offers"]
    assert (offer["identity"], offer["nba_person_id"]) == ("OFFER_PLAYER_NAME_IDENTITY_CONFLICT", None)
    assert offer["provider_player_id"] == "nba:1630700"


@pytest.mark.parametrize("now,stored", [(TIP, "AFTER_TIP_NOT_STORED"), (TIP + timedelta(seconds=1), "AFTER_TIP_NOT_STORED"),
                                        (TIP - timedelta(minutes=61), "NOT_NEAR_TIP")])
def test_nothing_is_stored_after_tip_or_hours_before(now, stored):
    db = DB()
    assert record(db, now=now)["stored"] == stored and not db.boards.rows


def test_the_same_response_is_one_row_across_fetches_and_a_new_one_is_another():
    db = DB(); record(db)
    later = game(); later["official_schedule_receipt"] = {"observed_at": TIP.isoformat()}
    record(db, now=NEAR + timedelta(minutes=4), the_game=later, fetched_at=(NEAR + timedelta(minutes=4)).isoformat())
    assert len(db.boards.rows) == 1 and next(iter(db.boards.rows.values()))["frozen_at"] == NEAR.isoformat()
    record(db, sha256="c" * 64)
    confirmed = game(); confirmed["teams"][0]["players"][0]["status"] = "confirmed"
    record(db, the_game=confirmed)
    assert len(db.boards.rows) == 3


def test_a_wrong_readback_or_an_unexpected_error_is_reported_not_raised():
    assert record(DB(corrupt=True))["stored"] == "READBACK_MISMATCH"
    assert record(DB(fail=True))["stored"] == "FAILED_OSError"

    def broken(_offer):
        raise KeyError("bug")
    out = board.record_board(DB(), game=game(), offers=intake._two_sided_offers(FULL, "991179", TIP, NEAR),
                             resolve=broken, odds_receipt=RECEIPT, lineup_receipt=LINEUP, now=NEAR)
    assert out["stored"] == "FAILED_KeyError"


TATUM = pair("Jayson Tatum", "nba:1628369", 27.5)


@pytest.mark.parametrize("repeat", [
    [base._outcome("Over", 120, 14.5, "Dyson Daniels", "nba:1630700")],
    [base._outcome("Under", 120, 14.5, "Dyson Daniels", "nba:1630700")],
    [base._outcome("Over", -115, 14.5, "Dyson Daniels", "nba:999")],
])
@pytest.mark.parametrize("first", [False, True])
def test_a_conflicting_repeat_is_recorded_as_ambiguous_and_never_priced(repeat, first):
    daniels = pair("Dyson Daniels", "nba:1630700", 14.5)
    data = odds(("dk", (repeat + daniels if first else daniels + repeat) + TATUM))
    assert [o["player"] for o in intake._two_sided_offers(data, "991179", TIP, NEAR)] == ["Jayson Tatum"]
    db = DB(); out = record(db, data)
    (row,) = db.boards.rows.values()
    assert [o["player"] for o in row["offers"]] == ["Jayson Tatum"] and out["excluded"] == 1
    assert row["excluded"] == [{"book": "dk", "player": "Dyson Daniels", "line": 14.5, "reason": "QUOTE_AMBIGUOUS"}]


def test_a_conflict_across_two_markets_of_one_book_is_ambiguous_and_an_exact_repeat_is_one_offer():
    data = odds(("dk", TATUM), ("dk", pair("Jayson Tatum", "nba:1628369", 27.5, -140, 110)))
    ambiguous = []
    assert intake._two_sided_offers(data, "991179", TIP, NEAR, ambiguous) == [] and len(ambiguous) == 1
    ambiguous = []
    assert len(intake._two_sided_offers(odds(("dk", TATUM + TATUM), ("dk", TATUM)), "991179", TIP, NEAR, ambiguous)) == 1 and not ambiguous
    two_books = odds(("dk", TATUM), ("fd", pair("Jayson Tatum", "nba:1628369", 27.5, -140, 110)))
    assert len(intake._two_sided_offers(two_books, "991179", TIP, NEAR, ambiguous)) == 2 and not ambiguous


def test_a_quote_too_old_when_frozen_is_excluded_with_its_reason():
    db = DB(); record(db, now=NEAR + timedelta(minutes=5, seconds=1))  # quoted 5 minutes before the fetch
    (row,) = db.boards.rows.values()
    assert row["offers"] == [] and row["offer_count"] == 0 and {x["reason"] for x in row["excluded"]} == {"QUOTE_STALE_AT_CAPTURE"}
    assert len(row["excluded"]) == 4 and not any("price" in key for x in row["excluded"] for key in x)


@pytest.mark.parametrize("status", ["confirmed", "Confirmed", "official", "expected"])
def test_the_lineup_word_is_kept_exactly_as_sent(status):
    g = game(); g["teams"][0]["players"][0]["status"] = status
    db = DB(); record(db, the_game=g)
    words = {o["lineup_status"] for r in db.boards.rows.values() for o in r["offers"] if o["identity"] == board.MATCHED}
    assert status in words


def test_nothing_is_fetched_or_stored_without_the_owner_source_permit(monkeypatch):
    permit = intake.SOURCE_USE_PERMIT
    assert {"ODDS_PLAYER_PROPS", "LINEUPS"} <= permit.purposes and permit.retention and not permit.republication
    monkeypatch.setattr(intake, "SOURCE_USE_PERMIT", None)
    calls, db = [], DB(); base._run(db, permit=None, calls=calls)
    assert calls == [] and not db.boards.rows


def near_pass(db, monkeypatch, calls=None):
    """The real intake 30 minutes before tip; the V17 validator uses the wall clock, so move the slate."""
    shift = NEAR - NOW
    tip = TIP - shift
    monkeypatch.setattr(base, "TIP", tip)
    lineups = deepcopy(base.LINEUPS); lineups["games"][0]["game_date"] = base.probe._eastern_date(tip).isoformat()
    data = deepcopy(FULL); data["commence_time"] = _z(tip)
    for book in data["bookmakers"]:
        book["markets"][0]["last_update"] = _z(NOW - timedelta(minutes=5))
    events = deepcopy(base.EVENTS); events[0]["commence_time"] = _z(tip)
    schedule = deepcopy(base.OFFICIAL_SCHEDULE)
    schedule["leagueSchedule"]["gameDates"][0]["games"][0]["gameDateTimeUTC"] = _z(tip)
    base.clear_interactive_runtime_caches()
    return base._run(db, schedule=schedule, events=events, lineups=lineups, odds=data, calls=calls)


def test_intake_stores_the_board_with_no_extra_call_and_an_unchanged_snapshot(monkeypatch):
    calls, db = [], DB()
    _, out = near_pass(db, monkeypatch, calls)
    assert [kind for kind, _q in calls] == ["EVENTS", "LINEUPS", "ODDS", "GAMES"]
    assert out["status"] == "READBACK_VERIFIED" and len(db.snapshots.rows) == 1
    assert [(b["stored"], b["offers"], b["matched_players"]) for b in out["offer_boards"]] == [("READBACK_VERIFIED", 4, 2)]
    missing = DB(fail=True)
    _, same = near_pass(missing, monkeypatch)
    assert same["status"] == "READBACK_VERIFIED" and same["offer_boards"][0]["stored"] == "FAILED_OSError"
    assert missing.snapshots.rows == db.snapshots.rows


def test_an_ordinary_hourly_pass_stores_no_board():
    db = DB(); _, out = base._run(db)
    assert out["status"] == "READBACK_VERIFIED" and out["offer_boards"][0]["stored"] == "NOT_NEAR_TIP" and not db.boards.rows


def test_only_the_points_intake_uses_the_writer():
    users = {p.name for p in Path(board.__file__).parent.rglob("*.py") if "import nba_points_offer_board" in p.read_text(errors="ignore")}
    assert users == {"nba_propline_points_offer_intake.py"}
