"""NBA moneyline: which team-strength repair actually helps? (Class C, #1950)

Controlled ablation with one fitter, one calibration path and one set of games.
Research output only: no artifact, database write, registry change, promotion
or publication. can_execute=False.

PROTOCOL (fixed and pushed before `--stage test` was first run)
---------------------------------------------------------------
Data    WOW's stored `wow_nba_training_games`, exported to CSV; seasons 2024-2026
        through the pinned standings filter, plus stored 2027. Possessions come
        from SportsDataverse/ESPN team box scores (owner-approved for training).
        Older seasons are read ONLY to rebuild the registered model's own
        all-history features (REGISTERED), never for a candidate.
Scoring Monthly walk-forward. Every month is scored by a model fitted on earlier
        months only (from 2024-25 on; 2023-24 is feature history). Platt is fitted
        on that model line's own earlier out-of-sample picks.
Stage dev   2024-25, scored December to April. Chooses the recency rule (lowest
        log loss) and which families improve log loss over BASE. OPP and EFF
        replace the same feature, so only the better one may enter.
Stage test  2025-26, 1,230 games, scored once. CANDIDATE = BASE + chosen families.
        PRIMARY: paired Brier, CANDIDATE minus BASE. SUPPORTED only if the mean is
        <= -0.002 and the 95% interval (bootstrap by game date, 5,000 draws, seed
        20261221) lies below 0.
        SECONDARY: BASE minus REGISTERED (does season isolation cause the gain?);
        each family alone; calibration methods. Reported, not decided on.
Check   2026-27 to date. NOT untouched: earlier work compared BASE with the
        incumbent on most of these games. It can contradict a result, not make one.

ADDED AFTER THE TEST RUN (post hoc, not part of the protocol)
-------------------------------------------------------------
`--stage crosscheck` first reproduces the holdout Brier stored with the live W3STD
artifacts (train_specialist and its untouched holdout). It then fits both feature
designs through that same training cutoff and scores both on that same holdout.
Corrected after review of 143b284f: the first version let the season-isolated arm
train on later games, and the smoothed isotonic fit could lose monotonicity.

Inputs  --games: CSV with header game_id,season,game_date,home,away,hs,as,tip,created
        from `select game_id, season, game_date, home_team_id, away_team_id,
        home_score, away_score, ... from wow_nba_training_games where settled
        order by game_date, game_id` (2026-12-21 16:24Z, 9,343 games).
        --box-dir: team_box_{2024..2027}.csv from the SportsDataverse release
        espn_nba_team_boxscores. Hashes of both are in the reports.
"""
from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from datetime import date
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from basketball_team_event_specialist import TrainingGame, _fit_logistic, _sigmoid, build_pregame_features  # noqa: E402
from calibration import _fit_platt_1d  # noqa: E402
from nba_fit_corpus_window import NBA_STD_LAST3_SEASONS, apply_fit_corpus_regime  # noqa: E402
from nba_team_strength_features import FAMILIES, RecencyRule, build_strength_rows  # noqa: E402

can_execute = False
RECENCY_GRID = tuple(RecencyRule(kind, n) for kind in ("ew", "roll") for n in (5, 10, 15, 30))
DEV, TEST, CHECK = 2025, 2026, 2027
SEED, DRAWS = 20261221, 5000
MIN_FIT_ROWS = 200
# A 30-game window barely exists in the first fits, so its later values sat up to
# 40 standard deviations out. Every line gets the same cap. Set on dev data only.
Z_CAP = 5.0


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_games(path: Path) -> tuple[list[TrainingGame], list[TrainingGame]]:
    """(standings games 2024+, every stored game since 2020).

    Team ids stay exactly as stored. Rows before about March 2023 lack the
    `espn-` prefix, so production starts a new history for each team there;
    REGISTERED must copy that to be a true control.
    """
    with path.open(newline="") as fh:
        stored = [TrainingGame(
            game_id=r["game_id"], sport="NBA", season=int(r["season"]), game_date=date.fromisoformat(r["game_date"]),
            home_team_id=r["home"], away_team_id=r["away"],
            home_score=int(r["hs"]), away_score=int(r["as"])) for r in csv.DictReader(fh)]
    window = apply_fit_corpus_regime([g for g in stored if g.season in NBA_STD_LAST3_SEASONS.seasons],
                                     NBA_STD_LAST3_SEASONS)
    return window + [g for g in stored if g.season == CHECK], stored


def load_box(folder: Path, games: list[TrainingGame]) -> dict:
    """Possession inputs; every game must match our stored teams and scores."""
    raw: dict[str, dict[str, dict]] = defaultdict(dict)
    for season in sorted({g.season for g in games}):
        with (folder / f"team_box_{season}.csv").open(newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                raw[r["game_id"]][r["team_id"]] = r
    out = {}
    for g in games:
        pair = []
        for team, score in ((g.home_team_id, g.home_score), (g.away_team_id, g.away_score)):
            r = raw[g.game_id.removeprefix("espn-")][team.removeprefix("espn-")]
            if int(float(r["team_score"])) != score:
                raise RuntimeError(f"BOX_SCORE_CONFLICT:{g.game_id}")
            tov = r["total_turnovers"] or float(r["turnovers"]) + float(r["team_turnovers"] or 0)
            pair.append({"fga": float(r["field_goals_attempted"]), "fta": float(r["free_throws_attempted"]),
                         "oreb": float(r["offensive_rebounds"]), "tov": float(tov)})
        out[g.game_id] = tuple(pair)
    return out


def walk_forward(rows: list[tuple[str, date, tuple[float, ...], int]], last: date) -> dict[str, float]:
    """Raw home-win probability per game, from a model fitted on earlier months."""
    rows = sorted((r for r in rows if r[1] <= last), key=lambda r: (r[1], r[0]))
    month = [(r[1].year, r[1].month) for r in rows]
    x = np.asarray([r[2] for r in rows], float)
    y = np.asarray([r[3] for r in rows], float)
    out: dict[str, float] = {}
    for m in sorted(set(month)):
        start = month.index(m)
        if start < MIN_FIT_ROWS:
            continue
        here = np.asarray([k == m for k in month])
        mu, sd = x[:start].mean(0), x[:start].std(0)
        sd[sd < 1e-9] = 1.0
        b0, b = _fit_logistic((x[:start] - mu) / sd, y[:start])
        p = _sigmoid(b0 + np.clip((x[here] - mu) / sd, -Z_CAP, Z_CAP) @ b)
        out.update({rows[i][0]: float(v) for i, v in zip(np.flatnonzero(here), p)})
    return out


def logit(p):
    p = np.clip(p, 1e-9, 1 - 1e-9)
    return np.log(p / (1 - p))


def ridge_platt(p: np.ndarray, y: np.ndarray, strength: float = 25.0) -> tuple[float, float]:
    """Platt shrunk toward 'leave the probability alone' (a=0, b=1)."""
    t, theta = np.column_stack([np.ones(len(p)), logit(p)]), np.array([0.0, 1.0])
    for _ in range(50):
        q = _sigmoid(t @ theta)
        grad = t.T @ (q - y) + strength * (theta - np.array([0.0, 1.0]))
        theta = theta - np.linalg.solve((t.T * (q * (1 - q))) @ t + strength * np.eye(2), grad)
    return float(theta[0]), float(theta[1])


def _pool(blocks: list[list[float]], level) -> list[list[float]]:
    """Merge neighbours until `level` strictly increases (pool adjacent violators)."""
    out: list[list[float]] = []
    for block in blocks:
        out.append(list(block))
        while len(out) > 1 and level(out[-2]) >= level(out[-1]):
            s, n, hi = out.pop()
            out[-1] = [out[-1][0] + s, out[-1][1] + n, hi]
    return out


def isotonic(p: np.ndarray, y: np.ndarray, q: np.ndarray) -> np.ndarray:
    """Isotonic fit with Laplace smoothing, pooled again so it stays monotone."""
    def smoothed(block: list[float]) -> float:
        return (block[0] + 1.0) / (block[1] + 2.0)

    order = np.argsort(p, kind="stable")
    blocks = _pool([[o, 1.0, v] for v, o in zip(p[order], y[order])], lambda b: b[0] / b[1])
    blocks = _pool(blocks, smoothed)
    edges = np.array([b[2] for b in blocks])
    level = np.array([smoothed(b) for b in blocks])
    return level[np.minimum(np.searchsorted(edges, q), len(level) - 1)]


def calibrate(raw: dict[str, float], info: dict[str, tuple[date, int]], how: str) -> dict[str, float]:
    """Each month recalibrated from this line's own earlier out-of-sample picks."""
    ids = sorted(raw, key=lambda i: (info[i][0], i))
    months = [(info[i][0].year, info[i][0].month) for i in ids]
    p, y = np.array([raw[i] for i in ids]), np.array([info[i][1] for i in ids], float)
    out: dict[str, float] = {}
    for m in sorted(set(months)):
        start = months.index(m)
        here = [k for k, v in enumerate(months) if v == m]
        q = p[here]
        if how != "none" and start >= MIN_FIT_ROWS:
            if how == "isotonic":
                q = isotonic(p[:start], y[:start], q)
            else:
                a, b = (_fit_platt_1d if how == "platt" else ridge_platt)(p[:start], y[:start])
                q = _sigmoid(a + b * logit(q))
        out.update({ids[k]: float(v) for k, v in zip(here, q)})
    return out


def metrics(p: np.ndarray, y: np.ndarray) -> dict:
    p = np.clip(p, 1e-9, 1 - 1e-9)
    conf, hit = np.maximum(p, 1 - p), ((p >= 0.5) == y).astype(float)
    bucket = np.minimum((conf * 10).astype(int), 9)
    ece = sum(abs(conf[bucket == b].mean() - hit[bucket == b].mean()) * (bucket == b).mean() for b in set(bucket))
    sixties = bucket == 6
    return {"n": len(p), "brier": round(float(np.mean((p - y) ** 2)), 5),
            "log_loss": round(float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))), 5),
            "accuracy": round(float(hit.mean()), 4), "favorite_ece": round(float(ece), 4),
            "bias_home": round(float(np.mean(p - y)), 4),
            "favorite_60_69": {"n": int(sixties.sum()), "confidence": round(float(conf[sixties].mean()), 4),
                               "win_rate": round(float(hit[sixties].mean()), 4)}}


def paired(a: np.ndarray, b: np.ndarray, y: np.ndarray, days: list[date]) -> dict:
    """Brier of a minus Brier of b, interval clustered by game date."""
    d = (a - y) ** 2 - (b - y) ** 2
    _, code = np.unique([x.isoformat() for x in days], return_inverse=True)
    total, count = np.bincount(code, weights=d), np.bincount(code)
    draw = np.random.default_rng(SEED).integers(0, len(total), (DRAWS, len(total)))
    boot = total[draw].sum(1) / count[draw].sum(1)
    return {"brier_diff": round(float(d.mean()), 5),
            "ci95": [round(float(v), 5) for v in np.percentile(boot, [2.5, 97.5])]}


class Replay:
    def __init__(self, games_csv: Path, box_dir: Path) -> None:
        self.games, self.stored = load_games(games_csv)
        self.box = load_box(box_dir, self.games)
        self.season = {g.game_id: g.season for g in self.games}
        self.info = {g.game_id: (g.game_date, g.home_win) for g in self.games}
        self._rows: dict[RecencyRule, list] = {}

    def strength(self, rule: RecencyRule):
        if rule not in self._rows:
            self._rows[rule] = build_strength_rows(self.games, rule, self.box)
        return self._rows[rule]

    def line(self, families: tuple[str, ...], rule: RecencyRule, last: date) -> dict[str, float]:
        return walk_forward([(r.game_id, r.game_date, r.values(families), r.outcome)
                             for r in self.strength(rule)], last)

    def cumulative(self, games: list[TrainingGame], last: date) -> dict[str, float]:
        """The production builder; fitted and scored on the same games as the rest."""
        keep = {i for i, s in self.season.items() if s >= DEV}
        return walk_forward([(r.game_id, r.game_date, r.values, r.outcome)
                             for r in build_pregame_features(games, "NBA") if r.game_id in keep], last)

    def part(self, season: int, *lines: dict[str, float]) -> list[str]:
        ids = set.intersection(*(set(x) for x in lines))
        return sorted((i for i in ids if self.season[i] == season), key=lambda i: (self.info[i][0], i))

    def arrays(self, ids: list[str], line: dict[str, float]):
        return np.array([line[i] for i in ids]), np.array([self.info[i][1] for i in ids], float)


def stage_dev(rp: Replay) -> dict:
    last = max(d for i, (d, _) in rp.info.items() if rp.season[i] == DEV)

    def loss(families, rule):
        line = rp.line(families, rule, last)
        p, y = rp.arrays(rp.part(DEV, line), line)
        return metrics(p, y)

    base = loss((), RECENCY_GRID[0])
    grid = {f"{r.kind}{r.games}": loss(("REC",), r)["log_loss"] for r in RECENCY_GRID}
    best = min(RECENCY_GRID, key=lambda r: grid[f"{r.kind}{r.games}"])
    alone = {f: loss((f,), best)["log_loss"] for f in FAMILIES}
    chosen = [f for f in FAMILIES if alone[f] < base["log_loss"]]
    if "OPP" in chosen and "EFF" in chosen:
        chosen.remove(max(("OPP", "EFF"), key=lambda f: alone[f]))
    return {"season": DEV, "base": base, "recency_grid_log_loss": grid, "recency": [best.kind, best.games],
            "family_log_loss": alone, "chosen_families": chosen}


def stage_test(rp: Replay, frozen: dict) -> dict:
    rule = RecencyRule(*frozen["recency"])
    families = tuple(frozen["chosen_families"])
    last = max(d for d, _ in rp.info.values())
    raw = {"REGISTERED_ALL_HISTORY": rp.cumulative(rp.stored, last),
           "THREE_SEASON_WINDOW": rp.cumulative(rp.games, last),
           "BASE_SEASON_ISOLATED": rp.line((), rule, last),
           "CANDIDATE": rp.line(families, rule, last)}
    raw.update({f"BASE+{f}": rp.line((f,), rule, last) for f in FAMILIES})
    cal = {k: calibrate(v, rp.info, "platt") for k, v in raw.items()}
    report: dict = {"frozen_choice": {"recency": frozen["recency"], "families": list(families)}}
    for name, season in (("test_2025_26", TEST), ("check_2026_27_not_untouched", CHECK)):
        ids = rp.part(season, *cal.values())
        days = [rp.info[i][0] for i in ids]
        y = rp.arrays(ids, cal["CANDIDATE"])[1]
        p = {k: rp.arrays(ids, v)[0] for k, v in cal.items()}
        report[name] = {
            "games": len(ids), "days": len(set(days)), "through": max(days).isoformat(),
            "coin_flip_brier": 0.25, "lines": {k: metrics(v, y) for k, v in p.items()},
            "candidate_minus_base": paired(p["CANDIDATE"], p["BASE_SEASON_ISOLATED"], y, days),
            "candidate_minus_registered": paired(p["CANDIDATE"], p["REGISTERED_ALL_HISTORY"], y, days),
            "base_minus_registered": paired(p["BASE_SEASON_ISOLATED"], p["REGISTERED_ALL_HISTORY"], y, days),
            "window_minus_registered": paired(p["THREE_SEASON_WINDOW"], p["REGISTERED_ALL_HISTORY"], y, days),
            "each_family_minus_base": {f: paired(p[f"BASE+{f}"], p["BASE_SEASON_ISOLATED"], y, days)
                                       for f in FAMILIES},
            "calibration": {k: {how: metrics(rp.arrays(ids, calibrate(raw[k], rp.info, how))[0], y)
                                for how in ("none", "platt", "ridge_platt", "isotonic")}
                            for k in ("REGISTERED_ALL_HISTORY", "CANDIDATE")},
        }
    primary = report["test_2025_26"]["candidate_minus_base"]
    report["primary_verdict"] = ("SUPPORTED" if primary["brier_diff"] <= -0.002 and primary["ci95"][1] < 0
                                 else "NOT_SUPPORTED")
    return report


def fit_through(rows: list, cutoff: date):
    """The train_specialist fit on every row dated on or before `cutoff`."""
    train = sorted((r for r in rows if r.game_date <= cutoff), key=lambda r: (r.game_date, r.game_id))
    x, y = np.asarray([r.values for r in train], float), np.asarray([r.outcome for r in train], float)
    mu, sd = x.mean(0), x.std(0)
    sd[sd < 1e-9] = 1.0
    b0, b = _fit_logistic((x - mu) / sd, y)
    return len(train), lambda r: float(_sigmoid(b0 + ((np.asarray(r.values, float) - mu) / sd) @ b))


def stage_crosscheck(rp: Replay) -> dict:
    from basketball_specialist_pipeline import disjoint_calibration_and_holdout
    from basketball_team_event_specialist import FeatureRow, train_specialist

    seasons = NBA_STD_LAST3_SEASONS.seasons
    window = [g for g in rp.games if g.season in seasons]
    production = build_pregame_features(window, "NBA")
    isolated = [FeatureRow(r.game_id, "NBA", r.game_date, 0, 0, r.base, r.outcome)
                for r in rp.strength(RECENCY_GRID[0]) if r.season in seasons]
    # 1. The unmodified production path must reproduce the stored artifact.
    model = train_specialist(production, "NBA", model_artifact_version="CROSSCHECK")
    _, holdout = disjoint_calibration_and_holdout(production, model)
    # 2. Both designs are then fitted through production's own cutoff and scored
    #    on production's own holdout, so only the feature design differs.
    cutoff = date.fromisoformat(model.train_end_date)
    held = {r.game_id for r in holdout}
    picks, arms = {}, {}
    for name, rows in (("production_w3std", production), ("season_isolated", isolated)):
        n, predict = fit_through(rows, cutoff)
        picks[name] = {r.game_id: predict(r) for r in rows if r.game_id in held}
        arms[name] = {"train_rows": n, "train_through": cutoff.isoformat()}
    drift = max(abs(picks["production_w3std"][r.game_id] - model.raw_probability(r.values)) for r in holdout)
    if drift > 1e-12:
        raise RuntimeError("CROSSCHECK_FIT_DIFFERS_FROM_TRAIN_SPECIALIST")
    ids = rp.part(TEST, *picks.values())
    p, y = rp.arrays(ids, picks["season_isolated"])
    q = rp.arrays(ids, picks["production_w3std"])[0]
    return {"post_hoc": True, "arms": arms,
            "production_reproduction": {"train_rows": model.training_row_count,
                                        "holdout_rows": model.holdout_row_count,
                                        "holdout_brier": model.holdout_brier},
            "shared_holdout": {"games": len(ids), "production_w3std": metrics(q, y), "season_isolated": metrics(p, y),
                               "isolated_minus_production": paired(p, q, y, [rp.info[i][0] for i in ids])}}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--games", type=Path, required=True)
    ap.add_argument("--box-dir", type=Path, required=True)
    ap.add_argument("--stage", choices=("dev", "test", "crosscheck"), required=True)
    ap.add_argument("--frozen", type=Path, help="dev output; read by the test stage")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    rp = Replay(args.games, args.box_dir)
    inputs = {p.name: sha(p) for p in [args.games, *sorted(args.box_dir.glob("team_box_*.csv"))]}
    if args.stage == "dev":
        body, out = {**stage_dev(rp), "inputs_sha256": inputs, "can_execute": False}, args.frozen
    elif args.stage == "crosscheck":
        body, out = {**stage_crosscheck(rp), "inputs_sha256": inputs, "can_execute": False}, args.out
    else:
        frozen = json.loads(args.frozen.read_text())
        if frozen["inputs_sha256"] != inputs:
            raise RuntimeError("INPUTS_CHANGED_SINCE_FREEZE")
        body, out = {**stage_test(rp, frozen), "frozen_sha256": sha(args.frozen),
                     "inputs_sha256": inputs, "can_execute": False}, args.out
    text = json.dumps(body, indent=1, sort_keys=True) + "\n"
    out.write_text(text)
    print(text)


if __name__ == "__main__":
    main()
