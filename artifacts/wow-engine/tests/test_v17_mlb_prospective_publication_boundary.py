"""MLB prospective probability certification is not full publication.

The live specialist may be ``PROSPECTIVE_CERTIFIED`` with ``calibrator_id``
NULL and a specialist calibration identity. Registry CHECKs keep
``probability_publishable=false``. These tests never mutate the artifact or
bind a ``wow_calibrators`` row.
"""
from pathlib import Path

from v17.mlb_event_publication_boundary import (
    CALIBRATOR_ID_UNBOUND,
    GOVERNED_CALIBRATOR_BINDING,
    PROSPECTIVE_CALIBRATION_IDENTITY,
    PROSPECTIVE_NOT_PUBLICATION,
    PROSPECTIVE_SCOPE,
    REGISTRY_NONPUBLISHING,
    classify_mlb_event_publication_boundary,
)


ROOT = Path(__file__).resolve().parents[1]
ORIGINAL = ROOT / "migrations" / "20260830_mlb_event_fitted_model_registry.sql"
PROSPECTIVE = ROOT / "migrations" / "20260831_v16_mlb_prospective_specialist_registry.sql"


INCUMBENT = {
    "artifact_id": "c547a3c5-eee6-4115-ac0a-b772b09423fd",
    "model_artifact_version": "MLB_V16_V2D_CONTEXT_SHARED_SIM_R1",
    "artifact_checksum": "6b63ba7513160a7883628a3a69e6691736e1876e311f9ef1952c481345bed11d",
    "lifecycle_state": "PROSPECTIVE_CERTIFIED",
    "calibrator_id": None,
    "specialist_calibration_identity": {
        "source_table": "wow_mlb_v2d_intercept_calibration",
        "calibration_id": "0756545d-4ef5-47b7-950a-53567f0bf9fe",
        "method": "LOGIT_INTERCEPT_POOLED_2022_2024",
    },
    "certification_id": "V16-PROSPECTIVE-20260831-MLB-EVENT-R1",
    "validation_metrics": {"certification_scope": "PROSPECTIVE_MODEL_PROBABILITY_ONLY"},
    "probability_publishable": False,
    "can_execute": False,
    "training_rows": 3330,
    "active": True,
    "promoted": True,
}


def test_prospective_migration_allows_specialist_identity_without_wow_calibrators_fk():
    original = ORIGINAL.read_text()
    prospective = PROSPECTIVE.read_text()
    assert "calibrator_id is not null" in original
    assert "specialist_calibration_identity" in prospective
    assert "calibrator_id is not null" in prospective
    assert "or (" in prospective
    assert "certification_scope','PROSPECTIVE_MODEL_PROBABILITY_ONLY'" in prospective
    assert "'probability_publishable', false" in prospective
    assert "constraint wow_mlb_event_fitted_registry_not_probability_publication check (probability_publishable = false)" in original
    live = "\n".join(line for line in prospective.splitlines() if not line.lstrip().startswith("--"))
    assert "update public.wow_calibrators" not in live.lower()
    assert "insert into public.wow_calibrators" not in live.lower()
    assert "probability_publishable=true" not in live.lower()


def test_incumbent_prospective_artifact_is_not_full_publication():
    report = classify_mlb_event_publication_boundary(INCUMBENT)
    assert report["prospective_probability_certified"] is True
    assert report["full_publication_certified"] is False
    assert report["certification_kind"] == PROSPECTIVE_SCOPE
    assert report["calibration_binding_path"] == PROSPECTIVE_CALIBRATION_IDENTITY
    assert report["calibrator_id"] is None
    assert report["specialist_calibration_id"] == "0756545d-4ef5-47b7-950a-53567f0bf9fe"
    assert report["model_probability_publishable"] is True
    assert report["probability_publishable"] is False
    assert report["terminal_ceiling"] == "MODEL_QUALIFIED_HOLD"
    assert report["artifact_mutated"] is False
    assert PROSPECTIVE_NOT_PUBLICATION in report["blockers"]
    assert CALIBRATOR_ID_UNBOUND in report["blockers"]
    assert REGISTRY_NONPUBLISHING in report["blockers"]
    assert report["can_execute"] is False


def test_governed_calibrator_id_still_does_not_flip_publication_here():
    champion = {
        **INCUMBENT,
        "lifecycle_state": "CHAMPION",
        "calibrator_id": "11111111-1111-4111-8111-111111111111",
        "validation_metrics": {"certification_scope": "FULL_PUBLICATION_CERTIFICATION"},
    }
    report = classify_mlb_event_publication_boundary(champion)
    assert report["calibration_binding_path"] == GOVERNED_CALIBRATOR_BINDING
    assert report["model_probability_publishable"] is True
    assert report["full_publication_certified"] is False
    assert report["probability_publishable"] is False
    assert report["artifact_mutated"] is False
    assert report["can_execute"] is False


def test_stored_publishable_true_is_not_accepted_as_publication_proof():
    forged = {**INCUMBENT, "probability_publishable": True}
    report = classify_mlb_event_publication_boundary(forged)
    assert report["probability_publishable"] is False
    assert "MLB_STORED_PUBLISHABLE_FLAG_IS_NOT_PUBLICATION_PROOF" in report["blockers"]


def test_prospective_runtime_keeps_full_publication_false():
    source = (ROOT / "mlb_event_prospective_runtime.py").read_text()
    assert '"governed_probability_status": "PROSPECTIVE_MODEL_ONLY" if model_available else "NOT_PRODUCED"' in source
    assert '"probability_publishable": False' in source
    assert '"can_execute": False' in source
    assert "probability_publishable\": True" not in source
