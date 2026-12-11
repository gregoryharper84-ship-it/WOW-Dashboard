"""Governed NHL historical-reconstruction -> D1 candidate maintenance.

This route may acquire official settled NHL results, reconstruct strictly prior-game
features, fit a research CANDIDATE, and persist immutable candidate evidence. It
cannot certify, promote, activate, publish, rank, or execute a wager.

Maintenance is intentionally replayable after candidate-lifecycle changes so a
protected-main merge can regenerate evidence against the exact deployed code SHA.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from typing import Any, Iterable

from fastapi import FastAPI

from github_actions_oidc import scout_route_auth_dependency
from v17.d1_bulk_candidate_registry import persist_candidate_package_bulk
from v17.d1_candidate_registry import D1RegistryError

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False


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

    try:
        persisted = persist_candidate_package_bulk(db, package)
    except D1RegistryError as exc:
        return _blocked(exc.code, stage="CANDIDATE_PERSISTENCE", detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        return _blocked(
            "NHL_CANDIDATE_PERSISTENCE_FAILED",
            stage="CANDIDATE_PERSISTENCE",
            detail={"error_type": type(exc).__name__},
        )

    candidate = package.get("candidate") or {}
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
        "persistence": persisted,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }


_LOGGER = logging.getLogger("wow.v17.nhl_model_maintenance")
_GATE_LOG_KEYS = ("status", "policy_id", "graded_n", "minimum_forward_required", "brier",
                  "log_loss", "ece", "calibration_bias", "lower_bound_reliability_gap", "blockers")
_SCORECARD_LOG_KEYS = ("holdout_replay_n", "holdout_replay_overlap_excluded", "holdout_decision")


def forward_evidence_log_summary(forward: Any) -> dict[str, Any]:
    """Compact, secret-free view of the NHL forward-evidence receipt for the
    web log. The full receipt stays in the response body; GitHub's maintenance
    step does not print it, so this line is the production read path (#1952)."""
    if not isinstance(forward, dict):
        return {"status": "RECEIPT_NOT_A_DICT", "can_execute": False}
    out: dict[str, Any] = {k: forward.get(k) for k in (
        "status", "code", "captured", "duplicate", "settled", "registration_id") if k in forward}
    for name in ("bound_calibrator", "holdout_replay"):
        part = forward.get(name)
        if isinstance(part, dict):
            out[name] = {k: part.get(k) for k in (
                "status", "bound_calibrator_id", "holdout_replay_id", "rows_sha256") if k in part}
    card = forward.get("scorecard")
    if isinstance(card, dict):
        gate = card.get("certification_gate")
        if isinstance(gate, dict):
            out["scorecard"] = {k: gate[k] for k in (
                *_SCORECARD_LOG_KEYS, "holdout_replay_full_n",
                "holdout_replay_resolver_status", "holdout_replay_id") if k in gate}
            out["certification_gate"] = {k: gate[k] for k in _GATE_LOG_KEYS if k in gate}
            for name in ("holdout_replay_check", "live_check"):
                part = gate.get(name)
                if isinstance(part, dict):
                    out[name] = {k: part[k] for k in _GATE_LOG_KEYS if k in part}
    out["probability_publishable"] = False
    out["can_execute"] = False
    return out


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
        try:
            _LOGGER.warning("WOW_V17_NHL_FORWARD_EVIDENCE %s",
                            json.dumps(forward_evidence_log_summary(forward), sort_keys=True, default=str))
        except Exception:  # noqa: BLE001 - logging must never change the response
            pass
        return {**result, "forward_evidence": forward}


__all__ = [
    "CAN_EXECUTE",
    "build_candidate",
    "default_start_years",
    "install_nhl_model_maintenance_route",
    "run_nhl_model_maintenance",
]
