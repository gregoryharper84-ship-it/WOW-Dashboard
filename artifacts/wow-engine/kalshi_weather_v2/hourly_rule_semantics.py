from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from .contract_rule_acquisition import ContractRuleAcquisitionError, FrozenContractRulePackage
from .contract_resolver import resolve_weather_contract
from .models import ContractSnapshot
from .station_registry import MIAMI_INDEX_MEMBER_IDS


# Hourly Weather Index contracts are point-in-time index contracts, not daily
# extrema. The exact market rule date + local clock + timezone define the
# settlement observation instant. Kalshi's occurrence_datetime may represent a
# determination/availability timestamp a few minutes after that observation, so
# it is corroborating evidence only and must not silently replace the rule time.
_TZ_OFFSETS = {
    "EST": -5,
    "EDT": -4,
    "CST": -6,
    "CDT": -5,
    "MST": -7,
    "MDT": -6,
    "PST": -8,
    "PDT": -7,
}
_TZ_RE = re.compile(r"\b(EST|EDT|CST|CDT|MST|MDT|PST|PDT)\b", re.IGNORECASE)
_CLOCK_RE = re.compile(r"\b(?P<hour>1[0-2]|0?[1-9])(?::(?P<minute>[0-5]\d))?\s*(?P<ampm>am|pm)\b", re.IGNORECASE)
_DATE_RE = re.compile(
    r"\b(?P<month>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+"
    r"(?P<day>[0-3]?\d),?\s+(?P<year>20\d{2})\b",
    re.IGNORECASE,
)
_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_MAX_OCCURRENCE_LAG = timedelta(minutes=15)


@dataclass(frozen=True)
class ParsedHourlyTemperatureRule:
    lane: str
    metric: str
    location: str
    settlement_location_code: str
    index_city: str
    observation_time_utc: str
    observation_timestamp_ms: int
    timezone: str
    units: str
    settlement_source: str
    yes_condition: str
    no_condition: str
    threshold_lower: float | None
    threshold_upper: float | None
    lower_inclusive: bool
    upper_inclusive: bool
    rounding_convention: str
    trace_measurement_rules: str
    market_close_time: str
    rule_snapshot_id: str
    ticker: str
    can_execute: bool = False
    settlement_authority: str = "KALSHI"
    settlement_source_family: str = "KALSHI_WEATHER_INDEX"
    upstream_data_provider: str = ""
    settlement_product_id: str | None = None
    settlement_member_station_ids: tuple[str, ...] = ()
    settlement_observation_timestamp_convention: str | None = None
    settlement_publication_delay_minutes: int | None = None

    def to_contract_snapshot(self, package: FrozenContractRulePackage) -> ContractSnapshot:
        market = package.market_rules
        raw = {
            "market_title": market.title,
            "contract_title": market.subtitle or market.title,
            "ticker": self.ticker,
            "lane": self.lane,
            "yes_condition": self.yes_condition,
            "no_condition": self.no_condition,
            "location": self.location,
            "metric": self.metric,
            "units": self.units,
            "observation_window": f"POINT_IN_TIME:{self.observation_time_utc}",
            "timezone": self.timezone,
            "settlement_source": self.settlement_source,
            "settlement_authority": self.settlement_authority,
            "settlement_source_family": self.settlement_source_family,
            "upstream_data_provider": self.upstream_data_provider,
            "settlement_product_id": self.settlement_product_id,
            "settlement_member_station_ids": self.settlement_member_station_ids,
            "settlement_observation_timestamp_convention": self.settlement_observation_timestamp_convention,
            "settlement_publication_delay_minutes": self.settlement_publication_delay_minutes,
            "contract_terms_url": package.contract_terms_url,
            "settlement_source_url": package.settlement_source.url,
            "settlement_location_type": "SOURCE_LOCATION_CODE",
            "settlement_location_code": self.settlement_location_code,
            "settlement_station_id": None,
            "settlement_station_name": None,
            "rounding_convention": self.rounding_convention,
            "trace_measurement_rules": self.trace_measurement_rules,
            "market_close_time": self.market_close_time,
            "rule_snapshot_id": self.rule_snapshot_id,
            "threshold_lower": self.threshold_lower,
            "threshold_upper": self.threshold_upper,
            "lower_inclusive": self.lower_inclusive,
            "upper_inclusive": self.upper_inclusive,
        }
        return resolve_weather_contract(raw)


def parse_hourly_temperature_rule(
    package: FrozenContractRulePackage,
    *,
    index_city: str,
    expected_location: str | None = None,
) -> ParsedHourlyTemperatureRule:
    """Parse an hourly Kalshi Weather Index contract without inference.

    The exact market rule text remains controlling. Structured strike metadata
    defines the machine predicate only after the rule text, Series source, and
    point-in-time identity are mutually consistent.

    `index_city` is an explicit caller-supplied key that must be the exact city
    used by the Kalshi weather-index endpoint. It is never derived from a nearby
    station or city-name heuristic.
    """
    index_city = _clean_city(index_city)
    market = package.market_rules
    raw_market = market.raw_market
    raw_event = package.raw_event
    raw_series = package.raw_series
    if index_city == "miami":
        if "MIAWINDEX.PDF" not in str(package.contract_terms_url or "").upper():
            raise _ambiguous("MIAMI_INDEX_METHODOLOGY_DOCUMENT_MISSING")
        if "SYNOPTICDATA.COM" not in str(package.settlement_source.url or "").upper():
            raise _ambiguous("MIAMI_INDEX_UPSTREAM_SOURCE_URL_MISSING")
        series_identities = {
            str(package.series_ticker or "").strip().upper(),
            str(raw_series.get("ticker") or "").strip().upper(),
            str(raw_event.get("series_ticker") or "").strip().upper(),
        }
        market_ticker = str(market.ticker or "").strip().upper()
        event_ticker = str(package.event_ticker or "").strip().upper()
        if (
            series_identities != {"KXTEMPMIAH"}
            or not market_ticker.startswith("KXTEMPMIAH-")
            or not event_ticker.startswith("KXTEMPMIAH-")
        ):
            raise _ambiguous("MIAMI_HOURLY_SERIES_IDENTITY_MISMATCH")
    combined = market.combined_rule_text

    if not combined:
        raise _ambiguous("HOURLY_RULE_TEXT_MISSING")

    source = package.settlement_source.name.strip()
    if not source or source.casefold() not in combined.casefold():
        raise _ambiguous("HOURLY_SETTLEMENT_SOURCE_NOT_NAMED_IN_RULE")

    timezone_token = _resolve_timezone_token(combined, market.title, market.subtitle, raw_event)
    observation_utc = _resolve_rule_observation_time(
        combined,
        market.title,
        raw_event,
        timezone_token,
    )
    occurrence = _resolve_occurrence_time_optional(raw_market, raw_event)
    _cross_check_occurrence(observation_utc, occurrence)
    if (
        index_city == "miami"
        and occurrence is not None
        and occurrence - observation_utc != timedelta(minutes=5)
    ):
        raise _ambiguous("MIAMI_INDEX_SETTLEMENT_PUBLICATION_LAG_MISMATCH")

    location = _resolve_location(raw_market, raw_event, expected_location=expected_location)
    strike = _resolve_strike(raw_market, combined)

    close_time = _required_timestamp(market.close_time, "HOURLY_MARKET_CLOSE_TIME_MISSING")
    observation_iso = observation_utc.isoformat().replace("+00:00", "Z")
    observation_ms = int(observation_utc.timestamp() * 1000)

    offset = _TZ_OFFSETS[timezone_token]
    sign = "+" if offset >= 0 else "-"
    timezone_text = f"{timezone_token}(UTC{sign}{abs(offset):02d}:00)"

    # The engine applies no second rounding layer to the official published
    # Kalshi Weather Index. Any source/index construction happens upstream and
    # is preserved as evidence; absent explicit rule text we do not invent a
    # station-level rounding rule.
    rounding = "USE_OFFICIAL_KALSHI_WEATHER_INDEX_AS_PUBLISHED;NO_ENGINE_ROUNDING"
    trace = "POINT_INDEX_VALUE;PRESERVE_INCOMPLETE_MINUTES;NO_STATION_SUBSTITUTION"

    return ParsedHourlyTemperatureRule(
        lane="HOURLY_TEMPERATURE",
        metric="kalshi_weather_index_point_temperature",
        location=location,
        settlement_location_code=f"KALSHI_WEATHER_INDEX:{index_city}",
        index_city=index_city,
        observation_time_utc=observation_iso,
        observation_timestamp_ms=observation_ms,
        timezone=timezone_text,
        units="F",
        settlement_source=source,
        yes_condition=strike[0],
        no_condition=f"NOT ({strike[0]})",
        threshold_lower=strike[1],
        threshold_upper=strike[2],
        lower_inclusive=strike[3],
        upper_inclusive=strike[4],
        rounding_convention=rounding,
        trace_measurement_rules=trace,
        market_close_time=close_time,
        rule_snapshot_id=market.rule_snapshot_id,
        ticker=market.ticker,
        can_execute=False,
        settlement_authority="KALSHI",
        settlement_source_family="KALSHI_WEATHER_INDEX",
        upstream_data_provider="_".join(source.upper().split()),
        settlement_product_id="MIAWINDEX" if index_city == "miami" else None,
        settlement_member_station_ids=MIAMI_INDEX_MEMBER_IDS if index_city == "miami" else (),
        settlement_observation_timestamp_convention=(
            "LAST_OFFICIAL_MINUTE_END_AT_OR_BEFORE_HOUR" if index_city == "miami" else None
        ),
        settlement_publication_delay_minutes=5 if index_city == "miami" else None,
    )


def _resolve_rule_observation_time(
    rule_text: str,
    title: str,
    event: Mapping[str, Any],
    timezone_token: str,
) -> datetime:
    """Resolve the exact point-in-time from the controlling human rule text.

    Live hourly markets currently expose occurrence_datetime five minutes after
    the rule's observation clock. The rule itself is therefore authoritative for
    the observation instant; occurrence_datetime is checked separately below.
    """
    blobs = [rule_text, title, str(event.get("title") or "")]
    values: set[tuple[int, int, int, int, int]] = set()
    for blob in blobs:
        dates = []
        clocks = []
        for match in _DATE_RE.finditer(blob or ""):
            month = _MONTHS[match.group("month")[:3].casefold()]
            year = int(match.group("year"))
            day = int(match.group("day"))
            try:
                datetime(year, month, day)
            except ValueError as exc:
                raise _ambiguous("HOURLY_RULE_DATE_INVALID") from exc
            dates.append((year, month, day))
        for match in _CLOCK_RE.finditer(blob or ""):
            hour = int(match.group("hour")) % 12
            if match.group("ampm").lower() == "pm":
                hour += 12
            clocks.append((hour, int(match.group("minute") or 0)))
        for year, month, day in dates:
            for hour, minute in clocks:
                values.add((year, month, day, hour, minute))

    if not values:
        raise _ambiguous("HOURLY_RULE_OBSERVATION_TIME_MISSING")
    if len(values) != 1:
        raise _ambiguous("HOURLY_RULE_OBSERVATION_TIME_CONFLICT")

    year, month, day, hour, minute = next(iter(values))
    offset = timezone(timedelta(hours=_TZ_OFFSETS[timezone_token]))
    local = datetime(year, month, day, hour, minute, tzinfo=offset)
    return local.astimezone(timezone.utc)


def _resolve_occurrence_time_optional(
    market: Mapping[str, Any], event: Mapping[str, Any]
) -> datetime | None:
    values: list[datetime] = []
    for obj, field in ((market, "occurrence_datetime"), (event, "occurrence_datetime")):
        value = obj.get(field)
        if value not in (None, ""):
            values.append(_parse_timestamp(str(value), f"HOURLY_{field.upper()}_INVALID"))
    if not values:
        return None
    first = values[0]
    if any(value != first for value in values[1:]):
        raise _ambiguous("HOURLY_OCCURRENCE_TIME_CONFLICT")
    return first


def _cross_check_occurrence(observation: datetime, occurrence: datetime | None) -> None:
    if occurrence is None:
        return
    lag = occurrence - observation
    if lag < timedelta(0) or lag > _MAX_OCCURRENCE_LAG:
        raise _ambiguous("HOURLY_OCCURRENCE_RULE_TIME_MISMATCH")


def _resolve_timezone_token(rule_text: str, title: str, subtitle: str, event: Mapping[str, Any]) -> str:
    blobs = [rule_text, title, subtitle, str(event.get("title") or ""), str(event.get("sub_title") or "")]
    tokens = {match.group(1).upper() for blob in blobs for match in _TZ_RE.finditer(blob or "")}
    if not tokens:
        raise _ambiguous("HOURLY_TIMEZONE_TOKEN_MISSING")
    if len(tokens) != 1:
        raise _ambiguous("HOURLY_TIMEZONE_TOKEN_CONFLICT")
    return next(iter(tokens))


def _resolve_location(
    market: Mapping[str, Any], event: Mapping[str, Any], *, expected_location: str | None
) -> str:
    candidates = []
    for value in (
        event.get("title"),
        market.get("title"),
        market.get("subtitle"),
    ):
        text = str(value or "").strip()
        if text:
            candidates.append(text)

    if expected_location:
        expected = expected_location.strip()
        if not expected:
            raise _ambiguous("HOURLY_EXPECTED_LOCATION_EMPTY")
        if not any(expected.casefold() in text.casefold() for text in candidates):
            raise _ambiguous("HOURLY_EXPECTED_LOCATION_NOT_PRESENT")
        return expected

    canonical = (
        "New York City",
        "Chicago Metro Area",
        "Coastal Los Angeles",
        "Miami",
        "Dallas Fort-Worth",
        "Houston",
        "Greater Boston",
        "Kansas City",
        "Minneapolis-St. Paul",
        "Southeast Michigan",
        "Philadelphia & Delaware Valley",
        "Puget Sound",
        "San Francisco Bay Area",
    )
    matches = {name for name in canonical if any(name.casefold() in text.casefold() for text in candidates)}
    if len(matches) != 1:
        raise _ambiguous("HOURLY_LOCATION_UNRESOLVED")
    return next(iter(matches))


def _resolve_strike(market: Mapping[str, Any], rule_text: str) -> tuple[str, float | None, float | None, bool, bool]:
    strike_type = str(market.get("strike_type") or "").strip().lower()
    floor = _float_or_none(market.get("floor_strike"))
    cap = _float_or_none(market.get("cap_strike"))
    text = rule_text.casefold()

    if strike_type == "greater":
        if floor is None:
            raise _ambiguous("HOURLY_GREATER_FLOOR_MISSING")
        if not _rule_contains_number(rule_text, floor):
            raise _ambiguous("HOURLY_RULE_STRIKE_VALUE_MISMATCH")
        if not any(word in text for word in ("above", "greater than", "more than")):
            raise _ambiguous("HOURLY_RULE_STRIKE_OPERATOR_MISMATCH")
        return f"index > {floor:g}°F", floor, None, False, True

    if strike_type == "less":
        if cap is None:
            raise _ambiguous("HOURLY_LESS_CAP_MISSING")
        if not _rule_contains_number(rule_text, cap):
            raise _ambiguous("HOURLY_RULE_STRIKE_VALUE_MISMATCH")
        if not any(word in text for word in ("below", "less than")):
            raise _ambiguous("HOURLY_RULE_STRIKE_OPERATOR_MISMATCH")
        return f"index < {cap:g}°F", None, cap, True, False

    if strike_type == "between":
        if floor is None or cap is None or cap < floor:
            raise _ambiguous("HOURLY_BETWEEN_BOUNDS_INVALID")
        if not _rule_contains_number(rule_text, floor) or not _rule_contains_number(rule_text, cap):
            raise _ambiguous("HOURLY_RULE_STRIKE_VALUE_MISMATCH")
        if "between" not in text:
            raise _ambiguous("HOURLY_RULE_STRIKE_OPERATOR_MISMATCH")
        return f"{floor:g}°F <= index <= {cap:g}°F", floor, cap, True, True

    raise _ambiguous(f"HOURLY_STRIKE_TYPE_UNSUPPORTED:{strike_type or 'missing'}")


def _rule_contains_number(text: str, value: float) -> bool:
    target = f"{value:g}"
    return re.search(rf"(?<![\d.]){re.escape(target)}(?:0+)?(?![\d.])", text) is not None


def _clean_city(value: str) -> str:
    text = str(value or "").strip().lower()
    if not text or not re.fullmatch(r"[a-z0-9-]+", text):
        raise _ambiguous("HOURLY_INDEX_CITY_INVALID")
    return text


def _required_timestamp(value: str | None, blocker: str) -> str:
    if not value:
        raise _ambiguous(blocker)
    parsed = _parse_timestamp(value, blocker)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_timestamp(value: str, blocker: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise _ambiguous(blocker) from exc
    if parsed.tzinfo is None:
        raise _ambiguous(blocker)
    return parsed.astimezone(timezone.utc)


def _float_or_none(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _ambiguous(*blockers: str) -> ContractRuleAcquisitionError:
    return ContractRuleAcquisitionError("NO_PLAY_SETTLEMENT_AMBIGUITY", tuple(blockers))
