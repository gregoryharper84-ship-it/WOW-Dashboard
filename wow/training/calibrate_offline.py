import argparse
import hashlib
import json
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from scipy.optimize import nnls
from scipy.stats import gamma, nbinom, norm, poisson

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from wow.governance.v17_evidence_verifier import (
    SourceProvenanceVerification,
    SourceProvenanceVerifier,
    source_provenance_verification_errors,
)
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, root_mean_squared_error
from sklearn.model_selection import GridSearchCV, TimeSeriesSplit
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

Sport = Literal["nba", "nfl"]

CANDIDATE_FEATURES: dict[Sport, list[str]] = {
    "nba": [
        "prior_5g_avg",
        "prior_10g_avg",
        "prior_5g_minutes",
        "prior_5g_fga",
        "is_home",
        "opp_overall_def_edge",
        "pm_zone_edge",
        "pm_play_type_edge",
    ],
    "nfl": [
        "prior_5g_avg",
        "prior_10g_avg",
        "prior_4g_opp_share",
        "prior_4g_target_carry_share",
        "is_home",
        "opp_overall_def_edge",
    ],
}

NB2_MARKETS = {
    "player-threes",
    "player-blocks",
    "player-steals",
    "player-turnovers",
    "player-fta",
    "player-assists",
    "player-rebounds",
    "passing-tds",
    "receptions",
    "targets",
}

GAMMA_MARKETS = {
    "receiving-yards",
    "rushing-yards",
    "rushing-attempts",
    "player-points",
    "pts-ast",
    "pts-reb",
    "pts-reb-ast",
    "reb-ast",
}

# Prevents NFL cross-position zero-inflation (e.g., WRs in passing-yards)
NFL_ACTIVE_PRIOR_MIN: dict[str, float] = {
    "passing-yards": 50.0,
    "passing-tds": 0.2,
    "rushing-yards": 8.0,
    "rushing-attempts": 2.0,
    "receiving-yards": 8.0,
    "receptions": 0.8,
    "targets": 1.2,
}

TRAIN_SEASON_WEIGHTS = {"24/25": 0.50, "25/26": 1.00}


def distribution_for_market(market: str) -> str:
    if market in NB2_MARKETS:
        return "ridge_nb2"
    if market in GAMMA_MARKETS:
        return "ridge_gamma"
    return "ridge_hetero_normal"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_parquet_safe(path: Path) -> pd.DataFrame:
    for engine in ("pyarrow", "fastparquet"):
        try:
            return pd.read_parquet(path, engine=engine)
        except Exception:
            continue
    return pd.read_parquet(path)


def filter_eligible_rows(df: pd.DataFrame, sport: Sport, market: str) -> pd.DataFrame:
    sub = df[df["stat_category"] == market].copy()
    if sport == "nba":
        sub = sub[
            (sub["prior_games_played"] >= 3)
            & (sub["prior_5g_minutes"].fillna(0) >= 10.0)
            & sub["prior_5g_avg"].notnull()
            & sub["prior_10g_avg"].notnull()
        ]
    else:
        min_prior = NFL_ACTIVE_PRIOR_MIN.get(market, 1.0)
        sub = sub[
            (sub["prior_games_played"] >= 2)
            & (sub["prior_10g_avg"].fillna(0) >= min_prior)
            & sub["prior_5g_avg"].notnull()
        ]
    return sub.sort_values("game_date").reset_index(drop=True)


def select_live_features(train_df: pd.DataFrame, candidates: list[str]) -> list[str]:
    active: list[str] = []
    for col in candidates:
        if col not in train_df.columns:
            continue
        series = train_df[col]
        if series.notnull().mean() < 0.50:
            continue
        vals = pd.to_numeric(series.astype(float), errors="coerce")
        if vals.std(skipna=True) is not None and vals.std(skipna=True) > 1e-6:
            active.append(col)
    return active


def fit_heteroskedastic_sigma(mu_train: np.ndarray, resid_train: np.ndarray) -> tuple[float, float, float]:
    """Fits Var(y | mu) = b0 + b1 * max(mu, 0) with non-negative coefficients."""
    sq_err = resid_train ** 2
    design = np.column_stack([np.ones_like(mu_train), np.maximum(mu_train, 0.0)])
    coef, _ = nnls(design, sq_err)
    var_floor = max(float(np.percentile(sq_err, 15)), 0.25)
    return float(coef[0]), float(coef[1]), var_floor


def eval_hetero_sigma(mu: np.ndarray, b0: float, b1: float, var_floor: float) -> np.ndarray:
    return np.sqrt(np.maximum(var_floor, b0 + b1 * np.maximum(mu, 0.0)))


def fit_nb2_alpha(y_train: np.ndarray, mu_train: np.ndarray) -> float:
    """Method-of-moments NB2 overdispersion: Var(Y) = mu + alpha * mu^2."""
    mu_safe = np.maximum(mu_train, 1e-4)
    num = float(np.mean((y_train - mu_safe) ** 2 - mu_safe))
    den = float(np.mean(mu_safe ** 2))
    return max(0.0, num / max(den, 1e-6))


def nb2_prob_over(lines: np.ndarray, mu: np.ndarray, alpha: float) -> np.ndarray:
    """Exact discrete P(Y > line) under NB2 (or Poisson if alpha <= 1e-4)."""
    k = np.floor(lines).astype(int)
    mu_safe = np.maximum(mu, 1e-4)
    if alpha <= 1e-4:
        return 1.0 - poisson.cdf(k, mu_safe)
    r = 1.0 / alpha
    p = r / (r + mu_safe)
    return 1.0 - nbinom.cdf(k, r, p)


def gamma_prob_over(lines: np.ndarray, mu: np.ndarray, sigma: np.ndarray) -> np.ndarray:
    mu_s = np.maximum(mu, 0.05)
    var_s = np.maximum(sigma ** 2, 1e-4)
    k = (mu_s ** 2) / var_s
    theta = var_s / mu_s
    return 1.0 - gamma.cdf(lines, a=k, scale=theta)


def theoretical_1sd_coverage(dist: str, mu: np.ndarray, sigma: np.ndarray, alpha: float = 0.0) -> float:
    """Computes expected P(|Y - mu| <= sigma) under the market's own distribution."""
    mu_s = np.maximum(mu, 0.05)
    sig_s = np.maximum(sigma, 1e-4)
    if dist == "ridge_nb2":
        hi = np.floor(mu_s + sig_s)
        lo = np.ceil(mu_s - sig_s) - 1.0
        if alpha <= 1e-4:
            cov = poisson.cdf(hi, mu_s) - np.where(lo >= 0, poisson.cdf(lo, mu_s), 0.0)
        else:
            r = 1.0 / alpha
            p = r / (r + mu_s)
            cov = nbinom.cdf(hi, r, p) - np.where(lo >= 0, nbinom.cdf(lo, r, p), 0.0)
        return float(np.mean(cov))
    if dist == "ridge_gamma":
        var_s = sig_s ** 2
        k = (mu_s ** 2) / var_s
        theta = var_s / mu_s
        lo = np.maximum(0.0, mu_s - sig_s)
        cov = gamma.cdf(mu_s + sig_s, a=k, scale=theta) - gamma.cdf(lo, a=k, scale=theta)
        return float(np.mean(cov))
    return 0.6827


def _utc_days(values) -> pd.DatetimeIndex:
    days = pd.DatetimeIndex(pd.to_datetime(values, utc=True, errors="coerce")).normalize()
    if days.hasnans or not days.is_monotonic_increasing:
        raise ValueError("invalid chronological UTC game dates")
    return days


def chronological_day_splits(values) -> list[tuple[np.ndarray, np.ndarray]]:
    """Whole UTC-day folds with one full calendar day excluded before validation."""
    days = _utc_days(values)
    unique_days = days.unique()
    if len(unique_days) < 6:
        raise ValueError("insufficient chronological days for five folds")
    folds = []
    for train_day_ix, val_day_ix in TimeSeriesSplit(n_splits=5).split(unique_days):
        validation_days = unique_days[val_day_ix]
        train_days = unique_days[train_day_ix]
        train_days = train_days[train_days < validation_days[0] - pd.Timedelta(days=1)]
        a = np.flatnonzero(days.isin(train_days))
        b = np.flatnonzero(days.isin(validation_days))
        if len(a) < 2 or len(b) < 2:
            raise ValueError("insufficient chronological rows after embargo")
        folds.append((a, b))
    return folds


def evaluate_candidate_gate(
    *,
    model_rmse: float,
    baseline_rmse: float,
    within_1sd: float,
    theo_1sd: float,
    brier: float,
    frozen_brier: float | None,
    holdout_inputs_complete: bool,
) -> bool:
    """Strict candidate eligibility. Holdout-oracle Brier never participates.

    ``baseline_brier`` / ``holdout_oracle_brier`` remain descriptive diagnostics only.
    Gate control is RMSE improvement, coverage band, frozen training-rate Brier,
    and complete holdout feature evidence (no silent median fill into eligibility).
    """
    return (
        holdout_inputs_complete
        and model_rmse < baseline_rmse
        and abs(within_1sd - theo_1sd) <= 0.08
        and frozen_brier is not None
        and brier < frozen_brier
    )


def calibrate_market(df_sport: pd.DataFrame, sport: Sport, market: str) -> dict:
    sub = filter_eligible_rows(df_sport, sport, market)
    train_df = sub[sub["season"].isin(["24/25", "25/26"])].copy()
    val_df = sub[sub["season"] == "26/27"].copy()

    if len(train_df) < 150 or len(val_df) < 30:
        return {
            "market": market,
            "status": "SKIPPED_INSUFFICIENT_ROWS",
            "train_rows": int(len(train_df)),
            "val_rows": int(len(val_df)),
        }

    try:
        train_days = _utc_days(train_df["game_date"])
        val_days = _utc_days(val_df["game_date"])
        if train_days.max() >= val_days.min() - pd.Timedelta(days=1):
            raise ValueError("outer holdout lacks chronological full-day embargo")
        folds = chronological_day_splits(train_days)
    except ValueError as exc:
        return {"market": market, "status": "HOLD_INVALID_CHRONOLOGY", "gate_passed": False,
                "train_rows": int(len(train_df)), "val_rows": int(len(val_df)), "reason": str(exc)}

    # Select the feature schema using only the earliest training fold, never future folds.
    features = select_live_features(train_df.iloc[folds[0][0]], CANDIDATE_FEATURES[sport])
    if not features:
        return {"market": market, "status": "SKIPPED_NO_VALID_FEATURES"}

    X_train = np.column_stack([pd.to_numeric(train_df[c], errors="coerce").to_numpy() for c in features])
    y_train = train_df["actual_value"].astype(float).to_numpy()
    w_train = train_df["season"].map(TRAIN_SEASON_WEIGHTS).fillna(1.0).to_numpy()
    X_val = np.column_stack([pd.to_numeric(val_df[c], errors="coerce").to_numpy() for c in features])
    y_val = val_df["actual_value"].astype(float).to_numpy()
    baseline_val = val_df["prior_10g_avg"].astype(float).to_numpy()

    # Search around the entire pipeline: imputation and scaling fit inside each fold.
    search = GridSearchCV(Pipeline([
        ("imputer", SimpleImputer(strategy="median", keep_empty_features=True)),
        ("scaler", StandardScaler()),
        ("ridge", Ridge()),
    ]), {"ridge__alpha": np.logspace(-2, 4, 30)}, cv=folds, scoring="r2", error_score="raise")
    search.fit(X_train, y_train, ridge__sample_weight=w_train)
    pipe = search.best_estimator_
    medians = dict(zip(features, pipe.named_steps["imputer"].statistics_))

    pred_train = np.maximum(pipe.predict(X_train), 0.05)
    pred_val = np.maximum(pipe.predict(X_val), 0.05)

    dist_family = distribution_for_market(market)
    alpha_nb2 = 0.0
    if dist_family == "ridge_nb2":
        alpha_nb2 = fit_nb2_alpha(np.maximum(y_train, 0.0), pred_train)
        sigma_val = np.sqrt(pred_val + alpha_nb2 * (pred_val ** 2))
        extra_params = {"nb2_alpha": round(alpha_nb2, 6)}
    else:
        b0, b1, var_floor = fit_heteroskedastic_sigma(pred_train, y_train - pred_train)
        sigma_val = eval_hetero_sigma(pred_val, b0, b1, var_floor)
        extra_params = {
            "var_b0": round(b0, 5),
            "var_b1": round(b1, 5),
            "var_floor": round(var_floor, 5),
        }

    val_resid = y_val - pred_val
    within_1sd = float(np.mean(np.abs(val_resid) / np.maximum(sigma_val, 1e-6) <= 1.0))
    theo_1sd = theoretical_1sd_coverage(dist_family, pred_val, sigma_val, alpha=alpha_nb2)

    model_rmse = float(root_mean_squared_error(y_val, pred_val))
    base_rmse = float(root_mean_squared_error(y_val, baseline_val))
    model_mae = float(mean_absolute_error(y_val, pred_val))
    base_mae = float(mean_absolute_error(y_val, baseline_val))

    has_real_lines = val_df["closing_line"].notnull().sum() >= 30
    if has_real_lines:
        mask = val_df["closing_line"].notnull().to_numpy()
        line_vec = val_df.loc[mask, "closing_line"].astype(float).to_numpy()
        mu_eval = pred_val[mask]
        sig_eval = sigma_val[mask]
        y_over = (y_val[mask] > line_vec).astype(float)
        line_eval_mode = "real_closing_lines"
    else:
        line_vec = baseline_val
        mu_eval = pred_val
        sig_eval = sigma_val
        y_over = (y_val > baseline_val).astype(float)
        line_eval_mode = "pseudo_line_prior10g"

    if dist_family == "ridge_nb2":
        p_over = nb2_prob_over(line_vec, mu_eval, alpha_nb2)
    elif dist_family == "ridge_gamma":
        p_over = gamma_prob_over(line_vec, mu_eval, sig_eval)
    else:
        p_over = 1.0 - norm.cdf((line_vec - mu_eval) / np.maximum(sig_eval, 1e-6))

    brier = float(np.mean((p_over - y_over) ** 2))
    base_rate = float(np.mean(y_over))
    # Holdout-oracle Brier: descriptive diagnostic only. Never controls gate_passed.
    baseline_brier = float(np.mean((base_rate - y_over) ** 2))

    # Freeze comparator on training outcomes using the same strict-over target.
    # Real-line and pseudo-line samples cannot substitute for one another.
    if has_real_lines:
        baseline_rows = train_df[train_df["closing_line"].notnull()]
        baseline_lines = baseline_rows["closing_line"].astype(float).to_numpy()
    else:
        baseline_rows = train_df
        baseline_lines = baseline_rows["prior_10g_avg"].astype(float).to_numpy()
    frozen_n = int(len(baseline_rows))
    frozen_rate = None
    frozen_brier = None
    if frozen_n >= 30:
        frozen_rate = float(np.mean(baseline_rows["actual_value"].astype(float).to_numpy() > baseline_lines))
        frozen_brier = float(np.mean((frozen_rate - y_over) ** 2))

    # Holdout rows used for eligibility must have complete active features.
    # Pipeline median fill must not silently qualify incomplete actual-line evidence.
    # Inspect pre-imputation NaNs on the ENTIRE holdout matrix (all X_val), not only
    # the real-line subset: missing features outside the priced subset still hold
    # the cohort. Pseudo-line diagnostics never enter candidate certification.
    if len(X_val):
        holdout_incomplete_frac = float(np.mean(np.any(np.isnan(X_val), axis=1)))
    else:
        holdout_incomplete_frac = 1.0
    holdout_inputs_complete = holdout_incomplete_frac == 0.0

    gate_passed = bool(has_real_lines) and evaluate_candidate_gate(
        model_rmse=model_rmse,
        baseline_rmse=base_rmse,
        within_1sd=within_1sd,
        theo_1sd=theo_1sd,
        brier=brier,
        frozen_brier=frozen_brier,
        holdout_inputs_complete=holdout_inputs_complete,
    )

    scaler: StandardScaler = pipe.named_steps["scaler"]
    ridge: Ridge = pipe.named_steps["ridge"]

    return {
        "market": market,
        "distribution": dist_family,
        "status": "CERTIFIED_CANDIDATE" if gate_passed else "HOLD_FAILED_GATE",
        "gate_passed": gate_passed,
        "train_rows": int(len(train_df)),
        "val_rows": int(len(val_df)),
        "active_features": features,
        "validation_protocol": "GROUPED_UTC_DAY_FOLD_PREPROCESSING_V1",
        "ridge_alpha": round(float(ridge.alpha), 5),
        "intercept": round(float(ridge.intercept_), 5),
        "std_coefs": {f: round(float(c), 5) for f, c in zip(features, ridge.coef_)},
        "scaler_mean": {f: round(float(m), 5) for f, m in zip(features, scaler.mean_)},
        "scaler_scale": {f: round(float(s), 5) for f, s in zip(features, scaler.scale_)},
        "impute_medians": {f: round(medians[f], 5) for f in features},
        **extra_params,
        "mean_sigma_val": round(float(np.mean(sigma_val)), 4),
        "holdout_metrics": {
            "model_rmse": round(model_rmse, 4),
            "baseline_rmse": round(base_rmse, 4),
            "rmse_improvement_pct": round((1.0 - model_rmse / max(base_rmse, 1e-6)) * 100.0, 2),
            "model_mae": round(model_mae, 4),
            "baseline_mae": round(base_mae, 4),
            "within_1sd_coverage": round(within_1sd, 4),
            "theo_1sd_coverage": round(theo_1sd, 4),
            "brier_score": round(brier, 5),
            "baseline_brier": round(baseline_brier, 5),
            "holdout_oracle_brier": round(baseline_brier, 5),
            "frozen_baseline_n": frozen_n,
            "frozen_baseline_rate": frozen_rate,
            "frozen_baseline_brier": round(frozen_brier, 5) if frozen_brier is not None else None,
            "holdout_inputs_complete": holdout_inputs_complete,
            "holdout_incomplete_frac": round(holdout_incomplete_frac, 5),
            "line_eval_mode": line_eval_mode,
        },
    }


def run_calibration(
    train_dir: Path,
    run_id: str,
    out_dir: Path,
    sports: list[Sport],
    source_provenance_verifier: SourceProvenanceVerifier | None = None,
) -> None:
    if source_provenance_verifier is None:
        raise RuntimeError(
            "OFFLINE_PROP_SOURCE_PROVENANCE_UNVERIFIED: trusted source-capture/rights verifier is unavailable; refusing to fit."
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    receipt = json.loads((train_dir / f"feeder_receipt_{run_id}.json").read_text())

    for sport in sports:
        pq_path = train_dir / f"wow_{sport}_train_{run_id}.parquet"
        actual_sha = sha256_file(pq_path)
        sport_output = receipt.get("outputs", {}).get(sport, {})
        expected_sha = sport_output.get("sha256")
        if actual_sha != expected_sha:
            raise RuntimeError(f"SHA-256 mismatch for {pq_path.name}! Refusing to train.")
        raw_provenance = sport_output.get("source_provenance")
        if not isinstance(raw_provenance, dict):
            raise RuntimeError(
                "OFFLINE_PROP_SOURCE_PROVENANCE_UNVERIFIED: feeder receipt lacks source_provenance."
            )
        verification = source_provenance_verifier(sport, raw_provenance, run_id, actual_sha)
        provenance_errors = source_provenance_verification_errors(
            sport, verification, raw_provenance, run_id, actual_sha
        )
        if provenance_errors:
            raise RuntimeError(
                "OFFLINE_PROP_SOURCE_PROVENANCE_UNVERIFIED: " + "; ".join(provenance_errors)
            )

        df = read_parquet_safe(pq_path)
        markets = sorted(df["stat_category"].dropna().unique().tolist())

        market_results = {}
        passed_markets = []
        for m in markets:
            res = calibrate_market(df, sport, m)
            market_results[m] = res
            if res.get("gate_passed"):
                passed_markets.append(m)

        artifact = {
            "schema_version": "wow_offline_calibration_v3",
            "sport": sport,
            "source_run_id": run_id,
            "source_parquet_sha256": actual_sha,
            "source_provenance": asdict(verification),
            "trained_seasons": ["24/25", "25/26"],
            "holdout_season": "26/27",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "can_execute": False,
            "terminal_authority": "V17_TERMINAL_REDUCER",
            "certified_candidate_markets": passed_markets,
            "markets": market_results,
        }

        out_path = out_dir / f"wow_{sport}_calibrated_v3_{run_id}.json"
        out_path.write_text(json.dumps(artifact, indent=2))
        print(f"[{sport.upper()}] Calibrated {len(markets)} markets ({len(passed_markets)} passed gate) -> {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Calibrate WOW offline NBA & NFL projection/variance v3 artifacts")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--train-dir", type=Path, default=Path("./datasets/wow_training_ready"))
    parser.add_argument("--out-dir", type=Path, default=Path("./artifacts/offline_calibration"))
    parser.add_argument("--sports", nargs="+", choices=["nba", "nfl"], default=["nba", "nfl"])
    args = parser.parse_args()
    run_calibration(args.train_dir, args.run_id, args.out_dir, args.sports)


if __name__ == "__main__":
    main()
