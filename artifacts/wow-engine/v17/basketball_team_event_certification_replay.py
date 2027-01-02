"""Evidence-only certification replay for NBA/WNBA team-event specialists.

This module reads the persisted fitted artifact, its bound calibrator and the
certification row, then emits a typed replay verdict.  A passing replay is
review evidence for an independent certifier; it is not a certification and
never promotes, activates, publishes, ranks, or executes anything.

The replay evaluates the *registered* pair: the exact artifact and calibrator
versions named by the single certification row.  Since 2026-11-24 the NBA
maintenance lane intentionally leaves that row alone while a SHADOW candidate is
registered (``FROZEN_FORWARD_CANDIDATE_SPORTS`` in
``basketball_specialist_pipeline``), so newer refits accumulate as inactive
challengers.  Those challengers are assessed separately and never substitute
for the registered pair; a registration that names no stored artifact is still
reported as missing rather than silently replaced by the newest fit.

Nothing in this module writes to the database.  ``run_*`` only selects from the
three basketball evidence tables and returns the report.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from math import isfinite
from typing import Any, Mapping, Sequence

from fastapi import FastAPI

from basketball_team_event_specialist import FEATURE_NAMES, FEATURE_SCHEMA_VERSION, MODEL_FAMILY
from github_actions_oidc import scout_route_auth_dependency
from nba_fit_corpus_window import fit_feature_schema_version
from v17.nba_fit_regime_identity import NBAFitRegimeIdentityError, strict_fit_regime_for_version
from v17.nba_team_event_certification_replay import _sha256_json
from v17.team_event_model_development_manifest import development_lane

CAN_EXECUTE = False
SUPPORTED_SPORTS = ("NBA", "WNBA")

ARTIFACT_TABLE = "wow_basketball_team_event_model_artifacts"
CALIBRATOR_TABLE = "wow_basketball_team_event_calibrators"
CERTIFICATION_TABLE = "wow_basketball_team_event_certification"
ARTIFACT_FORMAT = "WOW_BASKETBALL_LOGISTIC_JSON_V1"

REPLAY_REQUIRED_REASON = "CERTIFICATION_REPLAY_REQUIRED"
CERTIFIED = "CERTIFIED"
SHADOW = "SHADOW"
UNAVAILABLE = "UNAVAILABLE"

PASS = "CERTIFICATION_REPLAY_PASS"
BLOCKED = "CERTIFICATION_REPLAY_BLOCKED"
INDEPENDENT_REVIEW_REQUIRED = "INDEPENDENT_REVIEW_REQUIRED"
ALREADY_CERTIFIED = "ALREADY_CERTIFIED"
ARTIFACT_MISSING = "ARTIFACT_MISSING"
CALIBRATOR_MISSING = "CALIBRATOR_MISSING"
CERTIFICATION_ROW_MISSING = "CERTIFICATION_ROW_MISSING"
REGISTERED_ARTIFACT_MISSING = "REGISTERED_ARTIFACT_MISSING"
SPORT_UNSUPPORTED = "SPORT_UNSUPPORTED"
STATE_INCONSISTENT = "CERTIFICATION_STATE_INCONSISTENT"

NO_CHALLENGER = "NO_CHALLENGER"
CHALLENGER_EVIDENCE_COMPLETE = "CHALLENGER_EVIDENCE_COMPLETE"
CHALLENGER_EVIDENCE_INCOMPLETE = "CHALLENGER_EVIDENCE_INCOMPLETE"

_ARTIFACT_COLUMNS = (
    "artifact_id,sport,model_family,model_artifact_version,feature_schema_version,"
    "artifact_format,artifact_checksum,artifact_payload,training_row_count,"
    "train_start_date,train_end_date,holdout_row_count,holdout_brier,holdout_log_loss,"
    "holdout_accuracy,promoted,active,certified_at,created_at"
)
_CALIBRATOR_COLUMNS = (
    "calibrator_id,sport,calibrator_version,model_artifact_version,calibration_method,"
    "coefficients,calibration_row_count,brier,log_loss,ece,calibration_bias,"
    "promoted,active,created_at"
)
_CERTIFICATION_COLUMNS = (
    "sport,capability_status,reason_code,model_artifact_version,calibrator_version,"
    "corpus_rows,settled_rows,certification_notes,updated_at"
)


@dataclass(frozen=True)
class BasketballCertificationReplayResult:
    sport: str
    status: str
    blockers: tuple[str, ...]
    model_artifact_version: str | None = None
    artifact_id: str | None = None
    artifact_checksum: str | None = None
    calibrator_version: str | None = None
    certification_status: str | None = None
    reason_code: str | None = None
    training_rows: int | None = None
    holdout_rows: int | None = None
    holdout_brier: float | None = None
    promotion_state: str = "UNKNOWN"
    next_gate: str | None = None
    independent_review_bound: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "sport": self.sport,
            "status": self.status,
            "blockers": list(self.blockers),
            "model_artifact_version": self.model_artifact_version,
            "artifact_id": self.artifact_id,
            "artifact_checksum": self.artifact_checksum,
            "calibrator_version": self.calibrator_version,
            "certification_status": self.certification_status,
            "reason_code": self.reason_code,
            "training_rows": self.training_rows,
            "holdout_rows": self.holdout_rows,
            "holdout_brier": self.holdout_brier,
            "promotion_state": self.promotion_state,
            "next_gate": self.next_gate,
            "independent_review_bound": self.independent_review_bound,
            "automatic_certification": False,
            "automatic_promotion": False,
            "probability_publishable": False,
            "can_execute": False,
        }


def _text(value: Any) -> str:
    return str(value or "").strip()


def _hex64(value: Any) -> bool:
    text = _text(value).lower()
    return len(text) == 64 and all(ch in "0123456789abcdef" for ch in text)


def _positive_int(value: Any) -> bool:
    # bool is an int subclass and 3.5 must not truncate into a partition count.
    return type(value) is int and value > 0


def _number(value: Any, *, low: float | None = None, high: float | None = None) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        parsed = float(value)
    except OverflowError:
        return False
    if not isfinite(parsed):
        return False
    if low is not None and parsed < low:
        return False
    if high is not None and parsed > high:
        return False
    return True


def _iso_date(value: Any) -> date | None:
    text = _text(value)[:10]
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


_ARTIFACT_CHECKSUM_FIELDS = (
    "sport", "model_family", "model_artifact_version", "feature_schema_version",
    "feature_names", "intercept", "coefficients", "means", "scales",
)


def _artifact_payload_blocker(artifact: Mapping[str, Any]) -> str | None:
    payload = artifact.get("artifact_payload")
    if not isinstance(payload, Mapping) or any(k not in payload for k in _ARTIFACT_CHECKSUM_FIELDS):
        return "ARTIFACT_PAYLOAD_INVALID"
    if any(payload[k] != artifact.get(k) for k in _ARTIFACT_CHECKSUM_FIELDS[:4]):
        return "ARTIFACT_PAYLOAD_INVALID"
    names = payload["feature_names"]
    if not isinstance(names, (list, tuple)) or tuple(names) != FEATURE_NAMES:
        return "ARTIFACT_PAYLOAD_INVALID"
    if not _number(payload["intercept"]):
        return "ARTIFACT_PAYLOAD_INVALID"
    for name in ("coefficients", "means", "scales"):
        vector = payload[name]
        if not isinstance(vector, (list, tuple)) or len(vector) != len(FEATURE_NAMES):
            return "ARTIFACT_PAYLOAD_INVALID"
        if not all(_number(value) for value in vector):
            return "ARTIFACT_PAYLOAD_INVALID"
        if name == "scales" and any(value <= 0 for value in vector):
            return "ARTIFACT_PAYLOAD_INVALID"
    # Use the same score-payload fields and canonical JSON hashing as the
    # existing numerical NBA replay and the basketball artifact trainer.
    computed = _sha256_json({key: payload[key] for key in _ARTIFACT_CHECKSUM_FIELDS})
    if computed != _text(payload.get("artifact_checksum")).lower() or computed != _text(
        artifact.get("artifact_checksum")
    ).lower():
        return "ARTIFACT_CHECKSUM_MISMATCH"
    return None


def _expected_feature_schema(artifact: Mapping[str, Any]) -> str | None:
    """Exact feature schema named by the artifact's own NBA fit regime.

    WNBA always uses the cumulative schema. NBA legacy and W3STD versions also
    keep it; only a W3RESET version maps to the season-reset schema. None means
    the NBA version does not name exactly one known regime.
    """
    if _text(artifact.get("sport")).upper() != "NBA":
        return FEATURE_SCHEMA_VERSION
    try:
        regime = strict_fit_regime_for_version(artifact.get("model_artifact_version"))
    except NBAFitRegimeIdentityError:
        return None
    return fit_feature_schema_version(regime)


def _artifact_blockers(artifact: Mapping[str, Any]) -> list[str]:
    blockers: list[str] = []
    if _text(artifact.get("model_family")) != MODEL_FAMILY:
        blockers.append("ARTIFACT_MODEL_FAMILY_UNSUPPORTED")
    if not _text(artifact.get("model_artifact_version")):
        blockers.append("ARTIFACT_VERSION_MISSING")
    expected_schema = _expected_feature_schema(artifact)
    if expected_schema is None:
        blockers.append("ARTIFACT_FIT_REGIME_UNRECOGNISED")
    elif _text(artifact.get("feature_schema_version")) != expected_schema:
        blockers.append("ARTIFACT_FEATURE_SCHEMA_UNSUPPORTED")
    if _text(artifact.get("artifact_format")) != ARTIFACT_FORMAT:
        blockers.append("ARTIFACT_FORMAT_UNSUPPORTED")
    if not _hex64(artifact.get("artifact_checksum")):
        blockers.append("ARTIFACT_CHECKSUM_INVALID")
    payload_blocker = _artifact_payload_blocker(artifact)
    if payload_blocker:
        blockers.append(payload_blocker)
    if not (
        _positive_int(artifact.get("training_row_count"))
        and _positive_int(artifact.get("holdout_row_count"))
    ):
        blockers.append("ARTIFACT_PARTITIONS_INVALID")
    start = _iso_date(artifact.get("train_start_date"))
    end = _iso_date(artifact.get("train_end_date"))
    if start is None or end is None or start > end:
        blockers.append("ARTIFACT_TRAIN_WINDOW_INVALID")
    if not (
        _number(artifact.get("holdout_brier"), low=0.0, high=1.0)
        and _number(artifact.get("holdout_log_loss"), low=0.0, high=1.0)
        and _number(artifact.get("holdout_accuracy"), low=0.0, high=1.0)
    ):
        blockers.append("ARTIFACT_HOLDOUT_METRICS_INVALID")
    return blockers


def _calibrator_blockers(
    calibrator: Mapping[str, Any],
    artifact: Mapping[str, Any],
) -> list[str]:
    blockers: list[str] = []
    if not _text(calibrator.get("calibrator_version")):
        blockers.append("CALIBRATOR_VERSION_MISSING")
    if _text(calibrator.get("sport")).upper() != _text(artifact.get("sport")).upper():
        blockers.append("CALIBRATOR_SPORT_MISMATCH")
    if _text(calibrator.get("model_artifact_version")) != _text(
        artifact.get("model_artifact_version")
    ):
        blockers.append("CALIBRATOR_ARTIFACT_VERSION_MISMATCH")
    method = _text(calibrator.get("calibration_method")).upper()
    if not method or "BLOCKED" in method:
        blockers.append("CALIBRATOR_STATUS_BLOCKED")
    coefficients = calibrator.get("coefficients")
    if not isinstance(coefficients, Mapping) or not (
        _number(coefficients.get("a")) and _number(coefficients.get("b"))
    ):
        blockers.append("CALIBRATOR_COEFFICIENTS_INVALID")
    if not _positive_int(calibrator.get("calibration_row_count")):
        blockers.append("CALIBRATOR_ROW_COUNT_INVALID")
    if not (
        _number(calibrator.get("brier"), low=0.0, high=1.0)
        and _number(calibrator.get("log_loss"), low=0.0, high=1.0)
        and _number(calibrator.get("ece"), low=0.0, high=1.0)
        and _number(calibrator.get("calibration_bias"), low=-1.0, high=1.0)
    ):
        blockers.append("CALIBRATOR_METRICS_INVALID")
    return blockers


def _boundary_blockers(
    certification: Mapping[str, Any],
    artifact: Mapping[str, Any],
) -> list[str]:
    """Require the persisted calibration/holdout boundary to describe this fit.

    The pipeline's own guard rejects overlapping calibration and holdout date
    groups.  These checks verify the persisted notes still prove that boundary
    for the exact artifact being replayed, rather than trusting a prior run.
    """
    blockers: list[str] = []
    notes = certification.get("certification_notes")
    if not isinstance(notes, Mapping):
        return ["CALIBRATION_HOLDOUT_BOUNDARY_UNVERIFIED"]

    train_end = _iso_date(artifact.get("train_end_date"))
    cutoff = _iso_date(notes.get("calibration_training_cutoff"))
    if cutoff is None or train_end is None or cutoff != train_end:
        blockers.append("CALIBRATION_HOLDOUT_BOUNDARY_UNVERIFIED")

    training_rows = artifact.get("training_row_count")
    if not (
        _positive_int(notes.get("calibration_training_rows"))
        and type(training_rows) is int
        and notes["calibration_training_rows"] == training_rows
    ):
        blockers.append("CALIBRATION_HOLDOUT_BOUNDARY_UNVERIFIED")

    if (
        type(notes.get("calibration_holdout_overlap_rows")) is not int
        or notes["calibration_holdout_overlap_rows"] != 0
    ):
        blockers.append("CALIBRATION_HOLDOUT_BOUNDARY_UNVERIFIED")

    evidence = notes.get("untouched_holdout_evidence")
    holdout_rows = artifact.get("holdout_row_count")
    if not isinstance(evidence, Mapping):
        blockers.append("CALIBRATION_HOLDOUT_BOUNDARY_UNVERIFIED")
    else:
        if not (
            _positive_int(evidence.get("holdout_rows"))
            and type(holdout_rows) is int
            and evidence["holdout_rows"] == holdout_rows
        ):
            blockers.append("CALIBRATION_HOLDOUT_BOUNDARY_UNVERIFIED")
        holdout_start = _iso_date(evidence.get("holdout_start_date"))
        holdout_end = _iso_date(evidence.get("holdout_end_date"))
        if (
            holdout_start is None
            or holdout_end is None
            or train_end is None
            or holdout_start <= train_end
            or holdout_end < holdout_start
        ):
            blockers.append("CALIBRATION_HOLDOUT_BOUNDARY_UNVERIFIED")
    return list(dict.fromkeys(blockers))


def _binding_blockers(
    certification: Mapping[str, Any],
    artifact: Mapping[str, Any],
    calibrator: Mapping[str, Any],
) -> list[str]:
    blockers: list[str] = []
    if _text(certification.get("model_artifact_version")) != _text(
        artifact.get("model_artifact_version")
    ):
        blockers.append("CERTIFICATION_ARTIFACT_BINDING_STALE")
    if _text(certification.get("calibrator_version")) != _text(
        calibrator.get("calibrator_version")
    ):
        blockers.append("CERTIFICATION_CALIBRATOR_BINDING_STALE")

    status = _text(certification.get("capability_status")).upper()
    if status == CERTIFIED:
        if (
            artifact.get("promoted") is not True
            or artifact.get("active") is not True
            or not artifact.get("certified_at")
            or calibrator.get("promoted") is not True
            or calibrator.get("active") is not True
            or not certification.get("model_artifact_version")
        ):
            blockers.append("CERTIFICATION_STATE_INCONSISTENT")
    elif status == SHADOW:
        if _text(certification.get("reason_code")).upper() != REPLAY_REQUIRED_REASON:
            blockers.append("CERTIFICATION_REASON_UNEXPECTED")
        if (
            artifact.get("promoted") is not False
            or artifact.get("active") is not False
            or artifact.get("certified_at") is not None
            or calibrator.get("promoted") is not False
            or calibrator.get("active") is not False
        ):
            blockers.append("CERTIFICATION_PREMATURE_PROMOTION")
    elif status == UNAVAILABLE:
        blockers.append("CERTIFICATION_STATE_STALE")
    else:
        blockers.append("CERTIFICATION_STATUS_UNRECOGNIZED")

    settled_rows = certification.get("settled_rows")
    training_rows = artifact.get("training_row_count")
    holdout_rows = artifact.get("holdout_row_count")
    if (
        not _positive_int(settled_rows)
        or type(training_rows) is not int
        or type(holdout_rows) is not int
        or settled_rows < training_rows + holdout_rows
    ):
        blockers.append("CERTIFICATION_CORPUS_ROWS_INVALID")
    return blockers


def _receipt_bound(
    sport: str,
    artifact: Mapping[str, Any],
    calibrator: Mapping[str, Any],
    receipts: Sequence[Mapping[str, Any]],
) -> bool:
    for row in receipts:
        if not isinstance(row, Mapping):
            continue
        if _text(row.get("sport")).upper() != sport:
            continue
        if _text(row.get("model_artifact_version")) != _text(
            artifact.get("model_artifact_version")
        ):
            continue
        if _text(row.get("artifact_checksum")).lower() != _text(
            artifact.get("artifact_checksum")
        ).lower():
            continue
        if _text(row.get("calibrator_version")) != _text(
            calibrator.get("calibrator_version")
        ):
            continue
        if _text(row.get("independent_review_status")).upper() != "PASS":
            continue
        if _text(row.get("replay_status")).upper() != "PASS":
            continue
        return True
    return False


def _promotion_state(
    artifact: Mapping[str, Any],
    calibrator: Mapping[str, Any],
    certification_status: str,
) -> str:
    artifact_flags = (
        artifact.get("promoted"),
        artifact.get("active"),
        artifact.get("certified_at"),
    )
    calibrator_flags = (calibrator.get("promoted"), calibrator.get("active"))
    if not any(artifact_flags) and not any(calibrator_flags):
        return "INERT"
    if (
        certification_status == CERTIFIED
        and artifact.get("promoted") is True
        and artifact.get("active") is True
        and artifact.get("certified_at")
        and calibrator.get("promoted") is True
        and calibrator.get("active") is True
    ):
        return "CERTIFIED_ACTIVE"
    return "INCONSISTENT"


def _result(
    sport: str,
    status: str,
    blockers: Sequence[str],
    *,
    artifact: Mapping[str, Any] | None = None,
    calibrator: Mapping[str, Any] | None = None,
    certification: Mapping[str, Any] | None = None,
    independent_review_bound: bool = False,
) -> BasketballCertificationReplayResult:
    artifact = artifact if isinstance(artifact, Mapping) else {}
    calibrator = calibrator if isinstance(calibrator, Mapping) else {}
    certification = certification if isinstance(certification, Mapping) else {}
    lane = development_lane(sport)
    training_rows = artifact.get("training_row_count")
    holdout_rows = artifact.get("holdout_row_count")
    holdout_brier = artifact.get("holdout_brier")
    return BasketballCertificationReplayResult(
        sport=sport,
        status=status,
        blockers=tuple(dict.fromkeys(blockers)),
        model_artifact_version=_text(artifact.get("model_artifact_version")) or None,
        artifact_id=_text(artifact.get("artifact_id")) or None,
        artifact_checksum=_text(artifact.get("artifact_checksum")) or None,
        calibrator_version=_text(calibrator.get("calibrator_version")) or None,
        certification_status=(
            _text(certification.get("capability_status")).upper() or None
        ),
        reason_code=_text(certification.get("reason_code")) or None,
        training_rows=training_rows if type(training_rows) is int else None,
        holdout_rows=holdout_rows if type(holdout_rows) is int else None,
        holdout_brier=(
            float(holdout_brier) if _number(holdout_brier) else None
        ),
        promotion_state=_promotion_state(
            artifact,
            calibrator,
            _text(certification.get("capability_status")).upper(),
        ),
        next_gate=lane.next_gate if lane is not None else None,
        independent_review_bound=independent_review_bound,
    )


def assess_basketball_lane(
    sport: str,
    artifact: Mapping[str, Any] | None,
    calibrator: Mapping[str, Any] | None,
    certification: Mapping[str, Any] | None,
    *,
    certification_evidence_receipts: Sequence[Mapping[str, Any]] | None = None,
) -> BasketballCertificationReplayResult:
    """Assess one NBA or WNBA team-event lane without writing or promoting."""
    normalized = _text(sport).upper()
    if normalized not in SUPPORTED_SPORTS:
        return _result(
            normalized or "UNKNOWN",
            SPORT_UNSUPPORTED,
            ("BASKETBALL_REPLAY_SPORT_UNSUPPORTED",),
        )
    if not isinstance(artifact, Mapping):
        return _result(normalized, ARTIFACT_MISSING, ("FITTED_ARTIFACT_MISSING",))

    artifact_blockers = _artifact_blockers(artifact)
    if not isinstance(certification, Mapping):
        return _result(
            normalized,
            CERTIFICATION_ROW_MISSING,
            [*artifact_blockers, "BASKETBALL_CERTIFICATION_ROW_MISSING"],
            artifact=artifact,
        )
    if not isinstance(calibrator, Mapping):
        return _result(
            normalized,
            CALIBRATOR_MISSING,
            [*artifact_blockers, "FITTED_CALIBRATOR_MISSING"],
            artifact=artifact,
            certification=certification,
        )

    blockers = [
        *artifact_blockers,
        *_calibrator_blockers(calibrator, artifact),
        *_binding_blockers(certification, artifact, calibrator),
        *_boundary_blockers(certification, artifact),
    ]
    certification_status = _text(certification.get("capability_status")).upper()

    if certification_status == CERTIFIED:
        if blockers:
            return _result(
                normalized,
                STATE_INCONSISTENT,
                blockers,
                artifact=artifact,
                calibrator=calibrator,
                certification=certification,
            )
        return _result(
            normalized,
            ALREADY_CERTIFIED,
            (),
            artifact=artifact,
            calibrator=calibrator,
            certification=certification,
        )

    if blockers:
        return _result(
            normalized,
            BLOCKED,
            blockers,
            artifact=artifact,
            calibrator=calibrator,
            certification=certification,
        )

    bound = _receipt_bound(
        normalized,
        artifact,
        calibrator,
        list(certification_evidence_receipts or ()),
    )
    if not bound:
        return _result(
            normalized,
            INDEPENDENT_REVIEW_REQUIRED,
            ("INDEPENDENT_CERTIFICATION_REVIEW_REQUIRED",),
            artifact=artifact,
            calibrator=calibrator,
            certification=certification,
        )
    return _result(
        normalized,
        PASS,
        (),
        artifact=artifact,
        calibrator=calibrator,
        certification=certification,
        independent_review_bound=True,
    )


def _latest_artifact(
    rows: Sequence[Mapping[str, Any]],
    sport: str,
) -> Mapping[str, Any] | None:
    candidates = [
        row
        for row in rows
        if isinstance(row, Mapping) and _text(row.get("sport")).upper() == sport
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda row: _text(row.get("created_at")))


def _bound_calibrator(
    rows: Sequence[Mapping[str, Any]],
    sport: str,
    model_artifact_version: str,
) -> Mapping[str, Any] | None:
    candidates = [
        row
        for row in rows
        if isinstance(row, Mapping)
        and _text(row.get("sport")).upper() == sport
        and _text(row.get("model_artifact_version")) == model_artifact_version
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda row: _text(row.get("created_at")))


def _registered_calibrator(
    rows: Sequence[Mapping[str, Any]],
    sport: str,
    model_version: str,
    calibration_version: str,
) -> Mapping[str, Any] | None:
    if not calibration_version:
        return None
    candidates = [
        row for row in rows
        if isinstance(row, Mapping)
        and _text(row.get("sport")).upper() == sport
        and _text(row.get("model_artifact_version")) == model_version
        and _text(row.get("calibrator_version")) == calibration_version
    ]
    return candidates[0] if len(candidates) == 1 else None


def _latest_certification(
    rows: Sequence[Mapping[str, Any]],
    sport: str,
) -> Mapping[str, Any] | None:
    candidates = [
        row
        for row in rows
        if isinstance(row, Mapping) and _text(row.get("sport")).upper() == sport
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda row: _text(row.get("updated_at")))


def _registered_version(certification: Mapping[str, Any] | None) -> str:
    """Return the exact artifact version the certification row registers."""
    if not isinstance(certification, Mapping):
        return ""
    return _text(certification.get("model_artifact_version"))


def _artifact_by_version(
    rows: Sequence[Mapping[str, Any]],
    sport: str,
    model_artifact_version: str,
) -> Mapping[str, Any] | None:
    """Select the registered artifact version, never the newest fit."""
    candidates = [
        row
        for row in rows
        if isinstance(row, Mapping)
        and _text(row.get("sport")).upper() == sport
        and _text(row.get("model_artifact_version")) == model_artifact_version
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda row: _text(row.get("created_at")))


def _challenger_block(
    sport: str,
    artifacts: Sequence[Mapping[str, Any]],
    calibrators: Sequence[Mapping[str, Any]],
    registered_version: str,
) -> dict[str, Any]:
    """Assess the newest unregistered refit without touching the registration.

    A frozen NBA candidate leaves newer refits as inactive challengers.  They
    are model-development evidence only: this block never substitutes for the
    registered pair, changes the lane verdict, or authorizes promotion.
    """
    candidates = [
        row
        for row in artifacts
        if isinstance(row, Mapping)
        and _text(row.get("sport")).upper() == sport
        and _text(row.get("model_artifact_version")) != registered_version
    ]
    if not registered_version or not candidates:
        return {
            "status": NO_CHALLENGER,
            "model_artifact_version": None,
            "calibrator_version": None,
            "blockers": [],
            "registered": False,
            "evaluated_separately": True,
            "automatic_promotion": False,
            "probability_publishable": False,
            "can_execute": False,
        }

    challenger = max(candidates, key=lambda row: _text(row.get("created_at")))
    version = _text(challenger.get("model_artifact_version"))
    calibrator = _bound_calibrator(calibrators, sport, version)
    blockers = _artifact_blockers(challenger)
    if calibrator is None:
        blockers.append("FITTED_CALIBRATOR_MISSING")
    else:
        blockers.extend(_calibrator_blockers(calibrator, challenger))
    blockers = list(dict.fromkeys(blockers))
    return {
        "status": (
            CHALLENGER_EVIDENCE_INCOMPLETE if blockers else CHALLENGER_EVIDENCE_COMPLETE
        ),
        "model_artifact_version": version or None,
        "artifact_checksum": _text(challenger.get("artifact_checksum")) or None,
        "calibrator_version": (
            _text(calibrator.get("calibrator_version")) if calibrator else None
        ),
        "created_at": _text(challenger.get("created_at")) or None,
        "blockers": blockers,
        "registered": False,
        "evaluated_separately": True,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def build_basketball_certification_report(
    artifacts: Sequence[Mapping[str, Any]],
    calibrators: Sequence[Mapping[str, Any]],
    certifications: Sequence[Mapping[str, Any]],
    *,
    certification_evidence_receipts: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    receipts = list(certification_evidence_receipts or ())
    lanes: list[dict[str, Any]] = []
    for sport in SUPPORTED_SPORTS:
        certification = _latest_certification(certifications, sport)
        registered_version = _registered_version(certification)
        if registered_version:
            # The registration row owns the lane: replay exactly what it names.
            artifact = _artifact_by_version(artifacts, sport, registered_version)
            calibrator = _registered_calibrator(
                calibrators, sport, registered_version,
                _text(certification.get("calibrator_version")),
            )
        else:
            artifact = _latest_artifact(artifacts, sport)
            calibrator = (
                _bound_calibrator(
                    calibrators,
                    sport,
                    _text(artifact.get("model_artifact_version")),
                )
                if artifact is not None
                else None
            )

        if registered_version and artifact is None:
            lane = _result(
                sport,
                REGISTERED_ARTIFACT_MISSING,
                ("REGISTERED_ARTIFACT_NOT_FOUND",),
                certification=certification,
            ).as_dict()
        else:
            lane = assess_basketball_lane(
                sport,
                artifact,
                calibrator,
                certification,
                certification_evidence_receipts=receipts,
            ).as_dict()
        lane["registered_model_artifact_version"] = registered_version or None
        lane["challenger"] = _challenger_block(
            sport, artifacts, calibrators, registered_version
        )
        lanes.append(lane)

    return {
        "status": "BASKETBALL_CERTIFICATION_REPLAY_COMPLETE",
        "sports": lanes,
        "summary": {
            "sports": len(lanes),
            "artifacts_present": sum(
                lane["model_artifact_version"] is not None for lane in lanes
            ),
            "calibrators_bound": sum(
                lane["calibrator_version"] is not None for lane in lanes
            ),
            "registered_bindings": sum(
                lane["registered_model_artifact_version"] is not None for lane in lanes
            ),
            "registered_artifact_missing": sum(
                lane["status"] == REGISTERED_ARTIFACT_MISSING for lane in lanes
            ),
            "challengers_unregistered": sum(
                lane["challenger"]["status"]
                in {CHALLENGER_EVIDENCE_COMPLETE, CHALLENGER_EVIDENCE_INCOMPLETE}
                for lane in lanes
            ),
            "replay_pass": sum(lane["status"] == PASS for lane in lanes),
            "independent_review_required": sum(
                lane["status"] == INDEPENDENT_REVIEW_REQUIRED for lane in lanes
            ),
            "already_certified": sum(
                lane["status"] == ALREADY_CERTIFIED for lane in lanes
            ),
            "blocked": sum(
                lane["status"] not in {PASS, INDEPENDENT_REVIEW_REQUIRED, ALREADY_CERTIFIED}
                for lane in lanes
            ),
        },
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "can_execute": False,
    }


def _rows(result: Any) -> list[Mapping[str, Any]]:
    data = getattr(result, "data", None)
    return list(data) if isinstance(data, list) else []


def run_basketball_certification_replay(db: Any) -> dict[str, Any]:
    """Read the three basketball evidence tables and return the replay report."""
    artifacts = _rows(
        db.table(ARTIFACT_TABLE)
        .select(_ARTIFACT_COLUMNS)
        .order("created_at", desc=True)
        .limit(200)
        .execute()
    )
    calibrators = _rows(
        db.table(CALIBRATOR_TABLE)
        .select(_CALIBRATOR_COLUMNS)
        .order("created_at", desc=True)
        .limit(400)
        .execute()
    )
    certifications = _rows(
        db.table(CERTIFICATION_TABLE)
        .select(_CERTIFICATION_COLUMNS)
        .order("updated_at", desc=True)
        .limit(10)
        .execute()
    )
    # Look up frozen registry identities independently of the recent
    # challenger windows. Never backfill an absent exact row from that window.
    for sport in SUPPORTED_SPORTS:
        certification = _latest_certification(certifications, sport)
        version = _registered_version(certification)
        if not version:
            continue
        cal_version = _text(certification.get("calibrator_version"))
        artifacts = [
            row for row in artifacts
            if not (
                isinstance(row, Mapping) and _text(row.get("sport")).upper() == sport
                and _text(row.get("model_artifact_version")) == version
            )
        ]
        exact_artifacts = _rows(
            db.table(ARTIFACT_TABLE).select(_ARTIFACT_COLUMNS)
            .eq("sport", sport).eq("model_artifact_version", version).limit(2).execute()
        )
        if len(exact_artifacts) == 1:
            artifacts.extend(exact_artifacts)
        if not cal_version:
            continue
        calibrators = [
            row for row in calibrators
            if not (
                isinstance(row, Mapping) and _text(row.get("sport")).upper() == sport
                and _text(row.get("calibrator_version")) == cal_version
            )
        ]
        exact_calibrators = _rows(
            db.table(CALIBRATOR_TABLE).select(_CALIBRATOR_COLUMNS)
            .eq("sport", sport).eq("calibrator_version", cal_version)
            .eq("model_artifact_version", version).limit(2).execute()
        )
        if len(exact_calibrators) == 1:
            calibrators.extend(exact_calibrators)
    return build_basketball_certification_report(artifacts, calibrators, certifications)


def install_basketball_team_event_certification_replay_route(
    app: FastAPI,
    *,
    auth_dependency: Any,
    db_client_fn: Any,
) -> None:
    path = "/internal/v17/basketball-team-event-certification-replay"
    if any(getattr(route, "path", None) == path for route in app.router.routes):
        return

    @app.post(
        path,
        dependencies=[scout_route_auth_dependency(auth_dependency)],
        operation_id="runWowV17BasketballTeamEventCertificationReplay",
    )
    def replay() -> dict[str, Any]:
        return run_basketball_certification_replay(db_client_fn())


__all__ = [
    "ALREADY_CERTIFIED",
    "ARTIFACT_MISSING",
    "BLOCKED",
    "CAN_EXECUTE",
    "CERTIFICATION_ROW_MISSING",
    "CALIBRATOR_MISSING",
    "CHALLENGER_EVIDENCE_COMPLETE",
    "CHALLENGER_EVIDENCE_INCOMPLETE",
    "INDEPENDENT_REVIEW_REQUIRED",
    "NO_CHALLENGER",
    "PASS",
    "REGISTERED_ARTIFACT_MISSING",
    "SPORT_UNSUPPORTED",
    "SUPPORTED_SPORTS",
    "STATE_INCONSISTENT",
    "BasketballCertificationReplayResult",
    "assess_basketball_lane",
    "build_basketball_certification_report",
    "install_basketball_team_event_certification_replay_route",
    "run_basketball_certification_replay",
]
