"""Synthetic, offline-only permits for the NBA request entitlement boundary."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from v17 import nba_official_source_rights as rights

NOW = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
SCHEDULE = "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json"
BOX = "https://cdn.nba.com/static/json/liveData/boxscore/boxscore_0022600311.json"
LOG = "https://stats.nba.com/stats/playergamelog?PlayerID=203999&Season=2026-27&SeasonType=Regular+Season&LeagueID=00"
SCOPES = {
    "PREGAME_SCHEDULE": SCHEDULE,
    "PREGAME_BOXSCORE": BOX,
    "PREGAME_GAMELOG": LOG,
    "FINAL_BOXSCORE": BOX,
}


def permit(purpose, url):
    return rights.NBAOfficialSourcePermit(
        purpose=purpose,
        receipt_id="TEST-SYNTHETIC:/receipt.1",
        exact_urls=(url,),
        valid_from=NOW - timedelta(minutes=1),
        valid_until=NOW + timedelta(minutes=1),
        revoked=False,
        automated_fetch=True,
        retention=True,
        derived_modeling=True,
    )


@pytest.fixture(autouse=True)
def clock_fixture(monkeypatch):
    monkeypatch.setattr(rights, "_utc_now", lambda: NOW)


def install(monkeypatch, *permits):
    monkeypatch.setattr(rights, "_REVIEWED_PERMITS", tuple(permits))


def test_builtin_collection_is_empty_and_environment_cannot_authorize(monkeypatch):
    assert rights._REVIEWED_PERMITS == ()
    monkeypatch.setenv("WOW_NBA_SCOREBOARD_CAPTURE_AUTHORIZED", "true")
    monkeypatch.setenv("WOW_NBA_OFFICIAL_SOURCE_RIGHTS", "true")
    assert not rights.nba_official_source_ready(*SCOPES)
    assert not rights.nba_official_source_ready()
    assert all(not rights.nba_official_source_url_allowed(p, u) for p, u in SCOPES.items())


@pytest.mark.parametrize("purpose,url", SCOPES.items())
def test_reviewed_fixture_allows_only_its_exact_purpose_and_url(monkeypatch, purpose, url):
    install(monkeypatch, permit(purpose, url))
    assert rights.nba_official_source_ready(purpose)
    assert rights.nba_official_source_url_allowed(purpose, url)
    assert not rights.nba_official_source_url_allowed(purpose, url.replace("0022600311", "0022600312")
                                                      if url == BOX else url + "&ignored=1")
    assert not rights.nba_official_source_ready("NOT_A_PURPOSE")
    assert not rights.nba_official_source_ready([])
    assert not rights.nba_official_source_url_allowed("UNKNOWN", url)
    for other_purpose in set(SCOPES) - {purpose}:
        assert not rights.nba_official_source_url_allowed(other_purpose, url)
        assert not rights.nba_official_source_ready(purpose, other_purpose)


def test_ready_requires_each_purpose_and_boxscore_scopes_are_independent(monkeypatch):
    pregame = ("PREGAME_SCHEDULE", "PREGAME_BOXSCORE", "PREGAME_GAMELOG")
    install(monkeypatch, *(permit(p, SCOPES[p]) for p in pregame))
    assert rights.nba_official_source_ready(*pregame)
    assert not rights.nba_official_source_ready(*SCOPES)
    assert not rights.nba_official_source_url_allowed("FINAL_BOXSCORE", BOX)
    install(monkeypatch, permit("FINAL_BOXSCORE", BOX))
    assert rights.nba_official_source_url_allowed("FINAL_BOXSCORE", BOX)
    assert not rights.nba_official_source_url_allowed("PREGAME_BOXSCORE", BOX)


@pytest.mark.parametrize(
    "override",
    [
        {"receipt_id": ""}, {"receipt_id": " \\t"}, {"receipt_id": "x\nY"}, {"receipt_id": True},
        {"revoked": True}, {"revoked": 0}, {"revoked": None},
        {"automated_fetch": False}, {"automated_fetch": 1}, {"retention": False},
        {"retention": "true"}, {"derived_modeling": False},
        {"valid_from": NOW + timedelta(seconds=1)}, {"valid_until": NOW},
        {"valid_until": NOW - timedelta(seconds=1)},
        {"valid_until": NOW + timedelta(minutes=1), "valid_from": NOW + timedelta(minutes=2)},
        {"valid_from": NOW.replace(tzinfo=None)}, {"valid_until": NOW.replace(tzinfo=None)},
        {"valid_from": "2026-12-03T00:00:00Z"}, {"exact_urls": ()},
        {"exact_urls": [BOX]}, {"exact_urls": (BOX, BOX)}, {"exact_urls": (BOX, LOG)},
        {"purpose": "NOT_A_PURPOSE"},
    ],
)
def test_incomplete_invalid_or_revoked_fixture_never_grants(monkeypatch, override):
    install(monkeypatch, replace(permit("PREGAME_BOXSCORE", BOX), **override))
    assert not rights.nba_official_source_ready("PREGAME_BOXSCORE")
    assert not rights.nba_official_source_url_allowed("PREGAME_BOXSCORE", BOX)


def test_window_opens_at_start_and_expires_at_end(monkeypatch):
    fixture = replace(permit("PREGAME_BOXSCORE", BOX), valid_from=NOW)
    install(monkeypatch, fixture)
    assert rights.nba_official_source_url_allowed("PREGAME_BOXSCORE", BOX)
    monkeypatch.setattr(rights, "_utc_now", lambda: fixture.valid_until)
    assert not rights.nba_official_source_url_allowed("PREGAME_BOXSCORE", BOX)


def test_invalid_clock_and_untyped_collection_are_denied(monkeypatch):
    fixture = permit("PREGAME_BOXSCORE", BOX)
    monkeypatch.setattr(rights, "_REVIEWED_PERMITS", [fixture])
    assert not rights.nba_official_source_ready("PREGAME_BOXSCORE")
    install(monkeypatch, {"purpose": "PREGAME_BOXSCORE"}, fixture)
    monkeypatch.setattr(rights, "_utc_now", lambda: NOW.replace(tzinfo=None))
    assert not rights.nba_official_source_ready("PREGAME_BOXSCORE")
    assert not rights.nba_official_source_url_allowed("PREGAME_BOXSCORE", BOX)


@pytest.mark.parametrize("purpose,url", [
    ("PREGAME_SCHEDULE", SCHEDULE.replace("https://", "http://")),
    ("PREGAME_SCHEDULE", SCHEDULE.replace("cdn.nba.com", "cdn.nba.com.evil.test")),
    ("PREGAME_SCHEDULE", SCHEDULE.replace("cdn.nba.com", "evil@cdn.nba.com")),
    ("PREGAME_SCHEDULE", SCHEDULE.replace("cdn.nba.com", "user:pass@cdn.nba.com")),
    ("PREGAME_SCHEDULE", SCHEDULE.replace("cdn.nba.com", "cdn.nba.com:443")),
    ("PREGAME_SCHEDULE", SCHEDULE.replace("cdn.nba.com", "cdn.nba.com:8443")),
    ("PREGAME_SCHEDULE", SCHEDULE + "#"),
    ("PREGAME_SCHEDULE", SCHEDULE + "?"),
    ("PREGAME_SCHEDULE", SCHEDULE + "?ignored=1"),
    ("PREGAME_SCHEDULE", " " + SCHEDULE),
    ("PREGAME_SCHEDULE", SCHEDULE.replace("staticData", "static\tData")),
    ("PREGAME_SCHEDULE", SCHEDULE.replace("staticData", "staticData/../staticData")),
    ("PREGAME_SCHEDULE", SCHEDULE.replace("staticData", "%73taticData")),
    ("PREGAME_SCHEDULE", LOG),
    ("PREGAME_BOXSCORE", BOX.replace("0022600311", "*")),
    ("PREGAME_BOXSCORE", BOX.replace("0022600311", "22600311")),
    ("FINAL_BOXSCORE", BOX + "?season=2026"),
    ("FINAL_BOXSCORE", BOX.replace("cdn.nba.com", "stats.nba.com")),
    ("PREGAME_GAMELOG", LOG + "&PlayerID=203998"),
    ("PREGAME_GAMELOG", LOG + "&Other=Any"),
    ("PREGAME_GAMELOG", LOG.replace("PlayerID=203999", "PlayerID=")),
    ("PREGAME_GAMELOG", LOG.replace("PlayerID=203999", "PlayerID=203999%ZZ")),
    ("PREGAME_GAMELOG", LOG.replace("PlayerID=203999", "PlayerID=%FF")),
    ("PREGAME_GAMELOG", LOG.replace("Season=2026-27", "Season=2026-30")),
    ("PREGAME_GAMELOG", LOG.replace("Regular+Season", "Playoffs")),
    ("PREGAME_GAMELOG", LOG.replace("LeagueID=00", "LeagueID=10")),
    ("PREGAME_GAMELOG", LOG.replace("LeagueID=00", "LeagueID")),
    ("PREGAME_GAMELOG", LOG + "&"),
    ("PREGAME_GAMELOG", LOG.replace("stats.nba.com", "cdn.nba.com")),
    ("PREGAME_GAMELOG", "https://stats.nba.com/stats/playergamelog"),
    ("PREGAME_GAMELOG", "https://[bad]"),
])
def test_malformed_or_off_scope_url_cannot_be_granted_even_by_a_matching_fixture(monkeypatch, purpose, url):
    install(monkeypatch, permit(purpose, url))
    assert not rights.nba_official_source_ready(purpose)
    assert not rights.nba_official_source_url_allowed(purpose, url)


def test_shape_valid_gamelog_variants_do_not_inherit_an_exact_permit(monkeypatch):
    install(monkeypatch, permit("PREGAME_GAMELOG", LOG))
    same_query_in_different_order = LOG.replace(
        "PlayerID=203999&Season=2026-27", "Season=2026-27&PlayerID=203999",
    )
    for url in (
        same_query_in_different_order,
        LOG.replace("PlayerID=203999", "PlayerID=203998"),
        LOG.replace("Season=2026-27", "Season=2025-26"),
        None,
    ):
        assert not rights.nba_official_source_url_allowed("PREGAME_GAMELOG", url)


def test_single_reviewed_scope_can_bind_multiple_exact_requests(monkeypatch):
    other_box = BOX.replace("0022600311", "0022600312")
    third_box = BOX.replace("0022600311", "0022600313")
    install(monkeypatch, replace(permit("FINAL_BOXSCORE", BOX), exact_urls=(BOX, other_box)))
    assert rights.nba_official_source_url_allowed("FINAL_BOXSCORE", BOX)
    assert rights.nba_official_source_url_allowed("FINAL_BOXSCORE", other_box)
    assert not rights.nba_official_source_url_allowed("FINAL_BOXSCORE", third_box)
    assert not rights.nba_official_source_url_allowed("PREGAME_BOXSCORE", other_box)
