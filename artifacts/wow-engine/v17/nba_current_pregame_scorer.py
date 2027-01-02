"""Unregistered fail-closed NBA current-pregame scorer integration seam.

Receipts from this module are engineering holds, not terminal-reducer inputs.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
import math
from typing import Any, Callable, Mapping

from basketball_team_event_specialist import (
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    MODEL_FAMILY,
    LogisticArtifact,
)
from v17.fitted_team_event_certification import (
    TeamEventCertificationError,
    resolve_certification,
)
from v17.multisport_team_event_calibration import (
    CalibrationArtifactInvalid,
    apply_binary_artifact,
    verify_calibration_payload_digest,
)
from nba_fit_corpus_window import (
    APPROVED_FIT_REGIMES,
    SEASON_RESET_FORM,
    fit_feature_schema_version,
    is_season_reset,
)
from v17.nba_fit_regime_identity import strict_fit_regime_for_version
from v17.team_event_capability_manifest import CERTIFIED_TEAM_EVENT_SPORTS
from v17.nba_event_identity import (
    NBAEventIdentityError,
    resolve_nba_current_event_identity,
)

CAN_EXECUTE = False
NBA_FEATURE_SCHEMAS = frozenset(
    {FEATURE_SCHEMA_VERSION}
    | {fit_feature_schema_version(regime) for regime in APPROVED_FIT_REGIMES}
)
CONFIRMED_ROTATION_STATES = frozenset({"CONFIRMED", "OFFICIAL", "COMPLETE", "PASS"})

# Typed evidence gaps this scorer can return. Each maps to a Native Research
# Engine blocker (v17.native_research.contract.SPECIALIST_BLOCKER_ALIASES), so an
# observed gap produces a research task instead of terminating unexamined.
NBA_LINEUP_EVIDENCE_MISSING = "NBA_LINEUP_EVIDENCE_MISSING"
NBA_INJURY_REPORT_NOT_CURRENT = "NBA_INJURY_REPORT_NOT_CURRENT"
NBA_LINEUP_UPDATE_TIMESTAMP_MISSING = "NBA_LINEUP_UPDATE_TIMESTAMP_MISSING"
NBA_CHANGED_STARTERS_RECEIPT_UNVERIFIED = "NBA_CHANGED_STARTERS_RECEIPT_UNVERIFIED"
NBA_STARTING_ROTATION_NOT_CONFIRMED = "NBA_STARTING_ROTATION_NOT_CONFIRMED"
LINEUP_EVIDENCE_GAP_CODES = (
    NBA_LINEUP_EVIDENCE_MISSING,
    NBA_INJURY_REPORT_NOT_CURRENT,
    NBA_LINEUP_UPDATE_TIMESTAMP_MISSING,
    NBA_CHANGED_STARTERS_RECEIPT_UNVERIFIED,
    NBA_STARTING_ROTATION_NOT_CONFIRMED,
)


def _is_sha256(value: Any) -> bool:
    token = str(value or "").strip().lower()
    return len(token) == 64 and all(ch in "0123456789abcdef" for ch in token)


def _artifact_feature_schema(model_version: Any) -> tuple[str, Any]:
    """Resolve the exact NBA feature schema named by an artifact version.

    Only NBA versions are classified here. Legacy and W3STD versions keep the
    cumulative schema; W3RESET versions require the season-reset schema. An
    unrecognised or ambiguous regime raises; it never inherits the cumulative schema.
    """
    regime = strict_fit_regime_for_version(model_version)
    schema = fit_feature_schema_version(regime)
    if schema not in NBA_FEATURE_SCHEMAS:
        raise ValueError("NBA_FEATURE_SCHEMA_UNSUPPORTED")
    return schema, regime


def _feature_regime_blocker(
    regime: Any,
    feature_package: Mapping[str, Any],
) -> str | None:
    """Require the current feature package to match the fitted design."""
    audit = feature_package.get("feature_audit")
    audit = audit if isinstance(audit, Mapping) else {}
    design = str(audit.get("feature_design") or "CUMULATIVE_FORM")
    if is_season_reset(regime):
        if design != SEASON_RESET_FORM or audit.get("fit_regime_tag") != regime.tag:
            return "NBA_FEATURE_REGIME_MISMATCH"
        return None
    # The cumulative producer sends no tag. One that is sent must be the artifact's.
    supplied = audit.get("fit_regime_tag")
    if design != "CUMULATIVE_FORM" or (
        supplied is not None and (regime is None or supplied != regime.tag)
    ):
        return "NBA_FEATURE_REGIME_MISMATCH"
    return None


def _timestamp(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)



def _validated_server_hydration(
    hydrated: Any, event_start_time: str,
) -> tuple[Mapping[str, Any], Mapping[str, Any], str] | None:
    """Fail-close the server-source boundary; never promote caller evidence.

    This checks the chronology and identity of an already server-owned
    response, not that a server producer or independent certification exists.
    Full feature, lineup, model and certification checks remain downstream.
    """
    if not isinstance(hydrated, Mapping):
        return None
    package = hydrated.get("feature_package") or hydrated
    lineup = hydrated.get("lineup_evidence")
    if not isinstance(package, Mapping) or not isinstance(lineup, Mapping) or not lineup:
        return None
    audit = package.get("feature_audit")
    if not isinstance(audit, Mapping):
        return None
    if not (
        audit.get("server_owned") is True
        or audit.get("source_authority") in ("SERVER_CANONICAL", "SERVER_OWNED")
    ):
        return None
    # Both attestation and replay are required by the existing feature scorer.
    if (
        audit.get("timestamp_attestation") != "VERIFIED"
        or audit.get("source_replay_status") != "RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS"
    ):
        return None
    source_id = str(package.get("source_snapshot_id") or "").strip()
    if not source_id:
        return None
    if hydrated.get("source_snapshot_id") not in (None, source_id):
        return None
    event_at = _timestamp(event_start_time)
    feature_at = _timestamp(
        audit.get("as_of") or audit.get("feature_timestamp")
        or package.get("feature_as_of") or audit.get("captured_at")
    )
    if (
        event_at is None
        or feature_at is None
        or feature_at >= event_at
        or feature_at > datetime.now(timezone.utc)
    ):
        return None
    return package, lineup, source_id


def _hold(
    code: str,
    blocker: str | tuple[str, ...],
    *,
    identity: Mapping[str, Any] | None = None,
    feature_package: Mapping[str, Any] | None = None,
    source_snapshot_id: str | None = None,
    typed_failure: str | None = None,
    certification: Any = None,
    champion_artifact: Mapping[str, Any] | None = None,
    calibration_artifact: Mapping[str, Any] | None = None,
    research_receipt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    identity = identity if isinstance(identity, Mapping) else {}
    feature_package = feature_package if isinstance(feature_package, Mapping) else {}
    feature_audit = feature_package.get("feature_audit")
    feature_audit = feature_audit if isinstance(feature_audit, Mapping) else {}
    champion_artifact = champion_artifact if isinstance(champion_artifact, Mapping) else {}
    calibration_artifact = calibration_artifact if isinstance(calibration_artifact, Mapping) else {}
    return {
        "status": "HOLD",
        "code": code,
        "typed_failure": typed_failure,
        "blockers": [blocker] if isinstance(blocker, str) else list(blocker),
        "sport": "NBA",
        "official_event_id": identity.get("event_id") or feature_package.get("official_event_id"),
        "home_team_id": identity.get("home_team_id") or feature_package.get("home_team_id"),
        "away_team_id": identity.get("away_team_id") or feature_package.get("away_team_id"),
        "identity_provider": identity.get("identity_provider"),
        "identity_resolution": identity.get("identity_resolution"),
        "source_snapshot_id": source_snapshot_id,
        "source_snapshot_timestamp": feature_package.get("source_snapshot_timestamp"),
        "feature_timestamp": feature_audit.get("feature_timestamp"),
        "feature_as_of": feature_audit.get("feature_as_of"),
        "dataset_id": feature_audit.get("dataset_id"),
        "certification_id": getattr(certification, "certification_id", None),
        "model_artifact_id": getattr(certification, "artifact_id", None),
        "model_artifact_version": champion_artifact.get("model_artifact_version")
        or getattr(certification, "model_version", None),
        "model_artifact_sha256": getattr(certification, "artifact_sha256", None),
        "calibration_artifact_id": getattr(certification, "calibration_artifact_id", None),
        "calibration_version": calibration_artifact.get("calibration_version"),
        "calibration_artifact_sha256": getattr(certification, "calibration_sha256", None),
        "raw_probability": None,
        "calibrated_probability": None,
        "calibrated_lower_bound": None,
        "calibrated_upper_bound": None,
        "research_receipt": dict(research_receipt) if isinstance(research_receipt, Mapping) else None,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def _feature_blocker(
    feature_package: Mapping[str, Any] | None,
    identity: Mapping[str, Any],
    *,
    source_snapshot_id: str | None,
    event_start_time: str,
) -> str | None:
    if not isinstance(feature_package, Mapping):
        return "NBA_CURRENT_PREGAME_FEATURE_HYDRATION_UNAVAILABLE"
    if feature_package.get("status") != "PASS":
        return "NBA_CURRENT_PREGAME_FEATURES_NOT_READY"
    if str(feature_package.get("sport") or "").upper() != "NBA":
        return "NBA_FEATURE_SPORT_MISMATCH"
    if str(feature_package.get("official_event_id") or "") != str(identity.get("event_id") or ""):
        return "NBA_FEATURE_EVENT_IDENTITY_MISMATCH"
    if (
        str(feature_package.get("home_team_id") or "") != str(identity.get("home_team_id") or "")
        or str(feature_package.get("away_team_id") or "") != str(identity.get("away_team_id") or "")
    ):
        return "NBA_FEATURE_TEAM_IDENTITY_MISMATCH"
    if _timestamp(feature_package.get("event_start_time_utc")) != _timestamp(event_start_time):
        return "NBA_FEATURE_EVENT_TIME_MISMATCH"
    if str(feature_package.get("feature_schema_version") or "") not in NBA_FEATURE_SCHEMAS:
        return "NBA_FEATURE_SCHEMA_MISMATCH"
    features = feature_package.get("features")
    if not isinstance(features, Mapping) or set(features) != set(FEATURE_NAMES):
        return "NBA_CURRENT_FEATURES_INCOMPLETE"
    for name in FEATURE_NAMES:
        value = features.get(name)
        if isinstance(value, bool):
            return "NBA_CURRENT_FEATURES_INVALID"
        try:
            if not math.isfinite(float(value)):
                return "NBA_CURRENT_FEATURES_INVALID"
        except (TypeError, ValueError, OverflowError):
            return "NBA_CURRENT_FEATURES_INVALID"

    audit = feature_package.get("feature_audit")
    if not isinstance(audit, Mapping):
        return "NBA_FEATURE_LINEAGE_MISSING"
    # A source captured with a runner clock and HTTP Date is useful research
    # but is explicitly NOT independently attested. The current NBA scorer
    # must refuse that input before any certified model inference, even if a
    # future release enables the controlling specialist and bounds policy.
    if audit.get("source_replay_status") != "RAW_CAPTURE_HASH_AND_EVENT_REPLAY_PASS":
        return "NBA_SOURCE_EVENT_REPLAY_NOT_VERIFIED"
    if audit.get("timestamp_attestation") != "VERIFIED":
        return "NBA_SOURCE_TIMESTAMP_ATTESTATION_NOT_VERIFIED"
    if not source_snapshot_id or feature_package.get("source_snapshot_id") != source_snapshot_id:
        return "NBA_SOURCE_SNAPSHOT_ID_MISMATCH"
    source_at = _timestamp(feature_package.get("source_snapshot_timestamp"))
    if source_at is None:
        return "NBA_SOURCE_SNAPSHOT_PROVENANCE_MISSING"
    if not audit.get("dataset_id"):
        return "NBA_FEATURE_DATASET_ID_MISSING"
    feature_at = _timestamp(audit.get("feature_timestamp"))
    event_at = _timestamp(event_start_time)
    if feature_at is None:
        return "NBA_FEATURE_TIMESTAMP_MISSING"
    if event_at is None or feature_at >= event_at:
        return "NBA_FEATURE_TIMESTAMP_INVALID_FOR_PREGAME"
    if source_at >= event_at:
        return "NBA_SOURCE_SNAPSHOT_AFTER_KICKOFF"
    if source_at > feature_at:
        return "NBA_SOURCE_SNAPSHOT_AFTER_FEATURE"
    feature_as_of = audit.get("feature_as_of")
    try:
        as_of_value = str(feature_as_of)
        as_of_datetime = datetime.fromisoformat(as_of_value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return "NBA_FEATURE_AS_OF_INVALID"
    if as_of_datetime.utcoffset() is None:
        if len(as_of_value) != 10:
            return "NBA_FEATURE_AS_OF_INVALID"
        if (
            as_of_datetime.date() > source_at.date()
            or as_of_datetime.date() > feature_at.date()
            or as_of_datetime.date() > event_at.date()
        ):
            return "NBA_FEATURE_AS_OF_AFTER_CUTOFF"
    elif as_of_datetime.astimezone(timezone.utc) > min(source_at, feature_at, event_at):
        return "NBA_FEATURE_AS_OF_AFTER_CUTOFF"
    return None


def _rotation_blocker(
    lineup_evidence: Mapping[str, Any] | None,
    feature_package: Mapping[str, Any],
) -> str | None:
    if not isinstance(lineup_evidence, Mapping):
        return NBA_LINEUP_EVIDENCE_MISSING
    injury_report = lineup_evidence.get("injury_report")
    if not isinstance(injury_report, Mapping) or str(injury_report.get("status") or "").upper() not in {
        "CURRENT",
        "CONFIRMED",
        "OFFICIAL",
    }:
        return NBA_INJURY_REPORT_NOT_CURRENT

    feature_audit = feature_package.get("feature_audit")
    feature_audit = feature_audit if isinstance(feature_audit, Mapping) else {}
    feature_at = _timestamp(feature_audit.get("feature_timestamp"))
    latest_material_at = _timestamp(lineup_evidence.get("latest_material_update_timestamp"))
    if latest_material_at is None:
        return NBA_LINEUP_UPDATE_TIMESTAMP_MISSING
    if feature_at is None:
        return "NBA_FEATURE_TIMESTAMP_MISSING"
    if latest_material_at > feature_at:
        return "NBA_STARTER_CHANGED_AFTER_FEATURE_HYDRATION"
    rotation = str(lineup_evidence.get("expected_starters_rotation") or "").upper()
    if rotation == "CHANGED":
        return NBA_CHANGED_STARTERS_RECEIPT_UNVERIFIED
    if rotation not in CONFIRMED_ROTATION_STATES:
        return NBA_STARTING_ROTATION_NOT_CONFIRMED
    return None


def _research_receipt(
    artifact: Mapping[str, Any],
    certification: Any,
    feature_package: Mapping[str, Any],
) -> dict[str, Any]:
    payload = artifact.get("artifact_payload")
    if not isinstance(payload, Mapping):
        raise ValueError("NBA_CERTIFIED_MODEL_ARTIFACT_PAYLOAD_INVALID")
    expected_schema, fit_regime = _artifact_feature_schema(
        getattr(certification, "model_version", None)
    )
    if (
        str(getattr(certification, "feature_schema_version", "") or "") != expected_schema
        or str(feature_package.get("feature_schema_version") or "") != expected_schema
        or _feature_regime_blocker(fit_regime, feature_package)
    ):
        raise ValueError("NBA_CERTIFIED_MODEL_ARTIFACT_PAYLOAD_MISMATCH")
    fields = (
        "sport",
        "model_family",
        "model_artifact_version",
        "feature_schema_version",
        "feature_names",
        "intercept",
        "coefficients",
        "means",
        "scales",
    )
    if any(field not in payload for field in fields):
        raise ValueError("NBA_CERTIFIED_MODEL_ARTIFACT_PAYLOAD_INVALID")
    checksum_payload = {field: payload[field] for field in fields}
    try:
        checksum = hashlib.sha256(
            json.dumps(checksum_payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    except (TypeError, ValueError) as exc:
        raise ValueError("NBA_CERTIFIED_MODEL_ARTIFACT_PAYLOAD_INVALID") from exc
    if (
        str(payload.get("sport") or "").upper() != "NBA"
        or payload.get("model_family") != MODEL_FAMILY
        or payload.get("model_artifact_version") != certification.model_version
        or payload.get("feature_schema_version") != expected_schema
        or tuple(payload.get("feature_names") or ()) != tuple(FEATURE_NAMES)
        or checksum != certification.artifact_sha256
    ):
        raise ValueError("NBA_CERTIFIED_MODEL_ARTIFACT_PAYLOAD_MISMATCH")
    try:
        fitted = LogisticArtifact(
            sport=str(payload["sport"]),
            model_family=str(payload["model_family"]),
            model_artifact_version=str(payload["model_artifact_version"]),
            feature_schema_version=str(payload["feature_schema_version"]),
            feature_names=tuple(payload["feature_names"]),
            intercept=float(payload["intercept"]),
            coefficients=tuple(float(value) for value in payload["coefficients"]),
            means=tuple(float(value) for value in payload["means"]),
            scales=tuple(float(value) for value in payload["scales"]),
            training_row_count=int(payload["training_row_count"]),
            holdout_row_count=int(payload["holdout_row_count"]),
            train_start_date=str(payload["train_start_date"]),
            train_end_date=str(payload["train_end_date"]),
            holdout_brier=float(payload["holdout_brier"]),
            holdout_log_loss=float(payload["holdout_log_loss"]),
            holdout_accuracy=float(payload["holdout_accuracy"]),
            artifact_checksum=checksum,
        )
        values = tuple(float(feature_package["features"][name]) for name in FEATURE_NAMES)
        raw_probability = fitted.raw_probability(values)
    except (KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError) as exc:
        raise ValueError("NBA_CERTIFIED_MODEL_ARTIFACT_PAYLOAD_INVALID") from exc
    if (
        len(fitted.coefficients) != len(FEATURE_NAMES)
        or len(fitted.means) != len(FEATURE_NAMES)
        or len(fitted.scales) != len(FEATURE_NAMES)
        or any(not math.isfinite(value) for value in (*fitted.coefficients, *fitted.means, *fitted.scales))
        or any(value <= 0 for value in fitted.scales)
        or not math.isfinite(fitted.intercept)
        or not math.isfinite(raw_probability)
        or not 0 < raw_probability < 1
    ):
        raise ValueError("NBA_CERTIFIED_MODEL_OUTPUT_INVALID")
    audit = feature_package["feature_audit"]
    return {
        "status": "RESEARCH_ONLY_NOT_FOR_PUBLICATION",
        "raw_probability": raw_probability,
        "certification_id": certification.certification_id,
        "model_artifact_id": certification.artifact_id,
        "model_artifact_version": certification.model_version,
        "model_artifact_sha256": certification.artifact_sha256,
        "calibration_artifact_id": certification.calibration_artifact_id,
        "calibration_artifact_sha256": certification.calibration_sha256,
        "official_event_id": feature_package["official_event_id"],
        "source_snapshot_id": feature_package["source_snapshot_id"],
        "source_snapshot_timestamp": feature_package["source_snapshot_timestamp"],
        "feature_timestamp": audit["feature_timestamp"],
        "feature_as_of": audit["feature_as_of"],
        "dataset_id": audit["dataset_id"],
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def resolve_nba_champion_artifact(client: Any, certification: Any) -> Mapping[str, Any]:
    """Load the exact certified basketball champion using the current-main RPC."""
    try:
        response = client.rpc(
            "wow_basketball_certified_model_artifact",
            {"p_sport": "NBA"},
        ).execute()
    except Exception as exc:  # noqa: BLE001 - preserve this as a scorer infrastructure failure
        raise RuntimeError("NBA_CERTIFIED_MODEL_ARTIFACT_LOOKUP_FAILED") from exc

    data = getattr(response, "data", None)
    row = data[0] if isinstance(data, list) and data else data
    if not isinstance(row, Mapping):
        raise LookupError("NBA_CERTIFIED_MODEL_ARTIFACT_NOT_FOUND")
    try:
        expected_schema, _ = _artifact_feature_schema(certification.model_version)
    except ValueError as exc:
        raise ValueError("NBA_CERTIFIED_MODEL_ARTIFACT_CERTIFICATION_MISMATCH") from exc
    if (
        str(row.get("sport") or "").upper() != "NBA"
        or str(row.get("model_family") or "") != MODEL_FAMILY
        or str(row.get("model_artifact_version") or "") != certification.model_version
        or str(row.get("feature_schema_version") or "") != expected_schema
        or str(getattr(certification, "feature_schema_version", "") or "") != expected_schema
        or str(row.get("artifact_checksum") or "").lower() != certification.artifact_sha256
        or not isinstance(row.get("artifact_payload"), Mapping)
    ):
        raise ValueError("NBA_CERTIFIED_MODEL_ARTIFACT_CERTIFICATION_MISMATCH")
    return row


def resolve_nba_calibrator_artifact(client: Any, certification: Any) -> Mapping[str, Any]:
    """Load the exact certified basketball calibrator using the database client."""
    cal_id = getattr(certification, "calibration_artifact_id", None)
    if not cal_id:
        raise LookupError("NBA_CERTIFIED_CALIBRATOR_UNAVAILABLE")
    try:
        response = client.rpc(
            "wow_basketball_certified_calibrator_artifact",
            {"p_sport": "NBA", "p_calibrator_id": str(cal_id)},
        ).execute()
    except Exception as exc:
        # Auth/transport/backend failure cannot be disguised as a missing artifact
        # or silently retried through an unverified direct-table query.
        raise RuntimeError("NBA_CALIBRATOR_RESOLUTION_FAILED") from exc
    data = getattr(response, "data", None)
    row = (data[0] if data else None) if isinstance(data, list) else data
    if row is None:
        raise LookupError("NBA_CERTIFIED_CALIBRATOR_UNAVAILABLE")
    if not isinstance(row, Mapping):
        raise ValueError("NBA_CERTIFIED_CALIBRATOR_INVALID")
    # The certified-calibrator RPC returns bound identity columns plus the
    # immutable artifact payload in one JSONB column. Unwrap so the bounds gate
    # below reads a single flat artifact. Database columns stay authoritative
    # for identity and fingerprint: a payload cannot restate its own hash or
    # rename its calibrator. Legacy flat rows bypass digest verification and
    # must fail closed; only the certified RPC nested shape is supported.
    payload = row.get("artifact_payload")
    bound_calibrator_id = str(
        row.get("calibration_artifact_id") or row.get("calibrator_id") or ""
    ).strip()
    declared_sha = str(row.get("calibration_sha256") or "").strip().lower()
    certified_sha = str(getattr(certification, "calibration_sha256", "") or "").strip().lower()
    # Identity must match the exact immutable calibrator the certification names.
    # A missing or malformed digest is never acceptable: shape alone is not proof.
    if (
        not _is_sha256(certified_sha)
        or bound_calibrator_id != str(cal_id).strip()
        or declared_sha != certified_sha
    ):
        raise ValueError("NBA_CERTIFIED_CALIBRATOR_CERTIFICATION_MISMATCH")
    if not isinstance(payload, Mapping) or "artifact_type" in row:
        raise ValueError("NBA_CERTIFIED_CALIBRATOR_INVALID")
    if isinstance(payload, Mapping):
        # The certified lookup row and the payload must be the same artifact: a
        # matching identity is not proof of content. Recompute SHA-256 over the
        # canonical payload and require it to equal BOTH the stored digest and
        # the independently certified digest. A changed platt coefficient or
        # residual with an unchanged declared digest fails here.
        certification_id = str(getattr(certification, "certification_id", "") or "").strip()
        if certification_id and str(row.get("certification_id") or "").strip() != certification_id:
            raise ValueError("NBA_CERTIFIED_CALIBRATOR_CERTIFICATION_MISMATCH")
        certified_method = str(getattr(certification, "calibration_method", "") or "").strip()
        if certified_method and str(row.get("calibration_method") or "") != certified_method:
            raise ValueError("NBA_CERTIFIED_CALIBRATOR_METHOD_MISMATCH")
        computed = verify_calibration_payload_digest(
            payload,
            declared_sha256=declared_sha,
            certified_sha256=certified_sha,
        )
        merged = dict(payload)
        merged["calibration_artifact_id"] = bound_calibrator_id
        merged["sport"] = row.get("sport")
        merged["calibration_sha256"] = computed
        merged["calibration_method"] = str(row.get("calibration_method") or "")
        merged["independent_verification_status"] = row.get("independent_verification_status")
        merged["certification_id"] = row.get("certification_id") or certification_id
        # This receipt is selected separately from the protected, independently
        # certified registry row. Never accept an approval embedded in the
        # content-hashed calibrator payload: it cannot hash itself.
        merged["bounds_approval_receipt"] = row.get("bounds_approval_receipt")
        row = merged
    if str(row.get("sport") or "").upper() != "NBA":
        raise ValueError("NBA_CERTIFIED_CALIBRATOR_CERTIFICATION_MISMATCH")
    return row


def prepare_nba_current_pregame_scorer_receipt(
    *,
    event_start_time: str,
    home_team_alias: str,
    away_team_alias: str,
    current_feature_package: Mapping[str, Any] | None,
    lineup_evidence: Mapping[str, Any] | None,
    source_snapshot_id: str | None,
    client: Any,
    identity_resolver: Callable[..., Mapping[str, Any]] = resolve_nba_current_event_identity,
    certification_resolver: Callable[..., Any] = resolve_certification,
    champion_artifact_resolver: Callable[[Any, Any], Mapping[str, Any]] = resolve_nba_champion_artifact,
    calibration_artifact_resolver: Callable[[Any, Any], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve current NBA identity and evidence, stopping at unapproved bounds."""
    try:
        identity = dict(
            identity_resolver(
                event_start_time=event_start_time,
                home_team_alias=home_team_alias,
                away_team_alias=away_team_alias,
            )
        )
    except NBAEventIdentityError as exc:
        return _hold(
            "MODEL_INPUTS_INSUFFICIENT",
            exc.code,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_INPUTS_INSUFFICIENT",
        )
    except Exception:
        return _hold(
            "MODEL_SCORER_FAILED",
            "NBA_CANONICAL_IDENTITY_RESOLUTION_FAILED",
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_SCORER_FAILED",
        )
    if (
        not identity.get("event_id")
        or not identity.get("home_team_id")
        or not identity.get("away_team_id")
        or identity.get("home_team_id") == identity.get("away_team_id")
    ):
        return _hold(
            "MODEL_INPUTS_INSUFFICIENT",
            "NBA_CANONICAL_IDENTITY_INCOMPLETE",
            identity=identity,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_INPUTS_INSUFFICIENT",
        )

    feature_blocker = _feature_blocker(
        current_feature_package,
        identity,
        source_snapshot_id=source_snapshot_id,
        event_start_time=event_start_time,
    )
    if feature_blocker:
        return _hold(
            "MODEL_INPUTS_INSUFFICIENT",
            feature_blocker,
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_INPUTS_INSUFFICIENT",
        )

    rotation_blocker = _rotation_blocker(lineup_evidence, current_feature_package)
    if rotation_blocker:
        return _hold(
            "MODEL_INPUTS_INSUFFICIENT",
            rotation_blocker,
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_INPUTS_INSUFFICIENT",
        )

    controlling_specialist = CERTIFIED_TEAM_EVENT_SPORTS.get("NBA")
    if not controlling_specialist:
        return _hold(
            "MODEL_UNAVAILABLE",
            "NBA_CONTROLLING_SPECIALIST_NOT_CERTIFIED",
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_UNAVAILABLE",
        )

    try:
        certification = certification_resolver(client, sport="NBA", league_scope="NBA")
    except TeamEventCertificationError as exc:
        if exc.code in {
            "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED",
            "TEAM_EVENT_SPECIALIST_CERTIFICATION_REVOKED",
        }:
            typed = "MODEL_UNAVAILABLE"
        elif exc.code == "TEAM_EVENT_CERTIFICATION_REGISTRY_UNAVAILABLE":
            typed = "MODEL_SCORER_FAILED"
        elif exc.code == "TEAM_EVENT_CERTIFICATION_REGISTRY_INVALID_RESPONSE":
            typed = "MODEL_OUTPUT_INVALID"
        else:
            typed = "MODEL_OUTPUT_INVALID"
        return _hold(
            typed,
            exc.code,
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure=typed,
        )
    except Exception:
        return _hold(
            "MODEL_SCORER_FAILED",
            "NBA_CERTIFICATION_RESOLUTION_FAILED",
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_SCORER_FAILED",
        )

    scope_mismatch = (
        certification.sport != "NBA"
        or certification.league_scope != "NBA"
        or certification.controlling_specialist != controlling_specialist
        or certification.model_family != MODEL_FAMILY
    )
    if scope_mismatch:
        return _hold(
            "MODEL_UNAVAILABLE",
            "NBA_CERTIFICATION_SPECIALIST_SCOPE_OR_MODEL_MISMATCH",
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_UNAVAILABLE",
            certification=certification,
        )
    # Past this point the registry names an NBA model. A regime or schema it
    # cannot state correctly is invalid registry output, not a missing model.
    registry_blocker = None
    try:
        expected_schema, fit_regime = _artifact_feature_schema(certification.model_version)
        if certification.feature_schema_version != expected_schema:
            registry_blocker = "NBA_CERTIFICATION_FEATURE_SCHEMA_MISMATCH"
    except ValueError as exc:
        registry_blocker = str(exc)
    if registry_blocker:
        return _hold(
            "MODEL_OUTPUT_INVALID",
            registry_blocker,
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_OUTPUT_INVALID",
            certification=certification,
        )
    if str(current_feature_package.get("feature_schema_version") or "") != expected_schema:
        return _hold(
            "MODEL_INPUTS_INSUFFICIENT",
            "NBA_FEATURE_SCHEMA_MISMATCH",
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_INPUTS_INSUFFICIENT",
            certification=certification,
        )
    regime_blocker = _feature_regime_blocker(fit_regime, current_feature_package)
    if regime_blocker:
        return _hold(
            "MODEL_INPUTS_INSUFFICIENT",
            regime_blocker,
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_INPUTS_INSUFFICIENT",
            certification=certification,
        )
    try:
        champion_artifact = champion_artifact_resolver(client, certification)
    except LookupError as exc:
        return _hold(
            "MODEL_UNAVAILABLE",
            str(exc),
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_UNAVAILABLE",
            certification=certification,
        )
    except ValueError as exc:
        return _hold(
            "MODEL_OUTPUT_INVALID",
            str(exc),
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_OUTPUT_INVALID",
            certification=certification,
        )
    except Exception:
        return _hold(
            "MODEL_SCORER_FAILED",
            "NBA_CHAMPION_ARTIFACT_RESOLUTION_FAILED",
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_SCORER_FAILED",
            certification=certification,
        )

    try:
        research_receipt = _research_receipt(
            champion_artifact,
            certification,
            current_feature_package,
        )
    except ValueError as exc:
        return _hold(
            "MODEL_OUTPUT_INVALID",
            str(exc),
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_OUTPUT_INVALID",
            certification=certification,
            champion_artifact=champion_artifact,
        )
    except Exception:
        return _hold(
            "MODEL_SCORER_FAILED",
            "NBA_FITTED_RESEARCH_SCORER_FAILED",
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_SCORER_FAILED",
            certification=certification,
            champion_artifact=champion_artifact,
        )

    if calibration_artifact_resolver is None:
        return _hold(
            "MODEL_INPUTS_INSUFFICIENT",
            "NBA_CALIBRATOR_PAYLOAD_RESOLVER_UNAVAILABLE",
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_INPUTS_INSUFFICIENT",
            certification=certification,
            champion_artifact=champion_artifact,
            research_receipt=research_receipt,
        )
    try:
        calibration_artifact = calibration_artifact_resolver(client, certification)
    except CalibrationArtifactInvalid as exc:
        return _hold(
            "MODEL_INPUTS_INSUFFICIENT",
            exc.blockers,
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_INPUTS_INSUFFICIENT",
            certification=certification,
            champion_artifact=champion_artifact,
            research_receipt=research_receipt,
        )
    except LookupError:
        return _hold(
            "MODEL_INPUTS_INSUFFICIENT",
            "NBA_CERTIFIED_CALIBRATOR_UNAVAILABLE",
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_INPUTS_INSUFFICIENT",
            certification=certification,
            champion_artifact=champion_artifact,
            research_receipt=research_receipt,
        )
    except ValueError:
        return _hold(
            "MODEL_OUTPUT_INVALID",
            "NBA_CERTIFIED_CALIBRATOR_INVALID",
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_OUTPUT_INVALID",
            certification=certification,
            champion_artifact=champion_artifact,
            research_receipt=research_receipt,
        )
    except Exception:
        return _hold(
            "MODEL_SCORER_FAILED",
            "NBA_CALIBRATOR_RESOLUTION_FAILED",
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_SCORER_FAILED",
            certification=certification,
            champion_artifact=champion_artifact,
            research_receipt=research_receipt,
        )

    # A certified calibrator can only be scored against bounds independently
    # preapproved in a SEPARATE protected registry receipt. The receipt binds
    # the exact SHA of the immutable calibrator payload; placing a self-hash in
    # the payload is mathematically circular and can never prove approval.
    bounds = (
        calibration_artifact.get("bounds_approval_receipt")
        if isinstance(calibration_artifact, Mapping) else None
    )
    bounds_approved = (
        isinstance(calibration_artifact, Mapping)
        and isinstance(bounds, Mapping)
        and calibration_artifact.get("artifact_type") == "BINARY_PLATT_CALIBRATOR"
        and calibration_artifact.get("health_status") == "PASS"
        and calibration_artifact.get("certification_status") == "PASS"
        and calibration_artifact.get("calibration_version") != "NBA_PLATT_REVIEW_REQUIRED"
        and str(calibration_artifact.get("calibration_artifact_id") or "")
        == str(getattr(certification, "calibration_artifact_id", ""))
        and str(calibration_artifact.get("calibration_sha256") or "").lower()
        == str(getattr(certification, "calibration_sha256", "")).lower()
        and bounds.get("status") == "APPROVED"
        and bounds.get("policy_version") == "NBA_DYNAMIC_BOUNDS_V1"
        and bounds.get("independent_verification_status") == "PASS"
        and bounds.get("can_execute") is False
        and str(bounds.get("certification_id") or "")
        == str(getattr(certification, "certification_id", ""))
        and str(bounds.get("calibration_artifact_id") or "")
        == str(getattr(certification, "calibration_artifact_id", ""))
        and str(bounds.get("calibration_sha256") or "").lower()
        == str(getattr(certification, "calibration_sha256", "")).lower()
        and getattr(certification, "independent_verification_status", None) == "PASS"
        and getattr(certification, "certification_status", None) == "CERTIFIED"
    )
    if not bounds_approved:
        return _hold(
            "MODEL_INPUTS_INSUFFICIENT",
            "NBA_DYNAMIC_BOUNDS_POLICY_NOT_APPROVED",
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_INPUTS_INSUFFICIENT",
            certification=certification,
            champion_artifact=champion_artifact,
            calibration_artifact=calibration_artifact,
            research_receipt=research_receipt,
        )

    try:
        calibrated = apply_binary_artifact(
            float(research_receipt["raw_probability"]),
            calibration_artifact,
            "NBA",
        )
        point = float(calibrated["calibrated_probability"])
        residual = float(calibrated["historical_residual_quantile_90"])
        lower_bound = max(0.001, round(point - residual, 6))
        upper_bound = min(0.999, round(point + residual, 6))
    except CalibrationArtifactInvalid as exc:
        return _hold(
            "MODEL_INPUTS_INSUFFICIENT",
            exc.blockers,
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_INPUTS_INSUFFICIENT",
            certification=certification,
            champion_artifact=champion_artifact,
            calibration_artifact=calibration_artifact,
            research_receipt=research_receipt,
        )
    except Exception:
        return _hold(
            "MODEL_OUTPUT_INVALID",
            "NBA_DYNAMIC_BOUNDS_CALCULATION_FAILED",
            identity=identity,
            feature_package=current_feature_package,
            source_snapshot_id=source_snapshot_id,
            typed_failure="MODEL_OUTPUT_INVALID",
            certification=certification,
            champion_artifact=champion_artifact,
            calibration_artifact=calibration_artifact,
            research_receipt=research_receipt,
        )

    return {
        "status": "SCORED",
        "code": "NBA_PREGAME_SCORED",
        "sport": "NBA",
        "official_event_id": identity.get("event_id") or current_feature_package.get("official_event_id"),
        "home_team_id": identity.get("home_team_id") or current_feature_package.get("home_team_id"),
        "away_team_id": identity.get("away_team_id") or current_feature_package.get("away_team_id"),
        "identity_provider": identity.get("identity_provider"),
        "identity_resolution": identity.get("identity_resolution"),
        "source_snapshot_id": source_snapshot_id,
        "source_snapshot_timestamp": current_feature_package.get("source_snapshot_timestamp"),
        "feature_timestamp": (
            current_feature_package.get("feature_audit", {}).get("feature_timestamp")
            if isinstance(current_feature_package.get("feature_audit"), Mapping)
            else None
        ),
        "feature_as_of": (
            current_feature_package.get("feature_audit", {}).get("feature_as_of")
            if isinstance(current_feature_package.get("feature_audit"), Mapping)
            else None
        ),
        "dataset_id": (
            current_feature_package.get("feature_audit", {}).get("dataset_id")
            if isinstance(current_feature_package.get("feature_audit"), Mapping)
            else None
        ),
        "certification_id": getattr(certification, "certification_id", None),
        "model_artifact_id": getattr(certification, "artifact_id", None),
        "model_artifact_version": champion_artifact.get("model_artifact_version")
        or getattr(certification, "model_version", None),
        "model_artifact_sha256": getattr(certification, "artifact_sha256", None),
        "calibration_artifact_id": getattr(certification, "calibration_artifact_id", None),
        "calibration_version": calibrated["calibration_version"],
        "calibration_method": calibrated["calibration_method"],
        "calibration_training_n": calibrated["calibration_training_n"],
        "calibration_source_data_hash": calibrated["calibration_source_data_hash"],
        "calibration_split_hash": calibrated["calibration_split_hash"],
        "calibration_artifact_sha256": getattr(certification, "calibration_sha256", None),
        "raw_probability": round(float(research_receipt["raw_probability"]), 6),
        "calibrated_probability": round(point, 6),
        "calibrated_lower_bound": lower_bound,
        "calibrated_upper_bound": upper_bound,
        "dynamic_uncertainty": round(residual, 6),
        "research_receipt": dict(research_receipt) if isinstance(research_receipt, Mapping) else None,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def score_nba_team_event_request(
    req: Any,
    *,
    event_api: Any = None,
    canonical_hydration_required: bool = True,
) -> dict[str, Any]:
    """Score one NBA team/event request through the registered V17 bridge."""
    import v17.team_event_bridge_runtime as bridges
    import v17.team_event_request_runtime as base_runtime
    from fastapi import HTTPException

    try:
        route = base_runtime.resolve_host_route(
            req.requester_host_identity,
            req.candidate_family,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": str(exc),
                "probability_publishable": False,
                "rank_eligible": False,
                "can_execute": False,
            },
        ) from exc
    if route.controlling_engine_identity != base_runtime.LLP_TEAM_BETTING_ENGINE:
        raise HTTPException(
            status_code=422,
            detail=base_runtime._augment_detail(
                {
                    "code": "TEAM_EVENT_CONTROLLING_ENGINE_MISMATCH",
                    "probability_publishable": False,
                    "rank_eligible": False,
                },
                req,
            ),
        )
    errors = base_runtime._base_errors(req)
    if errors:
        raise HTTPException(
            status_code=422,
            detail=base_runtime._augment_detail(
                {
                    "code": "TEAM_EVENT_CONTRACT_INVALID",
                    "errors": errors,
                    "probability_publishable": False,
                    "rank_eligible": False,
                },
                req,
            ),
        )

    get_client = getattr(event_api, "get_client", None)
    client = get_client() if callable(get_client) else getattr(event_api, "client", None)
    if client is None and (hasattr(event_api, "table") or hasattr(event_api, "rpc")):
        client = event_api

    evidence = getattr(req, "sport_specific_evidence", None)
    evidence_map = dict(evidence) if isinstance(evidence, Mapping) else {}

    # Request-provided feature packages, rotations and source IDs have no
    # hydration authority. Only the registered server producer may supply them.
    feature_package = None
    lineup_evidence = None
    server_snapshot_id = None
    server_hydrated = False
    hydration_failure_code = None
    hydration_failure_typed = "MODEL_INPUTS_INSUFFICIENT"
    hydration_error_type = None
    hydrate = getattr(event_api, "hydrate_nba_features", None)
    if callable(hydrate):
        try:
            server_evidence = hydrate(req)
            event_start = str(
                getattr(req, "event_start_time_utc", "")
                or getattr(req, "event_start_time", "")
                or ""
            )
            verified = _validated_server_hydration(server_evidence, event_start)
            if verified is not None:
                feature_package, lineup_evidence, server_snapshot_id = verified
                server_hydrated = True
        except Exception as exc:
            # A producer fault never authorizes fallback to caller-supplied
            # features. Preserve the producer's native typed code when it has
            # one; otherwise keep the canonical-hydration HOLD.
            server_hydrated = False
            hydration_error_type = type(exc).__name__
            raw_code = getattr(exc, "code", None)
            if isinstance(raw_code, str) and raw_code.strip():
                hydration_failure_code = raw_code.strip()
            # An unknown certified regime is invalid registry output, not
            # missing inputs. Keep the same typed failure as the direct scorer.
            if hydration_failure_code == "NBA_FIT_REGIME_UNRECOGNISED":
                hydration_failure_typed = "MODEL_OUTPUT_INVALID"

    if canonical_hydration_required:
        if not server_hydrated:
            extra: dict[str, Any] = {
                "model_invoked": False,
                "canonical_hydration_required": True,
            }
            if hydration_error_type:
                extra["hydration_error_type"] = hydration_error_type
            if hydration_failure_code:
                extra["hydration_failure_code"] = hydration_failure_code
            code = hydration_failure_typed
            status_code = (
                422 if code == "MODEL_INPUTS_INSUFFICIENT"
                else 409 if code == "MODEL_UNAVAILABLE" else 500
            )
            raise bridges._model_failure_detail(
                req,
                code=code,
                blocker=(
                    hydration_failure_code
                    or "NBA_CANONICAL_SERVER_HYDRATION_UNAVAILABLE"
                ),
                status_code=status_code,
                extra=extra,
            )
    else:
        if not server_hydrated:
            raise bridges._model_failure_detail(
                req,
                code="MODEL_INPUTS_INSUFFICIENT",
                blocker="NBA_UNTRUSTED_CALLER_FEATURES_REJECTED",
                status_code=422,
                extra={"model_invoked": False, "canonical_hydration_required": False},
            )

    scout_research_barrier = base_runtime._run_mandatory_scout_research(req)

    home_alias, away_alias = getattr(req, "_canonical_nba_team_aliases", None) or (
        str(getattr(req, "home_team", "") or evidence_map.get("home_team_alias", "")),
        str(getattr(req, "away_team", "") or evidence_map.get("away_team_alias", "")),
    )
    receipt = prepare_nba_current_pregame_scorer_receipt(
        event_start_time=str(
            getattr(req, "event_start_time_utc", "")
            or getattr(req, "event_start_time", "")
            or evidence_map.get("event_start_time_utc", "")
        ),
        home_team_alias=home_alias,
        away_team_alias=away_alias,
        current_feature_package=feature_package,
        lineup_evidence=lineup_evidence,
        source_snapshot_id=server_snapshot_id,
        client=client,
        identity_resolver=resolve_nba_current_event_identity,
        calibration_artifact_resolver=resolve_nba_calibrator_artifact,
    )

    if receipt.get("status") == "HOLD" or receipt.get("typed_failure"):
        code = receipt.get("typed_failure") or receipt.get("code") or "MODEL_INPUTS_INSUFFICIENT"
        blocker = receipt["blockers"][0] if receipt.get("blockers") else "NBA_PREGAME_HOLD"
        status_code = 422 if code == "MODEL_INPUTS_INSUFFICIENT" else 409 if code == "MODEL_UNAVAILABLE" else 500
        raise bridges._model_failure_detail(
            req,
            code=code,
            blocker=blocker,
            status_code=status_code,
            extra={
                "blockers": receipt.get("blockers"),
                "model_invoked": bool(
                    isinstance(receipt.get("research_receipt"), Mapping)
                    and receipt["research_receipt"].get("raw_probability") is not None
                ),
                "nba_receipt": receipt,
            },
        )

    point = float(receipt["calibrated_probability"])
    lower = float(receipt["calibrated_lower_bound"])
    upper = float(receipt["calibrated_upper_bound"])
    away_prob = round(1.0 - point, 6)
    away_lower = round(max(0.001, away_prob - float(receipt["dynamic_uncertainty"])), 6)
    away_upper = round(min(0.999, away_prob + float(receipt["dynamic_uncertainty"])), 6)

    # Model research may be computed, but no authenticated immutable prediction
    # has been persisted and the global reducer has not approved publication.
    result = {
        "candidate_id": str(getattr(req, "event_key", "") or getattr(req, "official_event_id", "") or ""),
        "sport": "NBA",
        "league": getattr(req, "league", "NBA"),
        "official_event_id": str(receipt.get("official_event_id") or getattr(req, "official_event_id", "")),
        "event_key": str(getattr(req, "event_key", "") or getattr(req, "official_event_id", "") or ""),
        "event_start_time_utc": str(getattr(req, "event_start_time_utc", "")),
        "home_team": str(getattr(req, "home_team", "")),
        "away_team": str(getattr(req, "away_team", "")),
        "controlling_specialist": "NBA_GAME_WIN_PROBABILITY_EXPERT_V1",
        "model_family": MODEL_FAMILY,
        "model_version": receipt.get("model_artifact_version"),
        "outcome_space": "HOME_AWAY_WINNER",
        "raw_model_probability": receipt.get("raw_probability"),
        "calibrated_probability": point,
        "calibrated_lower_bound": lower,
        "calibrated_upper_bound": upper,
        "calibrated_home_probability": point,
        "calibrated_home_lower_bound": lower,
        "calibrated_home_upper_bound": upper,
        "calibrated_away_probability": away_prob,
        "calibrated_away_lower_bound": away_lower,
        "calibrated_away_upper_bound": away_upper,
        "dynamic_uncertainty": receipt.get("dynamic_uncertainty"),
        "source_snapshot_id": receipt.get("source_snapshot_id"),
        "source_snapshot_timestamp": receipt.get("source_snapshot_timestamp"),
        "calibration_method": receipt.get("calibration_method"),
        "calibration_version": receipt.get("calibration_version"),
        "calibration_training_n": receipt.get("calibration_training_n"),
        "calibration_source_data_hash": receipt.get("calibration_source_data_hash"),
        "calibration_split_hash": receipt.get("calibration_split_hash"),
        "calibration_artifact_fingerprint": receipt.get("calibration_artifact_sha256"),
        "model_status": "RESEARCH_ONLY_NOT_FOR_PUBLICATION",
        "model_invoked": True,
        "requester_host_identity": route.requester_host_identity,
        "controlling_engine_identity": base_runtime.LLP_TEAM_BETTING_ENGINE,
        "candidate_family": route.candidate_family,
        "scout_research_barrier": scout_research_barrier,
        "global_terminal_authority": "V17_TERMINAL_REDUCER",
        "terminal_label": "MODEL_RESEARCH_ONLY_HOLD",
        "terminal_ceiling": "MODEL_RESEARCH_ONLY_HOLD",
        "probability_publishable": False,
        "rank_eligible": False,
        "code": "LLP_EVENT_GOVERNANCE_NOT_PROVEN",
        "blockers": [
            "LLP_EVENT_GOVERNANCE_NOT_PROVEN",
            "NBA_IMMUTABLE_PREDICTION_RECEIPT_UNAVAILABLE",
        ],
        "blend_publishable": False,
        "host_terminal_authority": False,
        "can_execute": False,
        "nba_receipt": receipt,
    }
    return result


__all__ = [
    "CAN_EXECUTE",
    "prepare_nba_current_pregame_scorer_receipt",
    "resolve_nba_champion_artifact",
    "resolve_nba_calibrator_artifact",
    "score_nba_team_event_request",
]
