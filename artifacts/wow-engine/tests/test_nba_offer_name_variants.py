"""Quotes that spell a matched player's name differently (#1988). First live board: 167 of 1,036 offers held."""
from __future__ import annotations

from copy import deepcopy

import pytest

import tests.test_nba_propline_points_offer_intake as base
from tests.test_nba_propline_points_offer_intake import _fresh_state  # noqa: F401
from v17 import nba_propline_points_offer_intake as intake

CONFLICT = "OFFER_PLAYER_NAME_IDENTITY_CONFLICT"


def resolve(quoted, official="Dyson Daniels", *, pid="nba:1630700", role="starter", status="confirmed", extra=()):
    player = {**base._player("nba:1630700", official), "role": role, "status": status}
    game = {"teams": [{"team_abbr": "ATL", "players": [player, *extra]},
                      {"team_abbr": "BOS", "players": [base._player("nba:1628369", "Jayson Tatum")]}]}
    side = {"player_id": pid}
    try:
        return intake._lineup_player(game, {"player": quoted, "over": side, "under": side})[2]
    except intake._Hold as hold:
        return hold.code


@pytest.mark.parametrize("quoted,official", [
    ("Dyson Daniels (ATL)", "Dyson Daniels"), ("Dyson Daniels (atl) ", "Dyson Daniels"),
    ("Darius Acuff Jr. (ATL)", "Darius Acuff Jr."), ("Egor Demin", "Egor Dëmin"), ("Egor Dëmin", "Egor Demin"),
    ("Egor Demin (ATL)", "Egor Dëmin"), ("Nikola Jokic", "Nikola Jokić"), ("Luka Doncic", "Luka Dončić"),
    ("Dennis Schroder", "Dennis Schröder"), ("Nikola Durisic", "Nikola Đurišić"), ("De'Andre Hunter (ATL)", "De'Andre Hunter"),
])
def test_accents_and_the_players_own_team_suffix_resolve(quoted, official):
    assert resolve(quoted, official) == "1630700"


@pytest.mark.parametrize("quoted,official", [
    ("Dyson Daniels (BOS)", "Dyson Daniels"), ("Dyson Daniels (XYZ)", "Dyson Daniels"), ("(ATL)", "Dyson Daniels"),
    ("Trey Murphy", "Trey Murphy III"), ("Trey Murphy (ATL)", "Trey Murphy III"), ("Trey Murphy III", "Trey Murphy"),
    ("Darius Acuff", "Darius Acuff Jr."), ("Bogus Teammate (ATL)", "Dyson Daniels"), ("D Daniels", "Dyson Daniels"),
    ("Dyson Daniels (ATL) (ATL)", "Dyson Daniels"),
])
def test_any_other_difference_stays_a_conflict(quoted, official):
    assert resolve(quoted, official) == CONFLICT


def test_a_variant_needs_the_official_id():
    assert resolve("Dyson Daniels (ATL)", pid="") == "PLAYER_NOT_IN_LINEUP"
    assert resolve("Egor Demin", "Egor Dëmin", pid="") == "PLAYER_NOT_IN_LINEUP"
    assert resolve("Dyson Daniels (ATL)", pid="nba:1") == "PLAYER_NOT_IN_LINEUP"
    twin = base._player("nba:1630700", "Dyson Daniels")
    assert resolve("Dyson Daniels (ATL)", extra=[twin]) == "PLAYER_IDENTITY_NOT_UNIQUE"


def test_a_variant_does_not_change_role_or_status_rules():
    assert resolve("Dyson Daniels (ATL)", role="bench") == "PLAYER_ROLE_NOT_STARTER"
    assert resolve("Dyson Daniels (ATL)", status="questionable") == "PLAYER_LINEUP_STATUS_NOT_PLAYABLE"


def _quoted_as(name):
    odds = deepcopy(base.ODDS)
    for book in odds["bookmakers"]:
        for market in book["markets"]:
            for outcome in market["outcomes"]:
                if outcome["description"] == "Dyson Daniels":
                    outcome["description"] = name
    return odds


def test_a_suffixed_quote_is_stored_under_the_official_name_with_the_same_calls():
    plain_urls, urls = [], []

    def spy(seen):
        fetch = base._fetcher(odds=_quoted_as("Dyson Daniels (ATL)") if seen is urls else base.ODDS)

        def get(url, *args, **kwargs):
            seen.append(url)
            return fetch(url, *args, **kwargs)
        return get

    _, plain = base._run(fetch=spy(plain_urls))
    base.clear_interactive_runtime_caches()  # the lineup response is cached between passes
    db, out = base._run(fetch=spy(urls))
    assert out["status"] == plain["status"] == "READBACK_VERIFIED" and out["capture"]["player"] == "Dyson Daniels"
    assert out["capture"]["source_snapshot_id"] and db.snapshots.upserts == 1
    assert urls == plain_urls, "same provider calls, and the game log is asked for by the official name"
