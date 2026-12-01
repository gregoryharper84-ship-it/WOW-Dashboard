"""WOW-SI-20261130 SI-A: true-zero vs missing opportunity inputs."""
from v17.si_opportunity_contract import (
    CAN_EXECUTE,
    MODEL_INPUTS_INSUFFICIENT,
    OPPORTUNITY_INPUTS_READY,
    REQUIRED_FIELDS,
    assess_opportunity_inputs,
)


def _ready_payload(**overrides):
    base = {
        "role_state": {"value": "STARTER", "source_digest": "role-digest"},
        "expected_minutes_or_workload": {"value": 28.0, "source_digest": "minutes-digest"},
        "lineup_state": {"value": {"confirmed": True}, "source_digest": "lineup-digest"},
        "teammate_displacement": {"value": 0.0, "is_genuine_zero": True, "source_digest": "disp-digest"},
    }
    base.update(overrides)
    return base


def test_required_fields_are_sport_agnostic_opportunity_axes():
    assert REQUIRED_FIELDS == (
        "role_state",
        "expected_minutes_or_workload",
        "lineup_state",
        "teammate_displacement",
    )
    assert CAN_EXECUTE is False


def test_complete_inputs_including_genuine_zero_are_ready():
    result = assess_opportunity_inputs(_ready_payload())
    assert result.status == OPPORTUNITY_INPUTS_READY
    assert result.missing_fields == ()
    assert result.can_execute is False
    displacement = next(f for f in result.fields if f.name == "teammate_displacement")
    assert displacement.present is True
    assert displacement.is_genuine_zero is True
    assert displacement.value == 0.0


def test_null_without_genuine_zero_flag_is_model_inputs_insufficient():
    payload = _ready_payload(
        expected_minutes_or_workload={"value": None, "source_digest": "minutes-digest"},
    )
    result = assess_opportunity_inputs(payload)
    assert result.status == MODEL_INPUTS_INSUFFICIENT
    assert result.missing_fields == ("expected_minutes_or_workload",)
    assert result.can_execute is False


def test_genuine_zero_minutes_are_admissible():
    payload = _ready_payload(
        expected_minutes_or_workload={
            "value": None,
            "is_genuine_zero": True,
            "source_digest": "dnp-digest",
        },
    )
    result = assess_opportunity_inputs(payload)
    assert result.status == OPPORTUNITY_INPUTS_READY
    minutes = next(f for f in result.fields if f.name == "expected_minutes_or_workload")
    assert minutes.present is True
    assert minutes.is_genuine_zero is True
    assert minutes.value == 0


def test_omitted_field_fails_closed():
    payload = _ready_payload()
    del payload["lineup_state"]
    result = assess_opportunity_inputs(payload)
    assert result.status == MODEL_INPUTS_INSUFFICIENT
    assert "lineup_state" in result.missing_fields


def test_blank_source_digest_fails_closed():
    payload = _ready_payload(role_state={"value": "BENCH", "source_digest": "   "})
    result = assess_opportunity_inputs(payload)
    assert result.status == MODEL_INPUTS_INSUFFICIENT
    assert result.missing_fields == ("role_state",)


def test_none_payload_reports_all_required_missing():
    result = assess_opportunity_inputs(None)
    assert result.status == MODEL_INPUTS_INSUFFICIENT
    assert result.missing_fields == REQUIRED_FIELDS
    assert result.as_dict()["can_execute"] is False
