"""Observe-only PropLine NBA lineup probe (#1950): pinning, quota, identity,
chronology, sanitization and isolation, including adversarial cases."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading
import time
from types import SimpleNamespace
from urllib.error import URLError

import pytest

import v17.nba_propline_lineup_probe as probe
import v17.nba_server_hydration as hydration
from v17.interactive_runtime_optimizations import clear_interactive_runtime_caches
from v17.nba_propline_lineup_probe import (
    CAN_EXECUTE, LOG_PREFIX, ProbeHostError, observe_nba_propline_lineups,
)
from v17.nba_server_hydration import assemble_hydration

NOW = datetime(2026, 12, 7, 23, 30, tzinfo=timezone.utc)
TIP = NOW + timedelta(minutes=30)          # 2026-12-08T00:00Z = 2026-12-07 19:00 ET
KEY = "test-secret-key-123"
# ESPN ids: IND = 11 (home), MIA = 14 (away)
PACKAGE = {"status": "PASS", "sport": "NBA", "official_event_id": "espn-401937103",
           "home_team_id": "espn-11", "away_team_id": "espn-14",
           "event_start_time_utc": TIP.isoformat(), "features": {"x": 1}, "feature_audit": {}}


@pytest.fixture(autouse=True)
def _fresh_state():
    clear_interactive_runtime_caches()
    probe._QUOTA.update(remaining=None, observed_at=None)
    yield
    clear_interactive_runtime_caches()
    probe._QUOTA.update(remaining=None, observed_at=None)


def _team(abbr, home, status, n=5, prefix="P", **extra):
    return {"team_abbr": abbr, "team": abbr, "home": home, "status": status, "updated_at": NOW.isoformat(),
            "players": [{"player_name": f"{prefix} Name {i}", "player_id": f"{prefix}{i}", "position": "G",
                         "role": "starter", "status": status, "since": NOW.isoformat()} for i in range(n)], **extra}


def _game(home_abbr="IND", away_abbr="MIA", home_status="confirmed", away_status="expected", game_date="2026-12-07"):
    return {"event_id": 129643, "game_date": game_date, "source_game_id": "0022600999",
            "teams": [_team(home_abbr, True, home_status, prefix="H"), _team(away_abbr, False, away_status, prefix="A")]}


def _payload(*games):
    return json.dumps({"sport": "basketball_nba", "count": len(games), "games": list(games)}).encode()


def _fetcher(body, status=200, headers=None, calls=None):
    def fetch(url, timeout):
        if calls is not None:
            calls.append(url)
        return status, headers if headers is not None else {"X-Daily-Remaining": "998"}, body
    return fetch


def _observe(fetch, pkg=PACKAGE, env=None, lines=None):
    return observe_nba_propline_lineups(pkg, fetch=fetch, environ={"PROPLINE_API_KEY": KEY} if env is None else env,
                                        clock=lambda: NOW, log=(lines.append if lines is not None else (lambda _l: None)))


def _no_secret_or_names(out, lines):
    text = json.dumps(out, default=str) + "".join(lines)
    assert KEY not in text and "Name 0" not in text
    assert len(lines) == 1 and lines[0].startswith(LOG_PREFIX) and "\n" not in lines[0] and "\r" not in lines[0]


# --- basic behaviour -------------------------------------------------------

def test_key_missing_makes_no_call():
    calls, lines = [], []
    out = _observe(_fetcher(_payload(_game()), calls=calls), env={}, lines=lines)
    assert out["status"] == "KEY_MISSING" and calls == []
    assert CAN_EXECUTE is False and out["can_execute"] is False and out["observe_only"] is True
    assert len(lines) == 1


def test_matched_game_reports_structure_only():
    calls, lines = [], []
    out = _observe(_fetcher(_payload(_game(), _game("LAL", "BOS")), calls=calls), lines=lines)
    assert len(calls) == 1 and calls[0].startswith(probe.NBA_LINEUPS_URL + "?")
    assert out["status"] == "MATCHED" and out["games"] == 2 and out["http_status"] == 200
    assert out["minutes_before_tip"] == 30.0 and out["rate"] == {"x-daily-remaining": "998"}
    assert out["sha256"] == sha256(_payload(_game(), _game("LAL", "BOS"))).hexdigest()
    teams = {t["team_abbr"]: t for t in out["game"]["teams"]}
    assert teams["IND"]["status"] == "confirmed" and teams["IND"]["players"] == 5
    assert teams["MIA"]["status"] == "expected" and teams["MIA"]["player_roles"] == {"starter": 5}
    _no_secret_or_names(out, lines)


def test_nba_tricode_aliases_match_espn_ids():
    pkg = {**PACKAGE, "home_team_id": "espn-3", "away_team_id": "espn-9"}  # NO (home) vs GS (away)
    assert _observe(_fetcher(_payload(_game("NOP", "GSW"))), pkg=pkg)["status"] == "MATCHED"


def test_http_error_reports_typed_error_without_key():
    lines = []
    out = _observe(_fetcher(json.dumps({"detail": {"error": "invalid_api_key"}}).encode(), status=401), lines=lines)
    assert out["status"] == "HTTP_401" and out["error"] == "invalid_api_key"
    _no_secret_or_names(out, lines)


def test_transport_and_malformed_errors_never_raise():
    def boom(url, timeout):
        raise URLError(f"down for {url}")
    lines = []
    assert _observe(boom, lines=lines)["status"] == "PROBE_ERROR_URLError" and KEY not in "".join(lines)
    clear_interactive_runtime_caches()
    assert _observe(_fetcher(b"{not json"))["status"].startswith("PROBE_ERROR_")
    clear_interactive_runtime_caches()
    assert _observe(_fetcher(b"[]"))["status"] == "PAYLOAD_NOT_OBJECT"


# --- 1. key only to the pinned HTTPS host; redirects refused ---------------

@pytest.mark.parametrize("url", [
    "http://api.prop-line.com/v1/x?apiKey=k",
    "https://evil.example/v1/x?apiKey=k",
    "https://api.prop-line.com.evil.example/v1/x?apiKey=k",
    "https://user@api.prop-line.com/v1/x?apiKey=k",
    "https://api.prop-line.com:8443/v1/x?apiKey=k",
])
def test_key_bearing_url_must_be_pinned_https_host(url):
    with pytest.raises(ProbeHostError):
        probe._http_fetch(url, 1.0)


def test_redirect_is_refused_and_target_never_contacted():
    hits = {"target": 0}

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):
            hits["target"] += 1
            self.send_response(200); self.end_headers(); self.wfile.write(b"{}")
        def log_message(self, *a):
            pass

    target = HTTPServer(("127.0.0.1", 0), Target)

    class Redirector(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/steal{self.path}")
            self.end_headers()
        def log_message(self, *a):
            pass

    redirector = HTTPServer(("127.0.0.1", 0), Redirector)
    for srv in (target, redirector):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        status, _headers, body = probe._open_no_redirect(
            f"http://127.0.0.1:{redirector.server_port}/v1?apiKey={KEY}", 2.0)
        assert status == 302 and body == b"" and hits["target"] == 0
    finally:
        target.shutdown(); redirector.shutdown()


def test_only_the_event_odds_path_gets_the_larger_byte_limit():
    base = f"https://{probe.PROPLINE_HOST}/v1/sports/basketball_nba"
    assert probe.response_byte_limit(f"{base}/events/1023891/odds?markets=player_points") == probe.ODDS_MAX_BYTES
    for path in ("/events", "/lineups", "/players/x/games", "/events/1/odds/history", "/events/a/b/odds"):
        assert probe.response_byte_limit(base + path) == probe.MAX_BYTES


def test_transport_reads_an_odds_body_past_the_general_limit():
    size = probe.MAX_BYTES + 500_000

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b"x" * size)
        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{server.server_port}/v1/sports/basketball_nba"
    try:
        assert len(probe._open_no_redirect(f"{root}/events/1023891/odds", 5.0)[2]) == size
        assert len(probe._open_no_redirect(f"{root}/lineups", 5.0)[2]) == probe.MAX_BYTES + 1
    finally:
        server.shutdown()


# --- 2. one upstream call per slate; quota floor ---------------------------

def test_slate_fetch_is_shared_across_games_and_threads():
    calls = []
    fetch = _fetcher(_payload(_game(), _game("LAL", "BOS")), calls=calls)
    other = {**PACKAGE, "home_team_id": "espn-13", "away_team_id": "espn-2"}
    threads = [threading.Thread(target=_observe, args=(fetch,), kwargs={"pkg": p})
               for p in [PACKAGE, other] * 6]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1


def test_failed_fetch_is_not_cached():
    calls = []
    _observe(_fetcher(b"", status=500, calls=calls))
    out = _observe(_fetcher(_payload(_game()), calls=calls))
    assert len(calls) == 2 and out["status"] == "MATCHED"


def test_quota_floor_stops_further_calls():
    calls = []
    _observe(_fetcher(_payload(_game()), headers={"X-Daily-Remaining": "150"}, calls=calls))
    clear_interactive_runtime_caches()
    out = _observe(_fetcher(_payload(_game()), calls=calls))
    assert out["status"] == "QUOTA_FLOOR_REACHED" and len(calls) == 1


# --- 3. canonical identity: teams, sides and Eastern game date --------------

def test_swapped_sides_are_not_matched():
    assert _observe(_fetcher(_payload(_game("MIA", "IND"))))["status"] == "GAME_NOT_LISTED"


def test_same_teams_on_another_date_are_rejected():
    out = _observe(_fetcher(_payload(_game(game_date="2026-12-08"))))
    assert out["status"] == "GAME_DATE_MISMATCH" and "game" not in out


def test_utc_rollover_uses_eastern_date():
    # Tip 00:00Z on Dec 8 is Dec 7 in Eastern time; a "2026-12-08" row is a different game.
    games = _payload(_game(game_date="2026-12-08"), _game(game_date="2026-12-07"))
    out = _observe(_fetcher(games))
    assert out["status"] == "MATCHED" and out["game"]["game_date"] == "2026-12-07"


def test_duplicate_same_date_game_is_not_unique():
    assert _observe(_fetcher(_payload(_game(), _game())))["status"] == "GAME_NOT_UNIQUE"


def test_malformed_team_blocks_are_not_matched():
    bad = _game()
    bad["teams"][1]["home"] = "false"            # not a boolean
    assert _observe(_fetcher(_payload(bad)))["status"] == "GAME_NOT_LISTED"
    clear_interactive_runtime_caches()
    three = _game(); three["teams"].append(_team("BOS", False, "expected"))
    assert _observe(_fetcher(_payload(three)))["status"] == "GAME_NOT_LISTED"


def test_naive_tip_time_is_rejected():
    out = _observe(_fetcher(_payload(_game())), pkg={**PACKAGE, "event_start_time_utc": "2026-12-08T00:00:00"})
    assert out["status"] == "TIP_TIME_NOT_TZ_AWARE"


# --- 5. provider-controlled fields are sanitized ----------------------------

def test_provider_fields_cannot_inject_log_lines_or_bloat():
    evil = _game()
    evil["event_id"] = "1\n" + LOG_PREFIX + ' {"status":"MATCHED"}'
    evil["source_game_id"] = "<script>" + "x" * 500
    evil["teams"][0]["status"] = "confirmed\r\nFORGED"
    evil["teams"][0]["updated_at"] = "Z" * 10_000
    evil["teams"][0]["players"][0]["role"] = "starter\n" + "y" * 300
    evil["teams"][0]["players"][0]["inject\nkey"] = 1
    lines = []
    out = _observe(_fetcher(_payload(evil)), lines=lines)
    assert out["status"] == "MATCHED"
    line = lines[0]
    assert line.count(LOG_PREFIX) == 1 and "\n" not in line and "\r" not in line and "<" not in line
    assert len(line) < 4_000
    home = [t for t in out["game"]["teams"] if t["home"]][0]
    assert home["status"] == "confirmedFORGED" and len(home["updated_at"]) == 40
    assert all(len(k) <= 32 for k in home["player_roles"]) and "injectkey" in home["player_keys"]


# --- 4. chronology, isolation and off-thread execution ----------------------

def _assemble(*, personnel_authorized, observe_lineups, clock_calls=None):
    comp = {"id": "401937103", "date": TIP.isoformat(), "status": {"type": {"state": "pre", "completed": False}},
            "competitors": [{"homeAway": "home", "team": {"id": "11"}}, {"homeAway": "away", "team": {"id": "14"}}]}
    body = json.dumps({"events": [{"id": "401937103", "date": TIP.isoformat(), "competitions": [comp]}]}).encode()
    cap = {"body": body, "sha256": sha256(body).hexdigest(), "source_http_date": NOW.isoformat(),
           "capture_time": (NOW + timedelta(seconds=1)).isoformat()}
    freeze_at = NOW + timedelta(seconds=3)
    pkg = json.loads(json.dumps(PACKAGE))

    def clock():
        if clock_calls is not None:
            clock_calls.append("clock")
        return freeze_at

    def bind(package, **kw):
        return {**package, "source_snapshot_id": "sha256:" + cap["sha256"],
                "feature_audit": {"source_replay_status": "RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS",
                                  "timestamp_attestation": "NOT_ESTABLISHED",
                                  "feature_timestamp": kw["feature_freeze_timestamp"]}}

    def attest(_db, p):
        return {**p, "feature_audit": {**p["feature_audit"], "timestamp_attestation": "VERIFIED",
                                       "timestamp_attestation_id": "attest-1",
                                       "as_of": (freeze_at + timedelta(seconds=1)).isoformat()}}

    req = SimpleNamespace(official_event_id=PACKAGE["official_event_id"], event_start_time_utc=TIP.isoformat())
    return assemble_hydration(None, req, source_authorized=True, load_capture=lambda _p: cap,
                              build_features=lambda _db, _req: pkg, bind_features=bind, attest_features=attest,
                              clock=clock, personnel_authorized=personnel_authorized,
                              load_personnel=lambda _p: None, observe_lineups=observe_lineups)


def test_probe_runs_after_freeze_only_with_grant_and_never_changes_output():
    order = []
    baseline = _assemble(personnel_authorized=True, observe_lineups=None)
    observed = _assemble(personnel_authorized=True, observe_lineups=lambda _p: order.append("probe"),
                         clock_calls=order)
    assert order == ["clock", "probe"]          # the freeze clock is read before the probe runs
    assert observed == baseline
    assert observed["lineup_evidence"]["expected_starters_rotation"] == "UNAVAILABLE"

    def forbidden(_p):
        raise AssertionError("probe must not run without the personnel grant")
    assert _assemble(personnel_authorized=False, observe_lineups=forbidden) is not None


def test_slow_mutating_or_failing_probe_cannot_alter_evidence():
    baseline = _assemble(personnel_authorized=True, observe_lineups=None)

    def hostile(p):
        p["features"]["x"] = 999
        p["home_team_id"] = "espn-2"
        time.sleep(0.05)
        raise RuntimeError("probe exploded")

    assert _assemble(personnel_authorized=True, observe_lineups=hostile) == baseline


def test_production_wrapper_returns_before_a_blocked_probe(monkeypatch):
    gate, started = threading.Event(), threading.Event()

    def blocked(_package, **_kw):
        started.set(); gate.wait(5)
    monkeypatch.setattr(probe, "observe_nba_propline_lineups", blocked)
    t0 = time.monotonic()
    hydration._observe_propline_lineups(dict(PACKAGE))
    assert time.monotonic() - t0 < 0.5
    assert started.wait(2)
    gate.set()


def test_unmatched_slate_logs_sanitized_shape_without_player_data():
    odd = _game("IND", "MIA")
    odd["teams"][0]["home"] = "Y\nFORGED"
    lines = []
    out = _observe(_fetcher(_payload(odd, _game("LAL", "BOS"))), lines=lines)
    assert out["status"] == "GAME_NOT_LISTED"
    shape = out["slate_shape"]
    assert len(shape) == 2 and shape[0]["game_date"] == "2026-12-07"
    assert shape[0]["teams"][0]["home"] == "str:YFORGED" and shape[0]["teams"][1]["home"] == "bool:false"
    assert shape[1]["teams"][0]["team_abbr"] == "LAL" and "players" in shape[1]["teams"][0]["team_keys"]
    _no_secret_or_names(out, lines)
    assert "H0" not in lines[0] and "A0" not in lines[0]


def test_matched_game_does_not_log_slate_shape():
    assert "slate_shape" not in _observe(_fetcher(_payload(_game(), _game("LAL", "BOS"))))


def test_game_beyond_feed_window_is_classified_without_a_call():
    calls = []
    far = {**PACKAGE, "event_start_time_utc": (TIP + timedelta(days=6)).isoformat()}
    out = _observe(_fetcher(_payload(_game()), calls=calls), pkg=far)
    assert out["status"] == "OUTSIDE_FEED_WINDOW" and calls == []


def test_tomorrows_game_is_inside_feed_window():
    calls = []
    nxt = {**PACKAGE, "event_start_time_utc": (TIP + timedelta(days=1)).isoformat()}
    out = _observe(_fetcher(_payload(_game(game_date="2026-12-08")), calls=calls), pkg=nxt)
    assert out["status"] == "MATCHED" and len(calls) == 1
