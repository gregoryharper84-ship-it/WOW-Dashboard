from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import os
import uuid

import pytest
from fastapi.testclient import TestClient

import api_prod_market
from prop_settlement_registry import resolve_prop_settlement_rule as real_resolve
from prop_distribution_contract import CoverageDecision


TEST_KEY = "test-g11-action-key"
os.environ["WOW_ACTION_API_KEY"] = TEST_KEY
AUTH = {"Authorization": f"Bearer {TEST_KEY}"}
client = TestClient(api_prod_market.app)


def _request_payload():
    start = datetime.now(timezone.utc) + timedelta(days=1)
    return {
        "event_id": "WNBA:TEST:MARKET:1",
        "event_start_time": start.isoformat(),
        "sport": "WNBA",
        "player": "Test Player",
        "stat_type": "REB",
        "line": 10.5,
        "direction": "MORE",
        "source_snapshot_id": str(uuid.uuid4()),
        "money_lane_status": "PAYOUT_UNRESOLVED",
    }


def _ready_evidence():
    now = datetime.now(timezone.utc).isoformat()
    return {
        "ok": True,
        "code": "PROP_EVIDENCE_READY",
        "hydration_status": "PASS",
        "source_snapshot_id": str(uuid.uuid4()),
        "captured_at": now,
        "player": "Test Player",
        "game_log": [10, 12, 11, 9, 14, 8, 13, 12, 10, 15],
        "box_score_log": [{"minutes": 34}] * 10,
        "role_status": {"status": "ACTIVE", "role": "STARTER"},
        "role_timestamp": now,
        "opportunity_ledger": {"status": "PASS"},
        "source_timestamps": {"box_score_log": now},
        "evidence_version": "PROP_EVIDENCE_V1",
        "rate_provenance": "BOX_SCORE_L10_MINUTES_WEIGHTED_PER_MINUTE_V1",
        "probability_publishable": False,
        "can_execute": False,
    }


def _specialist():
    return {
        "sport": "WNBA",
        "canonical_prop_type": "REB",
        "controlling_specialist": "wow.wnba-player-prop-generative-expert",
        "min_event_tree_simulations": 0,
    }


def _ready_route_artifact():
    return {
        "ok": True,
        "code": "PROP_CERTIFIED_MODEL_ARTIFACT_READY",
        "sport": "WNBA",
        "stat_type": "REB",
        "feature_schema_version": "PROP_FEATURES_V1",
        "model_family": "TEST_DISCRETE_V1",
        "model_artifact_version": "WNBA_REB_MODEL_V1",
        "lifecycle_state": "PROSPECTIVE_CERTIFIED",
        "probability_publishable": False,
        "can_execute": False,
    }


def _row(*, market_available, market_quality):
    return SimpleNamespace(
        probability_publishable=True,
        data_gaps=[],
        effective_sample_size=8.5,
        calibration_status="PLATT_TIME_SPLIT_V1",
        calibration_method="PLATT_TIME_SPLIT_V1",
        calibration_version="WNBA_REB_CAL_V1",
        bounds_method_version="PREDICTIVE_BOUNDS_V1",
        calibrated_probability_lower_bound=0.57,
        calibrated_probability_upper_bound=0.68,
        model_timestamp=datetime.now(timezone.utc).isoformat(),
        market_prior_available=market_available,
        market_prior_probability=0.55 if market_available else None,
        market_prior_quality=market_quality,
        market_prior_weight=0.0,
        market_prior_weight_source="OBJECTIVE_SEPARATED_ZERO_WEIGHT" if market_available else "NO_MARKET_PRIOR",
        reference_market_probability_raw=0.57 if market_available else None,
        reference_market_side="MORE" if market_available else None,
        reference_market_price=-135 if market_available else None,
        money_lane_status="PAYOUT_UNRESOLVED",
        model_provider_identity="WOW_PROP_FITTED_MODEL_V1",
        model_family="TEST_DISCRETE_V1",
        model_artifact_version="WNBA_REB_MODEL_V1",
        model_artifact_checksum="c" * 64,
        model_bundle_fingerprint="f" * 64,
        model_artifact_lifecycle_state="PROSPECTIVE_CERTIFIED",
        feature_schema_version="PROP_FEATURES_V1",
        feature_transform_version="PROP_TRANSFORM_V1",
        specialist_version="wow.wnba-player-prop-generative-expert@1",
        certification_id="CERT-TEST",
        distribution_type="DISCRETE_PMF",
        probability_more=0.62,
        probability_less=0.38,
        push_probability=0.0,
    )


def _result(*, market_available, market_quality):
    row = _row(market_available=market_available, market_quality=market_quality)
    artifact = SimpleNamespace(training_rows=1200)
    distribution = SimpleNamespace(coverage=CoverageDecision(True, 0.1, ()))
    return SimpleNamespace(
        row=row,
        inference=SimpleNamespace(artifact=artifact, distribution=distribution),
    )


def _install_common(monkeypatch, score_fn):
    monkeypatch.setattr(
        api_prod_market.prod,
        "_runtime_capability",
        lambda _key: {"capability_status": "AVAILABLE", "evidence": {}, "can_execute": False},
    )
    # The scorer now reads newest exact snapshot authority before accepting a
    # ready RPC result. Its test double must match that real DB contract.
    authority = {"row": None}

    def _ready_for_request(request):
        evidence = _ready_evidence()
        evidence["source_snapshot_id"] = str(request.source_snapshot_id)
        authority["row"] = {
            "source_snapshot_id": evidence["source_snapshot_id"],
            "captured_at": evidence["captured_at"],
            "event_id": request.event_id,
            "sport": request.sport,
            "player": request.player,
            "stat_type": request.stat_type,
            "line": request.line,
            "hydration_status": "PASS",
        }
        return evidence

    class _AuthorityQuery:
        def select(self, *_args):
            return self

        def eq(self, name, value):
            assert authority["row"][name] == value
            return self

        def lt(self, name, value):
            assert name == "captured_at"
            assert datetime.fromisoformat(authority["row"][name]) < datetime.fromisoformat(value)
            return self

        def order(self, name, *, desc):
            assert name == "captured_at" and desc is True
            return self

        def limit(self, count):
            assert count == 2  # inspect the runner-up for equal-time ambiguity
            return self

        def execute(self):
            return SimpleNamespace(data=[authority["row"]])

    class _AuthorityClient:
        def table(self, name):
            assert name == "wow_prop_evidence_snapshots"
            assert authority["row"] is not None
            return _AuthorityQuery()

    monkeypatch.setattr(api_prod_market.prod, "_prop_evidence", _ready_for_request)
    monkeypatch.setattr(api_prod_market.prod, "_reject_llp_prop_identity", lambda _identity: "WOW_BETTING_ENGINE")
    monkeypatch.setattr(api_prod_market.prod.base_api, "_controlling_specialist_provider", lambda _sport, _stat: _specialist())
    monkeypatch.setattr(api_prod_market, "_prop_route_artifact", lambda _sport, _stat: _ready_route_artifact())
    monkeypatch.setattr(api_prod_market.prod, "get_client", lambda: _AuthorityClient())
    monkeypatch.setattr(api_prod_market, "score_discrete_prop_end_to_end", score_fn)
    monkeypatch.setattr(
        api_prod_market.prod.base_api,
        "_persist_fn",
        lambda _row: {"prediction_id": str(uuid.uuid4()), "probability_publishable": True},
    )


def test_complete_model_missing_market_keeps_probability_and_holds_market(monkeypatch):
    captured = {}

    def fake_score(**kwargs):
        captured.update(kwargs)
        return _result(market_available=False, market_quality="NO_QUALIFYING_MARKET")

    _install_common(monkeypatch, fake_score)
    response = client.post("/score-prop", json=_request_payload(), headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["probability_publishable"] is True
    assert body["objective_lanes"]["MODEL"]["status"] == "PASS"
    assert body["objective_lanes"]["MARKET"]["status"] == "HOLD"
    assert body["objective_lanes"]["MARKET"]["quality"] == "NO_QUALIFYING_MARKET"
    assert body["objective_lanes"]["MARKET"]["blocks_model_probability"] is False
    assert body["objective_lanes"]["MONEY"]["status"] == "HOLD"
    assert body["model_path"].startswith("WOW_PROP_FITTED_MODEL_V1")
    assert body["model_evidence"]["distribution_type"] == "DISCRETE_PMF"
    assert body["backend_traversal"]["exact_route_artifact"] == "PASS"
    assert body["can_execute"] is False
    assert captured["market_side_a"] is None
    assert captured["market_side_b"] is None
    assert captured["request"].feature_schema_version == "PROP_FEATURES_V1"
    assert captured["request"].market_identity_id.startswith("wow-market:")


def test_complete_model_exact_two_way_market_passes_market_lane(monkeypatch):
    captured = {}

    def fake_score(**kwargs):
        captured.update(kwargs)
        return _result(market_available=True, market_quality="EXACT_TWO_WAY_NO_VIG")

    _install_common(monkeypatch, fake_score)
    payload = _request_payload()
    now = datetime.now(timezone.utc).isoformat()
    common = {
        "line": 10.5,
        "settlement_basis": "FULL_GAME_PLAYER_STAT",
        "retrieved_at": now,
        "participant": "Test Player",
        "stat": "REB",
        "period": "FULL_GAME",
        "event_id": payload["event_id"],
    }
    payload["market_side_a"] = {**common, "side": "MORE", "american_odds": -135}
    payload["market_side_b"] = {**common, "side": "LESS", "american_odds": 105}

    response = client.post("/score-prop", json=payload, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["probability_publishable"] is True
    assert body["objective_lanes"]["MODEL"]["status"] == "PASS"
    assert body["objective_lanes"]["MARKET"]["status"] == "PASS"
    assert body["objective_lanes"]["MARKET"]["quality"] == "EXACT_TWO_WAY_NO_VIG"
    assert body["objective_lanes"]["MARKET"]["market_prior_weight"] == 0.0
    assert body["objective_lanes"]["MARKET"]["blocks_model_probability"] is False
    assert body["objective_lanes"]["MONEY"]["status"] == "HOLD"
    assert body["can_execute"] is False
    assert captured["market_side_a"].side == "MORE"
    assert captured["market_side_b"].side == "LESS"
    assert captured["market_side_a"].line == 10.5
    assert captured["market_side_b"].event_id == payload["event_id"]


def test_python_verification_conflict_holds_economics_without_erasing_model_probability(monkeypatch):
    def fake_score(**_kwargs):
        return _result(market_available=True, market_quality="EXACT_TWO_WAY_NO_VIG")

    _install_common(monkeypatch, fake_score)
    monkeypatch.setattr(api_prod_market, "wolfram_audit_enabled", lambda: True)
    monkeypatch.setattr(
        api_prod_market,
        "persist_wolfram_audit",
        lambda _client, prediction_id, audit: {
            "arithmetic_audit_id": str(uuid.uuid4()),
            "prediction_id": prediction_id,
            "audit_payload_hash": "a" * 64,
        },
    )
    monkeypatch.setattr(
        api_prod_market,
        "audit_wolfram_claims",
        lambda _claims, required: {
            "verdict": "COMPUTATION_VERIFICATION_CONFLICT",
            "provider": "PYTHON_PRIMARY",
            "audit_required": required,
            "receipts": [],
            "blocks_model_probability": False,
            "can_execute": False,
        },
    )
    payload = _request_payload()
    now = datetime.now(timezone.utc).isoformat()
    common = {
        "line": 10.5,
        "settlement_basis": "FULL_GAME_PLAYER_STAT",
        "retrieved_at": now,
        "participant": "Test Player",
        "stat": "REB",
        "period": "FULL_GAME",
        "event_id": payload["event_id"],
    }
    payload["market_side_a"] = {**common, "side": "MORE", "american_odds": -135}
    payload["market_side_b"] = {**common, "side": "LESS", "american_odds": 105}

    response = client.post("/score-prop", json=payload, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["probability_publishable"] is True
    assert body["objective_lanes"]["MODEL"]["status"] == "PASS"
    assert body["objective_lanes"]["MARKET"]["status"] == "HOLD"
    assert body["objective_lanes"]["MONEY"]["status"] == "HOLD"
    assert body["objective_lanes"]["MONEY"]["money_lane_status"] == "COMPUTATION_VERIFICATION_CONFLICT"
    assert body["objective_lanes"]["ARITHMETIC_AUDIT"]["verdict"] == "COMPUTATION_VERIFICATION_CONFLICT"
    assert body["objective_lanes"]["ARITHMETIC_AUDIT"]["provider"] == "PYTHON_PRIMARY"
    assert body["objective_lanes"]["ARITHMETIC_AUDIT"]["blocks_model_probability"] is False
    assert body["backend_traversal"]["wolfram_arithmetic_audit"] == "COMPUTATION_VERIFICATION_CONFLICT"
    assert body["backend_traversal"]["wolfram_audit_ledger_write"] == "PASS"
    assert body["can_execute"] is False


def test_python_pass_allows_existing_market_lane_semantics(monkeypatch):
    row = _row(market_available=True, market_quality="EXACT_TWO_WAY_NO_VIG")
    market_lane = {"status": "PASS", "blocks_model_probability": False}
    settlement_lane = {"status": "HOLD", "blocks_model_probability": False}
    money_lane = {"status": "HOLD", "money_lane_status": "PAYOUT_UNRESOLVED", "blocks_model_probability": False}
    market_audit = SimpleNamespace(side_a=None, side_b=None)
    monkeypatch.setattr(api_prod_market, "wolfram_audit_enabled", lambda: True)
    monkeypatch.setattr(api_prod_market.prod, "get_client", lambda: object())
    monkeypatch.setattr(
        api_prod_market,
        "persist_wolfram_audit",
        lambda _client, prediction_id, audit: {
            "arithmetic_audit_id": str(uuid.uuid4()),
            "prediction_id": prediction_id,
            "audit_payload_hash": "b" * 64,
        },
    )
    monkeypatch.setattr(
        api_prod_market,
        "audit_wolfram_claims",
        lambda claims, required: {
            "verdict": "PASS",
            "provider": "PYTHON_PRIMARY",
            "audit_required": required,
            "receipts": [{"claim_id": claim["claim_id"], "verdict": "PASS"} for claim in claims],
            "blocks_model_probability": False,
            "can_execute": False,
        },
    )

    market, settlement, money, audit = api_prod_market._apply_wolfram_arithmetic_gate(
        row=row,
        direction="MORE",
        market_audit=market_audit,
        market_lane=market_lane,
        settlement_lane=settlement_lane,
        money_lane=money_lane,
        prediction_id=str(uuid.uuid4()),
    )

    assert audit["verdict"] == "PASS"
    assert market["status"] == "PASS"
    assert market["arithmetic_verified"] is True
    assert settlement["status"] == "HOLD"
    assert money["status"] == "HOLD"


def test_python_ledger_failure_holds_economics_but_preserves_provider_verdict(monkeypatch):
    row = _row(market_available=True, market_quality="EXACT_TWO_WAY_NO_VIG")
    monkeypatch.setattr(api_prod_market, "wolfram_audit_enabled", lambda: True)
    monkeypatch.setattr(
        api_prod_market,
        "audit_wolfram_claims",
        lambda _claims, required: {
            "verdict": "PASS",
            "provider": "PYTHON_PRIMARY",
            "audit_required": required,
            "receipts": [],
            "blocks_model_probability": False,
            "can_execute": False,
        },
    )
    monkeypatch.setattr(
        api_prod_market,
        "persist_wolfram_audit",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("database unavailable")),
    )

    market, _settlement, money, audit = api_prod_market._apply_wolfram_arithmetic_gate(
        row=row,
        direction="MORE",
        market_audit=SimpleNamespace(side_a=None, side_b=None),
        market_lane={"status": "PASS", "blocks_model_probability": False},
        settlement_lane={"status": "PASS", "blocks_model_probability": False},
        money_lane={"status": "PASS", "money_lane_status": "RESOLVED", "blocks_model_probability": False},
        prediction_id=str(uuid.uuid4()),
    )

    assert audit["verdict"] == "PYTHON_ARITHMETIC_AUDIT_LEDGER_WRITE_UNPROVEN"
    assert audit["provider_verdict"] == "PASS"
    assert audit["ledger_write"] == "UNPROVEN"
    assert market["status"] == "HOLD"
    assert money["status"] == "HOLD"
    assert audit["blocks_model_probability"] is False


def test_runtime_has_no_legacy_fitted_params_fallback(monkeypatch):
    def blocked_score(**_kwargs):
        from prop_discrete_engine import PropCalibrationUnavailable
        raise PropCalibrationUnavailable(
            "PROP_CALIBRATOR_ADAPTER_UNAVAILABLE",
            "reviewed calibrator adapter missing",
        )

    _install_common(monkeypatch, blocked_score)
    response = client.post("/score-prop", json=_request_payload(), headers=AUTH)
    assert response.status_code == 409
    body = response.json()["detail"]
    assert body["code"] == "PROP_CALIBRATOR_ADAPTER_UNAVAILABLE"
    assert "RAW_DISCRETE_DISTRIBUTION" in body["model_path"]
    assert body["probability_publishable"] is False
    assert body["can_execute"] is False


def test_missing_exact_route_artifact_blocks_before_model_invocation(monkeypatch):
    called = {"score": False}

    def should_not_score(**_kwargs):
        called["score"] = True
        raise AssertionError("model must not run without exact certified route")

    _install_common(monkeypatch, should_not_score)
    monkeypatch.setattr(
        api_prod_market,
        "_prop_route_artifact",
        lambda _sport, _stat: {
            "ok": False,
            "code": "PROP_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND",
            "probability_publishable": False,
            "can_execute": False,
        },
    )

    response = client.post("/score-prop", json=_request_payload(), headers=AUTH)

    assert response.status_code == 409
    body = response.json()["detail"]
    assert body["code"] == "MODEL_UNAVAILABLE"
    assert body["blocker_code"] == "PROP_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND"
    assert body["aggregate_prop_capability_status"] == "AVAILABLE"
    assert body["requested_route"] == {
        "sport": "WNBA",
        "stat_type": "REB",
        "feature_schema_version": "PROP_FEATURES_V1",
    }
    assert body["backend_traversal"]["exact_route_artifact"] == "BLOCKED"
    assert body["backend_traversal"]["governed_model"] == "NOT_INVOKED"
    assert body["probability_publishable"] is False
    assert body["can_execute"] is False
    assert called["score"] is False


def test_model_features_passes_through_opponent_context_verbatim():
    evidence = {
        "game_log": [1, 2],
        "box_score_log": [{"outs": 3}],
        "role_status": {"status": "ACTIVE"},
        "role_timestamp": "2026-08-29T00:00:00+00:00",
        "opportunity_ledger": {"status": "PASS"},
        "source_timestamps": {"caller": "2026-08-29T00:00:00+00:00"},
        "evidence_version": "PROP_EVIDENCE_V1",
        "rate_provenance": "TEST",
        "captured_at": "2026-08-29T00:00:00+00:00",
        "opponent_context": {"k_rate_per_pa": 0.15},
    }
    features = api_prod_market._model_features(evidence)
    assert features["opponent_context"] == {"k_rate_per_pa": 0.15}


def test_model_features_opponent_context_defaults_to_none_when_absent():
    features = api_prod_market._model_features({"game_log": [], "box_score_log": []})
    assert features["opponent_context"] is None


def test_discrete_model_evidence_surfaces_failure_path_evidence():
    distribution = SimpleNamespace(
        coverage=CoverageDecision(in_distribution=True, ood_score=0.1, coverage_failures=()),
        failure_path_evidence={"tags": ["STRIKEOUT_RATE_SUPPRESSION"], "opponent_factor": 0.8},
    )
    result = SimpleNamespace(
        row=SimpleNamespace(model_family="MLB_PITCHER_SO_FAILURE_PATH_NB_V1", probability_publishable=True),
        inference=SimpleNamespace(
            artifact=SimpleNamespace(training_rows=4489),
            distribution=distribution,
        ),
    )
    evidence = api_prod_market._discrete_model_evidence(result)
    assert evidence["failure_path_evidence"] == {"tags": ["STRIKEOUT_RATE_SUPPRESSION"], "opponent_factor": 0.8}
    assert evidence["can_execute"] is False


def test_discrete_model_evidence_defaults_failure_path_evidence_to_empty():
    distribution = SimpleNamespace(
        coverage=CoverageDecision(in_distribution=True, ood_score=0.1, coverage_failures=()),
    )
    result = SimpleNamespace(
        row=SimpleNamespace(model_family="WNBA_PROP_POISSON_LOGGLM_V1", probability_publishable=True),
        inference=SimpleNamespace(
            artifact=SimpleNamespace(training_rows=1000),
            distribution=distribution,
        ),
    )
    evidence = api_prod_market._discrete_model_evidence(result)
    assert evidence["failure_path_evidence"] == {}


def test_score_stage_timer_preserves_exception_and_redacts_payload(caplog):
    secret = "DO_NOT_LOG_PLAYER_OR_MARKET_PAYLOAD"
    with pytest.raises(RuntimeError, match=secret):
        with api_prod_market._score_stage_timer(
            "evidence_revalidation",
            sport="NFL",
            stat_type="RUSHING_YARDS",
            direction="MORE",
        ):
            raise RuntimeError(secret)

    log_text = "\n".join(record.getMessage() for record in caplog.records)
    assert "WOW_V17_PROP_SCORE_STAGE" in log_text
    assert "sport=NFL" in log_text
    assert "stat_type=RUSHING_YARDS" in log_text
    assert "direction=MORE" in log_text
    assert "stage=evidence_revalidation" in log_text
    assert "status=FAILED" in log_text
    assert "can_execute=false" in log_text
    assert secret not in log_text


def test_score_stage_timer_success_is_timing_only(caplog):
    with api_prod_market._score_stage_timer(
        "prediction_persistence",
        sport="NFL",
        stat_type="RUSHING_YARDS",
        direction="LESS",
    ):
        prediction_id = "private-prediction-id"
    assert prediction_id

    log_text = "\n".join(record.getMessage() for record in caplog.records)
    assert "stage=prediction_persistence" in log_text
    assert "status=PASS" in log_text
    assert "private-prediction-id" not in log_text


def _kalshi_snapshot_identity():
    return {
        "ticker": "KXNBA3PT-26DEC22DALGSW-PODZ-3",
        "series_ticker": "KXNBA3PT",
        "event_ticker": "KXNBA3PT-26DEC22DALGSW",
        "source_captured_at": "2026-12-22T19:00:00+00:00",
        "rules_primary": "Official NBA box score; player must appear.",
        "rules_secondary": "Voids if player does not participate.",
        "yes_sub_title": "11 or more",
        "no_sub_title": "10 or fewer",
        "source_hash": "a" * 64,
        "combo_market": False,
        "underlying_count": 1,
        "can_execute": False,
    }


def test_direct_kalshi_scoring_requires_immutable_contract_snapshot(monkeypatch):
    captured = {}

    def fake_score(**kwargs):
        captured.update(kwargs)
        return _result(market_available=False, market_quality="NO_QUALIFYING_MARKET")

    _install_common(monkeypatch, fake_score)
    payload = _request_payload()
    payload["settlement_provider"] = "KALSHI"

    response = client.post("/score-prop", json=payload, headers=AUTH)

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "KALSHI_CONTRACT_IDENTITY_MISSING"
    assert response.json()["detail"]["can_execute"] is False
    assert captured == {}


def test_direct_kalshi_scoring_excludes_binary_quotes_from_model_prior(monkeypatch):
    captured = {}

    def fake_score(**kwargs):
        captured.update(kwargs)
        return _result(market_available=False, market_quality="NO_QUALIFYING_MARKET")

    _install_common(monkeypatch, fake_score)
    original_fetch = api_prod_market.prod._prop_evidence

    def _kalshi_ready_fetch(request):
        evidence = original_fetch(request)
        evidence["kalshi_contract_identity"] = _kalshi_snapshot_identity()
        return evidence

    monkeypatch.setattr(api_prod_market.prod, "_prop_evidence", _kalshi_ready_fetch)
    monkeypatch.setattr(
        api_prod_market,
        "resolve_prop_settlement_rule",
        lambda **_kwargs: SimpleNamespace(
            status="HOLD",
            blocker="SETTLEMENT_RULE_UNRESOLVED",
            rule=None,
            authority=None,
            provider="KALSHI",
            rule_id=None,
            rule_version=None,
            source_ref=None,
            source_hash=None,
            observed_rule_status="NOT_FOUND",
            money_semantics=None,
            can_execute=False,
        ),
    )
    payload = _request_payload()
    payload["settlement_provider"] = "KALSHI"
    now = datetime.now(timezone.utc).isoformat()
    common = {
        "line": 10.5,
        "settlement_basis": "FULL_GAME_PLAYER_STAT",
        "retrieved_at": now,
        "participant": "Test Player",
        "stat": "REB",
        "period": "FULL_GAME",
        "event_id": payload["event_id"],
        "provider": "KALSHI",
    }
    payload["market_side_a"] = {**common, "side": "YES", "american_odds": -135}
    payload["market_side_b"] = {**common, "side": "NO", "american_odds": 105}

    response = client.post("/score-prop", json=payload, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert captured["market_side_a"] is None
    assert captured["market_side_b"] is None
    assert body["objective_lanes"]["MODEL"]["status"] == "PASS"
    assert body["objective_lanes"]["SETTLEMENT"]["status"] != "PASS"
    assert body["objective_lanes"]["CONTRACT"]["status"] == "PASS"
    assert body["objective_lanes"]["CONTRACT"]["mapped_direction"] == "MORE"
    assert body["objective_lanes"]["CONTRACT"]["mapped_yes_threshold"] == 11
    assert body["objective_lanes"]["MONEY"]["status"] == "HOLD"
    assert body["kalshi_contract_identity"]["ticker"] == _kalshi_snapshot_identity()["ticker"]
    assert body["can_execute"] is False


def test_kalshi_threshold_parser_maps_common_integer_contract_wording():
    assert api_prod_market._parse_kalshi_integer_threshold("11 or more") == ("MIN", 11)
    assert api_prod_market._parse_kalshi_integer_threshold("10 or fewer") == ("MAX", 10)
    assert api_prod_market._parse_kalshi_integer_threshold("over 10") == ("MIN", 11)
    assert api_prod_market._parse_kalshi_integer_threshold("under 11") == ("MAX", 10)
    assert api_prod_market._parse_kalshi_integer_threshold("at least 10.5") == ("MIN", 11)


def test_kalshi_contract_alignment_holds_on_noncomplementary_yes_no_terms():
    evidence = {"kalshi_contract_identity": {
        **_kalshi_snapshot_identity(),
        "no_sub_title": "9 or fewer",
    }}
    lane = api_prod_market._kalshi_contract_alignment_lane(
        {"KALSHI"}, evidence, line=10.5, direction="MORE"
    )
    assert lane["status"] == "HOLD"
    assert lane["blocker"] == "KALSHI_CONTRACT_YES_NO_NOT_COMPLEMENTARY"


def test_kalshi_contract_alignment_holds_when_model_line_differs():
    evidence = {"kalshi_contract_identity": _kalshi_snapshot_identity()}
    lane = api_prod_market._kalshi_contract_alignment_lane(
        {"KALSHI"}, evidence, line=11.5, direction="MORE"
    )
    assert lane["status"] == "HOLD"
    assert lane["blocker"] == "KALSHI_CONTRACT_THRESHOLD_LINE_MISMATCH"


def test_kalshi_contract_alignment_holds_on_unsupported_wording():
    evidence = {"kalshi_contract_identity": {
        **_kalshi_snapshot_identity(),
        "yes_sub_title": "Player records a triple double",
    }}
    lane = api_prod_market._kalshi_contract_alignment_lane(
        {"KALSHI"}, evidence, line=10.5, direction="MORE"
    )
    assert lane["status"] == "HOLD"
    assert lane["blocker"] == "KALSHI_CONTRACT_THRESHOLD_WORDING_UNSUPPORTED"


def _live_kalshi_evidence(**overrides):
    # Wording returned by live GET /markets on 2026-12-23: both subtitles repeat
    # the YES proposition (139/139 sampled NFL player-yardage contracts).
    return {"kalshi_contract_identity": {
        **_kalshi_snapshot_identity(),
        "ticker": "KXNFLPASSYDS-26DEC24HOUPHI-HOUCSTROUD7-250",
        "yes_sub_title": "C.J. Stroud: 250+",
        "no_sub_title": "C.J. Stroud: 250+",
        **overrides,
    }}


@pytest.mark.parametrize("direction,side", [("MORE", "YES"), ("LESS", "NO")])
def test_live_kalshi_wording_maps_both_directions_to_contract_side(direction, side):
    lane = api_prod_market._kalshi_contract_alignment_lane(
        {"KALSHI"}, _live_kalshi_evidence(), line=249.5, direction=direction, player="C.J. Stroud"
    )
    assert lane["status"] == "PASS"
    assert lane["contract_side"] == side
    assert lane["mapped_yes_threshold"] == 250
    assert lane["can_execute"] is False


@pytest.mark.parametrize(
    "line,player,overrides,blocker",
    [
        (246.5, "C.J. Stroud", {}, "KALSHI_CONTRACT_THRESHOLD_LINE_MISMATCH"),
        (249.5, "Davis Mills", {}, "KALSHI_CONTRACT_PLAYER_MISMATCH"),
        (249.5, None, {}, "KALSHI_CONTRACT_PLAYER_MISMATCH"),
        (249.5, "C.J. Stroud", {"no_sub_title": "C.J. Stroud: 225+"}, "KALSHI_CONTRACT_THRESHOLD_WORDING_UNSUPPORTED"),
        (249.5, "C.J. Stroud", {"yes_sub_title": "C.J. Stroud: most", "no_sub_title": "C.J. Stroud: most"}, "KALSHI_CONTRACT_THRESHOLD_WORDING_UNSUPPORTED"),
    ],
)
def test_live_kalshi_wording_holds_on_any_mismatch(line, player, overrides, blocker):
    lane = api_prod_market._kalshi_contract_alignment_lane(
        {"KALSHI"}, _live_kalshi_evidence(**overrides), line=line, direction="MORE", player=player
    )
    assert lane["status"] == "HOLD"
    assert lane["blocker"] == blocker


@pytest.mark.parametrize(
    "stat,threshold,line,settlement_status,settlement_blocker,money_blocker",
    [
        ("PASSING_YARDS", 250, 249.5, "PASS", None, "WOW_HOLD_CONTRACT_PRICE_CONTEXT_REQUIRED"),
        # V17 yardage lines usually fall between Kalshi rungs; the rule must not
        # settle a line that the captured contract does not.
        ("PASSING_YARDS", 250, 246.5, "HOLD", "KALSHI_CONTRACT_THRESHOLD_LINE_MISMATCH", "KALSHI_CONTRACT_THRESHOLD_LINE_MISMATCH"),
        ("ANYTIME_TD", 1, 0.5, "PASS", None, "WOW_HOLD_CONTRACT_PRICE_CONTEXT_REQUIRED"),
        # The scored-at-least-once model says nothing about 2+ touchdowns.
        ("ANYTIME_TD", 2, 1.5, "HOLD", "KALSHI_CONTRACT_STAT_DEFINITION_MISMATCH", "KALSHI_CONTRACT_STAT_DEFINITION_MISMATCH"),
    ],
)
def test_kalshi_nfl_settlement_requires_exact_contract_and_holds_money(
    monkeypatch, stat, threshold, line, settlement_status, settlement_blocker, money_blocker
):
    _install_common(monkeypatch, lambda **_k: _result(market_available=False, market_quality="NO_QUALIFYING_MARKET"))
    original_fetch = api_prod_market.prod._prop_evidence

    def _fetch(request):
        evidence = original_fetch(request)
        evidence["player"] = "C.J. Stroud"
        evidence.update(_live_kalshi_evidence(
            series_ticker=f"KXNFL{stat}", event_ticker=f"KXNFL{stat}-26DEC24HOUPHI",
            ticker=f"KXNFL{stat}-26DEC24HOUPHI-HOUCSTROUD7-{threshold}",
            yes_sub_title=f"C.J. Stroud: {threshold}+", no_sub_title=f"C.J. Stroud: {threshold}+",
        ))
        return evidence

    monkeypatch.setattr(api_prod_market.prod, "_prop_evidence", _fetch)
    monkeypatch.setattr(
        api_prod_market, "resolve_prop_settlement_rule",
        lambda **kw: real_resolve(**{**kw, "client": None, "event_start_time": "2026-12-25T01:15:00+00:00"}),
    )
    payload = _request_payload()
    payload.update(
        settlement_provider="KALSHI", sport="NFL", stat_type=stat, line=line, player="C.J. Stroud"
    )
    response = client.post("/score-prop", json=payload, headers=AUTH)
    assert response.status_code == 200, response.text
    lanes = response.json()["objective_lanes"]
    assert lanes["SETTLEMENT"]["status"] == settlement_status
    assert lanes["SETTLEMENT"]["blocker"] == settlement_blocker
    assert lanes["SETTLEMENT"]["expected_profit_per_unit_staked"] is None
    assert lanes["MONEY"]["status"] == "HOLD"
    assert lanes["MONEY"]["settlement_blocker"] == money_blocker
    assert response.json()["can_execute"] is False
