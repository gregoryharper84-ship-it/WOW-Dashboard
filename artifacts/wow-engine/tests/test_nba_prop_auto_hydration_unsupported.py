"""Governed pin: unsupported NBA prop routes remain unregistered and fail closed.

The 7 fitted NBA P/R/A scalar/composite routes are registered in
``v17.nba_prop_auto_hydration``; THREE_POINTERS_MADE, FANTASY_SCORE, and all
other NBA routes must remain unregistered and fail closed. can_execute=false.
"""
from __future__ import annotations

import pytest

import prop_auto_hydration_router as router


@pytest.mark.parametrize("stat_type", ["THREE_POINTERS_MADE", "FANTASY_SCORE", "STEALS", "BLOCKS"])
def test_nba_player_prop_auto_hydration_is_unsupported_route(stat_type: str):
    with pytest.raises(router.PropAutoHydrationError) as exc:
        router.auto_hydrate_prop_evidence(
            sport="NBA",
            player="Test Player",
            stat_type=stat_type,
            event_start_time="2026-12-01T00:00:00+00:00",
        )
    assert exc.value.code == "PROP_AUTO_HYDRATION_UNSUPPORTED_ROUTE"
    assert exc.value.detail.get("sport") == "NBA"
    assert exc.value.detail.get("stat_type") == stat_type


@pytest.mark.parametrize("stat_type", ["THREE_POINTERS_MADE", "FANTASY_SCORE", "STEALS", None])
def test_nba_provider_is_unregistered(stat_type: str | None):
    assert router.provider_for_sport("NBA", stat_type) == router.UNREGISTERED_PROVIDER
