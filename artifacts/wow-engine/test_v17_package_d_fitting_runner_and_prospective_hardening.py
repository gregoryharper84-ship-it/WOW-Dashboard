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

from research.wow_rvi_001 import rvi_package_c_prospective_validation as pv_mod
from research.wow_rvi_001.rvi_package_c_prospective_validation import (
    ATTESTATION_KEY_ENV_VAR,
    NCAAF_FROZEN_CHALLENGER_SPEC,
    TRUSTED_CAPTURE_PATHWAY,
    TRUSTED_SETTLEMENT_PATHWAY,
    TrustedLedgerReader,
    _freeze_mapping,
    build_prospective_paired_records_from_ledger,
    compute_ledger_snapshot_mac,
    evaluate_prospective_paired_shadow,
    open_trusted_ledger_reader_from_authenticated_snapshot,
    read_prospective_paired_records_from_trusted_ledger,
    verify_frozen_artifact_binding,
)
from research.wow_rvi_001.rvi_package_d_fitting_runner import (
    FittingBudgetSpec,
    LaneFitRequest,
    _reservation_path,
    _run_lock_path,
    execute_idempotent_fitting_run,
    load_lane_receipt,
)


TEST_ATTEST_KEY = b"wow-v17-test-prospective-key-32bytes"
TEST_SNAP_KEY = TEST_ATTEST_KEY


def _frozen_fixture(monkeypatch):
    monkeypatch.setenv(ATTESTATION_KEY_ENV_VAR, TEST_ATTEST_KEY.decode("utf-8"))
    art = b'{"model":"NCAAF_CHA_fd6d1c07ff3e2eb2","weights":[0.42,-0.11]}'
    cal = b'{"calibrator":"NCAAF_CAL_a2cdbc92395c5e01","method":"IDENTITY_RAW_PROBABILITY_V1"}'
    corpus = b'{"corpus_id":"ncaaf_2026_frozen","rows":7850}'
    spec = _freeze_mapping({
        **NCAAF_FROZEN_CHALLENGER_SPEC,
        "historical_corpus_sha256": sha256(corpus).hexdigest(),
        "challenger_artifact_sha256": sha256(art).hexdigest(),
        "calibrator_sha256": sha256(cal).hexdigest(),
        "freeze_timestamp_utc": "2026-12-01T00:00:00+00:00",
    })
    monkeypatch.setattr(pv_mod, "NCAAF_FROZEN_CHALLENGER_SPEC", spec)
    receipt = verify_frozen_artifact_binding(
        artifact_bytes=art,
        expected_artifact_sha256=sha256(art).hexdigest(),
        calibrator_bytes=cal,
        expected_calibrator_sha256=sha256(cal).hexdigest(),
        corpus_bytes=corpus,
        expected_corpus_sha256=sha256(corpus).hexdigest(),
        spec=spec,
        attestation_key=TEST_ATTEST_KEY,
    )
    assert receipt["binding_verified"] is True
    return spec, receipt, art, cal, corpus


def _make_attested_records(
    count: int,
    *,
    spec: dict,
    receipt: dict,
    base: datetime,
    id_prefix: str = "NCAAF_E",
    mutate_cha=None,
    mutate_stl=None,
) -> list[dict]:
    inc_caps, cha_caps, settlements = [], [], []
    for i in range(count):
        y = 1 if i % 2 == 0 else 0
        ev_start = base + timedelta(hours=i * 12)
        cap_t = (ev_start - timedelta(hours=3)).isoformat()
        cut_t = (ev_start - timedelta(hours=1)).isoformat()
        stl_t = (ev_start + timedelta(hours=4)).isoformat()
        eid = f"{id_prefix}_{i}"
        inc_caps.append({
            "source_pathway": TRUSTED_CAPTURE_PATHWAY,
            "event_id": eid,
            "capture_id": f"INC_CAP_{id_prefix}_{i}",
            "artifact_version": spec["deployed_incumbent_version"],
            "artifact_digest": spec["deployed_incumbent_checksum"],
            "captured_at_utc": cap_t,
            "information_cutoff_utc": cut_t,
            "event_start_time_utc": ev_start.isoformat(),
            "probability": 0.55 if y == 1 else 0.45,
        })
        cha_row = {
            "source_pathway": TRUSTED_CAPTURE_PATHWAY,
            "event_id": eid,
            "capture_id": f"CHA_CAP_{id_prefix}_{i}",
            "artifact_id": spec["challenger_artifact_id"],
            "artifact_digest": receipt["artifact_sha256"],
            "captured_at_utc": cap_t,
            "information_cutoff_utc": cut_t,
            "event_start_time_utc": ev_start.isoformat(),
            "probability": 0.82 if y == 1 else 0.18,
            "features_complete": True,
        }
        stl_row = {
            "source_pathway": TRUSTED_SETTLEMENT_PATHWAY,
            "event_id": eid,
            "settlement_id": f"STL_{id_prefix}_{i}",
            "settled_at_utc": stl_t,
            "event_start_time_utc": ev_start.isoformat(),
            "target": y,
        }
        if mutate_cha:
            mutate_cha(i, cha_row, inc_caps[-1])
        if mutate_stl:
            mutate_stl(i, stl_row)
        cha_caps.append(cha_row)
        settlements.append(stl_row)
    snap_mac = compute_ledger_snapshot_mac(
        snapshot_hmac_key=TEST_SNAP_KEY,
        capture_pathway=TRUSTED_CAPTURE_PATHWAY,
        settlement_pathway=TRUSTED_SETTLEMENT_PATHWAY,
        incumbent_captures=inc_caps,
        challenger_captures=cha_caps,
        official_settlements=settlements,
    )
    reader = open_trusted_ledger_reader_from_authenticated_snapshot(
        snapshot_hmac_key=TEST_SNAP_KEY,
        snapshot_mac=snap_mac,
        incumbent_captures=inc_caps,
        challenger_captures=cha_caps,
        official_settlements=settlements,
    )
    adapted = read_prospective_paired_records_from_trusted_ledger(
        reader, binding_receipt=receipt, spec=spec, attestation_key=TEST_ATTEST_KEY
    )
    assert adapted["adapter_status"] == "PAIRED_READY"
    return adapted["paired_records"]


def test_prospective_rejects_unattested_tampered_binding_and_unbound_capture_settlement(monkeypatch):
    spec, receipt, *_ = _frozen_fixture(monkeypatch)
    base = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
    records = _make_attested_records(55, spec=spec, receipt=receipt, base=base)

    # Missing binding receipt -> HOLD
    res_no_bind = evaluate_prospective_paired_shadow(records, binding_receipt=None, spec=spec, attestation_key=TEST_ATTEST_KEY)
    assert "VERIFIED_ARTIFACT_BINDING_REQUIRED" in res_no_bind["blockers"]

    # Tampered binding receipt -> HOLD
    tampered = {**receipt, "artifact_sha256": "f" * 64}
    res_tamp = evaluate_prospective_paired_shadow(records, binding_receipt=tampered, spec=spec, attestation_key=TEST_ATTEST_KEY)
    assert "BINDING_RECEIPT_TAMPERED" in res_tamp["blockers"]

    # Missing/non-strict-bool features_complete -> HOLD
    def _bad_fc_mut(i, cha, _inc):
        if i == 0:
            cha["features_complete"] = "false"
        elif i == 1:
            cha.pop("features_complete")

    bad_fc = _make_attested_records(55, spec=spec, receipt=receipt, base=base, mutate_cha=_bad_fc_mut)
    res_fc = evaluate_prospective_paired_shadow(bad_fc, binding_receipt=receipt, spec=spec, attestation_key=TEST_ATTEST_KEY)
    assert "PROSPECTIVE_FEATURES_COMPLETE_NOT_STRICT_BOOL" in res_fc["blockers"]

    # Identical incumbent/challenger capture_id or missing settlement -> HOLD
    def _bad_cap_mut(i, cha, inc):
        if i == 0:
            cha["capture_id"] = inc["capture_id"]

    def _bad_stl_mut(i, stl):
        if i == 1:
            stl["settlement_id"] = ""

    bad_cap = _make_attested_records(
        55, spec=spec, receipt=receipt, base=base, mutate_cha=_bad_cap_mut, mutate_stl=_bad_stl_mut
    )
    res_cap = evaluate_prospective_paired_shadow(bad_cap, binding_receipt=receipt, spec=spec, attestation_key=TEST_ATTEST_KEY)
    assert "PROSPECTIVE_CAPTURE_ID_BINDING_INVALID" in res_cap["blockers"]
    assert "PROSPECTIVE_OFFICIAL_SETTLEMENT_UNBOUND" in res_cap["blockers"]


def test_prospective_enforces_freeze_45d_window_and_event_dedup_conflict_rejection(monkeypatch):
    spec, receipt, *_ = _frozen_fixture(monkeypatch)
    base = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
    records = _make_attested_records(52, spec=spec, receipt=receipt, base=base)

    # Pre-freeze record rejected
    pre = _make_attested_records(
        1, spec=spec, receipt=receipt, base=datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc), id_prefix="NCAAF_PRE"
    )
    res_pre = evaluate_prospective_paired_shadow(records + pre, binding_receipt=receipt, spec=spec, attestation_key=TEST_ATTEST_KEY)
    assert "PRE_FREEZE_RECORD_REJECTED" in res_pre["blockers"]
    assert res_pre["pre_freeze_rejected"] == 1

    # Post-45-day window record rejected
    late = _make_attested_records(
        1, spec=spec, receipt=receipt, base=datetime(2027, 2, 15, 12, 0, tzinfo=timezone.utc), id_prefix="NCAAF_LATE"
    )
    res_late = evaluate_prospective_paired_shadow(records + late, binding_receipt=receipt, spec=spec, attestation_key=TEST_ATTEST_KEY)
    assert "EVALUATION_WINDOW_EXCEEDED" in res_late["blockers"]
    assert res_late["window_exceeded"] == 1

    # Exact duplicate row is deduplicated (does NOT inflate distinct_prospective_events)
    res_dup = evaluate_prospective_paired_shadow(records + [dict(records[0])], binding_receipt=receipt, spec=spec, attestation_key=TEST_ATTEST_KEY)
    assert res_dup["distinct_prospective_events"] == 52
    assert res_dup["duplicate_event_rows_deduped"] == 1
    assert res_dup["disposition"] == "PROSPECTIVE_ACCEPTED_FOR_OWNER_REVIEW"

    # Conflicting duplicate row for same event_id MUST reject with PROSPECTIVE_DUPLICATE_EVENT_CONFLICT
    conflict = _make_attested_records(
        1, spec=spec, receipt=receipt, base=base, id_prefix="NCAAF_E",
        mutate_stl=lambda _i, stl: stl.__setitem__("target", 1 - stl["target"]),
    )
    res_conf = evaluate_prospective_paired_shadow(records + conflict, binding_receipt=receipt, spec=spec, attestation_key=TEST_ATTEST_KEY)
    assert "PROSPECTIVE_DUPLICATE_EVENT_CONFLICT" in res_conf["blockers"]
    assert res_conf["conflicting_event_rows"] == 1


def test_ledger_adapter_rejects_untrusted_pathway_and_historical_rows(monkeypatch):
    spec, receipt, *_ = _frozen_fixture(monkeypatch)
    inc = [{"source_pathway": "public.untrusted_table", "event_id": "E1"}]
    cha = [{"source_pathway": TRUSTED_CAPTURE_PATHWAY, "historical_reconstruction": True, "event_id": "E1"}]
    stl = [{"source_pathway": TRUSTED_SETTLEMENT_PATHWAY, "event_id": "E1"}]
    snap_mac = compute_ledger_snapshot_mac(
        snapshot_hmac_key=TEST_SNAP_KEY,
        capture_pathway=TRUSTED_CAPTURE_PATHWAY,
        settlement_pathway=TRUSTED_SETTLEMENT_PATHWAY,
        incumbent_captures=inc,
        challenger_captures=cha,
        official_settlements=stl,
    )
    reader = open_trusted_ledger_reader_from_authenticated_snapshot(
        snapshot_hmac_key=TEST_SNAP_KEY,
        snapshot_mac=snap_mac,
        incumbent_captures=inc,
        challenger_captures=cha,
        official_settlements=stl,
    )
    adapted = read_prospective_paired_records_from_trusted_ledger(
        reader,
        binding_receipt=receipt,
        spec=spec,
        attestation_key=TEST_ATTEST_KEY,
    )
    assert adapted["adapter_status"] == "ADAPTER_HOLD"
    assert "UNTRUSTED_INCUMBENT_CAPTURE_PATHWAY" in adapted["blockers"]
    assert "HISTORICAL_REPLAY_REJECTED_AS_PROSPECTIVE" in adapted["blockers"]

    # Raw dict compatibility entry point MUST fail closed (cannot mint ledger attestation)
    raw_attempt = build_prospective_paired_records_from_ledger(
        incumbent_captures=[], challenger_captures=[], official_settlements=[],
        binding_receipt=receipt, spec=spec,
    )
    assert raw_attempt["adapter_status"] == "ADAPTER_HOLD"
    assert "TRUSTED_LEDGER_READER_REQUIRED" in raw_attempt["blockers"]


def test_chunk4_fitting_runner_idempotent_resume_and_no_silent_retry(tmp_path):
    calls: dict[str, int] = {"NBA": 0, "NHL": 0, "NCAAB": 0}
    fail_nhl = {"should_fail": True}

    def _make_req(lane: str) -> LaneFitRequest:
        def _run():
            calls[lane] += 1
            if lane == "NHL" and fail_nhl["should_fail"]:
                raise RuntimeError("simulated downstream NHL failure")
            return {
                "artifact_id": f"{lane}_ART_1",
                "artifact_payload": {"lane": lane, "weights": [0.25, -0.15]},
                "calibrator_id": f"{lane}_CAL_1",
                "calibrator_payload": {"method": "IDENTITY_RAW_PROBABILITY_V1"},
                "metrics": {"brier": 0.21},
            }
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
            "expected_snapshot_sha256": snap,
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
            "snapshot_sha256": snap,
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
            "snapshot_sha256": snap,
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


# ── Review 7824766275 Adversarial Regressions ──────────────────────────────


def test_review_7824766275_pre_invocation_reservation_crash_recovery_and_concurrency(tmp_path):
    calls = {"n": 0}
    res_path = _reservation_path(tmp_path, "CRASH_RUN_001", "NBA", 1)

    def _crashing_runner():
        calls["n"] += 1
        # Reservation MUST already exist on disk BEFORE trainer body executes!
        assert res_path.exists()
        # Simulate abrupt process crash (BaseException bypasses receipt write)
        raise SystemExit("simulated SIGKILL mid-fit")

    req = LaneFitRequest(
        lane="NBA",
        corpus_sha256="b" * 64,
        spec_sha256="c" * 64,
        trainer_owner="v17.binary_candidate_lifecycle.train_binary_candidate",
        runner=_crashing_runner,
    )
    budget = FittingBudgetSpec(
        run_id="CRASH_RUN_001",
        authorized_lanes=("NBA",),
        max_total_invocations=1,
        max_invocations_per_lane=1,
        owner_authorization_receipt="OWNER_AUTH_CRASH_TEST",
        fitting_authorized=True,
    )
    with pytest.raises(SystemExit):
        execute_idempotent_fitting_run([req], budget=budget, receipt_dir=tmp_path)
    assert calls["n"] == 1
    assert res_path.exists()

    # Subsequent invocation after crash MUST see consumed budget from reservation and NOT re-invoke!
    res_after = execute_idempotent_fitting_run([req], budget=budget, receipt_dir=tmp_path)
    assert calls["n"] == 1
    assert res_after["invocations_this_call"] == 0
    assert res_after["total_invocations_consumed"] == 1
    assert res_after["lane_results"]["NBA"]["status"] == "BLOCKED_LANE_BUDGET_EXHAUSTED"

    # Concurrent invocation while run lock is held MUST be rejected with zero invocations!
    lock_path = _run_lock_path(tmp_path, "CONC_RUN_002")
    lock_path.write_text('{"pid":99999}', encoding="utf-8")
    conc_calls = {"n": 0}
    conc_req = LaneFitRequest(
        lane="NBA",
        corpus_sha256="b" * 64,
        spec_sha256="c" * 64,
        trainer_owner="v17.binary_candidate_lifecycle.train_binary_candidate",
        runner=lambda: (conc_calls.__setitem__("n", conc_calls["n"] + 1) or {}),
    )
    conc_budget = FittingBudgetSpec(
        run_id="CONC_RUN_002",
        authorized_lanes=("NBA",),
        max_total_invocations=1,
        max_invocations_per_lane=1,
        owner_authorization_receipt="OWNER_AUTH_CONC_TEST",
        fitting_authorized=True,
    )
    res_conc = execute_idempotent_fitting_run([conc_req], budget=conc_budget, receipt_dir=tmp_path)
    assert res_conc["status"] == "BLOCKED_CONCURRENT_INVOCATION"
    assert "CONCURRENT_RUN_LOCK_ACTIVE" in res_conc["blockers"]
    assert res_conc["invocations_this_call"] == 0
    assert conc_calls["n"] == 0


def test_review_7824766275_prospective_mandatory_digests_keyed_receipt_and_no_override(monkeypatch):
    # 1. Default frozen spec MUST have mandatory challenger & calibrator digests and be immutable
    assert len(NCAAF_FROZEN_CHALLENGER_SPEC["challenger_artifact_sha256"]) == 64
    assert len(NCAAF_FROZEN_CHALLENGER_SPEC["calibrator_sha256"]) == 64
    with pytest.raises(TypeError):
        NCAAF_FROZEN_CHALLENGER_SPEC["freeze_timestamp_utc"] = "2020-01-01T00:00:00+00:00"  # type: ignore[index]

    # 2. Caller-supplied custom spec override MUST fail closed with UNTRUSTED_SPEC_OVERRIDE_REJECTED
    spec_missing = {
        k: v for k, v in NCAAF_FROZEN_CHALLENGER_SPEC.items()
        if k not in ("challenger_artifact_sha256", "calibrator_sha256")
    }
    bad_spec = verify_frozen_artifact_binding(
        artifact_bytes=b"a",
        expected_artifact_sha256=sha256(b"a").hexdigest(),
        calibrator_bytes=b"c",
        expected_calibrator_sha256=sha256(b"c").hexdigest(),
        corpus_bytes=b"x",
        expected_corpus_sha256=NCAAF_FROZEN_CHALLENGER_SPEC["historical_corpus_sha256"],
        spec=spec_missing,
        attestation_key=TEST_ATTEST_KEY,
    )
    assert bad_spec["binding_verified"] is False
    assert "UNTRUSTED_SPEC_OVERRIDE_REJECTED" in bad_spec["blockers"]

    # 3. Caller-forged unkeyed binding receipt and caller-asserted ledger_source_attested MUST fail
    spec, receipt, *_ = _frozen_fixture(monkeypatch)
    forged_receipt = {k: v for k, v in receipt.items() if k != "binding_attestation_hmac"}
    forged_receipt["binding_attestation_hmac"] = "a" * 64
    base = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
    raw_caller_record = {
        "event_id": "E1",
        "incumbent_event_id": "E1",
        "challenger_event_id": "E1",
        "settlement_event_id": "E1",
        "incumbent_capture_id": "C1",
        "challenger_capture_id": "C2",
        "incumbent_artifact_digest": spec["deployed_incumbent_checksum"],
        "challenger_artifact_digest": receipt["artifact_sha256"],
        "official_settlement_id": "S1",
        "official_settled_at_utc": (base + timedelta(hours=4)).isoformat(),
        "evidence_origin": "AUTHENTIC_PROSPECTIVE_CAPTURE",
        "ledger_source_attested": True,
        "captured_at_utc": (base - timedelta(hours=3)).isoformat(),
        "incumbent_captured_at_utc": (base - timedelta(hours=3)).isoformat(),
        "challenger_captured_at_utc": (base - timedelta(hours=3)).isoformat(),
        "incumbent_cutoff_utc": (base - timedelta(hours=1)).isoformat(),
        "challenger_cutoff_utc": (base - timedelta(hours=1)).isoformat(),
        "event_start_time_utc": base.isoformat(),
        "incumbent_probability": 0.55,
        "challenger_probability": 0.80,
        "target": 1,
        "features_complete": True,
    }
    res_forged = evaluate_prospective_paired_shadow(
        [raw_caller_record], binding_receipt=forged_receipt, spec=spec, attestation_key=TEST_ATTEST_KEY
    )
    assert "BINDING_RECEIPT_ATTESTATION_INVALID" in res_forged["blockers"]
    assert "UNATTESTED_PROSPECTIVE_SOURCE" in res_forged["blockers"]

    # 4. Acceptance-time freeze_timestamp_utc override is removed
    with pytest.raises(TypeError):
        evaluate_prospective_paired_shadow(
            [], binding_receipt=receipt, spec=spec, attestation_key=TEST_ATTEST_KEY,
            freeze_timestamp_utc="2020-01-01T00:00:00Z"  # type: ignore[call-arg]
        )


def test_package_g_hold_7825792454_unsealed_reader_custom_spec_and_cross_restart_attestation(monkeypatch):
    spec, receipt, art, cal, corpus = _frozen_fixture(monkeypatch)

    # 1. Directly constructed unsealed TrustedLedgerReader with caller callbacks MUST fail closed
    unsealed = TrustedLedgerReader(
        capture_pathway=TRUSTED_CAPTURE_PATHWAY,
        settlement_pathway=TRUSTED_SETTLEMENT_PATHWAY,
        read_incumbent_captures=lambda: [],
        read_challenger_captures=lambda: [],
        read_official_settlements=lambda: [],
    )
    res_unsealed = read_prospective_paired_records_from_trusted_ledger(
        unsealed, binding_receipt=receipt, spec=spec, attestation_key=TEST_ATTEST_KEY
    )
    assert res_unsealed["adapter_status"] == "ADAPTER_HOLD"
    assert "TRUSTED_LEDGER_READER_UNSEALED" in res_unsealed["blockers"]

    # 2. Custom replacement spec with weaker protocol thresholds MUST fail closed
    weak_spec = {
        **spec,
        "predeclared_protocol": {**spec["predeclared_protocol"], "min_prospective_events": 1},
    }
    res_weak = evaluate_prospective_paired_shadow(
        [], binding_receipt=receipt, spec=weak_spec, attestation_key=TEST_ATTEST_KEY
    )
    assert "UNTRUSTED_SPEC_OVERRIDE_REJECTED" in res_weak["blockers"]

    # 3. Missing durable protected attestation key fails closed
    monkeypatch.delenv(ATTESTATION_KEY_ENV_VAR, raising=False)
    no_key = verify_frozen_artifact_binding(
        artifact_bytes=art,
        expected_artifact_sha256=sha256(art).hexdigest(),
        calibrator_bytes=cal,
        expected_calibrator_sha256=sha256(cal).hexdigest(),
        corpus_bytes=corpus,
        expected_corpus_sha256=sha256(corpus).hexdigest(),
        spec=spec,
    )
    assert no_key["binding_verified"] is False
    assert "PROSPECTIVE_ATTESTATION_KEY_MISSING" in no_key["blockers"]

    # 4. Cross-process restart durability via protected env key
    monkeypatch.setenv(ATTESTATION_KEY_ENV_VAR, TEST_ATTEST_KEY.decode("utf-8"))
    base = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
    records = _make_attested_records(52, spec=spec, receipt=receipt, base=base)
    res_restart = evaluate_prospective_paired_shadow(records, binding_receipt=receipt, spec=spec)
    assert res_restart["disposition"] == "PROSPECTIVE_ACCEPTED_FOR_OWNER_REVIEW"


def test_package_g_mandatory_artifact_and_calibrator_serialization_and_corruption_block(tmp_path):
    # 1. Missing calibrator payload emits typed FAILED_ARTIFACT_PERSISTENCE without retry or extra budget
    calls = {"n": 0}
    def _runner_missing_cal():
        calls["n"] += 1
        return {
            "artifact_id": "NBA_ART_1",
            "artifact_payload": {"weights": [0.1, 0.2]},
            "metrics": {"brier": 0.21},
        }

    req = LaneFitRequest(
        lane="NBA",
        corpus_sha256="b" * 64,
        spec_sha256="c" * 64,
        trainer_owner="v17.binary_candidate_lifecycle.train_binary_candidate",
        runner=_runner_missing_cal,
    )
    budget = FittingBudgetSpec(
        run_id="PKG_G_SER_001",
        authorized_lanes=("NBA",),
        max_total_invocations=1,
        max_invocations_per_lane=1,
        owner_authorization_receipt="OWNER_AUTH_G",
        fitting_authorized=True,
    )
    r1 = execute_idempotent_fitting_run([req], budget=budget, receipt_dir=tmp_path)
    assert calls["n"] == 1
    assert r1["lane_results"]["NBA"]["status"] == "FAILED_ARTIFACT_PERSISTENCE"
    assert r1["lane_results"]["NBA"]["failure_code"] == "CALIBRATOR_PAYLOAD_MISSING"
    assert r1["lane_results"]["NBA"]["payloads_persisted_verified"] is False
    assert r1["total_invocations_consumed"] == 1

    # Re-running does NOT automatically retry or consume another invocation
    r2 = execute_idempotent_fitting_run([req], budget=budget, receipt_dir=tmp_path)
    assert calls["n"] == 1
    assert r2["lane_results"]["NBA"]["status"] == "BLOCKED_LANE_BUDGET_EXHAUSTED"

    # 2. Successful persistence writes verified bytes; deleting persisted artifact blocks resume
    ok_calls = {"n": 0}
    def _runner_ok():
        ok_calls["n"] += 1
        return {
            "artifact_id": "NHL_ART_1",
            "artifact_payload": {"weights": [0.3, -0.2]},
            "calibrator_id": "NHL_CAL_1",
            "calibrator_payload": {"method": "EMPIRICAL_WILSON_BINS_V1", "bins": []},
            "metrics": {"brier": 0.22},
        }
    req_ok = LaneFitRequest(
        lane="NHL",
        corpus_sha256="d" * 64,
        spec_sha256="e" * 64,
        trainer_owner="v17.binary_candidate_lifecycle.train_binary_candidate",
        runner=_runner_ok,
    )
    budget_ok = FittingBudgetSpec(
        run_id="PKG_G_SER_002",
        authorized_lanes=("NHL",),
        max_total_invocations=1,
        max_invocations_per_lane=1,
        owner_authorization_receipt="OWNER_AUTH_G2",
        fitting_authorized=True,
    )
    res_ok = execute_idempotent_fitting_run([req_ok], budget=budget_ok, receipt_dir=tmp_path)
    assert res_ok["lane_results"]["NHL"]["status"] == "COMPLETED"
    assert res_ok["lane_results"]["NHL"]["payloads_persisted_verified"] is True
    art_path = res_ok["lane_results"]["NHL"]["artifact_path"]
    cal_path = res_ok["lane_results"]["NHL"]["calibrator_path"]
    assert sha256(open(art_path, "rb").read()).hexdigest() == res_ok["lane_results"]["NHL"]["artifact_sha256"]
    assert sha256(open(cal_path, "rb").read()).hexdigest() == res_ok["lane_results"]["NHL"]["calibrator_sha256"]

    # Corrupt persisted artifact on disk -> resume MUST fail closed with zero trainer invocations
    open(art_path, "wb").write(b"corrupted-bytes")
    res_corrupt = execute_idempotent_fitting_run([req_ok], budget=budget_ok, receipt_dir=tmp_path)
    assert ok_calls["n"] == 1
    assert res_corrupt["lane_results"]["NHL"]["status"] == "BLOCKED_ARTIFACT_PAYLOAD_MISSING_OR_CORRUPTED"
    assert res_corrupt["lane_results"]["NHL"]["artifact_verified"] is False


def test_review_7824766275_nfl_resolver_same_snapshot_hex_finite_chronology_and_metadata():
    from research.wow_rvi_001.rvi_package_d_nfl_outcome_reconciliation import (
        reconcile_nfl_operational_outcomes,
    )

    snap_a = "a" * 64
    snap_b = "b" * 64
    stl_sha = "c" * 64
    base_pred = {
        "prediction_id": "P1",
        "sport": "NFL",
        "event_id": "EVT_1",
        "participant_id": "PLAYER_1",
        "market_family": "PASSING_YARDS",
        "direction": "MORE",
        "line": 250.5,
        "snapshot_sha256": snap_a,
        "expected_snapshot_sha256": snap_a,
        "event_start_time_utc": "2026-11-22T18:00:00+00:00",
    }
    base_stl = {
        "event_id": "EVT_1",
        "participant_id": "PLAYER_1",
        "market_family": "PASSING_YARDS",
        "direction": "MORE",
        "line": 250.5,
        "snapshot_sha256": snap_a,
        "outcome": "WIN",
        "settlement_id": "STL_1",
        "settlement_source": "NFLVERSE_OFFICIAL",
        "settlement_sha256": stl_sha,
        "settled_at_utc": "2026-11-22T22:00:00+00:00",
    }

    # 1. Cross-snapshot settlement MUST NOT match
    cross = reconcile_nfl_operational_outcomes([base_pred], [{**base_stl, "snapshot_sha256": snap_b}])
    assert cross["reconciled_count"] == 0
    assert cross["unmatched_count"] == 1

    # 2. Missing expected_snapshot_sha256 MUST reject
    no_exp = {k: v for k, v in base_pred.items() if k != "expected_snapshot_sha256"}
    res_no_exp = reconcile_nfl_operational_outcomes([no_exp], [base_stl])
    assert res_no_exp["reconciled_count"] == 0
    assert res_no_exp["rejected_records"][0]["reason"] == "NFL_AMBIGUOUS_PROVENANCE_EXPECTED_SNAPSHOT_MISSING"

    # 3. Non-hex 64-char digest, non-finite line, bool line, missing event_start_time_utc MUST reject
    bad_preds = [
        {**base_pred, "prediction_id": "P_HEX", "snapshot_sha256": "z" * 64, "expected_snapshot_sha256": "z" * 64},
        {**base_pred, "prediction_id": "P_NAN", "line": float("nan")},
        {**base_pred, "prediction_id": "P_BOOL", "line": True},
        {k: v for k, v in base_pred.items() if k != "event_start_time_utc"},
    ]
    res_bad = reconcile_nfl_operational_outcomes(bad_preds, [base_stl])
    assert res_bad["reconciled_count"] == 0
    assert res_bad["rejected_count"] == 4

    # 4. Conflicting settlement reference metadata (same outcome & id, different settlement_sha256) MUST reject
    conf_stl = {**base_stl, "settlement_sha256": "f" * 64}
    res_meta = reconcile_nfl_operational_outcomes([base_pred], [base_stl, conf_stl])
    assert res_meta["reconciled_count"] == 0
    assert res_meta["rejected_records"][0]["reason"] == "NFL_AMBIGUOUS_CONFLICTING_SETTLEMENTS"


def test_package_f_soccer_expected_classes_default_ordering_and_mlb_refit_cohort_adapter():
    from v17.multiclass_candidate_lifecycle import MulticlassTrainingRow, train_multiclass_candidate
    from v17.refit_scheduler import RefitEvidenceError, build_recalibration_candidate
    from research.wow_rvi_001.rvi_package_d_fitting_runner import build_mlb_pitcher_strikeouts_refit_rows

    # 1. Soccer train_multiclass_candidate works with default expected_classes and preserves HOME/DRAW/AWAY ordering
    base = datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc)
    outcomes = ("HOME", "DRAW", "AWAY")
    s_rows = []
    for i in range(540):
        ev_t = base + timedelta(hours=i * 6)
        y = outcomes[i % 3]
        f0 = 1.5 if y == "HOME" else (0.0 if y == "DRAW" else -1.5)
        f1 = 0.5 if y == "DRAW" else -0.5
        s_rows.append(
            MulticlassTrainingRow(
                event_id=f"SOC_{i:04d}",
                event_start_time=ev_t.isoformat(),
                feature_as_of=(ev_t - timedelta(hours=2)).isoformat(),
                outcome=y,
                features={"rating_diff": f0 + (i % 5) * 0.05, "draw_propensity": f1},
                source_manifest_sha256="a" * 64,
            )
        )
    cand = train_multiclass_candidate(
        s_rows,
        model_family="SOCCER_1X2_UNIT_TEST",
        feature_names=("rating_diff", "draw_propensity"),
    )
    assert cand.classes == ("HOME", "DRAW", "AWAY")
    assert cand.artifact_payload["classes"] == ["HOME", "DRAW", "AWAY"]
    assert set(cand.calibrator_payload["test_reliability"].keys()) == {"HOME", "DRAW", "AWAY"}
    assert cand.calibrator_payload["temperature"] > 0.0

    # 2. MLB pitcher strikeouts refit adapter resolves REFIT_COHORT_MISMATCH and still rejects mismatched cohorts
    tkey = "PROP|MLB|MLB|PLAYER_PROP|PITCHER_STRIKEOUTS|MLB_PITCHER_SO_V1|V1|CAL_V1"
    raw_mlb = []
    for i in range(90):
        ev_t = base + timedelta(days=i)
        raw_mlb.append({
            "prediction_id": f"MLB_K_{i:03d}",
            "event_id": f"MLB_EVT_{i:03d}",
            "direction": "MORE",
            "mts": (ev_t - timedelta(hours=3)).isoformat(),
            "ets": ev_t.isoformat(),
            "sts": (ev_t + timedelta(hours=5)).isoformat(),
            "cp": 0.62 if i % 2 == 0 else 0.41,
            "hit": bool(i % 2 == 0),
        })
    adapted = build_mlb_pitcher_strikeouts_refit_rows(raw_mlb, direction="MORE", target_key=tkey)
    assert len(adapted) == 90
    proposal = {
        "proposal_id": "UNIT_MLB_K_MORE",
        "proposal_type": "RECALIBRATION_CHALLENGER",
        "target_key": tkey,
        "automatic_promotion": False,
        "can_execute": False,
    }
    res = build_recalibration_candidate(proposal, adapted)
    assert res["fit_event_n"] >= 50
    assert res["diagnostic_event_n"] >= 20
    assert res["can_execute"] is False

    # Mismatched cohort_key MUST still fail closed with REFIT_COHORT_MISMATCH
    bad_adapted = [dict(r) for r in adapted]
    bad_adapted[0]["cohort_key"] = "WRONG_COHORT"
    with pytest.raises(RefitEvidenceError, match="REFIT_COHORT_MISMATCH"):
        build_recalibration_candidate(proposal, bad_adapted)


def test_package_h_server_key_binding_rejects_caller_chosen_keys_and_unattested_duck_client(monkeypatch):
    from research.wow_rvi_001.rvi_package_c_prospective_validation import (
        compute_supabase_client_attestation,
        open_trusted_ledger_reader_from_supabase,
    )

    spec, receipt, art, cal, corpus = _frozen_fixture(monkeypatch)
    rogue_key = b"rogue-caller-chosen-key-32bytes!!"

    # 1. Caller-chosen attestation_key differing from server env key MUST fail closed
    bad_bind = verify_frozen_artifact_binding(
        artifact_bytes=art,
        expected_artifact_sha256=sha256(art).hexdigest(),
        calibrator_bytes=cal,
        expected_calibrator_sha256=sha256(cal).hexdigest(),
        corpus_bytes=corpus,
        expected_corpus_sha256=sha256(corpus).hexdigest(),
        spec=spec,
        attestation_key=rogue_key,
    )
    assert bad_bind["binding_verified"] is False
    assert "PROSPECTIVE_ATTESTATION_KEY_MISSING" in bad_bind["blockers"]

    # 2. Caller-chosen snapshot_hmac_key differing from server env key MUST be rejected
    rogue_mac = compute_ledger_snapshot_mac(
        snapshot_hmac_key=rogue_key,
        capture_pathway=TRUSTED_CAPTURE_PATHWAY,
        settlement_pathway=TRUSTED_SETTLEMENT_PATHWAY,
        incumbent_captures=[],
        challenger_captures=[],
        official_settlements=[],
    )
    with pytest.raises(ValueError, match="LEDGER_SNAPSHOT_SERVER_KEY_INVALID_OR_MISSING"):
        open_trusted_ledger_reader_from_authenticated_snapshot(
            snapshot_hmac_key=rogue_key,
            snapshot_mac=rogue_mac,
            incumbent_captures=[],
            challenger_captures=[],
            official_settlements=[],
        )

    # 3. Unauthenticated duck-typed Supabase client object MUST be rejected
    class FakeSupabaseClient:
        def table(self, name):
            return self

    with pytest.raises(ValueError, match="SUPABASE_CLIENT_ATTESTATION_REQUIRED"):
        open_trusted_ledger_reader_from_supabase(FakeSupabaseClient())

    # 4. Wrong client attestation MAC MUST be rejected
    with pytest.raises(ValueError, match="SUPABASE_CLIENT_ATTESTATION_INVALID"):
        open_trusted_ledger_reader_from_supabase(
            FakeSupabaseClient(),
            client_id="fake-client-1",
            client_attestation_mac="0" * 64,
        )

    # 5. Server-key attested adapter succeeds and mints a sealed reader
    valid_cmac = compute_supabase_client_attestation(
        client_id="server-adapter-1", attestation_key=TEST_ATTEST_KEY
    )
    sealed_reader = open_trusted_ledger_reader_from_supabase(
        FakeSupabaseClient(),
        client_id="server-adapter-1",
        client_attestation_mac=valid_cmac,
    )
    assert isinstance(sealed_reader, TrustedLedgerReader)

