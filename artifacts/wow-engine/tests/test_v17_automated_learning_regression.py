"""WOW-V17-ARCH-001-J acceptance tests. Synthetic fixtures: software testing only,
never evidence of real model performance."""
from __future__ import annotations

import random

import pytest

from v17 import champion_challenger_gate as gate
from v17 import challenger_evaluator as ce
from v17 import learning_governance as gov
from v17 import training_corpus_integrity as tci

SHA_A, SHA_B, SHA_C, SHA_D = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)
IDENT = {
    "incumbent": {"model_id": "inc", "model_sha256": SHA_A, "calibrator_id": "ic", "calibrator_sha256": SHA_B},
    "challenger": {"model_id": "ch", "model_sha256": SHA_C, "calibrator_id": "cc", "calibrator_sha256": SHA_D},
}
SPLIT = {"train_end": "2026-01-01T00:00:00Z", "calibration_end": "2026-02-01T00:00:00Z",
         "evaluation_start": "2026-03-01T00:00:00Z"}
F, S = "2026-03-02T18:00:00Z", "2026-03-02T23:00:00Z"


def _row(i, inc, ch, y, **kw):
    return {"row_id": f"r{i}", "official_event_id": f"E{i}", "market_family": "SYN_WINNER",
            "cohort": ce.PROSPECTIVE, "incumbent_p": inc, "challenger_p": ch, "outcome": y,
            "forecast_at": F, "settled_at": S, "incumbent_lower": max(0.01, inc - 0.15),
            "challenger_lower": max(0.01, ch - 0.15), **kw}


def _better(n=400, seed=3):
    rng, rows = random.Random(seed), []
    for i in range(n):
        t = rng.uniform(0.2, 0.8)
        y = 1 if rng.random() < t else 0
        noisy = min(0.97, max(0.03, t + rng.uniform(-0.3, 0.3)))
        rows.append(_row(i, noisy, t, y))
    return rows


def _validate(rows, **kw):
    return gate.validate_challenger(identity=kw.pop("identity", IDENT), split=kw.pop("split", SPLIT), rows=rows, **kw)


def _corpus_rec(eid, family="F1", version=SHA_A, **kw):
    base = {"model_family": family, "event_id": eid, "features": {"x": 1.0, "y": 2.0},
            "outcome": 1, "event_time": "2026-01-10T00:00:00Z", "source_manifest_sha256": version,
            "stored_at": "2026-02-01T00:00:00Z", "provenance_class": tci.ARCHIVED_PREGAME,
            "archived_at": "2026-01-09T00:00:00Z"}
    base.update(kw)
    return base


# 1. duplicate-event leakage
def test_duplicate_event_shares_one_partition_and_leak_is_detected():
    recs = [_corpus_rec("E1"), _corpus_rec("E1", version=SHA_B, stored_at="2026-03-01T00:00:00Z"), _corpus_rec("E2", event_time="2026-01-20T00:00:00Z")]
    parts = tci.assign_partitions(recs, {"train_end": "2026-01-15T00:00:00Z", "calibration_end": "2026-02-01T00:00:00Z"})
    assert parts == {"F1:E1": "train", "F1:E2": "calibration"}  # event-level: both reps share E1's split
    naive = {"a": {"model_family": "F1", "event_id": "E1", "partition": "train"},
             "b": {"model_family": "F1", "event_id": "E1", "partition": "evaluation"}}
    assert tci.partition_leakage(recs, naive)[0]["code"] == "DUPLICATE_EVENT_CROSSES_PARTITIONS"
    dup_eval = [_row(1, 0.6, 0.7, 1), _row(2, 0.6, 0.7, 1, official_event_id="E1")]
    assert "EVENT_ID_DUPLICATED:rows" in _validate(dup_eval)["reasons"]


# 2. source checksum mismatch
def test_source_checksum_mismatch_rejects_replay_and_history_is_preserved():
    reg = {"m1": SHA_A}
    assert tci.check_replay_binding({"manifest_id": "m1", "source_manifest_sha256": SHA_B}, reg) == ["SOURCE_CHECKSUM_MISMATCH"]
    assert tci.check_replay_binding({"manifest_id": "m1", "source_manifest_sha256": SHA_A}, reg) == []
    assert tci.check_replay_binding({"manifest_id": "nope", "source_manifest_sha256": SHA_A}, reg) == ["REPLAY_MANIFEST_NOT_REGISTERED"]
    recs = [_corpus_rec("E1"), _corpus_rec("E1", version=SHA_B, stored_at="2026-03-01T00:00:00Z")]
    assert tci.source_version_history(recs)[("F1", "E1")] == [SHA_A, SHA_B]
    assert len(recs) == 2  # nothing deleted
    assert tci.audit_corpus(recs)["multi_manifest_events"] == 1


# 3. conflicting settlement labels
def test_conflicting_outcome_labels_block_fit():
    recs = [_corpus_rec("E1"), _corpus_rec("E1", version=SHA_B, outcome=0)]
    a = tci.audit_corpus(recs, boundaries={"train_end": "2026-01-15T00:00:00Z", "calibration_end": "2026-02-01T00:00:00Z"})
    assert a["conflicts"][0]["code"] == "CONFLICTING_OUTCOME"
    assert a["fit_ready"] is False
    # conflicting features and event time are caught too
    assert tci.find_conflicts([_corpus_rec("E1"), _corpus_rec("E1", features={"x": 9})])[0]["code"] == "CONFLICTING_FEATURES"
    with pytest.raises(ValueError, match="CONFLICTING_EVENT_TIME"):
        tci.assign_partitions([_corpus_rec("E1"), _corpus_rec("E1", event_time="2026-01-11T00:00:00Z")],
                              {"train_end": "2026-01-15T00:00:00Z", "calibration_end": "2026-02-01T00:00:00Z"})


# 4. accuracy improves, log loss worse
def test_accuracy_gain_with_worse_log_loss_is_rejected():
    rows = [_row(i, 0.45, 0.55, 1) for i in range(100)]
    rows += [_row(100 + i, 0.9, 0.02 if i < 10 else 0.9, 1) for i in range(200)]
    res = _validate(rows)
    pro = res["packet"]["cohorts"][ce.PROSPECTIVE]
    assert pro["harm"]["wrong_rows_fixed"] > pro["harm"]["flipped_to_wrong"]  # accuracy up
    assert pro["log_loss"]["challenger"] > pro["log_loss"]["incumbent"]       # log loss worse
    assert res["verdict"] == gate.REJECTED
    assert "IMPROVEMENT_NOT_ESTABLISHED:log_loss" in res["reasons"]
    assert gov.decide_level({"observations": [], "challenger_evidence": {"verdict": res["verdict"]}})["level"] == "L0"


# 5. insufficient sample
def test_insufficient_evaluation_sample_rejected_even_when_better():
    res = _validate(_better(60))
    assert res["verdict"] == gate.REJECTED
    assert any(r.startswith("INSUFFICIENT_EVALUATION_SAMPLE") for r in res["reasons"])
    assert _validate(_better(400))["verdict"] == gate.ELIGIBLE  # positive control (synthetic)


# 6. constant / unavailable opportunity features
def test_constant_missing_and_default_filled_features_detected():
    recs = [_corpus_rec(f"E{i}", features={"const": 5, "gone": None, "dflt": 0.0 if i < 8 else 1.0, "ok": float(i)}) for i in range(10)]
    q = tci.feature_quality(recs, defaults={"dflt": 0.0})
    assert "CONSTANT" in q["const"]["flags"]
    assert {"MISSING", "UNAVAILABLE"} <= set(q["gone"]["flags"])
    assert "DEFAULT_FILLED" in q["dflt"]["flags"]
    assert q["ok"]["flags"] == []
    leak = [_corpus_rec("E1", feature_as_of={"x": "2026-01-10T00:00:00Z"})]
    assert tci.audit_corpus(leak)["post_event_leakage"][0]["code"] == "POST_EVENT_FEATURE"
    assert tci.fitted_eligibility(_corpus_rec("E1", provenance_class=tci.RECONSTRUCTED)) is False


# 7. incumbent preservation
def test_incumbent_preserved_when_challenger_harms_correct_predictions():
    rows = [_row(i, 0.8, 0.3, 1) for i in range(60)] + [_row(60 + i, 0.8, 0.8, 1) for i in range(240)]
    res = _validate(rows)
    assert res["verdict"] == gate.REJECTED
    assert "INCUMBENT_CORRECT_PREDICTIONS_HARMED" in res["reasons"]
    ident = _validate(_better(400), identity={"incumbent": IDENT["incumbent"], "challenger": IDENT["incumbent"]})
    assert "IDENTITY_CHALLENGER_IDENTICAL_TO_INCUMBENT" in ident["reasons"]
    bad_split = _validate(_better(400), split={**SPLIT, "evaluation_start": "2026-01-15T00:00:00Z"})
    assert "CHRONOLOGY_EVALUATION_NOT_AFTER_CALIBRATION" in bad_split["reasons"]
    assert "EVENT_SETS_NOT_IDENTICAL" in gate.check_event_matching([{"official_event_id": "A"}], [{"official_event_id": "B"}])


# 8. unauthorized promotion
def test_promotion_is_always_refused_and_manual_penalty_blocked():
    obs = [{"observation_key": f"k{i}", "event_id": f"E{i}", "source_verified": True} for i in range(12)]
    good = {"observations": obs, "patch_hypothesis": True,
            "challenger_evidence": {"verdict": gate.ELIGIBLE, "metrics": {"brier_diff_ci_high": -0.01, "log_loss_diff_ci_high": -0.01}}}
    d = gov.decide_level(good)
    assert d["level"] == "L4" and d["eligible_for_independent_review"] and d["can_execute"] is False
    refused = gov.request_promotion(good)
    assert refused["promoted"] is False and "INDEPENDENT_REVIEW_RECEIPT_MISSING" in refused["reasons"]
    assert gov.request_promotion(good, authorization={"independent_review_receipt": "x"})["promoted"] is False
    penalty = gov.decide_level({**good, "proposes_manual_probability_penalty": True})
    assert penalty["level"] != "L4" and "MANUAL_PROBABILITY_PENALTY_FORBIDDEN" in penalty["blockers"]
    # slip copies count once; isolated outcomes and unverified sources do not advance
    assert gov.independent_observations(obs + obs[:5]) == obs
    assert gov.decide_level({"observations": obs[:1]})["level"] == "L1"
    unver = gov.decide_level({"observations": [{**o, "source_verified": False} for o in obs], "patch_hypothesis": True})
    assert unver["level"] == "L1" and "UNVERIFIED_SOURCE_EVIDENCE_EXCLUDED_FROM_FITTING" in unver["blockers"]
    acc_only = gov.decide_level({**good, "challenger_evidence": {"verdict": gate.ELIGIBLE, "metrics": {"accuracy_improved": True}}})
    assert acc_only["level"] == "L3" and "PROPER_SCORING_IMPROVEMENT_NOT_ESTABLISHED" in acc_only["blockers"]
    regress = gov.decide_level({**good, "challenger_evidence": {**good["challenger_evidence"], "incumbent_regression": True}})
    assert regress["level"] == "L3"


def test_multiclass_paired_metrics_and_inert_flags():
    pairs = [{"incumbent_p": [0.4, 0.3, 0.3], "challenger_p": [0.7, 0.15, 0.15], "outcome_index": 0} for _ in range(30)]
    m = gate.evaluate_multiclass(pairs, n_classes=3)
    assert m["brier"]["challenger"] < m["brier"]["incumbent"]
    with pytest.raises(ce.EvaluatorInputError):
        gate.evaluate_multiclass([{"incumbent_p": [0.5, 0.5, 0.5], "challenger_p": [0.7, 0.2, 0.1], "outcome_index": 0}], n_classes=3)
    r = _validate(_better(400))
    assert r["can_execute"] is False and r["automatic_promotion"] is False
