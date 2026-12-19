"""WOW V17 Package C regression & governance tests (Chunks 2-6)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest

from research.wow_rvi_001.rvi_package_c_challenger_specs import (
    PACKAGE_C_CHALLENGER_SPECS,
    apply_multiple_testing_correction,
    build_package_c_trainer_preflight_receipts,
)
from research.wow_rvi_001.rvi_package_c_postmortem_learning import (
    attribute_calibration_error,
    classify_and_separate_error,
    detect_recurring_failures,
    evaluate_availability_lineup_error,
    guard_no_self_event_leakage,
    reconcile_opportunity_forecast_vs_actual,
    validate_learning_patch_and_emit_receipt,
)
from research.wow_rvi_001 import rvi_package_c_prospective_validation as pv_mod
from research.wow_rvi_001.rvi_package_c_prospective_validation import (
    NCAAF_FROZEN_CHALLENGER_SPEC,
    TRUSTED_CAPTURE_PATHWAY,
    TRUSTED_SETTLEMENT_PATHWAY,
    _freeze_mapping,
    compute_ledger_snapshot_mac,
    evaluate_prospective_paired_shadow,
    open_trusted_ledger_reader_from_authenticated_snapshot,
    read_prospective_paired_records_from_trusted_ledger,
    verify_frozen_artifact_binding,
)
from research.wow_rvi_001.rvi_package_c_scorecard import (
    M1_M12_WEIGHTS,
    compute_sport_m1_m12_scorecard,
)
from v17.si_opportunity_contract import (
    CROSS_SPORT_CONTRACT_HOLD,
    CROSS_SPORT_CONTRACT_READY,
    SPORT_OPPORTUNITY_FEATURE_CONTRACTS,
    validate_opportunity_feature_observations,
)

SHA64 = "a" * 64


def test_chunk2_ncaaf_artifact_binding_and_prospective_rejects_historical_replay(monkeypatch):
    art = b'{"model":"NCAAF_CHA_fd6d1c07ff3e2eb2"}'
    cal = b'{"calibrator":"NCAAF_CAL_a2cdbc92395c5e01"}'
    corpus_bytes = b'{"corpus":"ncaaf_frozen_v1"}'
    corpus_sha = sha256(corpus_bytes).hexdigest()
    test_key = b"wow-v17-test-prospective-key-32bytes"
    snap_key = test_key
    monkeypatch.setenv(pv_mod.ATTESTATION_KEY_ENV_VAR, test_key.decode("utf-8"))
    spec = _freeze_mapping({
        **NCAAF_FROZEN_CHALLENGER_SPEC,
        "historical_corpus_sha256": corpus_sha,
        "challenger_artifact_sha256": sha256(art).hexdigest(),
        "calibrator_sha256": sha256(cal).hexdigest(),
        "freeze_timestamp_utc": "2026-12-01T00:00:00+00:00",
    })
    monkeypatch.setattr(pv_mod, "NCAAF_FROZEN_CHALLENGER_SPEC", spec)
    ok = verify_frozen_artifact_binding(
        artifact_bytes=art,
        expected_artifact_sha256=sha256(art).hexdigest(),
        calibrator_bytes=cal,
        expected_calibrator_sha256=sha256(cal).hexdigest(),
        corpus_bytes=corpus_bytes,
        expected_corpus_sha256=corpus_sha,
        spec=spec,
        attestation_key=test_key,
    )
    assert ok["binding_verified"] is True
    assert ok["promotion_authorized"] is False
    assert ok["can_execute"] is False

    bad = verify_frozen_artifact_binding(
        artifact_bytes=art,
        expected_artifact_sha256="0" * 64,
        calibrator_bytes=cal,
        expected_calibrator_sha256=sha256(cal).hexdigest(),
        corpus_bytes=b"tampered",
        expected_corpus_sha256=corpus_sha,
        spec=spec,
        attestation_key=test_key,
    )
    assert bad["binding_verified"] is False
    assert "ARTIFACT_SHA256_MISMATCH" in bad["blockers"]
    assert "CORPUS_BINDING_MISMATCH" in bad["blockers"]

    # Historical replay MUST NEVER be accepted as prospective shadow!
    base = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
    hist_records = [
        {
            "event_id": f"NCAAF_{i}",
            "evidence_origin": "HISTORICAL_RECONSTRUCTION",
            "captured_at_utc": (base + timedelta(hours=i * 6 - 3)).isoformat(),
            "incumbent_cutoff_utc": (base + timedelta(hours=i * 6 - 1)).isoformat(),
            "challenger_cutoff_utc": (base + timedelta(hours=i * 6 - 1)).isoformat(),
            "event_start_time_utc": (base + timedelta(hours=i * 6)).isoformat(),
            "incumbent_probability": 0.55,
            "challenger_probability": 0.80,
            "target": 1,
            "features_complete": True,
        }
        for i in range(60)
    ]
    res_hist = evaluate_prospective_paired_shadow(
        hist_records, binding_receipt=ok, spec=spec, attestation_key=test_key
    )
    assert res_hist["disposition"] == "PROSPECTIVE_HOLD_VIOLATION"
    assert "HISTORICAL_REPLAY_REJECTED_AS_PROSPECTIVE" in res_hist["blockers"]
    assert res_hist["distinct_prospective_events"] == 0

    # Authentic prospective records paired via sealed trusted ledger adapter pass for owner review
    inc_caps, cha_caps, settlements = [], [], []
    for i in range(55):
        y = 1 if i % 2 == 0 else 0
        ev_start = base + timedelta(hours=i * 12)
        cap_t = (ev_start - timedelta(hours=3)).isoformat()
        cut_t = (ev_start - timedelta(hours=1)).isoformat()
        stl_t = (ev_start + timedelta(hours=4)).isoformat()
        eid = f"NCAAF_P_{i}"
        inc_caps.append({
            "source_pathway": TRUSTED_CAPTURE_PATHWAY,
            "event_id": eid,
            "capture_id": f"CAP_INC_{i}",
            "artifact_version": spec["deployed_incumbent_version"],
            "artifact_digest": spec["deployed_incumbent_checksum"],
            "captured_at_utc": cap_t,
            "information_cutoff_utc": cut_t,
            "event_start_time_utc": ev_start.isoformat(),
            "probability": 0.55 if y == 1 else 0.45,
        })
        cha_caps.append({
            "source_pathway": TRUSTED_CAPTURE_PATHWAY,
            "event_id": eid,
            "capture_id": f"CAP_CHA_{i}",
            "artifact_id": spec["challenger_artifact_id"],
            "artifact_digest": ok["artifact_sha256"],
            "captured_at_utc": cap_t,
            "information_cutoff_utc": cut_t,
            "event_start_time_utc": ev_start.isoformat(),
            "probability": 0.82 if y == 1 else 0.18,
            "features_complete": True,
        })
        settlements.append({
            "source_pathway": TRUSTED_SETTLEMENT_PATHWAY,
            "event_id": eid,
            "settlement_id": f"STL_{i}",
            "settled_at_utc": stl_t,
            "event_start_time_utc": ev_start.isoformat(),
            "target": y,
        })
    snap_mac = compute_ledger_snapshot_mac(
        snapshot_hmac_key=snap_key,
        capture_pathway=TRUSTED_CAPTURE_PATHWAY,
        settlement_pathway=TRUSTED_SETTLEMENT_PATHWAY,
        incumbent_captures=inc_caps,
        challenger_captures=cha_caps,
        official_settlements=settlements,
    )
    reader = open_trusted_ledger_reader_from_authenticated_snapshot(
        snapshot_hmac_key=snap_key,
        snapshot_mac=snap_mac,
        incumbent_captures=inc_caps,
        challenger_captures=cha_caps,
        official_settlements=settlements,
    )
    adapted = read_prospective_paired_records_from_trusted_ledger(
        reader,
        binding_receipt=ok,
        spec=spec,
        attestation_key=test_key,
    )
    assert adapted["adapter_status"] == "PAIRED_READY"
    res_ok = evaluate_prospective_paired_shadow(
        adapted["paired_records"],
        binding_receipt=ok,
        spec=spec,
        attestation_key=test_key,
    )
    assert res_ok["disposition"] == "PROSPECTIVE_ACCEPTED_FOR_OWNER_REVIEW"
    assert res_ok["production_shadow_activated"] is False
    assert res_ok["promotion_authorized"] is False
    assert res_ok["can_execute"] is False


def test_chunk3_12_sport_feature_contracts_and_typed_blockers():
    assert len(SPORT_OPPORTUNITY_FEATURE_CONTRACTS) == 12
    # Available NBA observed fact passes
    ok = validate_opportunity_feature_observations(
        "NBA",
        [{
            "feature_name": "confirmed_rotations",
            "value": 8,
            "observation_kind": "OBSERVED_FACT",
            "source_rights_authorized": True,
            "available_at_utc": "2026-12-10T18:00:00Z",
        }],
        forecast_cutoff_utc="2026-12-10T23:00:00Z",
    )
    assert ok["status"] == CROSS_SPORT_CONTRACT_READY

    # Unavailable Golf/Soccer xG feature MUST emit typed blocker, never accept synthetic substitute
    blocked = validate_opportunity_feature_observations(
        "SOCCER",
        [{
            "feature_name": "expected_goals",
            "value": 1.65,
            "observation_kind": "ESTIMATED_OPPORTUNITY",
            "source_rights_authorized": True,
            "available_at_utc": "2026-12-10T10:00:00Z",
        }],
        forecast_cutoff_utc="2026-12-10T15:00:00Z",
    )
    assert blocked["status"] == CROSS_SPORT_CONTRACT_HOLD
    assert "OPPORTUNITY_SOURCE_UNAVAILABLE:SOCCER_XG" in blocked["typed_blockers"]

    # Synthetic substitute & post-cutoff timestamp rejected
    bad = validate_opportunity_feature_observations(
        "MLB",
        [
            {
                "feature_name": "pitch_count",
                "value": 95,
                "observation_kind": "OBSERVED_FACT",
                "source_rights_authorized": True,
                "is_synthetic_substitute": True,
                "available_at_utc": "2026-12-10T10:00:00Z",
            },
            {
                "feature_name": "bullpen_exposure",
                "value": 0.4,
                "observation_kind": "OBSERVED_FACT",
                "source_rights_authorized": True,
                "available_at_utc": "2026-12-10T23:30:00Z",
            },
        ],
        forecast_cutoff_utc="2026-12-10T23:00:00Z",
    )
    assert bad["status"] == CROSS_SPORT_CONTRACT_HOLD
    assert "OPPORTUNITY_FABRICATED_VALUE_REJECTED:pitch_count" in bad["typed_blockers"]
    assert "OPPORTUNITY_PREGAME_AVAILABILITY_VIOLATION:bullpen_exposure" in bad["typed_blockers"]


def test_chunk4_challenger_preflight_and_holm_bonferroni_multiple_testing():
    assert set(PACKAGE_C_CHALLENGER_SPECS.keys()) == {"NBA", "NHL", "NCAAB", "SOCCER", "MLB"}
    preflight = build_package_c_trainer_preflight_receipts()
    assert preflight["lane_count"] == 5
    assert preflight["fitting_invoked_count"] == 0
    for sport, rec in preflight["receipts"].items():
        assert rec["fitting_invoked"] is False
        assert rec["preflight_status"] == "PREFLIGHT_READY_AWAITING_RENEWED_FITTING_AUTHORIZATION"

    mtc = apply_multiple_testing_correction(
        {"NCAAF": 0.0001, "NBA": 0.04, "NHL": 0.90, "NCAAB": 0.25, "SOCCER": 0.70, "MLB": 0.30},
        alpha=0.05,
    )
    assert mtc["decisions"]["NCAAF"]["passes_fwer_control"] is True
    # NBA raw p=0.04 fails Holm threshold 0.05/5 = 0.01
    assert mtc["decisions"]["NBA"]["passes_fwer_control"] is False


def test_chunk5_postmortem_learning_10_point_system_and_no_self_event_leakage():
    recon = reconcile_opportunity_forecast_vs_actual(
        sport="NBA", event_id="NBA_1", participant_id="P1",
        forecast_opportunity={"minutes": 34.0}, actual_opportunity={"minutes": 18.0},
    )
    assert recon["opportunity_miss_detected"] is True

    avail = evaluate_availability_lineup_error(forecast_active=True, actual_active=True, forecast_starter=True, actual_starter=False)
    assert avail["error_class"] == "ROTATION_OR_ROLE_REGIME_SHIFT"

    cls_data = classify_and_separate_error(root_cause_category="SOURCE_FRESHNESS_AND_INTEGRITY_ERROR")
    assert cls_data["error_domain"] == "SETTLEMENT_OR_DATA_ERROR"
    assert cls_data["retrain_eligible_domain"] is False

    cls_model = classify_and_separate_error(
        root_cause_category="OPPORTUNITY_PROJECTION_ERROR", availability_error=avail, opportunity_reconciliation=recon
    )
    assert cls_model["error_domain"] == "MODEL_OR_OPPORTUNITY_ERROR"
    assert "INVESTIGATE_OPPORTUNITY_FEATURE:minutes" in cls_model["feature_learning_hypotheses"]

    cal_attr = attribute_calibration_error([
        {"probability": 0.65, "target": 0, "direction": "MORE"},
        {"probability": 0.35, "target": 1, "direction": "LESS"},
    ])
    assert "MORE" in cal_attr["by_direction"] and "LESS" in cal_attr["by_direction"]

    recurring = detect_recurring_failures([
        {"sport": "NFL", "market_family": "PLAYER_PROP", "root_cause_category": "CALIBRATION_DRIFT", "event_id": f"E{i}"}
        for i in range(4)
    ], min_recurrence=3)
    assert recurring["recurring_detected"] is True

    # Self-event leakage MUST auto-reject patch
    leak = guard_no_self_event_leakage(postmortem_event_ids=["EV_1"], target_pregame_event_ids=["EV_1", "EV_2"])
    assert leak["leakage_free"] is False

    base = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
    future_rows = [
        {
            "event_id": f"FUT_{i}",
            "event_start_time_utc": (base + timedelta(days=i + 1)).isoformat(),
            "direction": "HOME",
            "target": 1 if i % 2 == 0 else 0,
            "incumbent_probability": 0.55 if i % 2 == 0 else 0.45,
            "challenger_probability": 0.54 if i % 2 == 0 else 0.46,  # worse -> auto-rejected!
        }
        for i in range(25)
    ]
    rejected_patch = validate_learning_patch_and_emit_receipt(
        sport="NBA", market_family="OUTRIGHT_WINNER", handoff_id="HO_NBA_1",
        postmortem_event_ids=["PAST_1"], postmortem_cutoff_utc=base.isoformat(),
        future_rows=future_rows, incumbent_artifact_id="INC", patched_challenger_id="CHA_BAD",
        corpus_sha256=SHA64, min_events=10, min_rows=20, bootstrap_resamples=100,
    )
    assert rejected_patch["patch_disposition"] == "LEARNING_PATCH_AUTO_REJECTED"
    assert rejected_patch["learning_complete"] is False


def test_chunk6_weighted_m1_m12_scorecard_separates_framework_from_empirical_and_production():
    assert sum(M1_M12_WEIGHTS.values()) == 100
    all_true = {k: True for k in M1_M12_WEIGHTS}
    emp_ncaaf = {k: True for k in ("M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8", "M9", "M11")}
    sc = compute_sport_m1_m12_scorecard(
        "NCAAF", framework_flags=all_true, empirical_flags=emp_ncaaf, prospective_verified=False
    )
    assert sc["framework_completion_pct"] == 100.0
    assert sc["predictive_acceptance_pct"] == 100.0
    # Without authentic prospective shadow, M10 & M12 cannot be credited as production ready!
    assert sc["production_readiness_pct"] == 0.0
    assert sc["empirical_overall_pct"] == 90.0
    assert sc["promotion_authorized"] is False
