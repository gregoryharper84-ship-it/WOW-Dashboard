"""Fit and grade the NBA rolling prop challenger. See data/nba_prop_rolling_refit/PROTOCOL.md.

fit:   --boxes DIR --out DIR            (no offer is read)
grade: --boxes DIR --out DIR --offers F (F: exported snapshots, frozen model values)
"""
from __future__ import annotations

import argparse
from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import random
import sys
import unicodedata
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from v17.nba_prop_rolling_challenger import (  # noqa: E402
    FEATURES, HISTORY_GAMES, MODEL_FAMILY, RollingInputError, center_and_spread, exact_line_probability, features)
from v17.nba_scalar_fitted_candidate import COMPONENTS_BY_STAT  # noqa: E402

SEASONS = (2025, 2026, 2027)
FIT = ("2025-10-21", "2026-06-30")
TUNE = ("2026-10-20", "2026-11-30")
CHECK = ("2026-12-01", "2026-12-07")
PENALTIES = (1.0, 10.0, 100.0, 1000.0)
SEED, DRAWS = 20261230, 4000


def norm(name: str) -> str:
    text = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().casefold()
    words = "".join(ch if ch.isalnum() else " " if ch in "- " else "" for ch in text).split()
    return " ".join(w for w in words if w not in {"jr", "sr", "ii", "iii", "iv"})


def load_boxes(root: Path) -> tuple[pd.DataFrame, dict[str, str]]:
    frames, digests = [], {}
    for season in SEASONS:
        path = root / f"pb_{season}.parquet"
        digests[path.name] = sha256(path.read_bytes()).hexdigest()
        frames.append(pd.read_parquet(path, columns=[
            "game_id", "game_date", "game_date_time", "season_type", "athlete_id", "athlete_display_name",
            "minutes", "points", "rebounds", "assists", "starter"]))
    d = pd.concat(frames)
    d = d[d.season_type.isin((2, 3)) & (d.minutes.fillna(0) > 0)].copy()
    d["day"] = d.game_date.astype(str).str[:10]
    d = d.drop_duplicates(["game_id", "athlete_id"]).sort_values(["athlete_id", "game_date_time", "game_id"])
    return d, digests


def rows(d: pd.DataFrame, stat: str) -> pd.DataFrame:
    out = []
    for _pid, g in d.groupby("athlete_id", sort=True):
        total = g[list(COMPONENTS_BY_STAT[stat])].sum(axis=1).to_numpy(float)
        minutes, day, start = g.minutes.to_numpy(float), g.day.to_numpy(), g.starter.to_numpy(bool)
        for i in range(HISTORY_GAMES, len(g)):
            if start[i]:
                past = [(minutes[j], total[j]) for j in range(i - 1, i - 1 - HISTORY_GAMES, -1)]
                out.append((day[i], total[i], *features(past)))
    return pd.DataFrame(out, columns=["day", "y", *FEATURES])


def crps(draws: np.ndarray, y: float) -> float:
    s = np.sort(draws); n = len(s)
    return float(np.abs(s - y).mean() - (2 * np.arange(1, n + 1) - n - 1).dot(s) / n ** 2)


def fit_one(r: pd.DataFrame, penalty: float) -> dict:
    x, y = r[list(FEATURES)].to_numpy(float), r.y.to_numpy(float)
    m, s = x.mean(0), x.std(0); z = (x - m) / s
    beta = np.linalg.solve(z.T @ z + penalty * np.eye(z.shape[1]), z.T @ (y - y.mean()))
    coef = beta / s; b0 = float(y.mean() - coef @ m)
    mu = np.maximum(0, b0 + x @ coef)
    slope, icept = np.polyfit(mu, np.abs(y - mu) * math.sqrt(math.pi / 2), 1)
    return {"intercept": b0, "coefficients": [float(c) for c in coef], "penalty": penalty,
            "spread_intercept": float(icept), "spread_slope": float(slope), "spread_floor": 1.0}


def center(model: dict, r: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    pairs = [center_and_spread(model, x) for x in r[list(FEATURES)].to_numpy(float)]
    return np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])


def simulate(mu: float, spread: float, z: np.ndarray) -> np.ndarray:
    return np.maximum(0, np.floor(mu + spread * z + .5))


def fit(boxes: Path, out: Path) -> dict:
    d, digests = load_boxes(boxes)
    models, summary = {}, {}
    for stat in sorted(COMPONENTS_BY_STAT):
        r = rows(d, stat); block = lambda w: r[(r.day >= w[0]) & (r.day <= w[1])]
        tr, tu, ck = block(FIT), block(TUNE), block(CHECK)
        best = None
        for penalty in PENALTIES:
            model = fit_one(tr, penalty); mu, sp = center(model, tr)
            own = np.quantile((tr.y.to_numpy() - mu) / sp, (np.arange(500) + .5) / 500)
            mt, st = center(model, tu)
            score = float(np.mean([crps(simulate(a, b, own), y) for a, b, y in zip(mt, st, tu.y)]))
            if best is None or score < best[0]:
                best = (score, model)
        score, model = best
        mt, st = center(model, tu)
        z = np.quantile((tu.y.to_numpy() - mt) / st, (np.arange(1000) + .5) / 1000)
        model["standardized_residuals"] = [round(float(v), 6) for v in z]
        mc, sc = center(model, ck); draws = [simulate(a, b, z) for a, b in zip(mc, sc)]
        pit = [float(((s < y).mean() + (s <= y).mean()) / 2) for s, y in zip(draws, ck.y)]
        summary[stat] = {"fit_n": len(tr), "tune_n": len(tu), "check_n": len(ck), "penalty": model["penalty"],
                         "tune_crps": score, "check_crps": float(np.mean([crps(s, y) for s, y in zip(draws, ck.y)])),
                         "check_crps_mean10": float(np.mean([crps(simulate(a, b, z), y) for a, b, y in
                                                             zip(ck.mean10, sc, ck.y)])),
                         "check_bias": float(mc.mean() - ck.y.mean()),
                         "check_pit_deciles": np.histogram(pit, bins=10, range=(0, 1))[0].tolist()}
        models[stat] = model
    artifact = {"model_family": MODEL_FAMILY, "features": list(FEATURES), "models": models,
                "blocks": {"fit": FIT, "tune": TUNE, "check": CHECK}, "source_sha256": digests,
                "certification_status": "CANDIDATE_ONLY", "probability_publishable": False, "can_execute": False}
    out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(artifact, sort_keys=True, separators=(",", ":")) + "\n"
    (out / "artifact.json").write_text(text)
    report = {"artifact_sha256": sha256(text.encode()).hexdigest(), "source_sha256": digests, "blocks_summary": summary}
    (out / "fit_report.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    return report


def novig(over, under):
    def implied(p):
        p = float(p); return 100 / (p + 100) if p > 0 else -p / (100 - p)
    try:
        a, b = implied(over), implied(under)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return a / (a + b) if .9 < a + b < 1.35 else None


def score(g: list[dict], names: tuple[str, ...]) -> dict:
    y = [float(r["actual"] > r["line"]) for r in g]
    out = {"n": len(g), "games": len({r["event_id"] for r in g}), "more_rate": float(np.mean(y))}
    for k in names:
        p = [r[k] for r in g]; hi = [(v >= .5) == bool(b) for v, b in zip(p, y) if max(v, 1 - v) >= .7]
        out[k] = {"brier": float(np.mean([(v - b) ** 2 for v, b in zip(p, y)])), "mean_p": float(np.mean(p)),
                  "favorite_won": sum((v >= .5) == bool(b) for v, b in zip(p, y)), "p70_won": sum(hi), "p70_n": len(hi)}
    def interval(a, b):
        ev: dict[str, list[float]] = {}
        for r, t in zip(g, y):
            q = .5 if b is None else r[b]
            ev.setdefault(r["event_id"], []).append((r[a] - t) ** 2 - (q - t) ** 2)
        rng, games = random.Random(SEED), list(ev.values()); vals = []
        for _ in range(DRAWS):
            pick = [v for _g in games for v in rng.choice(games)]; vals.append(sum(pick) / len(pick))
        vals.sort(); return [vals[int(.025 * DRAWS)], vals[int(.975 * DRAWS) - 1]]
    out["challenger_minus_coin"] = interval("challenger", None)
    for k in names:
        if k != "challenger":
            out[f"challenger_minus_{k}"] = interval("challenger", k)
    return out


def grade(boxes: Path, out: Path, offers: Path) -> dict:
    d, _ = load_boxes(boxes); artifact = json.loads((out / "artifact.json").read_text())
    d["name"] = d.athlete_display_name.map(norm)
    actual: dict[tuple[str, str], list] = {}
    for r in d[d.day >= "2026-12-01"].itertuples():
        actual.setdefault((r.name, r.day), []).append(r)
    data = json.loads(offers.read_text()); held: dict[str, int] = {}; kept = []; agree = [0, 0]
    for o in data:
        day = datetime.fromisoformat(o["tip"]).astimezone(ZoneInfo("America/New_York")).date().isoformat()
        hit = actual.get((norm(o["player"]), day), [])
        reason = None
        if len(hit) != 1: reason = "NO_UNIQUE_FINAL"
        elif not bool(hit[0].starter): reason = "DID_NOT_START"
        else:
            try:
                p = exact_line_probability(artifact, box_score_log=o["box"], stat_type=o["stat_type"], line=o["line"])
            except (RollingInputError, ValueError) as exc:
                reason = str(exc)
        if reason:
            held[reason] = held.get(reason, 0) + 1; continue
        total = float(sum(getattr(hit[0], c) for c in COMPONENTS_BY_STAT[o["stat_type"]]))
        if o.get("known_actual") is not None:
            agree[0] += float(o["known_actual"]) == total; agree[1] += 1
        kept.append({**o, "actual": total, "line": float(o["line"]), "mean": p["mean"],
                     "challenger": p["P(MORE)"] / (1 - p["P(PUSH)"]), "book": novig(o.get("over"), o.get("under"))})
    last: dict[tuple, dict] = {}
    for o in sorted(kept, key=lambda r: (r["captured_at"], r["id"])):
        if o["actual"] != o["line"]:
            last[(o["event_id"], norm(o["player"]), o["stat_type"])] = o
    P = list(last.values()); pra = [r for r in P if r["stat_type"] == "PRA"]; pts = [r for r in P if r["stat_type"] == "POINTS"]
    names = ("frozen", "challenger")
    res = {"offers": len(data), "graded": len(kept), "held": held, "actuals_agree": agree,
           "primary_pra": score(pra, names), "points": score(pts, names)}
    new = [r for r in pra if r.get("known_actual") is None]
    if new: res["pra_not_seen_before"] = score(new, names)
    priced = [r for r in pra if r["book"] is not None]
    if priced: res["pra_with_two_sided_price"] = score(priced, (*names, "book"))
    a = res["primary_pra"]; rules = {
        "beats_frozen": a["challenger_minus_frozen"][1] < 0, "below_coin_flip": a["challenger"]["brier"] < .25,
        "bias_within_0.04": abs(a["challenger"]["mean_p"] - a["more_rate"]) <= .04}
    res.update(rules=rules, verdict="SUPPORTED_FOR_FORWARD_SHADOW" if all(rules.values()) else "NOT_SUPPORTED",
               offers_sha256=sha256(offers.read_bytes()).hexdigest(), can_execute=False)
    (out / "graded_report.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("mode", choices=("fit", "grade"))
    ap.add_argument("--boxes", type=Path, required=True); ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--offers", type=Path); a = ap.parse_args()
    print(json.dumps(fit(a.boxes, a.out) if a.mode == "fit" else grade(a.boxes, a.out, a.offers), indent=1))
