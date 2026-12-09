"""WOW-SI-20261130: strategy bindings reuse incumbents; never publish."""
from v17.prop_capability_manifest import CANDIDATE_ONLY
from v17.si_niche_market_manifest import NBA_MINUTES, BUILD_REQUIRED
from v17.si_strategy_binding import CAN_EXECUTE, strategy_bindings


def test_strategy_bindings_never_publish_or_execute():
    binding = strategy_bindings()
    assert binding["publication_allowed"] is False
    assert binding["can_execute"] is False
    assert CAN_EXECUTE is False
    assert binding["four_competing_bettor_models_prohibited"] is True
    assert set(binding["strategies"]) == {"Goblin", "DAFT", "Elite", "Jaylockz"}


def test_daft_reuses_incumbent_reb_ast_and_declares_minutes_niche():
    daft = strategy_bindings()["strategies"]["DAFT"]
    assert daft["incumbent_scalar_candidates_required"] is True
    assert daft["rebounds_lane_status"] == CANDIDATE_ONLY
    assert daft["assists_lane_status"] == CANDIDATE_ONLY
    assert daft["minutes_niche"] == NBA_MINUTES
    minutes = next(lane for lane in daft["lanes"] if lane["stat_type"] == NBA_MINUTES)
    assert minutes["si_niche_declared"] is True
    assert minutes["prop_lane_status"] == BUILD_REQUIRED
    assert minutes["prop_publication_allowed"] is False
    reb = next(lane for lane in daft["lanes"] if lane["stat_type"] == "REBOUNDS")
    assert reb["reuse_incumbent"] is True
    assert reb["si_niche_declared"] is False


def test_goblin_and_jaylockz_bind_exact_niches_only():
    strategies = strategy_bindings()["strategies"]
    goblin_stats = {lane["stat_type"] for lane in strategies["Goblin"]["lanes"]}
    assert goblin_stats == {"PASSES_ATTEMPTED"}
    jay = {lane["stat_type"] for lane in strategies["Jaylockz"]["lanes"]}
    assert jay == {"THREE_POINT_ATTEMPTS", "TURNOVERS", "Q1_COMBINED_KICKER_FGM"}
    for lane in strategies["Goblin"]["lanes"] + strategies["Jaylockz"]["lanes"]:
        assert lane["prop_publication_allowed"] is False
        assert lane["can_execute"] is False
