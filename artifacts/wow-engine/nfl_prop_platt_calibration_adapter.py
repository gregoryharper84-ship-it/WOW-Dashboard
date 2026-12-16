"""Phase-B Platt calibration challenger for the NFL anytime-TD fitted artifact.

Class C challenger. NOT PROMOTED. This adapter is selected only by a certified
artifact bundle whose immutable ``calibrator_version`` equals
``CALIBRATOR_VERSION``. Every production NFL prop artifact today carries
``NFL_PROP_PRECALIBRATION_BOOTSTRAP_V1`` and keeps the Phase-A adapter, so
registering this module changes no live row. Promotion requires governed
review plus a separately governed artifact-bundle change.

The calibrator is fit on a frozen historical-replay cohort: the exact 2024
calibration season the certified artifact's own trainer held out, scored by
the frozen artifact payload (see scripts/build_nfl_prop_platt_replay_evidence.py).
Bounds follow ratified PREDICTIVE_BOUNDS_V1: each realization refits Platt on a
chronological bootstrap of the eligible cohort and applies it to a raw
realization from the candidate's own ten-game history bootstrap, rerun through
the same fitted artifact. No market odds, trends or narrative input.

The calibrator maps P(MORE) (P(at least one TD)); LESS is its exact
complement, so the two directions stay normalized and coherent.
can_execute=false
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from calibration import (
    PHASE_B_MIN_N,
    PREDICTIVE_BOUNDS_METHOD_VERSION,
    CalibrationStatus,
    HistoricalCalibrationRow,
    ModelCalibrationUnavailableError,
    PlattCoefficients,
    _fit_platt_1d,
    compute_predictive_bounds,
)
from nfl_prop_model_adapter import _vector_from_pairs, distribution_for_vector, history_pairs
from prop_discrete_engine import PropCalibrationOutput, PropCalibrationUnavailable
from prop_distribution_contract import LineProbabilities
from prop_fitted_provider import CertifiedInference

CALIBRATOR_VERSION = "NFL_PROP_PLATT_HISTORICAL_REPLAY_V1"
EVIDENCE_PATH = Path(__file__).resolve().parent / "data" / "wow_nfl_attd_platt_replay_calibrator_v1.json"
COEFFICIENT_TOLERANCE = 1e-9


def rows_sha256(rows: Mapping[str, Any]) -> str:
    canonical = {"week": list(rows["week"]), "raw": list(rows["raw"]), "y": list(rows["y"])}
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ReplayCalibrator:
    model_artifact_version: str
    artifact_checksum: str
    stat_type: str
    coefficients: PlattCoefficients
    training_n: int
    rows: tuple[HistoricalCalibrationRow, ...]


def _invalid(message: str) -> PropCalibrationUnavailable:
    return PropCalibrationUnavailable("PROP_CALIBRATOR_EVIDENCE_INVALID", message)


@lru_cache(maxsize=4)
def load_replay_calibrator(path: str = str(EVIDENCE_PATH)) -> ReplayCalibrator:
    """Load and verify the frozen evidence bundle; fail closed on any mismatch."""
    try:
        record = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PropCalibrationUnavailable(
            "PROP_CALIBRATOR_EVIDENCE_MISSING", f"NFL replay calibrator evidence unreadable: {exc}"
        ) from exc
    try:
        if record["calibrator_version"] != CALIBRATOR_VERSION:
            raise _invalid("calibrator_version mismatch")
        if record["calibration_method"] != CalibrationStatus.PLATT_TIME_SPLIT_V1:
            raise _invalid("calibration_method mismatch")
        if record.get("can_execute") is not False:
            raise _invalid("evidence bundle must carry can_execute=false")
        rows = record["rows"]
        if rows_sha256(rows) != record["rows_sha256"]:
            raise _invalid("rows_sha256 does not match the frozen cohort")
        weeks, raws, ys = rows["week"], rows["raw"], rows["y"]
        n = len(raws)
        if not (len(weeks) == n == len(ys)) or n != int(record["training_n"]) or n < PHASE_B_MIN_N:
            raise _invalid("cohort size is inconsistent or below the Phase-B minimum")
        if any(not (isinstance(v, (int, float)) and 0.0 < float(v) < 1.0) for v in raws):
            raise _invalid("raw probabilities must lie strictly inside (0,1)")
        if any(v not in (0, 1) or isinstance(v, bool) for v in ys):
            raise _invalid("outcomes must be integer 0/1")
        anchor = date.fromisoformat(record["week1_anchor"])
        a, b = float(record["coefficients"]["a"]), float(record["coefficients"]["b"])
    except PropCalibrationUnavailable:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise _invalid(f"evidence bundle schema invalid: {exc}") from exc

    import numpy as np

    refit_a, refit_b = _fit_platt_1d(np.asarray(raws, dtype=float), np.asarray(ys, dtype=float))
    if not (abs(refit_a - a) <= COEFFICIENT_TOLERANCE and abs(refit_b - b) <= COEFFICIENT_TOLERANCE):
        raise _invalid("stored Platt coefficients are not the full-data fit of the frozen cohort")
    hist = tuple(
        HistoricalCalibrationRow(
            timestamp=(anchor + timedelta(days=7 * (int(w) - 1))).isoformat() + "T00:00:00+00:00",
            raw_probability=float(r),
            outcome=int(y),
        )
        for w, r, y in zip(weeks, raws, ys)
    )
    return ReplayCalibrator(
        model_artifact_version=str(record["model_artifact_version"]),
        artifact_checksum=str(record["artifact_checksum"]),
        stat_type=str(record["stat_type"]).upper(),
        coefficients=PlattCoefficients(a=a, b=b),
        training_n=n,
        rows=hist,
    )


def nfl_prop_platt_replay_adapter(
    inference: CertifiedInference,
    raw_probability: float,
    line_probs: LineProbabilities,
    features: Mapping[str, Any],
    seed: int,
    *,
    evidence_path: str = str(EVIDENCE_PATH),
) -> PropCalibrationOutput:
    calibrator = load_replay_calibrator(evidence_path)
    bundle = inference.artifact.bundle
    if (
        bundle.artifact_checksum != calibrator.artifact_checksum
        or bundle.model_artifact_version != calibrator.model_artifact_version
        or str(bundle.supported_stat_type).upper() != calibrator.stat_type
    ):
        raise PropCalibrationUnavailable(
            "PROP_CALIBRATOR_ARTIFACT_BINDING_MISMATCH",
            "NFL replay calibrator is bound to a different certified artifact",
        )
    if not (0.0 < float(line_probs.line) < 1.0):
        raise PropCalibrationUnavailable(
            "PROP_CALIBRATOR_LINE_UNSUPPORTED", "NFL anytime-TD replay calibrator covers the 0.5 line only"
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
    line = float(line_probs.line)

    def candidate_sampler(rng) -> float:
        idx = rng.integers(0, len(pairs), size=len(pairs))
        support, _ = distribution_for_vector(payload, _vector_from_pairs([pairs[int(j)] for j in idx]))
        return float(sum(p for k, p in support.items() if float(k) > line))

    point_more = calibrator.coefficients.apply(float(line_probs.probability_more))
    try:
        bounds = compute_predictive_bounds(
            method=CalibrationStatus.PLATT_TIME_SPLIT_V1,
            historical_rows=calibrator.rows,
            candidate_as_of=inference.distribution.inference_timestamp,
            candidate_raw_probability_sampler=candidate_sampler,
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
    "CALIBRATOR_VERSION",
    "EVIDENCE_PATH",
    "load_replay_calibrator",
    "nfl_prop_platt_replay_adapter",
    "rows_sha256",
]
