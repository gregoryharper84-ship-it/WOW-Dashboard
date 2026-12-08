from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from scripts.train_wnba_team_event_research import (
    ResearchInputError,
    _assign_time_folds,
    _binary_metrics,
    _paired_bootstrap_metric_differences,
    _team_id,
    _score_validity,
    _snapshot_manifest_path,
    is_regular_season_completed,
    parse_matchup,
)


def test_regular_season_filter_excludes_postseason_and_incomplete() -> None:
    regular = {"season_type": "2", "status_type_completed": "true"}
    postseason = {"season_type": "3", "status_type_completed": "true"}
    scheduled = {"season_type": "2", "status_type_completed": "false"}
    assert is_regular_season_completed(regular)
    assert not is_regular_season_completed(postseason)
    assert not is_regular_season_completed(scheduled)


def test_regular_season_filter_accepts_explicit_text_type() -> None:
    assert is_regular_season_completed({
        "season_type": "Regular Season",
        "status_type_completed": "true",
    })


def test_season_type_precedes_unrelated_event_type_id() -> None:
    assert is_regular_season_completed({
        "season_type": "2",
        "type_id": "3",
        "status_type_completed": "true",
    })


def test_event_type_id_does_not_substitute_for_season_type() -> None:
    with pytest.raises(ResearchInputError, match="SEASON_TYPE_MISSING"):
        is_regular_season_completed({
            "type_id": "2",
            "status_type_completed": "true",
        })


def test_regular_season_filter_fails_closed_when_type_missing() -> None:
    with pytest.raises(ResearchInputError, match="SEASON_TYPE_MISSING"):
        is_regular_season_completed({"status_type_completed": "true"})


def test_matchup_home_away_orientation_is_exact() -> None:
    assert parse_matchup("NYL", "NYL vs. CON") == ("NYL", "CON")
    assert parse_matchup("CON", "CON @ NYL") == ("NYL", "CON")


def test_matchup_identity_disagreement_is_rejected() -> None:
    with pytest.raises(ResearchInputError, match="TEAM_DISAGREEMENT"):
        parse_matchup("CON", "NYL vs. CON")


def test_frozen_source_manifest_path_resolves_from_engine_root() -> None:
    manifest_path = _snapshot_manifest_path()
    assert manifest_path.is_file()
    assert manifest_path.name == "snapshot_manifest.json"


def test_binary_metrics_normalizes_python_sequences() -> None:
    metrics = _binary_metrics([0.8, 0.2], [1, 0])
    assert metrics["brier"] == pytest.approx(0.04)
    assert metrics["log_loss"] > 0.0
    assert metrics["ece"] == pytest.approx(0.2)


def test_invalid_settlements_are_quarantined_not_scored() -> None:
    assert _score_validity({"home_score": "0", "away_score": "0"}) == (
        False, "SCORE_TIED_OR_NEGATIVE", (0, 0)
    )
    assert _score_validity({"home_score": "84", "away_score": "84"}) == (
        False, "SCORE_TIED_OR_NEGATIVE", (84, 84)
    )
    assert _score_validity({"home_score": "", "away_score": "82"}) == (
        False, "SCORE_MISSING_OR_INVALID", None
    )


def test_team_ids_are_normalized_without_name_fallback() -> None:
    assert _team_id("9") == "espn-9"
    assert _team_id("espn-9") == "espn-9"
    assert _team_id("9.0") == "espn-9"
    with pytest.raises(ResearchInputError, match="INVALID_ESPN_TEAM_ID"):
        _team_id("New York")


def test_calibration_folds_are_chronological_and_same_date_stays_together() -> None:
    class Row:
        def __init__(self, day: int):
            self.game_date = date(2025, 1, day)

    rows = [Row(day) for day in range(1, 31) for _ in range(2)]
    folds = _assign_time_folds(rows, 6)
    assert sorted(set(folds)) == list(range(6))
    for day in range(1, 31):
        day_folds = {fold for row, fold in zip(rows, folds) if row.game_date.day == day}
        assert len(day_folds) == 1


def test_paired_bootstrap_metric_differences_are_deterministic_and_paired() -> None:
    outcomes = [0, 1, 0, 1, 1, 0]
    raw = [0.6, 0.4, 0.6, 0.4, 0.4, 0.6]
    calibrated = [0.2, 0.8, 0.2, 0.8, 0.8, 0.2]
    baseline = [0.5] * len(outcomes)

    first = _paired_bootstrap_metric_differences(
        calibrated, raw, baseline, outcomes, replicates=500, seed=17
    )
    second = _paired_bootstrap_metric_differences(
        calibrated, raw, baseline, outcomes, replicates=500, seed=17
    )

    assert first == second
    assert first["method"] == "PAIRED_GAME_BOOTSTRAP_PERCENTILE_95"
    assert first["resampling_unit"] == "GAME"
    assert first["n_games"] == len(outcomes)
    assert first["replicates"] == 500
    assert first["seed"] == 17
    assert "Repeated-team clustering is not modeled" in first["dependence_caveat"]

    comparison = first["comparisons"]["calibrated_minus_raw"]
    assert comparison["brier_delta"] < 0
    assert comparison["log_loss_delta"] < 0
    assert comparison["accuracy_delta"] > 0
    assert comparison["brier_delta_ci95"][1] < 0
    assert comparison["log_loss_delta_ci95"][1] < 0
    assert comparison["accuracy_delta_ci95"][0] > 0


def test_paired_bootstrap_rejects_mismatched_or_invalid_inputs() -> None:
    with pytest.raises(ResearchInputError, match="BOOTSTRAP_VECTOR_LENGTH_MISMATCH"):
        _paired_bootstrap_metric_differences([0.5], [0.4, 0.6], [0.5, 0.5], [0, 1])
    with pytest.raises(ResearchInputError, match="BOOTSTRAP_PROBABILITY_INVALID"):
        _paired_bootstrap_metric_differences([1.1, 0.2], [0.4, 0.6], [0.5, 0.5], [0, 1])
    with pytest.raises(ResearchInputError, match="BOOTSTRAP_OUTCOME_INVALID"):
        _paired_bootstrap_metric_differences([0.5, 0.2], [0.4, 0.6], [0.5, 0.5], [0, 2])
    with pytest.raises(ResearchInputError, match="BOOTSTRAP_REPLICATES_INVALID"):
        _paired_bootstrap_metric_differences([0.5, 0.2], [0.4, 0.6], [0.5, 0.5], [0, 1], replicates=99)
