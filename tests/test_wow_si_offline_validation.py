"""Synthetic regressions for exact source blob e6b8adb75ce3eaa2df67046d2f9fd6aae3e1e0a2."""
import numpy as np
import pandas as pd
import pytest
from wow.training import calibrate_offline as model


def fixture(*, real_holdout=False, overlap=False, sparse=False, sport='nba'):
    rng = np.random.default_rng(10)
    rows = []
    for i in range(200):
        train = i < 160
        if train:
            day = pd.Timestamp('2025-11-01') + pd.Timedelta(days=0 if sparse else i // 4)
        else:
            day = pd.Timestamp('2025-11-15' if overlap else '2026-10-01') + pd.Timedelta(days=(i-160)//4)
        avg = float(3 + i % 7) if sport == 'nba' else float(70 + i % 30)
        actual = avg + (2 if i % 4 == 0 else -1)
        rows.append(dict(stat_category='player-turnovers' if sport=='nba' else 'rushing-yards',
                         game_date=day.isoformat(), season='25/26' if train else '26/27',
                         prior_games_played=8, prior_5g_minutes=25+i%5,
                         prior_5g_avg=avg + rng.uniform(-1,1), prior_10g_avg=avg,
                         actual_value=actual, closing_line=avg+0.5 if real_holdout and not train else np.nan,
                         is_home=i%2, prior_5g_fga=8+i%9,
                         pm_zone_edge=np.nan if i<45 else float(i%13),
                         prior_4g_opp_share=(i%5)/10,
                         prior_4g_target_carry_share=(i%7)/10))
    return pd.DataFrame(rows)


def test_grouped_folds_exclude_same_day_and_full_gap():
    days = pd.date_range('2025-11-01',periods=36,tz='UTC').repeat(4)
    folds = model.chronological_day_splits(days)
    assert len(folds)==5
    for a,b in folds:
        assert len(a)>0 and len(b)>1
        assert days[a].max() < days[b].min()-pd.Timedelta(days=1)
        assert set(days[a]).isdisjoint(set(days[b]))


def test_invalid_chronology_is_rejected():
    days = pd.date_range('2025-11-01',periods=36,tz='UTC').repeat(4)
    with pytest.raises(ValueError,match='chronolog'):
        model.chronological_day_splits(days[::-1])


def test_real_training_path_uses_past_only_feature_selection_and_baseline():
    result = model.calibrate_market(fixture(),'nba','player-turnovers')
    assert result['validation_protocol']=='GROUPED_UTC_DAY_FOLD_PREPROCESSING_V1'
    assert 'pm_zone_edge' not in result['active_features']
    assert result['holdout_metrics']['frozen_baseline_rate']==0.25
    assert result['holdout_metrics']['frozen_baseline_brier']==0.1875
    assert result['holdout_metrics']['holdout_oracle_brier']==result['holdout_metrics']['baseline_brier']
    assert result['holdout_metrics']['holdout_inputs_complete'] is True
    assert result['holdout_metrics']['holdout_incomplete_frac'] == 0.0
    assert len(result['active_features'])==len(result['std_coefs'])==len(result['impute_medians'])


def test_holdout_oracle_brier_does_not_control_gate():
    """P0-1: beat/lose oracle must not flip gate; frozen Brier alone controls probability side."""
    # Beats holdout oracle, loses frozen → fail (legacy gate would have needed oracle win)
    assert model.evaluate_candidate_gate(
        model_rmse=1.0,
        baseline_rmse=1.2,
        within_1sd=0.70,
        theo_1sd=0.68,
        brier=0.10,  # would beat oracle 0.15
        frozen_brier=0.09,  # loses frozen
        holdout_inputs_complete=True,
    ) is False
    # Loses holdout oracle, beats frozen → pass when other conditions hold
    assert model.evaluate_candidate_gate(
        model_rmse=1.0,
        baseline_rmse=1.2,
        within_1sd=0.70,
        theo_1sd=0.68,
        brier=0.16,  # loses oracle 0.15
        frozen_brier=0.20,  # beats frozen
        holdout_inputs_complete=True,
    ) is True
    # Incomplete holdout features always fail closed
    assert model.evaluate_candidate_gate(
        model_rmse=1.0,
        baseline_rmse=1.2,
        within_1sd=0.70,
        theo_1sd=0.68,
        brier=0.05,
        frozen_brier=0.20,
        holdout_inputs_complete=False,
    ) is False


def test_missing_holdout_features_fail_gate_without_median_qualification():
    """P0-3: pre-imputation NaNs on holdout active features hold the candidate."""
    source = fixture()
    # Inject missingness into a non-filter feature that remains active after selection.
    # prior_5g_avg/prior_10g_avg NaNs are dropped by filter_eligible_rows; use prior_5g_fga.
    holdout = source['season'] == '26/27'
    source.loc[holdout, 'prior_5g_fga'] = np.nan
    result = model.calibrate_market(source, 'nba', 'player-turnovers')
    assert 'prior_5g_fga' in result['active_features']
    assert result['gate_passed'] is False
    assert result['holdout_metrics']['holdout_inputs_complete'] is False
    assert result['holdout_metrics']['holdout_incomplete_frac'] > 0.0
    assert result['status'] == 'HOLD_FAILED_GATE'


def test_pseudo_line_never_enters_candidate_gate():
    """Pseudo prior-10g diagnostics must never certify a candidate market."""
    result = model.calibrate_market(fixture(), 'nba', 'player-turnovers')
    assert result['holdout_metrics']['line_eval_mode'] == 'pseudo_line_prior10g'
    assert result['gate_passed'] is False
    assert result['status'] != 'CERTIFIED_CANDIDATE'
    assert result['status'] == 'HOLD_FAILED_GATE'


def test_missing_features_outside_real_line_subset_hold_entire_cohort():
    """Missing features on unpriced holdout rows still hold the whole cohort.

    Completeness is judged on all X_val, not only rows with closing_line.
    """
    source = fixture(real_holdout=True)
    holdout_idx = source.index[source['season'] == '26/27']
    # Keep >=30 priced lines; clear price + inject NaNs on a small unpriced subset.
    clear = holdout_idx[-5:]
    source.loc[clear, 'closing_line'] = np.nan
    source.loc[clear, 'prior_5g_fga'] = np.nan
    result = model.calibrate_market(source, 'nba', 'player-turnovers')
    assert result['holdout_metrics']['line_eval_mode'] == 'real_closing_lines'
    assert 'prior_5g_fga' in result['active_features']
    assert result['holdout_metrics']['holdout_inputs_complete'] is False
    assert result['holdout_metrics']['holdout_incomplete_frac'] > 0.0
    assert result['gate_passed'] is False
    assert result['status'] == 'HOLD_FAILED_GATE'


def test_overlapping_outer_holdout_is_blocked():
    result=model.calibrate_market(fixture(overlap=True),'nba','player-turnovers')
    assert result['status']=='HOLD_INVALID_CHRONOLOGY'
    assert result['gate_passed'] is False


def test_too_few_distinct_dates_is_blocked():
    result=model.calibrate_market(fixture(sparse=True),'nba','player-turnovers')
    assert result['status']=='HOLD_INVALID_CHRONOLOGY'
    assert result['gate_passed'] is False


def test_actual_line_mode_does_not_borrow_pseudo_baseline():
    result=model.calibrate_market(fixture(real_holdout=True),'nba','player-turnovers')
    m=result['holdout_metrics']
    assert m['line_eval_mode']=='real_closing_lines'
    assert m['frozen_baseline_brier'] is None
    assert m['frozen_baseline_n']==0
    assert result['gate_passed'] is False


def test_existing_nfl_distribution_still_fits_and_exports():
    result=model.calibrate_market(fixture(sport='nfl'),'nfl','rushing-yards')
    assert result['distribution']=='ridge_gamma'
    assert result['validation_protocol']=='GROUPED_UTC_DAY_FOLD_PREPROCESSING_V1'
    assert result['holdout_metrics']['frozen_baseline_rate']==0.25
    assert result['var_floor']>0
    assert len(result['active_features'])==len(result['std_coefs'])


def test_actual_pipeline_preprocessors_fit_only_on_fold_training_rows(monkeypatch):
    from sklearn.impute import SimpleImputer
    from sklearn.preprocessing import StandardScaler
    seen_imputers, seen_scalers = [], []

    class RecordingImputer(SimpleImputer):
        def fit(self, X, y=None):
            result = super().fit(X, y)
            seen_imputers.append((len(X), self.statistics_.copy()))
            return result

    class RecordingScaler(StandardScaler):
        def fit(self, X, y=None, sample_weight=None):
            result = super().fit(X, y, sample_weight=sample_weight)
            seen_scalers.append((len(X), self.mean_.copy()))
            return result

    monkeypatch.setattr(model, 'SimpleImputer', RecordingImputer)
    monkeypatch.setattr(model, 'StandardScaler', RecordingScaler)
    source = fixture()
    result = model.calibrate_market(source, 'nba', 'player-turnovers')
    train = model.filter_eligible_rows(source, 'nba', 'player-turnovers')
    train = train[train.season=='25/26']
    X = train[result['active_features']].to_numpy(float)
    folds = model.chronological_day_splits(train.game_date)
    expected = []
    for a in [x[0] for x in folds] + [np.arange(len(X))]:
        x = X[a].copy()
        med = np.nanmedian(x, axis=0)
        filled = np.where(np.isnan(x), med, x)
        expected.append((len(x), med, filled.mean(axis=0)))
    assert len(seen_imputers) == len(seen_scalers) == 151
    for (n, med), (n2, mean) in zip(seen_imputers, seen_scalers):
        assert n == n2
        assert any(n == size and np.allclose(med, m) and np.allclose(mean, avg)
                   for size, m, avg in expected)
    assert sum(n==len(X) for n,_ in seen_imputers)==1
    assert sum(n==len(X) for n,_ in seen_scalers)==1



def test_run_calibration_refuses_to_fit_without_trusted_source_provenance_verifier(tmp_path, monkeypatch):
    import wow.training.calibrate_offline as trainer

    monkeypatch.setattr(
        trainer,
        "read_parquet_safe",
        lambda *_args, **_kwargs: pytest.fail("trainer attempted to read/fit without provenance verifier"),
    )
    output_dir = tmp_path / "candidate-artifacts"
    with pytest.raises(RuntimeError, match="OFFLINE_PROP_SOURCE_PROVENANCE_UNVERIFIED"):
        trainer.run_calibration(tmp_path, "missing-source-run", output_dir, ["nba"])
    assert not output_dir.exists()

