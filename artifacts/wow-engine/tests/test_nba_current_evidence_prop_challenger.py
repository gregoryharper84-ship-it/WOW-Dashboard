"""Research-only regressions for the current-evidence NBA prop challenger."""
from __future__ import annotations

from pathlib import Path

import pytest

from v17.nba_current_evidence_prop_challenger import (
    MODEL_FAMILY,
    CurrentEvidenceHold,
    history_from_box_score_log,
    project_mean,
    score_current_evidence_prop,
)
from v17.nba_discrete_prop_distribution import (
    probabilities_from_outcomes,
    require_conserved,
    require_integer_half_identity,
    require_monotone_more,
)
from v17.nba_player_identity_research import NBAPlayerIdentityError, resolve_player_identity

ENGINE = Path(__file__).resolve().parents[1]
RUNTIME_FILES = (
    ENGINE / "v17" / "nba_scalar_candidate_bridge.py",
    ENGINE / "v17" / "nba_scalar_fitted_candidate.py",
    ENGINE / "pick_request_runtime_core.py",
)


def _registry():
    return {
        "schema": "NBA_PLAYER_IDENTITY_REGISTRY_V1",
        "can_execute": False,
        "players": {
            "1631260": {
                "official_name": "AJ Green",
                "verified_aliases": ["A.J. Green", "AJ Green"],
            },
            "1642276": {
                "official_name": "Kel'el Ware",
                "verified_aliases": ["Kel'el Ware", "Kelel Ware"],
            },
            "1": {"official_name": "Shared Name", "verified_aliases": ["Shared Name"]},
            "2": {"official_name": "Shared Name", "verified_aliases": ["Shared Name"]},
        },
    }


def _log(totals, minutes=None, start="2026-12-01"):
    minutes = minutes or [30.0] * len(totals)
    rows = []
    for index, total in enumerate(totals):
        day = 1 + index
        rows.append({
            "date": f"2026-12-{day:02d}",
            "game_id": f"G{index}",
            "minutes": minutes[index],
            "components": {"PTS": total, "REB": 0, "AST": 0},
        })
    return rows


def _score(**overrides):
    payload = {
        "player_name": "A.J. Green",
        "player_id": "1631260",
        "stat_type": "POINTS",
        "line": 15.5,
        "side": "MORE",
        "event_date": "2026-12-31",
        "box_score_log": _log([10, 12, 14, 16, 18, 20, 11, 13, 15, 17]),
        "registry": _registry(),
    }
    payload.update(overrides)
    return score_current_evidence_prop(**payload)


def test_verified_aliases_resolve_to_one_official_id():
    green = resolve_player_identity(player_name="A.J. Green", registry=_registry())
    same = resolve_player_identity(player_name="AJ Green", player_id="nba:1631260", registry=_registry())
    ware = resolve_player_identity(player_name="Kelel Ware", registry=_registry())
    assert green["nba_person_id"] == same["nba_person_id"] == "1631260"
    assert ware["nba_person_id"] == "1642276"


def test_ambiguous_and_unknown_identities_are_rejected():
    with pytest.raises(NBAPlayerIdentityError) as ambiguous:
        resolve_player_identity(player_name="Shared Name", registry=_registry())
    assert ambiguous.value.code == "PROP_PLAYER_IDENTITY_AMBIGUOUS"
    with pytest.raises(NBAPlayerIdentityError) as unknown:
        resolve_player_identity(player_name="Nobody Here", registry=_registry())
    assert unknown.value.code == "PROP_PLAYER_IDENTITY_UNRESOLVED"
    with pytest.raises(NBAPlayerIdentityError) as conflict:
        resolve_player_identity(player_name="AJ Green", player_id="1642276", registry=_registry())
    assert conflict.value.code == "PROP_PLAYER_IDENTITY_CONFLICT"


def test_unknown_player_does_not_fall_back_to_a_cohort_mean():
    with pytest.raises(CurrentEvidenceHold) as held:
        _score(player_name="Jayson Tatum", player_id=None)
    assert held.value.code == "PROP_PLAYER_IDENTITY_UNRESOLVED"
    assert held.value.failure_class == "MODEL_INPUTS_INSUFFICIENT"


def test_score_changes_when_current_evidence_changes():
    baseline = _score(line=15.5)
    hotter = _score(line=22.5, box_score_log=_log([20, 22, 24, 26, 18, 30, 21, 23, 25, 27]))
    hotter_same_line = _score(line=15.5, box_score_log=_log([16, 18, 14, 20, 12, 22, 15, 19, 13, 17]))
    fewer_log = _log(
        [10, 12, 14, 16, 18, 20, 11, 13, 15, 17],
        minutes=[30, 30, 30, 30, 30, 30, 30, 12, 12, 12],
    )
    fewer = project_mean(history_from_box_score_log(fewer_log, "POINTS", event_date="2026-12-31"))
    assert baseline["model_family"] == MODEL_FAMILY
    assert hotter["predictive_mean"] > baseline["predictive_mean"]
    assert hotter_same_line["P(MORE)"] != baseline["P(MORE)"]
    assert fewer["projected_minutes"] < baseline["projected_minutes"]
    assert fewer["predictive_mean"] < baseline["predictive_mean"]
    assert baseline["cohort_fallback_used"] is False
    assert baseline["can_execute"] is False
    assert baseline["probability_publishable"] is False


def test_degenerate_side_probability_holds():
    with pytest.raises(CurrentEvidenceHold) as held:
        _score(line=40.5, box_score_log=_log([10, 12, 14, 16, 18, 20, 11, 13, 15, 17]))
    assert held.value.code == "DEGENERATE_PROBABILITY"
    assert held.value.failure_class == "MODEL_OUTPUT_INVALID"


def test_missing_history_and_non_prior_games_hold():
    with pytest.raises(CurrentEvidenceHold) as short:
        _score(box_score_log=_log([10, 12, 14]))
    assert short.value.code == "TEN_PRIOR_GAMES_REQUIRED"
    late = _log([10, 12, 14, 16, 18, 20, 11, 13, 15, 17])
    late[0]["date"] = "2026-12-31"
    with pytest.raises(CurrentEvidenceHold) as future:
        _score(box_score_log=late)
    assert future.value.code == "HISTORY_NOT_STRICTLY_PRIOR"


def test_integer_and_half_lines_share_one_more_event_and_conserve_probability():
    outcomes = [12, 15, 15, 16, 18, 20, 9, 15, 22, 14]
    whole = probabilities_from_outcomes(outcomes, 15)
    half = probabilities_from_outcomes(outcomes, 15.5)
    require_conserved(whole)
    require_conserved(half)
    require_integer_half_identity(outcomes, 15)
    require_monotone_more(outcomes, [14.5, 15, 15.5, 16, 16.5])
    assert whole["P(MORE)"] == half["P(MORE)"] == 0.4
    assert whole["P(PUSH)"] == 0.3
    assert half["P(PUSH)"] == 0.0
    assert whole["P(LESS)"] + whole["P(PUSH)"] == half["P(LESS)"]


def test_v2_conditional_temper_breaks_the_identity_that_the_discrete_distribution_keeps():
    # Same counterexample as #3430 review 8259039007: 800 MORE, 1600 PUSH, 1600 LESS.
    draws = [16] * 800 + [15] * 1600 + [10] * 1600
    coherent_whole = probabilities_from_outcomes(draws, 15)
    coherent_half = probabilities_from_outcomes(draws, 15.5)
    assert coherent_whole["P(MORE)"] == coherent_half["P(MORE)"] == 0.2

    def temper(probability, factor=0.89):
        import math
        return 1 / (1 + math.exp(-factor * math.log(probability / (1 - probability))))

    v2_whole = (1 - 0.4) * temper(800 / 2400)
    v2_half = temper(0.2)
    assert v2_whole == pytest.approx(0.210291960247)
    assert v2_half == pytest.approx(0.225516682897)
    assert v2_whole != v2_half


def test_scored_row_conserves_probability_and_keeps_both_sides():
    more = _score(side="MORE", line=15)
    less = _score(side="LESS", line=15)
    assert more["P(MORE)"] + more["P(LESS)"] + more["P(PUSH)"] == pytest.approx(1.0)
    assert more["raw_research_probability"] == more["P(MORE)"]
    assert less["raw_research_probability"] == less["P(LESS)"]
    half = _score(line=15.5)
    assert half["P(MORE)"] == more["P(MORE)"]
    assert half["P(PUSH)"] == 0.0


def test_research_modules_are_not_imported_by_production_scoring():
    forbidden = (
        "nba_current_evidence_prop_challenger",
        "nba_player_identity_research",
        "nba_discrete_prop_distribution",
    )
    for path in RUNTIME_FILES:
        text = path.read_text()
        for name in forbidden:
            assert name not in text
    bridge = (ENGINE / "v17" / "nba_scalar_candidate_bridge.py").read_text()
    assert "NBA_SCALAR_SCORING_HELD_FROZEN_PLAYER_MEANS" in bridge
    assert "SCORING_HELD_FAMILIES" in bridge
