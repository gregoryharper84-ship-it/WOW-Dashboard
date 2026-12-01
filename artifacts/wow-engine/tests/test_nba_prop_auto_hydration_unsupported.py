"""B03 first-fail: governed NBA prop auto-hydration is not registered.

Documents the zero-row NBA prop evidence root cause without inventing a hydrator
or synthetic Parquets. can_execute=false.
"""
from __future__ import annotations

import pytest

import prop_auto_hydration_router as router


def test_nba_player_prop_auto_hydration_is_unsupported_route():
    with pytest.raises(router.PropAutoHydrationError) as exc:
        router.auto_hydrate_prop_evidence(
            sport="NBA",
            player="Test Player",
            stat_type="POINTS",
            event_start_time="2026-12-01T00:00:00+00:00",
        )
    assert exc.value.code == "PROP_AUTO_HYDRATION_UNSUPPORTED_ROUTE"
    assert exc.value.detail.get("sport") == "NBA"


def test_nba_provider_is_unregistered():
    assert router.provider_for_sport("NBA", "POINTS") == router.UNREGISTERED_PROVIDER
