"""Regression coverage for NBA PRA intelligence utilization research packs."""
from __future__ import annotations

from v17.nba_pra_external_intelligence import (
    AUTHORIZED_EXTERNAL_SOURCES,
    build_external_intelligence_pack,
)
from v17.nba_pra_intelligence_utilization import (
    VERDICT_NOT_FULLY_QUALIFIED,
    assess_pra_intelligence_utilization,
)
from v17.nba_pra_model_intelligence import (
    STATUS_BLOCKED,
    build_model_intelligence_pack,
    score_all_directional_candidates,
)
from v17.nba_pra_sporting_intelligence import build_sporting_intelligence_pack
from v17.nba_scalar_fitted_candidate import MODEL_FAMILY, MIN_STANDARD_SIMULATIONS


def _games(n: int = 12):
    rows = []
    for i in range(n):
        rows.append(
            {
                "points": 18 + (i % 5),
                "rebounds": 6 + (i % 3),
                "assists": 4 + (i % 2),
                "minutes": 30 + (i % 4),
                "home": i % 2 == 0,
                "rest_days": 1 if i % 5 else 0,
                "back_to_back": i % 5 == 0,
                "opponent_id": "OPP-A" if i % 3 == 0 else "OPP-B",
                "usage_rate": 0.24 + (i % 4) * 0.01,
                "team_pace": 100.0 + i,
                "opponent_defensive_rating": 112.0,
                "blowout_margin": 4.0 + i,
            }
        )
    return rows


def _candidate_payload():
    residuals = [
        {"points": -2.0, "rebounds": -1.0, "assists": 0.0},
        {"points": 0.0, "rebounds": 1.0, "assists": 1.0},
        {"points": 2.0, "rebounds": 0.0, "assists": -1.0},
        {"points": 1.0, "rebounds": -1.0, "assists": 2.0},
        {"points": -1.0, "rebounds": 2.0, "assists": 0.0},
    ]
    return {
        "model_family": MODEL_FAMILY,
        "sport": "NBA",
        "supported_stats": ["PRA"],
        "controlling_specialist": "wow.nba-player-prop-probability-expert",
        "component_model": "JOINT_EMPIRICAL_RESIDUAL_BOOTSTRAP",
        "components": ["points", "rebounds", "assists"],
        "player_means": {
            "Test Player": {"points": 20.0, "rebounds": 7.0, "assists": 5.0},
        },
        "cohort_means": {"ALL": {"points": 18.0, "rebounds": 6.0, "assists": 4.0}},
        "residual_vectors": {"ALL": residuals},
        "fit_contract": {
            "whole_event_chronological_split": True,
            "strictly_prior_residuals": True,
            "untouched_test_required": True,
        },
        "independent_component_multiplication_permitted": False,
        "calibration_status": "BLOCKED_NO_EXACT_LINE_CALIBRATION_ARTIFACT",
        "certification_status": "CANDIDATE_ONLY",
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def test_sporting_pack_completes_priority_player_and_matchup_layers():
    pack = build_sporting_intelligence_pack(
        {
            "player": "Test Player",
            "exact_line": 32.5,
            "direction": "MORE",
            "player_identity_verified": True,
            "exact_pra_line_verified": True,
            "schedule_matchup_verified": True,
            "event_id": "NBA-EVT-1",
            "opponent_id": "OPP-A",
            "prior_games": _games(),
            "teammate_out_usage_delta": 0.04,
            "team_offensive_rating": 116.0,
            "team_defensive_rating": 110.0,
            "opponent_offensive_rating": 114.0,
            "opponent_defensive_rating": 112.0,
            "team_pace": 101.0,
            "opponent_pace": 99.0,
            "league_pace": 100.0,
            "positional_vulnerability_score": 0.62,
            "upcoming_home": True,
            "upcoming_rest_days": 1.0,
            "upcoming_back_to_back": False,
            "opponent_allowed_pra": 34.0,
            "blowout_risk_score": 0.3,
            "game_script_dependency_score": 0.4,
            "injury_report": {"confirmed": True, "outs": ["Teammate X"]},
            "starting_lineup": {"confirmed": True, "starters": ["Test Player", "A", "B", "C", "D"]},
            "rotation_notes": {"minutes_band": "28-34"},
        }
    )
    assert pack["can_execute"] is False
    assert pack["all_complete"] is True
    layers = pack["layers"]
    assert layers["last_3_5_10_game_hit_rates"]["status"] == "COMPLETE"
    assert layers["usage_rate_and_usage_redistribution"]["status"] == "COMPLETE"
    assert layers["projected_minutes_and_workload"]["status"] == "COMPLETE"
    assert layers["pace_adjusted_projections"]["status"] == "COMPLETE"
    assert layers["home_away_performance_splits"]["status"] == "COMPLETE"
    assert layers["rest_fatigue_and_back_to_back_games"]["status"] == "COMPLETE"
    assert layers["historical_opponent_performance"]["status"] == "COMPLETE"
    assert layers["blowout_and_game_script_intelligence"]["status"] == "COMPLETE"
    assert layers["points_rebounds_assists_covariance"]["status"] == "COMPLETE"
    assert layers["points_rebounds_assists_covariance"]["evidence"][
        "independent_component_multiplication_permitted"
    ] is False
    for layer in layers.values():
        assert layer["governed_probability"] is None
        assert layer["calibrated_probability"] is None
        assert layer["calibrated_lower_bound"] is None


def test_sporting_pack_fails_closed_without_evidence():
    pack = build_sporting_intelligence_pack(
        {
            "exact_line": 30.5,
            "direction": "LESS",
            "prior_games": [],
        }
    )
    assert pack["all_complete"] is False
    assert pack["layers"]["last_3_5_10_game_hit_rates"]["status"] == "NOT_VERIFIED"
    assert pack["layers"]["pace_adjusted_projections"]["status"] == "NOT_VERIFIED"
    assert pack["can_execute"] is False


def test_external_pack_retrieves_all_authorized_sources_and_weights_verified_cappers():
    feeds = {
        "wow_scout": {"retrieved": True, "candidates": 12},
        "propsmadness": {"retrieved": True, "rights_authorized": True, "rows": 3},
        "elite": {"retrieved": True, "thesis": "MORE", "side": "MORE", "line": 32.5},
        "suave": {"retrieved": True, "thesis": "LESS", "side": "LESS", "line": 32.5},
        "ziaxhardlocks": {"retrieved": True, "thesis": "MORE", "side": "MORE", "line": 31.5},
        "jaysmoke": {"retrieved": True, "thesis": "MORE", "side": "MORE", "line": 33.5},
        "jaylockz": {"retrieved": True, "thesis": "LESS", "side": "LESS", "line": 32.5},
        "vip_picks_daft": {"retrieved": True, "thesis": "MORE", "side": "MORE", "line": 32.5},
        "wow_capper_adaptive_learning": {"retrieved": True, "validated_findings": ["avoid_uncalibrated_top10"]},
        "historical_postmortem_and_retrospective_learning": {
            "retrieved": True,
            "findings": ["market_gap_without_personnel_is_insufficient"],
        },
    }
    ledger = {
        "elite": {"independently_verified": True, "decided_samples": 40, "historical_hit_rate": 0.55},
        "jaylockz": {"independently_verified": True, "decided_samples": 50, "historical_hit_rate": 0.52},
        # suave intentionally unverified
    }
    pack = build_external_intelligence_pack(
        {
            "market": {
                "player": "Test Player",
                "prizepicks_line": 32.5,
                "opening_line": 31.5,
                "current_line": 32.5,
                "sportsbook_lines": [
                    {"book": "A", "line": 32.5, "more_american": -115, "less_american": -105},
                    {"book": "B", "line": 32.5, "more_american": -110, "less_american": -110},
                    {"book": "C", "line": 33.0, "more_american": -120, "less_american": +100},
                ],
            },
            "feeds": feeds,
            "performance_ledger": ledger,
        }
    )
    assert pack["layer_count"] == len(AUTHORIZED_EXTERNAL_SOURCES)
    assert pack["layers"]["prizepicks_board_intelligence"]["status"] == "COMPLETE"
    consensus = pack["layers"]["sportsbook_consensus_and_no_vig_probabilities"]
    assert consensus["status"] == "COMPLETE"
    assert consensus["evidence"]["exact_line"] == 32.5
    assert consensus["evidence"]["books"] == 2
    assert consensus["evidence"]["excluded_mismatched_line_quotes"] == 1
    assert pack["layers"]["wow_scout"]["status"] == "COMPLETE"
    assert pack["layers"]["elite"]["status"] == "COMPLETE"
    assert pack["layers"]["elite"]["historical_weight"] is not None
    assert pack["layers"]["suave"]["status"] == "NOT_VERIFIED"
    assert pack["layers"]["suave"]["historical_weight"] is None
    assert consensus["evidence"]["market_evidence_not_governed_probability"] is True
    assert pack["can_execute"] is False


def test_no_vig_consensus_does_not_blend_mismatched_lines():
    pack = build_external_intelligence_pack(
        {
            "market": {
                "prizepicks_line": 31.5,
                "sportsbook_lines": [
                    {"book": "A", "line": 31.5, "more_american": -300, "less_american": +240},
                    {"book": "B", "line": 40.5, "more_american": +300, "less_american": -400},
                ],
            },
            "feeds": {},
        }
    )
    consensus = pack["layers"]["sportsbook_consensus_and_no_vig_probabilities"]
    assert consensus["status"] == "PARTIAL"
    assert consensus["blocker"] == "PRA_NO_VIG_CONSENSUS_SINGLE_BOOK"
    assert consensus["evidence"]["exact_line"] == 31.5
    assert consensus["evidence"]["books"] == 1
    assert consensus["evidence"]["excluded_mismatched_line_quotes"] == 1


def test_usage_l5_excludes_older_games_outside_window():
    games = _games(10)
    for i, game in enumerate(games):
        # First five recent games lack usage; only older games 6-10 have it.
        game["usage_rate"] = None if i < 5 else 0.30
    pack = build_sporting_intelligence_pack(
        {
            "exact_line": 32.5,
            "direction": "MORE",
            "prior_games": games,
            "teammate_out_usage_delta": 0.04,
        }
    )
    usage = pack["layers"]["usage_rate_and_usage_redistribution"]
    assert usage["status"] == "PARTIAL"
    assert usage["evidence"]["usage_samples_l5"] == 0
    assert usage["evidence"]["usage_rate_l5"] is None
    assert usage["evidence"]["usage_samples_l10"] == 5
    assert "absent in L5 window" in (usage.get("notes") or "")


def test_external_pack_records_not_retrieved_when_feeds_absent():
    pack = build_external_intelligence_pack({"market": {}, "feeds": {}})
    assert pack["layers"]["wow_scout"]["status"] == "NOT_RETRIEVED"
    assert pack["layers"]["ziaxhardlocks"]["status"] == "NOT_RETRIEVED"
    assert pack["layers"]["sportsbook_consensus_and_no_vig_probabilities"]["status"] == "NOT_VERIFIED"


def test_model_pack_scores_candidates_but_keeps_calibration_blocked():
    candidates = [
        {"player": "Test Player", "direction": "MORE", "line": 31.5},
        {"player": "Test Player", "direction": "LESS", "line": 31.5},
    ]
    pack = build_model_intelligence_pack(
        {
            "candidates": candidates,
            "candidate_payload": _candidate_payload(),
            "simulation_count": MIN_STANDARD_SIMULATIONS,
            "seed": 7,
            "reliability": {"independently_verified": True, "historical_ece": 0.04, "samples": 120},
            "live_board_refresh": {
                "event_status_rechecked": True,
                "market_status_rechecked": True,
                "critical_participants_rechecked": True,
                "settlement_rules_rechecked": True,
                "price_freshness_rechecked": True,
                "conflicts_rechecked": True,
                "refreshed_at": "2099-01-01T00:00:00+00:00",
            },
        }
    )
    batch = pack["scoring_batch"]
    assert batch["fitted_model_candidates_scored"] == 2
    assert batch["fitted_model_candidates_requested"] == 2
    assert len(batch["scores"]) == 2
    for score in batch["scores"]:
        p = score["raw_candidate_probability"]
        assert isinstance(p, float) and 0.0 < p < 1.0
        assert score["calibrated_probability"] is None
        assert score["calibrated_lower_bound"] is None
        assert score["probability_publishable"] is False
        assert score["failure_path_mass"] is not None
        assert score["tail_risk_gap_to_line"] is not None
    assert pack["layers"]["nba_pra_fitted_specialist"]["status"] == STATUS_BLOCKED
    assert pack["layers"]["nba_pra_fitted_specialist"]["evidence"]["fitted_model_candidates_scored"] == 2
    assert pack["layers"]["opponent_adjusted_statistical_projections"]["status"] == "NOT_COMPLETED"
    assert pack["layers"]["opponent_adjusted_statistical_projections"]["blocker"] == "PRA_OPPONENT_ADJUSTMENT_MISSING"
    assert pack["layers"]["individual_pra_probability_distribution"]["status"] in {"COMPLETE", "PARTIAL"}
    assert pack["layers"]["quantified_failure_path_modeling"]["status"] in {"COMPLETE", "PARTIAL"}
    assert pack["layers"]["tail_risk_modeling"]["status"] in {"COMPLETE", "PARTIAL"}
    assert pack["layers"]["dynamic_calibration"]["status"] == STATUS_BLOCKED
    assert pack["layers"]["calibrated_lower_bound"]["status"] == STATUS_BLOCKED
    assert pack["layers"]["governed_model_qualification"]["status"] == STATUS_BLOCKED
    assert pack["high_confidence_props_qualified"] == 0
    assert pack["can_execute"] is False


def test_model_pack_completes_opponent_adjusted_only_with_adjustment_evidence():
    pack = build_model_intelligence_pack(
        {
            "candidates": [{"player": "Test Player", "direction": "MORE", "line": 31.5}],
            "candidate_payload": _candidate_payload(),
            "simulation_count": MIN_STANDARD_SIMULATIONS,
            "opponent_adjustment": {
                "opponent_allowed_pra": 34.0,
                "baseline_pra": 32.0,
            },
        }
    )
    layer = pack["layers"]["opponent_adjusted_statistical_projections"]
    assert layer["status"] in {"COMPLETE", "PARTIAL"}
    assert layer["blocker"] is None
    assert layer["evidence"]["projections"][0]["opponent_adjusted"] is True
    assert (
        layer["evidence"]["projections"][0]["opponent_adjustment"]["adjustment_basis"]
        == "OPPONENT_ALLOWED_PRA_VS_BASELINE"
    )


def test_model_pack_reports_blocked_specialist_without_artifact():
    pack = build_model_intelligence_pack(
        {
            "candidates": [{"player": "Test Player", "direction": "MORE", "line": 30.5}],
            "candidate_payload": None,
        }
    )
    assert pack["layers"]["nba_pra_fitted_specialist"]["status"] == STATUS_BLOCKED
    assert pack["scoring_batch"]["fitted_model_candidates_scored"] == 0
    assert pack["high_confidence_props_qualified"] == 0


def test_orchestrator_marks_previous_market_only_top10_not_fully_qualified():
    # Reproduce the audited failure mode: board + line gaps only.
    result = assess_pra_intelligence_utilization(
        {
            "sporting": {
                "exact_line": 32.5,
                "direction": "MORE",
                "prior_games": [],
            },
            "external": {
                "market": {
                    "prizepicks_line": 32.5,
                    "sportsbook_lines": [{"book": "A", "line": 34.0}],
                },
                "feeds": {},
            },
            "model": {
                "candidates": [{"player": "A", "direction": "MORE", "line": 32.5}] * 10,
                "candidate_payload": None,
            },
        }
    )
    assert result["overall_verdict"] == VERDICT_NOT_FULLY_QUALIFIED
    assert result["summary"]["board_extraction"] == "unknown"
    assert result["summary"]["fitted_model_candidates_scored"] == "0/10"
    assert result["summary"]["high_confidence_props_qualified"] == "0/10"
    assert result["summary"]["incomplete_layers_n"] > 0
    assert result["calibrated_lower_bound"] is None
    assert result["can_execute"] is False


def test_orchestrator_completes_supporting_research_even_when_calibration_blocked():
    candidates = [
        {"player": "Test Player", "direction": side, "line": 31.5}
        for side in ("MORE", "LESS")
    ]
    result = assess_pra_intelligence_utilization(
        {
            "sporting": {
                "player": "Test Player",
                "exact_line": 31.5,
                "direction": "MORE",
                "player_identity_verified": True,
                "exact_pra_line_verified": True,
                "schedule_matchup_verified": True,
                "event_id": "NBA-EVT-1",
                "opponent_id": "OPP-A",
                "prior_games": _games(),
                "teammate_out_usage_delta": 0.03,
                "team_offensive_rating": 115.0,
                "team_defensive_rating": 111.0,
                "opponent_offensive_rating": 113.0,
                "opponent_defensive_rating": 110.0,
                "team_pace": 100.0,
                "opponent_pace": 101.0,
                "league_pace": 100.0,
                "positional_vulnerability_score": 0.55,
                "upcoming_home": False,
                "upcoming_rest_days": 2.0,
                "upcoming_back_to_back": False,
                "opponent_allowed_pra": 33.0,
                "baseline_pra": 31.0,
                "opponent_defensive_rating": 112.0,
                "league_average_defensive_rating": 110.0,
                "blowout_risk_score": 0.25,
                "game_script_dependency_score": 0.35,
                "injury_report": {"confirmed": True, "outs": []},
                "starting_lineup": {"confirmed": True, "starters": ["Test Player", "A", "B", "C", "D"]},
            },
            "external": {
                "market": {
                    "player": "Test Player",
                    "prizepicks_line": 31.5,
                    "opening_line": 30.5,
                    "current_line": 31.5,
                    "sportsbook_lines": [
                        {"book": "A", "line": 31.5, "more_american": -110, "less_american": -110},
                        {"book": "B", "line": 31.5, "more_american": -105, "less_american": -115},
                    ],
                },
                "feeds": {
                    "wow_scout": {"retrieved": True},
                    "propsmadness": {"retrieved": True, "rights_authorized": True},
                    "elite": {"retrieved": True, "side": "MORE", "line": 31.5},
                    "suave": {"retrieved": True, "side": "LESS", "line": 31.5},
                    "ziaxhardlocks": {"retrieved": True, "side": "MORE", "line": 31.5},
                    "jaysmoke": {"retrieved": True, "side": "MORE", "line": 31.5},
                    "jaylockz": {"retrieved": True, "side": "LESS", "line": 31.5},
                    "vip_picks_daft": {"retrieved": True, "side": "MORE", "line": 31.5},
                    "wow_capper_adaptive_learning": {"retrieved": True, "validated_findings": ["x"]},
                    "historical_postmortem_and_retrospective_learning": {
                        "retrieved": True,
                        "findings": ["y"],
                    },
                },
                "performance_ledger": {
                    "elite": {
                        "independently_verified": True,
                        "decided_samples": 40,
                        "historical_hit_rate": 0.54,
                    },
                    "suave": {
                        "independently_verified": True,
                        "decided_samples": 35,
                        "historical_hit_rate": 0.51,
                    },
                    "ziaxhardlocks": {
                        "independently_verified": True,
                        "decided_samples": 32,
                        "historical_hit_rate": 0.53,
                    },
                    "jaysmoke": {
                        "independently_verified": True,
                        "decided_samples": 45,
                        "historical_hit_rate": 0.50,
                    },
                    "jaylockz": {
                        "independently_verified": True,
                        "decided_samples": 60,
                        "historical_hit_rate": 0.56,
                    },
                    "vip_picks_daft": {
                        "independently_verified": True,
                        "decided_samples": 38,
                        "historical_hit_rate": 0.52,
                    },
                },
            },
            "model": {
                "candidates": candidates,
                "candidate_payload": _candidate_payload(),
                "simulation_count": MIN_STANDARD_SIMULATIONS,
                "reliability": {
                    "independently_verified": True,
                    "historical_ece": 0.05,
                    "samples": 100,
                },
                "live_board_refresh": {
                    "event_status_rechecked": True,
                    "market_status_rechecked": True,
                    "critical_participants_rechecked": True,
                    "settlement_rules_rechecked": True,
                    "price_freshness_rechecked": True,
                    "conflicts_rechecked": True,
                    "refreshed_at": "2099-01-01T12:00:00+00:00",
                },
            },
        }
    )
    assert result["summary"]["supporting_research_incomplete_n"] == 0
    assert result["summary"]["fitted_model_candidates_scored"] == "2/2"
    assert result["summary"]["high_confidence_props_qualified"] == "0/2"
    assert result["overall_verdict"] == VERDICT_NOT_FULLY_QUALIFIED
    assert result["summary"]["blocked_full_model_layers_n"] >= 4
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_score_batch_rejects_degenerate_identity_without_inventing_probability():
    out = score_all_directional_candidates(
        [{"player": "", "direction": "MORE", "line": 20.5}],
        candidate_payload=_candidate_payload(),
        simulation_count=MIN_STANDARD_SIMULATIONS,
    )
    assert out["fitted_model_candidates_scored"] == 0
    assert out["errors"]
    assert out["calibrated_lower_bound"] is None


def test_score_batch_rejects_leaky_fit_contract():
    payload = _candidate_payload()
    payload["fit_contract"] = {
        "whole_event_chronological_split": False,
        "strictly_prior_residuals": False,
        "untouched_test_required": False,
    }
    out = score_all_directional_candidates(
        [{"player": "Test Player", "direction": "MORE", "line": 31.5}],
        candidate_payload=payload,
        simulation_count=MIN_STANDARD_SIMULATIONS,
    )
    assert out["fitted_model_candidates_scored"] == 0
    assert out["status"] == "NOT_COMPLETED"
    assert out["blocker"] == "PRA_MODEL_FIT_CONTRACT_CHRONOLOGY_INVALID"


def test_no_vig_consensus_dedupes_duplicate_sportsbook_rows():
    pack = build_external_intelligence_pack(
        {
            "market": {
                "prizepicks_line": 32.5,
                "sportsbook_lines": [
                    {"book": "A", "line": 32.5, "more_american": -110, "less_american": -110},
                    {"book": "A", "line": 32.5, "more_american": -120, "less_american": +100},
                    {"book": "B", "line": 32.5, "more_american": -105, "less_american": -115},
                ],
            },
            "feeds": {},
        }
    )
    consensus = pack["layers"]["sportsbook_consensus_and_no_vig_probabilities"]
    assert consensus["status"] == "COMPLETE"
    assert consensus["evidence"]["books"] == 2
    assert consensus["evidence"]["distinct_sportsbooks"] == 2


def test_opponent_adjustment_is_scoped_per_player_matchup():
    pack = build_model_intelligence_pack(
        {
            "candidates": [
                {"player": "Test Player", "direction": "MORE", "line": 31.5, "opponent_id": "OPP-A"},
                {"player": "Other Player", "direction": "MORE", "line": 28.5, "opponent_id": "OPP-B"},
            ],
            "candidate_payload": {
                **_candidate_payload(),
                "player_means": {
                    "Test Player": {"points": 20.0, "rebounds": 7.0, "assists": 5.0},
                    "Other Player": {"points": 18.0, "rebounds": 6.0, "assists": 4.0},
                },
            },
            "simulation_count": MIN_STANDARD_SIMULATIONS,
            "opponent_adjustments": {
                "Test Player": {"opponent_allowed_pra": 34.0, "baseline_pra": 32.0},
            },
        }
    )
    layer = pack["layers"]["opponent_adjusted_statistical_projections"]
    assert pack["scoring_batch"]["fitted_model_candidates_scored"] == 2
    assert layer["status"] == "PARTIAL"
    assert layer["blocker"] == "PRA_OPPONENT_ADJUSTMENT_PARTIAL"
    assert layer["evidence"]["adjusted_count"] == 1
    assert layer["evidence"]["unadjusted_count"] == 1
    adjusted_players = {row["player"] for row in layer["evidence"]["projections"]}
    assert adjusted_players == {"Test Player"}


def test_distribution_and_risk_rows_preserve_exact_line():
    pack = build_model_intelligence_pack(
        {
            "candidates": [
                {"player": "Test Player", "direction": "MORE", "line": 30.5},
                {"player": "Test Player", "direction": "MORE", "line": 32.5},
            ],
            "candidate_payload": _candidate_payload(),
            "simulation_count": MIN_STANDARD_SIMULATIONS,
        }
    )
    distributions = pack["layers"]["individual_pra_probability_distribution"]["evidence"]["distributions"]
    lines = sorted(float(row["exact_line"]) for row in distributions)
    assert lines == [30.5, 32.5]
    failures = pack["layers"]["quantified_failure_path_modeling"]["evidence"]["failure_paths"]
    assert sorted(float(row["exact_line"]) for row in failures) == [30.5, 32.5]
    tails = pack["layers"]["tail_risk_modeling"]["evidence"]["tails"]
    assert sorted(float(row["exact_line"]) for row in tails) == [30.5, 32.5]


def test_pace_adjustment_normalizes_historical_game_pace():
    games = []
    for _ in range(10):
        games.append(
            {
                "points": 20.0,
                "rebounds": 10.0,
                "assists": 5.0,
                "minutes": 32.0,
                "team_pace": 110.0,
            }
        )
    pack = build_sporting_intelligence_pack(
        {
            "exact_line": 35.0,
            "direction": "MORE",
            "prior_games": games,
            "team_pace": 110.0,
            "opponent_pace": 110.0,
            "league_pace": 100.0,
        }
    )
    pace = pack["layers"]["pace_adjusted_projections"]
    assert pace["status"] == "COMPLETE"
    # Observed PRA mean is 35 at pace 110; normalize to league 100 => 35*(100/110),
    # then scale by expected pace 110 => back to 35 (no double-count).
    assert abs(float(pace["evidence"]["pace_adjusted_pra_projection"]) - 35.0) < 1e-9
    assert abs(float(pace["evidence"]["historical_baseline_pace"]) - 110.0) < 1e-9


def test_board_extraction_requires_evidenced_row_counts():
    result = assess_pra_intelligence_utilization(
        {
            "sporting": {"exact_line": 32.5, "direction": "MORE", "prior_games": []},
            "external": {
                "market": {
                    "prizepicks_line": 32.5,
                    "extracted_board_rows": 90,
                    "expected_board_rows": 90,
                },
                "feeds": {},
            },
            "model": {"candidates": [], "candidate_payload": None},
        }
    )
    assert result["summary"]["board_extraction"] == "90/90"
