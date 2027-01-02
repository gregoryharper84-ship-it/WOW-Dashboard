from __future__ import annotations

import copy
from datetime import datetime, timedelta
from hashlib import sha256

import pytest

from v17.basketball_pra_context_research import (
    audit_exact_line_freshness, build_component_budget_layer,
    build_ncaab_pra_sporting_intelligence_pack, build_opponent_environment_layer,
    build_role_regime_layer, build_symmetric_team_availability_layer, implied_team_points,
)
from v17.basketball_pra_regime_nb_copula import (
    EVIDENCE_HMAC_KEY_ENV_VAR,
    TrustedEvidenceStore,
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


# ── Milestone 1: Six reproduced structural defect regressions ────────────────


def test_m1_defect1_role_history_rejects_target_event_id_leakage():
    payload = role_history()
    payload["history"][0]["event_id"] = payload["target_event_id"]
    result = build_role_regime_layer(payload)
    assert result["status"] == "NOT_VERIFIED"
    assert result["blocker"] == "ROLE_HISTORY_TARGET_EVENT_LEAKAGE"


def test_m1_defect2_role_history_rejects_mixed_players_and_invalid_alternating_teams():
    # Mixed player_id in history must fail closed
    payload = role_history()
    payload["player_id"] = "p1"
    payload["team_id"] = "A"
    for idx, row in enumerate(payload["history"]):
        row["player_id"] = "p1" if idx % 2 == 0 else "p2"
        row["team_id"] = "A"
    result = build_role_regime_layer(payload)
    assert result["status"] == "NOT_VERIFIED"
    assert result["blocker"] == "ROLE_HISTORY_PLAYER_IDENTITY_MISMATCH"

    # Alternating invalid team-regime history (A -> B -> A -> B) must fail closed
    payload_alt = role_history()
    payload_alt["player_id"] = "p1"
    payload_alt["team_id"] = "A"
    for idx, row in enumerate(payload_alt["history"]):
        row["player_id"] = "p1"
        row["team_id"] = "A" if idx % 2 == 0 else "B"
    result_alt = build_role_regime_layer(payload_alt)
    assert result_alt["status"] == "NOT_VERIFIED"
    assert result_alt["blocker"] == "ROLE_HISTORY_TEAM_REGIME_INVALID"


def test_m1_defect2_preserves_valid_chronological_trade_transition_without_pooling():
    payload = role_history()
    payload["player_id"] = "p1"
    payload["team_id"] = "NEW_TEAM"
    # history[0..2] are the 3 most recent games on NEW_TEAM; history[3..11] are older games on OLD_TEAM
    for idx, row in enumerate(payload["history"]):
        row["player_id"] = "p1"
        row["team_id"] = "NEW_TEAM" if idx < 3 else "OLD_TEAM"
    result = build_role_regime_layer(payload)
    # Valid trade history is accepted, isolated (not pooled with OLD_TEAM), and thin cohort returns PARTIAL
    assert result["status"] == "PARTIAL"
    assert result["blocker"] == "CURRENT_ROLE_COHORT_THIN"
    assert result["evidence"]["team_transition_detected"] is True
    assert result["evidence"]["current_role_sample_size"] == 3
    assert result["evidence"]["pooled_role_fallback_used"] is False
    assert "OLD_TEAM" in result["evidence"]["prior_team_cohorts"]


def test_m1_defect3_symmetric_availability_rejects_contradictory_player_records():
    payload = availability_payload()
    payload["team_reports"][0]["players"].append(
        {"player_id": "p1", "status": "OUT", "role": "BENCH", "role_confirmed": True}
    )
    result = build_symmetric_team_availability_layer(payload)
    assert result["status"] == "NOT_VERIFIED"
    assert result["evidence"]["gate_status"] == "HOLD"
    assert any("AVAILABILITY_CONFLICT" in b for b in result["evidence"]["blockers"])


def test_m1_defect4_component_budget_rejects_string_false_for_roster_complete():
    payload = budget_payload()
    payload["roster_complete"] = "false"
    result = build_component_budget_layer(payload)
    assert result["status"] == "NOT_VERIFIED"
    assert result["blocker"] == "TEAM_ROSTER_COVERAGE_INCOMPLETE"


def test_m1_defect5_role_prior_rejects_non_hex_sha256_and_verifies_artifact_bytes():
    payload = role_history()
    payload["empirical_bayes_prior"] = {
        "fit_cutoff_utc": "2026-12-01T00:00:00Z",
        "prior_strength_games": 5.0,
        "prior_mean_pra": 22.0,
        "verification_status": "PASS",
        "source_use_authorized": True,
        "source_artifact_sha256": "z" * 64,
    }
    result = build_role_regime_layer(payload)
    assert result["status"] == "NOT_VERIFIED"
    assert result["blocker"] == "ROLE_PRIOR_NOT_VERIFIED"

    # Also verify artifact bytes digest mismatch fails closed
    payload_bytes = role_history()
    payload_bytes["empirical_bayes_prior"] = {
        "fit_cutoff_utc": "2026-12-01T00:00:00Z",
        "prior_strength_games": 5.0,
        "prior_mean_pra": 22.0,
        "verification_status": "PASS",
        "source_use_authorized": True,
        "source_artifact_sha256": "a" * 64,
        "source_artifact_bytes": b"tampered-prior-bytes",
    }
    result_bytes = build_role_regime_layer(payload_bytes)
    assert result_bytes["status"] == "NOT_VERIFIED"
    assert result_bytes["blocker"] == "ROLE_PRIOR_DIGEST_MISMATCH"


def test_m1_defect6_regime_nb_copula_rejects_duplicate_regime_names_preserving_draw_count():
    artifact = make_artifact()
    artifact["regimes"][1]["name"] = artifact["regimes"][0]["name"]
    candidate = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 32.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
    }
    with pytest.raises(ValueError, match="DUPLICATE_REGIME_NAME"):
        score_regime_nb_copula_candidate(candidate, simulation_count=10_000, seed=17)


# ── Milestone 2: Opportunity intelligence sensitivity tests ──────────────────


TEST_VERIFIER_KEY = b"wow-v17-test-trusted-evidence-store-key-32b"


@pytest.fixture(autouse=True)
def _bind_server_evidence_hmac_key(monkeypatch):
    monkeypatch.setenv(EVIDENCE_HMAC_KEY_ENV_VAR, TEST_VERIFIER_KEY.decode("utf-8"))


def _make_store() -> TrustedEvidenceStore:
    return TrustedEvidenceStore.from_server_env(
        store_authority="WOW_V17_TRUSTED_EVIDENCE_STORE",
    )


def make_rate_parameterized_artifact(role: str = "STARTER", *, store: TrustedEvidenceStore | None = None, sport: str = "NBA"):
    import json
    artifact = make_artifact()
    artifact["role"] = role
    artifact["sport"] = sport
    for regime in artifact["regimes"]:
        regime["role"] = role
        minutes = regime["minutes_mean"]
        rates = {k: regime["component_means"][k] / minutes for k in ("PTS", "REB", "AST")}
        cutoff = "2026-12-01T00:00:00Z"
        rate_src = f"empirical-rates-{regime['name']}"
        rate_payload = {
            "sport": sport,
            "source_id": rate_src,
            "verification_status": "PASS",
            "source_use_authorized": True,
            "player_id": artifact["player_id"],
            "role": role,
            "regime": regime["name"],
            "rate_fit_cutoff_utc": cutoff,
            "component_rates_per_minute": rates,
        }
        rate_sha = sha256(
            json.dumps(rate_payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        if store is not None:
            registered_sha = store.register_verified_evidence(
                "REGIME_RATE",
                rate_payload,
                source_id=rate_src,
                verification_status="PASS",
                source_use_authorized=True,
            )
            assert registered_sha == rate_sha
        regime["component_rates_per_minute"] = dict(rates)
        regime["rate_source_id"] = rate_src
        regime["rate_evidence_payload"] = rate_payload
        regime["rate_artifact_sha256"] = rate_sha
        regime["rate_fit_cutoff_utc"] = cutoff
        regime["rate_verification_status"] = "PASS"
    return artifact


def _verified_opp_adj(*, store: TrustedEvidenceStore | None = None, register: bool = True, **kwargs):
    import json
    obs_at = kwargs.get("observed_at_utc", "2026-12-11T19:00:00Z")
    avail_at = kwargs.get("available_at_utc", "2026-12-11T19:30:00Z")
    source_id = kwargs.get("source_id", "verified-opp-source")
    ev_payload = {
        "sport": kwargs.get("sport", "NBA"),
        "source_id": source_id,
        "verification_status": "PASS",
        "source_use_authorized": True,
        "event_id": kwargs.get("event_id", "evt-1"),
        "player_id": kwargs.get("player_id", "p1"),
        "role": kwargs.get("role", "STARTER"),
        "kind": kwargs.get("kind", "MINUTES_SHIFT"),
        "observed_at_utc": obs_at,
        "available_at_utc": avail_at,
    }
    for field in (
        "expected_minutes_scale",
        "expected_minutes_delta",
        "rotation_uncertainty_std",
        "usage_multipliers",
        "regime_weights_override",
        "team_transition_cohort_verified",
    ):
        if field in kwargs:
            ev_payload[field] = kwargs[field]
    ev_sha = sha256(
        json.dumps(ev_payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    if store is not None and register:
        registered_sha = store.register_verified_evidence(
            "OPPORTUNITY_ADJUSTMENT",
            ev_payload,
            source_id=source_id,
            verification_status="PASS",
            source_use_authorized=True,
        )
        assert registered_sha == ev_sha
    base = {
        "source_id": source_id,
        "verification_status": "PASS",
        "source_use_authorized": True,
        "evidence_payload": ev_payload,
        "evidence_sha256": ev_sha,
        "observed_at_utc": obs_at,
        "available_at_utc": avail_at,
    }
    base.update(kwargs)
    return base


def test_m2_minutes_halving_unsupported_without_empirical_rates_fails_closed():
    store = _make_store()
    artifact = make_artifact()
    candidate = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
        "opportunity_adjustment": _verified_opp_adj(store=store, kind="MINUTES_SHIFT", expected_minutes_scale=0.5),
    }
    res = score_regime_nb_copula_candidate(candidate, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert res["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert res["blocker"] == "OPPORTUNITY_ADJUSTMENT_UNSUPPORTED_WITHOUT_EMPIRICAL_RATES"
    assert res["raw_candidate_probability"] is None
    assert res["probability_publishable"] is False
    assert res["can_execute"] is False


def test_m2_minutes_increase_and_decrease_propagate_through_empirical_rates():
    store = _make_store()
    artifact = make_rate_parameterized_artifact(store=store)
    base_cand = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
    }
    base = score_regime_nb_copula_candidate(base_cand, simulation_count=10_000, seed=17, evidence_verifier=store)

    # Halve minutes from 29.9 -> 14.95
    half_cand = copy.deepcopy(base_cand)
    half_cand["opportunity_adjustment"] = _verified_opp_adj(store=store, kind="MINUTES_SHIFT", expected_minutes_scale=0.5)
    halved = score_regime_nb_copula_candidate(half_cand, simulation_count=10_000, seed=17, evidence_verifier=store)

    # Increase minutes by +6
    inc_cand = copy.deepcopy(base_cand)
    inc_cand["opportunity_adjustment"] = _verified_opp_adj(store=store, kind="MINUTES_SHIFT", expected_minutes_delta=6.0)
    increased = score_regime_nb_copula_candidate(inc_cand, simulation_count=10_000, seed=17, evidence_verifier=store)

    assert base["opportunity_parameterization_mode"] == "EMPIRICAL_PER_MINUTE_RATES"
    assert halved["weighted_minutes_mean"] == pytest.approx(base["weighted_minutes_mean"] * 0.5)
    assert halved["simulated_mean"] < base["simulated_mean"] < increased["simulated_mean"]
    assert halved["P(MORE)"] < base["P(MORE)"] < increased["P(MORE)"]
    # PTS, REB, AST evaluated independently before joint PRA
    for comp in ("PTS", "REB", "AST"):
        assert halved["independent_component_marginals"][comp]["simulated_mean"] < base["independent_component_marginals"][comp]["simulated_mean"]


def test_m2_teammate_absence_usage_redistribution_and_injury_return():
    store = _make_store()
    artifact = make_rate_parameterized_artifact(store=store)
    base_cand = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
    }
    base = score_regime_nb_copula_candidate(base_cand, simulation_count=10_000, seed=17, evidence_verifier=store)

    # Teammate absence: verified usage redistribution (+18% PTS, +12% AST, 0% REB) + 3 min
    abs_cand = copy.deepcopy(base_cand)
    abs_cand["opportunity_adjustment"] = _verified_opp_adj(
        store=store,
        kind="TEAMMATE_ABSENCE",
        expected_minutes_delta=3.0,
        usage_multipliers={"PTS": 1.18, "REB": 1.0, "AST": 1.12},
    )
    teammate_out = score_regime_nb_copula_candidate(abs_cand, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert teammate_out["P(MORE)"] > base["P(MORE)"]
    assert teammate_out["independent_component_marginals"]["PTS"]["expected_mean"] > base["independent_component_marginals"]["PTS"]["expected_mean"]

    # Injury return minutes restriction (-8 min)
    inj_cand = copy.deepcopy(base_cand)
    inj_cand["opportunity_adjustment"] = _verified_opp_adj(
        store=store,
        kind="INJURY_RETURN",
        expected_minutes_delta=-8.0,
    )
    inj_ret = score_regime_nb_copula_candidate(inj_cand, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert inj_ret["P(MORE)"] < base["P(MORE)"]


def test_m2_trade_debut_holds_without_verified_transition_and_blowout_plus_rotation_uncertainty():
    store = _make_store()
    artifact = make_rate_parameterized_artifact(store=store)
    base_cand = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
    }
    base = score_regime_nb_copula_candidate(base_cand, simulation_count=10_000, seed=17, evidence_verifier=store)

    # Trade/team debut without verified transition cohort must HOLD
    trade_hold = copy.deepcopy(base_cand)
    trade_hold["opportunity_adjustment"] = _verified_opp_adj(
        store=store,
        kind="TRADE_TEAM_DEBUT",
        expected_minutes_delta=-4.0,
        team_transition_cohort_verified=False,
    )
    res_hold = score_regime_nb_copula_candidate(trade_hold, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert res_hold["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert res_hold["blocker"] == "TRADE_DEBUT_TRANSITION_UNSUPPORTED"

    # Rotation uncertainty widens simulated std
    rot_cand = copy.deepcopy(base_cand)
    rot_cand["opportunity_adjustment"] = _verified_opp_adj(
        store=store,
        kind="ROTATION_UNCERTAINTY",
        rotation_uncertainty_std=6.0,
    )
    rot_res = score_regime_nb_copula_candidate(rot_cand, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert rot_res["simulated_std"] > base["simulated_std"]

    # Blowout-related opportunity shift (COMPETITIVE 0.7->0.2, BLOWOUT 0.3->0.8) lowers mean & P(MORE)
    blow_cand = copy.deepcopy(base_cand)
    blow_cand["opportunity_adjustment"] = _verified_opp_adj(
        store=store,
        kind="BLOWOUT_SHIFT",
        regime_weights_override={"COMPETITIVE": 0.2, "BLOWOUT": 0.8},
    )
    blow_res = score_regime_nb_copula_candidate(blow_cand, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert blow_res["weighted_minutes_mean"] < base["weighted_minutes_mean"]
    assert blow_res["P(MORE)"] < base["P(MORE)"]
    assert blow_res["probability_publishable"] is False
    assert blow_res["can_execute"] is False


def test_m2_starter_bench_transition_uses_role_conditioned_artifact():
    store = _make_store()
    starter_art = make_rate_parameterized_artifact("STARTER", store=store)
    bench_art = make_rate_parameterized_artifact("BENCH", store=store)
    for r in bench_art["regimes"]:
        r["minutes_mean"] = 18.0
        r["component_means"] = {k: r["component_rates_per_minute"][k] * 18.0 for k in ("PTS", "REB", "AST")}
    s_res = score_regime_nb_copula_candidate({
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 24.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": starter_art, "artifact_sha256": artifact_digest(starter_art),
    }, simulation_count=10_000, seed=17, evidence_verifier=store)
    b_res = score_regime_nb_copula_candidate({
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "BENCH",
        "stat_type": "PRA", "exact_line": 24.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": bench_art, "artifact_sha256": artifact_digest(bench_art),
    }, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert s_res["P(MORE)"] > b_res["P(MORE)"]


# ── QA 7818841948 Adversarial Evidence-Binding Regressions ─────────────────


def test_qa_7818841948_opportunity_adjustment_rejects_missing_or_tampered_evidence_bytes():
    store = _make_store()
    artifact = make_rate_parameterized_artifact(store=store)
    base = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
    }

    # 1. Syntactically valid sha256 not registered in trusted store must HOLD
    no_bytes = copy.deepcopy(base)
    no_bytes["opportunity_adjustment"] = {
        "kind": "MINUTES_SHIFT",
        "source_id": "verified-opp-source",
        "expected_minutes_delta": 3.0,
        "verification_status": "PASS",
        "source_use_authorized": True,
        "evidence_sha256": "d" * 64,
        "observed_at_utc": "2026-12-11T19:00:00Z",
        "available_at_utc": "2026-12-11T19:30:00Z",
    }
    res_nb = score_regime_nb_copula_candidate(no_bytes, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert res_nb["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert res_nb["blocker"] == "OPPORTUNITY_EVIDENCE_UNAUTHENTICATED"

    # 2. Tampered inline evidence bytes mismatching registered digest must HOLD
    valid_opp = _verified_opp_adj(store=store, kind="MINUTES_SHIFT", expected_minutes_delta=3.0)
    tampered = copy.deepcopy(base)
    tampered["opportunity_adjustment"] = {
        "kind": "MINUTES_SHIFT",
        "source_id": "verified-opp-source",
        "expected_minutes_delta": 3.0,
        "verification_status": "PASS",
        "source_use_authorized": True,
        "evidence_sha256": valid_opp["evidence_sha256"],
        "evidence_bytes": b"tampered-bytes",
        "observed_at_utc": "2026-12-11T19:00:00Z",
        "available_at_utc": "2026-12-11T19:30:00Z",
    }
    res_tam = score_regime_nb_copula_candidate(tampered, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert res_tam["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert res_tam["blocker"] == "OPPORTUNITY_EVIDENCE_BYTES_OR_DIGEST_MISMATCH"

    # 3. Future available_at_utc after decision_as_of_utc must HOLD
    future = copy.deepcopy(base)
    future["opportunity_adjustment"] = _verified_opp_adj(
        store=store,
        kind="MINUTES_SHIFT",
        expected_minutes_delta=3.0,
        observed_at_utc="2026-12-11T19:00:00Z",
        available_at_utc="2026-12-11T21:00:00Z",  # > ASOF (20:00Z)
    )
    res_fut = score_regime_nb_copula_candidate(future, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert res_fut["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert res_fut["blocker"] == "OPPORTUNITY_EVIDENCE_FUTURE_OR_INVALID_CHRONOLOGY"


def test_qa_7818841948_rate_provenance_rejects_unbound_or_future_rates():
    # Missing trusted store / unregistered rate artifact must raise ValueError
    store = _make_store()
    art_missing = make_rate_parameterized_artifact(store=None)
    with pytest.raises(ValueError, match="REGIME_RATE_EVIDENCE_UNAUTHENTICATED|REGIME_RATE_VERIFIER_UNAVAILABLE"):
        score_regime_nb_copula_candidate({
            "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
            "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
            "decision_as_of_utc": ASOF, "event_start_utc": START,
            "artifact": art_missing, "artifact_sha256": artifact_digest(art_missing),
        }, simulation_count=10_000, seed=17, evidence_verifier=store)

    # Future rate_fit_cutoff_utc after decision_as_of_utc must raise ValueError
    store_fut = _make_store()
    art_future = make_rate_parameterized_artifact(store=store_fut)
    art_future["regimes"][0]["rate_fit_cutoff_utc"] = "2026-12-11T22:00:00Z"
    with pytest.raises(ValueError, match="REGIME_RATE_FUTURE_CUTOFF"):
        score_regime_nb_copula_candidate({
            "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
            "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
            "decision_as_of_utc": ASOF, "event_start_utc": START,
            "artifact": art_future, "artifact_sha256": artifact_digest(art_future),
        }, simulation_count=10_000, seed=17, evidence_verifier=store_fut)


# ── Semantic Review 7824940591 Adversarial Binding & Overflow Regressions ──


def test_review_7824940591_mutate_minutes_or_usage_with_unchanged_digest_holds():
    store = _make_store()
    artifact = make_rate_parameterized_artifact(store=store)
    base = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
    }

    # Mutate expected_minutes_scale while retaining original evidence digest
    c_min = copy.deepcopy(base)
    c_min["opportunity_adjustment"] = _verified_opp_adj(store=store, kind="MINUTES_SHIFT", expected_minutes_scale=0.8)
    c_min["opportunity_adjustment"]["expected_minutes_scale"] = 1.4
    r_min = score_regime_nb_copula_candidate(c_min, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert r_min["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert r_min["blocker"] == "OPPORTUNITY_EVIDENCE_VALUE_MISMATCH"
    assert r_min["can_execute"] is False

    # Mutate usage_multipliers while retaining original evidence digest
    c_use = copy.deepcopy(base)
    c_use["opportunity_adjustment"] = _verified_opp_adj(
        store=store,
        kind="USAGE_REDISTRIBUTION",
        usage_multipliers={"PTS": 1.1, "REB": 1.0, "AST": 1.05},
    )
    c_use["opportunity_adjustment"]["usage_multipliers"] = {"PTS": 1.5, "REB": 1.0, "AST": 1.05}
    r_use = score_regime_nb_copula_candidate(c_use, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert r_use["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert r_use["blocker"] == "OPPORTUNITY_EVIDENCE_VALUE_MISMATCH"


def test_review_7824940591_substitute_player_or_event_or_unknown_kind_holds():
    store = _make_store()
    artifact = make_rate_parameterized_artifact(store=store)
    base = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
    }

    # Substitute another player in authenticated evidence
    c_player = copy.deepcopy(base)
    c_player["opportunity_adjustment"] = _verified_opp_adj(
        store=store, kind="MINUTES_SHIFT", expected_minutes_delta=2.0, player_id="p-other"
    )
    r_player = score_regime_nb_copula_candidate(c_player, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert r_player["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert r_player["blocker"] == "OPPORTUNITY_EVIDENCE_IDENTITY_MISMATCH"

    # Substitute another event in authenticated evidence
    c_evt = copy.deepcopy(base)
    c_evt["opportunity_adjustment"] = _verified_opp_adj(
        store=store, kind="MINUTES_SHIFT", expected_minutes_delta=2.0, event_id="evt-other"
    )
    r_evt = score_regime_nb_copula_candidate(c_evt, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert r_evt["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert r_evt["blocker"] == "OPPORTUNITY_EVIDENCE_IDENTITY_MISMATCH"

    # Unknown adjustment kind must HOLD
    c_kind = copy.deepcopy(base)
    c_kind["opportunity_adjustment"] = _verified_opp_adj(
        store=store, kind="UNSUPPORTED_CUSTOM_BOOST", expected_minutes_delta=2.0
    )
    r_kind = score_regime_nb_copula_candidate(c_kind, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert r_kind["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert r_kind["blocker"] == "OPPORTUNITY_ADJUSTMENT_KIND_UNSUPPORTED"


def test_review_7824940591_mutate_empirical_rates_without_changing_evidence_rejects():
    store = _make_store()
    art = make_rate_parameterized_artifact(store=store)
    art["regimes"][0]["component_rates_per_minute"]["PTS"] += 0.25
    with pytest.raises(ValueError, match="REGIME_RATE_EVIDENCE_MISMATCH"):
        score_regime_nb_copula_candidate({
            "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
            "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
            "decision_as_of_utc": ASOF, "event_start_utc": START,
            "artifact": art, "artifact_sha256": artifact_digest(art),
        }, simulation_count=10_000, seed=17, evidence_verifier=store)


def test_review_7824940591_conflicting_evidence_bytes_and_payload_holds():
    import json
    store = _make_store()
    artifact = make_rate_parameterized_artifact(store=store)
    base = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
    }
    opp = _verified_opp_adj(store=store, kind="MINUTES_SHIFT", expected_minutes_delta=2.0)
    opp["evidence_bytes"] = json.dumps(
        opp["evidence_payload"], sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    opp["evidence_sha256"] = sha256(opp["evidence_bytes"]).hexdigest()
    # Dual representation (both evidence_bytes and evidence_payload) must HOLD
    opp["evidence_payload"] = dict(opp["evidence_payload"], expected_minutes_delta=9.0)
    base["opportunity_adjustment"] = opp
    res = score_regime_nb_copula_candidate(base, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert res["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert res["blocker"] == "OPPORTUNITY_EVIDENCE_AMBIGUOUS_REPRESENTATION"


def test_review_7824940591_simulation_count_upper_bound_enforced():
    store = _make_store()
    artifact = make_rate_parameterized_artifact(store=store)
    with pytest.raises(ValueError, match="SIMULATION_COUNT_ABOVE_RESEARCH_MAXIMUM"):
        score_regime_nb_copula_candidate({
            "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
            "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
            "decision_as_of_utc": ASOF, "event_start_utc": START,
            "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
        }, simulation_count=500_000, seed=17, evidence_verifier=store)


# ── Package G Adversarial Provenance & Sport-Binding Regressions ───────────


def test_pkg_g_forged_caller_evidence_with_recomputed_hash_and_pass_rejected():
    """Caller-generated evidence with internally consistent SHA-256 and PASS must fail closed."""
    store = _make_store()
    artifact = make_rate_parameterized_artifact(store=store)
    base = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
    }

    # Case 1: Caller recomputes SHA-256 and sets PASS/authorized=True, not registered in trusted store
    forged = copy.deepcopy(base)
    forged["opportunity_adjustment"] = _verified_opp_adj(
        store=store, register=False, kind="MINUTES_SHIFT", expected_minutes_delta=8.0
    )
    res_forged = score_regime_nb_copula_candidate(forged, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert res_forged["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert res_forged["blocker"] == "OPPORTUNITY_EVIDENCE_UNAUTHENTICATED"
    assert res_forged["probability_publishable"] is False
    assert res_forged["can_execute"] is False

    # Case 2: No trusted verifier provided at all -> preserves fail-closed research-only HOLD
    art_plain = make_artifact()
    no_verifier = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": art_plain, "artifact_sha256": artifact_digest(art_plain),
        "opportunity_adjustment": _verified_opp_adj(register=False, kind="MINUTES_SHIFT", expected_minutes_delta=3.0),
    }
    res_nv = score_regime_nb_copula_candidate(no_verifier, simulation_count=10_000, seed=17)
    assert res_nv["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert res_nv["blocker"] == "OPPORTUNITY_EVIDENCE_VERIFIER_UNAVAILABLE"
    assert res_nv["probability_publishable"] is False
    assert res_nv["can_execute"] is False

    # Case 3: Duck-typed fake verifier object without module seal is rejected
    class FakeVerifier:
        def retrieve_verified_evidence(self, sha, *, expected_kind):
            return no_verifier["opportunity_adjustment"]["evidence_payload"]

    res_fake = score_regime_nb_copula_candidate(
        no_verifier, simulation_count=10_000, seed=17, evidence_verifier=FakeVerifier()  # type: ignore[arg-type]
    )
    assert res_fake["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert res_fake["blocker"] == "OPPORTUNITY_EVIDENCE_VERIFIER_UNAVAILABLE"


def test_pkg_g_missing_sport_and_cross_sport_substitution_rejected():
    store = _make_store()
    artifact = make_rate_parameterized_artifact(store=store, sport="NBA")
    base = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
    }

    # 1. Missing sport in verified opportunity evidence must HOLD
    ev_no_sport = {
        "source_id": "verified-opp-source",
        "verification_status": "PASS",
        "source_use_authorized": True,
        "event_id": "evt-1",
        "player_id": "p1",
        "role": "STARTER",
        "kind": "MINUTES_SHIFT",
        "expected_minutes_delta": 2.0,
        "observed_at_utc": "2026-12-11T19:00:00Z",
        "available_at_utc": "2026-12-11T19:30:00Z",
    }
    sha_ns = store.register_verified_evidence("OPPORTUNITY_ADJUSTMENT", ev_no_sport, source_id="verified-opp-source")
    c_ns = copy.deepcopy(base)
    c_ns["opportunity_adjustment"] = {
        "kind": "MINUTES_SHIFT",
        "source_id": "verified-opp-source",
        "verification_status": "PASS",
        "source_use_authorized": True,
        "evidence_sha256": sha_ns,
        "expected_minutes_delta": 2.0,
        "observed_at_utc": "2026-12-11T19:00:00Z",
        "available_at_utc": "2026-12-11T19:30:00Z",
    }
    r_ns = score_regime_nb_copula_candidate(c_ns, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert r_ns["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert r_ns["blocker"] == "OPPORTUNITY_EVIDENCE_SPORT_MISMATCH"

    # 2. Cross-sport substitution (NCAAB evidence on NBA candidate) must HOLD
    c_cross = copy.deepcopy(base)
    c_cross["opportunity_adjustment"] = _verified_opp_adj(
        store=store, sport="NCAAB", kind="MINUTES_SHIFT", expected_minutes_delta=2.0
    )
    r_cross = score_regime_nb_copula_candidate(c_cross, simulation_count=10_000, seed=17, evidence_verifier=store)
    assert r_cross["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert r_cross["blocker"] == "OPPORTUNITY_EVIDENCE_SPORT_MISMATCH"

    # 3. Cross-sport rate evidence (NCAAB rates attached to NBA candidate) must raise ValueError
    store_x = _make_store()
    art_ncaab_rates = make_rate_parameterized_artifact(store=store_x, sport="NCAAB")
    art_ncaab_rates["sport"] = "NBA"  # mismatch against registered NCAAB rate evidence
    with pytest.raises(ValueError, match="REGIME_RATE_EVIDENCE_SPORT_MISMATCH"):
        score_regime_nb_copula_candidate({
            "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
            "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
            "decision_as_of_utc": ASOF, "event_start_utc": START,
            "artifact": art_ncaab_rates, "artifact_sha256": artifact_digest(art_ncaab_rates),
        }, simulation_count=10_000, seed=17, evidence_verifier=store_x)


def test_pkg_g_duplicate_json_keys_and_role_history_missing_sport_rejected():
    store = _make_store()
    dup_raw = (
        b'{"sport":"NBA","source_id":"s1","verification_status":"PASS",'
        b'"source_use_authorized":true,"expected_minutes_delta":1.0,"expected_minutes_delta":9.0}'
    )
    with pytest.raises(ValueError, match="DUPLICATE_JSON_KEY"):
        store.register_verified_evidence("OPPORTUNITY_ADJUSTMENT", dup_raw, source_id="s1")

    # Role history omitting sport when expected_sport is set must fail closed
    payload = role_history()
    payload["sport"] = "NBA"
    payload["history"][0].pop("sport", None)
    res = build_role_regime_layer(payload)
    assert res["status"] == "NOT_VERIFIED"
    assert res["blocker"] == "ROLE_HISTORY_SPORT_MISMATCH"

    # Prior supplying both bytes and payload simultaneously must fail closed
    payload_dual = role_history()
    prior_obj = {"prior": 22.0}
    import json
    prior_bytes = json.dumps(prior_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload_dual["empirical_bayes_prior"] = {
        "fit_cutoff_utc": "2026-12-01T00:00:00Z",
        "prior_strength_games": 5.0,
        "prior_mean_pra": 22.0,
        "verification_status": "PASS",
        "source_use_authorized": True,
        "source_artifact_sha256": sha256(prior_bytes).hexdigest(),
        "source_artifact_bytes": prior_bytes,
        "source_artifact_payload": prior_obj,
    }
    res_dual = build_role_regime_layer(payload_dual)
    assert res_dual["status"] == "NOT_VERIFIED"
    assert res_dual["blocker"] == "ROLE_PRIOR_AMBIGUOUS_REPRESENTATION"


def test_pkg_h_caller_minted_store_wrong_key_or_untrusted_authority_or_missing_env_rejected(monkeypatch):
    # 1. Untrusted authority is rejected at construction
    with pytest.raises(ValueError, match="TRUSTED_STORE_AUTHORITY_INVALID"):
        TrustedEvidenceStore(hmac_key=TEST_VERIFIER_KEY, store_authority="CALLER_SELF_ASSERTED_STORE")

    # 2. Caller-minted store with a different HMAC key cannot pass _is_sealed_verifier
    rogue_store = TrustedEvidenceStore(
        hmac_key=b"rogue-caller-chosen-key-32-bytes!",
        store_authority="WOW_V17_TRUSTED_EVIDENCE_STORE",
    )
    art_plain = make_artifact()
    cand = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": art_plain, "artifact_sha256": artifact_digest(art_plain),
        "opportunity_adjustment": _verified_opp_adj(store=rogue_store, kind="MINUTES_SHIFT", expected_minutes_delta=3.0),
    }
    res_rogue = score_regime_nb_copula_candidate(cand, simulation_count=10_000, seed=17, evidence_verifier=rogue_store)
    assert res_rogue["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert res_rogue["blocker"] == "OPPORTUNITY_EVIDENCE_VERIFIER_UNAVAILABLE"
    assert res_rogue["can_execute"] is False
    assert res_rogue["probability_publishable"] is False

    # 3. Missing server env key fails closed even with a previously constructed store
    valid_store = _make_store()
    cand_valid = {
        "sport": "NBA", "event_id": "evt-1", "player_id": "p1", "role": "STARTER",
        "stat_type": "PRA", "exact_line": 29.5, "direction": "MORE",
        "decision_as_of_utc": ASOF, "event_start_utc": START,
        "artifact": art_plain, "artifact_sha256": artifact_digest(art_plain),
        "opportunity_adjustment": _verified_opp_adj(store=valid_store, kind="MINUTES_SHIFT", expected_minutes_delta=3.0),
    }
    monkeypatch.delenv(EVIDENCE_HMAC_KEY_ENV_VAR, raising=False)
    res_no_env = score_regime_nb_copula_candidate(cand_valid, simulation_count=10_000, seed=17, evidence_verifier=valid_store)
    assert res_no_env["status"] == "HOLD_OPPORTUNITY_UNSUPPORTED"
    assert res_no_env["blocker"] == "OPPORTUNITY_EVIDENCE_VERIFIER_UNAVAILABLE"
    assert res_no_env["can_execute"] is False
