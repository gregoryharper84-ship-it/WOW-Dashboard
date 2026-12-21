from __future__ import annotations

import pytest

from datetime import datetime, timezone

from v17.candidate_intelligence_v2 import (
    analyze_opportunity_stability, compare_line_snapshots,
    exact_line_sensitivity, rank_governed_candidates,
    score_candidate_research_priority, summarize_distribution,
    summarize_empirical_pair_dependence, validate_joint_scenario_receipt,
)


def history(n=20):
    return [
        {
            "game_id": f"g{i}", "player_id": "player-1", "league": "NFL", "market": "RECEIVING_YARDS", "period": "FIRST_QUARTER",
            "value": value, "game_started_at": f"2026-12-{20-i:02d}T12:00:00Z",
            "completed": True, "official_result_verified": True,
        }
        for i, value in enumerate([8, 12, 0, 17, 9, 30, 2, 14, 11, 4, 18, 5, 7, 20, 1, 16, 13, 6, 22, 3][:n])
    ]


def test_distribution_reports_windows_median_variance_and_uncertainty_not_probability():
    result = summarize_distribution(
        history(), player_id="player-1", league="NFL", market="RECEIVING_YARDS", period="FIRST_QUARTER",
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
        {**rows[0], "game_id": "wrong-player", "player_id": "player-2"},
        {**rows[0], "game_id": "wrong-league", "league": "NBA"},
        {**rows[0], "game_id": "incomplete", "completed": False},
        rows[0],
    ]
    result = summarize_distribution(rows, player_id="player-1", league="NFL", market="RECEIVING_YARDS", period="FIRST_QUARTER", line=5.5, direction="MORE")
    assert result["SEASON"]["games"] == 5


def test_opportunity_stability_uses_verified_pregame_workload_only():
    rows = [
        {"source_verified": True, "pregame_observed": True, "game_id": f"g{index}", "observed_at": f"2026-12-{index+1:02d}T00:00:00Z", "routes": value, "role": "STARTER"}
        for index, value in enumerate([30, 32, 31, 29, 33, 30])
    ]
    rows.append({"source_verified": False, "pregame_observed": True, "game_id": "bad", "observed_at": "2026-12-21T00:00:00Z", "routes": 99, "role": "STARTER"})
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
        history(), player_id="player-1", league="NFL", market="RECEIVING_YARDS", period="FIRST_QUARTER",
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
    component_evidence = {
        key: {"source_verified": True, "source_ref": "https://example.test/evidence/" + key, "observed_at": "2026-12-20T12:00:00Z"}
        for key in components
    }
    result = score_candidate_research_priority(
        calibrated_probability=0.75, calibrated_lower_bound=0.65,
        component_scores=components, component_evidence=component_evidence,
    )
    assert result["state"] == "RESEARCH_PRIORITY_ONLY"
    assert result["research_priority_score"] == 74.25
    assert result["score_is_probability"] is False
    assert result["component_evidence"]["matchup"]["source_verified"] is True
    assert result["may_override_governed_rank"] is False
    assert result["probability_uncertainty_width"] == pytest.approx(0.10)
    assert result["can_execute"] is False
    assert score_candidate_research_priority(
        calibrated_probability=0.75, calibrated_lower_bound=0.65,
        component_scores={"opportunity_stability": 90}, component_evidence={},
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



def test_unresolved_exact_line_ties_are_not_silently_counted_as_losses():
    rows = [
        {"game_id":"g1","player_id":"player-1","league":"NBA","market":"POINTS","period":"FULL_GAME","value":20.5,"game_started_at":"2026-12-20T12:00:00Z","completed":True,"official_result_verified":True},
        {"game_id":"g2","player_id":"player-1","league":"NBA","market":"POINTS","period":"FULL_GAME","value":21,"game_started_at":"2026-12-19T12:00:00Z","completed":True,"official_result_verified":True},
    ]
    result = summarize_distribution(rows, player_id="player-1", league="NBA", market="POINTS", period="FULL_GAME", line=20.5, direction="MORE")
    assert result["SEASON"]["wins"] == 1
    assert result["SEASON"]["losses"] == 0
    assert result["SEASON"]["unresolved_ties"] == 1
    assert result["SEASON"]["decided"] == 1


def test_empirical_pair_dependence_is_descriptive_and_requires_matched_same_game_history():
    a = {
        "candidate_id":"a", "event_id":"live-event", "player_id":"p1", "league":"NFL",
        "market":"RECEIVING_YARDS", "period":"FULL_GAME", "line":10.5,
        "direction":"MORE", "settlement_rule":"official_box_score",
    }
    b = {
        "candidate_id":"b", "event_id":"live-event", "player_id":"p2", "league":"NFL",
        "market":"RECEIVING_YARDS", "period":"FULL_GAME", "line":20.5,
        "direction":"MORE", "settlement_rule":"official_box_score",
    }
    rows = []
    for index in range(30):
        win = index < 15
        for candidate, player, market, value in [
            ("a","p1","RECEIVING_YARDS",11 if win else 9),
            ("b","p2","RECEIVING_YARDS",21 if win else 19),
        ]:
            rows.append({
                "candidate_id":candidate, "game_id":f"g{index}", "player_id":player,
                "league":"NFL", "market":market, "period":"FULL_GAME",
                "settlement_rule":"official_box_score", "value":value,
                "completed":True, "official_result_verified":True,
            })
    result = summarize_empirical_pair_dependence(a,b,rows,minimum_pairs=30)
    assert result["state"] == "DESCRIPTIVE_DEPENDENCE"
    assert result["paired_games"] == 30
    assert result["both_win"] == 15
    assert result["both_loss"] == 15
    assert result["phi_correlation"] == 1.0
    assert result["descriptive_joint_hit_rate"] == 0.5
    assert result["future_joint_probability"] is None
    assert result["future_joint_probability_status"] == "NOT_COMPUTED"
    assert result["can_execute"] is False


def test_empirical_pair_dependence_holds_when_paired_sample_is_small_or_identity_mismatches():
    a = {"candidate_id":"a","event_id":"e","player_id":"p1","league":"NBA","market":"POINTS","period":"FULL_GAME","line":10.5,"direction":"MORE","settlement_rule":"official"}
    b = {"candidate_id":"b","event_id":"e","player_id":"p2","league":"NBA","market":"POINTS","period":"FULL_GAME","line":10.5,"direction":"MORE","settlement_rule":"official"}
    rows = []
    for candidate, player, value in [("a","p1",12),("b","p2",12)]:
        rows.append({"candidate_id":candidate,"game_id":"g1","player_id":player,"league":"NBA","market":"POINTS","period":"FULL_GAME","settlement_rule":"official","value":value,"completed":True,"official_result_verified":True})
    assert summarize_empirical_pair_dependence(a,b,rows,minimum_pairs=30)["state"] == "HELD"
    wrong_event = {**b,"event_id":"other"}
    assert summarize_empirical_pair_dependence(a,wrong_event,rows)["state"] == "HELD"


def test_certified_joint_scenario_receipt_aggregates_only_exact_valid_scenarios():
    ids = ["a","b"]
    checksum = "a" * 64
    receipt = {
        "joint_model_certified":True, "event_id":"e1", "candidate_ids":ids,
        "certification_id":"cert-1", "holdout_id":"holdout-1",
        "calibration_id":"cal-1", "model_provider_identity":"WOW_V17_JOINT_SPECIALIST",
        "model_family":"MULTI_PROP_JOINT", "model_artifact_version":"v1",
        "training_code_sha":"d"*40, "feature_schema_version":"schema-v1",
        "feature_transform_version":"transform-v1", "controlling_specialist":"joint-v1",
        "model_artifact_checksum":checksum,
        "training_dataset_hash":"b"*64, "source_snapshot_hash":"c"*64,
        "as_of_utc":datetime.now(timezone.utc).isoformat(),
        "scenarios":[
            {"scenario_id":"s1","source_verified":True,"event_id":"e1","candidate_ids":ids,"model_artifact_checksum":checksum,"training_dataset_hash":"b"*64,"source_snapshot_hash":"c"*64,"calibration_id":"cal-1","holdout_id":"holdout-1","certification_id":"cert-1","model_provider_identity":"WOW_V17_JOINT_SPECIALIST","model_family":"MULTI_PROP_JOINT","model_artifact_version":"v1","training_code_sha":"d"*40,"feature_schema_version":"schema-v1","feature_transform_version":"transform-v1","controlling_specialist":"joint-v1","weight":0.6,"conditional_joint_probability":0.8},
            {"scenario_id":"s2","source_verified":True,"event_id":"e1","candidate_ids":ids,"model_artifact_checksum":checksum,"training_dataset_hash":"b"*64,"source_snapshot_hash":"c"*64,"calibration_id":"cal-1","holdout_id":"holdout-1","certification_id":"cert-1","model_provider_identity":"WOW_V17_JOINT_SPECIALIST","model_family":"MULTI_PROP_JOINT","model_artifact_version":"v1","training_code_sha":"d"*40,"feature_schema_version":"schema-v1","feature_transform_version":"transform-v1","controlling_specialist":"joint-v1","weight":0.4,"conditional_joint_probability":0.5},
        ],
    }
    result = validate_joint_scenario_receipt(candidate_ids=ids,event_id="e1",receipt=receipt)
    assert result["state"] == "JOINT_MODEL_PASS"
    assert abs(result["joint_probability"] - 0.68) < 1e-12
    assert result["probability_authority"] == "CERTIFIED_JOINT_SPECIALIST_RECEIPT"
    assert result["can_execute"] is False


def test_joint_scenario_receipt_fails_closed_on_unverified_or_mismatched_scenario():
    receipt = {
        "joint_model_certified":True, "event_id":"e1", "candidate_ids":["a","b"],
        "certification_id":"cert-1", "holdout_id":"holdout-1",
        "calibration_id":"cal-1", "model_artifact_checksum":"a"*64,
        "training_dataset_hash":"b"*64, "source_snapshot_hash":"c"*64,
        "as_of_utc":"2026-12-20T12:00:00Z",
        "scenarios":[{"scenario_id":"s1","source_verified":False,"event_id":"e1","candidate_ids":["a","b"],"model_artifact_checksum":"a"*64,"training_dataset_hash":"b"*64,"source_snapshot_hash":"c"*64,"calibration_id":"cal-1","holdout_id":"holdout-1","certification_id":"cert-1","model_provider_identity":"WOW_V17_JOINT_SPECIALIST","model_family":"MULTI_PROP_JOINT","model_artifact_version":"v1","training_code_sha":"d"*40,"feature_schema_version":"schema-v1","feature_transform_version":"transform-v1","controlling_specialist":"joint-v1","weight":1.0,"conditional_joint_probability":0.7}],
    }
    result = validate_joint_scenario_receipt(candidate_ids=["a","b"],event_id="e1",receipt=receipt)
    assert result["state"] == "HELD"
    assert result["joint_probability"] is None
    assert "JOINT_SCENARIO_SOURCE_UNVERIFIED" in result["reasons"]
