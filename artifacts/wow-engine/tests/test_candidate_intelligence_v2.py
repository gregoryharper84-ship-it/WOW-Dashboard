from __future__ import annotations

from v17.candidate_intelligence_v2 import (
    analyze_opportunity_stability, compare_line_snapshots,
    exact_line_sensitivity, grade_immutable_prediction, rank_governed_candidates,
    score_candidate_research_priority, summarize_distribution,
)


def history(n=20):
    return [
        {
            "game_id": f"g{i}", "market": "RECEIVING_YARDS", "period": "FIRST_QUARTER",
            "value": value, "game_started_at": f"2026-12-{20-i:02d}T12:00:00Z",
            "completed": True, "official_result_verified": True,
        }
        for i, value in enumerate([8, 12, 0, 17, 9, 30, 2, 14, 11, 4, 18, 5, 7, 20, 1, 16, 13, 6, 22, 3][:n])
    ]


def test_distribution_reports_windows_median_variance_and_uncertainty_not_probability():
    result = summarize_distribution(
        history(), market="RECEIVING_YARDS", period="FIRST_QUARTER",
        line=5.5, direction="MORE",
    )
    assert result["state"] == "DESCRIPTIVE_RESEARCH"
    assert result["L5"]["games"] == 5
    assert result["L10"]["games"] == 10
    assert result["L15"]["games"] == 15
    assert result["SEASON"]["games"] == 20
    assert result["SEASON"]["median"] == 10
    assert result["SEASON"]["population_stddev"] > 0
    assert result["SEASON"]["descriptive_hit_rate_wilson_95"]
    assert result["SEASON"]["evidence_only"] is True
    assert result["can_execute"] is False


def test_distribution_excludes_unverified_wrong_market_duplicate_and_incomplete_rows():
    rows = history(5)
    rows += [
        {**rows[0], "game_id": "unverified", "official_result_verified": False},
        {**rows[0], "game_id": "wrong-market", "market": "POINTS"},
        {**rows[0], "game_id": "incomplete", "completed": False},
        rows[0],
    ]
    result = summarize_distribution(rows, market="RECEIVING_YARDS", period="FIRST_QUARTER", line=5.5, direction="MORE")
    assert result["SEASON"]["games"] == 5


def test_opportunity_stability_uses_verified_pregame_workload_only():
    rows = [
        {"source_verified": True, "pregame_observed": True, "routes": value, "role": "STARTER"}
        for value in [30, 32, 31, 29, 33, 30]
    ]
    rows.append({"source_verified": False, "pregame_observed": True, "routes": 99, "role": "STARTER"})
    result = analyze_opportunity_stability(rows, workload_field="routes")
    assert result["state"] == "DESCRIPTIVE_RESEARCH"
    assert result["observations"] == 6
    assert result["median_workload"] == 30.5
    assert result["role_changes"] == 0
    assert result["evidence_only"] is True


def test_opportunity_stability_holds_small_sample():
    result = analyze_opportunity_stability(
        [{"source_verified": True, "pregame_observed": True, "minutes": 30}],
        workload_field="minutes",
    )
    assert result["state"] == "HELD"


def test_line_sensitivity_is_exact_adjacent_descriptive_analysis():
    result = exact_line_sensitivity(
        history(), market="RECEIVING_YARDS", period="FIRST_QUARTER",
        current_line=5.5, direction="MORE", tick=1.0,
    )
    assert result["state"] == "DESCRIPTIVE_RESEARCH"
    assert set(result["levels"]) == {"4.5", "5.5", "6.5"}
    assert result["not_a_probability"] is True


def test_line_movement_requires_matching_provider_event_player_market_and_settlement():
    identity = {
        "provider": "PropsMadness", "event_id": "e1", "player_id": "p1",
        "market": "RECEIVING_YARDS", "period": "FIRST_QUARTER",
        "settlement_rule": "official_box_score",
    }
    snapshots = [
        {**identity, "line": 5.5, "observed_at": "2026-12-20T10:00:00Z"},
        {**identity, "line": 6.5, "observed_at": "2026-12-20T11:00:00Z"},
        {**identity, "player_id": "p2", "line": 10.5, "observed_at": "2026-12-20T11:30:00Z"},
    ]
    result = compare_line_snapshots(snapshots, identity=identity)
    assert result["state"] == "DESCRIPTIVE_RESEARCH"
    assert result["opening_line"] == 5.5
    assert result["current_line"] == 6.5
    assert result["line_change"] == 1.0
    assert len(result["snapshots"]) == 2


def test_weighted_candidate_score_is_research_only_and_requires_all_components():
    components = {
        "opportunity_stability": 90, "distribution_line_value": 80,
        "matchup": 70, "availability_personnel": 95,
        "historical_consistency": 60, "head_to_head": 20,
    }
    result = score_candidate_research_priority(
        calibrated_probability=0.75, calibrated_lower_bound=0.65,
        component_scores=components,
    )
    assert result["state"] == "RESEARCH_PRIORITY_ONLY"
    assert result["research_priority_score"] == 74.25
    assert result["score_is_probability"] is False
    assert result["may_override_governed_rank"] is False
    assert result["probability_uncertainty_width"] == 0.10
    assert result["can_execute"] is False
    assert score_candidate_research_priority(
        calibrated_probability=0.75, calibrated_lower_bound=0.65,
        component_scores={"opportunity_stability": 90},
    )["state"] == "HELD"


def test_research_score_never_overrides_calibrated_lower_bound_rank():
    result = rank_governed_candidates([
        {"candidate_id": "a", "rank_eligible": True, "probability_publishable": True,
         "calibrated_probability": 0.75, "calibrated_lower_bound": 0.60,
         "research_priority_score": 99},
        {"candidate_id": "b", "rank_eligible": True, "probability_publishable": True,
         "calibrated_probability": 0.72, "calibrated_lower_bound": 0.65,
         "research_priority_score": 50},
        {"candidate_id": "c", "rank_eligible": False, "probability_publishable": False,
         "calibrated_probability": 0.99, "calibrated_lower_bound": 0.95},
    ])
    assert [row["candidate_id"] for row in result["ranked"]] == ["b", "a"]
    assert result["held"][0]["candidate_id"] == "c"
    assert result["rank_authority"] == "CALIBRATED_LOWER_BOUND_FIRST"


def test_immutable_postgame_grade_uses_exact_official_settlement_and_frozen_probability():
    receipt = {
        "prediction_id": "pred-1", "event_id": "event-1", "player_id": "player-1",
        "market": "RECEIVING_YARDS", "period": "FIRST_QUARTER", "line": 5.5,
        "direction": "MORE", "settlement_rule": "official_box_score",
        "immutable_pregame_receipt": True, "probability_publishable": True,
        "rank_eligible": True, "calibrated_probability": 0.70,
    }
    settlement = {
        **{key: receipt[key] for key in ("prediction_id", "event_id", "player_id", "market", "period", "line", "direction", "settlement_rule")},
        "official_final": True, "settlement_id": "settle-1",
        "settlement_source": "official_box_score", "outcome": "WIN",
    }
    result = grade_immutable_prediction(receipt=receipt, settlement=settlement)
    assert result["state"] == "GRADED"
    assert result["brier_score"] == 0.09
    assert result["training_eligible"] is True
    assert result["learning_policy"] == "APPEND_ONLY_REVIEW_NO_AUTOMATIC_MODEL_UPDATE_OR_PROMOTION"


def test_postgame_grading_holds_wrong_line_and_unofficial_settlement():
    receipt = {
        "prediction_id": "pred-1", "event_id": "event-1", "player_id": "player-1",
        "market": "POINTS", "period": "FULL_GAME", "line": 20.5, "direction": "MORE",
        "settlement_rule": "official", "immutable_pregame_receipt": True,
        "probability_publishable": True, "rank_eligible": True, "calibrated_probability": 0.7,
    }
    settlement = {
        **receipt, "line": 21.5, "official_final": False,
        "settlement_id": "", "settlement_source": "unverified", "outcome": "WIN",
    }
    result = grade_immutable_prediction(receipt=receipt, settlement=settlement)
    assert result["state"] == "HELD"
    assert "LINE_SETTLEMENT_MISMATCH" in result["reasons"]
    assert "OFFICIAL_FINAL_SETTLEMENT_UNVERIFIED" in result["reasons"]


def test_push_or_void_is_recorded_without_brier_training_label():
    receipt = {
        "prediction_id": "pred-1", "event_id": "event-1", "player_id": "player-1",
        "market": "POINTS", "period": "FULL_GAME", "line": 20.5, "direction": "MORE",
        "settlement_rule": "official", "immutable_pregame_receipt": True,
        "probability_publishable": True, "rank_eligible": True, "calibrated_probability": 0.7,
    }
    settlement = {
        **{key: receipt[key] for key in ("prediction_id", "event_id", "player_id", "market", "period", "line", "direction", "settlement_rule")},
        "official_final": True, "settlement_id": "settle-push",
        "settlement_source": "official", "outcome": "PUSH",
    }
    result = grade_immutable_prediction(receipt=receipt, settlement=settlement)
    assert result["state"] == "GRADED_NON_DECISION"
    assert result["brier_score"] is None
    assert result["training_eligible"] is False


def test_missing_h2h_is_not_a_blocker_and_remaining_weights_are_renormalized():
    result = score_candidate_research_priority(
        calibrated_probability=0.75, calibrated_lower_bound=0.65,
        component_scores={
            "opportunity_stability": 90, "distribution_line_value": 80,
            "matchup": 70, "availability_personnel": 95,
            "historical_consistency": 60,
        },
    )
    assert result["state"] == "RESEARCH_PRIORITY_ONLY"
    assert result["head_to_head_status"] == "UNAVAILABLE_WEIGHT_RENORMALIZED"
    assert abs(sum(result["weights"].values()) - 1.0) < 1e-9
