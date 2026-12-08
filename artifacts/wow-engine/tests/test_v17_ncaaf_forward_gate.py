"""NCAAF forward certification gate (owner decision Greg 2026-12-08 19:43 UTC,
"Let's do 200 games", #433): the NFL/NHL/NCAAB moneyline forward gate with a
200-game graded minimum. Past graded games count when scored with the frozen
NCAAF lower bound (#3094/#3096). Evidence only: it never publishes, promotes or
certifies. Fails closed."""
from __future__ import annotations

import math

import pytest

import v17.forward_bound_calibrator as fbc
import v17.forward_evidence as fe
from v17.forward_evidence import FORWARD_GATE_POLICIES, forward_certification_gate, scorecard

POLICY_ID = "NCAAF_FORWARD_GATE_V1_OWNER_2026_12_08"


def _row(i, p_home, outcome, lower=None):
    y = 1.0 if outcome == "HOME" else 0.0
    p_out = p_home if outcome == "HOME" else 1 - p_home
    row = {"official_event_id": f"ncaaf-{i}", "probabilities": {"HOME": p_home, "AWAY": 1 - p_home},
           "outcome": outcome, "outcome_probability": p_out, "brier": (p_home - y) ** 2,
           "log_loss": -math.log(p_out)}
    if lower is not None:
        row["calibrated_lower_bound"] = lower
    return row


def _good(n, lower=None, p_home=0.72):
    wins = round(n * p_home)
    return [_row(i, p_home, "HOME" if i < wins else "AWAY", lower) for i in range(n)]


def _policy_gate(rows):
    policy = FORWARD_GATE_POLICIES["NCAAF"]
    return forward_certification_gate(rows, sport="NCAAF", min_forward=policy["min_forward"],
                                      policy_id=policy["policy_id"])


def test_policy_is_the_owner_decision_200_games():
    assert FORWARD_GATE_POLICIES["NCAAF"] == {"policy_id": POLICY_ID, "min_forward": 200}
    # Other sports keep their own minimums.
    assert FORWARD_GATE_POLICIES["NCAAB"]["min_forward"] == 200
    assert FORWARD_GATE_POLICIES["NHL"]["min_forward"] == 50


def test_minimum_is_200_games():
    short = _policy_gate(_good(199, lower=0.6))
    assert short["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert short["blockers"] == ["FORWARD_GRADED_N_199_LT_200"]
    out = _policy_gate(_good(200, lower=0.6))
    assert out["status"] == "PASS" and out["blockers"] == []
    assert out["policy_id"] == POLICY_ID
    assert out["can_execute"] is False and out["probability_publishable"] is False


def test_thresholds_are_unchanged_from_the_other_sports():
    # A miscalibrated sample of the minimum size still fails.
    rows = [_row(i, 0.9, "HOME" if i < 100 else "AWAY", 0.85) for i in range(200)]
    out = _policy_gate(rows)
    assert out["status"] == "FAIL" and out["blockers"]


def test_research_candidate_without_lower_bound_fails_closed_at_any_size():
    out = _policy_gate(_good(500))
    assert out["status"] == "FAIL"
    assert out["blockers"] == ["FORWARD_CALIBRATED_LOWER_BOUND_UNAVAILABLE"]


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
        if name == fe.GRADED_VIEW:
            return _Q(self.graded)
        return _Q([{"official_event_id": row["official_event_id"]} for row in self.graded])


def test_ncaaf_scorecard_without_a_bound_carries_the_gate_and_fails_closed():
    card = scorecard(_DB(_good(77)), {"registration_id": "r", "sport": "NCAAF"})
    gate = card["certification_gate"]
    assert gate["minimum_forward_required"] == 200 and gate["graded_n"] == 77
    assert gate["blockers"] == ["FORWARD_GRADED_N_77_LT_200"]
    big = scorecard(_DB(_good(250)), {"registration_id": "r", "sport": "NCAAF"})["certification_gate"]
    assert big["status"] == "FAIL" and big["blockers"] == ["FORWARD_CALIBRATED_LOWER_BOUND_UNAVAILABLE"]


def test_ncaaf_past_games_count_with_the_frozen_bound():
    frozen = fbc.load_frozen(fbc.NCAAF_BOUND_CALIBRATOR_ID)
    reg = {"registration_id": "r", "sport": "NCAAF"}
    card = scorecard(_DB(_good(77)), reg, bound_calibrator_id=fbc.NCAAF_BOUND_CALIBRATOR_ID,
                     bound_bins=frozen["bins"])
    gate = card["certification_gate"]
    assert gate["retrospective_n"] == 77 and gate["prospective_n"] == 0
    assert gate["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert gate["blockers"] == ["FORWARD_GRADED_N_77_LT_200"]
    full = scorecard(_DB(_good(200)), reg, bound_calibrator_id=fbc.NCAAF_BOUND_CALIBRATOR_ID,
                     bound_bins=frozen["bins"])["certification_gate"]
    assert full["retrospective_n"] == 200 and full["graded_n"] == 200
    assert full["policy_id"] == POLICY_ID
    # 0.72 maps to the frozen bin with raw_mean 0.7123 (Wilson lower 0.645); hit rate 0.72.
    assert full["status"] == "PASS" and full["blockers"] == []
    assert full["can_execute"] is False and full["probability_publishable"] is False
