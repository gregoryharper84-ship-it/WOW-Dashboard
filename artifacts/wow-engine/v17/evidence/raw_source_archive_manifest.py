"""WOW V17 Immutable Raw-Source Archive Manifest Contract (e.g. wow-nba-raw / #3200).

Enforces:
- Strict separation between PROSPECTIVE_PREGAME_CAPTURE (retrieved_at_utc < event_start_utc)
  and HISTORICAL_CORPUS_BACKFILL (reproducible historical bytes; never valid as pregame proof).
- Byte-level 64-hex SHA-256 verification and byte-size parity.
- Fail-closed Pydantic v2 frozen/forbid schemas, can_execute=False, V17_TERMINAL_REDUCER.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Dict, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

CaptureMode = Literal["PROSPECTIVE_PREGAME_CAPTURE", "HISTORICAL_CORPUS_BACKFILL"]
SHA256_PATTERN = r"^[0-9a-f]{64}$"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _require_tz_aware(dt: datetime, field_name: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"TIMEZONE_NAIVE_TIMESTAMP:{field_name}")
    return dt.astimezone(timezone.utc)


class RawArchiveObjectRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    object_key: str = Field(..., min_length=3)
    sport: str = Field(..., min_length=2)
    lane: Literal["LLP_TEAM_BETTING_ENGINE", "WOW_PROP_LANE"]
    event_id: str = Field(..., min_length=1)
    competition_scope: str = Field(..., min_length=1)  # e.g. "NBA_W3STD_REGULAR_SEASON"
    source_id: str = Field(..., min_length=1)
    source_url: str = Field(..., min_length=8)
    capture_mode: CaptureMode
    event_start_utc: datetime
    retrieved_at_utc: datetime
    byte_size: StrictInt = Field(..., gt=0)
    sha256: str = Field(..., pattern=SHA256_PATTERN)
    source_rights_status: Literal["APPROVED", "PENDING_SIRT_ACCEPTANCE", "BLOCKED"]

    @field_validator("sport")
    @classmethod
    def _norm_sport(cls, v: str) -> str:
        sport = v.strip().upper()
        if len(sport) < 2:
            raise ValueError("SPORT_EMPTY_OR_INVALID")
        return sport

    @field_validator("object_key")
    @classmethod
    def _validate_object_key(cls, v: str) -> str:
        key = PurePosixPath(v)
        if ("\\" in v or key.is_absolute() or any(part in ("", ".", "..") for part in v.split("/"))
                or key.as_posix() != v):
            raise ValueError(f"PATH_TRAVERSAL_BLOCKED:{v}")
        return v

    @field_validator("event_start_utc", "retrieved_at_utc")
    @classmethod
    def _validate_utc(cls, v: datetime, info) -> datetime:
        return _require_tz_aware(v, info.field_name)

    @model_validator(mode="after")
    def _enforce_capture_chronology(self) -> "RawArchiveObjectRecord":
        if self.capture_mode == "PROSPECTIVE_PREGAME_CAPTURE":
            if self.retrieved_at_utc >= self.event_start_utc:
                raise ValueError(
                    "POST_EVENT_CAPTURE_FORBIDDEN:"
                    f"retrieved_at_utc({self.retrieved_at_utc.isoformat()}) >= "
                    f"event_start_utc({self.event_start_utc.isoformat()})"
                )
        return self

    @property
    def eligible_as_pregame_proof(self) -> bool:
        # Metadata eligibility only. The archive verifier does not authenticate
        # retrieval clocks or rights receipts and cannot establish certification.
        return (
            self.capture_mode == "PROSPECTIVE_PREGAME_CAPTURE"
            and self.retrieved_at_utc < self.event_start_utc
            and self.source_rights_status == "APPROVED"
        )


class RawArchiveManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["WOW_V17_RAW_ARCHIVE_MANIFEST_V1"] = "WOW_V17_RAW_ARCHIVE_MANIFEST_V1"
    bucket_name: str = Field(..., min_length=3)
    sport: str = Field(..., min_length=2)
    generated_at_utc: datetime = Field(default_factory=utc_now)
    expected_event_count: StrictInt = Field(..., ge=0)
    objects: Tuple[RawArchiveObjectRecord, ...]
    can_execute: Literal[False] = False
    terminal_authority: Literal["V17_TERMINAL_REDUCER"] = "V17_TERMINAL_REDUCER"

    @field_validator("sport")
    @classmethod
    def _norm_sport(cls, v: str) -> str:
        sport = v.strip().upper()
        if len(sport) < 2:
            raise ValueError("SPORT_EMPTY_OR_INVALID")
        return sport

    @field_validator("generated_at_utc")
    @classmethod
    def _validate_gen_utc(cls, v: datetime) -> datetime:
        return _require_tz_aware(v, "generated_at_utc")

    @model_validator(mode="after")
    def _validate_manifest_integrity(self) -> "RawArchiveManifest":
        seen_keys = set()
        for obj in self.objects:
            if obj.sport != self.sport:
                raise ValueError(f"CROSS_SPORT_OBJECT_FORBIDDEN:{obj.sport}!={self.sport}")
            if obj.object_key in seen_keys:
                raise ValueError(f"DUPLICATE_OBJECT_KEY:{obj.object_key}")
            seen_keys.add(obj.object_key)
        return self

    def canonical_sha256(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode("utf-8")
        return sha256_bytes(payload)


def verify_archive_manifest_against_disk(
    manifest: RawArchiveManifest,
    archive_root: Path,
) -> Dict[str, object]:
    """Read-only byte verification of every manifest object against local/mounted raw storage."""
    missing_keys: List[str] = []
    sha_mismatches: List[str] = []
    size_mismatches: List[str] = []
    unapproved_rights: List[str] = []

    prospective_count = 0
    backfill_count = 0
    root = archive_root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("ARCHIVE_ROOT_NOT_DIRECTORY")
    declared_events = {obj.event_id for obj in manifest.objects}
    failed_events = set()

    for obj in manifest.objects:
        if obj.capture_mode == "PROSPECTIVE_PREGAME_CAPTURE":
            prospective_count += 1
        else:
            backfill_count += 1

        if obj.source_rights_status != "APPROVED":
            unapproved_rights.append(obj.object_key)

        target = (root / obj.object_key).resolve()
        if not target.is_relative_to(root):
            raise ValueError(f"PATH_TRAVERSAL_BLOCKED:{obj.object_key}")

        if not target.is_file():
            missing_keys.append(obj.object_key)
            failed_events.add(obj.event_id)
            continue

        raw_bytes = target.read_bytes()
        if len(raw_bytes) != obj.byte_size:
            size_mismatches.append(obj.object_key)
            failed_events.add(obj.event_id)
        if sha256_bytes(raw_bytes) != obj.sha256:
            sha_mismatches.append(obj.object_key)
            failed_events.add(obj.event_id)

    archived_events = len(declared_events - failed_events)
    unaccounted_events = max(0, manifest.expected_event_count - archived_events)

    blockers: List[str] = []
    if not manifest.objects or manifest.expected_event_count == 0:
        blockers.append("RAW_ARCHIVE_EMPTY")
    if len(declared_events) > manifest.expected_event_count:
        blockers.append("RAW_ARCHIVE_UNEXPECTED_EVENTS")
    if missing_keys:
        blockers.append("RAW_ARCHIVE_OBJECTS_MISSING")
    if sha_mismatches:
        blockers.append("RAW_ARCHIVE_SHA256_MISMATCH")
    if size_mismatches:
        blockers.append("RAW_ARCHIVE_BYTE_SIZE_MISMATCH")
    if unaccounted_events > 0:
        blockers.append("RAW_ARCHIVE_COMPLETENESS_GAP")
    if unapproved_rights:
        blockers.append("RAW_ARCHIVE_SOURCE_RIGHTS_UNAPPROVED")

    return {
        "schema_version": "WOW_V17_RAW_ARCHIVE_RECEIPT_V1",
        "bucket_name": manifest.bucket_name,
        "sport": manifest.sport,
        "manifest_sha256": manifest.canonical_sha256(),
        "expected_event_count": manifest.expected_event_count,
        "archived_event_count": archived_events,
        "declared_event_count": len(declared_events),
        "verification_scope": "LOCAL_BYTE_INTEGRITY_AND_DECLARED_METADATA_ONLY",
        "source_rights_independently_verified": False,
        "pregame_timestamp_independently_verified": False,
        "unaccounted_events": unaccounted_events,
        "prospective_pregame_objects": prospective_count,
        "historical_backfill_objects": backfill_count,
        "missing_keys": missing_keys,
        "sha_mismatches": sha_mismatches,
        "size_mismatches": size_mismatches,
        "unapproved_rights_keys": unapproved_rights,
        "passed": len(blockers) == 0,
        "typed_blockers": blockers,
        "can_execute": False,
        "terminal_authority": "V17_TERMINAL_REDUCER",
    }

