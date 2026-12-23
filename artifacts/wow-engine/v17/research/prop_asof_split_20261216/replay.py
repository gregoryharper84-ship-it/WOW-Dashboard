"""Replay AS_OF_PURGED_SPLIT_V1 on frozen, anonymised settled prop cohorts.

Run from artifacts/wow-engine: python v17/research/prop_asof_split_20261216/replay.py
Research only. Writes nothing, certifies nothing. can_execute=false

Line format: <event start>:<row>,<row>;<row>  (";" separates events)
  event start  minutes after 2026-08-29T00:00Z
  row          <forecast lead min> <label recorded, min after start> <raw p * 1e5><hit>
Times were exported in whole minutes. The hourly job records labels seconds before
it forecasts, so a label and a forecast in the same minute decode as label first.
Checked in the database: all 245,512 label/forecast comparisons in these cohorts
keep their true order under this decoding, and no late label becomes available.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from v17 import prop_calibrator_candidate_runtime as runtime  # noqa: E402

BASE = datetime(2026, 8, 29, tzinfo=timezone.utc)
COHORTS = {"ANYTIME_TD": "nfl_anytime_td.txt", "RECEIVING_YARDS": "nfl_receiving_yards.txt"}


def load(stat: str) -> list[runtime.RawForwardObservation]:
    rows = []
    for line in (HERE / COHORTS[stat]).read_text().strip().split("\n"):
        start, body = line.split(":")
        event = BASE + timedelta(minutes=int(start))
        for index, group in enumerate(body.split(";")):
            for item in group.split(","):
                lead, recorded, packed = (int(v) for v in item.split())
                at = (event + timedelta(minutes=recorded, seconds=-1)).isoformat()
                rows.append(runtime.RawForwardObservation(
                    prediction_id=str(len(rows)), event_id=f"{start}-{index}", player=str(len(rows)),
                    sport="NFL", stat_type=stat, line=0.5, direction="MORE",
                    raw_model_probability=packed // 10 / 1e5, outcome=packed % 10,
                    model_timestamp=(event - timedelta(minutes=lead - 1)).isoformat(),
                    settlement_timestamp=at, outcome_recorded_at=at, event_start_time=event.isoformat(),
                    feature_schema_version="", model_family="", model_artifact_version="", artifact_checksum="",
                ))
    return rows


def event_bootstrap(rows, calibrated, draws=10_000, seed=20261216):
    """80% and 95% intervals for mean Brier(calibrated) - Brier(raw), resampling whole events."""
    raw = np.array([r.raw_model_probability for r in rows]); y = np.array([r.outcome for r in rows])
    delta = (np.asarray(calibrated) - y) ** 2 - (raw - y) ** 2
    events = sorted({r.event_id for r in rows}); ids = np.array([events.index(r.event_id) for r in rows])
    total = np.bincount(ids, delta); size = np.bincount(ids)
    pick = np.random.default_rng(seed).integers(0, len(events), (draws, len(events)))
    means = total[pick].sum(1) / size[pick].sum(1)
    return dict(events=len(events), mean=round(float(delta.mean()), 5),
                ci80=np.percentile(means, [10, 90]).round(5).tolist(), ci95=np.percentile(means, [2.5, 97.5]).round(5).tolist())


def prequential(rows):
    """Score each row with a Platt fit on labels recorded before that row's own forecast (>=200)."""
    recorded = np.array([runtime._aware(r.outcome_recorded_at).timestamp() for r in rows])
    raw = np.array([r.raw_model_probability for r in rows]); y = np.array([r.outcome for r in rows])
    scored, predicted = [], []
    for row in rows:
        mask = recorded < runtime._aware(row.model_timestamp).timestamp()
        if mask.sum() >= runtime.PHASE_B_MIN_N:
            scored.append(row); predicted.append(runtime._platt_fit(raw[mask], y[mask])(row.raw_model_probability))
    return scored, predicted


def rounded(metrics):
    return metrics and {k: round(v, 5) for k, v in metrics.items()}


if __name__ == "__main__":
    for stat in COHORTS:
        rows = load(stat)
        packet = runtime.build_calibrator_candidate_packet({"sport": "NFL", "stat_type": stat, "can_execute": False}, rows)
        print(f"\n== NFL {stat}: n={len(rows)} {packet.status} {list(packet.blockers)}")
        print(f"training={packet.training_n} purged={len(packet.purged_prediction_ids)} holdout={packet.holdout_n}"
              f" ({packet.holdout_event_n} events) parameters={packet.candidate_parameters}")
        print("raw       ", rounded(packet.raw_holdout_metrics))
        print("calibrated", rounded(packet.calibrated_holdout_metrics))
        print("inner     ", {k: (v["training_n"], v["purged_n"], v["evaluable"]) for k, v in packet.inner_windows.items()}, rounded(packet.fit_oof_metrics))
        if packet.candidate_parameters:
            apply = runtime.PlattCoefficients(**packet.candidate_parameters).apply
            holdout = sorted(rows, key=lambda r: runtime._aware(r.event_start_time))[-packet.holdout_n:]
            print("holdout Brier change, event bootstrap", event_bootstrap(holdout, [apply(r.raw_model_probability) for r in holdout]))
        scored, predicted = prequential(rows)
        y = [r.outcome for r in scored]
        print("prequential n=", len(scored), "raw", rounded(runtime._metrics([r.raw_model_probability for r in scored], y)))
        print("            calibrated", rounded(runtime._metrics(predicted, y)), event_bootstrap(scored, predicted))
