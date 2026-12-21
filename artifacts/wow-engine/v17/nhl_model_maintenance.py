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


def _candidate_identity_fields(candidate: Mapping[str, Any]) -> dict[str, str]:
    """Extract the exact non-secret fit identity needed for the D1 receipt."""
    def text(key: str) -> str:
        return str(candidate.get(key) or "").strip()

    def sha256_field(key: str) -> str:
        value = text(key).lower()
        if len(value) != 64 or any(char not in _SHA256_HEX for char in value):
            raise D1RegistryError("NHL_CANDIDATE_IDENTITY_INVALID", key)
        return value

    sport = text("sport").upper()
    model_family = text("model_family")
    fitted_version = text("model_artifact_version")
    if not sport or not model_family or not fitted_version:
        raise D1RegistryError(
            "NHL_CANDIDATE_IDENTITY_INVALID",
            "sport/model_family/model_artifact_version",
        )
    return {
        "sport": sport,
        "league": (text("league") or sport).upper(),
        "market_family": (text("market_family") or "OUTRIGHT_WINNER").upper(),
        "model_family": model_family,
        "fitted_model_artifact_version": fitted_version,
        "training_dataset_hash": sha256_field("training_dataset_hash"),
        "artifact_checksum": sha256_field("artifact_checksum"),
        "training_code_sha": text("training_code_sha").lower(),
        "source_policy_id": text("source_policy_id"),
        "source_review_status": (text("source_review_status") or "REQUIRED").upper(),
    }


def _bind_persistence_candidate(
    persisted: Mapping[str, Any],
    candidate: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bind persistence.candidate and emit one bounded identity/status receipt.

    The receipt carries no feature rows, coefficients, calibrator bins, or
    probabilities. For equivalent reuse it keeps the stored candidate ID and
    stored model version while recording the refitted version separately.
    """
    identity = _candidate_identity_fields(candidate)
    candidate_result = persisted.get("candidate")
    if not isinstance(candidate_result, Mapping):
        raise D1RegistryError(
            "NHL_CANDIDATE_IDENTITY_RECEIPT_INVALID",
            "persistence.candidate missing",
        )
    candidate_id = str(candidate_result.get("candidate_id") or "").strip()
    stored_version = str(candidate_result.get("model_artifact_version") or "").strip()
    status = str(candidate_result.get("status") or "").strip()
    if not candidate_id or not stored_version or not status:
        raise D1RegistryError(
            "NHL_CANDIDATE_IDENTITY_RECEIPT_INVALID",
            "candidate_id/model_artifact_version/status required",
        )
    lifecycle_state = str(candidate_result.get("lifecycle_state") or "CANDIDATE").strip().upper()
    if lifecycle_state != "CANDIDATE":
        raise D1RegistryError(
            "NHL_CANDIDATE_IDENTITY_RECEIPT_INVALID",
            "candidate lifecycle must remain CANDIDATE",
        )
    receipt: dict[str, Any] = {
        "receipt_version": IDENTITY_RECEIPT_VERSION,
        "status": status,
        "candidate_id": candidate_id,
        "sport": identity["sport"],
        "league": identity["league"],
        "market_family": identity["market_family"],
        "model_family": identity["model_family"],
        "model_artifact_version": stored_version,
        "fitted_model_artifact_version": identity["fitted_model_artifact_version"],
        "training_dataset_hash": identity["training_dataset_hash"],
        "artifact_checksum": identity["artifact_checksum"],
        "training_code_sha": identity["training_code_sha"],
        "source_policy_id": identity["source_policy_id"],
        "source_review_status": identity["source_review_status"],
        "lifecycle_state": lifecycle_state,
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
        "model_artifact_version": stored_version,
        "fitted_model_artifact_version": identity["fitted_model_artifact_version"],
        "training_dataset_hash": receipt["training_dataset_hash"],
        "artifact_checksum": receipt["artifact_checksum"],
        "training_code_sha": receipt["training_code_sha"],
        "source_policy_id": receipt["source_policy_id"],
        "lifecycle_state": lifecycle_state,
        "intended_registry": CANDIDATE_REGISTRY,
        "probability_publishable": False,
        "can_execute": False,
    }
    return {**dict(persisted), "candidate": bound_candidate}, receipt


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
        _candidate_identity_fields(candidate)
    except D1RegistryError as exc:
        return _blocked(exc.code, stage="CANDIDATE_PERSISTENCE", detail=str(exc))

    try:
        persisted = persist_candidate_package_bulk(db, package)
        persisted, identity_receipt = _bind_persistence_candidate(persisted, candidate)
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
        "model_family": candidate.get("model_family"),
        "model_artifact_version": candidate.get("model_artifact_version"),
        "research_screen_pass": bool(candidate.get("research_screen_pass")),
        "source_review_status": candidate.get("source_review_status"),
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
