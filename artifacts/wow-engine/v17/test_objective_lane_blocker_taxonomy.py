from types import SimpleNamespace

from api_prod_market import _probability_qualification
from v17.prop_response_semantics import _qualification_payload


def _row():
    return SimpleNamespace(
        calibrated_probability=0.6223,
        calibrated_probability_lower_bound=0.5661,
        calibrated_probability_upper_bound=0.6500,
        calibration_status="PRECALIBRATION_SHRINKAGE",
        data_gaps=[],
        probability_publishable=True,
    )


def _money_and_settlement_hold():
    return (
        {"status": "HOLD", "money_lane_status": "PAYOUT_UNRESOLVED", "can_execute": False},
        {"status": "HOLD", "blocker": "SETTLEMENT_RULE_UNRESOLVED", "can_execute": False},
    )


def test_exact_market_identity_failure_is_not_generic_missing_data():
    money_lane, settlement_lane = _money_and_settlement_hold()
    market_lane = {
        "status": "HOLD",
        "quality": "NO_QUALIFYING_MARKET",
        "candidate_audit_blocker": "WOW_HOLD_MARKET_IDENTITY_MISMATCH",
        "blocks_model_probability": False,
        "can_execute": False,
    }
    payload = _probability_qualification(
        _row(), market_lane, money_lane, settlement_lane
    )
    assert "EXACT_MARKET_IDENTITY_UNAVAILABLE" in payload["blockers"]
    assert "MARKET_DATA_UNAVAILABLE" not in payload["blockers"]
    assert "WOW_HOLD_MARKET_IDENTITY_MISMATCH" in payload["stage_blockers"]
    assert "EXACT_MARKET_IDENTITY_UNAVAILABLE" in payload["stage_blockers"]
    assert payload["terminal_label"] == "MODEL_QUALIFIED_HOLD"
    assert payload["verdict_class"] == "MARKET_BLOCKED"
    assert payload["can_execute"] is False


def test_wolfram_ledger_write_unproven_is_preserved_distinct_from_missing_data():
    money_lane, settlement_lane = _money_and_settlement_hold()
    market_lane = {
        "status": "HOLD",
        "quality": "EXACT_TWO_WAY_NO_VIG",
        "candidate_audit_blocker": "WOLFRAM_LEDGER_WRITE_UNPROVEN",
        "arithmetic_verified": False,
        "blocks_model_probability": False,
        "can_execute": False,
    }
    payload = _probability_qualification(
        _row(), market_lane, money_lane, settlement_lane
    )
    assert "WOLFRAM_LEDGER_WRITE_UNPROVEN" in payload["blockers"]
    assert "MARKET_DATA_UNAVAILABLE" not in payload["blockers"]
    assert "WOLFRAM_LEDGER_WRITE_UNPROVEN" in payload["stage_blockers"]
    assert payload["terminal_label"] == "MODEL_QUALIFIED_HOLD"
    assert payload["verdict_class"] == "MARKET_BLOCKED"


def test_genuine_missing_market_data_keeps_market_data_unavailable():
    money_lane, settlement_lane = _money_and_settlement_hold()
    market_lane = {
        "status": "HOLD",
        "quality": "NO_QUALIFYING_MARKET",
        "market_prior_available": False,
        "blocks_model_probability": False,
        "can_execute": False,
    }
    payload = _probability_qualification(
        _row(), market_lane, money_lane, settlement_lane
    )
    assert "MARKET_DATA_UNAVAILABLE" in payload["blockers"]
    assert "NO_QUALIFYING_MARKET" in payload["stage_blockers"]
    assert payload["verdict_class"] == "MARKET_BLOCKED"
    assert payload["terminal_label"] == "MODEL_QUALIFIED_HOLD"


def test_market_failure_preserves_sporting_probability_and_calibrated_bound():
    row = _row()
    before = (
        row.calibrated_probability,
        row.calibrated_probability_lower_bound,
        row.probability_publishable,
    )
    money_lane, settlement_lane = _money_and_settlement_hold()
    _probability_qualification(
        row,
        {"status": "HOLD", "candidate_audit_blocker": "WOW_HOLD_MARKET_IDENTITY_MISMATCH"},
        money_lane,
        settlement_lane,
    )
    assert (
        row.calibrated_probability,
        row.calibrated_probability_lower_bound,
        row.probability_publishable,
    ) == before


def test_prop_response_semantics_preserves_native_market_blockers():
    money_lane, settlement_lane = _money_and_settlement_hold()
    payload = _qualification_payload(
        _row(),
        {
            "status": "HOLD",
            "candidate_audit_blocker": "WOW_HOLD_MARKET_IDENTITY_MISMATCH",
        },
        money_lane,
        settlement_lane,
    )
    assert "EXACT_MARKET_IDENTITY_UNAVAILABLE" in payload["blockers"]
    assert "MARKET_DATA_UNAVAILABLE" not in payload["blockers"]
    assert "WOW_HOLD_MARKET_IDENTITY_MISMATCH" in payload["stage_blockers"]
    assert payload["terminal_label"] == "MODEL_QUALIFIED_HOLD"
    assert payload["verdict_class"] == "MARKET_BLOCKED"


def test_prop_response_semantics_preserves_wolfram_ledger_blocker():
    money_lane, settlement_lane = _money_and_settlement_hold()
    payload = _qualification_payload(
        _row(),
        {
            "status": "HOLD",
            "candidate_audit_blocker": "WOLFRAM_LEDGER_WRITE_UNPROVEN",
        },
        money_lane,
        settlement_lane,
    )
    assert "WOLFRAM_LEDGER_WRITE_UNPROVEN" in payload["blockers"]
    assert "MARKET_DATA_UNAVAILABLE" not in payload["blockers"]
    assert payload["verdict_class"] == "MARKET_BLOCKED"
    assert payload["terminal_label"] == "MODEL_QUALIFIED_HOLD"
