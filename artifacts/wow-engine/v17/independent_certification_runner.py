"""Read-only independent certification runner (WOW-MTCE-001).

Verifies candidate receipts without self-certification or auto-promotion.
Reuses ``challenger_evaluator`` for champion-vs-challenger comparisons and
existing sport replay modules when a DB handle is supplied. Fail-closed;
``can_execute`` remains false.

Phase-2 gates (CERT-001..005):
- Temporal leakage requires nonempty route-bound evidence, aware UTC timestamps,
  and strictly earlier feature_as_of vs event_start_time.
- Independent replay must bind the actual candidate under evaluation.
- Calibration/bounds require independently verified evidence, not booleans.
- Retrospective chronological holdout is never labeled prospective.
- Any failed section forces prospective_certification_eligible=false.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping, Sequence

from v17.challenger_evaluator import EvaluatorInputError, NO_POLICY, evaluate

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
RUNNER_VERSION = "V17_INDEPENDENT_CERTIFICATION_RUNNER_V2"
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SHA40 = re.compile(r"^[0-9a-f]{40}$")

REPLAY_READY = "REPLAY_EVIDENCE_READY_FOR_INDEPENDENT_REVIEW"
REPLAY_INCOMPLETE = "REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE"
REPLAY_BLOCKED = "NUMERICAL_REPLAY_BLOCKED"
RETROSPECTIVE_COHORTS = frozenset(
    {
        "HISTORICAL_REPLAY",
        "RETROSPECTIVE_CHRONOLOGICAL_HOLDOUT",
        "RETROSPECTIVE_HOLDOUT",
        "CHRONOLOGICAL_HOLDOUT",
    }
)
PROSPECTIVE_COHORTS = frozenset({"PROSPECTIVE_HOLDOUT", "PROSPECTIVE", "FORWARD_PROSPECTIVE"})

# Positive allowlists — labels alone never satisfy.
APPROVED_CALIBRATION_METHODS = frozenset(
    {
        "PLATT",
        "PLATT_SCALING",
        "ISOTONIC",
        "BETA",
        "TEMPERATURE_SCALING",
        "IDENTITY",
        "IDENTITY_CALIBRATOR_V1",
    }
)
RESEARCH_RAW_ONLY_METHODS = frozenset(
    {
        "",
        "NONE_RAW_ONLY_RESEARCH",
        "IDENTITY_RAW_PROBABILITY_V1",
        "NONE",
    }
)
APPROVED_LOWER_BOUND_METHODS = frozenset(
    {
        "HOLDOUT_BOOTSTRAP_CI",
        "DATE_CLUSTER_BOOTSTRAP_CI",
        "CONFORMAL_LOWER_BOUND",
        "GOVERNED_RELIABILITY_BOUND_V1",
    }
)
APPROVED_COMPARISON_RECOMMENDATIONS = frozenset(
    {
        "ADOPT_CHALLENGER_PENDING_REVIEW",
        "KEEP_INCUMBENT",
        "EXTEND_SHADOW",
        "SPLIT_DECISION_REQUIRES_REVIEW",
    }
)
REQUIRED_REPLAY_BINDINGS = (
    "model_artifact_version",
    "artifact_checksum",
    "training_dataset_hash",
    "training_code_sha",
    "calibrator_version",
    "calibrator_digest",
    "route_key",
    "feature_schema_version",
    "independent_receipt_sha256",
)
REQUIRED_PROSPECTIVE_ROW_FIELDS = (
    "event_id",
    "immutable_pregame_receipt_id",
    "forecast_at",
    "model_artifact_version",
    "calibrator_version",
    "feature_snapshot_id",
    "settlement_receipt_id",
    "outcome",
)
REQUIRED_LEAKAGE_IDENTITY_FIELDS = (
    "sport",
    "market",
    "event_id",
    "feature_snapshot_id",
    "candidate_artifact_version",
)


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(payload: Any) -> str:
    return sha256(_canonical(payload).encode()).hexdigest()


def _packet(
    *,
    status: str,
    code: str | None = None,
    checks: Mapping[str, Any] | None = None,
    comparison: Mapping[str, Any] | None = None,
    replay: Mapping[str, Any] | None = None,
    eligibility: Mapping[str, Any] | None = None,
    force_ineligible: bool = False,
) -> dict[str, Any]:
    eligibility_body = dict(eligibility or {})
    if force_ineligible or status == "HOLD" or code:
        eligibility_body["eligible"] = False
        if eligibility_body.get("status") in {None, "", "CERTIFICATION_ELIGIBLE_PENDING_INDEPENDENT_REVIEW"}:
            eligibility_body["status"] = "NOT_CERTIFICATION_ELIGIBLE"
        blockers = list(eligibility_body.get("blockers") or [])
        if code and code not in blockers:
            blockers.append(str(code))
        eligibility_body["blockers"] = blockers
    body = {
        "runner_version": RUNNER_VERSION,
        "status": status,
        "code": code,
        "checks": dict(checks or {}),
        "champion_challenger": dict(comparison or {}),
        "replay": dict(replay or {}),
        "certification_eligibility": eligibility_body,
        "prospective_certification_eligible": bool(eligibility_body.get("eligible") is True),
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "production_acceptance_status": "NOT_PERFORMED",
        "can_execute": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }
    # CERT-005: top-level eligibility must never disagree with nested packet.
    if body["prospective_certification_eligible"] and (
        status == "HOLD" or code or eligibility_body.get("eligible") is not True
    ):
        body["prospective_certification_eligible"] = False
        eligibility_body["eligible"] = False
        eligibility_body["status"] = "NOT_CERTIFICATION_ELIGIBLE"
        body["certification_eligibility"] = eligibility_body
    body["certification_receipt_sha256"] = _sha256(body)
    return body


def _parse_aware_utc(value: Any, *, field: str, row_id: str) -> tuple[datetime | None, str | None]:
    token = str(value or "").strip()
    if not token:
        return None, f"{row_id}:{field}:MISSING_TIMESTAMP"
    # Reject obvious naive ISO without offset (no Z and no +/-hh:mm).
    if "T" in token and not token.endswith("Z") and "+" not in token[10:] and token.count("-") <= 2:
        # Still allow date-only? No — require full aware instant.
        try:
            parsed = datetime.fromisoformat(token)
        except ValueError:
            return None, f"{row_id}:{field}:MALFORMED_TIMESTAMP"
        if parsed.tzinfo is None:
            return None, f"{row_id}:{field}:NAIVE_TIMESTAMP"
    try:
        parsed = datetime.fromisoformat(token.replace("Z", "+00:00"))
    except ValueError:
        return None, f"{row_id}:{field}:MALFORMED_TIMESTAMP"
    if parsed.tzinfo is None:
        return None, f"{row_id}:{field}:NAIVE_TIMESTAMP"
    return parsed.astimezone(timezone.utc), None


def detect_row_leakage(
    rows: Sequence[Mapping[str, Any]] | None,
    *,
    route_key: str | None = None,
    allow_forecast_at_as_event_start: bool = False,
    require_route_identity: bool | None = None,
) -> dict[str, Any]:
    """CERT-001: fail closed on missing/naive/malformed timing or feature leakage.

    Empty inputs are NOT leakage-free. Timestamp pairs alone do not authorize an
    arbitrary route — when a route_key (or require_route_identity) is supplied,
    each row must bind sport/market/event/feature snapshot/candidate artifact.
    """
    reasons: list[str] = []
    violations: list[str] = []
    seen_ids: set[str] = set()
    duplicate_ids: list[str] = []
    reconciled = 0
    bind_identity = bool(route_key) if require_route_identity is None else bool(require_route_identity)

    if rows is None:
        return {
            "leakage_free": False,
            "leakage_violations": [],
            "row_count": 0,
            "reconciled_row_count": 0,
            "typed_reasons": ["CERT_LEAKAGE_INPUTS_MISSING"],
            "route_key": route_key,
            "status": "HOLD",
            "code": "CERT_LEAKAGE_INPUTS_MISSING",
        }
    if len(rows) == 0:
        return {
            "leakage_free": False,
            "leakage_violations": [],
            "row_count": 0,
            "reconciled_row_count": 0,
            "typed_reasons": ["CERT_LEAKAGE_EMPTY_ROWS"],
            "route_key": route_key,
            "status": "HOLD",
            "code": "CERT_LEAKAGE_EMPTY_ROWS",
        }

    route_parts = str(route_key or "").split(".")
    expected_sport = route_parts[0].upper() if len(route_parts) >= 1 and route_parts[0] else None
    expected_surface = route_parts[1].upper() if len(route_parts) >= 2 else None
    expected_market = route_parts[2].upper() if len(route_parts) >= 3 else None

    for index, raw in enumerate(rows):
        if not isinstance(raw, Mapping):
            reasons.append(f"row[{index}]:NOT_A_MAPPING")
            continue
        row_id = str(raw.get("row_id") or raw.get("event_id") or "").strip()
        if not row_id:
            reasons.append(f"row[{index}]:MISSING_ROW_IDENTITY")
            continue
        if row_id in seen_ids:
            duplicate_ids.append(row_id)
            reasons.append(f"{row_id}:DUPLICATE_ROW_IDENTITY")
            continue
        seen_ids.add(row_id)

        if bind_identity:
            missing_identity = [
                field
                for field in REQUIRED_LEAKAGE_IDENTITY_FIELDS
                if not str(raw.get(field) or "").strip()
            ]
            if missing_identity:
                reasons.append(f"{row_id}:MISSING_ROUTE_IDENTITY:{','.join(missing_identity)}")
                continue
            sport = str(raw.get("sport") or "").strip().upper()
            market = str(raw.get("market") or "").strip().upper()
            surface = str(raw.get("surface") or raw.get("stat") or "").strip().upper()
            if expected_sport and sport != expected_sport:
                reasons.append(f"{row_id}:ROUTE_SPORT_MISMATCH")
                continue
            if expected_market and market != expected_market:
                reasons.append(f"{row_id}:ROUTE_MARKET_MISMATCH")
                continue
            if expected_surface and surface and expected_surface not in {surface, "TEAM_EVENT", "PROP"}:
                # Surface may be encoded as TEAM_EVENT vs WINNER market; only flag hard conflicts.
                if expected_surface == "PROP" and surface not in {"PROP", market}:
                    reasons.append(f"{row_id}:ROUTE_SURFACE_MISMATCH")
                    continue
            row_route = str(raw.get("route_key") or "").strip()
            if row_route and route_key and row_route != route_key:
                reasons.append(f"{row_id}:ROUTE_KEY_MISMATCH")
                continue

        if "event_start_time" not in raw and "forecast_at" in raw and not allow_forecast_at_as_event_start:
            reasons.append(f"{row_id}:FORECAST_AT_SUBSTITUTED_FOR_EVENT_START")
            continue
        event_raw = raw.get("event_start_time")
        if event_raw in (None, "") and allow_forecast_at_as_event_start:
            event_raw = raw.get("forecast_at")
        feature_dt, feature_err = _parse_aware_utc(raw.get("feature_as_of"), field="feature_as_of", row_id=row_id)
        event_dt, event_err = _parse_aware_utc(event_raw, field="event_start_time", row_id=row_id)
        if feature_err:
            reasons.append(feature_err)
            continue
        if event_err:
            reasons.append(event_err)
            continue
        assert feature_dt is not None and event_dt is not None
        if feature_dt >= event_dt:
            violations.append(row_id)
            reasons.append(f"{row_id}:FEATURE_AS_OF_NOT_STRICTLY_BEFORE_EVENT_START")
            continue
        reconciled += 1

    leakage_free = (
        reconciled == len(rows)
        and not violations
        and not reasons
        and not duplicate_ids
    )
    code = None if leakage_free else (
        "CERT_TEMPORAL_LEAKAGE" if violations else "CERT_LEAKAGE_EVIDENCE_INVALID"
    )
    return {
        "leakage_free": leakage_free,
        "leakage_violations": violations,
        "row_count": len(rows),
        "reconciled_row_count": reconciled,
        "duplicate_row_ids": duplicate_ids,
        "typed_reasons": reasons,
        "route_key": route_key,
        "route_identity_required": bind_identity,
        "status": "LEAKAGE_CHECK_PASS" if leakage_free else "HOLD",
        "code": code,
    }


def _finite_metric(value: Any, *, name: str, lo: float | None = 0.0, hi: float | None = 1.0) -> str | None:
    """Return a typed blocker code when a calibration metric is missing/invalid."""
    if value is None:
        return f"CERT_CALIBRATION_METRIC_MISSING:{name}"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return f"CERT_CALIBRATION_METRIC_MALFORMED:{name}"
    if number != number or number in {float("inf"), float("-inf")}:
        return f"CERT_CALIBRATION_METRIC_NONFINITE:{name}"
    if lo is not None and number < lo:
        return f"CERT_CALIBRATION_METRIC_OUT_OF_RANGE:{name}"
    if hi is not None and number > hi:
        return f"CERT_CALIBRATION_METRIC_OUT_OF_RANGE:{name}"
    return None


def _parse_sample_count(value: Any) -> tuple[int | None, str | None]:
    if value is None or value is False:
        return None, "CERT_CALIBRATION_SAMPLE_MISSING"
    if isinstance(value, bool):
        return None, "CERT_CALIBRATION_SAMPLE_MALFORMED"
    if isinstance(value, int):
        return value, None
    if isinstance(value, float):
        if value != value or value in {float("inf"), float("-inf")} or not value.is_integer():
            return None, "CERT_CALIBRATION_SAMPLE_MALFORMED"
        return int(value), None
    token = str(value).strip()
    if not token or not token.isdigit():
        return None, "CERT_CALIBRATION_SAMPLE_MALFORMED"
    return int(token), None


def verify_calibration_and_bounds(candidate: Mapping[str, Any] | None) -> dict[str, Any]:
    """CERT-003: independently verify calibration/bounds; ignore boolean flags alone."""
    blockers: list[str] = []
    evidence = dict((candidate or {}).get("evidence") or {})
    artifact = dict((candidate or {}).get("artifact") or {})
    calibrator = artifact.get("calibrator_payload") if isinstance(artifact.get("calibrator_payload"), Mapping) else {}
    method = str(calibrator.get("method") or "").strip().upper()
    candidate_model = str(
        artifact.get("model_artifact_version")
        or (artifact.get("artifact_payload") or {}).get("model_artifact_version")
        or evidence.get("model_artifact_version")
        or ""
    ).strip()

    # Boolean flags are never sufficient.
    if evidence.get("calibration_evidence") is True and not calibrator:
        blockers.append("CERT_CALIBRATION_BOOLEAN_WITHOUT_ARTIFACT")
    if evidence.get("lower_bound_evidence") is True and not (
        isinstance(calibrator.get("lower_bound"), Mapping)
        or isinstance(evidence.get("lower_bound_packet"), Mapping)
        or isinstance(artifact.get("lower_bound_payload"), Mapping)
    ):
        blockers.append("CERT_BOUNDS_BOOLEAN_WITHOUT_EVIDENCE")

    if method in RESEARCH_RAW_ONLY_METHODS:
        # Raw-only research artifact is not certification calibration evidence.
        blockers.append("CERT_CALIBRATION_EVIDENCE_REQUIRED")
        # IDENTITY_RAW is uncalibrated research, not a supported IDENTITY calibrator.
        if method in {"IDENTITY_RAW_PROBABILITY_V1", "NONE_RAW_ONLY_RESEARCH", "NONE", ""}:
            blockers.append("CERT_UNCALIBRATED_RESEARCH_ARTIFACT")
    elif method not in APPROVED_CALIBRATION_METHODS:
        blockers.append("CERT_CALIBRATION_METHOD_UNSUPPORTED")
    else:
        # Supported IDENTITY calibrator is distinct from uncalibrated raw research.
        if method in {"IDENTITY", "IDENTITY_CALIBRATOR_V1"}:
            if calibrator.get("independent_identity_attested") is not True:
                blockers.append("CERT_IDENTITY_CALIBRATOR_UNVERIFIED")

        if calibrator.get("independent_verification_receipt") in (None, "", False) and evidence.get(
            "independent_calibration_receipt"
        ) in (None, "", False):
            blockers.append("CERT_CALIBRATION_INDEPENDENT_RECEIPT_REQUIRED")

        calib_dataset = str(
            calibrator.get("dataset_hash")
            or calibrator.get("calibration_dataset_hash")
            or evidence.get("calibration_dataset_hash")
            or ""
        ).lower()
        if _SHA256.fullmatch(calib_dataset) is None:
            blockers.append("CERT_CALIBRATION_DATASET_HASH_REQUIRED")
        calib_id = str(
            calibrator.get("calibrator_version")
            or calibrator.get("calibrator_id")
            or artifact.get("calibrator_version")
            or ""
        ).strip()
        if not calib_id:
            blockers.append("CERT_CALIBRATOR_IDENTITY_REQUIRED")
        model_bind = str(
            calibrator.get("model_artifact_version")
            or calibrator.get("bound_model_artifact_version")
            or ""
        ).strip()
        if not model_bind:
            blockers.append("CERT_CALIBRATOR_MODEL_BINDING_REQUIRED")
        elif candidate_model and model_bind != candidate_model:
            blockers.append("CERT_CALIBRATOR_MODEL_BINDING_MISMATCH")

        n, n_err = _parse_sample_count(
            calibrator.get("calibration_row_count", calibrator.get("fit_n"))
        )
        if n_err:
            blockers.append(n_err)
        elif n is not None and n < 200:
            blockers.append("CERT_CALIBRATION_SAMPLE_BELOW_MINIMUM")

        chrono = calibrator.get("chronological_separation") or evidence.get("calibration_chronological_separation")
        if chrono is not True:
            blockers.append("CERT_CALIBRATION_CHRONOLOGY_UNVERIFIED")

        metric_keys = ("brier", "log_loss", "ece", "calibrated_brier", "calibrated_log_loss")
        present = [(key, calibrator.get(key)) for key in metric_keys if calibrator.get(key) is not None]
        if not present:
            blockers.append("CERT_CALIBRATION_PERFORMANCE_MISSING")
        else:
            for key, value in present:
                hi = 1.0 if "brier" in key or key == "ece" else None
                err = _finite_metric(value, name=key, lo=0.0 if "brier" in key or key == "ece" else None, hi=hi)
                if err:
                    blockers.append(err)

    bounds = (
        calibrator.get("lower_bound")
        if isinstance(calibrator.get("lower_bound"), Mapping)
        else evidence.get("lower_bound_packet")
        if isinstance(evidence.get("lower_bound_packet"), Mapping)
        else artifact.get("lower_bound_payload")
        if isinstance(artifact.get("lower_bound_payload"), Mapping)
        else None
    )
    if bounds is None:
        blockers.append("CERT_LOWER_BOUND_EVIDENCE_REQUIRED")
    else:
        method_b = str(bounds.get("method") or bounds.get("decision") or "").strip().upper()
        if not method_b:
            blockers.append("CERT_LOWER_BOUND_METHOD_REQUIRED")
        elif method_b not in APPROVED_LOWER_BOUND_METHODS:
            blockers.append("CERT_LOWER_BOUND_METHOD_UNSUPPORTED")
        # reliability_gap alone is never attestation; require explicit reliability attestation
        # plus an approved method. Never invent lower bounds.
        if bounds.get("reliability_attested") is not True:
            blockers.append("CERT_LOWER_BOUND_RELIABILITY_UNVERIFIED")
        if bounds.get("independent_bound_receipt") in (None, "", False):
            blockers.append("CERT_LOWER_BOUND_INDEPENDENT_RECEIPT_REQUIRED")

    # Raw metrics must not be mislabeled as calibrated when method is raw-only.
    metrics = artifact.get("metrics") if isinstance(artifact.get("metrics"), Mapping) else {}
    if method in RESEARCH_RAW_ONLY_METHODS:
        if metrics.get("calibrated_brier") is not None and metrics.get("raw_brier") is None:
            blockers.append("CERT_RAW_ONLY_METRIC_LABELED_CALIBRATED")
        if (
            metrics.get("calibrated_brier") is not None
            and metrics.get("raw_brier") is not None
            and metrics.get("calibrated_brier") == metrics.get("raw_brier")
        ):
            # Reachable path: raw-only method still emitting calibrated_* equal to raw.
            blockers.append("CERT_CALIBRATED_METRIC_MISLABELED_RAW")

    # Deduplicate
    seen: set[str] = set()
    unique: list[str] = []
    for item in blockers:
        if item and item not in seen:
            seen.add(item)
            unique.append(item)

    ok = not unique
    return {
        "status": "CALIBRATION_BOUNDS_VERIFIED" if ok else "HOLD",
        "code": None if ok else unique[0],
        "blockers": unique,
        "method": method or None,
        "boolean_flags_insufficient": True,
        "approved_methods": sorted(APPROVED_CALIBRATION_METHODS),
    }


def assess_prospective_integrity(
    *,
    candidate: Mapping[str, Any] | None,
    paired_rows: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """CERT-004: block prospective claims without genuine per-observation pregame evidence.

    Empty prospective cohorts must not PASS. Candidate-wide booleans and bare
    per-row flags without immutable forecast receipts are insufficient.
    """
    blockers: list[str] = []
    evidence = dict((candidate or {}).get("evidence") or {})
    artifact = dict((candidate or {}).get("artifact") or {})
    candidate_model = str(
        artifact.get("model_artifact_version")
        or (artifact.get("artifact_payload") or {}).get("model_artifact_version")
        or ""
    ).strip()
    mislabeled = 0
    prospective_n = 0
    retrospective_n = 0
    incomplete_obs = 0

    if not paired_rows:
        blockers.append("CERT_PROSPECTIVE_COHORT_EMPTY")
    else:
        for raw in paired_rows:
            if not isinstance(raw, Mapping):
                blockers.append("CERT_PROSPECTIVE_ROW_NOT_A_MAPPING")
                continue
            cohort = str(raw.get("cohort") or "").upper()
            if cohort in PROSPECTIVE_COHORTS:
                prospective_n += 1
                # Candidate-wide boolean must never authorize a row.
                if evidence.get("immutable_pregame_receipt") is True and raw.get("immutable_pregame_receipt") is not True:
                    mislabeled += 1
                    blockers.append("CERT_PROSPECTIVE_CANDIDATE_WIDE_BOOLEAN_INSUFFICIENT")
                # Bare per-row flag without immutable receipt id is insufficient.
                if raw.get("pregame_forecast_attested") is True and not str(
                    raw.get("immutable_pregame_receipt_id") or ""
                ).strip():
                    mislabeled += 1
                    blockers.append("CERT_PROSPECTIVE_FLAG_WITHOUT_IMMUTABLE_RECEIPT")
                missing = [
                    field
                    for field in REQUIRED_PROSPECTIVE_ROW_FIELDS
                    if raw.get(field) in (None, "", False)
                ]
                if missing:
                    incomplete_obs += 1
                    blockers.append(f"CERT_PROSPECTIVE_OBS_INCOMPLETE:{','.join(missing)}")
                else:
                    # Bind model/calibrator versions to the candidate under evaluation.
                    row_model = str(raw.get("model_artifact_version") or "").strip()
                    if candidate_model and row_model and row_model != candidate_model:
                        blockers.append("CERT_PROSPECTIVE_MODEL_VERSION_MISMATCH")
                    forecast_dt, forecast_err = _parse_aware_utc(
                        raw.get("forecast_at"), field="forecast_at", row_id=str(raw.get("event_id") or "prospective")
                    )
                    if forecast_err:
                        blockers.append(forecast_err)
                    settled = raw.get("settled_at") or raw.get("settlement_at")
                    if settled:
                        settled_dt, settled_err = _parse_aware_utc(
                            settled, field="settled_at", row_id=str(raw.get("event_id") or "prospective")
                        )
                        if settled_err:
                            blockers.append(settled_err)
                        elif forecast_dt is not None and settled_dt is not None and forecast_dt >= settled_dt:
                            blockers.append("CERT_PROSPECTIVE_FORECAST_NOT_BEFORE_SETTLEMENT")
            elif cohort in RETROSPECTIVE_COHORTS or cohort == "HISTORICAL_REPLAY":
                retrospective_n += 1

        if prospective_n == 0:
            blockers.append("CERT_PROSPECTIVE_COHORT_EMPTY")

    # Empirical fixed-window holdout is retrospective by definition.
    if str(evidence.get("evidence_class") or "").upper() in {
        "HISTORICAL_FIXED_WINDOW",
        "HISTORICAL_FIXED_WINDOW_ELO_CHALLENGER",
    }:
        if evidence.get("holdout_labeled_prospective") is True or prospective_n:
            blockers.append("CERT_RETROSPECTIVE_HOLDOUT_MISLABELED_PROSPECTIVE")
    if evidence.get("prospective_certification_eligible") is True and (
        mislabeled or incomplete_obs or "CERT_PROSPECTIVE_COHORT_EMPTY" in blockers
    ):
        blockers.append("CERT_PROSPECTIVE_ELIGIBILITY_WITHOUT_GENUINE_PREGAME")

    seen: set[str] = set()
    unique = []
    for item in blockers:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return {
        "status": "PROSPECTIVE_INTEGRITY_PASS" if not unique else "HOLD",
        "code": None if not unique else unique[0],
        "blockers": unique,
        "prospective_row_count": prospective_n,
        "retrospective_row_count": retrospective_n,
        "mislabeled_prospective_rows": mislabeled,
        "incomplete_prospective_observations": incomplete_obs,
        "note": "780-game fixed-window holdout is RETROSPECTIVE_CHRONOLOGICAL_HOLDOUT, not prospective",
    }


def _nba_raw_source_proof(replay: Mapping[str, Any]) -> dict[str, Any]:
    """Bind native proof scope to the exact replay packet; never certify excluded rows."""
    scope = replay.get("raw_source_release_evidence")
    identity = replay.get("replay_evidence_identity")
    kind = replay.get("raw_source_proof_kind")
    release_digest = replay.get("raw_source_release_evidence_sha256")
    replay_digest = replay.get("replay_evidence_sha256")
    result = {"valid": False, "kind": kind, "release_digest": release_digest}
    if not isinstance(scope, Mapping) or not isinstance(identity, Mapping):
        return {**result, "blocker": "CERT_NBA_RAW_SOURCE_PROOF_REQUIRED"}

    # Native replay uses canonical JSON (not caller-provided booleans or labels).
    def is_digest(value: Any) -> bool:
        return isinstance(value, str) and _SHA256.fullmatch(value) is not None

    if (
        not is_digest(release_digest)
        or not is_digest(replay_digest)
        or _sha256(scope) != release_digest
        or _sha256(identity) != replay_digest
        or replay_digest != replay.get("independent_receipt_sha256")
        or identity.get("raw_source_release_evidence") != scope
        or identity.get("raw_source_release_evidence_sha256") != release_digest
        or identity.get("raw_source_proof_kind") != kind
        or scope.get("proof_kind") != kind
    ):
        return {**result, "blocker": "CERT_NBA_RAW_SOURCE_PROOF_DIGEST_MISMATCH"}

    full, evaluated, excluded = (
        scope.get("full_corpus_game_rows"),
        scope.get("evaluated_game_rows"),
        scope.get("excluded_game_rows"),
    )
    if (
        scope.get("schema_version") != "NBA_RAW_SOURCE_RELEASE_EVIDENCE_V2"
        or scope.get("scope_policy") != "EXPLICIT_CUTOVER_SEASON_V1"
        or scope.get("cutover_season") != 2027
        or any(type(n) is not int or n < 0 for n in (full, evaluated, excluded))
        or evaluated <= 0 or evaluated + excluded != full
        or scope.get("cohort_reconciliation_valid") is not True
        or not is_digest(scope.get("evaluated_cohort_sha256"))
        or not is_digest(scope.get("excluded_cohort_sha256"))
        or type(scope.get("verified_source_commitment_rows")) is not int
        or scope.get("verified_source_commitment_rows") != evaluated
        or not is_digest(scope.get("verified_source_commitments_sha256"))
        or scope.get("prospective_cohort_proven") is not True
        or identity.get("raw_source_prospective_cohort_proven") is not True
        or scope.get("historical_corpus_proven") is not (excluded == 0)
        or identity.get("raw_source_historical_corpus_proven") is not (excluded == 0)
        or kind != ("HISTORICAL_CORPUS_PROOF" if excluded == 0 else "PROSPECTIVE_COHORT_PROOF")
    ):
        return {**result, "blocker": "CERT_NBA_RAW_SOURCE_SCOPE_INVALID"}

    pairs = (
        ("artifact_id", "model_artifact_id"),
        ("model_artifact_version", "model_artifact_version"),
        ("artifact_checksum", "artifact_checksum"),
        ("training_dataset_hash", "training_dataset_hash"),
        ("training_code_sha", "training_code_sha"),
    )
    if (
        any(not scope.get(k) or scope.get(k) != replay.get(r) for k, r in pairs)
        or any(identity.get(k) != scope.get(k) for k in ("artifact_id", "model_artifact_version", "artifact_checksum"))
        or identity.get("sport") != "NBA"
        or identity.get("calibrator_version") != replay.get("calibrator_version")
        or identity.get("calibrator_sha256_observed") != replay.get("calibrator_digest")
        or identity.get("exact_bundle_match") is not True
        or identity.get("numerical_replay_status") != "PASS"
        or not is_digest(scope.get("ordered_corpus_manifest_sha256"))
        or scope.get("ordered_corpus_manifest_sha256") != scope.get("observed_corpus_manifest_sha256")
        or identity.get("artifact_ordered_corpus_manifest_sha256") != scope.get("ordered_corpus_manifest_sha256")
        or identity.get("observed_corpus_manifest_sha256") != scope.get("observed_corpus_manifest_sha256")
    ):
        return {**result, "blocker": "CERT_NBA_RAW_SOURCE_IDENTITY_MISMATCH"}

    return {
        **result, "valid": True,
        "blocker": "CERT_NBA_HISTORICAL_CORPUS_PROOF_REQUIRED" if excluded else None,
    }


def bind_independent_replay(
    *,
    candidate: Mapping[str, Any] | None,
    replay: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """CERT-002: positive allowlist for native replay bound to the evaluated candidate.

    READY label alone is never sufficient. Require explicit numerical PASS,
    exact bundle confirmation, and all required identity bindings.
    """
    if replay is None:
        return {
            "status": REPLAY_BLOCKED,
            "code": "CERT_INDEPENDENT_REPLAY_REQUIRED",
            "blockers": ["CERT_INDEPENDENT_REPLAY_REQUIRED"],
            "ok": False,
            "bound_to_candidate": False,
            "numerical_replay_status": None,
            "normalized_status": REPLAY_BLOCKED,
        }
    blockers: list[str] = []
    nba_proof: dict[str, Any] = {}
    status = str(replay.get("status") or "").strip()
    numerical = str(
        replay.get("numerical_replay_status")
        or (replay.get("numerical_replay") or {}).get("status")
        or ""
    ).strip().upper()

    if status not in {REPLAY_READY, REPLAY_INCOMPLETE, REPLAY_BLOCKED}:
        if status.upper() in {"", "NOT_RUN", "HOLD", "FAILED", "REPLAY_FAILED"}:
            blockers.append("CERT_INDEPENDENT_REPLAY_REQUIRED")
        else:
            blockers.append("CERT_REPLAY_STATUS_UNRECOGNIZED")
    if status == REPLAY_INCOMPLETE:
        blockers.append("CERT_REPLAY_BUNDLE_INCOMPLETE")
    if status == REPLAY_BLOCKED:
        blockers.append("CERT_NUMERICAL_REPLAY_BLOCKED")
    if status != REPLAY_READY:
        if not blockers:
            blockers.append("CERT_INDEPENDENT_REPLAY_REQUIRED")

    # Positive allowlist — every READY acceptance requires ALL of these.
    if status == REPLAY_READY:
        if numerical != "PASS":
            blockers.append("CERT_NUMERICAL_REPLAY_NOT_PASS")
        if replay.get("exact_bundle_match") is not True:
            blockers.append("CERT_REPLAY_EXACT_BUNDLE_REQUIRED")

        evidence = dict((candidate or {}).get("evidence") or {})
        artifact = dict((candidate or {}).get("artifact") or {})
        candidate_version = str(
            artifact.get("model_artifact_version")
            or (artifact.get("artifact_payload") or {}).get("model_artifact_version")
            or evidence.get("model_artifact_version")
            or ""
        ).strip()
        replay_version = str(
            replay.get("model_artifact_version")
            or (replay.get("artifact") or {}).get("model_artifact_version")
            or ""
        ).strip()
        if not replay_version:
            blockers.append("CERT_REPLAY_MODEL_IDENTITY_REQUIRED")
        elif candidate_version and replay_version != candidate_version:
            blockers.append("CERT_REPLAY_CANDIDATE_VERSION_MISMATCH")

        candidate_checksum = str(
            artifact.get("artifact_sha256")
            or artifact.get("artifact_checksum")
            or (artifact.get("artifact_payload") or {}).get("artifact_checksum")
            or ""
        ).lower()
        replay_checksum = str(
            replay.get("artifact_checksum")
            or (replay.get("artifact") or {}).get("artifact_checksum")
            or ""
        ).lower()
        if not _SHA256.fullmatch(replay_checksum):
            blockers.append("CERT_REPLAY_ARTIFACT_CHECKSUM_REQUIRED")
        elif candidate_checksum and replay_checksum != candidate_checksum:
            blockers.append("CERT_REPLAY_ARTIFACT_CHECKSUM_MISMATCH")

        candidate_dataset = str(artifact.get("dataset_hash") or evidence.get("dataset_hash") or "").lower()
        replay_dataset = str(
            replay.get("training_dataset_hash")
            or replay.get("dataset_hash")
            or (replay.get("corpus") or {}).get("digest")
            or ""
        ).lower()
        if not _SHA256.fullmatch(replay_dataset):
            blockers.append("CERT_REPLAY_TRAINING_DATASET_HASH_REQUIRED")
        elif candidate_dataset and replay_dataset != candidate_dataset:
            blockers.append("CERT_REPLAY_TRAINING_DATASET_HASH_MISMATCH")

        candidate_code = str(
            artifact.get("code_hash") or evidence.get("code_hash") or evidence.get("code_pin_sha256") or ""
        ).lower()
        replay_code = str(replay.get("training_code_sha") or replay.get("code_hash") or "").lower()
        if not _SHA256.fullmatch(replay_code):
            blockers.append("CERT_REPLAY_TRAINING_CODE_REQUIRED")
        elif candidate_code and replay_code != candidate_code:
            blockers.append("CERT_REPLAY_TRAINING_CODE_MISMATCH")

        calib_version = str(replay.get("calibrator_version") or "").strip()
        calib_digest = str(replay.get("calibrator_digest") or "").lower()
        if not calib_version:
            blockers.append("CERT_REPLAY_CALIBRATOR_IDENTITY_REQUIRED")
        if not _SHA256.fullmatch(calib_digest):
            blockers.append("CERT_REPLAY_CALIBRATOR_DIGEST_REQUIRED")

        route = (candidate or {}).get("route") if isinstance(candidate, Mapping) else None
        expected_route = None
        if isinstance(route, Mapping):
            expected_route = f"{route.get('sport')}.{route.get('surface')}.{route.get('market')}"
        replay_route = str(replay.get("route_key") or "").strip()
        if not replay_route:
            blockers.append("CERT_REPLAY_ROUTE_REQUIRED")
        elif expected_route and replay_route != expected_route:
            blockers.append("CERT_REPLAY_ROUTE_MISMATCH")

        if (
            replay_route.upper().startswith("NBA.TEAM_EVENT.")
            or str(expected_route or "").upper().startswith("NBA.TEAM_EVENT.")
        ):
            nba_proof = _nba_raw_source_proof(replay)
            if nba_proof.get("blocker"):
                blockers.append(nba_proof["blocker"])

        if not str(replay.get("feature_schema_version") or "").strip():
            blockers.append("CERT_REPLAY_FEATURE_SCHEMA_REQUIRED")

        receipt = str(replay.get("independent_receipt_sha256") or "").lower()
        if not _SHA256.fullmatch(receipt):
            blockers.append("CERT_REPLAY_INDEPENDENT_RECEIPT_REQUIRED")

        # Circular dependency: already-issued final certification cannot self-satisfy.
        if replay.get("uses_existing_final_certification") is True:
            blockers.append("CERT_REPLAY_CIRCULAR_FINAL_CERTIFICATION")
        if str(replay.get("independent_verification_status") or "").upper() in {
            "FINAL_CERTIFIED",
            "CERTIFIED",
            "PRODUCTION_ACCEPTED",
        }:
            blockers.append("CERT_REPLAY_CIRCULAR_FINAL_CERTIFICATION")

        # Candidate-supplied binding flags never replace independent verification.
        if replay.get("candidate_binding_attested") is True and not all(
            str(replay.get(field) or "").strip() for field in REQUIRED_REPLAY_BINDINGS
        ):
            blockers.append("CERT_REPLAY_BINDING_FLAG_WITHOUT_FIELDS")

    # Deduplicate
    seen: set[str] = set()
    unique: list[str] = []
    for item in blockers:
        if item and item not in seen:
            seen.add(item)
            unique.append(item)

    ok = status == REPLAY_READY and numerical == "PASS" and not unique
    return {
        "status": status or REPLAY_BLOCKED,
        "normalized_status": REPLAY_READY if ok else (status or REPLAY_BLOCKED),
        "numerical_replay_status": numerical or None,
        "bound_to_candidate": ok,
        "blockers": unique,
        "code": None if ok else (unique[0] if unique else "CERT_INDEPENDENT_REPLAY_REQUIRED"),
        "ok": ok,
        "required_bindings": list(REQUIRED_REPLAY_BINDINGS),
        **({
            "nba_raw_source_proof_valid": nba_proof["valid"],
            "raw_source_proof_kind": nba_proof["kind"],
            "raw_source_release_evidence_sha256": nba_proof["release_digest"],
        } if nba_proof else {}),
    }


def assess_certification_eligibility(
    *,
    candidate: Mapping[str, Any] | None,
    leakage: Mapping[str, Any] | None,
    comparison: Mapping[str, Any] | None,
    replay: Mapping[str, Any] | None,
    calibration: Mapping[str, Any] | None = None,
    prospective: Mapping[str, Any] | None = None,
    receipt_ok: bool = True,
    failed_codes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Prospective certification eligibility requires every mandatory gate.

    Passing this assessment is NOT auto-certification or promotion.
    """
    blockers: list[str] = []
    evidence = dict((candidate or {}).get("evidence") or {})
    artifact = dict((candidate or {}).get("artifact") or {})
    evidence_kind = str(
        (candidate or {}).get("evidence_kind")
        or evidence.get("evidence_kind")
        or ""
    ).upper()

    if failed_codes:
        blockers.extend(str(code) for code in failed_codes)
    if not receipt_ok:
        blockers.append("CERT_CANDIDATE_RECEIPT_INVALID")

    dataset_hash = str(artifact.get("dataset_hash") or evidence.get("dataset_hash") or "").lower()
    code_hash = str(
        artifact.get("code_hash") or evidence.get("code_hash") or evidence.get("code_pin_sha256") or ""
    ).lower()
    if _SHA256.fullmatch(dataset_hash) is None:
        blockers.append("CERT_DATASET_HASH_REQUIRED")
    else:
        # Format ≠ proof of match to actual corpus.
        expected = evidence.get("dataset_pin_sha256") or artifact.get("dataset_pin_sha256")
        if expected and str(expected).lower() != dataset_hash:
            blockers.append("CERT_DATASET_HASH_MISMATCH")
        pin_matches = expected is not None and str(expected).lower() == dataset_hash
        if evidence.get("dataset_hash_bound") is not True and evidence.get("dataset_contents_attested") is not True and not pin_matches:
            blockers.append("CERT_DATASET_HASH_UNBOUND")
    if _SHA256.fullmatch(code_hash) is None:
        blockers.append("CERT_CODE_HASH_REQUIRED")
    else:
        expected_code = evidence.get("code_pin_sha256")
        if expected_code and str(expected_code).lower() != code_hash:
            blockers.append("CERT_CODE_HASH_MISMATCH")
        code_pin_matches = expected_code is not None and str(expected_code).lower() == code_hash
        if evidence.get("code_hash_bound") is not True and not code_pin_matches:
            blockers.append("CERT_CODE_HASH_UNBOUND")

    if evidence_kind in {"", "SYNTHETIC", "UNSPECIFIED"} or str(
        evidence.get("evidence_class") or ""
    ).upper() == "RESEARCH_FIXTURE":
        blockers.append("CERT_EMPIRICAL_EVIDENCE_REQUIRED")
    elif evidence_kind not in {"EMPIRICAL", "HISTORICAL", "EMPIRICAL_HISTORICAL"} and "EMPIRICAL" not in evidence_kind:
        blockers.append("CERT_EMPIRICAL_EVIDENCE_REQUIRED")

    if leakage is None:
        blockers.append("CERT_LEAKAGE_CHECK_REQUIRED")
    elif not leakage.get("leakage_free"):
        blockers.append(str(leakage.get("code") or "CERT_TEMPORAL_LEAKAGE"))

    if comparison is None or comparison.get("status") != "COMPARISON_COMPLETE":
        blockers.append("CERT_PAIRED_CHAMPION_CHALLENGER_REQUIRED")
    else:
        nested = (
            comparison.get("champion_challenger")
            if isinstance(comparison.get("champion_challenger"), Mapping)
            else comparison
        )
        recommendation = None
        policy = None
        if isinstance(nested, Mapping):
            recommendation = nested.get("recommendation")
            if recommendation is None and isinstance(nested.get("decision"), Mapping):
                recommendation = nested["decision"].get("recommendation")
            policy = nested.get("policy") if isinstance(nested.get("policy"), Mapping) else None
            if policy is None and isinstance(comparison.get("policy"), Mapping):
                policy = comparison.get("policy")
        if recommendation is None:
            blockers.append("CERT_PAIRED_RESULTS_INCOMPLETE")
        elif str(recommendation) == NO_POLICY or str(recommendation) not in APPROVED_COMPARISON_RECOMMENDATIONS:
            # Shadow-only / arbitrary recommendation strings cannot grant eligibility.
            blockers.append("CERT_COMPARISON_NO_APPROVED_POLICY")
        if not isinstance(policy, Mapping) or str(policy.get("status") or "").upper() != "APPROVED":
            blockers.append("CERT_COMPARISON_POLICY_NOT_APPROVED")
        elif not str(policy.get("policy_id") or "").strip() or not str(policy.get("approved_by") or "").strip():
            blockers.append("CERT_COMPARISON_POLICY_RECEIPT_INCOMPLETE")

        route = (candidate or {}).get("route") or {}
        market_family = str((nested or {}).get("market_family") or "")
        if market_family and route:
            sport = str(route.get("sport") or "").upper()
            market = str(route.get("market") or "").upper()
            surface = str(route.get("surface") or "").upper()
            family_u = market_family.upper()
            # Prop comparisons never satisfy team-event / moneyline eligibility.
            if surface == "TEAM_EVENT" or market == "WINNER":
                if "PROP" in family_u:
                    blockers.append("CERT_COMPARISON_PROP_FOR_MONEYLINE")
                if sport and sport not in family_u:
                    blockers.append("CERT_COMPARISON_ROUTE_MISMATCH")
                if market and market not in family_u and "WINNER" not in family_u:
                    blockers.append("CERT_COMPARISON_ROUTE_MISMATCH")
            elif surface == "PROP" and "PROP" not in family_u and market and market not in family_u:
                blockers.append("CERT_COMPARISON_ROUTE_MISMATCH")

        # Minimum cohort evidence + exact artifact/cutoff binding on paired forecasts.
        cohorts = nested.get("cohorts") if isinstance(nested, Mapping) else None
        if not isinstance(cohorts, Mapping):
            blockers.append("CERT_COMPARISON_COHORTS_REQUIRED")
        else:
            hist = cohorts.get("HISTORICAL_REPLAY") if isinstance(cohorts.get("HISTORICAL_REPLAY"), Mapping) else {}
            prosp = cohorts.get("PROSPECTIVE_HOLDOUT") if isinstance(cohorts.get("PROSPECTIVE_HOLDOUT"), Mapping) else {}
            if int(hist.get("n") or 0) < 1 or int(prosp.get("n") or 0) < 1:
                blockers.append("CERT_COMPARISON_MIN_COHORT_EVIDENCE_REQUIRED")
        if isinstance(nested, Mapping):
            if nested.get("identical_cutoffs") is not True:
                blockers.append("CERT_COMPARISON_CUTOFF_BINDING_REQUIRED")
            if not str(nested.get("incumbent_artifact_version") or "").strip() or not str(
                nested.get("challenger_artifact_version") or ""
            ).strip():
                blockers.append("CERT_COMPARISON_ARTIFACT_BINDING_REQUIRED")

    replay_bind = bind_independent_replay(candidate=candidate, replay=replay)
    if not replay_bind.get("ok"):
        blockers.extend(replay_bind.get("blockers") or ["CERT_INDEPENDENT_REPLAY_REQUIRED"])

    calib = calibration or verify_calibration_and_bounds(candidate)
    if calib.get("status") != "CALIBRATION_BOUNDS_VERIFIED":
        blockers.extend(calib.get("blockers") or ["CERT_CALIBRATION_EVIDENCE_REQUIRED"])

    prosp = prospective or assess_prospective_integrity(candidate=candidate, paired_rows=None)
    if prosp.get("status") != "PROSPECTIVE_INTEGRITY_PASS":
        blockers.extend(prosp.get("blockers") or [])

    if candidate and candidate.get("automatic_certification") is True:
        blockers.append("CERT_AUTO_CERTIFICATION_FORBIDDEN")
    if candidate and candidate.get("automatic_promotion") is True:
        blockers.append("CERT_AUTO_PROMOTION_FORBIDDEN")
    if candidate and candidate.get("can_execute") is not False:
        blockers.append("CERT_EXECUTION_FLAG_FORBIDDEN")

    # Deduplicate
    seen: set[str] = set()
    unique: list[str] = []
    for item in blockers:
        if item and item not in seen:
            seen.add(item)
            unique.append(item)

    eligible = not unique
    return {
        "eligible": eligible,
        "status": "CERTIFICATION_ELIGIBLE_PENDING_INDEPENDENT_REVIEW" if eligible else "NOT_CERTIFICATION_ELIGIBLE",
        "blockers": unique,
        "evidence_kind": evidence_kind or "UNSPECIFIED",
        "dataset_hash_present": _SHA256.fullmatch(dataset_hash) is not None,
        "code_hash_present": _SHA256.fullmatch(code_hash) is not None,
        "dataset_hash_bound": "CERT_DATASET_HASH_UNBOUND" not in unique and "CERT_DATASET_HASH_MISMATCH" not in unique,
        "code_hash_bound": "CERT_CODE_HASH_UNBOUND" not in unique and "CERT_CODE_HASH_MISMATCH" not in unique,
        "replay_bind": {
            "status": replay_bind.get("normalized_status"),
            "ok": replay_bind.get("ok"),
        },
        "note": "Eligibility is not certification, promotion, or publication",
        "automatic_certification": False,
        "automatic_promotion": False,
        "can_execute": False,
    }


def verify_candidate_receipt(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Schema / inertness / identity checks on a trainer receipt."""
    checks: dict[str, Any] = {}
    required = (
        "trainer_version",
        "route",
        "source_head_sha",
        "status",
        "receipt_sha256",
        "can_execute",
        "terminal_authority",
        "automatic_certification",
        "automatic_promotion",
        "probability_publishable",
    )
    missing = [key for key in required if key not in candidate]
    checks["required_fields_present"] = not missing
    checks["missing_fields"] = missing

    sha = str(candidate.get("source_head_sha") or "").strip().lower()
    checks["source_head_sha_valid"] = _SHA40.fullmatch(sha) is not None

    receipt_hash = str(candidate.get("receipt_sha256") or "").strip().lower()
    checks["receipt_hash_format_valid"] = _SHA256.fullmatch(receipt_hash) is not None

    recomputed_body = {k: v for k, v in candidate.items() if k != "receipt_sha256"}
    expected = _sha256(recomputed_body)
    checks["receipt_hash_matches"] = receipt_hash == expected
    checks["observed_receipt_sha256"] = expected

    inert_ok = (
        candidate.get("can_execute") is False
        and candidate.get("automatic_certification") is False
        and candidate.get("automatic_promotion") is False
        and candidate.get("probability_publishable") is False
        and candidate.get("terminal_authority") == TERMINAL_AUTHORITY
    )
    checks["inertness_preserved"] = inert_ok

    artifact = candidate.get("artifact") or {}
    feature_names = list((artifact.get("feature_names") or []))
    trained_statuses = {
        "RESEARCH_CANDIDATE_TRAINED",
        "EMPIRICAL_CANDIDATE_TRAINED",
        "ELO_CHALLENGER_TRAINED",
        "ELO_INTERCEPT_CALIB_RESEARCH_RECORDED",
        "CHALLENGER_PORTFOLIO_FROZEN",
    }
    research_only_statuses = {
        "ELO_CHALLENGER_TRAINED",
        "ELO_INTERCEPT_CALIB_RESEARCH_RECORDED",
        "CHALLENGER_PORTFOLIO_FROZEN",
    }
    is_trained = candidate.get("status") in trained_statuses
    checks["feature_schema_present"] = bool(feature_names) or not is_trained or candidate.get("status") in research_only_statuses
    if artifact.get("dataset_hash"):
        checks["dataset_hash_format_valid"] = _SHA256.fullmatch(str(artifact["dataset_hash"]).lower()) is not None
    else:
        checks["dataset_hash_format_valid"] = not is_trained

    evidence = candidate.get("evidence") or {}
    checks["pregame_claim_absent"] = evidence.get("pregame_claim") is not True
    checks["historic_not_labeled_pregame"] = evidence.get("historic_reconstruction_as_pregame") is not True
    checks["evidence_kind_labeled"] = str(
        candidate.get("evidence_kind") or evidence.get("evidence_kind") or ""
    ).upper() in {"SYNTHETIC", "EMPIRICAL", "HISTORICAL", "EMPIRICAL_HISTORICAL"}
    checks["not_auto_certified"] = candidate.get("automatic_certification") is False
    checks["prospective_not_claimed"] = candidate.get("prospective_certification_eligible") is not True

    route = candidate.get("route") or {}
    surface = str(route.get("surface") or "").upper()
    if surface == "PROP":
        checks["prop_lane_declared"] = evidence.get("lane") == "WOW_PROP_LANE"
        checks["prop_offers_not_authentic"] = evidence.get("authentic_historical_offer") is not True
        checks["prop_not_immutable_pregame"] = evidence.get("immutable_pregame_receipt") is not True
        checks["prop_stat_present"] = bool(str(evidence.get("stat") or "").strip())
    else:
        checks["prop_lane_declared"] = True
        checks["prop_offers_not_authentic"] = True
        checks["prop_not_immutable_pregame"] = True
        checks["prop_stat_present"] = True

    metrics = artifact.get("metrics") or {}
    if is_trained and candidate.get("status") not in research_only_statuses:
        checks["holdout_sample_present"] = int(metrics.get("test_n") or 0) >= 50
        checks["brier_present"] = metrics.get("calibrated_brier") is not None or metrics.get("raw_brier") is not None
        checks["log_loss_or_brier_baseline"] = (
            metrics.get("baseline_brier") is not None or metrics.get("log_loss") is not None
        )
    elif candidate.get("status") in research_only_statuses:
        checks["holdout_sample_present"] = int(metrics.get("test_n") or metrics.get("holdout_n") or 0) >= 50 or candidate.get("status") == "CHALLENGER_PORTFOLIO_FROZEN"
        checks["brier_present"] = (
            metrics.get("raw_brier") is not None
            or metrics.get("brier") is not None
            or metrics.get("calibrated_brier") is not None
            or candidate.get("status") == "CHALLENGER_PORTFOLIO_FROZEN"
        )
        checks["log_loss_or_brier_baseline"] = metrics.get("log_loss") is not None or candidate.get("status") == "CHALLENGER_PORTFOLIO_FROZEN"
    else:
        checks["holdout_sample_present"] = True
        checks["brier_present"] = True
        checks["log_loss_or_brier_baseline"] = True

    failed = [
        name
        for name, ok in checks.items()
        if name not in {"missing_fields", "observed_receipt_sha256"} and ok is False
    ]
    if failed:
        return _packet(
            status="HOLD",
            code="CERT_CANDIDATE_RECEIPT_INVALID",
            checks={**checks, "failed": failed},
            force_ineligible=True,
        )
    return _packet(status="CANDIDATE_RECEIPT_VERIFIED", checks=checks, force_ineligible=True)


def compare_champion_challenger(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Reuse the shared challenger evaluator on identical chronological holdout rows."""
    try:
        packet = evaluate(rows)
    except EvaluatorInputError as exc:
        return _packet(
            status="HOLD",
            code="CERT_COMPARISON_INPUT_INVALID",
            checks={"error": str(exc)},
            force_ineligible=True,
        )
    if packet.get("can_execute") is not False:
        return _packet(
            status="HOLD",
            code="CERT_COMPARISON_INERTNESS_VIOLATION",
            comparison=packet,
            force_ineligible=True,
        )
    return _packet(
        status="COMPARISON_COMPLETE",
        comparison=packet,
        checks={
            "recommendation": packet.get("recommendation"),
            "evaluator_version": packet.get("evaluator_version"),
            "approved_policy": packet.get("recommendation") != NO_POLICY,
        },
        force_ineligible=True,
    )


def run_independent_certification(
    *,
    candidate: Mapping[str, Any] | None = None,
    paired_rows: Sequence[Mapping[str, Any]] | None = None,
    training_rows: Sequence[Mapping[str, Any]] | None = None,
    db: Any | None = None,
    sport: str | None = None,
    replay_override: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compose receipt verification, leakage, comparison, replay, and eligibility."""
    sections: dict[str, Any] = {}
    codes: list[str] = []
    receipt_ok = True

    route = (candidate or {}).get("route") if isinstance(candidate, Mapping) else None
    route_key = None
    if isinstance(route, Mapping):
        route_key = f"{route.get('sport')}.{route.get('surface')}.{route.get('market')}"

    if candidate is not None:
        receipt_result = verify_candidate_receipt(candidate)
        sections["candidate_receipt"] = receipt_result
        if receipt_result["status"] != "CANDIDATE_RECEIPT_VERIFIED":
            receipt_ok = False
            codes.append(str(receipt_result.get("code") or "CERT_CANDIDATE_RECEIPT_INVALID"))

    hard_codes: list[str] = list(codes)

    if training_rows is not None:
        leakage = detect_row_leakage(training_rows, route_key=route_key)
        sections["leakage"] = leakage
        if not leakage["leakage_free"]:
            hard_codes.append(str(leakage.get("code") or "CERT_TEMPORAL_LEAKAGE"))

    if paired_rows is not None:
        comparison = compare_champion_challenger(paired_rows)
        sections["comparison"] = comparison
        if comparison["status"] != "COMPARISON_COMPLETE":
            hard_codes.append(str(comparison.get("code") or "CERT_COMPARISON_FAILED"))

    replay_section: dict[str, Any] | None = dict(replay_override) if replay_override is not None else None
    if replay_section is None and db is not None and str(sport or "").upper() == "NBA":
        from v17.mtce_native_certification_bridge import (
            normalize_native_replay_for_cert,
            run_bound_native_replay,
        )

        try:
            bound = run_bound_native_replay(
                db,
                candidate=candidate if isinstance(candidate, Mapping) else None,
                sport="NBA",
            )
            replay_section = dict(bound.get("normalized_replay") or {})
            replay_section["native_bridge_receipt_sha256"] = bound.get("receipt_sha256")
            replay_section["native_invocation"] = bound.get("native_invocation")
            sections["native_replay_bridge"] = {
                "bridge_version": bound.get("bridge_version"),
                "native_invocation": bound.get("native_invocation"),
                "code": bound.get("code"),
                "receipt_sha256": bound.get("receipt_sha256"),
                "replay_bind_ok": (bound.get("replay_bind") or {}).get("ok"),
                "replay_bind_blockers": (bound.get("replay_bind") or {}).get("blockers"),
                "research_pass_is_not_eligibility": True,
                "can_execute": False,
            }
        except Exception as exc:  # noqa: BLE001 - keep provider errors typed
            replay_section = normalize_native_replay_for_cert(
                {
                    "status": REPLAY_BLOCKED,
                    "numerical_replay_status": "FAILED",
                    "exact_bundle_match": False,
                    "blockers": ["CERT_NBA_REPLAY_EXCEPTION"],
                    "error_type": type(exc).__name__,
                },
                candidate=candidate if isinstance(candidate, Mapping) else None,
            )
            hard_codes.append("CERT_NBA_REPLAY_EXCEPTION")
        sections["replay"] = replay_section
    elif replay_section is not None:
        # Allow callers to pass raw native payloads; normalize when markers present.
        if (
            "replay_evidence_sha256" in replay_section
            or str(replay_section.get("runner_invocation") or "") == "nba_team_event_certification_replay"
            or str(replay_section.get("status") or "").startswith("REPLAY_EVIDENCE_")
        ):
            from v17.mtce_native_certification_bridge import normalize_native_replay_for_cert

            replay_section = normalize_native_replay_for_cert(
                replay_section,
                candidate=candidate if isinstance(candidate, Mapping) else None,
            )
        sections["replay"] = replay_section

    if not sections:
        return _packet(status="HOLD", code="CERT_NO_INPUTS", force_ineligible=True)

    comparison_section = sections.get("comparison") if isinstance(sections.get("comparison"), Mapping) else None
    leakage_section = sections.get("leakage") if isinstance(sections.get("leakage"), Mapping) else None
    calibration = verify_calibration_and_bounds(candidate if isinstance(candidate, Mapping) else None)
    sections["calibration_bounds"] = calibration

    prospective = assess_prospective_integrity(
        candidate=candidate if isinstance(candidate, Mapping) else None,
        paired_rows=paired_rows,
    )
    sections["prospective_integrity"] = prospective

    replay_bind = bind_independent_replay(
        candidate=candidate if isinstance(candidate, Mapping) else None,
        replay=replay_section,
    )
    sections["replay_bind"] = replay_bind

    # Hard failures stop the run as HOLD. Eligibility-only gaps (missing replay /
    # calibration / prospective integrity) keep research verification available
    # while forcing prospective_certification_eligible=false.
    seen_hard: set[str] = set()
    unique_hard: list[str] = []
    for code in hard_codes:
        if code not in seen_hard:
            seen_hard.add(code)
            unique_hard.append(code)
    hard_codes = unique_hard

    eligibility = assess_certification_eligibility(
        candidate=candidate if isinstance(candidate, Mapping) else None,
        leakage=leakage_section,
        comparison=comparison_section,
        replay=replay_section,
        calibration=calibration,
        prospective=prospective,
        receipt_ok=receipt_ok,
        failed_codes=hard_codes,
    )
    sections["certification_eligibility"] = eligibility

    evidence_kind = str(
        (candidate or {}).get("evidence_kind")
        or ((candidate or {}).get("evidence") or {}).get("evidence_kind")
        or "UNSPECIFIED"
    ).upper()
    research_label = evidence_kind in {"SYNTHETIC", "UNSPECIFIED"} or str(
        ((candidate or {}).get("evidence") or {}).get("evidence_class") or ""
    ).upper() == "RESEARCH_FIXTURE"

    # CERT-005: hard failure ⇒ HOLD and eligibility false.
    if hard_codes:
        return _packet(
            status="HOLD",
            code=hard_codes[0],
            checks={
                "failed_codes": hard_codes,
                "sections": {
                    k: (v.get("status") if isinstance(v, Mapping) else v) for k, v in sections.items()
                },
                "research_fixture_only": research_label,
                "eligibility_blockers": list(eligibility.get("blockers") or []),
            },
            comparison=(comparison_section or {}).get("champion_challenger")
            if isinstance(comparison_section, Mapping)
            else None,
            replay=replay_section or {"status": "NOT_RUN"},
            eligibility=eligibility,
            force_ineligible=True,
        )

    if eligibility.get("eligible"):
        status = "CERTIFICATION_ELIGIBLE_PENDING_INDEPENDENT_REVIEW"
        note = "Prospective eligibility only; independent review and production acceptance still required"
    elif research_label:
        status = "INDEPENDENT_CERTIFICATION_PASS_RESEARCH"
        note = "RESEARCH_FIXTURE / SYNTHETIC evidence only; NOT production or prospective certification"
    else:
        status = "INDEPENDENT_CERTIFICATION_PASS_RESEARCH"
        note = "Empirical research verification only; prospective certification eligibility blockers remain"

    return _packet(
        status=status,
        checks={
            "sections": {k: (v.get("status") if isinstance(v, Mapping) else v) for k, v in sections.items()},
            "note": note,
            "research_fixture_only": research_label,
            "eligibility_blockers": list(eligibility.get("blockers") or []),
        },
        comparison=(comparison_section or {}).get("champion_challenger")
        if isinstance(comparison_section, Mapping)
        else comparison_section,
        replay=replay_section or {"status": "NOT_RUN"},
        eligibility=eligibility,
        force_ineligible=not bool(eligibility.get("eligible")),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WOW V17 independent certification runner")
    parser.add_argument("--candidate-json", default="")
    parser.add_argument("--paired-rows-json", default="")
    parser.add_argument("--training-rows-json", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)

    candidate = None
    paired_rows = None
    training_rows = None
    if args.candidate_json:
        candidate = json.loads(Path(args.candidate_json).read_text(encoding="utf-8"))
    if args.paired_rows_json:
        paired_rows = json.loads(Path(args.paired_rows_json).read_text(encoding="utf-8"))
    if args.training_rows_json:
        training_rows = json.loads(Path(args.training_rows_json).read_text(encoding="utf-8"))

    result = run_independent_certification(
        candidate=candidate,
        paired_rows=paired_rows,
        training_rows=training_rows,
    )
    text = json.dumps(result, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if result.get("status") in {
        "INDEPENDENT_CERTIFICATION_PASS_RESEARCH",
        "CERTIFICATION_ELIGIBLE_PENDING_INDEPENDENT_REVIEW",
    } else 2


if __name__ == "__main__":
    sys.exit(main())
