"""Class C challenger tests: NFL anytime-TD Phase-B Platt replay calibrator.

The challenger is dormant (selected only by a bundle naming its calibrator
version). These tests pin: evidence integrity, artifact binding, MORE/LESS
coherence, PREDICTIVE_BOUNDS_V1 ordering, typed failures, and that every live
NFL artifact still resolves to the Phase-A adapter. can_execute=false.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

import calibration as C
import prop_calibration_adapters
import prop_discrete_engine as engine
from nfl_prop_calibration_adapter import CALIBRATOR_VERSION as PHASE_A_VERSION
from nfl_prop_model_adapter import distribution_for_vector, feature_vector
from nfl_prop_platt_calibration_adapter import (
    CALIBRATOR_VERSION,
    EVIDENCE_PATH,
    load_replay_calibrator,
    nfl_prop_platt_replay_adapter,
    rows_sha256,
)
from prop_discrete_engine import PropCalibrationUnavailable
from prop_distribution_contract import (
    CertifiedBundle,
    CoverageDecision,
    LineProbabilities,
    RawDiscreteDistribution,
)
from prop_fitted_provider import CertifiedInference, ResolvedArtifact

RECORD = json.loads(EVIDENCE_PATH.read_text())
PAYLOAD = {
    "coef": [0.244833449972, 0.021691287357, 0.040147413566, 0.017930408177, 0.246545889502, 0.120902100668],
    "intercept": -1.326814503658,
    "stat_type": "ANYTIME_TD",
    "model_kind": "BERNOULLI_LOGISTIC_BLEND_V1",
    "feature_mean": [0.232462399824, 0.227884509825, 0.225052146229, 6.940717971237, 6.896278405972, 6.825886485893],
    "model_family": "NFL_PROP_ROLLING_FITTED_V1",
    "feature_names": ["l10_stat_mean", "l5_stat_mean", "last_stat", "l10_opportunity_mean", "l5_opportunity_mean", "last_opportunity"],
    "feature_scale": [0.181397118887, 0.223633144562, 0.417616663588, 4.960680923079, 5.142900782588, 5.940365405717],
    "min_prior_games": 10,
    "blend_weight_fitted": 0.9,
    "max_abs_z_for_coverage": 6.0,
    "feature_transform_version": "NFL_PROP_ROLLING_FORM_V1",
}


def _features(tds, opp):
    return {"game_log": list(tds), "box_score_log": [{"opportunity": o} for o in opp]}


LOW_USAGE = _features([0] * 10, [3, 2, 4, 3, 2, 3, 4, 2, 3, 3])          # strong LESS
HIGH_USAGE = _features([1, 1, 0, 1, 1, 1, 0, 1, 1, 1], [22, 25, 19, 24, 26, 23, 21, 25, 24, 22])


def _inference(features, *, checksum=RECORD["artifact_checksum"], version=RECORD["model_artifact_version"],
               stat="ANYTIME_TD", calibrator=CALIBRATOR_VERSION):
    support, _ = distribution_for_vector(PAYLOAD, feature_vector(features))
    bundle = CertifiedBundle(
        model_artifact_version=version, calibrator_version=calibrator,
        feature_transform_version="NFL_PROP_ROLLING_FORM_V1", specialist_version="NFL_PROP_SPECIALIST_TEST",
        certification_id="cert-test", feature_schema_version="PROP_FEATURES_V1",
        training_dataset_hash="h", training_code_sha="baa23d50", artifact_checksum=checksum,
        lifecycle_state="PROSPECTIVE_CERTIFIED", supported_sport="NFL", supported_stat_type=stat,
        supported_line_min=0.0, supported_line_max=1.5,
    )
    dist = RawDiscreteDistribution(
        support=support, coverage=CoverageDecision(in_distribution=True, ood_score=0.0, coverage_failures=()),
        model_artifact_version=version, training_code_sha="baa23d50", training_dataset_hash="h",
        feature_schema_version="PROP_FEATURES_V1", feature_transform_sha="t", feature_snapshot_hash="s",
        artifact_checksum=checksum, inference_timestamp=datetime(2026, 12, 3, tzinfo=timezone.utc).isoformat(),
    )
    artifact = ResolvedArtifact(artifact_id="a", model_family="NFL_PROP_ROLLING_FITTED_V1",
                                artifact_format="JSON_NFL_PROP_ROLLING_V1", artifact_payload=PAYLOAD,
                                training_rows=9109, validation_metrics={}, bundle=bundle)
    p_more = float(support.get(1, 0.0))
    return CertifiedInference(artifact=artifact, distribution=dist), LineProbabilities(
        line=0.5, probability_more=p_more, probability_less=1.0 - p_more, push_probability=0.0)


def _score(features, direction, seed=7, **kw):
    inf, lp = _inference(features, **kw)
    raw = lp.probability_more if direction == "MORE" else lp.probability_less
    out = nfl_prop_platt_replay_adapter(inf, raw, lp, features, seed)
    out.validate()
    return out, lp


def test_evidence_bundle_integrity_and_refit():
    cal = load_replay_calibrator()
    assert RECORD["can_execute"] is False and RECORD["lifecycle_state"] == "CHALLENGER_NOT_PROMOTED"
    assert cal.training_n == len(cal.rows) == 4321 >= C.PHASE_B_MIN_N
    assert rows_sha256(RECORD["rows"]) == RECORD["rows_sha256"]
    assert RECORD["evidence"]["phase_b_walk_forward_oof_2024"]["promotable_vs_phase_a"] is True
    assert RECORD["evidence"]["phase_c_isotonic_oof_2024"]["promote_over_platt"] is False
    assert all(r.timestamp < "2026-01-01" for r in cal.rows)


@pytest.mark.parametrize("mutate", [
    lambda r: r["rows"]["y"].__setitem__(0, 1 - r["rows"]["y"][0]),
    lambda r: r["coefficients"].__setitem__("a", r["coefficients"]["a"] + 1e-6),
    lambda r: r.__setitem__("can_execute", True),
    lambda r: r.__setitem__("calibrator_version", "OTHER"),
    lambda r: r["rows"]["raw"].__setitem__(0, 1.0),
    # timestamp-only tamper leaves the Platt refit unchanged; only the row hash catches it
    lambda r: r["rows"]["week"].__setitem__(0, r["rows"]["week"][0] + 1),
])
def test_tampered_evidence_fails_closed(tmp_path, mutate):
    rec = json.loads(EVIDENCE_PATH.read_text())
    mutate(rec)
    p = tmp_path / "bundle.json"
    p.write_text(json.dumps(rec))
    with pytest.raises(PropCalibrationUnavailable) as exc:
        load_replay_calibrator(str(p))
    assert exc.value.code == "PROP_CALIBRATOR_EVIDENCE_INVALID"


def test_missing_evidence_is_typed(tmp_path):
    with pytest.raises(PropCalibrationUnavailable) as exc:
        load_replay_calibrator(str(tmp_path / "absent.json"))
    assert exc.value.code == "PROP_CALIBRATOR_EVIDENCE_MISSING"


@pytest.mark.parametrize("kw", [
    {"checksum": "0" * 64}, {"version": "NFL_ATTD_ROLLING_FITTED_V2"}, {"stat": "RECEIVING_YARDS"},
])
def test_artifact_binding_mismatch_is_typed(kw):
    with pytest.raises(PropCalibrationUnavailable) as exc:
        _score(LOW_USAGE, "LESS", **kw)
    assert exc.value.code == "PROP_CALIBRATOR_ARTIFACT_BINDING_MISMATCH"


def test_more_less_coherent_and_ratified_bounds():
    more, lp = _score(HIGH_USAGE, "MORE", seed=11)
    less, _ = _score(HIGH_USAGE, "LESS", seed=11)
    assert more.calibrated_probability + less.calibrated_probability == pytest.approx(1.0, abs=1e-12)
    assert less.lower_bound == pytest.approx(1.0 - more.upper_bound, abs=1e-12)
    assert less.upper_bound == pytest.approx(1.0 - more.lower_bound, abs=1e-12)
    for out in (more, less):
        assert out.calibration_status == C.CalibrationStatus.PLATT_TIME_SPLIT_V1
        assert out.bounds_method_version == C.PREDICTIVE_BOUNDS_METHOD_VERSION
        assert 0 < out.lower_bound <= out.calibrated_probability <= out.upper_bound < 1
        assert out.effective_sample_size == 10.0
    cal = load_replay_calibrator()
    assert more.calibrated_probability == pytest.approx(cal.coefficients.apply(lp.probability_more), abs=1e-12)


def test_no_phase_a_cap_on_well_supported_less():
    out, lp = _score(LOW_USAGE, "LESS")
    assert lp.probability_less > 0.80
    # Phase A would serve 0.357 + 0.286*raw (<= 0.643); Platt keeps the raw scale.
    assert out.calibrated_probability > 0.75 and out.lower_bound > 0.65


def test_deterministic_given_seed():
    a, _ = _score(HIGH_USAGE, "MORE", seed=5)
    b, _ = _score(HIGH_USAGE, "MORE", seed=5)
    assert (a.lower_bound, a.upper_bound) == (b.lower_bound, b.upper_bound)


def test_short_history_and_unsupported_line_are_typed():
    inf, lp = _inference(LOW_USAGE)
    short = _features([0] * 9, [3] * 9)
    with pytest.raises(PropCalibrationUnavailable) as exc:
        nfl_prop_platt_replay_adapter(inf, lp.probability_less, lp, short, 1)
    assert exc.value.code == "PROP_CALIBRATION_EVIDENCE_MISSING"
    bad = LineProbabilities(line=1.5, probability_more=0.01, probability_less=0.99, push_probability=0.0)
    with pytest.raises(PropCalibrationUnavailable) as exc:
        nfl_prop_platt_replay_adapter(inf, 0.99, bad, LOW_USAGE, 1)
    assert exc.value.code == "PROP_CALIBRATOR_LINE_UNSUPPORTED"


def test_bounds_failure_maps_to_calibration_unavailable(monkeypatch):
    import nfl_prop_platt_calibration_adapter as mod

    def boom(**_):
        raise C.ModelCalibrationUnavailableError("no eligible rows")
    monkeypatch.setattr(mod, "compute_predictive_bounds", boom)
    with pytest.raises(PropCalibrationUnavailable) as exc:
        _score(LOW_USAGE, "LESS")
    assert exc.value.code == "MODEL_CALIBRATION_UNAVAILABLE"


def test_registration_is_dormant_for_live_artifacts():
    engine.clear_prop_calibration_adapters()
    prop_calibration_adapters.register()
    adapters = engine._CALIBRATION_ADAPTERS
    assert adapters[CALIBRATOR_VERSION.upper()] is nfl_prop_platt_replay_adapter
    # Live NFL artifacts carry the Phase-A version and must keep resolving to it.
    assert adapters[PHASE_A_VERSION.upper()] is not nfl_prop_platt_replay_adapter
    inf, lp = _inference(LOW_USAGE, calibrator=PHASE_A_VERSION)
    out = engine._calibrate(inf, lp.probability_less, lp, LOW_USAGE, 3)
    assert out.calibration_status == C.CalibrationStatus.PRECALIBRATION_SHRINKAGE
    assert out.calibrated_probability <= 0.5 + (10 / 35) * 0.5 + 1e-12
