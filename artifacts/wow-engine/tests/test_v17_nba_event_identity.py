from __future__ import annotations

import pytest

from v17 import nba_event_identity as identity


def _fetch(_sport, _year):
    return [
        {
            "game_id": "401950001",
            "game_date": "2026-10-07",
            "home_id": "13",
            "away_id": "24",
        }
    ]


def test_resolves_provider_team_aliases_through_schedule_row():
    out = identity.resolve_nba_current_event_identity(
        event_start_time="2026-10-08T00:30:00Z",
        home_team_alias="espn-13",
        away_team_alias="espn-24",
        fetcher=_fetch,
    )
    assert out["event_id"] == "espn-401950001"
    assert out["identity_provider"] == "SPORTSDATAVERSE_ESPN"
    assert out["prediction_authority"] is False
    assert out["can_execute"] is False


def test_discovery_event_id_is_not_needed_to_assign_canonical_identity():
    out = identity.resolve_nba_current_event_identity(
        event_start_time="2026-10-08T00:30:00Z",
        home_team_alias="13",
        away_team_alias="24",
        fetcher=_fetch,
    )
    assert out["event_id"] == "espn-401950001"


def test_team_mismatch_fails_closed():
    with pytest.raises(identity.NBAEventIdentityError) as exc:
        identity.resolve_nba_current_event_identity(
            event_start_time="2026-10-08T00:30:00Z",
            home_team_alias="espn-1",
            away_team_alias="espn-2",
            fetcher=_fetch,
        )
    assert exc.value.code == "NBA_CANONICAL_EVENT_NOT_FOUND"


def test_multiple_schedule_ids_fail_ambiguous():
    def duplicate(_sport, _year):
        return [
            {"game_id": "1", "game_date": "2026-10-07", "home_id": "13", "away_id": "24"},
            {"game_id": "2", "game_date": "2026-10-08", "home_id": "13", "away_id": "24"},
        ]

    with pytest.raises(identity.NBAEventIdentityError) as exc:
        identity.resolve_nba_current_event_identity(
            event_start_time="2026-10-08T00:30:00Z",
            home_team_alias="espn-13",
            away_team_alias="espn-24",
            fetcher=duplicate,
        )
    assert exc.value.code == "NBA_CANONICAL_EVENT_AMBIGUOUS"



def test_nba_schedule_asset_uses_season_ending_year():
    from datetime import datetime, timezone

    assert identity.schedule_season_year(
        datetime(2026, 10, 7, tzinfo=timezone.utc)
    ) == 2027
    assert identity.schedule_season_year(
        datetime(2026, 6, 13, tzinfo=timezone.utc)
    ) == 2026


def test_october_2026_identity_fetches_2027_schedule_asset():
    seen = {}

    def fetch(sport, year):
        seen["sport"] = sport
        seen["year"] = year
        return [{
            "game_id": "401950001",
            "game_date": "2026-10-07",
            "home_id": "13",
            "away_id": "24",
        }]

    out = identity.resolve_nba_current_event_identity(
        event_start_time="2026-10-08T00:30:00Z",
        home_team_alias="espn-13",
        away_team_alias="espn-24",
        fetcher=fetch,
    )
    assert out["event_id"] == "espn-401950001"
    assert seen == {"sport": "NBA", "year": 2027}


# Reproduce the full-name contract of the persisted Dec 3 daily requests.
_NAME_ROW = {
    "game_id": "401910086", "game_date": "2026-12-03",
    "home_id": "14", "away_id": "27",
    "home_display_name": "Miami Heat", "away_display_name": "Washington Wizards",
}


def _resolve_named(home="Miami Heat", away="Washington Wizards", rows=None):
    return identity.resolve_nba_current_event_identity(
        event_start_time="2026-12-04T00:30:00Z",
        home_team_alias=home, away_team_alias=away,
        fetcher=lambda *_: [_NAME_ROW] if rows is None else rows,
    )


def test_daily_full_name_request_resolves_source_ids():
    out = _resolve_named()
    assert out["event_id"] == "espn-401910086"
    assert out["home_team_id"] == "espn-14"
    assert out["away_team_id"] == "espn-27"
    assert out["prediction_authority"] is False
    assert out["can_execute"] is False


def test_daily_numeric_request_preserves_existing_behavior():
    assert _resolve_named("espn-14", "27")["event_id"] == "espn-401910086"


def test_daily_mixed_id_and_full_name_request():
    assert _resolve_named("espn-14", "Washington Wizards")["away_team_id"] == "espn-27"


@pytest.mark.parametrize("home,away", [
    ("Heat", "Washington Wizards"),
    ("Washington Wizards", "Miami Heat"),
    ("Miami Heat", "Boston Celtics"),
])
def test_daily_wrong_identity_fails_closed(home, away):
    with pytest.raises(identity.NBAEventIdentityError):
        _resolve_named(home, away)


def test_daily_name_match_ambiguous_event_fails_closed():
    with pytest.raises(identity.NBAEventIdentityError, match="NBA_CANONICAL_EVENT_AMBIGUOUS"):
        _resolve_named(rows=[_NAME_ROW, {**_NAME_ROW, "game_id": "999"}])


def test_daily_name_match_conflicting_team_id_same_event_fails_closed():
    with pytest.raises(identity.NBAEventIdentityError, match="NBA_CANONICAL_EVENT_AMBIGUOUS"):
        _resolve_named(rows=[_NAME_ROW, {**_NAME_ROW, "home_id": "99"}])


def test_daily_missing_display_name_does_not_guess():
    with pytest.raises(identity.NBAEventIdentityError):
        _resolve_named(rows=[{**_NAME_ROW, "home_display_name": ""}])
