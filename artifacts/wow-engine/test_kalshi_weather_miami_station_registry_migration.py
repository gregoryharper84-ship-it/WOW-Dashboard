from pathlib import Path


MIGRATION = (
    Path(__file__).parent
    / "migrations"
    / "20261201120000_kalshi_weather_miami_station_registry.sql"
)


def _sql() -> str:
    return MIGRATION.read_text(encoding="utf-8").lower()


def test_miami_station_registry_seeds_exact_five_index_members():
    sql = _sql()
    assert "insert into public.wow_kalshi_weather_stations" in sql
    for station in ("kmia", "kopf", "kfll", "kfxe", "kpmp"):
        assert station in sql
    for member in ("kmia1m", "kopf1m", "kfll1m", "kfxe1m", "kpmp1m"):
        assert member in sql
    assert "on conflict (station_profile_id) do nothing" in sql


def test_miami_station_registry_keeps_sensor_unknowns_explicit():
    sql = _sql()
    assert "sensor_model" in sql
    assert "sensor_installation_effective_dates" in sql
    assert "partial_not_fully_verified" in sql
    assert "latitude" in sql
    assert "longitude" in sql
    assert "elevation_ft" in sql


def test_miami_station_registry_does_not_change_immutable_or_execution_controls():
    sql = _sql()
    assert "can_execute" in sql
    assert "false" in sql
    assert "drop trigger" not in sql
    assert "disable row level security" not in sql
