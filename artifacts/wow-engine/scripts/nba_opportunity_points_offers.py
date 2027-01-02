"""Offer-level table on stored real POINTS lines (#1988). Descriptive: these offers are used.

The row-level output holds licensed quotes. Keep it out of this public repository;
only the summary is written to data/.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import unicodedata
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from nba_opportunity_points_refit import OUT, bench_draws, draws_for, dump, interval, p_more

TEAM = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}


def norm(name):
    text = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().casefold().split("(")[0]
    words = "".join(c if c.isalnum() else " " if c in "- " else "" for c in text).split()
    return " ".join(w for w in words if w not in {"jr", "sr", "ii", "iii", "iv"})


def novig(o, u):
    try:
        a, b = ((100 / (p + 100) if p > 0 else -p / (100 - p)) for p in (float(o), float(u)))
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return a / (a + b) if .9 < a + b < 1.35 else None


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--offers", type=Path, required=True); ap.add_argument("--boxes", type=Path, required=True)
    ap.add_argument("--cache", type=Path, required=True); ap.add_argument("--table", type=Path, required=True); a = ap.parse_args()
    offers = [o for o in json.loads(a.offers.read_text()) if o["stat_type"] == "POINTS"]
    box = pd.read_parquet(a.boxes / "pb_2027.parquet"); box["day"] = box.game_date.astype(str).str[:10]; box["key"] = box.athlete_display_name.map(norm)
    box["tri"] = box.team_abbreviation.map(lambda t: TEAM.get(t, t)); done = set(box.day)
    r, _ = pd.read_pickle(a.cache); r = r.set_index(["game_id", "athlete_id"])
    # The offer is chosen on capture time alone, before any outcome is looked up.
    held, chosen = Counter(), {}
    for o in sorted(offers, key=lambda q: (q["captured_at"], q["id"])):
        tip = datetime.fromisoformat(o["tip"] or o["event_start_time"])
        if datetime.fromisoformat(o["captured_at"]) >= tip:
            held["CAPTURED_AT_OR_AFTER_TIP"] += 1; continue
        chosen[(o["event_id"], o["pid"] or norm(o["player"]))] = (o, tip)
    rows = []
    for (event, _), (o, tip) in chosen.items():
        day = tip.astimezone(ZoneInfo("America/New_York")).date().isoformat()
        hit = box[(box.key == norm(o["player"])) & (box.day == day) & ((box.tri == o["team"]) if o["team"] else True)]
        reason = ("GAME_NOT_FINAL" if day not in done else "NO_UNIQUE_FINAL" if len(hit) != 1 else
                  "VOID_DID_NOT_PLAY" if not hit.minutes.iloc[0] > 0 else "NOT_A_STARTER" if not hit.starter.iloc[0] else
                  "MODEL_INPUTS_INSUFFICIENT" if (hit.game_id.iloc[0], hit.athlete_id.iloc[0]) not in r.index else None)
        row = {"event_id": event, "snapshot_id": o["id"], "player": o["player"], "captured_at": o["captured_at"], "tip": tip.isoformat(), "book": o["book"],
               "line": float(o["line"]), "over": o["o"], "under": o["u"], "lineup_at_capture": o["lineup"], "disposition": reason or "GRADED"}
        if reason is None:
            row.update(game_id=int(hit.game_id.iloc[0]), athlete_id=int(hit.athlete_id.iloc[0]), actual=float(hit.points.iloc[0]))
            if row["actual"] == row["line"]: row["disposition"] = "PUSH"
        rows.append(row)
    t = pd.DataFrame(rows); g = t[t.disposition.isin(("GRADED", "PUSH"))].copy()
    x = r.loc[[(int(p), int(q)) for p, q in zip(g.game_id, g.athlete_id)]].reset_index(); line = g.line.to_numpy(float)
    art = json.loads((OUT / "artifact.json").read_text()); bench = json.loads((OUT / "benchmark_3423_points.json").read_text())["model"]
    ours = draws_for(art, x); g["model_mean"] = ours.mean(1)
    g["p_more_challenger"], g["p_more_3423"] = p_more(ours, line), p_more(bench_draws(bench, x), line)
    g["p_more_book_novig"] = [novig(o, u) for o, u in zip(g.over, g.under)]
    t = t.merge(g[["snapshot_id", "model_mean", "p_more_challenger", "p_more_3423", "p_more_book_novig"]], on="snapshot_id", how="left"); t.to_csv(a.table, index=False)
    s = t[t.disposition == "GRADED"]; y = (s.actual > s.line).to_numpy(float); held.update(Counter(t.disposition))
    out = {"status": "USED_OFFERS_DESCRIPTIVE_ONLY", "offers_read": len(offers), "player_games": len(t), "dispositions": dict(held), "graded": len(s),
           "games": int(s.event_id.nunique()), "more_won": int(y.sum()), "table_sha256": sha256(a.table.read_bytes()).hexdigest(), "can_execute": False}
    for col in ("p_more_challenger", "p_more_3423", "p_more_book_novig"):
        q = s[col].to_numpy(float); ok = np.isfinite(q); c = s.p_more_challenger.to_numpy(float)
        out[col] = {"n": int(ok.sum()), "brier": float(((q - y) ** 2)[ok].mean()), "mean_p": float(q[ok].mean())}
        if col != "p_more_challenger":
            d = ((c - y) ** 2 - (q - y) ** 2)[ok]; out[col].update(challenger_minus=interval(d, s.event_id.to_numpy()[ok]), sd_of_difference=float(d.std(ddof=1)))
    dump(OUT / "used_offers_summary.json", out); print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
