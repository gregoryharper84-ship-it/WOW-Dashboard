import pytest

from kalshi_weather_v2 import empirical_runtime


def test_empirical_collector_defaults_to_miami_only(monkeypatch):
    monkeypatch.delenv("WOW_KALSHI_WEATHER_EMPIRICAL_TARGET_CITY", raising=False)
    targets = empirical_runtime._scheduled_shadow_targets()
    assert [target.index_city for target in targets] == ["miami"]


def test_empirical_collector_rejects_non_miami_target_override(monkeypatch):
    monkeypatch.setenv("WOW_KALSHI_WEATHER_EMPIRICAL_TARGET_CITY", "chicago")
    assert empirical_runtime._scheduled_shadow_targets() == ()



def test_empty_or_disabled_miami_target_fails_cycle_closed(monkeypatch):
    monkeypatch.setattr(empirical_runtime, "_automated_shadow_targets", lambda: ())
    with pytest.raises(RuntimeError, match="MIAMI_ONLY_TARGET_CONFIGURATION_INVALID"):
        empirical_runtime._run_bounded_shadow_cycle(db_client_fn=lambda: None)
