"""PREDICTIVE_BOUNDS_V1 performance refactor must be bit-identical to the
ratified per-object construction (same rng stream, same chronological
resample order, same refit). can_execute=false."""
from __future__ import annotations

import math
import time
from datetime import date, timedelta

import numpy as np
import pytest

import calibration as C


def _reference(*, method, historical_rows, candidate_as_of, candidate_raw_probability_sampler,
               full_data_calibrated_probability, rng_seed, bootstrap_realizations=C.MIN_BOUNDS_BOOTSTRAP_REALIZATIONS):
    """Verbatim realization loop of the ratified implementation before the refactor."""
    as_of = C._parse_ts(candidate_as_of)
    eligible = [r for r in historical_rows if C._parse_ts(r.timestamp) < as_of]
    rng = np.random.default_rng(rng_seed)
    n = len(eligible)
    out = []
    for _ in range(bootstrap_realizations):
        idx = rng.integers(0, n, size=n)
        resampled = sorted((eligible[i] for i in idx), key=lambda r: r.timestamp)
        raw = np.array([r.raw_probability for r in resampled])
        y = np.array([r.outcome for r in resampled])
        if method == C.CalibrationStatus.PLATT_TIME_SPLIT_V1:
            a, b = C._fit_platt_1d(raw, y)
            out.append(C.PlattCoefficients(a=a, b=b).apply(candidate_raw_probability_sampler(rng)))
        else:
            from sklearn.isotonic import IsotonicRegression
            m = IsotonicRegression(out_of_bounds="clip", y_min=1e-9, y_max=1 - 1e-9).fit(raw, y)
            out.append(float(m.predict([candidate_raw_probability_sampler(rng)])[0]))
    q10, q90 = float(np.percentile(out, 10)), float(np.percentile(out, 90))
    return min(q10, full_data_calibrated_probability), max(q90, full_data_calibrated_probability)


def _rows(n, seed, *, weeks=18, shuffle=True):
    rng = np.random.default_rng(seed)
    raw = rng.uniform(0.02, 0.98, n)
    y = (rng.uniform(size=n) < raw).astype(int)
    week = rng.integers(1, weeks + 1, n)  # many timestamp ties, like the NFL weekly cohort
    start = date(2024, 9, 5)
    rows = [C.HistoricalCalibrationRow(timestamp=f"{start + timedelta(days=7 * (int(w) - 1))}T00:00:00+00:00",
                                       raw_probability=float(r), outcome=int(o)) for w, r, o in zip(week, raw, y)]
    if shuffle:
        rng.shuffle(rows)
    return rows


def _sampler(rng):
    return float(np.clip(0.3 + 0.1 * rng.standard_normal(), 0.01, 0.99))


@pytest.mark.parametrize("method", [C.CalibrationStatus.PLATT_TIME_SPLIT_V1, C.CalibrationStatus.ISOTONIC_V1])
@pytest.mark.parametrize("seed", [0, 7, 20261203])
def test_bounds_are_bit_identical_to_reference(method, seed):
    rows = _rows(600, seed)
    kw = dict(method=method, historical_rows=rows, candidate_as_of="2026-12-03T00:00:00+00:00",
              candidate_raw_probability_sampler=_sampler, full_data_calibrated_probability=0.31, rng_seed=seed)
    got = C.compute_predictive_bounds(**kw)
    want_lo, want_hi = _reference(**kw)
    assert (got.lower_bound, got.upper_bound) == (want_lo, want_hi)


def test_eligibility_cutoff_and_future_rows_unchanged():
    rows = _rows(400, 3) + [C.HistoricalCalibrationRow(timestamp="2027-01-01T00:00:00+00:00", raw_probability=0.99, outcome=1)] * 50
    kw = dict(method=C.CalibrationStatus.PLATT_TIME_SPLIT_V1, historical_rows=rows,
              candidate_as_of="2026-12-03T00:00:00+00:00", candidate_raw_probability_sampler=_sampler,
              full_data_calibrated_probability=0.31, rng_seed=11)
    got = C.compute_predictive_bounds(**kw)
    assert (got.lower_bound, got.upper_bound) == _reference(**kw)


def test_refactor_is_materially_faster_on_a_production_sized_cohort():
    rows = _rows(4321, 5)
    kw = dict(method=C.CalibrationStatus.PLATT_TIME_SPLIT_V1, historical_rows=rows,
              candidate_as_of="2026-12-03T00:00:00+00:00", candidate_raw_probability_sampler=_sampler,
              full_data_calibrated_probability=0.31, rng_seed=1)
    t0 = time.perf_counter(); C.compute_predictive_bounds(**kw); new = time.perf_counter() - t0
    t0 = time.perf_counter(); _reference(**kw); old = time.perf_counter() - t0
    assert new < old and math.isfinite(new)


def test_refit_inputs_keep_the_ratified_chronological_resample_order(monkeypatch):
    """Platt/isotonic fits are insensitive to row order, so equal bounds alone
    cannot prove Step 3b. Capture the exact arrays handed to the refit."""
    rows = _rows(300, 9)
    seen = []
    real_fit = C._fit_platt_1d

    def spy(raw, y):
        seen.append((raw.copy(), y.copy()))
        return real_fit(raw, y)
    monkeypatch.setattr(C, "_fit_platt_1d", spy)
    C.compute_predictive_bounds(method=C.CalibrationStatus.PLATT_TIME_SPLIT_V1, historical_rows=rows,
                                candidate_as_of="2026-12-03T00:00:00+00:00", candidate_raw_probability_sampler=_sampler,
                                full_data_calibrated_probability=0.31, rng_seed=4)
    rng = np.random.default_rng(4)
    for raw, y in seen[:200]:
        idx = rng.integers(0, len(rows), size=len(rows))
        ref = sorted((rows[i] for i in idx), key=lambda r: r.timestamp)
        assert np.array_equal(raw, np.array([r.raw_probability for r in ref]))
        assert np.array_equal(y, np.array([r.outcome for r in ref]))
        _sampler(rng)  # keep the shared stream aligned with the candidate draw
