"""Prospective immutable NBA team-event source payload archives (#1950 / #3200).

Persists the exact UTF-8 preimage whose SHA-256 equals a training row's
``source_payload_sha256``. Archive rows and provenance counts are diagnostic
inventory only. The raw-byte store is the sole authority that sets the two
certification replay flags; archive rows alone never set them.

This module never certifies, promotes, publishes, ranks, or executes.
Historical pretip archives cannot be invented. ``can_execute=false``.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping

CAN_EXECUTE = False
SPORT = "NBA"
HASH_SCOPE = "SPORTSDATAVERSE_CSV_ROW_CANONICAL_JSON_V1"
ARCHIVE_TABLE = "wow_nba_team_event_source_payload_archives"
ARCHIVE_FIELDS = (
    "archive_id,archived_at,game_id,sport,source_provider,source_endpoint,"
    "source_retrieved_at,source_payload_sha256,payload_preimage_utf8,"
    "payload_preimage_bytes,hash_scope,can_execute"
)
PREIMAGE_ROW_KEY = "_wow_source_payload_preimage"
INVENTORY_ABSENT = "SOURCE_PAYLOAD_ARCHIVE_TABLE_ABSENT"
INVENTORY_READ_ERROR = "SOURCE_PAYLOAD_ARCHIVE_READ_ERROR"
INVENTORY_EMPTY = "SOURCE_PAYLOAD_ARCHIVES_EMPTY"
INVENTORY_READY = "SOURCE_PAYLOAD_ARCHIVES_LOADED"
_HASH = re.compile(r"^[0-9a-f]{64}$")


class NbaSourcePayloadArchiveError(RuntimeError):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code


def _is_sha256(value: Any) -> bool:
    token = str(value or "").strip().lower()
    return bool(_HASH.fullmatch(token))


def _is_undefined_relation(exc: BaseException) -> bool:
    text = f"{getattr(exc, 'code', '')} {exc}".lower()
    return (
        "undefined_table" in text
        or "does not exist" in text
        or "42p01" in text
        or "could not find the table" in text
    )


def canonical_source_row_preimage_utf8(raw_row: Mapping[str, Any]) -> str:
    """Exact preimage used by SportsDataverse NBA training-row hashing."""
    if not isinstance(raw_row, Mapping) or not raw_row:
        raise NbaSourcePayloadArchiveError("SOURCE_PAYLOAD_PREIMAGE_INVALID")
    material = {
        key: value
        for key, value in raw_row.items()
        if key not in {PREIMAGE_ROW_KEY, "_wow_source_observed_at"}
    }
    if not material:
        raise NbaSourcePayloadArchiveError("SOURCE_PAYLOAD_PREIMAGE_EMPTY")
    try:
        return json.dumps(
            material, sort_keys=True, separators=(",", ":"), default=str
        )
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise NbaSourcePayloadArchiveError("SOURCE_PAYLOAD_PREIMAGE_INVALID") from exc


def source_payload_sha256_from_raw_row(raw_row: Mapping[str, Any]) -> str:
    preimage = canonical_source_row_preimage_utf8(raw_row)
    return hashlib.sha256(preimage.encode("utf-8")).hexdigest()


def attach_preimage_to_normalized_row(
    normalized: Mapping[str, Any],
    raw_row: Mapping[str, Any],
) -> dict[str, Any]:
    """Copy a normalized training row and attach the transient preimage field."""
    row = dict(normalized)
    preimage = canonical_source_row_preimage_utf8(raw_row)
    digest = hashlib.sha256(preimage.encode("utf-8")).hexdigest()
    declared = str(row.get("source_payload_sha256") or "").strip().lower()
    if declared and declared != digest:
        raise NbaSourcePayloadArchiveError("SOURCE_PAYLOAD_HASH_MISMATCH")
    row["source_payload_sha256"] = digest
    row[PREIMAGE_ROW_KEY] = preimage
    return row


def strip_transient_archive_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    """Remove transient archive fields before training-table upsert."""
    return {
        key: value
        for key, value in row.items()
        if not str(key).startswith("_wow_source_payload")
    }


def build_archive_insert_row(normalized_with_preimage: Mapping[str, Any]) -> dict[str, Any]:
    """Build a service-role insert payload (no archived_at; DB owns the clock)."""
    game_id = str(normalized_with_preimage.get("game_id") or "").strip()
    provider = str(normalized_with_preimage.get("source_provider") or "").strip()
    endpoint = str(normalized_with_preimage.get("source_endpoint") or "").strip()
    retrieved = str(normalized_with_preimage.get("source_retrieved_at") or "").strip()
    digest = str(normalized_with_preimage.get("source_payload_sha256") or "").strip().lower()
    preimage = str(normalized_with_preimage.get(PREIMAGE_ROW_KEY) or "")
    if not game_id or not provider or not endpoint or not retrieved:
        raise NbaSourcePayloadArchiveError("SOURCE_PAYLOAD_ARCHIVE_IDENTITY_INVALID")
    if not _is_sha256(digest) or not preimage:
        raise NbaSourcePayloadArchiveError("SOURCE_PAYLOAD_ARCHIVE_PREIMAGE_INVALID")
    recomputed = hashlib.sha256(preimage.encode("utf-8")).hexdigest()
    if recomputed != digest:
        raise NbaSourcePayloadArchiveError("SOURCE_PAYLOAD_ARCHIVE_HASH_MISMATCH")
    encoded = preimage.encode("utf-8")
    return {
        "game_id": game_id,
        "sport": SPORT,
        "source_provider": provider,
        "source_endpoint": endpoint,
        "source_retrieved_at": retrieved,
        "source_payload_sha256": digest,
        "payload_preimage_utf8": preimage,
        "payload_preimage_bytes": len(encoded),
        "hash_scope": HASH_SCOPE,
        "can_execute": False,
    }


def verify_archive_against_training_row(
    training_row: Mapping[str, Any],
    archive: Mapping[str, Any],
) -> bool:
    """True only when archive bytes independently recompute the training hash."""
    if not isinstance(training_row, Mapping) or not isinstance(archive, Mapping):
        return False
    if str(archive.get("sport") or "").strip().upper() != SPORT:
        return False
    if archive.get("can_execute") is True:
        return False
    if str(archive.get("hash_scope") or "").strip() != HASH_SCOPE:
        return False
    game_id = str(training_row.get("game_id") or "").strip()
    if not game_id or game_id != str(archive.get("game_id") or "").strip():
        return False
    declared = str(training_row.get("source_payload_sha256") or "").strip().lower()
    archive_digest = str(archive.get("source_payload_sha256") or "").strip().lower()
    preimage = str(archive.get("payload_preimage_utf8") or "")
    if not _is_sha256(declared) or not _is_sha256(archive_digest) or not preimage:
        return False
    if declared != archive_digest:
        return False
    try:
        encoded = preimage.encode("utf-8")
    except UnicodeEncodeError:
        return False
    declared_bytes = archive.get("payload_preimage_bytes")
    if declared_bytes is not None:
        try:
            if int(declared_bytes) != len(encoded):
                return False
        except (ValueError, TypeError):
            return False
    return hashlib.sha256(encoded).hexdigest() == declared


def evaluate_corpus_source_payload_provenance(
    training_rows: list[Mapping[str, Any]],
    archives: list[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Compute archive-only diagnostic provenance counts.

    The boolean fields describe archive coverage for this inventory only.
    They must not set the two certification replay flags; the raw-byte store
    is the sole authority for those flags. Missing archives or partial
    coverage report False here, and coverage never counts without matching
    bytes and hash proof.
    """
    rows = [row for row in training_rows if isinstance(row, Mapping)]
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    seen_keys: set[tuple[str, str]] = set()
    for raw in archives or []:
        if not isinstance(raw, Mapping):
            continue
        game_id = str(raw.get("game_id") or "").strip()
        digest = str(raw.get("source_payload_sha256") or "").strip().lower()
        if not game_id or not _is_sha256(digest):
            continue
        key = (game_id, digest)
        # Ambiguous duplicate archives fail closed for that key.
        # Track seen_keys so an odd number of duplicates cannot re-admit the key.
        if key in seen_keys:
            by_key.pop(key, None)
            continue
        seen_keys.add(key)
        by_key[key] = dict(raw)

    matched = 0
    for row in rows:
        game_id = str(row.get("game_id") or "").strip()
        digest = str(row.get("source_payload_sha256") or "").strip().lower()
        archive = by_key.get((game_id, digest))
        if archive is not None and verify_archive_against_training_row(row, archive):
            matched += 1

    # Diagnostic only: these booleans cannot set the replay flags, which
    # require verified raw-byte evidence.
    complete = bool(rows) and matched == len(rows)
    return {
        "source_payload_archive_rows_loaded": len(by_key),
        "source_payload_archive_rows_matched": matched,
        "source_payload_archive_rows_required": len(rows),
        "source_payload_raw_bytes_persisted": complete,
        "source_payload_hash_independently_recomputable": complete,
        "can_execute": False,
    }


def persist_source_payload_archives(
    client: Any,
    normalized_rows: list[Mapping[str, Any]],
    *,
    only_game_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Insert archive rows for normalized NBA rows that carry a preimage.

    Missing table → typed skip (hydration continues). Duplicate key → ignore.
    Never updates or deletes. Never sets can_execute true.
    """
    inserts: list[dict[str, Any]] = []
    for raw in normalized_rows:
        if not isinstance(raw, Mapping):
            continue
        if PREIMAGE_ROW_KEY not in raw:
            continue
        game_id = str(raw.get("game_id") or "").strip()
        if only_game_ids is not None and game_id not in only_game_ids:
            continue
        if str(raw.get("source_provider") or "").strip().upper() != "SPORTSDATAVERSE_ESPN":
            continue
        inserts.append(build_archive_insert_row(raw))
    if not inserts:
        return {
            "status": "SOURCE_PAYLOAD_ARCHIVE_NOTHING_TO_PERSIST",
            "attempted": 0,
            "persisted": 0,
            "can_execute": False,
        }
    persisted = 0
    try:
        for offset in range(0, len(inserts), 100):
            batch = inserts[offset:offset + 100]
            client.table(ARCHIVE_TABLE).upsert(
                batch,
                on_conflict="game_id,source_payload_sha256",
                ignore_duplicates=True,
            ).execute()
            persisted += len(batch)
    except Exception as exc:  # noqa: BLE001 - typed skip when table absent
        if _is_undefined_relation(exc):
            return {
                "status": INVENTORY_ABSENT,
                "attempted": len(inserts),
                "persisted": 0,
                "can_execute": False,
            }
        raise NbaSourcePayloadArchiveError(
            "SOURCE_PAYLOAD_ARCHIVE_WRITE_FAILED", str(exc)[:240]
        ) from exc
    return {
        "status": "SOURCE_PAYLOAD_ARCHIVES_PERSISTED",
        "attempted": len(inserts),
        "persisted": persisted,
        "can_execute": False,
    }


def read_source_payload_archives(
    db: Any,
    *,
    read_all_fn: Any,
) -> tuple[list[dict[str, Any]], str]:
    """Load archives via the certification-replay pagination helper."""
    try:
        rows = read_all_fn(
            db,
            ARCHIVE_TABLE,
            ARCHIVE_FIELDS,
            order_by=("game_id", "archive_id"),
        )
    except Exception as exc:  # noqa: BLE001
        if _is_undefined_relation(exc):
            return [], INVENTORY_ABSENT
        return [], INVENTORY_READ_ERROR
    if not rows:
        return [], INVENTORY_EMPTY
    return rows, INVENTORY_READY


__all__ = [
    "ARCHIVE_TABLE",
    "CAN_EXECUTE",
    "HASH_SCOPE",
    "INVENTORY_ABSENT",
    "INVENTORY_EMPTY",
    "INVENTORY_READ_ERROR",
    "INVENTORY_READY",
    "NbaSourcePayloadArchiveError",
    "PREIMAGE_ROW_KEY",
    "attach_preimage_to_normalized_row",
    "build_archive_insert_row",
    "canonical_source_row_preimage_utf8",
    "evaluate_corpus_source_payload_provenance",
    "persist_source_payload_archives",
    "read_source_payload_archives",
    "source_payload_sha256_from_raw_row",
    "strip_transient_archive_fields",
    "verify_archive_against_training_row",
]
