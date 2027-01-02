"""Cross-sport read-only certification binding & publication consistency audit.

Detects drift between:
  (a) latest fitted artifact, certification-bound artifact, runtime-active/promoted
      artifact, and bound calibrator identities; and
  (b) persisted prediction rows marked publishable (``model_probability_publishable``
      or ``probability_publishable``) whose joined artifact is not
      ``probability_publishable=true`` (or is missing).

Governance invariants:
  - ``can_execute = False`` always
  - ``automatic_promotion = False`` always
  - ``read_only = True`` always (never mutates artifacts, certifications, or rows)
  - Strictest-wins: any binding or publication contradiction yields a typed blocker.
  - ``NEWER_UNCERTIFIED_CANDIDATE`` is informational (replay required) and is not a
    failure of an otherwise valid certified/registered pair.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

CAN_EXECUTE = False
AUTOMATIC_PROMOTION = False
READ_ONLY = True

DEFAULT_AUDIT_SPORTS: tuple[str, ...] = (
    "NFL",
    "NBA",
    "WNBA",
    "NHL",
    "NCAAF",
    "NCAAB",
    "MLB",
    "SOCCER",
)

# Typed binding states
BINDING_CURRENT = "BINDING_CURRENT"
NEWER_UNCERTIFIED_CANDIDATE = "NEWER_UNCERTIFIED_CANDIDATE"
CERTIFICATION_BOUND_ARTIFACT_MISSING = "CERTIFICATION_BOUND_ARTIFACT_MISSING"
CALIBRATOR_BINDING_MISMATCH = "CALIBRATOR_BINDING_MISMATCH"
RUNTIME_ARTIFACT_NOT_CERTIFIED = "RUNTIME_ARTIFACT_NOT_CERTIFIED"
AMBIGUOUS_CHAMPION = "AMBIGUOUS_CHAMPION"
NO_CERTIFICATION_ROW = "NO_CERTIFICATION_ROW"

# Typed row-vs-artifact publication contradiction blocker
ROW_PUBLISHABLE_ARTIFACT_NOT_PUBLISHABLE = "ROW_PUBLISHABLE_ARTIFACT_NOT_PUBLISHABLE"

# Overall consistency statuses
CONSISTENT = "CONSISTENT"
INFORMATIONAL_DRIFT = "INFORMATIONAL_DRIFT"
BLOCKED = "BLOCKED"

DEFAULT_MAX_SAMPLE_IDS = 10

# Real Supabase table/column provenance map (read-only SELECTs only)
SPORT_TABLE_MAP: dict[str, dict[str, str | None]] = {
    "NFL": {
        "artifact_table": "wow_nfl_event_fitted_model_artifacts",
        "calibrator_table": None,
        "certification_table": "wow_team_event_specialist_certifications",
        "prediction_table": "wow_nfl_event_predictions",
        "prediction_publishable_col": "model_probability_publishable",
        "prediction_artifact_col": "model_artifact_id",
        "prediction_id_col": "event_prediction_id",
    },
    "NBA": {
        "artifact_table": "wow_basketball_team_event_model_artifacts",
        "calibrator_table": "wow_basketball_team_event_calibrators",
        "certification_table": "wow_basketball_team_event_certification",
        "prediction_table": None,
        "prediction_publishable_col": None,
        "prediction_artifact_col": None,
        "prediction_id_col": None,
    },
    "WNBA": {
        "artifact_table": "wow_basketball_team_event_model_artifacts",
        "calibrator_table": "wow_basketball_team_event_calibrators",
        "certification_table": "wow_basketball_team_event_certification",
        "prediction_table": None,
        "prediction_publishable_col": None,
        "prediction_artifact_col": None,
        "prediction_id_col": None,
    },
    "MLB": {
        "artifact_table": "wow_mlb_event_fitted_model_artifacts",
        "calibrator_table": None,
        "certification_table": "wow_team_event_specialist_certifications",
        "prediction_table": "wow_event_predictions",
        "prediction_publishable_col": "probability_publishable",
        "prediction_artifact_col": "model_artifact_id",
        "prediction_id_col": "event_prediction_id",
    },
    "NCAAF": {
        "artifact_table": "wow_ncaaf_fitted_model_artifacts",
        "calibrator_table": "wow_ncaaf_calibrator_artifacts",
        "certification_table": "wow_team_event_specialist_certifications",
        "prediction_table": None,
        "prediction_publishable_col": None,
        "prediction_artifact_col": None,
        "prediction_id_col": None,
    },
    "NHL": {
        "artifact_table": None,
        "calibrator_table": None,
        "certification_table": "wow_team_event_specialist_certifications",
        "prediction_table": None,
        "prediction_publishable_col": None,
        "prediction_artifact_col": None,
        "prediction_id_col": None,
    },
    "NCAAB": {
        "artifact_table": None,
        "calibrator_table": None,
        "certification_table": "wow_team_event_specialist_certifications",
        "prediction_table": None,
        "prediction_publishable_col": None,
        "prediction_artifact_col": None,
        "prediction_id_col": None,
    },
    "SOCCER": {
        "artifact_table": None,
        "calibrator_table": None,
        "certification_table": "wow_team_event_specialist_certifications",
        "prediction_table": None,
        "prediction_publishable_col": None,
        "prediction_artifact_col": None,
        "prediction_id_col": None,
    },
}


def _norm_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _norm_sport(value: str) -> str:
    return str(value).strip().upper()


@dataclass(frozen=True)
class FittedArtifactRecord:
    artifact_id: str
    sport: str
    model_artifact_version: str | None = None
    active: bool = False
    promoted: bool = False
    lifecycle_state: str | None = None
    probability_publishable: bool = False
    calibrator_id: str | None = None
    calibrator_version: str | None = None
    certification_id: str | None = None
    created_at: str | None = None


@dataclass(frozen=True)
class CalibratorRecord:
    calibrator_id: str
    sport: str
    calibrator_version: str | None = None
    model_artifact_version: str | None = None
    artifact_id: str | None = None
    active: bool = False
    promoted: bool = False
    created_at: str | None = None


@dataclass(frozen=True)
class CertificationBindingRecord:
    sport: str
    certification_id: str | None = None
    artifact_id: str | None = None
    model_artifact_version: str | None = None
    calibrator_id: str | None = None
    calibrator_version: str | None = None
    capability_status: str | None = None
    reason_code: str | None = None
    certification_status: str | None = None
    probability_publishable: bool = False


@dataclass(frozen=True)
class PredictionPublishabilityRecord:
    prediction_id: str
    sport: str
    model_artifact_id: str | None
    row_probability_publishable: bool
    calibration_health_status: str | None = None


@dataclass(frozen=True)
class SportBindingSnapshot:
    sport: str
    artifacts: tuple[FittedArtifactRecord, ...] = ()
    calibrators: tuple[CalibratorRecord, ...] = ()
    certification: CertificationBindingRecord | None = None
    predictions: tuple[PredictionPublishabilityRecord, ...] = ()
    # MLB rows carry the frozen spec id as model_artifact_id; a spec whose latest
    # wow_mlb_publication_ratification decision is RATIFIED is publication authority.
    ratified_publication_ids: frozenset[str] = frozenset()


@dataclass(frozen=True)
class PublicationContradictionSummary:
    blocker_code: str | None
    contradiction_row_count: int
    affected_artifact_ids: tuple[str, ...]
    sample_prediction_ids: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "blocker_code": self.blocker_code,
            "contradiction_row_count": self.contradiction_row_count,
            "affected_artifact_ids": list(self.affected_artifact_ids),
            "sample_prediction_ids": list(self.sample_prediction_ids),
        }


@dataclass(frozen=True)
class SportBindingAuditResult:
    sport: str
    consistency_status: str
    binding_state: str
    blockers: tuple[str, ...]
    informational_notices: tuple[str, ...]
    latest_fitted_artifact_id: str | None
    latest_fitted_artifact_version: str | None
    certification_id: str | None
    certification_bound_artifact_id: str | None
    certification_bound_artifact_version: str | None
    runtime_registered_artifact_id: str | None
    runtime_registered_artifact_version: str | None
    active_champion_artifact_ids: tuple[str, ...]
    bound_calibrator_id: str | None
    bound_calibrator_version: str | None
    certification_calibrator_id: str | None
    certification_calibrator_version: str | None
    publication_contradictions: PublicationContradictionSummary
    can_execute: bool = CAN_EXECUTE
    automatic_promotion: bool = AUTOMATIC_PROMOTION
    read_only: bool = READ_ONLY

    def as_dict(self) -> dict[str, Any]:
        return {
            "sport": self.sport,
            "consistency_status": self.consistency_status,
            "binding_state": self.binding_state,
            "blockers": list(self.blockers),
            "informational_notices": list(self.informational_notices),
            "latest_fitted_artifact_id": self.latest_fitted_artifact_id,
            "latest_fitted_artifact_version": self.latest_fitted_artifact_version,
            "certification_id": self.certification_id,
            "certification_bound_artifact_id": self.certification_bound_artifact_id,
            "certification_bound_artifact_version": self.certification_bound_artifact_version,
            "runtime_registered_artifact_id": self.runtime_registered_artifact_id,
            "runtime_registered_artifact_version": self.runtime_registered_artifact_version,
            "active_champion_artifact_ids": list(self.active_champion_artifact_ids),
            "bound_calibrator_id": self.bound_calibrator_id,
            "bound_calibrator_version": self.bound_calibrator_version,
            "certification_calibrator_id": self.certification_calibrator_id,
            "certification_calibrator_version": self.certification_calibrator_version,
            "publication_contradictions": self.publication_contradictions.as_dict(),
            "can_execute": False,
            "automatic_promotion": False,
            "read_only": True,
        }


def _artifact_sort_key(item: FittedArtifactRecord) -> tuple[str, str]:
    return (item.created_at or "", item.artifact_id)


def _is_runtime_champion(item: FittedArtifactRecord) -> bool:
    if item.active:
        return True
    state = (item.lifecycle_state or "").strip().upper()
    return item.promoted and state in {"CHAMPION", "PROSPECTIVE_CERTIFIED", "ACTIVE"}


def _matches_artifact(
    artifact: FittedArtifactRecord,
    *,
    artifact_id: str | None,
    artifact_version: str | None,
) -> bool:
    if artifact_id and artifact.artifact_id == artifact_id:
        return True
    if artifact_version and artifact.model_artifact_version == artifact_version:
        return True
    return False


def _find_matching_artifact(
    artifacts: Sequence[FittedArtifactRecord],
    *,
    artifact_id: str | None,
    artifact_version: str | None,
) -> FittedArtifactRecord | None:
    if artifact_id:
        for item in artifacts:
            if item.artifact_id == artifact_id:
                return item
    if artifact_version:
        for item in artifacts:
            if item.model_artifact_version == artifact_version:
                return item
    return None


def _find_matching_calibrator(
    calibrators: Sequence[CalibratorRecord],
    *,
    calibrator_id: str | None,
    calibrator_version: str | None,
) -> CalibratorRecord | None:
    if calibrator_id:
        for item in calibrators:
            if item.calibrator_id == calibrator_id:
                return item
    if calibrator_version:
        for item in calibrators:
            if item.calibrator_version == calibrator_version:
                return item
    return None


def audit_sport_binding_consistency(
    snapshot: SportBindingSnapshot,
    *,
    max_sample_ids: int = DEFAULT_MAX_SAMPLE_IDS,
) -> SportBindingAuditResult:
    """Pure-function audit for one sport's artifact/certification binding and row contradictions."""
    sport = _norm_sport(snapshot.sport)
    sample_cap = max(1, int(max_sample_ids))

    artifacts = tuple(
        sorted(snapshot.artifacts, key=_artifact_sort_key, reverse=True)
    )
    artifact_by_id: dict[str, FittedArtifactRecord] = {
        a.artifact_id: a for a in artifacts
    }

    latest_artifact = artifacts[0] if artifacts else None
    active_champions = tuple(a for a in artifacts if _is_runtime_champion(a))
    runtime_artifact = active_champions[0] if len(active_champions) == 1 else None

    blockers: list[str] = []
    notices: list[str] = []

    if len(active_champions) > 1:
        blockers.append(AMBIGUOUS_CHAMPION)

    cert = snapshot.certification
    cert_bound_artifact: FittedArtifactRecord | None = None
    bound_calibrator: CalibratorRecord | None = None

    if cert is None:
        blockers.append(NO_CERTIFICATION_ROW)
    else:
        cert_bound_artifact = _find_matching_artifact(
            artifacts,
            artifact_id=cert.artifact_id,
            artifact_version=cert.model_artifact_version,
        )
        if cert_bound_artifact is None:
            blockers.append(CERTIFICATION_BOUND_ARTIFACT_MISSING)

        # Runtime active champion must match certification-bound artifact when both exist
        if runtime_artifact is not None:
            if cert_bound_artifact is None or runtime_artifact.artifact_id != cert_bound_artifact.artifact_id:
                blockers.append(RUNTIME_ARTIFACT_NOT_CERTIFIED)

        # Calibrator binding check
        cal_mismatch = False
        cert_has_cal_ref = bool(cert.calibrator_id or cert.calibrator_version)
        if cert_has_cal_ref:
            if snapshot.calibrators:
                bound_calibrator = _find_matching_calibrator(
                    snapshot.calibrators,
                    calibrator_id=cert.calibrator_id,
                    calibrator_version=cert.calibrator_version,
                )
                if bound_calibrator is None:
                    cal_mismatch = True
                elif cert_bound_artifact is not None:
                    if (
                        bound_calibrator.artifact_id
                        and bound_calibrator.artifact_id != cert_bound_artifact.artifact_id
                    ):
                        cal_mismatch = True
                    if (
                        bound_calibrator.model_artifact_version
                        and cert_bound_artifact.model_artifact_version
                        and bound_calibrator.model_artifact_version
                        != cert_bound_artifact.model_artifact_version
                    ):
                        cal_mismatch = True
            if cert_bound_artifact is not None:
                if (
                    cert.calibrator_id
                    and cert_bound_artifact.calibrator_id
                    and cert.calibrator_id != cert_bound_artifact.calibrator_id
                ):
                    cal_mismatch = True
                if (
                    cert.calibrator_version
                    and cert_bound_artifact.calibrator_version
                    and cert.calibrator_version != cert_bound_artifact.calibrator_version
                ):
                    cal_mismatch = True
        elif cert_bound_artifact is not None and (
            cert_bound_artifact.calibrator_id or cert_bound_artifact.calibrator_version
        ):
            # Artifact references a calibrator, check if calibrators table has a conflicting match
            if snapshot.calibrators:
                bound_calibrator = _find_matching_calibrator(
                    snapshot.calibrators,
                    calibrator_id=cert_bound_artifact.calibrator_id,
                    calibrator_version=cert_bound_artifact.calibrator_version,
                )
                if bound_calibrator is None:
                    cal_mismatch = True

        if cal_mismatch:
            blockers.append(CALIBRATOR_BINDING_MISMATCH)

        # Informational drift: latest fitted artifact is newer than certification-bound artifact
        if (
            latest_artifact is not None
            and cert_bound_artifact is not None
            and latest_artifact.artifact_id != cert_bound_artifact.artifact_id
        ):
            notices.append(NEWER_UNCERTIFIED_CANDIDATE)

    # Part (b): Row-vs-artifact publication contradictions
    contradiction_ids: list[str] = []
    affected_artifacts: set[str] = set()
    for pred in snapshot.predictions:
        if not pred.row_probability_publishable:
            continue
        if (pred.model_artifact_id or "") in snapshot.ratified_publication_ids:
            continue
        joined = artifact_by_id.get(pred.model_artifact_id or "")
        if joined is None or not joined.probability_publishable:
            contradiction_ids.append(pred.prediction_id)
            affected_artifacts.add(pred.model_artifact_id or "UNJOINED_ARTIFACT")

    contradiction_count = len(contradiction_ids)
    contradiction_blocker = (
        ROW_PUBLISHABLE_ARTIFACT_NOT_PUBLISHABLE if contradiction_count > 0 else None
    )
    if contradiction_blocker:
        blockers.append(contradiction_blocker)

    contradictions = PublicationContradictionSummary(
        blocker_code=contradiction_blocker,
        contradiction_row_count=contradiction_count,
        affected_artifact_ids=tuple(sorted(affected_artifacts)),
        sample_prediction_ids=tuple(contradiction_ids[:sample_cap]),
    )

    unique_blockers = tuple(dict.fromkeys(blockers))
    unique_notices = tuple(dict.fromkeys(notices))

    # Strictest-wins binding_state and consistency_status
    if unique_blockers:
        consistency_status = BLOCKED
        # Prioritize binding blockers over row contradiction for binding_state
        binding_blockers = [
            b for b in unique_blockers if b != ROW_PUBLISHABLE_ARTIFACT_NOT_PUBLISHABLE
        ]
        if binding_blockers:
            binding_state = binding_blockers[0]
        elif NEWER_UNCERTIFIED_CANDIDATE in unique_notices:
            binding_state = NEWER_UNCERTIFIED_CANDIDATE
        else:
            binding_state = BINDING_CURRENT
    elif unique_notices:
        consistency_status = INFORMATIONAL_DRIFT
        binding_state = unique_notices[0]
    else:
        consistency_status = CONSISTENT
        binding_state = BINDING_CURRENT

    return SportBindingAuditResult(
        sport=sport,
        consistency_status=consistency_status,
        binding_state=binding_state,
        blockers=unique_blockers,
        informational_notices=unique_notices,
        latest_fitted_artifact_id=latest_artifact.artifact_id if latest_artifact else None,
        latest_fitted_artifact_version=(
            latest_artifact.model_artifact_version if latest_artifact else None
        ),
        certification_id=cert.certification_id if cert else None,
        certification_bound_artifact_id=(
            cert_bound_artifact.artifact_id
            if cert_bound_artifact
            else (cert.artifact_id if cert else None)
        ),
        certification_bound_artifact_version=(
            cert_bound_artifact.model_artifact_version
            if cert_bound_artifact
            else (cert.model_artifact_version if cert else None)
        ),
        runtime_registered_artifact_id=(
            runtime_artifact.artifact_id if runtime_artifact else None
        ),
        runtime_registered_artifact_version=(
            runtime_artifact.model_artifact_version if runtime_artifact else None
        ),
        active_champion_artifact_ids=tuple(a.artifact_id for a in active_champions),
        bound_calibrator_id=(
            bound_calibrator.calibrator_id
            if bound_calibrator
            else (cert_bound_artifact.calibrator_id if cert_bound_artifact else None)
        ),
        bound_calibrator_version=(
            bound_calibrator.calibrator_version
            if bound_calibrator
            else (cert_bound_artifact.calibrator_version if cert_bound_artifact else None)
        ),
        certification_calibrator_id=cert.calibrator_id if cert else None,
        certification_calibrator_version=cert.calibrator_version if cert else None,
        publication_contradictions=contradictions,
        can_execute=False,
        automatic_promotion=False,
        read_only=True,
    )


def build_cross_sport_binding_consistency_report(
    snapshots: Sequence[SportBindingSnapshot],
    *,
    max_sample_ids: int = DEFAULT_MAX_SAMPLE_IDS,
    audited_at: str | None = None,
) -> dict[str, Any]:
    """Build a cross-sport read-only binding & publication consistency report."""
    results = [
        audit_sport_binding_consistency(snap, max_sample_ids=max_sample_ids)
        for snap in snapshots
    ]
    blocked_sports = [r.sport for r in results if r.consistency_status == BLOCKED]
    informational_sports = [
        r.sport for r in results if r.consistency_status == INFORMATIONAL_DRIFT
    ]
    total_contradictions = sum(
        r.publication_contradictions.contradiction_row_count for r in results
    )
    if blocked_sports:
        overall_status = BLOCKED
    elif informational_sports:
        overall_status = INFORMATIONAL_DRIFT
    else:
        overall_status = CONSISTENT

    return {
        "audit_name": "V17_CERTIFICATION_BINDING_CONSISTENCY_AUDIT",
        "audited_at": audited_at or datetime.now(timezone.utc).isoformat(),
        "overall_status": overall_status,
        "can_execute": False,
        "automatic_promotion": False,
        "read_only": True,
        "summary": {
            "sports_audited": len(results),
            "blocked_sports": blocked_sports,
            "informational_drift_sports": informational_sports,
            "total_publication_contradiction_rows": total_contradictions,
        },
        "sports": {r.sport: r.as_dict() for r in results},
    }


def _safe_select(
    db: Any,
    table: str,
    fields: str,
    *,
    eq_filters: Mapping[str, Any] | None = None,
    order_by: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    query = db.table(table).select(fields)
    for col, val in (eq_filters or {}).items():
        query = query.eq(col, val)
    if order_by:
        query = query.order(order_by, desc=True)
    if limit is not None:
        query = query.limit(limit)
    result = query.execute()
    rows = getattr(result, "data", None)
    return list(rows) if isinstance(rows, list) else []


# PostgREST caps every response (1,000 rows by default) regardless of .limit(),
# so contradiction counts must be read in ordered pages to be complete.
PAGE_SIZE = 1000
ID_CHUNK_SIZE = 200


def _paginated_select(
    db: Any,
    table: str,
    fields: str,
    *,
    order_by: str,
    eq_filters: Mapping[str, Any] | None = None,
    in_filter: tuple[str, Sequence[str]] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    start = 0
    while True:
        query = db.table(table).select(fields)
        for col, val in (eq_filters or {}).items():
            query = query.eq(col, val)
        if in_filter is not None:
            query = query.in_(in_filter[0], list(in_filter[1]))
        result = query.order(order_by).range(start, start + PAGE_SIZE - 1).execute()
        batch = getattr(result, "data", None)
        batch = list(batch) if isinstance(batch, list) else []
        rows.extend(batch)
        if len(batch) < PAGE_SIZE:
            return rows
        start += PAGE_SIZE


_PUBLISHABLE_ARTIFACT_FIELDS: dict[str, str] = {
    "wow_nfl_event_fitted_model_artifacts": (
        "artifact_id,model_artifact_version,lifecycle_state,active,promoted,"
        "probability_publishable,calibrator_id,certification_id,created_at"
    ),
    "wow_mlb_event_fitted_model_artifacts": (
        "artifact_id,sport,model_artifact_version,lifecycle_state,active,promoted,"
        "probability_publishable,calibrator_id,certification_id,created_at"
    ),
}

MLB_RATIFICATION_STATUS = "MLB_PUBLICATION_RATIFIED"


def _latest_mlb_ratified_spec_ids(db: Any) -> dict[str, str]:
    """Spec ids whose latest MLB publication decision is RATIFIED -> ratification_id."""
    rows = _paginated_select(
        db,
        "wow_mlb_publication_ratification",
        "ratification_id,spec_id,decision,probability_publishable,created_at",
        order_by="ratification_id",
    )
    latest: dict[str, dict[str, Any]] = {}
    for row in rows:
        spec_id = _norm_text(row.get("spec_id"))
        if not spec_id:
            continue
        key = (str(row.get("created_at") or ""), str(row.get("ratification_id") or ""))
        current = latest.get(spec_id)
        if current is None or key > (str(current.get("created_at") or ""), str(current.get("ratification_id") or "")):
            latest[spec_id] = row
    return {
        spec_id: str(row.get("ratification_id"))
        for spec_id, row in latest.items()
        if str(row.get("decision") or "").upper() == "RATIFIED" and row.get("probability_publishable") is True
    }


def _artifact_record(row: Mapping[str, Any], sport: str) -> FittedArtifactRecord:
    return FittedArtifactRecord(
        artifact_id=str(row["artifact_id"]),
        sport=sport,
        model_artifact_version=_norm_text(row.get("model_artifact_version")),
        active=bool(row.get("active")),
        promoted=bool(row.get("promoted")),
        lifecycle_state=_norm_text(row.get("lifecycle_state")),
        probability_publishable=bool(row.get("probability_publishable")),
        calibrator_id=_norm_text(row.get("calibrator_id")),
        calibrator_version=_norm_text(row.get("calibrator_version")),
        certification_id=_norm_text(row.get("certification_id")),
        created_at=_norm_text(row.get("created_at")),
    )


def load_sport_binding_snapshot(
    db: Any,
    sport: str,
    *,
    artifact_limit: int = 50,
) -> SportBindingSnapshot:
    """Read-only Supabase loader for one sport's binding & prediction snapshot."""
    norm_sport = _norm_sport(sport)
    spec = SPORT_TABLE_MAP.get(norm_sport, {})
    artifacts: list[FittedArtifactRecord] = []
    calibrators: list[CalibratorRecord] = []
    certification: CertificationBindingRecord | None = None
    predictions: list[PredictionPublishabilityRecord] = []
    mlb_baseline_spec_by_artifact: dict[str, str | None] = {}

    artifact_table = spec.get("artifact_table")
    if artifact_table == "wow_basketball_team_event_model_artifacts":
        rows = _safe_select(
            db,
            artifact_table,
            "artifact_id,sport,model_artifact_version,promoted,active,created_at",
            eq_filters={"sport": norm_sport},
            order_by="created_at",
            limit=artifact_limit,
        )
        for row in rows:
            artifacts.append(
                FittedArtifactRecord(
                    artifact_id=str(row["artifact_id"]),
                    sport=norm_sport,
                    model_artifact_version=_norm_text(row.get("model_artifact_version")),
                    active=bool(row.get("active")),
                    promoted=bool(row.get("promoted")),
                    probability_publishable=False,
                    created_at=_norm_text(row.get("created_at")),
                )
            )
    elif artifact_table == "wow_nfl_event_fitted_model_artifacts":
        rows = _safe_select(
            db,
            artifact_table,
            "artifact_id,model_artifact_version,lifecycle_state,active,promoted,"
            "probability_publishable,calibrator_id,certification_id,created_at",
            order_by="created_at",
            limit=artifact_limit,
        )
        for row in rows:
            artifacts.append(
                FittedArtifactRecord(
                    artifact_id=str(row["artifact_id"]),
                    sport=norm_sport,
                    model_artifact_version=_norm_text(row.get("model_artifact_version")),
                    active=bool(row.get("active")),
                    promoted=bool(row.get("promoted")),
                    lifecycle_state=_norm_text(row.get("lifecycle_state")),
                    probability_publishable=bool(row.get("probability_publishable")),
                    calibrator_id=_norm_text(row.get("calibrator_id")),
                    certification_id=_norm_text(row.get("certification_id")),
                    created_at=_norm_text(row.get("created_at")),
                )
            )
    elif artifact_table == "wow_mlb_event_fitted_model_artifacts":
        rows = _safe_select(
            db,
            artifact_table,
            "artifact_id,sport,model_artifact_version,lifecycle_state,active,promoted,"
            "probability_publishable,calibrator_id,certification_id,created_at,"
            "baseline_spec_id:artifact_payload->>baseline_spec_id",
            order_by="created_at",
            limit=artifact_limit,
        )
        mlb_baseline_spec_by_artifact = {
            str(row["artifact_id"]): _norm_text(row.get("baseline_spec_id")) for row in rows
        }
        for row in rows:
            artifacts.append(
                FittedArtifactRecord(
                    artifact_id=str(row["artifact_id"]),
                    sport=norm_sport,
                    model_artifact_version=_norm_text(row.get("model_artifact_version")),
                    active=bool(row.get("active")),
                    promoted=bool(row.get("promoted")),
                    lifecycle_state=_norm_text(row.get("lifecycle_state")),
                    probability_publishable=bool(row.get("probability_publishable")),
                    calibrator_id=_norm_text(row.get("calibrator_id")),
                    certification_id=_norm_text(row.get("certification_id")),
                    created_at=_norm_text(row.get("created_at")),
                )
            )
    elif artifact_table == "wow_ncaaf_fitted_model_artifacts":
        rows = _safe_select(
            db,
            artifact_table,
            "artifact_id,model_artifact_version,lifecycle_state,active,promoted,"
            "probability_publishable,calibrator_version,certification_id,created_at",
            order_by="created_at",
            limit=artifact_limit,
        )
        for row in rows:
            artifacts.append(
                FittedArtifactRecord(
                    artifact_id=str(row["artifact_id"]),
                    sport=norm_sport,
                    model_artifact_version=_norm_text(row.get("model_artifact_version")),
                    active=bool(row.get("active")),
                    promoted=bool(row.get("promoted")),
                    lifecycle_state=_norm_text(row.get("lifecycle_state")),
                    probability_publishable=bool(row.get("probability_publishable")),
                    calibrator_version=_norm_text(row.get("calibrator_version")),
                    certification_id=_norm_text(row.get("certification_id")),
                    created_at=_norm_text(row.get("created_at")),
                )
            )

    calibrator_table = spec.get("calibrator_table")
    if calibrator_table == "wow_basketball_team_event_calibrators":
        rows = _safe_select(
            db,
            calibrator_table,
            "calibrator_id,sport,calibrator_version,model_artifact_version,promoted,active,created_at",
            eq_filters={"sport": norm_sport},
            order_by="created_at",
            limit=artifact_limit,
        )
        for row in rows:
            calibrators.append(
                CalibratorRecord(
                    calibrator_id=str(row["calibrator_id"]),
                    sport=norm_sport,
                    calibrator_version=_norm_text(row.get("calibrator_version")),
                    model_artifact_version=_norm_text(row.get("model_artifact_version")),
                    active=bool(row.get("active")),
                    promoted=bool(row.get("promoted")),
                    created_at=_norm_text(row.get("created_at")),
                )
            )
    elif calibrator_table == "wow_ncaaf_calibrator_artifacts":
        rows = _safe_select(
            db,
            calibrator_table,
            "calibrator_id,calibrator_version,model_artifact_version,active,created_at",
            order_by="created_at",
            limit=artifact_limit,
        )
        for row in rows:
            calibrators.append(
                CalibratorRecord(
                    calibrator_id=str(row["calibrator_id"]),
                    sport=norm_sport,
                    calibrator_version=_norm_text(row.get("calibrator_version")),
                    model_artifact_version=_norm_text(row.get("model_artifact_version")),
                    active=bool(row.get("active")),
                    created_at=_norm_text(row.get("created_at")),
                )
            )

    cert_table = spec.get("certification_table")
    if cert_table == "wow_basketball_team_event_certification":
        rows = _safe_select(
            db,
            cert_table,
            "sport,capability_status,reason_code,model_artifact_version,calibrator_version,updated_at",
            eq_filters={"sport": norm_sport},
            limit=1,
        )
        if rows:
            row = rows[0]
            certification = CertificationBindingRecord(
                sport=norm_sport,
                model_artifact_version=_norm_text(row.get("model_artifact_version")),
                calibrator_version=_norm_text(row.get("calibrator_version")),
                capability_status=_norm_text(row.get("capability_status")),
                reason_code=_norm_text(row.get("reason_code")),
                probability_publishable=False,
            )
    elif cert_table == "wow_team_event_specialist_certifications":
        rows = _safe_select(
            db,
            cert_table,
            "certification_id,sport,model_version,artifact_id,calibration_artifact_id,"
            "certification_status,probability_publishable,certified_at",
            eq_filters={"sport": norm_sport},
            order_by="certified_at",
            limit=1,
        )
        if rows:
            row = rows[0]
            certification = CertificationBindingRecord(
                sport=norm_sport,
                certification_id=_norm_text(row.get("certification_id")),
                artifact_id=_norm_text(row.get("artifact_id")),
                model_artifact_version=_norm_text(row.get("model_version")),
                calibrator_id=_norm_text(row.get("calibration_artifact_id")),
                certification_status=_norm_text(row.get("certification_status")),
                probability_publishable=bool(row.get("probability_publishable")),
            )

    pred_table = spec.get("prediction_table")
    pred_pub_col = spec.get("prediction_publishable_col")
    pred_art_col = spec.get("prediction_artifact_col")
    pred_id_col = spec.get("prediction_id_col")
    if pred_table and pred_pub_col and pred_art_col and pred_id_col:
        eq_filters: dict[str, Any] = {pred_pub_col: True}
        if pred_table == "wow_event_predictions":
            eq_filters["sport"] = norm_sport
        rows = _paginated_select(
            db,
            pred_table,
            f"{pred_id_col},{pred_art_col},{pred_pub_col},calibration_health_status",
            eq_filters=eq_filters,
            order_by=pred_id_col,
        )
        for row in rows:
            predictions.append(
                PredictionPublishabilityRecord(
                    prediction_id=str(row[pred_id_col]),
                    sport=norm_sport,
                    model_artifact_id=_norm_text(row.get(pred_art_col)),
                    row_probability_publishable=bool(row.get(pred_pub_col)),
                    calibration_health_status=_norm_text(row.get("calibration_health_status")),
                )
            )

    ratified_publication_ids: frozenset[str] = frozenset()
    if norm_sport == "MLB":
        ratified = _latest_mlb_ratified_spec_ids(db)
        ratified_publication_ids = frozenset(ratified)
        if certification is None:
            ratified_runtime = [
                a for a in artifacts
                if _is_runtime_champion(a)
                and mlb_baseline_spec_by_artifact.get(a.artifact_id) in ratified
            ]
            if len(ratified_runtime) == 1:
                artifact = ratified_runtime[0]
                certification = CertificationBindingRecord(
                    sport=norm_sport,
                    certification_id=ratified[mlb_baseline_spec_by_artifact[artifact.artifact_id]],
                    artifact_id=artifact.artifact_id,
                    model_artifact_version=artifact.model_artifact_version,
                    certification_status=MLB_RATIFICATION_STATUS,
                    probability_publishable=True,
                )

    # Rows can reference artifacts older than the newest ``artifact_limit``;
    # load those by id so a valid older join is not reported as unjoined.
    backfill_fields = _PUBLISHABLE_ARTIFACT_FIELDS.get(artifact_table or "")
    if backfill_fields and predictions:
        loaded_ids = {a.artifact_id for a in artifacts}
        missing_ids = sorted(
            {p.model_artifact_id for p in predictions if p.model_artifact_id}
            - loaded_ids
            - ratified_publication_ids
        )
        for offset in range(0, len(missing_ids), ID_CHUNK_SIZE):
            chunk = missing_ids[offset:offset + ID_CHUNK_SIZE]
            for row in _paginated_select(
                db,
                artifact_table,
                backfill_fields,
                order_by="artifact_id",
                in_filter=("artifact_id", chunk),
            ):
                artifacts.append(_artifact_record(row, norm_sport))

    return SportBindingSnapshot(
        sport=norm_sport,
        artifacts=tuple(artifacts),
        calibrators=tuple(calibrators),
        certification=certification,
        predictions=tuple(predictions),
        ratified_publication_ids=ratified_publication_ids,
    )


def run_certification_binding_consistency_audit(
    db: Any,
    *,
    sports: Sequence[str] = DEFAULT_AUDIT_SPORTS,
    max_sample_ids: int = DEFAULT_MAX_SAMPLE_IDS,
) -> dict[str, Any]:
    """Run the read-only cross-sport binding & publication consistency audit."""
    snapshots = [load_sport_binding_snapshot(db, sport) for sport in sports]
    return build_cross_sport_binding_consistency_report(
        snapshots,
        max_sample_ids=max_sample_ids,
    )
