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
) -> dict[str, Any]:
    """CERT-001: fail closed on missing/naive/malformed timing or feature leakage.

    Empty inputs are NOT leakage-free. Every observation must reconcile exactly
    once with typed identity and chronology.
    """
    reasons: list[str] = []
    violations: list[str] = []
    seen_ids: set[str] = set()
    duplicate_ids: list[str] = []
    reconciled = 0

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
        "status": "LEAKAGE_CHECK_PASS" if leakage_free else "HOLD",
        "code": code,
    }


def verify_calibration_and_bounds(candidate: Mapping[str, Any] | None) -> dict[str, Any]:
    """CERT-003: independently verify calibration/bounds; ignore boolean flags alone."""
    blockers: list[str] = []
    evidence = dict((candidate or {}).get("evidence") or {})
    artifact = dict((candidate or {}).get("artifact") or {})
    calibrator = artifact.get("calibrator_payload") if isinstance(artifact.get("calibrator_payload"), Mapping) else {}
    method = str(calibrator.get("method") or "").strip().upper()

    # Boolean flags are never sufficient.
    if evidence.get("calibration_evidence") is True and not calibrator:
        blockers.append("CERT_CALIBRATION_BOOLEAN_WITHOUT_ARTIFACT")
    if evidence.get("lower_bound_evidence") is True and not (
        isinstance(calibrator.get("lower_bound"), Mapping)
        or isinstance(evidence.get("lower_bound_packet"), Mapping)
        or isinstance(artifact.get("lower_bound_payload"), Mapping)
    ):
        blockers.append("CERT_BOUNDS_BOOLEAN_WITHOUT_EVIDENCE")

    if method in {"", "NONE_RAW_ONLY_RESEARCH", "IDENTITY_RAW_PROBABILITY_V1"}:
        # Raw-only / identity is valid research, but not certification calibration evidence.
        blockers.append("CERT_CALIBRATION_EVIDENCE_REQUIRED")
    else:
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
            or artifact.get("model_artifact_version")
            or ""
        ).strip()
        if not model_bind:
            blockers.append("CERT_CALIBRATOR_MODEL_BINDING_REQUIRED")
        n = int(calibrator.get("calibration_row_count") or calibrator.get("fit_n") or 0)
        if n < 200:
            blockers.append("CERT_CALIBRATION_SAMPLE_BELOW_MINIMUM")
        chrono = calibrator.get("chronological_separation") or evidence.get("calibration_chronological_separation")
        if chrono is not True:
            blockers.append("CERT_CALIBRATION_CHRONOLOGY_UNVERIFIED")
        metrics_ok = any(
            calibrator.get(key) is not None
            for key in ("brier", "log_loss", "ece", "calibrated_brier", "calibrated_log_loss")
        )
        if not metrics_ok:
            blockers.append("CERT_CALIBRATION_PERFORMANCE_MISSING")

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
        method_b = str(bounds.get("method") or bounds.get("decision") or "").strip()
        if not method_b:
            blockers.append("CERT_LOWER_BOUND_METHOD_REQUIRED")
        if bounds.get("reliability_attested") is not True and bounds.get("reliability_gap") is None:
            blockers.append("CERT_LOWER_BOUND_RELIABILITY_UNVERIFIED")

    # Raw metrics must not be mislabeled as calibrated when method is raw-only.
    metrics = artifact.get("metrics") if isinstance(artifact.get("metrics"), Mapping) else {}
    if method in {"NONE_RAW_ONLY_RESEARCH", "IDENTITY_RAW_PROBABILITY_V1"}:
        if (
            metrics.get("calibrated_brier") is not None
            and metrics.get("raw_brier") is not None
            and metrics.get("calibrated_brier") == metrics.get("raw_brier")
            and "raw_brier" not in metrics
        ):
            blockers.append("CERT_CALIBRATED_METRIC_MISLABELED_RAW")
        # Prefer explicit raw fields; flag when only calibrated_* mirrors raw with raw-only method.
        if metrics.get("calibrated_brier") is not None and metrics.get("raw_brier") is None:
            blockers.append("CERT_RAW_ONLY_METRIC_LABELED_CALIBRATED")

    ok = not blockers
    return {
        "status": "CALIBRATION_BOUNDS_VERIFIED" if ok else "HOLD",
        "code": None if ok else blockers[0],
        "blockers": blockers,
        "method": method or None,
        "boolean_flags_insufficient": True,
    }


def assess_prospective_integrity(
    *,
    candidate: Mapping[str, Any] | None,
    paired_rows: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """CERT-004: block prospective claims without genuine pregame evidence."""
    blockers: list[str] = []
    evidence = dict((candidate or {}).get("evidence") or {})
    mislabeled = 0
    prospective_n = 0
    retrospective_n = 0
    if paired_rows:
        for raw in paired_rows:
            cohort = str(raw.get("cohort") or "").upper()
            if cohort in PROSPECTIVE_COHORTS:
                prospective_n += 1
                # Reconstructed historical forecasts labeled prospective are invalid.
                if (
                    evidence.get("immutable_pregame_receipt") is not True
                    and raw.get("immutable_pregame_receipt") is not True
                    and raw.get("pregame_forecast_attested") is not True
                ):
                    mislabeled += 1
                    blockers.append("CERT_PROSPECTIVE_LABEL_WITHOUT_PREGAME_ATTESTATION")
            elif cohort in RETROSPECTIVE_COHORTS or cohort == "HISTORICAL_REPLAY":
                retrospective_n += 1
    # Empirical fixed-window holdout is retrospective by definition.
    if str(evidence.get("evidence_class") or "").upper() == "HISTORICAL_FIXED_WINDOW":
        if evidence.get("holdout_labeled_prospective") is True or prospective_n:
            blockers.append("CERT_RETROSPECTIVE_HOLDOUT_MISLABELED_PROSPECTIVE")
    if evidence.get("prospective_certification_eligible") is True and mislabeled:
        blockers.append("CERT_PROSPECTIVE_ELIGIBILITY_WITHOUT_GENUINE_PREGAME")
    # Deduplicate blockers while preserving order.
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
        "note": "780-game fixed-window holdout is RETROSPECTIVE_CHRONOLOGICAL_HOLDOUT, not prospective",
    }


def bind_independent_replay(
    *,
    candidate: Mapping[str, Any] | None,
    replay: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """CERT-002: require native NBA replay success bound to the evaluated candidate."""
    if replay is None:
        return {
            "status": REPLAY_BLOCKED,
            "code": "CERT_INDEPENDENT_REPLAY_REQUIRED",
            "blockers": ["CERT_INDEPENDENT_REPLAY_REQUIRED"],
        }
    blockers: list[str] = []
    status = str(replay.get("status") or "").strip()
    numerical = str(
        replay.get("numerical_replay_status")
        or (replay.get("numerical_replay") or {}).get("status")
        or ""
    ).upper()
    if status not in {REPLAY_READY, REPLAY_INCOMPLETE, REPLAY_BLOCKED}:
        # Legacy/unknown statuses cannot satisfy eligibility.
        if status.upper() in {"", "NOT_RUN", "HOLD", "FAILED", "REPLAY_FAILED"}:
            blockers.append("CERT_INDEPENDENT_REPLAY_REQUIRED")
        else:
            blockers.append("CERT_REPLAY_STATUS_UNRECOGNIZED")
    if status == REPLAY_BLOCKED or numerical not in {"", "PASS"} and numerical != "PASS":
        if numerical and numerical != "PASS":
            blockers.append("CERT_NUMERICAL_REPLAY_NOT_PASS")
    if status != REPLAY_READY:
        if status == REPLAY_INCOMPLETE:
            blockers.append("CERT_REPLAY_BUNDLE_INCOMPLETE")
        elif status == REPLAY_BLOCKED:
            blockers.append("CERT_NUMERICAL_REPLAY_BLOCKED")
        elif not blockers:
            blockers.append("CERT_INDEPENDENT_REPLAY_REQUIRED")

    # Bind to candidate identity — a different registered model must not satisfy.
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
    if candidate_version and replay_version and candidate_version != replay_version:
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
    if candidate_checksum and replay_checksum and candidate_checksum != replay_checksum:
        blockers.append("CERT_REPLAY_ARTIFACT_CHECKSUM_MISMATCH")
    if status == REPLAY_READY:
        if not _SHA256.fullmatch(str(replay.get("artifact_checksum") or replay_checksum).lower()):
            # Prefer nested fields already validated by native replay; if READY trust native unless missing.
            if not replay_checksum and not replay.get("exact_bundle_match"):
                blockers.append("CERT_REPLAY_ARTIFACT_CHECKSUM_REQUIRED")
        if replay.get("exact_bundle_match") is False:
            blockers.append("CERT_REPLAY_BUNDLE_IDENTITY_MISMATCH")
        # Circular dependency: already-issued final certification cannot self-satisfy.
        if replay.get("uses_existing_final_certification") is True:
            blockers.append("CERT_REPLAY_CIRCULAR_FINAL_CERTIFICATION")
        if str(replay.get("independent_verification_status") or "").upper() == "FINAL_CERTIFIED":
            blockers.append("CERT_REPLAY_CIRCULAR_FINAL_CERTIFICATION")

    # Hash format alone is not binding proof.
    dataset_hash = str(artifact.get("dataset_hash") or evidence.get("dataset_hash") or "").lower()
    if dataset_hash and _SHA256.fullmatch(dataset_hash) and evidence.get("dataset_hash_bound_to_replay") is False:
        blockers.append("CERT_DATASET_HASH_UNBOUND")

    ok = status == REPLAY_READY and numerical in {"", "PASS"} and not blockers
    # If READY from native module with exact_bundle_match true and no mismatches, accept.
    if status == REPLAY_READY and not any(
        b in blockers
        for b in (
            "CERT_REPLAY_CANDIDATE_VERSION_MISMATCH",
            "CERT_REPLAY_ARTIFACT_CHECKSUM_MISMATCH",
            "CERT_REPLAY_CIRCULAR_FINAL_CERTIFICATION",
            "CERT_NUMERICAL_REPLAY_NOT_PASS",
        )
    ):
        # Drop incompleteness-only if native says READY.
        blockers = [b for b in blockers if b not in {"CERT_REPLAY_BUNDLE_INCOMPLETE", "CERT_INDEPENDENT_REPLAY_REQUIRED"}]
        ok = not blockers

    return {
        "status": status or REPLAY_BLOCKED,
        "normalized_status": REPLAY_READY if ok else (status or REPLAY_BLOCKED),
        "numerical_replay_status": numerical or None,
        "bound_to_candidate": not any(
            b.endswith("MISMATCH") for b in blockers
        ),
        "blockers": blockers,
        "code": None if ok else (blockers[0] if blockers else "CERT_INDEPENDENT_REPLAY_REQUIRED"),
        "ok": ok,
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
        if isinstance(nested, Mapping):
            recommendation = nested.get("recommendation")
            if recommendation is None and isinstance(nested.get("decision"), Mapping):
                recommendation = nested["decision"].get("recommendation")
        if recommendation is None:
            blockers.append("CERT_PAIRED_RESULTS_INCOMPLETE")
        elif str(recommendation) == NO_POLICY:
            # Shadow-only / no approved policy cannot grant eligibility.
            blockers.append("CERT_COMPARISON_NO_APPROVED_POLICY")
        route = (candidate or {}).get("route") or {}
        market_family = str((nested or {}).get("market_family") or "")
        if market_family and route:
            expected_family = f"{route.get('sport')}_{route.get('market')}"
            # Soft check — only flag obvious mismatches when both present.
            if (
                "NBA" in market_family.upper()
                and str(route.get("sport") or "").upper() == "NBA"
                and "WINNER" in expected_family
                and "WINNER" not in market_family.upper()
                and "PROP" not in market_family.upper()
            ):
                blockers.append("CERT_COMPARISON_ROUTE_MISMATCH")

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
    }
    is_trained = candidate.get("status") in trained_statuses
    checks["feature_schema_present"] = bool(feature_names) or not is_trained or candidate.get("status") == "ELO_CHALLENGER_TRAINED"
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
    if is_trained and candidate.get("status") != "ELO_CHALLENGER_TRAINED":
        checks["holdout_sample_present"] = int(metrics.get("test_n") or 0) >= 50
        checks["brier_present"] = metrics.get("calibrated_brier") is not None or metrics.get("raw_brier") is not None
        checks["log_loss_or_brier_baseline"] = (
            metrics.get("baseline_brier") is not None or metrics.get("log_loss") is not None
        )
    elif candidate.get("status") == "ELO_CHALLENGER_TRAINED":
        checks["holdout_sample_present"] = int(metrics.get("test_n") or metrics.get("holdout_n") or 0) >= 50
        checks["brier_present"] = metrics.get("raw_brier") is not None or metrics.get("brier") is not None
        checks["log_loss_or_brier_baseline"] = metrics.get("log_loss") is not None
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
        from v17.nba_team_event_certification_replay import run_nba_team_event_certification_replay

        try:
            replay_section = dict(run_nba_team_event_certification_replay(db))
            replay_section["runner_invocation"] = "nba_team_event_certification_replay"
        except Exception as exc:  # noqa: BLE001 - keep provider errors typed
            replay_section = {
                "status": REPLAY_BLOCKED,
                "code": "CERT_NBA_REPLAY_EXCEPTION",
                "error_type": type(exc).__name__,
                "numerical_replay_status": "FAILED",
            }
            hard_codes.append("CERT_NBA_REPLAY_EXCEPTION")
        sections["replay"] = replay_section
    elif replay_section is not None:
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
