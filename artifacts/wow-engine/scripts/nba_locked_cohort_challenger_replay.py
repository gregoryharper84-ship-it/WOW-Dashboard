"""NBA moneyline locked-cohort replay: incumbent vs season-isolated challenger.

Class C challenger evidence (#1950). Research output only: no artifact,
calibrator, database write, registry change, promotion or publication.
can_execute=False.

Inputs: SportsDataverse/ESPN NBA schedule release files
`nba_schedule_{2020..2027}.csv` from
https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/espn_nba_schedules
(owner approved training use, 2026-12-03). Rows go through the production
normalizer `normalize_sportsdataverse_game` (regular season only, espn-* ids).

Split by season, never by row:
  history only : 2020
  train        : 2021-2025
  calibration  : 2026 (Platt fit only)
  LOCKED eval  : 2027 through --cutoff. Its manifest is hashed and written before
                 any fit, and the fit asserts no locked game is in train or
                 calibration.

Usage:
  python scripts/nba_locked_cohort_challenger_replay.py --data-dir DIR --out DIR [--cutoff 2026-12-01]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from basketball_event_hydration_runtime import normalize_sportsdataverse_game  # noqa: E402
from basketball_team_event_specialist import (  # noqa: E402
    TrainingGame,
    _fit_logistic,
    _sigmoid,
    build_pregame_features,
)
from calibration import _fit_platt_1d  # noqa: E402
from nba_season_isolated_features import build_season_isolated_features  # noqa: E402

can_execute = False
TRAIN = frozenset({2021, 2022, 2023, 2024, 2025})
CAL = frozenset({2026})
LOCK = frozenset({2027})
SEASON_FILES = range(2020, 2028)
BOOTSTRAP_SEED = 20261203
BOOTSTRAP_DRAWS = 5000


def load_games(data_dir: Path, cutoff: date) -> list[TrainingGame]:
    import csv

    observed = datetime.now(timezone.utc).isoformat()
    games: list[TrainingGame] = []
    seen: set[str] = set()
    for year in SEASON_FILES:
        path = data_dir / f"nba_schedule_{year}.csv"
        with path.open(newline="", encoding="utf-8") as fh:
            for raw in csv.DictReader(fh):
                raw = {k: ("" if v is None else v) for k, v in raw.items()}
                raw["_wow_source_observed_at"] = observed
                row = normalize_sportsdataverse_game(raw, "NBA", observed, source_release_year=year)
                if row is None or row["game_id"] in seen:
                    continue
                game_date = date.fromisoformat(row["game_date"])
                if game_date > cutoff:
                    continue
                seen.add(row["game_id"])
                games.append(TrainingGame(
                    game_id=row["game_id"], sport="NBA", season=int(row["season"]), game_date=game_date,
                    home_team_id=row["home_team_id"], away_team_id=row["away_team_id"],
                    home_score=int(row["home_score"]), away_score=int(row["away_score"]),
                    source_provider="SPORTSDATAVERSE_ESPN"))
    return games


def lock_manifest(games: list[TrainingGame]) -> tuple[list[TrainingGame], str, str]:
    locked = sorted((g for g in games if g.season in LOCK), key=lambda g: g.game_id)
    body = [{"game_id": g.game_id, "game_date": g.game_date.isoformat(), "home": g.home_team_id,
             "away": g.away_team_id, "home_win": int(g.home_win)} for g in locked]
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return locked, hashlib.sha256(text.encode()).hexdigest(), text


def _as_rows(features, season_of):
    return [(f.game_id, season_of[f.game_id], f.game_date, tuple(f.values), int(f.outcome)) for f in features]


def metrics(p: np.ndarray, y: np.ndarray) -> dict:
    p = np.clip(p, 1e-9, 1 - 1e-9)
    bins = np.minimum((p * 10).astype(int), 9)
    ece = sum(abs(p[bins == b].mean() - y[bins == b].mean()) * (bins == b).sum()
              for b in range(10) if (bins == b).any()) / len(p)
    return {"n": int(len(p)), "brier": round(float(np.mean((p - y) ** 2)), 6),
            "log_loss": round(float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))), 6),
            "ece": round(float(ece), 6), "accuracy": round(float(np.mean((p >= 0.5) == y)), 6),
            "bias": round(float(np.mean(p - y)), 6)}


def fit_eval(rows, locked_ids: set[str]):
    tr = [r for r in rows if r[1] in TRAIN]
    ca = [r for r in rows if r[1] in CAL]
    ev = [r for r in rows if r[1] in LOCK]
    if ({r[0] for r in tr} | {r[0] for r in ca}) & locked_ids:
        raise RuntimeError("LOCKED_COHORT_LEAKED_INTO_FIT")
    if not (max(r[2] for r in tr) < min(r[2] for r in ca) and max(r[2] for r in ca) < min(r[2] for r in ev)):
        raise RuntimeError("SPLIT_DATES_NOT_ORDERED")

    def X(rs):
        return np.asarray([r[3] for r in rs], float)

    def Y(rs):
        return np.asarray([r[4] for r in rs], float)

    xt = X(tr)
    mu = xt.mean(0)
    sd = xt.std(0)
    sd[sd < 1e-9] = 1.0
    b0, b = _fit_logistic((xt - mu) / sd, Y(tr))

    def raw(rs):
        return _sigmoid(b0 + ((X(rs) - mu) / sd) @ b)

    a, s = _fit_platt_1d(raw(ca), Y(ca))

    def cal(rs):
        q = np.clip(raw(rs), 1e-9, 1 - 1e-9)
        return _sigmoid(a + s * np.log(q / (1 - q)))

    model = {"intercept": float(b0), "coef": [float(v) for v in b], "mu": [float(v) for v in mu],
             "sd": [float(v) for v in sd], "platt_a": float(a), "platt_b": float(s)}
    result = {"rows": {"train": len(tr), "calibration": len(ca), "locked_eval": len(ev)},
              "model_sha256": hashlib.sha256(json.dumps(model, sort_keys=True).encode()).hexdigest(),
              "calibration_season": metrics(cal(ca), Y(ca)),
              "locked_eval_raw": metrics(raw(ev), Y(ev)), "locked_eval_calibrated": metrics(cal(ev), Y(ev))}
    return result, {r[0]: (p, y) for r, p, y in zip(ev, cal(ev), Y(ev))}


def run(data_dir: Path, out: Path, cutoff: date) -> str:
    out.mkdir(parents=True, exist_ok=True)
    games = load_games(data_dir, cutoff)
    locked, lock_sha, lock_text = lock_manifest(games)
    (out / "locked_cohort_2026_27.json").write_text(lock_text)
    (out / "locked_cohort_2026_27.sha256").write_text(lock_sha + "\n")
    locked_ids = {g.game_id for g in locked}
    season_of = {g.game_id: g.season for g in games}
    inc, inc_pred = fit_eval(_as_rows(build_pregame_features(games, "NBA"), season_of), locked_ids)
    ch, ch_pred = fit_eval(_as_rows(build_season_isolated_features(games, "NBA"), season_of), locked_ids)
    common = sorted(set(inc_pred) & set(ch_pred))
    pi = np.array([inc_pred[g][0] for g in common])
    pc = np.array([ch_pred[g][0] for g in common])
    y = np.array([inc_pred[g][1] for g in common])
    d = (pc - y) ** 2 - (pi - y) ** 2
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    boots = np.array([d[rng.integers(0, len(d), len(d))].mean() for _ in range(BOOTSTRAP_DRAWS)])
    report = {
        "locked_cohort": {"games": len(locked), "sha256": lock_sha, "through": cutoff.isoformat()},
        "incumbent_design": inc, "challenger_season_isolated_k10": ch,
        "paired_on_common_locked_rows": {
            "n": len(common), "incumbent": metrics(pi, y), "challenger": metrics(pc, y),
            "brier_diff_challenger_minus_incumbent": round(float(d.mean()), 6),
            "brier_diff_95ci": [round(float(np.percentile(boots, 2.5)), 6),
                                round(float(np.percentile(boots, 97.5)), 6)],
            "p_challenger_not_better": round(float(np.mean(boots >= 0)), 4)},
        "can_execute": False,
    }
    text = json.dumps(report, indent=1, sort_keys=True)
    (out / "challenger_report.json").write_text(text)
    return text


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cutoff", type=date.fromisoformat, default=date(2026, 12, 1))
    args = ap.parse_args(argv)
    text = run(args.data_dir, args.out, args.cutoff)
    print(text)
    print("REPORT_SHA256", hashlib.sha256(text.encode()).hexdigest())


if __name__ == "__main__":
    main()
