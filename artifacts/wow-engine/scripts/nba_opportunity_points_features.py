"""As-of pregame features for the NBA POINTS opportunity-first challenger (#1988).

A row for a game on day D uses only: games on earlier days, the schedule, and the
ten confirmed starters of that game. Same-day box values are never read.
"""
from __future__ import annotations

from collections import defaultdict, deque
from datetime import date
from hashlib import sha256
from pathlib import Path

import numpy as np
import pandas as pd

SEASONS = (2024, 2025, 2026, 2027)
MIN_HISTORY = 10
HALF_LIFE = 6.0
COLS = ["game_id", "season", "game_date", "season_type", "athlete_id", "athlete_display_name", "team_id",
        "opponent_team_id", "home_away", "team_score", "opponent_team_score", "athlete_position_abbreviation",
        "minutes", "field_goals_made", "field_goals_attempted", "three_point_field_goals_made",
        "three_point_field_goals_attempted", "free_throws_made", "free_throws_attempted", "fouls", "points", "starter"]
KINDS = ("fg2", "fg3", "ft")


def load(root: Path) -> tuple[pd.DataFrame, dict[str, str]]:
    frames, digests = [], {}
    for season in SEASONS:
        path = root / f"pb_{season}.parquet"
        digests[path.name] = sha256(path.read_bytes()).hexdigest()
        frames.append(pd.read_parquet(path, columns=COLS))
    d = pd.concat(frames, ignore_index=True)
    d = d[d.season_type.isin((2, 3))].drop_duplicates(["game_id", "athlete_id"]).copy()
    d["day"] = d.game_date.astype(str).str[:10]
    d["pos"] = d.athlete_position_abbreviation.fillna("F").str[-1]
    d["fg3a"], d["fg3m"] = d.three_point_field_goals_attempted, d.three_point_field_goals_made
    d["fg2a"], d["fg2m"] = d.field_goals_attempted - d.fg3a, d.field_goals_made - d.fg3m
    d["fta"], d["ftm"] = d.free_throws_attempted, d.free_throws_made
    return d.sort_values(["day", "game_id", "team_id", "athlete_id"]).reset_index(drop=True), digests


class Player:
    __slots__ = ("games", "att", "made", "wmin", "season", "s", "last_day", "pos")

    def __init__(self):
        self.games = deque(maxlen=10)          # (minutes, started, fouls)
        self.att, self.made, self.wmin = dict.fromkeys(KINDS, 0.0), dict.fromkeys(KINDS, 0.0), 0.0
        self.season, self.s, self.last_day, self.pos = None, defaultdict(float), None, "F"

    def attempts_per_min(self):
        return sum(self.att.values()) / max(self.wmin, 1.0)

    def mean_minutes(self):
        return float(np.mean([g[0] for g in self.games])) if self.games else 0.0


def starters(g: pd.DataFrame) -> pd.DataFrame:
    """Exactly five distinct rows whose starter label is literally True. Null or text labels are refused."""
    if not all(isinstance(v, (bool, np.bool_)) for v in g.starter):
        raise ValueError("STARTER_LABEL_NOT_BOOLEAN")
    five = g[g.starter.to_numpy(bool)]
    if len(five) != 5 or five.athlete_id.nunique() != 5:
        raise ValueError("STARTERS_NOT_FIVE")
    return five


PRIOR_P = {"fg2": (0.54, 60.0), "fg3": (0.36, 120.0), "ft": (0.78, 40.0)}


def build(d: pd.DataFrame) -> pd.DataFrame:
    players: dict = defaultdict(Player)
    counts: dict = defaultdict(int)
    team: dict = defaultdict(lambda: {"margin": deque(maxlen=20), "for": deque(maxlen=20), "against": deque(maxlen=20),
                                      "lineups": deque(maxlen=10), "played": deque(maxlen=1), "day": None, "season": None})
    allowed: dict = defaultdict(lambda: deque(maxlen=20))   # (opponent, pos) -> per-game dicts
    league: dict = defaultdict(lambda: deque(maxlen=600))
    decay = 0.5 ** (1 / HALF_LIFE)
    out = []
    for day, today in d.groupby("day", sort=True):
        now = date.fromisoformat(day)
        games = [(key, g) for key, g in today.groupby(["game_id", "team_id"], sort=True)]
        # 1. features: read state from earlier days, plus today's schedule and confirmed starters
        for (game_id, team_id), g in games:
            opp, home = g.opponent_team_id.iloc[0], float(g.home_away.iloc[0] == "home")
            five = starters(g)
            ids, t, o = list(five.athlete_id), team[team_id], team[opp]
            season = g.season.iloc[0]
            def rating(q, key, base):
                return (sum(q[key]) + base * 6) / (len(q[key]) + 6)
            margin = rating(t, "margin", 0) - rating(o, "margin", 0) + (2.4 if home else -2.4)
            total = (rating(t, "for", 114) + rating(o, "against", 114) + rating(o, "for", 114) + rating(t, "against", 114)) / 2
            starts = defaultdict(int)
            for lineup in t["lineups"]:
                for pid in lineup:
                    starts[pid] += 1
            usual = [p for p, n in starts.items() if n * 2 >= len(t["lineups"]) and p not in ids] if t["season"] == season else []
            rested = (now - t["day"]).days if t["day"] else 7
            before = t["played"][-1] if t["played"] else None
            for r in five.itertuples():
                p = players[r.athlete_id]
                if counts[r.athlete_id] < MIN_HISTORY:
                    continue
                mins = [x[0] for x in p.games]
                w = decay ** np.arange(len(mins))[::-1]
                started = [x[0] for x in p.games if x[1]]
                f = {"min3": np.mean(mins[-3:]), "min10": np.mean(mins), "min_ewm": float(w @ mins / w.sum()),
                     "min_season": (p.s["min"] + np.mean(mins) * 3) / (p.s["n"] + 3) if p.season == season else np.mean(mins),
                     "min_start": np.mean(started[-5:]) if started else np.mean(mins), "min_sd10": float(np.std(mins)),
                     "foul_rate": sum(x[2] for x in p.games) / max(sum(mins), 1),
                     "start10": len(started) / len(mins),
                     "vac_min": sum(players[q].mean_minutes() for q in usual),
                     "vac_att": sum(players[q].mean_minutes() * players[q].attempts_per_min() for q in usual),
                     "vac_pos_min": sum(players[q].mean_minutes() for q in usual if players[q].pos == p.pos),
                     "costar_att": sum(players[q].attempts_per_min() for q in ids if q != r.athlete_id),
                     "missed_prev_min": sum(players[q].mean_minutes() for q in usual if before is not None and q not in before),
                     "exp_margin": margin, "abs_margin": abs(margin), "exp_total": total,
                     "rest": float(min(rested, 5)), "b2b": float(rested == 1), "home": home}
                for k in KINDS:
                    f[f"r_{k}"] = p.att[k] / max(p.wmin, 1)
                    f[f"s_{k}"] = (p.s[f"{k}a"] + f[f"r_{k}"] * 90) / (p.s["min"] + 90) if p.season == season else f[f"r_{k}"]
                    base, n = PRIOR_P[k]
                    f[f"p_{k}"] = (p.made[k] + base * n) / (p.att[k] + n) if k == "ft" else (
                        p.s[f"c{k}m"] + base * n) / (p.s[f"c{k}a"] + n)
                    seen, ref = allowed[(opp, p.pos)], league[p.pos]
                    lg = sum(x[k] for x in ref) / max(sum(x["min"] for x in ref), 1) if ref else 0.0
                    own = sum(x[k] for x in seen) / max(sum(x["min"] for x in seen), 1) if seen else lg
                    f[f"opp_{k}"] = (own / lg - 1) * len(seen) / (len(seen) + 10) if lg else 0.0
                for k, tag in (("fg2", "opp_p2"), ("fg3", "opp_p3")):
                    seen = [x for ps in "GFC" for x in allowed[(opp, ps)]]
                    a, m = sum(x[k] for x in seen), sum(x[f"{k}m"] for x in seen)
                    f[tag] = (m + PRIOR_P[k][0] * 800) / (a + 800)
                out.append({"day": day, "season": int(season), "game_id": int(game_id), "athlete_id": int(r.athlete_id),
                            "name": r.athlete_display_name, "y": r.points, "minutes": r.minutes, "fg2a": r.fg2a, "fg3a": r.fg3a,
                            "fta": r.fta, "fg2m": r.fg2m, "fg3m": r.fg3m, "ftm": r.ftm, **f})
        # 2. results: only now does today's box enter the state
        for (game_id, team_id), g in games:
            opp, season, t = g.opponent_team_id.iloc[0], g.season.iloc[0], team[team_id]
            if t["season"] != season:
                t["lineups"].clear(); t["season"] = season
            played = g[g.minutes.fillna(0) > 0]
            t["margin"].append(g.team_score.iloc[0] - g.opponent_team_score.iloc[0])
            t["for"].append(g.team_score.iloc[0]); t["against"].append(g.opponent_team_score.iloc[0])
            t["lineups"].append(tuple(starters(g).athlete_id)); t["played"].append(set(played.athlete_id)); t["day"] = now
            for ps, q in played.groupby("pos"):
                row = {"min": q.minutes.sum(), "fg2": q.fg2a.sum(), "fg3": q.fg3a.sum(), "ft": q.fta.sum(),
                       "fg2m": q.fg2m.sum(), "fg3m": q.fg3m.sum()}
                allowed[(opp, ps)].append(row); league[ps].append(row)
            for r in played.itertuples():
                p = players[r.athlete_id]
                if p.season != season:
                    for key in [k for k in p.s if not k.startswith("c")]:
                        p.s[key] = 0.0
                    p.season = season
                p.pos = r.pos; p.games.append((float(r.minutes), bool(r.starter), float(r.fouls)))
                counts[r.athlete_id] += 1
                p.wmin = p.wmin * decay + r.minutes
                p.s["n"] += 1; p.s["min"] += r.minutes
                for k, a, m in (("fg2", r.fg2a, r.fg2m), ("fg3", r.fg3a, r.fg3m), ("ft", r.fta, r.ftm)):
                    p.att[k] = p.att[k] * decay + a; p.made[k] = p.made[k] * decay + m
                    p.s[f"{k}a"] += a; p.s[f"c{k}a"] = p.s[f"c{k}a"] * 0.985 + a; p.s[f"c{k}m"] = p.s[f"c{k}m"] * 0.985 + m
    return pd.DataFrame(out)
