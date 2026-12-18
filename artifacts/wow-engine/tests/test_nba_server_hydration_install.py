"""#1950 step 1: server-owned ESPN NBA scoreboard capture loader and the
owner-gated registration of ``event_api.hydrate_nba_features``. can_execute=false.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace
from urllib.error import URLError

import pytest

import team_event_request_runtime as request_runtime
import v17.nba_scoreboard_capture_loader as loader_mod
import v17.nba_server_hydration_install as install_mod
from v17.nba_scoreboard_capture_loader import (
    NbaScoreboardCaptureError,
    load_nba_scoreboard_capture,
    scoreboard_date_key,
)
from v17.nba_server_hydration import MAX_CAPTURE_BYTES, replay_scoreboard

@pytest.fixture(autouse=True)
def _reset_nba_install_state():
    install_mod.reset_nba_hydration_install_state()
    yield
    install_mod.reset_nba_hydration_install_state()


NOW = datetime(2026, 12, 1, 22, 0, tzinfo=timezone.utc)
TIP = NOW + timedelta(hours=1)  # 18:00 ET on 12-01
PACKAGE = {"status": "PASS", "sport": "NBA", "official_event_id": "espn-401999999", "home_team_id": "espn-1",
           "away_team_id": "espn-2", "event_start_time_utc": TIP.isoformat()}
HTTP_DATE = "Tue, 01 Dec 2026 22:00:00 GMT"


def _body() -> bytes:
    comp = {"id": "401999999", "date": TIP.isoformat(), "status": {"type": {"state": "pre", "completed": False}},
            "competitors": [{"homeAway": "home", "team": {"id": "1"}}, {"homeAway": "away", "team": {"id": "2"}}]}
    return json.dumps({"events": [{"id": "401999999", "date": TIP.isoformat(), "competitions": [comp]}]}).encode()


def _fetch(status=200, headers=None, body=None, seen=None):
    def fetch(url, timeout):
        if seen is not None:
            seen.append((url, timeout))
        return status, {"Date": HTTP_DATE} if headers is None else headers, _body() if body is None else body
    return fetch


def _load(**kw):
    clock = kw.pop("clock", lambda: NOW + timedelta(seconds=1))
    return load_nba_scoreboard_capture(PACKAGE, fetch=_fetch(**kw), clock=clock)


@pytest.mark.parametrize("tip,key", [("2026-12-03T00:30:00+00:00", "20261202"),
                                     ("2026-12-02T17:00:00Z", "20261202"),
                                     ("2026-12-03T05:00:00+00:00", "20261203")])
def test_scoreboard_partition_is_us_eastern_date(tip, key):
    assert scoreboard_date_key(tip) == key


def test_loader_returns_exact_bytes_that_replay_verifies():
    seen = []
    cap = load_nba_scoreboard_capture(PACKAGE, fetch=_fetch(seen=seen), clock=lambda: NOW + timedelta(seconds=1))
    assert cap["body"] == _body() and cap["sha256"] == sha256(_body()).hexdigest()
    assert seen[0][0].endswith("/basketball/nba/scoreboard?dates=20261201")
    manifest, receipt = replay_scoreboard(cap["body"], expected_sha256=cap["sha256"], package=PACKAGE,
                                          source_http_date=cap["source_http_date"], capture_time=cap["capture_time"],
                                          freeze_time=(NOW + timedelta(seconds=2)).isoformat())
    assert receipt["status"] == "RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS"
    assert manifest["raw_sha256"] == cap["sha256"]


@pytest.mark.parametrize("kw,code", [
    ({"status": 404}, "NBA_SCOREBOARD_HTTP_404"),
    ({"body": b""}, "NBA_RAW_SOURCE_CAPTURE_INVALID"),
    ({"body": b"x" * (MAX_CAPTURE_BYTES + 1)}, "NBA_RAW_SOURCE_CAPTURE_INVALID"),
    ({"headers": {}}, "NBA_SCOREBOARD_HTTP_DATE_MISSING"),
    ({"headers": {"Date": "not a date"}}, "NBA_SCOREBOARD_HTTP_DATE_MISSING"),
    ({"clock": lambda: TIP}, "NBA_FROZEN_SOURCE_NOT_PREGAME"),
])
def test_loader_failures_are_typed(kw, code):
    with pytest.raises(NbaScoreboardCaptureError) as exc:
        _load(**kw)
    assert exc.value.code == code


def test_transport_failure_is_typed(monkeypatch):
    def boom(*_a, **_k):
        raise URLError("down")
    monkeypatch.setattr(loader_mod, "urlopen", boom)
    with pytest.raises(NbaScoreboardCaptureError) as exc:
        load_nba_scoreboard_capture(PACKAGE, clock=lambda: NOW)
    assert exc.value.code == "NBA_SCOREBOARD_URLERROR"


@pytest.mark.parametrize("value", [None, "", "TRUE", "True", "1", "yes", " true", "true "])
def test_install_is_dormant_without_exact_owner_grant(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(install_mod.AUTHORIZATION_ENV, raising=False)
    else:
        monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, value)
    api = SimpleNamespace()
    out = install_mod.install_nba_server_hydration(api, db_client_fn=lambda: pytest.fail("db touched"))
    assert out["installed"] is False and not hasattr(api, "hydrate_nba_features")


def test_install_binds_server_producer_with_server_dependencies(monkeypatch):
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    seen = {}

    def fake_hydrate(db, req, *, source_authorized, load_capture):
        seen.update(db=db, req=req, source_authorized=source_authorized, load_capture=load_capture)
        return "hydrated"
    monkeypatch.setattr(install_mod, "hydrate_nba_features", fake_hydrate)
    db, api, req = object(), SimpleNamespace(), SimpleNamespace(official_event_id="espn-1")
    out = install_mod.install_nba_server_hydration(api, db_client_fn=lambda: db)
    assert out == {"installed": True, "producer": "v17.nba_server_hydration.hydrate_nba_features", "can_execute": False}
    assert api.hydrate_nba_features(req) == "hydrated"
    assert seen == {"db": db, "req": req, "source_authorized": True, "load_capture": load_nba_scoreboard_capture}
    # The grant is re-read per call: revoking it disables the producer without a restart.
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "false")
    api.hydrate_nba_features(req)
    assert seen["source_authorized"] is False


def test_install_never_overwrites_an_existing_producer(monkeypatch):
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    existing = lambda req: "existing"
    api = SimpleNamespace(hydrate_nba_features=existing)
    assert install_mod.install_nba_server_hydration(api, db_client_fn=lambda: None)["installed"] is False
    assert api.hydrate_nba_features is existing


def _fake_app():
    class FakeApp:
        router = SimpleNamespace(routes=[])

        def post(self, *a, **k):
            return lambda fn: fn
    return FakeApp()


@pytest.mark.parametrize("granted", [False, True])
def test_production_route_installer_wires_producer_only_with_grant(monkeypatch, granted):
    for name in ("install_nfl_hydration_startup", "install_nfl_model_startup"):
        monkeypatch.setattr(request_runtime, name, lambda app, *, db_client_fn: None)
    monkeypatch.setattr(request_runtime, "install_nfl_team_event_publication", lambda module: True)
    monkeypatch.setattr(request_runtime, "scout_route_auth_dependency", lambda dependency: dependency)
    monkeypatch.setenv("WOW_V17_ACTIVE", "1")
    if granted:
        monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    else:
        monkeypatch.delenv(install_mod.AUTHORIZATION_ENV, raising=False)
    api = SimpleNamespace()
    request_runtime.install_team_event_request_routes(_fake_app(), auth_dependency=object(),
                                                      db_client_fn=lambda: object(), event_api=api)
    assert callable(getattr(api, "hydrate_nba_features", None)) is granted


def test_health_clears_nba_hydration_blocker_only_while_producer_is_authorized(monkeypatch):
    import v17.team_event_bridge_runtime as bridges

    # Other test modules can install the global all-sport readiness overlay at
    # import time. This test covers the raw bridge health contract; the overlay
    # composition has its own coverage in test_v17_all_sport_capability_readiness.
    if getattr(bridges, "_v17_all_sport_capability_readiness_installed", False):
        monkeypatch.setattr(
            bridges,
            "team_event_bridge_health",
            bridges._v17_all_sport_capability_readiness_original_health,
        )

    monkeypatch.setattr(bridges, "TEAM_EVENT_BRIDGES", dict(bridges.TEAM_EVENT_BRIDGES))
    monkeypatch.setenv("WOW_V17_NBA_TEAM_EVENT_BRIDGE", "1")
    monkeypatch.delenv(install_mod.AUTHORIZATION_ENV, raising=False)
    assert bridges._register_nba_bridge_if_available() is True

    blocked = bridges.team_event_bridge_health()["NBA"]
    assert blocked["status"] == "BLOCKED"
    assert blocked["request_scoring_path_ready"] is False
    assert "NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE" in blocked["readiness_blockers"]
    assert blocked["nba_hydration_producer"]["available"] is False

    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    monkeypatch.setattr(install_mod, "hydrate_nba_features", lambda *a, **k: "hydrated")
    install_mod.install_nba_server_hydration(SimpleNamespace(), db_client_fn=lambda: object())

    live = bridges.team_event_bridge_health()["NBA"]
    assert live["status"] == "UP"
    assert live["request_scoring_path_ready"] is True
    assert "NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE" not in live["readiness_blockers"]
    assert live["nba_hydration_producer"]["available"] is True

    # Revoking the owner grant disables the producer on the next call.
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "false")
    revoked = bridges.team_event_bridge_health()["NBA"]
    assert revoked["status"] == "BLOCKED"
    assert revoked["nba_hydration_producer"]["reason"] == "NBA_SCOREBOARD_CAPTURE_NOT_AUTHORIZED"


def test_authorized_producer_scores_actual_eligible_pregame_input_to_typed_hold(monkeypatch):
    """One real eligible pregame capture reaches a typed hold; no generic fallback."""
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo

    from fastapi import HTTPException

    import v17.basketball_team_event_forward_features as forward_features
    import v17.nba_current_pregame_scorer as nba_scorer
    import v17.nba_event_identity as nba_identity
    import v17.team_event_bridge_runtime as bridges
    import v17.team_event_request_runtime as runtime
    from test_nba_capture_observation import ObservationDb
    from v17.source_capture_attestation import NBA_OBSERVATION_POLICY

    class _LiveObservationDb(ObservationDb):
        def __init__(self):
            super().__init__(datetime.now(timezone.utc))

        @property
        def server_now(self):
            return datetime.now(timezone.utc)

        @server_now.setter
        def server_now(self, _value):
            pass

    now = datetime.now(timezone.utc).replace(microsecond=0)
    tip = now + timedelta(hours=2)
    target_date = tip.astimezone(ZoneInfo("America/New_York")).date()
    body = json.dumps({
        "events": [{
            "id": "401999999",
            "date": tip.isoformat(),
            "competitions": [{
                "id": "401999999",
                "date": tip.isoformat(),
                "status": {"type": {"state": "pre", "completed": False}},
                "competitors": [
                    {"homeAway": "home", "team": {"id": "1"}},
                    {"homeAway": "away", "team": {"id": "2"}},
                ],
            }],
        }],
    }).encode()
    cap = {
        "body": body,
        "sha256": sha256(body).hexdigest(),
        "source_http_date": now.isoformat(),
        "capture_time": now.isoformat(),
    }

    schedule_row = {
        "game_id": "401999999",
        "game_date": target_date.isoformat(),
        "home_id": "1",
        "away_id": "2",
        "home_display_name": "Home",
        "away_display_name": "Away",
    }
    real_resolve = nba_identity.resolve_nba_current_event_identity

    def fixture_identity(**kwargs):
        return real_resolve(**kwargs, fetcher=lambda _sport, _season: [dict(schedule_row)])

    history = []
    for index in range(6):
        day = target_date - timedelta(days=26 - 2 * index)
        history.append(SimpleNamespace(
            source_provider="SPORTSDATAVERSE_ESPN", game_id=f"h{index}", game_date=day,
            home_team_id="espn-1", away_team_id=f"espn-10{index}",
            home_score=100 + index, away_score=90, home_win=True,
        ))
        history.append(SimpleNamespace(
            source_provider="SPORTSDATAVERSE_ESPN", game_id=f"a{index}", game_date=day,
            home_team_id=f"espn-20{index}", away_team_id="espn-2",
            home_score=95, away_score=98 + index, home_win=False,
        ))

    real_build = forward_features.hydrate_current_basketball_features

    def build_with_fixture_identity(db_arg, **kwargs):
        kwargs["nba_identity_resolver"] = fixture_identity
        return real_build(db_arg, **kwargs)

    monkeypatch.setattr(forward_features, "load_games", lambda _db, _sport: history)
    monkeypatch.setattr(forward_features, "hydrate_current_basketball_features", build_with_fixture_identity)
    monkeypatch.setattr(nba_scorer, "resolve_nba_current_event_identity", fixture_identity)
    monkeypatch.setattr(runtime, "_run_mandatory_scout_research", lambda _req: {"pass_scout_research_barrier": True})
    monkeypatch.setattr(bridges, "TEAM_EVENT_BRIDGES", dict(bridges.TEAM_EVENT_BRIDGES))
    monkeypatch.setenv("WOW_V17_NBA_TEAM_EVENT_BRIDGE", "1")
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    monkeypatch.delenv("WOW_NBA_PERSONNEL_CAPTURE_AUTHORIZED", raising=False)

    db = _LiveObservationDb()
    api = SimpleNamespace()
    installed = install_mod.install_nba_server_hydration(
        api, db_client_fn=lambda: db, load_capture=lambda _package: cap,
    )
    assert installed["installed"] is True
    assert bridges._register_nba_bridge_if_available() is True

    req = runtime.TeamEventRequest(
        requester_host_identity="WOW_BETTING_ENGINE",
        research_run_id="nba-eligible-pregame-1",
        requested_slate_date=target_date.isoformat(),
        requested_timezone="America/New_York",
        candidate_family="OUTRIGHT_WINNER",
        decision_intent="BEST_SIDE",
        event_key="NBA:401999999",
        sport="NBA",
        league="NBA",
        official_event_id="espn-401999999",
        home_team="espn-1",
        away_team="espn-2",
        event_start_time_utc=tip.isoformat(),
        settlement_basis="FULL_GAME_INCLUDING_OVERTIME",
        source_snapshot_id="snapshot-eligible-pregame",
    )

    hydrated = api.hydrate_nba_features(req)
    assert hydrated is not None
    package = hydrated["feature_package"]
    audit = package["feature_audit"]
    assert audit["source_replay_status"] == "RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS"
    assert audit["timestamp_attestation"] == "VERIFIED"
    assert audit["as_of"] < tip.isoformat()
    assert package["source_snapshot_id"] == "sha256:" + cap["sha256"]
    assert hydrated["lineup_evidence"]["injury_report"]["status"] == "UNAVAILABLE"
    assert hydrated["lineup_evidence"]["expected_starters_rotation"] == "UNAVAILABLE"
    assert package["can_execute"] is False

    event_api = SimpleNamespace(hydrate_nba_features=api.hydrate_nba_features, client=db)
    with pytest.raises(HTTPException) as caught:
        bridges.score_registered_team_event_request(req, event_api=event_api)

    assert caught.value.status_code == 422
    detail = caught.value.detail
    assert detail["code"] == "MODEL_INPUTS_INSUFFICIENT"
    assert detail["blockers"] == ["NBA_INJURY_REPORT_NOT_CURRENT"]
    assert detail["model_invoked"] is False
    assert detail["can_execute"] is False
    assert detail["probability_publishable"] is False
    # One row from the direct producer check and one from the scored request.
    assert len(db.observations) == 2
    assert all(row["source_raw_sha256"] == cap["sha256"] for row in db.observations)
    assert all(row["attestation_policy"] == NBA_OBSERVATION_POLICY for row in db.observations)


def test_recorded_install_failure_keeps_nba_health_blocked(monkeypatch):
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    status = install_mod.record_nba_hydration_install_failure(RuntimeError("boom"))
    assert status["available"] is False
    assert status["reason"] == "NBA_HYDRATION_INSTALL_FAILED"
    assert status["last_error_type"] == "RuntimeError"
    assert status["can_execute"] is False
