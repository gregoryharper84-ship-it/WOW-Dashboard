from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Mapping, Sequence, Tuple

import numpy as np
from scipy.stats import nbinom, norm

from v17.nba_chunk2.chronological_validator import (
    CAN_EXECUTE,
    DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS,
    PROBABILITY_PUBLISHABLE,
    TERMINAL_AUTHORITY,
    ChronologicalValidationError,
    HoldoutMetrics,
    PlattCalibratorArtifact,
    assert_pregame_chronology,
    canonical_sha256,
    evaluate_holdout_predictions,
    fit_platt_calibrator,
    split_chronological_with_embargo,
)

SUPPORTED_PARTIAL_PERIODS = frozenset({"1Q", "1H"})
PARTIAL_TEAM_MARKETS = frozenset(
    {"1Q_MONEYLINE", "1Q_SPREAD", "1Q_TOTAL", "1H_MONEYLINE", "1H_SPREAD", "1H_TOTAL"}
)
PARTIAL_PROP_STATS = frozenset({"POINTS", "REBOUNDS", "ASSISTS", "PRA", "THREE_POINTERS_MADE"})

PERIOD_TEAM_FEATURES: Dict[str, Tuple[str, ...]] = {
    "1Q": (
        "period_net_rtg_diff",
        "period_pace_proj",
        "starter_net_rtg_diff",
        "rest_diff",
        "home_flag",
        "injury_impact_diff",
    ),
    "1H": (
        "period_net_rtg_diff",
        "period_pace_proj",
        "starter_net_rtg_diff",
        "bench_unit_net_rtg_diff",
        "rest_diff",
        "home_flag",
        "injury_impact_diff",
    ),
}


def assert_period_isolated(requested_period: str, artifact_period_scope: str) -> str:
    """Hard non-substitution guard: full-game or cross-period probabilities are forbidden."""
    req = str(requested_period or "").strip().upper()
    art = str(artifact_period_scope or "").strip().upper()
    if req not in SUPPORTED_PARTIAL_PERIODS:
        raise ChronologicalValidationError("UNSUPPORTED_PARTIAL_PERIOD", f"Expected 1Q or 1H, got {requested_period!r}")
    if art in {"FULL_GAME", "FG", "GAME", ""}:
        raise ChronologicalValidationError(
            "PARTIAL_GAME_FULL_GAME_SUBSTITUTION_FORBIDDEN",
            f"Full-game model ({art!r}) cannot be substituted for partial-game period {req!r}",
        )
    if art != req:
        raise ChronologicalValidationError(
            "PARTIAL_GAME_PERIOD_MISMATCH",
            f"Artifact period_scope={art!r} does not match requested period {req!r}",
        )
    return req


@dataclass(frozen=True)
class NBAPartialTeamObservation:
    event_id: str
    period_scope: str
    captured_at_utc: str
    event_start_time_utc: str
    injury_report_verified: bool
    confirmed_starters_verified: bool
    features: Mapping[str, float]
    spread_line: float
    total_line: float
    actual_home_points: int
    actual_away_points: int


@dataclass(frozen=True)
class NBAPartialTeamArtifact:
    artifact_id: str
    artifact_sha256: str
    period_scope: str
    feature_names: Tuple[str, ...]
    scaler_mean: Tuple[float, ...]
    scaler_scale: Tuple[float, ...]
    margin_weights: Tuple[float, ...]
    margin_intercept: float
    margin_sigma: float
    total_weights: Tuple[float, ...]
    total_intercept: float
    total_sigma: float
    calibrators: Dict[str, PlattCalibratorArtifact]
    data_provenance_tag: str
    allows_full_game_substitution: bool = False
    can_execute: bool = CAN_EXECUTE
    probability_publishable: bool = PROBABILITY_PUBLISHABLE
    terminal_authority: str = TERMINAL_AUTHORITY


def _validate_team_obs(obs: NBAPartialTeamObservation, expected_period: str) -> datetime:
    assert_period_isolated(expected_period, obs.period_scope)
    _, start_dt = assert_pregame_chronology(obs.captured_at_utc, obs.event_start_time_utc)
    if not obs.injury_report_verified or not obs.confirmed_starters_verified:
        raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", "Pregame injury/starter confirmation required")
    for fname in PERIOD_TEAM_FEATURES[expected_period]:
        val = obs.features.get(fname)
        if val is None or not math.isfinite(float(val)):
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", f"Missing/nonfinite feature {fname}")
    return start_dt


def _ridge_fit(X: np.ndarray, y: np.ndarray, l2: float = 2.0) -> Tuple[np.ndarray, float, float]:
    n, d = X.shape
    X_aug = np.hstack([X, np.ones((n, 1))])
    reg = np.eye(d + 1) * l2
    reg[-1, -1] = 0.0
    theta = np.linalg.solve(X_aug.T @ X_aug + reg, X_aug.T @ y)
    preds = X_aug @ theta
    sigma = float(max(2.5, np.std(y - preds, ddof=1)))
    return theta[:-1], float(theta[-1]), sigma


def _discrete_margin_probs(mu: float, sigma: float, line: float) -> Tuple[float, float, float]:
    """Exact discrete integer-point CDF with continuity correction for push mass."""
    if abs(line - round(line)) < 1e-9:
        k = float(round(line))
        p_more = float(1.0 - norm.cdf((k + 0.5 - mu) / sigma))
        p_push = float(norm.cdf((k + 0.5 - mu) / sigma) - norm.cdf((k - 0.5 - mu) / sigma))
        p_less = float(norm.cdf((k - 0.5 - mu) / sigma))
    else:
        p_more = float(1.0 - norm.cdf((line - mu) / sigma))
        p_push = 0.0
        p_less = float(norm.cdf((line - mu) / sigma))
    return p_more, p_push, p_less


def fit_partial_game_team_specialist(
    period_scope: str,
    observations: Sequence[NBAPartialTeamObservation],
    data_provenance_tag: str = "FIXTURE_CONTRACT_VALIDATION_ONLY",
) -> Tuple[NBAPartialTeamArtifact, Dict[str, HoldoutMetrics]]:
    period = str(period_scope).strip().upper()
    if period not in SUPPORTED_PARTIAL_PERIODS:
        raise ChronologicalValidationError("UNSUPPORTED_PARTIAL_PERIOD", f"Unsupported period {period_scope!r}")
    fnames = PERIOD_TEAM_FEATURES[period]

    times = {id(o): _validate_team_obs(o, period) for o in observations}
    train_rows, cal_rows, holdout_rows, _ = split_chronological_with_embargo(
        observations, event_time_fn=lambda o: times[id(o)], train_frac=0.55, cal_frac=0.25, embargo_hours=6
    )

    X_train = np.array([[float(o.features[f]) for f in fnames] for o in train_rows], dtype=float)
    s_mean = np.mean(X_train, axis=0)
    s_scale = np.where(np.std(X_train, axis=0) > 1e-6, np.std(X_train, axis=0), 1.0)
    Z_train = (X_train - s_mean) / s_scale

    y_margin = np.array([o.actual_home_points - o.actual_away_points for o in train_rows], dtype=float)
    y_total = np.array([o.actual_home_points + o.actual_away_points for o in train_rows], dtype=float)
    w_m, b_m, sig_m = _ridge_fit(Z_train, y_margin, l2=3.0)
    w_t, b_t, sig_t = _ridge_fit(Z_train, y_total, l2=3.0)

    def _raw_predict(o: NBAPartialTeamObservation) -> Tuple[float, float]:
        x = np.array([float(o.features[f]) for f in fnames], dtype=float)
        z = (x - s_mean) / s_scale
        return float(z @ w_m + b_m), float(z @ w_t + b_t)

    # Fit unpooled calibrators on Calibrate split for ML (HOME/AWAY), SPREAD (HOME/AWAY), TOTAL (OVER/UNDER)
    cal_buckets: Dict[str, Tuple[List[float], List[float]]] = {}
    for o in cal_rows:
        mu_m, mu_t = _raw_predict(o)
        actual_m = float(o.actual_home_points - o.actual_away_points)
        actual_t = float(o.actual_home_points + o.actual_away_points)

        p_ml_h, _, p_ml_a = _discrete_margin_probs(mu_m, sig_m, 0.0)
        if actual_m != 0.0:
            cal_buckets.setdefault(f"{period}_MONEYLINE__HOME", ([], []))
            cal_buckets[f"{period}_MONEYLINE__HOME"][0].append(p_ml_h)
            cal_buckets[f"{period}_MONEYLINE__HOME"][1].append(1.0 if actual_m > 0 else 0.0)
            cal_buckets.setdefault(f"{period}_MONEYLINE__AWAY", ([], []))
            cal_buckets[f"{period}_MONEYLINE__AWAY"][0].append(p_ml_a)
            cal_buckets[f"{period}_MONEYLINE__AWAY"][1].append(1.0 if actual_m < 0 else 0.0)

        # Home spread threshold: home covers if (home - away) + spread_line > 0 => margin > -spread_line
        sp_thresh = -float(o.spread_line)
        p_sp_h, _, p_sp_a = _discrete_margin_probs(mu_m, sig_m, sp_thresh)
        if abs(actual_m - sp_thresh) > 1e-9:
            cal_buckets.setdefault(f"{period}_SPREAD__HOME", ([], []))
            cal_buckets[f"{period}_SPREAD__HOME"][0].append(p_sp_h)
            cal_buckets[f"{period}_SPREAD__HOME"][1].append(1.0 if actual_m > sp_thresh else 0.0)
            cal_buckets.setdefault(f"{period}_SPREAD__AWAY", ([], []))
            cal_buckets[f"{period}_SPREAD__AWAY"][0].append(p_sp_a)
            cal_buckets[f"{period}_SPREAD__AWAY"][1].append(1.0 if actual_m < sp_thresh else 0.0)

        p_ov, _, p_un = _discrete_margin_probs(mu_t, sig_t, float(o.total_line))
        if abs(actual_t - float(o.total_line)) > 1e-9:
            cal_buckets.setdefault(f"{period}_TOTAL__OVER", ([], []))
            cal_buckets[f"{period}_TOTAL__OVER"][0].append(p_ov)
            cal_buckets[f"{period}_TOTAL__OVER"][1].append(1.0 if actual_t > float(o.total_line) else 0.0)
            cal_buckets.setdefault(f"{period}_TOTAL__UNDER", ([], []))
            cal_buckets[f"{period}_TOTAL__UNDER"][0].append(p_un)
            cal_buckets[f"{period}_TOTAL__UNDER"][1].append(1.0 if actual_t < float(o.total_line) else 0.0)

    calibrators = {k: fit_platt_calibrator(k, ps, ys) for k, (ps, ys) in sorted(cal_buckets.items())}

    payload = {
        "period_scope": period,
        "feature_names": list(fnames),
        "scaler_mean": [round(float(v), 8) for v in s_mean],
        "scaler_scale": [round(float(v), 8) for v in s_scale],
        "margin_weights": [round(float(v), 8) for v in w_m],
        "margin_intercept": round(b_m, 8),
        "margin_sigma": round(sig_m, 8),
        "total_weights": [round(float(v), 8) for v in w_t],
        "total_intercept": round(b_t, 8),
        "total_sigma": round(sig_t, 8),
        "calibrators": {k: v.calibrator_sha256 for k, v in calibrators.items()},
        "data_provenance_tag": data_provenance_tag,
        "allows_full_game_substitution": False,
    }
    sha = canonical_sha256(payload)
    artifact = NBAPartialTeamArtifact(
        artifact_id=f"NBA_{period}_TEAM_SPECIALIST_V1_{sha[:12]}",
        artifact_sha256=sha,
        period_scope=period,
        feature_names=fnames,
        scaler_mean=tuple(float(v) for v in s_mean),
        scaler_scale=tuple(float(v) for v in s_scale),
        margin_weights=tuple(float(v) for v in w_m),
        margin_intercept=b_m,
        margin_sigma=sig_m,
        total_weights=tuple(float(v) for v in w_t),
        total_intercept=b_t,
        total_sigma=sig_t,
        calibrators=calibrators,
        data_provenance_tag=data_provenance_tag,
    )

    holdout_buckets: Dict[str, List[Dict[str, Any]]] = {}
    for o in holdout_rows:
        actual_m = float(o.actual_home_points - o.actual_away_points)
        actual_t = float(o.actual_home_points + o.actual_away_points)
        for mkt, side, line_val, actual_val, thresh, is_more_win in (
            (f"{period}_MONEYLINE", "HOME", 0.0, actual_m, 0.0, True),
            (f"{period}_MONEYLINE", "AWAY", 0.0, actual_m, 0.0, False),
            (f"{period}_SPREAD", "HOME", float(o.spread_line), actual_m, -float(o.spread_line), True),
            (f"{period}_SPREAD", "AWAY", float(o.spread_line), actual_m, -float(o.spread_line), False),
            (f"{period}_TOTAL", "OVER", float(o.total_line), actual_t, float(o.total_line), True),
            (f"{period}_TOTAL", "UNDER", float(o.total_line), actual_t, float(o.total_line), False),
        ):
            res = score_partial_game_team_market(artifact, period, mkt, side, line_val, o)
            is_push = abs(actual_val - thresh) < 1e-9
            y = 1.0 if ((actual_val > thresh) if is_more_win else (actual_val < thresh)) else 0.0
            key = f"{mkt}__{side}"
            holdout_buckets.setdefault(key, []).append(
                {
                    "calibrated_probability": res["calibrated_probability"],
                    "calibrated_lower_bound": res["calibrated_probability_lower_bound"],
                    "outcome": y,
                    "is_push": is_push,
                    "abstained": False,
                }
            )

    metrics = {k: evaluate_holdout_predictions(k, v) for k, v in sorted(holdout_buckets.items())}
    return artifact, metrics


def score_partial_game_team_market(
    artifact: NBAPartialTeamArtifact,
    requested_period: str,
    market: str,
    side: str,
    line: float,
    obs: NBAPartialTeamObservation,
) -> Dict[str, Any]:
    period = assert_period_isolated(requested_period, artifact.period_scope)
    _validate_team_obs(obs, period)
    mkt = str(market).strip().upper()
    if mkt not in PARTIAL_TEAM_MARKETS or not mkt.startswith(f"{period}_"):
        raise ChronologicalValidationError("PARTIAL_MARKET_MISMATCH", f"Market {mkt!r} invalid for period {period!r}")
    s = str(side).strip().upper()
    stratum = f"{mkt}__{s}"
    if stratum not in artifact.calibrators:
        raise ChronologicalValidationError("EXACT_STRATUM_CALIBRATOR_MISSING", f"Missing calibrator {stratum}")

    x = np.array([float(obs.features[f]) for f in artifact.feature_names], dtype=float)
    z = (x - np.asarray(artifact.scaler_mean)) / np.asarray(artifact.scaler_scale)
    if mkt.endswith("_TOTAL"):
        mu = float(z @ np.asarray(artifact.total_weights) + artifact.total_intercept)
        p_more, p_push, p_less = _discrete_margin_probs(mu, artifact.total_sigma, float(line))
        raw_p = p_more if s == "OVER" else p_less
    else:
        mu = float(z @ np.asarray(artifact.margin_weights) + artifact.margin_intercept)
        thresh = 0.0 if mkt.endswith("_MONEYLINE") else -float(line)
        p_more, p_push, p_less = _discrete_margin_probs(mu, artifact.margin_sigma, thresh)
        raw_p = p_more if s == "HOME" else p_less

    cal_p, lb, ub = artifact.calibrators[stratum].calibrate(raw_p)
    return {
        "event_id": obs.event_id,
        "period_scope": period,
        "market": mkt,
        "side": s,
        "line": float(line),
        "artifact_id": artifact.artifact_id,
        "artifact_sha256": artifact.artifact_sha256,
        "calibrator_id": artifact.calibrators[stratum].calibrator_id,
        "projected_mean": mu,
        "raw_probability": raw_p,
        "p_push_raw": p_push,
        "calibrated_probability": cal_p,
        "calibrated_probability_lower_bound": lb,
        "calibrated_probability_upper_bound": ub,
        "allows_full_game_substitution": False,
        "can_execute": CAN_EXECUTE,
        "probability_publishable": PROBABILITY_PUBLISHABLE,
        "terminal_authority": TERMINAL_AUTHORITY,
    }


@dataclass(frozen=True)
class NBAPartialPropObservation:
    event_id: str
    player_id: str
    period_scope: str
    stat_type: str
    captured_at_utc: str
    event_start_time_utc: str
    injury_report_verified: bool
    confirmed_starters_verified: bool
    is_starter: bool
    expected_period_minutes: float
    period_rate_per_min: float
    early_foul_bench_prob: float
    pace_factor: float
    line: float
    direction: str
    actual_value: float


@dataclass(frozen=True)
class NBAPartialPropArtifact:
    artifact_id: str
    artifact_sha256: str
    period_scope: str
    stat_type: str
    dispersion: float
    calibrators: Dict[str, PlattCalibratorArtifact]
    data_provenance_tag: str
    allows_full_game_substitution: bool = False
    can_execute: bool = CAN_EXECUTE
    probability_publishable: bool = PROBABILITY_PUBLISHABLE
    terminal_authority: str = TERMINAL_AUTHORITY


def _simulate_partial_prop(obs: NBAPartialPropObservation, dispersion: float, n_sims: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    max_mins = 12.0 if obs.period_scope == "1Q" else 24.0
    m_std = 1.4 if obs.period_scope == "1Q" else 2.2
    mins = rng.normal(obs.expected_period_minutes, m_std, size=n_sims)
    foul = rng.random(n_sims) < np.clip(obs.early_foul_bench_prob, 0.0, 0.35)
    foul_cut = rng.uniform(2.5, 5.0, size=n_sims) if obs.period_scope == "1Q" else rng.uniform(4.0, 8.0, size=n_sims)
    mins = np.clip(mins - np.where(foul, foul_cut, 0.0), 1.0, max_mins)
    mu = np.clip(mins * obs.pace_factor * obs.period_rate_per_min, 1e-4, None)
    r = 1.0 / max(dispersion, 1e-3)
    p = r / (r + mu)
    return nbinom.rvs(r, p, random_state=rng).astype(float)


def fit_partial_game_player_prop_specialist(
    period_scope: str,
    stat_type: str,
    observations: Sequence[NBAPartialPropObservation],
    data_provenance_tag: str = "FIXTURE_CONTRACT_VALIDATION_ONLY",
    n_sims: int = 2500,
    seed: int = 42,
) -> Tuple[NBAPartialPropArtifact, Dict[str, HoldoutMetrics]]:
    period = str(period_scope).strip().upper()
    stat = str(stat_type).strip().upper()
    if period not in SUPPORTED_PARTIAL_PERIODS:
        raise ChronologicalValidationError("UNSUPPORTED_PARTIAL_PERIOD", f"Unsupported period {period_scope!r}")
    if stat not in PARTIAL_PROP_STATS:
        raise ChronologicalValidationError("UNSUPPORTED_PARTIAL_PROP_STAT", f"Unsupported stat {stat_type!r}")

    times: Dict[int, datetime] = {}
    for o in observations:
        assert_period_isolated(period, o.period_scope)
        if o.stat_type.strip().upper() != stat:
            raise ChronologicalValidationError("PARTIAL_STAT_MISMATCH", f"Expected {stat}, got {o.stat_type}")
        _, start_dt = assert_pregame_chronology(o.captured_at_utc, o.event_start_time_utc)
        if not o.injury_report_verified or not o.confirmed_starters_verified:
            raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", "Pregame availability unverified")
        times[id(o)] = start_dt

    train_rows, cal_rows, holdout_rows, _ = split_chronological_with_embargo(
        observations, event_time_fn=lambda o: times[id(o)], train_frac=0.55, cal_frac=0.25, embargo_hours=6
    )

    train_vals = np.array([o.actual_value for o in train_rows], dtype=float)
    mean_v = max(float(np.mean(train_vals)), 0.25)
    alpha = float(max(0.03, min(0.40, (float(np.var(train_vals)) - mean_v) / (mean_v ** 2))))

    cal_buckets: Dict[str, Tuple[List[float], List[float]]] = {}
    for idx, o in enumerate(cal_rows):
        if abs(o.actual_value - o.line) < 1e-9:
            continue
        draws = _simulate_partial_prop(o, alpha, n_sims=n_sims, seed=seed + idx)
        side = o.direction.upper()
        raw_p = float(np.mean(draws > o.line)) if side == "MORE" else float(np.mean(draws < o.line))
        y = 1.0 if ((side == "MORE" and o.actual_value > o.line) or (side == "LESS" and o.actual_value < o.line)) else 0.0
        key = f"{period}_{stat}__{side}"
        cal_buckets.setdefault(key, ([], []))
        cal_buckets[key][0].append(raw_p)
        cal_buckets[key][1].append(y)

    calibrators = {k: fit_platt_calibrator(k, ps, ys) for k, (ps, ys) in sorted(cal_buckets.items())}
    payload = {
        "period_scope": period,
        "stat_type": stat,
        "dispersion": round(alpha, 8),
        "calibrators": {k: v.calibrator_sha256 for k, v in calibrators.items()},
        "data_provenance_tag": data_provenance_tag,
        "allows_full_game_substitution": False,
    }
    sha = canonical_sha256(payload)
    artifact = NBAPartialPropArtifact(
        artifact_id=f"NBA_{period}_{stat}_PROP_V1_{sha[:12]}",
        artifact_sha256=sha,
        period_scope=period,
        stat_type=stat,
        dispersion=alpha,
        calibrators=calibrators,
        data_provenance_tag=data_provenance_tag,
    )

    holdout_buckets: Dict[str, List[Dict[str, Any]]] = {}
    for idx, o in enumerate(holdout_rows):
        pred = score_partial_game_player_prop(artifact, period, o, n_sims=n_sims, seed=seed + 5000 + idx)
        side = o.direction.upper()
        is_push = abs(o.actual_value - o.line) < 1e-9
        y = 1.0 if ((side == "MORE" and o.actual_value > o.line) or (side == "LESS" and o.actual_value < o.line)) else 0.0
        key = f"{period}_{stat}__{side}"
        holdout_buckets.setdefault(key, []).append(
            {
                "calibrated_probability": pred["calibrated_probability"],
                "calibrated_lower_bound": pred["calibrated_probability_lower_bound"],
                "outcome": y,
                "is_push": is_push,
                "abstained": False,
                "sim_draws": pred["_sim_draws"],
                "actual_value": o.actual_value,
            }
        )
    metrics = {k: evaluate_holdout_predictions(k, v) for k, v in sorted(holdout_buckets.items())}
    return artifact, metrics


def score_partial_game_player_prop(
    artifact: NBAPartialPropArtifact,
    requested_period: str,
    obs: NBAPartialPropObservation,
    n_sims: int = 2500,
    seed: int = 42,
) -> Dict[str, Any]:
    period = assert_period_isolated(requested_period, artifact.period_scope)
    assert_period_isolated(period, obs.period_scope)
    assert_pregame_chronology(obs.captured_at_utc, obs.event_start_time_utc)
    if obs.stat_type.strip().upper() != artifact.stat_type.strip().upper():
        raise ChronologicalValidationError(
            "PARTIAL_STAT_MISMATCH",
            f"Expected {artifact.stat_type}, got {obs.stat_type}",
        )
    if not obs.injury_report_verified or not obs.confirmed_starters_verified:
        raise ChronologicalValidationError("MODEL_INPUTS_INSUFFICIENT", "Pregame availability unverified")
    side = obs.direction.strip().upper()
    if side not in {"MORE", "LESS"}:
        raise ChronologicalValidationError(
            "INVALID_DIRECTION",
            f"Direction must be MORE or LESS, got {obs.direction!r}",
        )
    try:
        line_f = float(obs.line)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ChronologicalValidationError("INVALID_LINE", f"Line must be finite, got {obs.line!r}") from exc
    if not math.isfinite(line_f):
        raise ChronologicalValidationError("INVALID_LINE", f"Line must be finite, got {obs.line!r}")
    stratum = f"{period}_{artifact.stat_type}__{side}"
    if stratum not in artifact.calibrators:
        raise ChronologicalValidationError("EXACT_STRATUM_CALIBRATOR_MISSING", f"Missing calibrator {stratum}")

    draws = _simulate_partial_prop(obs, artifact.dispersion, n_sims=n_sims, seed=seed)
    p_more = float(np.mean(draws > line_f))
    p_push = float(np.mean(np.abs(draws - line_f) < 1e-9))
    p_less = float(np.mean(draws < line_f))
    raw_p = p_more if side == "MORE" else p_less
    cal_p, lb, ub = artifact.calibrators[stratum].calibrate(raw_p)
    return {
        "event_id": obs.event_id,
        "player_id": obs.player_id,
        "period_scope": period,
        "stat_type": artifact.stat_type,
        "line": line_f,
        "direction": side,
        "artifact_id": artifact.artifact_id,
        "artifact_sha256": artifact.artifact_sha256,
        "calibrator_id": artifact.calibrators[stratum].calibrator_id,
        "raw_probability": raw_p,
        "p_push_raw": p_push,
        "calibrated_probability": cal_p,
        "calibrated_probability_lower_bound": lb,
        "calibrated_probability_upper_bound": ub,
        "allows_full_game_substitution": False,
        "can_execute": CAN_EXECUTE,
        "probability_publishable": PROBABILITY_PUBLISHABLE,
        "terminal_authority": TERMINAL_AUTHORITY,
        "_sim_draws": draws,
    }
