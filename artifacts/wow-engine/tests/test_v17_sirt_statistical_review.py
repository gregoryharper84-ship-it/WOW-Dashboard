from math import log

import pytest

from v17.sirt_statistical_review import (
    _wilson_interval, _wilson_lower, check_runtime_identity_attestation,
    evaluate_statistical_evidence,
)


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
        "locked_at": "2026-11-01T10:05:00Z",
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
    metrics = result["metrics"]
    # Two lines on one event are two contracts but one event cluster. Do not
    # count them as independent observations or report independence inference.
    assert metrics["n"] == 2
    assert metrics["distinct_event_count"] == 1
    assert metrics["contract_group_count"] == 2
    assert metrics["independent_observation_count"] == 1
    assert metrics["directional_two_sided_groups"] == 0
    assert metrics["inference_withheld"] is True
    assert metrics["inference_independence_status"] == (
        "WITHHELD_REPEATED_EVENT_DEPENDENCE")
    assert metrics["wilson_interval_status"] == (
        "WITHHELD_REPEATED_EVENT_DEPENDENCE")
    assert metrics["wilson_independent_n"] == 1
    assert metrics["wilson_independent_successes"] is None
    assert metrics["wilson_95_one_sided_lower_hit_rate"] is None
    assert metrics["wilson_95_two_sided_lower_hit_rate"] is None
    assert metrics["wilson_95_two_sided_upper_hit_rate"] is None
    assert metrics["lower_bound_wilson_gap"] is None
    assert metrics["calibration_fit_status"] == "NOT_ESTIMABLE"
    assert metrics["calibration_fit_reason"] == "REPEATED_EVENT_DEPENDENCE"
    assert metrics["calibration_intercept"] is None
    assert metrics["calibration_slope"] is None
    for entry in metrics["lower_bound_reliability_bins"]:
        assert entry["observed_rate_wilson_95_interval"] is None
        assert entry["observed_rate_wilson_95_status"] == (
            "WITHHELD_REPEATED_EVENT_DEPENDENCE")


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


def test_two_sided_rows_withhold_wilson_for_dependent_fractional_group():
    home, away = two_sided_rows()
    metrics = evaluate([home, away])["metrics"]
    assert metrics["n"] == 2
    assert metrics["independent_observation_count"] == 1
    assert metrics["wilson_independent_n"] == 1
    assert metrics["wilson_independent_successes"] is None
    assert metrics["wilson_interval_status"] == "WITHHELD_DEPENDENT_GROUP"
    # A dependent two-sided pair has a fractional group mean, so no binomial
    # Wilson interval is reported.
    assert metrics["wilson_95_one_sided_lower_hit_rate"] is None
    assert metrics["wilson_95_two_sided_lower_hit_rate"] is None
    assert metrics["wilson_95_two_sided_upper_hit_rate"] is None
    assert metrics["lower_bound_wilson_gap"] is None


def test_independent_events_use_one_wilson_observation_each():
    metrics = evaluate([make_row(1), make_row(2)])["metrics"]
    assert metrics["distinct_event_count"] == 2
    assert metrics["contract_group_count"] == 2
    assert metrics["independent_observation_count"] == 2
    assert metrics["inference_withheld"] is False
    assert metrics["inference_independence_status"] == "INDEPENDENT_EVENT_CLUSTERS"
    assert metrics["wilson_independent_n"] == 2
    assert metrics["wilson_independent_successes"] == pytest.approx(1.0)
    assert metrics["wilson_interval_status"] == "COMPUTED_INDEPENDENT_OBSERVATIONS"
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


def test_contradictory_two_sided_outcomes_are_blocked():
    home, away = two_sided_rows()
    home["outcome"] = 1
    away["outcome"] = 1
    both_win = evaluate([home, away])
    assert both_win["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "CONTRADICTORY_TWO_SIDED_OUTCOME:NCAAB:event-1:AWAY" in both_win["blockers"]
    assert both_win["metrics"] is None

    home["outcome"] = 0
    away["outcome"] = 0
    both_lose = evaluate([home, away])
    assert both_lose["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "CONTRADICTORY_TWO_SIDED_OUTCOME:NCAAB:event-1:AWAY" in both_lose["blockers"]
    assert both_lose["metrics"] is None


def test_feature_recorded_after_model_invocation_is_blocked():
    result = evaluate([make_row(1, feature_as_of="2026-11-01T10:00:01Z")])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "FEATURE_AFTER_MODEL_INVOCATION:NCAAB:event-1" in result["blockers"]


def test_feature_as_of_equal_to_model_timestamp_is_allowed():
    result = evaluate([make_row(1, feature_as_of="2026-11-01T10:00:00Z")])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]


def test_model_invocation_after_prediction_creation_is_blocked():
    result = evaluate([make_row(1, model_timestamp="2026-11-01T10:01:01Z")])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "MODEL_INVOCATION_AFTER_PREDICTION:NCAAB:event-1" in result["blockers"]
    assert result["metrics"] is None


def test_model_invocation_equal_to_prediction_timestamp_is_allowed():
    result = evaluate([make_row(1, model_timestamp="2026-11-01T10:01:00Z")])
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


def test_repeated_event_contract_dependence_withholds_inference_across_cohort():
    rows = [
        make_row(1, selection_side="MORE", line_or_threshold="2.5"),
        make_row(
            2, official_event_id="NCAAB:event-1", selection_side="MORE",
            line_or_threshold="3.5", prediction_timestamp="2026-11-01T10:01:05Z",
        ),
        make_row(3),
    ]
    result = evaluate(rows)
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]
    metrics = result["metrics"]
    assert metrics["distinct_event_count"] == 2
    assert metrics["contract_group_count"] == 3
    assert metrics["independent_observation_count"] == 2
    assert metrics["inference_withheld"] is True
    assert metrics["inference_independence_status"] == (
        "WITHHELD_REPEATED_EVENT_DEPENDENCE")
    assert metrics["wilson_interval_status"] == (
        "WITHHELD_REPEATED_EVENT_DEPENDENCE")
    assert metrics["wilson_95_one_sided_lower_hit_rate"] is None
    assert metrics["wilson_95_two_sided_lower_hit_rate"] is None
    assert metrics["wilson_95_two_sided_upper_hit_rate"] is None
    assert metrics["calibration_fit_status"] == "NOT_ESTIMABLE"
    assert metrics["calibration_fit_reason"] == "REPEATED_EVENT_DEPENDENCE"
    assert metrics["calibration_intercept"] is None
    assert metrics["calibration_slope"] is None
    for entry in metrics["lower_bound_reliability_bins"]:
        assert entry["observed_rate_wilson_95_interval"] is None
        assert entry["observed_rate_wilson_95_status"] == (
            "WITHHELD_REPEATED_EVENT_DEPENDENCE")


def test_model_invocation_after_immutable_lock_is_blocked():
    result = evaluate([make_row(
        1,
        locked_at="2026-11-01T09:59:59Z",
        model_timestamp="2026-11-01T10:00:00Z",
        prediction_timestamp="2026-11-01T10:01:00Z",
    )])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert ("MODEL_INVOCATION_AFTER_IMMUTABLE_LOCK:NCAAB:event-1"
            in result["blockers"])
    assert "PREDICTION_AFTER_IMMUTABLE_LOCK:NCAAB:event-1" in result["blockers"]
    assert result["rows_valid_for_metrics"] == 0
    assert result["metrics"] is None


def test_prediction_after_immutable_lock_is_blocked():
    result = evaluate([make_row(
        1,
        locked_at="2026-11-01T09:59:59Z",
        model_timestamp="2026-11-01T09:00:00Z",
        prediction_timestamp="2026-11-01T10:01:00Z",
    )])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "PREDICTION_AFTER_IMMUTABLE_LOCK:NCAAB:event-1" in result["blockers"]
    assert ("MODEL_INVOCATION_AFTER_IMMUTABLE_LOCK:NCAAB:event-1"
            not in result["blockers"])
    assert result["metrics"] is None


def test_missing_immutable_lock_evidence_is_blocked():
    missing = make_row(1)
    del missing["locked_at"]
    missing_result = evaluate([missing])
    assert missing_result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "ROW_0_MISSING_FIELDS:locked_at" in missing_result["blockers"]
    assert missing_result["metrics"] is None

    blank = evaluate([make_row(1, locked_at="   ")])
    assert blank["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "ROW_0_MISSING_FIELDS:locked_at" in blank["blockers"]


def test_immutable_lock_must_be_pregame_and_timezone_aware():
    late_lock = evaluate([make_row(1, locked_at="2026-11-01T12:00:00Z")])
    assert late_lock["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "PREGAME_TEMPORAL_LEAKAGE:NCAAB:event-1" in late_lock["blockers"]
    naive_lock = evaluate([make_row(1, locked_at="2026-11-01T10:05:00")])
    assert naive_lock["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "INVALID_OR_NAIVE_TIMESTAMP:NCAAB:event-1" in naive_lock["blockers"]


def test_model_invocation_equal_to_immutable_lock_is_allowed():
    result = evaluate([make_row(
        1,
        model_timestamp="2026-11-01T10:01:00Z",
        prediction_timestamp="2026-11-01T10:01:00Z",
        locked_at="2026-11-01T10:01:00Z",
    )])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]


def test_post_lock_model_invocation_copy_is_blocked_in_cohort():
    valid = make_row(1)
    invalid_copy = make_row(
        2,
        official_event_id="NCAAB:event-2",
        locked_at="2026-11-01T09:59:59Z",
        model_timestamp="2026-11-01T10:00:00Z",
        prediction_timestamp="2026-11-01T10:01:00Z",
    )
    result = evaluate([valid, invalid_copy])
    assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert ("MODEL_INVOCATION_AFTER_IMMUTABLE_LOCK:NCAAB:event-2"
            in result["blockers"])
    assert ("PREDICTION_AFTER_IMMUTABLE_LOCK:NCAAB:event-2"
            in result["blockers"])
    assert result["rows_valid_for_metrics"] == 1
    assert result["metrics"] is None


def test_repeated_event_contracts_preserve_contract_level_lower_bound_violations():
    high_line = make_row(
        1, official_event_id="NCAAB:event-1", selection_side="MORE",
        line_or_threshold="2.5", calibrated_probability=0.95,
        calibrated_lower_bound=0.9, outcome=0,
    )
    low_line = make_row(
        2, official_event_id="NCAAB:event-1", selection_side="MORE",
        line_or_threshold="3.5", calibrated_probability=0.95,
        calibrated_lower_bound=0.1, outcome=1,
        prediction_timestamp="2026-11-01T10:01:05Z",
    )
    result = evaluate([high_line, low_line])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]
    metrics = result["metrics"]
    assert metrics["distinct_event_count"] == 1
    assert metrics["contract_group_count"] == 2
    assert metrics["descriptive_aggregation_unit"] == "EVENT_CONTRACT_GROUP"
    assert metrics["inferential_aggregation_unit"] == "EVENT_CLUSTER"
    assert metrics["inference_withheld"] is True
    assert metrics["wilson_95_one_sided_lower_hit_rate"] is None
    assert metrics["calibration_fit_status"] == "NOT_ESTIMABLE"
    assert metrics["calibration_fit_reason"] == "REPEATED_EVENT_DEPENDENCE"
    assert metrics["lower_bound_reliability_informative_bin_count"] == 2
    assert metrics["lower_bound_reliability_violation_bins"] == [9]
    assert metrics["lower_bound_reliability_violation_count"] == 1
    bin_9 = next(
        b for b in metrics["lower_bound_reliability_bins"] if b["bin"] == 9)
    assert bin_9["n"] == 1
    assert bin_9["mean_lower_bound"] == pytest.approx(0.9)
    assert bin_9["observed_rate"] == pytest.approx(0.0)
    assert bin_9["covered"] is False
    assert bin_9["observed_below_lower_bound"] is True
    assert bin_9["observed_rate_wilson_95_interval"] is None
    assert bin_9["observed_rate_wilson_95_status"] == (
        "WITHHELD_REPEATED_EVENT_DEPENDENCE")
    bin_1 = next(
        b for b in metrics["lower_bound_reliability_bins"] if b["bin"] == 1)
    assert bin_1["n"] == 1
    assert bin_1["covered"] is True
    assert metrics["lower_bound_reliability_passing_bin_count"] == 1
    assert metrics["lower_bound_reliability_bin_pass_fraction"] == pytest.approx(0.5)
    assert metrics["lower_bound_reliability_observation_pass_fraction"] == (
        pytest.approx(0.5))


def test_same_event_different_participants_same_line_are_distinct_contracts():
    first = make_row(
        1, official_event_id="NCAAB:event-1", selection_side="MORE",
        line_or_threshold="2.5", participant="player-a", opponent="team-x",
        outcome=1,
    )
    second = make_row(
        2, official_event_id="NCAAB:event-1", selection_side="MORE",
        line_or_threshold="2.5", participant="player-b", opponent="team-x",
        prediction_timestamp="2026-11-01T10:01:05Z", outcome=0,
    )
    result = evaluate([first, second])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]
    metrics = result["metrics"]
    assert metrics["distinct_event_count"] == 1
    assert metrics["contract_group_count"] == 2
    assert metrics["independent_observation_count"] == 1
    assert metrics["inference_withheld"] is True
    assert metrics["inference_independence_status"] == (
        "WITHHELD_REPEATED_EVENT_DEPENDENCE")
    assert metrics["wilson_95_one_sided_lower_hit_rate"] is None
    assert metrics["calibration_fit_status"] == "NOT_ESTIMABLE"
    assert metrics["calibration_fit_reason"] == "REPEATED_EVENT_DEPENDENCE"


def runtime_attestation(**overrides):
    attestation = {
        "attestation_id": "runtime-att-1",
        "reviewer_identity": "SIRT_STATS_REVIEWER",
        "implementation_owner": "NCAAB_ENGINEERING",
        "runtime_id": "sirt-stats-reviewer-runtime-1",
        "runtime_environment": "ISOLATED_REVIEW_RUNTIME",
        "runtime_code_sha256": "e" * 64,
        "attestation_status": "VERIFIED",
        "attested_by": "SIRT_INDEPENDENT_ATTESTER",
        "attestation_receipt_ref": "runtime-attestation-receipt-1",
        "artifact_sha256": "a" * 64,
        "calibrator_sha256": "b" * 64,
        "issued_at": "2020-01-01T00:00:00Z",
        "expires_at": "2099-01-01T00:00:00Z",
        "can_execute": False,
    }
    attestation.update(overrides)
    return attestation


def evaluate_attested(rows, attestation, expected_runtime_code_sha256="e" * 64):
    return evaluate_statistical_evidence(
        rows,
        reviewer_identity="SIRT_STATS_REVIEWER",
        implementation_owner="NCAAB_ENGINEERING",
        source_review_ref="source-review-receipt",
        outcome_review_ref="outcome-review-receipt",
        exact_cohort_ref="exact-cohort-manifest",
        runtime_identity_attestation=attestation,
        expected_runtime_code_sha256=expected_runtime_code_sha256,
    )


def test_calibration_intercept_and_slope_are_reported_when_estimable():
    rows = [
        make_row(index, calibrated_probability=0.25, calibrated_lower_bound=0.1,
                 outcome=outcome)
        for index, outcome in enumerate((0, 0, 1), start=1)
    ] + [
        make_row(index, calibrated_probability=0.75, calibrated_lower_bound=0.5,
                 outcome=outcome)
        for index, outcome in enumerate((0, 1, 1), start=4)
    ]
    metrics = evaluate(rows)["metrics"]
    assert metrics["calibration_fit_status"] == "ESTIMATED"
    assert metrics["calibration_fit_reason"] is None
    assert metrics["calibration_fit_n"] == 6
    assert metrics["calibration_intercept"] == pytest.approx(0.0, abs=1e-9)
    assert metrics["calibration_slope"] == pytest.approx(log(2) / log(3), abs=1e-9)
    assert metrics["calibration_bin_count"] == len(metrics["calibration_bins"])


def test_calibration_fit_reports_not_estimable_cases():
    constant_probability = evaluate([make_row(i) for i in range(1, 5)])["metrics"]
    assert constant_probability["calibration_fit_status"] == "NOT_ESTIMABLE"
    assert constant_probability["calibration_fit_reason"] == "CONSTANT_PROBABILITY"
    assert constant_probability["calibration_intercept"] is None
    assert constant_probability["calibration_slope"] is None

    boundary = evaluate([
        make_row(1, calibrated_probability=0.0, calibrated_lower_bound=0.0, outcome=0),
        make_row(2, calibrated_probability=0.5, calibrated_lower_bound=0.4, outcome=1),
    ])["metrics"]
    assert boundary["calibration_fit_reason"] == "BOUNDARY_PROBABILITY"

    single = evaluate([make_row(1)])["metrics"]
    assert single["calibration_fit_reason"] == "INSUFFICIENT_OBSERVATIONS"

    constant_outcome = evaluate([
        make_row(1, calibrated_probability=0.3, calibrated_lower_bound=0.2, outcome=1),
        make_row(2, calibrated_probability=0.7, calibrated_lower_bound=0.5, outcome=1),
    ])["metrics"]
    assert constant_outcome["calibration_fit_reason"] == "CONSTANT_OUTCOME"


def test_calibration_fit_uses_independent_event_groups():
    home = make_row(
        1, selection_side="HOME", calibrated_probability=0.7,
        calibrated_lower_bound=0.6, outcome=1,
    )
    away = make_row(
        2, official_event_id="NCAAB:event-1", selection_side="AWAY",
        calibrated_probability=0.5, calibrated_lower_bound=0.4, outcome=0,
        prediction_timestamp="2026-11-01T10:01:05Z",
    )
    result = evaluate([home, away])
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]
    metrics = result["metrics"]
    assert metrics["independent_observation_count"] == 1
    assert metrics["calibration_fit_n"] == 1
    assert metrics["calibration_fit_status"] == "NOT_ESTIMABLE"
    assert metrics["calibration_fit_reason"] == "DEPENDENT_GROUP_FRACTIONAL_OUTCOMES"
    assert metrics["calibration_intercept"] is None
    assert metrics["calibration_slope"] is None


def test_lower_bound_report_separates_relative_attainment_from_bin_coverage():
    rows = [
        make_row(index, calibrated_probability=0.7, calibrated_lower_bound=0.6,
                 outcome=outcome)
        for index, outcome in enumerate((1, 0, 0, 0), start=1)
    ]
    metrics = evaluate(rows)["metrics"]
    assert metrics["independent_hit_rate"] == pytest.approx(0.25)
    assert metrics["independent_mean_calibrated_lower_bound"] == pytest.approx(0.6)
    assert metrics["lower_bound_relative_attainment"] == pytest.approx(0.25 / 0.6)
    assert metrics["row_level_lower_bound_relative_attainment"] == pytest.approx(0.25 / 0.6)
    assert metrics["independent_lower_bound_empirical_gap"] == pytest.approx(-0.35)
    assert metrics["lower_bound_relative_attainment_interpretation"] == (
        "OBSERVED_HIT_RATE_DIVIDED_BY_MEAN_LOWER_BOUND_NOT_EMPIRICAL_COVERAGE")
    for removed in (
        "lower_bound_empirical_coverage",
        "row_level_lower_bound_empirical_coverage",
        "lower_bound_coverage_shortfall",
        "lower_bound_coverage_confidence_interval",
        "lower_bound_coverage_interpretation",
        "lower_bound_reliability_bin_coverage",
        "lower_bound_reliability_observation_coverage",
        "lower_bound_reliability_covered_bin_count",
        "lower_bound_reliability_coverage_method",
    ):
        assert removed not in metrics
    expected_lower, expected_upper = _wilson_interval(1, 4, z=1.959963984540054)
    assert metrics["wilson_interval_status"] == "COMPUTED_INDEPENDENT_OBSERVATIONS"
    assert metrics["wilson_95_two_sided_lower_hit_rate"] == pytest.approx(expected_lower)
    assert metrics["wilson_95_two_sided_upper_hit_rate"] == pytest.approx(expected_upper)
    assert metrics["lower_bound_formal_coverage_status"] == (
        "NOT_ESTIMABLE_FROM_SINGLE_COHORT_WITHOUT_KNOWN_TRUE_PROBABILITIES")
    assert metrics["lower_bound_reliability_bin_pass_fraction"] == pytest.approx(0.0)
    assert metrics["lower_bound_reliability_observation_pass_fraction"] == pytest.approx(0.0)
    assert metrics["lower_bound_reliability_passing_bin_count"] == 0
    assert metrics["lower_bound_reliability_informative_bin_count"] == 1
    assert metrics["lower_bound_reliability_populated_bin_count"] == 1
    assert metrics["lower_bound_reliability_informative_observation_count"] == 4
    assert metrics["lower_bound_reliability_method"] == (
        "EQUAL_WIDTH_LOWER_BOUND_BIN_RELIABILITY_EXCLUDING_ZERO_BOUNDS_"
        "ON_INDEPENDENT_GROUPS_NOT_FORMAL_COVERAGE")
    assert metrics["lower_bound_reliability_violation_bins"] == [6]
    assert metrics["lower_bound_reliability_violation_count"] == 1
    bin_6 = next(b for b in metrics["lower_bound_reliability_bins"] if b["bin"] == 6)
    assert bin_6["n"] == 4
    assert bin_6["mean_lower_bound"] == pytest.approx(0.6)
    assert bin_6["observed_rate"] == pytest.approx(0.25)
    assert bin_6["relative_attainment"] == pytest.approx(0.25 / 0.6)
    assert metrics["lower_bound_noninformative_zero_bound_count"] == 0
    assert bin_6["covered"] is False
    assert bin_6["observed_below_lower_bound"] is True
    bin_interval = bin_6["observed_rate_wilson_95_interval"]
    assert bin_6["observed_rate_wilson_95_status"] == "COMPUTED_INDEPENDENT_OBSERVATIONS"
    assert bin_interval["lower"] == pytest.approx(expected_lower)
    assert bin_interval["upper"] == pytest.approx(expected_upper)


def test_lower_bound_bin_reliability_pass_fraction_counts_bins_and_observations():
    rows = [
        make_row(1, calibrated_probability=0.4, calibrated_lower_bound=0.2, outcome=1),
        make_row(2, calibrated_probability=0.4, calibrated_lower_bound=0.2, outcome=1),
        make_row(3, calibrated_probability=0.9, calibrated_lower_bound=0.8, outcome=0),
        make_row(4, calibrated_probability=0.9, calibrated_lower_bound=0.8, outcome=0),
    ]
    metrics = evaluate(rows)["metrics"]
    assert metrics["independent_hit_rate"] == pytest.approx(0.5)
    assert metrics["independent_mean_calibrated_lower_bound"] == pytest.approx(0.5)
    assert metrics["lower_bound_relative_attainment"] == pytest.approx(1.0)
    assert metrics["lower_bound_reliability_violation_bins"] == [8]
    assert metrics["lower_bound_reliability_passing_bin_count"] == 1
    assert metrics["lower_bound_reliability_informative_bin_count"] == 2
    assert metrics["lower_bound_reliability_populated_bin_count"] == 2
    assert metrics["lower_bound_reliability_bin_pass_fraction"] == pytest.approx(0.5)
    assert metrics["lower_bound_reliability_observation_pass_fraction"] == pytest.approx(0.5)
    bin_2 = next(b for b in metrics["lower_bound_reliability_bins"] if b["bin"] == 2)
    bin_8 = next(b for b in metrics["lower_bound_reliability_bins"] if b["bin"] == 8)
    assert bin_2["covered"] is True
    assert bin_2["relative_attainment"] == pytest.approx(5.0)
    assert bin_8["covered"] is False
    assert bin_8["relative_attainment"] == pytest.approx(0.0)


def test_zero_lower_bound_observations_are_excluded_from_reliability():
    rows = [
        make_row(1, calibrated_probability=0.5, calibrated_lower_bound=0.0, outcome=0),
        make_row(2, calibrated_probability=0.4, calibrated_lower_bound=0.2, outcome=1),
    ]
    metrics = evaluate(rows)["metrics"]
    assert metrics["lower_bound_reliability_populated_bin_count"] == 1
    assert metrics["lower_bound_reliability_informative_bin_count"] == 1
    assert metrics["lower_bound_reliability_informative_observation_count"] == 1
    assert metrics["lower_bound_reliability_passing_bin_count"] == 1
    assert metrics["lower_bound_reliability_bin_pass_fraction"] == pytest.approx(1.0)
    assert metrics["lower_bound_reliability_observation_pass_fraction"] == pytest.approx(1.0)
    assert metrics["lower_bound_noninformative_zero_bound_count"] == 1
    assert metrics["lower_bound_reliability_violation_bins"] == []
    assert [b["bin"] for b in metrics["lower_bound_reliability_bins"]] == [2]

    only_zero = evaluate([
        make_row(1, calibrated_probability=0.5, calibrated_lower_bound=0.0, outcome=0),
    ])["metrics"]
    assert only_zero["lower_bound_reliability_populated_bin_count"] == 0
    assert only_zero["lower_bound_reliability_informative_observation_count"] == 0
    assert only_zero["lower_bound_reliability_bin_pass_fraction"] is None
    assert only_zero["lower_bound_reliability_observation_pass_fraction"] is None
    assert only_zero["lower_bound_noninformative_zero_bound_count"] == 1
    assert only_zero["lower_bound_formal_coverage_status"] == (
        "NOT_ESTIMABLE_FROM_SINGLE_COHORT_WITHOUT_KNOWN_TRUE_PROBABILITIES")


def test_lower_bound_report_uses_independent_groups_and_withholds_wilson():
    home, away = two_sided_rows()
    metrics = evaluate([home, away])["metrics"]
    assert metrics["independent_observation_count"] == 1
    assert metrics["independent_hit_rate"] == pytest.approx(0.5)
    assert metrics["lower_bound_relative_attainment"] == pytest.approx(1.0)
    assert metrics["wilson_interval_status"] == "WITHHELD_DEPENDENT_GROUP"
    assert metrics["wilson_95_two_sided_lower_hit_rate"] is None
    assert sum(b["n"] for b in metrics["lower_bound_reliability_bins"]) == 1
    assert metrics["lower_bound_reliability_bin_pass_fraction"] == pytest.approx(1.0)
    assert metrics["lower_bound_reliability_observation_pass_fraction"] == pytest.approx(1.0)
    bin_5 = next(b for b in metrics["lower_bound_reliability_bins"] if b["bin"] == 5)
    assert bin_5["observed_rate_wilson_95_interval"] is None
    assert bin_5["observed_rate_wilson_95_status"] == "WITHHELD_DEPENDENT_GROUP"


def test_valid_runtime_identity_attestation_binds_reviewer_and_cohort():
    result = evaluate_attested([make_row(1)], runtime_attestation())
    assert result["status"] == "REVIEW_EVIDENCE_COMPUTED", result["blockers"]
    check = result["runtime_identity_attestation_check"]
    assert check["status"] == "RUNTIME_IDENTITY_ATTESTATION_VALID"
    assert check["attested"] is True
    assert check["attestation_id"] == "runtime-att-1"
    assert check["runtime_id"] == "sirt-stats-reviewer-runtime-1"
    assert check["expected_runtime_code_sha256"] == "e" * 64
    assert check["expected_code_hash_anchor"] == (
        "CALLER_SUPPLIED_NOT_AUTHENTICATED_BY_EVALUATOR")
    assert check["runtime_code_matches_expected"] is True
    assert check["interpretation"] == (
        "SUPPLIED_ATTESTATION_BINDINGS_MATCHED_CALLER_EXPECTED_RUNTIME_CODE_"
        "NOT_CRYPTOGRAPHICALLY_VERIFIED")
    assert check["certification_recommendation"] == "NOT_ISSUED"
    assert check["probability_publishable"] is False
    assert check["can_execute"] is False
    assert check["terminal_authority"] == "V17_TERMINAL_REDUCER"
    assert result["reviewer_identity_check"] == (
        "RUNTIME_IDENTITY_ATTESTATION_BINDINGS_AND_CALLER_EXPECTED_CODE_"
        "MATCHED_NOT_CRYPTOGRAPHICALLY_VERIFIED")
    assert result["can_execute"] is False
    assert result["probability_publishable"] is False
    assert result["certification_recommendation"] == "NOT_ISSUED"


def test_absent_runtime_identity_attestation_stays_unauthenticated():
    result = evaluate([make_row(1)])
    assert result["runtime_identity_attestation_check"] == "NOT_PROVIDED"
    assert result["reviewer_identity_check"] == "CLAIMED_DISTINCTNESS_ONLY_NOT_AUTHENTICATED"


def test_runtime_identity_attestation_rejects_identity_and_scope_defects():
    cases = [
        ({"reviewer_identity": "NCAAB_ENGINEERING"},
         "RUNTIME_IDENTITY_ATTESTATION_REVIEWER_MISMATCH:runtime-att-1"),
        ({"implementation_owner": "OTHER_OWNER"},
         "RUNTIME_IDENTITY_ATTESTATION_IMPLEMENTATION_OWNER_MISMATCH:runtime-att-1"),
        ({"attested_by": "SIRT_STATS_REVIEWER"},
         "RUNTIME_IDENTITY_ATTESTATION_ATTESTER_NOT_INDEPENDENT:runtime-att-1"),
        ({"attestation_status": "PENDING"},
         "RUNTIME_IDENTITY_ATTESTATION_NOT_VERIFIED:runtime-att-1"),
        ({"can_execute": True},
         "RUNTIME_IDENTITY_ATTESTATION_CAN_EXECUTE_FORBIDDEN:runtime-att-1"),
        ({"runtime_code_sha256": "not-a-sha"},
         "RUNTIME_IDENTITY_ATTESTATION_RUNTIME_CODE_SHA_INVALID:runtime-att-1"),
        ({"runtime_code_sha256": "f" * 64},
         "RUNTIME_IDENTITY_ATTESTATION_RUNTIME_CODE_MISMATCH:runtime-att-1"),
        ({"artifact_sha256": "f" * 64},
         "RUNTIME_IDENTITY_ATTESTATION_ARTIFACT_MISMATCH:runtime-att-1"),
        ({"calibrator_sha256": "f" * 64},
         "RUNTIME_IDENTITY_ATTESTATION_CALIBRATOR_MISMATCH:runtime-att-1"),
    ]
    for overrides, blocker in cases:
        result = evaluate_attested([make_row(1)], runtime_attestation(**overrides))
        assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
        assert blocker in result["blockers"]
        assert result["metrics"] is None
        assert result["reviewer_identity_check"] == "RUNTIME_IDENTITY_ATTESTATION_REJECTED"
        assert result["can_execute"] is False


def test_runtime_identity_attestation_requires_expected_code_hash():
    missing = evaluate_attested(
        [make_row(1)], runtime_attestation(), expected_runtime_code_sha256=None)
    assert missing["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "RUNTIME_IDENTITY_ATTESTATION_EXPECTED_CODE_HASH_MISSING" in missing["blockers"]
    assert missing["reviewer_identity_check"] == "RUNTIME_IDENTITY_ATTESTATION_REJECTED"
    assert missing["can_execute"] is False

    malformed = evaluate_attested(
        [make_row(1)], runtime_attestation(), expected_runtime_code_sha256="not-a-sha")
    assert malformed["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "RUNTIME_IDENTITY_ATTESTATION_EXPECTED_CODE_HASH_MISSING" in malformed["blockers"]

    different_well_formed = evaluate_attested(
        [make_row(1)], runtime_attestation(), expected_runtime_code_sha256="0" * 64)
    assert different_well_formed["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert ("RUNTIME_IDENTITY_ATTESTATION_RUNTIME_CODE_MISMATCH:runtime-att-1"
            in different_well_formed["blockers"])
    assert different_well_formed["metrics"] is None


def test_runtime_code_match_flag_is_independent_of_other_attestation_blockers():
    expired = evaluate_attested(
        [make_row(1)],
        runtime_attestation(issued_at="2019-01-01T00:00:00Z", expires_at="2020-01-01T00:00:00Z"),
    )
    assert expired["status"] == "BLOCKED_EVIDENCE_INVALID"
    check = expired["runtime_identity_attestation_check"]
    assert check["attested"] is False
    assert check["blockers"]
    assert check["runtime_code_matches_expected"] is True
    assert check["expected_code_hash_anchor"] == (
        "CALLER_SUPPLIED_NOT_AUTHENTICATED_BY_EVALUATOR")


def test_runtime_identity_attestation_rejects_bad_timing():
    cases = [
        ({"issued_at": "2019-01-01T00:00:00Z", "expires_at": "2020-01-01T00:00:00Z"},
         "RUNTIME_IDENTITY_ATTESTATION_EXPIRED:runtime-att-1"),
        ({"issued_at": "2098-01-01T00:00:00Z", "expires_at": "2099-01-01T00:00:00Z"},
         "RUNTIME_IDENTITY_ATTESTATION_NOT_YET_VALID:runtime-att-1"),
        ({"issued_at": "2099-01-02T00:00:00Z", "expires_at": "2099-01-01T00:00:00Z"},
         "RUNTIME_IDENTITY_ATTESTATION_INVALID_VALIDITY_WINDOW:runtime-att-1"),
        ({"issued_at": "not-a-date"},
         "RUNTIME_IDENTITY_ATTESTATION_INVALID_TIMESTAMP:runtime-att-1"),
    ]
    for overrides, blocker in cases:
        result = evaluate_attested([make_row(1)], runtime_attestation(**overrides))
        assert result["status"] == "BLOCKED_EVIDENCE_INVALID"
        assert blocker in result["blockers"]


def test_malformed_runtime_identity_attestation_fails_closed():
    not_a_mapping = evaluate_attested([make_row(1)], "attested")
    assert not_a_mapping["status"] == "BLOCKED_EVIDENCE_INVALID"
    assert "RUNTIME_IDENTITY_ATTESTATION_INVALID" in not_a_mapping["blockers"]

    incomplete = runtime_attestation()
    del incomplete["runtime_code_sha256"]
    missing_field = evaluate_attested([make_row(1)], incomplete)
    assert "RUNTIME_IDENTITY_ATTESTATION_INVALID:runtime-att-1" in missing_field["blockers"]

    direct = check_runtime_identity_attestation(
        None,
        reviewer_identity="SIRT_STATS_REVIEWER",
        implementation_owner="NCAAB_ENGINEERING",
        cohort_identity={},
    )
    assert direct["attested"] is False
    assert "RUNTIME_IDENTITY_ATTESTATION_INVALID" in direct["blockers"]
    assert direct["can_execute"] is False
    assert direct["certification_recommendation"] == "NOT_ISSUED"
    for field in (
        "runtime_id", "runtime_environment", "runtime_code_sha256",
        "expected_runtime_code_sha256", "runtime_code_matches_expected",
        "attested_by", "attestation_receipt_ref", "attestation_status",
    ):
        assert field in direct
    assert direct["runtime_code_matches_expected"] is False
    assert direct["expected_code_hash_anchor"] == (
        "CALLER_SUPPLIED_NOT_AUTHENTICATED_BY_EVALUATOR")
