"""Sharing the NFL calibration bootstrap must not change a single bit.

The references below are the loops served before the change. can_execute=false."""
from __future__ import annotations

import math

import numpy as np
import pytest

import calibration as C
import nfl_prop_bootstrap
import test_nfl_prop_line_platt_calibration_adapter as RY
import test_nfl_prop_platt_calibration_adapter as TD
from nfl_prop_calibration_adapter import nfl_prop_precalibration_bootstrap_adapter as phase_a
from nfl_prop_line_platt_calibration_adapter import nfl_prop_line_platt_replay_adapter as line_platt
from nfl_prop_model_adapter import _vector_from_pairs, distribution_for_vector, history_pairs
from nfl_prop_platt_calibration_adapter import load_replay_calibrator, nfl_prop_platt_replay_adapter as td_platt

OPP = [5, 7, 8, 3, 9, 6, 4, 10, 2, 7]
TDS = ([0, 1, 0, 0, 2, 0, 1, 0, 0, 1], [0, 0, 0, 0, 1, 0, 0, 0, 0, 0])
YARDS = [([40, 55, 61, 22, 70, 48, 35, 90, 12, 57], 49.5), ([10, 0, 21, 14, 8, 30, 11, 5, 19, 7], 12.5)]


def _side(inference, pairs, line, idx, more):
    support, _ = distribution_for_vector(inference.artifact.artifact_payload,
                                         _vector_from_pairs([pairs[int(j)] for j in idx]))
    return float(sum(p for k, p in support.items() if (float(k) > line if more else float(k) < line)))


def _sampler_bounds(inference, rows, pairs, line, point, seed):
    return C.compute_predictive_bounds(
        method=C.CalibrationStatus.PLATT_TIME_SPLIT_V1, historical_rows=rows,
        candidate_as_of=inference.distribution.inference_timestamp,
        candidate_raw_probability_sampler=lambda rng: _side(
            inference, pairs, line, rng.integers(0, len(pairs), size=len(pairs)), True),
        full_data_calibrated_probability=point, rng_seed=seed)


@pytest.mark.parametrize("tds", TDS)
def test_anytime_td_bounds_equal_the_served_sampler_path(tds):
    features = TD._features(tds, OPP)
    inference, lp = TD._inference(features)
    got = td_platt(inference, lp.probability_more, lp, features, 0)
    want = _sampler_bounds(inference, load_replay_calibrator().rows, history_pairs(features), float(lp.line),
                           got.calibrated_probability, 0)
    assert (got.lower_bound, got.upper_bound) == (want.lower_bound, want.upper_bound)
    less = td_platt(inference, lp.probability_less, lp, features, 0)
    assert (less.lower_bound, less.upper_bound) == (1.0 - want.upper_bound, 1.0 - want.lower_bound)


@pytest.mark.parametrize("yards,line", YARDS)
def test_receiving_bounds_equal_the_served_sampler_path(yards, line):
    features = RY._features(yards, OPP)
    inference, lp = RY._inference(features, line)
    got = line_platt(inference, lp.probability_more, lp, features, 0)
    want = _sampler_bounds(inference, RY._load().bucket_for(line).rows, history_pairs(features), line,
                           got.calibrated_probability, 0)
    assert (got.lower_bound, got.upper_bound) == (want.lower_bound, want.upper_bound)


@pytest.mark.parametrize("yards,line", YARDS)
@pytest.mark.parametrize("more", [True, False])
def test_phase_a_bounds_equal_the_served_loop(yards, line, more):
    features = RY._features(yards, OPP)
    inference, lp = RY._inference(features, line)
    raw = lp.probability_more if more else lp.probability_less
    got = phase_a(inference, raw, lp, features, 0)
    pairs, rng, lam = history_pairs(features), np.random.default_rng(0), 10.0 / (10.0 + C.SHRINKAGE_K)
    samples = np.array([0.5 + lam * (_side(inference, pairs, line, rng.integers(0, 10, size=10), more) - 0.5)
                        for _ in range(2000)])
    want = C.phase_a_shrinkage(p_raw=raw, n_eff=10.0, rng_seed=0, resample_fn=lambda _rng, _n: samples)
    assert (got.calibrated_probability, got.lower_bound, got.upper_bound) == (
        want.calibrated_probability, want.lower_bound, want.upper_bound)


def test_refits_are_shared_between_players_but_not_between_seeds_or_cohorts():
    C._platt_resample_plan.cache_clear()
    for tds in TDS:
        features = TD._features(tds, OPP)
        inference, lp = TD._inference(features)
        for probability in (lp.probability_more, lp.probability_less):
            td_platt(inference, probability, lp, features, 0)
    assert C._platt_resample_plan.cache_info().misses == 1
    td_platt(inference, lp.probability_more, lp, features, 1)
    assert C._platt_resample_plan.cache_info().misses == 2


def test_a_later_cohort_cutoff_never_reuses_the_earlier_refits():
    rows = load_replay_calibrator().rows
    seen = []
    for cutoff in ("2024-11-15T00:00:00+00:00", "2026-01-01T00:00:00+00:00"):
        kwargs = dict(method=C.CalibrationStatus.PLATT_TIME_SPLIT_V1, historical_rows=rows, candidate_as_of=cutoff,
                      full_data_calibrated_probability=0.3, rng_seed=0)
        shared = C.compute_predictive_bounds(candidate_draw_size=10,
                                             candidate_raw_from_draws=lambda d: [0.3 + 0.01 * r[0] for r in d], **kwargs)
        plain = C.compute_predictive_bounds(
            candidate_raw_probability_sampler=lambda rng: 0.3 + 0.01 * rng.integers(0, 10, size=10)[0], **kwargs)
        assert shared == plain
        seen.append((shared.lower_bound, shared.upper_bound))
    assert seen[0] != seen[1]


def test_failed_refits_and_failed_candidates_still_block_publication(monkeypatch):
    rows = load_replay_calibrator().rows
    kwargs = dict(method=C.CalibrationStatus.PLATT_TIME_SPLIT_V1, historical_rows=rows, candidate_draw_size=10,
                  candidate_as_of="2026-01-01T00:00:00+00:00", full_data_calibrated_probability=0.3)
    with pytest.raises(C.ModelCalibrationUnavailableError):
        C.compute_predictive_bounds(rng_seed=0, candidate_raw_from_draws=lambda d: [math.nan] + [0.3] * (len(d) - 1),
                                    **kwargs)
    with pytest.raises(C.ModelCalibrationUnavailableError):
        C.compute_predictive_bounds(rng_seed=0, candidate_raw_from_draws=lambda d: [0.3], **kwargs)
    monkeypatch.setattr(C, "_fit_platt_1d", lambda *_a: 1 / 0)
    with pytest.raises(C.ModelCalibrationUnavailableError):
        C.compute_predictive_bounds(rng_seed=987654, candidate_raw_from_draws=lambda d: [0.3] * len(d), **kwargs)


def test_exactly_one_candidate_path_is_required():
    kwargs = dict(method=C.CalibrationStatus.PLATT_TIME_SPLIT_V1, historical_rows=[], rng_seed=0,
                  candidate_as_of="2026-01-01T00:00:00+00:00", full_data_calibrated_probability=0.3)
    with pytest.raises(ValueError):
        C.compute_predictive_bounds(**kwargs)
    with pytest.raises(ValueError):
        C.compute_predictive_bounds(candidate_raw_probability_sampler=lambda _r: 0.3,
                                    candidate_raw_from_draws=lambda d: [0.3], candidate_draw_size=1, **kwargs)


def test_both_sides_of_a_prop_evaluate_the_model_once(monkeypatch):
    nfl_prop_bootstrap._side_probabilities.cache_clear()
    calls = []
    real = nfl_prop_bootstrap.distribution_for_vector
    monkeypatch.setattr(nfl_prop_bootstrap, "distribution_for_vector", lambda *a: calls.append(1) or real(*a))
    features = RY._features(*[YARDS[0][0], OPP])
    inference, lp = RY._inference(features, YARDS[0][1])
    for probability in (lp.probability_more, lp.probability_less) * 2:
        phase_a(inference, probability, lp, features, 0)
    assert len(calls) == 2000
