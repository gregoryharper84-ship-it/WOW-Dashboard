"""NBA TEAM_EVENT fixed-window Elo research challenger (WOW-MTCE-001).

Candidate-only diagnostic. Frozen config before any forward evaluation.
Does not certify, promote, publish, or execute.

Reference (issue/PR comments 7444839062 / 7444899925):
init=1500, K=20, home_advantage=+65, same-day batched updates, no seasonal
reset, no holdout tuning. Fixed-window holdout Brier/logloss/accuracy match
the Betting Intelligence diagnostic within numeric tolerance.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

CAN_EXECUTE = False
MODEL_FAMILY = "NBA_TEAM_EVENT_ELO_CHALLENGER_V1"
ELO_INITIAL = 1500.0
ELO_K = 20.0
HOME_ADVANTAGE = 65.0
REFERENCE_METRICS = {
    "holdout_brier": 0.20061415634901422,
    "holdout_log_loss": 0.5879574692708718,
    "holdout_accuracy": 0.7038461538461539,
    "train_n": 3101,
    "holdout_n": 780,
    "issue_comment_ids": (7444839062, 7444899925),
}


@dataclass(frozen=True)
class EloGame:
    game_id: str
    game_date: date
    home_team_id: str
    away_team_id: str
    home_win: bool


@dataclass(frozen=True)
class EloForecast:
    game_id: str
    game_date: date
    home_team_id: str
    away_team_id: str
    p_home: float
    outcome: int
    home_elo_pre: float
    away_elo_pre: float


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(payload: Any) -> str:
    return sha256(_canonical(payload).encode()).hexdigest()


def _expected_home(home_elo: float, away_elo: float, *, home_advantage: float = HOME_ADVANTAGE) -> float:
    return 1.0 / (1.0 + 10.0 ** ((away_elo - (home_elo + home_advantage)) / 400.0))


def _metrics(p: np.ndarray, y: np.ndarray) -> tuple[float, float, float]:
    pp = np.clip(p, 1e-9, 1.0 - 1e-9)
    brier = float(np.mean((pp - y) ** 2))
    log_loss = float(-np.mean(y * np.log(pp) + (1.0 - y) * np.log(1.0 - pp)))
    accuracy = float(np.mean((pp >= 0.5) == y))
    return brier, log_loss, accuracy


def score_elo_sequence(
    games: Sequence[EloGame],
    *,
    initial: float = ELO_INITIAL,
    k: float = ELO_K,
    home_advantage: float = HOME_ADVANTAGE,
) -> list[EloForecast]:
    """Walk games chronologically; same-day updates are batched after all tips."""
    ratings: dict[str, float] = {}
    out: list[EloForecast] = []
    ordered = sorted(games, key=lambda g: (g.game_date, g.game_id))
    for _, day_games in groupby(ordered, key=lambda g: g.game_date):
        batch = list(day_games)
        pending: list[tuple[str, float]] = []
        for game in batch:
            home_elo = ratings.get(game.home_team_id, initial)
            away_elo = ratings.get(game.away_team_id, initial)
            p_home = _expected_home(home_elo, away_elo, home_advantage=home_advantage)
            outcome = 1 if game.home_win else 0
            out.append(
                EloForecast(
                    game_id=game.game_id,
                    game_date=game.game_date,
                    home_team_id=game.home_team_id,
                    away_team_id=game.away_team_id,
                    p_home=float(p_home),
                    outcome=outcome,
                    home_elo_pre=float(home_elo),
                    away_elo_pre=float(away_elo),
                )
            )
            delta = k * (outcome - p_home)
            pending.append((game.home_team_id, home_elo + delta))
            pending.append((game.away_team_id, away_elo - delta))
        for team_id, value in pending:
            ratings[team_id] = value
    return out


def games_from_corpus_rows(rows: Iterable[Mapping[str, Any]]) -> list[EloGame]:
    games: list[EloGame] = []
    for raw in rows:
        home_score = int(raw["home_score"])
        away_score = int(raw["away_score"])
        if home_score == away_score:
            continue
        games.append(
            EloGame(
                game_id=str(raw["game_id"]),
                game_date=date.fromisoformat(str(raw["game_date"])[:10]),
                home_team_id=str(raw["home_team_id"]),
                away_team_id=str(raw["away_team_id"]),
                home_win=home_score > away_score,
            )
        )
    return games


def franchise_filter(rows: Sequence[Mapping[str, Any]], *, expected: int = 30) -> tuple[list[Mapping[str, Any]], list[str]]:
    from collections import Counter

    freq: Counter[str] = Counter()
    for raw in rows:
        freq[str(raw["home_team_id"])] += 1
        freq[str(raw["away_team_id"])] += 1
    franchise = {tid for tid, _ in freq.most_common(expected)}
    non_franchise = sorted(tid for tid in freq if tid not in franchise)
    kept = [
        raw
        for raw in rows
        if str(raw["home_team_id"]) in franchise and str(raw["away_team_id"]) in franchise
    ]
    return kept, non_franchise


def run_fixed_window_elo_challenger(
    *,
    corpus_path: Path | None = None,
    holdout_start: date = date(2026, 1, 7),
    train_end: date = date(2026, 1, 6),
) -> dict[str, Any]:
    """Reproduce the fixed-window Elo research challenger on the pinned corpus."""
    from v17.universal_inhouse_trainer import (
        file_sha256,
        nba_team_event_empirical_corpus_path,
        load_nba_team_event_empirical_corpus,
    )

    path = corpus_path or nba_team_event_empirical_corpus_path()
    corpus = load_nba_team_event_empirical_corpus(path)
    raw_rows = list(corpus["rows"])
    franchise_rows, non_franchise_ids = franchise_filter(raw_rows)
    games = games_from_corpus_rows(franchise_rows)
    forecasts = score_elo_sequence(games)
    # Align modeled set to specialist min-prior feature rows for the same cohort.
    from basketball_team_event_specialist import TrainingGame, build_pregame_features

    tg = [
        TrainingGame(
            game_id=str(r["game_id"]),
            sport="NBA",
            season=int(r["season"]),
            game_date=date.fromisoformat(str(r["game_date"])[:10]),
            home_team_id=str(r["home_team_id"]),
            away_team_id=str(r["away_team_id"]),
            home_score=int(r["home_score"]),
            away_score=int(r["away_score"]),
        )
        for r in franchise_rows
    ]
    modeled_ids = {row.game_id for row in build_pregame_features(tg, "NBA")}
    modeled = [f for f in forecasts if f.game_id in modeled_ids]
    train = [f for f in modeled if f.game_date <= train_end]
    hold = [f for f in modeled if f.game_date >= holdout_start]
    p = np.asarray([f.p_home for f in hold], dtype=float)
    y = np.asarray([f.outcome for f in hold], dtype=float)
    brier, log_loss, accuracy = _metrics(p, y)
    ref = REFERENCE_METRICS
    reproduced = (
        abs(brier - ref["holdout_brier"]) < 1e-12
        and abs(log_loss - ref["holdout_log_loss"]) < 1e-12
        and abs(accuracy - ref["holdout_accuracy"]) < 1e-12
        and len(train) == ref["train_n"]
        and len(hold) == ref["holdout_n"]
    )
    config = {
        "initial": ELO_INITIAL,
        "k": ELO_K,
        "home_advantage": HOME_ADVANTAGE,
        "same_day_batched": True,
        "seasonal_reset": False,
        "holdout_tuning": False,
        "frozen_before_forward_eval": True,
    }
    payload = {
        "model_family": MODEL_FAMILY,
        "config": config,
        "dataset_hash": file_sha256(path),
        "train_n": len(train),
        "holdout_n": len(hold),
        "holdout_start": holdout_start.isoformat(),
        "holdout_end": hold[-1].game_date.isoformat() if hold else None,
        "metrics": {
            "raw_brier": brier,
            "brier": brier,
            "log_loss": log_loss,
            "accuracy": accuracy,
            "test_n": len(hold),
            "train_n": len(train),
        },
        "reference_metrics": dict(ref),
        "reference_metrics_reproduced": reproduced,
        "non_franchise_team_ids": non_franchise_ids,
        "can_execute": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "prospective_certification_eligible": False,
        "evidence_kind": "EMPIRICAL",
        "evidence_class": "HISTORICAL_FIXED_WINDOW_ELO_CHALLENGER",
        "holdout_cohort_label": "RETROSPECTIVE_CHRONOLOGICAL_HOLDOUT",
        "not_promotion": True,
        "calibration_selected": "NONE_RAW_ONLY_RESEARCH",
        "platt_vs_identity_note": "Prior Platt diagnostic did not improve raw logistic; Elo calibration evaluated separately and not claimed as bounds",
    }
    payload["artifact_sha256"] = _sha256({k: v for k, v in payload.items() if k != "artifact_sha256"})
    return payload


__all__ = [
    "CAN_EXECUTE",
    "MODEL_FAMILY",
    "ELO_INITIAL",
    "ELO_K",
    "HOME_ADVANTAGE",
    "REFERENCE_METRICS",
    "EloGame",
    "EloForecast",
    "score_elo_sequence",
    "run_fixed_window_elo_challenger",
]
