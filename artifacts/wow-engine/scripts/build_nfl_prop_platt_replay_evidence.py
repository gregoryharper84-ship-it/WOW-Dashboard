"""Build the frozen historical-replay Platt evidence bundle for the NFL
anytime-TD fitted artifact (Class C challenger; nothing here promotes it).

Reproduces the exact 2024 calibration-season rows that the artifact's own
trainer (scripts/train_nfl_props.py, code SHA baa23d50) held out, scores them
with the frozen certified payload through the production adapter math, fits
Phase-B Platt scaling on 2024 only, and records 2025-holdout evidence.

The trainer refit must reproduce the certified artifact checksum bit for bit,
otherwise the build fails closed. Source: nflverse stats_player (CC-BY-4.0).

Usage (network required, research/offline only):
    python scripts/build_nfl_prop_platt_replay_evidence.py
can_execute=false
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date, timedelta
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ENGINE), str(ENGINE / "scripts")]

import numpy as np  # noqa: E402

import calibration as C  # noqa: E402
import train_nfl_props as T  # noqa: E402
from nfl_prop_model_adapter import expected_value  # noqa: E402
from nfl_prop_platt_calibration_adapter import (  # noqa: E402
    CALIBRATOR_VERSION,
    EVIDENCE_PATH,
    rows_sha256,
)

ROUTE = "ANYTIME_TD"
ARTIFACT_VERSION = "NFL_ATTD_ROLLING_FITTED_V1_2026_09_20"
ARTIFACT_CHECKSUM = "b193c279c8f3ccd4b365bafa95a19dcd21c0035e8ef5391f2af61463dbc8516d"
WEEK1_ANCHOR = {2024: date(2024, 9, 5), 2025: date(2025, 9, 4)}


def _metrics(pred, y):
    m = C._compute_metrics(np.asarray(pred, float), np.asarray(y, float))
    return {k: round(float(getattr(m, k)), 6) for k in ("brier", "log_loss", "ece", "calibration_bias")}


def _ts(season: int, week: int) -> str:
    return (WEEK1_ANCHOR[season] + timedelta(days=7 * (int(week) - 1))).isoformat() + "T00:00:00+00:00"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(EVIDENCE_PATH))
    args = ap.parse_args()

    frame, source = T._prepare()
    cfg = T.ROUTES[ROUTE]
    rows = T._featured_rows(frame, target=cfg["target"], opportunity=cfg["opportunity"])
    refit, _meta = T._artifact(ROUTE, cfg, rows, source)
    payload = refit["artifact_payload"]
    checksum = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if refit["artifact_checksum"] != ARTIFACT_CHECKSUM or checksum != ARTIFACT_CHECKSUM:
        raise SystemExit("trainer refit does not reproduce the certified artifact; refusing to build")
    _train, cal, hold = T._split(rows)

    def raw(df):
        vecs = df.loc[:, list(T.FEATURE_NAMES)].to_numpy(dtype=float)
        return np.array([round(expected_value(payload, tuple(v))[0], 12) for v in vecs])

    rc, yc, wc = raw(cal), cal["target"].to_numpy(int), cal["week"].to_numpy(int)
    rh, yh = raw(hold), hold["target"].to_numpy(int)

    weeks = sorted(set(wc.tolist()))
    fold = np.array([weeks.index(w) for w in wc])
    ts = [_ts(2024, w) for w in wc]
    lam_a = 10.0 / (10.0 + C.SHRINKAGE_K)
    ev = fold > 0
    base = C._compute_metrics((0.5 + lam_a * (rc - 0.5))[ev], yc[ev].astype(float))
    pb = C.phase_b_platt(rc, yc, fold, ts, baseline_metrics=base)
    iso = C.phase_c_fit_isotonic(rc, yc, fold, ts)
    a, b = pb.coefficients.a, pb.coefficients.b
    platt_h = C._sigmoid(a + b * C._safe_logit(rh))

    record = {
        "calibrator_version": CALIBRATOR_VERSION,
        "calibration_method": C.CalibrationStatus.PLATT_TIME_SPLIT_V1,
        "lifecycle_state": "CHALLENGER_NOT_PROMOTED",
        "model_artifact_version": ARTIFACT_VERSION,
        "artifact_checksum": ARTIFACT_CHECKSUM,
        "stat_type": ROUTE,
        "calibrator_input": "PROBABILITY_MORE",
        "cohort_kind": "HISTORICAL_REPLAY_CALIBRATION_SEASON",
        "calibration_season": 2024,
        "week1_anchor": WEEK1_ANCHOR[2024].isoformat(),
        "timestamp_rule": "week1_anchor + 7*(week-1) days at 00:00Z; ordering only",
        "source": {
            "provider": source["provider"],
            "license_id": source["license_id"],
            "bundle_hash_at_build": source["bundle_hash"],
            "assets": source["assets"],
            "training_code_sha": "baa23d502be843c5ba3ee44525be277b237bc37c",
            "trainer_refit_reproduces_artifact_checksum": True,
        },
        "training_n": int(len(rc)),
        "coefficients": {"a": a, "b": b},
        "evidence": {
            "phase_b_walk_forward_oof_2024": {
                "platt": {k: round(float(getattr(pb.metrics, k)), 6) for k in ("brier", "log_loss", "ece", "calibration_bias")},
                "phase_a_baseline": {k: round(float(getattr(base, k)), 6) for k in ("brier", "log_loss", "ece", "calibration_bias")},
                "promotable_vs_phase_a": pb.result is not None,
                "folds": len(weeks),
            },
            "phase_c_isotonic_oof_2024": {
                "metrics": {k: round(float(getattr(iso.metrics, k)), 6) for k in ("brier", "log_loss", "ece", "calibration_bias")},
                "promote_over_platt": bool(C.phase_c_promote(iso.metrics, pb.metrics)),
            },
            "holdout_2025_probability_more": {
                "rows": int(len(rh)),
                "raw": _metrics(rh, yh),
                "phase_a_served": _metrics(0.5 + lam_a * (rh - 0.5), yh),
                "platt": _metrics(platt_h, yh),
                "isotonic": _metrics(iso.model.predict(rh), yh),
            },
        },
        "rows": {"week": [int(w) for w in wc], "raw": [float(r) for r in rc], "y": [int(v) for v in yc]},
        "probability_publishable": False,
        "can_execute": False,
    }
    record["rows_sha256"] = rows_sha256(record["rows"])
    Path(args.out).write_text(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
    print(json.dumps({k: v for k, v in record.items() if k not in ("rows", "source")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
