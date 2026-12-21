"""Identity receipt tests for NHL D1 candidate maintenance (#1952)."""
from __future__ import annotations

import hashlib
import json
import logging

import v17.nhl_model_maintenance as maintenance
from test_v17_nhl_model_maintenance import FakeDB, fake_package

RECEIPT_KEYS = {
    "receipt_version", "status", "candidate_id", "sport", "league",
    "market_family", "model_family", "model_artifact_version",
    "fitted_model_artifact_version", "training_dataset_hash", "artifact_checksum",
    "training_code_sha", "source_policy_id", "source_review_status",
    "lifecycle_state", "intended_registry", "probability_publishable",
    "can_execute", "identity_sha256",
}


def _assert_receipt_digest(receipt):
    payload = {key: value for key, value in receipt.items() if key != "identity_sha256"}
    expected = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    assert receipt["identity_sha256"] == expected


def test_fresh_registration_binds_persistence_candidate_and_emits_identity_receipt(monkeypatch, caplog):
    package = fake_package()
    monkeypatch.setattr(maintenance, "build_candidate", lambda years, **kwargs: package)
    db = FakeDB()
    with caplog.at_level(logging.WARNING, logger="v17.nhl_model_maintenance"):
        result = maintenance.run_nhl_model_maintenance(
            db, start_years=(2021,), training_code_sha="f" * 40
        )

    candidate = package["candidate"]
    receipt = result["candidate_identity_receipt"]
    assert set(receipt) == RECEIPT_KEYS
    assert receipt["receipt_version"] == maintenance.IDENTITY_RECEIPT_VERSION
    assert receipt["status"] == "CANDIDATE_REGISTERED"
    assert receipt["candidate_id"] == result["persistence"]["candidate"]["candidate_id"] == "candidate-1"
    assert receipt["model_artifact_version"] == candidate["model_artifact_version"]
    assert receipt["fitted_model_artifact_version"] == candidate["model_artifact_version"]
    assert receipt["training_dataset_hash"] == candidate["training_dataset_hash"]
    assert receipt["artifact_checksum"] == candidate["artifact_checksum"]
    assert receipt["model_family"] == candidate["model_family"]
    assert receipt["intended_registry"] == "wow_d1_candidate_artifacts"
    assert receipt["lifecycle_state"] == "CANDIDATE"
    assert receipt["source_review_status"] == "REQUIRED"
    assert receipt["probability_publishable"] is False
    assert receipt["can_execute"] is False
    _assert_receipt_digest(receipt)

    bound = result["persistence"]["candidate"]
    for field in (
        "candidate_id", "model_artifact_version", "training_dataset_hash",
        "artifact_checksum", "intended_registry", "lifecycle_state",
    ):
        assert bound[field] == receipt[field]
    assert bound["fitted_model_artifact_version"] == candidate["model_artifact_version"]
    assert bound["can_execute"] is False
    assert bound["probability_publishable"] is False

    # The receipt is bounded and non-secret: no rows, payloads, or bins.
    assert len(json.dumps(receipt)) < 2000
    for forbidden in ("games", "feature_rows", "artifact_payload", "calibrator_payload", "features"):
        assert forbidden not in receipt
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        message.startswith("WOW_NHL_CANDIDATE_IDENTITY ")
        and receipt["candidate_id"] in message
        and receipt["training_dataset_hash"] in message
        for message in messages
    )


def test_equivalent_reuse_receipt_keeps_stored_identity_and_fitted_version(monkeypatch):
    def build(years, **kwargs):
        package = fake_package()
        sha = kwargs["training_code_sha"]
        package["candidate"].update(
            training_code_sha=sha, model_artifact_version=f"NHL-{sha[:12]}"
        )
        return package

    monkeypatch.setattr(maintenance, "build_candidate", build)
    db = FakeDB()
    first = maintenance.run_nhl_model_maintenance(
        db, start_years=(2021,), training_code_sha="e" * 40
    )
    second = maintenance.run_nhl_model_maintenance(
        db, start_years=(2021,), training_code_sha="f" * 40
    )

    assert second["status"] == "CANDIDATE_EVIDENCE_UPDATED"
    assert len(db.rows["wow_d1_candidate_artifacts"]) == 1
    assert second["persistence"]["candidate"]["status"] == "ALREADY_REGISTERED_EQUIVALENT"
    assert second["persistence"]["candidate"]["candidate_id"] == first["persistence"]["candidate"]["candidate_id"]
    assert second["persistence"]["candidate"]["model_artifact_version"] == f"NHL-{'e' * 12}"

    first_receipt = first["candidate_identity_receipt"]
    reused = second["candidate_identity_receipt"]
    assert set(reused) == RECEIPT_KEYS
    _assert_receipt_digest(reused)
    assert first_receipt["status"] == "CANDIDATE_REGISTERED"
    assert reused["status"] == "ALREADY_REGISTERED_EQUIVALENT"
    assert reused["candidate_id"] == first_receipt["candidate_id"]
    assert reused["model_artifact_version"] == f"NHL-{'e' * 12}"
    assert reused["fitted_model_artifact_version"] == f"NHL-{'f' * 12}"
    assert reused["training_dataset_hash"] == first_receipt["training_dataset_hash"]
    assert reused["artifact_checksum"] == first_receipt["artifact_checksum"]
    assert reused["intended_registry"] == "wow_d1_candidate_artifacts"
    assert reused["probability_publishable"] is False
    assert reused["can_execute"] is False
    bound = second["persistence"]["candidate"]
    assert bound["candidate_id"] == reused["candidate_id"]
    assert bound["model_artifact_version"] == reused["model_artifact_version"]
    assert bound["fitted_model_artifact_version"] == reused["fitted_model_artifact_version"]
    assert bound["training_dataset_hash"] == reused["training_dataset_hash"]
    assert bound["artifact_checksum"] == reused["artifact_checksum"]
    assert bound["intended_registry"] == "wow_d1_candidate_artifacts"


def test_identity_receipt_fails_closed_when_persistence_identity_is_incomplete(monkeypatch):
    monkeypatch.setattr(maintenance, "build_candidate", lambda years, **kwargs: fake_package())
    monkeypatch.setattr(
        maintenance,
        "persist_candidate_package_bulk",
        lambda db, package: {
            "status": "D1_CANDIDATE_PACKAGE_PERSISTED",
            "candidate": {
                "status": "CANDIDATE_REGISTERED",
                "candidate_id": "",
                "model_artifact_version": "nhl-v1",
                "lifecycle_state": "CANDIDATE",
            },
        },
    )
    result = maintenance.run_nhl_model_maintenance(
        FakeDB(), start_years=(2021,), training_code_sha="f" * 40
    )
    assert result["status"] == "BLOCKED"
    assert result["code"] == "NHL_CANDIDATE_IDENTITY_RECEIPT_INVALID"
    assert result["blocked_stage"] == "CANDIDATE_PERSISTENCE"
    assert "candidate_identity_receipt" not in result
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_identity_receipt_rejects_non_candidate_lifecycle(monkeypatch):
    monkeypatch.setattr(maintenance, "build_candidate", lambda years, **kwargs: fake_package())
    monkeypatch.setattr(
        maintenance,
        "persist_candidate_package_bulk",
        lambda db, package: {
            "status": "D1_CANDIDATE_PACKAGE_PERSISTED",
            "candidate": {
                "status": "CANDIDATE_REGISTERED",
                "candidate_id": "candidate-1",
                "model_artifact_version": "nhl-v1",
                "lifecycle_state": "CHAMPION",
            },
        },
    )
    result = maintenance.run_nhl_model_maintenance(
        FakeDB(), start_years=(2021,), training_code_sha="f" * 40
    )
    assert result["status"] == "BLOCKED"
    assert result["code"] == "NHL_CANDIDATE_IDENTITY_RECEIPT_INVALID"
    assert result["can_execute"] is False


def test_identity_validation_fails_closed_before_persistence(monkeypatch):
    import v17.nhl_candidate_preflight as preflight

    def build(years, **kwargs):
        package = fake_package()
        package["candidate"]["training_dataset_hash"] = "not-a-sha256"
        return package

    def forbid_persistence(db, package):
        raise AssertionError("persistence must not run for an invalid candidate identity")

    monkeypatch.setattr(maintenance, "build_candidate", build)
    # Bypass preflight so the maintenance identity validation seam runs directly.
    monkeypatch.setattr(
        preflight,
        "preflight_nhl_candidate_package",
        lambda package: {"status": "NHL_CANDIDATE_PREFLIGHT_READY"},
    )
    monkeypatch.setattr(maintenance, "persist_candidate_package_bulk", forbid_persistence)
    result = maintenance.run_nhl_model_maintenance(
        FakeDB(), start_years=(2021,), training_code_sha="f" * 40
    )
    assert result["status"] == "BLOCKED"
    assert result["code"] == "NHL_CANDIDATE_IDENTITY_INVALID"
    assert result["blocked_stage"] == "CANDIDATE_PERSISTENCE"
    assert "candidate_identity_receipt" not in result
    assert result["can_execute"] is False
