from v17.sirt_statistical_review import evaluate_statistical_evidence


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
        "selection_side": f"home-{i}",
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
