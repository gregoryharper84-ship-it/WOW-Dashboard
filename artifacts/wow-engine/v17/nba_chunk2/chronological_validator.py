from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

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


def assert_settlement_available(row: Mapping[str, Any], *, settled_outcomes: Sequence[str] = ("HOME", "AWAY")) -> str:
    """Require an attributable settled binary outcome before calibration consumption.

    Missing/blank official event identity or an unsettled/non-final outcome fails closed.
    Push/draw/void/unknown labels are rejected for this binary team-event stratum.
    """
    event_id = str(row.get("official_event_id") or "").strip()
    if not event_id:
        raise ChronologicalValidationError(
            "SETTLEMENT_EVENT_IDENTITY_MISSING",
            "official_event_id is required for settlement-gated calibration rows",
        )
    outcome = str(row.get("outcome") or "").strip().upper()
    allowed = {str(x).strip().upper() for x in settled_outcomes}
    if outcome not in allowed:
        raise ChronologicalValidationError(
            "SETTLEMENT_OUTCOME_UNAVAILABLE",
            f"outcome={outcome!r} is not a settled binary label in {sorted(allowed)}",
        )
    return outcome


def assert_unique_event_ids(event_ids: Sequence[str]) -> None:
    """Reject duplicate official event identities inside one calibration corpus."""
    seen: set[str] = set()
    for raw in event_ids:
        eid = str(raw or "").strip()
        if not eid:
            raise ChronologicalValidationError(
                "DUPLICATE_EVENT_IDENTITY_INVALID",
                "blank official_event_id cannot enter a unique-event corpus",
            )
        if eid in seen:
            raise ChronologicalValidationError(
                "DUPLICATE_EVENT_IDENTITY",
                f"official_event_id={eid!r} appears more than once",
            )
        seen.add(eid)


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
    normalize_l2_by_n: bool = True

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
    normalize_l2_by_n: bool = True,
) -> PlattCalibratorArtifact:
    """Fit monotone L2-regularized Platt calibrator on a single unpooled stratum."""
    probs = np.asarray(raw_probs, dtype=float)
    y = np.asarray(outcomes, dtype=float)
    if probs.size == 0 or probs.size != y.size:
        raise ChronologicalValidationError("CALIBRATION_EMPTY_STRATUM", f"Empty or mismatched stratum {stratum_key}")
    if not np.all(np.isfinite(probs)) or not np.all(np.isfinite(y)):
        raise ChronologicalValidationError("CALIBRATION_NONFINITE_INPUT", f"Non-finite calibration input in {stratum_key}")
    if np.any((probs < 0.0) | (probs > 1.0)):
        raise ChronologicalValidationError(
            "CALIBRATION_PROBABILITY_OUT_OF_RANGE",
            f"Raw probabilities must lie in [0, 1] for {stratum_key}",
        )
    if not np.all((y == 0.0) | (y == 1.0)):
        raise ChronologicalValidationError(
            "CALIBRATION_NON_BINARY_OUTCOME",
            f"Outcomes must be strictly binary {{0, 1}} for {stratum_key}",
        )
    if not math.isfinite(l2_penalty) or l2_penalty < 0.0:
        raise ChronologicalValidationError("CALIBRATION_INVALID_L2", f"Invalid l2_penalty={l2_penalty!r}")

    z = logit(np.clip(probs, 1e-4, 1.0 - 1e-4))
    n = int(len(y))
    effective_l2 = (l2_penalty / max(n, 1)) if normalize_l2_by_n else l2_penalty

    def _loss(params: np.ndarray) -> float:
        a, b = float(params[0]), float(params[1])
        p = np.clip(expit(a * z + b), 1e-7, 1.0 - 1e-7)
        nll = -float(np.mean(y * np.log(p) + (1.0 - y) * np.log(1.0 - p)))
        reg = effective_l2 * ((a - 1.0) ** 2 + b ** 2)
        return nll + reg

    res = minimize(_loss, x0=np.array([1.0, 0.0]), bounds=[(0.15, 4.0), (-2.5, 2.5)], method="L-BFGS-B")
    if (not getattr(res, "success", False)) or res.x is None or len(res.x) != 2 or not np.all(np.isfinite(res.x)):
        raise ChronologicalValidationError(
            "CALIBRATION_OPTIMIZER_FAILED",
            f"Platt optimization did not converge for {stratum_key}: {getattr(res, 'message', 'unknown')}",
        )

    slope, intercept = float(res.x[0]), float(res.x[1])
    cal_preds = np.clip(expit(slope * z + intercept), 0.01, 0.99)
    p_hat = float(np.mean(y))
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
        "normalize_l2_by_n": bool(normalize_l2_by_n),
    }
    sha = canonical_sha256(body)
    return PlattCalibratorArtifact(
        calibrator_id=f"PLATT_UNPOOLED_{stratum_key}_{sha[:12]}",
        calibrator_sha256=sha,
        **body,
    )


def select_platt_calibrator_nested_chronological(
    stratum_key: str,
    event_times: Sequence[datetime],
    raw_probs: Sequence[float],
    outcomes: Sequence[float],
    l2_grid: Sequence[float] = (0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5),
    embargo_hours: int = 12,
    inner_train_frac: float = 0.60,
) -> Tuple[PlattCalibratorArtifact, Dict[str, Any]]:
    """Tune sample-size-invariant L2 strictly inside the calibration window via nested chronological CV."""
    n = len(raw_probs)
    if n != len(outcomes) or n != len(event_times) or n < 20:
        raise ChronologicalValidationError(
            "INSUFFICIENT_NESTED_CALIBRATION_ROWS",
            f"Need >=20 aligned calibration rows for nested CV in {stratum_key}, got {n}",
        )
    if not l2_grid:
        raise ChronologicalValidationError("EMPTY_L2_GRID", "l2_grid must be non-empty")

    order = sorted(range(n), key=lambda idx: event_times[idx])
    split = max(10, int(n * inner_train_frac))
    inner_train_idx = order[:split]
    cutoff = event_times[inner_train_idx[-1]] + timedelta(hours=embargo_hours)
    inner_val_idx = [idx for idx in order[split:] if event_times[idx] >= cutoff]
    if len(inner_val_idx) < 5:
        raise ChronologicalValidationError(
            "INSUFFICIENT_INNER_VAL_ROWS",
            f"Only {len(inner_val_idx)} post-embargo inner-validation rows in {stratum_key}",
        )

    tr_p = [float(raw_probs[i]) for i in inner_train_idx]
    tr_y = [float(outcomes[i]) for i in inner_train_idx]
    va_p = [float(raw_probs[i]) for i in inner_val_idx]
    va_y = [float(outcomes[i]) for i in inner_val_idx]

    identity_eval = evaluate_holdout_predictions(
        f"{stratum_key}_INNER_IDENTITY",
        [
            {"calibrated_probability": p, "calibrated_lower_bound": max(0.0, p - 0.05), "outcome": y, "is_push": False}
            for p, y in zip(va_p, va_y)
        ],
    )

    candidates: List[Dict[str, Any]] = []
    best_l2: Optional[float] = None
    best_key: Optional[Tuple[float, float]] = None

    for l2_val in l2_grid:
        cand = fit_platt_calibrator(
            f"{stratum_key}_INNER_L2_{l2_val}",
            tr_p,
            tr_y,
            l2_penalty=float(l2_val),
            normalize_l2_by_n=False,
        )
        eval_rows = []
        for p, y in zip(va_p, va_y):
            cp, lb, _ = cand.calibrate(p)
            eval_rows.append({"calibrated_probability": cp, "calibrated_lower_bound": lb, "outcome": y, "is_push": False})
        m = evaluate_holdout_predictions(f"{stratum_key}_INNER_VAL", eval_rows)
        if not m.metrics_valid or m.log_loss is None or m.calibration_error_ece is None or m.brier_score is None:
            raise ChronologicalValidationError("EMPTY_INNER_VAL_EVIDENCE", f"Invalid inner-val metrics for {stratum_key}")
        entry = {
            "l2_penalty_unscaled": float(l2_val),
            "inner_slope": cand.slope,
            "inner_intercept": cand.intercept,
            "inner_val_log_loss": round(m.log_loss, 6),
            "inner_val_brier": round(m.brier_score, 6),
            "inner_val_ece": round(m.calibration_error_ece, 6),
        }
        candidates.append(entry)
        score_key = (round(m.log_loss, 6), round(m.calibration_error_ece, 6))
        if best_key is None or score_key < best_key:
            best_key = score_key
            best_l2 = float(l2_val)

    assert best_l2 is not None
    best_cand_entry = min(candidates, key=lambda c: (c["inner_val_log_loss"], c["inner_val_ece"]))
    beats_identity = (
        identity_eval.log_loss is not None
        and best_cand_entry["inner_val_log_loss"] < round(identity_eval.log_loss, 6)
    )

    refitted = fit_platt_calibrator(
        stratum_key,
        [float(raw_probs[i]) for i in order],
        [float(outcomes[i]) for i in order],
        l2_penalty=best_l2,
        normalize_l2_by_n=False,
    )
    receipt = {
        "selection_method": "NESTED_CHRONOLOGICAL_UNSCALED_L2_GRID_V1",
        "inner_train_rows": len(inner_train_idx),
        "inner_val_rows": len(inner_val_idx),
        "inner_embargo_hours": embargo_hours,
        "identity_inner_val_log_loss": round(identity_eval.log_loss, 6) if identity_eval.log_loss is not None else None,
        "identity_inner_val_brier": round(identity_eval.brier_score, 6) if identity_eval.brier_score is not None else None,
        "identity_inner_val_ece": round(identity_eval.calibration_error_ece, 6) if identity_eval.calibration_error_ece is not None else None,
        "selected_l2_unscaled": best_l2,
        "selected_beats_identity_on_inner_val_log_loss": beats_identity,
        "candidates": candidates,
    }
    return refitted, receipt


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
        raise ChronologicalValidationError("EMPTY_ECE_INPUT", "Cannot compute ECE on empty sample")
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
    metrics_valid: bool
    observed_win_rate: Optional[float]
    mean_calibrated_probability: Optional[float]
    mean_lower_bound: Optional[float]
    brier_score: Optional[float]
    log_loss: Optional[float]
    calibration_error_ece: Optional[float]
    signed_bias: Optional[float]
    lower_bound_empirical_gap: Optional[float]
    mean_crps: Optional[float] = None
    pit_ks_pvalue: Optional[float] = None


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
    coverage = 0.0 if eligible <= 0 else float((scored + pushes) / eligible)
    if scored == 0:
        return HoldoutMetrics(
            stratum=stratum,
            total_eligible=eligible,
            scored_non_push=0,
            push_count=pushes,
            abstained_count=abstained,
            coverage=coverage,
            metrics_valid=False,
            observed_win_rate=None,
            mean_calibrated_probability=None,
            mean_lower_bound=None,
            brier_score=None,
            log_loss=None,
            calibration_error_ece=None,
            signed_bias=None,
            lower_bound_empirical_gap=None,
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
        metrics_valid=True,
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
