"""Idempotent historical W3STD NBA archive backfill and completeness receipt.

Backfills the three exact SportsDataverse/ESPN NBA schedule objects (seasons
2024, 2025, 2026 = ending year) into the private ``wow-nba-raw`` bucket and
binds every completed training row to its season snapshot, then verifies the
uploaded bytes, snapshot rows and bindings against the canonical historical
source manifest and emits an immutable archive-completeness receipt.

This module only writes evidence metadata through the unapplied migration
contract of PR #3200 (``20261217_nba_raw_source_payload_storage.sql`` and
``20261217_nba_raw_source_bucket.sql``). It never updates or deletes evidence,
never certifies a model, never changes a probability and never executes or
places a wager. ``can_execute=False``; ``probability_publishable=False``;
``V17_TERMINAL_REDUCER`` remains the sole terminal authority.

Historical backfill proves source-byte reproducibility only. It does NOT
prove historical pregame availability and does not clear
``SOURCE_PROVENANCE_NOT_CERTIFIED`` by itself.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import importlib
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from v17.nba_w3std_historical_source_manifest import (
    CANONICAL_MANIFEST_SHA256,
    DATASET,
    EXTRACTOR_CODE_SHA256,
    EXTRACTOR_VERSION,
    MAX_RAW_SOURCE_BYTES,
    PROVIDER,
    SOURCE_URL_TEMPLATE,
    TERMINAL_AUTHORITY,
    NbaHistoricalSourceManifestError,
    canonical_game_id,
    canonical_json,
    canonical_sha256,
    derive_season_games,
    load_manifest,
    row_payload_sha256,
    source_file_name,
    verify_manifest_against_raw,
)

can_execute = False
PROBABILITY_PUBLISHABLE = False

RAW_BUCKET = "wow-nba-raw"
BUCKET_URI = "supabase://wow-nba-raw"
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
TRAINING_FIELDS = (
    "game_id,season,game_date,status,home_team_id,away_team_id,home_score,"
    "away_score,home_win,source_provider,source_endpoint,source_retrieved_at,"
    "source_payload_sha256,settled"
)
RECEIPT_SCHEMA_VERSION = (
    "WOW_NBA_W3STD_HISTORICAL_ARCHIVE_COMPLETENESS_RECEIPT_V1"
)
ARCHIVE_MANIFEST_SCHEMA_VERSION = (
    "WOW_NBA_W3STD_HISTORICAL_ARCHIVE_MANIFEST_V1"
)
PAGE_SIZE = 1000
MAX_TABLE_ROWS = 200000
BINDING_INSERT_BATCH = 250
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")


class NbaHistoricalArchiveError(RuntimeError):
    """Typed, fail-closed archive failure. Never a model-availability verdict."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256.fullmatch(value))


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def canonical_source_url(season: int) -> str:
    if type(season) is not int or season <= 0:
        raise NbaHistoricalArchiveError("NBA_HISTORICAL_ARCHIVE_SEASON_INVALID")
    return SOURCE_URL_TEMPLATE.format(season=season)


def object_key(season: int, source_raw_sha256: str) -> str:
    if type(season) is not int or season <= 0 or not _is_sha256(source_raw_sha256):
        raise NbaHistoricalArchiveError("NBA_HISTORICAL_ARCHIVE_OBJECT_KEY_INVALID")
    return f"nba/sportsdataverse/schedules/{season}/{source_raw_sha256}.csv"


def _is_undefined_relation(exc: BaseException) -> bool:
    text = f"{getattr(exc, 'code', '')} {exc}".lower()
    return (
        "undefined_table" in text
        or "does not exist" in text
        or "42p01" in text
        or "could not find the table" in text
    )


def _is_duplicate_db_error(exc: BaseException) -> bool:
    code = str(getattr(exc, "code", "") or "")
    text = str(exc).lower()
    return code == "23505" or "duplicate key value" in text or "unique constraint" in text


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


def verify_storage_contract() -> dict[str, Any]:
    """Fail closed unless the merged #3200 storage contract matches this backfill.

    The backfill must run only after PR #3200 is integrated and the reviewed
    migrations are owner-approved and applied. Any drift in the frozen
    extractor code hash, table names, bucket or object-key derivation blocks
    every write.
    """
    try:
        extractor = importlib.import_module("v17.nba_raw_source_extractor")
        storage = importlib.import_module("v17.nba_raw_source_storage")
    except Exception as exc:  # noqa: BLE001 - absence is a typed blocker
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_STORAGE_CONTRACT_ABSENT"
        ) from exc
    try:
        sample = {
            "game_id": "1",
            "home_score": "101",
            "away_score": "99",
            "season": "2024",
        }
        checks = (
            getattr(extractor, "EXTRACTOR_VERSION", None) == EXTRACTOR_VERSION,
            getattr(extractor, "PROVIDER", None) == PROVIDER,
            getattr(extractor, "DATASET", None) == DATASET,
            getattr(extractor, "MAX_RAW_SOURCE_BYTES", None) == MAX_RAW_SOURCE_BYTES,
            extractor.extractor_code_sha256() == EXTRACTOR_CODE_SHA256,
            extractor.source_payload_sha256(sample) == row_payload_sha256(sample),
            getattr(storage, "RAW_BUCKET", None) == RAW_BUCKET,
            getattr(storage, "SNAPSHOT_TABLE", None) == SNAPSHOT_TABLE,
            getattr(storage, "BINDING_TABLE", None) == BINDING_TABLE,
            getattr(storage, "EXTRACTOR_CODE_SHA256", None) == EXTRACTOR_CODE_SHA256,
            storage.object_key(2024, "a" * 64) == object_key(2024, "a" * 64),
            storage.canonical_source_url(2024) == canonical_source_url(2024),
        )
    except NbaHistoricalArchiveError:
        raise
    except Exception as exc:  # noqa: BLE001 - drift fails closed
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_STORAGE_CONTRACT_INVALID"
        ) from exc
    if not all(checks):
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_STORAGE_CONTRACT_INVALID"
        )
    return {
        "raw_bucket": RAW_BUCKET,
        "extractor_version": EXTRACTOR_VERSION,
        "extractor_code_sha256": EXTRACTOR_CODE_SHA256,
        "can_execute": False,
    }


def _read_all(
    client: Any,
    table: str,
    fields: str,
    *,
    order_by: str | None = None,
    page_size: int = PAGE_SIZE,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        query = client.table(table).select(fields)
        if order_by:
            query = query.order(order_by)
        query = query.range(offset, offset + page_size - 1)
        result = query.execute()
        data = getattr(result, "data", None)
        if not isinstance(data, list):
            raise NbaHistoricalArchiveError("NBA_HISTORICAL_ARCHIVE_TABLE_READ_INVALID")
        for item in data:
            if not isinstance(item, Mapping):
                raise NbaHistoricalArchiveError(
                    "NBA_HISTORICAL_ARCHIVE_TABLE_READ_INVALID"
                )
            rows.append(dict(item))
        if len(data) < page_size:
            break
        offset += page_size
        if len(rows) > MAX_TABLE_ROWS:
            raise NbaHistoricalArchiveError("NBA_HISTORICAL_ARCHIVE_TABLE_TOO_LARGE")
    return rows


def _select_eq(
    client: Any,
    table: str,
    fields: str,
    filters: Mapping[str, Any],
    *,
    order_by: str | None = None,
) -> list[dict[str, Any]]:
    query = client.table(table).select(fields)
    for key, value in filters.items():
        query = query.eq(key, value)
    if order_by:
        query = query.order(order_by)
    result = query.execute()
    data = getattr(result, "data", None)
    if not isinstance(data, list):
        raise NbaHistoricalArchiveError("NBA_HISTORICAL_ARCHIVE_TABLE_READ_INVALID")
    rows: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, Mapping):
            raise NbaHistoricalArchiveError("NBA_HISTORICAL_ARCHIVE_TABLE_READ_INVALID")
        rows.append(dict(item))
    return rows


def _read_bindings_for_games(
    client: Any, game_ids: Sequence[str]
) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for start in range(0, len(game_ids), 100):
        batch = list(game_ids[start : start + 100])
        if not batch:
            continue
        result = (
            client.table(BINDING_TABLE)
            .select(BINDING_FIELDS)
            .in_("game_id", batch)
            .execute()
        )
        data = getattr(result, "data", None)
        if not isinstance(data, list):
            raise NbaHistoricalArchiveError("NBA_HISTORICAL_ARCHIVE_TABLE_READ_INVALID")
        for item in data:
            if not isinstance(item, Mapping):
                raise NbaHistoricalArchiveError(
                    "NBA_HISTORICAL_ARCHIVE_TABLE_READ_INVALID"
                )
            row = dict(item)
            game_id = row.get("game_id")
            if not isinstance(game_id, str) or not game_id:
                raise NbaHistoricalArchiveError(
                    "NBA_HISTORICAL_ARCHIVE_TABLE_READ_INVALID"
                )
            out.setdefault(game_id, []).append(row)
    return out


def _try_download_object(
    client: Any, key: str
) -> tuple[bytes | None, str | None]:
    try:
        raw = client.storage.from_(RAW_BUCKET).download(key)
    except Exception as exc:  # noqa: BLE001 - classify missing vs read error
        if _is_missing_storage_object(exc):
            return None, "NBA_HISTORICAL_ARCHIVE_OBJECT_MISSING"
        return None, "NBA_HISTORICAL_ARCHIVE_OBJECT_READ_ERROR"
    if raw is None:
        return None, "NBA_HISTORICAL_ARCHIVE_OBJECT_MISSING"
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        return None, "NBA_HISTORICAL_ARCHIVE_OBJECT_READ_ERROR"
    payload = bytes(raw)
    if not payload:
        return payload, "NBA_HISTORICAL_ARCHIVE_OBJECT_EMPTY"
    if len(payload) > MAX_RAW_SOURCE_BYTES:
        return payload, "NBA_HISTORICAL_ARCHIVE_OBJECT_OVERSIZE"
    return payload, None


def _ensure_object(client: Any, season_plan: Mapping[str, Any]) -> bool:
    """Create-only object upload with exact readback; True when uploaded now."""
    key = season_plan["object_key"]
    raw_bytes = season_plan["raw_bytes"]
    raw_sha = season_plan["raw_sha256"]
    byte_count = season_plan["raw_byte_count"]
    existing, blocker = _try_download_object(client, key)
    if blocker is None:
        if (
            len(existing) != byte_count
            or _sha256_bytes(existing) != raw_sha
            or existing != raw_bytes
        ):
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_OBJECT_CONFLICT"
            )
        return False
    if blocker != "NBA_HISTORICAL_ARCHIVE_OBJECT_MISSING":
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_OBJECT_READBACK_FAILED"
        )
    try:
        client.storage.from_(RAW_BUCKET).upload(
            path=key,
            file=raw_bytes,
            file_options={"content-type": "text/csv", "upsert": "false"},
        )
    except Exception as exc:  # noqa: BLE001 - duplicate is allowed only if readback matches
        if not _is_duplicate_storage_error(exc):
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_OBJECT_UPLOAD_FAILED"
            ) from exc
    payload, blocker = _try_download_object(client, key)
    if blocker is not None:
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_OBJECT_READBACK_FAILED"
        )
    if (
        len(payload) != byte_count
        or _sha256_bytes(payload) != raw_sha
        or payload != raw_bytes
    ):
        raise NbaHistoricalArchiveError("NBA_HISTORICAL_ARCHIVE_OBJECT_DIGEST_MISMATCH")
    return True


def _expected_snapshot(season_plan: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "provider": PROVIDER,
        "dataset": DATASET,
        "season": season_plan["season"],
        "source_url": season_plan["source_url"],
        "source_raw_sha256": season_plan["raw_sha256"],
        "raw_byte_count": season_plan["raw_byte_count"],
        "can_execute": False,
    }


def _snapshot_matches(stored: Mapping[str, Any], expected: Mapping[str, Any]) -> bool:
    snapshot_id = stored.get("snapshot_id")
    return bool(
        isinstance(snapshot_id, str)
        and snapshot_id.strip()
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


def _find_snapshot(client: Any, expected: Mapping[str, Any]) -> list[dict[str, Any]]:
    filters = {
        "provider": expected["provider"],
        "dataset": expected["dataset"],
        "season": expected["season"],
        "source_raw_sha256": expected["source_raw_sha256"],
    }
    return _select_eq(
        client, SNAPSHOT_TABLE, SNAPSHOT_FIELDS, filters, order_by="snapshot_id"
    )


def _ensure_snapshot(client: Any, expected: Mapping[str, Any]) -> str:
    try:
        existing = _find_snapshot(client, expected)
    except Exception as exc:  # noqa: BLE001 - classified fail-closed read
        if _is_undefined_relation(exc):
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_SNAPSHOTS_TABLE_UNAVAILABLE"
            ) from exc
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_SNAPSHOTS_READ_FAILED"
        ) from exc
    if existing:
        if len(existing) != 1 or not _snapshot_matches(existing[0], expected):
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_SNAPSHOT_CONFLICT"
            )
        return str(existing[0]["snapshot_id"])
    try:
        client.table(SNAPSHOT_TABLE).insert(dict(expected)).execute()
    except Exception as exc:  # noqa: BLE001 - duplicate must still verify
        if not _is_duplicate_db_error(exc):
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_SNAPSHOT_WRITE_FAILED"
            ) from exc
    try:
        stored = _find_snapshot(client, expected)
    except Exception as exc:  # noqa: BLE001
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_SNAPSHOTS_READ_FAILED"
        ) from exc
    if len(stored) != 1 or not _snapshot_matches(stored[0], expected):
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_SNAPSHOT_READBACK_FAILED"
        )
    return str(stored[0]["snapshot_id"])


def _desired_binding(
    game_id: str,
    source_payload_sha256: str,
    snapshot_id: str | None,
) -> dict[str, Any]:
    return {
        "game_id": game_id,
        "snapshot_id": snapshot_id,
        "source_payload_sha256": source_payload_sha256,
        "extractor_version": EXTRACTOR_VERSION,
        "extractor_code_sha256": EXTRACTOR_CODE_SHA256,
        "can_execute": False,
    }


def _binding_matches(stored: Mapping[str, Any], desired: Mapping[str, Any]) -> bool:
    return bool(
        stored.get("game_id") == desired["game_id"]
        and isinstance(desired.get("snapshot_id"), str)
        and desired.get("snapshot_id")
        and stored.get("snapshot_id") == desired["snapshot_id"]
        and stored.get("source_payload_sha256") == desired["source_payload_sha256"]
        and stored.get("extractor_version") == desired["extractor_version"]
        and stored.get("extractor_code_sha256") == desired["extractor_code_sha256"]
        and stored.get("can_execute") is False
    )


def _prevalidate_archive_state(client: Any, plan: Mapping[str, Any]) -> None:
    """Detect object/snapshot/binding conflicts read-only before any write.

    Races after prevalidation are still caught by the per-season ensure steps,
    which never overwrite, update or delete evidence.
    """
    expected_snapshots: dict[int, str | None] = {}
    for season in sorted(plan["seasons"]):
        season_plan = plan["seasons"][season]
        expected = _expected_snapshot(season_plan)
        try:
            found = _find_snapshot(client, expected)
        except Exception as exc:  # noqa: BLE001
            if _is_undefined_relation(exc):
                raise NbaHistoricalArchiveError(
                    "NBA_HISTORICAL_ARCHIVE_SNAPSHOTS_TABLE_UNAVAILABLE"
                ) from exc
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_SNAPSHOTS_READ_FAILED"
            ) from exc
        if not found:
            expected_snapshots[season] = None
        elif len(found) != 1 or not _snapshot_matches(found[0], expected):
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_SNAPSHOT_CONFLICT", str(season)
            )
        else:
            expected_snapshots[season] = str(found[0]["snapshot_id"])

    for season_plan in plan["seasons"].values():
        existing, blocker = _try_download_object(client, season_plan["object_key"])
        if blocker is None:
            if (
                len(existing) != season_plan["raw_byte_count"]
                or _sha256_bytes(existing) != season_plan["raw_sha256"]
                or existing != season_plan["raw_bytes"]
            ):
                raise NbaHistoricalArchiveError(
                    "NBA_HISTORICAL_ARCHIVE_OBJECT_CONFLICT"
                )
        elif blocker != "NBA_HISTORICAL_ARCHIVE_OBJECT_MISSING":
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_OBJECT_READBACK_FAILED"
            )

    expected_by_game: dict[str, tuple[str, int]] = {}
    for season, season_plan in plan["seasons"].items():
        for game in season_plan["completed_games"]:
            expected_by_game[game["game_id"]] = (
                game["source_payload_sha256"],
                season,
            )
    try:
        existing_bindings = _read_bindings_for_games(client, sorted(expected_by_game))
    except Exception as exc:  # noqa: BLE001
        if _is_undefined_relation(exc):
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_BINDINGS_TABLE_UNAVAILABLE"
            ) from exc
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_BINDINGS_READ_FAILED"
        ) from exc
    for game_id, rows in existing_bindings.items():
        source_payload_sha256, season = expected_by_game[game_id]
        snapshot_id = expected_snapshots.get(season)
        if len(rows) != 1 or snapshot_id is None:
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_BINDING_CONFLICT", game_id
            )
        desired = _desired_binding(game_id, source_payload_sha256, snapshot_id)
        if not _binding_matches(rows[0], desired):
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_BINDING_CONFLICT", game_id
            )


def _ensure_bindings(
    client: Any, season_plan: Mapping[str, Any], snapshot_id: str
) -> dict[str, int]:
    desired = {
        game["game_id"]: _desired_binding(
            game["game_id"], game["source_payload_sha256"], snapshot_id
        )
        for game in season_plan["completed_games"]
    }
    try:
        existing = _read_bindings_for_games(client, sorted(desired))
    except Exception as exc:  # noqa: BLE001
        if _is_undefined_relation(exc):
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_BINDINGS_TABLE_UNAVAILABLE"
            ) from exc
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_BINDINGS_READ_FAILED"
        ) from exc
    missing: list[dict[str, Any]] = []
    for game_id, rows in existing.items():
        if len(rows) != 1 or not _binding_matches(rows[0], desired[game_id]):
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_BINDING_CONFLICT", game_id
            )
    for game_id in sorted(desired):
        if game_id not in existing:
            missing.append(desired[game_id])
    inserted = 0
    for start in range(0, len(missing), BINDING_INSERT_BATCH):
        batch = missing[start : start + BINDING_INSERT_BATCH]
        try:
            client.table(BINDING_TABLE).insert(batch).execute()
            inserted += len(batch)
        except Exception as exc:  # noqa: BLE001 - duplicate must still verify
            if not _is_duplicate_db_error(exc):
                raise NbaHistoricalArchiveError(
                    "NBA_HISTORICAL_ARCHIVE_BINDING_WRITE_FAILED"
                ) from exc
        stored = _read_bindings_for_games(client, [row["game_id"] for row in batch])
        for row in batch:
            rows = stored.get(row["game_id"], [])
            if len(rows) != 1 or not _binding_matches(rows[0], row):
                raise NbaHistoricalArchiveError(
                    "NBA_HISTORICAL_ARCHIVE_BINDING_READBACK_FAILED",
                    row["game_id"],
                )
    return {
        "desired": len(desired),
        "existing": len(existing),
        "inserted": inserted,
    }


def build_plan(
    manifest_path: str | Path,
    source_dir: str | Path,
    *,
    expected_manifest_sha256: str | None = CANONICAL_MANIFEST_SHA256,
) -> dict[str, Any]:
    """Load the pinned canonical manifest and verify local raw bytes against it."""
    manifest, manifest_sha = load_manifest(manifest_path)
    if expected_manifest_sha256 is not None:
        if not _is_sha256(expected_manifest_sha256):
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_SOURCE_MANIFEST_PIN_INVALID"
            )
        if manifest_sha != expected_manifest_sha256:
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_SOURCE_MANIFEST_PIN_MISMATCH",
                manifest_sha,
            )
    season_tokens = manifest.get("seasons")
    if not isinstance(season_tokens, Mapping) or not season_tokens:
        raise NbaHistoricalArchiveError("NBA_HISTORICAL_ARCHIVE_MANIFEST_INVALID")
    seasons = sorted(int(token) for token in season_tokens if str(token).isdigit())
    if len(seasons) != len(season_tokens):
        raise NbaHistoricalArchiveError("NBA_HISTORICAL_ARCHIVE_MANIFEST_INVALID")
    raw_by_season: dict[int, bytes] = {}
    for season in seasons:
        path = Path(source_dir) / source_file_name(season)
        try:
            raw_by_season[season] = path.read_bytes()
        except OSError as exc:
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_SOURCE_FILE_MISSING", path.name
            ) from exc
    try:
        verified = verify_manifest_against_raw(manifest, raw_by_season)
    except NbaHistoricalSourceManifestError as exc:
        raise NbaHistoricalArchiveError(exc.code, exc.detail) from exc
    season_plans: dict[int, dict[str, Any]] = {}
    all_completed: set[str] = set()
    all_standings: set[str] = set()
    for season in seasons:
        games = verified["seasons"][season]
        entry = manifest["seasons"][str(season)]
        completed_games = [
            {
                "game_id": game["game_id"],
                "source_payload_sha256": game["source_payload_sha256"],
                "row": dict(game["row"]),
            }
            for game in games["completed"]
        ]
        standings_games = [
            {
                "game_id": game["game_id"],
                "source_payload_sha256": game["source_payload_sha256"],
                "row": dict(game["row"]),
            }
            for game in games["standings"]
        ]
        season_plans[season] = {
            "season": season,
            "raw_bytes": raw_by_season[season],
            "raw_sha256": games["raw_sha256"],
            "raw_byte_count": games["raw_byte_count"],
            "source_url": canonical_source_url(season),
            "object_key": object_key(season, games["raw_sha256"]),
            "completed_games": completed_games,
            "standings_games": standings_games,
            "completed_game_ids": frozenset(g["game_id"] for g in completed_games),
            "standings_game_ids": frozenset(g["game_id"] for g in standings_games),
            "excluded_event_ids": list(games["excluded_event_ids"]),
            "entry": dict(entry),
        }
        all_completed.update(g["game_id"] for g in completed_games)
        all_standings.update(g["game_id"] for g in standings_games)
    return {
        "manifest": manifest,
        "source_manifest_sha256": manifest_sha,
        "source_manifest_path": str(manifest_path),
        "seasons": season_plans,
        "completed_game_ids": frozenset(all_completed),
        "standings_game_ids": frozenset(all_standings),
        "expected_standings_game_count": int(
            manifest["expected_standings_game_count"]
        ),
        "expected_completed_game_count": int(
            manifest["expected_completed_game_count"]
        ),
        "excluded_nonstandings_count": int(
            manifest["excluded_nonstandings_count"]
        ),
    }


def apply_historical_archive(client: Any, plan: Mapping[str, Any]) -> dict[str, Any]:
    """Idempotently upload objects, insert snapshots, and bind completed games."""
    verify_storage_contract()
    _prevalidate_archive_state(client, plan)
    summary: dict[str, Any] = {
        "applied": True,
        "objects_uploaded": 0,
        "snapshots_ensured": 0,
        "bindings_inserted": 0,
        "seasons": {},
        "can_execute": False,
    }
    for season in sorted(plan["seasons"]):
        season_plan = plan["seasons"][season]
        uploaded = _ensure_object(client, season_plan)
        if uploaded:
            summary["objects_uploaded"] += 1
        snapshot_id = _ensure_snapshot(client, _expected_snapshot(season_plan))
        summary["snapshots_ensured"] += 1
        binding_counts = _ensure_bindings(client, season_plan, snapshot_id)
        summary["bindings_inserted"] += binding_counts["inserted"]
        summary["seasons"][str(season)] = {
            "object_key": season_plan["object_key"],
            "snapshot_id": snapshot_id,
            "object_uploaded": uploaded,
            **binding_counts,
        }
    return summary


def _training_expected(
    raw_row: Mapping[str, Any], season: int, source_url: str
) -> dict[str, Any]:
    try:
        home_score = int(Decimal(str(raw_row.get("home_score")).strip()))
        away_score = int(Decimal(str(raw_row.get("away_score")).strip()))
        if home_score < 0 or away_score < 0:
            raise InvalidOperation
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise NbaHistoricalSourceManifestError(
            "NBA_SOURCE_SCORE_INVALID", source_file_name(season)
        ) from exc
    return {
        "game_id": canonical_game_id(raw_row),
        "season": season,
        "game_date": str(raw_row.get("game_date") or raw_row.get("date") or "")[:10],
        "status": str(
            raw_row.get("status_type_description")
            or raw_row.get("status_type_name")
            or "Final"
        ),
        "home_team_id": f"espn-{str(raw_row.get('home_id') or '').strip()}",
        "away_team_id": f"espn-{str(raw_row.get('away_id') or '').strip()}",
        "home_score": home_score,
        "away_score": away_score,
        "home_win": home_score > away_score,
        "source_provider": PROVIDER,
        "source_endpoint": source_url,
        "source_payload_sha256": row_payload_sha256(raw_row),
        "settled": True,
    }


def _training_source_endpoint(
    stored_endpoint: Any, expected: Mapping[str, Any], season: int
) -> tuple[bool, bool]:
    """Return ``(matches, legacy_calendar_year_used)`` for one stored row.

    The 2026-09-24 ingest labelled October-December games with the calendar
    year instead of the season-end release year and left the stored link
    unchanged (see ``v17/nba_tipoff_backfill.py``). Accept that documented
    legacy label only when the game date is in that prior calendar year and
    the link is the exact prior-year release URL. The row hash and every other
    identity field stay strict.
    """
    if stored_endpoint == expected["source_endpoint"]:
        return True, False
    legacy_year = season - 1
    legacy_url = SOURCE_URL_TEMPLATE.format(season=legacy_year)
    if (
        stored_endpoint == legacy_url
        and str(expected.get("game_date") or "")[:4] == str(legacy_year)
    ):
        return True, True
    return False, False


def _training_row_matches(
    stored: Mapping[str, Any],
    expected: Mapping[str, Any],
    *,
    legacy_endpoint_ok: bool = False,
) -> bool:
    allowed_endpoints = {expected["source_endpoint"]}
    if legacy_endpoint_ok:
        allowed_endpoints.add(
            SOURCE_URL_TEMPLATE.format(season=int(expected["season"]) - 1)
        )
    return bool(
        stored.get("game_id") == expected["game_id"]
        and type(stored.get("season")) is int
        and stored.get("season") == expected["season"]
        and str(stored.get("game_date") or "")[:10] == expected["game_date"]
        and stored.get("status") == expected["status"]
        and stored.get("home_team_id") == expected["home_team_id"]
        and stored.get("away_team_id") == expected["away_team_id"]
        and type(stored.get("home_score")) is int
        and stored.get("home_score") == expected["home_score"]
        and type(stored.get("away_score")) is int
        and stored.get("away_score") == expected["away_score"]
        and type(stored.get("home_win")) is bool
        and stored.get("home_win") == expected["home_win"]
        and stored.get("source_provider") == expected["source_provider"]
        and stored.get("source_endpoint") in allowed_endpoints
        and isinstance(stored.get("source_endpoint"), str)
        and stored.get("source_payload_sha256") == expected["source_payload_sha256"]
        and stored.get("settled") is True
    )


def _build_archive_manifest(
    plan: Mapping[str, Any], snapshot_ids: Mapping[int, str | None]
) -> dict[str, Any]:
    seasons_payload: list[dict[str, Any]] = []
    binding_entries: list[list[str | None]] = []
    for season in sorted(plan["seasons"]):
        season_plan = plan["seasons"][season]
        entry = season_plan["entry"]
        snapshot_id = snapshot_ids.get(season)
        seasons_payload.append(
            {
                "season": season,
                "bucket": RAW_BUCKET,
                "object_key": season_plan["object_key"],
                "source_raw_sha256": season_plan["raw_sha256"],
                "raw_byte_count": season_plan["raw_byte_count"],
                "snapshot_id": snapshot_id,
                "completed_game_count": entry["completed_game_count"],
                "standings_game_count": entry["standings_game_count"],
                "completed_games_sha256": entry["completed_games_sha256"],
                "standings_games_sha256": entry["standings_games_sha256"],
            }
        )
        for game in season_plan["completed_games"]:
            binding_entries.append(
                [game["game_id"], game["source_payload_sha256"], snapshot_id]
            )
    binding_entries.sort()
    return {
        "schema_version": ARCHIVE_MANIFEST_SCHEMA_VERSION,
        "kind": "NBA_W3STD_HISTORICAL_ARCHIVE_MANIFEST",
        "sport": "NBA",
        "regime": plan["manifest"]["regime"],
        "bucket_uri": BUCKET_URI,
        "source_manifest_sha256": plan["source_manifest_sha256"],
        "seasons": seasons_payload,
        "bindings_sha256": canonical_sha256(binding_entries),
        "binding_count": len(binding_entries),
        "standings_game_count": plan["expected_standings_game_count"],
        "completed_game_count": plan["expected_completed_game_count"],
        "can_execute": False,
        "probability_publishable": False,
        "terminal_authority": TERMINAL_AUTHORITY,
    }


def _verify_and_build(
    client: Any,
    plan: Mapping[str, Any],
    *,
    git_commit_sha: str,
    verified_at: str,
) -> dict[str, Any]:
    blockers: Counter[str] = Counter()

    def add(code: str, count: int = 1) -> None:
        blockers[code] += count

    missing_objects = 0
    sha_mismatches = 0
    duplicate_or_unaccounted = 0
    missing_bindings = 0
    binding_mismatches = 0
    missing_training = 0
    training_row_mismatches = 0

    snapshot_rows: list[dict[str, Any]] = []
    try:
        snapshot_rows = _read_all(
            client, SNAPSHOT_TABLE, SNAPSHOT_FIELDS, order_by="snapshot_id"
        )
    except Exception as exc:  # noqa: BLE001 - inventory absence is typed
        if _is_undefined_relation(exc):
            add("NBA_HISTORICAL_ARCHIVE_SNAPSHOTS_TABLE_ABSENT")
        else:
            add("NBA_HISTORICAL_ARCHIVE_SNAPSHOTS_READ_ERROR")
    binding_rows: list[dict[str, Any]] = []
    try:
        binding_rows = _read_all(
            client, BINDING_TABLE, BINDING_FIELDS, order_by="game_id"
        )
    except Exception as exc:  # noqa: BLE001
        if _is_undefined_relation(exc):
            add("NBA_HISTORICAL_ARCHIVE_BINDINGS_TABLE_ABSENT")
        else:
            add("NBA_HISTORICAL_ARCHIVE_BINDINGS_READ_ERROR")
    training_rows: list[dict[str, Any]] = []
    try:
        training_rows = _read_all(
            client, TRAINING_TABLE, TRAINING_FIELDS, order_by="game_id"
        )
    except Exception as exc:  # noqa: BLE001
        if _is_undefined_relation(exc):
            add("NBA_HISTORICAL_ARCHIVE_TRAINING_TABLE_ABSENT")
        else:
            add("NBA_HISTORICAL_ARCHIVE_TRAINING_READ_ERROR")

    # --- Snapshots ---------------------------------------------------------
    snapshots_by_id: dict[str, list[dict[str, Any]]] = {}
    malformed_snapshots = 0
    for row in snapshot_rows:
        snapshot_id = row.get("snapshot_id")
        if not isinstance(snapshot_id, str) or not snapshot_id.strip():
            malformed_snapshots += 1
            continue
        snapshots_by_id.setdefault(snapshot_id, []).append(row)
    if malformed_snapshots:
        duplicate_or_unaccounted += malformed_snapshots
        add("NBA_HISTORICAL_ARCHIVE_SNAPSHOT_MALFORMED", malformed_snapshots)

    unique_snapshots: list[dict[str, Any]] = []
    for rows in snapshots_by_id.values():
        if len(rows) != 1:
            duplicate_or_unaccounted += len(rows) - 1
            add("NBA_HISTORICAL_ARCHIVE_SNAPSHOT_DUPLICATE", len(rows) - 1)
            continue
        unique_snapshots.append(rows[0])
    snapshot_season_by_id: dict[str, Any] = {
        row["snapshot_id"]: row.get("season")
        for row in unique_snapshots
        if isinstance(row.get("snapshot_id"), str)
    }

    expected_natural: dict[tuple[Any, ...], dict[str, Any]] = {}
    for season, season_plan in plan["seasons"].items():
        expected = _expected_snapshot(season_plan)
        expected_natural[
            (PROVIDER, DATASET, season, season_plan["raw_sha256"])
        ] = expected
    natural_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for row in unique_snapshots:
        season = row.get("season")
        season_token: Any = season if type(season) is int else ("INVALID", str(season))
        key = (
            row.get("provider"),
            row.get("dataset"),
            season_token,
            row.get("source_raw_sha256"),
        )
        natural_groups.setdefault(key, []).append(row)

    snapshot_for_season: dict[int, dict[str, Any] | None] = {
        season: None for season in plan["seasons"]
    }
    for key, rows in natural_groups.items():
        season_token = key[2]
        if key in expected_natural:
            season = expected_natural[key]["season"]
            if len(rows) != 1:
                duplicate_or_unaccounted += len(rows) - 1
                add("NBA_HISTORICAL_ARCHIVE_SNAPSHOT_DUPLICATE", len(rows) - 1)
                continue
            if _snapshot_matches(rows[0], expected_natural[key]):
                snapshot_for_season[season] = rows[0]
            else:
                add("NBA_HISTORICAL_ARCHIVE_SNAPSHOT_MISMATCH")
            continue
        if type(season_token) is int and season_token in plan["seasons"]:
            duplicate_or_unaccounted += len(rows)
            add("NBA_HISTORICAL_ARCHIVE_SNAPSHOT_UNACCOUNTED", len(rows))
    for season, season_plan in plan["seasons"].items():
        key = (PROVIDER, DATASET, season, season_plan["raw_sha256"])
        if key not in natural_groups and snapshot_for_season[season] is None:
            add("NBA_HISTORICAL_ARCHIVE_SNAPSHOT_MISSING")
    snapshot_ids: dict[int, str | None] = {
        season: (row["snapshot_id"] if row else None)
        for season, row in snapshot_for_season.items()
    }

    # --- Bindings ----------------------------------------------------------
    expected_completed_ids = plan["completed_game_ids"]
    binding_groups: dict[str, list[dict[str, Any]]] = {}
    malformed_bindings = 0
    for row in binding_rows:
        game_id = row.get("game_id")
        if not isinstance(game_id, str) or not game_id.strip() or len(game_id) > 128:
            malformed_bindings += 1
            continue
        if game_id not in expected_completed_ids:
            snapshot_id = row.get("snapshot_id")
            season_token = (
                snapshot_season_by_id.get(snapshot_id)
                if isinstance(snapshot_id, str)
                else None
            )
            # Bindings attributed by snapshot season to a different season
            # (for example prospective 2027 forward capture) are outside this
            # historical archive window and are not counted as unaccounted.
            if type(season_token) is int and season_token not in plan["seasons"]:
                continue
        binding_groups.setdefault(game_id, []).append(row)
    if malformed_bindings:
        duplicate_or_unaccounted += malformed_bindings
        add("NBA_HISTORICAL_ARCHIVE_BINDING_MALFORMED", malformed_bindings)
    binding_for_game: dict[str, dict[str, Any]] = {}
    for game_id, rows in binding_groups.items():
        if game_id not in expected_completed_ids:
            duplicate_or_unaccounted += len(rows)
            add("NBA_HISTORICAL_ARCHIVE_BINDING_UNACCOUNTED", len(rows))
            continue
        if len(rows) != 1:
            duplicate_or_unaccounted += len(rows) - 1
            add("NBA_HISTORICAL_ARCHIVE_BINDING_DUPLICATE", len(rows) - 1)
            continue
        binding_for_game[game_id] = rows[0]

    binding_ok: dict[str, bool] = {}
    for season in sorted(plan["seasons"]):
        season_plan = plan["seasons"][season]
        snapshot_id = snapshot_ids.get(season)
        for game in season_plan["completed_games"]:
            game_id = game["game_id"]
            row = binding_for_game.get(game_id)
            if row is None:
                missing_bindings += 1
                add("NBA_HISTORICAL_ARCHIVE_BINDING_MISSING")
                binding_ok[game_id] = False
                continue
            desired = _desired_binding(
                game_id, game["source_payload_sha256"], snapshot_id
            )
            if snapshot_id is None or not _binding_matches(row, desired):
                if row.get("source_payload_sha256") != game["source_payload_sha256"]:
                    sha_mismatches += 1
                binding_mismatches += 1
                add("NBA_HISTORICAL_ARCHIVE_BINDING_MISMATCH")
                binding_ok[game_id] = False
            else:
                binding_ok[game_id] = True

    # --- Training rows -----------------------------------------------------
    training_groups: dict[str, list[dict[str, Any]]] = {}
    malformed_training = 0
    for row in training_rows:
        season = row.get("season")
        if type(season) is not int or season not in plan["seasons"]:
            continue
        game_id = row.get("game_id")
        if not isinstance(game_id, str) or not game_id.strip():
            malformed_training += 1
            continue
        training_groups.setdefault(game_id, []).append(row)
    if malformed_training:
        duplicate_or_unaccounted += malformed_training
        add("NBA_HISTORICAL_ARCHIVE_TRAINING_MALFORMED", malformed_training)

    training_for_game: dict[str, dict[str, Any]] = {}
    for game_id, rows in training_groups.items():
        if game_id not in expected_completed_ids:
            duplicate_or_unaccounted += len(rows)
            add("NBA_HISTORICAL_ARCHIVE_TRAINING_UNACCOUNTED", len(rows))
            continue
        if len(rows) != 1:
            duplicate_or_unaccounted += len(rows) - 1
            add("NBA_HISTORICAL_ARCHIVE_TRAINING_DUPLICATE", len(rows) - 1)
            continue
        training_for_game[game_id] = rows[0]

    training_ok: dict[str, bool] = {}
    legacy_endpoint_rows = 0
    legacy_by_season: Counter[int] = Counter()
    for season in sorted(plan["seasons"]):
        season_plan = plan["seasons"][season]
        for game in season_plan["completed_games"]:
            game_id = game["game_id"]
            expected = _training_expected(
                game["row"], season, season_plan["source_url"]
            )
            expected["source_payload_sha256"] = game["source_payload_sha256"]
            row = training_for_game.get(game_id)
            if row is None:
                missing_training += 1
                add("NBA_HISTORICAL_ARCHIVE_TRAINING_ROW_MISSING")
                training_ok[game_id] = False
                continue
            hash_ok = row.get("source_payload_sha256") == expected["source_payload_sha256"]
            if not hash_ok:
                sha_mismatches += 1
                add("NBA_HISTORICAL_ARCHIVE_TRAINING_HASH_MISMATCH")
            _, legacy_used = _training_source_endpoint(
                row.get("source_endpoint"), expected, season
            )
            row_ok = _training_row_matches(
                row, expected, legacy_endpoint_ok=legacy_used
            )
            if row_ok and legacy_used:
                legacy_endpoint_rows += 1
                legacy_by_season[season] += 1
            if not row_ok:
                training_row_mismatches += 1
                add("NBA_HISTORICAL_ARCHIVE_TRAINING_ROW_MISMATCH")
            training_ok[game_id] = hash_ok and row_ok

    # --- Objects and archived game count -----------------------------------
    season_results: list[dict[str, Any]] = []
    archived_standings = 0
    archived_completed = 0
    for season in sorted(plan["seasons"]):
        season_plan = plan["seasons"][season]
        entry = season_plan["entry"]
        result: dict[str, Any] = {
            "season": season,
            "object_key": season_plan["object_key"],
            "source_raw_sha256": season_plan["raw_sha256"],
            "raw_byte_count": season_plan["raw_byte_count"],
            "snapshot_id": snapshot_ids.get(season),
            "object_verified": False,
            "legacy_calendar_year_endpoint_rows": legacy_by_season.get(season, 0),
            "expected_standings_game_count": entry["standings_game_count"],
            "expected_completed_game_count": entry["completed_game_count"],
            "archived_standings_game_count": 0,
            "archived_completed_game_count": 0,
        }
        payload, blocker = _try_download_object(client, season_plan["object_key"])
        object_ok = False
        derived_games: dict[str, Any] | None = None
        if blocker is not None:
            if blocker in {
                "NBA_HISTORICAL_ARCHIVE_OBJECT_EMPTY",
                "NBA_HISTORICAL_ARCHIVE_OBJECT_OVERSIZE",
            }:
                sha_mismatches += 1
            else:
                missing_objects += 1
            add(blocker)
        else:
            if _sha256_bytes(payload) != season_plan["raw_sha256"]:
                sha_mismatches += 1
                add("NBA_HISTORICAL_ARCHIVE_OBJECT_DIGEST_MISMATCH")
            elif len(payload) != season_plan["raw_byte_count"]:
                sha_mismatches += 1
                add("NBA_HISTORICAL_ARCHIVE_OBJECT_LENGTH_MISMATCH")
            else:
                try:
                    derived_games = derive_season_games(payload, season)
                except NbaHistoricalSourceManifestError:
                    sha_mismatches += 1
                    add("NBA_HISTORICAL_ARCHIVE_OBJECT_PARSE_FAILED")
                else:
                    summary_ok = (
                        len(derived_games["completed"])
                        == entry["completed_game_count"]
                        and len(derived_games["standings"])
                        == entry["standings_game_count"]
                        and derived_games["completed_games_sha256"]
                        == entry["completed_games_sha256"]
                        and derived_games["standings_games_sha256"]
                        == entry["standings_games_sha256"]
                        and derived_games["raw_sha256"] == entry["source_raw_sha256"]
                        and derived_games["standings_event_ids_sha256"]
                        == entry["standings_event_ids_sha256"]
                        and derived_games["excluded_event_ids_sha256"]
                        == entry["excluded_event_ids_sha256"]
                    )
                    if summary_ok:
                        object_ok = True
                    else:
                        sha_mismatches += 1
                        add("NBA_HISTORICAL_ARCHIVE_SEASON_SUMMARY_MISMATCH")
        result["object_verified"] = object_ok

        derived_by_id: dict[str, dict[str, Any]] = {}
        if object_ok and derived_games is not None:
            derived_by_id = {
                game["game_id"]: game for game in derived_games["completed"]
            }
        standings_ids = season_plan["standings_game_ids"]
        for game in season_plan["completed_games"]:
            game_id = game["game_id"]
            expected = _training_expected(
                game["row"], season, season_plan["source_url"]
            )
            expected["source_payload_sha256"] = game["source_payload_sha256"]
            object_row_ok = False
            if object_ok:
                derived = derived_by_id.get(game_id)
                if (
                    derived is None
                    or derived["source_payload_sha256"]
                    != game["source_payload_sha256"]
                ):
                    sha_mismatches += 1
                    add("NBA_HISTORICAL_ARCHIVE_OBJECT_ROW_MISMATCH")
                else:
                    derived_expected = _training_expected(
                        derived["row"], season, season_plan["source_url"]
                    )
                    if derived_expected == expected:
                        object_row_ok = True
                    else:
                        sha_mismatches += 1
                        add("NBA_HISTORICAL_ARCHIVE_OBJECT_ROW_MISMATCH")
            archived = bool(
                object_row_ok
                and snapshot_for_season.get(season) is not None
                and binding_ok.get(game_id, False)
                and training_ok.get(game_id, False)
            )
            if archived:
                result["archived_completed_game_count"] += 1
                archived_completed += 1
                if game_id in standings_ids:
                    result["archived_standings_game_count"] += 1
                    archived_standings += 1
        season_results.append(result)

    archive_manifest = _build_archive_manifest(plan, snapshot_ids)
    archive_manifest_sha = canonical_sha256(archive_manifest)
    expected_standings = plan["expected_standings_game_count"]
    expected_completed = plan["expected_completed_game_count"]
    excluded_nonstandings = plan["excluded_nonstandings_count"]
    blocker_list = sorted(blockers)
    complete = bool(
        not blocker_list
        and expected_standings > 0
        and expected_completed == expected_standings + excluded_nonstandings
        and missing_objects == 0
        and sha_mismatches == 0
        and duplicate_or_unaccounted == 0
        and missing_bindings == 0
        and binding_mismatches == 0
        and missing_training == 0
        and training_row_mismatches == 0
        and archived_standings == expected_standings
        and archived_completed == expected_completed
    )
    receipt: dict[str, Any] = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "kind": "NBA_W3STD_HISTORICAL_ARCHIVE_COMPLETENESS_RECEIPT",
        "status": "COMPLETE" if complete else "INCOMPLETE",
        "can_execute": False,
        "probability_publishable": False,
        "terminal_authority": TERMINAL_AUTHORITY,
        "certification_effect": "EVIDENCE_ONLY_NEVER_CERTIFIES",
        "verified_at": verified_at,
        "git_commit_sha": git_commit_sha,
        "expected_game_count": expected_standings,
        "archived_game_count": archived_standings,
        "missing_objects": missing_objects,
        "sha256_mismatches": sha_mismatches,
        "duplicate_or_unaccounted_records": duplicate_or_unaccounted,
        "bucket_uri": BUCKET_URI,
        "source_manifest_sha256": plan["source_manifest_sha256"],
        "historical_archive_manifest_sha256": archive_manifest_sha,
        "expected_completed_game_count": expected_completed,
        "archived_completed_game_count": archived_completed,
        "excluded_nonstandings_game_count": excluded_nonstandings,
        "legacy_calendar_year_endpoint_rows": legacy_endpoint_rows,
        "missing_game_bindings": missing_bindings,
        "binding_mismatches": binding_mismatches,
        "missing_training_rows": missing_training,
        "training_row_mismatches": training_row_mismatches,
        "season_results": season_results,
        "archive_manifest": archive_manifest,
        "blockers": blocker_list,
        "blocker_counts": {code: blockers[code] for code in blocker_list},
    }
    receipt["receipt_sha256"] = canonical_sha256(receipt)
    return receipt


def verify_archive_completeness(
    client: Any,
    plan: Mapping[str, Any],
    *,
    git_commit_sha: str,
    verified_at: str | None = None,
) -> dict[str, Any]:
    """Verify uploaded bytes, snapshots, bindings and training rows read-only."""
    if not isinstance(git_commit_sha, str) or not _COMMIT_SHA.fullmatch(
        git_commit_sha.strip()
    ):
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_GIT_COMMIT_SHA_INVALID"
        )
    if verified_at is None:
        verified_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    if not isinstance(verified_at, str) or not verified_at.strip():
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_VERIFIED_AT_INVALID"
        )
    try:
        return _verify_and_build(
            client,
            plan,
            git_commit_sha=git_commit_sha.strip(),
            verified_at=verified_at.strip(),
        )
    except NbaHistoricalArchiveError:
        raise
    except NbaHistoricalSourceManifestError as exc:
        raise NbaHistoricalArchiveError(exc.code, exc.detail) from exc


def compute_receipt_sha256(receipt: Mapping[str, Any]) -> str:
    body = {key: value for key, value in receipt.items() if key != "receipt_sha256"}
    return canonical_sha256(body)


def write_immutable_receipt(path: str | Path, receipt: Mapping[str, Any]) -> Path:
    """Write a receipt once; identical re-write is a no-op, drift is rejected."""
    if receipt.get("receipt_sha256") != compute_receipt_sha256(receipt):
        raise NbaHistoricalArchiveError(
            "NBA_HISTORICAL_ARCHIVE_RECEIPT_DIGEST_MISMATCH"
        )
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = (canonical_json(receipt) + "\n").encode("utf-8")
    if target.exists():
        if target.read_bytes() == payload:
            return target
        raise NbaHistoricalArchiveError("NBA_HISTORICAL_ARCHIVE_RECEIPT_CONFLICT")
    try:
        with target.open("xb") as handle:
            handle.write(payload)
    except FileExistsError:
        if target.read_bytes() != payload:
            raise NbaHistoricalArchiveError(
                "NBA_HISTORICAL_ARCHIVE_RECEIPT_CONFLICT"
            )
    return target


def run_historical_archive_backfill(
    client: Any,
    *,
    manifest_path: str | Path,
    source_dir: str | Path,
    git_commit_sha: str,
    apply: bool = False,
    verified_at: str | None = None,
    expected_manifest_sha256: str | None = CANONICAL_MANIFEST_SHA256,
) -> dict[str, Any]:
    """Optionally apply the idempotent backfill, then always verify and report."""
    plan = build_plan(
        manifest_path,
        source_dir,
        expected_manifest_sha256=expected_manifest_sha256,
    )
    applied: dict[str, Any] | None = None
    if apply:
        applied = apply_historical_archive(client, plan)
    receipt = verify_archive_completeness(
        client, plan, git_commit_sha=git_commit_sha, verified_at=verified_at
    )
    return {"applied": applied, "receipt": receipt}


__all__ = [
    "ARCHIVE_MANIFEST_SCHEMA_VERSION",
    "BINDING_FIELDS",
    "BINDING_TABLE",
    "BUCKET_URI",
    "NbaHistoricalArchiveError",
    "PROBABILITY_PUBLISHABLE",
    "RAW_BUCKET",
    "RECEIPT_SCHEMA_VERSION",
    "SNAPSHOT_FIELDS",
    "SNAPSHOT_TABLE",
    "TRAINING_FIELDS",
    "TRAINING_TABLE",
    "apply_historical_archive",
    "build_plan",
    "can_execute",
    "canonical_source_url",
    "compute_receipt_sha256",
    "object_key",
    "run_historical_archive_backfill",
    "verify_archive_completeness",
    "verify_storage_contract",
    "write_immutable_receipt",
]
