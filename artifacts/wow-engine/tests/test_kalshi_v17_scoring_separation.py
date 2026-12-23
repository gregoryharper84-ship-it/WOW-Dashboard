from pick_request_runtime_core import (\n    KalshiContractIdentity,\n    PickRequestRow,\n    _kalshi_contract_snapshot,\n    _market_quotes_for_scoring,\n)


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


def _kalshi_identity(**overrides):
    values = {
        "ticker": "KXNBA3PT-26DEC22DALGSW-PODZ-3",
        "series_ticker": "KXNBA3PT",
        "event_ticker": "KXNBA3PT-26DEC22DALGSW",
        "source_captured_at": "2026-12-22T20:00:00Z",
        "rules_primary": "Player must participate; threshold applies to full game.",
        "rules_secondary": "Official league statistics determine settlement.",
        "market_type": "binary",
        "yes_sub_title": "3 or more",
        "no_sub_title": "2 or fewer",
        "combo_market": False,
        "underlying_count": 1,
        "can_execute": False,
    }
    values.update(overrides)
    return KalshiContractIdentity(**values)


def test_exact_kalshi_contract_identity_is_normalized_and_server_hashed():
    row = _row("Kalshi")
    row.kalshi_contract_identity = _kalshi_identity()
    observed = _kalshi_contract_snapshot(row)

    assert observed["ticker"] == "KXNBA3PT-26DEC22DALGSW-PODZ-3"
    assert observed["series_ticker"] == "KXNBA3PT"
    assert observed["event_ticker"] == "KXNBA3PT-26DEC22DALGSW"
    assert observed["source_hash"]
    assert observed["can_execute"] is False
    assert "source_hash" not in _kalshi_identity().model_dump()


def test_kalshi_scoring_requires_exact_contract_identity():
    with pytest.raises(ValueError, match="KALSHI_CONTRACT_IDENTITY_REQUIRED"):
        _kalshi_contract_snapshot(_row("Kalshi"))


def test_kalshi_contract_ticker_hierarchy_must_match():
    row = _row("Kalshi")
    row.kalshi_contract_identity = _kalshi_identity(
        ticker="KXNBA3PT-26DEC22OTHER-PODZ-3"
    )
    with pytest.raises(ValueError, match="KALSHI_CONTRACT_IDENTITY_MISMATCH"):
        _kalshi_contract_snapshot(row)


def test_kalshi_contract_requires_source_rules():
    row = _row("Kalshi")
    row.kalshi_contract_identity = _kalshi_identity(
        rules_primary=None, rules_secondary=None
    )
    with pytest.raises(ValueError, match="KALSHI_CONTRACT_RULES_MISSING"):
        _kalshi_contract_snapshot(row)


def test_kalshi_combo_contracts_fail_closed():
    row = _row("Kalshi")
    row.kalshi_contract_identity = _kalshi_identity(
        combo_market=True, underlying_count=3
    )
    with pytest.raises(ValueError, match="KALSHI_COMBO_CONTRACT_NOT_SUPPORTED"):
        _kalshi_contract_snapshot(row)


def test_non_kalshi_provider_cannot_attach_kalshi_identity():
    row = _row("PrizePicks")
    row.kalshi_contract_identity = _kalshi_identity()
    with pytest.raises(ValueError, match="KALSHI_CONTRACT_PROVIDER_MISMATCH"):
        _kalshi_contract_snapshot(row)


def test_kalshi_identity_source_hash_changes_when_rules_change():
    row_a = _row("Kalshi")
    row_a.kalshi_contract_identity = _kalshi_identity()
    row_b = _row("Kalshi")
    row_b.kalshi_contract_identity = _kalshi_identity(
        rules_primary="A materially different settlement rule."
    )
    assert _kalshi_contract_snapshot(row_a)["source_hash"] != _kalshi_contract_snapshot(row_b)["source_hash"]
