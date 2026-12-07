"""WOW-MTCE-001 universal trainer adapter proofs."""
from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from v17.universal_inhouse_trainer import (
    DEFAULT_SEED,
    RouteIdentity,
    TrainRequest,
    build_nba_prop_research_fixture,
    build_nba_team_event_research_fixture,
    inventory_adapters,
    run_training,
)


SHA = "a" * 40


def test_inventory_lists_supported_routes_without_execution():
    inv = inventory_adapters()
    assert inv["can_execute"] is False
    keys = {row["route_key"] for row in inv["routes"]}
    assert "NBA.TEAM_EVENT.WINNER" in keys
    assert "NBA.PROP.POINTS" in keys
    assert "NFL.TEAM_EVENT.WINNER" in keys
    assert len(inv["inventory_sha256"]) == 64


def test_unsupported_route_holds():
    receipt = run_training(
        TrainRequest(
            route=RouteIdentity("SOCCER", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
        )
    )
    assert receipt["status"] == "HOLD"
    assert receipt["code"] == "TRAINER_ROUTE_UNSUPPORTED"
    assert receipt["can_execute"] is False


def test_bad_sha_and_seed_fail_closed():
    bad_sha = run_training(
        TrainRequest(route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"), source_head_sha="nope")
    )
    assert bad_sha["code"] == "TRAINER_SOURCE_SHA_INVALID"
    bad_seed = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=99,
        )
    )
    assert bad_seed["code"] == "TRAINER_SEED_UNSUPPORTED"


def test_nba_team_event_offline_fixture_trains_research_candidate():
    receipt = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=DEFAULT_SEED,
            seasons=(2024, 2025, 2026),
            mode="RESEARCH_FIXTURE",
        )
    )
    assert receipt["status"] == "RESEARCH_CANDIDATE_TRAINED"
    assert receipt["evidence_kind"] == "SYNTHETIC"
    assert receipt["evidence"]["evidence_class"] == "RESEARCH_FIXTURE"
    assert receipt["prospective_certification_eligible"] is False
    assert receipt["certification_status"] == "NOT_CERTIFIED"
    assert receipt["automatic_promotion"] is False
    assert receipt["probability_publishable"] is False
    assert receipt["can_execute"] is False
    assert receipt["terminal_authority"] == "V17_TERMINAL_REDUCER"
    artifact = receipt["artifact"]
    assert artifact["research_screen_pass"] is True
    assert artifact["metrics"]["test_n"] >= 50
    assert len(artifact["dataset_hash"]) == 64
    assert len(artifact["artifact_sha256"]) == 64
    assert len(receipt["receipt_sha256"]) == 64
    assert receipt["evidence"]["pregame_claim"] is False
    assert receipt["evidence"]["historic_reconstruction_as_pregame"] is False


def test_nba_team_event_empirical_fixed_window_reproduces_reference_metrics():
    from v17.universal_inhouse_trainer import (
        NBA_TEAM_EVENT_REFERENCE_METRICS,
        file_sha256,
        nba_team_event_empirical_corpus_path,
    )

    corpus = nba_team_event_empirical_corpus_path()
    assert corpus.is_file(), "pinned empirical corpus required for offline reproduction"
    receipt = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=DEFAULT_SEED,
            seasons=(2024, 2025, 2026),
            mode="EMPIRICAL_HISTORICAL",
            dataset_pin_sha256=file_sha256(corpus),
        )
    )
    assert receipt["status"] == "EMPIRICAL_CANDIDATE_TRAINED"
    assert receipt["evidence_kind"] == "EMPIRICAL"
    assert receipt["evidence"]["evidence_class"] == "HISTORICAL_FIXED_WINDOW"
    assert receipt["prospective_certification_eligible"] is False
    assert receipt["automatic_certification"] is False
    assert receipt["automatic_promotion"] is False
    assert receipt["can_execute"] is False
    metrics = receipt["artifact"]["metrics"]
    ref = NBA_TEAM_EVENT_REFERENCE_METRICS
    assert metrics["train_n"] == ref["train_n"]
    assert metrics["test_n"] == ref["holdout_n"]
    assert abs(metrics["raw_brier"] - ref["holdout_brier"]) < 1e-12
    assert abs(metrics["log_loss"] - ref["holdout_log_loss"]) < 1e-12
    assert abs(metrics["accuracy"] - ref["holdout_accuracy"]) < 1e-12
    assert receipt["evidence"]["reference_metrics_reproduced"] is True
    assert receipt["evidence"]["holdout_cohort_label"] == "RETROSPECTIVE_CHRONOLOGICAL_HOLDOUT"
    assert len(receipt["evidence"]["dataset_hash"]) == 64
    assert len(receipt["evidence"]["code_hash"]) == 64
    assert receipt["evidence"]["non_franchise_games"] == 8
    assert receipt["evidence"]["burn_in_exclusions"] == 81


def test_nba_team_event_elo_challenger_reproduces_reference_metrics():
    from v17.nba_team_event_elo_challenger import REFERENCE_METRICS

    receipt = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            seed=DEFAULT_SEED,
            mode="ELO_CHALLENGER",
        )
    )
    assert receipt["status"] == "ELO_CHALLENGER_TRAINED"
    assert receipt["evidence_kind"] == "EMPIRICAL"
    assert receipt["prospective_certification_eligible"] is False
    assert receipt["automatic_promotion"] is False
    metrics = receipt["artifact"]["metrics"]
    ref = REFERENCE_METRICS
    assert metrics["train_n"] == ref["train_n"]
    assert metrics["test_n"] == ref["holdout_n"]
    assert abs(metrics["raw_brier"] - ref["holdout_brier"]) < 1e-12
    assert abs(metrics["log_loss"] - ref["holdout_log_loss"]) < 1e-12
    assert abs(metrics["accuracy"] - ref["holdout_accuracy"]) < 1e-12
    assert receipt["evidence"]["reference_metrics_reproduced"] is True
    assert receipt["evidence"]["holdout_cohort_label"] == "RETROSPECTIVE_CHRONOLOGICAL_HOLDOUT"


def test_elo_intercept_calib_and_portfolio_modes_are_research_only():
    calib = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            mode="ELO_INTERCEPT_CALIB_RESEARCH",
        )
    )
    assert calib["status"] == "ELO_INTERCEPT_CALIB_RESEARCH_RECORDED"
    assert calib["artifact"]["calibrator_payload"]["intercept"] == -0.15242801732957986
    assert calib["prospective_certification_eligible"] is False
    assert calib["automatic_promotion"] is False
    portfolio = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            mode="CURRENT_SEASON_CHALLENGER_PORTFOLIO",
        )
    )
    assert portfolio["status"] == "CHALLENGER_PORTFOLIO_FROZEN"
    assert len(portfolio["evidence"]["frozen_candidates"]) == 5
    assert portfolio["can_execute"] is False


def test_nba_fixture_is_deterministic():
    a = build_nba_team_event_research_fixture(n=300, seed=DEFAULT_SEED)
    b = build_nba_team_event_research_fixture(n=300, seed=DEFAULT_SEED)
    assert a == b
    assert a[0]["feature_as_of"] < a[0]["event_start_time"]


def test_nfl_and_mlb_remain_regression_protection_holds():
    for sport in ("NFL", "MLB"):
        receipt = run_training(
            TrainRequest(
                route=RouteIdentity(sport, "TEAM_EVENT", "WINNER"),
                source_head_sha=SHA,
            )
        )
        assert receipt["status"] == "HOLD"
        assert receipt["code"] == "TRAINER_REGRESSION_PROTECTION_ONLY"


def test_nba_prop_routes_train_research_candidates():
    for market in ("POINTS", "REBOUNDS", "ASSISTS", "THREE_POINTERS", "PRA"):
        receipt = run_training(
            TrainRequest(
                route=RouteIdentity("NBA", "PROP", market),
                source_head_sha=SHA,
                seed=DEFAULT_SEED,
                seasons=(2024, 2025, 2026),
            )
        )
        assert receipt["status"] == "RESEARCH_CANDIDATE_TRAINED", market
        assert receipt["evidence"]["stat"] == market
        assert receipt["evidence"]["lane"] == "WOW_PROP_LANE"
        assert receipt["evidence"]["authentic_historical_offer"] is False
        assert receipt["evidence"]["immutable_pregame_receipt"] is False
        assert receipt["certification_status"] == "NOT_CERTIFIED"
        assert receipt["automatic_promotion"] is False
        assert receipt["can_execute"] is False
        assert len(receipt["artifact"]["artifact_sha256"]) == 64
        assert receipt["artifact"]["metrics"]["test_n"] >= 50


def test_nba_prop_non_research_mode_requires_observations():
    receipt = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "PROP", "POINTS"),
            source_head_sha=SHA,
            mode="PRODUCTION_SCORING",
        )
    )
    assert receipt["status"] == "HOLD"
    assert receipt["code"] == "TRAINER_PROP_OBSERVATIONS_REQUIRED"


def test_nba_prop_fixture_is_deterministic_and_leakage_free():
    a = build_nba_prop_research_fixture(stat="POINTS", n=300, seed=DEFAULT_SEED)
    b = build_nba_prop_research_fixture(stat="POINTS", n=300, seed=DEFAULT_SEED)
    assert a == b
    assert a[0]["feature_as_of"] < a[0]["event_start_time"]
    assert a[0]["stat"] == "POINTS"
    assert "line" in a[0]["features"]


def test_dataset_pin_mismatch_holds():
    rows = build_nba_team_event_research_fixture(n=300)
    receipt = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
            dataset_pin_sha256="b" * 64,
            rows=rows,
        )
    )
    assert receipt["status"] == "HOLD"
    assert receipt["code"] == "TRAINER_DATASET_PIN_MISMATCH"


def test_metrics_are_finite():
    receipt = run_training(
        TrainRequest(
            route=RouteIdentity("NBA", "TEAM_EVENT", "WINNER"),
            source_head_sha=SHA,
        )
    )
    metrics = receipt["artifact"]["metrics"]
    for key in ("raw_brier", "calibrated_brier", "baseline_brier", "ece"):
        assert math.isfinite(float(metrics[key]))
