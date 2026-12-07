"""Persist MTCE empirical research candidates as inert registry rows.

Writes only into governed candidate/artifact tables with promoted=false and
active=false. Never certifies, promotes, publishes probability, or sets
can_execute=true. Eligible calibrators are out of scope here: NONE_RAW_ONLY
research must not be registered as an eligible calibrator.
"""
from __future__ import annotations

from typing import Any, Mapping

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
ARTIFACT_TABLE = "wow_basketball_team_event_model_artifacts"
ARTIFACT_FORMAT = "WOW_BASKETBALL_LOGISTIC_JSON_V1"
EMPIRICAL_VERSION = "NBA_TEAM_EVENT_FIXED_WINDOW_EMPIRICAL_RESEARCH_V1"


class EmpiricalPersistError(RuntimeError):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def _one(result: Any) -> dict[str, Any] | None:
    data = getattr(result, "data", None) or []
    return dict(data[0]) if data else None


def _require_inert_receipt(receipt: Mapping[str, Any]) -> None:
    if receipt.get("can_execute") is not False:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_CAN_EXECUTE_FORBIDDEN")
    if receipt.get("probability_publishable") not in (None, False):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_PUBLICATION_FORBIDDEN")
    if receipt.get("automatic_certification") is True or receipt.get("automatic_promotion") is True:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_AUTO_GOVERNANCE_FORBIDDEN")
    if receipt.get("prospective_certification_eligible") is True:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_PROSPECTIVE_SELF_GRANT_FORBIDDEN")


def _sha256_hex(value: Any) -> str:
    token = str(value or "").strip().lower()
    if len(token) != 64 or any(ch not in "0123456789abcdef" for ch in token):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_CHECKSUM_INVALID", token)
    return token


def persist_nba_empirical_logistic_artifact(
    db: Any,
    receipt: Mapping[str, Any],
) -> dict[str, Any]:
    """Insert the fixed-window empirical logistic candidate into the basketball registry.

    Idempotent on (sport, model_artifact_version) when the checksum matches.
    Does not write calibrators, certification rows, or promotion flags.
    """
    _require_inert_receipt(receipt)
    if str(receipt.get("status") or "") != "EMPIRICAL_CANDIDATE_TRAINED":
        raise EmpiricalPersistError(
            "EMPIRICAL_PERSIST_STATUS_INVALID",
            str(receipt.get("status") or ""),
        )
    artifact = receipt.get("artifact")
    evidence = receipt.get("evidence")
    if not isinstance(artifact, Mapping) or not isinstance(evidence, Mapping):
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_RECEIPT_INCOMPLETE")

    version = str(artifact.get("model_artifact_version") or "").strip()
    if version != EMPIRICAL_VERSION:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_VERSION_MISMATCH", version)

    payload = artifact.get("artifact_payload")
    if not isinstance(payload, Mapping) or not payload:
        raise EmpiricalPersistError("EMPIRICAL_PERSIST_PAYLOAD_MISSING")

    checksum = _sha256_hex(artifact.get("artifact_sha256") or artifact.get("artifact_checksum"))
    sport = "NBA"
    existing = _one(
        db.table(ARTIFACT_TABLE)
        .select("artifact_id,artifact_checksum,promoted,active")
        .eq("sport", sport)
        .eq("model_artifact_version", version)
        .limit(1)
        .execute()
    )
    if existing:
        if str(existing.get("artifact_checksum") or "").lower() != checksum:
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_VERSION_COLLISION", version)
        if existing.get("promoted") is not False or existing.get("active") is not False:
            raise EmpiricalPersistError("EMPIRICAL_PERSIST_EXISTING_NOT_INERT", version)
        return {
            "status": "ALREADY_REGISTERED_IDENTICAL",
            "table": ARTIFACT_TABLE,
            "artifact_id": existing.get("artifact_id"),
            "model_artifact_version": version,
            "artifact_checksum": checksum,
            "calibrator_persisted": False,
            "certification_mutated": False,
            "promoted": False,
            "active": False,
            "probability_publishable": False,
            "can_execute": False,
        }

    train_start = str(
        evidence.get("train_start_date")
        or payload.get("train_start_date")
        or ""
    ).strip()
    train_end = str(
        evidence.get("train_end_date")
        or payload.get("train_end_date")
        or ""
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
        "artifact_payload": dict(payload),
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
    persisted = _one(inserted) or {}
    return {
        "status": "EMPIRICAL_ARTIFACT_REGISTERED",
        "table": ARTIFACT_TABLE,
        "artifact_id": persisted.get("artifact_id"),
        "model_artifact_version": version,
        "artifact_checksum": checksum,
        "calibrator_persisted": False,
        "certification_mutated": False,
        "promoted": False,
        "active": False,
        "probability_publishable": False,
        "can_execute": False,
        "note": "Eligible calibrator intentionally omitted; NONE_RAW_ONLY research is not certification-eligible",
    }


def persist_nba_elo_challenger_candidate(
    db: Any,
    receipt: Mapping[str, Any],
) -> dict[str, Any]:
    """Persist the Elo challenger as an inert D1 candidate (not basketball logistic)."""
    from v17.d1_candidate_registry import D1RegistryError, persist_candidate

    _require_inert_receipt(receipt)
    if str(receipt.get("status") or "") != "ELO_CHALLENGER_TRAINED":
        raise EmpiricalPersistError(
            "ELO_PERSIST_STATUS_INVALID",
            str(receipt.get("status") or ""),
        )
    artifact = receipt.get("artifact")
    evidence = receipt.get("evidence")
    if not isinstance(artifact, Mapping) or not isinstance(evidence, Mapping):
        raise EmpiricalPersistError("ELO_PERSIST_RECEIPT_INCOMPLETE")

    version = str(artifact.get("model_artifact_version") or "").strip()
    checksum = _sha256_hex(artifact.get("artifact_sha256") or artifact.get("artifact_checksum"))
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
        "training_dataset_hash": str(
            evidence.get("dataset_hash") or artifact.get("dataset_hash") or ""
        ).strip().lower(),
        "training_code_sha": str(
            evidence.get("code_hash") or receipt.get("source_head_sha") or ""
        ).strip().lower(),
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
        "research_screen_pass": bool(artifact.get("research_screen_pass", True)),
        "source_review_status": "REQUIRED",
        "lifecycle_state": "CANDIDATE",
        "promoted": False,
        "active": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }
    if len(candidate["training_dataset_hash"]) != 64:
        # Allow source_head binding when dataset hash absent on elo research receipts.
        if len(str(artifact.get("dataset_hash") or "").strip()) == 64:
            candidate["training_dataset_hash"] = str(artifact.get("dataset_hash")).strip().lower()
        else:
            raise EmpiricalPersistError("ELO_PERSIST_DATASET_HASH_REQUIRED")
    if not (7 <= len(candidate["training_code_sha"]) <= 64):
        raise EmpiricalPersistError("ELO_PERSIST_CODE_SHA_REQUIRED")
    try:
        result = persist_candidate(db, candidate)
    except D1RegistryError as exc:
        raise EmpiricalPersistError(exc.code, str(exc)) from exc
    return {
        **result,
        "calibrator_persisted": False,
        "certification_mutated": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def _rehash_training_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    """Keep receipt_sha256 coherent after additive persistence metadata."""
    import json
    from hashlib import sha256

    body = {key: value for key, value in receipt.items() if key != "receipt_sha256"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    receipt["receipt_sha256"] = sha256(canonical.encode()).hexdigest()
    return receipt


def attach_persistence_to_training_receipt(
    receipt: Mapping[str, Any],
    *,
    db: Any | None,
) -> dict[str, Any]:
    """Optionally persist trained empirical/Elo receipts when a DB handle is supplied."""
    out = dict(receipt)
    if db is None:
        out["persistence"] = {
            "status": "SKIPPED_NO_DB",
            "calibrator_persisted": False,
            "certification_mutated": False,
            "can_execute": False,
        }
        return _rehash_training_receipt(out)
    status = str(receipt.get("status") or "")
    try:
        if status == "EMPIRICAL_CANDIDATE_TRAINED":
            out["persistence"] = persist_nba_empirical_logistic_artifact(db, receipt)
        elif status == "ELO_CHALLENGER_TRAINED":
            out["persistence"] = persist_nba_elo_challenger_candidate(db, receipt)
        else:
            out["persistence"] = {
                "status": "SKIPPED_STATUS",
                "training_status": status,
                "calibrator_persisted": False,
                "certification_mutated": False,
                "can_execute": False,
            }
    except EmpiricalPersistError as exc:
        out["persistence"] = {
            "status": "HOLD",
            "code": exc.code,
            "message": str(exc),
            "calibrator_persisted": False,
            "certification_mutated": False,
            "can_execute": False,
        }
    return _rehash_training_receipt(out)


__all__ = [
    "ARTIFACT_FORMAT",
    "ARTIFACT_TABLE",
    "CAN_EXECUTE",
    "EMPIRICAL_VERSION",
    "EmpiricalPersistError",
    "PROBABILITY_PUBLISHABLE",
    "attach_persistence_to_training_receipt",
    "persist_nba_elo_challenger_candidate",
    "persist_nba_empirical_logistic_artifact",
]
