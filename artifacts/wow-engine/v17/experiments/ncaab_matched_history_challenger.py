"""Does fitting NCAAB on the history the live lane actually uses beat the frozen model? (#1252)

``NCAABResultFormAdapter._games`` gives every live game the current and previous
season of history. The frozen model was fitted with every season since 2021-22,
so its cross-season game counters are on a different scale when it is served.

    python -m v17.experiments.ncaab_matched_history_challenger SOURCE_DIR REPORT.json

SOURCE_DIR holds ``team_box_{2022..2027}.csv`` (SportsDataverse, seasons named by
ending year). Offline research only: no network, database, registration, or
publication, and no change to any production route, threshold or calibrator.

PROTOCOL is fixed before any result is computed. Do not edit it to fit a result;
a changed question needs a new version.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys
from typing import Any

import numpy as np

from v17 import ncaab_sportsdataverse_candidate as ncaab
from v17.binary_candidate_lifecycle import (
    IDENTITY_CALIBRATION_METHOD, BinaryTrainingRow, train_binary_candidate,
)
from v17.experiments import current_season_refit_challenger as base
from v17.experiments import current_season_refit_replay as source_files

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
COUNTERS = ("home_games_prior_log", "away_games_prior_log")

PROTOCOL: dict[str, Any] = {
    "version": "NCAAB_MATCHED_HISTORY_CHALLENGER_V1",
    "change_class": "C",
    "incumbent": "Frozen forward-evidence registration, unchanged, scored on live two-season features.",
    "challenger": (
        "Same 18 features, estimator settings and fit cutoff as the incumbent. Every fitted game's features "
        "use only its own and the previous season, as the live lane does. 2021-22 games are history only, "
        "because their previous season is not in the data. Identity calibration."
    ),
    "descriptive_only": [
        "The challenger without the two games-played counters.",
        "The frozen model on live features with only the counters replaced by their training-history values.",
    ],
    "evaluation": (
        "Live two-season features for every arm: 2025-26 from the incumbent's untouched test block, "
        "plus 2026-27 to date."
    ),
    "comparison": "Paired on identical games. Positive outcome is a home win.",
    "bootstrap": base.PROTOCOL["bootstrap"],
    "supported_when_all": base.PROTOCOL["supported_when_all"],
    "governed_review_minimum_brier_improvement": base.PROTOCOL["governed_review_minimum_brier_improvement"],
    "prior_exposure": "Both evaluation seasons were already scored for other questions in #1252.",
    "can_execute": False,
    "probability_publishable": False,
}


def live_history_rows(games: Sequence[Mapping[str, Any]]) -> tuple[list[BinaryTrainingRow], list[int]]:
    """Build each game's features from its own and the previous season only."""
    owner = {f"NCAAB:{game['game_id']}": int(game["season"]) for game in games}
    seasons = sorted(set(owner.values()))
    out: list[tuple[BinaryTrainingRow, int]] = []
    for season in seasons:
        if season - 1 not in seasons:
            continue
        window = [game for game in games if game["season"] in (season - 1, season)]
        out += [(row, season) for row in ncaab.build_training_rows(window)[0] if owner[row.event_id] == season]
    out.sort(key=lambda item: (datetime.fromisoformat(item[0].event_start_time), item[0].event_id))
    return [row for row, _ in out], [season for _, season in out]


def run(
    live: Sequence[BinaryTrainingRow], seasons: Sequence[int], full: Mapping[str, BinaryTrainingRow],
    incumbent: Mapping[str, Any], *, evaluate_from: str, current_season: int,
) -> dict[str, Any]:
    """Apply the protocol. ``full`` holds the same games with the trainer's all-season features."""
    names = tuple(incumbent["feature_names"])
    cutoff = datetime.fromisoformat(str(incumbent["last_training_event_start"]))
    floor = datetime.fromisoformat(evaluate_from)
    if cutoff >= floor:
        raise ValueError("evaluation would overlap the fitted games")
    starts = [datetime.fromisoformat(row.event_start_time) for row in live]
    fitted = [row for row, start in zip(live, starts) if start <= cutoff]
    challenger = base.fit_artifact(fitted, names)
    no_counters = base.fit_artifact(fitted, tuple(name for name in names if name not in COUNTERS))

    picked = [i for i, start in enumerate(starts) if start >= floor]
    rows = [live[i] for i in picked]
    swapped = [replace(row, features={**row.features, **{k: full[row.event_id].features[k] for k in COUNTERS}})
               for row in rows]
    y = np.asarray([1.0 if row.positive_outcome else 0.0 for row in rows])
    dates = np.asarray([row.event_start_time[:10] for row in rows])
    now = np.asarray([seasons[i] == current_season for i in picked])
    p = {
        "incumbent": base.score(incumbent, rows),
        "challenger": base.score(challenger, rows),
        "no_counters": base.score(no_counters, rows),
        "incumbent_training_counters": base.score(incumbent, swapped),
        "incumbent_training_history": base.score(incumbent, [full[row.event_id] for row in rows]),
    }
    slices = {"pooled": np.ones(len(rows), dtype=bool), "replay_2025_26": ~now, "current_2026_27": now}

    def compare(a: str, b: str) -> dict[str, Any]:
        return {key: base.paired(p[a][m], p[b][m], y[m], dates[m]) for key, m in slices.items()}

    main = compare("challenger", "incumbent")
    return {
        "protocol": PROTOCOL,
        "challenger_vs_incumbent": main,
        "decision": base.decide(main["pooled"], main["current_2026_27"]),
        "descriptive": {
            "no_counters_vs_incumbent": compare("no_counters", "incumbent"),
            "no_counters_vs_challenger": compare("no_counters", "challenger"),
            "incumbent_with_training_counters_vs_incumbent": compare("incumbent_training_counters", "incumbent"),
            "counters_explain_history_gap": {
                "max_change_full_training_history": float(np.max(np.abs(
                    p["incumbent_training_history"] - p["incumbent"]))),
                "max_change_left_after_swapping_counters": float(np.max(np.abs(
                    p["incumbent_training_history"] - p["incumbent_training_counters"]))),
            },
        },
        "challenger_artifact": challenger,
        "no_counters_artifact": no_counters,
        "can_execute": False, "probability_publishable": False,
    }


def build_report(source: Path) -> dict[str, Any]:
    games = source_files._ncaab_games(source)
    current = source_files.CURRENT
    old = ncaab.build_training_rows([game for game in games if game["season"] < current])[0]
    model = train_binary_candidate(old, model_family=ncaab.MODEL_FAMILY, feature_names=ncaab.FEATURE_NAMES)
    artifact = dict(model.artifact_payload)
    version, registered = source_files.REGISTERED["NCAAB"]
    drift = float(np.max(np.abs(
        np.asarray([*artifact["coefficients"], artifact["intercept"]]) - np.asarray(registered))))
    if drift > source_files.PARAMETER_TOLERANCE or model.calibrator_payload["method"] != IDENTITY_CALIBRATION_METHOD:
        raise RuntimeError(f"NCAAB_INCUMBENT_NOT_REPRODUCED:{drift}")
    artifact["last_training_event_start"] = old[model.metrics.train_n - 1].event_start_time
    live, seasons = live_history_rows(games)
    full = {row.event_id: row for row in ncaab.build_training_rows(games)[0]}
    report = run(live, seasons, full, artifact, evaluate_from=model.test_start_event, current_season=current)
    report["incumbent"] = {
        "model_artifact_version": version, "artifact": artifact, "fitted_rows": model.metrics.train_n,
        "evaluate_from": model.test_start_event, "registered_parameter_max_difference": drift}
    report["sources"] = {
        path.name: sha256(path.read_bytes()).hexdigest()
        for path in (source / f"team_box_{year}.csv" for year in source_files.YEARS)}
    return report


if __name__ == "__main__":
    Path(sys.argv[2]).write_text(
        json.dumps(build_report(Path(sys.argv[1])), indent=1, sort_keys=True) + "\n", encoding="utf-8")
