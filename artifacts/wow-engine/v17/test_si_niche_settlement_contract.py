"""WOW-SI-20261130: niche settlement identity forbids adjacent-stat substitution."""
from v17.si_niche_settlement_contract import (
    ADJACENT_STAT_SUBSTITUTION_FORBIDDEN,
    CAN_EXECUTE,
    reject_adjacent_stat_substitution,
    resolve_niche_settlement_contract,
)


def test_3pa_contract_forbids_3pm_substitution():
    contract = resolve_niche_settlement_contract("NBA", "THREE_POINT_ATTEMPTS")
    assert contract is not None
    assert contract.period == "FULL_GAME"
    assert contract.both_sides_required is True
    assert "THREE_POINTERS_MADE" in contract.forbidden_adjacent_stats
    assert CAN_EXECUTE is False
    assert (
        reject_adjacent_stat_substitution("NBA", "THREE_POINT_ATTEMPTS", "THREE_POINTERS_MADE")
        == ADJACENT_STAT_SUBSTITUTION_FORBIDDEN
    )


def test_q1_combined_kicker_forbids_full_game_substitute():
    contract = resolve_niche_settlement_contract("NFL", "Q1_COMBINED_KICKER_FGM")
    assert contract is not None
    assert contract.period == "FIRST_QUARTER"
    assert contract.threshold_semantics == "COMBINED_Q1_FGM_OVER_0_5"
    assert (
        reject_adjacent_stat_substitution(
            "NFL", "Q1_COMBINED_KICKER_FGM", "FULL_GAME_COMBINED_KICKER_FGM"
        )
        == ADJACENT_STAT_SUBSTITUTION_FORBIDDEN
    )


def test_exact_stat_identity_is_accepted():
    assert reject_adjacent_stat_substitution("NBA", "TURNOVERS", "TURNOVERS") is None
    assert resolve_niche_settlement_contract("NBA", "POINTS") is None
