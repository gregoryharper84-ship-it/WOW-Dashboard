"""Class C prep: dormant NBA exact-line calibrator stays fail-closed."""
from __future__ import annotations

import pytest

import prop_discrete_engine as engine
from nba_prop_exact_line_calibration_adapter import (
    BLOCKER,
    CALIBRATOR_VERSION,
    EVIDENCE_PATH,
    nba_prop_exact_line_candidate_adapter,
)
from prop_calibration_adapters import register as register_prop_calibrators
from prop_discrete_engine import PropCalibrationUnavailable
from prop_distribution_contract import LineProbabilities


def test_evidence_bundle_absent_by_design():
    assert not EVIDENCE_PATH.is_file()


def test_adapter_fails_closed_without_inventing_probability():
    line_probs = LineProbabilities(
        line=35.5,
        probability_more=0.55,
        probability_less=0.40,
        push_probability=0.05,
    )
    with pytest.raises(PropCalibrationUnavailable) as exc:
        nba_prop_exact_line_candidate_adapter(None, 0.55, line_probs, {}, 1)  # type: ignore[arg-type]
    assert exc.value.code == BLOCKER


def test_dormant_registration_resolves_only_by_named_version():
    engine.clear_prop_calibration_adapters()
    register_prop_calibrators()
    adapter = engine._CALIBRATION_ADAPTERS.get(CALIBRATOR_VERSION.upper())
    assert adapter is nba_prop_exact_line_candidate_adapter
    # Live NBA scalar candidates use UNAVAILABLE_CANDIDATE_ONLY and never select this.
    assert "UNAVAILABLE_CANDIDATE_ONLY" not in engine._CALIBRATION_ADAPTERS
    with pytest.raises(PropCalibrationUnavailable) as exc:
        adapter(
            None,  # type: ignore[arg-type]
            0.55,
            LineProbabilities(
                line=35.5,
                probability_more=0.55,
                probability_less=0.40,
                push_probability=0.05,
            ),
            {},
            1,
        )
    assert exc.value.code == BLOCKER
