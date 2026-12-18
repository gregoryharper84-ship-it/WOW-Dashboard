from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .models import ContractSnapshot


SUPPORTED_LANES = {
    "DAILY_HIGH_TEMPERATURE",
    "DAILY_LOW_TEMPERATURE",
    "HOURLY_TEMPERATURE",
}


@dataclass(frozen=True)
class ContractResolutionError(ValueError):
    code: str
    blockers: tuple[str, ...]

    def __str__(self) -> str:
        return f"{self.code}: {', '.join(self.blockers)}"


def resolve_weather_contract(raw: Mapping[str, Any]) -> ContractSnapshot:
    """Normalize already-fetched Kalshi rule metadata into an exact weather contract.

    This function never guesses a settlement station, source-native location code,
    coordinate, source, threshold, timezone, or rounding rule. Those facts must
    come from the live/frozen contract-rule acquisition layer.
    """
    blockers: list[str] = []

    required_text = (
        "market_title", "contract_title", "ticker", "lane", "yes_condition",
        "no_condition", "location", "metric", "units", "observation_window",
        "timezone", "settlement_source", "rounding_convention",
        "trace_measurement_rules", "market_close_time", "rule_snapshot_id",
    )
    values: dict[str, Any] = {}
    for key in required_text:
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip():
            blockers.append(f"CONTRACT_FIELD_MISSING:{key}")
        else:
            values[key] = value.strip()

    lane = str(raw.get("lane") or "").strip().upper()
    if lane and lane not in SUPPORTED_LANES:
        blockers.append(f"WEATHER_LANE_UNSUPPORTED:{lane}")

    units = str(raw.get("units") or "").strip().upper().replace("°", "")
    # V2's first calibrated core is Fahrenheit-native. Celsius support should
    # be added with an explicit contract conversion/audit layer, not silently.
    if units and units not in {"F", "FAHRENHEIT"}:
        blockers.append(f"WEATHER_UNITS_UNSUPPORTED:{units}")

    lower = _optional_float(raw.get("threshold_lower"), "threshold_lower", blockers)
    upper = _optional_float(raw.get("threshold_upper"), "threshold_upper", blockers)
    if lower is None and upper is None:
        blockers.append("CONTRACT_THRESHOLD_MISSING")
    if lower is not None and upper is not None and upper < lower:
        blockers.append("CONTRACT_THRESHOLD_ORDER_INVALID")

    station_id = _clean_optional(raw.get("settlement_station_id"))
    station_name = _clean_optional(raw.get("settlement_station_name"))
    location_code = _clean_optional(raw.get("settlement_location_code"))
    if location_code:
        location_code = location_code.upper()
    latitude = _optional_float(raw.get("settlement_latitude"), "settlement_latitude", blockers)
    longitude = _optional_float(raw.get("settlement_longitude"), "settlement_longitude", blockers)
    explicit_type = _clean_optional(raw.get("settlement_location_type"))
    settlement_authority = _clean_optional(raw.get("settlement_authority"))
    settlement_source_family = _clean_optional(raw.get("settlement_source_family"))
    upstream_data_provider = _clean_optional(raw.get("upstream_data_provider"))
    settlement_product_id = _clean_optional(raw.get("settlement_product_id"))
    contract_terms_url = _clean_optional(raw.get("contract_terms_url"))
    settlement_source_url = _clean_optional(raw.get("settlement_source_url"))
    settlement_observation_timestamp_convention = _clean_optional(
        raw.get("settlement_observation_timestamp_convention")
    )
    raw_publication_delay = raw.get("settlement_publication_delay_minutes")
    if raw_publication_delay in (None, ""):
        settlement_publication_delay_minutes = None
    else:
        try:
            settlement_publication_delay_minutes = int(raw_publication_delay)
        except (TypeError, ValueError):
            settlement_publication_delay_minutes = None
            blockers.append("SETTLEMENT_PUBLICATION_DELAY_INVALID")
    raw_member_ids = raw.get("settlement_member_station_ids", ())
    if raw_member_ids in (None, ""):
        settlement_member_station_ids: tuple[str, ...] = ()
    elif isinstance(raw_member_ids, Sequence) and not isinstance(raw_member_ids, (str, bytes)):
        settlement_member_station_ids = tuple(
            str(item).strip() for item in raw_member_ids if str(item).strip()
        )
        if len(settlement_member_station_ids) != len(raw_member_ids):
            blockers.append("SETTLEMENT_MEMBER_STATION_IDS_INVALID_OR_DUPLICATE")
    else:
        settlement_member_station_ids = ()
        blockers.append("SETTLEMENT_MEMBER_STATION_IDS_INVALID")
    if bool(settlement_authority) != bool(settlement_source_family):
        blockers.append("SETTLEMENT_AUTHORITY_FAMILY_PAIR_REQUIRED")
    if settlement_source_family == "KALSHI_WEATHER_INDEX":
        if lane != "HOURLY_TEMPERATURE":
            blockers.append("KALSHI_WEATHER_INDEX_LANE_MISMATCH")
        if settlement_authority != "KALSHI":
            blockers.append("KALSHI_WEATHER_INDEX_AUTHORITY_MISMATCH")
        if explicit_type and explicit_type.upper() != "SOURCE_LOCATION_CODE":
            blockers.append("KALSHI_WEATHER_INDEX_LOCATION_TYPE_MISMATCH")
        if not upstream_data_provider:
            blockers.append("KALSHI_WEATHER_INDEX_UPSTREAM_PROVIDER_MISSING")
    elif settlement_member_station_ids:
        blockers.append("SETTLEMENT_MEMBER_STATIONS_NOT_ALLOWED_FOR_SOURCE_FAMILY")

    station_present = bool(station_id or station_name)
    source_code_present = bool(location_code)
    coordinate_present = latitude is not None or longitude is not None
    identity_count = int(station_present) + int(source_code_present) + int(coordinate_present)

    if identity_count > 1 and not explicit_type:
        blockers.append("SETTLEMENT_LOCATION_TYPE_REQUIRED_WHEN_MULTIPLE_IDENTITIES_PRESENT")
        location_type = ""
    elif explicit_type:
        location_type = explicit_type.upper()
    elif source_code_present:
        location_type = "SOURCE_LOCATION_CODE"
    elif station_present:
        location_type = "STATION"
    elif coordinate_present:
        location_type = "COORDINATE"
    else:
        blockers.append("SETTLEMENT_LOCATION_UNRESOLVED")
        location_type = ""

    if location_type == "STATION":
        if not station_id or not station_name:
            blockers.append("SETTLEMENT_STATION_UNRESOLVED")
    elif location_type == "SOURCE_LOCATION_CODE":
        if not location_code:
            blockers.append("SETTLEMENT_SOURCE_LOCATION_CODE_UNRESOLVED")
    elif location_type == "COORDINATE":
        if latitude is None or longitude is None:
            blockers.append("SETTLEMENT_COORDINATE_UNRESOLVED")
        else:
            if not (-90.0 <= latitude <= 90.0):
                blockers.append("SETTLEMENT_LATITUDE_INVALID")
            if not (-180.0 <= longitude <= 180.0):
                blockers.append("SETTLEMENT_LONGITUDE_INVALID")
    elif location_type:
        blockers.append(f"SETTLEMENT_LOCATION_TYPE_UNSUPPORTED:{location_type}")

    if location_code == "KALSHI_WEATHER_INDEX:MIAMI":
        if settlement_source_family != "KALSHI_WEATHER_INDEX":
            blockers.append("MIAMI_INDEX_SETTLEMENT_SOURCE_FAMILY_MISSING")
        if settlement_authority != "KALSHI":
            blockers.append("MIAMI_INDEX_SETTLEMENT_AUTHORITY_MISSING")
        if settlement_product_id != "MIAWINDEX":
            blockers.append("MIAMI_INDEX_PRODUCT_ID_MISSING")
        if upstream_data_provider != "SYNOPTIC_DATA":
            blockers.append("MIAMI_INDEX_UPSTREAM_PROVIDER_MISMATCH")
        if settlement_member_station_ids != (
            "KMIA1M", "KOPF1M", "KFLL1M", "KFXE1M", "KPMP1M"
        ):
            blockers.append("MIAMI_INDEX_MEMBER_STATION_SET_MISMATCH")
        if settlement_observation_timestamp_convention != "LAST_OFFICIAL_MINUTE_END_AT_OR_BEFORE_HOUR":
            blockers.append("MIAMI_INDEX_TIMESTAMP_CONVENTION_MISSING_OR_INVALID")
        if settlement_publication_delay_minutes != 5:
            blockers.append("MIAMI_INDEX_PUBLICATION_DELAY_MISMATCH")
        if not contract_terms_url or "MIAWINDEX.PDF" not in contract_terms_url.upper():
            blockers.append("MIAMI_INDEX_METHODOLOGY_DOCUMENT_MISSING")
        if not settlement_source_url or "SYNOPTICDATA.COM" not in settlement_source_url.upper():
            blockers.append("MIAMI_INDEX_UPSTREAM_SOURCE_URL_MISSING")

    if blockers:
        settlement_block = any(
            b.startswith("SETTLEMENT_") or b.startswith("CONTRACT_FIELD_MISSING:settlement")
            for b in blockers
        )
        code = "NO_PLAY_SETTLEMENT_AMBIGUITY" if settlement_block else "NO_PLAY_DATA_INSUFFICIENT"
        raise ContractResolutionError(code=code, blockers=tuple(dict.fromkeys(blockers)))

    return ContractSnapshot(
        market_title=values["market_title"],
        contract_title=values["contract_title"],
        ticker=values["ticker"],
        lane=lane,
        yes_condition=values["yes_condition"],
        no_condition=values["no_condition"],
        location=values["location"],
        metric=values["metric"],
        units="F",
        observation_window=values["observation_window"],
        timezone=values["timezone"],
        settlement_source=values["settlement_source"],
        settlement_station_id=station_id,
        settlement_station_name=station_name,
        rounding_convention=values["rounding_convention"],
        trace_measurement_rules=values["trace_measurement_rules"],
        market_close_time=values["market_close_time"],
        rule_snapshot_id=values["rule_snapshot_id"],
        threshold_lower=lower,
        threshold_upper=upper,
        lower_inclusive=bool(raw.get("lower_inclusive", True)),
        upper_inclusive=bool(raw.get("upper_inclusive", True)),
        settlement_location_type=location_type,
        settlement_location_code=location_code,
        settlement_latitude=latitude,
        settlement_longitude=longitude,
        settlement_authority=settlement_authority,
        settlement_source_family=settlement_source_family,
        upstream_data_provider=upstream_data_provider,
        settlement_product_id=settlement_product_id,
        settlement_member_station_ids=settlement_member_station_ids,
        settlement_observation_timestamp_convention=settlement_observation_timestamp_convention,
        settlement_publication_delay_minutes=settlement_publication_delay_minutes,
        contract_terms_url=contract_terms_url,
        settlement_source_url=settlement_source_url,
    )


def _clean_optional(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_float(value: Any, field: str, blockers: list[str]) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        blockers.append(f"CONTRACT_NUMERIC_FIELD_INVALID:{field}")
        return None
