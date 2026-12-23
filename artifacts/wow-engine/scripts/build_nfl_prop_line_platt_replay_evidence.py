"""Build the frozen line-conditional Platt replay evidence for the NFL
RECEIVING_YARDS fitted artifact (Class C challenger; nothing here promotes it).

Steps:
1. Refit the certified artifact with its own trainer (scripts/train_nfl_props.py)
   and require the RECEIVING_YARDS checksum to match bit for bit.
2. Rebuild each trainer row's ten-game history and require it to reproduce the
   trainer's feature vector.
3. Replay lines. nflverse has no prop lines and market lines may not enter
   calibration, so each player-game gets one deterministic pregame line:
   anchor = floor(median of the ten prior games) + 0.5, plus an offset from
   OFFSETS picked by sha256(player_id|game_id), floored at 0.5. Raw P(MORE)
   comes from the frozen payload through the production PMF.
4. Fit one Platt map per line bucket on the 2024 calibration season only. Each
   bucket must pass the Phase-B walk-forward test against Phase A.
5. Score the untouched 2025 holdout: by line bucket and by side, against the
   Phase-A incumbent and a single global Platt map.

``--bounds-report`` also runs both production adapters (challenger
PREDICTIVE_BOUNDS_V1 and Phase-A bootstrap) on every 2025 holdout row and
summarizes lower-bound validity. That pass is slow: ~2,000 refits per row.

Usage (offline research only; reads local nflverse CSVs when --data-dir is set):
    python -I scripts/build_nfl_prop_line_platt_replay_evidence.py --data-dir DIR [--bounds-report OUT]
can_execute=false
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ENGINE), str(ENGINE / "scripts")]

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import calibration as C  # noqa: E402
import train_nfl_props as T  # noqa: E402
from nfl_prop_line_platt_calibration_adapter import (  # noqa: E402
    LINE_CONDITIONING,
    RECYDS_CALIBRATOR_VERSION,
    RECYDS_EVIDENCE_PATH,
    _probability_more,
    rows_sha256,
    walk_forward,
    week_timestamp,
)
from nfl_prop_model_adapter import _vector_from_pairs  # noqa: E402

ROUTE = "RECEIVING_YARDS"
ARTIFACT_VERSION = "NFL_RECYDS_ROLLING_FITTED_V1_2026_09_20"
ARTIFACT_CHECKSUM = "e27831a0d89cf61df882ea27f5efad1983883d2868a3fc914197b070cc2e0178"
WEEK1_ANCHOR = {2024: date(2024, 9, 5), 2025: date(2025, 9, 4)}
EDGES = (24.5, 44.5, 64.5)
OFFSETS = (-20, -10, 0, 10, 20)
LAMBDA_A = 10.0 / (10.0 + C.SHRINKAGE_K)
LB_BINS = (0.50, 0.55, 0.60, 0.65, 0.70, 0.80, 1.00)
METRIC_KEYS = ("brier", "log_loss", "ece", "calibration_bias")


def _local_download(data_dir: Path):
    def download(season: int):
        payload = (data_dir / f"stats_player_week_{season}.csv").read_bytes()
        frame = pd.read_csv(io.BytesIO(payload), low_memory=False)
        return frame, hashlib.sha256(payload).hexdigest(), T._url(season)
    return download


def _metrics(pred, y) -> dict:
    m = C._compute_metrics(np.asarray(pred, float), np.asarray(y, float))
    return {"n": int(len(y)), **{k: round(float(getattr(m, k)), 6) for k in METRIC_KEYS}}


def _bucket(lines) -> np.ndarray:
    return np.searchsorted(np.asarray(EDGES), np.asarray(lines, float), side="left")


def _platt(ab, raw):
    return C._sigmoid(ab[0] + ab[1] * C._safe_logit(np.asarray(raw, float)))


def _oof(weeks, raws, ys) -> np.ndarray:
    """Week walk-forward OOF predictions, same split rule as calibration.phase_b_platt."""
    w, raw, y = np.asarray(weeks), np.asarray(raws, float), np.asarray(ys, float)
    order, pred = sorted(set(w.tolist())), np.full(len(raw), np.nan)
    for f in range(1, len(order)):
        train, test = np.isin(w, order[:f]), w == order[f]
        pred[test] = _platt(C._fit_platt_1d(raw[train], y[train]), raw[test])
    return pred


def _histories(frame: pd.DataFrame, *, route: str = ROUTE) -> dict:
    """Ten prior relevant (yards, opportunities) games, mirroring T._featured_rows."""
    cfg = T.ROUTES[route]
    out = {}
    for player_id, group in frame.groupby("player_id", sort=False):
        history: list[tuple[float, float]] = []
        for row in group.sort_values(["event_index", "game_id"]).itertuples(index=False):
            value, opp = float(getattr(row, cfg["target"])), float(getattr(row, cfg["opportunity"]))
            if not math.isfinite(value) or not math.isfinite(opp) or opp < 0:
                continue
            if opp > 0 and len(history) >= T.MIN_PRIOR_GAMES:
                out[(str(player_id), str(row.game_id))] = tuple(history[-10:])
            if opp > 0:
                history.append((value, opp))
    return out


def replay_rows(df: pd.DataFrame, hist: dict, payload: dict, *, all_offsets: bool = False,
                offsets: tuple[int, ...] = OFFSETS) -> pd.DataFrame:
    out = []
    for r in df.itertuples(index=False):
        pairs = hist[(r.player_id, r.game_id)]
        vec = _vector_from_pairs(pairs)
        if not np.allclose(vec, [getattr(r, n) for n in T.FEATURE_NAMES], rtol=0.0, atol=1e-9):
            raise SystemExit(f"history does not reproduce trainer features for {r.player_id}|{r.game_id}")
        anchor = math.floor(float(np.median([v for v, _ in pairs]))) + 0.5
        pick = int(hashlib.sha256(f"{r.player_id}|{r.game_id}".encode()).hexdigest(), 16) % len(offsets)
        for j, offset in enumerate(offsets):
            if not all_offsets and j != pick:
                continue
            line = max(0.5, anchor + offset)
            out.append({
                "player_id": r.player_id, "game_id": r.game_id, "season": int(r.season), "week": int(r.week),
                "offset": offset, "line": line, "raw": round(_probability_more(payload, pairs, line), 12),
                "y": int(float(r.target) > line), "pairs": pairs,
            })
    return pd.DataFrame(out)


def _side_frames(d: pd.DataFrame, p_more: np.ndarray) -> dict:
    """Rows where the raw model favours each side; the side's probability and outcome."""
    over = d.raw.to_numpy() > 0.5
    under = d.raw.to_numpy() < 0.5
    return {
        "OVER": (over, np.asarray(p_more)[over], d.y.to_numpy()[over]),
        "UNDER": (under, 1.0 - np.asarray(p_more)[under], 1 - d.y.to_numpy()[under]),
    }


def holdout_report(h: pd.DataFrame, coefs: list, global_ab) -> dict:
    raw, y, b = h.raw.to_numpy(), h.y.to_numpy(), _bucket(h.line)
    preds = {
        "raw_model": raw,
        "phase_a_served": 0.5 + LAMBDA_A * (raw - 0.5),
        "global_platt_ablation": _platt(global_ab, raw),
        "line_bucket_platt": np.zeros(len(h)),
    }
    for k, ab in enumerate(coefs):
        preds["line_bucket_platt"][b == k] = _platt(ab, raw[b == k])
    report = {"all": {name: _metrics(p, y) for name, p in preds.items()}, "by_side": {}, "by_bucket": {}}
    for side in ("OVER", "UNDER"):
        report["by_side"][side] = {name: _metrics(*_side_frames(h, p)[side][1:]) for name, p in preds.items()}
    for k in range(len(EDGES) + 1):
        m = b == k
        report["by_bucket"][str(k)] = {"all": {n: _metrics(p[m], y[m]) for n, p in preds.items()}}
        for side in ("OVER", "UNDER"):
            report["by_bucket"][str(k)][side] = {
                n: _metrics(*_side_frames(h[m], p[m])[side][1:]) for n, p in preds.items()
            }
    return report


def build(data_dir: Path | None):
    if data_dir is not None:
        T._download = _local_download(data_dir)
    frame, source = T._prepare()
    cfg = T.ROUTES[ROUTE]
    rows = T._featured_rows(frame, target=cfg["target"], opportunity=cfg["opportunity"])
    refit, _meta = T._artifact(ROUTE, cfg, rows, source)
    payload = refit["artifact_payload"]
    checksum = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if refit["artifact_checksum"] != ARTIFACT_CHECKSUM or checksum != ARTIFACT_CHECKSUM:
        raise SystemExit("trainer refit does not reproduce the certified artifact; refusing to build")
    _train, cal, hold = T._split(rows)
    hist = _histories(frame)
    c = replay_rows(cal, hist, payload)
    h = replay_rows(hold, hist, payload)
    h_all = replay_rows(hold, hist, payload, all_offsets=True)
    return payload, source, cal, c, h, h_all


def evidence_record(source: dict, c: pd.DataFrame, h: pd.DataFrame, h_all: pd.DataFrame) -> dict:
    anchor = WEEK1_ANCHOR[2024]
    buckets, coefs, oof = [], [], []
    b = _bucket(c.line)
    for k in range(len(EDGES) + 1):
        ck = c[b == k].sort_values(["week", "game_id", "player_id"], kind="stable")
        rows = {"week": [int(v) for v in ck.week], "line": [float(v) for v in ck.line],
                "raw": [float(v) for v in ck.raw], "y": [int(v) for v in ck.y]}
        pb, base, folds = walk_forward(rows["week"], rows["raw"], rows["y"], anchor)
        fold = np.array([sorted(set(rows["week"])).index(w) for w in rows["week"]])
        iso = C.phase_c_fit_isotonic(rows["raw"], rows["y"], fold, [week_timestamp(anchor, w) for w in rows["week"]])
        a, bb = pb.coefficients.a, pb.coefficients.b
        coefs.append((a, bb))
        oof.append((_oof(rows["week"], rows["raw"], rows["y"]), np.asarray(rows["raw"]), np.asarray(rows["y"]),
                    np.asarray(rows["week"])))
        buckets.append({
            "index": k,
            "line_low_exclusive": None if k == 0 else EDGES[k - 1],
            "line_high_inclusive": None if k == len(EDGES) else EDGES[k],
            "training_n": len(rows["raw"]),
            "coefficients": {"a": a, "b": bb},
            "walk_forward_oof_2024": {
                "folds": folds,
                "platt": {m: round(float(getattr(pb.metrics, m)), 6) for m in METRIC_KEYS},
                "phase_a_baseline": {m: round(float(getattr(base, m)), 6) for m in METRIC_KEYS},
                "promotable_vs_phase_a": pb.result is not None,
                "isotonic": {m: round(float(getattr(iso.metrics, m)), 6) for m in METRIC_KEYS},
                "isotonic_promote_over_platt": bool(C.phase_c_promote(iso.metrics, pb.metrics)),
            },
            "rows": rows,
            "rows_sha256": rows_sha256(rows),
        })
    global_ab = C._fit_platt_1d(c.raw.to_numpy(), c.y.to_numpy(float))
    line_oof, raw_all, y_all, wk_all = (np.concatenate(v) for v in zip(*oof))
    global_oof = _oof(wk_all, raw_all, y_all)
    ev = ~np.isnan(line_oof)
    if not np.array_equal(ev, ~np.isnan(global_oof)):
        raise SystemExit("walk-forward evaluable rows differ between line-bucket and global fits")
    combined_oof = {
        "line_bucket_platt": _metrics(line_oof[ev], y_all[ev]),
        "global_platt_ablation": _metrics(global_oof[ev], y_all[ev]),
        "phase_a_served": _metrics(0.5 + LAMBDA_A * (raw_all[ev] - 0.5), y_all[ev]),
        "raw_model": _metrics(raw_all[ev], y_all[ev]),
    }
    return {
        "calibrator_version": RECYDS_CALIBRATOR_VERSION,
        "calibration_method": C.CalibrationStatus.PLATT_TIME_SPLIT_V1,
        "lifecycle_state": "CHALLENGER_NOT_PROMOTED",
        "model_artifact_version": ARTIFACT_VERSION,
        "artifact_checksum": ARTIFACT_CHECKSUM,
        "stat_type": ROUTE,
        "calibrator_input": "PROBABILITY_MORE",
        "less_rule": "LESS = 1 - calibrated MORE (half-point lines only; no push mass)",
        "line_conditioning": {
            "kind": LINE_CONDITIONING,
            "edges": list(EDGES),
            "bucket_rule": "bucket k holds edges[k-1] < line <= edges[k]",
            "replay_line_rule": "max(0.5, floor(median(prior 10 receiving yards)) + 0.5 + OFFSETS[sha256(player_id|game_id) % 5])",
            "offsets": list(OFFSETS),
            "market_lines_used": False,
        },
        "cohort_kind": "HISTORICAL_REPLAY_CALIBRATION_SEASON",
        "calibration_season": 2024,
        "week1_anchor": anchor.isoformat(),
        "timestamp_rule": "week1_anchor + 7*(week-1) days at 00:00Z; ordering only",
        "source": {
            "provider": source["provider"],
            "license_id": source["license_id"],
            "bundle_hash_at_build": source["bundle_hash"],
            "assets": source["assets"],
            "training_code_sha": "baa23d502be843c5ba3ee44525be277b237bc37c",
            "trainer_refit_reproduces_artifact_checksum": True,
        },
        "buckets": buckets,
        "evidence": {
            "global_platt_ablation_coefficients_2024": {"a": global_ab[0], "b": global_ab[1]},
            "walk_forward_oof_2024_combined": combined_oof,
            "holdout_2025_one_line_per_player_game": holdout_report(h, coefs, global_ab),
            "holdout_2025_all_five_offsets": holdout_report(h_all, coefs, global_ab)["all"],
        },
        "probability_publishable": False,
        "can_execute": False,
    }


# --- lower-bound validity on the 2025 holdout (slow) -----------------------

def _inference(payload: dict, calibrator_version: str, as_of: str, line: float, p_more: float):
    from prop_distribution_contract import CertifiedBundle, CoverageDecision, LineProbabilities, RawDiscreteDistribution
    from prop_fitted_provider import CertifiedInference, ResolvedArtifact

    bundle = CertifiedBundle(
        model_artifact_version=ARTIFACT_VERSION, calibrator_version=calibrator_version,
        feature_transform_version="NFL_PROP_ROLLING_FORM_V1", specialist_version="wow.nfl-player-prop-probability-expert@1",
        certification_id="NFL-RECYDS-OFFLINE-2026-09-20", feature_schema_version="PROP_FEATURES_V1",
        training_dataset_hash="replay", training_code_sha="baa23d502be843c5ba3ee44525be277b237bc37c",
        artifact_checksum=ARTIFACT_CHECKSUM, lifecycle_state="REPLAY_ONLY", supported_sport="NFL",
        supported_stat_type=ROUTE, supported_line_min=0.0, supported_line_max=350.0,
    )
    dist = RawDiscreteDistribution(
        support={0: 1.0}, coverage=CoverageDecision(in_distribution=True, ood_score=0.0, coverage_failures=()),
        model_artifact_version=ARTIFACT_VERSION, training_code_sha=bundle.training_code_sha,
        training_dataset_hash="replay", feature_schema_version="PROP_FEATURES_V1", feature_transform_sha="t",
        feature_snapshot_hash="s", artifact_checksum=ARTIFACT_CHECKSUM, inference_timestamp=as_of,
    )
    artifact = ResolvedArtifact(artifact_id="replay", model_family="NFL_PROP_ROLLING_FITTED_V1",
                                artifact_format="JSON_NFL_PROP_ROLLING_V1", artifact_payload=payload,
                                training_rows=7398, validation_metrics={}, bundle=bundle)
    lp = LineProbabilities(line=line, probability_more=p_more, probability_less=1.0 - p_more, push_probability=0.0)
    return CertifiedInference(artifact=artifact, distribution=dist), lp


def _score_row(args):
    payload, row, seed = args
    from nfl_prop_calibration_adapter import CALIBRATOR_VERSION as PHASE_A, nfl_prop_precalibration_bootstrap_adapter
    from nfl_prop_line_platt_calibration_adapter import nfl_prop_line_platt_replay_adapter
    from prop_discrete_engine import PropCalibrationUnavailable

    as_of = week_timestamp(WEEK1_ANCHOR[2025], row["week"])
    features = {"game_log": [v for v, _ in row["pairs"]], "box_score_log": [{"opportunity": o} for _, o in row["pairs"]]}
    out = {"line": row["line"], "raw": row["raw"], "y": row["y"]}
    for name, version, fn in (("challenger", RECYDS_CALIBRATOR_VERSION, nfl_prop_line_platt_replay_adapter),
                              ("phase_a", PHASE_A, nfl_prop_precalibration_bootstrap_adapter)):
        inf, lp = _inference(payload, version, as_of, row["line"], row["raw"])
        try:
            r = fn(inf, lp.probability_more, lp, features, seed)
            out[name] = {"p": r.calibrated_probability, "lb": r.lower_bound, "ub": r.upper_bound}
            r.validate()
            out[name]["status"] = "OK"
        except PropCalibrationUnavailable as exc:
            out.setdefault(name, {})["status"] = exc.code
    return out


def _lb_validity(results: list, model: str) -> dict:
    """Realized hit rate vs mean lower bound, per side and lower-bound bin (both directions assessed)."""
    out = {}
    ok = [r for r in results if r[model].get("status") == "OK"]
    for side in ("OVER", "UNDER"):
        lb = np.array([r[model]["lb"] if side == "OVER" else 1.0 - r[model]["ub"] for r in ok])
        p = np.array([r[model]["p"] if side == "OVER" else 1.0 - r[model]["p"] for r in ok])
        hit = np.array([r["y"] if side == "OVER" else 1 - r["y"] for r in ok])
        bucket = _bucket([r["line"] for r in ok])
        bins = []
        for lo, hi in zip(LB_BINS[:-1], LB_BINS[1:]):
            m = (lb >= lo) & (lb < hi)
            if m.any():
                bins.append({"lb_bin": [lo, hi], "n": int(m.sum()), "mean_lb": round(float(lb[m].mean()), 4),
                             "mean_p": round(float(p[m].mean()), 4), "hit_rate": round(float(hit[m].mean()), 4),
                             "valid": bool(hit[m].mean() >= lb[m].mean())})
        by_line = {}
        for k in range(len(EDGES) + 1):
            m = (lb >= 0.5) & (bucket == k)
            if m.any():
                by_line[str(k)] = {"n": int(m.sum()), "mean_lb": round(float(lb[m].mean()), 4),
                                   "hit_rate": round(float(hit[m].mean()), 4), "valid": bool(hit[m].mean() >= lb[m].mean())}
        tiers = {}
        for tier, (pmin, lbmin) in {"MODEL_QUALIFIED_HOLD": (0.60, 0.55), "HIGH": (0.65, 0.60)}.items():
            m = (p >= pmin) & (lb >= lbmin)
            tiers[tier] = {"n": int(m.sum()), "mean_p": round(float(p[m].mean()), 4) if m.any() else None,
                           "mean_lb": round(float(lb[m].mean()), 4) if m.any() else None,
                           "hit_rate": round(float(hit[m].mean()), 4) if m.any() else None}
        out[side] = {"lb_bins": bins, "lb_ge_0_50_by_line_bucket": by_line, "qualification_tiers": tiers}
    return out


def bounds_report(payload: dict, h: pd.DataFrame, processes: int) -> dict:
    from multiprocessing import Pool

    tasks = [(payload, rec, 1000 + i) for i, rec in enumerate(h.to_dict("records"))]
    with Pool(processes) as pool:
        results = pool.map(_score_row, tasks, chunksize=16)
    status = {m: {} for m in ("challenger", "phase_a")}
    for r in results:
        for m in status:
            s = r[m].get("status", "MISSING")
            status[m][s] = status[m].get(s, 0) + 1
    return {
        "holdout": "2025 one replay line per player-game",
        "rows": len(results),
        "seeds": "1000 + row index (row order: week, game_id, player_id)",
        "calibration_status_counts": status,
        "challenger": _lb_validity(results, "challenger"),
        "phase_a_incumbent": _lb_validity(results, "phase_a"),
        "can_execute": False,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=None, help="directory holding stats_player_week_<season>.csv")
    ap.add_argument("--out", default=str(RECYDS_EVIDENCE_PATH))
    ap.add_argument("--bounds-report", default=None)
    ap.add_argument("--processes", type=int, default=2)
    args = ap.parse_args()

    payload, source, _cal, c, h, h_all = build(Path(args.data_dir) if args.data_dir else None)
    record = evidence_record(source, c, h, h_all)
    Path(args.out).write_text(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
    summary = {k: v for k, v in record.items() if k not in ("buckets", "source")}
    summary["buckets"] = [{k: v for k, v in b.items() if k != "rows"} for b in record["buckets"]]
    print(json.dumps(summary, indent=1))
    if args.bounds_report:
        h = h.sort_values(["week", "game_id", "player_id"], kind="stable").reset_index(drop=True)
        started = datetime.now(timezone.utc).isoformat()
        report = bounds_report(payload, h, args.processes)
        report["started_utc"], report["finished_utc"] = started, datetime.now(timezone.utc).isoformat()
        Path(args.bounds_report).write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
        print(json.dumps({k: report[k] for k in ("rows", "calibration_status_counts")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
