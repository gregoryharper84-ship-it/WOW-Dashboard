"""Canonical historical W3STD NBA source manifest (#1950).

Pins the exact raw SportsDataverse schedule objects for the approved
``W3STD_2024_2026`` fit window (seasons 2024, 2025, 2026 = ending year) and
the expected standings-game count and row-hash digests derived from those
bytes.

The manifest is a pure source/evidence artifact. It never certifies, promotes,
publishes, ranks or executes anything, and it never writes to a database or a
storage bucket. ``can_execute=False``.

The season/event membership rule is the existing hash-pinned
``data/nba_nonstandings_event_ids_2024_2026.json`` manifest: a completed game
is a W3STD standings game when ``season_type`` is 2 and ``type_abbreviation``
is ``STD``. The expected game count is always recomputed from the raw source
bytes; 3,690 is never assumed.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

can_execute = False

SCHEMA_VERSION = "WOW_NBA_W3STD_HISTORICAL_SOURCE_MANIFEST_V1"
KIND = "NBA_W3STD_HISTORICAL_SOURCE_MANIFEST"
SPORT = "NBA"
REGIME = "W3STD_2024_2026"
SEASONS: tuple[int, ...] = (2024, 2025, 2026)
PROVIDER = "SPORTSDATAVERSE_ESPN"
DATASET = "SCHEDULES"
EXTRACTOR_VERSION = "SPORTSDATAVERSE_CSV_V1"
# SHA-256 of v17/nba_raw_source_extractor.py from PR #3200 head
# (ede83c26c9bfe3782c0d2e4d4cce8cf38d726dab). The backfill binds this exact
# extractor version and code digest; a changed extractor needs a new version.
EXTRACTOR_CODE_SHA256 = "be2e1d2f27e0733ff605af0a6027e2fc8a88d144d4ff5e7b982d44fbf9452e73"
HASH_SCOPE = "SPORTSDATAVERSE_CSV_ROW_CANONICAL_JSON_V1"
SOURCE_URL_TEMPLATE = (
    "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/"
    "espn_nba_schedules/nba_schedule_{season}.csv"
)
MAX_RAW_SOURCE_BYTES = 32 * 1024 * 1024
TERMINAL_AUTHORITY = "V17_TERMINAL_REDUCER"

EVENT_MANIFEST_RELATIVE_PATH = "data/nba_nonstandings_event_ids_2024_2026.json"
EVENT_MANIFEST_SHA256 = "fea72c8bc149d4703a1cdf760dbb39d7e13b190fa80bb746120e314c43a31127"
CORPUS_MANIFEST_RELATIVE_PATH = (
    "v17/datasets/nba_team_event_fixed_window_2024_2026_MANIFEST.json"
)
CORPUS_MANIFEST_SHA256 = (
    "f4be186836bddd37705090ee03dae602a3a5add4e11b4cecef1516a6b1c2b44d"
)
CORPUS_DATASET_SHA256 = (
    "b4b104bf50fd65c11055bcd50be7066df2389f829e68b03247caa2c17f71899e"
)
# Committed canonical manifest for the three-season W3STD window. The backfill
# pins this exact file digest at runtime unless a test passes an explicit pin.
CANONICAL_MANIFEST_RELATIVE_PATH = (
    "v17/datasets/nba_w3std_historical_source_manifest_2024_2026.json"
)
CANONICAL_MANIFEST_SHA256 = (
    "44c9b4b62445ca9eb5241b44fef3aa59991808319e67fa89a0f9e1b3485e48fc"
)

REQUIRED_CSV_COLUMNS = frozenset(
    {
        "game_id",
        "game_date",
        "game_date_time",
        "home_id",
        "away_id",
        "home_score",
        "away_score",
        "status_type_completed",
    }
)
W3STD_SEASON_TYPES = frozenset({"2", "2.0"})
W3STD_TYPE_ABBREVIATION = "STD"


class NbaHistoricalSourceManifestError(RuntimeError):
    """Typed, fail-closed manifest failure. Never a model-availability verdict."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def canonical_json(payload: Any) -> str:
    """Deterministic JSON used for every manifest digest."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def canonical_sha256(payload: Any) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def canonical_source_url(season: int) -> str:
    if type(season) is not int or season <= 0:
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_SEASON_INVALID")
    return SOURCE_URL_TEMPLATE.format(season=season)


def source_file_name(season: int) -> str:
    if type(season) is not int or season <= 0:
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_SEASON_INVALID")
    return f"nba_schedule_{season}.csv"


def parse_schedule_csv_bytes(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Decode exact source bytes as UTF-8 and parse the CSV rows."""
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_BYTES_INVALID")
    payload = bytes(raw_bytes)
    if not payload:
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_BYTES_EMPTY")
    if len(payload) > MAX_RAW_SOURCE_BYTES:
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_BYTES_TOO_LARGE")
    try:
        text = payload.decode("utf-8").lstrip("\ufeff")
    except UnicodeDecodeError as exc:
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_DECODE_FAILED") from exc
    try:
        reader = csv.DictReader(io.StringIO(text))
        headers = {str(value or "").strip() for value in (reader.fieldnames or [])}
        rows = [dict(row) for row in reader]
    except csv.Error as exc:
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_PARSE_FAILED") from exc
    missing = sorted(REQUIRED_CSV_COLUMNS - headers)
    if missing:
        raise NbaHistoricalSourceManifestError(
            "NBA_SOURCE_CSV_COLUMNS_MISSING", ",".join(missing)
        )
    if any(None in row for row in rows):
        raise NbaHistoricalSourceManifestError(
            "NBA_SOURCE_CSV_COLUMNS_EXTRA", "extra_columns"
        )
    return rows


def is_completed_row(row: Mapping[str, Any]) -> bool:
    return str(row.get("status_type_completed") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def bare_event_id(row: Mapping[str, Any]) -> str:
    event_id = str(row.get("game_id") or row.get("id") or "").strip()
    event_id = event_id.removeprefix("espn-")
    if not event_id.isdigit():
        raise NbaHistoricalSourceManifestError(
            "NBA_SOURCE_EVENT_ID_INVALID", repr(event_id)
        )
    return event_id


def canonical_game_id(row: Mapping[str, Any]) -> str:
    return f"espn-{bare_event_id(row)}"


def row_payload_sha256(raw_row: Mapping[str, Any]) -> str:
    """Digest one CSV row exactly as the production training writer defines it."""
    preimage = canonical_json(
        {key: value for key, value in raw_row.items() if key != "_wow_source_observed_at"}
    )
    return hashlib.sha256(preimage.encode("utf-8")).hexdigest()


def is_w3std_standings_row(row: Mapping[str, Any]) -> bool:
    if not is_completed_row(row):
        return False
    season_type = str(row.get("season_type") or "").strip()
    abbreviation = str(row.get("type_abbreviation") or "").strip().upper()
    return (
        season_type in W3STD_SEASON_TYPES
        and abbreviation == W3STD_TYPE_ABBREVIATION
    )


def _pairs_sha256(games: Sequence[Mapping[str, Any]]) -> str:
    pairs = sorted(
        ([str(game["game_id"]), str(game["source_payload_sha256"])] for game in games),
        key=lambda item: item[0],
    )
    return canonical_sha256(pairs)


def derive_season_games(raw_bytes: bytes, season: int) -> dict[str, Any]:
    """Parse exact bytes and derive the completed/standings game sets."""
    if type(season) is not int or season <= 0:
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_SEASON_INVALID")
    rows = parse_schedule_csv_bytes(raw_bytes)
    completed: list[dict[str, Any]] = []
    standings: list[dict[str, Any]] = []
    nonstandings: list[dict[str, Any]] = []
    excluded_ids: list[str] = []
    seen_completed: set[str] = set()
    for row in rows:
        if str(row.get("season") or "").strip() != str(season):
            raise NbaHistoricalSourceManifestError(
                "NBA_SOURCE_SEASON_MISMATCH", source_file_name(season)
            )
        if not is_completed_row(row):
            continue
        event_id = bare_event_id(row)
        if event_id in seen_completed:
            raise NbaHistoricalSourceManifestError(
                "NBA_SOURCE_DUPLICATE_EVENT", event_id
            )
        seen_completed.add(event_id)
        record = {
            "game_id": canonical_game_id(row),
            "bare_event_id": event_id,
            "source_payload_sha256": row_payload_sha256(row),
            "row": dict(row),
        }
        completed.append(record)
        if is_w3std_standings_row(row):
            standings.append(record)
        else:
            nonstandings.append(record)
            excluded_ids.append(event_id)
    completed.sort(key=lambda item: item["game_id"])
    standings.sort(key=lambda item: item["game_id"])
    nonstandings.sort(key=lambda item: item["game_id"])
    excluded_sorted = sorted(set(excluded_ids), key=int)
    if len(excluded_sorted) != len(excluded_ids):
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_DUPLICATE_EVENT")
    payload = bytes(raw_bytes)
    return {
        "season": season,
        "raw_sha256": hashlib.sha256(payload).hexdigest(),
        "raw_byte_count": len(payload),
        "completed": completed,
        "standings": standings,
        "nonstandings": nonstandings,
        "excluded_event_ids": excluded_sorted,
        "completed_games_sha256": _pairs_sha256(completed),
        "standings_games_sha256": _pairs_sha256(standings),
        "standings_event_ids_sha256": canonical_sha256(
            sorted(item["bare_event_id"] for item in standings)
        ),
        "excluded_event_ids_sha256": canonical_sha256(excluded_sorted),
    }


def _season_entry(games: Mapping[str, Any], season: int) -> dict[str, Any]:
    return {
        "completed_game_count": len(games["completed"]),
        "completed_games_sha256": games["completed_games_sha256"],
        "excluded_event_ids_sha256": games["excluded_event_ids_sha256"],
        "nonstandings_count": len(games["excluded_event_ids"]),
        "raw_byte_count": games["raw_byte_count"],
        "source_file": source_file_name(season),
        "source_raw_sha256": games["raw_sha256"],
        "source_url": canonical_source_url(season),
        "standings_event_ids_sha256": games["standings_event_ids_sha256"],
        "standings_game_count": len(games["standings"]),
        "standings_games_sha256": games["standings_games_sha256"],
    }


def _validate_event_entry(
    entry: Mapping[str, Any], games: Mapping[str, Any], season: int
) -> None:
    checks = (
        ("source_sha256", games["raw_sha256"], "NBA_SOURCE_MANIFEST_HASH_MISMATCH"),
        (
            "completed_games",
            len(games["completed"]),
            "NBA_SOURCE_MANIFEST_COMPLETED_COUNT_MISMATCH",
        ),
        (
            "standings_games",
            len(games["standings"]),
            "NBA_SOURCE_MANIFEST_STANDINGS_COUNT_MISMATCH",
        ),
        (
            "excluded_count",
            len(games["excluded_event_ids"]),
            "NBA_SOURCE_MANIFEST_EXCLUDED_COUNT_MISMATCH",
        ),
    )
    for key, expected, code in checks:
        if entry.get(key) != expected:
            raise NbaHistoricalSourceManifestError(code, f"season={season} key={key}")
    if list(entry.get("excluded_event_ids") or []) != list(
        games["excluded_event_ids"]
    ):
        raise NbaHistoricalSourceManifestError(
            "NBA_SOURCE_MANIFEST_EXCLUDED_IDS_MISMATCH", f"season={season}"
        )
    manifest_url = str(entry.get("source_url") or "")
    if manifest_url and manifest_url != canonical_source_url(season):
        raise NbaHistoricalSourceManifestError(
            "NBA_SOURCE_MANIFEST_URL_MISMATCH", f"season={season}"
        )


def build_manifest(
    raw_bytes_by_season: Mapping[int, bytes],
    event_manifest_bytes: bytes,
    *,
    seasons: Sequence[int] = SEASONS,
    corpus_manifest_bytes: bytes | None = None,
    expected_event_manifest_sha256: str | None = EVENT_MANIFEST_SHA256,
    expected_corpus_manifest_sha256: str | None = CORPUS_MANIFEST_SHA256,
    expected_corpus_dataset_sha256: str | None = CORPUS_DATASET_SHA256,
    event_manifest_path: str = EVENT_MANIFEST_RELATIVE_PATH,
    corpus_manifest_path: str = CORPUS_MANIFEST_RELATIVE_PATH,
) -> dict[str, Any]:
    """Build a deterministic historical source manifest from exact bytes."""
    season_list = [int(season) for season in seasons]
    if not season_list or len(set(season_list)) != len(season_list):
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_SEASONS_INVALID")
    event_bytes = bytes(event_manifest_bytes)
    event_sha = hashlib.sha256(event_bytes).hexdigest()
    if (
        expected_event_manifest_sha256 is not None
        and event_sha != expected_event_manifest_sha256
    ):
        raise NbaHistoricalSourceManifestError(
            "NBA_EVENT_MANIFEST_HASH_MISMATCH", event_sha
        )
    try:
        event_manifest = json.loads(event_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise NbaHistoricalSourceManifestError("NBA_EVENT_MANIFEST_INVALID") from exc
    if not isinstance(event_manifest, Mapping):
        raise NbaHistoricalSourceManifestError("NBA_EVENT_MANIFEST_INVALID")
    if str(event_manifest.get("sport") or "").strip().upper() != SPORT:
        raise NbaHistoricalSourceManifestError("NBA_EVENT_MANIFEST_SPORT_MISMATCH")
    season_entries = event_manifest.get("seasons")
    if not isinstance(season_entries, Mapping):
        raise NbaHistoricalSourceManifestError("NBA_EVENT_MANIFEST_SEASONS_INVALID")
    if set(season_entries.keys()) != {str(season) for season in season_list}:
        raise NbaHistoricalSourceManifestError("NBA_EVENT_MANIFEST_SEASONS_MISMATCH")

    season_summaries: dict[str, Any] = {}
    total_completed = total_standings = total_excluded = 0
    all_excluded: list[str] = []
    for season in season_list:
        raw = raw_bytes_by_season.get(season)
        if raw is None:
            raise NbaHistoricalSourceManifestError(
                "NBA_SOURCE_FILE_MISSING", source_file_name(season)
            )
        games = derive_season_games(raw, season)
        entry = season_entries[str(season)]
        if not isinstance(entry, Mapping):
            raise NbaHistoricalSourceManifestError(
                "NBA_EVENT_MANIFEST_SEASON_INVALID", f"season={season}"
            )
        _validate_event_entry(entry, games, season)
        season_summaries[str(season)] = _season_entry(games, season)
        total_completed += len(games["completed"])
        total_standings += len(games["standings"])
        total_excluded += len(games["excluded_event_ids"])
        all_excluded.extend(games["excluded_event_ids"])

    if total_completed != total_standings + total_excluded:
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_COUNT_RECONCILIATION_FAILED")

    manifest: dict[str, Any] = {
        "can_execute": False,
        "dataset": DATASET,
        "event_manifest": {
            "path": event_manifest_path,
            "schema": event_manifest.get("schema"),
            "sha256": event_sha,
        },
        "excluded_nonstandings_count": total_excluded,
        "excluded_nonstandings_event_ids_sha256": canonical_sha256(
            sorted(set(all_excluded), key=int)
        ),
        "expected_completed_game_count": total_completed,
        "expected_standings_game_count": total_standings,
        "extractor_code_sha256": EXTRACTOR_CODE_SHA256,
        "extractor_version": EXTRACTOR_VERSION,
        "hash_scope": HASH_SCOPE,
        "kind": KIND,
        "probability_publishable": False,
        "provider": PROVIDER,
        "regime": REGIME,
        "schema_version": SCHEMA_VERSION,
        "seasons": season_summaries,
        "sport": SPORT,
        "terminal_authority": TERMINAL_AUTHORITY,
    }

    if corpus_manifest_bytes is not None:
        corpus_bytes = bytes(corpus_manifest_bytes)
        corpus_sha = hashlib.sha256(corpus_bytes).hexdigest()
        if (
            expected_corpus_manifest_sha256 is not None
            and corpus_sha != expected_corpus_manifest_sha256
        ):
            raise NbaHistoricalSourceManifestError(
                "NBA_CORPUS_MANIFEST_HASH_MISMATCH", corpus_sha
            )
        try:
            corpus = json.loads(corpus_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise NbaHistoricalSourceManifestError("NBA_CORPUS_MANIFEST_INVALID") from exc
        if not isinstance(corpus, Mapping):
            raise NbaHistoricalSourceManifestError("NBA_CORPUS_MANIFEST_INVALID")
        if corpus.get("can_execute") is not False:
            raise NbaHistoricalSourceManifestError("NBA_CORPUS_MANIFEST_CAN_EXECUTE")
        if list(corpus.get("seasons") or []) != season_list:
            raise NbaHistoricalSourceManifestError("NBA_CORPUS_MANIFEST_SEASONS_MISMATCH")
        if corpus.get("row_count") != total_completed:
            raise NbaHistoricalSourceManifestError(
                "NBA_CORPUS_MANIFEST_ROW_COUNT_MISMATCH"
            )
        dataset_sha = str(corpus.get("dataset_sha256") or "").strip().lower()
        if (
            expected_corpus_dataset_sha256 is not None
            and dataset_sha != expected_corpus_dataset_sha256
        ):
            raise NbaHistoricalSourceManifestError(
                "NBA_CORPUS_MANIFEST_DATASET_HASH_MISMATCH"
            )
        manifest["fixed_window_corpus_manifest"] = {
            "dataset_sha256": dataset_sha,
            "path": corpus_manifest_path,
            "row_count": corpus.get("row_count"),
            "sha256": corpus_sha,
        }
    return manifest


def manifest_bytes(manifest: Mapping[str, Any]) -> bytes:
    return (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode("utf-8")


def load_manifest(path: str | Path) -> tuple[dict[str, Any], str]:
    """Load a manifest file and return ``(manifest, file_sha256)``."""
    raw = Path(path).read_bytes()
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_MANIFEST_INVALID") from exc
    if not isinstance(parsed, dict):
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_MANIFEST_INVALID")
    return parsed, hashlib.sha256(raw).hexdigest()


def _validate_manifest_header(manifest: Mapping[str, Any]) -> None:
    expected = (
        ("schema_version", SCHEMA_VERSION),
        ("kind", KIND),
        ("sport", SPORT),
        ("regime", REGIME),
        ("provider", PROVIDER),
        ("dataset", DATASET),
        ("extractor_version", EXTRACTOR_VERSION),
        ("extractor_code_sha256", EXTRACTOR_CODE_SHA256),
        ("hash_scope", HASH_SCOPE),
        ("can_execute", False),
        ("probability_publishable", False),
        ("terminal_authority", TERMINAL_AUTHORITY),
    )
    for key, value in expected:
        if manifest.get(key) != value:
            raise NbaHistoricalSourceManifestError(
                "NBA_SOURCE_MANIFEST_HEADER_MISMATCH", key
            )
    seasons = manifest.get("seasons")
    if not isinstance(seasons, Mapping) or not seasons:
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_MANIFEST_SEASONS_INVALID")


def verify_manifest_against_raw(
    manifest: Mapping[str, Any],
    raw_bytes_by_season: Mapping[int, bytes],
) -> dict[str, Any]:
    """Verify a canonical manifest against exact raw CSV bytes.

    Returns the derived rows for each season. Any count, membership, byte or
    hash mismatch raises; a caller never receives a partial success.
    """
    _validate_manifest_header(manifest)
    seasons = manifest["seasons"]
    derived: dict[int, dict[str, Any]] = {}
    total_completed = total_standings = total_excluded = 0
    all_excluded: list[str] = []
    for token, entry in sorted(seasons.items(), key=lambda item: int(item[0])):
        if not str(token).isdigit() or not isinstance(entry, Mapping):
            raise NbaHistoricalSourceManifestError(
                "NBA_SOURCE_MANIFEST_SEASONS_INVALID", str(token)
            )
        season = int(token)
        raw = raw_bytes_by_season.get(season)
        if raw is None:
            raise NbaHistoricalSourceManifestError(
                "NBA_SOURCE_FILE_MISSING", source_file_name(season)
            )
        games = derive_season_games(raw, season)
        expected_entry = _season_entry(games, season)
        if dict(entry) != expected_entry:
            for key, value in expected_entry.items():
                if entry.get(key) != value:
                    raise NbaHistoricalSourceManifestError(
                        "NBA_SOURCE_MANIFEST_ENTRY_MISMATCH",
                        f"season={season} key={key}",
                    )
            raise NbaHistoricalSourceManifestError(
                "NBA_SOURCE_MANIFEST_ENTRY_MISMATCH", f"season={season}"
            )
        derived[season] = games
        total_completed += len(games["completed"])
        total_standings += len(games["standings"])
        total_excluded += len(games["excluded_event_ids"])
        all_excluded.extend(games["excluded_event_ids"])

    if manifest.get("expected_completed_game_count") != total_completed:
        raise NbaHistoricalSourceManifestError(
            "NBA_SOURCE_MANIFEST_COUNT_MISMATCH", "expected_completed_game_count"
        )
    if manifest.get("expected_standings_game_count") != total_standings:
        raise NbaHistoricalSourceManifestError(
            "NBA_SOURCE_MANIFEST_COUNT_MISMATCH", "expected_standings_game_count"
        )
    if manifest.get("excluded_nonstandings_count") != total_excluded:
        raise NbaHistoricalSourceManifestError(
            "NBA_SOURCE_MANIFEST_COUNT_MISMATCH", "excluded_nonstandings_count"
        )
    if total_completed != total_standings + total_excluded:
        raise NbaHistoricalSourceManifestError("NBA_SOURCE_COUNT_RECONCILIATION_FAILED")
    excluded_sha = canonical_sha256(sorted(set(all_excluded), key=int))
    if manifest.get("excluded_nonstandings_event_ids_sha256") != excluded_sha:
        raise NbaHistoricalSourceManifestError(
            "NBA_SOURCE_MANIFEST_EXCLUDED_IDS_MISMATCH", "overall"
        )
    return {
        "seasons": derived,
        "expected_completed_game_count": total_completed,
        "expected_standings_game_count": total_standings,
        "excluded_nonstandings_count": total_excluded,
    }


__all__ = [
    "CANONICAL_MANIFEST_RELATIVE_PATH",
    "CANONICAL_MANIFEST_SHA256",
    "CORPUS_DATASET_SHA256",
    "CORPUS_MANIFEST_RELATIVE_PATH",
    "CORPUS_MANIFEST_SHA256",
    "DATASET",
    "EVENT_MANIFEST_RELATIVE_PATH",
    "EVENT_MANIFEST_SHA256",
    "EXTRACTOR_CODE_SHA256",
    "EXTRACTOR_VERSION",
    "HASH_SCOPE",
    "KIND",
    "MAX_RAW_SOURCE_BYTES",
    "NbaHistoricalSourceManifestError",
    "PROVIDER",
    "REGIME",
    "REQUIRED_CSV_COLUMNS",
    "SCHEMA_VERSION",
    "SEASONS",
    "SOURCE_URL_TEMPLATE",
    "SPORT",
    "TERMINAL_AUTHORITY",
    "bare_event_id",
    "build_manifest",
    "can_execute",
    "canonical_game_id",
    "canonical_json",
    "canonical_sha256",
    "canonical_source_url",
    "derive_season_games",
    "is_completed_row",
    "is_w3std_standings_row",
    "load_manifest",
    "manifest_bytes",
    "parse_schedule_csv_bytes",
    "row_payload_sha256",
    "source_file_name",
    "verify_manifest_against_raw",
]
