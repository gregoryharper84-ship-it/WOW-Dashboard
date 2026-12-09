"""Locked-cohort replay of the NBA fit-corpus window through the production trainer.

Class C challenger evidence (#1950). Research output only: no database write,
artifact or calibrator row, registry change, promotion or publication.
can_execute=False.

Inputs: SportsDataverse/ESPN NBA schedule release files nba_schedule_{2020..2027}.csv
(https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/espn_nba_schedules).

Stored-corpus emulation: wow_nba_training_games has no season_type and, before
#3012, admitted every completed non-preseason game. This replay rebuilds those
rows with the production normalizer while ignoring season_type and
type_abbreviation (the pre-#3012 admission), except that stored 2020-2022 rows
hold no play-in games. --fingerprint prints a per-season
md5 over (bare id, game_date, home_score, away_score) to compare with the
stored table:

  select season, count(*), md5(string_agg(regexp_replace(game_id,'^espn-','')
    ||'|'||game_date::text||'|'||home_score||'|'||away_score, ','
    order by regexp_replace(game_id,'^espn-','')::bigint))
  from wow_nba_training_games where settled and season <= 2026
  group by season order by season;

Locked cohort: 2026-27 (season 2027) regular-season games through --cutoff,
admitted by the current production normalizer; manifest hashed exactly as in
scripts/nba_locked_cohort_challenger_replay.py (#3011). Locked games are never fit
rows in any arm.

Arms (each runs the production path: build_pregame_features, train_specialist,
disjoint_calibration_and_holdout, _walk_forward_raw, phase_b_platt):
  A0 status quo : every emulated stored row, seasons 2020-2026
  A1 window only: emulated stored rows, seasons 2024-2026 (contaminated)
  A2 this PR    : apply_fit_corpus_regime(stored rows, NBA_STD_LAST3_SEASONS)
Locked-game features use the arm's own corpus as history (regime-matched).
A2_skew scores the A2 artifact with A0-history features, i.e. today's default
forward-feature corpus, to size the train/serve mismatch a promotion must avoid.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from basketball_event_hydration_runtime import (
    normalize_sportsdataverse_game,
)
from basketball_specialist_pipeline import (
    _walk_forward_raw,
    disjoint_calibration_and_holdout,
    evaluate_untouched_calibrated_holdout,
)
from basketball_team_event_specialist import (
    TrainingGame,
    _sigmoid,
    build_pregame_features,
    train_specialist,
)
from calibration import phase_b_platt
from nba_fit_corpus_window import (
    NBA_STD_LAST3_SEASONS,
    apply_fit_corpus_regime,
    bare_event_id,
)

can_execute = False
SEASONS = range(2020, 2027)
LOCK_SEASON = 2027
BOOTSTRAP_SEED = 20261203
BOOTSTRAP_DRAWS = 5000


def _game(row: dict) -> TrainingGame:
    return TrainingGame(
        game_id=row["game_id"], sport="NBA", season=int(row["season"]),
        game_date=date.fromisoformat(row["game_date"]),
        home_team_id=row["home_team_id"], away_team_id=row["away_team_id"],
        home_score=int(row["home_score"]), away_score=int(row["away_score"]),
        source_provider="SPORTSDATAVERSE_ESPN")


def load(data_dir: Path, cutoff: date) -> tuple[list[TrainingGame], list[TrainingGame]]:
    observed = datetime.now(UTC).isoformat()
    stored: list[TrainingGame] = []
    locked: list[TrainingGame] = []
    seen: set[str] = set()
    for year in [*SEASONS, LOCK_SEASON]:
        with (data_dir / f"nba_schedule_{year}.csv").open(newline="", encoding="utf-8") as fh:
            for raw in csv.DictReader(fh):
                raw = {k: ("" if v is None else v) for k, v in raw.items()}
                raw["_wow_source_observed_at"] = observed
                if year == LOCK_SEASON:
                    row = normalize_sportsdataverse_game(raw, "NBA", observed, source_release_year=year)
                else:  # pre-#3012 admission: no season_type / type_abbreviation filter
                    if year <= 2022 and str(raw.get("season_type")).strip() == "5":
                        continue  # stored 2020-2022 rows hold no play-in games (fingerprint-checked)
                    raw.pop("season_type", None)
                    raw.pop("type_abbreviation", None)
                    row = normalize_sportsdataverse_game(raw, "NBA", observed, source_release_year=year)
                if row is None or row["game_id"] in seen or int(row["season"]) != year:
                    continue
                if date.fromisoformat(row["game_date"]) > cutoff:
                    continue
                seen.add(row["game_id"])
                (locked if year == LOCK_SEASON else stored).append(_game(row))
    return stored, locked


def fingerprint(games: list[TrainingGame]) -> dict[str, list]:
    out = {}
    for season in sorted({g.season for g in games}):
        rows = sorted((g for g in games if g.season == season), key=lambda g: int(bare_event_id(g.game_id)))
        text = ",".join(f"{bare_event_id(g.game_id)}|{g.game_date.isoformat()}|{g.home_score}|{g.away_score}"
                        for g in rows)
        out[str(season)] = [len(rows), hashlib.md5(text.encode()).hexdigest()]
    return out


def lock_manifest(locked: list[TrainingGame]) -> str:
    body = [{"game_id": g.game_id, "game_date": g.game_date.isoformat(), "home": g.home_team_id,
             "away": g.away_team_id, "home_win": int(g.home_win)} for g in sorted(locked, key=lambda g: g.game_id)]
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def metrics(p: np.ndarray, y: np.ndarray) -> dict:
    p = np.clip(p, 1e-9, 1 - 1e-9)
    bins = np.minimum((p * 10).astype(int), 9)
    ece = sum(abs(p[bins == b].mean() - y[bins == b].mean()) * (bins == b).sum()
              for b in range(10) if (bins == b).any()) / len(p)
    return {"n": len(p), "brier": round(float(np.mean((p - y) ** 2)), 6),
            "log_loss": round(float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))), 6),
            "ece": round(float(ece), 6), "accuracy": round(float(np.mean((p >= 0.5) == y)), 6)}


def production_fit(fit_games: list[TrainingGame]) -> dict:
    features = build_pregame_features(fit_games, "NBA")
    artifact = train_specialist(features, "NBA", model_artifact_version="REPLAY_ONLY")
    calib_train, holdout = disjoint_calibration_and_holdout(features, artifact)
    raw, outcomes, folds, stamps = _walk_forward_raw(calib_train)
    fit = phase_b_platt(raw, outcomes, folds, stamps)
    return {"artifact": artifact, "coef": fit.coefficients, "summary": {
        "fit_rows": len(fit_games), "feature_rows": len(features),
        "seasons": sorted({g.season for g in fit_games}),
        "train_rows": artifact.training_row_count, "train_span": [artifact.train_start_date, artifact.train_end_date],
        "holdout_rows": artifact.holdout_row_count, "walk_forward_rows": len(raw),
        "walk_forward_min_required": 150 + 200,
        "calibration_status": fit.result.calibration_status if fit.result is not None else None,
        "internal_holdout_calibrated_brier": round(
            evaluate_untouched_calibrated_holdout(artifact, holdout, fit.coefficients)["calibrated_brier"], 6),
        "platt": [round(float(fit.coefficients.a), 6), round(float(fit.coefficients.b), 6)]}}


def score_locked(model: dict, history: list[TrainingGame], locked: list[TrainingGame]) -> dict[str, tuple]:
    ids = {g.game_id for g in locked}
    feats = [f for f in build_pregame_features(history + locked, "NBA") if f.game_id in ids]
    out = {}
    a, b = float(model["coef"].a), float(model["coef"].b)
    for f in feats:
        q = float(np.clip(model["artifact"].raw_probability(f.values), 1e-12, 1 - 1e-12))
        out[f.game_id] = (float(_sigmoid(a + b * np.log(q / (1 - q)))), int(f.outcome))
    return out


def paired(new: dict, base: dict) -> dict:
    common = sorted(set(new) & set(base))
    y = np.array([base[g][1] for g in common], float)
    d = (np.array([new[g][0] for g in common]) - y) ** 2 - (np.array([base[g][0] for g in common]) - y) ** 2
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    boots = np.array([d[rng.integers(0, len(d), len(d))].mean() for _ in range(BOOTSTRAP_DRAWS)])
    return {"n": len(common), "brier_diff": round(float(d.mean()), 6),
            "ci95": [round(float(np.percentile(boots, 2.5)), 6), round(float(np.percentile(boots, 97.5)), 6)]}


def run(data_dir: Path, cutoff: date) -> dict:
    stored, locked = load(data_dir, cutoff)
    if {g.game_id for g in stored} & {g.game_id for g in locked}:
        raise RuntimeError("LOCKED_COHORT_LEAKED_INTO_FIT")
    corpora = {
        "A0_status_quo_all_stored_2020_2026": stored,
        "A1_window_only_2024_2026_contaminated": [g for g in stored if g.season in NBA_STD_LAST3_SEASONS.seasons],
        "A2_this_pr_" + NBA_STD_LAST3_SEASONS.tag: apply_fit_corpus_regime(stored, NBA_STD_LAST3_SEASONS),
    }
    models = {name: production_fit(games) for name, games in corpora.items()}
    preds = {name: score_locked(models[name], corpora[name], locked) for name in corpora}
    a0, a1, a2 = list(corpora)
    preds["A2_skew_scored_with_A0_history_features"] = score_locked(models[a2], stored, locked)

    def table(name):
        p = np.array([v[0] for v in preds[name].values()])
        y = np.array([v[1] for v in preds[name].values()], float)
        return metrics(p, y)

    return {
        "locked_cohort": {"season": LOCK_SEASON, "games": len(locked), "through": cutoff.isoformat(),
                          "sha256": lock_manifest(locked)},
        "stored_corpus_fingerprint": fingerprint(stored),
        "arms": {name: models[name]["summary"] for name in corpora},
        "locked_eval_calibrated": {name: table(name) for name in preds},
        "paired_brier_diffs": {
            "A2_minus_A0": paired(preds[a2], preds[a0]),
            "A2_minus_A1": paired(preds[a2], preds[a1]),
            "A1_minus_A0": paired(preds[a1], preds[a0]),
            "A2skew_minus_A2": paired(preds["A2_skew_scored_with_A0_history_features"], preds[a2]),
        },
        "bootstrap": {"seed": BOOTSTRAP_SEED, "draws": BOOTSTRAP_DRAWS},
        "can_execute": False,
    }


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--cutoff", type=date.fromisoformat, default=date(2026, 12, 1))
    ap.add_argument("--fingerprint", action="store_true")
    args = ap.parse_args(argv)
    if args.fingerprint:
        print(json.dumps(fingerprint(load(args.data_dir, args.cutoff)[0]), indent=1))
        return
    text = json.dumps(run(args.data_dir, args.cutoff), indent=1, sort_keys=True)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "nba_fit_window_locked_replay.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    print("REPORT_SHA256", hashlib.sha256(text.encode()).hexdigest())


if __name__ == "__main__":
    main()
