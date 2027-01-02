"""Choose, freeze NBA POINTS opportunity-first version 2 (#1988). See data/nba_opportunity_points_v2/PROTOCOL.md.

select: 2024-25 and 2025-26 only. fit: same coefficients blocks as version 1; reads nothing after 2026-11-30.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

import nba_opportunity_points_refit as base
from nba_opportunity_points_refit import DEV_CHECK, DEV_FIT, DEV_TUNE, F, FIT, TUNE, bench_center, bench_fit, block, crps, dump, interval, p_more, slope
from nba_opportunity_points_features import build, load
from v17 import nba_opportunity_points_v2 as v2

OUT = Path(__file__).resolve().parents[1] / "data" / "nba_opportunity_points_v2"
LEARN, JUDGE = ("2025-12-01", "2026-01-31"), ("2026-02-01", "2026-04-12")
SHAPES = {"none": {"shape": "none", "limit": 0.0}, "cap_60": {"shape": "cap", "limit": 60.0}, "saturate_60": {"shape": "saturate", "limit": 60.0}}
PENALTY = 1000.0
VAC = [F.index(n) for n in ("vac_min", "vac_att", "vac_pos_min", "missed_prev_min")]


def level_off(x, vacancy) -> np.ndarray:
    """Shrink every vacancy input by one factor so total vacated minutes approach a ceiling."""
    x = np.array(x, float, copy=True); total = x[..., VAC[0]]; limit = vacancy["limit"]
    if vacancy["shape"] == "none":
        return x
    if vacancy["shape"] == "cap":
        factor = np.minimum(1.0, limit / np.maximum(total, 1e-9))
    elif vacancy["shape"] == "saturate":
        factor = limit / (limit + total)
    else:
        raise ValueError("VACANCY_SHAPE_INVALID")
    for i in VAC:
        x[..., i] = x[..., i] * factor
    return x


def reshape(r, vacancy):
    out = r.copy(); out[F] = level_off(r[F].to_numpy(float), vacancy); return out


def lines(r, bench):
    """Four stand-in lines: ten-game mean, three points either side, and the #3423 centre (closest to a book line)."""
    mid = np.floor(r.b_mean10.to_numpy(float)) + .5
    return {"ten_game_mean": mid, "minus_3": np.maximum(.5, mid - 3), "plus_3": mid + 3, "rolling_model_centre": np.floor(bench_center(bench, r)[0]) + .5}


def pooled(draws, r, bench):
    y = r.y.to_numpy(float); ls = lines(r, bench)
    return np.concatenate([p_more(draws, v) for v in ls.values()]), np.concatenate([(y > v).astype(float) for v in ls.values()]), np.tile(r.day.to_numpy(), len(ls))


def fit_temper(p, y):
    grid = np.arange(.60, 1.0001, .01)
    loss = [-np.mean(y * np.log(q) + (1 - y) * np.log(1 - q)) for q in (v2.temper(p, b) for b in grid)]
    return round(float(grid[int(np.argmin(loss))]), 2)


def select(r):
    r = r[r.day <= DEV_CHECK[1]]; bench = bench_fit(block(r, DEV_FIT), block(r, DEV_TUNE)); res, keep = {}, {}
    for name, shape in SHAPES.items():
        q = reshape(r, shape); art = base.fit_model(block(q, DEV_FIT), block(q, DEV_TUNE), PENALTY)
        a, b = block(q, LEARN), block(q, JUDGE); da, db = base.draws_for(art, a), base.draws_for(art, b)
        pa, ya, _ = pooled(da, a, bench); pb, yb, day = pooled(db, b, bench); learned = fit_temper(pa, ya)
        for tag, t in ((name, 1.0), (f"{name}+temper", learned)):
            q_ = v2.temper(pb, t); keep[tag] = (q_ - yb) ** 2
            res[tag] = {"temper": t, "judge_brier": float(keep[tag].mean()), "judge_slope": slope(q_, yb)[1], "judge_crps": float(crps(db, b.y.to_numpy(float)).mean()),
                        "judge_slope_vacated_over_40": slope(q_[np.tile((block(r, JUDGE).vac_min > 40).to_numpy(), 4)], yb[np.tile((block(r, JUDGE).vac_min > 40).to_numpy(), 4)])[1],
                        "temper_all_check": fit_temper(np.concatenate((pa, pb)), np.concatenate((ya, yb)))}
    for tag in res: res[tag]["brier_minus_version_1"] = interval(keep[tag] - keep["none"], day)
    # A missing-starter form is adopted only if it beats version 1 beyond chance; none did.
    better = [k for k in res if not k.startswith("none") and res[k]["brier_minus_version_1"][2] < 0]
    q = block(r, DEV_CHECK); d = base.draws_for(base.fit_model(block(r, DEV_FIT), block(r, DEV_TUNE), PENALTY), q); y = q.y.to_numpy(float); early = (q.day <= LEARN[1]).to_numpy(); per = {}
    for name, v in lines(q, bench).items():
        p, h = p_more(d, v), (y > v).astype(float); t = fit_temper(p[early], h[early]); w = v2.temper(p[~early], t); z = p[~early]; hz = h[~early]
        per[name] = {"slope": slope(p, h)[1], "temper": fit_temper(p, h), "temper_learned_early": t, "late_slope_before": slope(z, hz)[1], "late_slope_after": slope(w, hz)[1],
                     "late_brier_change": interval((w - hz) ** 2 - (z - hz) ** 2, q.day.to_numpy()[~early])}
    return {"candidates": res, "missing_starter_forms_adopted": better, "by_line": per, "temper": per["ten_game_mean"]["temper"], "rows": {"learn": len(block(r, LEARN)), "judge": len(block(r, JUDGE))}}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("mode", choices=("select", "fit")); ap.add_argument("--boxes", type=Path, required=True); ap.add_argument("--cache", type=Path); a = ap.parse_args()
    if a.cache and a.cache.exists(): r, digests = pd.read_pickle(a.cache)
    else:
        d, digests = load(a.boxes); r = build(d); r = base.add_bench(r[r.minutes > 0].reset_index(drop=True), d)
    OUT.mkdir(parents=True, exist_ok=True)
    if a.mode == "select":
        res = select(r); dump(OUT / "select_report.json", res); print(json.dumps(res, indent=1)); return
    res = json.loads((OUT / "select_report.json").read_text()); assert not res["missing_starter_forms_adopted"]
    r = r[r.day <= TUNE[1]]; art = base.fit_model(block(r, FIT), block(r, TUNE), PENALTY)
    art.update(model_family=v2.MODEL_FAMILY, temper=res["temper"], blocks={"fit": FIT, "tune": TUNE, "temper": DEV_CHECK}, seed=v2.v1.SEED, draws=v2.v1.DRAWS)
    first = json.loads((base.OUT / "artifact.json").read_text()); same = all(art[k] == first[k] for k in ("minutes", "rate", "conversion", "scale", "minutes_spread", "minutes_residuals", "own_variance", "shared_variance"))
    rep = {"artifact_sha256": dump(OUT / "artifact.json", art), "source_sha256": digests, "fit_rows": len(block(r, FIT)), "tune_rows": len(block(r, TUNE)), "temper": art["temper"], "coefficients_equal_version_1": same}
    dump(OUT / "fit_report.json", rep); print(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
