"""Regression coverage for the shared team-event bridge registry isolation."""

import pytest

_EXPECTED: dict[str, object] = {}


def test_1_registry_mutation_is_visible_during_the_test():
    import api_prod_market_acceptance as production_base
    from v17 import multisport_team_event_bridges as multisport
    from v17 import team_event_bridge_runtime as bridges
    from v17.team_event_bridge_runtime import register_team_event_bridge

    _EXPECTED["bridges"] = dict(bridges.TEAM_EVENT_BRIDGES)
    _EXPECTED["installed"] = bridges._INSTALLED
    _EXPECTED["score"] = bridges._base_runtime.score_team_event_request
    _EXPECTED["multisport_installed"] = multisport._INSTALLED
    _EXPECTED["openapi_schema"] = production_base.app.openapi_schema
    _EXPECTED["health_routes"] = [
        (index, route)
        for index, route in enumerate(production_base.app.router.routes)
        if getattr(route, "path", None) == "/health"
    ]
    assert _EXPECTED["health_routes"]

    # Mutate the same process-global state the installers write. The next test
    # must see the pre-test values again, including the /health route objects.
    bridges.TEAM_EVENT_BRIDGES.clear()
    bridges._INSTALLED = not _EXPECTED["installed"]
    bridges._base_runtime.score_team_event_request = lambda *args, **kwargs: {"fixture_probe": True}
    multisport._INSTALLED = not _EXPECTED["multisport_installed"]
    production_base.app.router.routes[:] = [
        route
        for route in production_base.app.router.routes
        if getattr(route, "path", None) != "/health"
    ]
    bridges._install_health_overlay()
    production_base.app.openapi_schema = {"fixture_probe": True}
    register_team_event_bridge(
        "FIXTURE_PROBE",
        adapter_name="FIXTURE_PROBE",
        controlling_specialist="FIXTURE_PROBE",
        scorer=lambda *args, **kwargs: {"can_execute": False},
    )

    assert "FIXTURE_PROBE" in bridges.TEAM_EVENT_BRIDGES
    assert bridges._INSTALLED is (not _EXPECTED["installed"])
    assert multisport._INSTALLED is (not _EXPECTED["multisport_installed"])
    assert any(
        getattr(route, "name", None) == "v17_bridge_health"
        for route in production_base.app.router.routes
    )


def test_2_next_test_sees_the_pre_install_registry():
    if not _EXPECTED:
        pytest.skip("ordered pair: run with test_1_registry_mutation_is_visible_during_the_test")

    import api_prod_market_acceptance as production_base
    from v17 import multisport_team_event_bridges as multisport
    from v17 import team_event_bridge_runtime as bridges

    assert bridges.TEAM_EVENT_BRIDGES == _EXPECTED["bridges"]
    assert bridges._INSTALLED is _EXPECTED["installed"]
    assert bridges._base_runtime.score_team_event_request is _EXPECTED["score"]
    assert multisport._INSTALLED is _EXPECTED["multisport_installed"]
    assert production_base.app.openapi_schema is _EXPECTED["openapi_schema"]
    assert [
        (index, route)
        for index, route in enumerate(production_base.app.router.routes)
        if getattr(route, "path", None) == "/health"
    ] == _EXPECTED["health_routes"]
