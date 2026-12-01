from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import isclose, isfinite
from typing import Any, Mapping

from .hourly_index import WeatherIndexPoint


STATION_TABLE = "wow_kalshi_weather_stations"
STATION_SOURCE_FAMILY = "KALSHI_WEATHER_INDEX_MEMBER"
MIAMI_INDEX_MEMBER_IDS = (
    "KMIA1M",
    "KOPF1M",
    "KFLL1M",
    "KFXE1M",
    "KPMP1M",
)
NWS_TAF_SITES_URL = "https://www.weather.gov/media/aviation/NWS%20TAF%20Sites.pdf"
FAA_KPMP_SUPPLEMENT_URL = "https://aeronav.faa.gov/Upload_313-d/supplements/CS_SE_20251002.pdf"
FAA_KPMP_APPROACH_CHART_URL = "https://aeronav.faa.gov/d-tpp/2612/05972L15.PDF"


@dataclass(frozen=True)
class MiamiIndexStation:
    icao_station_id: str
    member_station_id: str
    station_name: str
    latitude: float
    longitude: float
    elevation_ft: float
    timezone: str
    metadata_source: str
    metadata_source_url: str
    metadata_effective_from: str
    sensor_model: str | None = None
    sensor_metadata_status: str = "PARTIAL_NOT_FULLY_VERIFIED"
    observation_feed: str = "hf_asos"
    fallback_feed: str = "metar"
    sensor_installation_effective_dates: str | None = None
    role: str = "INDEX_MEMBER_ONLY"
    settlement_authority: bool = False


@dataclass(frozen=True)
class MiamiIndexIdentity:
    settlement_authority: str
    settlement_source_family: str
    product_id: str
    city: str
    member_station_ids: tuple[str, ...]
    member_count: int
    weight_coverage: float
    status: str
    can_execute: bool = False


class MiamiIndexIdentityError(ValueError):
    def __init__(self, code: str, blockers: tuple[str, ...] = ()):
        self.code = code
        self.blockers = blockers or (code,)
        super().__init__(f"{code}: {', '.join(self.blockers)}")


MIAMI_INDEX_STATIONS = (
    MiamiIndexStation(
        icao_station_id="KMIA",
        member_station_id="KMIA1M",
        station_name="Miami International Airport",
        latitude=25.7954,
        longitude=-80.2901,
        elevation_ft=9.3,
        timezone="America/New_York",
        metadata_source="NWS_TAF_SITES_2025-06-09",
        metadata_source_url=NWS_TAF_SITES_URL,
        metadata_effective_from="2025-06-09T00:00:00Z",
    ),
    MiamiIndexStation(
        icao_station_id="KOPF",
        member_station_id="KOPF1M",
        station_name="Opa-Locka Executive Airport",
        latitude=25.9074,
        longitude=-80.2782,
        elevation_ft=8.0,
        timezone="America/New_York",
        metadata_source="NWS_TAF_SITES_2025-06-09",
        metadata_source_url=NWS_TAF_SITES_URL,
        metadata_effective_from="2025-06-09T00:00:00Z",
    ),
    MiamiIndexStation(
        icao_station_id="KFLL",
        member_station_id="KFLL1M",
        station_name="Fort Lauderdale-Hollywood International Airport",
        latitude=26.0717,
        longitude=-80.1497,
        elevation_ft=65.0,
        timezone="America/New_York",
        metadata_source="NWS_TAF_SITES_2025-06-09",
        metadata_source_url=NWS_TAF_SITES_URL,
        metadata_effective_from="2025-06-09T00:00:00Z",
    ),
    MiamiIndexStation(
        icao_station_id="KFXE",
        member_station_id="KFXE1M",
        station_name="Fort Lauderdale Executive Airport",
        latitude=26.1973,
        longitude=-80.1707,
        elevation_ft=13.4,
        timezone="America/New_York",
        metadata_source="NWS_TAF_SITES_2025-06-09",
        metadata_source_url=NWS_TAF_SITES_URL,
        metadata_effective_from="2025-06-09T00:00:00Z",
    ),
    MiamiIndexStation(
        icao_station_id="KPMP",
        member_station_id="KPMP1M",
        station_name="Pompano Beach Airpark",
        latitude=26.2473333333,
        longitude=-80.1111666667,
        elevation_ft=19.0,
        timezone="America/New_York",
        metadata_source="FAA_CHART_SUPPLEMENT_2025-10-02+FAA_DTPP_2026-11-26",
        metadata_source_url=FAA_KPMP_SUPPLEMENT_URL,
        metadata_effective_from="2025-10-02T00:00:00Z",
    ),
)


def _parse_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _metadata_matches_station(
    row: Mapping[str, Any],
    station: MiamiIndexStation,
    *,
    effective_from: datetime,
) -> bool:
    metadata = row.get("station_metadata")
    if not isinstance(metadata, Mapping):
        return False
    try:
        latitude = float(metadata.get("latitude"))
        longitude = float(metadata.get("longitude"))
        elevation_ft = float(metadata.get("elevation_ft"))
        weight = float(metadata.get("weight"))
    except (TypeError, ValueError):
        return False
    return (
        isfinite(latitude)
        and isfinite(longitude)
        and isfinite(elevation_ft)
        and isclose(latitude, station.latitude, abs_tol=0.0002)
        and isclose(longitude, station.longitude, abs_tol=0.0002)
        and isclose(elevation_ft, station.elevation_ft, abs_tol=0.2)
        and effective_from == _parse_utc(station.metadata_effective_from)
        and metadata.get("metadata_source") == station.metadata_source
        and metadata.get("metadata_source_url") == station.metadata_source_url
        and metadata.get("index_member_station_id") == station.member_station_id
        and metadata.get("role") == "INDEX_MEMBER_ONLY"
        and metadata.get("settlement_authority") is False
        and metadata.get("settlement_source_family") == "KALSHI_WEATHER_INDEX"
        and metadata.get("product_id") == "MIAWINDEX"
        and metadata.get("station_system") == "ASOS"
        and metadata.get("observation_feed") == "hf_asos"
        and metadata.get("fallback_feed") == "metar"
        and metadata.get("sensor_metadata_status") in {
            "PARTIAL_NOT_FULLY_VERIFIED",
            "VERIFIED",
        }
        and "sensor_model" in metadata
        and "sensor_installation_effective_dates" in metadata
        and metadata.get("metadata_source")
        and metadata.get("metadata_source_url")
        and isfinite(weight)
        and abs(weight - 0.2) <= 1e-9
    )


def load_miami_station_registry(
    client,
    *,
    as_of: str | datetime | None = None,
) -> Mapping[str, Mapping[str, Any]]:
    """Load the latest effective version of each of the five members as of a target time."""
    effective_as_of = _parse_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
    if effective_as_of is None:
        raise MiamiIndexIdentityError("MIAMI_STATION_REGISTRY_AS_OF_INVALID")

    try:
        response = (
            client.table(STATION_TABLE)
            .select(
                "station_profile_id,station_id,source_family,source_identifier,station_name,"
                "timezone_name,metadata_effective_from,observed_at,station_metadata,can_execute"
            )
            .eq("source_family", STATION_SOURCE_FAMILY)
            .execute()
        )
    except Exception as exc:
        raise MiamiIndexIdentityError("MIAMI_STATION_REGISTRY_READ_FAILED") from exc

    expected = {station.member_station_id: station for station in MIAMI_INDEX_STATIONS}
    selected: dict[str, tuple[datetime, datetime, Mapping[str, Any]]] = {}
    for source_row in (getattr(response, "data", None) or []):
        if not isinstance(source_row, Mapping):
            raise MiamiIndexIdentityError("MIAMI_STATION_REGISTRY_ROW_INVALID")
        row = dict(source_row)
        member_id = str(row.get("source_identifier") or "").strip()
        station = expected.get(member_id)
        if station is None:
            raise MiamiIndexIdentityError(
                "MIAMI_STATION_REGISTRY_UNKNOWN_MEMBER",
                (member_id or "MISSING_SOURCE_IDENTIFIER",),
            )
        effective_from = _parse_utc(row.get("metadata_effective_from"))
        observed_at = _parse_utc(row.get("observed_at"))
        if effective_from is None or observed_at is None:
            raise MiamiIndexIdentityError(
                "MIAMI_STATION_REGISTRY_METADATA_TIME_INVALID",
                (member_id,),
            )
        if effective_from > effective_as_of:
            continue
        previous = selected.get(member_id)
        candidate = (effective_from, observed_at, row)
        if previous is None or candidate[:2] > previous[:2]:
            selected[member_id] = candidate
        elif candidate[:2] == previous[:2]:
            raise MiamiIndexIdentityError(
                "MIAMI_STATION_REGISTRY_VERSION_AMBIGUOUS",
                (member_id,),
            )

    if set(selected) != set(expected):
        raise MiamiIndexIdentityError(
            "MIAMI_STATION_REGISTRY_INCOMPLETE",
            (
                f"EXPECTED:{','.join(sorted(expected))}",
                f"OBSERVED:{','.join(sorted(selected))}",
            ),
        )

    by_member: dict[str, Mapping[str, Any]] = {}
    for member_id, station in expected.items():
        row = selected[member_id][2]
        if (
            row.get("station_id") != station.icao_station_id
            or not str(row.get("station_name") or "").strip()
            or row.get("timezone_name") != station.timezone
            or row.get("source_family") != STATION_SOURCE_FAMILY
            or row.get("can_execute") is not False
            or not _metadata_matches_station(
                row,
                station,
                effective_from=selected[member_id][0],
            )
        ):
            raise MiamiIndexIdentityError(
                "MIAMI_STATION_REGISTRY_METADATA_INVALID",
                (member_id,),
            )
        by_member[member_id] = row
    return by_member


def validate_miami_index_point(
    point: WeatherIndexPoint,
    *,
    station_registry: Mapping[str, Mapping[str, Any]] | None = None,
) -> MiamiIndexIdentity:
    """Validate Kalshi's published index point against the exact five-member registry.

    The index value is accepted only as published by Kalshi. This function never
    reconstructs the index, applies offsets, substitutes another station, or
    treats member observations as independent settlement values.
    """
    registry = (
        {
            station.member_station_id: {
                "station_id": station.icao_station_id,
                "source_family": STATION_SOURCE_FAMILY,
                "can_execute": False,
            }
            for station in MIAMI_INDEX_STATIONS
        }
        if station_registry is None
        else station_registry
    )
    if set(registry) != set(MIAMI_INDEX_MEMBER_IDS):
        raise MiamiIndexIdentityError("MIAMI_STATION_REGISTRY_INCOMPLETE")

    if point.status not in {"normal", "degraded"} or point.value_f is None:
        raise MiamiIndexIdentityError("MIAMI_INDEX_POINT_NOT_SETTLEABLE")

    readings = tuple(point.station_readings or ())
    if not readings:
        raise MiamiIndexIdentityError("MIAMI_INDEX_MEMBER_DETAIL_MISSING")

    observed_ids = [str(reading.station_id or "").strip() for reading in readings]
    if len(observed_ids) != len(set(observed_ids)):
        raise MiamiIndexIdentityError("MIAMI_INDEX_MEMBER_DUPLICATE")

    unknown = sorted(set(observed_ids) - set(MIAMI_INDEX_MEMBER_IDS))
    if unknown:
        raise MiamiIndexIdentityError(
            "MIAMI_INDEX_MEMBER_UNREGISTERED",
            tuple(f"UNKNOWN_MEMBER:{member}" for member in unknown),
        )

    valid_readings = []
    for reading in readings:
        if str(reading.code or "").strip().lower() == "ok":
            if reading.temp_f is None or str(reading.source or "").strip().lower() not in {"hf_asos", "metar"}:
                raise MiamiIndexIdentityError(
                    "MIAMI_INDEX_MEMBER_READING_INVALID",
                    (str(reading.station_id),),
                )
            valid_readings.append(reading)

    if point.contributors is None:
        raise MiamiIndexIdentityError("MIAMI_INDEX_CONTRIBUTOR_COUNT_MISSING")
    if int(point.contributors) != len(valid_readings):
        raise MiamiIndexIdentityError("MIAMI_INDEX_CONTRIBUTOR_COUNT_MISMATCH")
    if len(valid_readings) < 4:
        raise MiamiIndexIdentityError("MIAMI_INDEX_CONTRIBUTORS_BELOW_80_PERCENT")
    if len(valid_readings) > 5:
        raise MiamiIndexIdentityError("MIAMI_INDEX_CONTRIBUTOR_COUNT_INVALID")

    return MiamiIndexIdentity(
        settlement_authority="KALSHI",
        settlement_source_family="KALSHI_WEATHER_INDEX",
        product_id="MIAWINDEX",
        city="miami",
        member_station_ids=tuple(sorted(str(reading.station_id) for reading in valid_readings)),
        member_count=len(valid_readings),
        weight_coverage=len(valid_readings) / 5.0,
        status=point.status,
        can_execute=False,
    )
