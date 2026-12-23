from pick_request_runtime_core import PickRequestRow, _market_quotes_for_scoring


def _row(platform, market_side_a=None, market_side_b=None):
    return PickRequestRow.model_construct(
        platform=platform,
        market_side_a=market_side_a,
        market_side_b=market_side_b,
    )


def test_kalshi_yes_no_contract_quotes_never_enter_fitted_probability_request():
    yes = {"side": "YES", "price": 0.42, "ticker": "KXNBA3PT-EXAMPLE"}
    no = {"side": "NO", "price": 0.58, "ticker": "KXNBA3PT-EXAMPLE"}

    assert _market_quotes_for_scoring(_row("Kalshi", yes, no)) == {}
    assert _market_quotes_for_scoring(_row("KALSHI", yes, no)) == {}


def test_non_kalshi_two_way_market_evidence_remains_backward_compatible():
    more = {"side": "MORE", "american_odds": -110}
    less = {"side": "LESS", "american_odds": -105}

    assert _market_quotes_for_scoring(_row("PrizePicks", more, less)) == {
        "market_side_a": more,
        "market_side_b": less,
    }


def test_missing_market_quotes_remain_omitted():
    assert _market_quotes_for_scoring(_row("Kalshi")) == {}
    assert _market_quotes_for_scoring(_row("PrizePicks")) == {}
