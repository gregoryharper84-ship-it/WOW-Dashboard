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
            route=RouteIdentity("SOCCER", "PROP", "GOALS"),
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


# --- Moneyline coverage for every V17 sport, ranked by season -------------

import json
from datetime import date

import pytest

from v17.team_event_capability_manifest import EXPECTED_TEAM_EVENT_SPORTS
from v17.universal_inhouse_trainer import (
    ADAPTER_STATUS,
    SUPPORTED_ROUTES,
    _ADAPTERS,
    main,
    moneyline_build_plan,
)


def test_every_v17_sport_has_a_typed_moneyline_route():
    for sport in EXPECTED_TEAM_EVENT_SPORTS:
        assert (sport, "TEAM_EVENT", "WINNER") in SUPPORTED_ROUTES, sport
    keys = {".".join(route) for route in SUPPORTED_ROUTES}
    assert keys == set(ADAPTER_STATUS) == set(_ADAPTERS)


@pytest.mark.parametrize(
    "sport,code",
    [
        ("SOCCER", "TRAINER_ROUTE_OWNED_BY_MAINTENANCE_LANE"),
        ("TENNIS", "TRAINER_ROUTE_OWNED_BY_MAINTENANCE_LANE"),
        ("PGA", "TRAINER_SPORT_LANE_NOT_BUILT"),
        ("MMA", "TRAINER_SPORT_LANE_NOT_BUILT"),
        ("BOXING", "TRAINER_SPORT_LANE_NOT_BUILT"),
        ("CRICKET", "TRAINER_SPORT_LANE_NOT_BUILT"),
    ],
)
def test_added_moneyline_routes_hold_without_training(sport, code):
    receipt = run_training(TrainRequest(route=RouteIdentity(sport, "TEAM_EVENT", "WINNER"), source_head_sha=SHA))
    assert receipt["status"] == "HOLD"
    assert receipt["code"] == code
    assert receipt["artifact"] == {}
    assert receipt["probability_publishable"] is False
    assert receipt["automatic_promotion"] is False
    assert receipt["can_execute"] is False
    if code == "TRAINER_ROUTE_OWNED_BY_MAINTENANCE_LANE":
        assert receipt["evidence"]["lane_route"].startswith("/internal/v17/")


def test_moneyline_plan_ranks_in_season_sports_first_on_2026_12_07():
    plan = moneyline_build_plan(date(2026, 12, 7))
    rows = plan["routes"]
    assert plan["calendar_registry_errors"] == []
    assert sorted(row["sport"] for row in rows) == sorted(EXPECTED_TEAM_EVENT_SPORTS)
    assert [row["priority_rank"] for row in rows] == list(range(1, len(rows) + 1))
    in_season = [row["sport"] for row in rows if row["in_season"]]
    # Season clock: the season that ends soonest leads.
    assert in_season == ["NCAAF", "NFL", "NCAAB", "NHL", "NBA"]
    assert [row["sport"] for row in rows[: len(in_season)]] == in_season
    days = [row["days_to_season_end"] for row in rows[: len(in_season)]]
    assert days == sorted(days)
    by_sport = {row["sport"]: row for row in rows}
    assert by_sport["SOCCER"]["priority_tier"] == "COMPETITION_CALENDAR"
    assert by_sport["MLB"]["priority_tier"] == "OUT_OF_SEASON"
    assert by_sport["WNBA"]["priority_tier"] == "OUT_OF_SEASON"
    assert all(row["route_supported"] for row in rows)
    assert plan["can_execute"] is False and plan["probability_publishable"] is False
    assert len(plan["plan_sha256"]) == 64


def _bounded(start, end):
    return {
        "engine": "TEST",
        "calendar_kind": "bounded",
        "regular_season_start": start,
        "regular_season_end": end,
        "calendar_valid_through": end,
        "calendar_sources": [{"url": "https://example.test/", "verified_at": "2026-01-01"}],
    }


def test_moneyline_plan_follows_the_calendar_not_a_fixed_list():
    registry = {
        "version": "1.0",
        "sports": {
            "MLB": _bounded("2027-03-25", "2027-09-26"),
            "WNBA": _bounded("2027-05-15", "2027-09-12"),
            "NFL": _bounded("2026-09-10", "2027-01-10"),
        },
    }
    rows = moneyline_build_plan(date(2027, 7, 1), registry)["routes"]
    # Both summer leagues are in season; WNBA ends first so it leads.
    assert [row["sport"] for row in rows[:2]] == ["WNBA", "MLB"]
    by_sport = {row["sport"]: row for row in rows}
    assert by_sport["NFL"]["in_season"] is False
    assert by_sport["NBA"]["season_phase"] == "CALENDAR_UNVERIFIED"
    assert by_sport["NBA"]["priority_tier"] == "OUT_OF_SEASON"


def test_moneyline_plan_fails_closed_on_an_invalid_calendar():
    # NBA's own entry is well formed, but the registry as a whole is not trusted.
    registry = {"version": "0", "sports": {"NBA": _bounded("2026-10-20", "2027-04-11")}}
    plan = moneyline_build_plan(date(2026, 12, 7), registry)
    assert plan["calendar_registry_errors"]
    assert {row["season_phase"] for row in plan["routes"]} == {"CALENDAR_UNVERIFIED"}
    assert not any(row["in_season"] for row in plan["routes"])


def test_cli_prints_the_moneyline_plan_and_still_requires_route_args(capsys):
    assert main(["--moneyline-plan", "--date", "2026-12-07"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["routes"][0]["sport"] == "NCAAF"
    with pytest.raises(SystemExit) as exc:
        main(["--sport", "NBA"])
    assert exc.value.code == 2
