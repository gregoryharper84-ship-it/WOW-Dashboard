"""November 2, 2026 Central evening slate crossed midnight UTC.

ESPN files a game under its Eastern calendar day, so Monday's 7:00-7:30 PM CT
games (01:00-01:30Z on Nov 3) live under ``dates=20261102``. A discovery window
that opens at 00:05Z Nov 3 used to derive only ``dates=20261103``, so those
games were never requested and every family reconciled as an empty
``NO_EVENTS_RETURNED`` board instead of an acquisition result.

This is partition/query plumbing only. Classification, probabilities and
``can_execute`` are untouched.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from v17 import cross_sport_resilience_overlay as resilience
from v17 import cross_sport_winner_discovery as discovery
from v17 import scout_secondary_source as secondary

SLATE_DATE = "2026-11-02"
CHICAGO = "America/Chicago"
# Monday 7:05 PM CT: already Nov 3 in UTC, still the Nov 2 local slate.
RUN_START = datetime(2026, 11, 3, 0, 5, tzinfo=timezone.utc)
WINDOW = {
    "dateFormat": "iso",
    "commenceTimeFrom": "2026-11-03T00:05:00Z",
    "commenceTimeTo": "2026-11-03T05:59:59Z",
}


def _game(event_id: str, start: str, home: str, away: str) -> dict:
    return {
        "id": event_id,
        "date": start,
        "status": {"type": {"name": "STATUS_SCHEDULED"}},
        "competitions": [{
            "competitors": [
                {"homeAway": "home", "team": {"displayName": home}},
                {"homeAway": "away", "team": {"displayName": away}},
            ],
        }],
    }


# Filed under the Nov 2 Eastern scoreboard day.
MONDAY_GAMES = {
    "americanfootball_nfl": _game(
        "401", "2026-11-03T01:15:00Z", "Seattle Seahawks", "Chicago Bears"
    ),
    "icehockey_nhl": _game(
        "402", "2026-11-03T01:00:00Z", "Chicago Blackhawks", "Colorado Avalanche"
    ),
    "basketball_nba": _game(
        "403", "2026-11-03T01:30:00Z", "San Antonio Spurs", "Utah Jazz"
    ),
}
# Filed under Nov 3: outside the requested window and must stay out.
TUESDAY_GAMES = {
    "basketball_nba": _game(
        "404", "2026-11-03T23:00:00Z", "Boston Celtics", "New York Knicks"
    ),
}


@pytest.fixture(autouse=True)
def _clean_scoreboard_cache():
    secondary._SCOREBOARD_CACHE.clear()
    yield
    secondary._SCOREBOARD_CACHE.clear()


_SPORT_KEYS = {
    (sport, league): key
    for key, (sport, league, _title) in secondary.ESPN_SPORT_MAP.items()
}


def _fake_espn(seen: list[str]):
    def fake_http_json(url, params=None):
        partition = str((params or {}).get("dates") or "")
        seen.append(partition)
        parts = url.rstrip("/").split("/")
        sport_key = _SPORT_KEYS.get((parts[-3], parts[-2]))
        events = []
        if partition == "20261102":
            game = MONDAY_GAMES.get(sport_key)
            events = [game] if game else []
        elif partition == "20261103":
            game = TUESDAY_GAMES.get(sport_key)
            events = [game] if game else []
        return secondary.SecondaryResult(True, {"events": events}, 200)

    return fake_http_json


# ------------------------------------------------------------- date partitions


def test_cross_midnight_window_includes_the_previous_scoreboard_partition():
    assert secondary._date_keys(WINDOW) == ["20261102", "20261103"]


def test_daytime_window_keeps_its_existing_partition_set():
    params = {
        "commenceTimeFrom": "2026-10-04T13:22:56Z",
        "commenceTimeTo": "2026-10-06T01:22:56Z",
    }
    assert secondary._date_keys(params) == ["20261004", "20261005", "20261006"]


def test_date_only_request_is_not_widened():
    assert secondary._date_keys(
        {"commenceTimeFrom": "2026-10-04", "commenceTimeTo": "2026-10-04"}
    ) == ["20261004"]


# --------------------------------------------------- provider request coverage


@pytest.mark.parametrize("sport_key,event_id", [
    ("americanfootball_nfl", "espn-401"),
    ("icehockey_nhl", "espn-402"),
    ("basketball_nba", "espn-403"),
])
def test_monday_evening_games_are_returned_for_a_post_midnight_window(
    monkeypatch, sport_key, event_id
):
    seen: list[str] = []
    monkeypatch.setattr(secondary, "_http_json", _fake_espn(seen))
    result = secondary.secondary_for_request(
        f"/odds-api/v4/sports/{sport_key}/events", dict(WINDOW), {}
    )
    assert result.ok, result.code
    assert "20261102" in seen
    assert [row["id"] for row in result.data] == [event_id]


# ------------------------------------------------------------- discovery pass


def test_full_slate_discovers_the_nov_2_central_evening_games(monkeypatch):
    monkeypatch.setattr(secondary, "_http_json", _fake_espn([]))
    fetch = resilience._schedule_first_fetch(
        lambda *_args, **_kwargs: [], started=RUN_START, horizon_hours=36
    )
    inventory = discovery.discover_winner_slate(
        requested_slate_date=SLATE_DATE,
        requested_timezone=CHICAGO,
        fetch_sport_events=fetch,
        supported_sports=("NFL", "NBA", "NHL"),
        now=RUN_START,
    )
    assert sorted(event.official_event_id for event in inventory.events) == [
        "espn-401",
        "espn-402",
        "espn-403",
    ]
    assert sorted(inventory.sports_with_events) == ["NBA", "NFL", "NHL"]
    assert all(
        row["request_status"] == discovery.EVENTS_RETURNED
        for row in inventory.acquisition_audit
    )
    assert inventory.as_dict()["can_execute"] is False
