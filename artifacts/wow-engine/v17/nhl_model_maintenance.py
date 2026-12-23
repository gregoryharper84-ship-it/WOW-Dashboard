"""Governed NHL historical-reconstruction -> D1 candidate maintenance.

This route may acquire official settled NHL results, reconstruct strictly prior-game
features, fit a research CANDIDATE, and persist immutable candidate evidence. It
cannot certify, promote, activate, publish, rank, or execute a wager.

Maintenance is intentionally replayable after candidate-lifecycle changes so a
protected-main merge can regenerate evidence against the exact deployed code SHA.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import os
from typing import Any, Iterable

from fastapi import FastAPI

from github_actions_oidc import scout_route_auth_dependency
from v17.d1_bulk_candidate_registry import persist_candidate_package_bulk
from v17.d1_candidate_registry import CANDIDATE_TABLE, D1RegistryError

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
CANDIDATE_REGISTRY = CANDIDATE_TABLE
IDENTITY_RECEIPT_VERSION = "NHL_D1_CANDIDATE_IDENTITY_RECEIPT_V1"
IDENTITY_RECEIPT_LOG_PREFIX = "WOW_NHL_CANDIDATE_IDENTITY"
_SHA256_HEX = frozenset("0123456789abcdef")
_REGISTRATION_STATUSES = frozenset({
    "CANDIDATE_REGISTERED",
    "ALREADY_REGISTERED_IDENTICAL",
    "ALREADY_REGISTERED_EQUIVALENT",
})
_PACKAGE_PERSISTED_STATUS = "D1_CANDIDATE_PACKAGE_PERSISTED"
_TEXT_LIMIT = 64
_HASH_LIMIT = 64
_STORED_IDENTITY_COLUMNS = (
    "candidate_id,model_artifact_version,sport,league,market_family,model_family,"
    "training_dataset_hash,artifact_checksum,training_code_sha,source_policy_id,"
    "source_review_status,lifecycle_state"
)
logger = logging.getLogger(__name__)


def build_candidate(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Lazy compatibility seam for NHL candidate construction.

    Existing maintenance tests and callers monkeypatch this module-level symbol.
    Keep that seam while deferring the scientific training stack until an actual
    maintenance invocation.
    """
    from nhl_candidate_pipeline import build_candidate as implementation

    return implementation(*args, **kwargs)


def default_start_years(now: datetime | None = None) -> tuple[int, ...]:
    current = (now or datetime.now(timezone.utc)).year
    # On Sep 15, 2026 the 2026-27 regular season has not produced settled
    # training observations yet. Use the five most recently completed/settled
    # season starts and never fabricate future outcomes.
    return tuple(range(current - 5, current))


def _blocked(code: str, *, stage: str, detail: Any = None) -> dict[str, Any]:
    return {
        "status": "BLOCKED",
        "code": code,
        "blocked_stage": stage,
        "detail": detail,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def _sha256_text(value: Any) -> str:
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _receipt_fail(detail: str) -> D1RegistryError:
    return D1RegistryError("NHL_CANDIDATE_PERSISTENCE_FAILED", detail)


def _bounded_text(
    value: Any,
    field: str,
    *,
    limit: int = _TEXT_LIMIT,
) -> str:
    if not isinstance(value, str):
        raise _receipt_fail(f"{field} type invalid")
    text = value.strip()
    if len(text) > limit or not text:
        raise _receipt_fail(f"{field} missing or overlong")
    return text


def _sha256_field(value: Any, field: str) -> str:
    text = _bounded_text(value, field, limit=_HASH_LIMIT).lower()
    if len(text) != 64 or any(char not in _SHA256_HEX for char in text):
        raise _receipt_fail(f"{field} must be sha256 hex")
    return text


def _training_code_sha_field(value: Any, field: str) -> str:
    text = _bounded_text(value, field, limit=_HASH_LIMIT).lower()
    if len(text) < 7 or len(text) > _HASH_LIMIT or any(
        char not in _SHA256_HEX for char in text
    ):
        raise _receipt_fail(f"{field} must be 7-64 hex chars")
    return text


def _submitted_identity(candidate: Any) -> dict[str, str]:
    """Extract the bounded non-secret identity of the freshly fitted candidate."""
    if not isinstance(candidate, Mapping):
        raise _receipt_fail("candidate missing")
    sport = _bounded_text(candidate.get("sport"), "sport").upper()
    league = candidate.get("league")
    market_family = candidate.get("market_family")
    source_review = candidate.get("source_review_status")
    resolved_review = (
        "REQUIRED"
        if source_review in (None, "")
        else _bounded_text(source_review, "source_review_status").upper()
    )
    if resolved_review == "PASS":
        raise _receipt_fail("candidate ingestion cannot grant source review PASS")
    return {
        "sport": sport,
        "league": sport if league in (None, "") else _bounded_text(league, "league").upper(),
        "market_family": (
            "OUTRIGHT_WINNER"
            if market_family in (None, "")
            else _bounded_text(market_family, "market_family").upper()
        ),
        "model_family": _bounded_text(candidate.get("model_family"), "model_family"),
        "submitted_model_artifact_version": _bounded_text(
            candidate.get("model_artifact_version"), "model_artifact_version"
        ),
        "training_dataset_hash": _sha256_field(
            candidate.get("training_dataset_hash"), "training_dataset_hash"
        ),
        "submitted_artifact_checksum": _sha256_field(
            candidate.get("artifact_checksum"), "artifact_checksum"
        ),
        "submitted_training_code_sha": _training_code_sha_field(
            candidate.get("training_code_sha"), "training_code_sha"
        ),
        "source_policy_id": _bounded_text(candidate.get("source_policy_id"), "source_policy_id"),
        "source_review_status": resolved_review,
    }


def _stored_identity(db: Any, candidate_id: str) -> dict[str, str]:
    """Read back the exact registered D1 row that the receipt must bind."""
    try:
        rows = (
            db.table(CANDIDATE_REGISTRY)
            .select(_STORED_IDENTITY_COLUMNS)
            .eq("candidate_id", candidate_id)
            .limit(1)
            .execute()
            .data
            or []
        )
    except Exception as exc:  # noqa: BLE001 - external DB boundary
        raise _receipt_fail(f"registry readback failed: {type(exc).__name__}") from exc
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
        raise _receipt_fail("registered candidate row unavailable")
    row = rows[0]
    if row.get("candidate_id") != candidate_id:
        raise _receipt_fail("registered candidate id mismatch")
    stored = {
        "sport": _bounded_text(row.get("sport"), "stored sport").upper(),
        "league": _bounded_text(row.get("league"), "stored league").upper(),
        "market_family": _bounded_text(
            row.get("market_family"), "stored market_family"
        ).upper(),
        "model_family": _bounded_text(row.get("model_family"), "stored model_family"),
        "model_artifact_version": _bounded_text(
            row.get("model_artifact_version"), "stored model_artifact_version"
        ),
        "training_dataset_hash": _sha256_field(
            row.get("training_dataset_hash"), "stored training_dataset_hash"
        ),
        "artifact_checksum": _sha256_field(
            row.get("artifact_checksum"), "stored artifact_checksum"
        ),
        "training_code_sha": _training_code_sha_field(
            row.get("training_code_sha"), "stored training_code_sha"
        ),
        "source_policy_id": _bounded_text(
            row.get("source_policy_id"), "stored source_policy_id"
        ),
        "source_review_status": _bounded_text(
            row.get("source_review_status"), "stored source_review_status"
        ).upper(),
        "lifecycle_state": _bounded_text(
            row.get("lifecycle_state"), "stored lifecycle_state"
        ).upper(),
    }
    if stored["lifecycle_state"] != "CANDIDATE":
        raise _receipt_fail("stored candidate lifecycle must remain CANDIDATE")
    return stored


def _bind_persistence_candidate(
    db: Any,
    persisted: Any,
    submitted: Mapping[str, str],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Bind persistence.candidate and emit one bounded stored-identity receipt.

    The receipt carries no feature rows, coefficients, calibrator bins, or
    probabilities. Stored-row fields come from the registered D1 row readback;
    refit-only provenance is reported separately with the ``submitted_`` prefix.
    """
    if not isinstance(persisted, Mapping):
        raise _receipt_fail("persistence result missing")
    if persisted.get("status") != _PACKAGE_PERSISTED_STATUS:
        raise _receipt_fail("persistence package status invalid")
    candidate_result = persisted.get("candidate")
    if not isinstance(candidate_result, Mapping):
        raise _receipt_fail("persistence.candidate missing")
    status = candidate_result.get("status")
    if status not in _REGISTRATION_STATUSES:
        raise _receipt_fail("candidate registration status invalid")
    candidate_id = _bounded_text(candidate_result.get("candidate_id"), "candidate_id")
    stored_version = _bounded_text(
        candidate_result.get("model_artifact_version"), "model_artifact_version"
    )
    lifecycle_state = _bounded_text(
        candidate_result.get("lifecycle_state"), "lifecycle_state"
    ).upper()
    if lifecycle_state != "CANDIDATE":
        raise _receipt_fail("candidate lifecycle must remain CANDIDATE")
    if (
        status != "ALREADY_REGISTERED_EQUIVALENT"
        and stored_version != submitted["submitted_model_artifact_version"]
    ):
        raise _receipt_fail("stored and submitted model versions differ")

    stored = _stored_identity(db, candidate_id)
    if stored["model_artifact_version"] != stored_version:
        raise _receipt_fail("stored model version mismatch")
    for field in (
        "sport", "league", "market_family", "model_family",
        "training_dataset_hash", "source_policy_id",
    ):
        if stored[field] != submitted[field]:
            raise _receipt_fail(f"stored identity mismatch: {field}")
    if (
        status != "ALREADY_REGISTERED_EQUIVALENT"
        and stored["artifact_checksum"] != submitted["submitted_artifact_checksum"]
    ):
        raise _receipt_fail("stored artifact checksum mismatch")

    reused = status != "CANDIDATE_REGISTERED"
    receipt: dict[str, Any] = {
        "receipt_version": IDENTITY_RECEIPT_VERSION,
        "status": status,
        "package_status": _PACKAGE_PERSISTED_STATUS,
        "candidate_registration_reused": reused,
        "candidate_id": candidate_id,
        "sport": stored["sport"],
        "league": stored["league"],
        "market_family": stored["market_family"],
        "model_family": stored["model_family"],
        "model_artifact_version": stored["model_artifact_version"],
        "submitted_model_artifact_version": submitted["submitted_model_artifact_version"],
        "training_dataset_hash": stored["training_dataset_hash"],
        "artifact_checksum": stored["artifact_checksum"],
        "submitted_artifact_checksum": submitted["submitted_artifact_checksum"],
        "training_code_sha": stored["training_code_sha"],
        "submitted_training_code_sha": submitted["submitted_training_code_sha"],
        "source_policy_id": stored["source_policy_id"],
        "source_review_status": stored["source_review_status"],
        "lifecycle_state": stored["lifecycle_state"],
        "intended_registry": CANDIDATE_REGISTRY,
        "probability_publishable": False,
        "can_execute": False,
    }
    receipt["identity_sha256"] = _sha256_text(receipt)
    bound_candidate = {
        **dict(candidate_result),
        "candidate_id": candidate_id,
        "sport": receipt["sport"],
        "league": receipt["league"],
        "market_family": receipt["market_family"],
        "model_family": receipt["model_family"],
        "model_artifact_version": receipt["model_artifact_version"],
        "submitted_model_artifact_version": receipt["submitted_model_artifact_version"],
        "training_dataset_hash": receipt["training_dataset_hash"],
        "artifact_checksum": receipt["artifact_checksum"],
        "training_code_sha": receipt["training_code_sha"],
        "source_policy_id": receipt["source_policy_id"],
        "source_review_status": receipt["source_review_status"],
        "lifecycle_state": receipt["lifecycle_state"],
        "intended_registry": receipt["intended_registry"],
        "probability_publishable": False,
        "can_execute": False,
    }
    registration = {
        "candidate_id": candidate_id,
        "model_artifact_version": receipt["model_artifact_version"],
        "submitted_model_artifact_version": receipt["submitted_model_artifact_version"],
        "candidate_registration_status": status,
        "candidate_registration_reused": reused,
    }
    return {**dict(persisted), "candidate": bound_candidate}, receipt, registration


def _attach_training_outcomes(package: dict[str, Any]) -> None:
    outcomes = {
        str(game.get("official_event_id")): bool(game.get("positive_outcome"))
        for game in package.get("games") or []
        if game.get("official_event_id") is not None
    }
    for row in package.get("feature_rows") or []:
        event_id = str(row.get("official_event_id") or "")
        if event_id not in outcomes:
            raise D1RegistryError("NHL_TRAINING_OUTCOME_NOT_RECONCILED", event_id)
        row["positive_outcome"] = outcomes[event_id]


def run_nhl_model_maintenance(
    db: Any,
    *,
    start_years: Iterable[int] | None = None,
    training_code_sha: str | None = None,
    session: Any = None,
) -> dict[str, Any]:
    # The exception type lives beside the fitted-training code. Load only when
    # maintenance is actually invoked; production route construction stays light.
    from nhl_candidate_pipeline import NHLCandidateError
    from v17.nhl_candidate_preflight import (
        NHLCandidatePreflightError,
        preflight_nhl_candidate_package,
    )

    years = tuple(sorted({int(v) for v in (start_years or default_start_years())}))
    if not years:
        return _blocked("NHL_MAINTENANCE_RANGE_EMPTY", stage="CONFIGURATION")
    effective_sha = str(training_code_sha or os.getenv("RENDER_GIT_COMMIT") or "").strip()
    if not effective_sha:
        return _blocked("NHL_TRAINING_CODE_SHA_UNAVAILABLE", stage="CANDIDATE_TRAINING")

    try:
        kwargs: dict[str, Any] = {"training_code_sha": effective_sha}
        if session is not None:
            kwargs["session"] = session
        package = build_candidate(years, **kwargs)
        _attach_training_outcomes(package)
        candidate_preflight = preflight_nhl_candidate_package(package)
    except NHLCandidatePreflightError as exc:
        return _blocked(
            "NHL_CANDIDATE_PREFLIGHT_BLOCKED",
            stage="CANDIDATE_PREFLIGHT",
            detail={"code": exc.code, "detail": str(exc)},
        )
    except NHLCandidateError as exc:
        return _blocked(exc.code, stage="NHL_ACQUISITION_OR_TRAINING", detail=str(exc))
    except D1RegistryError as exc:
        return _blocked(exc.code, stage="NHL_RECONCILIATION", detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        return _blocked(
            "NHL_MODEL_MAINTENANCE_FAILED",
            stage="NHL_ACQUISITION_OR_TRAINING",
            detail={"error_type": type(exc).__name__},
        )

    candidate = package.get("candidate") or {}
    try:
        submitted = _submitted_identity(candidate)
    except D1RegistryError as exc:
        return _blocked(exc.code, stage="CANDIDATE_PERSISTENCE", detail=str(exc))

    try:
        persisted = persist_candidate_package_bulk(db, package)
        persisted, identity_receipt, registration = _bind_persistence_candidate(
            db, persisted, submitted
        )
    except D1RegistryError as exc:
        return _blocked(exc.code, stage="CANDIDATE_PERSISTENCE", detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        return _blocked(
            "NHL_CANDIDATE_PERSISTENCE_FAILED",
            stage="CANDIDATE_PERSISTENCE",
            detail={"error_type": type(exc).__name__},
        )

    # Production does not emit INFO logs; WARNING keeps this bounded receipt
    # in the normal maintenance log for the exact registered candidate row.
    logger.warning(
        "%s %s",
        IDENTITY_RECEIPT_LOG_PREFIX,
        json.dumps(identity_receipt, sort_keys=True, separators=(",", ":")),
    )
    return {
        "status": "CANDIDATE_EVIDENCE_UPDATED",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sport": "NHL",
        "seasons": list(years),
        "source_event_n": len(package.get("games") or []),
        "training_feature_n": len(package.get("feature_rows") or []),
        "candidate_preflight": candidate_preflight,
        "model_family": identity_receipt["model_family"],
        **registration,
        "research_screen_pass": bool(candidate.get("research_screen_pass")),
        "source_review_status": identity_receipt["source_review_status"],
        "candidate_identity_receipt": identity_receipt,
        "persistence": persisted,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def install_nhl_model_maintenance_route(
    app: FastAPI,
    *,
    auth_dependency: Any,
    db_client_fn: Any,
) -> None:
    path = "/internal/v17/nhl-model-maintenance"
    if any(getattr(route, "path", None) == path for route in app.router.routes):
        return

    @app.post(
        path,
        dependencies=[scout_route_auth_dependency(auth_dependency)],
        operation_id="runWowV17NhlModelMaintenance",
    )
    def run_maintenance() -> dict[str, Any]:
        db = db_client_fn()
        result = run_nhl_model_maintenance(db)
        # Prospective evidence for the frozen research candidate. Isolated:
        # never raises and never changes the maintenance status.
        try:
            from v17.forward_evidence_adapters import nhl_forward_evidence_after_maintenance
            forward = nhl_forward_evidence_after_maintenance(db)
        except Exception as exc:  # noqa: BLE001
            forward = {"status": "FAILED", "code": f"FORWARD_EVIDENCE_HOOK_{type(exc).__name__.upper()}",
                       "probability_publishable": False, "can_execute": False}
        return {**result, "forward_evidence": forward}


__all__ = [
    "CAN_EXECUTE",
    "CANDIDATE_REGISTRY",
    "IDENTITY_RECEIPT_VERSION",
    "build_candidate",
    "default_start_years",
    "install_nhl_model_maintenance_route",
    "run_nhl_model_maintenance",
]
