"""Class C research challenger for NFL receiving yards (#1939). NOT WIRED, NOT PROMOTED.

The incumbent line-bucket Platt calibrator was fitted only on games with at
least one target. A player who plays and is never targeted finishes on 0
receiving yards, so MORE loses and LESS wins. Leaving those games out makes
MORE too high.

This script refits the same Platt form, on the same frozen model, the same line
buckets and the same one-line-per-game rule, with one change: every game the
player played counts, and a game without a target counts as 0 yards. The fit
uses 2024 only. 2025 and 2026 are scored, never fitted.

2025 and 2026 were both inspected before this file existed, so they are
out-of-sample but not blind. PROSPECTIVE_TEST below is the real test.

Lines are INTERNAL thresholds built from the player's own prior games. No
sportsbook line is used, so nothing here measures performance against a market.

Usage (offline; nflverse CSV files must already be in DIR):
    python -I scripts/nfl_recyds_zero_target_challenger.py --data-dir DIR
can_execute=false
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any, Mapping

ENGINE = Path(__file__).resolve().parents[1]
for _path in (str(ENGINE / "scripts"), str(ENGINE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import build_nfl_prop_line_platt_replay_evidence as B  # noqa: E402
import calibration as C  # noqa: E402
from nfl_prop_line_platt_calibration_adapter import (  # noqa: E402
    RECYDS_CALIBRATOR_VERSION as INCUMBENT_VERSION,
    RECYDS_EVIDENCE_PATH as INCUMBENT_PATH,
    _probability_more,
    load_line_replay_calibrator,
)
from nfl_prop_model_adapter import _normal_cdf, _vector_from_pairs, expected_value  # noqa: E402

CHALLENGER_VERSION = "NFL_RECYDS_LINE_PLATT_ZERO_TARGET_CHALLENGER_V1"
DATA = ENGINE / "data"
CHALLENGER_PATH = DATA / "wow_nfl_recyds_zero_target_challenger_v1.json"
REPORT_PATH = DATA / "wow_nfl_recyds_zero_target_challenger_report_v1.json"
SETTLEMENT_PATH = DATA / "wow_nfl_recyds_zero_target_settlement_evidence_v1.json"

FIT_SEASON = 2024
EVALUATION_SEASONS = (2025, 2026)
OUTCOME_RULE = "RECEIVING_YARDS_IN_EVERY_GAME_WITH_AN_OFFENSIVE_SNAP;NO_TARGET=0"
HIGH_MORE_HOLD = 0.90
BANDS = (0.50, 0.60, 0.70, 0.80, 0.90, 1.0)
BOOTSTRAPS = 2000

# Fixed before the first kickoff below. Do not edit after it. Forecasts are frozen, and
# later graded, by nfl_recyds_prospective_test.py.
PROSPECTIVE_TEST = {
    "version": "NFL_RECYDS_ZERO_TARGET_PROSPECTIVE_V2",
    "kickoff_at_or_after": "2026-12-27T00:00:00Z",
    "last_event_week": "2026_18",
    "unit": "one internal line per player-game, chosen by the replay line rule",
    "eligible": "every rostered player with ten earlier targeted games whose team plays; graded only with a "
                "confirmed offensive snap in a final game, otherwise void",
    "freeze": "one immutable file per week, committed before the first included kickoff; a game without a "
              "frozen forecast is not in the test",
    "primary": {
        "minimum_player_games": 400,
        "pass_when": "upper 95% limit of the paired Brier change (challenger minus incumbent) is below 0 under "
                     "every resampling scheme: by player, by game, and crossed player and game",
    },
    "high_confidence_more": {
        "minimum_picks": 100,
        "pass_when": "one-sided 95% lower limit of the challenger MORE hit rate at p>=0.90 is at or above the mean "
                     "served lower bound of those picks, by Wilson and by game-block bootstrap",
        "until_then": "HOLD",
        "expected": "about 15 to 20 picks a season, so this will not be answered in 2026",
    },
    "out_of_distribution": "raw probability outside the range of the line bucket's 2024 fit rows: held, reported apart, "
                           "not in the primary test",
    "one_look": True,
    "sportsbook_lines": "separate test; needs stored sportsbook offers, which do not exist for these props",
}


# --- small pure rules (tested directly) -------------------------------------

def settle_receiving_yards(snap_row: Mapping[str, Any] | None, stat_row: Mapping[str, Any] | None,
                           *, stat_source_final: bool) -> dict[str, Any]:
    """Research-only grading. A missing stat row is 0 yards only with proof of play in a final, complete game."""
    held = lambda basis: {"status": "HELD", "receiving_yards": None, "basis": basis}  # noqa: E731
    if not stat_source_final:
        return held("OFFICIAL_STAT_SOURCE_NOT_FINAL")
    if snap_row is None:
        return held("PARTICIPATION_UNPROVEN")
    snaps = pd.to_numeric(snap_row.get("offense_snaps"), errors="coerce")
    if pd.isna(snaps):
        return held("PARTICIPATION_UNPROVEN")
    if snaps <= 0:
        return held("NO_OFFENSIVE_SNAP")
    if stat_row is None:
        return {"status": "GRADED", "receiving_yards": 0.0, "basis": "PLAYED_WITHOUT_STAT_ROW"}
    yards = pd.to_numeric(stat_row.get("receiving_yards"), errors="coerce")
    if pd.isna(yards):
        return held("OFFICIAL_STAT_INVALID")
    return {"status": "GRADED", "receiving_yards": float(yards), "basis": "OFFICIAL_STAT_ROW"}


def research_disposition(side: str, probability: float) -> str:
    """High-confidence MORE stays on hold whichever calibrator produced it."""
    if side == "MORE" and probability >= HIGH_MORE_HOLD:
        return "HOLD_PENDING_PROSPECTIVE_VALIDATION"
    return "RESEARCH_ONLY"


def threshold_kind(source_timestamps: Mapping[str, Any]) -> str:
    """Never call a line a sportsbook line without a stored sportsbook offer."""
    if "WOW_AUTONOMOUS_DISCOVERY_LINE" in source_timestamps:
        return "INTERNAL_PLAYER_MEDIAN"
    return "SUPPLIED_LINE_SOURCE_UNVERIFIED"


# --- cohort -------------------------------------------------------------------

def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require_numeric(frame: pd.DataFrame, columns, source: str) -> pd.DataFrame:
    """A missing or unreadable official value stops the build; it is never read as 0."""
    frame = frame.copy()
    for col in columns:
        values = pd.to_numeric(frame[col], errors="coerce")
        if values.isna().any():
            raise SystemExit(f"{source}: {int(values.isna().sum())} missing or unreadable values in {col}; refusing to build")
        frame[col] = values.astype(float)
    return frame


def complete_games(stats: pd.DataFrame) -> set[str]:
    """Games with official stat rows for both teams. Only there does an absent row mean no stat."""
    teams = stats.groupby("game_id").team.nunique()
    return set(teams[teams.eq(2)].index.astype(str))


def load_sources(data_dir: Path):
    seasons = (2021, 2022, 2023, 2024, 2025, 2026)
    names = [f"stats_player_week_{s}.csv" for s in seasons]
    snaps_names = [f"snap_counts_{s}.csv" for s in (FIT_SEASON, *EVALUATION_SEASONS)]
    stats = pd.concat([pd.read_csv(data_dir / n, low_memory=False) for n in names], ignore_index=True)
    stats = stats[stats.season_type.eq("REG") & stats.player_id.notna()].copy()
    stats = require_numeric(stats, ("receiving_yards", "targets"), "weekly stats")
    stats["event_index"] = stats.season.astype(int) * 100 + stats.week.astype(int)
    snaps = pd.concat([pd.read_csv(data_dir / n, low_memory=False) for n in snaps_names], ignore_index=True)
    snaps = require_numeric(snaps[snaps.game_type.eq("REG")], ("offense_snaps",), "snap counts")
    snaps = snaps[snaps.offense_snaps.gt(0)].copy()
    ids = pd.read_csv(data_dir / "players.csv", low_memory=False)[["gsis_id", "pfr_id"]].dropna().drop_duplicates()
    ids = ids[~ids.pfr_id.duplicated(keep=False) & ~ids.gsis_id.duplicated(keep=False)]
    snaps = snaps.merge(ids, left_on="pfr_player_id", right_on="pfr_id", how="left")
    assets = {n: _sha(data_dir / n) for n in (*names, *snaps_names, "players.csv")}
    return stats, snaps, assets


def player_games(stats: pd.DataFrame, snaps: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Every game played by a player with ten earlier targeted games."""
    history: dict[str, list[tuple[int, float, float]]] = {}
    for pid, g in stats[stats.targets.gt(0)].sort_values(["event_index", "game_id"]).groupby("player_id"):
        history[str(pid)] = list(zip(g.event_index.astype(int), g.receiving_yards.astype(float), g.targets.astype(float)))
    actual = {(str(r.player_id), str(r.game_id)): (float(r.receiving_yards), float(r.targets))
              for r in stats.itertuples(index=False)}
    linked, final = snaps[snaps.gsis_id.notna()], complete_games(stats)
    seen: dict[tuple[str, str], tuple[int, int]] = {
        (str(r.gsis_id), str(r.game_id)): (int(r.season), int(r.week))
        for r in linked.itertuples(index=False) if str(r.game_id) in final}
    targeted = stats[stats.season.ge(FIT_SEASON) & stats.targets.gt(0)]
    unproven = sum((str(r.player_id), str(r.game_id)) not in seen for r in targeted.itertuples(index=False))
    rows = []
    for (pid, gid), (season, week) in seen.items():
        prior = [(y, t) for e, y, t in history.get(pid, []) if e < season * 100 + week]
        if len(prior) < 10:
            continue
        yards, targets = actual.get((pid, gid), (0.0, 0.0))
        rows.append({"player_id": pid, "game_id": gid, "season": season, "week": week, "target": yards,
                     "targets": targets, "prior_games": len(prior), "pairs": tuple(prior[-10:])})
    columns = ["player_id", "game_id", "season", "week", "target", "targets", "prior_games", "pairs"]
    frame = pd.DataFrame(rows, columns=columns).sort_values(["season", "week", "game_id", "player_id"]).reset_index(drop=True)
    audit = {"snap_rows_linked": int(len(linked)), "snap_rows_without_unique_player_id": int(snaps.gsis_id.isna().sum()),
             "snap_rows_dropped_game_stats_incomplete": int((~linked.game_id.astype(str).isin(final)).sum()),
             "targeted_rows_dropped_without_confirmed_offensive_snap": unproven}
    return frame, audit


def add_lines(games: pd.DataFrame, payload: Mapping[str, Any], *, all_offsets: bool = False) -> pd.DataFrame:
    """The incumbent's own line rule: median + 0.5 plus a hash-picked offset."""
    out = []
    for r in games.itertuples(index=False):
        anchor = math.floor(float(np.median([v for v, _ in r.pairs]))) + 0.5
        pick = int(hashlib.sha256(f"{r.player_id}|{r.game_id}".encode()).hexdigest(), 16) % len(B.OFFSETS)
        for j, offset in enumerate(B.OFFSETS):
            if not all_offsets and j != pick:
                continue
            line = max(0.5, anchor + offset)
            out.append({**r._asdict(), "offset": offset, "line": line, "y": int(r.target > line),
                        "raw": round(_probability_more(payload, r.pairs, line), 12)})
    return pd.DataFrame(out)


# --- scoring ------------------------------------------------------------------

def apply_buckets(coefs, lines, raws) -> np.ndarray:
    raw, bucket = np.asarray(raws, float), B._bucket(lines)
    out = np.zeros(len(raw))
    for k, ab in enumerate(coefs):
        out[bucket == k] = B._platt(ab, raw[bucket == k])
    return out


def wilson(hits: int, n: int, z: float = 1.959964) -> list[float]:
    p, d = hits / n, 1 + z * z / n
    mid, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round((mid - half) / d, 4), round((mid + half) / d, 4)]


def side_view(p_more: np.ndarray, y: np.ndarray, side: str):
    return (p_more, y) if side == "MORE" else (1.0 - p_more, 1 - y)


def band_table(p_more: np.ndarray, y: np.ndarray, side: str) -> list[dict[str, Any]]:
    p, hit = side_view(p_more, y, side)
    out = []
    for lo, hi in zip(BANDS[:-1], BANDS[1:]):
        m = (p >= lo) & ((p < hi) | (hi == 1.0))
        if m.any():
            n, h = int(m.sum()), int(hit[m].sum())
            out.append({"band": [lo, hi], "n": n, "mean_p": round(float(p[m].mean()), 4),
                        "hit_rate": round(h / n, 4), "hit_rate_95": wilson(h, n)})
    return out


def cluster_weights(rows: pd.DataFrame, scheme: str, rng):
    """Row weights for one bootstrap draw. Crossed: independent player and game draws, multiplied."""
    keys = {"player": ["player_id"], "game": ["game_id"], "crossed": ["player_id", "game_id"]}[scheme]
    codes = [pd.factorize(rows[k])[0] for k in keys]
    sizes = [c.max() + 1 for c in codes]
    for _ in range(BOOTSTRAPS):
        w = np.ones(len(rows))
        for c, size in zip(codes, sizes):
            w = w * np.bincount(rng.integers(0, size, size), minlength=size)[c]
        yield w


def paired_change(rows: pd.DataFrame, new: np.ndarray, old: np.ndarray, seed: int = 1939) -> dict[str, Any]:
    """Challenger minus incumbent. Rows of one player and of one game are related, so both are resampled."""
    y = rows.y.to_numpy(float)
    clip = lambda p: np.clip(p, 1e-12, 1 - 1e-12)  # noqa: E731
    ll = lambda p: -(y * np.log(clip(p)) + (1 - y) * np.log(1 - clip(p)))  # noqa: E731
    deltas = {"brier": (new - y) ** 2 - (old - y) ** 2, "log_loss": ll(new) - ll(old)}
    out: dict[str, Any] = {"players": int(rows.player_id.nunique()), "games": int(rows.game_id.nunique())}
    for name, d in deltas.items():
        out[name] = {"change": round(float(d.mean()), 6)}
    for scheme in ("player", "game", "crossed"):
        boot = np.array([[w @ d / w.sum() for d in deltas.values()]
                         for w in cluster_weights(rows, scheme, np.random.default_rng(seed)) if w.sum()])
        for k, name in enumerate(deltas):
            out[name][f"ci95_by_{scheme}"] = [round(float(v), 6) for v in np.percentile(boot[:, k], [2.5, 97.5])]
    return out


def bootstrap_coefficients(rows, seed: int) -> np.ndarray:
    raw, y = np.asarray(rows["raw"], float), np.asarray(rows["y"], float)
    rng, out = np.random.default_rng(seed), np.empty((BOOTSTRAPS, 2))
    for i in range(BOOTSTRAPS):
        idx = rng.integers(0, len(raw), len(raw))
        out[i] = C._fit_platt_1d(raw[idx], y[idx])
    return out


def raw_draws(payload: Mapping[str, Any], pairs, line: float, rng) -> np.ndarray:
    """P(MORE) for BOOTSTRAPS resamples of the ten prior games (closed form of the production PMF)."""
    arr = np.asarray(pairs, float)
    pick = rng.integers(0, 10, (BOOTSTRAPS, 10))
    v, o = arr[pick, 0], arr[pick, 1]
    x = np.stack([v.mean(1), v[:, 5:].mean(1), v[:, -1], o.mean(1), o[:, 5:].mean(1), o[:, -1]], 1)
    z = (x - np.asarray(payload["feature_mean"], float)) / np.asarray(payload["feature_scale"], float)
    fitted = float(payload["intercept"]) + z @ np.asarray(payload["coef"], float)
    w = float(payload["blend_weight_fitted"])
    mean, sigma = (1 - w) * x[:, 0] + w * fitted, float(payload["residual_sigma"])
    return np.array([1.0 - _normal_cdf(line, m, sigma) for m in mean])


def predictive_bounds(rows: pd.DataFrame, payload, calibrators: Mapping[str, Any]) -> dict[str, np.ndarray]:
    """PREDICTIVE_BOUNDS_V1 with the refits shared between rows of one bucket."""
    refits = {name: [bootstrap_coefficients({"raw": [r.raw_probability for r in b.rows], "y": [r.outcome for r in b.rows]}, 7 + b.index)
                     for b in cal.buckets] for name, cal in calibrators.items()}
    bucket = B._bucket(rows.line)
    out = {name: np.empty((len(rows), 2)) for name in calibrators}
    for i, r in enumerate(rows.itertuples(index=False)):
        draws = raw_draws(payload, r.pairs, r.line, np.random.default_rng(1000 + i))
        logit = C._safe_logit(draws)
        for name, cal in calibrators.items():
            ab = refits[name][bucket[i]]
            q10, q90 = np.percentile(C._sigmoid(ab[:, 0] + ab[:, 1] * logit), [10, 90])
            point = cal.buckets[bucket[i]].coefficients.apply(float(r.raw))
            out[name][i] = min(q10, point), max(q90, point)
    return out


def bound_coverage(bounds: np.ndarray, y: np.ndarray, side: str) -> list[dict[str, Any]]:
    lb = bounds[:, 0] if side == "MORE" else 1.0 - bounds[:, 1]
    hit = y if side == "MORE" else 1 - y
    out = []
    for lo, hi in zip(B.LB_BINS[:-1], B.LB_BINS[1:]):
        m = (lb >= lo) & ((lb < hi) | (hi == 1.0))
        if m.any():
            n, h = int(m.sum()), int(hit[m].sum())
            mean = float(lb[m].mean())
            ci = wilson(h, n)
            out.append({"lb_bin": [lo, hi], "n": n, "mean_lb": round(mean, 4), "hit_rate": round(h / n, 4),
                        "hit_rate_95": ci, "holds": bool(h / n >= mean), "clearly_fails": bool(ci[1] < mean)})
    return out


def evaluate(rows: pd.DataFrame, payload, coefs: Mapping[str, Any], calibrators: Mapping[str, Any]) -> dict[str, Any]:
    y = rows.y.to_numpy(int)
    pred = {name: apply_buckets(ab, rows.line, rows.raw) for name, ab in coefs.items()}
    bounds = predictive_bounds(rows, payload, calibrators)
    out: dict[str, Any] = {
        "player_games": int(len(rows)), "players": int(rows.player_id.nunique()),
        "zero_target_games": int(rows.targets.eq(0).sum()), "more_rate": round(float(y.mean()), 4),
        "paired_challenger_minus_incumbent": paired_change(rows, pred["challenger"], pred["incumbent"]),
    }
    for name, p in pred.items():
        sides = {}
        for side in ("MORE", "LESS"):
            sp, sy = side_view(p, y, side)
            m = sp > 0.5
            sides[side] = {"favoured": B._metrics(sp[m], sy[m]), "mean_p": round(float(sp[m].mean()), 4),
                           "hit_rate": round(float(sy[m].mean()), 4), "bands": band_table(p, y, side),
                           "lower_bound_coverage": bound_coverage(bounds[name], y, side)}
        out[name] = {"all": B._metrics(p, y), "by_side": sides}
    return out


def build(data_dir: Path):
    artifact = next(a for a in json.loads((DATA / "wow_nfl_prop_artifacts_v1.json").read_text())
                    if a["stat_type"] == "RECEIVING_YARDS")
    payload = artifact["artifact_payload"]
    if artifact["artifact_checksum"] != B.ARTIFACT_CHECKSUM:
        raise SystemExit("frozen receiving-yards artifact changed; refusing to build")
    stats, snaps, assets = load_sources(data_dir)
    games, audit = player_games(stats, snaps)
    rows = add_lines(games, payload)
    fit = rows[rows.season.eq(FIT_SEASON)]
    empty = rows[rows.season.eq(EVALUATION_SEASONS[0])]
    record = B.evidence_record({"provider": "nflverse", "license_id": "CC-BY-4.0", "bundle_hash": None, "assets": assets}, fit, empty, empty)
    record.pop("evidence")
    record["source"].pop("trainer_refit_reproduces_artifact_checksum")
    record["source"].pop("bundle_hash_at_build")
    record.update(calibrator_version=CHALLENGER_VERSION, outcome_rule=OUTCOME_RULE,
                  lifecycle_state="RESEARCH_CHALLENGER_NOT_PROMOTED", incumbent_calibrator_version=INCUMBENT_VERSION)
    return payload, rows, record, audit, assets


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True)
    args = ap.parse_args()
    payload, rows, record, audit, assets = build(Path(args.data_dir))
    CHALLENGER_PATH.write_text(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
    calibrators = {
        "incumbent": load_line_replay_calibrator(str(INCUMBENT_PATH), INCUMBENT_VERSION),
        "challenger": load_line_replay_calibrator(str(CHALLENGER_PATH), CHALLENGER_VERSION),
    }
    coefs = {n: [(b.coefficients.a, b.coefficients.b) for b in c.buckets] for n, c in calibrators.items()}
    fit = rows[rows.season.eq(FIT_SEASON)]
    report = {
        "status": "RESEARCH_ONLY_NOT_PROMOTED", "can_execute": False, "probability_publishable": False,
        "outcome_rule": OUTCOME_RULE, "threshold_kind": "INTERNAL_PLAYER_MEDIAN_WITH_OFFSET",
        "sportsbook_lines_used": False, "fit_season": FIT_SEASON, "evaluation_seasons_inspected_before": True,
        "sources_sha256": assets, "identity_audit": audit,
        "fit": {"player_games": int(len(fit)), "zero_target_games": int(fit.targets.eq(0).sum())},
        "coefficients": {n: [[round(a, 6), round(b, 6)] for a, b in c] for n, c in coefs.items()},
        "prospective_test": PROSPECTIVE_TEST,
        "seasons": {str(s): evaluate(rows[rows.season.eq(s)].reset_index(drop=True), payload, coefs, calibrators)
                    for s in EVALUATION_SEASONS},
    }
    REPORT_PATH.write_text(json.dumps(report, sort_keys=True, indent=1) + "\n")
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
