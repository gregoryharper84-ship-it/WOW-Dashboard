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

NOW = datetime(2026, 12, 1, 22, 0, tzinfo=timezone.utc)
TIP = NOW + timedelta(hours=1)  # 18:00 ET on 12-01
PACKAGE = {"status": "PASS", "sport": "NBA", "official_event_id": "espn-401999999", "home_team_id": "espn-1",
           "away_team_id": "espn-2", "event_start_time_utc": TIP.isoformat()}
HTTP_DATE = "Tue, 01 Dec 2026 22:00:00 GMT"


@pytest.fixture(autouse=True)
def _reset_nba_hydration_install_state():
    def _clear():
        install_mod._INSTALL_STATE.update(
            {
                "installed": False,
                "personnel_authorized": False,
                "reason": "NBA_SERVER_HYDRATION_NOT_INSTALLED",
                "can_execute": False,
            }
        )
        install_mod._BOUND_EVENT_API = None

    _clear()
    yield
    _clear()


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
    assert install_mod.nba_server_hydration_installed() is True
    assert install_mod.nba_server_hydration_install_state()["reason"] == "NBA_SERVER_HYDRATION_INSTALLED"
    assert api.hydrate_nba_features(req) == "hydrated"
    assert seen == {"db": db, "req": req, "source_authorized": True, "load_capture": load_nba_scoreboard_capture}
    # The grant is re-read per call: revoking it disables the producer without a restart.
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "false")
    api.hydrate_nba_features(req)
    assert seen["source_authorized"] is False


def test_install_state_drives_bridge_health_hydration_blocker(monkeypatch):
    from v17 import team_event_bridge_runtime as bridges

    monkeypatch.setattr(bridges, "TEAM_EVENT_BRIDGES", dict(bridges.TEAM_EVENT_BRIDGES))
    assert bridges._register_nba_bridge_if_available() is True
    blocked = bridges.team_event_bridge_health()["NBA"]
    assert "NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE" in blocked["readiness_blockers"]
    assert blocked["request_scoring_path_ready"] is False

    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    monkeypatch.setattr(
        install_mod,
        "hydrate_nba_features",
        lambda *a, **k: {"status": "unused"},
    )
    out = install_mod.install_nba_server_hydration(SimpleNamespace(), db_client_fn=lambda: object())
    assert out["installed"] is True
    ready = bridges.team_event_bridge_health()["NBA"]
    assert "NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE" not in ready["readiness_blockers"]
    # Certification may still hold request_scoring_path_ready false via the
    # readiness overlay; hydration itself must no longer be the blocker.
    assert ready["can_execute"] is False
    if ready.get("hydration_dependency_satisfied") is not None:
        assert ready["hydration_dependency_satisfied"] is True


def test_install_never_overwrites_an_existing_producer(monkeypatch):
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    existing = lambda req: "existing"
    api = SimpleNamespace(hydrate_nba_features=existing)
    assert install_mod.install_nba_server_hydration(api, db_client_fn=lambda: None)["installed"] is False
    assert api.hydrate_nba_features is existing


def test_process_local_install_flag_does_not_accept_foreign_producer_on_second_api(monkeypatch):
    """PR #3036 regression: installed=True must not bless an unrelated callable."""
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    monkeypatch.setattr(
        install_mod,
        "hydrate_nba_features",
        lambda *a, **k: {"status": "owned"},
    )
    api_one = SimpleNamespace()
    first = install_mod.install_nba_server_hydration(api_one, db_client_fn=lambda: object())
    assert first["installed"] is True
    assert install_mod.nba_server_hydration_installed() is True
    assert getattr(api_one.hydrate_nba_features, install_mod._PRODUCER_MARK, False) is True

    foreign = lambda req: "foreign"
    api_two = SimpleNamespace(hydrate_nba_features=foreign)
    second = install_mod.install_nba_server_hydration(api_two, db_client_fn=lambda: object())
    assert second == {
        "installed": False,
        "reason": "NBA_HYDRATION_PRODUCER_IDENTITY_MISMATCH",
        "can_execute": False,
    }
    assert api_two.hydrate_nba_features is foreign
    # Original binding remains the process-owned producer.
    assert install_mod.nba_server_hydration_installed() is True
    assert api_one.hydrate_nba_features is not foreign


def test_same_api_reentry_and_grant_revocation_keep_identity(monkeypatch):
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    seen = {}

    def fake_hydrate(db, req, *, source_authorized, load_capture):
        seen["source_authorized"] = source_authorized
        return "hydrated"

    monkeypatch.setattr(install_mod, "hydrate_nba_features", fake_hydrate)
    api = SimpleNamespace()
    first = install_mod.install_nba_server_hydration(api, db_client_fn=lambda: object())
    assert first["installed"] is True
    owned = api.hydrate_nba_features

    reentry = install_mod.install_nba_server_hydration(api, db_client_fn=lambda: object())
    assert reentry["installed"] is True
    assert reentry["reason"] == "NBA_HYDRATION_PRODUCER_ALREADY_INSTALLED"
    assert api.hydrate_nba_features is owned

    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "false")
    api.hydrate_nba_features(SimpleNamespace())
    assert seen["source_authorized"] is False
    # Replacing the stamped callable drops install identity for health.
    api.hydrate_nba_features = lambda req: "replaced"
    assert install_mod.nba_server_hydration_installed() is False
    assert install_mod.nba_server_hydration_install_state()["reason"] == (
        "NBA_HYDRATION_PRODUCER_IDENTITY_LOST"
    )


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
