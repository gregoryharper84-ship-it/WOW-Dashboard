from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from v17.full_model_card_promotion import (
    HELD_STATUS,
    PROMOTED_STATUS,
    attach_full_model_card_promotion,
    evaluate_full_model_card_promotion,
)
from v17 import daily_snapshot_runtime


NOW = datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc)
EVENT_START = (NOW + timedelta(hours=2)).isoformat()
MODEL_TIME = (NOW - timedelta(minutes=30)).isoformat()
MARKET_TIME = (NOW - timedelta(minutes=15)).isoformat()


def _row_and_result():
    prediction_id = "11111111-1111-4111-8111-111111111111"
    receipt_id = "a" * 64
    result = {
        "code": "GOVERNED_PROBABILITY_PUBLISHED",
        "terminal_label": "FINAL_APPROVED",
        "probability_publishable": True,
        "rank_eligible": True,
        "can_execute": False,
        "global_terminal_authority": "V17_TERMINAL_REDUCER",
        "llp_probability_audit_result": "PASS_PROBABILITY_AUDIT",
        "event_mutex_status": "PASS",
        "official_publication_guard": {
            "status": "PASS",
            "official_publication_allowed": True,
        },
        "llp_governance": {
            "probability_publishable": True,
            "rank_eligible": True,
            "global_terminal_reducer": "V17_TERMINAL_REDUCER",
            "can_execute": False,
            "probability_audit_result": "PASS_PROBABILITY_AUDIT",
            "event_mutex_status": "PASS",
            "postmodel_gates_status": "PASS",
            "final_gates_status": "PASS",
            "terminal_label": "FINAL_APPROVED",
        },
        "nfl_stage_receipt": {
            "status": "PASS",
            "prediction_id": prediction_id,
            "score_snapshot_id": "nfl-score-snapshot-1",
            "official_event_id": "2026_16_BUF_KC",
        },
        "model_provider_identity": "WOW_NFL_EVENT_FITTED_MODEL_V1",
        "model_label": "WOW_NFL_EVENT_FITTED_MODEL_V1",
        "model_version": "nfl-outright-win-v1",
        "calibration_version": "nfl-platt-v1",
        "calibration_method": "PLATT",
        "calibration_health_status": "PASS",
        "event_prediction_id": prediction_id,
        "prediction_id": prediction_id,
        "score_snapshot_id": "nfl-score-snapshot-1",
        "official_event_id": "2026_16_BUF_KC",
        "canonical_event_id": "2026_16_BUF_KC",
        "selected_participant": "BUF",
        "calibrated_selection_probability": 0.68,
        "calibrated_selection_lower_bound": 0.62,
        "calibrated_selection_upper_bound": 0.74,
        "calibrated_home_probability": 0.68,
        "calibrated_away_probability": 0.32,
        "calibrated_home_lower_bound": 0.62,
        "calibrated_home_upper_bound": 0.74,
        "calibrated_away_lower_bound": 0.26,
        "calibrated_away_upper_bound": 0.38,
        "calibrated_probability": 0.68,
        "calibrated_lower_bound": 0.62,
        # Independent output remains visible as diagnostic only and must never
        # substitute for the calibrated package.
        "independent_home_probability": 0.64,
        "independent_away_probability": 0.36,
        "raw_home_probability": 0.64,
        "raw_away_probability": 0.36,
        "immutable_model_timestamp": MODEL_TIME,
        "model_timestamp": MODEL_TIME,
        "feature_consumption_receipt_id": receipt_id,
        "feature_consumption_receipt": {
            "feature_consumption_receipt_id": receipt_id,
            "prediction_id": prediction_id,
            "event_id": "2026_16_BUF_KC",
            "sport": "NFL",
            "controlling_specialist": "wow.nfl-game-win-probability-expert",
            "model_artifact_version": "nfl-outright-win-v1",
            "feature_schema_version": "NFL_EVENT_PREGAME_PRIOR_V1",
            "consumption_verification_status": "VERIFIED",
            "role_contract_complete": True,
            "provenance_complete": True,
            "critical_consumption_complete": True,
            "numerical_consumption_proven": True,
            "receipt_complete": True,
            "features_stale": 0,
            "model_context_not_current_feature_ids": [],
            "unexpected_consumed_feature_ids": [],
            "unexpected_rejected_feature_ids": [],
            "consumed_but_unavailable_feature_ids": [],
            "model_timestamp": MODEL_TIME,
            "can_execute": False,
        },
        "llp_rundown_market_evidence": {
            "status": "EXACT_LINE",
            "provider": "RUNDOWN_MARKET_EVIDENCE",
            "source": "RUNDOWN_MARKET_EVIDENCE",
            "snapshot_id": "rundown:evt-1:market",
            "timestamp": MARKET_TIME,
            "home_probability": 0.56,
            "away_probability": 0.44,
            "quality": "CROSS_BOOK_NO_VIG",
            "favorite": "BUF",
            "favorite_status_conflict": False,
            "prediction_authority": False,
            "market_role_evidence_only": True,
            "probability_mutated_by_bridge": False,
            "can_execute": False,
        },
    }
    row = {
        "lane": "MONEYLINE",
        "row_status": "COMPLETED",
        "probability_publishable": True,
        "identity": {
            "sport": "NFL",
            "official_event_id": "2026_16_BUF_KC",
            "event_start_time": EVENT_START,
            "home_team": "BUF",
            "away_team": "KC",
        },
        "result": result,
    }
    return row, result


def test_complete_nfl_specialist_receipts_and_market_edge_promote_card():
    row, result = _row_and_result()

    promotion = evaluate_full_model_card_promotion(
        row=row, result=result, now=NOW
    )

    assert promotion["status"] == PROMOTED_STATUS
    assert promotion["promoted"] is True
    assert promotion["full_model_certified"] is True
    assert promotion["blockers"] == []
    assert promotion["independent_probability_used"] is False
    assert promotion["calibrated_probability"] == 0.68
    assert promotion["calibrated_lower_bound"] == 0.62
    assert promotion["identity_event_id"] == "2026_16_BUF_KC"
    assert promotion["scoring_receipt"]["event_prediction_id"] == result["event_prediction_id"]
    assert promotion["scoring_receipt"]["score_snapshot_id"] == "nfl-score-snapshot-1"
    assert promotion["feature_consumption_receipt_id"] == result["feature_consumption_receipt_id"]
    comparison = promotion["market_comparison"]
    assert comparison["status"] == "COMPARED"
    assert comparison["market_no_vig_probability"] == pytest.approx(0.56)
    assert comparison["calibrated_edge"] == pytest.approx(0.12)
    assert comparison["calibrated_lower_bound_edge"] == pytest.approx(0.06)
    assert comparison["model_preferred_vs_market"] is True
    assert comparison["market_probability_used_for_model"] is False
    assert promotion["can_execute"] is False


def test_independent_percentages_never_substitute_for_missing_calibrated_bounds():
    row, result = _row_and_result()
    for field in (
        "calibrated_selection_probability",
        "calibrated_selection_lower_bound",
        "calibrated_probability",
        "calibrated_lower_bound",
        "calibrated_home_probability",
        "calibrated_away_probability",
        "calibrated_home_lower_bound",
        "calibrated_away_lower_bound",
    ):
        result.pop(field, None)

    promotion = evaluate_full_model_card_promotion(row=row, result=result, now=NOW)

    assert promotion["promoted"] is False
    assert promotion["status"] == HELD_STATUS
    assert promotion["full_model_certified"] is False
    assert promotion["calibrated_probability"] is None
    assert promotion["calibrated_lower_bound"] is None
    assert "TEAM_EVENT_CALIBRATED_BOUND_PACKAGE_NOT_PROVEN" in promotion["blockers"]
    assert "INDEPENDENT_MODEL_PROBABILITY_FORBIDDEN" in promotion["blockers"]
    assert promotion["independent_probability_used"] is False


def test_missing_or_stale_feature_consumption_receipt_holds_card():
    row, result = _row_and_result()
    result.pop("feature_consumption_receipt")
    missing = evaluate_full_model_card_promotion(row=row, result=result, now=NOW)
    assert missing["promoted"] is False
    assert "FEATURE_CONSUMPTION_RECEIPT_MISSING" in missing["blockers"]

    row, result = _row_and_result()
    result["feature_consumption_receipt"]["model_timestamp"] = (
        NOW - timedelta(days=2)
    ).isoformat()
    result["feature_consumption_receipt"]["receipt_complete"] = False
    stale = evaluate_full_model_card_promotion(row=row, result=result, now=NOW)
    assert stale["promoted"] is False
    assert "FEATURE_CONSUMPTION_RECEIPT_INCOMPLETE" in stale["blockers"]
    assert "FEATURE_CONSUMPTION_RECEIPT_STALE" in stale["blockers"]


def test_market_comparison_is_required_and_requires_positive_lower_bound_edge():
    row, result = _row_and_result()
    result.pop("llp_rundown_market_evidence")
    missing = evaluate_full_model_card_promotion(row=row, result=result, now=NOW)
    assert missing["promoted"] is False
    assert missing["full_model_certified"] is True
    assert "MARKET_COMPARISON_UNAVAILABLE" in missing["blockers"]
    assert missing["market_comparison"]["market_no_vig_probability"] is None

    row, result = _row_and_result()
    result["llp_rundown_market_evidence"].update(
        {"home_probability": 0.70, "away_probability": 0.30}
    )
    no_edge = evaluate_full_model_card_promotion(row=row, result=result, now=NOW)
    assert no_edge["promoted"] is False
    assert "CALIBRATED_LOWER_BOUND_EDGE_NOT_POSITIVE" in no_edge["blockers"]
    assert no_edge["market_comparison"]["calibrated_lower_bound_edge"] == pytest.approx(-0.08)

    row, result = _row_and_result()
    result["llp_rundown_market_evidence"]["timestamp"] = (
        NOW - timedelta(hours=12)
    ).isoformat()
    stale = evaluate_full_model_card_promotion(row=row, result=result, now=NOW)
    assert stale["promoted"] is False
    assert "MARKET_EVIDENCE_STALE" in stale["blockers"]


def test_wrong_specialist_holds_card():
    row, result = _row_and_result()
    result["model_label"] = "WOW_INDEPENDENT_HEURISTIC"
    result.pop("model_provider_identity")
    promotion = evaluate_full_model_card_promotion(row=row, result=result, now=NOW)
    assert promotion["promoted"] is False
    assert "NFL_SPECIALIST_SCORING_RECEIPT_UNPROVEN" in promotion["blockers"]


def test_official_publication_guard_blockers_are_reused():
    row, result = _row_and_result()
    result["official_publication_guard"] = {
        "status": "HELD",
        "official_publication_allowed": False,
    }
    result["terminal_label"] = "MODEL_QUALIFIED_HOLD"
    promotion = evaluate_full_model_card_promotion(row=row, result=result, now=NOW)
    assert promotion["promoted"] is False
    assert "TEAM_EVENT_FINAL_APPROVAL_NOT_PROVEN" in promotion["blockers"]


def test_attach_promotion_sets_market_card_eligibility_only_when_promoted():
    row, _ = _row_and_result()
    attach_full_model_card_promotion(row, now=NOW)
    assert row["market_card_eligible"] is True
    assert row["full_model_card_promotion"]["status"] == PROMOTED_STATUS

    held_row, _ = _row_and_result()
    held_row["result"]["terminal_label"] = "MODEL_QUALIFIED_HOLD"
    attach_full_model_card_promotion(held_row, now=NOW)
    assert held_row["market_card_eligible"] is False
    assert held_row["full_model_card_promotion"]["status"] == HELD_STATUS


def test_compact_moneyline_row_keeps_native_promotion_proof():
    from v17.daily_response_contract import compact_row

    row, _ = _row_and_result()
    attach_full_model_card_promotion(row, now=NOW)
    compact = compact_row(row, run_id="run-1", row_index=0, detail_available=True)
    assert compact["full_model_card_promotion"]["promoted"] is True
    assert compact["full_model_card_promotion"]["identity_event_id"] == "2026_16_BUF_KC"
    assert compact["market_card_eligible"] is True
    assert compact["can_execute"] is False


def test_native_nfl_feature_receipt_identity_and_promotion_chain():
    from nfl_event_features_p2 import FEATURE_SCHEMA_VERSION
    from v17.nfl_team_event_publication import _attach_nfl_feature_consumption_metadata
    from v17.team_event_capability_manifest import TEAM_EVENT_INPUT_CONTRACTS
    from v17.team_event_feature_consumption import build_feature_consumption_receipt

    row, result = _row_and_result()
    native = dict(result)
    for field in (
        "feature_consumption_receipt",
        "feature_consumption_receipt_id",
        "official_event_id",
    ):
        native.pop(field, None)
    native.update(
        {
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "feature_row_hash": "feature-row-sha256",
            "canonical_event_id": "2026_16_BUF_KC",
            "immutable_model_timestamp": MODEL_TIME,
        }
    )
    native = _attach_nfl_feature_consumption_metadata(native)
    request = SimpleNamespace(
        official_event_id="2026_16_BUF_KC",
        home_team="BUF",
        away_team="KC",
        quarterback_status="CANONICAL",
        injury_report="CANONICAL",
        weather_or_roof="CANONICAL",
        rest_travel="CANONICAL",
        settlement_basis="FULL_GAME_INCLUDING_OVERTIME",
        sport_specific_evidence={},
    )
    receipt = build_feature_consumption_receipt(
        req=request,
        sport="NFL",
        controlling_specialist="wow.nfl-game-win-probability-expert",
        required_inputs=TEAM_EVENT_INPUT_CONTRACTS["NFL"],
        result=native,
    )
    assert receipt["receipt_complete"] is True
    assert receipt["consumption_verification_status"] == "VERIFIED"
    assert receipt["prediction_id"] == result["event_prediction_id"]
    assert receipt["event_id"] == "2026_16_BUF_KC"
    assert receipt["model_artifact_version"] == "nfl-outright-win-v1"
    native["feature_consumption_receipt"] = receipt
    native["feature_consumption_receipt_id"] = receipt["feature_consumption_receipt_id"]
    row["result"] = native
    promotion = evaluate_full_model_card_promotion(row=row, result=native, now=NOW)
    assert promotion["promoted"] is True
    assert promotion["blockers"] == []
    assert promotion["market_comparison"]["status"] == "COMPARED"


def test_daily_scorer_resolves_registered_bridge_at_call_time(monkeypatch):
    row, _ = _row_and_result()
    calls = []

    def registered(request, *, event_api, canonical_hydration_required=False):
        calls.append((request, event_api, canonical_hydration_required))
        return row["result"]

    monkeypatch.setattr(
        daily_snapshot_runtime.team_event_runtime,
        "score_team_event_request",
        registered,
    )
    request = SimpleNamespace(official_event_id="2026_16_BUF_KC")
    event_api = object()
    scored = daily_snapshot_runtime._score_team_event_request(
        request, event_api=event_api
    )
    assert scored is row["result"]
    assert calls == [(request, event_api, True)]


def test_daily_market_evidence_attachment_never_mutates_model_probability():
    row, result = _row_and_result()
    request = SimpleNamespace(
        sport="NFL",
        league="NFL",
        official_event_id="2026_16_BUF_KC",
        home_team="BUF",
        away_team="KC",
        requested_slate_date="2026-12-21",
    )
    original_probability = result["calibrated_selection_probability"]
    stripped = {**result}
    stripped.pop("llp_rundown_market_evidence")

    def resolver(req):
        assert req is request
        return {
            "status": "EXACT_LINE",
            "provider": "RUNDOWN_MARKET_EVIDENCE",
            "source": "RUNDOWN_MARKET_EVIDENCE",
            "snapshot_id": "rundown:evt-1:market",
            "timestamp": MARKET_TIME,
            "home_probability": 0.56,
            "away_probability": 0.44,
            "quality": "CROSS_BOOK_NO_VIG",
            "favorite": "BUF",
            "favorite_status_conflict": False,
            "prediction_authority": False,
            "market_role_evidence_only": True,
        }

    attached = daily_snapshot_runtime._attach_post_score_market_evidence(
        request, stripped, resolver=resolver
    )
    assert attached["calibrated_selection_probability"] == original_probability
    assert attached["llp_rundown_market_evidence"]["status"] == "EXACT_LINE"
    assert attached["llp_rundown_market_evidence"]["probability_mutated_by_bridge"] is False
    assert attached["llp_rundown_market_evidence"]["can_execute"] is False

    def failing(_req):
        raise RuntimeError("provider down")

    fallback = daily_snapshot_runtime._attach_post_score_market_evidence(
        request, stripped, resolver=failing
    )
    assert fallback["llp_rundown_market_evidence"]["status"] == "MARKET_DATA_UNOBTAINABLE"
    assert fallback["llp_rundown_market_evidence"]["reason_code"] == "RuntimeError"
    assert fallback["calibrated_selection_probability"] == original_probability

    def invalid(_req):
        return {"status": "EXACT_LINE", "can_execute": True}

    rejected = daily_snapshot_runtime._attach_post_score_market_evidence(
        request, stripped, resolver=invalid
    )
    assert rejected["llp_rundown_market_evidence"]["status"] == "MARKET_CONTEXT_INVALID"
    assert rejected["llp_rundown_market_evidence"]["can_execute"] is False


def test_conflicting_receipt_and_market_fields_fail_closed():
    row, result = _row_and_result()
    result.pop("official_event_id")
    result["feature_consumption_receipt"]["event_id"] = ""
    receipt = evaluate_full_model_card_promotion(row=row, result=result, now=NOW)
    assert receipt["promoted"] is False
    assert "FEATURE_CONSUMPTION_RECEIPT_EVENT_MISMATCH" in receipt["blockers"]

    row, result = _row_and_result()
    result["feature_consumption_receipt"].update(
        {
            "can_execute": True,
            "controlling_specialist": "other.specialist",
            "model_artifact_version": "other-version",
        }
    )
    receipt = evaluate_full_model_card_promotion(row=row, result=result, now=NOW)
    assert receipt["promoted"] is False
    assert "FEATURE_CONSUMPTION_RECEIPT_INCOMPLETE" in receipt["blockers"]
    assert "FEATURE_CONSUMPTION_RECEIPT_SPECIALIST_MISMATCH" in receipt["blockers"]
    assert "FEATURE_CONSUMPTION_RECEIPT_MODEL_MISMATCH" in receipt["blockers"]

    row, result = _row_and_result()
    result["llp_rundown_market_evidence"].pop("snapshot_id")
    result["llp_rundown_market_evidence"]["probability_mutated_by_bridge"] = True
    market = evaluate_full_model_card_promotion(row=row, result=result, now=NOW)
    assert market["promoted"] is False
    assert "MARKET_SNAPSHOT_ID_MISSING" in market["blockers"]
    assert "MARKET_EVIDENCE_AUTHORITY_NOT_BOUNDED" in market["blockers"]


def test_official_publication_guard_exception_fails_closed(monkeypatch):
    import v17.full_model_card_promotion as promotion_module

    def broken(_payload):
        raise ValueError("bad payload")

    monkeypatch.setattr(promotion_module, "evaluate_team_event_official_publication", broken)
    row, result = _row_and_result()
    promotion = evaluate_full_model_card_promotion(row=row, result=result, now=NOW)
    assert promotion["promoted"] is False
    assert any(
        blocker.startswith("OFFICIAL_PUBLICATION_GUARD_FAILED:")
        for blocker in promotion["blockers"]
    )


def test_unscored_failure_row_does_not_request_market_comparison():
    request = SimpleNamespace()
    called = []
    failed = {
        "code": "MODEL_UNAVAILABLE",
        "probability_publishable": False,
        "can_execute": False,
    }
    out = daily_snapshot_runtime._attach_post_score_market_evidence(
        request, failed, resolver=lambda _req: called.append(True) or {}
    )
    assert out is failed
    assert called == []
