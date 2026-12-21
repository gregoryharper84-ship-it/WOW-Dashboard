"""Production bridge registry and health contract for V17 LLP team/event scoring.

The catalog of sports LLP can discover is intentionally separate from the set of
bridges the governed backend can actually invoke.  Only registered bridges may
score.  Registration is never inferred from sport knowledge, public models,
market prices, or a generic numerical family.

This module is installed once by the accepted production bootstrap.  MLB is the
only production bridge registered today.  Future sports must supply an exact
sport adapter and pass its own certification/acceptance work before registration.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import Any, Callable, Mapping

from fastapi import HTTPException

from nfl_event_model_contract import CONTROLLING_SPECIALIST as NFL_CONTROLLING_SPECIALIST
import v17.team_event_request_runtime as _base_runtime
from v17.llp_governed_package_scoring import (
    MODEL_INPUTS_INSUFFICIENT,
    MODEL_OUTPUT_INVALID,
    MODEL_SCORER_FAILED,
    MODEL_UNAVAILABLE,
    PASS,
    validate_governed_scoring_package,
)
from v17.team_event_capability_manifest import (
    CERTIFIED_TEAM_EVENT_SPORTS,
    EXPECTED_TEAM_EVENT_SPORTS,
    TEAM_EVENT_INPUT_CONTRACTS,
    normalize_team_event_identity,
    normalize_team_event_sport,
)
from v17.rundown_sport_registry import REGULAR_SEASON
from v17.team_event_feature_consumption import build_feature_consumption_receipt
from v17.matchup_discovery import discover_matchup, matchup_consumption_audit
from v17.context_change_impact import hold_scored_after_material_change
from v17.team_event_producer_adoption import inspect_team_event_producer_adoption
from v17.cross_sport_evidence_integrity import (
    CRITICAL_STATUS_CONTRACT,
    TEAM_ROSTER_SPORTS,
    evaluate_scored_cross_sport_evidence,
)
from v17.team_event_model_registry_audit import (
    certification_state,
    probe_sport,
    resolve_state,
)

CAN_EXECUTE = False
_LOGGER = logging.getLogger("wow.v17.team_event_bridge")
DISCOVERY_ONLY_LABEL = "DISCOVERY CANDIDATE — NOT MODEL-SUPPORTED"
NO_VERIFIED_THREE_TEAM_PARLAY = (
    "NO VERIFIED 3-TEAM PARLAY — insufficient model-supported cross-sport rows."
)

BridgeScorer = Callable[..., dict[str, Any]]
EvidenceAttestationVerifier = Callable[[Mapping[str, Any], Mapping[str, Any]], bool]


@dataclass(frozen=True)
class TeamEventBridgeRegistration:
    sport: str
    adapter_name: str
    controlling_specialist: str
    required_inputs: tuple[str, ...]
    scorer: BridgeScorer
    standard_package_validation: bool = True
    # Feature-consumption metadata is observational only.  A bridge must declare
    # an exact schema/role map before a receipt can become complete; absent
    # declarations remain visible as UNDECLARED rather than being inferred.
    feature_schema_version: str | None = None
    feature_roles: Mapping[str, str] | None = None
    critical_features: tuple[str, ...] = ()
    # Set only after a sport-specific backend producer has been certified to
    # emit an authenticated/frozen cross-sport evidence envelope. False does
    # not claim the preflight passed; bridge health exposes non-enforcement.
    evidence_integrity_required: bool = False
    evidence_attestation_verifier: EvidenceAttestationVerifier | None = None
    # Season regimes this fitted artifact is contracted to score. Defaults to
    # regular season only: a regular-season model has no calibration evidence
    # for preseason, playoff, spring-training or summer-league play and must not
    # inherit those regimes by being registered for the sport.
    supported_regimes: tuple[str, ...] = (REGULAR_SEASON,)
    can_execute: bool = False


# This is the live runtime registry.  It is deliberately NOT pre-populated from
# EXPECTED_TEAM_EVENT_SPORTS or CERTIFIED_TEAM_EVENT_SPORTS.  Discovery/catalog
# support and artifact certification alone cannot make a route invokable.
TEAM_EVENT_BRIDGES: dict[str, TeamEventBridgeRegistration] = {}

_ORIGINAL_BASE_SCORE = _base_runtime.score_team_event_request
_INSTALLED = False


def register_team_event_bridge(
    sport: str,
    *,
    adapter_name: str,
    controlling_specialist: str,
    scorer: BridgeScorer,
    required_inputs: tuple[str, ...] | None = None,
    standard_package_validation: bool = True,
    feature_schema_version: str | None = None,
    feature_roles: Mapping[str, str] | None = None,
    critical_features: tuple[str, ...] | None = None,
    evidence_integrity_required: bool = False,
    evidence_attestation_verifier: EvidenceAttestationVerifier | None = None,
    supported_regimes: tuple[str, ...] | None = None,
) -> TeamEventBridgeRegistration:
    """Register one exact bridge; callers must already own certification proof.

    Registration is capability, never certification: it makes a sport routable,
    and says nothing about whether its model is certified for publication.
    Feature-consumption declarations are audit metadata only and never alter
    probability, calibration, ranking or terminal authority.
    """
    normalized = normalize_team_event_sport(sport)
    # An opt-in MUST provide a trusted backend verifier. A scorer payload's
    # "VERIFIED" string is not proof and cannot enable publication.
    if evidence_integrity_required and not callable(evidence_attestation_verifier):
        raise ValueError("certified cross-sport evidence verifier required for enforcement")
    registration = TeamEventBridgeRegistration(
        sport=normalized,
        adapter_name=adapter_name,
        controlling_specialist=controlling_specialist,
        required_inputs=tuple(required_inputs or TEAM_EVENT_INPUT_CONTRACTS.get(normalized, ())),
        scorer=scorer,
        standard_package_validation=standard_package_validation,
        feature_schema_version=(
            str(feature_schema_version).strip() if feature_schema_version else None
        ),
        feature_roles=dict(feature_roles) if feature_roles is not None else None,
        critical_features=tuple(critical_features or ()),
        evidence_integrity_required=evidence_integrity_required is True,
        evidence_attestation_verifier=evidence_attestation_verifier,
        supported_regimes=tuple(supported_regimes or (REGULAR_SEASON,)),
        can_execute=False,
    )
    TEAM_EVENT_BRIDGES[normalized] = registration
    return registration


def unregister_team_event_bridge(sport: str) -> None:
    """Test/rollback seam.  Production startup registers only certified bridges."""
    TEAM_EVENT_BRIDGES.pop(normalize_team_event_sport(sport), None)


def request_sport(req: Any) -> str:
    """Governed sport contract for a request, resolved from sport *and* league.

    A request carrying sport="FOOTBALL", league="NFL" names the NFL contract.
    Reading the sport field alone produced the unknown sport "FOOTBALL" and a
    MODEL_UNAVAILABLE that blamed a missing model for a missing alias.
    """
    return normalize_team_event_identity(getattr(req, "sport", ""), getattr(req, "league", None))


def _model_failure_detail(
    req: Any,
    *,
    code: str,
    blocker: str,
    status_code: int,
    extra: Mapping[str, Any] | None = None,
) -> HTTPException:
    sport = request_sport(req)
    detail: dict[str, Any] = {
        "code": code,
        "sport": sport,
        "league": getattr(req, "league", None),
        "failed_contract_scope": ["CONTROLLING_SPECIALIST"],
        "backend_route_status": (
            "SPORT_SPECIFIC_TEAM_EVENT_ADAPTER_NOT_REGISTERED"
            if code == MODEL_UNAVAILABLE
            else "SPORT_SPECIFIC_TEAM_EVENT_BRIDGE_BLOCKED"
        ),
        "blockers": [blocker],
        "market_probability_substitution_allowed": False,
        "generic_reasoning_substitution_allowed": False,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }
    if extra:
        detail.update(dict(extra))
    # Preserve the established LLP host-routing envelope on every new bridge
    # failure instead of returning a parallel error shape.  This keeps requester,
    # controlling engine, candidate family and terminal-authority identity intact.
    augmented = _base_runtime._augment_detail(detail, req)
    return HTTPException(status_code=status_code, detail=augmented)


def _input_value(req: Any, field: str) -> Any:
    value = getattr(req, field, None)
    if value not in (None, "", [], {}):
        return value
    evidence = getattr(req, "sport_specific_evidence", None)
    if isinstance(evidence, Mapping):
        value = evidence.get(field)
    return value


def missing_bridge_inputs(req: Any, registration: TeamEventBridgeRegistration) -> list[str]:
    return [
        field
        for field in registration.required_inputs
        if _input_value(req, field) in (None, "", [], {})
    ]


def _finite_probability(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        parsed = float(value)
    except OverflowError:
        return False
    return isfinite(parsed) and 0.0 <= parsed <= 1.0


def _validate_fitted_registry_bridge_output(
    req: Any, result: dict[str, Any]
) -> dict[str, Any]:
    """Validate NHL fitted-registry packages without inventing provenance.

    Identity-calibrator holds intentionally omit calibrated bounds. Those must
    remain typed holds, not be reclassified as MODEL_OUTPUT_INVALID. Empirical
    packages still go through the full governed scoring contract.
    """
    blockers = [str(item) for item in (result.get("blockers") or []) if str(item or "").strip()]
    identity_hold = (
        "NHL_CALIBRATED_LOWER_BOUND_UNAVAILABLE" in blockers
        and str(result.get("calibration_method") or "") == "IDENTITY_RAW_PROBABILITY_V1"
        and result.get("calibrated_lower_bound") is None
        and result.get("calibrated_upper_bound") is None
    )
    required_fields = (
        "candidate_id",
        "immutable_model_timestamp",
        "calibration_method",
        "calibration_version",
        "source_snapshot_id",
        "source_snapshot_timestamp",
        "outcome_space",
    )
    missing = [
        f"{field.upper()}_REQUIRED"
        for field in required_fields
        if not str(result.get(field) or "").strip()
    ]
    if not (
        str(result.get("prediction_id") or "").strip()
        or str(result.get("candidate_id") or "").strip()
    ):
        missing.append("PREDICTION_ID_OR_CANDIDATE_ID_REQUIRED")
    if missing:
        raise _model_failure_detail(
            req,
            code=MODEL_OUTPUT_INVALID,
            blocker=missing[0],
            status_code=409,
            extra={"missing_fields": missing, "model_invoked": True},
        )
    if identity_hold:
        out = dict(result)
        out["rank_eligible"] = False
        out["probability_publishable"] = False
        out["can_execute"] = False
        return out
    audit = validate_governed_scoring_package(result)
    if audit.status != PASS:
        code = audit.status if audit.status != MODEL_OUTPUT_INVALID else MODEL_OUTPUT_INVALID
        raise _model_failure_detail(
            req,
            code=code,
            blocker=(audit.blockers[0] if audit.blockers else "GOVERNED_PACKAGE_INVALID"),
            status_code=409,
            extra={"governed_package_audit": audit.as_dict()},
        )
    out = dict(result)
    out["rank_eligible"] = bool(result.get("rank_eligible") is True and audit.rank_eligible)
    out["probability_publishable"] = bool(
        result.get("probability_publishable") is True and audit.scoring_allowed
    )
    out["can_execute"] = False
    return out


def _validate_standard_bridge_output(req: Any, result: dict[str, Any]) -> dict[str, Any]:
    """Validate the canonical package for newly registered non-MLB adapters."""
    if result.get("fitted_registry_scoring") is True:
        return _validate_fitted_registry_bridge_output(req, result)

    audit = validate_governed_scoring_package(result)
    if audit.status != PASS:
        # Stale governed packages have their own typed status in the scoring
        # contract; malformed/missing packages remain MODEL_OUTPUT_INVALID.
        code = audit.status if audit.status != MODEL_OUTPUT_INVALID else MODEL_OUTPUT_INVALID
        raise _model_failure_detail(
            req,
            code=code,
            blocker=(audit.blockers[0] if audit.blockers else "GOVERNED_PACKAGE_INVALID"),
            status_code=409,
            extra={"governed_package_audit": audit.as_dict()},
        )

    # A bridge cannot self-promote ranking by returning a valid point estimate
    # while omitting the governed lower bound; the scoring audit above requires it.
    out = dict(result)
    out["rank_eligible"] = bool(result.get("rank_eligible") is True and audit.rank_eligible)
    out["probability_publishable"] = bool(
        result.get("probability_publishable") is True and audit.scoring_allowed
    )
    out["can_execute"] = False
    return out


def _attach_feature_consumption_receipt(
    req: Any,
    registration: TeamEventBridgeRegistration,
    result: Mapping[str, Any],
) -> dict[str, Any]:
    """Attach observational feature-consumption metadata without gating scoring.

    This intentionally does not fail a currently valid score when older scorers
    have not yet declared a feature schema or explicit consumed_feature_ids.  The
    receipt records those gaps as UNDECLARED / UNVERIFIED so rollout can proceed
    without inventing consumption evidence or changing champion probabilities.
    """
    out = dict(result)
    receipt = build_feature_consumption_receipt(
        req=req,
        sport=registration.sport,
        controlling_specialist=registration.controlling_specialist,
        required_inputs=registration.required_inputs,
        result=out,
        feature_schema_version=registration.feature_schema_version,
        declared_feature_roles=registration.feature_roles,
        critical_features=registration.critical_features,
    )
    out["feature_consumption_receipt_id"] = receipt["feature_consumption_receipt_id"]
    out["feature_consumption_receipt"] = receipt
    # The controlling scorer may provide a server-produced evidence envelope.
    # Never construct proof from research prose or caller-supplied snapshots.
    # The official publication guard enforces it when this registered sport
    # is certified for the cross-sport evidence contract.
    # Quarantine any returned producer claim until the verifier binds it to
    # the *actual* scorer receipt produced here. A verifier alone is not
    # sufficient when critical numerical features are unproven or stale.
    envelope = out.get("cross_sport_evidence")
    out["cross_sport_evidence_required"] = registration.evidence_integrity_required
    out["cross_sport_evidence_attested"] = False
    out["cross_sport_evidence_producer_status"] = (
        "UNVERIFIED" if registration.evidence_integrity_required else "NOT_ENROLLED"
    )
    if registration.evidence_integrity_required and isinstance(envelope, Mapping):
        frozen_envelope = dict(envelope)
        frozen_envelope["feature_consumption_receipt_id"] = receipt["feature_consumption_receipt_id"]
        frozen_envelope["feature_consumption_verification_status"] = receipt["consumption_verification_status"]
        frozen_envelope["critical_feature_consumption_complete"] = receipt["critical_consumption_complete"]
        out["cross_sport_evidence"] = frozen_envelope
        if (
            receipt.get("receipt_complete") is True
            and receipt.get("consumption_verification_status") == "VERIFIED"
            and receipt.get("critical_consumption_complete") is True
            and registration.evidence_attestation_verifier is not None
        ):
            try:
                attested = registration.evidence_attestation_verifier(frozen_envelope, out) is True
            except Exception:
                attested = False
            if attested:
                out["cross_sport_evidence_attested"] = True
                out["cross_sport_evidence_producer_status"] = "VERIFIED"
    audit = evaluate_scored_cross_sport_evidence(out)
    out["cross_sport_evidence_audit"] = audit
    out["evidence_integrity_status"] = audit["evidence_status"]
    out["cross_sport_producer_adoption"] = inspect_team_event_producer_adoption(
        sport=registration.sport, result=out, consumption_receipt=receipt,
    )
    if registration.evidence_integrity_required and audit["evidence_status"] != "PASS":
        # Publication is withheld at the scorer return itself, even if a
        # downstream consumer forgets to call the separate official guard.
        # The fitted probability, bounds and the actual controlling reducer
        # disposition remain unchanged for immutable diagnostic receipts.
        out["prepublication_claim"] = {
            "probability_publishable": out.get("probability_publishable"),
            "rank_eligible": out.get("rank_eligible"),
        }
        out["probability_publishable"] = False
        out["rank_eligible"] = False
        existing = out.get("publication_blockers")
        prior = list(existing) if isinstance(existing, list) else []
        out["publication_blockers"] = list(dict.fromkeys([
            *prior, "TEAM_EVENT_EVIDENCE_PREFLIGHT_FAILED", *audit.get("blockers", [])
        ]))
    out["can_execute"] = False
    # Downgrade-only chronology check for every registered team/event scorer.
    # Exact fitted feature consumption remains separately uncertified and must
    # not be inferred from a later model timestamp alone.
    return hold_scored_after_material_change(
        out,
        latest_material_update_timestamp=getattr(req, "latest_material_update_timestamp", None),
    )


def score_registered_team_event_request(
    req: Any,
    *,
    event_api: Any,
    canonical_hydration_required: bool = False,
) -> dict[str, Any]:
    """Dispatch through the exact registered sport bridge or fail closed."""
    sport = request_sport(req)
    registration = TEAM_EVENT_BRIDGES.get(sport)
    if registration is None:
        raise _model_failure_detail(
            req,
            code=MODEL_UNAVAILABLE,
            blocker=f"{sport}_TEAM_EVENT_FITTED_MODEL_OR_ADAPTER_UNAVAILABLE",
            status_code=409,
        )

    # MLB's established canonical hydration/identity contract remains controlling
    # inside the existing runtime.  Future standard adapters must prove their
    # sport-specific input contract here before scorer invocation.
    if registration.standard_package_validation:
        missing = missing_bridge_inputs(req, registration)
        if missing:
            raise _model_failure_detail(
                req,
                code=MODEL_INPUTS_INSUFFICIENT,
                blocker="SPORT_SPECIFIC_MODEL_INPUTS_INSUFFICIENT",
                status_code=422,
                extra={"missing_fields": missing},
            )

    try:
        result = registration.scorer(
            req,
            event_api=event_api,
            canonical_hydration_required=canonical_hydration_required,
        )
    except HTTPException:
        # The controlling bridge already produced a typed governed failure; never
        # flatten it into MODEL_UNAVAILABLE merely because scoring did not finish.
        raise
    except (TimeoutError, ConnectionError) as exc:
        raise _model_failure_detail(
            req,
            code=MODEL_SCORER_FAILED,
            blocker="TEAM_EVENT_SCORER_TIMEOUT_OR_TRANSPORT_FAILURE",
            status_code=503,
            extra={"error_type": type(exc).__name__, "model_invoked": True},
        ) from exc
    except Exception as exc:
        raise _model_failure_detail(
            req,
            code=MODEL_SCORER_FAILED,
            blocker="TEAM_EVENT_SCORER_EXCEPTION",
            status_code=503,
            extra={"error_type": type(exc).__name__, "model_invoked": True},
        ) from exc

    if not isinstance(result, dict):
        raise _model_failure_detail(
            req,
            code=MODEL_OUTPUT_INVALID,
            blocker="TEAM_EVENT_SCORER_INVALID_RESPONSE",
            status_code=500,
            extra={"model_invoked": True},
        )

    if registration.standard_package_validation:
        result = _validate_standard_bridge_output(req, result)
    else:
        result = dict(result)
        result["can_execute"] = False
    scored = _attach_feature_consumption_receipt(req, registration, result)
    # All registered specialists share this read-only research coverage audit.
    # The discovery layer cannot change the scorer's fitted numeric outputs or
    # certify an absent/unverified feature merely because research was requested.
    if "matchup_discovery" not in scored:
        scored["matchup_discovery"] = discover_matchup({
            "sport_key": sport,
            "official_event_id": getattr(req, "official_event_id", None),
            "event_start_time_utc": getattr(req, "event_start_time_utc", None),
            "home_team": getattr(req, "home_team", None),
            "away_team": getattr(req, "away_team", None),
            "sport_specific_evidence": getattr(req, "sport_specific_evidence", None),
        })
    # Screened matchup evidence is research input until the fitted specialist
    # proves numerical use. Report the gap instead of assuming consumption.
    scored["matchup_feature_consumption"] = matchup_consumption_audit(
        scored.get("matchup_discovery"),
        scored.get("consumed_feature_ids"),
        controlling_specialist=registration.controlling_specialist,
    )
    return scored


def team_event_bridge_health() -> dict[str, dict[str, Any]]:
    """Expose catalog support, implementation coverage and registration separately.

    Coverage is inspectable without trial-scoring an arbitrary event. Runtime
    scorer resolution is intentionally distinct from repository implementation
    availability: an unregistered sport may have importable numerical machinery,
    but it is not runtime-resolvable until an exact governed bridge is installed.
    """
    sports = list(EXPECTED_TEAM_EVENT_SPORTS)
    extras = sorted(set(TEAM_EVENT_BRIDGES).difference(sports))
    health: dict[str, dict[str, Any]] = {}
    for sport in [*sports, *extras]:
        registration = TEAM_EVENT_BRIDGES.get(sport)
        registered = registration is not None
        probe = probe_sport(sport)
        certification, certification_id = certification_state(sport, registered=registered)
        # NBA may be registered while canonical server hydration is still absent.
        # Probe the actual producer state so /health clears only when the
        # window server genuinely bound an authorized producer.
        nba_producer_status: dict[str, Any] | None = None
        if sport == "NBA":
            try:
                from v17.nba_server_hydration_install import nba_hydration_producer_status
                nba_producer_status = nba_hydration_producer_status()
            except Exception as exc:  # noqa: BLE001 - health must fail closed
                nba_producer_status = {
                    "available": False,
                    "reason": "NBA_HYDRATION_PRODUCER_PROBE_FAILED",
                    "last_error_type": type(exc).__name__,
                    "can_execute": False,
                }
        nba_hydration_blocked = bool(
            registered
            and sport == "NBA"
            and not (nba_producer_status or {}).get("available")
        )
        scoring_blockers = (
            ["NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE"]
            if nba_hydration_blocked else []
        )
        fitted_implementation_present = bool(
            probe.fitted_module and probe.scorer_resolvable
        )
        # A provider module is not a promoted serving artifact. Sports whose
        # artifact must be proven through a runtime registry expose that proof
        # separately; the readiness overlay updates model_artifact_present only
        # after the live resolver succeeds.
        model_artifact_present = bool(
            fitted_implementation_present
            and probe.artifact_presence_policy != "RUNTIME_PROBE_REQUIRED"
        )
        row = {
            "status": (
                "BLOCKED" if nba_hydration_blocked
                else "UP" if registered
                else MODEL_UNAVAILABLE
            ),
            "request_scoring_path_ready": bool(registered and not nba_hydration_blocked),
            "readiness_blockers": scoring_blockers,
            "registered": registered,
            "registered_capability": registered,
            "registry_state": resolve_state(sport, registered=registered, probe=probe),
            "certification_status": certification,
            "certification_id": certification_id,
            "supported_regimes": list(
                registration.supported_regimes if registered else ()
            ),
            "model_artifact_present": model_artifact_present,
            "fitted_implementation_present": fitted_implementation_present,
            "artifact_presence_policy": probe.artifact_presence_policy,
            "adapter_importable": probe.adapter_importable,
            "implementation_resolvable": probe.scorer_resolvable,
            # Registration is the runtime truth: dispatch calls the scorer bound
            # at registration, so a registered bridge's scorer is resolvable by
            # construction. Module introspection only describes the static audit
            # inventory and must never report an installed scorer as unresolved.
            "scorer_resolvable": registered,
            "controlling_specialist": (
                registration.controlling_specialist if registered else None
            ),
            "adapter": registration.adapter_name if registered else None,
            "required_inputs": list(
                registration.required_inputs
                if registered
                else TEAM_EVENT_INPUT_CONTRACTS.get(sport, ())
            ),
            "feature_consumption_receipt_enabled": registered,
            "cross_sport_evidence_enforced": bool(
                registration.evidence_integrity_required if registered else False
            ),
            "cross_sport_evidence_verifier_registered": bool(
                registered and callable(registration.evidence_attestation_verifier)
            ),
            "cross_sport_evidence_readiness": {
                "status": (
                    "ENFORCEMENT_CONFIGURED"
                    if registered and registration.evidence_integrity_required
                    and callable(registration.evidence_attestation_verifier)
                    else "PRODUCER_NOT_ENROLLED"
                    if registered else "MODEL_BRIDGE_NOT_REGISTERED"
                ),
                "critical_status_contract": CRITICAL_STATUS_CONTRACT.get(sport),
                "requires_personnel_reconciliation": sport in TEAM_ROSTER_SPORTS,
                "numerical_feature_consumption_required": True,
                "fresh_pregame_refresh_required": True,
                "trusted_producer_verifier_present": bool(
                    registered and callable(registration.evidence_attestation_verifier)
                ),
                "can_execute": False,
            },
            "feature_schema_version": (
                registration.feature_schema_version if registered else None
            ),
            "feature_role_contract_declared": bool(
                registered and registration.feature_roles
            ),
            "critical_features": list(
                registration.critical_features if registered else ()
            ),
            "discovery_supported": sport in EXPECTED_TEAM_EVENT_SPORTS,
            "reason_if_unavailable": None if registered else probe.notes,
            "probability_publishable": False,
            "can_execute": False,
        }
        if sport == "NBA":
            row["nba_hydration_producer"] = nba_producer_status
        health[sport] = row
    return health


def _offline_prop_registry_type_and_root(*, repo_root: Any = None):
    import sys
    from pathlib import Path

    source_root = Path(__file__).resolve().parents[3]
    if str(source_root) not in sys.path:
        sys.path.insert(0, str(source_root))
    from wow.scoring.offline_producer_registry import V17OfflinePropProducerRegistry

    return V17OfflinePropProducerRegistry, source_root if repo_root is None else Path(repo_root)


def _offline_prop_registry(*, repo_root: Any = None, source_provenance_verifier: Any = None):
    registry_type, root = _offline_prop_registry_type_and_root(repo_root=repo_root)
    return registry_type(repo_root=root, source_provenance_verifier=source_provenance_verifier)


def offline_prop_producer_health(*, repo_root: Any = None, source_provenance_verifier: Any = None) -> dict[str, Any]:
    """Return the enrolled offline prop producer's read-only health contract."""
    registry_type, root = _offline_prop_registry_type_and_root(repo_root=repo_root)
    report = registry_type.verify_enrollment(
        repo_root=root, source_provenance_verifier=source_provenance_verifier
    )
    return {
        "producer_id": report.producer_id,
        "enrolled": report.enrolled,
        "status_code": report.status_code,
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
        "verified_markets": report.verified_markets,
        "held_markets": report.held_markets,
        "errors": report.errors,
    }


def score_offline_prop_via_v17(
    *,
    sport: str,
    market: str,
    features: Mapping[str, Any],
    line: float,
    repo_root: Any = None,
    source_provenance_verifier: Any = None,
) -> dict[str, Any]:
    """Resolve and invoke the existing enrolled producer registry.

    V17 publication path always requires complete active features
    (``require_complete_features=True``). Missing/null inputs fail closed
    as HTTP 422 ``OFFLINE_PROP_MISSING_INPUT`` without median invention.
    """
    registry = _offline_prop_registry(
        repo_root=repo_root, source_provenance_verifier=source_provenance_verifier
    )
    from wow.scoring.offline_calibrator_scorer import OfflinePropInputError

    try:
        return registry.score_prop_for_v17(
            sport=str(sport).strip().lower(),
            market=str(market).strip(),
            features=dict(features),
            line=float(line),
            require_complete_features=True,
        )
    except OfflinePropInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def discovery_only_candidate(sport: str, *, candidate_id: str | None = None) -> dict[str, Any]:
    normalized = normalize_team_event_sport(sport)
    return {
        "candidate_id": candidate_id,
        "sport": normalized,
        "status": DISCOVERY_ONLY_LABEL,
        "model_status": MODEL_UNAVAILABLE,
        "rank_eligible": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def verified_three_team_parlay_status(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Fail closed unless exactly three rows have current governed packages."""
    blockers: list[str] = []
    if len(rows) != 3:
        blockers.append("EXACTLY_THREE_GOVERNED_ROWS_REQUIRED")

    for index, row in enumerate(rows):
        audit = validate_governed_scoring_package(row)
        prefix = f"LEG_{index + 1}"
        if audit.status != PASS:
            blockers.append(f"{prefix}:{audit.status}")
        if row.get("rank_eligible") is not True:
            blockers.append(f"{prefix}:RANK_INELIGIBLE")
        if row.get("probability_publishable") is not True:
            blockers.append(f"{prefix}:PROBABILITY_NOT_PUBLISHABLE")
        if row.get("blockers"):
            blockers.append(f"{prefix}:ROW_BLOCKED")
        event_status = str(
            row.get("event_status") or row.get("official_event_status") or ""
        ).upper()
        if event_status not in {"PREGAME", "SCHEDULED"}:
            blockers.append(f"{prefix}:EVENT_STATUS_NOT_FRESH_PREGAME")

    if blockers:
        return {
            "status": "NO_VERIFIED_3_TEAM_PARLAY",
            "message": NO_VERIFIED_THREE_TEAM_PARLAY,
            "rank_eligible": False,
            "blockers": blockers,
            "can_execute": False,
        }
    return {
        "status": "VERIFIED_3_TEAM_RESEARCH_CARD",
        "message": "All three rows have valid governed pregame probability packages.",
        "rank_eligible": True,
        "blockers": [],
        "can_execute": False,
    }


def _install_health_overlay() -> None:
    """Replace inherited shallow /health with bridge-visible V17 health."""
    import api_prod_market_acceptance as production_base

    app = production_base.app
    existing = [
        route
        for route in app.router.routes
        if getattr(route, "path", None) == "/health"
        and "GET" in (getattr(route, "methods", set()) or set())
    ]
    if any(getattr(route, "name", "") == "v17_bridge_health" for route in existing):
        return
    original_endpoint = existing[0].endpoint if existing else None
    app.router.routes[:] = [route for route in app.router.routes if route not in existing]

    def v17_bridge_health() -> dict[str, Any]:
        base_payload: dict[str, Any] = {}
        if callable(original_endpoint):
            value = original_endpoint()
            if isinstance(value, dict):
                base_payload.update(value)
        bridges = team_event_bridge_health()
        return {
            **base_payload,
            "status": base_payload.get("status", "ok"),
            "runtime_generation": (
                "V17_ACTIVE" if os.getenv("WOW_V17_ACTIVE", "0") == "1" else "V17_INACTIVE"
            ),
            "team_event_bridges": bridges,
            "team_event_bridge_summary": {
                "registered": sum(1 for value in bridges.values() if value["registered"]),
                "cataloged": len(bridges),
                "unsupported": sum(1 for value in bridges.values() if not value["registered"]),
            },
            "global_terminal_authority": "V17_TERMINAL_REDUCER",
            "can_execute": False,
        }

    app.add_api_route(
        "/health",
        v17_bridge_health,
        methods=["GET"],
        name="v17_bridge_health",
        include_in_schema=True,
    )


def _register_nfl_bridge_if_available() -> bool:
    """Register the NFL bridge when its implementation chain actually imports.

    An import failure is left as ``ADAPTER_MISSING`` rather than being turned
    into a half-registered bridge: a sport that cannot import its adapter must
    stay MODEL_UNAVAILABLE, not become a route that fails at score time.
    """
    if os.getenv("WOW_V17_NFL_TEAM_EVENT_BRIDGE", "1") != "1":
        return False
    try:
        from v17.nfl_team_event_publication import score_nfl_team_event_request
    except Exception:  # noqa: BLE001 - absence is an audit answer, not a crash
        return False

    def scorer(req: Any, *, event_api: Any, canonical_hydration_required: bool = False) -> dict[str, Any]:
        return score_nfl_team_event_request(
            _base_runtime,
            req,
            event_api=event_api,
            canonical_hydration_required=canonical_hydration_required,
        )

    register_team_event_bridge(
        "NFL",
        adapter_name="V17_NFL_TEAM_EVENT_BRIDGE",
        controlling_specialist=NFL_CONTROLLING_SPECIALIST,
        scorer=scorer,
        required_inputs=TEAM_EVENT_INPUT_CONTRACTS["NFL"],
        # The NFL publication chain owns its own canonical acquisition, input
        # resolution and governed-package construction, exactly as MLB does.
        # Re-validating it here would apply a second, different contract.
        standard_package_validation=False,
        # The fitted bundle trains on regular-season cohorts (2021-2023 train,
        # 2024 calibration, 2025 validation) and carries no preseason or playoff
        # calibration evidence, so it is registered for regular season only.
        supported_regimes=(REGULAR_SEASON,),
    )
    return True


def _register_nba_bridge_if_available() -> bool:
    """Additive registration for the fitted NBA current-pregame bridge.

    NBA has an independent fitted basketball candidate/training/calibration
    pipeline, official event and team identity, and a pregame scorer. If the
    adapter or scorer cannot be imported, the bridge is not registered and the
    route fails closed.
    """
    if os.getenv("WOW_V17_NBA_TEAM_EVENT_BRIDGE", "1") != "1":
        return False
    try:
        from v17.nba_current_pregame_scorer import score_nba_team_event_request
    except Exception:  # noqa: BLE001 - absence is an audit answer, not a crash
        return False

    def scorer(req: Any, *, event_api: Any, canonical_hydration_required: bool = True) -> dict[str, Any]:
        # The shared dispatcher's historical default can explicitly forward
        # False despite this wrapper's True default. No NBA caller-evidence
        # shortcut is certified; force server hydration on every registered path.
        return score_nba_team_event_request(
            req,
            event_api=event_api,
            canonical_hydration_required=True,
        )

    register_team_event_bridge(
        "NBA",
        adapter_name="V17_NBA_TEAM_EVENT_BRIDGE",
        controlling_specialist="NBA_GAME_WIN_PROBABILITY_EXPERT_V1",
        scorer=scorer,
        required_inputs=TEAM_EVENT_INPUT_CONTRACTS["NBA"],
        standard_package_validation=False,
        supported_regimes=(REGULAR_SEASON,),
    )
    return True


def _frozen_forward_forecast(
    req: Any, *, sport: str, event_api: Any
) -> tuple[dict[str, Any] | None, str | None]:
    """The frozen candidate's own stored pregame forecast, or the typed reason not.

    Read-only fallback for a sport whose live hydration or certified artifact is
    absent. It never rescores, certifies or publishes; the caller keeps its
    original typed failure whenever this returns a reason.
    """
    try:
        from v17.forward_capture_serving import ForwardCaptureUnavailable, load_frozen_forecast
    except Exception:  # noqa: BLE001 - absence is a typed reason, not a crash
        return None, "FORWARD_CAPTURE_SERVING_UNAVAILABLE"
    try:
        return load_frozen_forecast(req, sport=sport, event_api=event_api), None
    except ForwardCaptureUnavailable as exc:
        return None, exc.code
    except Exception as exc:  # noqa: BLE001 - keep the bridge's own typed hold
        _LOGGER.warning("FORWARD_CAPTURE_SERVING_FAILED sport=%s error_type=%s", sport, type(exc).__name__)
        return None, "FORWARD_CAPTURE_SERVING_FAILED"


def _validated_ncaab_server_hydration(req: Any, event_api: Any) -> tuple[dict[str, Any], str] | None:
    """Accept pregame features only from an authenticated server-owned producer.

    This is input evidence, not fitted-model certification or publication.
    Caller-supplied sport_specific_evidence is deliberately never consulted.
    """
    hydrate = getattr(event_api, "hydrate_ncaab_features", None)
    if not callable(hydrate):
        return None
    try:
        package = hydrate(req)
    except Exception:
        return None
    if not isinstance(package, Mapping):
        return None
    features, audit = package.get("features"), package.get("feature_audit")
    if not isinstance(features, Mapping) or not features or not isinstance(audit, Mapping):
        return None
    source_id = package.get("source_snapshot_id")
    if not isinstance(source_id, str) or not source_id.strip():
        return None
    if (audit.get("server_owned") is not True
            or audit.get("timestamp_attestation") != "VERIFIED"
            or audit.get("source_replay_status") != "RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS"):
        return None
    for name in ("official_event_id", "home_team", "away_team"):
        if str(package.get(name) or "").strip() != str(getattr(req, name, "") or "").strip():
            return None
    try:
        start = datetime.fromisoformat(str(getattr(req, "event_start_time_utc", "")).replace("Z", "+00:00"))
        observed = datetime.fromisoformat(str(audit.get("as_of") or "").replace("Z", "+00:00"))
        if start.tzinfo is None or observed.tzinfo is None:
            return None
        now = datetime.now(timezone.utc)
        if observed > now or observed >= start or start <= now:
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    return dict(features), source_id.strip()


def score_ncaab_team_event_request(
    req: Any,
    *,
    event_api: Any = None,
    canonical_hydration_required: bool = True,
) -> dict[str, Any]:
    """Governed scoring entrypoint for NCAA men's basketball team events."""
    scout_research_barrier = _base_runtime._run_mandatory_scout_research(req)
    # Existing hydrate_pregame(event, settled_games) is research-only, and
    # caller-provided features have no canonical acquisition authority.
    # Only the backend's server-owned hydrate_ncaab_features(req) may pass.
    hydrated = _validated_ncaab_server_hydration(req, event_api)
    if hydrated is None:
        forecast, forecast_reason = _frozen_forward_forecast(req, sport="NCAAB", event_api=event_api)
        if forecast is not None:
            return forecast
        raise _model_failure_detail(
            req,
            code=MODEL_INPUTS_INSUFFICIENT,
            blocker="NCAAB_CANONICAL_SERVER_HYDRATION_UNAVAILABLE",
            status_code=422,
            extra={
                "forward_capture_status": forecast_reason,
                "model_invoked": False,
                "canonical_hydration_required": canonical_hydration_required,
                "scout_barrier_passed": bool(scout_research_barrier.get("pass_scout_research_barrier")),
            },
        )

    features, source_snapshot_id = hydrated

    return {
        "candidate_id": str(getattr(req, "event_key", "") or getattr(req, "official_event_id", "") or ""),
        "sport": "NCAAB",
        "league": getattr(req, "league", "NCAAB"),
        "official_event_id": str(getattr(req, "official_event_id", "")),
        "event_key": str(getattr(req, "event_key", "") or getattr(req, "official_event_id", "") or ""),
        "event_start_time_utc": str(getattr(req, "event_start_time_utc", "")),
        "home_team": str(getattr(req, "home_team", "")),
        "away_team": str(getattr(req, "away_team", "")),
        "controlling_specialist": "NCAAB_GAME_WIN_PROBABILITY_EXPERT_V1",
        "model_family": "NCAAB_RESULT_FORM_LOGIT_V1",
        "canonical_hydration_verified": True,
        "source_snapshot_id": source_snapshot_id,
        "code": "MODEL_RESEARCH_ONLY_HOLD",
        "model_status": "MODEL_RESEARCH_ONLY_HOLD",
        "blockers": ["NCAAB_MODEL_CANDIDATE_UNCERTIFIED", "OFFICIAL_PUBLICATION_NOT_CERTIFIED"],
        "terminal_label": "MODEL_RESEARCH_ONLY_HOLD",
        "global_terminal_authority": "V17_TERMINAL_REDUCER",
        "model_invoked": False,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def _register_ncaab_bridge_if_available() -> bool:
    """Register the fitted NCAAB bridge when available."""
    if os.getenv("WOW_V17_NCAAB_TEAM_EVENT_BRIDGE", "1") != "1":
        return False

    register_team_event_bridge(
        "NCAAB",
        adapter_name="V17_NCAAB_TEAM_EVENT_BRIDGE",
        controlling_specialist="NCAAB_GAME_WIN_PROBABILITY_EXPERT_V1",
        scorer=score_ncaab_team_event_request,
        required_inputs=TEAM_EVENT_INPUT_CONTRACTS.get("NCAAB", ("official_event_id", "home_team", "away_team")),
        standard_package_validation=False,
        supported_regimes=(REGULAR_SEASON,),
    )
    return True


def score_ncaaf_team_event_request(
    req: Any,
    *,
    event_api: Any = None,
    canonical_hydration_required: bool = True,
) -> dict[str, Any]:
    """Governed NCAAF scoring from a server-owned immutable pregame snapshot.

    Caller-provided feature maps are never scored. The only live path reads
    ``wow_ncaaf_latest_event_features``, verifies its provenance manifest and
    refreshed current-context receipts, applies the active governed static
    calibrator, and keeps dynamic lower-bound publication blocked until
    independently certified bounds exist.
    """
    scout_research_barrier = _base_runtime._run_mandatory_scout_research(req)
    evidence = getattr(req, "sport_specific_evidence", None)
    evidence_map = dict(evidence) if isinstance(evidence, Mapping) else {}

    get_client = getattr(event_api, "get_client", None)
    client = get_client() if callable(get_client) else getattr(event_api, "client", None)
    if client is None and (hasattr(event_api, "table") or hasattr(event_api, "rpc")):
        client = event_api

    scout_passed = bool(scout_research_barrier.get("pass_scout_research_barrier"))
    artifact = None
    if client is not None:
        try:
            from ncaaf_fitted_provider import (
                NCAAFFittedProviderUnavailable,
                resolve_certified_artifact,
            )
            artifact = resolve_certified_artifact(
                client, feature_schema_version="NCAAF_FEATURES_V1"
            )
        except NCAAFFittedProviderUnavailable as exc:
            # Preserve the provider's native typed classification. Only an
            # explicit no-artifact answer may fall back to the frozen forecast.
            if exc.code != "NCAAF_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND":
                unavailable_codes = {
                    "NCAAF_BUNDLE_NOT_CERTIFIED",
                    "NCAAF_ARTIFACT_NOT_PUBLISHABLE",
                    "NCAAF_PROVIDER_IDENTITY_MISMATCH",
                    "NCAAF_FEATURE_SCHEMA_MISMATCH",
                    "NCAAF_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND",
                }
                failure_code = (
                    MODEL_UNAVAILABLE if exc.code in unavailable_codes else MODEL_SCORER_FAILED
                )
                raise _model_failure_detail(
                    req,
                    code=failure_code,
                    blocker=exc.code,
                    status_code=409 if failure_code == MODEL_UNAVAILABLE else 503,
                    extra={
                        "model_invoked": False,
                        "canonical_hydration_required": canonical_hydration_required,
                        "scout_barrier_passed": scout_passed,
                    },
                ) from exc
            artifact = None
        except Exception as exc:
            raise _model_failure_detail(
                req,
                code=MODEL_SCORER_FAILED,
                blocker=f"NCAAF_ARTIFACT_RESOLUTION_FAILED:{type(exc).__name__}",
                status_code=503,
                extra={
                    "model_invoked": False,
                    "canonical_hydration_required": canonical_hydration_required,
                    "error_type": type(exc).__name__,
                    "scout_barrier_passed": scout_passed,
                },
            ) from exc

    if artifact is None:
        forecast, forecast_reason = _frozen_forward_forecast(req, sport="NCAAF", event_api=event_api)
        if forecast is not None:
            return forecast
        raise _model_failure_detail(
            req,
            code=MODEL_UNAVAILABLE,
            blocker="NCAAF_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND",
            status_code=409,
            extra={
                "forward_capture_status": forecast_reason,
                "model_invoked": False,
                "canonical_hydration_required": canonical_hydration_required,
                "scout_barrier_passed": scout_passed,
            },
        )

    official_event_id = str(getattr(req, "official_event_id", "") or "").strip()
    home_team = str(getattr(req, "home_team", "") or "").strip()
    away_team = str(getattr(req, "away_team", "") or "").strip()
    event_start_time = str(
        getattr(req, "event_start_time_utc", "") or getattr(req, "event_start_time", "") or ""
    ).strip()
    if not official_event_id or not home_team or not away_team or not event_start_time:
        raise _model_failure_detail(
            req,
            code=MODEL_INPUTS_INSUFFICIENT,
            blocker="NCAAF_EVENT_IDENTITY_INCOMPLETE",
            status_code=422,
            extra={
                "model_invoked": False,
                "canonical_hydration_required": canonical_hydration_required,
                "scout_barrier_passed": scout_passed,
            },
        )
    if client is None:
        raise _model_failure_detail(
            req,
            code=MODEL_INPUTS_INSUFFICIENT,
            blocker="NCAAF_CANONICAL_SERVER_HYDRATION_UNAVAILABLE",
            status_code=422,
            extra={
                "model_invoked": False,
                "canonical_hydration_required": canonical_hydration_required,
                "scout_barrier_passed": scout_passed,
            },
        )

    expected_manifest = str(evidence_map.get("expected_source_manifest_sha256") or "").strip().lower()
    current_context = evidence_map.get("current_context")
    if not isinstance(current_context, Mapping):
        raise _model_failure_detail(
            req,
            code=MODEL_INPUTS_INSUFFICIENT,
            blocker="NCAAF_CURRENT_EVENT_CONTEXT_REFRESH_REQUIRED",
            status_code=422,
            extra={
                "model_invoked": False,
                "canonical_hydration_required": canonical_hydration_required,
                "scout_barrier_passed": scout_passed,
            },
        )

    if len(expected_manifest) != 64 or any(ch not in "0123456789abcdef" for ch in expected_manifest):
        raise _model_failure_detail(
            req,
            code=MODEL_INPUTS_INSUFFICIENT,
            blocker="NCAAF_SOURCE_MANIFEST_MISMATCH",
            status_code=422,
            extra={
                "model_invoked": False,
                "canonical_hydration_required": canonical_hydration_required,
                "scout_barrier_passed": scout_passed,
            },
        )

    try:
        from ncaaf_event_feature_handoff import (
            NCAAFEventFeatureHandoffUnavailable,
            score_current_event_snapshot,
        )
        from ncaaf_fitted_provider import NCAAFInferenceRequest
        from ncaaf_logistic_adapter import logistic_adapter

        def _score_resolved_artifact(
            _db: Any,
            *,
            request: NCAAFInferenceRequest,
            features: Mapping[str, Any],
        ) -> Any:
            return logistic_adapter(artifact, request, features)

        scored = score_current_event_snapshot(
            client,
            official_event_id=official_event_id,
            event_start_time=event_start_time,
            home_team=home_team,
            away_team=away_team,
            expected_source_manifest_sha256=expected_manifest,
            current_context=current_context,
            scorer=_score_resolved_artifact,
        )
    except NCAAFEventFeatureHandoffUnavailable as exc:
        handoff_code = str(exc.code)
        detail = str(getattr(exc, "detail", "") or "")
        if not detail and str(exc) != handoff_code:
            detail = str(exc)
        if handoff_code.startswith("NCAAF_"):
            blocker = handoff_code
        elif detail and detail != handoff_code:
            blocker = detail
        else:
            blocker = handoff_code
        unavailable_codes = {
            "NCAAF_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND",
            "NCAAF_CERTIFIED_CALIBRATOR_NOT_FOUND",
            "NCAAF_CALIBRATION_HEALTH_NOT_PASS",
            "NCAAF_CALIBRATION_SAMPLE_INSUFFICIENT",
            "NCAAF_CALIBRATOR_REGISTRY_UNAVAILABLE",
            "NCAAF_CALIBRATOR_MODEL_VERSION_MISMATCH",
            "NCAAF_CALIBRATOR_VERSION_MISSING",
        }
        scorer_failure_codes = {
            "NCAAF_STATIC_CALIBRATION_FAILED",
            "NCAAF_CALIBRATOR_PAYLOAD_INVALID",
            "NCAAF_CALIBRATOR_BIN_INVALID",
            "NCAAF_CALIBRATOR_EMPTY",
            "NCAAF_CALIBRATION_METHOD_UNSUPPORTED",
            "NCAAF_RAW_PROBABILITY_INVALID",
            "NCAAF_CALIBRATED_PROBABILITY_INVALID",
        }
        if handoff_code == "MODEL_UNAVAILABLE":
            failure_code, status_code = MODEL_UNAVAILABLE, 409
        elif handoff_code == "MODEL_OUTPUT_INVALID":
            failure_code, status_code = MODEL_OUTPUT_INVALID, 500
        elif handoff_code == "MODEL_SCORER_FAILED":
            failure_code, status_code = MODEL_SCORER_FAILED, 503
            if detail and not detail.startswith("NCAAF_"):
                blocker = f"NCAAF_SCORER_FAILED:{detail}"
        elif handoff_code in unavailable_codes:
            failure_code, status_code = MODEL_UNAVAILABLE, 409
        elif handoff_code in scorer_failure_codes:
            failure_code, status_code = MODEL_SCORER_FAILED, 500
        else:
            failure_code, status_code = MODEL_INPUTS_INSUFFICIENT, 422
        raise _model_failure_detail(
            req,
            code=failure_code,
            blocker=blocker,
            status_code=status_code,
            extra={
                "model_invoked": False,
                "canonical_hydration_required": canonical_hydration_required,
                "handoff_code": handoff_code,
                "handoff_detail": detail,
                "scout_barrier_passed": scout_passed,
            },
        ) from exc

    calibrated_home = float(scored["static_calibrated_home_probability"])
    calibrated_away = round(1.0 - calibrated_home, 12)
    blockers = list(dict.fromkeys([
        "NCAAF_MODEL_CANDIDATE_UNCERTIFIED",
        "OFFICIAL_PUBLICATION_NOT_CERTIFIED",
        *[str(value) for value in (scored.get("blockers") or []) if str(value).strip()],
    ]))
    source_manifest = str(scored.get("source_manifest_sha256") or "")
    return {
        "candidate_id": str(getattr(req, "event_key", "") or official_event_id or ""),
        "sport": "NCAAF",
        "league": getattr(req, "league", "NCAAF"),
        "official_event_id": official_event_id,
        "event_key": str(getattr(req, "event_key", "") or official_event_id or ""),
        "event_start_time_utc": event_start_time,
        "home_team": home_team,
        "away_team": away_team,
        "controlling_specialist": "NCAAF_GAME_WIN_PROBABILITY_EXPERT_V1",
        "model_family": "NCAAF_LOGISTIC_V1",
        "model_version": artifact.model_artifact_version,
        "model_artifact_version": artifact.model_artifact_version,
        "model_artifact_checksum": artifact.artifact_checksum,
        "calibration_method": str(scored.get("calibration_method") or artifact.calibration_method),
        "calibration_version": str(scored.get("calibrator_version") or artifact.calibrator_version),
        "calibration_training_n": int(scored.get("calibration_training_n") or artifact.calibration_training_n),
        "raw_home_probability": float(scored["raw_home_probability"]),
        "raw_away_probability": float(scored["raw_away_probability"]),
        "static_calibrated_home_probability": calibrated_home,
        "static_calibration_lower_diagnostic": scored.get("static_calibration_lower_diagnostic"),
        "static_calibration_upper_diagnostic": scored.get("static_calibration_upper_diagnostic"),
        "calibrated_probability": calibrated_home,
        "calibrated_home_probability": calibrated_home,
        "calibrated_away_probability": calibrated_away,
        "calibrated_lower_bound": None,
        "calibrated_upper_bound": None,
        "source_manifest_sha256": source_manifest or None,
        "source_snapshot_id": f"ncaaf-snapshot:{source_manifest}" if source_manifest else None,
        "canonical_hydration_verified": True,
        "code": "MODEL_RESEARCH_ONLY_HOLD",
        "model_status": "MODEL_RESEARCH_ONLY_HOLD",
        "blockers": blockers,
        "terminal_label": "MODEL_RESEARCH_ONLY_HOLD",
        "global_terminal_authority": "V17_TERMINAL_REDUCER",
        "model_invoked": True,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def _register_ncaaf_bridge_if_available() -> bool:
    """Register the fitted NCAAF bridge when available."""
    if os.getenv("WOW_V17_NCAAF_TEAM_EVENT_BRIDGE", "1") != "1":
        return False

    register_team_event_bridge(
        "NCAAF",
        adapter_name="V17_NCAAF_TEAM_EVENT_BRIDGE",
        controlling_specialist="NCAAF_GAME_WIN_PROBABILITY_EXPERT_V1",
        scorer=score_ncaaf_team_event_request,
        required_inputs=TEAM_EVENT_INPUT_CONTRACTS.get("NCAAF", ("official_event_id", "home_team", "away_team")),
        standard_package_validation=False,
        supported_regimes=(REGULAR_SEASON,),
    )
    return True


def install_team_event_bridge_runtime() -> dict[str, Any]:
    """Install the authoritative production registry exactly once."""
    global _INSTALLED
    if _INSTALLED:
        return {
            "status": "ALREADY_INSTALLED",
            "team_event_bridges": team_event_bridge_health(),
            "can_execute": False,
        }

    # MLB is the only bridge currently backed by a certified production path.
    register_team_event_bridge(
        "MLB",
        adapter_name="V17_MLB_TEAM_EVENT_BRIDGE",
        controlling_specialist=CERTIFIED_TEAM_EVENT_SPORTS["MLB"],
        scorer=_ORIGINAL_BASE_SCORE,
        required_inputs=TEAM_EVENT_INPUT_CONTRACTS["MLB"],
        # Existing MLB runtime owns canonical hydration and its two-outcome
        # home/away package validator; do not re-interpret that mature contract.
        standard_package_validation=False,
    )

    # NFL has a fitted outright-win bundle, a sport-specific evidence adapter, a
    # governed publication chain and its own acceptance tests, all reachable
    # from this process. It was already wired as an additive wrapper keyed on a
    # narrow sport alias, which meant the registry — and therefore /health —
    # reported NFL as unavailable while NFL scoring actually worked, and a
    # request naming sport="FOOTBALL" missed the wrapper entirely.
    #
    # Registering it makes one registry the single answer for both. This does
    # not certify an NFL specialist artifact: champion promotion stays a runtime
    # condition, and with no promoted champion the scorer still fails closed as
    # MODEL_UNAVAILABLE at score time.
    _register_nfl_bridge_if_available()
    _register_nba_bridge_if_available()
    _register_ncaab_bridge_if_available()
    _register_ncaaf_bridge_if_available()

    _base_runtime.score_team_event_request = score_registered_team_event_request
    _install_health_overlay()
    _INSTALLED = True
    return {
        "status": "INSTALLED",
        "team_event_bridges": team_event_bridge_health(),
        "can_execute": False,
    }


__all__ = [
    "CAN_EXECUTE",
    "DISCOVERY_ONLY_LABEL",
    "NO_VERIFIED_THREE_TEAM_PARLAY",
    "TEAM_EVENT_BRIDGES",
    "TeamEventBridgeRegistration",
    "discovery_only_candidate",
    "install_team_event_bridge_runtime",
    "missing_bridge_inputs",
    "register_team_event_bridge",
    "score_ncaab_team_event_request",
    "score_ncaaf_team_event_request",
    "score_registered_team_event_request",
    "team_event_bridge_health",
    "offline_prop_producer_health",
    "score_offline_prop_via_v17",
    "unregister_team_event_bridge",
    "verified_three_team_parlay_status",
]
