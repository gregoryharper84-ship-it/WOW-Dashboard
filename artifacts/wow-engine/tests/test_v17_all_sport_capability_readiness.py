from pathlib import Path

from v17.all_sport_capability_readiness import (
    _readiness,
    install_all_sport_capability_readiness,
)
from v17.team_event_capability_manifest import EXPECTED_TEAM_EVENT_SPORTS
import v17.team_event_bridge_runtime as bridge_runtime


REQUEST_DEPENDENT = {"WNBA", "NHL", "SOCCER", "TENNIS", "MMA"}


def _health(*, registered=True, scorer=True, artifact=True, certification="CERTIFIED", **extra):
    return {
        "registered": registered,
        "scorer_resolvable": scorer,
        "model_artifact_present": artifact,
        "certification_status": certification,
        **extra,
    }


def test_mlb_autonomous_readiness_requires_all_core_dependencies():
    row = _readiness("MLB", _health())
    assert row["model_capability_ready"] is True
    assert row["request_scoring_path_ready"] is True
    assert row["readiness_blockers"] == []
    assert row["calibration_mode"] == "BRIDGE_OWNED"
    assert row["calibration_dependency_satisfied"] is True
    assert row["hydration_dependency_satisfied"] is True
    assert row["can_execute"] is False


def test_multisport_certification_does_not_overstate_autonomous_readiness():
    for sport in REQUEST_DEPENDENT:
        row = _readiness(sport, _health())
        assert row["request_scoring_path_ready"] is True
        assert row["model_capability_ready"] is False
        assert row["operational_readiness_status"] == "CERTIFIED_REQUEST_DEPENDENT"
        assert row["operational_certification_status"] == "CERTIFIED_DEPENDENCIES_UNBOUND"
        assert "SERVER_CALIBRATION_ARTIFACT_NOT_BOUND" in row["readiness_blockers"]
        assert "BACKEND_SPORT_EVIDENCE_HYDRATOR_NOT_BOUND" in row["readiness_blockers"]
        assert row["calibration_dependency_satisfied"] is False
        assert row["hydration_dependency_satisfied"] is False
        assert row["request_evidence_injection_supported"] is True
        assert row["market_probability_substitution_allowed"] is False
        assert row["generic_reasoning_substitution_allowed"] is False
        assert row["can_execute"] is False


def test_unregistered_sports_are_truthfully_unavailable_not_fake_ready():
    for sport in {"NBA", "NCAAF", "NCAAB", "PGA", "BOXING"}:
        row = _readiness(
            sport,
            _health(
                registered=False,
                scorer=False,
                artifact=False,
                certification="NOT_CERTIFIED",
            ),
        )
        assert row["model_capability_ready"] is False
        assert row["request_scoring_path_ready"] is False
        assert row["operational_readiness_status"] == "UNAVAILABLE"
        assert "TEAM_EVENT_BRIDGE_NOT_REGISTERED" in row["readiness_blockers"]
        assert "TEAM_EVENT_CERTIFICATION_NOT_ACTIVE" in row["readiness_blockers"]
        assert row["can_execute"] is False


def test_nfl_stays_fail_closed_until_live_champion_is_proven():
    row = _readiness(
        "NFL",
        _health(certification="CANDIDATE_REGISTERED_UNCERTIFIED"),
    )
    assert row["model_capability_ready"] is False
    assert row["request_scoring_path_ready"] is False
    assert "NFL_ACTIVE_PROMOTED_CHAMPION_NOT_PROVEN" in row["readiness_blockers"]
    assert row["calibration_mode"] == "BRIDGE_OWNED_CHAMPION"
    assert row["can_execute"] is False


def test_nfl_live_champion_can_prove_operational_readiness_without_static_promotion():
    row = _readiness(
        "NFL",
        _health(
            certification="CANDIDATE_REGISTERED_UNCERTIFIED",
            runtime_artifact_certification_status="PASS",
            runtime_artifact_certification_code="NFL_ACTIVE_PROMOTED_CHAMPION_PROVEN",
            runtime_model_artifact_version="NFL_EVENT_LOGREG_PLATT_V1_TEST",
            runtime_calibration_version="NFL_PLATT_TIME_SPLIT_V1_TEST",
            runtime_calibration_training_n=285,
        ),
    )
    assert row["certification_identity_status"] == "CANDIDATE_REGISTERED_UNCERTIFIED"
    assert row["runtime_artifact_certification_status"] == "PASS"
    assert row["operational_certification_status"] == "CERTIFIED_OPERATIONAL"
    assert row["operational_readiness_status"] == "READY"
    assert row["model_capability_ready"] is True
    assert row["request_scoring_path_ready"] is True
    assert row["calibration_dependency_satisfied"] is True
    assert row["hydration_dependency_satisfied"] is True
    assert row["readiness_blockers"] == []
    assert row["can_execute"] is False


def test_all_cataloged_sports_have_readiness_contract_and_never_execute():
    shapes = set()
    for sport in EXPECTED_TEAM_EVENT_SPORTS:
        row = _readiness(
            sport,
            _health(
                registered=(sport in {"MLB", "NFL", *REQUEST_DEPENDENT}),
                scorer=(sport in {"MLB", "NFL", *REQUEST_DEPENDENT}),
                artifact=(sport in {"MLB", "NFL", *REQUEST_DEPENDENT}),
                certification=(
                    "CERTIFIED"
                    if sport in {"MLB", *REQUEST_DEPENDENT}
                    else "CANDIDATE_REGISTERED_UNCERTIFIED"
                    if sport == "NFL"
                    else "NOT_CERTIFIED"
                ),
            ),
        )
        shapes.add(tuple(sorted(row)))
        assert row["global_terminal_authority"] == "V17_TERMINAL_REDUCER"
        assert row["can_execute"] is False
        if row["readiness_blockers"]:
            assert row["model_capability_ready"] is False
    assert len(shapes) == 1


def test_canonical_action_contract_exposes_sport_specific_evidence():
    root = Path(__file__).resolve().parents[1]
    schema = (root / "v17" / "openapi.wow-betting-engine.v17.yaml").read_text()
    team_event = schema.split("    TeamEventRequest:", 1)[1]
    assert "sport_specific_evidence:" in team_event
    assert "additionalProperties: true" in team_event


def _install_isolated_overlay(monkeypatch):
    """Do not stack health/parity overlays or leak installer bookkeeping."""
    import v17.team_event_sport_parity as parity

    monkeypatch.setattr(
        bridge_runtime, "team_event_bridge_health", bridge_runtime.team_event_bridge_health
    )
    monkeypatch.setattr(parity, "_state_for", parity._state_for)
    monkeypatch.setattr(
        bridge_runtime, "_v17_all_sport_capability_readiness_installed",
        getattr(bridge_runtime, "_v17_all_sport_capability_readiness_installed", False),
        raising=False,
    )
    monkeypatch.setattr(
        bridge_runtime, "_v17_all_sport_capability_readiness_original_health",
        getattr(bridge_runtime, "_v17_all_sport_capability_readiness_original_health", None),
        raising=False,
    )
    install_all_sport_capability_readiness()
    health = bridge_runtime.team_event_bridge_health
    parity_state = parity._state_for
    assert install_all_sport_capability_readiness()["status"] == "ALREADY_INSTALLED"
    assert bridge_runtime.team_event_bridge_health is health
    assert parity._state_for is parity_state


def test_readiness_overlay_preserves_nba_hydration_blocker(monkeypatch):
    """Bridge-native HOLDs must survive the capability readiness overlay."""
    from v17.nba_server_hydration_install import reset_nba_hydration_install_state

    reset_nba_hydration_install_state()
    monkeypatch.delenv("WOW_NBA_SCOREBOARD_CAPTURE_AUTHORIZED", raising=False)
    monkeypatch.setattr(
        bridge_runtime,
        "TEAM_EVENT_BRIDGES",
        dict(bridge_runtime.TEAM_EVENT_BRIDGES),
    )
    _install_isolated_overlay(monkeypatch)
    assert bridge_runtime._register_nba_bridge_if_available() is True
    nba = bridge_runtime.team_event_bridge_health()["NBA"]
    assert nba["registered"] is True
    assert nba["status"] == "BLOCKED"
    assert nba["request_scoring_path_ready"] is False
    assert "NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE" in nba["readiness_blockers"]
    assert "TEAM_EVENT_CERTIFICATION_NOT_ACTIVE" in nba["readiness_blockers"]
    assert nba["can_execute"] is False


def test_readiness_overlay_never_marks_unauthorized_nba_producer_ready(monkeypatch):
    """An authorized producer alone never clears the certification gate."""
    from types import SimpleNamespace
    import v17.nba_server_hydration_install as install_mod

    install_mod.reset_nba_hydration_install_state()
    monkeypatch.setenv(install_mod.AUTHORIZATION_ENV, "true")
    monkeypatch.delenv("WOW_NBA_PERSONNEL_CAPTURE_AUTHORIZED", raising=False)
    monkeypatch.setattr(install_mod, "hydrate_nba_features", lambda *a, **k: "hydrated")
    monkeypatch.setattr(
        bridge_runtime, "TEAM_EVENT_BRIDGES", dict(bridge_runtime.TEAM_EVENT_BRIDGES)
    )
    _install_isolated_overlay(monkeypatch)
    assert bridge_runtime._register_nba_bridge_if_available() is True
    install_mod.install_nba_server_hydration(SimpleNamespace(), db_client_fn=lambda: object())
    try:
        nba = bridge_runtime.team_event_bridge_health()["NBA"]
        assert nba["nba_hydration_producer"]["available"] is True
        assert "NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE" not in nba["readiness_blockers"]
        assert nba["request_scoring_path_ready"] is False
        assert "TEAM_EVENT_CERTIFICATION_NOT_ACTIVE" in nba["readiness_blockers"]
        assert nba["can_execute"] is False
    finally:
        install_mod.reset_nba_hydration_install_state()


def test_installed_health_to_parity_keeps_request_dependent_certification(monkeypatch):
    """Parity must not re-merge overlay blockers into a false REGISTERED_NOT_READY."""
    import v17.team_event_sport_parity as parity

    _install_isolated_overlay(monkeypatch)

    # Synthetic certified request-dependent health already annotated by overlay.
    overlaid = {
        **_health(),
        "readiness_contract_version": "V17_TEAM_EVENT_OPERATIONAL_READINESS_V1",
        "request_scoring_path_ready": True,
        "model_capability_ready": False,
        "operational_readiness_status": "CERTIFIED_REQUEST_DEPENDENT",
        "operational_certification_status": "CERTIFIED_DEPENDENCIES_UNBOUND",
        "certification_identity_status": "CERTIFIED",
        "runtime_artifact_certification_status": "NOT_APPLICABLE",
        "readiness_blockers": [
            "SERVER_CALIBRATION_ARTIFACT_NOT_BOUND",
            "BACKEND_SPORT_EVIDENCE_HYDRATOR_NOT_BOUND",
        ],
        "calibration_dependency_satisfied": False,
        "hydration_dependency_satisfied": False,
        "calibration_mode": "REQUEST_SUPPLIED_CERTIFIED_ARTIFACT",
        "request_evidence_injection_supported": True,
    }
    state = parity._state_for("WNBA", overlaid)
    assert state["request_scoring_path_ready"] is True
    assert state["operational_readiness_status"] == "CERTIFIED_REQUEST_DEPENDENT"
    assert state["model_capability_ready"] is False
    assert "SERVER_CALIBRATION_ARTIFACT_NOT_BOUND" in state["readiness_blockers"]
    assert state["can_execute"] is False


def test_ncaaf_runtime_artifact_probe_can_prove_readiness_without_static_promotion():
    row = _readiness(
        "NCAAF",
        _health(
            certification="CANDIDATE_REGISTERED_UNCERTIFIED",
            certification_id=None,
            runtime_artifact_certification_status="PASS",
            runtime_artifact_certification_code="NCAAF_CERTIFIED_ARTIFACT_AND_CALIBRATOR_PROVEN",
            runtime_model_artifact_version="NCAAF_LOGISTIC_V1-TEST",
            runtime_calibration_version="NCAAF_CAL-TEST",
            runtime_calibration_training_n=60,
            fitted_implementation_present=True,
            artifact_presence_policy="RUNTIME_PROBE_REQUIRED",
        ),
    )
    assert row["certification_identity_status"] == "CANDIDATE_REGISTERED_UNCERTIFIED"
    assert row["runtime_artifact_certification_status"] == "PASS"
    assert row["model_capability_ready"] is True
    assert row["request_scoring_path_ready"] is True
    assert row["readiness_blockers"] == []
    assert row["calibration_dependency_satisfied"] is True
    assert row["hydration_dependency_satisfied"] is True
    assert row["hydration_mode"] == "SERVER_CANONICAL_NCAAF_SNAPSHOT_HANDOFF"
    assert row["calibration_mode"] == "SERVER_STATIC_CALIBRATOR_DYNAMIC_BOUND_PENDING"
    assert row["can_execute"] is False


def test_ncaaf_missing_runtime_artifact_keeps_typed_blockers():
    row = _readiness(
        "NCAAF",
        _health(
            artifact=False,
            certification="CANDIDATE_REGISTERED_UNCERTIFIED",
            runtime_artifact_certification_status="UNPROVEN",
            runtime_artifact_certification_code="NCAAF_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND",
            fitted_implementation_present=True,
            artifact_presence_policy="RUNTIME_PROBE_REQUIRED",
        ),
    )
    assert row["model_capability_ready"] is False
    assert row["request_scoring_path_ready"] is False
    assert "TEAM_EVENT_MODEL_ARTIFACT_NOT_RESOLVABLE" in row["readiness_blockers"]
    assert "TEAM_EVENT_CERTIFICATION_NOT_ACTIVE" in row["readiness_blockers"]
    assert "NCAAF_CERTIFIED_ARTIFACT_AND_CALIBRATOR_NOT_PROVEN" in row["readiness_blockers"]
    assert row["fitted_implementation_present"] is True
    assert row["can_execute"] is False


def test_ncaaf_runtime_probe_fails_closed_without_database(monkeypatch):
    from v17 import all_sport_capability_readiness as readiness

    monkeypatch.setattr(
        readiness,
        "_runtime_db_client",
        lambda: (_ for _ in ()).throw(RuntimeError("TEAM_EVENT_READINESS_DB_CLIENT_UNAVAILABLE")),
    )
    probe = readiness._ncaaf_runtime_artifact_probe()
    assert probe["runtime_artifact_certification_status"] == "UNPROVEN"
    assert probe["runtime_model_artifact_version"] is None
    assert probe["can_execute"] is False
