"""Observe-only PropLine NBA lineup probe (#1950): structure, secrecy, isolation."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from types import SimpleNamespace
from urllib.error import URLError

from v17.nba_propline_lineup_probe import CAN_EXECUTE, LOG_PREFIX, observe_nba_propline_lineups
from v17.nba_server_hydration import assemble_hydration

NOW = datetime(2026, 12, 7, 23, 30, tzinfo=timezone.utc)
TIP = NOW + timedelta(minutes=30)
KEY = "test-secret-key-123"
# ESPN ids: IND = 11 (home), MIA = 14 (away)
PACKAGE = {"status": "PASS", "sport": "NBA", "official_event_id": "espn-401937103",
           "home_team_id": "espn-11", "away_team_id": "espn-14",
           "event_start_time_utc": TIP.isoformat(), "features": {"x": 1}, "feature_audit": {}}


def _team(abbr, home, status, n=5, prefix="P"):
    return {"team_abbr": abbr, "team": abbr, "home": home, "status": status, "updated_at": NOW.isoformat(),
            "players": [{"player_name": f"{prefix} Name {i}", "player_id": f"{prefix}{i}", "position": "G",
                         "role": "starter", "status": status, "since": NOW.isoformat()} for i in range(n)]}


def _payload(*games):
    return json.dumps({"sport": "basketball_nba", "count": len(games), "games": list(games)}).encode()


def _game(home_abbr="IND", away_abbr="MIA", home_status="confirmed", away_status="expected"):
    return {"event_id": 129643, "game_date": "2026-12-07", "source_game_id": "0022600999",
            "teams": [_team(home_abbr, True, home_status, prefix="H"), _team(away_abbr, False, away_status, prefix="A")]}


def _run(body=None, status=200, headers=None, env=None, fetch=None):
    calls, lines = [], []

    def default_fetch(url, timeout):
        calls.append(url)
        return status, headers or {"X-Daily-Remaining": "998", "Date": "x"}, body

    out = observe_nba_propline_lineups(PACKAGE, fetch=fetch or default_fetch,
                                       environ={"PROPLINE_API_KEY": KEY} if env is None else env,
                                       clock=lambda: NOW, log=lines.append)
    return out, calls, lines


def _assert_no_secret_or_names(out, lines):
    text = json.dumps(out, default=str) + "".join(lines)
    assert KEY not in text
    assert "Name 0" not in text
    assert len(lines) == 1 and lines[0].startswith(LOG_PREFIX)


def test_key_missing_makes_no_call():
    out, calls, lines = _run(body=_payload(_game()), env={})
    assert out["status"] == "KEY_MISSING" and calls == []
    assert CAN_EXECUTE is False and out["can_execute"] is False and out["observe_only"] is True
    assert len(lines) == 1


def test_matched_game_reports_structure_only():
    out, calls, lines = _run(body=_payload(_game(), _game("LAL", "BOS")))
    assert len(calls) == 1 and calls[0].endswith(f"apiKey={KEY}")
    assert out["status"] == "MATCHED" and out["games"] == 2 and out["http_status"] == 200
    assert out["minutes_before_tip"] == 30.0
    assert out["rate"] == {"x-daily-remaining": "998"}
    assert out["sha256"] == sha256(_payload(_game(), _game("LAL", "BOS"))).hexdigest()
    teams = {t["team_abbr"]: t for t in out["game"]["teams"]}
    assert teams["IND"]["status"] == "confirmed" and teams["IND"]["players"] == 5
    assert teams["MIA"]["status"] == "expected" and teams["MIA"]["player_roles"] == {"starter": 5}
    assert "player_name" in teams["IND"]["player_keys"]
    _assert_no_secret_or_names(out, lines)


def test_nba_tricode_aliases_match_espn_ids():
    pkg = {**PACKAGE, "home_team_id": "espn-3", "away_team_id": "espn-9"}  # NO (home) vs GS (away)
    out = observe_nba_propline_lineups(pkg, fetch=lambda u, t: (200, {}, _payload(_game("NOP", "GSW"))),
                                       environ={"PROPLINE_API_KEY": KEY}, clock=lambda: NOW, log=lambda _l: None)
    assert out["status"] == "MATCHED"


def test_home_away_must_match_and_unknown_game_is_not_listed():
    out, _, _ = _run(body=_payload(_game("MIA", "IND")))  # sides swapped
    assert out["status"] == "GAME_NOT_LISTED" and "game" not in out


def test_duplicate_game_is_not_unique():
    out, _, _ = _run(body=_payload(_game(), _game()))
    assert out["status"] == "GAME_NOT_UNIQUE"


def test_http_error_reports_typed_error_without_key():
    body = json.dumps({"detail": {"error": "invalid_api_key"}}).encode()
    out, _, lines = _run(body=body, status=401)
    assert out["status"] == "HTTP_401" and out["error"] == "invalid_api_key"
    _assert_no_secret_or_names(out, lines)


def test_transport_error_never_raises():
    def boom(url, timeout):
        raise URLError(f"down for {url}")

    out, _, lines = _run(fetch=boom)
    assert out["status"] == "PROBE_ERROR_URLError"
    assert KEY not in "".join(lines)


def test_malformed_body_never_raises():
    out, _, _ = _run(body=b"{not json")
    assert out["status"].startswith("PROBE_ERROR_")
    out, _, _ = _run(body=b"[]")
    assert out["status"] == "PAYLOAD_NOT_OBJECT"


def _assemble(*, personnel_authorized, observe_lineups):
    comp = {"id": "401937103", "date": TIP.isoformat(), "status": {"type": {"state": "pre", "completed": False}},
            "competitors": [{"homeAway": "home", "team": {"id": "11"}}, {"homeAway": "away", "team": {"id": "14"}}]}
    body = json.dumps({"events": [{"id": "401937103", "date": TIP.isoformat(), "competitions": [comp]}]}).encode()
    cap = {"body": body, "sha256": sha256(body).hexdigest(), "source_http_date": NOW.isoformat(),
           "capture_time": (NOW + timedelta(seconds=1)).isoformat()}
    freeze_at = NOW + timedelta(seconds=3)

    def bind(package, **kw):
        return {**package, "source_snapshot_id": "sha256:" + cap["sha256"],
                "feature_audit": {"source_replay_status": "RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS",
                                  "timestamp_attestation": "NOT_ESTABLISHED",
                                  "feature_timestamp": kw["feature_freeze_timestamp"]}}

    def attest(_db, pkg):
        return {**pkg, "feature_audit": {**pkg["feature_audit"], "timestamp_attestation": "VERIFIED",
                                         "timestamp_attestation_id": "attest-1",
                                         "as_of": (freeze_at + timedelta(seconds=1)).isoformat()}}

    req = SimpleNamespace(official_event_id=PACKAGE["official_event_id"], event_start_time_utc=TIP.isoformat())
    return assemble_hydration(None, req, source_authorized=True, load_capture=lambda _p: cap,
                              build_features=lambda _db, _req: PACKAGE, bind_features=bind, attest_features=attest,
                              clock=lambda: freeze_at, personnel_authorized=personnel_authorized,
                              load_personnel=lambda _p: None, observe_lineups=observe_lineups)


def test_probe_runs_only_with_personnel_grant_and_never_changes_lineup_evidence():
    seen = []
    baseline = _assemble(personnel_authorized=True, observe_lineups=None)
    observed = _assemble(personnel_authorized=True, observe_lineups=seen.append)
    assert seen == [PACKAGE]
    assert observed == baseline
    assert observed["lineup_evidence"]["expected_starters_rotation"] == "UNAVAILABLE"

    def forbidden(_p):
        raise AssertionError("probe must not run without the personnel grant")

    assert _assemble(personnel_authorized=False, observe_lineups=forbidden) is not None


def test_probe_failure_is_isolated_from_hydration():
    def boom(_p):
        raise RuntimeError("probe exploded")

    out = _assemble(personnel_authorized=True, observe_lineups=boom)
    assert out == _assemble(personnel_authorized=True, observe_lineups=None)
