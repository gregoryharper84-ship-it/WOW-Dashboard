"""WOW V17 Package D adversarial regressions:
1. Chunk 2 / PR #3233 semantic review HOLD fixes (trusted ledger adapter, immutable corpus/artifact
   byte binding, freeze/45-day window enforcement, strict boolean features_complete, event dedup
   and conflict rejection, tampered binding receipt rejection).
2. Chunk 4 fitting runner repair (durable per-lane invocation receipts, idempotent resume without
   rerunning completed upstream lanes, explicit fitting-budget enforcement, failed lane never
   treated as unlimited retry authorization, receipt tamper detection).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import pytest

from research.wow_rvi_001.rvi_package_c_prospective_validation import (
    NCAAF_FROZEN_CHALLENGER_SPEC,
    TRUSTED_CAPTURE_PATHWAY,
    TRUSTED_SETTLEMENT_PATHWAY,
    build_prospective_paired_records_from_ledger,
    evaluate_prospective_paired_shadow,
    verify_frozen_artifact_binding,
)
from research.wow_rvi_001.rvi_package_d_fitting_runner import (
    FittingBudgetSpec,
    LaneFitRequest,
    execute_idempotent_fitting_run,
    load_lane_receipt,
)


def _frozen_fixture():
    art = b'{"model":"NCAAF_CHA_fd6d1c07ff3e2eb2","weights":[0.42,-0.11]}'
    cal = b'{"calibrator":"NCAAF_CAL_a2cdbc92395c5e01","method":"IDENTITY_RAW_PROBABILITY_V1"}'
    corpus = b'{"corpus_id":"ncaaf_2026_frozen","rows":7850}'
    spec = {
        **NCAAF_FROZEN_CHALLENGER_SPEC,
        "historical_corpus_sha256": sha256(corpus).hexdigest(),
        "challenger_artifact_sha256": sha256(art).hexdigest(),
        "calibrator_sha256": sha256(cal).hexdigest(),
        "freeze_timestamp_utc": "2026-12-01T00:00:00+00:00",
    }
    receipt = verify_frozen_artifact_binding(
        artifact_bytes=art,
        expected_artifact_sha256=sha256(art).hexdigest(),
        calibrator_bytes=cal,
        expected_calibrator_sha256=sha256(cal).hexdigest(),
        corpus_bytes=corpus,
        expected_corpus_sha256=sha256(corpus).hexdigest(),
        spec=spec,
    )
    assert receipt["binding_verified"] is True
    return spec, receipt, art, cal, corpus


def _make_paired_record(i: int, *, spec: dict, receipt: dict, base: datetime) -> dict:
    y = 1 if i % 2 == 0 else 0
    ev_start = base + timedelta(hours=i * 12)
    return {
        "event_id": f"NCAAF_E_{i}",
        "incumbent_event_id": f"NCAAF_E_{i}",
        "challenger_event_id": f"NCAAF_E_{i}",
        "settlement_event_id": f"NCAAF_E_{i}",
        "incumbent_capture_id": f"INC_CAP_{i}",
        "challenger_capture_id": f"CHA_CAP_{i}",
        "incumbent_artifact_version": spec["deployed_incumbent_version"],
        "incumbent_artifact_digest": spec["deployed_incumbent_checksum"],
        "challenger_artifact_id": spec["challenger_artifact_id"],
        "challenger_artifact_digest": receipt["artifact_sha256"],
        "official_settlement_id": f"STL_{i}",
        "official_settled_at_utc": (ev_start + timedelta(hours=4)).isoformat(),
        "evidence_origin": "AUTHENTIC_PROSPECTIVE_CAPTURE",
        "ledger_source_attested": True,
        "captured_at_utc": (ev_start - timedelta(hours=3)).isoformat(),
        "incumbent_captured_at_utc": (ev_start - timedelta(hours=3)).isoformat(),
        "challenger_captured_at_utc": (ev_start - timedelta(hours=3)).isoformat(),
        "incumbent_cutoff_utc": (ev_start - timedelta(hours=1)).isoformat(),
        "challenger_cutoff_utc": (ev_start - timedelta(hours=1)).isoformat(),
        "event_start_time_utc": ev_start.isoformat(),
        "incumbent_probability": 0.55 if y == 1 else 0.45,
        "challenger_probability": 0.82 if y == 1 else 0.18,
        "target": y,
        "features_complete": True,
    }


def test_prospective_binding_rejects_missing_corpus_bytes_and_spec_hash_substitution():
    spec, _receipt, art, cal, corpus = _frozen_fixture()
    # String equality alone without corpus_bytes MUST fail closed
    no_bytes = verify_frozen_artifact_binding(
        artifact_bytes=art,
        expected_artifact_sha256=sha256(art).hexdigest(),
        calibrator_bytes=cal,
        expected_calibrator_sha256=sha256(cal).hexdigest(),
        corpus_bytes=None,
        corpus_sha256=spec["historical_corpus_sha256"],
        expected_corpus_sha256=spec["historical_corpus_sha256"],
        spec=spec,
    )
    assert no_bytes["binding_verified"] is False
    assert "CORPUS_BYTES_MISSING" in no_bytes["blockers"]

    # Caller substituting their own expected artifact hash against frozen spec MUST fail closed
    alt_art = b"caller_substituted_artifact"
    sub = verify_frozen_artifact_binding(
        artifact_bytes=alt_art,
        expected_artifact_sha256=sha256(alt_art).hexdigest(),
        calibrator_bytes=cal,
        expected_calibrator_sha256=sha256(cal).hexdigest(),
        corpus_bytes=corpus,
        expected_corpus_sha256=sha256(corpus).hexdigest(),
        spec=spec,
    )
    assert sub["binding_verified"] is False
    assert "ARTIFACT_SPEC_SHA256_MISMATCH" in sub["blockers"]


def test_prospective_rejects_unattested_tampered_binding_and_unbound_capture_settlement():
    spec, receipt, *_ = _frozen_fixture()
    base = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
    records = [_make_paired_record(i, spec=spec, receipt=receipt, base=base) for i in range(55)]

    # Missing binding receipt -> HOLD
    res_no_bind = evaluate_prospective_paired_shadow(records, binding_receipt=None, spec=spec)
    assert "VERIFIED_ARTIFACT_BINDING_REQUIRED" in res_no_bind["blockers"]

    # Tampered binding receipt -> HOLD
    tampered = {**receipt, "artifact_sha256": "f" * 64}
    res_tamp = evaluate_prospective_paired_shadow(records, binding_receipt=tampered, spec=spec)
    assert "BINDING_RECEIPT_TAMPERED" in res_tamp["blockers"]

    # Missing/non-strict-bool features_complete (e.g. string "false" or None) -> HOLD
    bad_fc = [dict(r) for r in records]
    bad_fc[0]["features_complete"] = "false"
    bad_fc[1].pop("features_complete")
    res_fc = evaluate_prospective_paired_shadow(bad_fc, binding_receipt=receipt, spec=spec)
    assert "PROSPECTIVE_FEATURES_COMPLETE_NOT_STRICT_BOOL" in res_fc["blockers"]

    # Identical incumbent/challenger capture_id or missing settlement -> HOLD
    bad_cap = [dict(r) for r in records]
    bad_cap[0]["challenger_capture_id"] = bad_cap[0]["incumbent_capture_id"]
    bad_cap[1]["official_settlement_id"] = ""
    res_cap = evaluate_prospective_paired_shadow(bad_cap, binding_receipt=receipt, spec=spec)
    assert "PROSPECTIVE_CAPTURE_ID_BINDING_INVALID" in res_cap["blockers"]
    assert "PROSPECTIVE_OFFICIAL_SETTLEMENT_UNBOUND" in res_cap["blockers"]


def test_prospective_enforces_freeze_45d_window_and_event_dedup_conflict_rejection():
    spec, receipt, *_ = _frozen_fixture()
    base = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
    records = [_make_paired_record(i, spec=spec, receipt=receipt, base=base) for i in range(52)]

    # Pre-freeze record rejected
    pre = _make_paired_record(0, spec=spec, receipt=receipt, base=datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc))
    pre["event_id"] = pre["incumbent_event_id"] = pre["challenger_event_id"] = pre["settlement_event_id"] = "NCAAF_PRE_0"
    res_pre = evaluate_prospective_paired_shadow(records + [pre], binding_receipt=receipt, spec=spec)
    assert "PRE_FREEZE_RECORD_REJECTED" in res_pre["blockers"]
    assert res_pre["pre_freeze_rejected"] == 1

    # Post-45-day window record rejected
    late = _make_paired_record(0, spec=spec, receipt=receipt, base=datetime(2027, 2, 15, 12, 0, tzinfo=timezone.utc))
    late["event_id"] = late["incumbent_event_id"] = late["challenger_event_id"] = late["settlement_event_id"] = "NCAAF_LATE_0"
    res_late = evaluate_prospective_paired_shadow(records + [late], binding_receipt=receipt, spec=spec)
    assert "EVALUATION_WINDOW_EXCEEDED" in res_late["blockers"]
    assert res_late["window_exceeded"] == 1

    # Exact duplicate row is deduplicated (does NOT inflate distinct_prospective_events)
    res_dup = evaluate_prospective_paired_shadow(records + [dict(records[0])], binding_receipt=receipt, spec=spec)
    assert res_dup["distinct_prospective_events"] == 52
    assert res_dup["duplicate_event_rows_deduped"] == 1
    assert res_dup["disposition"] == "PROSPECTIVE_ACCEPTED_FOR_OWNER_REVIEW"

    # Conflicting duplicate row for same event_id MUST reject with PROSPECTIVE_DUPLICATE_EVENT_CONFLICT
    conflict = dict(records[0])
    conflict["target"] = 1 - conflict["target"]
    res_conf = evaluate_prospective_paired_shadow(records + [conflict], binding_receipt=receipt, spec=spec)
    assert "PROSPECTIVE_DUPLICATE_EVENT_CONFLICT" in res_conf["blockers"]
    assert res_conf["conflicting_event_rows"] == 1


def test_ledger_adapter_rejects_untrusted_pathway_and_historical_rows():
    spec, receipt, *_ = _frozen_fixture()
    adapted = build_prospective_paired_records_from_ledger(
        incumbent_captures=[{
            "source_pathway": "public.untrusted_table",
            "event_id": "E1",
        }],
        challenger_captures=[{
            "source_pathway": TRUSTED_CAPTURE_PATHWAY,
            "historical_reconstruction": True,
            "event_id": "E1",
        }],
        official_settlements=[{
            "source_pathway": TRUSTED_SETTLEMENT_PATHWAY,
            "event_id": "E1",
        }],
        binding_receipt=receipt,
        spec=spec,
    )
    assert adapted["adapter_status"] == "ADAPTER_HOLD"
    assert "UNTRUSTED_INCUMBENT_CAPTURE_PATHWAY" in adapted["blockers"]
    assert "HISTORICAL_REPLAY_REJECTED_AS_PROSPECTIVE" in adapted["blockers"]


def test_chunk4_fitting_runner_idempotent_resume_and_no_silent_retry(tmp_path):
    calls: dict[str, int] = {"NBA": 0, "NHL": 0, "NCAAB": 0}
    fail_nhl = {"should_fail": True}

    def _make_req(lane: str) -> LaneFitRequest:
        def _run():
            calls[lane] += 1
            if lane == "NHL" and fail_nhl["should_fail"]:
                raise RuntimeError("simulated downstream NHL failure")
            return {"artifact_id": f"{lane}_ART_1", "artifact_sha256": "a" * 64, "metrics": {"brier": 0.21}}
        return LaneFitRequest(
            lane=lane,
            corpus_sha256="b" * 64,
            spec_sha256="c" * 64,
            trainer_owner="v17.binary_candidate_lifecycle.train_binary_candidate",
            runner=_run,
        )

    budget_1 = FittingBudgetSpec(
        run_id="PKG_D_RUN_001",
        authorized_lanes=("NBA", "NHL", "NCAAB"),
        max_total_invocations=3,
        max_invocations_per_lane=1,
        owner_authorization_receipt="OWNER_AUTH_20261217",
        fitting_authorized=True,
    )
    reqs = [_make_req("NBA"), _make_req("NHL"), _make_req("NCAAB")]

    # First run: NBA completes, NHL fails, NCAAB not yet invoked
    r1 = execute_idempotent_fitting_run(reqs, budget=budget_1, receipt_dir=tmp_path, stop_on_failure=True)
    assert r1["status"] == "PARTIAL_FAILED_SAFE_TO_RESUME"
    assert r1["failed_lane"] == "NHL"
    assert calls == {"NBA": 1, "NHL": 1, "NCAAB": 0}
    assert r1["total_invocations_consumed"] == 2
    assert r1["can_execute"] is False
    assert r1["probability_publishable"] is False

    # Resume with same budget (max_invocations_per_lane=1):
    # - NBA MUST be skipped idempotently (calls["NBA"] stays 1!)
    # - NHL MUST NOT silently retry because failed run consumed its 1-attempt lane budget!
    # - NCAAB executes cleanly (calls["NCAAB"] becomes 1)
    fail_nhl["should_fail"] = False
    r2 = execute_idempotent_fitting_run(reqs, budget=budget_1, receipt_dir=tmp_path, stop_on_failure=True)
    assert calls == {"NBA": 1, "NHL": 1, "NCAAB": 1}
    assert r2["lane_results"]["NBA"]["status"] == "SKIPPED_ALREADY_COMPLETED"
    assert r2["lane_results"]["NHL"]["status"] == "BLOCKED_LANE_BUDGET_EXHAUSTED"
    assert r2["lane_results"]["NCAAB"]["status"] == "COMPLETED"
    assert r2["total_invocations_consumed"] == 3

    # Verify durable receipt integrity
    nba_rec, err = load_lane_receipt(tmp_path, "PKG_D_RUN_001", "NBA")
    assert err is None and nba_rec is not None and nba_rec["status"] == "COMPLETED"

    # Tamper with durable receipt -> runner fails closed with zero invocations
    rec_path = tmp_path / "PKG_D_RUN_001__NBA.receipt.json"
    tampered = json.loads(rec_path.read_text(encoding="utf-8"))
    tampered["status"] = "TAMPERED"
    rec_path.write_text(json.dumps(tampered), encoding="utf-8")
    r3 = execute_idempotent_fitting_run(reqs, budget=budget_1, receipt_dir=tmp_path)
    assert r3["status"] == "BLOCKED_PREFLIGHT"
    assert any("RECEIPT_INTEGRITY_MISMATCH" in b for b in r3["blockers"])
    assert r3["invocations_this_call"] == 0


def test_chunk4_fitting_runner_blocks_unauthorized_and_zero_budget(tmp_path):
    called = {"n": 0}
    req = LaneFitRequest(
        lane="NBA",
        corpus_sha256="b" * 64,
        spec_sha256="c" * 64,
        trainer_owner="v17.binary_candidate_lifecycle.train_binary_candidate",
        runner=lambda: (called.__setitem__("n", called["n"] + 1) or {}),
    )
    unauth = FittingBudgetSpec(
        run_id="PKG_D_UNAUTH",
        authorized_lanes=("NBA",),
        max_total_invocations=1,
        owner_authorization_receipt="",
        fitting_authorized=False,
    )
    res = execute_idempotent_fitting_run([req], budget=unauth, receipt_dir=tmp_path)
    assert res["status"] == "BLOCKED_PREFLIGHT"
    assert "FITTING_NOT_AUTHORIZED" in res["blockers"]
    assert "OWNER_AUTHORIZATION_RECEIPT_REQUIRED" in res["blockers"]
    assert called["n"] == 0


def test_chunk3_nfl_operational_outcome_reconciliation_preserves_refs_and_blocks_cal_admission():
    from research.wow_rvi_001.rvi_package_d_nfl_outcome_reconciliation import (
        reconcile_nfl_operational_outcomes,
    )

    snap = "d" * 64
    stl_sha = "e" * 64
    candidates = [
        {
            "prediction_id": "PRED_NFL_1",
            "sport": "NFL",
            "event_id": "NFL_2026_W12_KC_BUF",
            "participant_id": "PLAYER_MAHOMES",
            "market_family": "PASSING_YARDS",
            "direction": "MORE",
            "line": 275.5,
            "snapshot_sha256": snap,
            "expected_snapshot_sha256": snap,
            "event_start_time_utc": "2026-11-22T21:25:00+00:00",
        },
        # Exact duplicate candidate -> must suppress duplicate outcome!
        {
            "prediction_id": "PRED_NFL_1_DUP",
            "sport": "NFL",
            "event_id": "NFL_2026_W12_KC_BUF",
            "participant_id": "PLAYER_MAHOMES",
            "market_family": "PASSING_YARDS",
            "direction": "MORE",
            "line": 275.5,
            "snapshot_sha256": snap,
            "expected_snapshot_sha256": snap,
            "event_start_time_utc": "2026-11-22T21:25:00+00:00",
        },
        # Identity conflict (snapshot mismatch) -> must reject!
        {
            "prediction_id": "PRED_NFL_BAD_SNAP",
            "sport": "NFL",
            "event_id": "NFL_2026_W12_KC_BUF",
            "participant_id": "PLAYER_ALLEN",
            "market_family": "PASSING_YARDS",
            "direction": "MORE",
            "line": 265.5,
            "snapshot_sha256": "1" * 64,
            "expected_snapshot_sha256": snap,
            "event_start_time_utc": "2026-11-22T21:25:00+00:00",
        },
        # Ambiguous provenance (untrusted settlement source) -> must reject!
        {
            "prediction_id": "PRED_NFL_UNTRUSTED",
            "sport": "NFL",
            "event_id": "NFL_2026_W12_DAL_PHI",
            "participant_id": "PLAYER_LAMB",
            "market_family": "RECEIVING_YARDS",
            "direction": "MORE",
            "line": 84.5,
            "snapshot_sha256": snap,
            "event_start_time_utc": "2026-11-22T18:00:00+00:00",
        },
    ]
    settlements = [
        {
            "event_id": "NFL_2026_W12_KC_BUF",
            "participant_id": "PLAYER_MAHOMES",
            "market_family": "PASSING_YARDS",
            "direction": "MORE",
            "line": 275.5,
            "outcome": "WIN",
            "settlement_id": "STL_NFL_9001",
            "settlement_source": "NFLVERSE_OFFICIAL",
            "settlement_sha256": stl_sha,
            "settled_at_utc": "2026-11-23T01:10:00+00:00",
        },
        {
            "event_id": "NFL_2026_W12_DAL_PHI",
            "participant_id": "PLAYER_LAMB",
            "market_family": "RECEIVING_YARDS",
            "direction": "MORE",
            "line": 84.5,
            "outcome": "WIN",
            "settlement_id": "STL_NFL_9002",
            "settlement_source": "UNVERIFIED_SCRAPER",
            "settlement_sha256": stl_sha,
            "settled_at_utc": "2026-11-22T22:00:00+00:00",
        },
    ]
    res = reconcile_nfl_operational_outcomes(candidates, settlements)
    assert res["reconciled_count"] == 1
    assert res["duplicate_suppressed_count"] == 1
    assert res["identity_conflict_count"] == 1
    assert res["ambiguous_provenance_count"] == 1
    assert res["admitted_to_calibration_count"] == 0
    assert res["automatic_calibration_admission"] is False
    assert res["can_execute"] is False
    assert res["probability_publishable"] is False
    rec = res["reconciled_records"][0]
    assert rec["original_settlement_reference"]["settlement_id"] == "STL_NFL_9001"
    assert rec["original_settlement_reference"]["settlement_sha256"] == stl_sha
    assert rec["admitted_to_calibration"] is False

