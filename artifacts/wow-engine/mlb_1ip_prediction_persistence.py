"""Persist a scored MLB 1IP row as a non-publishable immutable prediction.

The dedicated 1IP ingress can compute a fitted sporting probability while
publication remains held. This module writes the evidence snapshot and the
prediction receipt that later lookup requires. It never flips publication,
certification, promotion, or can_execute.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Any, Mapping
import uuid

from ledger import PredictionRow, determine_publishability
from prop_distribution_contract import CertifiedBundle

CAN_EXECUTE = False
PROP_PROVIDER_IDENTITY = "WOW_PROP_FITTED_MODEL_V1"
PROP_MARKET_TYPE = "PROP_DISCRETE_PMF"
STAT_TYPE = "1ST_INNING_PITCHES_THROWN"
EMPIRICAL_BOUNDS_METHOD = "MLB_1IP_WILSON_V1"


class MLB1IPPersistenceError(RuntimeError):
    def __init__(self, code: str, message: str, *, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.detail = detail or {}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _required_artifact_fields(artifact: Mapping[str, Any]) -> dict[str, str]:
    fields = {
        "model_artifact_version": _text(artifact.get("model_artifact_version")),
        "calibrator_version": _text(artifact.get("calibrator_version")),
        "feature_transform_version": _text(artifact.get("feature_transform_version")),
        "specialist_version": _text(artifact.get("specialist_version")),
        "certification_id": _text(artifact.get("certification_id")),
        "feature_schema_version": _text(artifact.get("feature_schema_version")),
        "training_dataset_hash": _text(artifact.get("training_dataset_hash")),
        "training_code_sha": _text(artifact.get("training_code_sha")),
        "artifact_checksum": _text(artifact.get("artifact_checksum")),
        "lifecycle_state": _text(artifact.get("lifecycle_state")),
        "model_family": _text(artifact.get("model_family")),
    }
    missing = [name for name, value in fields.items() if not value]
    if missing:
        raise MLB1IPPersistenceError(
            "MLB_1IP_PREDICTION_PROVENANCE_INCOMPLETE",
            "certified 1IP artifact provenance was incomplete for immutable persistence",
            detail={"missing": missing},
        )
    if fields["lifecycle_state"] not in {"PROSPECTIVE_CERTIFIED", "CHAMPION"}:
        raise MLB1IPPersistenceError(
            "MLB_1IP_PREDICTION_PROVENANCE_INCOMPLETE",
            "1IP persistence requires a prospectively certified artifact lifecycle",
            detail={"lifecycle_state": fields["lifecycle_state"]},
        )
    return fields


def _evidence_mapping(row: Any, lineup_evidence: Mapping[str, Any], role_status: Mapping[str, Any]) -> dict[str, Any]:
    evidence = getattr(row, "evidence", None)
    captured = _text(getattr(evidence, "captured_at", None)) or datetime.now(timezone.utc).isoformat()
    role_timestamp = _text(getattr(evidence, "role_timestamp", None)) or captured
    game_log = list(getattr(evidence, "game_log", None) or [])
    box_score_log = list(getattr(evidence, "box_score_log", None) or [])
    if not box_score_log:
        box_score_log = [{"lineup_evidence": dict(lineup_evidence)}]
    opportunity = getattr(evidence, "opportunity_ledger", None)
    if not isinstance(opportunity, Mapping) or not opportunity:
        opportunity = {
            "status": "PASS",
            "starter_status": lineup_evidence.get("starter_status"),
            "official_lineup_status": lineup_evidence.get("official_lineup_status"),
        }
    source_timestamps = getattr(evidence, "source_timestamps", None)
    if not isinstance(source_timestamps, Mapping) or not source_timestamps:
        source_timestamps = {"MLB_1IP_LINEUP_EVIDENCE": captured}
    return {
        "captured_at": captured,
        "game_log": [float(v) for v in game_log],
        "box_score_log": box_score_log,
        "role_status": dict(getattr(evidence, "role_status", None) or role_status),
        "role_timestamp": role_timestamp,
        "opportunity_ledger": dict(opportunity),
        "source_timestamps": dict(source_timestamps),
        "evidence_version": _text(getattr(evidence, "evidence_version", None)) or "PROP_EVIDENCE_V1",
        "rate_provenance": _text(getattr(evidence, "rate_provenance", None)) or "MLB_1IP_OFFICIAL_LINEUP_EVIDENCE",
    }


def _snapshot(row: Any, evidence: Mapping[str, Any]) -> tuple[str, str, dict[str, Any]]:
    fingerprint_input = {
        "event_id": _text(row.event_id),
        "event_start_time": _text(row.event_start_time),
        "sport": "MLB",
        "player": _text(row.player),
        "stat_type": STAT_TYPE,
        "line": float(row.line),
        "captured_at": evidence["captured_at"],
        "game_log": evidence["game_log"],
        "box_score_log": evidence["box_score_log"],
        "role_status": evidence["role_status"],
        "role_timestamp": evidence["role_timestamp"],
        "opportunity_ledger": evidence["opportunity_ledger"],
        "source_timestamps": evidence["source_timestamps"],
        "evidence_version": evidence["evidence_version"],
        "rate_provenance": evidence["rate_provenance"],
        "hydration_status": "PASS",
        "blockers": [],
        "can_execute": False,
    }
    canonical = json.dumps(fingerprint_input, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    fingerprint = sha256(canonical.encode("utf-8")).hexdigest()
    snapshot_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"wow-prop-evidence:{fingerprint}"))
    payload = {
        "source_snapshot_id": snapshot_id,
        "captured_at": evidence["captured_at"],
        "event_id": _text(row.event_id),
        "event_start_time": _text(row.event_start_time),
        "sport": "MLB",
        "player": _text(row.player),
        "stat_type": STAT_TYPE,
        "line": float(row.line),
        "game_log": evidence["game_log"],
        "box_score_log": evidence["box_score_log"],
        "role_status": evidence["role_status"],
        "role_timestamp": evidence["role_timestamp"],
        "opportunity_ledger": evidence["opportunity_ledger"],
        "source_timestamps": evidence["source_timestamps"],
        "hydration_status": "PASS",
        "blockers": [],
        "evidence_version": evidence["evidence_version"],
        "can_execute": False,
    }
    return snapshot_id, fingerprint, payload


def persist_scored_mlb_1ip(
    *,
    market_api: Any,
    row: Any,
    artifact: Mapping[str, Any],
    result: Mapping[str, Any],
    lineup_evidence: Mapping[str, Any],
    role_status: Mapping[str, Any],
) -> dict[str, Any]:
    """Write the snapshot and non-publishable prediction for one scored 1IP row."""
    fields = _required_artifact_fields(artifact)
    persist_fn = getattr(getattr(getattr(market_api, "prod", None), "base_api", None), "_persist_fn", None)
    client_factory = getattr(getattr(market_api, "prod", None), "get_client", None)
    if not callable(persist_fn) or not callable(client_factory):
        raise MLB1IPPersistenceError(
            "PREDICTION_RECEIPT_UNAVAILABLE",
            "1IP scoring cannot persist an immutable receipt without the prediction ledger",
        )

    evidence = _evidence_mapping(row, lineup_evidence, role_status)
    snapshot_id, fingerprint, snapshot = _snapshot(row, evidence)
    try:
        client_factory().table("wow_prop_evidence_snapshots").upsert(
            snapshot,
            on_conflict="source_snapshot_id",
        ).execute()
    except Exception as exc:
        raise MLB1IPPersistenceError(
            "PROP_EVIDENCE_PERSISTENCE_UNAVAILABLE",
            "1IP evidence snapshot could not be persisted",
            detail={"error_type": type(exc).__name__},
        ) from exc

    bundle = CertifiedBundle(
        model_artifact_version=fields["model_artifact_version"],
        calibrator_version=fields["calibrator_version"],
        feature_transform_version=fields["feature_transform_version"],
        specialist_version=fields["specialist_version"],
        certification_id=fields["certification_id"],
        feature_schema_version=fields["feature_schema_version"],
        training_dataset_hash=fields["training_dataset_hash"],
        training_code_sha=fields["training_code_sha"],
        artifact_checksum=fields["artifact_checksum"],
        lifecycle_state=fields["lifecycle_state"],
        supported_sport="MLB",
        supported_stat_type=STAT_TYPE,
        supported_line_min=float(artifact.get("supported_line_min") or 0.0),
        supported_line_max=float(artifact.get("supported_line_max") or 0.0),
    )
    direction = _text(row.direction).upper()
    selected = result.get("calibrated_probability", result.get("selected_probability"))
    calibration_method = _text(result.get("calibration_method") or fields["calibrator_version"])
    prediction = PredictionRow(
        event_id=_text(row.event_id),
        event_start_time=_text(row.event_start_time),
        sport="MLB",
        player=_text(row.player),
        market_type=PROP_MARKET_TYPE,
        stat_type=STAT_TYPE,
        line=float(row.line),
        direction=direction,
        source_snapshot_id=snapshot_id,
        model_timestamp=datetime.now(timezone.utc).isoformat(),
        raw_model_probability=float(result["raw_probability"]),
        independent_model_probability=float(selected),
        effective_sample_size=float(result.get("selected_support_n") or artifact.get("training_rows") or 0),
        calibration_status=calibration_method,
        calibration_method=calibration_method,
        calibration_version=fields["calibrator_version"],
        calibration_training_n=int(artifact.get("training_rows") or result.get("selected_support_n") or 0),
        bounds_method_version=_text(result.get("bounds_method_version")) or EMPIRICAL_BOUNDS_METHOD,
        calibrated_probability=float(selected),
        calibrated_probability_lower_bound=float(result["calibrated_probability_lower_bound"]),
        calibrated_probability_upper_bound=float(result["calibrated_probability_upper_bound"]),
        money_lane_status=_text(getattr(row, "money_lane_status", None)) or "PAYOUT_UNRESOLVED",
        controlling_specialist=_text(result.get("controlling_specialist") or fields["specialist_version"]),
        model_provider_identity=PROP_PROVIDER_IDENTITY,
        model_family=fields["model_family"],
        model_artifact_version=fields["model_artifact_version"],
        model_artifact_checksum=fields["artifact_checksum"],
        model_bundle_fingerprint=bundle.bundle_fingerprint,
        model_artifact_lifecycle_state=fields["lifecycle_state"],
        feature_schema_version=fields["feature_schema_version"],
        feature_transform_version=fields["feature_transform_version"],
        feature_snapshot_hash=fingerprint,
        training_dataset_hash=fields["training_dataset_hash"],
        training_code_sha=fields["training_code_sha"],
        specialist_version=fields["specialist_version"],
        certification_id=fields["certification_id"],
        distribution_type="DISCRETE_PMF",
        probability_more=float(result["P_MORE"]),
        probability_less=float(result["P_LESS"]),
        push_probability=float(result.get("prob_push") or 0.0),
        blockers=list(result.get("blockers") or []),
        probability_publishable=False,
    )
    # Keep the specialist's held publication ceiling even if a future ledger
    # rule would otherwise treat a complete provenance row as publishable.
    prediction = determine_publishability(prediction)
    prediction.probability_publishable = False

    try:
        persisted = persist_fn(prediction)
    except Exception as exc:
        raise MLB1IPPersistenceError(
            "PREDICTION_PERSISTENCE_FAILED",
            "1IP prediction ledger write failed",
            detail={"error_type": type(exc).__name__},
        ) from exc
    if not isinstance(persisted, Mapping) or not persisted.get("prediction_id"):
        raise MLB1IPPersistenceError(
            "PROP_PREDICTION_LEDGER_WRITE_UNPROVEN",
            "1IP prediction ledger write did not return an immutable prediction id",
        )
    if persisted.get("probability_publishable") is True:
        raise MLB1IPPersistenceError(
            "MODEL_OUTPUT_INVALID",
            "1IP persistence returned a publishable receipt while publication remains held",
            detail={"prediction_id": persisted.get("prediction_id")},
        )
    return {
        "prediction_id": str(persisted["prediction_id"]),
        "source_snapshot_id": snapshot_id,
        "evidence_fingerprint": fingerprint,
        "probability_publishable": False,
        "can_execute": False,
        "prediction": dict(persisted),
    }
