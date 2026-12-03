"""WOW-SI-20261130 SI-C: BUILD_REQUIRED / held niche lanes are never publishable."""
from v17.prop_capability_manifest import BUILD_REQUIRED, SUPPORTED_HOLD_ONLY
from v17.si_niche_market_manifest import (
    CAN_EXECUTE,
    NBA_FREE_THROW_ATTEMPTS,
    NBA_MINUTES,
    NBA_PERSONAL_FOULS,
    NBA_THREE_POINT_ATTEMPTS,
    NBA_TURNOVERS,
    NFL_Q1_COMBINED_KICKER_FGM,
    SOCCER_PASSES_ATTEMPTED,
    declared_si_niche_market_manifest,
    si_niche_market_capability,
)


def test_declared_research_lanes_are_non_publishable():
    expected = {
        ("NBA", NBA_THREE_POINT_ATTEMPTS): BUILD_REQUIRED,
        ("NBA", NBA_TURNOVERS): BUILD_REQUIRED,
        ("NBA", NBA_PERSONAL_FOULS): BUILD_REQUIRED,
        ("NBA", NBA_FREE_THROW_ATTEMPTS): SUPPORTED_HOLD_ONLY,
        ("NBA", NBA_MINUTES): BUILD_REQUIRED,
        ("SOCCER", SOCCER_PASSES_ATTEMPTED): BUILD_REQUIRED,
        ("NFL", NFL_Q1_COMBINED_KICKER_FGM): BUILD_REQUIRED,
    }
    for (sport, stat), status in expected.items():
        lane = si_niche_market_capability(sport, stat)
        assert lane is not None
        assert lane.lane_status == status
        assert lane.publication_allowed is False
        assert lane.can_execute is False
        assert lane.adjacent_stat_substitution_permitted is False
        assert lane.both_sides_required is True


def test_fta_remains_explicitly_held():
    lane = si_niche_market_capability("NBA", NBA_FREE_THROW_ATTEMPTS)
    assert lane is not None
    assert lane.lane_status == SUPPORTED_HOLD_ONLY
    assert lane.blocker == "B05_FTA_HOLD_FAILED_GATE"


def test_si_niche_and_prop_capability_share_blocker_identity():
    from v17.prop_capability_manifest import DECLARED_PROP_LANES

    for key, si_lane in (
        (("NBA", NBA_THREE_POINT_ATTEMPTS), si_niche_market_capability("NBA", NBA_THREE_POINT_ATTEMPTS)),
        (("NBA", NBA_TURNOVERS), si_niche_market_capability("NBA", NBA_TURNOVERS)),
        (("NBA", NBA_PERSONAL_FOULS), si_niche_market_capability("NBA", NBA_PERSONAL_FOULS)),
        (("NBA", NBA_FREE_THROW_ATTEMPTS), si_niche_market_capability("NBA", NBA_FREE_THROW_ATTEMPTS)),
        (("NBA", NBA_MINUTES), si_niche_market_capability("NBA", NBA_MINUTES)),
        (("SOCCER", SOCCER_PASSES_ATTEMPTED), si_niche_market_capability("SOCCER", SOCCER_PASSES_ATTEMPTED)),
        (("NFL", NFL_Q1_COMBINED_KICKER_FGM), si_niche_market_capability("NFL", NFL_Q1_COMBINED_KICKER_FGM)),
    ):
        prop = DECLARED_PROP_LANES[key]
        assert si_lane is not None
        assert prop.lane_status == si_lane.lane_status
        assert prop.blocker == si_lane.blocker
        assert prop.publication_allowed is False
        assert si_lane.publication_allowed is False


def test_3pa_is_not_threes_made_and_q1_combo_is_period_specific():
    threes = si_niche_market_capability("NBA", NBA_THREE_POINT_ATTEMPTS)
    assert threes is not None
    assert threes.stat_type == "THREE_POINT_ATTEMPTS"
    assert "THREE_POINTERS_MADE" not in threes.notes or "Distinct from" in threes.notes
    combo = si_niche_market_capability("NFL", NFL_Q1_COMBINED_KICKER_FGM)
    assert combo is not None
    assert combo.period == "FIRST_QUARTER"
    assert "full-game" in combo.notes.lower() or "Never substitute" in combo.notes


def test_manifest_summary_never_grants_publication_or_execution():
    manifest = declared_si_niche_market_manifest()
    assert manifest["publication_allowed_lane_count"] == 0
    assert manifest["can_execute"] is False
    assert CAN_EXECUTE is False
    assert manifest["four_competing_bettor_models_prohibited"] is True
    assert all(lane["publication_allowed"] is False for lane in manifest["lanes"])
    assert manifest["declared_lane_count"] == 7
