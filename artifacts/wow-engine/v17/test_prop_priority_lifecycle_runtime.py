import asyncio
import inspect
import json
import logging
from datetime import timedelta
from pathlib import Path

import pytest

import v17.prop_priority_lifecycle_runtime as priority_runtime
import v17.prop_production_registration as registration
from v17.prop_priority_lifecycle_runtime import (
    AUDIT_STAGE_LOG_PREFIX,
    CertificationStageReuseError,
    PriorityPropDurableAuditRequest,
    _bracket_health_persistence,
    _canonical_route_token,
    _timed_safe_stage,
    _validated_certification_for_reuse,
    run_priority_durable_audit,
)
from v17.prop_production_registration import (
    PropProductionRegistrationAuditRequest,
    ReviewedCertificationRelease,
    _run_prop_production_registration_audit_from_cert,
    run_prop_production_registration_audit,
)
from v17.test_prop_universal_forward_evidence import NOW, _Db, _Market, _Query, _Result, _snapshot


class _BatchUpsertQuery(_Query):
    def upsert(self, payload, **kwargs):
        if isinstance(payload, list):
            self._batch_upsert = [dict(item) for item in payload]
            return self
        return super().upsert(payload, **kwargs)

    def execute(self):
        batch = getattr(self, "_batch_upsert", None)
        if batch is not None:
            self.db.tables.setdefault(self.table, []).extend(batch)
            return _Result(batch)
        return super().execute()


class _AuditDb(_Db):
    def table(self, name):
        return _BatchUpsertQuery(self, name, self.tables.setdefault(name, []))


def _parse_stage_logs(records: list[logging.LogRecord]) -> list[dict]:
    events = []
    for record in records:
        msg = record.getMessage()
        if msg.startswith(f"{AUDIT_STAGE_LOG_PREFIX} "):
            events.append(json.loads(msg[len(AUDIT_STAGE_LOG_PREFIX) + 1:]))
    return events


def _frozen_db() -> _AuditDb:
    snap_id = "00000000-0000-0000-0000-00000000c101"
    snap = _snapshot(snap_id)
    snap.update({
        "sport": "NFL",
        "stat_type": "RECEIVING_YARDS",
        "event_id": "NFL:2026_16_BUF_NE",
        "player": "Test Receiver",
        "line": 54.5,
        "captured_at": (NOW - timedelta(hours=3)).isoformat(),
        "event_start_time": (NOW - timedelta(hours=1)).isoformat(),
    })
    checksum = "a" * 64
    pred_id = "00000000-0000-0000-0000-00000000f101"
    return _AuditDb({
        "wow_prop_evidence_snapshots": [snap],
        "wow_prop_fitted_model_artifacts": [{
            "artifact_id": "00000000-0000-0000-0000-00000000a101",
            "provider_identity": "WOW_PROP_FITTED_MODEL_V1",
            "sport": "NFL",
            "stat_type": "RECEIVING_YARDS",
            "feature_schema_version": "PROP_FEATURES_V1",
            "feature_transform_version": "V1",
            "specialist_version": "V1",
            "model_family": "NFL_PROP_ROLLING_FITTED_V1",
            "model_artifact_version": "2026_09_20",
            "calibrator_version": "NFL_RECYDS_LINE_PLATT_HISTORICAL_REPLAY_V1",
            "certification_id": "PROP-CERT-NFL-RECYDS-V1",
            "lifecycle_state": "PROSPECTIVE_CERTIFIED",
            "training_dataset_hash": "dataset-sha",
            "training_code_sha": "code-sha",
            "artifact_checksum": checksum,
            "validation_metrics": {},
            "promoted": True,
            "active": True,
            "probability_publishable": True,
            "can_execute": False,
            "candidate_research_active": False,
        }],
        "wow_predictions": [{
            "prediction_id": pred_id,
            "event_id": "NFL:2026_16_BUF_NE",
            "event_start_time": (NOW - timedelta(hours=1)).isoformat(),
            "model_timestamp": (NOW - timedelta(hours=2, minutes=30)).isoformat(),
            "locked_at": (NOW - timedelta(hours=2)).isoformat(),
            "source_snapshot_id": snap_id,
            "player": "Test Receiver",
            "sport": "NFL",
            "stat_type": "RECEIVING_YARDS",
            "line": 54.5,
            "direction": "MORE",
            "model_family": "NFL_PROP_ROLLING_FITTED_V1",
            "model_artifact_version": "2026_09_20",
            "model_artifact_checksum": checksum,
            "feature_schema_version": "PROP_FEATURES_V1",
            "calibration_version": "NFL_RECYDS_LINE_PLATT_HISTORICAL_REPLAY_V1",
            "calibration_status": "CALIBRATED",
            "calibrated_probability": 0.58,
            "calibrated_probability_lower_bound": 0.52,
            "raw_model_probability": 0.59,
            "model_provider_identity": "WOW_PROP_FITTED_MODEL_V1",
            "evidence_source_kind": "IMMUTABLE_PREGAME_SETTLED",
        }],
        "wow_outcomes": [{
            "prediction_id": pred_id,
            "hit": True,
            "push": False,
            "void": False,
            "actual_stat": 71.0,
            "settlement_source": "NFL_CANONICAL_NFLVERSE_PLAYER_STATS",
            "settlement_timestamp": NOW.isoformat(),
            "created_at": NOW.isoformat(),
        }],
        "wow_prop_lifecycle_health_snapshots": [],
    })


def test_priority_runtime_splits_network_settlement_from_db_first_audit():
    repo_root = Path(__file__).resolve().parents[3]
    runtime = (repo_root / "artifacts" / "wow-engine" / "v17" / "prop_priority_lifecycle_runtime.py").read_text()
    route = (repo_root / "artifacts" / "wow-engine" / "v17" / "prop_forward_cohort_route.py").read_text()

    assert '/v17/prop-priority-settlement-run' in runtime
    assert '/v17/prop-priority-durable-audit-run' in runtime
    assert 'run_exact_route_settlement' in runtime
    assert 'run_prop_certification_audit' in runtime
    assert 'run_prop_production_registration_audit' in runtime
    assert 'run_prop_calibrator_candidate_audit' in runtime
    assert 'persist_lifecycle_health' in runtime
    assert 'run_universal_prop_forward_evidence' not in runtime
    assert 'from v17.prop_forward_cohort_identity import FORWARD_EVIDENCE_KIND, is_forward_evidence' in runtime
    assert 'automatic_certification' in runtime
    assert 'automatic_promotion' in runtime
    assert '"can_execute": False' in runtime
    assert 'scout_route_auth_dependency' in runtime
    assert 'install_priority_prop_lifecycle_runtime' in route


def test_durable_audit_counts_independent_theses_and_exact_artifact_identity():
    repo_root = Path(__file__).resolve().parents[3]
    runtime = (repo_root / "artifacts" / "wow-engine" / "v17" / "prop_priority_lifecycle_runtime.py").read_text()

    assert 'COUNTING_BASIS = "UNIQUE_EVENT_PLAYER_STAT_LINE_THESIS"' in runtime
    assert 'feature_schema_version' in runtime
    assert 'model_artifact_version' in runtime
    assert 'model_artifact_checksum' in runtime
    assert 'calibration_version' in runtime
    assert 'quarantined = quarantine_reasons(db, forward)' in runtime
    assert 'route_theses = {_thesis_key(row) for row in eligible}' in runtime
    assert 'artifact_cohorts' in runtime
    assert 'forward_unsettled_n' in runtime


def test_priority_durable_audit_exposes_diagnostic_without_creating_a_new_gate():
    repo_root = Path(__file__).resolve().parents[3]
    runtime = (repo_root / "artifacts" / "wow-engine" / "v17" / "prop_priority_lifecycle_runtime.py").read_text()
    assert "from v17.prop_operator_summary import summarize_prop_routes" in runtime
    assert 'result["operator_summary"] = summarize_prop_routes(' in runtime
    assert "run_prop_production_registration_audit" in runtime
    assert 'result["automatic_certification"] = False' in runtime
    assert 'result["automatic_promotion"] = False' in runtime


def test_timed_safe_stage_emits_start_before_call_and_end_or_fail_without_pii(caplog):
    ticks = iter([10.0, 12.3456, 20.0, 21.5, 30.0, 33.25])
    observed_during_call: list[dict] = []

    with caplog.at_level(logging.WARNING, logger="wow.v17.prop_priority_lifecycle_runtime"):
        def ok_call():
            observed_during_call.extend(_parse_stage_logs(caplog.records))
            return {"ok": True}

        passed = _timed_safe_stage(
            "DURABLE_FORWARD_EVIDENCE_AUDIT",
            ok_call,
            cycle_id="cycle-1",
            routes_requested=4,
            perf_clock=lambda: next(ticks),
        )
        assert len(observed_during_call) == 1
        assert observed_during_call[0] == {
            "can_execute": False,
            "cycle_id": "cycle-1",
            "event": "START",
            "routes_requested": 4,
            "stage": "DURABLE_FORWARD_EVIDENCE_AUDIT",
        }
        assert passed["status"] == "PASS"
        assert passed["elapsed_seconds"] == 2.346

        def failing_call():
            raise ValueError("secret-token-or-player-name-must-never-be-logged")

        failed = _timed_safe_stage(
            "CALIBRATION_CERTIFICATION_READINESS",
            failing_call,
            cycle_id="cycle-1",
            routes_requested=4,
            perf_clock=lambda: next(ticks),
        )
        assert failed["status"] == "FAILED"
        assert failed["error_type"] == "ValueError"
        assert failed["elapsed_seconds"] == 1.5

        def cancelled_call():
            raise asyncio.CancelledError("simulated proxy disconnect")

        with pytest.raises(asyncio.CancelledError):
            _timed_safe_stage(
                "CALIBRATOR_CANDIDATE_EVIDENCE",
                cancelled_call,
                cycle_id="cycle-1",
                routes_requested=4,
                perf_clock=lambda: next(ticks),
            )

    raw_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "secret-token-or-player-name" not in raw_text
    assert "simulated proxy disconnect" not in raw_text
    events = _parse_stage_logs(caplog.records)
    assert [(e["stage"], e["event"], e.get("status"), e.get("failure_code")) for e in events] == [
        ("DURABLE_FORWARD_EVIDENCE_AUDIT", "START", None, None),
        ("DURABLE_FORWARD_EVIDENCE_AUDIT", "END", "PASS", None),
        ("CALIBRATION_CERTIFICATION_READINESS", "START", None, None),
        ("CALIBRATION_CERTIFICATION_READINESS", "FAIL", "FAILED", "ValueError"),
        ("CALIBRATOR_CANDIDATE_EVIDENCE", "START", None, None),
        ("CALIBRATOR_CANDIDATE_EVIDENCE", "FAIL", "CANCELLED", "CancelledError"),
    ]


def test_interrupted_later_stage_leaves_prior_stage_breadcrumbs_in_server_logs(monkeypatch, caplog):
    db = _frozen_db()
    req = PriorityPropDurableAuditRequest(routes=["NFL:RECEIVING_YARDS"])

    def abort_on_candidate(*_args, **_kwargs):
        # Verify earlier completed stages + active stage START are already flushed to server logs
        prior = _parse_stage_logs(caplog.records)
        assert [
            (e["stage"], e["event"]) for e in prior
        ] == [
            ("DURABLE_FORWARD_EVIDENCE_AUDIT", "START"),
            ("DURABLE_FORWARD_EVIDENCE_AUDIT", "END"),
            ("CALIBRATION_CERTIFICATION_READINESS", "START"),
            ("CALIBRATION_CERTIFICATION_READINESS", "END"),
            ("PRODUCTION_REGISTRATION_AUDIT", "START"),
            ("PRODUCTION_REGISTRATION_AUDIT", "END"),
            ("CALIBRATOR_CANDIDATE_EVIDENCE", "START"),
        ]
        raise asyncio.CancelledError()

    monkeypatch.setattr(priority_runtime, "run_prop_calibrator_candidate_audit", abort_on_candidate)
    with caplog.at_level(logging.WARNING, logger="wow.v17.prop_priority_lifecycle_runtime"):
        with pytest.raises(asyncio.CancelledError):
            run_priority_durable_audit(req, db=db)

    events = _parse_stage_logs(caplog.records)
    assert events[-1]["stage"] == "CALIBRATOR_CANDIDATE_EVIDENCE"
    assert events[-1]["event"] == "FAIL"
    assert events[-1]["status"] == "CANCELLED"
    assert events[-1]["failure_code"] == "CancelledError"


def test_durable_audit_brackets_all_stages_and_health_persistence_with_and_without_scorer(monkeypatch, caplog):
    db = _frozen_db()
    clock_val = [100.0]

    def step_clock():
        clock_val[0] += 0.25
        return clock_val[0]

    req = PriorityPropDurableAuditRequest(routes=["NFL:RECEIVING_YARDS"])
    with caplog.at_level(logging.WARNING, logger="wow.v17.prop_priority_lifecycle_runtime"):
        without_scorer = run_priority_durable_audit(req, db=db, perf_clock=step_clock)

    assert set(without_scorer["stage_timings_seconds"]) == {
        "DURABLE_FORWARD_EVIDENCE_AUDIT",
        "CALIBRATION_CERTIFICATION_READINESS",
        "PRODUCTION_REGISTRATION_AUDIT",
        "CALIBRATOR_CANDIDATE_EVIDENCE",
        "HEALTH_PERSISTENCE",
    }
    assert all(v == 0.25 for v in without_scorer["stage_timings_seconds"].values())
    assert without_scorer["health_persistence"]["status"] == "PASS"
    assert without_scorer["can_execute"] is False

    caplog.clear()
    future_snap = _snapshot("00000000-0000-0000-0000-00000000c202")
    future_snap.update({
        "sport": "NFL",
        "stat_type": "RECEIVING_YARDS",
        "event_id": "NFL:2026_17_MIA_NE",
        "player": "Future Receiver",
        "line": 61.5,
        "captured_at": (NOW - timedelta(minutes=15)).isoformat(),
        "event_start_time": (NOW + timedelta(hours=2)).isoformat(),
    })
    db.tables["wow_prop_evidence_snapshots"].append(future_snap)
    with caplog.at_level(logging.WARNING, logger="wow.v17.prop_priority_lifecycle_runtime"):
        with_scorer = run_priority_durable_audit(
            req, db=db, market_api=_Market(), now=NOW, perf_clock=step_clock
        )

    assert "PREGAME_FORWARD_SCORING" in with_scorer["stage_timings_seconds"]
    assert "HEALTH_PERSISTENCE" in with_scorer["stage_timings_seconds"]
    events = _parse_stage_logs(caplog.records)
    cycle_ids = {e["cycle_id"] for e in events}
    assert cycle_ids == {with_scorer["cycle_id"]}
    assert [(e["stage"], e["event"]) for e in events] == [
        ("PREGAME_FORWARD_SCORING", "START"),
        ("PREGAME_FORWARD_SCORING", "END"),
        ("DURABLE_FORWARD_EVIDENCE_AUDIT", "START"),
        ("DURABLE_FORWARD_EVIDENCE_AUDIT", "END"),
        ("CALIBRATION_CERTIFICATION_READINESS", "START"),
        ("CALIBRATION_CERTIFICATION_READINESS", "END"),
        ("PRODUCTION_REGISTRATION_AUDIT", "START"),
        ("PRODUCTION_REGISTRATION_AUDIT", "END"),
        ("CALIBRATOR_CANDIDATE_EVIDENCE", "START"),
        ("CALIBRATOR_CANDIDATE_EVIDENCE", "END"),
        ("HEALTH_PERSISTENCE", "START"),
        ("HEALTH_PERSISTENCE", "END"),
    ]

    # Health persistence failure logs FAIL breadcrumb and preserves typed payload.
    caplog.clear()
    monkeypatch.setattr(
        priority_runtime.lifecycle_base,
        "persist_lifecycle_health",
        lambda *_a, **_kw: {
            "status": "HEALTH_PERSISTENCE_UNAVAILABLE",
            "persisted_n": 0,
            "error_type": "ConnectionError",
            "can_execute": False,
        },
    )
    with caplog.at_level(logging.WARNING, logger="wow.v17.prop_priority_lifecycle_runtime"):
        persisted, elapsed = _bracket_health_persistence(
            db,
            cycle_id="cycle-persist-fail",
            dashboard=without_scorer["dashboard"],
            routes_requested=1,
            perf_clock=step_clock,
        )
    assert persisted["status"] == "HEALTH_PERSISTENCE_UNAVAILABLE"
    assert elapsed == 0.25
    fail_events = _parse_stage_logs(caplog.records)
    assert fail_events == [
        {
            "can_execute": False,
            "cycle_id": "cycle-persist-fail",
            "event": "START",
            "routes_requested": 1,
            "stage": "HEALTH_PERSISTENCE",
        },
        {
            "can_execute": False,
            "cycle_id": "cycle-persist-fail",
            "elapsed_seconds": 0.25,
            "event": "FAIL",
            "failure_code": "ConnectionError",
            "routes_requested": 1,
            "stage": "HEALTH_PERSISTENCE",
            "status": "HEALTH_PERSISTENCE_UNAVAILABLE",
        },
    ]


def test_same_invocation_certification_reuse_cuts_calls_to_one_with_exact_standalone_parity(monkeypatch):
    # Required keyword-only db parameter is preserved on both public and private registration functions.
    for fn in (run_prop_production_registration_audit, _run_prop_production_registration_audit_from_cert):
        param = inspect.signature(fn).parameters["db"]
        assert param.kind is inspect.Parameter.KEYWORD_ONLY
        assert param.default is inspect.Parameter.empty
    with pytest.raises(TypeError):
        run_prop_production_registration_audit(PropProductionRegistrationAuditRequest(routes=["NFL:RECEIVING_YARDS"]))  # type: ignore[call-arg]

    db = _frozen_db()
    routes = ["NFL:RECEIVING_YARDS", "NFL:PASSING_YARDS"]
    standalone_calls = 0
    real_cert = registration.run_prop_certification_audit

    def count_standalone_cert(*args, **kwargs):
        nonlocal standalone_calls
        standalone_calls += 1
        return real_cert(*args, **kwargs)

    monkeypatch.setattr(registration, "run_prop_certification_audit", count_standalone_cert)
    standalone_reg = run_prop_production_registration_audit(
        PropProductionRegistrationAuditRequest(routes=routes), db=db
    )
    assert standalone_calls == 1

    durable_cert_calls = 0
    real_runtime_cert = priority_runtime.run_prop_certification_audit

    def count_durable_cert(*args, **kwargs):
        nonlocal durable_cert_calls
        durable_cert_calls += 1
        return real_runtime_cert(*args, **kwargs)

    monkeypatch.setattr(priority_runtime, "run_prop_certification_audit", count_durable_cert)
    durable = run_priority_durable_audit(PriorityPropDurableAuditRequest(routes=routes), db=db)
    # Certification runs once in durable audit (not twice: registration reuses it).
    assert durable_cert_calls == 1
    assert standalone_calls == 1
    assert durable["production_registration"]["status"] == "PASS"
    assert json.dumps(durable["production_registration"]["result"], sort_keys=True) == json.dumps(
        standalone_reg, sort_keys=True
    )

    # Receipt-store outage parity on the extracted helper vs standalone path.
    release = ReviewedCertificationRelease(
        sport="NFL",
        stat_type="RECEIVING_YARDS",
        feature_schema_version="PROP_FEATURES_V1",
        model_family="NFL_PROP_ROLLING_FITTED_V1",
        model_artifact_version="2026_09_20",
        artifact_checksum="a" * 64,
        calibrator_version="NFL_RECYDS_LINE_PLATT_HISTORICAL_REPLAY_V1",
        calibration_evidence_hash="evidence-hash",
        certification_id="PROP-CERT-NFL-RECYDS-V1",
        certification_review_status="APPROVED",
        deterministic_replay_ready=True,
        source_provenance_ready=True,
    )
    monkeypatch.setattr(registration, "REVIEWED_CERTIFICATION_RELEASES", {
        registration._release_key("NFL", "RECEIVING_YARDS", "2026_09_20", "a" * 64): release,
    })

    def raise_store_outage(*_args, **_kwargs):
        raise registration.CanaryReceiptStoreUnavailable("CANARY_RECEIPT_STORE_UNAVAILABLE")

    monkeypatch.setattr(registration, "_canary_receipts", raise_store_outage)
    standalone_outage = run_prop_production_registration_audit(
        PropProductionRegistrationAuditRequest(routes=routes), db=db
    )
    durable_outage = run_priority_durable_audit(PriorityPropDurableAuditRequest(routes=routes), db=db)
    assert json.dumps(durable_outage["production_registration"]["result"], sort_keys=True) == json.dumps(
        standalone_outage, sort_keys=True
    )
    rec_row = next(r for r in durable_outage["production_registration"]["result"]["route_rows"] if r["stat_type"] == "RECEIVING_YARDS")
    assert "CANARY_RECEIPT_STORE_UNAVAILABLE" in rec_row["blockers"]
    assert rec_row["production_numerical_authority"] is False


def test_failed_or_mismatched_certification_stage_fails_closed_without_reuse(monkeypatch):
    db = _frozen_db()

    # 1. Failed first certification stage never enters the registration helper or manufactures PASS.
    helper_entered = False

    def forbidden_helper(*_args, **_kwargs):
        nonlocal helper_entered
        helper_entered = True
        return {}

    def boom_cert(*_args, **_kwargs):
        raise RuntimeError("certification store unavailable")

    monkeypatch.setattr(priority_runtime, "run_prop_certification_audit", boom_cert)
    monkeypatch.setattr(priority_runtime, "_run_prop_production_registration_audit_from_cert", forbidden_helper)
    failed_run = run_priority_durable_audit(
        PriorityPropDurableAuditRequest(routes=["NFL:RECEIVING_YARDS"]), db=db
    )
    assert helper_entered is False
    assert failed_run["certification_readiness"]["status"] == "FAILED"
    assert failed_run["production_registration"]["status"] == "FAILED"
    assert failed_run["production_registration"]["error_type"] == "CertificationStageReuseError"
    assert "PRODUCTION_REGISTRATION_AUDIT" in failed_run["failed_stages"]
    assert failed_run["run_status"] == "COMPLETED_WITH_STAGE_BLOCKERS"
    assert failed_run["can_execute"] is False

    # 2. Validator rejects malformed tokens, missing/duplicate/mismatched inventory, bool counts, and include_inactive!=True.
    valid_stage = {
        "stage": "CALIBRATION_CERTIFICATION_READINESS",
        "status": "PASS",
        "can_execute": False,
        "result": {
            "status": "PROP_CERTIFICATION_AUDIT_COMPLETE",
            "artifact_rows": [],
            "route_policy_inventory": [{"sport": "NFL", "stat_type": "RECEIVING_YARDS"}],
            "reviewed_policy_count": 0,
            "certified_pass_n": 0,
            "can_execute": False,
        },
    }
    assert _validated_certification_for_reuse(
        valid_stage, expected_tokens=("NFL:RECEIVING_YARDS",), include_inactive=True
    ) == valid_stage["result"]

    with pytest.raises(CertificationStageReuseError, match="INCLUDE_INACTIVE"):
        _validated_certification_for_reuse(valid_stage, expected_tokens=("NFL:RECEIVING_YARDS",), include_inactive=False)
    with pytest.raises(CertificationStageReuseError, match="EMPTY_ROUTE_SCOPE"):
        _validated_certification_for_reuse(valid_stage, expected_tokens=(), include_inactive=True)
    with pytest.raises(CertificationStageReuseError, match="DUPLICATE_REQUEST_TOKEN"):
        _validated_certification_for_reuse(
            valid_stage, expected_tokens=("NFL:RECEIVING_YARDS", "NFL:RECEIVING_YARDS"), include_inactive=True
        )
    with pytest.raises(CertificationStageReuseError, match="ROUTE_TOKEN"):
        _canonical_route_token("nfl:receiving_yards")
    with pytest.raises(CertificationStageReuseError, match="SCOPE_MISMATCH"):
        _validated_certification_for_reuse(
            valid_stage, expected_tokens=("NFL:RECEIVING_YARDS", "NFL:PASSING_YARDS"), include_inactive=True
        )
    dup_inv = {
        **valid_stage,
        "result": {
            **valid_stage["result"],
            "route_policy_inventory": [
                {"sport": "NFL", "stat_type": "RECEIVING_YARDS"},
                {"sport": "NFL", "stat_type": "RECEIVING_YARDS"},
            ],
        },
    }
    with pytest.raises(CertificationStageReuseError, match="INVENTORY_DUPLICATE"):
        _validated_certification_for_reuse(dup_inv, expected_tokens=("NFL:RECEIVING_YARDS",), include_inactive=True)
    bad_entry = {
        **valid_stage,
        "result": {**valid_stage["result"], "route_policy_inventory": [{"sport": "", "stat_type": "RECEIVING_YARDS"}]},
    }
    with pytest.raises(CertificationStageReuseError, match="IDENTITY_INVALID"):
        _validated_certification_for_reuse(bad_entry, expected_tokens=("NFL:RECEIVING_YARDS",), include_inactive=True)
    bool_count = {
        **valid_stage,
        "result": {**valid_stage["result"], "certified_pass_n": True},
    }
    with pytest.raises(CertificationStageReuseError, match="CONTRACT_INVALID"):
        _validated_certification_for_reuse(bool_count, expected_tokens=("NFL:RECEIVING_YARDS",), include_inactive=True)
