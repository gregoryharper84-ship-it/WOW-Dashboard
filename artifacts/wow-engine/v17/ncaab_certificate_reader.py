"""Read the NCAAB certificate for the frozen forward forecast (#433).

``forward_capture_serving`` already returns the frozen candidate's stored
pregame forecast as an uncertified row. This module asks the shared immutable
registry (``wow_v17_active_team_event_certification``) whether that exact
artifact, lower-bound calibrator and input contract hold an independent
certificate, and records the answer on the row.

It only reads. It cannot create, infer or extend a certificate, it computes no
probability and it changes none. A valid certificate sets the specialist-owned
``model_probability_publishable``; ``probability_publishable`` and
``rank_eligible`` stay false, because audit, event governance and final refresh
belong to V17_TERMINAL_REDUCER. Every other answer keeps the research hold.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from v17.binary_candidate_lifecycle import IDENTITY_CALIBRATION_METHOD
from v17.fitted_team_event_certification import (
    FittedTeamEventCertification,
    TeamEventCertificationError,
    resolve_certification,
    validate_prediction_package,
)
from v17.forward_evidence import ForwardEvidenceBlocked, load_frozen_candidate
from v17.forward_evidence_adapters import NCAABResultFormAdapter
from v17.llp_governed_package_scoring import validate_governed_scoring_package
from v17.ncaab_served_interval import INTERVAL_RULE_ID, served_interval

CAN_EXECUTE = False
SPORT = LEAGUE_SCOPE = "NCAAB"
CONTROLLING_SPECIALIST = "NCAAB_GAME_WIN_PROBABILITY_EXPERT_V1"
# What a certificate must say it reviewed: the stored forward capture, served
# with the identity, chronology, staleness and bound checks of
# ``forward_capture_serving`` and the named interval rule. Change this when those
# served inputs change. V1 served the frozen bin's interval unchanged.
INPUT_CONTRACT_VERSION = f"NCAAB_IMMUTABLE_FORWARD_CAPTURE_V2+{INTERVAL_RULE_ID}"
CALIBRATION_METHOD = "SELECTED_SIDE_EMPIRICAL_WILSON_BINS_V1"
READY = "TEAM_EVENT_SPECIALIST_CERTIFICATION_READY"
NOT_CERTIFIED = "TEAM_EVENT_SPECIALIST_ARTIFACT_NOT_CERTIFIED"
HELD_CODE = "LLP_EVENT_GOVERNANCE_NOT_PROVEN"
HELD_LABEL = "MODEL_QUALIFIED_HOLD"
# The publication stages no NCAAB path runs yet (same blockers as the MLB hold).
REMAINING_GATES = (
    "LLP_PROBABILITY_CLAIM_AUDIT_NOT_PROVEN",
    "LLP_EVENT_DECISION_GOVERNOR_NOT_PROVEN",
    "V17_EVENT_LEDGER_LINK_NOT_PROVEN",
)
_LOGGER = logging.getLogger("wow.v17.ncaab_certificate")
# Only "no certificate" is reused, so a slate costs one lookup. A certificate is
# re-read for every row, so a revocation applies at once.
_NOT_CERTIFIED_TTL_SECONDS = 300.0
_LOCK = threading.Lock()
_not_certified_at: float | None = None


class _Refused(Exception):
    def __init__(self, code: str, blockers: Sequence[str] = (), **extra: Any):
        self.code, self.blockers, self.extra = code, tuple(blockers), extra
        super().__init__(code)


def reset_cache() -> None:
    global _not_certified_at
    with _LOCK:
        _not_certified_at = None


def _resolve(db: Any) -> FittedTeamEventCertification:
    global _not_certified_at
    with _LOCK:
        known = _not_certified_at
    if known is not None and time.monotonic() - known <= _NOT_CERTIFIED_TTL_SECONDS:
        raise _Refused(NOT_CERTIFIED)
    try:
        return resolve_certification(db, sport=SPORT, league_scope=LEAGUE_SCOPE)
    except TeamEventCertificationError as exc:
        if exc.code == NOT_CERTIFIED:
            with _LOCK:
                _not_certified_at = time.monotonic()
        raise _Refused(exc.code) from exc


def _verify_identity(receipt: FittedTeamEventCertification, registration: Mapping[str, Any],
                     candidate: Mapping[str, Any]) -> None:
    expected = {
        "sport": SPORT,
        "league_scope": LEAGUE_SCOPE,
        "controlling_specialist": CONTROLLING_SPECIALIST,
        "model_family": registration["model_family"],
        "model_version": registration["model_artifact_version"],
        "artifact_id": str(registration["candidate_id"]),
        "artifact_sha256": registration["artifact_checksum"],
        "feature_schema_version": candidate.get("feature_schema_version"),
        "input_contract_version": INPUT_CONTRACT_VERSION,
        "calibration_artifact_id": NCAABResultFormAdapter.bound_calibrator_id,
        "calibration_sha256": NCAABResultFormAdapter.bound_calibrator_sha256,
        "calibration_method": CALIBRATION_METHOD,
    }
    wrong = [field for field, value in expected.items() if getattr(receipt, field) != value]
    if wrong:
        raise _Refused("NCAAB_CERTIFICATE_IDENTITY_MISMATCH", certificate_mismatched_fields=wrong)


def _reviewed_upper_bound(probabilities: Mapping[str, float], lower: float, bins: Sequence[Mapping[str, Any]]) -> float:
    """The upper end of the reviewed interval that supplied the served lower bound."""
    try:
        _, reviewed_lower, upper = served_interval(probabilities, bins)
    except ForwardEvidenceBlocked as exc:
        raise _Refused("NCAAB_CERTIFIED_PACKAGE_INVALID", [exc.code]) from exc
    if reviewed_lower != lower:
        raise _Refused("NCAAB_CERTIFIED_PACKAGE_INVALID", ["CALIBRATED_BOUNDS_BIN_MISMATCH"])
    return upper


def _certified(db: Any, forecast: Mapping[str, Any], registration: Mapping[str, Any],
               bins: Sequence[Mapping[str, Any]], latest_material_update: Any, now: datetime) -> dict[str, Any]:
    receipt = _resolve(db)
    try:
        candidate = load_frozen_candidate(db, registration)
    except ForwardEvidenceBlocked as exc:
        raise _Refused(exc.code) from exc
    _verify_identity(receipt, registration, candidate)
    if datetime.fromisoformat(receipt.certified_at) > now:
        raise _Refused("NCAAB_CERTIFICATE_NOT_YET_EFFECTIVE")

    side = forecast["selected_outcome"]
    point, lower = forecast["selected_calibrated_probability"], forecast.get("selected_calibrated_lower_bound")
    if lower is None:
        # Serving withheld the bound: there is no reviewed interval to certify.
        raise _Refused("NCAAB_CERTIFIED_PACKAGE_INVALID", ["CALIBRATED_PROBABILITY_BOUNDS_INVALID"])
    upper = _reviewed_upper_bound({"HOME": forecast["calibrated_home_probability"],
                                   "AWAY": forecast["calibrated_away_probability"]}, lower, bins)
    point_method = str((candidate.get("calibrator_payload") or {}).get("method") or "")
    model_at = forecast["immutable_model_timestamp"]
    # Both shared validators run on one internal package. A stored probability
    # outside its reviewed interval stays held; the interval is never fitted here.
    package = {
        "candidate_id": forecast["candidate_id"], "sport": SPORT,
        "controlling_specialist": CONTROLLING_SPECIALIST, "model_version": forecast["model_version"],
        "artifact_id": receipt.artifact_id, "outcome_space": "BINARY_HOME_AWAY",
        "calibration_method": CALIBRATION_METHOD, "calibration_version": receipt.calibration_artifact_id,
        "independent_verification_status": receipt.independent_verification_status,
        "probability_package_valid": True, "can_execute": False,
        "raw_probability": point if point_method == IDENTITY_CALIBRATION_METHOD else None,
        "calibrated_probability": point,
        "lower_bound": lower, "calibrated_lower_bound": lower,
        "upper_bound": upper, "calibrated_upper_bound": upper,
        "model_timestamp": model_at, "immutable_model_timestamp": model_at,
        "source_snapshot_id": forecast["source_snapshot_id"], "source_snapshot_timestamp": model_at,
        "latest_material_update_timestamp": latest_material_update or model_at,
    }
    _, blockers = validate_prediction_package(package, receipt)
    audit = validate_governed_scoring_package(package)
    if blockers or not audit.scoring_allowed:
        raise _Refused("NCAAB_CERTIFIED_PACKAGE_INVALID", [*blockers, *audit.blockers])
    return {
        **forecast,
        "code": HELD_CODE,
        "model_status": HELD_CODE,
        "terminal_label": HELD_LABEL,
        "sporting_probability_status": "COMPLETED_HELD_DOWNSTREAM",
        "blockers": list(REMAINING_GATES),
        "certificate_status": READY,
        "certificate": receipt.as_dict(),
        "model_probability_publishable": True,
        "selected_calibrated_upper_bound": upper,
        f"calibrated_{side.lower()}_upper_bound": upper,
        "calibration_method": CALIBRATION_METHOD,
        "calibration_version": receipt.calibration_artifact_id,
        "point_probability_calibration_method": point_method,
        "source_snapshot_timestamp": model_at,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def apply_ncaab_certificate(
    db: Any, forecast: Mapping[str, Any], *, registration: Mapping[str, Any],
    bins: Sequence[Mapping[str, Any]], latest_material_update: Any = None, now: datetime | None = None,
) -> dict[str, Any]:
    """Return the forecast row with its certificate answer. Never raises."""
    try:
        return _certified(db, forecast, registration, bins, latest_material_update, now or datetime.now(timezone.utc))
    except _Refused as exc:
        refused = exc
    except Exception as exc:  # noqa: BLE001 - a reader defect must not hide the held forecast
        _LOGGER.warning("NCAAB_CERTIFICATE_READ_FAILED error_type=%s", type(exc).__name__)
        refused = _Refused("NCAAB_CERTIFICATE_READ_FAILED")
    row = {**forecast, "certificate_status": refused.code, **refused.extra}
    if refused.code != NOT_CERTIFIED:
        row["blockers"] = list(dict.fromkeys([*forecast["blockers"], refused.code, *refused.blockers]))
    return row


__all__ = ["CAN_EXECUTE", "INPUT_CONTRACT_VERSION", "REMAINING_GATES", "apply_ncaab_certificate", "reset_cache"]
