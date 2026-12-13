from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from v17 import nba_scalar_fitted_candidate as existing_scalar
from v17.nba_chunk2 import (
    CAN_EXECUTE,
    DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS,
    PROBABILITY_PUBLISHABLE,
    TERMINAL_AUTHORITY,
)
from v17.nba_chunk2.chronological_validator import ChronologicalValidationError
from v17.nba_chunk2.nba_partial_game_specialist import (
    NBAPartialPropObservation,
    NBAPartialTeamObservation,
    assert_period_isolated,
    fit_partial_game_player_prop_specialist,
    fit_partial_game_team_specialist,
    score_partial_game_player_prop,
    score_partial_game_team_market,
)
from v17.nba_chunk2.nba_prop_9market_specialist import (
    NBA_9_MARKETS,
    NBAPregamePlayerEvidence,
    NBAPropObservation,
    canonical_nba_market,
    fit_nba_9market_specialist,
    project_minutes_distribution,
    score_nba_9market_prop,
    simulate_joint_box_draws,
)


def _synthetic_nba_9market_dataset(n_games: int = 45) -> list[NBAPropObservation]:
    """Deterministic fixture corpus strictly tagged for contract & holdout pipeline testing."""
    rng = np.random.default_rng(20261213)
    base_dt = datetime(2026, 10, 25, 23, 0, tzinfo=timezone.utc)
    obs: list[NBAPropObservation] = []
    for g in range(n_games):
        start_dt = base_dt + timedelta(days=g)
        cap_dt = start_dt - timedelta(hours=2)
        pace = float(rng.normal(99.5, 3.0))
        def_z = float(rng.normal(0.0, 0.9))
        margin = float(rng.normal(2.0, 6.0))
        ev = NBAPregamePlayerEvidence(
            event_id=f"NBA_FIXTURE_EVT_{g:04d}",
            player_id="NBA_PLAYER_001",
            team_id="BOS",
            opponent_team_id="ATL",
            captured_at_utc=cap_dt.isoformat(),
            event_start_time_utc=start_dt.isoformat(),
            injury_report_verified=True,
            confirmed_starters_verified=True,
            player_active_status="ACTIVE",
            is_starter=True,
            sample_games=18,
            season_minutes_avg=34.0,
            l5_minutes_avg=33.5,
            l5_blowout_games=1,
            is_elimination_or_cup_final=False,
            expected_team_margin=margin,
            margin_std=11.0,
            overtime_prob=0.06,
            foul_trouble_prob=0.10,
            pts_per_min=0.68,
            three_pm_per_min=0.085,
            reb_per_min=0.19,
            ast_per_min=0.16,
            stl_per_min=0.035,
            blk_per_min=0.025,
            tov_per_min=0.075,
            prior_pts_per_min=0.64,
            prior_three_pm_per_min=0.080,
            prior_reb_per_min=0.18,
            prior_ast_per_min=0.15,
            prior_stl_per_min=0.032,
            prior_blk_per_min=0.022,
            prior_tov_per_min=0.072,
            on_off_usage_delta=0.02,
            expected_game_pace=pace,
            opponent_def_rating_z=def_z,
            opponent_pnr_scheme="MIXED",
        )
        # Generate physically coherent outcome (3*3PM <= PTS)
        mins = float(np.clip(rng.normal(33.5, 3.5), 14.0, 44.0))
        tpm = int(rng.poisson(max(0.2, mins * (pace / 99.0) * 0.085)))
        other_pts = int(rng.poisson(max(1.0, mins * (pace / 99.0) * (0.68 - 3.0 * 0.085))))
        pts = other_pts + 3 * tpm
        reb = int(rng.poisson(max(0.5, mins * (pace / 99.0) * 0.19)))
        ast = int(rng.poisson(max(0.5, mins * (pace / 99.0) * 0.16)))
        stl = int(rng.poisson(max(0.1, mins * 0.035)))
        blk = int(rng.poisson(max(0.1, mins * 0.025)))
        tov = int(rng.poisson(max(0.2, mins * 0.075)))
        box = {
            "points": float(pts),
            "rebounds": float(reb),
            "assists": float(ast),
            "three_pointers_made": float(tpm),
            "steals": float(stl),
            "blocks": float(blk),
            "turnovers": float(tov),
        }
        market_lines = {
            "POINTS": 22.5,
            "REBOUNDS": 6.5,
            "ASSISTS": 5.5,
            "PRA": 34.5,
            "POINTS_REBOUNDS": 28.5,
            "POINTS_ASSISTS": 27.5,
            "REBOUNDS_ASSISTS": 11.5,
            "THREE_POINTERS_MADE": 2.5,
            "FANTASY_SCORE": 38.5,
        }
        for mkt, ln in market_lines.items():
            for side in ("MORE", "LESS"):
                obs.append(NBAPropObservation(evidence=ev, stat_type=mkt, line=ln, direction=side, actual_box=box))
    return obs


def _synthetic_partial_team_dataset(period: str, n_games: int = 80) -> list[NBAPartialTeamObservation]:
    rng = np.random.default_rng(777 if period == "1Q" else 888)
    base_dt = datetime(2026, 10, 25, 23, 0, tzinfo=timezone.utc)
    rows: list[NBAPartialTeamObservation] = []
    for g in range(n_games):
        start_dt = base_dt + timedelta(days=g)
        cap_dt = start_dt - timedelta(hours=1)
        net_diff = float(rng.normal(0.0, 5.0))
        pace = float(rng.normal(99.5, 3.0))
        starter_diff = float(rng.normal(0.0, 4.0))
        bench_diff = float(rng.normal(0.0, 3.0))
        rest_diff = float(rng.choice([-1.0, 0.0, 1.0]))
        home_flag = 1.0
        inj_diff = float(rng.normal(0.0, 1.5))
        feats = {
            "period_net_rtg_diff": net_diff,
            "period_pace_proj": pace,
            "starter_net_rtg_diff": starter_diff,
            "rest_diff": rest_diff,
            "home_flag": home_flag,
            "injury_impact_diff": inj_diff,
        }
        if period == "1H":
            feats["bench_unit_net_rtg_diff"] = bench_diff
            true_margin = 1.4 + 0.45 * net_diff + 0.30 * starter_diff + 0.25 * bench_diff + 0.4 * inj_diff
            true_total = 112.0 + 0.85 * (pace - 99.5)
            sigma_m, sigma_t = 7.5, 9.0
            sp_line, tot_line = -1.5, 112.5
        else:
            true_margin = 0.8 + 0.32 * net_diff + 0.28 * starter_diff + 0.3 * inj_diff
            true_total = 56.5 + 0.45 * (pace - 99.5)
            sigma_m, sigma_t = 5.2, 6.2
            sp_line, tot_line = -0.5, 56.5

        act_m = int(round(float(rng.normal(true_margin, sigma_m))))
        act_t = max(20, int(round(float(rng.normal(true_total, sigma_t)))))
        home_pts = max(10, (act_t + act_m) // 2)
        away_pts = max(10, act_t - home_pts)
        rows.append(
            NBAPartialTeamObservation(
                event_id=f"NBA_{period}_EVT_{g:04d}",
                period_scope=period,
                captured_at_utc=cap_dt.isoformat(),
                event_start_time_utc=start_dt.isoformat(),
                injury_report_verified=True,
                confirmed_starters_verified=True,
                features=feats,
                spread_line=sp_line,
                total_line=tot_line,
                actual_home_points=home_pts,
                actual_away_points=away_pts,
            )
        )
    return rows


def _synthetic_partial_prop_dataset(period: str, stat: str, n_games: int = 80) -> list[NBAPartialPropObservation]:
    rng = np.random.default_rng(111 if period == "1Q" else 222)
    base_dt = datetime(2026, 10, 25, 23, 0, tzinfo=timezone.utc)
    rows: list[NBAPartialPropObservation] = []
    exp_m = 9.5 if period == "1Q" else 17.5
    line = 6.5 if period == "1Q" else 12.5
    for g in range(n_games):
        start_dt = base_dt + timedelta(days=g)
        cap_dt = start_dt - timedelta(hours=1)
        actual = float(rng.poisson(exp_m * 0.72))
        for side in ("MORE", "LESS"):
            rows.append(
                NBAPartialPropObservation(
                    event_id=f"NBA_{period}_PROP_{g:04d}",
                    player_id="NBA_PLAYER_001",
                    period_scope=period,
                    stat_type=stat,
                    captured_at_utc=cap_dt.isoformat(),
                    event_start_time_utc=start_dt.isoformat(),
                    injury_report_verified=True,
                    confirmed_starters_verified=True,
                    is_starter=True,
                    expected_period_minutes=exp_m,
                    period_rate_per_min=0.72,
                    early_foul_bench_prob=0.12,
                    pace_factor=1.0,
                    line=line,
                    direction=side,
                    actual_value=actual,
                )
            )
    return rows


def test_governance_invariants_and_reuse_of_existing_scalar_markets() -> None:
    assert CAN_EXECUTE is False
    assert DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS is True
    assert TERMINAL_AUTHORITY == "V17_TERMINAL_REDUCER"
    assert PROBABILITY_PUBLISHABLE is False
    for existing_mkt in existing_scalar.COMPONENTS_BY_STAT:
        assert existing_mkt in NBA_9_MARKETS
    assert "THREE_POINTERS_MADE" in NBA_9_MARKETS
    assert "FANTASY_SCORE" in NBA_9_MARKETS
    assert len(NBA_9_MARKETS) == 9
    assert canonical_nba_market("3PM") == "THREE_POINTERS_MADE"
    assert canonical_nba_market("Fantasy") == "FANTASY_SCORE"


def test_joint_box_physical_coherence_and_blowout_minutes_filter() -> None:
    obs = _synthetic_nba_9market_dataset(n_games=5)[0]
    draws = simulate_joint_box_draws(
        obs.evidence,
        eb_shrinkage_k=6.0,
        dispersion={
            "other_pts": 0.06,
            "three_pointers_made": 0.08,
            "rebounds": 0.06,
            "assists": 0.08,
            "steals": 0.09,
            "blocks": 0.09,
            "turnovers": 0.08,
        },
        pace_elasticity=0.85,
        def_rating_beta=0.045,
        n_sims=3000,
        seed=99,
    )
    assert np.all(draws["points"] >= 3.0 * draws["three_pointers_made"])

    # Blowout-rest filter: L5 dip with >=2 blowout games must not collapse minutes like true role demotion
    blowout_dip = replace(obs.evidence, l5_minutes_avg=26.0, l5_blowout_games=3)
    true_demotion = replace(obs.evidence, l5_minutes_avg=26.0, l5_blowout_games=0)
    m_blow = project_minutes_distribution(blowout_dip, 3000, np.random.default_rng(7))
    m_demo = project_minutes_distribution(true_demotion, 3000, np.random.default_rng(7))
    assert float(np.mean(m_blow)) > float(np.mean(m_demo)) + 1.5


def test_nba_9market_chronological_fit_unpooled_calibration_and_holdout() -> None:
    dataset = _synthetic_nba_9market_dataset(n_games=45)
    artifact, metrics = fit_nba_9market_specialist(dataset, n_sims=1000, seed=42)

    assert artifact.can_execute is False
    assert artifact.probability_publishable is False
    assert artifact.terminal_authority == "V17_TERMINAL_REDUCER"
    assert len(artifact.calibrators) == 18  # 9 markets x 2 unpooled directions

    for mkt in NBA_9_MARKETS:
        assert f"{mkt}__MORE" in artifact.calibrators
        assert f"{mkt}__LESS" in artifact.calibrators
        assert f"{mkt}__MORE" in metrics
        assert f"{mkt}__LESS" in metrics
        m_more = metrics[f"{mkt}__MORE"]
        assert m_more.scored_non_push > 0
        assert 0.0 <= m_more.brier_score <= 0.5
        assert m_more.coverage == pytest.approx(1.0)

    sample = dataset[-1]
    scored = score_nba_9market_prop(artifact, sample.evidence, "3PM", 2.5, "MORE", n_sims=1500, seed=11)
    assert 0.0 <= scored["calibrated_probability_lower_bound"] <= scored["calibrated_probability"] <= scored["calibrated_probability_upper_bound"] <= 1.0
    assert abs((scored["p_more_raw"] + scored["p_push_raw"] + scored["p_less_raw"]) - 1.0) < 1e-9


def test_nba_props_fail_closed_on_leakage_unconfirmed_starters_and_invalid_lines() -> None:
    dataset = _synthetic_nba_9market_dataset(n_games=45)
    artifact, _ = fit_nba_9market_specialist(dataset, n_sims=800, seed=42)
    base_ev = dataset[-1].evidence

    leaky = replace(base_ev, captured_at_utc=base_ev.event_start_time_utc)
    with pytest.raises(ChronologicalValidationError) as exc1:
        score_nba_9market_prop(artifact, leaky, "POINTS", 22.5, "MORE")
    assert exc1.value.code == "TEMPORAL_LEAKAGE_DETECTED"

    unconfirmed = replace(base_ev, confirmed_starters_verified=False)
    with pytest.raises(ChronologicalValidationError) as exc2:
        score_nba_9market_prop(artifact, unconfirmed, "POINTS", 22.5, "MORE")
    assert exc2.value.code == "MODEL_INPUTS_INSUFFICIENT"

    with pytest.raises(ChronologicalValidationError) as exc3:
        score_nba_9market_prop(artifact, base_ev, "POINTS", float("nan"), "MORE")
    assert exc3.value.code == "INVALID_LINE"


def test_partial_game_1q_and_1h_team_and_prop_models_and_no_full_game_substitution() -> None:
    q1_obs = _synthetic_partial_team_dataset("1Q", n_games=70)
    h1_obs = _synthetic_partial_team_dataset("1H", n_games=70)
    q1_art, q1_metrics = fit_partial_game_team_specialist("1Q", q1_obs)
    h1_art, h1_metrics = fit_partial_game_team_specialist("1H", h1_obs)

    assert len(q1_metrics) == 6  # 1Q ML/SPREAD/TOTAL x 2 sides
    assert len(h1_metrics) == 6  # 1H ML/SPREAD/TOTAL x 2 sides
    assert q1_art.allows_full_game_substitution is False
    assert h1_art.allows_full_game_substitution is False

    # Hard negative security tests: NEVER allow FULL_GAME or cross-period substitution
    with pytest.raises(ChronologicalValidationError) as exc_fg:
        assert_period_isolated("1Q", "FULL_GAME")
    assert exc_fg.value.code == "PARTIAL_GAME_FULL_GAME_SUBSTITUTION_FORBIDDEN"

    with pytest.raises(ChronologicalValidationError) as exc_cross:
        score_partial_game_team_market(h1_art, "1Q", "1Q_SPREAD", "HOME", -0.5, q1_obs[-1])
    assert exc_cross.value.code == "PARTIAL_GAME_PERIOD_MISMATCH"

    # Partial-game player props (1Q & 1H)
    q1_prop_obs = _synthetic_partial_prop_dataset("1Q", "POINTS", n_games=70)
    q1_prop_art, q1_prop_metrics = fit_partial_game_player_prop_specialist("1Q", "POINTS", q1_prop_obs, n_sims=1000)
    assert "1Q_POINTS__MORE" in q1_prop_metrics
    assert "1Q_POINTS__LESS" in q1_prop_metrics

    h1_prop_obs = _synthetic_partial_prop_dataset("1H", "POINTS", n_games=70)
    with pytest.raises(ChronologicalValidationError) as exc_prop_cross:
        score_partial_game_player_prop(q1_prop_art, "1H", h1_prop_obs[-1])
    assert exc_prop_cross.value.code == "PARTIAL_GAME_PERIOD_MISMATCH"


def test_chunk3_validator_rejects_bad_probs_nonbinary_labels_failed_optimizer_and_empty_holdouts(monkeypatch) -> None:
    from types import SimpleNamespace
    from v17.nba_chunk2 import chronological_validator as cv

    with pytest.raises(ChronologicalValidationError) as exc_lo:
        cv.fit_platt_calibrator("BAD_PROB_LO", [-0.05, 0.6], [0.0, 1.0])
    assert exc_lo.value.code == "CALIBRATION_PROBABILITY_OUT_OF_RANGE"

    with pytest.raises(ChronologicalValidationError) as exc_hi:
        cv.fit_platt_calibrator("BAD_PROB_HI", [0.4, 1.05], [0.0, 1.0])
    assert exc_hi.value.code == "CALIBRATION_PROBABILITY_OUT_OF_RANGE"

    with pytest.raises(ChronologicalValidationError) as exc_lbl:
        cv.fit_platt_calibrator("BAD_LABEL", [0.4, 0.6], [0.0, 0.5])
    assert exc_lbl.value.code == "CALIBRATION_NON_BINARY_OUTCOME"

    empty_m = cv.evaluate_holdout_predictions("EMPTY_HOLDOUT", [])
    assert empty_m.metrics_valid is False
    assert empty_m.brier_score is None
    assert empty_m.log_loss is None
    assert empty_m.calibration_error_ece is None
    assert empty_m.coverage == 0.0

    push_only_m = cv.evaluate_holdout_predictions(
        "PUSH_ONLY",
        [{"calibrated_probability": 0.55, "calibrated_lower_bound": 0.45, "outcome": 0.0, "is_push": True}],
    )
    assert push_only_m.metrics_valid is False
    assert push_only_m.brier_score is None

    monkeypatch.setattr(
        cv,
        "minimize",
        lambda *args, **kwargs: SimpleNamespace(success=False, x=np.array([1.0, 0.0]), message="forced failure"),
    )
    with pytest.raises(ChronologicalValidationError) as exc_opt:
        cv.fit_platt_calibrator("OPT_FAIL", [0.3, 0.7, 0.6, 0.4], [0.0, 1.0, 1.0, 0.0])
    assert exc_opt.value.code == "CALIBRATION_OPTIMIZER_FAILED"


def test_chunk3_nested_chronological_l2_selection_is_scale_consistent() -> None:
    from v17.nba_chunk2.chronological_validator import select_platt_calibrator_nested_chronological

    rng = np.random.default_rng(1234)
    base_dt = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    times = [base_dt + timedelta(days=i) for i in range(60)]
    probs = list(np.clip(rng.uniform(0.35, 0.75, size=60), 0.05, 0.95))
    outcomes = [float(rng.random() < p) for p in probs]

    cal, receipt = select_platt_calibrator_nested_chronological("SYNTH_NESTED", times, probs, outcomes)
    assert cal.normalize_l2_by_n is False
    assert receipt["inner_train_rows"] >= 10
    assert receipt["inner_val_rows"] >= 5
    assert receipt["selected_l2_unscaled"] in (0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5)
