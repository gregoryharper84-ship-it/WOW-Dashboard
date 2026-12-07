"""Class C challenger tests: NFL RECEIVING_YARDS line-conditional Platt replay calibrator.

The challenger is dormant (selected only by a bundle naming its calibrator
version). These tests pin: evidence integrity and load-time promotion recompute,
artifact binding, line-bucket selection, half-point-only lines, MORE/LESS
coherence, PREDICTIVE_BOUNDS_V1 ordering, typed failures, and that every live
NFL artifact still resolves to the Phase-A adapter. can_execute=false.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import calibration as C
import nfl_prop_line_platt_calibration_adapter as mod
import prop_calibration_adapters
import prop_discrete_engine as engine
from nfl_prop_calibration_adapter import CALIBRATOR_VERSION as PHASE_A_VERSION
from nfl_prop_line_platt_calibration_adapter import (
    RECYDS_CALIBRATOR_VERSION as VERSION,
    RECYDS_EVIDENCE_PATH as EVIDENCE_PATH,
    is_half_point,
    load_line_replay_calibrator,
    nfl_prop_line_platt_replay_adapter,
    rows_sha256,
)
from nfl_prop_model_adapter import distribution_for_vector, feature_vector
from prop_discrete_engine import PropCalibrationUnavailable
from prop_distribution_contract import (
    CertifiedBundle,
    CoverageDecision,
    LineProbabilities,
    RawDiscreteDistribution,
    derive_line_probabilities,
)
from prop_fitted_provider import CertifiedInference, ResolvedArtifact

RECORD = json.loads(EVIDENCE_PATH.read_text())
ARTIFACT = next(
    a for a in json.loads((EVIDENCE_PATH.parent / "wow_nfl_prop_artifacts_v1.json").read_text())
    if a["stat_type"] == "RECEIVING_YARDS"
)
PAYLOAD = ARTIFACT["artifact_payload"]


def _features(yards, targets):
    return {"game_log": list(yards), "box_score_log": [{"opportunity": t} for t in targets]}


WR1 = _features([85, 102, 64, 120, 77, 93, 58, 110, 88, 97], [9, 11, 7, 12, 8, 10, 6, 11, 9, 10])
TE3 = _features([12, 0, 8, 15, 5, 9, 0, 11, 7, 6], [2, 1, 2, 3, 1, 2, 1, 2, 2, 1])


def _load(path=EVIDENCE_PATH):
    return load_line_replay_calibrator(str(path), VERSION)


def _inference(features, line, *, checksum=ARTIFACT["artifact_checksum"],
               version=ARTIFACT["model_artifact_version"], stat="RECEIVING_YARDS", calibrator=VERSION):
    support, _ = distribution_for_vector(PAYLOAD, feature_vector(features))
    bundle = CertifiedBundle(
        model_artifact_version=version, calibrator_version=calibrator,
        feature_transform_version="NFL_PROP_ROLLING_FORM_V1", specialist_version="NFL_PROP_SPECIALIST_TEST",
        certification_id="cert-test", feature_schema_version="PROP_FEATURES_V1",
        training_dataset_hash="h", training_code_sha="baa23d50", artifact_checksum=checksum,
        lifecycle_state="PROSPECTIVE_CERTIFIED", supported_sport="NFL", supported_stat_type=stat,
        supported_line_min=0.0, supported_line_max=350.0,
    )
    dist = RawDiscreteDistribution(
        support=support, coverage=CoverageDecision(in_distribution=True, ood_score=0.0, coverage_failures=()),
        model_artifact_version=version, training_code_sha="baa23d50", training_dataset_hash="h",
        feature_schema_version="PROP_FEATURES_V1", feature_transform_sha="t", feature_snapshot_hash="s",
        artifact_checksum=checksum, inference_timestamp=datetime(2026, 12, 3, tzinfo=timezone.utc).isoformat(),
    )
    artifact = ResolvedArtifact(artifact_id="a", model_family="NFL_PROP_ROLLING_FITTED_V1",
                                artifact_format="JSON_NFL_PROP_ROLLING_V1", artifact_payload=PAYLOAD,
                                training_rows=7398, validation_metrics={}, bundle=bundle)
    return CertifiedInference(artifact=artifact, distribution=dist), derive_line_probabilities(dist, line)


def _score(features, line, direction, seed=7, **kw):
    inf, lp = _inference(features, line, **kw)
    raw = lp.probability_more if direction == "MORE" else lp.probability_less
    out = nfl_prop_line_platt_replay_adapter(inf, raw, lp, features, seed)
    out.validate()
    return out, lp


def _write(tmp_path, rec):
    p = tmp_path / "bundle.json"
    p.write_text(json.dumps(rec))
    return p


def test_evidence_bundle_integrity_and_refit():
    cal = _load()
    assert RECORD["can_execute"] is False and RECORD["lifecycle_state"] == "CHALLENGER_NOT_PROMOTED"
    assert RECORD["line_conditioning"]["market_lines_used"] is False
    assert RECORD["artifact_checksum"] == ARTIFACT["artifact_checksum"]
    assert cal.edges == (24.5, 44.5, 64.5) and len(cal.buckets) == 4
    for spec, bucket in zip(RECORD["buckets"], cal.buckets):
        assert bucket.training_n == len(bucket.rows) >= C.PHASE_B_MIN_N
        assert rows_sha256(spec["rows"]) == spec["rows_sha256"]
        assert spec["walk_forward_oof_2024"]["promotable_vs_phase_a"] is True
        # 2024 week 18 maps to 2025-01-02; every row precedes the 2025 holdout week 1.
        assert all(r.timestamp < "2025-09-04" for r in bucket.rows)
    # The line-conditioning premise: slopes differ materially across line buckets.
    slopes = [b.coefficients.b for b in cal.buckets]
    assert slopes[0] > 1.4 and slopes[-1] < 0.9


def _move_line(r):
    rows = r["buckets"][0]["rows"]
    rows["line"][0] = 30.5  # bucket 1 territory; hash recomputed so only the bucket check can catch it
    r["buckets"][0]["rows_sha256"] = rows_sha256(rows)


def _integer_line(r):
    rows = r["buckets"][1]["rows"]
    rows["line"][0] = 30.0
    r["buckets"][1]["rows_sha256"] = rows_sha256(rows)


@pytest.mark.parametrize("mutate", [
    lambda r: r["buckets"][0]["rows"]["y"].__setitem__(0, 1 - r["buckets"][0]["rows"]["y"][0]),
    lambda r: r["buckets"][2]["coefficients"].__setitem__("b", r["buckets"][2]["coefficients"]["b"] + 1e-6),
    lambda r: r.__setitem__("can_execute", True),
    lambda r: r.__setitem__("calibrator_version", "OTHER"),
    lambda r: r.__setitem__("calibrator_input", "PROBABILITY_SIDE"),
    lambda r: r["line_conditioning"].__setitem__("kind", "GLOBAL_PLATT"),
    lambda r: r["line_conditioning"].__setitem__("edges", [24.5, 44.5]),
    lambda r: r["line_conditioning"].__setitem__("edges", [24.5, 40.0, 64.5]),
    lambda r: r["buckets"][3]["rows"]["raw"].__setitem__(0, 1.0),
    lambda r: r["buckets"][1]["rows"]["week"].__setitem__(0, r["buckets"][1]["rows"]["week"][0] + 1),
    lambda r: r["buckets"].reverse(),
    _move_line,
    _integer_line,
])
def test_tampered_evidence_fails_closed(tmp_path, mutate):
    rec = json.loads(EVIDENCE_PATH.read_text())
    mutate(rec)
    with pytest.raises(PropCalibrationUnavailable) as exc:
        _load(_write(tmp_path, rec))
    assert exc.value.code == "PROP_CALIBRATOR_EVIDENCE_INVALID"


def test_bucket_not_promotable_on_its_own_rows_fails_closed(tmp_path, monkeypatch):
    real = mod.walk_forward
    calls = []

    def demote_bucket_two(weeks, raws, ys, anchor):
        calls.append(len(raws))
        outcome, base, folds = real(weeks, raws, ys, anchor)
        if len(calls) == 3:
            outcome = SimpleNamespace(result=None, metrics=outcome.metrics, coefficients=outcome.coefficients)
        return outcome, base, folds

    monkeypatch.setattr(mod, "walk_forward", demote_bucket_two)
    with pytest.raises(PropCalibrationUnavailable) as exc:
        _load(_write(tmp_path, json.loads(EVIDENCE_PATH.read_text())))
    assert exc.value.code == "PROP_CALIBRATOR_EVIDENCE_INVALID" and "bucket 2" in str(exc.value)


def test_missing_evidence_is_typed(tmp_path):
    with pytest.raises(PropCalibrationUnavailable) as exc:
        _load(tmp_path / "absent.json")
    assert exc.value.code == "PROP_CALIBRATOR_EVIDENCE_MISSING"


@pytest.mark.parametrize("kw", [
    {"checksum": "0" * 64}, {"version": "NFL_RECYDS_ROLLING_FITTED_V2"}, {"stat": "RUSHING_YARDS"},
])
def test_artifact_binding_mismatch_is_typed(kw):
    with pytest.raises(PropCalibrationUnavailable) as exc:
        _score(TE3, 14.5, "LESS", **kw)
    assert exc.value.code == "PROP_CALIBRATOR_ARTIFACT_BINDING_MISMATCH"


@pytest.mark.parametrize("features,line", [(WR1, 79.5), (TE3, 9.5)])
def test_more_less_coherent_and_ratified_bounds(features, line):
    more, lp = _score(features, line, "MORE", seed=11)
    less, _ = _score(features, line, "LESS", seed=11)
    assert lp.push_probability == 0.0
    assert more.calibrated_probability + less.calibrated_probability == pytest.approx(1.0, abs=1e-12)
    assert less.lower_bound == pytest.approx(1.0 - more.upper_bound, abs=1e-12)
    assert less.upper_bound == pytest.approx(1.0 - more.lower_bound, abs=1e-12)
    for out in (more, less):
        assert out.calibration_status == C.CalibrationStatus.PLATT_TIME_SPLIT_V1
        assert out.bounds_method_version == C.PREDICTIVE_BOUNDS_METHOD_VERSION
        assert 0 < out.lower_bound <= out.calibrated_probability <= out.upper_bound < 1
        assert out.effective_sample_size == 10.0
    bucket = _load().bucket_for(line)
    assert more.calibrated_probability == pytest.approx(bucket.coefficients.apply(lp.probability_more), abs=1e-12)


@pytest.mark.parametrize("line,index", [(0.5, 0), (24.5, 0), (25.5, 1), (44.5, 1), (45.5, 2), (64.5, 2), (65.5, 3), (133.5, 3)])
def test_line_selects_bucket_with_upper_inclusive_edges(line, index):
    assert _load().bucket_for(line).index == index


def test_calibration_is_line_conditional():
    """The same raw P(MORE) maps differently under different line buckets."""
    cal = _load()
    low, high = cal.bucket_for(14.5).coefficients, cal.bucket_for(79.5).coefficients
    assert abs(low.apply(0.75) - high.apply(0.75)) > 0.05
    a, lp_a = _score(WR1, 24.5, "MORE", seed=3)
    b, lp_b = _score(WR1, 25.5, "MORE", seed=3)
    assert a.calibrated_probability == pytest.approx(cal.buckets[0].coefficients.apply(lp_a.probability_more), abs=1e-12)
    assert b.calibrated_probability == pytest.approx(cal.buckets[1].coefficients.apply(lp_b.probability_more), abs=1e-12)


def test_no_phase_a_cap_on_well_supported_under():
    out, lp = _score(TE3, 24.5, "LESS")
    assert lp.probability_less > 0.70
    # Phase A would serve 0.357 + 0.286*raw (<= 0.643); the bucket map is not capped.
    assert out.calibrated_probability > 0.80 and out.lower_bound > 0.643


def test_deterministic_given_seed():
    a, _ = _score(WR1, 79.5, "MORE", seed=5)
    b, _ = _score(WR1, 79.5, "MORE", seed=5)
    assert (a.calibrated_probability, a.lower_bound, a.upper_bound) == (b.calibrated_probability, b.lower_bound, b.upper_bound)


@pytest.mark.parametrize("line", [30.0, 30.25, 133.5 + 1.0, 200.5])
def test_integer_and_out_of_evidence_lines_are_typed(line):
    inf, lp = _inference(WR1, line)
    with pytest.raises(PropCalibrationUnavailable) as exc:
        nfl_prop_line_platt_replay_adapter(inf, lp.probability_more, lp, WR1, 1)
    assert exc.value.code == "PROP_CALIBRATOR_LINE_UNSUPPORTED"


def test_push_mass_is_never_absorbed():
    inf, _ = _inference(WR1, 79.5)
    lp = LineProbabilities(line=79.5, probability_more=0.40, probability_less=0.59, push_probability=0.01)
    with pytest.raises(PropCalibrationUnavailable) as exc:
        nfl_prop_line_platt_replay_adapter(inf, 0.40, lp, WR1, 1)
    assert exc.value.code == "PROP_CALIBRATOR_LINE_UNSUPPORTED"


def test_short_history_is_typed():
    inf, lp = _inference(TE3, 14.5)
    short = _features([5] * 9, [2] * 9)
    with pytest.raises(PropCalibrationUnavailable) as exc:
        nfl_prop_line_platt_replay_adapter(inf, lp.probability_less, lp, short, 1)
    assert exc.value.code == "PROP_CALIBRATION_EVIDENCE_MISSING"


def test_bounds_failure_maps_to_calibration_unavailable(monkeypatch):
    def boom(**_):
        raise C.ModelCalibrationUnavailableError("no eligible rows")
    monkeypatch.setattr(mod, "compute_predictive_bounds", boom)
    with pytest.raises(PropCalibrationUnavailable) as exc:
        _score(TE3, 14.5, "LESS")
    assert exc.value.code == "MODEL_CALIBRATION_UNAVAILABLE"


def test_half_point_helper():
    assert all(is_half_point(v) for v in (0.5, 24.5, 133.5))
    assert not any(is_half_point(v) for v in (0.0, 30.0, 24.25, float("nan"), float("inf")))


def test_registration_is_dormant_for_live_artifacts():
    engine.clear_prop_calibration_adapters()
    prop_calibration_adapters.register()
    adapters = engine._CALIBRATION_ADAPTERS
    assert adapters[VERSION.upper()] is nfl_prop_line_platt_replay_adapter
    assert ARTIFACT["calibrator_version"] == PHASE_A_VERSION
    assert adapters[PHASE_A_VERSION.upper()] is not nfl_prop_line_platt_replay_adapter
    inf, lp = _inference(TE3, 14.5, calibrator=PHASE_A_VERSION)
    out = engine._calibrate(inf, lp.probability_less, lp, TE3, 3)
    assert out.calibration_status == C.CalibrationStatus.PRECALIBRATION_SHRINKAGE
    assert out.calibrated_probability <= 0.5 + (10 / 35) * 0.5 + 1e-12
