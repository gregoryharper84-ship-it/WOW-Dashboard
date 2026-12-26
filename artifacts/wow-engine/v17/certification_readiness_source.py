"""Read-only production evidence source for the certification readiness controller.

The adapter loads exactly three evidence classes from fixed production tables:

* registry entries: ``wow_prop_fitted_model_artifacts``, the latest exact-artifact
  rows in ``wow_prop_lifecycle_health_snapshots``, and
  ``wow_team_event_specialist_certifications``;
* canonical Action receipts: ``wow_prop_action_canary_receipts``;
* terminal results: canonical durable row outcomes in
  ``wow_pick_request_row_states``.

Every query is a SELECT against an explicit table/column allow-list through a
small query proxy that exposes no insert/update/upsert/delete/rpc methods. The
adapter never writes, never computes or changes a probability, never promotes a
model, and keeps ``can_execute=false``.

Each loaded observation carries an opaque source attestation issued by the
controller. Gate 6 accepts Action receipts and terminal results only from these
attested observations; caller-supplied production flags are never sufficient.
Database/store failures raise ``ProductionEvidenceSourceUnavailable`` and are
reported as an unavailable source, never collapsed into "zero receipts".
"""
from __future__ import annotations

import json
import os
from typing import Any, Callable, Mapping

from v17.certification_readiness_controller import (
    ACTION_RECEIPT_SOURCE_TABLE,
    CAN_EXECUTE,
    CertificationRouteEvidence,
    ProductionEvidenceLoadResult,
    ProductionEvidenceSourceError,
    ProductionEvidenceSourceUnavailable,
    ReadOnlySourceAttestation,
    TERMINAL_RESULT_SOURCE_TABLE,
    _first_value,
    _issue_bound_source_attestation,
    _issue_source_attestation,
    _text,
    _upper,
)
from v17.prop_capability_manifest import normalize_prop_sport, normalize_prop_stat
from v17.team_event_capability_manifest import normalize_team_event_sport

PROP_PROVIDER_IDENTITY = "WOW_PROP_FITTED_MODEL_V1"
PROP_ARTIFACT_TABLE = "wow_prop_fitted_model_artifacts"
PROP_HEALTH_TABLE = "wow_prop_lifecycle_health_snapshots"
TEAM_CERT_TABLE = "wow_team_event_specialist_certifications"
ACTION_RECEIPT_TABLE = ACTION_RECEIPT_SOURCE_TABLE
TERMINAL_RESULT_TABLE = TERMINAL_RESULT_SOURCE_TABLE

SOURCE_ID = "READ_ONLY_SUPABASE_PRODUCTION"
SOURCE_KIND = "PRODUCTION_READ_ONLY_SUPABASE"
DEFAULT_PAGE_SIZE = 1000

PROP_ARTIFACT_FIELDS = (
    "artifact_id,provider_identity,model_family,model_artifact_version,"
    "calibrator_version,sport,stat_type,feature_schema_version,"
    "feature_transform_version,specialist_version,certification_id,"
    "lifecycle_state,training_dataset_hash,training_code_sha,artifact_checksum,"
    "training_rows,validation_metrics,promoted,active,probability_publishable,"
    "can_execute,candidate_research_active,created_at"
)
PROP_HEALTH_FIELDS = (
    "snapshot_id,cycle_id,captured_at,health_key,row_kind,sport,stat_type,"
    "model_family,model_artifact_version,artifact_checksum,calibrator_version,"
    "forward_prediction_n,forward_settled_n,eligible_n,calibration_status,"
    "policy_review_status,lifecycle_status,action_canary_verified,blockers,"
    "payload,can_execute"
)
TEAM_CERT_FIELDS = (
    "certification_id,created_at,sport,league_scope,controlling_specialist,"
    "model_family,model_version,artifact_id,artifact_sha256,"
    "feature_schema_version,input_contract_version,calibration_artifact_id,"
    "calibration_sha256,calibration_method,independent_verification_status,"
    "verification_receipt,certification_status,certified_at,source_candidate_id,"
    "supersedes_certification_id,probability_publishable,can_execute"
)
ACTION_RECEIPT_FIELDS = (
    "receipt_id,created_at,action_operation_id,action_request_fingerprint,"
    "prediction_id,sport,stat_type,feature_schema_version,model_family,"
    "model_artifact_version,artifact_checksum,calibrator_version,"
    "certification_id,calibration_evidence_hash,raw_model_probability,"
    "calibrated_probability,calibrated_lower_bound,reconciliation_status,"
    "immutable_receipt_hash,can_execute"
)
TERMINAL_RESULT_FIELDS = (
    "run_id,row_key,event_id,event_start_time,sport,player,stat_type,exact_line,"
    "direction,stage_seq,terminal_status,terminal_code,durable_status,"
    "model_evaluated,probability_publishable,rank_eligible,prediction_id,"
    "outcome,can_execute,updated_at"
)

_TERMINAL_ROW_STATUSES = frozenset({"COMPLETED", "HELD", "REJECTED"})
TEAM_EVENT_GATE6_SOURCE_LIMITATIONS = (
    "NO_PRODUCTION_TEAM_ACTION_RECEIPT_TABLE",
    "NO_PRODUCTION_TEAM_TERMINAL_RESULT_TABLE",
)
_METRIC_KEYS = (
    "brier_score",
    "log_loss",
    "expected_calibration_error",
    "calibration_bias",
    "lower_bound_reliability_margin",
    "calibrated_lower_bound",
    "mean_calibrated_probability",
    "observed_hit_rate",
)
class _ReadOnlyQuery:
    """Forward only SELECT-chain operations; never expose mutation methods."""

    __slots__ = ("_query",)

    def __init__(self, query: Any) -> None:
        object.__setattr__(self, "_query", query)

    def eq(self, column: str, value: Any) -> "_ReadOnlyQuery":
        return _ReadOnlyQuery(self._query.eq(column, value))

    def order(self, column: str, desc: bool = False) -> "_ReadOnlyQuery":
        return _ReadOnlyQuery(self._query.order(column, desc=desc))

    def range(self, start: int, end: int) -> "_ReadOnlyQuery":
        return _ReadOnlyQuery(self._query.range(start, end))

    def execute(self) -> Any:
        return self._query.execute()


class _ReadOnlyTable:
    __slots__ = ("_table",)

    def __init__(self, table: Any) -> None:
        object.__setattr__(self, "_table", table)

    def select(self, columns: str) -> _ReadOnlyQuery:
        return _ReadOnlyQuery(self._table.select(columns))


class _ReadOnlyDB:
    """Expose only ``table(...).select(...)`` chains to the source adapter."""

    __slots__ = ("_db",)

    def __init__(self, db: Any) -> None:
        object.__setattr__(self, "_db", db)

    def table(self, name: str) -> _ReadOnlyTable:
        table = getattr(self._db, "table")(name)
        if table is None:
            raise RuntimeError("read-only table handle unavailable")
        return _ReadOnlyTable(table)


def _as_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                return {}
            return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def _normalize_checksum_compare(value: Any) -> str:
    text = (_text(value) or "").lower()
    if text.startswith("sha256:"):
        text = text.split(":", 1)[1]
    return text


def _read_rows(
    db: Any,
    *,
    table: str,
    columns: str,
    filters: tuple[tuple[str, Any], ...] = (),
    order_columns: tuple[str, ...] = (),
    page_size: int = DEFAULT_PAGE_SIZE,
    max_rows: int | None = None,
) -> list[dict[str, Any]]:
    """Page through a fixed SELECT query until exhausted.

    A configured row limit raises ``ROW_LIMIT_EXCEEDED`` instead of silently
    truncating evidence. Order columns include a stable unique tiebreaker.
    """
    rows: list[dict[str, Any]] = []
    start = 0
    try:
        while True:
            query = _ReadOnlyDB(db).table(table).select(columns)
            for column, value in filters:
                query = query.eq(column, value)
            for column in order_columns:
                query = query.order(column, desc=True)
            query = query.range(start, start + page_size - 1)
            result = query.execute()
            data = getattr(result, "data", None)
            if data is None:
                data = []
            if not isinstance(data, list):
                raise ProductionEvidenceSourceUnavailable(
                    table=table,
                    error_type="INVALID_RESPONSE_SHAPE",
                )
            batch = [dict(row) for row in data if isinstance(row, Mapping)]
            rows.extend(batch)
            if max_rows is not None and len(rows) > max_rows:
                raise ProductionEvidenceSourceUnavailable(
                    table=table,
                    error_type="ROW_LIMIT_EXCEEDED",
                )
            if len(batch) < page_size:
                return rows
            start += len(batch)
    except ProductionEvidenceSourceError:
        raise
    except Exception as exc:
        raise ProductionEvidenceSourceUnavailable(
            table=table,
            error_type=type(exc).__name__,
        ) from exc


def _create_supabase_client_from_env() -> Any:
    url = (_text(os.environ.get("SUPABASE_URL")) or "").strip()
    key = (
        _text(os.environ.get("SUPABASE_SERVICE_ROLE_KEY"))
        or _text(os.environ.get("SUPABASE_SERVICE_KEY"))
        or ""
    ).strip()
    if not url or not key:
        raise ProductionEvidenceSourceUnavailable(
            table="SUPABASE_ENV",
            error_type="MISSING_SUPABASE_CONFIGURATION",
        )
    try:
        from supabase import create_client  # type: ignore[import-not-found]
    except Exception as exc:
        raise ProductionEvidenceSourceUnavailable(
            table="SUPABASE_CLIENT",
            error_type=type(exc).__name__,
        ) from exc
    try:
        return create_client(url, key)
    except Exception as exc:
        raise ProductionEvidenceSourceUnavailable(
            table="SUPABASE_CLIENT",
            error_type=type(exc).__name__,
        ) from exc


def _project_receipt(row: Mapping[str, Any]) -> dict[str, Any]:
    """Project only canonical Action-canary receipt columns, no caller flags."""
    return {
        key: row.get(key)
        for key in ACTION_RECEIPT_FIELDS.split(",")
        if key in row
    }


def _project_terminal_result(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project one canonical durable terminal row into a terminal result."""
    status = _upper(row.get("terminal_status"))
    if status not in _TERMINAL_ROW_STATUSES:
        return None
    outcome = _as_mapping(row.get("outcome"))
    label = outcome.get("terminal_label")
    if label is None:
        return None
    persisted_authority = _text(
        _first_value(
            outcome, keys=("terminal_authority", "global_terminal_reducer")
        )
    )
    run_id = _text(row.get("run_id"))
    row_key = _text(row.get("row_key"))
    result_id = (
        f"{TERMINAL_RESULT_TABLE}:{run_id}:{row_key}"
        if run_id and row_key
        else None
    )
    projected: dict[str, Any] = {
        "terminal_authority": persisted_authority,
        "terminal_authority_basis": (
            "PERSISTED_ROW_OUTCOME" if persisted_authority is not None else None
        ),
        "terminal_label": label,
        "terminal_status": status,
        "terminal_result_id": result_id,
        "prediction_id": _text(row.get("prediction_id")),
        "terminal_code": _text(row.get("terminal_code")),
        "source_row_state": {
            "run_id": run_id,
            "row_key": row_key,
            "updated_at": _text(row.get("updated_at")),
        },
        "can_execute": False,
    }
    if row.get("can_execute") is True:
        # Surface the contradiction instead of silently accepting the row.
        projected["can_execute"] = True
    return projected


def _best_artifact_rows(
    artifacts: list[dict[str, Any]],
) -> tuple[dict[tuple[str, str], dict[str, Any]], int]:
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    skipped = 0
    for row in artifacts:
        sport = normalize_prop_sport(_upper(row.get("sport")))
        raw_stat = _text(row.get("stat_type"))
        if not sport or not raw_stat:
            skipped += 1
            continue
        stat = normalize_prop_stat(sport, raw_stat)
        if not stat:
            skipped += 1
            continue
        grouped.setdefault((sport, stat), []).append(row)
    selected: dict[tuple[str, str], dict[str, Any]] = {}
    for key, rows in grouped.items():
        selected[key] = sorted(
            rows,
            key=lambda row: (
                bool(row.get("active")),
                bool(row.get("promoted")),
                str(row.get("created_at") or ""),
                str(row.get("model_artifact_version") or ""),
                str(row.get("artifact_id") or ""),
            ),
        )[-1]
    return selected, skipped


def _artifact_health_map(
    health_rows: list[dict[str, Any]],
) -> dict[tuple[str, str | None, str, str], dict[str, Any]]:
    selected: dict[tuple[str, str | None, str, str], dict[str, Any]] = {}
    for row in health_rows:
        if _upper(row.get("row_kind")) != "ARTIFACT_COHORT":
            continue
        version = _text(row.get("model_artifact_version"))
        checksum = _normalize_checksum_compare(row.get("artifact_checksum"))
        if not version or not checksum:
            continue
        sport = normalize_prop_sport(_upper(row.get("sport")))
        raw_stat = _text(row.get("stat_type"))
        stat = normalize_prop_stat(sport, raw_stat) if sport and raw_stat else None
        if not sport or not stat:
            continue
        key = (sport, stat, version, checksum)
        existing = selected.get(key)
        if existing is None or (
            str(row.get("captured_at") or ""),
            str(row.get("snapshot_id") or ""),
        ) >= (
            str(existing.get("captured_at") or ""),
            str(existing.get("snapshot_id") or ""),
        ):
            selected[key] = row
    return selected


def _training_sample_n(artifact: Mapping[str, Any], payload: Mapping[str, Any]) -> Any:
    validation_metrics = _as_mapping(artifact.get("validation_metrics"))
    return _first_value(
        artifact,
        validation_metrics,
        payload,
        keys=("training_rows", "training_sample_n"),
    )


def _calibration_metrics_from_payload(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    nested = (
        _as_mapping(payload.get("calibration_metrics"))
        or _as_mapping(payload.get("metrics"))
        or {}
    )
    output: dict[str, Any] = {}
    for key in _METRIC_KEYS:
        value = _first_value(payload, nested, keys=(key,))
        if value is not None:
            output[key] = value
    return output or None


def _prop_evidence(
    artifact: Mapping[str, Any],
    snapshot: Mapping[str, Any] | None,
    *,
    source_id: str,
    receipts: tuple[dict[str, Any], ...] = (),
    terminals: tuple[dict[str, Any], ...] = (),
    receipt_attestations: tuple[ReadOnlySourceAttestation, ...] = (),
    terminal_attestations: tuple[ReadOnlySourceAttestation, ...] = (),
) -> CertificationRouteEvidence:
    sport = normalize_prop_sport(_upper(artifact.get("sport")))
    raw_stat = _text(artifact.get("stat_type"))
    stat = normalize_prop_stat(sport, raw_stat) if sport and raw_stat else None
    payload = _as_mapping(snapshot.get("payload")) if snapshot is not None else {}
    snapshot_row = snapshot or {}

    forward_prediction_n = _first_value(
        snapshot_row,
        payload,
        keys=("forward_prediction_n",),
    )
    forward_settled_n = _first_value(
        snapshot_row,
        payload,
        keys=("forward_settled_n",),
    )
    calibration_status = _first_value(
        snapshot_row,
        payload,
        keys=("calibration_status",),
    )
    calibration_certified_pass = payload.get("calibration_certified_pass")
    calibration_policy = _as_mapping(payload.get("calibration_policy")) or None
    calibration_cohort = _text(
        _first_value(
            payload,
            snapshot_row,
            keys=("calibration_cohort", "calibration_cohort_id", "health_key"),
        )
    )
    calibration_method = _text(
        _first_value(payload, snapshot_row, keys=("calibration_method",))
    )
    model_adapter_registered = payload.get("model_adapter_registered")
    calibrator_adapter_registered = payload.get("calibrator_adapter_registered")
    hydration_registered = _first_value(
        payload, keys=("hydration_route_registered", "hydration_registered")
    )

    model_version = _text(artifact.get("model_artifact_version"))
    checksum = _text(artifact.get("artifact_checksum"))
    calibrator_version = _text(artifact.get("calibrator_version"))
    certification_id = _text(artifact.get("certification_id")) or _text(
        payload.get("certification_id")
    )
    evidence_hash = _first_value(
        payload, keys=("certification_evidence_hash", "evidence_hash")
    )
    leakage_result = _as_mapping(payload.get("leakage_result")) or None
    chronology_result = _as_mapping(payload.get("chronology_result")) or None
    training_sample_n = _training_sample_n(artifact, payload)
    dataset_hash = _text(artifact.get("training_dataset_hash")) or _text(
        payload.get("training_dataset_hash")
    )
    code_sha = _text(artifact.get("training_code_sha")) or _text(
        payload.get("training_code_sha")
    )

    return CertificationRouteEvidence(
        sport=sport,
        surface="PROP",
        market="PLAYER_PROP",
        prop_category=stat,
        stat_type=stat,
        feature_schema_version=_text(artifact.get("feature_schema_version")),
        controlling_specialist=(
            _text(artifact.get("specialist_version"))
            or _text(payload.get("controlling_specialist"))
        ),
        model_family=_text(artifact.get("model_family")),
        model_version=model_version,
        model_artifact_version=model_version,
        artifact_checksum=checksum,
        calibrator_version=calibrator_version,
        training_dataset_hash=dataset_hash,
        training_code_sha=code_sha,
        training_sample_n=training_sample_n,
        fitted_model_present=bool(
            _text(artifact.get("artifact_id"))
            or model_version
            or checksum
        ),
        forward_validation_sample_n=forward_prediction_n,
        forward_settled_n=forward_settled_n,
        calibration_status=_text(calibration_status),
        calibration_certified_pass=(
            calibration_certified_pass
            if isinstance(calibration_certified_pass, bool)
            else None
        ),
        calibration_metrics=_calibration_metrics_from_payload(payload),
        calibration_policy=calibration_policy,
        calibration_cohort=calibration_cohort,
        calibration_method=calibration_method,
        deterministic_replay_ready=payload.get("deterministic_replay_ready"),
        replay_status=_text(payload.get("replay_status")),
        leakage_free=payload.get("leakage_free"),
        leakage_status=_text(payload.get("leakage_status")),
        leakage_result=leakage_result,
        chronology_valid=payload.get("chronology_valid"),
        chronology_status=_text(payload.get("chronology_status")),
        chronology_result=chronology_result,
        independent_review_status=_text(payload.get("independent_review_status")),
        independent_reviewer=_text(payload.get("independent_reviewer")),
        certification_id=certification_id,
        certification_evidence_hash=_text(evidence_hash),
        promoted=artifact.get("promoted") if isinstance(artifact.get("promoted"), bool) else None,
        active=artifact.get("active") if isinstance(artifact.get("active"), bool) else None,
        lifecycle_state=_text(artifact.get("lifecycle_state")),
        promotion_certification_id=certification_id,
        promotion_model_version=model_version,
        promotion_artifact_checksum=checksum,
        model_adapter_registered=(
            model_adapter_registered
            if isinstance(model_adapter_registered, bool)
            else None
        ),
        calibrator_adapter_registered=(
            calibrator_adapter_registered
            if isinstance(calibrator_adapter_registered, bool)
            else None
        ),
        hydration_registered=(
            hydration_registered if isinstance(hydration_registered, bool) else None
        ),
        runtime_model_version=_text(payload.get("runtime_model_version")),
        runtime_artifact_checksum=_text(payload.get("runtime_artifact_checksum")),
        runtime_calibrator_version=_text(payload.get("runtime_calibrator_version")),
        canonical_action_receipt=receipts[0] if len(receipts) == 1 else None,
        action_receipts=receipts if len(receipts) != 1 else (),
        terminal_results=terminals,
        action_receipt_source_attestations=receipt_attestations,
        terminal_result_source_attestations=terminal_attestations,
        registry_source_attestation=_issue_source_attestation(
            source_id=source_id,
            source_kind=SOURCE_KIND,
            table=f"{PROP_ARTIFACT_TABLE}+{PROP_HEALTH_TABLE}",
        ),
        evidence_source=source_id,
        can_execute=False,
    )


def _best_team_certifications(
    rows: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], int]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    skipped = 0
    for row in rows:
        sport = normalize_team_event_sport(_upper(row.get("sport")))
        if not sport:
            skipped += 1
            continue
        grouped.setdefault(sport, []).append(row)
    selected: dict[str, dict[str, Any]] = {}
    for sport, sport_rows in grouped.items():
        scopes = {_upper(row.get("league_scope")) for row in sport_rows}
        if len(scopes) > 1:
            # Avoid attaching one league scope's certification to another.
            exact = [
                row for row in sport_rows if _upper(row.get("league_scope")) == sport
            ]
            if not exact:
                skipped += len(sport_rows)
                continue
            sport_rows = exact
        selected[sport] = sorted(
            sport_rows,
            key=lambda row: (
                str(row.get("certified_at") or ""),
                str(row.get("created_at") or ""),
                str(row.get("certification_id") or ""),
            ),
        )[-1]
    return selected, skipped


def _team_evidence(cert: Mapping[str, Any], *, source_id: str) -> CertificationRouteEvidence:
    sport = normalize_team_event_sport(_upper(cert.get("sport")))
    receipt = _as_mapping(cert.get("verification_receipt"))
    certification_status = _upper(cert.get("certification_status"))
    verification_status = _upper(cert.get("independent_verification_status"))
    if certification_status == "CERTIFIED" and verification_status == "PASS":
        review_status = "PASS"
    elif certification_status == "REVOKED" or verification_status == "FAIL":
        review_status = "FAIL"
    else:
        review_status = "HOLD"
    reviewer = _text(
        _first_value(receipt, keys=("independent_reviewer", "reviewer"))
    )
    evidence_hash = _text(
        _first_value(
            receipt, keys=("certification_evidence_hash", "evidence_hash")
        )
    )
    calibration_status = receipt.get("calibration_status")
    calibration_metrics = _calibration_metrics_from_payload(receipt)
    return CertificationRouteEvidence(
        sport=sport,
        surface="TEAM_EVENT",
        market="MONEYLINE",
        feature_schema_version=_text(cert.get("feature_schema_version")),
        controlling_specialist=_text(cert.get("controlling_specialist")),
        model_family=_text(cert.get("model_family")),
        model_version=_text(cert.get("model_version")),
        model_artifact_version=_text(cert.get("model_version")),
        artifact_checksum=_text(cert.get("artifact_sha256")),
        calibrator_version=_text(cert.get("calibration_sha256")),
        training_dataset_hash=_text(receipt.get("training_dataset_hash")),
        training_code_sha=_text(receipt.get("training_code_sha")),
        training_sample_n=_first_value(
            receipt, keys=("training_sample_n", "training_rows")
        ),
        fitted_model_present=bool(
            _text(cert.get("artifact_id"))
            or _text(cert.get("artifact_sha256"))
            or _text(cert.get("model_version"))
        ),
        forward_validation_sample_n=_first_value(
            receipt, keys=("forward_validation_sample_n", "forward_prediction_n")
        ),
        forward_settled_n=receipt.get("forward_settled_n"),
        calibration_status=_text(calibration_status),
        calibration_certified_pass=(
            True
            if _upper(calibration_status) in {"CALIBRATION_CERTIFIED_PASS", "PASS"}
            else None
        ),
        calibration_metrics=calibration_metrics,
        calibration_policy=(
            _as_mapping(receipt.get("calibration_policy")) or None
        ),
        calibration_cohort=_text(
            _first_value(
                receipt,
                cert,
                keys=("calibration_cohort", "calibration_cohort_id"),
            )
        ),
        calibration_method=_text(
            _first_value(receipt, cert, keys=("calibration_method",))
        ),
        deterministic_replay_ready=receipt.get("deterministic_replay_ready"),
        replay_status=_text(receipt.get("replay_status")),
        leakage_free=receipt.get("leakage_free"),
        leakage_status=_text(receipt.get("leakage_status")),
        leakage_result=_as_mapping(receipt.get("leakage_result")) or None,
        chronology_valid=receipt.get("chronology_valid"),
        chronology_status=_text(receipt.get("chronology_status")),
        chronology_result=_as_mapping(receipt.get("chronology_result")) or None,
        independent_review_status=review_status,
        independent_reviewer=reviewer,
        certification_id=_text(cert.get("certification_id")),
        certification_evidence_hash=evidence_hash,
        registry_source_attestation=_issue_source_attestation(
            source_id=source_id,
            source_kind=SOURCE_KIND,
            table=TEAM_CERT_TABLE,
        ),
        evidence_source=source_id,
        notes=TEAM_EVENT_GATE6_SOURCE_LIMITATIONS,
        can_execute=False,
    )


class ReadOnlyProductionEvidenceSource:
    """SELECT-only production source with fixed table/column allow-lists."""

    source_id = SOURCE_ID
    source_kind = SOURCE_KIND
    read_only = True

    def __init__(
        self,
        db: Any = None,
        *,
        db_factory: Callable[[], Any] | None = None,
        source_id: str | None = None,
        max_rows: int | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> None:
        if db is None and db_factory is None:
            db_factory = _create_supabase_client_from_env
        self._db = db
        self._db_factory = db_factory
        self.source_id = _text(source_id) or SOURCE_ID
        if max_rows is not None and (
            isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 1
        ):
            raise ValueError("max_rows must be a positive integer when provided")
        if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
            raise ValueError("page_size must be a positive integer")
        self.max_rows = max_rows
        self.page_size = page_size

    def _client(self) -> Any:
        if self._db is not None:
            return self._db
        factory = self._db_factory
        try:
            client = factory()
        except ProductionEvidenceSourceError:
            raise
        except Exception as exc:
            raise ProductionEvidenceSourceUnavailable(
                table="SUPABASE_CLIENT",
                error_type=type(exc).__name__,
            ) from exc
        if client is None:
            raise ProductionEvidenceSourceUnavailable(
                table="SUPABASE_CLIENT",
                error_type="CLIENT_UNAVAILABLE",
            )
        self._db = client
        return client

    def load(self) -> ProductionEvidenceLoadResult:
        db = self._client()
        artifact_rows = _read_rows(
            db,
            table=PROP_ARTIFACT_TABLE,
            columns=PROP_ARTIFACT_FIELDS,
            filters=(("provider_identity", PROP_PROVIDER_IDENTITY),),
            order_columns=("created_at", "artifact_id"),
            page_size=self.page_size,
            max_rows=self.max_rows,
        )
        health_rows = _read_rows(
            db,
            table=PROP_HEALTH_TABLE,
            columns=PROP_HEALTH_FIELDS,
            order_columns=("captured_at", "snapshot_id"),
            page_size=self.page_size,
            max_rows=self.max_rows,
        )
        team_rows = _read_rows(
            db,
            table=TEAM_CERT_TABLE,
            columns=TEAM_CERT_FIELDS,
            order_columns=("created_at", "certification_id"),
            page_size=self.page_size,
            max_rows=self.max_rows,
        )
        raw_receipts = _read_rows(
            db,
            table=ACTION_RECEIPT_TABLE,
            columns=ACTION_RECEIPT_FIELDS,
            order_columns=("created_at", "receipt_id"),
            page_size=self.page_size,
            max_rows=self.max_rows,
        )
        raw_terminal_rows = _read_rows(
            db,
            table=TERMINAL_RESULT_TABLE,
            columns=TERMINAL_RESULT_FIELDS,
            order_columns=("updated_at", "run_id", "row_key"),
            page_size=self.page_size,
            max_rows=self.max_rows,
        )

        receipts_by_route: dict[tuple[str, str], list[dict[str, Any]]] = {}
        receipt_attestations_by_route: dict[
            tuple[str, str], list[ReadOnlySourceAttestation]
        ] = {}
        receipts_skipped = 0
        for raw in raw_receipts:
            receipt = _project_receipt(raw)
            sport = normalize_prop_sport(_upper(receipt.get("sport")))
            raw_stat = _text(receipt.get("stat_type"))
            if not sport or not raw_stat:
                receipts_skipped += 1
                continue
            stat = normalize_prop_stat(sport, raw_stat)
            if not stat:
                receipts_skipped += 1
                continue
            route_key = (sport, stat)
            receipts_by_route.setdefault(route_key, []).append(receipt)
            attestation = _issue_bound_source_attestation(
                source_id=self.source_id,
                source_kind=self.source_kind,
                table=ACTION_RECEIPT_TABLE,
                route_id=f"PLAYER_PROP:{sport}:{stat}",
                payload=receipt,
            )
            if attestation is not None:
                receipt_attestations_by_route.setdefault(route_key, []).append(
                    attestation
                )

        terminals_by_route: dict[tuple[str, str], list[dict[str, Any]]] = {}
        terminal_attestations_by_route: dict[
            tuple[str, str], list[ReadOnlySourceAttestation]
        ] = {}
        terminal_rows_skipped = 0
        for raw in raw_terminal_rows:
            terminal = _project_terminal_result(raw)
            if terminal is None:
                terminal_rows_skipped += 1
                continue
            sport = normalize_prop_sport(_upper(raw.get("sport")))
            raw_stat = _text(raw.get("stat_type"))
            if not sport or not raw_stat:
                terminal_rows_skipped += 1
                continue
            stat = normalize_prop_stat(sport, raw_stat)
            if not stat:
                terminal_rows_skipped += 1
                continue
            route_key = (sport, stat)
            terminals_by_route.setdefault(route_key, []).append(terminal)
            attestation = _issue_bound_source_attestation(
                source_id=self.source_id,
                source_kind=self.source_kind,
                table=TERMINAL_RESULT_TABLE,
                route_id=f"PLAYER_PROP:{sport}:{stat}",
                payload=terminal,
            )
            if attestation is not None:
                terminal_attestations_by_route.setdefault(route_key, []).append(
                    attestation
                )

        artifact_map, artifacts_skipped = _best_artifact_rows(artifact_rows)
        health_map = _artifact_health_map(health_rows)

        observations: list[CertificationRouteEvidence] = []
        for route_key, artifact in sorted(artifact_map.items()):
            snapshot_key = (
                route_key[0],
                route_key[1],
                _text(artifact.get("model_artifact_version")) or "",
                _normalize_checksum_compare(artifact.get("artifact_checksum")),
            )
            snapshot = (
                health_map.get(snapshot_key)
                if snapshot_key[2] and snapshot_key[3]
                else None
            )
            evidence = _prop_evidence(
                artifact,
                snapshot,
                source_id=self.source_id,
                receipts=tuple(receipts_by_route.get(route_key, ())),
                terminals=tuple(terminals_by_route.get(route_key, ())),
                receipt_attestations=tuple(
                    receipt_attestations_by_route.get(route_key, ())
                ),
                terminal_attestations=tuple(
                    terminal_attestations_by_route.get(route_key, ())
                ),
            )
            observations.append(evidence)

        team_map, team_skipped = _best_team_certifications(team_rows)
        for _, cert in sorted(team_map.items()):
            observations.append(_team_evidence(cert, source_id=self.source_id))

        metadata = {
            "source_id": self.source_id,
            "source_kind": self.source_kind,
            "read_only": True,
            "query_mode": "SELECT_ONLY",
            "tables": {
                "prop_registry": PROP_ARTIFACT_TABLE,
                "prop_lifecycle_health": PROP_HEALTH_TABLE,
                "team_event_registry": TEAM_CERT_TABLE,
                "action_receipts": ACTION_RECEIPT_TABLE,
                "terminal_results": TERMINAL_RESULT_TABLE,
            },
            "row_counts": {
                "prop_artifact_rows": len(artifact_rows),
                "prop_lifecycle_health_rows": len(health_rows),
                "team_event_certification_rows": len(team_rows),
                "action_receipt_rows": len(raw_receipts),
                "terminal_result_rows": len(raw_terminal_rows),
                "observations": len(observations),
            },
            "skipped_row_counts": {
                "prop_artifact_rows": artifacts_skipped,
                "team_event_certification_rows": team_skipped,
                "action_receipt_rows": receipts_skipped,
                "terminal_result_rows": terminal_rows_skipped,
            },
            "pagination": {
                "mode": "RANGE_SELECT_WITH_UNIQUE_TIEBREAKERS",
                "page_size": self.page_size,
                "row_limit": self.max_rows,
                "truncated": False,
            },
            "gate6_source_limitations": {
                "TEAM_EVENT": list(TEAM_EVENT_GATE6_SOURCE_LIMITATIONS),
            },
            "can_execute": CAN_EXECUTE,
        }
        return ProductionEvidenceLoadResult(
            observations=tuple(observations),
            metadata=metadata,
        )


__all__ = [
    "ACTION_RECEIPT_TABLE",
    "PROP_ARTIFACT_TABLE",
    "PROP_HEALTH_TABLE",
    "ReadOnlyProductionEvidenceSource",
    "SOURCE_ID",
    "SOURCE_KIND",
    "TEAM_CERT_TABLE",
    "TERMINAL_RESULT_TABLE",
]
