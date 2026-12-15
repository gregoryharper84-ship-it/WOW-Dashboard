"""football-data.org overlay for the soccer forward lane (#2178, owner-approved 2026-12-07).

The overlay only fills a verified UTC kickoff and a full-time score that
OpenFootball has not recorded, for one-to-one paired matches. Without the
token, or on any source defect, every existing hold is unchanged.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from v17 import forward_evidence as fe
from v17 import soccer_football_data_overlay as fd
from v17.forward_evidence_adapters import SoccerOpenFootballAdapter
from test_v17_forward_evidence_lifecycle import FakeDB, soccer_candidate

NOW = datetime(2026, 11, 25, 12, 10, tzinfo=timezone.utc)
TEAMS = ["Alpha FC", "Beta FC", "Gamma FC", "Delta FC"]


def openfootball_season():
    """12 scored matchdays, then matchday 13 (played, unscored) and 14 (upcoming, untimed)."""
    matches = []
    day = datetime(2026, 8, 15, tzinfo=timezone.utc)
    for week in range(12):
        for i in range(0, 4, 2):
            home, away = TEAMS[(i + week) % 4], TEAMS[(i + 1 + week) % 4]
            matches.append({"round": f"Matchday {week + 1}", "date": (day + timedelta(days=7 * week)).date().isoformat(),
                            "time": "15:00", "team1": home, "team2": away,
                            "score": {"ft": [week % 3, (week + i) % 2]}})
    # Matchday 13 was played on 11-21 but OpenFootball has no result yet.
    matches.append({"round": "Matchday 13", "date": "2026-11-21", "time": "15:00", "team1": "Alpha FC", "team2": "Gamma FC"})
    matches.append({"round": "Matchday 13", "date": "2026-11-21", "time": "15:00", "team1": "Beta FC", "team2": "Delta FC"})
    # Matchday 14: untimed placeholder date; the real kickoff is 11-28 20:00Z.
    matches.append({"round": "Matchday 14", "date": "2026-11-30", "team1": "Gamma FC", "team2": "Beta FC"})
    return matches


def fd_match(day, home, away, utc, status="SCHEDULED", score=None, match_id=1):
    return {"id": match_id, "matchday": day, "utcDate": utc, "status": status,
            "homeTeam": {"name": home, "shortName": home.replace(" FC", "")},
            "awayTeam": {"name": away, "shortName": away.replace(" FC", "")},
            "score": {"fullTime": {"home": score[0] if score else None, "away": score[1] if score else None}}}


def fd_season(final_md14=None):
    rows = [
        fd_match(13, "Alpha FC", "Gamma FC", "2026-11-21T15:00:00Z", "FINISHED", (2, 1), 131),
        fd_match(13, "Beta FC", "Delta FC", "2026-11-21T15:00:00Z", "FINISHED", (0, 0), 132),
        fd_match(14, "Gamma FC", "Beta FC", "2026-11-28T20:00:00Z", *(("FINISHED", final_md14) if final_md14 else ()),
                 match_id=141),
    ]
    return rows


def loader(fd_rows):
    def load(league, year, openfootball):
        assert (league, year) == ("EPL", 2026)
        return fd.build_overlay(openfootball, fd_rows), "FOOTBALL_DATA_OVERLAY_LOADED"
    return load


def adapter(overlay_loader=None):
    return SoccerOpenFootballAdapter("EPL", fetch_season=lambda code, s: openfootball_season() if s == "2026-27" else [],
                                     overlay_loader=overlay_loader)


def db():
    fake = FakeDB(lambda: NOW)
    fake.tables["wow_d1_candidate_artifacts"] = [soccer_candidate()]
    return fake


# --- pairing --------------------------------------------------------------

def test_club_names_normalize_accents_case_and_ampersand():
    assert fd.normalize_club("Club Atlético de Madrid") == fd.normalize_club("club atletico de madrid")
    assert fd.normalize_club("Brighton & Hove Albion FC") == "brighton and hove albion fc"
    assert fd.normalize_club("1. FC Köln") == "1 fc koln"


def test_pairs_one_to_one_on_matchday_and_both_clubs():
    overlay = fd.build_overlay(openfootball_season(), fd_season())
    assert set(overlay) == {("2026-11-21", "Alpha FC", "Gamma FC"), ("2026-11-21", "Beta FC", "Delta FC"),
                            ("2026-11-30", "Gamma FC", "Beta FC")}
    assert overlay[("2026-11-21", "Alpha FC", "Gamma FC")]["score"] == (2, 1)
    upcoming = overlay[("2026-11-30", "Gamma FC", "Beta FC")]
    assert upcoming["score"] is None and upcoming["kickoff_utc"] == datetime(2026, 11, 28, 20, tzinfo=timezone.utc)


def test_short_name_fallback_and_unpaired_or_ambiguous_matches_are_dropped():
    of = openfootball_season()
    short_only = fd_match(13, "x", "y", "2026-11-21T15:00:00Z", "FINISHED", (1, 0))
    short_only["homeTeam"] = {"name": "Alpha Football Club", "shortName": "Alpha FC"}
    short_only["awayTeam"] = {"name": "Gamma", "shortName": "Gamma FC"}
    assert fd.build_overlay(of, [short_only])[("2026-11-21", "Alpha FC", "Gamma FC")]["score"] == (1, 0)
    # Wrong matchday, reversed sides, unknown club and a duplicate pairing never pair.
    rows = [fd_match(12, "Alpha FC", "Gamma FC", "2026-11-21T15:00:00Z", "FINISHED", (1, 0)),
            fd_match(13, "Gamma FC", "Alpha FC", "2026-11-21T15:00:00Z", "FINISHED", (1, 0)),
            fd_match(13, "Omega FC", "Delta FC", "2026-11-21T15:00:00Z", "FINISHED", (1, 0)),
            fd_match(14, "Gamma FC", "Beta FC", "2026-11-28T20:00:00Z"),
            fd_match(14, "Gamma FC", "Beta FC", "2026-11-29T20:00:00Z")]
    assert fd.build_overlay(of, rows) == {}


def test_clubs_that_normalize_alike_are_not_mapped():
    of = openfootball_season() + [{"round": "Matchday 15", "date": "2026-12-05", "time": "15:00",
                                   "team1": "Alpha-FC", "team2": "Beta FC"}]
    assert fd.normalize_club("Alpha-FC") == fd.normalize_club("Alpha FC")
    rows = [fd_match(15, "Alpha FC", "Beta FC", "2026-12-05T15:00:00Z"),
            fd_match(13, "Alpha FC", "Gamma FC", "2026-11-21T15:00:00Z", "FINISHED", (2, 1))]
    # Either OpenFootball club could be meant, so neither Alpha fixture pairs.
    overlay = fd.build_overlay(of, rows)
    assert ("2026-12-05", "Alpha-FC", "Beta FC") not in overlay
    assert ("2026-11-21", "Alpha FC", "Gamma FC") not in overlay


@pytest.mark.parametrize("bad", [
    {"status": "IN_PLAY"},
    {"score": {"fullTime": {"home": 1.0, "away": 0}}},
    {"score": {"fullTime": {"home": -1, "away": 0}}},
    {"score": None},
])
def test_only_finished_integer_full_time_is_a_score(bad):
    row = {**fd_match(13, "Alpha FC", "Gamma FC", "2026-11-21T15:00:00Z", "FINISHED", (2, 1)), **bad}
    entry = fd.build_overlay(openfootball_season(), [row])[("2026-11-21", "Alpha FC", "Gamma FC")]
    assert entry["score"] is None


def test_naive_or_unparseable_kickoff_never_pairs():
    for utc in ("2026-11-28T20:00:00", "tomorrow"):
        assert fd.build_overlay(openfootball_season(), [fd_match(14, "Gamma FC", "Beta FC", utc)]) == {}


# --- fetch ------------------------------------------------------------------

def test_fetch_uses_the_pinned_v4_url_and_token_header_only():
    seen = []

    def http(url, token):
        seen.append((url, token))
        return 200, json.dumps({"matches": [{"id": 1}, "junk"]}).encode()

    assert fd.fetch_matches("LALIGA", 2026, token="tok", http=http) == [{"id": 1}]
    assert seen == [("https://api.football-data.org/v4/competitions/PD/matches?season=2026", "tok")]


@pytest.mark.parametrize("status,body,code", [
    (429, b"", "FOOTBALL_DATA_HTTP_429"),
    (403, b"", "FOOTBALL_DATA_HTTP_403"),
    (200, b"not json", "FOOTBALL_DATA_BODY_INVALID"),
    (200, b'{"matches": {}}', "FOOTBALL_DATA_SCHEMA_INVALID"),
    (200, b"x" * (fd.MAX_BYTES + 1), "FOOTBALL_DATA_BODY_TOO_LARGE"),
])
def test_fetch_failures_are_typed(status, body, code):
    with pytest.raises(fd.OverlayUnavailable) as err:
        fd.fetch_matches("EPL", 2026, token="tok", http=lambda url, token: (status, body))
    assert err.value.code == code


def test_fetch_refuses_missing_token_unknown_league_other_hosts_and_redirects():
    with pytest.raises(fd.OverlayUnavailable) as err:
        fd.fetch_matches("EPL", 2026, token="", http=lambda *a: pytest.fail("no call without a token"))
    assert err.value.code == "FOOTBALL_DATA_TOKEN_MISSING"
    with pytest.raises(fd.OverlayUnavailable):
        fd.fetch_matches("MLS", 2026, token="tok", http=lambda *a: pytest.fail("unmapped"))
    for url in ("http://api.football-data.org/v4/x", "https://evil.example/v4/x",
                "https://api.football-data.org:8443/v4/x", "https://u:p@api.football-data.org/v4/x"):
        with pytest.raises(fd.OverlayUnavailable) as err:
            fd._http_get(url, "tok")
        assert err.value.code == "FOOTBALL_DATA_HOST_NOT_PINNED"
    assert fd._RefuseRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.example/") is None


def test_load_overlay_never_raises_and_needs_the_token():
    called = []
    overlay, status = fd.load_overlay("EPL", 2026, [], environ={}, fetch=lambda *a, **k: called.append(1))
    assert (overlay, status, called) == ({}, "FOOTBALL_DATA_TOKEN_MISSING", [])

    def down(*_a, **_k):
        raise fd.OverlayUnavailable("FOOTBALL_DATA_HTTP_503")

    assert fd.load_overlay("EPL", 2026, [], environ={fd.TOKEN_ENV: "t"}, fetch=down) == ({}, "FOOTBALL_DATA_HTTP_503")

    def boom(*_a, **_k):
        raise RuntimeError("x")

    assert fd.load_overlay("EPL", 2026, [], environ={fd.TOKEN_ENV: "t"}, fetch=boom)[1] == "FOOTBALL_DATA_RUNTIMEERROR"


# --- forward lane -------------------------------------------------------------

def test_without_the_token_the_existing_holds_are_unchanged():
    no_token = adapter(lambda league, year, of: fd.load_overlay(league, year, of, environ={}))
    receipt = fe.run_forward_evidence(db(), no_token, now=NOW)
    assert receipt["captured"] == 0, receipt
    assert receipt["blocked_by_code"] == {"SOCCER_KICKOFF_TIME_UNVERIFIED": 1}
    assert no_token.overlay_status["2026-27"] == "FOOTBALL_DATA_TOKEN_MISSING"


def test_stale_results_hold_without_the_overlay_and_clear_with_it():
    # Give matchday 14 a listed time so only result staleness decides.
    def season(code, s):
        rows = openfootball_season()
        rows[-1] = {**rows[-1], "date": "2026-11-28", "time": "20:00"}
        return rows if s == "2026-27" else []

    plain = SoccerOpenFootballAdapter("EPL", fetch_season=season, overlay_loader=lambda *a: ({}, "FOOTBALL_DATA_TOKEN_MISSING"))
    assert fe.run_forward_evidence(db(), plain, now=NOW)["blocked_by_code"] == {"SOCCER_SOURCE_RESULTS_STALE": 1}

    def overlay_loader(league, year, of):
        return fd.build_overlay(of, fd_season()), "FOOTBALL_DATA_OVERLAY_LOADED"

    paired = SoccerOpenFootballAdapter("EPL", fetch_season=season, overlay_loader=overlay_loader)
    receipt = fe.run_forward_evidence(db(), paired, now=NOW)
    assert receipt["captured"] == 1 and receipt["blocked_by_code"] == {}, receipt


def test_overlay_captures_untimed_fixture_pregame_and_settles_from_football_data():
    store = db()
    receipt = fe.run_forward_evidence(store, adapter(loader(fd_season())), now=NOW)
    assert receipt["captured"] == 1 and receipt["blocked_by_code"] == {}, receipt
    row = store.tables[fe.CAPTURE_TABLE][0]
    assert (row["home_participant"], row["away_participant"]) == ("Gamma FC", "Beta FC")
    # Verified 20:00Z kickoff minus the two-hour safety margin, not the placeholder date.
    assert row["event_start_time_utc"] == "2026-11-28T18:00:00+00:00"
    assert row["identity_provider"] == SoccerOpenFootballAdapter.source
    assert abs(sum(row["probabilities"].values()) - 1) < 1e-9

    later = datetime(2026, 11, 29, 12, 10, tzinfo=timezone.utc)
    store.clock = lambda: later
    settled = fe.run_forward_evidence(store, adapter(loader(fd_season(final_md14=(0, 2)))), now=later)
    assert settled["settled"] == 1, settled
    settlement = store.tables[fe.SETTLEMENT_TABLE][0]
    assert settlement["outcome"] == "AWAY" and settlement["settlement_source"] == fd.SOURCE


def test_history_uses_paired_results_so_form_features_change():
    paired = adapter(loader(fd_season()))
    ctx = paired.load_context(None, NOW)
    assert ctx["unrecorded"] == set()
    alpha = ctx["histories"]["Alpha FC"]
    assert alpha[-1]["points"] == 3 and alpha[-1]["goal_diff"] == 1  # 2-1 win from football-data.org
    plain = adapter(lambda *a: ({}, "FOOTBALL_DATA_TOKEN_MISSING")).load_context(None, NOW)
    assert plain["unrecorded"] == set(TEAMS)


def test_postponed_paired_match_is_not_a_missing_result():
    rows = fd_season()
    rows[0] = {**rows[0], "status": "POSTPONED", "score": {"fullTime": {"home": None, "away": None}}}
    ctx = adapter(loader(rows)).load_context(None, NOW)
    assert ctx["unrecorded"] == set()
    plain = adapter(lambda *a: ({}, "FOOTBALL_DATA_TOKEN_MISSING")).load_context(None, NOW)
    # The postponed match adds nothing; Alpha keeps its 12 recorded games.
    assert len(ctx["histories"]["Alpha FC"]) == len(plain["histories"]["Alpha FC"]) == 12
