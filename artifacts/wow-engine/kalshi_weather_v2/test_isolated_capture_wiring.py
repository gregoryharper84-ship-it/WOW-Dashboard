from types import SimpleNamespace

from kalshi_weather_v2.isolated_capture_wiring import (
    DISPATCH_QUEUE_FLAG,
    OWNER_FLAG,
    STARTUP_FLAG,
    install_isolated_capture_if_owned,
)


def test_queue_owner_installs_one_authenticated_dispatcher_without_startup_loop():
    calls = []
    app = SimpleNamespace(state=SimpleNamespace())
    result = install_isolated_capture_if_owned(
        app,
        db_client_fn=lambda: object(),
        installer=lambda app, **kwargs: calls.append((app, kwargs)),
        env={
            OWNER_FLAG: "1",
            STARTUP_FLAG: "0",
            DISPATCH_QUEUE_FLAG: "1",
        },
    )
    assert len(calls) == 1
    assert result["trigger_installed"] is True
    assert result["dispatch_queue_enabled"] is True
    assert result["startup_enabled"] is False
    assert result["can_execute"] is False


def test_queue_and_legacy_startup_are_mutually_exclusive():
    calls = []
    app = SimpleNamespace(state=SimpleNamespace())
    result = install_isolated_capture_if_owned(
        app,
        db_client_fn=lambda: object(),
        installer=lambda app, **kwargs: calls.append((app, kwargs)),
        env={
            OWNER_FLAG: "1",
            STARTUP_FLAG: "1",
            DISPATCH_QUEUE_FLAG: "1",
        },
    )
    assert calls == []
    assert result["status"] == "MULTIPLE_SCHEDULERS_BLOCKED"
    assert result["dispatch_queue_enabled"] is False


def test_non_owner_cannot_install_queue_or_legacy_collector():
    calls = []
    app = SimpleNamespace(state=SimpleNamespace())
    result = install_isolated_capture_if_owned(
        app,
        db_client_fn=lambda: object(),
        installer=lambda app, **kwargs: calls.append((app, kwargs)),
        env={
            OWNER_FLAG: "0",
            STARTUP_FLAG: "0",
            DISPATCH_QUEUE_FLAG: "1",
        },
    )
    assert calls == []
    assert result["status"] == "ISOLATED_COLLECTOR_NOT_OWNER"
    assert result["dispatch_queue_enabled"] is False



def test_explicit_owner_attaches_existing_controller_only_once():
    calls = []
    app = SimpleNamespace(state=SimpleNamespace())

    def installer(app, **kwargs):
        calls.append((app, kwargs))
        app.state.kalshi_weather_empirical_scheduler_installed = True

    env = {
        OWNER_FLAG: "1",
        STARTUP_FLAG: "0",
        DISPATCH_QUEUE_FLAG: "1",
    }
    first = install_isolated_capture_if_owned(
        app,
        db_client_fn=lambda: object(),
        installer=installer,
        env=env,
    )
    second = install_isolated_capture_if_owned(
        app,
        db_client_fn=lambda: object(),
        installer=installer,
        env=env,
    )
    assert len(calls) == 1
    assert first["trigger_installed"] is True
    assert second["status"] == "EXISTING_COLLECTOR_ALREADY_ATTACHED"
    assert second["dispatch_queue_enabled"] is True
