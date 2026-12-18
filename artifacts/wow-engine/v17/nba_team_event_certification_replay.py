"""Read-only NBA team/event artifact, calibrator and pregame-corpus replay.

This lane replays the persisted fitted artifact against its untouched chronological
holdout. It separately audits the persisted calibrator and source/feature corpus.
A successful numerical replay is evidence for independent review only: it never
certifies, promotes, activates, registers, publishes, ranks or executes a model.
"""
from __future__ import annotations
from v17.multisport_team_event_calibration import (
    calibration_payload_sha256, CalibrationArtifactDigestError,
)


import hashlib
import json
import math
from dataclasses import replace
from datetime import date, datetime, time, timezone
from types import SimpleNamespace
from typing import Any, Iterable, Mapping

from basketball_specialist_pipeline import (
    _training_dataset_identity,
    _walk_forward_raw,
    evaluate_untouched_calibrated_holdout,
)
from calibration import phase_b_platt
from basketball_team_event_specialist import (
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    MODEL_FAMILY,
    FeatureRow,
    LogisticArtifact,
    MIN_PRIOR_GAMES,
    TrainingGame,
    build_pregame_features,
)
from nba_fit_corpus_window import NBA_STD_LAST3_SEASONS, NbaFitCorpusError

from v17.nba_raw_source_extractor import (
    NbaRawSourceExtractorError,
    admit_schedule_rows as _admit_raw_schedule_rows,
    index_raw_rows_by_game_id,
    source_payload_sha256 as _raw_source_payload_sha256,
)
from v17.nba_team_event_source_payload_archive import (
    evaluate_corpus_source_payload_provenance,
    read_source_payload_archives,
)
from v17.nba_raw_source_storage import (
    BINDING_FIELDS as RAW_SOURCE_BINDING_FIELDS,
    BINDING_TABLE as RAW_SOURCE_BINDING_TABLE,
    DATASET as RAW_SOURCE_DATASET,
    MAX_RAW_SOURCE_BYTES,
    NbaRawSourceStorageError,
    PROVIDER as RAW_SOURCE_PROVIDER,
    RAW_BUCKET,
    SNAPSHOT_FIELDS as RAW_SOURCE_SNAPSHOT_FIELDS,
    SNAPSHOT_TABLE as RAW_SOURCE_SNAPSHOT_TABLE,
    canonical_source_url,
    object_key,
    resolve_allowlisted_extractor,
)

CAN_EXECUTE = False
SPORT = "NBA"
PAGE_SIZE = 1000
MAX_CORPUS_ROWS = 50000

ARTIFACT_TABLE = "wow_basketball_team_event_model_artifacts"
CALIBRATOR_TABLE = "wow_basketball_team_event_calibrators"
CERTIFICATION_TABLE = "wow_basketball_team_event_certification"
IMMUTABLE_CERTIFICATION_TABLE = "wow_team_event_specialist_certifications"
TRAINING_TABLE = "wow_nba_training_games"
FEATURE_TABLE = "wow_nba_pregame_feature_rows"
FORWARD_SHADOW_TABLE = "wow_nba_candidate_forward_shadow"
FORWARD_VERIFIED_GRADE_TABLE = "wow_nba_candidate_forward_verified_grades"

ARTIFACT_FIELDS = (
    "artifact_id,sport,model_family,model_artifact_version,feature_schema_version,"
    "artifact_format,artifact_payload,artifact_checksum,training_row_count,train_start_date,"
    "train_end_date,holdout_row_count,holdout_brier,holdout_log_loss,holdout_accuracy,"
    "promoted,active,certified_at,created_at,"
    "calibrator_id,ordered_corpus_manifest_sha256"
)
CALIBRATOR_FIELDS = (
    "calibrator_id,sport,calibrator_version,model_artifact_version,calibration_method,"
    "coefficients,calibration_row_count,brier,log_loss,ece,calibration_bias,promoted,active,created_at,"
    "calibration_artifact_payload,calibration_artifact_sha256"
)
CERTIFICATION_FIELDS = (
    "sport,capability_status,reason_code,model_artifact_version,calibrator_version,"
    "corpus_rows,settled_rows,certification_notes,updated_at"
)
IMMUTABLE_CERTIFICATION_FIELDS = (
    "certification_id,model_version,artifact_sha256,calibration_sha256,"
    "independent_verification_status,certification_status,probability_publishable,can_execute"
)
TRAINING_FIELDS = (
    "game_id,season,game_date,status,home_team_id,away_team_id,home_score,away_score,home_win,"
    "source_provider,source_endpoint,source_retrieved_at,source_payload_sha256,settled,scheduled_start_utc"
)
# Independent tipoff/settlement proofs. Dedicated receipt table is optional;
# self-asserted training-row columns are never attestation. Existing trusted
# capture attestations may supply EVENT_START only when genuinely matched.
ATTESTATION_RECEIPT_TABLE = "wow_nba_training_attestation_receipts"
ATTESTATION_RECEIPT_FIELDS = (
    "receipt_id,kind,game_id,producer,retrieved_at,attested_at,payload,payload_sha256"
)
SOURCE_CAPTURE_ATTESTATION_TABLE = "wow_v17_source_capture_attestations"
SOURCE_CAPTURE_ATTESTATION_FIELDS = (
    "attestation_id,received_at,sport,official_event_id,event_start_time_utc,"
    "source_snapshot_id,source_raw_sha256,feature_payload_sha256,attestation_policy,"
    "can_execute"
)
TRUSTED_EVENT_START_PRODUCERS = frozenset(
    {
        "SPORTSDATAVERSE_ESPN_EVENT_START_V1",
        "SUPABASE_SERVER_CLOCK_RECEIPT_V1",
    }
)
TRUSTED_SETTLEMENT_PRODUCERS = frozenset(
    {"SPORTSDATAVERSE_ESPN_OFFICIAL_SETTLEMENT_V1"}
)
ATTESTATION_INVENTORY_ABSENT = "ATTESTATION_RECEIPT_TABLE_ABSENT"
ATTESTATION_INVENTORY_READ_ERROR = "ATTESTATION_RECEIPT_READ_ERROR"
ATTESTATION_INVENTORY_EMPTY = "ATTESTATION_RECEIPTS_EMPTY"
ATTESTATION_INVENTORY_READY = "ATTESTATION_RECEIPTS_LOADED"
RAW_SOURCE_SNAPSHOT_INVENTORY_ABSENT = "RAW_SOURCE_SNAPSHOTS_TABLE_ABSENT"
RAW_SOURCE_SNAPSHOT_INVENTORY_READ_ERROR = "RAW_SOURCE_SNAPSHOTS_READ_ERROR"
RAW_SOURCE_SNAPSHOT_INVENTORY_EMPTY = "RAW_SOURCE_SNAPSHOTS_EMPTY"
RAW_SOURCE_SNAPSHOT_INVENTORY_READY = "RAW_SOURCE_SNAPSHOTS_LOADED"
RAW_SOURCE_BINDING_INVENTORY_ABSENT = "RAW_SOURCE_BINDINGS_TABLE_ABSENT"
RAW_SOURCE_BINDING_INVENTORY_READ_ERROR = "RAW_SOURCE_BINDINGS_READ_ERROR"
RAW_SOURCE_BINDING_INVENTORY_EMPTY = "RAW_SOURCE_BINDINGS_EMPTY"
RAW_SOURCE_BINDING_INVENTORY_READY = "RAW_SOURCE_BINDINGS_LOADED"
# Owner-set raw-byte replay cutover. Rows from this NBA release season forward
# must pass raw verification; earlier seasons stay in the full replay corpus
# but do not block the two source payload flags. Never derive this from
# snapshot rows. The cutover and exact evaluated/excluded cohort are bound to
# the release evidence digest included in replay_evidence_sha256.
RAW_SOURCE_REPLAY_CUTOVER_SEASON = 2027
RAW_SOURCE_REPLAY_SCOPE_POLICY = "EXPLICIT_CUTOVER_SEASON_V1"
# Approved W3STD_2024_2026 candidates replay only the fixed 2024-2026 fit
# window. Their raw-evidence scope is that exact approved season set (derived
# from the pinned regime, never from snapshot rows), because the global 2027
# cutover would exclude every row in their evaluated corpus.
RAW_SOURCE_APPROVED_WINDOW_SCOPE_POLICY = "APPROVED_FIT_WINDOW_V1"
RAW_SOURCE_RELEASE_EVIDENCE_SCHEMA_VERSION = (
    "NBA_RAW_SOURCE_RELEASE_EVIDENCE_V1"
)
RAW_SOURCE_PROOF_NONE = "NO_RAW_SOURCE_PROOF"
RAW_SOURCE_PROOF_PROSPECTIVE = "PROSPECTIVE_COHORT_PROOF"
RAW_SOURCE_PROOF_HISTORICAL = "HISTORICAL_CORPUS_PROOF"
REQUIRED_CANDIDATE_BINDING_KEYS = (
    "model_artifact_id",
    "model_artifact_version",
    "artifact_checksum",
    "calibrator_id",
    "calibrator_version",
    "calibrator_digest",
    "feature_schema_version",
    "dataset_hash",
    "code_hash",
    "ordered_corpus_manifest_sha256",
)
FEATURE_FIELDS = (
    "game_id,as_of,feature_schema_version,home_games_prior,away_games_prior,"
    "feature_payload,feature_payload_sha256"
)


def _is_sha256(value: Any) -> bool:
    token = str(value or "").strip().lower()
    return len(token) == 64 and all(char in "0123456789abcdef" for char in token)


def _is_strict_lower_sha256(value: Any) -> bool:
    return bool(
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _aware_timestamp(value: Any) -> datetime | None:
    token = str(value or "").strip()
    if not token:
        return None
    try:
        parsed = datetime.fromisoformat(token.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _canonical_payload_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def candidate_binding_complete(binding: Mapping[str, Any] | None) -> bool:
    """True only when every required candidate identity field is non-empty."""
    if not isinstance(binding, Mapping) or not binding:
        return False
    for key in REQUIRED_CANDIDATE_BINDING_KEYS:
        value = str(binding.get(key) or "").strip()
        if not value:
            return False
        if key in {
            "artifact_checksum",
            "calibrator_digest",
            "dataset_hash",
            "code_hash",
            "ordered_corpus_manifest_sha256",
        } and not _is_sha256(value):
            return False
    return True


def _resolve_candidate_replay_evidence(
    *,
    candidate_scoped: bool,
    binding: Mapping[str, Any],
    certification_row: Mapping[str, Any] | None,
    artifact_row: Mapping[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Return holdout/calibration notes bound to the selected replay subject.

    Candidate-scoped replay must never borrow the sport-wide incumbent
    ``certification_notes``. Evidence travels with the candidate binding or the
    candidate artifact payload only; missing evidence fails closed.
    """
    if not candidate_scoped:
        notes = (
            certification_row.get("certification_notes")
            if isinstance(certification_row, Mapping)
            else {}
        )
        notes = dict(notes) if isinstance(notes, Mapping) else {}
        return notes, True

    notes = binding.get("certification_notes")
    if isinstance(notes, Mapping) and notes:
        return dict(notes), True

    holdout = binding.get("untouched_holdout_evidence")
    if isinstance(holdout, Mapping) and holdout:
        return {
            "calibration_training_cutoff": binding.get("calibration_training_cutoff"),
            "calibration_training_rows": binding.get("calibration_training_rows"),
            "calibration_holdout_overlap_rows": binding.get(
                "calibration_holdout_overlap_rows"
            ),
            "untouched_holdout_evidence": dict(holdout),
        }, True

    payload = artifact_row.get("artifact_payload")
    if isinstance(payload, Mapping):
        embedded_notes = payload.get("certification_notes")
        if isinstance(embedded_notes, Mapping) and embedded_notes:
            # Only accept embedded notes that name this exact artifact version.
            embedded_version = str(
                embedded_notes.get("model_artifact_version")
                or (embedded_notes.get("untouched_holdout_evidence") or {}).get(
                    "model_artifact_version"
                )
                or payload.get("model_artifact_version")
                or ""
            ).strip()
            artifact_version = str(
                artifact_row.get("model_artifact_version") or ""
            ).strip()
            if embedded_version and embedded_version == artifact_version:
                return dict(embedded_notes), True
        embedded_holdout = payload.get("untouched_holdout_evidence")
        if isinstance(embedded_holdout, Mapping) and embedded_holdout:
            embedded_version = str(
                embedded_holdout.get("model_artifact_version")
                or payload.get("model_artifact_version")
                or ""
            ).strip()
            artifact_version = str(
                artifact_row.get("model_artifact_version") or ""
            ).strip()
            if embedded_version and embedded_version == artifact_version:
                return {
                    "calibration_training_cutoff": payload.get(
                        "calibration_training_cutoff"
                    ),
                    "calibration_training_rows": payload.get("calibration_training_rows"),
                    "calibration_holdout_overlap_rows": payload.get(
                        "calibration_holdout_overlap_rows"
                    ),
                    "untouched_holdout_evidence": dict(embedded_holdout),
                    "model_artifact_version": artifact_version,
                }, True
    return {}, False


def _event_start_identity_payload(row: Mapping[str, Any]) -> dict[str, str]:
    return {
        "kind": "EVENT_START",
        "game_id": str(row.get("game_id") or "").strip(),
        "scheduled_start_utc": str(row.get("scheduled_start_utc") or "").strip(),
        "home_team_id": str(row.get("home_team_id") or "").strip(),
        "away_team_id": str(row.get("away_team_id") or "").strip(),
    }


def _settlement_identity_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "kind": "OFFICIAL_SETTLEMENT",
        "game_id": str(row.get("game_id") or "").strip(),
        "scheduled_start_utc": str(row.get("scheduled_start_utc") or "").strip(),
        "home_team_id": str(row.get("home_team_id") or "").strip(),
        "away_team_id": str(row.get("away_team_id") or "").strip(),
        "home_score": row.get("home_score"),
        "away_score": row.get("away_score"),
        "home_win": row.get("home_win"),
    }


def _event_start_independently_attested(
    row: Mapping[str, Any],
    receipt: Mapping[str, Any] | None = None,
    *,
    reused_receipt_ids: set[str] | None = None,
) -> bool:
    """True only when an independent immutable tipoff receipt verifies.

    Self-asserted training-row metadata is never sufficient. Missing receipts
    retain typed HOLD (False).
    """
    tipoff = _aware_timestamp(row.get("scheduled_start_utc"))
    if tipoff is None or not isinstance(receipt, Mapping):
        return False
    receipt_id = str(receipt.get("receipt_id") or "").strip()
    if not receipt_id or (reused_receipt_ids and receipt_id in reused_receipt_ids):
        return False
    producer = str(receipt.get("producer") or "").strip()
    if producer not in TRUSTED_EVENT_START_PRODUCERS:
        return False
    if str(receipt.get("kind") or "").strip().upper() != "EVENT_START":
        return False
    if str(receipt.get("game_id") or "").strip() != str(row.get("game_id") or "").strip():
        return False
    retrieved_at = _aware_timestamp(receipt.get("retrieved_at"))
    if retrieved_at is None or retrieved_at >= tipoff:
        return False
    payload = receipt.get("payload")
    if not isinstance(payload, Mapping):
        return False
    expected = _event_start_identity_payload(row)
    if dict(payload) != expected:
        return False
    declared = str(receipt.get("payload_sha256") or "").strip().lower()
    recomputed = _canonical_payload_sha256(expected)
    return _is_sha256(declared) and declared == recomputed


def _official_settlement_attested(
    row: Mapping[str, Any],
    receipt: Mapping[str, Any] | None = None,
    *,
    reused_receipt_ids: set[str] | None = None,
) -> bool:
    """True only when an independent immutable settlement receipt verifies.

    ``settled=true`` and self-asserted row columns are never sufficient.
    """
    if row.get("settled") is not True or not isinstance(receipt, Mapping):
        return False
    receipt_id = str(receipt.get("receipt_id") or "").strip()
    if not receipt_id or (reused_receipt_ids and receipt_id in reused_receipt_ids):
        return False
    producer = str(receipt.get("producer") or "").strip()
    if producer not in TRUSTED_SETTLEMENT_PRODUCERS:
        return False
    if str(receipt.get("kind") or "").strip().upper() != "OFFICIAL_SETTLEMENT":
        return False
    if str(receipt.get("game_id") or "").strip() != str(row.get("game_id") or "").strip():
        return False
    try:
        home_score = int(row.get("home_score"))
        away_score = int(row.get("away_score"))
    except (TypeError, ValueError, OverflowError):
        return False
    if isinstance(row.get("home_score"), bool) or isinstance(row.get("away_score"), bool):
        return False
    # Winner-market settlements must be decisive; ties never attest.
    if home_score == away_score:
        return False
    if row.get("home_win") is not (home_score > away_score):
        return False
    tipoff = _aware_timestamp(row.get("scheduled_start_utc"))
    settled_at = _aware_timestamp(
        receipt.get("attested_at") or receipt.get("official_settlement_at")
    )
    # Settlement at or before tipoff is not authentic final evidence.
    if tipoff is None or settled_at is None or settled_at <= tipoff:
        return False
    payload = receipt.get("payload")
    if not isinstance(payload, Mapping):
        return False
    expected = _settlement_identity_payload(row)
    if dict(payload) != expected:
        return False
    declared = str(receipt.get("payload_sha256") or "").strip().lower()
    recomputed = _canonical_payload_sha256(expected)
    return _is_sha256(declared) and declared == recomputed


def _index_attestation_receipts(
    receipts: list[Mapping[str, Any]] | None,
) -> tuple[dict[tuple[str, str], dict[str, Any]], set[str]]:
    """Index receipts by (game_id, kind); record reused receipt IDs."""
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    seen_ids: dict[str, tuple[str, str]] = {}
    reused: set[str] = set()
    for raw in receipts or []:
        if not isinstance(raw, Mapping):
            continue
        receipt_id = str(raw.get("receipt_id") or "").strip()
        kind = str(raw.get("kind") or "").strip().upper()
        game_id = str(raw.get("game_id") or "").strip()
        if not receipt_id or not kind or not game_id:
            continue
        key = (game_id, kind)
        if receipt_id in seen_ids and seen_ids[receipt_id] != key:
            reused.add(receipt_id)
        seen_ids[receipt_id] = key
        # Ambiguous duplicate for same game/kind fails closed for that slot.
        if key in by_key:
            reused.add(receipt_id)
            reused.add(str(by_key[key].get("receipt_id") or "").strip())
            continue
        by_key[key] = dict(raw)
    return by_key, reused


def _is_undefined_relation(exc: BaseException) -> bool:
    text = f"{getattr(exc, 'code', '')} {exc}".lower()
    return (
        "undefined_table" in text
        or "does not exist" in text
        or "42p01" in text
        or "could not find the table" in text
    )


def _read_dedicated_attestation_receipts(
    db: Any,
) -> tuple[list[dict[str, Any]], str]:
    """Load dedicated tipoff/settlement receipts with typed inventory status."""
    try:
        rows = _read_all(
            db,
            ATTESTATION_RECEIPT_TABLE,
            ATTESTATION_RECEIPT_FIELDS,
            order_by=("game_id", "receipt_id"),
        )
    except Exception as exc:  # noqa: BLE001 - classify absence vs transport failure
        if _is_undefined_relation(exc):
            return [], ATTESTATION_INVENTORY_ABSENT
        return [], ATTESTATION_INVENTORY_READ_ERROR
    if not rows:
        return [], ATTESTATION_INVENTORY_EMPTY
    return rows, ATTESTATION_INVENTORY_READY


def _source_capture_event_start_receipts(
    db: Any,
) -> tuple[list[dict[str, Any]], str]:
    """Map genuine NBA source-capture rows to EVENT_START receipts only.

    This store has no settlement payload/scores; settlement remains HOLD unless
    an independent settlement receipt exists. Historical rows that do not match
    a training game tipoff identity are not reconstructed or backdated.
    """
    try:
        rows = _read_all(
            db,
            SOURCE_CAPTURE_ATTESTATION_TABLE,
            SOURCE_CAPTURE_ATTESTATION_FIELDS,
            order_by=("official_event_id", "attestation_id"),
        )
    except Exception as exc:  # noqa: BLE001
        if _is_undefined_relation(exc):
            return [], "SOURCE_CAPTURE_ATTESTATION_TABLE_ABSENT"
        return [], "SOURCE_CAPTURE_ATTESTATION_READ_ERROR"
    receipts: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, Mapping):
            continue
        if str(raw.get("sport") or "").strip().upper() != SPORT:
            continue
        if raw.get("can_execute") is True:
            continue
        game_id = str(raw.get("official_event_id") or "").strip()
        tip = str(raw.get("event_start_time_utc") or "").strip()
        received = str(raw.get("received_at") or "").strip()
        policy = str(raw.get("attestation_policy") or "").strip()
        raw_sha = str(raw.get("source_raw_sha256") or "").strip().lower()
        if not game_id or not tip or not received or not _is_sha256(raw_sha):
            continue
        if policy not in TRUSTED_EVENT_START_PRODUCERS:
            continue
        tipoff = _aware_timestamp(tip)
        retrieved = _aware_timestamp(received)
        if tipoff is None or retrieved is None or retrieved >= tipoff:
            continue
        # Capture store has tipoff + hashes but no team/settlement fields.
        # Keep metadata only; corpus adaptation rebuilds the EVENT_START payload
        # against the matching training row tip/teams, or leaves HOLD.
        receipts.append(
            {
                "receipt_id": str(raw.get("attestation_id") or "").strip(),
                "kind": "EVENT_START",
                "game_id": game_id,
                "producer": policy,
                "retrieved_at": retrieved.isoformat(),
                "attested_at": retrieved.isoformat(),
                "source_raw_sha256": raw_sha,
                "event_start_time_utc": tipoff.isoformat(),
            }
        )
    if not receipts:
        return [], "SOURCE_CAPTURE_ATTESTATIONS_EMPTY_OR_UNMATCHED"
    return receipts, "SOURCE_CAPTURE_ATTESTATIONS_LOADED"


def _adapt_source_capture_receipt_to_row(
    row: Mapping[str, Any],
    capture_receipt: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Rebuild EVENT_START payload against the training-row tip/teams when tip matches."""
    tip = _aware_timestamp(row.get("scheduled_start_utc"))
    capture_tip = _aware_timestamp(capture_receipt.get("event_start_time_utc"))
    if tip is None or capture_tip is None or tip != capture_tip:
        return None
    if str(row.get("game_id") or "").strip() != str(
        capture_receipt.get("game_id") or ""
    ).strip():
        return None
    payload = _event_start_identity_payload(row)
    adapted = dict(capture_receipt)
    adapted["payload"] = payload
    adapted["payload_sha256"] = _canonical_payload_sha256(payload)
    return adapted


def _read_raw_source_inventory(
    db: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Load raw source snapshots/bindings with typed inventory statuses."""
    def read_table(
        table: str,
        fields: str,
        order_by: str,
        absent: str,
        read_error: str,
        empty: str,
        ready: str,
    ) -> tuple[list[dict[str, Any]], str]:
        try:
            rows = _read_all(db, table, fields, order_by=order_by)
        except Exception as exc:  # noqa: BLE001 - classify absence vs transport failure
            if _is_undefined_relation(exc):
                return [], absent
            return [], read_error
        if not rows:
            return [], empty
        return rows, ready

    snapshots, snapshot_status = read_table(
        RAW_SOURCE_SNAPSHOT_TABLE,
        RAW_SOURCE_SNAPSHOT_FIELDS,
        "snapshot_id",
        RAW_SOURCE_SNAPSHOT_INVENTORY_ABSENT,
        RAW_SOURCE_SNAPSHOT_INVENTORY_READ_ERROR,
        RAW_SOURCE_SNAPSHOT_INVENTORY_EMPTY,
        RAW_SOURCE_SNAPSHOT_INVENTORY_READY,
    )
    bindings, binding_status = read_table(
        RAW_SOURCE_BINDING_TABLE,
        RAW_SOURCE_BINDING_FIELDS,
        "game_id",
        RAW_SOURCE_BINDING_INVENTORY_ABSENT,
        RAW_SOURCE_BINDING_INVENTORY_READ_ERROR,
        RAW_SOURCE_BINDING_INVENTORY_EMPTY,
        RAW_SOURCE_BINDING_INVENTORY_READY,
    )
    return snapshots, bindings, {
        "raw_source_snapshot_inventory_status": snapshot_status,
        "raw_source_binding_inventory_status": binding_status,
        "raw_source_snapshot_row_count": len(snapshots),
        "raw_source_binding_row_count": len(bindings),
    }


def _is_missing_storage_object(exc: BaseException) -> bool:
    status = (
        getattr(exc, "status_code", None)
        or getattr(exc, "status", None)
        or getattr(exc, "statusCode", None)
    )
    code = str(getattr(exc, "code", "") or "").lower()
    text = str(exc).lower()
    if str(status) == "404" or code in {"404", "not_found"}:
        return True
    return any(
        token in text
        for token in ("not found", "no such object", "object not found", "404")
    )


def _raw_source_row_matches(
    extracted: Mapping[str, Any],
    game: Mapping[str, Any],
    snapshot: Mapping[str, Any],
) -> bool:
    """Compare source-derived identity/result fields, never acquisition claims."""
    if game.get("game_id") != extracted.get("game_id"):
        return False
    if game.get("settled") is not True:
        return False
    season = game.get("season")
    if (
        type(season) is not int
        or season != snapshot["season"]
        or extracted.get("season") != snapshot["season"]
    ):
        return False
    if str(game.get("game_date") or "")[:10] != extracted.get("game_date"):
        return False
    for key in ("home_team_id", "away_team_id", "status"):
        if str(game.get(key) or "") != str(extracted.get(key) or ""):
            return False
    for key in ("home_score", "away_score"):
        if type(game.get(key)) is not int or game.get(key) != extracted.get(key):
            return False
    if type(game.get("home_win")) is not bool or game.get("home_win") is not extracted.get("home_win"):
        return False
    if (
        game.get("source_provider") != snapshot["provider"]
        or extracted.get("source_provider") != snapshot["provider"]
    ):
        return False
    if (
        game.get("source_endpoint") != snapshot["source_url"]
        or extracted.get("source_endpoint") != snapshot["source_url"]
    ):
        return False
    return True


def _raw_source_cohort_sha256(rows: Iterable[Any]) -> str:
    """Bind an exact game cohort without relying on row order or metadata."""
    entries: list[list[str]] = []
    for row in rows:
        if isinstance(row, Mapping):
            game_id = str(row.get("game_id") or "").strip()
            season = row.get("season")
            season_token = (
                str(season) if type(season) is int else f"INVALID:{type(season).__name__}"
            )
        else:
            game_id = ""
            season_token = f"MALFORMED:{type(row).__name__}"
        entries.append([game_id, season_token])
    entries.sort()
    encoded = json.dumps(
        entries, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _verify_raw_source_snapshot_object(
    db: Any,
    snapshot: Mapping[str, Any],
) -> dict[str, Any]:
    """Read one raw object once and verify length, digest and byte parsing."""
    result: dict[str, Any] = {"blockers": [], "row_index": {}}
    try:
        key = object_key(snapshot["season"], snapshot["source_raw_sha256"])
    except NbaRawSourceStorageError:
        result["blockers"].append("RAW_SOURCE_OBJECT_KEY_INVALID")
        return result
    try:
        raw = db.storage.from_(RAW_BUCKET).download(key)
    except Exception as exc:  # noqa: BLE001 - unreadable object fails closed
        if _is_missing_storage_object(exc):
            result["blockers"].append("RAW_SOURCE_OBJECT_MISSING")
        else:
            result["blockers"].append("RAW_SOURCE_OBJECT_READ_ERROR")
        return result
    if raw is None:
        result["blockers"].append("RAW_SOURCE_OBJECT_MISSING")
        return result
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        result["blockers"].append("RAW_SOURCE_OBJECT_READ_ERROR")
        return result
    payload = bytes(raw)
    if not payload:
        result["blockers"].append("RAW_SOURCE_OBJECT_EMPTY")
        return result
    if len(payload) > MAX_RAW_SOURCE_BYTES:
        result["blockers"].append("RAW_SOURCE_OBJECT_OVERSIZE")
        return result
    if len(payload) != snapshot["raw_byte_count"]:
        result["blockers"].append("RAW_SOURCE_OBJECT_LENGTH_MISMATCH")
        return result
    if hashlib.sha256(payload).hexdigest() != snapshot["source_raw_sha256"]:
        result["blockers"].append("RAW_SOURCE_OBJECT_DIGEST_MISMATCH")
        return result
    try:
        result["row_index"] = index_raw_rows_by_game_id(payload)
    except NbaRawSourceExtractorError:
        result["blockers"].append("RAW_SOURCE_EXTRACTOR_FAILED")
    return result


def _verify_raw_source_evidence(
    db: Any,
    games: list[dict[str, Any]] | None,
    snapshots: list[Mapping[str, Any]] | None,
    bindings: list[Mapping[str, Any]] | None,
    inventory: Mapping[str, Any] | None = None,
    *,
    scope_seasons: Iterable[int] | None = None,
) -> dict[str, Any]:
    """Read-only verification of raw bytes, snapshots, bindings and rows.

    Both summary flags become true only when the in-scope game set is non-empty
    and every row passes every check. Default scope is fixed by
    ``RAW_SOURCE_REPLAY_CUTOVER_SEASON``; snapshot rows never move it. An
    approved-window candidate may pass the pinned approved ``scope_seasons``
    instead, which also binds a distinct scope policy. Earlier seasons stay in
    the full replay corpus but do not block default-scope flags. Empty or
    malformed evidence never passes.
    """
    approved_window_scope = scope_seasons is not None
    scope_seasons_tuple: tuple[int, ...] | None = None
    valid_scope_seasons = True
    if approved_window_scope:
        try:
            scope_seasons_tuple = tuple(scope_seasons or ())
        except TypeError:
            scope_seasons_tuple = ()
        valid_scope_seasons = bool(
            scope_seasons_tuple
            and all(
                type(season) is int and season > 0
                for season in scope_seasons_tuple
            )
        )
        scope_policy = RAW_SOURCE_APPROVED_WINDOW_SCOPE_POLICY
        scope_min_season = (
            min(scope_seasons_tuple) if valid_scope_seasons else None
        )
    else:
        scope_policy = RAW_SOURCE_REPLAY_SCOPE_POLICY
        scope_min_season = RAW_SOURCE_REPLAY_CUTOVER_SEASON
    corpus_game_rows = list(games or [])

    def _in_scope(game: Any) -> bool:
        if not isinstance(game, Mapping):
            return True
        season = game.get("season")
        if approved_window_scope:
            return bool(
                valid_scope_seasons
                and (
                    type(season) is not int
                    or season in scope_seasons_tuple
                )
            )
        return type(season) is not int or season >= scope_min_season

    game_rows = [game for game in corpus_game_rows if _in_scope(game)]
    excluded_rows = [game for game in corpus_game_rows if not _in_scope(game)]
    full_corpus_rows = len(corpus_game_rows)
    out_of_scope = len(excluded_rows)
    blocker_counts: dict[str, int] = {}

    def add(code: str, count: int = 1) -> None:
        blocker_counts[code] = blocker_counts.get(code, 0) + count

    inventory_map = dict(inventory or {})
    snapshot_status = str(
        inventory_map.get("raw_source_snapshot_inventory_status")
        or (
            RAW_SOURCE_SNAPSHOT_INVENTORY_READY
            if snapshots
            else RAW_SOURCE_SNAPSHOT_INVENTORY_EMPTY
        )
    )
    binding_status = str(
        inventory_map.get("raw_source_binding_inventory_status")
        or (
            RAW_SOURCE_BINDING_INVENTORY_READY
            if bindings
            else RAW_SOURCE_BINDING_INVENTORY_EMPTY
        )
    )
    for status in (snapshot_status, binding_status):
        if status in {
            RAW_SOURCE_SNAPSHOT_INVENTORY_ABSENT,
            RAW_SOURCE_SNAPSHOT_INVENTORY_READ_ERROR,
            RAW_SOURCE_BINDING_INVENTORY_ABSENT,
            RAW_SOURCE_BINDING_INVENTORY_READ_ERROR,
        }:
            add(status)

    # Index and validate snapshot rows without trusting stored metadata.
    snapshot_groups: dict[str, list[dict[str, Any]]] = {}
    for raw in snapshots or []:
        if not isinstance(raw, Mapping):
            add("RAW_SOURCE_SNAPSHOT_MALFORMED")
            continue
        snapshot_id = raw.get("snapshot_id")
        if not isinstance(snapshot_id, str) or not snapshot_id.strip():
            add("RAW_SOURCE_SNAPSHOT_MALFORMED")
            continue
        snapshot_groups.setdefault(snapshot_id, []).append(dict(raw))

    snapshot_by_id: dict[str, dict[str, Any]] = {}
    invalid_snapshot_reasons: dict[str, str] = {}
    natural_keys: dict[tuple[Any, ...], list[str]] = {}
    for snapshot_id, rows in snapshot_groups.items():
        if len(rows) != 1:
            invalid_snapshot_reasons[snapshot_id] = "RAW_SOURCE_SNAPSHOTS_DUPLICATE"
            add("RAW_SOURCE_SNAPSHOTS_DUPLICATE")
            continue
        snapshot = rows[0]
        season = snapshot.get("season")
        valid_season = type(season) is int and season > 0
        valid = bool(
            snapshot.get("provider") == RAW_SOURCE_PROVIDER
            and snapshot.get("dataset") == RAW_SOURCE_DATASET
            and valid_season
            and snapshot.get("source_url") == canonical_source_url(season)
            and _is_strict_lower_sha256(snapshot.get("source_raw_sha256"))
            and type(snapshot.get("raw_byte_count")) is int
            and 1 <= snapshot.get("raw_byte_count") <= MAX_RAW_SOURCE_BYTES
            and snapshot.get("can_execute") is False
        )
        if not valid:
            invalid_snapshot_reasons[snapshot_id] = "RAW_SOURCE_SNAPSHOT_MALFORMED"
            add("RAW_SOURCE_SNAPSHOT_MALFORMED")
            continue
        natural = (
            snapshot["provider"],
            snapshot["dataset"],
            season,
            snapshot["source_raw_sha256"],
        )
        natural_keys.setdefault(natural, []).append(snapshot_id)
        snapshot_by_id[snapshot_id] = snapshot
    for ids in natural_keys.values():
        if len(ids) > 1:
            add("RAW_SOURCE_SNAPSHOTS_DUPLICATE")
            for snapshot_id in ids:
                invalid_snapshot_reasons[snapshot_id] = "RAW_SOURCE_SNAPSHOTS_DUPLICATE"
                snapshot_by_id.pop(snapshot_id, None)

    # Index and validate binding rows. Duplicates and malformed rows fail closed.
    binding_groups: dict[str, list[dict[str, Any]]] = {}
    for raw in bindings or []:
        if not isinstance(raw, Mapping):
            add("RAW_SOURCE_BINDING_MALFORMED")
            continue
        game_id = raw.get("game_id")
        if not isinstance(game_id, str) or not game_id.strip() or len(game_id) > 128:
            add("RAW_SOURCE_BINDING_MALFORMED")
            continue
        binding_groups.setdefault(game_id, []).append(dict(raw))

    binding_by_game: dict[str, dict[str, Any]] = {}
    invalid_binding_games: dict[str, str] = {}
    for game_id, rows in binding_groups.items():
        if len(rows) != 1:
            invalid_binding_games[game_id] = "RAW_SOURCE_BINDINGS_DUPLICATE"
            add("RAW_SOURCE_BINDINGS_DUPLICATE")
            continue
        binding = rows[0]
        valid = bool(
            isinstance(binding.get("snapshot_id"), str)
            and binding.get("snapshot_id").strip()
            and _is_strict_lower_sha256(binding.get("source_payload_sha256"))
            and isinstance(binding.get("extractor_version"), str)
            and binding.get("extractor_version").strip()
            and _is_strict_lower_sha256(binding.get("extractor_code_sha256"))
            and binding.get("can_execute") is False
        )
        if not valid:
            invalid_binding_games[game_id] = "RAW_SOURCE_BINDING_MALFORMED"
            add("RAW_SOURCE_BINDING_MALFORMED")
            continue
        binding_by_game[game_id] = binding

    evaluated = len(game_rows)
    scope_reconciliation_valid = full_corpus_rows == evaluated + out_of_scope
    if not scope_reconciliation_valid:
        add("RAW_SOURCE_COHORT_RECONCILIATION_FAILED")
    raw_verified = 0
    hash_verified = 0
    blocked_rows = 0
    if not game_rows:
        add("RAW_SOURCE_EVIDENCE_EMPTY")
    game_ids = [
        str(game.get("game_id") or "").strip() if isinstance(game, Mapping) else ""
        for game in game_rows
    ]
    if (
        not game_rows
        or any(not game_id for game_id in game_ids)
        or len(set(game_ids)) != len(game_ids)
    ):
        add("RAW_SOURCE_EVIDENCE_INVALID")

    snapshot_cache: dict[str, dict[str, Any]] = {}
    for game in game_rows:
        row_blockers: list[str] = []
        game_id = ""
        if not isinstance(game, Mapping):
            row_blockers.append("RAW_SOURCE_ROW_MISMATCH")
        else:
            game_id = str(game.get("game_id") or "").strip()
            if not game_id:
                row_blockers.append("RAW_SOURCE_ROW_MISMATCH")
            elif game_id in invalid_binding_games:
                row_blockers.append(invalid_binding_games[game_id])
            else:
                binding = binding_by_game.get(game_id)
                if binding is None:
                    row_blockers.append("RAW_SOURCE_BINDING_MISSING")
                else:
                    snapshot_id = str(binding["snapshot_id"])
                    if snapshot_id in invalid_snapshot_reasons:
                        row_blockers.append(invalid_snapshot_reasons[snapshot_id])
                        snapshot = None
                    else:
                        snapshot = snapshot_by_id.get(snapshot_id)
                        if snapshot is None:
                            row_blockers.append("RAW_SOURCE_SNAPSHOT_MISSING")
                    if snapshot is not None:
                        if (
                            game.get("source_provider") != snapshot["provider"]
                            or type(game.get("season")) is not int
                            or game.get("season") != snapshot["season"]
                            or game.get("source_endpoint") != snapshot["source_url"]
                        ):
                            row_blockers.append("RAW_SOURCE_ROW_IDENTITY_MISMATCH")
                        if not _is_strict_lower_sha256(game.get("source_payload_sha256")):
                            row_blockers.append("RAW_SOURCE_DIGEST_MISMATCH")
                        try:
                            local_code_sha = resolve_allowlisted_extractor(
                                binding["extractor_version"]
                            )
                        except NbaRawSourceStorageError as exc:
                            if exc.code == "NBA_RAW_SOURCE_EXTRACTOR_NOT_ALLOWED":
                                row_blockers.append("RAW_SOURCE_EXTRACTOR_NOT_ALLOWLISTED")
                            else:
                                row_blockers.append("RAW_SOURCE_EXTRACTOR_CODE_HASH_MISMATCH")
                        else:
                            if binding["extractor_code_sha256"] != local_code_sha:
                                row_blockers.append("RAW_SOURCE_EXTRACTOR_CODE_HASH_MISMATCH")
                        if not row_blockers:
                            if snapshot_id not in snapshot_cache:
                                snapshot_cache[snapshot_id] = _verify_raw_source_snapshot_object(
                                    db, snapshot
                                )
                            object_result = snapshot_cache[snapshot_id]
                            if object_result["blockers"]:
                                row_blockers.extend(object_result["blockers"])
                            else:
                                raw_verified += 1
                                # Admission needs an observation instant. Use
                                # the row's acquisition claim only as the
                                # extractor clock input; never compare it with
                                # raw fields. This is not a timing proof.
                                observed_text = str(game.get("source_retrieved_at") or "").strip()
                                if _aware_timestamp(observed_text) is None:
                                    row_blockers.append("RAW_SOURCE_ROW_MISMATCH")
                                else:
                                    try:
                                        admitted = _admit_raw_schedule_rows(
                                            object_result["row_index"].get(game_id, []),
                                            sport=SPORT,
                                            season=snapshot["season"],
                                            observed_at=observed_text,
                                        )
                                    except NbaRawSourceExtractorError:
                                        row_blockers.append("RAW_SOURCE_EXTRACTOR_FAILED")
                                    else:
                                        if not admitted:
                                            row_blockers.append("RAW_SOURCE_ROW_MISMATCH")
                                        elif len(admitted) != 1:
                                            row_blockers.append("RAW_SOURCE_ROW_NOT_UNIQUE")
                                        else:
                                            raw_row, extracted = admitted[0]
                                            recomputed = _raw_source_payload_sha256(raw_row)
                                            if (
                                                recomputed != binding["source_payload_sha256"]
                                                or recomputed != game.get("source_payload_sha256")
                                                or extracted.get("source_payload_sha256") != recomputed
                                            ):
                                                row_blockers.append("RAW_SOURCE_DIGEST_MISMATCH")
                                            else:
                                                hash_verified += 1
                                            if not _raw_source_row_matches(extracted, game, snapshot):
                                                row_blockers.append("RAW_SOURCE_ROW_MISMATCH")
        if row_blockers:
            blocked_rows += 1
            for code in sorted(set(row_blockers)):
                add(code)

    evaluated_cohort_sha256 = _raw_source_cohort_sha256(game_rows)
    excluded_cohort_sha256 = _raw_source_cohort_sha256(excluded_rows)
    evidence_ready = bool(
        game_rows
        and len(set(game_ids)) == len(game_ids)
        and all(game_ids)
        and raw_verified == evaluated
        and hash_verified == evaluated
        and scope_reconciliation_valid
        and not blocker_counts
    )
    prospective_cohort_proven = bool(evidence_ready)
    historical_corpus_proven = bool(
        evidence_ready and full_corpus_rows > 0 and out_of_scope == 0
    )
    proof_kind = (
        RAW_SOURCE_PROOF_HISTORICAL
        if historical_corpus_proven
        else RAW_SOURCE_PROOF_PROSPECTIVE
        if prospective_cohort_proven
        else RAW_SOURCE_PROOF_NONE
    )
    scope_seasons_json = (
        list(scope_seasons_tuple) if scope_seasons_tuple is not None else None
    )
    scope_evidence = {
        "schema_version": RAW_SOURCE_RELEASE_EVIDENCE_SCHEMA_VERSION,
        "scope_policy": scope_policy,
        "cutover_season": scope_min_season,
        "scope_seasons": scope_seasons_json,
        "full_corpus_game_rows": full_corpus_rows,
        "evaluated_game_rows": evaluated,
        "excluded_game_rows": out_of_scope,
        "cohort_reconciliation_valid": scope_reconciliation_valid,
        "evaluated_cohort_sha256": evaluated_cohort_sha256,
        "excluded_cohort_sha256": excluded_cohort_sha256,
        "proof_kind": proof_kind,
        "prospective_cohort_proven": prospective_cohort_proven,
        "historical_corpus_proven": historical_corpus_proven,
    }
    return {
        "source_payload_raw_bytes_persisted": evidence_ready,
        "source_payload_hash_independently_recomputable": evidence_ready,
        "raw_source_snapshot_inventory_status": snapshot_status,
        "raw_source_binding_inventory_status": binding_status,
        "raw_source_scope_min_season": scope_min_season,
        "raw_source_scope_policy": scope_policy,
        "raw_source_scope_seasons": scope_seasons_json,
        "raw_source_full_corpus_game_rows": full_corpus_rows,
        "raw_source_evaluated_game_rows": evaluated,
        "raw_source_out_of_scope_game_rows": out_of_scope,
        "raw_source_excluded_game_rows": out_of_scope,
        "raw_source_cohort_reconciliation_valid": scope_reconciliation_valid,
        "raw_source_evaluated_cohort_sha256": evaluated_cohort_sha256,
        "raw_source_excluded_cohort_sha256": excluded_cohort_sha256,
        "raw_source_proof_kind": proof_kind,
        "raw_source_prospective_cohort_proven": prospective_cohort_proven,
        "raw_source_historical_corpus_proven": historical_corpus_proven,
        "raw_source_scope_evidence": scope_evidence,
        "raw_source_scope_evidence_sha256": _sha256_json(scope_evidence),
        "raw_source_raw_object_verified_rows": raw_verified,
        "raw_source_digest_recomputed_rows": hash_verified,
        "raw_source_blocked_game_rows": blocked_rows,
        "raw_source_blockers": sorted(blocker_counts),
        "raw_source_blocker_counts": {
            code: blocker_counts[code] for code in sorted(blocker_counts)
        },
    }


def _read_attestation_inventory(
    db: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    """Load attestation receipts with typed producer statuses (never swallow)."""
    dedicated, dedicated_status = _read_dedicated_attestation_receipts(db)
    capture, capture_status = _source_capture_event_start_receipts(db)
    return (
        dedicated,
        capture,
        {
            "dedicated_attestation_inventory_status": dedicated_status,
            "source_capture_attestation_inventory_status": capture_status,
            "source_capture_attestation_receipt_count": str(len(capture)),
        },
    )


def _read_source_payload_archive_inventory(
    db: Any,
) -> tuple[list[dict[str, Any]], str]:
    """Load prospective immutable source preimage archives (fail closed)."""
    return read_source_payload_archives(db, read_all_fn=_read_all)


def _read_training_games(db: Any) -> list[dict[str, Any]]:
    """Settled training corpus only; attestation proofs are not row metadata."""
    return _read_all(db, TRAINING_TABLE, TRAINING_FIELDS, settled_only=True)


def _filter_corpus_to_fit_regime(
    games: list[dict[str, Any]],
    features: list[dict[str, Any]],
    fit_regime: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply the shared #3015 approved window to dict corpus rows.

    Training rows are dicts, while ``apply_fit_corpus_regime`` expects objects
    with sport/season/game_id attributes. Wrap, filter, then keep features that
    still have a game in the window. Fail closed via NbaFitCorpusError.
    """
    from nba_fit_corpus_window import apply_fit_corpus_regime

    wrappers = [
        SimpleNamespace(
            sport=SPORT,
            season=int(row.get("season") or 0),
            game_id=row.get("game_id"),
            _row=row,
        )
        for row in games
    ]
    kept = apply_fit_corpus_regime(wrappers, fit_regime)
    kept_ids = {str(item.game_id or "").strip() for item in kept}
    filtered_games = [item._row for item in kept]
    filtered_features = [
        row
        for row in features
        if str(row.get("game_id") or "").strip() in kept_ids
    ]
    return filtered_games, filtered_features


def _rebuild_fit_window_features(
    games: list[dict[str, Any]],
    stored_features: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Feature rows as the windowed fit computed them.

    The stored table is written from every season, so its values differ from the
    ones a windowed model was fitted on. Only ``as_of`` is taken from it. The
    result proves nothing by itself: both callers must also match
    ``fit_window_dataset_sha256`` to the hash the fit recorded.
    """
    as_of_by_id: dict[str, Any] = {}
    for row in stored_features:
        game_id = str(row.get("game_id") or "").strip()
        if not game_id or game_id in as_of_by_id:
            raise NbaFitCorpusError("CANDIDATE_CORPUS_DUPLICATE_FEATURE_IDS", game_id)
        as_of_by_id[game_id] = row.get("as_of")
    try:
        generated = build_pregame_features([_training_game(row) for row in games], SPORT)
    except (TypeError, ValueError, OverflowError) as exc:
        raise NbaFitCorpusError("CANDIDATE_CORPUS_GAME_ROW_INVALID", type(exc).__name__) from None

    rebuilt = []
    for feature in generated:
        if feature.game_id not in as_of_by_id:
            raise NbaFitCorpusError("CANDIDATE_CORPUS_FEATURE_METADATA_MISSING", feature.game_id)
        payload = {
            "sport": SPORT,
            "game_id": feature.game_id,
            "game_date": feature.game_date.isoformat(),
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "home_games_prior": feature.home_games_prior,
            "away_games_prior": feature.away_games_prior,
            "features": {name: float(value) for name, value in zip(FEATURE_NAMES, feature.values)},
        }
        rebuilt.append({
            "game_id": feature.game_id,
            "as_of": as_of_by_id[feature.game_id],
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "home_games_prior": feature.home_games_prior,
            "away_games_prior": feature.away_games_prior,
            "feature_payload": payload,
            "feature_payload_sha256": _sha256_json(payload),
        })
    return rebuilt


def fit_window_dataset_sha256(games: list[dict[str, Any]]) -> str:
    """Recompute the fit's ``training_dataset_hash`` from stored games.

    Covers every score, source field and feature value, so it changes if any
    training row changed after the fit. Returns "" when it cannot be computed.
    """
    try:
        rows = [
            replace(
                _training_game(raw),
                source_provider=str(raw.get("source_provider") or "").strip().upper(),
                source_endpoint=str(raw.get("source_endpoint") or "").strip(),
                source_retrieved_at=str(raw.get("source_retrieved_at") or "").strip(),
                source_payload_sha256=str(raw.get("source_payload_sha256") or "").strip().lower(),
            )
            for raw in games
        ]
        identity = _training_dataset_identity(
            SPORT, rows, build_pregame_features(rows, SPORT), provenance_complete=True
        )
    except (TypeError, ValueError, OverflowError):
        return ""
    return str(identity["training_dataset_hash"] or "")


def load_governed_corpus(
    db: Any,
    *,
    fit_regime: Any | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read exactly the rows this module fingerprints.

    Settled training games plus persisted pregame feature rows, using the same
    governed-table reads the replay performs. A producer that fingerprints its
    own reconstruction instead of these rows could bind a candidate to a corpus
    the replay can never reproduce, so both paths share this reader.

    When ``fit_regime`` is supplied (approved NBA W3STD window from #3015), the
    reader fails closed on regime violations and returns only in-window standings
    games, with their features rebuilt from those games alone, as the fit did.
    """
    games = _read_training_games(db)
    features = _read_all(db, FEATURE_TABLE, FEATURE_FIELDS)
    all_game_ids = {str(row.get("game_id") or "").strip() for row in games}
    all_game_ids.discard("")
    orphan_features = [
        row
        for row in features
        if str(row.get("game_id") or "").strip() not in all_game_ids
    ]
    # Orphans are corpus defects; never silently drop them during window filter.
    if orphan_features:
        raise ValueError("CANDIDATE_CORPUS_FEATURE_WITHOUT_GAME")
    if fit_regime is None:
        return games, features
    games, features = _filter_corpus_to_fit_regime(games, features, fit_regime)
    return games, _rebuild_fit_window_features(games, features)


CORPUS_MANIFEST_SCHEMA_VERSION = "NBA_ORDERED_CORPUS_MANIFEST_V1"


def _manifest_rows_by_game_id(
    rows: Iterable[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    """First occurrence per non-empty game_id — the rule the replay always used."""
    by_id: dict[str, Mapping[str, Any]] = {}
    for raw in rows or ():
        if not isinstance(raw, Mapping):
            continue
        game_id = str(raw.get("game_id") or "").strip()
        if not game_id or game_id in by_id:
            continue
        by_id[game_id] = raw
    return by_id


def ordered_corpus_manifest_sha256(
    game_rows: Iterable[Mapping[str, Any]],
    feature_rows: Iterable[Mapping[str, Any]],
) -> str:
    """Canonical ordered-corpus fingerprint, shared by replay and its producer.

    Emits exactly the byte sequence this module has always digested: settled
    training games sorted by game_id as ``G|`` lines, then persisted pregame
    feature rows sorted by game_id as ``F|`` lines. One implementation matters
    because the producer persists an *expected* fingerprint and the replay
    reports an *observed* one; a second implementation could drift and make a
    correctly bound candidate look mismatched forever.
    """
    games_by_id = _manifest_rows_by_game_id(game_rows)
    persisted_by_id = _manifest_rows_by_game_id(feature_rows)
    digest = hashlib.sha256()
    for game_id in sorted(games_by_id):
        raw = games_by_id[game_id]
        digest.update((
            "G|" + "|".join((
                game_id,
                _manifest_token(raw, "season"),
                _manifest_token(raw, "game_date"),
                _manifest_token(raw, "scheduled_start_utc"),
                _manifest_token(raw, "home_team_id"),
                _manifest_token(raw, "away_team_id"),
                _manifest_token(raw, "home_score"),
                _manifest_token(raw, "away_score"),
                _manifest_token(raw, "source_provider"),
                _manifest_token(raw, "source_endpoint"),
                _manifest_token(raw, "source_retrieved_at"),
                _manifest_token(raw, "source_payload_sha256"),
                str(raw.get("home_win")),
            )) + "\n"
        ).encode("utf-8"))
    for game_id in sorted(persisted_by_id):
        raw = persisted_by_id[game_id]
        digest.update((
            "F|" + "|".join((
                game_id,
                _manifest_token(raw, "as_of"),
                _manifest_token(raw, "feature_schema_version"),
                _manifest_token(raw, "home_games_prior"),
                _manifest_token(raw, "away_games_prior"),
                _manifest_token(raw, "feature_payload_sha256"),
            )) + "\n"
        ).encode("utf-8"))
    return digest.hexdigest()


def _artifact_corpus_hash_bound(
    training_dataset_hash: Any,
    ordered_corpus_manifest_matches: bool,
) -> bool:
    """Bind the exact ordered replay corpus without conflating hash domains.

    training_dataset_hash commits to source/feature data using the training
    pipeline's canonical JSON format. ordered_corpus_manifest_sha256 commits to
    the replay's ordered G|/F| stream. They are intentionally different hashes;
    the persisted replay-manifest comparison is the corpus-binding proof.
    """
    return _is_sha256(str(training_dataset_hash or "").strip().lower()) and (
        ordered_corpus_manifest_matches is True
    )


def _persisted_corpus_manifest_binding(
    artifact_row: Mapping[str, Any],
    game_rows: list[dict[str, Any]],
    feature_rows: list[dict[str, Any]],
) -> tuple[str, bool, list[str]]:
    """Compare the candidate's persisted expectation with the observed corpus.

    Returns ``(persisted_sha256, matches_observed, blockers)``. Absence is not an
    error here: the candidate-binding gate already fails closed when the expected
    fingerprint is missing. A persisted value that disagrees with the governed
    corpus is a provenance conflict and gets its own typed blocker.
    """
    blockers: list[str] = []
    persisted = str(artifact_row.get("ordered_corpus_manifest_sha256") or "").strip().lower()
    if not persisted:
        return "", False, blockers
    if not _is_sha256(persisted):
        return "", False, ["ARTIFACT_ORDERED_CORPUS_MANIFEST_MALFORMED"]
    observed = ordered_corpus_manifest_sha256(game_rows, feature_rows)
    if persisted != observed:
        return persisted, False, ["ARTIFACT_ORDERED_CORPUS_MANIFEST_MISMATCH"]
    return persisted, True, blockers


def _sha256_json(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _manifest_token(row: Mapping[str, Any], field: str) -> str:
    """Preserve legitimate zero and False in immutable corpus fingerprints."""
    value = row.get(field)
    return "" if value is None else str(value)


def _read_one(
    db: Any,
    table: str,
    fields: str,
    *,
    filters: Mapping[str, Any],
    order_by: str | None = "created_at",
) -> dict[str, Any] | None:
    query = db.table(table).select(fields)
    for field, value in filters.items():
        query = query.eq(field, value)
    if order_by:
        query = query.order(order_by, desc=True)
    result = query.limit(1).execute()
    rows = getattr(result, "data", None)
    if not isinstance(rows, list):
        raise ValueError("NBA_REPLAY_REGISTRY_RESPONSE_INVALID:" + table)
    if not rows:
        return None
    if not isinstance(rows[0], Mapping):
        raise ValueError("NBA_REPLAY_REGISTRY_ROW_INVALID:" + table)
    return dict(rows[0])


def _read_all(
    db: Any,
    table: str,
    fields: str,
    *,
    settled_only: bool = False,
    order_by: str | tuple[str, ...] = "game_id",
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    # PostgREST range pagination is only stable with a unique ORDER BY key.
    # A single non-unique key can repeat or drop rows across page boundaries,
    # so callers pass a tie-break tuple for tables without a unique column.
    order_fields = (order_by,) if isinstance(order_by, str) else tuple(order_by)
    if not order_fields:
        raise ValueError("NBA_REPLAY_PAGINATION_ORDER_REQUIRED:" + table)
    offset = 0
    while True:
        query = db.table(table).select(fields)
        if settled_only:
            query = query.eq("settled", True)
        for field in order_fields:
            query = query.order(field)
        result = query.range(offset, offset + PAGE_SIZE - 1).execute()
        batch = getattr(result, "data", None)
        if not isinstance(batch, list):
            raise ValueError("NBA_REPLAY_CORPUS_RESPONSE_INVALID:" + table)
        if any(not isinstance(row, Mapping) for row in batch):
            raise ValueError("NBA_REPLAY_CORPUS_ROW_INVALID:" + table)
        rows.extend(dict(row) for row in batch)
        if len(rows) > MAX_CORPUS_ROWS:
            raise ValueError("NBA_REPLAY_CORPUS_BOUND_EXCEEDED:" + table)
        if len(batch) < PAGE_SIZE:
            return rows
        offset += PAGE_SIZE


def _artifact_from_row(row: Mapping[str, Any]) -> tuple[LogisticArtifact | None, list[str], bool, bool]:
    blockers: list[str] = []
    payload = row.get("artifact_payload")
    if not isinstance(payload, Mapping):
        return None, ["CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE"], False, False

    checksum_fields = (
        "sport", "model_family", "model_artifact_version", "feature_schema_version",
        "feature_names", "intercept", "coefficients", "means", "scales",
    )
    if any(field not in payload for field in checksum_fields):
        return None, ["CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE"], False, False

    try:
        calculated_checksum = _sha256_json({field: payload[field] for field in checksum_fields})
        row_checksum = str(row.get("artifact_checksum") or "").strip().lower()
        payload_checksum = str(payload.get("artifact_checksum") or "").strip().lower()
        if (
            calculated_checksum != row_checksum
            or calculated_checksum != payload_checksum
            or str(row.get("sport") or "").upper() != SPORT
            or str(payload.get("sport") or "").upper() != SPORT
            or str(row.get("model_family") or "") != MODEL_FAMILY
            or str(payload.get("model_family") or "") != MODEL_FAMILY
            or str(row.get("model_artifact_version") or "") != str(payload.get("model_artifact_version") or "")
            or str(row.get("feature_schema_version") or "") != FEATURE_SCHEMA_VERSION
            or str(payload.get("feature_schema_version") or "") != FEATURE_SCHEMA_VERSION
            or tuple(payload.get("feature_names") or ()) != tuple(FEATURE_NAMES)
            or not str(row.get("artifact_id") or "").strip()
            or str(row.get("artifact_format") or "") != "WOW_BASKETBALL_LOGISTIC_JSON_V1"
        ):
            blockers.append("CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE")

        # Training dates are metadata outside the coefficient checksum.
        # Reject malformed or reversed cutoffs before replay partitioning so
        # the shared D1 replay endpoint cannot crash on a corrupt NBA artifact.
        train_start_day = date.fromisoformat(str(payload["train_start_date"]))
        train_end_day = date.fromisoformat(str(payload["train_end_date"]))
        if train_end_day < train_start_day:
            raise ValueError("NBA_REPLAY_ARTIFACT_TRAIN_DATES_REVERSED")

        artifact = LogisticArtifact(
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
            artifact_checksum=calculated_checksum,
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return None, ["CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE"], False, False

    dimensions_valid = (
        type(payload.get("training_row_count")) is int
        and type(payload.get("holdout_row_count")) is int
        and type(row.get("training_row_count")) is int
        and type(row.get("holdout_row_count")) is int
        and row.get("training_row_count") == artifact.training_row_count
        and row.get("holdout_row_count") == artifact.holdout_row_count
        and str(row.get("train_start_date") or "") == artifact.train_start_date
        and str(row.get("train_end_date") or "") == artifact.train_end_date
        and _matches(row.get("holdout_brier"), artifact.holdout_brier)
        and _matches(row.get("holdout_log_loss"), artifact.holdout_log_loss)
        and _matches(row.get("holdout_accuracy"), artifact.holdout_accuracy)
        and len(artifact.coefficients) == len(FEATURE_NAMES)
        and len(artifact.means) == len(FEATURE_NAMES)
        and len(artifact.scales) == len(FEATURE_NAMES)
        and all(math.isfinite(value) for value in (
            artifact.intercept, *artifact.coefficients, *artifact.means, *artifact.scales
        ))
        and all(value > 0 for value in artifact.scales)
        and artifact.training_row_count > 0
        and artifact.holdout_row_count > 0
    )
    if not dimensions_valid:
        blockers.append("CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE")

    integrity_valid = not blockers
    # The current basketball artifact table/payload has no corpus hash or
    # training-code SHA. The artifact checksum above proves model payload
    # integrity, not which exact source corpus and training code produced it.
    provenance_complete = bool(
        _is_sha256(row.get("training_dataset_hash") or payload.get("training_dataset_hash"))
        and str(row.get("training_code_sha") or payload.get("training_code_sha") or "").strip()
    )
    if not provenance_complete:
        blockers.append("CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE")

    artifact_ready = integrity_valid and provenance_complete
    return artifact, list(dict.fromkeys(blockers)), integrity_valid, artifact_ready

def _training_game(row: Mapping[str, Any]) -> TrainingGame:
    game_id = str(row.get("game_id") or "").strip()
    game_date = date.fromisoformat(str(row.get("game_date") or "")[:10])
    season = row.get("season")
    home_score = row.get("home_score")
    away_score = row.get("away_score")
    if (
        not game_id
        or type(season) is not int
        or isinstance(home_score, bool) or not isinstance(home_score, int)
        or isinstance(away_score, bool) or not isinstance(away_score, int)
        or home_score == away_score
        or row.get("settled") is not True
        or row.get("home_win") is not (home_score > away_score)
        or not str(row.get("home_team_id") or "").strip()
        or not str(row.get("away_team_id") or "").strip()
        or row.get("home_team_id") == row.get("away_team_id")
    ):
        raise ValueError("NBA_REPLAY_SETTLED_GAME_IDENTITY_INVALID")
    return TrainingGame(
        game_id=game_id,
        sport=SPORT,
        season=season,
        game_date=game_date,
        home_team_id=str(row["home_team_id"]),
        away_team_id=str(row["away_team_id"]),
        home_score=home_score,
        away_score=away_score,
    )


def _corpus_replay(
    games_raw: list[dict[str, Any]],
    features_raw: list[dict[str, Any]],
    artifact: LogisticArtifact,
    attestation_receipts: list[Mapping[str, Any]] | None = None,
    source_capture_receipts: list[Mapping[str, Any]] | None = None,
    attestation_inventory: Mapping[str, str] | None = None,
    source_payload_archives: list[Mapping[str, Any]] | None = None,
    source_payload_archive_inventory_status: str | None = None,
    raw_source_evidence: Mapping[str, Any] | None = None,
) -> tuple[list[FeatureRow], dict[str, Any], bool]:
    games_by_id: dict[str, dict[str, Any]] = {}
    training_games: list[TrainingGame] = []
    providers: set[str] = set()
    endpoints: set[str] = set()
    source_provenance_fields_valid = True
    observed_event_start_rows = 0
    adapted_capture: list[Mapping[str, Any]] = []
    capture_by_game = {
        str(raw.get("game_id") or "").strip(): dict(raw)
        for raw in (source_capture_receipts or [])
        if isinstance(raw, Mapping) and str(raw.get("game_id") or "").strip()
    }
    for raw in games_raw:
        game_id = str(raw.get("game_id") or "").strip()
        capture = capture_by_game.get(game_id)
        if capture is None:
            continue
        adapted = _adapt_source_capture_receipt_to_row(raw, capture)
        if adapted is not None:
            adapted_capture.append(adapted)
    receipts_by_key, reused_receipt_ids = _index_attestation_receipts(
        list(attestation_receipts or []) + adapted_capture
    )

    for raw in games_raw:
        game_id = str(raw.get("game_id") or "").strip()
        if not game_id or game_id in games_by_id:
            continue
        games_by_id[game_id] = raw
        if _aware_timestamp(raw.get("scheduled_start_utc")) is not None:
            observed_event_start_rows += 1
        try:
            training_games.append(_training_game(raw))
        except (TypeError, ValueError, OverflowError):
            source_provenance_fields_valid = False
            continue

        provider = _manifest_token(raw, "source_provider").strip()
        endpoint = _manifest_token(raw, "source_endpoint").strip()
        retrieved_at = _aware_timestamp(raw.get("source_retrieved_at"))
        if provider:
            providers.add(provider)
        if endpoint:
            endpoints.add(endpoint)
        if not provider or not endpoint or retrieved_at is None or not _is_sha256(raw.get("source_payload_sha256")):
            source_provenance_fields_valid = False

    generated = build_pregame_features(training_games, SPORT)
    generated_by_id = {row.game_id: row for row in generated}
    persisted_by_id: dict[str, dict[str, Any]] = {}
    date_bound_rows = 0
    feature_hashes_valid = True

    for raw in features_raw:
        game_id = str(raw.get("game_id") or "").strip()
        if not game_id or game_id in persisted_by_id:
            feature_hashes_valid = False
            continue
        persisted_by_id[game_id] = raw
        game = games_by_id.get(game_id)
        payload = raw.get("feature_payload")
        if game is None or not isinstance(payload, Mapping):
            feature_hashes_valid = False
            continue

        try:
            game_date = date.fromisoformat(str(game.get("game_date") or "")[:10])
            as_of = _aware_timestamp(raw.get("as_of"))
            feature_date = date.fromisoformat(str(payload.get("game_date") or "")[:10])
        except (TypeError, ValueError, OverflowError):
            as_of = None
            game_date = None
            feature_date = None

        values = payload.get("features")
        valid_payload = (
            str(payload.get("sport") or "").upper() == SPORT
            and str(payload.get("game_id") or "") == game_id
            and feature_date is not None
            and feature_date == game_date
            and str(payload.get("feature_schema_version") or "") == FEATURE_SCHEMA_VERSION
            and _manifest_token(raw, "feature_schema_version") == FEATURE_SCHEMA_VERSION
            and payload.get("home_games_prior") == raw.get("home_games_prior")
            and payload.get("away_games_prior") == raw.get("away_games_prior")
            and isinstance(values, Mapping)
            and set(values) == set(FEATURE_NAMES)
            and type(raw.get("home_games_prior")) is int
            and type(raw.get("away_games_prior")) is int
            and raw.get("home_games_prior", 0) >= MIN_PRIOR_GAMES
            and raw.get("away_games_prior", 0) >= MIN_PRIOR_GAMES
            and as_of is not None
            and as_of.date() == game_date
        )
        if not valid_payload:
            feature_hashes_valid = False
            continue

        numeric_values: list[float] = []
        for name in FEATURE_NAMES:
            value = values.get(name)
            if isinstance(value, bool):
                numeric_values = []
                break
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError):
                numeric_values = []
                break
            if not math.isfinite(number):
                numeric_values = []
                break
            numeric_values.append(number)
        if len(numeric_values) != len(FEATURE_NAMES):
            feature_hashes_valid = False
            continue

        try:
            computed_feature_hash = _sha256_json(payload)
        except (TypeError, ValueError):
            computed_feature_hash = ""
        if not _is_sha256(raw.get("feature_payload_sha256")) or computed_feature_hash != _manifest_token(raw, "feature_payload_sha256").lower():
            feature_hashes_valid = False

        date_bound_rows += 1

    generated_ids = set(generated_by_id)
    persisted_ids = set(persisted_by_id)
    if generated_ids != persisted_ids:
        feature_hashes_valid = False

    replay_rows: list[FeatureRow] = []
    for game_id, expected in generated_by_id.items():
        raw = persisted_by_id.get(game_id)
        if raw is None:
            continue
        payload = raw.get("feature_payload")
        values = payload.get("features") if isinstance(payload, Mapping) else None
        if not isinstance(values, Mapping):
            continue
        try:
            actual_values = tuple(float(values[name]) for name in FEATURE_NAMES)
            game = games_by_id[game_id]
            actual_date = date.fromisoformat(str(game["game_date"])[:10])
            matches = (
                actual_date == expected.game_date
                and raw.get("home_games_prior") == expected.home_games_prior
                and raw.get("away_games_prior") == expected.away_games_prior
                and len(actual_values) == len(expected.values)
                and all(math.isclose(a, b, rel_tol=0.0, abs_tol=1e-12) for a, b in zip(actual_values, expected.values))
                and int(bool(game.get("home_win"))) == expected.outcome
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            matches = False
            actual_values = ()
        if not matches:
            feature_hashes_valid = False
            continue
        replay_rows.append(expected)

    # One shared implementation: the producer persists this exact fingerprint as
    # the candidate's *expected* corpus identity, so replay must observe it with
    # the same code path rather than a parallel copy.
    digest_hex = ordered_corpus_manifest_sha256(
        list(games_by_id.values()),
        list(persisted_by_id.values()),
    )

    # A midnight UTC date boundary cannot prove observed_at < actual tipoff.
    # Independent tipoff/settlement attestation requires verified receipts from
    # the dedicated producer table — never self-asserted training-row metadata.
    event_start_present = bool(games_raw) and observed_event_start_rows == len(games_raw)
    event_start_attested_rows = 0
    settlement_attested_rows = 0
    for game_id, raw in games_by_id.items():
        tip_receipt = receipts_by_key.get((game_id, "EVENT_START"))
        settlement_receipt = receipts_by_key.get((game_id, "OFFICIAL_SETTLEMENT"))
        if _event_start_independently_attested(
            raw, tip_receipt, reused_receipt_ids=reused_receipt_ids
        ):
            event_start_attested_rows += 1
        if _official_settlement_attested(
            raw, settlement_receipt, reused_receipt_ids=reused_receipt_ids
        ):
            settlement_attested_rows += 1
    event_start_independently_attested = bool(
        games_by_id and event_start_attested_rows == len(games_by_id)
    )
    official_settlement_attested = bool(
        games_by_id and settlement_attested_rows == len(games_by_id)
    )
    corpus_integrity_valid = (
        bool(games_raw)
        and bool(features_raw)
        and len(games_by_id) == len(games_raw)
        and len(persisted_by_id) == len(features_raw)
        and generated_ids == persisted_ids
        and len(replay_rows) == len(generated)
        and source_provenance_fields_valid
        and feature_hashes_valid
    )
    # The raw-byte store is the only authority for the two source payload
    # flags. #3230 archive rows remain diagnostic inventory and cannot set
    # them independently.
    source_payload_provenance = evaluate_corpus_source_payload_provenance(
        list(games_by_id.values()),
        source_payload_archives,
    )
    raw_evidence = dict(raw_source_evidence or {})
    source_payload_flags_ready = bool(
        raw_evidence.get("source_payload_raw_bytes_persisted") is True
        and raw_evidence.get(
            "source_payload_hash_independently_recomputable"
        ) is True
    )
    summary = {
        "settled_game_rows": len(games_raw),
        "distinct_settled_game_ids": len(games_by_id),
        "persisted_feature_rows": len(features_raw),
        "regenerated_feature_rows": len(generated),
        "date_bound_feature_rows": date_bound_rows,
        "settled_games_without_features": len(set(games_by_id) - persisted_ids),
        "feature_rows_without_settled_games": len(persisted_ids - set(games_by_id)),
        "source_providers": sorted(providers),
        "source_endpoints": sorted(endpoints),
        "source_provenance_fields_valid": source_provenance_fields_valid,
        "raw_source_snapshot_inventory_status": raw_evidence.get(
            "raw_source_snapshot_inventory_status", RAW_SOURCE_SNAPSHOT_INVENTORY_EMPTY
        ),
        "raw_source_binding_inventory_status": raw_evidence.get(
            "raw_source_binding_inventory_status", RAW_SOURCE_BINDING_INVENTORY_EMPTY
        ),
        "raw_source_full_corpus_game_rows": int(
            raw_evidence.get("raw_source_full_corpus_game_rows", 0) or 0
        ),
        "raw_source_evaluated_game_rows": int(
            raw_evidence.get("raw_source_evaluated_game_rows", 0) or 0
        ),
        "raw_source_raw_object_verified_rows": int(
            raw_evidence.get("raw_source_raw_object_verified_rows", 0) or 0
        ),
        "raw_source_digest_recomputed_rows": int(
            raw_evidence.get("raw_source_digest_recomputed_rows", 0) or 0
        ),
        "raw_source_blocked_game_rows": int(
            raw_evidence.get("raw_source_blocked_game_rows", 0) or 0
        ),
        "raw_source_scope_min_season": raw_evidence.get(
            "raw_source_scope_min_season"
        ),
        "raw_source_scope_policy": raw_evidence.get(
            "raw_source_scope_policy", RAW_SOURCE_REPLAY_SCOPE_POLICY
        ),
        "raw_source_scope_seasons": raw_evidence.get(
            "raw_source_scope_seasons"
        ),
        "raw_source_out_of_scope_game_rows": int(
            raw_evidence.get("raw_source_out_of_scope_game_rows", 0) or 0
        ),
        "raw_source_excluded_game_rows": int(
            raw_evidence.get("raw_source_excluded_game_rows", 0) or 0
        ),
        "raw_source_cohort_reconciliation_valid": bool(
            raw_evidence.get("raw_source_cohort_reconciliation_valid")
        ),
        "raw_source_evaluated_cohort_sha256": raw_evidence.get(
            "raw_source_evaluated_cohort_sha256"
        ),
        "raw_source_excluded_cohort_sha256": raw_evidence.get(
            "raw_source_excluded_cohort_sha256"
        ),
        "raw_source_proof_kind": raw_evidence.get(
            "raw_source_proof_kind", RAW_SOURCE_PROOF_NONE
        ),
        "raw_source_prospective_cohort_proven": bool(
            raw_evidence.get("raw_source_prospective_cohort_proven")
        ),
        "raw_source_historical_corpus_proven": bool(
            raw_evidence.get("raw_source_historical_corpus_proven")
        ),
        "raw_source_scope_evidence": dict(
            raw_evidence.get("raw_source_scope_evidence") or {}
        ),
        "raw_source_blockers": list(raw_evidence.get("raw_source_blockers") or []),
        "raw_source_blocker_counts": dict(
            raw_evidence.get("raw_source_blocker_counts") or {}
        ),
        "source_payload_raw_bytes_persisted": source_payload_flags_ready,
        "source_payload_hash_independently_recomputable": source_payload_flags_ready,
        "source_payload_archive_inventory_status": (
            source_payload_archive_inventory_status
            or "SOURCE_PAYLOAD_ARCHIVE_INVENTORY_UNSET"
        ),
        "source_payload_archive_rows_loaded": int(
            source_payload_provenance.get("source_payload_archive_rows_loaded") or 0
        ),
        "source_payload_archive_rows_matched": int(
            source_payload_provenance.get("source_payload_archive_rows_matched") or 0
        ),
        "source_payload_archive_rows_required": int(
            source_payload_provenance.get("source_payload_archive_rows_required") or 0
        ),
        "feature_payload_hashes_valid": feature_hashes_valid,
        "feature_reconstruction_status": "PASS" if corpus_integrity_valid else "BLOCKED",
        "observed_corpus_manifest_sha256": digest_hex,
        "event_start_timestamp_rows": observed_event_start_rows,
        "event_start_timestamp_missing_rows": len(games_raw) - observed_event_start_rows,
        "event_start_timestamp_persisted": event_start_present,
        "event_start_independently_attested_rows": event_start_attested_rows,
        "event_start_independently_attested": event_start_independently_attested,
        "official_settlement_attestation_rows": settlement_attested_rows,
        "official_settlement_attestation_persisted": official_settlement_attested,
        "attestation_inventory": dict(attestation_inventory or {}),
        "source_capture_event_start_adapted_rows": len(adapted_capture),
        "pregame_corpus_ready": False,
        "can_execute": False,
    }
    return replay_rows, summary, corpus_integrity_valid


def _forward_shadow_audit(db: Any) -> dict[str, Any]:
    """Read-only inventory; a shadow capture/grade is never model certification."""
    shadow_fields = (
        "capture_id,official_event_id,event_start_time_utc,source_observed_at,"
        "knowledge_cutoff,probability_publishable,rank_eligible,can_execute"
    )
    grade_fields = "capture_id,official_event_id,outcome,created_at,can_execute"
    try:
        # capture_id is the table's only unique key: one event can hold many
        # captures, so official_event_id alone is not a stable page cursor.
        shadow = _read_all(
            db, FORWARD_SHADOW_TABLE, shadow_fields,
            order_by=("official_event_id", "capture_id"),
        )
        grades = _read_all(
            db, FORWARD_VERIFIED_GRADE_TABLE, grade_fields,
            # The event repeats across captures; capture_id breaks page ties.
            order_by=("official_event_id", "capture_id"),
        )
    except Exception as exc:  # noqa: BLE001 - reads never alter certification result
        return {
            "status": "FORWARD_AUDIT_READ_FAILED",
            "error_type": type(exc).__name__,
            "official_verified_grades_available": False,
            "certification_authority": False,
            "can_execute": False,
        }

    unique_events = {
        str(row.get("official_event_id") or "").strip()
        for row in shadow if str(row.get("official_event_id") or "").strip()
    }
    capture_ids = [
        capture_id
        for capture_id in (str(row.get("capture_id") or "").strip() for row in shadow)
        if capture_id
    ]
    captured_ids = set(capture_ids)
    # A repeated capture id means the paged read repeated a row; the counts
    # below would be inflated, so hold instead of reporting them.
    if len(captured_ids) != len(capture_ids):
        return {
            "status": "FORWARD_AUDIT_PAGINATION_HOLD",
            "error_type": "NBA_REPLAY_FORWARD_PAGINATION_DUPLICATE_CAPTURE_IDS",
            "official_verified_grades_available": False,
            "certification_authority": False,
            "can_execute": False,
        }
    official_grade_rows = len(grades)
    grade_capture_matches = sum(
        1 for row in grades
        if str(row.get("capture_id") or "").strip() in captured_ids
    )
    timestamps_ordered = 0
    for row in shadow:
        start = _aware_timestamp(row.get("event_start_time_utc"))
        observed = _aware_timestamp(row.get("source_observed_at"))
        cutoff = _aware_timestamp(row.get("knowledge_cutoff"))
        if start is not None and observed is not None and cutoff is not None and observed < start and cutoff <= start:
            timestamps_ordered += 1

    # Even valid timestamp ordering is insufficient without official start,
    # official settlement and independent evidence provenance.
    return {
        "status": "FORWARD_UNGRADED" if official_grade_rows == 0 else "FORWARD_GRADES_PRESENT_REVIEW_REQUIRED",
        "shadow_capture_rows": len(shadow),
        "distinct_shadow_events": len(unique_events),
        "official_verified_grade_rows": official_grade_rows,
        "official_verified_grade_capture_matches": grade_capture_matches,
        "capture_rows_with_ordered_timestamps": timestamps_ordered,
        "shadow_publishable_claims": sum(row.get("probability_publishable") is True for row in shadow),
        "official_start_attestation_verified": False,
        "independent_grading_acceptance": False,
        "certification_authority": False,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def _metrics(probabilities: list[float], outcomes: list[int]) -> dict[str, float]:
    if not probabilities or len(probabilities) != len(outcomes):
        raise ValueError("NBA_REPLAY_HOLDOUT_METRICS_INVALID")
    safe = [min(max(float(value), 1e-9), 1.0 - 1e-9) for value in probabilities]
    brier = sum((probability - outcome) ** 2 for probability, outcome in zip(safe, outcomes)) / len(safe)
    log_loss = -sum(
        outcome * math.log(probability) + (1 - outcome) * math.log(1 - probability)
        for probability, outcome in zip(safe, outcomes)
    ) / len(safe)
    accuracy = sum((probability >= 0.5) == bool(outcome) for probability, outcome in zip(safe, outcomes)) / len(safe)
    return {"brier": brier, "log_loss": log_loss, "accuracy": accuracy}


def _matches(actual: Any, expected: Any, *, tolerance: float = 1e-9) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected
    try:
        return math.isclose(float(actual), float(expected), rel_tol=tolerance, abs_tol=tolerance)
    except (TypeError, ValueError, OverflowError):
        return False


def _calibrator_digest(row: Mapping[str, Any]) -> str:
    payload = {
        key: row.get(key)
        for key in (
            "calibrator_id", "sport", "calibrator_version", "model_artifact_version",
            "calibration_method", "coefficients", "calibration_row_count",
            "brier", "log_loss", "ece", "calibration_bias",
        )
    }
    return _sha256_json(payload)


def _calibrator_binding_digests_match(
    expected: str,
    *,
    row_digest: str,
    artifact_sha256: str,
) -> bool:
    """Accept either the row content digest or persisted calibration artifact SHA.

    ``_calibrator_digest`` is always a non-empty hex string, so a boolean-or
    fallback to ``calibration_artifact_sha256`` is dead code and would reject
    binders that correctly supply the persisted artifact hash.
    """
    token = str(expected or "").strip().lower()
    if not _is_sha256(token):
        return False
    accepted = {
        digest
        for digest in (
            str(row_digest or "").strip().lower(),
            str(artifact_sha256 or "").strip().lower(),
        )
        if _is_sha256(digest)
    }
    return token in accepted



def _replay_calibrator_fit(
    training_rows: list[FeatureRow],
    calibrator_row: Mapping[str, Any],
) -> dict[str, Any]:
    """Recreate the walk-forward Platt fit from the exact pre-holdout corpus."""
    try:
        raw, outcomes, folds, timestamps = _walk_forward_raw(training_rows)
        fit = phase_b_platt(raw, outcomes, folds, timestamps)
        coefficients = fit.coefficients
        metrics = fit.metrics
        row_coefficients = calibrator_row.get("coefficients")
        if not isinstance(row_coefficients, Mapping):
            raise ValueError("NBA_REPLAY_CALIBRATOR_COEFFICIENTS_INVALID")
        replay_metrics = {
            "brier": float(metrics.brier),
            "log_loss": float(metrics.log_loss),
            "ece": float(metrics.ece),
            "calibration_bias": float(metrics.calibration_bias),
        }
        replay_coefficients = {"a": float(coefficients.a), "b": float(coefficients.b)}
        matches = (
            fit.result is not None
            and fit.result.calibration_status == calibrator_row.get("calibration_method")
            and len(raw) == calibrator_row.get("calibration_row_count")
            and _matches(replay_coefficients["a"], row_coefficients.get("a"))
            and _matches(replay_coefficients["b"], row_coefficients.get("b"))
            and all(_matches(replay_metrics[key], calibrator_row.get(key)) for key in replay_metrics)
        )
        digest = hashlib.sha256()
        for raw_probability, outcome, fold_id, timestamp in zip(raw, outcomes, folds, timestamps):
            digest.update(
                f"{timestamp}|{int(fold_id)}|{float(raw_probability):.17g}|{int(outcome)}\n".encode("utf-8")
            )
        digest.update(_sha256_json({
            "calibration_method": fit.result.calibration_status if fit.result else None,
            "coefficients": replay_coefficients,
            "metrics": replay_metrics,
            "calibration_row_count": len(raw),
        }).encode("ascii"))
        return {
            "status": "PASS" if matches else "MISMATCH",
            "matches_persisted_calibrator": bool(matches),
            "calibration_row_count": len(raw),
            "fold_count": len(set(int(value) for value in folds)),
            "evaluated_fold_count": len(fit.fold_train_audit),
            "coefficients": replay_coefficients,
            "metrics": replay_metrics,
            "sha256": digest.hexdigest(),
        }
    except Exception as exc:  # noqa: BLE001 - preserve calibration replay failure, never fall back
        return {
            "status": "FAILED",
            "matches_persisted_calibrator": False,
            "error_type": type(exc).__name__,
        }

def _read_failure(stage: str, exc: Exception) -> dict[str, Any]:
    return {
        "sport": SPORT,
        "status": "READ_FAILED",
        "read_stage": stage,
        "error_type": type(exc).__name__,
        "artifact_ready": False,
        "calibrator_ready": False,
        "pregame_corpus_ready": False,
        "exact_bundle_match": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
    }


def run_nba_team_event_certification_replay(
    db: Any,
    *,
    candidate_binding: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Recompute chronological holdout for the registered or candidate-bound pair.

    A complete ``candidate_binding`` selects that exact artifact/calibrator for
    read-only candidate-scoped replay and never mutates the certification
    registry. An empty binding preserves the incumbent registered path. A
    partial binding fails closed without falling back to the incumbent.
    """
    binding = dict(candidate_binding) if isinstance(candidate_binding, Mapping) else {}
    binding_requested = bool(binding)
    candidate_scoped = False
    if binding_requested:
        if not candidate_binding_complete(binding):
            return {
                "sport": SPORT,
                "status": "CANDIDATE_BINDING_INCOMPLETE",
                "blockers": ["CANDIDATE_BINDING_INCOMPLETE"],
                "candidate_scoped_replay": True,
                "replay_scope": "CANDIDATE_BOUND",
                "candidate_binding_attested": False,
                "artifact_ready": False,
                "calibrator_ready": False,
                "pregame_corpus_ready": False,
                "exact_bundle_match": False,
                "automatic_certification": False,
                "automatic_promotion": False,
                "probability_publishable": False,
                "rank_eligible": False,
                "can_execute": False,
            }
        candidate_scoped = True

    bound_version = str(binding.get("model_artifact_version") or "").strip()
    bound_artifact_id = str(binding.get("model_artifact_id") or "").strip()
    bound_checksum = str(binding.get("artifact_checksum") or "").strip().lower()
    bound_schema = str(binding.get("feature_schema_version") or "").strip()

    certification_row = None
    if not candidate_scoped:
        try:
            certification_row = _read_one(
                db, CERTIFICATION_TABLE, CERTIFICATION_FIELDS,
                filters={"sport": SPORT}, order_by=None,
            )
        except Exception as exc:  # noqa: BLE001
            return _read_failure("CERTIFICATION_REGISTRY", exc)

    # Forward evidence belongs to the frozen registered pair, not the most
    # recent inactive maintenance challenger — unless an explicit complete
    # candidate binding requests a read-only candidate-scoped replay.
    artifact_filters: dict[str, Any] = {"sport": SPORT}
    if candidate_scoped:
        artifact_filters["model_artifact_version"] = bound_version
        artifact_filters["artifact_id"] = bound_artifact_id
        artifact_filters["artifact_checksum"] = bound_checksum
        if bound_schema:
            artifact_filters["feature_schema_version"] = bound_schema
    else:
        registered_version = (
            certification_row.get("model_artifact_version") if certification_row else None
        )
        if registered_version:
            artifact_filters["model_artifact_version"] = registered_version
    try:
        artifact_row = _read_one(
            db, ARTIFACT_TABLE, ARTIFACT_FIELDS,
            filters=artifact_filters,
            order_by=None if candidate_scoped else "created_at",
        )
    except Exception as exc:  # noqa: BLE001 - preserve registry read failure as a read failure
        return _read_failure("ARTIFACT_REGISTRY", exc)

    if artifact_row is None:
        return {
            "sport": SPORT,
            "status": "CANDIDATE_ARTIFACT_MISSING",
            "blockers": ["CANDIDATE_ARTIFACT_MISSING"],
            "candidate_scoped_replay": candidate_scoped,
            "replay_scope": "CANDIDATE_BOUND" if candidate_scoped else "REGISTERED_INCUMBENT",
            "artifact_ready": False,
            "calibrator_ready": False,
            "pregame_corpus_ready": False,
            "exact_bundle_match": False,
            "automatic_certification": False,
            "automatic_promotion": False,
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        }

    observed_artifact_checksum = str(artifact_row.get("artifact_checksum") or "").strip().lower()
    if candidate_scoped and bound_checksum != observed_artifact_checksum:
        return {
            "sport": SPORT,
            "status": "CANDIDATE_ARTIFACT_CHECKSUM_MISMATCH",
            "blockers": ["CANDIDATE_ARTIFACT_CHECKSUM_MISMATCH"],
            "model_artifact_version": artifact_row.get("model_artifact_version"),
            "artifact_checksum": observed_artifact_checksum,
            "candidate_scoped_replay": candidate_scoped,
            "replay_scope": "CANDIDATE_BOUND" if candidate_scoped else "REGISTERED_INCUMBENT",
            "artifact_ready": False,
            "calibrator_ready": False,
            "pregame_corpus_ready": False,
            "exact_bundle_match": False,
            "automatic_certification": False,
            "automatic_promotion": False,
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        }

    artifact, artifact_blockers, artifact_integrity_valid, artifact_ready = _artifact_from_row(artifact_row)
    if artifact is None:
        return {
            "sport": SPORT,
            "status": "ARTIFACT_IDENTITY_INVALID",
            "blockers": artifact_blockers,
            "model_artifact_version": artifact_row.get("model_artifact_version"),
            "artifact_checksum": artifact_row.get("artifact_checksum"),
            "candidate_scoped_replay": candidate_scoped,
            "replay_scope": "CANDIDATE_BOUND" if candidate_scoped else "REGISTERED_INCUMBENT",
            "artifact_ready": False,
            "calibrator_ready": False,
            "pregame_corpus_ready": False,
            "exact_bundle_match": False,
            "automatic_certification": False,
            "automatic_promotion": False,
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        }

    version = artifact.model_artifact_version

    calibrator_filters: dict[str, Any] = {"sport": SPORT, "model_artifact_version": version}
    if candidate_scoped:
        calibrator_filters["calibrator_version"] = str(
            binding.get("calibrator_version") or ""
        ).strip()
        calibrator_filters["calibrator_id"] = str(binding.get("calibrator_id") or "").strip()
    else:
        registered_calibrator = (
            certification_row.get("calibrator_version") if certification_row else None
        )
        if registered_calibrator:
            calibrator_filters["calibrator_version"] = registered_calibrator
    try:
        calibrator_row = _read_one(
            db, CALIBRATOR_TABLE, CALIBRATOR_FIELDS,
            filters=calibrator_filters,
            order_by=None if candidate_scoped else "created_at",
        )
    except Exception as exc:  # noqa: BLE001
        return _read_failure("CALIBRATOR_REGISTRY", exc)

    if calibrator_row is None:
        return {
            "sport": SPORT,
            "status": "CALIBRATOR_MISSING",
            "blockers": list(dict.fromkeys(artifact_blockers + ["CALIBRATOR_NOT_READY"])),
            "model_artifact_version": version,
            "artifact_checksum": artifact_row.get("artifact_checksum"),
            "candidate_scoped_replay": candidate_scoped,
            "replay_scope": "CANDIDATE_BOUND" if candidate_scoped else "REGISTERED_INCUMBENT",
            "artifact_ready": artifact_ready,
            "calibrator_ready": False,
            "pregame_corpus_ready": False,
            "exact_bundle_match": False,
            "automatic_certification": False,
            "automatic_promotion": False,
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        }

    coefficients = calibrator_row.get("coefficients")
    calibrator_identity_valid = (
        str(calibrator_row.get("sport") or "").upper() == SPORT
        and str(calibrator_row.get("model_artifact_version") or "") == version
        and str(calibrator_row.get("calibration_method") or "") == "PLATT_TIME_SPLIT_V1"
        and isinstance(coefficients, Mapping)
        and all(
            not isinstance(coefficients.get(key), bool)
            and isinstance(coefficients.get(key), (int, float))
            and math.isfinite(float(coefficients[key]))
            for key in ("a", "b")
        )
        and type(calibrator_row.get("calibration_row_count")) is int
        and calibrator_row.get("calibration_row_count", 0) > 0
        and all(
            isinstance(calibrator_row.get(key), (int, float))
            and not isinstance(calibrator_row.get(key), bool)
            and math.isfinite(float(calibrator_row[key]))
            for key in ("brier", "log_loss", "ece", "calibration_bias")
        )
        and 0.0 <= float(calibrator_row["brier"]) <= 1.0
        and float(calibrator_row["log_loss"]) >= 0.0
        and 0.0 <= float(calibrator_row["ece"]) <= 1.0
        and -1.0 <= float(calibrator_row["calibration_bias"]) <= 1.0
    )
    calibrator_checksum = _calibrator_digest(calibrator_row)
    # The governed artifact-evidence migration now persists a content-bound
    # SHA256. The old "calibrator_checksum" column never existed here. A valid
    # digest is necessary, never sufficient, for independent certification.
    calibration_payload = calibrator_row.get("calibration_artifact_payload")
    declared_calibration_digest = str(
        calibrator_row.get("calibration_artifact_sha256") or ""
    ).strip().lower()
    # Preserve the *observed* content hash even when declared evidence is
    # invalid. Distinct tampering events must not collapse into the same
    # replay receipt just because both remain correctly blocked.
    observed_calibration_payload_sha256 = None
    if isinstance(calibration_payload, Mapping):
        try:
            observed_calibration_payload_sha256 = calibration_payload_sha256(calibration_payload)
        except (CalibrationArtifactDigestError, ValueError, TypeError, OverflowError):
            observed_calibration_payload_sha256 = None
    calibrator_checksum_persisted = False
    if (observed_calibration_payload_sha256 and _is_sha256(declared_calibration_digest)
            and isinstance(coefficients, Mapping)):
        try:
            calibrator_checksum_persisted = bool(
                observed_calibration_payload_sha256 == declared_calibration_digest
                and calibration_payload.get("model_version") == version
                and calibration_payload.get("calibration_version") == calibrator_row.get("calibrator_version")
                and calibration_payload.get("calibration_method") == calibrator_row.get("calibration_method")
                # calibrator a = intercept, b = slope. Canonical artifact
                # platt_a = slope and platt_b = intercept. Do not silently
                # reverse these names or accept an invalid digest-bound fit.
                and _matches(calibration_payload.get("platt_a"), coefficients.get("b"))
                and _matches(calibration_payload.get("platt_b"), coefficients.get("a"))
                and calibration_payload.get("probability_publishable") is False
                and calibration_payload.get("rank_eligible") is False
                and calibration_payload.get("can_execute") is False
            )
        except (CalibrationArtifactDigestError, ValueError, TypeError, OverflowError):
            calibrator_checksum_persisted = False

    try:
        immutable_certification = _read_one(
            db, IMMUTABLE_CERTIFICATION_TABLE, IMMUTABLE_CERTIFICATION_FIELDS,
            filters={
                "sport": SPORT,
                "model_version": version,
                "artifact_sha256": artifact_row.get("artifact_checksum"),
            }, order_by="certified_at",
        )
    except Exception as exc:  # noqa: BLE001
        return _read_failure("CERTIFICATION_REGISTRY", exc)

    certification_notes, candidate_evidence_bound = _resolve_candidate_replay_evidence(
        candidate_scoped=candidate_scoped,
        binding=binding,
        certification_row=certification_row,
        artifact_row=artifact_row,
    )
    stored_holdout_evidence = certification_notes.get("untouched_holdout_evidence")
    stored_holdout_evidence = stored_holdout_evidence if isinstance(stored_holdout_evidence, Mapping) else {}
    calibration_training_rows = certification_notes.get("calibration_training_rows")
    calibration_holdout_overlap_rows = certification_notes.get("calibration_holdout_overlap_rows")
    calibrator_fit_cohort_metadata_valid = bool(
        candidate_evidence_bound
        and type(calibration_training_rows) is int
        and calibration_training_rows == artifact.training_row_count
        and str(certification_notes.get("calibration_training_cutoff") or "") == artifact.train_end_date
        and type(calibration_holdout_overlap_rows) is int
        and calibration_holdout_overlap_rows == 0
        and type(calibrator_row.get("calibration_row_count")) is int
        and calibrator_row.get("calibration_row_count", 0) <= calibration_training_rows
        and stored_holdout_evidence.get("holdout_rows") == artifact.holdout_row_count
        and stored_holdout_evidence.get("publication_authorized") is False
        and stored_holdout_evidence.get("can_execute") is False
    )
    calibrator_fit_replay_status = "NOT_RUN"
    calibrator_fit_replay_sha256 = None
    calibrator_fit_replay_metrics: dict[str, Any] | None = None
    calibrator_fit_evidence_ready = False
    calibrator_ready = False

    try:
        # Only W3STD-tagged candidates share the producer's approved window.
        # Other candidate scopes (e.g. empirical research fixtures) keep the
        # historical all-settled read so empty/partial corpora still fail later
        # with their native blockers instead of a regime-absent HOLD.
        apply_approved_window = bool(
            candidate_scoped and "W3STD_2024_2026" in bound_version
        )
        games, features = load_governed_corpus(
            db,
            fit_regime=NBA_STD_LAST3_SEASONS if apply_approved_window else None,
        )
    except NbaFitCorpusError as exc:
        return {
            "sport": SPORT,
            "status": "HOLD",
            "replay_stage": "PREGAME_CORPUS",
            "code": exc.code,
            "error_type": "NbaFitCorpusError",
            "error_message": str(exc)[:240],
            "candidate_scoped_replay": bool(candidate_scoped),
            "pregame_corpus_ready": False,
            "automatic_certification": False,
            "automatic_promotion": False,
            "probability_publishable": False,
            "can_execute": False,
        }
    except Exception as exc:  # noqa: BLE001
        return _read_failure("PREGAME_CORPUS", exc)

    dedicated_receipts, capture_receipts, attestation_inventory = _read_attestation_inventory(db)
    source_payload_archives, source_payload_archive_status = (
        _read_source_payload_archive_inventory(db)
    )
    raw_source_snapshots, raw_source_bindings, raw_source_inventory = _read_raw_source_inventory(db)
    raw_source_evidence = _verify_raw_source_evidence(
        db,
        games,
        raw_source_snapshots,
        raw_source_bindings,
        raw_source_inventory,
        scope_seasons=(
            NBA_STD_LAST3_SEASONS.seasons if apply_approved_window else None
        ),
    )

    persisted_manifest_sha256, persisted_manifest_matches, persisted_manifest_blockers = (
        _persisted_corpus_manifest_binding(artifact_row, games, features)
    )

    try:
        replay_rows, corpus_summary, corpus_integrity_valid = _corpus_replay(
            games,
            features,
            artifact,
            attestation_receipts=dedicated_receipts,
            source_capture_receipts=capture_receipts,
            attestation_inventory=attestation_inventory,
            source_payload_archives=source_payload_archives,
            source_payload_archive_inventory_status=source_payload_archive_status,
            raw_source_evidence=raw_source_evidence,
        )
    except Exception as exc:  # noqa: BLE001 - isolate NBA replay failure from the D1 replay route
        return {
            "sport": SPORT,
            "status": "REPLAY_FAILED",
            "replay_stage": "PREGAME_CORPUS_RECONSTRUCTION",
            "error_type": type(exc).__name__,
            "error_message": str(exc)[:240],
            "model_artifact_version": version,
            "calibrator_version": calibrator_row.get("calibrator_version"),
            "artifact_ready": artifact_ready,
            "calibrator_ready": False,
            "pregame_corpus_ready": False,
            "exact_bundle_match": False,
            "automatic_certification": False,
            "automatic_promotion": False,
            "probability_publishable": False,
            "rank_eligible": False,
            "can_execute": False,
        }
    blockers = list(artifact_blockers)
    for code in corpus_summary.get("raw_source_blockers") or []:
        if code not in blockers:
            blockers.append(code)
    if apply_approved_window:
        # Windowed features are rebuilt, so comparing them with themselves proves
        # nothing. The hash recorded at fit time is the independent evidence.
        recorded = str((artifact_row.get("artifact_payload") or {}).get("training_dataset_hash") or "").strip().lower()
        dataset_matches = _is_sha256(recorded) and fit_window_dataset_sha256(games) == recorded
        corpus_summary["training_dataset_hash_recomputed"] = dataset_matches
        if not dataset_matches:
            corpus_integrity_valid = False
            blockers.append("CANDIDATE_TRAINING_DATASET_HASH_MISMATCH")
    if candidate_scoped and not candidate_evidence_bound:
        blockers.append("CANDIDATE_HOLDOUT_EVIDENCE_MISSING")
    if not calibrator_identity_valid or not calibrator_checksum_persisted:
        blockers.append("CALIBRATOR_NOT_READY")

    split_valid = False
    raw_metrics: dict[str, float] | None = None
    calibrated_metrics: dict[str, Any] | None = None
    numerical_replay_status = "NOT_RUN"
    replay_metrics_match = False
    post_original_holdout_feature_rows = 0
    if replay_rows and candidate_evidence_bound:
        cutoff = date.fromisoformat(artifact.train_end_date)
        # An artifact's original untouched holdout must not grow each time
        # new settled games are ingested. The persisted cohort end date is
        # required; absent/malformed provenance remains a typed HOLD.
        try:
            holdout_end = date.fromisoformat(
                str(stored_holdout_evidence.get("holdout_end_date") or "")
            )
        except (TypeError, ValueError):
            holdout_end = None
        training_rows = [row for row in replay_rows if row.game_date <= cutoff]
        holdout_rows = [
            row for row in replay_rows
            if holdout_end is not None and cutoff < row.game_date <= holdout_end
        ]
        post_original_holdout_feature_rows = sum(
            row.game_date > holdout_end for row in replay_rows
        ) if holdout_end is not None else 0
        split_valid = (
            holdout_end is not None
            and holdout_end > cutoff
            and len(training_rows) == artifact.training_row_count
            and len(holdout_rows) == artifact.holdout_row_count
            and bool(training_rows)
            and bool(holdout_rows)
            and min(row.game_date for row in training_rows).isoformat() == artifact.train_start_date
            and max(row.game_date for row in training_rows).isoformat() == artifact.train_end_date
            and min(row.game_date for row in holdout_rows) > cutoff
            and max(row.game_date for row in holdout_rows) == holdout_end
            and stored_holdout_evidence.get("holdout_start_date") == min(
                row.game_date for row in holdout_rows
            ).isoformat()
            and len({row.game_id for row in replay_rows}) == len(replay_rows)
        )
        if not split_valid:
            blockers.append("CANDIDATE_PARTITION_METRICS_MISMATCH")
        elif calibrator_identity_valid:
            calibrator_fit_replay = _replay_calibrator_fit(training_rows, calibrator_row)
            calibrator_fit_replay_status = str(calibrator_fit_replay.get("status") or "FAILED")
            calibrator_fit_replay_sha256 = calibrator_fit_replay.get("sha256")
            calibrator_fit_replay_metrics = calibrator_fit_replay.get("metrics")
            calibrator_fit_evidence_ready = calibrator_fit_replay_status == "PASS"
            calibrator_ready = bool(
                calibrator_identity_valid
                and calibrator_checksum_persisted
                and calibrator_fit_cohort_metadata_valid
                and calibrator_fit_evidence_ready
            )
            try:
                outcomes = [row.outcome for row in holdout_rows]
                raw_probabilities = [artifact.raw_probability(row.values) for row in holdout_rows]
                # Fail closed before any invalid numeric metrics can reach the JSON response.
                if not all(math.isfinite(float(p)) and 0.0 < float(p) < 1.0 for p in raw_probabilities):
                    raise ValueError("NBA_REPLAY_RAW_PROBABILITY_INVALID")
                raw_metrics = _metrics(raw_probabilities, outcomes)
                calibrated_metrics = evaluate_untouched_calibrated_holdout(
                    artifact,
                    holdout_rows,
                    SimpleNamespace(a=float(coefficients["a"]), b=float(coefficients["b"])),
                )
                # Compare against the selected subject's evidence only — never the
                # sport-wide incumbent certification_notes during candidate replay.
                stored_calibrated = stored_holdout_evidence
                replay_metrics_match = (
                    _matches(raw_metrics["brier"], artifact_row.get("holdout_brier"))
                    and _matches(raw_metrics["log_loss"], artifact_row.get("holdout_log_loss"))
                    and _matches(raw_metrics["accuracy"], artifact_row.get("holdout_accuracy"))
                    and _matches(calibrated_metrics.get("calibrated_brier"), stored_calibrated.get("calibrated_brier"))
                    and _matches(calibrated_metrics.get("calibrated_log_loss"), stored_calibrated.get("calibrated_log_loss"))
                    and _matches(calibrated_metrics.get("calibration_bias"), stored_calibrated.get("calibration_bias"))
                    and calibrated_metrics.get("holdout_rows") == stored_calibrated.get("holdout_rows")
                    and calibrated_metrics.get("holdout_start_date") == stored_calibrated.get("holdout_start_date")
                    and calibrated_metrics.get("holdout_end_date") == stored_calibrated.get("holdout_end_date")
                )
                numerical_replay_status = "PASS" if replay_metrics_match else "METRICS_MISMATCH"
            except Exception:  # noqa: BLE001 - no numeric fallback on replay failure
                raw_metrics = None
                calibrated_metrics = None
                numerical_replay_status = "FAILED"
        else:
            numerical_replay_status = "CALIBRATOR_IDENTITY_INVALID"
            calibrator_fit_replay_status = "CALIBRATOR_IDENTITY_INVALID"
    elif replay_rows and candidate_scoped and not candidate_evidence_bound:
        numerical_replay_status = "CANDIDATE_HOLDOUT_EVIDENCE_MISSING"
        blockers.append("CANDIDATE_PARTITION_METRICS_MISMATCH")

    if numerical_replay_status != "PASS":
        blockers.append("CANDIDATE_PARTITION_METRICS_MISMATCH")
    if calibrator_fit_replay_status != "PASS":
        blockers.append("CALIBRATOR_NOT_READY")

    dataset_hash = artifact_row.get("training_dataset_hash") or (
        artifact_row.get("artifact_payload") or {}
    ).get("training_dataset_hash")
    training_code_sha = artifact_row.get("training_code_sha") or (
        artifact_row.get("artifact_payload") or {}
    ).get("training_code_sha")
    observed_schema = str(
        artifact_row.get("feature_schema_version")
        or (artifact_row.get("artifact_payload") or {}).get("feature_schema_version")
        or ""
    ).strip()
    observed_corpus_manifest = str(
        corpus_summary.get("observed_corpus_manifest_sha256") or ""
    ).strip().lower()

    if candidate_scoped:
        expected_calibrator = str(binding.get("calibrator_version") or "").strip()
        observed_calibrator = str(calibrator_row.get("calibrator_version") or "").strip()
        expected_calibrator_id = str(binding.get("calibrator_id") or "").strip()
        observed_calibrator_id = str(calibrator_row.get("calibrator_id") or "").strip()
        expected_calibrator_digest = str(binding.get("calibrator_digest") or "").strip().lower()
        declared_calibrator_artifact_sha = str(
            calibrator_row.get("calibration_artifact_sha256") or ""
        ).strip().lower()
        expected_dataset = str(binding.get("dataset_hash") or "").strip().lower()
        expected_code = str(binding.get("code_hash") or "").strip().lower()
        expected_corpus = str(
            binding.get("ordered_corpus_manifest_sha256") or ""
        ).strip().lower()
        observed_dataset = str(dataset_hash or "").strip().lower()
        observed_code = str(training_code_sha or "").strip().lower()
        certification_binding_valid = bool(
            version == bound_version
            and str(artifact_row.get("artifact_id") or "").strip() == bound_artifact_id
            and bound_checksum == observed_artifact_checksum
            and observed_schema == bound_schema
            and expected_calibrator_id == observed_calibrator_id
            and expected_calibrator == observed_calibrator
            and _calibrator_binding_digests_match(
                expected_calibrator_digest,
                row_digest=calibrator_checksum,
                artifact_sha256=declared_calibrator_artifact_sha,
            )
            and _is_sha256(expected_dataset)
            and expected_dataset == observed_dataset
            and _is_sha256(expected_code)
            and expected_code == observed_code
            and _is_sha256(expected_corpus)
            and expected_corpus == observed_corpus_manifest
        )
    else:
        certification_binding_valid = bool(
            certification_row
            and certification_row.get("model_artifact_version") == version
            and certification_row.get("calibrator_version") == calibrator_row.get("calibrator_version")
            and str(certification_row.get("capability_status") or "").upper() == "SHADOW"
            and str(certification_row.get("reason_code") or "") == "CERTIFICATION_REPLAY_REQUIRED"
        )
    immutable_certification_present = bool(immutable_certification)
    if not certification_binding_valid:
        blockers.append("CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE")

    # Preserve corpus-computed attestation verification; never hardcode False here.
    corpus_summary.update({
        "artifact_corpus_hash_bound": _artifact_corpus_hash_bound(
            dataset_hash, persisted_manifest_matches
        ),
        "artifact_training_dataset_hash_valid": _is_sha256(
            str(dataset_hash or "").strip().lower()
        ),
        "artifact_ordered_corpus_manifest_sha256": persisted_manifest_sha256 or None,
        "artifact_ordered_corpus_manifest_matches_observed": persisted_manifest_matches,
        "artifact_training_code_sha_present": bool(str(training_code_sha or "").strip()),
        "calibrator_checksum_persisted": calibrator_checksum_persisted,
        "calibrator_fit_corpus_hash_persisted": False,
        "calibrator_fit_cohort_metadata_valid": calibrator_fit_cohort_metadata_valid,
        "calibrator_fit_replay_status": calibrator_fit_replay_status,
        "calibrator_fit_replay_sha256": calibrator_fit_replay_sha256,
    })
    raw_source_release_evidence = {
        **dict(corpus_summary.get("raw_source_scope_evidence") or {}),
        "schema_version": RAW_SOURCE_RELEASE_EVIDENCE_SCHEMA_VERSION,
        "scope_policy": corpus_summary.get(
            "raw_source_scope_policy", RAW_SOURCE_REPLAY_SCOPE_POLICY
        ),
        "cutover_season": corpus_summary.get(
            "raw_source_scope_min_season", RAW_SOURCE_REPLAY_CUTOVER_SEASON
        ),
        "artifact_id": artifact_row.get("artifact_id"),
        "model_artifact_version": version,
        "artifact_checksum": artifact_row.get("artifact_checksum"),
        "training_dataset_hash": dataset_hash,
        "training_code_sha": training_code_sha,
        "ordered_corpus_manifest_sha256": persisted_manifest_sha256 or None,
        "observed_corpus_manifest_sha256": observed_corpus_manifest or None,
    }
    raw_source_release_evidence_sha256 = _sha256_json(raw_source_release_evidence)
    corpus_summary.update({
        "raw_source_release_evidence": raw_source_release_evidence,
        "raw_source_release_evidence_sha256": raw_source_release_evidence_sha256,
    })
    if persisted_manifest_blockers:
        corpus_summary["artifact_ordered_corpus_manifest_blockers"] = list(
            persisted_manifest_blockers
        )
        if candidate_scoped:
            for code in persisted_manifest_blockers:
                if code not in blockers:
                    blockers.append(code)
    # Both raw-byte persistence and independent hash recomputability are
    # required, matching #3200's fail-closed guard.
    source_raw_persisted = bool(
        corpus_summary.get("source_payload_raw_bytes_persisted")
    )
    source_hash_recomputable = bool(
        corpus_summary.get("source_payload_hash_independently_recomputable")
    )
    expected_raw_scope_policy = (
        RAW_SOURCE_APPROVED_WINDOW_SCOPE_POLICY
        if apply_approved_window
        else RAW_SOURCE_REPLAY_SCOPE_POLICY
    )
    expected_raw_scope_min_season = (
        min(NBA_STD_LAST3_SEASONS.seasons)
        if apply_approved_window
        else RAW_SOURCE_REPLAY_CUTOVER_SEASON
    )
    expected_raw_scope_seasons = (
        list(NBA_STD_LAST3_SEASONS.seasons)
        if apply_approved_window
        else None
    )
    raw_source_scope_valid = bool(
        corpus_summary.get("raw_source_scope_policy")
        == expected_raw_scope_policy
        and corpus_summary.get("raw_source_scope_min_season")
        == expected_raw_scope_min_season
        and corpus_summary.get("raw_source_scope_seasons")
        == expected_raw_scope_seasons
        and corpus_summary.get("raw_source_cohort_reconciliation_valid") is True
        and corpus_summary.get("raw_source_evaluated_game_rows", 0)
        + corpus_summary.get("raw_source_excluded_game_rows", 0)
        == corpus_summary.get("raw_source_full_corpus_game_rows", -1)
    )
    if apply_approved_window:
        # The approved window is the whole candidate corpus: every row must be
        # evaluated against raw evidence, with no excluded rows.
        raw_source_scope_valid = bool(
            raw_source_scope_valid
            and corpus_summary.get("raw_source_excluded_game_rows") == 0
            and corpus_summary.get("raw_source_historical_corpus_proven") is True
        )
    pregame_corpus_ready = bool(
        corpus_integrity_valid
        and corpus_summary.get("artifact_corpus_hash_bound")
        and source_raw_persisted
        and source_hash_recomputable
        and raw_source_scope_valid
        and corpus_summary.get("event_start_timestamp_persisted")
        and corpus_summary.get("event_start_independently_attested")
        and corpus_summary.get("official_settlement_attestation_persisted")
    )
    corpus_summary["pregame_corpus_ready"] = pregame_corpus_ready
    exact_bundle_match = bool(artifact_ready and calibrator_ready and pregame_corpus_ready and certification_binding_valid)

    if not corpus_summary["artifact_corpus_hash_bound"] or not corpus_summary["artifact_training_code_sha_present"]:
        if "CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE" not in blockers:
            blockers.append("CANDIDATE_ARTIFACT_IDENTITY_INCOMPLETE")
    if not pregame_corpus_ready and "SOURCE_PROVENANCE_NOT_CERTIFIED" not in blockers:
        blockers.append("SOURCE_PROVENANCE_NOT_CERTIFIED")

    status = (
        "REPLAY_EVIDENCE_READY_FOR_INDEPENDENT_REVIEW"
        if exact_bundle_match and numerical_replay_status == "PASS"
        else "REPLAY_EVIDENCE_REPRODUCED_BUT_BUNDLE_INCOMPLETE"
        if numerical_replay_status == "PASS"
        else "NUMERICAL_REPLAY_BLOCKED"
    )
    forward_shadow_audit = _forward_shadow_audit(db)
    evidence_identity = {
        "sport": SPORT,
        "forward_shadow_audit": forward_shadow_audit,
        "post_original_holdout_feature_rows": post_original_holdout_feature_rows,
        "artifact_id": artifact_row.get("artifact_id"),
        "model_artifact_version": version,
        "artifact_checksum": artifact_row.get("artifact_checksum"),
        "calibrator_id": calibrator_row.get("calibrator_id"),
        "calibrator_version": calibrator_row.get("calibrator_version"),
        "calibrator_sha256_observed": calibrator_checksum,
        "calibration_artifact_sha256_declared": declared_calibration_digest,
        "calibration_artifact_sha256_observed": observed_calibration_payload_sha256,
        "calibration_artifact_digest_and_identity_valid": calibrator_checksum_persisted,
        "calibrator_fit_replay_status": calibrator_fit_replay_status,
        "calibrator_fit_replay_sha256": calibrator_fit_replay_sha256,
        "observed_corpus_manifest_sha256": corpus_summary.get("observed_corpus_manifest_sha256"),
        "artifact_ordered_corpus_manifest_sha256": persisted_manifest_sha256 or None,
        "artifact_ordered_corpus_manifest_matches_observed": persisted_manifest_matches,
        "raw_source_proof_kind": corpus_summary.get("raw_source_proof_kind"),
        "raw_source_prospective_cohort_proven": corpus_summary.get(
            "raw_source_prospective_cohort_proven"
        ),
        "raw_source_historical_corpus_proven": corpus_summary.get(
            "raw_source_historical_corpus_proven"
        ),
        "raw_source_release_evidence": raw_source_release_evidence,
        "raw_source_release_evidence_sha256": raw_source_release_evidence_sha256,
        "feature_reconstruction_status": corpus_summary.get("feature_reconstruction_status"),
        "artifact_ready": artifact_ready,
        "calibrator_ready": calibrator_ready,
        "pregame_corpus_ready": pregame_corpus_ready,
        "exact_bundle_match": exact_bundle_match,
        "certification_binding_valid": certification_binding_valid,
        "immutable_certification_record_present": immutable_certification_present,
        "numerical_replay_status": numerical_replay_status,
        "raw_metrics": raw_metrics,
        "calibrated_metrics": calibrated_metrics,
        "blockers": sorted(set(blockers)),
    }
    return {
        "sport": SPORT,
        "status": status,
        "blockers": sorted(set(blockers)),
        "model_artifact_id": artifact_row.get("artifact_id"),
        "model_artifact_version": version,
        "model_family": artifact.model_family,
        "artifact_checksum": artifact_row.get("artifact_checksum"),
        "artifact_integrity_valid": artifact_integrity_valid,
        "artifact_ready": artifact_ready,
        "training_dataset_hash": dataset_hash,
        "training_code_sha": training_code_sha,
        "ordered_corpus_manifest_sha256": persisted_manifest_sha256 or None,
        "ordered_corpus_manifest_matches_observed": persisted_manifest_matches,
        "calibrator_id": calibrator_row.get("calibrator_id"),
        "calibrator_version": calibrator_row.get("calibrator_version"),
        "calibrator_sha256_observed": calibrator_checksum,
        "calibrator_digest": calibrator_checksum,
        "calibrator_model_artifact_version_match": calibrator_identity_valid,
        "calibrator_checksum_persisted": calibrator_checksum_persisted,
        "calibrator_fit_cohort_metadata_valid": calibrator_fit_cohort_metadata_valid,
        "calibrator_fit_replay_status": calibrator_fit_replay_status,
        "calibrator_fit_replay_sha256": calibrator_fit_replay_sha256,
        "calibrator_fit_replay_metrics": calibrator_fit_replay_metrics,
        "calibrator_fit_evidence_ready": calibrator_fit_evidence_ready,
        "calibrator_ready": calibrator_ready,
        "calibration_row_count": calibrator_row.get("calibration_row_count"),
        "calibration_metrics": {
            "brier": calibrator_row.get("brier"),
            "log_loss": calibrator_row.get("log_loss"),
            "ece": calibrator_row.get("ece"),
            "calibration_bias": calibrator_row.get("calibration_bias"),
        },
        "pregame_corpus": corpus_summary,
        "raw_source_release_evidence": raw_source_release_evidence,
        "raw_source_release_evidence_sha256": raw_source_release_evidence_sha256,
        "raw_source_proof_kind": corpus_summary.get("raw_source_proof_kind"),
        "raw_source_prospective_cohort_proven": corpus_summary.get(
            "raw_source_prospective_cohort_proven"
        ),
        "raw_source_historical_corpus_proven": corpus_summary.get(
            "raw_source_historical_corpus_proven"
        ),
        "raw_source_cohort_reconciliation_valid": corpus_summary.get(
            "raw_source_cohort_reconciliation_valid"
        ),
        "raw_source_scope_min_season": corpus_summary.get(
            "raw_source_scope_min_season"
        ),
        "raw_source_scope_policy": corpus_summary.get(
            "raw_source_scope_policy"
        ),
        "raw_source_scope_seasons": corpus_summary.get(
            "raw_source_scope_seasons"
        ),
        "raw_source_full_corpus_game_rows": corpus_summary.get(
            "raw_source_full_corpus_game_rows"
        ),
        "raw_source_evaluated_game_rows": corpus_summary.get(
            "raw_source_evaluated_game_rows"
        ),
        "raw_source_excluded_game_rows": corpus_summary.get(
            "raw_source_excluded_game_rows"
        ),
        "forward_shadow_audit": forward_shadow_audit,
        "post_original_holdout_feature_rows": post_original_holdout_feature_rows,
        "pregame_corpus_ready": pregame_corpus_ready,
        "exact_bundle_match": exact_bundle_match,
        "certification_summary_status": certification_row.get("capability_status") if certification_row else None,
        "certification_summary_reason": certification_row.get("reason_code") if certification_row else None,
        "certification_binding_valid": certification_binding_valid,
        "candidate_scoped_replay": candidate_scoped,
        "replay_scope": "CANDIDATE_BOUND" if candidate_scoped else "REGISTERED_INCUMBENT",
        "candidate_binding_attested": bool(candidate_scoped and certification_binding_valid),
        "immutable_certification_record_present": immutable_certification_present,
        "numerical_replay_status": numerical_replay_status,
        "numerical_replay_metrics_match": replay_metrics_match,
        "raw_holdout_metrics": raw_metrics,
        "calibrated_holdout_metrics": calibrated_metrics,
        "replay_evidence_sha256": _sha256_json(evidence_identity),
        "immutable_replay_receipt_persisted": False,
        "automatic_certification": False,
        "automatic_promotion": False,
        "probability_publishable": False,
        "rank_eligible": False,
        "can_execute": False,
        "next_gate": (
            "PERSIST_ARTIFACT_CORPUS_AND_TRAINING_CODE_BINDING; "
            "PERSIST_CALIBRATOR_CHECKSUM_AND_WALK_FORWARD_FIT_EVIDENCE; "
            "ADD_EVENT_START_AND_OFFICIAL_SETTLEMENT_ATTESTATION; "
            "THEN_INDEPENDENT_SIRT_REVIEW"
        ),
    }


__all__ = [
    "ATTESTATION_INVENTORY_ABSENT",
    "RAW_SOURCE_BINDING_INVENTORY_ABSENT",
    "RAW_SOURCE_BINDING_INVENTORY_EMPTY",
    "RAW_SOURCE_BINDING_INVENTORY_READY",
    "RAW_SOURCE_BINDING_INVENTORY_READ_ERROR",
    "RAW_SOURCE_APPROVED_WINDOW_SCOPE_POLICY",
    "RAW_SOURCE_BINDING_TABLE",
    "RAW_SOURCE_PROOF_HISTORICAL",
    "RAW_SOURCE_PROOF_NONE",
    "RAW_SOURCE_PROOF_PROSPECTIVE",
    "RAW_SOURCE_RELEASE_EVIDENCE_SCHEMA_VERSION",
    "RAW_SOURCE_REPLAY_CUTOVER_SEASON",
    "RAW_SOURCE_REPLAY_SCOPE_POLICY",
    "RAW_SOURCE_SNAPSHOT_INVENTORY_ABSENT",
    "RAW_SOURCE_SNAPSHOT_INVENTORY_EMPTY",
    "RAW_SOURCE_SNAPSHOT_INVENTORY_READY",
    "RAW_SOURCE_SNAPSHOT_INVENTORY_READ_ERROR",
    "RAW_SOURCE_SNAPSHOT_TABLE",
    "_read_raw_source_inventory",
    "_verify_raw_source_evidence",
    "ATTESTATION_INVENTORY_EMPTY",
    "ATTESTATION_INVENTORY_READ_ERROR",
    "ATTESTATION_INVENTORY_READY",
    "ATTESTATION_RECEIPT_TABLE",
    "CAN_EXECUTE",
    "CORPUS_MANIFEST_SCHEMA_VERSION",
    "REQUIRED_CANDIDATE_BINDING_KEYS",
    "SOURCE_CAPTURE_ATTESTATION_TABLE",
    "TRUSTED_EVENT_START_PRODUCERS",
    "TRUSTED_SETTLEMENT_PRODUCERS",
    "_adapt_source_capture_receipt_to_row",
    "_calibrator_binding_digests_match",
    "_canonical_payload_sha256",
    "_event_start_identity_payload",
    "_event_start_independently_attested",
    "_official_settlement_attested",
    "_read_attestation_inventory",
    "_read_source_payload_archive_inventory",
    "_resolve_candidate_replay_evidence",
    "_settlement_identity_payload",
    "candidate_binding_complete",
    "_artifact_corpus_hash_bound",
    "fit_window_dataset_sha256",
    "load_governed_corpus",
    "ordered_corpus_manifest_sha256",
    "run_nba_team_event_certification_replay",
]
