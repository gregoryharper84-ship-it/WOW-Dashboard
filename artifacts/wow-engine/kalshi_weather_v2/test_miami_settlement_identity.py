from __future__ import annotations

from decimal import Decimal

import pytest

from kalshi_weather_v2.hourly_index import (
    WeatherIndexPoint,
    WeatherIndexStationReading,
)
from kalshi_weather_v2.station_registry import (
    MIAMI_INDEX_MEMBER_IDS,
    MIAMI_INDEX_STATIONS,
    MiamiIndexIdentityError,
    validate_miami_index_point,
)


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
        "KFLL1M",
        "KFXE1M",
        "KMIA1M",
        "KOPF1M",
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
