"""Identity receipt tests for NHL D1 candidate maintenance (#1952)."""
from __future__ import annotations

import hashlib
import json
import logging

import pytest

import v17.nhl_model_maintenance as maintenance
from test_v17_nhl_model_maintenance import FakeDB, fake_package

RECEIPT_KEYS = {
    "receipt_version", "status", "package_status", "candidate_registration_reused",
    "candidate_id", "sport", "league", "market_family", "model_family",
    "model_artifact_version", "submitted_model_artifact_version",
    "training_dataset_hash", "artifact_checksum", "submitted_artifact_checksum",
    "training_code_sha", "submitted_training_code_sha", "source_policy_id",
    "source_review_status", "lifecycle_state", "intended_registry",
    "probability_publishable", "can_execute", "identity_sha256",
}


def _assert_receipt_digest(receipt):
    payload = {key: value for key, value in receipt.items() if key != "identity_sha256"}
    expected = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    assert receipt["identity_sha256"] == expected


def _assert_receipt_bounds(receipt):
    assert len(json.dumps(receipt)) < 2000
    for forbidden in (
        "games", "feature_rows", "artifact_payload", "calibrator_payload", "features",
    ):
        assert forbidden not in receipt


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
    assert receipt["package_status"] == "D1_CANDIDATE_PACKAGE_PERSISTED"
    assert receipt["candidate_registration_reused"] is False
    assert receipt["candidate_id"] == result["persistence"]["candidate"]["candidate_id"] == "candidate-1"
    assert receipt["model_artifact_version"] == candidate["model_artifact_version"] == "nhl-v1"
    assert receipt["submitted_model_artifact_version"] == candidate["model_artifact_version"]
    assert receipt["training_dataset_hash"] == candidate["training_dataset_hash"]
    assert receipt["artifact_checksum"] == candidate["artifact_checksum"]
    assert receipt["submitted_artifact_checksum"] == candidate["artifact_checksum"]
    assert receipt["training_code_sha"] == candidate["training_code_sha"]
    assert receipt["submitted_training_code_sha"] == candidate["training_code_sha"]
    assert receipt["model_family"] == candidate["model_family"]
    assert receipt["intended_registry"] == "wow_d1_candidate_artifacts"
    assert receipt["lifecycle_state"] == "CANDIDATE"
    assert receipt["source_review_status"] == "REQUIRED"
    assert receipt["probability_publishable"] is False
    assert receipt["can_execute"] is False
    _assert_receipt_digest(receipt)
    _assert_receipt_bounds(receipt)

    bound = result["persistence"]["candidate"]
    for field in (
        "candidate_id", "model_artifact_version", "submitted_model_artifact_version",
        "training_dataset_hash", "artifact_checksum", "training_code_sha",
        "source_policy_id", "source_review_status", "intended_registry", "lifecycle_state",
    ):
        assert bound[field] == receipt[field]
    assert bound["can_execute"] is False
    assert bound["probability_publishable"] is False

    assert result["candidate_id"] == "candidate-1"
    assert result["model_artifact_version"] == "nhl-v1"
    assert result["submitted_model_artifact_version"] == "nhl-v1"
    assert result["candidate_registration_status"] == "CANDIDATE_REGISTERED"
    assert result["candidate_registration_reused"] is False
    assert result["source_review_status"] == "REQUIRED"
    assert result["can_execute"] is False

    messages = [record.getMessage() for record in caplog.records]
    assert any(
        message.startswith("WOW_NHL_CANDIDATE_IDENTITY ")
        and receipt["candidate_id"] in message
        and receipt["training_dataset_hash"] in message
        for message in messages
    )


def test_equivalent_reuse_receipt_binds_stored_row_and_reports_refit_separately(monkeypatch):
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
    _assert_receipt_bounds(reused)
    assert first_receipt["status"] == "CANDIDATE_REGISTERED"
    assert reused["status"] == "ALREADY_REGISTERED_EQUIVALENT"
    assert reused["candidate_registration_reused"] is True
    assert reused["candidate_id"] == first_receipt["candidate_id"]
    assert reused["model_artifact_version"] == f"NHL-{'e' * 12}"
    assert reused["submitted_model_artifact_version"] == f"NHL-{'f' * 12}"
    assert reused["training_dataset_hash"] == first_receipt["training_dataset_hash"]
    assert reused["artifact_checksum"] == first_receipt["artifact_checksum"]
    assert reused["submitted_artifact_checksum"] == first_receipt["artifact_checksum"]
    # Stored provenance is the first fit; the refit provenance is reported separately.
    assert reused["training_code_sha"] == "e" * 40
    assert reused["submitted_training_code_sha"] == "f" * 40
    assert reused["intended_registry"] == "wow_d1_candidate_artifacts"
    assert reused["probability_publishable"] is False
    assert reused["can_execute"] is False

    assert second["candidate_id"] == first["candidate_id"] == "candidate-1"
    assert second["model_artifact_version"] == first["model_artifact_version"] == f"NHL-{'e' * 12}"
    assert second["submitted_model_artifact_version"] == f"NHL-{'f' * 12}"
    assert second["candidate_registration_status"] == "ALREADY_REGISTERED_EQUIVALENT"
    assert second["candidate_registration_reused"] is True

    bound = second["persistence"]["candidate"]
    for field in (
        "candidate_id", "model_artifact_version", "submitted_model_artifact_version",
        "training_dataset_hash", "artifact_checksum", "training_code_sha",
        "source_policy_id", "source_review_status", "intended_registry",
    ):
        assert bound[field] == reused[field]


def test_identical_reregistration_reports_identical_status_and_stored_identity(monkeypatch):
    monkeypatch.setattr(maintenance, "build_candidate", lambda years, **kwargs: fake_package())
    db = FakeDB()
    first = maintenance.run_nhl_model_maintenance(
        db, start_years=(2021,), training_code_sha="f" * 40
    )
    second = maintenance.run_nhl_model_maintenance(
        db, start_years=(2021,), training_code_sha="f" * 40
    )

    assert len(db.rows["wow_d1_candidate_artifacts"]) == 1
    assert first["candidate_registration_status"] == "CANDIDATE_REGISTERED"
    assert second["candidate_registration_status"] == "ALREADY_REGISTERED_IDENTICAL"
    assert second["candidate_registration_reused"] is True
    receipt = second["candidate_identity_receipt"]
    assert receipt["status"] == "ALREADY_REGISTERED_IDENTICAL"
    assert receipt["model_artifact_version"] == receipt["submitted_model_artifact_version"] == "nhl-v1"
    assert receipt["artifact_checksum"] == receipt["submitted_artifact_checksum"]
    assert second["model_artifact_version"] == second["submitted_model_artifact_version"] == "nhl-v1"
    assert second["candidate_id"] == first["candidate_id"]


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
    assert result["code"] == "NHL_CANDIDATE_PERSISTENCE_FAILED"
    assert result["blocked_stage"] == "CANDIDATE_PERSISTENCE"
    assert "candidate_identity_receipt" not in result
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_identity_receipt_rejects_non_candidate_lifecycle(monkeypatch):
    def persist(db, package):
        db.table("wow_d1_candidate_artifacts").insert({
            "candidate_id": "candidate-1", "model_artifact_version": "nhl-v1",
            "lifecycle_state": "CHAMPION",
        }).execute()
        return {
            "status": "D1_CANDIDATE_PACKAGE_PERSISTED",
            "candidate": {
                "status": "CANDIDATE_REGISTERED",
                "candidate_id": "candidate-1",
                "model_artifact_version": "nhl-v1",
                "lifecycle_state": "CHAMPION",
            },
        }

    monkeypatch.setattr(maintenance, "build_candidate", lambda years, **kwargs: fake_package())
    monkeypatch.setattr(maintenance, "persist_candidate_package_bulk", persist)
    result = maintenance.run_nhl_model_maintenance(
        FakeDB(), start_years=(2021,), training_code_sha="f" * 40
    )
    assert result["status"] == "BLOCKED"
    assert result["code"] == "NHL_CANDIDATE_PERSISTENCE_FAILED"
    assert "candidate_identity_receipt" not in result
    assert result["can_execute"] is False


def _persisted_with_candidate(candidate_result):
    return {
        "status": "D1_CANDIDATE_PACKAGE_PERSISTED",
        "candidate": candidate_result,
    }


INVALID_PERSISTENCE_CASES = [
    ("unknown_registration_status", _persisted_with_candidate({
        "status": "TOTALLY_MADE_UP", "candidate_id": "candidate-1",
        "model_artifact_version": "nhl-v1", "lifecycle_state": "CANDIDATE",
    })),
    ("wrong_package_status", {
        "status": "FAILED", "candidate": {
            "status": "CANDIDATE_REGISTERED", "candidate_id": "candidate-1",
            "model_artifact_version": "nhl-v1", "lifecycle_state": "CANDIDATE",
        },
    }),
    ("registered_version_mismatch", _persisted_with_candidate({
        "status": "CANDIDATE_REGISTERED", "candidate_id": "candidate-1",
        "model_artifact_version": "OTHER-STORED", "lifecycle_state": "CANDIDATE",
    })),
    ("missing_lifecycle", _persisted_with_candidate({
        "status": "CANDIDATE_REGISTERED", "candidate_id": "candidate-1",
        "model_artifact_version": "nhl-v1",
    })),
    ("non_mapping_persistence", None),
    ("missing_candidate", {"status": "D1_CANDIDATE_PACKAGE_PERSISTED"}),
]


@pytest.mark.parametrize(
    "persisted",
    [case for _, case in INVALID_PERSISTENCE_CASES],
    ids=[name for name, _ in INVALID_PERSISTENCE_CASES],
)
def test_identity_receipt_rejects_inconsistent_persistence_identity(monkeypatch, persisted):
    monkeypatch.setattr(maintenance, "build_candidate", lambda years, **kwargs: fake_package())
    monkeypatch.setattr(maintenance, "persist_candidate_package_bulk", lambda db, package: persisted)
    result = maintenance.run_nhl_model_maintenance(
        FakeDB(), start_years=(2021,), training_code_sha="f" * 40
    )
    assert result["status"] == "BLOCKED"
    assert result["code"] == "NHL_CANDIDATE_PERSISTENCE_FAILED"
    assert result["blocked_stage"] == "CANDIDATE_PERSISTENCE"
    assert "candidate_identity_receipt" not in result
    assert result["probability_publishable"] is False
    assert result["can_execute"] is False


def test_identity_receipt_rejects_stored_row_identity_mismatch(monkeypatch):
    def persist(db, package):
        db.table("wow_d1_candidate_artifacts").insert({
            "candidate_id": "candidate-1",
            "model_artifact_version": "nhl-v1",
            "sport": "NHL", "league": "NHL", "market_family": "OUTRIGHT_WINNER",
            "model_family": package["candidate"]["model_family"],
            "training_dataset_hash": package["candidate"]["training_dataset_hash"],
            "artifact_checksum": "0" * 64,
            "training_code_sha": package["candidate"]["training_code_sha"],
            "source_policy_id": package["candidate"]["source_policy_id"],
            "source_review_status": "REQUIRED",
            "lifecycle_state": "CANDIDATE",
        }).execute()
        return _persisted_with_candidate({
            "status": "CANDIDATE_REGISTERED",
            "candidate_id": "candidate-1",
            "model_artifact_version": "nhl-v1",
            "lifecycle_state": "CANDIDATE",
        })

    monkeypatch.setattr(maintenance, "build_candidate", lambda years, **kwargs: fake_package())
    monkeypatch.setattr(maintenance, "persist_candidate_package_bulk", persist)
    result = maintenance.run_nhl_model_maintenance(
        FakeDB(), start_years=(2021,), training_code_sha="f" * 40
    )
    assert result["status"] == "BLOCKED"
    assert result["code"] == "NHL_CANDIDATE_PERSISTENCE_FAILED"
    assert "candidate_identity_receipt" not in result


def test_identity_validation_fails_closed_before_persistence(monkeypatch):
    def build(years, **kwargs):
        package = fake_package()
        package["candidate"]["model_artifact_version"] = "x" * 5000
        return package

    def forbid_persistence(db, package):
        raise AssertionError("persistence must not run for an invalid candidate identity")

    monkeypatch.setattr(maintenance, "build_candidate", build)
    monkeypatch.setattr(maintenance, "persist_candidate_package_bulk", forbid_persistence)
    db = FakeDB()
    result = maintenance.run_nhl_model_maintenance(
        db, start_years=(2021,), training_code_sha="f" * 40
    )
    assert result["status"] == "BLOCKED"
    assert result["code"] == "NHL_CANDIDATE_PERSISTENCE_FAILED"
    assert result["blocked_stage"] == "CANDIDATE_PERSISTENCE"
    assert "candidate_identity_receipt" not in result
    assert result["can_execute"] is False
    assert db.rows == {}


def _hash_payload(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
        ).encode("utf-8")
    ).hexdigest()


def _drifted_package(drift):
    package = fake_package()
    artifact = dict(package["candidate"]["artifact_payload"])
    artifact["numeric_tolerance_fixture"] = 0.25 + drift
    package["candidate"]["artifact_payload"] = artifact
    package["candidate"]["artifact_checksum"] = _hash_payload(artifact)
    return package


def test_equivalent_reuse_with_tolerable_numeric_drift_keeps_stored_checksum_and_code(monkeypatch):
    stale = _drifted_package(0.0)
    refit = _drifted_package(1e-7)
    stale_checksum = stale["candidate"]["artifact_checksum"]
    refit_checksum = refit["candidate"]["artifact_checksum"]
    assert stale_checksum != refit_checksum
    packages = iter((stale, refit))

    def build(years, **kwargs):
        package = next(packages)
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

    assert first["status"] == second["status"] == "CANDIDATE_EVIDENCE_UPDATED"
    assert len(db.rows["wow_d1_candidate_artifacts"]) == 1
    assert db.rows["wow_d1_candidate_artifacts"][0]["artifact_checksum"] == stale_checksum
    assert second["candidate_registration_status"] == "ALREADY_REGISTERED_EQUIVALENT"
    assert second["candidate_registration_reused"] is True

    receipt = second["candidate_identity_receipt"]
    assert receipt["candidate_id"] == first["candidate_id"] == "candidate-1"
    assert receipt["model_artifact_version"] == first["candidate_identity_receipt"]["model_artifact_version"]
    assert receipt["submitted_model_artifact_version"] == f"NHL-{'f' * 12}"
    # Numeric drift stays within registry equivalence tolerance, so the refit
    # checksum differs; the stored row identity must remain authoritative.
    assert receipt["artifact_checksum"] == stale_checksum
    assert receipt["submitted_artifact_checksum"] == refit_checksum
    assert receipt["artifact_checksum"] != receipt["submitted_artifact_checksum"]
    assert receipt["training_code_sha"] == "e" * 40
    assert receipt["submitted_training_code_sha"] == "f" * 40
    assert second["persistence"]["candidate"]["artifact_checksum"] == stale_checksum
    assert second["persistence"]["candidate"]["training_code_sha"] == "e" * 40
    _assert_receipt_digest(receipt)
    _assert_receipt_bounds(receipt)


def test_submitted_identity_rejects_source_review_pass_before_persistence(monkeypatch):
    def build(years, **kwargs):
        package = fake_package()
        package["candidate"]["source_review_status"] = "PASS"
        return package

    def forbid_persistence(db, package):
        raise AssertionError("persistence must not run for a self-approved source review")

    monkeypatch.setattr(maintenance, "build_candidate", build)
    monkeypatch.setattr(maintenance, "persist_candidate_package_bulk", forbid_persistence)
    db = FakeDB()
    result = maintenance.run_nhl_model_maintenance(
        db, start_years=(2021,), training_code_sha="f" * 40
    )
    assert result["status"] == "BLOCKED"
    assert result["code"] == "NHL_CANDIDATE_PERSISTENCE_FAILED"
    assert result["can_execute"] is False
    assert db.rows == {}


@pytest.mark.parametrize(
    "where,bad_sha",
    [
        ("submitted", ""),
        ("submitted", "   "),
        ("submitted", "abc123"),
        ("submitted", "z" * 40),
        ("submitted", "a" * 65),
        ("stored", ""),
        ("stored", "   "),
        ("stored", "abc123"),
        ("stored", "z" * 40),
        ("stored", "a" * 65),
    ],
)
def test_identity_receipt_rejects_blank_or_malformed_training_code_sha(
    monkeypatch, where, bad_sha
):
    package = fake_package()
    db = FakeDB()
    persistence_called = False

    if where == "submitted":
        package["candidate"]["training_code_sha"] = bad_sha

        def forbid_persistence(db, package):
            nonlocal persistence_called
            persistence_called = True
            raise AssertionError("persistence must not run for invalid training_code_sha")

        monkeypatch.setattr(
            maintenance, "persist_candidate_package_bulk", forbid_persistence
        )
    else:
        def persist_with_bad_stored_sha(db, package):
            nonlocal persistence_called
            persistence_called = True
            db.table("wow_d1_candidate_artifacts").insert({
                "candidate_id": "candidate-1",
                "model_artifact_version": "nhl-v1",
                "sport": "NHL",
                "league": "NHL",
                "market_family": "OUTRIGHT_WINNER",
                "model_family": package["candidate"]["model_family"],
                "training_dataset_hash": package["candidate"]["training_dataset_hash"],
                "artifact_checksum": package["candidate"]["artifact_checksum"],
                "training_code_sha": bad_sha,
                "source_policy_id": package["candidate"]["source_policy_id"],
                "source_review_status": "REQUIRED",
                "lifecycle_state": "CANDIDATE",
            }).execute()
            return {
                "status": "D1_CANDIDATE_PACKAGE_PERSISTED",
                "candidate": {
                    "status": "CANDIDATE_REGISTERED",
                    "candidate_id": "candidate-1",
                    "model_artifact_version": "nhl-v1",
                    "lifecycle_state": "CANDIDATE",
                },
            }

        monkeypatch.setattr(
            maintenance, "persist_candidate_package_bulk", persist_with_bad_stored_sha
        )

    monkeypatch.setattr(maintenance, "build_candidate", lambda years, **kwargs: package)
    result = maintenance.run_nhl_model_maintenance(
        db, start_years=(2021,), training_code_sha="f" * 40
    )

    assert result["status"] == "BLOCKED"
    assert result["code"] == "NHL_CANDIDATE_PERSISTENCE_FAILED"
    assert result["blocked_stage"] == "CANDIDATE_PERSISTENCE"
    assert "candidate_identity_receipt" not in result
    assert result["can_execute"] is False
    assert persistence_called is (where == "stored")
