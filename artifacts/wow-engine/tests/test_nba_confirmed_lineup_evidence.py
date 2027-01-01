"""All ten confirmed NBA starters are stored from the response already fetched (#1988)."""
from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from email.utils import format_datetime
from hashlib import sha256
import json

import pytest

import v17.nba_confirmed_lineup_evidence as evidence
import v17.nba_propline_points_offer_intake as intake
from tests import test_nba_propline_points_offer_intake as base
from tests.test_nba_propline_points_offer_intake import NOW, OFFICIAL_GAME_ID, TIP, TIP_DATE, _fresh_state, _z  # noqa: F401

HOME = [("nba:1630700", "Dyson Daniels")] + [(f"nba:{n}", f"Home {n}") for n in (11, 12, 13, 14)]
AWAY = [("nba:1628369", "Jayson Tatum")] + [(f"nba:{n}", f"Away {n}") for n in (21, 22, 23, 24)]


def side(people, abbr, home, status="confirmed"):
    return {"team_abbr": abbr, "home": home, "status": status, "updated_at": _z(NOW - timedelta(minutes=5)),
            "players": [base._player(pid, name, status=status) for pid, name in people]
            + [base._player(f"nba:{900 + home}", "Bench", role="bench", status="expected")]}


def lineups(home=HOME, away=AWAY, **kw):
    return {"games": [{"event_id": "991179", "game_date": TIP_DATE, "source_game_id": OFFICIAL_GAME_ID,
                       "teams": [side(home, "ATL", True, **kw), side(away, "BOS", False)]}]}


def slate(data, at=NOW):
    return {"status": 200, "body": json.dumps(data).encode(), "fetched_at": at.isoformat(), "source_http_date": format_datetime(at, usegmt=True)}


def game(data):
    return {**data["games"][0], "official_start_time_utc": TIP.isoformat(), "official_schedule_receipt": {"source": "NBA_CDN_SCHEDULE_V2"}}


def build(data, at=NOW, frozen=None):
    return evidence.lineup_row(slate=slate(data, at), game=game(data), frozen_at=frozen or at)


class LineupTable:
    def __init__(self, fail=False):
        self.rows, self.fail, self.updates = {}, fail, 0

    def upsert(self, row, on_conflict=None, ignore_duplicates=False):
        assert on_conflict == "observation_sha256" and ignore_duplicates is True
        if self.fail:
            raise OSError("relation does not exist")
        self.rows.setdefault(row["observation_sha256"], {**deepcopy(row), "received_at": row["frozen_at"]})
        return self

    def select(self, _cols):
        return self

    def eq(self, column, value):
        self._hit = [r for r in self.rows.values() if r[column] == value]
        return self

    def limit(self, _n):
        return self

    def execute(self):
        return base._Result(deepcopy(getattr(self, "_hit", [])))


class DB(base._DB):
    def __init__(self, fail=False):
        super().__init__(); self.lineups = LineupTable(fail)

    def table(self, name):
        return self.lineups if name == evidence.TABLE else super().table(name)


def fetcher(data, calls=None):
    inner = base._fetcher(lineups=data, calls=calls)

    def fetch(url, timeout):
        status, headers, body = inner(url, timeout)
        return status, {**headers, "Date": format_datetime(NOW, usegmt=True)}, body
    return fetch


def test_complete_ten_with_identity_and_source_lineage():
    row = build(lineups())
    assert (row["status"], row["reason"], row["home_team"], row["away_team"]) == ("CONFIRMED", "CONFIRMED", "ATL", "BOS")
    assert {p["nba_person_id"] for p in row["home_starters"]} == {"1630700", "11", "12", "13", "14"}
    assert {p["nba_person_id"] for p in row["away_starters"]} == {"1628369", "21", "22", "23", "24"}
    assert all(p["provider_player_id"] == "nba:" + p["nba_person_id"] for p in row["home_starters"] + row["away_starters"])
    assert row["source_sha256"] == sha256(slate(lineups())["body"]).hexdigest() and row["source_bytes"] > 0
    assert row["source_fetched_at"] == row["frozen_at"] == NOW.isoformat() and row["official_tip"] == TIP.isoformat()
    assert row["official_tip_receipt"]["source"] == "NBA_CDN_SCHEDULE_V2" and row["can_execute"] is False


@pytest.mark.parametrize("home,away,reason", [
    (HOME[:4], AWAY, "STARTER_COUNT_INVALID"), (HOME + [("nba:15", "Sixth")], AWAY, "STARTER_COUNT_INVALID"),
    (HOME, AWAY[:4], "STARTER_COUNT_INVALID"), (HOME, AWAY + [("nba:25", "Sixth")], "STARTER_COUNT_INVALID"),
    (HOME[:4] + [HOME[0]], AWAY, "STARTER_ID_INVALID"), (HOME, AWAY[:4] + [AWAY[0]], "STARTER_ID_INVALID"),
    (HOME, AWAY[:4] + [HOME[0]], "STARTER_OVERLAP"),
    (HOME[:4] + [("", "No id")], AWAY, "STARTER_ID_INVALID"), (HOME[:4] + [(None, "No id")], AWAY, "STARTER_ID_INVALID"),
    (HOME[:4] + [("espn:77", "Other id")], AWAY, "PLAYER_IDENTITY_UNKNOWN"), (HOME[:4] + [("nba:abc", "Bad id")], AWAY, "PLAYER_IDENTITY_UNKNOWN"),
])
def test_wrong_count_duplicate_overlap_and_unknown_identity_hold(home, away, reason):
    row = build(lineups(home, away))
    assert (row["status"], row["reason"]) == ("HELD", reason)
    assert row["home_starters"] == row["away_starters"] == [] and row["starters_sha256"] is None


def test_expected_starters_never_count_as_confirmed():
    assert build(lineups(status="expected"))["reason"] == "TEAM_LINEUP_NOT_CONFIRMED"
    one = lineups(); one["games"][0]["teams"][0]["players"][2]["status"] = "expected"
    assert build(one)["reason"] == "STARTER_NOT_CONFIRMED"


@pytest.mark.parametrize("at,frozen", [(TIP, TIP), (TIP + timedelta(minutes=1), None), (TIP - timedelta(minutes=1), TIP), (NOW, NOW - timedelta(seconds=1))])
def test_late_or_out_of_order_evidence_holds(at, frozen):
    row = build(lineups(), at, frozen)
    assert (row["status"], row["reason"]) == ("HELD", "NBA_FROZEN_SOURCE_NOT_PREGAME")


def test_nothing_is_stored_at_or_after_tip():
    db = DB()
    out = evidence.record_lineup(db, slate=slate(lineups()), game=game(lineups()), now=TIP)
    assert out["stored"] == "AFTER_TIP_NOT_STORED" and not db.lineups.rows


def test_changed_body_or_clock_or_game_identity_holds():
    good = slate(lineups())
    for change, reason in (({"source_http_date": None}, "SOURCE_HTTP_DATE_INVALID"),
                           ({"source_http_date": format_datetime(NOW - timedelta(hours=1), usegmt=True)}, "NBA_SOURCE_CLOCK_SKEW_EXCEEDED")):
        assert evidence.lineup_row(slate={**good, **change}, game=game(lineups()), frozen_at=NOW)["reason"] == reason
    other = {**game(lineups()), "source_game_id": "0022600001"}
    assert evidence.lineup_row(slate=good, game=other, frozen_at=NOW)["reason"] == "GAME_IDENTITY_INVALID"


def captured(data, db=None, calls=None):
    db = db or DB()
    return base._run(db, fetch=fetcher(data, calls))


def test_intake_stores_the_ten_with_no_extra_provider_call_and_an_unchanged_snapshot():
    calls = []
    db, out = captured(lineups(), calls=calls)
    assert [kind for kind, _q in calls] == ["EVENTS", "LINEUPS", "ODDS", "GAMES"]
    assert [e["stored"] for e in out["lineup_evidence"]] == ["READBACK_VERIFIED"]
    (row,), (snapshot,) = db.lineups.rows.values(), db.snapshots.rows.values()
    assert row["status"] == "CONFIRMED" and "home_starters" not in json.dumps(snapshot)
    ten = evidence.confirmed_ten([row], snapshot)
    assert len(ten["home"]) == len(ten["away"]) == 5 and ten["same_response_as_offer"] is True and ten["can_execute"] is False
    # The same visit without the evidence writer stores exactly the same snapshot.
    base.clear_interactive_runtime_caches()
    old, _ = captured(lineups(), DB(fail=True))
    assert old.snapshots.rows == db.snapshots.rows


def test_a_missing_table_never_affects_the_offer():
    db, out = captured(lineups(), DB(fail=True))
    assert out["status"] == "READBACK_VERIFIED" and db.snapshots.upserts == 1
    assert out["lineup_evidence"][0]["stored"] == "FAILED_OSError"


def test_an_unconfirmed_lineup_hours_before_tip_is_not_stored_but_near_tip_is():
    db, data = DB(), lineups(status="expected")
    assert evidence.record_lineup(db, slate=slate(data), game=game(data), now=NOW)["stored"] == "NOT_NEAR_TIP" and not db.lineups.rows
    near = TIP - timedelta(minutes=30)
    assert evidence.record_lineup(db, slate=slate(data, near), game=game(data), now=near)["stored"] == "READBACK_VERIFIED"


def test_the_same_response_is_stored_once():
    db = DB()
    for later in (0, 30):
        evidence.record_lineup(db, slate=slate(lineups()), game=game(lineups()), now=NOW + timedelta(seconds=later))
    assert len(db.lineups.rows) == 1


def test_identical_bytes_at_distinct_fetch_times_preserve_both_observations():
    db, data = DB(), lineups()
    first, second = slate(data, NOW), slate(data, NOW + timedelta(minutes=5))
    assert first["body"] == second["body"]
    assert evidence.record_lineup(db, slate=first, game=game(data), now=NOW)["stored"] == "READBACK_VERIFIED"
    assert evidence.record_lineup(db, slate=second, game=game(data), now=NOW + timedelta(minutes=5))["stored"] == "READBACK_VERIFIED"
    assert len(db.lineups.rows) == 2
    assert {row["source_fetched_at"] for row in db.lineups.rows.values()} == {first["fetched_at"], second["fetched_at"]}


def test_schedule_refresh_preserves_first_receipt_without_orphaning_board():
    db, data = DB(), lineups()
    capture = slate(data)
    first, second = game(data), game(data)
    first["official_schedule_receipt"].update(observed_at=NOW.isoformat(), sha256="a"*64, bytes=100, http_date=format_datetime(NOW, usegmt=True))
    second["official_schedule_receipt"].update(observed_at=(NOW + timedelta(seconds=30)).isoformat(), sha256="b"*64, bytes=101, http_date=format_datetime(NOW + timedelta(seconds=30), usegmt=True))
    assert evidence.record_lineup(db, slate=capture, game=first, now=NOW)["stored"] == "READBACK_VERIFIED"
    assert evidence.record_lineup(db, slate=capture, game=second, now=NOW + timedelta(seconds=30))["stored"] == "READBACK_VERIFIED"
    (stored,) = db.lineups.rows.values()
    assert stored["source_fetched_at"] == capture["fetched_at"]
    assert stored["official_tip_receipt"] == first["official_schedule_receipt"]


def test_material_schedule_identity_changes_do_not_deduplicate():
    data = lineups()
    first, second, third = game(data), game(data), game(data)
    second["official_start_time_utc"] = (TIP + timedelta(minutes=5)).isoformat()
    third["official_schedule_receipt"]["source"] = "OTHER_SOURCE"
    a = evidence.lineup_row(slate=slate(data), game=first, frozen_at=NOW)
    for changed in (second, third):
        b = evidence.lineup_row(slate=slate(data), game=changed, frozen_at=NOW)
        assert a["observation_sha256"] != b["observation_sha256"]


def stored(data, minutes):
    at = NOW + timedelta(minutes=minutes); row = build(data, at)
    return {**row, "received_at": at.isoformat()}


def snapshot_row():
    db, _ = captured(lineups())
    return next(iter(db.snapshots.rows.values()))


SWAP = lineups(HOME[:4] + [("nba:15", "Late change")])


@pytest.mark.parametrize("later,reason", [
    ([SWAP], "STARTERS_CHANGED_AFTER_CONFIRMATION"), ([SWAP, lineups()], "STARTERS_CHANGED_AFTER_CONFIRMATION"),
    ([lineups(status="expected")], "LINEUP_HELD_AFTER_CONFIRMATION"), ([lineups(status="expected"), lineups()], "LINEUP_HELD_AFTER_CONFIRMATION"),
])
def test_a_change_after_confirmation_holds_the_game_for_good(later, reason):
    rows = [stored(lineups(), 0)] + [stored(d, 5 * (i + 1)) for i, d in enumerate(later)]
    with pytest.raises(evidence.LineupHold, match=reason):
        evidence.confirmed_ten(rows, snapshot_row())


def test_reader_accepts_a_later_confirmation_and_refuses_everything_else():
    snap = snapshot_row(); wait, ok = stored(lineups(status="expected"), 0), stored(lineups(), 5)
    assert evidence.confirmed_ten([ok, wait], snap)["confirmed_at"] == ok["received_at"]
    # A snapshot stored before this table existed has no rows and simply holds.
    for rows, reason in (([], "NO_CONFIRMED_TEN"), ([wait], "NO_CONFIRMED_TEN"),
                         ([{**ok, "received_at": TIP.isoformat()}], "EVIDENCE_AFTER_TIP"),
                         ([{**ok, "official_tip": (TIP + timedelta(minutes=30)).isoformat()}], "OFFICIAL_TIP_CHANGED"),
                         ([{**ok, "home_starters": ok["home_starters"][:4]}], "STORED_TEN_INVALID"),
                         ([{**ok, "home_starters": ok["away_starters"]}], "STORED_TEN_INVALID"),
                         ([{**ok, "event_id": "NBA:0022600001"}], "NO_CONFIRMED_TEN")):
        with pytest.raises(evidence.LineupHold, match=reason):
            evidence.confirmed_ten(rows, snap)
    traded = deepcopy(snap); traded["role_status"]["team"] = "BOS"
    with pytest.raises(evidence.LineupHold, match="OFFER_PLAYER_NOT_IN_TEN"):
        evidence.confirmed_ten([ok], traded)


def test_only_the_points_intake_uses_the_writer():
    from pathlib import Path
    root = Path(evidence.__file__).parent
    users = {p.name for p in root.rglob("*.py") if "nba_confirmed_lineup_evidence" in p.read_text(errors="ignore")}
    assert users == {"nba_propline_points_offer_intake.py"}
