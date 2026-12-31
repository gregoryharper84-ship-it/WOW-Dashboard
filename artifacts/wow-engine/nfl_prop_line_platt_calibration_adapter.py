"""Phase-B line-conditional Platt challenger for NFL yardage props.

Class C challenger. NOT PROMOTED. Selected only by a certified artifact bundle
whose immutable ``calibrator_version`` equals ``RECYDS_CALIBRATOR_VERSION``.
Every production NFL prop artifact carries
``NFL_PROP_PRECALIBRATION_BOOTSTRAP_V1`` and keeps the Phase-A adapter, so
registering this module changes no live row. Promotion requires governed
review plus a separately governed artifact-bundle change.

Why line-conditional: the yardage artifact is a constant-sigma Gaussian, so
its miscalibration depends on the line. The 2024 replay fits a Platt slope of
~1.65 for lines <= 24.5 (raw too flat) and ~0.79 for lines > 64.5 (raw too
sharp). One binary map, as used for anytime-TD, cannot fit both.

Shape: one ratified 1-D Platt map (PLATT_TIME_SPLIT_V1) per fixed line
bucket, fitted on P(MORE) from a frozen historical-replay season that the
certified artifact's own trainer held out (see
scripts/build_nfl_prop_line_platt_replay_evidence.py). The candidate's line
selects the bucket; that bucket's rows are the PREDICTIVE_BOUNDS_V1 cohort.
LESS is the exact complement of calibrated MORE. Only half-point lines are
supported: integer lines carry push mass that a binary map cannot preserve.
No market odds, trends or narrative input. can_execute=false
"""
from __future__ import annotations

import hashlib
import json
import math
from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from calibration import (
    PHASE_B_MIN_N,
    PREDICTIVE_BOUNDS_METHOD_VERSION,
    SHRINKAGE_K,
    CalibrationStatus,
    HistoricalCalibrationRow,
    ModelCalibrationUnavailableError,
    PlattCoefficients,
    _compute_metrics,
    _fit_platt_1d,
    compute_predictive_bounds,
    phase_b_platt,
)
from nfl_prop_bootstrap import side_probabilities
from nfl_prop_model_adapter import _vector_from_pairs, distribution_for_vector, history_pairs
from prop_discrete_engine import PropCalibrationOutput, PropCalibrationUnavailable
from prop_distribution_contract import LineProbabilities
from prop_fitted_provider import CertifiedInference

RECYDS_CALIBRATOR_VERSION = "NFL_RECYDS_LINE_PLATT_HISTORICAL_REPLAY_V1"
RECYDS_EVIDENCE_PATH = (
    Path(__file__).resolve().parent / "data" / "wow_nfl_recyds_line_platt_replay_calibrator_v1.json"
)
LINE_CONDITIONING = "LINE_BUCKET_PLATT_V1"
COEFFICIENT_TOLERANCE = 1e-9
PHASE_A_HISTORY_N_EFF = 10.0


def rows_sha256(rows: Mapping[str, Any]) -> str:
    canonical = {k: list(rows[k]) for k in ("week", "line", "raw", "y")}
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def is_half_point(line: float) -> bool:
    doubled = float(line) * 2.0
    return math.isfinite(doubled) and abs(doubled - round(doubled)) < 1e-9 and int(round(doubled)) % 2 == 1


def week_timestamp(anchor: date, week: int) -> str:
    return (anchor + timedelta(days=7 * (int(week) - 1))).isoformat() + "T00:00:00+00:00"


def walk_forward(weeks: Sequence[int], raws: Sequence[float], ys: Sequence[int], anchor: date):
    """Phase-B walk-forward (week folds) against the Phase-A served baseline.

    Shared by the evidence builder and the load-time verifier, so a bundle is
    accepted only if the promotion criterion recomputes from its own rows.
    """
    w = np.asarray(weeks, dtype=int)
    raw = np.asarray(raws, dtype=float)
    y = np.asarray(ys, dtype=int)
    order = sorted(set(w.tolist()))
    fold = np.array([order.index(int(v)) for v in w])
    ts = [week_timestamp(anchor, int(v)) for v in w]
    lam = PHASE_A_HISTORY_N_EFF / (PHASE_A_HISTORY_N_EFF + SHRINKAGE_K)
    evaluable = fold > 0
    baseline = _compute_metrics((0.5 + lam * (raw - 0.5))[evaluable], y[evaluable].astype(float))
    return phase_b_platt(raw, y, fold, ts, baseline_metrics=baseline), baseline, len(order)


@dataclass(frozen=True)
class LineBucket:
    index: int
    line_min: float
    line_max: float
    coefficients: PlattCoefficients
    training_n: int
    rows: tuple[HistoricalCalibrationRow, ...]


@dataclass(frozen=True)
class LineReplayCalibrator:
    model_artifact_version: str
    artifact_checksum: str
    stat_type: str
    edges: tuple[float, ...]
    buckets: tuple[LineBucket, ...]

    def bucket_for(self, line: float) -> LineBucket:
        return self.buckets[bisect_left(self.edges, float(line))]


def _invalid(message: str) -> PropCalibrationUnavailable:
    return PropCalibrationUnavailable("PROP_CALIBRATOR_EVIDENCE_INVALID", message)


def _verify_bucket(spec: Mapping[str, Any], k: int, edges: tuple[float, ...], anchor: date) -> LineBucket:
    if int(spec["index"]) != k:
        raise _invalid("bucket index order mismatch")
    rows = spec["rows"]
    if rows_sha256(rows) != spec["rows_sha256"]:
        raise _invalid(f"bucket {k}: rows_sha256 does not match the frozen cohort")
    weeks, lines, raws, ys = rows["week"], rows["line"], rows["raw"], rows["y"]
    n = len(raws)
    if not (len(weeks) == len(lines) == n == len(ys)) or n != int(spec["training_n"]) or n < PHASE_B_MIN_N:
        raise _invalid(f"bucket {k}: cohort size inconsistent or below the Phase-B minimum")
    if any(not (isinstance(v, (int, float)) and 0.0 < float(v) < 1.0) for v in raws):
        raise _invalid(f"bucket {k}: raw probabilities must lie strictly inside (0,1)")
    if any(v not in (0, 1) or isinstance(v, bool) for v in ys):
        raise _invalid(f"bucket {k}: outcomes must be integer 0/1")
    if any(not is_half_point(v) or bisect_left(edges, float(v)) != k for v in lines):
        raise _invalid(f"bucket {k}: every line must be a half-point inside the bucket")
    a, b = float(spec["coefficients"]["a"]), float(spec["coefficients"]["b"])
    refit_a, refit_b = _fit_platt_1d(np.asarray(raws, dtype=float), np.asarray(ys, dtype=float))
    if not (abs(refit_a - a) <= COEFFICIENT_TOLERANCE and abs(refit_b - b) <= COEFFICIENT_TOLERANCE):
        raise _invalid(f"bucket {k}: stored Platt coefficients are not the full-data fit of the frozen cohort")
    outcome, _baseline, folds = walk_forward(weeks, raws, ys, anchor)
    if outcome.result is None:
        raise _invalid(f"bucket {k}: walk-forward Platt is not promotable over Phase A on its own rows")
    hist = tuple(
        HistoricalCalibrationRow(timestamp=week_timestamp(anchor, w), raw_probability=float(r), outcome=int(y))
        for w, r, y in zip(weeks, raws, ys)
    )
    return LineBucket(
        index=k,
        line_min=float(min(lines)),
        line_max=float(max(lines)),
        coefficients=PlattCoefficients(a=a, b=b),
        training_n=n,
        rows=hist,
    )


@lru_cache(maxsize=4)
def load_line_replay_calibrator(path: str, calibrator_version: str) -> LineReplayCalibrator:
    """Load and verify a frozen line-bucket evidence bundle; fail closed on any mismatch."""
    try:
        record = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PropCalibrationUnavailable(
            "PROP_CALIBRATOR_EVIDENCE_MISSING", f"NFL line replay calibrator evidence unreadable: {exc}"
        ) from exc
    try:
        if record["calibrator_version"] != calibrator_version:
            raise _invalid("calibrator_version mismatch")
        if record["calibration_method"] != CalibrationStatus.PLATT_TIME_SPLIT_V1:
            raise _invalid("calibration_method mismatch")
        if record["line_conditioning"]["kind"] != LINE_CONDITIONING:
            raise _invalid("line_conditioning kind mismatch")
        if record["calibrator_input"] != "PROBABILITY_MORE":
            raise _invalid("calibrator_input must be PROBABILITY_MORE")
        if record.get("can_execute") is not False:
            raise _invalid("evidence bundle must carry can_execute=false")
        edges = tuple(float(v) for v in record["line_conditioning"]["edges"])
        if not edges or list(edges) != sorted(set(edges)) or not all(is_half_point(v) for v in edges):
            raise _invalid("bucket edges must be strictly increasing half-points")
        specs = record["buckets"]
        if len(specs) != len(edges) + 1:
            raise _invalid("bucket count must equal len(edges) + 1")
        anchor = date.fromisoformat(record["week1_anchor"])
        buckets = tuple(_verify_bucket(spec, k, edges, anchor) for k, spec in enumerate(specs))
    except PropCalibrationUnavailable:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise _invalid(f"evidence bundle schema invalid: {exc}") from exc
    return LineReplayCalibrator(
        model_artifact_version=str(record["model_artifact_version"]),
        artifact_checksum=str(record["artifact_checksum"]),
        stat_type=str(record["stat_type"]).upper(),
        edges=edges,
        buckets=buckets,
    )


def _probability_more(payload: Mapping[str, Any], pairs: Sequence[tuple[float, float]], line: float) -> float:
    """Used by scripts/build_nfl_prop_line_platt_replay_evidence.py."""
    support, _ = distribution_for_vector(payload, _vector_from_pairs(pairs))
    return float(sum(p for k, p in support.items() if float(k) > line))


def nfl_prop_line_platt_replay_adapter(
    inference: CertifiedInference,
    raw_probability: float,
    line_probs: LineProbabilities,
    features: Mapping[str, Any],
    seed: int,
    *,
    evidence_path: str = str(RECYDS_EVIDENCE_PATH),
    calibrator_version: str = RECYDS_CALIBRATOR_VERSION,
) -> PropCalibrationOutput:
    calibrator = load_line_replay_calibrator(evidence_path, calibrator_version)
    bundle = inference.artifact.bundle
    if (
        bundle.artifact_checksum != calibrator.artifact_checksum
        or bundle.model_artifact_version != calibrator.model_artifact_version
        or str(bundle.supported_stat_type).upper() != calibrator.stat_type
    ):
        raise PropCalibrationUnavailable(
            "PROP_CALIBRATOR_ARTIFACT_BINDING_MISMATCH",
            "NFL line replay calibrator is bound to a different certified artifact",
        )
    line = float(line_probs.line)
    if not is_half_point(line) or float(line_probs.push_probability) != 0.0:
        raise PropCalibrationUnavailable(
            "PROP_CALIBRATOR_LINE_UNSUPPORTED",
            "NFL line replay calibrator covers half-point lines only; integer lines carry push mass",
        )
    bucket = calibrator.bucket_for(line)
    if not (bucket.line_min <= line <= bucket.line_max):
        raise PropCalibrationUnavailable(
            "PROP_CALIBRATOR_LINE_UNSUPPORTED",
            f"line {line} is outside the replay evidence range [{bucket.line_min}, {bucket.line_max}] of bucket {bucket.index}",
        )
    try:
        pairs = history_pairs(features)
    except Exception as exc:
        raise PropCalibrationUnavailable(
            "PROP_CALIBRATION_EVIDENCE_MISSING", f"NFL prop calibration history invalid: {exc}"
        ) from exc
    if len(pairs) < 10:
        raise PropCalibrationUnavailable(
            "PROP_CALIBRATION_EVIDENCE_MISSING", "NFL prop calibration requires ten prior games"
        )
    more = math.isclose(raw_probability, line_probs.probability_more, rel_tol=0.0, abs_tol=1e-10)
    payload = inference.artifact.artifact_payload

    point_more = bucket.coefficients.apply(float(line_probs.probability_more))
    try:
        bounds = compute_predictive_bounds(
            method=CalibrationStatus.PLATT_TIME_SPLIT_V1,
            historical_rows=bucket.rows,
            candidate_as_of=inference.distribution.inference_timestamp,
            candidate_draw_size=len(pairs),
            candidate_raw_from_draws=lambda draws: side_probabilities(payload, pairs, line, draws)[0],
            full_data_calibrated_probability=point_more,
            rng_seed=int(seed),
        )
    except ModelCalibrationUnavailableError as exc:
        raise PropCalibrationUnavailable("MODEL_CALIBRATION_UNAVAILABLE", str(exc)) from exc

    if more:
        point, lower, upper = point_more, bounds.lower_bound, bounds.upper_bound
    else:
        point, lower, upper = 1.0 - point_more, 1.0 - bounds.upper_bound, 1.0 - bounds.lower_bound
    return PropCalibrationOutput(
        calibration_status=CalibrationStatus.PLATT_TIME_SPLIT_V1,
        calibration_method=CalibrationStatus.PLATT_TIME_SPLIT_V1,
        calibrated_probability=point,
        lower_bound=lower,
        upper_bound=upper,
        bounds_method_version=PREDICTIVE_BOUNDS_METHOD_VERSION,
        effective_sample_size=float(len(pairs)),
    )


__all__ = [
    "LINE_CONDITIONING",
    "RECYDS_CALIBRATOR_VERSION",
    "RECYDS_EVIDENCE_PATH",
    "is_half_point",
    "load_line_replay_calibrator",
    "nfl_prop_line_platt_replay_adapter",
    "rows_sha256",
    "walk_forward",
    "week_timestamp",
]
