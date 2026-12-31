from types import SimpleNamespace

from v17.prop_response_semantics import (
    _dimensioned_reconciliation,
    _direction_assessment,
    _qualification_payload,
)


def _cal(p, lb, ub):
    return SimpleNamespace(
        calibrated_probability=p,
        lower_bound=lb,
        upper_bound=ub,
        calibration_status="PRECALIBRATION_SHRINKAGE",
    )


def test_both_directions_receive_explicit_model_assessments():
    more = _direction_assessment("MORE", 0.64, _cal(0.6123, 0.5661, 0.6500), True)
    less = _direction_assessment("LESS", 0.36, _cal(0.3877, 0.3500, 0.4339), True)
    assert more["model_qualified"] is True
    assert more["confidence_tier"] == "STANDARD"
    assert more["probability_rank_eligible"] is True
    assert less["model_qualified"] is False
    assert more["value_qualification_status"] == "NOT_ELIGIBLE_PRECALIBRATION"
    assert more["downstream_money_evaluation_allowed"] is False
    assert more["card_qualification_status"] == "NOT_EVALUATED"


def test_research_probability_survives_missing_market_but_is_not_ranked():
    row = SimpleNamespace(
        calibrated_probability=0.5923,
        calibrated_probability_lower_bound=0.5861,
        calibrated_probability_upper_bound=0.6500,
        calibration_status="PRECALIBRATION_SHRINKAGE",
        data_gaps=[],
        probability_publishable=True,
    )
    payload = _qualification_payload(
        row,
        {"status": "HOLD"},
        {"status": "HOLD"},
        {"status": "HOLD"},
    )
    assert payload["model_qualified"] is False
    assert payload["model_qualification_status"] == "MODEL_NOT_QUALIFIED"
    assert payload["probability_rank_eligible"] is False
    assert payload["value_qualification_status"] == "NOT_ELIGIBLE_MODEL_NOT_QUALIFIED"
    assert payload["card_qualification_status"] == "NOT_EVALUATED"
    assert payload["terminal_label"] == "RESEARCH_INTEREST"


def test_model_qualification_survives_missing_market_and_payout():
    row = SimpleNamespace(
        calibrated_probability=0.6223,
        calibrated_probability_lower_bound=0.5661,
        calibrated_probability_upper_bound=0.6500,
        calibration_status="PRECALIBRATION_SHRINKAGE",
        data_gaps=[],
        probability_publishable=True,
    )
    payload = _qualification_payload(
        row,
        {"status": "HOLD"},
        {"status": "HOLD"},
        {"status": "HOLD"},
    )
    assert payload["model_qualified"] is True
    assert payload["model_qualification_status"] == "MODEL_QUALIFIED"
    assert payload["probability_rank_eligible"] is True
    assert payload["value_qualification_status"] == "NOT_ELIGIBLE_PRECALIBRATION"
    assert payload["downstream_money_evaluation_allowed"] is False
    assert payload["terminal_label"] == "MODEL_QUALIFIED_HOLD"


def test_reconciliation_dimensions_are_not_presented_as_a_funnel():
    rows = [
        {
            "terminal_label": "MODEL_QUALIFIED_HOLD",
            "model_evaluated": True,
            "model_qualified": True,
            "probability_rank_eligible": True,
            "value_qualification_status": "PENDING_EXACT_PRICE",
            "result": {"prediction": {"calibrated_probability": 0.61, "calibrated_probability_lower_bound": 0.58, "calibrated_probability_upper_bound": 0.66}},
        },
        {
            "terminal_label": "MODEL_INPUTS_INSUFFICIENT",
            "verdict_class": "ACQUISITION_BLOCKED",
            "model_evaluated": False,
            "probability_rank_eligible": False,
        },
        {
            "terminal_label": "MODEL_UNAVAILABLE",
            "verdict_class": "CAPABILITY_BLOCKED",
            "model_evaluated": False,
            "probability_rank_eligible": False,
        },
    ]
    rec = _dimensioned_reconciliation(rows)
    assert rec["rows_in"] == 3
    assert rec["scoring_completed"] == 1
    assert rec["valid_probability_packages"] == 1
    assert rec["model_qualified_rows"] == 1
    assert rec["probability_rank_eligible_rows"] == 1
    assert rec["input_or_identity_failures"] == 1
    assert rec["model_capability_failures"] == 1
    assert rec["dimensions_are_orthogonal_not_a_funnel"] is True


def _install_score_engine(monkeypatch, calibrate, scored):
    import sys
    import prop_discrete_engine as engine
    from v17 import prop_response_semantics as semantics
    market = SimpleNamespace(score_discrete_prop_end_to_end=lambda **_k: scored)
    monkeypatch.setitem(sys.modules, "api_prod_market", market)
    for name in ("pick_request_runtime", "calibration_publication_api"):
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.setattr(engine, "_calibrate", calibrate)
    semantics.install_prop_response_semantics()
    return market.score_discrete_prop_end_to_end


def test_requested_side_calibration_is_reused_not_recomputed(monkeypatch):
    """Each bootstrap costs ~0.9 s in production; the scored side was run twice."""
    for direction, other_probability in (("MORE", 0.36), ("LESS", 0.64)):
        calls = []
        scored = SimpleNamespace(row=None, inference=None, calibration="SCORED_SIDE",
                                 line_probabilities=SimpleNamespace(probability_more=0.64, probability_less=0.36))
        score = _install_score_engine(monkeypatch, lambda _i, p, *_a: calls.append(p) or "OTHER_SIDE", scored)
        result = score(direction=direction, features={}, seed=7)
        other = "LESS" if direction == "MORE" else "MORE"
        assert calls == [other_probability]
        assert result.directional_calibrations == {direction: "SCORED_SIDE", other: "OTHER_SIDE"}
