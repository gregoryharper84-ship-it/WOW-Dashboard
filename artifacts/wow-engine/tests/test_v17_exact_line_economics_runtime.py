"""PRESERVE and wiring checks for the post-score exact-line economics gate."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from v17.exact_line_economics_runtime import (
    attach_exact_line_economics,
    install_exact_line_market_economics,
)
from v17.team_event_probability_preservation import (
    score_team_event_request as score_preserved_team_event,
)
from v17.test_team_event_request_runtime import _GovernedEventApi, _base
import v17.team_event_request_runtime as team_event_module


NOW = datetime(2026, 12, 18, 23, 0, tzinfo=timezone.utc)


def _request(**overrides):
    payload = {
        "official_event_id": "nba-runtime-1",
        "home_team": "New York Knicks",
        "away_team": "San Antonio Spurs",
        "settlement_basis": "FULL_GAME_INCLUDING_OT",
        "event_start_time_utc": (NOW + timedelta(hours=3)).isoformat(),
        "sport": "NBA",
        "league": "NBA",
        "market_input": {
            "market_family": "MONEYLINE",
            "selection": "San Antonio Spurs",
            "american_odds": -620,
            "captured_at": (NOW - timedelta(minutes=3)).isoformat(),
            "settlement_basis": "FULL_GAME_INCLUDING_OT",
        },
        "market_prior": {"source": "CALLER", "home_probability": 0.22, "away_probability": 0.78},
    }
    payload.update(overrides)
    return SimpleNamespace(**payload)


def _result(**overrides):
    payload = {
        "official_event_id": "nba-runtime-1",
        "event_prediction_id": "pred-runtime-1",
        "model_timestamp": (NOW - timedelta(minutes=5)).isoformat(),
        "calibrated_home_probability": 0.22,
        "calibrated_away_probability": 0.80,
        "calibrated_home_lower_bound": 0.16,
        "calibrated_away_lower_bound": 0.74,
        "calibrated_home_upper_bound": 0.28,
        "calibrated_away_upper_bound": 0.86,
        "probability_publishable": True,
        "rank_eligible": True,
        "terminal_label": "FINAL_APPROVED",
        "terminal_ceiling": "FINAL_APPROVED",
        "blockers": ["EXISTING_BLOCKER"],
        "can_execute": False,
    }
    payload.update(overrides)
    return payload


def test_runtime_attaches_reject_without_mutating_sporting_or_terminal_fields():
    req = _request()
    original_prior = dict(req.market_prior)
    result = attach_exact_line_economics(req, _result(), as_of=NOW)
    economics = result["exact_line_market_economics"]
    decision = economics["decisions"][0]

    assert req.market_prior == original_prior
    assert result["calibrated_away_probability"] == 0.80
    assert result["calibrated_away_lower_bound"] == 0.74
    assert result["probability_publishable"] is True
    assert result["rank_eligible"] is True
    assert result["terminal_label"] == "FINAL_APPROVED"
    assert result["blockers"] == ["EXISTING_BLOCKER"]
    assert decision["decision"] == "REJECT"
    assert "INSUFFICIENT_LOWER_BOUND_EDGE" in decision["blockers"]
    assert economics["publishable_pick"] is False
    assert economics["probability_rank_mutated"] is False
    assert result["can_execute"] is False


def test_missing_american_price_blocks_economics_and_keeps_sporting_package():
    req = _request(market_input=None)
    result = attach_exact_line_economics(req, _result(), as_of=NOW)
    decision = result["exact_line_market_economics"]["decisions"][0]
    assert "EXACT_MARKET_PRICE_UNAVAILABLE" in decision["blockers"]
    assert result["calibrated_away_probability"] == 0.80
    assert result["probability_publishable"] is True
    assert result["rank_eligible"] is True


def test_installer_preserves_original_score_call_and_core_output():
    calls = []

    def score(request, *, event_api, canonical_hydration_required=False):
        calls.append((request, event_api, canonical_hydration_required))
        return _result()

    module = SimpleNamespace(score_team_event_request=score)
    assert install_exact_line_market_economics(module) is True
    result = module.score_team_event_request(_request(), event_api=object())
    assert len(calls) == 1
    assert result["calibrated_away_lower_bound"] == 0.74
    assert result["exact_line_market_economics"]["can_execute"] is False
    assert install_exact_line_market_economics(module) is True


def test_nfl_runtime_diagnostic_does_not_authorize_retraining():
    req = _request(
        official_event_id="nfl-runtime-1",
        sport="NFL",
        league="NFL",
        home_team="Buffalo Bills",
        away_team="Miami Dolphins",
        market_input={
            "selection": "Buffalo Bills",
            "american_odds": -150,
            "captured_at": (NOW - timedelta(minutes=2)).isoformat(),
            "settlement_basis": "FULL_GAME_INCLUDING_OT",
        },
    )
    result = attach_exact_line_economics(
        req,
        _result(
            official_event_id="nfl-runtime-1",
            calibrated_home_probability=0.62,
            calibrated_home_lower_bound=0.58,
            calibrated_home_upper_bound=0.67,
        ),
        as_of=NOW,
    )
    diagnostic = result["nfl_home_away_identity_diagnostic"]
    assert diagnostic["investigation_lane"] == "DATA_INTEGRITY"
    assert diagnostic["model_retrain_authorized"] is False
    assert diagnostic["status"] == "ORIENTATION_INCOMPLETE"
    assert result["calibrated_home_probability"] == 0.62


def test_zero_lower_bound_is_not_replaced_by_the_other_side():
    req = _request()
    result = attach_exact_line_economics(
        req,
        _result(
            calibrated_away_probability=0.15,
            calibrated_away_lower_bound=0.0,
            calibrated_away_upper_bound=0.22,
            calibrated_home_lower_bound=0.70,
            calibrated_lower_bound=0.70,
        ),
        as_of=NOW,
    )
    decision = result["exact_line_market_economics"]["decisions"][0]
    assert decision["calibrated_probability"] == 0.15
    assert decision["calibrated_lower_bound"] == 0.0
    assert result["calibrated_away_lower_bound"] == 0.0


def test_two_sided_quotes_do_not_require_both_sides_to_pass():
    req = _request(market_input=None)
    captured = (NOW - timedelta(minutes=2)).isoformat()
    result = attach_exact_line_economics(
        req,
        _result(
            calibrated_home_probability=0.48,
            calibrated_home_lower_bound=0.43,
            calibrated_home_upper_bound=0.55,
            calibrated_away_probability=0.52,
            calibrated_away_lower_bound=0.47,
            calibrated_away_upper_bound=0.58,
            llp_market_features_shadow={
                "current": {
                    "timestamp": captured,
                    "best_price": {
                        "home": {"american_odds": 150, "updated_at": captured},
                        "away": {"american_odds": -180, "updated_at": captured},
                    },
                }
            },
        ),
        as_of=NOW,
    )
    economics = result["exact_line_market_economics"]
    by_selection = {row["selection"]: row for row in economics["decisions"]}
    assert by_selection["New York Knicks"]["economic_pass"] is True
    assert by_selection["San Antonio Spurs"]["economic_pass"] is False
    assert economics["economic_pass"] is False
    assert economics["publishable_pick"] is False


def test_preservation_route_keeps_published_probability_when_receipt_is_missing():
    original = team_event_module.score_team_event_request
    installed_flag = getattr(
        team_event_module, "_v17_exact_line_market_economics_installed", False
    )
    try:
        if installed_flag:
            team_event_module.score_team_event_request = (
                team_event_module._v17_exact_line_market_economics_original
            )
            team_event_module._v17_exact_line_market_economics_installed = False
        assert install_exact_line_market_economics(team_event_module) is True
        req = _base(
            market_input={
                "market_family": "MONEYLINE",
                "selection": "Home Team",
                "american_odds": -150,
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "settlement_basis": "FULL_GAME_INCLUDING_EXTRA_INNINGS",
            }
        )
        result = score_preserved_team_event(req, event_api=_GovernedEventApi)
        economics = result["exact_line_market_economics"]
        assert result["probability_publishable"] is True
        assert result["calibrated_home_probability"] == 0.60
        assert result["terminal_label"] == "FINAL_APPROVED"
        assert result["global_terminal_authority"] == "V17_TERMINAL_REDUCER"
        assert economics["publishable_pick"] is False
        assert economics["economic_pass"] is False
        assert "MISSING_PREDICTION_RECEIPT" in economics["decisions"][0]["blockers"]
        assert result["can_execute"] is False
    finally:
        team_event_module.score_team_event_request = original
        if installed_flag:
            team_event_module._v17_exact_line_market_economics_installed = True
        elif hasattr(team_event_module, "_v17_exact_line_market_economics_installed"):
            team_event_module._v17_exact_line_market_economics_installed = False
