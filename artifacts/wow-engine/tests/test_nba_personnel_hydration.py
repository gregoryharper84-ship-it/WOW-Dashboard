"""Unit and integration tests for server-owned ESPN NBA personnel/injury & lineup hydration."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from types import SimpleNamespace
from urllib.error import URLError

import pytest

import v17.nba_personnel_hydration_loader as personnel_mod
import v17.nba_server_hydration_install as install_mod
from v17.native_research.runner import nba_lineup_source_bound
from v17.nba_current_pregame_scorer import (
    NBA_INJURY_REPORT_NOT_CURRENT,
    NBA_STARTING_ROTATION_NOT_CONFIRMED,
    _rotation_blocker,
)
from v17.nba_personnel_hydration_loader import (
    INJURY_REPORT_SOURCE,
    NbaPersonnelCaptureError,
    load_nba_personnel_capture,
    replay_personnel,
)
from v17.nba_server_hydration import MAX_CAPTURE_BYTES, assemble_hydration

NOW = datetime(2026, 12, 1, 22, 0, tzinfo=timezone.utc)
TIP = NOW + timedelta(hours=1)
HTTP_DATE = "Tue, 01 Dec 2026 22:00:00 GMT"
PACKAGE = {
    "status": "PASS",
    "sport": "NBA",
    "official_event_id": "espn-401999999",
    "home_team_id": "espn-1",
    "away_team_id": "espn-2",
    "event_start_time_utc": TIP.isoformat(),
    "features": {"x": 1},
    "feature_audit": {},
}


def _scoreboard_body() -> bytes:
    comp = {
        "id": "401999999",
        "date": TIP.isoformat(),
        "status": {"type": {"state": "pre", "completed": False}},
        "competitors": [
            {"homeAway": "home", "team": {"id": "1"}},
            {"homeAway": "away", "team": {"id": "2"}},
        ],
    }
    return json.dumps(
        {"events": [{"id": "401999999", "date": TIP.isoformat(), "competitions": [comp]}]}
    ).encode()


def _confirmed_lineups(*, home_count: int = 5, away_count: int = 5, confirmed: bool = True, extra: dict | None = None) -> list[dict]:
    def _team_block(team_id: str, prefix: str, count: int) -> dict:
        block = {
            "team": {"id": team_id},
            "confirmed": confirmed,
            "lineupStatus": "CONFIRMED" if confirmed else "PROJECTED",
            "starters": [
                {"starter": True, "athlete": {"id": f"{prefix}{i}"}}
                for i in range(1, count + 1)
            ],
        }
        if extra:
            block.update(extra)
        return block

    return [_team_block("1", "h", home_count), _team_block("2", "a", away_count)]


def _summary_body(
    *,
    event_id: str = "401999999",
    tip: datetime = TIP,
    state: str = "pre",
    completed: bool = False,
    home_id: str = "1",
    away_id: str = "2",
    lineups: list | None = None,
    rosters: list | None = None,
    summary_injuries: list | None = None,
) -> bytes:
    payload: dict = {
        "header": {
            "id": event_id,
            "competitions": [
                {
                    "id": event_id,
                    "date": tip.isoformat(),
                    "status": {"type": {"state": state, "completed": completed}},
                    "competitors": [
                        {"homeAway": "home", "team": {"id": home_id}},
                        {"homeAway": "away", "team": {"id": away_id}},
                    ],
                }
            ],
        }
    }
    if lineups is not None:
        payload["lineups"] = lineups
    if rosters is not None:
        payload["rosters"] = rosters
    if summary_injuries is not None:
        payload["injuries"] = summary_injuries
    return json.dumps(payload).encode()


def _injuries_body(*, home_count: int = 2, away_count: int = 1, include_home: bool = True, include_away: bool = True) -> bytes:
    teams = []
    if include_home:
        teams.append({"id": "1", "injuries": [{"id": f"hi-{i}", "status": "Out"} for i in range(home_count)]})
    if include_away:
        teams.append({"id": "2", "injuries": [{"id": f"ai-{i}", "status": "Questionable"} for i in range(away_count)]})
    return json.dumps({"injuries": teams}).encode()


def _fetch_pair(
    *,
    summary_status: int = 200,
    injuries_status: int = 200,
    summary_headers: dict | None = None,
    injuries_headers: dict | None = None,
    summary_bytes: bytes | None = None,
    injuries_bytes: bytes | None = None,
    seen: list | None = None,
):
    s_body = _summary_body() if summary_bytes is None else summary_bytes
    i_body = _injuries_body() if injuries_bytes is None else injuries_bytes

    def fetch(url: str, timeout: float):
        if seen is not None:
            seen.append((url, timeout))
        if "/summary" in url:
            return summary_status, {"Date": HTTP_DATE} if summary_headers is None else summary_headers, s_body
        if "/injuries" in url:
            return injuries_status, {"Date": HTTP_DATE} if injuries_headers is None else injuries_headers, i_body
        raise AssertionError(f"Unexpected URL: {url}")

    return fetch


def _replay(summary_bytes: bytes, injuries_bytes: bytes, **overrides):
    kwargs = dict(
        expected_summary_sha256=sha256(summary_bytes).hexdigest(),
        expected_injuries_sha256=sha256(injuries_bytes).hexdigest(),
        package=PACKAGE,
        summary_source_http_date=NOW.isoformat(),
        summary_capture_time=(NOW + timedelta(seconds=1)).isoformat(),
        injuries_source_http_date=NOW.isoformat(),
        injuries_capture_time=(NOW + timedelta(seconds=2)).isoformat(),
        freeze_time=(NOW + timedelta(seconds=3)).isoformat(),
    )
    kwargs.update(overrides)
    return replay_personnel(summary_bytes, injuries_bytes, **kwargs)


def test_loader_captures_exact_raw_bytes_and_replays_cleanly():
    seen: list = []
    s_bytes = _summary_body(lineups=_confirmed_lineups())
    i_bytes = _injuries_body(home_count=2, away_count=1)
    cap = load_nba_personnel_capture(
        PACKAGE,
        fetch=_fetch_pair(summary_bytes=s_bytes, injuries_bytes=i_bytes, seen=seen),
        clock=lambda: NOW + timedelta(seconds=1),
    )
    assert cap["can_execute"] is False
    assert seen[0][0].endswith("/basketball/nba/summary?event=401999999")
    assert seen[1][0].endswith("/basketball/nba/injuries")
    assert cap["summary"]["body"] == s_bytes
    assert cap["summary"]["sha256"] == sha256(s_bytes).hexdigest()
    assert cap["injuries"]["body"] == i_bytes
    assert cap["injuries"]["sha256"] == sha256(i_bytes).hexdigest()

    lineup = replay_personnel(
        cap["summary"]["body"],
        cap["injuries"]["body"],
        expected_summary_sha256=cap["summary"]["sha256"],
        expected_injuries_sha256=cap["injuries"]["sha256"],
        package=PACKAGE,
        summary_source_http_date=cap["summary"]["source_http_date"],
        summary_capture_time=cap["summary"]["capture_time"],
        injuries_source_http_date=cap["injuries"]["source_http_date"],
        injuries_capture_time=cap["injuries"]["capture_time"],
        freeze_time=(NOW + timedelta(seconds=2)).isoformat(),
    )
    assert lineup["injury_report"] == {
        "status": "CURRENT",
        "source": INJURY_REPORT_SOURCE,
        "summary_sha256": sha256(s_bytes).hexdigest(),
        "injuries_sha256": sha256(i_bytes).hexdigest(),
        "captured_at": (NOW + timedelta(seconds=1)).isoformat(),
        "home_injuries_count": 2,
        "away_injuries_count": 1,
    }
    assert lineup["expected_starters_rotation"] == "CONFIRMED"
    assert lineup["latest_material_update_timestamp"] == (NOW + timedelta(seconds=1)).isoformat()


@pytest.mark.parametrize(
    ("kw", "code"),
    [
        ({"summary_status": 503}, "NBA_PERSONNEL_SUMMARY_HTTP_503"),
        ({"injuries_status": 404}, "NBA_PERSONNEL_INJURIES_HTTP_404"),
        ({"summary_bytes": b""}, "NBA_RAW_PERSONNEL_CAPTURE_INVALID"),
        ({"injuries_bytes": b"x" * (MAX_CAPTURE_BYTES + 1)}, "NBA_RAW_PERSONNEL_CAPTURE_INVALID"),
        ({"summary_headers": {}}, "NBA_PERSONNEL_SUMMARY_HTTP_DATE_MISSING"),
        ({"injuries_headers": {"Date": "not-a-date"}}, "NBA_PERSONNEL_INJURIES_HTTP_DATE_MISSING"),
    ],
)
def test_loader_failures_are_typed(kw, code):
    with pytest.raises(NbaPersonnelCaptureError) as exc:
        load_nba_personnel_capture(
            PACKAGE,
            fetch=_fetch_pair(**kw),
            clock=lambda: NOW + timedelta(seconds=1),
        )
    assert exc.value.code == code


def test_loader_post_tipoff_and_transport_errors_fail_closed(monkeypatch):
    with pytest.raises(NbaPersonnelCaptureError) as exc:
        load_nba_personnel_capture(PACKAGE, fetch=_fetch_pair(), clock=lambda: TIP)
    assert exc.value.code == "NBA_FROZEN_SOURCE_NOT_PREGAME"

    def boom(*_args, **_kwargs):
        raise URLError("network down")

    monkeypatch.setattr(personnel_mod, "urlopen", boom)
    with pytest.raises(NbaPersonnelCaptureError) as exc2:
        load_nba_personnel_capture(PACKAGE, clock=lambda: NOW)
    assert exc2.value.code == "NBA_PERSONNEL_URLERROR"


def test_replay_rejects_digest_mismatch_duplicate_keys_and_nan():
    s_bytes = _summary_body()
    i_bytes = _injuries_body()

    with pytest.raises(ValueError, match="NBA_PERSONNEL_REPLAY_DIGEST_MISMATCH"):
        _replay(s_bytes, i_bytes, expected_summary_sha256="0" * 64)
    with pytest.raises(ValueError, match="NBA_PERSONNEL_REPLAY_DIGEST_MISMATCH"):
        _replay(s_bytes, i_bytes, expected_injuries_sha256="0" * 64)

    dup_summary = s_bytes.replace(b'"id": "401999999"', b'"id": "0", "id": "401999999"', 1)
    with pytest.raises(ValueError, match="NBA_RAW_PERSONNEL_CAPTURE_INVALID"):
        _replay(dup_summary, i_bytes)

    dup_injuries = b'{"injuries": [], "injuries": []}'
    with pytest.raises(ValueError, match="NBA_RAW_PERSONNEL_CAPTURE_INVALID"):
        _replay(s_bytes, dup_injuries)

    nan_injuries = b'{"injuries": [], "x": NaN}'
    with pytest.raises(ValueError, match="NBA_RAW_PERSONNEL_CAPTURE_INVALID"):
        _replay(s_bytes, nan_injuries)


def test_replay_rejects_chronology_skew_post_tipoff_and_identity_mismatches():
    s_bytes = _summary_body()
    i_bytes = _injuries_body()

    # Post-tipoff freeze or capture
    with pytest.raises(ValueError, match="NBA_FROZEN_SOURCE_NOT_PREGAME"):
        _replay(s_bytes, i_bytes, freeze_time=TIP.isoformat())
    # Capture before HTTP Date
    with pytest.raises(ValueError, match="NBA_FROZEN_SOURCE_NOT_PREGAME"):
        _replay(s_bytes, i_bytes, summary_capture_time=(NOW - timedelta(seconds=1)).isoformat())
    # Clock skew > 300s
    with pytest.raises(ValueError, match="NBA_SOURCE_CLOCK_SKEW_EXCEEDED"):
        _replay(
            s_bytes,
            i_bytes,
            summary_capture_time=(NOW + timedelta(seconds=301)).isoformat(),
            freeze_time=(NOW + timedelta(seconds=302)).isoformat(),
        )
    # Non-pregame state / completed / wrong event / swapped teams
    for bad_summary in (
        _summary_body(state="in"),
        _summary_body(completed=True),
        _summary_body(event_id="401888888"),
        _summary_body(tip=TIP + timedelta(minutes=5)),
        _summary_body(home_id="2", away_id="1"),
    ):
        with pytest.raises(ValueError, match="NBA_PERSONNEL_EVENT_IDENTITY_MISMATCH"):
            _replay(bad_summary, i_bytes)


def test_replay_missing_team_reconciliation_fails_closed_unavailable():
    s_bytes = _summary_body(lineups=_confirmed_lineups())
    i_bytes = _injuries_body(include_home=True, include_away=False)
    lineup = _replay(s_bytes, i_bytes)
    assert lineup == {
        "injury_report": {"status": "UNAVAILABLE"},
        "expected_starters_rotation": "UNAVAILABLE",
    }


def test_verified_injuries_with_unconfirmed_or_generic_rosters_holds_on_rotation():
    i_bytes = _injuries_body(home_count=1, away_count=0)
    # Case 1: no lineups/rosters at all
    # Case 2: projected/unconfirmed lineups
    # Case 3: generic roster with active=True or starter=True but NO explicit confirmation
    # Case 4: confirmed lineups with only 4 starters on one team
    # Case 5: confirmed lineups where a starter is marked OUT
    bad_confirmed = _confirmed_lineups()
    bad_confirmed[0]["starters"][0]["status"] = "OUT"
    for s_bytes in (
        _summary_body(),
        _summary_body(lineups=_confirmed_lineups(confirmed=False)),
        _summary_body(
            rosters=[
                {
                    "team": {"id": "1"},
                    "roster": [{"starter": True, "active": True, "athlete": {"id": f"h{i}"}} for i in range(5)],
                },
                {
                    "team": {"id": "2"},
                    "roster": [{"starter": True, "active": True, "athlete": {"id": f"a{i}"}} for i in range(5)],
                },
            ]
        ),
        _summary_body(lineups=_confirmed_lineups(home_count=4, away_count=5)),
        _summary_body(lineups=bad_confirmed),
    ):
        lineup = _replay(s_bytes, i_bytes)
        assert lineup["injury_report"]["status"] == "CURRENT"
        assert lineup["expected_starters_rotation"] == "UNAVAILABLE"
        feature_pkg = {"feature_audit": {"feature_timestamp": (NOW + timedelta(seconds=3)).isoformat()}}
        assert _rotation_blocker(lineup, feature_pkg) == NBA_STARTING_ROTATION_NOT_CONFIRMED


def test_verified_injuries_and_confirmed_5v5_starters_pass_rotation_blocker():
    i_bytes = _injuries_body(home_count=2, away_count=3)
    # Works both with explicit confirmed lineups and with explicitly confirmed rosters.
    confirmed_rosters = [
        {
            "team": {"id": "1"},
            "lineupStatus": "CONFIRMED",
            "roster": [
                {"starter": True, "athlete": {"id": f"h{i}"}} for i in range(5)
            ] + [{"starter": False, "athlete": {"id": "h-bench"}}],
        },
        {
            "team": {"id": "2"},
            "lineupStatus": "CONFIRMED",
            "roster": [
                {"starter": True, "athlete": {"id": f"a{i}"}} for i in range(5)
            ] + [{"starter": False, "athlete": {"id": "a-bench"}}],
        },
    ]
    for s_bytes in (
        _summary_body(lineups=_confirmed_lineups()),
        _summary_body(rosters=confirmed_rosters),
    ):
        lineup = _replay(s_bytes, i_bytes)
        assert lineup["injury_report"]["status"] == "CURRENT"
        assert lineup["injury_report"]["home_injuries_count"] == 2
        assert lineup["injury_report"]["away_injuries_count"] == 3
        assert lineup["expected_starters_rotation"] == "CONFIRMED"
        feature_pkg = {"feature_audit": {"feature_timestamp": (NOW + timedelta(seconds=3)).isoformat()}}
        assert _rotation_blocker(lineup, feature_pkg) is None


def _run_assemble(*, personnel_authorized: bool, load_personnel):
    sb_body = _scoreboard_body()
    sb_cap = {
        "body": sb_body,
        "sha256": sha256(sb_body).hexdigest(),
        "source_http_date": NOW.isoformat(),
        "capture_time": (NOW + timedelta(seconds=1)).isoformat(),
    }
    freeze_at = NOW + timedelta(seconds=3)

    def bind(package, **kw):
        return {
            **package,
            "source_snapshot_id": "sha256:" + sb_cap["sha256"],
            "feature_audit": {
                "source_replay_status": "RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS",
                "timestamp_attestation": "NOT_ESTABLISHED",
                "feature_timestamp": kw["feature_freeze_timestamp"],
            },
        }

    def attest(_db, pkg):
        return {
            **pkg,
            "feature_audit": {
                **pkg["feature_audit"],
                "timestamp_attestation": "VERIFIED",
                "timestamp_attestation_id": "attest-1",
                "as_of": (freeze_at + timedelta(seconds=1)).isoformat(),
            },
        }

    req = SimpleNamespace(
        official_event_id=PACKAGE["official_event_id"],
        event_start_time_utc=TIP.isoformat(),
    )
    return assemble_hydration(
        None,
        req,
        source_authorized=True,
        load_capture=lambda _pkg: sb_cap,
        build_features=lambda _db, _req: PACKAGE,
        bind_features=bind,
        attest_features=attest,
        clock=lambda: freeze_at,
        personnel_authorized=personnel_authorized,
        load_personnel=load_personnel,
    )


def test_assemble_hydration_unauthorized_never_calls_load_personnel():
    def forbidden(_pkg):
        pytest.fail("load_personnel must never be called without personnel_authorized=True")

    out = _run_assemble(personnel_authorized=False, load_personnel=forbidden)
    assert out is not None
    assert out["lineup_evidence"] == {
        "injury_report": {"status": "UNAVAILABLE"},
        "expected_starters_rotation": "UNAVAILABLE",
    }
    assert _rotation_blocker(out["lineup_evidence"], out["feature_package"]) == NBA_INJURY_REPORT_NOT_CURRENT


def test_assemble_hydration_with_authorized_personnel_and_fail_closed_fallback():
    s_confirmed = _summary_body(lineups=_confirmed_lineups())
    s_unconfirmed = _summary_body()
    i_bytes = _injuries_body(home_count=1, away_count=2)

    def _cap(s_body: bytes, sha_override: str | None = None):
        return {
            "summary": {
                "body": s_body,
                "sha256": sha_override or sha256(s_body).hexdigest(),
                "source_http_date": NOW.isoformat(),
                "capture_time": (NOW + timedelta(seconds=2)).isoformat(),
            },
            "injuries": {
                "body": i_bytes,
                "sha256": sha256(i_bytes).hexdigest(),
                "source_http_date": NOW.isoformat(),
                "capture_time": (NOW + timedelta(seconds=2)).isoformat(),
            },
        }

    # 1. Confirmed 5v5 starters pass _rotation_blocker cleanly.
    out_confirmed = _run_assemble(personnel_authorized=True, load_personnel=lambda _p: _cap(s_confirmed))
    assert out_confirmed["lineup_evidence"]["injury_report"]["status"] == "CURRENT"
    assert out_confirmed["lineup_evidence"]["expected_starters_rotation"] == "CONFIRMED"
    assert _rotation_blocker(out_confirmed["lineup_evidence"], out_confirmed["feature_package"]) is None
    assert out_confirmed["feature_package"]["can_execute"] is False
    assert out_confirmed["feature_package"]["probability_publishable"] is False

    # 2. Unconfirmed starters keep injury_report CURRENT and hold with NBA_STARTING_ROTATION_NOT_CONFIRMED.
    out_unconfirmed = _run_assemble(personnel_authorized=True, load_personnel=lambda _p: _cap(s_unconfirmed))
    assert out_unconfirmed["lineup_evidence"]["injury_report"]["status"] == "CURRENT"
    assert out_unconfirmed["lineup_evidence"]["expected_starters_rotation"] == "UNAVAILABLE"
    assert (
        _rotation_blocker(out_unconfirmed["lineup_evidence"], out_unconfirmed["feature_package"])
        == NBA_STARTING_ROTATION_NOT_CONFIRMED
    )

    # 3. Tampered digest or loader exception fails closed to UNAVAILABLE.
    out_tampered = _run_assemble(
        personnel_authorized=True,
        load_personnel=lambda _p: _cap(s_confirmed, sha_override="0" * 64),
    )
    assert out_tampered["lineup_evidence"] == {
        "injury_report": {"status": "UNAVAILABLE"},
        "expected_starters_rotation": "UNAVAILABLE",
    }

    def boom(_p):
        raise NbaPersonnelCaptureError("NBA_PERSONNEL_URLERROR")

    out_error = _run_assemble(personnel_authorized=True, load_personnel=boom)
    assert out_error["lineup_evidence"] == {
        "injury_report": {"status": "UNAVAILABLE"},
        "expected_starters_rotation": "UNAVAILABLE",
    }


@pytest.fixture
def isolated_install_state(monkeypatch):
    monkeypatch.setattr(
        install_mod,
        "_INSTALL_STATE",
        {
            "installed": False,
            "personnel_authorized": False,
            "reason": "NBA_SERVER_HYDRATION_NOT_INSTALLED",
            "can_execute": False,
        },
    )
    monkeypatch.setattr(install_mod, "_BOUND_EVENT_API", None)


@pytest.mark.parametrize("personnel_val", [None, "", "false", "TRUE", "1", "yes", "true "])
def test_install_without_personnel_env_never_sets_lineup_source_authorized(
    monkeypatch, personnel_val, isolated_install_state
):
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    if personnel_val is None:
        monkeypatch.delenv(install_mod.PERSONNEL_AUTHORIZATION_ENV, raising=False)
    else:
        monkeypatch.setenv(install_mod.PERSONNEL_AUTHORIZATION_ENV, personnel_val)

    api = SimpleNamespace()
    out = install_mod.install_nba_server_hydration(api, db_client_fn=lambda: object())
    assert out == {
        "installed": True,
        "producer": "v17.nba_server_hydration.hydrate_nba_features",
        "can_execute": False,
    }
    assert not hasattr(api, "nba_lineup_source_authorized")
    assert nba_lineup_source_bound(api) is False


def test_install_personnel_env_alone_without_scoreboard_env_is_dormant(monkeypatch, isolated_install_state):
    monkeypatch.delenv(install_mod.AUTHORIZATION_ENV, raising=False)
    monkeypatch.setenv(install_mod.PERSONNEL_AUTHORIZATION_ENV, "true")

    api = SimpleNamespace()
    out = install_mod.install_nba_server_hydration(api, db_client_fn=lambda: pytest.fail("db touched"))
    assert out["installed"] is False
    assert not hasattr(api, "hydrate_nba_features")
    assert not hasattr(api, "nba_lineup_source_authorized")
    assert nba_lineup_source_bound(api) is False


def test_install_with_both_env_grants_binds_lineup_source_and_rechecks_per_call(monkeypatch, isolated_install_state):
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    monkeypatch.setenv(install_mod.PERSONNEL_AUTHORIZATION_ENV, "true")

    seen: dict = {}

    def fake_hydrate(db, req, *, source_authorized, load_capture, personnel_authorized=False, load_personnel=None):
        seen.clear()
        seen.update(
            db=db,
            req=req,
            source_authorized=source_authorized,
            load_capture=load_capture,
            personnel_authorized=personnel_authorized,
            load_personnel=load_personnel,
        )
        return "hydrated-with-personnel"

    monkeypatch.setattr(install_mod, "hydrate_nba_features", fake_hydrate)
    db, api, req = object(), SimpleNamespace(), SimpleNamespace(official_event_id="espn-401999999")
    out = install_mod.install_nba_server_hydration(api, db_client_fn=lambda: db)
    assert out == {
        "installed": True,
        "producer": "v17.nba_server_hydration.hydrate_nba_features",
        "personnel_authorized": True,
        "can_execute": False,
    }
    assert getattr(api, "nba_lineup_source_authorized", False) is True
    assert nba_lineup_source_bound(api) is True

    assert api.hydrate_nba_features(req) == "hydrated-with-personnel"
    assert seen["source_authorized"] is True
    assert seen["personnel_authorized"] is True
    assert seen["load_personnel"] is load_nba_personnel_capture

    # Revoking personnel env disables personnel hydration on the very next call.
    monkeypatch.setenv(install_mod.PERSONNEL_AUTHORIZATION_ENV, "false")
    api.hydrate_nba_features(req)
    assert seen["source_authorized"] is True
    assert seen["personnel_authorized"] is False

    # Revoking scoreboard env disables both.
    monkeypatch.setenv(install_mod.PERSONNEL_AUTHORIZATION_ENV, "true")
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "false")
    api.hydrate_nba_features(req)
    assert seen["source_authorized"] is False
    assert seen["personnel_authorized"] is False
