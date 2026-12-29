from urllib.parse import parse_qs, urlparse

import pytest

from decimal import Decimal

from kalshi_weather_v2.fee_policy import FeePolicySnapshot
from kalshi_weather_v2.kalshi_market_data import KalshiOrderbookEvidence
from kalshi_weather_v2.kalshi_sports_discovery import (
    evaluate_executable_quote,
    quote_contract_fee,
    KalshiSportsDiscoveryError,
    KalshiSportsMarketDiscovery,
)


def market(ticker="KXNBA3PT-26DEC22DALGSW-PODZ-3", **overrides):
    value = {
        "ticker": ticker,
        "series_ticker": "KXNBA3PT",
        "event_ticker": "KXNBA3PT-26DEC22DALGSW",
        "title": "Brandin Podziemski: 3+ three-pointers",
        "yes_sub_title": "3 or more",
        "no_sub_title": "2 or fewer",
        "status": "active",
        "open_time": "2026-12-22T00:00:00Z",
        "close_time": "2026-12-22T23:00:00Z",
        "rules_primary": "Official NBA box score; player must appear.",
        "rules_secondary": "Voids if player does not participate.",
        "market_type": "player_prop",
        "mve_collection_ticker": None,
        "underlying_count": 1,
    }
    value.update(overrides)
    return value


def test_series_discovery_is_scoped_and_cursor_complete():
    calls = []

    def get_json(url, params):
        calls.append(url)
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        assert query["series_ticker"] == ["KXNBA3PT"]
        if query.get("cursor") == ["next"]:
            return {"markets": [market("KXNBA3PT-SECOND")], "cursor": ""}
        return {"markets": [market()], "cursor": "next"}

    rows = KalshiSportsMarketDiscovery(get_json).discover_series("kxnba3pt")
    assert len(rows) == 2
    assert rows[0].ticker == "KXNBA3PT-26DEC22DALGSW-PODZ-3"
    assert rows[0].settlement_rules_present is True
    assert rows[0].combo_market is False
    assert len(calls) == 2


def test_nfl_series_discovery_uses_exact_requested_series():
    def get_json(url, params):
        assert "series_ticker=KXNFLPASSYDS" in url
        return {"markets": [market("KXNFLPASSYDS-26DEC22NEKC-QB-250", series_ticker="KXNFLPASSYDS")], "cursor": ""}

    rows = KalshiSportsMarketDiscovery(get_json).discover_series("KXNFLPASSYDS")
    assert rows[0].series_ticker == "KXNFLPASSYDS"


def test_series_identity_mismatch_fails_closed():
    def get_json(url, params):
        return {"markets": [market(series_ticker="KXNBAPTS")], "cursor": ""}
    with pytest.raises(KalshiSportsDiscoveryError) as exc:
        KalshiSportsMarketDiscovery(get_json).discover_series("KXNBA3PT")
    assert exc.value.code == "KALSHI_MARKET_SERIES_IDENTITY_MISMATCH"


def test_duplicate_ticker_across_pages_fails_closed():
    def get_json(url, params):
        if "cursor=next" in url:
            return {"markets": [market()], "cursor": ""}
        return {"markets": [market()], "cursor": "next"}
    with pytest.raises(KalshiSportsDiscoveryError) as exc:
        KalshiSportsMarketDiscovery(get_json).discover_series("KXNBA3PT")
    assert exc.value.code == "KALSHI_MARKET_DUPLICATE_TICKER"


def test_repeated_cursor_fails_closed():
    def get_json(url, params):
        return {"markets": [market("KXNBA3PT-ONE" if "cursor=" not in url else "KXNBA3PT-TWO")], "cursor": "repeat"}
    with pytest.raises(KalshiSportsDiscoveryError) as exc:
        KalshiSportsMarketDiscovery(get_json).discover_series("KXNBA3PT", max_pages=3)
    assert exc.value.code == "KALSHI_MARKET_CURSOR_CYCLE"


def test_page_bound_fails_closed_when_cursor_remains():
    def get_json(url, params):
        suffix = "ONE" if "cursor=" not in url else "TWO"
        return {"markets": [market(f"KXNBA3PT-{suffix}")], "cursor": f"cursor-{suffix}"}
    with pytest.raises(KalshiSportsDiscoveryError) as exc:
        KalshiSportsMarketDiscovery(get_json).discover_series("KXNBA3PT", max_pages=1)
    assert exc.value.code == "KALSHI_MARKET_PAGINATION_INCOMPLETE"


def test_combo_market_is_preserved_but_explicitly_marked():
    def get_json(url, params):
        return {"markets": [market(mve_collection_ticker="KXMVE-NBA-123", underlying_count=3)], "cursor": ""}
    row = KalshiSportsMarketDiscovery(get_json).discover_series("KXNBA3PT")[0]
    assert row.combo_market is True
    assert row.can_execute is False


def test_missing_rules_are_not_inferred():
    def get_json(url, params):
        return {"markets": [market(rules_primary="", rules_secondary=None)], "cursor": ""}
    row = KalshiSportsMarketDiscovery(get_json).discover_series("KXNBA3PT")[0]
    assert row.settlement_rules_present is False
    assert row.rules_primary is None


def test_missing_ticker_or_event_identity_fails_closed():
    for bad in ({"ticker": ""}, {"event_ticker": None}):
        def get_json(url, params):
            return {"markets": [market(**bad)], "cursor": ""}
        with pytest.raises(KalshiSportsDiscoveryError):
            KalshiSportsMarketDiscovery(get_json).discover_series("KXNBA3PT")


def test_market_evidence_reuses_shared_v17_orderbook_adapter(monkeypatch):
    discovery = KalshiSportsMarketDiscovery(lambda url, params: {})
    contract = KalshiSportsMarketDiscovery(lambda url, params: {"markets": [market()], "cursor": ""}).discover_series("KXNBA3PT")[0]
    sentinel = object()
    calls = []

    def snapshot_from_market(source_market, *, retrieved_at):
        calls.append((source_market, retrieved_at))
        return sentinel

    monkeypatch.setattr(discovery.market_adapter, "snapshot_from_market", snapshot_from_market)
    result = discovery.market_evidence(contract, retrieved_at="2026-12-22T20:00:00Z")
    assert result is sentinel
    assert calls == [(contract.source_market, "2026-12-22T20:00:00Z")]


def test_fee_policy_uses_exact_series_event_and_historical_change_feeds(monkeypatch):
    from kalshi_weather_v2 import kalshi_sports_discovery as module

    def get_json(url, params):
        if "/series/" in url:
            return {"series": {"ticker": "KXNBA3PT", "fee_type": "quadratic", "fee_multiplier": 1}}
        if "/events/" in url:
            return {"event": {"event_ticker": "KXNBA3PT-26DEC22DALGSW", "series_ticker": "KXNBA3PT"}}
        return {"markets": [market()], "cursor": ""}

    discovery = KalshiSportsMarketDiscovery(get_json)
    contract = discovery.discover_series("KXNBA3PT")[0]
    series_changes = ({"series_ticker": "KXNBA3PT", "scheduled_ts": "2026-01-01T00:00:00Z"},)
    event_changes = ({"event_ticker": contract.event_ticker, "scheduled_ts": "2026-01-01T00:00:00Z"},)
    monkeypatch.setattr(discovery.market_adapter, "get_series_fee_changes", lambda ticker, show_historical=True: series_changes)
    monkeypatch.setattr(discovery.market_adapter, "get_event_fee_changes", lambda ticker: event_changes)
    captured = {}

    def fake_resolve(**kwargs):
        captured.update(kwargs)
        return "resolved-fee-policy"

    monkeypatch.setattr(module, "resolve_fee_policy", fake_resolve)
    result = discovery.fee_policy(contract, resolved_at="2026-12-22T20:00:00Z")
    assert result == "resolved-fee-policy"
    assert captured["series"]["ticker"] == "KXNBA3PT"
    assert captured["event"]["event_ticker"] == contract.event_ticker
    assert captured["fee_changes"] == series_changes
    assert captured["event_fee_changes"] == event_changes
    assert captured["market"] == contract.source_market


def orderbook_evidence(
    *,
    yes_bid=0.40,
    no_bid=0.55,
    yes_size=12,
    no_size=7,
    status="active",
    retrieved_at="2026-12-22T20:00:00Z",
):
    return KalshiOrderbookEvidence(
        ticker="KXNBA3PT-26DEC22DALGSW-PODZ-3",
        retrieved_at=retrieved_at,
        market_status=status,
        yes_best_bid=yes_bid,
        no_best_bid=no_bid,
        yes_best_ask=None if no_bid is None else 1 - no_bid,
        no_best_ask=None if yes_bid is None else 1 - yes_bid,
        yes_bid_size=yes_size,
        no_bid_size=no_size,
        source_market=market(),
        source_orderbook={"yes_dollars": [], "no_dollars": []},
    )


def fee_policy():
    return FeePolicySnapshot(
        series_ticker="KXNBA3PT",
        event_ticker="KXNBA3PT-26DEC22DALGSW",
        fee_type="quadratic",
        fee_multiplier=Decimal("1"),
        taker_coefficient=Decimal("0.07"),
        maker_coefficient=None,
        policy_source="SERIES",
        resolved_at="2026-12-22T20:00:00Z",
        can_execute=False,
    )


def test_yes_quote_uses_complement_of_no_bid_and_opposite_size():
    quote = evaluate_executable_quote(
        orderbook_evidence(), side="YES",
        as_of="2026-12-22T20:00:10Z", max_age_seconds=30,
    )
    assert quote.status == "PASS"
    assert quote.best_bid == Decimal("0.4")
    assert quote.best_ask == Decimal("0.45")
    assert quote.bid_size == Decimal("12")
    assert quote.ask_size == Decimal("7")
    assert quote.spread == Decimal("0.05")
    assert quote.can_execute is False


def test_no_quote_uses_complement_of_yes_bid_and_opposite_size():
    quote = evaluate_executable_quote(
        orderbook_evidence(), side="NO",
        as_of="2026-12-22T20:00:10Z", max_age_seconds=30,
    )
    assert quote.status == "PASS"
    assert quote.best_bid == Decimal("0.55")
    assert quote.best_ask == Decimal("0.6")
    assert quote.bid_size == Decimal("7")
    assert quote.ask_size == Decimal("12")
    assert quote.spread == Decimal("0.05")


@pytest.mark.parametrize(
    ("retrieved_at", "as_of", "expected"),
    [
        ("2026-12-22T19:59:00Z", "2026-12-22T20:00:00Z", "KALSHI_ORDERBOOK_STALE"),
        ("2026-12-22T20:00:01Z", "2026-12-22T20:00:00Z", "KALSHI_ORDERBOOK_TIMESTAMP_IN_FUTURE"),
    ],
)
def test_stale_or_future_orderbook_fails_closed(retrieved_at, as_of, expected):
    quote = evaluate_executable_quote(
        orderbook_evidence(retrieved_at=retrieved_at),
        side="YES", as_of=as_of, max_age_seconds=30,
    )
    assert quote.status == "HOLD"
    assert quote.blocker == expected


def test_closed_market_fails_closed():
    quote = evaluate_executable_quote(
        orderbook_evidence(status="closed"),
        side="YES", as_of="2026-12-22T20:00:10Z",
    )
    assert quote.status == "HOLD"
    assert quote.blocker == "KALSHI_MARKET_NOT_OPEN"


def test_one_sided_book_fails_closed_for_spread_and_size():
    quote = evaluate_executable_quote(
        orderbook_evidence(no_bid=None, no_size=None),
        side="YES", as_of="2026-12-22T20:00:10Z",
    )
    assert quote.status == "HOLD"
    assert quote.blocker == "KALSHI_ORDERBOOK_TWO_SIDED_EVIDENCE_MISSING"


def test_zero_displayed_size_fails_closed():
    quote = evaluate_executable_quote(
        orderbook_evidence(no_size=0),
        side="YES", as_of="2026-12-22T20:00:10Z",
    )
    assert quote.status == "HOLD"
    assert quote.blocker == "KALSHI_ORDERBOOK_DISPLAYED_SIZE_NOT_POSITIVE"


def test_crossed_book_fails_closed():
    quote = evaluate_executable_quote(
        orderbook_evidence(yes_bid=0.50, no_bid=0.60),
        side="YES", as_of="2026-12-22T20:00:10Z",
    )
    assert quote.status == "HOLD"
    assert quote.blocker == "KALSHI_ORDERBOOK_CROSSED_OR_INVALID"


def test_invalid_side_and_timestamp_are_typed_holds():
    with pytest.raises(KalshiSportsDiscoveryError) as side_exc:
        evaluate_executable_quote(
            orderbook_evidence(), side="MAYBE",
            as_of="2026-12-22T20:00:10Z",
        )
    assert side_exc.value.code == "KALSHI_SIDE_INVALID"

    with pytest.raises(KalshiSportsDiscoveryError) as time_exc:
        evaluate_executable_quote(
            orderbook_evidence(), side="YES", as_of="not-a-time",
        )
    assert time_exc.value.code == "KALSHI_AS_OF_INVALID"


def test_fee_quote_uses_executable_ask_and_respects_displayed_size():
    quote = evaluate_executable_quote(
        orderbook_evidence(), side="YES",
        as_of="2026-12-22T20:00:10Z",
    )
    fee = quote_contract_fee(quote, fee_policy(), quantity=3)
    assert fee.price == Decimal("0.45")
    assert fee.quantity == Decimal("3")
    assert fee.liquidity_role == "TAKER"
    assert fee.can_execute is False
    assert fee.cash_rounding_included is False
    assert fee.friction_model_verified is False


def test_fee_quote_rejects_quantity_above_displayed_ask_size():
    quote = evaluate_executable_quote(
        orderbook_evidence(), side="YES",
        as_of="2026-12-22T20:00:10Z",
    )
    with pytest.raises(KalshiSportsDiscoveryError) as exc:
        quote_contract_fee(quote, fee_policy(), quantity=8)
    assert exc.value.code == "KALSHI_DISPLAYED_ASK_SIZE_INSUFFICIENT"


def test_fee_quote_rejects_held_quote():
    quote = evaluate_executable_quote(
        orderbook_evidence(status="closed"), side="YES",
        as_of="2026-12-22T20:00:10Z",
    )
    with pytest.raises(KalshiSportsDiscoveryError) as exc:
        quote_contract_fee(quote, fee_policy(), quantity=1)
    assert exc.value.code == "KALSHI_EXECUTABLE_QUOTE_UNRESOLVED"


def test_market_evidence_fetches_exact_ticker_orderbook_and_derives_quote():
    calls = []

    def get_json(url, params):
        calls.append(url)
        if url.endswith("/orderbook"):
            return {
                "orderbook_fp": {
                    "yes_dollars": [["0.40", "12"]],
                    "no_dollars": [["0.55", "7"]],
                }
            }
        raise AssertionError(f"Unexpected URL: {url}")

    discovery = KalshiSportsMarketDiscovery(get_json)
    contract = KalshiSportsMarketDiscovery(
        lambda url, params: {"markets": [market()], "cursor": ""}
    ).discover_series("KXNBA3PT")[0]
    evidence = discovery.market_evidence(
        contract, retrieved_at="2026-12-22T20:00:00Z"
    )
    quote = evaluate_executable_quote(
        evidence, side="YES", as_of="2026-12-22T20:00:10Z"
    )
    assert calls == [
        "https://external-api.kalshi.com/trade-api/v2/markets/KXNBA3PT-26DEC22DALGSW-PODZ-3/orderbook"
    ]
    assert quote.status == "PASS"
    assert quote.best_ask == Decimal("0.45")
    assert quote.ask_size == Decimal("7")


@pytest.mark.parametrize(
    ("status", "page_size", "max_pages", "expected_code"),
    [
        ("paused", 200, 20, "KALSHI_MARKET_STATUS_INVALID"),
        ("open", True, 20, "KALSHI_PAGE_SIZE_INVALID"),
        ("open", 1001, 20, "KALSHI_PAGE_SIZE_INVALID"),
        ("open", 200, True, "KALSHI_PAGE_BOUND_INVALID"),
        ("open", 200, 101, "KALSHI_PAGE_BOUND_INVALID"),
    ],
)
def test_discovery_rejects_invalid_status_and_pagination_bounds(
    status, page_size, max_pages, expected_code
):
    with pytest.raises(KalshiSportsDiscoveryError) as exc:
        KalshiSportsMarketDiscovery(lambda url, params: {}).discover_series(
            "KXNBA3PT", status=status, page_size=page_size, max_pages=max_pages
        )
    assert exc.value.code == expected_code


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        (None, "KALSHI_MARKET_LIST_PAYLOAD_INVALID"),
        ({}, "KALSHI_MARKET_LIST_PAYLOAD_INVALID"),
        ({"markets": "not-an-array"}, "KALSHI_MARKET_LIST_PAYLOAD_INVALID"),
        ({"markets": [None]}, "KALSHI_MARKET_ROW_INVALID"),
    ],
)
def test_discovery_rejects_malformed_market_list_payloads(payload, expected_code):
    with pytest.raises(KalshiSportsDiscoveryError) as exc:
        KalshiSportsMarketDiscovery(lambda url, params: payload).discover_series(
            "KXNBA3PT"
        )
    assert exc.value.code == expected_code


@pytest.mark.parametrize(
    ("method", "payload", "expected_code"),
    [
        ("get_series", {}, "KALSHI_SERIES_PAYLOAD_INVALID"),
        (
            "get_series",
            {"series": {"ticker": "KXNBAPTS"}},
            "KALSHI_SERIES_IDENTITY_MISMATCH",
        ),
        ("get_event", {}, "KALSHI_EVENT_PAYLOAD_INVALID"),
        (
            "get_event",
            {"event": {"event_ticker": "KXNBA3PT-WRONG"}},
            "KALSHI_EVENT_IDENTITY_MISMATCH",
        ),
    ],
)
def test_exact_series_and_event_lookups_fail_closed(method, payload, expected_code):
    discovery = KalshiSportsMarketDiscovery(lambda url, params: payload)
    with pytest.raises(KalshiSportsDiscoveryError) as exc:
        getattr(discovery, method)(
            "KXNBA3PT" if method == "get_series" else "KXNBA3PT-26DEC22DALGSW"
        )
    assert exc.value.code == expected_code


def _live_shape_market(**overrides):
    """Field shape returned by live GET /markets (observed 2026-12-23, KXNFLTD).

    Live market rows carry event_ticker but no series_ticker or
    underlying_count key; 664/664 sampled rows across four sports series.
    """
    row = {
        "ticker": "KXNFLTD-26DEC27SFKC-SFBCOOKS84-1",
        "event_ticker": "KXNFLTD-26DEC27SFKC",
        "title": "Brandin Cooks: 1+ touchdowns",
        "market_type": "binary",
        "status": "active",
        "floor_strike": 0.5,
        "yes_bid_dollars": "0.0600",
        "yes_ask_dollars": "0.0900",
        "rules_primary": "If Brandin Cooks scores at least 1+ touchdowns, then the market resolves to Yes.",
    }
    row.update(overrides)
    return row


def test_live_market_shape_without_series_ticker_is_discovered():
    rows = KalshiSportsMarketDiscovery(
        lambda _url, _params: {"markets": [_live_shape_market()], "cursor": ""}
    ).discover_series("KXNFLTD")
    assert rows[0].series_ticker == "KXNFLTD"
    assert rows[0].event_ticker == "KXNFLTD-26DEC27SFKC"
    assert rows[0].combo_market is False
    assert rows[0].can_execute is False


@pytest.mark.parametrize(
    "overrides",
    [
        # A longer series sharing the prefix must not pass as the requested one.
        {"event_ticker": "KXNFLTDPROT-26DEC27SFKC", "ticker": "KXNFLTDPROT-26DEC27SFKC-X-1"},
        # Market ticker must sit under its own event.
        {"ticker": "KXNFLTD-26DEC27CLEBAL-X-1"},
    ],
)
def test_live_market_shape_identity_mismatch_fails_closed(overrides):
    discovery = KalshiSportsMarketDiscovery(
        lambda _url, _params: {"markets": [_live_shape_market(**overrides)], "cursor": ""}
    )
    with pytest.raises(KalshiSportsDiscoveryError) as exc:
        discovery.discover_series("KXNFLTD")
    assert exc.value.code == "KALSHI_MARKET_SERIES_IDENTITY_MISMATCH"
