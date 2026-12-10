"""NHL forward certification gate (owner decision 2026-12-07, #1952): the NFL
moneyline forward gate with a 50-game minimum. Evidence only; fail closed."""
from __future__ import annotations

import math

import pytest

import v17.forward_evidence as fe
from v17.forward_evidence import FORWARD_GATE_POLICIES, forward_certification_gate, scorecard


def _row(p_home, outcome, lower=None):
    y = 1.0 if outcome == "HOME" else 0.0
    p_out = p_home if outcome == "HOME" else 1 - p_home
    row = {"official_event_id": f"e{p_home}{outcome}", "probabilities": {"HOME": p_home, "AWAY": 1 - p_home},
           "outcome": outcome, "outcome_probability": p_out, "brier": (p_home - y) ** 2,
           "log_loss": -math.log(p_out)}
    if lower is not None:
        row["calibrated_lower_bound"] = lower
    return row


def _good(n, lower=None):
    # Favourite at 0.62 wins 62 % of the time: calibrated, Brier ~0.236, log loss < ln 2.
    wins = round(n * 0.62)
    return [_row(0.62, "HOME", lower) for _ in range(wins)] + [_row(0.62, "AWAY", lower) for _ in range(n - wins)]


def _gate(rows, n=50):
    return forward_certification_gate(rows, sport="NHL", min_forward=n, policy_id="P")


def test_policy_is_the_owner_decision_50_games():
    assert FORWARD_GATE_POLICIES["NHL"] == {"policy_id": "NHL_FORWARD_GATE_V1_OWNER_2026_12_07", "min_forward": 50}
    assert set(FORWARD_GATE_POLICIES) == {"NHL", "NCAAB", "NCAAF"}


def test_minimum_is_50_not_100():
    assert _gate(_good(49, lower=0.55))["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert _gate(_good(49, lower=0.55))["blockers"] == ["FORWARD_GRADED_N_49_LT_50"]
    out = _gate(_good(50, lower=0.55))
    assert out["status"] == "PASS" and out["certification_recommendation"] == "FORWARD_EVIDENCE_PASS"
    assert out["graded_n"] == 50 and out["blockers"] == []
    assert out["can_execute"] is False and out["probability_publishable"] is False


def test_missing_calibrated_lower_bound_fails_closed():
    out = _gate(_good(60))
    assert out["status"] == "FAIL"
    assert out["blockers"] == ["FORWARD_CALIBRATED_LOWER_BOUND_UNAVAILABLE"]
    assert out["lower_bound_reliability_gap"] is None


def test_each_nfl_threshold_is_enforced():
    # Lower bound above the hit rate by more than 0.03.
    assert "FORWARD_LOWER_BOUND_RELIABILITY_FAILED" in _gate(_good(60, lower=0.66))["blockers"]
    assert "FORWARD_LOWER_BOUND_RELIABILITY_FAILED" not in _gate(_good(60, lower=0.64))["blockers"]
    # Over-confident favourite: 0.80 that wins 50 % → bias, ECE, Brier and log loss all fail.
    bad = [_row(0.80, "HOME", 0.5) for _ in range(30)] + [_row(0.80, "AWAY", 0.5) for _ in range(30)]
    blockers = _gate(bad)["blockers"]
    assert {"FORWARD_BRIER_NOT_BELOW_0_25", "FORWARD_LOG_LOSS_NOT_BELOW_LOG2",
            "FORWARD_ECE_ABOVE_0_12", "FORWARD_CALIBRATION_BIAS_ABOVE_0_08"} <= set(blockers)


def test_selected_side_uses_the_away_favourite():
    rows = [_row(0.38, "AWAY", 0.55) for _ in range(31)] + [_row(0.38, "HOME", 0.55) for _ in range(19)]
    out = _gate(rows)
    assert out["mean_predicted_probability"] == pytest.approx(0.62)
    assert out["observed_hit_rate"] == pytest.approx(31 / 50)
    assert out["status"] == "PASS"


@pytest.mark.parametrize("bad", [
    {"probabilities": {"HOME": 1.0, "AWAY": 0.0}},
    {"probabilities": {"HOME": 0.6}},
    {"outcome": "DRAW"},
    {"probabilities": "x"},
])
def test_invalid_rows_fail_the_gate(bad):
    rows = _good(60, lower=0.55)
    rows[0] = {**rows[0], **bad}
    out = _gate(rows)
    assert out["status"] == "FAIL" and out["blockers"] == ["FORWARD_GRADE_ROWS_INVALID_1"]


def test_no_rows_is_insufficient():
    out = _gate([])
    assert out["status"] == "INSUFFICIENT_FORWARD_EVIDENCE" and out["graded_n"] == 0


class _Q:
    def __init__(self, data):
        self.data = data

    def select(self, *_a):
        return self

    def eq(self, *_a):
        return self

    def limit(self, *_a):
        return self

    def execute(self):
        return self


class _DB:
    def __init__(self, graded):
        self.graded = graded

    def table(self, name):
        return _Q(self.graded if name == fe.GRADED_VIEW else [{"official_event_id": r["official_event_id"]} for r in self.graded])


def test_scorecard_attaches_gate_for_nhl_only():
    rows = _good(12)
    card = scorecard(_DB(rows), {"registration_id": "r", "sport": "NHL"})
    gate = card["certification_gate"]
    assert gate["graded_n"] == 12 and gate["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert gate["blockers"] == ["FORWARD_GRADED_N_12_LT_50"]
    assert card["brier"] == pytest.approx(gate["brier"])
    # NCAAB and NCAAF have their own 200-game gates (their own test files).
    for sport in ("NFL", "SOCCER", None):
        assert "certification_gate" not in scorecard(_DB(rows), {"registration_id": "r", "sport": sport})
