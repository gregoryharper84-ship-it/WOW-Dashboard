"""Fail-closed regressions for Codex exact-head P2 findings on #3156."""
from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from test_v17_chunk2_multisport_and_inventory import (
    _college_prop_rows,
    _college_team_rows,
    _nhl_prop_rows,
)
from test_v17_chunk2_nba_props_and_partial import _synthetic_partial_prop_dataset
from v17.chunk2_multisport.college_specialists import fit_college_prop_specialist, fit_college_team_specialist
from v17.chunk2_multisport.nhl_prop_6market_specialist import fit_nhl_6market_specialist, score_nhl_6market_prop
from v17.nba_chunk2.chronological_validator import ChronologicalValidationError, evaluate_holdout_predictions, parse_utc
from v17.nba_chunk2.nba_partial_game_specialist import (
    fit_partial_game_player_prop_specialist,
    score_partial_game_player_prop,
)


def test_partial_prop_score_rejects_cross_stat_evidence():
    pts_rows = _synthetic_partial_prop_dataset("1Q", "POINTS", n_games=40)
    art, _ = fit_partial_game_player_prop_specialist("1Q", "POINTS", pts_rows, n_sims=200)
    reb_obs = replace(pts_rows[0], stat_type="REBOUNDS", period_rate_per_min=0.2, line=1.5)
    with pytest.raises(ChronologicalValidationError) as exc:
        score_partial_game_player_prop(art, "1Q", reb_obs, n_sims=100)
    assert exc.value.code == "PARTIAL_STAT_MISMATCH"


def test_college_prop_fit_rejects_nonfinite_settlement():
    rows = _college_prop_rows("NCAAF", 40)
    bad = replace(rows[0], actual_value=float("inf"))
    with pytest.raises(ChronologicalValidationError) as exc:
        fit_college_prop_specialist("NCAAF", [bad, *rows[1:]], n_sims=200)
    assert exc.value.code == "NONFINITE_SETTLEMENT_VALUE"


def test_parse_utc_malformed_raises_typed_invalid_timestamp():
    with pytest.raises(ChronologicalValidationError) as exc:
        parse_utc("2026-99-01T00:00:00Z")
    assert exc.value.code == "INVALID_TIMESTAMP"


def test_college_team_artifact_digest_includes_fitted_parameters():
    rows = _college_team_rows("NCAAF", 60)
    art_a, _ = fit_college_team_specialist("NCAAF", rows)
    shifted = []
    for o in rows:
        feats = dict(o.features)
        feats["power_rating_diff"] = float(feats["power_rating_diff"]) + 3.0
        shifted.append(replace(o, features=feats))
    art_b, _ = fit_college_team_specialist("NCAAF", shifted)
    assert art_a.scaler_mean != art_b.scaler_mean
    assert art_a.artifact_sha256 != art_b.artifact_sha256


def test_holdout_push_still_contributes_distribution_diagnostics():
    draws = np.array([0.0, 1.0, 2.0], dtype=float)
    m = evaluate_holdout_predictions(
        "push_dist",
        [
            {
                "is_push": True,
                "calibrated_probability": 0.5,
                "calibrated_lower_bound": 0.4,
                "outcome": 0.0,
                "sim_draws": draws,
                "actual_value": 1.0,
            }
        ],
    )
    assert m.push_count == 1
    assert m.scored_non_push == 0
    assert m.metrics_valid is False
    assert m.mean_crps is not None and math.isfinite(m.mean_crps)


def test_nhl_score_rejects_nonfinite_line():
    rows = _nhl_prop_rows(40)
    art, _ = fit_nhl_6market_specialist(rows, n_sims=200)
    ev = rows[-1].evidence
    with pytest.raises(ChronologicalValidationError) as exc:
        score_nhl_6market_prop(art, ev, "SHOTS_ON_GOAL", float("nan"), "MORE", n_sims=50)
    assert exc.value.code == "INVALID_LINE"


def test_partial_prop_score_rejects_nonfinite_line_and_invalid_direction():
    rows = _synthetic_partial_prop_dataset("1Q", "POINTS", n_games=40)
    art, _ = fit_partial_game_player_prop_specialist("1Q", "POINTS", rows, n_sims=200)
    with pytest.raises(ChronologicalValidationError) as exc_line:
        score_partial_game_player_prop(art, "1Q", replace(rows[0], line=float("nan")), n_sims=50)
    assert exc_line.value.code == "INVALID_LINE"
    with pytest.raises(ChronologicalValidationError) as exc_dir:
        score_partial_game_player_prop(art, "1Q", replace(rows[0], direction="SIDEWAYS"), n_sims=50)
    assert exc_dir.value.code == "INVALID_DIRECTION"
