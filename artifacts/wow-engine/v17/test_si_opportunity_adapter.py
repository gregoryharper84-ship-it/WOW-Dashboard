"""WOW-SI-20261130: SI-A adapter only blocks when SI-shaped inputs are present."""
from v17.si_opportunity_adapter import (
    CAN_EXECUTE,
    extract_si_opportunity_payload,
    si_opportunity_research_blockers,
)
from v17.slip_research_preflight import _opportunity_blockers
from datetime import datetime, timezone


def test_incumbent_opportunity_evidence_without_si_keys_is_unchanged():
    leg = {
        "sport": "NBA",
        "official_event_id": "e1",
        "official_player_id": "p1",
        "stat_type": "POINTS",
        "opportunity_evidence": {
            "sport": "NBA",
            "official_event_id": "e1",
            "official_player_id": "p1",
            "stat_type": "POINTS",
            "source_receipt_id": "r1",
            "lineup_scenario_source_id": "lu",
            "role_source_id": "role",
            "observed_at_utc": "2026-11-19T23:55:00Z",
            "availability": "ACTIVE_CONFIRMED",
            "forecast_method": "ROLE_CONDITIONAL_MINUTES_ATTEMPTS",
            "opportunity_unit": "FGA",
            "expected_opportunities": 16.0,
            "opportunity_p10": 9.0,
            "opportunity_p90": 24.0,
        },
    }
    assert extract_si_opportunity_payload(leg) is None
    assert si_opportunity_research_blockers(leg) == []
    as_of = datetime(2026, 11, 19, 23, 58, tzinfo=timezone.utc)
    start = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
    assert _opportunity_blockers(leg, as_of, start) == []
    assert CAN_EXECUTE is False


def test_partial_si_opportunity_inputs_fail_closed():
    leg = {
        "si_opportunity_inputs": {
            "role_state": {"value": "STARTER", "source_digest": "sha256:role"},
        }
    }
    blockers = si_opportunity_research_blockers(leg)
    assert "MODEL_INPUTS_INSUFFICIENT" in blockers
    assert any(b.startswith("SI_OPPORTUNITY_MISSING:") for b in blockers)
