"""Read-only V17 Certification Readiness Controller.

This module reports the certification readiness of every exact sport x market x
player-prop route. It is deliberately an audit/reporting control plane only:

* it never fits, calibrates, scores, ranks, certifies, promotes, registers, or
  publishes a model;
* it never fabricates a probability or weakens a threshold;
* it enforces ``can_execute=false`` and reports the authoritative terminal
  authority as ``V17_TERMINAL_REDUCER``.

A route is reported as ``certified`` only when all six gates pass for the same
exact artifact. The six gates, in order, are:

    1. FITTED_CANDIDATE
    2. CALIBRATION_EVIDENCE
    3. CERTIFICATION
    4. GOVERNED_PROMOTION
    5. PRODUCTION_REGISTRATION
    6. PRODUCTION_ACCEPTANCE

Gate 6 requires a real production canonical Action receipt and a terminal result
from ``V17_TERMINAL_REDUCER``. When a gate is not ``PASS``, the report gives the
first failing gate and points to the next missing piece of evidence. Missing
evidence stays a typed HOLD; a contradiction stays a typed FAIL. A downstream
gate can never erase an upstream blocker.

Callers may supply evidence observations for gates 1-5 (for example from a
dated audit packet) or provide a read-only production evidence source.
Production registry rows, canonical Action receipts, and terminal results are
loaded through ``v17.certification_readiness_source.ReadOnlyProductionEvidenceSource``
using SELECT-only queries against fixed production tables. Gate 2 requires a
controller-issued attestation for a reviewed policy bound to the exact route,
artifact version and checksum, calibrator, feature schema, cohort, and method;
caller-supplied policy mappings and weak bounds are rejected. Gate 6 requires
source-issued attestations on both the Action receipt and the terminal result;
caller-supplied production flags or source strings are never accepted as proof.
The controller itself never writes to a production database and never grants
execution authority.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from typing import Any, Iterable, Mapping
import weakref

from v17.host_routing import accepted_full_model_operation_ids
from v17.prop_capability_manifest import (
    DECLARED_PROP_LANES,
    normalize_prop_sport,
    normalize_prop_stat,
)
from v17.team_event_capability_manifest import (
    CERTIFIED_TEAM_EVENT_SPORTS,
    DECLARED_TEAM_EVENT_SPECIALIST_IDENTITIES,
    EXPECTED_TEAM_EVENT_SPORTS,
    normalize_team_event_sport,
)

CAN_EXECUTE = False
PROBABILITY_PUBLISHABLE = False
REPORT_ONLY = True
AUTOMATIC_CERTIFICATION = False
AUTOMATIC_PROMOTION = False
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"
ACTION_RECEIPT_SOURCE_TABLE = "wow_prop_action_canary_receipts"
TERMINAL_RESULT_SOURCE_TABLE = "wow_pick_request_row_states"
CONTROLLER_VERSION = "V17_CERTIFICATION_READINESS_CONTROLLER_V1"
REPORT_SCHEMA_VERSION = "V17_CERTIFICATION_READINESS_REPORT_V1"


class ProductionEvidenceSourceError(RuntimeError):
    """Base class for read-only production evidence source failures."""

    code = "PRODUCTION_EVIDENCE_SOURCE_ERROR"


class ProductionEvidenceSourceUnavailable(ProductionEvidenceSourceError):
    """Typed fail-closed store failure; never collapsed into an empty result."""

    code = "PRODUCTION_EVIDENCE_SOURCE_UNAVAILABLE"

    def __init__(self, *, table: str, error_type: str) -> None:
        self.table = str(table or "UNKNOWN")
        self.error_type = str(error_type or "ERROR")
        super().__init__(f"{self.code}:{self.table}:{self.error_type}")

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "table": self.table,
            "error_type": self.error_type,
            "can_execute": False,
        }


_ISSUED_SOURCE_ATTESTATIONS: weakref.WeakKeyDictionary["ReadOnlySourceAttestation", bool] = (
    weakref.WeakKeyDictionary()
)

# Controller guardrails for reviewed gate-2 policies: a reviewed policy may be
# stricter than these bounds, but it can never be weaker.
_REVIEWED_POLICY_MIN_SAMPLE_N = 200
_REVIEWED_POLICY_MAX_BRIER_SCORE = 0.30
_REVIEWED_POLICY_MAX_LOG_LOSS = 0.75
_REVIEWED_POLICY_MAX_ECE = 0.10
_REVIEWED_POLICY_MAX_ABS_CALIBRATION_BIAS = 0.10
_REVIEWED_POLICY_MIN_LOWER_BOUND_RELIABILITY_MARGIN = 0.0
_REVIEWED_POLICY_REVIEW_TOKENS = frozenset({"APPROVED", "PASS", "REVIEWED", "CERTIFIED"})
_REVIEWED_POLICY_REVIEWER_DENYLIST = frozenset(
    {"SELF", "CALLER", "ANONYMOUS", "UNKNOWN", "NONE", "NULL", "TEST", "FIXTURE", "MOCK", "FAKE"}
)
_REVIEWED_CALIBRATION_POLICY_REGISTRY: dict[str, Mapping[str, Any]] = {}


@dataclass(frozen=True, eq=False)
class ReadOnlySourceAttestation:
    """Opaque proof that a fixed read-only query produced an exact payload.

    Gate-6 attestations bind to the payload digest, route, prediction ID,
    source, and table. Only attestations issued by the source adapter's
    internal issuer are valid. Mapping inputs and caller-supplied production
    flags cannot populate one.
    """

    source_id: str
    source_kind: str
    table: str
    read_only: bool = True
    route_id: str | None = None
    prediction_id: str | None = None
    payload_sha256: str | None = None


_ISSUED_REVIEWED_CALIBRATION_POLICY_ATTESTATIONS: weakref.WeakKeyDictionary[
    "ReviewedCalibrationPolicyAttestation", bool
] = weakref.WeakKeyDictionary()


@dataclass(frozen=True, eq=False)
class ReviewedCalibrationPolicyAttestation:
    """Opaque controller proof for a reviewed, exact-artifact policy.

    Gate 2 accepts only attestations issued by the controller's internal
    reviewer. The attestation binds the reviewed policy to the exact route,
    artifact version and checksum, calibrator, feature schema, cohort, and
    calibration method. Caller-supplied policy mappings are never accepted.
    """

    policy_id: str
    route_id: str
    model_artifact_version: str
    artifact_checksum: str
    calibrator_version: str
    feature_schema_version: str
    calibration_cohort: str
    calibration_method: str
    review_status: str
    reviewed_by: str
    min_forward_validation_n: int | None
    min_settled_predictions: int | None
    max_brier_score: float
    max_log_loss: float
    max_ece: float
    max_abs_calibration_bias: float
    min_lower_bound_reliability_margin: float


_REVIEWED_POLICY_FIELDS = frozenset(
    ReviewedCalibrationPolicyAttestation.__dataclass_fields__
)


@dataclass(frozen=True)
class ProductionEvidenceLoadResult:
    """Observations and non-secret source metadata returned by a source adapter."""

    observations: tuple[CertificationRouteEvidence | Mapping[str, Any], ...]
    metadata: Mapping[str, Any] = field(default_factory=dict)


def _source_attestation_payload_sha256(payload: Mapping[str, Any]) -> str:
    if not isinstance(payload, Mapping):
        raise ValueError("source attestation payload must be a mapping")
    canonical = json.dumps(
        dict(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def _source_attestation_prediction_id(payload: Mapping[str, Any] | None) -> str | None:
    if not isinstance(payload, Mapping):
        return None
    return _valid_text_value(_first_value(payload, keys=("prediction_id",)))


def _issue_source_attestation(
    *,
    source_id: str,
    source_kind: str,
    table: str,
    route_id: str | None = None,
    prediction_id: str | None = None,
    payload_sha256: str | None = None,
) -> ReadOnlySourceAttestation:
    """Internal issuer used only by the fixed read-only evidence adapter."""
    attestation = ReadOnlySourceAttestation(
        source_id=_text(source_id) or "UNKNOWN_SOURCE",
        source_kind=_text(source_kind) or "UNKNOWN_KIND",
        table=_text(table) or "UNKNOWN_TABLE",
        read_only=True,
        route_id=_text(route_id),
        prediction_id=_text(prediction_id),
        payload_sha256=(_text(payload_sha256) or "").lower() or None,
    )
    _ISSUED_SOURCE_ATTESTATIONS[attestation] = True
    return attestation


def _issue_bound_source_attestation(
    *,
    source_id: str,
    source_kind: str,
    table: str,
    route_id: str | None,
    payload: Mapping[str, Any],
) -> ReadOnlySourceAttestation | None:
    prediction_id = _source_attestation_prediction_id(payload)
    normalized_route_id = _text(route_id)
    if prediction_id is None or normalized_route_id is None:
        return None
    return _issue_source_attestation(
        source_id=source_id,
        source_kind=source_kind,
        table=table,
        route_id=normalized_route_id,
        prediction_id=prediction_id,
        payload_sha256=_source_attestation_payload_sha256(payload),
    )


def _valid_source_attestation(attestation: Any) -> ReadOnlySourceAttestation | None:
    if type(attestation) is not ReadOnlySourceAttestation:
        return None
    try:
        if attestation not in _ISSUED_SOURCE_ATTESTATIONS:
            return None
    except TypeError:
        return None
    if attestation.read_only is not True:
        return None
    if (
        not _valid_text_value(attestation.source_id)
        or not _valid_text_value(attestation.source_kind)
        or not _valid_text_value(attestation.table)
    ):
        return None
    return attestation


def _valid_bound_source_attestation(
    candidates: Iterable[Any],
    *,
    table: str,
    route_id: str | None,
    payload: Mapping[str, Any] | None,
    source_id: str | None,
) -> ReadOnlySourceAttestation | None:
    if not route_id or not source_id or not isinstance(payload, Mapping):
        return None
    prediction_id = _source_attestation_prediction_id(payload)
    if not prediction_id:
        return None
    try:
        digest = _source_attestation_payload_sha256(payload)
    except (TypeError, ValueError):
        return None
    for candidate in candidates:
        valid = _valid_source_attestation(candidate)
        if valid is None:
            continue
        if (
            valid.table == table
            and valid.route_id == route_id
            and valid.source_id == source_id
            and valid.prediction_id == prediction_id
            and valid.payload_sha256 == digest
        ):
            return valid
    return None


def _attestation_summary(attestation: Any) -> dict[str, Any] | None:
    valid = _valid_source_attestation(attestation)
    if valid is None:
        return None
    return {
        "source_id": valid.source_id,
        "source_kind": valid.source_kind,
        "table": valid.table,
        "read_only": True,
    }

# Canonical team/event market taxonomy. The market family values match the
# frozen restoration scorecard so both inventories can be joined by route_id.
TEAM_EVENT_MARKETS = ("MONEYLINE", "SPREAD", "TOTAL")
TEAM_EVENT_MARKET_FAMILY = {
    "MONEYLINE": "WINNER",
    "SPREAD": "HANDICAP",
    "TOTAL": "TOTAL",
}
MARKET_ALIASES: dict[str, str] = {
    "MONEYLINE": "MONEYLINE",
    "MONEY_LINE": "MONEYLINE",
    "MONEY-LINE": "MONEYLINE",
    "ML": "MONEYLINE",
    "WINNER": "MONEYLINE",
    "OUTRIGHT_WINNER": "MONEYLINE",
    "GAME_WINNER": "MONEYLINE",
    "MATCH_WINNER": "MONEYLINE",
    "FIGHT_WINNER": "MONEYLINE",
    "SPREAD": "SPREAD",
    "HANDICAP": "SPREAD",
    "POINT_SPREAD": "SPREAD",
    "RUN_LINE": "SPREAD",
    "TOTAL": "TOTAL",
    "TOTALS": "TOTAL",
    "OVER_UNDER": "TOTAL",
    "OU": "TOTAL",
    "PLAYER_PROP": "PLAYER_PROP",
    "PLAYER_SCALAR": "PLAYER_PROP",
    "PROP": "PLAYER_PROP",
    "PROPS": "PLAYER_PROP",
    "PITCHER_PROP": "PLAYER_PROP",
    "BATTER_PROP": "PLAYER_PROP",
    "WORKLOAD_PROP": "PLAYER_PROP",
}

PROP_SURFACES = frozenset(
    {
        "PROP",
        "PLAYER_PROP",
        "PLAYER_SCALAR",
        "PITCHER_PROP",
        "BATTER_PROP",
        "WORKLOAD_PROP",
    }
)
TEAM_EVENT_SURFACES = frozenset({"TEAM_EVENT", "TEAM_EVENT_WINNER", "MARKET"})

GATE_DEFINITIONS: tuple[tuple[int, str], ...] = (
    (1, "FITTED_CANDIDATE"),
    (2, "CALIBRATION_EVIDENCE"),
    (3, "CERTIFICATION"),
    (4, "GOVERNED_PROMOTION"),
    (5, "PRODUCTION_REGISTRATION"),
    (6, "PRODUCTION_ACCEPTANCE"),
)
GATE_IDS = tuple(name for _, name in GATE_DEFINITIONS)

CERTIFIED_ROUTE = "CERTIFIED_ROUTE"
NOT_CERTIFIED = "NOT_CERTIFIED"
NO_PROP_CATEGORY_PLACEHOLDER = "__NO_CURRENT_PROP_CATEGORY_DECLARED__"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_PLACEHOLDER_VALUES = frozenset(
    {"", "NONE", "NULL", "UNKNOWN", "N/A", "NA", "TBD", "PLACEHOLDER", "MISSING"}
)
_CERTIFIED_LIFECYCLE_STATES = frozenset({"PROSPECTIVE_CERTIFIED", "CHAMPION"})
_PHASE_A_MARKERS = ("PRECALIBRATION", "PHASE_A", "PHASE A")
_PASS_CALIBRATION_STATUSES = frozenset(
    {
        "CALIBRATION_CERTIFIED_PASS",
        "FORWARD_CALIBRATION_CERTIFIED_PASS",
        "CERTIFIED_CALIBRATION_PASS",
        "CERTIFIED_PASS",
        "PASS",
    }
)
_FAIL_STATUS_TOKENS = frozenset(
    {"FAIL", "FAILED", "REJECT", "REJECTED", "INVALID", "VIOLATION", "LEAKED", "OVERLAP"}
)

_LEAKAGE_PASS_STATUSES = frozenset(
    {
        "PASS",
        "LEAKAGE_CHECK_PASS",
        "LEAKAGE_PASS",
        "PASS_LEAKAGE_FREE",
        "LEAKAGE_FREE",
        "NO_LEAKAGE",
        "CLEAN",
    }
)
_LEAKAGE_FAIL_TOKENS = ("FAIL", "VIOLATION", "DETECTED", "INVALID", "LEAK", "OVERLAP")
_CHRONOLOGY_PASS_STATUSES = frozenset(
    {
        "PASS",
        "CHRONOLOGY_CHECK_PASS",
        "CHRONOLOGY_PASS",
        "CHRONOLOGY_VALID",
        "PASS_CHRONOLOGY_VALID",
        "VALID",
        "CHRONOLOGICAL",
    }
)
_CHRONOLOGY_FAIL_TOKENS = ("FAIL", "VIOLATION", "INVALID", "OVERLAP", "LEAK", "OUT_OF_ORDER", "MISMATCH")
_REPLAY_PASS_STATUSES = frozenset(
    {
        "PASS",
        "READY",
        "REPLAY_PASS",
        "REPLAY_READY",
        "DETERMINISTIC_REPLAY_PASS",
        "DETERMINISTIC_REPLAY_READY",
        "DETERMINISTIC_REPLAY_READY_FOR_INDEPENDENT_REVIEW",
    }
)
_REPLAY_FAIL_TOKENS = ("FAIL", "INVALID", "MISMATCH", "ERROR", "BLOCKED")
_REVIEW_ALIASES = {
    "PASS": "PASS",
    "PASSED": "PASS",
    "APPROVED": "PASS",
    "HOLD": "HOLD",
    "PENDING": "HOLD",
    "REQUIRED": "HOLD",
    "REVIEW_REQUIRED": "HOLD",
    "NOT_ASSESSED": "HOLD",
    "INCOMPLETE": "HOLD",
    "FAIL": "FAIL",
    "FAILED": "FAIL",
    "REJECT": "FAIL",
    "REJECTED": "FAIL",
}
_NON_PRODUCTION_VALUES = frozenset(
    {
        "TEST",
        "TESTING",
        "LOCAL",
        "DEV",
        "DEVELOPMENT",
        "DRY_RUN",
        "DRY_RUN_ONLY",
        "DRYRUN",
        "SIMULATION",
        "SIMULATED",
        "SYNTHETIC",
        "MOCK",
        "FAKE",
        "SELF_ACCEPTANCE",
        "CI",
        "FIXTURE",
        "UNIT_TEST",
        "NON_PRODUCTION",
        "STAGING",
        "PREVIEW",
    }
)
_NON_PRODUCTION_FLAG_KEYS = (
    "synthetic",
    "is_synthetic",
    "mock",
    "is_mock",
    "fake",
    "is_fake",
    "test",
    "is_test",
    "dry_run",
    "dry_run_only",
    "simulated",
    "self_acceptance",
)
_PRODUCTION_BOOL_KEYS = (
    "production",
    "is_production",
    "real_production",
    "production_action",
    "production_receipt",
    "is_production_receipt",
    "production_verified",
    "real",
    "real_action",
)
_PRODUCTION_TEXT_KEYS = (
    "environment",
    "env",
    "receipt_source",
    "source",
    "origin",
    "mode",
    "execution_context",
    "receipt_environment",
    "evidence_source",
    "receipt_store",
    "receipt_table",
)

_NON_TERMINAL_RESULTS = frozenset(
    {
        "",
        "NONE",
        "NULL",
        "PENDING",
        "QUEUED",
        "IN_PROGRESS",
        "RUNNING",
        "NOT_TERMINAL",
        "UNKNOWN",
        "NOT_STARTED",
        "WAITING",
    }
)
_FAILED_TERMINAL_RESULTS = frozenset({"ERROR", "FAILED", "EXCEPTION", "ABORTED", "CANCELLED"})
_TERMINAL_STATUS_WRAPPER_VALUES = frozenset({"COMPLETED", "TERMINAL", "TERMINATED", "PASS", "HOLD"})
_RECOGNIZED_TERMINAL_LABELS = frozenset(
    {
        "PASS",
        "HOLD",
        "FINAL",
        "FINAL_APPROVED",
        "APPROVED",
        "SUCCESS",
        "SUCCEEDED",
        "COMPLETED",
        "MODEL_QUALIFIED_HOLD",
        "MODEL_RESEARCH_ONLY_HOLD",
        "NO_PLAY",
        "NO_LOW_PROBABILITY",
        "REJECTED",
        "REJECT_OOD",
        "PURGED",
        "SLATE_PURGE",
        "MODEL_UNAVAILABLE",
        "MODEL_SCORER_FAILED",
        "MODEL_OUTPUT_INVALID",
        "MODEL_INPUTS_INSUFFICIENT",
        "PLAYER_RULED_OUT",
        "PLAYER_AVAILABILITY_UNVERIFIED",
        "PLAYER_AVAILABILITY_RECHECK_REQUIRED",
        "RESEARCH_INTEREST",
        "SETTLED",
        "SETTLED_WON",
        "SETTLED_LOST",
        "SETTLED_PUSH",
        "SETTLED_VOID",
        "SETTLED_REJECTED_NO_EDGE",
        "WON",
        "LOST",
        "PUSH",
        "VOID",
    }
)


def _text(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text if text else None


def _upper(value: Any) -> str:
    text = _text(value)
    return text.upper() if text else ""


def _norm_token(value: Any) -> str:
    text = _upper(value)
    return "_".join(text.replace("-", " ").split())


def _bool_or_none(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    token = _norm_token(value)
    if token in {"TRUE", "YES", "PASS", "PASSED", "VERIFIED", "COMPLETE", "COMPLETED", "REGISTERED", "READY", "ACTIVE", "BOUND", "APPROVED"}:
        return True
    if token in {"FALSE", "NO", "FAIL", "FAILED", "INCOMPLETE", "MISSING", "NOT_REGISTERED", "UNREGISTERED", "UNAVAILABLE", "REQUIRED", "HOLD", "UNBOUND", "NONE", "NULL"}:
        return False
    return None


def _boolean_true(value: Any) -> bool:
    return value is True or _bool_or_none(value) is True


def _first_value(*sources: Mapping[str, Any] | None, keys: tuple[str, ...]) -> Any:
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        for key in keys:
            if key not in source:
                continue
            value = source.get(key)
            if value is None:
                continue
            if isinstance(value, str) and not value.strip():
                continue
            return value
    return None


def _first_bool(*sources: Mapping[str, Any] | None, keys: tuple[str, ...]) -> bool | None:
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        for key in keys:
            if key not in source:
                continue
            value = source.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            parsed = _bool_or_none(value)
            if parsed is not None:
                return parsed
    return None


def _as_mapping(value: Any) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _blocker_code(value: Any) -> str | None:
    text = _text(value)
    if not text:
        return None
    code = text.split(":", 1)[0].strip().upper()
    cleaned = "".join(ch if ch.isalnum() or ch in {"_", "-", "."} else "_" for ch in code)
    return cleaned[:128] or None


def _unique(values: Iterable[str]) -> list[str]:
    output: list[str] = []
    for value in values:
        text = _text(value)
        if text and text not in output:
            output.append(text)
    return output


def _normalize_sport(value: Any) -> str:
    sport = _upper(value)
    if not sport:
        return ""
    sport = normalize_team_event_sport(sport)
    sport = normalize_prop_sport(sport)
    return sport


def _normalize_market(value: Any) -> str:
    token = _norm_token(value)
    return MARKET_ALIASES.get(token, token)


def _normalize_checksum(value: Any) -> tuple[str | None, bool]:
    text = _text(value)
    if text is None:
        return None, True
    lowered = text.strip().lower()
    if lowered.startswith("sha256:"):
        lowered = lowered.split(":", 1)[1]
    return lowered, bool(_SHA256.fullmatch(lowered))


def _sample_size(value: Any) -> tuple[int | None, str]:
    """Return (parsed_n, state) with state in ok/missing/invalid."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, "missing"
    if isinstance(value, bool):
        return None, "invalid"
    if isinstance(value, int):
        return (value, "ok") if value > 0 else (None, "invalid")
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return None, "invalid"
        parsed = int(value)
        return (parsed, "ok") if parsed > 0 else (None, "invalid")
    text = str(value).strip()
    if not text.isdigit():
        return None, "invalid"
    parsed = int(text)
    return (parsed, "ok") if parsed > 0 else (None, "invalid")


def _number(value: Any) -> tuple[float | None, str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, "missing"
    if isinstance(value, bool):
        return None, "invalid"
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None, "invalid"
    if not math.isfinite(parsed):
        return None, "invalid"
    return parsed, "ok"


def _valid_text_value(value: Any) -> str | None:
    text = _text(value)
    if text is None:
        return None
    if text.upper() in _PLACEHOLDER_VALUES:
        return None
    return text


def _normalize_route_identity(
    *,
    sport: Any,
    surface: Any = None,
    market: Any = None,
    prop_category: Any = None,
) -> dict[str, Any]:
    normalized_sport = _normalize_sport(sport)
    if not normalized_sport:
        raise ValueError("certification readiness evidence requires sport")
    raw_surface = _norm_token(surface)
    raw_market = _normalize_market(market)
    raw_stat = _text(prop_category)
    if raw_surface in PROP_SURFACES or raw_market == "PLAYER_PROP":
        surface_name = "PROP"
    elif raw_surface in TEAM_EVENT_SURFACES or raw_market in TEAM_EVENT_MARKETS:
        surface_name = "TEAM_EVENT"
    elif raw_stat:
        surface_name = "PROP"
    else:
        surface_name = "TEAM_EVENT"

    if surface_name == "PROP":
        stat = normalize_prop_stat(normalized_sport, raw_stat) if raw_stat else None
        declared = bool(stat and (normalized_sport, stat) in DECLARED_PROP_LANES)
        capability = DECLARED_PROP_LANES.get((normalized_sport, stat)) if declared else None
        route_category = stat or NO_PROP_CATEGORY_PLACEHOLDER
        return {
            "sport": normalized_sport,
            "surface": "PROP",
            "market": "PLAYER_PROP",
            "market_family": "PLAYER_PROP",
            "prop_category": stat,
            "declared_route": declared,
            "declared_lane_status": capability.lane_status if capability else None,
            "declared_controlling_specialist": (
                capability.controlling_specialist if capability else None
            ),
            "route_id": f"PLAYER_PROP:{normalized_sport}:{route_category}",
        }

    canonical_market = raw_market if raw_market in TEAM_EVENT_MARKETS else None
    market_token = canonical_market or raw_market or "UNKNOWN"
    family = TEAM_EVENT_MARKET_FAMILY.get(canonical_market or "", market_token)
    declared = bool(
        normalized_sport in EXPECTED_TEAM_EVENT_SPORTS
        and canonical_market is not None
    )
    if normalized_sport in EXPECTED_TEAM_EVENT_SPORTS and canonical_market == "MONEYLINE":
        declared_specialist = (
            CERTIFIED_TEAM_EVENT_SPORTS.get(normalized_sport)
            or DECLARED_TEAM_EVENT_SPECIALIST_IDENTITIES.get(normalized_sport)
        )
    else:
        declared_specialist = None
    return {
        "sport": normalized_sport,
        "surface": "TEAM_EVENT",
        "market": market_token,
        "market_family": family,
        "prop_category": None,
        "declared_route": declared,
        "declared_lane_status": "DECLARED_TEAM_EVENT_MARKET" if declared else None,
        "declared_controlling_specialist": declared_specialist,
        "route_id": f"TEAM_EVENT:{normalized_sport}:{family}",
    }


@dataclass(frozen=True)
class CertificationRouteEvidence:
    """Caller-supplied evidence for one exact route.

    Missing fields stay missing. Nothing in this object grants execution,
    approval, promotion, or publication authority.
    """

    sport: str
    surface: str | None = None
    market: str | None = None
    prop_category: str | None = None
    stat_type: str | None = None
    feature_schema_version: str | None = None
    controlling_specialist: str | None = None
    declared_route: bool | None = None

    model_family: str | None = None
    model_version: str | None = None
    model_artifact_version: str | None = None
    artifact_checksum: str | None = None
    calibrator_version: str | None = None
    training_dataset_hash: str | None = None
    training_code_sha: str | None = None
    training_provenance: Any = None
    training_provenance_complete: bool | None = None
    training_sample_n: Any = None
    fitted_model_present: bool | None = None

    forward_validation_sample_n: Any = None
    forward_settled_n: Any = None
    calibration_status: str | None = None
    calibration_certified_pass: bool | None = None
    calibration_metrics: Mapping[str, Any] | None = None
    brier_score: Any = None
    log_loss: Any = None
    expected_calibration_error: Any = None
    calibration_bias: Any = None
    lower_bound_reliability_margin: Any = None
    lower_bound_reliability: Any = None
    calibrated_lower_bound: Any = None
    calibration_policy: Mapping[str, Any] | None = None
    calibration_cohort: str | None = None
    calibration_method: str | None = None
    calibration_policy_attestation: ReviewedCalibrationPolicyAttestation | None = None

    deterministic_replay_ready: bool | None = None
    replay_status: str | None = None
    leakage_free: bool | None = None
    leakage_status: str | None = None
    leakage_result: Mapping[str, Any] | None = None
    chronology_valid: bool | None = None
    chronology_status: str | None = None
    chronology_result: Mapping[str, Any] | None = None
    independent_review_status: str | None = None
    independent_reviewer: str | None = None
    certification_id: str | None = None
    certification_evidence_hash: str | None = None

    promoted: bool | None = None
    active: bool | None = None
    lifecycle_state: str | None = None
    promotion_certification_id: str | None = None
    promotion_model_version: str | None = None
    promotion_artifact_checksum: str | None = None
    promotion_blockers: tuple[str, ...] = ()

    model_adapter_registered: bool | None = None
    calibrator_adapter_registered: bool | None = None
    hydration_registered: bool | None = None
    production_adapter: Mapping[str, Any] | None = None
    hydration: Mapping[str, Any] | None = None
    runtime_model_version: str | None = None
    runtime_artifact_checksum: str | None = None
    runtime_calibrator_version: str | None = None

    canonical_action_receipt: Mapping[str, Any] | None = None
    action_receipt: Mapping[str, Any] | None = None
    action_receipts: tuple[Mapping[str, Any], ...] = ()
    terminal_result: Mapping[str, Any] | None = None

    terminal_results: tuple[Mapping[str, Any], ...] = ()

    notes: tuple[str, ...] = ()
    evidence_source: str | None = None
    registry_source_attestation: ReadOnlySourceAttestation | None = None
    action_receipt_source_attestations: tuple[ReadOnlySourceAttestation, ...] = ()
    terminal_result_source_attestations: tuple[ReadOnlySourceAttestation, ...] = ()
    can_execute: bool = CAN_EXECUTE

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> "CertificationRouteEvidence":
        if not isinstance(payload, Mapping):
            raise ValueError("certification readiness evidence must be a mapping")
        artifact = _as_mapping(payload.get("artifact")) or _as_mapping(payload.get("model")) or {}
        calibration = (
            _as_mapping(payload.get("calibration"))
            or _as_mapping(payload.get("calibration_evidence"))
            or {}
        )
        certification = (
            _as_mapping(payload.get("certification"))
            or _as_mapping(payload.get("certification_review"))
            or {}
        )
        review = (
            _as_mapping(payload.get("independent_review"))
            or _as_mapping(payload.get("review"))
            or _as_mapping(certification.get("independent_review"))
            or _as_mapping(certification.get("review"))
            or {}
        )
        promotion = (
            _as_mapping(payload.get("promotion"))
            or _as_mapping(payload.get("governed_promotion"))
            or {}
        )
        runtime = (
            _as_mapping(payload.get("production_registration"))
            or _as_mapping(payload.get("runtime"))
            or _as_mapping(payload.get("production_adapter"))
            or {}
        )
        adapter = _as_mapping(payload.get("production_adapter")) or runtime
        hydration = (
            _as_mapping(payload.get("hydration"))
            or _as_mapping(runtime.get("hydration"))
            or {}
        )
        metrics = (
            _as_mapping(payload.get("calibration_metrics"))
            or _as_mapping(payload.get("metrics"))
            or _as_mapping(calibration.get("metrics"))
            or {}
        )
        leakage_chronology = _as_mapping(payload.get("leakage_chronology")) or {}
        leakage = (
            _as_mapping(payload.get("leakage_result"))
            or _as_mapping(payload.get("leakage"))
            or _as_mapping(leakage_chronology.get("leakage"))
            or _as_mapping(certification.get("leakage_result"))
            or _as_mapping(certification.get("leakage"))
            or {}
        )
        chronology = (
            _as_mapping(payload.get("chronology_result"))
            or _as_mapping(payload.get("chronology"))
            or _as_mapping(leakage_chronology.get("chronology"))
            or _as_mapping(certification.get("chronology_result"))
            or _as_mapping(certification.get("chronology"))
            or {}
        )
        terminal = (
            _as_mapping(payload.get("terminal_result"))
            or _as_mapping(payload.get("terminal"))
            or {}
        )
        if not terminal:
            flat_terminal = {
                key: payload.get(key)
                for key in (
                    "terminal_authority",
                    "global_terminal_reducer",
                    "terminal_status",
                    "terminal_label",
                    "terminal_disposition",
                    "terminal_receipt_id",
                    "terminal_result_id",
                )
                if payload.get(key) not in (None, "")
            }
            if flat_terminal:
                terminal = flat_terminal

        model_version = _text(
            _first_value(payload, artifact, keys=("model_version", "model_artifact_version"))
        )
        route_key_raw = _text(payload.get("route_key"))
        route_key_fields = _parse_observation_key(route_key_raw) if route_key_raw else {}
        if route_key_fields:
            _validate_route_key_against_payload(route_key_fields, payload)
        prop_category = _text(
            _first_value(payload, keys=("prop_category", "stat_type", "stat"))
        ) or _text(route_key_fields.get("prop_category"))
        market = _text(
            _first_value(payload, keys=("market", "market_family", "lane_name"))
        ) or _text(route_key_fields.get("market"))
        surface = _text(_first_value(payload, keys=("surface", "lane")))
        sport = _text(_first_value(payload, keys=("sport",))) or _text(
            route_key_fields.get("sport")
        )

        calibration_status = _text(
            _first_value(
                payload,
                keys=("calibration_status", "calibration_evidence_status"),
            )
        ) or _text(_first_value(calibration, keys=("status", "calibration_status")))

        calibration_certified_pass = _bool_or_none(
            _first_value(payload, calibration, keys=("calibration_certified_pass", "certified_pass"))
        )
        forward_n = _first_value(
            payload,
            calibration,
            keys=(
                "forward_validation_sample_n",
                "forward_validation_n",
                "forward_n",
                "holdout_n",
                "forward_eligible_n",
            ),
        )
        forward_settled = _first_value(
            payload,
            calibration,
            keys=("forward_settled_n", "forward_settled_rows_n", "independent_settled_thesis_n"),
        )

        def metric(keys: tuple[str, ...]) -> Any:
            return _first_value(payload, metrics, calibration, keys=keys)

        review_status = _first_value(
            payload,
            review,
            keys=(
                "independent_review_status",
                "review_status",
                "review_verdict",
                "verdict",
                "status",
            ),
        )
        reviewer = _first_value(
            payload,
            review,
            keys=("independent_reviewer", "reviewer", "reviewer_id", "reviewed_by", "reviewer_identity"),
        )

        raw_receipts = payload.get("action_receipts")
        receipt_list: list[Mapping[str, Any]] = []
        if isinstance(raw_receipts, (list, tuple)):
            receipt_list = [dict(item) for item in raw_receipts if isinstance(item, Mapping)]
        raw_terminals = payload.get("terminal_results")
        terminal_list: list[Mapping[str, Any]] = []
        if isinstance(raw_terminals, (list, tuple)):
            terminal_list = [dict(item) for item in raw_terminals if isinstance(item, Mapping)]
        canonical_receipt = _as_mapping(payload.get("canonical_action_receipt")) or _as_mapping(
            payload.get("canonical_receipt")
        )
        action_receipt = _as_mapping(payload.get("action_receipt"))
        if (
            canonical_receipt is None
            and action_receipt is None
            and not receipt_list
            and any(
                payload.get(key) not in (None, "")
                for key in ("action_operation_id", "immutable_receipt_hash", "reconciliation_status")
            )
        ):
            action_receipt = dict(payload)

        promo_blocks_raw = _first_value(
            payload, promotion, keys=("promotion_blockers", "blockers", "unresolved_blockers")
        )
        if isinstance(promo_blocks_raw, str):
            promo_blocks = (promo_blocks_raw,)
        elif isinstance(promo_blocks_raw, (list, tuple)):
            promo_blocks = tuple(str(item) for item in promo_blocks_raw if str(item or "").strip())
        else:
            promo_blocks = ()

        notes_raw = payload.get("notes")
        if isinstance(notes_raw, str):
            notes = (notes_raw,)
        elif isinstance(notes_raw, (list, tuple)):
            notes = tuple(str(item) for item in notes_raw if str(item or "").strip())
        else:
            notes = ()

        can_execute_raw = payload.get("can_execute", False)
        can_execute_value = _bool_or_none(can_execute_raw)
        can_execute = bool(can_execute_value) if can_execute_value is not None else bool(can_execute_raw)
        policy_attestation_raw = (
            payload.get("calibration_policy_attestation")
            or calibration.get("calibration_policy_attestation")
        )
        calibration_policy_attestation = (
            policy_attestation_raw
            if type(policy_attestation_raw) is ReviewedCalibrationPolicyAttestation
            else None
        )

        leakage_free = _first_bool(
            payload, keys=("leakage_free", "leakage_ok", "leakage_passed")
        )
        if leakage_free is None:
            leakage_free = _first_bool(certification, keys=("leakage_free", "leakage_ok"))
        if leakage_free is None:
            leakage_free = _first_bool(leakage, keys=("leakage_free", "passed", "pass"))
        chronology_valid = _first_bool(
            payload, keys=("chronology_valid", "chronology_free", "chronology_ok")
        )
        if chronology_valid is None:
            chronology_valid = _first_bool(
                certification, keys=("chronology_valid", "chronology_free")
            )
        if chronology_valid is None:
            chronology_valid = _first_bool(
                chronology, keys=("chronology_valid", "chronology_free", "valid", "passed", "pass")
            )

        return cls(
            sport=sport or "",
            surface=surface,
            market=market,
            prop_category=prop_category,
            stat_type=prop_category,
            feature_schema_version=_text(
                _first_value(
                    payload,
                    artifact,
                    calibration,
                    certification,
                    keys=("feature_schema_version", "feature_schema", "schema_version"),
                )
            ),
            controlling_specialist=_text(
                _first_value(
                    payload,
                    artifact,
                    certification,
                    keys=("controlling_specialist", "specialist", "specialist_version", "route_owner"),
                )
            ),
            declared_route=_bool_or_none(_first_value(payload, keys=("declared_route",))),
            model_family=_text(_first_value(payload, artifact, keys=("model_family",))),
            model_version=model_version,
            model_artifact_version=_text(
                _first_value(payload, artifact, keys=("model_artifact_version", "model_version"))
            )
            or model_version,
            artifact_checksum=_text(
                _first_value(
                    payload,
                    artifact,
                    keys=("artifact_checksum", "model_artifact_checksum", "checksum"),
                )
            ),
            calibrator_version=_text(
                _first_value(
                    payload,
                    artifact,
                    calibration,
                    keys=("calibrator_version", "calibration_version", "calibrator_id"),
                )
            ),
            training_dataset_hash=_text(
                _first_value(
                    payload,
                    artifact,
                    keys=("training_dataset_hash", "training_data_hash", "dataset_hash", "dataset_version", "training_dataset_version"),
                )
            ),
            training_code_sha=_text(
                _first_value(
                    payload,
                    artifact,
                    keys=("training_code_sha", "training_commit_sha", "code_sha", "git_commit_sha", "git_sha", "training_commit"),
                )
            ),
            training_provenance=_first_value(
                payload, artifact, keys=("training_provenance", "provenance")
            ),
            training_provenance_complete=_bool_or_none(
                _first_value(
                    payload,
                    artifact,
                    keys=("training_provenance_complete", "provenance_complete"),
                )
            ),
            training_sample_n=_first_value(
                payload,
                artifact,
                calibration,
                keys=("training_sample_n", "training_n", "train_n", "training_rows_n"),
            ),
            fitted_model_present=_bool_or_none(
                _first_value(
                    payload,
                    artifact,
                    keys=("fitted_model_present", "model_artifact_present"),
                )
            ),
            forward_validation_sample_n=forward_n,
            forward_settled_n=forward_settled,
            calibration_status=calibration_status,
            calibration_certified_pass=calibration_certified_pass,
            calibration_metrics=metrics or None,
            brier_score=metric(("brier_score", "brier", "calibrated_brier_score", "calibrated_brier")),
            log_loss=metric(("log_loss", "calibrated_log_loss")),
            expected_calibration_error=metric(("expected_calibration_error", "ece", "calibrated_ece")),
            calibration_bias=metric(("calibration_bias", "bias")),
            lower_bound_reliability_margin=metric(
                ("lower_bound_reliability_margin", "lower_bound_reliability", "lower_bound_gap")
            ),
            lower_bound_reliability=metric(
                ("lower_bound_reliability", "lower_bound_reliability_margin", "lower_bound_gap")
            ),
            calibrated_lower_bound=metric(
                ("calibrated_lower_bound", "mean_calibrated_lower_bound", "mean_lb")
            ),
            calibration_policy=_as_mapping(payload.get("calibration_policy"))
            or _as_mapping(calibration.get("policy")),
            calibration_cohort=_text(
                _first_value(
                    payload,
                    artifact,
                    calibration,
                    keys=("calibration_cohort", "calibration_cohort_id", "cohort_id"),
                )
            ),
            calibration_method=_text(
                _first_value(
                    payload,
                    artifact,
                    calibration,
                    keys=("calibration_method",),
                )
            ),
            calibration_policy_attestation=calibration_policy_attestation,
            deterministic_replay_ready=_bool_or_none(
                _first_value(
                    payload,
                    certification,
                    keys=("deterministic_replay_ready", "replay_ready"),
                )
            ),
            replay_status=_text(
                _first_value(
                    payload,
                    certification,
                    keys=("replay_status", "deterministic_replay_status", "replay_result"),
                )
            ),
            leakage_free=leakage_free,
            leakage_status=_text(
                _first_value(payload, keys=("leakage_status",))
                or _first_value(leakage, keys=("leakage_status", "status", "result", "verdict"))
                or _first_value(certification, keys=("leakage_status",))
            ),
            leakage_result=leakage or None,
            chronology_valid=chronology_valid,
            chronology_status=_text(
                _first_value(payload, keys=("chronology_status",))
                or _first_value(chronology, keys=("chronology_status", "status", "result", "verdict"))
                or _first_value(certification, keys=("chronology_status",))
            ),
            chronology_result=chronology or None,
            independent_review_status=_text(review_status),
            independent_reviewer=_text(reviewer),
            certification_id=_text(
                _first_value(payload, certification, keys=("certification_id", "cert_id"))
            ),
            certification_evidence_hash=_text(
                _first_value(
                    payload,
                    certification,
                    calibration,
                    keys=(
                        "certification_evidence_hash",
                        "calibration_evidence_hash",
                        "evidence_hash",
                    ),
                )
            ),
            promoted=_bool_or_none(_first_value(payload, promotion, keys=("promoted",))),
            active=_bool_or_none(_first_value(payload, promotion, keys=("active",))),
            lifecycle_state=_text(
                _first_value(payload, promotion, keys=("lifecycle_state", "lifecycle", "state"))
            ),
            promotion_certification_id=_text(
                _first_value(payload, keys=("promotion_certification_id",))
                or _first_value(promotion, keys=("certification_id", "cert_id"))
            ),
            promotion_model_version=_text(
                _first_value(payload, keys=("promotion_model_version",))
                or _first_value(
                    promotion,
                    keys=("model_artifact_version", "model_version"),
                )
            ),
            promotion_artifact_checksum=_text(
                _first_value(payload, keys=("promotion_artifact_checksum",))
                or _first_value(promotion, keys=("artifact_checksum", "checksum"))
            ),
            promotion_blockers=promo_blocks,
            model_adapter_registered=_bool_or_none(
                _first_value(payload, adapter, keys=("model_adapter_registered", "model_adapter_ready"))
            ),
            calibrator_adapter_registered=_bool_or_none(
                _first_value(
                    payload,
                    adapter,
                    keys=("calibrator_adapter_registered", "calibrator_adapter_ready"),
                )
            ),
            hydration_registered=_bool_or_none(
                _first_value(
                    payload,
                    hydration,
                    adapter,
                    keys=("hydration_registered", "hydration_route_registered", "registered"),
                )
            ),
            production_adapter=adapter or None,
            hydration=hydration or None,
            runtime_model_version=_text(
                _first_value(
                    runtime,
                    adapter,
                    payload,
                    keys=("runtime_model_version", "active_model_artifact_version"),
                )
            ),
            runtime_artifact_checksum=_text(
                _first_value(
                    runtime,
                    adapter,
                    payload,
                    keys=("runtime_artifact_checksum", "active_artifact_checksum"),
                )
            ),
            runtime_calibrator_version=_text(
                _first_value(
                    runtime,
                    adapter,
                    payload,
                    keys=("runtime_calibrator_version", "active_calibrator_version"),
                )
            ),
            canonical_action_receipt=canonical_receipt or None,
            action_receipt=action_receipt or None,
            action_receipts=tuple(receipt_list),
            terminal_result=terminal or None,
            terminal_results=tuple(terminal_list),
            notes=notes,
            evidence_source=_text(
                _first_value(
                    payload,
                    adapter,
                    keys=("evidence_source", "source_environment", "receipt_store", "receipt_table"),
                )
            ),
            can_execute=can_execute,
        )


def _inventory_descriptors() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for sport in EXPECTED_TEAM_EVENT_SPORTS:
        for market in TEAM_EVENT_MARKETS:
            family = TEAM_EVENT_MARKET_FAMILY[market]
            declared_specialist = None
            if market == "MONEYLINE":
                declared_specialist = (
                    CERTIFIED_TEAM_EVENT_SPORTS.get(sport)
                    or DECLARED_TEAM_EVENT_SPECIALIST_IDENTITIES.get(sport)
                )
            rows.append(
                {
                    "sport": sport,
                    "surface": "TEAM_EVENT",
                    "market": market,
                    "market_family": family,
                    "prop_category": None,
                    "declared_route": True,
                    "declared_lane_status": "DECLARED_TEAM_EVENT_MARKET",
                    "declared_controlling_specialist": declared_specialist,
                    "route_id": f"TEAM_EVENT:{sport}:{family}",
                }
            )
        prop_stats = sorted(
            stat for (lane_sport, stat) in DECLARED_PROP_LANES if lane_sport == sport
        )
        if prop_stats:
            for stat in prop_stats:
                capability = DECLARED_PROP_LANES[(sport, stat)]
                rows.append(
                    {
                        "sport": sport,
                        "surface": "PROP",
                        "market": "PLAYER_PROP",
                        "market_family": "PLAYER_PROP",
                        "prop_category": stat,
                        "declared_route": True,
                        "declared_lane_status": capability.lane_status,
                        "declared_controlling_specialist": capability.controlling_specialist,
                        "route_id": f"PLAYER_PROP:{sport}:{stat}",
                    }
                )
        else:
            rows.append(
                {
                    "sport": sport,
                    "surface": "PROP",
                    "market": "PLAYER_PROP",
                    "market_family": "PLAYER_PROP",
                    "prop_category": None,
                    "declared_route": False,
                    "declared_lane_status": "NO_CURRENT_PROP_CATEGORY_DECLARED",
                    "declared_controlling_specialist": None,
                    "route_id": f"PLAYER_PROP:{sport}:{NO_PROP_CATEGORY_PLACEHOLDER}",
                }
            )
    return rows


def build_route_inventory() -> list[dict[str, Any]]:
    """Return the complete declared sport x market x prop-category inventory."""
    rows: list[dict[str, Any]] = []
    for descriptor in _inventory_descriptors():
        row = dict(descriptor)
        row["can_execute"] = False
        rows.append(row)
    return rows


def _route_key(descriptor: Mapping[str, Any]) -> tuple[str, str, str, str | None]:
    return (
        str(descriptor.get("sport") or ""),
        str(descriptor.get("surface") or ""),
        str(descriptor.get("market") or ""),
        descriptor.get("prop_category"),
    )


def _parse_observation_key(key: Any) -> dict[str, Any]:
    if isinstance(key, tuple):
        if len(key) == 3:
            return {
                "sport": key[0],
                "market": key[1],
                "prop_category": key[2],
            }
        if len(key) == 2:
            second = str(key[1] or "").strip().upper()
            if _normalize_market(second) in TEAM_EVENT_MARKETS:
                return {"sport": key[0], "market": key[1], "prop_category": None}
            return {"sport": key[0], "prop_category": key[1]}
        raise ValueError(f"unsupported route observation key: {key!r}")
    if isinstance(key, str):
        token = key.strip()
        parts = token.split(":")
        if len(parts) == 3:
            first, second, third = parts
            first_token = _norm_token(first)
            if first_token in {"PLAYER_PROP", "PROP"}:
                return {"sport": second, "prop_category": third}
            if first_token in {"TEAM_EVENT", "MARKET"}:
                return {"sport": second, "market": third}
            return {"sport": first, "market": second, "prop_category": third}
        if len(parts) == 2:
            first, second = parts
            second_token = _norm_token(second)
            if second_token in PROP_SURFACES or second_token in TEAM_EVENT_SURFACES:
                raise ValueError(f"route observation key lacks exact route: {key!r}")
            return {"sport": first, "market": second}
        raise ValueError(f"unsupported route observation key: {key!r}")
    raise ValueError(f"unsupported route observation key: {key!r}")


def _validate_route_key_against_payload(
    parsed_key: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> None:
    key_sport = parsed_key.get("sport")
    if not key_sport:
        return
    key_route = _normalize_route_identity(
        sport=key_sport,
        surface=parsed_key.get("surface"),
        market=parsed_key.get("market"),
        prop_category=parsed_key.get("prop_category"),
    )
    raw_sport = _first_value(payload, keys=("sport",))
    if raw_sport not in (None, "") and _normalize_sport(raw_sport) != key_route["sport"]:
        raise ValueError("observation identity conflicts with route key")
    raw_surface = _first_value(payload, keys=("surface", "lane"))
    if raw_surface not in (None, ""):
        surface_token = _norm_token(raw_surface)
        if surface_token in PROP_SURFACES and key_route["surface"] != "PROP":
            raise ValueError("observation identity conflicts with route key")
        if surface_token in TEAM_EVENT_SURFACES and key_route["surface"] != "TEAM_EVENT":
            raise ValueError("observation identity conflicts with route key")
    raw_market = _first_value(payload, keys=("market", "market_family", "lane_name"))
    if raw_market not in (None, ""):
        market_norm = _normalize_market(raw_market)
        if key_route["surface"] == "PROP":
            if market_norm != "PLAYER_PROP":
                raise ValueError("observation identity conflicts with route key")
        elif market_norm not in {key_route["market"], key_route["market_family"]}:
            raise ValueError("observation identity conflicts with route key")
    raw_prop = _first_value(payload, keys=("prop_category", "stat_type", "stat"))
    if raw_prop not in (None, ""):
        if key_route["surface"] != "PROP":
            raise ValueError("observation identity conflicts with route key")
        if normalize_prop_stat(key_route["sport"], raw_prop) != key_route["prop_category"]:
            raise ValueError("observation identity conflicts with route key")


def _normalize_observation(item: Any, *, key: Any = None) -> tuple[dict[str, Any], CertificationRouteEvidence]:
    if isinstance(item, CertificationRouteEvidence):
        if key is not None:
            parsed = _parse_observation_key(key)
            _validate_route_key_against_payload(
                parsed,
                {
                    "sport": item.sport,
                    "surface": item.surface,
                    "market": item.market,
                    "prop_category": item.prop_category or item.stat_type,
                },
            )
        evidence = item
    elif isinstance(item, Mapping):
        payload = dict(item)
        if key is not None:
            parsed = _parse_observation_key(key)
            _validate_route_key_against_payload(parsed, payload)
            for field, value in parsed.items():
                payload.setdefault(field, value)
        evidence = CertificationRouteEvidence.from_mapping(payload)
    else:
        raise ValueError("unsupported certification readiness observation shape")
    if evidence.can_execute is not False:
        raise ValueError("execution authority forbidden in certification readiness evidence")
    route = _normalize_route_identity(
        sport=evidence.sport,
        surface=evidence.surface,
        market=evidence.market,
        prop_category=evidence.prop_category or evidence.stat_type,
    )
    return route, evidence


def _training_provenance_summary(
    evidence: CertificationRouteEvidence,
    *,
    dataset_hash: str | None,
    code_sha: str | None,
) -> tuple[dict[str, Any], bool, bool]:
    """Return (summary, complete, explicitly_incomplete)."""
    raw = evidence.training_provenance
    summary: dict[str, Any] = {
        "training_dataset_hash": dataset_hash,
        "training_code_sha": code_sha,
        "reference": None,
        "details": None,
        "complete": False,
    }
    explicit_incomplete = evidence.training_provenance_complete is False
    if isinstance(raw, Mapping):
        summary["details"] = dict(raw)
        if raw.get("complete") is False:
            explicit_incomplete = True
        raw_status = _upper(raw.get("status") or raw.get("result") or raw.get("verdict"))
        if raw_status and raw_status not in {"PASS", "COMPLETE", "COMPLETED", "VERIFIED", "READY"}:
            if any(token in raw_status for token in ("FAIL", "INCOMPLETE", "MISSING", "INVALID", "HOLD")):
                explicit_incomplete = True
        for key in (
            "dataset_hash",
            "training_dataset_hash",
            "data_hash",
            "dataset_id",
            "dataset_version",
            "training_dataset_version",
        ):
            candidate = _valid_text_value(raw.get(key))
            if candidate and not summary["training_dataset_hash"]:
                summary["training_dataset_hash"] = candidate
        for key in (
            "code_sha",
            "training_code_sha",
            "commit_sha",
            "git_commit_sha",
            "git_sha",
            "training_commit",
        ):
            candidate = _valid_text_value(raw.get(key))
            if candidate and not summary["training_code_sha"]:
                summary["training_code_sha"] = candidate
    elif isinstance(raw, str):
        reference = _valid_text_value(raw)
        summary["reference"] = reference
    if evidence.training_provenance_complete is True and isinstance(raw, Mapping):
        raw_complete = raw.get("complete")
        if raw_complete is False:
            explicit_incomplete = True
    complete = bool(
        summary["training_dataset_hash"]
        and summary["training_code_sha"]
        and not explicit_incomplete
    )
    summary["complete"] = complete
    return summary, complete, explicit_incomplete


def _status_has_fail_token(status_token: str, fail_tokens: tuple[str, ...]) -> bool:
    upper = status_token.upper()
    parts = set(upper.replace("-", "_").split("_"))
    for token in fail_tokens:
        upper_token = token.upper()
        if upper_token == "LEAK":
            if "LEAK" in parts or "LEAKED" in parts:
                return True
            continue
        if upper_token in upper:
            return True
    return False


def _condition_status(
    *,
    flag: bool | None,
    status: str | None,
    nested: Mapping[str, Any] | None,
    pass_statuses: frozenset[str],
    fail_tokens: tuple[str, ...],
    nested_flag_keys: tuple[str, ...] = ("passed", "pass"),
    nested_status_keys: tuple[str, ...] = ("status", "result", "verdict"),
) -> tuple[str, list[str]]:
    """Return PASS/HOLD/FAIL for a boolean + status evidence condition."""
    signals_pass = False
    signals_hold = False
    signals_fail = False
    blockers: list[str] = []

    if flag is True:
        signals_pass = True
    elif flag is False:
        signals_fail = True

    status_token = _upper(status)
    if status_token:
        if status_token in pass_statuses:
            signals_pass = True
        elif _status_has_fail_token(status_token, fail_tokens):
            signals_fail = True
        else:
            signals_hold = True

    if isinstance(nested, Mapping):
        nested_flag = None
        for key in nested_flag_keys:
            if key in nested:
                candidate = _bool_or_none(nested.get(key))
                if candidate is not None:
                    nested_flag = candidate
                    break
        if nested_flag is True:
            signals_pass = True
        elif nested_flag is False:
            signals_fail = True
        nested_status = _upper(_first_value(nested, keys=nested_status_keys))
        if nested_status:
            if nested_status in pass_statuses:
                signals_pass = True
            elif _status_has_fail_token(nested_status, fail_tokens):
                signals_fail = True
            else:
                signals_hold = True
        for key in ("violations", "blockers"):
            raw = nested.get(key)
            if isinstance(raw, (list, tuple, set)) and len(raw) > 0:
                signals_fail = True
                for item in raw:
                    code = _blocker_code(item)
                    if code:
                        blockers.append(code)
        code = _blocker_code(nested.get("code"))
        if code and (signals_fail or signals_hold):
            blockers.append(code)
        if nested.get("complete") is False or nested.get("passed") is False:
            signals_fail = True
        if nested.get("hold") is True or nested.get("requires_evidence") is True:
            signals_hold = True

    if signals_fail:
        return "FAIL", _unique(blockers)
    if signals_hold:
        return "HOLD", _unique(blockers)
    if signals_pass:
        return "PASS", []
    return "HOLD", _unique(blockers)


def _cancel_boolean_conditions(
    *,
    flag: bool | None,
    status: str | None,
    nested: Mapping[str, Any] | None,
    pass_statuses: frozenset[str],
    fail_tokens: tuple[str, ...],
    kind: str,
) -> tuple[str, list[str]]:
    if kind == "LEAKAGE":
        nested_flag_keys = ("leakage_free", "passed", "pass")
        nested_status_keys = ("leakage_status", "status", "result", "verdict")
    elif kind == "CHRONOLOGY":
        nested_flag_keys = ("chronology_valid", "chronology_free", "valid", "passed", "pass")
        nested_status_keys = ("chronology_status", "status", "result", "verdict")
    else:
        nested_flag_keys = ("deterministic_replay_ready", "replay_ready", "passed", "pass")
        nested_status_keys = ("replay_status", "status", "result", "verdict")
    return _condition_status(
        flag=flag,
        status=status,
        nested=nested,
        pass_statuses=pass_statuses,
        fail_tokens=fail_tokens,
        nested_flag_keys=nested_flag_keys,
        nested_status_keys=nested_status_keys,
    )


def _canonical_metrics(
    evidence: CertificationRouteEvidence,
) -> tuple[dict[str, Any], list[str], list[str]]:
    metrics = evidence.calibration_metrics if isinstance(evidence.calibration_metrics, Mapping) else {}
    holds: list[str] = []
    fails: list[str] = []

    def pick(*values: Any) -> Any:
        for value in values:
            if value is not None and not (isinstance(value, str) and not value.strip()):
                return value
        return None

    raw_values = {
        "brier_score": pick(evidence.brier_score, metrics.get("brier_score"), metrics.get("brier")),
        "log_loss": pick(evidence.log_loss, metrics.get("log_loss")),
        "expected_calibration_error": pick(
            evidence.expected_calibration_error,
            metrics.get("expected_calibration_error"),
            metrics.get("ece"),
        ),
        "calibration_bias": pick(
            evidence.calibration_bias,
            metrics.get("calibration_bias"),
            metrics.get("bias"),
        ),
        "lower_bound_reliability_margin": pick(
            evidence.lower_bound_reliability_margin,
            evidence.lower_bound_reliability,
            metrics.get("lower_bound_reliability_margin"),
            metrics.get("lower_bound_reliability"),
            metrics.get("lower_bound_gap"),
        ),
    }
    optional_raw = {
        "calibrated_lower_bound": pick(
            evidence.calibrated_lower_bound,
            metrics.get("calibrated_lower_bound"),
            metrics.get("mean_calibrated_lower_bound"),
            metrics.get("mean_lb"),
        ),
        "mean_calibrated_probability": pick(
            metrics.get("mean_calibrated_probability"),
            metrics.get("mean_p"),
        ),
        "observed_hit_rate": pick(metrics.get("observed_hit_rate"), metrics.get("observed")),
    }
    output: dict[str, Any] = {}
    for name, raw in raw_values.items():
        parsed, state = _number(raw)
        if state == "missing":
            holds.append(f"CALIBRATION_METRIC_REQUIRED:{name.upper()}")
            output[name] = None
            continue
        if state == "invalid":
            fails.append(f"CALIBRATION_METRIC_INVALID:{name.upper()}")
            output[name] = None
            continue
        assert parsed is not None
        if name in {"brier_score", "expected_calibration_error"} and not (0.0 <= parsed <= 1.0):
            fails.append(f"CALIBRATION_METRIC_INVALID:{name.upper()}")
            output[name] = None
            continue
        if name == "log_loss" and parsed < 0.0:
            fails.append(f"CALIBRATION_METRIC_INVALID:{name.upper()}")
            output[name] = None
            continue
        if name == "calibration_bias" and not (-1.0 <= parsed <= 1.0):
            fails.append(f"CALIBRATION_METRIC_INVALID:{name.upper()}")
            output[name] = None
            continue
        if name == "lower_bound_reliability_margin" and not (-1.0 <= parsed <= 1.0):
            fails.append(f"CALIBRATION_METRIC_INVALID:{name.upper()}")
            output[name] = None
            continue
        output[name] = parsed
    output["lower_bound_reliability"] = output["lower_bound_reliability_margin"]
    for name, raw in optional_raw.items():
        parsed, state = _number(raw)
        if state == "missing":
            output[name] = None
        elif state == "invalid":
            fails.append(f"CALIBRATION_METRIC_INVALID:{name.upper()}")
            output[name] = None
        else:
            if name == "calibrated_lower_bound" and parsed is not None and not (0.0 <= parsed <= 1.0):
                fails.append(f"CALIBRATION_METRIC_INVALID:{name.upper()}")
                output[name] = None
            elif parsed is not None and not (0.0 <= parsed <= 1.0):
                fails.append(f"CALIBRATION_METRIC_INVALID:{name.upper()}")
                output[name] = None
            else:
                output[name] = parsed
    return output, holds, fails


def _normalize_reviewed_calibration_policy(
    policy: Any,
) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(policy, Mapping) or not policy:
        return None, "CALIBRATION_POLICY_REQUIRED"
    if any(key not in _REVIEWED_POLICY_FIELDS for key in policy):
        return None, "CALIBRATION_POLICY_UNRECOGNIZED_FIELD"
    normalized: dict[str, Any] = {}
    text_fields = (
        ("policy_id", "CALIBRATION_POLICY_ID_REQUIRED"),
        ("reviewed_by", "CALIBRATION_POLICY_REVIEWER_REQUIRED"),
        ("route_id", "CALIBRATION_POLICY_LANE_REQUIRED"),
        ("model_artifact_version", "CALIBRATION_POLICY_ARTIFACT_VERSION_REQUIRED"),
        ("artifact_checksum", "CALIBRATION_POLICY_ARTIFACT_CHECKSUM_REQUIRED"),
        ("calibrator_version", "CALIBRATION_POLICY_CALIBRATOR_REQUIRED"),
        ("feature_schema_version", "CALIBRATION_POLICY_FEATURE_SCHEMA_REQUIRED"),
        ("calibration_cohort", "CALIBRATION_POLICY_COHORT_REQUIRED"),
        ("calibration_method", "CALIBRATION_POLICY_METHOD_REQUIRED"),
    )
    for key, error_code in text_fields:
        value = _valid_text_value(policy.get(key))
        if value is None:
            return None, error_code
        normalized[key] = value
    review = _valid_text_value(policy.get("review_status"))
    review_token = _norm_token(review) if review is not None else ""
    if review_token not in _REVIEWED_POLICY_REVIEW_TOKENS:
        return None, "CALIBRATION_POLICY_REVIEW_REQUIRED"
    normalized["review_status"] = review_token
    if _upper(normalized["reviewed_by"]) in _REVIEWED_POLICY_REVIEWER_DENYLIST:
        return None, "CALIBRATION_POLICY_REVIEWER_REQUIRED"
    normalized["route_id"] = _upper(normalized["route_id"])
    checksum, checksum_valid = _normalize_checksum(normalized["artifact_checksum"])
    if checksum is None or not checksum_valid:
        return None, "CALIBRATION_POLICY_ARTIFACT_CHECKSUM_INVALID"
    normalized["artifact_checksum"] = checksum

    sample_fields = (
        ("min_forward_validation_n", _REVIEWED_POLICY_MIN_SAMPLE_N),
        ("min_settled_predictions", _REVIEWED_POLICY_MIN_SAMPLE_N),
    )
    present_sample = 0
    for key, minimum in sample_fields:
        raw = policy.get(key)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            normalized[key] = None
            continue
        present_sample += 1
        parsed, state = _sample_size(raw)
        if state != "ok" or parsed is None:
            return None, "CALIBRATION_POLICY_INVALID"
        if parsed < minimum:
            return None, f"CALIBRATION_POLICY_BOUND_TOO_WEAK:{key.upper()}"
        normalized[key] = parsed
    if present_sample == 0:
        return None, "CALIBRATION_POLICY_MIN_SAMPLE_SIZE_REQUIRED"

    numeric_fields = (
        (
            "max_brier_score",
            "brier_score",
            0.0,
            1.0,
            "le",
            _REVIEWED_POLICY_MAX_BRIER_SCORE,
        ),
        (
            "max_log_loss",
            "log_loss",
            0.0,
            None,
            "le",
            _REVIEWED_POLICY_MAX_LOG_LOSS,
        ),
        (
            "max_ece",
            "expected_calibration_error",
            0.0,
            1.0,
            "le",
            _REVIEWED_POLICY_MAX_ECE,
        ),
        (
            "max_abs_calibration_bias",
            "calibration_bias",
            0.0,
            1.0,
            "le",
            _REVIEWED_POLICY_MAX_ABS_CALIBRATION_BIAS,
        ),
        (
            "min_lower_bound_reliability_margin",
            "lower_bound_reliability_margin",
            -1.0,
            1.0,
            "ge",
            _REVIEWED_POLICY_MIN_LOWER_BOUND_RELIABILITY_MARGIN,
        ),
    )
    for key, metric_name, lo, hi, direction, weak_limit in numeric_fields:
        raw = policy.get(key)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return None, f"CALIBRATION_POLICY_THRESHOLD_REQUIRED:{metric_name.upper()}"
        parsed, state = _number(raw)
        if (
            state != "ok"
            or parsed is None
            or parsed < lo
            or (hi is not None and parsed > hi)
        ):
            return None, "CALIBRATION_POLICY_INVALID"
        if (direction == "le" and parsed > weak_limit) or (
            direction == "ge" and parsed < weak_limit
        ):
            return None, f"CALIBRATION_POLICY_BOUND_TOO_WEAK:{metric_name.upper()}"
        normalized[key] = parsed
    return normalized, None


def _issue_reviewed_calibration_policy_attestation(
    policy_id: str,
) -> ReviewedCalibrationPolicyAttestation:
    """Issue an attestation only for a policy in the controller registry.

    Caller-supplied policy mappings are never accepted here. The policy is
    looked up by ID in ``_REVIEWED_CALIBRATION_POLICY_REGISTRY``, which is
    owned by the controller and populated only by reviewed releases.
    """
    if not isinstance(policy_id, str):
        raise ValueError("CALIBRATION_POLICY_NOT_REVIEWED")
    normalized_id = _valid_text_value(policy_id)
    if normalized_id is None:
        raise ValueError("CALIBRATION_POLICY_NOT_REVIEWED")
    policy = _REVIEWED_CALIBRATION_POLICY_REGISTRY.get(normalized_id)
    if not isinstance(policy, Mapping) or not policy:
        raise ValueError("CALIBRATION_POLICY_NOT_REVIEWED")
    normalized, error = _normalize_reviewed_calibration_policy(policy)
    if error is not None or normalized is None:
        raise ValueError(error or "CALIBRATION_POLICY_INVALID")
    if normalized["policy_id"] != normalized_id:
        raise ValueError("CALIBRATION_POLICY_ID_MISMATCH")
    attestation = ReviewedCalibrationPolicyAttestation(**normalized)
    _ISSUED_REVIEWED_CALIBRATION_POLICY_ATTESTATIONS[attestation] = True
    return attestation


def _valid_reviewed_calibration_policy_attestation(
    attestation: Any,
) -> ReviewedCalibrationPolicyAttestation | None:
    if type(attestation) is not ReviewedCalibrationPolicyAttestation:
        return None
    try:
        if attestation not in _ISSUED_REVIEWED_CALIBRATION_POLICY_ATTESTATIONS:
            return None
    except TypeError:
        return None
    return attestation


def _check_calibration_policy(
    policy: Mapping[str, Any] | None,
    attestation: Any,
    *,
    route_id: str,
    model_artifact_version: str | None,
    artifact_checksum: Any,
    calibrator_version: str | None,
    feature_schema_version: str | None,
    calibration_cohort: str | None,
    calibration_method: str | None,
    forward_validation_n: int | None,
    forward_settled_n: int | None,
    metrics: Mapping[str, Any],
) -> tuple[list[str], list[str], dict[str, Any] | None]:
    """Require a controller-attested reviewed policy bound to exact evidence.

    Caller-supplied policy mappings are always rejected. Only an opaque
    controller attestation can authorize gate 2, and it must match the exact
    route, artifact version and checksum, calibrator, feature schema, cohort,
    and calibration method. Reviewed-issued bounds may be stricter than the
    controller guardrails but never weaker.
    """
    def empty_summary(**extra: Any) -> dict[str, Any]:
        return {
            "present": True,
            "attested": False,
            "policy_id": None,
            "route_id": None,
            "review_status": None,
            "reviewer": None,
            "thresholds": {},
            "checks": [],
            **extra,
        }

    if isinstance(policy, Mapping) and policy:
        return (
            [],
            ["CALIBRATION_POLICY_NOT_CONTROLLER_ATTESTED"],
            empty_summary(rejected_caller_policy=True),
        )
    if attestation is None:
        return ["CALIBRATION_POLICY_REQUIRED"], [], None
    valid = _valid_reviewed_calibration_policy_attestation(attestation)
    if valid is None:
        return [], ["CALIBRATION_POLICY_ATTESTATION_INVALID"], empty_summary()
    holds: list[str] = []
    fails: list[str] = []
    summary: dict[str, Any] = {
        "present": True,
        "attested": True,
        "policy_id": valid.policy_id,
        "route_id": valid.route_id,
        "model_artifact_version": valid.model_artifact_version,
        "artifact_checksum": valid.artifact_checksum,
        "calibrator_version": valid.calibrator_version,
        "feature_schema_version": valid.feature_schema_version,
        "calibration_cohort": valid.calibration_cohort,
        "calibration_method": valid.calibration_method,
        "review_status": valid.review_status,
        "reviewer": valid.reviewed_by,
        "thresholds": {},
        "checks": [],
    }

    if valid.route_id != _upper(route_id):
        fails.append("CALIBRATION_POLICY_LANE_MISMATCH")
    binding_fields = (
        (model_artifact_version, valid.model_artifact_version, "ARTIFACT_VERSION"),
        (calibrator_version, valid.calibrator_version, "CALIBRATOR"),
        (feature_schema_version, valid.feature_schema_version, "FEATURE_SCHEMA"),
        (calibration_cohort, valid.calibration_cohort, "COHORT"),
        (calibration_method, valid.calibration_method, "METHOD"),
    )
    for observed, expected, label in binding_fields:
        if not _valid_text_value(observed):
            holds.append(f"CALIBRATION_POLICY_{label}_REQUIRED")
        elif observed != expected:
            fails.append(f"CALIBRATION_POLICY_{label}_MISMATCH")
    evidence_checksum, evidence_checksum_valid = _normalize_checksum(artifact_checksum)
    if evidence_checksum is None:
        holds.append("CALIBRATION_POLICY_ARTIFACT_CHECKSUM_REQUIRED")
    elif not evidence_checksum_valid:
        fails.append("CALIBRATION_POLICY_ARTIFACT_CHECKSUM_INVALID")
    elif evidence_checksum != valid.artifact_checksum:
        fails.append("CALIBRATION_POLICY_ARTIFACT_CHECKSUM_MISMATCH")

    sample_thresholds = (
        (
            "min_forward_validation_n",
            "forward_validation_sample_n",
            forward_validation_n,
            valid.min_forward_validation_n,
        ),
        (
            "min_settled_predictions",
            "forward_settled_n",
            forward_settled_n,
            valid.min_settled_predictions,
        ),
    )
    for policy_key, metric_name, observed_n, threshold in sample_thresholds:
        if threshold is None:
            continue
        summary["thresholds"][policy_key] = threshold
        if observed_n is None:
            holds.append("CALIBRATION_POLICY_FORWARD_N_REQUIRED")
            continue
        summary["checks"].append(
            {"metric": metric_name, "min": threshold, "observed": observed_n}
        )
        if observed_n < threshold:
            fails.append(f"CALIBRATION_POLICY_THRESHOLD_FAILED:{policy_key.upper()}")

    numeric_thresholds = (
        ("max_brier_score", "brier_score", valid.max_brier_score),
        ("max_log_loss", "log_loss", valid.max_log_loss),
        ("max_ece", "expected_calibration_error", valid.max_ece),
        ("max_abs_calibration_bias", "calibration_bias", valid.max_abs_calibration_bias),
        (
            "min_lower_bound_reliability_margin",
            "lower_bound_reliability_margin",
            valid.min_lower_bound_reliability_margin,
        ),
    )
    for name, metric_name, threshold in numeric_thresholds:
        summary["thresholds"][name] = threshold
        observed = metrics.get(metric_name)
        if observed is None:
            holds.append(f"CALIBRATION_POLICY_METRIC_REQUIRED:{metric_name.upper()}")
            continue
        observed_for_check = (
            abs(observed) if name == "max_abs_calibration_bias" else observed
        )
        failed = (
            observed_for_check > threshold if name.startswith("max_") else observed < threshold
        )
        summary["checks"].append(
            {
                "metric": metric_name,
                "threshold": threshold,
                "observed": observed,
                "passed": not failed,
            }
        )
        if failed:
            fails.append(f"CALIBRATION_POLICY_THRESHOLD_FAILED:{metric_name.upper()}")
    return holds, fails, summary


def _action_operation_ids(surface: str) -> frozenset[str]:
    if surface == "PROP":
        return frozenset(accepted_full_model_operation_ids("PLAYER_PROP"))
    return frozenset(accepted_full_model_operation_ids("MONEYLINE"))


def _action_route_matches(receipt: Mapping[str, Any], context: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    holds: list[str] = []
    fails: list[str] = []
    sport_raw = _valid_text_value(_first_value(receipt, keys=("sport",)))
    if sport_raw is None:
        holds.append("ACTION_RECEIPT_SPORT_REQUIRED")
    elif _normalize_sport(sport_raw) != context["sport"]:
        fails.append("ACTION_RECEIPT_SPORT_MISMATCH")

    if context["surface"] == "PROP":
        stat_raw = _valid_text_value(
            _first_value(receipt, keys=("stat_type", "prop_category", "stat"))
        )
        if stat_raw is None:
            holds.append("ACTION_RECEIPT_STAT_TYPE_REQUIRED")
        else:
            normalized_stat = normalize_prop_stat(context["sport"], stat_raw)
            if normalized_stat != context["prop_category"]:
                fails.append("ACTION_RECEIPT_STAT_TYPE_MISMATCH")
    else:
        market_raw = _valid_text_value(
            _first_value(receipt, keys=("market", "market_family", "lane"))
        )
        if market_raw is None:
            holds.append("ACTION_RECEIPT_MARKET_REQUIRED")
        else:
            normalized_market = _normalize_market(market_raw)
            expected_market = context["market"]
            if normalized_market != expected_market and normalized_market != context["market_family"]:
                fails.append("ACTION_RECEIPT_MARKET_MISMATCH")

    expected_schema = context.get("feature_schema_version")
    receipt_schema = _valid_text_value(
        _first_value(receipt, keys=("feature_schema_version",))
    )
    if expected_schema:
        if receipt_schema is None:
            holds.append("ACTION_RECEIPT_FEATURE_SCHEMA_REQUIRED")
        elif receipt_schema != expected_schema:
            fails.append("ACTION_RECEIPT_FEATURE_SCHEMA_MISMATCH")
    return holds, fails


def _action_artifact_matches(receipt: Mapping[str, Any], context: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    holds: list[str] = []
    fails: list[str] = []
    expected_version = context.get("model_version")
    receipt_version = _valid_text_value(
        _first_value(receipt, keys=("model_artifact_version", "model_version"))
    )
    if receipt_version is None:
        holds.append("ACTION_RECEIPT_MODEL_VERSION_REQUIRED")
    elif expected_version and receipt_version != expected_version:
        fails.append("ACTION_RECEIPT_MODEL_VERSION_MISMATCH")

    expected_checksum, expected_checksum_valid = _normalize_checksum(context.get("artifact_checksum"))
    receipt_checksum_raw = _valid_text_value(
        _first_value(receipt, keys=("artifact_checksum", "model_artifact_checksum", "checksum"))
    )
    receipt_checksum, receipt_checksum_valid = _normalize_checksum(receipt_checksum_raw)
    if receipt_checksum is None:
        holds.append("ACTION_RECEIPT_ARTIFACT_CHECKSUM_REQUIRED")
    elif not receipt_checksum_valid:
        fails.append("ACTION_RECEIPT_ARTIFACT_CHECKSUM_INVALID")
    elif expected_checksum and expected_checksum_valid and receipt_checksum != expected_checksum:
        fails.append("ACTION_RECEIPT_ARTIFACT_CHECKSUM_MISMATCH")

    expected_family = context.get("model_family")
    receipt_family = _valid_text_value(_first_value(receipt, keys=("model_family",)))
    if expected_family:
        if receipt_family is None:
            holds.append("ACTION_RECEIPT_MODEL_FAMILY_REQUIRED")
        elif receipt_family != expected_family:
            fails.append("ACTION_RECEIPT_MODEL_FAMILY_MISMATCH")
    expected_calibrator = context.get("calibrator_version")
    receipt_calibrator = _valid_text_value(
        _first_value(receipt, keys=("calibrator_version", "calibration_version"))
    )
    if expected_calibrator:
        if receipt_calibrator is None:
            holds.append("ACTION_RECEIPT_CALIBRATOR_VERSION_REQUIRED")
        elif receipt_calibrator != expected_calibrator:
            fails.append("ACTION_RECEIPT_CALIBRATOR_VERSION_MISMATCH")

    expected_cert_id = context.get("certification_id")
    receipt_cert_id = _valid_text_value(
        _first_value(receipt, keys=("certification_id",))
    )
    if receipt_cert_id is None:
        holds.append("ACTION_RECEIPT_CERTIFICATION_ID_REQUIRED")
    elif expected_cert_id and receipt_cert_id != expected_cert_id:
        fails.append("ACTION_RECEIPT_CERTIFICATION_ID_MISMATCH")

    expected_hash = context.get("certification_evidence_hash")
    receipt_hash = _valid_text_value(
        _first_value(receipt, keys=("calibration_evidence_hash", "certification_evidence_hash", "evidence_hash"))
    )
    if expected_hash:
        if receipt_hash is None:
            holds.append("ACTION_RECEIPT_CERTIFICATION_EVIDENCE_HASH_REQUIRED")
        elif receipt_hash != expected_hash:
            fails.append("ACTION_RECEIPT_CERTIFICATION_EVIDENCE_HASH_MISMATCH")
    return holds, fails


def _is_nonproduction_token(token: str) -> bool:
    return any(
        token == bad
        or token.startswith(bad + "_")
        or token.endswith("_" + bad)
        or bad in token.split("_")
        for bad in _NON_PRODUCTION_VALUES
    )


def _source_verified_provenance(
    receipt: Mapping[str, Any],
    evidence: CertificationRouteEvidence | None,
    *,
    context: Mapping[str, Any],
) -> tuple[list[str], list[str], str | None, ReadOnlySourceAttestation | None]:
    """Require a bound source-issued attestation; never trust caller flags.

    Explicit non-production markers on a receipt still fail closed, but positive
    caller flags such as ``production=True`` or ``receipt_source=...`` are not
    evidence of anything and cannot satisfy gate 6.
    """
    holds: list[str] = []
    fails: list[str] = []

    for key in _NON_PRODUCTION_FLAG_KEYS:
        if key not in receipt:
            continue
        value = receipt.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        parsed = _bool_or_none(value)
        if parsed is True or (
            parsed is None and str(value).strip().upper() not in {"FALSE", "0", "NO"}
        ):
            return [], ["ACTION_RECEIPT_NON_PRODUCTION"], "NON_PRODUCTION", None

    for key in _PRODUCTION_BOOL_KEYS:
        if key not in receipt:
            continue
        value = receipt.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        if _bool_or_none(value) is False:
            return [], ["ACTION_RECEIPT_NON_PRODUCTION"], "NON_PRODUCTION", None

    for key in _PRODUCTION_TEXT_KEYS:
        raw = receipt.get(key)
        if raw is None:
            continue
        token = _norm_token(raw)
        if token and _is_nonproduction_token(token):
            return [], ["ACTION_RECEIPT_NON_PRODUCTION"], "NON_PRODUCTION", None

    attestation = None
    if evidence is not None:
        attestation = _valid_bound_source_attestation(
            evidence.action_receipt_source_attestations,
            table=ACTION_RECEIPT_SOURCE_TABLE,
            route_id=_text(context.get("route_id")),
            payload=receipt,
            source_id=_text(evidence.evidence_source),
        )
    if attestation is None:
        holds.append("ACTION_RECEIPT_SOURCE_VERIFICATION_REQUIRED")
        return _unique(holds), _unique(fails), None, None
    return (
        [],
        [],
        f"READ_ONLY_SOURCE:{attestation.source_kind}:{attestation.table}:{attestation.source_id}",
        attestation,
    )


def _valid_terminal_source_attestation(
    evidence: CertificationRouteEvidence | None,
    *,
    payload: Mapping[str, Any] | None,
    route_id: str | None,
) -> ReadOnlySourceAttestation | None:
    if evidence is None:
        return None
    return _valid_bound_source_attestation(
        evidence.terminal_result_source_attestations,
        table=TERMINAL_RESULT_SOURCE_TABLE,
        route_id=route_id,
        payload=payload,
        source_id=_text(evidence.evidence_source),
    )


def _terminal_source(
    evidence: CertificationRouteEvidence,
    receipt: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[str], dict[str, Any] | None]:
    """Select and merge the terminal result for the receipt prediction."""
    terminal: dict[str, Any] = {}
    conflicts: list[str] = []

    def merge_field(key: str, value: Any) -> None:
        if value is None or (isinstance(value, str) and not value.strip()):
            return
        if key in terminal and terminal[key] is not None and str(terminal[key]) != str(value):
            conflicts.append("TERMINAL_RESULT_CONFLICT")
            return
        terminal[key] = value

    candidates: list[dict[str, Any]] = []
    ev_terminal = evidence.terminal_result
    if isinstance(ev_terminal, Mapping):
        candidates.append(dict(ev_terminal))
    elif isinstance(ev_terminal, str):
        candidates.append({"terminal_label": ev_terminal})
    for item in evidence.terminal_results:
        if isinstance(item, Mapping):
            candidates.append(dict(item))

    receipt_prediction_id = (
        _valid_text_value(_first_value(receipt, keys=("prediction_id",)))
        if isinstance(receipt, Mapping)
        else None
    )
    matching = [
        item
        for item in candidates
        if receipt_prediction_id is not None
        and _valid_text_value(item.get("prediction_id")) == receipt_prediction_id
    ]
    if matching:
        selected = matching
    elif len(candidates) == 1:
        selected = candidates
    else:
        selected = []
    selected_payload = dict(selected[0]) if len(selected) == 1 else None
    for item in selected:
        for key, value in item.items():
            merge_field(str(key), value)

    if isinstance(receipt, Mapping):
        nested = receipt.get("terminal_result")
        if isinstance(nested, Mapping):
            for key, value in nested.items():
                merge_field(str(key), value)
        elif isinstance(nested, str):
            merge_field("terminal_label", nested)
        for key in (
            "terminal_authority",
            "global_terminal_reducer",
            "terminal_status",
            "terminal_label",
            "terminal_disposition",
            "terminal_receipt_id",
            "terminal_result_id",
        ):
            if key in receipt:
                merge_field(key, receipt.get(key))
    return terminal, _unique(conflicts), selected_payload


def _validate_terminal_result(
    terminal: Mapping[str, Any] | None,
    *,
    receipt_prediction_id: str | None,
) -> tuple[list[str], list[str], dict[str, Any]]:
    holds: list[str] = []
    fails: list[str] = []
    summary: dict[str, Any] = {
        "terminal_authority": None,
        "terminal_authority_basis": None,
        "terminal_label": None,
        "terminal_status": None,
        "terminal_receipt_id": None,
        "prediction_id": None,
    }
    if not isinstance(terminal, Mapping) or not terminal:
        return ["TERMINAL_RESULT_REQUIRED"], [], summary
    if _boolean_true(terminal.get("can_execute")):
        raise ValueError("execution authority forbidden in certification readiness evidence")
    authority = _valid_text_value(
        _first_value(
            terminal,
            keys=("terminal_authority", "global_terminal_reducer", "authority"),
        )
    )
    summary["terminal_authority"] = authority
    summary["terminal_authority_basis"] = _valid_text_value(
        terminal.get("terminal_authority_basis")
    )
    if authority is None:
        holds.append("TERMINAL_RESULT_AUTHORITY_REQUIRED")
    elif _upper(authority) != TERMINAL_AUTHORITY:
        fails.append("TERMINAL_RESULT_AUTHORITY_MISMATCH")

    label = _valid_text_value(
        _first_value(
            terminal,
            keys=(
                "terminal_label",
                "terminal_disposition",
                "terminal_status",
                "final_label",
                "label",
                "result",
                "status",
            ),
        )
    )
    if label is not None:
        label_token = _upper(label)
        if label_token in _TERMINAL_STATUS_WRAPPER_VALUES:
            specific = _valid_text_value(
                _first_value(
                    terminal,
                    keys=("terminal_label", "terminal_disposition", "final_label", "label"),
                )
            )
            if specific is not None:
                label = specific
    summary["terminal_label"] = label
    summary["terminal_status"] = _valid_text_value(
        _first_value(terminal, keys=("terminal_status", "status"))
    )
    summary["terminal_receipt_id"] = _valid_text_value(
        _first_value(terminal, keys=("terminal_receipt_id", "terminal_result_id", "receipt_id"))
    )
    summary["prediction_id"] = _valid_text_value(
        _first_value(terminal, keys=("prediction_id",))
    )
    if summary["terminal_receipt_id"] is None:
        holds.append("TERMINAL_RESULT_RECEIPT_ID_REQUIRED")
    if summary["prediction_id"] is None:
        holds.append("TERMINAL_RESULT_PREDICTION_ID_REQUIRED")

    if label is None:
        holds.append("TERMINAL_RESULT_LABEL_REQUIRED")
    else:
        token = _norm_token(label)
        if token in _FAILED_TERMINAL_RESULTS:
            fails.append("TERMINAL_RESULT_FAILED")
        elif token in _NON_TERMINAL_RESULTS:
            holds.append("TERMINAL_RESULT_NOT_TERMINAL")
        elif token not in _RECOGNIZED_TERMINAL_LABELS and not token.startswith("SETTLED_"):
            holds.append("TERMINAL_RESULT_UNRECOGNIZED")

    terminal_prediction_id = summary["prediction_id"]
    if receipt_prediction_id and terminal_prediction_id and receipt_prediction_id != terminal_prediction_id:
        fails.append("TERMINAL_RESULT_PREDICTION_MISMATCH")
    return _unique(holds), _unique(fails), summary


def _validate_action_receipt(
    receipt: Any,
    *,
    context: Mapping[str, Any],
    evidence: CertificationRouteEvidence,
) -> dict[str, Any]:
    if not isinstance(receipt, Mapping):
        return {
            "status": "FAIL",
            "holds": [],
            "fails": ["ACTION_RECEIPT_INVALID_SHAPE"],
            "blockers": ["ACTION_RECEIPT_INVALID_SHAPE"],
            "summary": None,
            "terminal": None,
            "receipt_source_attestation": None,
            "terminal_source_attestation": None,
        }
    if _boolean_true(receipt.get("can_execute")):
        raise ValueError("execution authority forbidden in certification readiness evidence")
    holds: list[str] = []
    fails: list[str] = []
    if receipt.get("can_execute") is not False:
        holds.append("ACTION_RECEIPT_CAN_EXECUTE_FALSE_REQUIRED")

    op_id = _valid_text_value(
        _first_value(receipt, keys=("action_operation_id", "operation_id", "operation"))
    )
    accepted_ops = _action_operation_ids(context["surface"])
    summary_op = op_id
    if op_id is None:
        holds.append("CANONICAL_ACTION_RECEIPT_OPERATION_REQUIRED")
    elif op_id not in accepted_ops:
        fails.append("ACTION_RECEIPT_OPERATION_NOT_CANONICAL")

    route_holds, route_fails = _action_route_matches(receipt, context)
    holds.extend(route_holds)
    fails.extend(route_fails)
    artifact_holds, artifact_fails = _action_artifact_matches(receipt, context)
    holds.extend(artifact_holds)
    fails.extend(artifact_fails)
    prov_holds, prov_fails, provenance, receipt_attestation = _source_verified_provenance(
        receipt, evidence, context=context
    )
    holds.extend(prov_holds)
    fails.extend(prov_fails)

    reconciliation = receipt.get("reconciliation_status")
    reconciled = _upper(_valid_text_value(reconciliation))
    if not reconciled:
        if receipt.get("reconciliation_pass") is True:
            reconciled = "PASS"
        elif receipt.get("reconciliation_pass") is False:
            reconciled = "FAIL"
    if not reconciled:
        reconciliation_obj = receipt.get("reconciliation")
        if isinstance(reconciliation_obj, Mapping):
            reconciled = _upper(
                _valid_text_value(_first_value(reconciliation_obj, keys=("status", "result")))
            )
    if not reconciled:
        holds.append("ACTION_RECEIPT_RECONCILIATION_REQUIRED")
    elif reconciled != "PASS":
        fails.append("ACTION_RECEIPT_RECONCILIATION_FAILED")

    prediction_id = _valid_text_value(_first_value(receipt, keys=("prediction_id",)))
    if prediction_id is None:
        holds.append("ACTION_RECEIPT_PREDICTION_ID_REQUIRED")
    immutable_hash = _valid_text_value(
        _first_value(receipt, keys=("immutable_receipt_hash", "receipt_hash", "action_receipt_hash"))
    )
    if immutable_hash is None:
        holds.append("ACTION_RECEIPT_IMMUTABLE_HASH_REQUIRED")

    raw_p = _first_value(receipt, keys=("raw_model_probability", "raw_probability"))
    calibrated_p = _first_value(receipt, keys=("calibrated_probability",))
    lower_p = _first_value(
        receipt,
        keys=("calibrated_lower_bound", "calibrated_probability_lower_bound", "lower_bound"),
    )
    raw_val, raw_state = _number(raw_p)
    cal_val, cal_state = _number(calibrated_p)
    low_val, low_state = _number(lower_p)
    if "missing" in {raw_state, cal_state, low_state}:
        holds.append("ACTION_RECEIPT_PROBABILITY_PACKAGE_REQUIRED")
    elif "invalid" in {raw_state, cal_state, low_state}:
        fails.append("ACTION_RECEIPT_PROBABILITY_PACKAGE_INVALID")
    elif (
        raw_val is None
        or cal_val is None
        or low_val is None
        or not (0.0 < raw_val < 1.0)
        or not (0.0 < cal_val < 1.0)
        or not (0.0 < low_val <= cal_val)
    ):
        fails.append("ACTION_RECEIPT_PROBABILITY_PACKAGE_INVALID")

    terminal, terminal_conflicts, selected_terminal_payload = _terminal_source(
        evidence, receipt
    )
    fails.extend(terminal_conflicts)
    term_holds, term_fails, terminal_summary = _validate_terminal_result(
        terminal,
        receipt_prediction_id=prediction_id,
    )
    holds.extend(term_holds)
    fails.extend(term_fails)
    terminal_attestation = _valid_terminal_source_attestation(
        evidence,
        payload=selected_terminal_payload,
        route_id=_text(context.get("route_id")),
    )
    if bool(terminal) and terminal_attestation is None:
        holds.append("TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED")

    holds = _unique(holds)
    fails = _unique(fails)
    blockers = _unique([*fails, *holds])
    if fails:
        status = "FAIL"
    elif holds:
        status = "HOLD"
    else:
        status = "PASS"
    summary = None
    if status == "PASS":
        summary = {
            "operation_id": summary_op,
            "prediction_id": prediction_id,
            "immutable_receipt_hash": immutable_hash,
            "reconciliation_status": reconciled,
            "production_provenance": provenance,
            "terminal_result_source_verification": (
                f"READ_ONLY_SOURCE:{terminal_attestation.source_kind}:{terminal_attestation.table}:{terminal_attestation.source_id}"
                if terminal_attestation is not None
                else None
            ),
            "sport": context["sport"],
            "surface": context["surface"],
            "market": context["market"],
            "market_family": context["market_family"],
            "prop_category": context["prop_category"],
            "feature_schema_version": context.get("feature_schema_version"),
            "model_family": context.get("model_family"),
            "model_version": context.get("model_version"),
            "artifact_checksum": context.get("artifact_checksum"),
            "calibrator_version": context.get("calibrator_version"),
            "certification_id": context.get("certification_id"),
            "raw_model_probability": raw_val,
            "calibrated_probability": cal_val,
            "calibrated_lower_bound": low_val,
            "can_execute": False,
        }
    return {
        "status": status,
        "holds": holds,
        "fails": fails,
        "blockers": blockers,
        "summary": summary,
        "terminal": terminal_summary,
        "receipt_source_attestation": receipt_attestation,
        "terminal_source_attestation": terminal_attestation,
    }


def _gate(
    number: int,
    gate_id: str,
    *,
    holds: Iterable[str] = (),
    fails: Iterable[str] = (),
) -> dict[str, Any]:
    hold_list = _unique(holds)
    fail_list = _unique(fails)
    blockers = _unique([*fail_list, *hold_list])
    status = "FAIL" if fail_list else "HOLD" if hold_list else "PASS"
    return {
        "gate_number": number,
        "gate_id": gate_id,
        "status": status,
        "passed": status == "PASS",
        "blockers": blockers,
        "next_evidence_required": list(blockers) if status != "PASS" else [],
    }


def _assess_route(
    evidence: CertificationRouteEvidence | None,
    descriptor: Mapping[str, Any],
) -> dict[str, Any]:
    route = dict(descriptor)
    ev = evidence
    if ev is not None and ev.can_execute is not False:
        raise ValueError("execution authority forbidden in certification readiness evidence")

    declared_route = bool(route.get("declared_route"))
    specialist = (
        (_valid_text_value(ev.controlling_specialist) if ev is not None else None)
        or _valid_text_value(route.get("declared_controlling_specialist"))
    )
    model_family = _valid_text_value(ev.model_family) if ev is not None else None
    model_version = (
        (_valid_text_value(ev.model_version) or _valid_text_value(ev.model_artifact_version))
        if ev is not None
        else None
    )
    checksum_raw = _valid_text_value(ev.artifact_checksum) if ev is not None else None
    checksum, checksum_valid = _normalize_checksum(checksum_raw)
    calibrator_version = (
        _valid_text_value(ev.calibrator_version) if ev is not None else None
    )
    feature_schema_version = (
        _valid_text_value(ev.feature_schema_version) if ev is not None else None
    )
    certification_id = _valid_text_value(ev.certification_id) if ev is not None else None
    evidence_hash = (
        _valid_text_value(ev.certification_evidence_hash) if ev is not None else None
    )

    # Gate 1: fitted candidate identity and immutable training provenance.
    g1_holds: list[str] = []
    g1_fails: list[str] = []
    if not declared_route:
        if route.get("surface") == "PROP" and route.get("prop_category") is None:
            g1_holds.append("NO_CURRENT_PROP_CATEGORY_DECLARED")
        elif route.get("surface") == "PROP":
            g1_holds.append("PROP_ROUTE_NOT_DECLARED")
        elif route.get("market") not in TEAM_EVENT_MARKETS:
            g1_holds.append("TEAM_EVENT_MARKET_NOT_DECLARED")
        else:
            g1_holds.append("TEAM_EVENT_ROUTE_NOT_DECLARED")
    if specialist is None:
        g1_holds.append("CONTROLLING_SPECIALIST_REQUIRED")
    if model_family is None:
        g1_holds.append("MODEL_FAMILY_REQUIRED")
    if model_version is None:
        g1_holds.append("MODEL_VERSION_REQUIRED")
    if checksum_raw is None:
        g1_holds.append("ARTIFACT_CHECKSUM_REQUIRED")
    elif not checksum_valid:
        g1_fails.append("ARTIFACT_CHECKSUM_INVALID")
    if calibrator_version is None:
        g1_holds.append("CALIBRATOR_VERSION_REQUIRED")
    if feature_schema_version is None:
        g1_holds.append("FEATURE_SCHEMA_VERSION_REQUIRED")
    if ev is None or ev.fitted_model_present is None:
        g1_holds.append("FITTED_MODEL_CONFIRMATION_REQUIRED")
    elif ev.fitted_model_present is not True:
        g1_holds.append("FITTED_MODEL_REQUIRED")

    dataset_hash = _valid_text_value(ev.training_dataset_hash) if ev is not None else None
    code_sha = _valid_text_value(ev.training_code_sha) if ev is not None else None
    if ev is not None:
        provenance_summary, provenance_complete, provenance_explicitly_incomplete = (
            _training_provenance_summary(ev, dataset_hash=dataset_hash, code_sha=code_sha)
        )
    else:
        provenance_summary = {
            "training_dataset_hash": None,
            "training_code_sha": None,
            "reference": None,
            "details": None,
            "complete": False,
        }
        provenance_complete = False
        provenance_explicitly_incomplete = False
    if not provenance_complete:
        if provenance_explicitly_incomplete:
            g1_holds.append("TRAINING_PROVENANCE_INCOMPLETE")
        if not provenance_summary.get("training_dataset_hash"):
            g1_holds.append("TRAINING_DATASET_HASH_REQUIRED")
        if not provenance_summary.get("training_code_sha"):
            g1_holds.append("TRAINING_CODE_SHA_REQUIRED")
        if not (
            provenance_summary.get("training_dataset_hash")
            or provenance_summary.get("training_code_sha")
        ):
            g1_holds.append("TRAINING_PROVENANCE_REQUIRED")
    training_n = None
    if ev is not None:
        training_n, training_state = _sample_size(ev.training_sample_n)
        if training_state == "missing":
            g1_holds.append("TRAINING_SAMPLE_SIZE_REQUIRED")
        elif training_state == "invalid":
            g1_fails.append("TRAINING_SAMPLE_SIZE_INVALID")
    else:
        g1_holds.append("TRAINING_SAMPLE_SIZE_REQUIRED")

    # Gate 2: forward calibration evidence and lower-bound reliability.
    g2_holds: list[str] = []
    g2_fails: list[str] = []
    forward_raw = None
    if ev is not None:
        validation_n, _ = _sample_size(ev.forward_validation_sample_n)
        settled_n, _ = _sample_size(ev.forward_settled_n)
        forward_raw = ev.forward_validation_sample_n
    else:
        validation_n = settled_n = None
    forward_n, forward_state = _sample_size(forward_raw)
    if forward_state == "missing":
        g2_holds.append("FORWARD_VALIDATION_SAMPLE_SIZE_REQUIRED")
    elif forward_state == "invalid":
        g2_fails.append("FORWARD_VALIDATION_SAMPLE_SIZE_INVALID")
    calibration_status = _upper(ev.calibration_status) if ev is not None else ""
    calibration_pass_flag = ev.calibration_certified_pass if ev is not None else None
    if calibration_status and any(marker in calibration_status for marker in _PHASE_A_MARKERS):
        g2_holds.append("PHASE_A_PRECALIBRATION_NOT_FORWARD_CERTIFICATION")
    elif calibration_status and any(token in calibration_status for token in _FAIL_STATUS_TOKENS):
        g2_fails.append("CALIBRATION_CERTIFICATION_FAILED")
    elif calibration_pass_flag is False:
        g2_holds.append("FORWARD_CALIBRATION_CERTIFICATION_REQUIRED")
    elif calibration_pass_flag is True or calibration_status in _PASS_CALIBRATION_STATUSES:
        pass
    else:
        g2_holds.append("FORWARD_CALIBRATION_CERTIFICATION_REQUIRED")
    if ev is not None:
        calibration_metrics, metric_holds, metric_fails = _canonical_metrics(ev)
    else:
        calibration_metrics = {
            "brier_score": None,
            "log_loss": None,
            "expected_calibration_error": None,
            "calibration_bias": None,
            "lower_bound_reliability_margin": None,
            "lower_bound_reliability": None,
            "calibrated_lower_bound": None,
            "mean_calibrated_probability": None,
            "observed_hit_rate": None,
        }
        metric_holds = [
            "CALIBRATION_METRIC_REQUIRED:BRIER_SCORE",
            "CALIBRATION_METRIC_REQUIRED:LOG_LOSS",
            "CALIBRATION_METRIC_REQUIRED:EXPECTED_CALIBRATION_ERROR",
            "CALIBRATION_METRIC_REQUIRED:CALIBRATION_BIAS",
            "CALIBRATION_METRIC_REQUIRED:LOWER_BOUND_RELIABILITY_MARGIN",
        ]
        metric_fails = []
    g2_holds.extend(metric_holds)
    g2_fails.extend(metric_fails)
    policy_holds, policy_fails, policy_summary = _check_calibration_policy(
        ev.calibration_policy if ev is not None else None,
        ev.calibration_policy_attestation if ev is not None else None,
        route_id=route["route_id"],
        model_artifact_version=model_version,
        artifact_checksum=checksum_raw,
        calibrator_version=calibrator_version,
        feature_schema_version=feature_schema_version,
        calibration_cohort=ev.calibration_cohort if ev is not None else None,
        calibration_method=ev.calibration_method if ev is not None else None,
        forward_validation_n=validation_n,
        forward_settled_n=settled_n,
        metrics=calibration_metrics,
    )
    g2_holds.extend(policy_holds)
    g2_fails.extend(policy_fails)

    # Gate 3: deterministic replay, leakage, chronology, independent review.
    g3_holds: list[str] = []
    g3_fails: list[str] = []
    replay_status, replay_fail_details = _cancel_boolean_conditions(
        flag=ev.deterministic_replay_ready if ev is not None else None,
        status=ev.replay_status if ev is not None else None,
        nested=None,
        pass_statuses=_REPLAY_PASS_STATUSES,
        fail_tokens=_REPLAY_FAIL_TOKENS,
        kind="REPLAY",
    )
    if replay_status == "HOLD":
        g3_holds.append("DETERMINISTIC_REPLAY_REQUIRED")
    elif replay_status == "FAIL":
        g3_fails.append("DETERMINISTIC_REPLAY_FAILED")
    g3_fails.extend(replay_fail_details)

    leakage_result_status, leakage_details = _cancel_boolean_conditions(
        flag=ev.leakage_free if ev is not None else None,
        status=ev.leakage_status if ev is not None else None,
        nested=ev.leakage_result if ev is not None else None,
        pass_statuses=_LEAKAGE_PASS_STATUSES,
        fail_tokens=_LEAKAGE_FAIL_TOKENS,
        kind="LEAKAGE",
    )
    if leakage_result_status == "HOLD":
        g3_holds.append("LEAKAGE_CHECK_REQUIRED")
    elif leakage_result_status == "FAIL":
        g3_fails.append("LEAKAGE_DETECTED")
    g3_fails.extend(leakage_details)

    chronology_result_status, chronology_details = _cancel_boolean_conditions(
        flag=ev.chronology_valid if ev is not None else None,
        status=ev.chronology_status if ev is not None else None,
        nested=ev.chronology_result if ev is not None else None,
        pass_statuses=_CHRONOLOGY_PASS_STATUSES,
        fail_tokens=_CHRONOLOGY_FAIL_TOKENS,
        kind="CHRONOLOGY",
    )
    if chronology_result_status == "HOLD":
        g3_holds.append("CHRONOLOGY_CHECK_REQUIRED")
    elif chronology_result_status == "FAIL":
        g3_fails.append("CHRONOLOGY_VIOLATION")
    g3_fails.extend(chronology_details)

    raw_review_status = _upper(ev.independent_review_status) if ev is not None else ""
    review_status = _REVIEW_ALIASES.get(raw_review_status, "HOLD") if raw_review_status else "HOLD"
    reviewer = _valid_text_value(ev.independent_reviewer) if ev is not None else None
    review_effective_status = review_status
    if not raw_review_status:
        g3_holds.append("INDEPENDENT_REVIEW_REQUIRED")
        review_effective_status = "HOLD"
    elif raw_review_status in _REVIEW_ALIASES and review_status == "PASS":
        if reviewer is None:
            g3_holds.append("INDEPENDENT_REVIEWER_REQUIRED")
            review_effective_status = "HOLD"
    elif review_status == "FAIL":
        g3_fails.append("INDEPENDENT_REVIEW_FAILED")
    elif raw_review_status in _REVIEW_ALIASES and review_status == "HOLD":
        g3_holds.append("INDEPENDENT_REVIEW_HOLD")
    else:
        g3_holds.append("INDEPENDENT_REVIEW_STATUS_INVALID")
        review_effective_status = "HOLD"
    if certification_id is None:
        g3_holds.append("CERTIFICATION_ID_REQUIRED")
    if evidence_hash is None:
        g3_holds.append("CERTIFICATION_EVIDENCE_HASH_REQUIRED")

    # Gate 4: governed promotion evidence.
    g4_holds: list[str] = []
    g4_fails: list[str] = []
    promoted = ev.promoted if ev is not None else None
    active = ev.active if ev is not None else None
    lifecycle_state = _upper(ev.lifecycle_state) if ev is not None else ""
    if promoted is not True:
        g4_holds.append("EXACT_ARTIFACT_NOT_PROMOTED")
    if active is not True:
        g4_holds.append("EXACT_ARTIFACT_NOT_ACTIVE")
    if lifecycle_state not in _CERTIFIED_LIFECYCLE_STATES:
        g4_holds.append("CERTIFIED_LIFECYCLE_STATE_REQUIRED")
    if ev is not None and ev.promotion_blockers:
        g4_holds.append("PROMOTION_BLOCKERS_UNRESOLVED")
        for blocker in ev.promotion_blockers:
            code = _blocker_code(blocker)
            if code:
                g4_holds.append(code)
    if ev is not None:
        promo_version = _valid_text_value(ev.promotion_model_version)
        promo_checksum_raw = _valid_text_value(ev.promotion_artifact_checksum)
        promo_checksum, promo_checksum_valid = _normalize_checksum(promo_checksum_raw)
        promo_cert_id = _valid_text_value(ev.promotion_certification_id)
        if promoted is True or active is True:
            if promo_version is None:
                g4_holds.append("PROMOTION_MODEL_VERSION_REQUIRED")
            if promo_checksum_raw is None:
                g4_holds.append("PROMOTION_ARTIFACT_CHECKSUM_REQUIRED")
            if promo_cert_id is None:
                g4_holds.append("PROMOTION_CERTIFICATION_ID_REQUIRED")
        if promo_version and model_version and promo_version != model_version:
            g4_fails.append("PROMOTION_ARTIFACT_VERSION_MISMATCH")
        if promo_checksum_raw is not None:
            if not promo_checksum_valid:
                g4_fails.append("PROMOTION_ARTIFACT_CHECKSUM_INVALID")
            elif checksum and promo_checksum != checksum:
                g4_fails.append("PROMOTION_ARTIFACT_CHECKSUM_MISMATCH")
        if promo_cert_id and certification_id and promo_cert_id != certification_id:
            g4_fails.append("PROMOTION_CERTIFICATION_ID_MISMATCH")

    # Gate 5: runtime model/calibrator adapters and exact hydration.
    g5_holds: list[str] = []
    g5_fails: list[str] = []
    adapter_mapping = ev.production_adapter if ev is not None and isinstance(ev.production_adapter, Mapping) else {}
    hydration_mapping = ev.hydration if ev is not None and isinstance(ev.hydration, Mapping) else {}

    def mapping_flag(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> bool | None:
        raw = _first_value(mapping, keys=keys)
        return _bool_or_none(raw)

    def mapping_status(mapping: Mapping[str, Any]) -> bool | None:
        raw = _upper(_first_value(mapping, keys=("status", "state", "registration_status")))
        if not raw:
            return None
        if raw in {"PASS", "REGISTERED", "READY", "ACTIVE", "BOUND", "AVAILABLE"}:
            return True
        if raw in {"HOLD", "MISSING", "NOT_REGISTERED", "UNREGISTERED", "UNAVAILABLE", "REQUIRED", "FAIL", "FAILED", "UNBOUND"}:
            return False
        return None

    model_adapter = ev.model_adapter_registered if ev is not None else None
    if model_adapter is None:
        model_adapter = mapping_flag(
            adapter_mapping, ("model_adapter_registered", "model_adapter_ready")
        )
    if model_adapter is None:
        model_adapter = mapping_status(adapter_mapping)
    calibrator_adapter = ev.calibrator_adapter_registered if ev is not None else None
    if calibrator_adapter is None:
        calibrator_adapter = mapping_flag(
            adapter_mapping, ("calibrator_adapter_registered", "calibrator_adapter_ready")
        )
    hydration_flag = ev.hydration_registered if ev is not None else None
    if hydration_flag is None:
        hydration_flag = mapping_flag(
            hydration_mapping,
            ("hydration_registered", "hydration_route_registered", "registered"),
        )
    if hydration_flag is None:
        hydration_flag = mapping_flag(
            adapter_mapping,
            ("hydration_registered", "hydration_route_registered"),
        )
    if hydration_flag is None:
        hydration_flag = mapping_status(hydration_mapping)
    if model_adapter is not True:
        g5_holds.append("MODEL_FAMILY_RUNTIME_ADAPTER_REQUIRED")
    if calibrator_adapter is not True:
        g5_holds.append("CALIBRATOR_RUNTIME_ADAPTER_REQUIRED")
    if hydration_flag is not True:
        g5_holds.append("EXACT_ROUTE_HYDRATION_REQUIRED")
    runtime_model_version = (
        _valid_text_value(ev.runtime_model_version) if ev is not None else None
    )
    runtime_checksum_raw = (
        _valid_text_value(ev.runtime_artifact_checksum) if ev is not None else None
    )
    runtime_checksum, runtime_checksum_valid = _normalize_checksum(runtime_checksum_raw)
    runtime_calibrator = (
        _valid_text_value(ev.runtime_calibrator_version) if ev is not None else None
    )
    if runtime_model_version is None:
        g5_holds.append("RUNTIME_MODEL_VERSION_REQUIRED")
    if runtime_checksum_raw is None:
        g5_holds.append("RUNTIME_ARTIFACT_CHECKSUM_REQUIRED")
    if runtime_calibrator is None:
        g5_holds.append("RUNTIME_CALIBRATOR_VERSION_REQUIRED")
    if runtime_model_version and model_version and runtime_model_version != model_version:
        g5_fails.append("RUNTIME_MODEL_VERSION_MISMATCH")
    if runtime_checksum_raw is not None:
        if not runtime_checksum_valid:
            g5_fails.append("RUNTIME_ARTIFACT_CHECKSUM_INVALID")
        elif checksum and runtime_checksum != checksum:
            g5_fails.append("RUNTIME_ARTIFACT_CHECKSUM_MISMATCH")
    if runtime_calibrator and calibrator_version and runtime_calibrator != calibrator_version:
        g5_fails.append("RUNTIME_CALIBRATOR_VERSION_MISMATCH")
    runtime_fail_codes = {
        "RUNTIME_MODEL_VERSION_MISMATCH",
        "RUNTIME_ARTIFACT_CHECKSUM_INVALID",
        "RUNTIME_ARTIFACT_CHECKSUM_MISMATCH",
        "RUNTIME_CALIBRATOR_VERSION_MISMATCH",
    }
    adapter_hold_codes = {
        "MODEL_FAMILY_RUNTIME_ADAPTER_REQUIRED",
        "CALIBRATOR_RUNTIME_ADAPTER_REQUIRED",
        "RUNTIME_MODEL_VERSION_REQUIRED",
        "RUNTIME_ARTIFACT_CHECKSUM_REQUIRED",
        "RUNTIME_CALIBRATOR_VERSION_REQUIRED",
    }
    adapter_status = (
        "FAIL"
        if any(code in runtime_fail_codes for code in g5_fails)
        else "HOLD"
        if any(code in adapter_hold_codes for code in g5_holds)
        else "PASS"
    )
    hydration_status = "PASS" if hydration_flag is True else "HOLD"
    hydration_provider = _text(
        _first_value(hydration_mapping, keys=("provider", "hydrator", "adapter", "source"))
    )

    # Gate 6: real production canonical Action receipt and terminal result.
    g6_holds: list[str] = []
    g6_fails: list[str] = []
    context = {
        "route_id": route["route_id"],
        "sport": route["sport"],
        "surface": route["surface"],
        "market": route["market"],
        "market_family": route["market_family"],
        "prop_category": route.get("prop_category"),
        "feature_schema_version": feature_schema_version,
        "model_family": model_family,
        "model_version": model_version,
        "artifact_checksum": checksum,
        "calibrator_version": calibrator_version,
        "certification_id": certification_id,
        "certification_evidence_hash": evidence_hash,
    }

    receipt_candidates: list[Any] = []
    if ev is not None:
        if ev.canonical_action_receipt is not None:
            receipt_candidates.append(ev.canonical_action_receipt)
        if ev.action_receipt is not None:
            receipt_candidates.append(ev.action_receipt)
        receipt_candidates.extend(list(ev.action_receipts))

    valid_receipt_results = []
    receipt_results = []
    valid_receipt_attestation: ReadOnlySourceAttestation | None = None
    valid_terminal_attestation: ReadOnlySourceAttestation | None = None
    if receipt_candidates:
        for candidate in receipt_candidates:
            validated = _validate_action_receipt(candidate, context=context, evidence=ev)  # type: ignore[arg-type]
            receipt_results.append(validated)
            if validated["status"] == "PASS":
                valid_receipt_results.append(validated)
    if not receipt_candidates:
        g6_holds.append("CANONICAL_ACTION_RECEIPT_REQUIRED")
        terminal, terminal_conflicts, terminal_payload = (
            _terminal_source(ev, None) if ev is not None else ({}, [], None)
        )
        g6_fails.extend(terminal_conflicts)
        term_holds, term_fails, terminal_summary = _validate_terminal_result(
            terminal,
            receipt_prediction_id=None,
        )
        g6_holds.extend(term_holds)
        g6_fails.extend(term_fails)
        valid_terminal_attestation = _valid_terminal_source_attestation(
            ev,
            payload=terminal_payload,
            route_id=_text(route.get("route_id")),
        )
        if bool(terminal) and valid_terminal_attestation is None:
            g6_holds.append("TERMINAL_RESULT_SOURCE_VERIFICATION_REQUIRED")
        receipt_overall_status = "FAIL" if terminal_conflicts or term_fails else "HOLD"
        receipt_summary = None
        canonical_receipt_status = receipt_overall_status
    elif valid_receipt_results:
        chosen = valid_receipt_results[0]
        g6_holds.extend([])
        receipt_summary = chosen["summary"]
        terminal_summary = chosen["terminal"]
        valid_receipt_attestation = chosen.get("receipt_source_attestation")
        valid_terminal_attestation = chosen.get("terminal_source_attestation")
        canonical_receipt_status = "PASS"
        receipt_overall_status = "PASS"
        # Still expose blockers from non-matching extra receipts without
        # downgrading an exact matching receipt; they remain audit-visible.
        extra_blockers = _unique(
            blocker
            for result in receipt_results
            if result is not chosen
            for blocker in result.get("blockers", [])
        )
        if extra_blockers:
            receipt_summary = dict(receipt_summary)
            receipt_summary["other_receipt_blockers"] = extra_blockers
    else:
        g6_holds.extend(blocker for result in receipt_results for blocker in result.get("holds", []))
        g6_fails.extend(blocker for result in receipt_results for blocker in result.get("fails", []))
        g6_holds = _unique(g6_holds)
        g6_fails = _unique(g6_fails)
        if not g6_holds and not g6_fails:
            g6_holds.append("CANONICAL_ACTION_RECEIPT_REQUIRED")
        receipt_overall_status = "FAIL" if g6_fails else "HOLD"
        canonical_receipt_status = receipt_overall_status
        receipt_summary = None
        terminal_summary = receipt_results[0].get("terminal") if receipt_results else None
        if receipt_results:
            valid_receipt_attestation = receipt_results[0].get("receipt_source_attestation")
            valid_terminal_attestation = receipt_results[0].get("terminal_source_attestation")

    gates = [
        _gate(1, "FITTED_CANDIDATE", holds=g1_holds, fails=g1_fails),
        _gate(2, "CALIBRATION_EVIDENCE", holds=g2_holds, fails=g2_fails),
        _gate(3, "CERTIFICATION", holds=g3_holds, fails=g3_fails),
        _gate(4, "GOVERNED_PROMOTION", holds=g4_holds, fails=g4_fails),
        _gate(5, "PRODUCTION_REGISTRATION", holds=g5_holds, fails=g5_fails),
        _gate(6, "PRODUCTION_ACCEPTANCE", holds=g6_holds, fails=g6_fails),
    ]

    first_failing = next((gate for gate in gates if gate["status"] != "PASS"), None)
    all_pass = first_failing is None

    upstream_1_3_pass = all(gates[index]["status"] == "PASS" for index in (0, 1, 2))
    promotion_identity_conflict = any(
        code in {
            "PROMOTION_ARTIFACT_VERSION_MISMATCH",
            "PROMOTION_ARTIFACT_CHECKSUM_INVALID",
            "PROMOTION_ARTIFACT_CHECKSUM_MISMATCH",
            "PROMOTION_CERTIFICATION_ID_MISMATCH",
        }
        for code in gates[3]["blockers"]
    )
    promotion_eligible = bool(
        upstream_1_3_pass
        and not promotion_identity_conflict
        and not (ev and ev.promotion_blockers)
    )
    if promotion_eligible and gates[3]["status"] == "PASS":
        promotion_status = "PROMOTED"
    elif promotion_eligible:
        promotion_status = "ELIGIBLE_FOR_GOVERNED_PROMOTION"
    elif gates[3]["status"] == "FAIL" or promotion_identity_conflict:
        promotion_status = "IDENTITY_MISMATCH"
    elif not upstream_1_3_pass:
        promotion_status = "NOT_ELIGIBLE"
    else:
        promotion_status = "PROMOTION_BLOCKED"
    promotion_eligibility = {
        "eligible": promotion_eligible,
        "status": promotion_status,
        "requires_manual_governed_transition": True,
        "controller_approves": False,
        "controller_promotes": False,
        "blockers": list(gates[3]["blockers"]) if not promotion_eligible else [],
    }

    row = {
        "route_id": route["route_id"],
        "sport": route["sport"],
        "surface": route["surface"],
        "market": route["market"],
        "market_family": route["market_family"],
        "prop_category": route.get("prop_category"),
        "feature_schema_version": feature_schema_version,
        "declared_route": declared_route,
        "declared_lane_status": route.get("declared_lane_status"),
        "controlling_specialist": specialist,
        "model_family": model_family,
        "model_version": model_version,
        "model_artifact_version": model_version,
        "artifact_checksum": checksum if checksum_valid else checksum_raw,
        "calibrator_version": calibrator_version,
        "training_provenance": provenance_summary,
        "training_dataset_hash": provenance_summary.get("training_dataset_hash"),
        "training_code_sha": provenance_summary.get("training_code_sha"),
        "training_sample_n": training_n,
        "forward_validation_sample_n": forward_n,
        "forward_settled_n": settled_n,
        "calibration_status": calibration_status or None,
        "calibration_metrics": calibration_metrics,
        "lower_bound_reliability": calibration_metrics.get("lower_bound_reliability"),
        "lower_bound_reliability_margin": calibration_metrics.get("lower_bound_reliability_margin"),
        "calibration_policy": policy_summary,
        "calibration_cohort": ev.calibration_cohort if ev is not None else None,
        "calibration_method": ev.calibration_method if ev is not None else None,
        "leakage_status": leakage_result_status,
        "leakage_result": {
            "status": leakage_result_status,
            "leakage_free": ev.leakage_free if ev is not None else None,
            "raw_status": ev.leakage_status if ev is not None else None,
            "details": ev.leakage_result if ev is not None else None,
        },
        "chronology_status": chronology_result_status,
        "chronology_result": {
            "status": chronology_result_status,
            "chronology_valid": ev.chronology_valid if ev is not None else None,
            "raw_status": ev.chronology_status if ev is not None else None,
            "details": ev.chronology_result if ev is not None else None,
        },
        "replay_status": replay_status,
        "deterministic_replay_ready": ev.deterministic_replay_ready if ev is not None else None,
        "independent_review_status": review_effective_status,
        "independent_review_raw_status": raw_review_status or None,
        "independent_reviewer": reviewer,
        "independent_review": {
            "status": review_effective_status,
            "raw_status": raw_review_status or None,
            "reviewer": reviewer,
            "accepted_statuses": ["PASS", "HOLD", "FAIL"],
        },
        "certification_id": certification_id,
        "certification_evidence_hash": evidence_hash,
        "promotion_eligible": promotion_eligible,
        "promotion_eligibility": promotion_eligibility,
        "promoted": promoted,
        "active": active,
        "lifecycle_state": ev.lifecycle_state if ev is not None else None,
        "production_adapter_status": adapter_status,
        "production_adapter": {
            "model_adapter_registered": model_adapter,
            "calibrator_adapter_registered": calibrator_adapter,
            "runtime_model_version": runtime_model_version,
            "runtime_artifact_checksum": runtime_checksum if runtime_checksum_valid else runtime_checksum_raw,
            "runtime_calibrator_version": runtime_calibrator,
            "status": adapter_status,
        },
        "hydration_status": hydration_status,
        "hydration": {
            "registered": hydration_flag,
            "provider": hydration_provider,
            "status": hydration_status,
        },
        "canonical_action_receipt_status": canonical_receipt_status,
        "action_receipt_status": receipt_overall_status,
        "source_verification": {
            "registry": _attestation_summary(
                ev.registry_source_attestation if ev is not None else None
            ),
            "action_receipt": _attestation_summary(valid_receipt_attestation),
            "terminal_result": _attestation_summary(valid_terminal_attestation),
        },
        "action_receipt_details": {
            "receipt_count": len(receipt_candidates),
            "matched_receipt_count": len(valid_receipt_results),
            "status": canonical_receipt_status,
            "source_verified": bool(
                valid_receipt_attestation is not None
                and valid_terminal_attestation is not None
                and bool(valid_receipt_results)
            ),
            "blockers": _unique(
                blocker
                for result in receipt_results
                for blocker in result.get("blockers", [])
            )
            if not valid_receipt_results
            else [],
            "receipt": receipt_summary,
        },
        "terminal_result_status": (
            terminal_summary.get("terminal_label")
            if isinstance(terminal_summary, Mapping) and terminal_summary.get("terminal_label")
            else ("PASS" if canonical_receipt_status == "PASS" else "HOLD")
        ),
        "terminal_result": terminal_summary,
        "source_notes": list(ev.notes) if ev is not None else [],
        "gates": gates,
        "first_failing_gate": first_failing["gate_id"] if first_failing else None,
        "first_failing_gate_number": first_failing["gate_number"] if first_failing else None,
        "first_failing_gate_status": first_failing["status"] if first_failing else None,
        "first_failing_gate_blockers": list(first_failing["blockers"]) if first_failing else [],
        "next_missing_evidence": list(first_failing["next_evidence_required"]) if first_failing else [],
        "blockers": _unique(blocker for gate in gates for blocker in gate["blockers"]),
        "certified": all_pass,
        "certification_status": CERTIFIED_ROUTE if all_pass else NOT_CERTIFIED,
        "report_only": REPORT_ONLY,
        "controller_approves": False,
        "controller_promotes": False,
        "automatic_certification": AUTOMATIC_CERTIFICATION,
        "automatic_promotion": AUTOMATIC_PROMOTION,
        "probability_publishable": PROBABILITY_PUBLISHABLE,
        "terminal_authority": TERMINAL_AUTHORITY,
        "can_execute": CAN_EXECUTE,
    }
    return row


def assess_route(evidence: CertificationRouteEvidence | Mapping[str, Any]) -> dict[str, Any]:
    """Assess one exact route observation and return its readiness row."""
    normalized = (
        evidence
        if isinstance(evidence, CertificationRouteEvidence)
        else CertificationRouteEvidence.from_mapping(evidence)
    )
    if normalized.can_execute is not False:
        raise ValueError("execution authority forbidden in certification readiness evidence")
    route = _normalize_route_identity(
        sport=normalized.sport,
        surface=normalized.surface,
        market=normalized.market,
        prop_category=normalized.prop_category or normalized.stat_type,
    )
    return _assess_route(normalized, route)


def _build_readiness_report(
    observations: (
        Iterable[CertificationRouteEvidence | Mapping[str, Any]]
        | Mapping[Any, CertificationRouteEvidence | Mapping[str, Any]]
        | None
    ) = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build the complete read-only certification readiness report.

    Every declared sport x market x prop category appears exactly once. Extra
    observed routes are preserved explicitly as undeclared routes; they are never
    silently dropped or treated as declared authority.
    """
    captured = now or datetime.now(timezone.utc)
    if captured.tzinfo is None:
        captured = captured.replace(tzinfo=timezone.utc)
    captured = captured.astimezone(timezone.utc)

    descriptors = _inventory_descriptors()
    by_key = {_route_key(descriptor): descriptor for descriptor in descriptors}
    observed: dict[tuple[str, str, str, str | None], CertificationRouteEvidence] = {}

    items: list[tuple[Any, Any]] = []
    if observations is None:
        items = []
    elif isinstance(observations, Mapping):
        items = [(key, value) for key, value in observations.items()]
    else:
        items = [(None, value) for value in observations]

    for key, item in items:
        route, evidence = _normalize_observation(item, key=key)
        route_key = _route_key(route)
        if route_key in observed:
            raise ValueError(f"duplicate certification readiness route: {route_key}")
        observed[route_key] = evidence
        if route_key not in by_key:
            descriptor = dict(route)
            descriptor["declared_route"] = bool(route.get("declared_route"))
            by_key[route_key] = descriptor

    sport_order = {sport: index for index, sport in enumerate(EXPECTED_TEAM_EVENT_SPORTS)}
    extra_sport_order: dict[str, int] = {}

    def sort_key(item: tuple[tuple[str, str, str, str | None], Mapping[str, Any]]) -> tuple[Any, ...]:
        key, descriptor = item
        sport = key[0]
        if sport not in sport_order and sport not in extra_sport_order:
            extra_sport_order[sport] = len(sport_order) + len(extra_sport_order)
        sport_rank = sport_order.get(sport, extra_sport_order.get(sport, 10_000))
        surface_rank = 0 if key[1] == "TEAM_EVENT" else 1
        market_rank = (
            TEAM_EVENT_MARKETS.index(key[2]) if key[2] in TEAM_EVENT_MARKETS else 9
        )
        return (sport_rank, sport, surface_rank, market_rank, key[2], key[3] or "")

    rows: list[dict[str, Any]] = []
    for key, descriptor in sorted(by_key.items(), key=sort_key):
        row = _assess_route(observed.get(key), descriptor)
        rows.append(row)

    first_gate_counts = Counter(
        row["first_failing_gate"] or "ALL_SIX_GATES_PASS" for row in rows
    )
    certified_rows = [row for row in rows if row["certified"]]
    sports = list(dict.fromkeys([*EXPECTED_TEAM_EVENT_SPORTS, *[row["sport"] for row in rows]]))
    sport_summary: dict[str, dict[str, Any]] = {}
    for sport in sports:
        sport_rows = [row for row in rows if row["sport"] == sport]
        if not sport_rows:
            continue
        sport_summary[sport] = {
            "route_count": len(sport_rows),
            "team_event_market_n": sum(1 for row in sport_rows if row["surface"] == "TEAM_EVENT"),
            "prop_category_n": sum(1 for row in sport_rows if row["surface"] == "PROP"),
            "certified_route_n": sum(1 for row in sport_rows if row["certified"]),
            "first_failing_gate_counts": dict(
                sorted(
                    Counter(
                        row["first_failing_gate"] or "ALL_SIX_GATES_PASS"
                        for row in sport_rows
                    ).items()
                )
            ),
        }

    inventory_digest_payload = [
        {
            "route_id": row["route_id"],
            "sport": row["sport"],
            "surface": row["surface"],
            "market": row["market"],
            "prop_category": row["prop_category"],
        }
        for row in rows
    ]
    inventory_digest = sha256(
        json.dumps(inventory_digest_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return {
        "controller_version": CONTROLLER_VERSION,
        "schema_version": REPORT_SCHEMA_VERSION,
        "captured_at": captured.isoformat(),
        "report_only": REPORT_ONLY,
        "controller_approves": False,
        "controller_promotes": False,
        "automatic_certification": AUTOMATIC_CERTIFICATION,
        "automatic_promotion": AUTOMATIC_PROMOTION,
        "probability_publishable": PROBABILITY_PUBLISHABLE,
        "terminal_authority": TERMINAL_AUTHORITY,
        "can_execute": CAN_EXECUTE,
        "gate_definitions": [
            {"gate_number": number, "gate_id": gate_id}
            for number, gate_id in GATE_DEFINITIONS
        ],
        "sports_in_inventory": sports,
        "route_count": len(rows),
        "team_event_market_count": sum(1 for row in rows if row["surface"] == "TEAM_EVENT"),
        "prop_category_count": sum(1 for row in rows if row["surface"] == "PROP"),
        "certified_route_count": len(certified_rows),
        "certified_routes": [row["route_id"] for row in certified_rows],
        "first_failing_gate_counts": dict(sorted(first_gate_counts.items())),
        "status_counts": dict(sorted(Counter(row["certification_status"] for row in rows).items())),
        "sport_summary": sport_summary,
        "inventory_digest": inventory_digest,
        "routes": rows,
    }


def build_certification_readiness_report_from_source(
    source: Any,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build the readiness report using a read-only evidence source.

    Store failures stay fail-closed and are reported as a typed unavailable
    source, never silently converted into an empty receipt/terminal snapshot.
    """
    load = getattr(source, "load", None)
    if not callable(load):
        raise ValueError("read-only evidence source must provide a callable load()")
    source_id = _text(getattr(source, "source_id", None)) or "UNKNOWN_READ_ONLY_SOURCE"
    source_kind = _text(getattr(source, "source_kind", None)) or "READ_ONLY_SOURCE"
    try:
        loaded = load()
    except ProductionEvidenceSourceUnavailable as exc:
        report = _build_readiness_report([], now=now)
        report["evidence_source"] = {
            "source_id": source_id,
            "source_kind": source_kind,
            "status": "UNAVAILABLE",
            "read_only": True,
            "source_verified": False,
            "blockers": [f"PRODUCTION_EVIDENCE_SOURCE_UNAVAILABLE:{exc.table}"],
            "error": exc.as_dict(),
            "can_execute": False,
        }
        return report

    if not isinstance(loaded, ProductionEvidenceLoadResult):
        raise ValueError(
            "read-only evidence source load() must return ProductionEvidenceLoadResult"
        )
    report = _build_readiness_report(loaded.observations, now=now)
    evidence_source = dict(loaded.metadata)
    evidence_source.update(
        {
            "source_id": evidence_source.get("source_id") or source_id,
            "source_kind": evidence_source.get("source_kind") or source_kind,
            "status": "PASS",
            "read_only": True,
            "source_verified": True,
            "can_execute": False,
        }
    )
    report["evidence_source"] = evidence_source
    return report


def build_certification_readiness_report(
    observations: (
        Iterable[CertificationRouteEvidence | Mapping[str, Any]]
        | Mapping[Any, CertificationRouteEvidence | Mapping[str, Any]]
        | None
    ) = None,
    *,
    source: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build the complete read-only certification readiness report.

    Pass ``observations`` for gates 1-5 evidence or ``source`` for a read-only
    production evidence source. Raw observations alone cannot satisfy gate 6.
    """
    if source is not None:
        if observations is not None:
            raise ValueError("provide either observations or a read-only source, not both")
        return build_certification_readiness_report_from_source(source, now=now)
    return _build_readiness_report(observations, now=now)


# Short alias used by operator handoffs and CLI callers.
run_certification_readiness_controller = build_certification_readiness_report


def _load_observations(path: str) -> Any:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only V17 Certification Readiness Controller report"
    )
    evidence_group = parser.add_mutually_exclusive_group()
    evidence_group.add_argument("--evidence", help="JSON file with an observation list or mapping")
    evidence_group.add_argument(
        "--production-source",
        action="store_true",
        help=(
            "Read production registry entries, Action receipts, and terminal results "
            "with SELECT-only queries from a read-only Supabase client "
            "(env SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY; never writes)"
        ),
    )
    parser.add_argument("--output", help="Optional path to write the JSON report")
    args = parser.parse_args(argv)
    if args.production_source:
        from v17.certification_readiness_source import (
            ReadOnlyProductionEvidenceSource,
        )

        report = build_certification_readiness_report(
            source=ReadOnlyProductionEvidenceSource()
        )
    else:
        observations = _load_observations(args.evidence) if args.evidence else None
        report = build_certification_readiness_report(observations)
    payload = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if args.output:
        Path(args.output).write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
    return 0


__all__ = [
    "AUTOMATIC_CERTIFICATION",
    "AUTOMATIC_PROMOTION",
    "CAN_EXECUTE",
    "CERTIFIED_ROUTE",
    "CONTROLLER_VERSION",
    "CertificationRouteEvidence",
    "GATE_DEFINITIONS",
    "GATE_IDS",
    "NO_PROP_CATEGORY_PLACEHOLDER",
    "NOT_CERTIFIED",
    "PROBABILITY_PUBLISHABLE",
    "ProductionEvidenceLoadResult",
    "ProductionEvidenceSourceError",
    "ProductionEvidenceSourceUnavailable",
    "REPORT_ONLY",
    "REPORT_SCHEMA_VERSION",
    "TEAM_EVENT_MARKETS",
    "TERMINAL_AUTHORITY",
    "assess_route",
    "build_certification_readiness_report",
    "build_certification_readiness_report_from_source",
    "build_route_inventory",
    "run_certification_readiness_controller",
]


if __name__ == "__main__":
    raise SystemExit(main())
