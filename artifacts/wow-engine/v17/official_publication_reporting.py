"""Fail-closed official publication reporting for V17 prop surfaces.

Sporting-package completeness and official publication are separate facts.
A completed Phase-A prop score may still carry ``probability_publishable=True``
because qualification treats that flag as a complete sporting package. Official
publication is allowed only when governed proof is explicit:

* ``can_execute`` is false
* ``governed_publishable`` is true
* ``official_publication_allowed`` is true
* the native terminal is ``FINAL_APPROVED``
* the fitted artifact flag is not false

Missing proof fails closed. This module never scores, never mutates a sporting
probability, never upgrades a terminal, and never authorizes execution.
"""
from __future__ import annotations

from typing import Any, Mapping

CAN_EXECUTE = False


def _terminal_label(payload: Mapping[str, Any]) -> str:
    qualification = payload.get("probability_qualification")
    if not isinstance(qualification, Mapping):
        qualification = {}
    return str(
        payload.get("terminal_label")
        or qualification.get("terminal_label")
        or payload.get("code")
        or ""
    ).strip().upper()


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
    if payload.get("artifact_probability_publishable") is False:
        return False
    return bool(
        payload.get("governed_publishable") is True
        and payload.get("official_publication_allowed") is True
        and payload.get("probability_publishable") is True
        and _terminal_label(payload) == "FINAL_APPROVED"
    )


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
