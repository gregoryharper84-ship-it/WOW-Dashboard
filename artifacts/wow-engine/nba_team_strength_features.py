"""NBA team-strength feature families for controlled ablation (Class C, #1950).

Research only. Nothing imports this from a serving, training-job or registry
path; promotion needs governed review.

The base is the frozen season-isolated design (`nba_season_isolated_features`,
K=10 toward last season's final form). Each family changes one thing about it:

    OPP    point differential replaced by an opponent-adjusted rating
    EFF    point differential replaced by net points per 100 possessions
    REC    adds each team's recent margin minus its season form
    SCHED  adds games in the last 7 days and a third-game-in-four-nights flag
    SPLIT  adds the home team's home, and away team's road, margin deviation
    ELO    adds the existing fixed Elo challenger's rating difference

Point-in-time: games on one calendar date are scored as a batch, and every
value uses only earlier dates. Last season's finals are read only for season-1.
No sportsbook price is a feature. can_execute=False is unconditional.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from itertools import groupby
from typing import Iterable, Mapping, Sequence

import numpy as np

from basketball_team_event_specialist import FEATURE_NAMES, TrainingGame

can_execute: bool = False

FEATURE_SCHEMA_VERSION = "NBA_TEAM_STRENGTH_FAMILIES_V1"
# Same constants as the frozen challenger. Not imported from it, because that
# module's importers are an exact allow-list; the tests pin them equal.
K_SHRINK = 10.0
REST_CAP_DAYS = 7
# Equivalent prior games in the ridge rating; equal to K_SHRINK so that OPP
# differs from the base by the opponent adjustment alone.
RIDGE_PRIOR_GAMES = K_SHRINK
ELO_INITIAL, ELO_K, ELO_HOME = 1500.0, 20.0, 65.0
FAMILIES = ("OPP", "EFF", "REC", "SCHED", "SPLIT", "ELO")
FAMILY_NAMES = {
    "OPP": ("home_opponent_adjusted_rating", "away_opponent_adjusted_rating"),
    "EFF": ("home_net_rating_per_100", "away_net_rating_per_100"),
    "REC": ("home_recent_margin_deviation", "away_recent_margin_deviation"),
    "SCHED": ("home_games_last_7_days", "away_games_last_7_days",
              "home_third_in_four_nights", "away_third_in_four_nights"),
    "SPLIT": ("home_team_home_margin_deviation", "away_team_road_margin_deviation"),
    "ELO": ("elo_difference_per_100",),
}


@dataclass(frozen=True)
class RecencyRule:
    """Exponential half-life in games ("ew"), or a fixed last-N window ("roll")."""

    kind: str
    games: int

    def weights(self, n: int) -> np.ndarray:
        ago = np.arange(n - 1, -1, -1, dtype=float)
        if self.kind == "ew":
            return 0.5 ** (ago / self.games)
        if self.kind == "roll":
            return (ago < self.games).astype(float)
        raise ValueError(f"unknown recency rule: {self.kind}")


@dataclass(frozen=True)
class StrengthRow:
    game_id: str
    season: int
    game_date: date
    outcome: int
    base: tuple[float, ...]
    families: Mapping[str, tuple[float, ...]]

    def values(self, families: Sequence[str]) -> tuple[float, ...]:
        """Feature vector: base with margin replaced or columns added."""
        base = list(self.base)
        extra: list[float] = []
        for name in families:
            block = self.families[name]
            if name in ("OPP", "EFF"):
                base[2], base[3] = block
            else:
                extra.extend(block)
        return tuple(base + extra)


def feature_names(families: Sequence[str]) -> tuple[str, ...]:
    if "OPP" in families and "EFF" in families:
        raise ValueError("OPP and EFF both replace the margin feature")
    names = list(FEATURE_NAMES)
    extra: list[str] = []
    for name in families:
        if name in ("OPP", "EFF"):
            names[2], names[3] = FAMILY_NAMES[name]
        else:
            extra.extend(FAMILY_NAMES[name])
    return tuple(names + extra)


def possessions(box: Mapping[str, float]) -> float:
    return box["fga"] + 0.44 * box["fta"] - box["oreb"] + box["tov"]


def ridge_ratings(
    games: Sequence[tuple[int, int, float]], teams: int, prior: np.ndarray, home_edge: float,
    prior_games: float,
) -> np.ndarray:
    """Margin ratings r minimising sum(m - edge - r_h + r_a)^2 + k*|r - prior|^2."""
    a = np.eye(teams) * prior_games
    b = prior * prior_games
    for h, w, margin in games:
        m = margin - home_edge
        a[h, h] += 1.0
        a[w, w] += 1.0
        a[h, w] -= 1.0
        a[w, h] -= 1.0
        b[h] += m
        b[w] -= m
    r = np.linalg.solve(a, b)
    return r - r.mean()


def build_strength_rows(
    games: Iterable[TrainingGame],
    recency: RecencyRule,
    box: Mapping[str, tuple[Mapping[str, float], Mapping[str, float]]] | None = None,
) -> list[StrengthRow]:
    """Rows for every game whose two teams have a previous-season final form.

    `box` maps game_id to (home, away) counts fga/fta/oreb/tov. A game without
    it raises: a missing input is never imputed.
    """
    ordered = sorted(games, key=lambda g: (g.game_date, g.game_id))
    index = {t: i for i, t in enumerate(sorted({t for g in ordered for t in (g.home_team_id, g.away_team_id)}))}
    # (season, team) -> [(date, margin, win, net rating, is_home)]
    log: dict[tuple[int, str], list[tuple[date, float, int, float, bool]]] = defaultdict(list)
    margins: dict[int, list[tuple[int, int, float]]] = defaultdict(list)
    dates: dict[str, list[date]] = defaultdict(list)
    elo: dict[str, float] = defaultdict(lambda: ELO_INITIAL)
    final_rating: dict[int, np.ndarray] = {}
    rows: list[StrengthRow] = []

    def season_edge(season: int) -> float:
        return float(np.mean([m for *_, m in margins[season]]))

    for day, grouped in groupby(ordered, key=lambda g: g.game_date):
        batch = list(grouped)
        rating: dict[int, np.ndarray] = {}
        for g in batch:
            sides = ((g.home_team_id, True), (g.away_team_id, False))
            if any(not log[(g.season - 1, t)] for t, _ in sides):
                continue
            if g.season - 1 not in final_rating:
                final_rating[g.season - 1] = ridge_ratings(
                    margins[g.season - 1], len(index), np.zeros(len(index)), season_edge(g.season - 1), 1e-3)
            if g.season not in rating:
                rating[g.season] = ridge_ratings(
                    margins[g.season], len(index), final_rating[g.season - 1],
                    season_edge(g.season - 1), RIDGE_PRIOR_GAMES)
            wr, pd, net, rec, split, last7, third, rest = [], [], [], [], [], [], [], []
            for team, is_home in sides:
                now, last = log[(g.season, team)], log[(g.season - 1, team)]
                n = len(now)
                w = n / (n + K_SHRINK)

                def blend(col: int) -> float:
                    prior = float(np.mean([x[col] for x in last]))
                    return prior if not n else w * float(np.mean([x[col] for x in now])) + (1 - w) * prior

                wr.append(blend(2))
                pd.append(blend(1))
                net.append(blend(3))
                if n:
                    weight = recency.weights(n)
                    recent = float(np.average([x[1] for x in now], weights=weight))
                    mass = float(weight.sum())
                    rec.append(mass / (mass + K_SHRINK) * (recent - float(np.mean([x[1] for x in now]))))
                else:
                    rec.append(0.0)
                venue = [x[1] for x in now if x[4] == is_home]
                k = len(venue)
                split.append(0.0 if not k else
                             k / (k + K_SHRINK) * (float(np.mean(venue)) - float(np.mean([x[1] for x in now]))))
                played = dates[team]
                gap = [(day - d).days for d in played[-6:]]
                last7.append(float(sum(1 for d in gap if d <= 7)))
                third.append(float(sum(1 for d in gap if d <= 3) >= 2))
                rest.append(float(min(REST_CAP_DAYS if not played else max(0, (day - played[-1]).days - 1),
                                      REST_CAP_DAYS)))
            r = rating[g.season]
            rows.append(StrengthRow(
                game_id=g.game_id, season=g.season, game_date=day, outcome=g.home_win,
                base=(wr[0], wr[1], pd[0], pd[1], rest[0], rest[1], float(rest[0] == 0), float(rest[1] == 0)),
                families={
                    "OPP": (float(r[index[g.home_team_id]]), float(r[index[g.away_team_id]])),
                    "EFF": tuple(net), "REC": tuple(rec), "SCHED": (*last7, *third), "SPLIT": tuple(split),
                    "ELO": ((elo[g.home_team_id] - elo[g.away_team_id]) / 100.0,),
                },
            ))
        moves: list[tuple[str, float]] = []
        for g in batch:
            margin = float(g.home_score - g.away_score)
            if box is None:
                net_home = 0.0
            else:
                pair = box[g.game_id]
                pace = (possessions(pair[0]) + possessions(pair[1])) / 2.0
                if not pace > 0:
                    raise ValueError(f"non-positive possessions: {g.game_id}")
                net_home = 100.0 * margin / pace
            log[(g.season, g.home_team_id)].append((day, margin, g.home_win, net_home, True))
            log[(g.season, g.away_team_id)].append((day, -margin, 1 - g.home_win, -net_home, False))
            margins[g.season].append((index[g.home_team_id], index[g.away_team_id], margin))
            dates[g.home_team_id].append(day)
            dates[g.away_team_id].append(day)
            p = 1.0 / (1.0 + 10.0 ** ((elo[g.away_team_id] - elo[g.home_team_id] - ELO_HOME) / 400.0))
            moves += [(g.home_team_id, ELO_K * (g.home_win - p)), (g.away_team_id, -ELO_K * (g.home_win - p))]
        for team, step in moves:
            elo[team] += step
    return rows
