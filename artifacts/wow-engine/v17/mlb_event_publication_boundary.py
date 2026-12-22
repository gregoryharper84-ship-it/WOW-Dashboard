"""Read-only MLB prospective-vs-publication boundary.

``PROSPECTIVE_CERTIFIED`` plus a specialist calibration identity can support a
fitted model probability. Full publication still requires a later governed
``wow_calibrators`` binding and remains blocked while the registry CHECK keeps
``probability_publishable=false``. This module never mutates artifacts.
"""
from __future__ import annotations

from typing import Any, Mapping

CAN_EXECUTE = False
PROSPECTIVE_SCOPE = "PROSPECTIVE_MODEL_PROBABILITY_ONLY"
PUBLICATION_SCOPE = "FULL_PUBLICATION_CERTIFICATION"
PROSPECTIVE_CALIBRATION_IDENTITY = "SPECIALIST_CALIBRATION_IDENTITY"
GOVERNED_CALIBRATOR_BINDING = "WOW_CALIBRATORS_CALIBRATOR_ID"
PROSPECTIVE_NOT_PUBLICATION = "MLB_PROSPECTIVE_CERTIFICATION_IS_NOT_PUBLICATION"
CALIBRATOR_ID_UNBOUND = "MLB_GOVERNED_CALIBRATOR_ID_UNBOUND"
REGISTRY_NONPUBLISHING = "MLB_REGISTRY_PROBABILITY_PUBLISHABLE_FALSE"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def classify_mlb_event_publication_boundary(artifact: Mapping[str, Any] | None) -> dict[str, Any]:
    """Classify certification vs publication without writing or flipping flags."""
    row = dict(artifact) if isinstance(artifact, Mapping) else {}
    lifecycle = _text(row.get("lifecycle_state")).upper()
    calibrator_id = _text(row.get("calibrator_id")) or None
    identity = _mapping(row.get("specialist_calibration_identity"))
    metrics = _mapping(row.get("validation_metrics"))
    scope = _text(metrics.get("certification_scope") or row.get("certification_scope"))
    identity_present = bool(identity) and bool(_text(identity.get("calibration_id")))
    certified_lifecycle = lifecycle in {"PROSPECTIVE_CERTIFIED", "CHAMPION"}
    model_probability_eligible = (
        certified_lifecycle
        and bool(_text(row.get("certification_id")))
        and (calibrator_id is not None or identity_present)
    )
    prospective = lifecycle == "PROSPECTIVE_CERTIFIED" and model_probability_eligible
    governed_calibrator_bound = calibrator_id is not None
    # Registry CHECK currently forces this false. A true stored flag is not
    # accepted as publication proof by this classifier.
    stored_publishable = row.get("probability_publishable") is True
    blockers = [REGISTRY_NONPUBLISHING]
    if prospective and not governed_calibrator_bound:
        blockers.append(PROSPECTIVE_NOT_PUBLICATION)
        blockers.append(CALIBRATOR_ID_UNBOUND)
    if lifecycle == "CHAMPION" and not governed_calibrator_bound:
        blockers.append(CALIBRATOR_ID_UNBOUND)
    if stored_publishable:
        blockers.append("MLB_STORED_PUBLISHABLE_FLAG_IS_NOT_PUBLICATION_PROOF")

    certification_kind = None
    if prospective and scope == PROSPECTIVE_SCOPE:
        certification_kind = PROSPECTIVE_SCOPE
    elif lifecycle == "CHAMPION" and governed_calibrator_bound:
        certification_kind = PUBLICATION_SCOPE

    return {
        "status": "HOLD",
        "sport": "MLB",
        "artifact_id": row.get("artifact_id"),
        "model_artifact_version": row.get("model_artifact_version"),
        "artifact_checksum": row.get("artifact_checksum"),
        "lifecycle_state": lifecycle or None,
        "certification_id": row.get("certification_id"),
        "certification_kind": certification_kind,
        "certification_scope": scope or None,
        "prospective_probability_certified": prospective,
        "full_publication_certified": False,
        "calibration_binding_path": (
            GOVERNED_CALIBRATOR_BINDING if governed_calibrator_bound
            else PROSPECTIVE_CALIBRATION_IDENTITY if identity_present
            else None
        ),
        "calibrator_id": calibrator_id,
        "specialist_calibration_id": identity.get("calibration_id"),
        "model_probability_publishable": model_probability_eligible,
        "probability_publishable": False,
        "terminal_ceiling": "MODEL_QUALIFIED_HOLD",
        "artifact_mutated": False,
        "blockers": blockers,
        "can_execute": False,
    }


__all__ = [
    "CALIBRATOR_ID_UNBOUND",
    "CAN_EXECUTE",
    "GOVERNED_CALIBRATOR_BINDING",
    "PROSPECTIVE_CALIBRATION_IDENTITY",
    "PROSPECTIVE_NOT_PUBLICATION",
    "PROSPECTIVE_SCOPE",
    "PUBLICATION_SCOPE",
    "REGISTRY_NONPUBLISHING",
    "classify_mlb_event_publication_boundary",
]
