"""Develop, fit and grade the NBA POINTS opportunity-first challenger (#1988).

See data/nba_opportunity_points/PROTOCOL.md.
develop: 2024-25 and 2025-26 only; chooses the ridge penalty.
fit:     freezes artifact.json; reads nothing after TUNE.
holdout: runs the retrospective check once on HOLDOUT.
offers:  offer-level table on stored real lines (used offers, descriptive).
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import sys

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from nba_opportunity_points_features import KINDS, build, load  # noqa: E402
from v17 import nba_opportunity_points_challenger as model  # noqa: E402

OUT = HERE.parent / "data" / "nba_opportunity_points"
DEV_FIT, DEV_TUNE, DEV_CHECK = ("2024-10-22", "2025-06-30"), ("2025-10-21", "2025-11-30"), ("2025-12-01", "2026-04-12")
FIT, TUNE, HOLDOUT = ("2024-10-22", "2026-06-30"), ("2026-10-20", "2026-11-30"), ("2026-12-01", "2026-12-30")
PENALTIES = (10.0, 100.0, 1000.0, 5000.0)
BOOT, SEED = 4000, 20261231
F = list(model.FEATURES)


def block(r, w):
    return r[(r.day >= w[0]) & (r.day <= w[1])]


def ridge(x, y, w, penalty, keep):
    use = np.array([f in keep for f in F])
    m = np.average(x, axis=0, weights=w); s = np.sqrt(np.average((x - m) ** 2, axis=0, weights=w)); s[s == 0] = 1
    z = ((x - m) / s)[:, use]; my = np.average(y, weights=w); wn = w / w.mean()
    beta = np.zeros(len(F))
    beta[use] = np.linalg.solve((z * wn[:, None]).T @ z + penalty * np.eye(z.shape[1]), (z * wn[:, None]).T @ (y - my))
    coef = beta / s
    return {"intercept": float(my - coef @ m), "coefficients": [float(c) for c in coef]}


def fit_model(tr, tu, penalty, drop=()):
    keep = {f for g, names in model.GROUPS.items() if g not in drop for f in names}
    x, one = tr[F].to_numpy(float), np.ones(len(tr))
    a = {"minutes": ridge(x, tr.minutes.to_numpy(float), one, penalty, keep), "rate": {}, "conversion": {}, "scale": 1.0}
    for k in KINDS:
        att, made = tr["fta" if k == "ft" else f"{k}a"].to_numpy(float), tr["ftm" if k == "ft" else f"{k}m"].to_numpy(float)
        a["rate"][k] = ridge(x, att / tr.minutes.to_numpy(float), tr.minutes.to_numpy(float), penalty, keep)
        hit = att > 0
        a["conversion"][k] = ridge(x[hit], made[hit] / att[hit], att[hit], penalty, keep)
    # Spread, over-dispersion, residual shape and one scale factor come from the later TUNE block.
    e = model.expected(a, tu[F].to_numpy(float)); mins = tu.minutes.to_numpy(float)
    slope, icept = np.polyfit(e["minutes"], np.abs(mins - e["minutes"]) * math.sqrt(math.pi / 2), 1)
    spread = np.maximum(2.0, icept + slope * e["minutes"])
    a["minutes_spread"] = [float(icept), float(slope)]
    a["minutes_residuals"] = [round(float(v), 6) for v in np.quantile((mins - e["minutes"]) / spread, (np.arange(500) + .5) / 500)]
    lam = {k: mins * e[f"rate_{k}"] for k in KINDS}
    att = {k: tu["fta" if k == "ft" else f"{k}a"].to_numpy(float) for k in KINDS}
    cross = [((att[p] - lam[p]) * (att[q] - lam[q])).sum() / (lam[p] * lam[q]).sum() for p, q in (("fg2", "fg3"), ("fg2", "ft"), ("fg3", "ft"))]
    shared = max(0.0, float(np.mean(cross)))
    a["shared_variance"] = shared
    a["own_variance"] = {k: max(0.0, float((((att[k] - lam[k]) ** 2 - lam[k]).sum() / (lam[k] ** 2).sum() - shared) / (1 + shared))) for k in KINDS}
    a["scale"] = float(tu.y.mean() / e["mean"].mean())
    return {**a, "model_family": model.MODEL_FAMILY, "features": F, "penalty": penalty, "dropped": list(drop),
            "certification_status": "CANDIDATE_ONLY", "probability_publishable": False, "can_execute": False}


def bench_features(r):
    """Inputs of the #3423 POINTS model, rebuilt from the same prior games."""
    return r[["b_mean3", "b_mean5", "b_mean10", "min3", "min10", "b_rate", "b_sd10"]].to_numpy(float)


def add_bench(r, d):
    p = d[d.minutes.fillna(0) > 0].sort_values(["athlete_id", "day", "game_id"])
    q = p.groupby("athlete_id")
    pts, mins = q.points, q.minutes
    roll = lambda g, n, how: getattr(g.transform(lambda s: getattr(s.shift(1).rolling(n), how)(**({"ddof": 0} if how == "std" else {}))), "values")
    p = p.assign(b_mean3=roll(pts, 3, "mean"), b_mean5=roll(pts, 5, "mean"), b_mean10=roll(pts, 10, "mean"), b_sd10=roll(pts, 10, "std"))
    p["b_rate"] = p.b_mean10 / roll(mins, 10, "mean") * roll(mins, 3, "mean")
    return r.merge(p[["game_id", "athlete_id", "b_mean3", "b_mean5", "b_mean10", "b_sd10", "b_rate"]], on=["game_id", "athlete_id"], how="left", validate="1:1")


def bench_fit(tr, tu):
    x, y = bench_features(tr), tr.y.to_numpy(float)
    m, s = x.mean(0), x.std(0); z = (x - m) / s
    coef = np.linalg.solve(z.T @ z + 10 * np.eye(7), z.T @ (y - y.mean())) / s
    b = {"intercept": float(y.mean() - coef @ m), "coefficients": coef.tolist(), "spread_floor": 1.0}
    mu = np.maximum(0, b["intercept"] + x @ coef); sl, ic = np.polyfit(mu, np.abs(y - mu) * math.sqrt(math.pi / 2), 1)
    b.update(spread_intercept=float(ic), spread_slope=float(sl)); mt, st = bench_center(b, tu)
    b["standardized_residuals"] = np.quantile((tu.y.to_numpy(float) - mt) / st, (np.arange(1000) + .5) / 1000).tolist()
    return b


def bench_center(b, r):
    mu = np.maximum(0, b["intercept"] + bench_features(r) @ np.array(b["coefficients"]))
    return mu, np.maximum(b["spread_floor"], b["spread_intercept"] + b["spread_slope"] * mu)


def crps(draws, y):
    s = np.sort(draws, axis=1); n = s.shape[1]
    return np.abs(s - y[:, None]).mean(1) - (s @ (2 * np.arange(1, n + 1) - n - 1)) / n ** 2


def draws_for(a, r):
    x = r[F].to_numpy(float)
    return np.stack([model.simulate(a, v, event_id=g, player_id=p) for v, g, p in zip(x, r.game_id, r.athlete_id)])


def bench_draws(b, r):
    mu, sp = bench_center(b, r)
    return np.maximum(0, np.floor(mu[:, None] + sp[:, None] * np.array(b["standardized_residuals"])[None] + .5))


def p_more(draws, line):
    more, less = (draws > line[:, None]).sum(1), (draws < line[:, None]).sum(1)
    return (more + .5) / (more + less + 1)


def interval(diff, cluster):
    g = pd.DataFrame({"d": diff, "c": cluster}).groupby("c").d.agg(["sum", "size"]).to_numpy(float)
    rng = np.random.default_rng(SEED); pick = rng.integers(0, len(g), (BOOT, len(g)))
    v = g[pick, 0].sum(1) / g[pick, 1].sum(1)
    return [float(diff.mean()), *map(float, np.quantile(v, (.025, .975)))]


def slope(p, y):
    """Logistic calibration intercept and slope."""
    x = np.log(p / (1 - p)); b = np.zeros(2); z = np.column_stack((np.ones(len(x)), x))
    for _ in range(30):
        q = 1 / (1 + np.exp(-z @ b)); b += np.linalg.solve((z * (q * (1 - q))[:, None]).T @ z, z.T @ (y - q))
    return [float(v) for v in b]


def synthetic_line(r):
    return np.floor(r.b_mean10.to_numpy(float)) + .5   # ten-game mean, no model output


def evaluate(r, ours, bench):
    y, line, day = r.y.to_numpy(float), synthetic_line(r), r.day.to_numpy()
    hit = (y > line).astype(float); po, pb = p_more(ours, line), p_more(bench, line)
    co, cb = crps(ours, y), crps(bench, y); bo, bb = (po - hit) ** 2, (pb - hit) ** 2
    pit = ((ours < y[:, None]).mean(1) + (ours <= y[:, None]).mean(1)) / 2
    res = {"rows": len(r), "games": int(r.game_id.nunique()), "dates": int(r.day.nunique()), "more_rate": float(hit.mean()),
           "crps": {"challenger": float(co.mean()), "rolling_3423": float(cb.mean()), "difference": interval(co - cb, day)},
           "brier": {"challenger": float(bo.mean()), "rolling_3423": float(bb.mean()), "difference": interval(bo - bb, day),
                     "constant_half": .25, "minus_half": interval(bo - .25, day)},
           "mae": {"challenger": float(np.abs(ours.mean(1) - y).mean()), "rolling_3423": float(np.abs(bench.mean(1) - y).mean())},
           "mean_p_more": float(po.mean()), "calibration_intercept_slope": slope(po, hit), "bias_points": float(ours.mean() - y.mean()),
           "pit_deciles": np.histogram(pit, bins=10, range=(0, 1))[0].tolist(), "subgroups": {}}
    high = np.maximum(po, 1 - po) >= .7
    res["p70"] = {"n": int(high.sum()), "won": int(((po >= .5) == (hit == 1))[high].sum()), "stated": float(np.maximum(po, 1 - po)[high].mean()) if high.any() else None}
    parts = {"no_usual_starter_missing": r.vac_min == 0, "usual_starter_missing": r.vac_min > 0, "not_regular_starter": r.start10 < .5,
             "regular_starter": r.start10 >= .5, "ten_game_mean_20_plus": r.b_mean10 >= 20, "ten_game_mean_under_10": r.b_mean10 < 10, "back_to_back": r.b2b == 1}
    for name, mask in parts.items():
        m = mask.to_numpy()
        res["subgroups"][name] = {"rows": int(m.sum()), "crps_difference": interval((co - cb)[m], day[m]), "brier_difference": interval((bo - bb)[m], day[m])}
    return res


def dump(path, obj):
    text = json.dumps(obj, sort_keys=True, separators=(",", ":") if path.name == "artifact.json" else None, indent=None if path.name == "artifact.json" else 1) + "\n"
    path.write_text(text); return sha256(text.encode()).hexdigest()


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("mode", choices=("develop", "fit", "holdout")); ap.add_argument("--boxes", type=Path, required=True)
    ap.add_argument("--cache", type=Path); a = ap.parse_args()
    if a.cache and a.cache.exists():
        r, digests = pd.read_pickle(a.cache)
    else:
        d, digests = load(a.boxes); r = build(d); r = add_bench(r[r.minutes > 0].reset_index(drop=True), d)
        if a.cache: pd.to_pickle((r, digests), a.cache)
    OUT.mkdir(parents=True, exist_ok=True)
    if a.mode == "develop":
        r = r[r.day <= DEV_CHECK[1]]; tr, tu, ck = (block(r, w) for w in (DEV_FIT, DEV_TUNE, DEV_CHECK))
        y = ck.y.to_numpy(float); res = {"penalties": {}}
        for pen in PENALTIES:
            res["penalties"][str(pen)] = float(crps(draws_for(fit_model(tr, tu, pen), ck), y).mean())
        best = min(PENALTIES, key=lambda q: res["penalties"][str(q)]); bench = bench_draws(bench_fit(tr, tu), ck)
        full = draws_for(fit_model(tr, tu, best), ck)
        res.update(chosen_penalty=best, check=evaluate(ck, full, bench), without_group={})
        base = crps(full, y)
        for g in model.GROUPS:
            res["without_group"][g] = interval(crps(draws_for(fit_model(tr, tu, best, (g,)), ck), y) - base, ck.day.to_numpy())
        dump(OUT / "develop_report.json", res); print(json.dumps(res, indent=1))
    elif a.mode == "fit":
        pen = json.loads((OUT / "develop_report.json").read_text())["chosen_penalty"]
        r = r[r.day <= TUNE[1]]; tr, tu = block(r, FIT), block(r, TUNE); art = fit_model(tr, tu, pen)
        art.update(blocks={"fit": FIT, "tune": TUNE, "holdout": HOLDOUT}, seed=model.SEED, draws=model.DRAWS)
        digest = dump(OUT / "artifact.json", art)
        rep = {"artifact_sha256": digest, "source_sha256": digests, "fit_rows": len(tr), "tune_rows": len(tu)}
        dump(OUT / "fit_report.json", rep); print(json.dumps(rep, indent=1))
    else:
        art = json.loads((OUT / "artifact.json").read_text()); bench = json.loads((OUT / "benchmark_3423_points.json").read_text())["model"]
        ck = block(r, HOLDOUT); res = evaluate(ck, draws_for(art, ck), bench_draws(bench, ck))
        c, b, s = res["crps"], res["brier"], res["subgroups"]
        rules = {"H1_crps_beats_3423": c["difference"][2] < 0, "H2_brier_beats_3423": b["difference"][2] < 0, "H3_brier_beats_half": b["minus_half"][2] < 0,
                 "H4_mean_p_within_0.02": abs(res["mean_p_more"] - res["more_rate"]) <= .02,
                 "H5_calibration_slope_0.8_to_1.2": .8 <= res["calibration_intercept_slope"][1] <= 1.2,
                 "H6_no_subgroup_worse": all(v["crps_difference"][1] <= 0 for v in s.values())}
        res.update(rules=rules, source_sha256=digests, can_execute=False, verdict="SUPPORTED_FOR_FORWARD_TEST" if all(rules.values()) else "NOT_SUPPORTED")
        dump(OUT / "holdout_report.json", res); print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
