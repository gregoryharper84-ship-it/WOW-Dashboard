"""Does refitting on this season's games beat the frozen NHL and NCAAB models? (#1252)

The D1 trainers split chronologically 60/20/20 and fit only the oldest 60%, so
adding a season puts its games in the untouched test block: the coefficients
never learn from them. This experiment measures a different refit policy against
the frozen forward models on the same games.

Offline research only. It reads no database, registers no candidate, and changes
no production route, threshold, calibrator, or publication state.

PROTOCOL is fixed before any result is computed. Do not edit it to fit a result;
a changed question needs a new version.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from v17.binary_candidate_lifecycle import BinaryTrainingRow, _ece, _matrix

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False

PROTOCOL: dict[str, Any] = {
    "version": "CURRENT_SEASON_REFIT_CHALLENGER_V1",
    "change_class": "C",
    "incumbent": "Frozen forward-evidence registration, unchanged.",
    "challenger": (
        "Same features and logistic settings as the incumbent. Refit at the start of each ISO week "
        "(Monday 00:00 UTC) on every earlier game, this season included. Identity calibration."
    ),
    "ablation": "As the challenger, but fitted only on seasons completed before the evaluated season.",
    "settle_lag_hours": 6,
    "evaluation": "2025-26 from the incumbent's untouched test block, plus 2026-27 to date.",
    "comparison": "Paired on identical games. Positive outcome is a home win.",
    "bootstrap": {"draws": 5000, "seed": 20261215, "cluster": "UTC_DATE", "interval": 0.95},
    "supported_when_all": [
        "pooled paired Brier difference has a 95% interval entirely below zero",
        "current-season Brier difference is not above zero",
        "pooled log loss is not worse",
        "pooled ECE is not worse by more than 0.01",
    ],
    "governed_review_minimum_brier_improvement": 0.01,
    "can_execute": False,
    "probability_publishable": False,
}


def _start(row: BinaryTrainingRow) -> datetime:
    return datetime.fromisoformat(row.event_start_time)


def _week_start(moment: datetime) -> datetime:
    midnight = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight - timedelta(days=midnight.weekday())


def fit_artifact(rows: Sequence[BinaryTrainingRow], feature_names: Sequence[str]) -> dict[str, Any]:
    """Fit the incumbent's exact estimator on all supplied rows."""
    names = tuple(feature_names)
    x, y = _matrix(rows, names)
    scaler = StandardScaler().fit(x)
    model = LogisticRegression(C=1.0, solver="lbfgs", max_iter=500, random_state=0)
    model.fit(scaler.transform(x), y)
    return {
        "artifact_format": "STANDARDIZED_LOGISTIC_JSON_V1",
        "feature_names": list(names),
        "scaler_mean": scaler.mean_.tolist(),
        "scaler_scale": scaler.scale_.tolist(),
        "intercept": float(model.intercept_[0]),
        "coefficients": model.coef_[0].tolist(),
        "training_rows": len(rows),
        "last_training_event_start": rows[-1].event_start_time,
    }


def score(artifact: Mapping[str, Any], rows: Sequence[BinaryTrainingRow]) -> np.ndarray:
    x, _ = _matrix(rows, tuple(artifact["feature_names"]))
    z = (x - np.asarray(artifact["scaler_mean"])) / np.asarray(artifact["scaler_scale"])
    p = 1.0 / (1.0 + np.exp(-(z @ np.asarray(artifact["coefficients"]) + float(artifact["intercept"]))))
    return np.clip(p, 1e-6, 1.0 - 1e-6)


def walk_forward(
    rows: Sequence[BinaryTrainingRow], seasons: Sequence[int], evaluate: Sequence[bool],
    feature_names: Sequence[str], *, in_season: bool,
) -> np.ndarray:
    """Score each evaluated row with a model that saw only earlier, settled games."""
    if not len(rows) == len(seasons) == len(evaluate):
        raise ValueError("rows, seasons and evaluate must align")
    starts = [_start(row) for row in rows]
    if starts != sorted(starts):
        raise ValueError("rows must be chronological")
    lag = timedelta(hours=PROTOCOL["settle_lag_hours"])
    out = np.full(len(rows), np.nan)
    blocks: dict[tuple[int, datetime], list[int]] = {}
    for i, wanted in enumerate(evaluate):
        if wanted:
            blocks.setdefault((seasons[i], _week_start(starts[i])), []).append(i)
    completed: dict[int, dict[str, Any]] = {}
    for (season, week), members in blocks.items():
        if in_season:
            artifact = fit_artifact(
                [row for row, start in zip(rows, starts) if start <= week - lag], feature_names)
        else:
            if season not in completed:
                completed[season] = fit_artifact(
                    [row for row, owner in zip(rows, seasons) if owner < season], feature_names)
            artifact = completed[season]
        out[members] = score(artifact, [rows[i] for i in members])
    return out


def _summary(p: np.ndarray, y: np.ndarray) -> dict[str, float]:
    return {
        "brier": float(np.mean((p - y) ** 2)),
        "log_loss": float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))),
        "ece": _ece(p, y),
        "bias": float(np.mean(p - y)),
        "favorite_accuracy": float(np.mean((p >= 0.5) == (y == 1))),
    }


def paired(new: np.ndarray, old: np.ndarray, y: np.ndarray, dates: Sequence[str]) -> dict[str, Any]:
    """Paired comparison; negative Brier difference means ``new`` is better."""
    loss = (new - y) ** 2 - (old - y) ** 2
    _, cluster = np.unique(np.asarray(dates), return_inverse=True)
    sums, counts = np.bincount(cluster, weights=loss), np.bincount(cluster)
    boot = PROTOCOL["bootstrap"]
    rng = np.random.default_rng(boot["seed"])
    draws = rng.integers(0, len(sums), size=(boot["draws"], len(sums)))
    means = sums[draws].sum(axis=1) / counts[draws].sum(axis=1)
    tail = (1.0 - boot["interval"]) / 2.0
    low, high = np.quantile(means, [tail, 1.0 - tail])
    a, b = _summary(new, y), _summary(old, y)
    return {
        "n": int(len(y)), "days": int(len(sums)), "new": a, "old": b,
        "brier_difference": float(np.mean(loss)), "brier_difference_95": [float(low), float(high)],
        "log_loss_difference": a["log_loss"] - b["log_loss"], "ece_difference": a["ece"] - b["ece"],
        "favorite_flips": int(np.sum((new >= 0.5) != (old >= 0.5))),
        "flips_that_broke_a_correct_favorite": int(
            np.sum(((new >= 0.5) != (old >= 0.5)) & ((old >= 0.5) == (y == 1)))),
        "max_absolute_probability_change": float(np.max(np.abs(new - old))),
    }


def decide(pooled: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    """Apply the fixed rule. This is a research verdict, never a promotion."""
    checks = {
        "pooled_interval_below_zero": pooled["brier_difference_95"][1] < 0.0,
        "current_season_not_worse": current["brier_difference"] <= 0.0,
        "log_loss_not_worse": pooled["log_loss_difference"] <= 0.0,
        "ece_within_tolerance": pooled["ece_difference"] <= 0.01,
    }
    return {
        "verdict": "SUPPORTED" if all(checks.values()) else "NOT_SUPPORTED",
        "checks": checks,
        "meets_governed_review_minimum": (
            -pooled["brier_difference"] >= PROTOCOL["governed_review_minimum_brier_improvement"]),
        "automatic_promotion": False, "probability_publishable": False, "can_execute": False,
    }


def run(
    rows: Sequence[BinaryTrainingRow], seasons: Sequence[int], incumbent: Mapping[str, Any],
    *, evaluate_from: str, current_season: int,
) -> dict[str, Any]:
    """Run the protocol for one sport and return the report plus the newest challenger."""
    names = tuple(incumbent["feature_names"])
    floor = datetime.fromisoformat(evaluate_from)
    if datetime.fromisoformat(str(incumbent["last_training_event_start"])) >= floor:
        raise ValueError("evaluation would overlap the incumbent's fitted games")
    mask = np.asarray([_start(row) >= floor for row in rows])
    y = np.asarray([1.0 if row.positive_outcome else 0.0 for row in rows])
    dates = np.asarray([row.event_start_time[:10] for row in rows])
    now = np.asarray([season == current_season for season in seasons])
    p = {
        "incumbent": np.where(mask, score(incumbent, rows), np.nan),
        "challenger": walk_forward(rows, seasons, mask, names, in_season=True),
        "completed_seasons_only": walk_forward(rows, seasons, mask, names, in_season=False),
    }
    slices = {"pooled": mask, "replay_2025_26": mask & ~now, "current_2026_27": mask & now}

    def compare(a: str, b: str) -> dict[str, Any]:
        return {key: paired(p[a][m], p[b][m], y[m], dates[m]) for key, m in slices.items()}

    main = compare("challenger", "incumbent")
    return {
        "protocol": PROTOCOL,
        "challenger_vs_incumbent": main,
        "refit_on_completed_seasons_vs_incumbent": compare("completed_seasons_only", "incumbent"),
        "this_seasons_games_added_value": compare("challenger", "completed_seasons_only"),
        "decision": decide(main["pooled"], main["current_2026_27"]),
        "challenger_artifact": fit_artifact(rows, names),
        "can_execute": False, "probability_publishable": False,
    }


__all__ = ["CAN_EXECUTE", "PROBABILITY_PUBLISHABLE", "PROTOCOL", "decide", "fit_artifact",
           "paired", "run", "score", "walk_forward"]
