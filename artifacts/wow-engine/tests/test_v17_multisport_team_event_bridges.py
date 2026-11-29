from __future__ import annotations

from copy import deepcopy

from fastapi import HTTPException

import pytest

import v17.multisport_team_event_bridges as multisport_bridges
import v17.team_event_bridge_runtime as bridge_runtime
import team_event_request_runtime as batch_runtime
import v17.team_event_request_runtime as base_runtime
from v17.llp_governed_package_scoring import PASS, validate_governed_scoring_package
from v17.multisport_team_event_governance import MODEL_QUALIFIED_HOLD, reduce_multisport_team_event
from v17.multisport_team_event_models import (
    MODEL_SPECS,
    ModelInputsInsufficient,
    score_mma_team_event,
    score_nhl_team_event,
    score_soccer_team_event,
    score_tennis_team_event,
    score_wnba_team_event,
)
from v17.team_event_capability_manifest import CERTIFIED_TEAM_EVENT_SPORTS
from v17.team_event_official_publication_guard import evaluate_team_event_official_publication
from v17.team_event_model_registry_audit import (
    CANDIDATE_REGISTERED_UNCERTIFIED,
    certification_state,
)
from v17.team_event_request_runtime import TeamEventRequest


FUTURE_START = "2026-12-31T20:00:00Z"
LATEST_UPDATE = "2026-09-18T12:00:00Z"
CALIBRATION_FIT_END = "2026-09-17T23:59:59Z"


def _calibration_artifact(sport: str) -> dict:
    spec = MODEL_SPECS[sport]
    common = {
        "sport": sport,
        "model_family": spec["model_family"],
        "model_version": spec["model_version"],
        "calibration_method": "PLATT_TIME_SPLIT_V1",
        "calibration_version": f"{sport.lower()}-cal-v1",
        "training_n": 120,
        "brier_score": 0.19,
        "calibration_error": 0.035,
        "source_data_hash": "a" * 64,
        "split_hash": "b" * 64,
        "fit_end": CALIBRATION_FIT_END,
        "health_status": "PASS",
        "certification_status": "PASS",
    }
    if sport == "SOCCER":
        return {
            **common,
            "artifact_type": "MULTICLASS_PLATT_CALIBRATOR",
            "outcomes": {
                "HOME": {"platt_a": 1.04, "platt_b": -0.02, "residual_quantile_90": 0.10},
                "DRAW": {"platt_a": 0.98, "platt_b": 0.01, "residual_quantile_90": 0.09},
                "AWAY": {"platt_a": 1.02, "platt_b": 0.00, "residual_quantile_90": 0.10},
            },
        }
    return {
        **common,
        "artifact_type": "BINARY_PLATT_CALIBRATOR",
        "platt_a": 1.03,
        "platt_b": -0.01,
        "residual_quantile_90": 0.085,
    }


def _base_evidence(sport: str) -> dict:
    calibration_artifact = _calibration_artifact(sport)
    if sport == "WNBA":
        return {
            "injury_report": {"status": "CURRENT"},
            "expected_starters_rotation": "CONFIRMED",
            "rest_back_to_back": "RESTED",
            "home_win_pct": 0.70,
            "away_win_pct": 0.50,
            "home_elo": 1580,
            "away_elo": 1510,
            "sample_size": 24,
            "status_freshness_hours": 0.5,
            "calibration_artifact": calibration_artifact,
        }
    if sport == "NHL":
        return {
            "goalie_status": "CONFIRMED",
            "injury_report": {"status": "CURRENT"},
            "rest_travel": "NORMAL",
            "home_elo": 1575,
            "away_elo": 1510,
            "home_goalie_sv_pct": 0.918,
            "away_goalie_sv_pct": 0.907,
            "home_pp_pct": 0.245,
            "away_pk_pct": 0.795,
            "sample_size": 20,
            "status_freshness_hours": 0.5,
            "calibration_artifact": calibration_artifact,
        }
    if sport == "SOCCER":
        return {
            "starting_xi_status": "CONFIRMED",
            "injury_report": {"status": "CURRENT"},
            "competition_rules": "REGULATION_1X2",
            "home_draw_away_outcome_space": "HOME_DRAW_AWAY",
            "home_xg_per_game": 1.85,
            "away_xg_per_game": 1.10,
            "sample_size": 12,
            "status_freshness_hours": 0.5,
            "calibration_artifact": calibration_artifact,
        }
    if sport == "TENNIS":
        return {
            "surface": "HARD",
            "retirement_settlement_rules": "BOOK_RULES_CAPTURED",
            "participant_status": "ACTIVE",
            "tournament_round": "R32",
            "surface_adjusted_form": 0.64,
            "sample_size": 15,
            "status_freshness_hours": 0.5,
            "calibration_artifact": calibration_artifact,
        }
    if sport == "MMA":
        return {
            "weight_class": "LIGHTWEIGHT",
            "scheduled_rounds": 3,
            "participant_status": "ACTIVE",
            "weigh_in_status": "OFFICIAL",
            "no_contest_draw_outcome_space": "FIGHTER_A_FIGHTER_B_DRAW_NC",
            "fight_history": [
                {"fighter_a": "Alpha", "fighter_b": "X", "winner": "Alpha"},
                {"fighter_a": "Alpha", "fighter_b": "Y", "winner": "Y"},
                {"fighter_a": "Alpha", "fighter_b": "Z", "winner": "Alpha"},
                {"fighter_a": "Beta", "fighter_b": "X", "winner": "Beta"},
                {"fighter_a": "Beta", "fighter_b": "Y", "winner": "Beta"},
                {"fighter_a": "Beta", "fighter_b": "Z", "winner": "Z"},
            ],
            "status_freshness_hours": 0.5,
            "calibration_artifact": calibration_artifact,
        }
    raise AssertionError(sport)


def _req(sport: str, *, evidence: dict | None = None, market_prior: dict | None = None) -> TeamEventRequest:
    return TeamEventRequest(
        requester_host_identity="WOW_BETTING_ENGINE",
        research_run_id=f"test-{sport.lower()}",
        requested_slate_date="2026-12-31",
        requested_timezone="UTC",
        scan_stage="PREGAME",
        candidate_family=("MATCH_WINNER" if sport == "TENNIS" else "FIGHT_WINNER" if sport == "MMA" else "OUTRIGHT_WINNER"),
        decision_intent="WINNER",
        event_key=f"{sport}:alpha-beta",
        official_event_id=f"official-{sport.lower()}-1",
        event_start_time_utc=FUTURE_START,
        sport=sport,
        league=("ATP" if sport == "TENNIS" else "UFC" if sport == "MMA" else "MLS" if sport == "SOCCER" else sport),
        market_family="OUTRIGHT_WINNER",
        settlement_basis="OFFICIAL_FINAL_RESULT",
        home_team="Alpha",
        away_team="Beta",
        source_snapshot_id=f"snapshot-{sport.lower()}-1",
        latest_material_update_timestamp=LATEST_UPDATE,
        market_prior=market_prior,
        sport_specific_evidence=deepcopy(evidence or _base_evidence(sport)),
    )


def test_wnba_probability_is_market_independent():
    request_a = _req("WNBA", market_prior={"home_implied_probability": 0.90})
    request_b = _req("WNBA", market_prior={"home_implied_probability": 0.20})
    result_a = score_wnba_team_event(request_a)
    result_b = score_wnba_team_event(request_b)

    assert result_a["raw_model_probability"] == result_b["raw_model_probability"]
    assert result_a["market_probability_used_as_model"] is False
    assert result_a["generic_reasoning_used_as_model"] is False
    assert result_a["can_execute"] is False


def test_nhl_model_is_deterministic_and_binary_raw_probabilities_sum_to_one():
    request = _req("NHL")
    first = score_nhl_team_event(request)
    second = score_nhl_team_event(request)
    assert first["raw_model_probability"] == second["raw_model_probability"]
    assert first["simulation_count"] == 5000
    assert first["raw_home_probability"] + first["raw_away_probability"] == pytest.approx(1.0)


def test_soccer_preserves_three_state_raw_1x2_outcome_space():
    result = score_soccer_team_event(_req("SOCCER"))
    assert result["raw_draw_probability"] > 0.0
    assert result["raw_home_probability"] + result["raw_draw_probability"] + result["raw_away_probability"] == pytest.approx(1.0, abs=1e-6)
    assert result["outcome_space"] == "HOME_DRAW_AWAY_1X2"


def test_tennis_surface_specialist_returns_raw_sporting_probability():
    result = score_tennis_team_event(_req("TENNIS"))
    assert result["model_components"]["surface_adjusted_form"] == pytest.approx(0.64)
    assert result["outcome_space"] == "PLAYER_A_PLAYER_B_MATCH_WINNER"


def test_mma_fits_internal_elo_from_fight_history_and_never_uses_market_probability():
    result = score_mma_team_event(_req("MMA", market_prior={"home_implied_probability": 0.99}))
    assert result["mma_elo_fit"]["home_fights_in_ledger"] >= 3
    assert result["mma_elo_fit"]["away_fights_in_ledger"] >= 3
    assert result["market_probability_used_as_model"] is False
    assert result["generic_reasoning_used_as_model"] is False


def test_mma_without_history_is_inputs_insufficient_not_model_unavailable():
    evidence = _base_evidence("MMA")
    evidence.pop("fight_history")
    with pytest.raises(ModelInputsInsufficient) as exc:
        score_mma_team_event(_req("MMA", evidence=evidence))
    assert exc.value.code == "MODEL_INPUTS_INSUFFICIENT"
    assert "fight_history" in exc.value.missing_fields


def test_history_backed_calibration_replaces_provisional_bounds_and_validates_package():
    request = _req("WNBA")
    raw = score_wnba_team_event(request)
    calibrated = multisport_bridges._apply_governed_calibration(request, raw)
    assert calibrated["calibration_history_present"] is True
    assert calibrated["calibration_artifact_certified"] is True
    assert calibrated["calibration_training_n"] == 120
    assert calibrated["calibration_method"] == "PLATT_TIME_SPLIT_V1"
    assert len(calibrated["calibration_artifact_fingerprint"]) == 64
    assert calibrated["calibrated_lower_bound"] < calibrated["calibrated_probability"]
    assert validate_governed_scoring_package(calibrated).status == PASS


def test_soccer_history_backed_calibration_preserves_three_state_sum():
    request = _req("SOCCER")
    calibrated = multisport_bridges._apply_governed_calibration(
        request, score_soccer_team_event(request)
    )
    states = calibrated["three_state_1x2"]
    assert states["home"] + states["draw"] + states["away"] == pytest.approx(1.0, abs=2e-6)
    assert calibrated["calibration_history_present"] is True
    assert validate_governed_scoring_package(calibrated).status == PASS


def test_exact_runtime_registration_remains_uncertified_without_fitted_artifact_receipt():
    previous_registry = dict(bridge_runtime.TEAM_EVENT_BRIDGES)
    previous_installed = multisport_bridges._INSTALLED
    try:
        multisport_bridges._INSTALLED = False
        for sport in multisport_bridges.BRIDGE_SCORERS:
            bridge_runtime.TEAM_EVENT_BRIDGES.pop(sport, None)

        receipt = multisport_bridges.install_multisport_team_event_bridges()
        assert receipt["status"] == "INSTALLED"
        assert receipt["calibration_required"] is True
        assert receipt["can_execute"] is False
        assert set(receipt["registered_sports"]) == {"WNBA", "NHL", "SOCCER", "TENNIS", "MMA"}

        health = bridge_runtime.team_event_bridge_health()
        for sport in ("WNBA", "NHL", "SOCCER", "TENNIS", "MMA"):
            status, certification_id = certification_state(sport, registered=True)
            assert status == CANDIDATE_REGISTERED_UNCERTIFIED
            assert certification_id is None
            assert health[sport]["registered_capability"] is True
            assert health[sport]["certification_status"] == CANDIDATE_REGISTERED_UNCERTIFIED
            assert health[sport]["certification_id"] is None
            assert health[sport]["scorer_resolvable"] is True
            assert health[sport]["model_artifact_present"] is False
            assert health[sport]["can_execute"] is False
            assert sport not in CERTIFIED_TEAM_EVENT_SPORTS
    finally:
        bridge_runtime.TEAM_EVENT_BRIDGES.clear()
        bridge_runtime.TEAM_EVENT_BRIDGES.update(previous_registry)
        multisport_bridges._INSTALLED = previous_installed


def test_governance_requires_fitted_artifact_certification_not_registration_plus_calibration():
    previous_registry = dict(bridge_runtime.TEAM_EVENT_BRIDGES)
    previous_installed = multisport_bridges._INSTALLED
    try:
        multisport_bridges._INSTALLED = False
        for sport in multisport_bridges.BRIDGE_SCORERS:
            bridge_runtime.TEAM_EVENT_BRIDGES.pop(sport, None)

        request = _req("WNBA")
        raw = score_wnba_team_event(request)
        before = reduce_multisport_team_event(request, raw)
        assert before["status"] == "HOLD"
        assert "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED" in before["blockers"]
        assert "CALIBRATION_HISTORY_NOT_PROVEN" in before["blockers"]

        multisport_bridges.install_multisport_team_event_bridges()
        still_uncalibrated = reduce_multisport_team_event(request, raw)
        assert still_uncalibrated["status"] == "HOLD"
        assert "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED" in still_uncalibrated["blockers"]
        assert "CALIBRATION_HISTORY_NOT_PROVEN" in still_uncalibrated["blockers"]

        calibrated = multisport_bridges._apply_governed_calibration(request, raw)
        after = reduce_multisport_team_event(request, calibrated)
        assert after["status"] == "HOLD"
        assert after["terminal_label"] == MODEL_QUALIFIED_HOLD
        assert "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED" in after["blockers"]
        assert "CALIBRATION_HISTORY_NOT_PROVEN" not in after["blockers"]
        assert after["probability_publishable"] is False
        assert after["rank_eligible"] is False
        assert after["can_execute"] is False
    finally:
        bridge_runtime.TEAM_EVENT_BRIDGES.clear()
        bridge_runtime.TEAM_EVENT_BRIDGES.update(previous_registry)
        multisport_bridges._INSTALLED = previous_installed


def test_full_wnba_bridge_stays_hold_without_fitted_artifact_certification(monkeypatch):
    previous_registry = dict(bridge_runtime.TEAM_EVENT_BRIDGES)
    previous_installed = multisport_bridges._INSTALLED
    try:
        multisport_bridges._INSTALLED = False
        for sport in multisport_bridges.BRIDGE_SCORERS:
            bridge_runtime.TEAM_EVENT_BRIDGES.pop(sport, None)
        multisport_bridges.install_multisport_team_event_bridges()
        monkeypatch.setattr(
            base_runtime,
            "_run_mandatory_scout_research",
            lambda req: {"status": "PASS", "research_run_id": req.research_run_id, "can_execute": False},
        )
        result = multisport_bridges.score_wnba_team_event_request(
            _req("WNBA"), event_api=None
        )
        assert result["terminal_label"] == MODEL_QUALIFIED_HOLD
        assert result["probability_publishable"] is False
        assert result["rank_eligible"] is False
        assert result["official_publication_guard"]["official_publication_allowed"] is False
        assert "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED" in result["blockers"]
        assert result["calibration_history_present"] is True
        assert result["can_execute"] is False
    finally:
        bridge_runtime.TEAM_EVENT_BRIDGES.clear()
        bridge_runtime.TEAM_EVENT_BRIDGES.update(previous_registry)
        multisport_bridges._INSTALLED = previous_installed


def _row_for(package: dict) -> batch_runtime.TeamEventRequestRow:
    return batch_runtime.TeamEventRequestRow(
        research_run_id="bridge-selection-test",
        objective_lane="OUTRIGHT_WIN_PROBABILITY",
        sport=str(package["sport"]),
        league=str(package["sport"]),
        event_key=str(package["event_key"]),
        event_state="PREGAME",
        event_date="2026-12-31",
        timezone="UTC",
        price_required_for_objective=False,
        event_start_time_utc=FUTURE_START,
        home_team=str(package["home_team"]),
        away_team=str(package["away_team"]),
    )


@pytest.mark.parametrize("sport", ["WNBA", "NHL", "SOCCER", "TENNIS", "MMA"])
def test_every_registered_bridge_emits_the_selected_participant(sport):
    scorers = {
        "WNBA": score_wnba_team_event,
        "NHL": score_nhl_team_event,
        "SOCCER": score_soccer_team_event,
        "TENNIS": score_tennis_team_event,
        "MMA": score_mma_team_event,
    }
    request = _req(sport)
    package = multisport_bridges._apply_governed_calibration(
        request, scorers[sport](request)
    )
    expected = (
        "Alpha"
        if package["calibrated_home_lower_bound"] >= package["calibrated_away_lower_bound"]
        else "Beta"
    )
    assert package["selected_participant"] == expected
    assert validate_governed_scoring_package(package).status == PASS


def test_identical_participants_fail_closed_at_registered_route_admission():
    # Admission already owns this: v17._base_errors rejects identical
    # participants before any scorer, so the completed-package boundary never
    # sees the conflict on a real route. This pins that ordering; the boundary
    # keeps its own home-pair characterization for direct callers.
    request = _req("NHL").model_copy(
        update={"home_team": "Alpha", "away_team": "alpha"}
    )
    with pytest.raises(HTTPException) as exc:
        multisport_bridges.score_nhl_team_event_request(request, event_api=None)
    detail = exc.value.detail
    assert detail["code"] == "TEAM_EVENT_CONTRACT_INVALID"
    assert "EVENT_PARTICIPANTS_NOT_MUTUALLY_EXCLUSIVE" in detail["errors"]
    assert detail["probability_publishable"] is False
    assert detail["rank_eligible"] is False
    assert detail["can_execute"] is False


def test_away_favoured_package_publishes_the_away_side_pair_at_the_boundary():
    evidence = _base_evidence("WNBA")
    evidence.update(
        {"home_win_pct": 0.28, "away_win_pct": 0.80, "home_elo": 1440, "away_elo": 1630}
    )
    request = _req("WNBA", evidence=evidence)
    package = multisport_bridges._apply_governed_calibration(
        request, score_wnba_team_event(request)
    )
    assert package["selected_participant"] == "Beta"
    assert package["calibrated_away_lower_bound"] > package["calibrated_home_lower_bound"]
    guard = evaluate_team_event_official_publication(dict(package))
    assert guard["selected_calibrated_probability"] == package["calibrated_away_probability"]
    assert guard["selected_calibrated_lower_bound"] == package["calibrated_away_lower_bound"]
    assert guard["can_execute"] is False

    outcome = batch_runtime._completed_registered(_row_for(package), package)
    assert outcome["terminal_status"] == "COMPLETED"
    assert outcome["selected_team"] == "Beta"
    assert outcome["calibrated_probability"] == package["calibrated_away_probability"]
    assert outcome["calibrated_lower_bound"] == package["calibrated_away_lower_bound"]
    assert outcome["calibrated_upper_bound"] == package["calibrated_away_upper_bound"]
    assert outcome["can_execute"] is False


def test_selectionless_calibrated_package_still_holds_at_the_boundary():
    request = _req("WNBA")
    package = multisport_bridges._apply_governed_calibration(
        request, score_wnba_team_event(request)
    )
    package.pop("selected_participant")
    held = batch_runtime._completed_registered(_row_for(package), package)
    assert held["terminal_status"] == "HELD"
    assert "TEAM_EVENT_SELECTED_PARTICIPANT_IDENTITY_MISSING" in held["blockers"]
    assert held["can_execute"] is False
