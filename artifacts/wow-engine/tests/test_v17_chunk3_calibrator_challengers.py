"""Chunk 3 binary calibrator challengers: identity / temp / beta / rolling / nested compare."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from v17.nba_chunk2 import chronological_validator as cv
from v17.nba_chunk2.chronological_validator import ChronologicalValidationError


def _synth(n: int = 80, seed: int = 7):
    rng = np.random.default_rng(seed)
    start = datetime(2025, 10, 1, tzinfo=timezone.utc)
    times = [start + timedelta(hours=6 * i) for i in range(n)]
    # Mild miscalibration: overconfident around 0.7
    logits = rng.normal(0.4, 0.9, size=n)
    probs = 1.0 / (1.0 + np.exp(-logits))
    probs = np.clip(probs, 0.05, 0.95)
    y = (rng.random(n) < (0.55 * probs + 0.20)).astype(float)
    return times, probs.tolist(), y.tolist()


def test_temperature_beta_rolling_and_identity_fit_and_calibrate() -> None:
    times, probs, outcomes = _synth(60)
    identity = cv.fit_identity_calibrator("ID", outcomes)
    cp, lb, ub = identity.calibrate(0.72)
    assert 0.01 <= lb <= cp <= ub <= 0.99
    assert abs(cp - 0.72) < 1e-9

    temp = cv.fit_temperature_calibrator("T", probs, outcomes)
    assert temp.temperature > 0.0
    tcp, _, _ = temp.calibrate(0.72)
    assert 0.01 <= tcp <= 0.99

    beta = cv.fit_beta_calibrator("B", probs, outcomes, l2_penalty=0.05)
    assert beta.a > 0.0 and beta.b > 0.0
    bcp, _, _ = beta.calibrate(0.72)
    assert 0.01 <= bcp <= 0.99

    rolling = cv.fit_rolling_window_platt_calibrator("R", times, probs, outcomes, window_size=40)
    rcp, _, _ = rolling.calibrate(0.72)
    assert 0.01 <= rcp <= 0.99


def test_challenger_compare_blocks_promotion_on_previously_evaluated_holdout() -> None:
    times, probs, outcomes = _synth(90)
    receipt = cv.compare_binary_calibrator_challengers_nested(
        "NHL_SYNTH",
        times,
        probs,
        outcomes,
        holdout_previously_evaluated=True,
    )
    assert receipt["selection_method"] == "NESTED_CHRONOLOGICAL_BINARY_CHALLENGER_COMPARE_V1"
    assert receipt["selected_method"] in {
        "IDENTITY",
        "PLATT_L2_N",
        "PLATT_NESTED_UNSCALED_L2",
        "TEMPERATURE",
        "BETA",
        "ROLLING_PLATT",
    }
    assert len(receipt["candidates"]) == 6
    assert receipt["fresh_holdout_required_for_promotion"] is True
    assert receipt["promotion_blocked_reason"] == "FRESH_HOLDOUT_REQUIRED"
    assert receipt["probability_publishable"] is False
    assert receipt["can_execute"] is False


def test_challenger_compare_rejects_invalid_probability() -> None:
    times, probs, outcomes = _synth(50)
    probs[3] = 1.05
    with pytest.raises(ChronologicalValidationError) as exc:
        cv.fit_temperature_calibrator("BAD", probs, outcomes)
    assert exc.value.code == "CALIBRATION_PROBABILITY_OUT_OF_RANGE"
