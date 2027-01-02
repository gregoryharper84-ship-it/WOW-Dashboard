"""Dormant NBA exact-line calibration challenger. Class C prep. NOT PROMOTED.

Selected only when a certified artifact bundle's immutable ``calibrator_version``
equals ``CALIBRATOR_VERSION``. Live NBA scalar candidates still carry
``UNAVAILABLE_CANDIDATE_ONLY`` (#2285), so registering this module changes no
live row and invents no calibrated probability.

No frozen exact-line evidence bundle exists yet. Until a governed cohort is
settled under authorized PropLine FINAL_STATS (after #1563 + owner receipts)
and an out-of-sample fit is reviewed, this adapter fails closed.

can_execute=false
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from prop_discrete_engine import PropCalibrationUnavailable
from prop_distribution_contract import LineProbabilities
from prop_fitted_provider import CertifiedInference

CALIBRATOR_VERSION = "NBA_PROP_EXACT_LINE_CANDIDATE_V1"
EVIDENCE_PATH = Path(__file__).resolve().parent / "data" / "wow_nba_prop_exact_line_calibrator_v1.json"
BLOCKER = "NBA_PROP_EXACT_LINE_CALIBRATION_EVIDENCE_MISSING"


def nba_prop_exact_line_candidate_adapter(
    inference: CertifiedInference,
    raw_probability: float,
    line_probs: LineProbabilities,
    features: Mapping[str, Any],
    seed: int,
):
    """Fail closed until a reviewed exact-line evidence bundle is present."""
    del inference, raw_probability, line_probs, features, seed
    if not EVIDENCE_PATH.is_file():
        raise PropCalibrationUnavailable(
            BLOCKER,
            "NBA exact-line calibrator evidence bundle is absent; "
            "candidate-only registration must not invent calibrated probability.",
        )
    # A future protected change may load and verify a frozen bundle here.
    # Until then even a present file is treated as unreviewed.
    raise PropCalibrationUnavailable(
        "NBA_PROP_EXACT_LINE_CALIBRATION_UNREVIEWED",
        "NBA exact-line calibrator evidence is present but not reviewed for promotion.",
    )


__all__ = [
    "BLOCKER",
    "CALIBRATOR_VERSION",
    "EVIDENCE_PATH",
    "nba_prop_exact_line_candidate_adapter",
]
