from copy import deepcopy
from pathlib import Path

import pytest

from v17.sirt_provenance import (
    CERTIFICATION_RECOMMENDATION,
    EVIDENCE_UNAVAILABLE,
    EVALUATOR_RECEIPT_FIELDS,
    LOCK_ENFORCEMENT_POLICY_VERSION,
    NCAAB_FORWARD_JOINED_SOURCE,
    NOT_CHECKED,
    POLICY_VERSION,
    PROBABILITY_PUBLISHABLE,
    PROP_LEDGER_JOINED_SOURCE,
    RECEIPT_LOCK_UNPROVEN,
    RECEIPT_MISMATCH,
    RECEIPT_PROVENANCE_UNVERIFIED,
    RECEIPT_PROVENANCE_VERIFIED,
    RECEIPT_READBACK_QUERY_VERSION,
    TERMINAL_AUTHORITY,
    ReceiptReadbackPolicy,
    ncaab_forward_receipt_record,
    prediction_receipt_ref,
    prop_ledger_receipt_record,
    receipt_readback_snapshot_hash,
    verify_receipt_provenance,
    verify_receipt_provenance_from_reader,
)

NOW = "2026-12-27T13:05:00Z"
QUERY_TIME = "2026-12-27T13:00:00Z"
TEST_POLICY = ReceiptReadbackPolicy(
    allowed_sources=(
        "wow_test_authoritative_receipt",
        "wow_predictions",
        PROP_LEDGER_JOINED_SOURCE,
        NCAAB_FORWARD_JOINED_SOURCE,
    ),
    allowed_principals=("sirt_readonly_verifier",),
    allowed_lock_evidence_sources=("schema_attestation",),
    max_query_age_seconds=3600,
)


def valid_lock_enforcement():
    return {
        "source": "schema_attestation",
        "table": "canonical_receipt_fixture",
        "column": "locked_at",
        "policy_version": LOCK_ENFORCEMENT_POLICY_VERSION,
        "server_assigned_at_insert": True,
        "caller_value_rejected": True,
        "update_blocked": True,
        "delete_blocked": True,
    }


def run_verify(submitted, readback, *, now=NOW, policy=TEST_POLICY):
    return verify_receipt_provenance(submitted, readback, policy=policy, now=now)


def persisted_fields(i=1, **overrides):
    fields = {
        "prediction_id": f"pred-{i}",
        "official_event_id": f"NCAAB:event-{i}",
        "sport": "NCAAB",
        "league": "NCAA",
        "participant": f"home-{i}",
        "opponent": f"away-{i}",
        "market_family": "MONEYLINE",
        "market_identity": "NCAAB_MONEYLINE",
        "period": "FULL_GAME",
        "selection_side": "HOME",
        "line_or_threshold": "MONEYLINE",
        "settlement_identity": "REGULATION_PLUS_OVERTIME_WINNER",
        "model_family": "NCAAB_RESULT_FORM_LOGIT_V1",
        "model_version": "v1",
        "artifact_sha256": "a" * 64,
        "calibrator_sha256": "b" * 64,
        "dataset_sha256": "c" * 64,
        "source_manifest_sha256": "d" * 64,
        "prediction_timestamp": "2026-11-01T10:01:00Z",
        "model_timestamp": "2026-11-01T10:00:00Z",
        "feature_as_of": "2026-11-01T09:00:00Z",
        "locked_at": "2026-11-01T10:05:00Z",
        "event_start_time": "2026-11-01T12:00:00Z",
        "event_end_time": "2026-11-01T14:00:00Z",
        "settled_at": "2026-11-01T15:00:00Z",
        "outcome": 1,
        "calibrated_probability": 0.6,
        "calibrated_lower_bound": 0.5,
        "settlement_source_ref": f"official-settlement-{i}",
        "source_snapshot_id": f"source-snapshot-{i}",
    }
    fields.update(overrides)
    return fields


def submitted_from(fields):
    row = deepcopy(fields)
    row.pop("source_snapshot_id", None)
    row.setdefault("prediction_receipt_ref", "")
    for field in EVALUATOR_RECEIPT_FIELDS:
        row.setdefault(field, None)
    return row


def refresh_refs(submitted_rows, readback):
    persisted_by_id = {
        str(row["persisted_fields"].get("prediction_id")): row["persisted_fields"]
        for row in readback["rows"]
        if isinstance(row, dict) and isinstance(row.get("persisted_fields"), dict)
    }
    for row in submitted_rows:
        if not isinstance(row, dict):
            continue
        persisted = persisted_by_id.get(str(row.get("prediction_id")))
        if not persisted:
            continue
        try:
            row["prediction_receipt_ref"] = prediction_receipt_ref(
                prediction_id=str(persisted["prediction_id"]),
                source_snapshot_id=str(persisted["source_snapshot_id"]),
                query_snapshot_hash=str(readback["snapshot_hash"]),
            )
        except (KeyError, ValueError):
            pass


def make_readback_from_records(records, *, lock_enforcement=None):
    readback = {
        "query_version": RECEIPT_READBACK_QUERY_VERSION,
        "read_only": True,
        "can_execute": False,
        "authenticated_principal": "sirt_readonly_verifier",
        "server_query_time": QUERY_TIME,
        "row_count": len(records),
        "lock_enforcement": (
            valid_lock_enforcement() if lock_enforcement is None else lock_enforcement
        ),
        "rows": deepcopy(records),
    }
    readback["snapshot_hash"] = receipt_readback_snapshot_hash(readback)
    return readback


def make_readback(persisted_list, *, source="wow_test_authoritative_receipt"):
    return make_readback_from_records(
        [
            {
                "source": source,
                "row_key": {"prediction_id": fields.get("prediction_id")},
                "persisted_fields": fields,
            }
            for fields in persisted_list
        ]
    )


def make_case(*, count=1, **overrides):
    fields_list = [persisted_fields(i, **overrides) for i in range(1, count + 1)]
    readback = make_readback(fields_list)
    submitted_rows = [submitted_from(fields) for fields in fields_list]
    refresh_refs(submitted_rows, readback)
    return submitted_rows, readback


def reseal(submitted_rows, readback, *, refresh_receipt_refs=True):
    readback["row_count"] = len(readback["rows"])
    readback["snapshot_hash"] = receipt_readback_snapshot_hash(readback)
    if refresh_receipt_refs:
        refresh_refs(submitted_rows, readback)


def test_complete_readback_is_verified_with_evidence_and_generated_ref():
    submitted, readback = make_case()
    original_submitted = deepcopy(submitted)
    original_readback = deepcopy(readback)

    result = run_verify(submitted, readback)

    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_VERIFIED
    assert result["receipt_provenance_verified"] is True
    assert result["runtime_provenance_status"] == NOT_CHECKED
    assert result["runtime_provenance_verified"] is False
    assert result["provenance_policy_version"] == POLICY_VERSION
    assert result["blockers"] == []
    assert result["rows_checked"] == 1
    assert result["rows_verified"] == 1
    assert result["can_execute"] is False
    assert result["probability_publishable"] is False
    assert result["certification_recommendation"] == CERTIFICATION_RECOMMENDATION == "NOT_ISSUED"
    assert result["terminal_authority"] == TERMINAL_AUTHORITY == "V17_TERMINAL_REDUCER"
    assert result["read_only"] is True

    evidence = result["evidence"]
    assert evidence["query_version"] == RECEIPT_READBACK_QUERY_VERSION
    assert evidence["authenticated_principal"] == "sirt_readonly_verifier"
    assert evidence["server_query_time"] == QUERY_TIME
    assert evidence["row_count"] == 1
    assert evidence["snapshot_hash"] == readback["snapshot_hash"]
    assert evidence["rows"][0]["source"] == "wow_test_authoritative_receipt"
    assert evidence["rows"][0]["row_key"] == {"prediction_id": "pred-1"}
    assert evidence["rows"][0]["persisted_fields"]["prediction_id"] == "pred-1"
    assert len(readback["snapshot_hash"]) == 64
    expected_ref = prediction_receipt_ref(
        prediction_id="pred-1",
        source_snapshot_id="source-snapshot-1",
        query_snapshot_hash=readback["snapshot_hash"],
    )
    assert submitted[0]["prediction_receipt_ref"] == expected_ref
    assert submitted == original_submitted
    assert readback == original_readback


def test_persisted_self_declared_receipt_ref_is_not_trusted():
    submitted, readback = make_case()
    readback["rows"][0]["persisted_fields"]["prediction_receipt_ref"] = "not-trusted"
    reseal(submitted, readback, refresh_receipt_refs=False)
    # The submitted reference is now bound to the new snapshot hash.
    refresh_refs(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_VERIFIED

    submitted[0]["prediction_receipt_ref"] = "not-trusted"
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert "RECEIPT_FIELD_MISMATCH:prediction_receipt_ref" in result["blockers"]


def test_missing_readback_is_unverified_and_never_uses_submitted_rows():
    submitted, _readback = make_case()
    result = run_verify(submitted, None)
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_UNVERIFIED
    assert result["receipt_provenance_verified"] is False
    assert "RECEIPT_READBACK_MISSING" in result["blockers"]
    assert "evidence" not in result

    result = run_verify(submitted, {})
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_UNVERIFIED
    assert "RECEIPT_READBACK_QUERY_VERSION_INVALID" in result["blockers"]
    assert "RECEIPT_PRINCIPAL_MISSING" in result["blockers"]


@pytest.mark.parametrize(
    ("mutation", "blocker", "expected_status"),
    [
        (lambda rb: rb.update(read_only=False), "RECEIPT_READBACK_NOT_READ_ONLY", RECEIPT_PROVENANCE_UNVERIFIED),
        (lambda rb: rb.update(can_execute=True), "RECEIPT_READBACK_CAN_EXECUTE_NOT_FALSE", RECEIPT_PROVENANCE_UNVERIFIED),
        (lambda rb: rb.update(authenticated_principal=""), "RECEIPT_PRINCIPAL_MISSING", RECEIPT_PROVENANCE_UNVERIFIED),
        (lambda rb: rb.update(query_version="WRONG"), "RECEIPT_READBACK_QUERY_VERSION_INVALID", RECEIPT_PROVENANCE_UNVERIFIED),
        (lambda rb: rb.update(server_query_time="not-a-time"), "RECEIPT_QUERY_TIME_INVALID", RECEIPT_PROVENANCE_UNVERIFIED),
        (lambda rb: rb.update(server_query_time="2026-12-27T14:00:00Z"), "RECEIPT_QUERY_TIME_IN_FUTURE", RECEIPT_PROVENANCE_UNVERIFIED),
        (lambda rb: rb.update(snapshot_hash="0" * 64), "QUERY_SNAPSHOT_MISMATCH", RECEIPT_MISMATCH),
        (lambda rb: rb.update(snapshot_hash="A" * 64), "RECEIPT_SNAPSHOT_HASH_MISSING_OR_INVALID", RECEIPT_PROVENANCE_UNVERIFIED),
    ],
)
def test_readback_must_prove_authenticated_read_only_server_time_and_snapshot(
    mutation, blocker, expected_status
):
    submitted, readback = make_case()
    mutation(readback)
    # Keep an otherwise valid envelope hash where possible, so the tested
    # blocker is not hidden behind a snapshot mismatch.
    if blocker not in {"QUERY_SNAPSHOT_MISMATCH", "RECEIPT_SNAPSHOT_HASH_MISSING_OR_INVALID"}:
        # Recompute the hash after changing the envelope. For query-time/
        # version changes this also keeps the snapshot binding consistent.
        readback["snapshot_hash"] = receipt_readback_snapshot_hash(readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == expected_status
    assert result["receipt_provenance_verified"] is False
    assert blocker in result["blockers"]
    assert result["can_execute"] is False


def test_changed_submitted_field_is_receipt_mismatch():
    submitted, readback = make_case()
    submitted[0]["calibrated_probability"] = 0.61
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert "RECEIPT_FIELD_MISMATCH:calibrated_probability" in result["blockers"]
    assert result["rows_verified"] == 0


def test_changed_persisted_row_breaks_snapshot_hash_without_reseal():
    submitted, readback = make_case()
    readback["rows"][0]["persisted_fields"]["participant"] = "tampered"
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert "QUERY_SNAPSHOT_MISMATCH" in result["blockers"]


def test_recomputed_snapshot_does_not_hide_changed_persisted_field():
    submitted, readback = make_case()
    readback["rows"][0]["persisted_fields"]["participant"] = "tampered"
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert "RECEIPT_FIELD_MISMATCH:participant" in result["blockers"]
    assert "QUERY_SNAPSHOT_MISMATCH" not in result["blockers"]


def test_missing_extra_and_duplicate_persisted_rows_are_mismatch():
    submitted, readback = make_case(count=2)
    rows_by_id = {
        row["persisted_fields"]["prediction_id"]: row for row in readback["rows"]
    }

    missing = deepcopy(readback)
    missing["rows"] = [row for row in missing["rows"] if row["persisted_fields"]["prediction_id"] != "pred-2"]
    reseal(submitted, missing)
    result = run_verify(submitted, missing)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert "RECEIPT_ROW_MISSING:pred-2" in result["blockers"]

    extra = deepcopy(readback)
    extra_fields = persisted_fields(3)
    extra["rows"].append(
        {
            "source": "wow_test_authoritative_receipt",
            "row_key": {"prediction_id": "pred-3"},
            "persisted_fields": extra_fields,
        }
    )
    reseal(submitted, extra)
    result = run_verify(submitted, extra)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert "RECEIPT_ROW_EXTRA:pred-3" in result["blockers"]

    duplicate = deepcopy(readback)
    duplicate["rows"].append(deepcopy(rows_by_id["pred-1"]))
    reseal(submitted, duplicate)
    result = run_verify(submitted, duplicate)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert any(blocker.startswith("RECEIPT_ROW_DUPLICATE") for blocker in result["blockers"])


def test_missing_persisted_field_returns_evidence_unavailable_not_submitted_fallback():
    submitted, readback = make_case()
    del readback["rows"][0]["persisted_fields"]["league"]
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == EVIDENCE_UNAVAILABLE
    assert "EVIDENCE_UNAVAILABLE:league" in result["blockers"]
    assert result["receipt_provenance_verified"] is False
    assert result["rows_verified"] == 0
    assert result["can_execute"] is False

    # Even removing the submitted value must not turn a missing persisted
    # field into a verified or mismatched result.
    submitted[0]["league"] = None
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == EVIDENCE_UNAVAILABLE
    assert "EVIDENCE_UNAVAILABLE:league" in result["blockers"]


def test_missing_source_snapshot_id_blocks_generated_receipt_ref():
    submitted, readback = make_case()
    del readback["rows"][0]["persisted_fields"]["source_snapshot_id"]
    reseal(submitted, readback, refresh_receipt_refs=False)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == EVIDENCE_UNAVAILABLE
    assert "EVIDENCE_UNAVAILABLE:source_snapshot_id" in result["blockers"]
    assert "EVIDENCE_UNAVAILABLE:prediction_receipt_ref" in result["blockers"]


def test_wrong_caller_chosen_prediction_receipt_ref_is_mismatch():
    submitted, readback = make_case()
    submitted[0]["prediction_receipt_ref"] = "caller-chosen-ref"
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert "RECEIPT_FIELD_MISMATCH:prediction_receipt_ref" in result["blockers"]


def test_missing_or_false_lock_enforcement_is_lock_unproven():
    submitted, readback = make_case()
    del readback["lock_enforcement"]
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_LOCK_UNPROVEN
    assert "LOCK_ENFORCEMENT_UNPROVEN" in result["blockers"]

    submitted, readback = make_case()
    readback["lock_enforcement"]["caller_value_rejected"] = False
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_LOCK_UNPROVEN
    assert "LOCK_ENFORCEMENT_UNPROVEN" in result["blockers"]

    submitted, readback = make_case()
    readback["lock_enforcement"]["policy_version"] = "OLD_POLICY"
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_LOCK_UNPROVEN
    assert "LOCK_ENFORCEMENT_POLICY_MISMATCH" in result["blockers"]


@pytest.mark.parametrize(
    ("locked_at", "blocker"),
    [
        ("2026-11-01T12:00:00Z", "LOCK_AT_OR_AFTER_EVENT_START:pred-1"),
        ("2026-11-01T12:00:01Z", "LOCK_AT_OR_AFTER_EVENT_START:pred-1"),
        ("2026-11-01T11:59:59Z", None),
    ],
)
def test_lock_must_be_strictly_before_event_start(locked_at, blocker):
    submitted, readback = make_case(locked_at=locked_at)
    result = run_verify(submitted, readback)
    if blocker is None:
        assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_VERIFIED
    else:
        assert result["receipt_provenance_status"] == RECEIPT_LOCK_UNPROVEN
        assert blocker in result["blockers"]


def test_prediction_or_model_after_lock_is_lock_unproven():
    submitted, readback = make_case(prediction_timestamp="2026-11-01T10:06:00Z")
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_LOCK_UNPROVEN
    assert "PREDICTION_AFTER_IMMUTABLE_LOCK:pred-1" in result["blockers"]

    submitted, readback = make_case(
        feature_as_of="2026-11-01T09:00:00Z",
        model_timestamp="2026-11-01T10:04:00Z",
        prediction_timestamp="2026-11-01T10:04:00Z",
        locked_at="2026-11-01T10:03:00Z",
    )
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_LOCK_UNPROVEN
    assert "MODEL_INVOCATION_AFTER_IMMUTABLE_LOCK:pred-1" in result["blockers"]


@pytest.mark.parametrize(
    ("overrides", "blocker"),
    [
        ({"feature_as_of": "2026-11-01T10:00:01Z"}, "FEATURE_AFTER_MODEL_INVOCATION:pred-1"),
        ({"model_timestamp": "2026-11-01T10:01:01Z"}, "MODEL_INVOCATION_AFTER_PREDICTION:pred-1"),
        ({"settled_at": "2026-11-01T13:59:59Z"}, "SETTLEMENT_PRECEDES_EVENT_END:pred-1"),
        ({"event_end_time": "2026-11-01T11:59:59Z"}, "EVENT_END_PRECEDES_START:pred-1"),
    ],
)
def test_other_chronology_failures_are_receipt_mismatch(overrides, blocker):
    submitted, readback = make_case(**overrides)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert blocker in result["blockers"]


def test_invalid_or_naive_timestamp_is_blocked():
    submitted, readback = make_case(locked_at="2026-11-01T10:05:00")
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_LOCK_UNPROVEN
    assert "RECEIPT_LOCK_CHRONOLOGY_UNPROVEN:pred-1" in result["blockers"]

    submitted, readback = make_case(settled_at="2026-11-01T15:00:00")
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert any("invalid_timestamp:settled_at" in blocker for blocker in result["blockers"])


def test_row_count_and_snapshot_hash_mismatch_are_rejected():
    submitted, readback = make_case()
    readback["row_count"] = 2
    readback["snapshot_hash"] = receipt_readback_snapshot_hash(readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert "RECEIPT_ROW_COUNT_MISMATCH" in result["blockers"]

    submitted, readback = make_case()
    readback["snapshot_hash"] = "0" * 64
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert "QUERY_SNAPSHOT_MISMATCH" in result["blockers"]


def test_rows_must_include_source_and_exact_row_key():
    submitted, readback = make_case()
    del readback["rows"][0]["source"]
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert any(blocker.startswith("RECEIPT_SOURCE_MISSING") for blocker in result["blockers"])

    submitted, readback = make_case()
    readback["rows"][0]["row_key"] = {}
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert any(blocker.startswith("RECEIPT_ROW_KEY_MISSING") for blocker in result["blockers"])

    submitted, readback = make_case()
    readback["rows"][0]["row_key"] = {"prediction_id": "pred-different"}
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_MISMATCH
    assert "RECEIPT_ROW_KEY_MISMATCH:pred-1" in result["blockers"]


def test_source_access_failure_is_typed_and_does_not_fall_back():
    submitted, readback = make_case()

    def broken_reader():
        raise RuntimeError("credential-value-must-not-leak")

    result = verify_receipt_provenance_from_reader(
        submitted, broken_reader, policy=TEST_POLICY, now=NOW
    )
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_UNVERIFIED
    assert result["receipt_provenance_verified"] is False
    assert result["blockers"] == ["RECEIPT_READBACK_SOURCE_UNAVAILABLE:RuntimeError"]
    assert "credential-value-must-not-leak" not in str(result)
    assert result["can_execute"] is False

    result = verify_receipt_provenance_from_reader(
        submitted, lambda: readback, policy=TEST_POLICY, now=NOW
    )
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_VERIFIED

    result = verify_receipt_provenance_from_reader(
        submitted, None, policy=TEST_POLICY, now=NOW
    )
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_UNVERIFIED
    assert "RECEIPT_READBACK_READER_INVALID" in result["blockers"]


def test_timestamp_comparison_accepts_equivalent_utc_offsets():
    submitted, readback = make_case()
    readback["rows"][0]["persisted_fields"]["model_timestamp"] = "2026-11-01T10:00:00+00:00"
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_VERIFIED


def test_numeric_values_compare_by_value_not_string_format():
    submitted, readback = make_case()
    readback["rows"][0]["persisted_fields"]["calibrated_probability"] = "0.600000"
    readback["rows"][0]["persisted_fields"]["calibrated_lower_bound"] = "0.5000"
    readback["rows"][0]["persisted_fields"]["outcome"] = True
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_VERIFIED


def test_no_production_module_imports_sirt_provenance_verifier():
    root = Path(__file__).resolve().parents[1]
    offenders = []
    for path in root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if "import sirt_provenance" in text or "from v17.sirt_provenance" in text:
            offenders.append(str(path.relative_to(root)))
    assert offenders == []


def test_unapproved_readback_source_principal_query_and_policy_are_rejected():
    submitted, readback = make_case()
    readback["rows"][0]["source"] = "attacker_supplied_record"
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_UNVERIFIED
    assert "RECEIPT_SOURCE_NOT_APPROVED:0" in result["blockers"]

    submitted, readback = make_case()
    readback["authenticated_principal"] = "anyone"
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_UNVERIFIED
    assert "RECEIPT_PRINCIPAL_NOT_APPROVED" in result["blockers"]

    submitted, readback = make_case()
    readback["server_query_time"] = "1999-01-01T00:00:00Z"
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_UNVERIFIED
    assert "RECEIPT_QUERY_TIME_STALE" in result["blockers"]

    submitted, readback = make_case()
    result = run_verify(submitted, readback, policy=None)
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_UNVERIFIED
    assert "RECEIPT_READBACK_POLICY_INVALID" in result["blockers"]

    submitted, readback = make_case()
    bad_policy = ReceiptReadbackPolicy(
        allowed_sources=(),
        allowed_principals=("sirt_readonly_verifier",),
        allowed_lock_evidence_sources=("schema_attestation",),
    )
    result = run_verify(submitted, readback, policy=bad_policy)
    assert result["receipt_provenance_status"] == RECEIPT_PROVENANCE_UNVERIFIED
    assert "RECEIPT_READBACK_POLICY_INVALID" in result["blockers"]


def test_lock_evidence_source_table_and_column_must_be_approved():
    submitted, readback = make_case()
    readback["lock_enforcement"]["source"] = "unapproved_lock_claim"
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_LOCK_UNPROVEN
    assert "LOCK_EVIDENCE_SOURCE_NOT_APPROVED" in result["blockers"]

    submitted, readback = make_case()
    readback["lock_enforcement"]["table"] = ""
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_LOCK_UNPROVEN
    assert "LOCK_ENFORCEMENT_TABLE_MISSING" in result["blockers"]

    submitted, readback = make_case()
    readback["lock_enforcement"]["column"] = "created_at"
    reseal(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == RECEIPT_LOCK_UNPROVEN
    assert "LOCK_ENFORCEMENT_COLUMN_MISMATCH" in result["blockers"]


def test_prop_ledger_mapping_reports_missing_fields_and_never_infers():
    prediction_row = {
        "prediction_id": "pred-prop-1",
        "event_id": "MLB:event-1",
        "sport": "MLB",
        "player": "Player One",
        "opponent": "Opponent Two",
        "market_family": "PROP_DISCRETE",
        "direction": "MORE",
        "line": 1.5,
        "model_family": "MLB_HITS_MODEL",
        "model_artifact_version": "v1",
        "model_artifact_checksum": "a" * 64,
        "training_dataset_hash": "b" * 64,
        "created_at": "2026-11-01T10:01:00Z",
        "model_timestamp": "2026-11-01T10:00:00Z",
        "locked_at": "2026-11-01T10:05:00Z",
        "event_start_time": "2026-11-01T12:00:00Z",
        "calibrated_probability": 0.6,
        "calibrated_probability_lower_bound": 0.5,
        "source_snapshot_id": "snap-prop-1",
    }
    outcome_row = {
        "outcome_id": "outcome-1",
        "official_result": "WIN",
        "actual_stat": 2,
        "hit": True,
        "push": False,
        "void": False,
        "settlement_source": "official",
        "settlement_timestamp": "2026-11-01T15:00:00Z",
    }
    record = prop_ledger_receipt_record(prediction_row, outcome_row)
    assert record["source"] == PROP_LEDGER_JOINED_SOURCE
    assert record["persisted_fields"]["prediction_id"] == "pred-prop-1"
    assert record["persisted_fields"]["outcome"] == 1
    assert record["persisted_fields"]["settled_at"] == "2026-11-01T15:00:00Z"

    current_schema_lock = {
        **valid_lock_enforcement(),
        "table": "wow_predictions",
        "server_assigned_at_insert": False,
        "caller_value_rejected": False,
    }
    readback = make_readback_from_records([record], lock_enforcement=current_schema_lock)
    submitted = [submitted_from(record["persisted_fields"])]
    submitted[0]["league"] = "MLB"  # a caller value must not fill a missing column
    refresh_refs(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == EVIDENCE_UNAVAILABLE
    for missing in (
        "league",
        "market_identity",
        "period",
        "settlement_identity",
        "feature_as_of",
        "source_manifest_sha256",
        "calibrator_sha256",
        "event_end_time",
    ):
        assert f"EVIDENCE_UNAVAILABLE:{missing}" in result["blockers"]
    assert "LOCK_ENFORCEMENT_UNPROVEN" in result["blockers"]
    assert result["receipt_provenance_verified"] is False


def test_ncaab_forward_mapping_reports_missing_fields_and_never_infers():
    registration_row = {
        "registration_id": "reg-1",
        "sport": "NCAAB",
        "league": "NCAA",
        "market_family": "OUTRIGHT_WINNER",
        "model_family": "NCAAB_RESULT_FORM_LOGIT_V1",
        "training_dataset_hash": "c" * 64,
    }
    capture_row = {
        "capture_id": "cap-1",
        "registration_id": "reg-1",
        "created_at": "2026-11-01T10:05:00Z",
        "sport": "NCAAB",
        "league": "NCAA",
        "official_event_id": "NCAAB:event-1",
        "event_start_time_utc": "2026-11-01T12:00:00Z",
        "home_participant": "Home Team",
        "away_participant": "Away Team",
        "model_artifact_version": "v1",
        "artifact_checksum": "d" * 64,
        "probabilities": {"HOME": 0.6, "AWAY": 0.4},
        "features": {"x": 1},
        "feature_payload_sha256": "e" * 64,
        "source_history_digest": "f" * 64,
        "selected_outcome": "HOME",
        "calibrated_lower_bound": 0.5,
    }
    settlement_row = {
        "settlement_id": "set-1",
        "outcome": "HOME",
        "created_at": "2026-11-01T15:00:00Z",
        "settlement_source": "official",
    }
    record = ncaab_forward_receipt_record(registration_row, capture_row, settlement_row)
    assert record["source"] == NCAAB_FORWARD_JOINED_SOURCE
    fields = record["persisted_fields"]
    assert fields["prediction_id"] == "cap-1"
    assert fields["participant"] == "Home Team"
    assert fields["calibrated_probability"] == 0.6
    assert fields["outcome"] == 1

    readback = make_readback_from_records([record])
    submitted = [submitted_from(fields)]
    refresh_refs(submitted, readback)
    result = run_verify(submitted, readback)
    assert result["receipt_provenance_status"] == EVIDENCE_UNAVAILABLE
    for missing in (
        "market_identity",
        "period",
        "line_or_threshold",
        "settlement_identity",
        "calibrator_sha256",
        "source_manifest_sha256",
        "feature_as_of",
        "model_timestamp",
        "locked_at",
        "event_end_time",
        "settled_at",
        "source_snapshot_id",
        "prediction_receipt_ref",
    ):
        assert f"EVIDENCE_UNAVAILABLE:{missing}" in result["blockers"]
    assert result["receipt_provenance_verified"] is False
