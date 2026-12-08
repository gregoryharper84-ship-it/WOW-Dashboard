"""NCAAB forward certification gate (owner decision 2026-12-07 ~23:45 UTC,
#433): the NFL/NHL moneyline forward gate with a 200-game graded minimum.
Evidence only: it never publishes, promotes or certifies. Fails closed."""
from __future__ import annotations

import math

import pytest

import v17.forward_evidence as fe
from v17.forward_evidence import FORWARD_GATE_POLICIES, forward_certification_gate, scorecard


def _row(i, p_home, outcome, lower=None):
    y = 1.0 if outcome == "HOME" else 0.0
    p_out = p_home if outcome == "HOME" else 1 - p_home
    row = {"official_event_id": f"ncaab-{i}", "probabilities": {"HOME": p_home, "AWAY": 1 - p_home},
           "outcome": outcome, "outcome_probability": p_out, "brier": (p_home - y) ** 2,
           "log_loss": -math.log(p_out)}
    if lower is not None:
        row["calibrated_lower_bound"] = lower
    return row


def _good(n, lower=None):
    wins = round(n * 0.62)
    return [_row(i, 0.62, "HOME" if i < wins else "AWAY", lower) for i in range(n)]


def _policy_gate(rows):
    policy = FORWARD_GATE_POLICIES["NCAAB"]
    return forward_certification_gate(rows, sport="NCAAB", min_forward=policy["min_forward"],
                                      policy_id=policy["policy_id"])


def test_policy_is_the_owner_decision_200_games():
    assert FORWARD_GATE_POLICIES["NCAAB"] == {"policy_id": "NCAAB_FORWARD_GATE_V1_OWNER_2026_12_07",
                                             "min_forward": 200}
    # NHL keeps its own minimum.
    assert FORWARD_GATE_POLICIES["NHL"]["min_forward"] == 50


def test_minimum_is_200_games():
    short = _policy_gate(_good(199, lower=0.55))
    assert short["status"] == "INSUFFICIENT_FORWARD_EVIDENCE"
    assert short["blockers"] == ["FORWARD_GRADED_N_199_LT_200"]
    out = _policy_gate(_good(200, lower=0.55))
    assert out["status"] == "PASS" and out["blockers"] == []
    assert out["policy_id"] == "NCAAB_FORWARD_GATE_V1_OWNER_2026_12_07"
    assert out["can_execute"] is False and out["probability_publishable"] is False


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


def test_ncaab_scorecard_carries_the_200_game_gate():
    # Production-shaped graded rows carry no calibrated lower bound.
    card = scorecard(_DB(_good(508)), {"registration_id": "r", "sport": "NCAAB"})
    gate = card["certification_gate"]
    assert gate["minimum_forward_required"] == 200 and gate["graded_n"] == 508
    assert gate["status"] == "FAIL"
    assert gate["blockers"] == ["FORWARD_CALIBRATED_LOWER_BOUND_UNAVAILABLE"]
    assert card["brier"] == pytest.approx(gate["brier"])
    small = scorecard(_DB(_good(40)), {"registration_id": "r", "sport": "NCAAB"})["certification_gate"]
    assert small["blockers"] == ["FORWARD_GRADED_N_40_LT_200"]
