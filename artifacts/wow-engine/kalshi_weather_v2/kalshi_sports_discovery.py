"""Read-only, exact-series Kalshi sports contract discovery for WOW V17.

This module discovers contracts only. It does not create sporting probabilities,
rank contracts, place orders, or change execution authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote

from .fee_policy import FeePolicySnapshot, TradeFeeQuote, quote_trade_fee, resolve_fee_policy
from .kalshi_market_data import (
    KalshiOrderbookEvidence,
    KalshiPublicMarketAdapter,
)

KALSHI_BASE_URL = "https://external-api.kalshi.com/trade-api/v2"
MAX_PAGE_SIZE = 1000


class KalshiSportsDiscoveryError(ValueError):
    """Typed fail-closed error for sports contract discovery."""

    def __init__(self, code: str, detail: str):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True)
class KalshiSportsContract:
    ticker: str
    series_ticker: str
    event_ticker: str
    title: str
    yes_sub_title: str | None
    no_sub_title: str | None
    status: str
    open_time: str | None
    close_time: str | None
    rules_primary: str | None
    rules_secondary: str | None
    market_type: str | None
    mve_collection_ticker: str | None
    underlying_count: int | None
    combo_market: bool
    settlement_rules_present: bool
    source_market: Mapping[str, Any]
    can_execute: bool = False


class KalshiSportsMarketDiscovery:
    """Series-scoped Kalshi market discovery and evidence adapter.

    The caller must supply explicit series tickers. Generic /markets scans are
    intentionally not exposed because broad inventory can be dominated by MVE
    combo markets and silently omit the target single-event market family.
    """

    def __init__(self, get_json: Callable[[str, Any], Mapping[str, Any]]):
        self.get_json = get_json
        self.market_adapter = KalshiPublicMarketAdapter(get_json)

    def get_series(self, series_ticker: str) -> Mapping[str, Any]:
        ticker = _clean_ticker(series_ticker)
        payload = self.get_json(f"{KALSHI_BASE_URL}/series/{quote(ticker, safe='')}", None)
        series = payload.get("series") if isinstance(payload, Mapping) else None
        if not isinstance(series, Mapping):
            raise KalshiSportsDiscoveryError("KALSHI_SERIES_PAYLOAD_INVALID", "series object missing")
        returned = _clean_ticker(series.get("ticker"))
        if returned != ticker:
            raise KalshiSportsDiscoveryError(
                "KALSHI_SERIES_IDENTITY_MISMATCH", f"expected={ticker} got={returned}"
            )
        return dict(series)

    def get_event(self, event_ticker: str) -> Mapping[str, Any]:
        ticker = _clean_ticker(event_ticker)
        payload = self.get_json(f"{KALSHI_BASE_URL}/events/{quote(ticker, safe='')}", None)
        event = payload.get("event") if isinstance(payload, Mapping) else None
        if not isinstance(event, Mapping):
            raise KalshiSportsDiscoveryError("KALSHI_EVENT_PAYLOAD_INVALID", "event object missing")
        returned = _clean_ticker(event.get("event_ticker"))
        if returned != ticker:
            raise KalshiSportsDiscoveryError(
                "KALSHI_EVENT_IDENTITY_MISMATCH", f"expected={ticker} got={returned}"
            )
        return dict(event)

    def discover_series(
        self,
        series_ticker: str,
        *,
        status: str = "open",
        page_size: int = 200,
        max_pages: int = 20,
    ) -> tuple[KalshiSportsContract, ...]:
        ticker = _clean_ticker(series_ticker)
        normalized_status = str(status or "").strip().lower()
        if normalized_status not in {"unopened", "open", "closed", "settled"}:
            raise KalshiSportsDiscoveryError("KALSHI_MARKET_STATUS_INVALID", normalized_status)
        if not isinstance(page_size, int) or isinstance(page_size, bool) or not 1 <= page_size <= MAX_PAGE_SIZE:
            raise KalshiSportsDiscoveryError("KALSHI_PAGE_SIZE_INVALID", str(page_size))
        if not isinstance(max_pages, int) or isinstance(max_pages, bool) or not 1 <= max_pages <= 100:
            raise KalshiSportsDiscoveryError("KALSHI_PAGE_BOUND_INVALID", str(max_pages))

        cursor: str | None = None
        seen_cursors: set[str] = set()
        seen_tickers: set[str] = set()
        records: list[KalshiSportsContract] = []

        for _ in range(max_pages):
            url = (
                f"{KALSHI_BASE_URL}/markets?series_ticker={quote(ticker, safe='')}"
                f"&status={quote(normalized_status, safe='')}&limit={page_size}"
            )
            if cursor:
                url += f"&cursor={quote(cursor, safe='')}"
            payload = self.get_json(url, None)
            if not isinstance(payload, Mapping):
                raise KalshiSportsDiscoveryError("KALSHI_MARKET_LIST_PAYLOAD_INVALID", "payload is not an object")
            markets = payload.get("markets")
            if not isinstance(markets, Sequence) or isinstance(markets, (str, bytes)):
                raise KalshiSportsDiscoveryError("KALSHI_MARKET_LIST_PAYLOAD_INVALID", "markets array missing")

            for raw in markets:
                if not isinstance(raw, Mapping):
                    raise KalshiSportsDiscoveryError("KALSHI_MARKET_ROW_INVALID", repr(raw))
                record = _normalize_market(raw, expected_series=ticker)
                if record.ticker in seen_tickers:
                    raise KalshiSportsDiscoveryError("KALSHI_MARKET_DUPLICATE_TICKER", record.ticker)
                seen_tickers.add(record.ticker)
                records.append(record)

            next_cursor = str(payload.get("cursor") or "").strip()
            if not next_cursor:
                return tuple(records)
            if next_cursor in seen_cursors:
                raise KalshiSportsDiscoveryError("KALSHI_MARKET_CURSOR_CYCLE", next_cursor)
            seen_cursors.add(next_cursor)
            cursor = next_cursor

        raise KalshiSportsDiscoveryError(
            "KALSHI_MARKET_PAGINATION_INCOMPLETE",
            f"series={ticker} exceeded max_pages={max_pages} with continuation cursor",
        )

    def market_evidence(
        self, market: KalshiSportsContract, *, retrieved_at: str
    ) -> KalshiOrderbookEvidence:
        """Return current orderbook evidence via the existing shared V17 adapter."""
        return self.market_adapter.snapshot_from_market(
            market.source_market, retrieved_at=retrieved_at
        )

    def fee_policy(
        self,
        market: KalshiSportsContract,
        *,
        resolved_at: str,
    ) -> FeePolicySnapshot:
        """Resolve the exact Series/Event fee policy; never infer a default."""
        series = self.get_series(market.series_ticker)
        event = self.get_event(market.event_ticker)
        series_changes = self.market_adapter.get_series_fee_changes(
            market.series_ticker, show_historical=True
        )
        event_changes = self.market_adapter.get_event_fee_changes(market.event_ticker)
        try:
            return resolve_fee_policy(
                series=series,
                event=event,
                market=market.source_market,
                fee_changes=series_changes,
                event_fee_changes=event_changes,
                resolved_at=resolved_at,
            )
        except ValueError as exc:
            if hasattr(exc, "code") and hasattr(exc, "blockers"):
                raise
            raise KalshiSportsDiscoveryError("KALSHI_FEE_POLICY_UNRESOLVED", str(exc)) from exc


def _normalize_market(raw: Mapping[str, Any], *, expected_series: str) -> KalshiSportsContract:
    ticker = _clean_ticker(raw.get("ticker"))
    event = _clean_ticker(raw.get("event_ticker"))
    if raw.get("series_ticker") in (None, ""):
        # Live /markets rows omit series_ticker, so identity is proven from the
        # ticker hierarchy (market under event under series) instead.
        in_series = event == expected_series or event.startswith(f"{expected_series}-")
        in_event = ticker == event or ticker.startswith(f"{event}-")
        series = expected_series if in_series and in_event else event
    else:
        series = _clean_ticker(raw.get("series_ticker"))
    if series != expected_series:
        raise KalshiSportsDiscoveryError(
            "KALSHI_MARKET_SERIES_IDENTITY_MISMATCH",
            f"ticker={ticker} expected={expected_series} got={series}",
        )
    title = _optional_text(raw.get("title"))
    if not title:
        raise KalshiSportsDiscoveryError("KALSHI_MARKET_TITLE_MISSING", ticker)
    underlying_raw = raw.get("underlying_count")
    underlying_count = None
    if underlying_raw not in (None, ""):
        try:
            underlying_count = int(underlying_raw)
        except (TypeError, ValueError) as exc:
            raise KalshiSportsDiscoveryError("KALSHI_UNDERLYING_COUNT_INVALID", ticker) from exc
        if underlying_count < 0:
            raise KalshiSportsDiscoveryError("KALSHI_UNDERLYING_COUNT_INVALID", ticker)
    mve = _optional_text(raw.get("mve_collection_ticker"))
    rules_primary = _optional_text(raw.get("rules_primary"))
    rules_secondary = _optional_text(raw.get("rules_secondary"))
    return KalshiSportsContract(
        ticker=ticker,
        series_ticker=series,
        event_ticker=event,
        title=title,
        yes_sub_title=_optional_text(raw.get("yes_sub_title")),
        no_sub_title=_optional_text(raw.get("no_sub_title")),
        status=str(raw.get("status") or "").strip().lower(),
        open_time=_optional_text(raw.get("open_time")),
        close_time=_optional_text(raw.get("close_time")),
        rules_primary=rules_primary,
        rules_secondary=rules_secondary,
        market_type=_optional_text(raw.get("market_type")),
        mve_collection_ticker=mve,
        underlying_count=underlying_count,
        combo_market=bool(mve) or (underlying_count is not None and underlying_count > 1),
        settlement_rules_present=bool(rules_primary),
        source_market=dict(raw),
        can_execute=False,
    )


def _clean_ticker(value: Any) -> str:
    ticker = str(value or "").strip().upper()
    if not ticker or any(ch.isspace() for ch in ticker):
        raise KalshiSportsDiscoveryError("KALSHI_TICKER_INVALID", str(value))
    return ticker


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


@dataclass(frozen=True)
class KalshiExecutableQuote:
    """Fresh, two-sided executable quote evidence for one binary contract side."""

    ticker: str
    side: str
    best_bid: Decimal | None
    best_ask: Decimal | None
    bid_size: Decimal | None
    ask_size: Decimal | None
    spread: Decimal | None
    quote_age_seconds: float | None
    status: str
    blocker: str | None
    can_execute: bool = False


def evaluate_executable_quote(
    evidence: KalshiOrderbookEvidence,
    *,
    side: str,
    as_of: str,
    max_age_seconds: int = 30,
) -> KalshiExecutableQuote:
    """Derive a side-specific ask from the opposite bid; stale/one-sided books hold.

    Kalshi's public orderbook exposes bids for YES and NO. The YES ask is
    1 - best NO bid, and the NO ask is 1 - best YES bid. The corresponding
    opposite-side bid size is the ask-side displayed size. No midpoint is
    computed or used.
    """
    normalized_side = str(side or "").strip().upper()
    if normalized_side not in {"YES", "NO"}:
        raise KalshiSportsDiscoveryError("KALSHI_SIDE_INVALID", str(side))
    if not isinstance(max_age_seconds, int) or isinstance(max_age_seconds, bool) or max_age_seconds < 0:
        raise KalshiSportsDiscoveryError("KALSHI_MAX_AGE_INVALID", str(max_age_seconds))

    observed_at = _parse_aware_timestamp(evidence.retrieved_at, "KALSHI_RETRIEVED_AT_INVALID")
    evaluation_at = _parse_aware_timestamp(as_of, "KALSHI_AS_OF_INVALID")
    age = (evaluation_at - observed_at).total_seconds()
    selected_bid = evidence.yes_best_bid if normalized_side == "YES" else evidence.no_best_bid
    selected_bid_size = evidence.yes_bid_size if normalized_side == "YES" else evidence.no_bid_size
    opposite_bid = evidence.no_best_bid if normalized_side == "YES" else evidence.yes_best_bid
    opposite_bid_size = evidence.no_bid_size if normalized_side == "YES" else evidence.yes_bid_size
    ask = None if opposite_bid is None else Decimal("1") - Decimal(str(opposite_bid))
    bid = None if selected_bid is None else Decimal(str(selected_bid))
    bid_size = None if selected_bid_size is None else Decimal(str(selected_bid_size))
    ask_size = None if opposite_bid_size is None else Decimal(str(opposite_bid_size))
    spread = None if bid is None or ask is None else ask - bid

    blocker = None
    if age < 0:
        blocker = "KALSHI_ORDERBOOK_TIMESTAMP_IN_FUTURE"
    elif age > max_age_seconds:
        blocker = "KALSHI_ORDERBOOK_STALE"
    elif not evidence.market_open:
        blocker = "KALSHI_MARKET_NOT_OPEN"
    elif bid is None or ask is None or bid_size is None or ask_size is None:
        blocker = "KALSHI_ORDERBOOK_TWO_SIDED_EVIDENCE_MISSING"
    elif bid_size <= 0 or ask_size <= 0:
        blocker = "KALSHI_ORDERBOOK_DISPLAYED_SIZE_NOT_POSITIVE"
    elif spread is None or spread < 0:
        blocker = "KALSHI_ORDERBOOK_CROSSED_OR_INVALID"
    elif ask <= 0 or ask >= 1 or bid < 0 or bid >= 1:
        blocker = "KALSHI_ORDERBOOK_PRICE_OUT_OF_RANGE"

    return KalshiExecutableQuote(
        ticker=evidence.ticker,
        side=normalized_side,
        best_bid=bid,
        best_ask=ask,
        bid_size=bid_size,
        ask_size=ask_size,
        spread=spread,
        quote_age_seconds=age,
        status="PASS" if blocker is None else "HOLD",
        blocker=blocker,
        can_execute=False,
    )


def quote_contract_fee(
    quote: KalshiExecutableQuote,
    policy: FeePolicySnapshot,
    *,
    quantity: Any,
    liquidity_role: str = "TAKER",
) -> TradeFeeQuote:
    """Quote the existing six-decimal Kalshi fee model for a fresh displayed ask.

    This is analytical fee evidence only. It does not include account-specific
    balance rounding or multi-fill behavior, so it never certifies final net EV.
    """
    if quote.status != "PASS" or quote.best_ask is None or quote.ask_size is None:
        raise KalshiSportsDiscoveryError(
            "KALSHI_EXECUTABLE_QUOTE_UNRESOLVED",
            quote.blocker or "quote is not executable",
        )
    try:
        requested_quantity = Decimal(str(quantity))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise KalshiSportsDiscoveryError("KALSHI_QUANTITY_INVALID", str(quantity)) from exc
    if not requested_quantity.is_finite() or requested_quantity <= 0:
        raise KalshiSportsDiscoveryError("KALSHI_QUANTITY_INVALID", str(quantity))
    if requested_quantity > quote.ask_size:
        raise KalshiSportsDiscoveryError(
            "KALSHI_DISPLAYED_ASK_SIZE_INSUFFICIENT",
            f"requested={requested_quantity} available={quote.ask_size}",
        )
    try:
        return quote_trade_fee(
            policy,
            price=quote.best_ask,
            quantity=requested_quantity,
            liquidity_role=liquidity_role,
        )
    except ValueError as exc:
        code = getattr(exc, "code", "KALSHI_FEE_QUOTE_INVALID")
        detail = getattr(exc, "blockers", (str(exc),))
        raise KalshiSportsDiscoveryError(code, ",".join(map(str, detail))) from exc


def _parse_aware_timestamp(value: Any, code: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise KalshiSportsDiscoveryError(code, str(value)) from exc
    if parsed.utcoffset() is None:
        raise KalshiSportsDiscoveryError(code, "timezone is required")
    return parsed.astimezone(timezone.utc)
