"""Run the real NBA fit path in memory under both designs (Class C, #1950).

For W3STD (the previous daily design) and W3RESET (season-reset form): fit with
`fit_and_persist`, link, run the certification replay, then score every 2026-27
final through the forward-capture feature path. Nothing touches a database and
nothing is promoted. can_execute=False.

The 2026-27 games are NOT untouched: #3011 and #3306 already used most of them.
Design evidence is in #3306. This checks that the shipped code delivers it.

Usage: python scripts/nba_season_reset_fit_replay.py --games CSV --out JSON
CSV: the wow_nba_training_games export described in #3306 (header
game_id,season,game_date,home,away,hs,as,tip,created).
"""
from __future__ import annotations

import argparse
import copy
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

import basketball_specialist_pipeline as pipeline  # noqa: E402
from nba_fit_corpus_window import NBA_SEASON_RESET_LAST3_SEASONS, NBA_STD_LAST3_SEASONS  # noqa: E402
from v17 import nba_candidate_binding_producer as producer  # noqa: E402
from v17 import nba_candidate_forward_shadow as shadow  # noqa: E402
from v17.nba_team_event_certification_replay import _training_game, run_nba_team_event_certification_replay  # noqa: E402

can_execute = False
ARTIFACTS, CALIBRATORS = shadow.ARTIFACT_TABLE, shadow.CALIBRATOR_TABLE
IDS = {ARTIFACTS: ("artifact_id", "22222222-2222-4222-8222-222222222222"),
       CALIBRATORS: ("calibrator_id", "11111111-1111-4111-8111-111111111111")}
SEED, DRAWS = 20261221, 5000


class MemoryDb:
    """Just enough of the Supabase client for the fit, link and replay calls."""

    def __init__(self, tables):
        self.tables = tables

    def table(self, name):
        return _Query(self.tables.setdefault(name, []), name)


class _Query:
    def __init__(self, rows, name):
        self.rows, self.name, self.keep, self.new, self.patch = rows, name, [], None, None
        self.sorts, self.window = [], slice(None)

    def select(self, *_a, **_k): return self
    def eq(self, key, value): self.keep.append((key, value)); return self
    def order(self, key, desc=False): self.sorts.append((key, desc)); return self
    def limit(self, n): self.window = slice(n); return self
    def range(self, a, b): self.window = slice(a, b + 1); return self
    def insert(self, row): self.new = copy.deepcopy(dict(row)); return self
    def update(self, patch): self.patch = dict(patch); return self

    def execute(self):
        if self.new is not None:
            key, value = IDS.get(self.name, ("id", "x"))
            self.rows.append({key: value, "calibrator_id": None, "ordered_corpus_manifest_sha256": None,
                              "certified_at": None, "created_at": "2026-12-21T00:00:00+00:00",
                              **self.new, key: value})
            return SimpleNamespace(data=[self.rows[-1]])
        found = [r for r in self.rows if all(r.get(k) == v for k, v in self.keep)]
        for key, desc in reversed(self.sorts):
            found.sort(key=lambda r: str(r.get(key) or ""), reverse=desc)
        found = found[self.window]
        for row in found if self.patch else ():
            row.update(self.patch)
        return SimpleNamespace(data=copy.deepcopy(found) if self.name in IDS else found)


def load_rows(path: Path) -> list[dict]:
    rows = []
    with path.open(newline="") as fh:
        for r in csv.DictReader(fh):
            hs, away = int(r["hs"]), int(r["as"])
            rows.append({
                "game_id": r["game_id"], "settled": True, "season": int(r["season"]), "game_date": r["game_date"],
                "scheduled_start_utc": f"{r['tip']}:00+00:00" if r["tip"] else None,
                "home_team_id": r["home"], "away_team_id": r["away"], "home_score": hs, "away_score": away,
                "home_win": hs > away, "source_provider": "SPORTSDATAVERSE_ESPN", "source_endpoint": "export",
                "source_retrieved_at": "2026-12-21T16:24:00+00:00",
                "source_payload_sha256": hashlib.sha256(r["game_id"].encode()).hexdigest()})
    return rows


def run_design(regime, rows: list[dict]) -> tuple[dict, dict[str, float]]:
    pipeline.FIT_CORPUS_REGIMES["NBA"] = regime
    features = [{"game_id": r["game_id"], "as_of": f"{r['game_date']}T00:00:00+00:00"} for r in rows]
    db = MemoryDb({"wow_nba_training_games": rows, "wow_nba_pregame_feature_rows": features})
    fit = pipeline.fit_and_persist("NBA", client=db, provenance_complete=True)
    version = fit["model_artifact_version"]
    link = producer.persist_candidate_corpus_binding(db, version)
    payload = producer.build_candidate_binding_payload(db, version)
    replay = run_nba_team_event_certification_replay(db, candidate_binding=payload["binding"])
    db.tables[shadow.CERTIFICATION_TABLE] = [{
        "sport": "NBA", "capability_status": "SHADOW", "model_artifact_version": version,
        "calibrator_version": fit["calibrator_version"]}]
    candidate = shadow.load_candidate(db)
    window = pipeline.load_games(db, "NBA", regime)
    current = [_training_game(r) for r in rows if r["season"] == 2027]
    picks = {}
    for g in current:
        event = {"official_event_id": g.game_id, "event_game_date": g.game_date,
                 "home_team_id": g.home_team_id, "away_team_id": g.away_team_id,
                 "event_start_time_utc": datetime(g.game_date.year, g.game_date.month, g.game_date.day, 23,
                                                  tzinfo=timezone.utc)}
        others = [o for o in current if o.game_id != g.game_id]
        values = shadow._event_feature_values([*window, *others], event, regime)
        if values is not None:
            picks[g.game_id] = shadow.score(candidate, values)[1]
    return {
        "tag": regime.tag, "corpus_rows": fit["corpus_rows"], "feature_rows": fit["feature_rows"],
        "training_rows": fit["calibration_training_rows"],
        "own_holdout": {k: fit["untouched_holdout_evidence"][k]
                        for k in ("holdout_rows", "holdout_start_date", "holdout_end_date", "calibrated_brier")},
        "persisted_status": fit["persisted_status"], "link_status": link["status"],
        "numerical_replay_status": replay["numerical_replay_status"], "replay_blockers": replay["blockers"],
        "probability_publishable": replay["probability_publishable"], "can_execute": replay["can_execute"],
    }, picks


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--games", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    rows = load_rows(args.games)
    old, p_old = run_design(NBA_STD_LAST3_SEASONS, rows)
    new, p_new = run_design(NBA_SEASON_RESET_LAST3_SEASONS, rows)
    outcome = {r["game_id"]: (r["game_date"], float(r["home_win"])) for r in rows}
    ids = sorted(set(p_old) & set(p_new))
    y = np.array([outcome[i][1] for i in ids])
    a, b = np.array([p_old[i] for i in ids]), np.array([p_new[i] for i in ids])
    d = (b - y) ** 2 - (a - y) ** 2
    _, day = np.unique([outcome[i][0] for i in ids], return_inverse=True)
    total, count = np.bincount(day, weights=d), np.bincount(day)
    draw = np.random.default_rng(SEED).integers(0, len(total), (DRAWS, len(total)))
    boot = total[draw].sum(1) / count[draw].sum(1)

    def summary(p):
        return {"brier": round(float(np.mean((p - y) ** 2)), 5),
                "accuracy": round(float(np.mean((p >= 0.5) == y)), 4), "bias_home": round(float(np.mean(p - y)), 4)}

    report = {
        "previous_design": old, "season_reset_design": new,
        "season_2026_27_not_untouched": {
            "games": len(ids), "days": len(total), "through": max(outcome[i][0] for i in ids),
            "previous_design": summary(a), "season_reset_design": summary(b),
            "brier_diff": round(float(d.mean()), 5),
            "ci95": [round(float(v), 5) for v in np.percentile(boot, [2.5, 97.5])]},
        "games_csv_sha256": hashlib.sha256(args.games.read_bytes()).hexdigest(), "can_execute": False,
    }
    args.out.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    print(args.out.read_text())


if __name__ == "__main__":
    main()
