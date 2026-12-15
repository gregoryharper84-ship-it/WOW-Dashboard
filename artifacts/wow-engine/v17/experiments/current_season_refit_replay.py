"""Reproduce the #1252 current-season refit replay from downloaded source files.

    python -m v17.experiments.current_season_refit_replay SOURCE_DIR REPORT.json

SOURCE_DIR holds SportsDataverse release files, seasons named by ending year:
``nhl_schedule_{2022..2027}.csv`` and ``team_box_{2022..2027}.csv``.
Offline only: no network, no database, no registration, no publication.
"""
from __future__ import annotations

import csv
import json
import sys
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

import nhl_candidate_pipeline as nhl
from v17 import ncaab_sportsdataverse_candidate as ncaab
from v17.binary_candidate_lifecycle import IDENTITY_CALIBRATION_METHOD, train_binary_candidate
from v17.experiments import current_season_refit_challenger as experiment

CAN_EXECUTE = False
CURRENT = 2027
YEARS = tuple(range(2022, CURRENT + 1))
PARAMETER_TOLERANCE = 1e-12

# Frozen forward-evidence registrations: coefficients in feature order, then intercept.
REGISTERED = {
    "NHL": ("NHL_RS_LOGISTIC_V1-5528ab8891df79fd-b465c930454f", (
        0.4391475715337513, -0.2118921828782525, 0.048706008486973575, 0.04134081282533001,
        -0.03616520727502656, 0.13165860838131582, 0.023749540237104735, -0.12582469029508578,
        0.10651367447585018, 0.030013361266835927, 0.1357998722944294)),
    "NCAAB": ("NCAAB_RESULT_FORM_LOGIT_V1_c5e99b10dbb4b676_b465c930454f", (
        0.20478344025385994, -0.1457789499327993, 0.4577392200852734, -0.48801794972968593,
        0.025889326828087218, 0.00020639104728103092, 0.06837904629310383, -0.09730113182264641,
        -0.08070078199875992, 0.13476412045482142, 0.042668777514050474, -0.0121801522764506,
        -0.07973665713056914, 0.019681095251083476, 0.5694632698474623, -0.5252537204515273,
        0.07858154006040773, 0.11566855208466904, 0.7352955738698115)),
}
# The schedule files omit neutral sites; these ids are from wow_d1_source_events.
NHL_NEUTRAL = frozenset((
    "2021020572 2021020834 2021020942 2022020001 2022020002 2022020175 2022020185 2022020595 "
    "2022020889 2023020129 2023020242 2023020251 2023020254 2023020267 2023020573 2023020859 "
    "2023020863 2024020001 2024020002 2024020168 2024020174 2024020592 2024020948 2025020281 "
    "2025020296 2025020641 2025020873 2026020182 2026020309 2026020321").split())


def _nhl(source: Path) -> tuple[list[Any], list[Any], dict[str, int]]:
    games = []
    for year in YEARS:
        with (source / f"nhl_schedule_{year}.csv").open(encoding="utf-8-sig") as handle:
            for raw in csv.DictReader(handle):
                if raw["game_id"][4:6] != "02" or raw["game_state"] not in nhl.SETTLED_SCHEDULE_STATES:
                    continue
                games.append(nhl.NHLGame(
                    game_id=raw["game_id"], season_id=int(raw["season_full"]),
                    event_start_time=nhl._aware(raw["game_time"]).isoformat(),
                    home_team=raw["home_team_abbr"], away_team=raw["away_team_abbr"],
                    home_score=int(raw["home_score"]), away_score=int(raw["away_score"]),
                    neutral_site=raw["game_id"] in NHL_NEUTRAL, source_uri="SPORTSDATAVERSE",
                    source_retrieved_at="1970-01-01T00:00:00+00:00", source_payload_sha256="0" * 64))
    games.sort(key=lambda game: (game.event_start_time, game.game_id))
    ending = {game.game_id: game.season_id % 10000 for game in games}
    rows, _ = nhl.reconstruct_training_rows(games)
    old, _ = nhl.reconstruct_training_rows([game for game in games if ending[game.game_id] < CURRENT])
    return rows, old, ending


def _ncaab_games(source: Path) -> list[dict[str, Any]]:
    def read(url: str, timeout: int = 0) -> SimpleNamespace:
        return SimpleNamespace(status_code=200, content=(source / url.rsplit("/", 1)[1]).read_bytes())

    original, ncaab.requests = ncaab.requests, SimpleNamespace(get=read)
    try:
        return ncaab.fetch_games(seasons=YEARS)[0]
    finally:
        ncaab.requests = original


def _sport(name: str, rows: list[Any], old: list[Any], ending: dict[str, int],
           features: tuple[str, ...], family: str) -> dict[str, Any]:
    incumbent = train_binary_candidate(old, model_family=family, feature_names=features)
    artifact = dict(incumbent.artifact_payload)
    version, registered = REGISTERED[name]
    drift = float(np.max(np.abs(
        np.asarray([*artifact["coefficients"], artifact["intercept"]]) - np.asarray(registered))))
    if drift > PARAMETER_TOLERANCE or incumbent.calibrator_payload["method"] != IDENTITY_CALIBRATION_METHOD:
        raise RuntimeError(f"{name}_INCUMBENT_NOT_REPRODUCED:{drift}")
    if [row.event_id for row in rows[: len(old)]] != [row.event_id for row in old]:
        raise RuntimeError(f"{name}_HISTORY_CHANGED")
    artifact["last_training_event_start"] = old[incumbent.metrics.train_n - 1].event_start_time
    report = experiment.run(rows, [ending[row.event_id] for row in rows], artifact,
                            evaluate_from=incumbent.test_start_event, current_season=CURRENT)
    report["incumbent"] = {
        "model_artifact_version": version, "artifact": artifact,
        "evaluate_from": incumbent.test_start_event, "registered_parameter_max_difference": drift}
    report["data"] = {
        "rows": len(rows), "current_season_rows": sum(ending[row.event_id] == CURRENT for row in rows),
        "first_event": rows[0].event_start_time, "last_event": rows[-1].event_start_time}
    return report


def _serving_history(games: list[dict[str, Any]], rows: list[Any], ending: dict[str, int],
                     incumbent: dict[str, Any]) -> dict[str, Any]:
    """POST HOC. The live lane builds features from two seasons; training used every season."""
    full, out = {row.event_id: row for row in rows}, {}
    for season in (CURRENT - 1, CURRENT):
        two = [game for game in games if game["season"] in (season - 1, season)]
        live = {row.event_id: row for row in ncaab.build_training_rows(two)[0]}
        ids = [row.event_id for row in rows if row.event_id in live and ending[row.event_id] == season
               and row.event_start_time >= incumbent["evaluate_from"]]
        y = np.asarray([1.0 if full[i].positive_outcome else 0.0 for i in ids])
        out[str(season)] = experiment.paired(
            experiment.score(incumbent["artifact"], [live[i] for i in ids]),
            experiment.score(incumbent["artifact"], [full[i] for i in ids]),
            y, [full[i].event_start_time[:10] for i in ids])
    return {"status": "POST_HOC_NOT_PRE_REGISTERED", "new": "two-season history (live lane)",
            "old": "all history since 2021-22 (training)", "by_season": out}


def build_report(source: Path) -> dict[str, Any]:
    rows, old, ending = _nhl(source)
    report = {"NHL": _sport("NHL", rows, old, ending, nhl.FEATURE_NAMES, nhl.MODEL_FAMILY)}
    games = _ncaab_games(source)
    ending = {f"NCAAB:{game['game_id']}": game["season"] for game in games}
    rows, _ = ncaab.build_training_rows(games)
    old, _ = ncaab.build_training_rows([game for game in games if game["season"] < CURRENT])
    report["NCAAB"] = _sport("NCAAB", rows, old, ending, ncaab.FEATURE_NAMES, ncaab.MODEL_FAMILY)
    report["NCAAB"]["serving_history_sensitivity"] = _serving_history(
        games, rows, ending, report["NCAAB"]["incumbent"])
    report["sources"] = {
        path.name: sha256(path.read_bytes()).hexdigest()
        for year in YEARS for path in (source / f"nhl_schedule_{year}.csv", source / f"team_box_{year}.csv")}
    return {**report, "can_execute": False, "probability_publishable": False}


if __name__ == "__main__":
    Path(sys.argv[2]).write_text(
        json.dumps(build_report(Path(sys.argv[1])), indent=1, sort_keys=True) + "\n", encoding="utf-8")
