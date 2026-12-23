"""NBA moneyline challenger features: season-isolated form, shrunk to last season.

Class C (#1950). Used by the frozen forward challenger and, since the owner
decision of 2026-12-21, by the daily NBA fit (`nba_fit_corpus_window`). Those fits
are saved inactive; promotion still needs governed review.

Incumbent (`basketball_team_event_specialist.build_pregame_features`) averages
each team's whole history, so old seasons dominate current form. This builder
uses, for each team:

    w = n / (n + K_SHRINK)
    form = w * season_to_date + (1 - w) * previous_season_final

for win rate and point differential, where n is the team's games so far this
season. K_SHRINK is fixed at 10 in advance and is not tuned on evaluation data.

Point-in-time rules (same as the incumbent):
- games on one calendar date are scored as a batch, so no same-day final enters
  another same-day game's features;
- a season's final form is read only for season - 1, after that season ended;
- a game is skipped when either team has no previous-season final form.

Feature vector shape and order match FEATURE_NAMES so `train_specialist` and
`LogisticArtifact.raw_probability` accept it. No sportsbook price is a feature.

can_execute=False is unconditional.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from itertools import groupby
from typing import Iterable

from basketball_team_event_specialist import (
    FEATURE_NAMES,
    FeatureRow,
    TrainingGame,
    _sport,
)

can_execute: bool = False

FEATURE_SCHEMA_VERSION = "NBA_SEASON_ISOLATED_SHRUNK_FORM_V1"
K_SHRINK = 10.0
REST_CAP_DAYS = 7

__all__ = (
    "FEATURE_NAMES",
    "FEATURE_SCHEMA_VERSION",
    "K_SHRINK",
    "build_season_isolated_features",
    "can_execute",
)


def _summary(history: list[tuple[int, int, bool]]) -> tuple[float, float]:
    n = len(history)
    if n == 0:
        return 0.0, 0.0
    return (sum(1 for h in history if h[2]) / n, sum(h[0] - h[1] for h in history) / n)


def build_season_isolated_features(games: Iterable[TrainingGame], sport: str = "NBA") -> list[FeatureRow]:
    """Build challenger feature rows strictly from games before each target date.

    `home_games_prior` / `away_games_prior` carry the season-to-date game count n.
    """
    s = _sport(sport)
    if s != "NBA":
        raise ValueError("season-isolated challenger is NBA-only")
    ordered = sorted((g for g in games if _sport(g.sport) == s), key=lambda g: (g.game_date, g.game_id))
    season_games: dict[tuple[str, int], list[tuple[int, int, bool]]] = defaultdict(list)
    final_form: dict[tuple[str, int], tuple[float, float]] = {}
    last_played: dict[str, date] = {}
    rows: list[FeatureRow] = []
    for _, grouped in groupby(ordered, key=lambda g: g.game_date):
        day = list(grouped)
        for g in day:
            forms: list[tuple[float, float]] = []
            counts: list[int] = []
            for team in (g.home_team_id, g.away_team_id):
                prior = final_form.get((team, g.season - 1))
                if prior is None:
                    break
                current = season_games[(team, g.season)]
                n = len(current)
                wr, pd = _summary(current)
                w = n / (n + K_SHRINK)
                forms.append((w * wr + (1.0 - w) * prior[0], w * pd + (1.0 - w) * prior[1]))
                counts.append(n)
            if len(forms) != 2:
                continue
            rest = []
            for team in (g.home_team_id, g.away_team_id):
                last = last_played.get(team)
                days = REST_CAP_DAYS if last is None else max(0, (g.game_date - last).days - 1)
                rest.append(min(days, REST_CAP_DAYS))
            values = (
                float(forms[0][0]), float(forms[1][0]), float(forms[0][1]), float(forms[1][1]),
                float(rest[0]), float(rest[1]), float(rest[0] == 0), float(rest[1] == 0),
            )
            assert len(values) == len(FEATURE_NAMES)
            rows.append(FeatureRow(g.game_id, s, g.game_date, counts[0], counts[1], values, g.home_win))
        for g in day:
            season_games[(g.home_team_id, g.season)].append((g.home_score, g.away_score, bool(g.home_win)))
            season_games[(g.away_team_id, g.season)].append((g.away_score, g.home_score, not bool(g.home_win)))
            last_played[g.home_team_id] = g.game_date
            last_played[g.away_team_id] = g.game_date
            for team in (g.home_team_id, g.away_team_id):
                final_form[(team, g.season)] = _summary(season_games[(team, g.season)])
    return rows
