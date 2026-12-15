"""#487 / WOW-SI-20261130: offline scorer missing-input fail-closed boundary.

Default path retains median imputation for incumbent offline consumers.
``require_complete_features=True`` refuses null/missing active features without
inventing values. Genuine zero remains admissible. can_execute=false.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from wow.scoring.offline_calibrator_scorer import (
    OfflineCalibratedPropScorer,
    OfflinePropInputError,
)


def _write_artifact(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "can_execute": False,
                "terminal_authority": "V17_TERMINAL_REDUCER",
                "source_run_id": "synthetic-offline-missing-input",
                "markets": {
                    "player-rebounds": {
                        "status": "PASS",
                        "gate_passed": True,
                        "distribution": "ridge_hetero_normal",
                        "intercept": 8.0,
                        "active_features": ["minutes", "reb_chance"],
                        "impute_medians": {"minutes": 30.0, "reb_chance": 0.4},
                        "scaler_mean": {"minutes": 30.0, "reb_chance": 0.4},
                        "scaler_scale": {"minutes": 5.0, "reb_chance": 0.1},
                        "std_coefs": {"minutes": 1.0, "reb_chance": 0.5},
                        "var_floor": 0.25,
                        "var_b0": 0.5,
                        "var_b1": 0.1,
                    }
                },
            }
        )
    )


@pytest.fixture()
def scorer(tmp_path: Path) -> OfflineCalibratedPropScorer:
    art = tmp_path / "nba.json"
    _write_artifact(art)
    return OfflineCalibratedPropScorer({"nba": art})


def test_default_path_still_imputes_missing_active_feature(scorer: OfflineCalibratedPropScorer):
    result = scorer.score_prop(
        "nba",
        "player-rebounds",
        {"minutes": 32.0, "reb_chance": None},
        line=7.5,
    )
    assert result.can_execute is False
    assert result.terminal_authority == "V17_TERMINAL_REDUCER"
    assert 0.0 < result.p_over < 1.0


def test_require_complete_features_fails_closed_on_null(scorer: OfflineCalibratedPropScorer):
    with pytest.raises(OfflinePropInputError, match="OFFLINE_PROP_MISSING_INPUT:reb_chance"):
        scorer.score_prop(
            "nba",
            "player-rebounds",
            {"minutes": 32.0, "reb_chance": None},
            line=7.5,
            require_complete_features=True,
        )


def test_require_complete_features_fails_closed_on_absent_key(scorer: OfflineCalibratedPropScorer):
    with pytest.raises(OfflinePropInputError, match="OFFLINE_PROP_MISSING_INPUT:minutes"):
        scorer.score_prop(
            "nba",
            "player-rebounds",
            {"reb_chance": 0.41},
            line=7.5,
            require_complete_features=True,
        )


def test_genuine_zero_is_admissible_when_complete_features_required(
    scorer: OfflineCalibratedPropScorer,
):
    result = scorer.score_prop(
        "nba",
        "player-rebounds",
        {"minutes": 0.0, "reb_chance": 0.0},
        line=7.5,
        require_complete_features=True,
    )
    assert result.can_execute is False
    assert result.projected_mean > 0.0
