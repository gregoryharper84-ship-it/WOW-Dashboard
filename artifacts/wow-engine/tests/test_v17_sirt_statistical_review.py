import pytest

from v17.sirt_statistical_review import _wilson_lower, evaluate_statistical_evidence


def make_row(i, **overrides):
    row = {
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
        "event_start_time": "2026-11-01T12:00:00Z",
        "event_end_time": "2026-11-01T14:00:00Z",
        "settled_at": "2026-11-01T15:00:00Z",
        "outcome": i % 2,
        "calibrated_probability": 0.6,
        "calibrated_lower_bound": 0.5,
        "prediction_receipt_ref": f"prediction-receipt-{i}",
        "settlement_source_ref": f"official-settlement-{i}",
    }
    row.update(overrides)
    return row


def evaluate(rows):
    return evaluate_statistical_evidence(
        rows,
        reviewer_identity="SIRT_STATS_REVIEWER",
        implementation_owner="NCAAB_ENGINEERING",
        source_review_ref="source-review-receipt",
        outcome_review_ref="outcome-review-receipt",
        exact_cohort_ref="exact-cohort-manifest",
    )


def test_recomputes_metrics_without_certifying_or_publishing():
    result = evaluate([make_row(i) for i in range(20)])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED"
    assert result["metrics"]["n"] == 20
    assert 0 <= result["metrics"]["brier_score"] <= 1
    assert result["metrics"]["log_loss"] > 0
    assert result["metrics"]["wilson_95_one_sided_lower_hit_rate"] <= 1
    assert result["certification_recommendation"] == "NOT_ISSUED"
    assert result["reviewer_identity_check"] == "CLAIMED_DISTINCTNESS_ONLY_NOT_AUTHENTICATED"
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False
    assert result["terminal_authority"] == "V17_TERMINAL_REDUCER"


def test_duplicate_prediction_and_event_are_blocked():
    row = make_row(1)
    result = evaluate([row, dict(row)])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert any(x.startswith("DUPLICATE_PREDICTION_ID") for x in result["blockers"])
    assert any(x.startswith("DUPLICATE_EVENT_ID") for x in result["blockers"])


def test_mixed_artifact_or_calibrator_cohort_is_blocked():
    result = evaluate([make_row(1), make_row(2, artifact_sha256="d" * 64)])
    assert "MIXED_MODEL_COHORT:NCAAB:event-2" in result["blockers"]


def test_future_feature_or_model_timestamp_is_blocked():
    result = evaluate([make_row(1, feature_as_of="2026-11-01T12:00:00Z")])
    assert "PREGAME_TEMPORAL_LEAKAGE:NCAAB:event-1" in result["blockers"]


def test_missing_implementation_owner_does_not_prove_independence():
    result = evaluate_statistical_evidence(
        [make_row(1)],
        reviewer_identity="SIRT_STATS_REVIEWER",
        implementation_owner="",
        source_review_ref="source-review-receipt",
        outcome_review_ref="outcome-review-receipt",
        exact_cohort_ref="exact-cohort-manifest",
    )
    assert "SIRT_REVIEWER_INDEPENDENCE_UNPROVEN" in result["blockers"]


def test_prediction_timestamp_after_event_is_blocked():
    result = evaluate([make_row(1, prediction_timestamp="2026-11-01T12:00:00Z")])
    assert "PREGAME_TEMPORAL_LEAKAGE:NCAAB:event-1" in result["blockers"]


def test_naive_timestamp_is_blocked():
    result = evaluate([make_row(1, model_timestamp="2026-11-01T10:00:00")])
    assert "INVALID_OR_NAIVE_TIMESTAMP:NCAAB:event-1" in result["blockers"]


def test_lower_bound_cannot_exceed_point_probability():
    result = evaluate([make_row(1, calibrated_lower_bound=0.61)])
    assert "INVALID_CALIBRATED_LOWER_BOUND:NCAAB:event-1" in result["blockers"]


def test_probability_out_of_range_is_blocked():
    result = evaluate([make_row(1, calibrated_probability=1.1)])
    assert "INVALID_CALIBRATED_PROBABILITY:NCAAB:event-1" in result["blockers"]


def test_missing_independence_or_evidence_refs_is_blocked():
    row = make_row(1)
    result = evaluate_statistical_evidence(
        [row],
        reviewer_identity="NCAAB_ENGINEERING",
        implementation_owner="NCAAB_ENGINEERING",
        source_review_ref="",
        outcome_review_ref="",
        exact_cohort_ref="",
    )
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "SIRT_REVIEWER_INDEPENDENCE_UNPROVEN" in result["blockers"]
    assert "SIRT_SOURCE_REVIEW_EVIDENCE_MISSING" in result["blockers"]
    assert "SIRT_OUTCOME_REVIEW_EVIDENCE_MISSING" in result["blockers"]
    assert "SIRT_EXACT_COHORT_EVIDENCE_MISSING" in result["blockers"]


def test_zero_probability_miss_is_not_clipped_to_finite_log_loss():
    rows = [make_row(1, outcome=1, calibrated_probability=0.0, calibrated_lower_bound=0.0)]
    result = evaluate(rows)
    assert result["metrics"]["log_loss"] == "INF"


def test_settlement_before_event_end_is_blocked():
    result = evaluate([make_row(1, settled_at="2026-11-01T13:59:59Z")])
    assert "SETTLEMENT_PRECEDES_EVENT_END:NCAAB:event-1" in result["blockers"]


def test_no_rows_is_blocked():
    result = evaluate([])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "SIRT_STATISTICAL_ROWS_MISSING" in result["blockers"]


def test_perfect_boundary_probabilities_have_finite_zero_log_loss():
    rows = [
        make_row(1, outcome=0, calibrated_probability=0.0, calibrated_lower_bound=0.0),
        make_row(2, outcome=1, calibrated_probability=1.0, calibrated_lower_bound=1.0),
    ]
    result = evaluate(rows)
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED"
    assert result["metrics"]["log_loss"] == 0.0


def test_different_settlement_contracts_cannot_share_a_cohort():
    result = evaluate([
        make_row(1),
        make_row(2, settlement_identity="REGULATION_ONLY"),
    ])
    assert "MIXED_MODEL_COHORT:NCAAB:event-2" in result["blockers"]


def test_event_source_manifest_hashes_are_row_scoped_not_cohort_identity():
    result = evaluate([
        make_row(1, source_manifest_sha256="e" * 64),
        make_row(2, source_manifest_sha256="f" * 64),
    ])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED"


from v17.sirt_statistical_review import check_certification_registry_consistency


def two_sided_rows():
    home = make_row(1, selection_side="HOME")
    away = make_row(
        2, official_event_id="NCAAB:event-1", selection_side="AWAY",
        prediction_timestamp="2026-11-01T10:01:05Z",
    )
    return home, away


def registry_record(**overrides):
    record = {
        "certification_id": "cert-1",
        "sport": "NCAAB",
        "league_scope": "NCAA",
        "model_family": "NCAAB_RESULT_FORM_LOGIT_V1",
        "model_version": "v1",
        "artifact_sha256": "a" * 64,
        "calibration_sha256": "b" * 64,
        "dataset_sha256": "c" * 64,
        "certification_status": "CERTIFIED",
        "independent_verification_status": "PASS",
        "can_execute": False,
    }
    record.update(overrides)
    return record


def evaluate_with_registry(rows, registry):
    return evaluate_statistical_evidence(
        rows,
        reviewer_identity="SIRT_STATS_REVIEWER",
        implementation_owner="NCAAB_ENGINEERING",
        source_review_ref="source-review-receipt",
        outcome_review_ref="outcome-review-receipt",
        exact_cohort_ref="exact-cohort-manifest",
        certification_registry=registry,
    )


def test_legitimate_two_sided_rows_are_not_duplicates_and_not_independent():
    home, away = two_sided_rows()
    result = evaluate([home, away])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]
    assert result["metrics"]["n"] == 2
    assert result["metrics"]["directional_two_sided_groups"] == 1
    assert result["metrics"]["independent_observation_count"] == 1
    assert not any("DUPLICATE" in b for b in result["blockers"])


def test_duplicated_directional_row_is_blocked_while_opposite_side_is_not():
    home, _away = two_sided_rows()
    duplicate_side = make_row(
        2, official_event_id="NCAAB:event-1", selection_side="HOME",
        prediction_timestamp="2026-11-01T10:01:05Z",
    )
    result = evaluate([home, duplicate_side])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "DUPLICATE_DIRECTIONAL_ROW:NCAAB:event-1:HOME" in result["blockers"]
    assert "DUPLICATE_EVENT_ID:NCAAB:event-1" in result["blockers"]
    assert not any(b.startswith("DUPLICATE_PREDICTION_ID") for b in result["blockers"])


def test_two_sided_pair_with_a_duplicated_leg_is_blocked():
    home, away = two_sided_rows()
    third = make_row(
        3, official_event_id="NCAAB:event-1", selection_side="AWAY",
        prediction_timestamp="2026-11-01T10:01:09Z",
    )
    result = evaluate([home, away, third])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "DUPLICATE_DIRECTIONAL_ROW:NCAAB:event-1:AWAY" in result["blockers"]


def test_same_side_different_line_is_a_distinct_contract_not_a_duplicate():
    low = make_row(1, selection_side="MORE", line_or_threshold="2.5")
    high = make_row(
        2, official_event_id="NCAAB:event-1", selection_side="MORE",
        line_or_threshold="3.5", prediction_timestamp="2026-11-01T10:01:05Z",
    )
    result = evaluate([low, high])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]
    assert result["metrics"]["independent_observation_count"] == 2
    assert result["metrics"]["directional_two_sided_groups"] == 0


def test_same_direction_different_period_is_mixed_cohort_not_duplicate():
    first = make_row(1, selection_side="HOME", period="FIRST_HALF")
    second = make_row(
        2, official_event_id="NCAAB:event-1", selection_side="HOME",
        period="FULL_GAME", prediction_timestamp="2026-11-01T10:01:05Z",
    )
    result = evaluate([first, second])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "MIXED_MODEL_COHORT:NCAAB:event-1" in result["blockers"]
    assert not any("DUPLICATE" in b for b in result["blockers"])


def test_consistent_registry_computes_review_without_certifying():
    result = evaluate_with_registry([make_row(1), make_row(2)], [registry_record()])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]
    check = result["certification_registry_check"]
    assert check["status"] == "REGISTRY_CONSISTENT"
    assert check["consistent"] is True
    assert check["matched_certification_id"] == "cert-1"
    assert check["certification_recommendation"] == "NOT_ISSUED"
    assert check["probability_publishable"] is False
    assert check["can_execute"] is False
    assert result["certification_recommendation"] == "NOT_ISSUED"


def test_registry_check_accepts_mapping_wrapper_and_case_insensitive_identity():
    wrapped = {"certifications": [registry_record(
        certification_id="cert-9", sport="ncaab", league_scope="ncaa",
        artifact_sha256="A" * 64, calibration_sha256="B" * 64,
        dataset_sha256="C" * 64,
    )]}
    result = evaluate_with_registry([make_row(1)], wrapped)
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]
    assert result["certification_registry_check"]["matched_certification_id"] == "cert-9"


def test_no_registry_reports_not_checked():
    result = evaluate([make_row(1)])
    assert result["certification_registry_check"] == "NOT_CHECKED"


def test_empty_registry_is_blocked():
    result = evaluate_with_registry([make_row(1)], [])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "CERTIFICATION_REGISTRY_EMPTY" in result["blockers"]
    assert result["metrics"] is None


def test_registry_not_certified_or_unverified_is_blocked():
    pending = evaluate_with_registry(
        [make_row(1)], [registry_record(certification_status="PENDING")])
    assert "CERTIFICATION_REGISTRY_NOT_CERTIFIED:cert-1" in pending["blockers"]
    assert "CERTIFICATION_REGISTRY_NO_MATCHING_CERTIFICATION" in pending["blockers"]
    unverified = evaluate_with_registry(
        [make_row(1)], [registry_record(independent_verification_status="UNVERIFIED")])
    assert ("CERTIFICATION_REGISTRY_INDEPENDENT_VERIFICATION_NOT_PASS:cert-1"
            in unverified["blockers"])


def test_registry_artifact_calibrator_and_dataset_mismatches_are_blocked():
    artifact = evaluate_with_registry(
        [make_row(1)], [registry_record(artifact_sha256="e" * 64)])
    assert "CERTIFICATION_REGISTRY_ARTIFACT_MISMATCH:cert-1" in artifact["blockers"]
    calibrator = evaluate_with_registry(
        [make_row(1)], [registry_record(calibration_sha256="f" * 64)])
    assert "CERTIFICATION_REGISTRY_CALIBRATOR_MISMATCH:cert-1" in calibrator["blockers"]
    dataset = evaluate_with_registry(
        [make_row(1)], [registry_record(dataset_sha256="9" * 64)])
    assert "CERTIFICATION_REGISTRY_DATASET_MISMATCH:cert-1" in dataset["blockers"]


def test_registry_record_with_can_execute_true_is_blocked():
    result = evaluate_with_registry(
        [make_row(1)], [registry_record(can_execute=True)])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "CERTIFICATION_REGISTRY_CAN_EXECUTE_FORBIDDEN:cert-1" in result["blockers"]


def test_registry_multiple_matching_certifications_are_ambiguous():
    result = evaluate_with_registry(
        [make_row(1)],
        [registry_record(), registry_record(certification_id="cert-2")],
    )
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "CERTIFICATION_REGISTRY_MULTIPLE_MATCHING_CERTIFICATIONS" in result["blockers"]


def test_registry_other_model_records_are_ignored_not_treated_as_mismatches():
    other = registry_record(
        certification_id="cert-other", sport="NBA", model_version="v9")
    result = evaluate_with_registry([make_row(1)], [other, registry_record()])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]
    assert result["certification_registry_check"]["matched_certification_id"] == "cert-1"
    only_other = evaluate_with_registry([make_row(1)], [other])
    assert only_other["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "CERTIFICATION_REGISTRY_NO_MATCHING_CERTIFICATION" in only_other["blockers"]
    assert not any("MISMATCH" in b for b in only_other["blockers"])


def test_malformed_registry_inputs_fail_closed():
    not_a_registry = evaluate_with_registry([make_row(1)], "cert-1")
    assert "CERTIFICATION_REGISTRY_INVALID" in not_a_registry["blockers"]
    non_mapping = evaluate_with_registry([make_row(1)], [None])
    assert "CERTIFICATION_REGISTRY_RECORD_INVALID:0" in non_mapping["blockers"]
    missing_field = registry_record()
    del missing_field["artifact_sha256"]
    incomplete = evaluate_with_registry([make_row(1)], [missing_field])
    assert "CERTIFICATION_REGISTRY_RECORD_INVALID:cert-1" in incomplete["blockers"]


def test_registry_check_is_read_only_and_never_certifies():
    check = check_certification_registry_consistency(
        [registry_record()],
        {
            "sport": "NCAAB", "league": "NCAA",
            "model_family": "NCAAB_RESULT_FORM_LOGIT_V1", "model_version": "v1",
            "artifact_sha256": "a" * 64, "calibrator_sha256": "b" * 64,
            "dataset_sha256": "c" * 64,
        },
    )
    assert check["consistent"] is True
    assert check["certification_recommendation"] == "NOT_ISSUED"
    assert check["probability_publishable"] is False
    assert check["can_execute"] is False
    assert check["terminal_authority"] == "V17_TERMINAL_REDUCER"
    invalid = check_certification_registry_consistency([registry_record()], {})
    assert invalid["consistent"] is False
    assert "CERTIFICATION_REGISTRY_COHORT_IDENTITY_INVALID" in invalid["blockers"]


def test_two_sided_rows_wilson_uses_one_independent_observation_not_two_rows():
    home, away = two_sided_rows()
    metrics = evaluate([home, away])["metrics"]
    assert metrics["n"] == 2
    assert metrics["independent_observation_count"] == 1
    assert metrics["wilson_independent_n"] == 1
    assert metrics["wilson_independent_successes"] == pytest.approx(0.5)
    # The group mean outcome is 0.5 with n=1, not one success out of two rows.
    assert metrics["wilson_95_one_sided_lower_hit_rate"] == pytest.approx(
        _wilson_lower(0.5, 1))
    assert metrics["wilson_95_one_sided_lower_hit_rate"] != pytest.approx(
        _wilson_lower(1, 2))


def test_independent_events_use_one_wilson_observation_each():
    metrics = evaluate([make_row(1), make_row(2)])["metrics"]
    assert metrics["independent_observation_count"] == 2
    assert metrics["wilson_independent_n"] == 2
    assert metrics["wilson_95_one_sided_lower_hit_rate"] == pytest.approx(
        _wilson_lower(1, 2))


def test_invalid_second_direction_is_not_accepted_as_opposing_side():
    home, _away = two_sided_rows()
    unknown = make_row(
        2, official_event_id="NCAAB:event-1", selection_side="SIDEWAYS",
        prediction_timestamp="2026-11-01T10:01:05Z",
    )
    result = evaluate([home, unknown])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "INVALID_SELECTION_SIDE:NCAAB:event-1:SIDEWAYS" in result["blockers"]
    assert result["metrics"] is None

    not_opposite = make_row(
        2, official_event_id="NCAAB:event-1", selection_side="OVER",
        prediction_timestamp="2026-11-01T10:01:05Z",
    )
    mismatch = evaluate([home, not_opposite])
    assert mismatch["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "INVALID_OPPOSING_DIRECTION:NCAAB:event-1:OVER" in mismatch["blockers"]
    assert mismatch["metrics"] is None


def test_lowercase_opposite_side_is_still_a_valid_pair():
    home, away = two_sided_rows()
    away["selection_side"] = "away"
    result = evaluate([home, away])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]
    assert result["metrics"]["directional_two_sided_groups"] == 1
    assert result["metrics"]["independent_observation_count"] == 1


def test_feature_recorded_after_model_invocation_is_blocked():
    result = evaluate([make_row(1, feature_as_of="2026-11-01T10:00:01Z")])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "FEATURE_AFTER_MODEL_INVOCATION:NCAAB:event-1" in result["blockers"]


def test_feature_as_of_equal_to_model_timestamp_is_allowed():
    result = evaluate([make_row(1, feature_as_of="2026-11-01T10:00:00Z")])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]


def test_whitespace_only_event_identifier_is_blocked():
    result = evaluate([make_row(1, official_event_id="   ")])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "ROW_0_MISSING_FIELDS:official_event_id" in result["blockers"]
    assert result["metrics"] is None


def test_whitespace_only_other_identifiers_are_blocked():
    result = evaluate([make_row(1, prediction_id=" \t ", selection_side="  ")])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "ROW_0_MISSING_FIELDS:prediction_id,selection_side" in result["blockers"]
    assert result["metrics"] is None
