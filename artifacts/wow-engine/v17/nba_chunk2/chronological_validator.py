from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Sequence, Tuple

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit, logit
from scipy.stats import kstest

CAN_EXECUTE = False
DRY_RUN_ONLY_NO_LIVE_TRADING_NO_MARKET_ORDERS = True
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
PROBABILITY_PUBLISHABLE = False


class ChronologicalValidationError(ValueError):
    """Typed fail-closed contract error for chronological fitting and validation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def parse_utc(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    else:
        raise ChronologicalValidationError("INVALID_TIMESTAMP", f"Malformed UTC timestamp: {value!r}")
    if dt.tzinfo is None:
        raise ChronologicalValidationError("NAIVE_TIMESTAMP_FORBIDDEN", f"Timestamp must be tz-aware: {value!r}")
    return dt.astimezone(timezone.utc)


def assert_pregame_chronology(captured_at: str | datetime, event_start: str | datetime) -> Tuple[datetime, datetime]:
    cap_dt = parse_utc(captured_at)
    start_dt = parse_utc(event_start)
    if cap_dt >= start_dt:
        raise ChronologicalValidationError(
            "TEMPORAL_LEAKAGE_DETECTED",
            f"captured_at_utc ({cap_dt.isoformat()}) must be strictly before event_start_time_utc ({start_dt.isoformat()})",
        )
    return cap_dt, start_dt


def canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def split_chronological_with_embargo(
    records: Sequence[Any],
    event_time_fn: Callable[[Any], datetime],
    train_frac: float = 0.60,
    cal_frac: float = 0.20,
    embargo_hours: int = 12,
) -> Tuple[List[Any], List[Any], List[Any], int]:
    """Chronological Train -> Calibrate -> Untouched Holdout split with strict embargo."""
    if not (0.0 < train_frac < 1.0 and 0.0 < cal_frac < 1.0 and (train_frac + cal_frac) < 1.0):
        raise ChronologicalValidationError("INVALID_SPLIT_FRACTIONS", "Split fractions must satisfy 0 < train+cal < 1")
    ordered = sorted(records, key=event_time_fn)
    n = len(ordered)
    if n < 15:
        raise ChronologicalValidationError("INSUFFICIENT_CHRONOLOGICAL_ROWS", f"Need >=15 rows, got {n}")

    train_end = max(5, int(n * train_frac))
    cal_target = max(5, int(n * cal_frac))
    train_split = ordered[:train_end]
    train_cutoff = event_time_fn(train_split[-1])
    cal_min_time = train_cutoff + timedelta(hours=embargo_hours)

    post_train = [r for r in ordered[train_end:] if event_time_fn(r) >= cal_min_time]
    embargo_1 = len(ordered[train_end:]) - len(post_train)
    cal_split = post_train[:cal_target]
    if len(cal_split) < 5:
        raise ChronologicalValidationError("INSUFFICIENT_CALIBRATION_ROWS", f"Only {len(cal_split)} post-embargo cal rows")

    cal_cutoff = event_time_fn(cal_split[-1])
    holdout_min_time = cal_cutoff + timedelta(hours=embargo_hours)
    holdout_split = [r for r in post_train[cal_target:] if event_time_fn(r) >= holdout_min_time]
    embargo_2 = len(post_train[cal_target:]) - len(holdout_split)
    if len(holdout_split) < 5:
        raise ChronologicalValidationError("INSUFFICIENT_HOLDOUT_ROWS", f"Only {len(holdout_split)} post-embargo holdout rows")
    return train_split, cal_split, holdout_split, embargo_1 + embargo_2


@dataclass(frozen=True)
class PlattCalibratorArtifact:
    calibrator_id: str
    stratum_key: str
    slope: float
    intercept: float
    sample_size: int
    mean_raw_prob: float
    observed_rate: float
    wilson_half_width: float
    l2_penalty: float
    calibrator_sha256: str

    def calibrate(self, raw_prob: float, epistemic_penalty: float = 0.0) -> Tuple[float, float, float]:
        if not math.isfinite(raw_prob) or not (0.0 <= raw_prob <= 1.0):
            raise ChronologicalValidationError("MODEL_OUTPUT_INVALID", f"Invalid raw_prob={raw_prob!r}")
        p_clip = float(np.clip(raw_prob, 1e-4, 1.0 - 1e-4))
        cal_p = float(np.clip(expit(self.slope * float(logit(p_clip)) + self.intercept), 0.01, 0.99))
        hw = min(0.30, max(0.01, self.wilson_half_width + max(0.0, float(epistemic_penalty))))
        lb = float(np.clip(cal_p - hw, 0.0, cal_p))
        ub = float(np.clip(cal_p + hw, cal_p, 1.0))
        return cal_p, lb, ub


def fit_platt_calibrator(
    stratum_key: str,
    raw_probs: Sequence[float],
    outcomes: Sequence[float],
    l2_penalty: float = 0.50,
    z_wilson: float = 1.6448536269514722,
) -> PlattCalibratorArtifact:
    """Fit monotone L2-regularized Platt calibrator on a single unpooled stratum."""
    probs = np.asarray(raw_probs, dtype=float)
    y = np.asarray(outcomes, dtype=float)
    if probs.size == 0 or probs.size != y.size:
        raise ChronologicalValidationError("CALIBRATION_EMPTY_STRATUM", f"Empty or mismatched stratum {stratum_key}")
    if not np.all(np.isfinite(probs)) or not np.all(np.isfinite(y)):
        raise ChronologicalValidationError("CALIBRATION_NONFINITE_INPUT", f"Non-finite calibration input in {stratum_key}")

    z = logit(np.clip(probs, 1e-4, 1.0 - 1e-4))

    def _loss(params: np.ndarray) -> float:
        a, b = float(params[0]), float(params[1])
        p = np.clip(expit(a * z + b), 1e-7, 1.0 - 1e-7)
        nll = -float(np.mean(y * np.log(p) + (1.0 - y) * np.log(1.0 - p)))
        reg = l2_penalty * ((a - 1.0) ** 2 + b ** 2) / max(len(y), 1)
        return nll + reg

    res = minimize(_loss, x0=np.array([1.0, 0.0]), bounds=[(0.15, 4.0), (-2.5, 2.5)], method="L-BFGS-B")
    slope, intercept = float(res.x[0]), float(res.x[1])
    cal_preds = np.clip(expit(slope * z + intercept), 0.01, 0.99)
    n = int(len(y))
    p_hat = float(np.mean(y))
    # Conservative empirical lower-bound half-width combining Wilson SE and residual calibration bias
    wilson_se = math.sqrt((p_hat * (1.0 - p_hat) + (z_wilson ** 2) / (4.0 * n)) / (n + z_wilson ** 2))
    cal_residual = max(0.0, float(np.mean(cal_preds)) - p_hat)
    half_width = float(min(0.25, z_wilson * wilson_se + cal_residual + 0.015))

    body = {
        "stratum_key": stratum_key,
        "slope": round(slope, 8),
        "intercept": round(intercept, 8),
        "sample_size": n,
        "mean_raw_prob": round(float(np.mean(probs)), 8),
        "observed_rate": round(p_hat, 8),
        "wilson_half_width": round(half_width, 8),
        "l2_penalty": l2_penalty,
    }
    sha = canonical_sha256(body)
    return PlattCalibratorArtifact(
        calibrator_id=f"PLATT_UNPOOLED_{stratum_key}_{sha[:12]}",
        calibrator_sha256=sha,
        **body,
    )


def compute_empirical_crps(sim_draws: np.ndarray, actual: float) -> float:
    x = np.sort(np.asarray(sim_draws, dtype=float))
    n = x.size
    if n == 0:
        return 0.0
    term1 = float(np.mean(np.abs(x - actual)))
    weights = 2.0 * np.arange(n, dtype=float) - n + 1.0
    term2 = float(np.dot(weights, x) / (n * n))
    return term1 - term2


def compute_ece(probs: np.ndarray, outcomes: np.ndarray, n_bins: int = 10) -> float:
    if probs.size == 0:
        return 0.0
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    for i in range(n_bins):
        lo, hi = edges[i], edges[i + 1]
        mask = (probs >= lo) & (probs <= hi if i == n_bins - 1 else probs < hi)
        if np.any(mask):
            ece += (float(np.sum(mask)) / float(probs.size)) * abs(
                float(np.mean(probs[mask])) - float(np.mean(outcomes[mask]))
            )
    return float(ece)


@dataclass(frozen=True)
class HoldoutMetrics:
    stratum: str
    total_eligible: int
    scored_non_push: int
    push_count: int
    abstained_count: int
    coverage: float
    observed_win_rate: float
    mean_calibrated_probability: float
    mean_lower_bound: float
    brier_score: float
    log_loss: float
    calibration_error_ece: float
    signed_bias: float
    lower_bound_empirical_gap: float
    mean_crps: float | None = None
    pit_ks_pvalue: float | None = None


def evaluate_holdout_predictions(
    stratum: str,
    predictions: Sequence[Mapping[str, Any]],
    total_eligible: int | None = None,
    seed: int = 101,
) -> HoldoutMetrics:
    """Measure Brier, Log Loss, ECE, Bias, Lower-Bound Reliability, Coverage, CRPS, and PIT."""
    rng = np.random.default_rng(seed)
    probs: List[float] = []
    lbs: List[float] = []
    ys: List[float] = []
    crps_vals: List[float] = []
    pits: List[float] = []
    pushes = 0
    abstained = 0

    for row in predictions:
        if row.get("abstained", False):
            abstained += 1
            continue
        if row.get("is_push", False):
            pushes += 1
            continue
        p = float(row["calibrated_probability"])
        lb = float(row["calibrated_lower_bound"])
        y = float(row["outcome"])
        probs.append(p)
        lbs.append(lb)
        ys.append(y)
        draws = row.get("sim_draws")
        actual = row.get("actual_value")
        if draws is not None and actual is not None:
            arr = np.asarray(draws, dtype=float)
            crps_vals.append(compute_empirical_crps(arr, float(actual)))
            f_prev = float(np.mean(arr <= (float(actual) - 1.0)))
            f_curr = float(np.mean(arr <= float(actual)))
            pits.append(float(np.clip(f_prev + float(rng.random()) * (f_curr - f_prev), 0.0, 1.0)))

    eligible = total_eligible if total_eligible is not None else len(predictions)
    scored = len(ys)
    coverage = float((scored + pushes) / max(eligible, 1))
    if scored == 0:
        return HoldoutMetrics(
            stratum=stratum,
            total_eligible=eligible,
            scored_non_push=0,
            push_count=pushes,
            abstained_count=abstained,
            coverage=coverage,
            observed_win_rate=0.0,
            mean_calibrated_probability=0.0,
            mean_lower_bound=0.0,
            brier_score=0.0,
            log_loss=0.0,
            calibration_error_ece=0.0,
            signed_bias=0.0,
            lower_bound_empirical_gap=0.0,
            mean_crps=None,
            pit_ks_pvalue=None,
        )

    p_arr = np.asarray(probs, dtype=float)
    lb_arr = np.asarray(lbs, dtype=float)
    y_arr = np.asarray(ys, dtype=float)
    p_clip = np.clip(p_arr, 1e-6, 1.0 - 1e-6)

    obs_rate = float(np.mean(y_arr))
    mean_p = float(np.mean(p_arr))
    mean_lb = float(np.mean(lb_arr))
    brier = float(np.mean((p_arr - y_arr) ** 2))
    ll = float(-np.mean(y_arr * np.log(p_clip) + (1.0 - y_arr) * np.log(1.0 - p_clip)))
    ece = compute_ece(p_arr, y_arr)
    bias = mean_p - obs_rate
    lb_gap = obs_rate - mean_lb
    mean_crps = float(np.mean(crps_vals)) if crps_vals else None
    pit_p = float(kstest(pits, "uniform").pvalue) if len(pits) >= 5 else None

    return HoldoutMetrics(
        stratum=stratum,
        total_eligible=eligible,
        scored_non_push=scored,
        push_count=pushes,
        abstained_count=abstained,
        coverage=coverage,
        observed_win_rate=obs_rate,
        mean_calibrated_probability=mean_p,
        mean_lower_bound=mean_lb,
        brier_score=brier,
        log_loss=ll,
        calibration_error_ece=ece,
        signed_bias=bias,
        lower_bound_empirical_gap=lb_gap,
        mean_crps=mean_crps,
        pit_ks_pvalue=pit_p,
    )
