"""Fail-closed NHL Action pregame evidence assembler — Incident #1952."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from v17.nhl_pregame_evidence_assembler import assemble_nhl_pregame_action_evidence
from v17.nhl_starter_goalie_confirmation import (
    ATTESTATION_FIELD,
    TrustedProvider,
    attest_receipt,
)


# Evaluation must sit inside the 90-minute starter verification window.
EVENT_START = datetime(2026, 11, 26, 21, 0, tzinfo=timezone.utc)
NOW = EVENT_START - timedelta(minutes=30)
EVENT_ID = "2026021234"
ATTESTATION_KEY = b"nhl-assembler-test-attestation-key!"  # 32 bytes
TRUSTED = {
    "NHL_GAMECENTER": TrustedProvider("NHL_GAMECENTER", "NHL_COM"),
    "TEAM_OFFICIAL": TrustedProvider("TEAM_OFFICIAL", "CLUB_SITE"),
}


def _identity(**overrides) -> dict:
    row = {
        "event_id": EVENT_ID,
        "home_team": "BOS",
        "away_team": "NYR",
        "event_start_time": EVENT_START.isoformat(),
        "identity_provider": "NHL_PUBLIC_WEB_API",
        "identity_source": "https://api-web.nhle.com/v1/club-schedule-season/BOS/20262027",
        "identity_match_sha256": "a" * 64,
        "identity_verified_at": (NOW - timedelta(minutes=2)).isoformat(),
        "neutral_site": False,
        "season": "20262027",
        "market_features_used": False,
        "prediction_authority": False,
        "can_execute": False,
    }
    row.update(overrides)
    return row


def _payload() -> dict:
    return {
        "id": int(EVENT_ID),
        "gameState": "FUT",
        "startTimeUTC": EVENT_START.isoformat(),
        "homeTeam": {"abbrev": "BOS"},
        "awayTeam": {"abbrev": "NYR"},
    }


class _Response:
    status_code = 200

    def __init__(self):
        self.url = f"https://api-web.nhle.com/v1/gamecenter/{EVENT_ID}/boxscore"
        self.content = json.dumps(_payload()).encode()


def _get(*_a, **_k):
    return _Response()


def _receipt(source: str, family: str, snap: str, digit: str) -> dict:
    return {
        "source_authority": "OFFICIAL",
        "source_id": source,
        "provider_family": family,
        "source_snapshot_id": snap,
        "source_payload_sha256": digit * 64,
        "official_event_id": EVENT_ID,
        "home_team_id": "BOS",
        "away_team_id": "NYR",
        "event_start_time_utc": EVENT_START.isoformat(),
        "as_of": (NOW - timedelta(minutes=5)).isoformat(),
        "home": {"goalie_id": "8480000", "starting_status": "CONFIRMED"},
        "away": {"goalie_id": "8481111", "starting_status": "CONFIRMED"},
    }


def _attested_receipts() -> list[dict]:
    rows = [
        _receipt("NHL_GAMECENTER", "NHL_COM", "snap-a", "a"),
        _receipt("TEAM_OFFICIAL", "CLUB_SITE", "snap-b", "b"),
    ]
    for row in rows:
        row[ATTESTATION_FIELD] = attest_receipt(row, ATTESTATION_KEY)
    return rows


def test_missing_trusted_registry_and_injury_hold_even_with_official_gamecenter():
    result = assemble_nhl_pregame_action_evidence(
        resolved_identity=_identity(),
        as_of_utc=NOW,
        get=_get,
    )
    assert result["status"] == "HELD"
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False
    assert result["certification_claimed"] is False
    assert result["fitted_specialist_invoked"] is False
    blockers = set(result["blockers"])
    assert "NHL_INJURY_REPORT_UNAVAILABLE" in blockers
    assert "NHL_STARTER_SOURCE_NOT_TRUSTED" in blockers or "NHL_STARTER_RECEIPTS_INCOMPLETE" in blockers
    assert "NHL_STARTING_GOALIE_NOT_CONFIRMED" in blockers
    evidence = result["sport_specific_evidence"]
    assert evidence["settlement_basis"] == "FULL_GAME_MONEYLINE_INCLUDING_OVERTIME_SHOOTOUT"
    assert evidence["source_snapshot_id"].startswith("sha256:")
    assert evidence["source_content_sha256"] == hashlib.sha256(_Response().content).hexdigest()


def test_dual_attested_starters_and_injury_assemble_without_publishing():
    result = assemble_nhl_pregame_action_evidence(
        resolved_identity=_identity(),
        as_of_utc=NOW,
        starter_provider_receipts=_attested_receipts(),
        trusted_providers=TRUSTED,
        attestation_key=ATTESTATION_KEY,
        injury_report={"home": [], "away": [], "source": "TEST_FIXTURE"},
        get=_get,
    )
    assert result["status"] == "ASSEMBLED"
    assert result["blockers"] == []
    assert result["code"] == "NHL_PREGAME_ACTION_EVIDENCE_ASSEMBLED"
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False
    assert result["certification_claimed"] is False
    evidence = result["sport_specific_evidence"]
    assert evidence["goalie_status"] == "CONFIRMED"
    assert evidence["goalie_identity_snapshot_id"].startswith("sha256:")
    assert evidence["injury_report"]["source"] == "TEST_FIXTURE"
    assert evidence["settlement_basis"] == "FULL_GAME_MONEYLINE_INCLUDING_OVERTIME_SHOOTOUT"
    assert len(evidence["starter_provider_receipts"]) == 2


def test_single_provider_receipt_never_confirms_starter():
    one = _attested_receipts()[:1]
    result = assemble_nhl_pregame_action_evidence(
        resolved_identity=_identity(),
        as_of_utc=NOW,
        starter_provider_receipts=one,
        trusted_providers=TRUSTED,
        attestation_key=ATTESTATION_KEY,
        injury_report={"status": "NONE"},
        get=_get,
    )
    assert result["status"] == "HELD"
    assert "NHL_STARTER_RECEIPTS_INCOMPLETE" in result["blockers"]
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_gamecenter_identity_mismatch_blocks_snapshot():
    def bad_get(*_a, **_k):
        resp = _Response()
        payload = _payload()
        payload["homeTeam"] = {"abbrev": "TOR"}
        resp.content = json.dumps(payload).encode()
        return resp

    result = assemble_nhl_pregame_action_evidence(
        resolved_identity=_identity(),
        as_of_utc=NOW,
        injury_report={"status": "NONE"},
        starter_provider_receipts=_attested_receipts(),
        trusted_providers=TRUSTED,
        attestation_key=ATTESTATION_KEY,
        get=bad_get,
    )
    assert result["status"] == "HELD"
    assert "NHL_SOURCE_SNAPSHOT_MISSING" in result["blockers"] or (
        "NHL_GAMECENTER_CANONICAL_IDENTITY_MISMATCH" in result["blockers"]
    )
    assert result["can_execute"] is False


@pytest.mark.parametrize(
    ("overrides", "blocker"),
    [
        ({"official_event_id": "2026021235"}, "NHL_STARTER_EVENT_IDENTITY_MISMATCH"),
        ({"home_team_id": "TOR"}, "NHL_STARTER_EVENT_IDENTITY_MISMATCH"),
        ({"away_team_id": "TOR"}, "NHL_STARTER_EVENT_IDENTITY_MISMATCH"),
        (
            {"event_start_time_utc": (EVENT_START + timedelta(minutes=10)).isoformat()},
            "NHL_STARTER_START_TIME_DISAGREEMENT",
        ),
    ],
)
def test_starters_must_match_resolved_game(overrides, blocker):
    receipts = _attested_receipts()
    for receipt in receipts:
        receipt.update(overrides)
        receipt[ATTESTATION_FIELD] = attest_receipt(receipt, ATTESTATION_KEY)

    result = assemble_nhl_pregame_action_evidence(
        resolved_identity=_identity(),
        as_of_utc=NOW,
        starter_provider_receipts=receipts,
        trusted_providers=TRUSTED,
        attestation_key=ATTESTATION_KEY,
        injury_report={"source": "TEST_FIXTURE"},
        get=_get,
    )

    assert result["status"] == "HELD"
    assert blocker in result["blockers"]
    assert "NHL_STARTING_GOALIE_NOT_CONFIRMED" in result["blockers"]
    assert "goalie_identity_snapshot_id" not in result["sport_specific_evidence"]


@pytest.mark.parametrize("neutral_site", [None, 1, "true"])
def test_malformed_neutral_site_holds(neutral_site):
    result = assemble_nhl_pregame_action_evidence(
        resolved_identity=_identity(neutral_site=neutral_site),
        as_of_utc=NOW,
        starter_provider_receipts=_attested_receipts(),
        trusted_providers=TRUSTED,
        attestation_key=ATTESTATION_KEY,
        injury_report={"source": "TEST_FIXTURE"},
        get=_get,
    )

    assert result["status"] == "HELD"
    assert "NHL_NEUTRAL_SITE_UNVERIFIED" in result["blockers"]
    assert "neutral_site" not in result["sport_specific_evidence"]


def test_hydrate_holds_closed_without_server_seams():
    """Production Action path must not invent trusted providers or injury."""
    from types import SimpleNamespace

    from v17.nhl_fitted_specialist import NHLFittedSpecialistError
    from v17.nhl_pregame_evidence_assembler import (
        hydrate_nhl_team_event_request_evidence,
        install_nhl_pregame_action_seams,
        reset_nhl_pregame_action_seams,
    )

    def _fake_capture(*_a, **_k):
        return {
            "gamecenter_source_status": "OFFICIAL_PREGAME_CAPTURED_RESEARCH_ONLY",
            "source_content_sha256": "a" * 64,
            "retrieved_at_utc": (NOW - timedelta(minutes=1)).isoformat(),
            "code": "NHL_GAMECENTER_CAPTURED",
        }

    identity = _identity()
    reset_nhl_pregame_action_seams()
    # Capture only — no trusted providers / attestation / injury seams.
    install_nhl_pregame_action_seams(capture=_fake_capture, get=_get)
    try:
        req = SimpleNamespace(
            official_event_id=EVENT_ID,
            home_team="BOS",
            away_team="NYR",
            event_start_time_utc=EVENT_START,
            latest_material_update_timestamp=identity["identity_verified_at"],
            sport_specific_evidence={
                "neutral_site": False,
                "season": "20262027",
                "identity_provider": identity["identity_provider"],
                "identity_source": identity["identity_source"],
                "identity_match_sha256": identity["identity_match_sha256"],
                "identity_verified_at": identity["identity_verified_at"],
                # Caller-supplied injury/goalie must not satisfy the server seam.
                "injury_report": {"source": "CALLER_FORGED"},
                "goalie_status": "CONFIRMED",
            },
        )
        with pytest.raises(NHLFittedSpecialistError) as caught:
            hydrate_nhl_team_event_request_evidence(req, as_of_utc=NOW)
        assert caught.value.code == "MODEL_INPUTS_INSUFFICIENT"
        assert "NHL_INJURY_REPORT_UNAVAILABLE" in caught.value.blockers
        assert "NHL_STARTER_SOURCE_NOT_TRUSTED" in caught.value.blockers
        assert "NHL_STARTING_GOALIE_NOT_CONFIRMED" in caught.value.blockers
    finally:
        reset_nhl_pregame_action_seams()


def test_hydrate_assigns_assembled_evidence_when_seams_installed():
    from types import SimpleNamespace

    from v17.nhl_pregame_evidence_assembler import (
        hydrate_nhl_team_event_request_evidence,
        install_nhl_pregame_action_seams,
        reset_nhl_pregame_action_seams,
    )

    reset_nhl_pregame_action_seams()
    install_nhl_pregame_action_seams(
        trusted_providers=TRUSTED,
        attestation_key=ATTESTATION_KEY,
        injury_report={"source": "TEST_FIXTURE", "home": [], "away": []},
        starter_provider_receipts=_attested_receipts(),
        get=_get,
    )
    try:
        identity = _identity()
        req = SimpleNamespace(
            official_event_id=EVENT_ID,
            home_team="BOS",
            away_team="NYR",
            event_start_time_utc=EVENT_START,
            latest_material_update_timestamp=identity["identity_verified_at"],
            sport_specific_evidence={
                "neutral_site": False,
                "season": "20262027",
                "identity_provider": identity["identity_provider"],
                "identity_source": identity["identity_source"],
                "identity_match_sha256": identity["identity_match_sha256"],
                "identity_verified_at": identity["identity_verified_at"],
            },
        )
        package = hydrate_nhl_team_event_request_evidence(req, as_of_utc=NOW)
        assert package["status"] == "ASSEMBLED"
        assert req.sport_specific_evidence["goalie_status"] == "CONFIRMED"
        assert req.sport_specific_evidence["injury_report"]["source"] == "TEST_FIXTURE"
        assert package["probability_publishable"] is False
        assert package["can_execute"] is False
    finally:
        reset_nhl_pregame_action_seams()


def test_score_one_holds_when_assembler_has_no_server_seams(monkeypatch):
    """Registered NHL bridge must invoke assembler before scoring."""
    from types import SimpleNamespace

    from fastapi import HTTPException

    import v17.multisport_team_event_bridges as bridges
    import v17.team_event_request_runtime as host_routing
    from v17.nhl_pregame_evidence_assembler import (
        install_nhl_pregame_action_seams,
        reset_nhl_pregame_action_seams,
    )

    def _fake_capture(*_a, **_k):
        return {
            "gamecenter_source_status": "OFFICIAL_PREGAME_CAPTURED_RESEARCH_ONLY",
            "source_content_sha256": "b" * 64,
            "retrieved_at_utc": (NOW - timedelta(minutes=1)).isoformat(),
            "code": "NHL_GAMECENTER_CAPTURED",
        }

    reset_nhl_pregame_action_seams()
    install_nhl_pregame_action_seams(capture=_fake_capture, get=_get)
    monkeypatch.setattr(
        host_routing,
        "resolve_host_route",
        lambda *_args: SimpleNamespace(
            requester_host_identity="test-requester-host",
            controlling_engine_identity="V17_TEAM_EVENT_BRIDGE",
            candidate_family="NHL",
        ),
    )
    monkeypatch.setattr(bridges, "_route_contract", lambda _req: SimpleNamespace())
    monkeypatch.setattr(
        bridges.base_runtime, "_run_mandatory_scout_research", lambda _req: {}
    )
    # Scorer must not be reached when assembler HOLDs.
    monkeypatch.setitem(
        bridges.MODEL_SCORERS,
        "NHL",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("scorer invoked")),
    )
    identity = _identity()
    req = SimpleNamespace(
        sport="NHL",
        league="NHL",
        event_key=f"NHL:{EVENT_ID}",
        official_event_id=EVENT_ID,
        home_team="BOS",
        away_team="NYR",
        event_start_time_utc=EVENT_START,
        requester_host_identity="test-requester-host",
        candidate_family="NHL",
        latest_material_update_timestamp=identity["identity_verified_at"],
        sport_specific_evidence={
            "neutral_site": False,
            "season": "20262027",
            "identity_provider": identity["identity_provider"],
            "identity_source": identity["identity_source"],
            "identity_match_sha256": identity["identity_match_sha256"],
            "identity_verified_at": identity["identity_verified_at"],
        },
    )
    try:
        with pytest.raises(HTTPException) as caught:
            bridges._score_one("NHL", req, event_api=None)
        assert caught.value.status_code == 422
        assert caught.value.detail["code"] == "MODEL_INPUTS_INSUFFICIENT"
        assert "NHL_INJURY_REPORT_UNAVAILABLE" in caught.value.detail["blockers"]
        assert "NHL_STARTER_SOURCE_NOT_TRUSTED" in caught.value.detail["blockers"]
        assert caught.value.detail["can_execute"] is False
    finally:
        reset_nhl_pregame_action_seams()


def test_hydrate_resolves_discovery_canonical_identity_without_schedule_url(monkeypatch):
    """Discovery stores provider under canonical_identity_source and drops URL."""
    from types import SimpleNamespace

    from v17.nhl_pregame_evidence_assembler import (
        hydrate_nhl_team_event_request_evidence,
        install_nhl_pregame_action_seams,
        reset_nhl_pregame_action_seams,
    )

    resolved = _identity()
    resolve_calls: list[dict] = []

    def _fake_resolve(**kwargs):
        resolve_calls.append(dict(kwargs))
        return {
            "event_id": EVENT_ID,
            "event_start_time": EVENT_START.isoformat(),
            "home_team": "BOS",
            "away_team": "NYR",
            "identity_provider": resolved["identity_provider"],
            "identity_source": resolved["identity_source"],
            "identity_match_sha256": resolved["identity_match_sha256"],
            "identity_verified_at": resolved["identity_verified_at"],
            "market_features_used": False,
            "prediction_authority": False,
            "can_execute": False,
        }

    monkeypatch.setattr(
        "v17.nhl_event_identity.resolve_nhl_current_event_identity",
        _fake_resolve,
    )
    reset_nhl_pregame_action_seams()
    install_nhl_pregame_action_seams(
        trusted_providers=TRUSTED,
        attestation_key=ATTESTATION_KEY,
        injury_report={"source": "TEST_FIXTURE", "home": [], "away": []},
        starter_provider_receipts=_attested_receipts(),
        get=_get,
    )
    try:
        req = SimpleNamespace(
            official_event_id=EVENT_ID,
            home_team="BOS",
            away_team="NYR",
            event_start_time_utc=EVENT_START,
            sport_specific_evidence={
                "neutral_site": False,
                "season": "20262027",
                # Discovery-shaped fields only — no identity_source URL.
                "canonical_identity_status": "CANONICAL_RESOLVED",
                "canonical_identity_source": "NHL_PUBLIC_WEB_API",
                "canonical_identity_match_sha256": resolved["identity_match_sha256"],
                "canonical_identity_verified_at": resolved["identity_verified_at"],
            },
        )
        package = hydrate_nhl_team_event_request_evidence(req, as_of_utc=NOW)
        assert resolve_calls, "server-owned resolver must refresh incomplete discovery receipt"
        assert package["status"] == "ASSEMBLED"
        assert req.sport_specific_evidence["goalie_status"] == "CONFIRMED"
        assert package["can_execute"] is False
    finally:
        reset_nhl_pregame_action_seams()


def test_production_default_seams_hold_without_installer(monkeypatch):
    """No production installer: ContextVar defaults remain None → typed HOLD."""
    from types import SimpleNamespace

    import v17.nhl_event_identity as identity_mod
    from v17.nhl_fitted_specialist import NHLFittedSpecialistError
    from v17.nhl_pregame_evidence_assembler import (
        hydrate_nhl_team_event_request_evidence,
        reset_nhl_pregame_action_seams,
    )

    reset_nhl_pregame_action_seams()
    identity = _identity()

    def _boom(**_kwargs):
        raise identity_mod.NHLEventIdentityError("NHL_CANONICAL_IDENTITY_UNRESOLVED")

    monkeypatch.setattr(
        identity_mod, "resolve_nhl_current_event_identity", _boom
    )
    req = SimpleNamespace(
        official_event_id=EVENT_ID,
        home_team="BOS",
        away_team="NYR",
        event_start_time_utc=EVENT_START,
        sport_specific_evidence={
            "neutral_site": False,
            "season": "20262027",
            "canonical_identity_source": "NHL_PUBLIC_WEB_API",
            "canonical_identity_match_sha256": identity["identity_match_sha256"],
            "canonical_identity_verified_at": identity["identity_verified_at"],
        },
    )
    with pytest.raises(NHLFittedSpecialistError) as caught:
        hydrate_nhl_team_event_request_evidence(req, as_of_utc=NOW)
    assert caught.value.code == "MODEL_INPUTS_INSUFFICIENT"
    assert "NHL_CANONICAL_IDENTITY_UNRESOLVED" in caught.value.blockers or (
        "NHL_CANONICAL_IDENTITY_RECEIPT_MISMATCH" in caught.value.blockers
    )
    reset_nhl_pregame_action_seams()


def test_nested_receipt_for_other_clubs_does_not_bind_to_request(monkeypatch):
    """Forged nested receipt must not score a different request identity."""
    from types import SimpleNamespace

    from v17.nhl_fitted_specialist import NHLFittedSpecialistError
    from v17.nhl_pregame_evidence_assembler import (
        hydrate_nhl_team_event_request_evidence,
        install_nhl_pregame_action_seams,
        reset_nhl_pregame_action_seams,
    )

    foreign = _identity(home_team="TOR", away_team="MTL", event_id="2026029999")
    resolve_calls: list[dict] = []

    def _fake_resolve(**kwargs):
        resolve_calls.append(dict(kwargs))
        # Server resolve must use the *request* clubs, not the forged receipt.
        assert kwargs["home_team"] == "BOS"
        assert kwargs["away_team"] == "NYR"
        raise NHLFittedSpecialistError(
            "MODEL_INPUTS_INSUFFICIENT",
            ["NHL_CANONICAL_IDENTITY_RECEIPT_MISMATCH"],
            {"reason": "test-forced-resolve-hold"},
        )

    monkeypatch.setattr(
        "v17.nhl_event_identity.resolve_nhl_current_event_identity",
        _fake_resolve,
    )
    reset_nhl_pregame_action_seams()
    install_nhl_pregame_action_seams(
        trusted_providers=TRUSTED,
        attestation_key=ATTESTATION_KEY,
        injury_report={"source": "TEST_FIXTURE"},
        starter_provider_receipts=_attested_receipts(),
        get=_get,
    )
    try:
        req = SimpleNamespace(
            official_event_id=EVENT_ID,
            home_team="BOS",
            away_team="NYR",
            event_start_time_utc=EVENT_START,
            sport_specific_evidence={
                "neutral_site": False,
                "season": "20262027",
                # Syntactically complete foreign receipt — must not bind.
                "canonical_identity_receipt": foreign,
            },
        )
        with pytest.raises(NHLFittedSpecialistError) as caught:
            hydrate_nhl_team_event_request_evidence(req, as_of_utc=NOW)
        assert not resolve_calls, (
            "complete-looking foreign nested receipt must fail closed immediately"
        )
        assert caught.value.code == "MODEL_INPUTS_INSUFFICIENT"
        assert "NHL_CANONICAL_IDENTITY_RECEIPT_MISMATCH" in caught.value.blockers
        assert caught.value.detail.get("reason") == (
            "NHL_NESTED_IDENTITY_NOT_BOUND_TO_REQUEST"
        )
    finally:
        reset_nhl_pregame_action_seams()


def test_forged_digest_mismatched_gamecenter_payload_holds():
    """Digest format alone is insufficient; GameCenter club mismatch HOLDs."""
    from types import SimpleNamespace

    from v17.nhl_fitted_specialist import NHLFittedSpecialistError
    from v17.nhl_pregame_evidence_assembler import (
        hydrate_nhl_team_event_request_evidence,
        install_nhl_pregame_action_seams,
        reset_nhl_pregame_action_seams,
    )

    forged = _identity(identity_match_sha256="f" * 64)

    def bad_get(*_a, **_k):
        resp = _Response()
        payload = _payload()
        payload["homeTeam"] = {"abbrev": "TOR"}
        resp.content = json.dumps(payload).encode()
        return resp

    reset_nhl_pregame_action_seams()
    install_nhl_pregame_action_seams(
        trusted_providers=TRUSTED,
        attestation_key=ATTESTATION_KEY,
        injury_report={"source": "TEST_FIXTURE"},
        starter_provider_receipts=_attested_receipts(),
        get=bad_get,
    )
    try:
        req = SimpleNamespace(
            official_event_id=EVENT_ID,
            home_team="BOS",
            away_team="NYR",
            event_start_time_utc=EVENT_START,
            latest_material_update_timestamp=forged["identity_verified_at"],
            sport_specific_evidence={
                "neutral_site": False,
                "season": "20262027",
                "identity_provider": forged["identity_provider"],
                "identity_source": forged["identity_source"],
                "identity_match_sha256": forged["identity_match_sha256"],
                "identity_verified_at": forged["identity_verified_at"],
            },
        )
        with pytest.raises(NHLFittedSpecialistError) as caught:
            hydrate_nhl_team_event_request_evidence(req, as_of_utc=NOW)
        assert caught.value.code == "MODEL_INPUTS_INSUFFICIENT"
        assert "NHL_SOURCE_SNAPSHOT_MISSING" in caught.value.blockers or (
            "NHL_GAMECENTER_CANONICAL_IDENTITY_MISMATCH" in caught.value.blockers
        )
    finally:
        reset_nhl_pregame_action_seams()


def test_action_seams_do_not_cross_contaminate_contexts():
    """ContextVar seams installed for event A must not leak into event B."""
    import contextvars

    from v17.nhl_pregame_evidence_assembler import (
        _current_action_seams,
        install_nhl_pregame_action_seams,
        reset_nhl_pregame_action_seams,
    )

    reset_nhl_pregame_action_seams()
    seen: dict[str, object] = {}

    def worker_a() -> None:
        install_nhl_pregame_action_seams(
            injury_report={"source": "EVENT_A_ONLY"},
            attestation_key=ATTESTATION_KEY,
        )
        seen["a"] = _current_action_seams().get("injury_report")

    def worker_b() -> None:
        # Isolated context copy: no install → defaults remain None.
        seen["b"] = _current_action_seams().get("injury_report")

    contextvars.copy_context().run(worker_a)
    contextvars.copy_context().run(worker_b)

    assert seen["a"] == {"source": "EVENT_A_ONLY"}
    assert seen["b"] is None
    reset_nhl_pregame_action_seams()


def test_hydrate_rejects_complete_nested_receipt_for_different_event():
    """URL + 64-hex alone must not authorize a cross-event nested receipt."""
    from types import SimpleNamespace

    from v17.nhl_fitted_specialist import NHLFittedSpecialistError
    from v17.nhl_pregame_evidence_assembler import (
        hydrate_nhl_team_event_request_evidence,
        install_nhl_pregame_action_seams,
        reset_nhl_pregame_action_seams,
    )

    forged = _identity(
        event_id="2026029999",
        home_team="TOR",
        away_team="MTL",
        identity_source="https://api-web.nhle.com/v1/club-schedule-season/TOR/20262027",
        identity_match_sha256="f" * 64,
    )
    reset_nhl_pregame_action_seams()
    install_nhl_pregame_action_seams(
        trusted_providers=TRUSTED,
        attestation_key=ATTESTATION_KEY,
        injury_report={"source": "TEST_FIXTURE", "home": [], "away": []},
        starter_provider_receipts=_attested_receipts(),
        get=_get,
        capture=lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("capture must not run for unbound nested identity")
        ),
    )
    try:
        req = SimpleNamespace(
            official_event_id=EVENT_ID,
            home_team="BOS",
            away_team="NYR",
            event_start_time_utc=EVENT_START,
            sport_specific_evidence={
                "neutral_site": False,
                "season": "20262027",
                "canonical_identity_receipt": forged,
            },
        )
        with pytest.raises(NHLFittedSpecialistError) as caught:
            hydrate_nhl_team_event_request_evidence(req, as_of_utc=NOW)
        assert caught.value.code == "MODEL_INPUTS_INSUFFICIENT"
        assert "NHL_CANONICAL_IDENTITY_RECEIPT_MISMATCH" in caught.value.blockers
        assert caught.value.detail.get("reason") == (
            "NHL_NESTED_IDENTITY_NOT_BOUND_TO_REQUEST"
        )
    finally:
        reset_nhl_pregame_action_seams()


def test_gamecenter_rejects_forged_digest_and_mismatched_team_start():
    """Downstream GameCenter still rejects forged digest / team / start drift."""
    from v17.nhl_pregame_gamecenter_capture import capture_nhl_pregame_gamecenter

    forged_digest = _identity(identity_match_sha256="c" * 64)
    wrong_home = _identity(home_team="TOR")
    wrong_start = _identity(
        event_start_time=(EVENT_START + timedelta(hours=3)).isoformat()
    )

    ok_digest = capture_nhl_pregame_gamecenter(
        EVENT_ID, resolved_identity=forged_digest, as_of_utc=NOW, get=_get
    )
    assert ok_digest["gamecenter_source_status"] == (
        "OFFICIAL_PREGAME_CAPTURED_RESEARCH_ONLY"
    )
    assert ok_digest["probability_publishable"] is False
    assert ok_digest["can_execute"] is False

    mismatch_home = capture_nhl_pregame_gamecenter(
        EVENT_ID, resolved_identity=wrong_home, as_of_utc=NOW, get=_get
    )
    assert mismatch_home["code"] == "NHL_GAMECENTER_CANONICAL_IDENTITY_MISMATCH"

    mismatch_start = capture_nhl_pregame_gamecenter(
        EVENT_ID, resolved_identity=wrong_start, as_of_utc=NOW, get=_get
    )
    assert mismatch_start["code"] == "NHL_GAMECENTER_START_TIME_MISMATCH"


def test_seams_cannot_authorize_another_event_starters():
    """Attested starter receipts for Event A must HOLD when scoring Event B."""
    from types import SimpleNamespace

    from v17.nhl_fitted_specialist import NHLFittedSpecialistError
    from v17.nhl_pregame_evidence_assembler import (
        hydrate_nhl_team_event_request_evidence,
        install_nhl_pregame_action_seams,
        reset_nhl_pregame_action_seams,
    )

    other_event = "2026020888"
    other_start = EVENT_START + timedelta(hours=1)
    other_now = NOW

    def _other_payload():
        return {
            "id": int(other_event),
            "gameState": "FUT",
            "startTimeUTC": other_start.isoformat(),
            "homeTeam": {"abbrev": "TOR"},
            "awayTeam": {"abbrev": "MTL"},
        }

    class _OtherResponse:
        status_code = 200

        def __init__(self):
            self.url = f"https://api-web.nhle.com/v1/gamecenter/{other_event}/boxscore"
            self.content = json.dumps(_other_payload()).encode()

    def _other_get(*_a, **_k):
        return _OtherResponse()

    def _other_capture(event_id, *, resolved_identity, as_of_utc, get=_other_get):
        from v17.nhl_pregame_gamecenter_capture import capture_nhl_pregame_gamecenter

        return capture_nhl_pregame_gamecenter(
            event_id,
            resolved_identity=resolved_identity,
            as_of_utc=as_of_utc,
            get=get,
        )

    reset_nhl_pregame_action_seams()
    install_nhl_pregame_action_seams(
        trusted_providers=TRUSTED,
        attestation_key=ATTESTATION_KEY,
        injury_report={"source": "TEST_FIXTURE", "home": [], "away": []},
        starter_provider_receipts=_attested_receipts(),
        get=_other_get,
        capture=_other_capture,
    )
    try:
        other_identity = {
            "event_id": other_event,
            "home_team": "TOR",
            "away_team": "MTL",
            "event_start_time": other_start.isoformat(),
            "identity_provider": "NHL_PUBLIC_WEB_API",
            "identity_source": (
                "https://api-web.nhle.com/v1/club-schedule-season/TOR/20262027"
            ),
            "identity_match_sha256": "d" * 64,
            "identity_verified_at": (other_now - timedelta(minutes=2)).isoformat(),
            "neutral_site": False,
            "season": "20262027",
            "market_features_used": False,
            "prediction_authority": False,
            "can_execute": False,
        }
        req = SimpleNamespace(
            official_event_id=other_event,
            home_team="TOR",
            away_team="MTL",
            event_start_time_utc=other_start,
            latest_material_update_timestamp=other_identity["identity_verified_at"],
            sport_specific_evidence={
                "neutral_site": False,
                "season": "20262027",
                "identity_provider": other_identity["identity_provider"],
                "identity_source": other_identity["identity_source"],
                "identity_match_sha256": other_identity["identity_match_sha256"],
                "identity_verified_at": other_identity["identity_verified_at"],
            },
        )
        with pytest.raises(NHLFittedSpecialistError) as caught:
            hydrate_nhl_team_event_request_evidence(req, as_of_utc=other_now)
        assert caught.value.code == "MODEL_INPUTS_INSUFFICIENT"
        assert "NHL_STARTER_EVENT_IDENTITY_MISMATCH" in caught.value.blockers
    finally:
        reset_nhl_pregame_action_seams()


def test_default_action_seams_are_fail_closed_plumbing_only():
    """No production installer ships; unset seams must HOLD before scoring."""
    from types import SimpleNamespace

    from v17.nhl_fitted_specialist import NHLFittedSpecialistError
    from v17.nhl_pregame_evidence_assembler import (
        hydrate_nhl_team_event_request_evidence,
        reset_nhl_pregame_action_seams,
    )

    reset_nhl_pregame_action_seams()
    identity = _identity()
    req = SimpleNamespace(
        official_event_id=EVENT_ID,
        home_team="BOS",
        away_team="NYR",
        event_start_time_utc=EVENT_START,
        latest_material_update_timestamp=identity["identity_verified_at"],
        sport_specific_evidence={
            "neutral_site": False,
            "season": "20262027",
            "identity_provider": identity["identity_provider"],
            "identity_source": identity["identity_source"],
            "identity_match_sha256": identity["identity_match_sha256"],
            "identity_verified_at": identity["identity_verified_at"],
        },
    )
    with pytest.raises(NHLFittedSpecialistError) as caught:
        hydrate_nhl_team_event_request_evidence(req, as_of_utc=NOW)
    assert caught.value.code == "MODEL_INPUTS_INSUFFICIENT"
    assert "NHL_INJURY_REPORT_UNAVAILABLE" in caught.value.blockers
    assert "NHL_STARTER_SOURCE_NOT_TRUSTED" in caught.value.blockers


def test_package_g_action_seams_scope_resets_contextvar_on_exception():
    from v17.nhl_pregame_evidence_assembler import (
        _current_action_seams,
        nhl_pregame_action_seams_scope,
        reset_nhl_pregame_action_seams,
    )

    reset_nhl_pregame_action_seams()
    assert _current_action_seams()["injury_report"] is None
    with pytest.raises(RuntimeError, match="boom"):
        with nhl_pregame_action_seams_scope(injury_report={"source": "SCOPED"}):
            assert _current_action_seams()["injury_report"] == {"source": "SCOPED"}
            raise RuntimeError("boom")
    assert _current_action_seams()["injury_report"] is None


def test_package_g_nested_identity_rejects_forbidden_governance_flags():
    from types import SimpleNamespace

    from v17.nhl_fitted_specialist import NHLFittedSpecialistError
    from v17.nhl_pregame_evidence_assembler import (
        hydrate_nhl_team_event_request_evidence,
        nhl_pregame_action_seams_scope,
    )

    bad_receipt = _identity(can_execute=True)
    req = SimpleNamespace(
        official_event_id=EVENT_ID,
        home_team="BOS",
        away_team="NYR",
        event_start_time_utc=EVENT_START,
        sport_specific_evidence={
            "neutral_site": False,
            "season": "20262027",
            "canonical_identity_receipt": bad_receipt,
        },
    )
    with nhl_pregame_action_seams_scope(
        trusted_providers=TRUSTED,
        attestation_key=ATTESTATION_KEY,
        injury_report={"source": "TEST_FIXTURE", "home": [], "away": []},
        starter_provider_receipts=_attested_receipts(),
    ):
        with pytest.raises(NHLFittedSpecialistError) as caught:
            hydrate_nhl_team_event_request_evidence(req, as_of_utc=NOW)
        assert "NHL_CANONICAL_IDENTITY_RECEIPT_MISMATCH" in caught.value.blockers
        assert caught.value.detail.get("reason") == "NHL_NESTED_IDENTITY_FORBIDDEN_GOVERNANCE_FLAG"


def test_package_g_strict_decision_time_artifact_availability_no_5min_skew():
    from v17.nhl_fitted_specialist import NHLFittedSpecialistError, load_nhl_fitted_candidate

    class _FakeExec:
        def __init__(self, data):
            self.data = data

    class _FakeTable:
        def __init__(self, rows):
            self._rows = rows
        def select(self, *_a, **_k): return self
        def eq(self, *_a, **_k): return self
        def order(self, *_a, **_k): return self
        def limit(self, *_a, **_k): return self
        def execute(self): return _FakeExec(self._rows)

    class _FakeClient:
        def __init__(self, rows):
            self._rows = rows
        def table(self, _name):
            return _FakeTable(self._rows)

    # Candidate created 1 second AFTER decision_as_of MUST be rejected (strict created_at <= as_of)
    future_row = {"created_at": (NOW + timedelta(seconds=1)).isoformat()}
    with pytest.raises(NHLFittedSpecialistError) as caught:
        load_nhl_fitted_candidate(_FakeClient([future_row]), as_of_utc=NOW)
    assert "NHL_FITTED_ARTIFACT_NOT_AVAILABLE_AS_OF" in caught.value.blockers
