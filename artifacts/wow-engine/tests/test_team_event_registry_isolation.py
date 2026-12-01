"""Regression coverage for the shared team-event bridge registry isolation."""

import pytest

_EXPECTED: dict[str, object] = {}


def test_1_registry_mutation_is_visible_during_the_test():
    from v17 import team_event_bridge_runtime as bridges
    from v17.team_event_bridge_runtime import register_team_event_bridge

    _EXPECTED["bridges"] = dict(bridges.TEAM_EVENT_BRIDGES)
    _EXPECTED["installed"] = bridges._INSTALLED
    _EXPECTED["score"] = bridges._base_runtime.score_team_event_request

    # Mutate the same process-global state the installer writes, without
    # invoking the /health route overlay (which this fixture deliberately
    # leaves alone). The next test must see the pre-test values again.
    bridges.TEAM_EVENT_BRIDGES.clear()
    bridges._INSTALLED = not _EXPECTED["installed"]
    bridges._base_runtime.score_team_event_request = lambda *args, **kwargs: {"fixture_probe": True}
    register_team_event_bridge(
        "FIXTURE_PROBE",
        adapter_name="FIXTURE_PROBE",
        controlling_specialist="FIXTURE_PROBE",
        scorer=lambda *args, **kwargs: {"can_execute": False},
    )

    assert "FIXTURE_PROBE" in bridges.TEAM_EVENT_BRIDGES
    assert bridges._INSTALLED is (not _EXPECTED["installed"])


def test_2_next_test_sees_the_pre_install_registry():
    if not _EXPECTED:
        pytest.skip("ordered pair: run with test_1_registry_mutation_is_visible_during_the_test")

    from v17 import team_event_bridge_runtime as bridges

    assert bridges.TEAM_EVENT_BRIDGES == _EXPECTED["bridges"]
    assert bridges._INSTALLED is _EXPECTED["installed"]
    assert bridges._base_runtime.score_team_event_request is _EXPECTED["score"]
