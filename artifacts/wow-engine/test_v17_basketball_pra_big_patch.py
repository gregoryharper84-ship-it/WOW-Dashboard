from __future__ import annotations

import copy
from datetime import datetime, timedelta

import pytest

from v17.basketball_pra_context_research import (
    audit_exact_line_freshness, build_component_budget_layer,
    build_ncaab_pra_sporting_intelligence_pack, build_opponent_environment_layer,
    build_role_regime_layer, build_symmetric_team_availability_layer, implied_team_points,
)
from v17.basketball_pra_regime_nb_copula import (
    artifact_digest, discrete_distribution_metrics, grade_discrete_outcome,
    score_regime_nb_copula_candidate,
)
from v17.nba_pra_external_intelligence import build_market_intelligence_layers
from v17.nba_pra_sporting_intelligence import build_sporting_intelligence_pack

ASOF = "2026-12-11T20:00:00Z"
START = "2026-12-12T01:00:00Z"


def source_record(event="evt-1"):
    return {"event_id": event, "source_id": "verified-source",
            "source_kind": "INDEPENDENT_VERIFIED", "verification_status": "PASS",
            "source_use_authorized": True, "captured_at_utc": ASOF}


def opponent_payload(league="NBA"):
    metrics = ({
        "team_pace": 99.0, "opponent_pace": 101.0, "league_pace": 100.0,
        "team_offensive_rating": 116.0, "opponent_defensive_rating": 114.0,
        "league_average_defensive_rating": 112.0,
    } if league == "NBA" else {
        "team_adj_o": 118.0, "team_adj_d": 101.0, "team_adj_t": 69.0,
        "opponent_adj_o": 112.0, "opponent_adj_d": 108.0, "opponent_adj_t": 67.0,
        "league_average_adj_d": 105.0, "league_average_adj_t": 68.0,
    })
    return {"league": league, "event_id": "evt-1", "team_id": "A", "opponent_id": "B",
            "decision_as_of_utc": ASOF, "source_record": source_record(), "metrics": metrics}


def availability_payload():
    def report(team, players):
        return {"team_id": team, "event_id": "evt-1", "source_id": f"injury-{team}",
                "source_kind": "OFFICIAL_INJURY_REPORT", "verification_status": "PASS",
                "source_use_authorized": True, "captured_at_utc": ASOF,
                "report_status": "COMPLETE", "lineup_status": "CONFIRMED",
                "players": players, "unresolved_major_usage": []}
    return {
        "event_id": "evt-1", "home_team_id": "A", "away_team_id": "B",
        "candidate_team_id": "A", "candidate_player_id": "p1",
        "decision_as_of_utc": ASOF, "max_age_seconds": 3600,
        "team_reports": [
            report("A", [{"player_id": "p1", "status": "AVAILABLE", "role": "BENCH", "role_confirmed": True}]),
            report("B", [{"player_id": "opp1", "status": "AVAILABLE", "role": "STARTER", "role_confirmed": True}]),
        ],
    }


def role_history():
    rows = []
    as_of = datetime.fromisoformat(ASOF.replace("Z", "+00:00"))
    for i in range(12):
        start = as_of - timedelta(days=2 * (i + 1))
        role = "BENCH" if i < 8 else "STARTER"
        rows.append({
            "event_id": f"hist-{i}", "source_id": f"boxscore-{i}",
            "verification_status": "PASS", "source_use_authorized": True,
            "event_start_utc": start.isoformat(),
            "available_at_utc": (start + timedelta(hours=3)).isoformat(),
            "role": role, "minutes": 22 + i % 5,
            "components": {"PTS": 10 + i % 4, "REB": 4 + i % 2, "AST": 2 + i % 3},
            "teammate_states": {"star-1": "ON" if i % 2 else "OFF"},
        })
    return {"decision_as_of_utc": ASOF, "target_event_id": "evt-1", "current_role": "BENCH",
            "minimum_role_games": 5, "history": rows, "teammate_id": "star-1"}


def budget_payload():
    ids = ["p1", "p2"]
    return {
        "event_id": "evt-1", "team_id": "A", "decision_as_of_utc": ASOF,
        "source_record": source_record(), "budget_source_kind": "TEAM_EVENT_MODEL",
        "roster_complete": True, "roster_player_ids": ids,
        "expected_component_totals": {"PTS": 112.0, "REB": 44.0, "AST": 25.0},
        "player_projections": [
            {"player_id": "p1", "components": {"PTS": 22.0, "REB": 8.0, "AST": 5.0}},
            {"player_id": "p2", "components": {"PTS": 18.0, "REB": 7.0, "AST": 4.0}},
        ],
    }


def make_artifact():
    regimes = []
    for name, weight, means in (
        ("COMPETITIVE", 0.7, {"PTS": 20.0, "REB": 7.0, "AST": 5.0}),
        ("BLOWOUT", 0.3, {"PTS": 15.0, "REB": 6.0, "AST": 4.0}),
    ):
        regimes.append({
            "name": name, "role": "STARTER", "weight": weight,
            "weight_source_id": f"scenario-{name}", "weight_artifact_sha256": "b" * 64,
            "weight_verification_status": "PASS",
            "minutes_mean": 32.0 if name == "COMPETITIVE" else 25.0,
            "component_means": means, "nb_shape": {"PTS": 20.0, "REB": 12.0, "AST": 10.0},
            "copula_correlation": [[1.0, 0.15, 0.10], [0.15, 1.0, 0.20], [0.10, 0.20, 1.0]],
        })
    return {
        "version": "WOW_BASKETBALL_PRA_REGIME_NB_COPULA_V1", "sport": "NBA",
        "player_id": "p1", "role": "STARTER", "fit_cutoff_utc": "2026-12-01T00:00:00Z",
        "source_snapshot_hash": "a" * 64, "source_use_authorized": True,
        "verification_status": "PASS", "regimes": regimes,
    }


def test_opponent_context_supports_nba_and_cbb_with_league_specific_metrics():
    nba = build_opponent_environment_layer(opponent_payload("NBA"))
    cbb = build_opponent_environment_layer(opponent_payload("CBB"))
    assert nba["status"] == "COMPLETE"
    assert nba["evidence"]["pace_ratio_to_league"] == 1.0
    assert nba["evidence"]["projection_adjustment_factor"] is None
    assert cbb["status"] == "COMPLETE"
    assert cbb["evidence"]["defense_metric_semantics"] == "NCAAB_ADJD_POINTS_ALLOWED_PER_100"


def test_opponent_context_rejects_late_or_unverified_sources():
    payload = opponent_payload()
    payload["source_record"]["captured_at_utc"] = START
    assert build_opponent_environment_layer(payload)["status"] == "NOT_VERIFIED"
    payload = opponent_payload()
    payload["source_record"]["verification_status"] = "UNVERIFIED"
    assert build_opponent_environment_layer(payload)["status"] == "NOT_VERIFIED"


def test_symmetric_availability_requires_both_team_reports_and_blocks_major_questionable():
    payload = availability_payload()
    payload["team_reports"].pop()
    result = build_symmetric_team_availability_layer(payload)
    assert result["status"] == "NOT_VERIFIED"
    assert "TEAM_REPORT_MISSING:B" in result["evidence"]["blockers"]
    payload = availability_payload()
    payload["team_reports"][1]["unresolved_major_usage"] = [
        {"player_id": "opp1", "status": "QUESTIONABLE", "materiality": "MAJOR_USAGE"}
    ]
    result = build_symmetric_team_availability_layer(payload)
    assert result["evidence"]["gate_status"] == "HOLD"
    assert any(item.startswith("UNRESOLVED_MAJOR_USAGE:B") for item in result["evidence"]["blockers"])


def test_symmetric_availability_passes_only_with_fresh_reports_and_confirmed_candidate_role():
    result = build_symmetric_team_availability_layer(availability_payload())
    assert result["status"] == "COMPLETE"
    assert result["evidence"]["gate_status"] == "PASS"
    payload = availability_payload()
    payload["team_reports"][0]["players"][0]["role_confirmed"] = False
    assert build_symmetric_team_availability_layer(payload)["status"] == "NOT_VERIFIED"


def test_role_cohorts_separate_starter_and_bench_and_do_not_pool():
    result = build_role_regime_layer(role_history())
    assert result["status"] == "COMPLETE"
    assert result["evidence"]["current_role_cohort"]["n"] == 8
    assert result["evidence"]["role_cohorts"]["STARTER"]["n"] == 4
    assert result["evidence"]["pooled_role_fallback_used"] is False
    assert result["evidence"]["current_role_teammate_on_off"]["ON"] is not None
    assert result["evidence"]["current_role_teammate_on_off"]["OFF"] is not None


def test_role_cohort_thin_sample_does_not_fall_back_to_all_games():
    payload = role_history()
    payload["current_role"] = "STARTER"
    result = build_role_regime_layer(payload)
    assert result["status"] == "PARTIAL"
    assert result["blocker"] == "CURRENT_ROLE_COHORT_THIN"
    assert result["evidence"]["current_role_cohort"]["n"] == 4


def test_component_budget_reconciles_pts_reb_ast_separately():
    result = build_component_budget_layer(budget_payload())
    assert result["status"] == "COMPLETE"
    assert result["evidence"]["components"]["PTS"]["projected_player_sum"] == 40.0
    assert result["evidence"]["PRA_vs_team_points_comparison_permitted"] is False
    payload = budget_payload()
    payload["expected_component_totals"] = {"PRA": 180.0}
    assert build_component_budget_layer(payload)["blocker"] == "PRA_IS_NOT_A_TEAM_COMPONENT_BUDGET"


def test_component_budget_requires_complete_roster_projection_coverage():
    payload = budget_payload()
    payload["roster_player_ids"].append("p3")
    assert build_component_budget_layer(payload)["status"] == "NOT_VERIFIED"


def test_team_implied_points_and_exact_line_freshness():
    assert implied_team_points(149.5, 6.5)["team_implied_points"] == 71.5
    assert implied_team_points(149.5, -6.5)["team_implied_points"] == 78.0
    assert audit_exact_line_freshness(25.5, 24.5)["blocker"] == "STALE_UPLOADED_LINE"
    assert audit_exact_line_freshness(24.5, 24.5)["status"] == "COMPLETE"


def test_context_pack_and_ncaab_wrapper_are_research_only():
    payload = {"league": "CBB", "event_id": "evt-1", "opponent_environment": opponent_payload("CBB"),
               "team_availability": availability_payload(), "role_history": role_history(),
               "team_component_budget": budget_payload()}
    pack = build_ncaab_pra_sporting_intelligence_pack(payload)
    assert pack["league"] == "NCAAB"
    assert pack["can_execute"] is False
    assert pack["calibrated_lower_bound"] is None
    nba_payload = copy.deepcopy(payload)
    nba_payload["league"] = "NBA"
    nba_payload["opponent_environment"] = opponent_payload("NBA")
    sporting = build_sporting_intelligence_pack({
        "player": "Example", "exact_line": 30.5, "direction": "MORE",
        "prior_games": [], "basketball_context": nba_payload,
    })
    assert "symmetric_team_availability" in sporting["layers"]
    assert sporting["can_execute"] is False



def test_context_pack_rejects_cross_event_mixed_evidence():
    payload = {"league": "CBB", "event_id": "evt-1",
               "opponent_environment": opponent_payload("CBB"),
               "team_availability": availability_payload(),
               "role_history": role_history(),
               "team_component_budget": budget_payload()}
    payload["opponent_environment"]["event_id"] = "evt-2"
    payload["opponent_environment"]["source_record"]["event_id"] = "evt-2"
    result = build_ncaab_pra_sporting_intelligence_pack(payload)
    assert result["status"] == "HOLD"
    assert result["layers"]["opponent_adjusted_environment"]["blocker"] == "CROSS_LAYER_EVENT_ID_MISMATCH"

def test_regime_nb_copula_emits_three_way_integer_line_probabilities():
    artifact = make_artifact()
    candidate = {"sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
                 "stat_type": "PRA", "exact_line": 32.0, "direction": "MORE",
                 "decision_as_of_utc": ASOF, "event_start_utc": START,
                 "artifact": artifact, "artifact_sha256": artifact_digest(artifact)}
    result = score_regime_nb_copula_candidate(candidate, simulation_count=10_000, seed=11)
    assert result["status"] == "RESEARCH_ONLY_UNCALIBRATED"
    assert result["P(MORE)"] + result["P(PUSH)"] + result["P(LESS)"] == pytest.approx(1.0)
    assert result["P(PUSH)"] > 0
    assert result["calibrated_lower_bound"] is None
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_regime_nb_copula_has_no_push_on_half_point_line_and_rejects_bad_provenance():
    artifact = make_artifact()
    candidate = {"sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
                 "stat_type": "PRA", "exact_line": 32.5, "direction": "LESS",
                 "decision_as_of_utc": ASOF, "event_start_utc": START,
                 "artifact": artifact, "artifact_sha256": artifact_digest(artifact)}
    result = score_regime_nb_copula_candidate(candidate, simulation_count=10_000, seed=12)
    assert result["P(PUSH)"] == 0.0
    candidate["decision_as_of_utc"] = "2026-11-30T00:00:00Z"
    with pytest.raises(ValueError):
        score_regime_nb_copula_candidate(candidate, simulation_count=10_000)


def test_discrete_crps_randomized_pit_and_fragile_win_metrics():
    metrics = discrete_distribution_metrics([0.2, 0.5, 0.3], actual_count=1, randomized_uniform=0.5)
    assert metrics["randomized_discrete_pit"] == pytest.approx(0.45)
    assert metrics["crps"] >= 0
    assert grade_discrete_outcome(actual_count=19, exact_line=18.5, direction="MORE")["fragile_win"] is True
    assert grade_discrete_outcome(actual_count=18, exact_line=18.0, direction="MORE")["push"] is True


def test_market_consensus_excludes_extreme_american_price_quotes():
    pack = build_market_intelligence_layers({
        "prizepicks_line": 20.5,
        "sportsbook_lines": [
            {"book": "A", "line": 20.5, "more_american": -110, "less_american": -110},
            {"book": "B", "line": 20.5, "more_american": -115, "less_american": -105},
            {"book": "ProphetX", "line": 20.5, "more_american": -455, "less_american": -455},
            {"book": "BrokenFeed", "line": 20.5, "more_american": -25000, "less_american": -455},
        ],
    })
    consensus = pack["sportsbook_consensus_and_no_vig_probabilities"]
    assert consensus["status"] == "COMPLETE"
    assert consensus["evidence"]["books"] == 2
    assert consensus["evidence"]["excluded_extreme_price_quote_count"] == 2
