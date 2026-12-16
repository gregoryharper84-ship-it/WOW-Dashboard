"""Persist MTCE empirical research candidates as inert registry rows.

Writes only into governed candidate/artifact tables with promoted=false and
active=false. Never certifies, promotes, publishes probability, or sets
can_execute=true. Eligible calibrators are out of scope here: NONE_RAW_ONLY
research must not be registered as an eligible calibrator.

Coordinates with #3067 corpus/calibrator binding producer: this helper owns
training_dataset_hash / training_code_sha on first insert (replay reads them
from the artifact row or nested payload). It does not invent
ordered_corpus_manifest_sha256 or calibrator_id — those remain #3067.
"""
from __future__ import annotations

import json
import math
import os
from hashlib import sha256
from typing import Any, Mapping

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
ARTIFACT_TABLE = "wow_basketball_team_event_model_artifacts"
ARTIFACT_FORMAT = "WOW_BASKETBALL_LOGISTIC_JSON_V1"
ARTIFACT_CHECKSUM_FIELDS = (
    "sport", "model_family", "model_artifact_version", "feature_schema_version",
    "feature_names", "intercept", "coefficients", "means", "scales",
)
EMPIRICAL_VERSION = "NBA_TEAM_EVENT_FIXED_WINDOW_EMPIRICAL_RESEARCH_V1"
EMPIRICAL_ROUTE_KEY = "NBA.TEAM_EVENT.WINNER"
ELO_VERSION = "NBA_TEAM_EVENT_ELO_CHALLENGER_FIXED_WINDOW_V1"


class EmpiricalPersistError(RuntimeError):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(payload: Any) -> str:
    return sha256(_canonical(payload).encode()).hexdigest()


def _one(result: Any) -> dict[str, Any] | None:
    data = getattr(result, "data", None) or []
    if not isinstance(data, list) or not data:
        return None
    if not isinstance(data[0], Mapping):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_ROW_INVALID")
    return dict(data[0])


def _require_sha256(value: Any, *, code: str) -> str:
    token = str(value or "").strip().lower()
    if len(token) != 64 or any(ch not in "0123456789abcdef" for ch in token):
        raise EmpiricalPersistError(code, token)
    return token


def _artifact_payload_checksum(payload: Mapping[str, Any]) -> str:
    """Recompute the exact nine-field checksum used by the NBA fitted trainer."""
    missing = [field for field in ARTIFACT_CHECKSUM_FIELDS if field not in payload]
    if missing:
        raise EmpiricalPersistError(
            "EMPIRICAL_PERSIST_ARTIFACT_IDENTITY_INCOMPLETE",
            ",".join(missing),
        )
    feature_names = payload.get("feature_names")
    coefficients = payload.get("coefficients")
    means = payload.get("means")
    scales = payload.get("scales")
    if not isinstance(feature_names, (list, tuple)) or not feature_names:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_ARTIFACT_FEATURES_INVALID")
    if any(not isinstance(name, str) or not name.strip() for name in feature_names):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_ARTIFACT_FEATURES_INVALID")
    if any(not isinstance(values, (list, tuple)) for values in (coefficients, means, scales)):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_ARTIFACT_DIMENSIONS_INVALID")
    if not (len(feature_names) == len(coefficients) == len(means) == len(scales)):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_ARTIFACT_DIMENSIONS_INVALID")
    numeric_values = [payload.get("intercept"), *coefficients, *means, *scales]
    for value in numeric_values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_ARTIFACT_NUMERIC_INVALID")
        if not math.isfinite(float(value)):
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_ARTIFACT_NUMERIC_INVALID")
    for field in ("sport", "model_family", "model_artifact_version", "feature_schema_version"):
        if not str(payload.get(field) or "").strip():
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_ARTIFACT_IDENTITY_INCOMPLETE", field)
    body = {field: payload[field] for field in ARTIFACT_CHECKSUM_FIELDS}
    try:
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, OverflowError) as exc:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_ARTIFACT_CHECKSUM_INVALID") from exc
    return sha256(encoded).hexdigest()


def _verify_artifact_payload_checksum(
    payload: Mapping[str, Any],
    expected_checksum: str,
    *,
    error_code: str,
) -> str:
    observed = _artifact_payload_checksum(payload)
    declared = _require_sha256(
        payload.get("artifact_checksum"),
        code="EMPIRICAL_PERSIST_PAYLOAD_CHECKSUM_INVALID",
    )
    if observed != expected_checksum or declared != expected_checksum:
        raise EmpiricalPersistError(error_code)
    return observed


def _verify_persisted_artifact_identity(
    row: Mapping[str, Any],
    payload: Mapping[str, Any],
    *,
    error_code: str,
) -> None:
    if (
        str(row.get("sport") or "").upper() != "NBA"
        or str(payload.get("sport") or "").upper() != "NBA"
        or str(row.get("model_family") or "") != str(payload.get("model_family") or "")
        or str(row.get("model_artifact_version") or "") != str(payload.get("model_artifact_version") or "")
        or str(row.get("feature_schema_version") or "") != str(payload.get("feature_schema_version") or "")
        or str(row.get("artifact_format") or "") != ARTIFACT_FORMAT
    ):
        raise EmpiricalPersistError(error_code)


def _require_inert_receipt(receipt: Mapping[str, Any]) -> None:
    if receipt.get("can_execute") is not False:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_CAN_EXECUTE_FORBIDDEN")
    if receipt.get("probability_publishable") not in (None, False):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_PUBLICATION_FORBIDDEN")
    if receipt.get("automatic_certification") is True or receipt.get("automatic_promotion") is True:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_AUTO_GOVERNANCE_FORBIDDEN")
    if receipt.get("prospective_certification_eligible") is True:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_PROSPECTIVE_SELF_GRANT_FORBIDDEN")


def verify_training_receipt_integrity(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Verify the training receipt before any persistence mutation.

    Rehashing after attach is not proof of input validity — this gate runs first.
    """
    _require_inert_receipt(receipt)
    route_key = str(receipt.get("route_key") or "").strip().upper()
    if route_key and route_key != EMPIRICAL_ROUTE_KEY:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_ROUTE_MISMATCH", route_key)
    status = str(receipt.get("status") or "")
    if status not in {"EMPIRICAL_CANDIDATE_TRAINED", "ELO_CHALLENGER_TRAINED"}:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_STATUS_INVALID", status)

    declared = str(receipt.get("receipt_sha256") or "").strip().lower()
    _require_sha256(declared, code="EMPIRICAL_PERSIST_RECEIPT_DIGEST_INVALID")
    # Digest must match the receipt as presented (including any prior linked
    # persistence metadata). Stripping fields and rehashing is not validation.
    body = {key: value for key, value in receipt.items() if key != "receipt_sha256"}
    observed = _sha256(body)
    if observed != declared:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_RECEIPT_DIGEST_MISMATCH")

    artifact = receipt.get("artifact")
    if not isinstance(artifact, Mapping):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_RECEIPT_INCOMPLETE")
    checksum = _require_sha256(
        artifact.get("artifact_sha256") or artifact.get("artifact_checksum"),
        code="EMPIRICAL_PERSIST_CHECKSUM_INVALID",
    )
    payload = artifact.get("artifact_payload")
    if status == "EMPIRICAL_CANDIDATE_TRAINED":
        if not isinstance(payload, Mapping) or not payload:
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_PAYLOAD_MISSING")
        version = str(artifact.get("model_artifact_version") or "").strip()
        if version != EMPIRICAL_VERSION:
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_VERSION_MISMATCH", version)
        _verify_artifact_payload_checksum(
            payload,
            checksum,
            error_code="EMPIRICAL_PERSIST_ARTIFACT_CHECKSUM_MISMATCH",
        )
        if str(artifact.get("artifact_checksum") or "").strip().lower() not in {"", checksum}:
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_PAYLOAD_CHECKSUM_MISMATCH")
        if (
            str(payload.get("sport") or "").upper() != "NBA"
            or str(payload.get("model_family") or "") != str(artifact.get("model_family") or "")
            or str(payload.get("model_artifact_version") or "") != version
            or str(payload.get("feature_schema_version") or "") != str(artifact.get("feature_schema_version") or "")
        ):
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_ARTIFACT_IDENTITY_MISMATCH")
    return {
        "status": "RECEIPT_INTEGRITY_VERIFIED",
        "receipt_sha256": declared,
        "artifact_checksum": checksum,
        "training_status": status,
        "can_execute": False,
    }


def _dataset_and_code_hashes(receipt: Mapping[str, Any]) -> tuple[str, str]:
    artifact = receipt.get("artifact") if isinstance(receipt.get("artifact"), Mapping) else {}
    evidence = receipt.get("evidence") if isinstance(receipt.get("evidence"), Mapping) else {}
    dataset = _require_sha256(
        evidence.get("dataset_hash") or artifact.get("dataset_hash"),
        code="EMPIRICAL_PERSIST_DATASET_HASH_REQUIRED",
    )
    code = _require_sha256(
        evidence.get("code_hash") or artifact.get("code_hash"),
        code="EMPIRICAL_PERSIST_CODE_HASH_REQUIRED",
    )
    return dataset, code


def _select_artifact(db: Any, *, sport: str, version: str) -> dict[str, Any] | None:
    result = (
        db.table(ARTIFACT_TABLE)
        .select(
            "artifact_id,sport,model_family,model_artifact_version,feature_schema_version,"
            "artifact_format,artifact_payload,artifact_checksum,training_row_count,"
            "train_start_date,train_end_date,holdout_row_count,promoted,active"
        )
        .eq("sport", sport)
        .eq("model_artifact_version", version)
        .limit(2)
        .execute()
    )
    data = getattr(result, "data", None) or []
    if not isinstance(data, list):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_SELECT_RESPONSE_INVALID")
    if len(data) > 1:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_VERSION_AMBIGUOUS", version)
    if not data:
        return None
    if not isinstance(data[0], Mapping):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_ROW_INVALID")
    return dict(data[0])


def _assert_inert_row(row: Mapping[str, Any], *, code: str) -> None:
    if row.get("promoted") is not False or row.get("active") is not False:
        raise EmpiricalPersistError(code)


def _payload_hashes(payload: Mapping[str, Any]) -> tuple[str, str]:
    return (
        str(payload.get("training_dataset_hash") or "").strip().lower(),
        str(payload.get("training_code_sha") or "").strip().lower(),
    )


def persist_nba_empirical_logistic_artifact(
    db: Any,
    receipt: Mapping[str, Any],
) -> dict[str, Any]:
    """Insert the fixed-window empirical logistic candidate into the basketball registry.

    Idempotent on (sport, model_artifact_version) when checksum + dataset/code hashes match.
    Does not write calibrators, certification rows, or #3067 corpus/calibrator bindings.
    """
    verify_training_receipt_integrity(receipt)
    if str(receipt.get("status") or "") != "EMPIRICAL_CANDIDATE_TRAINED":
        raise EmpiricalPersistError(
            "EMPIRICAL_PERSIST_STATUS_INVALID",
            str(receipt.get("status") or ""),
        )
    artifact = receipt["artifact"]
    evidence = receipt.get("evidence")
    if not isinstance(evidence, Mapping):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_RECEIPT_INCOMPLETE")

    version = EMPIRICAL_VERSION
    payload = dict(artifact["artifact_payload"])
    checksum = _require_sha256(
        artifact.get("artifact_sha256") or artifact.get("artifact_checksum"),
        code="EMPIRICAL_PERSIST_CHECKSUM_INVALID",
    )
    dataset_hash, code_hash = _dataset_and_code_hashes(receipt)
    # Provenance binders live beside the logistic payload without altering the
    # coefficient checksum fields the replay recomputes.
    payload["training_dataset_hash"] = dataset_hash
    payload["training_code_sha"] = code_hash
    _verify_artifact_payload_checksum(
        payload,
        checksum,
        error_code="EMPIRICAL_PERSIST_ARTIFACT_CHECKSUM_MISMATCH",
    )

    sport = "NBA"
    existing = _select_artifact(db, sport=sport, version=version)
    if existing:
        _assert_inert_row(existing, code="EMPIRICAL_PERSIST_EXISTING_NOT_INERT")
        existing_payload = existing.get("artifact_payload")
        if not isinstance(existing_payload, Mapping):
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_EXISTING_PAYLOAD_INVALID")
        existing_dataset, existing_code = _payload_hashes(existing_payload)
        if str(existing.get("artifact_checksum") or "").lower() != checksum:
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_VERSION_COLLISION", version)
        _verify_persisted_artifact_identity(
            existing,
            existing_payload,
            error_code="EMPIRICAL_PERSIST_EXISTING_ARTIFACT_IDENTITY_MISMATCH",
        )
        _verify_artifact_payload_checksum(
            existing_payload,
            checksum,
            error_code="EMPIRICAL_PERSIST_EXISTING_ARTIFACT_CHECKSUM_MISMATCH",
        )
        if existing_dataset != dataset_hash or existing_code != code_hash:
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_PROVENANCE_COLLISION", version)
        artifact_id = str(existing.get("artifact_id") or "").strip()
        if not artifact_id:
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_ARTIFACT_ID_MISSING")
        return {
            "status": "ALREADY_REGISTERED_IDENTICAL",
            "table": ARTIFACT_TABLE,
            "artifact_id": artifact_id,
            "model_artifact_version": version,
            "artifact_checksum": checksum,
            "training_dataset_hash": dataset_hash,
            "training_code_sha": code_hash,
            "calibrator_persisted": False,
            "corpus_manifest_bound": False,
            "certification_mutated": False,
            "promoted": False,
            "active": False,
            "probability_publishable": False,
            "can_execute": False,
        }

    train_start = str(
        evidence.get("train_start_date") or payload.get("train_start_date") or ""
    ).strip()
    train_end = str(
        evidence.get("train_end_date") or payload.get("train_end_date") or ""
    ).strip()
    if not train_start or not train_end:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_TRAIN_WINDOW_MISSING")

    metrics = artifact.get("metrics") if isinstance(artifact.get("metrics"), Mapping) else {}
    row = {
        "sport": sport,
        "model_family": str(artifact.get("model_family") or payload.get("model_family") or "").strip(),
        "model_artifact_version": version,
        "feature_schema_version": str(
            artifact.get("feature_schema_version") or payload.get("feature_schema_version") or ""
        ).strip(),
        "artifact_format": ARTIFACT_FORMAT,
        "artifact_payload": payload,
        "artifact_checksum": checksum,
        "training_row_count": int(metrics.get("train_n") or evidence.get("train_n") or 0),
        "train_start_date": train_start,
        "train_end_date": train_end,
        "holdout_row_count": int(metrics.get("test_n") or evidence.get("holdout_n") or 0),
        "holdout_brier": float(metrics.get("raw_brier")) if metrics.get("raw_brier") is not None else None,
        "holdout_log_loss": float(metrics.get("log_loss")) if metrics.get("log_loss") is not None else None,
        "holdout_accuracy": float(metrics.get("accuracy")) if metrics.get("accuracy") is not None else None,
        "promoted": False,
        "active": False,
    }
    if not row["model_family"] or not row["feature_schema_version"]:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_IDENTITY_INCOMPLETE")
    if row["training_row_count"] <= 0 or row["holdout_row_count"] <= 0:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_ROW_COUNTS_INVALID")

    inserted = db.table(ARTIFACT_TABLE).insert(row).execute()
    inserted_rows = getattr(inserted, "data", None)
    if not isinstance(inserted_rows, list) or len(inserted_rows) != 1 or not isinstance(inserted_rows[0], Mapping):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_INSERT_RESPONSE_INVALID")
    persisted = dict(inserted_rows[0])
    artifact_id = str(persisted.get("artifact_id") or "").strip()
    if not artifact_id:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_ARTIFACT_ID_MISSING")

    readback = _select_artifact(db, sport=sport, version=version)
    if readback is None:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_READBACK_MISSING")
    if str(readback.get("artifact_id") or "").strip() != artifact_id:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_READBACK_MISMATCH")
    if str(readback.get("artifact_checksum") or "").lower() != checksum:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_READBACK_CHECKSUM_MISMATCH")
    read_payload = readback.get("artifact_payload")
    if not isinstance(read_payload, Mapping):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_READBACK_PAYLOAD_INVALID")
    _verify_persisted_artifact_identity(
        readback,
        read_payload,
        error_code="EMPIRICAL_PERSIST_READBACK_ARTIFACT_IDENTITY_MISMATCH",
    )
    _verify_artifact_payload_checksum(
        read_payload,
        checksum,
        error_code="EMPIRICAL_PERSIST_READBACK_ARTIFACT_CHECKSUM_MISMATCH",
    )
    read_dataset, read_code = _payload_hashes(read_payload)
    if read_dataset != dataset_hash or read_code != code_hash:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_READBACK_PROVENANCE_MISMATCH")
    _assert_inert_row(readback, code="EMPIRICAL_PERSIST_READBACK_NOT_INERT")

    return {
        "status": "EMPIRICAL_ARTIFACT_REGISTERED",
        "table": ARTIFACT_TABLE,
        "artifact_id": artifact_id,
        "model_artifact_version": version,
        "artifact_checksum": checksum,
        "training_dataset_hash": dataset_hash,
        "training_code_sha": code_hash,
        "calibrator_persisted": False,
        "corpus_manifest_bound": False,
        "certification_mutated": False,
        "promoted": False,
        "active": False,
        "probability_publishable": False,
        "can_execute": False,
        "note": (
            "Eligible calibrator intentionally omitted; NONE_RAW_ONLY research is not "
            "certification-eligible. ordered_corpus_manifest_sha256/calibrator_id remain #3067."
        ),
    }


def persist_nba_elo_challenger_candidate(
    db: Any,
    receipt: Mapping[str, Any],
) -> dict[str, Any]:
    """Persist the Elo challenger as an inert D1 candidate (not basketball logistic)."""
    from v17.d1_candidate_registry import D1RegistryError, persist_candidate

    verify_training_receipt_integrity(receipt)
    if str(receipt.get("status") or "") != "ELO_CHALLENGER_TRAINED":
        raise EmpiricalPersistError(
            "ELO_PERSIST_STATUS_INVALID",
            str(receipt.get("status") or ""),
        )
    artifact = receipt["artifact"]
    evidence = receipt.get("evidence")
    if not isinstance(evidence, Mapping):
        raise EmpiricalPersistError("ELO_PERSIST_RECEIPT_INCOMPLETE")

    version = str(artifact.get("model_artifact_version") or "").strip()
    if version != ELO_VERSION:
        raise EmpiricalPersistError("ELO_PERSIST_VERSION_MISMATCH", version)
    checksum = _require_sha256(
        artifact.get("artifact_sha256") or artifact.get("artifact_checksum"),
        code="EMPIRICAL_PERSIST_CHECKSUM_INVALID",
    )
    # True code digest from the Elo module, never Git head SHA substitution.
    dataset_hash = _require_sha256(
        evidence.get("dataset_hash") or artifact.get("dataset_hash"),
        code="ELO_PERSIST_DATASET_HASH_REQUIRED",
    )
    code_hash = _require_sha256(
        evidence.get("code_hash") or artifact.get("code_hash"),
        code="ELO_PERSIST_CODE_SHA_REQUIRED",
    )
    if "research_screen_pass" not in artifact or artifact.get("research_screen_pass") is not True:
        raise EmpiricalPersistError("ELO_PERSIST_RESEARCH_SCREEN_REQUIRED")

    metrics = artifact.get("metrics") if isinstance(artifact.get("metrics"), Mapping) else {}
    candidate = {
        "sport": "NBA",
        "league": "NBA",
        "market_family": "OUTRIGHT_WINNER",
        "model_family": str(artifact.get("model_family") or "NBA_TEAM_EVENT_ELO_CHALLENGER_V1"),
        "model_artifact_version": version,
        "feature_schema_version": str(
            artifact.get("feature_schema_version") or "NBA_TEAM_EVENT_ELO_FEATURES_V1"
        ),
        "source_policy_id": "MTCE_EMPIRICAL_FIXED_WINDOW_RESEARCH",
        "training_dataset_hash": dataset_hash,
        "training_code_sha": code_hash,
        "artifact_checksum": checksum,
        "artifact_payload": dict(artifact),
        "calibrator_payload": {
            "method": "NONE_RAW_ONLY_RESEARCH",
            "note": "Elo challenger research; not an eligible calibrator",
        },
        "validation_metrics": dict(metrics),
        "training_rows": int(metrics.get("train_n") or evidence.get("train_n") or 0),
        "calibration_rows": 0,
        "test_rows": int(metrics.get("test_n") or evidence.get("holdout_n") or 0),
        "research_screen_pass": True,
        "source_review_status": "REQUIRED",
        "lifecycle_state": "CANDIDATE",
        "promoted": False,
        "active": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }
    try:
        result = persist_candidate(db, candidate)
    except D1RegistryError as exc:
        raise EmpiricalPersistError(exc.code, str(exc)) from exc
    if result.get("status") not in {"CANDIDATE_REGISTERED", "ALREADY_REGISTERED_IDENTICAL"}:
        raise EmpiricalPersistError("ELO_PERSIST_UNEXPECTED_STATUS", str(result.get("status")))
    if not result.get("candidate_id"):
        raise EmpiricalPersistError("ELO_PERSIST_CANDIDATE_ID_MISSING")
    return {
        **result,
        "training_dataset_hash": dataset_hash,
        "training_code_sha": code_hash,
        "calibrator_persisted": False,
        "certification_mutated": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def _rehash_training_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    """Keep receipt_sha256 coherent after additive persistence metadata."""
    body = {key: value for key, value in receipt.items() if key != "receipt_sha256"}
    receipt["receipt_sha256"] = _sha256(body)
    return receipt


def attach_persistence_to_training_receipt(
    receipt: Mapping[str, Any],
    *,
    db: Any | None,
) -> dict[str, Any]:
    """Verify receipt integrity, optionally persist, then attach a linked persistence receipt."""
    out = dict(receipt)
    status = str(receipt.get("status") or "")
    if db is None:
        out["persistence"] = {
            "status": "SKIPPED_NO_DB",
            "calibrator_persisted": False,
            "corpus_manifest_bound": False,
            "certification_mutated": False,
            "can_execute": False,
        }
        return _rehash_training_receipt(out)

    if status not in {"EMPIRICAL_CANDIDATE_TRAINED", "ELO_CHALLENGER_TRAINED"}:
        out["persistence"] = {
            "status": "SKIPPED_STATUS",
            "training_status": status,
            "calibrator_persisted": False,
            "certification_mutated": False,
            "can_execute": False,
        }
        return _rehash_training_receipt(out)

    try:
        integrity = verify_training_receipt_integrity(receipt)
        if status == "EMPIRICAL_CANDIDATE_TRAINED":
            persistence = persist_nba_empirical_logistic_artifact(db, receipt)
        else:
            persistence = persist_nba_elo_challenger_candidate(db, receipt)
        out["persistence"] = {
            **persistence,
            "source_receipt_sha256": integrity["receipt_sha256"],
            "source_receipt_verified": True,
        }
    except EmpiricalPersistError as exc:
        out["persistence"] = {
            "status": "HOLD",
            "code": exc.code,
            "message": str(exc),
            "calibrator_persisted": False,
            "corpus_manifest_bound": False,
            "certification_mutated": False,
            "can_execute": False,
        }
    return _rehash_training_receipt(out)


def optional_service_role_db() -> Any:
    """Build the existing env-backed service client, or raise a typed unavailable error.

    Secrets are never logged or returned; absence fails closed for --persist callers.
    """
    url = str(os.getenv("SUPABASE_URL") or "").strip()
    key = str(
        os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_SERVICE_KEY") or ""
    ).strip()
    if not url or not key:
        raise EmpiricalPersistError("SUPABASE_SERVICE_CLIENT_UNAVAILABLE")
    from supabase import create_client

    return create_client(url, key)


__all__ = [
    "ARTIFACT_FORMAT",
    "ARTIFACT_TABLE",
    "CAN_EXECUTE",
    "EMPIRICAL_ROUTE_KEY",
    "EMPIRICAL_VERSION",
    "ELO_VERSION",
    "EmpiricalPersistError",
    "PROBABILITY_PUBLISHABLE",
    "attach_persistence_to_training_receipt",
    "optional_service_role_db",
    "persist_nba_elo_challenger_candidate",
    "persist_nba_empirical_logistic_artifact",
    "verify_training_receipt_integrity",
]
