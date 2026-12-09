"""Offline passing/rushing calibration research using the existing NFL replay builder.

Run with original hash-matching NFLverse CSVs, never a live network download:
  python -I scripts/build_nfl_yardage_replay_research.py --data-dir DIR --out-dir NEW_DIR

Fixed route-specific half-point line offsets and bucket edges are experimental,
not bookmaker observations. OOF 2024 only selects the challenger; 2025 is
evaluation only. No serving adapter, artifact registry, or publication writes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_nfl_prop_line_platt_replay_evidence as replay  # noqa: E402
from nfl_prop_line_platt_calibration_adapter import is_half_point  # noqa: E402

C, T, np, pd = replay.C, replay.T, replay.np, replay.pd
ENGINE = replay.ENGINE
REGISTRY = ENGINE / "data" / "wow_nfl_prop_artifacts_v1.json"
CONFIG = {
    "PASSING_YARDS": {"edges": (224.5,), "offsets": (-40, -20, 0, 20, 40)},
    "RUSHING_YARDS": {"edges": (24.5, 64.5), "offsets": (-20, -10, 0, 10, 20)},
}
SEASONS = (*T.TRAIN_SEASONS, T.CALIBRATION_SEASON, T.HOLDOUT_SEASON)
INERT = {"can_execute": False, "probability_publishable": False}


class ResearchHold(RuntimeError):
    pass


def original_artifacts():
    records = json.loads(REGISTRY.read_text())
    result = {}
    for route in CONFIG:
        matches = [r for r in records if r.get("sport") == "NFL" and r.get("stat_type") == route]
        if len(matches) != 1:
            raise ResearchHold("NFL_YARDAGE_ORIGINAL_ARTIFACT_AMBIGUOUS")
        row = matches[0]
        payload = row["artifact_payload"]
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if (digest != row["artifact_checksum"] or row.get("can_execute") is not False
                or row.get("probability_publishable") is not False):
            raise ResearchHold("NFL_YARDAGE_ORIGINAL_ARTIFACT_INVALID")
        result[route] = row
    return result


def verified_download(data_dir, expected):
    """Read exact archived bytes; reject silent publisher updates and missing files."""
    local = replay._local_download(data_dir)

    def read(season):
        if season not in SEASONS:
            raise ResearchHold("NFL_YARDAGE_UNAPPROVED_SOURCE_SEASON")
        path = data_dir / f"stats_player_week_{season}.csv"
        if not path.is_file():
            raise ResearchHold(f"NFL_YARDAGE_ORIGINAL_SOURCE_MISSING:{season}")
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        asset = expected[str(season)]
        if actual != asset["sha256"]:
            raise ResearchHold(f"NFL_YARDAGE_ORIGINAL_SOURCE_HASH_MISMATCH:{season}")
        frame, digest, url = local(season)
        if digest != actual or len(frame) != asset["rows"]:
            raise ResearchHold(f"NFL_YARDAGE_ORIGINAL_SOURCE_READBACK_MISMATCH:{season}")
        return frame, digest, url

    return read


def verified_frame(data_dir, artifacts):
    source = [r["validation_metrics"]["source"]["source_snapshot"] for r in artifacts.values()]
    if any(s["assets"] != source[0]["assets"] or s["bundle_hash"] != source[0]["bundle_hash"] for s in source):
        raise ResearchHold("NFL_YARDAGE_SHARED_SOURCE_IDENTITY_MISMATCH")
    original = T._download
    try:
        T._download = verified_download(data_dir, source[0]["assets"])
        frame, metadata = T._prepare()
    finally:
        T._download = original
    if metadata["bundle_hash"] != source[0]["bundle_hash"]:
        raise ResearchHold("NFL_YARDAGE_SOURCE_BUNDLE_MISMATCH")
    return frame, metadata


def replay_route(route, frame, source, artifact):
    cfg = T.ROUTES[route]
    rows = T._featured_rows(frame, target=cfg["target"], opportunity=cfg["opportunity"])
    rebuilt, _ = T._artifact(route, cfg, rows, source)
    if any(rebuilt[k] != artifact[k] for k in (
        "model_artifact_version", "artifact_checksum", "training_dataset_hash"
    )):
        raise ResearchHold("NFL_YARDAGE_EXACT_MODEL_REFIT_MISMATCH")
    train, cal, hold = T._split(rows)
    expected = artifact["validation_metrics"]
    if (len(train), len(cal), len(hold)) != (
        expected["train_rows"], expected["calibration_rows"], expected["holdout_rows"]
    ):
        raise ResearchHold("NFL_YARDAGE_ORIGINAL_PARTITION_MISMATCH")
    if (set(cal.season) != {2024} or set(hold.season) != {2025}
            or set(zip(cal.player_id, cal.game_id)) & set(zip(hold.player_id, hold.game_id))):
        raise ResearchHold("NFL_YARDAGE_REPLAY_CHRONOLOGY_INVALID")
    hist = replay._histories(frame, route=route)
    params = {"offsets": CONFIG[route]["offsets"]}
    c = replay.replay_rows(cal, hist, artifact["artifact_payload"], **params)
    h = replay.replay_rows(hold, hist, artifact["artifact_payload"], **params)
    for data, season in ((c, 2024), (h, 2025)):
        if (set(data.season) != {season} or data.duplicated(["player_id", "game_id"]).any()
                or not all(is_half_point(float(x)) for x in data.line)
                or not np.all((data.raw > 0) & (data.raw < 1))
                or not set(data.y).issubset({0, 1})
                or data.line.min() < artifact["supported_line_min"]
                or data.line.max() > artifact["supported_line_max"]):
            raise ResearchHold("NFL_YARDAGE_REPLAY_ROW_INVALID")
    return c, h


def fit_policy(cal, edges):
    """Fit candidate only on 2024; fixed bucket policy can HOLD for thin data."""
    if set(cal.season) != {2024}:
        raise ResearchHold("NFL_YARDAGE_CALIBRATION_SEASON_INVALID")
    bucket_ids = np.searchsorted(edges, cal.line, side="left")
    result = {"edges": list(edges), "buckets": [], "eligible": True}
    for k in range(len(edges) + 1):
        d = cal[bucket_ids == k].sort_values(["week", "game_id", "player_id"], kind="stable")
        rows = {"week": [int(x) for x in d.week], "line": [float(x) for x in d.line],
                "raw": [float(x) for x in d.raw], "y": [int(x) for x in d.y]}
        item = {"index": k, "n": len(d), "folds": int(d.week.nunique())}
        if len(d) < C.PHASE_B_MIN_N or d.week.nunique() < 6 or d.y.nunique() != 2:
            item["status"] = "INSUFFICIENT_CALIBRATION_SUPPORT"
            result["eligible"] = False
        else:
            outcome, baseline, _ = replay.walk_forward(rows["week"], rows["raw"], rows["y"],
                                                       replay.WEEK1_ANCHOR[2024])
            a, b = outcome.coefficients.a, outcome.coefficients.b
            metrics = {m: float(getattr(outcome.metrics, m)) for m in replay.METRIC_KEYS}
            base = {m: float(getattr(baseline, m)) for m in replay.METRIC_KEYS}
            finite = all(math.isfinite(x) for x in (a, b, *metrics.values(), *base.values()))
            passed = outcome.result is not None and finite and b > 0
            item.update(status="OOF_PASS" if passed else "OOF_HOLD",
                        rows=rows, rows_sha256=replay.rows_sha256(rows))
            if finite:
                item.update(coefficients={"a": a, "b": b}, oof=metrics, baseline=base)
            result["eligible"] = result["eligible"] and passed
        result["buckets"].append(item)
    return result


def evaluate_holdout(hold, fitted):
    """Evaluate only, never fit or select using the 2025 outcomes."""
    if set(hold.season) != {2025} or not fitted["eligible"]:
        raise ResearchHold("NFL_YARDAGE_HOLDOUT_OR_FIT_INVALID")
    raw, y = hold.raw.to_numpy(), hold.y.to_numpy()
    ids = np.searchsorted(fitted["edges"], hold.line, side="left")
    calibrated = np.empty(len(hold))
    for k, bucket in enumerate(fitted["buckets"]):
        mask = ids == k
        ab = bucket["coefficients"]
        calibrated[mask] = replay._platt((ab["a"], ab["b"]), raw[mask])
    served = .5 + replay.LAMBDA_A * (raw - .5)
    groups = {"all": np.ones(len(hold), dtype=bool), "raw_more_favored": raw > .5,
              "raw_less_favored": raw < .5}
    groups.update({f"bucket_{k}": ids == k for k in range(len(fitted["buckets"]))})
    return {name: {label: replay._metrics(p[mask], y[mask])
                   for label, p in (("raw", raw), ("phase_a", served), ("challenger", calibrated))}
            for name, mask in groups.items() if mask.any()}


def research_route(route, frame, source, artifact):
    c, h = replay_route(route, frame, source, artifact)
    # Both predeclared policies are fitted before the holdout is evaluated.
    fits = {name: fit_policy(c, edges) for name, edges in (
        ("pooled", ()), ("line_conditional", CONFIG[route]["edges"])
    )}
    selected = next((name for name in ("line_conditional", "pooled") if fits[name]["eligible"]), None)
    reports = {name: evaluate_holdout(h, f) for name, f in fits.items() if f["eligible"]}
    passed = False
    if selected:
        metrics = reports[selected]["all"]
        passed = all(metrics["challenger"][m] < metrics["phase_a"][m] for m in ("brier", "log_loss"))
    return {"stat_type": route, "artifact_checksum": artifact["artifact_checksum"],
            "model_artifact_version": artifact["model_artifact_version"],
            "training_dataset_hash": artifact["training_dataset_hash"],
            "source_bundle_hash": source["bundle_hash"], "calibration_n": len(c), "holdout_n": len(h),
            "calibration_season": 2024, "holdout_season": 2025,
            "selection_uses_holdout": False, "selected_on_2024_oof": selected,
            "line_policy": {"kind": "DETERMINISTIC_SYNTHETIC_HALF_POINT_REPLAY",
                            "offsets": list(CONFIG[route]["offsets"]), "market_lines_used": False},
            "fit": fits, "holdout": reports, "bounds_status": "PREDICTIVE_BOUNDS_NOT_EVALUATED",
            "status": "RESEARCH_SCREEN_PASS" if passed else "RESEARCH_HOLD",
            "certification_status": "NOT_CERTIFIED", **INERT}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", required=True, type=Path)
    ap.add_argument("--out-dir", required=True, type=Path)
    args = ap.parse_args()
    # Never overwrite a previous receipt, never use repository data as an output directory by default.
    args.out_dir.mkdir(parents=True, exist_ok=False)
    reports = {}
    try:
        artifacts = original_artifacts()
        frame, source = verified_frame(args.data_dir, artifacts)
    except (ResearchHold, OSError, ValueError, KeyError) as exc:
        reports["source"] = {"status": "RESEARCH_HOLD", "reason": str(exc), **INERT}
    else:
        for route, artifact in artifacts.items():
            try:
                reports[route] = research_route(route, frame, source, artifact)
            except (ResearchHold, ValueError, KeyError, SystemExit) as exc:
                reports[route] = {"status": "RESEARCH_HOLD", "reason": str(exc), **INERT}
    receipt = {"routes": reports, "certification_status": "NOT_CERTIFIED", **INERT}
    (args.out_dir / "nfl_yardage_research_receipt.json").write_text(
        json.dumps(receipt, indent=2, sort_keys=True, allow_nan=False) + "\n")
    return 0 if set(reports) == set(CONFIG) and all(
        r["status"] == "RESEARCH_SCREEN_PASS" for r in reports.values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
