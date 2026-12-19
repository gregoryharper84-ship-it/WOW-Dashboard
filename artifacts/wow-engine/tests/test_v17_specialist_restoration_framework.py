"""Comprehensive & adversarial tests for the WOW V17 Specialist Restoration Framework
and all six sport-specific adapters (NBA, NCAAF, NCAAB, NHL, Soccer 1X2, Tennis ATP/WTA).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import math
import random
import pytest

from v17.specialist_restoration_framework import (
    CalibratorBinding,
    DatasetRecord,
    FeatureSchemaManifest,
    IndependentAcceptanceRecord,
    RestorationFrameworkError,
    RestorationStage,
    SourceProvenanceAttestation,
    TERMINAL_AUTHORITY,
    apply_binary_calibration_and_bounds,
    build_dataset_manifest,
    build_restoration_dashboard,
    canonical_sha256,
    evaluate_restoration_gates,
    score_with_receipt,
    split_chronologically,
    verify_artifact_bundle,
    verify_calibrator_binding,
    verify_scoring_receipt_readback,
)
from v17.specialist_restoration_adapters import (
    NBASpecialistAdapter,
    NCAABSpecialistAdapter,
    NCAAFSpecialistAdapter,
    NHLSpecialistAdapter,
    SoccerLeagueSpecialistAdapter,
    TennisTourSpecialistAdapter,
    build_six_sport_adapter_registry,
    classify_tennis_settlement,
    normalize_ncaab_event_clock,
    normalize_soccer_club_name,
)


def _synthetic_binary_records(
    feature_order: tuple[str, ...],
    *,
    n: int = 400,
    seed: int = 17,
    prefix: str = "EVT",
    include_retirements: bool = False,
) -> list[DatasetRecord]:
    rng = random.Random(seed)
    base_dt = datetime(2024, 1, 1, 18, 0, tzinfo=timezone.utc)
    records: list[DatasetRecord] = []
    for i in range(n):
        ev_dt = base_dt + timedelta(hours=12 * i)
        as_of_dt = ev_dt - timedelta(hours=2)
        settled_dt = ev_dt + timedelta(hours=3)
        feats = {fname: rng.uniform(-1.5, 1.5) for fname in feature_order}
        # Strong deterministic signal on first two features so holdout beats baseline
        logit = 1.8 * feats[feature_order[0]] - 1.4 * feats[feature_order[1]]
        p = 1.0 / (1.0 + math.exp(-logit))
        y = 1 if rng.random() < p else 0
        status = "OFFICIAL_COMPLETED"
        if include_retirements and i % 25 == 0:
            status = "RETIREMENT_HOLD"
        records.append(
            DatasetRecord(
                event_id=f"{prefix}-{i:05d}",
                season=2024 + (i // 150),
                event_start_utc=ev_dt,
                feature_as_of_utc=as_of_dt,
                label_settled_at_utc=settled_dt,
                features=feats,
                outcome=y,
                source_manifest_sha256=canonical_sha256({"src": prefix, "i": i}),
                settlement_status=status,
            )
        )
    return records


def _synthetic_soccer_1x2_records(
    feature_order: tuple[str, ...],
    *,
    n: int = 450,
    seed: int = 42,
    league: str = "EPL",
) -> list[DatasetRecord]:
    rng = random.Random(seed)
    base_dt = datetime(2023, 8, 12, 14, 0, tzinfo=timezone.utc)
    records: list[DatasetRecord] = []
    for i in range(n):
        ev_dt = base_dt + timedelta(hours=18 * i)
        as_of_dt = ev_dt - timedelta(hours=2)
        settled_dt = ev_dt + timedelta(hours=3)
        feats = {fname: rng.uniform(-1.5, 1.5) for fname in feature_order}
        diff = 1.5 * feats[feature_order[0]] - 1.5 * feats[feature_order[1]]
        z_home = 0.4 + diff
        z_draw = 0.2 - 0.5 * abs(diff)
        z_away = -0.2 - diff
        m = max(z_home, z_draw, z_away)
        exps = [math.exp(z_home - m), math.exp(z_draw - m), math.exp(z_away - m)]
        s = sum(exps)
        probs = [e / s for e in exps]
        u = rng.random()
        if u < probs[0]:
            outcome = "HOME"
        elif u < probs[0] + probs[1]:
            outcome = "DRAW"
        else:
            outcome = "AWAY"
        records.append(
            DatasetRecord(
                event_id=f"{league}-{i:05d}",
                season=2023 + (i // 150),
                event_start_utc=ev_dt,
                feature_as_of_utc=as_of_dt,
                label_settled_at_utc=settled_dt,
                features=feats,
                outcome=outcome,
                source_manifest_sha256=canonical_sha256({"src": league, "i": i}),
            )
        )
    return records


# ---------------------------------------------------------------------------
# 1. Six-Sport End-to-End Restoration & Governance Tests
# ---------------------------------------------------------------------------


def test_six_sport_adapter_registry_covers_all_cohorts() -> None:
    reg = build_six_sport_adapter_registry()
    expected_keys = {
        ("NBA", "NBA"),
        ("NCAAF", "NCAAF"),
        ("NCAAB", "NCAAB"),
        ("NHL", "NHL"),
        ("SOCCER", "EPL"),
        ("SOCCER", "LALIGA"),
        ("SOCCER", "LIGUE_1"),
        ("SOCCER", "SERIE_A"),
        ("SOCCER", "BUNDESLIGA"),
        ("TENNIS", "ATP"),
        ("TENNIS", "WTA"),
    }
    assert set(reg.keys()) == expected_keys


def test_nba_lane_preserves_existing_qualifying_artifact_without_retraining() -> None:
    adapter = NBASpecialistAdapter()
    records = _synthetic_binary_records(adapter.schema.feature_order, n=500, seed=101, prefix="NBA")
    prov = SourceProvenanceAttestation(
        source_policy_id=adapter.source_policy_id,
        source_review_status="REQUIRED",
        settlement_rules_verified=False,
        raw_source_archive_verified=False,
    )
    first = adapter.restore_from_records(
        records=records,
        training_code_sha="a" * 40,
        provenance=prov,
        min_holdout_n=80,
    )
    # Re-run passing existing_bundle — must preserve exact checksum without refitting
    reused = adapter.restore_from_records(
        records=records,
        training_code_sha="b" * 40,
        provenance=prov,
        existing_bundle=first.bundle,
        existing_calibrator=first.calibrator,
        min_holdout_n=80,
    )
    assert reused.bundle.artifact_checksum == first.bundle.artifact_checksum
    assert reused.calibrator.calibration_artifact_sha256 == first.calibrator.calibration_artifact_sha256
    assert reused.reliability.passes_calibration_gates is True
    assert reused.packet.highest_stage == RestorationStage.LOWER_BOUND_VALIDATED
    assert reused.packet.complete is False
    assert reused.packet.can_execute is False
    assert reused.packet.terminal_authority == TERMINAL_AUTHORITY
    assert any(b.code == "SOURCE_PROVENANCE_NOT_ACCEPTED" for b in reused.packet.blockers)


def test_ncaaf_lane_binds_calibrator_and_emits_verifiable_scoring_receipt() -> None:
    adapter = NCAAFSpecialistAdapter()
    records = _synthetic_binary_records(adapter.schema.feature_order, n=500, seed=202, prefix="NCAAF")
    prov = SourceProvenanceAttestation(
        source_policy_id=adapter.source_policy_id,
        source_review_status="PASS",
        settlement_rules_verified=True,
        raw_source_archive_verified=True,
    )
    res = adapter.restore_from_records(
        records=records,
        training_code_sha="58bae1abe971" + "0" * 28,
        provenance=prov,
        min_holdout_n=80,
    )
    assert res.packet.highest_stage == RestorationStage.SOURCE_ACCEPTED
    assert any(b.code == "SIRT_ACCEPTANCE_PENDING" for b in res.packet.blockers)

    receipt = score_with_receipt(
        run_id="canary-ncaaf-001",
        event_id="NCAAF-TEST-1",
        features=records[-1].features,
        bundle=res.bundle,
        calibrator=res.calibrator,
    )
    verify_scoring_receipt_readback(receipt)
    assert receipt.can_execute is False
    assert receipt.probability_publishable is False
    assert receipt.frozen_vector_sha256 == receipt.consumed_vector_sha256


def test_ncaab_clock_normalizer_and_monotonic_wilson_bounds() -> None:
    # Conflicting clock regression: naive 19:00 Eastern in winter == 00:00 next day UTC
    dt_utc = normalize_ncaab_event_clock("2025-11-19T19:00:00")
    assert dt_utc == datetime(2025, 11, 20, 0, 0, tzinfo=timezone.utc)
    # Already-aware UTC string stays unchanged
    assert normalize_ncaab_event_clock("2025-11-20T00:00:00Z") == dt_utc

    # Bin-edge inversion regression (NCAAB bin 0 / bin 9 wilson_lower > raw_min)
    adapter = NCAABSpecialistAdapter()
    records = _synthetic_binary_records(adapter.schema.feature_order, n=500, seed=303, prefix="NCAAB")
    prov = SourceProvenanceAttestation(
        source_policy_id=adapter.source_policy_id,
        source_review_status="REQUIRED",
        settlement_rules_verified=True,
        raw_source_archive_verified=True,
    )
    res = adapter.restore_from_records(
        records=records,
        training_code_sha="b465c930454f" + "0" * 28,
        provenance=prov,
        min_holdout_n=80,
    )
    assert res.calibrator.calibration_method == "EMPIRICAL_WILSON_BINS_V1"
    assert res.reliability.ordering_violations == 0
    assert res.reliability.passes_calibration_gates is True

    # Explicitly test a synthetic inverted bin gets clamped monotonically
    inverted_cal = CalibratorBinding(
        calibrator_version="NCAAB_INVERTED_TEST",
        calibration_method="SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1",
        bounds_method_version="SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1",
        model_artifact_version=res.bundle.model_artifact_version,
        artifact_checksum=res.bundle.artifact_checksum,
        calibration_rows=500,
        calibration_payload={
            "bins": [
                {
                    "raw_min": 0.5001,
                    "raw_max": 0.5500,
                    "calibrated_probability": 0.5010,
                    "wilson_lower": 0.5040,  # exceeds calibrated_probability!
                    "wilson_upper": 0.5860,
                }
            ]
        },
        calibration_artifact_sha256="dummy",
    )
    bounds = apply_binary_calibration_and_bounds(0.5010, inverted_cal)
    assert bounds.clamped_for_monotonicity is True
    assert 0.0 <= bounds.lower_bound <= bounds.calibrated_probability <= bounds.upper_bound <= 1.0


def test_nhl_lane_uses_wilson_bins_and_holds_on_source_review() -> None:
    adapter = NHLSpecialistAdapter()
    records = _synthetic_binary_records(adapter.schema.feature_order, n=500, seed=404, prefix="NHL")
    prov = SourceProvenanceAttestation(
        source_policy_id="NHL_PUBLIC_WEB_API",
        source_review_status="REQUIRED",
        settlement_rules_verified=False,
        raw_source_archive_verified=False,
    )
    res = adapter.restore_from_records(
        records=records,
        training_code_sha="42e2d189dec5" + "0" * 28,
        provenance=prov,
        min_holdout_n=80,
    )
    assert res.calibrator.calibration_method == "EMPIRICAL_WILSON_BINS_V1"
    assert res.packet.highest_stage == RestorationStage.LOWER_BOUND_VALIDATED
    assert any(b.code == "SOURCE_PROVENANCE_NOT_ACCEPTED" for b in res.packet.blockers)


def test_soccer_lane_enforces_per_league_1x2_and_forbids_global_calibrator() -> None:
    with pytest.raises(RestorationFrameworkError) as exc:
        SoccerLeagueSpecialistAdapter("GLOBAL")
    assert exc.value.code == "SOCCER_GLOBAL_OR_UNKNOWN_LEAGUE_FORBIDDEN"

    assert normalize_soccer_club_name("FC Bayern München") == "bayern munchen"
    assert normalize_soccer_club_name("Atlético Madrid CF") == "atletico madrid"

    epl = SoccerLeagueSpecialistAdapter("EPL")
    records = _synthetic_soccer_1x2_records(epl.schema.feature_order, n=500, seed=505, league="EPL")
    prov = SourceProvenanceAttestation(
        source_policy_id="OPENFOOTBALL_CC0_RESULTS_V1",
        source_review_status="PASS",
        settlement_rules_verified=True,
        raw_source_archive_verified=True,
    )
    res = epl.restore_from_records(
        records=records,
        training_code_sha="194aad2d3274" + "0" * 28,
        provenance=prov,
        min_holdout_n=75,
    )
    assert res.bundle.outcome_space == "THREE_WAY_1X2"
    assert res.calibrator.calibration_method == "TEMPERATURE_SCALE_CHRONOLOGICAL_V1"
    assert res.reliability.passes_calibration_gates is True

    receipt = score_with_receipt(
        run_id="canary-epl-001",
        event_id="EPL-TEST-1",
        features=records[-1].features,
        bundle=res.bundle,
        calibrator=res.calibrator,
    )
    verify_scoring_receipt_readback(receipt)
    assert set(receipt.probabilities.keys()) == {"HOME", "DRAW", "AWAY"}
    total_p = sum(v["calibrated"] for v in receipt.probabilities.values())
    assert abs(total_p - 1.0) < 1e-4


def test_tennis_lane_separates_atp_wta_and_filters_retirements_walkovers() -> None:
    with pytest.raises(RestorationFrameworkError) as exc:
        TennisTourSpecialistAdapter("COMBINED")
    assert exc.value.code == "TENNIS_UNSUPPORTED_TOUR"

    assert classify_tennis_settlement("6-4 6-3") == "OFFICIAL_COMPLETED"
    assert classify_tennis_settlement("6-4 2-1 RET") == "RETIREMENT_HOLD"
    assert classify_tennis_settlement("W/O") == "WALKOVER_VOID"

    atp = TennisTourSpecialistAdapter("ATP")
    raw_records = _synthetic_binary_records(
        atp.schema.feature_order, n=525, seed=606, prefix="ATP", include_retirements=True
    )
    kept, excluded = atp.filter_completed_matches(raw_records)
    assert excluded == 21
    assert len(kept) == 504

    prov = SourceProvenanceAttestation(
        source_policy_id=atp.source_policy_id,
        source_review_status="PASS",
        settlement_rules_verified=True,
        raw_source_archive_verified=True,
    )
    res = atp.restore_from_records(
        records=raw_records,
        training_code_sha="58bae1abe971" + "0" * 28,
        provenance=prov,
        min_holdout_n=80,
    )
    assert res.manifest.row_count == 504
    assert res.bundle.classes == ("PLAYER2", "PLAYER1")
    assert res.reliability.passes_calibration_gates is True


# ---------------------------------------------------------------------------
# 2. Adversarial & Fail-Closed Security / Governance Tests
# ---------------------------------------------------------------------------


def test_rejects_temporal_leakage_and_label_straddling() -> None:
    adapter = NCAAFSpecialistAdapter()
    records = _synthetic_binary_records(adapter.schema.feature_order, n=300, seed=707)

    # Feature as_of >= event_start must fail closed
    leaked = list(records)
    leaked[10] = replace(leaked[10], feature_as_of_utc=leaked[10].event_start_utc)
    with pytest.raises(RestorationFrameworkError) as exc:
        build_dataset_manifest(
            sport="NCAAF",
            league="NCAAF",
            source_policy_id="TEST",
            records=leaked,
            schema=adapter.schema,
        )
    assert exc.value.code == "TEMPORAL_LEAKAGE_DETECTED"

    # Train label settled after calibration start must fail closed
    straddled = list(records)
    t_end = int(len(straddled) * 0.60)
    cal_start = straddled[t_end].event_start_utc
    straddled[t_end - 1] = replace(
        straddled[t_end - 1], label_settled_at_utc=cal_start + timedelta(minutes=5)
    )
    with pytest.raises(RestorationFrameworkError) as exc2:
        split_chronologically(straddled, adapter.split_spec)
    assert exc2.value.code == "TRAIN_LABEL_STRADDLES_CALIBRATION"


def test_rejects_identity_calibrator_tampered_checksum_and_tampered_receipt() -> None:
    adapter = NBASpecialistAdapter()
    records = _synthetic_binary_records(adapter.schema.feature_order, n=400, seed=808)
    prov = SourceProvenanceAttestation(
        source_policy_id=adapter.source_policy_id,
        source_review_status="PASS",
        settlement_rules_verified=True,
        raw_source_archive_verified=True,
    )
    res = adapter.restore_from_records(
        records=records, training_code_sha="c" * 40, provenance=prov, min_holdout_n=60
    )

    # 1. Tampered artifact checksum
    tampered_bundle = replace(res.bundle, artifact_checksum="0" * 64)
    with pytest.raises(RestorationFrameworkError) as exc1:
        verify_artifact_bundle(tampered_bundle)
    assert exc1.value.code == "ARTIFACT_CHECKSUM_MISMATCH"

    # 2. Research-only IDENTITY calibrator forbidden for certification
    id_cal = replace(res.calibrator, calibration_method="IDENTITY_RAW_PROBABILITY_V1")
    with pytest.raises(RestorationFrameworkError) as exc2:
        verify_calibrator_binding(res.bundle, id_cal)
    assert exc2.value.code == "IDENTITY_CALIBRATOR_FORBIDDEN"

    # 3. Tampered scoring receipt readback
    receipt = score_with_receipt(
        run_id="r1", event_id="e1", features=records[-1].features, bundle=res.bundle, calibrator=res.calibrator
    )
    bad_receipt = replace(receipt, evidence_sha256="f" * 64)
    with pytest.raises(RestorationFrameworkError) as exc3:
        verify_scoring_receipt_readback(bad_receipt)
    assert exc3.value.code == "RECEIPT_EVIDENCE_SHA_MISMATCH"


def test_dashboard_tracks_complete_only_after_all_10_gates_pass() -> None:
    adapter = NBASpecialistAdapter()
    records = _synthetic_binary_records(adapter.schema.feature_order, n=400, seed=909)
    prov = SourceProvenanceAttestation(
        source_policy_id=adapter.source_policy_id,
        source_review_status="PASS",
        settlement_rules_verified=True,
        raw_source_archive_verified=True,
    )
    pending = adapter.restore_from_records(
        records=records, training_code_sha="d" * 40, provenance=prov, min_holdout_n=60
    )
    full_accept = IndependentAcceptanceRecord(
        sirt_status="PASS",
        sirt_receipt_id="SIRT-2026-12-19-001",
        certification_id="CERT-NBA-001",
        deployed_sha="f50f0b455a4e3786d04afd10cc485fd296dea481",
        live_scoring_receipt_sha256="a" * 64,
    )
    completed = adapter.restore_from_records(
        records=records,
        training_code_sha="d" * 40,
        provenance=prov,
        acceptance=full_accept,
        min_holdout_n=60,
    )
    dash = build_restoration_dashboard([pending.packet, completed.packet])
    assert dash["can_execute"] is False
    assert dash["terminal_authority"] == TERMINAL_AUTHORITY
    assert dash["cohorts_total"] == 2
    assert dash["cohorts_complete"] == 1
    assert pending.packet.complete is False
    assert completed.packet.complete is True
    assert completed.packet.highest_stage == RestorationStage.LIVE_SCORING_VERIFIED


# ---------------------------------------------------------------------------
# 3. Measurable Parity Verification vs. Original NFL Reference Implementation
# ---------------------------------------------------------------------------


def _synthetic_nfl_reference_rows(seed: int = 2026) -> tuple[list[dict], list[DatasetRecord]]:
    """Build identical chronological NFL rows for `nfl_event_model_v17` and framework."""
    import nfl_event_model_v17 as nfl_ref

    rng = random.Random(seed)
    feature_order = tuple(nfl_ref.FEATURE_ORDER)
    nfl_rows: list[dict] = []
    fw_records: list[DatasetRecord] = []

    season_counts = {2021: 260, 2022: 260, 2023: 260, 2024: 260, 2025: 260}
    for season, count in season_counts.items():
        base_dt = datetime(season, 9, 7, 17, 0, tzinfo=timezone.utc)
        for idx in range(count):
            ev_dt = base_dt + timedelta(hours=10 * idx)
            as_of_dt = ev_dt - timedelta(hours=2)
            settled_dt = ev_dt + timedelta(hours=4)
            game_id = f"{season}_W{(idx // 16) + 1:02d}_G{idx:03d}"
            gameday = ev_dt.date().isoformat()
            vec = [round(rng.uniform(-1.5, 1.5), 6) for _ in feature_order]
            # Strong deterministic signal so both pipelines pass certification checks
            z = 1.6 * vec[0] - 1.3 * vec[1] + 0.5 * vec[2]
            p = 1.0 / (1.0 + math.exp(-z))
            home_win = 1 if rng.random() < p else 0
            row_hash = canonical_sha256({"game_id": game_id, "vec": vec})

            nfl_rows.append(
                {
                    "game_id": game_id,
                    "season": season,
                    "gameday": gameday,
                    "feature_schema_version": nfl_ref.FEATURE_SCHEMA_VERSION,
                    "feature_order": list(feature_order),
                    "feature_vector": list(vec),
                    "target_outcome": "HOME_WIN" if home_win == 1 else "AWAY_WIN",
                    "training_eligible": True,
                    "row_inputs_hash": row_hash,
                }
            )
            fw_records.append(
                DatasetRecord(
                    event_id=game_id,
                    season=season,
                    event_start_utc=ev_dt,
                    feature_as_of_utc=as_of_dt,
                    label_settled_at_utc=settled_dt,
                    features={fname: val for fname, val in zip(feature_order, vec)},
                    outcome=home_win,
                    source_manifest_sha256=row_hash,
                )
            )
    return nfl_rows, fw_records


def test_nfl_reference_parity_hashes_splits_calibration_and_bounds() -> None:
    """Prove measurable parity between `specialist_restoration_framework` and `nfl_event_model_v17`.

    Verifies:
    1. Identical chronological split boundaries (train/calibration/validation).
    2. Identical fitted parameters and identical canonical SHA-256 artifact hashes.
    3. Identical Platt calibration parameters (`platt_a`, `platt_b`) and calibrated
       probabilities on identical inputs.
    4. Identical lower/upper bound calculations for both HOME and AWAY sides.
    """
    import numpy as np
    import nfl_event_model_v17 as nfl_ref
    from v17.specialist_restoration_framework import (
        ChronologicalSplitSpec,
        fit_binary_logistic_bundle,
        fit_platt_calibrator,
    )

    nfl_rows, fw_records = _synthetic_nfl_reference_rows(seed=2026)
    schema = FeatureSchemaManifest(
        sport="NFL",
        league="NFL",
        feature_schema_version=nfl_ref.FEATURE_SCHEMA_VERSION,
        feature_order=tuple(nfl_ref.FEATURE_ORDER),
        outcome_space="BINARY",
        classes=("AWAY", "HOME"),
    )

    # 1. Feature-order hash parity
    assert schema.feature_order_hash == nfl_ref.feature_order_hash()

    # 2. Chronological split boundary parity
    nfl_train, nfl_cal, nfl_val = nfl_ref._split(nfl_rows)
    fw_split = split_chronologically(
        fw_records,
        ChronologicalSplitSpec(
            mode="SEASON",
            train_seasons=nfl_ref.TRAIN_SEASONS,
            calibration_seasons=(nfl_ref.CALIBRATION_SEASON,),
            holdout_seasons=(nfl_ref.VALIDATION_SEASON,),
            min_train_rows=nfl_ref.MIN_TRAIN_N,
            min_calibration_rows=nfl_ref.MIN_CALIBRATION_N,
            min_holdout_rows=nfl_ref.MIN_VALIDATION_N,
        ),
    )
    assert [r.event_id for r in fw_split.train] == [r["game_id"] for r in nfl_train]
    assert [r.event_id for r in fw_split.calibration] == [r["game_id"] for r in nfl_cal]
    assert [r.event_id for r in fw_split.holdout] == [r["game_id"] for r in nfl_val]
    assert fw_split.train[0].event_start_utc.date().isoformat() == nfl_train[0]["gameday"]
    assert fw_split.train[-1].event_start_utc.date().isoformat() == nfl_train[-1]["gameday"]
    assert fw_split.calibration[0].event_start_utc.date().isoformat() == nfl_cal[0]["gameday"]
    assert fw_split.calibration[-1].event_start_utc.date().isoformat() == nfl_cal[-1]["gameday"]
    assert fw_split.holdout[0].event_start_utc.date().isoformat() == nfl_val[0]["gameday"]
    assert fw_split.holdout[-1].event_start_utc.date().isoformat() == nfl_val[-1]["gameday"]

    # 3. Fit both pipelines on identical inputs
    code_sha = "f50f0b455a4e3786d04afd10cc485fd296dea481"
    nfl_fitted = nfl_ref.fit_candidate(nfl_rows, training_code_sha=code_sha)
    assert nfl_fitted["certified"] is True

    fw_manifest = build_dataset_manifest(
        sport="NFL",
        league="NFL",
        source_policy_id="NFLVERSE_HISTORICAL_V1",
        records=fw_records,
        schema=schema,
    )
    fw_bundle = fit_binary_logistic_bundle(
        sport="NFL",
        league="NFL",
        model_family=nfl_ref.MODEL_FAMILY,
        schema=schema,
        manifest=fw_manifest,
        split=fw_split,
        training_code_sha=code_sha,
    )
    fw_calibrator = fit_platt_calibrator(
        bundle=fw_bundle,
        calibration_records=fw_split.calibration,
    )

    # Exact parameter parity (scaler, logistic weights, intercept, Platt slope/intercept)
    nfl_payload = nfl_fitted["artifact_payload"]
    fw_payload = fw_bundle.artifact_payload
    assert max(abs(a - b) for a, b in zip(fw_payload["scaler_mean"], nfl_payload["scaler_mean"])) < 1e-12
    assert max(abs(a - b) for a, b in zip(fw_payload["scaler_scale"], nfl_payload["scaler_scale"])) < 1e-12
    assert max(abs(a - b) for a, b in zip(fw_payload["coefficients"], nfl_payload["coefficients"])) < 1e-12
    assert abs(fw_payload["intercept"] - nfl_payload["intercept"]) < 1e-12
    assert abs(fw_calibrator.calibration_payload["platt_a"] - nfl_payload["platt_a"]) < 1e-12
    assert abs(fw_calibrator.calibration_payload["platt_b"] - nfl_payload["platt_b"]) < 1e-12

    # 4. Identical canonical SHA-256 artifact hash when serialized with NFL payload schema
    assert canonical_sha256(nfl_payload) == nfl_fitted["artifact_checksum"]
    reconstructed_nfl_payload = {
        **nfl_payload,
        "scaler_mean": fw_payload["scaler_mean"],
        "scaler_scale": fw_payload["scaler_scale"],
        "coefficients": fw_payload["coefficients"],
        "intercept": fw_payload["intercept"],
        "platt_a": fw_calibrator.calibration_payload["platt_a"],
        "platt_b": fw_calibrator.calibration_payload["platt_b"],
    }
    assert canonical_sha256(reconstructed_nfl_payload) == nfl_fitted["artifact_checksum"]

    # 5. Identical calibrated probabilities and lower/upper bounds on every validation row
    certified_nfl = nfl_ref.CertifiedNFLModel(
        artifact_id="parity-nfl-artifact",
        model_artifact_version=nfl_fitted["model_artifact_version"],
        model_family=nfl_ref.MODEL_FAMILY,
        feature_schema_version=nfl_ref.FEATURE_SCHEMA_VERSION,
        feature_order=tuple(nfl_ref.FEATURE_ORDER),
        feature_order_hash=nfl_ref.feature_order_hash(),
        scaler_mean=np.asarray(nfl_payload["scaler_mean"], dtype=float),
        scaler_scale=np.asarray(nfl_payload["scaler_scale"], dtype=float),
        coefficients=np.asarray(nfl_payload["coefficients"], dtype=float),
        intercept=float(nfl_payload["intercept"]),
        platt_a=float(nfl_payload["platt_a"]),
        platt_b=float(nfl_payload["platt_b"]),
        calibration_version=nfl_fitted["calibration_version"],
        calibration_training_n=nfl_fitted["calibration_rows"],
        uncertainty_margin=float(nfl_payload["uncertainty_margin"]),
        bounds_method_version=nfl_ref.BOUNDS_METHOD_VERSION,
        artifact_checksum=nfl_fitted["artifact_checksum"],
        training_dataset_hash=nfl_fitted["dataset_hash"],
        validation_metrics=nfl_fitted["metrics"],
        probability_publishable=False,
    )
    # Bind exact same margin into framework calibrator to verify lower-bound formula parity
    parity_cal_payload = {
        **fw_calibrator.calibration_payload,
        "global_margin": float(nfl_payload["uncertainty_margin"]),
    }
    parity_calibrator = replace(
        fw_calibrator,
        calibration_payload=parity_cal_payload,
        calibration_artifact_sha256=canonical_sha256(parity_cal_payload),
    )

    max_raw_diff = 0.0
    max_cal_diff = 0.0
    max_home_lo_diff = 0.0
    max_home_hi_diff = 0.0
    max_away_lo_diff = 0.0
    max_away_hi_diff = 0.0
    for nfl_row, fw_rec in zip(nfl_val, fw_split.holdout):
        nfl_scored = nfl_ref.score_feature_row(certified_nfl, nfl_row)
        fw_receipt = score_with_receipt(
            run_id="parity-run",
            event_id=fw_rec.event_id,
            features=fw_rec.features,
            bundle=fw_bundle,
            calibrator=parity_calibrator,
        )
        verify_scoring_receipt_readback(fw_receipt)
        max_raw_diff = max(
            max_raw_diff,
            abs(fw_receipt.probabilities["HOME"]["raw"] - nfl_scored["raw_home_probability"]),
        )
        max_cal_diff = max(
            max_cal_diff,
            abs(
                fw_receipt.probabilities["HOME"]["calibrated"]
                - nfl_scored["calibrated_home_probability"]
            ),
        )
        max_home_lo_diff = max(
            max_home_lo_diff,
            abs(
                fw_receipt.probabilities["HOME"]["lower_bound"]
                - nfl_scored["calibrated_home_lower_bound"]
            ),
        )
        max_home_hi_diff = max(
            max_home_hi_diff,
            abs(
                fw_receipt.probabilities["HOME"]["upper_bound"]
                - nfl_scored["calibrated_home_upper_bound"]
            ),
        )
        max_away_lo_diff = max(
            max_away_lo_diff,
            abs(
                fw_receipt.probabilities["AWAY"]["lower_bound"]
                - nfl_scored["calibrated_away_lower_bound"]
            ),
        )
        max_away_hi_diff = max(
            max_away_hi_diff,
            abs(
                fw_receipt.probabilities["AWAY"]["upper_bound"]
                - nfl_scored["calibrated_away_upper_bound"]
            ),
        )

    assert max_raw_diff < 1e-12
    assert max_cal_diff < 1e-12
    assert max_home_lo_diff < 1e-12
    assert max_home_hi_diff < 1e-12
    assert max_away_lo_diff < 1e-12
    assert max_away_hi_diff < 1e-12


def test_review_hardening_extreme_clamping_extra_blockers_and_receipt_tamper() -> None:
    """Regression tests for PR #3253 independent review moderate findings."""
    from v17.specialist_restoration_framework import BlockerRecord

    adapter = NBASpecialistAdapter()
    records = _synthetic_binary_records(adapter.schema.feature_order, n=400, seed=909)
    prov = SourceProvenanceAttestation(
        source_policy_id=adapter.source_policy_id,
        source_review_status="PASS",
        settlement_rules_verified=True,
        raw_source_archive_verified=True,
    )
    res = adapter.restore_from_records(
        records=records, training_code_sha="e" * 40, provenance=prov, min_holdout_n=60
    )
    assert res.reliability.passes_calibration_gates is True

    # 1. Extreme probability (> 0.999) must keep 0 <= away_lo <= away_cal <= away_hi <= 1
    extreme_features = {fname: 0.0 for fname in adapter.schema.feature_order}
    extreme_features[adapter.schema.feature_order[0]] = 50.0
    extreme_features[adapter.schema.feature_order[1]] = -50.0
    extreme_receipt = score_with_receipt(
        run_id="extreme-run",
        event_id="extreme-evt",
        features=extreme_features,
        bundle=res.bundle,
        calibrator=res.calibrator,
    )
    verify_scoring_receipt_readback(extreme_receipt)
    away_vals = extreme_receipt.probabilities["AWAY"]
    assert 0.0 <= away_vals["lower_bound"] <= away_vals["calibrated"] <= away_vals["upper_bound"] <= 1.0

    # 2. Tampering receipt.probabilities without modifying calibration_operation_receipt fails closed
    tampered_probs = {
        **extreme_receipt.probabilities,
        "HOME": {**extreme_receipt.probabilities["HOME"], "calibrated": 0.50},
    }
    with pytest.raises(RestorationFrameworkError) as exc_p:
        verify_scoring_receipt_readback(replace(extreme_receipt, probabilities=tampered_probs))
    assert exc_p.value.code == "RECEIPT_PROBABILITIES_MISMATCH"

    # Tampering prediction_identity_key fails closed
    with pytest.raises(RestorationFrameworkError) as exc_k:
        verify_scoring_receipt_readback(replace(extreme_receipt, prediction_identity_key="0" * 64))
    assert exc_k.value.code == "RECEIPT_IDENTITY_KEY_MISMATCH"

    # 3. extra_blockers halt stage progression and prevent complete=True; research_recovered=False -> None
    full_accept = IndependentAcceptanceRecord(
        sirt_status="PASS",
        sirt_receipt_id="SIRT-001",
        certification_id="CERT-001",
        deployed_sha="f" * 40,
        live_scoring_receipt_sha256="a" * 64,
    )
    blocked_pkt = evaluate_restoration_gates(
        sport="NBA",
        league="NBA",
        research_recovered=True,
        bundle=res.bundle,
        calibrator=res.calibrator,
        reliability=res.reliability,
        provenance=prov,
        acceptance=full_accept,
        extra_blockers=(
            BlockerRecord(
                code="EXTERNAL_HOLD",
                stage=RestorationStage.SIRT_ACCEPTED,
                evidence="Hold injected",
                owner="OWNER",
                next_action="Clear hold",
            ),
        ),
    )
    assert blocked_pkt.complete is False
    assert blocked_pkt.highest_stage == RestorationStage.SOURCE_ACCEPTED
    assert blocked_pkt.stage_status[RestorationStage.SIRT_ACCEPTED.value] is False

    unrecovered_pkt = evaluate_restoration_gates(
        sport="NBA",
        league="NBA",
        research_recovered=False,
        bundle=None,
        calibrator=None,
        reliability=None,
        provenance=None,
        acceptance=None,
    )
    assert unrecovered_pkt.highest_stage is None
    assert unrecovered_pkt.complete is False
    dash = build_restoration_dashboard([unrecovered_pkt])
    assert dash["cohorts"][0]["highest_stage"] == "NONE"
