"""Opt-in raw NBA source payload storage for forward-only schedule rows.

Writers for the unapplied migration
``migrations/20261217_nba_raw_source_payload_storage.sql``. Exact response
bytes live in the private ``wow-nba-raw`` bucket; snapshot and binding metadata
live in two append-only tables. Only genuinely new canonical
``SPORTSDATAVERSE_ESPN`` training rows receive bindings.

No probability, calibration, certification, publication, ranking or execution
behaviour changes. ``can_execute`` stays false.
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import re
from typing import Any, Mapping, Sequence

from v17.nba_raw_source_extractor import (
    DATASET,
    EXTRACTOR_VERSION,
    MAX_RAW_SOURCE_BYTES,
    PROVIDER,
    NbaRawSourceExtractorError,
    admit_schedule_rows,
    extractor_code_sha256,
    index_raw_rows_by_game_id,
    source_payload_sha256,
)

RAW_BUCKET = "wow-nba-raw"
SNAPSHOT_TABLE = "wow_nba_source_snapshots"
BINDING_TABLE = "wow_nba_training_source_bindings"
TRAINING_TABLE = "wow_nba_training_games"
SNAPSHOT_FIELDS = (
    "snapshot_id,provider,dataset,season,source_url,source_raw_sha256,"
    "raw_byte_count,can_execute"
)
BINDING_FIELDS = (
    "game_id,snapshot_id,source_payload_sha256,extractor_version,"
    "extractor_code_sha256,can_execute"
)
SOURCE_URL_TEMPLATE = (
    "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/"
    "espn_nba_schedules/nba_schedule_{season}.csv"
)
# SHA-256 of v17/nba_raw_source_extractor.py for the released extractor.
# A behavior change needs a new extractor version and hash.
EXTRACTOR_CODE_SHA256 = "be2e1d2f27e0733ff605af0a6027e2fc8a88d144d4ff5e7b982d44fbf9452e73"
ALLOWLISTED_EXTRACTOR_VERSIONS = frozenset({EXTRACTOR_VERSION})

_LOWER_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class NbaRawSourceStorageError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_LOWER_SHA256.fullmatch(value))


def _valid_season(value: Any) -> bool:
    return type(value) is int and value > 0


def canonical_source_url(season: int) -> str:
    return SOURCE_URL_TEMPLATE.format(season=season)


def object_key(season: int, source_raw_sha256: str) -> str:
    """Derive the immutable object key from snapshot fields."""
    if not _valid_season(season) or not _is_sha256(source_raw_sha256):
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_OBJECT_KEY_INVALID")
    return f"nba/sportsdataverse/schedules/{season}/{source_raw_sha256}.csv"


def resolve_allowlisted_extractor(version: Any) -> str:
    """Return the pinned code hash for an allowlisted local extractor.

    Only the local frozen implementation may run. Stored database strings are
    never treated as executable names or code.
    """
    token = version.strip() if isinstance(version, str) else ""
    if token not in ALLOWLISTED_EXTRACTOR_VERSIONS:
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_EXTRACTOR_NOT_ALLOWED")
    computed = extractor_code_sha256()
    if computed != EXTRACTOR_CODE_SHA256:
        raise NbaRawSourceStorageError(
            "NBA_RAW_SOURCE_EXTRACTOR_CODE_HASH_MISMATCH"
        )
    return computed


def _aware_iso(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return False
    return parsed.utcoffset() is not None


def _is_duplicate_db_error(exc: BaseException) -> bool:
    code = str(getattr(exc, "code", "") or "")
    text = str(exc).lower()
    return (
        code == "23505"
        or "duplicate key value" in text
        or "unique constraint" in text
    )


def _is_duplicate_storage_error(exc: BaseException) -> bool:
    status = (
        getattr(exc, "status_code", None)
        or getattr(exc, "status", None)
        or getattr(exc, "statusCode", None)
    )
    code = getattr(exc, "code", None)
    if str(status) == "409" or str(code) == "409":
        return True
    text = str(exc).lower()
    return any(token in text for token in ("already exists", "duplicate", "409"))


def _existing_training_game_ids(client: Any, game_ids: Sequence[str]) -> set[str]:
    """Read existing training IDs; any malformed response fails closed."""
    existing: set[str] = set()
    for offset in range(0, len(game_ids), 100):
        batch = list(game_ids[offset:offset + 100])
        try:
            result = (
                client.table(TRAINING_TABLE)
                .select("game_id")
                .in_("game_id", batch)
                .execute()
            )
        except Exception as exc:  # noqa: BLE001 - fail closed on unreadable boundary
            raise NbaRawSourceStorageError(
                "NBA_RAW_SOURCE_EXISTING_IDS_READ_FAILED"
            ) from exc
        rows = getattr(result, "data", None)
        if not isinstance(rows, list):
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_EXISTING_IDS_UNVERIFIED")
        wanted = set(batch)
        for row in rows:
            if not isinstance(row, Mapping):
                raise NbaRawSourceStorageError("NBA_RAW_SOURCE_EXISTING_IDS_UNVERIFIED")
            game_id = row.get("game_id")
            if not isinstance(game_id, str) or not game_id or game_id not in wanted:
                raise NbaRawSourceStorageError("NBA_RAW_SOURCE_EXISTING_IDS_UNVERIFIED")
            existing.add(game_id)
    return existing


def _upload_and_verify_object(
    client: Any,
    key: str,
    raw_bytes: bytes,
    raw_sha256: str,
    byte_count: int,
) -> None:
    """Create-only upload; read back and verify length and digest."""
    try:
        bucket = client.storage.from_(RAW_BUCKET)
        bucket.upload(
            path=key,
            file=raw_bytes,
            file_options={"content-type": "text/csv", "upsert": "false"},
        )
    except Exception as exc:  # noqa: BLE001 - classify duplicate vs failure
        if not _is_duplicate_storage_error(exc):
            raise NbaRawSourceStorageError(
                "NBA_RAW_SOURCE_OBJECT_UPLOAD_FAILED"
            ) from exc
    try:
        downloaded = client.storage.from_(RAW_BUCKET).download(key)
    except Exception as exc:  # noqa: BLE001 - unreadable proof fails closed
        raise NbaRawSourceStorageError(
            "NBA_RAW_SOURCE_OBJECT_READBACK_FAILED"
        ) from exc
    if not isinstance(downloaded, (bytes, bytearray, memoryview)):
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_OBJECT_READBACK_FAILED")
    verified = bytes(downloaded)
    if len(verified) != byte_count:
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_OBJECT_LENGTH_MISMATCH")
    if sha256(verified).hexdigest() != raw_sha256 or verified != raw_bytes:
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_OBJECT_DIGEST_MISMATCH")


def _snapshot_matches(stored: Any, expected: Mapping[str, Any]) -> bool:
    return bool(
        isinstance(stored, Mapping)
        and isinstance(stored.get("snapshot_id"), str)
        and stored.get("snapshot_id").strip()
        and stored.get("provider") == expected["provider"]
        and stored.get("dataset") == expected["dataset"]
        and type(stored.get("season")) is int
        and stored.get("season") == expected["season"]
        and stored.get("source_url") == expected["source_url"]
        and stored.get("source_raw_sha256") == expected["source_raw_sha256"]
        and type(stored.get("raw_byte_count")) is int
        and stored.get("raw_byte_count") == expected["raw_byte_count"]
        and stored.get("can_execute") is False
    )


def _read_snapshot(client: Any, expected: Mapping[str, Any]) -> dict[str, Any]:
    try:
        result = (
            client.table(SNAPSHOT_TABLE)
            .select(SNAPSHOT_FIELDS)
            .eq("provider", expected["provider"])
            .eq("dataset", expected["dataset"])
            .eq("season", expected["season"])
            .eq("source_raw_sha256", expected["source_raw_sha256"])
            .execute()
        )
    except Exception as exc:  # noqa: BLE001 - unreadable proof fails closed
        raise NbaRawSourceStorageError(
            "NBA_RAW_SOURCE_SNAPSHOT_READ_FAILED"
        ) from exc
    rows = getattr(result, "data", None)
    if not isinstance(rows, list) or len(rows) != 1:
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_SNAPSHOT_READ_FAILED")
    if not _snapshot_matches(rows[0], expected):
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_SNAPSHOT_CONFLICT")
    return dict(rows[0])


def _insert_snapshot(client: Any, snapshot_insert: Mapping[str, Any]) -> str:
    try:
        client.table(SNAPSHOT_TABLE).insert(dict(snapshot_insert)).execute()
    except Exception as exc:  # noqa: BLE001 - duplicate must still verify
        if not _is_duplicate_db_error(exc):
            raise NbaRawSourceStorageError(
                "NBA_RAW_SOURCE_SNAPSHOT_WRITE_FAILED"
            ) from exc
    stored = _read_snapshot(client, snapshot_insert)
    return str(stored["snapshot_id"])


def _binding_matches(stored: Any, expected: Mapping[str, Any]) -> bool:
    return bool(
        isinstance(stored, Mapping)
        and stored.get("game_id") == expected["game_id"]
        and stored.get("snapshot_id") == expected["snapshot_id"]
        and stored.get("source_payload_sha256") == expected["source_payload_sha256"]
        and stored.get("extractor_version") == expected["extractor_version"]
        and stored.get("extractor_code_sha256") == expected["extractor_code_sha256"]
        and stored.get("can_execute") is False
    )


def _read_binding(client: Any, game_id: str) -> dict[str, Any]:
    try:
        result = (
            client.table(BINDING_TABLE)
            .select(BINDING_FIELDS)
            .eq("game_id", game_id)
            .execute()
        )
    except Exception as exc:  # noqa: BLE001 - unreadable proof fails closed
        raise NbaRawSourceStorageError(
            "NBA_RAW_SOURCE_BINDING_READ_FAILED"
        ) from exc
    rows = getattr(result, "data", None)
    if not isinstance(rows, list) or len(rows) != 1:
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_BINDING_READ_FAILED")
    return dict(rows[0])


def _insert_binding(client: Any, binding_insert: Mapping[str, Any]) -> dict[str, Any]:
    try:
        client.table(BINDING_TABLE).insert(dict(binding_insert)).execute()
    except Exception as exc:  # noqa: BLE001 - duplicate must verify identity
        if not _is_duplicate_db_error(exc):
            raise NbaRawSourceStorageError(
                "NBA_RAW_SOURCE_BINDING_WRITE_FAILED"
            ) from exc
    stored = _read_binding(client, str(binding_insert["game_id"]))
    if not _binding_matches(stored, binding_insert):
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_BINDING_CONFLICT")
    return stored


def _retained_bindings(client: Any, game_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    bindings: dict[str, dict[str, Any]] = {}
    for offset in range(0, len(game_ids), 100):
        batch = list(game_ids[offset:offset + 100])
        try:
            result = (
                client.table(BINDING_TABLE)
                .select(BINDING_FIELDS)
                .in_("game_id", batch)
                .execute()
            )
        except Exception as exc:  # noqa: BLE001 - fail closed on unreadable evidence
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_BINDING_READ_FAILED") from exc
        rows = getattr(result, "data", None)
        if not isinstance(rows, list):
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_BINDING_READ_FAILED")
        for row in rows:
            if (
                not isinstance(row, Mapping)
                or row.get("game_id") not in batch
                or row.get("game_id") in bindings
            ):
                raise NbaRawSourceStorageError("NBA_RAW_SOURCE_BINDING_READ_FAILED")
            bindings[row["game_id"]] = dict(row)
    return bindings


def _verify_retained_binding(
    client: Any,
    binding: Mapping[str, Any],
    offered: Mapping[str, Any],
    *,
    season: int,
    source_url: str,
    observed_at: str,
    extractor_sha256: str,
    snapshot_cache: dict[str, dict[str, list[dict[str, Any]]]],
) -> None:
    snapshot_id = binding.get("snapshot_id")
    if (
        not isinstance(snapshot_id, str)
        or not snapshot_id.strip()
        or binding.get("source_payload_sha256") != offered.get("source_payload_sha256")
        or binding.get("extractor_version") != EXTRACTOR_VERSION
        or binding.get("extractor_code_sha256") != extractor_sha256
        or binding.get("can_execute") is not False
    ):
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_BINDING_CONFLICT")
    if snapshot_id not in snapshot_cache:
        try:
            result = (
                client.table(SNAPSHOT_TABLE)
                .select(SNAPSHOT_FIELDS)
                .eq("snapshot_id", snapshot_id)
                .execute()
            )
        except Exception as exc:  # noqa: BLE001 - fail closed on unreadable evidence
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_SNAPSHOT_READ_FAILED") from exc
        rows = getattr(result, "data", None)
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_SNAPSHOT_READ_FAILED")
        snapshot = rows[0]
        raw_sha = snapshot.get("source_raw_sha256")
        byte_count = snapshot.get("raw_byte_count")
        if not (
            snapshot.get("snapshot_id") == snapshot_id
            and snapshot.get("provider") == PROVIDER
            and snapshot.get("dataset") == DATASET
            and type(snapshot.get("season")) is int
            and snapshot.get("season") == season
            and snapshot.get("source_url") == source_url
            and _is_sha256(raw_sha)
            and type(byte_count) is int
            and 1 <= byte_count <= MAX_RAW_SOURCE_BYTES
            and snapshot.get("can_execute") is False
        ):
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_SNAPSHOT_CONFLICT")
        try:
            downloaded = client.storage.from_(RAW_BUCKET).download(object_key(season, raw_sha))
        except Exception as exc:  # noqa: BLE001 - fail closed on unreadable evidence
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_OBJECT_READBACK_FAILED") from exc
        if not isinstance(downloaded, (bytes, bytearray, memoryview)):
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_OBJECT_READBACK_FAILED")
        payload = bytes(downloaded)
        if len(payload) != byte_count:
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_OBJECT_LENGTH_MISMATCH")
        if sha256(payload).hexdigest() != raw_sha:
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_OBJECT_DIGEST_MISMATCH")
        try:
            snapshot_cache[snapshot_id] = index_raw_rows_by_game_id(payload)
        except NbaRawSourceExtractorError as exc:
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_EXTRACTOR_FAILED") from exc
    try:
        admitted = admit_schedule_rows(
            snapshot_cache[snapshot_id].get(str(offered["game_id"]), []),
            sport="NBA",
            season=season,
            observed_at=observed_at,
        )
    except NbaRawSourceExtractorError as exc:
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_EXTRACTOR_FAILED") from exc
    if len(admitted) != 1:
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_BINDING_CONFLICT")
    raw_row, extracted = admitted[0]
    if (
        not verify_extracted_row(offered, extracted, season=season, source_url=source_url)
        or source_payload_sha256(raw_row) != binding["source_payload_sha256"]
    ):
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_BINDING_CONFLICT")


def verify_extracted_row(
    offered: Any,
    extracted: Any,
    *,
    season: int,
    source_url: str,
) -> bool:
    """Verify source-derived identity/result fields and digest of one row."""
    if not isinstance(offered, Mapping) or not isinstance(extracted, Mapping):
        return False
    if offered.get("game_id") != extracted.get("game_id"):
        return False
    if (
        type(offered.get("season")) is not int
        or offered.get("season") != season
        or extracted.get("season") != season
    ):
        return False
    for key in ("game_date", "home_team_id", "away_team_id", "status"):
        if not isinstance(offered.get(key), str) or offered.get(key) != extracted.get(key):
            return False
    for key in ("home_score", "away_score"):
        if type(offered.get(key)) is not int or offered.get(key) != extracted.get(key):
            return False
    if type(offered.get("home_win")) is not bool or offered.get("home_win") is not extracted.get("home_win"):
        return False
    if offered.get("settled") is not True or extracted.get("settled") is not True:
        return False
    if offered.get("source_provider") != PROVIDER or extracted.get("source_provider") != PROVIDER:
        return False
    if offered.get("source_endpoint") != source_url or extracted.get("source_endpoint") != source_url:
        return False
    offered_sha = offered.get("source_payload_sha256")
    return bool(
        _is_sha256(offered_sha)
        and offered_sha == extracted.get("source_payload_sha256")
    )


def preserve_new_nba_source_rows(
    client: Any,
    *,
    season: int,
    source_url: str,
    raw_bytes: bytes,
    observed_at: str,
    candidates: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Persist exact bytes and bind genuinely new canonical NBA rows.

    Runs before the existing hydration writer. No object, snapshot or binding
    is written when no canonical candidate is genuinely new. Failures are
    typed and never update or delete retained evidence.
    """
    if not _valid_season(season):
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_SEASON_INVALID")
    if source_url != canonical_source_url(season):
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_URL_INVALID")
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_RAW_BYTES_INVALID")
    payload = bytes(raw_bytes)
    if not payload:
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_RAW_EMPTY")
    if len(payload) > MAX_RAW_SOURCE_BYTES:
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_RAW_TOO_LARGE")
    raw_sha256 = sha256(payload).hexdigest()
    derived_key = object_key(season, raw_sha256)
    if not _aware_iso(observed_at):
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_OBSERVED_AT_INVALID")
    extractor_sha256 = resolve_allowlisted_extractor(EXTRACTOR_VERSION)

    # Parse the exact bytes with the pinned extractor before any write.
    try:
        row_index = index_raw_rows_by_game_id(payload)
    except NbaRawSourceExtractorError as exc:
        raise NbaRawSourceStorageError("NBA_RAW_SOURCE_EXTRACTOR_FAILED") from exc

    canonical: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for row in candidates or ():
        if not isinstance(row, Mapping):
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_CANDIDATES_INVALID")
        if row.get("source_provider") != PROVIDER:
            continue
        game_id = row.get("game_id")
        if (
            not isinstance(game_id, str)
            or not game_id
            or game_id != game_id.strip()
            or len(game_id) > 128
            or game_id in seen_ids
        ):
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_CANDIDATES_INVALID")
        seen_ids.add(game_id)
        canonical.append(dict(row))
    if not canonical:
        return {"stored": False, "snapshot_id": None, "binding_game_ids": []}

    existing = _existing_training_game_ids(
        client, [row["game_id"] for row in canonical]
    )
    new_rows = sorted(
        (row for row in canonical if row["game_id"] not in existing),
        key=lambda row: row["game_id"],
    )
    if not new_rows:
        return {"stored": False, "snapshot_id": None, "binding_game_ids": []}

    # Validate every genuinely new row from the same byte buffer before any
    # storage write. Admission/identity/digest failures admit no new rows.
    prepared: list[tuple[str, str]] = []
    for offered in new_rows:
        game_id = str(offered["game_id"])
        try:
            admitted = admit_schedule_rows(
                row_index.get(game_id, []),
                sport="NBA",
                season=season,
                observed_at=observed_at,
            )
        except NbaRawSourceExtractorError as exc:
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_EXTRACTOR_FAILED") from exc
        if not admitted:
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_ROW_MISMATCH")
        if len(admitted) != 1:
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_ROW_NOT_UNIQUE")
        raw_row, extracted = admitted[0]
        if extracted.get("game_id") != game_id:
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_ROW_MISMATCH")
        if not verify_extracted_row(
            offered, extracted, season=season, source_url=source_url
        ):
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_ROW_MISMATCH")
        digest = source_payload_sha256(raw_row)
        if digest != extracted.get("source_payload_sha256"):
            raise NbaRawSourceStorageError("NBA_RAW_SOURCE_ROW_MISMATCH")
        prepared.append((game_id, digest))

    retained = _retained_bindings(client, [game_id for game_id, _ in prepared])
    snapshot_cache: dict[str, dict[str, list[dict[str, Any]]]] = {}
    offered_by_id = {row["game_id"]: row for row in new_rows}
    for game_id, binding in retained.items():
        _verify_retained_binding(
            client, binding, offered_by_id[game_id], season=season,
            source_url=source_url, observed_at=observed_at,
            extractor_sha256=extractor_sha256, snapshot_cache=snapshot_cache,
        )
    unbound = [(game_id, digest) for game_id, digest in prepared if game_id not in retained]
    if not unbound:
        snapshot_ids = {binding["snapshot_id"] for binding in retained.values()}
        return {
            "stored": True,
            "snapshot_id": next(iter(snapshot_ids)) if len(snapshot_ids) == 1 else None,
            "binding_game_ids": [game_id for game_id, _ in prepared],
        }

    _upload_and_verify_object(client, derived_key, payload, raw_sha256, len(payload))
    snapshot_insert = {
        "provider": PROVIDER,
        "dataset": DATASET,
        "season": season,
        "source_url": source_url,
        "source_raw_sha256": raw_sha256,
        "raw_byte_count": len(payload),
        "can_execute": False,
    }
    snapshot_id = _insert_snapshot(client, snapshot_insert)
    for game_id, digest in unbound:
        _insert_binding(
            client,
            {
                "game_id": game_id,
                "snapshot_id": snapshot_id,
                "source_payload_sha256": digest,
                "extractor_version": EXTRACTOR_VERSION,
                "extractor_code_sha256": extractor_sha256,
                "can_execute": False,
            },
        )
    return {
        "stored": True,
        "snapshot_id": snapshot_id,
        "binding_game_ids": [game_id for game_id, _ in prepared],
    }


__all__ = [
    "ALLOWLISTED_EXTRACTOR_VERSIONS",
    "BINDING_FIELDS",
    "BINDING_TABLE",
    "DATASET",
    "EXTRACTOR_CODE_SHA256",
    "EXTRACTOR_VERSION",
    "MAX_RAW_SOURCE_BYTES",
    "NbaRawSourceStorageError",
    "PROVIDER",
    "RAW_BUCKET",
    "SNAPSHOT_FIELDS",
    "SNAPSHOT_TABLE",
    "SOURCE_URL_TEMPLATE",
    "TRAINING_TABLE",
    "canonical_source_url",
    "object_key",
    "preserve_new_nba_source_rows",
    "resolve_allowlisted_extractor",
    "verify_extracted_row",
]
