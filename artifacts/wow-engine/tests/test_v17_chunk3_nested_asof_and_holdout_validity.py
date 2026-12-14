"""Research-only exact support, binary validity and inner settlement cutoff regressions."""
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from v17.nba_chunk2 import chronological_validator as cv


def test_fractional_pit_support_and_integer_regression():
    assert cv.empirical_pit_bounds(np.array([9.8, 10.0]), 10.0) == (0.5, 1.0)
    assert cv.empirical_pit_bounds(np.array([9, 10, 11]), 10) == (1/3, 2/3)
    assert cv.empirical_pit_bounds(np.array([9.8, 10.2]), 10.0) == (0.5, 0.5)


@pytest.mark.parametrize("p,lb,y,code", [
    (0.6, 0.5, 0.5, "HOLDOUT_NON_BINARY_OUTCOME"),
    (float("nan"), 0.5, 1, "HOLDOUT_NONFINITE_INPUT"),
    (0.6, float("inf"), 1, "HOLDOUT_NONFINITE_INPUT"),
    (0.6, 0.7, 1, "HOLDOUT_PROBABILITY_BOUNDS_INVALID"),
    (1.2, 0.5, 1, "HOLDOUT_PROBABILITY_BOUNDS_INVALID"),
    (0.6, -0.1, 1, "HOLDOUT_PROBABILITY_BOUNDS_INVALID"),
])
def test_holdout_rejects_malformed_nonempty_rows(p, lb, y, code):
    with pytest.raises(cv.ChronologicalValidationError) as exc:
        cv.evaluate_holdout_predictions("bad", [{"calibrated_probability": p, "calibrated_lower_bound": lb, "outcome": y}])
    assert exc.value.code == code


def test_valid_binary_and_empty_push_only_preserved():
    m = cv.evaluate_holdout_predictions("good", [{"calibrated_probability": 0.6, "calibrated_lower_bound": 0.5, "outcome": 1}])
    assert m.metrics_valid and m.brier_score == pytest.approx(0.16)
    assert not cv.evaluate_holdout_predictions("empty", []).metrics_valid
    assert not cv.evaluate_holdout_predictions("push", [{"is_push": True}]).metrics_valid


@pytest.mark.parametrize("fitter", [cv.fit_temperature_calibrator, cv.fit_beta_calibrator])
def test_challenger_rejects_nan(fitter):
    with pytest.raises(cv.ChronologicalValidationError) as exc:
        fitter("bad", [0.5, float("nan")], [0, 1])
    assert exc.value.code == "CALIBRATION_NONFINITE_INPUT"


def test_inner_late_label_cannot_change_nested_selection():
    start = datetime(2025, 10, 1, tzinfo=timezone.utc)
    times = [start + timedelta(hours=24 * j) for j in range(100)]
    probs = [0.35 + 0.05 * (j % 7) for j in range(100)]
    outcomes = [float(j % 2) for j in range(100)]
    finals = [t + timedelta(hours=3) for t in times]
    # Index 5 is known before the outer cutoff, not before either inner fit.
    finals[5] = times[80] + timedelta(hours=3)
    changed = list(outcomes)
    changed[5] = 1 - changed[5]
    _, a = cv.select_platt_calibrator_nested_chronological("x", times, probs, outcomes, settlement_times=finals)
    _, b = cv.select_platt_calibrator_nested_chronological("x", times, probs, changed, settlement_times=finals)
    assert a["inner_late_final_rows_held"] == 1
    assert a["inner_settlement_as_of_bound"]
    assert a["candidates"] == b["candidates"]
    assert a["selected_l2_unscaled"] == b["selected_l2_unscaled"]
    a = cv.compare_binary_calibrator_challengers_nested("x", times, probs, outcomes, settlement_times=finals)
    b = cv.compare_binary_calibrator_challengers_nested("x", times, probs, changed, settlement_times=finals)
    assert a["inner_late_final_rows_held"] == 1
    assert a["candidates"] == b["candidates"]
    assert a["selected_method"] == b["selected_method"]
    assert a["fresh_holdout_required_for_promotion"]
    assert not a["probability_publishable"] and not a["can_execute"]


def test_reject_final_before_event():
    start = datetime(2025, 10, 1, tzinfo=timezone.utc)
    times = [start + timedelta(days=j) for j in range(25)]
    finals = [t + timedelta(hours=3) for t in times]
    finals[0] = times[0]
    with pytest.raises(cv.ChronologicalValidationError) as exc:
        cv.select_platt_calibrator_nested_chronological("bad", times, [0.5]*25, [0,1]*12+[0], settlement_times=finals)
    assert exc.value.code == "SETTLEMENT_FINAL_CHRONOLOGY_INVALID"


def test_challenger_compare_inner_asof_minimum_matches_nested_platt():
    """Late finals that leave 15-19 usable inner-train rows must fail as settlement insufficiency, not nested CV."""
    start = datetime(2025, 10, 1, tzinfo=timezone.utc)
    n = 50
    times = [start + timedelta(hours=24 * j) for j in range(n)]
    probs = [0.35 + 0.05 * (j % 7) for j in range(n)]
    outcomes = [float(j % 2) for j in range(n)]
    finals = [t + timedelta(hours=3) for t in times]
    # Outer inner-train split is ~30 rows; delay settlements for the first 14 so as-of keeps 16 (<20).
    split = max(15, int(n * 0.60))
    cutoff_proxy = times[split - 1] + timedelta(hours=12)
    for i in range(0, 14):
        finals[i] = cutoff_proxy + timedelta(hours=1)
        assert finals[i] > times[i]
    with pytest.raises(cv.ChronologicalValidationError) as exc:
        cv.compare_binary_calibrator_challengers_nested(
            "asof_min", times, probs, outcomes, settlement_times=finals
        )
    assert exc.value.code == "INSUFFICIENT_INNER_SETTLEMENT_ROWS"
