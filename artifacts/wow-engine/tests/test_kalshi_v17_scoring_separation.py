import pytest
from types import SimpleNamespace

from pick_request_runtime_core import (
    KalshiContractIdentity,
    PickRequestRow,
    _kalshi_contract_snapshot,
    _market_quotes_for_scoring,
    _snapshot_payload,
)


def _row(platform, market_side_a=None, market_side_b=None):
    return PickRequestRow.model_construct(
        platform=platform,
        event_start_time="2026-12-22T20:30:00Z",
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


def _snapshot_row(identity):
    evidence = SimpleNamespace(
        game_log=[10.0] * 10,
        box_score_log=[{} for _ in range(10)],
        role_status={"status": "starter"},
        role_timestamp="2026-12-22T19:00:00Z",
        opportunity_ledger={"attempts": 4},
        source_timestamps={"stats": "2026-12-22T19:00:00Z"},
        evidence_version="PROP_EVIDENCE_V1",
        rate_provenance="official-box-scores",
        opponent_context=None,
    )
    return PickRequestRow.model_construct(
        platform="Kalshi",
        event_start_time="2026-12-22T20:30:00Z",
        line=2.5,
        evidence=evidence,
        kalshi_contract_identity=identity,
    )


def _normalized_snapshot_fields():
    return {
        "event_id": "NBA-DAL-GSW-2026-12-22",
        "event_start_time": "2026-12-22T20:30:00Z",
        "sport": "NBA",
        "player": "Brandin Podziemski",
        "stat_type": "THREES",
        "captured_at": "2026-12-22T19:00:00+00:00",
        "role_timestamp": "2026-12-22T19:00:00+00:00",
        "source_timestamps": {"stats": "2026-12-22T19:00:00+00:00"},
    }


def test_exact_kalshi_contract_rules_are_bound_to_immutable_snapshot():
    row = _snapshot_row(_kalshi_identity())
    snapshot_id, fingerprint, persisted = _snapshot_payload(
        row, _normalized_snapshot_fields()
    )
    assert persisted["source_snapshot_id"] == snapshot_id
    assert persisted["kalshi_contract_identity"]["ticker"] == row.kalshi_contract_identity.ticker
    assert persisted["kalshi_contract_identity"]["source_hash"]
    assert persisted["kalshi_contract_identity"]["can_execute"] is False

    changed = _snapshot_row(_kalshi_identity(
        rules_primary="A changed official settlement rule."
    ))
    changed_id, changed_fingerprint, changed_payload = _snapshot_payload(
        changed, _normalized_snapshot_fields()
    )
    assert changed_id != snapshot_id
    assert changed_fingerprint != fingerprint
    assert changed_payload["kalshi_contract_identity"]["source_hash"] != persisted["kalshi_contract_identity"]["source_hash"]


def test_kalshi_snapshot_fails_closed_without_contract_identity():
    row = _snapshot_row(None)
    with pytest.raises(ValueError, match="KALSHI_CONTRACT_IDENTITY_REQUIRED"):
        _snapshot_payload(row, _normalized_snapshot_fields())


def test_kalshi_contract_rejects_invalid_underlying_count():
    row = _row("Kalshi")
    row.kalshi_contract_identity = _kalshi_identity(underlying_count=0)
    with pytest.raises(ValueError, match="KALSHI_UNDERLYING_COUNT_INVALID"):
        _kalshi_contract_snapshot(row)


def test_kalshi_contract_rejects_future_source_capture():
    row = _row("Kalshi")
    row.kalshi_contract_identity = _kalshi_identity(
        source_captured_at="2030-01-01T00:00:00Z"
    )
    with pytest.raises(ValueError, match="KALSHI_CONTRACT_CAPTURE_IN_FUTURE"):
        _kalshi_contract_snapshot(row)


def test_kalshi_contract_rules_must_be_captured_before_event_start():
    row = _row("Kalshi")
    row.kalshi_contract_identity = _kalshi_identity(
        source_captured_at="2026-12-22T20:45:00Z"
    )
    with pytest.raises(ValueError, match="KALSHI_CONTRACT_CAPTURE_NOT_PREGAME"):
        _kalshi_contract_snapshot(row)


def test_kalshi_quote_provider_is_detected_even_without_row_platform():
    yes = {"side": "YES", "price": 0.42, "provider": "KALSHI"}
    no = {"side": "NO", "price": 0.58, "provider": "Kalshi"}
    assert _market_quotes_for_scoring(_row(None, yes, no)) == {}


def test_mixed_provider_conflict_cannot_smuggle_kalshi_quote_into_prior():
    kalshi = {"side": "YES", "price": 0.42, "provider": "KALSHI"}
    sportsbook = {"side": "LESS", "american_odds": 105, "provider": "Sportsbook"}
    assert _market_quotes_for_scoring(_row("Sportsbook", kalshi, sportsbook)) == {}
