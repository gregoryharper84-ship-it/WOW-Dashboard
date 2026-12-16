"""PropLine NBA confirmed-starter capture + replay (#1950): only explicitly
confirmed, raw-capture-verified 5-starter lineups for the canonical game reach
the rotation gate; everything else stays UNAVAILABLE (fail closed)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

import v17.nba_propline_lineup_probe as probe
import v17.nba_server_hydration as hydration
from v17.interactive_runtime_optimizations import clear_interactive_runtime_caches
from v17.nba_current_pregame_scorer import _rotation_blocker
from v17.nba_propline_lineup_loader import (
    CAN_EXECUTE, ROTATION_SOURCE, load_propline_lineups_capture, replay_propline_rotation,
)
from v17.nba_server_hydration import assemble_hydration

NOW = datetime(2026, 12, 7, 23, 46, tzinfo=timezone.utc)
TIP = datetime(2026, 12, 8, 0, 0, tzinfo=timezone.utc)   # 2026-12-07 19:00 ET
CAPTURE = NOW + timedelta(seconds=1)
FREEZE = NOW + timedelta(seconds=3)
KEY = "test-secret-key-123"
HTTP_DATE = "Mon, 07 Dec 2026 23:46:00 GMT"
PACKAGE = {"status": "PASS", "sport": "NBA", "official_event_id": "espn-401937103",
           "home_team_id": "espn-11", "away_team_id": "espn-14",   # IND home, MIA away
           "event_start_time_utc": TIP.isoformat(), "features": {"x": 1}, "feature_audit": {}}


@pytest.fixture(autouse=True)
def _fresh_state():
    clear_interactive_runtime_caches()
    probe._QUOTA.update(remaining=None, observed_at=None)
    yield
    clear_interactive_runtime_caches()
    probe._QUOTA.update(remaining=None, observed_at=None)


def _team(abbr, home, status="confirmed", n=5, prefix="P", player_status=None, bench=0):
    players = [{"player_name": f"{prefix} Name {i}", "player_id": f"{prefix}{i}", "position": "G",
                "role": "starter", "status": status if player_status is None else player_status, "since": NOW.isoformat()} for i in range(n)]
    players += [{"player_name": f"{prefix} Bench {i}", "player_id": f"{prefix}B{i}", "position": "F",
                 "role": "bench", "status": "available", "since": NOW.isoformat()} for i in range(bench)]
    return {"team_abbr": abbr, "team": abbr, "home": home, "status": status,
            "updated_at": NOW.isoformat(), "players": players}


def _game(home=None, away=None, game_date="2026-12-07"):
    return {"event_id": 923363, "game_date": game_date, "source_game_id": "0022601212",
            "teams": [away or _team("MIA", False, prefix="A"), home or _team("IND", True, prefix="H")]}


def _body(*games):
    return json.dumps({"sport": "basketball_nba", "count": len(games), "games": list(games)}).encode()


def _replay(body, *, digest=None, capture=CAPTURE, freeze=FREEZE, source=NOW, package=PACKAGE):
    return replay_propline_rotation(body, expected_sha256=digest or sha256(body).hexdigest(), package=package,
                                    source_http_date=source.isoformat(), capture_time=capture.isoformat(),
                                    freeze_time=freeze.isoformat())


def _status(out):
    return out["expected_starters_rotation"], out["rotation_receipt"]["status"]


# --- replay -----------------------------------------------------------------

def test_both_teams_confirmed_five_starters_confirm_the_rotation():
    body = _body(_game(), _game(_team("CHI", True, prefix="C"), _team("BKN", False, prefix="B")))
    out = _replay(body)
    assert _status(out) == ("CONFIRMED", "CONFIRMED")
    assert out["rotation_receipt"]["source"] == ROTATION_SOURCE
    assert out["rotation_receipt"]["sha256"] == sha256(body).hexdigest()
    assert out["latest_material_update_timestamp"] == CAPTURE.isoformat()
    assert CAN_EXECUTE is False


def test_bench_entries_are_ignored_but_starters_must_be_exactly_five():
    assert _status(_replay(_body(_game(_team("IND", True, prefix="H", bench=8)))))[0] == "CONFIRMED"
    assert _status(_replay(_body(_game(_team("IND", True, n=4, prefix="H")))))[1] == "STARTER_COUNT_INVALID"
    assert _status(_replay(_body(_game(_team("IND", True, n=6, prefix="H")))))[1] == "STARTER_COUNT_INVALID"


def test_observed_production_expected_shape_never_confirms():
    # Production shape at 2026-12-07 11:46Z: team and players "expected".
    body = _body(_game(_team("IND", True, "expected", prefix="H"), _team("MIA", False, "expected", prefix="A")))
    assert _status(_replay(body)) == ("UNAVAILABLE", "TEAM_LINEUP_NOT_CONFIRMED")


@pytest.mark.parametrize("home", [
    _team("IND", True, "expected", prefix="H"),
    _team("IND", True, "projected", prefix="H"),
    _team("IND", True, "confirmed", prefix="H", player_status="expected"),
    _team("IND", True, "confirmed", prefix="H", player_status="out"),
    _team("IND", True, "confirmed", prefix="H", player_status=""),
])
def test_one_unconfirmed_side_holds(home):
    assert _replay(_body(_game(home)))["expected_starters_rotation"] == "UNAVAILABLE"


def test_duplicate_missing_or_shared_player_ids_hold():
    dup = _team("IND", True, prefix="H")
    dup["players"][1]["player_id"] = dup["players"][0]["player_id"]
    assert _status(_replay(_body(_game(dup))))[1] == "STARTER_ID_INVALID"
    blank = _team("IND", True, prefix="H")
    blank["players"][2]["player_id"] = " "
    assert _status(_replay(_body(_game(blank))))[1] == "STARTER_ID_INVALID"
    shared = _body(_game(_team("IND", True, prefix="X"), _team("MIA", False, prefix="X")))
    assert _status(_replay(shared))[1] == "STARTER_OVERLAP"


def test_identity_must_match_teams_sides_and_eastern_date():
    assert _status(_replay(_body(_game(game_date="2026-12-06"))))[1] == "GAME_DATE_MISMATCH"
    assert _status(_replay(_body(_game(_team("LAL", True, prefix="H")))))[1] == "GAME_NOT_LISTED"
    swapped = _game(_team("MIA", True, prefix="A"), _team("IND", False, prefix="H"))
    assert _status(_replay(_body(swapped)))[1] == "GAME_NOT_LISTED"
    assert _status(_replay(_body(_game(), _game())))[1] == "GAME_NOT_UNIQUE"


def test_digest_strict_json_and_chronology_fail_closed():
    body = _body(_game())
    assert _status(_replay(body, digest="0" * 64))[1] == "NBA_PERSONNEL_REPLAY_DIGEST_MISMATCH"
    dup_key = b'{"games": [], "games": []}'
    assert _replay(dup_key)["expected_starters_rotation"] == "UNAVAILABLE"
    assert _status(_replay(body, capture=FREEZE + timedelta(seconds=1)))[1] == "NBA_FROZEN_SOURCE_NOT_PREGAME"
    assert _status(_replay(body, freeze=TIP, capture=TIP))[1] == "NBA_FROZEN_SOURCE_NOT_PREGAME"
    assert _status(_replay(body, source=CAPTURE - timedelta(minutes=10)))[1] == "NBA_SOURCE_CLOCK_SKEW_EXCEEDED"
    late = _team("IND", True, prefix="H")
    late["updated_at"] = (CAPTURE + timedelta(minutes=10)).isoformat()
    assert _status(_replay(_body(_game(late))))[1] == "LINEUP_UPDATED_AFTER_CAPTURE"
    assert _replay(None, digest="0" * 64)["expected_starters_rotation"] == "UNAVAILABLE"


# --- capture ----------------------------------------------------------------

def _fetcher(body, status=200, headers=None, calls=None):
    def fetch(url, timeout):
        if calls is not None:
            calls.append(url)
        return status, ({"Date": HTTP_DATE, "X-Daily-Remaining": "900"} if headers is None else headers), body
    return fetch


def _capture(fetch, env=None, clock=lambda: CAPTURE, package=PACKAGE):
    return load_propline_lineups_capture(package, fetch=fetch, clock=clock,
                                         environ={"PROPLINE_API_KEY": KEY} if env is None else env)


def test_capture_records_raw_bytes_digest_and_http_date_without_the_key():
    body = _body(_game())
    cap = _capture(_fetcher(body))
    assert cap["body"] == body and cap["sha256"] == sha256(body).hexdigest()
    assert cap["source_http_date"] == "2026-12-07T23:46:00+00:00"
    assert cap["capture_time"] == CAPTURE.isoformat() and cap["can_execute"] is False
    assert KEY not in json.dumps({k: v for k, v in cap.items() if k != "body"})
    assert _status(replay_propline_rotation(cap["body"], expected_sha256=cap["sha256"], package=PACKAGE,
                                            source_http_date=cap["source_http_date"],
                                            capture_time=cap["capture_time"], freeze_time=FREEZE))[0] == "CONFIRMED"


@pytest.mark.parametrize("kwargs", [
    {"env": {}},                                                     # no key
    {"fetch": _fetcher(b"", status=500)},                            # upstream error
    {"fetch": _fetcher(b'{"games": []}', headers={})},               # no HTTP Date
    {"clock": lambda: TIP},                                          # not pregame
])
def test_capture_gaps_return_none(kwargs):
    fetch = kwargs.pop("fetch", _fetcher(_body(_game())))
    assert _capture(fetch, **kwargs) is None


@pytest.mark.parametrize(("tip", "eligible"), [
    (TIP.isoformat(), True),
    ((TIP + timedelta(days=1)).isoformat(), True),
    ((TIP + timedelta(days=2)).isoformat(), False),
    ((TIP + timedelta(days=6)).isoformat(), False),
    ((CAPTURE - timedelta(seconds=1)).isoformat(), False),
    (CAPTURE.isoformat(), False),
    (TIP.replace(tzinfo=None).isoformat(), False),
])
def test_capture_window_checked_before_provider_fetch(tip, eligible):
    calls = []
    package = {**PACKAGE, "event_start_time_utc": tip}
    result = _capture(_fetcher(_body(_game()), calls=calls), package=package)
    assert len(calls) == int(eligible)
    assert (result is not None) is eligible


def test_capture_respects_quota_floor_and_shares_the_probe_call():
    calls = []
    fetch = _fetcher(_body(_game()), calls=calls)
    assert _capture(fetch) is not None
    probe.observe_nba_propline_lineups(PACKAGE, fetch=fetch, environ={"PROPLINE_API_KEY": KEY},
                                       clock=lambda: CAPTURE, log=lambda _l: None)
    assert len(calls) == 1                          # one upstream call for loader + probe
    probe._QUOTA.update(remaining=5, observed_at=datetime.now(timezone.utc).date())
    clear_interactive_runtime_caches()
    assert _capture(fetch) is None and len(calls) == 1


# --- assembly ---------------------------------------------------------------

ESPN_CURRENT = {"injury_report": {"status": "CURRENT", "source": "ESPN"},
                "expected_starters_rotation": "UNAVAILABLE",
                "latest_material_update_timestamp": (NOW + timedelta(seconds=2)).isoformat()}


def _assemble(monkeypatch, *, espn=ESPN_CURRENT, load_lineups=None, personnel_authorized=True):
    monkeypatch.setattr(hydration, "_replay_optional_personnel",
                        lambda _cap, **_kw: json.loads(json.dumps(espn)))
    comp = {"id": "401937103", "date": TIP.isoformat(), "status": {"type": {"state": "pre", "completed": False}},
            "competitors": [{"homeAway": "home", "team": {"id": "11"}}, {"homeAway": "away", "team": {"id": "14"}}]}
    sb = json.dumps({"events": [{"id": "401937103", "date": TIP.isoformat(), "competitions": [comp]}]}).encode()
    cap = {"body": sb, "sha256": sha256(sb).hexdigest(), "source_http_date": NOW.isoformat(),
           "capture_time": CAPTURE.isoformat()}

    def bind(package, **kw):
        return {**package, "source_snapshot_id": "sha256:" + cap["sha256"],
                "feature_audit": {"source_replay_status": "RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS",
                                  "timestamp_attestation": "NOT_ESTABLISHED",
                                  "feature_timestamp": kw["feature_freeze_timestamp"]}}

    def attest(_db, p):
        return {**p, "feature_audit": {**p["feature_audit"], "timestamp_attestation": "VERIFIED",
                                       "timestamp_attestation_id": "attest-1",
                                       "as_of": (FREEZE + timedelta(seconds=1)).isoformat()}}

    req = SimpleNamespace(official_event_id=PACKAGE["official_event_id"], event_start_time_utc=TIP.isoformat())
    return assemble_hydration(None, req, source_authorized=True, load_capture=lambda _p: cap,
                              build_features=lambda _db, _req: json.loads(json.dumps(PACKAGE)),
                              bind_features=bind, attest_features=attest, clock=lambda: FREEZE,
                              personnel_authorized=personnel_authorized, load_personnel=lambda _p: {"espn": True},
                              load_lineups=load_lineups)


def _lineups(body):
    return lambda _p: {"body": body, "sha256": sha256(body).hexdigest(), "source_http_date": NOW.isoformat(),
                       "capture_time": CAPTURE.isoformat()}


def test_confirmed_propline_lineup_clears_the_unchanged_rotation_gate(monkeypatch):
    out = _assemble(monkeypatch, load_lineups=_lineups(_body(_game())))
    ev = out["lineup_evidence"]
    assert ev["expected_starters_rotation"] == "CONFIRMED"
    assert ev["injury_report"] == ESPN_CURRENT["injury_report"]
    assert ev["latest_material_update_timestamp"] == ESPN_CURRENT["latest_material_update_timestamp"]
    assert ev["rotation_receipt"]["status"] == "CONFIRMED"
    assert _rotation_blocker(ev, out["feature_package"]) is None
    assert out["feature_package"]["probability_publishable"] is False
    assert out["feature_package"]["can_execute"] is False


def test_expected_lineup_keeps_the_hold(monkeypatch):
    body = _body(_game(_team("IND", True, "expected", prefix="H"), _team("MIA", False, "expected", prefix="A")))
    out = _assemble(monkeypatch, load_lineups=_lineups(body))
    ev = out["lineup_evidence"]
    assert ev["expected_starters_rotation"] == "UNAVAILABLE"
    assert ev["rotation_receipt"]["status"] == "TEAM_LINEUP_NOT_CONFIRMED"
    assert _rotation_blocker(ev, out["feature_package"]) == "NBA_STARTING_ROTATION_NOT_CONFIRMED"


def test_propline_never_overrides_a_missing_injury_report_or_runs_without_grant(monkeypatch):
    for status in ("UNAVAILABLE", "STALE", "CONFIRMED"):  # only an ESPN CURRENT report may carry PropLine
        no_injury = {**ESPN_CURRENT, "injury_report": {"status": status}}
        out = _assemble(monkeypatch, espn=no_injury, load_lineups=_lineups(_body(_game())))
        assert out["lineup_evidence"] == no_injury

    def forbidden(_p):
        raise AssertionError("lineups must not load without the personnel grant")
    out = _assemble(monkeypatch, load_lineups=forbidden, personnel_authorized=False)
    assert out["lineup_evidence"]["expected_starters_rotation"] == "UNAVAILABLE"


def test_failing_or_malformed_lineup_loader_leaves_espn_evidence_unchanged(monkeypatch):
    def boom(_p):
        raise RuntimeError("network down")
    assert _assemble(monkeypatch, load_lineups=boom)["lineup_evidence"] == ESPN_CURRENT
    assert _assemble(monkeypatch, load_lineups=lambda _p: {"body": b"x"})["lineup_evidence"] == ESPN_CURRENT
    late = lambda _p: {**_lineups(_body(_game()))(_p), "capture_time": (FREEZE + timedelta(seconds=5)).isoformat()}
    ev = _assemble(monkeypatch, load_lineups=late)["lineup_evidence"]
    assert ev["expected_starters_rotation"] == "UNAVAILABLE"
    assert ev["rotation_receipt"]["status"] == "NBA_FROZEN_SOURCE_NOT_PREGAME"


def test_espn_confirmed_rotation_is_never_replaced(monkeypatch):
    espn = {**ESPN_CURRENT, "expected_starters_rotation": "CONFIRMED"}
    expected_body = _body(_game(_team("IND", True, "expected", prefix="H")))
    assert _assemble(monkeypatch, espn=espn, load_lineups=_lineups(expected_body))["lineup_evidence"] == espn


def test_production_composition_binds_the_propline_loader(monkeypatch):
    seen = {}

    def fake_assemble(db, req, **kw):
        seen.update(kw)
        return None
    monkeypatch.setattr(hydration, "assemble_hydration", fake_assemble)
    hydration.hydrate_nba_features(None, SimpleNamespace(), source_authorized=True, load_capture=lambda _p: None,
                                   personnel_authorized=True, load_personnel=lambda _p: None)
    assert seen["load_lineups"] is hydration._load_propline_lineups
