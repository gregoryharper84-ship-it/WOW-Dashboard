from urllib.parse import parse_qs, urlparse

import pytest

from kalshi_weather_v2.kalshi_sports_discovery import (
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
