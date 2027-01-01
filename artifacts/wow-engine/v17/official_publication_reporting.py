"""Fail-closed official publication reporting for V17 prop surfaces.

Sporting-package completeness and official publication are separate facts.
A completed Phase-A prop score may still carry ``probability_publishable=True``
because qualification treats that flag as a complete sporting package. Official
publication is allowed only when every governed proof is explicit and
consistent:

* ``can_execute`` is false
* ``artifact_probability_publishable`` is true
* ``governed_publishable`` is true
* ``official_publication_allowed`` is true
* sporting ``probability_publishable`` is true
* every present terminal label is ``FINAL_APPROVED``
* ``global_terminal_authority`` is ``V17_TERMINAL_REDUCER``
* the existing backend traversal and prediction-ledger receipt are present

Missing, null, or contradictory proof fails closed. Direction reporting also
requires every supplied status field to be COMPLETED, rejects an explicit
publication denial at the row, result, or direction level, and rejects any
supplied execution flag that is not literal false.
This module never scores, never mutates a sporting probability, never upgrades
a terminal, and never authorizes execution. It does not create a new
publication authority.
"""
from __future__ import annotations

from typing import Any, Mapping

CAN_EXECUTE = False
V17_TERMINAL_REDUCER = "V17_TERMINAL_REDUCER"
FINAL_APPROVED = "FINAL_APPROVED"


def _present_terminal_labels(payload: Mapping[str, Any]) -> list[str]:
    labels: list[str] = []
    outer = payload.get("terminal_label")
    if outer is not None and str(outer).strip():
        labels.append(str(outer).strip().upper())
    qualification = payload.get("probability_qualification")
    if isinstance(qualification, Mapping):
        nested = qualification.get("terminal_label")
        if nested is not None and str(nested).strip():
            labels.append(str(nested).strip().upper())
    return labels


def _native_terminal_is_final_approved(payload: Mapping[str, Any]) -> bool:
    labels = _present_terminal_labels(payload)
    return bool(labels) and all(label == FINAL_APPROVED for label in labels)


def _authenticated_prop_receipt_present(payload: Mapping[str, Any]) -> bool:
    traversal = payload.get("backend_traversal")
    prediction = payload.get("prediction")
    return bool(
        isinstance(traversal, Mapping)
        and traversal.get("governed_model") == "PASS"
        and traversal.get("controlling_specialist") == "PASS"
        and traversal.get("exact_route_artifact") == "PASS"
        and traversal.get("prediction_ledger_write") == "PASS"
        and isinstance(prediction, Mapping)
        and str(prediction.get("prediction_id") or "").strip()
    )


def sporting_probability_publishable(payload: Any) -> bool:
    """Return the sporting-package flag without treating it as official publication."""
    if not isinstance(payload, Mapping):
        return False
    if payload.get("sporting_probability_publishable") is True:
        return True
    return payload.get("probability_publishable") is True


def official_prop_publication_allowed(payload: Any) -> bool:
    """True only when official prop publication is independently proven."""
    if not isinstance(payload, Mapping):
        return False
    if payload.get("can_execute") is not False:
        return False
    if payload.get("artifact_probability_publishable") is not True:
        return False
    if payload.get("global_terminal_authority") != V17_TERMINAL_REDUCER:
        return False
    if not _native_terminal_is_final_approved(payload):
        return False
    if not _authenticated_prop_receipt_present(payload):
        return False
    return bool(
        payload.get("governed_publishable") is True
        and payload.get("official_publication_allowed") is True
        and payload.get("probability_publishable") is True
    )


_DIRECTION_STATUS_FIELDS = ("status", "stage_status")
_DIRECTION_PUBLICATION_DENIAL_FIELDS = (
    "official_publication_allowed",
    "governed_publishable",
    "official_final_publishable",
)


def _supplied_status_values(mapping: Mapping[str, Any]) -> list[str]:
    values: list[str] = []
    for field in _DIRECTION_STATUS_FIELDS:
        if field not in mapping:
            continue
        raw = mapping.get(field)
        if raw is None:
            continue
        text = str(raw).strip()
        if text:
            values.append(text.upper())
    return values


def _direction_statuses_are_completed(outcome: Mapping[str, Any]) -> bool:
    statuses = _supplied_status_values(outcome)
    return bool(statuses) and all(status == "COMPLETED" for status in statuses)


def _explicit_publication_denied(mapping: Mapping[str, Any]) -> bool:
    return any(mapping.get(field) is False for field in _DIRECTION_PUBLICATION_DENIAL_FIELDS)


def _supplied_execution_flag_is_false(mapping: Mapping[str, Any]) -> bool:
    if "can_execute" not in mapping:
        return True
    return mapping.get("can_execute") is False


def _execution_flags_allow_official_publication(
    outcome: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> bool:
    outcome_has_flag = "can_execute" in outcome
    payload_has_flag = "can_execute" in payload
    if outcome_has_flag and outcome.get("can_execute") is not False:
        return False
    if payload_has_flag and payload.get("can_execute") is not False:
        return False
    if (
        outcome_has_flag
        and payload_has_flag
        and outcome.get("can_execute") != payload.get("can_execute")
    ):
        return False
    return True


def official_prop_direction_publication_allowed(outcome: Any) -> bool:
    """True only for a native COMPLETED direction with full official proof.

    Every supplied status field must be COMPLETED. An explicit direction-level
    publication denial, or a contradictory/true execution flag, fails closed
    even when the inner payload otherwise looks officially publishable.
    """
    if not isinstance(outcome, Mapping):
        return False
    if not _direction_statuses_are_completed(outcome):
        return False
    if _explicit_publication_denied(outcome):
        return False
    payload = outcome.get("payload") if isinstance(outcome.get("payload"), Mapping) else outcome
    if not isinstance(payload, Mapping):
        return False
    if not _execution_flags_allow_official_publication(outcome, payload):
        return False
    return official_prop_publication_allowed(payload)


def official_prop_row_publication_allowed(row: Any) -> bool:
    """Recompute official row publication from one native-completed direction proof.

    Copied row/result booleans are not proof. An explicit publication denial
    or a supplied execution flag other than literal false at the row or result
    envelope fails closed, as does a contradiction between row and result
    flags, a non-COMPLETED row, or a non-COMPLETED direction.
    """
    if not isinstance(row, Mapping):
        return False
    if row.get("row_status") != "COMPLETED":
        return False
    if not _supplied_execution_flag_is_false(row) or _explicit_publication_denied(row):
        return False
    result = row.get("result") if isinstance(row.get("result"), Mapping) else {}
    if not _supplied_execution_flag_is_false(result) or _explicit_publication_denied(result):
        return False
    row_flag = row.get("official_publication_allowed")
    result_flag = result.get("official_publication_allowed")
    if row_flag is not None and result_flag is not None and row_flag != result_flag:
        return False
    outcomes = result.get("outcomes")
    if not isinstance(outcomes, list):
        outcomes = row.get("outcomes")
    if not isinstance(outcomes, list):
        outcomes = row.get("directions")
    if not isinstance(outcomes, list):
        return False
    return any(official_prop_direction_publication_allowed(outcome) for outcome in outcomes)


def annotate_phase_a_prop_publication(
    scored: Any,
    preflight: Mapping[str, Any] | None = None,
) -> Any:
    """Attach official-publication reporting to a Phase-A sporting score.

    The original scorer remains the owner of inference, calibration, bounds,
    persistence, and the sporting ``probability_publishable`` flag. Official
    publication stays held for the exact Phase-A state that permits scoring.
    """
    if not isinstance(scored, dict):
        return scored
    preflight = preflight or {}
    annotated = dict(scored)
    annotated["sporting_probability_publishable"] = sporting_probability_publishable(scored)
    annotated["governed_publishable"] = False
    annotated["official_publication_allowed"] = False
    annotated["official_final_publishable"] = False
    if "artifact_probability_publishable" in scored:
        annotated["artifact_probability_publishable"] = scored.get(
            "artifact_probability_publishable"
        )
    annotated["official_publication_capability"] = (
        preflight.get("governed_publication_capability") or "PHASE_A_HELD"
    )
    annotated["probability_claim_status"] = (
        preflight.get("probability_claim_status") or "CALIBRATION_BLOCKED_NO_PUBLISH"
    )
    annotated["terminal_ceiling"] = preflight.get("terminal_ceiling") or "MODEL_QUALIFIED_HOLD"
    annotated["can_execute"] = False
    return annotated


def prop_publication_visibility(
    *,
    sporting_publishable: bool,
    official_publication_allowed: bool,
) -> str:
    if official_publication_allowed:
        return "OFFICIAL_QUALIFIED"
    if sporting_publishable:
        return "MODELED_HELD"
    return "BLOCKED_UNSCORED"
