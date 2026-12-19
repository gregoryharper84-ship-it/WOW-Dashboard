"""P0 reproduction and acceptance for exact-line economics and provenance.

The gate is downstream of sporting probability. Market prices never become
sporting probabilities, and an economic pass never authorizes publication or
execution.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from v17.exact_line_market_economics import (
    DEFAULT_SAFETY_BUFFER,
    american_breakeven_probability,
    evaluate_exact_line_economics,
)
from v17.nfl_home_away_identity_diagnostic import diagnose_nfl_home_away_identity


NOW = datetime(2026, 12, 18, 23, 0, tzinfo=timezone.utc)
PREGAME = (NOW - timedelta(minutes=4)).isoformat()
EVENT_START = (NOW + timedelta(hours=2)).isoformat()


def _sporting(**overrides):
    payload = {
        "calibrated_probability": 0.80,
        "calibrated_lower_bound": 0.74,
        "calibrated_upper_bound": 0.86,
        "epistemic_uncertainty": 0.06,
        "probability_publishable": True,
        "rank_eligible": True,
    }
    payload.update(overrides)
    return payload


def _identity(**overrides):
    payload = {
        "official_event_id": "nba-20261218-sas-nyk",
        "home_team": "New York Knicks",
        "away_team": "San Antonio Spurs",
        "selection": "San Antonio Spurs",
        "settlement_basis": "FULL_GAME_INCLUDING_OT",
        "event_start_time_utc": EVENT_START,
        "sport": "NBA",
        "league": "NBA",
    }
    payload.update(overrides)
    return payload


def _market(**overrides):
    payload = {
        "official_event_id": "nba-20261218-sas-nyk",
        "home_team": "New York Knicks",
        "away_team": "San Antonio Spurs",
        "selection": "San Antonio Spurs",
        "american_odds": -620,
        "captured_at": PREGAME,
        "settlement_basis": "FULL_GAME_INCLUDING_OT",
    }
    payload.update(overrides)
    return payload


def _receipt(**overrides):
    payload = {
        "prediction_id": "pred-sas-ml-1",
        "official_event_id": "nba-20261218-sas-nyk",
        "home_team": "New York Knicks",
        "away_team": "San Antonio Spurs",
        "selection": "San Antonio Spurs",
        "frozen_at": PREGAME,
        "american_odds": -620,
        "settlement_basis": "FULL_GAME_INCLUDING_OT",
        "immutable": True,
    }
    payload.update(overrides)
    return payload


def test_american_odds_convert_to_raw_breakeven_not_sporting_probability():
    assert american_breakeven_probability(-620) == pytest.approx(620 / 720)
    assert american_breakeven_probability(-280) == pytest.approx(280 / 380)
    assert american_breakeven_probability(150) == pytest.approx(100 / 250)
    assert american_breakeven_probability(-620) != pytest.approx(0.74)


def test_missing_bounds_are_unavailable_not_interval_invalid():
    result = evaluate_exact_line_economics(
        _sporting(calibrated_upper_bound=None),
        _market(),
        _receipt(),
        _identity(),
        as_of=NOW,
    )
    assert result.economic_pass is False
    assert "CALIBRATED_UPPER_BOUND_UNAVAILABLE" in result.blockers
    assert "PROBABILITY_INTERVAL_INVALID" not in result.blockers


def test_probability_interval_invariants_are_required():
    result = evaluate_exact_line_economics(
        _sporting(calibrated_lower_bound=0.81, calibrated_probability=0.80),
        _market(),
        _receipt(),
        _identity(),
        as_of=NOW,
    )
    assert result.economic_pass is False
    assert "PROBABILITY_INTERVAL_INVALID" in result.blockers
    assert result.sporting_probability_preserved is True
    assert result.publishable_pick is False
    assert result.can_execute is False


def test_point_estimate_edge_cannot_override_insufficient_lower_bound_edge():
    result = evaluate_exact_line_economics(
        _sporting(
            calibrated_probability=0.90,
            calibrated_lower_bound=0.74,
            calibrated_upper_bound=0.93,
        ),
        _market(american_odds=-620),
        _receipt(american_odds=-620),
        _identity(selection="San Antonio Spurs"),
        as_of=NOW,
    )
    assert result.break_even_probability == pytest.approx(620 / 720)
    assert result.point_estimate_edge > 0
    assert result.lower_bound_edge < 0
    assert result.economic_pass is False
    assert "INSUFFICIENT_LOWER_BOUND_EDGE" in result.blockers
    assert result.decision == "REJECT"


@pytest.mark.parametrize(
    "selection,odds,lower,upper,calibrated,expected_pass",
    [
        ("San Antonio Spurs", -620, 0.74, 0.86, 0.80, False),
        ("New York Knicks", -280, 0.69, 0.80, 0.75, False),
        ("Underdog", 150, 0.43, 0.55, 0.48, True),
    ],
)
def test_postmortem_examples_use_lower_bound_plus_buffer(
    selection, odds, lower, upper, calibrated, expected_pass
):
    identity = _identity(selection=selection)
    market = _market(selection=selection, american_odds=odds)
    receipt = _receipt(selection=selection, american_odds=odds)
    if selection == "New York Knicks":
        identity["home_team"] = "New York Knicks"
        market["home_team"] = "New York Knicks"
        receipt["home_team"] = "New York Knicks"
    if selection == "Underdog":
        identity.update(
            {
                "home_team": "Favorite",
                "away_team": "Underdog",
                "official_event_id": "nba-underdog-1",
            }
        )
        market.update(
            {
                "home_team": "Favorite",
                "away_team": "Underdog",
                "official_event_id": "nba-underdog-1",
            }
        )
        receipt.update(
            {
                "home_team": "Favorite",
                "away_team": "Underdog",
                "official_event_id": "nba-underdog-1",
            }
        )
    result = evaluate_exact_line_economics(
        _sporting(
            calibrated_probability=calibrated,
            calibrated_lower_bound=lower,
            calibrated_upper_bound=upper,
        ),
        market,
        receipt,
        identity,
        as_of=NOW,
    )
    assert result.safety_buffer == pytest.approx(DEFAULT_SAFETY_BUFFER)
    assert result.economic_pass is expected_pass
    assert result.publishable_pick is False
    assert result.can_execute is False
    if expected_pass:
        assert result.decision == "ECONOMIC_PASS"
    else:
        assert result.decision == "REJECT"
        assert "INSUFFICIENT_LOWER_BOUND_EDGE" in result.blockers


@pytest.mark.parametrize(
    "market_overrides,receipt_overrides,blocker",
    [
        ({"captured_at": (NOW - timedelta(minutes=20)).isoformat()}, {}, "STALE_PRICE"),
        ({"official_event_id": "wrong-event"}, {}, "EVENT_ID_MISMATCH"),
        (
            {"home_team": "San Antonio Spurs", "away_team": "New York Knicks"},
            {},
            "HOME_AWAY_ORIENTATION_MISMATCH",
        ),
        ({"settlement_basis": "REGULATION_ONLY"}, {}, "SETTLEMENT_RULES_CHANGED"),
        ({}, {"prediction_id": ""}, "MISSING_PREDICTION_RECEIPT"),
        ({}, {"immutable": False}, "MISSING_PREDICTION_RECEIPT"),
    ],
)
def test_exact_market_identity_failures_are_fail_closed(
    market_overrides, receipt_overrides, blocker
):
    result = evaluate_exact_line_economics(
        _sporting(
            calibrated_probability=0.48,
            calibrated_lower_bound=0.43,
            calibrated_upper_bound=0.55,
        ),
        _market(selection="Underdog", american_odds=150, **{
            "home_team": "Favorite",
            "away_team": "Underdog",
            "official_event_id": "nba-underdog-1",
            **market_overrides,
        }),
        _receipt(selection="Underdog", american_odds=150, **{
            "home_team": "Favorite",
            "away_team": "Underdog",
            "official_event_id": "nba-underdog-1",
            **receipt_overrides,
        }),
        _identity(
            selection="Underdog",
            home_team="Favorite",
            away_team="Underdog",
            official_event_id="nba-underdog-1",
        ),
        as_of=NOW,
    )
    assert result.economic_pass is False
    assert blocker in result.blockers
    assert result.sporting_probability_preserved is True
    assert result.publishable_pick is False


def test_missing_market_price_does_not_erase_sporting_probability():
    result = evaluate_exact_line_economics(
        _sporting(),
        None,
        _receipt(),
        _identity(),
        as_of=NOW,
    )
    assert result.economic_pass is False
    assert "EXACT_MARKET_PRICE_UNAVAILABLE" in result.blockers
    assert result.calibrated_probability == pytest.approx(0.80)
    assert result.sporting_probability_preserved is True
    assert result.probability_mutated_by_market is False


def test_economic_pass_is_not_a_publishable_pick():
    result = evaluate_exact_line_economics(
        _sporting(
            calibrated_probability=0.48,
            calibrated_lower_bound=0.43,
            calibrated_upper_bound=0.55,
            probability_publishable=False,
            rank_eligible=False,
        ),
        _market(
            selection="Underdog",
            american_odds=150,
            home_team="Favorite",
            away_team="Underdog",
            official_event_id="nba-underdog-1",
        ),
        _receipt(
            selection="Underdog",
            american_odds=150,
            home_team="Favorite",
            away_team="Underdog",
            official_event_id="nba-underdog-1",
        ),
        _identity(
            selection="Underdog",
            home_team="Favorite",
            away_team="Underdog",
            official_event_id="nba-underdog-1",
        ),
        as_of=NOW,
    )
    assert result.economic_pass is True
    assert result.publishable_pick is False
    assert result.terminal_authority == "V17_TERMINAL_REDUCER"
    assert result.economics_owner == "EXACT_LINE_MARKET_ECONOMICS"
    assert result.sporting_owner == "LLP_TEAM_BETTING_ENGINE"
    assert result.can_execute is False


def test_nfl_home_away_mismatch_is_data_integrity_not_retraining():
    diagnostic = diagnose_nfl_home_away_identity(
        request_home="Buffalo Bills",
        request_away="Miami Dolphins",
        receipt_home="Miami Dolphins",
        receipt_away="Buffalo Bills",
        market_home="Buffalo Bills",
        market_away="Miami Dolphins",
        official_event_id="nfl-20261218-mia-buf",
    )
    assert diagnostic["status"] == "ORIENTATION_MISMATCH"
    assert diagnostic["investigation_lane"] == "DATA_INTEGRITY"
    assert diagnostic["model_retrain_authorized"] is False
    assert diagnostic["sporting_probability_mutated"] is False
    assert diagnostic["can_execute"] is False
