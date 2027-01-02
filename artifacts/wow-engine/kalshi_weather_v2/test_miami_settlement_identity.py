from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from kalshi_weather_v2.hourly_index import (
    WeatherIndexPoint,
    WeatherIndexStationReading,
)
from kalshi_weather_v2.station_registry import (
    MIAMI_INDEX_MEMBER_IDS,
    MIAMI_INDEX_STATIONS,
    STATION_SOURCE_FAMILY,
    MiamiIndexIdentityError,
    load_miami_station_registry,
    validate_miami_index_point,
)
from kalshi_weather_v2.contract_rule_acquisition import (
    ContractRuleAcquisitionError,
    FrozenContractRulePackage,
    SettlementSourceEvidence,
)
from kalshi_weather_v2.hourly_rule_semantics import parse_hourly_temperature_rule
from kalshi_weather_v2.rule_snapshot import freeze_market_rules


def _point(member_ids, *, status="normal", contributors=None):
    readings = tuple(
        WeatherIndexStationReading(
            station_id=member_id,
            code="ok",
            source="hf_asos",
            temp_f=Decimal("82.0"),
            raw={"station_id": member_id, "code": "ok", "source": "hf_asos"},
        )
        for member_id in member_ids
    )
    return WeatherIndexPoint(
        timestamp_ms=1796144400000,
        value_f=Decimal("82.00") if status in {"normal", "degraded"} else None,
        status=status,
        contributors=len(readings) if contributors is None else contributors,
        station_readings=readings,
    )


def test_miami_registry_is_exactly_the_five_kalshi_index_members():
    assert MIAMI_INDEX_MEMBER_IDS == (
        "KMIA1M",
        "KOPF1M",
        "KFLL1M",
        "KFXE1M",
        "KPMP1M",
    )
    assert {station.member_station_id for station in MIAMI_INDEX_STATIONS} == set(
        MIAMI_INDEX_MEMBER_IDS
    )
    assert {station.icao_station_id for station in MIAMI_INDEX_STATIONS} == {
        "KMIA",
        "KOPF",
        "KFLL",
        "KFXE",
        "KPMP",
    }
    assert all(station.timezone == "America/New_York" for station in MIAMI_INDEX_STATIONS)
    assert all(station.latitude is not None and station.longitude is not None for station in MIAMI_INDEX_STATIONS)
    assert all(station.elevation_ft is not None for station in MIAMI_INDEX_STATIONS)
    # Exact hardware model / installation dates were not present in authoritative
    # station metadata and must remain unknown rather than guessed.
    assert all(station.sensor_model is None for station in MIAMI_INDEX_STATIONS)


def test_miami_index_accepts_five_registered_members():
    point = _point(MIAMI_INDEX_MEMBER_IDS)
    identity = validate_miami_index_point(point)
    assert identity.settlement_authority == "KALSHI"
    assert identity.settlement_source_family == "KALSHI_WEATHER_INDEX"
    assert identity.product_id == "MIAWINDEX"
    assert identity.member_count == 5
    assert identity.weight_coverage == 1.0
    assert identity.can_execute is False


def test_miami_index_accepts_four_of_five_only_as_degraded_80_percent_coverage():
    members = MIAMI_INDEX_MEMBER_IDS[:4]
    identity = validate_miami_index_point(
        _point(members, status="degraded", contributors=4)
    )
    assert identity.member_count == 4
    assert identity.weight_coverage == 0.8
    assert identity.status == "degraded"


def test_miami_index_rejects_three_contributors():
    with pytest.raises(MiamiIndexIdentityError) as exc:
        validate_miami_index_point(
            _point(MIAMI_INDEX_MEMBER_IDS[:3], status="degraded", contributors=3)
        )
    assert exc.value.code == "MIAMI_INDEX_CONTRIBUTORS_BELOW_80_PERCENT"


def test_miami_index_rejects_unknown_member():
    members = (*MIAMI_INDEX_MEMBER_IDS[:4], "KXYZ1M")
    with pytest.raises(MiamiIndexIdentityError) as exc:
        validate_miami_index_point(_point(members, status="degraded", contributors=5))
    assert exc.value.code == "MIAMI_INDEX_MEMBER_UNREGISTERED"


def test_miami_index_rejects_duplicate_members():
    members = (*MIAMI_INDEX_MEMBER_IDS[:4], MIAMI_INDEX_MEMBER_IDS[0])
    with pytest.raises(MiamiIndexIdentityError) as exc:
        validate_miami_index_point(_point(members, status="normal", contributors=5))
    assert exc.value.code == "MIAMI_INDEX_MEMBER_DUPLICATE"


def test_miami_index_rejects_incomplete_or_inconsistent_point():
    with pytest.raises(MiamiIndexIdentityError) as incomplete:
        validate_miami_index_point(_point(MIAMI_INDEX_MEMBER_IDS, status="incomplete"))
    assert incomplete.value.code == "MIAMI_INDEX_POINT_NOT_SETTLEABLE"

    with pytest.raises(MiamiIndexIdentityError) as mismatch:
        validate_miami_index_point(
            _point(MIAMI_INDEX_MEMBER_IDS, status="normal", contributors=4)
        )
    assert mismatch.value.code == "MIAMI_INDEX_CONTRIBUTOR_COUNT_MISMATCH"


def test_miami_registry_does_not_treat_member_station_as_settlement_authority():
    for station in MIAMI_INDEX_STATIONS:
        assert station.role == "INDEX_MEMBER_ONLY"
        assert station.settlement_authority is False



class _RegistryQuery:
    def __init__(self, rows):
        self.rows = rows

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, *_args, **_kwargs):
        return self

    def execute(self):
        return SimpleNamespace(data=self.rows)


class _RegistryClient:
    def __init__(self, rows):
        self.rows = rows

    def table(self, _name):
        return _RegistryQuery(self.rows)


def _database_station_rows():
    return [
        {
            "station_profile_id": f"miami-index-member-{station.icao_station_id.lower()}-20261201",
            "station_id": station.icao_station_id,
            "source_family": STATION_SOURCE_FAMILY,
            "source_identifier": station.member_station_id,
            "station_name": station.station_name,
            "timezone_name": station.timezone,
            "metadata_effective_from": station.metadata_effective_from,
            "observed_at": "2026-12-01T00:00:00Z",
            "station_metadata": {
                "index_member_station_id": station.member_station_id,
                "latitude": station.latitude,
                "longitude": station.longitude,
                "elevation_ft": station.elevation_ft,
                "station_system": "ASOS",
                "observation_feed": "hf_asos",
                "fallback_feed": "metar",
                "sensor_model": None,
                "sensor_installation_effective_dates": None,
                "sensor_metadata_status": "PARTIAL_NOT_FULLY_VERIFIED",
                "metadata_source": station.metadata_source,
                "metadata_source_url": station.metadata_source_url,
                "weight": 0.2,
                "role": "INDEX_MEMBER_ONLY",
                "settlement_authority": False,
                "settlement_source_family": "KALSHI_WEATHER_INDEX",
                "product_id": "MIAWINDEX",
            },
            "can_execute": False,
        }
        for station in MIAMI_INDEX_STATIONS
    ]


def test_live_station_registry_requires_all_five_database_profiles():
    rows = _database_station_rows()
    registry = load_miami_station_registry(
        _RegistryClient(rows),
        as_of="2026-12-01T00:00:00Z",
    )
    assert set(registry) == set(MIAMI_INDEX_MEMBER_IDS)

    with pytest.raises(MiamiIndexIdentityError) as exc:
        load_miami_station_registry(
            _RegistryClient(rows[:-1]),
            as_of="2026-12-01T00:00:00Z",
        )
    assert exc.value.code == "MIAMI_STATION_REGISTRY_INCOMPLETE"


def _miami_package(
    *,
    occurrence_datetime="2026-12-01T17:05:00Z",
    contract_terms_url="https://assets.kalshi.com/contract_terms/MIAWINDEX.pdf",
):
    market = {
        "ticker": "KXTEMPMIAH-26DEC0112-T80.99",
        "event_ticker": "KXTEMPMIAH-26DEC0112",
        "title": "Will the temp in Miami be above 80.99° on Dec 1, 2026 at 12:00pm EST?",
        "subtitle": "81° or above",
        "rules_primary": (
            "If the temperature recorded at Miami, FL for Dec 1, 2026 12:00pm EST "
            "as reported by Synoptic Data, is above 80.99°, then the market resolves to Yes."
        ),
        "rules_secondary": (
            "The official final value is reported by Synoptic Data and calculated "
            "in accordance with the Kalshi Weather Index Methodology."
        ),
        "strike_type": "greater",
        "floor_strike": 80.99,
        "cap_strike": None,
        "close_time": "2026-12-01T18:00:00Z",
        "occurrence_datetime": occurrence_datetime,
    }
    frozen = freeze_market_rules(market, acquired_at="2026-12-01T16:00:00Z")
    return FrozenContractRulePackage(
        package_id="pkg-miami",
        acquired_at="2026-12-01T16:00:00Z",
        market_rules=frozen,
        event_ticker="KXTEMPMIAH-26DEC0112",
        series_ticker="KXTEMPMIAH",
        settlement_source=SettlementSourceEvidence(
            "Synoptic Data",
            "https://synopticdata.com/",
            "SERIES_SETTLEMENT_SOURCES",
        ),
        contract_url=None,
        contract_terms_url=contract_terms_url,
        series_last_updated_at=None,
        raw_event={
            "event_ticker": "KXTEMPMIAH-26DEC0112",
            "series_ticker": "KXTEMPMIAH",
            "title": market["title"],
            "occurrence_datetime": market["occurrence_datetime"],
        },
        raw_series={"ticker": "KXTEMPMIAH"},
        can_execute=False,
    )


def test_hourly_miami_contract_separates_index_authority_from_upstream_vendor():
    package = _miami_package()
    parsed = parse_hourly_temperature_rule(
        package,
        index_city="miami",
        expected_location="Miami",
    )
    contract = parsed.to_contract_snapshot(package)

    # Preserve the contract wording; do not silently relabel Synoptic as Kalshi.
    assert parsed.settlement_source == "Synoptic Data"
    assert contract.settlement_source == "Synoptic Data"
    assert contract.upstream_data_provider == "SYNOPTIC_DATA"

    # The canonical settlement product and its five member stations are distinct.
    assert contract.settlement_authority == "KALSHI"
    assert contract.settlement_source_family == "KALSHI_WEATHER_INDEX"
    assert contract.settlement_product_id == "MIAWINDEX"
    assert contract.settlement_member_station_ids == MIAMI_INDEX_MEMBER_IDS
    assert contract.settlement_location_code == "KALSHI_WEATHER_INDEX:MIAMI"
    assert contract.observation_window == "POINT_IN_TIME:2026-12-01T17:00:00Z"
    assert contract.settlement_observation_timestamp_convention == "LAST_OFFICIAL_MINUTE_END_AT_OR_BEFORE_HOUR"
    assert contract.settlement_publication_delay_minutes == 5
    assert contract.contract_terms_url.endswith("/MIAWINDEX.pdf")
    assert contract.settlement_source_url == "https://synopticdata.com/"


def test_miami_series_mismatch_fails_closed():
    package = _miami_package()
    mismatched = FrozenContractRulePackage(
        package_id=package.package_id,
        acquired_at=package.acquired_at,
        market_rules=package.market_rules,
        event_ticker=package.event_ticker,
        series_ticker="KXTEMPMIAD",
        settlement_source=package.settlement_source,
        contract_url=package.contract_url,
        contract_terms_url=package.contract_terms_url,
        series_last_updated_at=package.series_last_updated_at,
        raw_event=package.raw_event,
        raw_series={"ticker": "KXTEMPMIAD"},
        can_execute=False,
    )
    with pytest.raises(ContractRuleAcquisitionError) as exc:
        parse_hourly_temperature_rule(mismatched, index_city="miami", expected_location="Miami")
    assert "MIAMI_HOURLY_SERIES_IDENTITY_MISMATCH" in exc.value.blockers



def test_miami_index_accepts_four_contributors_when_published_status_is_normal():
    identity = validate_miami_index_point(
        _point(MIAMI_INDEX_MEMBER_IDS[:4], status="normal", contributors=4)
    )
    assert identity.member_count == 4
    assert identity.weight_coverage == 0.8
    assert identity.status == "normal"


def test_miami_index_rejects_unapproved_member_feed():
    readings = list(_point(MIAMI_INDEX_MEMBER_IDS).station_readings)
    readings[0] = WeatherIndexStationReading(
        station_id=readings[0].station_id,
        code="ok",
        source="unlicensed-provider",
        temp_f=Decimal("82.0"),
        raw={"station_id": readings[0].station_id, "code": "ok", "source": "unlicensed-provider"},
    )
    point = WeatherIndexPoint(
        timestamp_ms=1796144400000,
        value_f=Decimal("82.00"),
        status="normal",
        contributors=5,
        station_readings=tuple(readings),
    )
    with pytest.raises(MiamiIndexIdentityError) as exc:
        validate_miami_index_point(point)
    assert exc.value.code == "MIAMI_INDEX_MEMBER_READING_INVALID"



def test_live_station_registry_uses_latest_profile_effective_at_target_time():
    rows = _database_station_rows()
    future = dict(rows[0])
    future["station_profile_id"] = "miami-index-member-kmia-20270101"
    future["metadata_effective_from"] = "2027-01-01T00:00:00Z"
    future["observed_at"] = "2027-01-01T00:00:00Z"
    future["station_metadata"] = dict(rows[0]["station_metadata"])
    future["station_metadata"]["latitude"] = 26.0
    registry = load_miami_station_registry(
        _RegistryClient([*rows, future]),
        as_of="2026-12-01T00:00:00Z",
    )
    assert registry["KMIA1M"]["station_metadata"]["latitude"] == MIAMI_INDEX_STATIONS[0].latitude



def test_miami_occurrence_must_be_exactly_five_minutes_after_observation_minute_end():
    package = _miami_package(occurrence_datetime="2026-12-01T17:06:00Z")
    with pytest.raises(ContractRuleAcquisitionError) as exc:
        parse_hourly_temperature_rule(package, index_city="miami", expected_location="Miami")
    assert "MIAMI_INDEX_SETTLEMENT_PUBLICATION_LAG_MISMATCH" in exc.value.blockers



def test_live_station_registry_blocks_unreviewed_effective_metadata_revision():
    rows = _database_station_rows()
    revised = dict(rows[0])
    revised["station_profile_id"] = "miami-index-member-kmia-20261127"
    revised["metadata_effective_from"] = "2026-11-27T00:00:00Z"
    revised["observed_at"] = "2026-11-27T00:00:00Z"
    revised["station_metadata"] = dict(rows[0]["station_metadata"])
    revised["station_metadata"]["latitude"] = 26.0
    with pytest.raises(MiamiIndexIdentityError) as exc:
        load_miami_station_registry(
            _RegistryClient([*rows, revised]),
            as_of="2026-12-01T00:00:00Z",
        )
    assert exc.value.code == "MIAMI_STATION_REGISTRY_METADATA_INVALID"



def test_miami_contract_requires_the_exact_methodology_document():
    package = _miami_package(contract_terms_url="https://assets.kalshi.com/contract_terms/OTHER.pdf")
    with pytest.raises(ContractRuleAcquisitionError) as exc:
        parse_hourly_temperature_rule(package, index_city="miami", expected_location="Miami")
    assert "MIAMI_INDEX_METHODOLOGY_DOCUMENT_MISSING" in exc.value.blockers
